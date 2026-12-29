# Data pillar priorities (P1 / P2)

Short ops pointer for spend under the two-pillar plan. Cascade mechanics stay in
[`market-sharded-learning.md`](market-sharded-learning.md); cold-store writers in
[`universe-filing-archive-pack.md`](universe-filing-archive-pack.md).

## Guiding objective

The Data pillar produces **complete, usable names** for the strategy: names in
scope with every input the strategy book checks present, correct and decidable
on the decision date. Supporting goals are speed (complete names per day) and
quality (accuracy, and differentiation between similar names). The definition,
metrics and 2026-12-09 baseline are in
[`PROJECT_OBJECTIVE.md`](../PROJECT_OBJECTIVE.md#data-pillar). P1 below decides
which names are completed first; P2 widens the pool of names that can become
complete.

## P1 — Investment-demanded absolute availability

Close real bind gaps on names Investment uses, in **serve order** (owner, 2026-11-28: strategy book first). The ingest hunter (`ingest_hunt.build_priority_names`) and holdings-first rememo follow ranks 1 and 3:

| Rank | Cohort | Today |
|------|--------|--------|
| 1 | Strategy-book open positions | The only route to live; the demo account mirrors them. FTSE names in `decision_input_inventory.json` (`in_strategy_book`), library names in `library_decision_input_inventory.json` |
| 2 | Strategy-book signal-day names | Names that signalled and pass the other checks; the signal-day memo job ([memo job](strategy-book-memo-job.md)) |
| 3 | Feeder and control books | Strand A FTSE buy-tier, the assessment-model paper fund, N200 `raw_buy_tier` — keep Data SLA |
| 4 | Accepted F3 repair priorities on ranks 1–3 | Negotiation; Data accepts/defers within capacity |
| 5 | **Launch-queue head** | Next newly sealed strategy needing incremental deepen / threshold readiness / distinct shortlist coverage |
| 6 | Other launch-queue waiters | **N201** (`strand-c-short-horizon-value-mom-v0`) waits here after seal — do not parallel-divert P1 |
| Spare | Quiet cold-store | **L499** / **L594** only after ranks 1–5 are green or deferred |

Bind fields (F9 per-name): `key_filing_bodies`, `fcf_basis_bound`, `overlay_bound`,
`memo_recent` (≤21d default). Platform inventory
(`docs/data/decision_input_inventory.json`) holds absolute facts — Investment
reads eligibility and may negotiate; it does not own the join. Graduated
library buy-tier names are scored in the separate observe store
`docs/data/library_decision_input_inventory.json`
([decision-input-inventory.md](decision-input-inventory.md#library-buy-tier-names)).
That finding does not rememo or ingest, and it does not change the FTSE inventory.

Catalogue buy-tier names (not set aside) sit **below the launch-queue head**, after holdings, signal-day names, feeder and control books, and v0's universe. Their binds are `docs/data/catalogue_decision_input_inventory.json`. Their complete-names counts are the `catalogue` block, not `today.scope`. Stream-2 **catalogue-handoff** deepens `open_fillable` names (not only `pending` first passes). Research overlays are the last tier of `ftse-library rememo`, base-capped at 40 names a weekday by `docs/data/catalogue_overlay_policy.json` (about $16 when the cap fills), rising to 80 when tradeable overlay backlog is high and every higher rememo tier is green, clipped by `remaining_weekly_ops_usd` and the policy weekly LLM ceiling ($96). Catalogue charts use the same backlog rule in `docs/data/catalogue_refresh_policy.json` after the strategy-book close refresh budget is clear. Overlays yield when a higher tier still has a same-day slot. They are not added to v0.

### Sealed-strategy launch queue

Each sealed observe/capital strategy is subject to a **launch queue** so new Data
demands do **not starve running units**.

- Sealing enqueues incremental Data work; it does **not** instantly divert P1 from
  holdings or already-running sealed units (e.g. N200 keeps its SLA when N201 seals).
- **N201 sealed 2026-10-12** as observe-only — enqueued as a **waiter** (rank 6
  until it becomes launch-queue head). Do not deepen its shortlist ahead of
  holdings / N200 / accepted F3 repairs.
- **N206 sealed 2026-10-16** (`strand-d-plain-ey-identity-v0`) scores existing
  FTSE history and library screen panels. It does **not** request a filing
  ingest sprint and is not a deepen-queue head ahead of holdings or N200.
- Newly sealed strategies wait their turn unless Investment + Data **explicitly**
  re-prioritize the queue head.
- Aligns with: deepen only sealed shortlists, F3 as priority feed, no preemptive
  deepen, clash-aware capacity, no fourth equal sprint.

**When ranks 1–5 are green:** maintain freshness (holdings-first / oldest memo);
do **not** widen rememo caps or invent buy-tier spray. Put quiet spare into
cold-store option value, not a fourth equal sprint.

**F8:** inventory green, repair schedule, or exception alone never applies knobs
or fills.

## P2 — Offline ingest cascade

Ingest order (owner, 2026-11-28): euro depth first while it needs the fat slot (`head_needs_fat_slot`), then seated books, then the Trading 212 catalogue buy tier toward filing parity. A slot moves on when that list is done or a pass improves nothing. The priority slot is sized to unfilled names (host budget left and time left, then the job ceiling); that bit is not a boss over replay, sealed observe, or the shadow judge. Equal-support after a market reaches the maintenance threshold; no fourth equal sprint; no shard AI /
`decision-review --apply` without marks.

Each existing slot keeps its own window (euro 90 minutes, spare deepen 70 minutes, maintenance 120 minutes). The catalogue screen and handoff steps use the 220-minute sprint job. While `head_needs_fat_slot` is true, `euro_depth` takes the first claim; the run then walks the other seated books and moves on when a book's list is done or a pass improves nothing. After those books have been looked at, the same window continues into Trading 212 catalogue names already screened `buy` or `strong_buy` and works them toward filing parity. A short list does not end the window. The spare does not hand that clock to the head workflow. The continuation stays inside the existing slots: no new sprint workflow, and those names are not opened as a market or a strategy book.

## Do not deepen preemptively

Add a deepen cohort for a *different* shortlist only when that shortlist is
**sealed** and either is an already-running unit or the **launch-queue head**
(or named tickers are on an accepted F3 repair). N201 is sealed observe-only and
sits in the launch queue as a waiter — do not deepen its universe ahead of
holdings / N200.
