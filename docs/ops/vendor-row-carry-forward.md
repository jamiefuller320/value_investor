# Vendor per-share row carry-forward (Yahoo EPS and average shares)

**Strategy part served:** part 2 "no sign of declining operating performance" (operating-decline gate EPS trend) and fair value / share counts on the strategy book (P1 input quality).
**Code:** `src/value_investor/vendor_row_carry_forward.py`, wired into `ingest_research_sources` and `write_fetched_statement`
**CLI:** `ftse-vendor-rows-backfill` (one-shot git backfill and drill-down)
**Ops monitor:** `check_vendor_per_share_rows` — **Vendor per-share rows on latest fiscal year (observe)**

## What happened

From about 2026-12-01 19:00 UTC Yahoo Finance stopped returning four annual income-statement rows for non-US listings: `Basic EPS`, `Diluted EPS`, `Basic Average Shares` and `Diluted Average Shares`. The raw `fundamentals-timeseries` endpoint returns empty series for them; revenue, net income, cash flow, the balance sheet and `cashflow_metrics` are unchanged, and US listings still have them. No yfinance release or repo change lines up, so it is vendor-side.

Each ingest rewrites `sources/financials_annual.json`, so every refreshed non-US file lost the rows. Readers that use them: the operating-decline gate (`EPS_LABELS`), strategy-book fair value (`SHARE_LABELS`, `EPS_LABELS`), `scoring/fcf.py` EPS growth, and the last-resort share count in `financials.py`, `ftse_pound_cap.py` and `ftse_gap_scan.py`.

## Carry-forward at ingest

On every financials write, after the quarterly merge ([`quarterly-history.md`](quarterly-history.md)):

- For each fiscal year on the **new** payload, a listed row the vendor did not return (absent, null or NaN) keeps the value the file on disk held for that year.
- A value the vendor returned is never replaced.
- A year only the old file had is not added back. A new fiscal year gets nothing: the carry-forward cannot supply EPS for a newly reported year.
- A fiscal year the previous file did not have that arrives with none of the four rows is listed under `per_share_rows_missing_new_years` (`year`, `first_fetched_at`) until the vendor returns a row for it. This is how a newly reported year without EPS is told apart from older gaps.
- Each kept value is listed in the top-level `carried_forward` array: `year`, `label`, `source_fetched_at` (the fetch that returned it), `reason: vendor_row_missing`, and `source_commit` when it came from the git backfill. The entry survives later carries and is dropped as soon as the vendor returns that row again.

This applies to any market. It also keeps the oldest-year rows that Yahoo leaves empty when a new year rolls into its four-to-five-year window, because those are also rows the previous file had for that year.

## One-shot backfill

```bash
ftse-vendor-rows-backfill                       # dry run: FTSE research then library research
ftse-vendor-rows-backfill --tickers HBR.L,BT-A.L
ftse-vendor-rows-backfill --apply               # write restored rows
ftse-vendor-rows-backfill --json
```

For each file, every (fiscal year, label) still missing takes the value from the newest git version of that file that has it, for years the current file still has. `--max-versions` defaults to 400 because hourly ingest rewrites some files dozens of times a day. A shallow clone is usable (searching newest first, a row with no version in reach stays missing); the report says `history: shallow`. A full scan of about 1,000 files takes about 25 minutes.

### 2026-12-04 run

Applied to 50 files (43 FTSE research, 7 library), 761 rows: the 42 London names that lost the rows (BT-A.L only with the 400-version walk: hourly ingest rewrote it 58 times after the outage), library outage names A17U.SI, AEM.TO, C6L.SI, OTEX.TO and WDS.AX, and oldest-year (2022) fills on BME.L, AMAT and IFX.DE (euro_stoxx50). Operating-decline gate refresh as of 2026-12-04, compared with the store before the backfill:

| | before | after | 2026-12-01 store |
| --- | --- | --- | --- |
| clear / declining / insufficient_data | 548 / 210 / 44 | 553 / 210 / 39 | 553 / 210 / 39 |
| buy-tier covered | 62 / 69 | 66 / 69 | 66 / 70 |
| names with `eps_annual` evaluable | 713 | 757 | 757 |

BARC.L, BGEO.L, ICG.L, OSB.L and SHAW.L go from `insufficient_data` back to `clear` (EPS is their only trend check because operating margin is not evaluable for financials). Every name's `eps_annual` check equals the 2026-12-01 store; no verdict differs from it.

## Ops-monitor finding

`check_vendor_per_share_rows` runs daily in `collect_ops_findings`. It reads committed FTSE and library research files (no network) and classifies each file's latest fiscal year:

- `vendor` — at least one listed row came from the latest fetch
- `carried_forward` — rows present, all carried forward
- `new_year_missing` — no rows on the latest year, which is listed in `per_share_rows_missing_new_years` (first arrived in a refetch without them)
- `missing_after_history` — older gap: no rows on the latest year although an earlier year has them, not marked as new. Yahoo often left a just-reported year without EPS for a while before the outage (AUTO.L, AO.L, BAB.L, CURY.L, ITV.L on 2026-12-01); 64 files on 2026-12-04
- `never_reported` — no rows on any year

Severity is info while names are only carried forward (42 latest years on 2026-12-04), and warn when `new_year_missing` is non-zero. Older gaps are reported as context and never warn. `auto_fixable=false`: no ingest, rememo or backfill from the finding. A latest year filled only from ESEF/UKSEF filings counts as `filled_from_xbrl`, not `vendor` and not `new_year_missing` ([xbrl-annual-eps.md](xbrl-annual-eps.md), which closed deferred **N283**). A warn now means a newly reported year that neither the vendor nor a tagged filing covers. If Yahoo restores the rows, `carried_forward` counts fall back to zero as names are refetched and the finding goes silent.
