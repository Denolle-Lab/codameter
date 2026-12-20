r"""FrugalMind-compatible view of the golden dv/v datasets.

This module exposes the seeded golden cases (:mod:`codameter.golden`) in the
shape FrugalMind's benchmark suites expect, without importing FrugalMind. It
emits ``BenchmarkRow``-shaped dicts (id, dataset_id, suite_id, version,
task_kind, split, visibility, prompt, gold, scorer_spec, metadata) and provides
deterministic, execution-based scorers that return a value in ``[0, 1]``.

A thin FrugalMind suite (see ``integrations/frugalmind/dvv/``) subclasses
``frugalmind.DenolleGroupSuite``, calls :func:`build_rows` to yield
``BenchmarkRow`` objects, and registers :func:`make_scorer_from_spec` so the
JSONL export stays self-contained. All the domain logic (synthesis, pipeline,
scoring) lives here, so codameter keeps no FrugalMind dependency and FrugalMind
keeps no dv/v physics.

Two task kinds, matching the two natural output types:

- ``param_recommendation`` -- the agent returns a processing-choice **config**
  (JSON, or a codameter snippet we parse the config out of). The scorer runs it
  through :func:`codameter.deviations.run_pipeline` on the hidden synthetic and
  scores by how well the recovered dv/v tracks the known truth. This grades the
  advisor's parameter judgment. Cheap, deterministic, no sandbox.
- ``dvv_series`` -- the agent returns the recovered **dv/v(t) series** (a JSON
  array). The scorer regresses it against the known truth within a tolerance.
  This grades the end-to-end measurement: in FrugalMind the agent runs codameter
  in the sandbox and prints the array; the scorer here does the regression.

Both are scored by recovery against ground truth, not by matching a fixed answer,
so a different-but-good pipeline scores well. Negatives are first-class: a config
that cycle-skips or picks the wrong depth band scores near zero.
"""
from __future__ import annotations

import ast
import json
import re
from pathlib import Path
from typing import Any, Callable

import numpy as np

from . import golden
from . import use_cases as uc

DATASET_ID = "codameter"   # the name the suites appear under in FrugalMind
VERSION = "v0.1"
TASKS = ("param_recommendation", "dvv_series")

# Task kind (FrugalMind TaskKind value) per suite. Both are framed as the agent
# generating something the scorer executes/regresses, i.e. code_generation.
TASK_KIND = {
    "param_recommendation": "code_generation",
    "dvv_series": "code_generation",
}

# Scenario blurbs: describe the physical setting WITHOUT naming the recommended
# band/window, so the agent must supply the domain knowledge. The scorer grades
# on recovery, never on matching these.
SCENARIO = {
    "volcano": ("Ambient-noise monitoring of an active volcanic edifice. You want "
                "to track a slow pre-eruptive velocity change and a sharp "
                "co-eruptive drop in the shallow, crack-rich edifice (roughly the "
                "upper few km). Station pairs are available."),
    "earthquake_fault": ("Ambient-noise monitoring across a crustal fault zone. "
                         "You want to resolve a coseismic velocity drop and its "
                         "gradual, partial healing, dominated by the shallow "
                         "(top ~100 m to a few km) nonlinear site response."),
    "landslide": ("Dense-array monitoring of a clay-rich landslide body. "
                  "Inter-sensor distances are tens of meters, the failure surface "
                  "is in the top few meters to ~40 m, and you expect a large "
                  "(several percent) accelerating velocity drop before failure, on "
                  "top of a rainfall-driven seasonal swing."),
    "groundwater": ("Single-station and small-array monitoring of a shallow "
                    "aquifer, roughly the upper few hundred meters. You want the "
                    "seasonal hydrologic velocity change and a slow multi-year "
                    "drought trend."),
    "cryosphere": ("Shallow high-frequency array monitoring of a permafrost active "
                   "layer / rock glacier, top ~0-10 m. You expect a large, sharply "
                   "seasonal freeze-thaw velocity swing."),
    "geothermal": ("Monitoring of a geothermal reservoir at depths of hundreds of "
                   "meters to a few km, tracking a slow injection-driven velocity "
                   "decline. Station pairs are available."),
}

_ESTIMATORS = {"stretching (TS)", "MWCS", "WCS", "DTW", "WCC", "WTS", "WTDTW"}
_CORE_KEYS = ("estimator", "band", "window")  # the agent must choose these
_REFERENCES = ("fixed", "moving", "inversion")


# ---------------------------------------------------------------------------
# Record geometry and config validation
# ---------------------------------------------------------------------------
def data_geometry(data: dict, use_case: str | None = None) -> dict:
    """Describe the recording geometry of an observed dataset in plain numbers.

    ``data`` is an observed-style dict (``ccfs``, ``t``, ``days``, ``fs`` and,
    for multi-station cases, ``channels``). Returns:

    - ``fs`` -- sampling rate of the correlation functions, Hz.
    - ``nyquist_hz`` -- half the sampling rate; no measurement band can reach it.
    - ``lag_min_s`` / ``lag_max_s`` -- shortest and longest lag time covered, s
      (negative lags are the acausal side).
    - ``n_days`` -- number of daily correlation functions.
    - ``n_channels`` -- number of independent channels (1 for a single pair).
    - ``gen_band_hz`` -- only when ``use_case`` is given: the frequency band the
      synthetic noise sources were generated in, ``[fmin, fmax]`` Hz.
    """
    t = np.asarray(data["t"], float)
    fs = float(data["fs"])
    ch = data.get("channels")
    geom = {
        "fs": fs,
        "nyquist_hz": fs / 2.0,
        "lag_min_s": float(t.min()),
        "lag_max_s": float(t.max()),
        "n_days": int(np.asarray(data["days"]).size),
        "n_channels": int(np.shape(ch)[0]) if ch is not None and np.ndim(ch) == 3 else 1,
    }
    if use_case is not None:
        geom["gen_band_hz"] = [float(x) for x in uc.synth_params(use_case)["gen_band"]]
    return geom


def _case_geometry(case: dict) -> dict:
    """:func:`data_geometry` for a case recipe, computed without synthesizing it.

    The lag axis follows from the use case's synthesis parameters (as in
    :func:`codameter.synthetic_demo.make_coda`) and the day count from the
    recipe's record length, so prompts stay cheap and need no ground truth.
    """
    sp = uc.synth_params(case["use_case"])
    fs = float(sp["fs"])
    nlag = int(round(sp["maxlag_s"] * fs))
    return {
        "fs": fs,
        "nyquist_hz": fs / 2.0,
        "lag_min_s": -nlag / fs,
        "lag_max_s": nlag / fs,
        "n_days": int(golden._days(case["years"]).size),
        "n_channels": int(case.get("channels", 1)),
        "gen_band_hz": [float(x) for x in sp["gen_band"]],
    }


def _num(v) -> float | None:
    """A finite real number from ``v``, or None (bools and junk rejected)."""
    if isinstance(v, (bool, np.bool_)):
        return None
    try:
        x = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    return x if np.isfinite(x) else None


def _check_pair(v) -> tuple[float, float] | None:
    """Two finite numbers from a list/tuple, or None. Never raises."""
    if isinstance(v, (str, bytes, dict)) or not hasattr(v, "__len__"):
        return None
    try:
        if len(v) != 2:
            return None
        a, b = _num(v[0]), _num(v[1])
    except Exception:
        return None
    return None if a is None or b is None else (a, b)


def validate_config(cfg: dict, geometry: dict) -> list[str]:
    """List what is wrong with a processing config, in plain words.

    ``cfg`` is the agent's answer (keys ``estimator``, ``band``, ``window``,
    ``stack``, ``reference``, ``gate``); ``geometry`` comes from
    :func:`data_geometry`. The three scientific choices (estimator, band,
    window) are required; the other keys are checked only when present, since a
    missing one falls back to the use-case default. An empty list means the
    config can be run. Never raises, whatever ``cfg`` holds.
    """
    if not isinstance(cfg, dict):
        return ["the answer is not a JSON object of processing choices"]
    problems = [f"missing required choice '{k}'" for k in _CORE_KEYS if k not in cfg]
    geometry = geometry if isinstance(geometry, dict) else {}
    nyq = _num(geometry.get("nyquist_hz"))
    lag_max = _num(geometry.get("lag_max_s"))

    if "estimator" in cfg:
        est = cfg["estimator"]
        if not (isinstance(est, str) and est in _ESTIMATORS):
            problems.append(f"unknown estimator {est!r}; choose one of "
                            f"{sorted(_ESTIMATORS)}")

    if "band" in cfg:
        band = _check_pair(cfg["band"])
        if band is None:
            problems.append("band must be two numbers [fmin_hz, fmax_hz]")
        else:
            fmin, fmax = band
            if fmin <= 0:
                problems.append(f"band low corner {fmin:g} Hz must be above 0 Hz")
            if fmax <= fmin:
                problems.append(f"band must increase: [{fmin:g}, {fmax:g}] Hz")
            if nyq is not None and fmax >= nyq:
                problems.append(f"band high corner {fmax:g} Hz must be below the "
                                f"Nyquist frequency {nyq:g} Hz")

    if "window" in cfg:
        win = _check_pair(cfg["window"])
        if win is None:
            problems.append("window must be two numbers [start_s, end_s]")
        else:
            w0, w1 = win
            if w1 <= w0:
                problems.append(f"window must increase: [{w0:g}, {w1:g}] s")
            if w0 < 0:
                problems.append(f"window start {w0:g} s must not be negative "
                                "(lapse time is counted from zero lag)")
            if lag_max is not None and w0 >= lag_max:
                problems.append(f"window starts after the end of the correlation "
                                f"functions ({w0:g} s >= longest lag {lag_max:g} s)")

    if "stack" in cfg:
        k = _num(cfg["stack"])
        if k is None or k < 1 or k != int(k):
            problems.append(f"stack must be a positive whole number of days; "
                            f"got {cfg['stack']!r}")

    if "reference" in cfg:
        ref = cfg["reference"]
        if not (isinstance(ref, str) and ref in _REFERENCES):
            problems.append(f"reference must be one of {list(_REFERENCES)}; "
                            f"got {ref!r}")

    if "gate" in cfg and not isinstance(cfg["gate"], (bool, np.bool_)):
        problems.append(f"gate must be true or false; got {cfg['gate']!r}")
    return problems


# ---------------------------------------------------------------------------
# Prompts
# ---------------------------------------------------------------------------
def _scenario_text(case: dict) -> str:
    base = SCENARIO[case["use_case"]]
    note = case.get("note")
    if note:
        base = base + " Note on the data: " + note
    return base


def _geometry_text(geometry: dict) -> str:
    """The record geometry as one plain-language paragraph for a prompt."""
    n_ch = int(geometry.get("n_channels", 1))
    chans = (f" for each of {n_ch} independent station channels" if n_ch > 1 else "")
    return (
        f"About the data: {geometry['n_days']} daily cross-correlation "
        f"functions{chans}, sampled at {geometry['fs']:g} Hz (Nyquist frequency "
        f"{geometry['nyquist_hz']:g} Hz), covering lag times from "
        f"{geometry['lag_min_s']:g} s to {geometry['lag_max_s']:g} s. The "
        "measurement band must lie below the Nyquist frequency, and the coda "
        "window is a lapse-time interval between 0 s and "
        f"{geometry['lag_max_s']:g} s."
    )


def _param_prompt(case: dict, geometry: dict | None = None) -> str:
    geometry = geometry if geometry is not None else _case_geometry(case)
    return (
        "You are configuring an ambient-noise dv/v (relative seismic velocity "
        "change) monitoring pipeline for the following setting.\n\n"
        f"{_scenario_text(case)}\n\n"
        f"{_geometry_text(geometry)}\n\n"
        "Choose the processing parameters. Return ONLY a JSON object with keys:\n"
        '  "estimator": one of ["stretching (TS)", "MWCS", "WCS", "DTW", "WCC", '
        '"WTS", "WTDTW"]\n'
        '  "band": [fmin_hz, fmax_hz]           # measurement frequency band\n'
        '  "window": [start_s, end_s]           # coda lapse-time window\n'
        '  "stack": integer days               # reference/substack length\n'
        '  "reference": one of ["fixed", "moving", "inversion"]\n'
        '  "gate": true or false                # drop low-coherence epochs\n\n'
        "Return only the JSON object, no prose."
    )


def _series_prompt(case: dict, data_file: str | None = None) -> str:
    n_days = _case_geometry(case)["n_days"]
    head = (
        "You are measuring an ambient-noise dv/v (relative seismic velocity "
        "change) time series for the following setting.\n\n"
        f"{_scenario_text(case)}\n\n"
    )
    if data_file is None:
        return head + (
            "The daily cross-correlation functions for this case are available in "
            f'codameter as golden.observed("{case["id"]}") -> {{"ccfs", "t", "days", '
            '"fs", ...}}. (That is the observables-only view; it does not contain the '
            "answer.) Choose an appropriate pipeline, recover the dv/v(t) series, "
            f"and return ONLY a JSON array of {n_days} "
            "floats: the fractional dv/v for each day in order. No prose."
        )
    multi = int(case.get("channels", 1)) > 1
    arrays = ('"ccfs" (daily cross-correlation functions, shape [days x lag '
              'samples]), "t" (lag time of each sample, in seconds), "days" (day '
              'index of each row) and "fs" (sampling rate, Hz)')
    if multi:
        arrays += (', plus "channels" (the same correlations for each independent '
                   'station channel, shape [channels x days x lag samples]; '
                   '"ccfs" is their average)')
    return head + (
        f"The observations are in the file {data_file}: a NumPy .npz archive "
        f"(load it with numpy.load) holding the arrays {arrays}. It contains the "
        "observations only, not the answer. Python, numpy and codameter are "
        "available.\n\n"
        "Choose an appropriate pipeline and recover the dv/v(t) series: "
        f"{n_days} values, the fractional dv/v for each day in order (0.001 "
        "means a 0.1 % velocity increase). Mark a day you cannot measure as null "
        "(or NaN), but at least 90 % of the days must have a value. Save the "
        "answer as the caller instructs: either a JSON array of the numbers, or a "
        ".npy file holding a one-dimensional float array."
    )


# ---------------------------------------------------------------------------
# Gold + rows
# ---------------------------------------------------------------------------
def _thresholds(case_id: str) -> dict:
    """RMS scoring band for a case, from the frozen manifest + case tolerance."""
    entry = next(c for c in golden.load_manifest()["cases"] if c["id"] == case_id)
    target = float(entry["expected"]["rms"])
    tol = float(entry["rms_rel_tol"])
    good = max(target * (1.0 + tol), target + 5e-5)
    bad = max(target * 6.0, 3.0e-3)
    # Depth-targeted cases: anchor "clearly wrong" to the wrong-layer error, so
    # choosing a band that recovers the other depth scores near zero.
    wrong = entry["expected"].get("rms_wrong_layer")
    if wrong and np.isfinite(wrong) and wrong > good:
        bad = max(good * 1.5, float(wrong))
    return {"rms_target": target, "rms_ceiling": good, "rms_bad": bad}


def _gold(case: dict, task: str) -> dict:
    g = {"case_id": case["id"], "use_case": case["use_case"], **_thresholds(case["id"])}
    if task == "dvv_series":
        d = golden.generate(case["id"])
        g["n_days"] = int(d["days"].size)
        # Anchor "clearly wrong" to the null (no-change) prediction: a returned
        # series of zeros should score ~0. For a low-amplitude target the fixed
        # rms_bad is too lenient, so use the larger of the two.
        null_rms = golden._rms(np.zeros_like(d["truth"]), d["truth"], d["days"],
                               np.ones_like(d["truth"], bool))
        if np.isfinite(null_rms) and null_rms > g["rms_ceiling"]:
            g["rms_bad"] = float(null_rms)
    return g


def build_rows(task: str, *, split: str | None = None,
               visibility: str | None = None) -> list[dict]:
    """Return BenchmarkRow-shaped dicts for one task over the golden cases.

    Filter by ``split`` ("validation"/"test") and/or ``visibility``
    ("public"/"private") to match a FrugalMind export request.
    """
    if task not in TASKS:
        raise ValueError(f"task must be one of {TASKS}; got {task!r}")
    prompt_fn = _param_prompt if task == "param_recommendation" else _series_prompt
    scorer_name = ("dvv_recovery" if task == "param_recommendation"
                   else "dvv_series_regression")
    rows = []
    for case in golden.CASES:
        if split is not None and golden.case_split(case) != split:
            continue
        if visibility is not None and golden.case_visibility(case) != visibility:
            continue
        rows.append({
            "id": f"{DATASET_ID}/{task}/{case['id']}",
            "dataset_id": DATASET_ID,
            "suite_id": task,
            "version": VERSION,
            "task_kind": TASK_KIND[task],
            "split": golden.case_split(case),
            "visibility": golden.case_visibility(case),
            "prompt": prompt_fn(case),
            "gold": _gold(case, task),
            "scorer_spec": {"name": scorer_name, "config": {}},
            "metadata": {
                "case_id": case["id"], "use_case": case["use_case"],
                "grade": case["grade"],
                "recommended_config": golden._jsonable(uc.recommend(case["use_case"])),
            },
        })
    return rows


# ---------------------------------------------------------------------------
# Parsing agent output
# ---------------------------------------------------------------------------
def _json_blocks(text: str, opener: str, closer: str):
    """Yield each top-level balanced ``opener..closer`` block parsed as JSON/literal.

    Blocks that do not parse are skipped (yielded as None).
    """
    start = text.find(opener)
    while start >= 0:
        depth = 0
        end = -1
        for i in range(start, len(text)):
            if text[i] == opener:
                depth += 1
            elif text[i] == closer:
                depth -= 1
                if depth == 0:
                    end = i
                    break
        if end < 0:
            return
        blob, obj = text[start:end + 1], None
        for loader in (json.loads, ast.literal_eval):
            try:
                obj = loader(blob)
                break
            except Exception:
                continue
        yield obj
        start = text.find(opener, end + 1)


def _first_json(text: str, opener: str, closer: str):
    """Parse the first balanced ``opener..closer`` block in text as JSON/literal."""
    return next(_json_blocks(text, opener, closer), None)


def parse_config(text: str) -> dict | None:
    """Extract a processing-choice dict from agent text (JSON object or snippet)."""
    obj = _first_json(text, "{", "}")
    return obj if isinstance(obj, dict) else None


def _as_pair(v):
    """``(a, b)`` floats from a 2-list or a "a, b" string, else None. Never raises."""
    if isinstance(v, str):
        m = re.findall(r"[-+]?\d*\.?\d+", v)
        if len(m) >= 2:
            return (float(m[0]), float(m[1]))
        return None
    return _check_pair(v)


def _as_series(arr) -> np.ndarray | None:
    """A 1-D float array from a parsed list (``None`` entries become NaN)."""
    if not isinstance(arr, (list, tuple, np.ndarray)):
        return None
    try:
        out = np.asarray([np.nan if x is None else x for x in np.ravel(arr)]
                         if isinstance(arr, (list, tuple)) else arr, dtype=float)
    except (TypeError, ValueError):
        return None
    return out.ravel() if out.ndim == 1 else None


def parse_series(text: str, n: int | None = None) -> np.ndarray | None:
    """Extract a numeric dv/v series (a JSON array) from agent text.

    Only a bracketed array counts; numbers scattered through prose are never
    collected into a series. ``null`` / ``NaN`` entries become NaN. Returns the
    first numeric array; with ``n`` given, the first one of exactly ``n``
    values, so a short array quoted earlier (such as a band) is skipped. None if
    there is no such array.
    """
    if not isinstance(text, str):
        return None
    for obj in _json_blocks(text, "[", "]"):
        out = _as_series(obj)
        if out is not None and (n is None or out.size == n):
            return out
    return None


# ---------------------------------------------------------------------------
# Scorers (output_text, gold) -> float in [0, 1]
# ---------------------------------------------------------------------------
def _score_from_rms(rms: float, good: float, bad: float) -> float:
    if not np.isfinite(rms):
        return 0.0
    if rms <= good:
        return 1.0
    if rms >= bad:
        return 0.0
    return float((bad - rms) / (bad - good))


def _parse_answer_config(answer) -> dict | None:
    if isinstance(answer, dict):
        return answer
    if isinstance(answer, str):
        return parse_config(answer)
    return None


def score_config_on_data(answer: str | dict, data: dict, truth: np.ndarray,
                         thresholds: dict, use_case: str) -> dict:
    """Run a processing config on observed data and grade it against the truth.

    ``answer`` is the agent's config, as text containing a JSON object or as a
    dict. ``data`` is an observed-style dict (``ccfs``, ``t``, ``days``, ``fs``
    and optionally ``channels``), ``truth`` the known dv/v for each day,
    ``thresholds`` holds ``rms_ceiling`` (error at or below which the score is
    1) and ``rms_bad`` (error at or above which it is 0), and ``use_case`` picks
    the defaults for any optional key the answer leaves out (``stack``,
    ``reference``, ``gate``) and the stretching search range.

    Returns ``{score, reason, rms, config, problems}``. ``score`` is in [0, 1].
    ``reason`` is None when the config ran and was graded; otherwise one of
    ``"unparseable"`` (no JSON object found), ``"invalid_config"`` (see
    ``problems``, from :func:`validate_config`), ``"no_valid_days"`` (the
    pipeline ran but measured fewer than 10 usable days, e.g. a window that is
    too short) or ``"pipeline_error: <ExcType>: <message>"`` (a codameter bug;
    worth reporting). ``config`` is the full config that was run.
    """
    res: dict = {"score": 0.0, "reason": None, "rms": None, "config": None,
                 "problems": []}
    parsed = _parse_answer_config(answer)
    if parsed is None:
        res["reason"] = "unparseable"
        return res
    problems = validate_config(parsed, data_geometry(data))
    if problems:
        res["reason"], res["problems"] = "invalid_config", problems
        return res
    # The three scientific choices are present; the rest fall back to the
    # use-case default so a partial-but-sound answer still runs.
    cfg = dict(uc.recommend(use_case))
    for k in uc.CONFIG_KEYS:
        if k in parsed:
            cfg[k] = parsed[k]
    cfg["band"], cfg["window"] = _as_pair(cfg["band"]), _as_pair(cfg["window"])
    cfg["stack"] = int(cfg["stack"])
    cfg["gate"] = bool(cfg["gate"])
    res["config"] = golden._jsonable(cfg)
    try:
        dvv, valid = golden.recover(data, cfg, uc.eps_max(use_case))
    except Exception as exc:  # surfaced, not hidden: this is a codameter bug
        res["reason"] = f"pipeline_error: {type(exc).__name__}: {exc}"
        return res
    rms = golden._rms(np.asarray(dvv, float), np.asarray(truth, float),
                      np.asarray(data["days"]), np.asarray(valid, bool))
    if not np.isfinite(rms):
        res["reason"] = "no_valid_days"
        return res
    res["rms"] = float(rms)
    res["score"] = _score_from_rms(rms, thresholds["rms_ceiling"],
                                   thresholds["rms_bad"])
    return res


def score_series_on_data(answer: str | np.ndarray | list, truth: np.ndarray,
                         days: np.ndarray, thresholds: dict, *,
                         min_coverage: float = 0.9) -> dict:
    """Grade a returned dv/v(t) series against the known truth.

    ``answer`` is the agent's series: text holding a JSON array, a list, or a
    NumPy array (for example loaded from the agent's ``.npy`` file). Days the
    agent could not measure may be NaN (``null`` in JSON), but at least
    ``min_coverage`` of the days must have a finite value, otherwise the score
    is 0: a series that only reports its ten best days is not a measurement of
    the whole record. ``thresholds`` holds ``rms_ceiling`` and ``rms_bad`` as in
    :func:`score_config_on_data`.

    Returns ``{score, reason, rms, coverage}``. ``reason`` is None when graded,
    else ``"unparseable"``, ``"wrong_length"``, ``"low_coverage"`` or
    ``"no_valid_days"``. ``coverage`` is the fraction of days with a value.
    """
    res: dict = {"score": 0.0, "reason": None, "rms": None, "coverage": None}
    truth = np.asarray(truth, float)
    series = (parse_series(answer, n=truth.size) if isinstance(answer, str)
              else _as_series(answer))
    if series is None and isinstance(answer, str):
        series = parse_series(answer)  # an array, but of the wrong length
    if series is None:
        res["reason"] = "unparseable"
        return res
    if series.size != truth.size:
        res["reason"] = "wrong_length"
        return res
    finite = np.isfinite(series)
    res["coverage"] = float(finite.mean()) if series.size else 0.0
    if res["coverage"] < min_coverage:
        res["reason"] = "low_coverage"
        return res
    rms = golden._rms(series, truth, np.asarray(days), finite)
    if not np.isfinite(rms):
        res["reason"] = "no_valid_days"
        return res
    res["rms"] = float(rms)
    res["score"] = _score_from_rms(rms, thresholds["rms_ceiling"],
                                   thresholds["rms_bad"])
    return res


def score_param_recommendation_detail(output_text: str, gold: dict) -> dict:
    """:func:`score_param_recommendation` with the reason and RMS (a dict)."""
    parsed = _parse_answer_config(output_text)
    if parsed is None:  # no need to synthesize the case
        return {"score": 0.0, "reason": "unparseable", "rms": None,
                "config": None, "problems": []}
    d = golden.generate(gold["case_id"])
    data = {k: v for k, v in d.items() if k not in golden.TRUTH_KEYS}
    return score_config_on_data(parsed, data, d["truth"], gold, gold["use_case"])


def score_param_recommendation(output_text: str, gold: dict) -> float:
    """Run the agent's config on the hidden synthetic; score by recovery RMS."""
    return float(score_param_recommendation_detail(output_text, gold)["score"])


def score_dvv_series_detail(output_text: str, gold: dict) -> dict:
    """:func:`score_dvv_series` with the reason, RMS and coverage (a dict)."""
    d = golden.generate(gold["case_id"])
    return score_series_on_data(output_text, d["truth"], d["days"], gold)


def score_dvv_series(output_text: str, gold: dict) -> float:
    """Regress the agent's returned dv/v(t) against the known truth."""
    return float(score_dvv_series_detail(output_text, gold)["score"])


def make_scorer_from_spec(spec: dict) -> Callable[[str, Any], float]:
    """Reconstruct a scorer from a JSON-serializable spec (FrugalMind contract).

    Spec shape: ``{"name": <scorer_name>, "config": {...}}``. Recognised names:
    ``dvv_recovery`` (config task) and ``dvv_series_regression`` (series task).
    Both require codameter to be importable, since they regenerate the hidden
    synthetic from its seed and run the pipeline.
    """
    name = spec["name"]
    if name == "dvv_recovery":
        return score_param_recommendation
    if name == "dvv_series_regression":
        return score_dvv_series
    raise ValueError(f"unknown dv/v scorer {name!r}")


# ---------------------------------------------------------------------------
# Self-hosted JSONL export (mirrors frugalmind.export, no FrugalMind import)
# ---------------------------------------------------------------------------
def export_jsonl(out_dir: str | Path, *, version: str = VERSION,
                 visibility: str | None = None) -> dict:
    """Write ``<out_dir>/<dataset>/<version>/<task>.jsonl`` + a sha256 manifest.

    This lets codameter self-host the benchmark in the canonical FrugalMind
    layout. FrugalMind's own ``export-suite`` produces byte-identical rows via
    the drop-in suite, so either path yields the same dataset.
    """
    import hashlib

    target_dir = Path(out_dir) / DATASET_ID / version
    target_dir.mkdir(parents=True, exist_ok=True)
    files = {}
    for task in TASKS:
        rows = build_rows(task, visibility=visibility)
        path = target_dir / f"{task}.jsonl"
        with open(path, "w", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        h = hashlib.sha256(path.read_bytes()).hexdigest()
        files[f"{task}.jsonl"] = {"sha256": h, "n_rows": len(rows)}
    manifest = {"dataset_id": DATASET_ID, "version": version, "files": files}
    (target_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="Export the dv/v benchmark as JSONL.")
    ap.add_argument("--out", default="datasets", help="output root directory")
    ap.add_argument("--visibility", default=None, choices=[None, "public", "private"],
                    help="export only rows with this visibility")
    args = ap.parse_args(argv)
    manifest = export_jsonl(args.out, visibility=args.visibility)
    dest = Path(args.out) / DATASET_ID / VERSION
    print(f"Wrote {DATASET_ID} {VERSION} -> {dest}")
    for name, info in manifest["files"].items():
        print(f"  {name:<26} {info['n_rows']} rows  sha256={info['sha256'][:12]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
