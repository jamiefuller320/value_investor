# GitHub Actions — known flakes and benign cancels

Use this page when failure emails arrive but `main` looks healthy. Most are **infrastructure or concurrency**, not regressions in the repo.

## Quick triage

```bash
# Today's non-success runs
gh api "repos/jamiefuller320/value_investor/actions/runs?per_page=50" \
  | python3 -c "
import json,sys
from datetime import datetime, timezone
today=datetime.now(timezone.utc).strftime('%Y-%m-%d')
for r in json.load(sys.stdin).get('workflow_runs',[]):
    if not r['created_at'].startswith(today): continue
    c=r.get('conclusion') or r.get('status')
    if c not in ('success','skipped'):
        print(c, r['name'], r['html_url'])
"

# Latest main CI + Pages
gh run list --branch main --limit 5
```

If the **latest** `CI` and `Deploy GitHub Pages` runs on `main` are green, older red runs on merged PRs can usually be ignored.

## Known failure patterns

| Pattern | Typical cause | Action needed |
|---------|---------------|---------------|
| One pytest shard hung 20–35m+ while peers finish ≤8m (often after ~85%) | `test_research_filings.py` live IR/SEC fetches (`live_network`) landed on that shard after round-robin shift when a new earlier test module was added | PR/push CI now uses `-m "not live_network"` (nightly keeps live fetches). Do not empty-commit-retrigger — check whether the hung job is the research_filings shard |
| `startup_failure` — *"workflow file issue"* | GitHub Actions runner could not start the job (no logs) | **Re-run** or push again; later runs on the same PR usually pass |
| `HTTP 403: Resource not accessible by integration` on `gh workflow run` | Caller workflow `GITHUB_TOKEN` lacks `actions: write` | **Not a flake** — grant `actions: write` (email-report.yml pattern). Hygiene scan + workflow-failure signature. Unmatched other GHA failures bundle into **one** Daily-hub task (`gha:workflow-ci-failures`) |
| `cancelled` — *"higher priority waiting request"* | `concurrency: cancel-in-progress` on CI when a newer commit lands on the same PR | **None** — superseded run |
| `cancelled` after ~job `timeout-minutes` (no supersede message) | Job hit Actions timeout — often schedule runs omitting `max_runtime_seconds` defaults, or discovery+last ticker overrun past the budget | Ensure workflows always pass an explicit runtime budget; keep `timeout-minutes` > budget + setup + commit (see euro/library ingest workflows) |
| Sunday `email-report` cancelled at ~6h mid PDF/OCR | Full buy-tier deepen inside quiet bundle (unbounded OCR) | **Preferred:** Saturday pre-Sunday `ingest-loop` deepen; Sunday email skips `--ingest-improvement-pass`. Mid-week `email_only` deepen should pass `--ingest-max-runtime-seconds` + OCR page cap (L429) |
| Orchestrator — *"job was not acquired by Runner"* | Hosted runner capacity / queue timeout | **Retry**; Sunday/weekday catch-up schedules or external cron cover missed work (see [orchestrator-cron.md](orchestrator-cron.md)) |
| Ops monitor red on Sunday morning while orchestrator catch-up pending | Primary orchestrator window failed; 07:45 UTC monitor runs before catch-up | **Expected** — monitor still emails `warn`/`fail`; workflow uses `--allow-workflow-stale-exit-zero` so the Actions job stays green when only workflow-overdue findings remain |
| Duplicate orchestrator dispatches same day | Overlapping catch-up + external cron | Orchestrator **gate** job skips when another run is `in_progress`/`queued`; child dispatch uses `busyToday()` (success or active) |
| Node 20 deprecation annotation | Older action major versions on Node 20 runtime | Upgrade `setup-python` → v6, `github-script` → v8 (done in workflow tidy PR) |
| `pip install -e .` — *"No matching distribution found for pandas>=2.2 (from versions: none)"* | Transient PyPI / empty index on one runner (same run's other job can succeed) | Library ingest workflows retry via `scripts/gha_pip_install.sh` (4 attempts, backoff). Re-run if it still fails after retries |
| Euro / library ingest — *local changes to engineering_tasks.json would be overwritten by checkout* | Push script stashed only `docs/data/library/`, leaving `engineering_tasks.json` dirty when origin/main moved | `scripts/push_library_ingest_artifacts.sh` now stashes the full allowlist and restores only files the job changed |
| Engineering agent — *Commit ad-hoc spend to main* rejected (`HEAD -> main (fetch first)`) | Two parallel `engineering-agent` runs (or ingest/queue) both push `docs/data/library/policy.json` after the agent finished | `scripts/gha_commit_engineering_spend.sh` retries with a fresh increment on `origin/main`. The step is `continue-on-error` so a spent-ledger race does not skip the draft PR |
| Engineering queue — *Commit reconciled queue state* rejected (`HEAD -> main (fetch first)`) | Ingest/library/parallel agent pushed `main` between `git pull` and `git-auto-commit` push | `scripts/gha_commit_engineering_queue.sh` (shared `gha_commit_artifacts.sh` retry loop) |
| Library epoch-0 weekday — *Commit epoch-0 weekday artifacts* rejected (`fetch first`) on all 5 attempts | Marks already ran. Each retry `git show`'d every owned JSON (`buy_tier_level/**` is ~200MB) for `generated_at`, so the commit took ~35s and lost to catalogue-explorer one-name pushes on `main` ([run 45136445860](https://github.com/jamiefuller320/value_investor/actions/runs/45136445860)) | `scripts/gha_commit_artifacts.sh` snapshots only the dirty delta. A rejected push rebases that commit onto `origin/main` (overlay again only on a real conflict or a fresher remote JSON) |
| Sunday `email-report` — *Commit dashboard data* cancelled at the 6h job limit, attempt 3/5 | Screen and mail had finished. The commit copied all of `docs/data` (~96k files, 3.2GB) and `git show`'d every owned JSON (~45 min per attempt). Catalogue-explorer pushes `main` about every 90s (about every 10s in bursts), so each push was rejected and attempt 3 was still overlaying at timeout ([run 45048271823](https://github.com/jamiefuller320/value_investor/actions/runs/45048271823)). `latest.json` `run_at` stayed 8 Nov 2026; chart highs/lows wait on that same publish | Same dirty-only snapshot. Email-report retries 30 times with the sleep capped at 5s so a burst of one-name pushes does not exhaust the attempts |
| Library ingest sprint — catalogue screen or handoff push rejected (`fetch first` / `cannot lock ref`) after the name was processed | The screen or buy was already written. Other catalogue commits kept landing on `main`, and rebuilding the commit on every retry could not land ([run 45187088011](https://github.com/jamiefuller320/value_investor/actions/runs/45187088011) BWA, [run 45163550295](https://github.com/jamiefuller320/value_investor/actions/runs/45163550295) AROW). On 17 Dec 2026 main took 3,557 commits | Maintenance, sprint, sprint 2, and catalogue explorer commit every 10 names or 10 minutes. `scripts/push_library_ingest_artifacts.sh` rebases that commit onto `origin/main`; `catalogue_explorer.json` and `catalogue_home_listings.json` use a union merge driver |
| Weekday `ingest-loop` — `fatal: pathspec '…/filings/bodies/*.txt' did not match any files` right after stash | Overlay tried batch checkout from stash without `stash^3` (untracked bodies) or a path dropped on main before restore ([51839567592](https://github.com/jamiefuller320/value_investor/actions/runs/51839567592)) | **Fixed:** `scripts/gha_fast_push.sh` restores per path with `stash^3` fallback and skips missing pathspecs; see [ingest-schedule-lost-triage.md](ingest-schedule-lost-triage.md) |
| Weekday `ingest-loop` — *Commit* / push rejected (`fetch first`) / retries exhausted | The ingest pass finished. Full `docs/data/` stash overlays took ~45–60s per attempt while engineering-queue and catalogue jobs kept landing on `main` ([48904804066](https://github.com/jamiefuller320/value_investor/actions/runs/48904804066), [48941404934](https://github.com/jamiefuller320/value_investor/actions/runs/48941404934), [50307476081](https://github.com/jamiefuller320/value_investor/actions/runs/50307476081), [50334640215](https://github.com/jamiefuller320/value_investor/actions/runs/50334640215)). Strategy-book forward lost five default `gha_commit_artifacts` attempts on 2026-12-18 ([50390387885](https://github.com/jamiefuller320/value_investor/actions/runs/50390387885)) | Stash only dirty allowlisted paths; rebase the existing commit via `gha_fast_push.sh` for up to 60 race retries (`ingest-loop` commit step `timeout-minutes: 90`). Forward commit uses `GHA_COMMIT_ATTEMPTS: 30`. Known race → `skip_draft` / ops-monitor **Scheduled run lost to push race**, not a new eng task |
| Human task ack / daily-focus-ack — many `cancelled` in one burst; UI looks acked | GitHub concurrency cancels *pending* siblings even with `cancel-in-progress: false`; bridge used to mark `done` on dispatch | Bridge **batches** pending ack/discuss rows into one dispatch; status stays `processing` until workflow L348 commit + `complete-commands`. See [`dashboard-bridge.md`](dashboard-bridge.md#ack--discuss-landing-batch--deferred-done) |
| Human task ack — *Commit dashboard slices* rejected (`main -> main (fetch first)`) | Concurrent `daily-focus-ack` / ingest pushed `main` during `git-auto-commit` | `scripts/gha_commit_artifacts.sh` in `human-task-ack.yml` / `daily-focus-ack.yml` / `daily-discuss.yml` |
| Engineering queue — *Engineering sync check* / clash scan `HTTP Error 500` | Transient GitHub REST blip listing PR files | `_api_get` retries 429/5xx; re-run hourly queue if it still fails |

## Examples (2026-07-25)

| Run | Outcome | Notes |
|-----|---------|-------|
| [CI #103](https://github.com/jamiefuller320/value_investor/actions/runs/30158196546) | `startup_failure` | Infra flake; later CI on same branch passed; PR merged |
| [Pages #102 merge](https://github.com/jamiefuller320/value_investor/actions/runs/30157675847) | `startup_failure` | Infra flake; subsequent Pages deploys succeeded |
| [CI #102](https://github.com/jamiefuller320/value_investor/actions/runs/30155950109) | `cancelled` | Superseded by newer push |
| [Orchestrator 2026-07-24](https://github.com/jamiefuller320/value_investor/actions/runs/30108117174) | `failure` (runner acquisition) | Next day's scheduled run succeeded |

## When to investigate further

Treat as a **real** problem when:

- The **latest** `main` CI run fails with pytest errors (not `startup_failure`). CI runs `scripts/check_committed_data_json.py` before pytest to catch merge-conflict markers and invalid JSON in core `docs/data/` files — a common cause of widespread `JSONDecodeError` failures after overlapping automation commits.
- Pages deploy fails on **two consecutive** merges to `main`.
- Orchestrator fails on **both** primary and catch-up windows the same day **and** external cron did not fire.
- A child workflow (`library-grow`, `paper-auto`, `email-report`) fails with application errors in logs.

For application failures, inspect job logs:

```bash
gh run view <run-id> --log-failed
```

## Related

- [orchestrator-cron.md](orchestrator-cron.md) — scheduling, catch-up, external cron
- [ci-fix-automation.md](ci-fix-automation.md) — CI failure → engineering agent → scoped auto-merge
- Workflow definitions: `.github/workflows/`
