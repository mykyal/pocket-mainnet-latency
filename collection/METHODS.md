# Warm relay latency across 31 origins

## Question

Which combinations of AWS reference regions predict each supplier's response time when the client reuses an established HTTPS connection? The outcome reflects a serving path. It cannot establish the physical location, hardware, owner or number of backend machines. A single endpoint may route requests to several backends.

The test covers Easy2Stake, Kalorius, NodeFleet and QSpider. A measurement origin consists of a probe with a separate TCP reference host in the same AWS region. There are 31 origins and 31 reference hosts. The four suppliers are selected by exact HTTPS endpoint and by an eligible signing operator in each Pocket session. Operator changes are recorded privately. Selection does not use latency.

## Plan fixed before collection

1. Check the application, the four endpoints, price and host identity. Qualify one common historical Ethereum block. Each supplier reports its finalized head, the candidate historical block near 24 hours old and a known positive balance at that height. Require agreement on the block metadata and the balance. The 12 qualification replies never enter the latency sample.
2. Use six distinct subsequent early Pocket sessions. A session is eligible when its confirmed height is in its first two blocks and at least one of the four previously qualified endpoints has an eligible operator. Record gaps for unavailable suppliers. This conditions inference on the observed eligible sessions. Record late or unusable sessions separately. One campaign does not establish stability across days.
3. In each region and session run one persistent signed client per available supplier. Rotate supplier order by region and session. Schedule locally, with at least five seconds between dispatches and at least 20 seconds per supplier. Slow responses can delay later calls. There is no intercontinental slot race. The client still checks for a timely local handoff and a valid session. There is no forced connection reset or paired fresh arm.
4. Each supplier sequence starts with a chain check, a fixed-block check and a known positive balance. Query six deterministic, nonce-derived addresses at that same block. Repeat the second address after the third for consistency. Finish with the positive balance and block again. The six controls, including the repeat, are excluded. A common historical block reduces state changes. Unique addresses reduce simple repeated-query effects. Neither guarantees an uncached response.
5. Measure five separate TCP connection attempts from each origin to each reference on port 443 in each round, including the local reference. The order changes by origin, pass and session. These are TCP connection times, a proxy for network distance. They are measured after that origin's relay sequence and can reflect a different moment in the same round.

The design allows 31 × 4 × 6 × 6 = **4,464 primary readings**. Six per cell permits up to three exclusions while retaining a median of at least three values. Six sessions permit temporal checks with an entire session withheld, while staying within one deployment. Five TCP samples give an odd-sized median with room for two missing attempts. These are engineering choices, with no formal power guarantee. There are 8,928 planned distributed calls including controls, up to 8,940 logical calls including qualification and 28,830 TCP attempts. No missing or uncertain call is repeated.

## What counts

The latency in milliseconds is the client's elapsed time through response body receipt. Permit waits and controller communication are outside this measurement. The signed client validates the supplier and response at collection. Replay checks decoded receipts, identities, request binding, block consistency, timing, telemetry, one-use reservations, journal order and checksums. Raw cryptographic envelopes are not exported for subsequent independent signature verification.

Only a primary response that passes the protocol, comes after successful initial controls, reports reuse, has a single connection acquisition and write, and shows no DNS start or TLS handshake can enter the warm sample. First connections, reconnections, ambiguous traces and control replies stay in the ledger. Valid later reuse can qualify after a reconnect. A failed comparison or invalid reply invalidates the affected supplier cell. A lost stream or uncertain send preserves earlier validated observations. The complete-controls analysis additionally requires the repeat and both closing controls.

An attempt has one of five states. A reply may still be excluded. A rejected reply failed validation. An uncertain call lacks a trustworthy final outcome. An unused permit was returned without dispatch. A skipped opportunity had no permit. Blank values mean missing data. Each recorded round is replayed independently, including interrupted origins. A partial campaign reports the replayed prefix only. Raw journals and partial accounting remain private. A completed schedule can contain gaps.

## Export

Check coverage.csv for missing controls and incomplete paths. attempts.csv records all scheduled slots in the replayed prefix. warm.csv is the accepted primary subset. reference_attempts.csv contains individual TCP attempts and reference_paths.csv contains their medians. summary.json records the audit outcome and checksums.json covers every other member.

For six complete rounds use the separate offline analysis. Keep the coverage tables for interrupted campaigns. Never impute missing times or pool campaigns to fill gaps.
