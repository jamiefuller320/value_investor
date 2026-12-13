# Trajectory evidence review

Generated: 2026-12-13T21:04:39.805478+00:00
Archive snapshots: 105
Transition events: 6030
Boundary watch panel: 208
Loser snapshot cards: None

## Boundary watch

- Panel count: 208 (core tags only; mean weeks on boundary=35.07)
- avoid_recovery_candidate: 7
- buy_weakening: 1
- hold_deteriorating: 7
- hold_improving: 8
- pre_avoid: 24
- pre_buy: 133
- strong_buy_candidate: 34

## Outcome summary (1-week forward)

- Upgrades: n=768 mean=-1.4e-05 positive_rate=0.1875
- Downgrades: n=661 mean=3e-05 positive_rate=0.1483

### By transition key
- avoid->buy: n=3 mean=-0.034482 positive_rate=0.0
- avoid->hold: n=316 mean=-0.00063 positive_rate=0.2057
- buy->avoid: n=1 mean=-0.004061 positive_rate=0.0
- buy->hold: n=223 mean=0.000505 positive_rate=0.1659
- buy->strong_buy: n=134 mean=-0.000622 positive_rate=0.194
- hold->avoid: n=285 mean=-0.000969 positive_rate=0.1404
- hold->buy: n=271 mean=0.001401 positive_rate=0.1882
- hold->strong_buy: n=44 mean=-0.000102 positive_rate=0.0455
- signal_unchanged: n=4100 mean=-0.000357 positive_rate=0.2668
- strong_buy->buy: n=143 mean=0.000468 positive_rate=0.1329
- strong_buy->hold: n=9 mean=0.013374 positive_rate=0.2222

## Multi-horizon prediction calibration

- 1w: scored=3791 hit_rate=0.2139
- 4w: scored=3693 hit_rate=0.4311
- 8w: scored=3546 hit_rate=0.4932
- 12w: scored=3465 hit_rate=0.4782

## Weeks to realization

- Realized within 12w: 2817/3839 (rate=0.7338)
- Median weeks: 2
- Within 4w rate: 0.7323

## Model focus candidates (for analysis-review scoring)

- [transition_key] hold->strong_buy 1w positive_rate=0.0455 mean=-0.000102 n=44 — opinion flip did not match next-week price
- [transition_key] strong_buy->buy 1w positive_rate=0.1329 mean=0.000468 n=143 — opinion flip did not match next-week price
- [transition_key] hold->avoid 1w positive_rate=0.1404 mean=-0.000969 n=285 — opinion flip did not match next-week price
- [transition_key] buy->hold 1w positive_rate=0.1659 mean=0.000505 n=223 — opinion flip did not match next-week price
- [transition_key] hold->buy 1w positive_rate=0.1882 mean=0.001401 n=271 — opinion flip did not match next-week price
- [transition_key] buy->strong_buy 1w positive_rate=0.194 mean=-0.000622 n=134 — opinion flip did not match next-week price
