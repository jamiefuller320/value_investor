"""Unit tests for ingest lane early-stop decisions."""

from __future__ import annotations

from value_investor.ingest_lane_early_stop import (
    catalogue_explore_gained,
    catalogue_handoff_gained,
    empty_backlog,
    record_catalogue_slice,
    record_hunt_slice,
    slice_gained,
)


def test_empty_backlog_reasons():
    assert empty_backlog({"action": "idle", "reason": "backlog_idle"})
    assert not empty_backlog({"action": "ran", "reason": "sprint"})


def test_slice_gained_uses_improved():
    assert slice_gained({"action": "ran", "improved": 2})
    assert not slice_gained({"action": "ran", "improved": 0})
    assert slice_gained({"action": "ran"})  # conservative unknown


def test_idle_streak_resets_on_gain():
    state: dict = {}
    record_hunt_slice(state, {"action": "ran", "improved": 0})
    assert state["run_idle_streak"] == 1
    record_hunt_slice(state, {"action": "ran", "improved": 1})
    assert state["run_idle_streak"] == 0


def test_idle_streak_triggers_early_stop():
    state: dict = {}
    for _ in range(3):
        record_hunt_slice(state, {"action": "ran", "improved": 0})
    assert state["early_stop"]["reason"] == "idle_streak"
    assert state["early_stop"]["idle_streak"] == 3


def test_empty_backlog_records_stop_without_latching():
    state: dict = {}
    record_hunt_slice(state, {"action": "idle", "reason": "maintenance_idle"})
    assert state["run_last_early_stop"]["reason"] == "empty_backlog"
    assert "early_stop" not in state


def test_catalogue_screen_gain_handoff_saved():
    assert catalogue_explore_gained({"action": "ran", "handoff_saved": True})
    assert not catalogue_explore_gained({"action": "ran"})


def test_catalogue_handoff_uses_improved():
    assert catalogue_handoff_gained({"action": "ran", "improved": 1})
    assert not catalogue_handoff_gained({"action": "ran", "improved": 0})


def test_catalogue_idle_streak_on_barren_screens():
    state: dict = {}
    payload = {"action": "ran", "t212_ticker": "X_US_EQ"}
    for _ in range(3):
        record_catalogue_slice(state, payload, mode="screen")
    assert state["early_stop"]["reason"] == "idle_streak"