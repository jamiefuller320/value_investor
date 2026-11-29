# Trajectory evidence review

Generated: 2026-11-29T10:38:19.104073+00:00
Archive snapshots: 35
Transition events: 1764
Boundary watch panel: 76
Loser snapshot cards: 92

## Boundary watch

- Panel count: 76 (core tags only; mean weeks on boundary=6.74)
- avoid_recovery_candidate: 1
- buy_weakening: 2
- hold_deteriorating: 1
- hold_improving: 3
- pre_avoid: 38
- pre_buy: 23
- strong_buy_candidate: 9
- timing_wait_on_buy_tier: 2

## Outcome summary (1-week forward)

- Upgrades: n=204 mean=-0.006456 positive_rate=0.3971
- Downgrades: n=229 mean=-0.003312 positive_rate=0.4279

### By transition key
- avoid->buy: n=2 mean=-0.007228 positive_rate=0.0
- avoid->hold: n=77 mean=-0.005156 positive_rate=0.4286
- buy->avoid: n=1 mean=0.004962 positive_rate=1.0
- buy->hold: n=83 mean=0.000551 positive_rate=0.4337
- buy->strong_buy: n=40 mean=-0.006464 positive_rate=0.5
- hold->avoid: n=99 mean=-0.000911 positive_rate=0.4747
- hold->buy: n=82 mean=-0.00648 positive_rate=0.3415
- hold->insufficient_data: n=5 mean=-0.008589 positive_rate=0.4
- hold->strong_buy: n=3 mean=-0.038536 positive_rate=0.0
- insufficient_data->hold: n=5 mean=-0.008409 positive_rate=0.4
- signal_unchanged: n=1248 mean=-0.004515 positive_rate=0.3678
- strong_buy->buy: n=44 mean=-0.0147 positive_rate=0.3182
- strong_buy->hold: n=2 mean=-0.036125 positive_rate=0.0

## Multi-horizon prediction calibration

- 1w: scored=1270 hit_rate=0.3787
- 4w: scored=1206 hit_rate=0.4386
- 8w: scored=1084 hit_rate=0.4437
- 12w: scored=843 hit_rate=0.465

## Weeks to realization

- Realized within 12w: 990/1322 (rate=0.7489)
- Median weeks: 2.0
- Within 4w rate: 0.8061

## Model focus candidates (for analysis-review scoring)

- [transition_key] strong_buy->buy 1w positive_rate=0.3182 mean=-0.0147 n=44 — opinion flip did not match next-week price
- [transition_key] hold->buy 1w positive_rate=0.3415 mean=-0.00648 n=82 — opinion flip did not match next-week price
- [transition_key] signal_unchanged 1w positive_rate=0.3678 mean=-0.004515 n=1248 — opinion flip did not match next-week price
- [transition_key] avoid->hold 1w positive_rate=0.4286 mean=-0.005156 n=77 — opinion flip did not match next-week price
- [transition_key] hold->avoid 1w positive_rate=0.4747 mean=-0.000911 n=99 — opinion flip did not match next-week price
- [transition_key] buy->strong_buy 1w positive_rate=0.5 mean=-0.006464 n=40 — opinion flip did not match next-week price
