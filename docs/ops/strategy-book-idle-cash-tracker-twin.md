# Strategy book — idle cash market-tracker twin (L733)

Owner approved **2026-12-28**. Observe-only capital-path **twin**
(`idle-cash-tracker-twin-v0`). `influences_live` is false. **Not** mirrored to the
Trading 212 demo account. **Not** a sibling book (does not use
`strategy_book_sibling_slots.json`).

## Learning question

Does parking unused slot cash in a market tracker improve capital-days return
**without changing entries or exits**?

## Design

| Item | Value |
| --- | --- |
| Registration | `twin-idle-cash-tracker-v0` |
| Capital epoch | `idle-cash-tracker-twin-v0` |
| Freeze marker | `idle-cash-tracker-twin-seal-2026-12-28` |
| Cold start | **2026-12-28** — no back-labelling of prior primary NAV or marks |
| Parent | `owner-strategy-book-v0` |

**Same entries and exits.** Each day the twin replays primary `column=primary`
episodes with `fill_session` on or after the cold start. Stakes stay **100** units.
The only deliberate difference is cash not deployed in open lots:

- **`primary_cash_idle`** — uninvested cash earns nothing (control path).
- **`slots20_tracker`** — uninvested cash holds the **equal-weight forward
  tracker** (same fee/switch assumptions as the US sizing lab).

Opening book cash is **2000** units (`20 × 100`) at the epoch boundary. Open
positions are marked to market daily from committed forward charts. Closed
episodes settle at fair-cost return on the exit session.

**Challenger (not same entries):** `dyn5_25_tracker` is scored with the sizing-lab
simulator on the same episode pool for version-review context (N282). Skips may
differ from the primary book.

Tracker definition: equal-weight daily return across forward-walk names with
charts, clipped per-name moves, annual fee and switch cost from
`strategy_book_sizing_lab`.

## Readiness gate (before any promotion)

Promotion is **manual at a version review** only. All must hold:

1. **Thickness** — ≥48 counted mature primary episodes since the twin cold start
   (registration section 9 gate, same bar as siblings).
2. **Return** — `slots20_tracker` **time-weighted return** (full NAV, deposits
   stripped) leads `primary_cash_idle` on **≥26 weekly screens** with a bootstrap
   interval on the difference that excludes zero.
3. **Capital-days** — twin `capital_days_return` on taken episodes is **not below**
   the primary reference on the same fills.
4. **Drawdown** — marked-to-market `max_drawdown` on the twin path is not worse
   than `primary_cash_idle` by more than **5 percentage points** unless TWR also
   leads (guards tracker uplift that is only leverage in a crash).
5. **Owner sign-off** at a strategy-book version review.

Meeting the gate does **not** change `owner-strategy-book-v0` or the demo mirror.
A promotion would be a **new sealed registration**, not an edit to the primary.

## Store

`docs/data/strategy_book_idle_cash_tracker_twin.json`

Registration: `docs/data/strategy_book_idle_cash_tracker_twin_registration.json`

## Ops monitor

| Finding | When |
| --- | --- |
| **Strategy book idle-cash tracker twin refreshed** (info) | Successful daily refresh |
| **Strategy book idle-cash tracker twin failed** (warn) | Missing inputs or refresh error |

`check_strategy_book_idle_cash_tracker_twin` runs from daily `collect_ops_findings`
after the cash-limited FTL sibling pair. `auto_fixable=false`.

CLI:

```bash
ftse-strategy-book-idle-cash-tracker-twin --repo-root .
```

`--no-write` previews without committing the store.

## What it does not do

- No live capital, demo mirror, or change to primary fills.
- No automatic knob apply; sizing-lab US windows remain design input only.
- Does not consume sibling-book slots.