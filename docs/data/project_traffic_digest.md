# Project traffic — end-of-day digest

Generated: `2026-12-26T18:22:21.218319+00:00`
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
- [ok] Queue health overall=blocked; headline=2 open task(s) blocked by file clash or policy — parallel cap reached — 3 pr_open, 0 agent run(s) (max_parallel=2) _(source: docs/data/queue_health.json)_
- [ok] Ops monitor overall=fail at 2026-12-26T13:18:19.725000+00:00 _(source: docs/data/ops_status.json)_
- [ok] Traffic pause_active=False; stuck_pr_count=0 _(source: docs/data/engineering_tasks.json#traffic_control)_

## Traffic actions
- _(none)_

## Merges today (monitor independent verify)
- `data_self_heal`/verified PR #1757 `eng-20261226-01` — Finding family 88469199871c41df: Recent workflow failure: FTSE Ingest Loop
- `data_self_heal`/verified PR #1756 `eng-20261226-08` — Data self-heal cb955d5180da924f: universe-filing-archive-pack.yml
- `data_self_heal`/verified PR #1755 `eng-20261226-07` — Finding family 1c855b1331d7883f: Recent workflow failure: Universe filing archive pack
- `human`/human PR #1745 `eng-20261226-03` — Overnight auto-review
- `data_self_heal`/verified PR #1747 `eng-20261226-05` — Data self-heal 488ce35999851f6c: universe-filing-archive-pack.yml
- `data_self_heal`/verified PR #1746 `eng-20261226-04` — Finding family e18a564f8c5d2b8c: Engineering agent sync failures

## PR fix occasions — common failure reasons
- Occasion count: 500
- `validate failed` — 12×
- `validate check failed` — 6×
- `merge_conflict:dirty` — 6×
- `validate job failed` — 3×
- `deferred-ideas.json conflict after L516 merge` — 3×
- `merge conflict with main` — 3×
- `Ruff F841 unused dismissable in market_warning_triage.propose_triage` — 2×
- `CI validate failed` — 2×

## Ops-monitor email handoff
- Email subject: `FTSE Ops Monitor — WARN`
- Findings: 5 (open=5, resolved=0)
- [open] WARN Source hosts blocking cloud fetches — planned: `human_triage` (Surface in PM digest for human / eng follow-up)
- [open] WARN Sector headwind gate price chart coverage gap — planned: `human_triage` (Surface in PM digest for human / eng follow-up)
- [open] WARN GHA failure needs Daily-hub triage — planned: `cancel_recovered_workflow_failure` (PM v1: cancel open workflow_failure eng tasks when the workflow has succeeded after the minting failure; else rerun/dispatch / eng draft; no recovered workflow_failure rows to cancel — keep rerun/eng path)
- [open] WARN Recent workflow failure: Universe filing archive pack — planned: `cancel_recovered_workflow_failure` (PM v1: cancel open workflow_failure eng tasks when the workflow has succeeded after the minting failure; else rerun/dispatch / eng draft; no recovered workflow_failure rows to cancel — keep rerun/eng path)
- [open] WARN Parked engineering tasks need manual review — planned: `human_triage` (Surface in PM digest for human / eng follow-up)

## Merge authority
- Status: **scoped_auto_merge**
- Traffic controller does not merge. Scoped auto-merge may merge ci_fix, ingest_narrow / scoring_narrow (independent deterministic verify), and parked_hunter PRs. EOD lists today's merges for monitoring.

Regenerate: `ftse-project-traffic run --write-digest`
