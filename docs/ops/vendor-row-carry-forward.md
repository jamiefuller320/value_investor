# Vendor row carry-forward (Yahoo annual statement rows)

**Strategy part served:** part 2 "no sign of declining operating performance" (operating-decline gate EPS, revenue, margin and FCF trends) and fair value / share counts on the strategy book (P1 input quality).
**Code:** `src/value_investor/vendor_row_carry_forward.py`, wired into `ingest_research_sources` and `write_fetched_statement`
**CLI:** `ftse-vendor-rows-backfill` (one-shot git backfill and drill-down)
**Ops monitor:** `check_vendor_per_share_rows`: **Vendor per-share rows on latest fiscal year (observe)** and **Gate fields missing on newly reported fiscal year (holdings / buy tier)**

## What happened

From about 2026-12-01 19:00 UTC Yahoo Finance stopped returning four annual income-statement rows for non-US listings: `Basic EPS`, `Diluted EPS`, `Basic Average Shares` and `Diluted Average Shares`. The raw `fundamentals-timeseries` endpoint returns empty series for them; revenue, net income, cash flow, the balance sheet and `cashflow_metrics` are unchanged, and US listings still have them. No yfinance release or repo change lines up, so it is vendor-side.

Each ingest rewrites `sources/financials_annual.json`, so every refreshed non-US file lost the rows. Readers that use them: the operating-decline gate (`EPS_LABELS`), strategy-book fair value (`SHARE_LABELS`, `EPS_LABELS`), `scoring/fcf.py` EPS growth, and the last-resort share count in `financials.py`, `ftse_pound_cap.py` and `ftse_gap_scan.py`.

Yahoo can drop any other field the same way (owner, 2026-12-05): a refresh must never destroy data we already hold, and newly missing data is flagged. The carry-forward therefore covers every annual row, not only the four.

## Carry-forward at ingest

On every financials write, after the quarterly merge ([`quarterly-history.md`](quarterly-history.md)) and after XBRL fills are stripped from the previous file ([`xbrl-annual-eps.md`](xbrl-annual-eps.md)):

- **Scope.** Every row of the annual sections `income_statement`, `balance_sheet` and `cash_flow`. `cashflow_metrics` is a set of latest-year scalars, not year-keyed, so it is out of scope. Quarterly sections are out of scope: Yahoo legitimately rolls quarters, and the quarterly merge already keeps older periods.
- For each fiscal year on the **new** payload, a row the vendor did not return (absent, null or NaN) keeps the value the file on disk held for that year.
- A value the vendor returned is never replaced.
- A year only the old file had is not added back: Yahoo rolls its oldest column off, which is expected. A new fiscal year gets nothing.
- **Empty section or fetch.** When a whole annual section comes back empty while the others still report years, the years the other sections report stand in, so the section is kept for those years (`section_missing` on the year summary). When every annual section is empty (the fetch failed), the previous years are kept.
- Each kept value is listed in the top-level `carried_forward` array: `year`, `label`, `section`, `source_fetched_at` (the fetch that returned it), `missing_since` (the fetch that first omitted it), `reason: vendor_row_missing`, and `source_commit` when it came from the git backfill. The entry survives later carries and is dropped as soon as the vendor returns that row again. Entries written before 2026-12-05 have no `section`; they are read as `income_statement`.
- **Year summary.** Each section and year with carried rows gets one `carried_forward_years` entry: `previous_rows` (populated rows the old file had), `carried`, `oldest_year` (the oldest year of the fetch), and:
  - `new_vendor_labels`: labels the vendor returned for that year that the old file did not have. This is a possible rename (for example `Operating Cash Flow` disappearing as `Cash Flow From Continuing Operating Activities` appears). The old label is still carried; no mapping is attempted. The carried entries get `possible_rename: true`. The label list is kept on later refetches while it is still returned.
  - `bulk_drop: true` when more than 60% of the year's populated rows (at least 5) went missing at once, which is likely a vendor outage. The carried entries get `bulk_drop: true` too. The oldest fetched year is exempt because Yahoo's oldest column is routinely thin (about 70% of files on 2026-12-05). A missing section is not exempt.
- **New years.** A fiscal year the previous file did not have is listed under `fiscal_years_first_fetched` (`year`, `first_fetched_at`). If it arrives with none of the four per-share rows it is also listed under `per_share_rows_missing_new_years` until the vendor returns one. This is how a newly reported year is told apart from older gaps.

XBRL fills (`filled_from_xbrl`) are stripped from the previous file before the carry and re-applied afterwards, so an XBRL value is never carried as a vendor row and vendor or carried values always win over XBRL.

This applies to any market. It also keeps the oldest-year rows that Yahoo leaves empty when a new year rolls into its four-to-five-year window, because those are also rows the previous file had for that year.

## One-shot backfill

```bash
ftse-vendor-rows-backfill                          # dry run: every annual row, FTSE research then library
ftse-vendor-rows-backfill --since 2026-11-25       # only read git versions committed since that date
ftse-vendor-rows-backfill --tickers HBR.L,BT-A.L
ftse-vendor-rows-backfill --per-share-only         # the four EPS / average-share rows only
ftse-vendor-rows-backfill --apply                  # write restored rows
ftse-vendor-rows-backfill --json                   # restored rows by section and label
```

For each file, every (section, fiscal year, label) still missing takes the value from the newest git version of that file that has it, for years the current file still has. Each history version is stripped of XBRL fills first. `--max-versions` defaults to 400 because hourly ingest rewrites some files dozens of times a day. Without `--since` every version up to that cap is read (there is no early stop over an open field set), so prefer `--since` for a sweep. A shallow clone is usable (searching newest first, a row with no version in reach stays missing); the report says `history: shallow`.

### 2026-12-04 run

Applied to 50 files (43 FTSE research, 7 library), 761 rows: the 42 London names that lost the rows (BT-A.L only with the 400-version walk: hourly ingest rewrote it 58 times after the outage), library outage names A17U.SI, AEM.TO, C6L.SI, OTEX.TO and WDS.AX, and oldest-year (2022) fills on BME.L, AMAT and IFX.DE (euro_stoxx50). Operating-decline gate refresh as of 2026-12-04, compared with the store before the backfill:

| | before | after | 2026-12-01 store |
| --- | --- | --- | --- |
| clear / declining / insufficient_data | 548 / 210 / 44 | 553 / 210 / 39 | 553 / 210 / 39 |
| buy-tier covered | 62 / 69 | 66 / 69 | 66 / 70 |
| names with `eps_annual` evaluable | 713 | 757 | 757 |

BARC.L, BGEO.L, ICG.L, OSB.L and SHAW.L go from `insufficient_data` back to `clear` (EPS is their only trend check because operating margin is not evaluable for financials). Every name's `eps_annual` check equals the 2026-12-01 store; no verdict differs from it.

### 2026-12-05 wider run

`ftse-vendor-rows-backfill --since 2026-11-25` over all 1,023 research files (about 9 minutes; `git log` per path dominates) found 16 rows lost since 2026-11-25 on 4 files, all outside the per-share set, and applied them:

| Name | Restored |
| --- | --- |
| RL (sp500) | `Working Capital` FY2023–FY2026, `Pretax Income` FY2026, `Sale Of Investment` FY2026 |
| IGG.L | `Selling And Marketing Expense` FY2022–FY2025 |
| 5E2.SI (sti) | `Change In Other Current Assets` FY2022, FY2023, FY2025 |
| OTEX.TO (tsx60) | `Cash Flow From Continuing Operating Activities` FY2023–FY2025 (an operating-cash-flow alias; equals the same-year `Operating Cash Flow`) |

No gate verdict depends on these rows: each file still had the primary label of every gate field. The per-share rows were already restored on 2026-12-04, so nothing else was missing.

## Ops-monitor findings

`check_vendor_per_share_rows` runs daily in `collect_ops_findings`. It reads committed FTSE and library research files (no network).

**Vendor per-share rows on latest fiscal year (observe)** classifies each file's latest fiscal year by its per-share rows:

- `vendor`: at least one listed row came from the latest fetch
- `carried_forward`: rows present, all carried forward
- `new_year_missing`: no rows on the latest year, which is listed in `per_share_rows_missing_new_years` (first arrived in a refetch without them)
- `missing_after_history`: older gap. No rows on the latest year although an earlier year has them, not marked as new. Yahoo often left a just-reported year without EPS for a while before the outage (AUTO.L, AO.L, BAB.L, CURY.L, ITV.L on 2026-12-01); 64 files on 2026-12-04
- `never_reported`: no rows on any year

The same finding reports carried-forward annual rows of any field: the total and file count, counts by section, rows on the oldest fetched year, the top labels (`section:label`), years flagged `bulk_drop` and years with `new_vendor_labels` (possible renames).

Severity is info while names are only carried forward, and warn when `new_year_missing` is non-zero. Older gaps are reported as context and never warn. A latest year filled only from ESEF/UKSEF filings counts as `filled_from_xbrl`, not `vendor` and not `new_year_missing` ([xbrl-annual-eps.md](xbrl-annual-eps.md), which closed deferred **N283**). If Yahoo restores the rows, `carried_forward` counts fall back to zero as names are refetched and the finding goes silent.

**Gate fields missing on newly reported fiscal year (holdings / buy tier)**, warn: a holding or buy-tier name (FTSE and library, every market: `p1_targets(esef_only=False)`) whose newly reported latest fiscal year has no value, from any source, for a field the gates read that the previous year had. "Newly reported" means the year is listed under `fiscal_years_first_fetched` or `per_share_rows_missing_new_years`. Carried and XBRL-filled values count as present. The fields come from the readers' label constants (`gate_field_groups`), so a new alias in a reader is picked up without editing this check:

| Field | Labels from |
| --- | --- |
| `eps` | `operating_decline_gate.EPS_LABELS`, `scoring.fcf` basic / diluted EPS labels |
| `average_shares` | `strategy_book_fair_value.SHARE_LABELS` |
| `revenue` | `operating_decline_gate.REVENUE_LABELS`, `scoring.fcf._REVENUE_LABELS`, `financials` `total_revenue` |
| `operating_income` | `operating_decline_gate.OPERATING_INCOME_LABELS`, `financials` `operating_income` |
| `net_income` | `financials` `net_income` |
| `free_cash_flow` | `operating_decline_gate.FCF_LABEL`, `scoring.fcf._FREE_CASHFLOW_LABELS` |
| `operating_cash_flow` | `operating_decline_gate.OPERATING_CASHFLOW_LABEL`, `scoring.fcf._OPERATING_CASHFLOW_LABELS`, `financials` `operating_cashflow` |
| `capex` | `operating_decline_gate.CAPEX_LABEL`, `scoring.fcf._CAPEX_LABELS` |
| `shares_outstanding` | `ftse_pound_cap._SHARE_FIELDS`, `financials` `shares_outstanding` |

Requiring the field on the previous year keeps names that never report a field (banks without operating income or capex) out of the warn. On 2026-12-05 the warn is silent: no newly reported year has arrived among the 418 targets since the marks started. As context, if every latest year counted as new, 24 names would be listed, mostly `average_shares` where the latest year has XBRL EPS but no share count.

All findings are `auto_fixable=false`: no ingest, rememo or backfill from the finding.

### Triage of the gate-field warn

1. Open the name's `financials_annual.json`. Check `carried_forward_years` for the latest year: a `bulk_drop` or `section_missing` on another year of the same file points to a vendor outage, so wait for the next refetch.
2. If the previous year's label is gone and `new_vendor_labels` lists a near-synonym, it is a rename. Add the new label to the reader's constant (the warn picks it up automatically).
3. Otherwise check the filing. EPS and share counts may come from XBRL (`ftse-xbrl-eps coverage --json`). Other fields stay missing until the vendor returns them, and the gates read them as missing (fail closed).
