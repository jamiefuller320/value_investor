# Ingest schedule — lost-run triage

The complete-names scoreboard sets `ingest_schedule.lost_7d` from GitHub Actions
history (`src/value_investor/complete_names.py`). That count feeds the
**Automation scheduling needs attention** rollup when `lost_7d > 0` (with late
starts in `issues_7d`).

**Lost** means `failure`, `timed_out`, `startup_failure`, or `cancelled`, except:

- `workflow_dispatch` cancellations on serial coalesce lanes
  (`ingest-loop`, euro/library sprint lanes)
- Any `cancelled` run with a **successful replacement** in the same workflow
  within 24 hours (preemptible archive dispatches, concurrency supersede)

See [complete-names-scoreboard.md](complete-names-scoreboard.md#what-the-store-holds).

## Triage table (window ending 2026-12-30 UTC)

GitHub `lost_7d` before this change: **22** (11 ingest-loop, 1 sprint, 3
sprint-2, 7 archive). After supersession reclassification: **16** real losses
(6 preempt/coalesce cancels removed). Remaining bucketed below.

| Run | Workflow | Created (UTC) | Event | Conclusion | One-line cause | Bucket |
|-----|----------|---------------|-------|------------|----------------|--------|
| [51839567592](https://github.com/jamiefuller320/value_investor/actions/runs/51839567592) | ingest-loop | 2026-12-25 19:54 | dispatch | failure | Stash overlay: `pathspec` on `BT-A.L` filing body (batch restore / `stash^3`) | Real — **fixed** `gha_fast_push.sh` |
| [51840864026](https://github.com/jamiefuller320/value_investor/actions/runs/51840864026) | ingest-loop | 2026-12-25 20:05 | dispatch | failure | Git fetch `fatal: early EOF` / invalid index-pack during sync | Real — infra/transient fetch |
| [51843056946](https://github.com/jamiefuller320/value_investor/actions/runs/51843056946) | ingest-loop | 2026-12-25 20:24 | dispatch | failure | Same stash overlay pathspec on filing body | Real — **fixed** |
| [51850439685](https://github.com/jamiefuller320/value_investor/actions/runs/51850439685) | ingest-loop | 2026-12-25 21:27 | dispatch | failure | Same stash overlay pathspec on filing body | Real — **fixed** |
| [51857001490](https://github.com/jamiefuller320/value_investor/actions/runs/51857001490) | ingest-loop | 2026-12-25 22:24 | dispatch | failure | Same stash overlay pathspec on filing body | Real — **fixed** |
| [51858733049](https://github.com/jamiefuller320/value_investor/actions/runs/51858733049) | ingest-loop | 2026-12-25 22:39 | dispatch | failure | Same stash overlay pathspec on filing body | Real — **fixed** |
| [51863787717](https://github.com/jamiefuller320/value_investor/actions/runs/51863787717) | ingest-loop | 2026-12-25 23:24 | dispatch | failure | Same stash overlay pathspec on filing body | Real — **fixed** |
| [51865011143](https://github.com/jamiefuller320/value_investor/actions/runs/51865011143) | ingest-loop | 2026-12-25 23:35 | dispatch | failure | Same stash overlay pathspec on filing body | Real — **fixed** |
| [51871324807](https://github.com/jamiefuller320/value_investor/actions/runs/51871324807) | ingest-loop | 2026-12-26 00:32 | dispatch | failure | Same stash overlay pathspec on filing body | Real — **fixed** |
| [51872240549](https://github.com/jamiefuller320/value_investor/actions/runs/51872240549) | ingest-loop | 2026-12-26 00:40 | dispatch | failure | Same stash overlay pathspec on filing body | Real — **fixed** |
| [52281706283](https://github.com/jamiefuller320/value_investor/actions/runs/52281706283) | ingest-loop | 2026-12-28 11:05 | dispatch | failure | Partial ingest finished but commit/push step failed (main race) | Real — push race (rollup elsewhere) |
| [52408860520](https://github.com/jamiefuller320/value_investor/actions/runs/52408860520) | library-ingest-sprint | 2026-12-28 23:30 | schedule | cancelled | Concurrency supersede; [52419822250](https://github.com/jamiefuller320/value_investor/actions/runs/52419822250) succeeded 00:47 | **Not a loss** — replacement success |
| [52509322431](https://github.com/jamiefuller320/value_investor/actions/runs/52509322431) | library-ingest-sprint-2 | 2026-12-29 11:18 | dispatch | failure | `ingest_hunt_commit`: catalogue repeated `GIMB_BE_EQ` (exit 1) | Real — fixed: graceful loop end |
| [52539613306](https://github.com/jamiefuller320/value_investor/actions/runs/52539613306) | library-ingest-sprint-2 | 2026-12-29 14:18 | dispatch | failure | Same catalogue repeat stop | Real — fixed: graceful loop end |
| [52564101411](https://github.com/jamiefuller320/value_investor/actions/runs/52564101411) | library-ingest-sprint-2 | 2026-12-29 16:29 | schedule | failure | Same catalogue repeat stop | Real — fixed: graceful loop end |
| [51921005569](https://github.com/jamiefuller320/value_investor/actions/runs/51921005569) | universe-filing-archive-pack | 2026-12-26 08:20 | dispatch | failure | Pack step 24m timeout after ESEF SSL EOF on `AIR.PA` | Real — transient network / step budget |
| [51963095046](https://github.com/jamiefuller320/value_investor/actions/runs/51963095046) | universe-filing-archive-pack | 2026-12-26 14:44 | dispatch | cancelled | Higher-priority archive dispatch waiting | **Not a loss** — preempted |
| [51963570399](https://github.com/jamiefuller320/value_investor/actions/runs/51963570399) | universe-filing-archive-pack | 2026-12-26 14:48 | dispatch | failure | Commit step 10m timeout during `gha_commit_artifacts` push race | Real — fixed: 30m commit timeout |
| [52089188525](https://github.com/jamiefuller320/value_investor/actions/runs/52089188525) | universe-filing-archive-pack | 2026-12-27 09:37 | dispatch | cancelled | Higher-priority archive dispatch; success [52091619659](https://github.com/jamiefuller320/value_investor/actions/runs/52091619659) 09:59 | **Not a loss** — replacement success |
| [52094807162](https://github.com/jamiefuller320/value_investor/actions/runs/52094807162) | universe-filing-archive-pack | 2026-12-27 10:27 | dispatch | cancelled | Preempt burst; success [52096030380](https://github.com/jamiefuller320/value_investor/actions/runs/52096030380) 10:38 | **Not a loss** — replacement success |
| [52095599927](https://github.com/jamiefuller320/value_investor/actions/runs/52095599927) | universe-filing-archive-pack | 2026-12-27 10:34 | dispatch | cancelled | Same preempt burst | **Not a loss** — replacement success |
| [52095762865](https://github.com/jamiefuller320/value_investor/actions/runs/52095762865) | universe-filing-archive-pack | 2026-12-27 10:35 | dispatch | cancelled | Same preempt burst | **Not a loss** — replacement success |

## Fixes in this track

| Item | Change |
|------|--------|
| Superseded cancels | `ingest_run_superseded_by_later_success` in `complete_names.py` |
| Sprint-2 catalogue repeat | `ingest_hunt_commit.sh` ends loop without failing the job |
| Archive commit timeout | `universe-filing-archive-pack.yml` commit step 10→30 minutes |
| Ingest-loop pathspec overlay | `gha_fast_push.sh`: stash `^3` restore, per-path checkout with skip, prune nested stash specs, tolerant `git add` |

**Recurrence:** `gh run list` on ingest-loop since **2026-12-26 UTC** shows
**no further pathspec failures** after runs `51871324807` / `51872240549` (early
26 Dec). Later ingest-loop reds are push-race / partial-run commit retries.

Out of scope here (other workers): ingest-loop push-race **metric** rollup
(PR #1825), Euro cron triggers.