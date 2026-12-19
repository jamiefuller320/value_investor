"""Memo Call63 scoring instrument — observe-only, influences_live false."""

from __future__ import annotations

import gzip
import inspect
import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from value_investor.ops_monitor import check_strategy_book_memo_calls, collect_ops_findings
from value_investor.strategy_book_memo_calls import (
    EPOCH_ID,
    RULES,
    TITLE_FAILED,
    TITLE_REFRESHED,
    bootstrap_spread_interval,
    findings_for_store,
    readout_verdict,
    refresh_memo_calls,
    resolve_memo_at_cutoff,
    rules_sha256,
)
from value_investor.strategy_book_rules import MEMO_MAX_AGE_DAYS, session_close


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


def _write_revision_gz(path: Path, doc: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "revision_id": path.stem.replace(".json", ""),
        "as_of": doc["updated_at"],
        "run_at": doc["updated_at"],
        "mode": "update",
        "document": doc,
        "sources_as_of": {},
    }
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        handle.write(json.dumps(payload))


def _minimal_repo(tmp_path: Path) -> tuple[Path, list[date]]:
    root = tmp_path / "repo"
    data = root / "docs" / "data"
    charts = data / "charts"
    research = data / "research" / "AAA.L"
    research.mkdir(parents=True)
    hist = data / "history"
    hist.mkdir(parents=True)

    days = _weekdays(date(2026, 1, 5), 120)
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
        "events": [
            {
                "market": "ftse350",
                "ticker": "AAA.L",
                "session": signal.isoformat(),
                "fill_session": fill.isoformat(),
                "kind": "filled",
                "column": "primary",
            }
        ],
        "episodes": [
            {
                "market": "ftse350",
                "ticker": "AAA.L",
                "column": "primary",
                "signal_session": signal.isoformat(),
                "fill_session": fill.isoformat(),
                "status": "open",
            }
        ],
    }
    (data / "strategy_book_observe.json").write_text(json.dumps(observe), encoding="utf-8")
    (data / "strategy_book_forward_status.json").write_text(
        json.dumps({"candidates": []}), encoding="utf-8"
    )
    return root, days


def test_rules_hash_pinned() -> None:
    assert EPOCH_ID == "memo-call-v0"
    assert rules_sha256() == ("4d8bcf670e99568386c611b4ad6a20cbf7614ed5619c490390e30bdc0b5b7f04")


def test_revision_cutoff_ignores_future_and_stale(tmp_path: Path) -> None:
    root, days = _minimal_repo(tmp_path)
    research = root / "docs" / "data" / "research" / "AAA.L"
    fill = days[11]
    cutoff = session_close("ftse350", fill)

    fresh = {
        "ticker": "AAA.L",
        "updated_at": (cutoff - timedelta(days=5)).isoformat(),
        "research_call_63": "outperform",
        "research_verdict": "accumulate",
        "research_confidence": 0.8,
        "memo_quality": {"grade": "b"},
    }
    stale = {
        **fresh,
        "updated_at": (cutoff - timedelta(days=MEMO_MAX_AGE_DAYS + 2)).isoformat(),
        "research_call_63": "underperform",
    }
    future = {
        **fresh,
        "updated_at": (cutoff + timedelta(days=1)).isoformat(),
        "research_call_63": "strong_outperform",
    }

    rev_dir = research / "revisions"
    _write_revision_gz(rev_dir / "20260101T120000Z.json.gz", stale)
    _write_revision_gz(rev_dir / "20260110T120000Z.json.gz", fresh)
    _write_revision_gz(rev_dir / "20260201T120000Z.json.gz", future)
    (research / "timeline.json").write_text(
        json.dumps(
            {
                "ticker": "AAA.L",
                "revisions": [
                    {
                        "revision_id": "20260101T120000Z",
                        "as_of": stale["updated_at"],
                        "mode": "update",
                    },
                    {
                        "revision_id": "20260110T120000Z",
                        "as_of": fresh["updated_at"],
                        "mode": "update",
                    },
                    {
                        "revision_id": "20260201T120000Z",
                        "as_of": future["updated_at"],
                        "mode": "update",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    resolved = resolve_memo_at_cutoff(research, cutoff)
    assert resolved is not None
    assert resolved.call == "outperform"


def test_ledger_immutable_and_outcomes(tmp_path: Path) -> None:
    root, days = _minimal_repo(tmp_path)
    research = root / "docs" / "data" / "research" / "AAA.L"
    fill = days[11]
    cutoff = session_close("ftse350", fill)
    doc_dict = {
        "ticker": "AAA.L",
        "updated_at": (cutoff - timedelta(days=2)).isoformat(),
        "research_verdict": "accumulate",
        "research_confidence": 0.7,
        "research_call_63": "strong_outperform",
        "memo_quality": {"grade": "a"},
    }
    rev_dir = research / "revisions"
    _write_revision_gz(rev_dir / "20260115T120000Z.json.gz", doc_dict)
    (research / "timeline.json").write_text(
        json.dumps(
            {
                "ticker": "AAA.L",
                "revisions": [
                    {
                        "revision_id": "20260115T120000Z",
                        "as_of": doc_dict["updated_at"],
                        "mode": "update",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    first = refresh_memo_calls(repo_root=root, persist=True)
    assert first["counts"]["with_call"] == 1
    ledger_path = root / "docs" / "data" / "strategy_book_memo_calls_ledger.jsonl"
    assert ledger_path.is_file()
    line1 = ledger_path.read_text(encoding="utf-8").strip()

    # Change live research.json — ledger must stay on the archived call.
    (research / "research.json").write_text(
        json.dumps({**doc_dict, "research_call_63": "underperform"}),
        encoding="utf-8",
    )
    second = refresh_memo_calls(repo_root=root, persist=True)
    assert second["counts"]["with_call"] == 1
    assert ledger_path.read_text(encoding="utf-8").strip() == line1
    store = json.loads((root / "docs" / "data" / "strategy_book_memo_calls.json").read_text())
    row = store["candidates"][0]
    assert row["call"] == "strong_outperform"
    assert row["outcome_63"] in {"matured", "pending"}
    if row["outcome_63"] == "matured":
        assert row["matched_excess_63"] is not None


def test_basket_subtraction_changes_with_basket(tmp_path: Path) -> None:
    root, days = _minimal_repo(tmp_path)
    charts = root / "docs" / "data" / "charts"
    # Flat basket, rising name → positive excess
    flat = [100.0] * len(days)
    rising = [100.0 + i for i in range(len(days))]
    _write_chart(charts / "AAA.L.json", "AAA.L", days, rising)
    _write_chart(charts / "BBB.L.json", "BBB.L", days, flat)
    _write_chart(charts / "CCC.L.json", "CCC.L", days, flat)
    research = root / "docs" / "data" / "research" / "AAA.L"
    fill = days[11]
    cutoff = session_close("ftse350", fill)
    payload = {
        "ticker": "AAA.L",
        "updated_at": (cutoff - timedelta(days=1)).isoformat(),
        "research_call_63": "outperform",
        "research_verdict": "neutral",
        "research_confidence": 0.5,
    }
    (research / "research.json").write_text(json.dumps(payload), encoding="utf-8")

    store = refresh_memo_calls(repo_root=root, persist=False)
    row = store["candidates"][0]
    assert row["matched_excess_20"] is not None
    assert row["matched_excess_20"] > 0


def test_bootstrap_deterministic() -> None:
    rows = []
    for week in range(4):
        for call, excess in (("strong_outperform", 0.05), ("underperform", -0.02)):
            rows.append(
                {
                    "entry_week": f"2026-W{week + 10:02d}",
                    "call": call,
                    "matched_excess_63": excess,
                }
            )
    a = bootstrap_spread_interval(
        rows,
        horizon=63,
        outcome_key="matched_excess_63",
        point_key="call",
        top_values=frozenset({"strong_outperform"}),
        bottom_values=frozenset({"underperform"}),
        seed=RULES["bootstrap_seed"],
        draws=200,
    )
    b = bootstrap_spread_interval(
        rows,
        horizon=63,
        outcome_key="matched_excess_63",
        point_key="call",
        top_values=frozenset({"strong_outperform"}),
        bottom_values=frozenset({"underperform"}),
        seed=RULES["bootstrap_seed"],
        draws=200,
    )
    assert a["interval"] == b["interval"]
    assert a["spread"] == b["spread"]


def test_readout_gate() -> None:
    rows = []
    for i in range(1, 13):
        for j in range(20):
            rows.append(
                {
                    "call": "outperform" if j % 2 == 0 else "underperform",
                    "matched_excess_63": 0.02 if j % 2 == 0 else -0.01,
                    "entry_week": f"2026-W{i:02d}",
                    "outcome_63": "matured",
                }
            )
    spread = {
        "interval": [0.01, 0.03],
        "spread": 0.02,
    }
    assert readout_verdict(rows[:50], spread) == "awaiting_data"
    assert readout_verdict(rows, spread) == "calls_discriminate"
    assert readout_verdict(rows, {"interval": [-0.02, -0.01]}) == "calls_inverted"
    assert readout_verdict(rows, {"interval": [-0.01, 0.01]}) == "no_discrimination"


def test_ops_findings_and_collect_ops(tmp_path: Path) -> None:
    root, _days = _minimal_repo(tmp_path)
    findings = check_strategy_book_memo_calls(repo_root=root, now=datetime(2026, 6, 1, tzinfo=UTC))
    titles = {row.title for row in findings}
    assert TITLE_REFRESHED in titles
    assert "check_strategy_book_memo_calls" in inspect.getsource(collect_ops_findings)

    coverage_day = datetime(2026, 12, 29, 12, 0, tzinfo=UTC)
    low = findings_for_store(root, now=coverage_day, persist=True)
    # Without calls the last-week coverage warn may appear once field is expected.
    assert any(row["title"] == TITLE_REFRESHED for row in low)


def test_refresh_failure_emits_failed(tmp_path: Path) -> None:
    root, _days = _minimal_repo(tmp_path)
    observe = root / "docs" / "data" / "strategy_book_observe.json"
    observe.write_text("{not-json", encoding="utf-8")
    findings = check_strategy_book_memo_calls(repo_root=root)
    assert any(row.title == TITLE_FAILED for row in findings)
