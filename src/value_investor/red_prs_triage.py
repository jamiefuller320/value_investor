"""Triage open pull requests with failing CI: classify why not auto-fixed and act."""

from __future__ import annotations

import json
import logging
import re
import subprocess
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from value_investor.ci_fix_tasks import (
    build_allowed_paths_for_docs_write_guard,
    build_allowed_paths_for_failures,
    draft_ci_fix_docs_write_guard_task,
    draft_ci_fix_task,
)
from value_investor.ci_pr_autofix import (
    PrCiDiagnosis,
    assess_no_autofix_followup,
    diagnose_pr_ci_failure,
)
from value_investor.engineering_queue import is_engineering_branch
from value_investor.engineering_tasks import (
    COMMITTED_TASKS_PATH,
    TERMINAL_TASK_STATUSES,
    load_engineering_tasks,
)
from value_investor.pr_ci_test_heal import (
    ENG_BRANCH_RE,
    HEAL_INELIGIBLE_REASONS,
    eligible_pr_ci_test_heal,
    fetch_main_head_docs_write_guard_paths,
    fetch_main_head_pytest_node_ids,
    pytest_failures_also_fail_on_main,
    resolve_pr_open_task_id,
)
from value_investor.pr_green import evaluate_pr_green
from value_investor.project_traffic import (
    _can_request_fix,
    _traffic_policy,
    fetch_latest_failed_ci_context,
    get_traffic_control_state,
    post_pr_comment,
)
from value_investor.storage import read_json, write_json

logger = logging.getLogger(__name__)

RED_PRS_TRIAGE_TITLE = "Red PRs triage"
RED_PRS_TRIAGE_STORE = "red_prs_triage.json"
PROPOSE_COMMENT_HEADING = "## Red PR triage (ops-monitor)"
_AUTOFIX_COMMENT_HEADING = "## CI monitoring"
_HEAD_SHA_RE = re.compile(r"head[_\s]*sha[:\s]*`([0-9a-f]{7,40})`", re.IGNORECASE)

WhyNotAutofixed = Literal[
    "autofix_never_ran",
    "autofix_declined",
    "heal_skipped",
    "heal_dispatched_still_red",
    "fails_on_main",
    "non_engineering_branch",
    "budget_or_attempts_exhausted",
    "flaky_suspected",
    "unknown",
]

ActionLane = Literal["initiate", "propose", "none"]


@dataclass
class RedPrTriageRow:
    pr_number: int
    branch: str
    head_sha: str
    draft: bool
    failing_checks: list[str]
    diagnosis_kinds: list[str] = field(default_factory=list)
    why_not_autofixed: WhyNotAutofixed = "unknown"
    why_detail: str = ""
    lane: ActionLane = "none"
    task_id: str | None = None
    main_ci_fix_task_ids: list[str] = field(default_factory=list)
    proposed_files: list[str] = field(default_factory=list)
    action_taken: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "pr_number": self.pr_number,
            "branch": self.branch,
            "head_sha": self.head_sha,
            "draft": self.draft,
            "failing_checks": list(self.failing_checks),
            "diagnosis_kinds": list(self.diagnosis_kinds),
            "why_not_autofixed": self.why_not_autofixed,
            "why_detail": self.why_detail,
            "lane": self.lane,
            "task_id": self.task_id,
            "main_ci_fix_task_ids": list(self.main_ci_fix_task_ids),
            "proposed_files": list(self.proposed_files),
            "action_taken": self.action_taken,
        }


@dataclass
class RedPrsTriageReport:
    run_at: str
    red_count: int
    rows: list[RedPrTriageRow] = field(default_factory=list)
    actions: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_at": self.run_at,
            "red_count": self.red_count,
            "rows": [row.to_dict() for row in self.rows],
            "actions": list(self.actions),
        }


def red_prs_triage_snapshot_for_ops(report: RedPrsTriageReport) -> dict[str, Any]:
    """Compact slice persisted in docs/data/ops_status.json."""
    initiate = sum(1 for row in report.rows if row.lane == "initiate")
    propose = sum(1 for row in report.rows if row.lane == "propose")
    return {
        "run_at": report.run_at,
        "red_count": report.red_count,
        "initiate_count": initiate,
        "propose_count": propose,
        "rows": [row.to_dict() for row in report.rows[:24]],
    }


def _utcnow() -> datetime:
    return datetime.now(UTC)


def load_red_prs_triage_store(data_dir: Path | None = None) -> dict[str, Any]:
    path = Path(data_dir or "docs/data") / RED_PRS_TRIAGE_STORE
    if not path.is_file():
        return {"flake_reruns": {}}
    try:
        payload = read_json(path)
    except (OSError, ValueError, TypeError):
        return {"flake_reruns": {}}
    if not isinstance(payload, dict):
        return {"flake_reruns": {}}
    if not isinstance(payload.get("flake_reruns"), dict):
        payload["flake_reruns"] = {}
    return payload


def save_red_prs_triage_store(
    store: dict[str, Any],
    *,
    data_dir: Path | None = None,
    apply: bool = True,
) -> None:
    if not apply:
        return
    data_dir = Path(data_dir or "docs/data")
    data_dir.mkdir(parents=True, exist_ok=True)
    store = dict(store)
    store["updated_at"] = _utcnow().isoformat().replace("+00:00", "Z")
    write_json(data_dir / RED_PRS_TRIAGE_STORE, store, compact=False)


def flake_rerun_key(pr_number: int, head_sha: str) -> str:
    return f"{int(pr_number)}:{str(head_sha or '').strip()}"


def flake_rerun_already_recorded(
    store: dict[str, Any],
    *,
    pr_number: int,
    head_sha: str,
) -> bool:
    reruns = store.get("flake_reruns")
    if not isinstance(reruns, dict):
        return False
    return flake_rerun_key(pr_number, head_sha) in reruns


def flake_rerun_may_run(
    *,
    run_attempt: int,
    store: dict[str, Any],
    pr_number: int,
    head_sha: str,
) -> bool:
    """At most one triage-initiated flake rerun per head (and never after run_attempt > 1)."""
    if int(run_attempt) > 1:
        return False
    return not flake_rerun_already_recorded(store, pr_number=pr_number, head_sha=head_sha)


def record_flake_rerun(
    store: dict[str, Any],
    *,
    pr_number: int,
    head_sha: str,
    run_id: str | None,
) -> None:
    reruns = dict(store.get("flake_reruns") or {})
    reruns[flake_rerun_key(pr_number, head_sha)] = {
        "at": _utcnow().isoformat().replace("+00:00", "Z"),
        "run_id": str(run_id) if run_id else None,
    }
    store["flake_reruns"] = reruns


def _open_ci_failure_task_ids(tasks_path: Path = COMMITTED_TASKS_PATH) -> list[str]:
    ids: list[str] = []
    for row in load_engineering_tasks(tasks_path).get("tasks") or []:
        if str(row.get("source") or "") != "ci_failure":
            continue
        status = str(row.get("status") or "open")
        if status in TERMINAL_TASK_STATUSES:
            continue
        task_id = str(row.get("id") or "").strip()
        if task_id:
            ids.append(task_id)
    return ids


def _task_row_for_branch(branch: str, tasks_path: Path) -> dict[str, Any] | None:
    branch = str(branch or "").strip()
    for row in load_engineering_tasks(tasks_path).get("tasks") or []:
        if str(row.get("branch_name") or "").strip() == branch:
            return row if isinstance(row, dict) else None
    return None


def _list_pr_comments(
    pr_number: int, *, repo: str, token: str, limit: int = 40
) -> list[dict[str, Any]]:
    from value_investor.ops_monitor import github_api_get

    owner, name = repo.split("/", 1)
    try:
        payload = github_api_get(
            f"/repos/{owner}/{name}/issues/{pr_number}/comments?per_page={limit}",
            token=token,
        )
    except (OSError, ValueError, RuntimeError):
        return []
    return [row for row in payload if isinstance(row, dict)] if isinstance(payload, list) else []


def _autofix_comment_state(
    comments: list[dict[str, Any]],
) -> tuple[bool, str | None]:
    """Return (saw_autofix_comment, decline_hint)."""
    for row in comments:
        body = str(row.get("body") or "")
        if _AUTOFIX_COMMENT_HEADING not in body:
            continue
        if "no automatic fix" in body.lower():
            return True, "declined"
        if "Automated CI fix" in body or "were applied and pushed" in body:
            return True, "fixed_push"
        return True, "commented"
    return False, None


def _triage_comment_posted(comments: list[dict[str, Any]], head_sha: str) -> bool:
    short = head_sha[:12] if head_sha else ""
    for row in comments:
        body = str(row.get("body") or "")
        if PROPOSE_COMMENT_HEADING not in body:
            continue
        match = _HEAD_SHA_RE.search(body)
        if match and match.group(1).startswith(short[:7]):
            return True
        if short and f"`{short}`" in body:
            return True
    return False


def _latest_failed_ci_run_id(branch: str) -> tuple[str | None, int]:
    if not branch.startswith("cursor/"):
        return None, 1
    listed = subprocess.run(
        [
            "gh",
            "run",
            "list",
            "--branch",
            branch,
            "--workflow",
            "CI",
            "--limit",
            "1",
            "--json",
            "databaseId,conclusion,attempt",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    if listed.returncode != 0:
        return None, 1
    try:
        rows = json.loads(listed.stdout or "[]")
    except json.JSONDecodeError:
        return None, 1
    if not rows or not isinstance(rows[0], dict):
        return None, 1
    row = rows[0]
    if str(row.get("conclusion") or "") != "failure":
        attempt = int(row.get("attempt") or row.get("runAttempt") or 1)
        return str(row.get("databaseId") or "") or None, attempt
    attempt = int(row.get("attempt") or row.get("runAttempt") or 1)
    return str(row.get("databaseId") or "") or None, attempt


def _rerun_failed_ci_run(run_id: str) -> tuple[bool, str]:
    result = subprocess.run(
        ["gh", "run", "rerun", str(run_id), "--failed"],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "gh run rerun failed").strip()
        return False, detail
    return True, "rerun dispatched"


def classify_why_not_autofixed(
    *,
    branch: str,
    head_sha: str,
    diagnosis: PrCiDiagnosis,
    followup_action: str,
    followup_implementable: bool,
    autofix_state: str | None,
    task_row: dict[str, Any] | None,
    traffic_can_fix: bool,
    traffic_skip_reason: str,
    run_attempt: int,
    is_engineering: bool,
) -> tuple[WhyNotAutofixed, str]:
    """Derive structured reason from existing evidence only."""
    if not traffic_can_fix and traffic_skip_reason == "max_fix_requests_reached":
        return (
            "budget_or_attempts_exhausted",
            "Project-traffic fix-request budget exhausted for this head.",
        )

    evidence = (
        task_row.get("evidence") if task_row and isinstance(task_row.get("evidence"), dict) else {}
    )
    heal = (
        evidence.get("pr_ci_test_heal") if isinstance(evidence.get("pr_ci_test_heal"), dict) else {}
    )
    skip = (
        evidence.get("pr_ci_test_heal_skip")
        if isinstance(evidence.get("pr_ci_test_heal_skip"), dict)
        else {}
    )
    skip_reason = str(skip.get("reason") or "")
    if skip_reason == "fails_on_main" and str(skip.get("head_sha") or "") == head_sha:
        return "fails_on_main", str(
            skip.get("detail") or "Failures match main CI; PR heal skipped."
        )

    if heal.get("dispatched") and str(heal.get("head_sha") or "") == head_sha:
        return (
            "heal_dispatched_still_red",
            "engineering-agent heal already dispatched for this head and CI is still red.",
        )

    if skip_reason in HEAL_INELIGIBLE_REASONS:
        kinds = ", ".join(diagnosis.kinds) or "none"
        return (
            "heal_skipped",
            f"pr_ci_test_heal ineligible ({skip_reason}); diagnosis kinds: {kinds}.",
        )

    if followup_action == "rerun_failed_ci" and followup_implementable:
        return (
            "flaky_suspected",
            "Pre-existing live-fetch flake eligible for one safe CI re-run.",
        )

    if run_attempt > 1 and followup_action == "none":
        return (
            "budget_or_attempts_exhausted",
            f"CI failed after run_attempt={run_attempt}; automatic re-run not repeated.",
        )

    if autofix_state is None:
        return "autofix_never_ran", "No ci-pr-autofix PR comment yet for this failure."

    if autofix_state == "declined":
        kinds = ", ".join(diagnosis.kinds) or "unclassified"
        return "autofix_declined", f"ci-pr-autofix declined to patch (kinds: {kinds})."

    if not ENG_BRANCH_RE.match(branch):
        return (
            "non_engineering_branch",
            "Not a cursor/eng-* engineering branch; pr_ci_test_heal stays out of scope.",
        )

    return "unknown", "Could not map existing evidence to a finer-grained reason."


def _proposed_fix_payload(
    diagnosis: PrCiDiagnosis,
    *,
    failing_checks: list[str],
    why: WhyNotAutofixed,
    why_detail: str,
) -> tuple[str, list[str]]:
    files: list[str] = []
    if diagnosis.pytest_failures:
        files = build_allowed_paths_for_failures(diagnosis.pytest_failures)
    elif diagnosis.docs_write_guard_paths:
        files = build_allowed_paths_for_docs_write_guard(
            diagnosis.docs_write_guard_paths,
            log_text="",
        )
    elif diagnosis.path_guard_violations:
        files = list(diagnosis.path_guard_violations)

    cause = ", ".join(diagnosis.kinds) or "unclassified"
    checks = ", ".join(failing_checks[:8]) or "unknown"
    suggested = diagnosis.hints[0] if diagnosis.hints else why_detail
    lines = [
        PROPOSE_COMMENT_HEADING,
        "",
        "**Ops-monitor proposed fix** (no code pushed from this lane).",
        "",
        "| | |",
        "|--|--|",
        f"| Why not auto-fixed | `{why}` — {why_detail} |",
        f"| Failing checks | {checks} |",
        f"| Diagnosis kinds | {cause} |",
    ]
    if diagnosis.pytest_failures:
        nodes = [
            f"`{row.get('test_path')}::{row.get('test_name')}`"
            for row in diagnosis.pytest_failures[:6]
        ]
        lines.append(f"| Pytest nodes | {', '.join(nodes)} |")
    if diagnosis.docs_write_guard_paths:
        paths = ", ".join(f"`{p}`" for p in diagnosis.docs_write_guard_paths[:6])
        lines.append(f"| docs/ write guard paths | {paths} |")
    if files:
        lines.append(f"| Suggested files | {', '.join(f'`{p}`' for p in files[:12])} |")
    lines.extend(
        [
            "",
            "**Suggested change:**",
            suggested,
            "",
            "_Posted once per head SHA by ops-monitor `Red PRs triage`. "
            "Engineering branches may still receive `ci-pr-autofix` / `pr_ci_test_heal`; "
            "this comment does not merge or push._",
        ]
    )
    return "\n".join(lines), files


def format_propose_comment(
    *,
    head_sha: str,
    diagnosis: PrCiDiagnosis,
    failing_checks: list[str],
    why: WhyNotAutofixed,
    why_detail: str,
) -> tuple[str, list[str]]:
    body, files = _proposed_fix_payload(
        diagnosis,
        failing_checks=failing_checks,
        why=why,
        why_detail=why_detail,
    )
    if head_sha:
        body = body.replace(
            "**Ops-monitor proposed fix** (no code pushed from this lane).",
            f"**Ops-monitor proposed fix** (no code pushed from this lane).\n\n**Head SHA:** `{head_sha}`",
            1,
        )
    return body, files


def heal_dispatch_plan_readonly(
    *,
    branch: str,
    diagnosis: PrCiDiagnosis,
    head_sha: str,
    task_row: dict[str, Any] | None,
    tasks_path: Path,
    repo: str | None = None,
    token: str | None = None,
) -> dict[str, Any]:
    """Whether pr_ci_test_heal could run — no task JSON writes."""
    eligible, reason, task_id = eligible_pr_ci_test_heal(
        branch=branch,
        diagnosis_kinds=list(diagnosis.kinds),
        pytest_failures=list(diagnosis.pytest_failures),
        tasks_path=tasks_path,
    )
    plan: dict[str, Any] = {
        "eligible": eligible,
        "reason": reason,
        "task_id": task_id,
        "dispatch_engineering_agent": False,
    }
    if task_row:
        evidence = task_row.get("evidence") if isinstance(task_row.get("evidence"), dict) else {}
        heal = (
            evidence.get("pr_ci_test_heal")
            if isinstance(evidence.get("pr_ci_test_heal"), dict)
            else {}
        )
        if heal.get("dispatched") and str(heal.get("head_sha") or "") == head_sha:
            plan["reason"] = "already_dispatched_for_head"
            plan["eligible"] = False
            return plan
    if not eligible or not task_id:
        return plan
    skip_heal, main_reason = pytest_failures_also_fail_on_main(
        list(diagnosis.pytest_failures),
        repo=repo,
        token=token,
        main_node_ids=None,
    )
    if skip_heal:
        plan["reason"] = main_reason
        plan["eligible"] = False
        return plan
    plan["dispatch_engineering_agent"] = True
    return plan


def decide_lane(
    *,
    branch: str,
    why: WhyNotAutofixed,
    followup_action: str,
    followup_implementable: bool,
    heal_plan: dict[str, Any],
    is_engineering: bool,
) -> ActionLane:
    if followup_action == "rerun_failed_ci" and followup_implementable:
        return "initiate"
    if why == "fails_on_main":
        return "initiate"
    if is_engineering and heal_plan.get("dispatch_engineering_agent"):
        return "initiate"
    if why in {
        "autofix_never_ran",
        "autofix_declined",
        "heal_skipped",
        "heal_dispatched_still_red",
        "non_engineering_branch",
        "budget_or_attempts_exhausted",
        "flaky_suspected",
        "unknown",
    }:
        return "propose"
    return "propose"


def _draft_main_ci_fix_if_needed(
    diagnosis: PrCiDiagnosis,
    *,
    tasks_path: Path,
    apply: bool,
    repo: str | None,
    token: str | None,
) -> tuple[list[str], bool]:
    """Return (open or drafted task ids, True when this call newly drafted a task)."""
    open_ids = _open_ci_failure_task_ids(tasks_path)
    if open_ids:
        return open_ids, False
    if not apply:
        return [], False

    main_nodes = fetch_main_head_pytest_node_ids(repo=repo or "", token=token or "")
    if diagnosis.pytest_failures and main_nodes is not None:
        drafted = draft_ci_fix_task(
            list(diagnosis.pytest_failures),
            tasks_path=tasks_path,
        )
        if drafted:
            return drafted, True
        return [], False

    if diagnosis.docs_write_guard_paths:
        main_paths = fetch_main_head_docs_write_guard_paths(repo=repo or "", token=token or "")
        if main_paths is not None:
            drafted = draft_ci_fix_docs_write_guard_task(
                list(diagnosis.docs_write_guard_paths),
                tasks_path=tasks_path,
            )
            if drafted:
                return drafted, True
    return [], False


def triage_red_pull_request(
    pr: dict[str, Any],
    *,
    tasks_path: Path = COMMITTED_TASKS_PATH,
    repo: str | None = None,
    token: str | None = None,
    traffic_state: dict[str, Any] | None = None,
    policy: dict[str, Any] | None = None,
    apply: bool = False,
    triage_store: dict[str, Any] | None = None,
    data_dir: Path | None = None,
) -> RedPrTriageRow | None:
    from value_investor.ops_monitor import _github_token, default_github_repo

    repo = repo or default_github_repo()
    token = token or _github_token() or ""
    number = pr.get("number")
    if number is None:
        return None
    pr_number = int(number)
    branch = str(pr.get("headRefName") or pr.get("head", {}).get("ref") or "").strip()
    if not branch:
        return None

    green = evaluate_pr_green(pr_number, repo=repo, wait=False)
    if green.is_green or not green.failing_checks:
        return None

    head_sha = str(green.head_sha or "")
    failing = [row.name for row in green.failing_checks]
    draft = bool(pr.get("draft") or pr.get("isDraft"))

    log_text, diff_text, run_attempt = fetch_latest_failed_ci_context(branch)
    diagnosis = diagnose_pr_ci_failure(branch=branch, log_text=log_text)
    followup = assess_no_autofix_followup(
        diagnosis=diagnosis,
        autofix_reason="red_prs_triage",
        log_text=log_text,
        diff_text=diff_text,
        run_attempt=run_attempt,
    )

    comments = _list_pr_comments(pr_number, repo=repo, token=token) if token else []
    saw_autofix, autofix_state = _autofix_comment_state(comments)

    task_row = _task_row_for_branch(branch, tasks_path)
    task_id = (
        str(task_row.get("id") or "").strip()
        if task_row
        else (
            diagnosis.engineering_task_id
            or resolve_pr_open_task_id(branch=branch, tasks_path=tasks_path)
        )
    ) or None

    policy = policy or _traffic_policy()
    traffic_state = (
        traffic_state
        if traffic_state is not None
        else get_traffic_control_state(tasks_path=tasks_path)
    )
    can_fix, skip_reason = _can_request_fix(
        traffic_state,
        pr_number=pr_number,
        head_sha=head_sha or None,
        now=_utcnow(),
        policy=policy,
    )

    is_engineering = bool(is_engineering_branch(branch) or ENG_BRANCH_RE.match(branch))
    why, why_detail = classify_why_not_autofixed(
        branch=branch,
        head_sha=head_sha,
        diagnosis=diagnosis,
        followup_action=followup.action,
        followup_implementable=followup.implementable,
        autofix_state=autofix_state if saw_autofix else None,
        task_row=task_row,
        traffic_can_fix=can_fix,
        traffic_skip_reason=skip_reason,
        run_attempt=run_attempt,
        is_engineering=is_engineering,
    )

    heal_plan = heal_dispatch_plan_readonly(
        branch=branch,
        diagnosis=diagnosis,
        head_sha=head_sha,
        task_row=task_row,
        tasks_path=tasks_path,
        repo=repo,
        token=token,
    )
    if heal_plan.get("reason") == "already_dispatched_for_head":
        why = "heal_dispatched_still_red"
        why_detail = "pr_ci_test_heal already recorded for this head SHA."
    elif not heal_plan.get("eligible"):
        heal_reason = str(heal_plan.get("reason") or "")
        if heal_reason == "fails_on_main":
            why = "fails_on_main"
            why_detail = "Pytest failures also fail on current main CI HEAD."
        elif heal_reason and why in {"autofix_declined", "autofix_never_ran", "unknown"}:
            why = "heal_skipped"
            why_detail = f"pr_ci_test_heal ineligible ({heal_reason})."

    if triage_store is None:
        triage_store = load_red_prs_triage_store(data_dir or Path(tasks_path).parent)
    store = triage_store
    flake_rerun_ok = (
        followup.action == "rerun_failed_ci"
        and followup.implementable
        and flake_rerun_may_run(
            run_attempt=run_attempt,
            store=store,
            pr_number=pr_number,
            head_sha=head_sha,
        )
    )
    if followup.action == "rerun_failed_ci" and followup.implementable and not flake_rerun_ok:
        if flake_rerun_already_recorded(store, pr_number=pr_number, head_sha=head_sha):
            why_detail = (
                f"{why_detail} Triage flake rerun already recorded for head `{head_sha[:12]}…`."
            ).strip()
        elif run_attempt > 1:
            why = "budget_or_attempts_exhausted"
            why_detail = f"CI run_attempt={run_attempt}; triage does not repeat automatic re-run."
    lane_followup_action = (
        followup.action
        if flake_rerun_ok
        else ("none" if followup.action == "rerun_failed_ci" else followup.action)
    )

    lane = decide_lane(
        branch=branch,
        why=why,
        followup_action=lane_followup_action,
        followup_implementable=followup.implementable if flake_rerun_ok else False,
        heal_plan=heal_plan,
        is_engineering=is_engineering,
    )
    if (
        followup.action == "rerun_failed_ci"
        and followup.implementable
        and not flake_rerun_ok
        and heal_plan.get("dispatch_engineering_agent")
    ):
        lane = "initiate"
    elif (
        followup.action == "rerun_failed_ci"
        and followup.implementable
        and not flake_rerun_ok
        and why == "fails_on_main"
    ):
        lane = "initiate"

    main_tasks = _open_ci_failure_task_ids(tasks_path)
    _, proposed_files = format_propose_comment(
        head_sha=head_sha,
        diagnosis=diagnosis,
        failing_checks=failing,
        why=why,
        why_detail=why_detail,
    )

    row = RedPrTriageRow(
        pr_number=pr_number,
        branch=branch,
        head_sha=head_sha,
        draft=draft,
        failing_checks=failing,
        diagnosis_kinds=list(diagnosis.kinds),
        why_not_autofixed=why,
        why_detail=why_detail,
        lane=lane,
        task_id=task_id,
        main_ci_fix_task_ids=list(main_tasks),
        proposed_files=proposed_files,
    )

    if not apply:
        return row

    action_taken: str | None = None
    if lane == "initiate":
        if followup.action == "rerun_failed_ci" and followup.implementable and flake_rerun_ok:
            run_id, attempt = _latest_failed_ci_run_id(branch)
            if run_id and attempt <= 1:
                ok, detail = _rerun_failed_ci_run(run_id)
                if ok:
                    record_flake_rerun(
                        store,
                        pr_number=pr_number,
                        head_sha=head_sha,
                        run_id=run_id,
                    )
                    save_red_prs_triage_store(
                        store,
                        data_dir=data_dir or Path(tasks_path).parent,
                        apply=True,
                    )
                action_taken = (
                    f"rerun_failed_ci: {detail}" if ok else f"rerun_failed_ci_skipped: {detail}"
                )
            else:
                action_taken = "rerun_failed_ci_skipped: run_attempt_or_run_lookup"
        elif why == "fails_on_main":
            ids, newly_drafted = _draft_main_ci_fix_if_needed(
                diagnosis,
                tasks_path=tasks_path,
                apply=True,
                repo=repo,
                token=token,
            )
            if not ids:
                ids = _open_ci_failure_task_ids(tasks_path)
            row.main_ci_fix_task_ids = ids
            if newly_drafted and ids:
                action_taken = f"main_ci_fix_task_queued: {', '.join(ids)}"
                from value_investor.ops_monitor import dispatch_workflow

                dispatch_workflow("engineering-queue.yml", repo=repo, token=token)
            elif ids:
                action_taken = f"main_ci_fix_task_existing: {', '.join(ids)}"
            else:
                action_taken = "fails_on_main_no_main_task_drafted"
        elif heal_plan.get("dispatch_engineering_agent") and task_id and is_engineering:
            from value_investor.ci_pr_autofix import (
                commit_pr_ci_test_heal_and_mark_dispatched,
                plan_pr_ci_test_heal_dispatch,
            )
            from value_investor.ops_monitor import dispatch_workflow

            plan = plan_pr_ci_test_heal_dispatch(
                branch=branch,
                diagnosis=diagnosis,
                head_sha=head_sha or None,
                tasks_path=tasks_path,
            )
            if plan.get("dispatch_engineering_agent"):
                commit_pr_ci_test_heal_and_mark_dispatched(
                    task_id=task_id,
                    pytest_failures=list(diagnosis.pytest_failures),
                    head_sha=head_sha or None,
                    tasks_path=tasks_path,
                )
                dispatch_workflow(
                    "engineering-agent.yml",
                    inputs={"task_id": task_id},
                    repo=repo,
                    token=token,
                )
                action_taken = f"pr_ci_test_heal_dispatch: {task_id}"

    if lane == "propose" or (lane == "initiate" and not is_engineering):
        if not is_engineering and lane == "initiate":
            lane = "propose"
            row.lane = "propose"
        if not _triage_comment_posted(comments, head_sha):
            body, _ = format_propose_comment(
                head_sha=head_sha,
                diagnosis=diagnosis,
                failing_checks=failing,
                why=why,
                why_detail=why_detail,
            )
            ok, detail = post_pr_comment(pr_number=pr_number, body=body)
            comment_note = f"propose_comment: {detail}"
            action_taken = f"{action_taken}; {comment_note}" if action_taken else comment_note
            if not ok:
                logger.warning("Red PR triage comment failed for #%s: %s", pr_number, detail)

    row.action_taken = action_taken
    return row


def patch_ops_status_red_prs_triage(
    report: RedPrsTriageReport,
    *,
    status_path: Path | None = None,
) -> None:
    """Merge triage snapshot and finding into committed ops_status.json."""
    from value_investor.ops_monitor import DEFAULT_STATUS_PATH
    from value_investor.ops_status_store import write_ops_status_json
    from value_investor.storage import read_json

    path = Path(status_path or DEFAULT_STATUS_PATH)
    try:
        payload = read_json(path) if path.is_file() else {}
    except (OSError, ValueError, TypeError):
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    snapshot = red_prs_triage_snapshot_for_ops(report)
    payload["red_prs_triage_snapshot"] = snapshot
    triage_finding = check_red_prs_triage_finding(report)
    findings = list(payload.get("findings") or [])
    findings = [
        row
        for row in findings
        if not (isinstance(row, dict) and row.get("title") == RED_PRS_TRIAGE_TITLE)
    ]
    if triage_finding is not None:
        findings.append(triage_finding.to_dict())
    payload["findings"] = findings
    auto_fixes = list(payload.get("auto_fixes") or [])
    for action in report.actions:
        auto_fixes.append(
            {
                "action": "red_prs_triage",
                "pr_number": action.get("pr_number"),
                "detail": action.get("detail"),
            }
        )
    payload["auto_fixes"] = auto_fixes
    write_ops_status_json(path, payload, compact=False)


def run_red_prs_triage(
    *,
    open_prs: list[dict[str, Any]] | None = None,
    tasks_path: Path = COMMITTED_TASKS_PATH,
    repo: str | None = None,
    token: str | None = None,
    apply: bool = False,
    include_drafts: bool = True,
    only_pr_numbers: frozenset[int] | None = None,
    only_branches: frozenset[str] | None = None,
) -> RedPrsTriageReport:
    from value_investor.ops_monitor import (
        _github_token,
        default_github_repo,
        list_open_pull_requests,
    )

    run_at = _utcnow().isoformat().replace("+00:00", "Z")
    repo = repo or default_github_repo()
    token = token or _github_token()
    if open_prs is None:
        open_prs = list_open_pull_requests(repo=repo, token=token) if token else []
    if not open_prs:
        return RedPrsTriageReport(run_at=run_at, red_count=0)

    traffic_state = get_traffic_control_state(tasks_path=tasks_path)
    policy = _traffic_policy()
    data_dir = Path(tasks_path).parent
    triage_store = load_red_prs_triage_store(data_dir)
    rows: list[RedPrTriageRow] = []
    actions: list[dict[str, Any]] = []

    for raw in open_prs:
        if not include_drafts and bool(raw.get("draft") or raw.get("isDraft")):
            continue
        number = raw.get("number")
        branch_name = str(raw.get("headRefName") or raw.get("head", {}).get("ref") or "").strip()
        if only_pr_numbers is not None:
            try:
                if int(number) not in only_pr_numbers:
                    continue
            except (TypeError, ValueError):
                continue
        if only_branches is not None and branch_name not in only_branches:
            continue
        try:
            row = triage_red_pull_request(
                raw,
                tasks_path=tasks_path,
                repo=repo,
                token=token,
                traffic_state=traffic_state,
                policy=policy,
                apply=apply,
                triage_store=triage_store,
                data_dir=data_dir,
            )
        except (OSError, ValueError, RuntimeError) as exc:
            logger.warning("Red PR triage skipped a PR: %s", exc)
            continue
        if row is None:
            continue
        rows.append(row)
        if row.action_taken:
            actions.append(
                {
                    "pr_number": row.pr_number,
                    "branch": row.branch,
                    "lane": row.lane,
                    "detail": row.action_taken,
                }
            )

    return RedPrsTriageReport(run_at=run_at, red_count=len(rows), rows=rows, actions=actions)


def check_red_prs_triage_finding(report: RedPrsTriageReport) -> Any:
    """Warn-only ops finding summarizing open red PR triage (D3-safe)."""
    from value_investor.ops_monitor import OpsFinding

    if report.red_count == 0:
        return None
    initiate = [row for row in report.rows if row.lane == "initiate"]
    propose = [row for row in report.rows if row.lane == "propose"]
    preview = "; ".join(
        f"#{row.pr_number} `{row.why_not_autofixed}`" + (" (draft)" if row.draft else "")
        for row in report.rows[:6]
    )
    extra = f" (+{report.red_count - 6} more)" if report.red_count > 6 else ""
    summary = (
        f"{report.red_count} open PR(s) with failing checks on current head: {preview}{extra}. "
        f"Initiate lane: {len(initiate)}; propose lane: {len(propose)}. "
        "See docs/ops/ci-fix-automation.md#red-prs-triage and ops_status.red_prs_triage_snapshot."
    )
    return OpsFinding(
        severity="warn",
        category="engineering",
        title=RED_PRS_TRIAGE_TITLE,
        summary=summary,
        auto_fixable=bool(initiate),
    )


__all__ = [
    "RED_PRS_TRIAGE_TITLE",
    "RED_PRS_TRIAGE_STORE",
    "ActionLane",
    "RedPrTriageRow",
    "RedPrsTriageReport",
    "WhyNotAutofixed",
    "check_red_prs_triage_finding",
    "classify_why_not_autofixed",
    "decide_lane",
    "flake_rerun_already_recorded",
    "flake_rerun_key",
    "flake_rerun_may_run",
    "format_propose_comment",
    "load_red_prs_triage_store",
    "patch_ops_status_red_prs_triage",
    "record_flake_rerun",
    "red_prs_triage_snapshot_for_ops",
    "run_red_prs_triage",
    "triage_red_pull_request",
]
