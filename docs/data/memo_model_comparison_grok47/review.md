# Memo model comparison — owner calibration sample (blind)

Comparison `memo-model-comparison-grok47-v1`, rule v2. An LLM judge has scored every pair; you rate only these 4 names so the judge can be checked against you. Each name has two memos, **A** and **B**, written by two different models from the same frozen filing bodies, the same prompt and the same as-of date. Do not open `blind_key.json`, `results.json`, `judge_results.json`, `calibration.json`, `judgements/` or the `status.json` cost fields until every name here is rated.

Rate each memo 1 (poor) to 5 (excellent) on:

- `evidence` — Evidence grounding: claims are tied to the filings and nothing looks invented.
- `thesis_break` — Thesis breaks: it says concretely what would make this a do-not-own name.
- `verdict_justified` — Verdict justified: verdict and confidence match the evidence shown.

Then pick `preferred`: `A`, `B` or `tie` — which memo you would rather the strategy book act on. Copy `ratings_template.json` to `ratings.json` in this folder, fill it in and commit it to main. Automation never writes `ratings.json`.

## 1. BP p.l.c. (BP.L) — ftse350

Screen `buy` on 2026-11-06; operating decline `clear`, sector `headwind`; RSI 37.3; 23 filing bodies. Ratings key: `ftse350__BP.L`.

### Memo A

- **Verdict:** accumulate · **Risk:** medium · **Confidence:** 0.64
- **Rationale:** Filings support cash-backed cheapness/quality vs a buy tilt, but FY2025 IFRS profit near $0.1bn, FCF screen TTM £17.0bn vs filing-aligned £11.3bn (FY2025), and governance/transition impairments keep the overlay cautious—not a clean confirm.
- **Risk tags:** cyclical, governance, leverage, regulatory, other

Evidence:
- [filings/bodies/ch_00102498_MzUyMjUzNDU3OWFkaXF6a2N4.txt] "We reduced net debt * to $22.2 billion" — FY2025 balance-sheet deleveraging in the annual report narrative
- [filings/bodies/ch_00102498_MzUyMjUzNDU3OWFkaXF6a2N4.txt] "profit for 2025 attributable to bp shareholders" / "$0.1bn" — IFRS statutory earnings severely depressed vs underlying metrics
- [filings/bodies/ch_00102498_MzUyMjUzNDU3OWFkaXF6a2N4.txt] "operating cash flow* of $24.5 billion" — operating cash generation in a weaker price year
- [filings/bodies/68220e3a16d9d65c.txt] "Total net proceeds to bp of approximately $6.0 billion" — Castrol divestment earmarked for net debt reduction
- [filings/bodies/df6a1cd88bf86224.txt] "Albert Manifold should no longer serve as Chair and Director with immediate effect" — board-level governance disruption
- [filings/bodies/a7238dd5102577bf.txt] "post-tax adjusting items relating to impairments of around $1.0 billion" — transition-business impairment risk in 2Q26 outlook
- [filings/bodies/9e846a677d72f46e.txt] "Net debt at the end of the third quarter is expected to be in the range of $13.5 to 14.5 billion (2Q 2026: $22.3 billion)." — forward deleveraging path if proceeds land as guided
- [filings/bodies/9e846a677d72f46e.txt] "post-tax adjusting items relating to impairments in the range of $3.0 to 4.5 billion" — large non-underlying charges still in the pipeline
**Screen reconciliation (vs `screening_snapshot.json`, as of memo date):** Raw signal **hold** (manifest `screen_run_manifest.json` had **buy** on 2026-09-15 with more model/family passes). `adjusted_signal` is also **hold** (no further downgrade). FCF: filing-aligned **£11,272m** (FY2025) vs screen TTM **£17,024m** — FCF Yield fails; statutory **basic EPS growth ~−85%** (filings) vs screen TTM adjusted growth **3.05%** — Dividend Growth fails despite **~2.23×** filing FCF/dividend coverage (`interim_dividend_cut_flagged`: false). Yield **4.5%** but High Dividend Yield family fails; debt/equity **87%** keeps Financial Health failed.
---

Numbers:
- Net debt | $22.2 billion | FY2025 | [filings/bodies/ch_00102498_MzUyMjUzNDU3OWFkaXF6a2N4.txt]
- Profit attributable to bp shareholders | $0.1bn | FY2025 | [filings/bodies/ch_00102498_MzUyMjUzNDU3OWFkaXF6a2N4.txt]
- Underlying RC profit | $7.5 billion | FY2025 | [filings/bodies/ch_00102498_MzUyMjUzNDU3OWFkaXF6a2N4.txt]
- Net cash from operating activities | $24.5 billion for 2025 | FY2025 | [filings/bodies/ch_00102498_MzUyMjUzNDU3OWFkaXF6a2N4.txt]
- Filing-aligned FCF | £11,272,000,000 | FY2025 | [screening_snapshot.json] (policy basis filing_aligned; Yahoo annual bridge—flagged in screen, not re-derived from CH body)
- Debt/equity | 87.465% | screen date | [screening_snapshot.json]
---

Thesis breaks:
- FY2025-style IFRS profit near $0.1bn persists into the next annual accounts with no offsetting underlying RC/cash recovery.
- Castrol (~$6bn) and broader divestment proceeds miss plan and net debt remains above the $14–18bn 2027 target after hybrids/settlements.
- Transition impairments exceed guided ranges and undermine stated dividend/capex discipline without balance-sheet repair.
- Governance or operational failures (e.g. repeat chair removal, material safety/process events) coincide with Middle East-driven production/refining disruption.

### Memo B

- **Verdict:** caution · **Risk:** medium · **Confidence:** 0.7
- **Rationale:** Research weakens the buy: FY2025 statutory profit was $0.1bn versus $7.5bn underlying RC profit, the later screen is hold on FCF-basis and earnings-growth gaps, and FY2025 dividend cover remains 2.23× with the dividend raised.
- **Risk tags:** cyclical, governance, leverage, accounting

Evidence:
- [filings/bodies/ch_00102498_MzUyMjUzNDU3OWFkaXF6a2N4.txt] "profit* of $7.5 billion*, despite a weaker price" — FY2025 underlying RC profit in a weaker price year; the following lines state operating cash flow of $24.5 billion.
- [filings/bodies/ch_00102498_MzUyMjUzNDU3OWFkaXF6a2N4.txt] "provided by operating activities of $24.5 billion for 2025 and $27.3 billion for 2024 and total cash capital expenditure of $14.5 billion for 2025 and $16.2 billion for 2024" — FY2025 filing cash identity. Operating cash flow less total capital expenditure was (10)% versus 2024. Yahoo fallback FCF is 11,272m on capex of 13,221m; the snapshot labels that figure filing-aligned GBP 11,272m. Screen TTM FCF is 17,024m. Yahoo quarterly TTM FCF to 30 Sep 2026 is 23,393m.
- [filings/bodies/ch_00102498_MzUyMjUzNDU3OWFkaXF6a2N4.txt] "attributable to bp shareholders of $0.1 billion and total equity at the end of 2025 of $74.0 billion respectively." — FY2025 statutory profit. Yahoo fallback basic EPS fell from 0.0238 (2024) to 0.0035 (2025), matching screening_inputs basic_eps_growth_pct of -0.853, against screen TTM earnings growth of 3.05.
- [filings/bodies/ch_00102498_MzUyMjUzNDU3OWFkaXF6a2N4.txt] "share buyback and fully allocate excess cash*" — FY2025 decision, in the preceding line, to suspend the buyback and apply excess cash to the balance sheet.
- [filings/bodies/acc5f13b25ec0afb.txt] "Shareholder returns : 2Q 2026 dividend per ordinary share of 8.66 cents, 4% increase." — No interim cut. The September buy run passed the dividend family and snapshot cover is 2.23×; the later hold fails dividend growth on earnings, not on cover below 1.0×. The same results show 1H26 profit attributable of 7,753 ($ million) versus 2,316 in 1H25.
- [filings/bodies/df6a1cd88bf86224.txt] "Albert Manifold should no longer serve as Chair and Director with immediate effect. This follows serious concerns raised to the Board related to important governance standards" — Board removal of the chair on 26 May 2026. Ian Tyler was later appointed chair.
- [filings/bodies/9e846a677d72f46e.txt] "Net debt at the end of the third quarter is expected to be in the range of $13.5 to 14.5 billion (2Q 2026: $22.3 billion)." — 3Q26 guidance only. Reported 3Q26 results are not in the filing set. End-2025 net debt was $22.2 billion and finance debt was $58.0bn.
- [filings/bodies/9e846a677d72f46e.txt] "post-tax adjusting items relating to impairments in the range of $3.0 to 4.5 billion." — 3Q26 expected charges, mainly transition assets in gas and low carbon energy, outside underlying RC profit.

Numbers:
- Underlying RC profit | $7.5 billion* | 2025 | [filings/bodies/ch_00102498_MzUyMjUzNDU3OWFkaXF6a2N4.txt]
- Profit attributable to bp shareholders | $0.1 billion | 2025 | [filings/bodies/ch_00102498_MzUyMjUzNDU3OWFkaXF6a2N4.txt]
- Net cash provided by operating activities | $24.5 billion | 2025 | [filings/bodies/ch_00102498_MzUyMjUzNDU3OWFkaXF6a2N4.txt]
- Total cash capital expenditure | $14.5 billion | 2025 | [filings/bodies/ch_00102498_MzUyMjUzNDU3OWFkaXF6a2N4.txt]
- Screen filing-aligned FCF (snapshot labels GBP; Yahoo annual fallback) | 11272000000.0 | FY2025 | [screening_snapshot.json]
- Screen TTM FCF | 17024000000.0 | TTM | [screening_snapshot.json]

Thesis breaks:
- A reported ordinary-dividend cut, or free cash flow after total cash capital expenditure covering the dividend at below 1.0×.
- Reported net debt at 3Q26 or the 2026 year-end still above the end-2025 $22.2 billion, so the guided fall to $13.5–14.5 billion does not occur.
- Withdrawal of the $14–18bn end-2027 net-debt target, or finance debt rising from the end-2025 $58.0bn without an offsetting disposal inflow.
- A further chair or chief executive removal, or a restatement that removes the $7.5bn underlying RC profit base.

## 2. FIS (FIS) — sp500

Screen `strong_buy` on 2026-11-09; operating decline `clear`, sector `sound`; RSI 29.44; 21 filing bodies. Ratings key: `sp500__FIS`.

### Memo A

- **Verdict:** caution · **Risk:** medium · **Confidence:** 0.72
- **Rationale:** Statutory FY2025 free cash flow covers the dividend, but gain-inflated GAAP earnings, $20.8bn of debt with buybacks paused, and Banking goodwill headroom of only about 7% weaken the strong buy while the adjusted signal is still strong_buy.
- **Risk tags:** leverage, accounting, competitive

Evidence:
- [filings/bodies/c08a7e1183c9815a.txt] "As of September 30, 2026, debt outstanding totaled $20.8 billion." — Debt after the Issuer Solutions acquisition. The same exhibit shows interest expense, net of (596) versus (279) for the nine months ($ millions). snapshots/20260725T101234Z.json adjusted_signal remains strong_buy, equal to the raw signal, so this leverage tension is still open.
- [filings/bodies/c08a7e1183c9815a.txt] "The Company expects to resume meaningful share repurchases once it has achieved its target gross leverage of approximately 2.8x." — Buybacks and M&A are paused to delever. The prior sentence in that release says the quarterly dividend continues, with per-share growth targeted in line with adjusted EPS growth, guided at 1.2–2.4%.
- [filings/bodies/45ecdd60b95ea64e.txt] "Based on these tests, we concluded that the estimated fair value of the Banking reporting unit exceeded its carrying amount by approximately 7 %" — No goodwill charge was recognised at 30 September 2026, but Banking goodwill in that 10-Q rollforward is $19,917 million of $25,002 million total. Headroom this thin weakens the screen quality and P/B case.
- [filings/bodies/c08a7e1183c9815a.txt] "excludes the gain on sale, net of tax, which is recorded within Equity method investment earnings (loss), net of tax." — The Worldpay sale gain (closed 9 January 2026) sits in nine-month equity-method earnings of 2,214 ($ millions). GAAP diluted EPS is $5.71 versus $(0.24); excluding equity-method earnings the result is 740 versus 564. screening_snapshot.json Yahoo diluted EPS is 4.58 for Q1 2026 against 0.45 for Q2 2026. The 25 July screen P/E of 7.8 and the GARP passes are not confirmed as run-rate earning power. Pro forma revenue growth outlook in the same release is 3.1–3.6%.
- [filings/bodies/c08a7e1183c9815a.txt] "Free cash flow reflects net cash provided by operating activities less capital expenditures (additions to property and equipment and additions to software from the statement of cash flows)." — Company free cash flow deducts software as well as PP&E. Nine months to 30 September 2026: operating cash flow 2,183, free cash flow 1,384, dividends paid (687), cover above 1.0×. FY2025 statutory free cash flow of 2454000000.0 (continuing-operations operating cash flow 2608000000.0 minus PP&E capex 154000000.0) versus dividends_paid 847000000.0 is also above 1.0×, and matches the 25 July screen FCF of 2446874880.0. It diverges from screening_snapshot.json free_cashflow 1827000000.0 and Yahoo TTM free cash flow 1921000000.0 through 30 June 2026 (TTM capex -1055000000.0). Dividend-family passes are not in tension with cover below 1.0×.
- [filings/bodies/45ecdd60b95ea64e.txt] "Cash dividends declared ($ 0.44 per share per quarter)" — The 2026 declaration is above the $0.40 per share per quarter comparative in the same 10-Q, which fits the dividend-growth pass. The screen yield of 4.2% is not re-derived; these extracts do not state a share price.
- [filings/bodies/0b24b28f0619f894.txt] "Larger clients may use their negotiating leverage to seek price reductions from us when they renew a contract" — Filing competitive risk, consistent with low-single-digit pro forma growth rather than a GARP growth story.
- [filings/bodies/0b24b28f0619f894.txt] "We funded the Issuer Solutions Acquisition through a combination of approximately $7.7 billion of new debt and the 2026 Worldpay Minority Interest Sale." — Source of the 2026 debt step-up. The transaction closed on 9 January 2026.

Numbers:
- free_cashflow | 2454000000.0 | year ended 2025-12-31 | [sec_companyfacts.json]
- operating_cashflow | 2608000000.0 | year ended 2025-12-31 | [sec_companyfacts.json]
- capital_expenditure | 154000000.0 | year ended 2025-12-31 | [sec_companyfacts.json]
- dividends_paid | 847000000.0 | year ended 2025-12-31 | [sec_companyfacts.json]
- debt outstanding | $20.8 billion | as of 30 September 2026 | [filings/bodies/c08a7e1183c9815a.txt]
- Banking fair-value headroom | approximately 7 % | as of 30 September 2026 | [filings/bodies/45ecdd60b95ea64e.txt]

Thesis breaks:
- A Banking goodwill impairment, which the 30 September 2026 test says could be material if the roughly 7% fair-value headroom is lost.
- Company-defined free cash flow, after software as well as PP&E, covering dividends by less than 1.0×, or a cut from the $0.44 quarterly dividend.
- Gross leverage failing to move toward the stated 2.8× target, with debt rising further from $20.8 billion or interest absorbing the free-cash-flow surplus.
- An uninsured litigation loss that is material to results. The Merchant Solutions securities settlement, granted final approval on 9 July 2026, is described as largely insured and not material; derivative claims were only partially stayed.

### Memo B

- **Verdict:** accumulate · **Risk:** medium · **Confidence:** 0.68
- **Rationale:** FY2025 SEC continuing FCF (~$2.45bn) covers dividends (~$847m), supporting cheapness/dividend screens, but Yahoo FCF is lower and post-acquisition debt (~$16.9bn at Sep-2026) moderates the strong-buy signal.
- **Risk tags:** leverage, regulatory, competitive, accounting

Evidence:
- [filings/bodies/c08a7e1183c9815a.txt] "Net cash provided by operating activities was $976 million and Free cash flow 1 was $862 million" — Q3 2026 operating cash generation and management-defined FCF
- [filings/bodies/45ecdd60b95ea64e.txt] "Total debt, including current portion 16,865 10,353" — leverage step-up after FY2025 year-end (Sep-2026 vs Dec-2025)
- [filings/bodies/45ecdd60b95ea64e.txt] "Goodwill 25,002 17,762" — goodwill inflation tied to scale of recent portfolio change
- [filings/bodies/9b87e85d0ba289d6.txt] "aggregate principal amount of $8 billion of senior secured term loans to fund the acquisition" — committed financing for Issuer Solutions acquisition
- [filings/bodies/0b24b28f0619f894.txt] "2024 Worldpay Sale") of a 55% equity interest in our Worldpay Merchant Solutions business" — structural portfolio reshape and residual Worldpay exposure
- [filings/bodies/0b24b28f0619f894.txt] "Any of the risks described herein, as well as risks currently unknown or immaterial, could result in a significant adverse effect" — broad risk-factor framing
- [filings/bodies/0b24b28f0619f894.txt] "Security breaches, privacy breaches, cyberattacks, unintentional disclosures of confidential information" — core operational/regulatory risk for a financial-technology vendor

Numbers:
- Continuing operating cash flow | 2608000000.0 | FY2025 (period end 2025-12-31) | [sec_companyfacts.json]
- PP&E capital expenditure | 154000000.0 | FY2025 | [sec_companyfacts.json]
- Filing-derived FCF (OCF − PP&E capex) | 2454000000.0 | FY2025 | [sec_companyfacts.json]
- Common dividends paid | 847000000.0 | FY2025 | [sec_companyfacts.json]
- Total debt, including current portion | 16,865 | Sep-2026 (in millions) | [filings/bodies/45ecdd60b95ea64e.txt]
- Free cash flow (Yahoo) | 1827000000.0 | FY2025 | [financials_annual.json] — used only to note divergence from SEC PP&E-based FCF; screen `screening_snapshot.json` also shows `free_cashflow` 1,827,000,000 vs SEC 2,454,000,000
**Screen reconciliation:** Raw signal `strong_buy` (`screening_snapshot.json`, `snapshots/20260725T101234Z.json`); `adjusted_signal` is also `strong_buy` (no quantitative overlay downgrade in supplied snapshots). Dividend-family passes align with FY2025 filing cover (~2.9× on SEC FCF/dividends). Cheapness/FCF-yield inputs partly reflect Yahoo/TTM FCF (~$1.92bn TTM in `screening_snapshot.json`) or composite FCF (~$2.45bn in snapshot `key_metrics`), not identical to statutory continuing OCF minus PP&E capex alone.

Thesis breaks:
- Filed annual common dividends exceeding continuing free cash flow (OCF less PP&E capex) for two consecutive years without a disclosed, durable restructuring of capex or working capital
- Reported total debt rising further with net cash materially below year-end 2025 ($599m at 31 Dec 2025 per interim balance sheet) and no credible deleveraging path in subsequent filings
- Material goodwill impairment or failed integration evidence explicitly linking Issuer Solutions to covenant pressure or liquidity strain
- A disclosed loss of a major banking or capital-markets client contract that management states will materially reduce recurring revenue in the core FIS segments

## 3. PLS.AX (PLS.AX) — asx200

Screen `buy` on 2026-11-09; operating decline `clear`, sector `sound`; RSI 42.15; 24 filing bodies. Ratings key: `asx200__PLS.AX`.

### Memo A

- **Verdict:** caution · **Risk:** high · **Confidence:** 0.7
- **Rationale:** FY26 profit and net cash support quality, but unverified Yahoo FCF, a weaker September quarter and committed A$1.9bn P2000 capex weaken the buy.
- **Risk tags:** cyclical

Evidence:
- [filings/bodies/b830a4c9aebe5908.txt] "Group revenue increased 152% to $1,934M, driven by a 121% increase in average realised price to US$1,488/t (SC5.2 basis), and record sales volume of 891.6kt." — FY26 profit is price-led. Yahoo FY2026 revenue in financials_annual.json is 1539710000; filing revenue is $1,934M. Yahoo net income 525761000 aligns with filing NPAT of $526M.
- [filings/bodies/b830a4c9aebe5908.txt] "this represents a dividend pay out ratio of ~2 2% of FY26 adjusted free cash flow14. This represents a distribution of ~$161M to shareholders." — FY26 dividend cover on the company’s adjusted free cash flow is above 1.0× (~$161M). Dividend-family models in snapshots/20261030T074031Z.json failed, and interim_dividend_cut_flagged is false. No cover-below-1.0× tension.
- [filings/bodies/b830a4c9aebe5908.txt] "Adjusted free cash flow is defined as statutory cashflow from operating activities less tax paid / payable less sustaining capital" — Filing adjusted FCF deducts tax and sustaining capital. screening_snapshot.json free_cashflow of 1020354000.0 matches Yahoo FY2026 annual FCF; quarterly cash flow is empty, so TTM is unverified. The 30 October snapshot’s adjusted_signal stays buy, equal to the raw signal. Its separate screen TTM of 800153600.0 (labelled USD) is also unverified and is not a filing figure.
- [filings/bodies/c09f130d76138950.txt] "Revenue of $563M was 24% lower, reflecting a lower average estimated realised price and sales volumes affected by shipment timing, partly offset by favourable FX movements." — September quarter FY27 revenue and realised price are already below the June quarter, so FY26 earnings are not a run-rate for the buy.
- [filings/bodies/c09f130d76138950.txt] "As at 26 October 2026 the average estimated realised price for ~5.2% Li2O grade sales in the quarter had reduced to US$1,754/t." — Estimated realised price was marked down again after the quarter end.
- [filings/bodies/ea1b43c0732c2a00.txt] "The P2000 FID project capital expenditure of A$1.9B includes the previously announced pre-FID expenditure approved in June 2026." — Growth capex of A$1.9B is committed, with first production expected in the September quarter of calendar 2029. FY27 capex guidance is A$1,130–1,195M, against FY26 capex of $328M.
- [filings/bodies/c09f130d76138950.txt] "Net Cash/(Net Debt)7 A$M 1,277 1,339 (5)" — Net cash at 30 September 2026 (leases excluded) is why this is a caution rather than a pass. Cash was A$2,217M.

Numbers:
- Revenue | $M 1,934 | FY26 | [filings/bodies/b830a4c9aebe5908.txt]
- Net profit/(loss) after tax | $M 526 | FY26 | [filings/bodies/b830a4c9aebe5908.txt]
- Cash margin from operations | $M 1,357 | FY26 | [filings/bodies/b830a4c9aebe5908.txt]
- Revenue | A$M 563 | September quarter FY27 | [filings/bodies/c09f130d76138950.txt]
- Capex | A$M 1,130 – 1,195 | FY27 guidance | [filings/bodies/c09f130d76138950.txt]
- free_cashflow | 1020354000.0 | Yahoo FY2026 annual; TTM suppressed | [screening_snapshot.json]

Thesis breaks:
- A later filing showing realised prices back at the FY25 level of US$672/t, with cash margin from operations no longer covering sustaining capital.
- Net cash of A$1,277M at 30 September 2026 turning to net debt before P2000 first production while the A$1.9B spend stays committed.
- Adjusted free cash flow, once stated in dollars, covering the dividend by less than 1.0×, or the dividend being suspended, with FY27 capex still guided at A$1,130–1,195M.
- Unit operating cost (FOB) sustained above the FY27 guide of A$575–625/t.

### Memo B

- **Verdict:** accumulate · **Risk:** high · **Confidence:** 0.7
- **Rationale:** FY26 filings show strong cash margin, profitability and a modest final dividend, supporting the FCF-yield-led buy screen; empty Yahoo quarterly cash flow keeps TTM FCF unverified and lithium cyclicality caps conviction.
- **Risk tags:** cyclical, leverage, competitive

Evidence:
- [filings/bodies/b830a4c9aebe5908.txt] "Cash margin from operations $M 1,357 192 608" — FY26 operating cash generation far above FY25, backing cash/FCF-oriented screen inputs (not identical to statutory FCF).
- [filings/bodies/b830a4c9aebe5908.txt] "Net profit/(loss) after tax $M 526 (196) 369" — Sharp FY26 earnings recovery vs FY25 loss supports quality/earnings screens after the down-cycle year.
- [filings/bodies/b830a4c9aebe5908.txt] "Final dividend of 5  cents per share (fully franked) determined, representing a ~$161M distribution to" — Dividend resumed at low payout (~22% of company-adjusted FCF per filing); not a high-yield screen story.
- [filings/bodies/928ce56ce0b52368.txt] "The Board of PLS did not declare a final dividend payment for FY25 in line with the Company's Capital" — Prior-year dividend omission shows payout is cycle-dependent.
- [filings/bodies/c664bba741782680.txt] "No interim dividend has been declared, consistent with the Company's capital management framework and" — H1 FY26 skipped interim dividend (policy, not flagged as a cut in sources).
- [filings/bodies/b830a4c9aebe5908.txt] "supported by strong operating cash generation and a successful inaugural US$600M bond issuance." — Balance-sheet strength with new debt layer; relevant to leverage risk.
- [filings/bodies/ea1b43c0732c2a00.txt] "The P2000 FS supports investment of approximately A$1.9 billion (B) in P2000 and delivers an incremental" — Large growth capex ahead; future FCF available to equity is not FY26 run-rate.

Numbers:
- Underlying EBITDA | $1,137M | FY26 | [filings/bodies/b830a4c9aebe5908.txt]
- Net profit/(loss) after tax | $526M | FY26 | [filings/bodies/b830a4c9aebe5908.txt]
- Cash margin from operations | $1,357M | FY26 | [filings/bodies/b830a4c9aebe5908.txt]
- Capex | $328M | FY26 | [filings/bodies/b830a4c9aebe5908.txt]
- Cash balance | $2,290M | FY26 | [filings/bodies/b830a4c9aebe5908.txt]
- Final dividend | 5 cps (fully franked) | FY26 | [filings/bodies/b830a4c9aebe5908.txt]
*Screen reconciliation:* `screening_snapshot.json` / snapshot list **buy** with FCF ~$1.02B (Yahoo FY2026 in `financials_annual.json`; quarterly cash flow empty, so TTM suppressed). That aligns directionally with FY26 filing cash margin ($1,357M) less capex ($328M), but is not filing-defined adjusted FCF. Snapshot policy FCF (~$800M USD) and failed **Earnings Quality** / **Piotroski** (OCF vs earnings) remain open; `adjusted_signal` is still **buy**.

Thesis breaks:
- FY26-style reversal: statutory loss and cash margin from operations back near FY25 levels ($192M or below) on sustained weak lithium pricing.
- Company-reported adjusted free cash flow no longer covers dividends and sustaining capital while P2000 (~A$1.9B) proceeds without adequate liquidity.
- Material covenant, refinancing or equity dilution stress tied to the US$600M notes or growth funding (not evidenced in files as of 2026-12-02).
- Final dividend withdrawn again alongside negative NPAT, mirroring FY25 capital framework behaviour.

## 4. AAI.AX (AAI.AX) — asx200

Screen `strong_buy` on 2026-11-09; operating decline `clear`, sector `sound`; RSI 50.77; 61 filing bodies. Ratings key: `asx200__AAI.AX`.

### Memo A

- **Verdict:** accumulate · **Risk:** medium · **Confidence:** 0.72
- **Rationale:** SEC/ASX Alcoa filings align Yahoo FCF and 9M earnings strength with the strong-buy screen, but AliGroup leverage, commodity cyclicality, and a polluted filing index (UK AAI) limit conviction.
- **Risk tags:** cyclical, leverage, regulatory

Evidence:
- [filings/bodies/45617e6299b6acec.txt] "Generated $643 million in cash from operations; free cash flow was $472 million" — 3Q26 cash generation matches screening_snapshot quarterly FCF (Yahoo-sourced, not re-stated in 10-Q text).
- [filings/bodies/ead52807c049bfbe.txt] "CASH PROVIDED FROM OPERATIONS" / "1,072" (nine months ended 30 September 2026) — 9M operating cash exceeds FY2025 screen OCF of $1,185m only in part of the year; TTM screen metrics are Yahoo-blended.
- [filings/bodies/ead52807c049bfbe.txt] "Capital expenditures" / "(476)" (nine months ended 30 September 2026) — 9M capex; with $1,072m OCF implies ~$596m FCF (9M), above FY2025 filing-consistent FCF $567m in financials_annual.json (Yahoo).
- [filings/bodies/ead52807c049bfbe.txt] "Net income" / "$1,308" (nine months ended 30 September 2026) — filing-backed earnings growth vs prior 9M $917m supports quality/GARP-style screen passes.
- [filings/bodies/f0141768272fa670.txt] "Distribution Amount" / "USD 0.10000000" — quarterly dividend policy; 9M common dividends $80m in 10-Q versus $1,072m OCF implies strong cover (dividend-family passes not tied to implausible ~85% yields in older snapshots).
- [filings/bodies/ead52807c049bfbe.txt] "The net proceeds of these issuances were $2,592, reflecting certain issuance costs." — AliGroup funding adds leverage risk after strong-buy signal.
- [filings/bodies/ead52807c049bfbe.txt] "On October 15, 2026, South32 shareholders approved the Transaction." — deal progress supports strategic thesis but closure/regulatory risk remains open to H1 2027.

Numbers:
- Free cash flow (3Q26) | $472 million | Q3 2026 | [filings/bodies/45617e6299b6acec.txt]
- Cash from operations (9M) | $1,072 | Nine months ended 30 Sep 2026 | [filings/bodies/ead52807c049bfbe.txt]
- Capital expenditures (9M) | $(476) | Nine months ended 30 Sep 2026 | [filings/bodies/ead52807c049bfbe.txt]
- Net income (9M) | $1,308 | Nine months ended 30 Sep 2026 | [filings/bodies/ead52807c049bfbe.txt]
- Quarterly dividend (CDI) | USD 0.10000000 | Period ending 30/9/2026 | [filings/bodies/f0141768272fa670.txt]
- Free cash flow (FY, Yahoo) | 567000000.0 | FY 2025 | [financials_annual.json] — used only to reconcile screen `free_cashflow` 567m; quarterly filing totals drive TTM.

Thesis breaks:
- Government or other condition blocks AliGroup closing after South32 shareholder approval, leaving ~$2.6bn acquisition debt without the intended asset base.
- Sustained quarterly free cash flow at or below the 1Q 2026 pattern (screen/Yahoo: -$298m for period ended 31 Mar 2026) without offsetting quarters.
- Filing-reported 9M net income falls sharply while cap-ex and acquisition cash needs remain elevated, eroding dividend cover from current levels.
- Material impairment or litigation disclosure in subsequent 10-Q/10-K risk-factor updates beyond what is in the supplied 30 Sep 2026 10-Q.
- Reconciliation note:** `screening_snapshot.json` shows `signal` strong_buy, FCF $567m (FY2025/Yahoo) and TTM FCF $890m; 3Q26 press release FCF $472m and 9M OCF $1,072m in the 10-Q are consistent with Yahoo quarters but are not a single annual filing line. No `adjusted_signal` field appears in the supplied snapshot. The filings index includes many unrelated UK “Amazing AI” RNS items; this verdict uses Alcoa SEC/ASX bodies only.

### Memo B

- **Verdict:** caution · **Risk:** medium · **Confidence:** 0.7
- **Rationale:** Filings confirm Q3 cash generation and dividend cover, but weaken the strong buy: screen FCF of $567m matches Yahoo FY2025, while $2.6bn of notes and an unclosed $3.1bn cash deal leave post-deal leverage unresolved.
- **Risk tags:** cyclical, leverage, pension, regulatory

Evidence:
- [filings/bodies/45617e6299b6acec.txt] "• Generated $643 million in cash from operations; free cash flow was $472 million" — Q3 2026 cash generation; matches the snapshot’s quarterly FCF, not its $567m screen figure.
- [filings/bodies/45617e6299b6acec.txt] "• Finished the third quarter 2026 with a cash balance of $4.4 billion, including $2.6 billion of financing obtained for the acquisition" — Headline cash, and therefore net debt of 414, includes acquisition funding not yet spent.
- [filings/bodies/ead52807c049bfbe.txt] "consisting of $3,100 of cash and approximately 17 million shares of Alcoa common stock (which may, in part, be delivered in the" — AliGroup consideration (10-Q figures in millions); close still guided to the first half of 2027.
- [filings/bodies/ead52807c049bfbe.txt] "6.875% Senior Notes due 2036 (the 2036 Notes), respectively. The net proceeds of these issuances were $2,592, reflecting certain" — September 2026 notes (with the $1,500 6.625% 2034 notes) raised to fund the cash consideration.
- [filings/bodies/f0141768272fa670.txt] "USD 0.10000000" — Quarterly distribution for the period ended 30/9/2026. The snapshot has no dividend-model flags; filing cash dividends are covered.
- [filings/bodies/ead52807c049bfbe.txt] "$80 of dividends paid on stock." — Nine-month 2026 dividend cash, against cash from operations of 1,072 (in millions). Cover is above 1.0×; there is no cut in these notices.
- [filings/bodies/ead52807c049bfbe.txt] "Average alumina prices increased 8 percent and average aluminum prices decreased 10 percent in the third quarter of 2026 compared" — Sequential commodity move. The snapshot has no adjusted_signal and no yield field.
- [filings/bodies/45617e6299b6acec.txt] "Plus: Net pension / OPEB liability" — Bridge item at 30 September 2026; the same column’s figure is 555 (in millions).

Numbers:
- Free cash flow | $472 million | quarter ended 30 September 2026 | [filings/bodies/45617e6299b6acec.txt]
- CASH PROVIDED FROM OPERATIONS | 1,072 | nine months ended 30 September 2026 (in millions) | [filings/bodies/45617e6299b6acec.txt]
- Dividends paid on Alcoa common stock | (80) | nine months ended 30 September 2026 (in millions) | [filings/bodies/45617e6299b6acec.txt]
- Net debt | 414 | 30 September 2026 (in millions; 851 at 31 December 2025) | [filings/bodies/45617e6299b6acec.txt]
- Net pension / OPEB liability | 555 | 30 September 2026 (in millions) | [filings/bodies/45617e6299b6acec.txt]
- free_cashflow | 567000000.0 | snapshot field, period not labelled; equals Yahoo FY2025 Free Cash Flow | [screening_snapshot.json]

Thesis breaks:
- A reported period in which cash from operations less capital expenditure is below dividends paid on common stock, or a cut to the USD 0.10 quarterly distribution.
- Termination of the AliGroup deed, or failure of the remaining approvals, with the notes’ special mandatory redemption and a disclosed termination cost that removes the 30 September 2026 cash surplus over debt.
- A reported quarter of negative cash from operations and negative net income attributable to Alcoa, extending the third-quarter fall in average aluminium prices.
- Post-completion accounts in which the $3,100 million cash outlay, the new notes, and the contingent consideration of up to $750 million leave free cash flow below the quarterly dividend.
