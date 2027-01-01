# Project traffic — end-of-day digest

Generated: `2027-01-01T23:00:18.440198+00:00`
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
- [ok] Ops monitor overall=warn at 2027-01-01T21:02:14.959903+00:00 _(source: docs/data/ops_status.json)_
- [ok] Traffic pause_active=False; stuck_pr_count=0 _(source: docs/data/engineering_tasks.json#traffic_control)_

## Traffic actions
- `remediate_queue_merge_sync` — detected merge sync lag for 1 task(s): eng-20270101-05 (not applied)
- `remediate_queue_merge_sync` — PM remediated queue merge sync: fixed=['eng-20270101-05']; remaining=['none'] (applied)

## Merges today (monitor independent verify)
- `data_self_heal`/verified PR #1844 `eng-20270101-05` — Root cause 6b6e419465941688: Strategy book memo-ranking memo pass cut short
- `data_self_heal`/verified PR #1842 `eng-20270101-08` — Root cause 04d8be864de3299d: Data pillar runner hours per complete name
- `data_self_heal`/verified PR #1839 `eng-20270101-06` — Root cause 106863a1d493d9f9: Annual income gaps for operating-decline (P1)
- `human`/human PR #1838 `eng-20270101-02` — Close stubborn ingest gaps for BARC.L (chain 1/3: 0/0 bodies, run igc-20270101-01)
- `data_self_heal`/verified PR #1837 `eng-20261231-20` — Finding family 04d8be864de3299d: Data pillar runner hours per complete name
- `data_self_heal`/verified PR #1836 `eng-20261231-21` — Finding family 7afaab6495bfe4ab: Library sector earnings_growth gaps (P1)
- `data_self_heal`/verified PR #1835 `eng-20270101-01` — Finding family 2cf58483b046652e: Memo cited sources not reproducible from git
- `data_self_heal`/verified PR #1834 `eng-20261231-04` — Finding family 9a35e3633b34cb6f: Catalogue handoff deepen no-progress

## PR fix occasions — common failure reasons
- Occasion count: 501
- `validate failed` — 12×
- `validate check failed` — 6×
- `merge_conflict:dirty` — 6×
- `validate job failed` — 3×
- `deferred-ideas.json conflict after L516 merge` — 3×
- `merge conflict with main` — 3×
- `Ruff F841 unused dismissable in market_warning_triage.propose_triage` — 2×
- `CI validate failed` — 2×

## Merge authority
- Status: **scoped_auto_merge**
- Traffic controller does not merge. Scoped auto-merge may merge ci_fix, ingest_narrow / scoring_narrow (independent deterministic verify), and parked_hunter PRs. EOD lists today's merges for monitoring.

Regenerate: `ftse-project-traffic run --write-digest`
