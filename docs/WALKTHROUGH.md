# Repository walkthrough

The offline analysis starts at `analysis/analyse_mainnet.py`. New collection starts with a private configuration and uses the generated `public_tool/launch_mainnet_campaign.py`. The supplied 2026 campaign is already complete.

## Verified workflow

```mermaid
flowchart TD
    inventory["Pocket application and session inventory"] --> plan["Pinned endpoints and regional plan"]
    plan --> run["Qualification and AWS collection"]
    run --> streams["Regional RPC and TCP streams"]
    streams --> export["Replay and eligibility export"]
    export --> private["Private evidence archive"]
    export --> public["Allowlisted timing ZIP"]
    public --> arrays["Labelled RPC and RTT arrays"]
    arrays --> optimize["Exact fits and A/B/C"]
    arrays --> validation["Holdouts, resampling and simulations"]
    optimize --> explorer["Offline HTML explorer"]
    validation --> explorer
    arrays --> audit["Independent LPs and regional diagnostics"]
    audit --> figures["Audit tables and figures"]
```

In the **historical collection path**, the 2.0.1 launcher prepared and verified regional Terraform plans and AWS identity, performed host authentication and staging, qualified one Ethereum block, and dispatched six windows. Worker streams recorded both reservations and normalised observations. The released exporter rebinds those streams to the frozen plan and actual session, checks controls, and emits CSV files. The archive joins code identity, plans, inboxes and export. `derive_public_dataset.py` projects public columns from the verified private archive. This audit checked that projection against the raw streams independently.

In the **analysis path**, the public ZIP is the default input. The loader creates a labelled NPZ from explicit keys. The entry point copies methods to a temporary directory, binds that directory to the NPZ, and runs stages into a new output folder. `--replay-reference` reconstructs inputs and verifies/copies retained results before selected recalculations and rendering. Full mode calls every calculation stage with stated seeds. `--audit` adds fresh LPs and new figures. The historical collection template can create a new experiment with different dates and endpoints. This numerical loader accepts the frozen campaign projection.

## Analysis files

Paths below are relative to the repository root.

| File | Purpose and principal functions | Inputs | Outputs | When it runs |
|---|---|---|---|---|
| `analysis/analyse_mainnet.py` | CLI, verifies arguments, stages methods, launches processes and records failures and stage runtimes. | Public ZIP or exact private campaign, solver controls and flags. | Inputs, fits, validation data, HTML, logs and hashes. | Principal analysis command. |
| `analysis/derive_public_dataset.py` | `derive` binds original data to manifests, allowlists fields and preserves equality with aliases. | Exact original campaign archive. | Deterministic public ZIP. | Owner-only projection. |
| `analysis/methods/prepare_mainnet_inputs.py` | `prepare` reconciles frozen plan keys, verifies eligibility/repeats and constructs arrays. | Original archive containing replayed CSVs. | NPZ and private summaries/tables. | Private input mode or projection. |
| `analysis/methods/prepare_public_inputs.py` | `prepare` checks frozen ZIP and 5-member manifest, reindexes and pools samples. | Public ZIP. | Same NPZ, public summaries/tables. | Every public analysis. |
| `analysis/methods/optimise_mainnet.py` | `fit`, `exact`, `heuristic`, `fixed_alpha_milp`, `lp_check`. Affine breakpoint LAD, subset enumeration, A/B/C. | Pooled T and D, K, starts, solve time. | Fits, top alternatives, catchments, algorithm start outcomes. | Full model fit and verifier. |
| `analysis/methods/fast_lad.cpp` | `allfits`, `solve` and `evaluate`. Convex bounds, interval narrowing and breakpoints. | Numerical row vectors, candidate combinations, parameters and incumbent. | Best value and selected sites. | Compiled for resampling. |
| `analysis/methods/fast_fit.py` | `fit` and `predict` create C-compatible arrays and dispatch fixed-grid enumeration. | T, directed D and K. | Affine fit and predicted arrays. | Uncertainty and stress tests. |
| `analysis/methods/validate_models.py` | `task` refits and scores each fold. Main constructs probe, group and session splits. | NPZ and specified macro-region groups. | 450 fold results and MAE summaries. | Full mode. |
| `analysis/methods/calibration_diagnostics.py` | `pair_envelope` and `clique` report ordered triangle and pair condition deviations, with sampled error allowances. | Directed D and pooled T; seeded bootstrap tolerance. | Triangle/edge counts and details. | Full mode. |
| `analysis/methods/scan_milp.py` | `solve` scans seven alpha values and retains statuses and bounds. | Fixed-alpha C solver, T and D. | 63 conditional grid records for a default run. | Full mode. |
| `analysis/methods/uncertainty.py` | `bootstrap`, `variant`, `synthetic`, `mixture`. Joint session sampling, sensitivity and known routing injections. | NPZ, deterministic seeds and case settings. | Temporal, sensitivity and simulation records. | Full mode. |
| `analysis/methods/spatial_diagnostics.py` | `spatial`, `candidate_scores`, `diagnostics`. Resample macro groups and examine reference columns and residuals. | NPZ, fixed grouping, seed. | Spatial trials, clustering, ranks and residuals. | Full mode. |
| `analysis/methods/summarise.py` | Aggregates omitted-data scores, conditional site counts and synthetic outcomes. | Trial and diagnostic records. | Five summary CSVs. | Full and replay modes. |
| `analysis/methods/verify_results.py` | Checks objective, chosen-set LP, incumbent/certificate status and each held-out prediction from its stored fit. | NPZ, A/B/C, grid and fold records. | Verification log. | Full and replay modes. |
| `analysis/methods/replay_checks.py` | Compares recomputed records to saved results with an absolute numeric tolerance and checks any out-of-bag model-count ties. | Seeded records and fit summaries. | Maximum numeric difference, equivalent tie count or field-specific error. | Replay and full-run comparison. |
| `analysis/methods/verify_uncertainty.py` | Checks old vs accelerated solver, independent LPs, screening and deterministic repeat records. | NPZ and uncertainty output. | Verification JSON and log. | Full and replay modes. |
| `analysis/check_reproduction.py` | `fold_data`, `validate_folds`, `bootstrap_scores` and `reference_comparison`. Independently rebuilds split masks, checks fixed-set training loss and scores every OOB result. | Finished full results and retained reference. | JSON comparison and verification status. | Optional full-run comparison. |
| `analysis/independent_lad.py` | `affine_fit` solves with independent residual slacks in SciPy HiGHS. `exhaustive` returns near-tied best sets within tolerance. | Numeric T, distance column or matrix, optional bounds and weights. | Objective, alpha/beta and winning set(s). | Audit LPs and regression tests. |
| `analysis/audit_diagnostics.py` | `sensitivity`, `fingerprint`, `american_tails`, `independent_benchmark` and `figures`. Analyses supplier similarity, one-site rankings and American probe timings. | NPZ, research groups and optimisation results. | All 31 ranks, per-origin error differences, tails, perturbations, LP benchmark and four plots. | `--audit`. |
| `analysis/routing_stress.py` | `generate` plants known routes/overheads; compares median and lower tail using holdouts. | Historical reference arrays and seed. | 144 independent simulated trials with two scores each and a summary. | `--audit`. |
| `analysis/build_tables.py` | Writes solver comparison and validation summary tables. | Optimisation JSON records. | Labelled CSVs. | Full and replay modes. |
| `analysis/build_html.py` | `build` joins numerical files by dataset hash and inserts inert JSON into the template. | NPZ, outputs, template and geometry. | Standalone explorer. | Full and replay modes. |
| `analysis/explorer_template.html` | `current` selects arrays, computes pooled-model predictions and residuals. View functions draw charts, tables and CSV. | Embedded JSON + local controls. | Interactive pages in a browser. | On file open and interaction. |
| `analysis/map_geometry.json` | Descriptive regional coordinates and Natural Earth base outline. | Geography metadata. | Plot/label positions. | HTML build. |
| `analysis/test_explorer.py` | Optional Playwright test of views, interactions, export and mobile layout. | Explorer and locally installed Chromium. | Assertions and optional JSON. | Explicit browser check. |
| `analysis/requirements.txt` | Pins NumPy, pandas, SciPy and Matplotlib. | Python package index or local packages. | Analysis environment. | Installation. |

## Collection files

The template lives under `collection/template/public_tool/` unless otherwise indicated. The configured project receives these files with account placeholders filled in and a fresh plan/source manifest. Timeouts and limits remain enforced by the launcher. The derivative’s live operation requires exact external tools and a separate qualification.

| File | Purpose and principal functions | Inputs | Outputs | When it runs |
|---|---|---|---|---|
| `collection/configure_collection.py` | `configure` verifies template hashes, builds plan, substitutes account and validates generated local imports. | Fresh discovery JSON, account ID, destination and optional hosts. | Private configured project. | Setup. |
| `discover.py` | `address_from_key`, `discover`, `domain_inventory`, `select` verify service/session and inventory. | Wallet address/local secret, read-only chain data or fixture. | Discovery JSON and selected candidate metadata. | Configuration and phase checks. |
| `launch.py` | `eligible_targets` applies pin rules. `build_plan` generates the 3-region historical pilot. | Chosen hostnames, discovery, seed. | Targets and frozen pilot plan. | Shared selection and pilot. |
| `plan_mainnet_global.py` | `build_global_plan` and `audit` construct 31-region schedule and validate exact budgets/keys. | Read-only discovery, regions, targets and seed. | Global plan with RPC/RTT schedule. | Configuration. |
| `launch_mainnet_campaign.py` | `local_check`, `prepare`, `run`, `archive_results`. Principal controller for approved launch, ready checks, resume, cleanup and export. | Private configured project, executable pins and operator approval. | Owned AWS run, archived observations and lifecycle receipts. | Future approved campaign. |
| `campaign_diagnostics.py` | `Journal`, `write_json`, `fault` record durable, classified stage evidence and ownership for cleanup. | Workflow state and known failure codes. | Status and recovery artifacts. | Controller and recovery. |
| `campaign_infrastructure.py` | `new_plans`, `prepare_region_plan`, `RegionalLifecycle` manage reviewed regional plans with scoped reuse, prices and checks. | AWS reads, plan and Terraform. | Regional readiness/plan receipts; scoped lifecycle operations. | Preparation, deployment and cleanup. |
| `global_mainnet_infrastructure.py` | `make_config` and plan validation enforce role/AZ/security and target shapes. | Region and owned account inputs. | Terraform configurations and validation. | Within preparation. |
| `global_mainnet_lifecycle.py` | Lifecycle verifies resources, creates probe/reference stages and checks cleanup inventories. | Reviewed configurations and authenticated read interface. | Instance inventory, paths and cleanup state. | Launch/recovery. |
| `global_mainnet_transport.py` | `authenticate`, `node_inventory`, `Transport.prepare`, `dispatch_partial` verify host keys, stage workers and gather streams. | AWS identity, pinned files, jobs and probe map. | Job uploads, stream evidence and transport status. | Execution. |
| `regional_transport.py` | Regional transport extensions bound staging concurrency, authentication and smoke/retry records. | Owned node list, SSH pins and deadlines. | Staging/readiness status and extended transport dispatch. | Execution. |
| `global_mainnet_controller.py` | `choose_session`, `collect`, `price` select distinct windows, check current rates and launch ordered RPC/RTT phases. | Plan, approved ceilings, chain snapshots and adapters. | Window jobs, checkpoints and eligible batches. | Execution. |
| `pilot_bridge.py` | `jobs` binds plan/template and exact URLs to window, block, session and destinations. | Frozen plan and fresh snapshot, qualified block/balance. | Region-specific worker JSON. | Before each window. |
| `run_mainnet_pilot.py` | `qualify`, `qualify_live`, `fresh` establish fixed workload using nine calls. Also original pilot controller. | Client, chain, plan and key in private session. | Qualification and pilot records. | Qualification, historical pilot or shared helper. |
| `mainnet_worker.py` | `validate_job`, `live_slot`, `send_live`, `run_rpc`, `run_rtt`, `connect_live` implement measurement. | Pinned job, local credentials, clients and references. | Regional JSONL notices and timings. | Remote probe. |
| `measurement_contract.py` | `bind_request` and `validate` check marker, target, session, result and timing shape. | Timing diagnostics, JSON-RPC request/output and job identity. | Accepted/rejected normalised record. | Every RPC replayed by measurement logic. |
| `global_mainnet_resilience.py` | `audit_stream`, `audit_partial`, `quality_report` classify losses and enforce control-dependent eligibility. | Raw worker bytes, job and plan. | Eligible rows and coverage. | Live checkpoint and offline exporter. |
| `campaign_evidence.py` | `qualification`, `verify_jobs`, `recover` reconcile work receipts and resume without ambiguous reissue. | Frozen plan, archived snapshots, reservations and job bytes. | Verified qualification, assignments and checkpoint reconstruction. | Resume and export. |
| `export_mainnet_observations.py` | `export` rebuilds eligible and failure rows from archived streams, then writes atomic exports. | Matching private campaign archive. | RPC/RTT CSV and coverage JSON. | Post-collection/offline verification. |
| `run_mainnet_global.py` | Older global helper with `RenewableReads`, `clock_preflight`, `verify_prices` and `orchestrate`. | Private plan, AWS/rate inputs and guarded state. | Owned reads, price checks and archived lifecycle. | Shared by principal launcher; legacy CLI. |
| `prepare_mainnet_global.py` | `credentials`, `tf_call`, `plan_region` authenticate and build private saved plans. | Review bundle, private login and Terraform. | Saved plans and planning receipts. | Preparation. |
| `global_mainnet_execution_gate.py` | `reports`, `check_saved` bind approval inputs to reviewed plans and check deployment guards. | Reports, plans, infrastructure records and cost. | Verified preparation bundle. | Before spend. |
| `refresh_mainnet_global_preflight.py` | `check` reads regional capability and inventories, with strict account check. | Account with AWS read rights. | Fresh readiness report. | Preflight. |
| `review_mainnet_global_cost.py` | `quote`, `calculate`, `relay_price` estimate gross charge and validate matched price products. | Read-only regional price and service/chain params. | Cost/review record. | Before approval. |
| `mainnet_aws_lifecycle.py` | Pilot and shared AWS command, inventory and readiness helpers. | Terraform state and authenticated AWS context. | Scoped region/readiness/cleanup records. | Planning and launch checks. |
| `collection/template/mainnet/04_aws_pilot/prepare_mainnet_pilot.py` | Legacy pilot account/resource design and review helpers used by lifecycle code. | Pilot region/AWS design and reports. | Bounded infrastructure template and receipts. | Shared helper or pilot. |
| `collection/client/research-timing.patch` | Captured Go sender/stream timing delta. | Upstream client source and dependencies. | Source-level evidence for timer and proxy/redirect behaviour. | Review only. |

## Data, saved outputs and documentation

| File or collection | Purpose | When it is read |
|---|---|---|
| `data/mainnet_public_v1.zip` | `rpc.csv` and `rtt.csv` contain numerical measurements. `design.json` holds geometry and schedule keys. `provenance.json` and `manifest.json` bind data and omissions. | Offline inputs and manual inspection. |
| `analysis/reference/manifest.json` | Digest of retained optimization and uncertainty files. | Reference replay. |
| `analysis/reference/optimisation/` | `results.json` stores pooled exact and A/B/C fits. `validation.json` stores all folds. `milp_grid.json` and `calibration.json` store certificates and path diagnostics. The accompanying CSVs and validation record summarize these. | Reference replay/comparison. |
| `analysis/reference/uncertainty/` | `bootstrap.json`, `spatial_bootstrap.json` and `conditional_k1_sites.csv` describe sampling and location frequencies. `sensitivity.json`, `diagnostics.json`, `synthetic.json` and `mixture.json` provide full variant, residual and trial records. Remaining summaries, run metadata and verification files record seeds and checks. | Reference replay/comparison. |
| `collection/design.json` · `collection/template_manifest.json` · `collection/source_provenance.json` | Base plan choices, audited template hashes and original release provenance. | Configurator and audit. |
| `collection/discovery.example.json` | Fictional read-only snapshot for a local configuration check. | Offline smoke demonstration. |
| `results/` | Four new figures, source CSV/JSON for ranked sites, perturbations, tails, stress simulation and independent benchmark. See its README. | Inspect audit results. |
| `visualisation/Pocket_MainNet_Geolocation.html` | Generated standalone browser view. | Explore without setup. |
| `tests/test_science.py` | Numerical, parsing, identity, split and seeded routing checks. | Offline regression tests and CI. |
| `tests/test_public_release.py` | Frozen input, corrupt ZIP, configurator and bare-template safety checks. | Offline regression tests and CI. |
| `.github/workflows/offline.yml` | Runs those two tests and reference replay on GitHub-hosted Linux after dependency install. | Push, pull request or manual run after authorised publication. |
| `analysis/docs/` | Input, optimisation and uncertainty derivations. Historical notes are supplemented by the audit’s correction. | Method review. |
| `analysis/README.md` and `docs/VALIDATION.md` | Local commands, execution receipts, versions, tolerances and portability boundary. | Reproduce or inspect checks. |
| `collection/ARCHITECTURE.md` and `collection/OPERATOR_GUIDE.md` | Collection stage design, setup and gating for a new controlled run. | Read before collection. |
| `README.md`, `SECURITY.md`, `LICENSE-PENDING.md`, `docs/PUBLICATION_CHECKLIST.md`, `.gitignore` | Entry point, data handling, licence status and local output exclusions. | Review and share. |
| `SHA256SUMS` | SHA-256 inventory of the packaged tree. | Verify release contents. |
