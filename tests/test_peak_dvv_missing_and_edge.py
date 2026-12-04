"""Missing days and grid-edge peaks in the stretching peak pick.

A missing day (a NaN row in the CCF matrix) must come back as NaN, never as a
finite dv/v. Before the fix, ``np.argmax`` of an all-NaN CC row returned
column 0, so the missing day read as ``eps_to_dvv(-eps_max)`` (+6.383 % at
``eps_max = 0.06``), and the trailing-reference cumulative sum carried the
NaN into every later reference, so every later epoch read the same value.
"""

from __future__ import annotations

import warnings

import numpy as np
import pytest
from codameter import deviations as D
from codameter.synthetic_demo import (
    Synth,
    _trailing_stack,
    daily_ccfs,
    dvv_search_bounds,
    eps_to_dvv,
    measure_stretching_trailing,
    peak_dvv,
)

BAND = (0.3, 2.0)
WINDOW = (8.0, 35.0)
FS = 50.0
EPS_MAX = 0.06
EDGE_DVV = float(eps_to_dvv(-EPS_MAX))  # +6.383 %, the value a NaN row used to get


@pytest.fixture(scope="module")
def gappy():
    s = Synth()
    days = np.arange(0, 160)
    truth = 0.004 * np.sin(2 * np.pi * days / 50)
    ccfs = daily_ccfs(s.t, [s.ref], [truth], fs=s.fs, snr=8.0, seed=11)
    gap = ccfs.copy()
    gap[80] = np.nan
    return s, truth, ccfs, gap


# ---------------------------------------------------------------------------
# C2: non-finite rows return NaN
# ---------------------------------------------------------------------------
def test_peak_dvv_nonfinite_row_returns_nan():
    es = np.linspace(-EPS_MAX, EPS_MAX, 161)
    good = np.exp(-(((es - 0.01) / 0.005) ** 2))
    one_nan = good.copy()
    one_nan[40] = np.nan
    cc = np.vstack([good, np.full_like(good, np.nan), one_nan])
    dvv, pk = peak_dvv(es, cc)
    assert dvv[0] == pytest.approx(float(eps_to_dvv(0.01)), abs=1e-4)
    assert pk[0] == pytest.approx(1.0, abs=5e-3)
    assert np.isnan(dvv[1:]).all() and np.isnan(pk[1:]).all()


def test_trailing_reference_survives_one_missing_day(gappy):
    s, truth, ccfs, gap = gappy
    kw = dict(band=BAND, fs=FS, window=WINDOW, ref_days=30, eps_max=EPS_MAX)
    clean, _ = measure_stretching_trailing(ccfs, s.t, **kw)
    dvv, cc = measure_stretching_trailing(gap, s.t, **kw)
    assert np.isnan(dvv[80]) and np.isnan(cc[80])
    later = np.r_[81:160]
    assert np.isfinite(dvv[later]).all() and np.isfinite(cc[later]).all()
    assert not np.isclose(dvv[later], EDGE_DVV).any()
    # Days before the gap are bit-identical; days whose reference window has
    # passed the gap differ only by cumulative-sum rounding.
    np.testing.assert_array_equal(dvv[:80], clean[:80])
    np.testing.assert_allclose(dvv[111:], clean[111:], rtol=0, atol=1e-12)
    # Days whose window holds the gap use 29 of 30 days: still close to clean.
    np.testing.assert_allclose(dvv[81:111], clean[81:111], atol=2e-4)


def test_trailing_reference_long_gap_obeys_min_frac(gappy):
    s, truth, ccfs, _ = gappy
    gap = ccfs.copy()
    gap[60:80] = np.nan  # 20 of the 30 reference days missing for day 80
    kw = dict(band=BAND, fs=FS, window=WINDOW, ref_days=30, eps_max=EPS_MAX)
    dvv, _ = measure_stretching_trailing(gap, s.t, min_frac=0.5, **kw)
    assert np.isnan(dvv[80])  # 10 < ceil(0.5 * 30) days with data
    assert np.isnan(dvv[94])  # 14 days with data
    assert np.isfinite(dvv[95])  # 15 days with data
    dvv0, _ = measure_stretching_trailing(gap, s.t, min_frac=0.0, **kw)
    assert np.isfinite(dvv0[80])
    with pytest.raises(ValueError):
        measure_stretching_trailing(gap, s.t, min_frac=1.5, **kw)


def test_trailing_stack_skips_missing_day(gappy):
    _, _, ccfs, gap = gappy
    k = 10
    out = _trailing_stack(gap, k)
    for d in (79, 80, 81, 85, 89, 90):
        rows = gap[max(0, d - k + 1) : d + 1]
        rows = rows[np.isfinite(rows).all(axis=1)]
        np.testing.assert_allclose(out[d], rows.mean(axis=0), rtol=0, atol=1e-12)
    assert np.isfinite(out[80:]).all()
    # Without gaps the result is unchanged.
    np.testing.assert_array_equal(_trailing_stack(ccfs, k)[:80], out[:80])
    # A gap longer than (1 - min_frac) * k leaves the stack missing.
    long_gap = ccfs.copy()
    long_gap[50:58] = np.nan
    assert np.isnan(_trailing_stack(long_gap, k, min_frac=0.5)[57]).all()
    assert np.isfinite(_trailing_stack(long_gap, k, min_frac=0.2)[57]).all()


@pytest.mark.parametrize("reference", ["fixed", "moving"])
def test_run_pipeline_missing_day_gate_false_is_nan(gappy, reference):
    """Missing day with gate=False yields NaN, not +6.38 %."""
    s, truth, _, gap = gappy
    cfg = dict(D.BASELINE, reference=reference, stack=1, gate=False)
    dvv, valid = D.run_pipeline(gap, s.t, s.fs, cfg, eps_max=EPS_MAX)
    assert np.isnan(dvv[80]) and not valid[80]
    assert not np.isclose(dvv[valid], EDGE_DVV).any()
    assert valid[81:].all()


# ---------------------------------------------------------------------------
# C3: grid-edge flags, edge guard and search bounds
# ---------------------------------------------------------------------------
ES03 = np.linspace(-0.03, 0.03, 241)


def _edge_image():
    """Rows peaked at column 0, at the last column, at column 2, and inside."""
    n = ES03.size
    cc = np.zeros((4, n))
    cc[0, 0] = 1.0
    cc[1, -1] = 1.0
    cc[2, 2] = 1.0
    cc[3, :] = np.exp(-(((ES03 - 0.01) / 0.004) ** 2))
    return cc


def test_dvv_search_bounds_are_asymmetric():
    lo, hi = dvv_search_bounds(0.03)
    assert lo == pytest.approx(-0.029126, abs=1e-6)
    assert hi == pytest.approx(0.030928, abs=1e-6)
    with pytest.raises(ValueError):
        dvv_search_bounds(0.0)


def test_peak_dvv_default_unchanged_at_edges():
    cc = _edge_image()
    dvv, pk = peak_dvv(ES03, cc)
    lo, hi = dvv_search_bounds(0.03)
    assert dvv[0] == pytest.approx(hi, abs=1e-12)  # column 0 -> +3.093 %
    assert dvv[1] == pytest.approx(lo, abs=1e-12)  # last column -> -2.913 %
    np.testing.assert_array_equal(pk, [1.0, 1.0, 1.0, cc[3].max()])


def test_peak_dvv_flags_column_0_and_last_column():
    cc = _edge_image()
    dvv, pk, flags = peak_dvv(ES03, cc, return_flags=True)
    np.testing.assert_array_equal(flags["at_edge"], [True, True, False, False])
    np.testing.assert_array_equal(dvv, peak_dvv(ES03, cc)[0])


def test_peak_dvv_edge_guard_masks_in_eps():
    cc = _edge_image()
    dvv, pk, flags = peak_dvv(ES03, cc, edge_guard=1, return_flags=True)
    assert np.isnan(dvv[:2]).all() and np.isfinite(dvv[2:]).all()
    np.testing.assert_array_equal(pk[:2], [1.0, 1.0])  # peak CC is kept
    dvv3, _, flags3 = peak_dvv(ES03, cc, edge_guard=3, return_flags=True)
    np.testing.assert_array_equal(flags3["at_edge"], [True, True, True, False])
    assert np.isnan(dvv3[:3]).all() and np.isfinite(dvv3[3])
    with pytest.raises(ValueError):
        peak_dvv(ES03, cc, edge_guard=-1)


def test_peak_dvv_second_peak_ratio():
    n = ES03.size
    two = np.exp(-(((ES03 - 0.01) / 0.002) ** 2))
    two += 0.8 * np.exp(-(((ES03 + 0.01) / 0.002) ** 2))
    one = np.exp(-(((ES03 - 0.01) / 0.004) ** 2))
    cc = np.vstack([two, one, np.full(n, np.nan)])
    _, _, flags = peak_dvv(ES03, cc, return_flags=True)
    r = flags["second_peak_ratio"]
    assert r[0] == pytest.approx(0.8, abs=1e-3)
    assert np.isnan(r[1]) and np.isnan(r[2])
    assert not flags["at_edge"][2]


def test_peak_dvv_second_peak_ratio_nan_for_nonpositive_peak():
    # A zero peak CC used to give -inf (with a divide-by-zero warning) and a
    # negative one a ratio above 1; both are NaN now.
    zero = -np.ones(ES03.size)
    zero[40], zero[20] = 0.0, -0.5
    neg = -np.ones(ES03.size)
    neg[40], neg[20] = -0.2, -0.5
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        _, pk, flags = peak_dvv(ES03, np.vstack([zero, neg]), return_flags=True)
    np.testing.assert_array_equal(pk, [0.0, -0.2])
    assert np.isnan(flags["second_peak_ratio"]).all()


@pytest.mark.parametrize("name", ["stretching (TS)", "MWCS"])
@pytest.mark.parametrize("min_frac", [-0.1, 1.5])
def test_moving_reference_rejects_min_frac_out_of_range(gappy, name, min_frac):
    s, _, ccfs, _ = gappy
    with pytest.raises(ValueError, match="min_frac"):
        D._moving_reference(
            name,
            ccfs[:40],
            s.t,
            band=BAND,
            fs=FS,
            window=WINDOW,
            ref_days=30,
            min_frac=min_frac,
        )


@pytest.mark.parametrize("k", [1, 10])
@pytest.mark.parametrize("min_frac", [-0.1, 1.5])
def test_trailing_stack_rejects_min_frac_out_of_range(gappy, k, min_frac):
    """min_frac is checked with or without stacking (k = 1 used to skip it)."""
    _, _, ccfs, _ = gappy
    with pytest.raises(ValueError, match="min_frac"):
        _trailing_stack(ccfs[:40], k, min_frac=min_frac)


def test_trailing_stack_no_stacking_partial_nan_row_is_missing(gappy):
    """With k = 1 a row with any non-finite sample comes back all-NaN."""
    _, _, ccfs, _ = gappy
    # Gap-free input is returned as is.
    assert _trailing_stack(ccfs, 1) is ccfs
    part = ccfs[:40].copy()
    part[7, 100] = np.nan
    part[9, 3] = np.inf
    out = _trailing_stack(part, 1)
    assert np.isnan(out[[7, 9]]).all()
    keep = np.setdiff1d(np.arange(40), [7, 9])
    np.testing.assert_array_equal(out[keep], part[keep])
    assert np.isinf(part[9, 3])  # the input is not modified
