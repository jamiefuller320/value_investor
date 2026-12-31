"""Self-repair and parking policies for the supervised engineering queue."""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from value_investor.engineering_queue import (
    DISPATCHABLE_STATUS,
    IN_FLIGHT_STATUS,
    engineering_branch_for_task_id,
    reconcile_orphaned_pr_open_tasks,
)
from value_investor.engineering_tasks import (
    COMMITTED_TASKS_PATH,
    load_engineering_tasks,
    mark_task_merged_for_branch,
    mark_task_status,
)

logger = logging.getLogger(__name__)

PARKED_STATUS = "parked"
PARKED_POLICY_DUPLICATE = "duplicate"
PARKED_POLICY_NO_DIFF = "no_diff_cap"
PARKED_POLICY_CI_BLOCKED = "ci_blocked"
PARKED_POLICY_HUNTER_UNFIXABLE = "hunter_unfixable"
PARKED_POLICY_WORKFLOW_PERMISSION = "workflow_permission"
PARKED_POLICY_PREFLIGHT = "preflight_clash"
PARKED_POLICY_REBURN = "reburn_loop"
PARKED_POLICY_MANUAL = "manual"
INFORMATIONAL_PARKED_POLICIES = frozenset({PARKED_POLICY_DUPLICATE, PARKED_POLICY_NO_DIFF})
DUPLICATE_PARKED_REASON_RE = re.compile(r"duplicate|dup of|superseded", re.IGNORECASE)
NO_DIFF_PARKED_REASON_RE = re.compile(r"no code changes", re.IGNORECASE)
WORKFLOW_PERMISSION_REASON_RE = re.compile(
    r"workflows?\s+permission|cannot push workflow",
    re.IGNORECASE,
)
PREFLIGHT_PARKED_REASON_RE = re.compile(r"preflight", re.IGNORECASE)
REBURN_PARKED_REASON_RE = re.compile(r"reburn|automation waste", re.IGNORECASE)
DEFAULT_MAX_AGENT_RETRIES = 2
DEFAULT_MAX_NO_DIFF_RUNS = 2
DEFAULT_RETRY_COOLDOWN_HOURS = 24
DEFAULT_CI_RED_PARK_HOURS = 48
DEFAULT_MAX_ATTENTION_PARKED_TASKS = 8
DEFAULT_TIER1_HOUSEKEEP_ON_RECOVER = True
DEFAULT_AUTO_CANCEL_NO_DIFF_CAP = "at_cap"
DEFAULT_AUTO_CANCEL_SUPERSEDED_PARKED_HUNTER = True
AUTO_CANCEL_NO_DIFF_MODES = frozenset({"off", "at_cap", "always"})
DEFAULT_RESUME_ATTENTION_PARKED_BELOW = 7
DEFAULT_RESUME_IDLE_MINUTES = 30
DEFAULT_IMMEDIATE_PARK_UNFIXABLE_PR = True
DEFAULT_AUTO_CANCEL_MIS_SCOPED_ALLOWLIST = True
DEFAULT_AUTO_CANCEL_RESOLVED_GAP_CLOSURE = True
DEFAULT_AUTO_CANCEL_SUPERSEDED_GAP_CLOSURE = True
DEFAULT_AUTO_UNPARK_HEALED_PREFLIGHT = True
DEFAULT_AUTO_CANCEL_SUPERSEDED_LIBRARY_STALL = True
DEFAULT_AUTO_CANCEL_RESOLVED_LIBRARY_STALL = True
DEFAULT_AUTO_ANNOTATE_LIBRARY_STALL_TRIAGE = True
DEFAULT_AUTO_REFRAME_BUNDLED_LIBRARY_STALL = False
DEFAULT_AUTO_REFRAME_REBURN_WHEN_CLEARED = False
DEFAULT_AUTO_UNPARK_CLEARED_REBURN_LIBRARY_STALL = True
GAP_CLOSURE_ENGINEERING_SOURCES = frozenset({"ingest_gap_closure", "ingest_trial"})
_GAP_CLOSURE_TITLE_RUN_SUFFIX_RE = re.compile(r",\s*run\s+\S+\s*$", re.IGNORECASE)
_GAP_CLOSURE_TITLE_CHAIN_RE = re.compile(
    r"\s*\(chain\s+\d+\s*/\s*\d+\s*:[^)]*\)\s*",
    re.IGNORECASE,
)
GITHUB_API_VERSION = "2022-11-28"
WORKFLOW_PATH_PREFIX = ".github/workflows/"

# Title tokens that imply filings / CH / OCR work — not ops/workflow sandbox.
_FILING_TITLE_RE = re.compile(
    r"\b("
    r"CH|Companies\s+House|OCR|iXBRL|filing|filings|gap-?fill|RNS|NSM|"
    r"refetch|Investegate|LSE\s+direct|document-api"
    r")\b",
    re.IGNORECASE,
)
_OPS_ALLOWLIST_BASENAMES = frozenset(
    {
        "ops_monitor.py",
        "engineering_queue.py",
        "engineering_recovery.py",
        "engineering_sync.py",
        "engineering_preflight.py",
        "engineering_pr_notify.py",
        "automation_status.py",
        "email_agent.py",
        "backtest_health.py",
    }
)
_FILING_ALLOWLIST_HINTS = (
    "/research/",
    "/filings",
    "gap_fill",
    "companies_house",
    "/deep_analysis.py",
)


def _github_token() -> str | None:
    from value_investor.workflow_pat import resolve_github_api_token

    return resolve_github_api_token()


def _github_repo_from_git_remote() -> str | None:
    """Best-effort ``owner/name`` from ``origin`` when ``GITHUB_REPOSITORY`` is unset."""
    try:
        completed = subprocess.run(
            ["git", "remote", "get-url", "origin"],
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    url = (completed.stdout or "").strip()
    if not url or completed.returncode != 0:
        return None
    # git@github.com:owner/name.git  or  https://github.com/owner/name.git
    match = re.search(r"github\.com[:/]([^/]+)/([^/]+?)(?:\.git)?$", url)
    if not match:
        return None
    return f"{match.group(1)}/{match.group(2)}"


def _github_repo() -> str | None:
    value = os.environ.get("GITHUB_REPOSITORY")
    if value and "/" in value:
        return value
    return _github_repo_from_git_remote()


def _github_api_get(path: str, *, token: str | None = None) -> Any:
    token = token or _github_token()
    if not token:
        raise RuntimeError("GitHub token not configured")
    request = urllib.request.Request(
        f"https://api.github.com{path}",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": GITHUB_API_VERSION,
        },
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


@dataclass
class RecoveryAction:
    task_id: str
    action: str
    reason: str
    from_status: str
    to_status: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "action": self.action,
            "reason": self.reason,
            "from_status": self.from_status,
            "to_status": self.to_status,
        }


@dataclass
class RecoveryResult:
    merged: list[str] = field(default_factory=list)
    restamped: list[str] = field(default_factory=list)
    reconciled: list[str] = field(default_factory=list)
    reopened: list[str] = field(default_factory=list)
    cancelled: list[RecoveryAction] = field(default_factory=list)
    parked: list[RecoveryAction] = field(default_factory=list)
    skipped: list[dict[str, str]] = field(default_factory=list)
    queue_clearing: dict[str, Any] = field(default_factory=dict)
    hunter_url_monitor: dict[str, Any] = field(default_factory=dict)
    housekeep: dict[str, Any] = field(default_factory=dict)
    library_stall_triage: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        housekeep_count = int(self.housekeep.get("action_count") or 0)
        return {
            "merged": self.merged,
            "restamped": self.restamped,
            "reconciled": self.reconciled,
            "reopened": self.reopened,
            "cancelled": [row.to_dict() for row in self.cancelled],
            "parked": [row.to_dict() for row in self.parked],
            "skipped": self.skipped,
            "queue_clearing": self.queue_clearing,
            "hunter_url_monitor": self.hunter_url_monitor,
            "housekeep": self.housekeep,
            "library_stall_triage": self.library_stall_triage,
            "action_count": len(self.merged)
            + len(self.restamped)
            + len(self.reconciled)
            + len(self.reopened)
            + len(self.cancelled)
            + len(self.parked)
            + housekeep_count,
        }


PR_OPEN_STAMP_LAG_FINDING_TITLE = "Missing pr_open stamp for live engineering PR"


def task_allows_workflow_files(row: dict[str, Any]) -> bool:
    """True when the task allowlist includes GitHub Actions workflow paths."""
    for path in row.get("allowed_paths") or []:
        text = str(path or "").strip().replace("\\", "/")
        if text.startswith(WORKFLOW_PATH_PREFIX) or f"/{WORKFLOW_PATH_PREFIX}" in f"/{text}":
            return True
    return False


def _normalized_allowlist_paths(row: dict[str, Any]) -> list[str]:
    return [str(path or "").strip().replace("\\", "/") for path in (row.get("allowed_paths") or [])]


def allowlist_mismatches_filing_title(row: dict[str, Any]) -> bool:
    """True when a filings/CH/OCR title is paired with an ops/workflow allowlist.

    Compile-cap drain occasionally maps CH refetch / OCR quality objectives onto
    ``ops_monitor`` / ``engineering_*`` / ``.github/workflows`` sandboxes. Those
    parks never ship the titled work and only burn parallel slots.
    """
    blob = f"{row.get('title') or ''} {row.get('summary') or ''}"
    if not _FILING_TITLE_RE.search(blob):
        return False
    paths = _normalized_allowlist_paths(row)
    if not paths:
        return False

    def _is_ops(path: str) -> bool:
        if path.startswith(WORKFLOW_PATH_PREFIX) or f"/{WORKFLOW_PATH_PREFIX}" in f"/{path}":
            return True
        return path.rsplit("/", 1)[-1] in _OPS_ALLOWLIST_BASENAMES

    def _is_filing(path: str) -> bool:
        return any(hint in path for hint in _FILING_ALLOWLIST_HINTS)

    opsish = sum(1 for path in paths if _is_ops(path))
    filingish = sum(1 for path in paths if _is_filing(path))
    return opsish >= 3 and filingish == 0


def mis_scoped_allowlist_cancel_reason(row: dict[str, Any]) -> str:
    policy = str(row.get("parked_policy") or "").strip() or "parked"
    return (
        f"tier-1 housekeep: mis_scoped_allowlist ({policy}) — filings/CH/OCR title "
        "with ops/workflow allowlist; re-queue via post-run with filings paths"
    )


def _latest_workflow_success_run(
    workflow_file: str,
    *,
    repo: str | None = None,
    token: str | None = None,
) -> dict[str, Any] | None:
    repo = repo or _github_repo()
    token = token or _github_token()
    if not repo or not token or not workflow_file:
        return None
    owner, name = repo.split("/", 1)
    try:
        payload = _github_api_get(
            f"/repos/{owner}/{name}/actions/workflows/{workflow_file}/runs"
            f"?per_page=1&status=success",
            token=token,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("Latest success lookup failed for %s: %s", workflow_file, exc)
        return None
    rows = list((payload or {}).get("workflow_runs") or [])
    return rows[0] if rows else None


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _open_pr_by_branch(open_prs: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    mapping: dict[str, dict[str, Any]] = {}
    for row in open_prs:
        branch = str(row.get("headRefName") or row.get("head_branch") or "").strip()
        if branch:
            mapping[branch] = row
    return mapping


def _pr_check_state(
    pr_number: int,
    *,
    repo: str | None,
    token: str | None,
) -> dict[str, Any]:
    """Return combined check state for a PR head commit."""
    if not repo or not token:
        return {"available": False}
    owner, name = repo.split("/", 1)
    try:
        pr = _github_api_get(f"/repos/{owner}/{name}/pulls/{pr_number}", token=token)
        head_sha = str((pr.get("head") or {}).get("sha") or "")
        if not head_sha:
            return {"available": False}
        checks = _github_api_get(
            f"/repos/{owner}/{name}/commits/{head_sha}/check-runs?per_page=100",
            token=token,
        )
    except (OSError, ValueError, RuntimeError) as exc:
        logger.warning("PR check lookup failed for #%s: %s", pr_number, exc)
        return {"available": False, "error": str(exc)}

    rows = list((checks or {}).get("check_runs") or [])
    relevant = [
        row
        for row in rows
        if str(row.get("name") or "").strip()
        and str(row.get("status") or "").lower() == "completed"
    ]
    if not relevant:
        return {
            "available": True,
            "head_sha": head_sha,
            "completed_checks": 0,
            "all_failed": False,
            "ci_red": False,
            "any_success": False,
        }

    failures = [
        row
        for row in relevant
        if str(row.get("conclusion") or "").lower() in {"failure", "cancelled", "timed_out"}
    ]
    successes = [row for row in relevant if str(row.get("conclusion") or "").lower() == "success"]
    failed_check_names = [
        str(row.get("name") or "").strip() for row in failures if str(row.get("name") or "").strip()
    ]
    from value_investor.pr_green import DEFAULT_EXPECTED_PR_JOB_CHECKS

    failed_required = [
        name for name in failed_check_names if name in DEFAULT_EXPECTED_PR_JOB_CHECKS
    ]
    required_failure_rows = [
        row
        for row in failures
        if str(row.get("name") or "").strip() in DEFAULT_EXPECTED_PR_JOB_CHECKS
    ]
    ci_red = bool(failed_required)
    failure_times = [
        ts
        for row in required_failure_rows
        if (ts := _parse_iso(str(row.get("completed_at") or ""))) is not None
    ]
    return {
        "available": True,
        "head_sha": head_sha,
        "completed_checks": len(relevant),
        "all_failed": bool(relevant) and len(successes) == 0 and len(failures) == len(relevant),
        "ci_red": ci_red,
        "any_success": bool(successes),
        "failed_check_names": failed_check_names,
        "failed_required_check_names": failed_required,
        "latest_check_at": max(
            (_parse_iso(str(row.get("completed_at") or "")) for row in relevant),
            default=None,
        ),
        "earliest_required_failure_at": min(failure_times, default=None),
    }


def _engineering_queue_recovery_policy() -> dict[str, Any]:
    from value_investor.agent_model_policy import load_policy

    engineering = load_policy().get("engineering") or {}
    block = engineering.get("queue_recovery") or {}
    try:
        max_attention = max(
            1, int(block.get("max_attention_parked_tasks") or DEFAULT_MAX_ATTENTION_PARKED_TASKS)
        )
    except (TypeError, ValueError):
        max_attention = DEFAULT_MAX_ATTENTION_PARKED_TASKS
    try:
        resume_below = max(
            0,
            int(
                block.get("resume_attention_parked_below") or DEFAULT_RESUME_ATTENTION_PARKED_BELOW
            ),
        )
    except (TypeError, ValueError):
        resume_below = DEFAULT_RESUME_ATTENTION_PARKED_BELOW
    try:
        resume_idle_minutes = max(
            1,
            int(block.get("resume_idle_minutes") or DEFAULT_RESUME_IDLE_MINUTES),
        )
    except (TypeError, ValueError):
        resume_idle_minutes = DEFAULT_RESUME_IDLE_MINUTES
    try:
        ci_red_hours = max(1, int(block.get("ci_red_park_hours") or DEFAULT_CI_RED_PARK_HOURS))
    except (TypeError, ValueError):
        ci_red_hours = DEFAULT_CI_RED_PARK_HOURS
    immediate = block.get("immediate_park_unfixable_pr")
    if immediate is None:
        immediate = DEFAULT_IMMEDIATE_PARK_UNFIXABLE_PR
    tier1_housekeep = block.get("tier1_housekeep_on_recover")
    if tier1_housekeep is None:
        tier1_housekeep = DEFAULT_TIER1_HOUSEKEEP_ON_RECOVER
    raw_no_diff = (
        str(block.get("auto_cancel_no_diff_cap") or DEFAULT_AUTO_CANCEL_NO_DIFF_CAP).strip().lower()
    )
    if raw_no_diff not in AUTO_CANCEL_NO_DIFF_MODES:
        raw_no_diff = DEFAULT_AUTO_CANCEL_NO_DIFF_CAP
    superseded_hunter = block.get("auto_cancel_superseded_parked_hunter")
    if superseded_hunter is None:
        superseded_hunter = DEFAULT_AUTO_CANCEL_SUPERSEDED_PARKED_HUNTER
    mis_scoped = block.get("auto_cancel_mis_scoped_allowlist")
    if mis_scoped is None:
        mis_scoped = DEFAULT_AUTO_CANCEL_MIS_SCOPED_ALLOWLIST
    resolved_gap = block.get("auto_cancel_resolved_gap_closure")
    if resolved_gap is None:
        resolved_gap = DEFAULT_AUTO_CANCEL_RESOLVED_GAP_CLOSURE
    superseded_gap = block.get("auto_cancel_superseded_gap_closure")
    if superseded_gap is None:
        superseded_gap = DEFAULT_AUTO_CANCEL_SUPERSEDED_GAP_CLOSURE
    unpark_preflight = block.get("auto_unpark_healed_preflight")
    if unpark_preflight is None:
        unpark_preflight = DEFAULT_AUTO_UNPARK_HEALED_PREFLIGHT
    superseded_stall = block.get("auto_cancel_superseded_library_stall")
    if superseded_stall is None:
        superseded_stall = DEFAULT_AUTO_CANCEL_SUPERSEDED_LIBRARY_STALL
    resolved_stall = block.get("auto_cancel_resolved_library_stall")
    if resolved_stall is None:
        resolved_stall = DEFAULT_AUTO_CANCEL_RESOLVED_LIBRARY_STALL
    annotate_stall = block.get("auto_annotate_library_stall_triage")
    if annotate_stall is None:
        annotate_stall = DEFAULT_AUTO_ANNOTATE_LIBRARY_STALL_TRIAGE
    reframe_stall = block.get("auto_reframe_bundled_library_stall")
    if reframe_stall is None:
        reframe_stall = DEFAULT_AUTO_REFRAME_BUNDLED_LIBRARY_STALL
    reframe_reburn = block.get("auto_reframe_reburn_when_cleared")
    if reframe_reburn is None:
        reframe_reburn = DEFAULT_AUTO_REFRAME_REBURN_WHEN_CLEARED
    unpark_reburn = block.get("auto_unpark_cleared_reburn_library_stall")
    if unpark_reburn is None:
        unpark_reburn = DEFAULT_AUTO_UNPARK_CLEARED_REBURN_LIBRARY_STALL
    return {
        "immediate_park_unfixable_pr": bool(immediate),
        "max_attention_parked_tasks": max_attention,
        "resume_attention_parked_below": resume_below,
        "resume_idle_minutes": resume_idle_minutes,
        "ci_red_park_hours": ci_red_hours,
        "tier1_housekeep_on_recover": bool(tier1_housekeep),
        "auto_cancel_no_diff_cap": raw_no_diff,
        "auto_cancel_superseded_parked_hunter": bool(superseded_hunter),
        "auto_cancel_mis_scoped_allowlist": bool(mis_scoped),
        "auto_cancel_resolved_gap_closure": bool(resolved_gap),
        "auto_cancel_superseded_gap_closure": bool(superseded_gap),
        "auto_unpark_healed_preflight": bool(unpark_preflight),
        "auto_cancel_superseded_library_stall": bool(superseded_stall),
        "auto_cancel_resolved_library_stall": bool(resolved_stall),
        "auto_annotate_library_stall_triage": bool(annotate_stall),
        "auto_reframe_bundled_library_stall": bool(reframe_stall),
        "auto_reframe_reburn_when_cleared": bool(reframe_reburn),
        "auto_unpark_cleared_reburn_library_stall": bool(unpark_reburn),
    }


def _auto_cancel_no_diff_cap_enabled(
    policy: dict[str, Any],
    *,
    tasks_path: Path,
) -> bool:
    mode = str(policy.get("auto_cancel_no_diff_cap") or DEFAULT_AUTO_CANCEL_NO_DIFF_CAP)
    if mode == "off":
        return False
    if mode == "always":
        return True
    attention = count_attention_parked_tasks(tasks_path=tasks_path)
    cap = int(policy["max_attention_parked_tasks"])
    return attention >= cap


def count_attention_parked_tasks(*, tasks_path: Path = COMMITTED_TASKS_PATH) -> int:
    return len(summarize_parked_tasks_needing_attention(tasks_path))


def get_queue_clearing_state(*, tasks_path: Path = COMMITTED_TASKS_PATH) -> dict[str, Any]:
    data = load_engineering_tasks(tasks_path)
    return dict(data.get("queue_clearing") or {})


def is_queue_clearing_pause_active(*, tasks_path: Path = COMMITTED_TASKS_PATH) -> bool:
    return bool(get_queue_clearing_state(tasks_path=tasks_path).get("pause_active"))


def _save_queue_clearing_state(
    state: dict[str, Any],
    *,
    tasks_path: Path,
    apply: bool,
) -> None:
    if not apply:
        return
    from value_investor.storage import write_json

    data = load_engineering_tasks(tasks_path)
    data["queue_clearing"] = state
    tasks_path = Path(tasks_path)
    tasks_path.parent.mkdir(parents=True, exist_ok=True)
    write_json(tasks_path, data, compact=False)


def record_queue_clearing_action(
    *,
    tasks_path: Path = COMMITTED_TASKS_PATH,
    apply: bool = True,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Stamp last clearing action while queue-clearing pause is active."""
    now = now or datetime.now(UTC)
    state = get_queue_clearing_state(tasks_path=tasks_path)
    if not state.get("pause_active"):
        return state
    state = dict(state)
    state["last_clearing_action_at"] = now.isoformat()
    _save_queue_clearing_state(state, tasks_path=tasks_path, apply=apply)
    return state


def maybe_record_queue_clearing_action(
    prior_row: dict[str, Any] | None,
    *,
    new_status: str,
    tasks_path: Path = COMMITTED_TASKS_PATH,
    apply: bool = True,
    now: datetime | None = None,
) -> None:
    if not prior_row or str(prior_row.get("status") or "") != PARKED_STATUS:
        return
    if str(new_status or "") == PARKED_STATUS:
        return
    merged_ids = _merged_task_ids(load_engineering_tasks(tasks_path).get("tasks") or [])
    grade = classify_parked_task(prior_row, merged_ids=merged_ids)
    if not grade.get("needs_attention"):
        return
    record_queue_clearing_action(tasks_path=tasks_path, apply=apply, now=now)


def evaluate_queue_clearing_pause(
    *,
    tasks_path: Path = COMMITTED_TASKS_PATH,
    apply: bool = True,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Pause dispatch at attention-parked cap; resume after idle clearing work."""
    now = now or datetime.now(UTC)
    policy = _engineering_queue_recovery_policy()
    max_trigger = int(policy["max_attention_parked_tasks"])
    resume_below = int(policy["resume_attention_parked_below"])
    idle_minutes = int(policy["resume_idle_minutes"])

    state = dict(get_queue_clearing_state(tasks_path=tasks_path))
    count = count_attention_parked_tasks(tasks_path=tasks_path)
    pause_active = bool(state.get("pause_active"))
    changes: dict[str, Any] = {}

    if not pause_active and count >= max_trigger:
        state["pause_active"] = True
        state["pause_started_at"] = now.isoformat()
        state.pop("warned_at", None)
        state.pop("resumed_at", None)
        changes["activated"] = True
    elif pause_active:
        pause_started = _parse_iso(str(state.get("pause_started_at") or ""))
        last_action = _parse_iso(str(state.get("last_clearing_action_at") or ""))
        effective_last = last_action
        if pause_started and last_action and last_action < pause_started:
            effective_last = None
        idle_ok = effective_last is not None and (now - effective_last) >= timedelta(
            minutes=idle_minutes
        )
        if count < resume_below and idle_ok:
            state["pause_active"] = False
            state["resumed_at"] = now.isoformat()
            state.pop("pause_started_at", None)
            state.pop("last_clearing_action_at", None)
            state.pop("warned_at", None)
            state.pop("resume_pending", None)
            changes["resumed"] = True
        elif count < resume_below:
            state["resume_pending"] = True
            changes["resume_pending"] = True
        else:
            state.pop("resume_pending", None)

    state["attention_parked_count"] = count
    state["evaluated_at"] = now.isoformat()
    state["should_send_full_queue_warning"] = bool(state.get("pause_active")) and not state.get(
        "warned_at"
    )
    if changes:
        state["last_change"] = changes
    _save_queue_clearing_state(state, tasks_path=tasks_path, apply=apply)
    return state


def mark_queue_clearing_warned(
    *,
    tasks_path: Path = COMMITTED_TASKS_PATH,
    apply: bool = True,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    state = dict(get_queue_clearing_state(tasks_path=tasks_path))
    if not state.get("pause_active"):
        return state
    state["warned_at"] = now.isoformat()
    state["should_send_full_queue_warning"] = False
    _save_queue_clearing_state(state, tasks_path=tasks_path, apply=apply)
    return state


def _park_task_with_cap(
    task_id: str,
    *,
    reason: str,
    tasks_path: Path,
    from_status: str,
    apply: bool,
    parked_policy: str | None = None,
    max_attention: int = DEFAULT_MAX_ATTENTION_PARKED_TASKS,
) -> RecoveryAction:
    return _park_task(
        task_id,
        reason=reason,
        tasks_path=tasks_path,
        from_status=from_status,
        apply=apply,
        parked_policy=parked_policy,
    )


def _infer_parked_policy(reason: str, *, explicit: str | None = None) -> str:
    if explicit:
        return str(explicit).strip().lower()
    lowered = reason.lower()
    if "checks still failing" in lowered or "ci blocked" in lowered:
        return PARKED_POLICY_CI_BLOCKED
    if WORKFLOW_PERMISSION_REASON_RE.search(reason):
        return PARKED_POLICY_WORKFLOW_PERMISSION
    if REBURN_PARKED_REASON_RE.search(reason):
        return PARKED_POLICY_REBURN
    if PREFLIGHT_PARKED_REASON_RE.search(reason):
        return PARKED_POLICY_PREFLIGHT
    if NO_DIFF_PARKED_REASON_RE.search(reason):
        return PARKED_POLICY_NO_DIFF
    if DUPLICATE_PARKED_REASON_RE.search(reason):
        return PARKED_POLICY_DUPLICATE
    return PARKED_POLICY_MANUAL


def _park_task(
    task_id: str,
    *,
    reason: str,
    tasks_path: Path,
    from_status: str,
    apply: bool,
    parked_policy: str | None = None,
    extra_fields: dict[str, Any] | None = None,
) -> RecoveryAction:
    action = RecoveryAction(
        task_id=task_id,
        action="park",
        reason=reason,
        from_status=from_status,
        to_status=PARKED_STATUS,
    )
    if apply:
        mark_task_status(
            task_id,
            PARKED_STATUS,
            path=tasks_path,
            committed_path=tasks_path,
            parked_reason=reason,
            parked_policy=_infer_parked_policy(reason, explicit=parked_policy),
            parked_at=datetime.now(UTC).isoformat(),
            **dict(extra_fields or {}),
        )
    return action


# Describe the *current* park only; cleared on unpark. ``preflight_failures`` is
# history and survives unpark so reburn classification can read it later.
CURRENT_PARK_EVIDENCE_FIELDS: tuple[str, ...] = (
    "parked_preflight_checks",
    "parked_clash_prs",
    "parked_clash_kinds",
    "reburn_cause",
)
_PARK_STATE_FIELDS: tuple[str, ...] = (
    "parked_reason",
    "parked_at",
    "parked_policy",
    *CURRENT_PARK_EVIDENCE_FIELDS,
)


def _preflight_park_fields(
    row: dict[str, Any],
    preflight_report: dict[str, Any],
    *,
    run_id: str | None,
    now: datetime,
) -> dict[str, Any]:
    from value_investor.engineering_preflight import (
        PREFLIGHT_FAILURE_HISTORY_LIMIT,
        preflight_failure_entry,
    )

    entry = preflight_failure_entry(preflight_report, run_id=run_id, at=now.isoformat())
    history = [item for item in list(row.get("preflight_failures") or []) if isinstance(item, dict)]
    history.append(entry)
    return {
        "parked_preflight_checks": list(entry["checks"]),
        "parked_clash_prs": list(entry["clash_prs"]),
        "parked_clash_kinds": list(entry["clash_kinds"]),
        "preflight_failures": history[-PREFLIGHT_FAILURE_HISTORY_LIMIT:],
    }


def park_agent_task(
    task_id: str,
    *,
    reason: str,
    tasks_path: Path = COMMITTED_TASKS_PATH,
    parked_policy: str | None = None,
    apply: bool = True,
    preflight_report: dict[str, Any] | None = None,
    run_id: str | None = None,
    extra_fields: dict[str, Any] | None = None,
) -> RecoveryAction | None:
    """Park an open/failed task from the agent workflow (e.g. workflows permission).

    ``preflight_report`` (``ftse-engineering --json preflight`` output) records the
    failing check names and blocking PRs on the row so recovery can later tell a
    clash park from a pytest/ruff park.
    """
    wanted = str(task_id or "").strip()
    if not wanted:
        return None
    data = load_engineering_tasks(tasks_path)
    row = next(
        (item for item in (data.get("tasks") or []) if str(item.get("id") or "") == wanted),
        None,
    )
    if row is None:
        return None
    from_status = str(row.get("status") or "open")
    if from_status in {"merged", "completed", "cancelled", PARKED_STATUS}:
        return None
    fields = dict(extra_fields or {})
    if preflight_report:
        fields.update(
            _preflight_park_fields(row, preflight_report, run_id=run_id, now=datetime.now(UTC))
        )
    return _park_task(
        wanted,
        reason=reason,
        tasks_path=tasks_path,
        from_status=from_status,
        apply=apply,
        parked_policy=parked_policy or PARKED_POLICY_WORKFLOW_PERMISSION,
        extra_fields=fields,
    )


def unpark_agent_task(
    task_id: str,
    *,
    reason: str,
    tasks_path: Path = COMMITTED_TASKS_PATH,
    apply: bool = True,
) -> RecoveryAction | None:
    """Reopen a parked task for engineering-agent dispatch (queue clearing triage)."""
    from value_investor.engineering_tasks import _write_task_queue

    wanted = str(task_id or "").strip()
    if not wanted:
        return None
    data = load_engineering_tasks(tasks_path)
    row = next(
        (item for item in (data.get("tasks") or []) if str(item.get("id") or "") == wanted),
        None,
    )
    if row is None:
        return None
    from_status = str(row.get("status") or "")
    if from_status != PARKED_STATUS:
        return None
    action = RecoveryAction(
        task_id=wanted,
        action="unpark",
        reason=reason,
        from_status=from_status,
        to_status="open",
    )
    if not apply:
        return action
    prior_row = dict(row)
    row["status"] = "open"
    for key in _PARK_STATE_FIELDS:
        row.pop(key, None)
    tasks_path = Path(tasks_path)
    tasks_path.parent.mkdir(parents=True, exist_ok=True)
    _write_task_queue(data, path=tasks_path)
    maybe_record_queue_clearing_action(
        prior_row,
        new_status="open",
        tasks_path=tasks_path,
        apply=True,
    )
    evaluate_queue_clearing_pause(tasks_path=tasks_path, apply=True)
    try:
        from value_investor.engineering_queue import refresh_engineering_queue_ui

        refresh_engineering_queue_ui(tasks_path=tasks_path)
    except OSError:
        pass
    return action


def cancel_agent_task(
    task_id: str,
    *,
    reason: str,
    tasks_path: Path = COMMITTED_TASKS_PATH,
    cancelled_policy: str | None = None,
    apply: bool = True,
) -> RecoveryAction | None:
    """Cancel a parked/open/failed/pr_open task (manual triage; does not unpark)."""
    wanted = str(task_id or "").strip()
    if not wanted:
        return None
    data = load_engineering_tasks(tasks_path)
    row = next(
        (item for item in (data.get("tasks") or []) if str(item.get("id") or "") == wanted),
        None,
    )
    if row is None:
        return None
    from_status = str(row.get("status") or "")
    if from_status in {"merged", "completed", "cancelled"}:
        return None
    policy = str(cancelled_policy or "").strip() or "manual"
    action = RecoveryAction(
        task_id=wanted,
        action="cancel",
        reason=reason,
        from_status=from_status,
        to_status="cancelled",
    )
    if not apply:
        return action
    mark_task_status(
        wanted,
        "cancelled",
        path=tasks_path,
        committed_path=tasks_path,
        cancelled_reason=reason,
        cancelled_policy=policy,
    )
    evaluate_queue_clearing_pause(tasks_path=tasks_path, apply=True)
    try:
        from value_investor.engineering_queue import refresh_engineering_queue_ui

        refresh_engineering_queue_ui(tasks_path=tasks_path)
    except OSError:
        pass
    return action


def cancel_resolved_workflow_failure_tasks(
    *,
    tasks_path: Path = COMMITTED_TASKS_PATH,
    repo: str | None = None,
    token: str | None = None,
    latest_success_by_workflow: dict[str, dict[str, Any]] | None = None,
    apply: bool = True,
) -> list[RecoveryAction]:
    """
    Cancel workflow_failure tasks when the named workflow has succeeded
    after the failure run that minted the task (transient / already-healed).

    Open tasks are cancelled. A parked ``workflow_permission`` row is cancelled
    the same way: that park is the agent's guess that a workflow push needs a
    PAT scope, and a later success means the failure no longer needs a push.
    """
    data = load_engineering_tasks(tasks_path)
    cancelled: list[RecoveryAction] = []
    success_cache = dict(latest_success_by_workflow or {})

    for row in list(data.get("tasks") or []):
        status = str(row.get("status") or "")
        parked_policy = str(row.get("parked_policy") or "").strip()
        if status == "open":
            pass
        elif status == PARKED_STATUS and parked_policy == PARKED_POLICY_WORKFLOW_PERMISSION:
            pass
        else:
            continue
        if str(row.get("source") or "") != "workflow_failure":
            continue
        evidence = row.get("evidence") or {}
        workflow = str(evidence.get("workflow") or "").strip()
        if not workflow:
            continue
        failure_run_id_raw = evidence.get("run_id")
        try:
            failure_run_id = int(failure_run_id_raw) if failure_run_id_raw is not None else None
        except (TypeError, ValueError):
            failure_run_id = None

        if workflow not in success_cache:
            success_cache[workflow] = (
                _latest_workflow_success_run(workflow, repo=repo, token=token) or {}
            )
        success = success_cache.get(workflow) or {}
        if not success:
            continue
        try:
            success_run_id = int(success.get("id")) if success.get("id") is not None else None
        except (TypeError, ValueError):
            success_run_id = None

        healed = False
        if failure_run_id is not None and success_run_id is not None:
            healed = success_run_id > failure_run_id
        else:
            success_at = _parse_iso(
                str(success.get("created_at") or success.get("updated_at") or "")
            )
            failure_at = _parse_iso(
                str(
                    evidence.get("failed_at")
                    or row.get("created_at")
                    or row.get("compiled_at")
                    or ""
                )
            )
            if success_at is not None and failure_at is not None:
                healed = success_at > failure_at
            elif success_at is not None and failure_run_id is None:
                healed = True

        if not healed:
            continue

        task_id = str(row.get("id") or "")
        reason = (
            f"workflow {workflow} recovered "
            f"(success run {success_run_id or 'unknown'} after failure "
            f"{failure_run_id or 'unknown'})"
        )
        action = RecoveryAction(
            task_id=task_id,
            action="cancel_resolved_workflow_failure",
            reason=reason,
            from_status=status,
            to_status="cancelled",
        )
        if apply:
            mark_task_status(
                task_id,
                "cancelled",
                path=tasks_path,
                cancelled_reason=reason,
                cancelled_policy="workflow_recovered",
            )
        cancelled.append(action)
    return cancelled


def park_workflow_permission_blocked_tasks(
    *,
    tasks_path: Path = COMMITTED_TASKS_PATH,
    recent_agent_failures: list[dict[str, Any]] | None = None,
    apply: bool = True,
) -> list[RecoveryAction]:
    """
    Park open tasks that allow workflow-file edits when engineering-agent is
    failing and no PR can be opened (PAT lacks Workflows permission).
    """
    failures = list(recent_agent_failures or [])
    if not failures:
        return []
    data = load_engineering_tasks(tasks_path)
    parked: list[RecoveryAction] = []
    reason = (
        "engineering-agent cannot push .github/workflows changes without "
        "WORKFLOW_DISPATCH_PAT Workflows permission — parked for manual fix or PAT update"
    )
    for row in list(data.get("tasks") or []):
        if str(row.get("status") or "") != "open":
            continue
        if not task_allows_workflow_files(row):
            continue
        parked.append(
            _park_task(
                str(row.get("id") or ""),
                reason=reason,
                tasks_path=tasks_path,
                from_status="open",
                apply=apply,
                parked_policy=PARKED_POLICY_WORKFLOW_PERMISSION,
            )
        )
    return parked


def record_agent_no_diff_run(
    task_id: str,
    *,
    tasks_path: Path = COMMITTED_TASKS_PATH,
    max_runs: int = DEFAULT_MAX_NO_DIFF_RUNS,
    apply: bool = True,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Increment no-diff counter; park when the cap is reached."""
    now = now or datetime.now(UTC)
    data = load_engineering_tasks(tasks_path)
    row = next(
        (item for item in data.get("tasks") or [] if str(item.get("id") or "") == task_id),
        None,
    )
    if row is None:
        return {"recorded": False, "skipped": True, "reason": f"task {task_id} not found"}
    if str(row.get("status") or "open") != "open":
        return {
            "recorded": False,
            "skipped": True,
            "reason": f"task {task_id} is {row.get('status')} (expected open)",
        }

    count = int(row.get("no_diff_count") or 0) + 1
    stamp = now.isoformat()
    if count >= max(1, int(max_runs)):
        reason = f"agent produced no code changes {count} time(s) (cap {max_runs}) — manual review"
        if apply:
            mark_task_status(
                task_id,
                PARKED_STATUS,
                path=tasks_path,
                committed_path=tasks_path,
                parked_reason=reason,
                parked_at=stamp,
                no_diff_count=count,
                last_no_diff_at=stamp,
                parked_policy=PARKED_POLICY_NO_DIFF,
            )
        return {
            "recorded": True,
            "task_id": task_id,
            "no_diff_count": count,
            "parked": True,
            "parked_reason": reason,
        }

    if apply:
        mark_task_status(
            task_id,
            "open",
            path=tasks_path,
            committed_path=tasks_path,
            no_diff_count=count,
            last_no_diff_at=stamp,
        )
    return {
        "recorded": True,
        "task_id": task_id,
        "no_diff_count": count,
        "parked": False,
        "remaining_before_park": max(1, int(max_runs)) - count,
    }


def retry_failed_tasks(
    *,
    tasks_path: Path = COMMITTED_TASKS_PATH,
    max_retries: int = DEFAULT_MAX_AGENT_RETRIES,
    cooldown_hours: int = DEFAULT_RETRY_COOLDOWN_HOURS,
    apply: bool = True,
    now: datetime | None = None,
) -> tuple[list[str], list[RecoveryAction]]:
    """Reopen failed tasks when retries remain and cooldown has elapsed."""
    now = now or datetime.now(UTC)
    cooldown = timedelta(hours=max(1, int(cooldown_hours)))
    reopened: list[str] = []
    parked: list[RecoveryAction] = []
    data = load_engineering_tasks(tasks_path)

    for row in data.get("tasks") or []:
        if str(row.get("status") or "") != "failed":
            continue
        task_id = str(row.get("id") or "")
        if not task_id:
            continue
        failures = int(row.get("failure_count") or 1)
        last_failed = _parse_iso(str(row.get("last_failed_at") or row.get("completed_at") or ""))

        if failures >= max_retries:
            parked.append(
                _park_task(
                    task_id,
                    reason=f"agent failed {failures} time(s) — manual review",
                    tasks_path=tasks_path,
                    from_status="failed",
                    apply=apply,
                )
            )
            continue

        if last_failed is not None and (now - last_failed) < cooldown:
            continue

        if apply:
            mark_task_status(
                task_id,
                "open",
                path=tasks_path,
                recovered_at=now.isoformat(),
                recovery_note=f"auto-retry {failures}/{max_retries} after agent failure",
            )
        reopened.append(task_id)

    return reopened, parked


def park_ci_blocked_pr_open_tasks(
    *,
    tasks_path: Path = COMMITTED_TASKS_PATH,
    open_prs: list[dict[str, Any]] | None = None,
    repo: str | None = None,
    token: str | None = None,
    ci_red_hours: int = DEFAULT_CI_RED_PARK_HOURS,
    apply: bool = True,
    now: datetime | None = None,
) -> list[RecoveryAction]:
    """Park pr_open tasks whose draft PR has only failing checks for long enough."""
    now = now or datetime.now(UTC)
    threshold = timedelta(hours=max(1, int(ci_red_hours)))
    pr_by_branch = _open_pr_by_branch(open_prs or [])
    parked: list[RecoveryAction] = []
    data = load_engineering_tasks(tasks_path)

    for row in data.get("tasks") or []:
        if str(row.get("status") or "") != IN_FLIGHT_STATUS:
            continue
        task_id = str(row.get("id") or "")
        branch = str(row.get("branch_name") or "").strip()
        if not task_id or not branch:
            continue
        pr = pr_by_branch.get(branch)
        if pr is None:
            continue
        pr_number = pr.get("number")
        if pr_number is None:
            continue

        check_state = _pr_check_state(int(pr_number), repo=repo, token=token)
        if not check_state.get("available") or not check_state.get("all_failed"):
            continue

        latest = check_state.get("latest_check_at")
        if isinstance(latest, datetime) and (now - latest) < threshold:
            continue

        parked.append(
            _park_task(
                task_id,
                reason=(
                    f"draft PR #{pr_number} checks still failing — "
                    "queue unblocked for manual review"
                ),
                tasks_path=tasks_path,
                from_status=IN_FLIGHT_STATUS,
                apply=apply,
            )
        )

    return parked


def _latest_commit_subject(
    branch: str,
    *,
    repo: str | None = None,
    token: str | None = None,
) -> str | None:
    branch = str(branch or "").strip()
    repo = repo or _github_repo()
    if not branch or not repo:
        return None
    token = token or _github_token()
    if not token:
        return None
    owner, name = repo.split("/", 1)
    try:
        commits = _github_api_get(
            f"/repos/{owner}/{name}/commits?sha={urllib.parse.quote(branch, safe='')}&per_page=1",
            token=token,
        )
    except (OSError, ValueError, RuntimeError):
        return None
    if not isinstance(commits, list) or not commits:
        return None
    message = str((commits[0].get("commit") or {}).get("message") or "")
    return message.splitlines()[0].strip() if message else None


def park_hunter_pr_if_unfixable(
    *,
    branch: str,
    tasks_path: Path = COMMITTED_TASKS_PATH,
    open_prs: list[dict[str, Any]] | None = None,
    repo: str | None = None,
    token: str | None = None,
    apply: bool = True,
    base_ref: str = "origin/main",
    head_ref: str = "HEAD",
    cwd: Path | None = None,
    max_attention_parked: int | None = None,
    trust_local_gate: bool = False,
) -> RecoveryAction | None:
    """Park a hunter open/pr_open task when CI is red and hunter-fix cannot recover it.

    When trust_local_gate is True (hunter-fix post-verify), skip the GitHub
    check-run all-failed requirement — a fresh push often leaves checks pending.
    """
    from value_investor.engineering_queue import task_id_from_branch
    from value_investor.hunter_auto_merge import (
        evaluate_hunter_merge_gate,
        hunter_fix_eligible,
        is_parked_source_hunter_task,
        load_hunter_task_for_branch,
    )
    from value_investor.hunter_fix_agent import latest_commit_is_hunter_fix

    branch = str(branch or "").strip()
    task_id = task_id_from_branch(branch)
    if not task_id:
        return None
    data = load_engineering_tasks(tasks_path)
    row = next(
        (item for item in data.get("tasks") or [] if str(item.get("id") or "") == task_id), None
    )
    if not isinstance(row, dict):
        return None
    status = str(row.get("status") or "")
    # Accept open as well as pr_open: hunter PRs sometimes stay "open" if
    # mark-pr-open never landed, and fail→park must still reclaim the slot.
    if status not in {IN_FLIGHT_STATUS, DISPATCHABLE_STATUS}:
        return None
    task = load_hunter_task_for_branch(branch, tasks_path=tasks_path)
    if task is None or not is_parked_source_hunter_task(task):
        return None

    pr = _open_pr_by_branch(open_prs or []).get(branch)
    if pr is None or pr.get("number") is None:
        return None
    if not trust_local_gate:
        check_state = _pr_check_state(int(pr["number"]), repo=repo, token=token)
        if not check_state.get("available") or not check_state.get("all_failed"):
            return None

    workdir = Path(cwd or Path.cwd())
    import subprocess

    diff = subprocess.run(
        ["git", "diff", "--name-only", f"{base_ref}...{head_ref}"],
        check=False,
        capture_output=True,
        text=True,
        cwd=workdir,
    )
    changed_files = [line.strip() for line in diff.stdout.splitlines() if line.strip()]
    gate = evaluate_hunter_merge_gate(
        task=task,
        changed_files=changed_files,
        base_ref=base_ref,
        head_ref=head_ref,
        cwd=workdir,
    )
    if gate.ok:
        return None
    eligible, eligibility_reason, _fix_kind = hunter_fix_eligible(task=task, gate=gate)
    fix_commit = latest_commit_is_hunter_fix(cwd=workdir)
    subject = _latest_commit_subject(branch, repo=repo, token=token) or ""
    fix_attempted = fix_commit or subject.startswith("chore(hunter-fix):")

    # Another distinct fix kind can still run — do not park yet.
    if eligible:
        return None

    reason = eligibility_reason
    if fix_attempted:
        reason = f"hunter-fix exhausted — gate still failing: {gate.reason}"
    elif not eligible:
        reason = f"hunter PR unfixable — {eligibility_reason}; gate: {gate.reason}"

    policy_cfg = _engineering_queue_recovery_policy()
    max_attention = (
        int(max_attention_parked)
        if max_attention_parked is not None
        else int(policy_cfg["max_attention_parked_tasks"])
    )
    return _park_task_with_cap(
        task_id,
        reason=reason[:500],
        tasks_path=tasks_path,
        from_status=status,
        apply=apply,
        parked_policy=PARKED_POLICY_HUNTER_UNFIXABLE,
        max_attention=max_attention,
    )


def park_unfixable_pr_open_tasks(
    *,
    tasks_path: Path = COMMITTED_TASKS_PATH,
    open_prs: list[dict[str, Any]] | None = None,
    repo: str | None = None,
    token: str | None = None,
    apply: bool = True,
    cwd: Path | None = None,
    max_attention_parked: int | None = None,
) -> list[RecoveryAction]:
    """Park pr_open hunter tasks that are deterministically unfixable (free queue slots)."""
    if not _engineering_queue_recovery_policy().get("immediate_park_unfixable_pr"):
        return []
    pr_by_branch = _open_pr_by_branch(open_prs or [])
    parked: list[RecoveryAction] = []
    seen: set[str] = set()
    for branch in pr_by_branch:
        if branch in seen:
            continue
        seen.add(branch)
        action = park_hunter_pr_if_unfixable(
            branch=branch,
            tasks_path=tasks_path,
            open_prs=open_prs,
            repo=repo,
            token=token,
            apply=apply,
            cwd=cwd,
            max_attention_parked=max_attention_parked,
        )
        if action is not None:
            parked.append(action)
    return parked


def _merged_pulls_from_api_rows(pulls: Any) -> list[dict[str, Any]]:
    if not isinstance(pulls, list):
        return []
    merged = [dict(row) for row in pulls if row.get("merged_at")]
    merged.sort(key=lambda row: str(row.get("merged_at") or ""), reverse=True)
    return merged


def _find_merged_pull_via_gh(branch: str) -> dict[str, Any] | None:
    """CLI fallback when the REST ``head=`` filter returns empty (Actions flakes)."""
    branch = str(branch or "").strip()
    if not branch:
        return None
    try:
        completed = subprocess.run(
            [
                "gh",
                "pr",
                "list",
                "--head",
                branch,
                "--state",
                "merged",
                "--limit",
                "5",
                "--json",
                "number,url,mergedAt,headRefName",
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("gh merged-PR fallback failed for %s: %s", branch, exc)
        return None
    if completed.returncode != 0:
        logger.warning(
            "gh merged-PR fallback non-zero for %s: %s",
            branch,
            (completed.stderr or completed.stdout or "").strip()[:240],
        )
        return None
    try:
        rows = json.loads(completed.stdout or "[]")
    except json.JSONDecodeError:
        return None
    if not isinstance(rows, list) or not rows:
        return None
    rows = [row for row in rows if row.get("mergedAt") or row.get("merged_at")]
    if not rows:
        return None
    rows.sort(key=lambda row: str(row.get("mergedAt") or row.get("merged_at") or ""), reverse=True)
    top = dict(rows[0])
    # Normalize to REST-shaped keys used by mark_task_merged_for_branch.
    if top.get("mergedAt") and not top.get("merged_at"):
        top["merged_at"] = top["mergedAt"]
    if top.get("url") and not top.get("html_url"):
        top["html_url"] = top["url"]
    return top


def find_merged_pull_by_number(
    pr_number: int,
    *,
    repo: str | None = None,
    token: str | None = None,
) -> dict[str, Any] | None:
    """Return a pull when GitHub shows it as merged (by PR number)."""
    try:
        number = int(pr_number)
    except (TypeError, ValueError):
        return None
    if number <= 0:
        return None
    repo = repo or _github_repo()
    token = token or _github_token()
    if not repo or not token:
        return None
    owner, name = repo.split("/", 1)
    try:
        pr = _github_api_get(f"/repos/{owner}/{name}/pulls/{number}", token=token)
    except (OSError, ValueError, RuntimeError) as exc:
        logger.warning("Merged PR #%s lookup failed: %s", number, exc)
        return None
    if not isinstance(pr, dict) or not pr.get("merged_at"):
        return None
    return dict(pr)


def find_merged_pull_for_branch(
    branch: str,
    *,
    repo: str | None = None,
    token: str | None = None,
) -> dict[str, Any] | None:
    """Return the most recently merged closed PR for a head branch, if any.

    Uses a URL-encoded REST ``head=`` query, then falls back to ``gh pr list``
    when the API returns an empty list (observed on some Actions runners).
    """
    branch = str(branch or "").strip()
    repo = repo or _github_repo()
    if not branch or not repo:
        return None
    token = token or _github_token()
    if not token:
        return None
    owner, name = repo.split("/", 1)
    head = f"{owner}:{branch}"
    query = urllib.parse.urlencode({"state": "closed", "head": head, "per_page": "10"})
    try:
        pulls = _github_api_get(f"/repos/{owner}/{name}/pulls?{query}", token=token)
    except (OSError, ValueError, RuntimeError) as exc:
        logger.warning("Merged PR lookup failed for %s: %s", branch, exc)
        pulls = None
    merged = _merged_pulls_from_api_rows(pulls)
    if merged:
        return merged[0]
    fallback = _find_merged_pull_via_gh(branch)
    if fallback:
        logger.info(
            "Merged PR for %s resolved via gh fallback (#%s)", branch, fallback.get("number")
        )
        return fallback
    return None


def find_open_pull_for_branch(
    branch: str,
    *,
    repo: str | None = None,
    token: str | None = None,
) -> dict[str, Any] | None:
    """Return an open (including draft) PR for a head branch, if any."""
    branch = str(branch or "").strip()
    repo = repo or _github_repo()
    if not branch or not repo:
        return None
    token = token or _github_token()
    if not token:
        return None
    owner, name = repo.split("/", 1)
    head = f"{owner}:{branch}"
    try:
        pulls = _github_api_get(
            f"/repos/{owner}/{name}/pulls?state=open&head={head}&per_page=5",
            token=token,
        )
    except (OSError, ValueError, RuntimeError) as exc:
        logger.warning("Open PR lookup failed for %s: %s", branch, exc)
        return None
    if not isinstance(pulls, list) or not pulls:
        return None
    return dict(pulls[0])


def _normalize_open_pr_row(pr: dict[str, Any], *, branch: str | None = None) -> dict[str, Any]:
    """Normalize gh/API PR payloads to the headRefName shape used by recover."""
    head = pr.get("head") if isinstance(pr.get("head"), dict) else {}
    head_ref = str(
        branch or pr.get("headRefName") or pr.get("head_branch") or head.get("ref") or ""
    ).strip()
    number = pr.get("number")
    html_url = str(pr.get("html_url") or pr.get("url") or "").strip()
    row: dict[str, Any] = {"headRefName": head_ref}
    if number is not None:
        try:
            row["number"] = int(number)
        except (TypeError, ValueError):
            pass
    if html_url:
        row["html_url"] = html_url
        row["url"] = html_url
    return row


def _resolve_open_pr_for_branch(
    branch: str,
    *,
    open_prs: list[dict[str, Any]] | None = None,
    repo: str | None = None,
    token: str | None = None,
) -> dict[str, Any] | None:
    """Prefer an ``open_prs`` snapshot row; fall back to a live GitHub lookup.

    Snapshot rows must include a PR ``number`` (as from ``gh pr list --json``).
    A bare ``headRefName`` alone is not enough — that would let callers invent
    stamp lag. Live API confirmation is required when the number is missing.
    """
    branch = str(branch or "").strip()
    if not branch:
        return None
    for row in open_prs or []:
        head = str(row.get("headRefName") or row.get("head_branch") or "").strip()
        if head != branch:
            continue
        if row.get("number") is not None:
            return _normalize_open_pr_row(row, branch=branch)
        break
    live = find_open_pull_for_branch(branch, repo=repo, token=token)
    if live:
        return _normalize_open_pr_row(live, branch=branch)
    return None


def list_pr_open_stamp_lag_tasks(
    *,
    tasks_path: Path = COMMITTED_TASKS_PATH,
    open_prs: list[dict[str, Any]] | None = None,
    repo: str | None = None,
    token: str | None = None,
) -> list[dict[str, Any]]:
    """Return ``open`` tasks whose engineering branch already has an open GitHub PR.

    This is the inverse of merge-sync lag: the PR exists (often undrafted and
    CI-green) but orphan reconcile or a raced recover cleared ``pr_open`` /
    ``branch_name``, so scoped auto-merge refuses with
    ``task status is 'open', expected pr_open``.
    """
    lagged: list[dict[str, Any]] = []
    data = load_engineering_tasks(tasks_path)
    for row in data.get("tasks") or []:
        if row.get("merged_at"):
            continue
        if str(row.get("status") or "") != DISPATCHABLE_STATUS:
            continue
        task_id = str(row.get("id") or "")
        branch = str(row.get("branch_name") or "").strip()
        if not branch:
            branch = engineering_branch_for_task_id(task_id) or ""
        if not branch:
            continue
        pr = _resolve_open_pr_for_branch(branch, open_prs=open_prs, repo=repo, token=token)
        if not pr:
            continue
        lagged.append(
            {
                "task_id": task_id,
                "branch": branch,
                "status": DISPATCHABLE_STATUS,
                "pr_number": pr.get("number"),
                "pr_url": pr.get("html_url") or pr.get("url"),
            }
        )
    return lagged


def reconcile_open_tasks_with_live_prs(
    *,
    tasks_path: Path = COMMITTED_TASKS_PATH,
    open_prs: list[dict[str, Any]] | None = None,
    repo: str | None = None,
    token: str | None = None,
    apply: bool = True,
) -> list[str]:
    """Restamp ``open`` → ``pr_open`` when GitHub already has an open eng PR.

    Used by ops-monitor autofix / recover-queue and by try-auto-merge heal.
    """
    restamped: list[str] = []
    for lag in list_pr_open_stamp_lag_tasks(
        tasks_path=tasks_path,
        open_prs=open_prs,
        repo=repo,
        token=token,
    ):
        task_id = str(lag.get("task_id") or "")
        branch = str(lag.get("branch") or "").strip()
        if not task_id or not branch:
            continue
        if apply:
            pr_number = lag.get("pr_number")
            mark_task_status(
                task_id,
                IN_FLIGHT_STATUS,
                path=tasks_path,
                committed_path=tasks_path,
                branch_name=branch,
                pr_url=str(lag.get("pr_url") or "") or None,
                pr_number=int(pr_number) if pr_number is not None else None,
            )
        restamped.append(task_id)
    return restamped


def augment_open_prs_with_live_lookups(
    *,
    tasks_path: Path = COMMITTED_TASKS_PATH,
    open_prs: list[dict[str, Any]] | None = None,
    repo: str | None = None,
    token: str | None = None,
) -> list[dict[str, Any]]:
    """Ensure in-flight task branches appear in the open-PR snapshot.

    Prevents orphan reconcile from resetting a fresh ``pr_open`` stamp when the
    workflow's ``gh pr list`` snapshot raced ahead of (or behind) the just-opened PR.
    """
    mapping = _open_pr_by_branch(list(open_prs or []))
    data = load_engineering_tasks(tasks_path)
    for row in data.get("tasks") or []:
        if str(row.get("status") or "") != IN_FLIGHT_STATUS:
            continue
        task_id = str(row.get("id") or "")
        branch = str(row.get("branch_name") or "").strip()
        if not branch:
            branch = engineering_branch_for_task_id(task_id) or ""
        if not branch or branch in mapping:
            continue
        pr = find_open_pull_for_branch(branch, repo=repo, token=token)
        if not pr:
            continue
        mapping[branch] = _normalize_open_pr_row(pr, branch=branch)
    return list(mapping.values())


def list_merge_sync_lag_tasks(
    *,
    tasks_path: Path = COMMITTED_TASKS_PATH,
    repo: str | None = None,
    token: str | None = None,
) -> list[dict[str, Any]]:
    """Return open/pr_open tasks whose engineering PR already merged on GitHub.

    This is the queue-file vs GitHub desync that appears after a human (or
    scoped auto) merge until mark-merged / recover commits the stamp.
    """
    lagged: list[dict[str, Any]] = []
    data = load_engineering_tasks(tasks_path)
    for row in data.get("tasks") or []:
        if row.get("merged_at"):
            continue
        status = str(row.get("status") or "")
        if status not in {IN_FLIGHT_STATUS, DISPATCHABLE_STATUS}:
            continue
        task_id = str(row.get("id") or "")
        branch = str(row.get("branch_name") or "").strip()
        if not branch:
            branch = engineering_branch_for_task_id(task_id) or ""
        pr: dict[str, Any] | None = None
        raw_number = row.get("pr_number")
        if raw_number is not None:
            pr = find_merged_pull_by_number(raw_number, repo=repo, token=token)
        if not pr and branch:
            pr = find_merged_pull_for_branch(branch, repo=repo, token=token)
        if not pr or not pr.get("merged_at"):
            continue
        if not branch:
            branch = engineering_branch_for_task_id(task_id) or ""
        lagged.append(
            {
                "task_id": task_id,
                "branch": branch,
                "status": status,
                "pr_number": pr.get("number"),
                "pr_url": pr.get("html_url") or pr.get("url"),
                "merged_at": pr.get("merged_at"),
            }
        )
    return lagged


def reconcile_merged_pr_open_tasks(
    *,
    tasks_path: Path = COMMITTED_TASKS_PATH,
    repo: str | None = None,
    token: str | None = None,
    apply: bool = True,
) -> list[str]:
    """
    Mark pr_open/open tasks merged when their engineering PR merged on GitHub.

    Runs before orphan reconcile so merged tasks are not reset to open.
    Prefers ``pr_number`` lookup when stamped, then branch head lookup (with gh
    fallback).
    """
    merged_ids: list[str] = []
    data = load_engineering_tasks(tasks_path)
    for row in data.get("tasks") or []:
        if row.get("merged_at"):
            continue
        status = str(row.get("status") or "")
        if status not in {IN_FLIGHT_STATUS, DISPATCHABLE_STATUS}:
            continue
        task_id = str(row.get("id") or "")
        branch = str(row.get("branch_name") or "").strip()
        if not branch:
            branch = engineering_branch_for_task_id(task_id) or ""
        pr: dict[str, Any] | None = None
        raw_number = row.get("pr_number")
        if raw_number is not None:
            pr = find_merged_pull_by_number(raw_number, repo=repo, token=token)
        if not pr and branch:
            pr = find_merged_pull_for_branch(branch, repo=repo, token=token)
        if not pr or not pr.get("merged_at"):
            continue
        if not branch:
            branch = engineering_branch_for_task_id(task_id) or ""
        if not branch:
            continue
        if apply:
            mark_task_merged_for_branch(
                branch,
                path=tasks_path,
                committed_path=tasks_path,
                pr_url=str(pr.get("html_url") or pr.get("url") or ""),
                pr_number=int(pr["number"]) if pr.get("number") is not None else None,
            )
        merged_ids.append(task_id)
    return merged_ids


def recover_engineering_queue(
    *,
    tasks_path: Path = COMMITTED_TASKS_PATH,
    open_prs: list[dict[str, Any]] | None = None,
    repo: str | None = None,
    token: str | None = None,
    apply: bool = True,
    max_agent_retries: int = DEFAULT_MAX_AGENT_RETRIES,
    retry_cooldown_hours: int = DEFAULT_RETRY_COOLDOWN_HOURS,
    ci_red_park_hours: int = DEFAULT_CI_RED_PARK_HOURS,
    recent_agent_failures: list[dict[str, Any]] | None = None,
    latest_success_by_workflow: dict[str, dict[str, Any]] | None = None,
) -> RecoveryResult:
    """
    Run queue self-repair in order:
    1. Mark merged when GitHub shows a merged engineering PR
    2. Cancel workflow_failure tasks whose workflow has already recovered
       (including a parked workflow_permission mislabel)
    3. Restamp ``open`` → ``pr_open`` when a live eng PR exists (stamp lag)
    4. Reconcile orphaned pr_open → open (after live open-PR augmentation)
    5. Retry cooled-down failed tasks (or park when retries exhausted)
    6. Park pr_open hunter tasks that are deterministically unfixable
    7. Park pr_open tasks blocked on long-running red CI
    8. Park open workflow-path tasks when agent push is permission-blocked
    """
    result = RecoveryResult()

    result.merged = reconcile_merged_pr_open_tasks(
        tasks_path=tasks_path,
        repo=repo,
        token=token,
        apply=apply,
    )

    from value_investor.hunter_auto_merge import reconcile_superseded_parked_hunter_tasks

    for row in reconcile_superseded_parked_hunter_tasks(
        tasks_path=tasks_path,
        apply=apply,
    ):
        result.cancelled.append(
            RecoveryAction(
                task_id=str(row.get("task_id") or ""),
                action="cancel_superseded_hunter",
                reason=str(row.get("detail") or "hunter ticker already resolved on main"),
                from_status=str(row.get("from_status") or "open"),
                to_status="cancelled",
            )
        )

    result.cancelled.extend(
        cancel_resolved_workflow_failure_tasks(
            tasks_path=tasks_path,
            repo=repo,
            token=token,
            latest_success_by_workflow=latest_success_by_workflow,
            apply=apply,
        )
    )

    result.restamped = reconcile_open_tasks_with_live_prs(
        tasks_path=tasks_path,
        open_prs=open_prs,
        repo=repo,
        token=token,
        apply=apply,
    )

    augmented_open_prs = augment_open_prs_with_live_lookups(
        tasks_path=tasks_path,
        open_prs=open_prs,
        repo=repo,
        token=token,
    )

    if apply:
        reconcile = reconcile_orphaned_pr_open_tasks(
            tasks_path=tasks_path,
            open_prs=augmented_open_prs,
        )
    else:
        reconcile = {"reset": []}
    result.reconciled = list(reconcile.get("reset") or [])

    reopened, parked_failed = retry_failed_tasks(
        tasks_path=tasks_path,
        max_retries=max_agent_retries,
        cooldown_hours=retry_cooldown_hours,
        apply=apply,
    )
    result.reopened = reopened
    result.parked.extend(parked_failed)

    recovery_policy = _engineering_queue_recovery_policy()
    result.parked.extend(
        park_unfixable_pr_open_tasks(
            tasks_path=tasks_path,
            open_prs=augmented_open_prs,
            repo=repo,
            token=token,
            apply=apply,
            max_attention_parked=int(recovery_policy["max_attention_parked_tasks"]),
        )
    )

    result.parked.extend(
        park_ci_blocked_pr_open_tasks(
            tasks_path=tasks_path,
            open_prs=augmented_open_prs,
            repo=repo,
            token=token,
            ci_red_hours=int(recovery_policy["ci_red_park_hours"]),
            apply=apply,
        )
    )

    result.parked.extend(
        park_workflow_permission_blocked_tasks(
            tasks_path=tasks_path,
            recent_agent_failures=recent_agent_failures,
            apply=apply,
        )
    )

    from value_investor.hunter_url_monitor import monitor_merged_hunter_allowlist_urls

    result.hunter_url_monitor = monitor_merged_hunter_allowlist_urls(
        tasks_path=tasks_path,
        committed_path=tasks_path,
        apply=apply,
    ).to_dict()

    recovery_policy = _engineering_queue_recovery_policy()
    if recovery_policy.get("tier1_housekeep_on_recover"):
        # Self-heal parked backlog *before* evaluate_queue_clearing_pause so a
        # resolved/superseded/healed park can avert the full-queue warning email.
        result.housekeep = housekeep_parked_tasks(
            tasks_path=tasks_path,
            apply=apply,
            auto_cancel_no_diff_cap=_auto_cancel_no_diff_cap_enabled(
                recovery_policy,
                tasks_path=tasks_path,
            ),
            auto_cancel_superseded_parked_hunter=bool(
                recovery_policy.get("auto_cancel_superseded_parked_hunter")
            ),
            auto_cancel_mis_scoped_allowlist=bool(
                recovery_policy.get("auto_cancel_mis_scoped_allowlist")
            ),
            auto_cancel_resolved_gap_closure=bool(
                recovery_policy.get("auto_cancel_resolved_gap_closure")
            ),
            auto_cancel_superseded_gap_closure=bool(
                recovery_policy.get("auto_cancel_superseded_gap_closure")
            ),
            auto_unpark_healed_preflight=bool(recovery_policy.get("auto_unpark_healed_preflight")),
            open_prs=list(augmented_open_prs or open_prs or []),
        ).to_dict()

        from value_investor.library_stall_task_triage import triage_library_stall_tasks

        stall_result = triage_library_stall_tasks(
            tasks_path=tasks_path,
            apply=apply,
            auto_cancel_superseded=bool(
                recovery_policy.get("auto_cancel_superseded_library_stall")
            ),
            auto_cancel_resolved=bool(recovery_policy.get("auto_cancel_resolved_library_stall")),
            auto_annotate=bool(recovery_policy.get("auto_annotate_library_stall_triage")),
            auto_reframe_bundled=bool(recovery_policy.get("auto_reframe_bundled_library_stall")),
            auto_reframe_reburn_when_cleared=bool(
                recovery_policy.get("auto_reframe_reburn_when_cleared")
            ),
            auto_unpark_cleared_reburn=bool(
                recovery_policy.get("auto_unpark_cleared_reburn_library_stall")
            ),
            open_prs=list(augmented_open_prs or open_prs or []),
            recent_agent_failures=recent_agent_failures,
        )
        stall_payload = stall_result.to_dict()
        result.library_stall_triage = stall_payload
        hk = dict(result.housekeep)
        hk["library_stall_triage"] = stall_payload
        hk["action_count"] = int(hk.get("action_count") or 0) + int(
            stall_payload.get("action_count") or 0
        )
        for key in ("cancelled", "annotated"):
            hk[key] = list(hk.get(key) or []) + [
                row.to_dict() for row in getattr(stall_result, key)
            ]
        if stall_result.reframed:
            hk.setdefault("reframed", [])
            hk["reframed"] = list(hk.get("reframed") or []) + [
                row.to_dict() for row in stall_result.reframed
            ]
        if stall_result.unparked:
            hk.setdefault("unparked", [])
            hk["unparked"] = list(hk.get("unparked") or []) + [
                row.to_dict() for row in stall_result.unparked
            ]
        result.housekeep = hk

    result.queue_clearing = evaluate_queue_clearing_pause(
        tasks_path=tasks_path,
        apply=apply,
    )

    return result


def _merged_task_ids(tasks: list[dict[str, Any]]) -> set[str]:
    return {
        str(row.get("id") or "")
        for row in tasks
        if str(row.get("status") or "") == "merged" and str(row.get("id") or "")
    }


def classify_parked_task(
    row: dict[str, Any],
    *,
    merged_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Grade a parked task for ops attention and housekeeping actions."""
    reason = str(row.get("parked_reason") or "")
    policy = str(row.get("parked_policy") or "").strip().lower()
    duplicate_of = str(row.get("duplicate_of") or "").strip()

    if not policy:
        if duplicate_of or DUPLICATE_PARKED_REASON_RE.search(reason):
            policy = PARKED_POLICY_DUPLICATE
        elif NO_DIFF_PARKED_REASON_RE.search(reason):
            policy = PARKED_POLICY_NO_DIFF
        elif "checks still failing" in reason.lower() or "ci blocked" in reason.lower():
            policy = PARKED_POLICY_CI_BLOCKED
        elif "hunter-fix exhausted" in reason.lower() or "hunter pr unfixable" in reason.lower():
            policy = PARKED_POLICY_HUNTER_UNFIXABLE
        elif WORKFLOW_PERMISSION_REASON_RE.search(reason):
            policy = PARKED_POLICY_WORKFLOW_PERMISSION
        elif REBURN_PARKED_REASON_RE.search(reason):
            policy = PARKED_POLICY_REBURN
        elif PREFLIGHT_PARKED_REASON_RE.search(reason):
            policy = PARKED_POLICY_PREFLIGHT
        else:
            policy = PARKED_POLICY_MANUAL

    needs_attention = policy not in INFORMATIONAL_PARKED_POLICIES
    if policy == PARKED_POLICY_DUPLICATE and duplicate_of and merged_ids is not None:
        needs_attention = duplicate_of not in merged_ids

    return {
        "id": row.get("id"),
        "parked_policy": policy,
        "duplicate_of": duplicate_of or None,
        "needs_attention": needs_attention,
        "parked_reason": reason or None,
    }


def summarize_parked_tasks(tasks_path: Path = COMMITTED_TASKS_PATH) -> list[dict[str, Any]]:
    rows = []
    data = load_engineering_tasks(tasks_path)
    tasks = list(data.get("tasks") or [])
    merged_ids = _merged_task_ids(tasks)
    for row in tasks:
        if str(row.get("status") or "") != PARKED_STATUS:
            continue
        grade = classify_parked_task(row, merged_ids=merged_ids)
        rows.append(
            {
                "id": row.get("id"),
                "title": row.get("title"),
                "parked_at": row.get("parked_at"),
                "parked_reason": row.get("parked_reason"),
                "parked_policy": grade["parked_policy"],
                "duplicate_of": grade["duplicate_of"],
                "needs_attention": grade["needs_attention"],
                "pr_url": row.get("pr_url"),
                "branch_name": row.get("branch_name"),
            }
        )
    return rows


def summarize_parked_tasks_needing_attention(
    tasks_path: Path = COMMITTED_TASKS_PATH,
) -> list[dict[str, Any]]:
    return [row for row in summarize_parked_tasks(tasks_path) if row.get("needs_attention")]


@dataclass
class ParkedHousekeepAction:
    task_id: str
    action: str
    reason: str
    duplicate_of: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "action": self.action,
            "reason": self.reason,
            "duplicate_of": self.duplicate_of,
        }


@dataclass
class ParkedHousekeepResult:
    cancelled: list[ParkedHousekeepAction] = field(default_factory=list)
    annotated: list[ParkedHousekeepAction] = field(default_factory=list)
    unparked: list[ParkedHousekeepAction] = field(default_factory=list)
    skipped: list[dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "cancelled": [row.to_dict() for row in self.cancelled],
            "annotated": [row.to_dict() for row in self.annotated],
            "unparked": [row.to_dict() for row in self.unparked],
            "skipped": self.skipped,
            "action_count": len(self.cancelled) + len(self.annotated) + len(self.unparked),
        }


def _evidence_gap_ticker(row: dict[str, Any]) -> str:
    evidence = row.get("evidence") or {}
    ticker = str(evidence.get("ticker") or "").strip().upper()
    if ticker:
        return ticker
    tickers = evidence.get("tickers") or []
    if isinstance(tickers, list) and tickers:
        return str(tickers[0] or "").strip().upper()
    return ""


def _evidence_gap_market_id(row: dict[str, Any]) -> str | None:
    evidence = row.get("evidence") or {}
    market = str(evidence.get("market_id") or evidence.get("library_market") or "").strip()
    return market or None


def _gap_closure_title_base(title: str) -> str:
    from value_investor.engineering_tasks import task_title_key

    text = task_title_key(title)
    text = _GAP_CLOSURE_TITLE_RUN_SUFFIX_RE.sub("", text)
    text = _GAP_CLOSURE_TITLE_CHAIN_RE.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip(" -")


def _is_gap_closure_engineering_row(row: dict[str, Any]) -> bool:
    source = str(row.get("source") or "").strip()
    if source in GAP_CLOSURE_ENGINEERING_SOURCES:
        return True
    title = str(row.get("title") or "").lower()
    return "stubborn ingest gaps" in title or "ingest gap" in title


def find_merged_gap_closure_sibling(
    row: dict[str, Any],
    tasks: list[dict[str, Any]],
) -> str | None:
    """Return merged task id that already closed the same ticker gap theme."""
    ticker = _evidence_gap_ticker(row)
    if not ticker:
        return None
    evidence = row.get("evidence") or {}
    chain_root = str(evidence.get("chain_root_id") or "").strip()
    title_base = _gap_closure_title_base(str(row.get("title") or ""))
    parked_id = str(row.get("id") or "")

    for other in tasks:
        other_id = str(other.get("id") or "")
        if not other_id or other_id == parked_id:
            continue
        if str(other.get("status") or "") != "merged":
            continue
        if not _is_gap_closure_engineering_row(other):
            continue
        if _evidence_gap_ticker(other) != ticker:
            continue
        other_evidence = other.get("evidence") or {}
        other_chain = str(other_evidence.get("chain_root_id") or "").strip()
        if chain_root and other_chain and chain_root == other_chain:
            return other_id
        other_base = _gap_closure_title_base(str(other.get("title") or ""))
        if (
            title_base
            and other_base
            and (
                title_base == other_base
                or title_base.startswith(other_base)
                or other_base.startswith(title_base)
            )
        ):
            return other_id
    return None


def gap_closure_park_is_resolved(row: dict[str, Any]) -> bool:
    """True when parked gap-closure ticker no longer has outstanding material gaps."""
    if not _is_gap_closure_engineering_row(row):
        return False
    ticker = _evidence_gap_ticker(row)
    if not ticker:
        return False
    market_id = _evidence_gap_market_id(row)
    try:
        from value_investor.ingest_gap_closure import gap_closure_ticker_has_gaps

        return not gap_closure_ticker_has_gaps(ticker, market_id=market_id)
    except (OSError, ValueError, TypeError, ImportError):
        return False


def _open_pr_numbers(open_prs: list[dict[str, Any]] | None) -> set[int]:
    numbers: set[int] = set()
    for pr in open_prs or []:
        if not isinstance(pr, dict):
            continue
        try:
            numbers.add(int(pr.get("number")))
        except (TypeError, ValueError):
            continue
    return numbers


def recorded_blocking_prs(row: dict[str, Any]) -> list[int]:
    """PR numbers persisted on a parked row as the clash that caused the park."""
    raw = list(row.get("parked_clash_prs") or [])
    cause = row.get("reburn_cause")
    if isinstance(cause, dict):
        raw.extend(cause.get("clash_prs") or [])
    out: set[int] = set()
    for item in raw:
        try:
            out.add(int(item))
        except (TypeError, ValueError):
            continue
    return sorted(out)


REBURN_CAUSE_CLASH = "clash"
REBURN_CAUSE_MIXED = "mixed"
REBURN_CAUSE_UNKNOWN = "unknown"


def classify_reburn_failures(
    tasks: list[dict[str, Any]],
    failures: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    """Explain an automation-waste reburn from persisted preflight failure entries.

    Each GitHub failed run is matched by run id against ``preflight_failures`` entries on
    task rows. The cause is ``clash`` only when **every** failed run is a clash-only
    preflight failure; any pytest/ruff/path-guard failure makes it ``mixed`` and any run
    without a recorded preflight entry (agent crash, park push lost) ``unknown``.
    """
    from value_investor.engineering_preflight import is_clash_only_failure

    by_run: dict[str, dict[str, Any]] = {}
    for row in tasks:
        for entry in list(row.get("preflight_failures") or []):
            if isinstance(entry, dict) and entry.get("run_id"):
                by_run[str(entry["run_id"])] = {**entry, "task_id": row.get("id")}

    clash_runs: list[str] = []
    other_runs: list[str] = []
    unknown_runs: list[str] = []
    clash_prs: set[int] = set()
    check_counts: dict[str, int] = {}
    for run in failures or []:
        raw_id = run.get("id") if run.get("id") is not None else run.get("databaseId")
        run_id = "" if raw_id is None else str(raw_id).strip()
        entry = by_run.get(run_id) if run_id else None
        if entry is None:
            unknown_runs.append(run_id or "?")
            continue
        for name in entry.get("checks") or []:
            check_counts[str(name)] = check_counts.get(str(name), 0) + 1
        if is_clash_only_failure(entry):
            clash_runs.append(run_id)
            clash_prs.update(int(n) for n in entry.get("clash_prs") or [])
        else:
            other_runs.append(run_id)

    if clash_runs and not other_runs and not unknown_runs:
        cause = REBURN_CAUSE_CLASH
    elif other_runs:
        cause = REBURN_CAUSE_MIXED
    else:
        cause = REBURN_CAUSE_UNKNOWN
    return {
        "cause": cause,
        "clash_prs": sorted(clash_prs),
        "clash_run_ids": clash_runs,
        "other_run_ids": other_runs,
        "unknown_run_ids": unknown_runs,
        "failure_checks": dict(sorted(check_counts.items())),
        "failure_count": len(list(failures or [])),
    }


def reburn_park_is_clash_healed(
    row: dict[str, Any],
    *,
    tasks: list[dict[str, Any]],
    open_prs: list[dict[str, Any]] | None = None,
) -> bool:
    """True for a clash-caused reburn park whose blocking PRs closed and clash checks pass."""
    cause = row.get("reburn_cause")
    if not isinstance(cause, dict) or cause.get("cause") != REBURN_CAUSE_CLASH:
        return False
    if not recorded_blocking_prs(row):
        return False
    return preflight_park_is_healed(row, tasks=tasks, open_prs=open_prs)


def preflight_park_is_healed(
    row: dict[str, Any],
    *,
    tasks: list[dict[str, Any]],
    open_prs: list[dict[str, Any]] | None = None,
) -> bool:
    """True when a preflight_clash park would dispatch cleanly against current in-flight work.

    Blocking PRs recorded at park time (``parked_clash_prs`` / ``reburn_cause``) must
    no longer be open: the heal check skips merge-tree, so without this a merge-tree
    park reopened immediately and re-burned the next agent run.
    """
    if allowlist_mismatches_filing_title(row):
        return False
    if set(recorded_blocking_prs(row)) & _open_pr_numbers(open_prs):
        return False
    try:
        from value_investor.engineering_preflight import (
            build_open_pr_file_index,
            effective_allowed_paths,
            predict_task_clashes,
        )
        from value_investor.engineering_tasks import EngineeringTask
    except ImportError:
        return False

    try:
        task = EngineeringTask.from_dict({**row, "status": "open"})
    except (TypeError, ValueError, KeyError):
        return False

    occupied_paths: list[str] = []
    for item in tasks:
        status = str(item.get("status") or "")
        if status not in {"open", "pr_open"}:
            continue
        if str(item.get("id") or "") == str(row.get("id") or ""):
            continue
        try:
            other = EngineeringTask.from_dict(item)
        except (TypeError, ValueError, KeyError):
            continue
        occupied_paths.extend(effective_allowed_paths(other))

    try:
        pr_index = build_open_pr_file_index(list(open_prs or []), repo=None, cache={})
        report = predict_task_clashes(
            task,
            occupied_paths=occupied_paths,
            open_pr_index=pr_index,
            candidate_branch=str(task.branch_name or "").strip() or None,
            skip_merge_tree=True,
            clash_scan="partial" if not open_prs else "full",
        )
    except (OSError, ValueError, TypeError, RuntimeError):
        return False
    return bool(report.dispatch_eligible)


def housekeep_parked_tasks(
    *,
    tasks_path: Path = COMMITTED_TASKS_PATH,
    apply: bool = True,
    now: datetime | None = None,
    auto_cancel_no_diff_cap: bool = False,
    auto_cancel_superseded_parked_hunter: bool = True,
    auto_cancel_mis_scoped_allowlist: bool = True,
    auto_cancel_resolved_gap_closure: bool = True,
    auto_cancel_superseded_gap_closure: bool = True,
    auto_unpark_healed_preflight: bool = True,
    open_prs: list[dict[str, Any]] | None = None,
) -> ParkedHousekeepResult:
    """
    Grade parked tasks and take safe automatic actions.

    - Cancel duplicates of already-merged tasks (``duplicate_of`` + merged target).
    - Cancel ``no_diff_cap`` parks when ``auto_cancel_no_diff_cap`` (tier-1 backlog).
    - Cancel parked ``parked_source_hunter`` rows when ticker already on main.
    - Cancel ``preflight_clash`` / ``workflow_permission`` parks whose filings/CH/OCR
      title cannot be implemented by an ops/workflow allowlist.
    - Cancel parked gap-closure rows when the ticker's material gaps are already closed.
    - Cancel parked gap-closure rows superseded by a merged same-ticker sibling.
    - Unpark healed ``preflight_clash`` rows when clash checks are clean again.
    - Unpark ``reburn_loop`` rows whose ``reburn_cause`` is clash-only once the
      blocking PRs are closed (never pytest/ruff/no-diff/unknown reburns).
    - Backfill ``parked_policy`` on informational parks (no-diff cap, duplicate).

    Runs from ``recover_engineering_queue`` **before** the attention-parked pause /
    full-queue warning so self-heal can avert the email when possible.
    """
    now = now or datetime.now(UTC)
    result = ParkedHousekeepResult()
    data = load_engineering_tasks(tasks_path)
    tasks = list(data.get("tasks") or [])
    merged_ids = _merged_task_ids(tasks)

    from value_investor.hunter_auto_merge import (
        PARKED_SOURCE_HUNTER_SOURCE,
        hunter_ticker_already_resolved_on_main,
    )

    no_diff_cancel_reason = (
        "tier-1 housekeep: no_diff_cap — re-queue via post-run/compile if still live-path"
    )
    mis_scope_policies = {PARKED_POLICY_PREFLIGHT, PARKED_POLICY_WORKFLOW_PERMISSION}

    for row in tasks:
        if str(row.get("status") or "") != PARKED_STATUS:
            continue
        task_id = str(row.get("id") or "")
        if not task_id:
            continue

        grade = classify_parked_task(row, merged_ids=merged_ids)
        policy = str(grade["parked_policy"])
        duplicate_of = str(grade.get("duplicate_of") or "").strip()
        reason = str(row.get("parked_reason") or "")

        if policy == PARKED_POLICY_DUPLICATE and duplicate_of in merged_ids:
            cancel_reason = reason or f"duplicate of merged {duplicate_of}"
            if apply:
                mark_task_status(
                    task_id,
                    "cancelled",
                    path=tasks_path,
                    committed_path=tasks_path,
                    parked_policy=policy,
                    duplicate_of=duplicate_of,
                    cancelled_at=now.isoformat(),
                    cancelled_reason=cancel_reason,
                )
            result.cancelled.append(
                ParkedHousekeepAction(
                    task_id=task_id,
                    action="cancel_duplicate",
                    reason=cancel_reason,
                    duplicate_of=duplicate_of,
                )
            )
            continue

        if (
            auto_cancel_superseded_parked_hunter
            and str(row.get("source") or "") == PARKED_SOURCE_HUNTER_SOURCE
        ):
            ticker = str((row.get("evidence") or {}).get("hunter_ticker") or "").strip().upper()
            if ticker:
                resolved, kind, detail = hunter_ticker_already_resolved_on_main(ticker)
                if resolved and kind is not None:
                    cancel_reason = f"tier-1 housekeep: superseded hunter — {detail}"
                    evidence = dict(row.get("evidence") or {})
                    evidence["superseded_resolution"] = kind.value
                    evidence["superseded_reason"] = detail
                    evidence["superseded_at"] = now.isoformat()
                    if apply:
                        mark_task_status(
                            task_id,
                            "cancelled",
                            path=tasks_path,
                            committed_path=tasks_path,
                            evidence=evidence,
                            cancelled_at=now.isoformat(),
                            cancelled_reason=cancel_reason,
                            cancelled_policy="superseded_hunter",
                        )
                    result.cancelled.append(
                        ParkedHousekeepAction(
                            task_id=task_id,
                            action="cancel_superseded_parked_hunter",
                            reason=cancel_reason,
                        )
                    )
                    continue

        if (
            auto_cancel_mis_scoped_allowlist
            and policy in mis_scope_policies
            and allowlist_mismatches_filing_title(row)
        ):
            cancel_reason = mis_scoped_allowlist_cancel_reason(row)
            if apply:
                mark_task_status(
                    task_id,
                    "cancelled",
                    path=tasks_path,
                    committed_path=tasks_path,
                    cancelled_at=now.isoformat(),
                    cancelled_reason=cancel_reason,
                    cancelled_policy="mis_scoped_allowlist",
                )
            result.cancelled.append(
                ParkedHousekeepAction(
                    task_id=task_id,
                    action="cancel_mis_scoped_allowlist",
                    reason=cancel_reason,
                )
            )
            continue

        if auto_cancel_resolved_gap_closure and gap_closure_park_is_resolved(row):
            cancel_reason = (
                "tier-1 housekeep: gap closed — ticker no longer has outstanding material gaps"
            )
            if apply:
                mark_task_status(
                    task_id,
                    "cancelled",
                    path=tasks_path,
                    committed_path=tasks_path,
                    cancelled_at=now.isoformat(),
                    cancelled_reason=cancel_reason,
                    cancelled_policy="resolved_gap_closure",
                )
            result.cancelled.append(
                ParkedHousekeepAction(
                    task_id=task_id,
                    action="cancel_resolved_gap_closure",
                    reason=cancel_reason,
                )
            )
            continue

        if auto_cancel_superseded_gap_closure:
            sibling_id = find_merged_gap_closure_sibling(row, tasks)
            if sibling_id:
                cancel_reason = (
                    f"tier-1 housekeep: superseded gap-closure — duplicate of merged {sibling_id}"
                )
                if apply:
                    mark_task_status(
                        task_id,
                        "cancelled",
                        path=tasks_path,
                        committed_path=tasks_path,
                        parked_policy=PARKED_POLICY_DUPLICATE,
                        duplicate_of=sibling_id,
                        cancelled_at=now.isoformat(),
                        cancelled_reason=cancel_reason,
                        cancelled_policy="superseded_gap_closure",
                    )
                result.cancelled.append(
                    ParkedHousekeepAction(
                        task_id=task_id,
                        action="cancel_superseded_gap_closure",
                        reason=cancel_reason,
                        duplicate_of=sibling_id,
                    )
                )
                continue

        if (
            auto_unpark_healed_preflight
            and policy == PARKED_POLICY_PREFLIGHT
            and preflight_park_is_healed(row, tasks=tasks, open_prs=open_prs)
        ):
            unpark_reason = (
                "tier-1 housekeep: preflight clash healed — reopen for engineering-agent dispatch"
            )
            if apply:
                action = unpark_agent_task(
                    task_id,
                    reason=unpark_reason,
                    tasks_path=tasks_path,
                    apply=True,
                )
                if action is None:
                    result.skipped.append(
                        {"task_id": task_id, "reason": "unpark_healed_preflight_failed"}
                    )
                    continue
            result.unparked.append(
                ParkedHousekeepAction(
                    task_id=task_id,
                    action="unpark_healed_preflight",
                    reason=unpark_reason,
                )
            )
            # Refresh in-memory status so later rows see this as open for clash checks.
            row["status"] = "open"
            for key in _PARK_STATE_FIELDS:
                row.pop(key, None)
            continue

        if (
            auto_unpark_healed_preflight
            and policy == PARKED_POLICY_REBURN
            and reburn_park_is_clash_healed(row, tasks=tasks, open_prs=open_prs)
        ):
            blocking = ", ".join(f"#{n}" for n in recorded_blocking_prs(row))
            unpark_reason = (
                f"tier-1 housekeep: clash-caused reburn healed — blocking PR(s) {blocking} "
                "closed; reopen for engineering-agent dispatch"
            )
            if apply:
                action = unpark_agent_task(
                    task_id,
                    reason=unpark_reason,
                    tasks_path=tasks_path,
                    apply=True,
                )
                if action is None:
                    result.skipped.append(
                        {"task_id": task_id, "reason": "unpark_healed_clash_reburn_failed"}
                    )
                    continue
            result.unparked.append(
                ParkedHousekeepAction(
                    task_id=task_id,
                    action="unpark_healed_clash_reburn",
                    reason=unpark_reason,
                )
            )
            row["status"] = "open"
            for key in _PARK_STATE_FIELDS:
                row.pop(key, None)
            continue

        if auto_cancel_no_diff_cap and policy == PARKED_POLICY_NO_DIFF:
            if apply:
                mark_task_status(
                    task_id,
                    "cancelled",
                    path=tasks_path,
                    committed_path=tasks_path,
                    parked_policy=policy,
                    cancelled_at=now.isoformat(),
                    cancelled_reason=no_diff_cancel_reason,
                    cancelled_policy="no_diff_cap_housekeep",
                )
            result.cancelled.append(
                ParkedHousekeepAction(
                    task_id=task_id,
                    action="cancel_no_diff_cap",
                    reason=no_diff_cancel_reason,
                )
            )
            continue

        needs_policy = not str(row.get("parked_policy") or "").strip()
        if needs_policy and policy in INFORMATIONAL_PARKED_POLICIES:
            if apply:
                mark_task_status(
                    task_id,
                    PARKED_STATUS,
                    path=tasks_path,
                    committed_path=tasks_path,
                    parked_policy=policy,
                )
            result.annotated.append(
                ParkedHousekeepAction(
                    task_id=task_id,
                    action="annotate_policy",
                    reason=f"parked_policy={policy}",
                )
            )

    return result
