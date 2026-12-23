# Overnight auto-review {#overnight-auto-review}

Scheduled pass **before ~04:00 Europe/London** that collates overnight GitHub Actions
activity and open ops-monitor warnings into one **morning digest** on the Daily hub.
Rectification authority is phased in via separate PRs; **PR1 is observe-only**.

Owner decisions (2026-12-23): `allow_meta_narrow_fix=true`, **2** auto-merges/night (PR3),
**02:45 UTC** schedule (PR4), one `live_network` nightly rerun then hub (PR2), push-race → T0
(PR2), **Daily hub only** (no email), strategy proposals **Discuss-only**.

## Window

| Field | Value |
|-------|--------|
| Start | **18:00** operator local date (`Europe/London`) on the previous calendar evening |
| End | Instant the overnight pass runs |
| Stores | `docs/data/overnight_gha_snapshot.json`, `docs/data/morning_digest.json` |

## Trigger (build phases)

| Phase | Trigger |
|-------|---------|
| PR1 | End of every `run_ops_monitor` (same as ops-monitor cron today) |
| PR4 | Dedicated **02:45 UTC** cron-job.org + workflow backup |

## Full automation wiring

| Requirement | Implementation |
|-------------|----------------|
| Scheduled | `run_ops_monitor` → `run_overnight_auto_review` (PR4 adds 02:45 job) |
| Persisted finding | **Overnight auto-review** in `docs/data/ops_status.json` |
| Runbook | This doc (linked from [ops-monitor.md](ops-monitor.md)) |
| Daily hub | `morning_digest.json` → Status strip **Overnight** row in `daily_hub_attention` |

Lane: **observe-only** in PR1 (`mode=observe_only`). `auto_fixable=false` on the finding.

## Classifier

`src/value_investor/overnight_auto_review.py`:

- Lists `main` workflow runs in the window (GitHub API when `GITHUB_TOKEN` present).
- Assigns **lane** via `workflow_lane()` (`data` / `strategy` / `meta`).
- Labels **suggested_tier** T0–T3 using `choose_playbook`, `classify_workflow_failure`, and
  ci-main-nightly pytest heuristics — **no actions** until PR2–PR3.

## Non-goals

- No email digest (owner decision).
- No live capital, strategy gate edits, sealed book changes, or `decision-review --apply`.
- No parallel task queue beyond existing engineering / self-heal paths.

## CLI

Overnight refresh is invoked from ops-monitor only. For local drill-down:

```bash
python3 -c "
from pathlib import Path
from value_investor.overnight_auto_review import run_overnight_auto_review
run_overnight_auto_review(data_dir=Path('docs/data'), apply_actions=False)
"
```