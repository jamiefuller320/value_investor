# News event journal (observe-only)

- Generated: `2026-12-20T10:39:54.890481+00:00`
- Source pool: `buy_boundary`
- Mode: `rolling`
- Extractor: `headline-rules-v1.1`
- Cohort tickers: **143** (with news: **100**)
- Articles walked: **406**
- Issuer rejects: **0**
- Events kept: **389**
- Later filings available: **368**
- Filing-confirmed: **313**
- Seek richer source (insufficient facts): **147**

## Rule confirmation (later filings, not live scores)

| type | events | later filings | confirmed | rate | seek richer | status |
|---|---:|---:|---:|---:|---:|---|
| `leadership` | 73 | 67 | 41 | 61% | 0 | promising |
| `m_and_a` | 276 | 261 | 244 | 93% | 136 | promising |
| `contract` | 14 | 14 | 7 | 50% | 7 | promising |
| `strategy` | 26 | 26 | 21 | 81% | 4 | promising |

## Recent events

| date | ticker | type | confirm | evidence | claim |
|---|---|---|---|---|---|
| 2026-12-14 | `HLN.L` | `leadership` | pending | sufficient | Key facts: Haleon cuts outlook; weighs CEO succession; buys 9m shares - TradingView |
| 2026-12-15 | `IMB.L` | `m_and_a` | headline_match | sufficient | Imperial Brands rejects takeover bid from Altria and Japan Tobacco, FT reports |
| 2026-12-15 | `IMB.L` | `m_and_a` | headline_match | sufficient | Market Chatter: Altria and Japan Tobacco's Joint Takeover Bid Rejected by Imperial Brands |
| 2026-12-15 | `IMB.L` | `m_and_a` | headline_match | sufficient | Update: Market Chatter: Altria and Japan Tobacco's Joint Takeover Bid Rejected by Imperial Brands |
| 2026-12-16 | `IMB.L` | `m_and_a` | headline_match | sufficient | Japan Tobacco shares fall on report of Imperial Brands rejecting takeover bid |
| 2026-12-16 | `IMB.L` | `m_and_a` | headline_match | sufficient | Imperial Brands Rejects a Takeover Bid From Altria and Japan Tobacco |
| 2026-12-17 | `IMB.L` | `m_and_a` | body_match | sufficient | Imperial Brands Rejects Latest $36 Billion Takeover Approach From Altria Consortium |
| 2026-12-17 | `IMB.L` | `m_and_a` | body_match | sufficient | Imperial Brands (LSE:IMB) Is Reportedly Drawing A Joint Takeover Bid |
| 2026-12-17 | `BARC.L` | `m_and_a` | unconfirmed | seek | Barclays PLC agreed to acquire UK Corporate Broking and Equities franchise of Investec Bank PLC from Investec Bank plc. - www.marketscreener.com |
| 2026-12-18 | `SSPG.L` | `leadership` | pending | sufficient | What Lifted SSP Group (LSE:SSPG) 0.95% After Full-Year Results and CEO Succession? - kalkine.co.uk |
| 2026-12-18 | `ATYM.L` | `m_and_a` | pending | seek | What Does Atalaya Mining (LSE:ATYM) Gain From Its €125m Mining Acquisition? - kalkine.co.uk |
| 2026-12-19 | `BT-A.L` | `m_and_a` | pending | seek | BT Group (LSE:BT.A) Won Approval For Its Rescue Acquisition - Simply Wall St |

## Insufficient evidence (seek richer source later)

| date | ticker | type | missing | claim |
|---|---|---|---|---|
| 2026-12-07 | `RHIM.L` | `m_and_a` | size | RHI Magnesita N.V. Concert Party Discloses LTIP Option Exercise and Share Sale in Takeover Code Filing - kalkine.co.uk |
| 2026-12-07 | `RHIM.L` | `m_and_a` | size | RHI Magnesita N.V. Insider Discloses LTIP Option Exercise and Share Sale Under Takeover Code Form 8 - kalkine.co.uk |
| 2026-12-09 | `IGG.L` | `m_and_a` | size | IG Group Completes Acquisition of Underdog Sports Holdings - TipRanks |
| 2026-12-10 | `IGG.L` | `m_and_a` | likelihood | IG Group Holdings plc Welcomes 24.1 Million New Shares Following Completion of Underdog Sports Acquisition - Kalkine Media |
| 2026-12-11 | `ICG.L` | `m_and_a` | size | Elixirr International PLC Confirms Non-Binding Takeover Approach from ICG Europe Fund IX - kalkine.co.uk |
| 2026-12-17 | `BARC.L` | `m_and_a` | size | Barclays PLC agreed to acquire UK Corporate Broking and Equities franchise of Investec Bank PLC from Investec Bank plc. - www.marketscreener.com |
| 2026-12-18 | `ATYM.L` | `m_and_a` | size, likelihood | What Does Atalaya Mining (LSE:ATYM) Gain From Its €125m Mining Acquisition? - kalkine.co.uk |
| 2026-12-19 | `BT-A.L` | `m_and_a` | size | BT Group (LSE:BT.A) Won Approval For Its Rescue Acquisition - Simply Wall St |

## Coverage notes

- Observe-only: does not modify screen weights, paper knobs, or AI-judgment prompts.
- Input is existing news_manifest title+teaser — no article HTML and no IR crawl.
- Issuer gate reuses headline_relevant_to_issuer plus a short-EPIC currency reject.
- Filing confirmation looks at later filings_index headlines/bodies already on disk.
- Forward returns use archive snapshots (same family as trajectory evidence).
- Insufficient size/likelihood after title+teaser+confirming filing sets seek_richer_source (planned next: guardian_open_platform); nothing is fetched yet.
- Do not promote a rule into the live path until confirmation_rate is promising and later-filing n ≥ 4.
- Archive history is thin (0 snapshots); 12w labels stay sparse.
