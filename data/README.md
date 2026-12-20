# Data guide

## Inputs

The loader checks the [SHA-256 pins](../analysis/inputs.py) and member manifests of both supplied ZIPs in memory. The archives preserve public projections. Public fields cannot independently verify private signatures or cleanup receipts.

| Archive | Primary timing | TCP timing | Valid primary / TCP |
|---|---|---|---:|
| `mainnet_public_v1.zip` | `rpc.csv`, `response_body_ns` ÷ 10⁶ | `rtt.csv`, ms | 4,464 / 57,660 |
| `Warm_Results.zip` | `warm.csv`, ms | `reference_attempts.csv`, `tcp_ns` ÷ 10⁶ | 4,449 / 28,675 |

The original `design.json` supplies hostname order. Warm `attempts.csv` records the distributed schedule. Twelve qualification calls are separate. The loader checks primary phase, validity, reuse, controls, DNS and TLS flags. Full client traces remain private.

Each cell covers one supplier, probe and session. Descriptive medians use every valid primary. Fitting requires at least three valid primaries and three accepted TCP measurements to each reference. Missing values stay null.

- Osaka lacked TCP coverage in warm session 4. Its 12 valid replies enter descriptions only.
- Malaysia retained three QSpider replies in warm session 5. Requiring complete controls removes this cell, reducing model coverage from 740 to 739 of 744.

## Outputs

`origins.csv` contains counts and medians. `scores.csv` pairs held errors with pooled reference labels. To recover the actual references and parameters used for each test, use `original_predictions.csv` and `warm_predictions.csv`.

In `results.json` suppliers follow `names` and zero-based origin indices follow [regions.json](../assets/regions.json). Session and sample labels start at one. Score pairs give MAE in ms and MAPE in percent.

| Field | Meaning |
|---|---|
| `tcp`, `tcp_sessions` | Pooled and per-session TCP medians by probe row and reference column |
| `suppliers[].raw`, `sessions` | Primary times by session, origin and slot, then cell medians |
| `models[objective][K−1]` | Pooled fit and held-session predictions. Warm `blocked` also withholds each regional group |
| `checks` | Constraints, controls, omissions, geographic holdouts and forecasts |
| `events` | Warm replies above 1 s as origin, session, sample, response ms and acquisition ms |
| `comparison`, `calibration`, `reverse_calibration` | Paired campaigns and tests against known TCP destinations |
| `example` | QSpider’s Mexico prediction and 31 contributions to the change in percentage error |

See [the paper](../release/PocketReport.pdf) sections 5–8 for fitting and scoring, Appendix A for the solver and Appendix B for `stress.csv`. The legacy spatial checks pool sessions. The warm group test also withholds time.

## Regression evidence

The [original prediction fixture](../tests/original_predictions.csv.gz) preserves `results/weighted/predictions.csv` from the supplied research candidate. Its uncompressed SHA-256 is `408a30f9786860d787a8867c0b29c0730d050c3499386f0d88eb3828cc866170`. Warm expectations are in the warm ZIP. [Audit checks](../analysis/audit.py) compare results after fitting, with absolute tolerance 10⁻⁷.
