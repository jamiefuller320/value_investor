# Trajectory evidence review

Generated: 2026-12-10T07:42:18.609225+00:00
Archive snapshots: 104
Transition events: 5955
Boundary watch panel: 201
Loser snapshot cards: None

## Boundary watch

- Panel count: 201 (core tags only; mean weeks on boundary=36.33)
- avoid_recovery_candidate: 8
- buy_weakening: 3
- hold_deteriorating: 4
- hold_improving: 5
- pre_avoid: 22
- pre_buy: 129
- strong_buy_candidate: 35

## Outcome summary (1-week forward)

- Upgrades: n=760 mean=0.000288 positive_rate=0.1895
- Downgrades: n=651 mean=0.000732 positive_rate=0.1505

### By transition key
- avoid->buy: n=3 mean=-0.034482 positive_rate=0.0
- avoid->hold: n=311 mean=-0.000282 positive_rate=0.209
- buy->avoid: n=1 mean=-0.004061 positive_rate=0.0
- buy->hold: n=220 mean=0.00115 positive_rate=0.1682
- buy->strong_buy: n=132 mean=-0.000233 positive_rate=0.197
- hold->avoid: n=280 mean=-0.000177 positive_rate=0.1429
- hold->buy: n=270 mean=0.001649 positive_rate=0.1889
- hold->strong_buy: n=44 mean=-0.000102 positive_rate=0.0455
- signal_unchanged: n=4512 mean=0.000352 positive_rate=0.2928
- strong_buy->buy: n=141 mean=0.001112 positive_rate=0.1348
- strong_buy->hold: n=9 mean=0.013374 positive_rate=0.2222

## Multi-horizon prediction calibration

- 1w: scored=3723 hit_rate=0.2106
- 4w: scored=3660 hit_rate=0.4298
- 8w: scored=3512 hit_rate=0.4912
- 12w: scored=3388 hit_rate=0.4785

## Weeks to realization

- Realized within 12w: 2759/3754 (rate=0.7349)
- Median weeks: 2
- Within 4w rate: 0.7311

## Model focus candidates (for analysis-review scoring)

- [transition_key] hold->strong_buy 1w positive_rate=0.0455 mean=-0.000102 n=44 — opinion flip did not match next-week price
- [transition_key] strong_buy->buy 1w positive_rate=0.1348 mean=0.001112 n=141 — opinion flip did not match next-week price
- [transition_key] hold->avoid 1w positive_rate=0.1429 mean=-0.000177 n=280 — opinion flip did not match next-week price
- [transition_key] buy->hold 1w positive_rate=0.1682 mean=0.00115 n=220 — opinion flip did not match next-week price
- [transition_key] hold->buy 1w positive_rate=0.1889 mean=0.001649 n=270 — opinion flip did not match next-week price
- [transition_key] buy->strong_buy 1w positive_rate=0.197 mean=-0.000233 n=132 — opinion flip did not match next-week price
