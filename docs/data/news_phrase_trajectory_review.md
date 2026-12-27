# News phrase ↔ trajectory panel (observe-only)

- Generated: `2026-12-27T10:39:21.073410+00:00`
- Source pool: `buy_boundary`
- Mode: `rolling`
- Cohort tickers: **137** (with news: **98**)
- Articles walked: **16057**
- Phrase observations: **475441**
- Train cutoff: `2026-11-19T07:00:00+00:00`
- Lexicon generation: **12**

## Self-improve delta

- Newly promoted: 0
- Demoted: 1
- Continued promoted: 2

## Top promoted phrases

| rank | phrase | lift 4w | test lift 4w | tickers | n |
|---:|---|---:|---:|---:|---:|
| 5 | `gold` | 0.06022 | 0.033368 | 12 | 140 |
| 16 | `shrink` | 0.142662 | 0.025291 | 2 | 5 |

## Top watch candidates (train lift; awaiting test labels)

| rank | phrase | train lift 4w | reason | tickers | n |
|---:|---|---:|---|---:|---:|
| 6 | `safe-haven demand` | 0.163759 | insufficient_test_labels | 3 | 5 |
| 7 | `stockwatch` | 0.160997 | insufficient_test_labels | 2 | 5 |
| 18 | `golden opportunity` | 0.157805 | insufficient_test_labels | 2 | 4 |
| 1 | `lse greatland` | 0.153574 | insufficient_test_labels | 2 | 7 |
| 29 | `lse focus gold` | 0.15341 | insufficient_test_labels | 2 | 4 |
| 31 | `downside risk` | 0.152638 | insufficient_test_labels | 2 | 4 |
| 13 | `lse valuation` | 0.149359 | insufficient_test_labels | 2 | 5 |
| 40 | `grg` | 0.14691 | insufficient_test_labels | 2 | 4 |
| 9 | `lse hoc` | 0.14342 | insufficient_test_labels | 2 | 6 |
| 14 | `greatland gold` | 0.14333 | insufficient_test_labels | 2 | 5 |
| 15 | `media lse greatland` | 0.14333 | insufficient_test_labels | 2 | 5 |
| 43 | `lse hochschild` | 0.142721 | insufficient_test_labels | 2 | 4 |
| 44 | `media lse hochschild` | 0.142721 | insufficient_test_labels | 2 | 4 |
| 58 | `tickers nvidia` | 0.135953 | insufficient_test_labels | 3 | 4 |
| 59 | `trending tickers nvidia` | 0.135953 | insufficient_test_labels | 3 | 4 |

## Coverage notes

- Observe-only: does not modify screen weights or paper knobs.
- Forward returns use archive snapshots (same family as trajectory evidence).
- Promotion requires train lift and non-contradictory test lift when labels exist.
- Memo-grade / non-cohort news remains isolated until a later gated pass.
