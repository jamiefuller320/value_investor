# Trajectory evidence review

Generated: 2026-12-06T06:55:32.233622+00:00
Archive snapshots: 99
Transition events: 5811
Boundary watch panel: 192
Loser snapshot cards: None

## Boundary watch

- Panel count: 192 (core tags only; mean weeks on boundary=33.78)
- avoid_recovery_candidate: 6
- buy_weakening: 1
- hold_deteriorating: 4
- hold_improving: 3
- pre_avoid: 25
- pre_buy: 121
- strong_buy_candidate: 35

## Outcome summary (1-week forward)

- Upgrades: n=736 mean=0.000308 positive_rate=0.1916
- Downgrades: n=631 mean=0.000762 positive_rate=0.1506

### By transition key
- avoid->buy: n=3 mean=-0.034482 positive_rate=0.0
- avoid->hold: n=300 mean=-0.000252 positive_rate=0.21
- buy->avoid: n=1 mean=-0.004061 positive_rate=0.0
- buy->hold: n=213 mean=0.001222 positive_rate=0.1737
- buy->strong_buy: n=126 mean=-0.000278 positive_rate=0.1984
- hold->avoid: n=270 mean=-0.000204 positive_rate=0.1407
- hold->buy: n=263 mean=0.001693 positive_rate=0.1939
- hold->strong_buy: n=44 mean=-0.000102 positive_rate=0.0455
- signal_unchanged: n=3942 mean=-0.000118 positive_rate=0.2694
- strong_buy->buy: n=138 mean=0.001152 positive_rate=0.1304
- strong_buy->hold: n=9 mean=0.013374 positive_rate=0.2222

## Multi-horizon prediction calibration

- 1w: scored=3631 hit_rate=0.2077
- 4w: scored=3495 hit_rate=0.4243
- 8w: scored=3385 hit_rate=0.4866
- 12w: scored=3059 hit_rate=0.473

## Weeks to realization

- Realized within 12w: 2656/3670 (rate=0.7237)
- Median weeks: 2.0
- Within 4w rate: 0.7308

## Model focus candidates (for analysis-review scoring)

- [transition_key] hold->strong_buy 1w positive_rate=0.0455 mean=-0.000102 n=44 — opinion flip did not match next-week price
- [transition_key] strong_buy->buy 1w positive_rate=0.1304 mean=0.001152 n=138 — opinion flip did not match next-week price
- [transition_key] hold->avoid 1w positive_rate=0.1407 mean=-0.000204 n=270 — opinion flip did not match next-week price
- [transition_key] buy->hold 1w positive_rate=0.1737 mean=0.001222 n=213 — opinion flip did not match next-week price
- [transition_key] hold->buy 1w positive_rate=0.1939 mean=0.001693 n=263 — opinion flip did not match next-week price
- [transition_key] buy->strong_buy 1w positive_rate=0.1984 mean=-0.000278 n=126 — opinion flip did not match next-week price
