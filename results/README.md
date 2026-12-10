# Audit results

Computed from the frozen numerical dataset with `--audit`.

- [Supplier latency fingerprints](fingerprints.png) and [shared patterns](shared-patterns.png). Underlying [session medians](session_fingerprints.csv) and [correlations/residuals](fingerprints.json).
- [Why London beats Frankfurt](london-frankfurt.png). All [per-origin errors](london_frankfurt.csv), [one-site rankings](one_site_rankings.csv) and [model perturbations](london_sensitivity.csv). Positive error differences favour London. Huber objectives with a 50 ms transition are in ms²; other loss-per-weight values are in ms.
- [American latency distribution](american-latencies.png). [Regional tails](america_latency.csv), [session tails](america_session_latency.csv) and [lower-quantile site fits](lower_tail_sites.csv).
- [Independent LP benchmark](independent_benchmark.json). 14,973 fixed-set fits.
- [Routing stress summary](routing_stress_summary.csv) and [trial scores](routing_stress.csv). These known-route simulations show which layouts the fitted model can miss.

The reference outputs used for replay are in `analysis/reference/`. The new tests and plots use the same timing values and region labels.
