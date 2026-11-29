# Project review: rules vs objectives (2026-11-28)

A top-to-bottom read of the agent instructions (`AGENTS.md`, `.cursor/rules/`),
the owner brief ([`PROJECT_OBJECTIVE.md`](../PROJECT_OBJECTIVE.md)), the
[strategy reorientation plan](strategy-reorientation-plan.md), the main ops
docs, and the committed state they describe. The question: where do the rules
an agent reads disagree with the objective, with each other, or with what is
actually running? This page is a snapshot, not a new cadence. It changes no
policy. Items marked **owner** need a decision before any agent edits the
wording.

**As of:** 2026-11-28, `main` at `41ba477009`.

## Summary

The strategy book is running, multi-market and mirrored to the demo account.
Most of the always-applied guidance was written before that happened. An agent
that follows `AGENTS.md` literally today will:

1. serve P1 input quality to a feeder book's holdings rather than to the
   strategy book (finding 1);
2. believe only two library markets are admitted when 22 are (finding 4);
3. read three different definitions of "success" (finding 3);
4. read "live" as meaning at least four different things (finding 2);
5. find two conflicting rules for when live capital can start (finding 5).

None of this is a code bug in the strategy book. It is drift between the
instruction layer and the plan, and it is the main source of agent confusion.

## Owner decisions (2026-11-28)

| Finding | Decision | Applied |
|---------|----------|---------|
| 1. P1 serve order | Strategy-book open positions, then its signal-day names, then feeder and control books | `AGENTS.md`, `PROJECT_OBJECTIVE.md`, `data-pillar-priorities.md`; code: ingest hunter priority, FTSE decision-input inventory and holdings-first rememo read strategy-book open positions first |
| 4. Admitted markets | All 22 admitted is intended | `AGENTS.md`, `market-sharded-learning.md` point at `equal_support_status.json` |
| 5. Live-capital gate | Step 5.5 (every proof bar met plus owner decision); stage 6 is automated allocation | `PROJECT_OBJECTIVE.md` stage table; `primary-learning-track.md` Safety |
| 9. Observe freeze | Open: owner asked first how the observe instruments interact with the super book | — |

## A. Conflicts between rules and objectives

### 1. P1 serve order does not name the strategy book (owner)

- `AGENTS.md` and [`data-pillar-priorities.md`](data-pillar-priorities.md) say
  P1 serves "live holdings → already-running sealed units (today: FTSE
  buy-tier for strand A + N200 `raw_buy_tier`) → F3 → launch-queue head".
- The plan (single track, principle 7) says the strategy book took the head of
  the launch queue at signature, and that it is the only route to live.
  `data-pillar-priorities.md` never names the strategy book, and still names
  N201 as a rank-5 waiter.
- In code, P1 "holdings" means the assessment-model primary paper fund
  (`decision_input_inventory.load_paper_holdings` → `ai_judgment_matched30_fair`),
  a feeder/control. The inventory is FTSE-only (69 rows, 17 held).
- The strategy book has 70 open primary episodes; 49 are non-UK and are not in
  that inventory (they sit in the separate observe store
  `library_decision_input_inventory.json`). Its forward counts show
  `memo_not_ready` 216 against `filled` 117, so memo recency on its own
  signalling names is the binding input gap.

**Proposal:** rewrite the P1 table as: strategy-book open positions (and demo
account) → strategy-book signal-day names (memo job) → feeder/control books
(strand A, matched-30, N200) → F3 → waiters. Decide whether the FTSE P1
inventory should read strategy-book positions instead of (or as well as) the
matched-30 fund.

### 2. "Live" means four things

The word appears as: the live FTSE 350 *screener*; "live holdings" (actually a
paper fund); "live strand A" / "live books" (paper books); and live *capital*
(none yet; step 5.5). `forward_live` adds a fifth sense. The LLM live-path
evidence rule depends on which is meant.

**Proposal:** one glossary row each for *live screen*, *paper book*,
*forward (strategy book)*, *demo account* and *live capital*, and replace
"live" where it means paper in `AGENTS.md`, `fair-cost-primacy.md` and
`primary-learning-track.md`.

### 3. Three definitions of success

| Doc | Says the success metric is |
|-----|----------------------------|
| [`fair-cost-primacy.md`](fair-cost-primacy.md) | Absolute fair-cost return; market-relative is report-only unless a seal adds a co-primary |
| Strategy book registration / stage 2b | Both median fair-cost episode **and** median matched excess above zero |
| [`primary-learning-track.md`](primary-learning-track.md) "Success datums" | Excess after fair costs vs `^FTSE` is "adoption truth" |

The registration is the seal that adds the co-primary, so the first two can
be reconciled. `fair-cost-primacy.md` does not say so, and never mentions the
strategy book. The third is pre-single-track text.

**Proposal:** add a strategy-book line to `fair-cost-primacy.md`; mark the
`primary-learning-track.md` success datums as applying to the feeder books
only.

### 4. Admission and breadth rules contradict committed state (owner)

- `AGENTS.md` P2: "Admitted now: `sp500`, `asx200`".
  [`market-sharded-learning.md`](market-sharded-learning.md): "currently
  includes `sp500`, `asx200`, `euro_depth`, `ftse_smallcap`, `tsx60`", and
  "Do **not** bulk-add all graduated markets … (N96)", "Do not expand with
  DAX/CAC/MIB until this pilot has euro_filings depth".
- `docs/data/library/equal_support_status.json` lists **22** admitted
  markets, including `dax`, `cac40` and `ftse_mib`. The policy's
  `ingest_exhausted_markets` holds all 22.

Either admission happened as designed and the docs are stale, or N96 was
breached. An agent cannot tell which. **Proposal:** owner confirms which, then
replace the hard-coded lists with "see `equal_support_status.json`".

### 5. Two rules for when live capital can start (owner)

- `PROJECT_OBJECTIVE.md` stages: stage 5 needs "two completed version reviews
  before any automatic rule change"; stage 6 says "capital at risk only after
  stages 2–5 proven in paper".
- The plan: step 5.5 "small live capital" is an owner decision once the step
  3.2 proof bars are met. That can come before two version reviews (first
  review at the thickness gate, then at most every 26 weeks).

**Proposal:** say in the stage table that step 5.5 is the gate for *small*
live capital, and stage 6 is *automated multi-market allocation*.

### 6. Stage ladder vs multi-market strategy book

"Do not skip ahead into global breadth" and "keep the live screener on FTSE
350 until stage 4" (stage 4 = first non-UK market, paper only at first) sit
beside a strategy book whose open positions are 70% non-UK and mirrored to the
demo account. The 2026-11-28 owner note resolves eligibility (F9-B, not index
membership). The stage table was not updated. **Proposal:** add a line to stage
3/4 saying the strategy book's universe rule is separate from the live
screener's universe.

### 7. Interim goal vs priorities

The interim goal in `AGENTS.md` and `PROJECT_OBJECTIVE.md` is "high-quality
prompts / decision packs for manual verification". The same docs then call
stage 2 packs "optional" and "not the primary improvement loop".
**Proposal (owner):** restate the interim goal as the strategy book reaching
its thickness gate on clean inputs, with packs as optional support.

### 8. Ingest head release: rule vs code vs state

- Owner rule (2026-11-28): a slot moves on "when that list is done **or a pass
  improves nothing**".
- Code: `head_needs_fat_slot` releases only on `sprint_ingest_complete`
  (parity, or market exhaustion after 3 complete zero-improve runs).
- State: `policy.json` lists `euro_depth` in both `ingest_parity_markets` and
  `ingest_exhausted_markets`, but `markets/euro_depth/ingest_exhaustion.json`
  says `exhausted: false` with 0 of 3 zero-improve runs. The last head run used
  145 of 2,700 seconds.

The within-run walk does move on, so the slot is probably not wasted. But
"exhausted" has two sources of truth, and `should_keep_on_library_maintenance`
already notes a "stale `ingest_parity_markets` list". **Proposal:** make the
policy lists derived (or checked by ops-monitor against per-market health), and
state in the runbook that "improves nothing" means within-run rotation, not
head release.

### 9. Observe-instrument freeze decision is overdue (owner)

The plan says that when step 2.3 starts (it went live 2026-11-10) the owner
decides which observe instruments to freeze (N201, N206, L652 lenses, the
super-book spawn and cull work). The checklist item
`adhoc-observe-instrument-freeze` is still open. Meanwhile the deferred store
marks N200, N201 and N206 with status `now` (category `not_now`), and
`data-pillar-priorities.md` still queues N201 for Data. Until this is decided,
agents see these instruments as both "running, keep serving" and "candidates
to stop".

## B. Stale facts in instruction docs

| Where | Says | Committed state |
|-------|------|-----------------|
| `PROJECT_OBJECTIVE.md` spend pools | `weekly_ops` $50/week; Pro $20/mo | `policy.json`: cap $640/week, `weekly_ops` spend $458 this week, plan "Cursor Ultra" |
| `policy.json` `budget` | `plan_monthly_usd: 20` | Same object: "Cursor Ultra $200"; `cycle_surplus_provisional.plan_monthly_usd: 200` |
| `primary-learning-track.md` | Top: primary `ai_judgment_matched30_fair`, control `buy_tier_matched30_fair`. Line ~133: primary `ai_judgment_fair`, control `buy_tier_level` | `assessment_model.json` agrees with the top |
| `primary-learning-track.md` Safety | "Live broker automation stays off until the primary track shows persistent excess" | Under single track that is the strategy book, not this book |
| `market-sharded-learning.md` Architecture | FTSE live learning "(4 strategy tracks)" | Most books are frozen; see assessment model |
| `architecture.md`, `README.md` | No mention of the strategy book | It is the only route to live |
| `glossary.md` | L1, L24, L44 described as "Deferred idea" | Shipped. (The stale L666 "Unresolved" row and the open L666 idea were fixed with this review.) |
| Human checklist | "Download the Sharadar bundle before 2026-11-09 …" | Rehearsal ran and was revealed 2026-11-07; deletion due 2026-12-07 |
| `value-investor-handover.md` | Lists `docs/value-investor-batch-1.md`, `docs/ftse350-batch-*.md` | Those files do not exist |

## C. Gaps

1. **No single "current state" page.** The plan's status table is the
   closest, but its cells run to hundreds of words. Agents rebuild state from
   `AGENTS.md`, which is the stalest layer. A short generated "what is running
   now" block (strategy book counts, admitted markets, ingest head, spend) in
   `ops_status.json` or the glossary would remove most of section B.
2. **The deferred status `now` is undocumented.** It is valid in
   `deferred_ideas.py` and counts for trigger checks, but neither
   `AGENTS.md` nor [`priority-queue-wording.md`](priority-queue-wording.md)
   says what it means. 7 ideas carry it, including L536 and L542, whose
   licensed US data is due for deletion on 2026-12-07.
3. **Deferred store size.** 1,011 ideas (690 open), 944 KB. 4 have met
   their triggers today (N220, N259, L701, L702). The store has outgrown
   "queue behind P1/P2" as a usable signal. Monthly horizon scan covers
   fragments, not open ideas.
4. **Human checklist size.** 89 tasks. Time-critical ones (licensed-data
   deletion 2026-12-07 and 2026-12-10; memo spend review 2026-12-08) sit
   beside standing weekly reads, with no due-date ordering.
5. **Vague gate.** "Do not fork shard AI-judgment or `decision-review --apply`
   until those books have marks": every admitted book already runs weekday
   epoch-0 marks, so read literally the gate is met. The real gate (in `market-sharded-learning.md`) is the near-miss
   watch, but it has no committed trigger.

## D. Areas for improvement (engineering)

1. **Flaky network test fails nightly CI.**
   `test_parked_source_hunter_pebb_l_aim_has_fetchable_ir` fetches a live IR
   PDF. It failed the 07:30 UTC nightly run and passed at 16:18 UTC; nightly
   also failed on 2026-11-24. Ops-monitor then raises "Recent workflow failure"
   for a third-party outage. Consider retry-on-network-error or a separate
   non-gating live job.
2. **Very large modules.** `research/filings.py` 13.6k lines;
   `tests/test_research_filings.py` 19.4k; `ops_monitor.py` 6.5k;
   `strategy_book_observe.py` 4.3k. Agents read these in pieces and edit by
   search, which raises merge-clash risk under the two-agent cap.
3. **`ops-monitor.md` is 112 KB** and is the required runbook home for every
   new component. It is too big for agents to read, so they Grep it.
   Per-instrument runbooks linked from a short index would keep the wiring
   rule without the token cost.
4. **Ruff was not clean on `main`:** one `UP035` in
   `lifecycle_exit_reason_backfill.py`. PR CI runs scoped ruff, so it
   slipped through. Fixed with this review.
5. **Broken links** in `horizon-scan.md` (3) and `market-sharded-learning.md`
   (1). Fixed with this review.

## Suggested order

1. Owner decisions: findings 1, 4, 5, 9 (each is one sentence).
2. One docs PR applying those answers to `AGENTS.md`,
   `data-pillar-priorities.md`, `PROJECT_OBJECTIVE.md`, the glossary
   ("live" senses, `now` status) and the section B rows.
3. Then the engineering items in section D, in the existing engineering queue.

## Re-run

```bash
python3 -c "import json;print(json.load(open('docs/data/library/equal_support_status.json'))['admitted'])"
python3 -c "import json;d=json.load(open('docs/data/strategy_book_observe.json'));print(d['counts'])"
python3 -c "import json;print(json.load(open('docs/data/library/policy.json'))['budget']['weekly_ops_cap_usd'])"
ftse-defer list
ruff check src tests
```
