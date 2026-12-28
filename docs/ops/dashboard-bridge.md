# Dashboard bridge — static Pages ↔ git Actions

GitHub Pages cannot run Python or hold repo secrets. This bridge uses a **single Supabase project** as the control plane for all dashboard buttons that need to trigger git-side work.

## Architecture

```mermaid
flowchart LR
  A[Static dashboard] -->|insert command row + broadcast ping| B[Supabase ftse-dashboard]
  B -->|poll every 10m via cron-job.org| C[dashboard-bridge.yml]
  C -->|repository_dispatch| D[Target workflows]
  D -->|commit JSON + broadcast artifact-updated| B
  B -->|realtime| A
```

| Piece | Role |
|-------|------|
| `docs/data/dashboard_config.json` | Public anon URL/key + channel name (`enabled: true` when live) |
| `docs/dashboard_bridge.js` | Browser client — insert command, subscribe, listen for artifact updates |
| `dashboard_commands` table | Durable queue of page → git requests |
| Realtime channel `ftse-dashboard` | Fast ping (`command`) + completion notify (`artifact-updated`) |
| `ftse-dashboard-bridge process-pending` | Worker — polls table, dispatches GitHub `repository_dispatch` |
| Target workflows | `progress-report.yml`, `engineering-queue.yml`, `ops-monitor.yml`, `dashboard-bridge.yml` (`refresh-queue-ui`), `lifecycle-experiment-ack.yml`, `lifecycle-experiment-start.yml`, `human-task-ack.yml`, `daily-focus-ack.yml`, `daily-discuss.yml`, `post-sale-review-ack.yml` (`post-sale-review-ack` / `post-sale-review-comment`), `entry-blind-review-ack.yml` (`entry-blind-review-ack` / comment / duplicate) |

**Yes — one Supabase channel/table can cover all page→git actions.** Add new actions by extending `SUPPORTED_ACTIONS` in `dashboard_bridge.py` and wiring a workflow handler.

## Schedule (primary vs backup)

| Trigger | Role | Cadence |
|---------|------|---------|
| **cron-job.org** (`dashboard-bridge`) | **Primary** | Every day, every 10 minutes (`minutes` 0/10/20/30/40/50 UTC; `wdays` `[-1]`) |
| GitHub `schedule` `*/10 * * * *` | Backup only | Same cadence; Actions often drifts **hours** (observed 2–5h) |
| `workflow_dispatch` | On-demand drain | Actions → **Dashboard bridge worker** → Run workflow |

Register / re-import:

```bash
WORKFLOW_DISPATCH_PAT=… CRONJOB_API_KEY=… ./scripts/import_cron_jobs.py --job dashboard-bridge
```

Committed jobIds live in `docs/ops/cron_job_org_job_ids.json` (loaded as `KNOWN_JOB_IDS` in `scripts/import_cron_jobs.py`). A single-job re-import PATCHes by id and **skips** `GET /jobs` when every selected key is mapped. When ingest sync or import must call `GET /jobs`, matching titles from the response are merged into that JSON (pending keys first) and committed with the ingest artifact push or import `gha_commit_cron_import_state.sh` step so the next run can skip the list. If a cron-job.org job is deleted/recreated, fix the JSON manually or re-harvest from a successful GET/import log.

### cron-job.org 429 cool-off

cron-job.org often returns a **bare 429** (empty body, no `Retry-After`) under account burst. The old import path retried `GET /jobs` up to 10× with 60s→900s backoff and burned the account for hours; sibling GHA / agent retries compounded it.

**Rule:** if you see HTTP 429 from cron-job.org — **stop**. Cool off for hours (or overnight). One shot afterward. Do **not** re-dispatch `import-ingest-crons.yml`, parallel-retry `import_cron_jobs.py`, or stack sibling agents against the API.

**Daily quota:** cron-job.org allows **100 API requests per day** by default ([REST API limits](https://docs.cron-job.org/rest-api.html)). Until 2026-11-10 the `--sync-cron` step after every library-maintenance, euro-ingest and sprint-2 run made one `GET /jobs` plus nine euro-toggle PATCHes and another `GET /jobs` plus a PATCH per epoch-0 slot, whether or not anything changed. That is about 15 requests a run, so the quota was gone early each day and `import-ingest-crons.yml` (which adds the strategy-book forward slots) kept hitting 429. Now `refresh_euro_ingest_dispatch` uses committed jobIds (skip `GET /jobs` when every euro/epoch-0 key is mapped), `sync_euro_ingest_cron_jobs` PATCHes only when `enabled` differs from last-applied state in `docs/ops/cron_job_import_state.json`, and epoch-0 ensure only creates missing slots (`update_existing=False`). On HTTP 429 the sync steps log a warning and return `rate_limited` without failing the ingest workflow. Each run logs `cron-job.org API calls this run: N (daily total M)`; ops-monitor reports the committed daily total under **cron-job.org quota**. Schedule changes still reach existing slots through `import-ingest-crons.yml`, which runs when those modules change. If the list call fails, the epoch-0 step skips that run rather than listing again.

**Merge import call budget (N156, Dec 2026):** push-triggered `import-ingest-crons.yml` re-imports ~35 ingest/strategy/ops slots. Committed jobIds (`docs/ops/cron_job_org_job_ids.json`) let the importer **skip `GET /jobs`** when every selected key is mapped. Payload fingerprints in `docs/ops/cron_job_import_state.json` record the **last payload successfully applied** on cron-job.org (SHA-256 with a stable PAT placeholder); only `import-ingest-crons` updates that file, after each 2xx PATCH/PUT, via `gha_commit_cron_import_state.sh` (`[skip ci]`, merge-union push retry). Do **not** regenerate fingerprints by hand (`compute_cron_import_state.py` prints intended hashes for debug only). When mapped jobIds and last-applied hashes match the intended spec, **no PATCH**; when a schedule or dispatch body changes, expect **one PATCH per changed job** (and a follow-up state commit). With an empty or stale state file, the next import PATCHes anything the live remote still lacks (including URL repoints that never landed after a 429). `GET /jobs` list responses do **not** include ``extendedData`` (only ``GET /jobs/{id}`` does — see [cron-job.org REST API](https://docs.cron-job.org/rest-api.html)), so the importer does not treat list rows as a dispatch-body match; we do not add per-job detail GETs. Skips on cadence-only merges rely on **last-applied fingerprints**, not live-list comparison. Fingerprints flush to disk after each successful PATCH/PUT; a mid-run 429 still commits partial progress via the workflow’s always-on state commit step. Any selected key in `pending_keys` (or missing from `job_ids`) forces **one** `GET /jobs` for that run. Legacy ingest disable is **not** on every push — use `workflow_dispatch` with **disable_legacy_ingest** for a one-shot cleanup. The script logs `cron-job.org API calls this run: N` on stderr. Ops-monitor warns when `pending_keys` is non-empty (`check_cron_job_org_import_job_id_gaps`).

`import_cron_jobs.py` aborts after at most **two** consecutive 429s (exit code **3**) with an operator cool-off message. `import-ingest-crons.yml` surfaces that as a workflow error and does not loop.

`process-pending` is safe to double-fire (empty queue → no-op). Ops-monitor flags the workflow stale if no successful run within **1 hour** on any day (`MONITORED_WORKFLOWS.dashboard_bridge`).

The Acknowledge / Start UI waits up to ~12 minutes for the command row to reach
terminal `done` / `failed` (including time spent in `processing`). Use **Run
workflow** to drain immediately when needed.

### Ack / discuss landing (batch + deferred done)

GitHub concurrency **cancels previously pending** runs in a group even when
`cancel-in-progress: false` (only the in-progress run is protected). Bursting one
`repository_dispatch` per click therefore drops most acks.

For `human-task-ack`, `daily-focus-ack`, `daily-discuss`, `post-sale-review-ack`,
`post-sale-review-comment`, and `entry-blind-review-*` acks, `process-pending`:

1. **Batches** all pending rows of that action into **one** dispatch
   (`client_payload.commands[]`).
2. Marks those rows `processing` (not `done`) after dispatch.
3. The target workflow applies every item, commits with
   `scripts/gha_commit_artifacts.sh` (L348 push retry), then
   `ftse-dashboard-bridge complete-commands --status done|failed`.

False-done (bridge marking success before git lands) is intentionally avoided for
these three actions. Other actions still mark `done` on dispatch.

**Human-task Acknowledge** is optimistic in the dashboard: on click (before
the Supabase insert), the card moves to the acked/bottom bucket and the button
disables via a session overlay on `mergeHumanTaskAcksIntoBoard`. Soft reloads
re-apply that overlay until git `human_task_acks.json` catches up. Durable ack
still lands through the bridge worker. Lifecycle Acknowledge / Start still wait
on `done` before treating the action as recorded. Hard-refresh clears a stale
optimistic overlay if a burst failed before this batching fix.

## Lifecycle Start / Acknowledge dedupe

Catalog **factor chips** (e.g. `add_cadence`, `entry_kind_tag`) are separate learning questions that can share one **experiment id** (`entry_dca_overlay`). Start and Acknowledge authorize by experiment, not factor.

Within one `process-pending` batch the bridge:

1. Dispatches the first `lifecycle-experiment-ack` / `lifecycle-experiment-start` per `action:experiment_id`.
2. Marks later same-experiment rows `done` with `Skipped duplicate … (same experiment)` — no second `repository_dispatch`.

Without Start dedupe, two pending Starts for the same overlay would both dispatch; the second `lifecycle-experiment-start` run used to fail with “already started for this finding”. The start helper is now **idempotent**: a second Start returns `ok` + `already_started` and refreshes the board, so the dashboard shows a calm “Already started …” status instead of a red bridge failure. The Lifecycle card also labels the button **Started** (disabled) when `execute_started` is true.

Ack and Start remain independent actions (both may dispatch for the same experiment).

## Supabase setup

### 1. Table

```sql
create table public.dashboard_commands (
  id uuid primary key default gen_random_uuid(),
  action text not null,
  payload jsonb not null default '{}'::jsonb,
  status text not null default 'pending'
    check (status in ('pending', 'processing', 'done', 'failed')),
  message text,
  github_run_url text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

alter table public.dashboard_commands enable row level security;

create policy "anon insert commands"
  on public.dashboard_commands for insert to anon
  with check (true);

create policy "anon read commands"
  on public.dashboard_commands for select to anon
  using (true);

-- Enable realtime
alter publication supabase_realtime add table public.dashboard_commands;
```

Tighten RLS in production (rate limits, signed tokens) if the project is public.

### 2. Realtime channel

Use broadcast channel name **`ftse-dashboard`** (matches `dashboard_config.json`).

### 3. GitHub secrets

| Secret | Purpose |
|--------|---------|
| `SUPABASE_URL` | Project URL |
| `SUPABASE_SERVICE_ROLE_KEY` | Worker poll + broadcast |
| `WORKFLOW_DISPATCH_PAT` | Dispatch `repository_dispatch` events |

### 4. Enable the dashboard

Edit `docs/data/dashboard_config.json`:

```json
{
  "schema_version": 1,
  "enabled": true,
  "supabase_url": "https://YOUR_PROJECT.supabase.co",
  "supabase_anon_key": "eyJ…",
  "commands_table": "dashboard_commands",
  "channel": "ftse-dashboard"
}
```

Commit and wait for Pages deploy. **Generate fresh report** then uses the bridge instead of a browser PAT.

## Supported commands

| Action | GitHub event | Workflow |
|--------|--------------|----------|
| `progress-report` | `progress-report` | `progress-report.yml` |
| `engineering-queue` | `engineering-queue` | `engineering-queue.yml` |
| `ops-monitor` | `ops-monitor` | `ops-monitor.yml` |
| `refresh-queue-ui` | `refresh-queue-ui` | `dashboard-bridge.yml` |
| `lifecycle-experiment-ack` | `lifecycle-experiment-ack` | `lifecycle-experiment-ack.yml` |
| `lifecycle-experiment-start` | `lifecycle-experiment-start` | `lifecycle-experiment-start.yml` |
| `human-task-ack` | `human-task-ack` | `human-task-ack.yml` |
| `daily-focus-ack` | `daily-focus-ack` | `daily-focus-ack.yml` |
| `daily-discuss` | `daily-discuss` | `daily-discuss.yml` |

Daily hub Accept on focus lines uses `daily-focus-ack`; Accept on human-task
rows reuses `human-task-ack`. Discuss queues `docs/data/daily_discuss_inbox.json`
for Project chat pickup (`discuss daily recommendation \`rec-…\``). See
[`ops-monitor.md`](ops-monitor.md#daily-hub).

## Queue health monitor

`docs/data/queue_health.json` is refreshed whenever:

- `ftse-engineering refresh-queue-ui` runs
- `ftse-ops-monitor run` completes
- `ftse-dashboard-bridge refresh-queue-health`

The Automation tab shows **merge lane** (auto-merge idle/running) and **agent/hunter lane** (dispatch idle/blocked/running) plus ops monitor dispatch signal.

Also embeds **N200 / N201 / N206 / N210 pipeline health** (`n200_pipeline_health`, `n201_pipeline_health`, `n206_pipeline_health`, `n210_pipeline_health`: phase floor, volume gate, observe-store freshness; N210 also open vs completed + walker-active) — mechanism / lever quality only, not alpha / capital-ready / assessment primary. See [n200-tech-timing-observe.md](n200-tech-timing-observe.md), [n201-value-mom-observe.md](n201-value-mom-observe.md), [n206-plain-ey-observe.md](n206-plain-ey-observe.md), [n210-ai-judgment-observe.md](n210-ai-judgment-observe.md).

## Local dev

```bash
ftse-dashboard-serve
# open http://127.0.0.1:8765/ — Generate uses POST /api/progress-report (no Supabase needed)
```

## Fallback

If Supabase is disabled, the progress report button falls back to a fine-grained PAT stored in browser localStorage (legacy). Prefer the bridge for shared devices.

See deferred **L240** — this bridge implements the recommended relay pattern.

## Related

- [`orchestrator-cron.md`](orchestrator-cron.md) — external cron policy
- [`position-lifecycle.md`](position-lifecycle.md) — Acknowledge / Start human gate
- [`progress-report.md`](progress-report.md) — report contents
- [`engineering-sync.md`](engineering-sync.md) — queue processor
- [`ops-monitor.md`](ops-monitor.md) — daily health checks (includes bridge freshness)
