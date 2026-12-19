# Library ingest escalation (FTSE parity)

Reusable weekday filing-deepen escalation for **offline library markets**. The
`euro_depth` sprint is the first pilot; `sp500` is the first
**FTSE-equivalent** market (`policy.ftse_equivalent_markets`). Copy this pattern
when adding the next market shard (e.g. `asx200` offline depth).

Live FTSE reference: [`ingest-loop.yml`](../../.github/workflows/ingest-loop.yml),
[`docs/ops/horizon-scan.md`](horizon-scan.md) (gap-closure runs).

**Market-rotating eng gap burn-down (L448):** when the shared ingest engineering
slot is free, ops monitor and `ftse-engineering try-market-gap-burndown` rotate
maintenance-eligible markets (same cursor as L323) and compile gap-closure /
stall / parked-hunter work — see [`market-eng-gap-burndown.md`](market-eng-gap-burndown.md).

## Cascade model

```text
Stage 0 — Live FTSE 350
  ingest-loop.yml → ingest_health_log → stall → micro-compile ingest tasks
  gap-closure runs → eng queue → verify merged → ingest-loop rerun

Stage 1 — Library market pilot (euro_depth)
  euro-ingest-loop.yml (sprint) + library-ingest-maintenance.yml (parity)
  → markets/{id}/ingest_health_log → stall → micro-compile
  same ingest_gap_closure_runs.json + engineering_tasks.json queue

Stage 2+ — Next library markets
  Reuse ftse-library ingest-loop --market {id} with the same escalation module
  when Phase 2/3 gates justify filing parity work
```

**Rule:** richness before breadth on the live path; library markets grow filing
depth offline using the same eng escalation semantics as FTSE.

## Artifacts (per market)

| Path | Purpose |
|------|---------|
| `docs/data/library/markets/{market_id}/ingest_health_log.json` | Before/after filing health snapshots |
| `docs/data/library/markets/{market_id}/ingest_summary.json` | Latest run targets + per-ticker results |
| `docs/data/library/markets/{market_id}/ingest_exhaustion.json` | Parked leftover thin/IWB names after complete 0-improve sprints |
| `docs/data/library/markets/{market_id}/learning_depth.json` | FTSE-equivalent filing + trajectory readiness (refreshed after observe-sim; or `ftse-library learning-depth --write`) |
| `docs/data/library/markets/{market_id}/screen/trajectory_*.json` | Library trajectory artifacts (refreshed after observe-sim on FTSE-equivalent markets) |
| `docs/data/library/euro_ingest_dispatch.json` | Sprint vs maintenance gate (focus market) |
| `docs/data/library/library_ingest_discovery_scan_summary.json` | Maintenance discovery scan summary |
| `docs/data/ingest_gap_closure_runs.json` | Shared gap-closure run log (FTSE + library) |
| `docs/data/engineering_tasks.json` | Shared engineering queue |

Legacy `docs/data/library/euro_ingest_health_log.json` is still read for
`euro_depth` when the per-market log is absent.

## Escalation paths

### 1. Micro-compile on stall

After **`stall_runs`** consecutive library ingest runs (default **2**) where:

- buy-tier filing gaps (`unmeasured + zero_body`) are unchanged and &gt; 0, and
- no tickers improved in those runs,

`compile_library_ingest_engineering_tasks_micro` drafts one **ingest** task scoped
to `market_id` (`source=library_ingest_stall`).

### 2. Stall / slowdown follow-up (automatic)

After a library ingest batch that is not already a gap-closure run,
`evaluate_library_ingest_gap_closure_followup` dispatches a pinned intensive
pass when:

- ingest health is **stalled**, or
- the batch **improved 0 tickers** and buy-tier gaps remain
  (unmeasured, zero-body, or `indexed_without_body`), or
- the batch listed tickers as improved but **parity needles did not move**
  (typical euro case: new indexed bodies while `indexed_without_body` on the
  same ticker stays flat — e.g. `C5H.IR` / `TTE.PA` on 2026-09-18)

Partial / `runtime_cutoff` runs still skip when listing discovery itself was
cut off or deepen never started (the discovery time cap is the fix for those).
After the cap, a cutoff deepen that already ran ≥1 ticker and improved nobody
**does** fire. A deepen that **closes** IWB/zero-body/thin on at least one
ticker still skips (leftover gaps wait for the next ordinary deepen). Cooldown
is **6h per `market_id`** so a FTSE intensive does not block euro (and vice
versa). An open library ingest engineering task for that market also skips the
dispatch.

Pinned intensive follow-up prefers **effective** (unparked) IWB tickers, then
effective thin names (`effective_indexed_without_body_tickers`, then
`effective_thin_body_tickers` on the health snapshot). Among IWB/thin names it
prefers tickers that still have IR allowlist URLs. A ticker that already burned a
**zero-yield** intensive pin (no body gain, often empty allowlist) is skipped for
**72h** so stall_slowdown does not re-pin dead names — compile hunter / allowlist
eng instead (`gaps_remain_without_allowlist`).

When pending gap-closure runs finish with gaps still open and **zero refetch
attempts**, compile engineering manually or via:

```bash
ftse-library gap-closure-engineering-compile --market euro_depth --json
```

Euro parked leftovers (`ingest_exhaustion.json`) can be queued with:

```bash
ftse-library parked-hunter-compile --market euro_depth --json
```

The follow-up is wired on **every** library ingest workflow (`euro-ingest-loop.yml`,
`library-ingest-sprint.yml`, `library-ingest-sprint-2.yml`,
`library-ingest-maintenance.yml`). Sprint/maintenance evaluate each market in
the batch JSON; dispatches still run as pinned `euro-ingest-loop.yml` jobs
(`force=true`, same intensive inputs as FTSE weekday follow-up):

```bash
gh workflow run euro-ingest-loop.yml \
  -f market=sp500 -f max_targets=1 -f max_bodies=40 \
  -f max_runtime_seconds=2100 -f force=true \
  -f record_gap_closure=true -f pin_ticker=XYZ \
  -f gap_closure_trigger=stall_slowdown
```

Candidate order uses `select_library_ingest_targets` (unmeasured / zero-body
ahead of IWB). A committed IWB pin cannot exclude unmeasured / zero-body
leftovers — they are prepended to the pin set so body-fill work cannot starve
bootstrap (AED.BR vs ABI.BR on 4–7 Sep 2026). When the weekday loop records
`blocker_ticker` (hit the per-ticker cap or exhausted IR retries), follow-up
prefers that name so the intensive pin is the ticker that held the queue, not
only `health_after.zero_body_tickers[0]`.

Evaluate locally with:

```bash
ftse-library ingest-gap-closure-followup \
  --market euro_depth --loop-json /tmp/euro_ingest_loop.json --json
```

### 3. Gap-closure compile

When a run is recorded with `--record-gap-closure` (or workflow
`record_gap_closure=true`) and the pinned / top-gap ticker still fails after the
pass, `compile_ingest_engineering_task_from_trial` queues a chained ingest task
(same chain limits as FTSE, max 3 rounds).

Gap runs carry `params.market_id` and `params.universe=library` so verification
and gap detection use the market canonical filing index.

## Commands

```bash
# Weekday deepen (sprint automation)
ftse-library ingest-loop --market euro_depth --max-targets 24

# FTSE-standard maintenance (parity markets; discovery scan on by default)
ftse-library ingest-maintenance --json

# Parallel sprint (queue head-start while focus still sprinting)
ftse-library ingest-sprint --json

# Manual gap-closure pass
ftse-library ingest-loop --market euro_depth --max-targets 1 --record-gap-closure \
  --pin-ticker SHELL.AS --gap-closure-review-trigger horizon_scan

# Verification rerun after engineering merge
gh workflow run euro-ingest-loop.yml -f market=euro_depth -f record_gap_closure=true \
  -f pin_ticker=SHELL.AS -f gap_closure_parent_id=igc-YYYYMMDD-01

# Dispatch / gate status
ftse-library euro-ingest-dispatch --json
```

## Workflow hooks (FTSE parity)

| Hook | Workflow | Behaviour |
|------|----------|-----------|
| Sprint ingest (focus) | `euro-ingest-loop.yml` | Runs only when focus `should_run_sprint_ingest` |
| Sprint ingest (parallel 1) | `library-ingest-sprint.yml` | Runs `ingest_parallel_sprint` markets with gaps. An empty backlog still runs the slot. Stream 1 then screens catalogue names until the 220-minute job must stop for the commit, and does not ingest the buy. The cron-job.org jobs stay enabled when the backlog is empty. |
| Sprint ingest (parallel 2) | `library-ingest-sprint-2.yml` | Spare stream: `ingest_parallel_sprint_2`. An empty backlog still runs the slot so the buy queue can be ingested. This stream does not take catalogue names. It loops the handoff queue (one buy, commit, next; an empty queue exits). The 2400s wait is a real euro fetch or a real stream-1 index fetch. A stream-1 catalogue screen does not hold it. Peak-hour skip is a local fallback only. Auto-advances queue on parity. If a real fetch is still going after the wait, the job sets `idle=false`, skips ingest, the handoff loop, the gap-closure follow-up, and the artifact push, and succeeds. |
| Maintenance ingest | `library-ingest-maintenance.yml` | ≤4×/day FTSE-standard scan-then-target (`max_targets=62`) for parity / exhausted leftovers; crowded roster serves **up to 2 markets/slot** by default (`maintenance_capacity.json`, L454) |
| Stall / slowdown follow-up | all library ingest workflows | After stall or `improved=0` leftover gaps (including cutoff deepens that already ran), dispatches pinned `euro-ingest-loop.yml` (`record_gap_closure=true`, `max_targets=1`) via `scripts/dispatch_library_gap_closure_followups.sh`. Spare sprint and maintenance evaluate this only when their ingest step ran (`idle=true`); a predecessor that stays queued does not fail the job for a missing loop JSON. |
| Micro-compile dispatch | `euro-ingest-loop.yml` | After `micro_compiled` or `gap_closure_compiled`, runs `engineering-queue.yml` immediately |
| Post-merge verify rerun | `engineering-queue.yml` | Tasks with `evidence.market_id` rerun **`euro-ingest-loop.yml`**; FTSE tasks still use `ingest-loop.yml` |
| Discovery time cap | `library_ingest_budget.py` | Listing discovery may use at most 25% of `max_runtime_seconds` (1350s of a 5400s euro slot) and scans unmeasured/zero-body, then thin/IWB names, first. Body deepen keeps the rest of the clock. |
| Effort cascade | `library_ingest_cascade.py` / `ingest_effort_cascade` | While `head_needs_fat_slot` is true the head keeps the priority slot. Head and spare width are min(unfilled names, host budget left, time left) for that kind (filing body, daily price, memo); the head job's `max_targets` is that width capped by the job ceiling. One unfilled name reserves one name. Empty strand width is 0. Spares subtract `head_unfilled` only. Fixed 50%/25% cuts are not applied. When the bit is false, spares are not held to those fractions. |
| Ingest scheduler | `library_ingest_scheduler.py` / `ftse-library ingest-schedule` | Live wait on the head, leftover minutes after the euro run, queue fill-down when the assigned stream has no gaps. Peak-hour skip only when head busyness is unknown. Each run also keeps its window and walks seated books: `euro_depth` first while `head_needs_fat_slot`, then the others, moving on when a book's list is done or nothing improves (`ingest_slot_rotation.json`). After those books, the same window works Trading 212 catalogue names already screened `buy` or `strong_buy` toward filing parity. Sprint, sprint 2, maintenance, and the head continuation each keep their own resume cursor, so one slot cannot move another's name. That stays inside the existing slots: no new sprint workflow, and those names are not opened as a market or a strategy book. `ftse-library ingest-slot-rotate` is the head job's continuation after its own pass. |
| Two-lane deepen | `library_ingest_loop.py` | **Lane 1 (all library markets):** weekday mid-ticker cap (`DEFAULT_PER_TICKER_MAX_SECONDS=320`, overridable). Abort the current name and continue the batch. The aborting ticker is `blocker_ticker` and is demoted for 6h so it does not re-head the next slot. **Lane 2:** intensive pin (`--pin-ticker` / `--record-gap-closure`) disables the per-ticker cap and uses the remaining slot. Failed IR allowlist rows are marked `unfetchable` and skipped on later passes (any market). |
| Clean JSON for CI | `euro-ingest-loop.yml` | Uses `ingest-loop --json-path` / `euro-ingest-dispatch --json-path` (not `tee`) so stdout warnings (e.g. PyMuPDF `fitz`) cannot break `GITHUB_OUTPUT` parsing |
| Artifact push | `scripts/push_library_ingest_artifacts.sh` | The lane and catalogue loops commit every 10 finished names or 10 minutes, plus at the end and before the slot deadline. The push stashes allowlisted paths (`docs/data/library/`, `engineering_tasks.json`, `ingest_gap_closure_runs.json`) before `checkout origin/main` and restores only files the job changed. A push rejected because main moved rebases that commit; `catalogue_explorer.json` and `catalogue_home_listings.json` union through a git merge driver. The stash overlay runs again only when the rebase conflicts or the commit becomes empty. |
| pip install retry | `scripts/gha_pip_install.sh` | 4 attempts with backoff for transient PyPI / empty-index flakes (`from versions: none`) |

Parallel sprint auto-advance (`advance_parallel_sprint_on_ingest_parity`, default true) rotates
`market_queue` markets through stream slots when filing parity is met **or leftover
thin/IWB ingest is exhausted** (parked after 3 complete 0-improve runs). When both
stream lists are empty but a queue name regaps, `reseed_empty_parallel_sprint_slots`
(reconcile + dispatch refresh) assigns the next needing markets in queue order so
rotation and handoffs resume without manual policy edits. Each advance and reseed
stores `gap_market_id`, `gaps_before`, `gaps_after`, and `gap_delta` (unmeasured,
zero-body, thin, indexed-without-body) on `parallel_sprint_graduation.history`,
using the same 2-day health-log window as the spare sprint tile. The tile
backfills `filing_health` from that log when the cached dispatch row is missing,
so stream 1 keeps the same before/after counts as stream 2. Who the streams
seat does not change. When the committed
``market_queue`` is sprint-complete, the same picker walks ``DEFAULT_MARKET_QUEUE``
so spare streams front-start graduated-but-not-yet-admitted markets. Unmeasured
and zero-body names are never parked. FTSE-equivalent markets
(`ftse_equivalent_markets`, e.g. sp500) still defer `ingest_parity_markets` until
true raw parity **and** `learning-depth` is green. Exhausted leftovers vacate the
sprint slot and join `ingest_exhausted_markets` so unparked names keep FTSE-volume
maintenance (`library-ingest-maintenance.yml`). Parked leftover tickers are skipped
by targeting; a low-priority `parked_source_hunter` engineering task (back of the
queue, one ticker per compile, chained after merge) hunts a fetchable IR source.
Non-equivalent markets (euro_depth, asx200) use the same `ingest_parity_met` bar
for true parity; exhausted leftovers still get that unparked maintenance pass.

A weekly **ingest director** or a second stock-by-stock deepening engine would
not fix this stall: the intensive pin already exists (`record_gap_closure` +
`compile_ingest_engineering_task_from_trial`). The miss was that follow-up
skipped every cutoff run. Revisit a director only if the intensive path still
returns 0/N after three gap-closure rounds, or we need cross-market ingest
scheduling. Per-ticker time budgets (`L131`) remain the next deepen-throughput
lever if one IR allowlist name still eats the slot.

## Filing-quality bar (all library markets)

`ingest_parity_met()` uses the **live FTSE maintenance bar** for every market:
unmeasured, zero-body, thin-body, and `indexed_without_body` must all be zero.
`sprint_ingest_complete()` is that bar **or** leftover thin/IWB parked after
ingest avenues are exhausted (`markets/{id}/ingest_exhaustion.json`). Parked
names are excluded from the observe-sim / paper learning pool until coverage
improves. Unparked names stay on FTSE-volume maintenance
(`ingest_exhausted_markets`); parked leftovers do not count as
`ingest_parity_met`.

## Maintenance capacity (L454)

Crowded maintenance (≥3 books) serves **`max_markets_when_crowded`** markets per
cron slot (default **2**, sequential, full FTSE volume). State lives in
[`docs/data/library/maintenance_capacity.json`](../data/library/maintenance_capacity.json).
Each maintenance run appends a sample and runs
`ftse-library maintenance-capacity-review --apply`:

| Decision | When |
|----------|------|
| `step_down` | Runtime cutoffs / errors / high median used-seconds |
| `step_up` | ≥4 green samples at current width, headroom under ~35 min, width &lt; 3 |
| `propose_matrix` | Width already 3, roster still ≥6, headroom green — **flag only** (no second workflow yet) |

The per-market `max_targets=62` name cap is usually **not** binding on maintenance
books (recent slots used single-digit targets). Rotation width is the lever.

```bash
ftse-library maintenance-capacity-review --json
ftse-library maintenance-capacity-review --apply --json
```

A capped `parked_source_hunter` engineering task (`priority=low`, score 12) sits
at the back of the queue: ingest loop / `ftse-library parked-hunter-compile` /
hourly `engineering-queue.yml` compile one parked ticker; after that task is
merged, the next ticker compiles. Stall and gap-closure compile ignore this
source so it cannot block higher-priority ingest work.

Buy-tier flip-lag **`no_key_bodies` names that already have memos** use the same
leftover hunter path (not weekday first-memo / N155, not Sunday research-cap
changes). Hourly `engineering-queue.yml` and post-merge `engineering-auto-merge.yml`
run this after the default parked-IWB compile:

```bash
ftse-library parked-hunter-compile --leftover-key-bodies --allow-behind-open \
  --max-hunters 9 --json
```

`--allow-behind-open` queues them while another hunter is `pr_open` (today:
COR / `filings.py`). Clash-aware dispatch waits on overlapping allowlists;
priority 12 stays behind P1 Monday slim. Do not unpark `eng-20261004-03`.
When the priority engineering queue is idle and role-coherence still shows a
compile-cap backlog, `ftse-engineering try-compile-cap-drain` runs **before**
hunter compile (score floor 25) and hunter defers until that backlog is empty —
live-path suggestion drain outranks offline leftover hunts.
Maintenance then uses the same deepen volume as `ingest-loop.yml`
(`max_targets=62`, `max_bodies=40`, 2×/weekday). Do not keep a lighter library
variant — learning needs the same body quality as soon as a market is the
paper/research focus.

Policy `ftse_equivalent_markets: ["sp500"]` changes **measurement only**:

1. **Canonical-only coverage.** `_filing_coverage_for_ticker(..., canonical_only=True)`
   reads only `markets/sp500/screen/research/{TICKER}/`. Bodies that exist only under
   `nasdaq100` (or any other shard) are **unmeasured** for S&P.
2. **Health snapshot** includes `indexed_without_body`, `bodies_min` / `median` /
   `max`, `coverage_scope`, and `ftse_equivalent`.
3. **Do not** append `sp500` to `ingest_parity_markets` until
   `ftse-library learning-depth --market sp500` is green (`learning_ready`).
4. Parallel sprint then sees real canonical gaps (24 targets) instead of a
   maintenance pass that treated shard fallback as zero gaps.

```bash
ftse-library learning-depth --market sp500 --json
# expect filing_ready=false / trajectory_ready=false until depth matches FTSE
```

## Adding a new market

1. Ensure `ftse-library grow` + `screen-lite` produce a buy-tier shortlist.
2. Point `ingest-loop --market {id}` at the market (workflow or cron).
3. Confirm `markets/{id}/ingest_health_log.json` accumulates before expecting stall
   escalation (needs ≥2 runs).
4. Completion gate lives in `library_ingest_dispatch.py` (euro wrapper: `euro_depth_ingest_dispatch.py`).
5. Register cron via `scripts/import_cron_jobs.py` when the market graduates from
   manual pilot.

## Library stall task triage

When `library_ingest_stall` tasks stack up (duplicate DAX parks, reburn loops, or
one broad market title), **`ftse-engineering recover-queue`** and
**`triage-library-stall`** run automated analysis:

| Step | Default | Behaviour |
|------|---------|-----------|
| **Supersede cancel** | on | Cancel older parked/open/pr_open stall rows when a newer same-`market_id` sibling exists (keeps newest `eng-YYYYMMDD-NN`). |
| **Resolved cancel** | on | Cancel parked stalls when a fresh buy-tier health snapshot shows zero filing gaps. |
| **Annotate** | on | Write `evidence.stall_triage` (lanes, focus ticker, bundled flag, recommendations). |
| **Narrow reframe** | off | Rewrite a **parked** bundled task in place to one ticker (`--reframe-bundled` / policy `auto_reframe_bundled_library_stall`). Skips `reburn_loop` parks. |

```bash
# Dry-run (same gates as recover-queue stall pass)
ftse-engineering triage-library-stall --json

# Apply supersede + annotation on committed queue
ftse-engineering triage-library-stall --apply --json

# Optional: narrow reframe for parked bundled work (not reburn)
ftse-engineering triage-library-stall --apply --reframe-bundled
```

Manual split guidance (when automation stays conservative): prefer **intensive pin** /
**parked hunter** / **allowlist batch** per ticker rather than one market-wide eng task.

### Library stall reburn investigation

**Why narrow reframe skips `reburn_loop` by default:** those parks come from PM
`stop_automation_waste` after repeated **engineering-agent** failures with an open task
and **no in-flight PR** — the burn is usually preflight clash, no-diff cap, or stamp lag,
not “task title too broad.” Reframing without clearing blockers re-dispatches Composer spend.

**Investigation subroutine:** `investigate_reburn_loop_library_stall` (called from
`stall_triage` when `reburn_loop` is true) records:

- `primary_hypothesis` — active reburn, preflight clash, no-diff cap, or secondary scope
- `blockers` / `safe_next_steps`
- `allow_narrow_reframe` — true only when automation waste is cleared, preflight is clean,
  and no-diff cap has not tripped

Use **`--reframe-reburn-when-cleared`** (or policy `auto_reframe_reburn_when_cleared`)
to narrow-reframe reburn parks once investigation allows. Plain **`--reframe-bundled`**
still skips reburn rows.

**Auto-unpark (wired):** policy `auto_unpark_cleared_reburn_library_stall` (default **on**)
runs on `recover-queue` / `triage-library-stall` when `reburn_investigation.allow_unpark`
is true **and** traffic + queue-clearing gates are clear (`reburn_unpark_dispatch_gates`).
CLI: `--no-unpark-reburn` to dry-run or apply without reopening.

**Attempt budget (reburn vs completion):** layered limits — task `no_diff_cap` parks after
**2** empty agent runs; queue recovery reopens **failed** tasks up to **2** times with
cooldown; **traffic** `waste_fail_threshold` **3** failures in **6h** with open task and
no PR triggers PM park + dispatch pause. Three is intentionally one step above no-diff so
a single flaky preflight does not instantly fleet-pause, while a fourth full agent run is
still blocked. Tighten to **2** only if reburn parks prove too late in practice.

## Related

- [`euro-depth-sprint.md`](euro-depth-sprint.md) — sprint cadence and Phase 3 gates
- [`engineering-sync.md`](engineering-sync.md) — post-merge verify + gap-closure chain
- [`market-sharded-learning.md`](market-sharded-learning.md) — ladder / shard phases
