# Strategy book slot-ranking bench (`skip_stale_rank_composite`)

Observe-only **filter challenger** sealed 2026-12-27 (A1). `influences_live` is false. Primary fills remain `(fill_session, ticker)`.

## Rule and learning question

Frozen seal text and learning question: [bench-slot-ranking review](strategy-book-bench-slot-ranking-review.md).

## Store

| File | Role |
|------|------|
| `docs/data/strategy_book_observe.json` | Primary episodes carry `bench.skip_stale_rank_composite`; bench board includes the column |
| `docs/data/strategy_book_slot_ranking_bench.json` | Instrument summary (kept share, promotion row, stake, metric) |

Fair-cost episode % uses the registration **fixed stake** (100 local units). Prior primary marks are not relabelled. The column only marks **filled** primary episodes; slot-skipped candidates are out of scope (see the [seal review](strategy-book-bench-slot-ranking-review.md)).

A failed instrument refresh after the forward walk is logged on forward status `errors` and written as `refresh_error` on this store; ops-monitor reports **unreadable** without failing the walk.

## CLI

```bash
ftse-strategy-book-slot-ranking-bench --repo-root .           # dry summary from observe
ftse-strategy-book-slot-ranking-bench --repo-root . --apply # write instrument store
```

## Automation

- **Trigger:** weekday `strategy-book-forward.yml` after the observe store is written (same run as the book walk).
- **Finding:** `check_strategy_book_slot_ranking_bench` inside daily `collect_ops_findings` ([ops-monitor](ops-monitor.md)).

| Title | Severity | Lane |
|-------|----------|------|
| Strategy book slot-ranking bench refreshed | info | warn/observe; `auto_fixable=False` |
| Strategy book slot-ranking bench missing / stale / unreadable | warn | `auto_fixable=False` |

## Implementation

`src/value_investor/strategy_book_slot_ranking_bench.py` — staleness skip, challenger slot replay (`slot_take`), bench flag application in `walk_book`.