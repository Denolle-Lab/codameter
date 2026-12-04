"""Degenerate coda windows from ``coda_window_from_envelope``.

Before this fix the envelope picker could return a window of zero length,
``(3, 3)``, or one sample, ``(3, 3.01)``, for a short-maxlag or strongly
attenuated high-frequency autocorrelation. Stretching on such a window
correlates one or two samples per branch: cc reads 1.000 for almost any
trial epsilon and the peak picker returned dv/v of +3.35 to +3.81 % against
a truth of -0.5 %. These tests lock the three guards that replace that
silent failure, and check the paper figure's windows stay put.
"""

from __future__ import annotations

import warnings

import numpy as np
import pytest
from codameter.synthetic_demo import (
    Synth,
    _envelope,
    _stretch_window,
    bandpass,
    coda_window_from_envelope,
    daily_ccfs,
    impose_dvv,
    make_freqdep_coda,
    measure_stretching,
)

FS = 50.0


def _acf(maxlag: float, tau: float, seed: int) -> tuple[np.ndarray, np.ndarray]:
    """Symmetric autocorrelation: 1-20 Hz coda decaying with time constant tau."""
    rng = np.random.default_rng(seed)
    t = np.arange(-maxlag * FS, maxlag * FS + 1) / FS
    x = bandpass(rng.standard_normal(t.size), FS, 1.0, 20.0) * np.exp(-np.abs(t) / tau)
    x = 0.5 * (x + x[::-1])
    x += 30.0 * np.exp(-((t / 0.08) ** 2))
    x += 0.02 * bandpass(rng.standard_normal(t.size), FS, 1.0, 20.0)
    return t, x


def test_floor_window_outside_support_raises():
    """Default floor_window (40, 50) on a 25 s max-lag trace has no samples."""
    t, x = _acf(25.0, 0.7, 0)
    with pytest.raises(ValueError, match="max lag 25"):
        coda_window_from_envelope(t, x, FS, (8.0, 16.0))


def test_floor_window_only_in_envelope_rolloff_raises():
    """The last smooth_s/2 s of the envelope roll off and cannot set the floor."""
    t, x = _acf(25.0, 0.7, 0)
    with pytest.raises(ValueError, match="rolls off"):
        coda_window_from_envelope(t, x, FS, (1.0, 4.0), floor_window=(24.5, 30.0))
    # Inside the valid support the same trace is accepted (the min_cycles
    # extension warns here; that path is tested below).
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        t0, t1 = coda_window_from_envelope(
            t, x, FS, (1.0, 4.0), floor_window=(15.0, 24.0)
        )
    assert t1 > t0


def test_rolloff_excluded_from_floor():
    """Envelope at the trace end is biased low; the floor must ignore it."""
    t, x = _acf(25.0, 0.7, 0)
    env = _envelope(bandpass(x, FS, 1.0, 4.0), FS, smooth_s=1.5)
    tail = env[t >= 24.5]
    body = env[(t >= 20.0) & (t <= 24.0)]
    assert np.median(tail) < np.median(body)


@pytest.mark.parametrize("band", [(8.0, 16.0), (11.3, 20.0)])
def test_window_spans_min_cycles(band):
    """60 s max lag, tau 0.7 s: the envelope is on the floor before t_start."""
    t, x = _acf(60.0, 0.7, 0)
    with pytest.warns(UserWarning, match="min_cycles"):
        t0, t1 = coda_window_from_envelope(t, x, FS, band)
    assert t0 == 3.0
    assert t1 - t0 >= 3.0 / band[0] - 1e-12


def test_min_cycles_past_max_lag_raises():
    t, x = _acf(60.0, 0.7, 0)
    with pytest.raises(ValueError, match="past the trace's max lag"):
        coda_window_from_envelope(
            t, x, FS, (8.0, 16.0), floor_window=(40.0, 50.0), min_cycles=500.0
        )


@pytest.mark.parametrize(
    "smooth_s, n_edge", [(0.03, 0), (0.04, 0), (0.06, 1), (1.5, 37)]
)
def test_rolloff_exclusion_matches_convolution_edge(smooth_s, n_edge):
    """Only the last (n - 1) // 2 envelope samples see the zero padding.

    The floor may use the sample just before them: a floor_window holding
    only that sample is accepted, and only those samples differ from the
    same boxcar run over the trace extended with more data.
    """
    t, x = _acf(25.0, 0.7, 0)
    n = max(1, int(smooth_s * FS))
    assert (n - 1) // 2 == n_edge
    tail = np.abs(np.random.default_rng(3).standard_normal(n)) + 1.0
    env = _envelope(x, FS, smooth_s=smooth_s)
    env_ext = np.convolve(
        np.concatenate([np.abs(x), tail]), np.ones(n) / n, mode="same"
    )
    # Same centring offset because the kernel is unchanged.
    env_ext = env_ext[: x.size]
    differs = ~np.isclose(env, env_ext)
    assert int(differs.sum()) == n_edge
    t_last = t[t.size - 1 - n_edge]
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        t0, t1 = coda_window_from_envelope(
            t, x, FS, (1.0, 4.0), smooth_s=smooth_s, floor_window=(t_last, 30.0)
        )
    assert t1 > t0


@pytest.mark.parametrize("fmin", [0.0, -1.0])
def test_nonpositive_band_low_edge_raises(fmin):
    """band[0] = 0 divided by zero; band[0] < 0 put the min_cycles end early."""
    t, x = _acf(25.0, 0.7, 0)
    with pytest.raises(ValueError, match="band\\[0\\] must be positive"):
        coda_window_from_envelope(t, x, FS, (fmin, 4.0), floor_window=(15.0, 24.0))


@pytest.mark.parametrize("min_cycles", [0.0, -3.0])
def test_nonpositive_min_cycles_raises(min_cycles):
    """min_cycles <= 0 silently returned the zero-length window (3, 3)."""
    t, x = _acf(60.0, 0.7, 0)
    with pytest.raises(ValueError, match="min_cycles must be positive"):
        coda_window_from_envelope(t, x, FS, (8.0, 16.0), min_cycles=min_cycles)


@pytest.mark.parametrize("window", [(3.0, 3.0), (3.0, 3.01), (3.0, 3.04)])
def test_stretch_window_rejects_short_window(window):
    """2, 2 and 6 samples (both branches) are below min_samples = 8."""
    t = np.arange(-60 * FS, 60 * FS + 1) / FS
    with pytest.raises(ValueError, match="min_samples"):
        _stretch_window(t, window, 0.06, "both")


def test_stretch_window_accepts_eight_samples():
    t = np.arange(-60 * FS, 60 * FS + 1) / FS
    sel, _ = _stretch_window(t, (3.0, 3.06), 0.06, "both")
    assert int(sel.sum()) == 8
    sel, _ = _stretch_window(t, (3.0, 3.0), 0.06, "both", min_samples=2)
    assert int(sel.sum()) == 2


def test_degenerate_window_no_longer_reports_cc_one():
    """The reproduction: window (3, 3) gave dv/v +3.35 % at cc 1.000, truth -0.5 %."""
    t, ref = _acf(60.0, 0.7, 1)
    rng = np.random.default_rng(5)
    cur = np.stack(
        [
            impose_dvv(ref, t, -0.005)
            + 0.002 * bandpass(rng.standard_normal(t.size), FS, 8.0, 16.0)
            for _ in range(5)
        ]
    )
    for window in [(3.0, 3.0), (3.0, 3.01)]:
        with pytest.raises(ValueError, match="min_samples"):
            measure_stretching(cur, ref, t, band=(8.0, 16.0), fs=FS, window=window)
    # A real window still recovers the truth.
    dvv, cc = measure_stretching(
        cur, ref, t, band=(8.0, 16.0), fs=FS, window=(0.4, 3.0)
    )
    assert np.all(np.abs(dvv + 0.005) < 1e-3)


def test_fig_window_envelope_windows():
    """Paper figure (demo_15): windows move at most one or two samples.

    Archived windows (literature/figs/demo_15_window_envelope.npz) are
    (3, 29.08), (3, 36.92), (3, 14.40) s. Dropping the envelope roll-off from
    the floor estimate raises the floor by 1.8-4.6 % and moves the ends to
    29.04, 36.90 and 14.38 s. No min_cycles extension and no warning.
    """
    fs = Synth().fs
    tf, cf = make_freqdep_coda(fs=fs, seed=2)
    ref = daily_ccfs(
        tf, [cf], [np.zeros(60)], fs=fs, snr=8.0, gen_band=(0.2, 8.0), seed=5
    ).mean(axis=0)
    archived = {(0.3, 0.8): 29.08, (1.0, 2.5): 36.92, (3.0, 6.0): 14.40}
    expected = {(0.3, 0.8): 29.04, (1.0, 2.5): 36.90, (3.0, 6.0): 14.38}
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        for band, t_end in expected.items():
            t0, t1 = coda_window_from_envelope(tf, ref, fs, band)
            assert t0 == 3.0
            assert t1 == pytest.approx(t_end, abs=1e-9)
            assert abs(t1 - archived[band]) <= 2.0 / fs + 1e-9
