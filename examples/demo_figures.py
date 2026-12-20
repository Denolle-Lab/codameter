#!/usr/bin/env python3
"""Figure builders for the synthetic dv/v demos (survey, deviations, Bayes).

These used to live inside the installed package (``codameter.synthetic_demo``
``fig_*``/``build_all``, ``codameter.deviations.build_figs``,
``codameter.uq_bayes.build_figs``). They moved here, outside ``src/``, because
they draw on the tutorial ground-truth curves in :mod:`tutorial_curves`, which
must not ship in the installed package (see that module's docstring). The
measurement machinery they call is still imported from ``codameter``.

Each ``fig_*`` builder returns a Matplotlib Figure so callers choose to save or
display (the Quarto pages import this module). Run from the repo root::

    python examples/demo_figures.py survey      # demo_1 ... demo_9, demo_13 ... demo_15
    python examples/demo_figures.py deviations  # demo_10, demo_11 (slow)
    python examples/demo_figures.py bayes       # demo_12
    python examples/demo_figures.py all --outdir literature/figs
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))

from tutorial_curves import (  # noqa: E402
    earthquake_truth,
    groundwater_truth,
    landslide_truth,
    volcano_truth,
)

from codameter import deviations as D  # noqa: E402
from codameter import uq_bayes as B  # noqa: E402
from codameter.synthetic_demo import (  # noqa: E402
    _MSTYLE,
    METHODS,
    PCT,
    YEAR_D,
    C,
    Synth,
    _days,
    _envelope,
    _seasonal,
    _trailing_stack,
    _yrs,
    add_clock_drift,
    add_seasonal_late_noise,
    apply_style,
    bandpass,
    branch_combines,
    coda_window_from_envelope,
    branch_daily_ccfs,
    daily_ccfs,
    impose_dvv,
    make_coda,
    make_freqdep_coda,
    measure,
    measure_inversion,
    measure_stretching,
    measure_stretching_moving,
    network_dvv,
    peak_dvv,
    stretching_cc,
)

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTDIR = ROOT / "literature" / "figs"


# ---------------------------------------------------------------------------
# Survey figures (formerly codameter.synthetic_demo.fig_*).
# ---------------------------------------------------------------------------
def fig_methods(seed: int = 11):
    """Estimator choice — all seven NoisePy monitoring estimators (Yuan et al.
    2021): agreement on small dv/v, distinct failure modes when it is large."""
    import matplotlib.pyplot as plt

    s = Synth()
    band, win = (0.5, 2.0), (8.0, 35.0)
    # (a) clean recovery across a range of small dv/v.
    trues = np.linspace(-0.005, 0.005, 11)
    cur = np.stack([impose_dvv(s.ref, s.t, x) for x in trues])
    recs = {
        m: measure(m, cur, s.ref, s.t, band=band, fs=s.fs, window=win) for m in METHODS
    }
    # (b) the same clean recovery, swept over the full +/-5 % range, to show
    # exactly where and how each estimator family breaks from the 1:1 line.
    trues_wide = np.linspace(-0.05, 0.05, 41)
    cur_wide = np.stack([impose_dvv(s.ref, s.t, x) for x in trues_wide])
    recs_wide = {
        m: measure(m, cur_wide, s.ref, s.t, band=band, fs=s.fs, window=win)
        for m in METHODS
    }
    # (c) a large, smoothly varying change (landslide pre-failure); decimate days
    # so the per-day DTW/WTDTW warps stay fast.
    days = _days(3.0)[::3]
    truth = landslide_truth(days)
    ccfs = daily_ccfs(s.t, [s.ref], [truth], fs=s.fs, snr=10.0, seed=seed)
    bandL, winL = (2.0, 6.0), (2.0, 10.0)
    sub = dict(subwin_s=2.0, step_s=1.0)  # short window needs short sub-windows
    recL = {}
    for m in METHODS:
        kw = dict(band=bandL, fs=s.fs, window=winL)
        if m in ("WCC", "MWCS"):
            kw.update(sub)
        recL[m] = measure(m, ccfs, s.ref, s.t, **kw)

    fig, (axA, axB, axC) = plt.subplots(1, 3, figsize=(9.8, 3.6))
    axA.plot([-0.5, 0.5], [-0.5, 0.5], color="0.6", lw=1, ls=":", label="1:1 (truth)")
    for m in METHODS:
        col, ls = _MSTYLE[m]
        axA.plot(
            trues * PCT,
            recs[m] * PCT,
            ls=ls,
            marker="o",
            ms=3,
            lw=1.2,
            color=col,
            label=m,
        )
    axA.set(
        xlabel="true dv/v (%)",
        ylabel="recovered dv/v (%)",
        title="(a) clean, small dv/v",
    )
    axA.legend(loc="upper left", fontsize=8, ncol=2)
    axB.plot([-5, 5], [-5, 5], color="0.6", lw=1, ls=":", label="1:1 (truth)")
    for m in METHODS:
        col, ls = _MSTYLE[m]
        axB.plot(
            trues_wide * PCT,
            recs_wide[m] * PCT,
            ls=ls,
            lw=1.3,
            color=col,
            alpha=0.9,
            label=m,
        )
    axB.set(
        xlabel="true dv/v (%)",
        ylabel="recovered dv/v (%)",
        title="(b) clean, $\\pm 5\\,\\%$ sweep",
    )
    axB.legend(loc="upper left", fontsize=7.5, ncol=2)
    axC.plot(_yrs(days), truth * PCT, color=C["truth"], lw=2.6, label="truth")
    for m in METHODS:
        col, ls = _MSTYLE[m]
        axC.plot(
            _yrs(days), recL[m] * PCT, ls=ls, color=col, lw=1.2, alpha=0.9, label=m
        )
    axC.set(
        xlabel="time (years)",
        ylabel="dv/v (%)",
        title="(c) large dv/v — MWCS cycle-skips",
    )
    axC.legend(loc="lower left", fontsize=8, ncol=2)
    fig.tight_layout()
    return fig


def fig_aggregation(seed: int = 88):
    """Cross-component aggregation for one station pair, two ways that propagate
    uncertainty differently: peak-pick each component then average the dv/v, vs
    average the CC(epsilon, t) images first then peak-pick once."""
    import matplotlib.pyplot as plt

    s = Synth()
    days = _days(3.0)
    # A modest-amplitude signal so the *workflow* differences are visible (they
    # are set by noise, ~0.04 %, and would be dwarfed by a large dv/v).
    truth = _seasonal(days, 0.0012, 60)
    truth = truth - 0.0008 * (days >= int(1.5 * YEAR_D))
    band, win = (0.5, 2.0), (8.0, 35.0)
    snrs = [14.0, 11.0, 9.0, 1.0, 0.8, 0.6]  # three good, three poor components
    images = []
    for c, snr in enumerate(snrs):
        _, refc = make_coda(maxlag_s=s.maxlag_s, fs=s.fs, seed=100 + c)
        ccfs = daily_ccfs(s.t, [refc], [truth], fs=s.fs, snr=snr, seed=seed + c)
        es, cc = stretching_cc(ccfs, refc, s.t, band=band, fs=s.fs, window=win)
        images.append(cc)
    images = np.array(images)  # [ncomp, ndays, n_eps]
    dvv_c, cc_c = zip(*[peak_dvv(es, im) for im in images], strict=True)
    dvv_c, cc_c = np.array(dvv_c), np.clip(np.array(cc_c), 0, None)
    # Approach A — peak per component, then average across components. Its
    # uncertainty is the *ensemble spread* of the per-component picks (the grey
    # lines), inflated by the poor components.
    A_unw = dvv_c.mean(axis=0)
    A_wt = (cc_c * dvv_c).sum(axis=0) / (cc_c.sum(axis=0) + 1e-12)
    # Approach B — average the CC images, then peak-pick once. Its uncertainty is
    # the *local width of the averaged CC peak* (a half-max/FWHM-style width
    # around the peak, not a moment over the full search range -- the latter is
    # dominated by the width of the epsilon search window itself, not by how
    # sharp the peak actually is, and barely varies day to day).
    mean_img = images.mean(axis=0)
    B, _ = peak_dvv(es, mean_img)
    peak_val = mean_img.max(axis=1)
    w_local = np.clip(mean_img - (peak_val / 2.0)[:, None], 0, None)
    mu_local = (w_local * es).sum(1) / w_local.sum(1)
    sig_B = np.sqrt((w_local * (es - mu_local[:, None]) ** 2).sum(1) / w_local.sum(1))

    # Shared y-limits so (a) and (b) are directly comparable, sized to fit
    # Approach A's real (unclipped) excursions -- the per-component grey lines
    # go further still (poor components swing to +/-6 %) but are background
    # context, not the point, so they are allowed to clip at the edges.
    ylim = (-1.4, 1.4)

    fig, (axA, axB) = plt.subplots(1, 2, figsize=(6.9, 3.6))
    for d in dvv_c:
        axA.plot(_yrs(days), d * PCT, color="0.8", lw=0.4)
    axA.plot(
        _yrs(days),
        A_unw * PCT,
        color=C["bad"],
        lw=0.7,
        alpha=0.6,
        label="A: avg dv/v (unweighted)",
    )
    axA.plot(
        _yrs(days),
        A_wt * PCT,
        color=C["landslide"],
        lw=0.7,
        alpha=0.6,
        label="A: avg dv/v (CC-weighted)",
    )
    axA.fill_between(
        _yrs(days),
        (B - sig_B) * PCT,
        (B + sig_B) * PCT,
        color=C["groundwater"],
        alpha=0.18,
        lw=0,
        label="B uncertainty = CC-peak width",
    )
    axA.plot(
        _yrs(days),
        B * PCT,
        color=C["groundwater"],
        lw=1.8,
        label="B: avg CC images, then peak",
    )
    axA.plot(_yrs(days), truth * PCT, color=C["truth"], lw=2.4, label="truth")
    axA.set(
        xlabel="time (years)",
        ylabel="dv/v (%)",
        ylim=ylim,
        title="(a) Component aggregation: three recipes",
    )
    leg = axA.legend(loc="lower left", fontsize=7.5, frameon=True)
    leg.get_frame().set(facecolor="white", alpha=0.9, edgecolor="0.7")
    extent = [_yrs(days)[0], _yrs(days)[-1], es[0] * PCT, es[-1] * PCT]
    im = axB.imshow(
        mean_img.T,
        aspect="auto",
        origin="lower",
        extent=extent,
        cmap="magma_r",  # reversed: dark = high CC, matching the paper's convention
        vmin=0,
    )
    cbar = fig.colorbar(im, ax=axB, pad=0.02)
    cbar.set_label("coherence CC (dark = high)")
    axB.plot(_yrs(days), B * PCT, color="white", lw=1.2, label="peak of mean CC (B)")
    axB.plot(_yrs(days), truth * PCT, color="black", lw=1.0, ls="--", label="truth")
    axB.set(
        xlabel="time (years)",
        ylabel="dv/v candidate (%)",
        ylim=ylim,
        title="(b) averaged CC(dv/v, t) image (B)",
    )
    axB.legend(loc="upper right", fontsize=8)
    fig.tight_layout()
    return fig


def fig_uncertainty(seed: int = 123):
    """Station-pair aggregation: the recovered dv/v agrees across schemes, but the
    *reported uncertainty* differs by ~√N — so the same network gives a
    'significant' or 'not significant' change on an undocumented choice."""
    import matplotlib.pyplot as plt

    days = _days(3.0)
    truth = _seasonal(days, 0.0012, 60) - 0.0008 * (days >= int(1.5 * YEAR_D))
    R = network_dvv(truth, seed=seed)
    schemes = [
        ("weighted_se", C["landslide"], "CC-weighted, std. error"),
        ("unweighted_se", C["groundwater"], "unweighted, std. error"),
        ("unweighted_sd", C["bad"], "unweighted, std. deviation"),
    ]
    yr = _yrs(days)

    fig, (axA, axB) = plt.subplots(1, 2, figsize=(6.9, 3.6))
    axA.plot(yr, truth * PCT, color=C["truth"], lw=2.4, label="network truth")
    for key, col, lab in schemes:
        m, sg = R[key]["dvv"], R[key]["sigma"]
        axA.fill_between(
            yr, (m - sg) * PCT, (m + sg) * PCT, color=col, alpha=0.18, lw=0
        )
        axA.plot(yr, m * PCT, color=col, lw=1.0, alpha=0.9, label=lab)
    axA.set(
        xlabel="time (years)",
        ylabel="dv/v (%)",
        ylim=(-0.35, 0.3),
        title="(a) same mean, different error bands",
    )
    axA.legend(loc="lower left", fontsize=8)
    meds = {}
    for key, col, lab in schemes:
        sg = R[key]["sigma"] * PCT
        axB.plot(yr, sg, color=col, lw=1.3, label=lab)
        meds[key] = float(np.median(sg))
    ratio = meds["unweighted_sd"] / meds["weighted_se"]
    axB.set(
        xlabel="time (years)",
        ylabel=r"reported 1$\sigma$ on dv/v (%)",
        title=f"(b) the error bar is a choice (≈{ratio:.1f}× range)",
    )
    axB.legend(loc="upper left", fontsize=8)
    fig.tight_layout()
    return fig



def fig_network_pairs(seed: int = 123):
    """The per-pair spread that Fig. fig:uncertainty's network-level view hides.

    A basin-scale, urban ambient-noise deployment (in the style of the San
    Gabriel Valley groundwater network of Clements & Denolle 2018 -- an
    illustrative, not a literal, reproduction of that network's exact station
    geometry) has station pairs of heterogeneous quality: some pairs sit on
    thick, well-coupled sediment with high SNR, others are noisier. Plotting
    the individual per-pair dv/v(t) curves (not just the network-aggregate
    mean and its error bars, as in Fig. fig:uncertainty) shows that the true
    pair-to-pair spread is wider than any of the three network conventions'
    error bars communicate on their own.
    """
    import matplotlib.pyplot as plt
    from matplotlib.colors import Normalize

    days = _days(3.0)
    truth = _seasonal(days, 0.0012, 60) - 0.0008 * (days >= int(1.5 * YEAR_D))
    R = network_dvv(truth, seed=seed)
    pair_dvv, pair_snr = R["pair_dvv"], R["pair_snr"]
    yr = _yrs(days)

    fig, ax = plt.subplots(figsize=(6.0, 4.0))
    order = np.argsort(-pair_snr)  # best SNR first, for a readable legend/colour ramp
    cmap = plt.get_cmap("viridis")
    for rank, p in enumerate(order):
        ax.plot(
            yr,
            pair_dvv[p] * PCT,
            color=cmap(rank / max(1, len(order) - 1)),
            lw=0.9,
            alpha=0.85,
        )
    ax.plot(yr, truth * PCT, color=C["truth"], lw=2.4, label="network truth")
    lo = np.nanmin(pair_dvv, axis=0) * PCT
    hi = np.nanmax(pair_dvv, axis=0) * PCT
    ax.fill_between(
        yr, lo, hi, color="0.5", alpha=0.15, lw=0, label="individual-pair range"
    )
    sm = plt.cm.ScalarMappable(
        cmap=cmap, norm=Normalize(vmin=pair_snr.min(), vmax=pair_snr.max())
    )
    cbar = fig.colorbar(sm, ax=ax, pad=0.02)
    cbar.set_label("pair SNR")
    ax.set(
        xlabel="time (years)",
        ylabel="dv/v (%)",
        title="Individual station-pair dv/v -- wider than the network error bar",
    )
    ax.legend(loc="lower left", fontsize=8.5)
    fig.tight_layout()
    return fig


def fig_window_band(seed: int = 66):
    """Coda window must scale with frequency band: a fixed late window is full of
    signal at low frequency but pure noise at high frequency."""
    import matplotlib.pyplot as plt

    s = Synth()
    tf, cf = make_freqdep_coda(fs=s.fs, seed=2)
    days = _days(2.0)
    truth = _seasonal(days, 0.0015, 60) - 0.0008 * days / days[-1]
    ccfs = daily_ccfs(
        tf, [cf], [truth], fs=s.fs, snr=15.0, gen_band=(0.2, 8.0), seed=seed
    )
    lowb, hib = (0.3, 0.8), (3.0, 6.0)
    fixed_w, adapt_w = (20.0, 40.0), (3.0, 12.0)
    hi_fixed, _ = measure_stretching(ccfs, cf, tf, band=hib, fs=s.fs, window=fixed_w)
    hi_adapt, _ = measure_stretching(ccfs, cf, tf, band=hib, fs=s.fs, window=adapt_w)

    env_lo = _envelope(bandpass(cf, s.fs, *lowb), s.fs)
    env_hi = _envelope(bandpass(cf, s.fs, *hib), s.fs)
    norm = env_lo.max()
    floor = env_lo[(np.abs(tf) > 45)].mean() / norm  # late-lapse noise proxy

    fig, (axA, axB) = plt.subplots(1, 2, figsize=(6.9, 3.6))
    m = tf >= 0
    axA.semilogy(
        tf[m], env_lo[m] / norm, color=C["alt"], lw=1.5, label="low band 0.3–0.8 Hz"
    )
    axA.semilogy(
        tf[m],
        env_hi[m] / norm,
        color=C["groundwater"],
        lw=1.5,
        label="high band 3–6 Hz",
    )
    axA.axhline(max(floor, 1e-3), color="0.5", ls=":", lw=1, label="noise floor")
    axA.axvspan(*fixed_w, color=C["bad"], alpha=0.15, lw=0)
    axA.axvspan(*adapt_w, color=C["groundwater"], alpha=0.12, lw=0)
    axA.set(
        xlabel="lapse time (s)",
        ylabel="coda envelope (norm.)",
        ylim=(1e-3, 2),
        title="(a) high-frequency coda decays first",
    )
    axA.legend(loc="upper right", fontsize=8.5)
    axA.text(30, 1.1e-3, "fixed 20–40 s\n= noise here", color=C["bad"], fontsize=8)
    axB.plot(_yrs(days), truth * PCT, color=C["truth"], lw=2.4, label="truth")
    axB.plot(
        _yrs(days),
        hi_fixed * PCT,
        color=C["bad"],
        lw=1.0,
        alpha=0.9,
        label="high band, fixed 20–40 s window",
    )
    axB.plot(
        _yrs(days),
        hi_adapt * PCT,
        color=C["groundwater"],
        lw=1.0,
        alpha=0.9,
        label="high band, adapted 3–12 s window",
    )
    axB.set(
        xlabel="time (years)",
        ylabel="dv/v (%)",
        title="(b) low-band window at high band -> noise",
    )
    leg = axB.legend(loc="lower left", fontsize=8.5, frameon=True)
    leg.get_frame().set(facecolor="white", alpha=0.9, edgecolor="0.7")
    fig.tight_layout()
    return fig



def fig_window_envelope(seed: int = 71):
    """The coda window / frequency-band covariation, and an automatic fix.

    Three bands, each with its own :func:`coda_window_from_envelope` detection:
    (a) the smoothed envelopes with the detected window marked per band,
    showing the window shrinking automatically as the band moves to higher
    frequency. (b) dv/v RMS against the known truth for a single universal
    fixed window (chosen for the low band) versus each band's own
    envelope-derived window -- the fixed window is fine at low frequency but
    catastrophic at high frequency, where it samples almost pure noise; the
    envelope-derived window recovers the truth at every band without being
    told the band in advance.
    """
    import matplotlib.pyplot as plt

    s = Synth()
    fs = s.fs
    tf, cf = make_freqdep_coda(fs=fs, seed=2)
    bands = [(0.3, 0.8), (1.0, 2.5), (3.0, 6.0)]
    band_labels = ["low 0.3–0.8 Hz", "mid 1.0–2.5 Hz", "high 3.0–6.0 Hz"]
    band_cols = [C["alt"], C["landslide"], C["groundwater"]]
    fixed_window = (10.0, 30.0)  # a single universal window, ignoring the band

    ref_stack = daily_ccfs(
        tf, [cf], [np.zeros(60)], fs=fs, snr=8.0, gen_band=(0.2, 8.0), seed=5
    ).mean(axis=0)
    days = _days(1.5)[::3]
    truth = _seasonal(days, 0.0015, 60)

    windows, rms_fixed, rms_adapt = [], [], []
    fig, (axA, axB) = plt.subplots(1, 2, figsize=(6.9, 3.6))
    m = tf >= 0
    for band, lab, col in zip(bands, band_labels, band_cols, strict=True):
        t1, t2 = coda_window_from_envelope(tf, ref_stack, fs, band)
        windows.append((t1, t2))
        env = _envelope(bandpass(ref_stack, fs, *band), fs, smooth_s=1.5)
        norm = env[m].max()
        axA.semilogy(tf[m], env[m] / norm, color=col, lw=1.4, label=lab)
        axA.axvspan(t1, t2, color=col, alpha=0.12, lw=0)

        ccfs = daily_ccfs(
            tf, [cf], [truth], fs=fs, snr=8.0, gen_band=(0.2, 8.0), seed=seed
        )
        rf, _ = measure_stretching(ccfs, cf, tf, band=band, fs=fs, window=fixed_window)
        ra, _ = measure_stretching(ccfs, cf, tf, band=band, fs=fs, window=(t1, t2))
        v = np.isfinite(rf)
        rms_fixed.append(float(np.sqrt(np.mean((rf[v] - truth[v]) ** 2))) * PCT)
        v = np.isfinite(ra)
        rms_adapt.append(float(np.sqrt(np.mean((ra[v] - truth[v]) ** 2))) * PCT)

    axA.set(
        xlabel="lapse time (s)",
        ylabel="coda envelope (norm.)",
        ylim=(1e-3, 2),
        title="(a) window shrinks with frequency",
    )
    axA.legend(loc="upper right", fontsize=8)

    x = np.arange(len(bands))
    w = 0.35
    axB.bar(
        x - w / 2, rms_fixed, width=w, color=C["bad"], label="universal fixed window"
    )
    axB.bar(
        x + w / 2,
        rms_adapt,
        width=w,
        color=C["groundwater"],
        label="envelope-adaptive window",
    )
    axB.set_yscale("log")
    axB.set(
        xticks=x,
        xticklabels=band_labels,
        ylabel="RMS error vs truth (dv/v, %, log)",
        title="(b) fixed window fails at high band",
    )
    axB.tick_params(axis="x", labelsize=7.5, rotation=15)
    axB.legend(loc="upper left", fontsize=8)
    fig.tight_layout()
    return fig


def fig_stacking(seed: int = 22):
    """Earthquake: stack length trades noise against coseismic-step sharpness."""
    import matplotlib.pyplot as plt

    s = Synth()
    days = _days(3.0)
    truth = earthquake_truth(days)
    ccfs = daily_ccfs(s.t, [s.ref], [truth], fs=s.fs, snr=4.0, seed=seed)
    band, window = (0.5, 2.0), (8.0, 40.0)
    fig, ax = plt.subplots(figsize=(5.8, 3.8))
    ax.plot(_yrs(days), truth * PCT, color=C["truth"], lw=2.4, label="ground truth")
    for k, col in [(1, C["bad"]), (10, C["earthquake"]), (45, C["alt"])]:
        rec, _ = measure_stretching(
            _trailing_stack(ccfs, k), s.ref, s.t, band=band, fs=s.fs, window=window
        )
        lab = "1-day (noisy)" if k == 1 else f"{k}-day stack"
        ax.plot(_yrs(days), rec * PCT, color=col, lw=1.4, alpha=0.9, label=lab)
    ax.axvline(1.5, color="0.6", ls="--", lw=1)
    ax.set(
        xlabel="time (years)",
        ylabel="dv/v (%)",
        title="Stack length trades noise vs coseismic-step sharpness",
    )
    ax.legend(loc="lower left")
    fig.tight_layout()
    return fig


def fig_reference(seed: int = 33):
    """Reference strategy: total-stack vs moving vs Brenguier (2014) inversion."""
    import matplotlib.pyplot as plt

    s = Synth()
    days = _days(3.0)
    truth = volcano_truth(days)
    ccfs = daily_ccfs(s.t, [s.ref], [truth], fs=s.fs, snr=6.0, seed=seed)
    band, window = (0.5, 2.0), (8.0, 40.0)
    total_ref = ccfs[: int(0.8 * YEAR_D)].mean(axis=0)
    rec_total, _ = measure_stretching(
        ccfs, total_ref, s.t, band=band, fs=s.fs, window=window
    )
    rec_move = measure_stretching_moving(
        ccfs, s.t, band=band, fs=s.fs, window=window, ref_days=60
    )
    rec_inv = measure_inversion(
        ccfs, s.t, band=band, fs=s.fs, window=window, block_days=10
    )
    fig, ax = plt.subplots(figsize=(5.8, 3.8))
    ax.plot(_yrs(days), truth * PCT, color=C["truth"], lw=2.4, label="ground truth")
    ax.plot(
        _yrs(days),
        rec_total * PCT,
        color="0.6",
        lw=0.9,
        alpha=0.8,
        label="total-stack reference (noisy)",
    )
    ax.plot(
        _yrs(days),
        rec_move * PCT,
        color=C["bad"],
        lw=1.4,
        label="60-day moving reference (trend erased)",
    )
    ax.plot(
        _yrs(days),
        rec_inv * PCT,
        color=C["groundwater"],
        lw=1.8,
        label="Brenguier 2014 inversion (keeps trend)",
    )
    ax.axvline(2.0, color="0.6", ls="--", lw=1)
    ax.set(
        xlabel="time (years)",
        ylabel="dv/v (%)",
        title="Reference strategy: moving reference erases the trend",
    )
    ax.legend(loc="lower left", fontsize=8.5)
    fig.tight_layout()
    return fig


def fig_artifacts(seed: int = 77):
    """Two deviations that inject *spurious* dv/v: a station clock error and
    seasonal noise contaminating the late coda."""
    import matplotlib.pyplot as plt

    s = Synth()
    band = (0.5, 2.0)
    # (a) Clock drift on an otherwise stable medium.
    days = _days(2.0)
    flat = _seasonal(days, 0.0003, 40)
    ccfs = daily_ccfs(s.t, [s.ref], [flat], fs=s.fs, snr=12.0, seed=seed)
    clk = add_clock_drift(ccfs, s.t, drift_s_per_day=0.0008)
    win = (8.0, 35.0)
    caus, _ = measure_stretching(
        clk, s.ref, s.t, band=band, fs=s.fs, window=win, branch="causal"
    )
    acau, _ = measure_stretching(
        clk, s.ref, s.t, band=band, fs=s.fs, window=win, branch="acausal"
    )

    # (b) Seasonal noise confined to the late coda.
    days2 = _days(3.0)
    truth2 = _seasonal(days2, 0.0003, 40)
    base = daily_ccfs(s.t, [s.ref], [truth2], fs=s.fs, snr=14.0, seed=seed + 1)
    noisy = add_seasonal_late_noise(
        base, s.t, days2, fs=s.fs, onset_s=25.0, dvv_amp=0.004, seed=9
    )
    early, _ = measure_stretching(noisy, s.ref, s.t, band=band, fs=s.fs, window=(8, 18))
    late, _ = measure_stretching(noisy, s.ref, s.t, band=band, fs=s.fs, window=(28, 45))

    fig, (axA, axB) = plt.subplots(1, 2, figsize=(6.9, 3.6))
    axA.axhline(0, color=C["truth"], lw=2.0, label="truth (no change)")
    axA.plot(_yrs(days), caus * PCT, color=C["volcano"], lw=1.1, label="causal branch")
    axA.plot(
        _yrs(days), acau * PCT, color=C["landslide"], lw=1.1, label="acausal branch"
    )
    axA.set(
        xlabel="time (years)",
        ylabel="apparent dv/v (%)",
        title="(a) clock drift splits the branches",
    )
    axA.legend(loc="upper left", fontsize=8.5)
    axB.plot(_yrs(days2), truth2 * PCT, color=C["truth"], lw=2.2, label="truth")
    axB.plot(
        _yrs(days2),
        early * PCT,
        color=C["groundwater"],
        lw=1.0,
        alpha=0.9,
        label="early 8–18 s window (clean)",
    )
    axB.plot(
        _yrs(days2),
        late * PCT,
        color=C["bad"],
        lw=1.0,
        alpha=0.9,
        label="late 28–45 s window (contaminated)",
    )
    axB.set(
        xlabel="time (years)",
        ylabel="dv/v (%)",
        title="(b) late-coda noise -> spurious cycle",
    )
    leg = axB.legend(loc="lower left", fontsize=8.5, frameon=True)
    leg.get_frame().set(facecolor="white", alpha=0.9, edgecolor="0.7")
    fig.tight_layout()
    return fig


def fig_frequency_depth(seed: int = 44):
    """Groundwater: frequency band selects depth — and a different signal."""
    import matplotlib.pyplot as plt

    s = Synth()
    days = _days(3.0)
    shallow, deep = groundwater_truth(days)
    _, ref_lo = make_coda(maxlag_s=s.maxlag_s, fs=s.fs, band=(0.2, 0.8), seed=4)
    _, ref_hi = make_coda(maxlag_s=s.maxlag_s, fs=s.fs, band=(1.5, 6.0), seed=5)
    ccfs = daily_ccfs(
        s.t,
        [ref_lo, ref_hi],
        [deep, shallow],
        fs=s.fs,
        snr=12.0,
        gen_band=(0.1, 8.0),
        seed=seed,
    )
    rec_hi, _ = measure_stretching(
        ccfs, ref_lo + ref_hi, s.t, band=(1.5, 6.0), fs=s.fs, window=(5.0, 25.0)
    )
    rec_lo, _ = measure_stretching(
        ccfs, ref_lo + ref_hi, s.t, band=(0.2, 0.8), fs=s.fs, window=(12.0, 45.0)
    )
    fig, ax = plt.subplots(figsize=(5.8, 3.8))
    ax.plot(
        _yrs(days),
        shallow * PCT,
        color=C["truth"],
        lw=2.2,
        label="truth — shallow (seasonal)",
    )
    ax.plot(
        _yrs(days),
        deep * PCT,
        color="0.55",
        lw=2.2,
        ls="--",
        label="truth — deep (drought trend)",
    )
    ax.plot(
        _yrs(days),
        rec_hi * PCT,
        color=C["groundwater"],
        lw=1.4,
        alpha=0.9,
        label="high band 1.5-6 Hz -> shallow",
    )
    ax.plot(
        _yrs(days),
        rec_lo * PCT,
        color=C["alt"],
        lw=1.4,
        alpha=0.9,
        label="low band 0.2-0.8 Hz -> deep",
    )
    ax.set(
        xlabel="time (years)",
        ylabel="dv/v (%)",
        title="Frequency band selects depth — and a different signal",
    )
    ax.legend(loc="lower left", ncol=2, fontsize=8.5)
    fig.tight_layout()
    return fig


def fig_multiverse(seed: int = 55):
    """One dataset, many defensible pipelines: the forking-paths spread."""
    import matplotlib.pyplot as plt

    s = Synth()
    days = _days(3.0)
    truth = volcano_truth(days)
    ccfs = daily_ccfs(s.t, [s.ref], [truth], fs=s.fs, snr=7.0, seed=seed)
    early_ref = ccfs[: int(0.7 * YEAR_D)].mean(axis=0)
    bands = [(0.3, 1.0), (0.5, 2.0), (1.0, 3.0)]
    windows = [(6, 20), (10, 30), (15, 45)]
    stacks = [1, 10, 30]
    fig, ax = plt.subplots(figsize=(5.8, 3.8))
    curves = []
    for band in bands:
        for window in windows:
            for k in stacks:
                rec, _ = measure_stretching(
                    _trailing_stack(ccfs, k),
                    early_ref,
                    s.t,
                    band=band,
                    fs=s.fs,
                    window=window,
                )
                curves.append(rec)
                ax.plot(_yrs(days), rec * PCT, color=C["alt"], lw=0.5, alpha=0.15)
    curves = np.array(curves)
    lo, hi = np.nanpercentile(curves, [10, 90], axis=0)
    ax.fill_between(
        _yrs(days),
        lo * PCT,
        hi * PCT,
        color=C["alt"],
        alpha=0.18,
        lw=0,
        label="10–90% across pipelines",
    )
    ax.plot(
        _yrs(days),
        np.nanmedian(curves, 0) * PCT,
        color=C["alt"],
        lw=1.6,
        label=f"median of {len(curves)} pipelines",
    )
    ax.plot(_yrs(days), truth * PCT, color=C["truth"], lw=2.4, label="ground truth")
    ax.axvline(2.0, color="0.6", ls="--", lw=1)
    ax.set(
        xlabel="time (years)",
        ylabel="dv/v (%)",
        title="One dataset, 27 defensible pipelines",
    )
    ax.legend(loc="lower left", ncol=2, fontsize=8.5)
    fig.tight_layout()
    return fig


def fig_branch_asymmetry(seed: int = 131):
    """Causal vs acausal branch dv/v: when the two branches disagree, averaging
    dilutes a localized structural change, but "take the side of greatest change"
    manufactures a bias at low SNR (a max-of-two-estimators winner's curse)."""
    import matplotlib.pyplot as plt

    s = Synth()
    band, win, gb = (0.5, 2.0), (8.0, 35.0), (0.05, 10.0)

    # (a) Heterogeneous medium: a structural drop localized on the causal side.
    days = _days(3.0)
    truth_c = volcano_truth(days)  # the real change the causal branch sees
    truth_a = 0.1 * truth_c  # the acausal kernel barely samples it
    ccfs = branch_daily_ccfs(
        s.t, s.ref, truth_c, truth_a, fs=s.fs, snr=8.0, gen_band=gb, seed=seed
    )
    dc, _ = measure_stretching(
        ccfs, s.ref, s.t, band=band, fs=s.fs, window=win, branch="causal"
    )
    da, _ = measure_stretching(
        ccfs, s.ref, s.t, band=band, fs=s.fs, window=win, branch="acausal"
    )
    comb = branch_combines(dc, da)

    # (b) Homogeneous medium (both branches share ONE small drop): the branch
    # difference is pure measurement noise, so "greatest change" over-reports the
    # drop, worsening as SNR falls; the mean stays unbiased. Selection bias.
    ndays_h = 500
    truth_h = -0.0005  # a small, real -0.05% drop on both branches
    tc = np.full(ndays_h, truth_h)
    snrs = np.array([1.0, 1.5, 2.0, 3.0, 5.0, 8.0, 12.0, 20.0])
    great_list: list[float] = []
    mean_list: list[float] = []
    for j, snr in enumerate(snrs):
        cc = branch_daily_ccfs(
            s.t,
            s.ref,
            tc,
            tc,
            fs=s.fs,
            snr=float(snr),
            gen_band=gb,
            seed=seed + 100 + j,
        )
        c, _ = measure_stretching(
            cc, s.ref, s.t, band=band, fs=s.fs, window=win, branch="causal"
        )
        a, _ = measure_stretching(
            cc, s.ref, s.t, band=band, fs=s.fs, window=win, branch="acausal"
        )
        cb = branch_combines(c, a)
        great_list.append(float(np.median(cb["greatest"])))
        mean_list.append(float(np.median(cb["mean"])))
    bias_great = np.array(great_list) * PCT
    bias_mean = np.array(mean_list) * PCT

    fig, (axA, axB) = plt.subplots(1, 2, figsize=(6.9, 3.6))
    yr = _yrs(days)
    axA.plot(
        yr,
        da * PCT,
        color=C["landslide"],
        lw=0.8,
        alpha=0.8,
        label="quiet branch (acausal)",
    )
    axA.plot(
        yr,
        dc * PCT,
        color=C["volcano"],
        lw=0.8,
        alpha=0.9,
        label="greatest-change branch (causal)",
    )
    axA.plot(
        yr,
        comb["mean"] * PCT,
        color=C["bad"],
        lw=1.4,
        label="mean of branches (dilutes)",
    )
    axA.plot(
        yr, truth_c * PCT, color=C["truth"], lw=2.2, ls="--", label="truth (structural)"
    )
    axA.set(xlabel="time (years)", ylabel="dv/v (%)", title="(a) one-sided change")
    leg = axA.legend(loc="lower left", fontsize=7.5, frameon=True)
    leg.get_frame().set(facecolor="white", alpha=0.9, edgecolor="0.7")

    axB.axhline(
        truth_h * PCT, color=C["truth"], lw=2.0, label="true drop (both branches)"
    )
    axB.plot(
        snrs, bias_mean, "o-", color=C["bad"], lw=1.4, ms=4, label="mean of branches"
    )
    axB.plot(
        snrs,
        bias_great,
        "s-",
        color=C["groundwater"],
        lw=1.4,
        ms=4,
        label="greatest change (biased)",
    )
    axB.set(
        xlabel="SNR",
        ylabel="median recovered dv/v (%)",
        xscale="log",
        title="(b) same change, both branches",
    )
    axB.set_xticks(snrs)
    axB.set_xticklabels([f"{v:g}" for v in snrs])
    axB.legend(loc="lower right", fontsize=8)
    fig.tight_layout()
    return fig


FIGURES = {
    "demo_1_methods": fig_methods,
    "demo_2_aggregation": fig_aggregation,
    "demo_3_uncertainty": fig_uncertainty,
    "demo_14_network_pairs": fig_network_pairs,
    "demo_4_frequency_depth": fig_frequency_depth,
    "demo_5_window_band": fig_window_band,
    "demo_15_window_envelope": fig_window_envelope,
    "demo_6_stacking": fig_stacking,
    "demo_7_reference": fig_reference,
    "demo_8_artifacts": fig_artifacts,
    "demo_9_multiverse": fig_multiverse,
    "demo_13_branch_asymmetry": fig_branch_asymmetry,
}


def build_all(outdir: str | Path = DEFAULT_OUTDIR) -> None:
    """Render every survey figure to ``outdir`` as PNG."""
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    apply_style()
    for name, builder in FIGURES.items():
        fig = builder()
        path = outdir / f"{name}.png"
        fig.savefig(path, bbox_inches="tight")
        print(f"wrote {path}")
    import matplotlib.pyplot as plt

    plt.close("all")


# ---------------------------------------------------------------------------
# Deviation ranking + ultimate multiverse (formerly codameter.deviations.build_figs).
# ---------------------------------------------------------------------------
def build_deviation_figs(outdir: str | Path = DEFAULT_OUTDIR) -> None:
    """Render the deviation + multiverse figures to ``outdir`` (PNG). Slow."""
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    apply_style()
    print("running one-at-a-time deviation sweep ...")
    rows, _ = D.oat_effects(volcano_truth)
    D.fig_deviation_ranking(rows).savefig(
        outdir / "demo_10_deviations.png", bbox_inches="tight"
    )
    print(f"wrote {outdir/'demo_10_deviations.png'}")
    print("running the full factorial multiverse (this takes a few minutes) ...")
    mv = D.multiverse(volcano_truth)
    D.fig_multiverse_full(mv).savefig(
        outdir / "demo_11_multiverse.png", bbox_inches="tight"
    )
    print(f"wrote {outdir/'demo_11_multiverse.png'}")
    import matplotlib.pyplot as plt

    plt.close("all")


# ---------------------------------------------------------------------------
# Bayesian measurement model (formerly codameter.uq_bayes._build_bayes/build_figs).
# ---------------------------------------------------------------------------
def build_bayes(seed: int = 55, cadence: int = 4):
    """Run the end-to-end Bayesian demo once on the volcano curve; return (res, run)."""
    s = Synth()
    days = _days(2.5)
    truth = volcano_truth(days)
    ccfs = daily_ccfs(s.t, [s.ref], [truth], fs=s.fs, snr=7.0, seed=seed)
    return B.bayes_dvv_from_ccfs(
        ccfs,
        s.t,
        s.fs,
        truth=truth,
        days=days,
        cadence=cadence,
        n_iter=1200,
        burn=400,
        thin=2,
    )


def build_bayes_figs(outdir: str | Path = DEFAULT_OUTDIR) -> None:
    """Render the Bayesian measurement-model figure to ``outdir`` (PNG)."""
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    apply_style()
    print("running the Bayesian processing-ensemble inversion ...")
    res, run = build_bayes()
    B._fig_bayes(res, run).savefig(outdir / "demo_12_bayes.png", bbox_inches="tight")
    print(
        f"wrote {outdir/'demo_12_bayes.png'}  "
        f"(tau={res.tau:.2e}, s={res.s:.2f}, L={res.corr_length_days:.0f}d, "
        f"N_eff={res.n_eff:.0f}/{len(run.times_days)})"
    )
    import matplotlib.pyplot as plt

    plt.close("all")


BUILDERS = {
    "survey": build_all,
    "deviations": build_deviation_figs,
    "bayes": build_bayes_figs,
}


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("which", nargs="?", default="survey", choices=[*BUILDERS, "all"])
    ap.add_argument("--outdir", type=Path, default=DEFAULT_OUTDIR)
    args = ap.parse_args(argv)
    for name in BUILDERS if args.which == "all" else [args.which]:
        BUILDERS[name](args.outdir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
