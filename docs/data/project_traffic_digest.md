# Project traffic — end-of-day digest

Generated: `2026-12-07T07:53:28.752195+00:00`
Trajectory: **on_track**
Dispatch pause: **inactive** (stuck PRs: 0)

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
- [ok] Queue health overall=blocked; headline=Traffic pause — 0 stuck PR(s). project traffic pause (automation_waste) — automation waste hold; clear reburn / parked tasks before new PR generation _(source: docs/data/queue_health.json)_
- [ok] Ops monitor overall=fail at 2026-12-07T02:32:57.362202+00:00 _(source: docs/data/ops_status.json)_
- [ok] Traffic pause_active=False; stuck_pr_count=0 _(source: docs/data/engineering_tasks.json#traffic_control)_

## Traffic actions
- `stop_automation_waste` — cleared automation-waste hold — no remediable signal (applied)
- `resume_dispatch` — resumed — no stuck monitored PRs and idle window elapsed (applied)

## Merges today (monitor independent verify)
- `human`/human PR #1547 `eng-20261206-01` — Harden RNS body pipeline: classify headlines (Full Year / Half Year / Trading Update), resolve Investegate/LSE direct URLs, reject Google News wrappers, and bac
- `human`/human PR #1544 `eng-20261206-03` — fcf: Implement FCF basis reconciliation overlay: when filing-aligned FCF diverges materially from screen TTM, cap FCF Yield / dividend-family passes and set adj

## PR fix occasions — common failure reasons
- Occasion count: 450
- `validate failed` — 12×
- `PR mergeable=CONFLICTING against main` — 7×
- `validate check failed` — 7×
- `merge_conflict:dirty` — 6×
- `PR mergeable=CONFLICTING / mergeStateStatus=DIRTY against main` — 5×
- `validate job failed` — 3×
- `deferred-ideas.json conflict after L516 merge` — 3×
- `merge conflict with main` — 3×

## Ops-monitor email handoff
- Email subject: `FTSE Ops Monitor — FAIL`
- Findings: 18 (open=18, resolved=0)
- [open] WARN Ingest loop hit runtime cutoff — planned: `human_triage` (Surface in PM digest for human / eng follow-up)
- [open] WARN New buy-tier not yet usable — planned: `human_triage` (Surface in PM digest for human / eng follow-up)
- [open] WARN FTSE decision-input utilization gap — planned: `human_triage` (Surface in PM digest for human / eng follow-up)
- [open] WARN Price-only excess misstates track performance — planned: `human_triage` (Surface in PM digest for human / eng follow-up)
- [open] WARN Longer holds beat live exit buffer in replay — planned: `human_triage` (Surface in PM digest for human / eng follow-up)
- [open] WARN Annual EPS missing on latest fiscal year (holdings / buy tier) — planned: `human_triage` (Surface in PM digest for human / eng follow-up)
- [open] WARN Source hosts blocking cloud fetches — planned: `human_triage` (Surface in PM digest for human / eng follow-up)
- [open] WARN Sector headwind gate coverage gap — planned: `human_triage` (Surface in PM digest for human / eng follow-up)
- [open] WARN Memo model comparison failed — planned: `human_triage` (Surface in PM digest for human / eng follow-up)
- [open] WARN Grok-4.7 memo model comparison failed — planned: `human_triage` (Surface in PM digest for human / eng follow-up)
- [open] WARN Two-lot retention beats full exit in replay — planned: `human_triage` (Surface in PM digest for human / eng follow-up)
- [open] WARN SEC filed FCF diverges from Yahoo basis on US buy-tier — planned: `human_triage` (Surface in PM digest for human / eng follow-up)

## Merge authority
- Status: **scoped_auto_merge**
- Traffic controller does not merge. Scoped auto-merge may merge ci_fix, ingest_narrow / scoring_narrow (independent deterministic verify), and parked_hunter PRs. EOD lists today's merges for monitoring.

Regenerate: `ftse-project-traffic run --write-digest`
