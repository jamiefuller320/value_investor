"""Coalesced workflow_dispatch for serial ingest lanes."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from value_investor.workflow_dispatch_coalesce import (
    coalesced_dispatch_workflow,
    dispatch_priority,
    flush_pending_workflow_dispatch,
    merge_pending_request,
    merge_pending_stores,
    normalize_workflow_inputs,
    pending_queue_stuck_rows,
    pending_request_signature,
    pop_pending_request,
    reconcile_pending_with_remote,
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


def test_two_pinned_gap_closures_both_queued(tmp_path: Path):
    path = tmp_path / "pending.json"
    merge_pending_request(
        "ingest-loop.yml",
        {
            "pin_ticker": "MEGP.L",
            "record_gap_closure": "true",
            "force": "true",
        },
        source="a",
        path=path,
    )
    merge_pending_request(
        "ingest-loop.yml",
        {
            "pin_ticker": "TPK.L",
            "record_gap_closure": "true",
            "force": "true",
        },
        source="b",
        path=path,
    )
    store = json.loads(path.read_text(encoding="utf-8"))
    queue = store["workflows"]["ingest-loop.yml"]
    pins = {row["inputs"]["pin_ticker"] for row in queue}
    assert pins == {"MEGP.L", "TPK.L"}
    assert len(queue) == 2


def test_upsert_same_signature_keeps_existing_id(tmp_path: Path):
    path = tmp_path / "pending.json"
    inputs = {"pin_ticker": "MEGP.L", "record_gap_closure": "true", "max_targets": "1"}
    merge_pending_request("ingest-loop.yml", inputs, source="first", path=path)
    first_id = json.loads(path.read_text(encoding="utf-8"))["workflows"]["ingest-loop.yml"][0]["id"]
    merge_pending_request(
        "ingest-loop.yml",
        {**inputs, "max_targets": "2"},
        source="second",
        path=path,
    )
    second_id = json.loads(path.read_text(encoding="utf-8"))["workflows"]["ingest-loop.yml"][0][
        "id"
    ]
    assert first_id == second_id


def test_merge_drops_remote_row_when_signature_dispatched_under_other_id():
    signature = pending_request_signature(
        "ingest-loop.yml",
        {"pin_ticker": "MEGP.L", "record_gap_closure": "true", "force": "true"},
    )
    now = datetime.now(UTC)
    enqueued_at = (now - timedelta(hours=2)).isoformat()
    dispatched_at = (now - timedelta(hours=1)).isoformat()
    left = {
        "workflows": {"ingest-loop.yml": []},
        "dispatched": [
            {
                "id": "local-pop-id",
                "signature": signature,
                "dispatched_at": dispatched_at,
            }
        ],
    }
    right = {
        "workflows": {
            "ingest-loop.yml": [
                {
                    "id": "remote-stale-id",
                    "signature": signature,
                    "inputs": {
                        "pin_ticker": "MEGP.L",
                        "record_gap_closure": "true",
                        "force": "true",
                    },
                    "enqueued_at": enqueued_at,
                    "priority": 90,
                }
            ]
        },
        "dispatched": [],
    }
    merged = merge_pending_stores(left, right)
    assert "ingest-loop.yml" not in (merged.get("workflows") or {})


def test_same_pin_updates_not_duplicates(tmp_path: Path):
    path = tmp_path / "pending.json"
    merge_pending_request(
        "ingest-loop.yml",
        {"pin_ticker": "MEGP.L", "record_gap_closure": "true", "max_targets": "1"},
        source="first",
        path=path,
    )
    merge_pending_request(
        "ingest-loop.yml",
        {"pin_ticker": "MEGP.L", "record_gap_closure": "true", "max_targets": "2"},
        source="second",
        path=path,
    )
    queue = json.loads(path.read_text(encoding="utf-8"))["workflows"]["ingest-loop.yml"]
    assert len(queue) == 1
    assert queue[0]["inputs"]["max_targets"] == "2"


def test_generic_force_requests_collapse():
    sig_a = pending_request_signature("ingest-loop.yml", {"force": "true", "max_targets": "8"})
    sig_b = pending_request_signature("ingest-loop.yml", {"force": "true", "max_targets": "62"})
    assert sig_a == sig_b == "generic_serial_continue"


def test_pop_then_reconcile_drops_row_still_on_remote(tmp_path: Path):
    local = tmp_path / "local.json"
    remote = tmp_path / "remote.json"
    merge_pending_request(
        "ingest-loop.yml",
        {"pin_ticker": "MEGP.L", "record_gap_closure": "true", "force": "true"},
        source="enqueue",
        path=local,
    )
    remote_payload = json.loads(local.read_text(encoding="utf-8"))
    remote.write_text(json.dumps(remote_payload), encoding="utf-8")
    popped = pop_pending_request("ingest-loop.yml", path=local)
    assert popped is not None
    assert (
        json.loads(local.read_text(encoding="utf-8")).get("workflows", {}).get("ingest-loop.yml")
        is None
    )
    reconcile_pending_with_remote(local_path=local, remote_path=remote)
    store = json.loads(local.read_text(encoding="utf-8"))
    queue = store.get("workflows", {}).get("ingest-loop.yml", [])
    assert queue == []
    tombstone_ids = {row["id"] for row in store.get("dispatched") or []}
    assert popped["id"] in tombstone_ids


def test_merge_pending_stores_unions_distinct_signatures():
    left = {
        "workflows": {
            "ingest-loop.yml": [
                {
                    "signature": "pin|MEGP.L||true",
                    "inputs": {"pin_ticker": "MEGP.L"},
                    "priority": 90,
                    "enqueued_at": "2026-01-01T00:00:00+00:00",
                }
            ]
        }
    }
    right = {
        "workflows": {
            "ingest-loop.yml": [
                {
                    "signature": "pin|TPK.L||true",
                    "inputs": {"pin_ticker": "TPK.L"},
                    "priority": 90,
                    "enqueued_at": "2026-01-02T00:00:00+00:00",
                }
            ]
        }
    }
    merged = merge_pending_stores(left, right)
    assert len(merged["workflows"]["ingest-loop.yml"]) == 2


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


def test_coalesced_dispatch_uses_actions_gh_token(monkeypatch):
    monkeypatch.delenv("WORKFLOW_DISPATCH_PAT", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_EVENT_PATH", raising=False)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.setenv("GH_TOKEN", "ghs_actions_only")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/value_investor")
    monkeypatch.setattr(
        "value_investor.workflow_dispatch_coalesce.active_or_queued_runs",
        lambda *a, **k: [],
    )
    posted: list[str] = []

    def _fake_post(path, *, body, token=None):
        posted.append(token or "")
        return None

    monkeypatch.setattr("value_investor.ops_monitor.github_api_post", _fake_post)
    result = coalesced_dispatch_workflow("ingest-loop.yml", {"force": "true"}, source="gha-test")
    assert result["action"] == "dispatched"
    assert posted == ["ghs_actions_only"]


def test_coalesced_dispatch_runs_when_idle(tmp_path: Path, monkeypatch):
    pending_path = tmp_path / "pending.json"
    monkeypatch.setattr(
        "value_investor.workflow_dispatch_coalesce.active_or_queued_runs",
        lambda *a, **k: [],
    )
    calls: list[tuple] = []

    def _fake_dispatch(workflow_file, **kwargs):
        calls.append((workflow_file, kwargs.get("inputs"), kwargs.get("coalesce")))

    monkeypatch.setattr("value_investor.ops_monitor.dispatch_workflow", _fake_dispatch)
    result = coalesced_dispatch_workflow(
        "ingest-loop.yml",
        {"max_targets": "8"},
        source="test",
        pending_path=pending_path,
    )
    assert result["action"] == "dispatched"
    assert calls == [("ingest-loop.yml", {"max_targets": "8"}, False)]


def test_flush_dispatches_head_only(tmp_path: Path, monkeypatch):
    pending_path = tmp_path / "pending.json"
    merge_pending_request(
        "ingest-loop.yml",
        {"pin_ticker": "AAA.L", "record_gap_closure": "true", "force": "true"},
        source="one",
        path=pending_path,
    )
    merge_pending_request(
        "ingest-loop.yml",
        {"pin_ticker": "BBB.L", "record_gap_closure": "true", "force": "true"},
        source="two",
        path=pending_path,
    )
    monkeypatch.setattr(
        "value_investor.workflow_dispatch_coalesce.active_or_queued_runs",
        lambda *a, **k: [],
    )
    calls: list[str] = []

    def _fake_dispatch(workflow_file, **kwargs):
        calls.append(str((kwargs.get("inputs") or {}).get("pin_ticker")))

    monkeypatch.setattr("value_investor.ops_monitor.dispatch_workflow", _fake_dispatch)
    result = flush_pending_workflow_dispatch(
        "ingest-loop.yml", source="flush-test", pending_path=pending_path
    )
    assert result["action"] == "dispatched"
    assert len(calls) == 1
    remaining = json.loads(pending_path.read_text(encoding="utf-8"))["workflows"]["ingest-loop.yml"]
    assert len(remaining) == 1
    assert calls[0] in {remaining[0]["inputs"]["pin_ticker"], "AAA.L", "BBB.L"}


def test_pending_queue_stuck_rows(tmp_path: Path):
    path = tmp_path / "pending.json"
    old = (datetime.now(UTC) - timedelta(hours=8)).isoformat()
    recent = datetime.now(UTC).isoformat()
    merge_pending_request(
        "ingest-loop.yml",
        {"pin_ticker": "OLD.L", "record_gap_closure": "true"},
        source="old",
        path=path,
    )
    data = json.loads(path.read_text(encoding="utf-8"))
    data["workflows"]["ingest-loop.yml"][0]["enqueued_at"] = old
    data["workflows"]["ingest-loop.yml"].append(
        {
            "signature": "pin|NEW.L||true",
            "workflow": "ingest-loop.yml",
            "inputs": {"pin_ticker": "NEW.L", "record_gap_closure": "true"},
            "priority": 90,
            "source": "new",
            "enqueued_at": recent,
        }
    )
    path.write_text(json.dumps(data), encoding="utf-8")
    stuck = pending_queue_stuck_rows(path=path, now=datetime.now(UTC))
    assert len(stuck) == 1
    assert stuck[0]["inputs"]["pin_ticker"] == "OLD.L"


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


def test_check_workflow_dispatch_queue_finding():
    from value_investor.ops_monitor import check_workflow_dispatch_queue

    with patch(
        "value_investor.workflow_dispatch_coalesce.pending_queue_stuck_rows",
        return_value=[
            {
                "workflow": "ingest-loop.yml",
                "inputs": {"pin_ticker": "X.L"},
                "enqueued_at": "2026-01-01T00:00:00+00:00",
            }
        ],
    ):
        findings = check_workflow_dispatch_queue()
    assert len(findings) == 1
    assert findings[0].title == "Workflow dispatch queue stuck"
    assert findings[0].auto_fixable is True
