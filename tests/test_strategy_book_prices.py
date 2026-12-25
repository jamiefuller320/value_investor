"""Regression tests for strategy-book close refresh (sector gate chart coverage)."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pandas as pd

from value_investor.price_charts import chart_filename
from value_investor.strategy_book_prices import (
    NAMES_PER_RUN,
    SECTOR_POOL_GAP_RESERVE_BUDGET,
    _sector_fetch_sessions,
    plan_close_refresh,
    run_close_refresh,
)


def _write(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _short_current_chart(path: Path, *, last: date, days: int = 100) -> None:
    """Session-current chart that is too short for the sector headwind gate."""
    dates = [(last - timedelta(days=offset)).isoformat() for offset in range(days - 1, -1, -1)]
    closes = [10.0 + index * 0.01 for index in range(days)]
    sma = closes[:]
    _write(
        path,
        {
            "dates": dates,
            "closes": closes,
            "sma50_series": sma,
            "sma200_series": sma,
            "volumes": [1] * days,
            "highs": closes,
            "lows": closes,
            "period": "2y",
            "signal": "hold",
        },
    )


def test_default_close_refresh_budget_covers_session_and_sector_progress() -> None:
    """Cap is sized for ~534 session due plus sector refill in one weekday slot."""
    session_due_ceiling = 534
    assert NAMES_PER_RUN >= session_due_ceiling + SECTOR_POOL_GAP_RESERVE_BUDGET
    sector_per_run_floor = (
        NAMES_PER_RUN - session_due_ceiling - SECTOR_POOL_GAP_RESERVE_BUDGET - 70
    )
    assert sector_per_run_floor >= 300


def test_sector_fetch_sessions_bumps_closes_through_when_gate_history_short(
    tmp_path: Path,
) -> None:
    completed = date(2026, 12, 21)
    chart = tmp_path / "PEER.IR.json"
    _short_current_chart(chart, last=completed)
    closes_through, last_session = _sector_fetch_sessions(
        chart,
        completed=completed,
        closed_at=datetime(2026, 12, 21, 16, 30, tzinfo=UTC),
        gate_as_of=completed,
    )
    assert last_session == completed
    assert closes_through == completed + timedelta(days=1)


def test_run_close_refresh_sector_pool_fetches_gate_short_session_current_chart(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Hold peer with current close but short history refetches on apply (iseq20 gap class)."""
    repo = tmp_path / "repo"
    data = repo / "docs" / "data"
    screen = data / "library" / "markets" / "iseq20" / "screen"
    screen.mkdir(parents=True)
    completed = date(2026, 12, 21)
    _write(
        screen / "latest_summary.json",
        {"run_at": completed.isoformat()},
    )
    (screen / "latest_signals.csv").write_text(
        "ticker,name,sector,signal\nMIO.IR,Mincon,Industrials,buy\nPEER.IR,Peer,Industrials,hold\n",
        encoding="utf-8",
    )
    _write(data / "latest.json", {"run_at": completed.isoformat(), "reports": []})
    _write(
        data / "market_status.json",
        {"markets": [{"market_id": "iseq20", "is_graduated": True}]},
    )
    _write(
        data / "sector_headwind_gate.json",
        {
            "sectors": {
                "iseq20:Industrials": {
                    "market": "iseq20",
                    "sector": "Industrials",
                    "verdict": "insufficient_data",
                    "members": ["MIO.IR", "PEER.IR"],
                    "buy_tier_members": ["MIO.IR"],
                    "metrics": {
                        "member_count": 2,
                        "price_member_count": 1,
                        "sector_return_126d_member_count": 1,
                    },
                    "reasons": [
                        {
                            "code": "INSUFFICIENT_CORE_COVERAGE",
                            "detail": "Missing sufficient price breadth, 126d sector trend",
                        }
                    ],
                }
            }
        },
    )
    charts = data / "charts"
    charts.mkdir(parents=True)
    _short_current_chart(charts / "MIO.IR.json", last=completed)
    _short_current_chart(charts / "PEER.IR.json", last=completed)

    fetched: list[str] = []

    def fake_fetch(tickers, period="2y", market=None):
        fetched.extend(tickers)
        index = pd.bdate_range(end=pd.Timestamp(completed), periods=220)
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

    now = datetime(2026, 12, 21, 22, 0, tzinfo=UTC)
    plan = plan_close_refresh(repo_root=repo, now=now, budget=5)
    iseq = plan["markets"]["iseq20"]
    assert iseq["sector_pool_due"] >= 1
    assert "PEER.IR" in iseq["refresh_tickers"]

    run_close_refresh(repo_root=repo, now=now, apply=True, budget=5, pause_seconds=0)
    assert "PEER.IR" in fetched

    payload = json.loads((charts / chart_filename("PEER.IR")).read_text(encoding="utf-8"))
    assert len(payload["dates"]) > 126


def test_plan_close_refresh_reserves_sector_pool_when_gate_reports_chart_gaps(
    tmp_path: Path,
) -> None:
    """Buy-tier backlog must not starve sector-pool refill for headwind gate gaps."""
    repo = tmp_path / "repo"
    data = repo / "docs" / "data"
    screen_day = date(2026, 12, 21)
    completed = date(2026, 12, 24)
    ftse_buy = [f"FT{i}.L" for i in range(120)]
    _write(
        data / "history" / f"run_{screen_day.strftime('%Y%m%d')}_120000.json",
        {
            "run_at": screen_day.isoformat(),
            "reports": [{"ticker": t, "signal": "buy", "name": t} for t in ftse_buy],
        },
    )
    _write(data / "latest.json", {"run_at": screen_day.isoformat(), "reports": []})
    iseq_screen = data / "library" / "markets" / "iseq20" / "screen"
    iseq_screen.mkdir(parents=True)
    _write(iseq_screen / "latest_summary.json", {"run_at": screen_day.isoformat()})
    (iseq_screen / "latest_signals.csv").write_text(
        "ticker,name,sector,signal\n"
        "MIO.IR,Mincon,Industrials,buy\n"
        "IR5B.IR,ICG,Industrials,avoid\n"
        "KRX.IR,Kingspan,Industrials,hold\n"
        "RYA.IR,Ryanair,Industrials,buy\n",
        encoding="utf-8",
    )
    _write(
        data / "market_status.json",
        {"markets": [{"market_id": "iseq20", "is_graduated": True}]},
    )
    _write(
        data / "sector_headwind_gate.json",
        {
            "sectors": {
                "iseq20:Industrials": {
                    "market": "iseq20",
                    "sector": "Industrials",
                    "verdict": "insufficient_data",
                    "members": ["MIO.IR", "IR5B.IR", "KRX.IR", "RYA.IR"],
                    "buy_tier_members": ["MIO.IR", "RYA.IR"],
                    "metrics": {
                        "member_count": 4,
                        "price_member_count": 3,
                        "sector_return_126d_member_count": 3,
                    },
                    "reasons": [
                        {
                            "code": "INSUFFICIENT_CORE_COVERAGE",
                            "detail": "Missing sufficient price breadth, 126d sector trend",
                        }
                    ],
                }
            }
        },
    )
    charts = data / "charts"
    charts.mkdir(parents=True)
    for ticker in ftse_buy:
        _short_current_chart(charts / f"{ticker}.json", last=screen_day)
    for ticker in ("MIO.IR", "KRX.IR", "RYA.IR"):
        _short_current_chart(charts / f"{ticker}.json", last=completed, days=200)
    _short_current_chart(charts / "IR5B.IR.json", last=date(2026, 11, 20), days=1)

    plan = plan_close_refresh(
        repo_root=repo,
        now=datetime(2026, 12, 25, 22, 0, tzinfo=UTC),
        budget=100,
    )
    iseq = plan["markets"]["iseq20"]
    assert iseq["sector_pool_take"] > 0
    assert "IR5B.IR" in iseq["refresh_tickers"]
    assert plan["budget_take"] == 100
    sector_take_total = sum(
        int(row.get("sector_pool_take") or 0) for row in plan["markets"].values()
    )
    assert sector_take_total > 0
    assert plan["markets"]["ftse350"]["budget_take"] < 100


def test_sector_reserve_does_not_cut_open_episode_due(tmp_path: Path) -> None:
    """Episode/held charts are served before the sector gap reserve and buy backlog."""
    repo = tmp_path / "repo"
    data = repo / "docs" / "data"
    screen_day = date(2026, 12, 21)
    completed = date(2026, 12, 24)
    ftse_buy = [f"FT{i}.L" for i in range(80)]
    _write(
        data / "history" / f"run_{screen_day.strftime('%Y%m%d')}_120000.json",
        {
            "run_at": screen_day.isoformat(),
            "reports": [{"ticker": t, "signal": "buy", "name": t} for t in ftse_buy],
        },
    )
    _write(data / "latest.json", {"run_at": screen_day.isoformat(), "reports": []})
    _write(
        data / "strategy_book_observe.json",
        {
            "episodes": [
                {
                    "column": "primary",
                    "status": "open",
                    "market": "ftse350",
                    "ticker": "HOLD.L",
                    "fill_session": screen_day.isoformat(),
                }
            ]
        },
    )
    iseq_screen = data / "library" / "markets" / "iseq20" / "screen"
    iseq_screen.mkdir(parents=True)
    _write(iseq_screen / "latest_summary.json", {"run_at": screen_day.isoformat()})
    (iseq_screen / "latest_signals.csv").write_text(
        "ticker,name,sector,signal\nMIO.IR,Mincon,Industrials,buy\nIR5B.IR,ICG,Industrials,avoid\n",
        encoding="utf-8",
    )
    _write(
        data / "market_status.json",
        {"markets": [{"market_id": "iseq20", "is_graduated": True}]},
    )
    _write(
        data / "sector_headwind_gate.json",
        {
            "sectors": {
                "iseq20:Industrials": {
                    "market": "iseq20",
                    "sector": "Industrials",
                    "verdict": "insufficient_data",
                    "members": ["MIO.IR", "IR5B.IR"],
                    "buy_tier_members": ["MIO.IR"],
                    "metrics": {
                        "member_count": 2,
                        "price_member_count": 1,
                        "sector_return_126d_member_count": 1,
                    },
                    "reasons": [
                        {
                            "code": "INSUFFICIENT_CORE_COVERAGE",
                            "detail": "Missing sufficient price breadth, 126d sector trend",
                        }
                    ],
                }
            }
        },
    )
    charts = data / "charts"
    charts.mkdir(parents=True)
    for ticker in ftse_buy:
        _short_current_chart(charts / f"{ticker}.json", last=screen_day)
    _short_current_chart(charts / "HOLD.L.json", last=screen_day)
    _short_current_chart(charts / "MIO.IR.json", last=completed, days=200)
    _short_current_chart(charts / "IR5B.IR.json", last=date(2026, 11, 20), days=1)

    plan = plan_close_refresh(
        repo_root=repo,
        now=datetime(2026, 12, 25, 22, 0, tzinfo=UTC),
        budget=10,
    )
    ftse = plan["markets"]["ftse350"]
    assert ftse["episode_take"] == ftse["episode_due"] == 1
    assert "HOLD.L" in ftse["refresh_tickers"]
    assert plan["session_due"]["episode_take"] == 1
    assert plan["markets"]["iseq20"]["sector_pool_take"] > 0
    assert plan["budget_take"] == 10
