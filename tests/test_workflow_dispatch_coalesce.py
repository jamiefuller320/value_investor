"""Coalesced workflow_dispatch for serial ingest lanes."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from value_investor.workflow_dispatch_coalesce import (
    coalesced_dispatch_workflow,
    dispatch_priority,
    flush_pending_workflow_dispatch,
    merge_pending_request,
    normalize_workflow_inputs,
)


def test_dispatch_priority_prefers_pinned_gap_closure():
    high = dispatch_priority(
        "ingest-loop.yml",
        {
            "pin_ticker": "KLR.L",
            "record_gap_closure": "true",
            "gap_closure_parent_id": "run-1",
        },
    )
    low = dispatch_priority("ingest-loop.yml", {"force": "true", "max_targets": "62"})
    assert high > low


def test_merge_pending_keeps_higher_priority_pin(tmp_path: Path):
    path = tmp_path / "pending.json"
    merge_pending_request(
        "ingest-loop.yml",
        {"force": "true", "max_targets": "62"},
        source="cron",
        path=path,
    )
    merge_pending_request(
        "ingest-loop.yml",
        {
            "pin_ticker": "MEGP.L",
            "record_gap_closure": "true",
            "force": "true",
            "max_targets": "1",
        },
        source="eng-idle",
        path=path,
    )
    stored = json.loads(path.read_text(encoding="utf-8"))
    row = stored["workflows"]["ingest-loop.yml"]
    assert row["inputs"]["pin_ticker"] == "MEGP.L"
    assert row["priority"] >= 90


def test_coalesced_dispatch_queues_when_lane_busy(tmp_path: Path, monkeypatch):
    pending_path = tmp_path / "pending.json"
    monkeypatch.setattr(
        "value_investor.workflow_dispatch_coalesce.active_or_queued_runs",
        lambda *a, **k: [{"id": 42, "status": "in_progress"}],
    )
    dispatched: list[tuple] = []

    def _fake_dispatch(workflow_file, **kwargs):
        dispatched.append((workflow_file, kwargs))

    monkeypatch.setattr(
        "value_investor.ops_monitor.dispatch_workflow",
        _fake_dispatch,
    )
    result = coalesced_dispatch_workflow(
        "ingest-loop.yml",
        {"force": "true"},
        source="test",
        pending_path=pending_path,
    )
    assert result["action"] == "queued"
    assert not dispatched
    assert pending_path.exists()


def test_coalesced_dispatch_runs_when_idle(tmp_path: Path, monkeypatch):
    pending_path = tmp_path / "pending.json"
    monkeypatch.setattr(
        "value_investor.workflow_dispatch_coalesce.active_or_queued_runs",
        lambda *a, **k: [],
    )
    calls: list[tuple] = []

    def _fake_dispatch(workflow_file, **kwargs):
        calls.append((workflow_file, kwargs.get("inputs")))

    monkeypatch.setattr("value_investor.ops_monitor.dispatch_workflow", _fake_dispatch)
    result = coalesced_dispatch_workflow(
        "ingest-loop.yml",
        {"max_targets": "8"},
        source="test",
        pending_path=pending_path,
    )
    assert result["action"] == "dispatched"
    assert calls == [("ingest-loop.yml", {"max_targets": "8"})]


def test_flush_dispatches_highest_pending_when_idle(tmp_path: Path, monkeypatch):
    pending_path = tmp_path / "pending.json"
    merge_pending_request(
        "ingest-loop.yml",
        {"pin_ticker": "TPK.L", "record_gap_closure": "true", "force": "true"},
        source="queued-earlier",
        path=pending_path,
    )
    monkeypatch.setattr(
        "value_investor.workflow_dispatch_coalesce.active_or_queued_runs",
        lambda *a, **k: [],
    )
    calls: list[tuple] = []

    def _fake_dispatch(workflow_file, **kwargs):
        calls.append((workflow_file, kwargs.get("inputs")))

    monkeypatch.setattr("value_investor.ops_monitor.dispatch_workflow", _fake_dispatch)
    result = flush_pending_workflow_dispatch(
        "ingest-loop.yml", source="flush-test", pending_path=pending_path
    )
    assert result["action"] == "dispatched"
    assert calls[0][1]["pin_ticker"] == "TPK.L"
    assert not pending_path.read_text(encoding="utf-8").strip().count("ingest-loop.yml")


def test_normalize_workflow_inputs_stringifies_booleans():
    assert normalize_workflow_inputs({"force": True, "max_targets": 62}) == {
        "force": "true",
        "max_targets": "62",
    }


def test_non_serial_workflow_bypasses_coalesce(monkeypatch):
    monkeypatch.setattr(
        "value_investor.workflow_dispatch_coalesce.active_or_queued_runs",
        lambda *a, **k: [{"id": 1, "status": "queued"}],
    )
    calls: list[str] = []

    def _fake_dispatch(workflow_file, **kwargs):
        calls.append(workflow_file)

    monkeypatch.setattr("value_investor.ops_monitor.dispatch_workflow", _fake_dispatch)
    result = coalesced_dispatch_workflow("ops-monitor.yml", {}, source="test")
    assert result["coalesced"] is False
    assert calls == ["ops-monitor.yml"]