# Ops monitor

Daily operational health checks for cron-driven workflows, committed
artifacts, ingest stall detection, and the engineering queue.

Ops monitor is the daily driver for **Lane A/B** intensive clearance (ingest stall
micro-compile, `so-what --apply`, engineering redispatch). Interpret post-run themes
via [`post-run-improvement-clearance.md`](post-run-improvement-clearance.md) — do not
treat Persistent weaknesses as N separate alert emails.

## Full automation wiring

**Any new component must be fully wired into automation so findings are usable** —
not shipped as CLI / manual-only. Applies to observe instruments, health checks,
utilization audits, and similar surfaces that produce actionable findings.

### Minimal bar (ship-blocking)

| Requirement | What “done” means |
|-------------|-------------------|
| **Scheduled trigger** | Invoked from daily ops-monitor `collect_ops_findings` (preferred) **or** a named workflow with cron / documented dispatch. No “remember to run the CLI.” |
| **Persisted finding** | When the condition fires, a finding lands in committed `docs/data/ops_status.json` (stable `title`, `severity`, `category`) via the ops-monitor artifact commit. |
| **Runbook mention** | Named in this doc (or a sibling instrument doc linked from here). |
| **CLI optional** | Manual `ftse-*` flags are for drill-down only — never the sole production path. |

### Observe vs auto-fixable lanes

| Lane | `auto_fixable` | Outcome when red |
|------|-----------------|------------------|
| **Observe / warn-only** | `False` | Finding + ops email / project-traffic PM handoff. Does **not** deepen ingest, rememo, or mint eng tasks from the finding alone. |
| **Auto-fixable** | `True` | Safe heal path in ops-monitor (or a documented supervised draft). Heal → re-verify before email. |

Do not promote an observe instrument into auto-fix / eng spray without an explicit
lane change and readiness gate (see N152 / P1 pin rules).

### Optional (not ship-blocking — queue with `ftse-defer`)

- A dedicated workflow beyond the shared ops-monitor cron.
  (Wanted-but-not-now = queued behind P1/P2; see [priority-queue-wording.md](priority-queue-wording.md).)

**Shipped above the bar:**

- **Data self-heal** (owner 2026-12-18) — `data-self-heal.yml` on every data-side
  workflow completion that failed, timed out, or succeeded with a failed step,
  plus an hourly finding sweep. Activity log `docs/data/self_heal_log.json`.
  `check_data_self_heal` is warn-only for the loop's own health
  (`auto_fixable=false`). See [data-self-heal.md](data-self-heal.md).

- **Overnight auto-review** (owner 2026-12-23) — collates overnight GHA runs and
  open ops warns into `docs/data/overnight_gha_snapshot.json` and
  `docs/data/morning_digest.json`; finding **Overnight auto-review**
  (`auto_fixable=false`); Daily hub Status **Overnight** row. Ops-monitor refreshes
  the digest observe-only; **02:45 UTC** `overnight-auto-review` runs rectification.
  See [overnight-auto-review.md](overnight-auto-review.md).

- **Committed dashboard data invariants** — Dashboard jobs commit `docs/data` with
  `[skip ci]`, so PR CI does not rerun research cohesion or pound-cap tests.
  Daily `ci-data-invariants.yml` on **main** runs `pytest -m committed_data` plus
  `scripts/check_committed_data_json.py` and `ftse-committed-data-invariants check`.
  Before the email-report `[skip ci]` commit, `ftse-committed-data-invariants gate`
  blocks publish when the verdict triangle disagrees or a neutral / caution / pass memo
  would land as accumulate on `latest.json` or a per-ticker snapshot. Daily
  `check_committed_data_invariants` in ops-monitor emits **Committed dashboard data
  invariants failed** (`severity=warn`, `auto_fixable=false`) when checks fail on
  committed main.

- **Committed artifact pair gate** — Jobs that push via `scripts/gha_commit_artifacts.sh`
  run `python3 -m value_investor.committed_data_invariants_cli check-pairs
  --paths-file …` only when the commit touches `strategy_book_observe.json`,
  `strategy_book_post_sale_notes.json`, or `ops_status.json` (fail-closed on mismatch;
  other ingest paths skip the gate entirely). The gate reads the **working tree** for
  pair content (same as nightly); it does not require observe and post_sale notes in
  the same commit when notes lag within tolerance. ``restored`` in
  ``gha_commit_artifacts.sh`` is the job’s **changed** owned paths from ``git status``,
  not the full ``GHA_COMMIT_OWNED`` list. Writers of ``strategy_book_observe.json`` on
  main: ``strategy-book-forward.yml`` forward job (#1811 rebuilds post_sale in that
  job); ``email-report.yml`` may overlay it when changed; ``prices_only`` close refresh
  does not. Pairs today:
  `strategy_book_observe.json` ↔ `strategy_book_post_sale_notes.json` (same rules as
  nightly `test_committed_notes_match_the_observe_store`; forward rebuild is in
  [#1811](https://github.com/jamiefuller320/value_investor/pull/1811)) and
  `ops_status.json` finding `lane` fields. Forward-walk module pin identity stays on
  nightly `committed_data` pytest — not in this gate. Daily
  `check_committed_artifact_pairs` emits **Committed artifact pair drift**
  (`severity=fail`, `auto_fixable=false`). Drill-down:
  `ftse-committed-data-invariants check-pairs` (full tree) or `check-pairs --paths …`.

- **Tier-0 workflow run health** — `check_workflow_run_health` (daily
  `collect_ops_findings`) reads each tier-0 workflow on **main** with one bounded
  GitHub Actions list call per workflow (`ci-main-nightly`, `ci-data-invariants`,
  `ops-monitor`, `ingest-loop`, `strategy-book-forward`). It persists
  `docs/data/workflow_run_health.json` (RCA class + signature via
  `workflow_failure_classifier.classify_workflow_failure`, log excerpt for the latest
  unresolved failure only, capped log fetches per pass). Findings:

  - **Main workflow failed: {name}** — `severity=fail`, `email_highlight=true` (D1) on
    the first unresolved main failure since last success (supersedes warn-only
    `Recent workflow failure` for tier-0 latency).
  - **Workflow failure streak: {name}** — `fail` when ≥2 unresolved failures share the
    same signature (24h) or ≥3 main failures land within 6h.
  - **CI Main Nightly** — the main-fail summary line includes a nightly rollup hint (no
    second duplicate finding).

  **Ops-monitor self-lock:** failed runs where the `monitor` job's **Run ops monitor**
  step succeeded and only **Fail job if ops monitor exited non-zero** failed are
  classified `findings_exit` and excluded from tier-0 unresolved counts (intentional
  exit on unfixed findings, not a monitor crash). The same runs count as the workflow's
  last fresh anchor for **Workflow overdue: FTSE Ops Monitor** and for
  `workflow_run_health.json` `last_success_at` (schedule ran and committed findings;
  only missed slots and real monitor crashes stay overdue).

  Ops email puts tier-0 **registry** rows above the fold (**PR8**): **Still open** vs
  **Fixed during this pass** (recovery run / ladder action). Recovery runs in flight mark the
  main-fail finding `fixed=true` for the needs-investigation list; the highlight block still
  lists them under fixed-in-pass until the registry clears. `auto_fixable=false`.

- **Owner surfacing (PR8)** — After each collect/apply pass, `refresh_workflow_run_health_hub`
  writes `docs/data/workflow_run_health_hub.json` (open vs `fixed_in_pass` per tier-0 workflow).
  **`workflow_run_health.json`**, **`workflow_run_health_hub.json`**, and
  **`meta_workflow_health.json`** are **`GHA_COMMIT_OWNED`** only. Do not also list them under
  **`GHA_COMMIT_OPTIONAL`**: `gha_commit_artifacts.sh` drops optional paths from the owned
  snapshot (`if path in optional: continue`), so a dual-listed path never uses the owned overlay.
  Optional paths overlay only when `origin/main`'s blob at checkout equals the blob now (file
  unchanged on main since `START_SHA`); otherwise the optional restore is skipped so ingest /
  engineering-queue commits are not clobbered. New optional files can still land when both blobs
  are absent (see `test_ops_monitor_commit_adds_new_optional_store`).
  Daily hub task **`gha:main-ci-red`** (`workflow_run_health_surfacing.build_workflow_run_health_hub_items`)
  ranks above the generic GHA failure bundle. **D3:** `ftse-ops-monitor run` exits **0** when every
  `ops_warning` **fail** / **critical** row is `fixed=true`; any unfixed fail still exits **1**
  (`ops_monitor_github_actions_exit_code`), except existing deferrals (`email_deferred`,
  `--allow-workflow-stale-exit-zero`).

- **Fix-authority ladder (PR4)** — `apply_auto_fixes` runs
  `workflow_fix_authority.apply_workflow_fix_authority_ladder` on **Main workflow failed**
  rows using `workflow_run_health.json` RCA fields:

  | Tier | Authority |
  |------|-----------|
  | **T0** | Bounded `gh run rerun --failed` for `transient_infra` when
    `data_self_heal.choose_playbook` says `rerun_transient` / `clear_stale_lock`; max **2**
    per workflow+signature / **24h**; honour `wait_cooloff` (no rerun). Two failed T0 verifies
    on the same signature escalate to **T2**. |
  | **T1** | Existing ops-monitor auto-dispatches (overdue, lane heals, close refresh, …). |
  | **T2** | Supervised engineering task with log excerpt + RCA (`auto_merge=false`; overnight
    cap unchanged). Dedupes against open tasks from **ci_failure**, **data_self_heal**,
    **workflow_failure**, or ladder (`run_id` or `workflow`). `regression_ci` on **ci.yml** /
    **ci-main-nightly.yml** defers one ops pass to **ci-fix** before drafting (`ci-fix-responder`
    drafts from pytest `FAILED` lines or **docs/ write guard** porcelain paths). Allowed paths
    derive from RCA/lane (`src/`, `tests/`, `scripts/`, workflow, `docs/ops`) and narrowed pytest
    or write-guard scopes when logs match. Max **3**
    auto-dispatches per signature / **week**, then Daily hub (T3). |
  | **T3** | Hub only — strategy / live-capital / gate / LLM markers; `strategy-book-forward`,
    sealed-book paths. |

- **Meta lane (PR7)** — `check_meta_workflow_failures` scans **`serial-workflow-coalesce-dispatch.yml`**
  (coalesce `JSONDecodeError`), **`engineering-agent.yml`** (stale `task_id` / empty queue when work is
  already `pr_open`), and **`import-ingest-crons.yml`** (HTTP **401** flakes). **Excludes** PAT/token
  rollups resolved **#1804**. One **warn** finding per signature per **local day**; registry
  `docs/data/meta_workflow_health.json`. **`apply_auto_fixes`** runs **`apply_meta_workflow_ladder`**
  (T2 via fix-authority dedupe, narrow `allowed_paths`). **Engineering agent** skips dispatch exit 0 when
  the requested task is closed / `pr_open` or a matching `cursor/<task_id>-*` PR is open (29 Dec group E).

  Every automated step appends to `self_heal_log.json` (`source=workflow_fix_authority`) and
  `workflow_run_health.json` → `ladder_actions`. After T1 dispatches in **`run_ops_monitor`** (apply pass), **post-heal verify**
  runs committed pair + `committed_data` invariants; failures unmark `fixed:true` on dispatch
  findings. Registry stores are **`GHA_COMMIT_OWNED`** (`meta_workflow_health.json`,
  `workflow_run_health.json`, `workflow_run_health_hub.json`).

- **CI pytest shard durations** — PR CI balances pytest shards using
  `tests/ci_pytest_durations.json`. Nightly full checkout on main runs
  `refresh-ci-pytest-durations` in `ci-main-nightly.yml` after green shards.
  Daily `check_ci_pytest_durations` emits **CI pytest durations store stale** or
  **CI pytest shard load imbalanced** (`severity=warn`, `auto_fixable=false`)
  when `generated_at` is older than 14 days or estimated shard spread exceeds
  600s. See [ci-sparse-checkout.md](ci-sparse-checkout.md) and
  [ci-fix-automation.md](ci-fix-automation.md).

- **Strategy book post-exit counterfactual** — observe-only path after an early primary close, from the exit through session 63 from the fill, with matched excess versus the same market's cheap names. Daily `check_strategy_book_post_exit_counterfactual` refreshes `docs/data/strategy_book_post_exit_counterfactual.json` (`auto_fixable=false`). The weekday forward job also rewrites it after the walk. Frozen at maturity. Does not reopen a position, change the sealed exit, or rewrite post-sale notes. `influences_live=false`. See [strategy-book-post-exit-counterfactual.md](strategy-book-post-exit-counterfactual.md).

- **Strategy book memo Call63 scoring** — observe-only sealed instrument (`memo-call-v0`) that scores every primary entry-rule candidate's `research_call_63` against matched excess at 20 and 63 sessions after the fill. Daily `check_strategy_book_memo_calls` refreshes `docs/data/strategy_book_memo_calls.json` and appends the ledger (`auto_fixable=false`). `influences_live=false`. See [strategy-book-memo-calls.md](strategy-book-memo-calls.md).

- **Strategy book weekly leading board** — observe-only rollup of fair-cost and matched-excess medians at 10 / 21 / 63 sessions (`basis: hold_to_horizon_mark_ignores_actual_exit` — fill close to the Nth session on the chart, not the book's exit), regime splits (supportive fair-cost vs stressed whole-market proxy excess), Call63 spread at 20 sessions, launch share, demo fill slippage, and selection top-quintile excess (with `status` when `composite_score` is missing on episodes). Daily `check_strategy_book_leading_board` refreshes `docs/data/strategy_book_leading_board.json` (`auto_fixable=false`). Every block is `leading_only`; it does not feed promotion or gates. The **Strategy book leading board refreshed** info finding rolls into the Sunday weekly ops info digest. Spec: Project store `docs/faster-learning-options.md` (ranked option #1).

- **Strategy book cash-limited FTL sibling pair** — observe-only two-slot sibling experiment (`cash-limited-ftl-pair-v0`): cash-limited sizing on every primary buy signal, pseudo-deposit ramp, book A keeps session-63 FTL vs book B `ladder_no_deadline`. Daily `check_strategy_book_cash_limited_ftl_siblings` refreshes `docs/data/strategy_book_cash_limited_ftl_siblings.json` and claims `docs/data/strategy_book_sibling_slots.json` on first run (`auto_fixable=false`). `influences_live=false`. See [strategy-book-cash-limited-ftl-siblings.md](strategy-book-cash-limited-ftl-siblings.md).
- **Strategy book idle-cash tracker twin (L733)** — observe-only capital-path twin (`idle-cash-tracker-twin-v0`): same primary fill and exit sessions since cold start **2026-12-28**; idle cash in the equal-weight forward tracker vs uninvested cash. Daily `check_strategy_book_idle_cash_tracker_twin` refreshes `docs/data/strategy_book_idle_cash_tracker_twin.json` (`auto_fixable=false`). Not mirrored to demo. `influences_live=false`. See [strategy-book-idle-cash-tracker-twin.md](strategy-book-idle-cash-tracker-twin.md).
- **Strategy book candidate counterfactual ledger** — observe-only instrument (`candidate-counterfactual-v0`) that records every primary entry-rule candidate on each signal day (filled, slot-skipped, gate-rejected) with `skip_reason`, then scores hypothetical fair-cost episode % at 10 / 21 / 63 sessions on the fixed-stake v0 basis (same hold-to-horizon marking as the leading board). Daily `check_strategy_book_candidate_counterfactual_ledger` refreshes `docs/data/strategy_book_candidate_counterfactual_ledger.json` and appends first-seen rows to the ledger (`auto_fixable=false`). `influences_live=false`. Does not replace memo Call63, the leading board, or the regime-wait shadow. Spec: Project store `docs/faster-learning-options.md` (ranked option #2). See [strategy-book-candidate-counterfactual-ledger.md](strategy-book-candidate-counterfactual-ledger.md).

- **L703 outcome-scored memo model shadow** — `composer-2.5` and `grok-4.6` write shadow memos on real strategy-book signals. Each block or pass is scored against the 63-session outcome, with the memo-free shadow's 10- and 20-session marks. Daily `check_strategy_book_memo_model_shadow` reads the store (`auto_fixable=false`). The weekday forward job requests the memos. `inconclusive_keep` leaves `composer-2.5` in place. See [strategy-book-memo-model-shadow.md](strategy-book-memo-model-shadow.md).

- **Agent token usage** — every Cursor SDK agent run appends real token counts
  and server cost to a new shard under `docs/data/agent_usage/`. Daily
  `check_agent_token_usage` rolls shards plus `docs/data/agent_usage_cost_backfill.json`
  up to `docs/data/agent_usage_weekly.json`
  and emits an observe finding (`auto_fixable=false`). Null
  `token_usage_weekly_warning_raw_usd` is measuring mode (info). A set
  threshold warns at 80% and over 100% of week-to-date raw cost. The
  estimated-USD `weekly_ops_cap_usd` gate is unchanged. See
  [agent-token-usage.md](agent-token-usage.md).

- **L546 SEC filing_aligned twin** — observe twin feeds SEC companyfacts into
  `reconcile_fcf` `filing_aligned` for US memos (`docs/data/sec_filing_aligned_twin.json`);
  daily via `check_sec_filing_aligned_twin`; `influences_live=false`. The same
  store carries the N292 sealed fill-only arm (`fill_only`, epoch
  `sec-fill-only-twin-v0`): SEC fills only where Yahoo lacks the year's OCF or
  capex row, and a ledger scores each fill once Yahoo publishes that year. See
  [sec-companyfacts.md](sec-companyfacts.md).
- **L665 Trading 212 catalogue refresh** — weekly workflow
  `t212-catalogue-refresh.yml` (Monday 05:00 UTC) fetches the instrument catalogue
  and rebuilds library overlays when `TRADING212_*` secrets exist; daily
  `check_t212_catalogue_freshness` warns when committed meta is older than 14 days.
  That warn is auto-fixable when meta is present: the daily pass dispatches
  `t212-catalogue-refresh.yml` if no run is active. Missing meta stays
  observe-only until the API secrets exist. See
  [t212-catalogue-refresh.md](t212-catalogue-refresh.md).
- **L461 / L640 / lab learning strip** — instrument-specific **Observe utilization**
  dashboard on Queue & hunter + Analysis (`docs/data/observe_utilization.json`),
  with freshness / trajectory, staleness banners, (L640) a cue_consumer_mft card
  for open/closed episodes + MoM lever stubs, (L652) parallel timing lenses, and
  a combined **Lab learning progress** strip (fair-cost primary + drawdown /
  concurrence×outcome / outcome-gap companions; `influences_live=false`).
- **L460** — raw instrument stores (`buy_tier_flip_lag.json`,
  `decision_input_inventory.json`, `library_decision_input_inventory.json`,
  `p1_first_run_pin.json`,
  `universe_filing_archive_miss_rate.json`) in
  ops-monitor `GHA_COMMIT_OPTIONAL` so
  daily cohort history persists in git (email-report excludes them so a broad
  `docs/data` overlay cannot rewind fresher ops commits).
- **L463** — **Lifecycle maturity mix trajectory** on Lifecycle → **Maturity mix**
  (`docs/data/lifecycle_maturity_trajectory.json`): per-market held-column
  shares / median age / UW-by-stage with freshness + Better/Worse history.
  Observe-only; **separated** from cumulative `beat_market`, exit_shadow,
  L462 WoW NAV, N153 FX, and decision-review. Ops finding only when the
  series is missing/stale (`auto_fixable=False`).
- **L468** — weekday **light** `lifecycle_board.json` refresh inside
  `check_lifecycle_maturity_trajectory` (via existing `write_lifecycle_board`,
  not a full email-report publish) so Maturity mix `surface_freshness` stays
  inside the ~30h content window between Sunday publishes. Board is in
  ops-monitor `GHA_COMMIT_OPTIONAL`; Pages deploys after a successful ops
  artifact push.
- **Post-hsr freeze-extras (PR #1035 / L585)** — after inconclusive US
  holdouts, `check_post_hsr_policy` refreshes `docs/data/post_hsr_policy.json`
  (freeze on, strand A kept, N200/N201 named not registered). Observe-only
  (`auto_fixable=False`); store in `GHA_COMMIT_OPTIONAL`. Runbook:
  [post-hsr-freeze-extras.md](post-hsr-freeze-extras.md).
- **Human tasks board** — `docs/data/human_tasks_board.json` (+ durable
  `human_task_acks.json`) rebuilt at the end of each ops-monitor run from the
  checklist + existing analysis artifacts. Automation tab click-to-view cards
  sort new/changed analysis first; Acknowledge / Approve via dashboard-bridge
  (`human-task-ack`) are observe-only. Both JSON files are in
  `GHA_COMMIT_OPTIONAL`.
- **Daily hub + UI reconciliation** — `docs/data/daily_focus.json` (Cap C morning
  board), `docs/data/daily_hub_history.json` (History session), and
  `docs/data/ui_state_reconciliation.json` (Cap B dashboard health) rebuilt at
  end of ops-monitor after the human-tasks board — including the **02:30 UTC**
  early slot so the hub is fresh before 04:00 Europe/London. Automation →
  **Daily** (`#automation/daily`) is the collated cockpit (Today + History);
  **Ops** shows the reconcile table (includes `daily_hub_local_date_matches_today`
  and `dashboard_v2_stores_present_and_fresh` for `docs/v2/` page integrity,
  Today-tab store presence/freshness, the strategy-book review queue
  `strategy_book_review_queue.json`, and the primary post-sale notes
  `strategy_book_post_sale_notes.json`). If the latter warns, triage observe-only:
  restore missing v2 assets or rerun/publish the writer for stale JSON in
  `docs/data/` — do not rememo from the finding alone.
  Findings titled **UI state reconciliation drift** are observe-only
  (`auto_fixable=False`). Accept / Discuss recommendations queue via
  `daily-focus-ack` / `daily-discuss` (inbox: `daily_discuss_inbox.json`).
  Accept-streak hints are observe-only — never auto-flip checklist `automated`.
  Morning board also emits **market warning triage** rows (deepen / dismiss /
  park) from open `market_status` admission flags and ingest deviations, plus
  **at most one** unmatched **workflow/CI failure** Daily-hub task
  (`gha:workflow-ci-failures`) with proposed solutions appended until acked
  for the local date (`docs/data/gha_failure_triage.json`; finding
  **GHA failure needs Daily-hub triage**, `auto_fixable=False`).
  Dispatch HTTP 403 / missing `actions: write` is allowlisted (hygiene scan +
  supervised YAML task) and does **not** mint a hub rec.
- **Daily hub Focus relevance** — `check_daily_hub_relevance` compares Focus
  titles/summaries + aim line to committed P1/P2 phrase anchors
  (`docs/data/daily_hub_priority_anchors.json`). Finding **Daily hub Focus
  stale vs spend priorities** is observe-only (`auto_fixable=False`); result
  store `docs/data/daily_hub_relevance.json` is in `GHA_COMMIT_OPTIONAL`. See
  [Daily hub Focus relevance](#daily-hub-focus-relevance).
- **Post-sell cue digest (package M)** — `check_post_sell_cue_digest` rolls up
  timing + selection experiment cues from N200 levers, exit-timing/shadow
  readiness, control closed sells, and archive near-miss priors. Each selection
  row/cue joins `rebalance_log` for an epoch key (fail closed if join fails).
  **Widen beyond FTSE control closed sells is gated** until every cue/row
  carries that key (owner fork F). Finding
  **Post-sell cue digest (observe)** is observe-only (`auto_fixable=False`);
  store `docs/data/post_sell_cue_digest.json` is in `GHA_COMMIT_OPTIONAL`.
  Selection skeleton feeds **N205** design only (not sealed). Hub Status/Push/Explore
  consume `hub_feed` (**L620** — fail closed if missing). See
  [post-sell-cue-digest.md](post-sell-cue-digest.md).
- **Post-sale review queue (package M)** — `check_post_sale_review_queue` builds
  the per-exit review queue across all sealed Lifecycle books (N200/N201/N206/N210+)
  plus FTSE control (`buy_tier_level`), with dual-horizon chart windows and
  deterministic framing (L633 plain-language strengths/weaknesses +
  `learning_point_forward` + same-day soft bias). Accept/Comment labels land in
  `post_sale_review_labels.json` via dashboard bridge (never fills/knobs).
  Findings: **Post-sale review queue (observe)** plus reply-pending /
  unreplied-Comment / empty-trail warns (`auto_fixable=False`). See
  [post-sale-review-queue.md](post-sale-review-queue.md).
- **Entry-blind review queue (package M, v0)** — `check_entry_blind_review_queue`
  builds `docs/data/entry_blind_review_queue.json` for lab / interesting buys
  with PIT charts hard-clipped at buy day (no post-fill path / realized %).
  Accept/Comment labels land in `entry_blind_review_labels.json`. Sibling
  `check_entry_revisit_review_queue` builds the fixed buy+28d outcome queue
  after blind Accept/Comment (`entry_revisit_review_queue.json`). Findings:
  **Entry-blind review queue (observe)** plus reply-pending / unreplied-Comment
  warns (`auto_fixable=False`). Exit stages + missed-opp digest stay parked.
  See [entry-blind-review.md](entry-blind-review.md).
- **Entry news polarity cite (L650, observe)** — bound onto each `entry_blind`
  card during the same refresh (`entry_news_polarity` field) from offline news
  manifests + L225 lexicon + N90/N86 journal (hard **90d** PIT lookback ending
  buy-day; cite `age_days`/`freshness` metadata only — no fade into the label).
  Cohort rollup `docs/data/entry_news_polarity.json`; finding via
  `check_entry_news_polarity` (**Entry news polarity (observe)**,
  `auto_fixable=False`). Never strand-A veto / Package L. See
  [entry-news-polarity.md](entry-news-polarity.md).
- **Parallel timing lenses (L652, observe)** — `check_parallel_timing_lenses`
  builds `docs/data/parallel_timing_lenses.json` from shared
  `cue_consumer_mft` / `entry_blind` candidates: owner-locked buy trio + sell
  learning quartet + mechanical baseline; daily keep-looking / enter / abandon;
  concurrence companion; outcome gaps `had_but_ignored` /
  `missing_that_might_help`. Compact summary bound onto entry_blind cards;
  observe-utilization instrument card. Finding **Parallel timing lenses
  (observe)** (`auto_fixable=False`). Never Package L / sealed zoo / N241
  sizing. See [parallel-timing-lenses.md](parallel-timing-lenses.md).
  **Frozen by the owner 2026-11-29:** the store keeps its history and the
  only finding is **Parallel timing lenses frozen** (`info`). See
  [observe-instrument-freezes.md](observe-instrument-freezes.md).
- **Lab learning progress (observe strip)** — `check_lab_learning_progress`
  joins MFT + L652 into one weekly learning card on Observe utilization
  (open/closed, median fair-cost, MoM levers, shadows; looking/entered/abandoned
  + concurrence + per-lens entered; drawdown / concurrence×outcome / gap-theme
  companions fail-closed to "—" / awaiting). Finding **Lab learning progress
  (observe)** (`auto_fixable=False`). Rollup only — does not refresh MFT/L652
  stores. Never Package L / N241.
- **Cue-consumer MFT lab (super book)** — `check_cue_consumer_mft` arms/refreshes
  the declared-incomparable fixed-stake mid-flight-tune observe lab
  (`cue_consumer_mft`): epoch0 arm marker + mid-flight `knob_epoch_started_at` /
  `tune_spec_id` / `max_open_positions` (cap **50** as of 2026-11-01 epoch-1;
  stratify pre/post via `epoch_history`), Package M autopsy alignment feed,
  judgment-in-the-round schema stub, Q8B non-mechanical open-autopsy cohort
  propose/freeze, and — when start-gate eligible — the **lab paper episode
  walker** (PIT cue → fixed-stake open/close on the lab book only; no sealed
  spawn). Thin-emit / novelty / cap / cull stubs remain for spawn path.
  Observe-only (`auto_fixable=False`); never Package L / never strand-A
  promote; does not steal Data P1 fat slot. See
  [cue-consumer-mft.md](cue-consumer-mft.md). **Frozen by the owner
  2026-11-29:** the store keeps its history and the only finding is
  **Cue-consumer MFT lab frozen** (`info`). See
  [observe-instrument-freezes.md](observe-instrument-freezes.md).
- **Ingest lane early stop** — `check_ingest_lane_early_stop` (info, observe-only)
  when `docs/data/library/ingest_lane_last_run.json` records a lane that ended on
  an empty backlog or an idle streak. Not a stall warning.
- **Ingest occupancy mismatch** — `check_ingest_occupancy_mismatch` writes
  `docs/data/ingest_occupancy.json` every ops-monitor run and warns only when
  the euro badge says `sprint` and `head_needs_fat_slot` is false
  (`auto_fixable=false`). The same row is on `queue_health.ingest_occupancy`.
  Occupancy is that bit, not the badge. See the check table below.
- **Ingest post-run review** — `check_ingest_post_run_review` reads the last run of the catalogue walker, both deepen slots, the live FTSE ingest loop, and seated-market maintenance. A corrupt FTSE health log and one stalled-ingest micro-compile are the existing safe heals (`auto_fixable=true` only while pending). Rememo widening, a new market sprint, N280, thin memos, and N138 are **Ingest review needs authorisation** (`auto_fixable=false`). Store `docs/data/ingest_post_run_review.json` is in `GHA_COMMIT_OPTIONAL`. See [Ingest post-run review](#ingest-post-run-review).
- **Catalogue explorer** — `check_catalogue_explorer` reads
  `docs/data/library/catalogue_explorer.json` (plus rolling re-screen history
  under `catalogue_explorer/history/`) and files an info finding
  (`auto_fixable=false`). The title stays **Catalogue explorer**. It quotes
  the last name, venue, total seconds, and screen seconds, plus names
  screened, seconds per screen, signals, buys handed off, buys ingested, and
  skips. It also counts names screened per venue, home-listing resolutions
  by basis (`isin`, `lei`, `library_sibling`, `manual`) plus unresolved, from
  `docs/data/library/catalogue_home_listings.json` when that cache exists,
  and buy-tier filing rollups: key-body parity (F9-B completion), open
  fillable names, awaiting home listing, and set-aside counts by reason.
  Strict all-bodies parity stays on each handoff as `all_bodies` for
  observability. Stream 1 screens one unheld stock at a time, US then Xetra
  then LSE, then CA, PA, MC, SW, BE, AT, AS, PT, and BB (Euronext Brussels,
  Yahoo `.BR`).   A name already screened `insufficient_data`, or a buy with
  no filings, is re-screened once when a home listing resolves, without
  clearing the rest of the cursor. A GLEIF or OpenFIGI transport failure
  backs that name off (`retry_count`, `next_try_at`) and the walk takes the
  next candidate. After four failures the name is a cached miss. When
  candidates remain and the re-screen has not moved for 24 hours, the check
  also warns **Catalogue home re-screen stalled** (`auto_fixable=false`).
  A retry row is not progress. Stream 2 does not take catalogue names;
  it ingests the buy queue one name at a time, and an empty queue exits.
  The 2400-second wait is only for a real euro fetch or a real stream-1
  index fetch. A stream-1 catalogue screen is not that wait. Both streams
  already run in `library-ingest-sprint.yml` and
  `library-ingest-sprint-2.yml`. Manual drill-down is
  `ftse-library catalogue-explore --one` and
  `ftse-library catalogue-handoff --one`. The check does not fetch and does
  not add a screener. An unreadable state file warns **Catalogue explorer
  state unreadable** (`auto_fixable=false`) and is left in place: replacing it
  with an empty cursor would drop the walk. The screen and handoff loaders
  refuse to save over that file. See
  [t212-catalogue-refresh.md](t212-catalogue-refresh.md#catalogue-explorer).
- **Missing-IR allowlist stall** — ops finding when focus **or spare sprint**
  `unmeasured_stuck` / `zero_body_stuck` tickers still have empty IR allowlist
  after ≥2 intensive 0-improve pins (`check_missing_ir_allowlist_stall`,
  `auto_fixable=False`; severity `high` on focus head, `warn` on spare —
  e.g. DAX `G1A.DE`). Complements Daily deepen Discuss; aims at IR seed,
  does not auto-park unmeasured. Gap-closure eng compile also prioritizes
  coverage-hole + empty-allowlist pending runs over stale IWB rows.

Also pinned in root [`AGENTS.md`](../../AGENTS.md#full-automation-wiring-required).

**Heal → re-verify → report** (when `--apply` / default in CI):

1. Detect findings (artifacts, ingest health, workflows, engineering queue, Phase B
   structured-verdict producer progress, claimed-vs-landed indicator integrity
   (**L389**), …)
2. Apply **safe auto-fixes** (below)
3. **Re-run detection** so overall status reflects post-fix truth
4. Draft supervised tasks / send email only for **unfixed** warn/fail
5. On email send: hand the same findings to project-traffic PM with the email body
   and a planned rectification (auto-fix only within PM v1; see
   [project-traffic.md](project-traffic.md#ops-monitor-email-handoff-l397))

**Safe auto-fixes:**

- Reconcile orphaned `pr_open` engineering tasks (no matching open PR)
- Restamp `open` → `pr_open` when a live engineering PR already exists (stamp lag after orphan-reconcile races; unblocks scoped auto-merge)
- Normalize corrupt `ingest_health_log.json` (with sibling backup)
- Micro-compile ingest engineering tasks when buy-tier filing ingest is stalled
- **Thin-memo factory heal** when `thin_memo_counted_as_coverage` is open: deepen
  zero-body focus library memos, body-lag rememo pending names (when Cursor API
  key present), refresh `system_gaps.json` — same Lane A path as euro-ingest-loop
  (see [so-what-gap-closure.md](so-what-gap-closure.md#thin_memo_counted_as_coverage))
- Market-rotating library eng gap burn-down when the ingest eng slot is free ([`market-eng-gap-burndown.md`](market-eng-gap-burndown.md))
- Grade parked engineering tasks and auto-cancel duplicates of merged work
- Quarantine corrupt or duplicate backtest history snapshots (see [backtest-health.md](backtest-health.md))
- Dispatch `t212-catalogue-refresh.yml` when **Trading 212 catalogue stale** has catalogue meta older than 14 days and no refresh run is active (read-only metadata; missing meta stays observe-only)
- Dispatch `universe-filing-archive-pack.yml` when **Universe archive pack bottleneck review stale** and the pass is inside the archive quiet window (weekend, or weekday 21:00–05:00 UTC). No `allow_outside_quiet`, no cap override. The workflow's own gate still suspends on focus pressure. Outside the quiet window the stale warn stays observe-only. Errors and a dominant-stage note stay observe-only
- Reconcile engineering queue sync issues and redispatch when the agent failed on a stale task id (see [engineering-sync.md](engineering-sync.md))
- Detect **queue merge-sync lag** (`pr_open`/`open` after GitHub merge) and hand it to the project-traffic PM controller; **email only if PM remediation cannot clear it**
- Detect **automation waste** (engineering-agent Composer reburn; Cursor workflow fail loops) and hand remediable signals to project-traffic (`stop_automation_waste` parks + pause)
- Warn **Open PR conflicts with main** (observe, `auto_fixable=False`) — see [Stale open PRs](#stale-open-prs)
- Warn **Red PRs triage** for all open PRs with failing checks on the current head
  (not only `cursor/eng-*`): structured why-not-auto-fixed codes, INITIATE safe
  heals (`rerun --failed`, `pr_ci_test_heal`, main `ci_failure` queue) or PROPOSE
  fix comments — see [Red PRs triage](ci-fix-automation.md#red-prs-triage).
  Persists `red_prs_triage_snapshot` in `ops_status.json` (`auto_fixable` when
  INITIATE ran; D3-safe warn severity).
- Warn **Engineering PR CI not green** for `pr_open` tasks while the heal path may
  still run (`auto_fixable=False`); severity becomes **fail** only after the heal
  path is closed (dispatched or ineligible) and CI stays red on the same head for
  ≥24h — see [Engineering PR CI not green](#engineering-pr-ci-not-green). Persists
  `traffic_stuck_snapshot` from the embedded project-traffic pass
- Suppress “recent workflow failure” alerts while a recovery run for that workflow is already in flight
- Suppress workflow-overdue findings while a run is in flight, or before that workflow’s `WORKFLOW_EMAIL_READY_UTC` slot (Monday morning cliff / pending primary cron). Freshness itself is schedule-aware: `stale` is false until that wall-clock slot, so Sunday weekly jobs (~7d since last success) and weekday post-weekend ages do not create overdue rows or STALE colours before the first expected fire
- `workflow_dispatch` overdue **ingest-loop** / **paper-auto** after email-ready when no run is active
- **Serial ingest `workflow_dispatch` coalesce** — when a lane is busy, dispatchers queue rows in `docs/data/workflow_dispatch_pending.json` instead of starting a GitHub run that cancels queued siblings. Each ops-monitor apply pass calls `flush_idle_serial_workflow_dispatches` for idle lanes.
- Warn **Workflow dispatch queue stuck** (`ops_warning`) when a pending row is older than ~6 hours (for example after a cancelled ingest-loop run skipped flush). The finding is `auto_fixable`: apply attempts another idle-lane flush.
- Warn **cron-job.org import jobId map incomplete** when `docs/ops/cron_job_org_job_ids.json` → `pending_keys` is non-empty (`auto_fixable=False`). Harvest ids from import-ingest-crons GHA logs; see [dashboard-bridge.md#cron-joborg-429-cool-off](dashboard-bridge.md#cron-joborg-429-cool-off).

**Supervised follow-ons** (not automatic code changes):

- Draft `ops` engineering tasks for unresolved failures (workflow overdue outside auto-dispatch, etc.)
- Run so-what auto-queue for no-judgment enforcement gaps (see [so-what-gap-closure.md](so-what-gap-closure.md))
- Dispatch `engineering-queue.yml` when the queue is ready for the next PR

Workflow failure **reruns** (library ladder guarded rerun, CI fix, etc.) stay in their
dedicated `workflow_run` responders — ops monitor does not wait on long GitHub jobs
before emailing. Healed local issues and in-flight recoveries are recorded in
`ops_status.json` but do not generate alert email. Overdue ingest/paper dispatches are
fire-and-forget; the next ops-monitor pass confirms success.

## Ingest post-run review

Daily, from `collect_ops_findings` (the same ops-monitor cron: 02:30, 07:45, and
13:15 UTC). It does not add a workflow. Manual drill-down:

```bash
ftse-ops-monitor ingest-post-run-review --json
ftse-ops-monitor ingest-post-run-review --apply --json   # safe heals only
```

The review reads the last run of:

- the catalogue walker (`docs/data/library/catalogue_explorer.json`)
- deepen slot 1 and deepen slot 2 (the seated markets on `ingest_parallel_sprint` and `ingest_parallel_sprint_2`, plus the shared head claim those slots already take first)
- the live FTSE ingest loop (`docs/data/ingest_health_log.json`)
- seated-market maintenance (the last `maintenance_slot_cursor.json` selection)

It stays on the three clearance lanes. It does not open a second backlog, and it
does not re-run Sunday `ftse-engineering run-post-run-clearance` or the daily
so-what / compile-cap drain passes.

**Auto-fixed** (`Ingest post-run review safe heal`, then `apply_auto_fixes`):

- a corrupt FTSE ingest health log is normalized, with a sibling backup (the existing repair)
- when FTSE buy-tier ingest is stalled and no ingest task is open, one existing micro-compile runs
- when a deepen slot or maintenance last run is stalled and that FTSE task was not queued, one existing library micro-compile runs

A runtime cutoff stays with the next slot. Lane A already resumes it.

**Raised for authorisation only** (`Ingest review needs authorisation`,
`auto_fixable=false`). Human task `weekday-ingest-post-run-authorise`:

- rememo widening or a memo count above the body-lag cap
- a new market sprint (a market outside the seated books and the market queue)
- the generic buy-tier pipeline (N280)
- thin memos counted as coverage, or a rememo with no filing bodies
- off-buy-tier zero-filing memos (N138)

Those are not applied. The Daily hub Push card uses the same checklist id when
the warn is open.

**Standing authorisation (2026-11-30).** James Fuller authorised further admitted
body-lag rememos. The record is
`docs/data/ingest_review_authorisations.json`
(`auth-20261130-admitted-rememo`, scope `further_body_lag_within_market_cap`).
It covers the 01:36 UTC batch — asx200/WDS.AX, tsx60/OTEX.TO, ftse_mib/TIT.MI,
sti/5E2.SI, sti/A17U.SI — and later admitted passes of that kind: each name has
an allowed body-lag reason and filing bodies, and each market stays inside its
own effective cap (weekday 3, catch-up at most 5). A cross-market total of 3
or fewer is within the cap and is not left for authorisation. A cross-market
total above 3 is this kind. A temporary cap of 10 ran from 1 Dec to the
2026-12-08 strategy-book memo spend review, which restored 3 (N281). The review
records the covered names of a total above 3 as already rememoed and does not
raise this warn for that batch again. It does not run a new memo. Thin memos
without filing bodies, N138, a reason outside body-lag on a total above 3, a
market above its own
cap, a new sprint, the generic buy-tier pipeline (N280), and the observe-only
FTSE holdings ∪ buy-tier `memo_recent` gap stay unauthorised. The strategy-book
signed exception is unchanged
([human task](human-tasks-checklist.md#monthly) `monthly-strategy-book-memo-spend-review`).

**Overlay-stale authorisation (2026-12-12).** James Fuller authorised
overlay-stale admitted rememos ("Happy to run the rememos for the ingest
review"): `auth-20261212-overlay-stale-rememo`, scope
`overlay_stale_within_market_cap`. A reason starting `overlay_stale_` means the
memo verdict or FCF inputs lag the adjusted screen row. It covers the
2026-12-11 18:38 UTC batch of 20 names and later passes of that kind, with the
same filing-body and per-market cap conditions as the body-lag record. The
cross-market cap of 3 is unchanged. Each accepted row names the authorisation
that covered it. `rememoed` labels a name by its research home, so a name whose
memo landed outside the selecting market (2026-12-11: euro_depth selected
PRX.AS, memo in its aex home) is judged against the selecting market's row.

Store: `docs/data/ingest_post_run_review.json`. The authorisation record is not
rewritten by this job.

## When it runs

| Trigger | Schedule |
|---------|----------|
| **cron-job.org (primary)** | Daily **02:30 UTC** early hub (`30 2 * * *`) + **07:45 UTC** morning (`45 7 * * *`) + **13:15 UTC** catch-up (`15 13 * * *`) |
| GitHub cron (backup) | Same expressions |
| Manual | Actions → **FTSE Ops Monitor** → Run workflow |

**Early slot (Daily hub Phase A0):** `02:30 UTC` always lands **before 04:00 Europe/London**
year-round (02:30 GMT / 03:30 BST). Rebuilds `daily_focus.json` + `daily_hub_history.json`.
The skip-if-finalized gate **ignores successes before 06:00 UTC**, so the 07:45 morning
detect/heal still runs after the early hub refresh.

External dispatch:

```bash
WORKFLOW=ops-monitor.yml WORKFLOW_DISPATCH_PAT=… ./scripts/dispatch_github_workflow.sh
```

Runs after the Mon/Wed/Fri ingest loop (~07:05) and before weekday paper
orchestrator (~08:20). Morning may **defer email** when remaining findings are
still expected to clear later the same day (Sunday analysis-review / data-backup
slots, quiet-bundle recovery still in flight, dashboard waiting on email-report,
paper learning-track coverage before 10:00 UTC).
Same-day skip applies only after a run that did **not** defer email — the 13:15
catch-up re-checks and emails only if issues remain.

Artifact commit uses `scripts/gha_commit_ops_monitor.sh` → shared
`scripts/gha_commit_artifacts.sh` (fetch + retry; also used by email-report and
library-grow). Status files always overlay; `engineering_tasks.json` / health
logs overlay only when `main` has not changed them since checkout. Email-report
owns broad `docs/data` for dashboard publish but sets `GHA_COMMIT_EXCLUDE` for
`ops_status.json` / `ops_monitor_log.json` / progress-report artifacts
(`progress_report.json` / `.md` / `project_progress.json`) so a long screen run
cannot rewrite a fresher ops-monitor or progress-report commit from its checkout
snapshot. Shared `gha_commit_artifacts.sh` also skips owned `*.json` overlay when
`origin/<ref>` already has a newer top-level `generated_at` (defense in depth for
foreign-owned dashboard JSON), and skips a price-chart overlay when origin's
last date is newer than the job snapshot. The workflow commits those
artifacts even when `ftse-ops-monitor` exits non-zero, then fails the job afterward
so an unfixed **`ops_warning` `fail`** cannot leave `ops_status.json` stale.
Unfixed **`ops_warning` `warn`** rows still email and update the Daily hub but
**do not** fail the GitHub Actions job.

That only helps when the monitor gets as far as writing `ops_status.json`. A
detection check that raises used to abort `run_ops_monitor` before the write
(2026-11-10 07:45: `check_buy_tier_flip_lag` hit a NaN sector and the commit
carried only side files, so the 02:30 findings stayed up). `collect_ops_findings`
now runs each list check through `_guarded_check`: a crash becomes one warn
**Ops monitor check crashed** (`category=ops`, `auto_fixable=false`, names the
check and exception) and every other check still runs and is written. Fix the
named check; do not rerun the monitor in a loop.

### Email deferral (day-complete gate)

Alert email is skipped when **every** unfixed warn/fail is still “pending today”:

| Finding class | Deferred until |
|---------------|----------------|
| Workflow overdue before `WORKFLOW_EMAIL_READY_UTC` for that workflow | After that wall-clock time (e.g. analysis-review 11:00, data-backup 13:00) |
| Paper learning-track coverage (`category=paper`) on a weekday before 10:00 UTC | After paper-auto email-ready (10:00 UTC); 13:15 catch-up is the actionable pass |
| Recovery / quiet bundle in flight | Active recovery run finishes |
| Dashboard stale while today's email-report still pending | email-report succeeds today |

`ops_status.json` records `email_deferred` + `email_defer_reasons`. Ops engineering
tasks are **not** drafted for deferred findings. Use `email_always=true` / `--email-always`
to force a digest anyway.

### Weekly info digest (owner 2026-12-19)

Info-severity findings (and the full set in `docs/data/ops_status.json`) still
land on every run for the dashboard. They are **not** listed one-by-one on the
daily ops alert email (warn/fail only — unchanged).

Each ops-monitor run rolls info rows into
`docs/data/ops_weekly_digest.json` (ISO week, category counts, one line per
distinct title with first/last seen and whether the summary changed during the
week). The file is in `GHA_COMMIT_OPTIONAL`.

**Email:** the Sunday `email-report` bundle prepends the digest section when
present. If Sunday email has not run yet, the first **Sunday** ops-monitor pass
that sends mail also emits `send_ops_weekly_digest_email` (digest-only subject)
once per ISO week.

### cron-job.org setup (one-time) {#cron-joborg-setup-one-time}

Register **three** HTTP jobs on cron-job.org (early hub + morning + catch-up).
This is separate from the GitHub `workflow_dispatch` curl above — cron-job.org
calls GitHub on your behalf. Prefer the import script (idempotent by title):

```bash
export CRONJOB_API_KEY=…   # cron-job.org → Settings → API
export WORKFLOW_DISPATCH_PAT=…            # fine-grained PAT, Actions: Read and write on this repo

CRONJOB_API_KEY=… WORKFLOW_DISPATCH_PAT=… ./scripts/import_cron_jobs.py \
  --job ops-monitor-early --job overnight-auto-review --job ops-monitor --job ops-monitor-catchup
```

| Job key | Title | UTC schedule | Role |
|---------|-------|--------------|------|
| `ops-monitor-early` | FTSE ops monitor early hub (daily) | `30 2 * * *` | Daily hub before **04:00 Europe/London** (digest observe-only) |
| `overnight-auto-review` | FTSE overnight auto-review (daily) | `45 2 * * *` | T0/T1/T2 rectification — [overnight-auto-review.md](overnight-auto-review.md) |
| `ops-monitor` | FTSE ops monitor (daily) | `45 7 * * *` | Morning detect / heal |
| `ops-monitor-catchup` | FTSE ops monitor catch-up | `15 13 * * *` | Day-complete email if still red |

`ops-monitor-early` jobId `8550657` lives in `docs/ops/cron_job_org_job_ids.json` (as `KNOWN_JOB_IDS`).
Re-import only if deleted. GitHub `schedule` expressions are backup only.

On merge of `scripts/import_cron_jobs.py`, `ops-monitor.yml`, `overnight-auto-review.yml`,
or `library-cold-dual-write.yml`, [`import-ingest-crons.yml`](../../.github/workflows/import-ingest-crons.yml)
also re-imports `ops-monitor-early`, `overnight-auto-review`, and `library-cold-dual-write`
(soft-skip when secrets missing).

Dry-run payloads: `./scripts/import_cron_jobs.py --job ops-monitor-early --dry-run --json`

**curl (morning job example):**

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

For the early hub job, use title `FTSE ops monitor early hub (daily)` and
`hours: [2], minutes: [30]` (same URL/body). Or import with `--job ops-monitor-early`.

Verify:

```bash
gh run list --workflow=ops-monitor.yml --limit 5
```

Expect a successful `workflow_dispatch` near **02:30 UTC** (hub date rolls) and
again near **07:45 UTC**; `docs/data/ops_status.json` / `daily_focus.json` update
each full monitor pass.

See [orchestrator-cron.md](orchestrator-cron.md) for the repo-wide scheduling policy.

### Parked engineering tasks

The daily ops monitor **grades** parked tasks (no separate housekeeping loop):

| `parked_policy` | Ops email alert? | Auto action |
|-----------------|------------------|-------------|
| `duplicate` (of merged task) | No | Cancel task when `duplicate_of` is merged |
| `no_diff_cap` | No | Annotate policy only |
| `preflight_clash` | Yes | Manual review (agent park committed to main) |
| `reburn_loop` | Yes | Traffic PM parked after Composer reburn; triage before unpark |
| `ci_blocked` | Yes | Manual review |
| `manual` | Yes | Manual review |

Set `duplicate_of` and `parked_policy` when parking duplicates. No-diff parks from
`record-no-diff` are tagged automatically.

Workflow failure alerts only fire for **unresolved** failures (after the latest
successful run), scanned within a 12h window.

## Artifacts

| File | Purpose |
|------|---------|
| `docs/data/ops_status.json` | Latest findings, auto-fixes, workflow freshness |
| `docs/data/ops_monitor_log.json` | Rolling daily run index (90 entries) |
| `docs/data/backtest_health.json` | Backtest history audit and readiness (see [backtest-health.md](backtest-health.md)) |
| `docs/data/research_docs_receipt.json` | Sunday `--research-docs` claim receipt (writes / persist / mode counts) for L389 |

## Claimed-vs-landed integrity (L389)

Known-issue monitors can look green while the artifact that matters never moved.
`check_indicator_integrity` compares **claims** to **landings**:

| Check | Trigger | Severity |
|-------|---------|----------|
| `research_docs_claimed_zero_writes` | Fresh receipt: targets &gt; 0 but `created+updated=0` | fail |
| `research_docs_writes_not_persisted` | Fresh receipt: writes &gt; 0 but `persisted_trees=0` | fail |
| `research_docs_writes_without_structured_modes` | Fresh receipt: writes &gt; 0 but committed store still has 0 `structured_verdict*` modes | fail |
| `verdict_fields_without_structured_mode` | ≥5 committed memos have `research_verdict` while modes stay essay/`initial` and structured=0 | fail |

Receipts are written by `ftse-email --research-docs` (committed under
`docs/data/research_docs_receipt.json`; also under `output/`). Stale receipts
(&gt;10 days) are ignored. Complements `check_phase_b_producer_progress` (stall
detection) with false-green / claimed-vs-landed angles — see
[`structured-verdict-slim.md`](structured-verdict-slim.md).

## Paper learning tracks

The former weekday **Automation-tab spot-check** (CI acted; AI vs rules;
calibrated shadows; Suite B `buy_tier_level` fill) is a detection check, not a
human glance.

`check_paper_learning_tracks` reads committed `docs/data/paper_automation/`:

| Check | Severity | Notes |
|-------|----------|-------|
| `last_run.json` missing or `gate.after_settle=false` | warn | Orchestrator should re-dispatch a post-settle pass |
| `learning_tracks_summary.json` / `learning_tracks_review.json` missing, or missing the assessment-model primary / control / `buy_tier_level` | fail | Weekday paper-auto + decision-review did not publish the comparison. Core ids come from `paper_automation/assessment_model.json` (legacy roots: `ai_judgment` / `rules`) — see [`primary-learning-track.md`](primary-learning-track.md#assessment-model-and-frozen-tracks) |
| Competing calibrated shadows present in the paper-auto rollup but omitted from decision-review | fail | Shadows spawned after the last paper-auto (Sunday calibrate) are ignored until they appear in the summary; frozen shadows are skipped |
| `buy_tier_level` acted with empty `automated_fund.json` holdings | fail | Monday cold-start fill; do not treat NAV as promotion truth |
| Core track `acted=false` after a post-settle last_run | warn | Track skipped |
| `learning_tracks_llm_agree_veto.json` missing after core tracks acted | warn | Observe-only algo→agree/veto shadow; never blocks fills — see [`llm-agree-veto-shadow.md`](llm-agree-veto-shadow.md) |
| `learning_tracks_llm_agree_veto.json` present but `tracks` empty / bootstrap stub after core acted | warn | Same instrument — publish overlay gap (FTSE store/review not committed); title **LLM agree/veto shadow rollup empty** |
| Any tunable review row (not frozen, not a fixed-knob lab) with non-empty `saturated_knobs` | warn | **Decision-review knobs saturated at bounds** — a proposal rule still fires but the knob is at its clamp bound, so the loop can no longer respond on that axis. `auto_fixable=False`; human decides whether the driver (cost model, churn, concentration) needs a policy change or new epoch — see [`decision-review.md`](decision-review.md#apply-gate-and-cooldown) |

Graduation → observe refinement children (lineage on experiment assessment) are
documented in [`refinement-learning-loops.md`](refinement-learning-loops.md);
they do not emit a separate ops finding (fail-closed / observe-only marks).

Does **not** alert on `beat_market` / excess vs ^FTSE. Underperformance on the
3% stress books is expected; interpretation stays Sunday analysis-review /
`paper_track_buckets` (Suite A drag, Suite B fair excess, identity floor — not
one NAV line). See [`analysis-review.md`](analysis-review.md#dual-suite-paper-track-buckets-legacy-context).

LLM live-path evidence principle (any LLM influence requires durable trail
evidence; shadow first): [`llm-live-path-evidence.md`](llm-live-path-evidence.md).
Shadow cards are written on each paper-auto pass into the rebalance log and
per-track `llm_agree_veto_shadow.json` — see
[`llm-agree-veto-shadow.md`](llm-agree-veto-shadow.md). Weekday overlay refresh
(`refresh_dashboard_bundle`) round-trips filing presence, FCF overlay, overlay
bind, and EPS-from-body onto reports → slim candidates → agree/veto cites
(observe-only; does not enable Phase C `autopsy_freeze`). First-run observe pin:
`check_p1_first_run_pin` (time-boxed; see table below).

**AI path cadence (observe / warn-only):** weekday findings stay **LLM agree/veto
shadow rollup missing** and **LLM agree/veto shadow rollup empty** (bootstrap
stub / `tracks: {}`). Human **Sunday** scoreboard review is checklist
`sunday-ai-path-scoreboard` (see
[`llm-agree-veto-shadow.md`](llm-agree-veto-shadow.md#sunday-ai-path-scoreboard)
+ Project store `docs/ai-path-roadmap.md`). Phase-1 LLM judge
(`LLM_AGREE_VETO_BACKEND=auto|llm`, `judge_spec_id=llm.v1`) stays observe-only —
rollup still required; LLM failures fail closed to heuristic and must not block
fills. Empty-rollup warn is the committed freshness signal for hub/ops; a fuller
**AI path scoreboard — Sunday review** finding stays later. Do not invent
rememo/ingest/eng spray from it. Beachhead / ecosystem parks (**N209** /
**L606** / **L605**) surface via **Deferred idea triggers met**, not a second
daily ritual.

Weekday paper findings before **10:00 UTC** defer alert email (same ready time
as `paper-auto.yml` workflow freshness). The 13:15 catch-up is the actionable
pass.

## Observe utilization instruments (P1)

Both checks are **observe / warn-only** (`auto_fixable=False`). They refresh a
runner-local store JSON and emit an ops finding when the warn cohort is material.
Manual drill-down: `ftse-ingest-audit --flip-lag` /
`ftse-ingest-audit --decision-inputs` /
`ftse-ingest-audit --library-decision-inputs` /
`ftse-ingest-audit --archive-miss-rate` /
`ftse-ingest-audit --p1-first-run` (mutually exclusive) /
`ftse-universe-archive-pack` (archive pack gate + bottleneck summary).
They do **not** deepen ingest or rememo.

| Check | Finding title | When it warns | Store (runner) | Status |
|-------|---------------|---------------|----------------|--------|
| `check_buy_tier_flip_lag` | **New buy-tier not yet usable** | Path-incomplete ≥24h cohort non-empty (FTSE live ∪ admitted; schema v2). Library rows treat a sibling `research_home_market` as `has_memo`, and a missing local filings index as that sibling's index (`index_home_market`; exact Yahoo ticker; prefer a sibling index that already has key bodies). Observe-only; no auto-fix, no memo or index copy. FTSE live stays on `docs/data/research`. | `docs/data/buy_tier_flip_lag.json` | Live on main |
| `check_decision_input_inventory` | **FTSE decision-input utilization gap** | Dominant bind gap count ≥3 on FTSE holdings ∪ buy-tier (else quiet / `P1 green-enough`) | `docs/data/decision_input_inventory.json` | Live on main |
| `check_library_decision_input_inventory` | **Library decision-input binds (observe)** | Summary each refresh (info). Counts graduated-market buy-tier names, how many have all four F9-B binds, and the gap count for each bind. `auto_fixable=false`. Does not rememo, ingest, or open an engineering task. See [decision-input-inventory.md](decision-input-inventory.md#library-buy-tier-names) | `docs/data/library_decision_input_inventory.json` | Live |
| `check_catalogue_decision_input_inventory` | **Catalogue decision-input binds (observe)** | Summary each refresh (info). One row per Trading 212 catalogue `buy` or `strong_buy` that is not set aside, with the same four binds as the library inventory. `auto_fixable=false`. Does not rememo, ingest, or open an engineering task, and does not write the library inventory. See [decision-input-inventory.md](decision-input-inventory.md#catalogue-buy-tier-names) | `docs/data/catalogue_decision_input_inventory.json` | Live |
| `check_sector_headwind_gate` (catalogue labels) | Catalogue sector labels | Before the sector gate scores catalogue names, ops-monitor fetches up to 40 missing Yahoo `info` sector/industry labels a day and caches them. A failed fetch stays `insufficient_data`. See [sector-headwind-gate.md](sector-headwind-gate.md#catalogue-names) | `docs/data/catalogue_sector_labels.json` | Live |
| `check_complete_names` | **Data pillar complete names** (info) / **Data pillar runner hours per complete name** (info or warn) / **Data pillar fresh ingest efficiency trend** (info or warn) / **Data pillar complete names falling** (warn) / **Data pillar improvement target needs owner decision** (warn) / **Data pillar cold store not retaining packs** (warn) / **Data pillar complete names scoreboard failed** (warn) | Runs after the decision-input, catalogue-inventory, gate, memo-job and strategy-book checks. Info every run: complete names against in-scope names, day-over-day and 7-day speed, top input gaps, memo delivery, differentiation and accuracy signals, the ingest schedule (runner hours, lost runs, late scheduled starts from GitHub Actions history), the cold store (pack retention, entry miss rate), and a separate catalogue buy-tier line (scope, complete, share, newly complete, gaps) that is not merged into the book's counts. **Data pillar runner hours per complete name**: 7d and 28d ingest runner hours, fresh vs repair completions, hours per fresh/repair (`auto_fixable=false`; warn when the 7d fresh ratio is high or up ≥25% week on week). **Data pillar fresh ingest efficiency trend**: 7d fresh ratio vs the 28d baseline, direction, regression streak, sustained regression steering the loop to the ingest schedule (`auto_fixable=false`; warn when the 7d ratio regresses ≥25% above baseline or streak ≥3). Warns when complete names fall more than 5% in a week, when a target is escalated, or when archive packs are rewritten instead of kept. `auto_fixable=false`. The apply pass then advances the improvement loop (input gaps and the ingest schedule): up to two non-overlapping tasks; sustained fresh-efficiency regression can draft **ingest schedule** timing work ahead of stalled gaps. Ranked by best P1 tier per target (holdings → signal-day → feeders/rest), then kind, then global gap count, fast-path `improved` when the gap has already fallen ≥25% after merge (otherwise measured 7 days after close), one retry, then owner escalation. Merged `ingest_gap_closure` tasks append outcome rows to `improvement.log` via `mark_task_status`. Tasks add or correct inputs only. Catalogue gaps are not loop targets. See [complete-names-scoreboard.md](complete-names-scoreboard.md) | `docs/data/complete_names.json` | Live |
| `check_complete_names_p1_ingest_pins` | **Data pillar P1 complete-names ingest pins** (info) | Runs after `check_complete_names`. P1-order incomplete names with filing/overlay/FCF/decline/sector gaps; persists `docs/data/complete_names_p1_ingest_pins.json` and prepends those tickers on library ingest and gap-closure pins. `auto_fixable=false`. Runbook: [complete-names-scoreboard.md](complete-names-scoreboard.md) | `docs/data/complete_names_p1_ingest_pins.json` | Live |
| `check_complete_names_stalled_trace` | **Data pillar stalled name trace** (warn) | Runs after P1 ingest pins. Observe-only: up to three incomplete in-scope names traced end-to-end in P1 order (daily rotation); persists `docs/data/complete_names_stalled_trace.json` with every blocker per name; `loop_hint_target_ids` feed the improvement loop gap choice on the same day. `auto_fixable=false`. Runbook: [complete-names-scoreboard.md](complete-names-scoreboard.md#stalled-name-trace-observe-only) | `docs/data/complete_names_stalled_trace.json` | Live |
| `check_p1_first_run_pin` | **P1 first-run: EPS-from-body missing after Sunday screen** / **… slim freeze missing after Monday paper-auto** | After the relevant post-#953 run, EPS-from-body still 0/n on holdings ∪ buy-tier reports or `rebalance_log` slim. Auto-oks when a count lands. Empty/pre-Sunday is **not** a warn. Window 10d from #953 merge then expires (no forever babysit). Not a soak platform or utilization dashboard | `docs/data/p1_first_run_pin.json` | First-run pin |
| `check_library_cold_dual_write` | **Library cold dual-write upload failed** | Last `library-cold-dual-write` workflow sync recorded upload errors in `library_cold_dual_write.json` (bytes uploaded included in summary). Skipped runs when `BACKUP_S3_URI` / `AWS_*` unset are silent. `auto_fixable=false`. See [library-cold-store.md](library-cold-store.md) | `docs/data/library_cold_dual_write.json` (`library-cold-dual-write.yml`) | Live |
| `check_universe_filing_archive_miss_rate` | **Universe archive body-miss rate elevated** | Flip-lag proxy miss rate elevated with open body gaps — observe-only outcome (not a cold-store start gate; N180/N181) | `docs/data/universe_filing_archive_miss_rate.json` | Scaffold live |
| `check_universe_filing_archive_pack_bottleneck` | **Universe archive pack bottleneck review stale** / **… processing bottleneck** | Bottleneck review missing/stale (>36h) or dominant stage / errors on an allowed dry pass; suspend/quiet_only outcomes do **not** warn. A stale review is `auto_fixable` only inside the quiet window, and then ops-monitor dispatches `universe-filing-archive-pack.yml` with that workflow's own gate (no outside-quiet override, no cap override). Errors and a dominant-stage note stay observe-only. `head_needs_fat_slot` is not an archive suspend | `docs/data/universe_filing_archive_bottleneck_review.json` (owned by `universe-filing-archive-pack.yml` @ 22:00 UTC nightly) | Gated dry lane live |
| `check_universe_filing_archive_auto_widen` | **Cold-store archive pack auto-widened** / **Cold-store archive ceiling raise held** / **Cold-store archive ceiling issue healed** | Info when the quiet-night rule recently raised one documented step (≤36h), when an observe-only archive issue holds the next raise, or when a drifted cap was snapped back onto the rung (heal already applied, `fixed=true`). Static table through stage 5 (64/256); further clean streaks append the next double. Streak resets on suspend/isolation fail. Held issues stay `auto_fixable=false` — no eng-spray / fourth sprint (N180/N181). Dashboard: Automation → Archive (`#automation/archive`). See [universe-filing-archive-pack.md](universe-filing-archive-pack.md#scale--revisit) | `docs/data/universe_filing_archive_status.json` → `stage_ladder` | Live |
| `check_ingest_occupancy_mismatch` | **Ingest occupancy mismatch** | Euro market-status `ingest` badge says `sprint` while dispatch `ingest_cascade.head_needs_fat_slot` is false. Observe-only (`auto_fixable=false`). Does not turn sprint back on, clear a park, or add a stream. The row also records dispatch mode, `should_run_sprint_ingest`, euro `ingest_reason`, cold-store gate time vs dispatch `evaluated_at`, spare `should_run_parallel_ingest`, and eng open count. | `docs/data/ingest_occupancy.json` (ops-monitor `GHA_COMMIT_OPTIONAL`); also `queue_health.ingest_occupancy` | Live |
| `check_catalogue_explorer` | **Catalogue explorer** / **Catalogue home re-screen stalled** / **Catalogue handoff deepen no-progress** | Info each ops-monitor run (`auto_fixable=false`). Quotes the last name and its seconds, and counts names screened, seconds per screen, signals, buys handed off, buys ingested, skips, names screened per venue, home listings resolved by basis (`isin`, `lei`, `library_sibling`, `manual`) plus unresolved and waiting, buy-tier filing rollups (key-body parity, open fillable, awaiting home listing, set aside by reason), and rolling re-screen counters (re-screened today vs daily budget 500, entered/left tier, buy-tier screen age: share fresher than 14d and oldest active buy-tier screen). Warns **Catalogue home re-screen stalled** when candidates remain and the home re-screen has not moved for 24 hours (`auto_fixable=false`). Warns **Catalogue handoff deepen no-progress** when open fillable handoffs have two or more recorded deepen passes without new filing bodies (`auto_fixable=false`). A retry row is not progress. Missing state means the walk has not started. An unreadable file warns **Catalogue explorer state unreadable** (`auto_fixable=false`) and is left in place. Does not fetch, add a screener, or seat a market. One-off parity refresh: `ftse-library catalogue-parity-migrate` (no re-ingest). | `docs/data/library/catalogue_explorer.json` (stream 1 screens; stream 2 ingests the buy queue); screen history `docs/data/library/catalogue_explorer/history/`; home-listing counts from `docs/data/library/catalogue_home_listings.json` | Live |
| `check_ingest_post_run_review` | **Ingest post-run review** (info) / **Ingest post-run review safe heal** (info, `auto_fixable=true` only while a heal is pending) / **Ingest review needs authorisation** (warn, `auto_fixable=false`) | Daily. Reviews the last run of the catalogue walker, both deepen slots, the live FTSE ingest loop, and seated-market maintenance. See [Ingest post-run review](#ingest-post-run-review). | `docs/data/ingest_post_run_review.json` (ops-monitor `GHA_COMMIT_OPTIONAL`) | Live |

Thin **L521** Ops panel: `docs/data/universe_filing_archive_status.json` (last outcome,
dry/apply, clash/`capacity_isolation` flags, `stage_ladder` streak/stage, next widen step). Written by the
archive pack workflow and refreshed at end of ops-monitor. Dashboard: Automation → Ops.
| `check_shard_nav_fx_warp` | **Shard NAV FX unit mismatch** | Non-GBP shard GBP book shows day-0 NAV≈FX and `buy_tier_level_native` is not yet active (N153) | `docs/data/shard_nav_fx_warp.json` | Live with N153 |
| `check_screen_premise_backtest` | **Value screen buy tier trails screened universe** | Frozen-signal backtest over weekly run snapshots: the buy/strong_buy minus screened-universe forward-return spread, with ex-date dividends added, has a 90% interval wholly below zero at 7d or 28d. Intervals are withheld until the overlap-adjusted sample reaches 4. Observe-only (L530) — see [screen-premise-backtest.md](screen-premise-backtest.md) | `docs/data/screen_premise_backtest.json` | Live |
| `check_historical_screen_replay` | **Historical screen replay harness disagrees with screen-premise backtest** / **Historical screen replay registration predates screen code** (info) / **Historical screen replay verdict no longer describes the live screen** / **Historical screen replay holdout revealed more than once** / **Licensed replay data deletion not confirmed** / **Historical mid-cap replay registration predates screen code** (info) / **Historical mid-cap replay verdict no longer describes the live screen** / **Historical mid-cap replay holdout revealed more than once** | Pre-registered point-in-time replay of the frozen screen (L536/L542) and its US mid-cap sibling (hsr-mid-v1, `midcap` block). Daily: re-scores the FTSE snapshot cohorts with the replay harness and diffs them against `screen_premise_backtest.json`; compares the registered screen-code fingerprint with the current code; counts holdout reveals. Licensed replay data never enters the repo. Observe-only — see [historical-screen-replay.md](historical-screen-replay.md) | `docs/data/historical_screen_replay.json` | Live |
| `check_historical_screen_replay` (`rule_search` block) | **Historical rule search registration predates rule code** (info) / **Historical rule search verdict no longer describes the live rules** / **Historical rule search holdout revealed more than once** | Pre-registered selection and tactical-slice rule search on the replay build (hrs-v1, L573/L574). Daily: compares the registered screen and rule-code fingerprints with the current code; reports the committed selection and counts holdout reveals. Observe-only — see [historical-rule-search.md](historical-rule-search.md) | `docs/data/historical_screen_replay.json` (`rule_search`), `docs/data/historical_rule_search.json` (written by `ftse-rule-search search` / `reveal`) | Live |
| `check_historical_screen_replay` (`model_mix` block) | **Historical model-mix search registration predates screen or mix code** (info) / **Historical model-mix search verdict no longer describes the live code** / **Historical model-mix search holdout revealed more than once** | Pre-registered test of which of 27 candidate models and published signals to combine, on both replay builds (hms-v1, N33 research experiment). Daily: compares the registered screen and mix-code fingerprints with the current code; reports the kept candidates, the holdout decision, and reveals. Research only — see [historical-model-mix.md](historical-model-mix.md) | `docs/data/historical_screen_replay.json` (`model_mix`), `docs/data/historical_model_mix.json` (written by `ftse-model-mix search` / `reveal`) | Live |
| `check_post_hsr_policy` | **Post-hsr freeze-extras policy in force** (info) / **Post-hsr freeze-extras not declared after inconclusive holdout** / **Post-hsr freeze-extras ops note missing** / **Post-hsr candidate strands not listed** | After inconclusive US holdouts, freeze screen extras; keep strand A; name peer strands (N200/N201) without registering them. Observe-only — see [post-hsr-freeze-extras.md](post-hsr-freeze-extras.md) (PR #1035 / L585) | `docs/data/post_hsr_policy.json` | Live |
| `check_value_factor_base_rate` | **Value factor base rate missing** / **… is stale** | The committed Ken French summary is missing or its US data cut is older than 18 months. A small premium is not a finding. Observe-only — see [value-factor-base-rate.md](value-factor-base-rate.md) | `docs/data/value_factor_base_rate.json` | Live |
| `check_unsettled_corporate_actions` | **Paper holding has an unsettled terminal event** | A cash bid or delisting on an **active** paper book has no cash amount, so the position is left open. Assessment-model **frozen** tracks are excluded from the WARN (history-only noise). Splits and cash amounts are applied before rebalance from the corporate-actions feed. Observe-only — see [corporate-actions.md](corporate-actions.md) | track `automated_fund.json` | Live |
| `check_investor_yield` | **Non-UK library screen has no investor net yield** | A non-UK `latest_signals.csv` has no `investor_net_yield_isa` column, so a later total-return judgement would still be looking at gross yield. The next library screen writes it. Live FTSE signals stay on gross yield. Observe-only — see [investor-yield.md](investor-yield.md) | library `latest_signals.csv` | Live |
| `check_paper_halt` | **Paper book would halt on drawdown or concentration** | Peak-to-trough drawdown, or a marked-price name, sector or currency weight, crossed the observe thresholds on an **active** book. Assessment-model **frozen** tracks stay in `paper_halt.json` but are excluded from the WARN. Missing marks do not fall back to average cost. The check does not freeze or flatten books. Observe-only — see [paper-halt.md](paper-halt.md) | `docs/data/paper_halt.json` | Live |
| `check_combined_tagged_learning` | **Combined tagged learning store stale** | Observe store missing/stale. Zero closed N is **not** a warn. Tagged join only — no NAV blend / knob apply (N23) | `docs/data/combined_tagged_learning.json` | Live scaffold |
| `check_track_statistics` | **Learning-track verdict not statistically supported** | `learning_tracks_review` claims `beat_market` (AI vs benchmark) or `beat_control` (AI minus rules) but the 90% bootstrap CI does not show a positive edge. Tracks merely being noisy is **not** a warn. Observe-only (L529) — see [`track-statistics.md`](track-statistics.md) | `docs/data/track_statistics.json` | Live on main |
| `check_decision_review_significance_gate` | **Decision-review significance gate starved of statistics** | A non-FTSE track in `learning_tracks_review.json` had its knob apply blocked because `track_statistics.json` was missing, unreadable, older than 4 days or on another benchmark, **and** the store is still unusable at check time. FTSE books apply on the total-return proposal window versus `FTAL.L` and a thin window is evidence, not this finding. A gate closed on noise is the policy working. Observe-only — see [`decision-review.md`](decision-review.md#significance-gate-significance_gate_v1) | `docs/data/paper_automation/learning_tracks_review.json`, `docs/data/track_statistics.json` | Live on main |
| `check_total_return_view` | **Price-only excess misstates track performance** | Published excess vs `^FTSE` and total-return excess vs `FTAL.L` (dividends credited; clean epoch for fair-cost books) differ by sign or ≥5pp on a headline track. Observe-only — no metric/knob rewrite. See [total-return-view.md](total-return-view.md) | `docs/data/total_return_view.json` | Live |
| `check_assessment_scoreboard` | **Primary book trails its control on total return** | Single fair-cost scoreboard (total return vs `FTAL.L`, 90% CI, 3% stress-cost sensitivity, gate binding). Warns when the assessment-model primary is ≥5pp behind its control on the common window. Observe-only — see [assessment-scoreboard.md](assessment-scoreboard.md) | `docs/data/assessment_scoreboard.json` | Live |
| `check_deferred_triggers` | **Deferred idea triggers met** / **… unreadable** / **… name frozen books** | An open deferred idea's structured `trigger` is met; a trigger is invalid or unknown for more than 7 days; or a free-text `revisit_when` still names a book frozen after the idea was last edited. Warn-only; a human picks up, retargets or closes the idea. See [deferred-triggers.md](deferred-triggers.md) | `docs/data/deferred_trigger_check.json` | Live |
| `check_daily_hub_relevance` | **Daily hub Focus stale vs spend priorities** | Focus titles/summaries (seed preferred) + Daily hub aim line fail a cheap phrase/anchor match against committed P1/P2 allowlist, or still contain demoted stale phrases (e.g. RAT.L-as-north-star, Daily hub Phase 1 land, starve-euro-fat aim). Observe-only — never auto-rewrites Focus. See [Daily hub Focus relevance](#daily-hub-focus-relevance) | `docs/data/daily_hub_relevance.json` (+ anchors `docs/data/daily_hub_priority_anchors.json`) | Live |
| `check_post_sell_cue_digest` | **Post-sell cue digest (observe)** | Deterministic timing + selection cues from N200 levers, exit-timing/shadow readiness, control closed-sell buckets, archive near-miss (L121 caveat). Epoch key joined from `rebalance_log` (fail closed); widen beyond FTSE control gated on epoch keys (fork F). Nested selection postmortem skeleton feeds **N205** (observe archive, not sealed). `hub_feed` for daily-hub Explore/Push. Observe-only — see [post-sell-cue-digest.md](post-sell-cue-digest.md) | `docs/data/post_sell_cue_digest.json` | Live |
| `check_post_sale_review_queue` | **Post-sale review queue (observe)** | Per-exit alignment queue: sealed Lifecycle exits (except N201 and N206, owner 2026-11-29) + FTSE control; dual-horizon charts annotated with factory opinion + learning points + L633 strengths/weaknesses / `learning_point_forward` / same-day soft bias + drawable `chart_annotations.marks` (pattern overlays); Accept/Comment mini dialogue (initial opinion → Comment → factory reply that *considers* human Comment, LLM when enabled) (`influences_live=false`). Warns on unreplied Comments / pending reply tags / empty trail. Not Package L. See [post-sale-review-queue.md](post-sale-review-queue.md) | `docs/data/post_sale_review_queue.json`, `docs/data/post_sale_review_labels.json` | Live |
| `check_entry_blind_review_queue` | **Entry-blind review queue (observe)** | Thin v0 blind entry critique for lab / interesting buys: PIT clip through buy day + buy decision reasons + L650 entry news polarity cites + entry pattern marks; Accept/Comment/Duplicate (`influences_live=false`). No post-fill path / realized % / sell chrome. Cap active sealed just_bought; lab preferred. Warns on unreplied Comments / pending reply tags. Exit stages + missed-opp parked. See [entry-blind-review.md](entry-blind-review.md) | `docs/data/entry_blind_review_queue.json`, `docs/data/entry_blind_review_labels.json`, `docs/data/entry_news_polarity.json` | Live |
| `check_entry_news_polarity` | **Entry news polarity (observe)** | L650 buy-day PIT polarity coverage on entry_blind cards (hard 90d window; discrete labels; cite freshness metadata only). Info finding with usable / `no_usable_news` counts (`auto_fixable=false`). Never live veto. See [entry-news-polarity.md](entry-news-polarity.md) | `docs/data/entry_news_polarity.json` | Live |
| `check_entry_revisit_review_queue` | **Entry-revisit review queue (observe)** | Fixed buy+28d outcome after entry_blind Accept/Comment: frozen blind summary + path through +28d (`still_open` / `already_exited`); Accept/Comment/Duplicate (`influences_live=false`). Never rewrites blind labels; not an exit autopsy. Warns on unreplied Comments / pending reply tags. See [entry-blind-review.md](entry-blind-review.md#entry-revisit-buy28d--shipped) | `docs/data/entry_revisit_review_queue.json`, `docs/data/entry_revisit_review_labels.json` | Live |
| `check_parallel_timing_lenses` | **Parallel timing lenses (observe)** | L652 owner-locked buy trio + sell learning quartet + mechanical baseline on shared MFT/entry_blind candidates; daily keep-looking / enter / abandon; concurrence companion; outcome gaps `had_but_ignored` / `missing_that_might_help`; fixed-stake v0 (`influences_live=false`). Never Package L / sealed zoo / N241 sizing. See [parallel-timing-lenses.md](parallel-timing-lenses.md) | `docs/data/parallel_timing_lenses.json` | Live |
| `check_lab_learning_progress` | **Lab learning progress (observe)** | Weekly Package M learning strip joining MFT + L652 on Observe utilization: lab open/closed + median fair-cost + MoM levers + shadows; lens looking/entered/abandoned + concurrence + per-lens entered; companions (drawdown depth/duration, concurrence×fair-cost bands when present, had_but_ignored / missing theme counts) fail-closed. Info finding only (`auto_fixable=false`); never Package L / N241. | Rollup into `docs/data/observe_utilization.json` (`lab_learning_progress`); reads `cue_consumer_mft_observe.json` + `parallel_timing_lenses.json` | Live |
| `check_cue_consumer_mft` | **Cue-consumer MFT lab refreshed** / **Cue-consumer MFT lab armed (observe)** / **Cue-consumer MFT Q8B cohort freeze proposed — owner confirm** / **Cue-consumer MFT start gate eligible (evolutionary shadows)** / **Cue-consumer MFT episode walker (lab paper fills)** | Package M super-book observe lab (`cue-consumer-mft-v0`): fixed-stake declared-incomparable mid-flight-tune; lab arm epoch0 + open-cap **50** (epoch-1 `mft-tune-spec-cap50-epoch1-v0`; stratify via `mid_flight_tune.knob_epoch_started_at` / `epoch_history`); autopsy alignment feed + judgment schema stub; PIT short cue whitelist; Q8B named non-mechanical open-autopsy cohort propose/freeze (+ calendar 2026-12-01); when eligible, lab paper episode walker records observe-only fixed-stake open/close fills (no sealed spawn); Q6B closes-primary thin emit + novelty/cap/cull stubs; same-day soft bias. `influences_live=false`; never Package L / never strand-A promote; does not steal Data P1 fat slot. See [cue-consumer-mft.md](cue-consumer-mft.md) | `docs/data/cue_consumer_mft_observe.json`, `docs/data/cue_consumer_mft_registration.json`, `docs/data/cue_consumer_mft_start_gate.json` | Live |
| `check_daily_hub_push_empty` | **Daily push suggestions empty while mapped warns open** | Push ranker returned no cards but ops still has mapped human warns (saturated knobs, volume gates, parked eng, …). Observe-only — never invents Push cards or eng-sprays. See [Daily hub attention](#daily-hub-attention) | (derived from `ops_status.json` + push ranker) | Live |
| `check_hold_period_counterfactual` | **Longer holds beat live exit buffer in replay** | A faithful replay of logged passes (baseline within 1% of logged NAV) with `exit_confirm_screens` 5/10/20 beats the live knob by ≥1pp on a headline track. Observe-only (L531) — no knob edit; next step is a cold-start twin. See [hold-period-counterfactual.md](hold-period-counterfactual.md) | `docs/data/hold_period_counterfactual.json` | Live |
| `check_annual_income_decline_gaps` | **Annual income gaps for operating-decline (P1)** (info/warn) / **Annual income gap check failed** | P1 `decline_verdict` gaps on the scoreboard: after `merge_supplemental_annual_income_statement` (CH year-in-numbers → `Total Revenue`, operating-revenue alias, trailing quarterly FY promote when annual lags, prune orphan latest FY), counts how many still lack evaluable annual revenue YoY for the gate. Runs in the operating-decline refresh backfill and on ingest. No gate rule change; ingest / filing depth only. `auto_fixable=false`. | `docs/data/complete_names.json`, library/FTSE `financials_annual.json` (read-only) | Live |
| `check_library_sector_earnings_growth_gaps` | **Library sector earnings_growth gaps (P1)** (info/warn) / **Library earnings_growth backfill failed** | P1 `sector_verdict` gaps: whether `latest_signals.csv` still lacks `earnings_growth` on the gap name. Library sector refresh runs `backfill_library_earnings_growth` (metrics snapshot, then Yahoo `earningsGrowth`) before scoring. Inputs only — no gate rule change. `auto_fixable=false`. | `docs/data/complete_names.json`, library `latest_signals.csv` / metrics (read-only) | Live |
| `check_vendor_per_share_rows` | **Vendor per-share rows on latest fiscal year (observe)** (info: latest-year Basic/Diluted EPS and average-share sources plus carried-forward annual rows of any field by section and top label, bulk drops and possible renames; warn when a newly reported latest year arrived without the per-share rows, `per_share_rows_missing_new_years`) / **Gate fields missing on newly reported fiscal year (holdings / buy tier)** (warn) / **Vendor per-share rows check failed** (warn) | Reads committed `financials_annual.json` under FTSE research and library research. Ingest carries forward every annual row (`income_statement`, `balance_sheet`, `cash_flow`) the vendor drops for a fiscal year it still returns (`carried_forward`, reason `vendor_row_missing`, with `section` and `missing_since`); `carried_forward_years` flags `bulk_drop` (more than 60% of a year's rows at once, oldest fetched year exempt) and `new_vendor_labels` (possible rename, old label kept). The second warn lists FTSE and library holdings / buy-tier names (every market) whose newly reported latest year (`fiscal_years_first_fetched` or `per_share_rows_missing_new_years`) lacks, from vendor, carry-forward and XBRL alike, a field the gates read that the year before had. The field groups come from the readers' label constants (`gate_field_groups`). XBRL fills are never counted as vendor rows. No network; no ingest, rememo or backfill from the finding. `auto_fixable=false`. See [vendor-row-carry-forward.md](vendor-row-carry-forward.md) | `docs/data/research/*/sources/financials_annual.json` (read-only) | Live |
| `check_annual_eps_sources` | **Annual EPS sources on holdings and buy tier (observe)** (info) / **Annual EPS missing on latest fiscal year (holdings / buy tier)** (warn) / **Annual EPS source check failed** | Info every run: for FTSE holdings ∪ buy tier plus ESEF-market library holdings ∪ buy tier, the source of EPS on each name's latest fiscal year (vendor, vendor carry-forward, XBRL tagged, XBRL derived, missing) and the count of rows filled from XBRL (`filled_from_xbrl`) or carried forward (`carried_forward`). Warn when any of those names has no EPS on its latest fiscal year from any source (Yahoo stopped returning annual EPS for non-US listings on 2026-12-01). Runs before the operating-decline gate, which reads the same rows. No network; the fetch runs in `ingest-loop.yml` (FTSE) and `library-ingest-maintenance.yml` (ESEF library markets) via `ftse-xbrl-eps run`. No rememo, ingest or eng task from the finding. `auto_fixable=false`. See [xbrl-annual-eps.md](xbrl-annual-eps.md) | `docs/data/research/*/sources/financials_annual.json`, `…/sources/xbrl_annual_eps.json` (read-only); run summary `docs/data/xbrl_annual_eps.json` | Live |
| `check_source_host_health` | **Source hosts blocking cloud fetches** (warn) / **Source host health probe failed** | Daily probe of every suspect or blocked host in the registry: its root plus one allowlisted URL (a second URL when the root cannot confirm, e.g. shared q4cdn roots answer 404). A host is blocked when that URL answers 401/403/451 and the root is refused too, or at least two distinct URLs are; a 2xx HTML WAF/SSO shell on a PDF URL counts as refused (`fetch_shell_blocks_body`); a real 2xx (or a 404 with a reachable root) clears it. `fetch_filing_body` records refusals it sees (suspect only; the probe confirms). Warn lists blocked hosts, days blocked, affected allowlist tickers, and leads with any holding or buy-tier name plus its alternative source (Companies House for `.L`, filings.xbrl.org ESEF / XBRL annual EPS for EU listings, SEC for US). Ingest skips blocked hosts without retries and leaves rows fetchable; allowlist live tests skip blocked hosts via conftest when run locally. No ingest, rememo or eng task from the finding. `auto_fixable=false`. See [source-host-health.md](source-host-health.md) | `docs/data/source_host_health.json` (committed by ops-monitor) | Live |
| `check_source_allowlist_reachability` | **IR allowlist sources unreachable** (warn) / **IR allowlist source probe failed** / **IR allowlist source repairs queued** (info) | Daily body-level probe of hunter IR allowlist URLs (same bar as `live_fetch_hunter_urls`), replacing gating `live_network` CI. P1 probe order: strategy holdings → signal-day names → feeder buy tier → rotating allowlist slice (time/request budget). Classifies failures; chronic transport after ≥3 consecutive days. `auto_fixable=True` when a validated alternate is ready; `apply_auto_fixes` queues `hunter_url_repair` (no local `filings.py` edit). Finding clears when repairs land in reviewed merges. Drill-down: `ftse-ops-monitor probe-ir-sources`. See [source-allowlist-reachability.md](source-allowlist-reachability.md) | `docs/data/source_allowlist_reachability.json` | Live |
| `check_operating_decline_gate` | **Operating-decline gate refreshed (observe)** / **Operating-decline gate coverage gap** (warn when under 80% of FTSE buy-tier names have a clear/declining verdict) / **Operating-decline gate interim revenue coverage** (warn when FTSE buy-tier interim revenue is evaluable on under 45% of at least 20 names) / **Gate verdict history stale** (warn when the newest dated copy under `docs/data/gate_history/operating_decline/` is missing or over 3 days old) | Strategy part 2 "not declining" (N250): per-name `clear` / `declining` / `insufficient_data` with cited reasons from annual revenue, operating margin, EPS and FCF trends, year-on-year interim revenue and EPS (quarterly series, then the half-year filing extract, then filing-interim highlights, half-year filing prose, else the screen-row interim EPS flag), dividend-cut flags and profit-warning / guidance-cut headlines (point-in-time; missing data fails closed). The same daily step refreshes `filing_interim_financials.json` from half-year results bodies before scoring. FTSE 350 plus library names with research sources. `influences_live=false`; never edits signals, books or knobs; later the entry filter and recovery-hold thesis-break trigger after an owner phase gate. Each refresh also writes a dated copy that the strategy book reads strictly before each signal session ([dated verdict history](operating-decline-gate.md#dated-verdict-history)). See [operating-decline-gate.md](operating-decline-gate.md) | `docs/data/operating_decline_gate.json`, `docs/data/gate_history/operating_decline/` | Live |
| `check_sector_headwind_gate` | **Sector headwind gate refreshed (observe)** / **Sector headwind gate coverage gap** / **Sector headwind gate price chart coverage gap** / **Sector headwind gate fallback reliance (observe)** / **Gate verdict history stale** (sector copy) | Strategy part 3 absolute sector gate: point-in-time price breadth + 126d equal-weight trend and operating-decline breadth, scored inside the FTSE 350 and inside each graduated library market. Library members with no decline-store verdict may use `earnings_growth` from that market's screen. A sector that fails only the member-count rule may be rescored across a fixed region. Both fallbacks are signal-risk labels (`earnings_fallback_used`, `sector_basis`). The info finding reports buy-tier counts for each, by verdict. The coverage finding names library markets whose own-market buy-tier sectors are mostly `insufficient_data`. The price-chart coverage warn lists own-market sectors that are `insufficient_data` only on chart breadth or 126d history, with buy-tier counts blocked; refill is incremental via weekday `ftse-strategy-book-prices` (sector-pool members from the gate's screen files, cursor in `sector_gate_chart_refill.json`). Dated sector labels append to `sector_label_history.jsonl`. Observe-only; `influences_live=false`; never edits signals, books or knobs; no rememo, ingest, or fetch from the fallback finding. Each refresh also writes a dated copy under `docs/data/gate_history/sector_headwind/`. See [sector-headwind-gate.md](sector-headwind-gate.md) | `docs/data/sector_headwind_gate.json`, `docs/data/sector_label_history.jsonl`, `docs/data/gate_history/sector_headwind/`, `docs/data/sector_gate_chart_refill.json` | Live |
| `check_strategy_book_memo_job` | **Strategy book memo job refreshed** / **Strategy book memo job failed** / **Strategy book memo job not run on a weekday** / **Strategy book memo routine falling behind** / **Strategy book memo spend this week** / **Strategy book memo runner skip before fill close** | After the decline and sector checks. Scores due closes for FTSE 350 and graduated library markets; logs a signal-day or review-date memo request. Budget-skip replay checks out pinned `latest_signals.csv` commits; shallow CI checkouts fetch missing SHAs (`git fetch --depth=1 origin <data_commit>`) before checkout — see [strategy-book-memo-job.md](strategy-book-memo-job.md). Spend needs `docs/data/strategy_book_registration.json` signed with `spend_enabled` true (otherwise `dry_run` at $0.40, no model); the owner switched it on 2026-11-10, independent of `forward_live`. The falling-behind warn (budget skips over a fifth of a week's otherwise-eligible signals) is inert while spend is off. The spend info finding reports the week's requested memos, estimated spend, `weekly_ops` headroom, the 4-week spend-vs-use review date, and used/unused counts. The same pass tags each requested row in the memo log with `fed`: `fill`, `memo_blocked`, `memo_not_ready` (finished after the close), or `nothing` (the signal never reached a decision). Used is fill or memo_blocked. The finding is persisted as **Strategy book memo spend this week** in `docs/data/ops_status.json`. `auto_fixable=false`. The job writes the signed exception (parts 1–3 and the other three F9-B binds, memo missing or older than 21 days; review indexes 63, 126, 189). The finding does not rememo the FTSE holdings∪buy-tier memo_recent gap, thin memos without filing bodies, or N138, and it does not ingest or change a fill. See [strategy-book-memo-job.md](strategy-book-memo-job.md) | `docs/data/strategy_book_memo_job.json`, `docs/data/strategy_book_memo_log.jsonl`, `docs/data/ops_status.json` | Live |
| `check_memo_model_comparison` | **Memo model comparison awaiting generation** / **Memo model comparison awaiting judge** / **Memo model comparison failed** / **Memo model comparison ready for owner calibration** / **Memo model comparison owner calibration stale** / **Memo model comparison decided** | Runs after the memo job check and reads the store only. One-off observe-only side-by-side of the memo model: `composer-2.5` against the strongest configured Grok (`grok-4.6`) on a frozen 12-name manifest, with the same snapshotted sources, prompt and as-of. Rule v2 (owner, 2026-11-10, amended before any memo existed): a third-family judge (`gpt-5.6-luna`) scores every pair blind in both orders with cited reasons, and the owner rates only a calibration sample. Generation and judge refuse a manifest without rule v2. `memo-model-comparison.yml` runs both (weekday slot `--if-due`, or `gh workflow run memo-model-comparison.yml -f action=generate` / `action=judge`), capped at $22 (memos) plus $28 (judge) in `weekly_ops`, with the strategy-book memo reserve kept. Ready → owner calibration (human task `adhoc-memo-model-comparison-blind-review`); stale warn after 14 days unrated; decided reports the rule v2 outcome and `judge_trusted`. Never writes the research store, memo log or book. `auto_fixable=false`; `influences_live=false`. Also reports the second, shadow-pair comparison (L702, owner 2026-11-29) with the prefix **Shadow-pair**, plus **Shadow-pair memo comparison collecting pairs** until 24 L703 pairs are imported. After the judge settles, **Shadow-pair memo model comparison awaiting objective assessment** / **ready for objective decide** / **decided on objective data** replace the retired six-name owner calibration (`ftse-memo-shadow-comparison objective`; `action=decide_shadow`). Also reports the L701 grok-4.7 comparison (owner, 2026-12-01) with the prefix **Grok-4.7**: the same 12 frozen names and rule v2, challenger `grok-4.7` at the owner rate ($2 input, $0.50 cache read, $6 output per million tokens; double for fast or a 500k context, triple for both), priced at the base rate, memo cap $22. The judge cap is $40 from 2026-12-12 (was $29 from 2026-12-06, $28 before), so the owed sp500 SNDK BA empty-reply retry can run. Not a new weekly budget. `grok-4.6` stays the challenger of the first comparison and of the shadow-pair run. The weekday slot runs `ftse-memo-grok47-comparison generate --apply --if-due` then `judge --if-due`. The decision is usable data (filings, FCF basis, overlay, checkable breaks), not a calibration sample. `action=decide_grok47` records it. The 24-name run starts only if that result is inconclusive. See [memo-model-comparison.md](memo-model-comparison.md#grok-47-comparison-l701) | `docs/data/memo_model_comparison/`, `docs/data/memo_model_comparison_shadow/`, `docs/data/memo_model_comparison_grok47/` (`ratings.json` excluded from GHA commits) | Live |
| `check_strategy_book_observe` | **Strategy book observe refreshed** / **Strategy book observe failed** / **Strategy book 26-week interim read published** / **Strategy book thickness gate ready for review** / **Strategy book memo routine falling behind** / **Strategy book pending-fill memo pass** / **Strategy book closes stale** / **Strategy book closes short of session** / **Strategy book late signals** / **Strategy book Trading 212 catalogue stale** / **Strategy book forward go-live pending** | Reads the forward status after the memo check. Does not walk or download. The close refresh and the forward walk run at 17:45 and 21:30 UTC weekdays (`strategy-book-forward.yml`, cron-job.org primary), after the cash closes; freshness is tested against the 21:30 slot. Closes short of session is info: charts still ending before `closes_through` after a fetch, retried by the next slot. While `forward_live` is false the pending finding is info and no scored store is written. The memo falling-behind title here is the walk's `memo_not_ready` share; a missed memo job keeps its own title. Catalogue stale here is 35 days, distinct from the 14-day Trading 212 check. **Strategy book closes stale** is `auto_fixable=true` and dispatches `strategy-book-forward.yml` with `prices_only` (charts and `strategy_book_closes.json` only). The other titles stay `auto_fixable=false`. No rememo or ingest. See [strategy-book-observe.md](strategy-book-observe.md) | `docs/data/strategy_book_forward_status.json`, `docs/data/strategy_book_closes.json` | Live |
| `check_strategy_book_review_pack` | **Strategy book version review due** (warn) / **Strategy book review pack refreshed** (info) / **Strategy book review pack failed** (warn) | After `check_strategy_book_reviews`. Refreshes `docs/data/strategy_book_review_pack.json` always; when a review is due and no pack exists for that review id, writes `docs/ops/strategy-book-version-review-<n>-pack.generated.md`. Never overwrites a hand-written pack. Sign-safe challenger-minus-primary paired figures; bench promotion bar from the observe store. `auto_fixable=false`. See [strategy-book-review-pack.md](strategy-book-review-pack.md) | `docs/data/strategy_book_review_pack.json`, `docs/ops/strategy-book-version-review-*-pack.generated.md` | Observe |
| `check_strategy_book_sequential_bounds` | **Strategy book sequential bounds refreshed** (info) / **Strategy book sequential promotion boundary crossed** (info) / **Strategy book bench futility boundary crossed** (info) / **Strategy book sequential bounds failed** (warn) | After `check_strategy_book_review_pack`. Refreshes `docs/data/strategy_book_sequential_bounds.json` from `strategy_book_observe.json`: ISO entry-week block means, mixture normal-mixture one-sided e-values at α=0.025 (large) or α=0.05 (gentle), promotion and futility crossings, hard gates reported alongside (`would_promote_with_hard_gates` is not auto-promotion). `influences_live=false`. `auto_fixable=false`. See [ops-monitor.md](ops-monitor.md) | `docs/data/strategy_book_sequential_bounds.json` | Observe |
| `check_strategy_book_reviews` | **Strategy book reviews queued** (info) / **Strategy book closes missing review** (warn when a close older than 2 days has no queue row) / **Strategy book reviews failed** | After the observe check. Refreshes `docs/data/strategy_book_review_queue.json` from the forward episodes and the gate log. Every close is queued. Primary closes are the attention list; comparison, control, shadow and bench closes are queued with a column tag and do not sit in that list. Judgment-in-the-round and the five cue-consumer levers are scored on each close. A provenance miss is queued and is not evidence. The same check writes `docs/data/strategy_book_post_sale_notes.json` (the forward job also rewrites it and the queue in its own commit, so the notes name the observe generation they were built from, `observe_generated_at`): one note per closed primary episode (ticker, dates, exit reason, fair-cost percent, matched excess, sessions held, and a learning point grounded in the rule that fired). A missing input leaves the learning point null. No model call. `auto_fixable=false`. `influences_live=false`. The queue and the notes are evidence for the version review only. See [strategy-book-reviews.md](strategy-book-reviews.md) | `docs/data/strategy_book_review_queue.json`, `docs/data/strategy_book_post_sale_notes.json`, `docs/data/strategy_book_review_labels.json` | Live |
| `check_strategy_book_regime_wait_shadow` | **Strategy book regime-wait shadow refreshed** (info) / **Strategy book regime-wait shadow missing** / **Strategy book regime-wait shadow stale** / **Strategy book regime-wait shadow unreadable** | Report-only market-regime entry-wait shadow. Reads `docs/data/strategy_book_regime_wait_shadow.json` only. Info when fresh at the latest 21:30 UTC weekday slot. `auto_fixable=false`. `influences_live=false`. Does not open book episodes or count toward bench promotion. See [strategy-book-regime-wait-shadow.md](strategy-book-regime-wait-shadow.md) | `docs/data/strategy_book_regime_wait_shadow.json` | Live |
| `check_strategy_book_memo_free_shadow` | **Strategy book memo-free shadow refreshed** (info) / **Strategy book memo-free shadow missing** / **Strategy book memo-free shadow stale** / **Strategy book memo-free shadow unreadable** | Report-only shadow beside the sealed book: same primary entry and exit, 100-unit stake, decline and sector gates kept, the four F9-B binds and the memo verdict recorded as labels. Reads the store only. Info when `generated_at` is at or after the latest 21:30 UTC weekday slot. Warns only when the store is missing, older than that slot, or unreadable. `auto_fixable=false`. Does not open book episodes, and does not count toward the thickness gate or the bench. See [strategy-book-memo-free-shadow.md](strategy-book-memo-free-shadow.md) | `docs/data/strategy_book_memo_free_shadow.json` | Live |
| `check_strategy_book_slot_ranking_bench` | **Strategy book slot-ranking bench refreshed** (info) / **Strategy book slot-ranking bench missing** / **Strategy book slot-ranking bench stale** / **Strategy book slot-ranking bench unreadable** | A1 observe-only filter challenger `skip_stale_rank_composite`. Reads `docs/data/strategy_book_slot_ranking_bench.json` only; does not change primary fills. `auto_fixable=false`. See [strategy-book-slot-ranking-bench.md](strategy-book-slot-ranking-bench.md). |
| `check_memo_cited_sources` | **Memo cited sources provenance (observe)** (info) / **Memo cited sources not reproducible from git** (warn) | After the memo-ranking shadow check. Audits strategy-book memo logs: decision-time ``inputs`` under ``/sources/`` must match git at the run commit; structured memo body cites must resolve there too. Generation writes ``memo_generation_provenance.json`` and publishes missing cited paths via ``written_paths``. `auto_fixable=false`. See [memo-cited-sources.md](memo-cited-sources.md) | (audit only) | Live |
| `check_strategy_book_memo_ranking_shadow` | **Strategy book memo-ranking shadow refreshed** (info) / **Strategy book memo-ranking shadow missing** / **Strategy book memo-ranking shadow stale** / **Strategy book memo-ranking shadow unreadable** / **Strategy book memo-ranking cost** (info) / **Strategy book memo-ranking input gaps** (info) / **Strategy book memo-ranking readout (observe)** (info) / **Strategy book memo-ranking memo pass cut short** (info when routine long-tail ``time_budget`` stop; warn when P1 unmemoed or backlog grew; lane ``strategy_finding`` except P1/backlog warn → ``ops_warning``) | L694 observe-only shadow. Scores filled names, names skipped because the 20-slot book is full, and gate-rejected price signals, in every market the book signals in. A memo score needs structured reasons and cited filing, free-cash-flow, overlay, and memo dates; a missing or stale cite is no score. `authorize_live_llm_influence` fail-closes. Reads the store only. The cost row is the full-width $0.40 estimate and, above the $640 safety ceiling (practical cap lifted 2026-11-22 because Composer credit is spare; kept at the 2026-11-30 review, N275), sampling proposal `l694-memo-sample-v1`. The gap row ranks those four cites by how many of these candidates they would unlock. Both are `auto_fixable=false`. The readout comparison stays null until `l694-memo-ranking-readout-v1` in [strategy-book-observe.md](strategy-book-observe.md#memo-led-ranking-shadow-l694) and 48 closed fair-cost outcomes (at least 12 in each half from 2026-11-17). The check reads the store only. The weekday workflow requests observe memos inside that ceiling; with `--apply` the module writes `generated_at` before those requests so a 105-minute step timeout still leaves a fresh store (see [strategy-book-observe.md](strategy-book-observe.md#memo-led-ranking-shadow-l694)). It does not ingest, open book episodes, set `forward_live`, or turn on live capital. `influences_live=false`. | `docs/data/strategy_book_memo_ranking_shadow.json` | Live |
| `check_strategy_book_memo_calls` | **Strategy book memo calls refreshed** (info) / **Strategy book memo calls coverage low** (warn) / **Strategy book memo calls failed** (warn) | After the memo-ranking shadow check. Refreshes `docs/data/strategy_book_memo_calls.json` from observe candidates, committed charts, and point-in-time research revisions (`research_call_63`). Append-only ledger. Readout is report-only. `auto_fixable=false`. `influences_live=false`. See [strategy-book-memo-calls.md](strategy-book-memo-calls.md) | `docs/data/strategy_book_memo_calls.json`, `docs/data/strategy_book_memo_calls_ledger.jsonl` | Live |
| `check_strategy_book_leading_board` | **Strategy book leading board refreshed** (info) / **Strategy book leading board failed** (warn) | After memo Call63 scoring. Refreshes `docs/data/strategy_book_leading_board.json` from the observe store, memo calls store, demo ledger, and committed charts. Median fair-cost % and matched excess at 10 / 21 / 63 sessions where data exist: **hold-to-horizon marks** from the fill close (`basis: hold_to_horizon_mark_ignores_actual_exit`); the book's actual exit is not used (a close at session 15 still gets a 21-session mark). Regime splits (`above`/`sideways` vs `below`); stressed bucket uses whole-screen market-proxy excess; Call63 spread at 20 sessions; launch share; demo slippage rollup; composite-score top quintile with `status` when the feature is absent on episodes. Every block is `leading_only` and must not feed promotion or gates. Info rolls into the weekly ops digest. `auto_fixable=false`. `influences_live=false`. | `docs/data/strategy_book_leading_board.json` | Live |
| `check_strategy_book_candidate_counterfactual_ledger` | **Strategy book candidate counterfactual ledger refreshed** (info) / **Strategy book candidate counterfactual ledger failed** (warn) | After the leading board refresh. Refreshes `docs/data/strategy_book_candidate_counterfactual_ledger.json` from observe candidates (`collect_candidates`), committed charts, and forward status. Records disposition and `skip_reason` per signal; scores fair-cost episode % at 10 / 21 / 63 sessions on fixed-stake v0 with hold-to-horizon marking. Append-only ledger for first-seen candidates. Boards include `by_disposition`, missed-buy delta (skipped vs filled @63), and gate-reject counterfactual medians. `leading_only`; not a promotion gate. `auto_fixable=false`. `influences_live=false`. See [strategy-book-candidate-counterfactual-ledger.md](strategy-book-candidate-counterfactual-ledger.md) | `docs/data/strategy_book_candidate_counterfactual_ledger.json`, `docs/data/strategy_book_candidate_counterfactual_ledger.jsonl` | Live |
| `check_strategy_book_cash_limited_ftl_siblings` | **Strategy book cash-limited FTL sibling pair refreshed** (info) / **Strategy book cash-limited FTL sibling pair failed** (warn) / **Strategy book sibling slots occupied** (warn) | After the candidate counterfactual ledger. Refreshes `docs/data/strategy_book_cash_limited_ftl_siblings.json` from observe episodes (`primary` vs `ladder_no_deadline`), forward status candidates, and the sizing rules in [strategy-book-cash-limited-ftl-siblings.md](strategy-book-cash-limited-ftl-siblings.md). Registers both sibling slots on first successful run. Portfolio cash simulation (not per-trade paired). `auto_fixable=false`. `influences_live=false` | `docs/data/strategy_book_cash_limited_ftl_siblings.json`, `docs/data/strategy_book_sibling_slots.json` | Live |
| `check_strategy_book_idle_cash_tracker_twin` | **Strategy book idle-cash tracker twin refreshed** (info) / **Strategy book idle-cash tracker twin failed** (warn) | After the cash-limited FTL sibling pair. Refreshes `docs/data/strategy_book_idle_cash_tracker_twin.json` from primary episodes since cold start, forward charts, and the sizing-lab tracker definition. Marked-to-market NAV on open lots; compares `slots20_tracker` vs uninvested cash on fixed fills. `auto_fixable=false`. `influences_live=false`. See [strategy-book-idle-cash-tracker-twin.md](strategy-book-idle-cash-tracker-twin.md) | `docs/data/strategy_book_idle_cash_tracker_twin.json` | Live |
| `check_strategy_book_memo_model_shadow` | **Strategy book memo model shadow refreshed** (info) / **Strategy book memo model shadow missing** / **Strategy book memo model shadow stale** / **Strategy book memo model shadow unreadable** / **Strategy book memo model shadow fail-closed** | L703 observe-only shadow. `composer-2.5` and `grok-4.6` write shadow memos on real strategy-book signals whose fill close is still ahead (at most 3 signals a run, $24 this ISO week). A block is a hit when the 63-session fair-cost return is negative; a pass is a hit when it is zero or positive. The 10- and 20-session marks come from the memo-free early-indicator helper. A missing verdict, a quote that does not resolve, a memo after the fill close, or a memo older than 21 days at that close is no score. Below 8 scored names the hit rate stays null. `authorize_live_llm_influence` fail-closes. `decision.json` outcome `inconclusive_keep` leaves `composer-2.5`; this check never applies a switch. Reads the store only. The weekday forward workflow requests the memos. `auto_fixable=false`. `influences_live=false`. It does not feed the book, change a fill, or rememo a live name. See [strategy-book-memo-model-shadow.md](strategy-book-memo-model-shadow.md) | `docs/data/strategy_book_memo_model_shadow.json` | Live |
| `check_strategy_book_demo_mirror` | **Strategy book demo mirror not configured** (info) / **Strategy book demo orders placed** (info) / **Strategy book demo reconciliation mismatch** (warn) / **Strategy book demo slippage** (info) / **Strategy book demo position stuck** (warn) / **Strategy book demo FX order rejected** (warn) / **Strategy book demo catch-up waiting** (warn) / **Strategy book demo quantity precision rejected** (warn) / **Strategy book demo cash short** (warn) / **Strategy book demo entry missed its fill session** (warn) / **Strategy book demo account looks reset** (warn) / **Strategy book demo period** (info) | Reads `strategy_book_demo_ledger.json` after the observe check. Does not place orders or call Trading 212. The forward workflow plans and reconciles after each close; the near-close workflow (`strategy-book-demo-near-close.yml`) sends orders 40 to 3 minutes before each market's cash close, only when `TRADING212_DEMO_API_KEY` and `TRADING212_DEMO_API_SECRET` are set, and only to the demo host. Not configured is info while those secrets are absent. Mismatch is the raw-price ledger versus the practice-account statement. Slippage is info and reports on-time entries, on-time exits and catch-ups separately, plus the on-time entry fill rate and how far missed entries moved; it does not replace the book's assumed half-spread. The same summary is copied to `strategy_book_demo_slippage.json` and shown on the observe dashboard strip (Analysis → Observe → Strategy book, and the compact Automation queue strip). That copy does not feed the book. Position stuck is a market catch-up (buy or sell) still not done after 5 rejections. Catch-up waiting means a catch-up has waited through a full weekday of near-close slots without a send, so the near-close workflow is probably not firing. FX order rejected means Trading 212 refused an order that converts from the GBP account currency (US and euro entries); the conversion fee is reported with slippage, not inside it. Quantity precision rejected means a buy sized to the expected decimals was still refused for precision in the last 7 days, or the allowed decimals floor an order to zero, so it was not sent; the decimals the broker allowed are stored per instrument in the ledger. Cash short means the practice account refused an order for insufficient funds in the last 7 days; the owner tops it up, which on a practice account is a reset (human tasks `adhoc-t212-demo-cash-top-up` and `adhoc-t212-demo-new-period`). Entry missed its fill session means the book filled a primary entry with no `pending_fill` row while its near-close window was open, for fill sessions from 2026-12-03 on, after the forward-walk and partial-bar fixes; see [late entries](strategy-book-demo-mirror.md#late-entries). Account looks reset means every position the ledger holds is missing from the practice account and its cash moved, with no new demo period recorded; the mirror sent nothing and the owner records the reset ([new period](strategy-book-demo-mirror.md#practice-account-reset-and-new-period), human task `adhoc-t212-demo-new-period`). Demo period names the current period (start, opening cash, the 100 GBP-equivalent entry stake from period 2) and the last closed one (fills, slippage, fill rate, final reconciliation, archive under `docs/data/strategy_book_demo_periods/`), plus that period's paper tracking: positions held at the reset close on paper at the book's exit price, outside fill stats, and the period's sterling P&L completes as they close ([paper tracking](strategy-book-demo-mirror.md#paper-tracking-of-a-closed-period)). `auto_fixable=false`. `influences_live=false`. See [strategy-book-demo-mirror.md](strategy-book-demo-mirror.md) | `docs/data/strategy_book_demo_ledger.json` | Live |
| `check_strategy_book_fx_rates` | **Strategy book FX rates refreshed** (info) / **Strategy book FX rates missing** / **Strategy book FX rates unreadable** / **Strategy book FX rates incomplete** / **Strategy book FX rates stale** | Reads `docs/data/strategy_book_fx_rates.json`. Does not fetch and does not rescore the proof bars. The forward job writes Yahoo session closes for CHF, SEK, HKD and SGD (USD per 1 unit) before the proof board. Info names each pair's first and last `as_of` while `generated_at` is within 5 days and every pair has a close. Warns when the file is missing, unreadable, missing a pair, or older than 5 days. A quote outside its USD-per-unit band is not stored. `auto_fixable=false`. `influences_live=false`. Does not change the fair-cost formula or the primary exit. See [strategy-book-proof.md](strategy-book-proof.md#where-the-rates-come-from) | `docs/data/strategy_book_fx_rates.json` | Live |
| `check_strategy_book_proof` | **Strategy book proof board** (info: how many of the seven bars pass, and the counted episode count) / **Strategy book proof board missing** / **Strategy book proof board unreadable** / **Strategy book proof board stale** | Reads `docs/data/strategy_book_proof_board.json` after the forward walk. Does not rescore episodes and does not edit the observe store, the registration, or any sealed board. Info while the file is readable and `generated_at` is within 5 days. Warns only when the file is missing, unreadable, or older than 5 days. A failing bar stays info. `auto_fixable=false`. `influences_live=false`. Meeting every bar only lets the owner consider plan step 5.5; it opens nothing. The archive replay block in the same file is survivorship-biased and is not the proof. See [strategy-book-proof.md](strategy-book-proof.md) | `docs/data/strategy_book_proof_board.json` | Live |
| `check_strategy_book_post_exit_counterfactual` | **Strategy book post-exit counterfactual refreshed** (info) / **Strategy book post-exit counterfactual failed** | After the reviews check. Refreshes `docs/data/strategy_book_post_exit_counterfactual.json` from the observe store and committed charts. One row per closed primary episode that exited before session 63 from the fill: name return and matched excess from the exit through maturity, or the path so far while the chart is short. Frozen once session 63 is on the chart. Does not walk, reopen a position, rewrite post-sale notes, or change the sealed exit. `auto_fixable=false`. `influences_live=false`. See [strategy-book-post-exit-counterfactual.md](strategy-book-post-exit-counterfactual.md) | `docs/data/strategy_book_post_exit_counterfactual.json` | Live |
| `check_strategy_book_fair_value` | **Strategy book fair value** (info: primary episodes with a range versus insufficient_data, and the primary median margin) / **Strategy book fair value missing** / **Strategy book fair value unreadable** / **Strategy book fair value stale** | Reads `docs/data/strategy_book_fair_value.json` after the forward walk. Does not recompute the range and does not edit the observe store, memos, the walker, or the registration. Info while the file is readable and `generated_at` is within 5 days. Warns only when the file is missing, unreadable, or older than 5 days. A bucket that is still `insufficient_data` stays info. `auto_fixable=false`. `influences_live=false`. See [strategy-book-fair-value.md](strategy-book-fair-value.md) | `docs/data/strategy_book_fair_value.json` | Live |
| `check_eodhd_coverage` | **EODHD coverage check** (info) / **EODHD coverage check store unreadable** (warn) | Reads `docs/data/eodhd_coverage_check.json` after the owner's workflow run. Does not call EODHD. No finding when the file is absent. Info summarises the verdict and date when readable. Warn only on unreadable JSON. `auto_fixable=false`. `influences_live=false`. Observe-only trial for plan step 3.3. See [eodhd-coverage-check.md](eodhd-coverage-check.md) | `docs/data/eodhd_coverage_check.json` | Live |
| `check_strategy_book_uk_replay` | **Strategy-book UK replay** (info) / **Strategy-book UK replay store unreadable** (warn), and the same pair suffixed **v1** for the v1 store | Reads `docs/data/strategy_book_uk_replay.json` and `docs/data/strategy_book_uk_replay_v1.json` after the owner's dispatch-only workflow. Does not call EODHD. No finding when the file is absent. Info names the phase and the holdout verdict (`not_revealed` until the single reveal). Warn only when the JSON cannot be read. `auto_fixable=false`. `influences_live=false`. The store is aggregates only. See [strategy-book-uk-replay-runbook.md](strategy-book-uk-replay-runbook.md) | `docs/data/strategy_book_uk_replay.json` | Live |
| `check_ch_failed_name_statements` | **Companies House statements for failed UK names** (info) / **Companies House failed-name statements store unreadable** (warn) | Reads `docs/data/ch_failed_name_statements.json`. Does not call Companies House. No finding when the file is absent. Info states the combined check A count (EODHD depth from 2013 or a Companies House EPS from 2013) against the bar of 7. When `leaver_coverage` is present it also states how many Companies House-applicable FTSE 350 delisting leavers have an EPS for every expected year. Warn only when the JSON cannot be read. `auto_fixable=false`. `influences_live=false`. See [ch-failed-name-statements.md](ch-failed-name-statements.md) | `docs/data/ch_failed_name_statements.json` | Live |
| `check_strategy_book_us_rehearsal` | **Strategy-book US rehearsal: development block committed** (info) / **Strategy-book US rehearsal: confirmation revealed** (info) / **Strategy-book US rehearsal: licensed data deletion due** / **Strategy-book US rehearsal store unreadable** / **Strategy-book exit lab: development-window scores committed** (info) / **Strategy-book exit lab round 2: development-window scores committed** (info) / **Strategy-book exit lab round 3: development-window scores committed** (info) / **Strategy-book slot-ranking lab: scores committed** (info) / **Strategy-book slot-count lab: scores committed** (info) / **Strategy-book sizing lab: scores committed** (info) / **Strategy-book score lab: scores committed** (info) / **Strategy-book spike lab: scores committed** (info) | Reads the owner-committed aggregate store after the replay check; never writes it. The exit-lab info row names the choice-rule pick for the [bench-seal review](strategy-book-bench-seal-review.md). The round 2 row names the capital-days return of the primary and of the leave-tier control (input to the version review). The round 3 row names the choice-rule pick for the N259-shaped trend break (both sides of launch, no time cap). It seals nothing. The slot-ranking row names the registered order's slot-book return in each window and the choice-rule pick (L691, input to the version review). The score lab row names the check window's all-signal capital-days excess and hit rate, the eligible scores and the choice-rule pick (a screen for outperformance per capital-year, owner 2026-11-30). The spike lab row names the eligible sell-and-buy-back variants, the pick and its stress-cost paired mean per window (exit and hold rules, owner 2026-12-02). Info rows report the development block and the single reveal. The deletion warn runs from `licensed_data.first_used_at` plus 30 days until `ftse-strategy-book-rehearsal confirm-deleted` stamps `deleted_at`. The store holds aggregates only (no tickers, prices, fundamentals or per-episode rows); licensed files stay outside the repo. `auto_fixable=false`. Observe-only; the forward bench is unchanged. See [strategy-book-us-rehearsal-runbook.md](strategy-book-us-rehearsal-runbook.md) | `docs/data/strategy_book_us_rehearsal.json`, `docs/data/strategy_book_exit_lab.json`, `docs/data/strategy_book_exit_lab_round2.json`, `docs/data/strategy_book_exit_lab_round3.json`, `docs/data/strategy_book_ranking_lab.json`, `docs/data/strategy_book_score_lab.json`, `docs/data/strategy_book_spike_lab.json` (all excluded from GHA commits) | Live |
| `check_agent_token_usage` | **Agent token usage (measuring)** (info) / **Agent token usage near weekly warning** / **Agent token usage over weekly warning** / **Agent token usage coverage gap** (info) / **Agent token usage commit gap** (info) | Week-to-date server raw cost, tokens, top jobs, and research-memo median/p90 versus the $0.40 estimate. Measuring mode while `token_usage_weekly_warning_raw_usd` is null. Warns at 80% and over 100% once that threshold is set. Coverage info when more than 10% of the week's rows have `usage_error` or are still cost-pending after 48h. Commit-gap info names workflows that run an agent and do not push shards to main. `auto_fixable=false`. Does not change `weekly_ops_cap_usd`. See [agent-token-usage.md](agent-token-usage.md) | `docs/data/agent_usage/`, `docs/data/agent_usage_cost_backfill.json`, `docs/data/agent_usage_weekly.json` | Live |
| `check_n200_tech_timing_observe` | **N200 tech-timing observe refreshed** / **N200 volume gate ready for review** (thickness / pipeline badge) / **N200 alone-path interesting — promotion design optional (F8)** | Sealed observe-only strand B (`strand-b-plain-value-tech-timing-v0`): raw_buy_tier identity + ±14d entry/exit brackets from archive history. Cost-aware absolute `smooth_ret_cohort_median` primary (fair-cost standing rule — [fair-cost-primacy.md](fair-cost-primacy.md)); **per-lever** entry/exit best-feasible verdicts independent of path P&L; control excess + stress report-only. Sample-thickness is quiet info; interestingness (fair control > 0 ∧ exit ≠ lose) is Push/checklist heat with disposition sink. Never writes books/knobs. Dashboard: Analysis → Observe **model switcher** (N200) + Automation → Queue **N200 pipeline health**. See [n200-tech-timing-observe.md](n200-tech-timing-observe.md) | `docs/data/n200_tech_timing_observe.json`, `docs/data/n200_tech_timing_registration.json`, `queue_health.n200_pipeline_health` | Live |
| `check_n201_value_mom_observe` | **N201 value-mom observe refreshed** / **N201 volume gate ready for review** (thickness) / **N201 alone-path interesting — promotion design optional (F8)** | Sealed observe-only strand C (`strand-c-short-horizon-value-mom-v0`): plain EY top-30% local + 12–1 mom > 0 + `financial_health` pass; fixed 100 local stake; 63d or identity/quality-break exit; fair-cost `smooth_ret_cohort_median` primary (independent of fund NAV); patient-hold excess + stress report-only. Interestingness = thickness ∧ phase ∧ fair > 0 ∧ excess > 0 (Push heat; F8). Launch-queue waiter (does not steal P1 from holdings/N200). Never writes books/knobs. Dashboard: Analysis → Observe **model switcher** (N201) + Automation → Queue compact strip. See [n201-value-mom-observe.md](n201-value-mom-observe.md) | `docs/data/n201_value_mom_observe.json`, `docs/data/n201_value_mom_registration.json`, `queue_health.n201_pipeline_health` | Live |
| `check_n206_plain_ey_observe` | **N206 plain-EY observe refreshed** / **N206 volume gate ready for review** (thickness) / **N206 alone-path interesting — promotion design optional (F8)** | Sealed observe-only strand D (`strand-d-plain-ey-identity-v0`): patient plain EY top-30% local + `financial_health` pass; no momentum filter; fixed 100 local stake; 63d or identity/quality-break exit; fair-cost `smooth_ret_cohort_median` primary; cash excess + stress report-only; `influences_live=false`; alone-first; interestingness = thickness ∧ fair > 0 (alone design optional — no assessment crown). Does not widen `max_positions` / `sector_cap`, promote N200/N201/N210, or crown an assessment primary. Dashboard: Analysis → Observe **model switcher** (N206) + Automation → Queue compact strip. See [n206-plain-ey-observe.md](n206-plain-ey-observe.md) | `docs/data/n206_plain_ey_observe.json`, `docs/data/n206_plain_ey_registration.json`, `queue_health.n206_pipeline_health` | Live |
| `check_n210_ai_judgment_observe` | **N210 AI-judgment observe refreshed** / **N210 volume gate ready for review** (thickness) / **N210 alone-path interesting — promotion design optional (F8)** | B3 sealed observe-only judgment instrument (`strand-e-ai-judgment-fixed-stake-v0`): progressive fixed-stake AI/filter episodes; fair-cost episode % primary; unfiltered buy-tier excess report-only; `influences_live=false`; launch-queue waiter; matched-30 untouched. Interestingness after thickness when fair median > 0. Never writes books/knobs. Dashboard: Analysis → Observe **model switcher** (N210) + Automation → Queue compact strip (`queue_health.n210_pipeline_health`). See [n210-ai-judgment-observe.md](n210-ai-judgment-observe.md) + [b3-scoreboard-epoch.md](b3-scoreboard-epoch.md) | `docs/data/n210_ai_judgment_observe.json`, `docs/data/n210_ai_judgment_registration.json`, `docs/data/b3_scoreboard_epoch_registration.json`, `queue_health.n210_pipeline_health` | Live |
| `check_n215_technical_veto_observe` | **N215 soft-band technical veto observe refreshed** | Sealed observe-only soft veto risk scores (`n215-soft-band-veto-v0`): frozen feature→score recipe + PASS/WARN/SOFT_VETO/HARD_CANDIDATE bands on N200 closed episodes (N210 anecdote); charts ≤ buy_ts; durable justification trail; catch/miss rollup vs hard-rule companion. `influences_live=false`; never writes books/knobs. See [n215-technical-veto-observe.md](n215-technical-veto-observe.md) | `docs/data/n215_technical_veto_observe.json`, `docs/data/n215_technical_veto_registration.json` | Live |
| `check_n215_reentry_observe` | **N215 reentry observe (WARN+×R1) refreshed** | Sealed observe-only MONITOR reentry (`n215-reentry-warn-r1-v0`): WARN+ soft-band gate × R1 breakout-wait (R5=40d / R6=−15%); forward walk from buy_ts with bars ≤ t; re-admit / never / path-cost Δ / loser abandon. `influences_live=false`; never writes books/knobs. See [n215-reentry-observe.md](n215-reentry-observe.md) | `docs/data/n215_reentry_observe.json`, `docs/data/n215_reentry_registration.json` | Live |
| `check_two_lot_replay` | **Two-lot retention beats full exit in replay** / **Core thesis exit changes the kept-core replay** / **Tactical timing overlay beats replay baseline on two-lot sleeve** | Retention: on `buy_tier_level`, core kept, harvest skim, or profit residual beats selling the whole position by ≥1pp, and the full-exit replay is within 2% of logged NAV. Core sell: a persisted hard avoid or failed research verdict (`pass` / `sell` / `avoid` / `exit`, lasting `exit_confirm_screens`) moves that kept-core replay by ≥1pp. Rank and a lost cheapness screen do not sell the core. Tactical timing (L569): `tactical_timing` block scores entry overlays on the tactical sleeve only; warn when median fair-cost episode % beats replay baseline by ≥1pp. Observe-only — no book edit. See [two-lot-replay.md](two-lot-replay.md), [two-lot-tactical-timing.md](two-lot-tactical-timing.md) | `docs/data/two_lot_replay.json` | Live |
| `check_sec_companyfacts_coverage` | **SEC filed FCF diverges from Yahoo basis on US buy-tier** / **SEC companyfacts coverage below target on US memos** | Divergence: SEC-filed OCF − capex differs from the Yahoo `filing_aligned` basis by >25% on a US buy-tier memo name (`info` for 1–2 names, `warn` from 3). Coverage: under 80% of US memo names have `sources/sec_companyfacts.json` (`info`). Observe-only (L544) — scoring still reads Yahoo. See [sec-companyfacts.md](sec-companyfacts.md) | `docs/data/sec_companyfacts_coverage.json` | Live |
| `check_sec_filing_aligned_twin` | **SEC filing_aligned twin would change reconcile_fcf policy on US buy-tier** | L546 observe twin: feed SEC companyfacts into `reconcile_fcf` `filing_aligned` and compare policy FCF/basis/mismatch vs Yahoo (`info` for 1–2 buy-tier deltas, `warn` from 3). Epoch `sec-filing-aligned-twin-v0`; `influences_live=false` — never edits live scoring/overlays/books. The summary names why they differ (gap classes: immaterial, Yahoo rows missing, currency or scale, capex definition, OCF definition). See [sec-companyfacts.md](sec-companyfacts.md) | `docs/data/sec_filing_aligned_twin.json` | Live |
| `check_sec_filing_aligned_twin` | **SEC fill-only twin would fill missing Yahoo cash-flow rows on US buy-tier** | N292 sealed arm (`fill_only` in the same store, epoch `sec-fill-only-twin-v0`, rules fingerprinted by `rules_sha256`): SEC OCF − capex enters `filing_aligned` only where Yahoo has no OCF or capex row for SEC's latest fiscal year, after an OCF unit anchor on an overlapping year. `info` whenever any buy-tier name is filled; names the year-absent / row-missing split, policy changes, and fill-ledger agreed / disagreed / open counts against later Yahoo rows. `influences_live=false`. See [sec-companyfacts.md](sec-companyfacts.md#n292-sealed-fill-only-arm) | `docs/data/sec_filing_aligned_twin.json` → `fill_only` | Live |
| `check_hkex_direct_coverage` | **HKEX direct filings not yet on hang_seng buy-tier memos** / **HKEX direct feed silent on freshly ingested hang_seng memos** | Coverage: under 80% of hang_seng buy-tier names have `hkex_direct` annual + interim bodies (`info`). Silent: a `.HK` index fully re-ingested in the last 7 days has zero `hkex_direct` rows (`info` for 1, `warn` from 2), meaning HKEXnews changed shape. Observe-only (L543); reads committed indexes. See [hkex-direct-filings.md](hkex-direct-filings.md) | `docs/data/hkex_direct_coverage.json` | Live |
| `check_amf_direct_coverage` | **AMF direct filings not yet on French buy-tier memos** / **AMF direct feed silent on freshly ingested French memos** | Coverage: under 80% of French buy-tier names (`.PA` / French LEI across euro markets) have `amf_direct` annual + interim bodies (`info`). Silent: a French index fully re-ingested in the last 7 days has zero `amf_direct` rows (`info` for 1, `warn` from 2), meaning the AMF open-data dataset changed. Observe-only (L545); reads committed indexes. See [amf-direct-filings.md](amf-direct-filings.md) | `docs/data/amf_direct_coverage.json` | Live |
| `check_cision_direct_coverage` | **Cision direct filings not yet on Swedish buy-tier memos** / **Cision direct feed silent on freshly ingested Swedish memos** | Coverage: under 80% of mapped Swedish buy-tier names (`CISION_NEWSROOMS`, omxs30 + euro_depth) have `cision_direct` annual + interim bodies (`info`). Silent: a mapped Swedish index fully re-ingested in the last 7 days has zero `cision_direct` rows (`info` for 1, `warn` from 2), meaning a newsroom slug changed or the issuer left Cision. Observe-only (L556); reads committed indexes. See [cision-direct-filings.md](cision-direct-filings.md) | `docs/data/cision_direct_coverage.json` | Live |
| `check_t212_catalogue_freshness` | **Trading 212 catalogue fresh** / **Trading 212 catalogue stale** | Committed `t212_coverage/catalogue/fetched_at.json` age: `info` when ≤14d; `warn` when missing/unreadable or older (names age + weekly `t212-catalogue-refresh.yml`; human adds `TRADING212_API_KEY` / `TRADING212_API_SECRET` when refresh never ran). Age over 14 days with meta present is `auto_fixable`: ops-monitor dispatches `t212-catalogue-refresh.yml` when no run is active. Missing meta stays observe-only. See [t212-catalogue-refresh.md](t212-catalogue-refresh.md) | `docs/data/library/t212_coverage/catalogue/fetched_at.json` | Live |
| `check_chart_high_low_coverage` | **Chart highs and lows complete** / **Chart highs and lows incomplete** | Share of `docs/data/charts/*.json` with a full `highs` / `lows` record: `info` at 95% or more, `warn` below. Charts gain them on their next rebuild (publish schema refresh, strategy-book close refresh); until then channel columns use closes and say `hl_basis=closes`. Observe-only (N254). See [strategy-book-registration.md](strategy-book-registration.md) section 8 | `docs/data/charts/` | Live |

Isolation firewall + fail-open hydrate + **week-first gated dry pack** (no crawler): see
[`universe-filing-archive-pack.md`](universe-filing-archive-pack.md).
Manual drill-down: `ftse-universe-archive-pack` (fail-open suspend on unmeasured, zero-body, or stuck-flag pressure; `head_needs_fat_slot` does not suspend).

Called from `collect_ops_findings` on the daily ops-monitor schedule. Raw
instrument store JSON **is** in `GHA_COMMIT_OPTIONAL` (**L460**) so day-over-day
cohort history lands in git with ops-monitor. The **instrument dashboard**
rollup `docs/data/observe_utilization.json` is also committed with queue-health
refresh (ops-monitor / dashboard-bridge): Queue & hunter + Analysis show warn
state, **freshness / staleness**, and **trajectory** (delta vs last cycle;
lower warn/gap = better). Prefer those trajectory indicators over
non-contextual absolute counts. A `lagging` freshness badge now means a
commit-path anomaly (stores should co-commit with `ops_status`); it is no
longer an intentional gap. Archive pack run / bottleneck / status-panel JSON are
owned by the archive workflow (not L460) so ops-monitor cannot rewind a fresher
pack pass; ops-monitor still refreshes `universe_filing_archive_status.json`
hours-since / next-widen from the committed pack_run.

## Lifecycle maturity mix trajectory (L463)

Observe-only composition twin for open books. Spot mix already lives on
`lifecycle_board`; this instrument appends a slim **history** of:

| Metric | Definition |
|--------|------------|
| Early share | `(just_bought + growth) / held` on `buy_tier_level` (else default track) |
| Median age | Median `days_in_column` on held columns (shown cards; truncated flagged) |
| UW-by-stage | Share of shown cards with `unrealized_pnl_pct < 0` per held column |

FTSE live reports may omit `last_price`; board enrich (L464) fills marks from
library signals / HI price map so UW is not blank. Still local P&L vs
`avg_cost` — not FX.

**Separation (hard):** does not feed or rewrite cumulative / epoch
`beat_market` / `excess_after_costs`, exit_shadow / realized-at-exit reviews,
L462 WoW NAV twin, N153 FX bookkeeping, or decision-review knob apply.
| Surface | Detail |
|---------|--------|
| Store | `docs/data/lifecycle_maturity_trajectory.json` (ops-monitor optional commit + dashboard-bridge; email-report excludes) |
| Board | `docs/data/lifecycle_board.json` — light weekday refresh (**L468**) before maturity collect when age ≥18h; also email-report / local `/api/refresh` / lifecycle experiment start\|ack |
| Trigger | `collect_ops_findings` → `check_lifecycle_maturity_trajectory` (board light-refresh then twin); also queue-health |
| Dashboard | Lifecycle → **Maturity mix** (`#lifecycle/maturity`) — trajectory badges + freshness (prefer over raw counts); Positions board stays on `#lifecycle` / `#lifecycle/{market}`; **Sealed models** (`#lifecycle/sealed/n200` and n201 / n206 / n210) is a separate display of the four observe books |
| Finding | **Lifecycle maturity mix trajectory stalled** when missing/stale (`auto_fixable=False`) |
| CLI (optional) | `ftse-dashboard-bridge refresh-lifecycle-maturity`; `ftse-dashboard-bridge refresh-lifecycle-board` |

Young / focus books looking early-heavy is expected — headline context, not a heal cue.

### Sealed observe lifecycle pages

The four `sealed_observe_only` refreshes (`check_n200_tech_timing_observe`,
`check_n201_value_mom_observe`, `check_n206_plain_ey_observe`,
`check_n210_ai_judgment_observe`) also write
`docs/data/sealed_lifecycle.json`. Each model page groups one-line chips
(ticker, days in the current column, episode fair-cost % or a stored open
mark) under just bought / holding / just sold / post sale, using
`JUST_BOUGHT_DAYS` and `JUST_SOLD_DAYS` (both 14). On refresh, open episodes
get `open_mark_return` from **real archive quotes** (entry snap price →
latest available quote for that ticker), fair-cost as if closed at the mark
(`OPEN_MARK_BASIS` = `fair_cost_as_if_closed_latest_quote` — same buy+sell
drag as closed episodes). Missing entry or mark quote → fail closed, chip
stays “No stored mark”; never invent a price. Open marks are display-only
(not path primary / cohort median). The chip percent is not the cohort
median and not the sample-mean strip. Above the board, the same page
collates companion + phase/volume/path stages (+ N200 levers / freshness)
from the observe store and `queue_health.*_pipeline_health` — single source
of truth with Analysis → Observe; no divergent numbers. Full path table
stays one click away on Analysis. `influences_live` stays false. No extra
cron and no human gate. Dashboard: Lifecycle → **Sealed models**
(`#lifecycle/sealed/n200`).

### Weekday light lifecycle_board refresh (L468)

Maturity mix `surface_freshness` follows **board content age**
(`lifecycle_board.generated_at`), not the maturity twin store age. Before L468,
ops-monitor refreshed only the twin, so mid-week gaps after a sparse
email-report correctly showed **Surface stale** until the next Sunday publish.

| Layer | Behavior |
|-------|----------|
| Helper | `maybe_refresh_lifecycle_board` → existing `write_lifecycle_board` (all admitted markets / board surfaces; no screen rewrite) |
| When | Board missing/unreadable **or** age ≥ `DEFAULT_BOARD_LIGHT_REFRESH_AFTER_HOURS` (18h, under the 30h stale banner) |
| Trigger | Daily ops-monitor `collect_ops_findings` → `check_lifecycle_maturity_trajectory` |
| Commit | `docs/data/lifecycle_board.json` in `GHA_COMMIT_OPTIONAL` (race-safe with email-report / experiment workflows) |
| Pages | `ops-monitor.yml` dispatches `pages.yml` after a successful artifact push so the live dashboard clears the banner |

Still does **not** contaminate `beat_market` or other analysis measures — board
rebuild is observe composition only.

## UI state reconciliation {#ui-state-reconciliation}

Observe-only **dashboard health** instrument (Cap B). Compares named UI artifacts
so operators can tell when Pages is lying about the working set automation used.

| Layer | Behavior |
|-------|----------|
| Store | `docs/data/ui_state_reconciliation.json` (ops-monitor optional commit; email-report excludes) |
| Trigger | `collect_ops_findings` → `check_ui_state_reconciliation`; refreshed again after human-tasks board write |
| Checks (v0) | Progress report present; dual-suite scoreboard present; human-task ack FP mass-stale heuristic; lifecycle board age ≤ ~30h |
| Dashboard | Overview pulse strip + Automation → **Ops** (`#automation/ops`) full table; Daily hub badge |
| Finding | **UI state reconciliation drift** when `overall` is warn/fail (`auto_fixable=False`, category `dashboard_health`) |
| Non-goals | No eng spray, no auto-republish, no primary-track flip |

Policy green ≠ utility: a Suite A stress book being “primary” does not clear reconcile ambers.

## Daily hub {#daily-hub}

Morning cockpit (Cap C). Operator TZ **Europe/London**; hub payload for “today”
should be ready **before 04:00** local via the **02:30 UTC** early ops-monitor slot
(not by redefining fresh as ~08:45). Built from Project focus seed
(`project_daily_seed.json` / notes Today bullets), **market warning triage**
(open `market_status` admission flags + open ingest deviations → deepen /
dismiss / park), human-tasks open buckets, progress `defer_now`, and reconcile
ambers. History session lists completed **development** tasks (`work_class=dev`)
with **Accept followed** vs **Discuss resolved**.

| Layer | Behavior |
|-------|----------|
| Store | `docs/data/daily_focus.json` (+ `daily_focus_acks.json`, `daily_discuss_inbox.json`, `daily_hub_history.json`, `project_daily_seed.json`, `gha_failure_triage.json`) |
| Trigger | End of `run_ops_monitor` (after human-tasks board); early **02:30 UTC** + morning **07:45 UTC**; optional commit via `GHA_COMMIT_OPTIONAL` |
| Stale | Builder `stale_for_local_date` + client wall-clock (`Europe/London` date ≠ artifact `local_date`) amber banner; reconcile check `daily_hub_local_date_matches_today` after 04:00 |
| Dashboard | Automation → **Daily** (`#automation/daily`): **Today** session + **History** session; Overview pulse embeds top focus lines + history counts |
| Close | Focus lines → `daily-focus-ack` (enriched title/work_class/outcome); human tasks → existing `human-task-ack`; **UI reconcile** ambers → `daily-focus-ack` with `decision=dismiss` (observe-only for `local_date`; Accept is not link-only) |
| Recommendations | Per-task `recommendation` with **Accept** / **Discuss**; structured `options[]` (`{id,label,action}`) render as in-card buttons (human-task ack/defer/approve, focus-ack park, runbook links) without Project chat; Discuss writes `daily_discuss_inbox.json` and copies a Project pickup prompt |
| Review detail | Human-task cards embed `review_detail` (analysis headline + bullets + runbook link) beside the assessment paragraph so PR-fix / checklist review context stays on-card |
| Cap B before Cap C | `write_daily_focus` refreshes `ui_state_reconciliation.json` before embedding reconcile rows so hub-only rebuilds (ack / discuss / human-task-ack) cannot stick a cleared amber |
| Client heal | If `reconcile:daily_hub_local_date_matches_today` is still open but hub `local_date` already equals Europe/London today, Daily UI auto-closes the card (covers Pages lag after Cap B cleared on main) |
| Discuss auto-resolve | When Cap B / hub no longer opens a reconcile check, `write_daily_focus` resolves matching open `daily_discuss_inbox` rows (Discuss alone never closes) |
| Pages deploy | `pages.yml` uses `cancel-in-progress: true` so a stuck environment wait cannot block newer deploys; daily-focus-ack / daily-discuss dispatch `pages.yml` after `[skip ci]` commits |
| Market warning triage | Open admission flags (`zero_body_stuck`, `unmeasured_stuck`, `zero_improve_stall`, …) + open ingest deviations become Daily rows with structured `triage_action` ∈ {`deepen`,`dismiss`,`park`}. **Accept** = observe-safe `focus-ack` when park/dismiss is safe; **Discuss** preferred for priority-slot / rate-limit deepen (euro head). `zero_body_stuck` / `unmeasured_stuck` are **not** dismissable or parkable. When those stuck tickers also have **empty IR allowlist**, triage rationale names IR-seed (deepen alone 0-yields) — still not auto-park. Do not ritual-clear bare `health=warn`. Spare DAX stall → park (do not divert euro). Ingest-deviation dismiss CLI stays manual (Phase B automation parked). |
| GHA failure bundle | Unmatched workflow/CI failures (not on the ci-fix allowlist, not known flakes, not skip_draft timeouts) append onto **one** Daily-hub task (`gha:workflow-ci-failures`) for the Europe/London local date until Accept/ack. Distinct failure types + proposed solutions stack in `docs/data/gha_failure_triage.json`. One discuss rec for the window. Dispatch 403 / missing `actions: write` is hygiene + supervised YAML (email-report pattern), not this card. Ops finding **GHA failure needs Daily-hub triage** (`auto_fixable=False`). |
| Agent push merge-main guard | Warn-only when agent push workflows set `AGENT_PUSH_SKIP_MERGE_MAIN` (bypasses `scripts/agent_push_merge_main.sh` / `agent_push_prep.sh`). Title **Agent push merge-main guard bypass in workflow** (`auto_fixable=False`). |
| Agent push ruff guard | Warn-only when agent push workflows set `AGENT_PUSH_SKIP_RUFF` (bypasses pre-push scoped ruff). Title **Agent push ruff guard bypass in workflow** (`auto_fixable=False`). |
| Status chips | `ready` / `next_steps` / `waiting_on` from seed + notes `Next:` / `Waiting on:` conventions |
| Expansive assessment | Per-task structured `assessment` fields (`where_we_are`, stage duration / `stage_since`, `waiting_for`, `how_achieved`) from seed, notes (`Where:` / `Stage:` / `Since:` / `How:`), status markers, and observe fillers (market triage, human gates, reconcile). Missing duration stays `duration unknown` in JSON (no invented dates). **UI** renders one coherent paragraph from the fields that are present — empty waiting/how and bare “proposed / duration unknown” are omitted (no labeled “not stated” rows) |
| Accept-streak hint | Observe-only footer when ≥5 Accepts / 30d with 0 Discuss on a family — never auto-flips `automated: true` (N169) |
| Aim filter | Suite A stress streaks / off-buy-tier zero-filing themes stay out unless already a checklist item or focus line |
| Focus relevance | `check_daily_hub_relevance` (P1/P2 phrase anchors) — see [Daily hub Focus relevance](#daily-hub-focus-relevance) |
| Status + Push + Explore | `status_report` / `push_suggestions` / `explore_suggestions` on `daily_focus.json` via `daily_hub_attention.py` (locked D1–D7). Focus = chips only (no Accept). Market hub rows skip ritual `health_warn` park (D2). Push ≤3 fail-closed; consumes Package M `post_sell_cue_digest.json` **`hub_feed` only** (L620: Status cue counts / sunday nest; Explore ≤2 from `explore_candidates`; Push only from `push_candidates` — fail closed if `hub_feed` missing; never invent `items`/`headline` stubs). Finding **Daily push suggestions empty while mapped warns open** (`check_daily_hub_push_empty`, `auto_fixable=False`) — see [Daily hub attention](#daily-hub-attention) |

Project notes `Today —` bullets are the editorial surface; after the morning build,
JSON wins for the UI. Agents do not push unprompted into chat — say
`discuss daily recommendation \`rec-…\`` in the Project conversation.

## Daily hub attention {#daily-hub-attention}

Locked two-lane redesign (Project store `docs/daily-hub-attention-redesign.md` D1–D7 **A**).

| Layer | Behavior |
|-------|----------|
| Status | Deterministic `build_daily_status_report` from ops / scoreboard / eng / defer / post-run / optional post-sell digest; digest Status row uses timing+selection cue counts + `sunday_nest.summary` + `hub_feed` counts (not legacy `items`/`headline`); eng strip only `open`/`parked`/`pr_open`/`in_progress` (never merged/cancelled) |
| Push | `build_daily_push_suggestions` ≤3; cites mapped ops findings + eng head + defer met; fail-closed empty OK; Package M Push only via `hub_feed.push_candidates` (usually empty unless a cue maps to a live human gate — L620). **Close-loop:** eng Push only for live `open`/`parked`; terminal `merged`/`cancelled`/`completed`/`failed` (or a `merged_at` stamp) never suggested. Stale ops **Parked engineering…** / **Orphaned pr_open…** findings are re-checked against live `engineering_tasks.json` (attention-parked + queue-clearing pause; any remaining `pr_open`) — drop from Push/Status when healed, even if `ops_status.json` has not refreshed yet. **B3 relevance:** while `evidentiary_demotion_ai_judgment_fair_v1` is committed and `primary_track` is still `ai_judgment_fair`, **Primary book trails its control** stays an observe warn (Status label `Observe (not Push)`) and is not a Push card — the outstanding gap is one **Later** chip (crown only after N210 / matched-30 volume gates). **Decision-review knobs saturated** drops from Push when every named book is that demoted track (anti-C already locked). If another book is also saturated, Push keeps one **now** card naming only that outstanding book. Hub tasks whose structured cite is a terminal eng id, a merged `pr_number`, or a merged fix SHA are removed. No new manual dismiss. |
| Explore | `build_daily_explore_suggestions` ≤2; seed `explore_lines` then Package M `hub_feed.explore_candidates` (L620) then non-post-sell quality-barred defaults; badge not-today; Accept = park later (defer/fragment), never eng; no hardcoded post-sell twin stub |
| Finding | **Daily push suggestions empty while mapped warns open** — observe-only (mapped warns also re-validate parked-eng against live queue) |
| Non-goals | No LLM brainstorm dump; no inventing post-sell digest / N205 / fake `hub_feed` items (sibling package M); no forever-dismiss chrome |

## Daily hub Focus relevance {#daily-hub-focus-relevance}

Observe/warn-only cross-check so Focus / “today’s north star” lines do not drift
from standing spend priorities while the rest of the hub stays green.

| Layer | Behavior |
|-------|----------|
| Anchors | Committed `docs/data/daily_hub_priority_anchors.json` — `required_groups` (P1 live-path bind + P2 offline ingest / clash-aware) and `stale_phrases` (demoted heroes such as RAT.L-as-north-star, Daily hub Phase 1 land, starve-euro-fat aim). Edit this file when P1/P2 wording changes. |
| What “relevant” means | Combined Focus titles+summaries (prefer `project_daily_seed.json`, else published `daily_focus.json`) plus the Daily hub aim line in `docs/app.js` must hit ≥1 phrase from **each** required group and must not contain any `stale_phrases`. Deterministic substring match; no LLM. Clash-aware capacity is a P2 constraint, not a separate required hero unless listed in anchors. |
| Trigger | `collect_ops_findings` → `check_daily_hub_relevance` (daily ops-monitor schedule, including early hub slot) |
| Store | `docs/data/daily_hub_relevance.json` (ops-monitor `GHA_COMMIT_OPTIONAL`) |
| Finding | **Daily hub Focus stale vs spend priorities** when mismatch (`auto_fixable=False`, category `dashboard_health`) |
| Non-goals | No auto-rewrite of Focus/seed/aim from the finding alone; no eng spray; market-warning triage copy is out of corpus (Focus + aim only) |
| Response | Human/agent rewrites `project_daily_seed.json` Focus lines and/or aim copy, then next ops-monitor rebuild publishes `daily_focus.json` |

## CLI

```bash
# Check only (no writes beyond ops_status.json)
ftse-ops-monitor run --no-apply --no-draft

# Full run + email only when unfixed warn/fail remain after heal/re-verify
ftse-ops-monitor run --email

# CI: do not fail the workflow when only workflow-overdue checks are red
ftse-ops-monitor run --allow-workflow-stale-exit-zero

# Email the saved report
ftse-ops-monitor email
```

Requires `GITHUB_TOKEN` / `GH_TOKEN` for workflow freshness checks and
`SMTP_*` + `EMAIL_TO` for email delivery.

### Workflow freshness thresholds

| Workflow | Expected | Stale when |
|----------|----------|------------|
| Ingest loop | Mon/Wed/Fri | No success within 30h on scheduled days |
| Orchestrator | Daily | No success within 28h |

When the orchestrator or a Sunday quiet-bundle child (`library-grow`,
`library-model-review`, `email-report`) is **actively running**, overdue findings
for those workflows are downgraded to `warn` and annotated with
`Recovery bundle in flight`.

The GitHub Actions workflow passes `--allow-workflow-stale-exit-zero` so a
morning run that reports orchestrator staleness before catch-up still commits
`ops_status.json` and sends email without failing the job.

| Engineering queue | Weekdays | **3h** when open/pr_open tasks exist; **26h** when the queue is fully idle |
| Analysis review | Sunday | After email-ready **11:00 UTC**, no success within 36h (primary ~10:35) |
| **Library ladder** | Sunday | After email-ready **08:00 UTC**, no success within 36h |
| **Library model review** | Sunday | After email-ready **08:00 UTC**, no success within 36h |
| **Email report** | Sunday | After email-ready **09:00 UTC**, no success within 36h |
| **Data backup** | Sunday | After email-ready **13:00 UTC**, no success within 36h (primary ~12:30) |
| **Paper automation** | Weekdays | No success within 28h |
| **Ops monitor** | Daily | No success within 28h (self-check) |
| **Dashboard bridge** | Weekdays | No success within **1h** (external every-10m primary; see [`dashboard-bridge.md`](dashboard-bridge.md#schedule-primary-vs-backup)) |

Engineering queue reliability depends on external cron (`engineering-queue` job in
`import_cron_jobs.py`); GitHub `schedule` is backup only. Dashboard bridge uses the
same pattern (`dashboard-bridge` job — weekday every 10 minutes).

### Scheduled workflow watch {#scheduled-workflow-watch}

Added 2026-12-12 so a scheduled job cannot stop without a finding. The table
above is hand-tuned. Every other workflow with a `schedule:` cron line in
`.github/workflows/` is watched from its own cron lines
(`src/value_investor/workflow_schedule_watch.py`, called inside
`check_workflow_freshness`). Examples are `strategy-book-forward`,
`strategy-book-demo-near-close`, `universe-filing-archive-pack`, the library
ingest slots, `memo-model-comparison`, `project-traffic` and the Sunday learning
reviews. A new scheduled workflow is watched with no list to edit.

- **Workflow overdue: <name>** (warn). The newest slot at least 3h old has no
  successful run that started at or after it, allowing 30 minutes early. A run
  in flight suppresses it. A missing cron-job.org primary shows up here: the
  GitHub fallback cron alone usually starts hours late. The 2026-12-09 and 12-10
  archive slots would have raised this at the 02:30 UTC pass.
- **Recent workflow failure: <name>** (warn). A failed, **cancelled**, timed-out
  or startup-failed run newer than the last success, in the last 24h (12h for
  the hand-tuned table). Cancelled runs count because a preempted run stops as
  quietly as a failure. A superseding run that succeeds clears it.
- Each watched workflow writes a row with `source: schedule` in the workflow
  checks of `docs/data/ops_status.json`.
- `EXEMPT` in that module holds any workflow whose schedule is not a freshness
  promise, with a reason. It is empty.
- `tests/test_workflow_schedule_watch.py` fails if a cron-job.org job in
  `scripts/import_cron_jobs.py` targets a workflow with no watch.
- **Euro ingest loop** — when `euro_ingest_dispatch.json` has all sprint cron
  flags off (maintenance / exhausted focus), the watch does **not** treat
  `euro-ingest-loop.yml` GitHub `schedule` slots as due (`schedule_promise`:
  false). Deepen is on `library-ingest-maintenance.yml` instead. When sprint
  crons should be on but `cron_job_import_state.json` → `enabled_applied` is
  off, **`Euro ingest cron-job.org primary drift`** (warn) names the gap.
- The same pass covers budget stops in the memo comparisons:
  `check_memo_model_comparison` raises **Memo model comparison judge retry
  blocked by cap** (warn, prefixed per comparison) when a settled judge owes an
  empty-reply retry its cap cannot pay
  ([memo-model-comparison.md](memo-model-comparison.md)).

## Scheduled run lost to push race

`check_scheduled_push_race` runs inside `collect_ops_findings` on the daily
ops-monitor pass. It is warn-only (`auto_fixable` false): a lost push is not
healed by rememo or another ingest.

Over the last 7 days it counts failed **scheduled** workflow runs whose failing
step is a commit or push (Library Ladder, strategy-book forward, epoch-0
weekday marks, library ingest, the ingest loop, hunter-fix). A sync, skip, or
“check committed” step does not count.

A failure is **not counted** (and does not keep **Automation scheduling needs
attention** open on push race) once the **same workflow** has a **later
successful** Actions run—typical when a retry or the next scheduled slot
landed its commit after a one-off push race. Those **recovered** runs are listed
separately in the summary (`N older push-step failure(s) … recovered after a
later success, not counted`) so they stay visible without blocking the rollup.
**Scheduled push race retries exhausted** still inspects only **unrecovered**
push-step failures.

The summary’s primary count is **unrecovered** failures only. It also includes
main commits per UTC day (GitHub search `total_count`; a day that cannot be
read is `?`). The finding is omitted when the unrecovered count is zero.

The push scripts rebase the commit that already exists instead of rebuilding
it, and the per-name ingest loops commit in batches
(`scripts/ingest_hunt_commit.sh`). Shared retry helpers live in
`scripts/gha_fast_push.sh` (`fast_push_sleep` with jitter, `try_rebase_onto`,
`main_moved_under_push`). `scripts/gha_commit_artifacts.sh` owns most forward and
dashboard writers; `push_ingest_loop_artifacts.sh` / `push_library_ingest_artifacts.sh`
stash only paths the job dirtied (not the whole `docs/data/` tree) before overlay,
then use up to 60 main-moved race retries. Weekday rememo uses the same race loop.
`ingest-loop.yml` sets `RACE_MAX_ATTEMPTS: 60` and a 90-minute commit-step
timeout. Strategy-book forward commit uses `GHA_COMMIT_ATTEMPTS: 30`. This finding
is how a burst that still loses the race shows up.

## Scheduled push race retries exhausted

`check_scheduled_push_race_exhaustion` runs inside `collect_ops_findings` on
the same daily pass as the broader push-race check. It is warn-only
(`auto_fixable` false): retries are exhausted, not healed by rememo or ingest.

Over the last 7 days it samples failed **scheduled** runs whose failing step
is a commit or push, reads each job log, and counts those whose log contains
`Could not push … after N attempts` or `Failed to push … after N attempts`
(from `scripts/gha_commit_artifacts.sh`, `scripts/push_ingest_loop_artifacts.sh`,
and siblings). The finding is omitted when no sampled run shows exhaustion.
Timeouts that die mid-overlay without exhausting retries stay on
**Scheduled run lost to push race** only.

## Workflow failure recovery

When a Sunday bundle child fails on **main**, dedicated responders classify the
failed log and take a guarded next step (no blind infinite reruns).

| Responder | Trigger | Actions |
|-----------|---------|---------|
| **Library Ladder Responder** | `library-grow.yml` failure | Classify log → **one guarded rerun per ~20h** when partial success / transient / fixed corrupt-json; else draft engineering task |
| **Data self-heal** | Every data-side workflow in the registry (`docs/ops/data-self-heal.md`), plus an hourly sweep of unfixed data-category findings | Playbook, or the existing engineering agent with auto-merge inside the data lane. Activity log replaces per-fix approval. Own health is warn-only |
| **Workflow Failure Responder** | `email-report`, `analysis-review`, `paper-auto`, `horizon-scan`, `automation-orchestrator`, `gha-secret-hygiene` failures | Match log signature → draft scoped `workflow_failure` engineering task. Data workflows moved to data self-heal on 2026-12-18 |
| **CI Fix Responder** | `CI` / `CI Main Nightly` pytest failures | Existing pytest-scoped auto-merge path |

Ledger: `docs/data/library/ladder_responder_log.json` records ladder reruns for
cooldown. Ops monitor surfaces **unresolved** `library-grow` failures on Sundays
via the workflow freshness table above.

CLI (local / Actions):

```bash
ftse-engineering respond-library-ladder --run-id <id>
ftse-engineering draft-workflow-failure --workflow-file email-report.yml --run-id <id>
ftse-data-self-heal run --workflow-file ingest-loop.yml --conclusion failure --log-file /tmp/failed.log
```

## Data self-heal {#data-self-heal}

Owner decision 2026-12-18: data-side failures and detectable warnings are fixed
automatically. The activity log replaces per-fix approval. Strategy and
investment paths keep their gates. Runbook:
[data-self-heal.md](data-self-heal.md).

`check_data_self_heal` reads `docs/data/self_heal_log.json`. Each self-heal
invocation, including a clean workflow success, reconciles that log from the
engineering queue and later workflow runs before it classifies a new failure.

| Finding | Severity | `auto_fixable` | When |
|---------|----------|----------------|------|
| **Data self-heal loop** | info | false | The log has activity and no signature is waiting on a human |
| **Data self-heal needs a human** | warn | false | A signature exhausted two automatic attempts (or the recursion cap) and has not since verified |
| **Data self-heal loop stale** | warn | false | The log has entries and `updated_at` is older than 36 hours |
| **Data self-heal finding families** | info | false | Ops-monitor grouped the current findings and no data-input family is overdue |
| **Data self-heal finding families need a root cause** | warn | false | A data-input family stayed open for the persistence window, or recurred after a clear, without a root-cause task |

Each ops-monitor run groups findings into families and routes them
([finding families](data-self-heal.md#finding-families)). Data-input defects
enter the self-heal loop. A scheduled owner is recorded with a due-by date
instead of a code task. P1 input gaps on names Investment uses get a
gap-closure pin or a root-cause task. Strategy book closes stale and closes
short of session both use the one prices-only close refresh; the family loop
does not dispatch a second price job. Strategy process changes become
Daily-hub proposals and are never applied by Data. Non-data workflow
failures, including Email report and a GHA failure that already needs
Daily-hub triage, stay on the ops hub. The Inputs tab shows families.

The warn is the escalation the loop promised. It does not dispatch another
fix of the loop. A code fix uses `composer-2.5`, then `grok-4.7` (the strongest
Grok the engineering-agent dispatch path accepts). Global daily caps are 12
dispatches and 6 merges, recorded on `summary.caps` in the activity log.
Per-signature bounds stay at 2 playbook actions and 2 failed attempts.
Dashboard: Automation → Ops (`#automation/ops`).

## Finding lanes (`ops_warning` vs `strategy_finding`)

Every `OpsFinding` carries a required **`lane`** persisted in `docs/data/ops_status.json`
(`finding_lane_registry` documents category defaults and title overrides).

| Lane | Meaning | Daily ops SMTP / PM handoff | Sunday weekly digest |
|------|---------|-----------------------------|----------------------|
| `ops_warning` | Broken scheduler, workflow/CI failure, blocked fetch, dashboard invariant, exhausted self-heal, stale job-owned instrument | Unfixed `warn` / `fail` in **NEEDS INVESTIGATION** | — |
| `strategy_finding` | Observe instruments, P1/P2 scoreboards, replay counterfactuals, deferred-trigger owner work, info refreshes | Never | All `info` plus strategy `warn` |

Assignment runs at the end of `collect_ops_findings` (`finalize_ops_findings` in
`ops_finding_lanes.py`):

| Roll-up | Stable title | Notes |
|---------|----------------|-------|
| Per-market close crumbs | **Strategy book closes short of session** / **Strategy book closes stale** | One row listing affected markets (emitters still walk markets in `strategy_book_forward.py`). |
| Factory scheduling | **Automation scheduling needs attention** | Rolls up unfixed **Workflow overdue:** rows, **Scheduled run lost to push race** (unrecovered push-step failures only; same-workflow successes since clear the count), ingest 7d lost/issue counts from `complete_names.json` (`lost_7d` excludes coalesce and replacement-superseded cancels — see [ingest-schedule-lost-triage.md](ingest-schedule-lost-triage.md)), and **cron-job.org quota** / legacy **cron-job.org import jobId map incomplete**. Severity is **`fail`** when a P1 factory path is affected (ingest loop, forward closes, catalogue refresh, push race, or pending cron keys). Constituent scheduling rows are suppressed from daily SMTP while the banner is open. |
| Observe replay | `observe_only: true` on the finding | Registered replay/scoreboard titles (e.g. **Longer holds beat live exit buffer in replay**) and `(observe)` / `observe-only` prose. Daily email uses a separate **Observe / learning (no action)** section; Dashboard v2 Inputs classifies these as **observe (no action)**. |

Overnight auto-review thresholds and the daily hub status strip count **`ops_warning`**
warn/fail only; strategy findings appear as a collapsed **Learning signals** count.

**Fail-safe:** unregistered titles with `warn` or `fail` default to `ops_warning`
(surfaced on daily email) unless the category is `backtest`, `paper`, or `observe`.
`info` rows keep the category default. Checks may set `lane=` explicitly; registry
application does not overwrite an explicit lane. **`overall`**, engineering drafting,
and dispatch gates use **`ops_warning`** unfixed rows only.

### GitHub Actions job exit

`ftse-ops-monitor run` exit code drives the workflow step **Fail job if ops monitor
exited non-zero** (`.github/workflows/ops-monitor.yml`). The gate is
`github_actions_job_should_fail` in `ops_finding_lanes.py`:

| Unfixed finding | Actions job |
|-----------------|-------------|
| `ops_warning` + `fail` | **Fail** (exit 1), except `--allow-workflow-stale-exit-zero` when every ops fail is workflow-overdue only, or `email_deferred` defers the catch-up pass |
| `ops_warning` + `warn` | **Green** (exit 0) — still emails / PM handoff / hub when not deferred |
| `strategy_finding` (any severity) | **Green** — Sunday digest only for daily SMTP |

This is intentionally narrower than “any warn/fail”: strategy and observe
instrument rows must not block artifact commit or Pages deploy. **Recent workflow failure:** and **Workflow overdue: FTSE Ops Monitor** are `ops_warning`; a
`fail` there still fails the job (workflow-stale escape excepted). Data self-heal
and workflow-failure responders are not tied to the ops-monitor exit code — they
react to GHA `workflow_run` events and committed findings, not whether the
daily monitor job stayed green on warn-only days.

**Maintain the registry** when adding a check with a new stable `title`:

1. Prefer an explicit `lane=` at `OpsFinding(...)` if the title is unique.
2. Otherwise add `title → lane` to `OPS_FINDING_LANE_REGISTRY` in
   `src/value_investor/ops_finding_lanes.py` (exact title match wins over category
   default). Prefix rules cover workflow failure titles.
3. Extend `tests/test_ops_finding_lanes.py` parametrized expectations.
4. CI: `scripts/check_committed_data_json.py` fails if any committed finding omits
   `lane`.

`finding_families.py` and dashboard v2 Inputs use the stored lane (legacy inference
only when `lane` is absent on old rows).

## Email policy

By default the workflow sends email only when **unfixed** `ops_warning` findings
leave overall status `warn` or `fail` after heal/re-verify **and** those findings
are not deferred for later-day catch-up. Strategy-lane warns do not appear on daily
SMTP (Sunday weekly digest instead).

Auto-fixes, recovery-in-flight suppressions, and pre-slot Sunday overdue alone do
**not** send email — they still land in `ops_status.json` / `ops_monitor_log.json`.

Use workflow input `email_always=true` or `ftse-ops-monitor run --email-always`
for a digest regardless of status / deferral.

## Guardrails

- Does **not** dispatch `engineering-agent` directly — only `engineering-queue`
- Does **not** change paper books, screen signals, or decision-review knobs
- Code fixes for drafted `ops` tasks follow the normal supervised engineering PR path

## Engineering queue recovery

`ftse-engineering recover-queue` (hourly via `engineering-queue.yml` and daily via ops monitor):

| Situation | Action |
|-----------|--------|
| `pr_open` but PR closed / missing | Reopen → `open` (auto-retry) |
| `failed` with retries left + cooldown elapsed | Reopen → `open` |
| `failed` after max agent retries | Park → `parked` (manual review) |
| `pr_open` with CI red for 48h+ | Park → `parked` (unblocks queue; PR stays for you) |
| Agent finished but spend commit to `main` raced | Retry `scripts/gha_commit_engineering_spend.sh`; do **not** treat as a task failure — PR open continues (`continue-on-error`) |
| Agent runs with **no committable code changes** | After **2** consecutive no-diff runs → `parked` (`record-no-diff` in `engineering-agent.yml`) |
| Agent runs with **no committable code changes** | After **2** consecutive no-diff runs → `parked` (`ftse-engineering record-no-diff`; wired in `engineering-agent.yml`) |
| `open`/`pr_open` whose eng PR already merged | Stamp → `merged` (REST `head=` + `pr_number` + `gh` fallback; also re-healed immediately before dispatch and inside `queue-status`) |
| `preflight_clash` / `workflow_permission` with filings/CH/OCR title but ops/workflow allowlist | Cancel → `cancelled` (`mis_scoped_allowlist` housekeep) |

List parked tasks: `ftse-engineering list-parked`

### Engineering parked backlog clearing

When **8 or more** attention-parked engineering tasks accumulate, `engineering-queue`
pauses new **engineering-agent** dispatch and **parked-hunter-compile**, and sends a
full-queue email (ordered `list-parked` summary).

**Tier-1 auto housekeep** (hourly `recover-queue`, policy
`engineering.queue_recovery`) runs **before** the pause / warning-email evaluation so
self-heal can avert the alert when possible:

| Auto action | When |
|-------------|------|
| Cancel `duplicate_of` merged | Explicit duplicate parks |
| Cancel superseded parked hunters | Ticker already on `main` |
| Cancel mis-scoped allowlist parks | Filings/CH/OCR title + ops/workflow allowlist |
| Cancel `no_diff_cap` parks | When at the attention cap (`auto_cancel_no_diff_cap=at_cap`) |
| Cancel resolved gap-closure parks | Ticker no longer has outstanding *material* gaps |
| Cancel superseded gap-closure parks | Same-ticker sibling already merged |
| Unpark healed `preflight_clash` | Clash checks clean against current in-flight work **and** every PR recorded in `parked_clash_prs` is closed/merged |
| Unpark clash-caused `reburn_loop` (`unpark_healed_clash_reburn`) | `reburn_cause.cause=clash` (every failed run in the waste window was a clash-only preflight failure) **and** the PRs in `reburn_cause.clash_prs` are closed/merged **and** clash checks are clean. Same `auto_unpark_healed_preflight` flag. Never for `mixed` (pytest / ruff / path guard), `unknown` (no recorded preflight entry), or legacy reburns without `reburn_cause` |
| Library stall triage | `recover_engineering_queue` tier-1 housekeep: supersede/resolve cancel, `stall_triage` annotate, optional reburn narrow-reframe, **auto-unpark** cleared `reburn_loop` stalls when dispatch gates allow (`library_stall_task_triage`) |

Remaining `ci_blocked` / stubborn `preflight_clash` / non-clash `reburn_loop` / manual parks
still need human triage.

**Park evidence (what self-heal reads).** When engineering-agent preflight fails,
`engineering-agent.yml` writes the preflight JSON to `/tmp/preflight.json` and
`scripts/gha_commit_engineering_park.sh` passes it to
`ftse-engineering park-task --preflight-json` (run id from `$GITHUB_RUN_ID`). The row then
carries `parked_preflight_checks`, `parked_clash_prs`, `parked_clash_kinds` (current park,
cleared on unpark) and a bounded `preflight_failures` history (survives unpark). When the
traffic PM parks a reburn it matches the failed GitHub runs to that history by run id and
stamps `reburn_cause` (`clash` / `mixed` / `unknown`, `clash_prs`, `failure_checks`).
Before 2026-12-05 the park reason always read `preflight failed` (the reason heredoc read the
JSON from the same stdin as the script), so older parks carry no check names and are never
auto-unparked by this rule.

**Clash failures are not reburn waste.** `detect_engineering_agent_reburn` drops clash-only
preflight failures (matched by run id) from the count and records them as
`clash_failure_count`. They only trip the signal on their own at **2×** the waste threshold,
a backstop in case something keeps reopening a clash-blocked task.

**Quiet observe auto-ack:** when `attention_parked_count=0` and
`queue_clearing.pause_active=false` (after recover-queue), the checklist card
`weekday-engineering-parked-backlog-clear` is **auto_ackable** — board rebuild
records observe-only `ack_observe` (`source=board_auto_quiet_parked_backlog`).
That refreshes the Daily hub fingerprint without `list-parked` work. It does
**not** unpark, cancel, or resume dispatch. Human triage stays required when the
cap-8 pause / warning still fires after self-heal.

Human triage (oldest first) for parks that survive self-heal:

1. `ftse-engineering list-parked`
2. For each task: merge the PR, `ftse-engineering cancel-task --task-id … --reason …` for stale/superseded work, or `ftse-engineering unpark-task --task-id … --reason …` when appropriate
3. Tier-1 trims resolved/superseded/healed parks automatically — do not re-triage those

**Auto-resume:** dispatch restarts when attention-parked count drops **below 7** **and**
**30 minutes** have elapsed since the last clearing action (cancel / merge / unpark).
Brief dips while you are still triaging therefore do not restart the queue mid-session.

Policy keys: `engineering.queue_recovery.max_attention_parked_tasks`,
`resume_attention_parked_below`, `resume_idle_minutes`, plus the
`auto_cancel_*` / `auto_unpark_healed_preflight` / `auto_unpark_cleared_reburn_library_stall`
flags in agent model policy.

### Project traffic controller (stuck PR pause)

When **2 or more** monitored `cursor/*` PRs are CI-red or merge-conflicting,
`ftse-project-traffic` (ops-monitor + weekday `project-traffic.yml`) sets
`traffic_control.pause_active` on `engineering_tasks.json`. That pauses
**engineering-agent** dispatch and **parked-hunter-compile** until stuck PRs clear
and a short idle window elapses.

The same controller also stops **automation waste**: when engineering-agent fails
repeatedly on the same open task with no in-flight PR (Composer reburn), traffic
parks the task (`reburn_loop`) and holds dispatch until the waste signal clears.

The controller comments on stuck PRs and may dispatch
`engineering-conflict-resolve.yml` for `cursor/eng-*` branches. It does **not**
merge. See [`project-traffic.md`](project-traffic.md).

### Stale open PRs (Open PR conflicts with main) {#stale-open-prs}

Engineering preflight (`predict_task_clashes`, used by the post-generation
`ftse-engineering --json preflight`, the hourly clash-aware dispatch when
`ENGINEERING_DISPATCH_MERGE_TREE` is set, and `clash-report`) only blames an open PR
through **merge-tree** when that PR still merges cleanly into `origin/main`. A PR that
itself conflicts with main makes a task-vs-PR merge-tree replay the PR's own main
conflicts, so it used to block **every** task with `merge_tree` and empty
`clash_files`. From 2026-12-03 13:08 to 2026-12-04 07:20 UTC that failed all 11
engineering-agent runs on #1527. The same zero-overlap blame (#1497, #1502, #1511, #1514,
#1520) appears in the failed runs behind the 2026-11-29 → 12-04 reburn parks. Such a PR is now a non-blocking `stale_pr` note in the report
(`clash.stale_prs`; the `clash` check detail says `non-blocking #N stale_pr`). Conflicts
on paths the task itself changed still block. Real task-vs-PR conflicts with a PR that
is clean against main still block, now with the conflicting paths in `clash_files`.

So the stale PR is not silently ignored, daily ops-monitor (`collect_ops_findings` →
`check_stale_open_prs`) raises a warn finding:

| Title | Severity | Category | auto_fixable |
|-------|----------|----------|--------------|
| `Open PR conflicts with main` | warn | engineering | false |

It lists every open PR (human or engineering) whose GitHub `mergeable` is `CONFLICTING`
or `mergeable_state` is `dirty`. The Daily hub maps it to the checklist card
`adhoc-stale-open-pr-rebase`. The PR owner, or a conflict-resolve agent for
`cursor/eng-*` branches, merges main / rebases, or closes the PR. Ops-monitor never
rebases or closes PRs itself.

### Red PRs triage {#red-prs-triage}

Each ops-monitor run that finishes `run_ops_monitor` calls `run_red_prs_triage`
(after project-traffic; also available as `ftse-project-traffic red-prs-triage`).
When the daily **gate skips** the full monitor (already finalized today), the
**`red_prs_triage_catchup` job** still runs `ftse-ops-monitor red-prs-triage-catchup`
and commits `red_prs_triage_snapshot` into `docs/data/ops_status.json`.

Primary **event-driven** triage is **`.github/workflows/red-pr-triage.yml`** (CI
failure on `cursor/*`, plus `repository_dispatch` from ci-pr-autofix). Cron slots
here and on project-traffic remain the **backstop**.

Triage **re-fetches open PRs at triage time** (it does not reuse the ops-monitor
start-of-run PR list). The project-traffic workflow also runs triage with apply
on its weekday schedule; dedupe is per head SHA via PR comments, task heal
evidence, and `docs/data/red_prs_triage.json`.

| Title | Severity | Category | auto_fixable |
|-------|----------|----------|--------------|
| `Red PRs triage` | warn | engineering | true when INITIATE actions ran |

Summary lists red PR count, initiate vs propose lanes, and per-PR why codes.
Detail rows live in `red_prs_triage_snapshot` on the same `ops_status.json` write.
Runbook: [`ci-fix-automation.md`](ci-fix-automation.md#red-prs-triage).

### Engineering PR CI not green {#engineering-pr-ci-not-green}

Daily ops-monitor (`collect_ops_findings` → `check_engineering_pr_ci_not_green`)
raises a finding for each engineering task in `pr_open` whose open GitHub PR head
is **not** CI-green per `ftse-project-traffic pr-green` (any required CI job failed
on the current head SHA; partial pytest shard failures count).

| Title | Severity | Category | auto_fixable |
|-------|----------|----------|--------------|
| `Engineering PR CI not green` | warn (fail when heal closed + ≥24h red on head) | engineering | false |

The summary names the task id, PR number, branch, and failed check names. Remediation
is event-driven (`ci-pr-autofix`, `engineering-hunter-fix` when eligible) plus
weekday `project-traffic.yml` stuck-PR pause. See
[`ci-fix-automation.md`](ci-fix-automation.md#pr-ci-monitoring) and
[`project-traffic.md`](project-traffic.md).

Persisted in committed `docs/data/ops_status.json` on each ops-monitor run that
finalizes findings (plus `traffic_stuck_snapshot` from the embedded project-traffic
pass). Related escalation when fix requests are exhausted:

| Title | Severity | Category | auto_fixable |
|-------|----------|----------|--------------|
| `Engineering PR CI heal exhausted` | fail | engineering | false |

Raised when project-traffic records `max_fix_requests_reached` for a stuck PR or
the fix-request counter on `engineering_tasks.json` → `traffic_control.fix_requests`
hits the policy cap while the PR is still CI-red (`docs/ops/project-traffic.md`).
Email-highlighted on the ops bundle.

### Hunter allowlist URL monitor

Hourly `recover-engineering-queue` re-live-fetches allowlist URLs from hunter tasks
merged in the last 30 days (default market: `euro_depth`). On failure:

1. Apply a known `_IR_ALLOWLIST_URL_CANONICAL` replacement in `filings.py` when the
   replacement URL still live-fetches cleanly
2. Else queue capped post-merge verify rework when the verify chain is not exhausted
3. Else draft a low-priority `hunter_url_repair` engineering task (deduped per ticker+URL)

Manual replay: `ftse-engineering monitor-hunter-urls --json [--dry-run]`

To resume a parked task manually, set status back to `open` in `engineering_tasks.json` or add a fresh task.

See also: [`orchestrator-cron.md`](orchestrator-cron.md), [`analysis-review.md`](analysis-review.md), [`backtest-health.md`](backtest-health.md), [`engineering-sync.md`](engineering-sync.md).
