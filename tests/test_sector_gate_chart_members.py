"""Sector gate chart member selection and close-refresh refill."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path

from value_investor.sector_gate_chart_members import (
    chart_usable_for_sector_gate,
    load_sector_gate_members_by_market,
    order_sector_pool_chart_refill,
)
from value_investor.sector_headwind_gate import (
    FTSE_MARKET,
    PRICE_CHART_COVERAGE_GAP_TITLE,
    ops_findings_from_sector_headwind_gate,
    refresh_sector_headwind_gate,
)
from value_investor.strategy_book_prices import plan_close_refresh, run_close_refresh


def _write(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _long_chart(path: Path, *, days: int = 220, last: str = "2026-11-05") -> None:
    from datetime import timedelta

    end = date.fromisoformat(last)
    dates = [(end - timedelta(days=offset)).isoformat() for offset in range(days - 1, -1, -1)]
    closes = [float(100 + index * 0.01) for index in range(days)]
    sma = closes[:]
    _write(
        path,
        {
            "dates": dates,
            "closes": closes,
            "sma200_series": sma,
            "sma50_series": sma,
            "volumes": [1] * days,
            "highs": closes,
            "lows": closes,
            "period": "2y",
        },
    )


def test_load_sector_gate_members_matches_gate_universe(tmp_path: Path) -> None:
    data = tmp_path / "docs" / "data"
    _write(
        data / "latest.json",
        {
            "run_at": "2026-11-05",
            "reports": [
                {"ticker": "AAA.L", "sector": "Banks", "signal": "hold"},
                {"ticker": "BBB.L", "sector": "Banks", "signal": "buy"},
            ],
        },
    )
    _write(
        data / "market_status.json",
        {"markets": [{"market_id": "sp500", "is_graduated": True}]},
    )
    lib = data / "library" / "markets" / "sp500" / "screen"
    lib.mkdir(parents=True, exist_ok=True)
    _write(lib / "latest_summary.json", {"run_at": "2026-11-05"})
    lib.joinpath("latest_signals.csv").write_text(
        "ticker,sector,signal\nMSFT,Technology,hold\n",
        encoding="utf-8",
    )
    by_market, skipped = load_sector_gate_members_by_market(
        latest_path=data / "latest.json",
        market_status_path=data / "market_status.json",
        library_root=data / "library",
    )
    assert FTSE_MARKET in by_market
    assert len(by_market[FTSE_MARKET]) == 2
    assert "sp500" in by_market
    assert skipped == []


def test_order_sector_pool_chart_refill_prioritizes_near_threshold_sectors() -> None:
    gate = {
        "sectors": {
            "sp500:Far": {
                "market": "sp500",
                "sector": "Far",
                "verdict": "insufficient_data",
                "members": ["Z1", "Z2", "Z3", "Z4", "Z5"],
                "buy_tier_members": ["Z1"],
                "metrics": {"member_count": 5, "price_member_count": 1},
                "reasons": [
                    {
                        "code": "INSUFFICIENT_CORE_COVERAGE",
                        "detail": "Missing sufficient price breadth, 126d sector trend",
                    }
                ],
            },
            "sp500:Near": {
                "market": "sp500",
                "sector": "Near",
                "verdict": "insufficient_data",
                "members": ["A1", "A2", "A3", "A4", "A5"],
                "buy_tier_members": ["A1", "A2"],
                "metrics": {
                    "member_count": 5,
                    "price_member_count": 2,
                    "sector_return_126d_member_count": 2,
                },
                "reasons": [
                    {
                        "code": "INSUFFICIENT_CORE_COVERAGE",
                        "detail": "Missing sufficient price breadth, 126d sector trend",
                    }
                ],
            },
        }
    }
    due = ["Z3", "A4", "Z4", "A3"]
    ordered = order_sector_pool_chart_refill("sp500", sector_due=due, gate_payload=gate)
    assert ordered[:2] == ["A3", "A4"]
    assert set(ordered) == set(due)


def test_chart_usable_for_sector_gate_requires_history(tmp_path: Path) -> None:
    short = tmp_path / "short.json"
    _long_chart(short, days=100)
    long = tmp_path / "long.json"
    _long_chart(long, days=220)
    as_of = date(2026, 11, 5)
    assert chart_usable_for_sector_gate(json.loads(short.read_text()), as_of) is False
    assert chart_usable_for_sector_gate(json.loads(long.read_text()), as_of) is True


def test_plan_close_refresh_prioritizes_buy_tier_then_sector_pool(tmp_path: Path) -> None:
    repo = tmp_path
    data = repo / "docs" / "data"
    history = data / "history"
    history.mkdir(parents=True, exist_ok=True)
    run = {
        "run_at": "2026-11-05T12:00:00Z",
        "signals": {
            "BUY1": {"ticker": "BUY1", "signal": "buy", "name": "Buy one"},
            "POOL1": {"ticker": "POOL1", "signal": "hold", "name": "Pool one"},
        },
    }
    import gzip

    with gzip.open(history / "run_20261105_120000.json.gz", "wt", encoding="utf-8") as handle:
        json.dump(run, handle)
    _write(
        data / "latest.json",
        {
            "run_at": "2026-11-05",
            "reports": [
                {"ticker": "BUY1", "signal": "buy", "sector": "Banks"},
                {"ticker": "POOL1", "signal": "hold", "sector": "Banks"},
            ],
        },
    )
    _write(data / "market_status.json", {"markets": []})
    charts = data / "charts"
    charts.mkdir(parents=True, exist_ok=True)
    # BUY1 stale; POOL1 missing entirely
    _long_chart(charts / "BUY1.json", last="2026-11-03")

    now = datetime(2026, 11, 5, 22, 0, tzinfo=UTC)
    plan = plan_close_refresh(repo_root=repo, now=now, budget=1)
    row = plan["markets"]["ftse350"]
    assert row["refresh_tickers"] == ["BUY1"]
    assert row["sector_pool_due"] >= 1


def test_plan_close_refresh_sector_pool_prioritizes_gate_blocked_sectors(
    tmp_path: Path,
) -> None:
    repo = tmp_path
    data = repo / "docs" / "data"
    history = data / "history"
    history.mkdir(parents=True, exist_ok=True)
    import gzip

    with gzip.open(history / "run_20261105_120000.json.gz", "wt", encoding="utf-8") as handle:
        json.dump(
            {
                "run_at": "2026-11-05T12:00:00Z",
                "signals": {"BUY1": {"ticker": "BUY1", "signal": "buy"}},
            },
            handle,
        )
    members = [
        {"ticker": "BUY1", "signal": "buy", "sector": "Pool"},
        {"ticker": "PEER_A", "signal": "hold", "sector": "Pool"},
        {"ticker": "PEER_B", "signal": "hold", "sector": "Pool"},
        {"ticker": "PEER_C", "signal": "hold", "sector": "Pool"},
        {"ticker": "PEER_Z", "signal": "hold", "sector": "Far"},
    ]
    _write(
        data / "latest.json",
        {"run_at": "2026-11-05", "reports": members},
    )
    _write(data / "market_status.json", {"markets": []})
    _write(
        data / "sector_headwind_gate.json",
        {
            "sectors": {
                "ftse350:Pool": {
                    "market": "ftse350",
                    "sector": "Pool",
                    "verdict": "insufficient_data",
                    "members": ["BUY1", "PEER_A", "PEER_B", "PEER_C"],
                    "buy_tier_members": ["BUY1"],
                    "metrics": {
                        "member_count": 4,
                        "price_member_count": 1,
                        "sector_return_126d_member_count": 1,
                    },
                    "reasons": [
                        {
                            "code": "INSUFFICIENT_CORE_COVERAGE",
                            "detail": "Missing sufficient price breadth, 126d sector trend",
                        }
                    ],
                },
            }
        },
    )
    charts = data / "charts"
    charts.mkdir(parents=True, exist_ok=True)
    _long_chart(charts / "BUY1.json", last="2026-11-05")

    now = datetime(2026, 11, 5, 22, 0, tzinfo=UTC)
    plan = plan_close_refresh(repo_root=repo, now=now, budget=2)
    sector_take = plan["markets"]["ftse350"]["refresh_tickers"]
    assert sector_take == ["PEER_A", "PEER_B"]
    assert plan["markets"]["ftse350"]["sector_pool_take"] == 2


def test_sector_pool_incremental_refill_cursor(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path
    data = repo / "docs" / "data"
    history = data / "history"
    history.mkdir(parents=True, exist_ok=True)
    import gzip

    with gzip.open(history / "run_20261105_120000.json.gz", "wt", encoding="utf-8") as handle:
        json.dump(
            {
                "run_at": "2026-11-05T12:00:00Z",
                "signals": {"CURRENT": {"ticker": "CURRENT", "signal": "buy"}},
            },
            handle,
        )
    pool = [{"ticker": f"P{i}", "signal": "hold", "sector": "Banks"} for i in range(1, 4)]
    _write(
        data / "latest.json",
        {
            "run_at": "2026-11-05",
            "reports": [
                {"ticker": "CURRENT", "signal": "buy", "sector": "Banks"},
                *pool,
            ],
        },
    )
    _write(data / "market_status.json", {"markets": []})
    charts = data / "charts"
    charts.mkdir(parents=True, exist_ok=True)
    _long_chart(charts / "CURRENT.json", last="2026-11-05")
    now = datetime(2026, 11, 5, 22, 0, tzinfo=UTC)

    called: list[str] = []

    def fake_fetch(tickers, period="2y", market=None):
        called.extend(tickers)
        from datetime import timedelta

        import pandas as pd

        end = date(2026, 11, 5)
        index = pd.to_datetime([(end - timedelta(days=offset)) for offset in range(219, -1, -1)])
        frame = pd.DataFrame(
            {
                "Close": [10.0 + i * 0.01 for i in range(220)],
                "High": [11.0] * 220,
                "Low": [9.0] * 220,
                "Volume": [1] * 220,
            },
            index=index,
        )
        return {ticker: frame for ticker in tickers}

    monkeypatch.setattr("value_investor.technical_analysis.fetch_price_history", fake_fetch)

    first = run_close_refresh(repo_root=repo, now=now, apply=True, budget=1, pause_seconds=0)
    assert called == ["P1"]
    second = run_close_refresh(repo_root=repo, now=now, apply=True, budget=1, pause_seconds=0)
    assert called[-1] == "P2"
    assert first["markets"]["ftse350"]["sector_pool_take"] == 1
    assert second["markets"]["ftse350"]["sector_pool_take"] == 1


def test_ops_finding_price_chart_coverage_gap() -> None:
    payload = {
        "summary": {"sectors": 1},
        "sectors": {
            "sp500:Utilities": {
                "market": "sp500",
                "sector": "Utilities",
                "scope": "own_market",
                "verdict": "insufficient_data",
                "buy_tier_members": ["CEG"],
                "members": ["A", "B", "C", "D"],
                "metrics": {
                    "member_count": 4,
                    "price_member_count": 2,
                    "sector_return_126d_member_count": 1,
                },
                "reasons": [
                    {
                        "code": "INSUFFICIENT_CORE_COVERAGE",
                        "detail": "Missing sufficient price breadth, 126d sector trend",
                    }
                ],
            }
        },
    }
    findings = ops_findings_from_sector_headwind_gate(payload)
    titles = [row["title"] for row in findings]
    assert PRICE_CHART_COVERAGE_GAP_TITLE in titles


def test_gate_verdict_improves_when_sector_pool_charts_filled(tmp_path: Path) -> None:
    data = tmp_path / "docs" / "data"
    members = [
        {
            "ticker": f"T{i}",
            "sector": "Pool",
            "signal": "buy" if i == 0 else "hold",
            "yahoo_normalized_income_growth_pct": 0.05,
        }
        for i in range(6)
    ]
    _write(data / "latest.json", {"run_at": "2026-11-05", "reports": members})
    _write(data / "operating_decline_gate.json", {"as_of": "2026-11-05", "names": {}})
    _write(data / "market_status.json", {"markets": []})
    charts = data / "charts"
    charts.mkdir(parents=True, exist_ok=True)
    for row in members[:3]:
        _long_chart(charts / f"{row['ticker']}.json")

    before = refresh_sector_headwind_gate(
        latest_path=data / "latest.json",
        charts_dir=charts,
        decline_store=data / "operating_decline_gate.json",
        store_path=data / "sector.json",
        market_status_path=data / "market_status.json",
        library_root=data / "library",
        persist=False,
        as_of="2026-11-05",
    )
    assert before["sectors"]["ftse350:Pool"]["verdict"] == "insufficient_data"

    for row in members[3:]:
        _long_chart(charts / f"{row['ticker']}.json")

    after = refresh_sector_headwind_gate(
        latest_path=data / "latest.json",
        charts_dir=charts,
        decline_store=data / "operating_decline_gate.json",
        store_path=data / "sector.json",
        market_status_path=data / "market_status.json",
        library_root=data / "library",
        persist=False,
        as_of="2026-11-05",
    )
    assert after["sectors"]["ftse350:Pool"]["verdict"] in {"sound", "headwind"}
