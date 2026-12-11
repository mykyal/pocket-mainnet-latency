# Reproduce the analysis

The repository reader uses the supplied frozen ZIP by default. See the [project README](../README.md) for environment setup. All output directories below must be new.

| Command | Computation |
|---|---|
| `python analysis/analyse_mainnet.py --output replay-results --replay-reference` | Rebuild and hash inputs, verify and copy retained optimisation and uncertainty runs, perform numerical checks, render tables and HTML. |
| `python analysis/analyse_mainnet.py --output full-results --audit` | Recompute all baseline fits, all folds, both bootstraps, sensitivities and simulations, plus the independent LP benchmark, fingerprint diagnostics and routing stress. |
| `python analysis/check_reproduction.py --results full-results --output comparison.json` | Compare a frozen-seed full run with retained numerical outputs, including all 450 split objectives and all bootstrap scores. |
| `python tests/test_science.py` and `python tests/test_public_release.py` | Offline regression tests. |

Full mode defaults to 4 workers or the available CPU count if lower, 20 heuristic starts per K, 1,000 temporal and 1,000 spatial draws, 60 trials per synthetic scenario/K and 60 per original mixture share. The per-solve MILP budgets are 8 seconds for the exact-alpha comparison and 10 for the seven-point grid. Certified and timed-out solves are recorded separately. The full audit took approximately three minutes in the isolated verification environment. Python, NumPy and the C++ compiler affect runtime. Use `--bootstrap` and `--synthetic` to run a smaller experiment. The full-run comparison expects the original sample counts and seeds.

**Probe weighting.** `--weighting absolute` (default) reproduces the original study: the fit minimises the sum of absolute errors in ms, so distant probes with large absolute errors dominate. `--weighting relative` divides each probe's absolute error by its own observed latency, in fitting, holdout scoring and K selection alike. Weights depend only on observed latencies, never on residuals, so every candidate set and every K uses the same weights. The objective stays a weighted L1 problem and all solvers (enumeration, C++, heuristics, MILP, independent LPs) support it. Scores are then mean relative errors (fractions), and fits also report `mae_ms`. The retained reference uses absolute weighting, so `--replay-reference` and `check_reproduction.py` accept absolute runs only. Example: `python analysis/analyse_mainnet.py --output relative-results --weighting relative --audit`.

To study another assumption, review [optimisation](docs/optimisation-method.md) and [uncertainty](docs/uncertainty-method.md) and change the model source in a separate branch. `analysis/independent_lad.py` is a short reference for custom inputs. Keep the original fitted results for comparison. The frozen input loader validates byte identity and geometry. Extending it to another campaign requires a reviewed input adapter.

Use [the walkthrough](../docs/WALKTHROUGH.md) to follow the modules. For private verification only, `--campaign` accepts the exact original archive. Keep the archive and any outputs derived from its private fields outside the shareable repository.
