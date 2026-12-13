# News phrase ↔ trajectory panel (observe-only)

- Generated: `2026-12-13T10:39:30.867325+00:00`
- Source pool: `buy_boundary`
- Mode: `rolling`
- Cohort tickers: **136** (with news: **93**)
- Articles walked: **13860**
- Phrase observations: **412257**
- Train cutoff: `2026-11-02T11:24:00+00:00`
- Lexicon generation: **10**

## Self-improve delta

- Newly promoted: 1
- Demoted: 1
- Continued promoted: 1

## Top promoted phrases

| rank | phrase | lift 4w | test lift 4w | tickers | n |
|---:|---|---:|---:|---:|---:|
| 1 | `gold` | 0.073099 | 0.022524 | 11 | 126 |
| 77 | `court` | 0.082782 | 0.004398 | 6 | 12 |

## Top watch candidates (train lift; awaiting test labels)

| rank | phrase | train lift 4w | reason | tickers | n |
|---:|---|---:|---|---:|---:|
| 7 | `stockwatch` | 0.159209 | insufficient_test_labels | 2 | 5 |
| 16 | `safe-haven demand` | 0.158115 | insufficient_test_labels | 3 | 4 |
| 19 | `golden opportunity` | 0.156017 | insufficient_test_labels | 2 | 4 |
| 2 | `lse greatland` | 0.151786 | insufficient_test_labels | 2 | 7 |
| 29 | `lse focus gold` | 0.151622 | insufficient_test_labels | 2 | 4 |
| 30 | `downside risk` | 0.15085 | insufficient_test_labels | 2 | 4 |
| 35 | `strategic progress` | 0.148546 | insufficient_test_labels | 2 | 4 |
| 14 | `lse valuation` | 0.147571 | insufficient_test_labels | 2 | 5 |
| 40 | `grg` | 0.145122 | insufficient_test_labels | 2 | 4 |
| 10 | `lse hoc` | 0.141632 | insufficient_test_labels | 2 | 6 |
| 17 | `greatland gold` | 0.141542 | insufficient_test_labels | 2 | 5 |
| 18 | `media lse greatland` | 0.141542 | insufficient_test_labels | 2 | 5 |
| 47 | `lse hochschild` | 0.140933 | insufficient_test_labels | 2 | 4 |
| 48 | `media lse hochschild` | 0.140933 | insufficient_test_labels | 2 | 4 |
| 73 | `lse greatland gold` | 0.132579 | insufficient_test_labels | 2 | 4 |

## Coverage notes

- Observe-only: does not modify screen weights or paper knobs.
- Forward returns use archive snapshots (same family as trajectory evidence).
- Promotion requires train lift and non-contradictory test lift when labels exist.
- Memo-grade / non-cohort news remains isolated until a later gated pass.
