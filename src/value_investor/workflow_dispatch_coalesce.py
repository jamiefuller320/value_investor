"""Coalesce workflow_dispatch for serial ingest lanes.

GitHub Actions concurrency queues runs with ``cancel-in-progress: false``, but
still **cancels pending siblings** when a newer run enters the same group (see
``dashboard_bridge.py``). Overlapping dispatches must not create ingest-loop
runs that are cancelled before any job starts.

Callers check for in-flight or queued runs before dispatching; when busy they
append to ``docs/data/workflow_dispatch_pending.json`` (per-workflow priority
queues). ``flush`` dispatches the queue head when the lane is idle.
"""

from __future__ import annotations

import json
import logging
import os
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from value_investor.storage import read_json, write_json
from value_investor.workflow_pat import resolve_github_api_token, workflow_dispatch_blocked_reason

logger = logging.getLogger(__name__)

DEFAULT_PENDING_PATH = Path("docs/data/workflow_dispatch_pending.json")
WORKFLOW_DISPATCH_QUEUE_STUCK_HOURS = 6
WORKFLOW_DISPATCH_QUEUE_STUCK_TITLE = "Workflow dispatch queue stuck"
DISPATCHED_TOMBSTONE_MAX = 200
DISPATCHED_TOMBSTONE_DAYS = 7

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
    """Higher runs first in the per-workflow queue."""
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


def pending_request_signature(workflow_file: str, inputs: dict[str, str]) -> str:
    """Dedup key within a workflow queue."""
    _ = workflow_file
    pin = str(inputs.get("pin_ticker") or "").strip().upper()
    if pin:
        return "|".join(
            [
                "pin",
                pin,
                str(inputs.get("gap_closure_parent_id") or "").strip(),
                str(inputs.get("gap_closure_trigger") or "").strip(),
                str(inputs.get("record_gap_closure") or "").strip().lower(),
            ]
        )
    if str(inputs.get("force") or "").lower() in {"true", "1", "yes"}:
        return "generic_serial_continue"
    return "inputs:" + json.dumps(inputs, sort_keys=True)


def _empty_store() -> dict[str, Any]:
    return {"updated_at": None, "workflows": {}, "dispatched": []}


def _load_pending(path: Path) -> dict[str, Any]:
    path = Path(path)
    if not path.exists():
        return _empty_store()
    try:
        payload = read_json(path)
    except (OSError, ValueError, TypeError):
        logger.warning("Could not read workflow dispatch pending at %s", path)
        return _empty_store()
    if not isinstance(payload, dict):
        return _empty_store()
    workflows = payload.get("workflows")
    if not isinstance(workflows, dict):
        payload["workflows"] = {}
    dispatched = payload.get("dispatched")
    if not isinstance(dispatched, list):
        payload["dispatched"] = []
    return payload


def _ensure_row_id(row: dict[str, Any]) -> dict[str, Any]:
    if not str(row.get("id") or "").strip():
        row = {**row, "id": str(uuid.uuid4())}
    return row


def _migrate_workflow_queue(raw: Any) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if isinstance(raw, dict) and "inputs" in raw:
        return [_ensure_row_id(raw)]
    if isinstance(raw, list):
        return [_ensure_row_id(row) for row in raw if isinstance(row, dict)]
    return []


def _dispatched_tombstones(store: dict[str, Any]) -> list[dict[str, Any]]:
    raw = store.get("dispatched")
    if not isinstance(raw, list):
        return []
    return [row for row in raw if isinstance(row, dict) and row.get("id")]


def _tombstone_id_set(rows: list[dict[str, Any]]) -> set[str]:
    return {str(row.get("id")) for row in rows if row.get("id")}


def _row_superseded_by_signature_tombstone(
    row: dict[str, Any],
    *,
    signature: str,
    dispatched_tombstones: list[dict[str, Any]],
) -> bool:
    """Drop queue rows already flushed under another id for the same signature."""
    enqueued_at = _parse_iso(str(row.get("enqueued_at") or ""))
    if enqueued_at is None:
        return False
    for tomb in dispatched_tombstones:
        if str(tomb.get("signature") or "") != signature:
            continue
        dispatched_at = _parse_iso(str(tomb.get("dispatched_at") or ""))
        if dispatched_at is not None and dispatched_at >= enqueued_at:
            return True
    return False


def _prune_dispatched_tombstones(
    rows: list[dict[str, Any]], *, now: datetime | None = None
) -> list[dict[str, Any]]:
    now = now or datetime.now(UTC)
    cutoff = now - timedelta(days=DISPATCHED_TOMBSTONE_DAYS)
    kept: list[dict[str, Any]] = []
    for row in rows:
        if not row.get("id"):
            continue
        at = _parse_iso(str(row.get("dispatched_at") or ""))
        if at is not None and at < cutoff:
            continue
        kept.append(
            {
                "id": str(row["id"]),
                "signature": str(row.get("signature") or ""),
                "dispatched_at": str(row.get("dispatched_at") or ""),
            }
        )
    kept.sort(key=lambda item: str(item.get("dispatched_at") or ""))
    if len(kept) > DISPATCHED_TOMBSTONE_MAX:
        kept = kept[-DISPATCHED_TOMBSTONE_MAX:]
    return kept


def _merge_dispatched_tombstones(
    left: dict[str, Any], right: dict[str, Any]
) -> list[dict[str, Any]]:
    combined: dict[str, dict[str, Any]] = {}
    for row in _dispatched_tombstones(left) + _dispatched_tombstones(right):
        row_id = str(row.get("id") or "")
        if not row_id:
            continue
        existing = combined.get(row_id)
        if existing is None:
            combined[row_id] = {
                "id": row_id,
                "signature": str(row.get("signature") or ""),
                "dispatched_at": str(row.get("dispatched_at") or ""),
            }
            continue
        existing_at = _parse_iso(str(existing.get("dispatched_at") or ""))
        row_at = _parse_iso(str(row.get("dispatched_at") or ""))
        if row_at is not None and (existing_at is None or row_at >= existing_at):
            combined[row_id] = {
                "id": row_id,
                "signature": str(row.get("signature") or existing.get("signature") or ""),
                "dispatched_at": str(
                    row.get("dispatched_at") or existing.get("dispatched_at") or ""
                ),
            }
    return _prune_dispatched_tombstones(list(combined.values()))


def _record_dispatched_tombstone(
    store: dict[str, Any], row: dict[str, Any], *, now: datetime | None = None
) -> None:
    now = now or datetime.now(UTC)
    row = _ensure_row_id(row)
    dispatched = _dispatched_tombstones(store)
    entry = {
        "id": str(row["id"]),
        "signature": str(row.get("signature") or ""),
        "dispatched_at": now.isoformat(),
    }
    dispatched = [item for item in dispatched if str(item.get("id")) != entry["id"]]
    dispatched.append(entry)
    store["dispatched"] = _prune_dispatched_tombstones(dispatched, now=now)


def _queue_for_workflow(store: dict[str, Any], workflow_file: str) -> list[dict[str, Any]]:
    workflows: dict[str, Any] = store.setdefault("workflows", {})
    return _migrate_workflow_queue(workflows.get(workflow_file))


def _sort_queue(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        rows,
        key=lambda row: (
            -int(row.get("priority") or 0),
            str(row.get("enqueued_at") or ""),
        ),
    )


def save_pending_store(payload: dict[str, Any], path: Path = DEFAULT_PENDING_PATH) -> None:
    path = Path(path)
    payload = dict(payload)
    payload["updated_at"] = datetime.now(UTC).isoformat()
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, payload, compact=False)


def _upsert_queue_row(
    queue: list[dict[str, Any]],
    row: dict[str, Any],
    *,
    signature: str,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    replaced = False
    for existing in queue:
        if str(existing.get("signature") or "") != signature:
            out.append(existing)
            continue
        merged_inputs = dict(existing.get("inputs") or {})
        for key, value in (row.get("inputs") or {}).items():
            if value or key not in merged_inputs:
                merged_inputs[key] = value
        merged = {
            **existing,
            **row,
            "inputs": merged_inputs,
            "priority": max(int(existing.get("priority") or 0), int(row.get("priority") or 0)),
            "enqueued_at": row.get("enqueued_at") or existing.get("enqueued_at"),
        }
        if existing.get("id"):
            merged["id"] = existing["id"]
        out.append(merged)
        replaced = True
    if not replaced:
        out.append(row)
    return _sort_queue(out)


def merge_pending_stores(
    left: dict[str, Any],
    right: dict[str, Any],
) -> dict[str, Any]:
    """Union two pending stores without dropping distinct signatures."""
    merged = _empty_store()
    dispatched = _merge_dispatched_tombstones(left, right)
    merged["dispatched"] = dispatched
    tombstoned = _tombstone_id_set(dispatched)
    workflows: dict[str, Any] = merged.setdefault("workflows", {})
    keys = set((left.get("workflows") or {}).keys()) | set((right.get("workflows") or {}).keys())
    for workflow_file in keys:
        queue: list[dict[str, Any]] = []
        for store in (left, right):
            for row in _queue_for_workflow(store, str(workflow_file)):
                row = _ensure_row_id(row)
                if str(row.get("id") or "") in tombstoned:
                    continue
                sig = str(
                    row.get("signature")
                    or pending_request_signature(str(workflow_file), dict(row.get("inputs") or {}))
                )
                if _row_superseded_by_signature_tombstone(
                    row, signature=sig, dispatched_tombstones=dispatched
                ):
                    continue
                queue = _upsert_queue_row(queue, {**row, "signature": sig}, signature=sig)
        if queue:
            workflows[str(workflow_file)] = queue
    merged["updated_at"] = datetime.now(UTC).isoformat()
    return merged


def reconcile_pending_with_remote(
    local_path: Path = DEFAULT_PENDING_PATH,
    remote_path: Path | None = None,
) -> dict[str, Any]:
    """Merge origin/main pending rows into the working-tree file (push prep)."""
    local_path = Path(local_path)
    local = _load_pending(local_path)
    if remote_path is None or not Path(remote_path).exists():
        save_pending_store(local, local_path)
        return {"merged": False, "workflows": list((local.get("workflows") or {}).keys())}
    remote = _load_pending(remote_path)
    merged = merge_pending_stores(local, remote)
    save_pending_store(merged, local_path)
    return {
        "merged": True,
        "workflows": list((merged.get("workflows") or {}).keys()),
    }


def merge_pending_request(
    workflow_file: str,
    inputs: dict[str, Any],
    *,
    source: str,
    path: Path = DEFAULT_PENDING_PATH,
) -> dict[str, Any]:
    """Append or refresh one pending dispatch in the per-workflow queue."""
    workflow_file = workflow_file.strip()
    normalized = normalize_workflow_inputs(inputs)
    priority = dispatch_priority(workflow_file, normalized)
    signature = pending_request_signature(workflow_file, normalized)
    now = datetime.now(UTC).isoformat()
    store = _load_pending(path)
    queue = _queue_for_workflow(store, workflow_file)
    row = _ensure_row_id(
        {
            "workflow": workflow_file,
            "signature": signature,
            "inputs": normalized,
            "priority": priority,
            "source": source,
            "enqueued_at": now,
        }
    )
    queue = _upsert_queue_row(queue, row, signature=signature)
    store.setdefault("workflows", {})[workflow_file] = queue
    save_pending_store(store, path)
    return {
        "action": "queued",
        "workflow": workflow_file,
        "pending": row,
        "priority": priority,
        "queue_depth": len(queue),
    }


def pop_pending_request(
    workflow_file: str,
    *,
    path: Path = DEFAULT_PENDING_PATH,
) -> dict[str, Any] | None:
    """Remove and return the highest-priority head of the queue."""
    workflow_file = workflow_file.strip()
    store = _load_pending(path)
    queue = _sort_queue(_queue_for_workflow(store, workflow_file))
    if not queue:
        return None
    head = _ensure_row_id(queue.pop(0))
    _record_dispatched_tombstone(store, head)
    workflows: dict[str, Any] = store.setdefault("workflows", {})
    if queue:
        workflows[workflow_file] = queue
    else:
        workflows.pop(workflow_file, None)
    save_pending_store(store, path)
    return head


def list_pending_queue(
    workflow_file: str,
    *,
    path: Path = DEFAULT_PENDING_PATH,
) -> list[dict[str, Any]]:
    store = _load_pending(path)
    return _sort_queue(_queue_for_workflow(store, workflow_file.strip()))


def list_pending_request(
    workflow_file: str,
    *,
    path: Path = DEFAULT_PENDING_PATH,
) -> dict[str, Any] | None:
    queue = list_pending_queue(workflow_file, path=path)
    return queue[0] if queue else None


def pending_queue_stuck_rows(
    *,
    path: Path = DEFAULT_PENDING_PATH,
    now: datetime | None = None,
    max_age_hours: float = WORKFLOW_DISPATCH_QUEUE_STUCK_HOURS,
) -> list[dict[str, Any]]:
    now = now or datetime.now(UTC)
    cutoff = now - timedelta(hours=max_age_hours)
    stuck: list[dict[str, Any]] = []
    store = _load_pending(path)
    for workflow_file, raw in (store.get("workflows") or {}).items():
        for row in _migrate_workflow_queue(raw):
            at = _parse_iso(str(row.get("enqueued_at") or ""))
            if at is None or at > cutoff:
                continue
            stuck.append({**row, "workflow": workflow_file})
    return stuck


def _parse_iso(value: str) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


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
    active: list[dict[str, Any]] = []
    for row in runs:
        run_id = row.get("id")
        if exclude is not None and run_id is not None and int(run_id) == int(exclude):
            continue
        active.append(row)
    return active


def workflow_dispatch_busy(
    workflow_file: str,
    *,
    repo: str | None = None,
    token: str | None = None,
    exclude_run_id: int | None = None,
) -> bool:
    return bool(
        active_or_queued_runs(workflow_file, repo=repo, token=token, exclude_run_id=exclude_run_id)
    )


def _raw_dispatch_workflow(
    workflow_file: str,
    inputs: dict[str, str],
    *,
    ref: str,
    repo: str | None,
    token: str | None,
) -> None:
    from value_investor.ops_monitor import dispatch_workflow

    dispatch_workflow(
        workflow_file,
        ref=ref,
        inputs=inputs,
        repo=repo,
        token=token,
        coalesce=False,
    )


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
    blocked = workflow_dispatch_blocked_reason()
    if blocked:
        logger.info("Skipping coalesced workflow dispatch: %s", blocked)
        return {
            "action": "skipped",
            "workflow": workflow_file,
            "coalesced": uses_dispatch_coalesce(workflow_file),
            "reason": blocked,
            "source": source,
        }
    token = token or resolve_github_api_token()
    if not uses_dispatch_coalesce(workflow_file):
        _raw_dispatch_workflow(workflow_file, normalized, ref=ref, repo=repo, token=token)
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
            "queue_depth": queued.get("queue_depth"),
        }

    _raw_dispatch_workflow(workflow_file, normalized, ref=ref, repo=repo, token=token)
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
    """Dispatch the queue head when the lane is idle; remaining rows stay queued."""
    workflow_file = workflow_file.strip()
    blocked = workflow_dispatch_blocked_reason()
    if blocked:
        logger.info("Skipping flush workflow dispatch: %s", blocked)
        return {
            "action": "skipped",
            "workflow": workflow_file,
            "reason": blocked,
            "source": source,
        }
    token = token or resolve_github_api_token()
    if workflow_dispatch_busy(workflow_file, repo=repo, token=token, exclude_run_id=exclude_run_id):
        queue = list_pending_queue(workflow_file, path=pending_path)
        active = active_or_queued_runs(
            workflow_file, repo=repo, token=token, exclude_run_id=exclude_run_id
        )
        return {
            "action": "skipped",
            "workflow": workflow_file,
            "reason": "lane_busy",
            "active_run_id": (active[0].get("id") if active else None),
            "pending": queue[0] if queue else None,
            "queue_depth": len(queue),
        }

    pending = pop_pending_request(workflow_file, path=pending_path)
    if not pending:
        return {"action": "none", "workflow": workflow_file, "reason": "no_pending"}

    inputs = dict(pending.get("inputs") or {})
    _raw_dispatch_workflow(workflow_file, inputs, ref=ref, repo=repo, token=token)
    remaining = list_pending_queue(workflow_file, path=pending_path)
    return {
        "action": "dispatched",
        "workflow": workflow_file,
        "coalesced": True,
        "inputs": inputs,
        "source": source,
        "flushed_from": pending,
        "queue_depth": len(remaining),
    }


def flush_idle_serial_workflow_dispatches(
    *,
    source: str = "ops_monitor_flush",
    ref: str = "main",
    repo: str | None = None,
    token: str | None = None,
    pending_path: Path = DEFAULT_PENDING_PATH,
) -> list[dict[str, Any]]:
    """Flush each serial lane whose queue is non-empty and GitHub shows idle."""
    results: list[dict[str, Any]] = []
    store = _load_pending(pending_path)
    for workflow_file in sorted((store.get("workflows") or {}).keys()):
        if workflow_file not in SERIAL_COALESCE_WORKFLOWS:
            continue
        if not list_pending_queue(workflow_file, path=pending_path):
            continue
        results.append(
            flush_pending_workflow_dispatch(
                workflow_file,
                source=source,
                ref=ref,
                repo=repo,
                token=token,
                pending_path=pending_path,
            )
        )
    return results


__all__ = [
    "COALESCE_PROXY_WORKFLOW",
    "DEFAULT_PENDING_PATH",
    "SERIAL_COALESCE_WORKFLOWS",
    "WORKFLOW_DISPATCH_QUEUE_STUCK_HOURS",
    "WORKFLOW_DISPATCH_QUEUE_STUCK_TITLE",
    "active_or_queued_runs",
    "coalesced_dispatch_workflow",
    "dispatch_priority",
    "flush_idle_serial_workflow_dispatches",
    "flush_pending_workflow_dispatch",
    "list_pending_queue",
    "list_pending_request",
    "merge_pending_request",
    "merge_pending_stores",
    "normalize_workflow_inputs",
    "pending_queue_stuck_rows",
    "pending_request_signature",
    "pop_pending_request",
    "reconcile_pending_with_remote",
    "uses_dispatch_coalesce",
    "workflow_dispatch_busy",
]
