# Known issues for `codameter` v0.1

This file documents known limitations and quirks at the v0.1 release.
Each item links to the upstream tracker issue once filed.

---

## Sign convention in `forward/damage.py`

**Severity:** documentation discrepancy — does **not** affect inversion results.

The implementation of `snieder_healing()` in
`src/codameter/forward/damage.py` returns **positive** values for
`elapsed_s > 0`, while its docstring describes the kernel as
"negative valued, with $L(0) = -\ln(\tau_{\max}/\tau_{\min})$ and $L \to 0$
as $t \to \infty$."

The discrepancy comes from the order of the difference of exponential
integrals:

```python
out[pos] = exp1(t / tau_max_s) - exp1(t / tau_min_s)   # implementation: positive
# vs the docstring's L(t) = -[E1(t/tau_max) - E1(t/tau_min)] = E1(t/tau_min) - E1(t/tau_max)
```

Why it does not affect results: the linear-inversion predictor matrix in
`inverse/linear_fit.py` divides by `L0 = -log(tau_max/tau_min)` (negative),
producing `healing_norm` columns whose sign is consistent with the
synthetic generator that uses the *same* normalisation. The fitted
`s_eq` amplitude therefore recovers the input coseismic drop magnitude
correctly; only the *sign* of `s_eq` relative to the manuscript's
$L(t) < 0$ convention is flipped, which can be confusing when reading
fitted parameter tables next to the paper.

**Fix planned for v0.2:** flip the sign of `out[pos]` in `snieder_healing`
to match the docstring (and thereby match the manuscript convention),
update the `L0` normalisation in `linear_fit.py` accordingly, and update
the synthetic test fixture. The change will not alter the magnitudes of
recovered post-seismic amplitudes; only the sign convention.

The unit test
`tests/test_forward_models.py::TestSniederHealing::test_logarithmic_healing_scales_with_coseismic_amplitude`
documents the current behaviour explicitly so that the fix is caught
when implemented.

---

## Phase 4 coupled inversion — deferred to v0.2

Per the build plan, v0.1 ships only the linear (WLS) inversion. The
state-dependent constitutive form of Eq. 21 (Denolle, in prep) requires
MAP/MCMC handling of nonlinear-in-saturation parameters; this is
scheduled for v0.2 with `emcee` as the backend. A stub
`inverse/coupled_inversion.py` exists today but raises
`NotImplementedError`.

When Phase 2 escalation flags fire in v0.1, the workflow still runs the
linear fit and prints a warning; the user should treat the linear fit
as a baseline and compute coupled corrections by hand (or wait for
v0.2).

---

## Tiers 2, 3, 4 — diagnostics ship; full coupling deferred to v0.3 / v0.4

The Tier 1 poroelastic diagnostic (`drainage_peclet`,
`frequency_dependent_beta_eff`) is fully working. Tiers 2 (damage–
permeability), 3 (saturation-dependent nonlinear elasticity), and 4
(thermo-capillary) each ship a working, tested **diagnostic** function
under `src/codameter/coupling/`
(`damage_permeability_split_window`, `saturation_sensitivity_diagnostic`,
`thermo_capillary_diagnostic`; see `tests/test_coupling_tiers.py`).

What is *not* yet wired up: (1) `decision_tree.escalation_decision`
only inspects the Tier 1 result, so the Tier 2–4 diagnostics must be
called directly rather than through the automatic escalation path; and
(2) the corresponding coupled *corrections* to the linear fit are
deferred to v0.3 / v0.4. Treat these tiers as experimental diagnostics,
not as automatic corrections.

---

## Water-table inversion — simplified estimate ships; full coupling deferred to v0.2

Phase 6 currently produces a pressure-sensitivity estimate
$d(\delta v/v)/dp$ and propagates it to a $\mu'$ estimate via the
$\beta$-bridge. A simplified head-change estimate ships in
`interpretation/water_table.py` (`pressure_to_head_change`,
`invert_head_change_from_dvv`, returning a `WaterTableEstimate`),
which converts the pressure change to an equivalent water-table head
change under a hydrostatic assumption. The full coupled
hydromechanical inversion of Equations 20–22 (water table depth $h(t)$
and saturation $S_w(z, t)$ as joint outputs of $\delta v/v$) is
scheduled for v0.2.

---

## `disba` is optional but recommended

The package installs and runs without `disba`; the
`kernels/depth_resolution.py` module falls back to the
$z_{\text{peak}} \approx V_S / (3f)$ rule of thumb (Equation S2 of
Hillers et al. 2015) when `mode='rule_of_thumb'` is used. For
production-quality kernel-weighted depth integrals, install with
`pip install "codameter[kernels]"` and pass `mode='kernel'` to
`Phase1.run`.

---

## `pyarrow` requirement for the C&D 2023 loader

The Clements & Denolle (2023) Zenodo archive uses Apache Feather as the
on-disk format. `load_clements_denolle_2023` therefore depends on
`pyarrow`, which is a hard dependency of `codameter`. If you are
in a constrained environment without `pyarrow`, you can convert the
upstream feather files to Parquet once with `pandas`, then point the
loader at the converted directory; the loader auto-detects the
parquet layout (see the docstring).

---

## Half-space layer in `make_fine_model`

`kernels.velocity_models.make_fine_model` discretises the *finite*
layers of a layered Earth model onto a fine grid but preserves the
final (half-space) layer as a single thick entry, to keep the disba
matrix size manageable. If you pass a model whose last layer is
unrealistically thin (i.e., not actually a half-space), you will get
unexpected truncation. Always make the last layer thick (~50 km is
conventional in the example configs).

---

## Phase 5 transient threshold assumes independent residuals

`anomaly.detection.transient_segments` flags runs of at least 7 samples
beyond 3 sigma of a trailing median/MAD baseline. The threshold is fixed.
It holds for white residuals: no segment in 200 white-noise series of
600 or 2920 samples. It over-flags correlated residuals: 600-sample AR(1)
series with no transient are flagged in 2 of 200 draws at phi 0.5 and in
115 of 200 at phi 0.8 (seed 12345). The centred detector it replaced
flagged none of these, because it could not detect anything. Daily dv/v
residuals are often this correlated, so a default Phase 5 run on them
will report noise as transients, with only the warning to say so. The
detector warns when the lag-1 autocorrelation outside the detected
segments exceeds 0.3. It does not yet calibrate the threshold
empirically, for example by a block bootstrap of pre-event residuals.
Until it does, treat segments from correlated residuals as candidates.

## Phase 5 cannot test the first samples of a record

`transient_segments` needs 15 samples of history (`rolling_window // 2`)
that end `guard` samples (7) before the sample under test, so the first
22 samples of a gap-free series are not scored. A transient that starts
between samples 15 and 22 is reported from sample 22. One that starts
before sample 15 fills the first baseline and is taken as the reference
level: a step there is not detected, and the end of a box there is
reported as a transient of the opposite sign that runs to the end of the
record.

A 5 sigma step mid-record is still missed in 3 to 5 % of draws and split
in two in 2 to 4 % (seed 12, 100 draws; seed 2026, 200 draws).
