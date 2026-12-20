r"""Waveform-level synthetic demonstration: how processing choices move dv/v.

This module backs the literature survey (``literature/``) with a *runnable*
illustration. It does what the survey papers do, in miniature:

1. synthesize a **reference coda** cross-correlation function (CCF) — a
   band-limited, multiply-scattered wavefield with a decaying coda envelope;
2. **repeat it over time**, imposing a known ground-truth ``dv/v(t)`` by
   stretching the coda in lapse time, and adding measurement noise;
3. **measure dv/v back** with the **seven NoisePy ``monitoring_methods``
   estimators** — stretching (TS), WCC, DTW, MWCS, and the wavelet-domain WCS,
   WTS and WTDTW (benchmarked by Yuan et al. 2021) — under different processing
   choices: coda window, reference scheme, stack length, frequency band, and
   deliberate deviations (clock error, seasonal late-coda noise);
4. compare the recovered series to the truth, so the *bias and scatter created
   by the choice itself* is visible.

The point is pedagogical: the truth is known, so every deviation in the
recovered curve is an artefact of a processing decision, not of nature. This is
the waveform-level companion to the error-budget view in
:mod:`codameter.uq_measurement` and :mod:`codameter.uq_processing`.

Sign convention
---------------
``dv/v`` is the fractional velocity change. A velocity *decrease*
(``dv/v < 0``) lengthens travel times, so the coda dilates to later lapse times:
a feature at reference lapse :math:`t` appears at :math:`t/(1+dv/v)`. The
recovered estimate uses the same convention, so a correct measurement returns
the imposed value (verified in :func:`_self_check`).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

YEAR_D = 365.25
PCT = 100.0  # plot dv/v in percent

# House palette (matches the Quarto site theme in quarto/_synth.py).
C = {
    "truth": "#20222b",
    "volcano": "#c62828",
    "earthquake": "#6a1b9a",
    "landslide": "#1565c0",
    "groundwater": "#2e7d32",
    "alt": "#5e35b1",
    "bad": "#e07b00",
}


# ---------------------------------------------------------------------------
# Signal helpers
# ---------------------------------------------------------------------------
def bandpass(x: np.ndarray, fs: float, fmin: float, fmax: float) -> np.ndarray:
    """Zero-phase band-pass via a raised-cosine mask in the rFFT domain.

    Works on the last axis, so a stack of CCFs ``[ndays, nlag]`` filters in one
    call. A cosine taper of 25 % of the band width on each edge limits ringing.
    """
    n = x.shape[-1]
    freqs = np.fft.rfftfreq(n, 1.0 / fs)
    width = max(fmax - fmin, 1e-6)
    taper = 0.25 * width
    mask = np.zeros_like(freqs)
    inband = (freqs >= fmin) & (freqs <= fmax)
    mask[inband] = 1.0
    lo = (freqs >= fmin - taper) & (freqs < fmin)
    hi = (freqs > fmax) & (freqs <= fmax + taper)
    mask[lo] = 0.5 * (1 - np.cos(np.pi * (freqs[lo] - (fmin - taper)) / taper))
    mask[hi] = 0.5 * (1 + np.cos(np.pi * (freqs[hi] - fmax) / taper))
    X = np.fft.rfft(x, axis=-1)
    return np.fft.irfft(X * mask, n=n, axis=-1)


def rt_envelope_2d(
    t: np.ndarray,
    *,
    t_ball: float,
    t_mean_free: float,
    b: float,
    soft_frac: float = 0.05,
    ballistic_amp: float = 1.0,
) -> np.ndarray:
    r"""2D single-scattering radiative-transfer coda **amplitude** envelope.

    Implements the exact isotropic-scattering solution of the 2D radiative
    transfer equation (Sato 1993; Paasschens 1997; used for coda envelopes by
    Margerin, Planès and others) for the *energy density* at source-receiver
    distance :math:`r` and lapse time :math:`t`:

    .. math::

        E(r,t) = \frac{e^{-ct/\ell}}{2\pi c r}\,\delta\!\left(t-\tfrac{r}{c}\right)
        + \frac{e^{\frac{1}{\ell}\left(\sqrt{c^2t^2-r^2}-ct\right)}}
               {2\pi \ell \sqrt{c^2 t^2 - r^2}}\, H\!\left(t-\tfrac{r}{c}\right)
        \; e^{-b t},

    with Rayleigh velocity :math:`c`, scattering mean free path :math:`\ell`,
    intrinsic absorption :math:`b`, ballistic (direct) arrival at :math:`t=r/c`,
    and :math:`\delta`, :math:`H` the Dirac and Heaviside functions. The first
    term is the coherent ballistic arrival, the second the multiply-scattered
    diffuse coda that rises after it and decays under intrinsic absorption.

    Because the synthetic works purely in lapse time, the model is expressed via
    three time constants and the velocity/distance/mean-free-path drop out except
    through their ratios:

    - ``t_ball`` :math:`= r/c` -- ballistic onset (coda starts here);
    - ``t_mean_free`` :math:`= \ell/c` -- scattering mean free time, setting how
      fast the diffuse coda builds;
    - ``b`` :math:`= 1/t_{\rm abs}` -- intrinsic absorption rate.

    Returns the **amplitude** envelope :math:`\sqrt{E}` (energy density -> RMS
    amplitude), symmetric in ``t``, evaluated on the discrete grid. The delta
    ballistic arrival is rendered as a narrow Gaussian (a few samples wide); the
    integrable :math:`1/\sqrt{\cdot}` coda singularity at the onset is softened by
    ``soft_frac`` of the mean free time.
    """
    at = np.abs(t)
    # sqrt(c^2 t^2 - r^2) / c = sqrt(t^2 - t_ball^2), softened near the onset so
    # the integrable 1/sqrt singularity stays finite on a discrete grid.
    soft = soft_frac * t_mean_free
    diff = np.sqrt(np.clip(at**2 - t_ball**2, 0.0, None))
    denom = np.sqrt(diff**2 + soft**2)
    diffuse = np.where(
        at > t_ball,
        np.exp((diff - at) / t_mean_free - b * at) / denom,
        0.0,
    )
    # Ballistic arrival: e^{-r/l} = e^{-t_ball/t_mean_free} energy at |t|=t_ball,
    # rendered as a narrow Gaussian (width ~ the softening length in time).
    dt = np.median(np.diff(at[at.size // 2 :])) if at.size > 2 else 1.0
    sig = max(2.0 * dt, soft)
    ball = (
        ballistic_amp
        * np.exp(-t_ball / t_mean_free - b * t_ball)
        * np.exp(-0.5 * ((at - t_ball) / sig) ** 2)
    )
    energy = diffuse + ball
    return np.asarray(np.sqrt(np.clip(energy, 0.0, None)))


def _rt_time_constants(t_coda_s: float, maxlag_s: float) -> tuple[float, float, float]:
    """Map the legacy ``t_coda_s`` decay time to physical RT time constants.

    Chosen so the *late-coda amplitude* decay of the RT envelope matches the old
    ``exp(-|t|/t_coda_s)``: for large lapse the diffuse term -> ``exp(-b|t|/2)``
    (the algebraic factors go to 1), so ``b = 2/t_coda_s``. The scattering mean
    free time is set comparable to the coda duration (``t_mean_free = t_coda_s``,
    i.e. scattering and absorption of similar strength, as observed for crustal
    coda), and the ballistic onset is a small fraction of the record so the direct
    arrival sits well before any coda measurement window.
    """
    b = 2.0 / t_coda_s
    t_mean_free = t_coda_s
    t_ball = 0.04 * maxlag_s
    return t_ball, t_mean_free, b


def make_coda(
    *,
    maxlag_s: float = 50.0,
    fs: float = 50.0,
    band: tuple[float, float] = (0.1, 8.0),
    t_coda_s: float = 12.0,
    seed: int = 0,
) -> tuple[np.ndarray, np.ndarray]:
    """Synthesize one symmetric reference coda CCF.

    A broadband random wavefield (random phases) is band-limited and shaped by
    the **2D radiative-transfer coda envelope** :func:`rt_envelope_2d` -- the
    exact single-scattering solution of the 2D transfer equation (Sato 1993;
    Paasschens 1997) -- then symmetrized (causal == acausal), as for an evenly
    illuminated noise correlation. The physical RT time constants are derived
    from ``t_coda_s`` and ``maxlag_s`` by :func:`_rt_time_constants`, so the
    late-coda decay still matches the legacy ``exp(-|t|/t_coda_s)`` while the
    envelope shape (causal onset at the ballistic arrival, diffusive build-up,
    absorption tail) is now grounded in scattering physics.
    """
    rng = np.random.default_rng(seed)
    nlag = int(round(maxlag_s * fs))
    t = np.arange(-nlag, nlag + 1) / fs
    w = rng.standard_normal(t.size)
    w = bandpass(w, fs, *band)
    t_ball, t_mfree, b = _rt_time_constants(t_coda_s, maxlag_s)
    env = rt_envelope_2d(t, t_ball=t_ball, t_mean_free=t_mfree, b=b)
    coda = w * env
    # Symmetrize so the causal and acausal branches carry the same information.
    coda = 0.5 * (coda + coda[::-1])
    coda /= np.sqrt(np.mean(coda**2))
    return t, coda


def impose_dvv(ref: np.ndarray, t: np.ndarray, dvv: float) -> np.ndarray:
    """Apply a homogeneous velocity change by stretching the coda in lapse time.

    **Sign convention (physical dv/v)**: ``dvv`` is the fractional velocity
    change. A velocity *increase* (``dvv > 0``) shortens travel times, so a
    feature at reference lapse ``tau`` appears at ``tau / (1 + dvv)`` — the
    coda compresses toward zero lag. Equivalently
    ``dvv = -epsilon / (1 + epsilon)`` where ``epsilon`` is the stretch
    factor that maps the reference onto the current waveform (see
    :func:`eps_to_dvv`; ``-epsilon`` alone is only first-order accurate). (Before v0.4.0 this function used the epsilon
    convention: positive argument meant coda dilation, i.e. a slowdown.)
    """
    return np.interp(t * (1.0 + dvv), t, ref)


def impose_dvv_branch(
    ref: np.ndarray, t: np.ndarray, dvv_causal: float, dvv_acausal: float
) -> np.ndarray:
    """Apply *different* velocity changes to the causal and acausal branches.

    In a 3D medium the causal (positive-lag) and acausal (negative-lag) branches
    sample different source-side illumination and different scattering volumes, so
    their depth/space sensitivity kernels differ. A change localized in the volume
    one branch sees but not the other therefore appears on one branch and not the
    other --- not because either branch is "wrong", but because they measure
    partly different quantities. This stretches each branch about zero lag by its
    own ``dv/v`` so a heterogeneous change can be imposed and its ground truth is
    known per branch (see :func:`fig_branch_asymmetry`).
    """
    out = np.empty_like(ref)
    causal = t >= 0
    out[causal] = np.interp(t[causal] * (1.0 + dvv_causal), t, ref)
    out[~causal] = np.interp(t[~causal] * (1.0 + dvv_acausal), t, ref)
    return out


# ---------------------------------------------------------------------------
# Time-lapse data generation
# ---------------------------------------------------------------------------
def daily_ccfs(
    t: np.ndarray,
    components: list[np.ndarray],
    dvv_series: list[np.ndarray],
    *,
    fs: float,
    snr: float = 8.0,
    decorr: float = 0.0,
    gen_band: tuple[float, float] = (0.05, 10.0),
    seed: int = 1,
) -> np.ndarray:
    """Generate a stack of noisy daily CCFs with imposed, per-component dv/v.

    Parameters
    ----------
    components, dvv_series
        One reference coda per "depth band" and its own ground-truth dv/v(t).
        Pass a single component for a homogeneous medium, or two (e.g. a
        shallow and a deep layer) to make the *frequency band* choice matter.
    snr
        Ratio of coda RMS to additive-noise RMS (measurement noise).
    decorr
        Fraction of an independent fresh coda added each day, modelling
        non-repeatable noise sources / changing scatterers (waveform
        decorrelation), which biases as well as scatters.
    """
    rng = np.random.default_rng(seed)
    ndays = len(dvv_series[0])
    nlag = t.size
    ref_rms = np.sqrt(np.mean(sum(components) ** 2))
    out = np.empty((ndays, nlag))
    for d in range(ndays):
        sig = np.zeros(nlag)
        for comp, series in zip(components, dvv_series, strict=False):
            sig = sig + impose_dvv(comp, t, float(series[d]))
        if decorr > 0:
            fresh = bandpass(rng.standard_normal(nlag), fs, *gen_band)
            fresh *= np.exp(-np.abs(t) / 12.0)
            fresh *= ref_rms / np.sqrt(np.mean(fresh**2))
            sig = np.sqrt(1 - decorr**2) * sig + decorr * fresh
        noise = bandpass(rng.standard_normal(nlag), fs, *gen_band)
        noise *= (ref_rms / snr) / np.sqrt(np.mean(noise**2))
        out[d] = sig + noise
    return out


def branch_daily_ccfs(
    t: np.ndarray,
    ref: np.ndarray,
    dvv_causal: np.ndarray,
    dvv_acausal: np.ndarray,
    *,
    fs: float,
    snr: float = 8.0,
    gen_band: tuple[float, float] = (0.05, 10.0),
    seed: int = 1,
) -> np.ndarray:
    """Daily CCFs whose causal and acausal branches carry *different* dv/v(t).

    Uses :func:`impose_dvv_branch` to stretch each branch by its own ground-truth
    series, then adds band-limited measurement noise. Passing the same series to
    both arguments reproduces a homogeneous (branch-symmetric) medium; passing a
    strong causal and a weak acausal series models a change localized in the
    volume the causal branch samples (the heterogeneous case in
    :func:`fig_branch_asymmetry`).
    """
    if ref.shape != t.shape:
        raise ValueError(
            f"ref and t must have the same shape, got {ref.shape} and {t.shape}"
        )
    dvv_causal = np.asarray(dvv_causal)
    dvv_acausal = np.asarray(dvv_acausal)
    if dvv_causal.shape != dvv_acausal.shape:
        raise ValueError(
            "dvv_causal and dvv_acausal must have the same shape, got "
            f"{dvv_causal.shape} and {dvv_acausal.shape}"
        )
    rng = np.random.default_rng(seed)
    ndays = len(dvv_causal)
    ref_rms = np.sqrt(np.mean(ref**2))
    out = np.empty((ndays, t.size))
    for d in range(ndays):
        sig = impose_dvv_branch(ref, t, float(dvv_causal[d]), float(dvv_acausal[d]))
        noise = bandpass(rng.standard_normal(t.size), fs, *gen_band)
        noise *= (ref_rms / snr) / np.sqrt(np.mean(noise**2))
        out[d] = sig + noise
    return out


# ---------------------------------------------------------------------------
# Measurement: stretching and MWCS-style delay fit
# ---------------------------------------------------------------------------
def _window_mask(
    t: np.ndarray, window: tuple[float, float], branch: str = "both"
) -> np.ndarray:
    w0, w1 = window
    if branch == "causal":
        return (t >= w0) & (t <= w1)
    if branch == "acausal":
        return (t <= -w0) & (t >= -w1)
    return (np.abs(t) >= w0) & (np.abs(t) <= w1)


# Fewest lapse sub-windows (MWCS, WCC) needed to fit a delay-vs-lapse slope, and
# fewest lag samples a coda window must hold before any estimator measures in it.
MIN_SUBWINDOWS = 3
MIN_WINDOW_SAMPLES = 3


def clip_coda_window(
    t: np.ndarray, window: tuple[float, float]
) -> tuple[float, float] | None:
    """Clip a coda window to the lag range the correlation functions cover.

    The window is a lapse-time interval ``(start, end)`` in seconds, measured
    from zero lag. The start cannot be negative and the end cannot exceed the
    longest lag present, ``max|t|``. Returns the clipped ``(start, end)``, or
    ``None`` when nothing of the window lies inside the record (or the window is
    not two finite numbers). Every estimator calls this, so a window that runs
    past the end of the correlation functions is measured on the part that
    exists, and a window entirely outside them yields NaN, never a crash or a
    silent zero.
    """
    try:
        w0, w1 = float(window[0]), float(window[1])
    except (TypeError, ValueError, IndexError):
        return None
    t = np.asarray(t)
    if t.size == 0 or not (np.isfinite(w0) and np.isfinite(w1)):
        return None
    w0 = max(w0, 0.0)
    w1 = min(w1, float(np.max(np.abs(t))))
    if w1 <= w0:
        return None
    return (w0, w1)


def _causal_selection(t: np.ndarray, window: tuple[float, float] | None) -> np.ndarray | None:
    """Boolean mask of causal lags inside a clipped window, or None if too short."""
    if window is None:
        return None
    sel = (t >= window[0]) & (t <= window[1])
    return sel if int(sel.sum()) >= MIN_WINDOW_SAMPLES else None


def _subwindows(
    t: np.ndarray,
    window: tuple[float, float] | None,
    subwin_s: float,
    step_s: float,
    fs: float,
) -> tuple[np.ndarray, list[int], int] | None:
    """Lapse sub-window centers for MWCS / WCC, restricted to the record.

    Centers step through the clipped window; a center whose sub-window would run
    past either end of the lag axis is dropped. Returns ``(centers, indices,
    half)`` with ``half`` the sub-window half-width in samples, or ``None`` when
    fewer than :data:`MIN_SUBWINDOWS` remain.
    """
    if window is None:
        return None
    half = int(round(subwin_s / 2 * fs))
    if half < 1:
        return None
    centers = np.arange(window[0] + subwin_s / 2, window[1] - subwin_s / 2, step_s)
    idx = [int(np.argmin(np.abs(t - tc))) for tc in centers]
    keep = [j for j, i0 in enumerate(idx) if i0 - half >= 0 and i0 + half <= t.size]
    if len(keep) < MIN_SUBWINDOWS:
        return None
    return centers[keep], [idx[j] for j in keep], half


def _parabolic(y: np.ndarray, i: int) -> float:
    """Sub-sample peak offset (in index units) from a 3-point parabola fit."""
    if i <= 0 or i >= len(y) - 1:
        return 0.0
    a, b, c = y[i - 1], y[i], y[i + 1]
    denom = a - 2 * b + c
    return 0.0 if denom == 0 else 0.5 * (a - c) / denom


def stretching_cc(
    cur_mat: np.ndarray,
    ref: np.ndarray,
    t: np.ndarray,
    *,
    band: tuple[float, float],
    fs: float,
    window: tuple[float, float],
    branch: str = "both",
    eps_max: float = 0.06,
    n_eps: int = 161,
    prefiltered: bool = False,
) -> tuple[np.ndarray, np.ndarray]:
    """The full correlation-coefficient image ``CC(epsilon, time)``.

    Returns ``(es, cc)`` where ``cc`` has shape ``[ndays, n_eps]`` — the object
    that aggregation workflows either reduce to a per-trace peak *before*
    averaging, or average *as images* before peak-picking (see
    :func:`peak_dvv` and the aggregation demo).

    With ``prefiltered=True``, ``cur_mat`` and ``ref`` are taken as already
    band-passed at ``band`` and the internal band-pass is skipped (valid
    because band-passing is linear and commutes with the linear stacking that
    builds references — see :func:`codameter.deviations.run_pipeline`).
    """
    cur_mat = np.atleast_2d(cur_mat)
    es = np.linspace(-eps_max, eps_max, n_eps)
    win = clip_coda_window(t, window)
    sel = _window_mask(t, win, branch) if win is not None else None
    if sel is None or int(sel.sum()) < MIN_WINDOW_SAMPLES:
        # Window outside the record: no correlation can be measured.
        return es, np.full((cur_mat.shape[0], es.size), np.nan)
    reff = ref if prefiltered else bandpass(ref, fs, *band)
    trials = np.stack([np.interp(t / (1.0 + e), t, reff)[sel] for e in es])
    trials = trials / (np.linalg.norm(trials, axis=1, keepdims=True) + 1e-12)
    curf = (cur_mat if prefiltered else bandpass(cur_mat, fs, *band))[:, sel]
    curf = curf / (np.linalg.norm(curf, axis=1, keepdims=True) + 1e-12)
    return es, curf @ trials.T  # [ndays, n_eps]


def eps_to_dvv(eps):
    """Exact stretch-to-velocity map: ``dv/v = -eps / (1 + eps)``.

    The stretching trial maps the reference through ``t / (1 + eps)``; the
    physical change maps arrivals through ``t / (1 + dv/v)`` on the *current*
    waveform. Matching the two gives ``1 + dv/v = 1 / (1 + eps)``. The
    first-order ``dv/v = -eps`` is accurate to ~eps^2 (fine below 1%%), but
    at landslide-scale changes (several %%) the quadratic term matters.
    """
    eps = np.asarray(eps, dtype=float)
    if np.any(eps <= -1.0):
        raise ValueError(
            "stretch factor eps <= -1 is unphysical (the trial lapse axis "
            "collapses); got min eps = " + str(float(np.min(eps)))
        )
    return -eps / (1.0 + eps)


def peak_dvv(es: np.ndarray, cc: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Peak-pick a ``CC(epsilon, time)`` image → (dv/v per time, peak CC).

    Rows that are not fully finite (a window outside the record) give NaN.

    Returns **physical dv/v** = ``-epsilon / (1 + epsilon)`` at the
    correlation peak (the exact map, :func:`eps_to_dvv`): the
    grid ``es`` holds stretch factors (the trial maps the reference through
    ``t / (1 + epsilon)``), and a coda that had to be *dilated* to match
    (``epsilon > 0``) means travel times lengthened, i.e. the velocity
    *dropped*. (Before v0.4.0 this returned epsilon itself, labeled dv/v.)
    """
    cc = np.atleast_2d(cc)
    ok = np.all(np.isfinite(cc), axis=1)
    idx = np.argmax(np.where(ok[:, None], cc, 0.0), axis=1)
    de = es[1] - es[0]
    eps = np.array([es[i] + _parabolic(cc[d], i) * de for d, i in enumerate(idx)])
    peak = cc[np.arange(cc.shape[0]), idx]
    dvv = eps_to_dvv(np.where(ok, eps, 0.0))
    return np.where(ok, dvv, np.nan), np.where(ok, peak, np.nan)


def measure_stretching(
    cur_mat: np.ndarray,
    ref: np.ndarray,
    t: np.ndarray,
    *,
    band: tuple[float, float],
    fs: float,
    window: tuple[float, float],
    branch: str = "both",
    eps_max: float = 0.06,
    n_eps: int = 161,
    prefiltered: bool = False,
) -> tuple[np.ndarray, np.ndarray]:
    """Stretching dv/v: grid-search the stretch maximizing windowed correlation.

    ``ref`` is a single reference vector (fixed-reference scheme). ``branch``
    selects the causal, acausal, or both coda branches — measuring the two
    branches separately is the standard clock-error diagnostic. Returns the
    per-day dv/v and the peak correlation coefficient. ``prefiltered`` is
    forwarded to :func:`stretching_cc`.
    """
    es, cc = stretching_cc(
        cur_mat,
        ref,
        t,
        band=band,
        fs=fs,
        window=window,
        branch=branch,
        eps_max=eps_max,
        n_eps=n_eps,
        prefiltered=prefiltered,
    )
    return peak_dvv(es, cc)


def measure_stretching_moving(
    cur_mat: np.ndarray,
    t: np.ndarray,
    *,
    band: tuple[float, float],
    fs: float,
    window: tuple[float, float],
    ref_days: int = 60,
    **kw,
) -> np.ndarray:
    """Stretching dv/v against a *trailing* reference (previous ``ref_days``).

    A moving reference re-baselines continuously, so it removes slow trends —
    the canonical reason a moving reference and a fixed reference disagree.
    """
    cur_mat = np.atleast_2d(cur_mat)
    ndays = cur_mat.shape[0]
    out = np.full(ndays, np.nan)
    for d in range(ref_days, ndays):
        ref = cur_mat[d - ref_days : d].mean(axis=0)
        dvv, _ = measure_stretching(
            cur_mat[d], ref, t, band=band, fs=fs, window=window, **kw
        )
        out[d] = dvv[0]
    return out


def measure_stretching_trailing(
    cur_mat: np.ndarray,
    t: np.ndarray,
    *,
    band: tuple[float, float],
    fs: float,
    window: tuple[float, float],
    ref_days: int = 45,
    branch: str = "both",
    eps_max: float = 0.06,
    n_eps: int = 161,
    prefiltered: bool = False,
) -> tuple[np.ndarray, np.ndarray]:
    """Vectorized stretching against a trailing reference (previous ``ref_days``).

    Numerically equivalent (to float rounding, ~1e-15 in dv/v) to calling
    :func:`measure_stretching` day by day against
    ``cur_mat[d - ref_days : d].mean(axis=0)``, but ~5x faster: the stretched
    sample positions ``t / (1 + eps)`` are data-independent, so the
    linear-interpolation gather indices and weights are computed once per
    epsilon and applied to every day's band-passed trailing reference at once.
    The trailing references are built as a difference of cumulative sums and
    the band-pass runs over the whole matrix in one FFT.

    Returns ``(dvv, cc)`` over the full length of ``cur_mat``; the ``ref_days``
    warm-up epochs are NaN.
    """
    cur_mat = np.atleast_2d(np.asarray(cur_mat, float))
    ndays, nlag = cur_mat.shape
    dvv = np.full(ndays, np.nan)
    cc_peak = np.full(ndays, np.nan)
    if ndays <= ref_days:
        return dvv, cc_peak
    # Trailing reference for day d is the mean of rows [d - ref_days, d).
    csum = np.cumsum(cur_mat, axis=0, dtype=np.float64)
    head = csum[ref_days - 1 : ndays - 1]
    tail = np.concatenate([np.zeros((1, nlag)), csum[: ndays - ref_days - 1]], axis=0)
    refs = (head - tail) / float(ref_days)
    reffs = refs if prefiltered else bandpass(refs, fs, *band)

    win = clip_coda_window(t, window)
    sel = _window_mask(t, win, branch) if win is not None else None
    if sel is None or int(sel.sum()) < MIN_WINDOW_SAMPLES:
        return dvv, cc_peak  # window outside the record: nothing to measure
    tsel = t[sel]
    curf = (
        cur_mat[ref_days:] if prefiltered else bandpass(cur_mat[ref_days:], fs, *band)
    )[:, sel]
    curf = curf / (np.linalg.norm(curf, axis=1, keepdims=True) + 1e-12)

    es = np.linspace(-eps_max, eps_max, n_eps)
    cc_img = np.empty((ndays - ref_days, n_eps))
    for ei, e in enumerate(es):
        # Gather indices/weights of np.interp(t / (1 + e), t, .) on the window,
        # clamped at the grid ends exactly as np.interp clamps.
        q = tsel / (1.0 + e)
        j = np.clip(np.searchsorted(t, q, side="right") - 1, 0, t.size - 2)
        w = np.clip((q - t[j]) / (t[j + 1] - t[j]), 0.0, 1.0)
        trials = reffs[:, j] * (1.0 - w) + reffs[:, j + 1] * w
        trials = trials / (np.linalg.norm(trials, axis=1, keepdims=True) + 1e-12)
        cc_img[:, ei] = np.einsum("ij,ij->i", curf, trials)
    dvv[ref_days:], cc_peak[ref_days:] = peak_dvv(es, cc_img)
    return dvv, cc_peak


def measure_mwcs(
    cur_mat: np.ndarray,
    ref: np.ndarray,
    t: np.ndarray,
    *,
    band: tuple[float, float],
    fs: float,
    window: tuple[float, float],
    subwin_s: float = 6.0,
    step_s: float = 3.0,
    prefiltered: bool = False,
) -> np.ndarray:
    """MWCS dv/v: cross-spectral phase delay per sub-window, slope of dt vs lapse.

    In each lapse sub-window the delay is read from the **cross-spectral phase**
    ``angle(sum CUR·conj(REF))/(2*pi*f_c)``, exactly as in the moving-window
    cross-spectrum method. Because a phase only lives on ``(-pi, pi]``, the
    inferred delay wraps at **half a period**: once the true delay at late lapse
    exceeds ``1/(2 f_c)`` the estimate jumps by a cycle (the **cycle skip**),
    corrupting the dt-vs-lapse slope. This is why MWCS is fragile for large
    dv/v (e.g. pre-failure landslides) where stretching stays robust.
    """
    cur_mat = np.atleast_2d(cur_mat)
    out = np.full(cur_mat.shape[0], np.nan)
    sub = _subwindows(t, clip_coda_window(t, window), subwin_s, step_s, fs)
    if sub is None:
        return out  # too few sub-windows inside the record
    centers, idx_centers, half = sub
    reff = ref if prefiltered else bandpass(ref, fs, *band)
    curf = cur_mat if prefiltered else bandpass(cur_mat, fs, *band)
    taper = np.hanning(2 * half)
    freqs = np.fft.rfftfreq(2 * half, 1.0 / fs)
    fsel = (freqs >= band[0]) & (freqs <= band[1])
    B = []
    fc = []
    for i0 in idx_centers:
        b = reff[i0 - half : i0 + half] * taper
        Bf = np.fft.rfft(b)
        B.append(Bf)
        power = np.abs(Bf[fsel]) ** 2
        fc.append(np.sum(freqs[fsel] * power) / (np.sum(power) + 1e-12))
    for d in range(cur_mat.shape[0]):
        lapses, dts = [], []
        for j, i0 in enumerate(idx_centers):
            a = curf[d, i0 - half : i0 + half]
            if a.size < 2 * half:
                continue
            Af = np.fft.rfft(a * taper)
            X = np.sum(Af[fsel] * np.conj(B[j][fsel]))
            dt = np.angle(X) / (2 * np.pi * fc[j])  # wraps at +/- 1/(2 fc)
            lapses.append(centers[j])
            dts.append(dt)
        if len(lapses) < MIN_SUBWINDOWS:
            continue
        slope = np.polyfit(np.asarray(lapses), np.asarray(dts), 1)[0]
        out[d] = slope  # physical dv/v (see convention note)
    return out


def measure_wcc(
    cur_mat: np.ndarray,
    ref: np.ndarray,
    t: np.ndarray,
    *,
    band: tuple[float, float],
    fs: float,
    window: tuple[float, float],
    subwin_s: float = 6.0,
    step_s: float = 3.0,
    prefiltered: bool = False,
) -> np.ndarray:
    """WCC dv/v: time-domain windowed cross-correlation delay, slope of dt vs lapse.

    The delay in each lapse sub-window is the cross-correlation peak (parabolic
    refined). Because the waveform itself stretches *within* each window, the
    peak underestimates the average shift — so WCC systematically
    **underestimates** dv/v (≈2 % of the true value in Yuan et al. 2021). One of
    the seven estimators in NoisePy's ``monitoring_methods`` (``wcc_dvv``).
    """
    cur_mat = np.atleast_2d(cur_mat)
    out = np.full(cur_mat.shape[0], np.nan)
    sub = _subwindows(t, clip_coda_window(t, window), subwin_s, step_s, fs)
    if sub is None:
        return out  # too few sub-windows inside the record
    centers, idx, half = sub
    reff = ref if prefiltered else bandpass(ref, fs, *band)
    curf = cur_mat if prefiltered else bandpass(cur_mat, fs, *band)
    taper = np.hanning(2 * half)
    max_shift = half
    for d in range(cur_mat.shape[0]):
        lapses, dts = [], []
        for j, i0 in enumerate(idx):
            a = curf[d, i0 - half : i0 + half]
            if a.size < 2 * half:
                continue
            a = a * taper
            b = reff[i0 - half : i0 + half] * taper
            xc = np.correlate(a - a.mean(), b - b.mean(), mode="full")
            lags = np.arange(-(a.size - 1), a.size)
            keep = np.abs(lags) <= max_shift
            xc, lags = xc[keep], lags[keep]
            k = int(np.argmax(xc))
            dts.append((lags[k] + _parabolic(xc, k)) / fs)
            lapses.append(centers[j])
        if len(lapses) < MIN_SUBWINDOWS:
            continue
        # slope of delay vs lapse is the stretch eps; exact map to dv/v
        out[d] = eps_to_dvv(np.polyfit(np.asarray(lapses), np.asarray(dts), 1)[0])
    return out


def _dtw_path(
    u: np.ndarray, v: np.ndarray, max_lag: int, gamma: float = 0.3
) -> np.ndarray:
    """Strain-regularized dynamic time warping; returns the integer lag path l(i).

    A quadratic penalty ``gamma`` on the change of lag between samples enforces a
    smooth (low-strain) warp, so the path follows the coherent velocity change
    instead of locking onto neighbouring oscillation cycles. ``O(n L^2)``.
    """
    n = u.size
    lags = np.arange(-max_lag, max_lag + 1)
    nl = lags.size
    err = np.full((n, nl), 1e6)
    for li, lg in enumerate(lags):
        j = np.arange(n) + lg
        ok = (j >= 0) & (j < n)
        err[ok, li] = (u[ok] - v[j[ok]]) ** 2
    scale = np.median(err[err < 1e6]) + 1e-12
    pen = gamma * scale * (lags[:, None] - lags[None, :]) ** 2  # [li, lj]
    acc = err.copy()
    back = np.zeros((n, nl), dtype=int)
    for i in range(1, n):
        total = acc[i - 1][None, :] + pen  # arrive at li (row) from lj (col)
        back[i] = np.argmin(total, axis=1)
        acc[i] += total[np.arange(nl), back[i]]
    path = np.empty(n, dtype=int)
    path[-1] = int(np.argmin(acc[-1]))
    for i in range(n - 2, -1, -1):
        path[i] = back[i + 1, path[i + 1]]
    return lags[path]


def measure_dtw(
    cur_mat: np.ndarray,
    ref: np.ndarray,
    t: np.ndarray,
    *,
    band: tuple[float, float],
    fs: float,
    window: tuple[float, float],
    max_lag_s: float = 0.8,
    prefiltered: bool = False,
) -> np.ndarray:
    """DTW dv/v: warp the current trace onto the reference, slope of lag vs lapse.

    The strain-regularized warp recovers a full local time-shift path, so (like
    stretching) it tracks dv/v accurately even for large, smoothly varying
    changes (Yuan et al. 2021). NoisePy ``dtw_dvv``.
    """
    cur_mat = np.atleast_2d(cur_mat)
    out = np.full(cur_mat.shape[0], np.nan)
    sel = _causal_selection(t, clip_coda_window(t, window))  # causal branch only
    if sel is None:
        return out  # window outside the record
    reff = ref if prefiltered else bandpass(ref, fs, *band)
    curf = cur_mat if prefiltered else bandpass(cur_mat, fs, *band)
    tt = t[sel]
    max_lag = int(round(max_lag_s * fs))
    for d in range(cur_mat.shape[0]):
        lag = _dtw_path(curf[d, sel], reff[sel], max_lag) / fs
        out[d] = np.polyfit(tt, lag, 1)[0]  # physical dv/v
    return out


# ---------------------------------------------------------------------------
# Wavelet-domain estimators (Morlet CWT): WCS / WXS, WTS, WTDTW
# ---------------------------------------------------------------------------
def _morlet_cwt(
    x: np.ndarray, fs: float, freqs: np.ndarray, w0: float = 6.0
) -> np.ndarray:
    """Continuous wavelet transform with a Morlet wavelet (Torrence & Compo).

    Returns the complex coefficients ``W[freq, time]``. Implemented by FFT
    multiplication with the analytic Morlet spectrum at the scale for each
    frequency, so it is fast and dependency-free.
    """
    n = x.size
    dt = 1.0 / fs
    xh = np.fft.fft(x)
    omega = 2 * np.pi * np.fft.fftfreq(n, dt)
    W = np.empty((freqs.size, n), dtype=complex)
    for k, f in enumerate(freqs):
        s = (w0 + np.sqrt(2 + w0**2)) / (4 * np.pi * f)  # scale ↔ frequency
        norm = np.sqrt(2 * np.pi * s / dt) * np.pi ** (-0.25)
        psi = norm * np.exp(-0.5 * (s * omega - w0) ** 2) * (omega > 0)
        W[k] = np.fft.ifft(xh * psi)
    return W


def _cwt_setup(t, window, band, nfreq):
    """Causal crop + frequency grid + in-window mask shared by wavelet methods.

    ``window`` must already be clipped (see :func:`clip_coda_window`); the
    wavelet estimators return NaN before calling this when it is ``None``.
    """
    pad = 3.0
    reg = (t >= 0) & (t <= window[1] + pad)
    tt = t[reg]
    freqs = np.geomspace(band[0], band[1], nfreq)
    wsel = (tt >= window[0]) & (tt <= window[1])
    return reg, tt, freqs, wsel


def measure_wxs(
    cur_mat: np.ndarray,
    ref: np.ndarray,
    t: np.ndarray,
    *,
    band: tuple[float, float],
    fs: float,
    window: tuple[float, float],
    nfreq: int = 24,
    w0: float = 6.0,
    unwrap: bool = True,
) -> np.ndarray:
    """WCS / WXS dv/v: wavelet cross-spectrum phase delay, power-weighted slope.

    The cross-wavelet spectrum ``W_cur · conj(W_ref)`` gives a phase
    ``φ(f, τ)``; the delay ``δt = φ / (2π f)`` grows as ``τ · ε`` for stretch
    ``ε``, and the regression slope is converted to physical dv/v on return. A
    cross-power-weighted regression of ``δt`` on lapse ``τ`` over the
    time-frequency window yields dv/v (Mao et al. 2020; NoisePy ``wxs_dvv``).

    With ``unwrap=True`` the phase is **unwrapped in 2-D** — first along lapse
    (anchored at ``τ→0`` where ``δt→0``), then along frequency — so it resists
    the cycle-skipping that the raw (wrapped) phase suffers at large dv/v
    (Mao et al. 2020). Set ``unwrap=False`` to see the wrapped failure mode.
    """
    cur_mat = np.atleast_2d(cur_mat)
    out = np.full(cur_mat.shape[0], np.nan)
    win = clip_coda_window(t, window)
    if _causal_selection(t, win) is None:
        return out  # window outside the record
    reg, tt, freqs, wsel = _cwt_setup(t, win, band, nfreq)
    Wref = _morlet_cwt(ref[reg], fs, freqs, w0)
    Tg = np.broadcast_to(tt, (freqs.size, tt.size))[:, wsel].ravel()
    for d in range(cur_mat.shape[0]):
        Wcur = _morlet_cwt(cur_mat[d, reg], fs, freqs, w0)
        Wxy = Wcur * np.conj(Wref)
        phase = np.angle(Wxy)  # [nfreq, ntime], wrapped to (-pi, pi]
        if unwrap:
            phase = np.unwrap(phase, axis=1)  # along lapse, anchored at tau→0
            phase = np.unwrap(phase, axis=0)  # then along frequency
        dt = (phase / (2 * np.pi * freqs[:, None]))[:, wsel].ravel()
        wgt = np.abs(Wxy)[:, wsel].ravel()
        out[d] = np.sum(wgt * Tg * dt) / (
            np.sum(wgt * Tg * Tg) + 1e-30
        )  # physical dv/v
    return out


def measure_wts(
    cur_mat: np.ndarray,
    ref: np.ndarray,
    t: np.ndarray,
    *,
    band: tuple[float, float],
    fs: float,
    window: tuple[float, float],
    nfreq: int = 12,
    w0: float = 6.0,
    eps_max: float = 0.06,
    n_eps: int = 121,
) -> np.ndarray:
    """WTS dv/v: stretching applied per scale of the wavelet transform.

    Each frequency row of the (real part of the) CWT is a narrow-band trace; the
    stretch that best aligns current to reference is found per scale and pooled,
    power-weighted (NoisePy ``wts_dvv``). Being a stretching variant it is robust
    to large dv/v, like time-domain TS.
    """
    cur_mat = np.atleast_2d(cur_mat)
    win = clip_coda_window(t, window)
    if _causal_selection(t, win) is None:
        return np.full(cur_mat.shape[0], np.nan)  # window outside the record
    reg, tt, freqs, wsel = _cwt_setup(t, win, band, nfreq)
    Wref = _morlet_cwt(ref[reg], fs, freqs, w0).real
    es = np.linspace(-eps_max, eps_max, n_eps)
    banks = []
    for k in range(freqs.size):
        trials = np.stack([np.interp(tt / (1.0 + e), tt, Wref[k])[wsel] for e in es])
        trials /= np.linalg.norm(trials, axis=1, keepdims=True) + 1e-12
        banks.append(trials)
    out = np.full(cur_mat.shape[0], np.nan)
    for d in range(cur_mat.shape[0]):
        Wcur = _morlet_cwt(cur_mat[d, reg], fs, freqs, w0).real
        num = den = 0.0
        for k in range(freqs.size):
            seg = Wcur[k, wsel]
            seg = seg / (np.linalg.norm(seg) + 1e-12)
            cc = banks[k] @ seg
            i = int(np.argmax(cc))
            wgt = np.linalg.norm(Wcur[k, wsel])
            num += wgt * (es[i] + _parabolic(cc, i) * (es[1] - es[0]))
            den += wgt
        # pooled epsilon -> physical dv/v, exact map (see eps_to_dvv)
        out[d] = eps_to_dvv(num / (den + 1e-30))
    return out


def measure_wtdtw(
    cur_mat: np.ndarray,
    ref: np.ndarray,
    t: np.ndarray,
    *,
    band: tuple[float, float],
    fs: float,
    window: tuple[float, float],
    max_lag_s: float = 0.8,
) -> np.ndarray:
    """WTDTW dv/v: DTW on the wavelet-reconstructed band (NoisePy ``wtdtw_dvv``).

    The CWT is summed over the band to a wavelet-filtered trace, then the
    strain-regularized DTW measures the warp — a wavelet-domain cousin of DTW,
    likewise robust to large dv/v.
    """
    cur_mat = np.atleast_2d(cur_mat)
    win = clip_coda_window(t, window)
    if _causal_selection(t, win) is None:
        return np.full(cur_mat.shape[0], np.nan)  # window outside the record
    reg, tt, freqs, wsel = _cwt_setup(t, win, band, nfreq=12)
    Wref = _morlet_cwt(ref[reg], fs, freqs, 6.0).real.sum(axis=0)
    max_lag = int(round(max_lag_s * fs))
    twin = tt[wsel]
    out = np.full(cur_mat.shape[0], np.nan)
    for d in range(cur_mat.shape[0]):
        rec = _morlet_cwt(cur_mat[d, reg], fs, freqs, 6.0).real.sum(axis=0)
        lag = _dtw_path(rec[wsel], Wref[wsel], max_lag) / fs
        out[d] = np.polyfit(twin, lag, 1)[0]  # physical dv/v
    return out


# All seven NoisePy monitoring estimators, reproduced live (Yuan et al. 2021).
METHODS = {
    "stretching (TS)": measure_stretching,
    "WCC": measure_wcc,
    "DTW": measure_dtw,
    "MWCS": measure_mwcs,
    "WCS": measure_wxs,
    "WTS": measure_wts,
    "WTDTW": measure_wtdtw,
}


def measure(name: str, cur_mat, ref, t, **kw):
    """Dispatch to a named estimator (stretching returns (dvv, cc); others dvv)."""
    fn = METHODS[name]
    out = fn(cur_mat, ref, t, **kw)
    return out[0] if isinstance(out, tuple) else out


# ---------------------------------------------------------------------------
# Frequency-dependent coda (decay scales with frequency) and artifacts
# ---------------------------------------------------------------------------
def make_freqdep_coda(
    *,
    maxlag_s: float = 50.0,
    fs: float = 50.0,
    band: tuple[float, float] = (0.2, 8.0),
    qc: float = 30.0,
    n_sub: int = 12,
    seed: int = 0,
) -> tuple[np.ndarray, np.ndarray]:
    """Coda with frequency-dependent scattering + absorption via the 2D RT model.

    Each narrow sub-band is shaped by its own :func:`rt_envelope_2d` with a
    frequency-dependent absorption ``b(f) = 2 pi f / Qc`` (energy rate), so the
    late-coda *amplitude* still decays as ``exp(-pi f |t| / Qc)`` -- the same
    coda-Q law as before -- but now under the physically grounded RT envelope
    (causal ballistic onset + diffusive build-up). The scattering mean free time
    tracks the absorption time (``t_mean_free = 1/b``), as for crustal coda where
    the two are comparable.

    High-frequency energy decays faster (shorter coda), so the *same* late lapse
    window holds plenty of signal at low frequency but mostly noise at high
    frequency — which is exactly why a fixed coda window must not be reused
    across frequency bands.
    """
    rng = np.random.default_rng(seed)
    nlag = int(round(maxlag_s * fs))
    t = np.arange(-nlag, nlag + 1) / fs
    centers = np.geomspace(band[0], band[1], n_sub)
    t_ball = 0.04 * maxlag_s
    coda = np.zeros_like(t)
    for fc in centers:
        sub = bandpass(rng.standard_normal(t.size), fs, fc / 1.2, fc * 1.2)
        b = 2.0 * np.pi * fc / qc  # energy absorption rate at f
        env = rt_envelope_2d(t, t_ball=t_ball, t_mean_free=1.0 / b, b=b)
        coda += sub * env
    coda = 0.5 * (coda + coda[::-1])
    coda /= np.sqrt(np.mean(coda**2))
    return t, coda


def add_clock_drift(
    ccfs: np.ndarray, t: np.ndarray, *, drift_s_per_day: float, onset_day: int = 0
) -> np.ndarray:
    """Inject a station-timing (clock) error: a growing shift of the whole CCF.

    A clock error delays the entire correlation by τ(day), moving the zero-lag
    peak. Unlike a velocity change it is a *constant* lag (independent of lapse),
    so it appears with opposite sign on the causal and acausal branches — the
    diagnostic that separates it from a real dv/v.
    """
    out = np.empty_like(ccfs)
    for d in range(ccfs.shape[0]):
        tau = drift_s_per_day * max(0, d - onset_day)
        out[d] = np.interp(t - tau, t, ccfs[d])
    return out


def add_seasonal_late_noise(
    ccfs: np.ndarray,
    t: np.ndarray,
    days: np.ndarray,
    *,
    fs: float,
    onset_s: float,
    dvv_amp: float = 0.004,
    jitter: float = 0.06,
    band: tuple[float, float] = (0.2, 8.0),
    seed: int = 9,
) -> np.ndarray:
    """Seasonal noise-source effect confined to the late coda (lapse > onset).

    A seasonally changing noise-source distribution warps the *late* coda by a
    small seasonal apparent stretch (plus some seasonal jitter), while the early
    coda is unaffected. A late measurement window then reports a **coherent
    spurious seasonal dv/v**; an earlier, higher-SNR window does not. This is the
    waveform-level version of the Zhan (2013) / Daskalakis (2016) warning.
    """
    rng = np.random.default_rng(seed)
    ramp = 1.0 / (1.0 + np.exp(-(np.abs(t) - onset_s)))  # 0 early → 1 in late coda
    out = np.empty_like(ccfs)
    rms = np.sqrt(np.mean(ccfs**2))
    for d in range(ccfs.shape[0]):
        season = np.sin(2 * np.pi * days[d] / YEAR_D)
        warped = impose_dvv(ccfs[d], t, dvv_amp * season)
        n = bandpass(rng.standard_normal(t.size), fs, *band) * ramp
        n *= jitter * rms * abs(season) / (np.sqrt(np.mean(n**2)) + 1e-12)
        out[d] = (1 - ramp) * ccfs[d] + ramp * warped + n
    return out


# ---------------------------------------------------------------------------
# Reference strategies — Brenguier et al. (2014) joint inversion
# ---------------------------------------------------------------------------
def measure_inversion(
    ccfs: np.ndarray,
    t: np.ndarray,
    *,
    band: tuple[float, float],
    fs: float,
    window: tuple[float, float],
    block_days: int = 7,
    max_lag_blocks: int = 10,
    smooth: float = 5.0,
    prefiltered: bool = False,
) -> np.ndarray:
    """Brenguier et al. (2014)-style joint inversion for a continuous dv/v series.

    Instead of referencing every day to one stack, measure the *relative* dv/v
    between many pairs of short (weekly) stacks and invert the over-determined
    system ``x_i − x_j = m_ij`` (coherence-weighted, with a smoothness penalty)
    for the per-block series ``x``. Using many references makes the result robust
    to the choice of any single one, and — unlike a moving reference — it
    preserves the long-term trend.
    """
    ndays = ccfs.shape[0]
    win = clip_coda_window(t, window)
    if win is None or int(_window_mask(t, win).sum()) < MIN_WINDOW_SAMPLES:
        return np.full(ndays, np.nan)  # window outside the record
    edges = np.arange(0, ndays - block_days + 1, block_days)
    centers = edges + block_days // 2
    stacks = np.stack([ccfs[e : e + block_days].mean(axis=0) for e in edges])
    m = stacks.shape[0]

    rows, cols, vals, data, weights = [], [], [], [], []
    eq = 0
    for j in range(m):
        dvv_j, cc_j = measure_stretching(
            stacks,
            stacks[j],
            t,
            band=band,
            fs=fs,
            window=window,
            eps_max=0.03,
            n_eps=81,
            prefiltered=prefiltered,
        )
        for i in range(j + 1, min(m, j + max_lag_blocks + 1)):
            rows += [eq, eq]
            cols += [i, j]
            vals += [1.0, -1.0]
            data.append(dvv_j[i])
            weights.append(max(cc_j[i], 0.0))
            eq += 1
    G = np.zeros((eq, m))
    for r, c, v in zip(rows, cols, vals, strict=True):
        G[r, c] = v
    d = np.asarray(data)
    w = np.sqrt(np.asarray(weights))
    # Second-difference smoothing rows.
    S = np.zeros((m - 2, m))
    for k in range(m - 2):
        S[k, k : k + 3] = [smooth, -2 * smooth, smooth]
    # Anchor the mean to zero so the system is determined.
    A = np.vstack([G * w[:, None], S, np.ones((1, m))])
    b = np.concatenate([d * w, np.zeros(m - 2), [0.0]])
    x, *_ = np.linalg.lstsq(A, b, rcond=None)
    x -= x[: max(1, m // 20)].mean()  # baseline to the early period
    return np.interp(np.arange(ndays), centers, x)


# ---------------------------------------------------------------------------
# Time-axis helpers for synthetic dv/v(t) series. The tutorial ground-truth
# curves (volcano, earthquake, landslide, groundwater) are not part of the
# installed package: they live in ``examples/tutorial_curves.py`` and the figure
# builders that use them in ``examples/demo_figures.py``.
# ---------------------------------------------------------------------------
def _days(years: float = 3.0) -> np.ndarray:
    return np.arange(0, int(years * YEAR_D))


def _seasonal(days: np.ndarray, amp: float, phase_d: float = 0.0) -> np.ndarray:
    return amp * np.sin(2 * np.pi * (days - phase_d) / YEAR_D)


# ---------------------------------------------------------------------------
# Self-check: a clean measurement must return the imposed dv/v
# ---------------------------------------------------------------------------
@dataclass
class Synth:
    """Bundle of the shared synthetic geometry used across experiments."""

    fs: float = 50.0
    maxlag_s: float = 50.0
    t: np.ndarray = field(init=False)
    ref: np.ndarray = field(init=False)

    def __post_init__(self) -> None:
        self.t, self.ref = make_coda(maxlag_s=self.maxlag_s, fs=self.fs, seed=0)


def _self_check() -> None:
    s = Synth()
    truth = np.array([-0.003, 0.0, 0.004])
    cur = np.stack([impose_dvv(s.ref, s.t, x) for x in truth])
    rec, cc = measure_stretching(
        cur, s.ref, s.t, band=(0.3, 2.0), fs=s.fs, window=(8, 35)
    )
    err = np.max(np.abs(rec - truth))
    assert err < 2e-4, f"stretching self-check failed: max err {err:.2e}"
    assert np.all(cc > 0.999), f"noiseless cc too low: {cc}"
    print(f"self-check OK: noiseless stretching max error {err:.1e}")


# ---------------------------------------------------------------------------
# Plot style and figure helpers. The figure builders themselves (fig_*,
# FIGURES, build_all) live outside the installed package, in
# ``examples/demo_figures.py``, because they draw on the tutorial curves.
# ---------------------------------------------------------------------------
def apply_style() -> None:
    import matplotlib as mpl

    # Figures are embedded at ~text width on US-letter (GJI ~6.5 in), so the base
    # font is set large enough to stay legible after the LaTeX \includegraphics
    # scaling (figures are authored close to text width, so scaling is ~1).
    mpl.rcParams.update(
        {
            "figure.dpi": 150,
            "savefig.dpi": 300,
            "font.size": 12.0,
            "axes.titlesize": 12.5,
            "axes.labelsize": 12.0,
            "xtick.labelsize": 10.5,
            "ytick.labelsize": 10.5,
            "legend.fontsize": 10.0,
            "font.family": "sans-serif",
            "font.sans-serif": ["Optima", "Avenir Next", "PT Sans", "DejaVu Sans"],
            "axes.spines.top": False,
            "axes.spines.right": False,
            "axes.grid": True,
            "grid.alpha": 0.25,
            "axes.titleweight": "medium",
            "figure.facecolor": "white",
            "legend.frameon": False,
            "lines.linewidth": 1.4,
        }
    )


def _yrs(days: np.ndarray) -> np.ndarray:
    return days / YEAR_D


def _trailing_stack(ccfs: np.ndarray, k: int) -> np.ndarray:
    if k <= 1:
        return ccfs
    # Trailing mean of the last k days (shorter at the start), as a difference
    # of float64 cumulative sums: O(ndays * nlag) instead of O(ndays * k * nlag).
    ndays = ccfs.shape[0]
    csum = np.cumsum(ccfs, axis=0, dtype=np.float64)
    out = np.empty_like(csum)
    out[:k] = csum[:k]
    np.subtract(csum[k:], csum[:-k], out=out[k:])  # window sum over [d-k+1, d]
    counts = np.minimum(np.arange(1, ndays + 1), k).astype(np.float64)
    out /= counts[:, None]
    return out


def _envelope(x: np.ndarray, fs: float, smooth_s: float = 2.0) -> np.ndarray:
    n = max(1, int(smooth_s * fs))
    return np.convolve(np.abs(x), np.ones(n) / n, mode="same")


def coda_window_from_envelope(
    t: np.ndarray,
    ref: np.ndarray,
    fs: float,
    band: tuple[float, float],
    *,
    t_start: float = 3.0,
    floor_factor: float = 1.8,
    floor_window: tuple[float, float] = (40.0, 50.0),
    persist_s: float = 3.0,
    smooth_s: float = 1.5,
) -> tuple[float, float]:
    """Pick the coda window automatically: track the envelope, stop where it flattens.

    Band-passes ``ref`` (ideally a long-term, low-noise reference stack, not a
    single noisy daily CCF), smooths its envelope, and estimates a noise floor
    from the late lapse-time window ``floor_window`` (assumed, for a maxlag long
    enough, to already be dominated by noise regardless of band). The window end
    is the first lapse time past ``t_start`` where the envelope stays within
    ``floor_factor`` of that floor for at least ``persist_s`` seconds (a
    sustained flattening, not a single noisy dip) -- the same practice as
    tracking the coda envelope by eye and stopping where it visibly flattens,
    made automatic and reproducible.

    Frequency-dependent intrinsic attenuation means high-frequency coda energy
    falls into the noise floor much sooner than low-frequency coda (see
    :func:`make_freqdep_coda`), so this returns a *shorter* window at high
    frequency and a *longer* one at low frequency without being told the band
    in advance -- it discovers the covariation from the data.
    """
    bp = bandpass(ref, fs, *band)
    env = _envelope(bp, fs, smooth_s=smooth_s)
    pos = t >= 0
    tp, envp = t[pos], env[pos]
    fmask = (tp >= floor_window[0]) & (tp <= floor_window[1])
    floor = np.median(envp[fmask]) if fmask.any() else envp[-1]
    flat = envp <= floor_factor * floor
    persist_n = max(1, int(persist_s * fs))
    sustained = (
        np.convolve(flat.astype(float), np.ones(persist_n), mode="valid")
        >= persist_n - 0.5
    )
    tsus = tp[: len(sustained)]
    candidates = np.where((tsus >= t_start) & sustained)[0]
    t_end = float(tsus[candidates[0]]) if len(candidates) else float(tp[-1])
    return t_start, t_end


# One colour + line style per NoisePy estimator, grouped by family:
# time-domain warp (solid), phase (dashed), wavelet (dash-dot).
_MSTYLE = {
    "stretching (TS)": (C["alt"], "-"),
    "WCC": (C["groundwater"], "-"),
    "DTW": (C["landslide"], "-"),
    "MWCS": (C["bad"], "--"),
    "WCS": (C["volcano"], "--"),
    "WTS": ("#00897b", "-."),
    "WTDTW": ("#8d6e63", "-."),
}


def network_dvv(
    truth: np.ndarray,
    *,
    n_pairs: int = 9,
    n_comp: int = 6,
    band: tuple[float, float] = (0.5, 2.0),
    window: tuple[float, float] = (8.0, 35.0),
    seed: int = 123,
) -> dict:
    """Hierarchical network synthesis → per-scheme network dv/v(t) and σ(t).

    Builds ``n_pairs`` station pairs (heterogeneous quality, with ±~15 % spatial
    variability in the true dv/v), each a coherence-weighted average over
    ``n_comp`` cross-components, then aggregates the pairs to a network series
    under uncertainty conventions all common in the literature:

    - ``"weighted_se"`` — coherence-weighted pair mean; σ = weighted standard
      **error** with effective sample size ``(Σw)²/Σw²``;
    - ``"unweighted_se"`` — equal-weight pair mean; σ = standard **error**
      ``std/√N``;
    - ``"unweighted_sd"`` — equal-weight pair mean; σ = standard **deviation**
      (the between-pair scatter, *not* divided by √N).

    The means nearly coincide; the σ's differ by ~√N purely from the SE-vs-SD
    and weighting choices. Returns ``{"truth", "es", scheme: {"dvv","sigma"}}``.
    """
    s = Synth()
    pair_snr = np.linspace(11.0, 2.5, n_pairs)  # some pairs poor
    rng = np.random.default_rng(seed)
    pair_scale = 1.0 + 0.15 * rng.standard_normal(n_pairs)  # spatial variability
    pair_dvv, pair_w, es = [], [], None
    for p in range(n_pairs):
        pt = truth * pair_scale[p]
        dvvc, ccc = [], []
        for c in range(n_comp):
            snr = pair_snr[p] * (0.7 + 0.6 * c / max(1, n_comp - 1))
            _, refc = make_coda(maxlag_s=s.maxlag_s, fs=s.fs, seed=300 + p * 7 + c)
            ccfs = daily_ccfs(
                s.t, [refc], [pt], fs=s.fs, snr=snr, seed=seed + p * 7 + c
            )
            es, cc = stretching_cc(ccfs, refc, s.t, band=band, fs=s.fs, window=window)
            d, pk = peak_dvv(es, cc)
            dvvc.append(d)
            ccc.append(np.clip(pk, 0, None))
        dvvc, ccc = np.array(dvvc), np.array(ccc)
        pair_dvv.append((ccc * dvvc).sum(0) / (ccc.sum(0) + 1e-12))  # A-weighted/pair
        pair_w.append(ccc.mean(0))
    pair_dvv, pair_w = np.array(pair_dvv), np.array(pair_w)

    U = pair_dvv.mean(0)
    sd = pair_dvv.std(0, ddof=1)
    sw = pair_w.sum(0)
    W = (pair_w * pair_dvv).sum(0) / sw
    neff = sw**2 / (pair_w**2).sum(0)
    W_se = np.sqrt((pair_w * (pair_dvv - W) ** 2).sum(0) / sw / neff)
    return {
        "truth": truth,
        "es": es,
        "pair_dvv": pair_dvv,  # [n_pairs, ndays] -- the individual pair curves
        "pair_snr": pair_snr,
        "weighted_se": {"dvv": W, "sigma": W_se},
        "unweighted_se": {"dvv": U, "sigma": sd / np.sqrt(n_pairs)},
        "unweighted_sd": {"dvv": U, "sigma": sd},
    }


def branch_combines(dc: np.ndarray, da: np.ndarray) -> dict[str, np.ndarray]:
    """Ways to combine a causal and acausal per-branch dv/v into one series.

    - ``mean`` -- the standard symmetrization (average the two branches);
    - ``greatest`` -- the user's rule: keep the branch with the larger velocity
      *drop* (the more negative dv/v), i.e. the side of greatest change;
    - ``abs_greatest`` -- keep the branch with the larger |dv/v| regardless of sign.
    """
    mean = 0.5 * (dc + da)
    greatest = np.where(dc <= da, dc, da)  # more-negative branch
    abs_greatest = np.where(np.abs(dc) >= np.abs(da), dc, da)
    return {"mean": mean, "greatest": greatest, "abs_greatest": abs_greatest}


if __name__ == "__main__":
    _self_check()
