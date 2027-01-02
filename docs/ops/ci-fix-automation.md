# CI failure → engineering agent → scoped auto-merge

When **main** CI fails on pytest, the repo can draft a narrowly scoped engineering
task, dispatch the supervised agent, and **auto-merge** the PR when CI and the
path guard are both green.

## Flow

```mermaid
flowchart LR
  A[main CI or nightly fails] --> B[ci-fix-responder]
  B --> C[draft-ci-fix task]
  C --> D[engineering-queue]
  D --> E[engineering-agent PR]
  E --> F[CI green on branch]
  F --> G[engineering-auto-merge]
  G --> H[mark merged + chain next]
```

## When a task is drafted

`ci-fix-responder.yml` runs after the **CI** or **CI Main Nightly** workflow completes
with `failure` on **main** for:

- `push` (code merges)
- `schedule` (daily full pytest — see `ci-main-nightly.yml`)
- `workflow_dispatch` (manual / cron-job.org)

It does **not** draft tasks for pull-request CI failures (avoids queue spam).

1. Parses `gh run view --log-failed` for `FAILED tests/...` lines, then — when none
   match — for **pytest docs/ write guard** output (`docs/ write guard` header and
   git-porcelain lines under `docs/`)
2. Calls `ftse-engineering draft-ci-fix`
3. Commits `docs/data/engineering_tasks.json` when a new task is created
4. Dispatches `engineering-queue.yml`

## Task shape

| Field | Value |
|-------|--------|
| `area` | `ci` |
| `source` | `ci_failure` |
| `priority_score` | `95.0` (jumps ahead of routine ingest/scoring) |
| `allowed_paths` | Failing test file(s), inferred `src/` modules, `tests/conftest.py`, `.github/workflows/ci.yml` when relevant. **Docs/ write guard:** touched `docs/` paths plus shard `Running:` test modules and ingest-backlog hints (`evidence.failure_kind=docs_write_guard`). |
| `auto_merge` | `true` only when scope is narrow and touches no `blocked_paths` |

Deduping: skips when an open task with the same title or another open `ci_failure`
task already exists.

## Auto-merge eligibility

A task is eligible when **all** of:

- `auto_merge: true` on the task JSON
- Status is `pr_open`
- Branch matches `cursor/eng-YYYYMMDD-NN-1de3`
- PR checks are green (`ftse-project-traffic pr-green --pr <N>` exit `0` on current head)
- Changed files ⊆ `allowed_paths` and ∩ `blocked_paths` = ∅ (`ftse-engineering check-pr-paths`)

`engineering-auto-merge.yml` listens for **CI success** on engineering branches and
runs `ftse-engineering try-auto-merge`. Fork PRs are ignored (`head_repository` must
equal this repo). The branch name is passed via `env` and must match
`cursor/eng-YYYYMMDD-NN-1de3` exactly.

Non-eligible tasks (broad scope, blocked paths, ingest/scoring work) stay as
**draft PRs** for human merge — same as before.

## CLI

```bash
# Draft from a failed run (local / Actions)
ftse-engineering draft-ci-fix --run-id 30757414833

# Check whether a task may auto-merge
ftse-engineering task-auto-merge --task-id eng-20260802-01

# Merge when eligible (used by workflow)
ftse-engineering try-auto-merge --branch cursor/eng-20260802-01-1de3
```

## Guardrails

- Does **not** auto-merge ingest/scoring/prompt tasks unless explicitly flagged
- Does **not** edit `blocked_paths` (paper fund, simulator, `policy.json`, etc.)
- `engineering-path-guard` CI job still runs on every engineering PR
- Main-branch failures only (push, schedule, workflow_dispatch) — not PR CI
- **Allowlisted mechanical GHA fix:** workflows that `gh workflow run` / `createWorkflowDispatch` must have `permissions.actions: write` (same as `email-report.yml`). Missing write → HTTP 403 `Resource not accessible by integration`. Enforced by `gha_secret_hygiene` (`workflow_dispatch_missing_actions_write`) and a workflow-failure signature that drafts a YAML-scoped supervised task. **Not** auto-merged. Not a universal GHA factory.

## PR CI monitoring (`cursor/*` pull requests)

When **CI fails on a `cursor/*` pull request**, `ci-pr-autofix.yml` runs after the
failed CI workflow:

1. Classifies failure kinds from failed job logs (ruff, pytest, **docs write guard**, path guard, data JSON)
2. Attempts **scoped ruff** autofix when applicable
3. On **`cursor/eng-*` engineering branches**, attempts **path-guard autofix**
   when `engineering-path-guard` fails:
   - **Revert first** for incidental per-ticker research source JSON
     (`docs/research/*/sources/*.json`, `docs/data/research/*/sources/*.json`)
     — FCF overlay agents often dump `screening_snapshot.json` or
     `peer_model_pass_table.json` that unit tests do not need
   - **Revert** timestamp-only `docs/data/library/*.json` cache refreshes
     (e.g. `issuer_identifiers.json` where only `updated_at` / `resolved_at`
     moved) instead of widening hunt-task allowlists
   - **Expand** remaining missing `allowed_paths` on the task in
     `docs/data/engineering_tasks.json`, then re-validates
4. Verifies with scoped ruff + path guard (engineering branches). Full pytest
   runs only when CI failed on pytest. Ruff-only and path-guard-only autofixes
   skip the pytest replay — autofix installs from **main**, so replay would fail
   on PR-added symbols/tests even when the PR CI test job was green.
5. Commits with `chore(ci): …` and pushes when a fix was applied
6. **Always posts a PR comment** with diagnosis (failure kinds, violations, pytest
   nodes, hints) — even when no automatic fix was possible
7. When no patch was applied, **records a PR fix occasion** (`source=ci_pr_autofix`) so
   `ftse-project-traffic common-issues` sees recurring pytest declines
8. Dispatches **`repository_dispatch` `project-traffic`** after pytest no-fix so stuck
   PR classification is not cron-only
9. **`pr_ci_test_heal`:** on `cursor/eng-*` with pytest-only failures confined to
   `tests/`, expands `allowed_paths` on the `pr_open` task on **main** and dispatches
   `engineering-agent.yml` for one narrow heal round (deduped per head SHA in task
   evidence).    **Skips** when every failing pytest node id also fails on the latest
   **CI** or **CI Main Nightly** run on current `main` HEAD (`reason=fails_on_main`
   in task evidence; `ci-fix-responder` owns the fix). For **docs/ write guard only**
   (no `FAILED tests/` lines), the same `fails_on_main` skip applies when main CI logs
   show the same committed `docs/` paths. Main-branch `ci-fix-responder` uses the same
   parsers after nightly CI.

**Guardrails:**

- Only **same-repo** `cursor/*` PR branches (`head_repository.full_name == github.repository`)
- Branch names must match `^cursor/[A-Za-z0-9][A-Za-z0-9._/-]*$` (no shell metacharacters)
- Package + autofix scripts installed from **main** (trusted); PR head is checked out afterward
- Skips when the latest commit already starts with `chore(ci):` (one bot attempt per push)
- Pytest and committed-data JSON failures are **diagnosed but not auto-patched** on PRs
- When the only failure is a **pre-existing live-fetch flake** (`has_fetchable_ir` / `assert None` or a fetch error, and the test function was not added in the diff), autofix posts why and **re-runs the failed jobs once** (`workflow_run.run_attempt == 1`). A second failure is left for a human. New tests and ordinary assertion failures are not re-run and are not code-patched.
- Path-guard expand only adds non-blocked paths; blocked paths still need agent/human edits
- Path-guard revert drops incidental research source JSON and timestamp-only
  library cache edits instead of widening scoring/hunt-task allowlists (PR 503 /
  PR 507 / PR 531)
- Allowlist expand writes `engineering_tasks.json` without refreshing
  `automation.json` / `latest.json` (those dashboard paths are outside typical
  engineering allowlists and previously caused autofix verify to fail)
- Path-guard verify uses the PR merge-base diff (`origin/main...HEAD`) minus
  reverted paths, not a two-dot diff against `main` (which falsely includes
  files landed on main while the engineering branch was open — PR 531)
- The path guard also allows companion tests for each allowed `src/` module
  (`src/value_investor/research/ingest.py` → `tests/test_research_ingest.py`) and
  `docs/data/engineering_tasks.json` so allowlist expands are not a self-violation
- See [gha-secret-hygiene.md](gha-secret-hygiene.md) for why these gates matter on a public repo

**Local dry-run:**

```bash
gh run view <run-id> --log-failed > /tmp/ci_failed.log
python3 scripts/ci_pr_autofix.py \
  --base origin/main \
  --head HEAD \
  --branch cursor/eng-20260812-03-1de3 \
  --log-file /tmp/ci_failed.log \
  --json
```

## PR ruff autofix (legacy section — see PR CI monitoring above)

When **CI fails on a `cursor/*` pull request** due to scoped **ruff** (format or check),
`ci-pr-autofix.yml` runs after the failed CI workflow:

1. Fetches failed job logs (`gh run view --log-failed`)
2. Runs `scripts/ci_pr_autofix.py` — applies `ruff check --fix` + `ruff format` on changed
   `src/` / `tests/` files only
3. Re-runs scoped ruff + full `pytest` locally in the workflow
4. Commits `chore(ci): autofix ruff on changed Python files` and pushes to the PR branch
5. Posts a **PR comment** with links to the failed run and fix commit (so red CI is not mistaken for an unresolved failure)
6. CI re-runs on the new commit

**Guardrails:**

- Only `cursor/*` PR branches (matches cloud-agent branch naming)
- Skips if the latest commit already starts with `chore(ci): autofix` (one attempt per failure cycle)
- Does **not** autofix pytest or `check_committed_data_json` failures — those still use
  main-branch `ci-fix-responder` or manual fixes
- Does not run on main push failures (existing `ci-fix-responder` behaviour)

**Local dry-run:**

```bash
gh run view <run-id> --log-failed > /tmp/ci_failed.log
python3 scripts/ci_pr_autofix.py --base origin/main --head HEAD --log-file /tmp/ci_failed.log --json
```

## Scoped Python lint (ruff)

CI and nightly run **ruff check + ruff format --check** only on **changed** `src/` and
`tests/` Python files in the diff — not the whole tree. Legacy style debt does not block
merges until a module is touched.

```bash
# Same check CI runs on a branch
python3 scripts/check_changed_python.py --base origin/main --head HEAD
```

Engineering agent, hunter-fix, conflict-resolve, and `ci-pr-autofix` call
`scripts/agent_push_ruff.sh` before `git push`. Cloud agents should install
`scripts/install_agent_git_hooks.sh` or run the same script manually. `ci` tasks may
edit `pyproject.toml` ruff config and the check script itself.

### Local pre-commit (optional)

After `pip install -e ".[dev]"`, install hooks once:

```bash
pre-commit install
```

Hooks run `ruff check --fix` and `ruff format` on staged Python files before each
commit. CI still scopes ruff to the PR diff — pre-commit is an early warning, not a
substitute.

### Full-tree ruff (one-off / periodic)

```bash
ruff check --fix src/ tests/ scripts/
ruff format src/ tests/ scripts/
```

The repo was bulk-formatted once (Aug 2026) so touched files rarely surface legacy lint.

## Nightly full CI on main

`docs/data/**` commits and `[skip ci]` automation pushes intentionally skip push CI
(see `.github/workflows/ci.yml` `paths-ignore`). That can hide test coupling to
committed snapshots until a code PR runs pytest.

**CI pytest parallelism:** `ci.yml` and `ci-main-nightly.yml` run the suite as
**four matrix shards** (`python3 -m value_investor.pytest_shard --shards 4`).
Each shard is an independent job; together they cover every `tests/` module
exactly once. Shards are balanced by committed per-module timings in
`tests/ci_pytest_durations.json` (unknown modules use `fallback_seconds`).
Refresh after a full `pytest -m "not live_network" --durations=0` run:

`python3 scripts/refresh_ci_pytest_durations.py /path/to/pytest.log`

**Nightly automation:** `ci-main-nightly.yml` uploads each shard's
`--durations=0` log (even when pytest fails) and job
`refresh-ci-pytest-durations` always merges available shard logs and commits
`tests/ci_pytest_durations.json` to `main` (`[skip ci]`), using
`refresh_ci_pytest_durations.py --merge-existing` so missing or partial
shard logs do not drop modules from the store (new timings override; retained
elsewhere until the next full coverage refresh). Ops-monitor
`check_ci_pytest_durations` warns when the store is stale or shard spread drifts.
Manual merge from a local full run is still fine via the same refresh script.

Preflight on engineering PRs is unchanged (scoped pytest before open). See
`src/value_investor/pytest_shard.py`.

**`live_network` mark:** PR/push, eng preflight, and **main nightly** run
`pytest -m "not live_network"` so live
IR/SEC/ASX body fetches in `test_research_filings.py` cannot stall a shard
(adding any earlier test module round-robins that file onto a different shard —
#1183 moved it to shard 1 and hung ~20–35m+). Eng preflight already skipped the
same mark. **`ci-main-nightly.yml`** also excludes `live_network`; IR reachability
is probed daily via ops-monitor (`check_source_allowlist_reachability`).

**`ci-main-nightly.yml`** runs full pytest on `main` daily (07:30 UTC via
cron-job.org; GitHub `schedule` backup). Failures enter the same ci-fix-responder
loop above.

Register the cron job:

```bash
WORKFLOW_DISPATCH_PAT=… CRONJOB_API_KEY=… ./scripts/import_cron_jobs.py --job ci-main-nightly
```

## Red PRs triage (all open red PRs) {#red-prs-triage}

### Triggers (event-driven + cron backstop)

| Trigger | When | Apply? |
|---------|------|--------|
| **`red-pr-triage.yml`** | `workflow_run` after **CI** fails on a same-repo `cursor/*` PR; waits for settle + **ci-pr-autofix** then triages that branch only (single event-driven owner) | yes |
| **`red-pr-triage.yml`** | `repository_dispatch` `red-pr-triage` for **manual / ad-hoc** runs only (not chained from ci-pr-autofix) | optional |
| **`ci-pr-autofix.yml`** | `plan_pr_ci_test_heal_dispatch` reads **`engineering_tasks.json` from `origin/main`** (not the PR branch) for eligibility | heal when eligible |
| **ops-monitor** | Full daily run embeds triage after project-traffic | yes |
| **ops-monitor** | **`red_prs_triage_catchup` job** when the daily gate skips the full monitor (13:15 catch-up still triages) | yes |
| **project-traffic** | Weekday crons + `repository_dispatch` | yes (dedicated step) |

Per-branch concurrency: `red-pr-triage-<branch>`. Skips when the PR head’s latest commit
is already `chore(ci):` (loop guard). Dedupe: `docs/data/red_prs_triage.json` flake reruns,
`pr_ci_test_heal` evidence on **main** `engineering_tasks.json`, and INITIATE does not
repeat heal when ci-pr-autofix already dispatched for the head.

Daily **ops-monitor** (after embedded project-traffic), the **project-traffic**
cron (weekday 12:30 / 17:30 UTC, with `--apply` when not dry-run), and
`ftse-project-traffic red-prs-triage` classify **every open non-draft PR** whose
current head is not CI-green (`ftse-project-traffic pr-green` semantics — any
required check failed). Draft PRs are included when cheap and marked `draft` in
`ops_status.json` → `red_prs_triage_snapshot`.

For each red PR the controller reads existing evidence only (`ci-pr-autofix` PR
comments, `engineering_tasks.json` heal/skip evidence, traffic fix-request budget,
failed-job logs) and records **why not auto-fixed**, for example:

| Code | Meaning |
|------|---------|
| `autofix_never_ran` | No `## CI monitoring` autofix comment yet |
| `autofix_declined` | Autofix commented without pushing a fix |
| `heal_skipped` | `pr_ci_test_heal` ineligible (reason in evidence) |
| `heal_dispatched_still_red` | Heal dispatched for this head and still red |
| `fails_on_main` | Same failure as main CI — main `ci_failure` task owns the fix |
| `non_engineering_branch` | Outside `cursor/eng-*` heal scope |
| `budget_or_attempts_exhausted` | Traffic fix cap or repeat CI attempt |
| `flaky_suspected` | Live-fetch flake eligible for one safe re-run |
| `unknown` | Unclassified |

**Lanes (safe automation only):**

- **INITIATE** — one `gh run rerun --failed` for suspected flakes (at most once per
  head SHA, recorded in committed `docs/data/red_prs_triage.json`; skipped when `run_attempt > 1`);
  eligible `pr_ci_test_heal` on `cursor/eng-*` pytest-only failures (INITIATE takes
  precedence over a prior `autofix_declined` comment);
  dispatch
  `pr_ci_test_heal` / `engineering-agent.yml` on eligible `cursor/eng-*` branches;
  when `fails_on_main`, draft/confirm an open main `ci_failure` task and nudge
  `engineering-queue.yml`. Never pushes to non-engineering PRs.
- **PROPOSE** — post a single `## Red PR triage (ops-monitor)` PR comment per head
  SHA (failing checks, cause, suggested files) and surface the row in ops-monitor.
  No code push, no merge.

| Ops finding | Severity | auto_fixable |
|-------------|----------|--------------|
| `Red PRs triage` | warn | true when any INITIATE action ran |

Persisted: `docs/data/ops_status.json` → `red_prs_triage_snapshot` (warn-only;
does not redden overall status on its own).

```bash
# Read-only classification against GitHub
ftse-project-traffic red-prs-triage --dry-run --json
```

## Related

- [ops-monitor.md](ops-monitor.md) — daily ops drafting for workflow overdue
- [github-actions-flakes.md](github-actions-flakes.md) — CI triage
- `scripts/check_committed_data_json.py` — pre-pytest JSON integrity guard
