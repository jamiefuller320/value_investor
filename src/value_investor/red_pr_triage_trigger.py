"""Event-driven red-PR triage helpers (CI failure, dedupe with ci-pr-autofix)."""

from __future__ import annotations

import json
import logging
import os
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from value_investor.engineering_tasks import COMMITTED_TASKS_PATH

logger = logging.getLogger(__name__)

CI_PR_AUTOFIX_WORKFLOW = "ci-pr-autofix.yml"
CI_PR_AUTOFIX_WORKFLOW_NAME = "CI PR Autofix"
DEFAULT_SETTLE_SECONDS = 60
DEFAULT_WAIT_AUTOFIX_SECONDS = 900
DEFAULT_POLL_INTERVAL_SECONDS = 15

RED_PR_TRIAGE_DISPATCH_EVENT = "red-pr-triage"


def main_engineering_tasks_snapshot_path(dest: Path | None = None) -> Path:
    """Write ``docs/data/engineering_tasks.json`` from ``origin/main`` to a temp file."""
    out = dest or Path("/tmp/main_engineering_tasks.json")
    payload = subprocess.check_output(
        ["git", "show", "origin/main:docs/data/engineering_tasks.json"],
        stderr=subprocess.STDOUT,
    )
    out.write_bytes(payload)
    return out


def heal_already_recorded_for_head(
    *,
    branch: str,
    head_sha: str,
    tasks_path: Path = COMMITTED_TASKS_PATH,
) -> bool:
    """True when main task JSON already marks pr_ci_test_heal for this head."""
    from value_investor.pr_ci_test_heal import ENG_BRANCH_RE, resolve_pr_open_task_id

    head_sha = str(head_sha or "").strip()
    branch = str(branch or "").strip()
    if not head_sha or not ENG_BRANCH_RE.match(branch):
        return False
    task_id = resolve_pr_open_task_id(branch=branch, tasks_path=tasks_path)
    if not task_id:
        return False
    try:
        from value_investor.engineering_tasks import load_engineering_tasks

        data = load_engineering_tasks(tasks_path)
        row = next(
            (r for r in data.get("tasks") or [] if str(r.get("id") or "") == task_id),
            None,
        )
    except (OSError, ValueError, TypeError):
        return False
    if not isinstance(row, dict):
        return False
    evidence = row.get("evidence") if isinstance(row.get("evidence"), dict) else {}
    block = evidence.get("pr_ci_test_heal") if isinstance(evidence.get("pr_ci_test_heal"), dict) else {}
    return (
        bool(block.get("dispatched"))
        and str(block.get("head_sha") or "").strip() == head_sha
    )


def wait_for_ci_pr_autofix_after_ci(
    *,
    branch: str,
    ci_run_created_at: str,
    repo: str | None = None,
    timeout_seconds: float = DEFAULT_WAIT_AUTOFIX_SECONDS,
    poll_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS,
    sleep_fn: Any = time.sleep,
) -> str | None:
    """Poll until the ci-pr-autofix run for this CI failure completes; return its conclusion."""
    resolved_repo = repo or os.environ.get("GITHUB_REPOSITORY", "").strip()
    if not resolved_repo:
        logger.warning("wait_for_ci_pr_autofix: GITHUB_REPOSITORY unset")
        return None
    deadline = time.monotonic() + max(0.0, timeout_seconds)
    min_created = str(ci_run_created_at or "").strip()
    branch = str(branch or "").strip()
    seen_id: int | None = None
    while time.monotonic() < deadline:
        cmd = [
            "gh",
            "run",
            "list",
            "--repo",
            resolved_repo,
            "--workflow",
            CI_PR_AUTOFIX_WORKFLOW,
            "--branch",
            branch,
            "--limit",
            "5",
            "--json",
            "databaseId,conclusion,status,createdAt,event",
        ]
        try:
            raw = subprocess.check_output(cmd, stderr=subprocess.STDOUT, text=True)
            runs = json.loads(raw)
        except (subprocess.CalledProcessError, json.JSONDecodeError, OSError) as exc:
            logger.warning("wait_for_ci_pr_autofix: gh list failed: %s", exc)
            sleep_fn(poll_interval_seconds)
            continue
        candidate = None
        for row in runs:
            if str(row.get("event") or "") != "workflow_run":
                continue
            created = str(row.get("createdAt") or "")
            if min_created and created < min_created:
                continue
            candidate = row
            break
        if candidate is None:
            sleep_fn(poll_interval_seconds)
            continue
        run_id = int(candidate.get("databaseId") or 0)
        status = str(candidate.get("status") or "").strip().lower()
        conclusion = str(candidate.get("conclusion") or "").strip().lower()
        if run_id and run_id != seen_id:
            seen_id = run_id
            logger.info(
                "wait_for_ci_pr_autofix: tracking run %s status=%s conclusion=%s",
                run_id,
                status,
                conclusion,
            )
        if status == "completed":
            return conclusion or "unknown"
        sleep_fn(poll_interval_seconds)
    return None


def dispatch_red_pr_triage_repository_event(
    *,
    branch: str,
    head_sha: str,
    pr_number: int | None,
    ci_run_id: int | None = None,
    autofix_dispatched_heal: bool = False,
    repo: str | None = None,
    token: str | None = None,
) -> bool:
    """Fire ``repository_dispatch`` for the red-pr-triage workflow."""
    resolved_repo = repo or os.environ.get("GITHUB_REPOSITORY", "").strip()
    if not resolved_repo:
        return False
    token = token or os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
    if not token:
        return False
    payload: dict[str, Any] = {
        "branch": branch,
        "head_sha": head_sha,
        "pr_number": pr_number,
        "ci_run_id": ci_run_id,
        "autofix_dispatched_heal": autofix_dispatched_heal,
    }
    client_payload = json.dumps(payload)
    cmd = [
        "gh",
        "api",
        "--method",
        "POST",
        f"repos/{resolved_repo}/dispatches",
        "-f",
        f"event_type={RED_PR_TRIAGE_DISPATCH_EVENT}",
        "-f",
        f"client_payload={client_payload}",
    ]
    env = {**os.environ, "GH_TOKEN": token, "GITHUB_TOKEN": token}
    try:
        subprocess.run(cmd, check=True, env=env, capture_output=True, text=True)
        return True
    except subprocess.CalledProcessError as exc:
        logger.warning("dispatch_red_pr_triage failed: %s", exc.stderr or exc)
        return False


def run_event_driven_red_prs_triage(
    *,
    branch: str,
    head_sha: str | None,
    pr_number: int | None,
    apply: bool = False,
    tasks_path: Path = COMMITTED_TASKS_PATH,
    repo: str | None = None,
    token: str | None = None,
    ci_run_created_at: str | None = None,
    wait_for_autofix: bool = True,
) -> dict[str, Any]:
    """Settle, optionally wait for ci-pr-autofix, then triage one PR (or branch)."""
    from value_investor.red_prs_triage import (
        patch_ops_status_red_prs_triage,
        run_red_prs_triage,
    )

    time.sleep(max(0, DEFAULT_SETTLE_SECONDS))
    if wait_for_autofix and ci_run_created_at:
        wait_for_ci_pr_autofix_after_ci(
            branch=branch,
            ci_run_created_at=ci_run_created_at,
            repo=repo,
        )
    pr_filter = frozenset({int(pr_number)}) if pr_number is not None else None
    branch_filter = frozenset({branch}) if branch else None
    report = run_red_prs_triage(
        tasks_path=tasks_path,
        repo=repo,
        token=token,
        apply=apply,
        only_pr_numbers=pr_filter,
        only_branches=branch_filter,
    )
    if apply:
        patch_ops_status_red_prs_triage(report)
    return report.to_dict()


__all__ = [
    "CI_PR_AUTOFIX_WORKFLOW",
    "RED_PR_TRIAGE_DISPATCH_EVENT",
    "DEFAULT_SETTLE_SECONDS",
    "DEFAULT_WAIT_AUTOFIX_SECONDS",
    "dispatch_red_pr_triage_repository_event",
    "heal_already_recorded_for_head",
    "main_engineering_tasks_snapshot_path",
    "run_event_driven_red_prs_triage",
    "wait_for_ci_pr_autofix_after_ci",
]