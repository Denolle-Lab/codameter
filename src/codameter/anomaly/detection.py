r"""
Anomaly detection on the Phase 4 residual.

Two complementary tests are run:

1. **Whiteness test** — Ljung-Box Q on the residual autocorrelation. A small
   p-value (e.g. <0.01) indicates that the residual contains structure the
   forward model failed to capture.
2. **Transient detection** — segments of contiguous samples where the
   residual departs from a trailing robust baseline by more than a
   threshold (default 3 sigma) for a minimum duration (default 7 samples).
   The baseline is the median of the previous ``rolling_window`` samples,
   with a MAD scale, and it stops ``guard`` samples before the sample
   under test. A segment closes when most of the next ``min_length``
   samples are back inside the threshold. Samples inside a detected
   segment are left out of later baselines. Each segment is summarised by
   onset time, amplitude, and duration.

Outputs are bundled in :class:`AnomalyReport`, which also records the
overall p-value and the count of detected transient segments.

References
----------
- Ljung, G. M., & Box, G. E. P. (1978). On a measure of lack of fit in time
  series models. *Biometrika*, 65(2), 297-303.
- Brodsky, B., & Darkhovsky, B. (1993). *Nonparametric methods in change-
  point problems*. Springer.
"""
from __future__ import annotations

import math
import operator
import warnings
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd
from scipy import stats

#: Factor converting a median absolute deviation to a Gaussian sigma.
_MAD_TO_SIGMA = 1.4826

#: Lag-1 residual autocorrelation above which :func:`transient_segments`
#: warns that a fixed z threshold over-flags. With the defaults, 600-sample
#: AR(1) series with no transient are flagged in 2 of 200 draws at
#: phi = 0.5 and in 115 of 200 draws at phi = 0.8 (seed 12345).
LAG1_AUTOCORR_WARN = 0.3


def _json_value(v: Any) -> Any:
    """``v`` as a JSON-native value: numpy scalars to Python, NaN to None."""
    if isinstance(v, np.generic):
        v = v.item()
    if isinstance(v, float) and not math.isfinite(v):
        return None
    return v


@dataclass
class TransientSegment:
    """One contiguous transient anomaly."""

    onset_index: int
    end_index: int
    onset_time: pd.Timestamp | None
    end_time: pd.Timestamp | None
    duration_samples: int
    peak_amplitude: float
    peak_zscore: float
    sign: int  # +1 or -1


@dataclass
class AnomalyReport:
    """Output of :func:`detect_anomalies`."""

    whiteness_pvalue: float
    whiteness_lags: int
    whiteness_q: float
    n_transients: int
    transients: list[TransientSegment] = field(default_factory=list)
    residual_std: float = 0.0
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def passes_whiteness(self) -> bool:
        """True if residuals are statistically indistinguishable from white."""
        return self.whiteness_pvalue >= 0.01

    def to_dict(self) -> dict[str, Any]:
        return {
            "whiteness_pvalue": float(self.whiteness_pvalue),
            "whiteness_lags": int(self.whiteness_lags),
            "whiteness_q": float(self.whiteness_q),
            "n_transients": int(self.n_transients),
            "passes_whiteness": bool(self.passes_whiteness),
            "residual_std": float(self.residual_std),
            "transients": [
                {
                    "onset_index": int(t.onset_index),
                    "end_index": int(t.end_index),
                    "onset_time": str(t.onset_time) if t.onset_time else None,
                    "end_time": str(t.end_time) if t.end_time else None,
                    "duration_samples": int(t.duration_samples),
                    "peak_amplitude": float(t.peak_amplitude),
                    "peak_zscore": float(t.peak_zscore),
                    "sign": int(t.sign),
                }
                for t in self.transients
            ],
            "metadata": {k: _json_value(v) for k, v in self.metadata.items()},
        }


def ljung_box_test(
    residuals: np.ndarray,
    *,
    n_lags: int = 20,
    n_fitted: int = 0,
) -> tuple[float, float]:
    r"""Compute the Ljung-Box Q statistic and its p-value.

    .. math::
        Q = n(n+2) \sum_{k=1}^{m} \frac{\hat\rho_k^2}{n-k}

    Under :math:`H_0` (residuals are white),
    :math:`Q \sim \chi^2_{m - n_{\rm fitted}}`.

    Parameters
    ----------
    residuals
        1-D residual series.
    n_lags
        Number of autocorrelation lags to include.
    n_fitted
        Number of time-series model parameters estimated from the series
        itself, for example ``p + q`` for an ARMA(p, q) noise model
        (Ljung & Box, 1978). The chi-square degrees of freedom are
        ``n_lags - n_fitted``. Leave at 0 for residuals of a regression on
        external forcings; the regression coefficients are not ARMA
        parameters.

    Returns
    -------
    (Q, pvalue)
    """
    n_fitted = _as_count("n_fitted", n_fitted)
    if not 0 <= n_fitted < n_lags:
        raise ValueError(
            f"n_fitted must satisfy 0 <= n_fitted < n_lags ({n_lags}); "
            f"got {n_fitted}"
        )
    r = np.asarray(residuals, dtype=float)
    r = r[np.isfinite(r)]
    n = len(r)
    if n < 2 * n_lags:
        raise ValueError(f"Need at least 2 * n_lags samples ({2 * n_lags}); got {n}")
    r = r - r.mean()
    var = np.dot(r, r)
    if var == 0:
        return 0.0, 1.0
    Q = 0.0
    for k in range(1, n_lags + 1):
        rho_k = float(np.dot(r[k:], r[:-k]) / var)
        Q += rho_k**2 / (n - k)
    Q *= n * (n + 2)
    p = float(1.0 - stats.chi2.cdf(Q, df=n_lags - n_fitted))
    return float(Q), p


def rolling_zscore(
    series: np.ndarray | pd.Series,
    *,
    window: int = 30,
    min_periods: int | None = None,
) -> np.ndarray:
    """Rolling z-score: ``(x - mean_w) / std_w``.

    Edges are NaN-padded with the global stats. Handles all-zero windows.

    The window is centred, so a step or a box lasting more than a few
    samples enters its own mean and standard deviation and its z-score
    stays below 3. Do not use it to detect transients;
    :func:`transient_segments` uses a trailing baseline instead.
    """
    s = pd.Series(np.asarray(series, dtype=float))
    if min_periods is None:
        min_periods = max(window // 2, 1)
    mu = s.rolling(window, min_periods=min_periods, center=True).mean()
    sd = s.rolling(window, min_periods=min_periods, center=True).std(ddof=1)
    sd_global = float(s.std(ddof=1)) or 1.0
    sd = sd.fillna(sd_global).replace(0.0, sd_global)
    mu = mu.fillna(float(s.mean()))
    return ((s - mu) / sd).to_numpy()


def _robust_location_scale(x: np.ndarray) -> tuple[float, float]:
    """Median and MAD-based sigma of the finite samples of ``x``.

    The scale falls back to the standard deviation, then to 1.0, when the
    MAD is zero.
    """
    x = x[np.isfinite(x)]
    if x.size == 0:
        return 0.0, 1.0
    med = float(np.median(x))
    scale = _MAD_TO_SIGMA * float(np.median(np.abs(x - med)))
    if not scale > 0:
        scale = float(np.std(x)) if x.size > 1 else 0.0
    return med, (scale if scale > 0 else 1.0)


def _trailing_baseline(
    x: np.ndarray,
    clean: np.ndarray,
    *,
    window: int,
    guard: int,
    min_periods: int,
    fallback_scale: float,
) -> tuple[np.ndarray, np.ndarray]:
    """Trailing median and MAD-sigma for every sample of ``x``.

    The baseline of sample ``k`` is built from the last ``window`` samples
    with ``clean`` True and index ``<= k - guard - 1``. Where fewer than
    ``min_periods`` such samples exist, the median and scale are NaN and
    the sample is not scored. A zero MAD is replaced by ``fallback_scale``.
    """
    n = len(x)
    idx = np.flatnonzero(clean)
    y = x[idx]
    m = len(y)
    med_c = np.full(m, np.nan)
    sc_c = np.full(m, np.nan)
    # Partial windows at the start of the clean series.
    for p in range(min(min_periods - 1, m), min(window - 1, m)):
        w = y[: p + 1]
        med_c[p] = np.median(w)
        sc_c[p] = _MAD_TO_SIGMA * np.median(np.abs(w - med_c[p]))
    # Full windows, vectorised.
    if m >= window:
        sw = np.lib.stride_tricks.sliding_window_view(y, window)
        med_full = np.median(sw, axis=1)
        med_c[window - 1 :] = med_full
        sc_c[window - 1 :] = _MAD_TO_SIGMA * np.median(
            np.abs(sw - med_full[:, None]), axis=1
        )
    # Number of clean samples with index <= k - guard - 1.
    count = np.searchsorted(idx, np.arange(n) - guard, side="left")
    med = np.full(n, np.nan)
    scale = np.full(n, np.nan)
    ok = count >= min_periods
    med[ok] = med_c[count[ok] - 1]
    scale[ok] = sc_c[count[ok] - 1]
    scale[ok & ~(scale > 0)] = fallback_scale
    return med, scale


def _lag1_autocorr(x: np.ndarray) -> float:
    """Lag-1 sample autocorrelation of ``x``, ignoring non-finite samples.

    Only pairs of adjacent finite samples enter, so a gap does not join
    the samples on either side of it. Deviations are taken from the mean
    of all finite samples, and the lag-1 sum is divided by the root of the
    two sums of squares over the same pairs, which keeps the value in
    [-1, 1] however many samples the gaps remove.
    """
    x = np.asarray(x, dtype=float)
    ok = np.isfinite(x)
    if ok.sum() < 3:
        return float("nan")
    d = np.where(ok, x - x[ok].mean(), 0.0)
    pair = ok[1:] & ok[:-1]
    lead, lag = d[1:][pair], d[:-1][pair]
    den = float(np.sqrt(np.dot(lead, lead) * np.dot(lag, lag)))
    if den == 0:
        return 0.0
    return float(np.dot(lead, lag) / den)


def _background(r: np.ndarray, segments: list[TransientSegment]) -> np.ndarray:
    """Copy of ``r`` with the samples of ``segments`` set to NaN."""
    bg = np.array(r, dtype=float)
    for seg in segments:
        bg[seg.onset_index : seg.end_index + 1] = np.nan
    return bg


def _as_count(name: str, value: Any) -> int:
    """``value`` as a Python int; floats and bools are rejected."""
    if isinstance(value, bool | np.bool_):
        raise TypeError(f"{name} must be an integer; got {value!r}")
    try:
        return operator.index(value)
    except TypeError:
        raise TypeError(f"{name} must be an integer; got {value!r}") from None


def _warn_if_correlated(rho1: float, stacklevel: int) -> None:
    """Warn when the background lag-1 autocorrelation is above the limit."""
    if rho1 > LAG1_AUTOCORR_WARN:
        warnings.warn(
            f"Residual lag-1 autocorrelation outside the detected segments "
            f"is {rho1:.2f}, above {LAG1_AUTOCORR_WARN}. The fixed z "
            "threshold assumes roughly independent samples and over-flags "
            "transients in correlated residuals. Treat the segments as "
            "candidates and calibrate the threshold on pre-event residuals.",
            UserWarning,
            stacklevel=stacklevel + 1,
        )


def _find_segments(
    r: np.ndarray,
    *,
    z_threshold: float,
    min_length: int,
    rolling_window: int,
    timestamps: pd.DatetimeIndex | None,
    guard: int | None,
) -> tuple[list[TransientSegment], int, float]:
    """Segments, the guard used and the background lag-1 autocorrelation.

    See :func:`transient_segments` for the algorithm. Issues no warning.
    """
    min_length = _as_count("min_length", min_length)
    rolling_window = _as_count("rolling_window", rolling_window)
    guard = min_length if guard is None else _as_count("guard", guard)
    if min_length < 1:
        raise ValueError(f"min_length must be >= 1; got {min_length}")
    if guard < 0:
        raise ValueError(f"guard must be >= 0; got {guard}")
    if rolling_window < 2:
        raise ValueError(f"rolling_window must be >= 2; got {rolling_window}")
    min_periods = max(rolling_window // 2, 2)

    fallback_scale = _robust_location_scale(r)[1]
    clean = np.isfinite(r)
    finite = np.flatnonzero(clean)
    n_finite = len(finite)
    n = len(r)

    def baseline() -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        med, scale = _trailing_baseline(
            r,
            clean,
            window=rolling_window,
            guard=guard,
            min_periods=min_periods,
            fallback_scale=fallback_scale,
        )
        with np.errstate(invalid="ignore"):
            above = np.abs(r - med) / scale >= z_threshold
        return med, scale, above

    med, scale, above = baseline()
    segments: list[TransientSegment] = []
    i = 0
    while i < n:
        if not above[i]:
            i += 1
            continue
        m0, s0 = med[i], scale[i]
        sgn = 1.0 if r[i] > m0 else -1.0
        # Walk the finite samples from the onset; NaN samples are skipped.
        # A sample beyond the threshold on the side of the onset extends
        # the segment. The first min_length finite samples must all be
        # beyond. After that, at a sample that is not, the segment
        # continues only if most of the next min_length finite samples,
        # that one included, are beyond.
        p = int(np.searchsorted(finite, i))
        last = int(i)
        n_beyond = 0
        while p < n_finite:
            k = finite[p]
            if sgn * (r[k] - m0) / s0 >= z_threshold:
                last = int(k)
                n_beyond += 1
            elif n_beyond < min_length:
                break
            else:
                ahead = r[finite[p : p + min_length]]
                n_ahead = int(np.count_nonzero(sgn * (ahead - m0) / s0 >= z_threshold))
                if 2 * n_ahead <= len(ahead):
                    break
            p += 1
        if n_beyond < min_length:
            i += 1
            continue
        sub = r[i : last + 1]
        zsub = (sub - m0) / s0
        i_peak = int(np.nanargmax(sgn * zsub))
        segments.append(
            TransientSegment(
                onset_index=i,
                end_index=last,
                onset_time=(timestamps[i] if timestamps is not None else None),
                end_time=(timestamps[last] if timestamps is not None else None),
                duration_samples=int(last - i + 1),
                peak_amplitude=float(sub[i_peak]),
                peak_zscore=float(zsub[i_peak]),
                sign=int(sgn),
            )
        )
        clean[i : last + 1] = False
        med, scale, above = baseline()
        i = last + 1

    rho1 = _lag1_autocorr(_background(r, segments))
    return segments, guard, rho1


def transient_segments(
    residuals: np.ndarray | pd.Series,
    *,
    z_threshold: float = 3.0,
    min_length: int = 7,
    rolling_window: int = 30,
    timestamps: pd.DatetimeIndex | None = None,
    guard: int | None = None,
) -> list[TransientSegment]:
    """Find excursions beyond ``z_threshold`` lasting at least
    ``min_length`` samples.

    Each sample is scored against a trailing robust baseline: the median
    of the last ``rolling_window`` samples that end ``guard`` samples
    before it, with sigma = 1.4826 * MAD. A candidate opens at the first
    sample with ``|z| >= z_threshold``. Its baseline is then frozen, and
    it becomes a segment once ``min_length`` samples in a row lie
    ``z_threshold`` sigma from that baseline on the same side. After that,
    at each sample that falls back inside the threshold (or crosses to the
    other side), the next ``min_length`` finite samples, that one included
    (fewer at the end of the series), are counted: the segment continues
    if more than half of them are beyond the threshold on the side of the
    onset, and otherwise closes at the last sample beyond it. With
    ``min_length=7`` an isolated dip of up to 3 samples does not split one
    event, while a dip of 4 or more closes the segment. NaN samples are
    skipped: they neither open, extend nor close a segment. Samples of a
    kept segment are left out of every later baseline, so the return to
    the pre-event level after a box is not flagged as a second, opposite
    transient. A permanent step is reported as one segment that runs to
    the end of the series.

    A sample is scored only when at least ``max(rolling_window // 2, 2)``
    finite samples (15 with the defaults) precede it by more than
    ``guard`` samples. With the defaults the first 22 samples of a gap-free
    series are never scored. A transient that starts there is reported
    from the first scored sample; one that starts before sample 15 fills
    the first baseline and is not detected.

    The threshold assumes roughly independent samples. If the lag-1
    autocorrelation of the residual outside the detected segments exceeds
    :data:`LAG1_AUTOCORR_WARN`, a ``UserWarning`` is issued: fixed
    thresholds then over-flag, and the segments should be treated as
    candidates and the threshold calibrated on pre-event residuals.

    Each excursion is summarised as a :class:`TransientSegment`. Separate
    segments of the same sign are not merged; merging is left to the user
    since it depends on the physical process being attributed.

    Parameters
    ----------
    guard
        Gap, in samples, between the sample under test and the end of its
        baseline window. Defaults to ``min_length``, so that any shift
        lasting ``min_length`` samples is tested against a baseline it
        has not entered.
    """
    r = np.asarray(residuals, dtype=float)
    segments, _, rho1 = _find_segments(
        r,
        z_threshold=z_threshold,
        min_length=min_length,
        rolling_window=rolling_window,
        timestamps=timestamps,
        guard=guard,
    )
    _warn_if_correlated(rho1, stacklevel=2)
    return segments


def detect_anomalies(
    residuals: np.ndarray | pd.Series,
    *,
    n_lags: int = 20,
    z_threshold: float = 3.0,
    min_transient_length: int = 7,
    rolling_window: int = 30,
    guard: int | None = None,
    n_fitted: int = 0,
) -> AnomalyReport:
    """Run whiteness + transient detection and bundle into a report.

    Parameters
    ----------
    residuals
        Output of :class:`~codameter.inverse.LinearFitResult.residuals`.
        If a ``pandas.Series`` is passed, the index is used to label
        transient onset times.
    n_lags, z_threshold, min_transient_length, rolling_window, guard, n_fitted
        Pass-through parameters to :func:`ljung_box_test` and
        :func:`transient_segments`. ``guard`` defaults to
        ``min_transient_length``.

    Returns
    -------
    AnomalyReport
    """
    if isinstance(residuals, pd.Series):
        ts = residuals.index if isinstance(residuals.index, pd.DatetimeIndex) else None
        r = residuals.to_numpy()
    else:
        ts = None
        r = np.asarray(residuals, dtype=float)

    r = np.asarray(r, dtype=float)
    Q, p = ljung_box_test(r, n_lags=n_lags, n_fitted=n_fitted)
    segments, guard, rho1 = _find_segments(
        r,
        z_threshold=z_threshold,
        min_length=min_transient_length,
        rolling_window=rolling_window,
        timestamps=ts,
        guard=guard,
    )
    _warn_if_correlated(rho1, stacklevel=2)
    report = AnomalyReport(
        whiteness_pvalue=p,
        whiteness_lags=n_lags,
        whiteness_q=Q,
        n_transients=len(segments),
        transients=segments,
        residual_std=float(np.nanstd(r, ddof=1)),
        metadata={
            "z_threshold": z_threshold,
            "min_transient_length": min_transient_length,
            "rolling_window": rolling_window,
            "guard": guard,
            "baseline": "trailing_median_mad",
            "n_fitted": n_fitted,
            "residual_lag1_autocorr": rho1,
        },
    )
    return report
