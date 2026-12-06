# News phrase ↔ trajectory panel (observe-only)

- Generated: `2026-12-06T10:37:44.429799+00:00`
- Source pool: `buy_boundary`
- Mode: `rolling`
- Cohort tickers: **128** (with news: **84**)
- Articles walked: **11532**
- Phrase observations: **342457**
- Train cutoff: `2026-10-26T00:06:08+00:00`
- Lexicon generation: **9**

## Self-improve delta

- Newly promoted: 3
- Demoted: 2
- Continued promoted: 1

## Top promoted phrases

| rank | phrase | lift 4w | test lift 4w | tickers | n |
|---:|---|---:|---:|---:|---:|
| 2 | `gold` | 0.071131 | 0.032635 | 10 | 122 |
| 29 | `agree` | 0.159861 | 0.002094 | 2 | 4 |
| 31 | `drag` | 0.11512 | 0.034361 | 3 | 8 |
| 44 | `listing` | 0.080982 | 0.015899 | 12 | 19 |

## Top watch candidates (train lift; awaiting test labels)

| rank | phrase | train lift 4w | reason | tickers | n |
|---:|---|---:|---|---:|---:|
| 3 | `breaking` | 0.212467 | insufficient_test_labels | 2 | 4 |
| 4 | `apollo global` | 0.198571 | insufficient_test_labels | 2 | 4 |
| 5 | `global management` | 0.198571 | insufficient_test_labels | 2 | 4 |
| 6 | `apollo global management` | 0.198571 | insufficient_test_labels | 2 | 4 |
| 1 | `apollo` | 0.181571 | insufficient_test_labels | 2 | 6 |
| 15 | `lse focus kalkine` | 0.175148 | insufficient_test_labels | 3 | 4 |
| 20 | `explain` | 0.165228 | insufficient_test_labels | 3 | 4 |
| 16 | `stockwatch` | 0.157177 | insufficient_test_labels | 2 | 5 |
| 33 | `safe-haven demand` | 0.156083 | insufficient_test_labels | 3 | 4 |
| 37 | `golden opportunity` | 0.153985 | insufficient_test_labels | 2 | 4 |
| 7 | `lse greatland` | 0.149754 | insufficient_test_labels | 2 | 7 |
| 47 | `lse focus gold` | 0.14959 | insufficient_test_labels | 2 | 4 |
| 26 | `lse valuation` | 0.145539 | insufficient_test_labels | 2 | 5 |
| 51 | `stay article` | 0.145154 | insufficient_test_labels | 3 | 4 |
| 52 | `article see` | 0.145154 | insufficient_test_labels | 3 | 4 |

## Coverage notes

- Observe-only: does not modify screen weights or paper knobs.
- Forward returns use archive snapshots (same family as trajectory evidence).
- Promotion requires train lift and non-contradictory test lift when labels exist.
- Memo-grade / non-cohort news remains isolated until a later gated pass.
