# Frozen public MainNet dataset v1

`mainnet_public_v1.zip` contains only five allowlisted files. Extract locally to inspect the CSVs; the public analysis entry point accepts the ZIP directly. Dataset SHA-256: `b8cb89b44c89f89feb607aa79b1b41e7eb27615b2ad013eabfe95d9940382ecd`. Original private campaign SHA-256: `49033f7df27e32f08c5d65e2a0523bdb3f3831d395e915bd33b8f639551770d8`. These hashes bind separate byte sequences; the public archive is not the original.

| File | Contents |
|---|---|
| `rpc.csv` | 8,928 distributed rows: all original response-body, attempt and program durations; 4,464 eligible primaries; control and repeat phases |
| `rtt.csv` | 57,660 ordered TCP timings, 6 windows × 31 origins × 31 destinations × 10 samples |
| `design.json` | Ordered supplier/region/window axes, paired primary/repeat labels, frozen RPC schedule key projection |
| `provenance.json` | Original hashes, transformation record, validation scope and expected numerical array digest |
| `manifest.json` | SHA-256 of the other four members |

## Field dictionary

RPC: `window` is a distinct Pocket session index (1–6), `region` is the AWS origin, `hostname` is the supplier domain, `slot` is the scheduled 12-second slot (0–47 per origin/window), `phase` is one of `chain`, `block_before`, `block_after`, `known_before`, `known_after`, `warmup`, `primary`, `repeat`. `pair` is 1–8 for primaries; repeats match 2 and 6; -1 means not paired. `accepted` and `analysis_eligible` are retained original audited booleans. `session_label` and `operator_label` are equality-preserving pseudonyms, not chain identities. `cache_status=unknown` and `backend_contact=unverified` preserve original limits. `clock_bound_s` is the recorded nonnegative clock uncertainty bound in seconds; `launch_lateness_ms` is relative launch minus scheduled time, in ms, derived with the original float parser. `response_body_ns`, `attempt_ns`, `program_ns` are the original three positive durations in nanoseconds. Use response-body as primary; wider metrics are sensitivity alternatives. This is not a packet trace.

RTT: `window`, `region`, `destination`, `sample` (1–10), `accepted`, `analysis_eligible`, `rtt_ms` (milliseconds). The matrix is directed; diagonal connects separate hosts across availability zones. Do not symmetrise or zero diagonals except in labelled sensitivity experiments.

Removed: original raw RPC request IDs and JSON/payload/results, endpoint URLs, chain heights, precise timestamps, actual session and operator identifiers, block age per row, cloud resource/account IDs, reference IPs, raw worker logs and all private infrastructure state. Original qualification and cleanup evidence remains private. Session/operator labels preserve equality, not anonymity guarantees: public chains and known schedules may enable linkage. No mapping table is distributed. The projection retains numerical measurements and planned keys, not a proof of raw evidence. All eight primary samples in every supplier-region-window and all ten samples on every directed path were preserved. The original plan, controls and repeats were checked before projection. Actual settlement costs are not part of the dataset.
