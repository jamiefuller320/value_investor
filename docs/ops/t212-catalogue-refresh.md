# Trading 212 catalogue refresh (L665)

The offline library uses a committed snapshot of which instruments Trading 212
lists as tradable. That snapshot powers `t212_coverage` overlays (ISIN / shortName
joins with venue allowlist fallback). It must stay fresh enough that overlay hits
remain trustworthy.

## Schedule

| Trigger | When |
|---------|------|
| cron-job.org primary | Monday **05:00 UTC** (`t212-catalogue-refresh` import spec) |
| GitHub schedule | Monday **05:00 UTC** (backup — `.github/workflows/t212-catalogue-refresh.yml`) |
| Manual | `workflow_dispatch` on the same workflow |

## Secrets and environment

| Secret / env | Purpose |
|--------------|---------|
| `TRADING212_API_KEY` | API key (repo secret) |
| `TRADING212_API_SECRET` | API secret (repo secret) |
| `TRADING212_ENV=live` | Set in the workflow job; catalogue scope needs **live** |

If either API secret is missing, the workflow **soft-skips** with a clear log line
and exits **0** (no failure email). Ops-monitor still warns via
`check_t212_catalogue_freshness` until a successful refresh lands in git.

## What the workflow runs

Uses existing CLI — no duplicated fetch logic:

1. `ftse-library t212-catalogue --env live --root docs/data/library` — read-only
   `GET /api/v0/equity/metadata/instruments` (+ exchanges when available).
2. `ftse-library t212-overlay --root docs/data/library` — rebuild per-market overlays,
   for every library market and the live FTSE 350 (tickers and names from the
   latest `docs/data/history/run_*.json.gz` screen).

Never calls order or account-trading endpoints.

## What counts as a catalogue hit

A Yahoo ticker is a `catalogue_hit` (listed) when one of these holds:

1. **ISIN.** Our ISIN equals the instrument's, on any Trading 212 venue. It is the same share.
2. **Short name on the ticker's own venue.** The venue comes from the Trading 212 ticker:
   `AAPL_US_EQ` is the US, and a lowercase marker after the symbol names a European line
   (`VODl_EQ` London, `BAYNd_EQ` Xetra, `ABNa_EQ` Amsterdam, `BNp_EQ` Paris).
3. **Short name on another venue,** only when the instrument's ISIN is registered in the
   ticker's home country **and** the company names agree. That keeps Eni (Brussels line),
   Bank of Ireland (London) and BHP (London) while refusing namesakes: `CSL.AX` is not
   Carlisle Companies, `T.TO` is not AT&T, `ALL.AX` is not the Australian-registered
   Atlantic Lithium in London.
4. **Company name,** when the symbols differ. Legal and share-class words are ignored.
   An exact name matches (`Enel` on Xetra is `ENL`, not `ENEL`). One longer catalogue
   name matches only when every extra word is a generic modifier (`Nordea` / `Nordea Bank`)
   and no second catalogue name qualifies. A different brand does not
   (`The Lottery Corporation` is not `Brightstar Lottery`). The joined line's ISIN must be
   from the ticker's home country, so a same name incorporated elsewhere is refused
   (`EQT.ST` is not EQT Corp, `SEB-A.ST` is not Groupe SEB). The home-country line also
   matches when our name only adds generic words (`Boohoo Group` is `boohoo`). A repeated
   venue letter is a second line on that venue (`STMpp_EQ` is Paris).

A short-name hit on a foreign venue without that confirmation is not a hit. The ticker falls
through to the venue allowlist (`exchange_allowlist`, assumed), which the strategy book does
not count as listed.

The stock catalogue has no HKD, AUD, or SGD line, and only a token Milan line. A Hong Kong,
Australian, Singapore, or Milan constituent is listed when its company name matches a stock
on another venue. Legal words are ignored. One longer name matches only when every extra
word is a generic modifier and no second catalogue name qualifies. `HSBC Holdings` matches
`HSBC`, and `Alibaba Group` matches `Alibaba`. `APA Group` does not match APA Corporation,
and `The Lottery Corporation` does not match Brightstar Lottery. Other Yahoo markets still
need a home-country ISIN before a foreign short name counts, so `EQT.ST` is not EQT Corp.

## Maintenance closed list

Maintenance ingest also keeps a name when a closed ticker-to-ISIN list points at one catalogue ISIN and that ISIN is present as a stock. The name matcher does not read the list. A ticker whose ISIN is absent stays off. A missing catalogue still drops nothing, and the live FTSE 350 screen is not filtered. Namesakes such as `EQT.ST`, `SEB-A.ST`, `APA.AX`, and `TLC.AX` are not on the list. `ATCO-A.ST` is not on it either: the catalogue has two US ADRs and no Swedish ordinary.

## New constituents

`refresh_constituents` keeps names already on `constituents/latest.json` or the market
manifest. A ticker the Wikipedia (or curated) fetch adds on a later run is written only
when `match_catalogue` hits. An allowlist assumption is not enough. If the catalogue or
`policy.json` is missing, the refresh keeps the fetched list rather than guessing. The
live FTSE 350 screen does not use this path. Stored constituent files are not rewritten
except by a later refresh, and that refresh still retains names that were already stored.

Committed paths (only when changed):

- `docs/data/library/t212_coverage/catalogue/**`
- `docs/data/library/t212_coverage/by_market/**`
- `docs/data/library/t212_coverage/summary.json`

## Catalogue explorer

The buy-tier walk is separate from the Monday catalogue snapshot. Stream 1
screens one unheld STOCK per call. Stream 2 ingests one buy handoff per call.
Both already run, so the later venues and the home-listing re-screen do not
add a cron:

- `.github/workflows/library-ingest-sprint.yml` — `scripts/ingest_hunt_commit.sh --catalogue screen`
- `.github/workflows/library-ingest-sprint-2.yml` — `--catalogue handoff`

Artifact commits batch by **10 names** or **600 seconds** (env:
`ARTIFACT_COMMIT_BATCH_NAMES`, `ARTIFACT_COMMIT_BATCH_SECONDS`), plus before the
job commit-reserve and at the end.

**Early stop (2026-12-19 calibration)**

| Lane | Stop when | Idle-streak backstop K |
|------|-----------|------------------------|
| **Catalogue screen** | Empty backlog only (`catalogue_covered`, `no_catalogue`, …). A miss is still useful work — **no** streak stop. | n/a |
| **Catalogue handoff** | Empty backlog; or **K** consecutive handoffs with explicit `improved==0` | K=10 (N=24, p=0.693; N·p·(1−p)^K≈1.2×10⁻⁴ < 5%) |
| **Sprint / sprint_2 / maintenance hunt** | Empty backlog, or a streak of K names with explicit zero improvement (`improved == 0` or `move_on==nothing_improves`, which is set per name) | See below |

Per-lane streak defaults (`INGEST_EARLY_STOP_IDLE_STREAK_<LANE>`, else code defaults):

- **maintenance** — N≈199 (`maintenance_capacity.json` `target_count_total` mean), p≈0.198 (`euro_ingest_health_log.json` improved/targets) → **K=31** (N·p·(1−p)^31≈0.042).
- **sprint** — N=24 (workflow `max_targets`), p≈0.761 (`markets/sp500/ingest_health_log.json`) → **K=10** (≈1.1×10⁻⁵).
- **sprint_2** — N=24, p≈0.892 (`markets/nasdaq100/ingest_health_log.json` proxy) → **K=10** (≈4.8×10⁻⁹).
- Unmeasured lane → **K=25**.

False-stop budget: N·p·(1−p)^K < 5% per run (union bound). Missing `improved` on a slice/handoff does **not** advance the streak.

Stop reasons land in `docs/data/library/ingest_lane_last_run.json` (ops-monitor info).

Venue order is US, Xetra (`d`), LSE (`l`), then CA (`.TO`, or `.V` when
OpenFIGI shows only TSX Venture), PA (`.PA`), MC (`.MC`), SW (`.SW`), BE and
BB (both Euronext Brussels, `.BR`; BB is the Trading 212 exchange code for
Brussels), AT (`.VI`), AS (`.AS`), and PT (`.LS`). A name the library already
holds is skipped. Milan (`m`) and Oslo (`o`) stay out of this walk.

A quoted line that is not the issuer's primary listing is screened on the
home Yahoo symbol. The Trading 212 instrument stays the tradable line, and
both symbols are stored. Price and fundamentals come from the home symbol, so
a valuation ratio is not an ADR price over another currency's figures. The
lookup uses the catalogue ISIN, the ISIN country, GLEIF (ISIN to LEI, then
that LEI's other ISINs), and the library identifier file plus per-market
overlays. When that LEI's ISIN list has no single home share, one OpenFIGI
common-stock search uses the legal name on the LEI's home exchange. Two
different shares stay unresolved. A shared company name with a different ISIN,
and an ADR ISIN that GLEIF does not list, stay unresolved. The same common-stock
ticker on more than one of Helsinki, Stockholm and Copenhagen uses the Yahoo
country infix (`NDA` on those boards is `NDA-FI.HE`, not `NDA.HE`).
Resolutions, including misses, are cached in
`docs/data/library/catalogue_home_listings.json` with basis `isin`, `lei`,
`library_sibling`, or `manual`. A `manual` row is an optional locked cache
edit, not a review cadence.

Filings follow the home issuer. When that ticker already has a library
filings index, the handoff reuses it and does not copy bodies, but still
links `catalogue_explorer/research/<yahoo>/sources` (symlink to library
filings plus `screening_snapshot.json`) so FCF and overlay binds read the
same files. Otherwise ingest runs under the home ticker.

Stream 2 does not stop when every first-pass handoff is `done`. The handoff
lane keeps selecting **open_fillable** buy-tier names (key-body gaps, not
set aside, respecting `ingest_no_improve_passes`) in the same order as the
catalogue overlay tier (key bodies first, then `strong_buy`). Pending rows
from a fresh screen still run before deepen passes.

Names already screened as `insufficient_data`, and buy-tier names with no
filings, are re-screened once a home listing resolves. The cursor epoch is
not bumped, so a scored row is kept. No separate re-queue and no manual step.
`ftse-library catalogue-explore --one` calls `explore_one`, which takes one
resolved home listing before the next unheld name. The screen step in
`library-ingest-sprint.yml` loops that command until the 220-minute job must
stop for the commit, after the euro-depth wait (up to 40 minutes) and the
seated hunt (70-minute budget). Weekday slots are 07:45, 10:45, 13:45 and
16:45 UTC; Sunday is 13:45 and 16:45 UTC. Past screen bursts committed a name
about every 10–15 seconds. When GLEIF and OpenFIGI answer, one lookup and
one screen fit in that same pace, so a slot with an hour or two left walks
a few hundred home re-screens. A transport failure stores `retry_count` and
`next_try_at` (20 minutes, then 2 hours, then 8 hours; the fourth failure is
a cached miss) and the same call moves to the next candidate, up to eight
fresh failures before it stops for the next process. A call that finds no
resolved home listing in its next 50 candidates screens one new-venue name
instead, or a rolling re-screen when the venues are exhausted. Ops-monitor's
**Catalogue explorer** finding counts screens per venue and home listings by
basis. **Catalogue home re-screen stalled** warns when candidates remain and
the re-screen has not moved for 24 hours. A retry is not progress. GLEIF's
`filter[isin]` accepts a comma list, but the LEI record does not include the
ISIN, so lookups stay one ISIN per request.

Manual drill-down:

```bash
ftse-library catalogue-explore --one
ftse-library catalogue-handoff --one
```

## Local drill-down

```bash
export TRADING212_API_KEY=… TRADING212_API_SECRET=… TRADING212_ENV=live
ftse-library t212-catalogue --env live
ftse-library t212-overlay
```

## Ops-monitor staleness

Daily `collect_ops_findings` calls `check_t212_catalogue_freshness`:

| Condition | Severity | Title |
|-----------|----------|-------|
| `fetched_at.json` age ≤ **14 days** | `info` | Trading 212 catalogue fresh | `auto_fixable=false` |
| Missing / unreadable meta | `warn` | Trading 212 catalogue stale | `auto_fixable=false` — add the API secrets |
| Age **> 14 days** and meta is present | `warn` | Trading 212 catalogue stale | `auto_fixable=true` — ops-monitor dispatches this workflow when no run is active |

The dispatch is read-only metadata. It does not place orders, rememo, or start a
sprint. A soft-skip (secrets missing) leaves the warn for a human. Listed in
[ops-monitor.md](ops-monitor.md).

Human step when refresh never ran: add **`TRADING212_API_KEY`** and
**`TRADING212_API_SECRET`** to repo secrets, then dispatch the workflow or wait for
the Monday slot.
