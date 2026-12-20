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

## Golden benchmark lives in the private `codameter-testbench` package

**Severity:** breaking change for benchmark users — no effect on measurement or
interpretation.

`codameter.golden`, `codameter.private_golden`, `codameter.frugalmind` and
`codameter.bench` (and the `codameter-bench` / `codameter-private-golden`
scripts) were removed from codameter and now ship in the private
`codameter-testbench` package with the same module and function names
(`from codameter_testbench import golden`). The tutorial truth curves
(`volcano_truth`, `earthquake_truth`, `landslide_truth`, `groundwater_truth`)
are in `examples/tutorial_curves.py`, outside the installed package. Reason:
codameter is installed in agent sandboxes where dv/v measurement is
benchmarked, and the installed package must hold no way to produce the answers.
A pip-installed codameter therefore has no golden cases; use a source checkout
for the tutorials and figures, and codameter-testbench for the benchmark.
