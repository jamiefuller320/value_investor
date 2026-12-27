"""Coalesce workflow_dispatch for serial ingest lanes.

GitHub Actions concurrency queues runs with ``cancel-in-progress: false``, but
still **cancels pending siblings** when a newer run enters the same group (see
``dashboard_bridge.py``). Overlapping dispatches must not create ingest-loop
runs that are cancelled before any job starts.

Callers check for in-flight or queued runs before dispatching; when busy they
persist the highest-priority request in ``docs/data/workflow_dispatch_pending.json``
for a later ``flush`` (typically at the end of an ingest-loop job).
"""

from __future__ import annotations

import json
import logging
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from value_investor.storage import read_json, write_json

logger = logging.getLogger(__name__)

DEFAULT_PENDING_PATH = Path("docs/data/workflow_dispatch_pending.json")

# Workflows that use a single serial concurrency group (see test_schedule_backup_guard).
SERIAL_COALESCE_WORKFLOWS = frozenset(
    {
        "ingest-loop.yml",
        "euro-ingest-loop.yml",
        "library-ingest-sprint.yml",
        "library-ingest-sprint-2.yml",
        "library-ingest-maintenance.yml",
    }
)

COALESCE_PROXY_WORKFLOW = "serial-workflow-coalesce-dispatch.yml"


def uses_dispatch_coalesce(workflow_file: str) -> bool:
    return workflow_file.strip() in SERIAL_COALESCE_WORKFLOWS


def normalize_workflow_inputs(inputs: dict[str, Any] | None) -> dict[str, str]:
    normalized: dict[str, str] = {}
    for key, value in (inputs or {}).items():
        if value is None:
            continue
        name = str(key).strip()
        if not name:
            continue
        if isinstance(value, bool):
            normalized[name] = "true" if value else "false"
        else:
            normalized[name] = str(value)
    return normalized


def dispatch_priority(workflow_file: str, inputs: dict[str, Any]) -> int:
    """Higher wins when coalescing pending rows for the same workflow."""
    _ = workflow_file
    pin = str(inputs.get("pin_ticker") or "").strip()
    record = str(inputs.get("record_gap_closure") or "").lower() in {"true", "1", "yes"}
    parent = str(inputs.get("gap_closure_parent_id") or "").strip()
    force = str(inputs.get("force") or "").lower() in {"true", "1", "yes"}
    try:
        drain_gen = int(str(inputs.get("drain_generation") or "0").strip() or "0")
    except ValueError:
        drain_gen = 0

    if pin and record and parent:
        return 100
    if pin and record:
        return 90
    if force and drain_gen >= 1:
        return 70
    if force:
        return 60
    return 10


def _load_pending(path: Path) -> dict[str, Any]:
    path = Path(path)
    if not path.exists():
        return {"updated_at": None, "workflows": {}}
    try:
        payload = read_json(path)
    except (OSError, ValueError, TypeError):
        logger.warning("Could not read workflow dispatch pending at %s", path)
        return {"updated_at": None, "workflows": {}}
    if not isinstance(payload, dict):
        return {"updated_at": None, "workflows": {}}
    workflows = payload.get("workflows")
    if not isinstance(workflows, dict):
        payload["workflows"] = {}
    return payload


def save_pending_store(payload: dict[str, Any], path: Path = DEFAULT_PENDING_PATH) -> None:
    path = Path(path)
    payload = dict(payload)
    payload["updated_at"] = datetime.now(UTC).isoformat()
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, payload, compact=False)


def merge_pending_request(
    workflow_file: str,
    inputs: dict[str, Any],
    *,
    source: str,
    path: Path = DEFAULT_PENDING_PATH,
) -> dict[str, Any]:
    """Keep the highest-priority pending dispatch per workflow file."""
    workflow_file = workflow_file.strip()
    normalized = normalize_workflow_inputs(inputs)
    priority = dispatch_priority(workflow_file, normalized)
    now = datetime.now(UTC).isoformat()
    store = _load_pending(path)
    workflows: dict[str, Any] = store.setdefault("workflows", {})
    current = workflows.get(workflow_file)
    row = {
        "workflow": workflow_file,
        "inputs": normalized,
        "priority": priority,
        "source": source,
        "enqueued_at": now,
    }
    if not isinstance(current, dict):
        workflows[workflow_file] = row
    else:
        cur_priority = int(current.get("priority") or 0)
        if priority > cur_priority:
            workflows[workflow_file] = row
        elif priority == cur_priority:
            merged = dict(current.get("inputs") or {})
            for key, value in normalized.items():
                if value or key not in merged:
                    merged[key] = value
            current["inputs"] = merged
            current["source"] = source or current.get("source") or ""
            current["enqueued_at"] = now
            workflows[workflow_file] = current
        else:
            row = current
    save_pending_store(store, path)
    return {"action": "queued", "workflow": workflow_file, "pending": row, "priority": priority}


def pop_pending_request(
    workflow_file: str,
    *,
    path: Path = DEFAULT_PENDING_PATH,
) -> dict[str, Any] | None:
    workflow_file = workflow_file.strip()
    store = _load_pending(path)
    workflows: dict[str, Any] = store.get("workflows") or {}
    row = workflows.pop(workflow_file, None)
    if row is not None:
        save_pending_store(store, path)
    return row if isinstance(row, dict) else None


def list_pending_request(
    workflow_file: str,
    *,
    path: Path = DEFAULT_PENDING_PATH,
) -> dict[str, Any] | None:
    store = _load_pending(path)
    row = (store.get("workflows") or {}).get(workflow_file.strip())
    return row if isinstance(row, dict) else None


def _exclude_run_id() -> int | None:
    raw = (os.environ.get("GITHUB_RUN_ID") or "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def active_or_queued_runs(
    workflow_file: str,
    *,
    repo: str | None = None,
    token: str | None = None,
    exclude_run_id: int | None = None,
) -> list[dict[str, Any]]:
    from value_investor.ops_monitor import active_workflow_runs

    exclude = exclude_run_id if exclude_run_id is not None else _exclude_run_id()
    runs = active_workflow_runs(workflow_file, repo=repo, token=token)
    pending_rows: list[dict[str, Any]] = []
    for row in runs:
        run_id = row.get("id")
        if exclude is not None and run_id is not None and int(run_id) == int(exclude):
            continue
        pending_rows.append(row)
    return pending_rows


def workflow_dispatch_busy(
    workflow_file: str,
    *,
    repo: str | None = None,
    token: str | None = None,
    exclude_run_id: int | None = None,
) -> bool:
    return bool(active_or_queued_runs(workflow_file, repo=repo, token=token, exclude_run_id=exclude_run_id))


def coalesced_dispatch_workflow(
    workflow_file: str,
    inputs: dict[str, Any] | None = None,
    *,
    source: str = "",
    ref: str = "main",
    repo: str | None = None,
    token: str | None = None,
    exclude_run_id: int | None = None,
    pending_path: Path = DEFAULT_PENDING_PATH,
) -> dict[str, Any]:
    """Dispatch when idle; otherwise persist the request without creating a GHA run."""
    workflow_file = workflow_file.strip()
    normalized = normalize_workflow_inputs(inputs)
    if not uses_dispatch_coalesce(workflow_file):
        from value_investor.ops_monitor import dispatch_workflow

        dispatch_workflow(workflow_file, ref=ref, inputs=normalized, repo=repo, token=token)
        return {
            "action": "dispatched",
            "workflow": workflow_file,
            "coalesced": False,
            "inputs": normalized,
            "source": source,
        }

    active = active_or_queued_runs(
        workflow_file, repo=repo, token=token, exclude_run_id=exclude_run_id
    )
    if active:
        queued = merge_pending_request(
            workflow_file, normalized, source=source or "coalesce", path=pending_path
        )
        active_id = active[0].get("id")
        active_status = active[0].get("status")
        return {
            "action": "queued",
            "workflow": workflow_file,
            "coalesced": True,
            "reason": f"run {active_id} already {active_status}",
            "active_run_id": active_id,
            "source": source,
            "pending": queued.get("pending"),
        }

    from value_investor.ops_monitor import dispatch_workflow

    dispatch_workflow(workflow_file, ref=ref, inputs=normalized, repo=repo, token=token)
    return {
        "action": "dispatched",
        "workflow": workflow_file,
        "coalesced": True,
        "inputs": normalized,
        "source": source,
    }


def flush_pending_workflow_dispatch(
    workflow_file: str,
    *,
    source: str = "flush",
    ref: str = "main",
    repo: str | None = None,
    token: str | None = None,
    exclude_run_id: int | None = None,
    pending_path: Path = DEFAULT_PENDING_PATH,
) -> dict[str, Any]:
    """Dispatch the queued request when the lane is idle."""
    workflow_file = workflow_file.strip()
    if workflow_dispatch_busy(
        workflow_file, repo=repo, token=token, exclude_run_id=exclude_run_id
    ):
        pending = list_pending_request(workflow_file, path=pending_path)
        active = active_or_queued_runs(
            workflow_file, repo=repo, token=token, exclude_run_id=exclude_run_id
        )
        return {
            "action": "skipped",
            "workflow": workflow_file,
            "reason": "lane_busy",
            "active_run_id": (active[0].get("id") if active else None),
            "pending": pending,
        }

    pending = pop_pending_request(workflow_file, path=pending_path)
    if not pending:
        return {"action": "none", "workflow": workflow_file, "reason": "no_pending"}

    inputs = dict(pending.get("inputs") or {})
    from value_investor.ops_monitor import dispatch_workflow

    dispatch_workflow(workflow_file, ref=ref, inputs=inputs, repo=repo, token=token)
    return {
        "action": "dispatched",
        "workflow": workflow_file,
        "coalesced": True,
        "inputs": inputs,
        "source": source,
        "flushed_from": pending,
    }


__all__ = [
    "COALESCE_PROXY_WORKFLOW",
    "DEFAULT_PENDING_PATH",
    "SERIAL_COALESCE_WORKFLOWS",
    "active_or_queued_runs",
    "coalesced_dispatch_workflow",
    "dispatch_priority",
    "flush_pending_workflow_dispatch",
    "list_pending_request",
    "merge_pending_request",
    "normalize_workflow_inputs",
    "pop_pending_request",
    "uses_dispatch_coalesce",
    "workflow_dispatch_busy",
]