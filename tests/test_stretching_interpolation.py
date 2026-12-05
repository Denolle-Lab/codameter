"""Interpolation direction and exactness of the stretching-family estimators.

``tests/test_sign_convention.py`` locks the *sign* every estimator reports.
This file is about a narrower, related property: the trial-epsilon search
resamples the **current** waveform at ``(1 + eps) * t`` and leaves the
**reference** fixed (never the other way around), and the fitted ``eps`` is
converted to physical ``dv/v`` via the *exact* map ``-eps / (1 + eps)``, not
the first-order ``-eps``.

Every "recovers truth" test elsewhere in this repo builds its truth-known
input with :func:`codameter.synthetic_demo.impose_dvv` and then checks
recovery with an estimator from the same module -- a self-consistency check
that would pass even if generator and estimator were *both* wrong in the
same way (this is exactly the pre-v0.4.0 failure mode: internally coherent,
anticorrelated with reality). ``test_independent_analytic_oracle_*`` below
is deliberately built without calling ``impose_dvv``, ``make_coda`` or any
interpolator: the current trace is the closed-form coda evaluated at
``t * (1 + dvv)``, so it does not share that blind spot. The high-frequency
oracle (8-16 Hz and 11.3-20 Hz at fs 50 Hz) locks the band-limited
resampling: linear interpolation over-reads dv/v there by 13-34 %.
"""

from __future__ import annotations

import contextlib
import warnings as _warnings_module

import numpy as np
import pytest
from codameter.synthetic_demo import (
    _BL_HALF,
    Synth,
    _bandlimited_operator,
    _stretch_select,
    _stretch_window,
    _window_mask,
    bandpass,
    daily_ccfs,
    dvv_to_epsilon,
    eps_to_dvv,
    impose_dvv,
    impose_dvv_branch,
    interp_bandlimited,
    make_coda,
    measure_stretching,
    measure_stretching_trailing,
    measure_wts,
    peak_dvv,
    stretching_cc,
)

BAND = (0.3, 2.0)
WINDOW = (8.0, 35.0)
FS = 50.0


# ---------------------------------------------------------------------------
# 1. Truth-known regression, both signs, small and large (requirement 8)
# ---------------------------------------------------------------------------
DVV_GRID = [0.0, 0.001, -0.001, 0.01, -0.01, 0.04, -0.04, 0.05, -0.05]


@pytest.mark.parametrize("dvv_true", DVV_GRID)
def test_stretching_recovers_physical_dvv(dvv_true):
    """dv/v in {0, +/-0.001, +/-0.01, +/-0.04, +/-0.05}, both signs."""
    s = Synth()
    cur = impose_dvv(s.ref, s.t, dvv_true)[None, :]
    rec, cc = measure_stretching(
        cur, s.ref, s.t, band=BAND, fs=FS, window=WINDOW, eps_max=0.06
    )
    assert rec[0] == pytest.approx(dvv_true, abs=2e-4)
    assert cc[0] > 0.99


# ---------------------------------------------------------------------------
# 2. Independent analytic oracle -- NOT impose_dvv/make_coda (requirement 9)
# ---------------------------------------------------------------------------
def _handbuilt_coda(t: np.ndarray) -> np.ndarray:
    """A closed-form multi-tone damped coda -- no random phases, no
    radiative-transfer envelope, nothing shared with synthetic_demo's coda
    machinery (:func:`make_coda`/:func:`rt_envelope_2d`)."""
    freqs = np.array([0.6, 0.9, 1.3, 1.7])
    phases = np.array([0.3, 1.1, 2.4, 0.7])
    ref = np.zeros_like(t)
    for f, p in zip(freqs, phases, strict=True):
        ref += np.sin(2 * np.pi * f * t + p)
    ref *= np.exp(-np.abs(t) / 8.0)
    return ref


@pytest.mark.parametrize("dvv_true", [-0.04, -0.01, 0.001, 0.0, 0.01, 0.04])
def test_independent_analytic_oracle_recovers_dvv(dvv_true):
    """Truth built without impose_dvv/make_coda: a shared generator+estimator
    bug (the actual pre-v0.4.0 failure) cannot hide behind this test."""
    t = np.arange(-2500, 2501) / FS  # +/-50 s, independent of Synth()
    reference = _handbuilt_coda(t)
    # Physical relation in closed form: current(t) = reference(t*(1+dvv)),
    # evaluated analytically, with no interpolation of sampled data.
    current = _handbuilt_coda(t * (1.0 + dvv_true))[None, :]
    rec, cc = measure_stretching(
        current, reference, t, band=BAND, fs=FS, window=WINDOW, eps_max=0.06
    )
    assert rec[0] == pytest.approx(dvv_true, abs=2e-3)
    assert cc[0] > 0.99


def _tone_coda(t: np.ndarray, freqs: np.ndarray, phases: np.ndarray) -> np.ndarray:
    """Closed-form symmetric coda: a sum of tones with a 6 s decay."""
    a = np.abs(t)[:, None]
    return np.cos(2 * np.pi * freqs[None, :] * a + phases[None, :]).sum(1) * np.exp(
        -np.abs(t) / 6.0
    )


def _tones(band, seed, n=40):
    rng = np.random.default_rng(seed)
    freqs = rng.uniform(band[0] * 1.05, band[1] * 0.95, n)
    return freqs, rng.uniform(0.0, 2 * np.pi, n)


HF_CASES = [((8.0, 16.0), (1.0, 6.0)), ((11.3, 20.0), (1.0, 4.0))]


@pytest.mark.parametrize("band,window", HF_CASES)
@pytest.mark.parametrize("dvv_true", [-0.001, -0.005])
def test_independent_analytic_oracle_high_frequency(band, window, dvv_true):
    """Closed-form oracle at fs 50 Hz, 8-16 and 11.3-20 Hz: |gain - 1| < 0.02.

    Before band-limited resampling the default estimator read 1.13 (8-16 Hz)
    and 1.34 (11.3-20 Hz) times the true dv/v at -0.1 %, and 0.94 at
    11.3-20 Hz and -0.5 %.
    """
    t = np.arange(-1250, 1251) / FS
    for seed in range(3):
        freqs, phases = _tones(band, seed)
        reference = _tone_coda(t, freqs, phases)
        current = _tone_coda(t * (1.0 + dvv_true), freqs, phases)
        rec, cc = measure_stretching(
            current[None, :], reference, t, band=band, fs=FS, window=window
        )
        gain = rec[0] / dvv_true
        assert abs(gain - 1.0) < 0.02, f"seed {seed}: gain {gain:.3f}"
        assert cc[0] > 0.99


@pytest.mark.parametrize("band,window", HF_CASES)
@pytest.mark.parametrize("dvv_true", [-0.001, -0.005])
def test_impose_dvv_matches_closed_form_high_frequency(band, window, dvv_true):
    """impose_dvv injects the requested stretch at 8-20 Hz (fs 50 Hz).

    Checked two ways: the injected trace is close to the closed-form stretch
    sample by sample, and the band-limited estimator reads it back with
    |gain - 1| < 0.02. Linear injection gave 0.78x (8-16 Hz) and 0.56x
    (11.3-20 Hz) of the requested -0.1 %.
    """
    t = np.arange(-1250, 1251) / FS
    freqs, phases = _tones(band, 7)
    reference = _tone_coda(t, freqs, phases)
    exact = _tone_coda(t * (1.0 + dvv_true), freqs, phases)
    injected = impose_dvv(reference, t, dvv_true)
    sel = _window_mask(t, window)
    rel = np.linalg.norm((injected - exact)[sel]) / np.linalg.norm(exact[sel])
    assert rel < 0.01
    rec, _ = measure_stretching(
        injected[None, :], reference, t, band=band, fs=FS, window=window
    )
    assert abs(rec[0] / dvv_true - 1.0) < 0.02


def test_interp_bandlimited_accuracy_at_08_nyquist():
    """Kernel amplitude/delay error < 0.02 at 0.8 Nyquist, all fractional offsets."""
    n = np.arange(4000, dtype=float)
    q = 1000.0 + np.arange(2000) + np.linspace(0.0, 1.0, 2000)
    for fr in (0.1, 0.3, 0.4):
        x = np.cos(2 * np.pi * fr * n + 0.4)
        err = np.max(
            np.abs(interp_bandlimited(q, n, x) - np.cos(2 * np.pi * fr * q + 0.4))
        )
        assert err < 0.02, (fr, err)


def test_interp_bandlimited_exact_on_grid_and_stacks():
    t = np.arange(-500, 501) / FS
    x = np.random.default_rng(0).standard_normal((3, t.size))
    assert np.array_equal(interp_bandlimited(t, t, x), x)
    assert np.array_equal(interp_bandlimited(t[:-2] + 2 / FS, t, x[1]), x[1, 2:])
    assert np.array_equal(impose_dvv(x[0], t, 0.0), x[0])
    q = t * 1.003
    stacked = interp_bandlimited(q, t, x)
    assert np.allclose(stacked[2], interp_bandlimited(q, t, x[2]), rtol=0, atol=1e-14)
    with pytest.raises(ValueError):
        interp_bandlimited(
            q, np.sort(np.random.default_rng(1).uniform(-10, 10, t.size)), x[0]
        )


def test_linear_mode_reproduces_np_interp():
    """interp='linear' is the former code path, bit for bit."""
    s = Synth()
    for dvv in (0.003, -0.02):
        assert np.array_equal(
            impose_dvv(s.ref, s.t, dvv, interp="linear"),
            np.interp(s.t * (1.0 + dvv), s.t, s.ref),
        )
    causal = s.t >= 0
    legacy = np.empty_like(s.ref)
    legacy[causal] = np.interp(s.t[causal] * 1.01, s.t, s.ref)
    legacy[~causal] = np.interp(s.t[~causal] * 0.995, s.t, s.ref)
    assert np.array_equal(
        impose_dvv_branch(s.ref, s.t, 0.01, -0.005, interp="linear"), legacy
    )


def _legacy_linear_stretching_cc(cur_mat, ref, t, *, band, fs, window, eps_max, n_eps):
    """Copy of the linear gather in stretching_cc before the interp option."""
    cur_mat = np.atleast_2d(np.asarray(cur_mat, float))
    curf_full = bandpass(cur_mat, fs, *band)
    reff = bandpass(ref, fs, *band)
    es = np.linspace(-eps_max, eps_max, n_eps)
    sel, _ = _stretch_window(t, window, eps_max, "both")
    tsel = t[sel]
    refw = reff[sel]
    refw = refw / (np.linalg.norm(refw) + 1e-12)
    cc = np.empty((curf_full.shape[0], n_eps))
    for ei, e in enumerate(es):
        q = (1.0 + e) * tsel
        j = np.clip(np.searchsorted(t, q, side="right") - 1, 0, t.size - 2)
        w = np.clip((q - t[j]) / (t[j + 1] - t[j]), 0.0, 1.0)
        trials = curf_full[:, j] * (1.0 - w) + curf_full[:, j + 1] * w
        trials = trials / (np.linalg.norm(trials, axis=1, keepdims=True) + 1e-12)
        cc[:, ei] = trials @ refw
    return es, cc


@pytest.mark.parametrize("band", [(0.3, 2.0), (8.0, 16.0)])
def test_linear_interp_is_bit_identical_to_legacy(band):
    s = Synth()
    cur = daily_ccfs(s.t, [s.ref], [np.array([0.002, -0.004])], fs=FS, seed=3)
    kw = dict(band=band, fs=FS, window=(3.0, 20.0), eps_max=0.03, n_eps=61)
    _, cc_old = _legacy_linear_stretching_cc(cur, s.ref, s.t, **kw)
    _, cc_new = stretching_cc(cur, s.ref, s.t, interp="linear", **kw)
    assert np.array_equal(cc_old, cc_new)


def test_auto_interp_switch():
    """'auto' keeps the linear gather at band[1]/fs <= 0.05, else band-limited."""
    s = Synth()
    cur = daily_ccfs(s.t, [s.ref], [np.array([0.003])], fs=FS, seed=4)
    kw = dict(fs=FS, window=(3.0, 20.0), eps_max=0.03, n_eps=61)
    for band, expect in (
        ((0.3, 2.0), "linear"),
        ((1.0, 2.5), "linear"),
        ((1.0, 2.6), "bandlimited"),
        ((8.0, 16.0), "bandlimited"),
    ):
        _, auto = stretching_cc(cur, s.ref, s.t, band=band, **kw)
        _, fixed = stretching_cc(cur, s.ref, s.t, band=band, interp=expect, **kw)
        assert np.array_equal(auto, fixed), band
    with pytest.raises(ValueError):
        stretching_cc(cur, s.ref, s.t, band=(0.3, 2.0), interp="cubic", **kw)


def test_trailing_and_wts_accept_interp():
    """The trailing fast path and WTS honour interp and stay close at high f."""
    t = np.arange(-1250, 1251) / FS
    freqs, phases = _tones((8.0, 16.0), 2)
    ref = _tone_coda(t, freqs, phases)
    dvv = -0.002
    rows = np.vstack([ref] * 5 + [_tone_coda(t * (1.0 + dvv), freqs, phases)])
    kw = dict(band=(8.0, 16.0), fs=FS, window=(1.0, 6.0), eps_max=0.03, n_eps=121)
    d_bl, c_bl = measure_stretching_trailing(rows, t, ref_days=5, **kw)
    assert abs(d_bl[5] / dvv - 1.0) < 0.02
    d_loop, c_loop = measure_stretching(rows[5], rows[:5].mean(axis=0), t, **kw)
    assert d_bl[5] == pytest.approx(d_loop[0], abs=1e-10)
    assert c_bl[5] == pytest.approx(c_loop[0], abs=1e-10)
    d_lin, _ = measure_stretching_trailing(rows, t, ref_days=5, interp="linear", **kw)
    assert abs(d_lin[5] - d_bl[5]) > 1e-6
    w_bl = measure_wts(rows[5:], ref, t, nfreq=6, **kw)
    w_lin = measure_wts(rows[5:], ref, t, nfreq=6, interp="linear", **kw)
    assert np.isfinite(w_bl[0]) and np.isfinite(w_lin[0])
    assert abs(w_bl[0] / dvv - 1.0) <= abs(w_lin[0] / dvv - 1.0) + 0.02


def test_bandlimited_trailing_skips_missing_day():
    """A missing day stays NaN on the band-limited trailing path (#57 with #56).

    The sparse operator acts on each day's column alone, so the NaN row does
    not leak into other days, and later references skip it as in linear mode.
    """
    t = np.arange(-1250, 1251) / FS
    freqs, phases = _tones((8.0, 16.0), 2)
    rows = np.vstack(
        [_tone_coda(t * (1.0 - 0.0005 * (d % 3)), freqs, phases) for d in range(14)]
    )
    gap = rows.copy()
    gap[8] = np.nan
    kw = dict(band=(8.0, 16.0), fs=FS, window=(1.0, 6.0), eps_max=0.03, n_eps=121)
    clean, _ = measure_stretching_trailing(rows, t, ref_days=5, **kw)
    dvv, cc = measure_stretching_trailing(gap, t, ref_days=5, **kw)
    assert np.isnan(dvv[8]) and np.isnan(cc[8])
    assert np.isfinite(dvv[9:]).all() and np.isfinite(cc[9:]).all()
    np.testing.assert_array_equal(dvv[:8], clean[:8])
    for d in (9, 11, 13):
        keep = [i for i in range(d - 5, d) if i != 8]
        d_loop, _ = measure_stretching(gap[d], gap[keep].mean(axis=0), t, **kw)
        assert dvv[d] == pytest.approx(d_loop[0], abs=1e-10)


def test_float32_lag_axis_is_accepted():
    """Float32 lags (HDF5, ASDF, zarr) worked with np.interp and must still work.

    Their spacing errors reach about 1e-4 dt, which a 1e-6 dt uniformity
    check rejected under the default interp.
    """
    t = np.arange(-1250, 1251) / FS
    t32 = t.astype(np.float32)
    freqs, phases = _tones((8.0, 16.0), 5)
    ref = _tone_coda(t, freqs, phases)
    a = impose_dvv(ref, t32, -0.001)
    b = impose_dvv(ref, t, -0.001)
    assert np.max(np.abs(a - b)) < 1e-3 * np.max(np.abs(ref))
    cur = _tone_coda(t * (1.0 - 0.001), freqs, phases)
    kw = dict(band=(8.0, 16.0), fs=FS, window=(1.0, 6.0))
    rec32, _ = measure_stretching(cur[None, :], ref, t32, **kw)
    rec64, _ = measure_stretching(cur[None, :], ref, t, **kw)
    assert abs(rec32[0] / -0.001 - 1.0) < 0.02
    assert rec32[0] == pytest.approx(rec64[0], abs=1e-6)
    long32 = (np.arange(-150000, 150001) / FS).astype(np.float32)  # +/-3000 s
    assert interp_bandlimited(long32[:5], long32, np.ones(long32.size)).size == 5


@pytest.mark.parametrize("axis", ["float32", "jittered"])
def test_own_samples_are_exact_on_accepted_axes(axis):
    """A query at the axis' own samples is a gather on any axis that is accepted.

    Float32 lags sit up to about 1e-4 dt off the uniform line, and an
    accepted float64 axis may sit up to 1e-3 dt off it. Snapping only within
    1e-9 samples left those queries interpolated: impose_dvv(dvv=0) moved the
    trace by up to 4e-4 and one NaN spread to 17 samples (#56, Copilot).
    """
    t = np.arange(-2500, 2501) / FS
    if axis == "float32":
        tt = t.astype(np.float32)
    else:
        tt = t + np.random.default_rng(4).uniform(-5e-4, 5e-4, t.size) / FS
    x = np.random.default_rng(5).standard_normal(t.size)
    np.testing.assert_array_equal(interp_bandlimited(tt, tt, x), x)
    np.testing.assert_array_equal(impose_dvv(x, tt, 0.0), x)
    xn = x.copy()
    xn[2500] = np.nan
    assert np.isnan(interp_bandlimited(tt, tt, xn)).sum() == 1
    op = _bandlimited_operator(np.asarray(tt, float), tt)
    assert np.isnan(op @ xn).sum() == 1
    # Off-grid queries are still interpolated.
    assert not np.array_equal(impose_dvv(x, tt, 0.001), x)


def test_auto_falls_back_to_linear_on_irregular_axis():
    t = np.arange(-1250, 1251) / FS
    t_irr = t + np.random.default_rng(3).uniform(-0.2, 0.2, t.size) / FS
    freqs, phases = _tones((8.0, 16.0), 6)
    ref = _tone_coda(t_irr, freqs, phases)
    cur = _tone_coda(t_irr * 0.999, freqs, phases)
    kw = dict(band=(8.0, 16.0), fs=FS, window=(1.0, 6.0), n_eps=61)
    with pytest.warns(UserWarning, match="not uniformly sampled"):
        _, cc_auto = stretching_cc(cur, ref, t_irr, **kw)
    _, cc_lin = stretching_cc(cur, ref, t_irr, interp="linear", **kw)
    assert np.array_equal(cc_auto, cc_lin)
    with pytest.raises(ValueError, match="uniformly sampled"):
        stretching_cc(cur, ref, t_irr, interp="bandlimited", **kw)


def test_interp_bandlimited_complex_input():
    t = np.arange(-500, 501) / FS
    rng = np.random.default_rng(8)
    xr, xi = rng.standard_normal((2, t.size))
    q = t * 1.002
    out = interp_bandlimited(q, t, xr + 1j * xi)
    assert np.iscomplexobj(out)
    expect = interp_bandlimited(q, t, xr) + 1j * interp_bandlimited(q, t, xi)
    assert np.allclose(out, expect, rtol=0, atol=1e-13)
    assert np.allclose(impose_dvv(xr + 1j * xi, t, 0.002), expect, rtol=0, atol=1e-13)


def test_nan_footprint():
    """On-grid queries stay exact next to a NaN; off-grid ones spread it to 16."""
    t = np.arange(-500, 501) / FS
    x = np.random.default_rng(9).standard_normal(t.size)
    x[600] = np.nan
    same = impose_dvv(x, t, 0.0)
    assert np.isnan(same).sum() == 1
    assert np.array_equal(same[~np.isnan(x)], x[~np.isnan(x)])
    assert np.isnan(impose_dvv(x, t, 0.001)).sum() <= 2 * _BL_HALF
    shift = interp_bandlimited(t[:-3] + 3 / FS, t, x)
    assert np.isnan(shift).sum() == 1


def test_bandlimited_window_keeps_kernel_inside_trace():
    """The 16-tap kernel never reads past the trace end in band-limited mode."""
    t = np.arange(-500, 501) / FS  # +/-10 s
    eps_max = 0.06
    with pytest.warns(UserWarning, match="shrunk"):
        sel, tsel = _stretch_select(t, (2.0, 9.8), eps_max, "both", "bandlimited")
    reach = np.max(np.abs(tsel)) * (1.0 + eps_max) + _BL_HALF / FS
    assert reach <= 10.0 + 1e-9
    with pytest.warns(UserWarning, match="shrunk"):
        sel_lin, _ = _stretch_select(t, (2.0, 9.8), eps_max, "both", "linear")
    assert sel_lin.sum() > sel.sum()


def test_bandlimited_warns_above_08_nyquist():
    t = np.arange(-1250, 1251) / FS
    freqs, phases = _tones((16.0, 24.0), 1)
    ref = _tone_coda(t, freqs, phases)
    with pytest.warns(UserWarning, match="0.8 Nyquist"):
        measure_stretching(
            ref[None, :], ref, t, band=(16.0, 24.0), fs=FS, window=(1, 4)
        )


def test_run_pipeline_honours_interp_key():
    """cfg['interp'] reaches the fixed, moving and inversion stretching paths."""
    from codameter.deviations import run_pipeline

    t = np.arange(-1000, 1001) / FS
    freqs, phases = _tones((8.0, 16.0), 4)
    days = np.arange(80)  # the moving reference needs 45 warm-up days
    truth = -0.002 * (days > 60)
    rng = np.random.default_rng(11)
    ccfs = np.stack(
        [_tone_coda(t * (1.0 + d), freqs, phases) for d in truth]
    ) + 0.05 * rng.standard_normal((days.size, t.size))
    base = dict(
        estimator="stretching (TS)", band=(8.0, 16.0), window=(1.0, 6.0), stack=1
    )
    for ref in ("fixed", "moving", "inversion"):
        cfg = dict(base, reference=ref, gate=False)
        auto, _ = run_pipeline(ccfs, t, FS, cfg)
        lin, _ = run_pipeline(ccfs, t, FS, dict(cfg, interp="linear"))
        bl, _ = run_pipeline(ccfs, t, FS, dict(cfg, interp="bandlimited"))
        ok = np.isfinite(auto)
        assert ok.sum() >= 20, ref
        assert np.array_equal(auto[ok], bl[ok]), ref
        assert np.max(np.abs(auto[ok] - lin[ok])) > 1e-6, ref


# ---------------------------------------------------------------------------
# 3. Reciprocity: current-interpolated vs. reference-interpolated (req. 10)
# ---------------------------------------------------------------------------
def _reference_interpolated_stretching_cc(
    cur_mat, ref, t, *, band, fs, window, eps_max, n_eps
):
    """Test-local re-implementation of the *old* (pre-this-change) operator:
    resample REFERENCE at t/(1+e), hold CURRENT fixed. Not part of the
    public API -- exists only so this test can compare the two conventions
    against each other on the same data."""
    cur_mat = np.atleast_2d(cur_mat)
    reff = bandpass(ref, fs, *band)
    es = np.linspace(-eps_max, eps_max, n_eps)
    sel = _window_mask(t, window, "both")
    trials = np.stack([np.interp(t / (1.0 + e), t, reff)[sel] for e in es])
    trials = trials / (np.linalg.norm(trials, axis=1, keepdims=True) + 1e-12)
    curf = bandpass(cur_mat, fs, *band)[:, sel]
    curf = curf / (np.linalg.norm(curf, axis=1, keepdims=True) + 1e-12)
    return es, curf @ trials.T


@pytest.mark.parametrize("dvv_true", [-0.03, -0.005, 0.005, 0.03])
def test_current_and_reference_interpolation_agree(dvv_true, capsys):
    """Both conventions, converted through the same exact eps_to_dvv map,
    must agree on an ideal continuously-dilated synthetic up to
    finite-window/interpolation error. Report the discrepancy."""
    s = Synth()
    cur = impose_dvv(s.ref, s.t, dvv_true)

    es_new, cc_new = stretching_cc(
        cur[None, :],
        s.ref,
        s.t,
        band=BAND,
        fs=FS,
        window=WINDOW,
        eps_max=0.06,
        n_eps=161,
    )
    dvv_new, _ = peak_dvv(es_new, cc_new)

    es_old, cc_old = _reference_interpolated_stretching_cc(
        cur[None, :],
        s.ref,
        s.t,
        band=BAND,
        fs=FS,
        window=WINDOW,
        eps_max=0.06,
        n_eps=161,
    )
    dvv_old, _ = peak_dvv(es_old, cc_old)

    discrepancy = float(dvv_new[0] - dvv_old[0])
    print(
        f"dvv_true={dvv_true:+.4f}  current-interp={dvv_new[0]:+.6f}  "
        f"reference-interp={dvv_old[0]:+.6f}  discrepancy={discrepancy:+.2e}"
    )
    assert abs(discrepancy) < 5e-4, (
        f"current-interp ({dvv_new[0]:+.6f}) and reference-interp "
        f"({dvv_old[0]:+.6f}) disagree by {discrepancy:+.2e}, more than the "
        "finite-window/interpolation tolerance"
    )


# ---------------------------------------------------------------------------
# 4. Bias-characterization sweeps (requirement 11)
# ---------------------------------------------------------------------------
def _recover(
    dvv_true, *, fs=FS, band=BAND, window=WINDOW, snr=None, seed=0, eps_max=0.06
):
    t, ref = make_coda(fs=fs, band=(0.05, min(10.0, fs / 2 - 0.5)), seed=seed)
    cur = impose_dvv(ref, t, dvv_true)
    if snr is not None:
        ccfs = daily_ccfs(t, [ref], [np.array([dvv_true])], fs=fs, snr=snr, seed=seed)
        cur = ccfs[0]
    rec, cc = measure_stretching(
        cur[None, :], ref, t, band=band, fs=fs, window=window, eps_max=eps_max
    )
    return float(rec[0]), float(cc[0])


@pytest.mark.parametrize("dvv_true", [0.001, 0.01, 0.02, 0.03, 0.04, 0.05])
def test_bias_vs_epsilon_magnitude(dvv_true):
    rec, cc = _recover(dvv_true)
    bias = rec - dvv_true
    print(
        f"eps sweep: dvv_true={dvv_true:+.4f} recovered={rec:+.6f} bias={bias:+.2e} cc={cc:.4f}"
    )
    assert abs(bias) < 5e-4


@pytest.mark.parametrize("fs", [20.0, 50.0, 100.0, 200.0])
def test_bias_vs_sampling_interval(fs):
    rec, cc = _recover(0.02, fs=fs)
    bias = rec - 0.02
    print(f"fs sweep: fs={fs:g} recovered={rec:+.6f} bias={bias:+.2e} cc={cc:.4f}")
    assert abs(bias) < 1.5e-3


@pytest.mark.parametrize(
    "window", [(3.0, 12.0), (8.0, 35.0), (5.0, 45.0), (20.0, 45.0)]
)
def test_bias_vs_window_position_and_length(window):
    rec, cc = _recover(0.02, window=window)
    bias = rec - 0.02
    print(
        f"window sweep: window={window} recovered={rec:+.6f} bias={bias:+.2e} cc={cc:.4f}"
    )
    assert abs(bias) < 2e-3


@pytest.mark.parametrize("band", [(0.2, 0.8), (0.3, 2.0), (1.0, 4.0), (3.0, 8.0)])
def test_bias_vs_bandwidth(band):
    window = (8.0, 35.0) if band[1] <= 2.0 else (3.0, 12.0)
    rec, cc = _recover(0.02, band=band, window=window)
    bias = rec - 0.02
    print(f"band sweep: band={band} recovered={rec:+.6f} bias={bias:+.2e} cc={cc:.4f}")
    assert abs(bias) < 3e-3


@pytest.mark.parametrize("snr", [1.0, 3.0, 8.0, 20.0])
def test_bias_vs_additive_noise(snr):
    rec, cc = _recover(0.02, snr=snr, seed=11)
    bias = rec - 0.02
    print(f"noise sweep: snr={snr:g} recovered={rec:+.6f} bias={bias:+.2e} cc={cc:.4f}")
    # Noise widens scatter, not bias, for the stretching estimator; allow more
    # slack at low SNR since a single noisy day is being measured.
    assert abs(bias) < (0.02 if snr < 2 else 0.01)


# ---------------------------------------------------------------------------
# 5. eps_to_dvv / dvv_to_epsilon: inverses + domain guards
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("eps", [-0.5, -0.1, -0.01, 0.0, 0.01, 0.1, 0.5])
def test_eps_dvv_round_trip(eps):
    dvv = eps_to_dvv(eps)
    assert dvv_to_epsilon(dvv) == pytest.approx(eps, abs=1e-12)


def test_eps_to_dvv_domain_guard():
    with pytest.raises(ValueError):
        eps_to_dvv(-1.0)
    with pytest.raises(ValueError):
        eps_to_dvv(-1.5)


def test_dvv_to_epsilon_domain_guard():
    with pytest.raises(ValueError):
        dvv_to_epsilon(-1.0)
    with pytest.raises(ValueError):
        dvv_to_epsilon(-2.0)


def test_eps_to_dvv_matches_first_order_only_for_small_eps():
    """dv/v = -eps is a first-order approximation, not exact; the deviation
    from the exact map is eps^2/(1+eps) ~ +eps^2 for small eps (exact =
    -eps/(1+eps) = -eps + eps^2 - eps^3 + ... = approx + eps^2 - ...)."""
    eps = np.array([0.001, 0.01, 0.02, 0.04])
    exact = eps_to_dvv(eps)
    approx = -eps
    deviation = exact - approx
    assert np.allclose(deviation, eps**2 / (1.0 + eps), atol=1e-10)


# ---------------------------------------------------------------------------
# 6. Common valid-support window: no silent extrapolation
# ---------------------------------------------------------------------------
@contextlib.contextmanager
def warnings_as_errors():
    with _warnings_module.catch_warnings():
        _warnings_module.simplefilter("error")
        yield


def test_stretch_window_shrinks_and_warns_when_unsafe():
    t = np.arange(-500, 501) / 50.0  # +/-10 s
    with pytest.warns(UserWarning, match="shrunk"):
        sel, (w0, w1) = _stretch_window(t, (2.0, 9.8), eps_max=0.06, branch="both")
    assert w1 < 9.8
    assert w1 * 1.06 <= 10.0 + 1e-9


def test_stretch_window_no_warning_when_safe():
    t = np.arange(-2500, 2501) / 50.0  # +/-50 s
    with warnings_as_errors():
        sel, (w0, w1) = _stretch_window(t, WINDOW, eps_max=0.06, branch="both")
    assert (w0, w1) == WINDOW


def test_stretch_window_raises_if_no_window_fits():
    t = np.arange(-100, 101) / 50.0  # +/-2 s
    with pytest.raises(ValueError):
        _stretch_window(t, (5.0, 10.0), eps_max=0.06, branch="both")


# ---------------------------------------------------------------------------
# 7. measure_stretching_trailing matches the day-by-day loop it replaces
# ---------------------------------------------------------------------------
def test_trailing_matches_day_by_day_loop():
    """Documented contract: numerically equivalent (float rounding) to
    calling measure_stretching day by day against the trailing mean."""
    s = Synth()
    days = np.arange(0, 200)
    truth = 0.005 * np.sin(2 * np.pi * days / 60) + 0.01 * (days > 120)
    ccfs = daily_ccfs(s.t, [s.ref], [truth], fs=s.fs, snr=8.0, seed=5)

    ref_days = 30
    dvv_vec, cc_vec = measure_stretching_trailing(
        ccfs, s.t, band=BAND, fs=FS, window=WINDOW, ref_days=ref_days, eps_max=0.06
    )
    for d in (50, 100, 130, 150, 190):
        ref = ccfs[d - ref_days : d].mean(axis=0)
        dvv_loop, cc_loop = measure_stretching(
            ccfs[d], ref, s.t, band=BAND, fs=FS, window=WINDOW, eps_max=0.06
        )
        assert dvv_vec[d] == pytest.approx(dvv_loop[0], abs=1e-10)
        assert cc_vec[d] == pytest.approx(cc_loop[0], abs=1e-10)
