"""Signal-day entry rule and memo job. Fixtures only; no network and no model."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from value_investor.gate_store_history import GateHistory
from value_investor.strategy_book_memo_job import (
    TITLE_BEHIND,
    TITLE_NOT_RUN,
    TITLE_REFRESHED,
    TITLE_RUNNER_RETRY,
    MemoRequest,
    findings_from_memo_job,
    memo_requests_for_observe_memo_gaps,
    memo_routine_falling_behind,
    plan_sessions,
    run_pending_fill_memo_pass,
    run_strategy_book_memo_job,
    sort_memo_requests,
)
from value_investor.strategy_book_rules import COLUMN_PRIMARY
from value_investor.strategy_book_signals import (
    ALT_RSI_LEVEL,
    ALT_SMA_DISTANCE,
    LOW_WINDOW_SESSIONS,
    RSI_LEVEL,
    RSI_PERIOD,
    evaluate_market,
    repo_paths,
    rsi_below,
    rsi_last,
    universe_markets,
)

SESSION = date(2026, 10, 30)
TICKER = "AAA.L"


def _weekdays_ending(end: date, count: int) -> list[date]:
    days: list[date] = []
    cursor = end
    while len(days) < count:
        if cursor.weekday() < 5:
            days.append(cursor)
        cursor -= timedelta(days=1)
    return list(reversed(days))


def _decline_closes(count: int, *, start: float = 100.0, step: float = 1.0) -> list[float]:
    return [start - (step * index) for index in range(count)]


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _chart(root: Path, ticker: str, days: list[date], closes: list[float]) -> None:
    _write_json(
        root / "docs" / "data" / "charts" / f"{ticker}.json",
        {"ticker": ticker, "dates": [day.isoformat() for day in days], "closes": closes},
    )


def _screen(root: Path, run_day: date, rows: list[dict], *, name: str | None = None) -> None:
    stamp = run_day.strftime("%Y%m%d")
    filename = name or f"run_{stamp}_120000.json"
    _write_json(
        root / "docs" / "data" / "history" / filename,
        {"run_at": f"{run_day.isoformat()}T12:00:00+00:00", "reports": rows},
    )


def _screen_row(**overrides: object) -> dict:
    row = {
        "ticker": TICKER,
        "signal": "buy",
        "name": "Aaa",
        "fcf_basis_overlay": True,
        "adjusted_signal": "buy",
        "research_verdict": "hold",
    }
    row.update(overrides)
    return row


def _gates(root: Path, *, as_of: date, decline: str = "clear", sector: str = "sound") -> None:
    _write_json(
        root / "docs" / "data" / "operating_decline_gate.json",
        {"as_of": as_of.isoformat(), "names": {TICKER: {"verdict": decline, "market": "ftse350"}}},
    )
    _write_json(
        root / "docs" / "data" / "sector_headwind_gate.json",
        {
            "as_of": as_of.isoformat(),
            "names_by_market": {
                "ftse350": {TICKER: {"sector_verdict": sector, "sector_basis": "own_market"}}
            },
        },
    )


def _filings(root: Path, ticker: str, fetched: str) -> None:
    _write_json(
        root / "docs" / "data" / "research" / ticker / "sources" / "filings" / "filings_index.json",
        {
            "fetched_at": fetched,
            "summary": {
                "total": 2,
                "with_body": 2,
                "period_coverage": {
                    "annual": {"total": 1, "with_body": 1},
                    "interim": {"total": 1, "with_body": 1},
                },
            },
        },
    )


def _memo(root: Path, ticker: str, updated: str) -> None:
    _write_json(
        root / "docs" / "data" / "research" / ticker / "research.json",
        {
            "ticker": ticker,
            "created_at": updated,
            "updated_at": updated,
            "research_verdict": "hold",
        },
    )


def _green(root: Path, *, closes: list[float] | None = None, days: int = 30) -> list[date]:
    days_list = _weekdays_ending(SESSION, days)
    _chart(root, TICKER, days_list, closes or _decline_closes(len(days_list)))
    _screen(root, date(2026, 10, 23), [_screen_row()])
    _gates(root, as_of=date(2026, 10, 29))
    _filings(root, TICKER, "2026-10-20T00:00:00+00:00")
    return days_list


def _one(root: Path):
    result = evaluate_market("ftse350", SESSION, repo_root=root)
    assert result.names, result.error
    return result.names[0]


def test_registered_thresholds_are_strict() -> None:
    assert RSI_PERIOD == 14
    assert RSI_LEVEL == 35
    assert LOW_WINDOW_SESSIONS == 10
    assert ALT_RSI_LEVEL == 40
    assert ALT_SMA_DISTANCE == 0.03
    assert rsi_below(35.0, RSI_LEVEL) is False
    assert rsi_below(34.999, RSI_LEVEL) is True
    assert rsi_below(40.0, ALT_RSI_LEVEL) is False
    assert rsi_below(None, RSI_LEVEL) is False


def test_primary_fires_on_decline_and_ten_session_low(tmp_path: Path) -> None:
    _green(tmp_path)
    name = _one(tmp_path)
    assert name.checks["rsi_below_35"].passed
    assert name.checks["rsi_below_35"].detail["rsi_14"] < RSI_LEVEL
    assert name.checks["ten_session_low"].passed
    assert name.price_entry
    assert name.checks["part1_signal"].passed


def test_rsi_at_or_above_35_does_not_fire_even_on_a_low(tmp_path: Path) -> None:
    days = _weekdays_ending(SESSION, 30)
    rising = [80 + index for index in range(20)]
    tail = [120.0] * 8 + [119.5, 119.0]
    closes = rising + tail
    assert len(closes) == len(days)
    _green(tmp_path, closes=closes)
    name = _one(tmp_path)
    assert name.checks["ten_session_low"].passed
    assert name.checks["rsi_below_35"].passed is False
    assert name.checks["rsi_below_35"].reason == "not_below_35"
    assert name.price_entry is False
    # The same series sits on each side of 35 if the last close is pushed down.
    probed = list(closes)
    below = None
    above = None
    for step in range(0, 80):
        probed[-1] = 119.0 - step
        value = rsi_last(probed)
        if value is None:
            continue
        if value < RSI_LEVEL and below is None:
            below = (list(probed), value)
        if value >= RSI_LEVEL:
            above = (list(probed), value)
    assert above is not None and below is not None
    assert above[1] >= RSI_LEVEL
    assert below[1] < RSI_LEVEL


def test_ten_session_edges_and_ties(tmp_path: Path) -> None:
    short = _weekdays_ending(SESSION, 9)
    _chart(tmp_path, TICKER, short, _decline_closes(9))
    _screen(tmp_path, date(2026, 10, 23), [_screen_row()])
    _gates(tmp_path, as_of=date(2026, 10, 29))
    _filings(tmp_path, TICKER, "2026-10-20T00:00:00+00:00")
    short_name = _one(tmp_path)
    assert short_name.checks["ten_session_low"].reason == "shorter_than_10"
    assert short_name.price_entry is False

    days = _weekdays_ending(SESSION, 10)
    ten = _decline_closes(10)
    _chart(tmp_path, TICKER, days, ten)
    exactly_ten = _one(tmp_path)
    assert exactly_ten.checks["ten_session_low"].passed
    assert exactly_ten.checks["rsi_below_35"].reason == "not_finite"

    days = _weekdays_ending(SESSION, 20)
    closes = _decline_closes(20)
    closes[-1] = min(closes[-10:-1])
    assert closes[-1] == min(closes[-10:])
    _chart(tmp_path, TICKER, days, closes)
    tied = _one(tmp_path)
    assert tied.checks["ten_session_low"].passed
    assert tied.checks["ten_session_low"].reason == "is_low"

    closes[-1] = min(closes[-10:-1]) + 0.5
    _chart(tmp_path, TICKER, days, closes)
    higher = _one(tmp_path)
    assert higher.checks["ten_session_low"].reason == "not_low"
    assert higher.checks["rsi_below_35"].passed


def test_each_gate_failing_alone_excludes_the_name(tmp_path: Path) -> None:
    _green(tmp_path)
    base = _one(tmp_path)
    assert base.eligible_except_memo
    assert base.memo_needed

    _gates(tmp_path, as_of=date(2026, 10, 29), decline="declining")
    declined = _one(tmp_path)
    assert declined.checks["part2_decline"].reason == "declining"
    assert declined.checks["part3_sector"].passed
    assert declined.eligible_except_memo is False

    _gates(tmp_path, as_of=date(2026, 10, 29), sector="headwind")
    headwind = _one(tmp_path)
    assert headwind.checks["part3_sector"].reason == "headwind"
    assert headwind.checks["part2_decline"].passed
    assert headwind.eligible_except_memo is False

    _gates(
        tmp_path, as_of=date(2026, 10, 29), decline="insufficient_data", sector="insufficient_data"
    )
    thin = _one(tmp_path)
    assert thin.checks["part2_decline"].passed is False
    assert thin.checks["part3_sector"].passed is False

    _gates(tmp_path, as_of=date(2026, 10, 29))
    index = (
        tmp_path
        / "docs"
        / "data"
        / "research"
        / TICKER
        / "sources"
        / "filings"
        / "filings_index.json"
    )
    index.unlink()
    no_bodies = _one(tmp_path)
    assert no_bodies.checks["key_filing_bodies"].passed is False
    assert no_bodies.checks["fcf_basis_bound"].passed
    assert no_bodies.checks["overlay_bound"].passed
    assert no_bodies.eligible_except_memo is False

    _filings(tmp_path, TICKER, "2026-10-20T00:00:00+00:00")
    _screen(tmp_path, date(2026, 10, 23), [_screen_row(fcf_basis_overlay=None)])
    no_fcf = _one(tmp_path)
    assert no_fcf.checks["fcf_basis_bound"].reason == "overlay_not_boolean"
    assert no_fcf.checks["key_filing_bodies"].passed
    assert no_fcf.eligible_except_memo is False

    _screen(
        tmp_path,
        date(2026, 10, 23),
        [_screen_row(adjusted_signal=None, research_verdict=None)],
    )
    no_overlay = _one(tmp_path)
    assert no_overlay.checks["overlay_bound"].passed is False
    assert no_overlay.checks["fcf_basis_bound"].passed
    assert no_overlay.eligible_except_memo is False

    _screen(tmp_path, date(2026, 10, 23), [_screen_row(signal="hold")])
    held = evaluate_market("ftse350", SESSION, repo_root=tmp_path)
    assert held.names == []


def test_files_dated_after_session_are_ignored(tmp_path: Path) -> None:
    days = _green(tmp_path)
    later = days[-1] + timedelta(days=3)
    closes = _decline_closes(len(days))
    _chart(tmp_path, TICKER, [*days, later], [*closes, closes[-1] - 50])
    name = _one(tmp_path)
    assert name.checks["ten_session_low"].detail["window_min"] == closes[-1]
    assert name.checks["ten_session_low"].passed

    _screen(
        tmp_path,
        SESSION,
        [_screen_row(signal="strong_buy")],
        name="run_20261030_180000.json",
    )
    same_day = evaluate_market("ftse350", SESSION, repo_root=tmp_path)
    # The same-calendar-day strong_buy file is ignored. The 2026-10-23 buy row remains.
    assert same_day.screen_run_at is not None and same_day.screen_run_at.startswith("2026-10-23")
    assert [row.ticker for row in same_day.names] == [TICKER]
    assert same_day.names[0].checks["part1_signal"].detail["signal"] == "buy"

    _gates(tmp_path, as_of=SESSION)
    not_yet = _one(tmp_path)
    assert not_yet.checks["part2_decline"].reason == "verdict_not_in_force"
    assert not_yet.checks["part3_sector"].reason == "verdict_not_in_force"

    _gates(tmp_path, as_of=date(2026, 11, 5))
    future = _one(tmp_path)
    assert future.checks["part2_decline"].reason == "store_after_session"
    assert future.eligible_except_memo is False

    _gates(tmp_path, as_of=date(2026, 10, 29))
    _filings(tmp_path, TICKER, "2026-11-01T00:00:00+00:00")
    late_index = _one(tmp_path)
    assert late_index.checks["key_filing_bodies"].passed is False


def test_fresh_memo_needs_no_request_and_missing_memo_does(tmp_path: Path) -> None:
    _green(tmp_path)
    missing = _one(tmp_path)
    assert missing.checks["memo_recent"].reason == "missing"
    assert missing.memo_needed

    _memo(tmp_path, TICKER, "2026-10-20T12:00:00+00:00")
    fresh = _one(tmp_path)
    assert fresh.checks["memo_recent"].passed
    assert fresh.memo_needed is False

    _memo(tmp_path, TICKER, "2026-09-01T12:00:00+00:00")
    stale = _one(tmp_path)
    assert stale.checks["memo_recent"].reason == "older_than_21_days"
    assert stale.memo_needed


def test_alternative_sma_rule_does_not_gate_the_memo(tmp_path: Path) -> None:
    drop = [100 - (index * 3) for index in range(20)]
    flat = [drop[-1]] * 9
    closes = drop + flat + [drop[-1] - 0.05]
    _green(tmp_path, closes=closes)
    name = _one(tmp_path)
    assert name.price_entry
    assert name.checks["alternative_entry"].passed is False
    assert name.memo_needed


def test_dry_run_logs_and_does_not_call_the_runner(tmp_path: Path) -> None:
    _green(tmp_path)
    calls: list[dict] = []

    def runner(**kwargs):
        calls.append(kwargs)
        return {"verdict": "hold", "finished_at": "2026-11-05T12:00:00+00:00"}

    summary = run_strategy_book_memo_job(
        repo_root=tmp_path,
        now=datetime(2026, 11, 2, 12, tzinfo=UTC),
        markets=["ftse350"],
        sessions_by_market={"ftse350": [SESSION.isoformat()]},
        persist=True,
        runner=runner,
    )
    assert calls == []
    assert summary["spend_enabled"] is False
    logged = summary["logged"]
    assert len(logged) == 1
    assert logged[0]["action"] == "dry_run"
    assert logged[0]["kind"] == "signal_day"
    line = (tmp_path / "docs" / "data" / "strategy_book_memo_log.jsonl").read_text(encoding="utf-8")
    row = json.loads(line)
    assert row["estimated_spend_usd"] == 0.40
    assert row["action"] == "dry_run"
    assert row["inputs"]
    assert all(item["path"] and item["sha256"] for item in row["inputs"])
    assert row["data_commit"]


def test_spend_on_calls_the_mocked_runner_and_logs_the_verdict(tmp_path: Path) -> None:
    _green(tmp_path)
    _write_json(
        tmp_path / "docs" / "data" / "strategy_book_registration.json",
        {"signed_at": "2026-11-05T00:00:00+00:00", "signature": "owner", "spend_enabled": True},
    )
    calls: list[str] = []

    def runner(**kwargs):
        calls.append(kwargs["ticker"])
        return {"verdict": "hold", "finished_at": "2026-11-05T15:00:00+00:00"}

    recorded: list[float] = []
    summary = run_strategy_book_memo_job(
        repo_root=tmp_path,
        now=datetime(2026, 11, 2, 12, tzinfo=UTC),
        markets=["ftse350"],
        sessions_by_market={"ftse350": [SESSION.isoformat()]},
        persist=True,
        runner=runner,
        budget_status=lambda: {"constraining": False, "remaining_weekly_ops_usd": 100.0},
        record_spend=recorded.append,
    )
    assert calls == [TICKER]
    assert recorded == [0.40]
    row = json.loads(
        (tmp_path / "docs" / "data" / "strategy_book_memo_log.jsonl").read_text(encoding="utf-8")
    )
    assert row["action"] == "requested"
    assert row["verdict"] == "hold"
    assert row["memo_finished_at"] == "2026-11-05T15:00:00+00:00"
    assert summary["spend_enabled"] is True
    assert summary["written_paths"] == []


def test_written_memo_paths_reach_the_summary(tmp_path: Path) -> None:
    _green(tmp_path)
    _write_json(
        tmp_path / "docs" / "data" / "strategy_book_registration.json",
        {"signed_at": "2026-11-05T00:00:00+00:00", "signature": "owner", "spend_enabled": True},
    )
    memo = f"docs/data/research/{TICKER}/research.json"

    def runner(**_kwargs):
        return {
            "verdict": "hold",
            "finished_at": "2026-11-05T15:00:00+00:00",
            "written_paths": [memo],
        }

    run_strategy_book_memo_job(
        repo_root=tmp_path,
        now=datetime(2026, 11, 2, 12, tzinfo=UTC),
        markets=["ftse350"],
        sessions_by_market={"ftse350": [SESSION.isoformat()]},
        persist=True,
        runner=runner,
        budget_status=lambda: {"constraining": False, "remaining_weekly_ops_usd": 100.0},
        record_spend=lambda _usd: None,
    )
    stored = json.loads(
        (tmp_path / "docs" / "data" / "strategy_book_memo_job.json").read_text(encoding="utf-8")
    )
    assert stored["written_paths"] == [memo]


def test_file_stamps_skip_sources(tmp_path: Path) -> None:
    from value_investor.strategy_book_memo_job import _file_stamps

    (tmp_path / "sources").mkdir()
    (tmp_path / "sources" / "f.json").write_text("{}", encoding="utf-8")
    (tmp_path / "research.json").write_text("{}", encoding="utf-8")
    assert [path.name for path in _file_stamps(tmp_path)] == ["research.json"]
    assert _file_stamps(tmp_path / "missing") == {}


def test_budget_headroom_skip_does_not_call_the_runner(tmp_path: Path) -> None:
    _green(tmp_path)
    _write_json(
        tmp_path / "docs" / "data" / "strategy_book_registration.json",
        {"signed": True, "spend_enabled": True},
    )
    calls: list[str] = []
    summary = run_strategy_book_memo_job(
        repo_root=tmp_path,
        now=datetime(2026, 11, 2, 12, tzinfo=UTC),
        markets=["ftse350"],
        sessions_by_market={"ftse350": [SESSION.isoformat()]},
        persist=True,
        runner=lambda **_kwargs: calls.append("x"),
        budget_status=lambda: {"constraining": True, "remaining_weekly_ops_usd": 0.0},
        record_spend=lambda _amount: None,
    )
    assert calls == []
    assert summary["logged"][0]["action"] == "skipped"
    assert summary["logged"][0]["skip_reason"] == "memo_not_ready_budget"


def test_budget_skip_is_retried_when_headroom_returns(tmp_path: Path) -> None:
    _green(tmp_path)
    _write_json(
        tmp_path / "docs" / "data" / "strategy_book_registration.json",
        {"signed": True, "spend_enabled": True},
    )
    calls: list[str] = []

    def runner(**kwargs):
        calls.append(kwargs["ticker"])
        return {
            "verdict": "accumulate",
            "finished_at": "2026-11-20T18:00:00+00:00",
            "written_paths": [],
        }

    common = {
        "repo_root": tmp_path,
        "markets": ["ftse350"],
        "sessions_by_market": {"ftse350": [SESSION.isoformat()]},
        "persist": True,
        "runner": runner,
        "record_spend": lambda _amount: None,
    }
    skipped = run_strategy_book_memo_job(
        now=datetime(2026, 11, 20, 18, tzinfo=UTC),
        budget_status=lambda: {"constraining": True, "remaining_weekly_ops_usd": 0.0},
        **common,
    )
    assert calls == []
    assert skipped["logged"][0]["skip_reason"] == "memo_not_ready_budget"
    retried = run_strategy_book_memo_job(
        now=datetime(2026, 11, 20, 19, tzinfo=UTC),
        budget_status=lambda: {"constraining": False, "remaining_weekly_ops_usd": 640.0},
        **common,
    )
    assert calls == [TICKER]
    assert retried["logged"][0]["action"] == "requested"
    assert retried["logged"][0]["skip_reason"] is None
    again = run_strategy_book_memo_job(
        now=datetime(2026, 11, 20, 20, tzinfo=UTC),
        budget_status=lambda: {"constraining": False, "remaining_weekly_ops_usd": 640.0},
        **common,
    )
    assert again["logged"] == []
    assert calls == [TICKER]


def test_rerun_for_the_same_close_does_not_duplicate_rows(tmp_path: Path) -> None:
    _green(tmp_path)
    kwargs = {
        "repo_root": tmp_path,
        "now": datetime(2026, 11, 2, 12, tzinfo=UTC),
        "markets": ["ftse350"],
        "sessions_by_market": {"ftse350": [SESSION.isoformat()]},
        "persist": True,
        "runner": lambda **_kwargs: (_ for _ in ()).throw(AssertionError("runner")),
    }
    first = run_strategy_book_memo_job(**kwargs)
    second = run_strategy_book_memo_job(**kwargs)
    log = tmp_path / "docs" / "data" / "strategy_book_memo_log.jsonl"
    assert len(first["logged"]) == 1
    assert second["logged"] == []
    assert len(log.read_text(encoding="utf-8").splitlines()) == 1
    stored = json.loads((tmp_path / "docs" / "data" / "strategy_book_memo_job.json").read_text())
    week = stored["weeks"]["2026-W44"]
    assert week["dry_run_requests"] == 1
    assert week["memo_needed"] == 1


def test_review_date_from_an_observe_fixture(tmp_path: Path) -> None:
    _screen(tmp_path, date(2026, 10, 23), [_screen_row(signal="hold")])
    _write_json(
        tmp_path / "docs" / "data" / "strategy_book_observe.json",
        {
            "episodes": [
                {
                    "episode_id": "ep1",
                    "ticker": "REV.L",
                    "market": "ftse350",
                    "status": "open",
                    "launched": True,
                    "reviews": [{"index": 63, "session": SESSION.isoformat()}],
                },
                {
                    "episode_id": "ep2",
                    "ticker": "SKIP.L",
                    "market": "ftse350",
                    "status": "open",
                    "launched": True,
                    "reviews": [{"index": 62, "session": SESSION.isoformat()}],
                },
            ]
        },
    )
    summary = run_strategy_book_memo_job(
        repo_root=tmp_path,
        now=datetime(2026, 11, 2, 12, tzinfo=UTC),
        markets=["ftse350"],
        sessions_by_market={"ftse350": [SESSION.isoformat()]},
        persist=True,
        runner=lambda **_kwargs: (_ for _ in ()).throw(AssertionError("runner")),
    )
    assert summary["logged"] == [
        {
            "ticker": "REV.L",
            "market": "ftse350",
            "kind": "review_date",
            "session": SESSION.isoformat(),
            "action": "dry_run",
            "skip_reason": None,
        }
    ]
    _memo(tmp_path, "REV.L", "2026-10-20T12:00:00+00:00")
    again = run_strategy_book_memo_job(
        repo_root=tmp_path,
        now=datetime(2026, 11, 2, 13, tzinfo=UTC),
        markets=["ftse350"],
        sessions_by_market={"ftse350": ["2026-11-02"]},
        persist=True,
        runner=lambda **_kwargs: None,
    )
    assert all(
        row["ticker"] != "REV.L" or row["session"] != "2026-11-02" for row in again["logged"]
    )


def test_falling_behind_hook_is_inert_while_spend_is_off() -> None:
    summary = {
        "spend_enabled": False,
        "weeks": {"2026-W44": {"all_but_memo": 10, "skipped_budget": 9}},
    }
    assert memo_routine_falling_behind(summary) is None
    findings = findings_from_memo_job(
        {**summary, "last_run_at": "2026-11-05T12:00:00+00:00", "markets": {}, "logged": []},
        now=datetime(2026, 11, 5, 12, tzinfo=UTC),
    )
    assert [row["title"] for row in findings] == [TITLE_REFRESHED]

    live = {
        "spend_enabled": True,
        "weeks": {"2026-W44": {"all_but_memo": 5, "skipped_budget": 2}},
        "last_run_at": "2026-11-05T12:00:00+00:00",
        "markets": {},
        "logged": [],
    }
    behind = memo_routine_falling_behind(live)
    assert behind is not None
    assert behind["title"] == TITLE_BEHIND
    assert behind["auto_fixable"] is False
    assert "Signed exception" in behind["summary"]
    assert "N138" in behind["summary"]
    exact = {
        "spend_enabled": True,
        "weeks": {"2026-W44": {"all_but_memo": 5, "skipped_budget": 1}},
    }
    assert memo_routine_falling_behind(exact) is None


def test_weekday_miss_and_refresh_findings(tmp_path: Path) -> None:
    _green(tmp_path)
    summary = run_strategy_book_memo_job(
        repo_root=tmp_path,
        now=datetime(2026, 11, 5, 8, tzinfo=UTC),
        markets=["ftse350"],
        sessions_by_market={"ftse350": [SESSION.isoformat()]},
        persist=True,
        runner=lambda **_kwargs: None,
    )
    findings = findings_from_memo_job(summary, now=datetime(2026, 11, 5, 8, tzinfo=UTC))
    titles = [row["title"] for row in findings]
    assert TITLE_REFRESHED in titles
    assert TITLE_NOT_RUN not in titles
    assert all(row["auto_fixable"] is False for row in findings)
    refreshed = next(row for row in findings if row["title"] == TITLE_REFRESHED)
    assert "AAA.L" in refreshed["summary"]
    assert "Signed exception" in refreshed["summary"]
    assert "memo_recent" in refreshed["summary"]
    assert "N138" in refreshed["summary"]
    assert refreshed["auto_fixable"] is False

    stale = dict(summary)
    stale["last_run_at"] = "2026-11-04T08:00:00+00:00"
    missed = findings_from_memo_job(stale, now=datetime(2026, 11, 5, 8, tzinfo=UTC))
    assert any(row["title"] == TITLE_NOT_RUN and row["severity"] == "warn" for row in missed)


def test_graduated_markets_only_and_missing_observe_is_empty(tmp_path: Path) -> None:
    _write_json(
        tmp_path / "docs" / "data" / "market_status.json",
        {
            "markets": [
                {"market_id": "sp500", "is_graduated": True},
                {"market_id": "dax", "is_graduated": False},
            ]
        },
    )
    assert universe_markets(repo_paths(tmp_path).market_status) == ["ftse350", "sp500"]
    assert (tmp_path / "docs" / "data" / "strategy_book_observe.json").exists() is False


def test_spend_flag_requires_signature_and_the_boolean(tmp_path: Path) -> None:
    from value_investor.strategy_book_memo_job import spend_enabled

    path = tmp_path / "strategy_book_registration.json"
    assert spend_enabled(path) is False
    _write_json(path, {"spend_enabled": True})
    assert spend_enabled(path) is False
    _write_json(path, {"signed_at": "2026-11-05", "spend_enabled": False})
    assert spend_enabled(path) is False
    _write_json(path, {"signed_at": "2026-11-05", "spend_enabled": True})
    assert spend_enabled(path) is True


def _library_screen(root: Path, *, summary_at: str) -> Path:
    """Buy-tier history row with no free_cashflow; the figure lives on the CSV."""
    ticker = "BBB"
    screen = root / "docs" / "data" / "library" / "markets" / "sp500" / "screen"
    days = _weekdays_ending(SESSION, 30)
    _chart(root, ticker, days, _decline_closes(len(days)))
    _write_json(
        screen / "history" / "run_20261023_120000.json",
        {
            "run_at": "2026-10-23T12:00:00+00:00",
            "signals": [
                {
                    "ticker": ticker,
                    "signal": "buy",
                    "adjusted_signal": "buy",
                    "research_verdict": "hold",
                    "conviction_score": 1,
                    "data_quality_score": 1,
                    "timing_signal": "neutral",
                }
            ],
        },
    )
    _write_json(screen / "latest_summary.json", {"run_at": summary_at, "market": "sp500"})
    csv_path = screen / "latest_signals.csv"
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    csv_path.write_text(
        "ticker,signal,free_cashflow,name\nBBB,buy,100.0,Bee\n",
        encoding="utf-8",
    )
    _write_json(
        root / "docs" / "data" / "operating_decline_gate.json",
        {
            "as_of": "2026-10-29",
            "names": {ticker: {"verdict": "clear", "market": "sp500"}},
        },
    )
    _write_json(
        root / "docs" / "data" / "sector_headwind_gate.json",
        {
            "as_of": "2026-10-29",
            "names_by_market": {
                "sp500": {ticker: {"sector_verdict": "sound", "sector_basis": "own_market"}}
            },
        },
    )
    research = screen / "research" / ticker
    _write_json(
        research / "sources" / "filings" / "filings_index.json",
        {
            "fetched_at": "2026-10-20T00:00:00+00:00",
            "summary": {
                "total": 1,
                "with_body": 1,
                "period_coverage": {"annual": {"total": 1, "with_body": 1}},
            },
        },
    )
    _write_json(
        research / "sources" / "sec_companyfacts.json",
        {
            "fetched_at": "2026-10-20T00:00:00+00:00",
            "latest": {"free_cashflow": 100.0, "currency": "USD"},
        },
    )
    return csv_path


def test_library_fcf_comes_from_the_screen_csv_not_the_run_row(tmp_path: Path) -> None:
    csv_path = _library_screen(tmp_path, summary_at="2026-10-30T18:00:00+00:00")
    name = evaluate_market("sp500", SESSION, repo_root=tmp_path).names[0]
    assert "free_cashflow" not in name.screen_row
    fcf = name.checks["fcf_basis_bound"]
    assert fcf.passed
    assert fcf.reason == "evaluated"
    assert fcf.reason != "not_evaluable"
    assert fcf.detail["free_cashflow"] == 100.0
    assert any(path.endswith("latest_signals.csv") for path in name.input_paths)
    assert any(path.endswith("latest_summary.json") for path in name.input_paths)

    summary = run_strategy_book_memo_job(
        repo_root=tmp_path,
        now=datetime(2026, 11, 2, 12, tzinfo=UTC),
        markets=["sp500"],
        sessions_by_market={"sp500": [SESSION.isoformat()]},
        persist=True,
        runner=lambda **_kwargs: (_ for _ in ()).throw(AssertionError("runner")),
    )
    logged = summary["logged"]
    assert len(logged) == 1
    assert logged[0]["action"] == "dry_run"
    row = json.loads(
        (tmp_path / "docs" / "data" / "strategy_book_memo_log.jsonl").read_text(encoding="utf-8")
    )
    csv_inputs = [item for item in row["inputs"] if item["path"].endswith("latest_signals.csv")]
    assert len(csv_inputs) == 1
    assert csv_inputs[0]["sha256"] == hashlib.sha256(csv_path.read_bytes()).hexdigest()

    _library_screen(tmp_path, summary_at="2026-11-05T00:00:00+00:00")
    late = evaluate_market("sp500", SESSION, repo_root=tmp_path).names[0]
    assert late.checks["fcf_basis_bound"].passed is False
    assert late.checks["fcf_basis_bound"].reason == "screen_fcf_after_session"
    assert late.eligible_except_memo is False


def test_stale_chart_is_suppressed_and_replay_takes_the_latest_closes(tmp_path: Path) -> None:
    _green(tmp_path)
    paths = repo_paths(tmp_path)
    now = datetime(2026, 11, 5, 12, tzinfo=UTC)
    scheduled = plan_sessions(
        "ftse350",
        paths=paths,
        now=now,
        last_session=None,
        allow_stale=False,
    )
    assert scheduled["latest_bar"] == "2026-10-30"
    assert scheduled["sessions"] == []
    assert scheduled["suppressed_stale"] == ["2026-10-30"]

    replay = plan_sessions(
        "ftse350",
        paths=paths,
        now=now,
        last_session=None,
        allow_stale=True,
        replay_limit=2,
    )
    assert replay["sessions"] == ["2026-10-29", "2026-10-30"]
    assert replay["suppressed_stale"] == []


def _gates_after_session(tmp_path: Path) -> None:
    _gates(tmp_path, as_of=date(2026, 11, 5))


def test_call_coverage_requests_when_gates_fail_but_price_rule_hits(tmp_path: Path) -> None:
    _green(tmp_path)
    _gates_after_session(tmp_path)
    name = _one(tmp_path)
    assert name.price_entry
    assert name.memo_needed is False

    summary = run_strategy_book_memo_job(
        repo_root=tmp_path,
        now=datetime(2026, 11, 2, 12, tzinfo=UTC),
        markets=["ftse350"],
        sessions_by_market={"ftse350": [SESSION.isoformat()]},
        persist=True,
        runner=lambda **_kwargs: {"verdict": "hold", "finished_at": "2026-11-05T12:00:00+00:00"},
    )
    assert len(summary["logged"]) == 1
    assert summary["logged"][0]["kind"] == "call_coverage"
    assert summary["logged"][0]["action"] == "dry_run"


def test_call_coverage_not_duplicated_when_signal_day_requests(tmp_path: Path) -> None:
    _green(tmp_path)
    summary = run_strategy_book_memo_job(
        repo_root=tmp_path,
        now=datetime(2026, 11, 2, 12, tzinfo=UTC),
        markets=["ftse350"],
        sessions_by_market={"ftse350": [SESSION.isoformat()]},
        persist=True,
        runner=lambda **_kwargs: {"verdict": "hold", "finished_at": "2026-11-05T12:00:00+00:00"},
    )
    assert len(summary["logged"]) == 1
    assert summary["logged"][0]["kind"] == "signal_day"


def test_call_coverage_budget_skip(tmp_path: Path) -> None:
    _green(tmp_path)
    _gates_after_session(tmp_path)
    _write_json(
        tmp_path / "docs" / "data" / "strategy_book_registration.json",
        {"signed": True, "spend_enabled": True},
    )
    calls: list[str] = []
    summary = run_strategy_book_memo_job(
        repo_root=tmp_path,
        now=datetime(2026, 11, 2, 12, tzinfo=UTC),
        markets=["ftse350"],
        sessions_by_market={"ftse350": [SESSION.isoformat()]},
        persist=True,
        runner=lambda **_kwargs: calls.append("x"),
        budget_status=lambda: {"constraining": True, "remaining_weekly_ops_usd": 0.0},
        record_spend=lambda _amount: None,
    )
    assert calls == []
    row = summary["logged"][0]
    assert row["kind"] == "call_coverage"
    assert row["skip_reason"] == "memo_not_ready_budget"
    week = summary["weeks"]["2026-W44"]
    assert week["call_skipped_budget"] == 1
    assert week.get("skipped_budget", 0) == 0


def _extend_signal_chart(root: Path, extra_days: list[date], extra_closes: list[float]) -> None:
    path = root / "docs" / "data" / "charts" / f"{TICKER}.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["dates"] = list(payload["dates"]) + [day.isoformat() for day in extra_days]
    payload["closes"] = list(payload["closes"]) + list(extra_closes)
    _write_json(path, payload)


def _seed_budget_skip(tmp_path: Path, *, session: str = SESSION.isoformat()) -> None:
    _green(tmp_path)
    _write_json(
        tmp_path / "docs" / "data" / "strategy_book_registration.json",
        {"signed": True, "spend_enabled": True},
    )
    skipped = run_strategy_book_memo_job(
        repo_root=tmp_path,
        now=datetime(2026, 10, 31, 10, tzinfo=UTC),
        markets=["ftse350"],
        sessions_by_market={"ftse350": [session]},
        persist=True,
        runner=lambda **_kwargs: (_ for _ in ()).throw(AssertionError("runner")),
        budget_status=lambda: {"constraining": True, "remaining_weekly_ops_usd": 0.0},
        record_spend=lambda _amount: None,
    )
    assert skipped["logged"][0]["skip_reason"] == "memo_not_ready_budget"


def test_pinned_screen_restore_failure_still_persists_fresh_summary(
    tmp_path: Path, monkeypatch
) -> None:
    from value_investor.strategy_book_memo_catchup import PinnedScreenRestoreError

    _green(tmp_path)
    _write_json(
        tmp_path / "docs/data/strategy_book_registration.json",
        {"signed": True, "spend_enabled": True},
    )
    log_path = tmp_path / "docs/data/strategy_book_memo_log.jsonl"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text(
        json.dumps(
            {
                "ticker": "PRX.AS",
                "market": "aex",
                "kind": "signal_day",
                "session": "2026-11-20",
                "action": "skipped",
                "skip_reason": "memo_not_ready_budget",
                "data_commit": "d" * 40,
                "inputs": [
                    {
                        "path": "docs/data/library/markets/aex/screen/latest_signals.csv",
                        "sha256": "abc",
                    }
                ],
            },
            separators=(",", ":"),
        )
        + "\n",
        encoding="utf-8",
    )
    moment = datetime(2026, 12, 25, 8, 0, tzinfo=UTC)

    monkeypatch.setattr(
        "value_investor.strategy_book_memo_catchup.restore_pinned_screens",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            PinnedScreenRestoreError("git checkout deadbeef -- latest_signals.csv failed")
        ),
    )
    summary = run_strategy_book_memo_job(
        repo_root=tmp_path,
        now=moment,
        markets=[],
        persist=True,
        runner=lambda **_kwargs: (_ for _ in ()).throw(AssertionError("runner")),
        budget_status=lambda: {"constraining": False, "remaining_weekly_ops_usd": 640.0},
        record_spend=lambda _amount: None,
    )
    assert summary["generated_at"] == moment.isoformat()
    stored = json.loads(
        (tmp_path / "docs/data/strategy_book_memo_job.json").read_text(encoding="utf-8")
    )
    assert stored["generated_at"] == moment.isoformat()
    assert stored["last_run_at"] == moment.isoformat()


def test_check_strategy_book_memo_job_does_not_crash_on_pinned_restore_failure(
    tmp_path: Path, monkeypatch
) -> None:
    from value_investor.ops_monitor import check_strategy_book_memo_job
    from value_investor.strategy_book_memo_catchup import PinnedScreenRestoreError

    _green(tmp_path)
    _write_json(
        tmp_path / "docs/data/strategy_book_registration.json",
        {"signed": True, "spend_enabled": True},
    )
    log_path = tmp_path / "docs/data/strategy_book_memo_log.jsonl"
    log_path.write_text(
        json.dumps(
            {
                "ticker": "PRX.AS",
                "market": "aex",
                "kind": "signal_day",
                "session": "2026-11-20",
                "action": "skipped",
                "skip_reason": "memo_not_ready_budget",
                "data_commit": "d" * 40,
                "inputs": [
                    {
                        "path": "docs/data/library/markets/aex/screen/latest_signals.csv",
                        "sha256": "abc",
                    }
                ],
            },
            separators=(",", ":"),
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "value_investor.strategy_book_memo_catchup.restore_pinned_screens",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            PinnedScreenRestoreError("git checkout deadbeef failed")
        ),
    )
    findings = check_strategy_book_memo_job(
        repo_root=tmp_path,
        now=datetime(2026, 12, 25, 8, tzinfo=UTC),
        persist=True,
    )
    assert findings
    assert all(row.title != "Ops monitor check crashed" for row in findings)
    assert any(row.title == "Strategy book memo job failed" for row in findings)


def test_pinned_screen_restore_failure_surfaces_memo_job_failed(
    tmp_path: Path, monkeypatch
) -> None:
    from value_investor.strategy_book_memo_catchup import PinnedScreenRestoreError

    _green(tmp_path)
    _write_json(
        tmp_path / "docs/data/strategy_book_registration.json",
        {"signed": True, "spend_enabled": True},
    )
    pin_commit = "d" * 40
    screen = tmp_path / "docs/data/library/markets/aex/screen"
    screen.mkdir(parents=True)
    (screen / "latest_signals.csv").write_text("ticker\nPRX.AS\n", encoding="utf-8")
    (screen / "latest_summary.json").write_text("{}", encoding="utf-8")
    log_path = tmp_path / "docs/data/strategy_book_memo_log.jsonl"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text(
        json.dumps(
            {
                "ticker": "PRX.AS",
                "market": "aex",
                "kind": "signal_day",
                "session": "2026-11-20",
                "action": "skipped",
                "skip_reason": "memo_not_ready_budget",
                "data_commit": pin_commit,
                "inputs": [
                    {
                        "path": "docs/data/library/markets/aex/screen/latest_signals.csv",
                        "sha256": "abc",
                    },
                    {
                        "path": "docs/data/library/markets/aex/screen/latest_summary.json",
                        "sha256": "def",
                    },
                ],
            },
            separators=(",", ":"),
        )
        + "\n",
        encoding="utf-8",
    )

    def boom(*_args, **_kwargs):
        raise PinnedScreenRestoreError("pinned screen commit deadbeef is missing")

    monkeypatch.setattr(
        "value_investor.strategy_book_memo_catchup.restore_pinned_screens",
        boom,
    )
    summary = run_strategy_book_memo_job(
        repo_root=tmp_path,
        now=datetime(2026, 11, 3, 20, tzinfo=UTC),
        markets=[],
        persist=False,
        runner=lambda **_kwargs: (_ for _ in ()).throw(AssertionError("runner")),
        budget_status=lambda: {"constraining": False, "remaining_weekly_ops_usd": 640.0},
        record_spend=lambda _amount: None,
    )
    assert any("missing" in str(item) for item in summary.get("errors") or [])
    findings = findings_from_memo_job(summary)
    assert any(row.get("title") == "Strategy book memo job failed" for row in findings)


def test_past_fill_budget_skip_retry_after_fill_close(tmp_path: Path) -> None:
    _seed_budget_skip(tmp_path)
    _extend_signal_chart(tmp_path, [date(2026, 10, 31)], [39.0])
    calls: list[str] = []

    def runner(**kwargs):
        calls.append(kwargs["ticker"])
        return {"verdict": "hold", "finished_at": "2026-11-01T12:00:00+00:00"}

    run_strategy_book_memo_job(
        repo_root=tmp_path,
        now=datetime(2026, 11, 3, 20, tzinfo=UTC),
        markets=[],
        persist=True,
        runner=runner,
        budget_status=lambda: {"constraining": False, "remaining_weekly_ops_usd": 640.0},
        record_spend=lambda _amount: None,
    )
    assert calls == [TICKER]
    rows = [
        json.loads(line)
        for line in (tmp_path / "docs" / "data" / "strategy_book_memo_log.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    requested = [row for row in rows if row.get("action") == "requested"]
    assert len(requested) == 1
    assert requested[0]["ticker"] == TICKER


def test_imminent_budget_skip_retry_only_before_fill_close(tmp_path: Path) -> None:
    _seed_budget_skip(tmp_path)
    _extend_signal_chart(tmp_path, [date(2026, 10, 31)], [39.0])
    calls: list[str] = []

    def runner(**kwargs):
        calls.append(kwargs["ticker"])
        return {"verdict": "hold", "finished_at": "2026-10-31T14:00:00+00:00"}

    run_strategy_book_memo_job(
        repo_root=tmp_path,
        now=datetime(2026, 10, 31, 14, tzinfo=UTC),
        markets=[],
        persist=True,
        runner=runner,
        budget_status=lambda: {"constraining": False, "remaining_weekly_ops_usd": 640.0},
        record_spend=lambda _amount: None,
    )
    assert calls == [TICKER]

    calls.clear()
    run_strategy_book_memo_job(
        repo_root=tmp_path,
        now=datetime(2026, 11, 3, 20, tzinfo=UTC),
        markets=[],
        persist=True,
        runner=lambda **_kwargs: calls.append("late"),
        budget_status=lambda: {"constraining": False, "remaining_weekly_ops_usd": 640.0},
        record_spend=lambda _amount: None,
    )
    assert calls == []


def test_imminent_budget_skip_respects_spend_and_headroom(tmp_path: Path) -> None:
    _seed_budget_skip(tmp_path)
    _extend_signal_chart(tmp_path, [date(2026, 10, 31)], [39.0])
    calls: list[str] = []

    run_strategy_book_memo_job(
        repo_root=tmp_path,
        now=datetime(2026, 10, 31, 14, tzinfo=UTC),
        markets=[],
        persist=True,
        runner=lambda **_kwargs: calls.append("x"),
        budget_status=lambda: {"constraining": True, "remaining_weekly_ops_usd": 0.0},
        record_spend=lambda _amount: None,
    )
    assert calls == []

    calls.clear()
    (tmp_path / "docs" / "data" / "strategy_book_registration.json").unlink()
    _green(tmp_path)
    log = tmp_path / "docs" / "data" / "strategy_book_memo_log.jsonl"
    log.write_text(log.read_text(encoding="utf-8"), encoding="utf-8")
    run_strategy_book_memo_job(
        repo_root=tmp_path,
        now=datetime(2026, 10, 31, 14, tzinfo=UTC),
        markets=[],
        persist=True,
        runner=lambda **_kwargs: calls.append("x"),
        budget_status=lambda: {"constraining": False, "remaining_weekly_ops_usd": 640.0},
        record_spend=lambda _amount: None,
    )
    assert calls == []


def test_run_pending_fill_memo_pass_records_forward_slot_budget_defaults(tmp_path: Path) -> None:
    _green(tmp_path)
    _write_json(
        tmp_path / "docs" / "data" / "strategy_book_registration.json",
        {"signed": True, "spend_enabled": True},
    )
    observe = {
        "events": [
            {
                "kind": "pending_fill",
                "column": COLUMN_PRIMARY,
                "market": "ftse350",
                "ticker": TICKER,
                "session": SESSION.isoformat(),
            },
        ]
    }

    summary = run_pending_fill_memo_pass(
        repo_root=tmp_path,
        now=datetime(2026, 11, 2, 12, tzinfo=UTC),
        persist=False,
        observe=observe,
        runner=lambda **_kwargs: {
            "verdict": "hold",
            "finished_at": "2026-11-05T12:00:00+00:00",
        },
        budget_status=lambda: {"constraining": False, "remaining_weekly_ops_usd": 640.0},
        record_spend=lambda _amount: None,
    )
    assert summary["memo_time_budget_seconds"] == 30 * 60
    assert summary["memo_per_run_cap"] == 12
    assert "attempted" in summary
    assert "backlog_after_pass" in summary


def test_run_pending_fill_memo_pass_requests_signal_day_for_primary(tmp_path: Path) -> None:
    _green(tmp_path)
    _write_json(
        tmp_path / "docs" / "data" / "strategy_book_registration.json",
        {"signed": True, "spend_enabled": True},
    )
    observe = {
        "events": [
            {
                "kind": "pending_fill",
                "column": COLUMN_PRIMARY,
                "market": "ftse350",
                "ticker": TICKER,
                "session": SESSION.isoformat(),
            },
            {
                "kind": "pending_fill",
                "column": "buy_on_signal",
                "market": "ftse350",
                "ticker": "SKIP.L",
                "session": SESSION.isoformat(),
            },
        ]
    }

    def runner(**_kwargs):
        return {"verdict": "hold", "finished_at": "2026-11-05T12:00:00+00:00"}

    summary = run_pending_fill_memo_pass(
        repo_root=tmp_path,
        now=datetime(2026, 11, 2, 12, tzinfo=UTC),
        persist=True,
        observe=observe,
        runner=runner,
        budget_status=lambda: {"constraining": False, "remaining_weekly_ops_usd": 640.0},
        record_spend=lambda _amount: None,
    )
    requested = [row for row in summary["logged"] if row.get("action") == "requested"]
    assert len(requested) == 1
    assert requested[0]["kind"] == "signal_day"
    assert requested[0]["ticker"] == TICKER
    assert summary["pending_fill_candidates"] == 1


def test_run_pending_fill_memo_pass_uses_call_coverage_when_f9_blocks_signal_day(
    tmp_path: Path,
) -> None:
    call_ticker = "CALL.L"
    days = _weekdays_ending(SESSION, 30)
    _chart(tmp_path, call_ticker, days, _decline_closes(len(days)))
    _screen(tmp_path, date(2026, 10, 23), [_screen_row(ticker=call_ticker)])
    _write_json(
        tmp_path / "docs" / "data" / "operating_decline_gate.json",
        {"as_of": "2026-11-05", "names": {call_ticker: {"verdict": "clear", "market": "ftse350"}}},
    )
    _write_json(
        tmp_path / "docs" / "data" / "sector_headwind_gate.json",
        {
            "as_of": "2026-11-05",
            "names_by_market": {
                "ftse350": {call_ticker: {"sector_verdict": "sound", "sector_basis": "own_market"}}
            },
        },
    )
    _filings(tmp_path, call_ticker, "2026-10-20T00:00:00+00:00")
    _write_json(
        tmp_path / "docs" / "data" / "strategy_book_registration.json",
        {"signed": True, "spend_enabled": True},
    )
    observe = {
        "events": [
            {
                "kind": "pending_fill",
                "column": COLUMN_PRIMARY,
                "market": "ftse350",
                "ticker": call_ticker,
                "session": SESSION.isoformat(),
            }
        ]
    }
    summary = run_pending_fill_memo_pass(
        repo_root=tmp_path,
        now=datetime(2026, 11, 2, 12, tzinfo=UTC),
        persist=True,
        observe=observe,
        runner=lambda **_kwargs: {
            "verdict": "hold",
            "finished_at": "2026-11-05T12:00:00+00:00",
        },
        budget_status=lambda: {"constraining": False, "remaining_weekly_ops_usd": 640.0},
        record_spend=lambda _amount: None,
    )
    requested = [row for row in summary["logged"] if row.get("action") == "requested"]
    assert len(requested) == 1
    assert requested[0]["kind"] == "call_coverage"


def test_memo_finished_after_fill_close_fails_memo_recent_at_fill(tmp_path: Path) -> None:
    _green(tmp_path)
    fill_day = date(2026, 10, 31)
    _extend_signal_chart(tmp_path, [fill_day], [39.0])
    _memo(tmp_path, TICKER, "2026-10-31T17:00:00+00:00")
    name = _one(tmp_path)
    memo = name.checks["memo_recent"]
    assert memo.passed is False
    assert name.memo_needed is True


def test_last_session_cursor_survives_a_run_with_no_scored_closes(tmp_path: Path) -> None:
    _green(tmp_path)
    prior = SESSION.isoformat()
    _write_json(
        tmp_path / "docs" / "data" / "strategy_book_memo_job.json",
        {"schema_version": 1, "last_run_by_market": {"ftse350": {"session": prior}}},
    )
    run_strategy_book_memo_job(
        repo_root=tmp_path,
        now=datetime(2026, 11, 2, 12, tzinfo=UTC),
        markets=["ftse350"],
        sessions_by_market={"ftse350": []},
        persist=True,
        runner=lambda **_kwargs: None,
    )
    stored = json.loads(
        (tmp_path / "docs" / "data" / "strategy_book_memo_job.json").read_text(encoding="utf-8")
    )
    assert stored["last_run_by_market"]["ftse350"]["session"] == prior


def test_sort_memo_requests_prefers_holdings_then_soonest_fill(tmp_path: Path) -> None:
    paths = repo_paths(tmp_path)
    days = _weekdays_ending(date(2026, 11, 20), 12)
    _chart(tmp_path, "HL.L", days, _decline_closes(len(days)))
    _chart(tmp_path, "LL.L", days, _decline_closes(len(days)))
    holdings = {("ftse350", "HL.L")}
    now = datetime(2026, 11, 21, 8, 0, tzinfo=UTC)
    soon = MemoRequest(
        market="ftse350",
        ticker="LL.L",
        kind="signal_day",
        session="2026-11-20",
        review_index=None,
        input_paths=[],
    )
    held = MemoRequest(
        market="ftse350",
        ticker="HL.L",
        kind="signal_day",
        session="2026-11-18",
        review_index=None,
        input_paths=[],
    )
    ordered = sort_memo_requests([soon, held], paths=paths, holdings=holdings, now=now)
    assert [row.ticker for row in ordered] == ["HL.L", "LL.L"]


def test_runner_error_imminent_retry_requests_again(tmp_path: Path) -> None:
    _green(tmp_path)
    _write_json(
        tmp_path / "docs" / "data" / "strategy_book_registration.json",
        {"signed": True, "spend_enabled": True},
    )
    fill_day = date(2026, 10, 31)
    _extend_signal_chart(tmp_path, [fill_day], [38.5])
    log = tmp_path / "docs" / "data" / "strategy_book_memo_log.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(
        json.dumps(
            {
                "market": "ftse350",
                "ticker": TICKER,
                "kind": "call_coverage",
                "session": SESSION.isoformat(),
                "action": "skipped",
                "skip_reason": "runner_error: auth",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    calls: list[str] = []

    def runner(**_kwargs):
        calls.append("ok")
        return {"verdict": "hold", "finished_at": "2026-10-31T16:00:00+00:00"}

    summary = run_strategy_book_memo_job(
        repo_root=tmp_path,
        now=datetime(2026, 10, 30, 14, tzinfo=UTC),
        markets=[],
        persist=True,
        runner=runner,
        budget_status=lambda: {"constraining": False, "remaining_weekly_ops_usd": 640.0},
        record_spend=lambda _amount: None,
    )
    assert calls == ["ok"]
    assert any(row.get("action") == "requested" for row in summary["logged"])


def test_observe_memo_gap_builds_pending_fill_request(tmp_path: Path) -> None:
    _green(tmp_path)
    paths = repo_paths(tmp_path)
    gate_history = GateHistory.load(paths.decline, paths.sector)
    observe = {
        "events": [
            {
                "kind": "memo_not_ready",
                "column": COLUMN_PRIMARY,
                "market": "ftse350",
                "ticker": TICKER,
                "session": SESSION.isoformat(),
                "fill_session": "2026-10-31",
            }
        ]
    }
    requests = memo_requests_for_observe_memo_gaps(
        observe, rows=[], paths=paths, gate_history=gate_history
    )
    assert len(requests) == 1
    assert requests[0].kind == "signal_day"
    assert requests[0].ticker == TICKER


def test_findings_warn_on_open_runner_error_before_fill(tmp_path: Path) -> None:
    _green(tmp_path)
    paths = repo_paths(tmp_path)
    log = paths.memo_log
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(
        json.dumps(
            {
                "market": "ftse350",
                "ticker": TICKER,
                "kind": "signal_day",
                "session": SESSION.isoformat(),
                "action": "skipped",
                "skip_reason": "runner_error: auth",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    _extend_signal_chart(tmp_path, [date(2026, 10, 31)], [38.0])
    summary = {
        "spend_enabled": True,
        "runner_error_imminent_open": 1,
        "runner_error_imminent_preview": ["ftse350:AAA.L"],
    }
    rows = findings_from_memo_job(summary, now=datetime(2026, 10, 30, 12, tzinfo=UTC))
    assert any(row["title"] == TITLE_RUNNER_RETRY for row in rows)
