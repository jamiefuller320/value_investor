# News event journal (observe-only)

- Generated: `2026-12-27T10:39:23.090991+00:00`
- Source pool: `buy_boundary`
- Mode: `rolling`
- Extractor: `headline-rules-v1.1`
- Cohort tickers: **137** (with news: **98**)
- Articles walked: **676**
- Issuer rejects: **5**
- Events kept: **404**
- Later filings available: **376**
- Filing-confirmed: **319**
- Seek richer source (insufficient facts): **156**

## Rule confirmation (later filings, not live scores)

| type | events | later filings | confirmed | rate | seek richer | status |
|---|---:|---:|---:|---:|---:|---|
| `leadership` | 76 | 68 | 41 | 60% | 0 | promising |
| `m_and_a` | 288 | 268 | 250 | 93% | 145 | promising |
| `contract` | 14 | 14 | 7 | 50% | 7 | promising |
| `strategy` | 26 | 26 | 21 | 81% | 4 | promising |

## Recent events

| date | ticker | type | confirm | evidence | claim |
|---|---|---|---|---|---|
| 2026-12-18 | `GSK.L` | `m_and_a` | body_match | sufficient | What Does GSK (LSE:GSK) Gain From Its Clement Therapeutics Acquisition? |
| 2026-12-18 | `SSPG.L` | `leadership` | pending | sufficient | What Lifted SSP Group (LSE:SSPG) 0.95% After Full-Year Results and CEO Succession? - kalkine.co.uk |
| 2026-12-18 | `ATYM.L` | `m_and_a` | pending | seek | What Does Atalaya Mining (LSE:ATYM) Gain From Its €125m Mining Acquisition? - kalkine.co.uk |
| 2026-12-18 | `VSVS.L` | `m_and_a` | body_match | seek | What Does the 541.7p Takeover Offer Mean for Vesuvius (LSE:VSVS) Shareholders? - kalkine.co.uk |
| 2026-12-18 | `GAMA.L` | `m_and_a` | body_match | seek | UBS Group AG Acquires 5.165% Voting Stake in Gamma Communications PLC, Crossing Disclosure Threshold - kalkine.co.uk |
| 2026-12-19 | `BT-A.L` | `m_and_a` | pending | seek | BT Group (LSE:BT.A) Won Approval For Its Rescue Acquisition - Simply Wall St |
| 2026-12-20 | `BYIT.L` | `leadership` | unconfirmed | sufficient | Bytes Technology Group (LSE:BYIT) Names A New CFO - Kalkine Media |
| 2026-12-20 | `BT-A.L` | `m_and_a` | pending | seek | BT Group (LSE:BT.A) Won Approval For Its Rescue Acquisition - Webull |
| 2026-12-21 | `SSPG.L` | `leadership` | pending | sufficient | Can SSP Group (LSE:SSPG) Rebuild Trust After a Cash Miss and a Surprise CEO Exit? - kalkine.co.uk |
| 2026-12-21 | `BGEO.L` | `m_and_a` | pending | seek | Lion Finance Group Announces Proposed Acquisition of Up to 90% of Citadele for Approximately EUR 580 Million - TipRanks |
| 2026-12-21 | `HOC.L` | `leadership` | pending | sufficient | Hensoldt stock: CFO names Nexeya, UK marine radar for sale - AD HOC NEWS |
| 2026-12-22 | `PPH.L` | `m_and_a` | pending | seek | PPHE Hotel Group to acquire Park Plaza Budapest in Hungary |

## Insufficient evidence (seek richer source later)

| date | ticker | type | missing | claim |
|---|---|---|---|---|
| 2026-12-17 | `BARC.L` | `m_and_a` | size | Barclays PLC agreed to acquire UK Corporate Broking and Equities franchise of Investec Bank PLC from Investec Bank plc. - www.marketscreener.com |
| 2026-12-18 | `ATYM.L` | `m_and_a` | size, likelihood | What Does Atalaya Mining (LSE:ATYM) Gain From Its €125m Mining Acquisition? - kalkine.co.uk |
| 2026-12-18 | `VSVS.L` | `m_and_a` | size | What Does the 541.7p Takeover Offer Mean for Vesuvius (LSE:VSVS) Shareholders? - kalkine.co.uk |
| 2026-12-18 | `GAMA.L` | `m_and_a` | size | UBS Group AG Acquires 5.165% Voting Stake in Gamma Communications PLC, Crossing Disclosure Threshold - kalkine.co.uk |
| 2026-12-19 | `BT-A.L` | `m_and_a` | size | BT Group (LSE:BT.A) Won Approval For Its Rescue Acquisition - Simply Wall St |
| 2026-12-20 | `BT-A.L` | `m_and_a` | size | BT Group (LSE:BT.A) Won Approval For Its Rescue Acquisition - Webull |
| 2026-12-21 | `BGEO.L` | `m_and_a` | likelihood | Lion Finance Group Announces Proposed Acquisition of Up to 90% of Citadele for Approximately EUR 580 Million - TipRanks |
| 2026-12-22 | `PPH.L` | `m_and_a` | size, likelihood | PPHE Hotel Group to acquire Park Plaza Budapest in Hungary |

## Coverage notes

- Observe-only: does not modify screen weights, paper knobs, or AI-judgment prompts.
- Input is existing news_manifest title+teaser — no article HTML and no IR crawl.
- Issuer gate reuses headline_relevant_to_issuer plus a short-EPIC currency reject.
- Filing confirmation looks at later filings_index headlines/bodies already on disk.
- Forward returns use archive snapshots (same family as trajectory evidence).
- Insufficient size/likelihood after title+teaser+confirming filing sets seek_richer_source (planned next: guardian_open_platform); nothing is fetched yet.
- Do not promote a rule into the live path until confirmation_rate is promising and later-filing n ≥ 4.
- Archive history is thin (0 snapshots); 12w labels stay sparse.
