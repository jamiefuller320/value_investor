# Trajectory evidence review

Generated: 2026-12-20T08:09:50.939559+00:00
Archive snapshots: 107
Transition events: 6117
Boundary watch panel: 204
Loser snapshot cards: None

## Boundary watch

- Panel count: 204 (core tags only; mean weeks on boundary=35.52)
- avoid_recovery_candidate: 4
- buy_weakening: 4
- hold_deteriorating: 10
- hold_improving: 7
- pre_avoid: 21
- pre_buy: 126
- strong_buy_candidate: 36

## Outcome summary (1-week forward)

- Upgrades: n=787 mean=3.6e-05 positive_rate=0.1855
- Downgrades: n=672 mean=6.1e-05 positive_rate=0.1473

### By transition key
- avoid->buy: n=3 mean=-0.034482 positive_rate=0.0
- avoid->hold: n=325 mean=-0.000567 positive_rate=0.2031
- buy->avoid: n=1 mean=-0.004061 positive_rate=0.0
- buy->hold: n=228 mean=0.000494 positive_rate=0.1623
- buy->strong_buy: n=138 mean=-0.000604 positive_rate=0.1884
- hold->avoid: n=288 mean=-0.000959 positive_rate=0.1389
- hold->buy: n=276 mean=0.001463 positive_rate=0.1884
- hold->strong_buy: n=45 mean=-0.0001 positive_rate=0.0444
- signal_unchanged: n=4157 mean=-0.000313 positive_rate=0.2644
- strong_buy->buy: n=145 mean=0.000606 positive_rate=0.1379
- strong_buy->hold: n=10 mean=0.012037 positive_rate=0.2

## Multi-horizon prediction calibration

- 1w: scored=3860 hit_rate=0.2101
- 4w: scored=3742 hit_rate=0.43
- 8w: scored=3659 hit_rate=0.4903
- 12w: scored=3493 hit_rate=0.4795

## Weeks to realization

- Realized within 12w: 2863/3928 (rate=0.7289)
- Median weeks: 2
- Within 4w rate: 0.7345

## Model focus candidates (for analysis-review scoring)

- [transition_key] hold->strong_buy 1w positive_rate=0.0444 mean=-0.0001 n=45 — opinion flip did not match next-week price
- [transition_key] strong_buy->buy 1w positive_rate=0.1379 mean=0.000606 n=145 — opinion flip did not match next-week price
- [transition_key] hold->avoid 1w positive_rate=0.1389 mean=-0.000959 n=288 — opinion flip did not match next-week price
- [transition_key] buy->hold 1w positive_rate=0.1623 mean=0.000494 n=228 — opinion flip did not match next-week price
- [transition_key] buy->strong_buy 1w positive_rate=0.1884 mean=-0.000604 n=138 — opinion flip did not match next-week price
- [transition_key] hold->buy 1w positive_rate=0.1884 mean=0.001463 n=276 — opinion flip did not match next-week price
