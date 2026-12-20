# Data self-heal {#owner-decision-2026-12-18}

Owner decision, 18 December 2026. On the Data side, performance outranks
per-fix human oversight. Failures and detectable warnings are fixed
automatically. The activity log replaces approval of each fix. Strategy and
investment paths keep their current gates: live capital, sealed books and
registrations, LLM live-path evidence, decision-review apply, and strategy
rules and thresholds.

Recorded in [`PROJECT_OBJECTIVE.md`](../PROJECT_OBJECTIVE.md#owner-decision-2026-12-18-automatic-data-repair)
and wired through ops-monitor
([finding](ops-monitor.md#data-self-heal)).

## Why the old responder drafted nothing

`workflow-failure-responder.yml` called `ftse-engineering draft-workflow-failure`
for a fixed list of 13 workflows, and only when `conclusion == failure`.
In the week of 18 December 2026, main had on the order of 56 failed runs and
the responder drafted **zero** engineering tasks. Eight `workflow_failure`
tasks exist in the queue's history; five are cancelled and three are merged.
None were open, so dedupe was not what silenced this week.

The causes, in the order they mattered:

1. **The list.** Library Ladder, Strategy book forward, epoch-0 marks, Hunter
   Fix, archive pack, and CI are not on that list. Those failures never reach
   the drafter. Hunter Fix and CI stay off the data loop on purpose (engineering
   meta, and the pytest gate below).
2. **`skip_draft`.** The dominant ingest failure was a main push race
   (`fetch first` / `Failed to push ingest artifacts after N attempts while main
   moved`). That signature is classified `ignore` and writes neither a task nor
   a hub row. Responder run `50328154611` did exactly this for ingest run
   `50307476081`: the draft step succeeded, the commit step was skipped.
3. **The hub.** A failure that looks real but matches no signature is appended
   to the Daily-hub bundle (`gha_failure_triage.json`). That is not an
   engineering task, so it does not increase the `workflow_failure` count.
4. **The pytest-only gate is a different path.** `draft-ci-fix` tries a
   workflow signature only when the log has no pytest failures and
   `--workflow-file` is set. The responder itself does not use that gate.
   Non-pytest CI failures (nightly, autofix) therefore never become
   `workflow_failure` tasks. Data self-heal does not take over CI.

Dedupe in the old drafter is also workflow-wide: any open `workflow_failure`
task for that file suppresses every later signature. That rule stays on the
supervised responder. The data loop dedupes per signature.

91 of the last 100 responder runs were skipped because `workflow_run` fires on
every completion, including success, and the job requires `conclusion == failure`.
That skip is expected. It is not why the failure runs drafted nothing.

## Loop

Registry: `workflow_lane()` in `src/value_investor/data_self_heal.py`. Every
file under `.github/workflows/` is `data`, `strategy`, or `meta`. A new file
fails `tests/test_data_self_heal.py` until it is classified. The
`workflow_run` list in `data-self-heal.yml` is that data set's display names.
`data-self-heal.yml` is meta, so the loop is not in its own trigger list.

| Trigger | What it sees |
|---------|----------------|
| `workflow_run` completed | Failure and `timed_out` on every data workflow. A success whose job still has a failed step (continue-on-error) is a warning. |
| Hourly `17 * * * *` and `47 * * * *` | Unfixed `warn`/`fail` findings in categories `ingest` and `artifacts`, and workflow findings that name a data workflow. Findings with `auto_fixable: true` stay on the ops-monitor heal path. The second slot covers a skipped GitHub cron. Schedule uses its own concurrency group so a `workflow_run` cannot cancel a pending sweep. Every invocation, including a clean `workflow_run` success, reconciles the activity log. |

Signature: `sha256(workflow + step + normalized error)[:16]`. The normalizer
strips timestamps, run ids, SHAs, and digit runs, so "after 40 attempts" and
"after 4 attempts" are one signature. A specific fault line wins over
`Process completed with exit code 1`.

One open fix per signature. An unsigned open `workflow_failure` task for that
file also counts, so the old responder and this loop do not both draft.

### Playbooks, then the existing agent

1. **`clear_stale_lock`** — `index.lock` / another git process. Action: `gh run rerun --failed`. The lock dies with the runner.
2. **`rerun_transient`** — push race (`fetch first`, non-fast-forward, failed to push), network reset, `unable to access` / `failed to connect to github.com`, HTTP 502/503/504, runner acquisition. Same bounded rerun.
3. **`wait_cooloff`** — cron-job.org HTTP 429 or the cool-off message (`cool off hours`, `do not re-run this workflow`). No code task and no immediate rerun. After `cron_cooloff_hours` (default 6) the hourly sweep retries that workflow once.
4. **`redispatch_missed_slot`** — a data workflow named in a "Workflow overdue" finding. `gh workflow run <file>` for a registry file only.

Library Ladder keeps its own responder. When that responder will rerun or
draft, this loop records `delegated` and does not start a second repair. When
the ladder responder is in its cooldown and does nothing, this loop is the
backstop.

Otherwise the loop drafts one task on the existing engineering queue
(`source=data_self_heal`), commits that task to main, and only then
dispatches `engineering-agent.yml`. Task ids are allocated from the union of
the local queue, `origin/main`, and ids already named in the activity log, so
a lost write cannot reuse an id. A dispatch whose task is missing on
`origin/main`, or whose engineering run fails, is recorded as
`dispatch_failed` and counts as a failed attempt. That row does not burn the
daily dispatch cap, and a finding sweep does not send the same signature
again.

| Attempt | Model |
|---------|--------|
| First code fix | `composer-2.5` |
| After one composer attempt fails on that signature | strongest Grok the engineering-agent dispatch path accepts (`grok-4.7`) |
| After two failed fix attempts | Hub: warn finding **Data self-heal needs a human**, plus the Daily-hub bundle. No further dispatch. |

`merge_class` is `data_self_heal` and `auto_merge` is true only when every
allowed path is in the data lane (ingest, library, catalogue, filings, and the
matching tests, scripts, and data workflow files). CI must be green. The
existing `engineering-auto-merge.yml` performs the merge and writes the squash
sha into the activity log (`ftse-data-self-heal note-merge`) so the next run
can verify or revert. A diff that touches strategy, investment, a contended
path, or this loop falls back to a supervised draft (`auto_merge` false) or is
refused at merge time.

Strategy workflows are not in the trigger list. If one is passed in, the loop
calls the existing `respond_to_workflow_failure` supervised drafter.

Push scripts (`gha_commit_artifacts.sh`, `push_library_ingest_artifacts.sh`,
`push_ingest_loop_artifacts.sh`) and `universe-filing-archive-pack.yml` are
contended with other work. The loop reruns a push race. It does not dispatch
an edit of those files. Archive-pack timeouts can still dispatch against the
pack Python modules.

## Guardrails

- CI green before merge (existing auto-merge check).
- Post-merge verify: the next run of that workflow. Success marks the row
  verified. The same signature again reverts the merge commit and counts as a
  failed attempt.
- Each invocation, including a clean `workflow_run` success, reconciles open
  rows from `engineering_tasks.json` and later workflow runs. A merged task
  becomes `awaiting_verify` and then verified or reverted. A parked task is
  marked parked. A missing or failed task is `dispatch_failed`.
- Per signature: 2 playbook actions a day, and a human after 2 failed fix
  attempts. Those bounds do not limit how many signatures can be opened.
- Global daily caps in `docs/data/self_heal_config.json`: 12 dispatches and
  6 merges, across every signature. Finding families may open at most 3 tasks
  in one sweep, and at most 8 family tasks a day, so 4 of the 12 stay reserved
  for workflow-failure signatures. The activity log summary records both
  caps and today's counts (`summary.caps`). A dispatch past those bounds is
  logged as `cap_reached` and is not sent. A merge past 6 is refused by
  auto-merge.
- A persisted family task is handed to `engineering-queue.yml`, which
  dispatches at most 2 clash-aware agents. Self-heal does not start one
  engineering agent per family task.
- The loop does not dispatch a fix of itself. A failure of
  `data-self-heal.yml` escalates immediately. Its paths are outside the
  auto-merge allowlist.
- Playbook commands accept only a numeric run id, a registry workflow file,
  and a `eng-YYYYMMDD-NN` task id.
- Concurrency group `data-self-heal-<event>` so a frequent `workflow_run`
  cannot cancel a pending hourly sweep. Two heal jobs of the same event still
  serialize.

## Finding families {#finding-families}

Every ops-monitor run, and the hourly self-heal sweep, groups unfixed findings
into families. The family key is the title with counts and dates removed, so
fourteen "Strategy book closes stale" rows are one signature. The stored family
lists the affected markets and the first names.

The Strategy dashboard Inputs tab shows those families, not one row per market.

| Class | What happens |
|-------|----------------|
| **Data-input defect** | Stale, missing, or short input, a coverage gap, or a bind gap on names Investment uses. Stale closes and closes short of session use the one prices-only close refresh that ops-monitor dispatches. A sector price-chart coverage gap may use a bounded `ftse-strategy-book-prices --apply --budget 8` refill. A P1 gate-field gap on a named ticker uses one gap-closure pin through the existing ingest batching. A P1 gap with no scheduled closer and no ticker to pin opens a root-cause task. Otherwise the existing engineering agent drafts a task on `composer-2.5`, then `grok-4.7` after one composer failure. Auto-merge only when every allowed path is in the data lane. |
| **Strategy process improvement** | Allowlist only: a finding that proposes changing a strategy rule, threshold, exit, or book design. Never applied here. A proposal (evidence, persistence, suggested change, affected names) is appended to the Daily-hub bundle in `gha_failure_triage.json` for owner Accept or Discuss. |
| **Ops hub** | A non-data workflow failure, such as Email report or CI main nightly, a GHA failure that already needs Daily-hub triage, or a human parked-task review. Recorded on the Daily-hub bundle. Not a data task. |
| **Info** | Listed on the Inputs tab and otherwise ignored. An unknown warn that is not a data-category defect and not on the strategy allowlist stays here, not on the owner-proposal path. |

A data-category warn (`ingest`, `artifacts`, `research`, `workflows`,
`engineering`) defaults to a data-input defect. A lookback finding whose cited
runs all predate the latest fix on that area waits for fresh evidence and does
not dispatch a code task.

Serve order follows P1: strategy-book and memo-ranking families, then gate
coverage, then the rest. One chart refill and one gap-closure pin per run. A
sweep opens at most 3 family tasks, and family tasks stop at the daily family
budget so workflow failures keep the reserved remainder of the 12. Gap
closure uses the existing batching. The loop does not rememo or spray ingest,
and it does not edit a gate module. "No rememo/ingest" on a finding means do
not spray; it does not mean leave a P1 input gap unhealed.

A family whose fix is already owned by a scheduled job is recorded as
`scheduled_owner` with the owner job and a due-by date
(`scheduled_owner_sessions`, default 2). Shadows and observe freshness belong
to the weekday strategy-book forward. Annual EPS belongs to the daily XBRL
pass. Chart highs and lows belong to the chart rebuild / close refresh. No
code task opens while that owner still has time. If the family is still open
after the due-by date, the loop opens a root-cause task naming the owner
job's failure. A cancelled family stores its cancel reason and evidence; it
is not redispatched unless that evidence changes.

"Strategy book closes stale" and "Strategy book closes short of session" share
one root cause: the close-refresh budget spent earlier markets before later
buy tiers. Both families are recorded as delegated to the prices-only close
refresh. This loop does not dispatch a second price job for either family.

A family that stays open for `finding_persistence_days` (default 3), or that
returns after a verified clear, gets a root-cause task instead of another
symptomatic heal. Activity rows use `kind=finding` in `self_heal_log.json`.

Health findings, both warn-only and never auto-fixed:

| Finding | Severity | When |
|---------|----------|------|
| **Data self-heal finding families** | info | The last run stored a family list and none is overdue |
| **Data self-heal finding families need a root cause** | warn | A data-input family stayed open or recurred and has no root-cause task |

Owner Accept or Discuss on a strategy proposal is
`weekday-finding-family-proposals` in the human checklist.

## Activity log {#activity-log}

`docs/data/self_heal_log.json` stores, per row: signature, run link, action
(playbook or task id), model, PR, merge, verify result, revert. `summary.caps`
records the global daily caps and how many dispatches and merges have been
used today.

Dashboard: Automation → Ops (`#automation/ops`), panel **Data self-heal**.
It shows recent activity, open signatures, success rate, and median fix latency.

Optional human cadence: glance at that panel. A quiet log needs no ack.
**Data self-heal needs a human** is the point to act. That task is
`weekday-data-self-heal-activity-log` in the human checklist. The repair
itself is `weekday-data-self-heal` and is automated.

## CLI

Drill-down only. The workflow is the trigger.

```bash
ftse-data-self-heal registry
ftse-data-self-heal summary
ftse-data-self-heal run --workflow-file ingest-loop.yml --conclusion failure --log-file /tmp/failed.log
ftse-data-self-heal run --sweep
```

`--apply` runs playbook `gh` commands. The workflow passes `--defer-dispatch`,
commits the task, then runs `dispatch-ready --require-on-main` so the
engineering agent only starts after the task id is on main. A local run
without `--apply` only writes the log and the task.
