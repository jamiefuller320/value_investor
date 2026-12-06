# Trajectory evidence review

Generated: 2026-12-06T10:37:37.135365+00:00
Archive snapshots: 39
Transition events: 1923
Boundary watch panel: 69
Loser snapshot cards: 94

## Boundary watch

- Panel count: 69 (core tags only; mean weeks on boundary=9.96)
- avoid_recovery_candidate: 1
- hold_deteriorating: 2
- hold_improving: 1
- pre_avoid: 33
- pre_buy: 23
- strong_buy_candidate: 10
- timing_wait_on_buy_tier: 1

## Outcome summary (1-week forward)

- Upgrades: n=232 mean=-0.003367 positive_rate=0.4353
- Downgrades: n=252 mean=-0.002932 positive_rate=0.4444

### By transition key
- avoid->buy: n=2 mean=-0.007228 positive_rate=0.0
- avoid->hold: n=81 mean=-0.005361 positive_rate=0.4321
- buy->avoid: n=2 mean=0.01326 positive_rate=1.0
- buy->hold: n=93 mean=-0.000281 positive_rate=0.4409
- buy->strong_buy: n=49 mean=0.002317 positive_rate=0.5714
- hold->avoid: n=103 mean=-8.2e-05 positive_rate=0.4854
- hold->buy: n=97 mean=-0.003406 positive_rate=0.3918
- hold->insufficient_data: n=5 mean=-0.008589 positive_rate=0.4
- hold->strong_buy: n=3 mean=-0.038536 positive_rate=0.0
- insufficient_data->hold: n=5 mean=-0.008409 positive_rate=0.4
- signal_unchanged: n=1373 mean=-0.003489 positive_rate=0.394
- strong_buy->buy: n=52 mean=-0.012663 positive_rate=0.3654
- strong_buy->hold: n=2 mean=-0.036125 positive_rate=0.0

## Multi-horizon prediction calibration

- 1w: scored=1377 hit_rate=0.3958
- 4w: scored=1317 hit_rate=0.4487
- 8w: scored=1202 hit_rate=0.4542
- 12w: scored=1079 hit_rate=0.4699

## Weeks to realization

- Realized within 12w: 1088/1405 (rate=0.7744)
- Median weeks: 1.0
- Within 4w rate: 0.8116

## Model focus candidates (for analysis-review scoring)

- [transition_key] strong_buy->buy 1w positive_rate=0.3654 mean=-0.012663 n=52 — opinion flip did not match next-week price
- [transition_key] hold->buy 1w positive_rate=0.3918 mean=-0.003406 n=97 — opinion flip did not match next-week price
- [transition_key] signal_unchanged 1w positive_rate=0.394 mean=-0.003489 n=1373 — opinion flip did not match next-week price
- [transition_key] avoid->hold 1w positive_rate=0.4321 mean=-0.005361 n=81 — opinion flip did not match next-week price
- [transition_key] buy->hold 1w positive_rate=0.4409 mean=-0.000281 n=93 — opinion flip did not match next-week price
- [transition_key] hold->avoid 1w positive_rate=0.4854 mean=-8.2e-05 n=103 — opinion flip did not match next-week price
