"""Robustness of the estimators to out-of-range processing choices.

An agent under evaluation can propose any config. Out-of-range coda windows must
give NaN (an invalid measurement), never a crash and never a silent zero.

The config-validation, scorer and prompt tests that need the golden cases moved
to the private codameter-testbench package with ``codameter.golden``.
"""

from __future__ import annotations

import numpy as np
import pytest

from codameter.synthetic_demo import (
    METHODS,
    clip_coda_window,
    daily_ccfs,
    make_coda,
    measure,
    measure_inversion,
    measure_stretching_trailing,
)

ESTIMATORS = sorted(METHODS)
FS = 20.0
BAND = (0.5, 2.0)


@pytest.fixture(scope="module")
def small_record():
    """Six days of synthetic CCFs on a +/-20 s lag axis (fast to measure)."""
    t, coda = make_coda(maxlag_s=20.0, fs=FS, band=(0.2, 5.0), t_coda_s=6.0, seed=3)
    truth = np.linspace(0.0, 0.004, 6)
    ccfs = daily_ccfs(t, [coda], [truth], fs=FS, snr=20.0, gen_band=(0.2, 5.0),
                      seed=4)
    return t, ccfs, coda


# ---------------------------------------------------------------------------
# 1. Estimators
# ---------------------------------------------------------------------------
def test_clip_coda_window():
    t = np.arange(-200, 201) / 10.0        # +/- 20 s
    assert clip_coda_window(t, (5, 30)) == (5.0, 20.0)
    assert clip_coda_window(t, (-3, 8)) == (0.0, 8.0)
    assert clip_coda_window(t, (25, 40)) is None
    assert clip_coda_window(t, (8, 5)) is None
    assert clip_coda_window(t, ("a", 5)) is None
    assert clip_coda_window(t, (np.nan, 5)) is None


@pytest.mark.parametrize("name", ESTIMATORS)
def test_window_past_end_is_clipped_not_crashing(name, small_record):
    # Window runs 10 s past the end of the lag axis (the MWCS/WCC crash case).
    t, ccfs, coda = small_record
    dvv = measure(name, ccfs, coda, t, band=BAND, fs=FS, window=(4.0, 30.0))
    assert dvv.shape == (ccfs.shape[0],)
    assert np.all(np.isfinite(dvv)), name


@pytest.mark.parametrize("name", ESTIMATORS)
@pytest.mark.parametrize("window", [(25.0, 40.0), (12.0, 8.0), (-9.0, -2.0)])
def test_window_outside_record_gives_nan(name, window, small_record):
    # Entirely outside the record, reversed, or wholly on negative lapse: NaN
    # for every day, never 0 and never an exception.
    t, ccfs, coda = small_record
    dvv = measure(name, ccfs, coda, t, band=BAND, fs=FS, window=window)
    assert dvv.shape == (ccfs.shape[0],)
    assert np.all(np.isnan(dvv)), (name, window, dvv)


@pytest.mark.parametrize("name", ["MWCS", "WCC"])
def test_too_few_subwindows_gives_nan(name, small_record):
    # A 7 s window holds fewer than MIN_SUBWINDOWS 6 s sub-windows at 3 s step.
    t, ccfs, coda = small_record
    dvv = measure(name, ccfs, coda, t, band=BAND, fs=FS, window=(13.0, 20.0))
    assert np.all(np.isnan(dvv))


def test_inversion_reference_window_outside_record(small_record):
    t, ccfs, _ = small_record
    big = np.repeat(ccfs, 6, axis=0)        # 36 days, enough for weekly blocks
    out = measure_inversion(big, t, band=BAND, fs=FS, window=(25.0, 40.0))
    assert np.all(np.isnan(out))


@pytest.mark.parametrize("window", [(25.0, 40.0), (12.0, 8.0), (-9.0, -2.0)])
def test_moving_reference_window_outside_record_gives_nan(window, small_record):
    # The vectorized moving-reference fast path must clip like the others.
    t, ccfs, _ = small_record
    dvv, cc = measure_stretching_trailing(ccfs, t, band=BAND, fs=FS, window=window,
                                          ref_days=3)
    assert np.all(np.isnan(dvv)) and np.all(np.isnan(cc)), (window, dvv)


def test_moving_reference_window_past_end_is_clipped(small_record):
    t, ccfs, _ = small_record
    dvv, _ = measure_stretching_trailing(ccfs, t, band=BAND, fs=FS,
                                         window=(4.0, 30.0), ref_days=3)
    assert np.all(np.isnan(dvv[:3])) and np.all(np.isfinite(dvv[3:]))
