# Buy-tier chart outcomes

120 terrible path(s) among 1313 buy-tier charts — inspect weakest names before treating timing as benign.

**Verdict:** Has terrible outcomes (`has_terrible`)

Observe-only. Frozen initial recommendation levels + first crossings. Not a decision-review input.

Short-term underwater is expected while the hypothesis stands. The test is the longer path — do not retune entry timing from this mix.

## Counts

- Charts: 1313
- Well timed: 268
- Target then fade: 7
- Underwater (no target): 491
- Intact positive: 245
- Flat: 181
- Terrible: 120
- Stop hits: 10
- Target hits: 22

## Returns since recommendation

- Median: +0.0%
- Mean: -0.2%
- Range: -67.2% to +100.0%
- Median drawdown: -5.8%
- Worst drawdown: -67.2%

## Well timed

| Ticker | Signal | Return | Drawdown | Days to target |
|---|---|---:|---:|---:|
| HEAD.L | hold | +100.0% | +0.0% | — |
| KMR.IR | avoid | +72.0% | +0.0% | — |
| ACN | strong_buy | +66.5% | -4.1% | — |
| EMR.AX | hold | +51.9% | +0.0% | — |
| TTG.L | hold | +48.7% | -0.7% | — |
| PRU.AX | hold | +45.1% | -0.2% | — |
| HAS | hold | +44.5% | -0.7% | — |
| BME.L | hold | +44.0% | -0.7% | 17 |

## Weakest open returns

| Ticker | Signal | Return | Drawdown | Outcome | Stop | Target |
|---|---|---:|---:|---|---|---|
| GQG.AX | hold | -67.2% | -67.2% | terrible | no | no |
| MSTR | avoid | -53.3% | -53.3% | terrible | no | no |
| LNZ.VI | hold | -52.1% | -60.0% | terrible | no | no |
| SDY.L | hold | -49.3% | -49.3% | terrible | no | no |
| FIS | strong_buy | -46.3% | -46.3% | terrible | no | no |
| NIO | avoid | -45.3% | -52.0% | terrible | no | no |
| AMAT | hold | -44.6% | -46.9% | terrible | no | no |
| CIA.AX | hold | -42.3% | -43.5% | terrible | no | no |

_Observe-only rollup of buy-tier chart JSON. Entry is the frozen initial last (recommendation-week close), not the first bar after signal_since. Short-term underwater is expected while the hypothesis stands — the test is the longer path. Do not apply decision-review knobs or entry-timing overlays from this file. Yahoo LSE GBp↔GBP ~100× mid-series flips are normalized before scoring (see price_unit_normalization on affected rows)._

