# SEC vs Yahoo free-cash-flow gaps on US buy-tier names (review 2026-12-09)

**Strategy part served:** part 1, "cheap on fundamentals". The FCF overlay
reads `filing_aligned` FCF on US names. P1 input quality: this pack is for
the owner's decision on whether, and how, SEC companyfacts should replace
Yahoo in that slot. Nothing here changes the live path.

**Source:** L546 observe twin `sec-filing-aligned-twin-v0`
(`docs/data/sec_filing_aligned_twin.json`, ops finding **SEC filing_aligned
twin would change reconcile_fcf policy on US buy-tier**), rebuilt on
2026-12-09 from committed library memos. Background and promotion gate:
[sec-companyfacts.md](sec-companyfacts.md).

## Summary

The twin reports 61 US buy-tier memo names (of 256 compared) where feeding SEC
OCF − PP&E capex into `reconcile_fcf` would change policy FCF, basis or the
mismatch flags. Splitting each gap into operating cash flow and capex shows
what those 61 actually are:

| Why they differ (`gap.gap_class`) | Names | Which side looks right |
|---|---:|---|
| `immaterial` (FCF within 2%) | 12 | Either; the change is rounding |
| `yahoo_rows_missing` (no Yahoo OCF or capex row for the year) | 12 | SEC: Yahoo falls back to a bare FCF row (FY2026 names) or to OCF with no capex (REITs) |
| `currency_or_scale` (SEC/Yahoo OCF ratio outside 0.5–2) | 4 | Yahoo: the SEC side is wrong (see below) |
| `capex_definition` (same OCF, capex differs) | 31 | Depends on the name; a few SEC picks are too narrow |
| `ocf_definition` (OCF differs by more than 2%) | 2 | Read the filing |

Since 2026-12-09 the twin stores this split on every row (`gap`) and as
`summary.gap_classes_buy_tier`, and the daily finding names the counts.

## What the classes show

1. **`currency_or_scale` is an SEC extraction bug.** WIT, UMC, BIDU and JD
   file 20-Fs in INR, TWD and CNY and also tag the latest year in USD as a
   convenience translation. `sec_companyfacts._currency_units` tries `USD`
   first, so the latest period is read in USD while Yahoo's statements (and
   prices) are in the local currency. The SEC/Yahoo OCF ratios are about
   1/85, 1/33, 1/7 and 1/7, which are the exchange rates. A live switch would
   cut these names' FCF by those factors. The fix is to prefer the unit with
   the most annual facts (the reporting currency).
2. **`yahoo_rows_missing` is where SEC is clearly better.** Eight FY2026
   names (AAPL, ACN, COR, CPRT, DRI, FICO, JBL, TSN) have no Yahoo OCF or capex
   row for the newest year, so Yahoo uses its bare `Free Cash Flow` row (AAPL
   98,767M vs SEC 145,097M − 9,041M). Four names (the REITs BXP, DOC and O, and FTV) have no Yahoo
   capex row, so Yahoo's FCF is just OCF; SEC subtracts capital improvements.
   This is the same vendor-row gap as the annual EPS outage
   ([xbrl-annual-eps.md](xbrl-annual-eps.md)).
3. **`capex_definition` splits three ways.**
   - Yahoo's capex is wider than PP&E: FANG (9,461M vs 5,938M; most likely
     oil and gas property acquisitions), GM (25,096M vs 9,303M; most likely
     GM Financial leased vehicles), JKHY and ADP (most likely capitalised
     software). Check the cash-flow statement in each 10-K to confirm. For a
     value view, SEC's PP&E-only figure is closer to maintenance capex on
     these, but it is a definition choice, not an error.
   - The SEC pick is too narrow: EOG (`PaymentsToAcquireOtherPropertyPlantAndEquipment`
     479M vs 6,594M), CPT (2M vs 440M), INVH and HST (`PaymentsForCapitalImprovements`
     only). "First tagged concept wins" takes a minor line when the main capex
     line uses a concept not on the list. A live switch would overstate FCF on
     these names.
   - The reverse also happens: EXR's Yahoo capex is 21M against SEC
     `PaymentsToAcquireProductiveAssets` 562M.
   - Small definition gaps (TMUS, CMCSA, RTX, IBM and most others, under 25%):
     either side is defensible.
4. **`ocf_definition`:** DLTR (FY2026 OCF 2,191M vs 2,534M; the Family Dollar
   sale splits continuing and total operations) and FIS (2,608M vs 2,816M,
   plus a 154M vs 989M capex gap). Read the 10-K before choosing.

## Recommendation

Do not switch the live `filing_aligned` slot to SEC as a whole yet. The four
ADRs would be wrong by a currency factor, and the narrow capex picks would
overstate FCF on names such as EOG and CPT. Three narrower steps would make a
later cold-start cleaner:

1. Fix the SEC unit choice (prefer the reporting currency) and widen the capex
   concept list or sum the PP&E lines, then let the twin re-run. Observe-only;
   no live change.
2. Consider SEC only where Yahoo rows are missing (`yahoo_rows_missing`), as
   a fill like the XBRL EPS fill. That is still a live-path input change, so
   it would arrive as a sealed twin or epoch, not an edit.
3. Leave `capex_definition` names on Yahoo until the twin records whether the
   policy change moves a buy-tier signal. The twin measures FCF and flags, not
   signals.

## Update 2026-12-10: step 1 done (N291)

The SEC extractor now reads the reporting currency and sums the capex lines
when no total is tagged (extract version 2,
[sec-companyfacts.md](sec-companyfacts.md#how-it-is-populated)). All 282 US
memo files were refetched. Effect on the 282 files:

- 6 now read in the reporting currency (WIT, UMC, BIDU, JD, and PDD, which is in two markets).
- 12 changed capex. EOG (6,594M) and HST (644M) now match Yahoo exactly;
  CPT, UDR and VZ are within 3%. INCY, REG, ROP, TWLO and VZ had no SEC FCF
  before and now do.
- 11 picked up a newer filed fiscal year; 253 are unchanged.

Twin on buy-tier policy changes, before → after: 62 → 74 names. By class:
`currency_or_scale` 4 → 0, `capex_definition` 31 → 32, `immaterial` 13 → 18,
`yahoo_rows_missing` 12 → 22, `ocf_definition` 2 → 2. The rise comes from the
names now compared and the newer fiscal years, which Yahoo often lacks rows
for. That is the trigger for step 2 (N292). The table below is the 2026-12-09
snapshot.

## All 61 names

Values in millions of the SEC unit (`Unit`). Yahoo capex is shown as a
positive spend. "Flags change" lists the `reconcile_fcf` flags that differ
between the two paths.

### immaterial (12)

| Name | Market | FY | Unit | SEC FCF | Yahoo FCF | SEC OCF | Yahoo OCF | SEC capex | Yahoo capex | SEC capex concept | Flags change |
|---|---|---|---|---:|---:|---:|---:|---:|---:|---|---|
| KIM | sp500 | 2025 | USD | 1,102 | 1,120 | 1,120 | 1,120 | 18 | – | `PaymentsToAcquirePropertyPlantAndEquipment` | – |
| TTD | sp500 | 2025 | USD | 796 | 783 | 993 | 993 | 197 | 210 | `PaymentsToAcquirePropertyPlantAndEquipment` | – |
| ADSK | nasdaq100 | 2026 | USD | 2,409 | 2,376 | 2,452 | 2,452 | 43 | 76 | `PaymentsToAcquirePropertyPlantAndEquipment` | – |
| RMD | sp500 | 2026 | USD | 1,650 | 1,629 | 1,806 | 1,806 | 156 | 177 | `PaymentsToAcquirePropertyPlantAndEquipment` | – |
| KDP | nasdaq100 | 2025 | USD | 1,505 | 1,488 | 1,991 | 1,991 | 486 | 503 | `PaymentsToAcquirePropertyPlantAndEquipment` | – |
| IFF | sp500 | 2025 | USD | 256 | 254 | 850 | 850 | 594 | 596 | `PaymentsToAcquirePropertyPlantAndEquipment` | – |
| INTU | sp500 | 2026 | USD | 8,663 | 8,617 | 8,838 | 8,838 | 175 | 221 | `PaymentsToAcquirePropertyPlantAndEquipment` | – |
| DOV | sp500 | 2025 | USD | 1,118 | 1,113 | 1,338 | 1,334 | 220 | 220 | `PaymentsToAcquirePropertyPlantAndEquipment` | – |
| NRG | sp500 | 2025 | USD | 766 | 765 | 1,913 | 1,913 | 1,147 | 1,148 | `PaymentsToAcquirePropertyPlantAndEquipment` | – |
| WYNN | sp500 | 2025 | USD | 692 | 692 | 1,353 | 1,353 | 660 | 661 | `PaymentsToAcquirePropertyPlantAndEquipment` | – |
| CF | sp500 | 2025 | USD | 1,802 | 1,801 | 2,752 | 2,752 | 950 | 951 | `PaymentsToAcquirePropertyPlantAndEquipment` | – |
| BDX | sp500 | 2025 | USD | 2,670 | 2,671 | 3,430 | 3,431 | 760 | 760 | `PaymentsToAcquirePropertyPlantAndEquipment` | – |

### yahoo_rows_missing (12)

| Name | Market | FY | Unit | SEC FCF | Yahoo FCF | SEC OCF | Yahoo OCF | SEC capex | Yahoo capex | SEC capex concept | Flags change |
|---|---|---|---|---:|---:|---:|---:|---:|---:|---|---|
| DOC | sp500 | 2025 | USD | 357 | 1,252 | 1,252 | 1,252 | 895 | – | `PaymentsToAcquireProductiveAssets` | filing_screen_mismatch, fcf_divergence_flagged, divergence_flagged |
| FICO | sp500 | 2026 | USD | 1,070 | 739 | 1,072 | – | 2 | – | `PaymentsToAcquirePropertyPlantAndEquipment` | – |
| TSN | sp500 | 2026 | USD | 1,663 | 1,177 | 2,433 | – | 770 | – | `PaymentsToAcquirePropertyPlantAndEquipment` | – |
| AAPL | nasdaq100 | 2026 | USD | 136,056 | 98,767 | 145,097 | – | 9,041 | – | `PaymentsToAcquirePropertyPlantAndEquipment` | – |
| BXP | sp500 | 2025 | USD | 1,028 | 1,245 | 1,245 | 1,245 | 217 | – | `PaymentsForCapitalImprovements` | fcf_divergence_flagged |
| COR | sp500 | 2026 | USD | 3,881 | 3,207 | 4,790 | – | 910 | – | `PaymentsToAcquirePropertyPlantAndEquipment` | – |
| JBL | sp500 | 2026 | USD | 1,374 | 1,172 | 2,002 | – | 628 | – | `PaymentsToAcquirePropertyPlantAndEquipment` | – |
| FTV | sp500 | 2025 | USD | 978 | 1,083 | 1,083 | 1,083 | 105 | – | `PaymentsToAcquirePropertyPlantAndEquipment` | – |
| DRI | sp500 | 2026 | USD | 1,119 | 1,027 | 1,853 | – | 734 | – | `PaymentsToAcquirePropertyPlantAndEquipment` | – |
| ACN | sp500 | 2026 | USD | 11,621 | 10,874 | 12,363 | – | 743 | – | `PaymentsToAcquirePropertyPlantAndEquipment` | – |
| O | sp500 | 2025 | USD | 3,863 | 3,995 | 3,995 | 3,995 | 132 | – | `PaymentsForCapitalImprovements` | – |
| CPRT | sp500 | 2026 | USD | 1,267 | 1,231 | 1,604 | – | 337 | – | `PaymentsToAcquirePropertyPlantAndEquipment` | – |

### currency_or_scale (4)

| Name | Market | FY | Unit | SEC FCF | Yahoo FCF | SEC OCF | Yahoo OCF | SEC capex | Yahoo capex | SEC capex concept | Flags change |
|---|---|---|---|---:|---:|---:|---:|---:|---:|---|---|
| WIT | us_adr_asia | 2025 | USD | 1,810 | 154,389 | 1,983 | 169,426 | 173 | 15,037 | `PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities` | filing_screen_mismatch, fcf_divergence_flagged, divergence_flagged |
| UMC | us_adr_asia | 2024 | USD | 163 | 2,529 | 2,863 | 93,872 | 2,700 | 91,343 | `PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities` | – |
| BIDU | us_adr_asia | 2025 | USD | -2,157 | -16,430 | -431 | -3,013 | 1,726 | 13,417 | `PaymentsToAcquirePropertyPlantAndEquipment` | filing_screen_mismatch, fcf_divergence_flagged, divergence_flagged |
| JD | us_adr_asia | 2025 | USD | 1,598 | 4,807 | 2,716 | 18,991 | 1,118 | 14,184 | `PaymentsToAcquireProductiveAssets` | filing_screen_mismatch, fcf_divergence_flagged, divergence_flagged |

### capex_definition (31)

| Name | Market | FY | Unit | SEC FCF | Yahoo FCF | SEC OCF | Yahoo OCF | SEC capex | Yahoo capex | SEC capex concept | Flags change |
|---|---|---|---|---:|---:|---:|---:|---:|---:|---|---|
| FANG | nasdaq100 | 2025 | USD | 2,820 | -703 | 8,758 | 8,758 | 5,938 | 9,461 | `PaymentsToAcquireOilAndGasProperty` | filing_screen_mismatch, fcf_divergence_flagged, divergence_flagged |
| GM | sp500 | 2025 | USD | 17,564 | 1,771 | 26,867 | 26,867 | 9,303 | 25,096 | `PaymentsToAcquirePropertyPlantAndEquipment` | filing_screen_mismatch, fcf_divergence_flagged, divergence_flagged |
| EOG | sp500 | 2025 | USD | 9,565 | 3,450 | 10,044 | 10,044 | 479 | 6,594 | `PaymentsToAcquireOtherPropertyPlantAndEquipment` | filing_screen_mismatch, fcf_divergence_flagged, divergence_flagged |
| CPT | sp500 | 2025 | USD | 824 | 386 | 827 | 827 | 2 | 440 | `PaymentsToAcquireOtherPropertyPlantAndEquipment` | filing_screen_mismatch, fcf_divergence_flagged, divergence_flagged |
| EXR | sp500 | 2025 | USD | 1,288 | 1,829 | 1,850 | 1,850 | 562 | 21 | `PaymentsToAcquireProductiveAssets` | filing_screen_mismatch, fcf_divergence_flagged |
| HST | sp500 | 2025 | USD | 1,228 | 866 | 1,510 | 1,510 | 282 | 644 | `PaymentsForCapitalImprovements` | filing_screen_mismatch, fcf_divergence_flagged |
| JKHY | sp500 | 2026 | USD | 695 | 507 | 762 | 762 | 67 | 255 | `PaymentsToAcquirePropertyPlantAndEquipment` | filing_screen_mismatch, fcf_divergence_flagged |
| DD | sp500 | 2025 | USD | 227 | 172 | 560 | 560 | 333 | 388 | `PaymentsToAcquireProductiveAssets` | fcf_divergence_flagged |
| INVH | sp500 | 2025 | USD | 1,178 | 963 | 1,206 | 1,206 | 28 | 243 | `PaymentsForCapitalImprovements` | fcf_divergence_flagged |
| PCAR | nasdaq100 | 2025 | USD | 3,673 | 3,029 | 4,416 | 4,416 | 743 | 1,387 | `PaymentsToAcquirePropertyPlantAndEquipment` | fcf_divergence_flagged |
| TMUS | nasdaq100 | 2025 | USD | 17,995 | 15,427 | 27,950 | 27,950 | 9,955 | 12,523 | `PaymentsToAcquirePropertyPlantAndEquipment` | – |
| CMCSA | sp500 | 2025 | USD | 21,893 | 19,235 | 33,643 | 33,643 | 11,750 | 14,408 | `PaymentsToAcquirePropertyPlantAndEquipment` | – |
| EXE | sp500 | 2025 | USD | 1,839 | 1,644 | 4,575 | 4,575 | 2,736 | 2,931 | `PaymentsToAcquirePropertyPlantAndEquipment` | – |
| DVN | sp500 | 2025 | USD | 3,119 | 2,797 | 6,711 | 6,711 | 3,592 | 3,914 | `PaymentsToAcquireProductiveAssets` | – |
| CCEP | nasdaq100 | 2025 | EUR | 2,203 | 2,003 | 2,953 | 2,953 | 750 | 950 | `PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities` | – |
| ADP | nasdaq100 | 2026 | USD | 5,245 | 4,776 | 5,441 | 5,441 | 197 | 665 | `PaymentsToAcquireOtherPropertyPlantAndEquipment` | – |
| REGN | sp500 | 2025 | USD | 4,080 | 3,765 | 4,979 | 4,979 | 898 | 1,214 | `PaymentsToAcquireProductiveAssets` | – |
| TME | us_adr_asia | 2024 | CNY | 9,956 | 9,243 | 10,275 | 10,275 | 319 | 1,032 | `PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities` | – |
| BSX | sp500 | 2025 | USD | 3,658 | 3,404 | 4,534 | 4,534 | 876 | 1,130 | `PaymentsToAcquirePropertyPlantAndEquipment` | – |
| RTX | sp500 | 2025 | USD | 7,940 | 7,448 | 10,567 | 10,567 | 2,627 | 3,119 | `PaymentsToAcquirePropertyPlantAndEquipment` | – |
| NXPI | nasdaq100 | 2025 | USD | 2,423 | 2,283 | 2,820 | 2,820 | 397 | 537 | `PaymentsToAcquirePropertyPlantAndEquipment` | – |
| UDR | sp500 | 2025 | USD | 650 | 614 | 903 | 903 | 253 | 289 | `PaymentsForCapitalImprovements` | – |
| MCK | sp500 | 2026 | USD | 5,719 | 5,410 | 6,155 | 6,155 | 436 | 745 | `PaymentsToAcquirePropertyPlantAndEquipment` | – |
| IBM | sp500 | 2025 | USD | 12,102 | 11,455 | 13,193 | 13,193 | 1,091 | 1,738 | `PaymentsToAcquirePropertyPlantAndEquipment` | – |
| AVY | sp500 | 2025 | USD | 712 | 681 | 881 | 881 | 169 | 200 | `PaymentsToAcquirePropertyPlantAndEquipment` | – |
| LVS | sp500 | 2025 | USD | 1,855 | 1,780 | 3,023 | 3,023 | 1,168 | 1,243 | `PaymentsToAcquirePropertyPlantAndEquipment` | – |
| HSY | sp500 | 2025 | USD | 1,823 | 1,749 | 2,277 | 2,277 | 455 | 528 | `PaymentsToAcquirePropertyPlantAndEquipment` | – |
| BIIB | sp500 | 2025 | USD | 2,051 | 1,969 | 2,205 | 2,205 | 154 | 235 | `PaymentsToAcquirePropertyPlantAndEquipment` | – |
| ZBH | sp500 | 2025 | USD | 1,473 | 1,420 | 1,697 | 1,697 | 224 | 277 | `PaymentsToAcquirePropertyPlantAndEquipment` | – |
| BR | sp500 | 2026 | USD | 1,278 | 1,233 | 1,346 | 1,346 | 67 | 113 | `PaymentsToAcquirePropertyPlantAndEquipment` | – |
| SWKS | sp500 | 2025 | USD | 1,106 | 1,076 | 1,301 | 1,301 | 195 | 225 | `PaymentsToAcquirePropertyPlantAndEquipment` | – |

### ocf_definition (2)

| Name | Market | FY | Unit | SEC FCF | Yahoo FCF | SEC OCF | Yahoo OCF | SEC capex | Yahoo capex | SEC capex concept | Flags change |
|---|---|---|---|---:|---:|---:|---:|---:|---:|---|---|
| FIS | sp500 | 2025 | USD | 2,454 | 1,827 | 2,608 | 2,816 | 154 | 989 | `PaymentsToAcquirePropertyPlantAndEquipment` | filing_screen_mismatch, fcf_divergence_flagged |
| DLTR | sp500 | 2026 | USD | 1,057 | 1,400 | 2,191 | 2,534 | 1,134 | 1,134 | `PaymentsToAcquireProductiveAssets` | filing_screen_mismatch, fcf_divergence_flagged |
