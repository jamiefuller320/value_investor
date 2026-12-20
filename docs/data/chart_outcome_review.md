# Buy-tier chart outcomes

104 terrible path(s) among 1130 buy-tier charts — inspect weakest names before treating timing as benign.

**Verdict:** Has terrible outcomes (`has_terrible`)

Observe-only. Frozen initial recommendation levels + first crossings. Not a decision-review input.

Short-term underwater is expected while the hypothesis stands. The test is the longer path — do not retune entry timing from this mix.

## Counts

- Charts: 1130
- Well timed: 228
- Target then fade: 7
- Underwater (no target): 371
- Intact positive: 217
- Flat: 202
- Terrible: 104
- Stop hits: 11
- Target hits: 21

## Returns since recommendation

- Median: +0.0%
- Mean: -0.1%
- Range: -66.4% to +54.9%
- Median drawdown: -6.8%
- Worst drawdown: -67.2%

## Well timed

| Ticker | Signal | Return | Drawdown | Days to target |
|---|---|---:|---:|---:|
| ACN | strong_buy | +54.9% | -4.1% | — |
| KMR.IR | avoid | +53.3% | +0.0% | — |
| FTNT | hold | +52.5% | +0.0% | — |
| EMR.AX | hold | +41.4% | +0.0% | — |
| WKL.AS | buy | +39.2% | +0.0% | — |
| THG.L | avoid | +38.8% | +0.0% | — |
| HAS | hold | +38.7% | -0.7% | — |
| ERF.PA | hold | +38.4% | +0.0% | — |

## Weakest open returns

| Ticker | Signal | Return | Drawdown | Outcome | Stop | Target |
|---|---|---:|---:|---|---|---|
| GQG.AX | hold | -66.4% | -67.2% | terrible | no | no |
| MSTR | avoid | -54.1% | -58.4% | terrible | no | no |
| SDY.L | hold | -53.4% | -53.4% | terrible | no | no |
| LNZ.VI | hold | -52.5% | -60.0% | terrible | no | no |
| NIO | avoid | -44.5% | -52.0% | terrible | no | no |
| MLC.IR | avoid | -42.9% | -42.9% | terrible | no | no |
| FIS | strong_buy | -42.2% | -46.3% | terrible | no | no |
| 0960.HK | hold | -39.9% | -44.2% | terrible | no | no |

_Observe-only rollup of buy-tier chart JSON. Entry is the frozen initial last (recommendation-week close), not the first bar after signal_since. Short-term underwater is expected while the hypothesis stands — the test is the longer path. Do not apply decision-review knobs or entry-timing overlays from this file. Yahoo LSE GBp↔GBP ~100× mid-series flips are normalized before scoring (see price_unit_normalization on affected rows)._

