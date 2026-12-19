# Strategy book post-exit counterfactual

Observe-only. `influences_live` is false. The sealed entry and exit are
unchanged. Post-sale notes stay in
`docs/data/strategy_book_post_sale_notes.json`. This store does not rewrite
those notes and does not change the registered exit.

## Learning question

After an early primary close, what did the name and the same market's cheap
names return from the exit through session 63 from the fill?

The answer is a counterfactual check on the exit. It is not a reason to
reopen the position, and it is not a mid-run tune.

## Where it lives

| File | What it is |
|---|---|
| `docs/data/strategy_book_post_exit_counterfactual.json` | One row per closed primary episode that exited before maturity. |

The stable id of a row is the episode id
(`market:ticker:column:signal_session`). A frozen row is kept as written.

## What a row records

Maturity is `MATURITY_SESSIONS` (63) chart sessions from the fill, the same
rule the observe book uses.

For each closed primary episode whose hold was shorter than 63 sessions:

| Field | Meaning |
|---|---|
| `window_start` | The exit session. |
| `window_end` | Session 63 from the fill, or the last chart session when the chart has not reached maturity. |
| `name_return` | Chart close at `window_end` divided by the chart close at the exit, minus 1. Gross. |
| `matched_excess` | That return minus the equal-weight return of the episode's matched cheap-name basket over the same post-exit window. |
| `path` | The name's chart closes from the exit through `window_end`. |
| `status` | `open` while the chart has not reached session 63; `frozen` once it has. |
| `reopened` | Always false. The book does not buy the name back because of this store. |
| `influences_live` | Always false. |

If the chart does not yet reach maturity, the path so far is stored and the
counterfactual stays open. Once session 63 is on the chart, the path is
frozen. A later refresh does not rewrite a frozen row.

A close that already held 63 sessions is already mature. It is not an early
close and it is not tracked here.

Comparison, control, shadow and bench closes stay on the review queue. They
do not get a row.

## Daily path

The weekday forward job refreshes this store after the walk, from the
observe store and committed charts. Ops-monitor
`check_strategy_book_post_exit_counterfactual` refreshes the same store from
those committed files and writes a finding. Neither path walks the book,
downloads a chart, or edits `docs/data/strategy_book_observe.json`.

The close refresh keeps fetching a closed primary name while its chart still
has fewer than 63 sessions after the fill, so the open path can advance.

All findings are `auto_fixable: false`.

| Title | Severity | When |
|---|---|---|
| Strategy book post-exit counterfactual refreshed | info | The store was refreshed. Names open and frozen counts. |
| Strategy book post-exit counterfactual failed | warn | The observe store is missing or unreadable. |

Drill-down, not the daily path:

```bash
ftse-strategy-book-post-exit-counterfactual
ftse-strategy-book-post-exit-counterfactual --json
```

## What this is not

No change to a knob, a fill, the sealed registration, or the post-sale
notes. No model spend. No human daily review. The version review may read
the store later; that review is already on the human tasks checklist.
