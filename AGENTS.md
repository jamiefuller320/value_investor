# Agent instructions — FTSE Value Investor

## Project objective

Codenames and jargon: [`docs/glossary.md`](docs/glossary.md).

Ultimate goal: a **self-improving automated global value portfolio**.  
Interim goal: **high-quality prompts / decision packs** for manual verification and trade actions.

**Investment strategy (owner, 2026-11-03):** buy stocks that are cheap on fundamentals, with no sign of declining operating performance and no sector-wide trouble, at short-term lows; let rises run behind a ratcheting profit floor; hold mis-timed entries for recovery up to a fixed wait, or until the thesis breaks (exit amended 2026-11-04). Rules: [`docs/PROJECT_OBJECTIVE.md`](docs/PROJECT_OBJECTIVE.md#investment-strategy-owner-2026-11-03). Phased plan, delegation rules and supervisor checklist: [`docs/ops/strategy-reorientation-plan.md`](docs/ops/strategy-reorientation-plan.md). New work should name the strategy part it serves. **Single track to live (owner, 2026-11-04; siblings 2026-12-15):** `owner-strategy-book-v0` and its promoted successors stay the only route to live capital. Other instruments are feeders or controls, and improvements arrive as sealed versions at a version review, at most one promotion at a time, from the bench or from up to two observe-only sibling books that are never mirrored to the demo account ([sibling books](docs/ops/strategy-sibling-books.md), [plan](docs/ops/strategy-reorientation-plan.md#single-track-to-live-owner-2026-11-04)).

**Functional split (owner, 2026-12-09):** two pillars. **Strategy** decides what to buy and sell and is judged on the strategy book. **Data** has one guiding objective: produce **complete, usable names** for the strategy (every input the book checks is present, correct and decidable on the decision date). Its supporting goals are **speed** (complete names per day) and **quality** (accuracy, and differentiation between similar names). A `declining` or `headwind` verdict is a complete name; `insufficient_data` or a missing bind is a Data shortfall. Data work that adds no complete names, speed or quality is not Data work. Definition, metrics and baseline: [`docs/PROJECT_OBJECTIVE.md`](docs/PROJECT_OBJECTIVE.md#functional-split-strategy-and-data-owner-2026-12-09). Ops-monitor measures this daily with the **complete-names scoreboard** and runs the **Data improvement loop** (up to two concurrent non-overlapping engineering tasks for stalled input gaps, or the ingest schedule, which is a tuned performance variable; P1 serve order; inputs and timing only, never gate rules; owner, 2026-12-21). The cold store is scored as a long-term resource on pack retention and entry miss rate: [`docs/ops/complete-names-scoreboard.md`](docs/ops/complete-names-scoreboard.md).

North-star stages and the “richness before breadth on the live path” rule are in [`docs/PROJECT_OBJECTIVE.md`](docs/PROJECT_OBJECTIVE.md). Pipeline and data-model reference: [`docs/architecture.md`](docs/architecture.md). Keep the live *screener* on FTSE 350 until stage 4; grow other markets via `ftse-library` offline. **Investment capital/decision eligibility** is the research standard (**F9-B**): filing bodies, FCF basis, overlay bind, and a fresh memo. A catalogue buy-tier name (`buy` or `strong_buy`) can join the one strategy book once it reaches that standard. It does not need to be on a Wikipedia constituent list. FTSE membership is not the gate. Offline library growth and the ingest cascade stay separate from that eligibility gate.

## Spend priorities (now)

Both are the Data pillar's serve order: P1 decides which names are completed first, P2 widens the pool of names that can become complete ([guiding objective](docs/PROJECT_OBJECTIVE.md#guiding-objective-complete-usable-names)).
Prefer work that serves these two, in order. Anything else that is still **wanted** goes on the
deferred **queue** with `ftse-defer` (behind P1 → P2 → higher-priority open work) — not started
today, and **not** treated as dropped. Use `ftse-defer status … drop` only for rejected /
indefinite-no items. Vocabulary: [`docs/ops/priority-queue-wording.md`](docs/ops/priority-queue-wording.md).

1. **P1 — Investment-demanded input quality (absolute availability).** Raise filings bodies, FCF basis, overlay bind, and memo recency for names Investment actually uses, in serve order (owner, 2026-11-28): **strategy-book open positions** (the book the demo account mirrors) → **strategy-book signal-day names** (the memo job) → **feeder and control books** (strand A FTSE buy-tier and the assessment-model paper fund, N200 `raw_buy_tier`) → accepted F3 repairs on those sets → **launch-queue head** (next newly sealed strategy needing incremental Data) → waiters. Newly sealed strategies enter a **launch queue** so their Data deepen / threshold / shortlist demand does **not starve** holdings or running units; they wait unless explicitly re-prioritized. Green inventory on the active set is success — do not invent rememo/ingest spray. Honour Investment why-not / repair negotiation when capacity allows; Data still owns gap closure and never alone applies knobs or fills (**F8**). Extra FTSE ingest on a green set, new paper tracks, and live universe expansion are factory, not foundation. Quiet cold-store archive (**L499** / **L594**) is option value below the launch-queue head — not a daytime equal sprint.
2. **P2 — Offline ingest cascade.** Ingest order (owner, 2026-11-28): euro depth first while it needs the fat slot, then seated books, then the Trading 212 catalogue buy tier toward filing parity. A slot moves on when that list is done or a pass improves nothing. Priority-slot width, while `head_needs_fat_slot` is true, is min(unfilled names, host budget left, names that fit in the time left) for that kind, capped by the job ceiling, and the unused part of the old fixed cap is not reserved. It is an ingest-head rule, not a boss over replay, sealed observe, or the shadow judge. A market that reaches the maintenance ingest threshold (`sprint_ingest_complete`: raw parity or leftover thin/IWB parked) still receives **equivalent resource** (FTSE-volume maintenance + epoch-0 `buy_tier_level` + equal-support near-miss / counterfactual archives). Every library slice is admitted (22, owner confirmed 2026-11-28); the list is `docs/data/library/equal_support_status.json` → `admitted`. Watch shared runner capacity (job timeouts, source rate limits, L323) with every slice on maintenance. Do **not** fork shard AI-judgment or `decision-review --apply` until those books have marks. Do **not** add a fourth equal sprint stream that can starve the current head. See [`docs/ops/market-sharded-learning.md`](docs/ops/market-sharded-learning.md#what-enter-learning-means).

See [`docs/ops/data-pillar-priorities.md`](docs/ops/data-pillar-priorities.md), [`docs/ops/market-sharded-learning.md`](docs/ops/market-sharded-learning.md) and [`docs/ops/euro-depth-sprint.md`](docs/ops/euro-depth-sprint.md).

## Dialogue → instrument (working style)

Open question / dialogue is the preferred way to turn loose ideas into system
changes. Keep this loop:

1. **Pin the learning question** before building (what must this prove or
   disprove?).
2. **Prefer one instrument** — often observe-only — over a stack of live tracks.
3. **Freeze markers / capital epoch** explicitly (widest window, documented twin,
   readiness gate). Mid-flight silent rewrites of live books are not OK.
4. **Queue the rest** with `ftse-defer` (behind P1/P2) so chat does not become the backlog.

Also keep:

- **Separate ID, timing, and capital-path questions** — do not collapse them into
  one NAV line or one track.
- **Fixed-stake v0 for new observe / models** — default new Investment observe
  strands to a fixed notional stake per entry (e.g. 100 local-currency units);
  park cash constraints and fund-NAV construction; score fair-cost **episode %**
  (cohort median / sealed metric). Portfolio weights, cash drag, and DCA
  (`100/n`) are later twins — not silent v0 defaults. Does not rewrite live
  strand A or sealed N200. Detail:
  [`docs/ops/fair-cost-primacy.md`](docs/ops/fair-cost-primacy.md#fixed-stake-v0-default-new-observe--models).
- **Twins over edits** for capital-policy experiments (e.g. deposits): new cold
  start / epoch, not toggling the recycling book mid-flight.
- **Do not back-label** prior NAV or marks as evidence for a new dual-path /
  deposit / sleeve design.
- **Readiness before promotion** — thick closed cohorts / stated gates before
  treating an experiment as adoption truth.
- **Not every good idea is a live track** — shadows, archives, and deferred
  entries are first-class outcomes of a good dialogue turn.

### LLM live-path evidence (required)

**Any LLM influence on a live capital or decision path** (sell, hold, rebuy,
size, promote, apply) **must** write durable justifying evidence into the
decision trail (structured reasons + cited inputs). No silent LLM discretion.

- Prefer **algo propose → LLM agree/veto** as an **observe-only shadow** first
  (`llm_agree_veto_shadow` on paper-auto / rebalance log). Do **not** hard-veto
  live fills until disagreement marks justify a cold-start / epoch promotion.
- Missing or stale evidence **fail-closes influence** (no effect) — never invents
  a silent override. Helper: `authorize_live_llm_influence()` in
  `src/value_investor/llm_agree_veto_shadow.py`.
- Canonical ops principle: [`docs/ops/llm-live-path-evidence.md`](docs/ops/llm-live-path-evidence.md).
- Shadow design / promotion gate:
  Project store `docs/llm-sell-agree-veto-shadow.md` (and repo
  [`docs/ops/llm-agree-veto-shadow.md`](docs/ops/llm-agree-veto-shadow.md)).

Spend priorities (P1/P2), clash-aware eng capacity, and “new agent session after
a long multi-topic chat” still apply; this section is about *how* ideas enter
the system, not *what* to work on first.

## Full automation wiring (required)

**Any new component must be fully wired into automation so findings are usable** —
not shipped as CLI / manual-only. Minimal bar (detail:
[`docs/ops/ops-monitor.md`](docs/ops/ops-monitor.md#full-automation-wiring)):

1. **Scheduled trigger** — usually daily ops-monitor `collect_ops_findings` (or a
   named workflow with cron); not “run when someone remembers.”
2. **Persisted finding** — lands in committed `docs/data/ops_status.json` with a
   stable title, severity, and category.
3. **Runbook mention** — named in `docs/ops/ops-monitor.md` (or a sibling
   instrument doc linked from there).
4. **CLI optional** — for ad-hoc drill-down only; never the sole path.

**Lanes:** observe / warn-only → `auto_fixable=False` (email/PM handoff; no
rememo / ingest / eng spray from the finding alone). Auto-fixable →
`auto_fixable=True` plus a safe heal path (or documented supervised draft).
Raw observe-instrument store JSON commits with ops-monitor (**L460**).
Instrument-specific observe-utilization dashboard with freshness + trajectory
is shipped (**L461**).

## Post-run persistent weaknesses & intensive clearance (required)

The Analysis tab **Post-run improvement review** (`docs/data/latest.json` →
`post_run_review`) includes a **Persistent weaknesses** section that rolls up
hundreds of accumulated gap-fill / model suggestions into **themes**. It is **not**
an engineering backlog and must **not** be executed as “fix every bullet.”

**Canonical policy:** [`docs/ops/post-run-improvement-clearance.md`](docs/ops/post-run-improvement-clearance.md)

When a user or task asks to “clear persistent weaknesses,” “intensively fix post-run
findings,” or similar:

1. Read that policy and follow the **three-lane model** (ingest factory → engineering
   queue → narrative refresh).
2. Align work to **P1** (Investment-demanded bind fields: filings/FCF/overlay/memo
   on holdings ∪ active shortlists ∪ F3 repairs) then **P2** (focus ingest sprint).
   Queue the rest with `ftse-defer` (wanted-but-not-now — not drop).
3. Use **existing batching** — ingest-loop + gap-closure pins, `so-what --apply`,
   compile-cap drain, narrow eng splits, clash-aware max **2** agents — never a
   parallel “clearance queue” or one PR per ticker for shared scoring gaps.
4. After merges with **idle queue**, refresh narrative via
   [`docs/ops/accelerated-review-cycle.md`](docs/ops/accelerated-review-cycle.md)
   (`email_only`) when plan lines still match merged tasks.

Automation runs **`ftse-engineering run-post-run-clearance --apply`** after each new
post-run review (Sunday email bundle and analysis-review follow-up). See
`docs/data/post_run_clearance.json` → `last_run`.

**Do not** widen rememo for thin memos without new filing bodies (system_gaps remedy:
ingest then body-lag rememo). Off-buy-tier zero-filing memos stay parked (**N138**)
until the revisit trigger there.

## Queued / later ideas (required)

When you give advice that is **wanted but not for now** or **potentially useful later**
(deferred features, premature ideas, “revisit when…”, out-of-scope enhancements), **append
it to the deferred-ideas store before ending the turn**. That is a **queue behind P1 → P2
→ higher-priority work**, not a drop. Say “queued,” not “parked,” in triage briefs.
Reserve `drop` for rejected / indefinite no. (Engineering `status=parked` is a different
word — attention-blocked eng tasks; see [`docs/ops/priority-queue-wording.md`](docs/ops/priority-queue-wording.md).)

```bash
ftse-defer add \
  --category later|not_now|security|both \
  --title "Short title" \
  --summary "One or two sentences" \
  --revisit-when "Concrete trigger for revisiting" \
  --section learning|universe|research|ops|not_now|security \
  --tags "comma,separated" \
  --source "https://cursor.com/agents/<bcId> or conversation topic"
```

Rules:

1. Call `ftse-defer add` for each distinct queued idea (the CLI dedupes by title).
2. Prefer `--category not_now` when capacity/gates say do not start yet (still wanted);
   `--category later` for future enhancements; `ftse-defer status <ID> drop --note "…"` only
   when rejected or indefinite no.
3. Always regenerate is automatic on `add`; use `ftse-defer render` only if you edited `docs/deferred-ideas.json` by hand.
4. Do **not** hand-edit `docs/deferred-review.md` — it is generated from `docs/deferred-ideas.json`.
5. If several ideas appear in one answer, add each separately.
6. On a merge conflict in `docs/deferred-ideas.json` / `docs/deferred-review.md` or a failing CI `ftse-defer check-ids`, run `ftse-defer rebase-ids --base origin/main --apply` after `git merge origin/main` — never hand-renumber IDs (main's numbering wins; references in your added lines follow). See [`docs/ops/project-traffic.md`](docs/ops/project-traffic.md).
7. When the revisit trigger is a committed number, flag or date (a scoreboard verdict, a metric threshold, a plan stage, a calendar date), also pass `--trigger '<json>'` (or `ftse-defer set-trigger <ID>` later) so ops-monitor flags it when met. Name active books (primary/control/twins), never frozen ones. See [`docs/ops/deferred-triggers.md`](docs/ops/deferred-triggers.md).

For thoughts **not ready** for a full defer entry (no clear revisit trigger yet), use a scratch fragment:

```bash
ftse-defer fragment --text "Half-formed observation" --tags "comma,separated" --source "…"
```

Monthly `ftse-horizon-scan` clusters open fragments and may suggest PROMOTE/DROP — see [`docs/ops/horizon-scan.md`](docs/ops/horizon-scan.md).

Human-readable review page: [`docs/deferred-review.md`](docs/deferred-review.md).

Prefer `ftse-defer list` (and `add` / `fragment`) over reading `docs/deferred-ideas.json` or `docs/deferred-review.md` during unrelated work. Open those files only when the task is about the deferred store itself.

## Codebase inspection (token efficiency)

Bulk artifacts under `docs/data/` dominate token spend when agents Grep the whole tree. Defaults:

1. **Do not** run repo-wide Grep / Glob / explore over:
   - `docs/data/library/`
   - `docs/data/research/`
   - `docs/data/charts/`
   - `docs/data/archive/`
   - `docs/data/history/`
   - `docs/data/research_director_worker/`
   - `docs/data/paper_automation/`
   - `docs/data/latest.json`
2. Scope searches to `src/`, `tests/`, `.github/`, `docs/ops/`, or other code/docs paths.
3. When an ops task needs state, **Read a named file** (e.g. `docs/data/engineering_tasks.json`, `docs/data/automation.json`, `docs/data/ops_status.json`) — do not discover it via unbounded Grep under `docs/data/`.
4. Search bulk dirs only when the user or task explicitly requires that artifact.

Indexing: those bulk paths are listed in [`.cursorindexingignore`](.cursorindexingignore) so they stay out of default codebase search while remaining readable via Read / Shell when named. Do **not** put them in `.cursorignore` (that would block Agent Read / `@`).

Prefer a **new agent session** for a new major workstream after a long multi-topic chat (roughly 20–30 user turns), so context tax does not compound across unrelated PRs.

## Git push (agents)

Before every `git push`, run `bash scripts/agent_push_prep.sh --fetch` (merge `origin/main`, bot JSON takes main on conflict, `ftse-defer rebase-ids`, scoped ruff) or install `scripts/install_agent_git_hooks.sh` for ruff-only local hooks.

## PR CI green (required)

Never tell a human or coordinator that a PR is **green**, **ready for review**, or **all checks pass** unless
`ftse-project-traffic pr-green` returned exit code `0` for the PR's **current head**. Quote the command's
one-line verdict verbatim in your status (e.g. `GREEN abc123… 12/12`). Do not use `gh pr checks`, local
pytest, or a single workflow as a substitute.

```bash
ftse-project-traffic pr-green --pr <N> --wait
```

Exit codes: `0` green, `1` failing check on head, `2` pending/timeout (including an empty check set).

When you previously reported green and a later `pr-green` shows failure or a newer head, record it:

```bash
ftse-project-traffic record-fix --pr <N> --kind ci_check \
  --reason "misreported_green" --failed-checks "…" \
  --notes "claimed green before pr-green confirmed head"
```

## PR fix occasion log (required)

When a human asks you to **fix failing PR checks** or a **blocked merge**, record the
occasion (with failure reason) before or while fixing:

```bash
ftse-project-traffic record-fix --pr <N> --kind ci_check|merge_conflict \
  --reason "<short failure reason>" [--failed-checks "CI / test,…"] [--notes "…"]
```

Traffic controller comments also append automatically. Review aggregates with
`ftse-project-traffic common-issues`. See [`docs/ops/project-traffic.md`](docs/ops/project-traffic.md#pr-fix-occasion-log).

## Human tasks checklist (required)

When you add or change a **manual** ops step (review gate, promotion checklist,
cadence item), update **both**:

- [`docs/human_tasks_checklist.json`](docs/human_tasks_checklist.json) — dashboard UI source
- [`docs/ops/human-tasks-checklist.md`](docs/ops/human-tasks-checklist.md) — human runbook

Run `pytest tests/test_human_tasks_checklist.py` after edits. See
[`.cursor/rules/human-tasks-checklist.mdc`](.cursor/rules/human-tasks-checklist.mdc).
