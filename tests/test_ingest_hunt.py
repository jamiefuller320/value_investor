"""Hunt-commit-hunt slices, priority order, and unchanged ceilings."""

from __future__ import annotations

import json
from pathlib import Path

from value_investor.ingest_hunt import (
    MAINTENANCE_SLOT_SECONDS,
    SPARE_WAIT_SECONDS,
    SPRINT_RUNTIME_CEILING_SECONDS,
    SPRINT_TARGET_CEILING,
    _fetch_one_sprint,
    advance_maintenance,
    advance_sprint,
    build_priority_names,
    continue_after_head_slot,
    filing_coverage_needs_fetch,
    finish_maintenance_hunt,
    maintenance_slice,
    plan_sprint_from_disk,
    spare_budget_when_head_released,
    sprint_slice,
)
from value_investor.library_ingest_cascade import DEFAULT_SPARE_WAIT_SECONDS
from value_investor.library_ingest_dispatch import FTSE_MAINTENANCE_MAX_RUNTIME_SECONDS
from value_investor.library_ingest_scheduler import (
    FULL_STREAM_RUNTIME,
    FULL_STREAM_TARGETS,
    load_buy_tier_cursor,
)
from value_investor.library_maintenance_capacity import load_maintenance_capacity


def test_ceilings_match_the_existing_budgets():
    assert SPRINT_TARGET_CEILING == FULL_STREAM_TARGETS == 24
    assert SPRINT_RUNTIME_CEILING_SECONDS == FULL_STREAM_RUNTIME == 4200.0
    assert MAINTENANCE_SLOT_SECONDS == FTSE_MAINTENANCE_MAX_RUNTIME_SECONDS == 7200.0
    assert SPARE_WAIT_SECONDS == DEFAULT_SPARE_WAIT_SECONDS == 2400.0


def test_released_head_gives_smallcap_the_existing_full_slot():
    targets, runtime, mode = spare_budget_when_head_released(45, stream=2)
    assert (targets, runtime, mode) == (24, 2100.0, "full")


def test_released_head_does_not_raise_the_cap_for_a_short_book():
    targets, runtime, mode = spare_budget_when_head_released(3, stream=1)
    assert targets == 3
    assert runtime == 3 * 87.5
    assert mode == "full"
    assert runtime < 2100.0


def test_workflow_ceilings_and_timeouts_match_the_slot_clocks():
    sprint_1 = Path(".github/workflows/library-ingest-sprint.yml").read_text(encoding="utf-8")
    sprint_2 = Path(".github/workflows/library-ingest-sprint-2.yml").read_text(encoding="utf-8")
    maintenance = Path(".github/workflows/library-ingest-maintenance.yml").read_text(
        encoding="utf-8"
    )
    euro = Path(".github/workflows/euro-ingest-loop.yml").read_text(encoding="utf-8")
    assert "timeout-minutes: 220" in sprint_1
    assert "timeout-minutes: 220" in sprint_2
    assert "timeout-minutes: 240" in maintenance
    assert "timeout-minutes: 150" in euro
    assert 'MAX_WAIT_SECONDS: "2400"' in sprint_1
    assert 'MAX_WAIT_SECONDS: "2400"' in sprint_2
    assert 'MAX_WAIT_SECONDS: "2400"' in maintenance
    assert 'RUNTIME="4200"' in sprint_1
    assert 'RUNTIME="4200"' in sprint_2
    assert 'RUNTIME="7200"' in maintenance
    assert 'RUNTIME="5400"' in euro
    assert "--job-seconds 13200" in sprint_1
    assert "--job-seconds 13200" in sprint_2
    assert "library-ingest-sprint-3" not in sprint_1
    assert "library-ingest-sprint-3" not in sprint_2
    assert "--explore" in sprint_1
    assert "--explore" not in sprint_2
    assert "--catalogue screen" in sprint_1
    assert "--catalogue handoff" in sprint_2
    assert "Screen catalogue names" in sprint_1
    screen_at = sprint_1.index("name: Screen catalogue names")
    screen_block = sprint_1[screen_at : screen_at + 500]
    assert "catalogue_explore" not in screen_block
    assert "steps.wait_head.outputs.idle == 'true'" in screen_block
    assert "Ingest catalogue handoffs" in sprint_2
    assert "catalogue-handoff" not in sprint_1
    assert "catalogue-explore" not in sprint_2
    assert "--catalogue" not in maintenance
    assert "Screen catalogue names" not in maintenance
    assert not Path(".github/workflows/library-ingest-sprint-3.yml").exists()
    assert "ingest_hunt_commit.sh" in maintenance
    assert "Empty spare backlog — slot still runs so catalogue screens can walk names" in sprint_1
    assert (
        "Empty spare backlog — slot still runs so the catalogue handoff queue can be ingested"
        in sprint_2
    )
    assert "No parallel sprint markets with filing gaps" not in sprint_1
    assert "No parallel sprint 2 markets with filing gaps" not in sprint_2
    assert "should_run', 'false'" not in sprint_1
    assert "should_run', 'false'" not in sprint_2


def test_priority_is_open_strategy_names_then_holdings():
    names = build_priority_names(
        holdings=["GSK.L", "BARC.L"],
        episodes=[
            {
                "ticker": "AAPL",
                "market": "sp500",
                "status": "open",
                "fill_session": "2026-01-01",
                "exit_session": None,
            },
            {
                "ticker": "BARC.L",
                "market": "ftse350",
                "status": "open",
                "fill_session": "2026-01-01",
            },
            {
                "ticker": "OLD.L",
                "market": "ftse350",
                "status": "closed",
                "fill_session": "2026-01-01",
                "exit_session": "2026-02-01",
            },
            {
                "ticker": "WAIT.L",
                "market": "ftse350",
                "status": "open",
                "fill_session": None,
            },
        ],
    )
    assert [item["ticker"] for item in names] == ["AAPL", "BARC.L", "GSK.L"]
    assert [item["source"] for item in names] == ["strategy_open", "strategy_open", "holding"]
    assert names[0]["market"] == "sp500"
    assert names[1]["market"] == "ftse350"
    assert names[2]["market"] == "ftse350"


def test_fresh_coverage_is_not_fetched():
    assert (
        filing_coverage_needs_fetch(
            {"filings_total": 4, "filings_with_body": 4, "indexed_without_body": 0}
        )
        is False
    )
    assert (
        filing_coverage_needs_fetch(
            {"filings_total": 4, "filings_with_body": 2, "indexed_without_body": 2}
        )
        is True
    )
    assert filing_coverage_needs_fetch({"filings_total": 0, "filings_with_body": 0}) is True


def test_maintenance_visits_gapped_holdings_before_the_sample():
    calls: list[str] = []

    def needs_fetch(name: dict) -> bool:
        return name["ticker"] in {"HIK.L", "AAPL"}

    def runner(item: dict, exclude: set[str]) -> dict:
        del exclude
        calls.append(str(item["source"]))
        if item["source"] == "sample":
            return {"targets": 1, "ticker": "SAM.L", "seconds": 2.0, "market": item["market"]}
        return {
            "targets": 1,
            "ticker": item["ticker"],
            "seconds": 3.0,
            "market": item["market"],
        }

    priority = [
        {"ticker": "BARC.L", "market": "ftse350", "source": "holding"},
        {"ticker": "HIK.L", "market": "ftse350", "source": "holding"},
        {"ticker": "AAPL", "market": "sp500", "source": "strategy_open"},
    ]
    state: dict = {}
    first = advance_maintenance(
        state,
        priority=priority,
        needs_fetch=needs_fetch,
        sample_markets=["aex"],
        runner=runner,
    )
    second = advance_maintenance(
        state,
        priority=[],
        needs_fetch=lambda name: False,
        sample_markets=[],
        runner=runner,
    )
    third = advance_maintenance(
        state,
        priority=[],
        needs_fetch=lambda name: False,
        sample_markets=[],
        runner=runner,
    )
    assert first["ticker"] == "HIK.L"
    assert first["source"] == "holding"
    assert second["ticker"] == "AAPL"
    assert second["source"] == "strategy_open"
    assert third["source"] == "sample"
    assert third["ticker"] == "SAM.L"
    assert calls == ["holding", "strategy_open", "sample"]
    assert state["priority_considered"] == 3
    assert state["priority_fresh"] == 1


def test_sprint_stops_at_the_name_ceiling_without_exploring():
    state: dict = {
        "planned": True,
        "plan": {"action": "run", "max_targets": 1, "max_runtime_seconds": 2100},
    }
    calls = {"n": 0}

    def runner(exclude: set[str]) -> dict:
        del exclude
        calls["n"] += 1
        return {"targets": 1, "ticker": f"N{calls['n']}", "seconds": 1, "market": "ftse_smallcap"}

    first = advance_sprint(
        state,
        stream=2,
        ceiling=1,
        runtime_ceiling=2100,
        runner=runner,
        explore_when_empty=True,
    )
    second = advance_sprint(
        state,
        stream=2,
        ceiling=1,
        runtime_ceiling=2100,
        runner=runner,
        explore_when_empty=True,
    )
    assert first["action"] == "ran"
    assert first["targets_ceiling"] == 1
    assert second["action"] == "idle"
    assert second["reason"] == "ceiling"
    assert second["explore"] is False
    assert calls["n"] == 1


def test_sprint_explores_only_when_the_seated_backlog_is_idle():
    def planner_empty() -> dict:
        return {
            "action": "skip",
            "code": "no_gaps",
            "markets": [],
            "max_targets": 24,
            "max_runtime_seconds": 2100.0,
        }

    idle = sprint_slice(
        {},
        library_root=Path("."),
        policy_path=Path("policy.json"),
        stream=2,
        markets=None,
        max_targets=24,
        max_runtime_seconds=2100.0,
        max_bodies=20,
        head_idle=True,
        deadline_epoch=None,
        planner=planner_empty,
        fetch_one=lambda *_args: {"targets": 1, "ticker": "SHOULD_NOT_RUN"},
    )
    assert idle["action"] == "idle"
    assert idle["explore"] is True
    assert idle["targets_ceiling"] == 24
    assert idle["runtime_ceiling_seconds"] == 2100.0

    stream_1 = sprint_slice(
        {},
        library_root=Path("."),
        policy_path=Path("policy.json"),
        stream=1,
        markets=None,
        max_targets=24,
        max_runtime_seconds=2100.0,
        max_bodies=20,
        head_idle=True,
        deadline_epoch=None,
        planner=planner_empty,
    )
    assert stream_1["action"] == "idle"
    assert stream_1["explore"] is True
    assert stream_1["reason"] == "no_gaps"


def test_a_spent_clock_does_not_start_the_catalogue():
    state = {
        "planned": True,
        "plan": {
            "action": "run",
            "max_targets": 24,
            "max_runtime_seconds": 2100.0,
            "markets": ["ftse_smallcap"],
        },
    }
    payload = advance_sprint(
        state,
        stream=2,
        ceiling=24,
        runtime_ceiling=2100.0,
        runner=lambda _exclude: {"targets": 1, "ticker": "LATE"},
        deadline_epoch=1.0,
        explore_when_empty=True,
    )
    assert payload["reason"] == "budget_spent"
    assert payload["explore"] is False


def test_finish_records_the_sample_and_leaves_matrix_off(tmp_path: Path):
    state = {
        "results": [
            {"source": "holding", "market": "ftse350", "ticker": "BARC.L", "seconds": 4},
            {"source": "sample", "market": "aex", "ticker": "ASML.AS", "seconds": 9},
        ],
        "sample": ["aex", "bel20"],
        "errors": [],
    }
    outcome = finish_maintenance_hunt(state, library_root=tmp_path)
    assert outcome["matrix_parallel_enabled"] is False
    assert outcome["last_head"] == "aex"
    capacity = load_maintenance_capacity(tmp_path)
    assert capacity["matrix_parallel"]["enabled"] is False
    cursor = (tmp_path / "maintenance_slot_cursor.json").read_text(encoding="utf-8")
    assert "aex" in cursor


def test_finish_does_not_move_the_cursor_when_only_priority_ran(tmp_path: Path):
    state = {
        "results": [
            {"source": "holding", "market": "ftse350", "ticker": "BARC.L", "seconds": 4},
        ],
        "sample": ["aex"],
        "errors": [],
    }
    outcome = finish_maintenance_hunt(state, library_root=tmp_path)
    assert outcome["cursor_written"] is False
    assert not (tmp_path / "maintenance_slot_cursor.json").exists()
    assert load_maintenance_capacity(tmp_path)["matrix_parallel"]["enabled"] is False


def test_sprint_moves_on_when_nothing_improves_then_takes_the_next_book():
    state: dict = {
        "planned": True,
        "plan": {
            "action": "run",
            "max_targets": 24,
            "max_runtime_seconds": 2100,
            "markets": ["euro_depth", "sp500"],
        },
        "yielded_markets": [],
    }

    def runner(exclude: set[str]) -> dict:
        del exclude
        yielded = set(state.get("yielded_markets") or [])
        if "euro_depth" not in yielded:
            return {
                "targets": 1,
                "ticker": "EVN.VI",
                "market": "euro_depth",
                "improved": 0,
                "seconds": 2,
                "runtime_cutoff": False,
            }
        return {
            "targets": 1,
            "ticker": "RL",
            "market": "sp500",
            "improved": 1,
            "seconds": 2,
            "runtime_cutoff": False,
        }

    first = advance_sprint(
        state,
        stream=1,
        ceiling=24,
        runtime_ceiling=2100,
        runner=runner,
        explore_when_empty=True,
    )
    second = advance_sprint(
        state,
        stream=1,
        ceiling=24,
        runtime_ceiling=2100,
        runner=runner,
        explore_when_empty=True,
    )
    assert first["action"] == "ran"
    assert first["ticker"] == "EVN.VI"
    assert first["move_on"] == "nothing_improves"
    assert state["yielded_markets"] == ["euro_depth"]
    assert second["ticker"] == "RL"
    assert second["move_on"] is None
    assert second["explore"] is False


def test_sprint_cutoff_does_not_yield_the_book():
    state: dict = {"yielded_markets": []}

    def runner(exclude: set[str]) -> dict:
        del exclude
        return {
            "targets": 1,
            "ticker": "EVN.VI",
            "market": "euro_depth",
            "improved": 1,
            "runtime_cutoff": True,
            "seconds": 40,
        }

    payload = advance_sprint(
        state,
        stream=1,
        ceiling=24,
        runtime_ceiling=2100,
        runner=runner,
    )
    assert payload["action"] == "ran"
    assert payload["move_on"] is None
    assert state["yielded_markets"] == []


def test_sample_moves_on_when_nothing_improves():
    calls: list[str] = []

    def runner(item: dict, exclude: set[str]) -> dict:
        del exclude
        calls.append(str(item["market"]))
        if item["market"] == "euro_depth":
            return {
                "targets": 1,
                "ticker": "EVN.VI",
                "market": "euro_depth",
                "improved": 0,
                "seconds": 2,
            }
        return {
            "targets": 1,
            "ticker": "RL",
            "market": "sp500",
            "improved": 1,
            "seconds": 2,
        }

    state: dict = {}
    first = advance_maintenance(
        state,
        priority=[],
        needs_fetch=lambda name: False,
        sample_markets=["euro_depth", "sp500"],
        runner=runner,
    )
    second = advance_maintenance(
        state,
        priority=[],
        needs_fetch=lambda name: False,
        sample_markets=[],
        runner=runner,
    )
    assert first["ticker"] == "EVN.VI"
    assert first["move_on"] == "nothing_improves"
    assert second["ticker"] == "RL"
    assert calls == ["euro_depth", "sp500"]


def _buy_tier_library(root: Path) -> None:
    payload = {
        "schema_version": 1,
        "cursor_epoch": 2,
        "handoffs": [
            {"t212_ticker": "HOLD_US_EQ", "signal": "hold", "status": "pending", "name": "Hold"},
            {
                "t212_ticker": "AAA_US_EQ",
                "signal": "strong_buy",
                "status": "pending",
                "name": "Aaa",
            },
            {"t212_ticker": "BBB_US_EQ", "signal": "buy", "status": "pending", "name": "Bee"},
        ],
    }
    (root / "catalogue_explorer.json").write_text(json.dumps(payload), encoding="utf-8")


def test_sprint_continues_into_buy_tier_after_the_seated_books(tmp_path: Path, monkeypatch):
    _buy_tier_library(tmp_path)
    calls: list[str] = []

    def work(library_root: Path, ticker: str) -> dict:
        del library_root
        calls.append(ticker)
        return {
            "action": "ran",
            "targets": 1,
            "improved": 1,
            "filing_parity": False,
            "runtime_cutoff": False,
            "seconds": 4,
            "ticker": ticker,
            "t212_ticker": ticker,
            "market": "catalogue_buy_tier",
        }

    monkeypatch.setattr(
        "value_investor.catalogue_explorer.work_catalogue_buy_toward_parity",
        work,
    )

    def planner_empty() -> dict:
        return {
            "action": "skip",
            "code": "no_gaps",
            "markets": [],
            "max_targets": 24,
            "max_runtime_seconds": 2100.0,
        }

    state: dict = {}
    first = sprint_slice(
        state,
        library_root=tmp_path,
        policy_path=tmp_path / "policy.json",
        stream=2,
        markets=None,
        max_targets=24,
        max_runtime_seconds=2100.0,
        max_bodies=20,
        head_idle=True,
        deadline_epoch=None,
        planner=planner_empty,
    )
    assert first["action"] == "ran"
    assert first["reason"] == "catalogue_buy_tier"
    assert first["ticker"] == "AAA_US_EQ"
    assert first["source"] == "catalogue_buy_tier"
    assert first["explore"] is False
    assert calls == ["AAA_US_EQ"]
    second = sprint_slice(
        state,
        library_root=tmp_path,
        policy_path=tmp_path / "policy.json",
        stream=2,
        markets=None,
        max_targets=24,
        max_runtime_seconds=2100.0,
        max_bodies=20,
        head_idle=True,
        deadline_epoch=None,
        planner=planner_empty,
    )
    assert second["ticker"] == "AAA_US_EQ"
    assert calls == ["AAA_US_EQ", "AAA_US_EQ"]


def test_maintenance_takes_a_buy_after_the_sample_is_idle(tmp_path: Path, monkeypatch):
    _buy_tier_library(tmp_path)
    seen: list[str] = []

    def work(library_root: Path, ticker: str) -> dict:
        del library_root
        seen.append(ticker)
        return {
            "action": "ran",
            "targets": 1,
            "improved": 0,
            "filing_parity": False,
            "runtime_cutoff": False,
            "seconds": 2,
            "ticker": ticker,
            "market": "catalogue_buy_tier",
        }

    monkeypatch.setattr(
        "value_investor.catalogue_explorer.work_catalogue_buy_toward_parity",
        work,
    )
    state = {
        "built": True,
        "queue": [],
        "sample": [],
        "sample_i": 0,
        "attempted": [],
        "loops": [],
        "results": [],
        "errors": [],
    }
    payload = maintenance_slice(
        state,
        library_root=tmp_path,
        policy_path=tmp_path / "policy.json",
        data_dir=tmp_path,
        markets=[],
        max_bodies=20,
        slot_runtime=3600.0,
        deadline_epoch=None,
    )
    assert payload["action"] == "ran"
    assert payload["ticker"] == "AAA_US_EQ"
    assert payload["lane"] == "maintenance"
    assert payload["move_on"] == "nothing_improves"
    assert "AAA_US_EQ" in state["buy_tier_yielded"]
    assert seen == ["AAA_US_EQ"]
    assert load_buy_tier_cursor(tmp_path, slot="maintenance")["resume"] == "BBB_US_EQ"
    assert not (tmp_path / "catalogue_buy_tier_cursor.json").exists()


def test_sprint_and_maintenance_do_not_overwrite_each_others_cursor(tmp_path: Path, monkeypatch):
    _buy_tier_library(tmp_path)

    def work(library_root: Path, ticker: str) -> dict:
        del library_root
        return {
            "action": "ran",
            "targets": 1,
            "improved": 0,
            "filing_parity": False,
            "runtime_cutoff": False,
            "seconds": 2,
            "ticker": ticker,
            "market": "catalogue_buy_tier",
        }

    monkeypatch.setattr(
        "value_investor.catalogue_explorer.work_catalogue_buy_toward_parity",
        work,
    )

    def planner_empty() -> dict:
        return {
            "action": "skip",
            "code": "no_gaps",
            "markets": [],
            "max_targets": 24,
            "max_runtime_seconds": 2100.0,
        }

    def maintenance_state() -> dict:
        return {
            "built": True,
            "queue": [],
            "sample": [],
            "sample_i": 0,
            "attempted": [],
            "loops": [],
            "results": [],
            "errors": [],
        }

    sprint_slice(
        {},
        library_root=tmp_path,
        policy_path=tmp_path / "policy.json",
        stream=1,
        markets=None,
        max_targets=24,
        max_runtime_seconds=2100.0,
        max_bodies=20,
        head_idle=True,
        deadline_epoch=None,
        planner=planner_empty,
    )
    assert load_buy_tier_cursor(tmp_path, slot="sprint")["resume"] == "BBB_US_EQ"
    maintenance_slice(
        maintenance_state(),
        library_root=tmp_path,
        policy_path=tmp_path / "policy.json",
        data_dir=tmp_path,
        markets=[],
        max_bodies=20,
        slot_runtime=3600.0,
        deadline_epoch=None,
    )
    assert load_buy_tier_cursor(tmp_path, slot="sprint")["resume"] == "BBB_US_EQ"
    assert load_buy_tier_cursor(tmp_path, slot="maintenance")["resume"] == "BBB_US_EQ"
    maintenance_slice(
        maintenance_state(),
        library_root=tmp_path,
        policy_path=tmp_path / "policy.json",
        data_dir=tmp_path,
        markets=[],
        max_bodies=20,
        slot_runtime=3600.0,
        deadline_epoch=None,
    )
    assert load_buy_tier_cursor(tmp_path, slot="sprint")["resume"] == "BBB_US_EQ"
    assert load_buy_tier_cursor(tmp_path, slot="maintenance")["resume"] is None


def test_head_cutoff_does_not_open_the_buy_tier(tmp_path: Path, monkeypatch):
    calls: list[str] = []

    def walk(*_args, **_kwargs):
        calls.append("buy")
        return {
            "action": "ran",
            "reason": "buy_tier_done",
            "spent_seconds": 1,
            "remaining_seconds": 0,
        }

    monkeypatch.setattr("value_investor.ingest_hunt._catalogue_buy_tier_after_seated", walk)
    monkeypatch.setattr(
        "value_investor.ingest_hunt._seated_rotation",
        lambda *_args, **_kwargs: ["euro_depth", "sp500"],
    )

    class _Loop:
        used_seconds = 200.0
        runtime_cutoff = True

        def to_dict(self) -> dict:
            return {
                "targets": ["SHEL.AS"],
                "improved": [],
                "runtime_cutoff": True,
                "used_seconds": 200.0,
            }

    monkeypatch.setattr(
        "value_investor.library_ingest_loop.run_library_ingest_loop",
        lambda *_args, **_kwargs: _Loop(),
    )
    (tmp_path / "policy.json").write_text('{"focus_market": "euro_depth"}', encoding="utf-8")
    payload = continue_after_head_slot(
        library_root=tmp_path,
        policy_path=tmp_path / "policy.json",
        budget_seconds=2700,
        head_summary={
            "market_id": "euro_depth",
            "runtime_cutoff": False,
            "used_seconds": 40,
            "targets": ["EVN.VI"],
            "improved": ["EVN.VI"],
        },
    )
    assert payload["reason"] == "runtime_cutoff"
    assert calls == []
    assert [row["market"] for row in payload["visits"]] == ["euro_depth"]


def test_head_slot_continues_into_buy_tier_after_seated_books(tmp_path: Path, monkeypatch):
    _buy_tier_library(tmp_path)
    monkeypatch.setattr(
        "value_investor.ingest_hunt._seated_rotation",
        lambda *_args, **_kwargs: ["euro_depth"],
    )

    class _Loop:
        used_seconds = 12.0
        runtime_cutoff = False

        def to_dict(self) -> dict:
            return {
                "targets": ["EVN.VI"],
                "improved": ["EVN.VI"],
                "runtime_cutoff": False,
                "used_seconds": 12.0,
            }

    monkeypatch.setattr(
        "value_investor.library_ingest_loop.run_library_ingest_loop",
        lambda *_args, **_kwargs: _Loop(),
    )

    def work(library_root: Path, ticker: str) -> dict:
        del library_root
        return {
            "action": "ran",
            "targets": 1,
            "improved": 1,
            "filing_parity": True,
            "runtime_cutoff": False,
            "seconds": 8,
            "ticker": ticker,
            "market": "catalogue_buy_tier",
        }

    monkeypatch.setattr(
        "value_investor.catalogue_explorer.work_catalogue_buy_toward_parity",
        work,
    )
    (tmp_path / "policy.json").write_text('{"focus_market": "euro_depth"}', encoding="utf-8")
    payload = continue_after_head_slot(
        library_root=tmp_path,
        policy_path=tmp_path / "policy.json",
        budget_seconds=2700,
        head_summary={
            "market_id": "euro_depth",
            "runtime_cutoff": False,
            "used_seconds": 30,
            "targets": ["IFX.DE"],
            "improved": ["IFX.DE"],
        },
    )
    assert [row["market"] for row in payload["visits"]] == ["euro_depth"]
    buy = payload["catalogue_buy_tier"]
    assert [row["name"] for row in buy["visits"]] == ["AAA_US_EQ", "BBB_US_EQ"]
    assert buy["book"] == "catalogue_buy_tier"
    assert payload["action"] == "ran"
    assert not (tmp_path / "markets").exists()


def _open_buy(ticker: str) -> dict:
    return {"t212_ticker": ticker, "signal": "buy", "status": "pending", "name": ticker}


def test_buy_tier_resumes_after_a_pass_instead_of_restarting(tmp_path: Path, monkeypatch):
    (tmp_path / "catalogue_explorer.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "cursor_epoch": 2,
                "handoffs": [
                    _open_buy("04Qd_EQ"),
                    _open_buy("096d_EQ"),
                    _open_buy("AAAd_EQ"),
                ],
            }
        ),
        encoding="utf-8",
    )
    seen: list[str] = []

    def work(library_root: Path, ticker: str) -> dict:
        del library_root
        seen.append(ticker)
        improved = 0 if ticker == "04Qd_EQ" else 1
        return {
            "action": "ran",
            "targets": 1,
            "improved": improved,
            "filing_parity": False,
            "runtime_cutoff": False,
            "seconds": 3,
            "ticker": ticker,
            "market": "catalogue_buy_tier",
        }

    monkeypatch.setattr(
        "value_investor.catalogue_explorer.work_catalogue_buy_toward_parity",
        work,
    )

    def planner_empty() -> dict:
        return {
            "action": "skip",
            "code": "no_gaps",
            "markets": [],
            "max_targets": 24,
            "max_runtime_seconds": 2100.0,
        }

    first = sprint_slice(
        {},
        library_root=tmp_path,
        policy_path=tmp_path / "policy.json",
        stream=2,
        markets=None,
        max_targets=24,
        max_runtime_seconds=2100.0,
        max_bodies=20,
        head_idle=True,
        deadline_epoch=None,
        planner=planner_empty,
    )
    assert first["ticker"] == "04Qd_EQ"
    assert first["move_on"] == "nothing_improves"
    resumed = sprint_slice(
        {},
        library_root=tmp_path,
        policy_path=tmp_path / "policy.json",
        stream=2,
        markets=None,
        max_targets=24,
        max_runtime_seconds=2100.0,
        max_bodies=20,
        head_idle=True,
        deadline_epoch=None,
        planner=planner_empty,
    )
    assert resumed["ticker"] == "096d_EQ"
    assert seen == ["04Qd_EQ", "096d_EQ"]


def test_buy_tier_clock_cutoff_resumes_the_same_name(tmp_path: Path, monkeypatch):
    (tmp_path / "catalogue_explorer.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "cursor_epoch": 2,
                "handoffs": [_open_buy("04Qd_EQ"), _open_buy("096d_EQ")],
            }
        ),
        encoding="utf-8",
    )
    seen: list[str] = []

    def work(library_root: Path, ticker: str) -> dict:
        del library_root
        seen.append(ticker)
        return {
            "action": "ran",
            "targets": 1,
            "improved": 1,
            "filing_parity": False,
            "runtime_cutoff": True,
            "seconds": 30,
            "ticker": ticker,
            "market": "catalogue_buy_tier",
        }

    monkeypatch.setattr(
        "value_investor.catalogue_explorer.work_catalogue_buy_toward_parity",
        work,
    )

    def planner_empty() -> dict:
        return {
            "action": "skip",
            "code": "no_gaps",
            "markets": [],
            "max_targets": 24,
            "max_runtime_seconds": 2100.0,
        }

    first = sprint_slice(
        {},
        library_root=tmp_path,
        policy_path=tmp_path / "policy.json",
        stream=2,
        markets=None,
        max_targets=24,
        max_runtime_seconds=2100.0,
        max_bodies=20,
        head_idle=True,
        deadline_epoch=None,
        planner=planner_empty,
    )
    again = sprint_slice(
        {},
        library_root=tmp_path,
        policy_path=tmp_path / "policy.json",
        stream=2,
        markets=None,
        max_targets=24,
        max_runtime_seconds=2100.0,
        max_bodies=20,
        head_idle=True,
        deadline_epoch=None,
        planner=planner_empty,
    )
    assert first["ticker"] == "04Qd_EQ"
    assert again["ticker"] == "04Qd_EQ"
    assert seen == ["04Qd_EQ", "04Qd_EQ"]


def test_empty_scheduler_claims_euro_before_other_books(tmp_path: Path, monkeypatch):
    policy = {
        "focus_market": "euro_depth",
        "ingest_parallel_sprint": [],
        "ingest_parallel_sprint_2": [],
        "market_queue": [],
        "ingest_effort_cascade": {"enabled": True, "scheduler_enabled": True},
    }

    def health(market_id: str, **_kwargs):
        if market_id == "euro_depth":
            return {
                "done": False,
                "ingest_exhausted": False,
                "unmeasured_buy_tier": 0,
                "zero_body_buy_tier": 0,
                "thin_body_buy_tier": 2,
                "indexed_without_body": 3,
            }
        return {"done": True, "ingest_exhausted": False}

    monkeypatch.setattr("value_investor.agent_model_policy.load_policy", lambda _path: policy)
    monkeypatch.setattr(
        "value_investor.library_ingest_maintenance.reconcile_parallel_sprint_queues",
        lambda **_kwargs: None,
    )
    monkeypatch.setattr(
        "value_investor.library_ingest_sprint.parallel_sprint_markets_needing_ingest",
        lambda **_kwargs: [],
    )
    monkeypatch.setattr(
        "value_investor.library_ingest_dispatch.list_library_ingest_parallel_sprint_markets",
        lambda **_kwargs: [],
    )
    monkeypatch.setattr(
        "value_investor.library_ingest_dispatch.sprint_expansion_market_order",
        lambda _policy: [],
    )
    monkeypatch.setattr(
        "value_investor.library_ingest_dispatch.sprint_ingest_complete",
        lambda row: bool(row.get("done")),
    )
    monkeypatch.setattr(
        "value_investor.library_ingest_escalation.snapshot_library_buy_tier_filing_health",
        health,
    )
    monkeypatch.setattr(
        "value_investor.library_ingest_cascade.filing_names_unfilled",
        lambda row: 0 if row.get("done") else 5,
    )
    monkeypatch.setattr(
        "value_investor.market_shard_phases.evaluate_market_phase",
        lambda *_args, **_kwargs: {"phase2_ready": False},
    )
    monkeypatch.setattr(
        "value_investor.library_ingest_scheduler.load_runtime_state",
        lambda _path: {},
    )
    monkeypatch.setattr(
        "value_investor.market_shard_admission.admitted_learning_markets_for_policy",
        lambda _policy: ["sp500", "omxs30"],
    )

    plan = plan_sprint_from_disk(
        library_root=tmp_path,
        policy_path=tmp_path / "policy.json",
        stream=1,
        markets=None,
        max_targets=24,
        max_runtime_seconds=2100.0,
        head_idle=True,
    )
    assert plan["action"] == "run"
    assert plan["code"] == "slot_rotation"
    assert plan["markets"][0] == "euro_depth"
    assert plan["claim_head"] is True
    assert plan["head_market"] == "euro_depth"
    assert "sp500" in plan["markets"]


def test_head_claim_runs_the_head_loop_before_a_gap_probe(tmp_path: Path, monkeypatch):
    calls: list[dict] = []

    class _Loop:
        used_seconds = 9.0
        runtime_cutoff = False

        def to_dict(self) -> dict:
            return {
                "targets": ["UNA.AS"],
                "improved": ["UNA.AS"],
                "runtime_cutoff": False,
                "used_seconds": 9.0,
            }

    def loop(market: str, **kwargs):
        calls.append({"market": market, **kwargs})
        return _Loop()

    def boom(*_args, **_kwargs):
        raise AssertionError("gap probe must not run when the head is claimed")

    monkeypatch.setattr("value_investor.library_ingest_loop.run_library_ingest_loop", loop)
    monkeypatch.setattr("value_investor.ingest_hunt._next_library_gap_ticker", boom)
    payload = _fetch_one_sprint(
        ["euro_depth", "sp500"],
        set(),
        library_root=tmp_path,
        max_bodies=20,
        deadline_epoch=None,
        runtime_ceiling=2100.0,
        claim_markets={"euro_depth"},
    )
    assert payload["ticker"] == "UNA.AS"
    assert payload["market"] == "euro_depth"
    assert calls[0]["market"] == "euro_depth"
    assert "pin_tickers" not in calls[0]
    assert calls[0]["max_targets"] == 1
    assert calls[0]["discovery_scan"] is False


def test_maintenance_stops_after_idle_streak(tmp_path: Path, monkeypatch):
    state: dict = {
        "built": True,
        "hunt_lane": "maintenance",
        "planned": True,
        "plan": {
            "action": "skip",
            "code": "no_gaps",
            "markets": [],
            "max_targets": 0,
            "max_runtime_seconds": 1.0,
        },
        "attempted": [],
        "loops": [],
        "errors": [],
        "run_idle_streak": 31,
        "early_stop": {"reason": "idle_streak", "names_processed": 9, "idle_streak": 31},
    }
    payload = maintenance_slice(
        state,
        library_root=tmp_path,
        policy_path=tmp_path / "policy.json",
        data_dir=tmp_path,
        markets=[],
        max_bodies=20,
        slot_runtime=3600.0,
        deadline_epoch=None,
    )
    assert payload["action"] == "idle"
    assert payload["reason"] == "early_stop"
    assert payload["early_stop"]["reason"] == "idle_streak"
