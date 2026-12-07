# Trajectory evidence review

Generated: 2026-12-07T19:19:12.259219+00:00
Archive snapshots: 101
Transition events: 5864
Boundary watch panel: 200
Loser snapshot cards: None

## Boundary watch

- Panel count: 200 (core tags only; mean weeks on boundary=34.2)
- avoid_recovery_candidate: 7
- buy_weakening: 2
- hold_deteriorating: 2
- hold_improving: 4
- pre_avoid: 23
- pre_buy: 128
- strong_buy_candidate: 39

## Outcome summary (1-week forward)

- Upgrades: n=748 mean=0.000303 positive_rate=0.1885
- Downgrades: n=641 mean=0.00075 positive_rate=0.1482

### By transition key
- avoid->buy: n=3 mean=-0.034482 positive_rate=0.0
- avoid->hold: n=303 mean=-0.00025 positive_rate=0.2079
- buy->avoid: n=1 mean=-0.004061 positive_rate=0.0
- buy->hold: n=217 mean=0.0012 positive_rate=0.1705
- buy->strong_buy: n=129 mean=-0.000272 positive_rate=0.1938
- hold->avoid: n=275 mean=-0.0002 positive_rate=0.1382
- hold->buy: n=269 mean=0.001655 positive_rate=0.1896
- hold->strong_buy: n=44 mean=-0.000102 positive_rate=0.0455
- signal_unchanged: n=4451 mean=-0.001056 positive_rate=0.273
- strong_buy->buy: n=139 mean=0.001144 positive_rate=0.1295
- strong_buy->hold: n=9 mean=0.013374 positive_rate=0.2222

## Multi-horizon prediction calibration

- 1w: scored=3668 hit_rate=0.2077
- 4w: scored=3546 hit_rate=0.4272
- 8w: scored=3470 hit_rate=0.4888
- 12w: scored=3215 hit_rate=0.4715

## Weeks to realization

- Realized within 12w: 2699/3690 (rate=0.7314)
- Median weeks: 2
- Within 4w rate: 0.7314

## Model focus candidates (for analysis-review scoring)

- [transition_key] hold->strong_buy 1w positive_rate=0.0455 mean=-0.000102 n=44 — opinion flip did not match next-week price
- [transition_key] strong_buy->buy 1w positive_rate=0.1295 mean=0.001144 n=139 — opinion flip did not match next-week price
- [transition_key] hold->avoid 1w positive_rate=0.1382 mean=-0.0002 n=275 — opinion flip did not match next-week price
- [transition_key] buy->hold 1w positive_rate=0.1705 mean=0.0012 n=217 — opinion flip did not match next-week price
- [transition_key] hold->buy 1w positive_rate=0.1896 mean=0.001655 n=269 — opinion flip did not match next-week price
- [transition_key] buy->strong_buy 1w positive_rate=0.1938 mean=-0.000272 n=129 — opinion flip did not match next-week price
