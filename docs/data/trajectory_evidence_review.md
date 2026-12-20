# Trajectory evidence review

Generated: 2026-12-20T10:39:48.216349+00:00
Archive snapshots: 42
Transition events: 2139
Boundary watch panel: 100
Loser snapshot cards: 78

## Boundary watch

- Panel count: 100 (core tags only; mean weeks on boundary=5.9)
- avoid_recovery_candidate: 2
- buy_weakening: 2
- hold_deteriorating: 3
- hold_improving: 2
- pre_avoid: 27
- pre_buy: 36
- strong_buy_candidate: 33
- timing_wait_on_buy_tier: 2

## Outcome summary (1-week forward)

- Upgrades: n=268 mean=-0.004048 positive_rate=0.4328
- Downgrades: n=271 mean=-0.002219 positive_rate=0.4576

### By transition key
- avoid->buy: n=2 mean=-0.007228 positive_rate=0.0
- avoid->hold: n=95 mean=-0.005962 positive_rate=0.4105
- buy->avoid: n=2 mean=0.01326 positive_rate=1.0
- buy->hold: n=99 mean=9.7e-05 positive_rate=0.4545
- buy->strong_buy: n=57 mean=0.001435 positive_rate=0.5789
- hold->avoid: n=108 mean=0.000347 positive_rate=0.4815
- hold->buy: n=111 mean=-0.004235 positive_rate=0.3964
- hold->insufficient_data: n=5 mean=-0.008589 positive_rate=0.4
- hold->strong_buy: n=3 mean=-0.038536 positive_rate=0.0
- insufficient_data->hold: n=5 mean=-0.008409 positive_rate=0.4
- signal_unchanged: n=1539 mean=-0.00407 positive_rate=0.3866
- strong_buy->buy: n=60 mean=-0.010045 positive_rate=0.4167
- strong_buy->hold: n=2 mean=-0.036125 positive_rate=0.0

## Multi-horizon prediction calibration

- 1w: scored=1540 hit_rate=0.3844
- 4w: scored=1375 hit_rate=0.4538
- 8w: scored=1263 hit_rate=0.46
- 12w: scored=1159 hit_rate=0.478

## Weeks to realization

- Realized within 12w: 1156/1574 (rate=0.7344)
- Median weeks: 1.0
- Within 4w rate: 0.8157

## Model focus candidates (for analysis-review scoring)

- [transition_key] signal_unchanged 1w positive_rate=0.3866 mean=-0.00407 n=1539 — opinion flip did not match next-week price
- [transition_key] hold->buy 1w positive_rate=0.3964 mean=-0.004235 n=111 — opinion flip did not match next-week price
- [transition_key] avoid->hold 1w positive_rate=0.4105 mean=-0.005962 n=95 — opinion flip did not match next-week price
- [transition_key] strong_buy->buy 1w positive_rate=0.4167 mean=-0.010045 n=60 — opinion flip did not match next-week price
- [horizon_hit_rate] Directional hit_rate=0.3844 at 1w (n=1540) — implied upgrade/downgrade/conviction sign is not beating chance
- [horizon_hit_rate] Directional hit_rate=0.4538 at 4w (n=1375) — implied upgrade/downgrade/conviction sign is not beating chance
