# Complete-names scoreboard and improvement loop

The Data pillar's monitoring and continuous-improvement machinery. The
objective it measures, and the definition of a complete name, are in
[`PROJECT_OBJECTIVE.md`](../PROJECT_OBJECTIVE.md#data-pillar).

Code: `src/value_investor/complete_names.py`. Store:
`docs/data/complete_names.json` (committed by ops-monitor through
`GHA_COMMIT_OPTIONAL`).

## What runs and when

| Step | When | Writes |
|---|---|---|
| `check_complete_names` | Every ops-monitor run, after the decision-input, decline, sector, memo-job and strategy-book checks it reads | The store, plus findings in `docs/data/ops_status.json` |
| `check_complete_names_p1_ingest_pins` | Every ops-monitor run, after `check_complete_names` | `docs/data/complete_names_p1_ingest_pins.json` and the **Data pillar P1 complete-names ingest pins** finding in `docs/data/ops_status.json` (pins prepended on library ingest and gap-closure paths) |
| `check_complete_names_stalled_trace` | Every ops-monitor run, after P1 ingest pins | `docs/data/complete_names_stalled_trace.json` and the **Data pillar stalled name trace** finding in `docs/data/ops_status.json` |
| `draft_complete_names_improvement_task` | The ops-monitor apply pass only (`run_ops_monitor` with fixes and task drafting on), after the ops task drafts | The store's `improvement` block (`active` is a list of up to `IMPROVEMENT_MAX_CONCURRENT_TASKS` slots) and, when due, rows in `docs/data/engineering_tasks.json`. Non-overlapping `allowed_paths` only; trace `loop_hint_target_ids` reorder stalled picks (owner, 2026-12-21) |

Neither step fetches, rememos, ingests or edits a gate. The engineering queue
dispatches a drafted task through its normal rules: priority, path clash with
in-flight PRs, the traffic pause and the ad-hoc spend checkpoint.

## What the store holds

- `today`: in-scope names, complete names and share, names newly complete and
  dropped since the prior day, the count and example names for each input
  gap, and complete names that also have a memo under 21 days old.
- `speed`: 7-day newly complete, dropped and net, newly complete per measured
  day, and the median days from a name entering scope to being complete over
  28 days. Names first seen on the scoreboard's first day have no known entry
  date and are left out of the median.
- `quality.accuracy`: screen free cash flow against the filing figure on rows
  that carry both, and strategy-book episodes missing provenance. These are
  cross-source signals, not checked defects.
- `quality.differentiation`: sector verdicts from the earnings fallback or the
  regional pool, and decline verdicts with no evaluable interim period.
- `memo_delivery`: primary fills against `memo_not_ready` and `memo_blocked`
  over the last 28 days.
- `ingest_schedule`: per ingest workflow over the last 7 days, from GitHub
  Actions run history: runs, runner hours, runs lost (failed, cancelled, timed
  out), scheduled starts more than 60 minutes after their cron slot, and the
  median schedule delay. **`lost`** excludes dispatch-coalesce cancellations
  on serial ingest lanes and cancelled runs that see a **successful replacement**
  in the same workflow within 24 hours (preemptible archive dispatches,
  concurrency-group supersede). Those land in `superseded_cancellations` instead.
  Totals, `issues_7d` (lost plus late) and runner hours per newly complete name.
  Marked unavailable when the history could not be fetched (no token, or a local
  `--refresh`). Triage playbook: [`ingest-schedule-lost-triage.md`](ingest-schedule-lost-triage.md).
- `cold_store`: the archive's last run, the buy-tier entry miss rate, the last
  S3 restore and upload, and pack retention. Each apply run's written (ISO week unit, ticker) pairs go into a
  ledger; a pair written again by a later run was not kept. `retained` is
  false when at least half the compared pairs in 28 days were rewrites. Only
  the last pack run before each ops-monitor run is seen.
- `targets`: every target with a count of at least 3, ranked completeness,
  then memo delivery, then the ingest schedule, then differentiation, with
  the count 7 days ago and whether it is stalled.
- `history`: one entry per day, kept 400 days. A rerun on the same day
  replaces that day's entry and still compares with the prior day.
- `rows`: one row per in-scope name with its gaps and flags.
- `catalogue`: the Trading 212 catalogue buy tier on its own line. Scope is
  `buy` and `strong_buy` handoffs that are not set aside. It records scope,
  complete, complete share, newly complete that day (null on the first day),
  and gap counts for the same inputs as the book. It is not added to
  `today.scope` or `today.complete`, and it is not an improvement-loop target.
  The info finding names this line in the same sentence block as the book.
  Catalogue price charts live in `docs/data/catalogue_charts` and are refreshed
  by the weekday strategy-book close job, 40 names a day, after that job's own
  budget is clear. A screen row older than 14 days stays a gap until the
  rolling re-screen that follows the home-listing work; this scoreboard does
  not rewrite those screen dates.

An input is usable when:

| Input | Usable |
|---|---|
| Screen row | A `signal` on a screen run at most 14 days old |
| Decline verdict | `clear` or `declining` |
| Sector verdict | `sound` or `headwind` |
| Price chart | At least 30 sessions, last close at most 5 days old |
| Filing bodies, FCF basis, research overlay | The inventory bind is true |
| Bind inventory row | The name has a row in the FTSE or library decision-input inventory (open positions outside the buy tier may not) |

## Runner hours per complete name

Daily efficiency metric in `runner_hours_per_complete_name` (also an ops-monitor finding).
Runbook thresholds and the improvement loop use the **fresh** series as the steadier
trend line.

| Field | Meaning |
|---|---|
| `runner_hours_7d` | Wall time on all six ingest/archive workflows (7d). |
| `runner_hours_7d_in_scope_ingest` | Same total minus `universe-filing-archive-pack.yml`. |
| `by_workflow` | Per-workflow runs, runner hours, lost/late counts, and `runner_hours_share_7d`. |
| `fresh_complete_7d` | Names that became complete for the **first time** in the rolling 7d window. |
| `repair_complete_7d` | Names that were complete before, **regressed** (dropped), then became complete again in the window. |
| `runner_hours_per_fresh_complete_7d` | In-scope ingest hours ÷ `fresh_complete_7d` when the count is at least 5. |
| `runner_hours_per_repair_complete_7d` | In-scope ingest hours ÷ `repair_complete_7d` when the count is at least 5. |
| `runner_hours_per_fresh_complete_28d` | In-scope ingest hours (28d window from Actions history) ÷ sum of daily `fresh_complete` over 28d when fresh ≥10 and at least 7 measured days. |
| `runner_hours_per_repair_complete_28d` | Same numerator ÷ sum of daily `repair_complete` over 28d (same denominator rules). |
| `trend_vs_28d_baseline` | `improving`, `flat`, or `worsening`: 7d fresh ratio vs the 28d baseline (±25%). |
| `fresh_efficiency_regression_streak` | Consecutive days the 7d fresh ratio was ≥25% above the 28d baseline. |
| `sustained_regression` | Streak ≥3 — the improvement loop may draft the **ingest schedule** target even when `issues_7d` is low. |

`speed` also carries `fresh_complete_7d` and `repair_complete_7d`. Each `history[]`
row stores the daily fresh/repair counts, the rolled-up 7d ratios, and the rolling
28d fresh/repair totals and ratios as of that day. Catalogue buy-tier names are not
in the denominators.

## Findings

All `auto_fixable=false`.

| Title | Severity | When |
|---|---|---|
| **Data pillar complete names** | info | Every run: complete names, day and 7-day speed, top gaps, memo delivery, differentiation, accuracy, ingest schedule, cold store, and the active improvement task |
| **Data pillar runner hours per complete name** | info / warn | Every run: 7d runner hours (total and in-scope ingest), fresh vs repair complete counts, hours per fresh and per repair, per-workflow breakdown. **Warn** when fresh hours/name ≥15 or rises ≥25% vs 7 days ago (needs ≥5 fresh completes). `auto_fixable=false` |
| **Data pillar fresh ingest efficiency trend** | info / warn | Every run: 7d fresh hours/name vs the **28d baseline**, direction, regression streak, and whether sustained regression (≥3 days ≥25% above baseline) is steering the loop toward the ingest schedule. **Warn** on regression or sustained regression. `auto_fixable=false` |
| **Data pillar complete names falling** | warn | Complete names more than 5% below 7 days ago. Check which input store went stale before queuing work |
| **Data pillar improvement target needs owner decision** | warn | A target did not move after two engineering rounds |
| **Data pillar cold store not retaining packs** | warn | The archive's S3 restore or upload failed on its last run, or at least half the packs compared in 28 days were rewrites of packs an earlier run wrote. Hold stage-ladder widening until it clears |
| **Data pillar complete names scoreboard failed** | warn | The store could not be built |
| **Data pillar stalled name trace** | warn | Up to three incomplete in-scope names traced end-to-end per day (P1 serve order, rotation skips an unchanged re-pick). Records every blocking input per name in `docs/data/complete_names_stalled_trace.json`. `auto_fixable=false`; never changes gates or drafts engineering |

## Stalled name trace (observe-only)

Code: `src/value_investor/complete_names_stalled_trace.py`. Store:
`docs/data/complete_names_stalled_trace.json`.

Each ops-monitor run traces up to **`STALLED_TRACE_NAMES_PER_DAY` (3)** incomplete
names:

1. **Sort** by P1 serve tier (open holdings → signal-day → feeders/rest), then
   multi-gap count descending, then days incomplete descending, then key.
2. **Rotate** from the prior day's last trace: skip the same key while its gap
   fingerprint is unchanged; pick the next names up to the daily limit.
3. **Trace** every input the book checks (inventory bind, screen row, decline and
   sector verdicts, price chart, filing bodies, FCF basis, research overlay,
   memo recency on the bind row). Each input records `usable`, `blocking`, the
   exact step, and the source store or field. `blockers` lists every gap on the
   name in book check order (not only the primary).
4. **Loop hints:** `loop_hint_target_ids` collects every distinct blocker from
   the day's traces. `draft_complete_names_improvement_task` prefers those
   targets when ranking stalled gaps (still in P1 serve order). The trace never
   opens an engineering task on its own.

## The improvement loop

1. **Pick.** With fewer than `IMPROVEMENT_MAX_CONCURRENT_TASKS` (**2**, owner
   2026-12-21) active slots, take stalled targets in rank order that are not
   escalated and do not **overlap** another active task's `allowed_paths`: sort
   by the target's best (lowest) **P1 serve tier** across its gap rows —
   strategy-book open holdings, then signal-day names (`signal_day` events in the
   memo window), then feeders and the rest — then the kind order (completeness →
   memo delivery → ingest schedule → differentiation), then global gap count
   descending, with trace `loop_hint_target_ids` ahead among equals. A target whose
   count is already below 7 days ago is left alone. Nothing is drafted until the
   store has 7 days of history.
2. **Draft.** Queue up to two non-overlapping tasks (`coverage`, `complete_names`,
   priority score 60, titled `Data pillar: raise complete names - <target>
   (round N)`. It carries the count, example names, a per-market breakdown,
   the lever for that input, and an allowlist of the files that produce it.
   Every task states that it may add or correct inputs only, with no change to
   gate thresholds, verdict rules, memo age limits or registration parameters.
3. **Wait.** Each slot waits independently while its task is open or has a PR
   open. Post-merge **measure** windows (step 4) do not count toward the two
   concurrent slots, so another stalled target may still draft. A second
   non-overlapping stalled target may draft while the first waits on CI.
4. **Measure.** Per slot: once the task is merged, cancelled, parked or failed,
   compare that target's count with its count at draft. A fall of at least a
   quarter logs `improved` immediately (**fast path**); otherwise wait 7 days and
   measure again (never skip the wait when the gap has not fallen enough).
5. **Retry or escalate.** Per slot: otherwise a second round is drafted when the
   slot frees. After two rounds without effect that target is escalated and the
   loop moves on.
   An escalation clears by itself if the target later falls by a quarter.

The `improvement.log` in the store records every draft, outcome, escalation,
and each merged `ingest_gap_closure` / `ingest_trial` engineering task (affected
ticker gaps before/after at merge time and 7-day net complete for that market
slice from committed history). History snapshots include per-market complete
counts for that slice metric.

Daily `check_complete_names` rebuilds the store; `engineering_tasks.mark_task_status`
appends gap-closure merge rows when those tasks merge.

### The ingest schedule target

`ingest_schedule` counts runs (lost plus late scheduled starts over 7 days),
not names. When **fresh ingest efficiency** regresses ≥25% above its 28-day
baseline for three consecutive days, the loop treats the schedule as stalled
and may draft this target ahead of completeness gaps (still inputs and timing
only). Its task may edit the ingest workflows' cron slots and timeouts,
the cron-job.org import, the euro cron sync and the cascade scheduler and
budget, and reports runner hours per newly complete name before and after. It
must keep the owner's P2 cascade order, FTSE-volume maintenance for every
admitted slice, the cold-store quiet window and single archive run, and the
no-fourth-stream rule, and re-import cron-job.org once after merge (429
cool-off). On a day the run history was not fetched the target has no count:
it is not ranked, an active schedule task waits rather than being measured,
and an escalation on it is not cleared.

### The cold store

The cold store is not a loop target. Packs are kept between runs in S3
(owner, 2026-12-09); the section reports the last restore and upload from
`docs/data/universe_filing_archive_persistence.json`. The warn finding fires
when that restore or upload failed, or when later runs rewrite earlier packs,
and goes to the owner (human task `adhoc-cold-store-retention`). The entry miss rate is reported for trend; it is the outcome the cold
store exists to lower.

## Owner actions

An escalated target appears in the warn finding and on the human tasks
checklist (`adhoc-data-pillar-escalated-target`). Decide one of: accept the gap,
fund or approve a new input source, or ask Strategy for a rule change at the
version review. To return a target to the loop:

```bash
python -m value_investor.complete_names --clear-escalation <target>
```

Drill-down without ops-monitor:

```bash
python -m value_investor.complete_names            # read the committed store
python -m value_investor.complete_names --refresh  # rebuild it from today's stores
```

## Limits

- Accuracy has no automatic target. The free-cash-flow disagreement count says
  two sources differ, not which one is wrong; the overlay already handles the
  difference. A checked-defect audit is queued as a deferred idea.
- Memo freshness on names that are not signalling is not counted against Data
  (the strategy book's memo is delivered on demand); memo delivery is.
- Engineering runs spend from the ad-hoc pool through the existing
  engineering agent. The loop adds at most `IMPROVEMENT_MAX_CONCURRENT_TASKS`
  non-overlapping tasks at a time (owner, 2026-12-21).
- The schedule measure is losses and drift, not yield per slot. Ingest stores
  do not yet record names improved per run for every lane, so runner hours per
  newly complete name is reported across all lanes together.
