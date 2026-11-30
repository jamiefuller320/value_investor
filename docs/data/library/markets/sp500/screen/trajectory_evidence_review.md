# Trajectory evidence review

Generated: 2026-11-30T07:26:28.366020+00:00
Archive snapshots: 97
Transition events: 5632
Boundary watch panel: 199
Loser snapshot cards: None

## Boundary watch

- Panel count: 199 (core tags only; mean weeks on boundary=32.33)
- avoid_recovery_candidate: 10
- pre_avoid: 21
- pre_buy: 125
- strong_buy_candidate: 43

## Outcome summary (1-week forward)

- Upgrades: n=718 mean=0.000256 positive_rate=0.1797
- Downgrades: n=616 mean=0.000927 positive_rate=0.1445

### By transition key
- avoid->buy: n=3 mean=-0.034482 positive_rate=0.0
- avoid->hold: n=291 mean=-8.9e-05 positive_rate=0.1993
- buy->avoid: n=1 mean=-0.004061 positive_rate=0.0
- buy->hold: n=208 mean=0.001481 positive_rate=0.1683
- buy->strong_buy: n=123 mean=-0.000382 positive_rate=0.187
- hold->avoid: n=265 mean=7.5e-05 positive_rate=0.1396
- hold->buy: n=257 mean=0.001417 positive_rate=0.179
- hold->strong_buy: n=44 mean=-0.000102 positive_rate=0.0455
- signal_unchanged: n=3796 mean=-0.000283 positive_rate=0.2582
- strong_buy->buy: n=133 mean=0.000953 positive_rate=0.1128
- strong_buy->hold: n=9 mean=0.013374 positive_rate=0.2222

## Multi-horizon prediction calibration

- 1w: scored=3526 hit_rate=0.1977
- 4w: scored=3476 hit_rate=0.4226
- 8w: scored=3225 hit_rate=0.4806
- 12w: scored=2915 hit_rate=0.4676

## Weeks to realization

- Realized within 12w: 2530/3532 (rate=0.7163)
- Median weeks: 2.0
- Within 4w rate: 0.7395

## Model focus candidates (for analysis-review scoring)

- [transition_key] hold->strong_buy 1w positive_rate=0.0455 mean=-0.000102 n=44 — opinion flip did not match next-week price
- [transition_key] strong_buy->buy 1w positive_rate=0.1128 mean=0.000953 n=133 — opinion flip did not match next-week price
- [transition_key] hold->avoid 1w positive_rate=0.1396 mean=7.5e-05 n=265 — opinion flip did not match next-week price
- [transition_key] buy->hold 1w positive_rate=0.1683 mean=0.001481 n=208 — opinion flip did not match next-week price
- [transition_key] hold->buy 1w positive_rate=0.179 mean=0.001417 n=257 — opinion flip did not match next-week price
- [transition_key] buy->strong_buy 1w positive_rate=0.187 mean=-0.000382 n=123 — opinion flip did not match next-week price
