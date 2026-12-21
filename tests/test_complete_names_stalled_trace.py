from __future__ import annotations

import inspect
import json
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from tests.test_complete_names import DAY0, World
from value_investor import complete_names as cn
from value_investor import complete_names_stalled_trace as trace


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
    picked = trace._pick_candidate(
        rows, tracking=tracking, as_of=date(2026, 12, 10), previous=previous
    )
    assert picked["key"] == "sp500:B"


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
    picked = trace._pick_candidate(rows, tracking=tracking, as_of=date(2026, 12, 10), previous={})
    assert picked["key"] == "ftse350:H.L"


def test_trace_records_blockers(tmp_path: Path) -> None:
    world = World(tmp_path, overlay_gaps=2)
    world.root.joinpath("book.json").write_text(
        json.dumps(
            {
                "episodes": [],
                "events": [],
                "counts": {},
            }
        ),
        encoding="utf-8",
    )
    cn.run_complete_names(
        store_path=world.store,
        ftse_inventory_path=world.root / "ftse.json",
        library_inventory_path=world.root / "lib.json",
        decline_path=world.root / "decline.json",
        sector_path=world.root / "sector.json",
        strategy_book_path=world.root / "book.json",
        charts_dir=world.charts,
        workflows_dir=world.root / "workflows",
        archive_status_path=world.root / "archive_status.json",
        archive_run_path=world.root / "archive_run.json",
        archive_miss_rate_path=world.root / "archive_miss.json",
        archive_persistence_path=world.root / "archive_persistence.json",
        as_of=DAY0,
        now=datetime(DAY0.year, DAY0.month, DAY0.day, 12, tzinfo=UTC),
    )
    trace_path = tmp_path / "trace.json"
    result = trace.run_stalled_name_trace(
        complete_names_path=world.store,
        store_path=trace_path,
        ftse_inventory_path=world.root / "ftse.json",
        library_inventory_path=world.root / "lib.json",
        decline_path=world.root / "decline.json",
        sector_path=world.root / "sector.json",
        strategy_book_path=world.root / "book.json",
        charts_dir=world.charts,
        as_of=DAY0,
    )
    assert result["ok"] and result["traced"]
    current = result["payload"]["current"]
    assert current["primary_blocker"] == "research_overlay"
    ids = [row["input_id"] for row in current["inputs"]]
    assert "memo_recent" in ids
    assert any(
        row["input_id"] == "research_overlay" and row["blocking"] for row in current["inputs"]
    )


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
