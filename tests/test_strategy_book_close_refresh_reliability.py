"""Close refresh timing: late weekend runs, partial bars, unpublished sessions, schedule."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, time
from pathlib import Path

import pandas as pd
import yaml

from value_investor.ops_monitor import (
    CHECK_CRASHED_TITLE,
    OpsFinding,
    _guarded_check,
    check_strategy_book_observe,
)
from value_investor.strategy_book_forward import TITLE_CLOSES_SHORT, TITLE_FAILED
from value_investor.strategy_book_prices import plan_close_refresh, run_close_refresh, short_markets


def _write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _repo(tmp_path: Path, tickers: list[str], *, screen_day: date) -> Path:
    repo = tmp_path / "repo"
    data = repo / "docs" / "data"
    data.mkdir(parents=True)
    _write(
        data / "history" / f"run_{screen_day.strftime('%Y%m%d')}_120000.json",
        {
            "run_at": datetime.combine(screen_day, time(12), tzinfo=UTC).isoformat(),
            "reports": [{"ticker": t, "signal": "buy", "name": t} for t in tickers],
        },
    )
    return repo


def _frame(days: list[str]) -> pd.DataFrame:
    count = len(days)
    return pd.DataFrame(
        {
            "Close": [10.0 + i for i in range(count)],
            "High": [11.0 + i for i in range(count)],
            "Low": [9.0 + i for i in range(count)],
            "Volume": [1] * count,
        },
        index=pd.to_datetime(days),
    )


def _dates(path: Path) -> list[str]:
    return json.loads(path.read_text(encoding="utf-8"))["dates"]


def test_friday_slot_started_on_saturday_still_fetches_friday(tmp_path: Path, monkeypatch) -> None:
    repo = _repo(tmp_path, ["AAA"], screen_day=date(2026, 11, 5))
    data = repo / "docs" / "data"
    _write(data / "charts" / "AAA.json", {"dates": ["2026-11-04"], "closes": [1.0]})
    called: list[str] = []

    def fake_fetch(tickers, period="2y", market=None):
        called.extend(tickers)
        return {t: _frame(["2026-11-05", "2026-11-06"]) for t in tickers}

    monkeypatch.setattr("value_investor.technical_analysis.fetch_price_history", fake_fetch)
    result = run_close_refresh(
        repo_root=repo,
        now=datetime(2026, 11, 7, 1, 3, tzinfo=UTC),
        apply=True,
        pause_seconds=0,
    )
    assert result["skipped"] is None
    assert called == ["AAA"]
    assert result["markets"]["ftse350"]["closes_through"] == "2026-11-06"
    assert _dates(data / "charts" / "AAA.json")[-1] == "2026-11-06"
    stored = json.loads((data / "strategy_book_closes.json").read_text(encoding="utf-8"))
    assert stored["dry_run"] is False
    assert stored["markets"]["ftse350"]["short_of_session"] == 0


def test_refresh_drops_bars_after_the_completed_session(tmp_path: Path, monkeypatch) -> None:
    repo = _repo(tmp_path, ["AAA"], screen_day=date(2026, 11, 6))
    data = repo / "docs" / "data"
    _write(data / "charts" / "AAA.json", {"dates": ["2026-11-05"], "closes": [1.0]})

    def fake_fetch(tickers, period="2y", market=None):
        return {t: _frame(["2026-11-06", "2026-11-09", "2026-11-10"]) for t in tickers}

    monkeypatch.setattr("value_investor.technical_analysis.fetch_price_history", fake_fetch)
    # 11:00 UTC Tuesday: London is in session, Monday is the latest completed one.
    result = run_close_refresh(
        repo_root=repo,
        now=datetime(2026, 11, 10, 11, 0, tzinfo=UTC),
        apply=True,
        pause_seconds=0,
    )
    assert result["markets"]["ftse350"]["closes_through"] == "2026-11-09"
    assert _dates(data / "charts" / "AAA.json")[-1] == "2026-11-09"


def test_unpublished_session_is_recorded_and_reported(tmp_path: Path, monkeypatch) -> None:
    repo = _repo(tmp_path, ["AAA", "BBB"], screen_day=date(2026, 11, 6))
    data = repo / "docs" / "data"
    for ticker in ("AAA", "BBB"):
        _write(data / "charts" / f"{ticker}.json", {"dates": ["2026-11-05"], "closes": [1.0]})

    # Yahoo overnight: Monday's European bar is not in the daily history yet.
    def fake_fetch(tickers, period="2y", market=None):
        return {t: _frame(["2026-11-05", "2026-11-06"]) for t in tickers}

    monkeypatch.setattr("value_investor.technical_analysis.fetch_price_history", fake_fetch)
    now = datetime(2026, 11, 10, 3, 45, tzinfo=UTC)
    run_close_refresh(repo_root=repo, now=now, apply=True, pause_seconds=0)
    stored = json.loads((data / "strategy_book_closes.json").read_text(encoding="utf-8"))
    row = stored["markets"]["ftse350"]
    assert row["closes_through"] == "2026-11-09"
    assert row["more_than_one_session_behind"] == 0
    assert row["stale"] is False
    assert row["short_of_session"] == 2
    assert row["short_sample_tickers"] == ["AAA", "BBB"]
    assert [item["market"] for item in short_markets(stored)] == ["ftse350"]

    findings = check_strategy_book_observe(repo_root=repo, now=now)
    short = [row for row in findings if row.title == TITLE_CLOSES_SHORT]
    assert len(short) == 1
    assert short[0].severity == "info"
    assert short[0].auto_fixable is False
    assert "ftse350: 2 of 2" in short[0].summary

    assert short_markets({**stored, "dry_run": True}) == []


def test_observe_failed_clears_once_the_forward_job_ran_after_the_slot(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    data = repo / "docs" / "data"
    data.mkdir(parents=True)
    _write(
        data / "strategy_book_forward_status.json",
        {"generated_at": "2026-11-07T01:06:00+00:00", "signals": 0, "errors": []},
    )
    morning = datetime(2026, 11, 10, 2, 32, tzinfo=UTC)
    assert any(
        r.title == TITLE_FAILED for r in check_strategy_book_observe(repo_root=repo, now=morning)
    )
    _write(
        data / "strategy_book_forward_status.json",
        {"generated_at": "2026-11-10T03:46:30+00:00", "signals": 0, "errors": []},
    )
    later = datetime(2026, 11, 10, 7, 45, tzinfo=UTC)
    assert not any(
        r.title == TITLE_FAILED for r in check_strategy_book_observe(repo_root=repo, now=later)
    )


def test_guarded_check_turns_a_crash_into_one_warn() -> None:
    def check_boom(*, latest_path: Path) -> list[OpsFinding]:
        raise AttributeError("'float' object has no attribute 'strip'")

    rows = _guarded_check(check_boom, latest_path=Path("x"))
    assert len(rows) == 1
    assert rows[0].title == CHECK_CRASHED_TITLE
    assert rows[0].severity == "warn"
    assert rows[0].auto_fixable is False
    assert "check_boom raised AttributeError" in rows[0].summary

    ok = OpsFinding(severity="info", category="ops", title="t", summary="s")
    assert _guarded_check(lambda path: [ok], Path("x")) == [ok]


def test_collect_ops_findings_survives_one_crashing_check(monkeypatch, tmp_path: Path) -> None:
    import value_investor.ops_monitor as om

    names = [
        name
        for name in dir(om)
        if name.startswith("check_")
        and callable(getattr(om, name))
        and name != "check_buy_tier_flip_lag"
    ]
    for name in names:
        monkeypatch.setattr(om, name, lambda *a, **k: [])
    monkeypatch.setattr(om, "check_engineering_queue", lambda **k: ([], {}))
    monkeypatch.setattr(om, "check_engineering_sync", lambda **k: ([], {}))
    monkeypatch.setattr(om, "check_workflow_freshness", lambda **k: ([], []))
    monkeypatch.setattr(om, "check_automation_waste", lambda **k: [])

    def boom(**_kwargs):
        raise AttributeError("'float' object has no attribute 'strip'")

    monkeypatch.setattr(om, "check_buy_tier_flip_lag", boom)
    monkeypatch.setattr(
        "value_investor.observe_freeze.instrument_frozen",
        lambda *_a, **_k: False,
    )
    monkeypatch.setattr(
        "value_investor.ops_finding_lanes._ingest_schedule_bits",
        lambda *a, **k: (0, 0, []),
    )
    findings, _queue, _checks = om.collect_ops_findings(
        tasks_path=tmp_path / "tasks.json",
        health_log_path=tmp_path / "health.jsonl",
        latest_path=tmp_path / "latest.json",
        open_prs=[],
        eng_failures=[],
    )
    assert [row.title for row in findings] == [CHECK_CRASHED_TITLE]


def test_forward_workflow_has_a_europe_slot_and_external_primary() -> None:
    workflow = yaml.safe_load(
        Path(".github/workflows/strategy-book-forward.yml").read_text(encoding="utf-8")
    )
    triggers = workflow.get("on") or workflow.get(True)
    crons = [row["cron"] for row in triggers["schedule"]]
    assert crons == ["45 17 * * 1-5", "30 21 * * 1-5"]
    assert "workflow_dispatch" in triggers

    import importlib.util
    import sys

    spec = importlib.util.spec_from_file_location("icj_forward", "scripts/import_cron_jobs.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["icj_forward"] = mod
    spec.loader.exec_module(mod)
    jobs = {s.key: s for s in mod._job_specs()}
    europe = jobs["strategy-book-forward-europe"]
    us = jobs["strategy-book-forward"]
    assert (europe.hours, europe.minutes, europe.wdays) == ([17], [45], [1, 2, 3, 4, 5])
    assert (us.hours, us.minutes, us.wdays) == ([21], [30], [1, 2, 3, 4, 5])
    assert europe.workflow == us.workflow == "strategy-book-forward.yml"

    importer = Path(".github/workflows/import-ingest-crons.yml").read_text(encoding="utf-8")
    assert "--job strategy-book-forward-europe" in importer
    assert "--job strategy-book-forward \\" in importer
    assert '".github/workflows/strategy-book-forward.yml"' in importer


def test_forward_job_commits_closes_before_the_ranking_shadow() -> None:
    workflow = Path(".github/workflows/strategy-book-forward.yml").read_text(encoding="utf-8")
    forward = workflow[workflow.index("\n  forward:") :]
    prices_at = forward.index("ftse-strategy-book-prices --repo-root . --apply")
    chart_commit_at = forward.index("Commit strategy-book close charts")
    walk_at = forward.index("ftse-strategy-book-forward --repo-root . --apply")
    shadow_at = forward.index("Memo-led ranking shadow")
    final_commit_at = forward.index("Commit strategy-book forward artifacts")
    assert prices_at < chart_commit_at < walk_at < shadow_at < final_commit_at
    shadow = forward[shadow_at : forward.index("Outcome-scored memo model shadow")]
    assert "timeout-minutes: 105" in shadow
    assert "--memo-time-budget-seconds 5400" in shadow
    assert "--memo-per-run-cap 120" in shadow
    assert "timeout-minutes: 135" in forward
    assert "continue-on-error: true" in shadow
    owned = forward[chart_commit_at:walk_at]
    assert "docs/data/charts" in owned
    assert "docs/data/strategy_book_closes.json" in owned


def test_forward_loader_ignores_a_partial_bar_after_the_completed_session(
    tmp_path: Path,
) -> None:
    from value_investor.strategy_book_forward import _load_forward_specs, _through_completed
    from value_investor.strategy_book_signals import repo_paths

    days = [date(2026, 11, 6), date(2026, 11, 9), date(2026, 11, 10)]
    clipped = _through_completed((days, [1.0, 2.0, 3.0], [1.1, 2.1, 3.1], None), date(2026, 11, 9))
    assert clipped == (days[:2], [1.0, 2.0], [1.1, 2.1], None)
    whole = (days, [1.0, 2.0, 3.0], None, None)
    assert _through_completed(whole, date(2026, 11, 10)) is whole

    repo = _repo(tmp_path, ["AAA"], screen_day=date(2026, 11, 6))
    data = repo / "docs" / "data"
    _write(
        data / "charts" / "AAA.json",
        {"dates": ["2026-11-05", "2026-11-06", "2026-11-09", "2026-11-10"], "closes": [1, 2, 3, 4]},
    )
    # 03:45 UTC Tuesday: Monday is London's latest completed session.
    loaded = _load_forward_specs(
        repo_paths(repo),
        start=date(2026, 11, 5),
        now=datetime(2026, 11, 10, 3, 45, tzinfo=UTC),
        commit=None,
        log_rows=[],
    )
    specs = [spec for spec in loaded["specs"] if spec.ticker == "AAA"]
    assert specs, loaded["blocked"]
    assert specs[0].sessions[-1] == date(2026, 11, 9)
    assert specs[0].closes[-1] == 3.0


def test_close_refresh_budget_takes_later_market_buy_tier_before_sector_pool(
    tmp_path: Path,
) -> None:
    """A later market's buy tier is not starved by an earlier market's sector pool."""
    repo = tmp_path / "repo"
    data = repo / "docs" / "data"
    history = data / "history"
    history.mkdir(parents=True)
    _write(
        history / "run_20261104_120000.json",
        {
            "run_at": "2026-11-04T12:00:00Z",
            "reports": [{"ticker": "AAA.L", "signal": "buy", "name": "AAA"}],
        },
    )
    _write(
        data / "latest.json",
        {
            "run_at": "2026-11-04",
            "reports": [
                {"ticker": "AAA.L", "signal": "buy", "sector": "Banks"},
                {"ticker": "POOL1.L", "signal": "hold", "sector": "Banks"},
                {"ticker": "POOL2.L", "signal": "hold", "sector": "Banks"},
            ],
        },
    )
    _write(
        data / "market_status.json",
        {"markets": [{"market_id": "sp500", "is_graduated": True}]},
    )
    sp_history = data / "library" / "markets" / "sp500" / "screen" / "history"
    sp_history.mkdir(parents=True)
    _write(
        sp_history / "run_20261104_120000.json",
        {
            "run_at": "2026-11-04T12:00:00Z",
            "reports": [{"ticker": "FIS", "signal": "buy", "name": "FIS"}],
        },
    )
    screen = data / "library" / "markets" / "sp500" / "screen"
    _write(screen / "latest_summary.json", {"run_at": "2026-11-04"})
    (screen / "latest_signals.csv").write_text(
        "ticker,sector,signal\nFIS,Technology,buy\n",
        encoding="utf-8",
    )
    charts = data / "charts"
    charts.mkdir(parents=True)
    _write(charts / "AAA.L.json", {"dates": ["2026-11-03"], "closes": [1.0]})
    _write(charts / "FIS.json", {"dates": ["2026-11-03"], "closes": [1.0]})

    plan = plan_close_refresh(
        repo_root=repo,
        now=datetime(2026, 11, 5, 22, 0, tzinfo=UTC),
        budget=2,
    )
    assert plan["markets"]["ftse350"]["refresh_tickers"] == ["AAA.L"]
    assert plan["markets"]["sp500"]["refresh_tickers"] == ["FIS"]
    assert plan["markets"]["ftse350"]["sector_pool_take"] == 0
    assert plan["budget_take"] == 2


def test_close_refresh_includes_library_inventory_buy_tier_not_only_history(
    tmp_path: Path,
) -> None:
    """Buy-tier names in library inventory refresh when history runs omit them."""
    repo = tmp_path / "repo"
    data = repo / "docs" / "data"
    screen = data / "library" / "markets" / "hang_seng" / "screen"
    history = screen / "history"
    history.mkdir(parents=True)
    _write(
        history / "run_20261214_065527.json.gz",
        {
            "run_at": "2026-12-14T06:55:27Z",
            "signals": [{"ticker": "1099.HK", "signal": "strong_buy", "name": "COSMOPOL"}],
        },
    )
    _write(screen / "latest_summary.json", {"run_at": "2026-12-20T06:26:38Z"})
    (screen / "latest_signals.csv").write_text(
        "ticker,sector,signal\n1099.HK,Healthcare,strong_buy\n0001.HK,Industrials,buy\n",
        encoding="utf-8",
    )
    _write(
        data / "market_status.json",
        {"markets": [{"market_id": "hang_seng", "is_graduated": True}]},
    )
    _write(
        data / "library_decision_input_inventory.json",
        {
            "rows": [
                {
                    "market_id": "hang_seng",
                    "ticker": "0001.HK",
                    "name": "CK Hutchison",
                    "signal": "buy",
                },
                {
                    "market_id": "hang_seng",
                    "ticker": "1099.HK",
                    "name": "COSMOPOL",
                    "signal": "strong_buy",
                },
            ]
        },
    )
    charts = data / "charts"
    charts.mkdir(parents=True)
    _write(charts / "0001.HK.json", {"dates": ["2026-12-11"], "closes": [1.0]})
    _write(charts / "1099.HK.json", {"dates": ["2026-12-18"], "closes": [2.0]})

    plan = plan_close_refresh(
        repo_root=repo,
        now=datetime(2026, 12, 20, 12, 0, tzinfo=UTC),
        budget=10,
    )
    refreshed = plan["markets"]["hang_seng"]["refresh_tickers"]
    assert "0001.HK" in refreshed
    assert "1099.HK" not in refreshed


def test_close_refresh_sector_pool_caps_per_market_across_priority_markets(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    data = repo / "docs" / "data"
    data.mkdir(parents=True)
    _write(data / "latest.json", {"run_at": "2026-12-04", "reports": []})
    _write(
        data / "market_status.json",
        {
            "markets": [
                {"market_id": "asx200", "is_graduated": True},
                {"market_id": "sp500", "is_graduated": True},
            ]
        },
    )

    def _library(market: str, n: int) -> None:
        screen = data / "library" / "markets" / market / "screen"
        screen.mkdir(parents=True)
        _write(screen / "latest_summary.json", {"run_at": "2026-12-04"})
        lines = "ticker,sector,signal\n" + "".join(f"M{i},Banks,hold\n" for i in range(n))
        (screen / "latest_signals.csv").write_text(lines, encoding="utf-8")

    _library("asx200", 50)
    _library("sp500", 50)
    charts = data / "charts"
    charts.mkdir(parents=True)
    for idx in range(50):
        _write(charts / f"M{idx}.json", {"dates": ["2026-12-03"], "closes": [1.0]})

    plan = plan_close_refresh(
        repo_root=repo,
        now=datetime(2026, 12, 5, 22, 0, tzinfo=UTC),
        budget=96,
    )
    assert plan["markets"]["asx200"]["sector_pool_take"] == 48
    assert plan["markets"]["sp500"]["sector_pool_take"] == 48
    assert plan["budget_take"] == 96


def test_close_refresh_sector_pool_second_pass_spends_leftover_budget(tmp_path: Path) -> None:
    """After the per-market cap, leftover budget continues in coverage-rank order."""
    repo = tmp_path / "repo"
    data = repo / "docs" / "data"
    data.mkdir(parents=True)
    _write(data / "latest.json", {"run_at": "2026-12-04", "reports": []})
    _write(
        data / "market_status.json",
        {
            "markets": [
                {"market_id": "asx200", "is_graduated": True},
                {"market_id": "sp500", "is_graduated": True},
            ]
        },
    )
    _write(
        data / "sector_headwind_gate.json",
        {
            "sectors": {
                "asx200:Financial Services": {
                    "scope": "own_market",
                    "market": "asx200",
                    "sector": "Financial Services",
                    "verdict": "insufficient_data",
                    "metrics": {"member_count": 10, "price_member_count": 2},
                    "reasons": [
                        {
                            "code": "INSUFFICIENT_CORE_COVERAGE",
                            "detail": "price breadth needs more member charts",
                        }
                    ],
                },
                "sp500:Financial Services": {
                    "scope": "own_market",
                    "market": "sp500",
                    "sector": "Financial Services",
                    "verdict": "insufficient_data",
                    "metrics": {"member_count": 10, "price_member_count": 5},
                    "reasons": [
                        {
                            "code": "INSUFFICIENT_CORE_COVERAGE",
                            "detail": "price breadth needs more member charts",
                        }
                    ],
                },
            }
        },
    )

    def _library(market: str, n: int) -> None:
        screen = data / "library" / "markets" / market / "screen"
        screen.mkdir(parents=True)
        _write(screen / "latest_summary.json", {"run_at": "2026-12-04"})
        lines = "ticker,sector,signal\n" + "".join(f"M{i},Banks,hold\n" for i in range(n))
        (screen / "latest_signals.csv").write_text(lines, encoding="utf-8")

    n = 50
    _library("asx200", n)
    _library("sp500", n)
    charts = data / "charts"
    charts.mkdir(parents=True)
    for idx in range(n):
        _write(charts / f"M{idx}.json", {"dates": ["2026-12-03"], "closes": [1.0]})

    plan = plan_close_refresh(
        repo_root=repo,
        now=datetime(2026, 12, 5, 22, 0, tzinfo=UTC),
        budget=100,
    )
    assert plan["markets"]["asx200"]["sector_pool_take"] == 50
    assert plan["markets"]["sp500"]["sector_pool_take"] == 50
    assert plan["budget_take"] == 100
