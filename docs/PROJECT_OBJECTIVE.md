# Project objective & development path

Codenames and jargon: [`glossary.md`](glossary.md).

## Ultimate goal

Build a **self-improving automated global value stock portfolio**.

## Realistic interim goal

Ship **high-quality, accurate prompts and decision packs** that support **manual verification and trade actions** — research memos, trade plans, surveillance alerts, and paper-fund decision narratives a human can trust before capital is committed.

Pipeline stages, canonical stores, and publish projections: [`docs/architecture.md`](architecture.md).

---

## Investment strategy (owner, 2026-11-03)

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

**Single track to live (owner, 2026-11-04):** that strategy book is the only
route to live capital. There is no second book. Other instruments are feeders
or controls. Improvements arrive as sealed versions of the book at a version
review, not as new instruments. The 2026-11-04 line that the book reads the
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

### Machinery spend (P1 / P2)

Agent and engineering time, in order (also in [`AGENTS.md`](../AGENTS.md)):

1. **P1 — Investment-demanded input quality (absolute availability).** Raise filings bodies, FCF basis, overlay bind, and memo recency for names Investment actually uses, in serve order (owner, 2026-11-28): strategy-book open positions → strategy-book signal-day names → feeder and control books (strand A FTSE buy-tier and the assessment-model paper fund, N200 `raw_buy_tier`) → accepted F3 repairs on those sets → launch-queue head → waiters. Green inventory on the active set is success — do not invent rememo/ingest spray. Extra FTSE ingest on a green set, new paper tracks, and live breadth are factory, not foundation. See [`ops/data-pillar-priorities.md`](ops/data-pillar-priorities.md).
2. **P2 — Offline ingest cascade.** After P1: euro depth first while it needs the fat slot, then seated books, then the Trading 212 catalogue buy tier toward filing parity. A slot moves on when its list is done or a pass improves nothing. Do not add a fourth equal sprint stream.

---

## Data-library principle

> **Richness before breadth on the live path; breadth may grow offline.**

The live *screener* stays on FTSE 350 until stage 4. A separate **data library** progressively fetches and retains constituents + fundamentals for other markets so future incorporation does not start from zero history. **Investment capital/decision eligibility** is the research standard (**F9-B**): filing bodies, FCF basis, overlay bind, and a fresh memo. A catalogue buy-tier name (`buy` or `strong_buy`) can join the one strategy book once it reaches that standard. It does not need to be on a Wikipedia constituent list. FTSE membership is not the gate. Offline library growth and the ingest cascade stay separate from that eligibility gate. Expanding the live screener product beyond FTSE remains a separate stage-4 decision.

See: `ftse-library` CLI, `src/value_investor/data_library.py`, and `.github/workflows/library-grow.yml` (persists under `docs/data/library/`).

### Library richness ladder (stage 3)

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

**Broker coverage:** `docs/data/library/t212_coverage/` is the tradable overlay. Fetch the official instrument book with `ftse-library t212-catalogue` (env: `TRADING212_API_KEY`, `TRADING212_API_SECRET`, optional `TRADING212_ENV=demo|live`; **default `demo`**). Pair each API key with the env it was issued for — production / Actions-injected catalogue keys usually authenticate only on **live** (`TRADING212_ENV=live` or `ftse-library t212-catalogue --env live`); a bare demo default often returns 401 with those keys. Then join library tickers via `ftse-library t212-overlay` (ISIN / shortName catalogue hits; venue allowlist fallback). Advisory only — does not filter screens. Dashboard **Unavailable** bypass keeps unactionable names on a watched list and excludes them from suggested trades / paper auto-entries. Optional FIRDS MIC filter remains enrichment only (`ftse-library firds-filter`).

**Offline ladder slices:** `aim` → `ibex35` → `ftse_mib` → `aex` → `bel20` → `hang_seng` → `sti` → `us_adr_asia` → `atx` → `psi20` → `smi` → `omxs30` → `iseq20` (see `t212_coverage/policy.json`). Confirm tradability with `ftse-library t212-align` once the catalogue is fetched.

### Running the ladder

```bash
ftse-library ladder                    # A grow → B screen-lite → C selective research
ftse-library screen                    # screen-lite only on focus metrics
ftse-library ladder --dry-run-research # shortlist without calling Cursor
```

Artifacts: `docs/data/library/markets/sp500/screen/` (signals, shortlist, history) and optional `screen/research/` memos.

**Observe-only paper sim (S&P 500 pilot):**

Runs automatically after screen-lite when a market in the observe-sim set is screened in `ftse-library ladder` (policy: `ladder.observe_sim_after_screen`, explicit list plus ingest-profile markets when `observe_sim_include_ingest_profile` is on). Phase gates and timescale: [`docs/ops/market-sharded-learning.md`](ops/market-sharded-learning.md). Manual refresh:

```bash
ftse-library sim --markets sp500
ftse-library sim --markets sp500,euro_stoxx50,iseq20
```

Rebuilds `screen/history/` snapshots from all dated screen-lite CSVs, runs screen-rules / research-overlay / AI-judgment tracks vs **^GSPC**, and writes `screen/sim/observe_summary.json`. Evidence accumulates with each screen pass — still observe-only and **not** wired to `ftse-decision-review` or live FTSE paper books.

### Research model / spend pools

Cheapest agent for plan efficiency: **`composer-2.5`** (first-party pool). Cursor **subscription** (Pro **$20/mo**, refresh **8th** → surplus **7th**) is metadata only.

| Pool | Default | Used by |
|------|---------|---------|
| **`weekly_ops`** | **$50/week** | Orchestrator Sunday bundle (email report + ladder selective research) |
| **`ad_hoc`** | **$60 checkpoint** | Manual depth passes (`--unrestricted-budget`), rememo scripts |

When `weekly_ops` is spent, orchestrator research is skipped (`budget_flag=constraining`). Ad-hoc work pauses at the checkpoint until human approval.

Offline scrutiny plan (ingest volume, budgets): [`docs/ops/market-scrutiny.md`](ops/market-scrutiny.md).

```bash
ftse-library policy                    # focus + both spend pools
ftse-library policy --weekly-ops-cap-usd 50
ftse-library review-model              # re-pick cheapest (Monday cron)
ftse-library ladder                    # weekly_ops pool (default)
ftse-library ladder --unrestricted-budget  # ad_hoc checkpoint pool
```

- Screen-lite runs once enough focus metrics exist (≥25 by default).
- Selective research is limited by `weekly_ops_cap_usd` (orchestrator) or `research_hard_cap` 50; buy-tier memos round-robin across graduated markets.

---

## Related parked ideas

Tracked in [`docs/deferred-ideas.json`](deferred-ideas.json) / [`deferred-review.md`](deferred-review.md). Key linked items: evolutionary stage 2 (L2/N2), global expansion (N1), UK-primary data (L11). Broker north star is **Trading 212** (catalogue + overlay under `t212_coverage/`). Implemented: trailing-stop sim track with entry floor (L44) + Performance submenu, trade-plan config/ATR (L5/L9), sim level gates (L3), verify-before-trade packs (L27), CI pytest (L24), decision-review (L1), orchestrator cron (L21), multi-currency paper NAV (L28), library screen-lite/research ladder.
