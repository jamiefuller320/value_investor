# Buy-tier chart outcomes

87 terrible path(s) among 1120 buy-tier charts — inspect weakest names before treating timing as benign.

**Verdict:** Has terrible outcomes (`has_terrible`)

Observe-only. Frozen initial recommendation levels + first crossings. Not a decision-review input.

Short-term underwater is expected while the hypothesis stands. The test is the longer path — do not retune entry timing from this mix.

## Counts

- Charts: 1120
- Well timed: 244
- Target then fade: 6
- Underwater (no target): 366
- Intact positive: 225
- Flat: 192
- Terrible: 87
- Stop hits: 8
- Target hits: 25

## Returns since recommendation

- Median: +0.0%
- Mean: +0.1%
- Range: -58.2% to +68.6%
- Median drawdown: -5.8%
- Worst drawdown: -61.1%

## Well timed

| Ticker | Signal | Return | Drawdown | Days to target |
|---|---|---:|---:|---:|
| ACN | strong_buy | +68.6% | -4.1% | — |
| KMR.IR | avoid | +57.9% | +0.0% | — |
| CTSH | strong_buy | +43.9% | -3.5% | — |
| THG.L | avoid | +42.5% | +0.0% | — |
| SAP.DE | hold | +41.5% | -7.2% | — |
| BME.L | hold | +41.1% | -0.7% | 17 |
| HAS.L | hold | +39.0% | -5.0% | — |
| REGN | strong_buy | +36.7% | +0.0% | — |

## Weakest open returns

| Ticker | Signal | Return | Drawdown | Outcome | Stop | Target |
|---|---|---:|---:|---|---|---|
| LNZ.VI | hold | -58.2% | -60.0% | terrible | no | no |
| GQG.AX | hold | -55.7% | -61.1% | terrible | no | no |
| MRVL | hold | -41.6% | -49.2% | terrible | no | no |
| NIO | avoid | -40.8% | -49.1% | terrible | no | no |
| ATS.VI | avoid | -39.5% | -48.6% | terrible | no | no |
| MU | strong_buy | -39.2% | -44.1% | terrible | no | no |
| MNO.L | avoid | -39.0% | -45.1% | terrible | no | no |
| 0960.HK | hold | -38.1% | -44.2% | terrible | no | no |

_Observe-only rollup of buy-tier chart JSON. Entry is the frozen initial last (recommendation-week close), not the first bar after signal_since. Short-term underwater is expected while the hypothesis stands — the test is the longer path. Do not apply decision-review knobs or entry-timing overlays from this file. Yahoo LSE GBp↔GBP ~100× mid-series flips are normalized before scoring (see price_unit_normalization on affected rows)._

