> SYNTHETIC FIXTURE ONLY: manufactured verifier outputs and arbitrary cost units; no model calls or real quality/cost evidence.

# Routing dev report

Synthetic English verifiable tasks only; no general quality claims; free-tier costs are notional. Real evaluation pending unless these are real outputs.

| Strategy | N | Pass rate | Relative pass | Relative cost | Under | Over |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| always_small | 128 | 0.500 | 0.5 | 0.3333333333333333 | 0.500 | 0.000 |
| always_powerful | 128 | 1.000 | 1.0 | 1.0 | 0.000 | 0.875 |
| oracle | 128 | 1.000 | 1.0 | 0.5416666666666666 | 0.000 | 0.000 |
| rules_cost | 128 | 0.594 | 0.59375 | 0.4166666666666667 | 0.406 | 0.125 |
| rules_balanced | 128 | 0.727 | 0.7265625 | 0.5364583333333334 | 0.273 | 0.305 |
| rules_quality | 128 | 0.906 | 0.90625 | 0.75 | 0.094 | 0.594 |
| ml_cost | 128 | 1.000 | 1.0 | 0.7708333333333334 | 0.000 | 0.523 |
| ml_balanced | 128 | 1.000 | 1.0 | 0.7708333333333334 | 0.000 | 0.523 |
| ml_quality | 128 | 1.000 | 1.0 | 0.7708333333333334 | 0.000 | 0.523 |
| ml_threshold_0.5 | 128 | 0.844 | 0.84375 | 0.4817708333333333 | 0.156 | 0.008 |
| ml_threshold_0.8 | 128 | 0.961 | 0.9609375 | 0.6380208333333334 | 0.039 | 0.273 |
| ml_threshold_0.9 | 128 | 1.000 | 1.0 | 0.7708333333333334 | 0.000 | 0.523 |
| ml_threshold_0.95 | 128 | 1.000 | 1.0 | 0.8567708333333334 | 0.000 | 0.688 |
| ml_threshold_0.98 | 128 | 1.000 | 1.0 | 0.9427083333333334 | 0.000 | 0.805 |
| ml_threshold_0.995 | 128 | 1.000 | 1.0 | 0.9895833333333334 | 0.000 | 0.859 |
| ml_threshold_1.0 | 128 | 1.000 | 1.0 | 1.0 | 0.000 | 0.875 |
