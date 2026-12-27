# Trajectory evidence review

Generated: 2026-12-27T10:39:12.221351+00:00
Archive snapshots: 45
Transition events: 2253
Boundary watch panel: 101
Loser snapshot cards: 90

## Boundary watch

- Panel count: 101 (core tags only; mean weeks on boundary=7.23)
- avoid_recovery_candidate: 2
- buy_weakening: 1
- hold_deteriorating: 4
- hold_improving: 1
- pre_avoid: 26
- pre_buy: 40
- strong_buy_candidate: 31
- timing_wait_on_buy_tier: 2

## Outcome summary (1-week forward)

- Upgrades: n=284 mean=-0.00266 positive_rate=0.4507
- Downgrades: n=294 mean=-0.001884 positive_rate=0.466

### By transition key
- avoid->buy: n=3 mean=-0.014863 positive_rate=0.0
- avoid->hold: n=100 mean=-0.005339 positive_rate=0.41
- buy->avoid: n=2 mean=0.01326 positive_rate=1.0
- buy->hold: n=109 mean=0.000901 positive_rate=0.4679
- buy->strong_buy: n=63 mean=0.003961 positive_rate=0.619
- hold->avoid: n=117 mean=9.7e-05 positive_rate=0.4786
- hold->buy: n=115 mean=-0.002704 positive_rate=0.4174
- hold->insufficient_data: n=5 mean=-0.008589 positive_rate=0.4
- hold->strong_buy: n=3 mean=-0.038536 positive_rate=0.0
- insufficient_data->hold: n=5 mean=-0.008409 positive_rate=0.4
- signal_unchanged: n=1636 mean=-0.003567 positive_rate=0.4004
- strong_buy->buy: n=64 mean=-0.009652 positive_rate=0.4375
- strong_buy->hold: n=2 mean=-0.036125 positive_rate=0.0

## Multi-horizon prediction calibration

- 1w: scored=1626 hit_rate=0.3893
- 4w: scored=1537 hit_rate=0.4483
- 8w: scored=1363 hit_rate=0.4674
- 12w: scored=1211 hit_rate=0.4847

## Weeks to realization

- Realized within 12w: 1239/1646 (rate=0.7527)
- Median weeks: 1
- Within 4w rate: 0.8241

## Model focus candidates (for analysis-review scoring)

- [transition_key] signal_unchanged 1w positive_rate=0.4004 mean=-0.003567 n=1636 — opinion flip did not match next-week price
- [transition_key] avoid->hold 1w positive_rate=0.41 mean=-0.005339 n=100 — opinion flip did not match next-week price
- [transition_key] hold->buy 1w positive_rate=0.4174 mean=-0.002704 n=115 — opinion flip did not match next-week price
- [transition_key] strong_buy->buy 1w positive_rate=0.4375 mean=-0.009652 n=64 — opinion flip did not match next-week price
- [horizon_hit_rate] Directional hit_rate=0.3893 at 1w (n=1626) — implied upgrade/downgrade/conviction sign is not beating chance
- [horizon_hit_rate] Directional hit_rate=0.4483 at 4w (n=1537) — implied upgrade/downgrade/conviction sign is not beating chance
