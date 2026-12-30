from __future__ import annotations

import inspect
import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from value_investor import complete_names as cn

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


class World:
    """Fixture stores for one FTSE market and one library market."""

    def __init__(self, root: Path, *, overlay_gaps: int = 4) -> None:
        self.root = root
        self.charts = root / "charts"
        self.store = root / "complete_names.json"
        self.tasks = root / "engineering_tasks.json"
        _write(self.tasks, {"tasks": []})
        self.set_overlay_gaps(overlay_gaps)

    def set_overlay_gaps(self, gaps: int) -> None:
        ftse_rows = [_bind(f"F{i}.L", in_buy_tier=True, in_strategy_book=False) for i in range(3)]
        lib_rows = [
            _bind(
                f"L{i}",
                overlay=i >= gaps,
                market_id="sp500",
                signal_as_of="2026-11-30T07:00:00+00:00",
                fcf_basis_overlay=(i % 2 == 0),
            )
            for i in range(6)
        ]
        _write(
            self.root / "ftse.json",
            {"screen_run_at": "2026-11-30T07:00:00+00:00", "rows": ftse_rows},
        )
        _write(self.root / "lib.json", {"rows": lib_rows})
        tickers = [row["ticker"] for row in ftse_rows + lib_rows]
        decline = {
            t: {
                "verdict": "clear",
                "checks": {"interim_revenue": {"evaluable": t.startswith("F")}},
            }
            for t in tickers
        }
        _write(self.root / "decline.json", {"names": decline})
        sector = {
            "ftse350": {
                row["ticker"]: {"sector_verdict": "sound", "sector_basis": "own_market"}
                for row in ftse_rows
            },
            "sp500": {
                row["ticker"]: {
                    "sector_verdict": "headwind",
                    "sector_basis": "regional",
                    "earnings_fallback_used": True,
                }
                for row in lib_rows
            },
        }
        _write(self.root / "sector.json", {"names_by_market": sector})
        dates = [(date(2026, 9, 1) + timedelta(days=i)).isoformat() for i in range(160)]
        for t in tickers:
            _write(self.charts / f"{t}.json", {"dates": dates})
        if not (self.root / "book.json").exists():
            _write(self.root / "book.json", {"episodes": [], "events": [], "counts": {}})

    def run(self, day: date, *, workflow_runs: dict | None = None) -> dict:
        return cn.run_complete_names(
            store_path=self.store,
            ftse_inventory_path=self.root / "ftse.json",
            library_inventory_path=self.root / "lib.json",
            decline_path=self.root / "decline.json",
            sector_path=self.root / "sector.json",
            strategy_book_path=self.root / "book.json",
            charts_dir=self.charts,
            workflow_runs=workflow_runs,
            workflows_dir=self.root / "workflows",
            archive_status_path=self.root / "archive_status.json",
            archive_run_path=self.root / "archive_run.json",
            archive_miss_rate_path=self.root / "archive_miss.json",
            archive_persistence_path=self.root / "archive_persistence.json",
            as_of=day,
            now=datetime(day.year, day.month, day.day, 12, tzinfo=UTC),
        )

    def loop(self, day: date) -> dict:
        return cn.draft_complete_names_improvement_task(
            store_path=self.store, tasks_path=self.tasks, as_of=day
        )

    def set_task_status(self, task_id: str, status: str) -> None:
        payload = json.loads(self.tasks.read_text())
        for row in payload["tasks"]:
            if row["id"] == task_id:
                row["status"] = status
        _write(self.tasks, payload)


def test_evaluate_name_gaps_and_flags(tmp_path: Path) -> None:
    _write(tmp_path / "X.json", {"dates": ["2026-11-27"] * 40})
    entry = {
        "market": "sp500",
        "ticker": "X",
        "bind_row": _bind("X", overlay=False, fcf_basis_overlay=True),
        "screen_at": "2026-11-29",
    }
    row = cn.evaluate_name(
        entry,
        decline_names={"X": {"verdict": "insufficient_data", "checks": {}}},
        sector_by_market={"sp500": {"X": {"sector_verdict": "sound", "sector_basis": "regional"}}},
        charts_dir=tmp_path,
        as_of=DAY0,
    )
    assert row["complete"] is False
    assert row["gaps"] == ["decline_verdict", "research_overlay"]
    assert row["differentiation_flags"] == ["sector_regional_basis", "decline_annual_only"]
    assert row["fcf_source_disagreement"] is True


def test_declining_and_headwind_are_complete(tmp_path: Path) -> None:
    _write(tmp_path / "X.json", {"dates": ["2026-11-30"] * 40})
    row = cn.evaluate_name(
        {"market": "sp500", "ticker": "X", "bind_row": _bind("X"), "screen_at": "2026-11-30"},
        decline_names={"X": {"verdict": "declining", "checks": {}}},
        sector_by_market={"sp500": {"X": {"sector_verdict": "headwind"}}},
        charts_dir=tmp_path,
        as_of=DAY0,
    )
    assert row["complete"] is True


def test_stale_screen_and_chart_are_gaps(tmp_path: Path) -> None:
    _write(tmp_path / "X.json", {"dates": ["2026-11-20"] * 40})
    row = cn.evaluate_name(
        {"market": "sp500", "ticker": "X", "bind_row": _bind("X"), "screen_at": "2026-11-10"},
        decline_names={"X": {"verdict": "clear", "checks": {}}},
        sector_by_market={"sp500": {"X": {"sector_verdict": "sound"}}},
        charts_dir=tmp_path,
        as_of=DAY0,
    )
    assert row["gaps"] == ["screen_row", "price_chart"]


def test_open_position_without_bind_row_is_in_scope(tmp_path: Path) -> None:
    world = World(tmp_path)
    _write(
        tmp_path / "book.json",
        {
            "episodes": [
                {
                    "column": "primary",
                    "status": "open",
                    "fill_session": "2026-11-20",
                    "market": "dax",
                    "ticker": "SAP.DE",
                }
            ],
            "events": [],
        },
    )
    payload = world.run(DAY0)
    row = next(r for r in payload["rows"] if r["key"] == "dax:SAP.DE")
    assert "bind_inventory_row" in row["gaps"]
    assert payload["today"]["scope"] == 10


def test_speed_day_over_day_and_same_day_rerun(tmp_path: Path) -> None:
    world = World(tmp_path, overlay_gaps=4)
    first = world.run(DAY0)
    assert first["today"]["complete"] == 5
    assert first["today"]["newly_complete"] is None
    assert first["speed"]["days_measured_7d"] == 0

    world.set_overlay_gaps(2)
    second = world.run(DAY0 + timedelta(days=1))
    assert second["today"]["newly_complete"] == ["sp500:L2", "sp500:L3"]
    assert second["today"]["dropped"] == []
    rerun = world.run(DAY0 + timedelta(days=1))
    assert rerun["today"]["newly_complete"] == ["sp500:L2", "sp500:L3"]
    assert len(rerun["history"]) == 2
    assert rerun["speed"]["newly_complete_7d"] == 2
    # Names first seen on the bootstrap day have no known entry date.
    assert rerun["speed"]["completions_with_known_entry_28d"] == 0

    world.set_overlay_gaps(3)
    third = world.run(DAY0 + timedelta(days=2))
    assert third["today"]["dropped"] == ["sp500:L2"]
    assert third["speed"]["net_7d"] == 1


def test_memo_delivery_counts_primary_in_window() -> None:
    book = {
        "events": [
            {"kind": "filled", "column": "primary", "fill_session": "2026-11-20"},
            {
                "kind": "memo_not_ready",
                "column": "primary",
                "fill_session": "2026-11-25",
                "market": "sp500",
                "ticker": "A",
            },
            {"kind": "memo_not_ready", "column": "buy_on_signal", "fill_session": "2026-11-25"},
            {"kind": "memo_not_ready", "column": "primary", "fill_session": "2026-10-01"},
        ]
    }
    memo = cn.memo_delivery(book, as_of=DAY0)
    assert memo["primary_fills"] == 1
    assert memo["memo_not_ready"] == 1
    assert memo["examples"] == ["sp500:A"]


def test_targets_rank_completeness_then_memo_then_differentiation(tmp_path: Path) -> None:
    world = World(tmp_path)
    payload = world.run(DAY0)
    kinds = [row["kind"] for row in payload["targets"]]
    assert kinds == sorted(kinds, key=lambda kind: cn._KIND_ORDER[kind])
    assert payload["targets"][0]["id"] == "research_overlay"
    assert all(row["stalled"] is False for row in payload["targets"])
    assert all("p1_tier" in row for row in payload["targets"])


def test_p1_tier_sorts_holdings_gap_before_larger_feeder_gap() -> None:
    day = DAY0
    history = [
        {
            "date": (day - timedelta(days=7)).isoformat(),
            "gap_counts": {"sector_verdict": 3, "price_chart": 40},
            "differentiation": {},
            "memo_not_ready": 0,
            "ingest_schedule_issues": 0,
        }
    ]
    today = {
        "sector_verdict": 3,
        "price_chart": 40,
        **{name: 0 for name in cn.INPUTS if name not in {"sector_verdict", "price_chart"}},
        **{name: 0 for name in cn.DIFFERENTIATION_FLAGS},
        "memo_delivery": 0,
        "ingest_schedule": 0,
    }
    tier = {
        "sector_verdict": cn.P1_TIER_HOLDING,
        "price_chart": cn.P1_TIER_FEEDER_REST,
        "memo_delivery": cn.P1_TIER_SIGNAL_DAY,
    }
    today["memo_delivery"] = 7
    today["memo_not_ready"] = 7
    history[0]["memo_not_ready"] = 7
    targets = cn._ranked_targets(today, history, as_of=day, gap_min_p1_tier=tier)
    stalled = [row for row in targets if row["stalled"]]
    assert stalled[0]["id"] == "sector_verdict"
    assert stalled[1]["id"] == "memo_delivery"
    assert stalled[2]["id"] == "price_chart"


def test_loop_waits_for_stall_then_drafts_one_task(tmp_path: Path) -> None:
    world = World(tmp_path)
    world.run(DAY0)
    assert world.loop(DAY0)["action"] == "none"

    day7 = DAY0 + timedelta(days=7)
    world.run(day7)
    result = world.loop(day7)
    assert result["action"] == "drafted"
    assert result["target_id"] == "research_overlay"
    task = json.loads(world.tasks.read_text())["tasks"][0]
    assert task["id"] == result["task_id"]
    assert task["status"] == "open"
    assert task["source"] == cn.TASK_SOURCE
    assert task["title"].endswith("(round 1)")
    assert cn.NO_RULE_CHANGE in task["acceptance_criteria"]
    assert "src/value_investor/library_decision_input_inventory.py" in task["allowed_paths"]
    assert task["evidence"]["examples"][:2] == ["sp500:L0", "sp500:L1"]

    # Second non-overlapping stalled target may draft while the first waits (slot 2).
    world.run(day7 + timedelta(days=1))
    follow = world.loop(day7 + timedelta(days=1))
    tasks = json.loads(world.tasks.read_text())["tasks"]
    active = cn.normalize_improvement_active(
        json.loads(world.store.read_text())["improvement"]["active"]
    )
    assert follow["action"] in {"waiting", "drafted"}
    assert len(active) >= 1
    assert len(tasks) >= 1


def test_improvement_targets_overlap_on_shared_paths() -> None:
    assert cn.improvement_targets_overlap("research_overlay", "fcf_basis")
    assert not cn.improvement_targets_overlap("research_overlay", "decline_verdict")


def test_drafts_second_non_overlapping_slot_while_first_active(tmp_path: Path) -> None:
    world = World(tmp_path)
    day = DAY0 + timedelta(days=7)
    world.run(day)
    payload = json.loads(world.store.read_text())
    payload["targets"] = [
        {
            "id": "research_overlay",
            "kind": "completeness",
            "stalled": True,
            "count": 10,
            "p1_tier": 2,
        },
        {
            "id": "decline_verdict",
            "kind": "completeness",
            "stalled": True,
            "count": 10,
            "p1_tier": 2,
        },
    ]
    payload["improvement"] = {
        "active": [
            {
                "target_id": "research_overlay",
                "task_id": "eng-20261201-01",
                "task_title": "Data pillar: raise complete names - research overlay not bound (round 1)",
                "round": 1,
                "count_at_draft": 10,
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
                    "status": "open",
                    "title": "Data pillar: raise complete names - research overlay not bound (round 1)",
                }
            ]
        },
    )
    result = world.loop(day)
    assert result["action"] == "drafted"
    assert result["target_id"] == "decline_verdict"
    store = json.loads(world.store.read_text())
    assert len(cn.normalize_improvement_active(store["improvement"]["active"])) == 2
    drafted_events = [ev for ev in result["actions"] if ev["action"] == "drafted"]
    assert len(drafted_events) == 1
    assert drafted_events[0]["slot"] == "decline_verdict"
    assert drafted_events[0]["target_id"] == "decline_verdict"


def test_overlap_blocks_second_slot_for_same_paths(tmp_path: Path) -> None:
    world = World(tmp_path)
    day = DAY0 + timedelta(days=7)
    world.run(day)
    payload = json.loads(world.store.read_text())
    payload["targets"] = [
        {
            "id": "research_overlay",
            "kind": "completeness",
            "stalled": True,
            "count": 10,
            "p1_tier": 2,
        },
        {
            "id": "fcf_basis",
            "kind": "completeness",
            "stalled": True,
            "count": 10,
            "p1_tier": 2,
        },
    ]
    payload["improvement"] = {
        "active": [
            {
                "target_id": "research_overlay",
                "task_id": "eng-20261201-01",
                "task_title": "Data pillar: raise complete names - research overlay not bound (round 1)",
                "round": 1,
                "count_at_draft": 10,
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
                    "status": "open",
                    "title": "Data pillar: raise complete names - research overlay not bound (round 1)",
                }
            ]
        },
    )
    result = world.loop(day)
    assert result["action"] == "waiting"
    assert (
        len(
            cn.normalize_improvement_active(
                json.loads(world.store.read_text())["improvement"]["active"]
            )
        )
        == 1
    )


def _sound_library_sector(world: World) -> None:
    sector_path = world.root / "sector.json"
    sector = json.loads(sector_path.read_text())
    for row in sector["names_by_market"]["sp500"].values():
        row["sector_verdict"] = "sound"
        row["sector_basis"] = "own_market"
        row.pop("earnings_fallback_used", None)
    _write(sector_path, sector)


def test_loop_retries_once_then_escalates(tmp_path: Path) -> None:
    world = World(tmp_path)
    _sound_library_sector(world)
    world.run(DAY0)
    day = DAY0 + timedelta(days=7)
    world.run(day)
    first = world.loop(day)
    world.set_task_status(first["task_id"], "merged")

    day += timedelta(days=1)
    world.run(day)
    follow = world.loop(day)
    active = cn.normalize_improvement_active(
        json.loads(world.store.read_text())["improvement"]["active"]
    )
    overlay_slots = [slot for slot in active if slot["target_id"] == "research_overlay"]
    assert overlay_slots and overlay_slots[0].get("closed_on")
    assert follow["action"] in {"waiting", "drafted"}

    day += timedelta(days=cn.MEASURE_DAYS)
    world.run(day)
    second = world.loop(day)
    assert second["action"] == "drafted"
    assert second["round"] == 2
    world.set_task_status(second["task_id"], "cancelled")

    world.run(day)
    world.loop(day)
    day += timedelta(days=cn.MEASURE_DAYS)
    world.run(day)
    third = world.loop(day)
    assert third["action"] == "escalated"

    payload = world.run(day)
    titles = [f["title"] for f in cn.ops_findings_from_complete_names(payload)]
    assert cn.ESCALATION_TITLE in titles
    escalated = payload["improvement"]["escalated"]
    assert set(escalated) == {"research_overlay"}

    # The loop moves on to the next stalled target rather than respraying overlay.
    day += timedelta(days=1)
    world.run(day)
    nxt = world.loop(day)
    assert nxt["action"] in {"drafted", "waiting"}
    if nxt["action"] == "drafted":
        assert nxt["target_id"] != "research_overlay"


def test_loop_records_improvement(tmp_path: Path) -> None:
    world = World(tmp_path, overlay_gaps=4)
    world.run(DAY0)
    day = DAY0 + timedelta(days=7)
    world.run(day)
    drafted = world.loop(day)
    world.set_task_status(drafted["task_id"], "merged")
    world.loop(day)

    world.set_overlay_gaps(0)
    day += timedelta(days=cn.MEASURE_DAYS)
    world.run(day)
    assert world.loop(day)["action"] == "improved"
    log = json.loads(world.store.read_text())["improvement"]["log"]
    improved_rows = [entry for entry in log if entry["event"] == "improved"]
    assert improved_rows
    assert improved_rows[-1]["count_after"] == 0
    assert improved_rows[-1]["fast_path"] is False


def test_loop_fast_path_improved_before_measure_window(tmp_path: Path) -> None:
    world = World(tmp_path, overlay_gaps=4)
    world.run(DAY0)
    day = DAY0 + timedelta(days=7)
    world.run(day)
    drafted = world.loop(day)
    world.set_task_status(drafted["task_id"], "merged")
    world.loop(day)

    world.set_overlay_gaps(0)
    measure = day + timedelta(days=1)
    world.run(measure)
    result = world.loop(measure)
    assert result["action"] == "improved"
    log = json.loads(world.store.read_text())["improvement"]["log"]
    improved_rows = [entry for entry in log if entry["event"] == "improved"]
    assert improved_rows[-1]["fast_path"] is True


def test_gap_closure_merge_appends_improvement_log(tmp_path: Path) -> None:
    world = World(tmp_path)
    payload = world.run(DAY0)
    payload["history"][-1]["by_market"] = {"sp500": {"scope": 6, "complete": 2}}
    _write(world.store, payload)
    logged = cn.record_ingest_gap_closure_merge_log(
        {
            "id": "eng-20261220-99",
            "source": "ingest_gap_closure",
            "evidence": {"ticker": "L0", "market_id": "sp500"},
        },
        store_path=world.store,
        as_of=DAY0,
    )
    assert logged["logged"] is True
    entry = json.loads(world.store.read_text())["improvement"]["log"][-1]
    assert entry["event"] == "gap_closure_merge"
    assert entry["key"] == "sp500:L0"
    assert "gaps_before" in entry and "gaps_after" in entry


def test_escalation_clears_when_target_improves_and_by_owner(tmp_path: Path) -> None:
    world = World(tmp_path)
    world.run(DAY0)
    payload = json.loads(world.store.read_text())
    payload["improvement"] = {"escalated": {"research_overlay": {"count": 40, "rounds": 2}}}
    _write(world.store, payload)
    assert world.loop(DAY0)["action"] == "cleared_escalation"

    payload = json.loads(world.store.read_text())
    payload["improvement"]["escalated"] = {"sector_verdict": {"count": 1, "rounds": 2}}
    _write(world.store, payload)
    assert cn.clear_escalation("sector_verdict", store_path=world.store) is True
    assert cn.clear_escalation("sector_verdict", store_path=world.store) is False


def test_regression_finding(tmp_path: Path) -> None:
    world = World(tmp_path, overlay_gaps=0)
    world.run(DAY0)
    world.set_overlay_gaps(6)
    payload = world.run(DAY0 + timedelta(days=7))
    findings = cn.ops_findings_from_complete_names(payload)
    assert [f["title"] for f in findings][:2] == [cn.FINDING_TITLE, cn.REGRESSION_TITLE]
    assert all(f["auto_fixable"] is False for f in findings)


def test_every_target_has_paths_and_lever() -> None:
    for target_id, spec in cn.TARGETS.items():
        assert spec["kind"] in cn._KIND_ORDER, target_id
        assert spec["paths"] and spec["lever"], target_id
    assert set(cn.INPUTS) <= set(cn.TARGETS)
    assert set(cn.DIFFERENTIATION_FLAGS) <= set(cn.TARGETS)


@pytest.mark.parametrize(
    ("fn_name", "needle"),
    [
        ("collect_ops_findings", "check_complete_names"),
        ("collect_ops_findings", "check_complete_names_stalled_trace"),
        ("run_ops_monitor", "draft_complete_names_improvement_task"),
    ],
)
def test_ops_monitor_wiring(fn_name: str, needle: str) -> None:
    from value_investor import ops_monitor

    assert needle in inspect.getsource(getattr(ops_monitor, fn_name))


def test_check_runs_after_its_input_checks() -> None:
    from value_investor.ops_monitor import collect_ops_findings

    source = inspect.getsource(collect_ops_findings)
    position = source.index("check_complete_names")
    for upstream in (
        "check_decision_input_inventory",
        "check_library_decision_input_inventory",
        "check_catalogue_decision_input_inventory",
        "check_operating_decline_gate",
        "check_sector_headwind_gate",
        "check_strategy_book_observe",
    ):
        assert source.index(upstream) < position, upstream
    pins_pos = source.index("check_complete_names_p1_ingest_pins")
    assert position < pins_pos
    assert pins_pos < source.index("check_complete_names_stalled_trace")


def _run(
    created: str,
    *,
    event: str = "workflow_dispatch",
    conclusion: str = "success",
    minutes: int = 30,
) -> dict:
    start = datetime.fromisoformat(created)
    return {
        "created_at": created,
        "run_started_at": created,
        "updated_at": (start + timedelta(minutes=minutes)).isoformat(),
        "status": "completed",
        "conclusion": conclusion,
        "event": event,
    }


def _schedule_runs(day: date, *, lost: int) -> dict:
    stamp = f"{day.isoformat()}T"
    runs = [_run(stamp + "07:20:00+00:00", event="schedule", minutes=60)]
    runs += [
        _run(stamp + "09:00:00+00:00", event="schedule", conclusion="cancelled")
        for _ in range(lost)
    ]
    return {"library-ingest-sprint.yml": runs, "_errors": {}}


def test_last_cron_slot_and_lateness() -> None:
    crons = ["15 7 * * 1-6", "15 13 * * *"]
    monday = datetime(2026, 12, 7, 12, 30, tzinfo=UTC)
    assert cn._last_cron_slot(crons, monday) == datetime(2026, 12, 7, 7, 15, tzinfo=UTC)
    sunday_morning = datetime(2026, 12, 6, 8, 0, tzinfo=UTC)
    assert cn._last_cron_slot(crons, sunday_morning) == datetime(2026, 12, 5, 13, 15, tzinfo=UTC)


def test_workflow_crons_reads_schedule(tmp_path: Path) -> None:
    (tmp_path / "x.yml").write_text(
        "on:\n  schedule:\n    - cron: \"15 7 * * 1-6\"\n    - cron: '0 22 * * *'\n",
        encoding="utf-8",
    )
    assert cn.workflow_crons("x.yml", workflows_dir=tmp_path) == ["15 7 * * 1-6", "0 22 * * *"]


def test_tracking_splits_fresh_and_repair_completes() -> None:
    scope = {"ftse350:A.L", "sp500:B"}
    day1 = date(2026, 12, 1)
    day2 = day1 + timedelta(days=1)
    day3 = day2 + timedelta(days=1)
    state = cn._update_tracking({}, as_of=day1, scope_keys=scope, complete_keys=scope)
    assert state["today_delta"]["fresh_complete"] == []
    state = cn._update_tracking(state, as_of=day2, scope_keys=scope, complete_keys={"ftse350:A.L"})
    assert state["today_delta"]["dropped"] == ["sp500:B"]
    assert state["today_delta"]["fresh_complete"] == []
    state = cn._update_tracking(state, as_of=day3, scope_keys=scope, complete_keys=scope)
    assert state["today_delta"]["fresh_complete"] == []
    assert state["today_delta"]["repair_complete"] == ["sp500:B"]
    assert state["today_delta"]["newly_complete"] == ["sp500:B"]


def test_build_runner_hours_per_complete_name_fresh_and_repair() -> None:
    schedule = {
        "available": True,
        "runner_hours_7d": 100.0,
        "by_workflow": {
            "ingest-loop.yml": {"runner_hours": 40.0},
            cn.ARCHIVE_INGEST_WORKFLOW: {"runner_hours": 10.0},
        },
    }
    speed = {
        "days_measured_7d": 7,
        "fresh_complete_7d": 10,
        "repair_complete_7d": 2,
        "newly_complete_7d": 12,
    }
    out = cn.build_runner_hours_per_complete_name(
        schedule, speed, [{"date": "2025-01-01"}], as_of=date(2026, 12, 20)
    )
    assert out["runner_hours_7d_in_scope_ingest"] == 90.0
    assert out["runner_hours_per_fresh_complete_7d"] == 9.0
    assert out["runner_hours_per_repair_complete_7d"] is None
    assert out["by_workflow"]["ingest-loop.yml"]["runner_hours_share_7d"] == 0.4


def test_runner_hours_finding_emitted_observe_only(tmp_path: Path) -> None:
    world = World(tmp_path, overlay_gaps=0)
    payload = world.run(DAY0, workflow_runs=_schedule_runs(DAY0, lost=0))
    findings = cn.ops_findings_from_complete_names(payload)
    titles = [f["title"] for f in findings]
    assert cn.RUNNER_HOURS_PER_COMPLETE_NAME_TITLE in titles
    assert cn.RUNNER_HOURS_FRESH_EFFICIENCY_TREND_TITLE in titles
    row = next(f for f in findings if f["title"] == cn.RUNNER_HOURS_PER_COMPLETE_NAME_TITLE)
    assert row["auto_fixable"] is False
    trend = next(f for f in findings if f["title"] == cn.RUNNER_HOURS_FRESH_EFFICIENCY_TREND_TITLE)
    assert trend["auto_fixable"] is False
    assert payload["runner_hours_per_complete_name"]["available"] is True


def test_ingest_schedule_stats_excludes_superseded_cancelled_schedule() -> None:
    now = datetime(2026, 12, 30, 12, tzinfo=UTC)
    runs = {
        "library-ingest-sprint.yml": [
            _run(
                "2026-12-28T23:30:48+00:00",
                event="schedule",
                conclusion="cancelled",
                minutes=0,
            ),
            _run("2026-12-29T00:47:59+00:00", event="schedule", minutes=90),
        ],
        "_errors": {},
    }
    stats = cn.ingest_schedule_stats(
        runs,
        crons_by_workflow={"library-ingest-sprint.yml": ["30 23 * * *"]},
        now=now,
    )
    row = stats["by_workflow"]["library-ingest-sprint.yml"]
    assert row["lost"] == 0
    assert row["superseded_cancellations"] == 1


def test_ingest_schedule_stats_excludes_archive_preempt_cancel_with_success() -> None:
    now = datetime(2026, 12, 30, 12, tzinfo=UTC)
    runs = {
        "universe-filing-archive-pack.yml": [
            _run(
                "2026-12-27T10:35:18+00:00",
                event="workflow_dispatch",
                conclusion="cancelled",
                minutes=0,
            ),
            _run(
                "2026-12-27T10:37:44+00:00",
                event="workflow_dispatch",
                minutes=20,
            ),
        ],
        "_errors": {},
    }
    stats = cn.ingest_schedule_stats(
        runs,
        crons_by_workflow={"universe-filing-archive-pack.yml": ["0 22 * * *"]},
        now=now,
    )
    row = stats["by_workflow"]["universe-filing-archive-pack.yml"]
    assert row["lost"] == 0
    assert row["superseded_cancellations"] == 1


def test_ingest_schedule_stats_excludes_coalesce_cancelled_dispatch() -> None:
    now = datetime(2026, 12, 9, 12, tzinfo=UTC)
    runs = {
        "ingest-loop.yml": [
            _run("2026-12-08T07:20:00+00:00", event="schedule", minutes=90),
            _run(
                "2026-12-08T08:00:00+00:00",
                event="workflow_dispatch",
                conclusion="cancelled",
                minutes=0,
            ),
            _run("2026-12-08T12:00:00+00:00", event="workflow_dispatch", minutes=30),
        ],
        "_errors": {},
    }
    stats = cn.ingest_schedule_stats(
        runs,
        crons_by_workflow={"ingest-loop.yml": ["5 7 * * 1-5"]},
        now=now,
    )
    row = stats["by_workflow"]["ingest-loop.yml"]
    assert row["lost"] == 0
    assert row["superseded_cancellations"] == 1
    assert stats["issues_7d"] == 0


def test_ingest_schedule_stats_counts_hours_lost_and_late() -> None:
    now = datetime(2026, 12, 9, 12, tzinfo=UTC)
    runs = {
        "library-ingest-sprint.yml": [
            _run("2026-12-08T07:20:00+00:00", event="schedule", minutes=90),
            _run("2026-12-08T12:00:00+00:00", event="schedule", minutes=30),
            _run(
                "2026-12-08T13:00:00+00:00",
                event="schedule",
                conclusion="failure",
                minutes=6,
            ),
            _run("2026-11-20T07:20:00+00:00", event="schedule"),
        ],
        "_errors": {},
    }
    stats = cn.ingest_schedule_stats(
        runs,
        crons_by_workflow={"library-ingest-sprint.yml": ["15 7 * * 1-6"]},
        now=now,
    )
    row = stats["by_workflow"]["library-ingest-sprint.yml"]
    assert row["runs"] == 3
    assert row["runner_hours"] == 2.1
    assert row["lost"] == 1
    assert row["late_scheduled_starts"] == 2
    assert stats["issues_7d"] == 3
    assert cn.ingest_schedule_stats(None, crons_by_workflow={}, now=now)["available"] is False


def test_schedule_target_loop_waits_when_unmeasured_then_improves(tmp_path: Path) -> None:
    world = World(tmp_path, overlay_gaps=0)
    world.run(DAY0, workflow_runs=_schedule_runs(DAY0, lost=4))
    day = DAY0 + timedelta(days=7)
    payload = world.run(day, workflow_runs=_schedule_runs(day, lost=4))
    assert payload["targets"][0]["id"] == "ingest_schedule"
    drafted = world.loop(day)
    assert drafted["target_id"] == "ingest_schedule"
    task = json.loads(world.tasks.read_text())["tasks"][0]
    assert ".github/workflows/library-ingest-sprint.yml" in task["allowed_paths"]
    assert task["evidence"]["by_market"] == {"library-ingest-sprint.yml": 4}
    assert "on 4 runs" in task["summary"]
    world.set_task_status(drafted["task_id"], "merged")
    world.loop(day)

    day += timedelta(days=cn.MEASURE_DAYS)
    world.run(day)
    waiting = [
        event
        for event in world.loop(day).get("actions", [])
        if event.get("reason") == "target not measured today"
    ]
    assert waiting

    world.run(day, workflow_runs=_schedule_runs(day, lost=1))
    assert world.loop(day)["action"] == "improved"


def _pack_run(run_id: str, day: date, tickers: list[str]) -> dict:
    return {
        "run_id": run_id,
        "generated_at": f"{day.isoformat()}T23:00:00+00:00",
        "outcome": "apply_complete",
        "dry_run": False,
        "units_completed": 1,
        "objects_written": len(tickers),
        "unit_results": [
            {"unit_id": "2026-W49:aex", "status": "completed", "tickers": tickers},
            {"unit_id": "2026-W49:dax", "status": "skipped_no_tickers"},
        ],
    }


@pytest.mark.parametrize(
    ("second", "retained"),
    [(["ABN.AS", "ADYEN.AS"], False), (["ASML.AS", "INGA.AS"], True)],
)
def test_cold_store_retention(tmp_path: Path, second: list[str], retained: bool) -> None:
    world = World(tmp_path)
    _write(tmp_path / "archive_miss.json", {"summary": {"miss_rate": 0.28}})
    _write(tmp_path / "archive_run.json", _pack_run("r1", DAY0, ["ABN.AS", "ADYEN.AS"]))
    first = world.run(DAY0)
    assert first["cold_store"]["retained"] is None
    assert first["cold_store"]["distinct_pairs_seen"] == 2

    # The same run seen again is not double counted.
    assert world.run(DAY0)["cold_store"]["apply_runs_28d"] == 1

    _write(tmp_path / "archive_run.json", _pack_run("r2", DAY0 + timedelta(days=1), second))
    payload = world.run(DAY0 + timedelta(days=1))
    assert payload["cold_store"]["retained"] is retained
    titles = [f["title"] for f in cn.ops_findings_from_complete_names(payload)]
    assert (cn.COLD_STORE_TITLE in titles) is (not retained)
    assert (
        "packs retained: " + ("yes" if retained else "no")
        in (cn.ops_findings_from_complete_names(payload)[0]["summary"])
    )


def test_cold_store_persistence_failure_warns(tmp_path: Path) -> None:
    world = World(tmp_path)
    _write(
        tmp_path / "archive_persistence.json",
        {
            "backend": "s3",
            "restore": {"ok": True, "configured": True, "files": 12},
            "persist": {"ok": False, "configured": True, "error": "AccessDenied", "files": 0},
        },
    )
    payload = world.run(DAY0)
    assert payload["cold_store"]["persistence"]["ok"] is False
    findings = cn.ops_findings_from_complete_names(payload)
    warn = next(f for f in findings if f["title"] == cn.COLD_STORE_TITLE)
    assert "AccessDenied" in warn["summary"]
    assert "S3 failed (AccessDenied)" in findings[0]["summary"]

    _write(
        tmp_path / "archive_persistence.json",
        {
            "restore": {"ok": True, "configured": True, "files": 12},
            "persist": {"ok": True, "configured": True, "files": 30},
        },
    )
    payload = world.run(DAY0)
    findings = cn.ops_findings_from_complete_names(payload)
    assert cn.COLD_STORE_TITLE not in [f["title"] for f in findings]
    assert "S3 ok (12 indexes restored, 30 files uploaded)" in findings[0]["summary"]


def test_store_is_committed_by_ops_monitor() -> None:
    script = Path("scripts/gha_commit_ops_monitor.sh").read_text(encoding="utf-8")
    assert "docs/data/complete_names.json" in script


def test_check_complete_names_returns_findings(tmp_path: Path, monkeypatch) -> None:
    from value_investor import ops_monitor

    world = World(tmp_path)
    original = cn.run_complete_names

    def fake(**kwargs):
        return original(
            store_path=kwargs["store_path"],
            ftse_inventory_path=tmp_path / "ftse.json",
            library_inventory_path=tmp_path / "lib.json",
            decline_path=tmp_path / "decline.json",
            sector_path=tmp_path / "sector.json",
            strategy_book_path=tmp_path / "book.json",
            charts_dir=world.charts,
            as_of=DAY0,
            persist=kwargs.get("persist", True),
        )

    monkeypatch.setattr(cn, "run_complete_names", fake)
    monkeypatch.setattr(cn, "fetch_ingest_workflow_runs", lambda **_: None)
    rows = ops_monitor.check_complete_names(store_path=world.store)
    assert rows[0].title == cn.FINDING_TITLE
    assert rows[0].auto_fixable is False
    titles = [r.title for r in rows]
    assert cn.RUNNER_HOURS_PER_COMPLETE_NAME_TITLE in titles
    assert world.store.exists()


def test_same_day_rerun_preserves_history_speed_counts(tmp_path: Path) -> None:
    world = World(tmp_path, overlay_gaps=0)
    day = DAY0 + timedelta(days=1)
    world.run(DAY0)
    first = world.run(day)
    hist = {row["date"]: row for row in first["history"]}
    second = world.run(day)
    hist2 = {row["date"]: row for row in second["history"]}
    assert hist2[day.isoformat()]["newly_complete"] == hist[day.isoformat()]["newly_complete"]


def test_legacy_history_counts_all_newly_as_fresh() -> None:
    history = [
        {"date": f"2026-12-{d:02d}", "newly_complete": 2, "dropped": 0} for d in range(14, 21)
    ]
    speed = cn._speed(history, [], as_of=date(2026, 12, 20))
    assert speed["newly_complete_7d"] == 14
    assert speed["fresh_complete_7d"] == 14
    assert speed["repair_complete_7d"] == 0


def test_fresh_efficiency_28d_baseline_and_trend_warn() -> None:
    history = []
    for offset in range(28):
        day = date(2026, 12, 1) + timedelta(days=offset)
        history.append(
            {
                "date": day.isoformat(),
                "fresh_complete": 2,
                "repair_complete": 0,
                "runner_hours_per_fresh_complete_7d": 6.0,
            }
        )
    schedule = {
        "available": True,
        "runner_hours_7d": 200.0,
        "runner_hours_28d": 800.0,
        "by_workflow": {
            "ingest-loop.yml": {"runner_hours": 200.0, "runner_hours_28d": 800.0},
        },
    }
    speed = {
        "days_measured_7d": 7,
        "fresh_complete_7d": 10,
        "repair_complete_7d": 0,
        "newly_complete_7d": 10,
    }
    out = cn.build_runner_hours_per_complete_name(
        schedule, speed, history, as_of=date(2026, 12, 28)
    )
    assert out["fresh_complete_28d"] == 56
    assert out["runner_hours_per_fresh_complete_28d"] == round(800.0 / 56, 1)
    assert out["runner_hours_per_fresh_complete_7d"] == 20.0
    assert out["trend_vs_28d_baseline"] == "worsening"
    assert out["regression_vs_28d_baseline"] is True
    trend = cn.runner_hours_fresh_efficiency_trend_finding(
        {**out, "fresh_efficiency_regression_streak": 3, "sustained_regression": True}
    )
    assert trend["title"] == cn.RUNNER_HOURS_FRESH_EFFICIENCY_TREND_TITLE
    assert trend["severity"] == "warn"
    assert trend["auto_fixable"] is False


def test_sustained_regression_marks_ingest_schedule_stalled() -> None:
    today = {name: 0 for name in cn.INPUTS}
    today.update({name: 0 for name in cn.DIFFERENTIATION_FLAGS})
    today["memo_delivery"] = 0
    today["ingest_schedule"] = 1
    efficiency = {"sustained_regression": True}
    targets = cn._ranked_targets(today, [], as_of=date(2026, 12, 20), efficiency=efficiency)
    ingest = next(row for row in targets if row["id"] == "ingest_schedule")
    assert ingest["stalled"] is True
    assert ingest["count"] >= cn.MIN_TARGET_COUNT


def test_regression_streak_resets() -> None:
    tracking: dict = {
        "fresh_efficiency_regression_streak": 2,
        "fresh_efficiency_regression_last_day": "2026-12-27",
    }
    assert (
        cn._update_fresh_efficiency_regression_streak(
            tracking, as_of=date(2026, 12, 28), regression_today=False
        )
        == 0
    )
    assert tracking["fresh_efficiency_regression_streak"] == 0
