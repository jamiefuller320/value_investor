# Regime-wait forward shadow

Owner, 2026-12-20. Report-only strategy-book component. It does not open
episodes on the sealed book (`owner-strategy-book-v0`), it does not change
`docs/data/strategy_book_observe.json`, and it does not count toward the
thickness gate or any bench promotion bar. `influences_live` is false.
`counts_as_evidence` is false.

**Development evidence only.** If the owner later seals bench filter
`skip_entry_regime_below` at a version review, that column scores **from its
seal date forward** (registration section 8). This shadow’s historical paired
marks are **not** counted toward the sealed column’s promotion bar (48 mature,
2.5 standard errors, both halves, capital-days).

The learning question: on primary signals when the **market** regime is
`below`, does **waiting** for recovery (`above`) and entering then beat
entering on the original signal?

## Frozen rules (at shadow start)

| Step | Rule |
|------|------|
| Regime at signal | Registration section 8: `below` when &lt;50% of charted names in that market closed above their own 200-session average on that session. Closes on or before the session only. |
| Primary track in shadow | Same sealed primary entry and exit as the book (gates, memo, F9-B). Still opens on below-regime signals so paired comparison is possible inside this store only. |
| Skip / wait | The shadow does not change the live book. Conceptually the filter skips immediate entry when regime is `below`. |
| Recovery | First later session in the same market where regime is `above`. `regime_unknown` is not recovery. |
| Re-arm | On that session, if the name still passes forward primary entry checks, open one `regime_wait_shadow` episode with `paired_primary_signal` set to the original signal date. |
| Expiry | If the market has not reached `above` within **126** chart sessions after the original signal session, drop the pending re-arm (`regime_wait_expired` event; counted in `boards.regime_wait_expired`). |

Bench seal text and version-review 1 owner step:
[strategy-book-bench-regime-wait-review.md](strategy-book-bench-regime-wait-review.md).

## Store and schedule

- Path: `docs/data/strategy_book_regime_wait_shadow.json`
- Rebuilt from `forward_start` on each run (same window as the book).
- **Weekday forward workflow** (`strategy-book-forward.yml`) runs
  `ftse-strategy-book-regime-wait-shadow --apply` after the book walk
  (`continue-on-error: true`).
- **Ops-monitor** (`check_strategy_book_regime_wait_shadow`) reads the store
  only; titles are listed in [ops-monitor.md](ops-monitor.md).

## Boards

`boards` in the store:

- `primary` — all primary-column episodes in this shadow walk
- `immediate_entry_not_below` — primary episodes whose signal-session regime
  was not `below` (the filter “kept” set analogue)
- `below_regime_primary_signals` — signal counts where regime was `below`
- `regime_wait_shadow` — recovery-column episodes
- `paired_below_regime` — mature pairs (below-regime primary vs recovery
  shadow): `median_delta_wait_minus_primary` on `decision_return_floor`

## L146 / L145 (deferred; store not edited)

- **L146** (index drawdown buy ladder): related buy-side stress idea; shadow
  tests entry **delay**, not staged adds.
- **L145** (panic circuit breaker on sells): related macro stress theme;
  exit-side, not entry wait.

## CLI

```bash
ftse-strategy-book-regime-wait-shadow --repo-root .
ftse-strategy-book-regime-wait-shadow --repo-root . --apply
```