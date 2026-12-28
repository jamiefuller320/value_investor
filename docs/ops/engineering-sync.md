# Engineering queue synchronisation

Detects and repairs desync between the engineering queue processor and the
supervised engineering agent.

**Post-run “persistent weaknesses” vs this queue:** Analysis tab themes are not
open tasks. Intensive clearance uses this queue (Lane B) plus ingest (Lane A) per
[`post-run-improvement-clearance.md`](post-run-improvement-clearance.md).

**`status=parked` ≠ deferred queue:** Eng `parked` means **attention-blocked**
(preflight clash, workflow permission, CI-red, reburn, unfixable PR, …) and needs
triage / unpark or cancel. Wanted-but-not-now product ideas use `ftse-defer` **open**
rows (queued behind P1/P2) — do not call those “parked.” Keep the eng status key;
see [`priority-queue-wording.md`](priority-queue-wording.md).

## Problem this solves

When `engineering-queue.yml` dispatches `engineering-agent.yml` with a concrete
`task_id`, the agent used to run `ftse-engineering compile` unconditionally.
Weekday compiles can mint fresh task ids from stale `output/` artifacts while
dropping still-open tasks from an older run stamp. The agent then failed with
*No open engineering tasks* even though the queue looked healthy.

## Protections

| Layer | Behaviour |
|-------|-----------|
| **Merge guard** | `_merge_task_rows` preserves all `open` tasks, not only terminal/`pr_open` rows |
| **Agent workflow** | Skips compile when `task_id` is provided; resolves stale ids via `resolve_dispatch_task_id` |
| **Parallel dispatch** | `max_parallel_engineering_agents` (default 2) with **clash-aware** selection — walks priority order, skips tasks blocked by allowlist overlap, open-PR file overlap, shared mutable files (`engineering_tasks.json`, `deferred-ideas.json`, `deferred-review.md`, `policy.json`, … — see `SHARED_MUTABLE_FILES` in `engineering_preflight.py`), or optional `git merge-tree` conflicts; non-competing tasks **overtake** blocked higher-priority work; after the first pick, prefers a complementary `area` (e.g. scoring next to ingest) among still-eligible tasks |
| **Preflight before PR** | `engineering-agent.yml` runs `ftse-engineering preflight` (path guard, ruff, JSON sanity, clash scan) after push and before `gh pr create`; failures park the task (`parked_policy=preflight_clash`) and **commit the park to `main`** via `scripts/gha_commit_engineering_park.sh` so hourly queue cannot rediscover a still-open task |
| **So-what batching** | `so_what_closure` groups `auto_queue` findings by `(area, kind)` so shared scoring plumbing is one PR, not one per ticker |
| **Spend commit** | `scripts/gha_commit_engineering_spend.sh` rebases onto `origin/main`, re-records spend, and retries the push. Exhausted retries are `continue-on-error` so a raced `policy.json` push cannot block the draft PR |
| **Queue recovery** | Hourly `recover-queue` marks tasks **merged** when GitHub shows a merged PR for their branch (before orphan `pr_open` reset); tier-1 **housekeep** on parked tasks (policy `engineering.queue_recovery`) runs before `queue_clearing` re-eval |
| **Ops monitor** | Daily `check_engineering_sync()`; reconciles queue and can dispatch `engineering-queue.yml` |
| **Dashboard UI** | `ftse-engineering refresh-queue-ui --open-prs-json …` on task status changes → `automation.json` + `latest.json` with `dispatch_eligible`, `blocked_by`, `effective_dispatch_rank`, and `clash_summary` |

## CLI / module

```python
from value_investor.engineering_sync import (
    audit_compile_drop_risk,
    resolve_dispatch_task_id,
    run_engineering_sync,
)
```

`audit_compile_drop_risk()` returns open task ids that would disappear if compile
ran against present `output/post_run_review.md` artifacts.

**Idle compile backstop** — when the queue is idle (`open_count=0`, `pr_open_count=0`)
but `latest.json` still has post-run plan lines with no open engineering match,
`ftse-engineering try-idle-compile-backstop --apply` refreshes
`output/post_run_review.md` from `latest.json` when the screen bundle is newer,
checks compile drop-risk, and compiles **post-run plan + gap-fill refetch only**
(no suggestion backlog). Ops monitor runs this on `--apply`; `engineering-queue.yml`
uses the same path instead of unconditional compile. It does **not** reopen merged
tasks — use `email_only` for a fresh post-run when Analysis outruns the queue.

**Compile-cap / role-coherence drain** — Sunday compile keeps at most `max_tasks`
(default 8). Role coherence flags the remainder as
`compile_cap_truncated_candidates`. When the **priority** engineering queue is empty
(only background sources such as `parked_source_hunter` / `compile_cap_drain` may
be open), `ftse-engineering try-compile-cap-drain --apply` queues leftover
candidates (score floor 25, above parked hunter at 12) up to **2** open drain
tasks so idle parallel agent slots are used. Near-duplicate suggestion titles are
coalesced before queueing. After narrow-scope, drain tasks set `auto_merge` when
the allowlist fits the CI-fix path cap; they are also independently verifiable
as merge class `compile_cap_drain` (any area). After a drain PR merges, the next
hourly queue run / auto-merge handoff advances the backlog. Parked-hunter compile
**defers** while this drain still has work so live-path suggestion backlog
outranks offline leftover hunts. `engineering-queue.yml` runs drain before
`parked-hunter-compile`.

**Upstream narrow scope** — ingest/scoring candidates are split into first-principle
sibling tasks with tightened concrete `allowed_paths` when compound titles map to
known topics (multi-topic unions over the path cap split **per topic**). If a
*single* objective still cannot fit the ≤8 path cap (no topic map, or one topic
alone is over), the task stamps `narrow_cohesion_bypass` (wider allowlist sandbox).
Scoped auto-merge still keys off the **actual PR diff**. See
[`project-traffic.md`](project-traffic.md#upstream-drafting-first-principle-builds).

Sunday `compile` uses a **14-day** lookback on `research_model_suggestions.json`
and skips rows that fuzzy-match **merged/parked** engineering task titles.

`ftse-engineering compile-cap-audit` reports `max_tasks` truncation (post-run
plan items beyond cap vs gap-fill/suggestion backlog).

`ftse-engineering record-spend` re-applies the ad-hoc increment on the current
`policy.json` (used by the agent spend-commit retry so a raced push does not
overwrite concurrent policy edits).

`run_engineering_sync(apply=True)` runs safe queue recovery only — it never
rewrites task payloads or deletes tasks. Recovery order:

1. **Mark merged** — `pr_open` / wrongly-reset `open` tasks whose engineering PR merged on GitHub
2. **Restamp pr_open** — `open` tasks whose canonical eng branch already has an open GitHub PR (stamp lag after orphan-reconcile races; also heals in `try-auto-merge`)
3. **Reconcile orphans** — reset `pr_open` only when no open PR exists after augmenting the open-PR snapshot with live lookups for in-flight branches
4. Retry failed tasks / park CI-blocked `pr_open`

## Auto-restart policy

Redispatch happens when **all** of:

1. Open engineering tasks remain
2. No engineering PR is in flight
3. Recent `engineering-agent` failures (6h) **or** compile would drop open tasks

Dispatch target is always re-resolved to a currently open task id.

## Ops monitor → PM handoff

`list_merge_sync_lag_tasks()` detects `open`/`pr_open` rows whose branch already
has a merged GitHub PR. Ops monitor raises an auto-fixable finding and
`project-traffic.remediate_queue_merge_sync()` owns the repair. Warn email fires
only if remediation leaves remaining lag ids.

`list_pr_open_stamp_lag_tasks()` detects the inverse: `open` rows whose branch
already has a **live** open eng PR. Ops-monitor autofix / `recover-queue`
restamps via `reconcile_open_tasks_with_live_prs()` (and `try-auto-merge` heals
in-process before evaluating merge eligibility).

## Related

- [`ops-monitor.md`](ops-monitor.md) — daily health checks
- [`ci-fix-automation.md`](ci-fix-automation.md) — scoped CI auto-merge loop

## Post-merge acceptance verify + capped rework (L161)

After an engineering PR merges, the queue runs a **task-scoped acceptance pytest**
gate (`ftse-engineering verify-merged`) unless the task is an ingest gap-closure
fix (those keep the existing outcome-based ingest-loop verification chain).

```mermaid
flowchart LR
  M[Engineering PR merged] --> G{Gap-closure task?}
  G -->|yes| I[Dispatch ingest-loop verify]
  G -->|no| V[pytest allowed_paths tests/]
  V -->|pass| D[Stamp verify_status=passed]
  V -->|fail and rounds under cap| R[Queue linked rework task]
  V -->|fail and rounds exhausted| X[Stamp verify_status=exhausted]
  R --> Q[Hourly queue dispatches agent]
```

Rules:

- Only runs when the merged task lists `tests/…` under `allowed_paths`.
- `engineering-queue.yml` installs `.[dev]` so `pytest` is available for this gate.
- Missing/`ModuleNotFoundError: pytest` is treated as **infra** (`action=infra_error`,
  no rework) — do not mint verify-rework tasks for environment gaps.
- Rework is a **new open task** (new id/branch) linked via
  `evidence.verify_chain_root_id` / `parent_task_id` — avoids colliding with the
  merged branch reconcile path.
- Hard cap: **3** engineering attempts in the verify chain
  (`MAX_VERIFY_REWORK_ROUNDS`).
- Does **not** auto-merge rework; same draft-PR / human-merge policy as the parent
  unless the parent was already `auto_merge: true` (CI-fix).

Preflight / clash CLI:

```bash
# Dispatch eligibility vs open PRs (hourly queue passes --open-prs-json)
ftse-engineering --json clash-report --open-prs-json /tmp/open_prs.json

# Before opening a PR (agent workflow; --skip-pytest in CI, full pytest optional locally)
ftse-engineering --json preflight \
  --task-id eng-YYYYMMDD-NN \
  --branch cursor/eng-YYYYMMDD-NN-1de3 \
  --changed-files /tmp/changed_files.txt \
  --open-prs-json /tmp/open_prs.json \
  --require-pass
```

Set `ENGINEERING_DISPATCH_MERGE_TREE=1` in `engineering-queue.yml` to enable
`git merge-tree` clash checks during hourly dispatch (always on for agent preflight
when both branches exist on origin).

Manual:

```bash
ftse-engineering --json verify-merged --task-id eng-YYYYMMDD-NN
ftse-engineering --json verify-merged --task-id eng-YYYYMMDD-NN --dry-run
```

## Queue idle monitor (dispatch evidence)

`engineering-queue.yml` appends one JSON line per run to
`docs/data/engineering_queue_monitor.jsonl` (dispatch reason, clash eligibility,
traffic pause, open/`pr_open` counts, open engineering PR numbers). Rolling
summary: `docs/data/engineering_queue_monitor_summary.json`.

```bash
ftse-engineering queue-monitor-report --hours 24 --json
ftse-engineering queue-monitor-snapshot --append --open-prs-json /tmp/open_prs.json --json
```

## Library ladder → engineering draft

When the offline ladder cannot run screen-lite on the focus market (usable metrics
rows below `min_metrics_for_screen`, or screen-lite raises), `run_library_ladder`
calls `draft_library_ladder_engineering_tasks` and appends a **coverage** task with
provider/library `allowed_paths` (deduped per market if an open task already exists).

`library-grow.yml` commits `docs/data/engineering_tasks.json` and dispatches
`engineering-queue.yml` when a new task is drafted — same pattern as ingest-loop
micro-compile.

Manual replay:

```bash
ftse-engineering draft-library-ladder --library-root docs/data/library --json
```

## Engineering PR CI + email

GitHub often blocks CI on PRs opened or updated by `GITHUB_TOKEN` until a human
approves the workflow run (`action_required`, 0 jobs). Two layers address this:

| Layer | Mechanism |
|-------|-----------|
| **Primary** | `engineering-agent.yml` uses `WORKFLOW_DISPATCH_PAT` for `git push` + `gh pr create` so CI starts without approval. `engineering-hunter-fix.yml` and `engineering-conflict-resolve.yml` use the same PAT for tip pushes so `synchronize` does not hit the June-2026 bot-update gate |
| **Pre-push sync** | `engineering-agent.yml`, `engineering-hunter-fix.yml`, `engineering-conflict-resolve.yml`, and `ci-pr-autofix.yml` call `scripts/agent_push_prep.sh --fetch` before push (merge `origin/main`, take main on bot JSON conflicts, `ftse-defer rebase-ids`, optional scoped ruff when installed) |
| **Backup** | SMTP email via `ftse-engineering notify-pr-open` when a PR opens (includes CI approval hint when PAT was not used) |

### PAT setup (one-time)

Add repository secret **`WORKFLOW_DISPATCH_PAT`** — fine-grained PAT with:

- **Contents:** Read and write
- **Pull requests:** Read and write
- **Actions:** Read and write (for existing dispatch scripts)
- **Workflows:** Read and write (required when engineering tasks edit `.github/workflows/*`)

When `WORKFLOW_DISPATCH_PAT` is not set, the workflow falls back to
`GITHUB_TOKEN` and logs a warning.

When the PAT lacks **Workflows** permission, the agent drops workflow-file
changes from the branch and parks the task (`parked_policy=workflow_permission`)
instead of retrying forever.

`eng-20261112-02` was parked with that policy, but the PAT already has
**Workflows: Read and write**. The failed run
[43460958952](https://github.com/jamiefuller320/value_investor/actions/runs/43460958952)
did not stop on a permission error. After
`wait_for_workflow_idle: still busy after 2400s — skip spare slot`, the
gap-closure step exited 1 with
`Could not read ingest-loop JSON at /tmp/library_ingest_sprint_2.json`
because the ingest step had been skipped and never wrote that file. Main
already yields that slot cleanly (`9db2980e5b`, 2026-11-13) and later
sprint-2 runs succeed. recover-queue cancels this park when a later success
run exists. Do not grant another PAT scope, and do not edit
`.github/workflows` for this task. Checklist:
`weekday-workflow-dispatch-pat-sprint-2`.

Email reuses Sunday report SMTP secrets (`SMTP_*`, `EMAIL_TO`).

## Merge policy

Not every engineering task needs a human merge — but **most do by design**.

### Supervised loop (default)

```mermaid
flowchart LR
  A[Queue dispatches task] --> B[Agent opens draft PR]
  B --> C[CI + path guard]
  C --> D[Human review + merge]
  D --> E[Queue chains next task]
```

Post-run review tasks (ingest, scoring, research, routine ops) are compiled with
`auto_merge: false` and open as **draft PRs**. You review the diff and merge when
satisfied.

`WORKFLOW_DISPATCH_PAT` removes the GitHub **CI approval gate** on bot PRs; it does
**not** remove this merge step.

### When auto-merge applies

| Condition | Human merge? |
|-----------|----------------|
| Post-run ingest / scoring / research | **Yes** (draft PR) |
| Routine ops / engineering hardening | **Yes** (draft PR) |
| Narrow CI-fix task (`auto_merge: true`) | **No** — merges when CI + path guard pass |
| Any change touching `blocked_paths` | **Yes** — never auto-merged |

CI-fix tasks are drafted by `ci-fix-responder.yml` when **main** pytest fails. A
task gets `auto_merge: true` only when scope is narrow (≤ 8 `allowed_paths`, all
within safe prefixes, no blocked paths). `engineering-auto-merge.yml` squash-merges
eligible PRs after green CI.

See [`ci-fix-automation.md`](ci-fix-automation.md) for the full eligibility rules
and CLI (`ftse-engineering task-auto-merge`, `try-auto-merge`).

### Notifications

`notify-pr-open` emails on every new engineering PR. The message notes whether the
task is auto-merge eligible so you can ignore merge for narrow CI fixes but still
review everything else.

`notify-queue-blocked` (L96) emails when the queue processor stops dispatching due
to spend checkpoint, agent failures, orphan `pr_open` reconcile, newly parked
tasks, **parallel cap** (open work waiting while `pr_open` fills slots), project
traffic pause, or in-flight clash. Parallel-cap / traffic / clash alerts dedupe
for 12h on the same reason fingerprint so hourly runs do not spam. Wired from
`engineering-queue.yml` after recovery + sync + gate evaluation.
