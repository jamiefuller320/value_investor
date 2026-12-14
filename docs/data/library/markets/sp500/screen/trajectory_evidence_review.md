# Trajectory evidence review

Generated: 2026-12-14T07:29:18.341776+00:00
Archive snapshots: 106
Transition events: 6109
Boundary watch panel: 196
Loser snapshot cards: None

## Boundary watch

- Panel count: 196 (core tags only; mean weeks on boundary=38.15)
- avoid_recovery_candidate: 7
- buy_weakening: 1
- hold_improving: 1
- pre_avoid: 22
- pre_buy: 132
- strong_buy_candidate: 34

## Outcome summary (1-week forward)

- Upgrades: n=785 mean=-1.4e-05 positive_rate=0.1834
- Downgrades: n=671 mean=2.9e-05 positive_rate=0.1461

### By transition key
- avoid->buy: n=3 mean=-0.034482 positive_rate=0.0
- avoid->hold: n=324 mean=-0.000615 positive_rate=0.2006
- buy->avoid: n=1 mean=-0.004061 positive_rate=0.0
- buy->hold: n=228 mean=0.000494 positive_rate=0.1623
- buy->strong_buy: n=138 mean=-0.000604 positive_rate=0.1884
- hold->avoid: n=288 mean=-0.000959 positive_rate=0.1389
- hold->buy: n=275 mean=0.001381 positive_rate=0.1855
- hold->strong_buy: n=45 mean=-0.0001 positive_rate=0.0444
- signal_unchanged: n=4152 mean=-0.00033 positive_rate=0.2642
- strong_buy->buy: n=144 mean=0.000465 positive_rate=0.1319
- strong_buy->hold: n=10 mean=0.012037 positive_rate=0.2

## Multi-horizon prediction calibration

- 1w: scored=3854 hit_rate=0.2094
- 4w: scored=3741 hit_rate=0.4301
- 8w: scored=3625 hit_rate=0.4902
- 12w: scored=3471 hit_rate=0.4782

## Weeks to realization

- Realized within 12w: 2813/3865 (rate=0.7278)
- Median weeks: 2
- Within 4w rate: 0.732

## Model focus candidates (for analysis-review scoring)

- [transition_key] hold->strong_buy 1w positive_rate=0.0444 mean=-0.0001 n=45 — opinion flip did not match next-week price
- [transition_key] strong_buy->buy 1w positive_rate=0.1319 mean=0.000465 n=144 — opinion flip did not match next-week price
- [transition_key] hold->avoid 1w positive_rate=0.1389 mean=-0.000959 n=288 — opinion flip did not match next-week price
- [transition_key] buy->hold 1w positive_rate=0.1623 mean=0.000494 n=228 — opinion flip did not match next-week price
- [transition_key] hold->buy 1w positive_rate=0.1855 mean=0.001381 n=275 — opinion flip did not match next-week price
- [transition_key] buy->strong_buy 1w positive_rate=0.1884 mean=-0.000604 n=138 — opinion flip did not match next-week price
