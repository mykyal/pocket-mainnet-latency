# MainNet analysis inputs — stage 2

This offline package is the first analysis component for campaign `mainnetglobal-20261206-112953-803413`. It accepts the exact successful ZIP (SHA-256 `49033f7df27e32f08c5d65e2a0523bdb3f3831d395e915bd33b8f639551770d8`), verifies its design and coverage, reconciles observation keys against the frozen schedule, and builds labelled numerical arrays. It does not modify the collection software, access AWS, or perform geographical inference. It intentionally rejects other campaign archives rather than silently treating them as the complete reference dataset.

## Reproduce

With Python and numpy/pandas installed (`requirements.txt` lists the versions tested under Python 3.13.5):

```bash
python prepare_mainnet_inputs.py --campaign /path/to/original_campaign.zip --output new_analysis_inputs
```

The output directory must not already exist. The included `results/` is the actual output for the successful campaign. To independently reproduce the raw CSV export, use the version 2.0.1 collection release's `export_mainnet_observations.py` with its full original project layout; the input builder uses the archived analysis CSVs after exact archive verification.

## Data dictionary

All timing arrays in `model_inputs.npz` are in milliseconds. Load with `np.load(path, allow_pickle=False)`.

| Array | Ordered dimensions |
|---|---|
| `primary_ms` | supplier, probe region, window, primary pair, timing metric (3×31×6×8×3) |
| `T_session_ms` | supplier, probe region, window, timing metric |
| `T_pooled_ms` | supplier, probe region, timing metric |
| `rtt_ms` | window, origin, destination, sample (6×31×31×10) |
| `D_session_ms` | window, origin, destination |
| `D_pooled_ms` | origin, destination |

The axis labels are embedded in `suppliers`, `regions`, `windows`, `pairs`, `samples`, `metrics`. The primary metric is `response_body_ms`, index 0. `attempt_ms` and `program_ms` remain available for sensitivity analysis. Pooled medians are computed from raw samples; session medians are separate. Keep RTT direction and measured cross-AZ diagonals. `session_latency.csv` includes session and operator identifiers, cell medians and MAD; `directed_rtt_pooled_ms.csv` is a labelled pooled matrix; `paired_repeats.csv` identifies matched pairs and latency differences; `summary.json` contains descriptive statistics, hashes and versions.

## Validation and limitations

The released 2.0.1 exporter was executed offline against the complete original archive and reproduced all three archived analysis files byte-for-byte. The new builder ran twice in the same environment with byte-identical outputs, and rejected an invalid archive without creating output. No solver or geographical inference has been implemented here; scientific validity is unassessed. Six sessions on one morning cannot establish long-term stability. Cache status is unknown and physical backend contact unverified. Treat the original ZIP as private research evidence; review the included operator identifiers and other metadata before public release.

The current builder is a campaign-specific stage of the future reusable analysis pipeline, not the final general-purpose program.
