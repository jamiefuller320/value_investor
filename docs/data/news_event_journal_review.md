# News event journal (observe-only)

- Generated: `2026-12-06T10:37:46.326422+00:00`
- Source pool: `buy_boundary`
- Mode: `rolling`
- Extractor: `headline-rules-v1.1`
- Cohort tickers: **128** (with news: **84**)
- Articles walked: **829**
- Issuer rejects: **2**
- Events kept: **353**
- Later filings available: **341**
- Filing-confirmed: **291**
- Seek richer source (insufficient facts): **133**

## Rule confirmation (later filings, not live scores)

| type | events | later filings | confirmed | rate | seek richer | status |
|---|---:|---:|---:|---:|---:|---|
| `leadership` | 66 | 64 | 40 | 62% | 0 | promising |
| `m_and_a` | 247 | 237 | 223 | 94% | 122 | promising |
| `contract` | 14 | 14 | 7 | 50% | 7 | promising |
| `strategy` | 26 | 26 | 21 | 81% | 4 | promising |

## Recent events

| date | ticker | type | confirm | evidence | claim |
|---|---|---|---|---|---|
| 2026-11-27 | `IMB.L` | `m_and_a` | pending | sufficient | Altria’s Potential Acquisition Of Imperial Brands Is ‘No Doubt Accretive,’ Says Stifel |
| 2026-11-28 | `HOC.L` | `m_and_a` | pending | seek | AkzoNobel stock: UK merger remedy clears a key hurdle - ad-hoc-news.de |
| 2026-11-28 | `HOC.L` | `leadership` | pending | sufficient | AXA stock: Jon Walker named interim UK and Ireland CEO - ad-hoc-news.de |
| 2026-11-30 | `NWG.L` | `leadership` | unconfirmed | sufficient | NatWest names ex-BBVA finance chief Gomez-Bravo as CFO to succeed Murray |
| 2026-11-30 | `RHIM.L` | `m_and_a` | body_match | sufficient | RHI Magnesita Agrees Recommended Offer for Vesuvius - TipRanks |
| 2026-11-30 | `RHIM.L` | `m_and_a` | body_match | sufficient | RHI Magnesita (RHIM) Agrees Recommended £1.38bn Cash and Share Acquisition of Vesuvius plc - kalkine.co.uk |
| 2026-12-01 | `NWG.L` | `leadership` | unconfirmed | sufficient | What Should NatWest Group (LSE:NWG) Expect From Its New CFO? |
| 2026-12-01 | `RHIM.L` | `m_and_a` | body_match | sufficient | RHI Magnesita to acquire Vesuvius at 47% premium; shares rise 3% - CNBC TV18 |
| 2026-12-01 | `RHIM.L` | `m_and_a` | body_match | sufficient | Why Is RHI Magnesita (LSE:RHIM) Stock in Focus This Week After Agreeing a Vesuvius Takeover? - Kalkine Media |
| 2026-12-01 | `SCT.L` | `m_and_a` | pending | seek | REG - Softcat PLC - Completion of Acquisition of GDT - TradingView |
| 2026-12-02 | `CNA.L` | `m_and_a` | pending | seek | Centrica plc (LSE:CNA) Gains as Interim Dividend Growth, Severn Acquisition and Sizewell B Extension Shape Sentiment - kalkine.co.uk |
| 2026-12-06 | `SCT.L` | `m_and_a` | pending | seek | Softcat (LSE:SCT) Stock May Be 33% Undervalued On Its $1.1B Acquisition - Simply Wall St |

## Insufficient evidence (seek richer source later)

| date | ticker | type | missing | claim |
|---|---|---|---|---|
| 2026-11-24 | `COST.L` | `m_and_a` | size, likelihood | Fair market value of ESOP shares constitutes cost of acquisition under Section 49(2-AA) even if perquisite was taxed in UK, not India: ITAT Mumbai - SCC Online |
| 2026-11-25 | `EZJ.L` | `m_and_a` | size | easyJet Profit Slumps Ahead of Apollo Takeover as Fuel Costs Jump |
| 2026-11-26 | `IMB.L` | `m_and_a` | size, likelihood | Imperial Brands Shares Hit Nine-Year High as Japan Tobacco Reportedly Explores Takeover - Yahoo Finance UK |
| 2026-11-27 | `IMB.L` | `m_and_a` | size | Imperial Brands: What a Potential Altria Takeover Means for the Stock - Morningstar |
| 2026-11-28 | `HOC.L` | `m_and_a` | size, likelihood | AkzoNobel stock: UK merger remedy clears a key hurdle - ad-hoc-news.de |
| 2026-12-01 | `SCT.L` | `m_and_a` | size, likelihood | REG - Softcat PLC - Completion of Acquisition of GDT - TradingView |
| 2026-12-02 | `CNA.L` | `m_and_a` | size, likelihood | Centrica plc (LSE:CNA) Gains as Interim Dividend Growth, Severn Acquisition and Sizewell B Extension Shape Sentiment - kalkine.co.uk |
| 2026-12-06 | `SCT.L` | `m_and_a` | likelihood | Softcat (LSE:SCT) Stock May Be 33% Undervalued On Its $1.1B Acquisition - Simply Wall St |

## Coverage notes

- Observe-only: does not modify screen weights, paper knobs, or AI-judgment prompts.
- Input is existing news_manifest title+teaser — no article HTML and no IR crawl.
- Issuer gate reuses headline_relevant_to_issuer plus a short-EPIC currency reject.
- Filing confirmation looks at later filings_index headlines/bodies already on disk.
- Forward returns use archive snapshots (same family as trajectory evidence).
- Insufficient size/likelihood after title+teaser+confirming filing sets seek_richer_source (planned next: guardian_open_platform); nothing is fetched yet.
- Do not promote a rule into the live path until confirmation_rate is promising and later-filing n ≥ 4.
- Archive history is thin (0 snapshots); 12w labels stay sparse.
