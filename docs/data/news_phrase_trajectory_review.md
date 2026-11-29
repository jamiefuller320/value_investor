# News phrase ↔ trajectory panel (observe-only)

- Generated: `2026-11-29T10:38:24.483010+00:00`
- Source pool: `buy_boundary`
- Mode: `rolling`
- Cohort tickers: **132** (with news: **87**)
- Articles walked: **10866**
- Phrase observations: **321765**
- Train cutoff: `2026-10-16T03:53:20+00:00`
- Lexicon generation: **8**

## Self-improve delta

- Newly promoted: 3
- Demoted: 1
- Continued promoted: 1

## Top promoted phrases

| rank | phrase | lift 4w | test lift 4w | tickers | n |
|---:|---|---:|---:|---:|---:|
| 25 | `next-gen` | 0.089545 | 0.00287 | 2 | 17 |
| 29 | `agree` | 0.158117 | 0.000763 | 2 | 4 |
| 32 | `metals` | 0.072504 | 0.01822 | 8 | 30 |
| 73 | `steel` | 0.082473 | 0.00939 | 3 | 14 |

## Top watch candidates (train lift; awaiting test labels)

| rank | phrase | train lift 4w | reason | tickers | n |
|---:|---|---:|---|---:|---:|
| 1 | `breaking` | 0.210723 | insufficient_test_labels | 2 | 4 |
| 5 | `global management` | 0.196827 | insufficient_test_labels | 2 | 4 |
| 6 | `apollo global management` | 0.196827 | insufficient_test_labels | 2 | 4 |
| 16 | `lse focus kalkine` | 0.173404 | insufficient_test_labels | 3 | 4 |
| 3 | `police` | 0.169637 | insufficient_test_labels | 2 | 6 |
| 17 | `stockwatch` | 0.155433 | insufficient_test_labels | 2 | 5 |
| 18 | `apollo global` | 0.15259 | insufficient_test_labels | 3 | 5 |
| 38 | `golden opportunity` | 0.152241 | insufficient_test_labels | 2 | 4 |
| 39 | `expects record` | 0.151457 | insufficient_test_labels | 2 | 4 |
| 7 | `lse greatland` | 0.14801 | insufficient_test_labels | 2 | 7 |
| 47 | `lse focus gold` | 0.147846 | insufficient_test_labels | 2 | 4 |
| 26 | `lse valuation` | 0.143795 | insufficient_test_labels | 2 | 5 |
| 54 | `stay article` | 0.14341 | insufficient_test_labels | 3 | 4 |
| 55 | `article see` | 0.14341 | insufficient_test_labels | 3 | 4 |
| 56 | `stay article see` | 0.14341 | insufficient_test_labels | 3 | 4 |

## Coverage notes

- Observe-only: does not modify screen weights or paper knobs.
- Forward returns use archive snapshots (same family as trajectory evidence).
- Promotion requires train lift and non-contradictory test lift when labels exist.
- Memo-grade / non-cohort news remains isolated until a later gated pass.
