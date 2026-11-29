# News event journal (observe-only)

- Generated: `2026-11-29T10:38:25.800347+00:00`
- Source pool: `buy_boundary`
- Mode: `rolling`
- Extractor: `headline-rules-v1.1`
- Cohort tickers: **132** (with news: **87**)
- Articles walked: **470**
- Issuer rejects: **15**
- Events kept: **335**
- Later filings available: **326**
- Filing-confirmed: **278**
- Seek richer source (insufficient facts): **130**

## Rule confirmation (later filings, not live scores)

| type | events | later filings | confirmed | rate | seek richer | status |
|---|---:|---:|---:|---:|---:|---|
| `leadership` | 63 | 61 | 39 | 64% | 0 | promising |
| `m_and_a` | 232 | 225 | 211 | 94% | 119 | promising |
| `contract` | 14 | 14 | 7 | 50% | 7 | promising |
| `strategy` | 26 | 26 | 21 | 81% | 4 | promising |

## Recent events

| date | ticker | type | confirm | evidence | claim |
|---|---|---|---|---|---|
| 2026-11-21 | `SRP.L` | `m_and_a` | unconfirmed | seek | Serco Group (LSE:SRP) Agrees to Acquire QinetiQ's US Business as Its Plans Progress Below FTSE 100 - Kalkine Media |
| 2026-11-23 | `VCT.L` | `leadership` | unconfirmed | sufficient | New CFO Appointment Could Be A Key Moment For Victrex (LSE:VCT) |
| 2026-11-24 | `SHAW.L` | `m_and_a` | unconfirmed | seek | D. E. Shaw & Co. Reports 1.02% Cash-Settled Derivative Stake in DCC Energy plc Amid Irish Takeover Proceedings - Kalkine Media |
| 2026-11-24 | `COST.L` | `m_and_a` | pending | seek | Fair market value of ESOP shares constitutes cost of acquisition under Section 49(2-AA) even if perquisite was taxed in UK, not India: ITAT Mumbai - SCC Online |
| 2026-11-25 | `EZJ.L` | `m_and_a` | body_match | seek | easyJet Profit Slumps Ahead of Apollo Takeover as Fuel Costs Jump |
| 2026-11-25 | `KIE.L` | `contract` | body_match | sufficient | Is Kier (LSE:KIE) On Track After A Positive Start And Fresh Defence Contract Win? - Kalkine Media |
| 2026-11-25 | `HOC.L` | `leadership` | pending | sufficient | AXA stock: Jon Walker named interim UK and Ireland CEO - ad-hoc-news.de |
| 2026-11-26 | `IMB.L` | `m_and_a` | unconfirmed | seek | Imperial Brands Shares Hit Nine-Year High as Japan Tobacco Reportedly Explores Takeover - Yahoo Finance UK |
| 2026-11-27 | `IMB.L` | `m_and_a` | pending | seek | Imperial Brands: What a Potential Altria Takeover Means for the Stock - Morningstar |
| 2026-11-27 | `IMB.L` | `m_and_a` | pending | sufficient | Altria’s Potential Acquisition Of Imperial Brands Is ‘No Doubt Accretive,’ Says Stifel |
| 2026-11-28 | `HOC.L` | `m_and_a` | pending | seek | AkzoNobel stock: UK merger remedy clears a key hurdle - ad-hoc-news.de |
| 2026-11-28 | `HOC.L` | `leadership` | pending | sufficient | AXA stock: Jon Walker named interim UK and Ireland CEO - ad-hoc-news.de |

## Insufficient evidence (seek richer source later)

| date | ticker | type | missing | claim |
|---|---|---|---|---|
| 2026-11-20 | `BARC.L` | `m_and_a` | size | Barclays Capital Securities Reveals 3.08% Stake in DCC Energy PLC Amid Energy Capital Partners and KKR Takeover Bid - Kalkine Media |
| 2026-11-21 | `SRP.L` | `m_and_a` | size | Serco Group (LSE:SRP) Agrees to Acquire QinetiQ's US Business as Its Plans Progress Below FTSE 100 - Kalkine Media |
| 2026-11-24 | `SHAW.L` | `m_and_a` | size, likelihood | D. E. Shaw & Co. Reports 1.02% Cash-Settled Derivative Stake in DCC Energy plc Amid Irish Takeover Proceedings - Kalkine Media |
| 2026-11-24 | `COST.L` | `m_and_a` | size, likelihood | Fair market value of ESOP shares constitutes cost of acquisition under Section 49(2-AA) even if perquisite was taxed in UK, not India: ITAT Mumbai - SCC Online |
| 2026-11-25 | `EZJ.L` | `m_and_a` | size | easyJet Profit Slumps Ahead of Apollo Takeover as Fuel Costs Jump |
| 2026-11-26 | `IMB.L` | `m_and_a` | size, likelihood | Imperial Brands Shares Hit Nine-Year High as Japan Tobacco Reportedly Explores Takeover - Yahoo Finance UK |
| 2026-11-27 | `IMB.L` | `m_and_a` | size | Imperial Brands: What a Potential Altria Takeover Means for the Stock - Morningstar |
| 2026-11-28 | `HOC.L` | `m_and_a` | size, likelihood | AkzoNobel stock: UK merger remedy clears a key hurdle - ad-hoc-news.de |

## Coverage notes

- Observe-only: does not modify screen weights, paper knobs, or AI-judgment prompts.
- Input is existing news_manifest title+teaser — no article HTML and no IR crawl.
- Issuer gate reuses headline_relevant_to_issuer plus a short-EPIC currency reject.
- Filing confirmation looks at later filings_index headlines/bodies already on disk.
- Forward returns use archive snapshots (same family as trajectory evidence).
- Insufficient size/likelihood after title+teaser+confirming filing sets seek_richer_source (planned next: guardian_open_platform); nothing is fetched yet.
- Do not promote a rule into the live path until confirmation_rate is promising and later-filing n ≥ 4.
- Archive history is thin (0 snapshots); 12w labels stay sparse.
