# Live validation

This is the step that makes the advice more than an opinion. Run the recommended
config and a comparison config on a matched synthetic with known ground truth,
and report the difference in bias and error bar. The truth is known exactly, so
every difference is an artifact of the processing choice, not of nature.

## The primitives

The golden benchmark cases are not available here: they live in the private
codameter-testbench package. Build the matched synthetic from the public engine
and a tutorial truth curve instead.

- `examples/tutorial_curves.py` (source checkout only, not installed) holds
  `volcano_truth`, `earthquake_truth`, `landslide_truth` and
  `groundwater_truth(days) -> (shallow, deep)`. For cryosphere or geothermal use
  a seasonal truth built with `codameter.synthetic_demo._seasonal`.
- `codameter.use_cases.synth_params(key)` gives the matched geometry;
  `codameter.synthetic_demo.make_coda` and `daily_ccfs` build the daily CCFs.
- `codameter.deviations.run_pipeline(ccfs, t, fs, cfg, eps_max=...)` returns
  `(dvv, valid)` for one config.
- `codameter.deviations.metrics(dvv, truth, days, valid)["rms"]` is the RMS
  error against the truth.
- `codameter.deviations.multiverse(truth, ...)` returns the first-order variance
  attribution (pass the volcano curve; use it for the "which choice controls the
  answer" statement).
- `codameter.uq_bayes.bayes_dvv_from_ccfs(ccfs, t, fs, truth=truth, days=days)`
  returns `(BayesResult, EnsembleRun)`; `BayesResult.Cd` is the marginal
  measurement covariance for a downstream inversion.

## Recommended vs comparison, on a matched synthetic

Fill `USER_CFG` with the user's current choices (or a deliberately naive config
if they have none). Run from the repo root:

```bash
pixi run python - <<'PY'
import sys; sys.path.insert(0, "examples")
import tutorial_curves as tc
from codameter import use_cases as uc
from codameter.deviations import metrics, run_pipeline
from codameter.synthetic_demo import _days, _seasonal, daily_ccfs, make_coda

USE_CASE = "volcano"                     # from Step 1
USER_CFG = {"reference": "moving"}       # the user's current choice(s), as overrides

key = uc.resolve(USE_CASE)
sp = uc.synth_params(key)
days = _days(3.0)
truth = {
    "volcano": tc.volcano_truth,
    "earthquake_fault": tc.earthquake_truth,
    "landslide": tc.landslide_truth,
    "groundwater": lambda d: tc.groundwater_truth(d)[0],
}.get(key, lambda d: _seasonal(d, 0.002, 60))(days)
t, ref = make_coda(maxlag_s=sp["maxlag_s"], fs=sp["fs"], band=sp["gen_band"],
                   t_coda_s=sp["t_coda_s"], seed=0)
ccfs = daily_ccfs(t, [ref], [truth], fs=sp["fs"], snr=7.0,
                  gen_band=sp["gen_band"], seed=3)
eps = uc.eps_max(key)

rec = uc.recommend(key)
usr = uc.recommend(key, **USER_CFG)

for label, cfg in [("recommended", rec), ("user/naive", usr)]:
    dvv, valid = run_pipeline(ccfs, t, sp["fs"], cfg, eps_max=eps)
    rms = metrics(dvv, truth, days, valid)["rms"]
    print(f"{label:<12} {cfg}")
    print(f"{'':<12} RMS vs truth = {rms*100:.4f} %  (valid epochs {int(valid.sum())})")
PY
```

Report the two RMS values and the ratio. If the user's config is within ~20 % of
the recommended RMS, tell them their choice is fine; do not invent a penalty.

## Which choice controls the answer (volcano factorial)

For the ranking of axes by impact, run the one-at-a-time sweep or the multiverse:

```bash
pixi run python - <<'PY'
import sys; sys.path.insert(0, "examples")
from tutorial_curves import volcano_truth
from codameter.deviations import multiverse
mv = multiverse(volcano_truth, years=1.5, cadence=4)
print("pipelines:", mv["n_pipelines"])
for axis, frac in sorted(mv["sobol_rms"].items(), key=lambda kv: -(kv[1] or 0)):
    print(f"  {axis:<11} first-order variance share of RMS = {frac:.2f}")
PY
```

`multiverse` uses the volcano geometry and its drop metric assumes a drop near
year 2, so pass the volcano curve. For other applications,
report the OAT contrast from the recommended-vs-comparison run above rather than
claiming a full factorial you did not run.

## Optional: the marginal covariance C_d

For a user heading into a depth or stress inversion, show that the honest error
bar comes from marginalising the processing choice:

```bash
pixi run python - <<'PY'
import sys; sys.path.insert(0, "examples")
from tutorial_curves import volcano_truth
from codameter.synthetic_demo import Synth, _days, daily_ccfs
from codameter.uq_bayes import bayes_dvv_from_ccfs
s = Synth(); days = _days(2.5); truth = volcano_truth(days)
ccfs = daily_ccfs(s.t, [s.ref], [truth], fs=s.fs, snr=7.0, seed=55)
res, ens = bayes_dvv_from_ccfs(ccfs, s.t, s.fs, truth=truth, days=days, cadence=4)
import numpy as np
print("posterior median dv/v std:", float(np.nanmedian(np.sqrt(np.diag(res.Cd))))*100, "%")
PY
```

This is slower (it runs an ensemble of pipelines plus a Gibbs sampler); only run
it when the user cares about the propagated uncertainty, and say it is running.

## Reading the numbers honestly

- A lower RMS is better recovery; state the percentage, not an adjective.
- A `moving` reference erases the slow trend, so on a trend case it shows a large
  RMS by design. That is the point, not a bug.
- For a noisier situation, lower `snr` in `daily_ccfs` or add the artefact
  injectors (`synthetic_demo.add_clock_drift`, `add_seasonal_late_noise`). The
  graded golden cases are benchmark material in the private codameter-testbench
  package; do not use them for advice.
