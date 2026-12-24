"""Tutorial ground-truth dv/v(t) curves for the public demos, figures and tests.

These four curves (volcano, earthquake, landslide, groundwater) drive the
synthetic-demo figures (``examples/demo_figures.py``), the Quarto tutorials and
the test suite. They are deliberately **not** part of the installed ``codameter``
package: codameter is installed in agent sandboxes where dv/v measurement is
benchmarked, and a packaged truth curve that resembles a benchmark case would let
an agent hand in the answer instead of measuring it. Import them from a source
checkout instead::

    import sys; sys.path.insert(0, "examples")   # from the repo root
    from tutorial_curves import volcano_truth

All take a day axis (``codameter.synthetic_demo._days``) and return fractional
dv/v; ``groundwater_truth`` returns a ``(shallow, deep)`` pair.
"""
from __future__ import annotations

import numpy as np

from codameter.synthetic_demo import YEAR_D, _seasonal

__all__ = ["volcano_truth", "earthquake_truth", "landslide_truth", "groundwater_truth"]


def volcano_truth(days: np.ndarray) -> np.ndarray:
    """Slow pre-eruptive decline, a sharp drop, then co-eruptive recovery."""
    erupt = int(2.0 * YEAR_D)
    dvv = _seasonal(days, 0.0005, 60)
    ramp = -0.0015 * np.clip((days - (erupt - 200)) / 200, 0, 1)  # slow inflation
    drop = -0.004 * (days >= erupt) * np.exp(-(days - erupt).clip(0) / 90.0)
    dvv = dvv + ramp + drop
    return dvv


def earthquake_truth(days: np.ndarray) -> np.ndarray:
    """Flat, then a coseismic step, then gradual healing; plus seasonal.

    The step is sharp (a few days) while healing is slow (~6-month timescale)
    and only partial (~35 % permanent), as for coseismic damage that does not
    fully recover — so a long stack visibly rounds off the step.
    """
    eq = int(1.5 * YEAR_D)
    dvv = _seasonal(days, 0.0006, 30)
    co = days >= eq
    drop = -0.0022
    tau = 160.0
    dt = (days[co] - eq).astype(float)
    heal = np.zeros_like(days, dtype=float)
    heal[co] = drop * (0.35 + 0.65 * np.exp(-dt / tau))
    return dvv + heal


def landslide_truth(days: np.ndarray) -> np.ndarray:
    """Rainfall-driven seasonal swing plus an accelerating pre-failure drop."""
    fail = int(2.4 * YEAR_D)
    dvv = _seasonal(days, 0.010, 120)  # ~1 % seasonal
    pre = days >= (fail - 120)
    x = np.clip((days - (fail - 120)) / 120.0, 0, 1)
    dvv = dvv - 0.045 * (x**3) * pre  # accelerating to ~ -5 %
    return dvv


def groundwater_truth(days: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Two components: shallow (seasonal, large) and deep (slow drought trend).

    Returns ``(shallow, deep)`` dv/v series so the *frequency band* choice —
    which selects depth — recovers genuinely different curves.
    """
    shallow = _seasonal(days, 0.0015, 250) + 0.0  # strong seasonal, near-surface
    drought = -0.0010 * np.clip((days - 0.5 * YEAR_D) / (2.0 * YEAR_D), 0, 1)
    deep = 0.3 * _seasonal(days, 0.0015, 250) + drought  # muted seasonal + trend
    return shallow, deep
