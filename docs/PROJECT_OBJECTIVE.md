# Project objective & development path

Codenames and jargon: [`glossary.md`](glossary.md).

## Ultimate goal

Build a **self-improving automated global value stock portfolio**.

## Realistic interim goal

Ship **high-quality, accurate prompts and decision packs** that support **manual verification and trade actions** — research memos, trade plans, surveillance alerts, and paper-fund decision narratives a human can trust before capital is committed.

Pipeline stages, canonical stores, and publish projections: [`docs/architecture.md`](architecture.md).

---

## Functional split: Strategy and Data (owner, 2026-12-09)

The project has two pillars with separate jobs. Strategy decides what to buy
and sell. Data supplies the names it decides on. Each pillar is judged on its
own objective, and neither does the other's job.

| | Strategy pillar | Data pillar |
|---|---|---|
| Guiding objective | Make money on the [investment strategy](#investment-strategy-owner-2026-11-03): a positive fair-cost return on the strategy book, improved by sealed versions | Produce [complete, usable names](#what-counts-as-a-complete-name) for the strategy to decide on |
| Supporting goals | Proof bars, matched excess over the buy tier, version reviews | **Speed**: complete names per day. **Quality**: accuracy, and differentiation between similar names |
| Owns | The rules (parts 1–7), the strategy book, feeder and control books, verdict thresholds, entries and exits | Prices, screens, filings, fundamentals, decline and sector inputs, research overlay, memos, and the ingest that supplies them |
| Does not own | Fixing or back-filling inputs | Whether a name is cheap, declining or worth buying; applying knobs or fills (**F8**) |

**The handoff.** Data delivers each name with every input the strategy needs,
correct and dated on or before the decision date. Strategy reads those inputs
and decides. A name whose verdict is `declining` or `headwind` is a complete
name: Data did its job and Strategy said no. A name the strategy cannot decide
on (`insufficient_data`, a missing bind, a stale chart) is a Data shortfall,
and the strategy fails closed on it. When Strategy needs something new (a new
input, finer detail, a repair on a held name), it asks through the F3 repair
list or the launch queue ([data-pillar priorities](ops/data-pillar-priorities.md)).

---

## Strategy pillar

The strategy book is the single track to live capital. Up to two sealed
sibling books may run beside it. They are observe-only, and live capital still
goes only through the primary
([sibling books](ops/strategy-sibling-books.md)).
Strategy consumes complete names from the Data pillar and never patches inputs
itself. Its performance is monitored daily by the strategy-book proof board,
closed-episode reviews and the bench, and it improves only through sealed
versions at a version review, at most one promotion at a time, from the bench
or from a sibling
([plan](ops/strategy-reorientation-plan.md#single-track-to-live-owner-2026-11-04)).

### Investment strategy (owner, 2026-11-03)

This is the strategy the system is being built to run. Learning tracks, filters
and exits should serve it. Anything that does not is either a control or a
candidate for retirement. The step-by-step plan for getting there is in
[`ops/strategy-reorientation-plan.md`](ops/strategy-reorientation-plan.md).

**In one sentence:** buy stocks that are cheap on fundamentals and show no sign
of declining operating performance or sector-wide trouble, buy them at
short-term price lows, let a rise run while a ratcheting profit floor keeps
most of the gain, and if the timing is wrong, hold for recovery while the
business case still stands, up to a fixed wait for the trade to get going.

| Part | Rule | Purpose |
|------|------|---------|
| 1. Cheap | The name is in the value set (screen buy tier: `buy` / `strong_buy`). | Downside protection; the reason a mis-timed entry can be held. |
| 2. Not declining | No sign of declining operating performance: revenue, operating margin, EPS and free cash flow trend over recent reported periods, plus profit warnings and guidance cuts. Fail closed when the data is missing. | Separates cheap-and-sound from cheap-because-failing (value traps). |
| 3. Sector sound | No sector-wide negative factor: the sector as a whole is not in a broad price or earnings decline. Judged on the sector itself, not by ranking a stock against its peers. | Stops the cheapest name in a falling sector looking attractive. |
| 4. Entry | Buy names that pass 1–3 at a **short-term price low**. Membership of the value set makes a name eligible; it is not the buy signal. | Timing edge on entry. |
| 5. Normal exit | Once a trade has risen **+10%**, let it run; sell when the price falls back through a **profit floor** that ratchets up behind it (checkpoint ladder). Dropping out of a top-N ranking is **not** an exit signal. | Keeps the gain from a strong rally instead of capping it at the first short-term high. |
| 6. Recovery hold | If the price falls after entry, hold. A price drop alone is never a sell. A trade that has not reached +10% within a fixed wait (63 trading sessions in v0) is sold to release its capital for fresh entries. The thesis breaking (parts 2 or 3 fail, the screen signal becomes `avoid`, or research says `pass`) ends any position. | Lets mis-timed entries recover, without letting trades that never start tie up capital. |
| 7. Limits | Every position has review dates and a time cap. The share of the book in recovery holds is reported, and can be capped, so stuck positions cannot crowd out new entries. | Stops "hold for recovery" turning into holding a deteriorating business. |

**How it is judged:**

- Each trade is an **episode** scored at a fixed stake after fair costs
  ([`ops/fair-cost-primacy.md`](ops/fair-cost-primacy.md)). Floor exits, trades
  sold at the fixed wait, and thesis breaks are scored **separately**: gain and
  checkpoint reached for floor exits; loss for trades that never got going;
  loss on thesis break.
- Parts 5–7 were amended on 2026-11-04, before the strategy book was signed.
  The first version sold at the first short-term high, held mis-timed entries
  until they recovered to the entry price, and capped recovery holds as a share
  of the book. Replays showed that exit capped typical gains at about +3–4%
  while recovery holds tied up most of the capital. The strategy book scores
  the first version's exit beside the amended one on the same entries
  ([registration](ops/strategy-book-registration.md#4-exit)).
- Book-level return versus a total-return benchmark is reported beside the
  episode scores, but it is not the only proof. A paper book cannot detect a
  small edge versus an index on a useful timescale
  ([`ops/historical-screen-replay.md`](ops/historical-screen-replay.md#why)).
- The cheapness and filter layers (parts 1–3) are proven on point-in-time
  history where data allows. The timing layer (parts 4–6) is proven per
  episode, forward and on archive replay.

**What this changes:** existing books exit when a name leaves the top-ranked
target set. That is not this strategy's exit. Those books remain as controls
and keep their history. The strategy runs on a **new cold-start book**; live
books are never rewritten mid-flight.

**Single track to live (owner, 2026-11-04; siblings 2026-12-15):** that
strategy book (`owner-strategy-book-v0` and its promoted successors) is the
only route to live capital. Up to two sibling books may run beside it. They
are forward, observe-only and paper, on a fixed stake of 100 units, and they
are never mirrored to the demo account
([sibling books](ops/strategy-sibling-books.md)). Other instruments are feeders
or controls. Improvements arrive as sealed versions at a version review, at
most one promotion at a time. The 2026-11-04 line that the book reads the
FTSE 350 and every graduated library market predates recognising that Trading
212 differs from Wikipedia constituent lists. Owner, 2026-11-28: a catalogue
buy-tier name (`buy` or `strong_buy`) can join this book once it has filing
bodies, an FCF basis, overlay bind, and a fresh memo. It does not need to be
on a Wikipedia list. Detail:
[`ops/strategy-reorientation-plan.md`](ops/strategy-reorientation-plan.md#single-track-to-live-owner-2026-11-04).

---

## North-star stages

Work proceeds stage-by-stage. Do **not** skip ahead into global breadth or full automation until the prior stage’s quality bar is met.

| Stage | Name | Outcome | Exit criteria |
|-------|------|---------|---------------|
| **0** | UK quant core | FTSE 350 screen, adaptive weights, research memos, paper funds, post-open automation | Weekly archives accumulating; paper-auto + decision packs usable |
| **1** | Decision-review learning | Automated book learns from its own outcomes after costs | Documented review loop; knobs adjust from reviewed excess returns (`ftse-decision-review`) |
| **2** | Manual-action excellence | Decision packs good enough for routine human trading *(optional for live capital)* | Stable packs: signal → thesis → levels → size → risks; low false confidence (`decision_pack`) |
| **2b** | **Primary learning track** *(current focus)* | The strategy book ([registration](ops/strategy-book-registration.md)), the single track to live. The AI judgment paper book and decision-review knobs continue as feeders and controls | Positive median fair-cost mature episode and positive median matched excess over holding the same market's buy tier, at the registered gate, then improvement by sealed versions |
| **3** | Library-ready global data | Multi-market fundamentals/prices grow *offline* without polluting the live screen | Per-market manifests with coverage & freshness metrics; PIT constituent snapshots |
| **4** | Controlled universe expansion | First non-UK market screened with same quality bar as FTSE 350 | Data-quality and liquidity floors pass; paper track only at first |
| **5** | Self-improving automation | The strategy book improves through sealed versions: pre-registered challengers scored automatically on the same entries (the bench), owner-stamped promotion at version reviews, candidates screened first on long point-in-time history (step 2.5) | Two completed version reviews before any automatic rule change (evolution only if history is thick); cost-aware fitness; frozen screen signals for counterfactual safety |
| **6** | Global automated portfolio | Multi-market automated allocation with human override | Automated allocation only after stages 2–5 are proven in paper. Small live capital is a separate, earlier gate: plan step 5.5, an owner decision once every step 3.2 proof bar is met (owner, 2026-11-28). It does not wait for two version reviews |

### What “best progress” means now

0. **Reorient toward the [investment strategy](#investment-strategy-owner-2026-11-03)**
   via the phased plan in [`ops/strategy-reorientation-plan.md`](ops/strategy-reorientation-plan.md).
   Strategy phases take priority over new observe instruments that do not serve
   a strategy part. P1 input quality still comes first for names the strategy
   book holds or will buy.
1. **Primary learning track: the strategy book** (single track to live, owner 2026-11-04). It learns by sealed versions: the challenger bench, the selection board and the gate-rejected shadows feed each version review, and the US point-in-time rehearsal screens candidates on long history first ([plan](ops/strategy-reorientation-plan.md#single-track-to-live-owner-2026-11-04)).
2. **Feeders and controls keep running:** the AI judgment paper book ([`docs/ops/primary-learning-track.md`](ops/primary-learning-track.md)) and weekday paper-auto + `ftse-decision-review`. They inform version reviews; they do not reach live capital by themselves.
3. **Optional human packs** — still useful for live capital verification; not the primary improvement loop.
4. **Grow data libraries in the background (P2, cascaded)** — euro depth first while it needs the fat slot, then seated books, then the Trading 212 catalogue buy tier toward filing parity. A slot moves on when its list is done or a pass improves nothing. **L322 admit** still gives a market that reaches the maintenance threshold the same epoch-0 standard (maintenance + frozen `buy_tier_level` + near-miss watch + weekday equal-support). Do not fork shard AI or apply knobs until admitted books have marks. Do **not** add a fourth equal sprint stream. Do not change the live screen. See [`ops/market-sharded-learning.md`](ops/market-sharded-learning.md#progressive-epoch-0-admission).
5. **Only then** expand live coverage and tighten automation.

---

## Data pillar

### Guiding objective: complete, usable names

Data exists to hand the strategy **complete, usable names**: names it can decide
on without guessing. Everything else the pillar does (ingest, screens, memos,
the library ladder) is a means to that. Work that does not add complete names,
make them arrive faster, or make them more accurate or more distinct is not
Data work, however busy it looks.

### What counts as a complete name

A name is in scope when it is in the buy tier (`buy` or `strong_buy`) on the
FTSE 350 screen or on the screen of a graduated library market, or when it is
an open strategy-book position. A name in scope is **complete** on a day when
every input below is usable on that day.

| Input | Serves | Usable means | Where it is recorded today |
|---|---|---|---|
| Screen row | Part 1, cheap | A current `signal` on a screen run that qualifies the decision date | Live screen; library `screen/latest_signals.csv` and `screen/history/` |
| Operating-decline verdict | Part 2, not declining | `clear` or `declining`; `insufficient_data` or no row is not usable | `docs/data/operating_decline_gate.json` |
| Sector verdict | Part 3, sector sound | `sound` or `headwind` for the name's own market or region; `insufficient_data` or no row is not usable | `docs/data/sector_headwind_gate.json` |
| Price chart | Parts 4–6, timing and exits | Closes through the latest completed session, enough history for RSI and the 10-session low | Chart files; coverage in the sector-gate summary |
| Filing bodies | F9-B | `key_filing_bodies` true | `decision_input_inventory.json`, `library_decision_input_inventory.json` |
| FCF basis | F9-B | `fcf_basis_bound` true | Same two stores |
| Research overlay | F9-B | `overlay_bound` true: a research verdict and an `adjusted_signal` | Same two stores |

**Memos are delivered on demand, not held fresh.** The fourth F9-B bind,
`memo_recent`, is met at the fill by the signal-day memo job
([registration section 11](ops/strategy-book-registration.md#11-data-compute-and-the-launch-queue)).
A memo older than 21 days on a buy-tier name that is not signalling is not a
completeness gap, and refreshing memos to keep that count green is the rememo
spray this project avoids. Holdings-first rememo for open positions and the
feeder books carries on under P1. The memo goal is delivery: every signal that
passes the other checks gets its memo before the fill, so `memo_not_ready`
stays at zero.

Trading 212 listing is recorded on each episode but is not part of
completeness, because the strategy book does not gate on it.

### Supporting goals: speed and quality

**Speed: complete names per day.** The headline is the number of in-scope names
that became complete that day. Beside it: names that stopped being complete
(an input went stale or was lost), the total complete on the day, and the
median days from a name entering scope to being complete. A pass that refetches
inputs for names already complete adds nothing to this number.

**Quality: accuracy.** Each input is correct for the right company on the right
date. That means the right listing (ticker and ISIN agree), point-in-time
stamps that let no later data into a past decision, sources that agree with
each other where they overlap (for example screen free cash flow against the
filing figure), and verdicts that cite the inputs they used. A wrong input is
worse than a missing one: a missing input fails closed, a wrong one trades.
Speed never comes at the cost of accuracy.

**Quality: differentiation.** Inputs are detailed enough to tell similar names
apart, so two cheap names in the same sector do not look identical to the
strategy. A verdict from the name's own filings is better than one from a
screen-level fallback. A sector verdict on the name's own market is better
than the regional pool. Interim (half-year or quarterly) periods are better
than annual figures only. A fallback that makes a name decidable still counts
toward completeness, but it is reported as a differentiation cost, so
completeness cannot quietly be bought with coarser inputs.

### Machinery variables: ingest schedule and cold store

Two parts of the machinery are scored against the guiding objective as well as
the names themselves.

**The ingest schedule is a performance variable.** When, how often and how wide
each ingest lane runs is tuned like any input gap, not fixed once and
forgotten. It is scored on runner hours spent, runs lost (failed, cancelled or
timed out), scheduled starts that drift more than an hour past their slot, and
runner hours per newly complete name. Refining it may restagger, merge, move or
resize slots. It may not reorder the P2 cascade, drop the FTSE-volume
maintenance every admitted slice receives, touch the cold-store quiet window,
or add a fourth equal sprint stream; those are owner rulings.

**The cold store is a long-term resource.** The universe filing archive
collects filings for every admitted name in a quiet nightly window, so a name
that later rotates into the buy tier arrives with its filing bodies already
held instead of waiting for a live deepen. It serves speed: its measure is the
share of buy-tier entries that arrive without bodies (the entry miss rate),
and whether its packs are retained and accumulate from run to run. Volume
fetched per night is not the measure; packs kept are.

### Baseline (2026-12-09)

The first scoreboard run, on that morning's committed stores. Live numbers are
in `docs/data/complete_names.json`.

- **Scope:** 446 names (70 FTSE 350, 376 across the 21 graduated library
  markets; no open position sat outside the buy tier).
- **Complete:** 349 of 446 (78%).
- **Complete with a memo under 21 days old as well:** 147 of 446 (33%). Most of
  the difference is memo age on names that are not signalling, which is not a
  gap under the on-demand memo rule.
- **Largest gaps:** research overlay not bound (51 names, all library; 49 of
  them have a memo verdict but no screen-run row to carry `adjusted_signal`),
  sector verdict `insufficient_data` (42), decline verdict `insufficient_data`
  (11), filing bodies (4), FCF basis (3), chart (2).
- **Memo delivery:** 7 primary signals reached the fill without a memo in the
  28 days to 2026-12-09, against 83 primary fills.
- **Differentiation:** 367 of 446 sector verdicts lean on the screen
  `earnings_growth` fallback; 46 use the regional pool; 240 decline verdicts
  rest on annual figures only.
- **Accuracy signal:** on 188 of the 373 library names where both figures
  exist, the screen's free cash flow disagrees with the filing figure.
- **Ingest schedule (7 days):** 348 ingest runs used 278 runner hours; 39 were
  lost and 104 scheduled starts fired more than an hour late (median delay
  about 5 hours), most of them GitHub backup crons for slots an external cron
  had already served.
- **Cold store:** packs were not retained. The nightly archive has written packs
  since 9 November (about 30 a run lately), but each run rewrote the same first names of
  the week (for example `ABN.AS` and `ADYEN.AS` in AEX on 3, 5 and 7 December),
  because packs stay on the runner's disk and are discarded with it. Since 8
  December the archive's late GitHub starts have mostly landed outside its
  quiet window, so it has written nothing. Buy-tier entry miss rate: 28% (146
  of 524 entries). From 2026-12-09 packs are kept in S3 between runs and the
  archive is triggered by cron-job.org at 22:00 UTC (owner chose S3).

### Monitoring and continuous improvement

Both run inside the daily ops monitor
([runbook](ops/complete-names-scoreboard.md)); neither depends on someone
remembering.

- **Monitoring.** The complete-names scoreboard refreshes every run and
  records the day in its history: complete names, newly complete and dropped
  since the prior day, 7-day throughput, median days to complete, the gap
  count for each input, memo delivery, differentiation and accuracy, plus the
  ingest schedule and the cold store. It warns when complete names fall by
  more than 5% in a week, and when the cold store is not retaining packs.
- **Improvement.** Each gap is a target, ranked completeness first, then memo
  delivery, then the ingest schedule, then differentiation. When a target has
  not shrunk in 7 days,
  meaning existing automation is not closing it, the loop queues an
  engineering task for it with example names and the files it may touch. It
  runs up to two concurrent tasks when their allowed paths do not overlap
  (owner, 2026-12-21), measures each target 7 days after that task closes, and
  keeps attribution per slot. A target that does not fall by a quarter gets one
  more round, and is then escalated to the owner, and the loop moves to the
  next target.
- **The boundary.** Improvement tasks add or correct inputs only. They never
  change gate thresholds, verdict rules, memo age limits or any registration
  parameter; a rule change is a Strategy decision at the version review.

### Owner decision (2026-12-18): automatic data repair

On the Data side, performance outranks per-fix human oversight. Workflow
failures and detectable warnings are fixed automatically. A dashboard activity
log (`docs/data/self_heal_log.json`, Automation → Ops) replaces approval of
each fix. Strategy and investment paths keep their current gates: live capital,
sealed books and registrations, LLM live-path evidence, decision-review apply,
and strategy rules and thresholds. The loop and its guardrails are in
[`ops/data-self-heal.md`](ops/data-self-heal.md).

### Machinery spend (P1 / P2)

P1 and P2 are the Data pillar's serve order. P1 decides **which names are
completed first**. P2 widens the pool of names that **can** become complete.
Both answer to the guiding objective: green inventory on the active set means
maintain, not spray.

Agent and engineering time, in order (also in [`AGENTS.md`](../AGENTS.md)):

1. **P1 — Investment-demanded input quality (absolute availability).** Raise filings bodies, FCF basis, overlay bind, and memo recency for names Investment actually uses, in serve order (owner, 2026-11-28): strategy-book open positions → strategy-book signal-day names → feeder and control books (strand A FTSE buy-tier and the assessment-model paper fund, N200 `raw_buy_tier`) → accepted F3 repairs on those sets → launch-queue head → waiters. Green inventory on the active set is success — do not invent rememo/ingest spray. Extra FTSE ingest on a green set, new paper tracks, and live breadth are factory, not foundation. See [`ops/data-pillar-priorities.md`](ops/data-pillar-priorities.md).
2. **P2 — Offline ingest cascade.** After P1: euro depth first while it needs the fat slot, then seated books, then the Trading 212 catalogue buy tier toward filing parity. A slot moves on when its list is done or a pass improves nothing. Do not add a fourth equal sprint stream.

### Data-library principle

> **Richness before breadth on the live path; breadth may grow offline.**

The library is how Data widens the pool of names that can become complete. Its
layers and ladder are measured by the complete names they add, not by fetch
volume.

The live *screener* stays on FTSE 350 until stage 4. A separate **data library** progressively fetches and retains constituents + fundamentals for other markets so future incorporation does not start from zero history. **Investment capital/decision eligibility** is the research standard (**F9-B**): filing bodies, FCF basis, overlay bind, and a fresh memo. A catalogue buy-tier name (`buy` or `strong_buy`) can join the one strategy book once it reaches that standard. It does not need to be on a Wikipedia constituent list. FTSE membership is not the gate. Offline library growth and the ingest cascade stay separate from that eligibility gate. Expanding the live screener product beyond FTSE remains a separate stage-4 decision.

See: `ftse-library` CLI, `src/value_investor/data_library.py`, and `.github/workflows/library-grow.yml` (persists under `docs/data/library/`).

#### Library richness ladder (stage 3)

Fundamentals alone are **necessary but not sufficient** for a rich stage-4 expansion. Grow offline in layers:

| Layer | What accumulates | Why |
|-------|------------------|-----|
| **A. Fundamentals** *(current `ftse-library`)* | Constituents + Yahoo-style metrics, coverage/freshness manifests; dated PIT snapshots with decreasing resolution (dense ~400d → monthly → quarterly kept long-term) | PIT history and fetch reliability; coarse history stays cheap for future trend features |
| **B. Screen-lite** *(later, L29)* | Offline model scores, signals, data-quality, dated archives; same dense→monthly→quarterly retention as Layer A (including `signal_history.csv` row thinning) | Ranking/stability history comparable to FTSE — the main missing richness |
| **C. Selective research** *(later, L30)* | Memos only for strong_buy / top buy names; weekly **red-flag gap-fill loop** re-opens FINANCIAL REVIEW / RISKS for names called out in deep-analysis email red flags, seeks alternate evidence when local filings are thin (up to 3 retry attempts), and parks research-model improvement suggestions | Decision-pack depth for eventual manual verification; expensive, so cap tightly |

Prefer B for breadth of history; use C on buy-tier shortlists (hard cap raised while Cursor research remains cheap). Do **not** memo every name in an index.

**Tradable north star (offline):** the Trading 212 catalogue. A catalogue buy-tier name (`buy` or `strong_buy`) can join the one strategy book once it has filing bodies, an FCF basis, overlay bind, and a fresh memo. It does not need to be on a Wikipedia constituent list. Index-slice queue historically:

`sp500` → `euro_stoxx50` → `asx200` → `ftse_smallcap` → `nasdaq100` → `dax` → `cac40` → `tsx60`

(FTSE 350 live screen unchanged; FTSE SmallCap ≈ All-Share gap vs 350.) That **Layer A breadth queue is complete** — fundamentals grow and manifests exist for those slices. It is **not** the same as **epoch-0 admission for every market**: only names that hit `sprint_ingest_complete` on the **committed** `policy.market_queue` (plus focus) receive L322 equal-support. After seated books, filing parity moves to the Trading 212 catalogue buy tier. A slot moves on when its list is done or a pass improves nothing. This is not a fourth equal sprint. See [`ops/market-sharded-learning.md`](ops/market-sharded-learning.md#progressive-epoch-0-admission). Current offline focus is depth-first **`euro_depth`** (STOXX50 ∪ periphery ≈ 150–250 names). Graduated markets get **full-universe** maintenance (`maintenance_max_tickers: "full"`). Selective research targets the focus market only (`research_all_graduated: false`). Rating-priority maintenance is **L33**.

Operating detail for the library (broker coverage, ladder slices, commands, the
observe-only paper sim, and research spend pools) is in
[`ops/data-library-runbook.md`](ops/data-library-runbook.md).

---

## Related parked ideas

Tracked in [`docs/deferred-ideas.json`](deferred-ideas.json) / [`deferred-review.md`](deferred-review.md). Key linked items: evolutionary stage 2 (L2/N2), global expansion (N1), UK-primary data (L11). Broker north star is **Trading 212** (catalogue + overlay under `t212_coverage/`). Implemented: trailing-stop sim track with entry floor (L44) + Performance submenu, trade-plan config/ATR (L5/L9), sim level gates (L3), verify-before-trade packs (L27), CI pytest (L24), decision-review (L1), orchestrator cron (L21), multi-currency paper NAV (L28), library screen-lite/research ladder.
