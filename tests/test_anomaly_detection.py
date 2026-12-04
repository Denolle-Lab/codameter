"""Phase 5 transient detector and Ljung-Box test.

The detector used to score each sample against a centred rolling window.
A box or a step then entered its own mean and standard deviation, and with
the Phase 5 defaults no box was detected at any amplitude up to 1000 sigma.
These tests pin the trailing-baseline behaviour.
"""
from __future__ import annotations

import json
import warnings

import numpy as np
import pandas as pd
import pytest
from codameter.anomaly.detection import (
    _lag1_autocorr,
    detect_anomalies,
    ljung_box_test,
    transient_segments,
)
from scipy import stats

N_SAMPLES = 600
ONSET = 300


def _ar1(rng: np.random.Generator, phi: float, n: int) -> np.ndarray:
    e = rng.standard_normal(n)
    x = np.empty(n)
    x[0] = e[0] / np.sqrt(1.0 - phi**2)
    for k in range(1, n):
        x[k] = phi * x[k - 1] + e[k]
    return x


def _overlaps(seg, start: int, stop: int) -> bool:
    return seg.onset_index < stop and seg.end_index >= start


class TestTransientSegments:
    @pytest.mark.parametrize("length", [7, 30, 90])
    def test_ten_sigma_box_detected(self, length):
        rng = np.random.default_rng(0)
        for _ in range(50):
            x = rng.standard_normal(N_SAMPLES)
            x[ONSET : ONSET + length] += 10.0
            with warnings.catch_warnings():
                warnings.simplefilter("error")
                segs = transient_segments(x)
            hits = [s for s in segs if _overlaps(s, ONSET, ONSET + length)]
            assert len(hits) == 1
            seg = hits[0]
            assert seg.sign == 1
            assert abs(seg.onset_index - ONSET) <= 1
            assert abs(seg.duration_samples - length) <= 2
            assert seg.peak_zscore > 5.0

    def test_no_opposite_segment_after_box(self):
        """The return to the pre-event level is not a second transient."""
        rng = np.random.default_rng(1)
        for _ in range(50):
            x = rng.standard_normal(N_SAMPLES)
            x[ONSET : ONSET + 90] += 10.0
            segs = transient_segments(x)
            assert [s.sign for s in segs] == [1]

    def test_step_is_one_segment_to_the_end(self):
        rng = np.random.default_rng(2)
        x = rng.standard_normal(N_SAMPLES)
        x[ONSET:] -= 10.0
        segs = transient_segments(x)
        assert len(segs) == 1
        assert segs[0].sign == -1
        assert abs(segs[0].onset_index - ONSET) <= 1
        assert segs[0].end_index >= N_SAMPLES - 3

    def test_white_noise_false_alarm_rate_bounded(self):
        rng = np.random.default_rng(3)
        flagged = 0
        for _ in range(200):
            with warnings.catch_warnings():
                warnings.simplefilter("error")
                segs = transient_segments(rng.standard_normal(N_SAMPLES))
            flagged += len(segs) > 0
        # Expected rate is far below 1 %; allow 2 of 200.
        assert flagged <= 2

    def test_nan_samples_do_not_break_detection(self):
        rng = np.random.default_rng(4)
        x = rng.standard_normal(N_SAMPLES)
        x[ONSET : ONSET + 30] += 10.0
        x[100:110] = np.nan
        segs = transient_segments(x)
        assert len(segs) == 1
        assert abs(segs[0].onset_index - ONSET) <= 1

    def test_autocorrelated_residual_warns(self):
        rng = np.random.default_rng(5)
        with pytest.warns(UserWarning, match="lag-1 autocorrelation outside"):
            transient_segments(_ar1(rng, 0.8, N_SAMPLES))

    @pytest.mark.parametrize("onset", [292, 876])
    def test_early_step_detected_with_correct_sign(self, onset):
        """A step in the first third of a long record is found at its onset.

        Samples with a short history used to be scored against the median
        of the whole series, which a step past mid-record sets to the
        post-step level. The start of the record was then flagged with the
        wrong sign and the step itself was never tested.
        """
        rng = np.random.default_rng(9)
        for _ in range(20):
            x = rng.standard_normal(2920)
            x[onset:] -= 10.0
            segs = transient_segments(x)
            assert len(segs) == 1
            assert segs[0].sign == -1
            assert abs(segs[0].onset_index - onset) <= 1
            assert segs[0].end_index >= 2917

    def test_short_history_is_not_scored(self):
        """A step at sample 15 is reported from sample 22, never at 0."""
        rng = np.random.default_rng(10)
        for _ in range(20):
            x = rng.standard_normal(N_SAMPLES)
            x[15:] += 10.0
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                segs = transient_segments(x)
            assert len(segs) == 1
            assert segs[0].sign == 1
            assert segs[0].onset_index == 22

    def test_nan_inside_box_does_not_split_it(self):
        rng = np.random.default_rng(11)
        for _ in range(20):
            x = rng.standard_normal(N_SAMPLES)
            x[ONSET : ONSET + 60] += 10.0
            x[ONSET + 30] = np.nan
            segs = transient_segments(x)
            assert len(segs) == 1
            assert abs(segs[0].onset_index - ONSET) <= 1
            assert segs[0].end_index >= ONSET + 58

    def test_moderate_step_is_one_segment(self):
        """A 5 sigma step is not split at each sample that dips inside."""
        rng = np.random.default_rng(12)
        n_segments = []
        for _ in range(100):
            x = rng.standard_normal(N_SAMPLES)
            x[ONSET:] += 5.0
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                n_segments.append(len(transient_segments(x)))
        counts = np.bincount(n_segments, minlength=3)
        # Rerun at seed 12: 5 missed, 93 single, 2 split in two.
        assert counts[1] >= 90
        assert max(n_segments) <= 2

    @pytest.mark.parametrize("dip", [1, 3, 4, 6])
    def test_segment_closes_when_most_of_next_window_is_inside(self, dip):
        """The docstring rule: with min_length 7, an isolated dip of up to
        3 samples back inside the threshold keeps one segment; a dip of 4
        or more (fewer than min_length in a row) closes it."""
        rng = np.random.default_rng(2026)
        x = rng.standard_normal(N_SAMPLES)
        x[ONSET : ONSET + 100] += 10.0
        x[ONSET + 40 : ONSET + 40 + dip] = 0.0
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            segs = transient_segments(x, min_length=7)
        spans = [(s.onset_index, s.end_index) for s in segs]
        if dip <= 3:
            assert spans == [(ONSET, ONSET + 99)]
        else:
            assert spans == [(ONSET, ONSET + 39), (ONSET + 40 + dip, ONSET + 99)]

    def test_negative_guard_rejected(self):
        with pytest.raises(ValueError, match="guard"):
            transient_segments(np.zeros(100), guard=-1)

    @pytest.mark.parametrize("guard", [2.5, True])
    def test_non_integer_guard_rejected(self, guard):
        with pytest.raises(TypeError, match="guard"):
            transient_segments(np.zeros(100), guard=guard)


class TestDetectAnomalies:
    def test_phase5_defaults_detect_box_with_timestamps(self):
        rng = np.random.default_rng(6)
        idx = pd.date_range("2020-01-01", periods=N_SAMPLES, freq="D")
        x = rng.standard_normal(N_SAMPLES)
        x[ONSET : ONSET + 30] += 10.0
        report = detect_anomalies(pd.Series(x, index=idx))
        assert report.n_transients == 1
        seg = report.transients[0]
        assert abs((seg.onset_time - idx[ONSET]).days) <= 1
        assert report.metadata["guard"] == 7
        assert report.metadata["baseline"] == "trailing_median_mad"
        assert abs(report.metadata["residual_lag1_autocorr"]) < 0.3

    def test_metadata_reaches_json(self):
        rng = np.random.default_rng(13)
        x = rng.standard_normal(N_SAMPLES)
        x[ONSET : ONSET + 30] += 10.0
        d = detect_anomalies(x, n_fitted=2).to_dict()
        meta = json.loads(json.dumps(d, allow_nan=False))["metadata"]
        assert meta["guard"] == 7
        assert meta["n_fitted"] == 2
        assert meta["baseline"] == "trailing_median_mad"
        assert isinstance(d["metadata"]["residual_lag1_autocorr"], float)
        assert not isinstance(d["metadata"]["residual_lag1_autocorr"], np.floating)

    def test_correlation_warning_points_at_caller(self):
        rng = np.random.default_rng(14)
        with pytest.warns(UserWarning, match="lag-1") as record:
            detect_anomalies(_ar1(rng, 0.8, N_SAMPLES))
        assert record[0].filename == __file__


class TestLag1Autocorr:
    def test_gaps_keep_value_in_unit_interval(self):
        """Gaps used to inflate the value by (finite samples / pairs).

        This series has 9 finite samples and 2 adjacent pairs, and the
        old estimator returned 2.0.
        """
        nan = np.nan
        x = np.array([1.0, 1.0, nan, 0, nan, 0, nan, 0, nan, 0, nan, -1.0, -1.0])
        assert _lag1_autocorr(x) == pytest.approx(1.0)

    def test_random_gappy_series_bounded(self):
        rng = np.random.default_rng(21)
        vals = []
        for _ in range(2000):
            n = int(rng.integers(4, 30))
            y = rng.standard_normal(n)
            y[rng.random(n) < rng.random()] = np.nan
            vals.append(_lag1_autocorr(y))
        vals = np.array(vals)
        vals = vals[np.isfinite(vals)]
        assert np.all(np.abs(vals) <= 1.0 + 1e-12)

    def test_gap_free_ar1_matches_sample_autocorrelation(self):
        rng = np.random.default_rng(22)
        x = _ar1(rng, 0.8, N_SAMPLES)
        d = x - x.mean()
        ref = np.dot(d[1:], d[:-1]) / np.dot(d, d)
        assert _lag1_autocorr(x) == pytest.approx(ref, abs=0.01)


class TestLjungBox:
    def test_n_fitted_reduces_degrees_of_freedom(self):
        rng = np.random.default_rng(7)
        r = _ar1(rng, 0.2, 400)
        q0, p0 = ljung_box_test(r, n_lags=20)
        q2, p2 = ljung_box_test(r, n_lags=20, n_fitted=2)
        assert q2 == q0
        assert p0 == pytest.approx(1.0 - stats.chi2.cdf(q0, df=20))
        assert p2 == pytest.approx(1.0 - stats.chi2.cdf(q0, df=18))
        assert p2 < p0

    @pytest.mark.parametrize("n_fitted", [-1, 20, 25])
    def test_invalid_n_fitted_rejected(self, n_fitted):
        with pytest.raises(ValueError, match="n_fitted"):
            ljung_box_test(
                np.random.default_rng(8).standard_normal(400), n_fitted=n_fitted
            )

    @pytest.mark.parametrize("n_fitted", [1.5, True])
    def test_non_integer_n_fitted_rejected(self, n_fitted):
        with pytest.raises(TypeError, match="n_fitted"):
            ljung_box_test(
                np.random.default_rng(8).standard_normal(400), n_fitted=n_fitted
            )
