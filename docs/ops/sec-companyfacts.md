# SEC companyfacts for US memos (L544)

US memo names (`sp500`, `nasdaq100`, `sp400`, `us_adr_asia`) get a structured
primary-filing source next to the 10-K/10-Q bodies:
`sources/sec_companyfacts.json`. It is the US analogue of Companies House
iXBRL accounts for the memo FCF basis.

**Learning question:** does SEC-filed OCF − capex agree with the Yahoo-derived
`filing_aligned` FCF basis that the FCF overlay reads on US names?

Despite its name, `filing_aligned` in `scoring/fcf.py` is computed from Yahoo
annual cash-flow rows (`financials_annual.json`), not from filings. This
instrument measures how often that matters before anything in scoring changes.

## What the source holds

From `https://data.sec.gov/api/xbrl/companyfacts/CIK##########.json`
(`research/sec_companyfacts.py`), up to five annual periods, newest first:

| Field | Concepts (first tagged wins per period) |
|-------|------------------------------------------|
| `operating_cashflow` | `us-gaap:NetCashProvidedByUsedInOperatingActivities`, `…ContinuingOperations`, `ifrs-full:CashFlowsFromUsedInOperatingActivities` |
| `capital_expenditure` | A total: `us-gaap:PaymentsToAcquirePropertyPlantAndEquipment`, `…ProductiveAssets`, IFRS PP&E purchase concepts. With no total tagged for the period, the sum of the capex lines the filer tags instead (see below) |
| `dividends_paid` | `us-gaap:PaymentsOfDividends`, `…CommonStock`, IFRS dividends paid concepts |
| `free_cashflow` | `operating_cashflow − capital_expenditure` |

Only 10-K / 20-F / 40-F facts with a 340–380 day duration count (10-Ks also
carry 3-month Q4 facts). Each value keeps `form`, `accn`, `filed` (latest
filing, so restatements win) and `first_filed` (for point-in-time use).

**Capex lines (extract version 2, 2026-12-10).** Filers without a capex total
tag separate lines. Per period, `capital_expenditure` is then the sum of
`PaymentsToAcquireOilAndGasPropertyAndEquipment` (else
`…OilAndGasProperty`), `…OtherPropertyPlantAndEquipment`,
`…OtherProductiveAssets`, `PaymentsForCapitalImprovements` and
`PaymentsToDevelopRealEstateAssets`. The `concept` field joins the parts with
` + `, and `components` lists each part with its value. Before version 2 the
first tagged line won, so the minor line was often read alone (EOG 479M other
PP&E instead of 6,594M; Yahoo 6,594M).

**Version 3 (2026-12-12, L748).** Three more standard concepts count as capex:
`PaymentsToExploreAndDevelopOilAndGasProperties` (an alternative in the oil
and gas line; APA tags nothing else, FY2025 2,740M vs Yahoo 2,766M),
`PaymentsToAcquireMachineryAndEquipment` (its own line; RL from FY2024) and,
after the PP&E-only IFRS totals, the IFRS single line
`PurchaseOfPropertyPlantAndEquipmentIntangibleAssetsOtherThanGoodwillInvestmentPropertyAndOtherNoncurrentAssets`
(SONY; it includes intangibles, as Yahoo capex does). Refetching all 282 US
memo files changed capex on those three names only.

**Still no SEC free cash flow.** Some buy-tier filers tag capex only under
their own company extension concepts, which the companyfacts API does not
publish: COP, PSX and VLO (refiners and E&P), FRT, PDD, INFY and FER. Insurers
(AIG, CB, CI, EG, PFG, PRU, TRV, WRB) tag no capex line, which is expected for
the sector. Both twin arms skip these names.

**Unit.** Each concept is read in the unit with the most annual periods
(`USD` breaks ties). 20-F filers tag their reporting currency for every year
and a USD convenience translation for recent years only. Before version 2,
`USD` was tried first, so WIT, UMC, BIDU, JD and PDD were read in USD against
Yahoo statements in INR, TWD and CNY.

`extract_version` in the file marks the rules it was built with. The
maintenance backfill treats a file from older rules as stale, like a file over
30 days old.

## How it is populated

| Path | When |
|------|------|
| `ingest_filings` (`sec_edgar` regime) | Every US memo ingest / re-ingest |
| `run_library_ingest_maintenance` | Each maintenance slot that includes a US market: up to 40 memo names per market whose file is missing or older than 30 days (missing first, `strong_buy` first). Result in the maintenance JSON under `sec_companyfacts`. Committed with library ingest artifacts |

FTSE and other regimes are untouched (dual-listed UK names still use Companies
House; no companyfacts call).

## How it is used

- Memo prompts (initial, weekly update, structured verdict, gap-fill) list the
  file as a primary source **only when it exists**, with "cite over Yahoo for
  statutory OCF − capex and dividend cover".
- Gap-fill source map: `inventory.available.sec_companyfacts` when present, and
  `sec_companyfacts` heads the US `planned_alternate_sources` catalog (ranked
  first for FCF / cash / dividend questions).
- **Live path:** scoring, `reconcile_fcf`, the FCF basis overlay, paper books
  and decision review still read Yahoo annual cash-flow for `filing_aligned`.
- **L546 observe twin (shipped):** daily ops-monitor feeds SEC
  `free_cashflow` into `reconcile_fcf(..., filing_aligned_override=…)` for US
  memo names and writes `docs/data/sec_filing_aligned_twin.json`, comparing
  policy FCF / basis / mismatch flags vs the Yahoo path. Epoch id
  `sec-filing-aligned-twin-v0`. `influences_live=false` — never edits live
  scoring, overlays, books or memos.
- **Gap classes (2026-12-09):** each twin row carries `gap` (SEC and Yahoo OCF
  and capex for the compared year, the SEC capex concept and unit) and a
  `gap_class`: `immaterial` (FCF within 2%), `yahoo_rows_missing`,
  `currency_or_scale` (OCF ratio outside 0.5–2), `capex_definition` (same OCF)
  or `ocf_definition`. `summary.gap_classes_buy_tier` counts the buy-tier
  policy changes by class, and the twin finding names the counts. First review:
  [sec-fcf-gap-review-2026-12-09.md](sec-fcf-gap-review-2026-12-09.md).

## N292 sealed fill-only arm

**Learning question:** if SEC OCF − capex filled US `filing_aligned` only where
Yahoo lacks the OCF or capex row for SEC's latest fiscal year, how many
buy-tier memos would change, and do the fills agree with Yahoo once the vendor
publishes that year?

The full twin above replaces Yahoo everywhere, so most of its deltas are capex
definition differences. This arm, like the XBRL EPS fill, only fills a gap:
where Yahoo has both rows for the year it stays on Yahoo.

Rules (`FILL_ONLY_RULES` in `sec_filing_aligned_twin.py`, sealed 2026-12-12,
epoch `sec-fill-only-twin-v0`):

| Case | Fill? |
|------|-------|
| `year_absent`: Yahoo has no row for SEC's latest fiscal year (a 10-K filed before the vendor refresh) | Yes |
| `rows_missing`: Yahoo row lacks Operating Cash Flow or Capital Expenditure (REITs with no capex row, a bare Free Cash Flow row) | Yes |
| `yahoo_rows_present` | No, Yahoo unchanged |
| `no_unit_anchor` / `unit_anchor_mismatch`: no SEC period with a Yahoo OCF for the same year, or the SEC/Yahoo OCF ratio outside 0.5–2 | No |

The unit anchor uses the newest SEC period that Yahoo also has an OCF for,
which can be the filled year itself on a `rows_missing` name.

`rules_sha256` in the store fingerprints the rules, and
`tests/test_sec_filing_aligned_twin.py` pins it. A rule change is a new epoch
id with a fresh ledger, not an edit; a store written under another epoch id
does not carry its ledger over.

**Fill ledger.** `fill_only.ledger` keeps one entry per
`market:ticker:fiscal_year` from its first fill. Once Yahoo publishes OCF and
capex for that year, the entry is scored: `agreed` when the SEC fill is within
10% of Yahoo's OCF + capex, else `disagreed`. Scored entries are kept. A
corrupt store raises (observe-failed finding) rather than wiping the ledger.

First run (2026-12-12): 30 buy-tier names filled (24 year absent, 6 rows
missing), 25 with a policy FCF change. Year-absent fills carry real news, for
example SWKS FY2026 OCF fell to 550M from 1,301M while Yahoo still serves the
FY2025 figure. On the REIT `rows_missing` fills (BXP, DOC, REG) SEC capex
includes capital improvements and development spend, so SEC FCF is far below
Yahoo's bare Free Cash Flow row; read those as a definition question, not a
Yahoo error.

Live scoring still reads Yahoo (`influences_live=false`). A live fill-only
epoch is a later, separate cold start once the ledger is thick.

## Ops findings

Daily ops-monitor (`check_sec_companyfacts_coverage`) writes
`docs/data/sec_companyfacts_coverage.json` (per-market memo / coverage /
compared / diverged counts, top 25 diverged rows).

| Title | Severity | Fires when |
|-------|----------|------------|
| **SEC filed FCF diverges from Yahoo basis on US buy-tier** | info (1–2 names), warn (≥3) | Latest SEC OCF − capex vs Yahoo `filing_aligned` for the same fiscal-year label differ by >25% (`\|sec − yahoo\| / max`) on a buy-tier memo name |
| **SEC companyfacts coverage below target on US memos** | info | Under 80% of US memo names have the file |
| **SEC companyfacts coverage observe failed** | warn | The refresh raised |
| **SEC filing_aligned twin would change reconcile_fcf policy on US buy-tier** | info (1–2 names), warn (≥3) | L546 twin: feeding SEC into `reconcile_fcf` `filing_aligned` would change policy FCF/basis or mismatch flags vs Yahoo on a buy-tier memo (`docs/data/sec_filing_aligned_twin.json`) |
| **SEC fill-only twin would fill missing Yahoo cash-flow rows on US buy-tier** | info | N292 arm fills at least one buy-tier name; names the split, policy changes and ledger counts |
| **SEC filing_aligned twin observe failed** | warn | The twin refresh raised |

`auto_fixable=False`. Some divergence is definitional: Yahoo capex can include
capitalised software or intangibles, while this source is PP&E only. Read the
named filings before treating a gap as a Yahoo error.

Coverage still under target a week after merge means the maintenance backfill
is not running for US markets (check the stagger cursor) or CIKs are not
resolving (`failed` reasons in the maintenance JSON).

## Promotion gate (live path still later)

**Shipped (L546 observe twin):** SEC values already enter the US
`filing_aligned` *slot* inside `reconcile_fcf` on an observe twin
(`influences_live=false`). That is the epoch/twin path — not a silent live edit.

**Still later (live cold-start):** flipping live Yahoo `filing_aligned` to SEC
would change US shard buy-tier and epoch-0 books. Do that only as a named
cold-start / capital epoch after twin evidence is thick (coverage ≥80% already
met; prefer several weekly twin snapshots naming buy-tier policy deltas). Follow-on
defer tracks the live flip.
