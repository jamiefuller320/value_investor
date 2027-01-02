"""Narrow engineering-agent re-dispatch when a pr_open branch fails pytest only in tests."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from value_investor.ci_fix_tasks import (
    build_allowed_paths_for_failures,
    parse_docs_write_guard_paths,
    parse_pytest_failures_from_log,
    pytest_node_id,
)
from value_investor.engineering_queue import IN_FLIGHT_STATUS
from value_investor.engineering_tasks import COMMITTED_TASKS_PATH, load_engineering_tasks
from value_investor.storage import write_json

ENG_BRANCH_RE = re.compile(r"^cursor/eng-[0-9]{8}-[0-9]{2}-1de3$")

_MAIN_CI_WORKFLOWS = ("ci.yml", "ci-main-nightly.yml")

HEAL_INELIGIBLE_REASONS = frozenset(
    {
        "fails_on_main",
        "not_engineering_branch",
        "not_pytest_only",
        "not_docs_write_guard_only",
        "failures_outside_tests",
        "no_pr_open_task",
        "missing_task_id",
    }
)


def resolve_pr_open_task_id(
    *,
    branch: str,
    tasks_path: Path = COMMITTED_TASKS_PATH,
) -> str | None:
    """Task id for a pr_open engineering branch, if any."""
    branch = str(branch or "").strip()
    if not ENG_BRANCH_RE.match(branch):
        return None
    for row in load_engineering_tasks(tasks_path).get("tasks") or []:
        if str(row.get("branch_name") or "").strip() != branch:
            continue
        if str(row.get("status") or "") != IN_FLIGHT_STATUS:
            continue
        task_id = str(row.get("id") or "")
        return task_id or None
    return None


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
    if pytest_failures_test_only(pytest_failures) and pytest_failures:
        pass
    else:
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
    if head_sha and str(prior.get("head_sha") or "") == head_sha and prior.get("dispatched"):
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


def pytest_failures_all_on_main(
    pytest_failures: list[dict[str, str]],
    main_node_ids: set[str],
) -> bool:
    """True when every failing node id also appears in main's CI failure set."""
    if not pytest_failures or not main_node_ids:
        return False
    nodes = {pytest_node_id(row) for row in pytest_failures}
    nodes.discard("")
    return bool(nodes) and nodes <= main_node_ids


def docs_write_guard_paths_all_on_main(
    pr_paths: list[str],
    main_paths: set[str],
) -> bool:
    """True when every PR guard path is also seen on latest main CI."""
    if not pr_paths or not main_paths:
        return False
    normalized = {str(path).strip().removeprefix("./") for path in pr_paths if str(path).strip()}
    return bool(normalized) and normalized <= main_paths


def fetch_main_head_docs_write_guard_paths(
    *,
    repo: str,
    token: str,
    api_get: Any | None = None,
    job_log_text: Any | None = None,
    budget_limit: int = 8,
) -> set[str] | None:
    """Committed docs/ paths from write guard on latest main CI, or empty when green."""
    from value_investor.ops_monitor import github_actions_job_log_text, github_api_get
    from value_investor.workflow_run_health import (
        _ApiBudget,
        fetch_run_jobs_and_log,
        fetch_workflow_run_list,
    )

    api_get = api_get or github_api_get
    job_log_text = job_log_text or github_actions_job_log_text
    budget = _ApiBudget(limit=budget_limit)
    owner, name = repo.split("/", 1)
    try:
        ref = api_get(f"/repos/{owner}/{name}/git/ref/heads/main", token=token)
        main_sha = str((ref or {}).get("object", {}).get("sha") or "").strip()
    except (OSError, ValueError, RuntimeError):
        return None
    if not main_sha:
        return None

    candidates: list[dict[str, Any]] = []
    for workflow_file in _MAIN_CI_WORKFLOWS:
        try:
            runs = fetch_workflow_run_list(
                workflow_file,
                repo=repo,
                token=token,
                budget=budget,
                api_get=api_get,
                per_page=5,
            )
        except RuntimeError:
            continue
        for row in runs:
            if str(row.get("head_sha") or "") != main_sha:
                continue
            if str(row.get("status") or "").lower() != "completed":
                continue
            candidates.append(row)
    if not candidates:
        return None

    latest = max(candidates, key=lambda row: str(row.get("created_at") or ""))
    conclusion = str(latest.get("conclusion") or "").lower()
    if conclusion == "success":
        return set()
    if conclusion not in {"failure", "cancelled", "timed_out"}:
        return None

    run_id = latest.get("id")
    if run_id is None:
        return None
    try:
        _, log_text = fetch_run_jobs_and_log(
            int(run_id),
            repo=repo,
            token=token,
            budget=budget,
            api_get=api_get,
            job_log_text=job_log_text,
        )
    except (OSError, ValueError, RuntimeError):
        return None
    return set(parse_docs_write_guard_paths(log_text))


def docs_write_guard_also_fail_on_main(
    guard_paths: list[str],
    *,
    repo: str | None = None,
    token: str | None = None,
    main_paths: set[str] | None = None,
) -> tuple[bool, str]:
    """Return (skip_heal, detail) when PR guard paths match a main CI write-guard break."""
    if main_paths is None:
        if not repo or not token:
            return False, "main_lookup_unavailable"
        main_paths = fetch_main_head_docs_write_guard_paths(repo=repo, token=token)
    if main_paths is None:
        return False, "main_lookup_failed"
    if docs_write_guard_paths_all_on_main(guard_paths, main_paths):
        return True, "fails_on_main"
    return False, "pr_specific_docs_write_guard"


def fetch_main_head_pytest_node_ids(
    *,
    repo: str,
    token: str,
    api_get: Any | None = None,
    job_log_text: Any | None = None,
    budget_limit: int = 8,
) -> set[str] | None:
    """Pytest node ids from the latest completed CI/Main Nightly on current main HEAD.

    Returns an empty set when main HEAD CI is green, ``None`` when lookup failed.
    """
    from value_investor.ops_monitor import github_actions_job_log_text, github_api_get
    from value_investor.workflow_run_health import (
        _ApiBudget,
        fetch_run_jobs_and_log,
        fetch_workflow_run_list,
    )

    api_get = api_get or github_api_get
    job_log_text = job_log_text or github_actions_job_log_text
    budget = _ApiBudget(limit=budget_limit)
    owner, name = repo.split("/", 1)
    try:
        ref = api_get(f"/repos/{owner}/{name}/git/ref/heads/main", token=token)
        main_sha = str((ref or {}).get("object", {}).get("sha") or "").strip()
    except (OSError, ValueError, RuntimeError):
        return None
    if not main_sha:
        return None

    candidates: list[dict[str, Any]] = []
    for workflow_file in _MAIN_CI_WORKFLOWS:
        try:
            runs = fetch_workflow_run_list(
                workflow_file,
                repo=repo,
                token=token,
                budget=budget,
                api_get=api_get,
                per_page=5,
            )
        except RuntimeError:
            continue
        for row in runs:
            if str(row.get("head_sha") or "") != main_sha:
                continue
            if str(row.get("status") or "").lower() != "completed":
                continue
            candidates.append(row)
    if not candidates:
        return None

    def _created(row: dict[str, Any]) -> str:
        return str(row.get("created_at") or "")

    latest = max(candidates, key=_created)
    conclusion = str(latest.get("conclusion") or "").lower()
    if conclusion == "success":
        return set()
    if conclusion not in {"failure", "cancelled", "timed_out"}:
        return None

    run_id = latest.get("id")
    if run_id is None:
        return None
    try:
        _, log_text = fetch_run_jobs_and_log(
            int(run_id),
            repo=repo,
            token=token,
            budget=budget,
            api_get=api_get,
            job_log_text=job_log_text,
        )
    except (OSError, ValueError, RuntimeError):
        return None
    return {pytest_node_id(row) for row in parse_pytest_failures_from_log(log_text)}


def pytest_failures_also_fail_on_main(
    pytest_failures: list[dict[str, str]],
    *,
    repo: str | None = None,
    token: str | None = None,
    main_node_ids: set[str] | None = None,
) -> tuple[bool, str]:
    """Return (skip_heal, detail) when failures belong to a main CI break."""
    if main_node_ids is None:
        if not repo or not token:
            return False, "main_lookup_unavailable"
        main_node_ids = fetch_main_head_pytest_node_ids(repo=repo, token=token)
    if main_node_ids is None:
        return False, "main_lookup_failed"
    if pytest_failures_all_on_main(pytest_failures, main_node_ids):
        return True, "fails_on_main"
    return False, "pr_specific_failures"


def record_pr_ci_test_heal_skip(
    *,
    task_id: str,
    reason: str,
    head_sha: str | None,
    tasks_path: Path = COMMITTED_TASKS_PATH,
    apply: bool = True,
    detail: str | None = None,
) -> None:
    data = load_engineering_tasks(tasks_path)
    tasks = list(data.get("tasks") or [])
    for i, row in enumerate(tasks):
        if str(row.get("id") or "") != task_id:
            continue
        evidence = dict(row.get("evidence") or {})
        evidence["pr_ci_test_heal_skip"] = {
            "at": datetime.now(UTC).isoformat(),
            "reason": reason,
            "head_sha": head_sha,
            "detail": detail,
        }
        row = dict(row)
        row["evidence"] = evidence
        tasks[i] = row
        break
    data["tasks"] = tasks
    if apply:
        write_json(tasks_path, data, compact=False)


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
