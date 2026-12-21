# Strategy book — cash-limited FTL sibling pair

Owner, 2026-12-20. **Observe-only** sibling instruments (`cash-limited-ftl-pair-v0`).
`influences_live` is false. Neither book is mirrored to the Trading 212 demo
account. Owner explicitly approved departing from
[fixed-stake v0](fair-cost-primacy.md#fixed-stake-v0-default-new-observe--models)
for this pair.

**Learning question:** In a cash-limited book that buys every primary buy
signal at the same entry and fill sessions as `owner-strategy-book-v0`, does
dropping the 63-session fail-to-launch sale beat keeping it once the
opportunity cost of stuck cash and recycling into later signals are counted?
Per-trade paired tests cannot answer this; these siblings simulate portfolio
cash.

Context: [strategy-book-version-review-1-pack.md](strategy-book-version-review-1-pack.md)
(fail-to-launch decision, 2026-12-20).

## Sibling slots

| Slot | `registration_id` | Exit |
| --- | --- | --- |
| 1 | `sibling-cash-limited-ftl-primary-v0` | Primary ladder **with** session-63 FTL |
| 2 | `sibling-cash-limited-ftl-no-deadline-v0` | `ladder_no_deadline` (**no** session-63 sale) |

Committed map: `docs/data/strategy_book_sibling_slots.json`. At most two
siblings per [strategy-sibling-books.md](strategy-sibling-books.md).

**Capital epoch:** `cash-limited-ftl-pair-v0`. **Freeze marker:**
`cash-limited-ftl-pair-seal-2026-12-20`. **Cold start:** 2026-12-20 — no
back-labelling of prior marks.

## Signals and sizing

- **Signals:** Every gate-passing primary buy signal (same enumeration as the
  [candidate counterfactual ledger](strategy-book-candidate-counterfactual-ledger.md):
  `filled` and `skipped_no_slot`; not gate rejects). Same
  `signal_session` / `fill_session` as the forward walk.
- **Rank order:** `fill_session`, then `signal_rank`, `composite_score`,
  `market`, `ticker` (book order).
- **Stake:** `available_cash / (trailing_60_session_mean_signals_per_session × 21)`.
- **Daily cap:** 12% of available cash; scale stakes down; skip remainder with
  reason `daily_spend_cap`.
- **Minimum stake:** **1** unit. Fair costs
  ([market-trading-costs.md](market-trading-costs.md)) are **proportional only**
  (no per-order fixed fee), so the “fixed cost ≤ 0.5% of stake” bar holds at any
  positive stake; 1 unit is a numeric stability floor.
- **Marks / exits:** Enter every signal (including still-open episodes). NAV uses
  daily fair-cost marks from committed charts. Exits step forward session by
  session with the walker's primary vs ladder_no_deadline rules (no survivorship /
  no future exit data at entry).

## Pseudo-deposit ramp (both books)

1. **Opening:** One month of expected spend at first cold-start session:
   `trailing_signal_rate × average_stake × 21`. Before any post–cold-start fills
   exist, **trailing rate is seeded** from v0 forward fill history on
   `[2026-11-10, cold_start)` (sizing only — no marks or P&L carried over).
   **Stake guess** for the opening pot is the documented nominal **100** units when
   no stakes have printed yet.
2. **Monthly credit:** `trailing_signal_rate × average_stake` at each month
   boundary until self-funding.
3. **Stop deposits** when cumulative **gross exit proceeds** (stake + fair-cost
   gain, not profit alone) over the trailing 21 sessions cover that month's spend
   target
   (`trailing_signal_rate × average_stake × 21`).
4. Every deposit is logged in the store (`book_a.deposits` mirrors `book_b`).

## Metrics

| Metric | Role |
| --- | --- |
| Time-weighted return | Primary path return (deposits stripped via chain-link) |
| Capital-days return | Stake-day fair-cost P&L (section 8 style) |
| Idle-cash share | Mean cash / NAV |
| Average stake | Mean stake on taken signals |
| A minus B | Book A minus book B on each headline |

Exit paths are simulated forward per book: column `primary` (with session-63 FTL)
vs `ladder_no_deadline`.

## Store

`docs/data/strategy_book_cash_limited_ftl_siblings.json`

Registrations:

- `docs/data/strategy_book_sibling_cash_ftl_primary_registration.json`
- `docs/data/strategy_book_sibling_cash_ftl_no_deadline_registration.json`

## Ops monitor

| Finding | When |
| --- | --- |
| **Strategy book cash-limited FTL sibling pair refreshed** (info) | After a successful daily refresh |
| **Strategy book cash-limited FTL sibling pair failed** (warn) | Missing inputs or refresh error |
| **Strategy book sibling slots occupied** (warn) | Slots held by another sibling |

`check_strategy_book_cash_limited_ftl_siblings` runs from daily
`collect_ops_findings` after the candidate counterfactual ledger.
`auto_fixable=false`.

CLI: `ftse-strategy-book-cash-limited-ftl-siblings --repo-root .` (`--no-write`
to preview).

## What it does not do

- No live capital, demo mirror, or change to `owner-strategy-book-v0` fills.
- No promotion or thickness-gate credit (factory evidence for version review 2).
- Does not replace per-trade paired `ladder_no_deadline` columns on the forward
  observe store.

Queued twin: **Cash-limited twin with ongoing monthly deposits** (defer store;
revisit 2027-02-15 version review).