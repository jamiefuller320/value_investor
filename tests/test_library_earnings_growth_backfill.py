"""Library earnings_growth backfill for sector inputs."""

from __future__ import annotations

import csv
from pathlib import Path

from value_investor.research.library_earnings_growth_backfill import backfill_market_earnings_growth


def test_backfill_from_metrics_when_signals_missing(tmp_path: Path):
    market = "aim"
    screen = tmp_path / "markets" / market / "screen"
    metrics = tmp_path / "markets" / market / "metrics"
    screen.mkdir(parents=True)
    metrics.mkdir(parents=True)
    (metrics / "latest.json").write_text(
        '[{"ticker": "AAA.L", "earnings_growth": 0.12, "trailing_pe": 10}]',
        encoding="utf-8",
    )
    with (screen / "latest_signals.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["ticker", "signal", "earnings_growth"])
        writer.writeheader()
        writer.writerow({"ticker": "AAA.L", "signal": "buy", "earnings_growth": ""})

    result = backfill_market_earnings_growth(tmp_path, market, fetch_yahoo=False, persist=True)
    assert result["signals_updated"] == 1
    assert result["from_metrics"] == 1
    rows = list(csv.DictReader((screen / "latest_signals.csv").open(encoding="utf-8")))
    assert float(rows[0]["earnings_growth"]) == 0.12
