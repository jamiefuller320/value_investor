# Project traffic — end-of-day digest

Generated: `2026-12-30T16:28:34.945319+00:00`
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
- [ok] Queue health overall=active; headline=Agent lane active. _(source: docs/data/queue_health.json)_
- [ok] Ops monitor overall=fail at 2026-12-30T13:18:33.222222+00:00 _(source: docs/data/ops_status.json)_
- [ok] Traffic pause_active=False; stuck_pr_count=0 _(source: docs/data/engineering_tasks.json#traffic_control)_

## Traffic actions
- _(none)_

## Merges today (monitor independent verify)
- `ingest_narrow`/verified PR #1824 `eng-20261230-05` — Close stubborn ingest gaps for HLN.L (chain 2/3: 0/0 bodies, run igc-20261230-01)
- `ingest_narrow`/verified PR #1823 `eng-20261230-04` — Close stubborn ingest gaps for BARC.L (chain 1/3: 0/0 bodies, run igc-20261230-01)
- `data_self_heal`/verified PR #1821 `eng-20261230-03` — Finding family 9a35e3633b34cb6f: Catalogue handoff deepen no-progress
- `data_self_heal`/verified PR #1820 `eng-20261230-01` — Finding family f9f4e6d1d9416aa7: Strategy book slot-ranking bench stale
- `data_self_heal`/verified PR #1819 `eng-20261229-03` — Finding family 6b6e419465941688: Strategy book memo-ranking memo pass cut short
- `data_self_heal`/verified PR #1818 `eng-20261229-09` — Finding family 7440e074b2d9fd6d: cron-job.org quota
- `data_self_heal`/verified PR #1810 `eng-20261229-06` — Finding family afa8f40f7e8d96df: Automation scheduling needs attention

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
- Email subject: `FTSE Ops Monitor — FAIL`
- Findings: 14 (open=14, resolved=0)
- [open] WARN Catalogue handoff deepen no-progress — planned: `human_triage` (Surface in PM digest for human / eng follow-up)
- [open] WARN Annual income gaps for operating-decline (P1) — planned: `human_triage` (Surface in PM digest for human / eng follow-up)
- [open] WARN Library sector earnings_growth gaps (P1) — planned: `human_triage` (Surface in PM digest for human / eng follow-up)
- [open] WARN Source hosts blocking cloud fetches — planned: `human_triage` (Surface in PM digest for human / eng follow-up)
- [open] WARN IR allowlist sources unreachable — planned: `human_triage` (Surface in PM digest for human / eng follow-up)
- [open] WARN Sector headwind gate price chart coverage gap — planned: `human_triage` (Surface in PM digest for human / eng follow-up)
- [open] WARN Strategy book memo-ranking memo pass cut short — planned: `human_triage` (Surface in PM digest for human / eng follow-up)
- [open] WARN Memo cited sources not reproducible from git — planned: `human_triage` (Surface in PM digest for human / eng follow-up)
- [open] WARN GHA failure needs Daily-hub triage — planned: `cancel_recovered_workflow_failure` (PM v1: cancel open workflow_failure eng tasks when the workflow has succeeded after the minting failure; else rerun/dispatch / eng draft; no recovered workflow_failure rows to cancel — keep rerun/eng path)
- [open] WARN Data self-heal needs a human — planned: `human_triage` (Surface in PM digest for human / eng follow-up)
- [open] WARN Recent workflow failure: FTSE Library Ladder — planned: `cancel_recovered_workflow_failure` (PM v1: cancel open workflow_failure eng tasks when the workflow has succeeded after the minting failure; else rerun/dispatch / eng draft; no recovered workflow_failure rows to cancel — keep rerun/eng path)
- [open] WARN Parked engineering tasks need manual review — planned: `human_triage` (Surface in PM digest for human / eng follow-up)

## Merge authority
- Status: **scoped_auto_merge**
- Traffic controller does not merge. Scoped auto-merge may merge ci_fix, ingest_narrow / scoring_narrow (independent deterministic verify), and parked_hunter PRs. EOD lists today's merges for monitoring.

Regenerate: `ftse-project-traffic run --write-digest`
