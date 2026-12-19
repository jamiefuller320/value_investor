"""Unit tests for ingest lane early-stop decisions."""

from __future__ import annotations

from value_investor.ingest_lane_early_stop import (
    LANE_CALIBRATION,
    calibrated_idle_streak_limit,
    catalogue_handoff_gained,
    compute_idle_streak_k,
    empty_backlog,
    false_stop_check,
    pass_improves_nothing,
    record_catalogue_slice,
    record_hunt_slice,
)
from value_investor.library_ingest_scheduler import MOVE_ON_NOTHING_IMPROVES


def test_empty_backlog_reasons():
    assert empty_backlog({"action": "idle", "reason": "backlog_idle"})
    assert not empty_backlog({"action": "ran", "reason": "sprint"})


def test_nothing_improves_stops_hunt_immediately():
    state: dict = {}
    stop = record_hunt_slice(
        state,
        {"action": "ran", "improved": 0, "move_on": MOVE_ON_NOTHING_IMPROVES},
        lane="sprint",
    )
    assert stop is not None
    assert stop["reason"] == "nothing_improves"
    assert state["early_stop"]["reason"] == "nothing_improves"


def test_unknown_improved_does_not_advance_streak():
    state: dict = {}
    record_hunt_slice(state, {"action": "ran"}, lane="sprint")
    assert state.get("run_idle_streak", 0) == 0


def test_explicit_zero_improved_advances_streak():
    state: dict = {}
    record_hunt_slice(state, {"action": "ran", "improved": 0}, lane="sprint")
    assert state["run_idle_streak"] == 1


def test_idle_streak_uses_per_lane_default_k(monkeypatch):
    monkeypatch.delenv("INGEST_EARLY_STOP_IDLE_STREAK", raising=False)
    monkeypatch.delenv("INGEST_EARLY_STOP_IDLE_STREAK_SPRINT", raising=False)
    assert calibrated_idle_streak_limit("sprint") == LANE_CALIBRATION["sprint"]["K"]
    assert calibrated_idle_streak_limit("maintenance") == LANE_CALIBRATION["maintenance"]["K"]


def test_calibrated_k_meets_false_stop_bound():
    for lane, row in LANE_CALIBRATION.items():
        k = int(row["K"])
        check = false_stop_check(float(row["N"]), float(row["p"]), k)
        assert check < 0.05, f"{lane}: {check}"


def test_compute_idle_streak_k_matches_table():
    for lane, row in LANE_CALIBRATION.items():
        k = compute_idle_streak_k(float(row["N"]), float(row["p"]))
        assert k == int(row["K"]), lane


def test_empty_backlog_records_stop_without_latching():
    state: dict = {}
    record_hunt_slice(state, {"action": "idle", "reason": "maintenance_idle"}, lane="maintenance")
    assert state["run_last_early_stop"]["reason"] == "empty_backlog"
    assert "early_stop" not in state


def test_handoff_missing_improved_counts_as_gained():
    assert catalogue_handoff_gained({"action": "ran"})
    assert not catalogue_handoff_gained({"action": "ran", "improved": 0})


def test_catalogue_screen_never_idle_stops_on_misses():
    state: dict = {}
    payload = {"action": "ran", "t212_ticker": "X_US_EQ"}
    for _ in range(50):
        record_catalogue_slice(state, payload, mode="screen")
    assert "early_stop" not in state
    assert state["run_names_processed"] == 50


def test_catalogue_handoff_streak_requires_explicit_zero():
    state: dict = {}
    record_catalogue_slice(state, {"action": "ran"}, mode="handoff")
    assert state.get("run_idle_streak", 0) == 0
    record_catalogue_slice(state, {"action": "ran", "improved": 0}, mode="handoff")
    assert state["run_idle_streak"] == 1


def test_pass_improves_nothing_detector():
    assert pass_improves_nothing({"action": "ran", "move_on": MOVE_ON_NOTHING_IMPROVES})
    assert not pass_improves_nothing({"action": "ran", "move_on": "list_done"})