# Trajectory evidence review

Generated: 2026-12-29T07:46:58.493824+00:00
Archive snapshots: 110
Transition events: 6378
Boundary watch panel: 185
Loser snapshot cards: None

## Boundary watch

- Panel count: 185 (core tags only; mean weeks on boundary=40.21)
- avoid_recovery_candidate: 6
- buy_weakening: 1
- hold_deteriorating: 2
- hold_improving: 2
- pre_avoid: 21
- pre_buy: 124
- strong_buy_candidate: 33

## Outcome summary (1-week forward)

- Upgrades: n=818 mean=7.5e-05 positive_rate=0.1883
- Downgrades: n=706 mean=6.1e-05 positive_rate=0.1501

### By transition key
- avoid->buy: n=4 mean=-0.025861 positive_rate=0.0
- avoid->hold: n=335 mean=-0.000528 positive_rate=0.206
- buy->avoid: n=1 mean=-0.004061 positive_rate=0.0
- buy->hold: n=239 mean=0.000515 positive_rate=0.1632
- buy->strong_buy: n=142 mean=-0.000628 positive_rate=0.1831
- hold->avoid: n=305 mean=-0.001013 positive_rate=0.1443
- hold->buy: n=292 mean=0.001491 positive_rate=0.1952
- hold->strong_buy: n=45 mean=-0.0001 positive_rate=0.0444
- signal_unchanged: n=4352 mean=-5.5e-05 positive_rate=0.2663
- strong_buy->buy: n=149 mean=0.000759 positive_rate=0.1409
- strong_buy->hold: n=12 mean=0.010031 positive_rate=0.1667

## Multi-horizon prediction calibration

- 1w: scored=4010 hit_rate=0.2122
- 4w: scored=3870 hit_rate=0.4367
- 8w: scored=3735 hit_rate=0.4908
- 12w: scored=3613 hit_rate=0.4802

## Weeks to realization

- Realized within 12w: 2989/4030 (rate=0.7417)
- Median weeks: 2
- Within 4w rate: 0.7424

## Model focus candidates (for analysis-review scoring)

- [transition_key] hold->strong_buy 1w positive_rate=0.0444 mean=-0.0001 n=45 — opinion flip did not match next-week price
- [transition_key] strong_buy->buy 1w positive_rate=0.1409 mean=0.000759 n=149 — opinion flip did not match next-week price
- [transition_key] hold->avoid 1w positive_rate=0.1443 mean=-0.001013 n=305 — opinion flip did not match next-week price
- [transition_key] buy->hold 1w positive_rate=0.1632 mean=0.000515 n=239 — opinion flip did not match next-week price
- [transition_key] strong_buy->hold 1w positive_rate=0.1667 mean=0.010031 n=12 — opinion flip did not match next-week price
- [transition_key] buy->strong_buy 1w positive_rate=0.1831 mean=-0.000628 n=142 — opinion flip did not match next-week price
