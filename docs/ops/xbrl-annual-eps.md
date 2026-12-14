# Annual EPS from ESEF / UKSEF XBRL filings

**Strategy part served:** part 2, "no sign of declining operating performance"
(the operating-decline gate reads annual EPS trends) and strategy-book fair
value (EPS and weighted share counts). P1: input quality for names Investment
actually uses.

## Why

Since 2026-12-01 ~19:00 UTC Yahoo Finance no longer returns the annual
income-statement rows `Basic EPS`, `Diluted EPS`, `Basic Average Shares` and
`Diluted Average Shares` for non-US listings (HBR.L, TSCO.L, BARC.L, SAP.DE
checked; US names unaffected). Revenue, net income, cash flow and the balance
sheet still arrive. Vendor carry-forward (`vendor_row_carry_forward`, when
merged) keeps values fetched before the outage, but a newly reported fiscal
year arrives with no EPS at all.

The free [filings.xbrl.org](https://filings.xbrl.org) JSON API indexes the
ESEF / UKSEF iXBRL annual reports of UK main-market and EEA issuers since
FY2021. These are the issuer's own tagged figures.

## What it does

Module `src/value_investor/research/xbrl_annual_eps.py`, CLI `ftse-xbrl-eps`.

1. **Targets, in P1 order.** Strategy-book open positions and the feeder paper
   fund (`decision_input_inventory.json` holdings, `strategy_book_observe.json`
   open primary episodes in ESEF markets), then FTSE buy tier, then buy tier in
   ESEF library markets (`library_decision_input_inventory.json`: aex, aim,
   atx, bel20, cac40, dax, euro_stoxx50, ftse_mib, ftse_smallcap, ibex35,
   iseq20, omxs30, psi20).
2. **Need.** Only the newest three fiscal years in `financials_annual.json`
   with no vendor or carried-forward EPS. A name whose vendor rows are complete
   makes no request.
3. **LEI.** Cached in the per-ticker source file. First resolve: shared
   `docs/data/library/issuer_identifiers.json`, then a scored filings.xbrl.org
   name search (`ilike`), then one GLEIF lookup. The filer's name must share a
   significant word with the company name. Unresolved names retry after 14 days.
4. **Filings.** Lists the entity's filings (newest first, one per period end)
   and downloads the xBRL-JSON (gzip, ~0.5 MB on the wire) only for filings that
   cover a still-missing year, at most two per name per run. A filing reports
   its own year and the prior year as a comparative. The filings list is
   rechecked daily while a needed year is uncovered, weekly otherwise.
   **French issuers (AMF package).** filings.xbrl.org can lag French ESEF
   filings by months (Pernod Ricard FY2026: filed with the AMF 2026-09-16,
   still unindexed in December). When a needed year is still uncovered after
   the filings.xbrl.org pass and the name is AMF-eligible (`.PA`, or a cached
   French LEI), `research/esef_ixbrl.py` queries the AMF / DILA open-data feed
   for annual-report records (`002002` / `003000`, matched with `search()`
   because packages are multi-tagged `["300005", "003000"]`) whose document is
   an ESEF report package (`.xbri` / `.zip`, at most 250 MB). It downloads the
   newest one inside the same two-download budget, reads the `ix:nonFraction`
   facts for the concepts below from the package's `reports/` document (ixt
   comma / dot decimals, `scale`, `sign`; contexts give the period and explicit
   members; a fact whose entity is not the cached LEI is dropped) and stores
   the extract in `filings` with `source: amf_esef_package` and
   `fxo_id: amf:<uin>`. Each package is downloaded once. Once filings.xbrl.org
   lists the same period, its filing replaces the AMF extract.
5. **Extract.** Facts with no extra dimensions (`concept`, `entity`, `period`,
   `unit` only) and a 340–380 day duration:
   `ifrs-full:BasicEarningsLossPerShare`, `DilutedEarningsLossPerShare`,
   `BasicAndDilutedEarningsLossPerShare`, `WeightedAverageShares`,
   `AdjustedWeightedAverageShares`,
   `ProfitLossAttributableToOrdinaryEquityHoldersOfParentEntity`,
   `ProfitLossAttributableToOwnersOfParent`. The fiscal-year label is the
   period-end year (xBRL-JSON ends are exclusive at midnight, so
   `2026-03-01T00:00:00` is FY ending 28 Feb 2026, label `2026`, matching
   Yahoo). When a filing tags a concept only under a single
   "reported / statutory" member (Vistry FY2025 tags EPS only under
   `Reportedmeasuresmember`), that fact is used as a fallback and the member
   is recorded in `concept` (`…|vistrygroupplc:Reportedmeasuresmember`);
   adjusted / underlying / segment members are never used. Only the small
   per-year extract is stored, in `sources/xbrl_annual_eps.json`; the full
   JSON is not kept. `extract_version` in the extract forces a re-read when
   the extraction rules change.
6. **Fill.** `apply_xbrl_eps_fills` fills a row only when it is absent, null or
   NaN after vendor carry-forward, and only for fiscal years the file already
   has. Vendor values always win. Each fill is listed under `filled_from_xbrl`
   with `year`, `label`, `value`, `basis`, `concept`, `currency`, `source_url`
   (xBRL-JSON, or the AMF package URL), `fxo_id` and `filing_period_end`.

### Basis

| `basis` | Meaning |
|---------|---------|
| `xbrl_tagged` | The filing tags the value as a plain numeric fact (Tesco, Barclays). |
| `results_text_validated` | No usable XBRL EPS for the year. `Basic EPS` read from the company's results text (see [Results-text fallback](#results-text-fallback)). The entry adds `body`, `quote`, `prior_vendor_eps` and `estimate`. |
| `xbrl_derived_profit_over_shares` | EPS not tagged (Harbour Energy tags it only inside the EPS note text). `Basic EPS` = profit to ordinary equity holders of the parent (else to all owners of the parent) ÷ weighted average shares. `derived_basis` says which share count: `xbrl_weighted_average_shares` (tagged) or `yahoo_balance_sheet_ordinary_shares_year_end` (Yahoo balance-sheet `Ordinary Shares Number`, a year-end count, so an approximation). With neither, the row stays missing. Derived rows fill `Basic EPS` only; share-count rows are filled only from tagged facts. |

### Units

Yahoo's convention is reporting currency per share (Tesco FY2026 `0.275` GBP,
Harbour FY2025 `-0.15` USD). ESEF facts use the same unit
(`iso4217:GBP/xbrli:shares`), so no conversion is needed and readers
(`operating_decline_gate.EPS_LABELS`, `strategy_book_fair_value.SHARE_LABELS`,
`scoring/fcf.py`, `ftse_pound_cap`, `financials.py`) are unchanged. A filing
that tags EPS in pence (`GBX`) is divided by 100.

Some UK filers tag pence values under a `GBP` unit (Vistry FY2024 tags basic
EPS `22.0` "GBP"). Each value is classified against an implied EPS (Yahoo net
income ÷ balance-sheet `Ordinary Shares Number`): ratio 0.5–2 is major units,
50–200 is minor units. Fills are scaled to the file's own vendor convention
(major when the file has no vendor EPS to judge by). A scaled fill keeps the
filed number in `xbrl_value` and sets `scaled_to_vendor_units`. A value that
fits neither class (for example Anglo-Eastern, where Yahoo's share count is
10× too high) is written as filed.

### Cross-checks

A year is skipped (listed under `xbrl_fill_skipped`) when:

- the file records a reporting currency that differs from the filing's, or
- XBRL profit and Yahoo net income for the same year differ by more than a
  factor of 2.5 (or have opposite signs).

### Results-text fallback

Added 2026-12-09 for names with no ESEF / UKSEF filing (AIM: Pan African
Resources, Kingswood) or whose newest annual report is not indexed yet
(Barratt Redrow FY2026). Module
`src/value_investor/research/results_text_eps.py`; no network. It reads the
results announcements the research ingest already stored in
`sources/filings/bodies/*.txt`:

- the sentence form "Earnings per share (EPS) up 145.8% to US 17.60 cents per
  share (FY25: US 7.16 cents per share)" and
- the table-row form "Basic earnings per share (pence) 17.1 13.6".

Labels with adjusted, headline, underlying, diluted, core, normalised,
pro forma, comparable, recurring or cash are ignored. A reading is kept only
when both checks pass:

1. The quoted prior-year figure is within 1.5% of the vendor's own prior-year
   `Basic EPS`. This also sets the unit (pence and cents ÷100, then the file's
   vendor scale).
2. The current figure is within 20% of vendor current-year net income ÷ shares.
   Shares are the balance-sheet `Ordinary Shares Number`, otherwise the prior
   year's `Basic Average Shares`. This check rejects half-year figures.

If the readings for a year disagree by more than 1%, nothing is kept. Kept and
skipped years (with a `reason`) go to `sources/results_text_eps.json`, which
is rewritten only when its content changes and deleted once no year needs it.
`load_xbrl_eps_source` merges it as `results_text`. `apply_xbrl_eps_fills`
fills `Basic EPS` from it only when no EPS row (vendor, carry-forward or XBRL)
is usable for that year. The fill goes under `filled_from_xbrl` with basis
`results_text_validated`, so every rewrite strips it and re-applies it like an
XBRL fill. `years_missing_eps` still counts the year, so a tagged XBRL value or
a vendor value replaces it once one appears. The scheduled `ftse-xbrl-eps run`
re-reads the bodies for every attempted name after its XBRL step.

Back-test on 2026-12-09 against the 30 P1 names whose latest year has vendor
EPS and a kept reading: 29 match within 2%. CAP.PA FY2025 reads 9.70 (the
company's figure) against Yahoo's 9.46; the prior year matches. First fills:
PAF.L FY2026 0.176, BTRW.L FY2026 0.171, KGH.L FY2026 0.054.

### Rewrites keep fills honest

Research ingest (`ingest_research_sources`) and the statement fetch
(`ftse_statement_fetch.write_fetched_statement`) call `strip_xbrl_fills` on the
previous file before any vendor carry-forward, then `apply_xbrl_eps_fills` from
the per-ticker extract. An XBRL value is therefore never kept as if the vendor
had returned it, and a derived value is replaced once a tagged one or a vendor
value appears. Since 2026-12-05 the carry-forward covers every annual row
(income statement, balance sheet, cash flow), not only the four per-share rows;
the order strip, carry, fill is unchanged. The git backfill (`ftse-vendor-rows-backfill`) strips XBRL fills
from each history version before restoring rows, and `vendor_row_status`
reports an XBRL-only latest year as `filled_from_xbrl`, never as `vendor`
([vendor-row-carry-forward.md](vendor-row-carry-forward.md)).

## Schedule

| Where | Command | Budget |
|-------|---------|--------|
| `ingest-loop.yml`, before the ingest loop (weekdays 07:05 and 10:05 UTC, Saturday 20:05 and 23:05 UTC) | `ftse-xbrl-eps run --scope ftse --max-tickers 60 --max-runtime-seconds 600 --summary-path docs/data/xbrl_annual_eps.json` | 12 min, `continue-on-error` |
| `library-ingest-maintenance.yml`, after the hunt | `ftse-xbrl-eps run --scope library --max-tickers 40 --max-runtime-seconds 600 --summary-path docs/data/library/xbrl_annual_eps_library.json` | 12 min, `continue-on-error` |

Requests are throttled to one a second. Any failure is soft: the previous
extract is kept and the name is retried next run.

## Ops monitor

`check_annual_eps_sources` (daily, before the operating-decline gate; no
network):

- **Annual EPS sources on holdings and buy tier (observe)**, info: latest-year
  EPS by source (vendor, carry-forward, XBRL tagged, XBRL derived, results
  text, missing) and
  the number of rows filled from XBRL or carried forward.
- **Annual EPS missing on latest fiscal year (holdings / buy tier)**, warn: a
  target name with no EPS on its latest fiscal year from any source. The gate
  then reads EPS as missing and fails closed.
- **Annual EPS source check failed**, warn: the check itself raised.

All are `auto_fixable=false`: no rememo, ingest spray or eng task from the
finding. The scheduled pass already retries daily.

### Triage of the warn

1. `ftse-xbrl-eps coverage --json`: each missing row shows `xbrl_status`.
2. `lei_unresolved`: the name search missed. Add the LEI to
   `docs/data/library/issuer_identifiers.json` (`save_issuer_identity`), then
   `ftse-xbrl-eps run --ticker T --force`.
3. `ok` but still missing: the newest annual report is not indexed yet (UK
   filers appear weeks after publication), or it tags neither EPS nor profit
   with a share count. Wait for the index; check `filings` in the source file.
   French names also try the AMF package; no `amf_esef_package` row in
   `filings` means the AMF feed has no package for the year yet.
4. AIM and non-EEA names usually have no ESEF filing. The results-text
   fallback fills them when a stored results announcement passes both checks;
   `sources/results_text_eps.json` → `skipped` gives the reason otherwise
   (`no_net_income_estimate`: Yahoo has no net income for the year either;
   `no_validated_reading`: no stored announcement states the year with a
   matching prior year).

## CLI

```bash
ftse-xbrl-eps run --scope ftse|library|all [--ticker T.L] [--force] [--json]
ftse-xbrl-eps coverage --scope all --json   # no network
```
