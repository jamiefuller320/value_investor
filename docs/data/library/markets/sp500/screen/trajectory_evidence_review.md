# Trajectory evidence review

Generated: 2027-01-01T07:50:32.796480+00:00
Archive snapshots: 112
Transition events: 6517
Boundary watch panel: 193
Loser snapshot cards: None

## Boundary watch

- Panel count: 193 (core tags only; mean weeks on boundary=40.25)
- avoid_recovery_candidate: 8
- buy_weakening: 1
- hold_deteriorating: 2
- hold_improving: 3
- pre_avoid: 21
- pre_buy: 125
- strong_buy_candidate: 34

## Outcome summary (1-week forward)

- Upgrades: n=826 mean=-3.7e-05 positive_rate=0.1877
- Downgrades: n=714 mean=-6.6e-05 positive_rate=0.1499

### By transition key
- avoid->buy: n=4 mean=-0.025861 positive_rate=0.0
- avoid->hold: n=338 mean=-0.0006 positive_rate=0.2071
- buy->avoid: n=1 mean=-0.004061 positive_rate=0.0
- buy->hold: n=243 mean=0.000375 positive_rate=0.1646
- buy->strong_buy: n=144 mean=-0.000812 positive_rate=0.1806
- hold->avoid: n=306 mean=-0.001054 positive_rate=0.1438
- hold->buy: n=295 mean=0.001346 positive_rate=0.1932
- hold->strong_buy: n=45 mean=-0.0001 positive_rate=0.0444
- signal_unchanged: n=4475 mean=-0.000346 positive_rate=0.2632
- strong_buy->buy: n=152 mean=0.000446 positive_rate=0.1382
- strong_buy->hold: n=12 mean=0.010031 positive_rate=0.1667

## Multi-horizon prediction calibration

- 1w: scored=4057 hit_rate=0.2154
- 4w: scored=3956 hit_rate=0.4406
- 8w: scored=3785 hit_rate=0.4906
- 12w: scored=3651 hit_rate=0.4796

## Weeks to realization

- Realized within 12w: 3034/4082 (rate=0.7433)
- Median weeks: 2.0
- Within 4w rate: 0.7439

## Model focus candidates (for analysis-review scoring)

- [transition_key] hold->strong_buy 1w positive_rate=0.0444 mean=-0.0001 n=45 — opinion flip did not match next-week price
- [transition_key] strong_buy->buy 1w positive_rate=0.1382 mean=0.000446 n=152 — opinion flip did not match next-week price
- [transition_key] hold->avoid 1w positive_rate=0.1438 mean=-0.001054 n=306 — opinion flip did not match next-week price
- [transition_key] buy->hold 1w positive_rate=0.1646 mean=0.000375 n=243 — opinion flip did not match next-week price
- [transition_key] strong_buy->hold 1w positive_rate=0.1667 mean=0.010031 n=12 — opinion flip did not match next-week price
- [transition_key] buy->strong_buy 1w positive_rate=0.1806 mean=-0.000812 n=144 — opinion flip did not match next-week price
