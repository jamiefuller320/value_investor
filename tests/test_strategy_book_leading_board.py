"""Weekly strategy-book leading board — observe-only, leading_only."""

from __future__ import annotations

import inspect
import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from value_investor.ops_monitor import check_strategy_book_leading_board, collect_ops_findings
from value_investor.ops_weekly_digest import (
    finding_in_weekly_digest_lane,
    refresh_ops_weekly_digest,
)
from value_investor.strategy_book_leading_board import (
    TITLE_REFRESHED,
    market_proxy_excess_gross,
    refresh_leading_board,
    store_path,
)
from value_investor.strategy_book_memo_calls import _ChartCache


def _weekdays(start: date, count: int) -> list[date]:
    days: list[date] = []
    cursor = start
    while len(days) < count:
        if cursor.weekday() < 5:
            days.append(cursor)
        cursor += timedelta(days=1)
    return days


def _write_chart(path: Path, ticker: str, days: list[date], closes: list[float]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"ticker": ticker, "dates": [d.isoformat() for d in days], "closes": closes}),
        encoding="utf-8",
    )


def _minimal_repo(tmp_path: Path) -> tuple[Path, list[date]]:
    root = tmp_path / "repo"
    data = root / "docs" / "data"
    charts = data / "charts"
    hist = data / "history"
    hist.mkdir(parents=True)

    days = _weekdays(date(2026, 1, 5), 100)
    name_closes = [100.0 + i * 0.5 for i in range(len(days))]
    basket_closes = [50.0 + i * 0.1 for i in range(len(days))]
    _write_chart(charts / "AAA.L.json", "AAA.L", days, name_closes)
    _write_chart(charts / "BBB.L.json", "BBB.L", days, basket_closes)
    _write_chart(charts / "CCC.L.json", "CCC.L", days, basket_closes)

    screen = {
        "signals": [
            {"ticker": "AAA.L", "signal": "buy"},
            {"ticker": "BBB.L", "signal": "buy"},
            {"ticker": "CCC.L", "signal": "buy"},
            {"ticker": "DDD.L", "signal": "hold"},
        ]
    }
    (hist / "run_20260104.json").write_text(json.dumps(screen), encoding="utf-8")

    signal = days[10]
    fill = days[11]
    observe = {
        "boards": {"launch": {"launch_share": None}},
        "episodes": [
            {
                "market": "ftse350",
                "ticker": "AAA.L",
                "column": "primary",
                "signal_session": signal.isoformat(),
                "fill_session": fill.isoformat(),
                "status": "open",
                "regime": "below",
                "launched": False,
                "buy_cost_pct": 0.001,
                "sell_cost_pct": 0.001,
                "snapshot": {"composite_score": 0.9},
            }
        ],
    }
    (data / "strategy_book_observe.json").write_text(json.dumps(observe), encoding="utf-8")
    memo_calls = {
        "boards": {
            "call_spread": {
                "sessions_20": {"spread": 0.02, "interval": [0.01, 0.03], "n_top": 5, "n_bottom": 4}
            }
        }
    }
    (data / "strategy_book_memo_calls.json").write_text(json.dumps(memo_calls), encoding="utf-8")
    (data / "strategy_book_demo_ledger.json").write_text(
        json.dumps({"fills": [{"slippage": {"status": "measured", "slippage_pct": 0.001}}]}),
        encoding="utf-8",
    )
    return root, days


def test_leading_board_writes_and_tags(tmp_path: Path) -> None:
    root, _days = _minimal_repo(tmp_path)
    board = refresh_leading_board(repo_root=root, now=datetime(2026, 6, 1, tzinfo=UTC))
    assert board["leading_only"] is True
    assert board["influences_live"] is False
    assert store_path(root).is_file()
    fair_block = board["overall"]["fair_cost_median_pct"]
    overall = fair_block["10"]
    assert fair_block["basis"] == "hold_to_horizon_mark_ignores_actual_exit"
    assert overall["n"] == 1
    assert overall["leading_only"] is True
    assert overall["median"] is not None
    sel = board["selection_top_quintile"]
    assert sel["n_with_feature"] == 1
    assert sel["status"] == "insufficient_names_for_top_quintile"
    stressed = board["regime"]["stressed"]
    assert stressed["n_episodes"] == 1
    assert board["call63_spread_sessions_20"]["spread"] == 0.02
    assert board["demo_fill_slippage"]["median_slippage_pct"] is not None


def test_ops_monitor_finding_and_weekly_digest_lane(tmp_path: Path) -> None:
    root, _days = _minimal_repo(tmp_path)
    findings = check_strategy_book_leading_board(
        repo_root=root, now=datetime(2026, 6, 1, tzinfo=UTC)
    )
    assert findings[0].title == TITLE_REFRESHED
    assert findings[0].auto_fixable is False
    assert finding_in_weekly_digest_lane(findings[0])
    digest = refresh_ops_weekly_digest(
        findings, run_at=datetime(2026, 6, 1, 12, tzinfo=UTC), digest_path=tmp_path / "digest.json"
    )
    assert any(row.get("title") == TITLE_REFRESHED for row in digest.get("titles") or [])
    assert "check_strategy_book_leading_board" in inspect.getsource(collect_ops_findings)


def test_selection_status_when_feature_missing(tmp_path: Path) -> None:
    root, _days = _minimal_repo(tmp_path)
    data = root / "docs" / "data" / "strategy_book_observe.json"
    observe = json.loads(data.read_text(encoding="utf-8"))
    for episode in observe["episodes"]:
        episode.pop("snapshot", None)
    data.write_text(json.dumps(observe), encoding="utf-8")
    board = refresh_leading_board(repo_root=root, now=datetime(2026, 6, 1, tzinfo=UTC))
    sel = board["selection_top_quintile"]
    assert sel["status"] == "feature_missing_on_episodes"
    assert sel["n_with_feature"] == 0
    assert sel["n_in_quintile"] == 0


def test_market_proxy_uses_whole_screen(tmp_path: Path) -> None:
    root, days = _minimal_repo(tmp_path)
    from value_investor.strategy_book_signals import repo_paths

    paths = repo_paths(root)
    charts = _ChartCache(root / "docs" / "data" / "charts")
    signal = days[10]
    fill = days[11]
    horizon = days[31]
    excess = market_proxy_excess_gross(
        charts=charts,
        market="ftse350",
        signal_session=signal,
        fill_session=fill,
        horizon_session=horizon,
        name_ticker="AAA.L",
        paths=paths,
        screen_cache={},
    )
    assert excess is not None
