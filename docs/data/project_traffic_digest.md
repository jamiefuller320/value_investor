# Project traffic — end-of-day digest

Generated: `2026-11-30T12:03:55.917741+00:00`
Trajectory: **blocked_by_pr_queue**
Dispatch pause: **active** (stuck PRs: 0)

## Achieved (grounded)
- Infrastructure and offline library are ahead of schedule; the primary AI learning track is running but not yet beating the market.
- FTSE 350 live screen and published dashboard are operational.
- Offline library: 21 graduated markets (focus: euro_depth).
- Ops automation in place: daily monitor, tier-1 backup, external cron scheduling.
- Engineering queue: 0 open, 96 merged supervised tasks.

## Gaps / watch
- Primary AI track still below ^FTSE after costs (-36.4% excess; history still thin).
- Published screen bundle dated 2026-09-27 — confirm Sunday refresh.

## Checkpoint probe
- Grounded rows: 11; ungrounded: 0
- [ok] Stage 0 (UK quant core): complete _(source: docs/data/project_progress.json)_
- [ok] Stage 1 (Decision-review learning): in_progress _(source: docs/data/project_progress.json)_
- [ok] Stage 2b (Primary learning track): in_progress _(source: docs/data/project_progress.json)_
- [ok] Stage 3 (Library-ready global data): complete _(source: docs/data/project_progress.json)_
- [ok] Stage 4 (Controlled universe expansion): not_started _(source: docs/data/project_progress.json)_
- [ok] Stage 5 (Self-improving automation): not_started _(source: docs/data/project_progress.json)_
- [ok] Progress report present (generated_at=2026-09-30T20:08:50+00:00) _(source: docs/data/progress_report.json)_
- [ok] So-what / human_gate keys present: ['counts', 'generated_at', 'high_severity', 'high_severity_groups', 'human_gate_groups', 'human_gates_preview', 'learning_path_gap_groups'] _(source: docs/data/progress_report.json)_
- [ok] Queue health overall=idle; headline=Queue and hunter idle. _(source: docs/data/queue_health.json)_
- [ok] Ops monitor overall=fail at 2026-11-30T07:47:21.332279+00:00 _(source: docs/data/ops_status.json)_
- [ok] Traffic pause_active=True; stuck_pr_count=0 _(source: docs/data/engineering_tasks.json#traffic_control)_

## Traffic actions
- `stop_automation_waste` — signals=1; parked=eng-20261130-01; pause=True (applied)
- `pause_dispatch` — paused — 0 stuck PR(s); reasons=['automation_waste'] (applied)

## Merges today (monitor independent verify)
- `scoring_narrow`/verified PR #1512 `eng-20261129-04` — dividend: Enforce filing-aligned FCF as primary input for FCF Yield, dividend cover, and adjusted-signal caps when screen TTM diverges beyond threshold (MEGP.L,
- `human`/human PR #1510 `eng-20261129-06` — Close committed↔index↔overlay wiring gaps (`index_missing_committed_verdicts`, `wired_missing_committed_verdicts`, starting with DOCS.L committed_not_indexed)
- `ingest_narrow`/verified PR #1508 `eng-20261129-05` — Reconcile dedupe “fresh_memo” skips with filing body freshness: set `rememo_eligible` when `indexed_without_body` > 0 or ingest updates bodies after last memo v
- `human`/human PR #1507 `eng-20261129-02` — Wire `operating_cashflow` (and related cash-flow fields) from `financials_annual.json`/Yahoo into `CompanyMetrics` before Piotroski and quality models run

## PR fix occasions — common failure reasons
- Occasion count: 427
- `validate failed` — 12×
- `PR mergeable=CONFLICTING against main` — 7×
- `validate check failed` — 7×
- `merge_conflict:dirty` — 6×
- `PR mergeable=CONFLICTING / mergeStateStatus=DIRTY against main` — 5×
- `validate job failed` — 3×
- `deferred-ideas.json conflict after L516 merge` — 3×
- `merge conflict with main` — 3×

## Ops-monitor email handoff
- Email subject: `FTSE Ops Monitor — WARN`
- Findings: 19 (open=19, resolved=0)
- [open] WARN Ingest loop hit runtime cutoff — planned: `human_triage` (Surface in PM digest for human / eng follow-up)
- [open] WARN New buy-tier not yet usable — planned: `human_triage` (Surface in PM digest for human / eng follow-up)
- [open] WARN FTSE decision-input utilization gap — planned: `human_triage` (Surface in PM digest for human / eng follow-up)
- [open] WARN Price-only excess misstates track performance — planned: `human_triage` (Surface in PM digest for human / eng follow-up)
- [open] WARN Longer holds beat live exit buffer in replay — planned: `human_triage` (Surface in PM digest for human / eng follow-up)
- [open] WARN Sector headwind gate coverage gap — planned: `human_triage` (Surface in PM digest for human / eng follow-up)
- [open] WARN Memo model comparison failed — planned: `human_triage` (Surface in PM digest for human / eng follow-up)
- [open] WARN Strategy book demo reconciliation mismatch — planned: `human_triage` (Surface in PM digest for human / eng follow-up)
- [open] WARN Strategy book demo FX order rejected — planned: `human_triage` (Surface in PM digest for human / eng follow-up)
- [open] WARN Two-lot retention beats full exit in replay — planned: `human_triage` (Surface in PM digest for human / eng follow-up)
- [open] WARN SEC filed FCF diverges from Yahoo basis on US buy-tier — planned: `human_triage` (Surface in PM digest for human / eng follow-up)
- [open] WARN SEC filing_aligned twin would change reconcile_fcf policy on US buy-tier — planned: `human_triage` (Surface in PM digest for human / eng follow-up)

## Merge authority
- Status: **scoped_auto_merge**
- Traffic controller does not merge. Scoped auto-merge may merge ci_fix, ingest_narrow / scoring_narrow (independent deterministic verify), and parked_hunter PRs. EOD lists today's merges for monitoring.

Regenerate: `ftse-project-traffic run --write-digest`
