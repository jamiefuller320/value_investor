# Data library runbook

Operating detail for the offline data library. The principle and the richness
ladder it serves are in
[`PROJECT_OBJECTIVE.md`](../PROJECT_OBJECTIVE.md#data-library-principle). The
library is judged by the complete names it adds for the strategy
([guiding objective](../PROJECT_OBJECTIVE.md#guiding-objective-complete-usable-names)).

## Broker coverage

`docs/data/library/t212_coverage/` is the tradable overlay. Fetch the official instrument book with `ftse-library t212-catalogue` (env: `TRADING212_API_KEY`, `TRADING212_API_SECRET`, optional `TRADING212_ENV=demo|live`; **default `demo`**). Pair each API key with the env it was issued for — production / Actions-injected catalogue keys usually authenticate only on **live** (`TRADING212_ENV=live` or `ftse-library t212-catalogue --env live`); a bare demo default often returns 401 with those keys. Then join library tickers via `ftse-library t212-overlay` (ISIN / shortName catalogue hits; venue allowlist fallback). Advisory only — does not filter screens. Dashboard **Unavailable** bypass keeps unactionable names on a watched list and excludes them from suggested trades / paper auto-entries. Optional FIRDS MIC filter remains enrichment only (`ftse-library firds-filter`).

## Trading 212 catalogue buy-tier filing parity

State: `docs/data/library/catalogue_explorer.json` (stream 1 screens; stream 2 ingests
queued buys). After seated books in a slot, ingest continues on buy / `strong_buy`
handoffs toward **key-body parity** (same rule as F9-B `key_filing_bodies`: latest
annual body plus interim body when interim filings exist). Strict all-indexed-bodies
parity is retained on each row as `all_bodies` for observability only.

Names with no reachable filing source after a full ingest pass, or repeated passes
with no improvement, are marked `set_aside` with a reason and leave the slot
rotation until a catalogue refresh, a new country fetcher, or home-listing resolution
reopens them. ADR / Xetra second listings with zero filings stay open under
`filing_hold.reason=awaiting_home_listing` (not set aside) for the home-listing
worker.

Ops monitor finding **Catalogue explorer** quotes rollups (at parity, open
fillable, awaiting home listing, set aside by reason). After the first-time
venue walk and home-listing resolves, stream 1 also **rolls re-screens**
completed names (oldest first): active buy-tier handoffs not set aside (target
freshness 14 days), then hold/avoid, then `insufficient_data` weekly. Daily
budget: **500** re-screens (`ROLLING_RESCREEN_DAILY_BUDGET` in
`catalogue_explorer.py`), shared across slot commits on a UTC day and applied
only after first-time / home-listing work in the same catalogue step.
Dated screen rows append to
`docs/data/library/catalogue_explorer/history/YYYY-MM-DD.jsonl.gz`. Buy-tier
names that re-screen to hold/avoid get `status=left_tier` (row kept); a later
buy screens them back onto the handoff queue.

Smoke / projection (no state write by default):

```bash
ftse-library catalogue-rolling-smoke --limit 20 --json
ftse-library catalogue-rolling-projection --json
```

Recompute handoff flags without re-ingest:

```bash
ftse-library catalogue-parity-migrate          # apply
ftse-library catalogue-parity-migrate --dry-run  # counts only
```

## Offline ladder slices

 `aim` → `ibex35` → `ftse_mib` → `aex` → `bel20` → `hang_seng` → `sti` → `us_adr_asia` → `atx` → `psi20` → `smi` → `omxs30` → `iseq20` (see `t212_coverage/policy.json`). Confirm tradability with `ftse-library t212-align` once the catalogue is fetched.

## Running the ladder

```bash
ftse-library ladder                    # A grow → B screen-lite → C selective research
ftse-library screen                    # screen-lite only on focus metrics
ftse-library ladder --dry-run-research # shortlist without calling Cursor
```

Artifacts: `docs/data/library/markets/sp500/screen/` (signals, shortlist, history) and optional `screen/research/` memos.

**Observe-only paper sim (S&P 500 pilot):**

Runs automatically after screen-lite when a market in the observe-sim set is screened in `ftse-library ladder` (policy: `ladder.observe_sim_after_screen`, explicit list plus ingest-profile markets when `observe_sim_include_ingest_profile` is on). Phase gates and timescale: [`docs/ops/market-sharded-learning.md`](market-sharded-learning.md). Manual refresh:

```bash
ftse-library sim --markets sp500
ftse-library sim --markets sp500,euro_stoxx50,iseq20
```

Rebuilds `screen/history/` snapshots from all dated screen-lite CSVs, runs screen-rules / research-overlay / AI-judgment tracks vs **^GSPC**, and writes `screen/sim/observe_summary.json`. Evidence accumulates with each screen pass — still observe-only and **not** wired to `ftse-decision-review` or live FTSE paper books.

## Research model / spend pools

Cheapest agent for plan efficiency: **`composer-2.5`** (first-party pool). Cursor **subscription** (Pro **$20/mo**, refresh **8th** → surplus **7th**) is metadata only.

| Pool | Default | Used by |
|------|---------|---------|
| **`weekly_ops`** | **$50/week** | Orchestrator Sunday bundle (email report + ladder selective research) |
| **`ad_hoc`** | **$60 checkpoint** | Manual depth passes (`--unrestricted-budget`), rememo scripts |

When `weekly_ops` is spent, orchestrator research is skipped (`budget_flag=constraining`). Ad-hoc work pauses at the checkpoint until human approval.

Offline scrutiny plan (ingest volume, budgets): [`docs/ops/market-scrutiny.md`](market-scrutiny.md).

```bash
ftse-library policy                    # focus + both spend pools
ftse-library policy --weekly-ops-cap-usd 50
ftse-library review-model              # re-pick cheapest (Monday cron)
ftse-library ladder                    # weekly_ops pool (default)
ftse-library ladder --unrestricted-budget  # ad_hoc checkpoint pool
```

- Screen-lite runs once enough focus metrics exist (≥25 by default).
- Selective research is limited by `weekly_ops_cap_usd` (orchestrator) or `research_hard_cap` 50; buy-tier memos round-robin across graduated markets.
