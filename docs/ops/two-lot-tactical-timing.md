# Two-lot tactical timing overlays (L569)

Observe-only instrument on the **tactical sleeve only** inside the existing
[`two-lot replay`](two-lot-replay.md). It does not change `buy_tier_level`, the
owner strategy book, or any live fill.

## Learning question

> On the wide buy-tier two-lot replay, does scoring entry and exit timing
> overlays on the tactical sleeve only (dip limit, timing wait, DCA spread, hold
> high-water and post-exit shadow) explain or beat pass-price tactical episodes
> on fair-cost episode % — without delaying core buys or selling the core lot?

## Method

| Piece | Detail |
|-------|--------|
| Parent replay | `core_kept` tactical buy/sell cycle from `two_lot_replay` |
| Gate | L569 trigger: `two_lot_replay.json` `passes` ≥ 60 on `buy_tier_level` |
| Unit | One tactical open → tactical close (target, stop, or rank) |
| Sizing | Fixed-stake v0 — **100** local-currency units per episode |
| Primary metric | Fair-cost **episode %** (cohort median per overlay) |
| Store | `docs/data/two_lot_replay.json` → `tactical_timing` block (no separate store) |

Entry overlays (counterfactual on the tactical fraction only):

| Id | Meaning |
|----|---------|
| `replay_baseline` | Pass-price tactical fill from the parent replay |
| `timing_wait` | Defer tactical entry when `timing_signal` is `wait` until the next pass mark |
| `dip_limit` | Enter when price ≤ logged `trade_plan` `tactical_limit` / `core_limit` |
| `dca_2x_weekly` | 50/50 over one week using pass marks (`entry_dca_overlay` cadence) |

Companions (not alternate books):

| Field | Meaning |
|-------|---------|
| `median_exit_shadow_peak_pct` | Peak vs exit within 28 days after tactical sale (pass marks) |
| `median_hwm_forfeit_pct` | Intra-hold peak vs actual tactical exit |

Core lots are bought and held on the parent `core_kept` schedule throughout.

## Automation

| Piece | Detail |
|-------|--------|
| Trigger | Daily `collect_ops_findings` → `check_two_lot_replay` (same refresh as two-lot) |
| Finding | **Tactical timing overlay beats replay baseline on two-lot sleeve** — warn when a non-baseline overlay median beats `replay_baseline` by ≥1pp with `tactical_timing.status` `ok` |
| `auto_fixable` | `false` |

## Limits

- `buy_tier_level` rebalance rows often omit `trade_plan` dip limits; `dip_limit`
  may be unscored until limits are logged.
- Post-exit shadow uses rebalance-pass marks, not full daily OHLC.
- A positive overlay delta is a hypothesis — not a live knob or book edit.