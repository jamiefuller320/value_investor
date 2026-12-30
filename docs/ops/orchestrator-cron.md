# Scheduling policy — external cron + GitHub Actions

GitHub `schedule` triggers are **best-effort** and have dropped Sunday/weekday runs in
this repo. **Production schedules should use cron-job.org** (or equivalent) calling
`workflow_dispatch` via a PAT. Keep in-repo `schedule:` blocks only as optional
backups when the workflow has **same-day skip** (safe to double-fire).

Human-readable inventory also appears on the dashboard automation page
(`ftse-publish` → `automation.json`).

## Policy (default for new workflows)

| Question | Answer |
|----------|--------|
| Must this run on a calendar? | Add a **cron-job.org** HTTP job → `workflow_dispatch` |
| GitHub `schedule:` in YAML? | Optional backup only; document external cron as primary |
| Same workflow fired twice same day? | Add same-day skip (or orchestrator child skip) before relying on backup cron |
| Bundled jobs (Sunday screen + ladder)? | Prefer **one** orchestrator dispatch, not many crons |
| PR merge / push triggers? | No external cron needed |
| Low-stakes hourly polling? | GitHub schedule may suffice; add external cron if misses matter |

**PAT:** fine-grained, **Actions: Read and write** on this repo only. Store as
`WORKFLOW_DISPATCH_PAT` on the cron host and in Cursor Cloud secrets — never commit
it. Avoid using `GH_TOKEN` alone in Cursor; it may receive the `ghs_…` integration
token instead of your user PAT.

**Helper scripts:**

- `scripts/dispatch_orchestrator.sh` — Sunday / weekday paper / surplus suites
- `scripts/dispatch_github_workflow.sh` — any single workflow file
- `scripts/import_cron_jobs.py` — bulk import/update cron-job.org jobs via API
  (fail-fast on sustained 429; see [dashboard-bridge.md § cool-off](dashboard-bridge.md#cron-joborg-429-cool-off))
- `scripts/sync_euro_ingest_cron.py` — toggle euro_depth ingest + weekday ladder crons from completion gate

## Coverage matrix

| Workflow | Production trigger | External cron (cron-job.org) | GitHub `schedule` backup |
|----------|-------------------|------------------------------|---------------------------|
| `automation-orchestrator.yml` | External **primary** | Sun 06:20 `SUITE=sunday`; Mon–Fri **08:25 UTC** `SUITE=weekday_paper`; Mon–Fri **11:25 UTC** `SUITE=weekday_paper` (post-settle catch-up — GMT 08:25 is before London 09:15) | Sun 06/09/12, daily 05:30, weekdays **08:25 / 11:25** |
| `email-report.yml` | Via orchestrator | ↑ (orchestrator dispatches) | None (by design) |

Post-run review in the email bundle feeds Analysis tab themes; clearance policy:
[`post-run-improvement-clearance.md`](post-run-improvement-clearance.md).
| `library-grow.yml` | Via orchestrator | ↑ | None |
| `library-model-review.yml` | Via orchestrator | ↑ | None |
| `paper-auto.yml` | Via orchestrator weekdays | ↑ | None |
| `ingest-loop.yml` | External **primary** | Mon–Fri **07:05 + 10:05**; Sat **20:05 + 23:05** pre-Sunday deepen → batches (`max_targets=62`, `max_bodies=40`; Sat drain cap 6) | Mon–Fri 07:05 + 10:05; Sat 20:05 + 23:05 |
| `analysis-review.yml` | External **primary** | `35 10 * * 0` (± optional `35 12 * * 0`) → `analysis-review.yml` | Sun 10:35 |
| `paper-learning-review.yml` | External **primary** | `45 10 * * 0` → `paper-learning-review.yml` | Sun 10:45 |
| `learning-director-review.yml` | External **primary** | `55 10 * * 0` → `learning-director-review.yml` | Sun 10:55 |
| `ops-monitor.yml` | External **primary** | Early hub `30 2 * * *` + morning `45 7 * * *` + catch-up `15 13 * * *` → `ops-monitor.yml` | Daily 02:30 + 07:45 + 13:15 |
| `overnight-auto-review.yml` | External **primary** | Daily `45 2 * * *` → `overnight-auto-review.yml` (re-imported by `import-ingest-crons.yml` with `ops-monitor-early`) | Daily 02:45 (queues on `ftse-overnight-auto-review`) |
| `library-cold-dual-write.yml` | External **primary** | Daily `45 4 * * *` + catch-up `0,3,…,21:00` when incomplete → `library-cold-dual-write.yml`; GitHub backup `45 4` + `15 */3` with `backup_guard` | Daily 04:45 + 3h catch-up (:00 primary) |
| `strategy-book-forward.yml` | External **primary** | Mon–Fri `45 17 * * 1-5` (London / Europe close) + `30 21 * * 1-5` (US close) → `strategy-book-forward.yml` (re-imported by `import-ingest-crons.yml`) | Mon–Fri 17:45 + 21:30 (late GitHub runs are safe catch-ups) |
| `project-traffic.yml` | External **primary** | Weekdays `30 12 * * 1-5` + `30 17 * * 1-5` → `project-traffic.yml` | Weekdays 12:30 + 17:30 |
| `gha-secret-hygiene.yml` | External **primary** | `20 6 * * *` → `gha-secret-hygiene.yml` (skips if no merges / workflow touches in 36h) | Daily 06:20 |
| `ci-main-nightly.yml` | External **primary** | `30 7 * * *` → `ci-main-nightly.yml` | Daily 07:30 |
| `ci-data-invariants.yml` | External **primary** | `15 6 * * *` → `ci-data-invariants.yml` | Daily 06:15 |
| `data-backup.yml` | External **primary** | `30 12 * * 0` → `data-backup.yml` | Sun 12:30 (after email) |
| `engineering-queue.yml` | External **primary** | `15 * * * 1-5` → `engineering-queue.yml` (hourly :15 UTC) | Hourly weekdays (backup) |
| `dashboard-bridge.yml` | External **primary** | Every day every **10m** (`0/10/20/30/40/50` × all hours; `wdays` `[-1]`) → `dashboard-bridge.yml` | `*/10 * * * *` (backup; often drifts hours) |
| `universe-filing-archive-pack.yml` | External **primary** | Every day **22:00** (`wdays` `[-1]`) → cold-store archive pack inside the 21:00–05:00 quiet window | `0 22 * * *` (backup; drifted 3–9h, past the window) |
| `euro-ingest-loop.yml` | External **primary** | Mon–Sat **07:15 + 10:15**; daily **13:15 + 16:15** (Sunday morning skipped for quiet bundle) → sprint ≤4×/day × 24 | Same as external; `schedule` backups use `euro-ingest-loop-backup` + `backup_guard` (skip when cron-job.org primary covered). When dispatch turns sprint crons off, `schedule_promise` skips GitHub backups entirely |
| `library-ingest-sprint.yml` | External **primary** | Mon–Sat **07:45 + 10:45**; daily **13:45 + 16:45** (stream 1). Stays enabled when the seated backlog is empty so catalogue explore can take one name. | Same as external |
| `library-ingest-sprint-2.yml` | External **primary** | Mon–Sat **08:15 + 11:15**; daily **14:15 + 17:15** (stream 2). Stays enabled when the seated backlog is empty so catalogue explore can take one name. | Same as external |
| `library-ingest-maintenance.yml` | External **primary** | Mon–Sat **07:30 + 10:30**; daily **13:30 + 16:30** → FTSE-standard maintenance (`max_targets=62`) whenever `maintenance_markets` is nonempty (admitted / exhausted / parity). Stays on while euro is still in sprint. | Same as external |
| `automation-orchestrator.yml` (`ladder_only`) | External **primary** (sprint) | Mon–Fri **06:50** → `suite=ladder_only` (disabled when Phase 3 + parity idle) | No |
| `engineering-agent.yml` | Queue / manual | No | No |
| `ci.yml` / `pages.yml` | Push to `docs/**` on `main`; **also** `email-report.yml` dispatches after dashboard commit (`[skip ci]` blocks push-triggered Pages) | No | No |

**Slot-skip backups (ingest lanes).** `ingest-loop.yml`, the three library ingest
lanes and `universe-filing-archive-pack.yml` put `schedule` runs in a separate
`<group>-backup` concurrency group and start with a `backup_guard` job
(`scripts/schedule_backup_guard.js`). The guard skips the backup (run concludes
`success`, no work) when a `workflow_dispatch` run created from 15 minutes before
its cron slot onward concluded `success`, or when a primary run is still active. A
primary that failed or was cancelled does not suppress its backup. Before this, a backup
arriving 3–6 hours late sat in the primary's group and superseded the queued
primary (GitHub keeps one pending run per group): 37 runs lost that way in the
7 days to 2026-12-20. The heavy job carries a `<group>-work` group so a backup that
does run, because the primary missed, still waits for any primary run.

## One-time external cron setup

Two layers:

1. **Register on cron-job.org** — `PUT https://api.cron-job.org/jobs` (curl below or import script)
2. **What each job calls** — GitHub `workflow_dispatch` (curl in [Generic dispatch](#generic-dispatch-any-workflow))

### Register jobs on cron-job.org (curl)

`CRONJOB_API_KEY` from [cron-job.org](https://cron-job.org) → Settings → API.
`WORKFLOW_DISPATCH_PAT` is the fine-grained PAT with **Actions: Read and write** on this repo.

**Data backup** (Sunday 12:30 UTC):

```bash
export CRONJOB_API_KEY=…
export WORKFLOW_DISPATCH_PAT=…

curl -sS -X PUT 'https://api.cron-job.org/jobs' \
  -H "Authorization: Bearer $CRONJOB_API_KEY" \
  -H 'Content-Type: application/json' \
  -d '{
    "job": {
      "title": "FTSE data backup (Sunday)",
      "url": "https://api.github.com/repos/jamiefuller320/value_investor/actions/workflows/data-backup.yml/dispatches",
      "enabled": true,
      "saveResponses": true,
      "requestMethod": 1,
      "schedule": {
        "timezone": "UTC",
        "expiresAt": 0,
        "hours": [12],
        "minutes": [30],
        "mdays": [-1],
        "months": [-1],
        "wdays": [0]
      },
      "extendedData": {
        "headers": {
          "Accept": "application/vnd.github+json",
          "Authorization": "Bearer '"$WORKFLOW_DISPATCH_PAT"'"
        },
        "body": "{\"ref\":\"main\"}"
      }
    }
  }'
```

**Ops monitor** (daily 07:45 UTC) — same pattern; change `title`, `hours`/`minutes`/`wdays`, and workflow URL:

```bash
curl -sS -X PUT 'https://api.cron-job.org/jobs' \
  -H "Authorization: Bearer $CRONJOB_API_KEY" \
  -H 'Content-Type: application/json' \
  -d '{
    "job": {
      "title": "FTSE ops monitor (daily)",
      "url": "https://api.github.com/repos/jamiefuller320/value_investor/actions/workflows/ops-monitor.yml/dispatches",
      "enabled": true,
      "saveResponses": true,
      "requestMethod": 1,
      "schedule": {
        "timezone": "UTC",
        "expiresAt": 0,
        "hours": [7],
        "minutes": [45],
        "mdays": [-1],
        "months": [-1],
        "wdays": [-1]
      },
      "extendedData": {
        "headers": {
          "Accept": "application/vnd.github+json",
          "Authorization": "Bearer '"$WORKFLOW_DISPATCH_PAT"'"
        },
        "body": "{\"ref\":\"main\"}"
      }
    }
  }'
```

Schedule fields: `wdays` `0`=Sunday … `6`=Saturday, `[-1]`=every day; `hours`/`minutes` are UTC when `timezone` is `UTC`. `requestMethod` `1` = POST.

**Optional bulk import** (all six production jobs — idempotent by title):

```bash
CRONJOB_API_KEY=… WORKFLOW_DISPATCH_PAT=… ./scripts/import_cron_jobs.py --all
```

On sustained HTTP 429, the script aborts after ≤2 attempts (exit 3) — cool off hours;
do not parallel-retry ([dashboard-bridge.md](dashboard-bridge.md#cron-joborg-429-cool-off)).

Job keys: `orchestrator-sunday`, `orchestrator-weekday-paper`,
`orchestrator-weekday-paper-catchup`, `ingest-loop-morning`,
`ingest-loop-afternoon`, `ingest-loop-saturday-evening`, `ingest-loop-saturday-late`,
`analysis-review`, `paper-learning-review`, `learning-director-review`,
`ops-monitor`, `data-backup`,
`library-epoch0-weekday-asx|euro|us-edt|us-est`. Dry-run: `--dry-run --json`.
Epoch-0 slots are also upserted automatically on learning admit and on
`euro-ingest-dispatch --sync-cron` (see [`market-sharded-learning.md`](market-sharded-learning.md#weekday-epoch-0-local-open)).

Manual per-job dispatch examples (what cron-job.org calls) below.

### 1. Orchestrator — Sunday quiet bundle (06:20 UTC)

```bash
export WORKFLOW_DISPATCH_PAT=…
SUITE=sunday ./scripts/dispatch_orchestrator.sh
```

Optional Sunday catch-up: repeat at **09:20 UTC** (`SUITE=sunday` or `SUITE=catchup_today`).

### 2. Orchestrator — weekday paper (08:25 UTC Mon–Fri) and post-settle catch-up (11:25)

London settle is **09:15** local (75 min after 08:00 open). Primary dispatch must be
**≥08:25 UTC** so BST runs land after settle. In **GMT** (winter) 08:25 UTC is
**08:25 London, before settle**, so that pass records `gate.after_settle=false`
and does not trade. The **11:25 UTC** catch-up is the post-settle pass. cron-job.org
fires both (`orchestrator-weekday-paper` and `orchestrator-weekday-paper-catchup`).
The GitHub `25 11 * * 1-5` line is backup only and often starts hours late; a run
that begins after 13:00 UTC used to be labelled `surplus_check` and skipped paper.
Any later **weekday** orchestrator run, once London is past settle, now re-dispatches
paper-auto while the committed pass is still pre-settle. The orchestrator still
skips paper-auto once a post-settle `last_run.json` is committed.

A **Friday** miss cannot be filled on Saturday. `paper-auto` only acts on a London
weekday after settle (`is_after_open_settle` is false on Saturday), so a weekend
dispatch would write another non-trading snapshot and would not trade Friday's
session. Monday is a new session. Do not edit book state by hand to backfill it.

```bash
WORKFLOW_DISPATCH_PAT=… SUITE=weekday_paper ./scripts/dispatch_orchestrator.sh
```

`import-ingest-crons.yml` re-imports `orchestrator-weekday-paper-catchup` when
this schedule definition changes. To refresh one job by hand:

```bash
WORKFLOW_DISPATCH_PAT=… CRONJOB_API_KEY=… ./scripts/import_cron_jobs.py --job orchestrator-weekday-paper
WORKFLOW_DISPATCH_PAT=… CRONJOB_API_KEY=… ./scripts/import_cron_jobs.py --job orchestrator-weekday-paper-catchup
```

### 3. Ingest loop — weekday batches + Saturday pre-Sunday deepen

Schedules:

- **Mon–Fri 07:05 + 10:05 UTC** (`ingest-loop-morning` / `ingest-loop-afternoon`)
- **Sat 20:05 + 23:05 UTC** (`ingest-loop-saturday-evening` / `ingest-loop-saturday-late`)
  — thicken buy-tier bodies before Sunday email (see
  [`ingest-scan-then-target.md`](ingest-scan-then-target.md#saturday-pre-sunday-deepen))

Each dispatch uses learning-phase inputs (`max_targets=62`, `max_bodies=40`,
`max_runtime_seconds=3600`). Saturday jobs also pass `max_drain_generations=6`.
The workflow gate allows **up to eight successful runs per UTC day** (roots +
body-gap chains). Drain chains **do not** continue into Sunday ≥05:00 UTC.

Volume and budget context: [`market-scrutiny.md`](market-scrutiny.md).

```bash
WORKFLOW=ingest-loop.yml INPUTS_JSON='{"max_targets":"62","max_bodies":"40","max_runtime_seconds":"3600"}' WORKFLOW_DISPATCH_PAT=… ./scripts/dispatch_github_workflow.sh
```

Refresh external cron after merge:

```bash
WORKFLOW_DISPATCH_PAT=… CRONJOB_API_KEY=… ./scripts/import_cron_jobs.py \
  --job ingest-loop-morning --job ingest-loop-afternoon \
  --job ingest-loop-saturday-evening --job ingest-loop-saturday-late \
  --disable-legacy-ingest
```

<a id="saturday-pre-sunday-deepen"></a>

Disable legacy **“FTSE ingest loop (Mon/Wed/Fri*)”** jobs via `--disable-legacy-ingest`
(they double-fired with weekday crons).

Same-day gate — safe alongside GitHub schedules; skips only after the daily
success cap or while another run is active.

#### Why weekday + Saturday night for live FTSE ingest?

| Factor | Notes |
|--------|--------|
| **FTSE gap closure** | Weekday deepen against Sunday-refreshed `latest.json` |
| **Sunday email accuracy** | Saturday night drain thickens bodies so quiet-bundle report/send is not OCR-bound |
| **Screen cadence** | Sunday screen refreshes buy-tier; weekday + Saturday ingest deepens filings |
| **Cost** | Ingest-loop uses CH/RNS/API fetch — **not** `weekly_ops` Cursor spend |
| **Capacity** | Learning phase: ~full buy-tier deepen per batch (`max_targets=62`) + body-gap chain (see `market-scrutiny.md`); Saturday drain capped at 6 |

**Library euro/S&P deepen** is separate: Mon–Sat peak + daily off-peak (incl. Sunday
after the quiet bundle) — see `euro-ingest-loop.yml` / `library-ingest-sprint.yml` /
`library-ingest-maintenance.yml` and [`euro-depth-sprint.md`](euro-depth-sprint.md).
Ingest still does not burn `weekly_ops`.

The **10:05 UTC afternoon batch** continues coverage after the morning slot (~12
targets + 6 bootstrap seeds each; ~25 min budget per run). Ops monitor at
07:45 UTC still flags buy-tier ingest stalls and can micro-compile ingest tasks
on any weekday when zero-body counts stop improving.

### 4. Analysis review — Sunday after email bundle (~10:35 UTC)

Run **after** the Sunday screen commits `docs/data/` (email via orchestrator often
finishes 08:00–11:00 UTC). Schedule: `35 10 * * 0` (optional backup `35 12 * * 0`).

```bash
WORKFLOW=analysis-review.yml WORKFLOW_DISPATCH_PAT=… ./scripts/dispatch_github_workflow.sh
```

Requires `CURSOR_API_KEY` in GitHub repo secrets. Skips cleanly if inputs are thin.

### 4b. Learning Director — Sunday after paper-learning-review (~10:55 UTC)

Observe-only regime / convergence / vision synthesis. **Primary:** cron-job.org
`55 10 * * 0`. GitHub `schedule` is backup. Same-day skip if this workflow already
succeeded today. Do not fold into the 06:20 quiet bundle — the director reads
today's analysis-review and paper-learning artifacts.

```bash
WORKFLOW=learning-director-review.yml WORKFLOW_DISPATCH_PAT=… ./scripts/dispatch_github_workflow.sh
```

Requires `CURSOR_API_KEY` in GitHub repo secrets. Skips if `review_policy.json`
disables it or inputs are thin.

### 5. Ops monitor — daily health + email (~07:45 UTC)

Runs after Mon/Wed/Fri ingest loop and before weekday paper orchestrator (~08:20).
Schedule: `45 7 * * *`.

```bash
WORKFLOW=ops-monitor.yml WORKFLOW_DISPATCH_PAT=… ./scripts/dispatch_github_workflow.sh
```

Sends SMTP summary only when unfixed warn/fail remain after heal/re-verify and
are not deferred for later-day catch-up (13:15). Same-day skip only after a run
that finalized email (not `email_deferred`).

### 6. Data backup — Sunday tier-1 snapshot (~12:30 UTC)

After the Sunday email bundle commits `docs/data/`. Schedule: `30 12 * * 0`.

```bash
WORKFLOW=data-backup.yml WORKFLOW_DISPATCH_PAT=… ./scripts/dispatch_github_workflow.sh
```

Creates `output/backups/ftse-tier1-*.tar.gz` and `ftse-code-*.tar.gz` as GitHub
Actions artifacts (90-day retention). Optional `BACKUP_S3_URI` + AWS secrets for
off-repo copy. See [`data-backup.md`](data-backup.md).

### Generic dispatch (any workflow)

```bash
WORKFLOW=ingest-loop.yml INPUTS_JSON='{"max_targets":"62","max_bodies":"40"}' WORKFLOW_DISPATCH_PAT=… ./scripts/dispatch_github_workflow.sh
# with inputs:
WORKFLOW=ingest-loop.yml INPUTS_JSON='{"force":"true","max_targets":"62","max_bodies":"40","max_runtime_seconds":"3600"}' WORKFLOW_DISPATCH_PAT=… ./scripts/dispatch_github_workflow.sh
```

Equivalent curl:

```bash
curl -sS -X POST \
  -H "Accept: application/vnd.github+json" \
  -H "Authorization: Bearer $WORKFLOW_DISPATCH_PAT" \
  https://api.github.com/repos/jamiefuller320/value_investor/actions/workflows/WORKFLOW.yml/dispatches \
  -d '{"ref":"main"}'
```

### `repository_dispatch` alternative (orchestrator only)

```bash
MODE=repository_dispatch SUITE=sunday WORKFLOW_DISPATCH_PAT=… ./scripts/dispatch_orchestrator.sh
```

Payload type must be `automation-orchestrator`.

## Orchestrator behaviour (in-repo)

| Layer | Behaviour |
|-------|-----------|
| Primary schedules | Sun 06:17, daily surplus 05:30, weekdays **08:25** UTC |
| Catch-up schedules | Sun 09:17 + 12:17; weekdays **11:25** UTC |
| Duplicate-run gate | Skip a new orchestrator run when another is `in_progress`/`queued`/`waiting` (unless `force=true`) |
| Same-day skip | Catch-up does **not** re-run children that already **succeeded or are active** today (`busyToday`). **paper-auto** is special: a pre-settle success (`last_run.gate.after_settle=false`) does **not** block a post-settle re-dispatch. On a London weekday after settle, a pre-settle commit also re-dispatches paper-auto from a `surplus_check` run (a drifted 11:25 backup). |
| Manual / API | `workflow_dispatch` and `repository_dispatch` (`automation-orchestrator`) |

Force a full re-run: Actions UI → Orchestrator → `force=true`, or `FORCE=true` with the script above.

## Checklist — adding a new scheduled workflow

1. Implement `workflow_dispatch` (required) and optional `schedule:` backup.
2. Add **same-day skip** if duplicate runs are wasteful or unsafe.
3. Document the cron-job.org expression in this file + workflow ops doc.
4. Add `scripts/dispatch_github_workflow.sh` example or orchestrator child dispatch.
5. Update `automation_status.py` `WORKFLOW_SCHEDULES` cadence string.
6. Test once via cron-job.org; confirm `workflow_dispatch` run in Actions.

## Mid-week analysis refresh (after engineering merges)

When the weekday engineering queue has drained and merged code should appear on the
dashboard **Analysis** tab before the next Sunday screen, use
[accelerated-review-cycle.md](accelerated-review-cycle.md) (`SUITE=email_only` +
`FORCE=true`). First planned use: after the next baseline Sunday cycle (week of
2026-08-03).

## Verify after a quiet Sunday

```bash
gh run list --workflow=automation-orchestrator.yml --limit 5
gh run list --workflow=email-report.yml --limit 3
gh run list --workflow=analysis-review.yml --limit 3
gh run list --workflow=ops-monitor.yml --limit 3
gh run list --workflow=data-backup.yml --limit 3
gh run list --workflow=ingest-loop.yml --limit 3
```

Expect successful runs without manual **Run workflow** clicks.

## Failure emails that are not regressions

Red runs caused by `startup_failure`, runner queue timeouts, or superseded PR CI are documented in [github-actions-flakes.md](github-actions-flakes.md).
