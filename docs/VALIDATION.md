# Validation record

Independent audit of the 7 December 2026 campaign.

| Check | Result |
|---|---|
| Original exporter on original archive | Rebuilt RPC, RTT and quality exports byte for byte. |
| Independent key and aggregation check | All raw rows tied to regional schedules and inventories. Exact numerical agreement with the public input arrays. |
| Public projection | Regenerated exact dataset checksum. Source timing values unchanged. |
| Fresh offline computation | Nine exact pooled fits, 360 heuristic outcomes, 450 holdout predictions, nine exact-alpha MILPs and 63 fixed-alpha grid solves. |
| Full seeded statistics | 1,000 temporal + 1,000 spatial draws, 14 sensitivities, 720 recovery and 360 mixture trials. Full result records agree with the retained reference. |
| Independent LPs | 14,973 fits, agreement within 6.83e-13 ms summed loss. |
| Collection safety tests | Original 2.0.1 offline test groups and public configurator tests pass. The new-account collector was evaluated offline. |

**Environment.** Linux x86-64, Python 3.12.16, NumPy 2.3.5, pandas 2.2.3, SciPy 1.17.0, Matplotlib 3.10.8, g++ 14.2.0 and bundled HiGHS. An isolated venv was seeded from installed distributions because the package index was unavailable in the workspace. Pip’s dependency check passed. The historical reference used Python 3.13.5. The normal index installation, CI on GitHub and full browser rendering were not independently verified in this environment.

**Bound checks.** Fit comparisons use 1e-5 ms for LP summed loss and 1e-8 ms for fold predictions. Existing scripts check fixed-alpha objectives and encode solver time limits separately. The replay checks saved files with exact hashes and recomputed values with a 1e-8 absolute tolerance. Seeds, sample indices and fitted sites must match exactly. A different out-of-bag model count is accepted only if both choices tie within that tolerance in both score vectors. The verification record reports the maximum numeric difference and the number of equivalent ties. Read the corrected all-K pair condition in [the optimisation notes](../analysis/docs/optimisation-method.md). Original retained conflict counts are unchanged.

**Frozen data SHA-256** `b8cb89b44c89f89feb607aa79b1b41e7eb27615b2ad013eabfe95d9940382ecd`

**Rebuilt model NPZ SHA-256** `e54d15008092c41a26d50044ea0cfc1ac83e845f679fc75678630efa2ecc972a`

Real backend contact, request-wire proof reconstruction, current supplier availability, guarded client rebuild, costs and new cloud deployment remain outside this offline validation. This repository includes numeric inputs and fits for collaborator review.
