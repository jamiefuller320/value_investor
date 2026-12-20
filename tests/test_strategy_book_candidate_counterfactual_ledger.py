"""Candidate counterfactual ledger — observe-only, fair-cost horizons."""

from __future__ import annotations

import inspect
import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from value_investor.ops_monitor import (
    check_strategy_book_candidate_counterfactual_ledger,
    collect_ops_findings,
)
from value_investor.strategy_book_candidate_counterfactual_ledger import (
    EPOCH_ID,
    TITLE_REFRESHED,
    ledger_path,
    refresh_candidate_ledger,
    rules_sha256,
    skip_reason_for,
    store_path,
)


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

    days = _weekdays(date(2026, 1, 5), 120)
    strong = [100.0 + i * 1.0 for i in range(len(days))]
    weak = [50.0 - i * 0.05 for i in range(len(days))]
    basket = [50.0 + i * 0.1 for i in range(len(days))]
    _write_chart(charts / "AAA.L.json", "AAA.L", days, strong)
    _write_chart(charts / "BBB.L.json", "BBB.L", days, basket)
    _write_chart(charts / "CCC.L.json", "CCC.L", days, basket)
    _write_chart(charts / "DDD.L.json", "DDD.L", days, weak)

    screen = {
        "signals": [
            {"ticker": "AAA.L", "signal": "buy"},
            {"ticker": "BBB.L", "signal": "buy"},
            {"ticker": "CCC.L", "signal": "buy"},
            {"ticker": "DDD.L", "signal": "buy"},
        ]
    }
    (hist / "run_20260104.json").write_text(json.dumps(screen), encoding="utf-8")

    signal = days[10]
    fill = days[11]
    observe = {
        "events": [
            {
                "market": "ftse350",
                "ticker": "AAA.L",
                "session": signal.isoformat(),
                "fill_session": fill.isoformat(),
                "kind": "filled",
                "column": "primary",
            },
            {
                "market": "ftse350",
                "ticker": "DDD.L",
                "session": signal.isoformat(),
                "kind": "filled",
                "column": "decline_rejected_shadow",
            },
        ],
        "episodes": [
            {
                "market": "ftse350",
                "ticker": "AAA.L",
                "column": "primary",
                "signal_session": signal.isoformat(),
                "fill_session": fill.isoformat(),
                "status": "open",
                "regime": "above",
                "buy_cost_pct": 0.001,
                "sell_cost_pct": 0.001,
            }
        ],
    }
    roster = [
        {
            "market": "ftse350",
            "ticker": "BBB.L",
            "session": signal.isoformat(),
            "price_rule": True,
            "outcome": "filled",
            "fill_session": fill.isoformat(),
        },
        {
            "market": "ftse350",
            "ticker": "DDD.L",
            "session": signal.isoformat(),
            "price_rule": True,
            "outcome": "gate",
            "decline": "declining",
        },
    ]
    (data / "strategy_book_observe.json").write_text(json.dumps(observe), encoding="utf-8")
    (data / "strategy_book_forward_status.json").write_text(
        json.dumps({"candidates": roster}), encoding="utf-8"
    )
    return root, days


def test_rules_hash_pinned() -> None:
    assert EPOCH_ID == "candidate-counterfactual-v0"
    assert rules_sha256() == (
        "b25970e87448eadb5c285e44eeef87a09cf3e5c537b20433bdd5001c86204bf7"
    )


def test_skip_reason_mapping() -> None:
    assert skip_reason_for({"disposition": "filled"}) == "taken"
    assert skip_reason_for({"disposition": "skipped_no_slot"}) == "book_full"
    assert skip_reason_for({"disposition": "gate_rejected", "gate": "operating_decline"}) == (
        "operating_decline"
    )


def test_ledger_writes_and_scores(tmp_path: Path) -> None:
    root, _days = _minimal_repo(tmp_path)
    payload = refresh_candidate_ledger(
        repo_root=root, now=datetime(2026, 6, 1, tzinfo=UTC), persist=True
    )
    assert payload.get("influences_live") is False
    assert payload.get("leading_only") is True
    assert store_path(root).is_file()
    assert ledger_path(root).is_file()
    candidates = payload.get("candidates") or []
    assert len(candidates) >= 2
    filled = [r for r in candidates if r.get("disposition") == "filled"]
    assert filled and filled[0].get("skip_reason") == "taken"
    assert filled[0].get("outcome_10") == "matured"
    assert filled[0].get("fair_cost_10") is not None
    boards = payload.get("boards") or {}
    assert boards.get("leading_only") is True
    by_disp = boards.get("by_disposition") or {}
    assert "filled" in by_disp


def test_ops_monitor_wiring(tmp_path: Path) -> None:
    root, _days = _minimal_repo(tmp_path)
    findings = check_strategy_book_candidate_counterfactual_ledger(
        repo_root=root, now=datetime(2026, 6, 1, tzinfo=UTC)
    )
    assert findings and findings[0].title == TITLE_REFRESHED
    assert findings[0].auto_fixable is False
    assert "check_strategy_book_candidate_counterfactual_ledger" in inspect.getsource(
        collect_ops_findings
    )