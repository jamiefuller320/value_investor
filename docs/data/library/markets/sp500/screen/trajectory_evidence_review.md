# Trajectory evidence review

Generated: 2026-11-29T06:46:05.113760+00:00
Archive snapshots: 96
Transition events: 5564
Boundary watch panel: 199
Loser snapshot cards: None

## Boundary watch

- Panel count: 199 (core tags only; mean weeks on boundary=31.33)
- avoid_recovery_candidate: 9
- hold_deteriorating: 1
- hold_improving: 2
- pre_avoid: 21
- pre_buy: 124
- strong_buy_candidate: 43

## Outcome summary (1-week forward)

- Upgrades: n=715 mean=0.000257 positive_rate=0.1804
- Downgrades: n=613 mean=0.000931 positive_rate=0.1452

### By transition key
- avoid->buy: n=3 mean=-0.034482 positive_rate=0.0
- avoid->hold: n=289 mean=-8.9e-05 positive_rate=0.2007
- buy->avoid: n=1 mean=-0.004061 positive_rate=0.0
- buy->hold: n=207 mean=0.001488 positive_rate=0.1691
- buy->strong_buy: n=122 mean=-0.000385 positive_rate=0.1885
- hold->avoid: n=263 mean=7.5e-05 positive_rate=0.1407
- hold->buy: n=257 mean=0.001417 positive_rate=0.179
- hold->strong_buy: n=44 mean=-0.000102 positive_rate=0.0455
- signal_unchanged: n=3734 mean=-0.000627 positive_rate=0.2504
- strong_buy->buy: n=133 mean=0.000953 positive_rate=0.1128
- strong_buy->hold: n=9 mean=0.013374 positive_rate=0.2222

## Multi-horizon prediction calibration

- 1w: scored=3495 hit_rate=0.196
- 4w: scored=3399 hit_rate=0.4237
- 8w: scored=3068 hit_rate=0.484
- 12w: scored=2874 hit_rate=0.468

## Weeks to realization

- Realized within 12w: 2518/3517 (rate=0.716)
- Median weeks: 2.0
- Within 4w rate: 0.7383

## Model focus candidates (for analysis-review scoring)

- [transition_key] hold->strong_buy 1w positive_rate=0.0455 mean=-0.000102 n=44 — opinion flip did not match next-week price
- [transition_key] strong_buy->buy 1w positive_rate=0.1128 mean=0.000953 n=133 — opinion flip did not match next-week price
- [transition_key] hold->avoid 1w positive_rate=0.1407 mean=7.5e-05 n=263 — opinion flip did not match next-week price
- [transition_key] buy->hold 1w positive_rate=0.1691 mean=0.001488 n=207 — opinion flip did not match next-week price
- [transition_key] hold->buy 1w positive_rate=0.179 mean=0.001417 n=257 — opinion flip did not match next-week price
- [transition_key] buy->strong_buy 1w positive_rate=0.1885 mean=-0.000385 n=122 — opinion flip did not match next-week price
