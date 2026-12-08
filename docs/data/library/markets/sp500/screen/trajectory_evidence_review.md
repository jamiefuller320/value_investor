# Trajectory evidence review

Generated: 2026-12-08T07:17:56.886522+00:00
Archive snapshots: 102
Transition events: 5910
Boundary watch panel: 196
Loser snapshot cards: None

## Boundary watch

- Panel count: 196 (core tags only; mean weeks on boundary=35.43)
- avoid_recovery_candidate: 9
- hold_deteriorating: 2
- hold_improving: 4
- pre_avoid: 22
- pre_buy: 126
- strong_buy_candidate: 36

## Outcome summary (1-week forward)

- Upgrades: n=753 mean=0.000291 positive_rate=0.1912
- Downgrades: n=648 mean=0.000735 positive_rate=0.1512

### By transition key
- avoid->buy: n=3 mean=-0.034482 positive_rate=0.0
- avoid->hold: n=307 mean=-0.000286 positive_rate=0.2117
- buy->avoid: n=1 mean=-0.004061 positive_rate=0.0
- buy->hold: n=219 mean=0.001155 positive_rate=0.1689
- buy->strong_buy: n=130 mean=-0.000236 positive_rate=0.2
- hold->avoid: n=278 mean=-0.000178 positive_rate=0.1439
- hold->buy: n=269 mean=0.001655 positive_rate=0.1896
- hold->strong_buy: n=44 mean=-0.000102 positive_rate=0.0455
- signal_unchanged: n=4007 mean=1.2e-05 positive_rate=0.272
- strong_buy->buy: n=141 mean=0.001112 positive_rate=0.1348
- strong_buy->hold: n=9 mean=0.013374 positive_rate=0.2222

## Multi-horizon prediction calibration

- 1w: scored=3705 hit_rate=0.2124
- 4w: scored=3625 hit_rate=0.4301
- 8w: scored=3476 hit_rate=0.4896
- 12w: scored=3301 hit_rate=0.4723

## Weeks to realization

- Realized within 12w: 2731/3735 (rate=0.7312)
- Median weeks: 2
- Within 4w rate: 0.7338

## Model focus candidates (for analysis-review scoring)

- [transition_key] hold->strong_buy 1w positive_rate=0.0455 mean=-0.000102 n=44 — opinion flip did not match next-week price
- [transition_key] strong_buy->buy 1w positive_rate=0.1348 mean=0.001112 n=141 — opinion flip did not match next-week price
- [transition_key] hold->avoid 1w positive_rate=0.1439 mean=-0.000178 n=278 — opinion flip did not match next-week price
- [transition_key] buy->hold 1w positive_rate=0.1689 mean=0.001155 n=219 — opinion flip did not match next-week price
- [transition_key] hold->buy 1w positive_rate=0.1896 mean=0.001655 n=269 — opinion flip did not match next-week price
- [transition_key] buy->strong_buy 1w positive_rate=0.2 mean=-0.000236 n=130 — opinion flip did not match next-week price
