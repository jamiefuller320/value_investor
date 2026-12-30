"""Owner surfacing (PR8) for tier-0 workflow_run_health registry rows."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from value_investor.storage import read_json, write_json
from value_investor.ui_state_reconciliation import local_date_for_timezone
from value_investor.workflow_run_health import (
    MAIN_WORKFLOW_FAILED_PREFIX,
    WORKFLOW_FAILURE_STREAK_PREFIX,
    load_workflow_run_health,
)
from value_investor.workflow_run_health import STORE_FILENAME as REGISTRY_FILENAME

HUB_STORE_FILENAME = "workflow_run_health_hub.json"
SOURCE = "workflow_run_health"
TASK_REF = "gha:main-ci-red"
TASK_FAMILY = "main-ci-red"
TITLE = "Tier-0 main workflow failures (registry)"
DEFAULT_TIMEZONE = "Europe/London"
SCHEMA_VERSION = 1


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _stable_id(*parts: str) -> str:
    raw = "|".join(str(p or "").strip() for p in parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def is_registry_workflow_fail_finding(title: str) -> bool:
    title = str(title or "")
    return title.startswith(MAIN_WORKFLOW_FAILED_PREFIX) or title.startswith(
        WORKFLOW_FAILURE_STREAK_PREFIX
    )


def registry_workflow_fail_rows(findings: list[Any]) -> list[Any]:
    """OpsFinding rows for workflow_run_health registry fail severities."""
    out = []
    for row in findings:
        title = row.title if hasattr(row, "title") else str(row.get("title") or "")
        sev = row.severity if hasattr(row, "severity") else str(row.get("severity") or "")
        if sev == "fail" and is_registry_workflow_fail_finding(title):
            out.append(row)
    return out


def _row_fixed(row: Any) -> bool:
    return bool(row.fixed if hasattr(row, "fixed") else row.get("fixed"))


def split_registry_open_and_fixed(findings: list[Any]) -> tuple[list[Any], list[Any]]:
    rows = registry_workflow_fail_rows(findings)
    open_rows = [r for r in rows if not _row_fixed(r)]
    fixed_rows = [r for r in rows if _row_fixed(r)]
    return open_rows, fixed_rows


def registry_email_highlight_rows(findings: list[Any]) -> tuple[list[Any], list[Any]]:
    """D1 + PR8: tier-0 registry fails for email (still open vs fixed this pass)."""
    return split_registry_open_and_fixed(findings)


def _finding_map(findings: list[Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for row in findings:
        title = row.title if hasattr(row, "title") else str(row.get("title") or "")
        if title:
            out[title] = row
    return out


def build_registry_hub_items_from_store(
    store: dict[str, Any],
    *,
    findings: list[Any] | None = None,
) -> list[dict[str, Any]]:
    """One hub row per tier-0 workflow with unresolved failures in the registry."""
    findings = findings or []
    by_title = _finding_map(findings)
    items: list[dict[str, Any]] = []
    for workflow_file, row in (store.get("workflows") or {}).items():
        if not isinstance(row, dict):
            continue
        unresolved = int(row.get("unresolved_failures") or 0)
        if unresolved <= 0:
            continue
        display = str(row.get("name") or workflow_file)
        main_title = f"{MAIN_WORKFLOW_FAILED_PREFIX} {display}"
        streak_title = f"{WORKFLOW_FAILURE_STREAK_PREFIX} {display}"
        main_f = by_title.get(main_title)
        streak_f = by_title.get(streak_title)
        fixed = bool(main_f and _row_fixed(main_f)) or bool(streak_f and _row_fixed(streak_f))
        action = None
        if main_f is not None:
            action = (
                main_f.action_taken
                if hasattr(main_f, "action_taken")
                else main_f.get("action_taken")
            )
        status = "fixed_in_pass" if fixed else "open"
        items.append(
            {
                "workflow_file": workflow_file,
                "display_name": display,
                "unresolved_failures": unresolved,
                "status": status,
                "rca_class": row.get("rca_class"),
                "signature_key": row.get("signature_key"),
                "latest_failure_run_id": row.get("latest_failure_run_id"),
                "latest_failure_url": row.get("latest_failure_url"),
                "main_fail_title": main_title,
                "streak_title": streak_title,
                "action_taken": action,
            }
        )
    items.sort(key=lambda r: (r.get("status") != "open", r.get("display_name") or ""))
    return items


def refresh_workflow_run_health_hub(
    findings: list[Any],
    *,
    data_dir: Path | None = None,
    now: datetime | None = None,
    timezone: str = DEFAULT_TIMEZONE,
) -> dict[str, Any]:
    """Persist hub snapshot for Daily hub builder (open vs fixed_in_pass)."""
    data_dir = Path(data_dir or Path("docs/data"))
    now = now or _utcnow()
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    local_date = local_date_for_timezone(now=now, timezone=timezone)
    stamp = now.astimezone(UTC).isoformat().replace("+00:00", "Z")
    store = load_workflow_run_health(data_dir) or {}
    items = build_registry_hub_items_from_store(store, findings=findings)
    open_n = sum(1 for row in items if row.get("status") == "open")
    fixed_n = sum(1 for row in items if row.get("status") == "fixed_in_pass")
    payload = {
        "schema_version": SCHEMA_VERSION,
        "timezone": timezone,
        "updated_at": stamp,
        "local_date": local_date,
        "open_count": open_n,
        "fixed_in_pass_count": fixed_n,
        "items": items,
    }
    data_dir.mkdir(parents=True, exist_ok=True)
    write_json(data_dir / HUB_STORE_FILENAME, payload, compact=False)
    return payload


def load_workflow_run_health_hub(data_dir: Path | None = None) -> dict[str, Any]:
    path = Path(data_dir or Path("docs/data")) / HUB_STORE_FILENAME
    if not path.is_file():
        return {}
    try:
        payload = read_json(path)
    except (OSError, ValueError, TypeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _hub_summary(items: list[dict[str, Any]]) -> str:
    if not items:
        return TITLE
    open_rows = [r for r in items if r.get("status") == "open"]
    fixed_rows = [r for r in items if r.get("status") == "fixed_in_pass"]
    lines = [
        f"{len(items)} tier-0 workflow(s) with unresolved main failures "
        f"({len(open_rows)} still open, {len(fixed_rows)} fixed/healing this ops pass)."
    ]
    for row in items[:8]:
        status = str(row.get("status") or "open")
        label = "OPEN" if status == "open" else "FIXED THIS PASS"
        wf = str(row.get("display_name") or row.get("workflow_file") or "?")
        rca = str(row.get("rca_class") or "unknown")
        url = str(row.get("latest_failure_url") or "").strip()
        bit = f"- [{label}] {wf} (rca={rca}, unresolved={row.get('unresolved_failures')})"
        if url:
            bit += f" {url}"
        action = str(row.get("action_taken") or "").strip()
        if action:
            bit += f" — {action}"
        lines.append(bit)
    if len(items) > 8:
        lines.append(f"- … +{len(items) - 8} more in {REGISTRY_FILENAME}")
    lines.append(f"Registry: docs/data/{REGISTRY_FILENAME}")
    return "\n".join(lines)


def _recommendation_for_hub(
    items: list[dict[str, Any]], *, priority: int, local_date: str
) -> dict[str, Any]:
    rid = f"rec-{_stable_id('wrh', TASK_REF, local_date)}"
    rationale = _hub_summary(items)
    open_n = sum(1 for r in items if r.get("status") == "open")
    options = [
        "Accept — observe-ack after reviewing open vs fixed-in-pass rows",
        "Discuss — escalate if recovery runs or ladder actions look wrong",
        "Use engineering queue / ci-fix for regression_ci on nightly",
    ]
    discuss_lines = [
        f"Discuss daily recommendation `{rid}` (`{TASK_REF}`):",
        "Tier-0 workflow_run_health registry surfacing (PR8).",
        rationale,
        "Suggested options:",
    ]
    for i, opt in enumerate(options, start=1):
        discuss_lines.append(f"{i}) {opt}")
    discuss_lines.append(f"Context: docs/data/{HUB_STORE_FILENAME} + docs/data/{REGISTRY_FILENAME}")
    summary = (
        "Review tier-0 main workflow failures from workflow_run_health. "
        f"{open_n} still open on the registry snapshot."
        if open_n
        else "All tier-0 registry rows marked fixed/healing this ops pass — confirm recovery."
    )
    return {
        "id": rid,
        "task_id": TASK_REF,
        "summary": summary,
        "rationale": rationale,
        "accept_action": {
            "kind": "focus-ack",
            "payload": {"focus_id": TASK_REF, "decision": "accept"},
        },
        "discuss_prompt": "\n".join(discuss_lines),
        "priority": priority,
        "options": options,
        "work_class": "surface",
        "task_family": TASK_FAMILY,
    }


def build_workflow_run_health_hub_items(
    *,
    data_dir: Path | None = None,
    closed_ids: set[str] | None = None,
    local_date: str,
    priority_start: int = 6,
    generated_at: str | None = None,
    findings: list[Any] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Daily hub task for tier-0 registry failures (gha:main-ci-red)."""
    closed_ids = closed_ids or set()
    if TASK_REF in closed_ids:
        return [], []
    hub = load_workflow_run_health_hub(data_dir)
    if str(hub.get("local_date") or "") != str(local_date) and not findings:
        return [], []
    items = list(hub.get("items") or [])
    if not items and findings is not None:
        registry = load_workflow_run_health(data_dir) or {}
        items = build_registry_hub_items_from_store(registry, findings=findings)
    if not items:
        return [], []
    open_n = sum(1 for r in items if r.get("status") == "open")
    title = TITLE if open_n else f"{TITLE} (healing this pass)"
    rec = _recommendation_for_hub(items, priority=priority_start, local_date=local_date)
    status = {
        "state": "waiting",
        "label": "Review open vs fixed-in-pass tier-0 failures",
        "next_steps": [
            "Open rows need follow-up if recovery does not clear the registry",
            "Fixed-in-pass rows should clear after the next green main run",
        ],
        "waiting_on": [
            {
                "kind": "automation",
                "ref": "workflow_run_health",
                "detail": "tier-0 registry + fix-authority ladder",
            }
        ],
        "ready": open_n > 0,
        "ready_reason": "open tier-0 registry failure(s)" if open_n else None,
        "blocked_reason": None if open_n else "healing — verify next workflow success on main",
        "updated_at": generated_at,
        "updated_by": "morning_builder",
    }
    task = {
        "task_ref": TASK_REF,
        "source": SOURCE,
        "work_class": "surface",
        "task_family": TASK_FAMILY,
        "priority": priority_start,
        "title": title,
        "summary": rec["rationale"],
        "sort_bucket": "tier0_ci",
        "closeable": True,
        "close_action": "daily-focus-ack",
        "close_payload": {"focus_id": TASK_REF, "decision": "accept"},
        "href": "#automation/daily",
        "recommendation_id": rec["id"],
        "status": status,
        "closed": False,
        "prefer_discuss": open_n > 0,
        "workflow_run_health": {
            "local_date": local_date,
            "open_count": open_n,
            "fixed_in_pass_count": sum(1 for r in items if r.get("status") == "fixed_in_pass"),
            "items": items,
        },
    }
    return [task], [rec]


__all__ = [
    "HUB_STORE_FILENAME",
    "SOURCE",
    "TASK_FAMILY",
    "TASK_REF",
    "TITLE",
    "build_registry_hub_items_from_store",
    "build_workflow_run_health_hub_items",
    "is_registry_workflow_fail_finding",
    "load_workflow_run_health_hub",
    "refresh_workflow_run_health_hub",
    "registry_email_highlight_rows",
    "registry_workflow_fail_rows",
    "split_registry_open_and_fixed",
]
