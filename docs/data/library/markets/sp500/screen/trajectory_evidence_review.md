# Trajectory evidence review

Generated: 2026-12-31T07:28:41.993382+00:00
Archive snapshots: 111
Transition events: 6430
Boundary watch panel: 193
Loser snapshot cards: None

## Boundary watch

- Panel count: 193 (core tags only; mean weeks on boundary=39.35)
- avoid_recovery_candidate: 9
- buy_weakening: 2
- hold_deteriorating: 2
- hold_improving: 1
- pre_avoid: 21
- pre_buy: 126
- strong_buy_candidate: 34

## Outcome summary (1-week forward)

- Upgrades: n=823 mean=-5.8e-05 positive_rate=0.1871
- Downgrades: n=709 mean=3.5e-05 positive_rate=0.1509

### By transition key
- avoid->buy: n=4 mean=-0.025861 positive_rate=0.0
- avoid->hold: n=337 mean=-0.0007 positive_rate=0.2047
- buy->avoid: n=1 mean=-0.004061 positive_rate=0.0
- buy->hold: n=241 mean=0.0005 positive_rate=0.166
- buy->strong_buy: n=143 mean=-0.000726 positive_rate=0.1818
- hold->avoid: n=305 mean=-0.001013 positive_rate=0.1443
- hold->buy: n=294 mean=0.001361 positive_rate=0.1939
- hold->strong_buy: n=45 mean=-0.0001 positive_rate=0.0444
- signal_unchanged: n=4396 mean=-0.00022 positive_rate=0.2648
- strong_buy->buy: n=150 mean=0.000646 positive_rate=0.14
- strong_buy->hold: n=12 mean=0.010031 positive_rate=0.1667

## Multi-horizon prediction calibration

- 1w: scored=4031 hit_rate=0.2133
- 4w: scored=3953 hit_rate=0.4404
- 8w: scored=3736 hit_rate=0.4906
- 12w: scored=3647 hit_rate=0.4801

## Weeks to realization

- Realized within 12w: 3011/4056 (rate=0.7424)
- Median weeks: 2
- Within 4w rate: 0.7439

## Model focus candidates (for analysis-review scoring)

- [transition_key] hold->strong_buy 1w positive_rate=0.0444 mean=-0.0001 n=45 — opinion flip did not match next-week price
- [transition_key] strong_buy->buy 1w positive_rate=0.14 mean=0.000646 n=150 — opinion flip did not match next-week price
- [transition_key] hold->avoid 1w positive_rate=0.1443 mean=-0.001013 n=305 — opinion flip did not match next-week price
- [transition_key] buy->hold 1w positive_rate=0.166 mean=0.0005 n=241 — opinion flip did not match next-week price
- [transition_key] strong_buy->hold 1w positive_rate=0.1667 mean=0.010031 n=12 — opinion flip did not match next-week price
- [transition_key] buy->strong_buy 1w positive_rate=0.1818 mean=-0.000726 n=143 — opinion flip did not match next-week price
