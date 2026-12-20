"""Robustness of the evaluation path: estimators, config checks, scorers, prompts.

An agent under evaluation can propose any config. Out-of-range coda windows must
give NaN (an invalid measurement), never a crash and never a silent zero. The
scorers must say why an answer scored zero, and the series scorer must not
reward a series that reports only a handful of days.
"""

from __future__ import annotations

import json

import numpy as np
import pytest

from codameter import frugalmind as fm
from codameter import golden
from codameter import use_cases as uc
from codameter.synthetic_demo import (
    METHODS,
    clip_coda_window,
    daily_ccfs,
    make_coda,
    measure,
    measure_inversion,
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


def test_recommended_configs_unchanged():
    # The clipping guard must not move any recommended-config result: the
    # public cases recover to their frozen manifest RMS (tight tolerance, far
    # tighter than the cross-platform test in test_golden).
    for cid in golden.PUBLIC_SAMPLE_IDS:
        got = golden.compute_metrics(cid)["rms"]
        want = golden.expected_metrics(cid)["rms"]
        assert got == pytest.approx(want, rel=1e-4), cid


# ---------------------------------------------------------------------------
# 2. Geometry + validation
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def eq_case():
    cid = "medium-earthquake_fault-02"
    d = golden.generate(cid)
    data = {k: v for k, v in d.items() if k not in golden.TRUTH_KEYS}
    case = golden.CASES_BY_ID[cid]
    return case, data, d["truth"], fm._thresholds(cid)


def test_data_geometry(eq_case):
    case, data, _, _ = eq_case
    g = fm.data_geometry(data, "earthquake_fault")
    assert g["fs"] == 50.0 and g["nyquist_hz"] == 25.0
    assert g["lag_min_s"] == -50.0 and g["lag_max_s"] == 50.0
    assert g["n_days"] == data["days"].size and g["n_channels"] == 1
    assert g["gen_band_hz"] == [0.05, 10.0]
    assert "gen_band_hz" not in fm.data_geometry(data)
    # The cheap recipe-based geometry agrees with the data.
    assert fm._case_geometry(case) == g


def test_data_geometry_multichannel():
    case = golden.CASES_BY_ID["hard-groundwater-04"]
    g = fm._case_geometry(case)
    assert g["n_channels"] == 4
    assert g["lag_max_s"] == 20.0 and g["fs"] == 50.0


_GEOM = {"fs": 50.0, "nyquist_hz": 25.0, "lag_min_s": -50.0, "lag_max_s": 50.0,
         "n_days": 1095, "n_channels": 1}
_OK = {"estimator": "MWCS", "band": [1, 5], "window": [10, 40], "stack": 7,
       "reference": "moving", "gate": True}


def _problems(**changes):
    cfg = {**_OK, **changes}
    return fm.validate_config({k: v for k, v in cfg.items() if v is not ...}, _GEOM)


def test_validate_config_accepts_good_and_partial():
    assert fm.validate_config(_OK, _GEOM) == []
    assert fm.validate_config({"estimator": "WCS", "band": (0.5, 2.0),
                               "window": (8, 25)}, _GEOM) == []
    assert _problems(stack=10.0) == []        # integral float is fine
    assert _problems(window=[10, 70]) == []   # end past the record is clipped


@pytest.mark.parametrize("changes, needle", [
    ({"band": ...}, "missing required choice 'band'"),
    ({"estimator": "XCORR"}, "unknown estimator"),
    ({"estimator": ["MWCS"]}, "unknown estimator"),
    ({"band": [1]}, "band must be two numbers"),
    ({"band": ["low", "high"]}, "band must be two numbers"),
    ({"band": [5, 1]}, "band must increase"),
    ({"band": [0, 5]}, "above 0 Hz"),
    ({"band": [1, 25]}, "below the Nyquist"),
    ({"window": "late coda"}, "window must be two numbers"),
    ({"window": [40, 10]}, "window must increase"),
    ({"window": [-5, 10]}, "must not be negative"),
    ({"window": [60, 80]}, "window starts after the end of the correlation functions"),
    ({"stack": 7.5}, "stack must be a positive whole number"),
    ({"stack": 0}, "stack must be a positive whole number"),
    ({"stack": "ten"}, "stack must be a positive whole number"),
    ({"stack": True}, "stack must be a positive whole number"),
    ({"reference": "rolling"}, "reference must be one of"),
    ({"gate": "yes"}, "gate must be true or false"),
])
def test_validate_config_reports(changes, needle):
    probs = _problems(**changes)
    assert any(needle in p for p in probs), probs


@pytest.mark.parametrize("junk", [None, [], "cfg", 3, {"band": {"a": 1}},
                                  {"estimator": {"x"}, "band": None, "window": 7}])
def test_validate_config_never_raises(junk):
    assert fm.validate_config(junk, _GEOM)
    assert isinstance(fm.validate_config(junk, None), list)


# ---------------------------------------------------------------------------
# 3. score_config_on_data
# ---------------------------------------------------------------------------
def test_previously_crashing_config_now_scores(eq_case):
    _, data, truth, th = eq_case
    cfg = {"estimator": "MWCS", "band": [1, 5], "window": [10, 60], "stack": 7,
           "reference": "moving", "gate": True}
    r = fm.score_config_on_data(json.dumps(cfg), data, truth, th, "earthquake_fault")
    assert not str(r["reason"]).startswith("pipeline_error"), r
    assert r["reason"] in (None, "invalid_config", "no_valid_days")
    if r["reason"] is None:
        assert np.isfinite(r["rms"]) and 0.0 <= r["score"] <= 1.0
    assert r["config"]["window"] == [10.0, 60.0]


def test_score_config_reasons(eq_case):
    _, data, truth, th = eq_case
    app = "earthquake_fault"
    rec = golden._jsonable(uc.recommend(app))

    r = fm.score_config_on_data("no config here", data, truth, th, app)
    assert r["reason"] == "unparseable" and r["score"] == 0.0

    r = fm.score_config_on_data({**rec, "band": [1, 30]}, data, truth, th, app)
    assert r["reason"] == "invalid_config" and r["problems"]

    # Too short for three MWCS sub-windows: runs, but measures nothing.
    r = fm.score_config_on_data({**rec, "estimator": "MWCS", "window": [44, 50]},
                                data, truth, th, app)
    assert r["reason"] == "no_valid_days" and r["score"] == 0.0

    r = fm.score_config_on_data(rec, data, truth, th, app)
    assert r["reason"] is None and r["score"] == pytest.approx(1.0)
    assert r["rms"] == pytest.approx(golden.expected_metrics(
        "medium-earthquake_fault-02")["rms"], rel=1e-4)

    # A non-core key left out falls back to the use-case default.
    part = {k: rec[k] for k in ("estimator", "band", "window")}
    r = fm.score_config_on_data(part, data, truth, th, app)
    assert r["reason"] is None and r["config"]["stack"] == rec["stack"]


def test_score_config_surfaces_pipeline_errors(eq_case, monkeypatch):
    _, data, truth, th = eq_case

    def boom(*a, **k):
        raise RuntimeError("estimator exploded")

    monkeypatch.setattr(golden, "recover", boom)
    r = fm.score_config_on_data(golden._jsonable(uc.recommend("earthquake_fault")),
                                data, truth, th, "earthquake_fault")
    assert r["reason"] == "pipeline_error: RuntimeError: estimator exploded"
    assert r["score"] == 0.0


def test_score_param_recommendation_detail_matches_float():
    case = golden.CASES_BY_ID["medium-earthquake_fault-02"]
    gold = fm._gold(case, "param_recommendation")
    bad = json.dumps({"estimator": "MWCS", "band": [1, 5], "window": [10, 60],
                      "stack": "x"})
    d = fm.score_param_recommendation_detail(bad, gold)
    assert d["reason"] == "invalid_config"
    assert fm.score_param_recommendation(bad, gold) == d["score"] == 0.0
    assert fm.score_param_recommendation_detail("??", gold)["reason"] == "unparseable"


# ---------------------------------------------------------------------------
# 4. score_series_on_data
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def easy_series():
    cid = "easy-volcano-01"
    d = golden.generate(cid)
    return d["truth"], d["days"], fm._gold(golden.CASES_BY_ID[cid], "dvv_series")


def test_series_coverage_loophole_closed(easy_series):
    truth, days, gold = easy_series
    sparse = np.full_like(truth, np.nan)
    sparse[:15] = truth[:15]                 # perfect, but only 15 days
    r = fm.score_series_on_data(sparse, truth, days, gold)
    assert r["reason"] == "low_coverage" and r["score"] == 0.0
    assert r["coverage"] == pytest.approx(15 / truth.size)
    txt = json.dumps([None if np.isnan(x) else float(x) for x in sparse])
    assert fm.score_dvv_series(txt, gold) == 0.0

    # A few gaps (95 % coverage) are fine.
    gappy = truth.copy()
    gappy[::20] = np.nan
    r = fm.score_series_on_data(gappy, truth, days, gold)
    assert r["reason"] is None and r["score"] == pytest.approx(1.0)
    txt = json.dumps([None if np.isnan(x) else float(x) for x in gappy])
    assert fm.score_dvv_series_detail(txt, gold)["coverage"] == pytest.approx(0.95, abs=0.01)


def test_series_reasons(easy_series):
    truth, days, gold = easy_series
    assert fm.score_series_on_data("no numbers", truth, days, gold)["reason"] == "unparseable"
    assert fm.score_series_on_data([0.1, 0.2], truth, days, gold)["reason"] == "wrong_length"
    assert fm.score_series_on_data("[0.1, 0.2]", truth, days, gold)["reason"] == "wrong_length"
    r = fm.score_series_on_data(truth.tolist(), truth, days, gold)
    assert r["reason"] is None and r["score"] == pytest.approx(1.0)
    # A band quoted before the answer does not hide the series.
    txt = "Band [0.4, 1.0] Hz. Series: " + json.dumps(truth.tolist())
    assert fm.score_series_on_data(txt, truth, days, gold)["score"] == pytest.approx(1.0)


def test_prose_numbers_are_not_a_series(easy_series):
    truth, _, gold = easy_series
    prose = " ".join(f"{x:.5f}" for x in truth)   # right count, but no array
    assert fm.parse_series(prose) is None
    assert fm.parse_series(prose, n=truth.size) is None
    assert fm.score_dvv_series(prose, gold) == 0.0
    assert fm.parse_series("[1, null, 3]").tolist()[::2] == [1.0, 3.0]


# ---------------------------------------------------------------------------
# 5. Truth-free observed files
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("cid", ["easy-volcano-01", "hard-groundwater-04"])
def test_save_load_observed_roundtrip(cid, tmp_path):
    obs = golden.observed(cid)
    path = tmp_path / "obs.npz"
    golden.save_observed(obs, path)
    back = golden.load_observed(path)
    assert not set(golden.TRUTH_KEYS) & set(back)
    assert back["ccfs"].dtype == np.float32
    np.testing.assert_allclose(back["ccfs"], obs["ccfs"], rtol=1e-6, atol=1e-6)
    np.testing.assert_array_equal(back["t"], obs["t"])
    np.testing.assert_array_equal(back["days"], obs["days"])
    assert back["fs"] == obs["fs"] and back["use_case"] == obs["use_case"]
    assert back["grade"] == obs["grade"]
    assert ("channels" in back) == ("channels" in obs)
    if "channels" in obs:
        assert back["channels"].shape == obs["channels"].shape
    assert fm.data_geometry(back) == fm.data_geometry(obs)


def test_save_observed_refuses_truth(tmp_path):
    with pytest.raises(ValueError, match="ground truth"):
        golden.save_observed(golden.generate("easy-volcano-01"), tmp_path / "x.npz")


# ---------------------------------------------------------------------------
# 6. Prompts
# ---------------------------------------------------------------------------
def test_param_prompt_states_geometry(monkeypatch):
    # Must not synthesize the dataset just to write a prompt.
    monkeypatch.setattr(golden, "generate", lambda *a, **k: pytest.fail("generated"))
    p = fm._param_prompt(golden.CASES_BY_ID["medium-earthquake_fault-02"])
    assert "50 Hz" in p and "Nyquist frequency 25 Hz" in p
    assert "-50 s to 50 s" in p and "1095 daily" in p
    p = fm._param_prompt(golden.CASES_BY_ID["hard-groundwater-04"])
    assert "4 independent station channels" in p and "20 s" in p


def test_series_prompt_with_and_without_data_file(monkeypatch):
    monkeypatch.setattr(golden, "generate", lambda *a, **k: pytest.fail("generated"))
    case = golden.CASES_BY_ID["hard-groundwater-04"]
    n = golden._days(case["years"]).size
    old = fm._series_prompt(case)
    assert "golden.observed(" in old and f"JSON array of {n} floats" in old
    new = fm._series_prompt(case, data_file="/data/obs.npz")
    assert "/data/obs.npz" in new and "golden.observed" not in new
    for key in ('"ccfs"', '"t"', '"days"', '"fs"', '"channels"', ".npy", "JSON array"):
        assert key in new, key
    single = fm._series_prompt(golden.CASES_BY_ID["easy-volcano-01"], data_file="o.npz")
    assert '"channels"' not in single
