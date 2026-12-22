# Project traffic — end-of-day digest

Generated: `2026-12-22T17:39:48.816970+00:00`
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
- [ok] Ops monitor overall=warn at 2026-12-22T07:48:36.711775+00:00 _(source: docs/data/ops_status.json)_
- [ok] Traffic pause_active=False; stuck_pr_count=0 _(source: docs/data/engineering_tasks.json#traffic_control)_

## Traffic actions
- _(none)_

## Merges today (monitor independent verify)
- `ingest_narrow`/verified PR #1701 `eng-20261222-04` — Reconcile the 2 `wired_missing_committed_verdicts` against committed overlay index
- `human`/human PR #1700 `eng-20261222-03` — Sync `operating_cashflow` (and related cash-flow fields) from `financials_annual.json` / Yahoo into `CompanyMetrics` when fetch returns `None`
- `human`/human PR #1698 `eng-20261222-02` — Sector override map for plantation/agriculture issuers (AEP.L) away from Consumer Defensive peers
- `human`/human PR #1699 `eng-20261222-01` — Pipeline rule: when `indexed_without_body` > 0 on buy-tier tickers, auto-queue CH PDF + Investegate HTML/PDF extract (pattern from AEP.L/ITV.L backlog samples)
- `supervised`/human PR #1694 `eng-20261222-11` — Root cause 72fdf11e504e5ab3: Sector headwind gate price chart coverage gap
- `data_self_heal`/verified PR #1693 `eng-20261222-12` — Root cause c8ccffa441ac04ff: Gate fields missing on newly reported fiscal year (holdings / buy tier)
- `data_self_heal`/verified PR #1689 `eng-20261222-06` — Finding family ec5ef90c826457a0: Data pillar stalled name trace
- `data_self_heal`/verified PR #1685 `eng-20261222-07` — Finding family a53db6458ccfa100: Recent workflow failure: Memo model comparison
- `data_self_heal`/verified PR #1684 `eng-20261222-08` — Finding family fbde8d7756d7d265: Workflow overdue: Memo model comparison
- `scoring_narrow`/verified PR #1683 `eng-20261221-05` — healthcare: Healthcare + negative-FCF overlay rule (cap adjusted signal at neutral/caution when trailing FCF < 0 and Piotroski ≤ 4) [2/2]
- `scoring_narrow`/verified PR #1681 `eng-20261221-04` — fcf: Healthcare + negative-FCF overlay rule (cap adjusted signal at neutral/caution when trailing FCF < 0 and Piotroski ≤ 4) [1/2]
- `ingest_narrow`/verified PR #1682 `eng-20261221-03` — Populate missing cash-flow fields in `CompanyMetrics` from Yahoo (or filing-aligned annual JSON) when OCF present in `financials_annual.json` but fetch returns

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
