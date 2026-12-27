from __future__ import annotations

import importlib.util
import inspect
import json
from datetime import timedelta
from pathlib import Path

import pytest

from value_investor import complete_names as cn
from value_investor.complete_names_p1_ingest_pins import (
    list_p1_ingest_pin_rows,
    list_p1_ingest_pin_tickers,
)


def _write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _load_complete_names_test_world():
    path = Path(__file__).with_name("test_complete_names.py")
    spec = importlib.util.spec_from_file_location("_test_complete_names", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.World, mod.DAY0


def test_list_p1_ingest_pins_holdings_before_feeders(tmp_path: Path) -> None:
    store = tmp_path / "complete_names.json"
    payload = {
        "rows": [
            {
                "key": "sp500:Z",
                "market": "sp500",
                "ticker": "Z",
                "complete": False,
                "p1_tier": cn.P1_TIER_FEEDER_REST,
                "gaps": ["research_overlay"],
            },
            {
                "key": "sp500:A",
                "market": "sp500",
                "ticker": "A",
                "complete": False,
                "p1_tier": cn.P1_TIER_HOLDING,
                "gaps": ["filing_bodies"],
            },
        ]
    }
    _write(store, payload)
    rows = list_p1_ingest_pin_rows(payload, market_id="sp500")
    assert [row["ticker"] for row in rows] == ["A", "Z"]
    assert list_p1_ingest_pin_tickers("sp500", store_path=store) == ["A", "Z"]


def test_task_row_rejects_foreign_id_collision() -> None:
    active = {
        "task_id": "eng-20261222-01",
        "task_title": "Data pillar: raise complete names - FCF basis not bound (round 1)",
    }
    tasks = [
        {
            "id": "eng-20261222-01",
            "source": "post_run_review",
            "title": "Unrelated pipeline task",
            "status": "merged",
        }
    ]
    assert cn._task_row_for_slot(active, tasks) is None


def test_measuring_slot_does_not_block_draft(tmp_path: Path) -> None:
    World, day0 = _load_complete_names_test_world()
    world = World(tmp_path)
    day = day0 + timedelta(days=7)
    world.run(day)
    payload = json.loads(world.store.read_text())
    payload["targets"] = [
        {
            "id": "decline_verdict",
            "kind": "completeness",
            "stalled": True,
            "count": 10,
            "p1_tier": 2,
        },
    ]
    payload.setdefault("memo_delivery", {})["memo_not_ready"] = 7
    payload["improvement"] = {
        "active": [
            {
                "target_id": "memo_delivery",
                "task_id": "eng-20261201-01",
                "task_title": "Data pillar: raise complete names - signal-day memo not ready by the fill (round 1)",
                "round": 1,
                "count_at_draft": 7,
                "closed_on": day.isoformat(),
                "closed_status": "merged",
            }
        ],
        "log": [],
        "escalated": {},
    }
    _write(world.store, payload)
    _write(
        world.tasks,
        {
            "tasks": [
                {
                    "id": "eng-20261201-01",
                    "status": "merged",
                    "source": cn.TASK_SOURCE,
                    "title": "Data pillar: raise complete names - signal-day memo not ready by the fill (round 1)",
                }
            ]
        },
    )
    result = world.loop(day)
    assert result["action"] == "drafted"
    assert result["target_id"] == "decline_verdict"


@pytest.mark.parametrize(
    ("fn_name", "needle"),
    [
        ("collect_ops_findings", "check_complete_names_p1_ingest_pins"),
    ],
)
def test_ops_monitor_wiring(fn_name: str, needle: str) -> None:
    from value_investor import ops_monitor

    assert needle in inspect.getsource(getattr(ops_monitor, fn_name))
