"""Guard: the installed package must hold no way to produce benchmark answers.

codameter is installed in agent sandboxes where dv/v measurement is benchmarked.
The golden-case generator and scorers live in the private codameter-testbench
package, and the tutorial truth curves live in ``examples/tutorial_curves.py``
(not installed). These tests fail if either creeps back into ``src/codameter``.
"""
from __future__ import annotations

import importlib
import pkgutil
import re
from pathlib import Path

import pytest

import codameter

PKG_DIR = Path(codameter.__file__).resolve().parent
TRUTHS = ("volcano_truth", "earthquake_truth", "landslide_truth", "groundwater_truth")


@pytest.mark.parametrize("mod", ["golden", "frugalmind", "private_golden", "bench"])
def test_benchmark_modules_are_gone(mod):
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module(f"codameter.{mod}")


def test_no_truth_curves_in_any_module():
    names = [m.name for m in pkgutil.walk_packages([str(PKG_DIR)], "codameter.")]
    for name in names:
        mod = importlib.import_module(name)
        for t in TRUTHS:
            assert not hasattr(mod, t), f"{name}.{t}"


def test_no_truth_or_case_definitions_in_source():
    pat = re.compile(
        r"def (volcano|earthquake|landslide|groundwater)_truth"
        r"|_truth_shallow|_truth_deep|_build_cases|CASES_BY_ID"
    )
    hits = [
        f"{p.relative_to(PKG_DIR)}:{i}"
        for p in PKG_DIR.rglob("*.py")
        for i, line in enumerate(p.read_text().splitlines(), 1)
        if pat.search(line)
    ]
    assert not hits, hits


def test_tutorial_curves_importable_from_checkout():
    # examples/ is on sys.path via conftest; the curves stay usable for tutorials.
    import tutorial_curves as tc
    from codameter.synthetic_demo import _days

    days = _days(1.0)
    assert tc.volcano_truth(days).shape == days.shape
    shallow, deep = tc.groundwater_truth(days)
    assert shallow.shape == deep.shape == days.shape


def test_demo_figures_module_imports():
    demo_figures = importlib.import_module("demo_figures")
    assert "demo_1_methods" in demo_figures.FIGURES
    assert set(demo_figures.BUILDERS) == {"survey", "deviations", "bayes"}
