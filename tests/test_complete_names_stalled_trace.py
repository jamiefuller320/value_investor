from __future__ import annotations

import inspect
import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from value_investor import complete_names as cn
from value_investor import complete_names_stalled_trace as trace

DAY0 = date(2026, 12, 1)


def _write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _bind(ticker: str, *, overlay: bool = True, **extra) -> dict:
    row = {
        "ticker": ticker,
        "signal": "buy",
        "key_filing_bodies": True,
        "fcf_basis_bound": True,
        "overlay_bound": overlay,
        "memo_recent": False,
    }
    row.update(extra)
    return row


def test_pick_rotates_skips_unchanged_same_name(tmp_path: Path) -> None:
    rows = [
        {"key": "sp500:A", "complete": False, "gaps": ["sector_verdict"], "p1_tier": 2},
        {"key": "sp500:B", "complete": False, "gaps": ["sector_verdict"], "p1_tier": 2},
    ]
    tracking = {"bootstrap_date": "2026-12-01", "first_incomplete": {}, "first_in_scope": {}}
    previous = {
        "current": {
            "key": "sp500:A",
            "gaps_fingerprint": trace.gaps_fingerprint(["sector_verdict"]),
        }
    }
    picked = trace._pick_candidates(
        rows, tracking=tracking, as_of=date(2026, 12, 10), previous=previous, limit=1
    )
    assert picked[0]["key"] == "sp500:B"


def test_pick_prefers_lower_p1_tier_and_multi_gap(tmp_path: Path) -> None:
    rows = [
        {"key": "sp500:A", "complete": False, "gaps": ["sector_verdict"], "p1_tier": 2},
        {
            "key": "ftse350:H.L",
            "complete": False,
            "gaps": ["decline_verdict", "sector_verdict"],
            "p1_tier": 0,
        },
    ]
    tracking = {"bootstrap_date": "2026-12-01"}
    picked = trace._pick_candidates(
        rows, tracking=tracking, as_of=date(2026, 12, 10), previous={}, limit=1
    )
    assert picked[0]["key"] == "ftse350:H.L"


def test_pick_up_to_three_names(tmp_path: Path) -> None:
    rows = [
        {"key": f"sp500:{i}", "complete": False, "gaps": ["sector_verdict"], "p1_tier": 2}
        for i in range(5)
    ]
    tracking = {"bootstrap_date": "2026-12-01"}
    picked = trace._pick_candidates(
        rows, tracking=tracking, as_of=date(2026, 12, 10), previous={}, limit=3
    )
    assert len(picked) == 3


def test_trace_records_blockers(tmp_path: Path) -> None:
    root = tmp_path
    charts = root / "charts"
    store = root / "complete_names.json"
    overlay_gaps = 2
    ftse_rows = [_bind(f"F{i}.L", in_buy_tier=True, in_strategy_book=False) for i in range(3)]
    lib_rows = [
        _bind(
            f"L{i}",
            overlay=i >= overlay_gaps,
            market_id="sp500",
            signal_as_of="2026-11-30T07:00:00+00:00",
        )
        for i in range(6)
    ]
    _write(root / "ftse.json", {"screen_run_at": "2026-11-30T07:00:00+00:00", "rows": ftse_rows})
    _write(root / "lib.json", {"rows": lib_rows})
    tickers = [row["ticker"] for row in ftse_rows + lib_rows]
    decline = {
        t: {"verdict": "clear", "checks": {"interim_revenue": {"evaluable": True}}} for t in tickers
    }
    _write(root / "decline.json", {"names": decline})
    sector = {
        "ftse350": {row["ticker"]: {"sector_verdict": "sound"} for row in ftse_rows},
        "sp500": {row["ticker"]: {"sector_verdict": "headwind"} for row in lib_rows},
    }
    _write(root / "sector.json", {"names_by_market": sector})
    dates = [(date(2026, 9, 1) + timedelta(days=i)).isoformat() for i in range(160)]
    for t in tickers:
        _write(charts / f"{t}.json", {"dates": dates})
    _write(root / "book.json", {"episodes": [], "events": [], "counts": {}})
    cn.run_complete_names(
        store_path=store,
        ftse_inventory_path=root / "ftse.json",
        library_inventory_path=root / "lib.json",
        decline_path=root / "decline.json",
        sector_path=root / "sector.json",
        strategy_book_path=root / "book.json",
        charts_dir=charts,
        workflows_dir=root / "workflows",
        archive_status_path=root / "archive_status.json",
        archive_run_path=root / "archive_run.json",
        archive_miss_rate_path=root / "archive_miss.json",
        archive_persistence_path=root / "archive_persistence.json",
        as_of=DAY0,
        now=datetime(DAY0.year, DAY0.month, DAY0.day, 12, tzinfo=UTC),
    )
    trace_path = tmp_path / "trace.json"
    result = trace.run_stalled_name_trace(
        complete_names_path=store,
        store_path=trace_path,
        ftse_inventory_path=root / "ftse.json",
        library_inventory_path=root / "lib.json",
        decline_path=root / "decline.json",
        sector_path=root / "sector.json",
        strategy_book_path=root / "book.json",
        charts_dir=charts,
        as_of=DAY0,
    )
    assert result["ok"] and result["traced"]
    current = result["payload"]["current"]
    assert current["primary_blocker"] == "research_overlay"
    assert "research_overlay" in current.get("blockers", [])
    ids = [row["input_id"] for row in current["inputs"]]
    assert "memo_recent" in ids
    assert any(
        row["input_id"] == "research_overlay" and row["blocking"] for row in current["inputs"]
    )


def test_loop_hints_from_all_blockers() -> None:
    traces = [
        {"blockers": ["research_overlay", "fcf_basis"], "primary_blocker": "research_overlay"},
        {"blockers": ["decline_verdict"], "primary_blocker": "decline_verdict"},
    ]
    hints = trace.loop_hints_from_traces(traces)
    assert hints == ["research_overlay", "fcf_basis", "decline_verdict"]


def test_order_stalled_for_draft_puts_hints_first() -> None:
    stalled = [
        {"id": "sector_verdict", "kind": "completeness", "p1_tier": 2, "stalled": True},
        {"id": "decline_verdict", "kind": "completeness", "p1_tier": 2, "stalled": True},
    ]
    ordered = trace.order_stalled_for_draft(stalled, ["decline_verdict", "sector_verdict"])
    assert [row["id"] for row in ordered] == ["decline_verdict", "sector_verdict"]


def test_loop_hint_breaks_tie_within_same_band(tmp_path: Path) -> None:
    targets = [
        {
            "id": "sector_verdict",
            "kind": "completeness",
            "p1_tier": 2,
            "stalled": True,
            "count": 10,
        },
        {
            "id": "decline_verdict",
            "kind": "completeness",
            "p1_tier": 2,
            "stalled": True,
            "count": 5,
        },
    ]
    picked = trace.select_stalled_improvement_target(
        targets,
        {},
        trace_hint_id="decline_verdict",
    )
    assert picked["id"] == "decline_verdict"


def test_loop_hint_does_not_override_higher_p1_band() -> None:
    targets = [
        {
            "id": "memo_delivery",
            "kind": "memo_delivery",
            "p1_tier": 1,
            "stalled": True,
            "count": 7,
        },
        {
            "id": "sector_verdict",
            "kind": "completeness",
            "p1_tier": 2,
            "stalled": True,
            "count": 40,
        },
    ]
    picked = trace.select_stalled_improvement_target(
        targets,
        {},
        trace_hint_id="sector_verdict",
    )
    assert picked["id"] == "memo_delivery"


@pytest.mark.parametrize(
    ("fn_name", "needle"),
    [
        ("collect_ops_findings", "check_complete_names_stalled_trace"),
    ],
)
def test_ops_monitor_wiring(fn_name: str, needle: str) -> None:
    from value_investor import ops_monitor

    assert needle in inspect.getsource(getattr(ops_monitor, fn_name))


def test_stalled_trace_store_is_committed_by_ops_monitor() -> None:
    script = Path("scripts/gha_commit_ops_monitor.sh").read_text(encoding="utf-8")
    assert "docs/data/complete_names_stalled_trace.json" in script


def test_stalled_trace_runs_after_complete_names_check() -> None:
    from value_investor.ops_monitor import collect_ops_findings

    source = inspect.getsource(collect_ops_findings)
    assert source.index("check_complete_names") < source.index("check_complete_names_stalled_trace")


def test_ops_finding_is_warn_only_observe() -> None:
    row = trace.ops_finding_from_stalled_trace(
        {
            "current": {
                "key": "sp500:X",
                "p1_tier": 2,
                "days_stuck": 3,
                "gaps": ["sector_verdict"],
                "primary_blocker": "sector_verdict",
                "loop_hint_target_id": "sector_verdict",
            }
        }
    )
    assert row is not None
    assert row["severity"] == "warn"
    assert row["auto_fixable"] is False
    assert "Observe-only" in row["summary"]
