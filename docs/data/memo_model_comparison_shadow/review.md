# Memo model comparison — owner calibration sample (blind)

Comparison `memo-model-comparison-l703-shadow-v1`, rule v2. An LLM judge has scored every pair; you rate only these 6 names so the judge can be checked against you. Each name has two memos, **A** and **B**, written by two different models from the same frozen filing bodies, the same prompt and the same as-of date. Do not open `blind_key.json`, `results.json`, `judge_results.json`, `calibration.json`, `judgements/` or the `status.json` cost fields until every name here is rated.

Rate each memo 1 (poor) to 5 (excellent) on:

- `evidence` — Evidence grounding: claims are tied to the filings and nothing looks invented.
- `thesis_break` — Thesis breaks: it says concretely what would make this a do-not-own name.
- `verdict_justified` — Verdict justified: verdict and confidence match the evidence shown.

Then pick `preferred`: `A`, `B` or `tie` — which memo you would rather the strategy book act on. Copy `ratings_template.json` to `ratings.json` in this folder, fill it in and commit it to main. Automation never writes `ratings.json`.

## 1. NEM.AX (NEM.AX) — asx200

Screen `buy` on 2026-12-10; operating decline `n/a`, sector `n/a`; RSI n/a; 28 filing bodies. Ratings key: `asx200__NEM.AX__2026-12-10`.

### Memo A

- **Verdict:** accumulate · **Risk:** None · **Confidence:** None
- **Rationale:** Research confirms the buy: FY2025 FCF of US$7.3bn matches the screen (Yahoo TTM US$10.1bn is a later period) and covers the US$1.1bn dividend; gold-price cyclicality remains.
- **Risk tags:** _(none)_

Evidence:
- [filings/bodies/ir_aefc32585a60931f.txt] "Net cash provided by (used in) operating activities of continuing operations of $10,334, an increase of 64% from the prior year, and Free cash flow of $7,299" — FY2025 FCF of US$7.299bn matches the screen cash-flow metric.
- [filings/bodies/ir_aefc32585a60931f.txt] "Regular cash dividends paid per common share $ 1.00 $ 1.00 $ 1.60" — FY2025 paid US$1.00/share (same as 2024); FCF cover is well above 1.0× versus the US$1.1bn framework.
- [filings/bodies/ir_aefc32585a60931f.txt] "A substantial or extended decline in gold, copper, silver, lead or zinc prices would have a material adverse effect on us." — earnings and FCF remain gold-price cyclical.
- [filings/bodies/9cb6fa09df434d3c.txt] "and generated $1.9 billion of free cash flow. Since our last earnings call, we have returned $1.9 billion to shareholders through quarterly" — Q3 2026 FCF and capital returns remain intact after FY2025.
- [filings/bodies/9cb6fa09df434d3c.txt] "earnings call4; declared a dividend of $0.26 per share of common stock for the third quarter of 2026" — Q3 2026 dividend held; no interim cut in the supplied filings.
- [filings/bodies/9cb6fa09df434d3c.txt] "Ended the quarter with $8.8 billion of cash and $12.8 billion in total liquidity6, with a net cash position of $3.2" — Q3 2026 net cash supports the buy overlay on leverage.
- [filings/bodies/9cb6fa09df434d3c.txt] "the planned payment of $1.95 billion to Barrick under the terms of the amended NGM agreement, which is expected to be paid" — Q4 2026 cash outflow is a known use of liquidity, not a going-concern issue in the filings.

Numbers:
- _(none)_

Thesis breaks:
- _(none)_

### Memo B

- **Verdict:** accumulate · **Risk:** None · **Confidence:** None
- **Rationale:** Interim SEC filings show nine-month FCF $7.3bn, net cash and steady $0.26 dividends, supporting the screen buy; the snapshot passes zero model families and leans on Yahoo FY2025 FCF ($7.3bn), not dividend screens.
- **Risk tags:** _(none)_

Evidence:
- [filings/bodies/3e1cab23abda9817.txt] "Free cash flow ($M) (7) $ 1,205 $ 1,710 $ 1,571 $ 2,813 $ 7,299 $ 3,144 $ 2,205 $ 1,912 $ 7,261" — nine-month 2026 FCF broadly in line with FY2025 ($7.3bn) in the screen/Yahoo column
- [filings/bodies/3e1cab23abda9817.txt] "third quarter Free Cash Flow3 of $1.9 billion" — strong quarterly cash generation backing dividends and buybacks
- [filings/bodies/3e1cab23abda9817.txt] "with a net cash position of $3.2" — balance-sheet flexibility at Q3 2026 (full disclosure cites $3.2 billion net cash)
- [filings/bodies/23f87274224e9164.txt] "Net debt (cash) (1) $ (3,411) $ (2,058)" — net cash (non-GAAP) at 30 June 2026 versus prior year
- [filings/bodies/23f87274224e9164.txt] "Cash dividends declared per common share for the period ended June 30, $ 0.26 $ 0.25 $ 0.52 $ 0.50" — no interim dividend cut; rate held versus prior periods
- [filings/bodies/2534b4adf1c1622b.txt] "USD 0.26000000" — Q3 2026 ordinary dividend amount on ASX distribution notice
- [filings/bodies/8c66bb5e70309d97.txt] "has approved the appointment of Ms. Natascha Viljoen, to succeed Mr. Palmer, as President and Chief Executive Officer of the Company, effective" — CEO succession risk from September 2025 8-K
- [filings/bodies/23f87274224e9164.txt] "There were no material changes from the risk factors set forth under Part I, Business; Item 1A, Risk Factors in our Annual" — commodity/regulatory risk framework unchanged in H1 2026 10-Q

Numbers:
- _(none)_

Thesis breaks:
- _(none)_

## 2. RRL.AX (RRL.AX) — asx200

Screen `buy` on 2026-12-21; operating decline `n/a`, sector `n/a`; RSI n/a; 40 filing bodies. Ratings key: `asx200__RRL.AX__2026-12-21`.

### Memo A

- **Verdict:** accumulate · **Risk:** None · **Confidence:** None
- **Rationale:** FY26 filings back record NPAT, cash and franked dividends vs screen yield/GARP passes, but rising AISC, Vault exit and Yahoo-only FCF (no TTM) leave cyclical/strategic overlays on the strong-buy signal.
- **Risk tags:** _(none)_

Evidence:
- [filings/bodies/b8b6519b17429d48.txt] "Record Statutory NPAT for the period was $715M, up $461M1." — FY26 earnings support quality/GARP screen passes
- [filings/bodies/b8b6519b17429d48.txt] "Operating cash flow (statutory) $M 1,247" — filing OCF exceeds screen FCF ~$806M (Yahoo FY26; TTM unverified)
- [filings/bodies/b8b6519b17429d48.txt] "Finance costs down, with no debt drawn." — limits leverage risk despite dividend-family screening
- [filings/bodies/2fbd6c0b381a434e.txt] "Consolidated net profit after tax for the half-year was $322,752,000 (2024 half-year profit: $88,446,000)." — interim earnings growth vs prior half-year
- [filings/bodies/2fbd6c0b381a434e.txt] "AISC for the 2026 first half was $2,990 per ounce compared to th e previous corresponding period of $2,659 per ounce" — cost inflation tension
- [filings/bodies/ac9922b68f09fad1.txt] "$1.28 billion cash and bullion2 on hand at 30 September 2026." — liquidity/cash-generation post-FY26
- [filings/bodies/3c98df8fdb056636.txt] "it will not be submitting a counterproposal pursuant to its matching rights under the Regis SID." — Vault merger path closed (strategic/competitive)

Numbers:
- _(none)_

Thesis breaks:
- _(none)_

### Memo B

- **Verdict:** accumulate · **Risk:** None · **Confidence:** None
- **Rationale:** Research confirms the strong-buy cash and dividend case (FY26 FCF covers declared dividends well above 1.0×); Q1 AISC above FY27 guidance and gold cyclicality leave the 63-session relative view unproven.
- **Risk tags:** _(none)_

Evidence:
- [filings/bodies/b8b6519b17429d48.txt] "Record Statutory NPAT for the period was $715M, up $461M1." — FY26 earnings growth aligns with the screen’s strong-buy quality/GARP case (Yahoo NPAT $715.1m vs $254.4m; Appendix 4E body is a Market Index wrapper, so this presentation is the filing source).
- [filings/bodies/b8b6519b17429d48.txt] "”Operations” cash flows on this chart differ to the $1,247M statutory “Cash flows from operating activities” on the Consolidated Statement of Cash Flows in the audited financial report." — Filing-aligned FY26 OCF; screen FCF $806.1m is Yahoo FY26 annual OCF−CapEx (TTM unverified; quarterly cashflow empty), not a separate TTM series.
- [filings/bodies/b8b6519b17429d48.txt] "Record FY26 fully franked dividends declared of 35cps for a 39% payout ratio delivering a 6.1% yield5." — Dividend-family pass is filing-supported; no cover <1.0× tension versus Yahoo FY26 FCF $806m and cash dividends paid $151.5m (declared H1 $114M + H2 $151M).
- [filings/bodies/2fbd6c0b381a434e.txt] "Interim dividends declared by the Company to members since the half-year ended 31 December 2025 were (2024 half-year: Nil):" — Interim was resumed/raised (15.0 cents, 100% franked), not cut; `interim_dividend_cut_flagged` is false where shown.
- [filings/bodies/b8b6519b17429d48.txt] "Gold production of 379,050 ounces at an AISC of $2,945/oz." — FY26 cost base; FY27 group AISC guided at 2,990–3,390/oz, so the screen’s earnings/FCF run-rate is gold-price cyclical, not a cost-deflation story.
- [filings/bodies/9b79a94c6c2fbf35.txt] "Group production was 83.0koz at AISC of $3,617/oz:" — Q1 FY27 AISC is above the FY27 guidance band (company cites H2 production weighting and weather); near-term cash conversion is weaker than the FY26 screen snapshot.
- [filings/bodies/46e61d829d8b7275.txt] "Catch up tax payment of ~$220-240M in December quarter" — Disclosed H1 cash uses (tax catch-up plus H1-weighted growth capex) argue for an inline 63-session call versus other buy-tier names, not a fresh relative outperform.
- [filings/bodies/46e61d829d8b7275.txt] "the Federal Court ruled the Section 10 declaration legally invalid. While the Minister’s redetermination is pending" — McPhillamys permitting risk is reduced but not closed; current `screening_snapshot.json` has no `adjusted_signal` haircut (July snapshots had adjusted_signal equal to strong_buy).

Numbers:
- _(none)_

Thesis breaks:
- _(none)_

## 3. XYL (XYL) — sp500

Screen `buy` on 2026-12-21; operating decline `n/a`, sector `n/a`; RSI n/a; 27 filing bodies. Ratings key: `sp500__XYL__2026-12-21`.

### Memo A

- **Verdict:** neutral · **Risk:** None · **Confidence:** None
- **Rationale:** Research is neutral on the strong buy: statutory FY2025 FCF of $910m matches the screen and covers dividends 2.3x, but 9M 2026 buybacks of $1.58bn versus FCF of $461m and a pending $1.46bn deal raise leverage.
- **Risk tags:** _(none)_

Evidence:
- [filings/bodies/b58ee0e088ee9387.txt] "Net Cash — Operating activities 729 698 Investing Activities Capital expenditures ( 268 ) ( 248 )" — 9M 2026 statutory OCF $729m less PP&E capex $268m implies FCF $461m, covering 9M dividends above 1.0x.
- [filings/bodies/b58ee0e088ee9387.txt] "Repurchase of common stock ( 1,580 ) ( 14 ) Proceeds from exercise of employee stock options 3 11 Dividends paid ( 307 ) ( 293 )" — 9M 2026 buybacks far exceed FCF; the quarterly dividend was maintained and slightly increased, not cut.
- [filings/bodies/b58ee0e088ee9387.txt] "The purchase price is approximately $ 1,460 million, subject to customary adjustments for working capital and other matters" — Cornell Pump and Roper Pump acquisition still pending at the Q3 2026 10-Q, adding leverage and close-risk.
- [filings/bodies/b58ee0e088ee9387.txt] "Operating income 385 334 1,019 870" — Q3 and 9M 2026 operating income still rose year on year even as reported Q3 revenue fell.
- [filings/bodies/a4b74cd0324b7af3.txt] "Xylem is a leading global water technology company with 2025 revenues of $9.0 billion and approximately 22,000 employees worldwide." — FY2025 scale in the 10-K; screen FCF of $910m equals SEC XBRL OCF $1,241m minus capex $331m for that year.
- [filings/bodies/1a38b4cf17d72d99.txt] "the Company is authorized to purchase up to $1.5 billion in shares of the common stock, $0.01 par value, of the Company" — a further $1.5bn buyback was authorised on 13 Nov 2026 after already large year-to-date repurchases.
- [filings/bodies/f67c2aac8861adf8.txt] "completed a public offering (the “Offering”) of $500,000,000 aggregate principal amount of 5.200% Senior Notes due 2033" — May 2026 notes (with a matching $500m 5.450% 2036 tranche) funded the step-up in debt.
- [filings/bodies/00f446818800ab96.txt] "he will resign as Executive Vice President and Chief Financial Officer effective August 31, 2026, to pursue another professional opportunity." — CFO change in 2026; later 8-K also flags a Water Infrastructure leadership transition.

Numbers:
- _(none)_

Thesis breaks:
- _(none)_

### Memo B

- **Verdict:** accumulate · **Risk:** None · **Confidence:** None
- **Rationale:** FY2025 SEC cash flow ($910m FCF, ~2.3× dividends) matches the screen’s filing-aligned FCF; filings show higher YTD earnings on flat revenue, tariff-refund and M&A noise, tempering a clean strong-buy read.
- **Risk tags:** _(none)_

Evidence:
- [filings/bodies/b58ee0e088ee9387.txt] "Xylem operates in four segments, Water Infrastructure, Applied Water, Measurement and Control Solutions and Water Solutions and Services." — diversified water-industrial platform
- [filings/bodies/b58ee0e088ee9387.txt] "Revenue 2,201 2,268 6,662 6,638" — nine-month revenue broadly flat year on year
- [filings/bodies/b58ee0e088ee9387.txt] "Net income $ 738 $ 617" — YTD net income higher versus prior-year nine months
- [filings/bodies/b58ee0e088ee9387.txt] "Net Cash — Operating activities 729 698" — operating cash generation up YTD
- [filings/bodies/b58ee0e088ee9387.txt] "Dividends paid ( 307 ) ( 293 )" — rising cash dividends with YTD OCF well ahead of payouts
- [filings/bodies/b58ee0e088ee9387.txt] "The Company continues to assess its ongoing submissions for refunds of IEEPA tariffs and expects to record additional recoveries as uncertainties around the refund process are resolved." — tariff/regulatory uncertainty
- [filings/bodies/1a38b4cf17d72d99.txt] "authorized to purchase up to $1.5 billion in shares of the common stock, $0.01 par value, of the Company ("Common Stock")." — board-authorised buyback capacity
**Screen vs filings (overlay):** `screening_snapshot.json` OCF/FCF ($1.241bn / $910m) align with `sec_companyfacts.json` FY2025 (filed 2026-02-25). Yahoo TTM FCF (~$921m in the snapshot) is slightly above the annual filing; an earlier screen snapshot (Yahoo FCF ~$959m) is also above FY2025 filed FCF—period/measurement, not a sub-1.0× cover case. No `adjusted_signal` in the current snapshot; dividend cut flag not set in supplied snapshots.

Numbers:
- _(none)_

Thesis breaks:
- _(none)_

## 4. URI (URI) — sp500

Screen `buy` on 2026-12-21; operating decline `n/a`, sector `n/a`; RSI n/a; 21 filing bodies. Ratings key: `sp500__URI__2026-12-21`.

### Memo A

- **Verdict:** caution · **Risk:** None · **Confidence:** None
- **Rationale:** Filings confirm revenue and YTD earnings momentum, but FY2024 SEC FCF barely covered dividends, FY2025 capex-heavy cash generation, and $14.2bn debt temper the screen’s buy-tier dividend/GARP passes.
- **Risk tags:** _(none)_

Evidence:
- [filings/bodies/65d6a6cd66ee9843.txt] "Total revenues (in millions) $16,099 $15,345" — FY2025 vs FY2024 consolidated revenue growth in the 10-K performance table
- [filings/bodies/65d6a6cd66ee9843.txt] "Total equipment rental revenue variance 6.0% 8.0%" — Rental revenue growth drivers disclosed for 2025
- [filings/bodies/65d6a6cd66ee9843.txt] "significant indebtedness, which totaled $14.2 billion at December 31, 2025" — Balance-sheet leverage called out in risk factors
- [filings/bodies/65d6a6cd66ee9843.txt] "the cyclical nature of the industry in which we operate and the industries of our customers, such as those in the construction industry" — Cyclical end-market exposure
- [filings/bodies/a9a545a1fbe0fec9.txt] "Total revenues 4,893 4,229 13,288 11,891" — Nine-month 2026 vs 2025 revenue in Q3 2026 10-Q
- [filings/bodies/a9a545a1fbe0fec9.txt] "Net income $ 920 $ 701 $ 2,204 $ 1,841" — Nine-month net income improvement in Q3 2026 10-Q
- [filings/bodies/a9a545a1fbe0fec9.txt] "Net cash provided by operating activities $ 4,934" — YTD operating cash generation through Q3 2026 (cash-flow statement)
**Screen reconciliation (internal):** `screening_snapshot.json` OCF/FCF of $5.19bn / $662m matches SEC FY2025 operating cash and Yahoo annual FCF; the wider snapshot uses TTM FCF ~$1.71bn for models while SEC XBRL shows FY2024 OCF−capex FCF $416m vs dividends $434m (cover &lt;1.0×) and FY2025 capex not tagged in `sec_companyfacts.json` (FCF null). Dividend-family models pass with `dividend_yield_raw` 0.74 (74% in summary—likely non-cash-yield artefact); no interim dividend cut flagged. `adjusted_signal` remains `buy`, same as raw; FCF Yield and Financial Health models still fail on filing-aligned metrics.

Numbers:
- _(none)_

Thesis breaks:
- _(none)_

### Memo B

- **Verdict:** caution · **Risk:** None · **Confidence:** None
- **Rationale:** Research weakens the buy: dividend-family passes sit against FY2024 SEC and 9M26 filing OCF−CapEx cover below 1.0×; screen 74% yield and $1.7bn FCF are not filing-aligned, with $14.2bn debt and construction cyclicality.
- **Risk tags:** _(none)_

Evidence:
- [filings/bodies/a9a545a1fbe0fec9.txt] "Net cash provided by operating activities 4,934 3,934 Cash Flows From Investing Activities: Payments for purchases of rental equipment ( 4,339 ) ( 3,576 )" — 9M 2026 statutory OCF $4,934m vs rental capex $4,339m (plus $280m other equipment), so OCF−CapEx is thin versus dividends.
- [filings/bodies/a9a545a1fbe0fec9.txt] "Payments for purchases of equipment and intangible assets ( 280 ) ( 273 )" — additional 9M 2026 PP&E/intangible capex; with rental purchases, OCF−CapEx is about $315m versus $371m dividends (cover below 1.0×).
- [filings/bodies/a9a545a1fbe0fec9.txt] "Dividends paid ( 371 ) ( 350 )" — 9M 2026 cash dividends $371m; dividend-family screen passes while this period’s filing OCF−CapEx cover is below 1.0× (no interim cut flagged).
- [filings/bodies/a9a545a1fbe0fec9.txt] "Total revenues 4,893 4,229 13,288 11,891" — Q3/9M 2026 revenue still growing; operating momentum does not repair the cash-cover and leverage overlay.
- [filings/bodies/a9a545a1fbe0fec9.txt] "We declared dividends of $ 1.97 and $ 1.79 per share during the three months ended September 30, 2026 and 2025, respectively" — quarterly dividend is $1.97, inconsistent with the screen’s 74.0% yield that helped High Dividend Yield and Neff PEGY.
- [filings/bodies/65d6a6cd66ee9843.txt] "At December 31, 2025, our total indebtedness was $14.2 billion." — confirms the Financial Health fail (D/E 167, current ratio 0.94); leverage overlay was not applied (`adjusted_signal` still buy).
- [filings/bodies/65d6a6cd66ee9843.txt] "the cyclical nature of the industry in which we operate and the industries of our customers, such as those in the construction industry;" — construction/industrial rental cyclicality; screen `cyclical_exposure_detected` was false.
- [filings/bodies/8834fa423f8e81a9.txt] "Capital expenditures (2) 3,102 1,028 4,130 3,051 813 3,864 2,868 822 3,690" — FY2024 capex $4,130m matches SEC XBRL; OCF $4,546m − capex $4,130m = FCF $416m vs dividends $434m (0.96×). FY2025 SEC FCF is untagged (null); Yahoo FY2025 FCF $662m is fallback only. Screen TTM FCF $1.71bn (15 Oct snapshot) and later Yahoo TTM $892m both exceed filing-aligned statutory FCF. FY2025 Yahoo net income $2,494m vs $2,575m (decline) vs screen earnings growth 25.5%. `adjusted_signal` remains buy, so FCF-yield fail, cover gap, yield artefact and leverage stay open.

Numbers:
- _(none)_

Thesis breaks:
- _(none)_

## 5. TXT (TXT) — sp500

Screen `buy` on 2026-12-21; operating decline `n/a`, sector `n/a`; RSI n/a; 24 filing bodies. Ratings key: `sp500__TXT__2026-12-21`.

### Memo A

- **Verdict:** accumulate · **Risk:** None · **Confidence:** None
- **Rationale:** Research confirms the strong-buy cash case: FY2025 statutory FCF covers dividends many times over and Q3 lifted EPS/cash outlook; Yahoo TTM FCF is lower and Bell LRIP/USG plus H1-27 sale close cap conviction.
- **Risk tags:** _(none)_

Evidence:
- [filings/bodies/229b99f344531e6c.txt] "Net cash provided by operating activities 612 612 Cash flows from investing activities Capital expenditures ( 330 ) ( 210 )" — Nine-month 2026 statutory OCF−capex is $282m versus FY2025 XBRL FCF of $929m (OCF $1,312m, capex $383m, dividends $18m); Yahoo TTM FCF is $809m.
- [filings/bodies/229b99f344531e6c.txt] "Dividends per share of common stock were $ 0.02 for both the third quarter of 2026 and 2025 and $ 0.06 for both the first nine months of 2026 and 2025." — Cash dividend is unchanged and token; FY2025 cover is far above 1.0×, so the July dividend-family pass (9.0% yield) is FCF yield, not a cover shortfall.
- [filings/bodies/229b99f344531e6c.txt] "Purchases of Textron common stock ( 616 ) ( 635 ) Proceeds from stock options exercised 65 25 Dividends paid ( 10 ) ( 11 )" — Nine-month buybacks exceed nine-month FCF; capital return is buybacks, not the $10m dividend.
- [filings/bodies/4d5006b577a8b895.txt] "adjusted EPS outlook raised to $6.55 - $6.65 and cash flow outlook raised to $800 - $900 million" — Q3 2026 raised FY manufacturing cash-flow-before-pension and adjusted EPS, supporting the screen’s earnings/cash case.
- [filings/bodies/229b99f344531e6c.txt] "If the LRIP option is awarded during 2027, we now expect to record an unfavorable cumulative program adjustment in the range of $ 110 million to $ 150 million" — Bell programme-cost risk; the charge window is 2027 and the prior range was $60–110m.
- [filings/bodies/229b99f344531e6c.txt] "Approximately 27% of our 2025 revenues were derived from contracts with the U.S. Government, including those under the U.S. foreign military sales program." — Customer concentration and budget/funding risk (Cheyenne ATR was approved in Q3).
- [filings/bodies/de25db1e548883fd.txt] "Net cash proceeds to Textron are expected to be approximately $1.1 billion after tax and transaction-related expenses." — Industrial sale to Kingswood for $1.2bn, close targeted H1 2027, subject to regulatory approvals; current snapshot has no `adjusted_signal` below the raw strong buy.

Numbers:
- _(none)_

Thesis breaks:
- _(none)_

### Memo B

- **Verdict:** accumulate · **Risk:** None · **Confidence:** None
- **Rationale:** SEC FY2026 FCF matches the screen at $929m; Yahoo TTM FCF $809m is not filing-aligned. Outlook upgrades and the Industrial sale support strong buy, tempered by Bell pressures and prospective Cheyenne LRIP charges.
- **Risk tags:** _(none)_

Evidence:
- [filings/bodies/4d5006b577a8b895.txt] "cash flow outlook raised to $800 - $900 million" — management raised full-year manufacturing cash-flow guidance after Q3 2026
- [filings/bodies/de25db1e548883fd.txt] "sell its Industrial segment ("Industrial"), comprising the Kautex and Textron Specialized Vehicles businesses, to an affiliate of Kingswood Capital Management for $1.2 billion." — portfolio refocus toward aerospace and defence
- [filings/bodies/229b99f344531e6c.txt] "unfavorable cumulative program adjustment in the range of $ 110 million to $ 150 million, depending upon the timing of the award during the year" — prospective Cheyenne LRIP accounting risk
- [filings/bodies/229b99f344531e6c.txt] "Approximately 27% of our 2025 revenues were derived from contracts with the U.S. Government, including those under the U.S. foreign military sales program." — government customer concentration
- [filings/bodies/229b99f344531e6c.txt] "Net debt (net of cash and equivalents) to capital 19% 17%" — balance-sheet leverage context at Q3 FY2026
- [filings/bodies/229b99f344531e6c.txt] "At October 3, 2026, we had $ 19.0 billion in remaining performance obligations" — backlog visibility
- [filings/bodies/229b99f344531e6c.txt] "Dividends per share of common stock were $ 0.02 for both the third quarter of 2026 and 2025 and $ 0.06 for both the first nine months of 2026 and 2025." — minimal cash dividend vs filing-scale FCF (SEC FY2026 FCF $929m; dividends paid $18m per `sec_companyfacts.json`)

Numbers:
- _(none)_

Thesis breaks:
- _(none)_

## 6. TER (TER) — nasdaq100

Screen `buy` on 2026-12-21; operating decline `n/a`, sector `n/a`; RSI n/a; 19 filing bodies. Ratings key: `nasdaq100__TER__2026-12-21`.

### Memo A

- **Verdict:** neutral · **Risk:** None · **Confidence:** None
- **Rationale:** Research is neutral on the buy: 9M26 FCF covers dividends ~13×, but PEG uses 189% Q3 YoY EPS, Q4 guide is sequential-flat, and the 17% screen yield is not the $0.13 filing dividend.
- **Risk tags:** _(none)_

Evidence:
- [filings/bodies/5102fea5f1a3a6b1.txt] "Net cash provided by operating activities 1,047,875 392,776 Cash flows from investing activities: Purchases of property, plant and equipment ( 241,762 ) ( 161,121 )" — 9M26 statutory OCF−PP&E is about $806m, versus screen FY2025 FCF of $450m and Yahoo TTM FCF of $800m (TTM incomplete vs this 10-Q).
- [filings/bodies/5102fea5f1a3a6b1.txt] "Repayments of borrowings on revolving credit facility ( 550,000 ) — Dividend payments ( 61,024 ) ( 57,574 ) Repurchase of common stock ( 173,502 ) ( 518,658 )" — 9M26 dividends of $61m are covered ~13× by filing FCF; dividend-family pass is not in conflict with cover (no cut flagged).
- [filings/bodies/17fb649025608502.txt] "Teradyne’s Board of Directors declared a quarterly cash dividend of $ 0.13 per share to be paid on March 13, 2026 to shareholders of record as of February 13, 2026 ." — Filing dividend is $0.13 quarterly, not the screen’s 17.0% yield; Dividend Growth can still pass, High Dividend Yield failed.
- [filings/bodies/5102fea5f1a3a6b1.txt] "Earnings per common share attributable to Teradyne - diluted $ 2.17 $ 0.75 $ 7.08 $ 1.85" — Screen 189.3% growth equals Q3 YoY $2.17/$0.75, which flattered Lynch PEG/Neff PEGY; 9M diluted EPS $7.08 vs $1.85 is the boom, not FY2025’s 3.47 vs 3.32.
- [filings/bodies/ccaccfc99ae9d5b5.txt] "Guidance for the fourth quarter of 2026 is revenue of $1,250 million to $1,350 million, with GAAP net income attributable to Teradyne of $1.88 to $2.18 per diluted share" — Q4 guide is sequential-flat vs Q3 revenue $1,306m and EPS $2.17, so the PEG growth rate is not the near-term run-rate.
- [filings/bodies/ccaccfc99ae9d5b5.txt] "Revenue up 70% and earnings up over 150% from Q3'25, exceeding the high end of our Q3 Guidance" — Operating upswing is real (AI test demand); it confirms quality/health more than cheap GARP after a 1-week buy with P/E 34.0 and P/B 12.6.
- [filings/bodies/17fb649025608502.txt] "The additional direct customer, a customer of our Semiconductor Test segment, accounted for 19 % of consolidated revenues including certain revenues specified by other customers." — Customer concentration (plus two >10% specifying customers) is a live cyclical/customer risk the screen’s cyclical overlay did not flag.
- [filings/bodies/5102fea5f1a3a6b1.txt] "The purchase commitments covered by the agreements aggregate to approximately $ 2,252.9 million, of which $ 1,906.4 million is for less than one year." — Large near-term supply commitments with rising receivables/inventory leave working-capital and cycle-downside risk even with the revolver undrawn.

Numbers:
- _(none)_

Thesis breaks:
- _(none)_

### Memo B

- **Verdict:** accumulate · **Risk:** None · **Confidence:** None
- **Rationale:** FY2025 SEC cash flows ($450m FCF, $76m dividends) support the dividend-family pass, and 2026 results confirm AI-led demand, but Yahoo-driven ~189% growth, failed FCF yield/earnings-quality screens and rich multiples temper the raw buy.
- **Risk tags:** _(none)_

Evidence:
- [filings/bodies/ccaccfc99ae9d5b5.txt] "• Record revenue in Memory and Integrated Systems Test driven by all things AI" — Q3 2026 demand narrative behind earnings momentum
- [filings/bodies/ccaccfc99ae9d5b5.txt] "• Revenue up 70% and earnings up over 150% from Q3'25, exceeding the high end of our Q3 Guidance" — YoY growth supporting GARP-style screen inputs
- [filings/bodies/48472f34dcacd0df.txt] "Revenue of $3.19 billion in 2025, up 13% from 2024" — Full-year filing-aligned revenue base before 2026 acceleration
- [filings/bodies/17fb649025608502.txt] "quarterly cash dividend of $ 0.13 per share to be paid on March 13, 2026" — Cash dividend policy; supports sustainability vs erroneous screen yield
- [filings/bodies/17fb649025608502.txt] "In 2023, one customer of our Semiconductor Test segment accounted for approximately 10 % of consolidated revenues" — Customer concentration risk
- [filings/bodies/17fb649025608502.txt] "one customer of the Semiconductor Test and Wireless Test segments, specified approximately 13 % of consolidated revenues" — Updated concentration disclosure in the FY2025 10-K
- [filings/bodies/5f2c34f6d222a0d2.txt] "• Record revenue and earnings both above the high end of our Q1 Guidance" — Early 2026 beat pattern corroborating the buy-tier growth narrative

Numbers:
- _(none)_

Thesis breaks:
- _(none)_
