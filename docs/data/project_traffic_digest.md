# Project traffic — end-of-day digest

Generated: `2026-12-21T23:52:46.674678+00:00`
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
- [ok] Ops monitor overall=fail at 2026-12-21T07:48:20.745869+00:00 _(source: docs/data/ops_status.json)_
- [ok] Traffic pause_active=False; stuck_pr_count=0 _(source: docs/data/engineering_tasks.json#traffic_control)_

## Traffic actions
- _(none)_

## Merges today (monitor independent verify)
- `scoring_narrow`/verified PR #1679 `eng-20261221-02` — Sector override map for plantation/agriculture and commodity issuers so peer-relative consumer/defensive screens are not applied (AEP.L pattern)
- `ingest_narrow`/verified PR #1680 `eng-20261221-01` — Companies House accounts pipeline: document-api URL → PDF download → OCR/text extract → `filings/bodies/` with retry metrics when body count stays zero
- `data_self_heal`/verified PR #1677 `eng-20261221-06` — Finding family acfd1b53a24c7d44: Strategy book regime-wait shadow missing
- `data_self_heal`/verified PR #1672 `eng-20261221-12` — Finding family 3914be657a107a3a: Recent workflow failure: Trading 212 catalogue refresh
- `human`/human PR #1671 `eng-20261221-14` — Hunt fetchable IR source for parked tsx60 leftover MRU.TO
- `human`/human PR #1668 `eng-20261221-09` — Workflow overdue: CI committed data invariants
- `data_self_heal`/verified PR #1669 `eng-20261221-07` — Finding family 7ab91c91d4840e7a: Orphaned pr_open engineering tasks
- `data_self_heal`/verified PR #1667 `eng-20261221-08` — Finding family b1066e93dab98831: Workflow overdue: Euro library ingest loop
- `human`/human PR #1665 `eng-20261221-10` — Data pillar: raise complete names - signal-day memo not ready by the fill (round 1)
- `data_self_heal`/verified PR #1666 `eng-20261221-11` — Finding family 050eff914ba08e5a: Recent workflow failure: FTSE Library Ladder
- `data_self_heal`/verified PR #1663 `eng-20261221-13` — Finding family f397032b6830cec4: Workflow overdue: Trading 212 catalogue refresh
- `data_self_heal`/verified PR #1656 `eng-20261219-10` — Finding family 5fb2c7a3f7da0571: FTSE decision-input utilization gap
- `human`/human PR #1660 `eng-20261220-05` — Close committed↔index↔overlay verdict drift: index AMC.L, resolve 2 `wired_missing_committed_verdicts`, and align `research_index_count` with `live_committed.co

## PR fix occasions — common failure reasons
- Occasion count: 500
- `validate failed` — 12×
- `validate check failed` — 7×
- `merge_conflict:dirty` — 6×
- `PR mergeable=CONFLICTING / mergeStateStatus=DIRTY against main` — 4×
- `PR mergeable=CONFLICTING against main` — 3×
- `validate job failed` — 3×
- `deferred-ideas.json conflict after L516 merge` — 3×
- `merge conflict with main` — 3×

## Merge authority
- Status: **scoped_auto_merge**
- Traffic controller does not merge. Scoped auto-merge may merge ci_fix, ingest_narrow / scoring_narrow (independent deterministic verify), and parked_hunter PRs. EOD lists today's merges for monitoring.

Regenerate: `ftse-project-traffic run --write-digest`
