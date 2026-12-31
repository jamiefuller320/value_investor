"""Narrow engineering-agent re-dispatch when a pr_open branch fails pytest only in tests."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from value_investor.ci_fix_tasks import build_allowed_paths_for_failures
from value_investor.engineering_queue import IN_FLIGHT_STATUS
from value_investor.engineering_tasks import COMMITTED_TASKS_PATH, load_engineering_tasks
from value_investor.storage import write_json

ENG_BRANCH_RE = re.compile(r"^cursor/eng-[0-9]{8}-[0-9]{2}-1de3$")


def pytest_failures_test_only(pytest_failures: list[dict[str, str]]) -> bool:
    if not pytest_failures:
        return False
    for row in pytest_failures:
        path = str(row.get("test_path") or "").strip()
        if not path.startswith("tests/"):
            return False
    return True


def eligible_pr_ci_test_heal(
    *,
    branch: str,
    diagnosis_kinds: list[str],
    pytest_failures: list[dict[str, str]],
    tasks_path: Path = COMMITTED_TASKS_PATH,
) -> tuple[bool, str, str | None]:
    """Return (eligible, reason, task_id)."""
    branch = str(branch or "").strip()
    if not ENG_BRANCH_RE.match(branch):
        return False, "not_engineering_branch", None
    kinds = [str(k) for k in diagnosis_kinds]
    if kinds != ["pytest"]:
        return False, "not_pytest_only", None
    if not pytest_failures_test_only(pytest_failures):
        return False, "failures_outside_tests", None
    data = load_engineering_tasks(tasks_path)
    task_row = next(
        (
            row
            for row in data.get("tasks") or []
            if str(row.get("branch_name") or "").strip() == branch
            and str(row.get("status") or "") == IN_FLIGHT_STATUS
        ),
        None,
    )
    if not isinstance(task_row, dict):
        return False, "no_pr_open_task", None
    task_id = str(task_row.get("id") or "")
    if not task_id:
        return False, "missing_task_id", None
    return True, "ok", task_id


def _merge_allowed_paths(existing: list[str], extra: list[str]) -> list[str]:
    seen = {str(p).strip() for p in existing if str(p).strip()}
    out = [str(p).strip() for p in existing if str(p).strip()]
    for path in extra:
        normalized = str(path).strip()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        out.append(normalized)
    return out


def apply_pr_ci_test_heal_allowlist(
    *,
    task_id: str,
    pytest_failures: list[dict[str, str]],
    head_sha: str | None,
    tasks_path: Path = COMMITTED_TASKS_PATH,
    apply: bool = True,
) -> dict[str, Any]:
    """Expand allowed_paths for a pr_open task to cover failing tests (and inferred src)."""
    data = load_engineering_tasks(tasks_path)
    tasks = list(data.get("tasks") or [])
    idx = next(
        (i for i, row in enumerate(tasks) if str(row.get("id") or "") == task_id),
        None,
    )
    if idx is None:
        return {"applied": False, "reason": "task_not_found", "task_id": task_id}
    row = dict(tasks[idx])
    evidence = dict(row.get("evidence") or {})
    prior = evidence.get("pr_ci_test_heal") or {}
    if (
        head_sha
        and str(prior.get("head_sha") or "") == head_sha
        and prior.get("dispatched")
    ):
        return {
            "applied": False,
            "reason": "already_dispatched_for_head",
            "task_id": task_id,
            "head_sha": head_sha,
        }
    extra = build_allowed_paths_for_failures(pytest_failures)
    row["allowed_paths"] = _merge_allowed_paths(list(row.get("allowed_paths") or []), extra)
    now = datetime.now(UTC).isoformat()
    evidence["pr_ci_test_heal"] = {
        "at": now,
        "head_sha": head_sha,
        "pytest_failures": pytest_failures[:12],
        "paths_added": extra,
        "dispatched": False,
    }
    row["evidence"] = evidence
    tasks[idx] = row
    data["tasks"] = tasks
    if apply:
        write_json(tasks_path, data, compact=False)
    return {
        "applied": apply,
        "reason": "allowlist_expanded",
        "task_id": task_id,
        "paths_added": extra,
        "head_sha": head_sha,
    }


def mark_pr_ci_test_heal_dispatched(
    *,
    task_id: str,
    head_sha: str | None,
    tasks_path: Path = COMMITTED_TASKS_PATH,
    apply: bool = True,
) -> None:
    data = load_engineering_tasks(tasks_path)
    tasks = list(data.get("tasks") or [])
    for i, row in enumerate(tasks):
        if str(row.get("id") or "") != task_id:
            continue
        evidence = dict(row.get("evidence") or {})
        block = dict(evidence.get("pr_ci_test_heal") or {})
        block["dispatched"] = True
        block["dispatched_at"] = datetime.now(UTC).isoformat()
        if head_sha:
            block["head_sha"] = head_sha
        evidence["pr_ci_test_heal"] = block
        row = dict(row)
        row["evidence"] = evidence
        tasks[i] = row
        break
    data["tasks"] = tasks
    if apply:
        write_json(tasks_path, data, compact=False)