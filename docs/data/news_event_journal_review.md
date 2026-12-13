# News event journal (observe-only)

- Generated: `2026-12-13T10:39:32.113279+00:00`
- Source pool: `buy_boundary`
- Mode: `rolling`
- Extractor: `headline-rules-v1.1`
- Cohort tickers: **136** (with news: **93**)
- Articles walked: **831**
- Issuer rejects: **25**
- Events kept: **373**
- Later filings available: **356**
- Filing-confirmed: **304**
- Seek richer source (insufficient facts): **144**

## Rule confirmation (later filings, not live scores)

| type | events | later filings | confirmed | rate | seek richer | status |
|---|---:|---:|---:|---:|---:|---|
| `leadership` | 69 | 65 | 41 | 63% | 0 | promising |
| `m_and_a` | 264 | 251 | 235 | 94% | 133 | promising |
| `contract` | 14 | 14 | 7 | 50% | 7 | promising |
| `strategy` | 26 | 26 | 21 | 81% | 4 | promising |

## Recent events

| date | ticker | type | confirm | evidence | claim |
|---|---|---|---|---|---|
| 2026-12-04 | `VSVS.L` | `m_and_a` | body_match | seek | How Did Vesuvius (LSE:VSVS) React To Agreeing A Takeover By RHI Magnesita This Week? - Kalkine Media |
| 2026-12-06 | `SCT.L` | `m_and_a` | pending | seek | Softcat (LSE:SCT) Stock May Be 33% Undervalued On Its $1.1B Acquisition - Simply Wall St |
| 2026-12-07 | `RHIM.L` | `m_and_a` | body_match | seek | RHI Magnesita N.V. Concert Party Discloses LTIP Option Exercise and Share Sale in Takeover Code Filing - kalkine.co.uk |
| 2026-12-07 | `RHIM.L` | `m_and_a` | body_match | seek | RHI Magnesita N.V. Insider Discloses LTIP Option Exercise and Share Sale Under Takeover Code Form 8 - kalkine.co.uk |
| 2026-12-08 | `SSPG.L` | `leadership` | body_match | sufficient | SSP Group shares slide 15% on dash flow miss and CEO exit - Proactive financial news |
| 2026-12-09 | `IGG.L` | `m_and_a` | body_match | sufficient | IG Group Holdings plc Completes Acquisition of Underdog Sports Holdings and Issues 24 Million New Shares - kalkine.co.uk |
| 2026-12-09 | `IGG.L` | `m_and_a` | body_match | seek | IG Group Completes Acquisition of Underdog Sports Holdings - TipRanks |
| 2026-12-10 | `IGG.L` | `m_and_a` | pending | sufficient | IG Group Holdings plc Admits 24.1 Million Consideration Shares After Underdog Sports Acquisition Completes - kalkine.co.uk |
| 2026-12-10 | `IGG.L` | `m_and_a` | pending | seek | IG Group Holdings plc Welcomes 24.1 Million New Shares Following Completion of Underdog Sports Acquisition - Kalkine Media |
| 2026-12-11 | `SSPG.L` | `leadership` | pending | sufficient | Results And CEO Exit Might Change The Case For Investing In SSP Group (LSE:SSPG) |
| 2026-12-11 | `ICG.L` | `m_and_a` | pending | seek | Elixirr International PLC Confirms Non-Binding Takeover Approach from ICG Europe Fund IX - kalkine.co.uk |
| 2026-12-12 | `BREE.L` | `leadership` | pending | sufficient | Breedon Group (LSE:BREE) Names A New CEO, Is The Stock Still A Bargain? |

## Insufficient evidence (seek richer source later)

| date | ticker | type | missing | claim |
|---|---|---|---|---|
| 2026-12-02 | `CNA.L` | `m_and_a` | size, likelihood | Centrica plc (LSE:CNA) Gains as Interim Dividend Growth, Severn Acquisition and Sizewell B Extension Shape Sentiment - kalkine.co.uk |
| 2026-12-04 | `VSVS.L` | `m_and_a` | size | How Did Vesuvius (LSE:VSVS) React To Agreeing A Takeover By RHI Magnesita This Week? - Kalkine Media |
| 2026-12-06 | `SCT.L` | `m_and_a` | likelihood | Softcat (LSE:SCT) Stock May Be 33% Undervalued On Its $1.1B Acquisition - Simply Wall St |
| 2026-12-07 | `RHIM.L` | `m_and_a` | size | RHI Magnesita N.V. Concert Party Discloses LTIP Option Exercise and Share Sale in Takeover Code Filing - kalkine.co.uk |
| 2026-12-07 | `RHIM.L` | `m_and_a` | size | RHI Magnesita N.V. Insider Discloses LTIP Option Exercise and Share Sale Under Takeover Code Form 8 - kalkine.co.uk |
| 2026-12-09 | `IGG.L` | `m_and_a` | size | IG Group Completes Acquisition of Underdog Sports Holdings - TipRanks |
| 2026-12-10 | `IGG.L` | `m_and_a` | likelihood | IG Group Holdings plc Welcomes 24.1 Million New Shares Following Completion of Underdog Sports Acquisition - Kalkine Media |
| 2026-12-11 | `ICG.L` | `m_and_a` | size | Elixirr International PLC Confirms Non-Binding Takeover Approach from ICG Europe Fund IX - kalkine.co.uk |

## Coverage notes

- Observe-only: does not modify screen weights, paper knobs, or AI-judgment prompts.
- Input is existing news_manifest title+teaser — no article HTML and no IR crawl.
- Issuer gate reuses headline_relevant_to_issuer plus a short-EPIC currency reject.
- Filing confirmation looks at later filings_index headlines/bodies already on disk.
- Forward returns use archive snapshots (same family as trajectory evidence).
- Insufficient size/likelihood after title+teaser+confirming filing sets seek_richer_source (planned next: guardian_open_platform); nothing is fetched yet.
- Do not promote a rule into the live path until confirmation_rate is promising and later-filing n ≥ 4.
- Archive history is thin (0 snapshots); 12w labels stay sparse.
