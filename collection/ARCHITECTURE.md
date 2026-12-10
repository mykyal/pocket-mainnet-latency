# Recovery architecture and release decisions

The controller owns one campaign directory, one exclusive process lock and one regional Terraform state per participating region. Each host has an independent authenticated preparation path. The six scientific windows still share one immutable design, fixed historical block and original paid-attempt allowance. The Jakarta mode uses the same cloud, host and cleanup paths with one probe, one reference, one source-specific ingress rule and zero paid jobs.

| Priority | Stage and owner | Decision and persisted evidence |
|---|---|---|
| P0 | Release and approval · launch_mainnet_campaign | Verify source and original plan automatically. Verify the local executable identities. Complete Terraform setup, planning and review one region at a time. The planning-only command stops here for an existing unapproved campaign. Refresh prices, account, inventory and relevant clocks. Take one explicit local approval. Keep approval, plan and input hashes. |
| P0 | Regional resources · campaign_infrastructure.RegionalLifecycle | Write and sync a unique intent before each base or ingress apply. Re-entry reads state, compares expected addresses, verifies AWS instance identity and live ingress, and records observed resource IDs. A lost acknowledgement can be reconciled. A partial graph cannot be applied a second time. |
| P0 | Identity · regional_transport.HostPreparation | Use the authenticated console for the exact instance. Parse a complete ED25519 fingerprint, validate the scanned SSH wire key, compare, persist and enforce the pin. Keep successful peers working while transient hosts recover. Quarantine an identity mismatch. |
| P1 | Readiness and software · regional_transport | Give each host bounded authentication and readiness time inside the campaign ceiling. Keep SCP concurrency at four. Reuse checksum-matching files, replace partial staging and use one read-only worker smoke on each probe. Journal operation, source error, region, role, attempt, status and elapsed time. |
| P0 | Qualification · run_mainnet_pilot and campaign_evidence | Keep the tested 24-hour policy, finalized heads, common block and balance agreement. Persist logical reservations before client invocation. On uncertain paid execution stop qualification. Re-entry can verify and reuse all nine completed cases. |
| P0 | Assignment and dispatch · global_mainnet_controller and global_mainnet_transport | Persist the snapshot and exact jobs, then the controller dispatch intent. Each worker also takes an exclusive phase reservation. Keep 12-second slots, 60-second RPC lead, distinct sessions, per-call clock and session checks, and the post-RPC RTT phase. Automatically retry only identified read-only failures. |
| P0 | Observations · mainnet_worker and global_mainnet_resilience | Isolated failure or late start becomes an explicit rejected, skipped or missing row. A failed control acts on its supplier-region-window or matched pair. Complete contradictory paid-identity evidence is systemic. Raw streams and original denominators survive. |
| P1 | Restart and analysis · campaign_evidence and export_mainnet_observations | Never resend an assigned window. Wait through its original end, re-audit raw streams, validate the nine-case anchor and recompute the best attainable coverage. Only later untouched windows can proceed. Normal exports independently rederive eligibility and include CSVs in the results ZIP. |
| P0 | Teardown · global_mainnet_lifecycle and campaign_infrastructure | Attempt every scoped region. Review a destroy-only plan, verify refreshed ownership and route relationships, and inventory twice. Include known instance, EBS, ENI, VPC, subnet and group IDs as available. Persist inventory errors and leftovers. Emergency cleanup works after the original scientific time window. |

## Failure disposition

| Situation | Scope | Consequence |
|---|---|---|
| Empty or delayed console, transient read failure, expired read token, interrupted file copy | Affected host or operation | Retry within the existing budget. Preserve successful work. |
| Well-formed contradictory host fingerprint, changed pin, wrong account, foreign resource or unexpected plan action | Trust or ownership | Stop use of that identity or graph. Withhold paid dispatch, attempt safe cleanup and record the concrete cause. |
| Lost apply response | Regional state | Observe only. Advance if the full graph and live identity reconcile. Otherwise leave the unresolved graph visible for cleanup. |
| Failed RPC, missed slot, lost worker, failed reference connection | Observation or region-window | Retain valid evidence elsewhere and never resend an uncertain relay. |
| Missing opening or closing control, wrong endpoint or wrong block for one supplier | Supplier-region-window | Withhold dependent primary rows. A repeat disagreement also excludes its matched pair. |
| Multiple observed paid attempts, wrong application identity, unsafe shared clock or price | Campaign | Stop new dispatch. Already issued processes or transactions may still settle. |
| No remaining way to reach a coverage threshold | Scientific expenditure | Stop further collection, retain partial data and record which threshold is unreachable. |
| Teardown or inventory incomplete | Cleanup | Record cleanup_verified=false. Re-authenticate and use the same campaign's cleanup command. |

## Deliberate scope choices

- **Retain** the experimental plan, existing guarded client, target selection and session binding, two timing limits, independent guest expiry, tagged regional infrastructure and dual inventory.
- **Remove from the launch path** fixed historical campaign IDs, stale cost hashes, mandatory dated rehearsal reports and human handling of intermediate JSON.
- **Bound recovery to existing resources.** A host replacement introduces a new instance ID and key. A probe replacement would also change up to 31 ingress rules and require new IP attribution. The release does not budget or automatically create replacements. The targeted validation exercises same-instance recovery.
- **Preserve four outcomes.** An orderly schedule, a passed coverage screen, a defensible site inference and verified cleanup answer four separate questions. A scientific validity assessment needs a fitted model and missingness analysis.
- **Keep private work local.** Source and tests can be versioned. Private campaign state, the SSH identity and Terraform plans stay in the owner-only campaign directory. Preserve this directory until independent cleanup is verified. The export uses a filename allowlist.
- **Prefer the narrow live test.** A passing Jakarta result exercises EC2 delivery of a real host fingerprint, actual bootstrap, WAN staging, a source-restricted reference connection, state reconciliation and removal. It spends no POKT and leaves full-production approval for a separate decision.
