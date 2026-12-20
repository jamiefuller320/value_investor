# News phrase ↔ trajectory panel (observe-only)

- Generated: `2026-12-20T10:39:53.758649+00:00`
- Source pool: `buy_boundary`
- Mode: `rolling`
- Cohort tickers: **143** (with news: **100**)
- Articles walked: **15333**
- Phrase observations: **458143**
- Train cutoff: `2026-11-07T06:13:51+00:00`
- Lexicon generation: **11**

## Self-improve delta

- Newly promoted: 0
- Demoted: 1
- Continued promoted: 1

## Top promoted phrases

| rank | phrase | lift 4w | test lift 4w | tickers | n |
|---:|---|---:|---:|---:|---:|
| 2 | `gold` | 0.06293 | 0.062642 | 12 | 135 |
| 16 | `shrink` | 0.141726 | 0.022673 | 2 | 5 |
| 29 | `aligns` | 0.151846 | 0.024251 | 2 | 4 |

## Top watch candidates (train lift; awaiting test labels)

| rank | phrase | train lift 4w | reason | tickers | n |
|---:|---|---:|---|---:|---:|
| 5 | `safe-haven demand` | 0.162823 | insufficient_test_labels | 3 | 5 |
| 7 | `stockwatch` | 0.160061 | insufficient_test_labels | 2 | 5 |
| 18 | `golden opportunity` | 0.156869 | insufficient_test_labels | 2 | 4 |
| 1 | `lse greatland` | 0.152638 | insufficient_test_labels | 2 | 7 |
| 28 | `lse focus gold` | 0.152474 | insufficient_test_labels | 2 | 4 |
| 30 | `downside risk` | 0.151702 | insufficient_test_labels | 2 | 4 |
| 43 | `grg` | 0.145974 | insufficient_test_labels | 2 | 4 |
| 9 | `lse hoc` | 0.142484 | insufficient_test_labels | 2 | 6 |
| 14 | `greatland gold` | 0.142394 | insufficient_test_labels | 2 | 5 |
| 15 | `media lse greatland` | 0.142394 | insufficient_test_labels | 2 | 5 |
| 49 | `lse hochschild` | 0.141785 | insufficient_test_labels | 2 | 4 |
| 50 | `media lse hochschild` | 0.141785 | insufficient_test_labels | 2 | 4 |
| 33 | `record earnings` | 0.13503 | insufficient_test_labels | 2 | 5 |
| 77 | `tickers nvidia` | 0.135017 | insufficient_test_labels | 3 | 4 |
| 78 | `trending tickers nvidia` | 0.135017 | insufficient_test_labels | 3 | 4 |

## Coverage notes

- Observe-only: does not modify screen weights or paper knobs.
- Forward returns use archive snapshots (same family as trajectory evidence).
- Promotion requires train lift and non-contradictory test lift when labels exist.
- Memo-grade / non-cohort news remains isolated until a later gated pass.
