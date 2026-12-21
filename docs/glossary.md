# Project glossary (plain English)

This page explains internal codes and jargon used in [`AGENTS.md`](../AGENTS.md) and [`PROJECT_OBJECTIVE.md`](PROJECT_OBJECTIVE.md) so you can read the project brief without memorizing shorthand. It is **maintained by hand** — when a new code or coined term appears in those two files, add a row here (or move it to **Unresolved** until a canonical definition exists in the repo).

| Term | Plain meaning | Where defined |
|------|---------------|---------------|
| auto-advance | Spare parallel ingest streams automatically start the next queued market when the current spare graduates ingest threshold. | [`ops/market-sharded-learning.md`](ops/market-sharded-learning.md) |
| auto_fixable | Ops-monitor finding flag: automation may run a safe heal path; when false, the finding is observe or email handoff only. | [`ops/ops-monitor.md`](ops/ops-monitor.md) |
| body-lag rememo | Regenerate research memos after new filing bodies land, not before ingest improves source text. | [`AGENTS.md`](../AGENTS.md) |
| buy tier | Screen labels `buy` and `strong_buy` that mark the value set a name must sit in for strategy eligibility. | [`PROJECT_OBJECTIVE.md`](PROJECT_OBJECTIVE.md) |
| buy_tier_level | Frozen paper book that holds the current raw buy-tier universe for lifecycle learning and diagnostics. | [`ops/buy-tier-cohort-labs.md`](ops/buy-tier-cohort-labs.md) |
| capital epoch | A frozen window of capital markers and books; policy experiments start a new epoch instead of rewriting live books mid-flight. | [`AGENTS.md`](../AGENTS.md) |
| challenger bench | Up to four sealed exit or stock-filter variants scored on the same strategy-book entries as the primary; one that clears its pre-registered bar can be promoted into a new registration at a version review. | [`strategy-book-registration.md`](ops/strategy-book-registration.md#8-scoring) |
| checkpoint ladder | Strategy-book exit: after a close at +10% (launch), a profit floor ratchets up behind each checkpoint (+5% at +10%, +10% at +15%, and so on); a close at or below the floor sells. | [`strategy-book-registration.md`](ops/strategy-book-registration.md#4-exit) |
| clash-aware | Engineering capacity rule limiting parallel agent work so concurrent changes do not collide. | [`AGENTS.md`](../AGENTS.md) |
| cold-start | A new sealed book or observe registration that starts fresh history without back-labeling prior marks. | [`AGENTS.md`](../AGENTS.md) |
| cold store | The universe filing archive: a quiet nightly lane that collects filings for every admitted name so names rotating into the buy tier arrive with bodies held. Packs are kept in S3 between runs. Scored on pack retention and entry miss rate. | [`ops/universe-filing-archive-pack.md`](ops/universe-filing-archive-pack.md) |
| collect_ops_findings | Daily ops-monitor step that gathers health checks and persists them for the dashboard and email. | [`ops/ops-monitor.md`](ops/ops-monitor.md) |
| complete name | A name in scope (buy tier on the FTSE or a graduated library screen, or an open strategy-book position) with every input the strategy book checks usable on the day: screen row, decidable decline and sector verdicts, current chart, filing bodies, FCF basis and research overlay. The memo is delivered on demand at the fill. The Data pillar's guiding objective. | [`PROJECT_OBJECTIVE.md`](PROJECT_OBJECTIVE.md#what-counts-as-a-complete-name) |
| complete names per day | Data-pillar speed metric: in-scope names that became complete that day, reported beside names that stopped being complete, the total complete, and median days to complete. | [`PROJECT_OBJECTIVE.md`](PROJECT_OBJECTIVE.md#supporting-goals-speed-and-quality) |
| complete-names scoreboard | Daily ops-monitor instrument that counts complete names, speed, input gaps, memo delivery, differentiation and accuracy signals, the ingest schedule and cold-store retention; store `docs/data/complete_names.json`. | [`ops/complete-names-scoreboard.md`](ops/complete-names-scoreboard.md) |
| compile-cap drain | Batched engineering workflow to clear compile-capacity backlog without one ticket per ticker. | [`ops/post-run-improvement-clearance.md`](ops/post-run-improvement-clearance.md) |
| counterfactual archives | Stored what-if outcomes for names near buy thresholds, kept for learning without changing live fills. | [`ops/market-sharded-learning.md`](ops/market-sharded-learning.md) |
| Data pillar | The half of the project that produces complete, usable names for the strategy, judged on complete names, speed and quality; it does not decide what to buy. | [`PROJECT_OBJECTIVE.md`](PROJECT_OBJECTIVE.md#data-pillar) |
| Data improvement loop | Ops-monitor step that queues up to two concurrent engineering tasks (non-overlapping code paths; owner 2026-12-21) for the top-ranked input gaps or ingest-schedule targets that have stalled for 7 days, measures each slot 7 days after its task closes, retries once per gap, then escalates to the owner. Inputs only, never gate rules. | [`ops/complete-names-scoreboard.md`](ops/complete-names-scoreboard.md#the-improvement-loop) |
| decision pack | Structured human-facing bundle: signal, thesis, levels, size, and risks for verify-before-trade. | [`PROJECT_OBJECTIVE.md`](PROJECT_OBJECTIVE.md) |
| decision-review --apply | Command that applies reviewed knob changes to eligible paper books after decision-review learning. | [`ops/market-sharded-learning.md`](ops/market-sharded-learning.md) |
| deferred queue | Wanted-later ideas stored with `ftse-defer`; they wait behind P1 and P2, and are not dropped unless explicitly rejected. | [`ops/priority-queue-wording.md`](ops/priority-queue-wording.md) |
| differentiation | Data-pillar quality goal: inputs detailed enough to tell similar names apart (own filings over screen fallbacks, own-market sector over regional pool, interim periods over annual only). | [`PROJECT_OBJECTIVE.md`](PROJECT_OBJECTIVE.md#supporting-goals-speed-and-quality) |
| early marks | Report-only snapshot of a strategy-book or memo-free-shadow episode at 10 and 20 sessions after the fill: return, drawdown, progress to the +10% launch, and whether the 6-month channel changed direction. | [`ops/strategy-book-memo-free-shadow.md`](ops/strategy-book-memo-free-shadow.md) |
| epoch-0 | First admitted learning package for a market: frozen buy-tier-level book, weekday marks, near-miss watch, and equal-support timing. | [`ops/market-sharded-learning.md`](ops/market-sharded-learning.md) |
| equal-support | After L322 admission, each admitted market gets the same weekday data path: epoch-0 marks, near-miss watch, rememo caps, and maintenance volume. | [`ops/market-sharded-learning.md`](ops/market-sharded-learning.md) |
| euro_depth | Depth-first EU pilot index slice (STOXX 50 plus periphery) used as offline focus for filings and learning. | [`ops/market-sharded-learning.md`](ops/market-sharded-learning.md) |
| episode | One round-trip trade scored at fixed stake after fair costs; floor exits, fail-to-launch sales and thesis breaks are scored separately. | [`PROJECT_OBJECTIVE.md`](PROJECT_OBJECTIVE.md) |
| fair-cost episode % | Primary success metric: cohort median return per episode after fair trading-cost assumptions, not gross or fund NAV. | [`ops/fair-cost-primacy.md`](ops/fair-cost-primacy.md) |
| F3 | Accepted Investment repair priorities on holdings and running sealed units; Data accepts or defers them within P1 capacity. | [`ops/data-pillar-priorities.md`](ops/data-pillar-priorities.md) |
| F8 | Fail-closed governance: green inventory, repair schedules, or observe metrics alone never apply knobs, fills, or live promotion. | [`ops/data-pillar-priorities.md`](ops/data-pillar-priorities.md) |
| F9-B | Named-stock capital eligibility: filing body, FCF basis, overlay bind, memo freshness, plus market ingest gates when opening a book—not index membership. | [`AGENTS.md`](../AGENTS.md) |
| fail to launch | Strategy-book exit for a trade that has not closed at +10% within 63 sessions of the fill: sold at the next close whatever the price, to release its capital. | [`strategy-book-registration.md`](ops/strategy-book-registration.md#4-exit) |
| filing_ready | Market-level gate that filing coverage and trajectory are sufficient before treating shard learning as parity-ready. | [`ops/market-sharded-learning.md`](ops/market-sharded-learning.md) |
| filings body | Extracted text from regulatory filings stored for research and bind checks, not just filing metadata counts. | [`ops/data-pillar-priorities.md`](ops/data-pillar-priorities.md) |
| fixed-stake v0 | Default for new observe models: fixed notional per entry, no fund NAV or cash constraints on day one. | [`ops/fair-cost-primacy.md`](ops/fair-cost-primacy.md) |
| FCF basis | Bound free-cash-flow accounting basis on a name so overlays and decisions use consistent cash-flow definitions. | [`ops/data-pillar-priorities.md`](ops/data-pillar-priorities.md) |
| ftse-defer | CLI that appends queued deferred ideas and regenerates the human review page without hand-editing JSON. | [`AGENTS.md`](../AGENTS.md) |
| ftse-decision-review | Learning loop that reviews automated paper trades for excess after costs and proposes small knob changes. | [`PROJECT_OBJECTIVE.md`](PROJECT_OBJECTIVE.md) |
| ftse-library | Offline CLI for growing market libraries, screen-lite, research ladder, ingest, and shard learning workflows. | [`ops/data-library-runbook.md`](ops/data-library-runbook.md) |
| FTSE 350 | Live UK screener universe kept until stage 4; separate from offline multi-market library growth. | [`PROJECT_OBJECTIVE.md`](PROJECT_OBJECTIVE.md) |
| gate-rejected shadow | Report-only record of entries the operating-decline or sector-headwind gate refused, scored as if bought, so the gates themselves are tested. | [`strategy-book-registration.md`](ops/strategy-book-registration.md#8-scoring) |
| graduated market | A library market that has reached its ingest threshold (`is_graduated` / `sprint_ingest_complete` in `market_status.json`); its names may enter the strategy book if they pass F9-B. | [`ops/strategy-book-registration.md`](ops/strategy-book-registration.md) |
| green inventory | All required bind fields satisfied on the active Investment-demanded name set; success means maintain, not spray rememo or ingest. | [`AGENTS.md`](../AGENTS.md) |
| head_needs_fat_slot | Boolean ingest-head flag: while true, the cascade head keeps host priority and sized deepen width until parity or exhaustion. | [`ops/market-sharded-learning.md`](ops/market-sharded-learning.md) |
| idle queue | Engineering task queue with no active work; triggers accelerated narrative refresh after merges. | [`AGENTS.md`](../AGENTS.md) |
| ingest cascade | P2 policy that serializes library filing sprint and maintenance across markets with one priority head and spare streams. | [`ops/market-sharded-learning.md`](ops/market-sharded-learning.md) |
| ingest schedule | When, how often and how wide each ingest lane runs. A Data performance variable: scored on runner hours, lost runs and late scheduled starts, and refined by the Data improvement loop within the P2 rules. | [`PROJECT_OBJECTIVE.md`](PROJECT_OBJECTIVE.md#machinery-variables-ingest-schedule-and-cold-store) |
| IWB | Indexed-without-body filing gap class; leftover thin or IWB names can be parked so sprint ingest can complete. | [`ops/market-sharded-learning.md`](ops/market-sharded-learning.md) |
| L1 | Deferred idea: decision-review learning on the automated paper book after costs. | [`deferred-review.md`](deferred-review.md) |
| L2 | Deferred idea: evolutionary genomes for stage 2 self-improvement with cost-aware fitness. | [`deferred-review.md`](deferred-review.md) |
| L3 | Deferred idea: wire advisory trade plans into the simulator instead of conviction-only fills. | [`deferred-review.md`](deferred-review.md) |
| L5 | Deferred idea: move trade-plan magic numbers into configuration for tuning. | [`deferred-review.md`](deferred-review.md) |
| L9 | Deferred idea: use Yahoo volume and ATR for technical signals instead of heavier scrapes. | [`deferred-review.md`](deferred-review.md) |
| L11 | Deferred idea: deeper UK-primary fundamentals from paid or official feeds beyond Yahoo gaps. | [`deferred-review.md`](deferred-review.md) |
| L21 | Deferred idea: external cron driving workflow dispatch with in-repo skip guards. | [`deferred-review.md`](deferred-review.md) |
| L24 | Deferred idea: run pytest on pull requests for CI hygiene. | [`deferred-review.md`](deferred-review.md) |
| L27 | Deferred idea: standard verify-before-trade decision packs for stage 2 manual excellence. | [`deferred-review.md`](deferred-review.md) |
| L28 | Deferred idea: multi-currency NAV and FX policy for global paper books. | [`deferred-review.md`](deferred-review.md) |
| L29 | Deferred idea: offline screen-lite archives for library markets (Layer B richness). | [`deferred-review.md`](deferred-review.md) |
| L30 | Deferred idea: selective budget research on library strong-buy candidates (Layer C). | [`deferred-review.md`](deferred-review.md) |
| L33 | Deferred idea: prioritize maintenance refresh by screen signal strength on graduated libraries. | [`deferred-review.md`](deferred-review.md) |
| L44 | Deferred idea: trailing stop sim track with entry-floor hard floor in technical sim. | [`deferred-review.md`](deferred-review.md) |
| L322 | Deferred idea: admit a market to equal learning resource when sprint ingest completes (raw parity or parked leftovers). | [`deferred-review.md`](deferred-review.md) |
| L323 | Deferred idea: split or stagger maintenance ingest across admitted markets inside one long job. | [`deferred-review.md`](deferred-review.md) |
| L460 | Deferred idea: commit observe-instrument JSON stores from ops-monitor in automation. | [`deferred-review.md`](deferred-review.md) |
| L461 | Deferred idea: dashboard panel for observe-utilization warnings with freshness and trajectory. | [`deferred-review.md`](deferred-review.md) |
| L499 | Deferred idea: quiet universe-wide filing cold-store archive lane for optional depth without starving P1. | [`deferred-review.md`](deferred-review.md) |
| L594 | Deferred idea: cold-store option value when multiple strands need different buy-tier shortlists from shared storage. | [`deferred-review.md`](deferred-review.md) |
| late signal | A strategy-book signal the forward job first saw after the next session had already closed; it is not filled, so every forward fill is one that could have been placed. | [`strategy-book-registration.md`](ops/strategy-book-registration.md#3-entry-rule) |
| launch queue | Ordered wait list for newly sealed strategies so their Data work does not starve holdings or running units. | [`ops/data-pillar-priorities.md`](ops/data-pillar-priorities.md) |
| live (word) | Pin the sense. **Live screen**: the FTSE 350 screener. **Paper book**: a simulated fund (strand A, matched-30); older docs sometimes call these "live". **Forward** (`forward_live`): the strategy book scoring new sessions. **Demo account**: Trading 212 practice account mirroring the strategy book. **Live capital**: real money, only via plan step 5.5. | [`ops/strategy-reorientation-plan.md`](ops/strategy-reorientation-plan.md) |
| Layer A | Offline library fundamentals layer: constituents, metrics, manifests, and point-in-time snapshots. | [`PROJECT_OBJECTIVE.md`](PROJECT_OBJECTIVE.md) |
| Layer B | Offline screen-lite layer: dated model scores and signal history for library markets. | [`PROJECT_OBJECTIVE.md`](PROJECT_OBJECTIVE.md) |
| Layer C | Selective research memos on top buy names with tight caps. | [`PROJECT_OBJECTIVE.md`](PROJECT_OBJECTIVE.md) |
| llm_agree_veto_shadow | Observe-only pattern where an LLM agrees or vetoes algo proposals before any live hard veto. | [`ops/llm-agree-veto-shadow.md`](ops/llm-agree-veto-shadow.md) |
| maintenance ingest threshold | Same completion bar as sprint ingest complete: raw filing parity or exhausted parked thin and IWB leftovers. | [`AGENTS.md`](../AGENTS.md) |
| market_queue | Committed ordered list of index slices progressing through ingest cascade and epoch-0 admission. | [`ops/market-sharded-learning.md`](ops/market-sharded-learning.md) |
| matched excess | A strategy-book episode's return minus holding an equal-weight basket of the same market's buy tier over the same dates; its median must be above zero, as well as the episode median, for the book to pass. | [`strategy-book-registration.md`](ops/strategy-book-registration.md#1-learning-question) |
| mature episode | A strategy-book episode whose fill is at least 63 sessions old, so it has either closed or launched; only mature episodes count for the decision median and the thickness gate. | [`strategy-book-registration.md`](ops/strategy-book-registration.md#8-scoring) |
| memo freshness | Research memo recency bind field so decisions do not rely on stale write-ups. | [`ops/data-pillar-priorities.md`](ops/data-pillar-priorities.md) |
| memo-free forward shadow | Report-only strategy-book component that scores the sealed primary entry and exit without the memo and the other F9-B binds as hard filters, and labels which binds each episode would have failed. It does not open book episodes. | [`ops/strategy-book-memo-free-shadow.md`](ops/strategy-book-memo-free-shadow.md) |
| memo Call63 scoring | Observe-only sealed instrument (`memo-call-v0`) that scores strategy-book candidates' `research_call_63` against matched excess at 20 and 63 sessions after the fill. Report-only; `influences_live` is false. | [`ops/strategy-book-memo-calls.md`](ops/strategy-book-memo-calls.md) |
| N1 | Queued idea: widen the stock universe first (AIM, Europe, worldwide); held back because data quality, not universe size, is the bottleneck. | [`deferred-review.md`](deferred-review.md) |
| N2 | Deferred idea: evolutionary parallel sims deferred because sparse history overfits before costs. | [`deferred-review.md`](deferred-review.md) |
| N138 | Deferred idea: park off-buy-tier zero-filing memos until a explicit revisit trigger fires. | [`deferred-review.md`](deferred-review.md) |
| N200 | Sealed observe strand B: plain-value identity with technical entry and exit timing brackets on archive history. | [`ops/n200-tech-timing-observe.md`](ops/n200-tech-timing-observe.md) |
| near-miss | Names near buy thresholds tracked on observe-only watch for counterfactual learning without live entries. | [`ops/market-sharded-learning.md`](ops/market-sharded-learning.md) |
| observe-only | Instrument or track that accumulates evidence and dashboards but does not move live capital or apply knobs by itself. | [`AGENTS.md`](../AGENTS.md) |
| ops-monitor | Daily automation that runs health checks, persists findings, and optionally applies safe fixes. | [`ops/ops-monitor.md`](ops/ops-monitor.md) |
| overlay bind | Research overlay present and applied so adjusted signals and accumulate paths are consistent on a name. | [`ops/data-pillar-priorities.md`](ops/data-pillar-priorities.md) |
| P1 | First spend priority: absolute availability of bind fields on Investment-demanded names in fixed serve order. | [`ops/data-pillar-priorities.md`](ops/data-pillar-priorities.md) |
| P2 | Second spend priority: offline ingest cascade depth before widening live screen or equal sprint streams. | [`ops/data-pillar-priorities.md`](ops/data-pillar-priorities.md) |
| paper-auto | Weekday automation that runs paper-fund rebalance and related live learning paths on FTSE. | [`PROJECT_OBJECTIVE.md`](PROJECT_OBJECTIVE.md) |
| Persistent weaknesses | Post-run analysis section rolling gap themes; not an automatic fix-everything engineering backlog. | [`ops/post-run-improvement-clearance.md`](ops/post-run-improvement-clearance.md) |
| PIT | Point-in-time constituent and fundamentals snapshots with dated history for unbiased backtests. | [`PROJECT_OBJECTIVE.md`](PROJECT_OBJECTIVE.md) |
| point-in-time history | Historical records stamped as known on each date so later data cannot leak into past decisions. | [`PROJECT_OBJECTIVE.md`](PROJECT_OBJECTIVE.md) |
| raw_buy_tier | Buy-tier membership from the screen without timing or overlay filters applied. | [`ops/n200-tech-timing-observe.md`](ops/n200-tech-timing-observe.md) |
| raw-price ledger | Strategy-book demo record of broker fills at raw prices, dividends as cash on the pay date, and splits or other corporate actions as events, kept apart from the book's adjusted-close scores. | [`ops/strategy-book-demo-mirror.md`](ops/strategy-book-demo-mirror.md) |
| readiness gate | Explicit thickness or volume bar that must clear before promoting an experiment to adoption truth. | [`AGENTS.md`](../AGENTS.md) |
| recovery hold | Strategy rule: a position bought too early is held for recovery, not sold on a price drop, until it launches, reaches the fail-to-launch wait, or the thesis breaks. In the strategy book the label marks an 8% drop before launch. | [`PROJECT_OBJECTIVE.md`](PROJECT_OBJECTIVE.md) |
| rememo | Scheduled refresh of existing research memos under caps, distinct from first-time research on new names. | [`ops/structured-verdict-slim.md`](ops/structured-verdict-slim.md) |
| richness before breadth | Live screener stays narrow and high quality while other markets grow offline in the library first. | [`PROJECT_OBJECTIVE.md`](PROJECT_OBJECTIVE.md) |
| screen-lite | Offline quant screen and archived signals for library markets without changing the live FTSE screener. | [`PROJECT_OBJECTIVE.md`](PROJECT_OBJECTIVE.md) |
| selection board | Strategy-book report ranking entries into fifths by each snapshot feature (dip depth, volatility, valuation, quality) and showing launch rate and return per fifth, with week-clustered standard errors. | [`strategy-book-registration.md`](ops/strategy-book-registration.md#8-scoring) |
| sealed unit | Running sealed strategy with its own registration and data SLA, such as strand A buy-tier or N200 observe. | [`AGENTS.md`](../AGENTS.md) |
| shadow judge | Observe-only evaluation path that must not override replay, sealed observe, or ingest-head priority rules. | [`AGENTS.md`](../AGENTS.md) |
| sibling book | A sealed observe-only book beside the strategy book. At most two run at once. It differs from the current primary in exactly one respect (the universe, or one entry rule), uses the same scoring, and is never a route to live capital or mirrored to the demo account. | [`ops/strategy-sibling-books.md`](ops/strategy-sibling-books.md) |
| single track to live | Owner decision (2026-11-04; siblings 2026-12-15): `owner-strategy-book-v0` and its promoted successors are the only route to live capital. Other instruments are feeders or controls. Up to two sealed sibling books may run beside the primary, observe-only. | [`ops/strategy-reorientation-plan.md`](ops/strategy-reorientation-plan.md) |
| so-what --apply | Gap-closure workflow that turns analysis themes into pinned ingest or promotion actions when appropriate. | [`ops/so-what-gap-closure.md`](ops/so-what-gap-closure.md) |
| sprint_ingest_complete | Ingest head finished: raw parity on filing counts or thin and IWB leftovers parked with a usable set remaining. | [`ops/market-sharded-learning.md`](ops/market-sharded-learning.md) |
| strategy book | The cold-start observe book that runs the owner's seven-part strategy (`owner-strategy-book-v0` and later versions). | [`ops/strategy-book-registration.md`](ops/strategy-book-registration.md) |
| strategy-book review | Observe-only read of each closed strategy-book episode: what happened, which cause the outcome points to, and which of the five levers would have helped. Evidence for the version review. It does not change the book. | [`ops/strategy-book-reviews.md`](ops/strategy-book-reviews.md) |
| strategy book demo mirror | Observe-only copy of the strategy book's primary orders onto a Trading 212 practice account, so measured slippage can be compared with the book's assumed close fills. | [`ops/strategy-book-demo-mirror.md`](ops/strategy-book-demo-mirror.md) |
| strategy book FX rates | Observe-only daily USD closes for CHF, SEK, HKD and SGD, so the sterling and drawdown proof bars are not stuck when an episode is in one of those currencies. Does not change the fair-cost formula. | [`ops/strategy-book-proof.md`](ops/strategy-book-proof.md#where-the-rates-come-from) |
| strategy book proof board | Observe-only score of the seven step 3.2 bars on the strategy book's forward episodes. Meeting every bar lets the owner consider step 5.5 and does not open live capital. | [`ops/strategy-book-proof.md`](ops/strategy-book-proof.md) |
| Strategy pillar | The half of the project that decides what to buy and sell on complete names, judged on the strategy book; it does not fix inputs. | [`PROJECT_OBJECTIVE.md`](PROJECT_OBJECTIVE.md#strategy-pillar) |
| strand A | The FTSE paper-trading feeder and control books: the buy-tier-level book and the matched assessment books. No real money is invested, and it is not a route to live capital. | [`ops/primary-learning-track.md`](ops/primary-learning-track.md) |
| strong_buy | Strongest screen buy signal within the value set alongside ordinary `buy`. | [`PROJECT_OBJECTIVE.md`](PROJECT_OBJECTIVE.md) |
| thesis break | The reason for owning a name has failed: operating decline, a sector headwind, a screen `avoid` signal, or a research `pass`. Ends any strategy-book position. | [`PROJECT_OBJECTIVE.md`](PROJECT_OBJECTIVE.md) |
| three-lane model | Post-run clearance policy: ingest factory lane, engineering queue lane, and narrative refresh lane. | [`ops/post-run-improvement-clearance.md`](ops/post-run-improvement-clearance.md) |
| twin | Parallel book or metric path with frozen registration used to compare policy without editing the live book. | [`AGENTS.md`](../AGENTS.md) |
| UK point-in-time replay | Plan step 3.3: an observe-only replay of the frozen strategy book on a survivorship-free LSE tape (and XETRA and Paris when that fetch finishes), with one holdout reveal. It does not open live capital. | [`ops/strategy-book-uk-replay-design.md`](ops/strategy-book-uk-replay-design.md) |
| US point-in-time rehearsal | Plan step 2.5: a one-off replay of the frozen strategy book on licensed US point-in-time data from 2000, with a holdout revealed once; report-only. | [`strategy-book-registration.md`](ops/strategy-book-registration.md#c-us-point-in-time-rehearsal--report-only) |
| version review | The point where at most one sealed promotion is chosen, a bench challenger or a sibling that has cleared its overlap bar. It happens at the strategy book's thickness gate, or earlier when a sibling has reached its own gate and cleared that bar, and otherwise at most every 26 weeks. | [`ops/strategy-sibling-books.md`](ops/strategy-sibling-books.md#version-review) |
| waiters | Sealed strategies in the launch queue not yet at the head for incremental Data deepen work. | [`ops/data-pillar-priorities.md`](ops/data-pillar-priorities.md) |
| weekly_ops | Orchestrator research spend pool cap for Sunday bundle and ladder selective research. | [`ops/data-library-runbook.md`](ops/data-library-runbook.md#research-model--spend-pools) |

## Unresolved

Terms referenced in the owner brief list or sibling docs but **not** defined in-repo in a way that satisfies this glossary’s one-sentence bar, or not used in the two source files:

| Term | Notes |
|------|-------|
| — | None open. |
