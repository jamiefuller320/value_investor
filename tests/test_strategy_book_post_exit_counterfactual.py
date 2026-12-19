"""Post-exit counterfactual: window to session 63, no reopen, influences_live false."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from value_investor.ops_monitor import check_strategy_book_post_exit_counterfactual
from value_investor.strategy_book_post_exit_counterfactual import (
    STORE_NAME,
    TITLE_INFO,
    TITLE_MISSING,
    build_store,
    findings_for_store,
    read_findings_for_store,
    refresh_post_exit_counterfactual,
    score_episode,
)
from value_investor.strategy_book_rules import INFLUENCES_LIVE, MATURITY_SESSIONS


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
        json.dumps(
            {
                "ticker": ticker,
                "dates": [day.isoformat() for day in days],
                "closes": closes,
            }
        ),
        encoding="utf-8",
    )


def _episode(
    *,
    ticker: str = "AAA",
    fill: date,
    exit_session: date,
    held: int,
    members: list[tuple[str, float, float]] | None = None,
) -> dict:
    basket_members = [
        {"ticker": name, "entry": start, "exit": end, "gross": end / start - 1.0}
        for name, start, end in (members or [])
    ]
    return {
        "episode_id": f"ftse350:{ticker}:primary:{fill.isoformat()}",
        "market": "ftse350",
        "ticker": ticker,
        "column": "primary",
        "status": "closed",
        "fill_session": fill.isoformat(),
        "exit_session": exit_session.isoformat(),
        "exit_fill": 110.0,
        "exit_reason": "floor_exit",
        "held_sessions": held,
        "mature": False,
        "basket": {"source": "buy_tier", "count": len(basket_members), "members": basket_members},
    }


def _repo(tmp_path: Path) -> tuple[Path, list[date]]:
    root = tmp_path / "repo"
    charts = root / "docs" / "data" / "charts"
    days = _weekdays(date(2026, 1, 5), 80)
    # Fill on session index 1. Exit five sessions later (index 6).
    name_closes = [100.0 + i for i in range(len(days))]
    cheap_closes = [50.0 + 0.5 * i for i in range(len(days))]
    _write_chart(charts / "AAA.json", "AAA", days, name_closes)
    _write_chart(charts / "BBB.json", "BBB", days, cheap_closes)
    _write_chart(charts / "CCC.json", "CCC", days, [20.0] * len(days))
    return root, days


def test_window_runs_from_exit_through_session_63(tmp_path: Path):
    root, days = _repo(tmp_path)
    fill = days[1]
    exit_session = days[6]
    maturity = days[1 + MATURITY_SESSIONS]
    episode = _episode(
        fill=fill,
        exit_session=exit_session,
        held=5,
        members=[("BBB", 50.0, 53.0), ("CCC", 20.0, 20.0)],
    )
    row = score_episode(episode, charts_dir=root / "docs" / "data" / "charts")
    assert row is not None
    assert row["window_start"] == exit_session.isoformat()
    assert row["maturity_session"] == maturity.isoformat()
    assert row["window_end"] == maturity.isoformat()
    assert row["sessions_from_fill_to_window_end"] == MATURITY_SESSIONS
    assert row["sessions_in_window"] == MATURITY_SESSIONS - 5
    start_close = 100.0 + 6
    end_close = 100.0 + (1 + MATURITY_SESSIONS)
    assert row["start_close"] == start_close
    assert row["end_close"] == end_close
    name_return = end_close / start_close - 1.0
    cheap_end = 50.0 + 0.5 * (1 + MATURITY_SESSIONS)
    cheap_start = 50.0 + 0.5 * 6
    basket = ((cheap_end / cheap_start - 1.0) + 0.0) / 2.0
    assert row["name_return"] == name_return
    assert row["matched_excess"] == name_return - basket
    assert row["path"][0]["session"] == exit_session.isoformat()
    assert row["path"][-1]["session"] == maturity.isoformat()
    assert row["frozen"] is True
    assert row["status"] == "frozen"
    # A bar after maturity is outside the window.
    assert all(item["session"] <= maturity.isoformat() for item in row["path"])
    later = days[1 + MATURITY_SESSIONS + 1]
    assert later.isoformat() not in {item["session"] for item in row["path"]}


def test_open_path_stops_at_last_chart_session_before_maturity(tmp_path: Path):
    root, days = _repo(tmp_path)
    charts = root / "docs" / "data" / "charts"
    short_days = days[:20]
    _write_chart(
        charts / "AAA.json",
        "AAA",
        short_days,
        [100.0 + i for i in range(len(short_days))],
    )
    fill = days[1]
    exit_session = days[6]
    episode = _episode(fill=fill, exit_session=exit_session, held=5, members=[("BBB", 50.0, 53.0)])
    row = score_episode(episode, charts_dir=charts)
    assert row is not None
    assert row["frozen"] is False
    assert row["status"] == "open"
    assert row["window_end"] == short_days[-1].isoformat()
    assert row["maturity_session"] is None
    assert row["sessions_from_fill_to_window_end"] < MATURITY_SESSIONS
    assert row["path"][-1]["session"] == short_days[-1].isoformat()


def test_frozen_path_is_not_rewritten_after_maturity(tmp_path: Path):
    root, days = _repo(tmp_path)
    charts = root / "docs" / "data" / "charts"
    fill = days[1]
    exit_session = days[6]
    episode = _episode(
        fill=fill,
        exit_session=exit_session,
        held=5,
        members=[("BBB", 50.0, 53.0), ("CCC", 20.0, 20.0)],
    )
    first = score_episode(episode, charts_dir=charts)
    assert first is not None and first["frozen"] is True
    frozen_return = first["name_return"]
    mutated = [100.0 + i for i in range(len(days))]
    mutated[-1] = 999.0
    _write_chart(charts / "AAA.json", "AAA", days, mutated)
    second = score_episode(episode, charts_dir=charts, previous=first)
    assert second is not None
    assert second["name_return"] == frozen_return
    assert second["frozen"] is True
    assert second["end_close"] == first["end_close"]


def test_refresh_does_not_reopen_or_rewrite_the_observe_book(tmp_path: Path):
    root, days = _repo(tmp_path)
    fill = days[1]
    exit_session = days[6]
    observe = {
        "generated_at": "2026-03-01T00:00:00+00:00",
        "scoring_date": days[20].isoformat(),
        "influences_live": False,
        "episodes": [
            _episode(
                fill=fill,
                exit_session=exit_session,
                held=5,
                members=[("BBB", 50.0, 53.0), ("CCC", 20.0, 20.0)],
            ),
            {
                "episode_id": "ftse350:ZZZ:primary:2026-01-06",
                "market": "ftse350",
                "ticker": "ZZZ",
                "column": "primary",
                "status": "open",
                "fill_session": fill.isoformat(),
            },
        ],
    }
    observe_path = root / "docs" / "data" / "strategy_book_observe.json"
    observe_path.write_text(json.dumps(observe), encoding="utf-8")
    before = observe_path.read_text(encoding="utf-8")
    payload = refresh_post_exit_counterfactual(repo_root=root, persist=True)
    after = json.loads(observe_path.read_text(encoding="utf-8"))
    assert observe_path.read_text(encoding="utf-8") == before
    assert after["episodes"][0]["status"] == "closed"
    assert after["episodes"][1]["status"] == "open"
    assert payload["reopens_positions"] is False
    assert payload["counts"]["episodes"] == 1
    row = payload["episodes"][0]
    assert row["reopened"] is False
    assert row["ticker"] == "AAA"
    stored = json.loads((root / "docs" / "data" / STORE_NAME).read_text(encoding="utf-8"))
    assert stored["episodes"][0]["reopened"] is False
    assert all(
        item.get("status") != "open" or item.get("ticker") == "ZZZ" for item in after["episodes"]
    )


def test_influences_live_stays_false(tmp_path: Path):
    root, days = _repo(tmp_path)
    fill = days[1]
    exit_session = days[6]
    observe = {
        "generated_at": "2026-03-01T00:00:00+00:00",
        "influences_live": False,
        "episodes": [
            _episode(
                fill=fill,
                exit_session=exit_session,
                held=5,
                members=[("BBB", 50.0, 53.0), ("CCC", 20.0, 20.0)],
            )
        ],
    }
    (root / "docs" / "data" / "strategy_book_observe.json").write_text(
        json.dumps(observe), encoding="utf-8"
    )
    payload = refresh_post_exit_counterfactual(repo_root=root, persist=True)
    assert INFLUENCES_LIVE is False
    assert payload["influences_live"] is False
    assert payload["episodes"][0]["influences_live"] is False
    findings = findings_for_store(root, now=datetime(2026, 3, 2, tzinfo=UTC), persist=True)
    assert findings[0]["title"] == TITLE_INFO
    assert findings[0]["auto_fixable"] is False
    checked = check_strategy_book_post_exit_counterfactual(
        repo_root=root, now=datetime(2026, 3, 2, tzinfo=UTC)
    )
    assert checked[0].auto_fixable is False
    store = json.loads((root / "docs" / "data" / STORE_NAME).read_text(encoding="utf-8"))
    assert store["influences_live"] is False


def test_mature_close_is_not_tracked(tmp_path: Path):
    root, days = _repo(tmp_path)
    fill = days[1]
    exit_session = days[1 + MATURITY_SESSIONS]
    episode = _episode(fill=fill, exit_session=exit_session, held=MATURITY_SESSIONS)
    assert score_episode(episode, charts_dir=root / "docs" / "data" / "charts") is None
    store = build_store(
        {"episodes": [episode]},
        charts_dir=root / "docs" / "data" / "charts",
    )
    assert store["counts"]["episodes"] == 0
    assert store["influences_live"] is False


def test_read_findings_missing_store(tmp_path: Path):
    rows = read_findings_for_store(tmp_path, now=datetime(2026, 3, 2, tzinfo=UTC))
    assert rows[0]["title"] == TITLE_MISSING
    assert rows[0]["auto_fixable"] is False
