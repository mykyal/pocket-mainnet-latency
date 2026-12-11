# MainNet optimisation v1 — fixed-model comparison

Offline analysis for `mainnetglobal-20261206-112953-803413`. The included labelled `model_inputs.npz` is the previously produced verified input file (SHA-256 `e54d15008092c41a26d50044ea0cfc1ac83e845f679fc75678630efa2ecc972a`). `input_provenance.json` records its source campaign, frozen plan, raw-export hashes and counts. The original campaign ZIP remains private research evidence. No AWS or paid relay operations are performed.

## Reproduce

Tested with Python 3.13.5, NumPy 2.3.5, SciPy 1.17.0 and SciPy's bundled HiGHS. Use a separate analysis directory/venv, not the live collection software. Install requirements if needed. The supplied results are already computed; the following commands write new results (the first output directory must not exist).

```bash
python -m pip install -r requirements.txt
python optimise_mainnet.py --inputs model_inputs.npz --output rerun --starts 20 --milp-seconds 8
python validate_models.py --inputs model_inputs.npz --output rerun/validation.json --workers 4
python calibration_diagnostics.py --inputs model_inputs.npz --output rerun/calibration.json
python scan_milp.py --inputs model_inputs.npz --output rerun/milp_grid.json --workers 4 --step .5 --seconds 10
python verify_results.py --inputs model_inputs.npz --results rerun
```

Worker count can be lowered for small machines. Runtimes vary, and a MILP timeout must not be treated as an optimum. The supplied `results/` includes full fits, individual start outcomes, fold predictions, solver statuses and calibration diagnostics. `verify_results.py` checks numerical consistency, including independently enumerating fixed-alpha grid costs. It does not rerun every continuous CV search; use `validate_models.py` for that.

## Methods

Model: T[p] = alpha * min(D[p,r] for r in S) + beta; minimize unweighted sum of absolute residuals; exactly K in {1,2,3}, 1<=alpha<=4, beta>=0. Primary latency uses response_body_ms; D is the directed TCP reference matrix with measured cross-AZ diagonals. T and D are pooled raw-sample medians unless specified. Ties use ascending region index. These bounds and pooling choices are explicit modelling choices, not established physical constants. Exact K models are not nested: opening an additional site can force a worse assignment.

Continuous benchmark: for fixed S, optimize beta as max(0, median(T-alpha*d)). Profiled absolute loss is piecewise linear in alpha. Its breakpoints occur at residual-line crossings, zero crossings and endpoints; evaluating those gives the minimum over the interval. Enumerate 31, 465 and 4495 subsets. This is a numerical exact benchmark up to floating-point tolerance, not a guarantee of physical identifiability. Cross-check fixed-configuration fits against an independent LP, including constant distances and boundary cases.

A: alternating nearest assignment, global LAD fit, fixed-catchment relocation using fixed alpha/beta and sequential distinct-site choices. Stop at a fixed point, repeated configuration, worsening global objective or iteration cap. The monotonic guard is an implementation choice to avoid cycling and is not claimed to be the only interpretation of the original algorithm. B: best-improving single swaps with complete reassignment and LAD refit; starts from each corresponding A output. Both use 20 seeded random configurations per K, shared across suppliers. B timing excludes the preceding A time. Results are dataset-specific.

C: closest-assignment MILP with binary opening variables, continuous assignment variables (equivalent for integral openings because the prefix constraints and z<=x force the nearest open site), absolute deviation variables and nonnegative beta. `optimise_mainnet.py` checks each of the nine continuous optima by a MILP at the independently determined optimal alpha. This is a conditional certificate, not an independent outer alpha search. `scan_milp.py` independently solves a coarse uniform alpha grid using only MILP, without using enumeration results. A grid certificate applies only to that grid, not the continuous interval. The continuous benchmark supplies the latter numerical optimum. Solver statuses and bounds are retained.

Validation: 31 probe, 13 provisional macro-region and 6 session holdouts, refitting all parameters and sites for each supplier and K (450 fits). Spatial tests keep the full candidate set and assume known external reference geometry for held-out probes; training uses only the other RPC medians. Session training pools five sessions of raw RPC and RTT samples, with the sixth session's measured RTT used as an exogenous prediction input; this evaluates calibrated temporal generalization, not uncalibrated future prediction. Fold scores are per held-out probe (or probe-session), not equal macro-region weighting. Macro-region grouping follows the original note for the observed regions; the grouping is not yet empirically reclustered.

Calibration: count directed triangle inequality violations among distinct triples. For any common site, |T_p-T_q| <= 4 * max_r |D[p,r]-D[q,r]| + tau + extra pair residual allowance. The matrix-based bound does not require a triangle inequality. Bootstrap SE uses shared session resampling and within-cell resampling (1000 replicates). The clique calculation is conditional on a hard residual bound; the bootstrap sampling tolerance is not such a bound. Residual allowances 0/25/50/100 ms illustrate sensitivity and are not preselected physical thresholds. Do not force K from this diagnostic in a misspecified model.

## Limitations and next stage

K=1 is the lowest-MAE model on all three validation designs, for all suppliers. This is a statement about this model and campaign, not a certified number of physical backend sites. The structured model errors and NodeFleet's Hong Kong contrast remain unresolved. A full K-selection bootstrap, empirical regional clustering, synthetic recovery under model misspecification, alternative alpha bounds and timing metrics, and independent long-term validation remain to be performed. The data span six consecutive sessions on one morning; physical backend contact and cache status remain unknown. No new collection is needed for those offline analyses. This is a research-stage package, not the final public repository or HTML tool.

## Audited interpretation of the directed pair envelope

For any nonempty site set S, the magnitude of the difference of the two row minima over S is at most the maximum absolute difference of the two rows over all candidate columns. This follows by adding the maximum row difference to each entry of either row and then taking minima in both directions. It remains true when the two probes have different nearest sites. An observed pair beyond this envelope after applying the slope bound and residual allowance signals incompatibility with that model/allowance for every K. The existing edge and clique counts remain useful descriptions of discrepancy. They cannot justify increasing K in the nearest-RTT family. The bootstrap-derived error allowances are sensitivity settings.

## Optional relative weighting

`--weighting relative` replaces the unweighted objective with sum_p |T[p] - alpha*min_r D[p,r] - beta| / T[p]. The weight 1/T[p] uses the observed value being fitted (pooled, resampled or training-fold median), never a residual. The profiled problem is unchanged except that beta is the lower weighted median of T - alpha*d, clipped at zero. The breakpoint set in alpha is the same, because the weighted median changes only where residual lines cross. The C++ solver uses a weighted subgradient for its convex screening bound. Residuals tied with beta take a common sign, so the intercept optimality condition holds. Holdout and bootstrap scores become mean relative errors, so K selection uses the same criterion as the fit. Rationale: within-cell sampling noise is roughly constant (about 7-11 ms MAD) across probes, but systematic route-inflation error grows with path length. Unweighted L1 therefore lets the longest, most route-distorted paths dominate the site choice.
