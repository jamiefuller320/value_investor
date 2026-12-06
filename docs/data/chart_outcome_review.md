# Buy-tier chart outcomes

94 terrible path(s) among 1124 buy-tier charts — inspect weakest names before treating timing as benign.

**Verdict:** Has terrible outcomes (`has_terrible`)

Observe-only. Frozen initial recommendation levels + first crossings. Not a decision-review input.

Short-term underwater is expected while the hypothesis stands. The test is the longer path — do not retune entry timing from this mix.

## Counts

- Charts: 1124
- Well timed: 264
- Target then fade: 8
- Underwater (no target): 326
- Intact positive: 222
- Flat: 209
- Terrible: 94
- Stop hits: 9
- Target hits: 26

## Returns since recommendation

- Median: +0.0%
- Mean: +0.8%
- Range: -58.0% to +78.9%
- Median drawdown: -6.0%
- Worst drawdown: -61.1%

## Well timed

| Ticker | Signal | Return | Drawdown | Days to target |
|---|---|---:|---:|---:|
| ACN | strong_buy | +78.9% | -4.1% | — |
| KMR.IR | avoid | +54.2% | +0.0% | — |
| CTSH | strong_buy | +49.8% | -3.5% | — |
| PRU.AX | hold | +46.8% | -0.2% | — |
| BME.L | hold | +45.9% | -0.7% | 17 |
| FTNT | hold | +43.2% | +0.0% | — |
| EMR.AX | hold | +42.0% | +0.0% | — |
| REGN | strong_buy | +40.4% | +0.0% | — |

## Weakest open returns

| Ticker | Signal | Return | Drawdown | Outcome | Stop | Target |
|---|---|---:|---:|---|---|---|
| GQG.AX | hold | -58.0% | -61.1% | terrible | no | no |
| LNZ.VI | hold | -53.4% | -60.0% | terrible | no | no |
| NIO | avoid | -50.1% | -50.1% | terrible | no | no |
| MSTR | avoid | -50.0% | -50.0% | terrible | no | no |
| SDY.L | hold | -41.6% | -42.3% | terrible | no | no |
| ATS.VI | avoid | -39.5% | -48.6% | terrible | no | no |
| LRCX | hold | -38.6% | -42.8% | terrible | no | no |
| FIS | strong_buy | -38.1% | -39.5% | terrible | no | no |

_Observe-only rollup of buy-tier chart JSON. Entry is the frozen initial last (recommendation-week close), not the first bar after signal_since. Short-term underwater is expected while the hypothesis stands — the test is the longer path. Do not apply decision-review knobs or entry-timing overlays from this file. Yahoo LSE GBp↔GBP ~100× mid-series flips are normalized before scoring (see price_unit_normalization on affected rows)._

