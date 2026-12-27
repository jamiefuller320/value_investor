# Trajectory evidence review

Generated: 2026-12-27T07:28:49.615158+00:00
Archive snapshots: 109
Transition events: 6315
Boundary watch panel: 182
Loser snapshot cards: None

## Boundary watch

- Panel count: 182 (core tags only; mean weeks on boundary=40.02)
- avoid_recovery_candidate: 4
- buy_weakening: 2
- hold_deteriorating: 2
- hold_improving: 3
- pre_avoid: 22
- pre_buy: 122
- strong_buy_candidate: 30

## Outcome summary (1-week forward)

- Upgrades: n=804 mean=-1.6e-05 positive_rate=0.1779
- Downgrades: n=693 mean=6.7e-05 positive_rate=0.1443

### By transition key
- avoid->buy: n=4 mean=-0.025861 positive_rate=0.0
- avoid->hold: n=332 mean=-0.000555 positive_rate=0.1988
- buy->avoid: n=1 mean=-0.004061 positive_rate=0.0
- buy->hold: n=237 mean=0.0005 positive_rate=0.1603
- buy->strong_buy: n=139 mean=-0.000729 positive_rate=0.1727
- hold->avoid: n=296 mean=-0.000933 positive_rate=0.1351
- hold->buy: n=284 mean=0.001342 positive_rate=0.1796
- hold->strong_buy: n=45 mean=-0.0001 positive_rate=0.0444
- signal_unchanged: n=4772 mean=0.001749 positive_rate=0.3219
- strong_buy->buy: n=147 mean=0.000598 positive_rate=0.1361
- strong_buy->hold: n=12 mean=0.010031 positive_rate=0.1667

## Multi-horizon prediction calibration

- 1w: scored=3961 hit_rate=0.207
- 4w: scored=3841 hit_rate=0.4358
- 8w: scored=3686 hit_rate=0.4916
- 12w: scored=3533 hit_rate=0.482

## Weeks to realization

- Realized within 12w: 2954/4005 (rate=0.7376)
- Median weeks: 2.0
- Within 4w rate: 0.7397

## Model focus candidates (for analysis-review scoring)

- [transition_key] hold->strong_buy 1w positive_rate=0.0444 mean=-0.0001 n=45 — opinion flip did not match next-week price
- [transition_key] hold->avoid 1w positive_rate=0.1351 mean=-0.000933 n=296 — opinion flip did not match next-week price
- [transition_key] strong_buy->buy 1w positive_rate=0.1361 mean=0.000598 n=147 — opinion flip did not match next-week price
- [transition_key] buy->hold 1w positive_rate=0.1603 mean=0.0005 n=237 — opinion flip did not match next-week price
- [transition_key] strong_buy->hold 1w positive_rate=0.1667 mean=0.010031 n=12 — opinion flip did not match next-week price
- [transition_key] buy->strong_buy 1w positive_rate=0.1727 mean=-0.000729 n=139 — opinion flip did not match next-week price
