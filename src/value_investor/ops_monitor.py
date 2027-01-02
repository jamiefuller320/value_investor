"""Operational health monitor with safe auto-fixes and daily email summaries."""

from __future__ import annotations

import io
import json
import logging
import os
import re
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from value_investor import workflow_schedule_watch as schedule_watch
from value_investor.agent_model_policy import weekly_ops_budget_status
from value_investor.automation_status import WORKFLOW_SCHEDULES
from value_investor.backtest_health import (
    DEFAULT_STATUS_PATH as BACKTEST_HEALTH_STATUS_PATH,
)
from value_investor.backtest_health import (
    audit_history_dir,
    repair_history_dir,
)
from value_investor.emailer import EmailConfig, send_report_email
from value_investor.engineering_queue import (
    evaluate_engineering_dispatch,
    summarize_queue,
)
from value_investor.engineering_recovery import (
    recover_engineering_queue,
    summarize_parked_tasks_needing_attention,
)
from value_investor.engineering_sync import (
    ENGINEERING_AGENT_WORKFLOW,
    EngineeringSyncReport,
    run_engineering_sync,
    summarize_sync_findings,
)
from value_investor.engineering_tasks import (
    BLOCKED_PATHS,
    COMMITTED_TASKS_PATH,
    TERMINAL_TASK_STATUSES,
    EngineeringTask,
    _allowed_paths_for_area,
    _default_acceptance_criteria,
    _merge_task_rows,
    compile_ingest_engineering_tasks_micro,
    load_engineering_tasks,
)
from value_investor.ingest_loop import (
    DEFAULT_HEALTH_LOG_PATH,
    ingest_health_stalled,
    load_health_log_payload,
)
from value_investor.so_what_closure import apply_so_what_auto_queue
from value_investor.storage import COMMITTED_HISTORY_DIR, read_json, write_json
from value_investor.workflow_pat import (
    require_github_api_token,
    resolve_github_api_token,
    workflow_dispatch_blocked_reason,
)

logger = logging.getLogger(__name__)

DEFAULT_STATUS_PATH = Path("docs/data/ops_status.json")
DEFAULT_MONITOR_LOG_PATH = Path("docs/data/ops_monitor_log.json")
DEFAULT_LATEST_PATH = Path("docs/data/latest.json")
MONITOR_LOG_KEEP = 90

GITHUB_API_VERSION = "2022-11-28"

MONITORED_WORKFLOWS: tuple[dict[str, Any], ...] = (
    {
        "key": "ingest_loop",
        "workflow": "ingest-loop.yml",
        "weekdays": {0, 2, 4},
        "max_age_hours": 30,
    },
    {
        "key": "orchestrator",
        "workflow": "automation-orchestrator.yml",
        "weekdays": set(range(7)),
        "max_age_hours": 28,
    },
    {
        "key": "engineering_queue",
        "workflow": "engineering-queue.yml",
        "weekdays": {0, 1, 2, 3, 4},
        # Hourly when the queue has work; daily is enough when fully idle.
        "max_age_hours": 3,
        "max_age_hours_idle": 26,
        "idle_when": "engineering_queue_idle",
    },
    {
        "key": "dashboard_bridge",
        "workflow": "dashboard-bridge.yml",
        "weekdays": set(range(7)),
        # External cron every 10m (all days); 1h lag means cron-job.org or dispatch is broken.
        "max_age_hours": 1,
    },
    {
        "key": "ci_main_nightly",
        "workflow": "ci-main-nightly.yml",
        "weekdays": set(range(7)),
        "max_age_hours": 28,
    },
    {
        "key": "ci_data_invariants",
        "workflow": "ci-data-invariants.yml",
        "weekdays": set(range(7)),
        "max_age_hours": 28,
    },
    {
        "key": "analysis_review",
        "workflow": "analysis-review.yml",
        "weekdays": {6},
        "max_age_hours": 36,
    },
    {
        "key": "library_ladder",
        "workflow": "library-grow.yml",
        "weekdays": {6},
        "max_age_hours": 36,
    },
    {
        "key": "model_review",
        "workflow": "library-model-review.yml",
        "weekdays": {6},
        "max_age_hours": 36,
    },
    {
        "key": "email_report",
        "workflow": "email-report.yml",
        "weekdays": {6},
        "max_age_hours": 36,
    },
    {
        "key": "data_backup",
        "workflow": "data-backup.yml",
        "weekdays": {6},
        "max_age_hours": 36,
    },
    {
        "key": "paper_auto",
        "workflow": "paper-auto.yml",
        "weekdays": {0, 1, 2, 3, 4},
        "max_age_hours": 28,
    },
    {
        "key": "ops_monitor",
        "workflow": "ops-monitor.yml",
        "weekdays": set(range(7)),
        "max_age_hours": 28,
    },
)

# Sunday quiet bundle + orchestrator — soften overdue findings while a run is active.
RECOVERY_BUNDLE_WORKFLOWS: frozenset[str] = frozenset(
    {
        "automation-orchestrator.yml",
        "library-grow.yml",
        "library-model-review.yml",
        "email-report.yml",
    }
)
# Safe to workflow_dispatch when overdue past email-ready and no run is active.
# Keep this narrow: weekday live-path recoveries + daily CI read-only jobs (nightly
# pytest + committed docs/data invariants; not Sunday quiet-bundle children).
AUTO_DISPATCH_OVERDUE_WORKFLOWS: frozenset[str] = frozenset(
    {
        "ci-data-invariants.yml",
        "ci-main-nightly.yml",
        "ingest-loop.yml",
        "memo-model-comparison.yml",
        "paper-auto.yml",
    }
)
# Existing workflows ops-monitor may dispatch. Not a sprint, rememo, or book edit.
# Archive dispatch is gated again by auto_fixable (quiet window only).
LANE_WORKFLOW_HEALS: dict[str, str] = {
    "Trading 212 catalogue stale": "t212-catalogue-refresh.yml",
    "Universe archive pack bottleneck review stale": "universe-filing-archive-pack.yml",
    "Strategy book observe failed": "strategy-book-forward.yml",
    "Strategy book pending-fill memo pass": "strategy-book-forward.yml",
}
ACTIVE_RUN_STATUSES: tuple[str, ...] = ("in_progress", "queued", "waiting", "pending")
# Conclusions counted as workflow health failures in workflow_checks (recent / unresolved).
# Cancelled runs are excluded from these failure counts (superseded concurrency,
# workflow_run trigger drops). A cancel with no later success does not inflate
# recent_failures_*; overdue / stale detection still catches that via last_success age.
# Timed-out and startup_failure count like failure.
STOPPED_RUN_CONCLUSIONS: frozenset[str] = frozenset({"failure", "timed_out", "startup_failure"})

# Earliest UTC (hour, minute) when a workflow overdue finding is actionable on a
# scheduled day. Before this wall-clock time, morning ops email is deferred so
# the afternoon catch-up (13:15) can report after the day's slots complete.
WORKFLOW_EMAIL_READY_UTC: dict[str, tuple[int, int]] = {
    "ingest_loop": (8, 0),
    "orchestrator": (7, 30),
    "engineering_queue": (8, 0),
    "dashboard_bridge": (0, 30),  # every 10m all days; ready early morning
    "ci_main_nightly": (8, 30),
    "ci_data_invariants": (8, 0),  # schedule 06:15 UTC + external cron primary
    "analysis_review": (11, 0),  # external primary ~10:35
    "library_ladder": (8, 0),
    "model_review": (8, 0),
    "email_report": (9, 0),  # quiet-bundle child; often ~70m from ~06:40
    "data_backup": (13, 0),  # external primary ~12:30
    "paper_auto": (10, 0),  # weekday ~08:20
    "ops_monitor": (8, 0),
}

DEFAULT_PAPER_DATA_ROOT = Path("docs/data/paper_automation")
LEARNING_TRACKS_SUMMARY_FILENAME = "learning_tracks_summary.json"
LEARNING_TRACKS_REVIEW_FILENAME = "learning_tracks_review.json"

COMMITTED_JSON_PATHS: tuple[Path, ...] = (
    DEFAULT_HEALTH_LOG_PATH,
    DEFAULT_LATEST_PATH,
    COMMITTED_TASKS_PATH,
    Path("docs/data/paper_automation/last_run.json"),
    Path("docs/data/paper_automation") / LEARNING_TRACKS_SUMMARY_FILENAME,
    Path("docs/data/paper_automation") / LEARNING_TRACKS_REVIEW_FILENAME,
    Path("docs/data/library/policy.json"),
)


@dataclass
class OpsFinding:
    severity: str
    category: str
    title: str
    summary: str
    auto_fixable: bool = False
    fixed: bool = False
    action_taken: str | None = None
    lane: str | None = None
    observe_only: bool = False
    email_highlight: bool = False

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "severity": self.severity,
            "category": self.category,
            "title": self.title,
            "summary": self.summary,
            "auto_fixable": self.auto_fixable,
            "fixed": self.fixed,
            "action_taken": self.action_taken,
        }
        if self.lane is not None:
            out["lane"] = self.lane
        if self.observe_only:
            out["observe_only"] = True
        if self.email_highlight:
            out["email_highlight"] = True
        return out


@dataclass
class OpsMonitorReport:
    run_at: str
    overall: str
    findings: list[OpsFinding] = field(default_factory=list)
    auto_fixes: list[dict[str, Any]] = field(default_factory=list)
    drafted_task_ids: list[str] = field(default_factory=list)
    workflow_checks: list[dict[str, Any]] = field(default_factory=list)
    queue_status: dict[str, Any] = field(default_factory=dict)
    should_dispatch_engineering: bool = False
    email_deferred: bool = False
    email_defer_reasons: list[str] = field(default_factory=list)
    traffic_stuck_snapshot: dict[str, Any] | None = None
    red_prs_triage_snapshot: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        from value_investor.ops_finding_lanes import lane_registry_for_status

        return {
            "run_at": self.run_at,
            "overall": self.overall,
            "findings": [row.to_dict() for row in self.findings],
            "finding_lane_registry": lane_registry_for_status(),
            "auto_fixes": self.auto_fixes,
            "drafted_task_ids": self.drafted_task_ids,
            "workflow_checks": self.workflow_checks,
            "queue_status": self.queue_status,
            "should_dispatch_engineering": self.should_dispatch_engineering,
            "email_deferred": self.email_deferred,
            "email_defer_reasons": self.email_defer_reasons,
            "traffic_stuck_snapshot": self.traffic_stuck_snapshot,
            "red_prs_triage_snapshot": self.red_prs_triage_snapshot,
        }


def _github_token() -> str | None:
    return resolve_github_api_token()


def _github_repo() -> str | None:
    value = os.environ.get("GITHUB_REPOSITORY")
    if value and "/" in value:
        return value
    owner = os.environ.get("GITHUB_REPOSITORY_OWNER")
    name = (
        os.environ.get("GITHUB_REPOSITORY", "").split("/")[-1]
        if "/" in os.environ.get("GITHUB_REPOSITORY", "")
        else None
    )
    if owner and name:
        return f"{owner}/{name}"
    return None


DEFAULT_GITHUB_REPOSITORY = "jamiefuller320/value_investor"


def default_github_repo() -> str:
    """Repo slug for GitHub API / pr-green when GITHUB_REPOSITORY is unset (local CLI)."""
    return _github_repo() or DEFAULT_GITHUB_REPOSITORY


def github_api_get(path: str, *, token: str | None = None) -> Any:
    token = token or _github_token()
    if not token:
        raise RuntimeError(
            "GitHub token not configured (WORKFLOW_DISPATCH_PAT / GITHUB_TOKEN / GH_TOKEN)"
        )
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


def github_api_post(
    path: str,
    *,
    body: dict[str, Any],
    token: str | None = None,
) -> Any:
    token = token or _github_token()
    if not token:
        raise RuntimeError(
            "GitHub token not configured (WORKFLOW_DISPATCH_PAT / GITHUB_TOKEN / GH_TOKEN)"
        )
    request = urllib.request.Request(
        f"https://api.github.com{path}",
        data=json.dumps(body).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": GITHUB_API_VERSION,
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        raw = response.read().decode("utf-8")
        if not raw.strip():
            return None
        return json.loads(raw)


def dispatch_workflow(
    workflow_file: str,
    *,
    ref: str = "main",
    inputs: dict[str, Any] | None = None,
    repo: str | None = None,
    token: str | None = None,
    source: str = "",
    exclude_run_id: int | None = None,
    coalesce: bool = True,
) -> dict[str, Any] | None:
    """Trigger workflow_dispatch for a workflow file (204 on success).

    Serial ingest lanes use :func:`value_investor.workflow_dispatch_coalesce`
    when ``coalesce`` is true (default).
    """
    from value_investor.workflow_dispatch_coalesce import (
        coalesced_dispatch_workflow,
        uses_dispatch_coalesce,
    )

    if coalesce and uses_dispatch_coalesce(workflow_file):
        return coalesced_dispatch_workflow(
            workflow_file,
            inputs,
            source=source or "ops_monitor",
            ref=ref,
            repo=repo,
            token=token,
            exclude_run_id=exclude_run_id,
        )

    blocked = workflow_dispatch_blocked_reason()
    if blocked:
        return {"action": "skipped", "workflow": workflow_file, "reason": blocked}

    repo = repo or _github_repo() or "jamiefuller320/value_investor"
    token = token or resolve_github_api_token()
    if not token:
        token = require_github_api_token(
            purpose="workflow_dispatch",
            repo=repo,
        )
    owner, name = repo.split("/", 1)
    github_api_post(
        f"/repos/{owner}/{name}/actions/workflows/{workflow_file}/dispatches",
        body={"ref": ref, "inputs": inputs or {}},
        token=token,
    )
    return {"action": "dispatched", "workflow": workflow_file, "coalesced": False}


def _workflow_file_for_overdue_title(title: str) -> str | None:
    if not title.startswith("Workflow overdue:"):
        return None
    schedule_name = title.removeprefix("Workflow overdue:").strip()
    for spec in MONITORED_WORKFLOWS:
        key = str(spec["key"])
        schedule = WORKFLOW_SCHEDULES.get(key, {})
        name = str(schedule.get("name") or spec["workflow"])
        if name == schedule_name:
            return str(spec["workflow"])
    return None


def _soften_overdue_finding(
    overdue: OpsFinding,
    *,
    workflow: str,
    key: str,
    now: datetime,
    repo: str | None,
    token: str | None,
) -> OpsFinding:
    """Suppress pending/in-flight overdue; mark safe workflows auto-fixable past ready."""
    if workflow == "ops-monitor.yml" and _running_inside_ops_monitor_workflow():
        overdue.fixed = True
        overdue.action_taken = "Current ops monitor run in progress; self-check suppressed"
        return overdue

    active = active_workflow_runs(workflow, repo=repo, token=token)
    if active:
        active_id = active[0].get("id")
        overdue.fixed = True
        overdue.action_taken = f"Recovery run in flight (#{active_id}); suppressed from alert"
        return overdue

    ready = WORKFLOW_EMAIL_READY_UTC.get(key)
    if ready is not None and (now.hour, now.minute) < ready:
        ready_h, ready_m = ready
        overdue.fixed = True
        overdue.action_taken = (
            f"Scheduled slot not reached yet "
            f"(email-ready after {ready_h:02d}:{ready_m:02d} UTC); suppressed"
        )
        return overdue

    if workflow in AUTO_DISPATCH_OVERDUE_WORKFLOWS:
        overdue.auto_fixable = True
    return overdue


def list_open_pull_requests(
    *, repo: str | None = None, token: str | None = None
) -> list[dict[str, Any]]:
    repo = repo or _github_repo()
    if not repo:
        return []
    token = token or _github_token()
    if not token:
        return []
    owner, name = repo.split("/", 1)
    payload = github_api_get(f"/repos/{owner}/{name}/pulls?state=open&per_page=100", token=token)
    rows = list(payload) if isinstance(payload, list) else []
    # REST payloads use head.ref; gh --json uses headRefName. Normalize so orphan
    # match / recover-queue see the same shape (engineering_recovery helper).
    from value_investor.engineering_recovery import _normalize_open_pr_row

    return [_normalize_open_pr_row(row) for row in rows if isinstance(row, dict)]


def latest_workflow_run(
    workflow_file: str,
    *,
    repo: str | None = None,
    token: str | None = None,
    status: str | None = "success",
) -> dict[str, Any] | None:
    repo = repo or _github_repo()
    token = token or _github_token()
    if not repo or not token:
        return None
    owner, name = repo.split("/", 1)
    query = f"/repos/{owner}/{name}/actions/workflows/{workflow_file}/runs?per_page=1"
    if status:
        query += f"&status={status}"
    payload = github_api_get(query, token=token)
    rows = list((payload or {}).get("workflow_runs") or [])
    return rows[0] if rows else None


OPS_MONITOR_FRESHNESS_RUN_CHECKS = 8


def latest_workflow_freshness_anchor(
    workflow_file: str,
    *,
    repo: str | None = None,
    token: str | None = None,
    per_page: int = 15,
) -> tuple[dict[str, Any] | None, datetime | None]:
    """Newest main run that counts for schedule freshness (success or ops findings gate)."""
    from value_investor.workflow_failure_classifier import (
        OPS_MONITOR_WORKFLOW,
        STOPPED_RUN_CONCLUSIONS_FOR_ALIVE,
        run_counts_as_workflow_schedule_success,
    )
    from value_investor.workflow_run_health import _ApiBudget, fetch_run_jobs

    repo = repo or _github_repo()
    token = token or _github_token()
    if not repo or not token:
        return None, None
    owner, name = repo.split("/", 1)
    payload = github_api_get(
        f"/repos/{owner}/{name}/actions/workflows/{workflow_file}/runs"
        f"?per_page={per_page}&branch=main&status=completed",
        token=token,
    )
    runs = list((payload or {}).get("workflow_runs") or [])
    failure_job_checks = 0
    budget = _ApiBudget(limit=OPS_MONITOR_FRESHNESS_RUN_CHECKS)
    for row in runs:
        if not workflow_failure_actionable(row):
            continue
        conclusion = str(row.get("conclusion") or "")
        run_at = _parse_github_time(str(row.get("created_at") or ""))
        if run_at is None:
            continue
        jobs: list[dict[str, Any]] | None = None
        if (
            workflow_file == OPS_MONITOR_WORKFLOW
            and conclusion in STOPPED_RUN_CONCLUSIONS_FOR_ALIVE
        ):
            if failure_job_checks >= OPS_MONITOR_FRESHNESS_RUN_CHECKS:
                continue
            failure_job_checks += 1
            run_id = row.get("id")
            if run_id is None:
                continue
            try:
                jobs = fetch_run_jobs(
                    run_id,
                    repo=repo,
                    token=token,
                    budget=budget,
                    api_get=github_api_get,
                )
            except (OSError, RuntimeError, urllib.error.HTTPError):
                continue
        if run_counts_as_workflow_schedule_success(workflow_file, row, run_jobs=jobs):
            return row, run_at
    return None, None


def _exclude_ops_monitor_findings_exit_from_failures(
    workflow_file: str,
    failures: list[dict[str, Any]],
    *,
    repo: str,
    token: str,
) -> list[dict[str, Any]]:
    from value_investor.workflow_failure_classifier import (
        OPS_MONITOR_WORKFLOW,
        is_ops_monitor_findings_exit_run,
    )
    from value_investor.workflow_run_health import _ApiBudget, fetch_run_jobs

    if workflow_file != OPS_MONITOR_WORKFLOW or not failures:
        return failures
    kept: list[dict[str, Any]] = []
    checked = 0
    budget = _ApiBudget(limit=OPS_MONITOR_FRESHNESS_RUN_CHECKS)
    for row in failures:
        if checked >= OPS_MONITOR_FRESHNESS_RUN_CHECKS:
            kept.append(row)
            continue
        checked += 1
        run_id = row.get("id")
        if run_id is None:
            kept.append(row)
            continue
        try:
            jobs = fetch_run_jobs(
                run_id,
                repo=repo,
                token=token,
                budget=budget,
                api_get=github_api_get,
            )
        except (OSError, RuntimeError, urllib.error.HTTPError):
            kept.append(row)
            continue
        if is_ops_monitor_findings_exit_run(jobs):
            continue
        kept.append(row)
    return kept


def active_workflow_runs(
    workflow_file: str,
    *,
    repo: str | None = None,
    token: str | None = None,
) -> list[dict[str, Any]]:
    """Return in-flight runs (in_progress / queued / waiting) for a workflow file."""
    repo = repo or _github_repo()
    token = token or _github_token()
    if not repo or not token:
        return []
    owner, name = repo.split("/", 1)
    seen: set[int] = set()
    active: list[dict[str, Any]] = []
    try:
        for status in ACTIVE_RUN_STATUSES:
            payload = github_api_get(
                f"/repos/{owner}/{name}/actions/workflows/{workflow_file}/runs"
                f"?per_page=5&status={status}",
                token=token,
            )
            for row in list((payload or {}).get("workflow_runs") or []):
                run_id = row.get("id")
                if run_id is None or run_id in seen:
                    continue
                seen.add(int(run_id))
                active.append(row)
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as exc:
        logger.warning("active_workflow_runs(%s) failed: %s", workflow_file, exc)
        return []
    return active


def recovery_bundle_in_flight(
    *,
    repo: str | None = None,
    token: str | None = None,
) -> tuple[bool, list[str]]:
    """True when orchestrator or a Sunday bundle child workflow is actively running."""
    active_labels: list[str] = []
    for workflow in sorted(RECOVERY_BUNDLE_WORKFLOWS):
        runs = active_workflow_runs(workflow, repo=repo, token=token)
        if runs:
            active_labels.append(f"{workflow}#{runs[0].get('id')}")
    return bool(active_labels), active_labels


def workflow_failure_actionable(run: dict[str, Any]) -> bool:
    """True when a failed run reflects main-path health, not PR workflow validation.

    Pushes that only touch ``.github/workflows/`` on a feature branch can fail with
    "workflow file issue" before any job starts (see docs/ops/github-actions-flakes.md).
    Those runs must not count as unresolved production failures on ``main``.
    """
    event = str(run.get("event") or "")
    branch = str(run.get("head_branch") or "")
    if event == "push" and branch != "main":
        return False
    return True


def filter_unresolved_workflow_failures(
    failures: list[dict[str, Any]],
    last_success_at: datetime | None,
) -> list[dict[str, Any]]:
    """Keep only failures newer than the latest successful run (actionable regressions)."""
    if last_success_at is None:
        return list(failures)
    unresolved: list[dict[str, Any]] = []
    for row in failures:
        run_at = _parse_github_time(str(row.get("created_at") or ""))
        if run_at is None:
            unresolved.append(row)
            continue
        if run_at > last_success_at:
            unresolved.append(row)
    return unresolved


def recent_workflow_failures(
    workflow_file: str,
    *,
    repo: str | None = None,
    token: str | None = None,
    within_hours: int = 24,
    conclusions: frozenset[str] = frozenset({"failure"}),
) -> list[dict[str, Any]]:
    repo = repo or _github_repo()
    token = token or _github_token()
    if not repo or not token:
        return []
    owner, name = repo.split("/", 1)
    status = "failure" if conclusions == {"failure"} else "completed"
    payload = github_api_get(
        f"/repos/{owner}/{name}/actions/workflows/{workflow_file}/runs"
        f"?per_page={10 if status == 'failure' else 30}&status={status}",
        token=token,
    )
    cutoff = datetime.now(UTC) - timedelta(hours=within_hours)
    failures: list[dict[str, Any]] = []
    for row in list((payload or {}).get("workflow_runs") or []):
        if str(row.get("conclusion") or "") not in conclusions:
            continue
        created = str(row.get("created_at") or "")
        try:
            run_at = datetime.fromisoformat(created.replace("Z", "+00:00"))
        except ValueError:
            continue
        if run_at >= cutoff and workflow_failure_actionable(row):
            failures.append(row)
    return failures


def _parse_github_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _running_inside_ops_monitor_workflow() -> bool:
    """True when this process is the FTSE Ops Monitor GitHub Actions job."""
    ref = os.environ.get("GITHUB_WORKFLOW_REF") or ""
    if "ops-monitor.yml" in ref:
        return True
    return os.environ.get("GITHUB_WORKFLOW") == "FTSE Ops Monitor"


def check_ci_pytest_durations(repo_root: Path | None = None) -> list[OpsFinding]:
    """Warn when CI shard timing store is stale or imbalanced (see ci-main-nightly refresh)."""
    from value_investor.ci_pytest_durations_ops import assess_ci_pytest_durations

    issues = assess_ci_pytest_durations(repo_root=Path(repo_root or Path.cwd()))
    return [
        OpsFinding(
            severity="warn",
            category="ops",
            title=issue.title,
            summary=issue.detail,
            auto_fixable=False,
        )
        for issue in issues
    ]


def check_committed_data_invariants(repo_root: Path | None = None) -> list[OpsFinding]:
    """Research cohesion, verdict inflation, and pound-cap floor on committed data."""
    from value_investor.committed_data_invariants import (
        COMMITTED_DATA_INVARIANTS_OPS_TITLE,
        assess_committed_data_invariants,
    )

    report = assess_committed_data_invariants(repo_root=Path(repo_root or Path.cwd()))
    if report.ok:
        return []
    summary_parts: list[str] = []
    for issue in report.issues[:10]:
        summary_parts.append(f"{issue.check}: {issue.detail}")
    if len(report.issues) > 10:
        summary_parts.append(f"+{len(report.issues) - 10} more checks failed")
    summary = " ".join(summary_parts)
    return [
        OpsFinding(
            severity="warn",
            category="artifacts",
            title=COMMITTED_DATA_INVARIANTS_OPS_TITLE,
            summary=summary,
            auto_fixable=False,
        )
    ]


def check_committed_artifact_pairs(repo_root: Path | None = None) -> list[OpsFinding]:
    """Observe↔post_sale notes and ops_status finding lanes on committed main."""
    from value_investor.committed_artifact_pairs import (
        COMMITTED_ARTIFACT_PAIR_DRIFT_OPS_TITLE,
        assess_committed_artifact_pairs,
    )

    report = assess_committed_artifact_pairs(repo_root=Path(repo_root or Path.cwd()))
    if report.ok:
        return []
    summary_parts = [f"{issue.check}: {issue.detail}" for issue in report.issues[:8]]
    if len(report.issues) > 8:
        summary_parts.append(f"+{len(report.issues) - 8} more pair checks failed")
    return [
        OpsFinding(
            severity="fail",
            category="artifacts",
            title=COMMITTED_ARTIFACT_PAIR_DRIFT_OPS_TITLE,
            summary=" ".join(summary_parts),
            auto_fixable=False,
        )
    ]


def check_workflow_run_health(
    *,
    repo: str | None = None,
    token: str | None = None,
    data_dir: Path | None = None,
) -> list[OpsFinding]:
    """Tier-0 main workflow failures, streaks, and workflow_run_health registry."""
    from value_investor.workflow_run_health import check_workflow_run_health as _check

    return _check(repo=repo, token=token, data_dir=data_dir)


def check_meta_workflow_failures(
    *,
    repo: str | None = None,
    token: str | None = None,
    data_dir: Path | None = None,
) -> list[OpsFinding]:
    """PR7 meta lane: coalesce JSON, eng-agent stale task_id, import-cron 401."""
    from value_investor.meta_workflow_health import check_meta_workflow_failures as _check

    return _check(repo=repo, token=token, data_dir=data_dir)


def check_committed_json(paths: Iterable[Path] = COMMITTED_JSON_PATHS) -> list[OpsFinding]:
    findings: list[OpsFinding] = []
    for path in paths:
        path = Path(path)
        if not path.exists():
            continue
        try:
            read_json(path)
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            findings.append(
                OpsFinding(
                    severity="fail",
                    category="artifacts",
                    title=f"Corrupt committed JSON: {path.as_posix()}",
                    summary=str(exc),
                    auto_fixable=path == DEFAULT_HEALTH_LOG_PATH,
                )
            )
    return findings


# One chained ingest chunk is about an hour. Ops-monitor slots are 02:30, 07:45,
# and 13:15 UTC, so three hours is long enough for that chunk to write a row and
# short enough that a cutoff with no follow-up is visible at the next slot.
# A follow-up that already lowered targets_deferred stays quiet at that slot
# even when the row itself is older than three hours (the slot gap is longer).
_RUNTIME_CUTOFF_FOLLOWUP_GRACE = timedelta(hours=3)


def _health_log_targets_deferred(entry: dict[str, Any]) -> int:
    try:
        return int(entry.get("targets_deferred") or 0)
    except (TypeError, ValueError):
        return 0


def _health_log_run_at(entry: dict[str, Any]) -> datetime | None:
    parsed = _parse_github_time(str(entry.get("run_at") or ""))
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _runtime_cutoff_stall_reason(entries: list[Any], *, now: datetime) -> str | None:
    """Why the latest ingest row should warn, or None while recovery can still work.

    Quiet when the latest row is a cutoff with deferred targets and a later row
    reduced ``targets_deferred``, or when this is the first cutoff after a
    non-cutoff and a chained chunk has not yet had three hours to write.
    Warn when the previous cutoff left the deferred count the same or higher,
    or when that first cutoff is older than three hours and no newer row exists.
    """
    if not entries or not isinstance(entries[-1], dict):
        return None
    latest = entries[-1]
    deferred = _health_log_targets_deferred(latest)
    if not latest.get("runtime_cutoff") or deferred <= 0:
        return None

    previous = entries[-2] if len(entries) >= 2 and isinstance(entries[-2], dict) else None
    if previous is not None and previous.get("runtime_cutoff"):
        previous_deferred = _health_log_targets_deferred(previous)
        if deferred < previous_deferred:
            return None
        return f"previous cutoff deferred {previous_deferred}; this run still deferred {deferred}"

    run_at = _health_log_run_at(latest)
    if run_at is None:
        return None
    current = now.astimezone(UTC) if now.tzinfo is not None else now.replace(tzinfo=UTC)
    if current - run_at > _RUNTIME_CUTOFF_FOLLOWUP_GRACE:
        return "no newer health-log entry within 3 hours of this cutoff"
    return None


def check_ingest_health_log(
    path: Path = DEFAULT_HEALTH_LOG_PATH,
    *,
    now: datetime | None = None,
) -> list[OpsFinding]:
    findings: list[OpsFinding] = []
    if not path.exists():
        findings.append(
            OpsFinding(
                severity="warn",
                category="ingest",
                title="Ingest health log missing",
                summary=f"Expected {path.as_posix()} — weekday ingest loop may not have run yet.",
            )
        )
        return findings

    raw = path.read_bytes()
    try:
        json.loads(raw.decode("utf-8"))
        corrupt = False
    except json.JSONDecodeError:
        corrupt = True

    if corrupt:
        findings.append(
            OpsFinding(
                severity="fail",
                category="ingest",
                title="Ingest health log is corrupt",
                summary="JSON parse failed — stall detection and micro-compile history may reset.",
                auto_fixable=True,
            )
        )
        return findings

    payload = load_health_log_payload(path, backup_corrupt=False)
    entries = list(payload.get("entries") or [])
    if len(entries) < 2:
        findings.append(
            OpsFinding(
                severity="warn",
                category="ingest",
                title="Ingest health log has thin history",
                summary=f"Only {len(entries)} run(s) recorded — stall detection needs ≥2 weekday entries.",
            )
        )
    if ingest_health_stalled(path):
        findings.append(
            OpsFinding(
                severity="warn",
                category="ingest",
                title="Buy-tier filing ingest stalled",
                summary="zero_body_buy_tier unchanged across recent runs — micro-compile or engineering may be needed.",
                auto_fixable=True,
            )
        )
    stall = _runtime_cutoff_stall_reason(entries, now=now or datetime.now(UTC))
    if stall and entries and isinstance(entries[-1], dict):
        latest = entries[-1]
        deferred = _health_log_targets_deferred(latest)
        try:
            completed = int(latest.get("targets_completed") or 0)
        except (TypeError, ValueError):
            completed = 0
        reason = str(latest.get("cutoff_reason") or "runtime_cutoff")
        findings.append(
            OpsFinding(
                severity="warn",
                category="ingest",
                title="Ingest loop hit runtime cutoff",
                summary=(
                    f"Last run deferred {deferred} ticker(s) after completing {completed} "
                    f"({reason}) — {stall}."
                ),
            )
        )
    return findings


def check_latest_bundle(
    path: Path = DEFAULT_LATEST_PATH, *, max_age_hours: int = 168
) -> list[OpsFinding]:
    if not path.exists():
        return [
            OpsFinding(
                severity="fail",
                category="dashboard",
                title="Published dashboard bundle missing",
                summary=f"{path.as_posix()} not found — run ftse-publish or Sunday orchestrator.",
            )
        ]
    try:
        payload = read_json(path)
    except (OSError, ValueError, TypeError) as exc:
        return [
            OpsFinding(
                severity="fail",
                category="dashboard",
                title="Published dashboard bundle corrupt",
                summary=str(exc),
            )
        ]
    updated_at = _parse_github_time(str(payload.get("updated_at") or payload.get("run_at") or ""))
    if updated_at is None:
        return [
            OpsFinding(
                severity="warn",
                category="dashboard",
                title="Dashboard bundle has no updated_at",
                summary="Cannot assess freshness of docs/data/latest.json.",
            )
        ]
    age = datetime.now(UTC) - updated_at
    if age > timedelta(hours=max_age_hours):
        return [
            OpsFinding(
                severity="warn",
                category="dashboard",
                title="Dashboard bundle is stale",
                summary=(
                    f"latest.json updated {updated_at.isoformat()} "
                    f"({int(age.total_seconds() // 3600)}h ago; threshold {max_age_hours}h)."
                ),
            )
        ]
    return []


def _paper_json_payload(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        payload = read_json(path)
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def check_paper_learning_tracks(
    paper_root: Path = DEFAULT_PAPER_DATA_ROOT,
) -> list[OpsFinding]:
    """
    Structural weekday spot-check formerly done on the Automation tab.

    Confirms post-settle paper-auto artifacts and that decision-review covered
    the assessment-model primary and control plus any unfrozen calibrated shadows
    (frozen books are skipped). Does **not** interpret excess vs ^FTSE —
    that stays the Sunday analysis-review / promotion gates.
    """
    from value_investor.assessment_model import (
        control_track_id,
        frozen_tracks,
        primary_track_id,
    )
    from value_investor.knob_calibration import (
        calibrated_shadow_track_id,
        discover_calibration_shadow_ranks,
    )
    from value_investor.paper_auto_scheduling import (
        LAST_RUN_FILENAME,
        last_run_after_settle,
        load_last_run,
    )
    from value_investor.paper_automation import (
        BUY_TIER_LEVEL_SUBDIR,
        BUY_TIER_LEVEL_TRACK_ID,
        CONFIG_FILENAME,
        FUND_FILENAME,
        learning_track_dirs,
    )

    root = Path(paper_root)
    findings: list[OpsFinding] = []
    core_track_ids = tuple(
        dict.fromkeys((primary_track_id(root), control_track_id(root), BUY_TIER_LEVEL_TRACK_ID))
    )
    core_label = ", ".join(core_track_ids)

    if not root.exists():
        findings.append(
            OpsFinding(
                severity="warn",
                category="paper",
                title="Paper automation root missing",
                summary=f"{root.as_posix()} not found — weekday paper-auto has not published yet.",
            )
        )
        return findings

    last_run = load_last_run(root / LAST_RUN_FILENAME)
    if last_run is None:
        findings.append(
            OpsFinding(
                severity="warn",
                category="paper",
                title="Paper-auto last_run.json missing",
                summary=f"Expected {(root / LAST_RUN_FILENAME).as_posix()} after weekday paper-auto.",
            )
        )
    elif not last_run_after_settle(last_run):
        findings.append(
            OpsFinding(
                severity="warn",
                category="paper",
                title="Paper-auto last_run is pre-settle only",
                summary=(
                    "Committed last_run.json has gate.after_settle=false — orchestrator "
                    "should re-dispatch a post-settle pass."
                ),
            )
        )

    summary = _paper_json_payload(root / LEARNING_TRACKS_SUMMARY_FILENAME)
    if summary is None:
        findings.append(
            OpsFinding(
                severity="fail",
                category="paper",
                title="Learning-tracks summary missing",
                summary=(
                    f"{(root / LEARNING_TRACKS_SUMMARY_FILENAME).as_posix()} missing or unreadable "
                    "— weekday paper-auto did not publish a track rollup."
                ),
            )
        )
        summary_tracks: dict[str, Any] = {}
    else:
        summary_tracks = summary.get("tracks") if isinstance(summary.get("tracks"), dict) else {}
        missing_summary = [
            track_id for track_id in core_track_ids if track_id not in summary_tracks
        ]
        if missing_summary:
            findings.append(
                OpsFinding(
                    severity="fail",
                    category="paper",
                    title="Learning-tracks summary missing core tracks",
                    summary=(
                        "paper-auto rollup omitted "
                        + ", ".join(missing_summary)
                        + f" (need {core_label})."
                    ),
                )
            )
        if last_run is not None and last_run_after_settle(last_run):
            skipped = [
                track_id
                for track_id in core_track_ids
                if track_id in summary_tracks
                and not bool((summary_tracks.get(track_id) or {}).get("acted"))
            ]
            if skipped:
                findings.append(
                    OpsFinding(
                        severity="warn",
                        category="paper",
                        title="Core learning tracks did not act",
                        summary=(
                            "Post-settle paper-auto left acted=false for "
                            + ", ".join(skipped)
                            + "."
                        ),
                    )
                )

    review = _paper_json_payload(root / LEARNING_TRACKS_REVIEW_FILENAME)
    if review is None:
        findings.append(
            OpsFinding(
                severity="fail",
                category="paper",
                title="Learning-tracks review missing",
                summary=(
                    f"{(root / LEARNING_TRACKS_REVIEW_FILENAME).as_posix()} missing or unreadable "
                    "— decision-review did not publish the Automation-tab comparison."
                ),
            )
        )
        reviews: dict[str, Any] = {}
    else:
        reviews = review.get("reviews") if isinstance(review.get("reviews"), dict) else {}
        missing_review = [track_id for track_id in core_track_ids if track_id not in reviews]
        if missing_review:
            findings.append(
                OpsFinding(
                    severity="fail",
                    category="paper",
                    title="Learning-tracks review missing core tracks",
                    summary=(
                        "decision-review omitted "
                        + ", ".join(missing_review)
                        + f" (need {core_label})."
                    ),
                )
            )

    frozen = frozen_tracks(root)
    shadow_ids = [
        calibrated_shadow_track_id(rank)
        for rank in discover_calibration_shadow_ranks(root)
        if calibrated_shadow_track_id(rank) not in frozen
    ]
    missing_shadows = [
        track_id
        for track_id in shadow_ids
        if track_id in summary_tracks and track_id not in reviews
    ]
    if review is not None and missing_shadows:
        findings.append(
            OpsFinding(
                severity="fail",
                category="paper",
                title="Calibrated shadows missing from decision-review",
                summary=(
                    "Competing calibrated shadows ran in paper-auto but were omitted from "
                    "learning_tracks_review: " + ", ".join(missing_shadows) + "."
                ),
            )
        )

    track_dirs = learning_track_dirs(root) if root.exists() else {}

    def _tunable(track_id: str) -> bool:
        if track_id in frozen:
            return False
        track_dir = track_dirs.get(track_id)
        if track_dir is None:
            return True
        try:
            config = json.loads((Path(track_dir) / CONFIG_FILENAME).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return True
        return not any(
            config.get(flag)
            for flag in (
                "is_calibration_shadow",
                "is_exclusion_shadow",
                "is_cohort_lab",
                "is_churn_policy_twin",
            )
        )

    saturated_lines: list[str] = []
    for track_id, row in sorted(reviews.items()):
        if not _tunable(track_id):
            continue
        saturated = row.get("saturated_knobs") if isinstance(row, dict) else None
        if not isinstance(saturated, list) or not saturated:
            continue
        parts = [
            f"{item.get('knob')} {item.get('pressure')} at {item.get('bound')}"
            for item in saturated
            if isinstance(item, dict)
        ]
        if parts:
            saturated_lines.append(f"{track_id}: " + ", ".join(parts))
    if saturated_lines:
        findings.append(
            OpsFinding(
                severity="warn",
                category="paper",
                title="Decision-review knobs saturated at bounds",
                summary=(
                    "Proposal rules still fire but these knobs sit at their clamp bound, "
                    "so decision-review can no longer respond on that axis — "
                    + "; ".join(saturated_lines)
                    + ". Human review: the driver (cost model, churn, or concentration) "
                    "is outside the knob's reach. See docs/ops/decision-review.md."
                ),
                auto_fixable=False,
            )
        )

    buy_tier_row = summary_tracks.get(BUY_TIER_LEVEL_TRACK_ID) or {}
    if isinstance(buy_tier_row, dict) and buy_tier_row.get("acted"):
        fund = _paper_json_payload(root / BUY_TIER_LEVEL_SUBDIR / FUND_FILENAME)
        holdings = fund.get("holdings") if isinstance(fund, dict) else None
        if not isinstance(holdings, dict) or not holdings:
            findings.append(
                OpsFinding(
                    severity="fail",
                    category="paper",
                    title="Buy-tier level cohort empty after acted pass",
                    summary=(
                        "buy_tier_level acted but automated_fund.json has no holdings — "
                        "Monday cold start should fill the wide raw-screen Suite B book. "
                        "Do not treat first-fill NAV as promotion truth."
                    ),
                )
            )

    # Observe-only: algo→agree/veto shadow rollup should exist once core tracks act.
    # Also warn when the committed file is still an empty/bootstrap stub — the
    # historic paper-auto publish allowlist omitted F1 overlays, so a present
    # stub silenced the missing-file check while FTSE reviews never rolled up.
    core_acted = any(
        isinstance(summary_tracks.get(tid), dict) and summary_tracks[tid].get("acted")
        for tid in core_track_ids
    )
    agree_veto_rollup = root / "learning_tracks_llm_agree_veto.json"
    if core_acted and not agree_veto_rollup.exists():
        findings.append(
            OpsFinding(
                severity="warn",
                category="paper",
                title="LLM agree/veto shadow rollup missing",
                summary=(
                    f"{agree_veto_rollup.as_posix()} missing after core tracks acted — "
                    "observe-only algo→agree/veto cards should land on each paper-auto "
                    "pass (never blocks fills). See docs/ops/llm-agree-veto-shadow.md."
                ),
                auto_fixable=False,
            )
        )
    elif core_acted and agree_veto_rollup.exists():
        rollup_payload = _paper_json_payload(agree_veto_rollup)
        tracks_payload = rollup_payload.get("tracks") if isinstance(rollup_payload, dict) else None
        note = str(rollup_payload.get("note") or "") if isinstance(rollup_payload, dict) else ""
        empty_tracks = not isinstance(tracks_payload, dict) or not tracks_payload
        bootstrap_stub = "bootstrap stub" in note.lower()
        if empty_tracks or bootstrap_stub:
            findings.append(
                OpsFinding(
                    severity="warn",
                    category="paper",
                    title="LLM agree/veto shadow rollup empty",
                    summary=(
                        f"{agree_veto_rollup.as_posix()} present after core tracks acted "
                        "but tracks are empty (or still the bootstrap stub) — publish "
                        "per-track llm_agree_veto_shadow_review.json via "
                        "paper_auto_publish overlays so the FTSE rollup refreshes. "
                        "Observe-only; never blocks fills. See "
                        "docs/ops/llm-agree-veto-shadow.md."
                    ),
                    auto_fixable=False,
                )
            )

    return findings


def _engineering_queue_needs_hourly(queue_status: dict[str, Any] | None) -> bool:
    """True when open/pr_open tasks or an in-flight agent need the hourly processor."""
    if not queue_status:
        return False
    if int(queue_status.get("open_count") or 0) > 0:
        return True
    if int(queue_status.get("pr_open_count") or 0) > 0:
        return True
    if queue_status.get("in_flight_branch") or queue_status.get("in_flight_pr"):
        return True
    return False


def _workflow_max_age_hours(spec: dict[str, Any], *, queue_status: dict[str, Any] | None) -> int:
    default = int(spec.get("max_age_hours") or 24)
    if spec.get("idle_when") == "engineering_queue_idle":
        if not _engineering_queue_needs_hourly(queue_status):
            return int(spec.get("max_age_hours_idle") or default)
    return default


def _workflow_past_email_ready(key: str, now: datetime) -> bool:
    """True when wall-clock is at/after that workflow's email-ready UTC slot.

    Before the first expected fire window, age since last success is not yet
    actionable (Sunday weekly jobs are ~7d old every Sunday morning; weekday
    jobs look stale after a weekend). Ops-monitor morning pass must not mark
    those rows stale until ``WORKFLOW_EMAIL_READY_UTC``.
    """
    ready = WORKFLOW_EMAIL_READY_UTC.get(key)
    if ready is None:
        return True
    return (now.hour, now.minute) >= ready


def _unresolved_failure_finding(
    name: str,
    workflow: str,
    unresolved: list[dict[str, Any]],
    *,
    repo: str | None,
    token: str | None,
) -> OpsFinding:
    run_ids = ", ".join(str(item.get("id")) for item in unresolved[:3])
    kinds = sorted({str(item.get("conclusion") or "failure") for item in unresolved})
    finding = OpsFinding(
        severity="warn",
        category="workflows",
        title=f"Recent workflow failure: {name}",
        summary=(
            f"{len(unresolved)} unresolved run(s) since last success "
            f"({', '.join(kinds)}; runs: {run_ids})."
        ),
    )
    active = active_workflow_runs(workflow, repo=repo, token=token)
    if active:
        # Dedicated responders (ladder / workflow-failure) may already be
        # re-running — suppress from email until the recovery settles.
        finding.fixed = True
        finding.action_taken = (
            f"Recovery run in flight (#{active[0].get('id')}); suppressed from alert"
        )
    return finding


def _check_schedule_derived_workflows(
    findings: list[OpsFinding],
    checks: list[dict[str, Any]],
    *,
    repo: str | None,
    token: str | None,
    now: datetime,
    workflows_dir: Path | None,
) -> None:
    """Watch every scheduled workflow the hand-tuned list does not already cover."""
    if workflows_dir is None or not Path(workflows_dir).is_dir():
        return
    covered = {str(spec["workflow"]) for spec in MONITORED_WORKFLOWS}
    from value_investor.library_ingest_dispatch import (
        euro_sprint_cron_slots_promised,
        load_euro_ingest_dispatch,
    )

    euro_dispatch = load_euro_ingest_dispatch()
    for scheduled in schedule_watch.scheduled_workflows(Path(workflows_dir)):
        if scheduled.workflow in covered or scheduled.workflow in schedule_watch.EXEMPT:
            continue
        if scheduled.workflow == "euro-ingest-loop.yml" and not euro_sprint_cron_slots_promised(
            euro_dispatch
        ):
            checks.append(
                {
                    "workflow": scheduled.workflow,
                    "name": scheduled.name,
                    "source": "schedule",
                    "crons": list(scheduled.crons),
                    "stale": False,
                    "schedule_promise": False,
                    "dispatch_mode": (euro_dispatch or {}).get("mode"),
                    "recent_failures_24h": 0,
                    "unresolved_failures_24h": 0,
                }
            )
            continue
        last_success = latest_workflow_run(
            scheduled.workflow, repo=repo, token=token, status="success"
        )
        last_run_at = _parse_github_time(str((last_success or {}).get("created_at") or ""))
        overdue, due = schedule_watch.is_overdue(scheduled.crons, last_run_at, now)
        failures = recent_workflow_failures(
            scheduled.workflow,
            repo=repo,
            token=token,
            within_hours=24,
            conclusions=STOPPED_RUN_CONCLUSIONS,
        )
        unresolved = filter_unresolved_workflow_failures(failures, last_run_at)
        checks.append(
            {
                "workflow": scheduled.workflow,
                "name": scheduled.name,
                "source": "schedule",
                "crons": list(scheduled.crons),
                "last_due_at": due.isoformat() if due else None,
                "last_success_at": last_run_at.isoformat() if last_run_at else None,
                "stale": overdue,
                "recent_failures_24h": len(failures),
                "unresolved_failures_24h": len(unresolved),
            }
        )
        if unresolved:
            findings.append(
                _unresolved_failure_finding(
                    scheduled.name, scheduled.workflow, unresolved, repo=repo, token=token
                )
            )
        if overdue:
            if active_workflow_runs(scheduled.workflow, repo=repo, token=token):
                continue
            findings.append(
                OpsFinding(
                    severity="warn",
                    category="workflows",
                    title=f"Workflow overdue: {scheduled.name}",
                    summary=(
                        f"No successful run started since the {due:%Y-%m-%d %H:%M} UTC slot "
                        f"({', '.join(scheduled.crons)}; last success: "
                        f"{last_run_at.isoformat() if last_run_at else 'never'}). Check the "
                        "cron-job.org primary trigger exists and the run was not cancelled. "
                        "See docs/ops/ops-monitor.md#scheduled-workflow-watch."
                    ),
                )
            )


def check_euro_ingest_cron_primary_drift() -> list[OpsFinding]:
    """Warn when sprint cron-job.org jobs are disabled while dispatch still wants them."""
    from value_investor.cron_job_org_state import enabled_applied_map
    from value_investor.euro_ingest_cron_sync import EURO_DISPATCH_TO_SPEC_KEY
    from value_investor.library_ingest_dispatch import (
        cron_enabled_for_dispatch,
        load_euro_ingest_dispatch,
    )

    evaluation = load_euro_ingest_dispatch()
    if not evaluation:
        return []
    desired = cron_enabled_for_dispatch(evaluation)
    applied = enabled_applied_map()
    sprint_keys = (
        "morning",
        "afternoon",
        "midafternoon",
        "evening",
    )
    drift: list[str] = []
    for slot in sprint_keys:
        spec_key = EURO_DISPATCH_TO_SPEC_KEY[slot]
        want = bool(desired.get(slot))
        have = applied.get(spec_key)
        if want and have is False:
            drift.append(spec_key)
        if want and have is None:
            drift.append(f"{spec_key} (never synced)")
    if not drift:
        return []
    mode = str(evaluation.get("mode") or "")
    return [
        OpsFinding(
            severity="warn",
            category="workflows",
            title="Euro ingest cron-job.org primary drift",
            summary=(
                f"Dispatch mode={mode} expects cron-job.org euro sprint jobs enabled, "
                f"but committed enabled_applied is off for: {', '.join(drift)}. "
                "Only late GitHub schedule backups will run until "
                "`euro-ingest-dispatch --sync-cron` re-enables them (or import-ingest-crons). "
                "See docs/ops/euro-depth-sprint.md."
            ),
            auto_fixable=False,
        )
    ]


def check_cron_job_org_import_job_id_gaps(
    *,
    job_ids_path: Path | None = None,
) -> list[OpsFinding]:
    """Warn on incomplete jobId map and report committed daily cron-job.org API usage."""
    from value_investor.cron_job_org_state import daily_api_usage

    repo_root = Path(__file__).resolve().parents[2]
    path = Path(job_ids_path or repo_root / "docs/ops/cron_job_org_job_ids.json")
    usage_day, usage_count = daily_api_usage()
    today = datetime.now(UTC).date().isoformat()
    usage_note = ""
    if usage_day == today and usage_count > 0:
        usage_note = f" Committed API usage today (UTC): {usage_count}/100."
    elif usage_day and usage_count > 0:
        usage_note = f" Last recorded API usage: {usage_count} on {usage_day} (UTC)."

    if not path.is_file():
        if not usage_note:
            return []
        return [
            OpsFinding(
                severity="info",
                category="workflows",
                title="cron-job.org API usage",
                summary=usage_note.strip(),
                auto_fixable=False,
            )
        ]
    data = json.loads(path.read_text(encoding="utf-8"))
    pending = [str(k) for k in (data.get("pending_keys") or ())]
    if not pending and not usage_note:
        return []
    if not pending:
        return [
            OpsFinding(
                severity="warn" if usage_count >= 80 else "info",
                category="workflows",
                title="cron-job.org quota",
                summary=(
                    f"Committed jobId map complete.{usage_note} "
                    "Ingest sync and import skip GET /jobs when keys are mapped and "
                    "enabled/payload state matches."
                ).strip(),
                auto_fixable=False,
            )
        ]
    sample = ", ".join(sorted(pending)[:8])
    extra = f" (+{len(pending) - 8} more)" if len(pending) > 8 else ""
    severity = "warn"
    if usage_count >= 80 and usage_day == today:
        severity = "critical"
    return [
        OpsFinding(
            severity=severity,
            category="workflows",
            title="cron-job.org quota",
            summary=(
                f"{len(pending)} spec key(s) in pending_keys lack committed jobIds "
                f"({sample}{extra}). Import may call GET /jobs when a selected key is "
                f"pending.{usage_note} See docs/ops/dashboard-bridge.md."
            ).strip(),
            auto_fixable=False,
        )
    ]


def check_workflow_dispatch_queue(
    *,
    pending_path: Path | None = None,
) -> list[OpsFinding]:
    from value_investor.workflow_dispatch_coalesce import (
        DEFAULT_PENDING_PATH,
        WORKFLOW_DISPATCH_QUEUE_STUCK_HOURS,
        WORKFLOW_DISPATCH_QUEUE_STUCK_TITLE,
        pending_queue_stuck_rows,
    )

    path = Path(pending_path or DEFAULT_PENDING_PATH)
    stuck = pending_queue_stuck_rows(path=path)
    if not stuck:
        return []
    samples: list[str] = []
    for row in stuck[:5]:
        wf = str(row.get("workflow") or "")
        pin = str((row.get("inputs") or {}).get("pin_ticker") or "")
        samples.append(f"{wf} pin={pin or '-'} since {row.get('enqueued_at')}")
    return [
        OpsFinding(
            severity="warn",
            category="workflows",
            title=WORKFLOW_DISPATCH_QUEUE_STUCK_TITLE,
            summary=(
                f"{len(stuck)} pending workflow_dispatch row(s) older than "
                f"{WORKFLOW_DISPATCH_QUEUE_STUCK_HOURS}h (lane idle flush may not have run). "
                f"Samples: {'; '.join(samples)}"
            ),
            auto_fixable=True,
        )
    ]


def check_workflow_freshness(
    *,
    repo: str | None = None,
    token: str | None = None,
    now: datetime | None = None,
    queue_status: dict[str, Any] | None = None,
    workflows_dir: Path | None = schedule_watch.DEFAULT_WORKFLOWS_DIR,
) -> tuple[list[OpsFinding], list[dict[str, Any]]]:
    findings: list[OpsFinding] = []
    checks: list[dict[str, Any]] = []
    token = token or _github_token()
    if not token:
        findings.append(
            OpsFinding(
                severity="warn",
                category="workflows",
                title="GitHub workflow checks skipped",
                summary="No GITHUB_TOKEN/GH_TOKEN — workflow freshness not evaluated.",
            )
        )
        return findings, checks

    now = now or datetime.now(UTC)
    weekday = now.weekday()

    for spec in MONITORED_WORKFLOWS:
        workflow = str(spec["workflow"])
        key = str(spec["key"])
        schedule = WORKFLOW_SCHEDULES.get(key, {})
        expected_today = weekday in set(spec.get("weekdays") or set())
        max_age_hours = _workflow_max_age_hours(spec, queue_status=queue_status)
        max_age = timedelta(hours=max_age_hours)
        if workflow == "ops-monitor.yml":
            try:
                last_success, last_run_at = latest_workflow_freshness_anchor(
                    workflow, repo=repo, token=token
                )
            except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError) as exc:
                logger.warning("ops-monitor freshness anchor failed: %s", exc)
                last_success, last_run_at = None, None
            if last_run_at is None:
                last_success = latest_workflow_run(
                    workflow, repo=repo, token=token, status="success"
                )
                last_run_at = _parse_github_time(str((last_success or {}).get("created_at") or ""))
        else:
            last_success = latest_workflow_run(workflow, repo=repo, token=token, status="success")
            last_run_at = _parse_github_time(str((last_success or {}).get("created_at") or ""))
        age = (now - last_run_at) if last_run_at else None
        past_ready = _workflow_past_email_ready(key, now)
        # Age alone is not overdue until the day's first expected fire window.
        stale = expected_today and past_ready and (last_run_at is None or age > max_age)
        failures = recent_workflow_failures(
            workflow,
            repo=repo,
            token=token,
            within_hours=12,
            conclusions=STOPPED_RUN_CONCLUSIONS,
        )
        if workflow == "ops-monitor.yml" and repo and token:
            failures = _exclude_ops_monitor_findings_exit_from_failures(
                workflow, failures, repo=repo, token=token
            )
        unresolved = filter_unresolved_workflow_failures(failures, last_run_at)

        row = {
            "workflow": workflow,
            "name": schedule.get("name") or workflow,
            "expected_today": expected_today,
            "past_email_ready": past_ready,
            "max_age_hours": max_age_hours,
            "last_success_at": last_run_at.isoformat() if last_run_at else None,
            "last_success_run_id": (last_success or {}).get("id"),
            "age_hours": round(age.total_seconds() / 3600, 1) if age else None,
            "stale": stale,
            "recent_failures_24h": len(failures),
            "unresolved_failures_12h": len(unresolved),
        }
        checks.append(row)

        if unresolved:
            findings.append(
                _unresolved_failure_finding(
                    str(row["name"]), workflow, unresolved, repo=repo, token=token
                )
            )
        if stale:
            overdue = OpsFinding(
                severity="fail" if expected_today else "warn",
                category="workflows",
                title=f"Workflow overdue: {row['name']}",
                summary=(
                    f"No successful run within {int(max_age.total_seconds() // 3600)}h "
                    f"(last: {last_run_at.isoformat() if last_run_at else 'never'})."
                ),
            )
            overdue = _soften_overdue_finding(
                overdue,
                workflow=workflow,
                key=key,
                now=now,
                repo=repo,
                token=token,
            )
            findings.append(overdue)

    _check_schedule_derived_workflows(
        findings,
        checks,
        repo=repo,
        token=token,
        now=now,
        workflows_dir=workflows_dir,
    )

    recovery_active, recovery_detail = recovery_bundle_in_flight(repo=repo, token=token)
    if recovery_active:
        detail = ", ".join(recovery_detail)
        name_to_workflow = {
            str(row.get("name") or ""): str(row.get("workflow") or "") for row in checks
        }
        for finding in findings:
            if finding.category != "workflows" or not finding.title.startswith("Workflow overdue:"):
                continue
            schedule_name = finding.title.removeprefix("Workflow overdue:").strip()
            workflow_file = name_to_workflow.get(schedule_name, "")
            if workflow_file not in RECOVERY_BUNDLE_WORKFLOWS:
                continue
            if finding.severity == "fail":
                finding.severity = "warn"
            finding.summary = f"{finding.summary} Recovery bundle in flight ({detail})."

    return findings, checks


def _open_pr_head_ref(pr: dict[str, Any]) -> str:
    """Branch tip from gh JSON, workflow snapshots, or GitHub REST ``head.ref``."""
    from value_investor.engineering_recovery import _normalize_open_pr_row

    return str(_normalize_open_pr_row(pr).get("headRefName") or "").strip()


def _is_orphaned_pr_open_task(row: dict[str, Any], open_prs: list[dict[str, Any]] | None) -> bool:
    """True when pr_open has no matching open GitHub PR (or no recorded PR when PR list omitted)."""
    if str(row.get("status") or "") != "pr_open":
        return False
    branch = str(row.get("branch_name") or "").strip()
    if open_prs is not None:
        if branch and any(
            _open_pr_head_ref(pr) == branch for pr in open_prs if isinstance(pr, dict)
        ):
            return False
        return True
    if row.get("pr_url") or row.get("pr_number"):
        return False
    return True


def check_engineering_queue(
    *,
    open_prs: list[dict[str, Any]] | None = None,
    tasks_path: Path = COMMITTED_TASKS_PATH,
    repo: str | None = None,
    token: str | None = None,
) -> tuple[list[OpsFinding], dict[str, Any]]:
    findings: list[OpsFinding] = []
    status = summarize_queue(tasks_path=tasks_path, open_prs=open_prs)
    queue_dict = status.to_dict()

    orphaned = [
        row
        for row in load_engineering_tasks(tasks_path).get("tasks") or []
        if _is_orphaned_pr_open_task(row, open_prs)
    ]
    if orphaned:
        ids = ", ".join(str(row.get("id")) for row in orphaned)
        findings.append(
            OpsFinding(
                severity="warn",
                category="engineering",
                title="Orphaned pr_open engineering tasks",
                summary=f"Tasks without matching open PR: {ids}",
                auto_fixable=True,
            )
        )

    from value_investor.engineering_recovery import (
        PR_OPEN_STAMP_LAG_FINDING_TITLE,
        list_merge_sync_lag_tasks,
        list_pr_open_stamp_lag_tasks,
    )
    from value_investor.project_traffic import QUEUE_MERGE_SYNC_FINDING_TITLE

    stamp_lag = list_pr_open_stamp_lag_tasks(
        tasks_path=tasks_path,
        open_prs=open_prs,
        repo=repo,
        token=token,
    )
    if stamp_lag:
        ids = ", ".join(str(row.get("task_id")) for row in stamp_lag[:8])
        findings.append(
            OpsFinding(
                severity="warn",
                category="engineering",
                title=PR_OPEN_STAMP_LAG_FINDING_TITLE,
                summary=(
                    f"{len(stamp_lag)} open task(s) already have a live eng PR but "
                    f"lack pr_open stamp: {ids}. Ops autofix restamps via recover-queue."
                ),
                auto_fixable=True,
            )
        )

    merge_lag = list_merge_sync_lag_tasks(
        tasks_path=tasks_path,
        repo=repo,
        token=token,
    )
    if merge_lag:
        ids = ", ".join(str(row.get("task_id")) for row in merge_lag[:8])
        findings.append(
            OpsFinding(
                severity="warn",
                category="engineering",
                title=QUEUE_MERGE_SYNC_FINDING_TITLE,
                summary=(
                    f"{len(merge_lag)} task(s) still open/pr_open after GitHub merge: {ids}. "
                    "Handed to project-traffic PM remediation; email only if repair fails."
                ),
                auto_fixable=True,
            )
        )

    if status.failed_count:
        findings.append(
            OpsFinding(
                severity="warn",
                category="engineering",
                title="Failed engineering tasks in queue",
                summary=f"{status.failed_count} task(s) marked failed — recovery may retry or park.",
                auto_fixable=True,
            )
        )

    parked = summarize_parked_tasks_needing_attention(tasks_path)
    if parked:
        ids = ", ".join(str(row.get("id")) for row in parked[:5])
        findings.append(
            OpsFinding(
                severity="warn",
                category="engineering",
                title="Parked engineering tasks need manual review",
                summary=f"{len(parked)} parked task(s): {ids}",
            )
        )

    if status.spend_blocked:
        findings.append(
            OpsFinding(
                severity="warn",
                category="engineering",
                title="Engineering spend checkpoint reached",
                summary=(
                    f"${status.spend_since_checkpoint_usd:.2f} / "
                    f"${status.spend_checkpoint_usd:.2f} — agent dispatch paused."
                ),
            )
        )
    return findings, queue_dict


ENGINEERING_PR_CI_NOT_GREEN_TITLE = "Engineering PR CI not green"
ENGINEERING_PR_CI_ESCALATION_TITLE = "Engineering PR CI heal exhausted"
ENGINEERING_PR_CI_RED_ESCALATE_HOURS = 24


def _engineering_pr_ci_heal_path_closed(
    task_row: dict[str, Any],
    *,
    head_sha: str,
) -> bool:
    from value_investor.pr_ci_test_heal import HEAL_INELIGIBLE_REASONS

    evidence = task_row.get("evidence") if isinstance(task_row.get("evidence"), dict) else {}
    heal = (
        evidence.get("pr_ci_test_heal") if isinstance(evidence.get("pr_ci_test_heal"), dict) else {}
    )
    skip = (
        evidence.get("pr_ci_test_heal_skip")
        if isinstance(evidence.get("pr_ci_test_heal_skip"), dict)
        else {}
    )
    if str(skip.get("reason") or "") in HEAL_INELIGIBLE_REASONS:
        return True
    if heal.get("dispatched") and str(heal.get("head_sha") or "") == head_sha:
        return True
    return False


def _engineering_pr_ci_not_green_severity(
    *,
    task_row: dict[str, Any],
    head_sha: str,
    pr_number: int,
    repo: str,
    token: str,
    now: datetime,
) -> str:
    """Warn while heal may still run; fail after sustained red once heal path is closed."""
    if not _engineering_pr_ci_heal_path_closed(task_row, head_sha=head_sha):
        return "warn"
    from value_investor.engineering_recovery import _pr_check_state

    check_state = _pr_check_state(pr_number, repo=repo, token=token)
    first_fail = check_state.get("earliest_required_failure_at")
    if not isinstance(first_fail, datetime):
        return "warn"
    if str(check_state.get("head_sha") or "") != head_sha:
        return "warn"
    age = now - first_fail
    if age >= timedelta(hours=ENGINEERING_PR_CI_RED_ESCALATE_HOURS):
        return "fail"
    return "warn"


def check_engineering_pr_ci_not_green(
    *,
    open_prs: list[dict[str, Any]] | None = None,
    tasks_path: Path = COMMITTED_TASKS_PATH,
    repo: str | None = None,
    token: str | None = None,
) -> list[OpsFinding]:
    """Warn when a pr_open engineering task has an open PR whose head is not CI-green."""
    from value_investor.engineering_queue import IN_FLIGHT_STATUS
    from value_investor.pr_green import evaluate_pr_green

    if not open_prs:
        return []
    repo = repo or _github_repo()
    if not repo:
        return []
    token = token or _github_token()
    pr_by_branch = {
        str(row.get("headRefName") or row.get("head_branch") or "").strip(): row
        for row in open_prs
        if isinstance(row, dict)
    }
    findings: list[OpsFinding] = []
    now = datetime.now(UTC)
    for row in load_engineering_tasks(tasks_path).get("tasks") or []:
        if str(row.get("status") or "") != IN_FLIGHT_STATUS:
            continue
        branch = str(row.get("branch_name") or "").strip()
        task_id = str(row.get("id") or "")
        if not branch or not task_id:
            continue
        pr = pr_by_branch.get(branch)
        if not isinstance(pr, dict) or pr.get("number") is None:
            continue
        try:
            green = evaluate_pr_green(int(pr["number"]), repo=repo, wait=False)
        except (OSError, ValueError, RuntimeError):
            continue
        if green.is_green:
            continue
        if not green.failing_checks:
            continue
        failed = ", ".join(row.name for row in green.failing_checks[:6])
        pr_n = int(pr["number"])
        severity = _engineering_pr_ci_not_green_severity(
            task_row=row,
            head_sha=str(green.head_sha),
            pr_number=pr_n,
            repo=repo,
            token=token,
            now=now,
        )
        summary = (
            f"Task `{task_id}` PR #{pr_n} (`{branch}`) has failing CI: {failed}. "
            "ci-pr-autofix diagnoses pytest; traffic may pause dispatch. "
            "See docs/ops/ci-fix-automation.md#pr-ci-monitoring."
        )
        if severity == "fail":
            summary += f" Heal path closed and CI red on this head for ≥{ENGINEERING_PR_CI_RED_ESCALATE_HOURS}h — escalate."
        findings.append(
            OpsFinding(
                severity=severity,
                category="engineering",
                title=ENGINEERING_PR_CI_NOT_GREEN_TITLE,
                summary=summary,
                auto_fixable=False,
            )
        )
    return findings


def check_engineering_pr_ci_escalation(
    *,
    traffic_report: Any,
    tasks_path: Path = COMMITTED_TASKS_PATH,
) -> list[OpsFinding]:
    """Escalate when stuck PRs exhausted traffic fix-request budget."""
    from value_investor.project_traffic import _traffic_policy, get_traffic_control_state

    if traffic_report is None:
        return []
    policy = _traffic_policy()
    max_fix = max(1, int(policy.get("max_fix_requests_per_pr") or 2))
    state = get_traffic_control_state(tasks_path=tasks_path)
    history = state.get("fix_requests") if isinstance(state.get("fix_requests"), dict) else {}
    stuck_by_number = {
        int(row.number): row for row in list(getattr(traffic_report, "stuck_prs", []) or [])
    }
    findings: list[OpsFinding] = []
    seen: set[int] = set()
    for action in list(getattr(traffic_report, "actions", []) or []):
        kind = str(getattr(action, "kind", "") or "")
        detail = str(getattr(action, "detail", "") or "")
        pr_number = getattr(action, "pr_number", None)
        if kind != "skip_fix_request" or "max_fix_requests" not in detail:
            continue
        if not isinstance(pr_number, int) or pr_number in seen:
            continue
        seen.add(pr_number)
        stuck = stuck_by_number.get(pr_number)
        branch = getattr(stuck, "branch", None) if stuck else getattr(action, "branch", None)
        task_id = getattr(stuck, "task_id", None) if stuck else None
        findings.append(
            OpsFinding(
                severity="fail",
                category="engineering",
                title=ENGINEERING_PR_CI_ESCALATION_TITLE,
                summary=(
                    f"PR #{pr_number} ({branch or '?'}) hit max traffic fix requests ({max_fix}) "
                    f"while CI remains red{f' for task `{task_id}`' if task_id else ''}. "
                    "Human or coordinator must patch/tests or close the PR; dispatch stays paused "
                    "while stuck. See docs/ops/project-traffic.md."
                ),
                auto_fixable=False,
                email_highlight=True,
            )
        )
    for pr_number, entry in history.items():
        try:
            num = int(pr_number)
        except ValueError:
            continue
        if num in seen:
            continue
        if int(entry.get("count") or 0) < max_fix:
            continue
        if num not in stuck_by_number:
            continue
        stuck = stuck_by_number[num]
        findings.append(
            OpsFinding(
                severity="fail",
                category="engineering",
                title=ENGINEERING_PR_CI_ESCALATION_TITLE,
                summary=(
                    f"PR #{num} ({stuck.branch}) has {int(entry.get('count') or 0)} traffic fix "
                    f"requests at the cap ({max_fix}) with CI still failing"
                    f"{f' (task `{stuck.task_id}`)' if stuck.task_id else ''}. "
                    "Escalate to human/coordinator review."
                ),
                auto_fixable=False,
                email_highlight=True,
            )
        )
        seen.add(num)
    return findings


def check_stale_open_prs(
    *,
    open_prs: list[dict[str, Any]] | None = None,
    repo: str | None = None,
    token: str | None = None,
) -> list[OpsFinding]:
    """Warn when an open PR conflicts with main (owner/agent must rebase or close it).

    Engineering preflight treats such a PR as a non-blocking ``stale_pr`` note instead
    of a merge-tree clash on every task, so without this finding nobody would be told.
    """
    from value_investor.project_traffic import (
        STALE_OPEN_PR_FINDING_TITLE,
        list_main_conflicting_prs,
    )

    if not open_prs:
        return []
    stale = list_main_conflicting_prs(open_prs, repo=repo, token=token)
    if not stale:
        return []
    preview = "; ".join(
        f"#{row['number']} {row['branch'] or '?'}"
        + (f" ({row['title'][:60]})" if row.get("title") else "")
        for row in stale[:5]
    )
    if len(stale) > 5:
        preview += f" (+{len(stale) - 5} more)"
    return [
        OpsFinding(
            severity="warn",
            category="engineering",
            title=STALE_OPEN_PR_FINDING_TITLE,
            summary=(
                f"{len(stale)} open PR(s) no longer merge cleanly into main: {preview}. "
                "Engineering preflight reports them as non-blocking stale_pr notes; the PR "
                "owner (or a conflict-resolve agent) should merge main / rebase, or close it."
            ),
            auto_fixable=False,
        )
    ]


def check_engineering_sync(
    *,
    open_prs: list[dict[str, Any]] | None = None,
    tasks_path: Path = COMMITTED_TASKS_PATH,
    repo: str | None = None,
    token: str | None = None,
    recent_agent_failures: list[dict[str, Any]] | None = None,
) -> tuple[list[OpsFinding], EngineeringSyncReport]:
    failures = (
        list(recent_agent_failures)
        if recent_agent_failures is not None
        else recent_workflow_failures(
            ENGINEERING_AGENT_WORKFLOW,
            repo=repo,
            token=token,
            within_hours=6,
        )
    )
    report = run_engineering_sync(
        tasks_path=tasks_path,
        open_prs=open_prs,
        recent_agent_failures=failures,
        apply=False,
    )
    status = summarize_queue(tasks_path=tasks_path, open_prs=open_prs)
    findings: list[OpsFinding] = []
    for row in summarize_sync_findings(
        report,
        status_open_count=status.open_count,
        in_flight_pr=status.in_flight_pr,
    ):
        findings.append(
            OpsFinding(
                severity=row["severity"],
                category="engineering",
                title=row["title"],
                summary=row["summary"],
                auto_fixable=True,
            )
        )
    return findings, report


def check_automation_waste(
    *,
    open_prs: list[dict[str, Any]] | None = None,
    tasks_path: Path = COMMITTED_TASKS_PATH,
    repo: str | None = None,
    token: str | None = None,
    recent_agent_failures: list[dict[str, Any]] | None = None,
) -> list[OpsFinding]:
    """Detect repetitive Cursor-spend automation that fails to land work."""
    from value_investor.automation_waste import (
        CURSOR_SPEND_WORKFLOWS,
        collect_automation_waste_signals,
        count_failures_by_workflow,
    )

    failures = (
        list(recent_agent_failures)
        if recent_agent_failures is not None
        else recent_workflow_failures(
            ENGINEERING_AGENT_WORKFLOW,
            repo=repo,
            token=token,
            within_hours=6,
        )
    )

    def _fetch(workflow: str, window_hours: float) -> list[dict[str, Any]]:
        if workflow == ENGINEERING_AGENT_WORKFLOW:
            return failures
        return recent_workflow_failures(
            workflow,
            repo=repo,
            token=token,
            within_hours=int(window_hours),
        )

    workflow_counts = count_failures_by_workflow(
        _fetch,
        workflows=CURSOR_SPEND_WORKFLOWS,
        window_hours=12,
    )
    signals = collect_automation_waste_signals(
        tasks_path=tasks_path,
        open_prs=open_prs,
        recent_agent_failures=failures,
        cursor_workflow_failure_counts=workflow_counts,
    )
    findings: list[OpsFinding] = []
    for signal in signals:
        findings.append(
            OpsFinding(
                severity=signal.severity,
                category="automation_waste",
                title=signal.title,
                summary=signal.summary,
                auto_fixable=signal.auto_remediable,
            )
        )
    return findings


def check_agent_token_usage() -> list[OpsFinding]:
    """Real Cursor token usage. Observe-only; the estimated-USD cap stays the hard gate."""
    from value_investor.agent_usage_report import collect_token_usage_report

    try:
        _report, rows, _backfill = collect_token_usage_report(backfill=None)
    except Exception as exc:
        logger.exception("agent token usage check failed")
        return [
            OpsFinding(
                severity="warn",
                category="budget",
                title="Agent token usage check failed",
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(row["severity"]),
            category=str(row["category"]),
            title=str(row["title"]),
            summary=str(row["summary"]),
            auto_fixable=False,
        )
        for row in rows
    ]


def check_ops_budget() -> list[OpsFinding]:
    status = weekly_ops_budget_status()
    if not status:
        return []
    findings: list[OpsFinding] = []
    used = float(status.get("estimated_spend_weekly_ops_usd_this_week") or 0)
    cap = float(status.get("weekly_ops_cap_usd") or 0)
    if cap > 0 and used / cap >= 0.9:
        findings.append(
            OpsFinding(
                severity="warn",
                category="budget",
                title="Weekly ops budget nearly exhausted",
                summary=f"${used:.2f} / ${cap:.2f} weekly ops spend used.",
            )
        )
    return findings


def check_missing_ir_allowlist_stall(
    *,
    market_status_path: Path = Path("docs/data/market_status.json"),
    runs_path: Path | None = None,
    min_zero_yield: int = 2,
) -> list[OpsFinding]:
    """Escalate when unmeasured/zero-body stays stuck with 0 IR URLs after N 0-improves.

    Observe-only: do not auto-park unmeasured, rememo, or mint eng from this finding
    alone. Daily hub already surfaces deepen Discuss; this finding names the real
    blocker (empty IR allowlist) so PM/eng seed instead of endless empty pins.
    """
    from value_investor.ingest_gap_closure import stuck_coverage_tickers_missing_ir
    from value_investor.storage import read_json

    try:
        status = read_json(market_status_path) if market_status_path.exists() else {}
    except (OSError, ValueError, TypeError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="ingest",
                title="Missing-IR allowlist stall check failed",
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    if not isinstance(status, dict) or not status:
        return []

    rows = stuck_coverage_tickers_missing_ir(
        market_status=status,
        runs_path=runs_path,
        min_zero_yield=min_zero_yield,
    )
    if not rows:
        return []

    focus_rows = [r for r in rows if r.get("is_focus")]
    spare_rows = [r for r in rows if not r.get("is_focus")]
    primary = focus_rows or rows
    samples = ", ".join(
        f"{r['market_id']}/{r['ticker']} ({r['coverage_hole']}, "
        f"{r['zero_yield_intensives']}×0-improve, ir_allowlist=0)"
        for r in primary[:4]
    )
    extra = f" (+{len(primary) - 4} more)" if len(primary) > 4 else ""
    slot_note = (
        "Focus-head severity; spare sprint rows also included when present."
        if focus_rows and spare_rows
        else (
            "Spare-sprint path (warn) — seed IR on spare deepen; do not divert the euro priority slot."
            if spare_rows and not focus_rows
            else "Focus-head severity."
        )
    )
    return [
        OpsFinding(
            severity="high" if focus_rows else "warn",
            category="ingest",
            title="Unmeasured/zero-body stall needs IR allowlist seed",
            summary=(
                f"{len(rows)} coverage-hole ticker(s) still unmeasured/zero-body after "
                f"≥{min_zero_yield} intensive 0-improve pins with empty IR allowlist: "
                f"{samples}{extra}. {slot_note} Seed `_BUILTIN_IR_URLS` / issuer PDFs "
                "or fix discovery — do not auto-park unmeasured and do not keep empty "
                "intensify-only loops. Daily hub deepen Discuss remains; this finding "
                "aims at the IR-seed blocker."
            ),
            auto_fixable=False,
        )
    ]


def check_thin_memo_learning_gap() -> list[OpsFinding]:
    """Monitor so-what ``thin_memo_counted_as_coverage`` clearance on the focus library."""
    from value_investor.thin_memo_clearance import (
        THIN_MEMO_FLAG_ID,
        build_thin_memo_clearance_status,
    )

    try:
        status = build_thin_memo_clearance_status()
    except (OSError, ValueError, TypeError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title="Thin-memo learning gap check failed",
                summary=str(exc),
            )
        ]

    if status.get("cleared") and not status.get("live_flag_would_fire"):
        return []

    thin = int(status.get("thin_sample_count") or 0)
    threshold = int(status.get("thin_sample_threshold") or 5)
    market = str(status.get("market_id") or "euro_depth")
    zero_n = int(status.get("zero_body_target_count") or 0)
    rememo_n = int(status.get("rememo_pending_count") or 0)
    summary = (
        f"{status.get('summary')} "
        f"Factory heal: ops-monitor / euro-ingest-loop run "
        f"`thin_memo_factory_heal` (deepen-thin then body-lag rememo); "
        f"manual drill-down: `ftse-library deepen-thin --markets {market}` then "
        f"`ftse-analysis-review system-gaps --write` / `ftse-progress-report so-what`."
    )
    severity = "warn" if thin <= threshold + 2 else "fail"
    # Healable when deepen and/or body-lag rememo can progress the sample.
    return [
        OpsFinding(
            severity=severity,
            category="research",
            title=f"So-what learning gap active ({THIN_MEMO_FLAG_ID})",
            summary=summary,
            auto_fixable=zero_n > 0 or rememo_n > 0,
        )
    ]


def check_buy_tier_flip_lag(
    *,
    latest_path: Path = DEFAULT_LATEST_PATH,
    research_root: Path | None = None,
    memo_dir: Path | None = None,
    store_path: Path | None = None,
    library_root: Path | None = None,
    policy_path: Path | None = None,
    include_admitted: bool = True,
    persist: bool = True,
) -> list[OpsFinding]:
    """Observe-only: warn when recent buy-tier flips are not yet usable.

    Refreshes ``docs/data/buy_tier_flip_lag.json`` across FTSE live + admitted
    learning markets (surfacing + stage lag clocks). Library ``has_memo`` and a
    missing local filings index inherit the sibling-home join from flip-lag
    (exact Yahoo ticker; ``index_home_market``). Does not deepen ingest or
    rememo, copy memos or filings indexes, or auto-fix. Ops warn stays
    path-incomplete ≥24h only (not accumulate miss).
    """
    from value_investor.buy_tier_flip_lag import (
        DEFAULT_LIBRARY_ROOT,
        DEFAULT_MEMO_DIR,
        DEFAULT_POLICY_PATH,
        DEFAULT_RESEARCH_ROOT,
        DEFAULT_STORE_PATH,
        ops_finding_from_flip_lag,
        update_buy_tier_flip_lag,
    )

    path = Path(store_path) if store_path is not None else DEFAULT_STORE_PATH
    try:
        payload = update_buy_tier_flip_lag(
            latest_path=Path(latest_path),
            research_root=Path(research_root)
            if research_root is not None
            else DEFAULT_RESEARCH_ROOT,
            memo_dir=Path(memo_dir) if memo_dir is not None else DEFAULT_MEMO_DIR,
            store_path=path,
            library_root=Path(library_root) if library_root is not None else DEFAULT_LIBRARY_ROOT,
            policy_path=Path(policy_path) if policy_path is not None else DEFAULT_POLICY_PATH,
            include_admitted=include_admitted,
            persist=persist,
        )
    except (OSError, ValueError, TypeError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="ingest",
                title="Buy-tier flip lag observe failed",
                summary=str(exc),
            )
        ]
    finding = ops_finding_from_flip_lag(payload)
    if not finding:
        return []
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "warn"),
            category=str(finding.get("category") or "ingest"),
            title=str(finding.get("title") or "New buy-tier not yet usable"),
            summary=str(finding.get("summary") or ""),
            auto_fixable=bool(finding.get("auto_fixable")),
        )
    ]


def check_library_cold_dual_write(
    *,
    status_path: Path | None = None,
) -> list[OpsFinding]:
    """Warn when library cold dual-write S3 upload failed (observe-only)."""
    from value_investor.library_cold_dual_write import (
        DEFAULT_STATUS_PATH,
        load_dual_write_status,
        ops_finding_from_dual_write_status,
    )

    path = Path(status_path) if status_path is not None else DEFAULT_STATUS_PATH
    if not path.is_file():
        return []
    payload = load_dual_write_status(path)
    if payload is None and path.is_file():
        return [
            OpsFinding(
                severity="warn",
                category="data",
                title="Library cold dual-write status unreadable",
                summary=f"Could not parse {path.as_posix()}.",
                auto_fixable=False,
            )
        ]
    finding = ops_finding_from_dual_write_status(payload)
    if not finding:
        return []
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "warn"),
            category=str(finding.get("category") or "data"),
            title=str(finding.get("title") or "Library cold dual-write upload failed"),
            summary=str(finding.get("summary") or ""),
            auto_fixable=bool(finding.get("auto_fixable")),
        )
    ]


def check_universe_filing_archive_miss_rate(
    *,
    flip_lag_path: Path | None = None,
    store_path: Path | None = None,
    persist: bool = True,
) -> list[OpsFinding]:
    """Observe-only: L499 archive body-miss proxy from flip-lag (no crawler).

    Refreshes ``docs/data/universe_filing_archive_miss_rate.json``. Warns when
    miss rate is elevated with open body gaps. Does not deepen ingest or rememo.
    """
    from value_investor.universe_filing_archive_miss_rate import (
        DEFAULT_FLIP_LAG_PATH,
        DEFAULT_STORE_PATH,
        ops_finding_from_archive_miss_rate,
        update_universe_filing_archive_miss_rate,
    )

    path = Path(store_path) if store_path is not None else DEFAULT_STORE_PATH
    flip_path = Path(flip_lag_path) if flip_lag_path is not None else DEFAULT_FLIP_LAG_PATH
    try:
        payload = update_universe_filing_archive_miss_rate(
            flip_lag_path=flip_path,
            store_path=path,
            persist=persist,
        )
    except (OSError, ValueError, TypeError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="ingest",
                title="Universe archive miss-rate observe failed",
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    finding = ops_finding_from_archive_miss_rate(payload)
    if not finding:
        return []
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "warn"),
            category=str(finding.get("category") or "ingest"),
            title=str(finding.get("title") or "Universe archive body-miss rate elevated"),
            summary=str(finding.get("summary") or ""),
            auto_fixable=bool(finding.get("auto_fixable")),
        )
    ]


def check_universe_filing_archive_pack_bottleneck(
    *,
    store_path: Path | None = None,
    stale_after_hours: float | None = None,
) -> list[OpsFinding]:
    """Observe-only: post-run archive pack bottleneck review (no deepen rewrite).

    Reads ``docs/data/universe_filing_archive_bottleneck_review.json`` written by
    the nightly 22:00 UTC ``universe-filing-archive-pack`` workflow. Warns when
    the review is missing/stale or (on an allowed dry pass) a stage dominates.
    Suspend/quiet_only outcomes while euro fat is active do **not** warn.
    """
    from value_investor.universe_filing_archive_pack_run import (
        DEFAULT_BOTTLENECK_PATH,
        DEFAULT_STALE_AFTER_HOURS,
        ops_finding_from_bottleneck_review,
    )

    path = Path(store_path) if store_path is not None else DEFAULT_BOTTLENECK_PATH
    payload: dict[str, Any] | None = None
    if path.exists():
        try:
            raw = read_json(path)
            payload = raw if isinstance(raw, dict) else None
        except (OSError, ValueError, TypeError) as exc:
            return [
                OpsFinding(
                    severity="warn",
                    category="ingest",
                    title="Universe archive pack bottleneck review unreadable",
                    summary=str(exc),
                    auto_fixable=False,
                )
            ]
    stale = float(stale_after_hours) if stale_after_hours is not None else DEFAULT_STALE_AFTER_HOURS
    finding = ops_finding_from_bottleneck_review(payload, stale_after_hours=stale)
    if not finding:
        return []
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "warn"),
            category=str(finding.get("category") or "ingest"),
            title=str(finding.get("title") or "Universe archive pack processing bottleneck"),
            summary=str(finding.get("summary") or ""),
            auto_fixable=bool(finding.get("auto_fixable")),
        )
    ]


def check_universe_filing_archive_auto_widen(
    *,
    status_path: Path | None = None,
    now: datetime | None = None,
) -> list[OpsFinding]:
    """Info when the quiet-night rule raises, holds, or heals the archive ceiling.

    Reads ``universe_filing_archive_status.json``. A healed cap is already
    snapped back onto the documented rung (``fixed=True``). Observe-only
    issues stay reported and do not eng-spray.
    """
    from value_investor.universe_filing_archive_stage import (
        FINDING_TITLE_AUTO_WIDEN,
        ops_findings_from_ceiling,
    )
    from value_investor.universe_filing_archive_status import DEFAULT_STATUS_PATH

    path = Path(status_path) if status_path is not None else DEFAULT_STATUS_PATH
    if not path.exists():
        return []
    try:
        raw = read_json(path)
        payload = raw if isinstance(raw, dict) else {}
    except (OSError, ValueError, TypeError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="ingest",
                title="Cold-store archive pack status unreadable",
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    rows = ops_findings_from_ceiling(
        payload.get("stage_ladder") if isinstance(payload.get("stage_ladder"), dict) else {},
        now=now,
    )
    findings: list[OpsFinding] = []
    for finding in rows:
        findings.append(
            OpsFinding(
                severity=str(finding.get("severity") or "info"),
                category=str(finding.get("category") or "ingest"),
                title=str(finding.get("title") or FINDING_TITLE_AUTO_WIDEN),
                summary=str(finding.get("summary") or ""),
                auto_fixable=bool(finding.get("auto_fixable")),
                fixed=bool(finding.get("fixed")),
                action_taken=(
                    str(finding.get("action_taken")) if finding.get("action_taken") else None
                ),
            )
        )
    return findings


def check_ingest_occupancy_mismatch(
    *,
    dispatch_path: Path | None = None,
    market_status_path: Path | None = None,
    pack_run_path: Path | None = None,
    tasks_path: Path | None = None,
    store_path: Path | None = None,
    dispatch: dict[str, Any] | None = None,
    market_status: dict[str, Any] | None = None,
    pack_run: dict[str, Any] | None = None,
    tasks: dict[str, Any] | None = None,
    persist: bool = True,
) -> list[OpsFinding]:
    """Observe-only: euro badge says sprint while head_needs_fat_slot is false.

    Always writes ``docs/data/ingest_occupancy.json``. The finding fires only
    on that badge/bit disagreement. It does not turn sprint back on.
    """
    from value_investor.ingest_occupancy import (
        DEFAULT_OCCUPANCY_PATH,
        MISMATCH_TITLE,
        build_ingest_occupancy,
        occupancy_finding_summary,
        write_ingest_occupancy,
    )
    from value_investor.library_ingest_dispatch import DEFAULT_DISPATCH_PATH
    from value_investor.market_status import DEFAULT_MARKET_STATUS_PATH
    from value_investor.universe_filing_archive_status import DEFAULT_PACK_RUN_PATH

    row = build_ingest_occupancy(
        dispatch=dispatch,
        market_status=market_status,
        pack_run=pack_run,
        tasks=tasks,
        dispatch_path=dispatch_path or DEFAULT_DISPATCH_PATH,
        market_status_path=market_status_path or DEFAULT_MARKET_STATUS_PATH,
        pack_run_path=pack_run_path or DEFAULT_PACK_RUN_PATH,
        tasks_path=tasks_path or COMMITTED_TASKS_PATH,
    )
    if persist:
        write_ingest_occupancy(
            row, Path(store_path) if store_path is not None else DEFAULT_OCCUPANCY_PATH
        )
    if not row.get("mismatch"):
        return []
    return [
        OpsFinding(
            severity="warn",
            category="ingest",
            title=MISMATCH_TITLE,
            summary=occupancy_finding_summary(row),
            auto_fixable=False,
        )
    ]


def check_ingest_lane_early_stop(
    path: Path | None = None,
) -> list[OpsFinding]:
    """Info when a library ingest lane ended early (empty backlog or idle streak).

    Does not warn on stall — that stays on the health log.
    """
    from value_investor.ingest_lane_early_stop import DEFAULT_LANE_RUN_PATH

    store = Path(path) if path is not None else DEFAULT_LANE_RUN_PATH
    if not store.exists():
        return []
    try:
        payload = json.loads(store.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    by_lane = payload.get("by_lane") if isinstance(payload, dict) else None
    if not isinstance(by_lane, dict):
        return []
    findings: list[OpsFinding] = []
    for lane, row in sorted(by_lane.items()):
        if not isinstance(row, dict):
            continue
        early = row.get("early_stop")
        if not isinstance(early, dict) or not early.get("reason"):
            continue
        findings.append(
            OpsFinding(
                severity="info",
                category="ingest",
                title=f"Ingest lane early stop ({lane})",
                summary=(
                    f"reason={early.get('reason')} names_processed={early.get('names_processed')} "
                    f"idle_streak={early.get('idle_streak')}"
                    + (f" detail={early.get('detail')}" if early.get("detail") else "")
                ),
                auto_fixable=False,
            )
        )
    return findings


def check_ingest_post_run_review(
    *,
    library_root: Path | None = None,
    health_log_path: Path = DEFAULT_HEALTH_LOG_PATH,
    policy: dict[str, Any] | None = None,
    policy_path: Path | None = None,
    tasks_path: Path = COMMITTED_TASKS_PATH,
    weekday_rememo_path: Path | None = None,
    admitted_rememo_path: Path | None = None,
    authorisations_path: Path | None = None,
    store_path: Path | None = None,
    persist: bool = True,
) -> list[OpsFinding]:
    """Daily last-run review for the ingest slots. CLI is drill-down only.

    Safe heals stay on the existing lanes and are marked auto-fixable so
    ``apply_auto_fixes`` runs them. Anything outside those lanes is
    observe-only (``auto_fixable=false``) for human authorisation.
    """
    from value_investor.ingest_post_run_review import (
        DEFAULT_STORE_PATH,
        findings_for_review,
        review_ingest_last_runs,
        write_review_store,
    )

    report = review_ingest_last_runs(
        library_root=library_root or Path("docs/data/library"),
        policy=policy,
        policy_path=policy_path,
        health_log_path=health_log_path,
        tasks_path=tasks_path,
        weekday_rememo_path=weekday_rememo_path,
        admitted_rememo_path=admitted_rememo_path,
        authorisations_path=authorisations_path,
    )
    if persist:
        write_review_store(
            report,
            Path(store_path) if store_path is not None else DEFAULT_STORE_PATH,
        )
    return [
        OpsFinding(
            severity=str(row.get("severity") or "info"),
            category=str(row.get("category") or "ingest"),
            title=str(row.get("title") or "Ingest post-run review"),
            summary=str(row.get("summary") or ""),
            auto_fixable=bool(row.get("auto_fixable")),
        )
        for row in findings_for_review(report)
    ]


def check_catalogue_explorer(
    *,
    library_root: Path | None = None,
    state_path: Path | None = None,
) -> list[OpsFinding]:
    """Observe-only progress for the Trading 212 catalogue walk.

    Stream 1 and stream 2 write ``docs/data/library/catalogue_explorer.json``.
    This check reads it. An unreadable file is a warn and is left in place
    (``auto_fixable=false``). It does not fetch, ingest, add a screener, or open a task.
    """
    from value_investor import catalogue_explorer as explorer
    from value_investor.data_library import DEFAULT_LIBRARY_ROOT

    if state_path is not None:
        path = Path(state_path)
    else:
        root = Path(library_root) if library_root is not None else DEFAULT_LIBRARY_ROOT
        path = explorer.state_path(root)
    if path.exists():
        state, error = explorer.read_state_file(path)
        if error or state is None:
            return [
                OpsFinding(
                    severity="warn",
                    category="ingest",
                    title=explorer.EXPLORER_UNREADABLE_TITLE,
                    summary=(
                        f"{path.as_posix()} is unreadable ({error}). "
                        "Left in place. Replacing it with an empty cursor would drop "
                        "the walk. This check does not fetch."
                    ),
                    auto_fixable=False,
                )
            ]
    else:
        state = None
    home_listings = None
    cache_path = path.with_name("catalogue_home_listings.json")
    if cache_path.exists():
        from value_investor.catalogue_home_listing import load_home_listings

        home_listings = load_home_listings(cache_path.parent)
    ticker_case = explorer.ticker_case_map(path.parent)
    findings = [
        OpsFinding(
            severity="info",
            category="ingest",
            title=explorer.EXPLORER_TITLE,
            summary=explorer.finding_summary(
                state,
                home_listings=home_listings,
                ticker_case=ticker_case,
                library_root=path.parent,
            ),
            auto_fixable=False,
        )
    ]
    stall = explorer.home_rescreen_stall_summary(state, home_listings)
    if stall:
        findings.append(
            OpsFinding(
                severity="warn",
                category="ingest",
                title=explorer.HOME_RESCREEN_STALL_TITLE,
                summary=stall,
                auto_fixable=False,
            )
        )
    no_progress = explorer.handoff_no_progress_stall_summary(state, library_root=path.parent)
    if no_progress:
        findings.append(
            OpsFinding(
                severity="warn",
                category="ingest",
                title=explorer.HANDOFF_NO_PROGRESS_STALL_TITLE,
                summary=no_progress,
                auto_fixable=False,
            )
        )
    return findings


def check_decision_input_inventory(
    *,
    latest_path: Path = DEFAULT_LATEST_PATH,
    research_root: Path | None = None,
    memo_dir: Path | None = None,
    paper_fund_path: Path | None = None,
    store_path: Path | None = None,
    persist: bool = True,
) -> list[OpsFinding]:
    """Observe-only: warn when steady-state FTSE holdings ∪ buy-tier inputs gap.

    Refreshes ``docs/data/decision_input_inventory.json``. Distinct from
    flip→usable lag — this is P1 utilization on the held ∪ buy-tier book.
    Does not rememo or deepen ingest.
    """
    from value_investor.decision_input_inventory import (
        DEFAULT_MEMO_DIR,
        DEFAULT_RESEARCH_ROOT,
        DEFAULT_STORE_PATH,
        ops_finding_from_decision_input_inventory,
        run_decision_input_inventory,
    )

    path = Path(store_path) if store_path is not None else DEFAULT_STORE_PATH
    try:
        payload = run_decision_input_inventory(
            latest_path=Path(latest_path),
            research_root=Path(research_root)
            if research_root is not None
            else DEFAULT_RESEARCH_ROOT,
            memo_dir=Path(memo_dir) if memo_dir is not None else DEFAULT_MEMO_DIR,
            paper_fund_path=Path(paper_fund_path) if paper_fund_path is not None else None,
            store_path=path,
            persist=persist,
        )
    except (OSError, ValueError, TypeError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="ingest",
                title="Decision-input inventory observe failed",
                summary=str(exc),
            )
        ]
    finding = ops_finding_from_decision_input_inventory(payload)
    if not finding:
        return []
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "warn"),
            category=str(finding.get("category") or "ingest"),
            title=str(finding.get("title") or "FTSE decision-input utilization gap"),
            summary=str(finding.get("summary") or ""),
            auto_fixable=bool(finding.get("auto_fixable")),
        )
    ]


def check_complete_names(
    *,
    store_path: Path | None = None,
    persist: bool = True,
) -> list[OpsFinding]:
    """Data-pillar scoreboard: complete names, speed, quality, memo delivery.

    Joins stores refreshed by earlier checks, so it runs after the decision-input,
    gate and strategy-book checks. Observe-only here; the improvement loop that
    queues engineering runs in ``run_ops_monitor``'s apply pass.
    """
    from value_investor.complete_names import (
        DEFAULT_STORE_PATH,
        STORE_FAILED_TITLE,
        fetch_ingest_workflow_runs,
        ops_findings_from_complete_names,
        run_complete_names,
    )

    try:
        workflow_runs = fetch_ingest_workflow_runs()
    except Exception as exc:  # noqa: BLE001 - schedule is optional; names still score
        logger.warning("ingest workflow run history unavailable: %s", exc)
        workflow_runs = None
    try:
        payload = run_complete_names(
            store_path=Path(store_path) if store_path is not None else DEFAULT_STORE_PATH,
            workflow_runs=workflow_runs,
            persist=persist,
        )
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=STORE_FAILED_TITLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(row["severity"]),
            category=str(row["category"]),
            title=str(row["title"]),
            summary=str(row["summary"]),
            auto_fixable=False,
        )
        for row in ops_findings_from_complete_names(payload)
    ]


def check_complete_names_p1_ingest_pins(
    *,
    store_path: Path | None = None,
    pins_path: Path | None = None,
) -> list[OpsFinding]:
    from value_investor.complete_names import DEFAULT_STORE_PATH
    from value_investor.complete_names_p1_ingest_pins import DEFAULT_PINS_STORE_PATH
    from value_investor.complete_names_p1_ingest_pins import (
        check_complete_names_p1_ingest_pins as build_pins,
    )

    try:
        row = build_pins(
            store_path=Path(store_path) if store_path is not None else DEFAULT_STORE_PATH,
            pins_path=Path(pins_path) if pins_path is not None else DEFAULT_PINS_STORE_PATH,
        )
    except (OSError, ValueError, TypeError, KeyError) as exc:
        from value_investor.complete_names_p1_ingest_pins import FINDING_TITLE

        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=FINDING_TITLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(row["severity"]),
            category=str(row["category"]),
            title=str(row["title"]),
            summary=str(row["summary"]),
            auto_fixable=False,
        )
    ]


def check_complete_names_stalled_trace(
    *,
    complete_names_path: Path | None = None,
    store_path: Path | None = None,
    persist: bool = True,
) -> list[OpsFinding]:
    """Observe-only end-to-end trace of one stalled incomplete name per day."""
    from value_investor.complete_names import DEFAULT_STORE_PATH
    from value_investor.complete_names_stalled_trace import DEFAULT_STORE_PATH as TRACE_PATH
    from value_investor.complete_names_stalled_trace import (
        FINDING_TITLE,
        ops_finding_from_stalled_trace,
        run_stalled_name_trace,
    )

    try:
        result = run_stalled_name_trace(
            complete_names_path=(
                Path(complete_names_path) if complete_names_path is not None else DEFAULT_STORE_PATH
            ),
            store_path=Path(store_path) if store_path is not None else TRACE_PATH,
            persist=persist,
        )
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=FINDING_TITLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    if not result.get("ok"):
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=FINDING_TITLE,
                summary=str(result.get("reason") or "trace failed"),
                auto_fixable=False,
            )
        ]
    row = ops_finding_from_stalled_trace(result.get("payload") or {})
    if row is None:
        return []
    return [
        OpsFinding(
            severity=str(row["severity"]),
            category=str(row["category"]),
            title=str(row["title"]),
            summary=str(row["summary"]),
            auto_fixable=False,
        )
    ]


def check_library_decision_input_inventory(
    *,
    library_root: Path | None = None,
    market_status_path: Path | None = None,
    store_path: Path | None = None,
    persist: bool = True,
    as_of: datetime | None = None,
) -> list[OpsFinding]:
    """Observe-only F9-B binds for graduated library buy-tier names.

    Refreshes ``docs/data/library_decision_input_inventory.json`` and emits a
    summary finding. Does not rememo, ingest, or open an engineering task.
    """
    from value_investor.library_decision_input_inventory import (
        DEFAULT_LIBRARY_ROOT,
        DEFAULT_MARKET_STATUS_PATH,
        DEFAULT_STORE_PATH,
        FINDING_TITLE,
        STORE_FAILED_TITLE,
        ops_finding_from_library_decision_input_inventory,
        run_library_decision_input_inventory,
    )

    path = Path(store_path) if store_path is not None else DEFAULT_STORE_PATH
    try:
        payload = run_library_decision_input_inventory(
            library_root=Path(library_root) if library_root is not None else DEFAULT_LIBRARY_ROOT,
            market_status_path=(
                Path(market_status_path)
                if market_status_path is not None
                else DEFAULT_MARKET_STATUS_PATH
            ),
            store_path=path,
            persist=persist,
            as_of=as_of,
        )
    except (OSError, ValueError, TypeError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=STORE_FAILED_TITLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    finding = ops_finding_from_library_decision_input_inventory(payload)
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "info"),
            category=str(finding.get("category") or "research"),
            title=str(finding.get("title") or FINDING_TITLE),
            summary=str(finding.get("summary") or ""),
            auto_fixable=False,
        )
    ]


def check_catalogue_decision_input_inventory(
    *,
    library_root: Path | None = None,
    store_path: Path | None = None,
    persist: bool = True,
    as_of: datetime | None = None,
) -> list[OpsFinding]:
    """Observe-only F9-B binds for catalogue buy-tier names that are not set aside.

    Writes ``docs/data/catalogue_decision_input_inventory.json``. Does not add
    those names to the library inventory or to the strategy book.
    """
    from value_investor.catalogue_decision_input_inventory import (
        DEFAULT_LIBRARY_ROOT,
        DEFAULT_STORE_PATH,
        FINDING_TITLE,
        STORE_FAILED_TITLE,
        ops_finding_from_catalogue_decision_input_inventory,
        run_catalogue_decision_input_inventory,
    )

    path = Path(store_path) if store_path is not None else DEFAULT_STORE_PATH
    try:
        payload = run_catalogue_decision_input_inventory(
            library_root=Path(library_root) if library_root is not None else DEFAULT_LIBRARY_ROOT,
            store_path=path,
            persist=persist,
            as_of=as_of,
        )
    except (OSError, ValueError, TypeError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=STORE_FAILED_TITLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    finding = ops_finding_from_catalogue_decision_input_inventory(payload)
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "info"),
            category=str(finding.get("category") or "research"),
            title=str(finding.get("title") or FINDING_TITLE),
            summary=str(finding.get("summary") or ""),
            auto_fixable=False,
        )
    ]


def check_p1_first_run_pin(
    *,
    latest_path: Path = DEFAULT_LATEST_PATH,
    paper_fund_path: Path | None = None,
    paper_track_dir: Path | None = None,
    store_path: Path | None = None,
    persist: bool = True,
    now: datetime | None = None,
) -> list[OpsFinding]:
    """Observe-only: time-boxed first-run pin for the #953 P1 round-trip.

    Sunday: EPS-from-body on holdings ∪ buy-tier ``reports[]``.
    Monday: those fields frozen onto ``rebalance_log`` slim candidates.
    Auto-oks when a count lands. One warn per surface if still 0/n after the
    relevant run. Empty / pre-Sunday is not a warn. Does not rememo or change
    fills.
    """
    from value_investor.p1_first_run_pin import (
        DEFAULT_STORE_PATH,
        ops_findings_from_p1_first_run_pin,
        run_p1_first_run_pin,
    )

    path = Path(store_path) if store_path is not None else DEFAULT_STORE_PATH
    try:
        payload = run_p1_first_run_pin(
            latest_path=Path(latest_path),
            paper_fund_path=Path(paper_fund_path) if paper_fund_path is not None else None,
            paper_track_dir=Path(paper_track_dir) if paper_track_dir is not None else None,
            store_path=path,
            persist=persist,
            now=now,
        )
    except (OSError, ValueError, TypeError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title="P1 first-run observe pin failed",
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    findings: list[OpsFinding] = []
    for finding in ops_findings_from_p1_first_run_pin(payload):
        findings.append(
            OpsFinding(
                severity=str(finding.get("severity") or "warn"),
                category=str(finding.get("category") or "research"),
                title=str(finding.get("title") or "P1 first-run observe pin"),
                summary=str(finding.get("summary") or ""),
                auto_fixable=False,
            )
        )
    return findings


def check_shard_nav_fx_warp(
    *,
    store_path: Path | None = None,
    policy_path: Path | None = None,
    paper_root: Path | None = None,
    persist: bool = True,
) -> list[OpsFinding]:
    """Observe-only: warn when GBP-reporting shard books show day-0 FX NAV warp.

    Refreshes ``docs/data/shard_nav_fx_warp.json``. Does not rewrite mid-flight
    funds — points operators at the ``buy_tier_level_native`` capital epoch (N153).
    """
    from value_investor.shard_nav_fx_warp import (
        DEFAULT_PAPER_ROOT,
        DEFAULT_POLICY_PATH,
        DEFAULT_STORE_PATH,
        FINDING_TITLE,
        ops_finding_from_shard_nav_fx_warp,
        update_shard_nav_fx_warp,
    )

    path = Path(store_path) if store_path is not None else DEFAULT_STORE_PATH
    try:
        payload = update_shard_nav_fx_warp(
            store_path=path,
            policy_path=Path(policy_path) if policy_path is not None else DEFAULT_POLICY_PATH,
            paper_root=Path(paper_root) if paper_root is not None else DEFAULT_PAPER_ROOT,
            persist=persist,
        )
    except (OSError, ValueError, TypeError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="paper",
                title="Shard NAV FX warp observe failed",
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    finding = ops_finding_from_shard_nav_fx_warp(payload)
    if not finding:
        return []
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "warn"),
            category=str(finding.get("category") or "paper"),
            title=str(finding.get("title") or FINDING_TITLE),
            summary=str(finding.get("summary") or ""),
            auto_fixable=False,
        )
    ]


def check_combined_tagged_learning(
    *,
    store_path: Path | None = None,
    policy_path: Path | None = None,
    paper_root: Path | None = None,
    persist: bool = True,
) -> list[OpsFinding]:
    """Observe-only: combined vs per-market exit_shadow join tagged by market_id.

    Refreshes ``docs/data/combined_tagged_learning.json``. Does not merge books,
    apply knobs, or change live exit policy (N23). Zero closed N is not a warn.
    """
    from value_investor.combined_tagged_learning import (
        DEFAULT_PAPER_ROOT,
        DEFAULT_POLICY_PATH,
        DEFAULT_STORE_PATH,
        FINDING_TITLE,
        ops_finding_from_combined_tagged_learning,
        update_combined_tagged_learning,
    )

    path = Path(store_path) if store_path is not None else DEFAULT_STORE_PATH
    try:
        payload = update_combined_tagged_learning(
            store_path=path,
            policy_path=Path(policy_path) if policy_path is not None else DEFAULT_POLICY_PATH,
            paper_root=Path(paper_root) if paper_root is not None else DEFAULT_PAPER_ROOT,
            persist=persist,
        )
    except (OSError, ValueError, TypeError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="paper",
                title="Combined tagged learning observe failed",
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    finding = ops_finding_from_combined_tagged_learning(payload, store_present=True)
    if not finding:
        return []
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "warn"),
            category=str(finding.get("category") or "paper"),
            title=str(finding.get("title") or FINDING_TITLE),
            summary=str(finding.get("summary") or ""),
            auto_fixable=False,
        )
    ]


def check_track_statistics(
    *,
    paper_root: Path | None = None,
    store_path: Path | None = None,
    persist: bool = True,
    benchmark_fetcher: Any = None,
) -> list[OpsFinding]:
    """Observe-only L529: refresh track statistics; warn on unsupported verdict claims.

    Writes ``docs/data/track_statistics.json``, which decision-review reads as
    its apply gate (significance_gate_v1). Never applies knobs itself
    (``auto_fixable=False``).
    """
    from value_investor.track_statistics import (
        DEFAULT_PAPER_ROOT,
        DEFAULT_STORE_PATH,
        STORE_FAILED_TITLE,
        fetch_benchmark_closes,
        load_learning_tracks_review,
        ops_finding_from_track_statistics,
        refresh_track_statistics,
    )

    root = Path(paper_root) if paper_root is not None else DEFAULT_PAPER_ROOT
    if not root.exists():
        return []
    try:
        payload = refresh_track_statistics(
            root,
            store_path=Path(store_path) if store_path is not None else DEFAULT_STORE_PATH,
            benchmark_fetcher=benchmark_fetcher or fetch_benchmark_closes,
            persist=persist,
        )
    except (OSError, ValueError, TypeError, ZeroDivisionError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="paper",
                title=STORE_FAILED_TITLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    finding = ops_finding_from_track_statistics(payload, load_learning_tracks_review(root))
    if not finding:
        return []
    return [
        OpsFinding(
            severity=str(finding["severity"]),
            category=str(finding["category"]),
            title=str(finding["title"]),
            summary=str(finding["summary"]),
            auto_fixable=False,
        )
    ]


def check_decision_review_significance_gate(
    *,
    paper_root: Path | None = None,
    statistics_path: Path | None = None,
    now: datetime | None = None,
) -> list[OpsFinding]:
    """Warn when decision-review applies are blocked by an unusable statistics store.

    A gate closed on evidence (noise, thin history) is the policy working and is
    not a finding. A gate closed because ``track_statistics.json`` is missing,
    stale or on another benchmark silently stops all learning, so warn when the
    store is still unusable now, i.e. the next paper-auto pass would be starved
    too (``auto_fixable=False``).
    """
    from value_investor.decision_review import (
        DEFAULT_TRACK_STATISTICS_PATH,
        GATE_CLOSED_BY_STATISTICS,
        GATE_STARVED_TITLE,
        significance_gate,
    )
    from value_investor.track_statistics import DEFAULT_PAPER_ROOT

    root = Path(paper_root) if paper_root is not None else DEFAULT_PAPER_ROOT
    review_path = root / "learning_tracks_review.json"
    try:
        review = json.loads(review_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    reviews = review.get("reviews") if isinstance(review, dict) else None
    if not isinstance(reviews, dict):
        return []
    stats_path = (
        Path(statistics_path) if statistics_path is not None else DEFAULT_TRACK_STATISTICS_PATH
    )
    starved: dict[str, str] = {}
    for track_id, row in sorted(reviews.items()):
        gate = (row or {}).get("significance_gate") or {}
        if gate.get("closed_by") != GATE_CLOSED_BY_STATISTICS:
            continue
        current = significance_gate(
            str(track_id),
            statistics_path=stats_path,
            benchmark_ticker=review.get("benchmark_ticker"),
            now=now,
        )
        if current.get("closed_by") == GATE_CLOSED_BY_STATISTICS:
            starved[str(track_id)] = str(current.get("reason") or "")
    if not starved:
        return []
    reasons = sorted(set(starved.values()))
    return [
        OpsFinding(
            severity="warn",
            category="paper",
            title=GATE_STARVED_TITLE,
            summary=(
                f"{len(starved)} track(s) ({', '.join(sorted(starved))}) cannot apply knob "
                f"changes: {'; '.join(reasons)}. Refresh {stats_path} via ops-monitor "
                "check_track_statistics. See docs/ops/decision-review.md"
                "#significance-gate-significance_gate_v1."
            ),
            auto_fixable=False,
        )
    ]


def check_total_return_view(
    *,
    paper_root: Path | None = None,
    store_path: Path | None = None,
    persist: bool = True,
    history_fetcher: Any = None,
) -> list[OpsFinding]:
    """Observe-only L528/L532/L533: total-return view next to price-only excess.

    Writes ``docs/data/total_return_view.json``. Never changes books, knobs or
    published adoption metrics (``auto_fixable=False``).
    """
    from value_investor.total_return_view import (
        DEFAULT_PAPER_ROOT,
        DEFAULT_STORE_PATH,
        STORE_FAILED_TITLE,
        fetch_ticker_history,
        ops_finding_from_total_return_view,
        refresh_total_return_view,
    )

    root = Path(paper_root) if paper_root is not None else DEFAULT_PAPER_ROOT
    if not root.exists():
        return []
    try:
        payload = refresh_total_return_view(
            root,
            store_path=Path(store_path) if store_path is not None else DEFAULT_STORE_PATH,
            history_fetcher=history_fetcher or fetch_ticker_history,
            persist=persist,
        )
    except (OSError, ValueError, TypeError, KeyError, ZeroDivisionError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="paper",
                title=STORE_FAILED_TITLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    finding = ops_finding_from_total_return_view(payload)
    if not finding:
        return []
    return [
        OpsFinding(
            severity=str(finding["severity"]),
            category=str(finding["category"]),
            title=str(finding["title"]),
            summary=str(finding["summary"]),
            auto_fixable=False,
        )
    ]


def check_n200_tech_timing_observe(
    *,
    output_dir: Path | None = None,
    store_path: Path | None = None,
    persist: bool = True,
) -> list[OpsFinding]:
    """Observe-only N200: sealed raw_buy_tier ±14d entry/exit brackets.

    Writes ``docs/data/n200_tech_timing_observe.json`` (+ registration).
    Never changes books or knobs (``auto_fixable=False``).
    See docs/ops/n200-tech-timing-observe.md.
    """
    from value_investor.n200_tech_timing_observe import (
        DEFAULT_OUTPUT_DIR,
        DEFAULT_STORE_PATH,
        STORE_FAILED_TITLE,
        ops_findings_from_n200_observe,
        refresh_n200_tech_timing_observe,
    )

    data_dir = Path(output_dir) if output_dir is not None else DEFAULT_OUTPUT_DIR
    try:
        payload = refresh_n200_tech_timing_observe(
            output_dir=data_dir,
            store_path=Path(store_path) if store_path is not None else DEFAULT_STORE_PATH,
            persist=persist,
        )
    except (OSError, ValueError, TypeError, KeyError, ZeroDivisionError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=STORE_FAILED_TITLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "info"),
            category=str(finding.get("category") or "research"),
            title=str(finding.get("title") or "N200 tech-timing observe"),
            summary=str(finding.get("summary") or ""),
            auto_fixable=bool(finding.get("auto_fixable")),
        )
        for finding in ops_findings_from_n200_observe(payload)
    ]


def check_n201_value_mom_observe(
    *,
    output_dir: Path | None = None,
    store_path: Path | None = None,
    persist: bool = True,
) -> list[OpsFinding]:
    """Observe-only N201: sealed plain-EY + 12–1 mom + financial_health.

    Writes ``docs/data/n201_value_mom_observe.json`` (+ registration).
    Never changes books or knobs (``auto_fixable=False``).
    See docs/ops/n201-value-mom-observe.md.
    """
    from value_investor.n201_value_mom_observe import (
        DEFAULT_OUTPUT_DIR,
        DEFAULT_STORE_PATH,
        STORE_FAILED_TITLE,
        ops_findings_from_n201_observe,
        refresh_n201_value_mom_observe,
    )

    data_dir = Path(output_dir) if output_dir is not None else DEFAULT_OUTPUT_DIR
    try:
        payload = refresh_n201_value_mom_observe(
            output_dir=data_dir,
            store_path=Path(store_path) if store_path is not None else DEFAULT_STORE_PATH,
            persist=persist,
        )
    except (OSError, ValueError, TypeError, KeyError, ZeroDivisionError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=STORE_FAILED_TITLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "info"),
            category=str(finding.get("category") or "research"),
            title=str(finding.get("title") or "N201 value-mom observe"),
            summary=str(finding.get("summary") or ""),
            auto_fixable=bool(finding.get("auto_fixable")),
        )
        for finding in ops_findings_from_n201_observe(payload)
    ]


def check_n210_ai_judgment_observe(
    *,
    output_dir: Path | None = None,
    store_path: Path | None = None,
    persist: bool = True,
) -> list[OpsFinding]:
    """Observe-only N210: B3 fixed-stake AI/filter judgment episode walker.

    Writes ``docs/data/n210_ai_judgment_observe.json`` (+ registration).
    Progressive fixed-stake entries on AI/filter clear; fair-cost episode %.
    Never changes books or knobs (``auto_fixable=False``).
    See docs/ops/n210-ai-judgment-observe.md.
    """
    from value_investor.n210_ai_judgment_observe import (
        DEFAULT_OUTPUT_DIR,
        DEFAULT_STORE_PATH,
        STORE_FAILED_TITLE,
        ops_findings_from_n210_observe,
        refresh_n210_ai_judgment_observe,
    )

    data_dir = Path(output_dir) if output_dir is not None else DEFAULT_OUTPUT_DIR
    try:
        payload = refresh_n210_ai_judgment_observe(
            output_dir=data_dir,
            store_path=Path(store_path) if store_path is not None else DEFAULT_STORE_PATH,
            persist=persist,
        )
    except (OSError, ValueError, TypeError, KeyError, ZeroDivisionError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=STORE_FAILED_TITLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "info"),
            category=str(finding.get("category") or "research"),
            title=str(finding.get("title") or "N210 AI-judgment observe"),
            summary=str(finding.get("summary") or ""),
            auto_fixable=bool(finding.get("auto_fixable")),
        )
        for finding in ops_findings_from_n210_observe(payload)
    ]


def check_n215_technical_veto_observe(
    *,
    output_dir: Path | None = None,
    store_path: Path | None = None,
    persist: bool = True,
) -> list[OpsFinding]:
    """Observe-only N215: soft-band technical veto risk scores on sealed buys.

    Writes ``docs/data/n215_technical_veto_observe.json`` (+ registration).
    Scores frozen feature→band recipe on N200/N210 closed episodes with charts
    ≤ buy_ts. Never changes books or knobs (``auto_fixable=False``).
    See docs/ops/n215-technical-veto-observe.md.
    """
    from value_investor.n215_technical_veto_observe import (
        DEFAULT_OUTPUT_DIR,
        DEFAULT_STORE_PATH,
        STORE_FAILED_TITLE,
        ops_findings_from_n215_observe,
        refresh_n215_technical_veto_observe,
    )

    data_dir = Path(output_dir) if output_dir is not None else DEFAULT_OUTPUT_DIR
    try:
        payload = refresh_n215_technical_veto_observe(
            output_dir=data_dir,
            store_path=Path(store_path) if store_path is not None else DEFAULT_STORE_PATH,
            persist=persist,
        )
    except (OSError, ValueError, TypeError, KeyError, ZeroDivisionError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=STORE_FAILED_TITLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "info"),
            category=str(finding.get("category") or "research"),
            title=str(finding.get("title") or "N215 soft-band technical veto observe"),
            summary=str(finding.get("summary") or ""),
            auto_fixable=bool(finding.get("auto_fixable")),
        )
        for finding in ops_findings_from_n215_observe(payload)
    ]


def check_n215_reentry_observe(
    *,
    output_dir: Path | None = None,
    store_path: Path | None = None,
    persist: bool = True,
) -> list[OpsFinding]:
    """Observe-only N215: WARN+ soft-band × R1 breakout-wait reentry replay.

    Writes ``docs/data/n215_reentry_observe.json`` (+ registration).
    Walks forward from sealed buy_ts with point-in-time clear signals.
    Never changes books or knobs (``auto_fixable=False``).
    See docs/ops/n215-reentry-observe.md.
    """
    from value_investor.n215_reentry_observe import (
        DEFAULT_OUTPUT_DIR,
        DEFAULT_STORE_PATH,
        STORE_FAILED_TITLE,
        ops_findings_from_n215_reentry,
        refresh_n215_reentry_observe,
    )

    data_dir = Path(output_dir) if output_dir is not None else DEFAULT_OUTPUT_DIR
    try:
        payload = refresh_n215_reentry_observe(
            output_dir=data_dir,
            store_path=Path(store_path) if store_path is not None else DEFAULT_STORE_PATH,
            persist=persist,
        )
    except (OSError, ValueError, TypeError, KeyError, ZeroDivisionError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=STORE_FAILED_TITLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "info"),
            category=str(finding.get("category") or "research"),
            title=str(finding.get("title") or "N215 reentry observe"),
            summary=str(finding.get("summary") or ""),
            auto_fixable=bool(finding.get("auto_fixable")),
        )
        for finding in ops_findings_from_n215_reentry(payload)
    ]


def check_operating_decline_gate(
    *,
    output_dir: Path | None = None,
    store_path: Path | None = None,
    persist: bool = True,
    as_of: str | None = None,
) -> list[OpsFinding]:
    """Observe-only operating-decline gate (N250): clear / declining / insufficient_data.

    Writes ``docs/data/operating_decline_gate.json`` from committed annual statements,
    interim quarterly series, filing-interim extracts, half-year filing bodies,
    screen-row flags and filings headlines. The same step refreshes
    ``filing_interim_financials.json`` from those bodies before scoring, so a newly
    ingested half-year results file is picked up without a separate command. No
    network. Never changes books, knobs or signals (``auto_fixable=False``). See
    docs/ops/operating-decline-gate.md.
    """
    from value_investor.gate_store_history import DECLINE_KIND, history_findings
    from value_investor.operating_decline_gate import (
        DEFAULT_LATEST_PATH,
        DEFAULT_LIBRARY_ROOT,
        DEFAULT_RESEARCH_ROOT,
        DEFAULT_STORE_PATH,
        STORE_FAILED_TITLE,
        ops_findings_from_operating_decline_gate,
        refresh_operating_decline_gate,
    )

    root = Path(output_dir) if output_dir is not None else None
    store = Path(store_path) if store_path is not None else DEFAULT_STORE_PATH
    try:
        payload = refresh_operating_decline_gate(
            latest_path=root / DEFAULT_LATEST_PATH.name if root else DEFAULT_LATEST_PATH,
            research_root=root / DEFAULT_RESEARCH_ROOT.name if root else DEFAULT_RESEARCH_ROOT,
            library_root=root / DEFAULT_LIBRARY_ROOT.name if root else DEFAULT_LIBRARY_ROOT,
            store_path=store,
            persist=persist,
            as_of=as_of,
        )
    except (OSError, ValueError, TypeError, KeyError, ZeroDivisionError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=STORE_FAILED_TITLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "info"),
            category=str(finding.get("category") or "research"),
            title=str(finding.get("title") or "Operating-decline gate"),
            summary=str(finding.get("summary") or ""),
            auto_fixable=bool(finding.get("auto_fixable")),
        )
        for finding in [
            *ops_findings_from_operating_decline_gate(payload),
            *(history_findings(store, DECLINE_KIND) if persist else []),
        ]
    ]


def check_annual_income_decline_gaps(*, data_dir: Path | None = None) -> list[OpsFinding]:
    """Observe P1 decline gaps whose annual revenue YoY is still not evaluable after merge."""
    from value_investor.research.annual_income_statement_merge import (
        OPS_FAILED_TITLE,
        ops_findings_from_annual_income_gaps,
        summarize_annual_income_decline_gaps,
    )

    root = Path(data_dir) if data_dir is not None else Path("docs/data")
    try:
        summary = summarize_annual_income_decline_gaps(data_dir=root)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=OPS_FAILED_TITLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding["severity"]),
            category=str(finding["category"]),
            title=str(finding["title"]),
            summary=str(finding["summary"]),
            auto_fixable=bool(finding.get("auto_fixable")),
        )
        for finding in ops_findings_from_annual_income_gaps(summary)
    ]


def check_library_sector_earnings_growth_gaps(*, data_dir: Path | None = None) -> list[OpsFinding]:
    """Observe P1 sector_verdict gaps whose screen row still lacks earnings_growth."""
    from value_investor.research.library_earnings_growth_backfill import (
        OPS_FAILED_TITLE,
        ops_findings_from_sector_earnings_gaps,
        summarize_sector_earnings_growth_gaps,
    )

    root = Path(data_dir) if data_dir is not None else Path("docs/data")
    try:
        summary = summarize_sector_earnings_growth_gaps(data_dir=root)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=OPS_FAILED_TITLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding["severity"]),
            category=str(finding["category"]),
            title=str(finding["title"]),
            summary=str(finding["summary"]),
            auto_fixable=bool(finding.get("auto_fixable")),
        )
        for finding in ops_findings_from_sector_earnings_gaps(summary)
    ]


def check_vendor_per_share_rows(*, data_dir: Path | None = None) -> list[OpsFinding]:
    """Observe-only: vendor rows carried forward and gate fields missing on new years.

    Reads committed ``financials_annual.json`` files (FTSE research and library). Info:
    latest-year per-share row sources and carried-forward rows by section / label.
    Warn when a newly reported latest year has no per-share rows, and (separate title)
    when a holding / buy-tier name's newly reported latest year lacks a gate-read field
    from every source. No network, no ingest or rememo (``auto_fixable=False``). See
    docs/ops/vendor-row-carry-forward.md.
    """
    from value_investor.research.xbrl_annual_eps import p1_targets
    from value_investor.vendor_row_carry_forward import (
        OPS_STORE_FAILED_TITLE,
        ops_findings_from_vendor_rows,
        research_financials_paths,
        summarize_gate_fields,
        summarize_vendor_rows,
    )

    root = Path(data_dir) if data_dir is not None else Path("docs/data")
    try:
        summary = summarize_vendor_rows(research_financials_paths(root))
        gate_summary = summarize_gate_fields(p1_targets(data_dir=root, esef_only=False))
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=OPS_STORE_FAILED_TITLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(**finding) for finding in ops_findings_from_vendor_rows(summary, gate_summary)
    ]


def check_sector_headwind_gate(
    *,
    latest_path: Path | None = None,
    charts_dir: Path | None = None,
    decline_store: Path | None = None,
    store_path: Path | None = None,
    market_status_path: Path | None = None,
    library_root: Path | None = None,
    label_history_path: Path | None = None,
    persist: bool = True,
) -> list[OpsFinding]:
    """Refresh the observe-only, point-in-time sector headwind gate."""
    from value_investor.gate_store_history import SECTOR_KIND, history_findings
    from value_investor.sector_headwind_gate import (
        DEFAULT_CHARTS_DIR,
        DEFAULT_DECLINE_STORE,
        DEFAULT_LABEL_HISTORY,
        DEFAULT_LATEST_PATH,
        DEFAULT_LIBRARY_ROOT,
        DEFAULT_MARKET_STATUS,
        DEFAULT_STORE_PATH,
        STORE_FAILED_TITLE,
        ops_findings_from_sector_headwind_gate,
        refresh_sector_headwind_gate,
    )

    store = Path(store_path) if store_path is not None else DEFAULT_STORE_PATH
    label_root = Path(library_root) if library_root is not None else DEFAULT_LIBRARY_ROOT
    if persist and (label_root / "catalogue_explorer.json").is_file():
        # A modest Yahoo batch, cached once per name. The gate then scores
        # those labels. A fetch failure leaves the name insufficient_data.
        try:
            from value_investor.catalogue_profiles import refresh_catalogue_sector_labels

            refresh_catalogue_sector_labels(label_root)
        except Exception:  # noqa: BLE001 — the gate still scores; a miss stays insufficient_data
            pass
    try:
        payload = refresh_sector_headwind_gate(
            latest_path=Path(latest_path) if latest_path is not None else DEFAULT_LATEST_PATH,
            charts_dir=Path(charts_dir) if charts_dir is not None else DEFAULT_CHARTS_DIR,
            decline_store=(
                Path(decline_store) if decline_store is not None else DEFAULT_DECLINE_STORE
            ),
            store_path=store,
            market_status_path=(
                Path(market_status_path)
                if market_status_path is not None
                else DEFAULT_MARKET_STATUS
            ),
            library_root=Path(library_root) if library_root is not None else DEFAULT_LIBRARY_ROOT,
            label_history_path=(
                Path(label_history_path)
                if label_history_path is not None
                else DEFAULT_LABEL_HISTORY
            ),
            persist=persist,
        )
    except (OSError, ValueError, TypeError, KeyError, ZeroDivisionError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=STORE_FAILED_TITLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "info"),
            category=str(finding.get("category") or "research"),
            title=str(finding.get("title") or "Sector headwind gate"),
            summary=str(finding.get("summary") or ""),
            auto_fixable=bool(finding.get("auto_fixable")),
        )
        for finding in [
            *ops_findings_from_sector_headwind_gate(payload),
            *(history_findings(store, SECTOR_KIND) if persist else []),
        ]
    ]


def check_strategy_book_memo_job(
    *,
    repo_root: Path | None = None,
    now: datetime | None = None,
    persist: bool = True,
) -> list[OpsFinding]:
    """Strategy-book memo job after the decline and sector gates.

    The job writes a memo only for the signed exception: a name that already
    passes parts 1–3 and the other three F9-B binds, when the memo is missing
    or older than 21 days, and a launched episode at review index 63, 126, or
    189 whose memo is older than 21 days. Findings stay ``auto_fixable=False``.
    They do not rememo the FTSE holdings∪buy-tier memo_recent gap, thin memos
    without filing bodies, or N138, and they do not ingest or change a fill.
    Spend follows the registration seal's ``spend_enabled`` (on since
    2026-11-10; ``forward_live`` is separate). See
    docs/ops/strategy-book-memo-job.md.
    """
    from value_investor.strategy_book_memo_job import (
        TITLE_FAILED,
        findings_from_memo_job,
        run_strategy_book_memo_job,
    )

    moment = now or datetime.now(UTC)
    try:
        summary = run_strategy_book_memo_job(
            repo_root=repo_root,
            now=moment,
            persist=persist,
        )
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=TITLE_FAILED,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    findings = findings_from_memo_job(summary, now=moment)
    from value_investor.strategy_book_memo_use import apply_strategy_book_memo_use

    use = apply_strategy_book_memo_use(repo_root=repo_root, persist=persist)
    spend = _strategy_book_memo_spend(
        summary,
        repo_root=repo_root,
        now=moment,
        memo_rows=use["rows"],
        use_note=use.get("note"),
    )
    if spend is not None:
        findings.append(spend)
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "info"),
            category=str(finding.get("category") or "research"),
            title=str(finding.get("title") or TITLE_FAILED),
            summary=str(finding.get("summary") or ""),
            auto_fixable=False,
        )
        for finding in findings
    ]


def check_memo_model_comparison(
    *,
    repo_root: Path | None = None,
    now: datetime | None = None,
) -> list[OpsFinding]:
    """Observe-only memo model comparisons: generation, blind owner review, decision.

    Reads ``docs/data/memo_model_comparison/``, the shadow-pair comparison
    ``docs/data/memo_model_comparison_shadow/``, and the grok-4.7 comparison
    ``docs/data/memo_model_comparison_grok47/`` (all written by
    ``memo-model-comparison.yml``); never writes them and never calls a model.
    See docs/ops/memo-model-comparison.md.
    """
    from value_investor import memo_grok47_comparison, memo_shadow_comparison
    from value_investor.memo_model_comparison import TITLE_FAILED, findings

    root = Path(repo_root) if repo_root is not None else Path()
    try:
        rows = findings(root, now)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        rows = [{"severity": "warn", "title": TITLE_FAILED, "summary": str(exc)}]
    try:
        rows += memo_shadow_comparison.findings(root, now)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        title = memo_shadow_comparison.TITLE_PREFIX + "memo model comparison failed"
        rows.append({"severity": "warn", "title": title, "summary": str(exc)})
    try:
        rows += memo_grok47_comparison.findings(root, now)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        title = memo_grok47_comparison.TITLE_PREFIX + "memo model comparison failed"
        rows.append({"severity": "warn", "title": title, "summary": str(exc)})
    return [
        OpsFinding(
            severity=str(row["severity"]),
            category="research",
            title=str(row["title"]),
            summary=str(row["summary"]),
            auto_fixable=False,
        )
        for row in rows
    ]


def _strategy_book_memo_spend(
    summary: dict[str, Any],
    *,
    repo_root: Path | None,
    now: datetime,
    memo_rows: list[Any] | None = None,
    use_note: str | None = None,
) -> dict[str, Any] | None:
    from value_investor.agent_model_policy import weekly_ops_budget_status
    from value_investor.strategy_book_memo_job import ESTIMATED_MEMO_USD
    from value_investor.strategy_book_memo_spend import memo_spend_finding
    from value_investor.strategy_book_rules import registration_record
    from value_investor.strategy_book_signals import repo_paths

    paths = repo_paths(Path(repo_root) if repo_root is not None else Path())
    try:
        weekly_ops = weekly_ops_budget_status(estimated_memo_usd=ESTIMATED_MEMO_USD)
    except (OSError, ValueError, TypeError, KeyError):
        weekly_ops = None
    return memo_spend_finding(
        summary,
        registration_record(paths.registration),
        weekly_ops=weekly_ops,
        now=now,
        memo_rows=memo_rows,
        use_note=use_note,
    )


def check_strategy_book_observe(
    *,
    repo_root: Path | None = None,
    now: datetime | None = None,
) -> list[OpsFinding]:
    """Read the forward status. Does not walk, download, or write a score.

    Most titles stay ``auto_fixable=False``. **Strategy book closes stale** is
    the exception: ops-monitor dispatches a prices-only close refresh, which
    does not walk the book, rememo, or ingest. See docs/ops/strategy-book-observe.md.
    """
    from value_investor.strategy_book_forward import TITLE_FAILED, findings_from_state

    moment = now or datetime.now(UTC)
    try:
        rows = findings_from_state(repo_root=repo_root, now=moment)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=TITLE_FAILED,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "info"),
            category=str(finding.get("category") or "research"),
            title=str(finding.get("title") or TITLE_FAILED),
            summary=str(finding.get("summary") or ""),
            auto_fixable=bool(finding.get("auto_fixable")),
        )
        for finding in rows
    ]


def check_strategy_book_memo_free_shadow(
    *,
    repo_root: Path | None = None,
    now: datetime | None = None,
) -> list[OpsFinding]:
    """Read the memo-free shadow store. Does not walk or write the book.

    Observe-only (``auto_fixable=False``). Info when the store is fresh.
    Warns only when it is missing, stale or unreadable. See
    docs/ops/strategy-book-memo-free-shadow.md.
    """
    from value_investor.strategy_book_memo_free_shadow import (
        TITLE_UNREADABLE,
        check_findings,
    )

    moment = now or datetime.now(UTC)
    try:
        rows = check_findings(repo_root=repo_root, now=moment)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=TITLE_UNREADABLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "info"),
            category=str(finding.get("category") or "research"),
            title=str(finding.get("title") or TITLE_UNREADABLE),
            summary=str(finding.get("summary") or ""),
            auto_fixable=False,
        )
        for finding in rows
    ]


def check_strategy_book_regime_wait_shadow(
    *,
    repo_root: Path | None = None,
    now: datetime | None = None,
) -> list[OpsFinding]:
    """Read the regime-wait shadow store. Does not walk or write the book.

    Observe-only (``auto_fixable=False``). See docs/ops/strategy-book-regime-wait-shadow.md.
    """
    from value_investor.strategy_book_regime_wait_shadow import (
        TITLE_UNREADABLE,
        check_findings,
    )

    moment = now or datetime.now(UTC)
    try:
        rows = check_findings(repo_root=repo_root, now=moment)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=TITLE_UNREADABLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "info"),
            category=str(finding.get("category") or "research"),
            title=str(finding.get("title") or TITLE_UNREADABLE),
            summary=str(finding.get("summary") or ""),
            auto_fixable=False,
        )
        for finding in rows
    ]


def check_strategy_book_memo_ranking_shadow(
    *,
    repo_root: Path | None = None,
    now: datetime | None = None,
) -> list[OpsFinding]:
    """Read the memo-led ranking shadow. Does not walk, spend, or write the book.

    Observe-only (``auto_fixable=False``). Info when the store is fresh,
    including the cost proposal and the P1 cite rank. Warns only when the
    store is missing, stale, or unreadable. See
    docs/ops/strategy-book-observe.md.
    """
    from value_investor.strategy_book_memo_ranking_shadow import (
        TITLE_UNREADABLE,
        check_findings,
    )

    moment = now or datetime.now(UTC)
    try:
        rows = check_findings(repo_root=repo_root, now=moment)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=TITLE_UNREADABLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "info"),
            category=str(finding.get("category") or "research"),
            title=str(finding.get("title") or TITLE_UNREADABLE),
            summary=str(finding.get("summary") or ""),
            auto_fixable=False,
            lane=finding.get("lane"),
        )
        for finding in rows
    ]


def check_memo_cited_sources(*, repo_root: Path | None = None) -> list[OpsFinding]:
    """Warn when strategy-book memo evidence cites sources not reproducible from git (N289)."""
    from value_investor.memo_cited_sources import TITLE_GAPS, TITLE_OK, check_findings

    try:
        rows = check_findings(repo_root=repo_root)
    except (OSError, ValueError, TypeError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=TITLE_GAPS,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "info"),
            category=str(finding.get("category") or "research"),
            title=str(finding.get("title") or TITLE_OK),
            summary=str(finding.get("summary") or ""),
            auto_fixable=False,
        )
        for finding in rows
    ]


def check_strategy_book_slot_ranking_bench(
    *,
    repo_root: Path | None = None,
    now: datetime | None = None,
) -> list[OpsFinding]:
    """Read the slot-ranking bench instrument store. Does not walk or change fills.

    Observe-only (``auto_fixable=False``). See docs/ops/strategy-book-slot-ranking-bench.md.
    """
    from value_investor.strategy_book_slot_ranking_bench import (
        TITLE_UNREADABLE,
        check_findings,
    )

    moment = now or datetime.now(UTC)
    try:
        rows = check_findings(repo_root=repo_root, now=moment)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=TITLE_UNREADABLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "info"),
            category=str(finding.get("category") or "research"),
            title=str(finding.get("title") or TITLE_UNREADABLE),
            summary=str(finding.get("summary") or ""),
            auto_fixable=False,
        )
        for finding in rows
    ]


def check_strategy_book_memo_calls(
    *,
    repo_root: Path | None = None,
    now: datetime | None = None,
    persist: bool = True,
) -> list[OpsFinding]:
    """Refresh Call63 versus matched-excess boards. Does not walk, spend, or write the book.

    Writes ``docs/data/strategy_book_memo_calls.json`` and appends the ledger.
    Observe-only (``auto_fixable=False``). ``influences_live`` stays false.
    See docs/ops/strategy-book-memo-calls.md.
    """
    from value_investor.strategy_book_memo_calls import TITLE_FAILED, findings_for_store

    root = Path(repo_root) if repo_root is not None else Path()
    moment = now or datetime.now(UTC)
    try:
        rows = findings_for_store(root, now=moment, persist=persist)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=TITLE_FAILED,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "info"),
            category=str(finding.get("category") or "research"),
            title=str(finding.get("title") or TITLE_FAILED),
            summary=str(finding.get("summary") or ""),
            auto_fixable=False,
        )
        for finding in rows
    ]


def check_strategy_book_leading_board(
    *,
    repo_root: Path | None = None,
    now: datetime | None = None,
    persist: bool = True,
) -> list[OpsFinding]:
    """Refresh the weekly leading board. Does not walk, spend, or edit the book.

    Writes ``docs/data/strategy_book_leading_board.json`` from the observe store,
    memo Call63 store, demo ledger, and committed charts. Observe-only
    (``auto_fixable=False``). Every block is ``leading_only`` and must not feed
    promotion or gates. Info finding rolls into the weekly ops digest.
    See docs/ops/ops-monitor.md.
    """
    from value_investor.strategy_book_leading_board import TITLE_FAILED, findings_for_store

    root = Path(repo_root) if repo_root is not None else Path()
    moment = now or datetime.now(UTC)
    try:
        rows = findings_for_store(root, now=moment, persist=persist)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=TITLE_FAILED,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "info"),
            category=str(finding.get("category") or "research"),
            title=str(finding.get("title") or TITLE_FAILED),
            summary=str(finding.get("summary") or ""),
            auto_fixable=False,
        )
        for finding in rows
    ]


def check_strategy_book_cash_limited_ftl_siblings(
    *,
    repo_root: Path | None = None,
    now: datetime | None = None,
    persist: bool = True,
) -> list[OpsFinding]:
    """Refresh the cash-limited FTL sibling pair (observe-only).

      Writes ``docs/data/strategy_book_cash_limited_ftl_siblings.json`` and claims
    sibling slots on first run. ``auto_fixable=False``. See
      docs/ops/strategy-book-cash-limited-ftl-siblings.md.
    """
    from value_investor.strategy_book_cash_limited_ftl_siblings import (
        TITLE_FAILED,
        findings_for_store,
    )

    root = Path(repo_root) if repo_root is not None else Path()
    moment = now or datetime.now(UTC)
    try:
        rows = findings_for_store(root, now=moment, persist=persist)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=TITLE_FAILED,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "info"),
            category=str(finding.get("category") or "research"),
            title=str(finding.get("title") or TITLE_FAILED),
            summary=str(finding.get("summary") or ""),
            auto_fixable=False,
        )
        for finding in rows
    ]


def check_strategy_book_idle_cash_tracker_twin(
    *,
    repo_root: Path | None = None,
    now: datetime | None = None,
    persist: bool = True,
) -> list[OpsFinding]:
    """Refresh the idle-cash market-tracker twin (observe-only, L733).

    Writes ``docs/data/strategy_book_idle_cash_tracker_twin.json``.
    ``auto_fixable=False``. See docs/ops/strategy-book-idle-cash-tracker-twin.md.
    """
    from value_investor.strategy_book_idle_cash_tracker_twin import (
        TITLE_FAILED,
        findings_for_store,
    )

    root = Path(repo_root) if repo_root is not None else Path()
    moment = now or datetime.now(UTC)
    try:
        rows = findings_for_store(root, now=moment, persist=persist)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=TITLE_FAILED,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "info"),
            category=str(finding.get("category") or "research"),
            title=str(finding.get("title") or TITLE_FAILED),
            summary=str(finding.get("summary") or ""),
            auto_fixable=False,
        )
        for finding in rows
    ]


def check_strategy_book_candidate_counterfactual_ledger(
    *,
    repo_root: Path | None = None,
    now: datetime | None = None,
    persist: bool = True,
) -> list[OpsFinding]:
    """Refresh the candidate counterfactual ledger. Does not walk or edit the book.

    Writes ``docs/data/strategy_book_candidate_counterfactual_ledger.json`` and
    appends first-seen ledger rows. Observe-only (``auto_fixable=False``).
    ``influences_live`` stays false. See
    docs/ops/strategy-book-candidate-counterfactual-ledger.md.
    """
    from value_investor.strategy_book_candidate_counterfactual_ledger import (
        TITLE_FAILED,
        findings_for_store,
    )

    root = Path(repo_root) if repo_root is not None else Path()
    moment = now or datetime.now(UTC)
    try:
        rows = findings_for_store(root, now=moment, persist=persist)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=TITLE_FAILED,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "info"),
            category=str(finding.get("category") or "research"),
            title=str(finding.get("title") or TITLE_FAILED),
            summary=str(finding.get("summary") or ""),
            auto_fixable=False,
        )
        for finding in rows
    ]


def check_strategy_book_memo_model_shadow(
    *,
    repo_root: Path | None = None,
    now: datetime | None = None,
) -> list[OpsFinding]:
    """Read the outcome-scored memo model shadow. Does not write or call a model.

    Observe-only (``auto_fixable=False``). Info when the store is fresh.
    Warns when it is missing, stale, or unreadable, and when the comparison
    decision evidence is missing. See docs/ops/strategy-book-memo-model-shadow.md.
    """
    from value_investor.strategy_book_memo_model_shadow import (
        TITLE_UNREADABLE,
        check_findings,
    )

    moment = now or datetime.now(UTC)
    try:
        rows = check_findings(repo_root=repo_root, now=moment)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=TITLE_UNREADABLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "info"),
            category=str(finding.get("category") or "research"),
            title=str(finding.get("title") or TITLE_UNREADABLE),
            summary=str(finding.get("summary") or ""),
            auto_fixable=False,
        )
        for finding in rows
    ]


def check_strategy_book_demo_mirror(
    *,
    repo_root: Path | None = None,
) -> list[OpsFinding]:
    """Read the demo-mirror ledger. Does not place orders or call Trading 212.

    Observe-only (``auto_fixable=False``). The forward and near-close jobs own placement.
    See docs/ops/strategy-book-demo-mirror.md.
    """
    from value_investor.strategy_book_demo_mirror import (
        TITLE_MISMATCH,
        findings_from_ledger,
        load_ledger,
    )

    root = Path(repo_root) if repo_root is not None else Path()
    try:
        ledger = load_ledger(root)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=TITLE_MISMATCH,
                summary=f"Demo ledger unreadable: {exc}",
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "info"),
            category=str(finding.get("category") or "research"),
            title=str(finding.get("title") or TITLE_MISMATCH),
            summary=str(finding.get("summary") or ""),
            auto_fixable=False,
        )
        for finding in findings_from_ledger(ledger)
    ]


def check_strategy_book_fx_rates(
    *,
    repo_root: Path | None = None,
    now: datetime | None = None,
) -> list[OpsFinding]:
    """Read the observe-only CHF/SEK/HKD/SGD closes. Does not fetch or score.

    ``auto_fixable=False``. ``influences_live`` stays false. The forward job
    writes the store. See docs/ops/strategy-book-proof.md.
    """
    from value_investor.strategy_book_fx_rates import findings_for_store

    root = Path(repo_root) if repo_root is not None else Path()
    moment = now or datetime.now(UTC)
    try:
        rows = findings_for_store(root, now=moment)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title="Strategy book FX rates unreadable",
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "info"),
            category=str(finding.get("category") or "research"),
            title=str(finding.get("title") or "Strategy book FX rates refreshed"),
            summary=str(finding.get("summary") or ""),
            auto_fixable=False,
        )
        for finding in rows
    ]


def check_strategy_book_proof(
    *,
    repo_root: Path | None = None,
    now: datetime | None = None,
) -> list[OpsFinding]:
    """Read the step 3.2 proof board. Does not rescore or edit the book.

    Observe-only (``auto_fixable=False``). The forward job writes the store.
    See docs/ops/strategy-book-proof.md. Meeting every bar only lets the owner
    consider step 5.5; it opens nothing.
    """
    from value_investor.strategy_book_proof import findings_for_store

    root = Path(repo_root) if repo_root is not None else Path()
    moment = now or datetime.now(UTC)
    try:
        rows = findings_for_store(root, now=moment)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title="Strategy book proof board unreadable",
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "info"),
            category=str(finding.get("category") or "research"),
            title=str(finding.get("title") or "Strategy book proof board"),
            summary=str(finding.get("summary") or ""),
            auto_fixable=False,
        )
        for finding in rows
    ]


def check_strategy_book_post_exit_counterfactual(
    *,
    repo_root: Path | None = None,
    now: datetime | None = None,
    persist: bool = True,
) -> list[OpsFinding]:
    """Refresh the post-exit counterfactual. Does not walk or change the book.

    Writes ``docs/data/strategy_book_post_exit_counterfactual.json`` from the
    observe store and committed charts. Observe-only (``auto_fixable=False``).
    ``influences_live`` stays false. A frozen row is not rewritten. No
    position is reopened. See docs/ops/strategy-book-post-exit-counterfactual.md.
    """
    from value_investor.strategy_book_post_exit_counterfactual import (
        TITLE_FAILED,
        findings_for_store,
    )

    root = Path(repo_root) if repo_root is not None else Path()
    moment = now or datetime.now(UTC)
    try:
        rows = findings_for_store(root, now=moment, persist=persist)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=TITLE_FAILED,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "info"),
            category=str(finding.get("category") or "research"),
            title=str(finding.get("title") or TITLE_FAILED),
            summary=str(finding.get("summary") or ""),
            auto_fixable=False,
        )
        for finding in rows
    ]


def check_strategy_book_fair_value(
    *,
    repo_root: Path | None = None,
    now: datetime | None = None,
) -> list[OpsFinding]:
    """Read the step 4.1 fair-value store. Does not recompute or edit the book.

    Observe-only (``auto_fixable=False``). The forward job writes the store.
    See docs/ops/strategy-book-fair-value.md. Info while the file is readable
    and ``generated_at`` is within 5 days. Warns when it is missing, unreadable,
    or older than 5 days.
    """
    from value_investor.strategy_book_fair_value import findings_for_store

    root = Path(repo_root) if repo_root is not None else Path()
    moment = now or datetime.now(UTC)
    try:
        rows = findings_for_store(root, now=moment)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title="Strategy book fair value unreadable",
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "info"),
            category=str(finding.get("category") or "research"),
            title=str(finding.get("title") or "Strategy book fair value"),
            summary=str(finding.get("summary") or ""),
            auto_fixable=False,
        )
        for finding in rows
    ]


def check_eodhd_coverage(
    *,
    repo_root: Path | None = None,
) -> list[OpsFinding]:
    """Read the step 3.3 EODHD coverage report. Does not call the API.

    Observe-only (``auto_fixable=False``). Owner workflow writes the store.
    See docs/ops/eodhd-coverage-check.md.
    """
    from value_investor.eodhd_coverage_check import (
        DEFAULT_STORE_PATH,
        STORE_FAILED_TITLE,
        load_report,
        ops_findings_from_eodhd_coverage,
    )

    root = Path(repo_root) if repo_root is not None else Path()
    path = root / DEFAULT_STORE_PATH
    if not path.is_file():
        return []
    try:
        payload = load_report(path)
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=STORE_FAILED_TITLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "info"),
            category=str(finding.get("category") or "research"),
            title=str(finding.get("title") or "EODHD coverage check"),
            summary=str(finding.get("summary") or ""),
            auto_fixable=False,
        )
        for finding in ops_findings_from_eodhd_coverage(payload, path=path)
    ]


def check_strategy_book_uk_replay(
    *,
    repo_root: Path | None = None,
) -> list[OpsFinding]:
    """Observe-only UK/Europe strategy-book replay. Does not call EODHD.

    No finding when ``docs/data/strategy_book_uk_replay.json`` is absent. Info
    names the phase and verdict when the file reads. Warn when it does not, or
    when a change marker asks for development to be recomputed and the store has
    not logged that amendment. ``auto_fixable=False``. See
    docs/ops/strategy-book-uk-replay-runbook.md.
    """
    from value_investor.strategy_book_uk_replay import REPO_ROOT, TITLE_FAILED, findings

    try:
        rows = findings(Path(repo_root) if repo_root is not None else REPO_ROOT)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        rows = [{"severity": "warn", "title": TITLE_FAILED, "summary": str(exc)}]
    return [
        OpsFinding(
            severity=str(row["severity"]),
            category="backtest",
            title=str(row["title"]),
            summary=str(row["summary"]),
            auto_fixable=False,
        )
        for row in rows
    ]


def check_ch_failed_name_statements(
    *,
    repo_root: Path | None = None,
) -> list[OpsFinding]:
    """Read the Companies House failed-name statement store. Does not call the API.

    Observe-only (``auto_fixable=False``). The store is a one-off research artifact.
    See docs/ops/ch-failed-name-statements.md.
    """
    from value_investor.ch_failed_name_statements import (
        DEFAULT_STORE_PATH,
        STORE_FAILED_TITLE,
        load_store,
        ops_findings_from_ch_failed_name_statements,
    )

    root = Path(repo_root) if repo_root is not None else Path()
    path = root / DEFAULT_STORE_PATH
    if not path.is_file():
        return []
    try:
        payload = load_store(path)
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=STORE_FAILED_TITLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "info"),
            category=str(finding.get("category") or "research"),
            title=str(finding.get("title") or "Companies House statements for failed UK names"),
            summary=str(finding.get("summary") or ""),
            auto_fixable=False,
        )
        for finding in ops_findings_from_ch_failed_name_statements(payload)
    ]


def check_strategy_book_reviews(
    *,
    repo_root: Path | None = None,
    data_dir: Path | None = None,
    now: datetime | None = None,
    persist: bool = True,
) -> list[OpsFinding]:
    """Refresh strategy-book close reviews. Does not walk or change the book.

    Writes ``docs/data/strategy_book_review_queue.json`` and one post-sale
    note per closed primary episode in
    ``docs/data/strategy_book_post_sale_notes.json``. Observe-only
    (``auto_fixable=False``). No model spend. A missing input leaves the
    learning point null. See docs/ops/strategy-book-reviews.md.
    """
    from value_investor.strategy_book_reviews import (
        STORE_FAILED_TITLE,
        ops_findings_from_strategy_book_reviews,
        refresh_strategy_book_reviews,
    )

    if data_dir is not None:
        root = Path(data_dir)
    elif repo_root is not None:
        root = Path(repo_root) / "docs" / "data"
    else:
        root = Path("docs/data")
    moment = now or datetime.now(UTC)
    try:
        payload = refresh_strategy_book_reviews(
            data_dir=root,
            now=moment,
            persist=persist,
        )
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=STORE_FAILED_TITLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "info"),
            category=str(finding.get("category") or "research"),
            title=str(finding.get("title") or STORE_FAILED_TITLE),
            summary=str(finding.get("summary") or ""),
            auto_fixable=False,
        )
        for finding in ops_findings_from_strategy_book_reviews(payload)
    ]


def check_strategy_book_sequential_bounds(
    *,
    repo_root: Path | None = None,
    now: datetime | None = None,
    persist: bool = True,
) -> list[OpsFinding]:
    """Refresh sequential promotion/futility bounds for bench and comparison columns."""
    from value_investor.strategy_book_sequential_bounds import (
        TITLE_FAILED,
        ops_findings_from_strategy_book_sequential_bounds,
        refresh_strategy_book_sequential_bounds,
    )

    root = Path(repo_root or Path("."))
    moment = now or datetime.now(UTC)
    try:
        payload = refresh_strategy_book_sequential_bounds(
            repo_root=root,
            now=moment,
            persist=persist,
        )
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=TITLE_FAILED,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "info"),
            category=str(finding.get("category") or "research"),
            title=str(finding.get("title") or TITLE_FAILED),
            summary=str(finding.get("summary") or ""),
            auto_fixable=False,
        )
        for finding in ops_findings_from_strategy_book_sequential_bounds(payload)
    ]


def check_strategy_book_review_pack(
    *,
    repo_root: Path | None = None,
    now: datetime | None = None,
    persist: bool = True,
) -> list[OpsFinding]:
    """Refresh the strategy-book version-review pack. Observe-only."""
    from value_investor.strategy_book_review_pack import (
        STORE_FAILED_TITLE,
        ops_findings_from_strategy_book_review_pack,
        refresh_strategy_book_review_pack,
    )

    root = Path(repo_root or Path("."))
    moment = now or datetime.now(UTC)
    try:
        payload = refresh_strategy_book_review_pack(
            repo_root=root,
            now=moment,
            persist=persist,
        )
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=STORE_FAILED_TITLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "info"),
            category=str(finding.get("category") or "research"),
            title=str(finding.get("title") or STORE_FAILED_TITLE),
            summary=str(finding.get("summary") or ""),
            auto_fixable=False,
        )
        for finding in ops_findings_from_strategy_book_review_pack(payload)
    ]


def check_n206_plain_ey_observe(
    *,
    output_dir: Path | None = None,
    store_path: Path | None = None,
    persist: bool = True,
) -> list[OpsFinding]:
    """Observe-only N206: patient plain EY top-30% + financial_health.

    Writes ``docs/data/n206_plain_ey_observe.json`` (+ registration).
    Existing screen panels only — no filing ingest sprint, no momentum fetch.
    Never changes books or knobs (``auto_fixable=False``).
    See docs/ops/n206-plain-ey-observe.md.
    """
    from value_investor.n206_plain_ey_observe import (
        DEFAULT_OUTPUT_DIR,
        DEFAULT_STORE_PATH,
        STORE_FAILED_TITLE,
        ops_findings_from_n206_observe,
        refresh_n206_plain_ey_observe,
    )

    data_dir = Path(output_dir) if output_dir is not None else DEFAULT_OUTPUT_DIR
    try:
        payload = refresh_n206_plain_ey_observe(
            output_dir=data_dir,
            store_path=Path(store_path) if store_path is not None else DEFAULT_STORE_PATH,
            persist=persist,
        )
    except (OSError, ValueError, TypeError, KeyError, ZeroDivisionError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=STORE_FAILED_TITLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "info"),
            category=str(finding.get("category") or "research"),
            title=str(finding.get("title") or "N206 plain-EY observe"),
            summary=str(finding.get("summary") or ""),
            auto_fixable=bool(finding.get("auto_fixable")),
        )
        for finding in ops_findings_from_n206_observe(payload)
    ]


def check_post_sell_cue_digest(
    *,
    data_dir: Path | None = None,
    paper_root: Path | None = None,
    store_path: Path | None = None,
    persist: bool = True,
) -> list[OpsFinding]:
    """Observe-only package M: post-sell cue digest + selection skeleton (N205 feed).

    Writes ``docs/data/post_sell_cue_digest.json``. Never changes books or knobs
    (``auto_fixable=False``). See docs/ops/post-sell-cue-digest.md.
    """
    from value_investor.post_sell_cue_digest import (
        DEFAULT_DATA_DIR,
        DEFAULT_PAPER_ROOT,
        DEFAULT_STORE_PATH,
        STORE_FAILED_TITLE,
        ops_findings_from_digest,
        refresh_post_sell_cue_digest,
    )

    try:
        payload = refresh_post_sell_cue_digest(
            data_dir=Path(data_dir) if data_dir is not None else DEFAULT_DATA_DIR,
            paper_root=Path(paper_root) if paper_root is not None else DEFAULT_PAPER_ROOT,
            store_path=Path(store_path) if store_path is not None else DEFAULT_STORE_PATH,
            persist=persist,
        )
    except (OSError, ValueError, TypeError, KeyError, ZeroDivisionError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=STORE_FAILED_TITLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "info"),
            category=str(finding.get("category") or "research"),
            title=str(finding.get("title") or "Post-sell cue digest (observe)"),
            summary=str(finding.get("summary") or ""),
            auto_fixable=bool(finding.get("auto_fixable")),
        )
        for finding in ops_findings_from_digest(payload)
    ]


def check_post_sale_review_queue(
    *,
    data_dir: Path | None = None,
    store_path: Path | None = None,
    persist: bool = True,
) -> list[OpsFinding]:
    """Observe-only Package M: sealed+control post-sale review queue (L622/L623).

    Writes ``docs/data/post_sale_review_queue.json``. Accept/Comment labels live
    in ``post_sale_review_labels.json`` (dashboard bridge). Never changes books
    or knobs (``auto_fixable=False``). See docs/ops/post-sale-review-queue.md.
    """
    from value_investor.post_sale_review import (
        DEFAULT_DATA_DIR,
        DEFAULT_STORE_PATH,
        STORE_FAILED_TITLE,
        ops_findings_from_queue,
        refresh_post_sale_review_queue,
    )

    try:
        payload = refresh_post_sale_review_queue(
            data_dir=Path(data_dir) if data_dir is not None else DEFAULT_DATA_DIR,
            store_path=Path(store_path) if store_path is not None else DEFAULT_STORE_PATH,
            persist=persist,
        )
    except (OSError, ValueError, TypeError, KeyError, ZeroDivisionError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=STORE_FAILED_TITLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "info"),
            category=str(finding.get("category") or "research"),
            title=str(finding.get("title") or "Post-sale review queue (observe)"),
            summary=str(finding.get("summary") or ""),
            auto_fixable=bool(finding.get("auto_fixable")),
        )
        for finding in ops_findings_from_queue(payload)
    ]


def check_entry_blind_review_queue(
    *,
    data_dir: Path | None = None,
    store_path: Path | None = None,
    persist: bool = True,
) -> list[OpsFinding]:
    """Observe-only Package M: entry_blind lab/interesting buy critique (v0).

    Writes ``docs/data/entry_blind_review_queue.json``. Accept/Comment labels live
    in ``entry_blind_review_labels.json`` (dashboard bridge). PIT clip only —
    no post-fill path / realized %. Also binds L650 ``entry_news_polarity`` and
    persists ``entry_news_polarity.json`` on refresh. Never changes books or knobs
    (``auto_fixable=False``). See docs/ops/entry-blind-review.md.
    """
    from value_investor.entry_blind_review import (
        DEFAULT_DATA_DIR,
        DEFAULT_STORE_PATH,
        STORE_FAILED_TITLE,
        ops_findings_from_entry_blind_queue,
        refresh_entry_blind_review_queue,
    )

    try:
        payload = refresh_entry_blind_review_queue(
            data_dir=Path(data_dir) if data_dir is not None else DEFAULT_DATA_DIR,
            store_path=Path(store_path) if store_path is not None else DEFAULT_STORE_PATH,
            persist=persist,
        )
    except (OSError, ValueError, TypeError, KeyError, ZeroDivisionError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=STORE_FAILED_TITLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "info"),
            category=str(finding.get("category") or "research"),
            title=str(finding.get("title") or "Entry-blind review queue (observe)"),
            summary=str(finding.get("summary") or ""),
            auto_fixable=bool(finding.get("auto_fixable")),
        )
        for finding in ops_findings_from_entry_blind_queue(payload)
    ]


def check_entry_news_polarity(
    *,
    data_dir: Path | None = None,
) -> list[OpsFinding]:
    """L650 observe-only: buy-day PIT news polarity coverage on entry_blind.

    Reads ``docs/data/entry_news_polarity.json`` written by entry_blind refresh.
    Fail-closed info finding if missing. Never auto_fixable / never live veto.
    See docs/ops/entry-news-polarity.md.
    """
    from value_investor.entry_news_polarity import (
        DEFAULT_DATA_DIR,
        STORE_FILENAME,
        ops_findings_from_entry_news_polarity,
    )
    from value_investor.storage import read_json

    root = Path(data_dir) if data_dir is not None else DEFAULT_DATA_DIR
    path = root / STORE_FILENAME
    payload: dict | None
    try:
        raw = read_json(path)
        payload = raw if isinstance(raw, dict) else None
    except (OSError, FileNotFoundError, ValueError, TypeError):
        payload = None
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "info"),
            category=str(finding.get("category") or "research"),
            title=str(finding.get("title") or "Entry news polarity (observe)"),
            summary=str(finding.get("summary") or ""),
            auto_fixable=bool(finding.get("auto_fixable")),
        )
        for finding in ops_findings_from_entry_news_polarity(payload)
    ]


def check_parallel_timing_lenses(
    *,
    data_dir: Path | None = None,
    store_path: Path | None = None,
    persist: bool = True,
) -> list[OpsFinding]:
    """L652 observe-only: parallel timing lenses on shared MFT/entry_blind candidates.

    Writes ``docs/data/parallel_timing_lenses.json``. Fixed-stake v0; concurrence
    companion only (N241 not_now); never Package L / sealed zoo / live influence.
    See docs/ops/parallel-timing-lenses.md.
    """
    from value_investor.parallel_timing_lenses import (
        DEFAULT_DATA_DIR,
        DEFAULT_STORE_PATH,
        FINDING_TITLE,
        ops_findings_from_parallel_timing_lenses,
        refresh_parallel_timing_lenses,
    )

    root = Path(data_dir) if data_dir is not None else DEFAULT_DATA_DIR
    try:
        payload = refresh_parallel_timing_lenses(
            data_dir=root,
            store_path=Path(store_path) if store_path is not None else DEFAULT_STORE_PATH,
            persist=persist,
        )
    except (OSError, ValueError, TypeError, KeyError, ZeroDivisionError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=FINDING_TITLE,
                summary=f"Parallel timing lenses refresh failed: {exc}",
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "info"),
            category=str(finding.get("category") or "research"),
            title=str(finding.get("title") or FINDING_TITLE),
            summary=str(finding.get("summary") or ""),
            auto_fixable=bool(finding.get("auto_fixable")),
        )
        for finding in ops_findings_from_parallel_timing_lenses(payload, data_dir=root)
    ]


def check_lab_learning_progress(
    *,
    data_dir: Path | None = None,
) -> list[OpsFinding]:
    """Weekly lab learning strip rollup (MFT + L652 companions) — observe-only.

    Joins existing ``cue_consumer_mft_observe.json`` + ``parallel_timing_lenses.json``
    into the observe-utilization ``lab_learning_progress`` card. Does not refresh
    those stores (MFT / L652 checks own that). ``auto_fixable=False``; never
    Package L / N241. See docs/ops/ops-monitor.md (Observe utilization).
    """
    from value_investor.observe_utilization import (
        LAB_LEARNING_PROGRESS_FINDING_TITLE,
        build_lab_learning_progress_finding,
    )

    root = Path(data_dir) if data_dir is not None else Path("docs/data")
    try:
        finding = build_lab_learning_progress_finding(
            cue_consumer_mft_path=root / "cue_consumer_mft_observe.json",
            parallel_timing_lenses_path=root / "parallel_timing_lenses.json",
        )
    except (OSError, ValueError, TypeError, KeyError, ZeroDivisionError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=LAB_LEARNING_PROGRESS_FINDING_TITLE,
                summary=f"Lab learning progress rollup failed: {exc}",
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "info"),
            category=str(finding.get("category") or "research"),
            title=str(finding.get("title") or LAB_LEARNING_PROGRESS_FINDING_TITLE),
            summary=str(finding.get("summary") or ""),
            auto_fixable=bool(finding.get("auto_fixable")),
        )
    ]


def check_entry_revisit_review_queue(
    *,
    data_dir: Path | None = None,
    store_path: Path | None = None,
    persist: bool = True,
) -> list[OpsFinding]:
    """Observe-only Package M: entry_revisit at fixed buy+28d after entry_blind.

    Writes ``docs/data/entry_revisit_review_queue.json``. Labels in
    ``entry_revisit_review_labels.json``. Requires prior entry_blind
    Accept/Comment and buy_day+28d. Never rewrites blind labels; never knobs
    (``auto_fixable=False``). See docs/ops/entry-blind-review.md.
    """
    from value_investor.entry_revisit_review import (
        DEFAULT_DATA_DIR,
        DEFAULT_STORE_PATH,
        STORE_FAILED_TITLE,
        ops_findings_from_entry_revisit_queue,
        refresh_entry_revisit_review_queue,
    )

    try:
        payload = refresh_entry_revisit_review_queue(
            data_dir=Path(data_dir) if data_dir is not None else DEFAULT_DATA_DIR,
            store_path=Path(store_path) if store_path is not None else DEFAULT_STORE_PATH,
            persist=persist,
        )
    except (OSError, ValueError, TypeError, KeyError, ZeroDivisionError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=STORE_FAILED_TITLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "info"),
            category=str(finding.get("category") or "research"),
            title=str(finding.get("title") or "Entry-revisit review queue (observe)"),
            summary=str(finding.get("summary") or ""),
            auto_fixable=bool(finding.get("auto_fixable")),
        )
        for finding in ops_findings_from_entry_revisit_queue(payload)
    ]


def check_cue_consumer_mft(
    *,
    output_dir: Path | None = None,
    store_path: Path | None = None,
    persist: bool = True,
) -> list[OpsFinding]:
    """Observe-only Package M: cue-consumer mid-flight-tune lab (super book).

    Writes ``docs/data/cue_consumer_mft_observe.json`` (+ registration + start
    gate). When Q8B/calendar eligible, runs the lab paper episode walker
    (fixed-stake fills on the lab book only — no sealed spawn). Declared
    incomparable; ``influences_live=false``. Never changes live books or knobs
    (``auto_fixable=False``). See docs/ops/cue-consumer-mft.md.
    """
    from value_investor.cue_consumer_mft import (
        DEFAULT_OUTPUT_DIR,
        DEFAULT_STORE_PATH,
        STORE_FAILED_TITLE,
        ops_findings_from_cue_consumer_mft,
        refresh_cue_consumer_mft,
    )

    data_dir = Path(output_dir) if output_dir is not None else DEFAULT_OUTPUT_DIR
    try:
        payload = refresh_cue_consumer_mft(
            output_dir=data_dir,
            store_path=Path(store_path) if store_path is not None else DEFAULT_STORE_PATH,
            persist=persist,
        )
    except (OSError, ValueError, TypeError, KeyError, ZeroDivisionError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=STORE_FAILED_TITLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "info"),
            category=str(finding.get("category") or "research"),
            title=str(finding.get("title") or "Cue-consumer MFT lab"),
            summary=str(finding.get("summary") or ""),
            auto_fixable=bool(finding.get("auto_fixable")),
        )
        for finding in ops_findings_from_cue_consumer_mft(payload, data_dir=data_dir)
    ]


def check_hold_period_counterfactual(
    *,
    paper_root: Path | None = None,
    store_path: Path | None = None,
    persist: bool = True,
    history_fetcher: Any = None,
) -> list[OpsFinding]:
    """Observe-only L531: replay logged passes with longer exit buffers.

    Writes ``docs/data/hold_period_counterfactual.json``. Never changes books or
    knobs (``auto_fixable=False``).
    """
    from value_investor.hold_period_counterfactual import (
        DEFAULT_PAPER_ROOT,
        DEFAULT_STORE_PATH,
        STORE_FAILED_TITLE,
        fetch_ticker_history,
        ops_finding_from_hold_period_counterfactual,
        refresh_hold_period_counterfactual,
    )

    root = Path(paper_root) if paper_root is not None else DEFAULT_PAPER_ROOT
    if not root.exists():
        return []
    try:
        payload = refresh_hold_period_counterfactual(
            root,
            store_path=Path(store_path) if store_path is not None else DEFAULT_STORE_PATH,
            history_fetcher=history_fetcher or fetch_ticker_history,
            persist=persist,
        )
    except (OSError, ValueError, TypeError, KeyError, ZeroDivisionError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="paper",
                title=STORE_FAILED_TITLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    finding = ops_finding_from_hold_period_counterfactual(payload)
    if not finding:
        return []
    return [
        OpsFinding(
            severity=str(finding["severity"]),
            category=str(finding["category"]),
            title=str(finding["title"]),
            summary=str(finding["summary"]),
            auto_fixable=False,
        )
    ]


def check_two_lot_replay(
    *,
    paper_root: Path | None = None,
    store_path: Path | None = None,
    history_fetcher: Any = None,
    persist: bool = True,
) -> list[OpsFinding]:
    """Observe-only two-lot retention replay on the wide buy-tier book.

    Writes ``docs/data/two_lot_replay.json``. Never changes books or knobs
    (``auto_fixable=False``).
    """
    from value_investor.total_return_view import fetch_ticker_history
    from value_investor.two_lot_replay import (
        DEFAULT_PAPER_ROOT,
        DEFAULT_STORE_PATH,
        STORE_FAILED_TITLE,
        ops_finding_from_core_sell,
        ops_finding_from_two_lot_replay,
        refresh_two_lot_replay,
    )
    from value_investor.two_lot_tactical_timing import ops_finding_from_tactical_timing

    root = Path(paper_root) if paper_root is not None else DEFAULT_PAPER_ROOT
    if not root.exists():
        return []
    try:
        payload = refresh_two_lot_replay(
            root,
            store_path=Path(store_path) if store_path is not None else DEFAULT_STORE_PATH,
            history_fetcher=history_fetcher or fetch_ticker_history,
            persist=persist,
        )
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        ZeroDivisionError,
        json.JSONDecodeError,
    ) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="paper",
                title=STORE_FAILED_TITLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    findings: list[OpsFinding] = []
    for finding in (
        ops_finding_from_two_lot_replay(payload),
        ops_finding_from_core_sell(payload),
        ops_finding_from_tactical_timing(payload),
    ):
        if not finding:
            continue
        findings.append(
            OpsFinding(
                severity=str(finding["severity"]),
                category=str(finding["category"]),
                title=str(finding["title"]),
                summary=str(finding["summary"]),
                auto_fixable=False,
            )
        )
    return findings


def check_t212_catalogue_freshness(
    *,
    library_root: Path | None = None,
    now: datetime | None = None,
) -> list[OpsFinding]:
    """Warn when the committed T212 instrument catalogue is older than 14 days (L665).

    Age over 14 days with meta present is auto-fixable: ops-monitor dispatches
    ``t212-catalogue-refresh.yml`` (read-only metadata). Missing meta stays
    observe-only — a human adds the API secrets. No orders, rememo, or sprint.
    """
    from value_investor.t212_coverage import (
        DEFAULT_LIBRARY_ROOT,
        assess_t212_catalogue_freshness,
        ops_findings_from_t212_catalogue_freshness,
    )

    root = Path(library_root) if library_root is not None else DEFAULT_LIBRARY_ROOT
    if not root.exists():
        return []
    assessment = assess_t212_catalogue_freshness(root, now=now)
    return [
        OpsFinding(
            severity=str(finding["severity"]),
            category=str(finding["category"]),
            title=str(finding["title"]),
            summary=str(finding["summary"]),
            auto_fixable=bool(finding.get("auto_fixable")),
        )
        for finding in ops_findings_from_t212_catalogue_freshness(assessment)
    ]


def check_chart_high_low_coverage(*, chart_dir: Path | None = None) -> list[OpsFinding]:
    """Observe-only: how many charts store highs/lows for channel columns (N254)."""
    from value_investor.channel_diagnostics import (
        DEFAULT_CHARTS_DIR,
        chart_high_low_coverage,
        ops_findings_from_chart_high_low_coverage,
    )

    root = Path(chart_dir) if chart_dir is not None else Path(DEFAULT_CHARTS_DIR)
    if not root.exists():
        return []
    return [
        OpsFinding(
            severity=str(finding["severity"]),
            category=str(finding["category"]),
            title=str(finding["title"]),
            summary=str(finding["summary"]),
            auto_fixable=False,
        )
        for finding in ops_findings_from_chart_high_low_coverage(chart_high_low_coverage(root))
    ]


def check_sec_companyfacts_coverage(
    *,
    library_root: Path | None = None,
    store_path: Path | None = None,
    persist: bool = True,
) -> list[OpsFinding]:
    """Observe-only L544: SEC companyfacts coverage and Yahoo FCF-basis divergence.

    Writes ``docs/data/sec_companyfacts_coverage.json``. Never changes scoring,
    overlays or memos (``auto_fixable=False``).
    """
    from value_investor.sec_companyfacts_coverage import (
        DEFAULT_LIBRARY_ROOT,
        DEFAULT_STORE_PATH,
        STORE_FAILED_TITLE,
        ops_findings_from_sec_companyfacts_coverage,
        refresh_sec_companyfacts_coverage,
    )

    root = Path(library_root) if library_root is not None else DEFAULT_LIBRARY_ROOT
    if not root.exists():
        return []
    try:
        payload = refresh_sec_companyfacts_coverage(
            root,
            store_path=Path(store_path) if store_path is not None else DEFAULT_STORE_PATH,
            persist=persist,
        )
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=STORE_FAILED_TITLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding["severity"]),
            category=str(finding["category"]),
            title=str(finding["title"]),
            summary=str(finding["summary"]),
            auto_fixable=False,
        )
        for finding in ops_findings_from_sec_companyfacts_coverage(payload)
    ]


def check_source_allowlist_reachability(
    *,
    library_root: Path | None = None,
    store_path: Path | None = None,
    now: datetime | None = None,
) -> list[OpsFinding]:
    """Daily body-level probe for hunter IR allowlist URLs (replaces live_network CI).

    Warn-only listing of unreachable hosts/tickers; ``auto_fixable=True`` when a
    known canonical swap or a validated alternate host is ready. See
    ``docs/ops/source-allowlist-reachability.md``.
    """
    from value_investor.source_allowlist_reachability import (
        check_source_allowlist_reachability as _check,
    )

    rows, _report = _check(library_root=library_root, store_path=store_path, now=now)
    return [
        OpsFinding(
            severity=str(row["severity"]),
            category=str(row["category"]),
            title=str(row["title"]),
            summary=str(row["summary"]),
            auto_fixable=bool(row.get("auto_fixable")),
            lane=row.get("lane"),
        )
        for row in rows
    ]


def check_source_host_health(
    *,
    data_dir: Path | None = None,
    registry_path: Path | None = None,
    fetch_status: Any = None,
    now: datetime | None = None,
) -> list[OpsFinding]:
    """Observe-only: hosts that refuse cloud fetches host-wide (HTTP 401/403/451).

    Probes each suspect or blocked host in ``docs/data/source_host_health.json``
    (root plus one allowlisted URL), confirms or clears it, writes the registry,
    and warns with the blocked hosts, affected tickers, whether any is a holding or
    buy-tier name, the alternative source, and days blocked. No ingest or rememo
    (``auto_fixable=False``). See docs/ops/source-host-health.md.
    """
    from value_investor.research import source_host_health as shh
    from value_investor.research.filings import load_ir_url_allowlist

    root = Path(data_dir) if data_dir is not None else Path("docs/data")
    try:
        allowlist = load_ir_url_allowlist()
        registry = shh.probe_registry(
            allowlist=allowlist,
            fetch_status=fetch_status or shh.probe_status,
            now=now,
            path=registry_path,
        )
        rows = shh.ops_findings(
            registry, allowlist=allowlist, tiers=shh.investment_tiers(root), now=now
        )
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="ingest",
                title=shh.TITLE_FAILED,
                summary=str(exc)[:500],
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(row["severity"]),
            category=str(row["category"]),
            title=str(row["title"]),
            summary=str(row["summary"]),
            auto_fixable=False,
        )
        for row in rows
    ]


def check_annual_eps_sources(*, data_dir: Path | None = None) -> list[OpsFinding]:
    """Observe-only: latest-year annual EPS source on FTSE + ESEF holdings and buy tier.

    Info: latest-year EPS by source (vendor, vendor carry-forward, XBRL tagged or
    derived) and rows filled from XBRL / carried forward. Warn: a holding or
    buy-tier name whose latest fiscal year has EPS from no source. Reads committed
    ``financials_annual.json`` files; no network, no ingest or rememo
    (``auto_fixable=False``). See docs/ops/xbrl-annual-eps.md.
    """
    from value_investor.research.xbrl_annual_eps import (
        OPS_FAILED_TITLE,
        ops_findings_from_eps_coverage,
        p1_targets,
        summarize_eps_coverage,
    )

    root = Path(data_dir) if data_dir is not None else Path("docs/data")
    try:
        summary = summarize_eps_coverage(p1_targets(data_dir=root))
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=OPS_FAILED_TITLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    if not summary.get("names"):
        return []
    return [
        OpsFinding(
            severity=str(finding["severity"]),
            category=str(finding["category"]),
            title=str(finding["title"]),
            summary=str(finding["summary"]),
            auto_fixable=False,
        )
        for finding in ops_findings_from_eps_coverage(summary)
    ]


def check_sec_filing_aligned_twin(
    *,
    library_root: Path | None = None,
    store_path: Path | None = None,
    persist: bool = True,
) -> list[OpsFinding]:
    """Observe-only L546: SEC companyfacts as US filing_aligned inside reconcile_fcf.

    Writes ``docs/data/sec_filing_aligned_twin.json``. Twin epoch feeds SEC OCF −
    PP&E into the filing_aligned slot and compares policy outcomes vs Yahoo.
    ``influences_live=false`` — never changes live scoring, overlays or books
    (``auto_fixable=False``).
    """
    from value_investor.sec_filing_aligned_twin import (
        DEFAULT_LIBRARY_ROOT,
        DEFAULT_STORE_PATH,
        STORE_FAILED_TITLE,
        ops_findings_from_fill_only_twin,
        ops_findings_from_sec_filing_aligned_twin,
        refresh_sec_filing_aligned_twin,
    )

    root = Path(library_root) if library_root is not None else DEFAULT_LIBRARY_ROOT
    if not root.exists():
        return []
    try:
        payload = refresh_sec_filing_aligned_twin(
            root,
            store_path=Path(store_path) if store_path is not None else DEFAULT_STORE_PATH,
            persist=persist,
        )
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=STORE_FAILED_TITLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding["severity"]),
            category=str(finding["category"]),
            title=str(finding["title"]),
            summary=str(finding["summary"]),
            auto_fixable=False,
        )
        for finding in (
            ops_findings_from_sec_filing_aligned_twin(payload)
            + ops_findings_from_fill_only_twin(payload)
        )
    ]


def check_hkex_direct_coverage(
    *,
    library_root: Path | None = None,
    store_path: Path | None = None,
    persist: bool = True,
) -> list[OpsFinding]:
    """Observe-only L543: HKEX direct filings coverage on hang_seng memos.

    Writes ``docs/data/hkex_direct_coverage.json``. Never fetches or edits
    indexes, scoring or memos (``auto_fixable=False``).
    """
    from value_investor.hkex_direct_coverage import (
        DEFAULT_LIBRARY_ROOT,
        DEFAULT_STORE_PATH,
        STORE_FAILED_TITLE,
        ops_findings_from_hkex_direct_coverage,
        refresh_hkex_direct_coverage,
    )

    root = Path(library_root) if library_root is not None else DEFAULT_LIBRARY_ROOT
    if not root.exists():
        return []
    try:
        payload = refresh_hkex_direct_coverage(
            root,
            store_path=Path(store_path) if store_path is not None else DEFAULT_STORE_PATH,
            persist=persist,
        )
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=STORE_FAILED_TITLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding["severity"]),
            category=str(finding["category"]),
            title=str(finding["title"]),
            summary=str(finding["summary"]),
            auto_fixable=False,
        )
        for finding in ops_findings_from_hkex_direct_coverage(payload)
    ]


def check_amf_direct_coverage(
    *,
    library_root: Path | None = None,
    store_path: Path | None = None,
    persist: bool = True,
) -> list[OpsFinding]:
    """Observe-only L545: AMF open-data filings coverage on French euro memos.

    Writes ``docs/data/amf_direct_coverage.json``. Never fetches or edits
    indexes, scoring or memos (``auto_fixable=False``).
    """
    from value_investor.amf_direct_coverage import (
        DEFAULT_LIBRARY_ROOT,
        DEFAULT_STORE_PATH,
        STORE_FAILED_TITLE,
        ops_findings_from_amf_direct_coverage,
        refresh_amf_direct_coverage,
    )

    root = Path(library_root) if library_root is not None else DEFAULT_LIBRARY_ROOT
    if not root.exists():
        return []
    try:
        payload = refresh_amf_direct_coverage(
            root,
            store_path=Path(store_path) if store_path is not None else DEFAULT_STORE_PATH,
            persist=persist,
        )
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=STORE_FAILED_TITLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding["severity"]),
            category=str(finding["category"]),
            title=str(finding["title"]),
            summary=str(finding["summary"]),
            auto_fixable=False,
        )
        for finding in ops_findings_from_amf_direct_coverage(payload)
    ]


def check_cision_direct_coverage(
    *,
    library_root: Path | None = None,
    store_path: Path | None = None,
    persist: bool = True,
) -> list[OpsFinding]:
    """Observe-only L556: Cision newsroom filings coverage on Swedish euro memos.

    Writes ``docs/data/cision_direct_coverage.json``. Never fetches or edits
    indexes, scoring or memos (``auto_fixable=False``).
    """
    from value_investor.cision_direct_coverage import (
        DEFAULT_LIBRARY_ROOT,
        DEFAULT_STORE_PATH,
        STORE_FAILED_TITLE,
        ops_findings_from_cision_direct_coverage,
        refresh_cision_direct_coverage,
    )

    root = Path(library_root) if library_root is not None else DEFAULT_LIBRARY_ROOT
    if not root.exists():
        return []
    try:
        payload = refresh_cision_direct_coverage(
            root,
            store_path=Path(store_path) if store_path is not None else DEFAULT_STORE_PATH,
            persist=persist,
        )
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title=STORE_FAILED_TITLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding["severity"]),
            category=str(finding["category"]),
            title=str(finding["title"]),
            summary=str(finding["summary"]),
            auto_fixable=False,
        )
        for finding in ops_findings_from_cision_direct_coverage(payload)
    ]


def check_lifecycle_maturity_trajectory(
    *,
    board_path: Path | None = None,
    store_path: Path | None = None,
    ops_status_path: Path | None = None,
    persist: bool = True,
    refresh_board: bool = True,
) -> list[OpsFinding]:
    """Observe-only L463: refresh maturity mix history; warn if stalled/missing.

    When ``persist`` and ``refresh_board`` are true, runs L468 light
    ``lifecycle_board`` refresh first (under the 30h Maturity mix window) so
    weekday ops does not leave the surface stale until the next email-report.

    Does **not** touch beat_market, exit_shadow, L462 WoW, N153 FX, or
    decision-review. ``auto_fixable=False``.
    """
    from value_investor.lifecycle_board import maybe_refresh_lifecycle_board
    from value_investor.lifecycle_maturity_trajectory import (
        DEFAULT_BOARD_PATH,
        DEFAULT_OPS_STATUS_PATH,
        DEFAULT_STORE_PATH,
        FINDING_TITLE,
        build_lifecycle_maturity_snapshot,
        ops_finding_from_maturity,
        refresh_lifecycle_maturity_trajectory,
    )

    board = Path(board_path) if board_path is not None else DEFAULT_BOARD_PATH
    store = Path(store_path) if store_path is not None else DEFAULT_STORE_PATH
    ops_path = Path(ops_status_path) if ops_status_path is not None else DEFAULT_OPS_STATUS_PATH
    try:
        if persist and refresh_board:
            maybe_refresh_lifecycle_board(path=board)
        if persist:
            payload = refresh_lifecycle_maturity_trajectory(
                store_path=store,
                board_path=board,
                ops_status_path=ops_path,
            )
        else:
            payload = build_lifecycle_maturity_snapshot(
                board_path=board,
                ops_status_path=ops_path,
                prior_path=store,
            )
    except (OSError, ValueError, TypeError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="observe",
                title=FINDING_TITLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    finding = ops_finding_from_maturity(payload)
    if not finding:
        return []
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "warn"),
            category=str(finding.get("category") or "observe"),
            title=str(finding.get("title") or FINDING_TITLE),
            summary=str(finding.get("summary") or ""),
            auto_fixable=bool(finding.get("auto_fixable")),
        )
    ]


def check_ui_state_reconciliation(
    *,
    data_dir: Path | None = None,
    store_path: Path | None = None,
    persist: bool = True,
) -> list[OpsFinding]:
    """Observe-only Cap B: UI ↔ system-state reconciliation drift.

    Persists ``docs/data/ui_state_reconciliation.json``. ``auto_fixable=False``
    — never eng-spray or auto-republish from a warn alone.
    """
    from value_investor import ui_state_reconciliation as ui_reconcile

    try:
        findings = ui_reconcile.check_ui_state_reconciliation(
            data_dir=data_dir or Path("docs/data"),
            store_path=store_path,
            persist=persist,
        )
    except (OSError, ValueError, TypeError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="dashboard_health",
                title=ui_reconcile.FINDING_TITLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    out: list[OpsFinding] = []
    for row in findings:
        if not isinstance(row, dict):
            continue
        out.append(
            OpsFinding(
                severity=str(row.get("severity") or "warn"),
                category=str(row.get("category") or "dashboard_health"),
                title=str(row.get("title") or ui_reconcile.FINDING_TITLE),
                summary=str(row.get("summary") or ""),
                auto_fixable=False,
            )
        )
    return out


def check_gha_failure_triage(
    *,
    data_dir: Path | None = None,
) -> list[OpsFinding]:
    """Warn-only: unmatched GHA/CI failures bundled on the Daily hub."""
    from value_investor.gha_failure_triage import (
        FINDING_TITLE,
        ops_findings_from_gha_failure_triage,
    )

    try:
        rows = ops_findings_from_gha_failure_triage(data_dir=data_dir or Path("docs/data"))
    except (OSError, ValueError, TypeError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="workflows",
                title=FINDING_TITLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    out: list[OpsFinding] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        out.append(
            OpsFinding(
                severity=str(row.get("severity") or "warn"),
                category=str(row.get("category") or "workflows"),
                title=str(row.get("title") or FINDING_TITLE),
                summary=str(row.get("summary") or ""),
                auto_fixable=False,
            )
        )
    return out


def check_agent_push_ruff_guard() -> list[OpsFinding]:
    """Warn-only when agent push workflows bypass pre-push scoped ruff."""
    from value_investor.agent_push_ruff import FINDING_TITLE
    from value_investor.agent_push_ruff import check_agent_push_ruff_guard as scan

    out: list[OpsFinding] = []
    for row in scan():
        out.append(
            OpsFinding(
                severity=str(row.get("severity") or "warn"),
                category=str(row.get("category") or "ops"),
                title=str(row.get("title") or FINDING_TITLE),
                summary=str(row.get("summary") or ""),
                auto_fixable=False,
            )
        )
    return out


def check_agent_push_merge_main_guard() -> list[OpsFinding]:
    """Warn-only when agent push workflows bypass merge-main before push."""
    from value_investor.agent_push_merge_main import FINDING_TITLE
    from value_investor.agent_push_merge_main import check_agent_push_merge_main_guard as scan

    out: list[OpsFinding] = []
    for row in scan():
        out.append(
            OpsFinding(
                severity=str(row.get("severity") or "warn"),
                category=str(row.get("category") or "ops"),
                title=str(row.get("title") or FINDING_TITLE),
                summary=str(row.get("summary") or ""),
                auto_fixable=False,
            )
        )
    return out


def check_memo_rememo_backlog() -> list[OpsFinding]:
    """Flag when body-lag rememo backlog exceeds in-week maintenance capacity."""
    from value_investor.research.weekday_rememo import assess_rememo_backlog

    try:
        assessment = assess_rememo_backlog()
    except (OSError, ValueError, TypeError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title="Memo rememo backlog assessment failed",
                summary=str(exc),
            )
        ]

    count = int(assessment.get("backlog_count") or 0)
    capacity = int(assessment.get("weekly_maintenance_capacity") or 0)
    action = str(assessment.get("action") or "none")
    if count <= 0 or not assessment.get("over_weekly_capacity"):
        return []

    weeks = assessment.get("weeks_to_clear_at_maintenance")
    summary = (
        f"{count} memo(s) need rememo vs in-week capacity {capacity} "
        f"(~{weeks} week(s) at weekday maintenance). action={action}."
    )
    if action == "escalate":
        return [
            OpsFinding(
                severity="fail",
                category="research",
                title="Memo rememo backlog exceeds in-week capacity (budget blocked)",
                summary=summary,
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity="fail",
            category="research",
            title="Memo rememo backlog exceeds in-week capacity",
            summary=summary,
            auto_fixable=True,
        )
    ]


def check_phase_b_producer_progress(
    research_root: Path = Path("docs/data/research"),
    *,
    min_structured: int = 3,
) -> list[OpsFinding]:
    """Flag when Phase C readiness is blocked because structured-verdict modes never land.

    Does not widen weekday rememo_reason (Phase B lock). Surfaces the stall so
    ops/eng can fix Sunday seed→persist or run a bounded rememo catch-up.
    """
    from value_investor.phase_c_readiness import (
        MIN_STRUCTURED_DOCS,
        STRUCTURED_VERDICT_MODES,
        check_phase_b_slim,
    )

    threshold = max(int(min_structured), int(MIN_STRUCTURED_DOCS))
    try:
        check = check_phase_b_slim(research_root)
    except (OSError, ValueError, TypeError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title="Phase B producer progress check failed",
                summary=str(exc),
            )
        ]

    if check.status == "pass":
        return []

    evidence = check.evidence or {}
    structured = int(evidence.get("structured_docs") or 0)
    sampled = int(evidence.get("sampled_docs") or 0)
    modes = ", ".join(sorted(STRUCTURED_VERDICT_MODES))
    severity = "fail" if structured == 0 else "warn"
    return [
        OpsFinding(
            severity=severity,
            category="research",
            title="Phase B structured-verdict producer stalled",
            summary=(
                f"{check.detail} "
                f"({structured} structured / need ≥{threshold}; sampled={sampled}; "
                f"modes={modes}). Sunday research-docs must seed committed memos into "
                f"output/, write structured_verdict* updates, and persist back to "
                f"docs/data/research — do not widen rememo_reason for mode migration."
            ),
            auto_fixable=structured == 0,
        )
    ]


def check_indicator_integrity(
    *,
    research_root: Path = Path("docs/data/research"),
    receipt_path: Path = Path("docs/data/research_docs_receipt.json"),
) -> list[OpsFinding]:
    """L389: claimed-vs-landed checks for false-green indicators."""
    from value_investor.indicator_integrity import evaluate_indicator_integrity

    try:
        raw = evaluate_indicator_integrity(
            research_root=research_root,
            receipt_path=receipt_path,
        )
    except (OSError, ValueError, TypeError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title="Indicator integrity check failed",
                summary=str(exc),
            )
        ]

    findings: list[OpsFinding] = []
    for row in raw:
        severity = "fail" if row.severity == "fail" else "warn"
        findings.append(
            OpsFinding(
                severity=severity,
                category="research",
                title=row.title,
                summary=f"[{row.check_id}] {row.summary}",
                auto_fixable=False,
            )
        )
    return findings


def check_backtest_history(
    history_dir: Path = COMMITTED_HISTORY_DIR,
) -> list[OpsFinding]:
    findings: list[OpsFinding] = []
    issues, stats = audit_history_dir(history_dir)
    for row in issues:
        findings.append(
            OpsFinding(
                severity=row.severity,
                category="backtest",
                title=f"Backtest history: {row.code}",
                summary=row.summary,
                auto_fixable=row.auto_fixable,
            )
        )
    if int(stats.get("valid_runs") or 0) < 2:
        findings.append(
            OpsFinding(
                severity="warn",
                category="backtest",
                title="Backtest history still seeding",
                summary=(
                    f"{stats.get('valid_runs', 0)} valid run snapshot(s) in {history_dir.as_posix()} — "
                    "need ≥2 weekly archives before forward-return backtest populates."
                ),
            )
        )
    return findings


def check_paper_halt(
    *,
    paper_root: Path | None = None,
    store_path: Path | None = None,
    persist: bool = True,
) -> list[OpsFinding]:
    """Observe-only drawdown and concentration halt. Does not change books.

    Assessment-model frozen tracks stay in ``paper_halt.json`` but are excluded
    from the ops WARN (history-only books are not actionable heat).
    """
    from value_investor.assessment_model import frozen_tracks
    from value_investor.paper_halt import DEFAULT_STORE_PATH, finding_for_halt, refresh_paper_halt

    root = Path(paper_root) if paper_root is not None else Path("docs/data/paper_automation")
    if not root.exists():
        return []
    payload = refresh_paper_halt(
        root,
        store_path=Path(store_path) if store_path is not None else DEFAULT_STORE_PATH,
        persist=persist,
    )
    finding = finding_for_halt(payload, exclude_track_ids=set(frozen_tracks(root)))
    if not finding:
        return []
    return [
        OpsFinding(
            severity=str(finding["severity"]),
            category=str(finding["category"]),
            title=str(finding["title"]),
            summary=str(finding["summary"]),
            auto_fixable=False,
        )
    ]


def check_investor_yield(
    *,
    library_root: Path | None = None,
) -> list[OpsFinding]:
    """Warn when a non-UK library screen has no investor net-yield column.

    Observe-only. Does not change live FTSE signals or re-rank a book.
    """
    from value_investor.investor_yield import finding_for_library

    root = Path(library_root) if library_root is not None else Path("docs/data/library")
    if not root.exists():
        return []
    finding = finding_for_library(root)
    if not finding:
        return []
    return [
        OpsFinding(
            severity=str(finding["severity"]),
            category=str(finding["category"]),
            title=str(finding["title"]),
            summary=str(finding["summary"]),
            auto_fixable=False,
        )
    ]


def check_unsettled_corporate_actions(
    *,
    paper_root: Path | None = None,
) -> list[OpsFinding]:
    """Warn when a terminal corporate action has no cash amount.

    Observe-only. Does not zero the position or rewrite the equity curve.
    Assessment-model frozen tracks are skipped — unsettled events on history
    books are not actionable ops heat.
    """
    from value_investor.assessment_model import frozen_tracks
    from value_investor.corporate_actions import finding_for_funds
    from value_investor.paper_automation import FUND_FILENAME, learning_track_dirs
    from value_investor.paper_fund import PaperFund

    root = Path(paper_root) if paper_root is not None else Path("docs/data/paper_automation")
    if not root.exists():
        return []
    frozen = frozen_tracks(root)
    funds: list[tuple[str, PaperFund]] = []
    for track_id, track_dir in learning_track_dirs(root).items():
        if track_id in frozen:
            continue
        path = Path(track_dir) / FUND_FILENAME
        if not path.exists():
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            funds.append((track_id, PaperFund.from_dict(payload)))
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            continue
    finding = finding_for_funds(funds)
    if not finding:
        return []
    return [
        OpsFinding(
            severity=str(finding["severity"]),
            category=str(finding["category"]),
            title=str(finding["title"]),
            summary=str(finding["summary"]),
            auto_fixable=False,
        )
    ]


def check_value_factor_base_rate(
    *,
    store_path: Path | None = None,
) -> list[OpsFinding]:
    """Observe-only freshness check for the Ken French value-factor summary.

    Does not download French files and does not change signals, books, or knobs.
    A missing or stale summary warns. A small premium does not.
    """
    from value_investor.value_factor_base_rate import (
        DEFAULT_STORE_PATH,
        finding_for_store,
    )

    path = Path(store_path) if store_path is not None else DEFAULT_STORE_PATH
    finding = finding_for_store(path)
    if not finding:
        return []
    return [
        OpsFinding(
            severity=str(finding["severity"]),
            category=str(finding["category"]),
            title=str(finding["title"]),
            summary=str(finding["summary"]),
            auto_fixable=False,
        )
    ]


def check_screen_premise_backtest(
    *,
    data_dir: Path | None = None,
    store_path: Path | None = None,
    persist: bool = True,
    dividend_fetcher: Any = None,
    dividend_cache_path: Path | None = None,
) -> list[OpsFinding]:
    """Observe-only L530: frozen-signal buy-tier vs screened-universe forward returns.

    Writes ``docs/data/screen_premise_backtest.json``. Never changes signals or
    books (``auto_fixable=False``).
    """
    from value_investor.screen_premise_backtest import (
        DEFAULT_DATA_DIR,
        DEFAULT_STORE_PATH,
        STORE_FAILED_TITLE,
        ai_gate_finding_from_screen_premise_backtest,
        ops_finding_from_screen_premise_backtest,
        refresh_screen_premise_backtest,
    )
    from value_investor.total_return_view import fetch_ticker_history

    root = Path(data_dir) if data_dir is not None else DEFAULT_DATA_DIR
    if not root.exists():
        return []
    store = Path(store_path) if store_path is not None else DEFAULT_STORE_PATH
    cache = (
        Path(dividend_cache_path)
        if dividend_cache_path is not None
        else store.with_name("screen_premise_dividend_cache.json")
    )
    try:
        payload = refresh_screen_premise_backtest(
            root,
            store_path=store,
            persist=persist,
            dividend_fetcher=fetch_ticker_history if dividend_fetcher is None else dividend_fetcher,
            dividend_cache_path=cache,
        )
    except (OSError, ValueError, TypeError, KeyError, ZeroDivisionError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="backtest",
                title=STORE_FAILED_TITLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    findings = (
        ops_finding_from_screen_premise_backtest(payload),
        ai_gate_finding_from_screen_premise_backtest(payload),
    )
    return [
        OpsFinding(
            severity=str(finding["severity"]),
            category=str(finding["category"]),
            title=str(finding["title"]),
            summary=str(finding["summary"]),
            auto_fixable=False,
        )
        for finding in findings
        if finding
    ]


def check_historical_screen_replay(
    *,
    data_dir: Path | None = None,
    store_path: Path | None = None,
    persist: bool = True,
) -> list[OpsFinding]:
    """Observe-only L536/L542 replay status: registration fingerprint and harness parity.

    Runs after ``check_screen_premise_backtest`` so parity compares against the
    store it just wrote. Writes ``docs/data/historical_screen_replay.json``,
    including the rule search (hrs-v1) fingerprints, selection, and reveals.
    """
    from value_investor.historical_screen_replay import (
        DEFAULT_DATA_DIR,
        DEFAULT_STORE_PATH,
        findings_from_store,
        refresh_historical_screen_replay,
    )

    root = Path(data_dir) if data_dir is not None else DEFAULT_DATA_DIR
    if not root.exists():
        return []
    try:
        payload = refresh_historical_screen_replay(
            root,
            store_path=Path(store_path) if store_path is not None else DEFAULT_STORE_PATH,
            premise_store_path=root / "screen_premise_backtest.json",
            persist=persist,
        )
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="backtest",
                title="Historical screen replay status failed",
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding["severity"]),
            category=str(finding["category"]),
            title=str(finding["title"]),
            summary=str(finding["summary"]),
            auto_fixable=False,
        )
        for finding in findings_from_store(payload)
    ]


def check_strategy_book_us_rehearsal(
    *,
    repo_root: Path | None = None,
    now: datetime | None = None,
) -> list[OpsFinding]:
    """Observe-only strategy-book US rehearsal: committed blocks and the licence deletion clock.

    Reads ``docs/data/strategy_book_us_rehearsal.json`` (written only by the owner's
    ``ftse-strategy-book-rehearsal`` runs); never writes it.
    """
    from value_investor.strategy_book_us_rehearsal import REPO_ROOT, TITLE_FAILED, findings

    try:
        rows = findings(Path(repo_root) if repo_root is not None else REPO_ROOT, now)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        rows = [{"severity": "warn", "title": TITLE_FAILED, "summary": str(exc)}]
    return [
        OpsFinding(
            severity=str(row["severity"]),
            category="backtest",
            title=str(row["title"]),
            summary=str(row["summary"]),
            auto_fixable=False,
        )
        for row in rows
    ]


def check_post_hsr_policy(
    *,
    store_path: Path | None = None,
    repo_root: Path | None = None,
    persist: bool = True,
) -> list[OpsFinding]:
    """Observe-only: post-hsr freeze-extras policy after inconclusive US holdouts.

    Refreshes ``docs/data/post_hsr_policy.json``. Keeps strand A; names peer
    strands (N200/N201) without registering them. Does not change signals or
    books. See docs/ops/post-hsr-freeze-extras.md (PR #1035 / L585).
    """
    from value_investor.post_hsr_policy import (
        DEFAULT_STORE_PATH,
        ops_findings_from_post_hsr_policy,
        refresh_post_hsr_policy,
    )

    path = Path(store_path) if store_path is not None else DEFAULT_STORE_PATH
    try:
        payload = refresh_post_hsr_policy(
            store_path=path,
            repo_root=Path(repo_root) if repo_root is not None else None,
            persist=persist,
        )
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="research",
                title="Post-hsr freeze-extras policy check failed",
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(finding.get("severity") or "info"),
            category=str(finding.get("category") or "research"),
            title=str(finding.get("title") or "Post-hsr freeze-extras policy"),
            summary=str(finding.get("summary") or ""),
            auto_fixable=bool(finding.get("auto_fixable")),
        )
        for finding in ops_findings_from_post_hsr_policy(
            payload,
            repo_root=Path(repo_root) if repo_root is not None else None,
        )
    ]


def check_assessment_scoreboard(
    *,
    data_dir: Path | None = None,
    store_path: Path | None = None,
    persist: bool = True,
) -> list[OpsFinding]:
    """Observe-only single scoreboard for the assessment model's paper tracks.

    Reads the stores refreshed earlier in the same pass (total-return view, track
    statistics, screen premise backtest) and writes
    ``docs/data/assessment_scoreboard.json``. ``auto_fixable=False``.
    """
    from value_investor.assessment_scoreboard import (
        DEFAULT_DATA_DIR,
        DEFAULT_STORE_PATH,
        STORE_FAILED_TITLE,
        ops_finding_from_assessment_scoreboard,
        refresh_assessment_scoreboard,
    )

    root = Path(data_dir) if data_dir is not None else DEFAULT_DATA_DIR
    if not (root / "paper_automation").exists():
        return []
    try:
        payload = refresh_assessment_scoreboard(
            root,
            store_path=Path(store_path) if store_path is not None else DEFAULT_STORE_PATH,
            persist=persist,
        )
    except (OSError, ValueError, TypeError, KeyError, ZeroDivisionError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="paper",
                title=STORE_FAILED_TITLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    finding = ops_finding_from_assessment_scoreboard(payload)
    if not finding:
        return []
    return [
        OpsFinding(
            severity=str(finding["severity"]),
            category=str(finding["category"]),
            title=str(finding["title"]),
            summary=str(finding["summary"]),
            auto_fixable=False,
        )
    ]


def check_deferred_triggers(
    *,
    store_path: Path | None = None,
    result_path: Path | None = None,
    repo_root: Path | None = None,
    persist: bool = True,
    now: datetime | None = None,
) -> list[OpsFinding]:
    """Evaluate deferred ideas' structured triggers and frozen-book free-text triggers.

    Writes ``docs/data/deferred_trigger_check.json``. Warn-only
    (``auto_fixable=False``): a human picks up, retargets, or closes the idea.
    """
    from value_investor.deferred_ideas import DEFAULT_STORE
    from value_investor.deferred_triggers import (
        DEFAULT_RESULT_PATH,
        ops_findings_from_trigger_check,
        refresh_deferred_trigger_check,
    )

    store = Path(store_path) if store_path is not None else DEFAULT_STORE
    if not store.exists():
        return []
    try:
        payload = refresh_deferred_trigger_check(
            store_path=store,
            result_path=Path(result_path) if result_path is not None else DEFAULT_RESULT_PATH,
            repo_root=Path(repo_root) if repo_root is not None else Path("."),
            persist=persist,
            now=now,
        )
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="observe",
                title="Deferred trigger check failed",
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    return [
        OpsFinding(
            severity=str(row["severity"]),
            category=str(row["category"]),
            title=str(row["title"]),
            summary=str(row["summary"]),
            auto_fixable=False,
        )
        for row in ops_findings_from_trigger_check(payload, now=now)
    ]


def check_daily_hub_relevance(
    *,
    data_dir: Path | None = None,
    anchors_path: Path | None = None,
    result_path: Path | None = None,
    aim_path: Path | None = None,
    persist: bool = True,
    now: datetime | None = None,
) -> list[OpsFinding]:
    """Warn when Daily hub Focus / aim looks stale vs P1/P2 spend-priority anchors.

    Writes ``docs/data/daily_hub_relevance.json``. Phrase/anchor mismatch only
    (no LLM). Observe/warn-only (``auto_fixable=False``) — never rewrites Focus.
    """
    from value_investor.daily_hub_relevance import (
        DEFAULT_ANCHORS_PATH,
        DEFAULT_DATA_DIR,
        DEFAULT_RESULT_PATH,
        STORE_FAILED_TITLE,
        ops_findings_from_relevance,
        refresh_daily_hub_relevance,
    )

    anchors = Path(anchors_path) if anchors_path is not None else DEFAULT_ANCHORS_PATH
    if not anchors.exists():
        return [
            OpsFinding(
                severity="warn",
                category="dashboard_health",
                title=STORE_FAILED_TITLE,
                summary=(
                    f"Priority anchors missing at {anchors}. "
                    "Commit docs/data/daily_hub_priority_anchors.json."
                ),
                auto_fixable=False,
            )
        ]
    try:
        payload = refresh_daily_hub_relevance(
            data_dir=Path(data_dir) if data_dir is not None else DEFAULT_DATA_DIR,
            anchors_path=anchors,
            result_path=Path(result_path) if result_path is not None else DEFAULT_RESULT_PATH,
            aim_path=aim_path,
            persist=persist,
            now=now,
        )
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return [
            OpsFinding(
                severity="warn",
                category="dashboard_health",
                title=STORE_FAILED_TITLE,
                summary=str(exc),
                auto_fixable=False,
            )
        ]
    evaluation = payload.get("evaluation") or {}
    corpus = {
        "focus_titles": (payload.get("corpus") or {}).get("focus_titles") or [],
    }
    return [
        OpsFinding(
            severity=str(row["severity"]),
            category=str(row["category"]),
            title=str(row["title"]),
            summary=str(row["summary"]),
            auto_fixable=False,
        )
        for row in ops_findings_from_relevance(evaluation, corpus=corpus)
    ]


def check_daily_hub_push_empty(
    *,
    data_dir: Path | None = None,
) -> list[OpsFinding]:
    """Warn when Push ranker is empty while mapped human warns are still open.

    Observe/warn-only — never eng-sprays or invents Push cards.
    """
    from value_investor.daily_hub_attention import check_daily_push_empty_while_mapped_warns

    rows = check_daily_push_empty_while_mapped_warns(
        data_dir=Path(data_dir) if data_dir is not None else Path("docs/data")
    )
    return [
        OpsFinding(
            severity=str(row.get("severity") or "warn"),
            category=str(row.get("category") or "dashboard_health"),
            title=str(row.get("title") or "Daily push suggestions empty while mapped warns open"),
            summary=str(row.get("detail") or row.get("summary") or ""),
            auto_fixable=False,
        )
        for row in rows
        if isinstance(row, dict)
    ]


def _next_engineering_seq(existing_rows: list[dict[str, Any]], run_stamp: str) -> int:
    prefix = f"eng-{run_stamp}-"
    used = [
        int(str(row.get("id") or "").removeprefix(prefix))
        for row in existing_rows
        if str(row.get("id") or "").startswith(prefix)
        and str(row.get("id") or "").removeprefix(prefix).isdigit()
    ]
    return max(used, default=0) + 1


def draft_ops_engineering_tasks(
    findings: list[OpsFinding],
    *,
    tasks_path: Path = COMMITTED_TASKS_PATH,
    max_tasks: int = 3,
) -> list[str]:
    """Queue ops-area engineering tasks for findings that need a supervised PR."""
    from value_investor.ops_finding_lanes import LANE_OPS_WARNING, finding_lane

    actionable = [
        row
        for row in findings
        if row.severity == "fail"
        and not row.fixed
        and not row.auto_fixable
        and finding_lane(row) == LANE_OPS_WARNING
        and row.title not in _OPS_SUPERVISED_DRAFT_SKIP_TITLES
    ]
    if not actionable:
        return []

    run_stamp = datetime.now(UTC).strftime("%Y%m%d")
    payload = load_engineering_tasks(tasks_path)
    existing_rows = list(payload.get("tasks") or [])
    existing_titles = {
        re.sub(r"\s+", " ", str(row.get("title") or "").strip().lower())
        for row in existing_rows
        if str(row.get("status") or "open") not in TERMINAL_TASK_STATUSES
    }

    drafted: list[EngineeringTask] = []
    seq = _next_engineering_seq(existing_rows, run_stamp)
    for finding in actionable[:max_tasks]:
        title_key = re.sub(r"\s+", " ", finding.title.strip().lower())
        if title_key in existing_titles:
            continue
        drafted.append(
            EngineeringTask(
                id=f"eng-{run_stamp}-{seq:02d}",
                area="ops",
                title=finding.title[:160],
                summary=f"{finding.summary} (category: {finding.category})",
                priority="medium",
                priority_score=45.0,
                source="ops_monitor",
                evidence={"category": finding.category, "severity": finding.severity},
                acceptance_criteria=_default_acceptance_criteria("ops", []),
                allowed_paths=_allowed_paths_for_area("ops"),
                blocked_paths=list(BLOCKED_PATHS),
            )
        )
        existing_titles.add(title_key)
        seq += 1

    if not drafted:
        return []

    merged_rows = _merge_task_rows(existing_rows, drafted)
    payload = {
        **payload,
        "compiled_at": datetime.now(UTC).isoformat(),
        "task_count": len(merged_rows),
        "tasks": merged_rows,
        "ops_monitor_compiled": True,
    }
    tasks_path = Path(tasks_path)
    tasks_path.parent.mkdir(parents=True, exist_ok=True)
    write_json(tasks_path, payload, compact=False)
    return [task.id for task in drafted]


def apply_auto_fixes(
    findings: list[OpsFinding],
    *,
    tasks_path: Path = COMMITTED_TASKS_PATH,
    health_log_path: Path = DEFAULT_HEALTH_LOG_PATH,
    open_prs: list[dict[str, Any]] | None = None,
    repo: str | None = None,
    token: str | None = None,
    apply: bool = True,
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []

    if apply:
        recovery = recover_engineering_queue(
            tasks_path=tasks_path,
            open_prs=open_prs,
            repo=repo,
            token=token,
            apply=True,
        )
        if recovery.merged:
            action = f"marked merged from GitHub PR: {', '.join(recovery.merged)}"
            results.append({"action": "recover_engineering_queue", "detail": action})
            from value_investor.project_traffic import QUEUE_MERGE_SYNC_FINDING_TITLE

            for finding in findings:
                if finding.title.startswith("Orphaned pr_open") or finding.title == (
                    QUEUE_MERGE_SYNC_FINDING_TITLE
                ):
                    finding.fixed = True
                    finding.action_taken = action
        if recovery.restamped:
            action = f"restamped open → pr_open from live PR: {', '.join(recovery.restamped)}"
            results.append({"action": "recover_engineering_queue", "detail": action})
            from value_investor.engineering_recovery import PR_OPEN_STAMP_LAG_FINDING_TITLE

            for finding in findings:
                if finding.title == PR_OPEN_STAMP_LAG_FINDING_TITLE:
                    finding.fixed = True
                    finding.action_taken = action
        if recovery.reconciled:
            action = f"reconciled pr_open → open: {', '.join(recovery.reconciled)}"
            results.append({"action": "recover_engineering_queue", "detail": action})
            for finding in findings:
                if finding.title.startswith("Orphaned pr_open"):
                    finding.fixed = True
                    finding.action_taken = action
        if recovery.reopened:
            action = f"reopened failed tasks: {', '.join(recovery.reopened)}"
            results.append({"action": "retry_failed_tasks", "detail": action})
            for finding in findings:
                if finding.title == "Failed engineering tasks in queue":
                    finding.fixed = True
                    finding.action_taken = action
        for parked_action in recovery.parked:
            detail = f"parked {parked_action.task_id}: {parked_action.reason}"
            results.append({"action": "park_engineering_task", "detail": detail})

        housekeep_payload = dict(recovery.housekeep or {})
        for row in housekeep_payload.get("cancelled") or []:
            task_id = str(row.get("task_id") or "")
            action_kind = str(row.get("action") or "housekeep")
            detail = f"{action_kind} {task_id}: {row.get('reason') or ''}".strip()
            if row.get("duplicate_of"):
                detail += f" (of {row['duplicate_of']})"
            results.append({"action": "housekeep_parked_task", "detail": detail})
            for finding in findings:
                if finding.title == "Parked engineering tasks need manual review":
                    finding.fixed = True
                    finding.action_taken = detail
        for row in housekeep_payload.get("annotated") or []:
            results.append(
                {
                    "action": "annotate_parked_task",
                    "detail": f"{row.get('task_id')}: {row.get('reason') or ''}",
                }
            )

    corrupt_health = any(row.title == "Ingest health log is corrupt" for row in findings)
    if corrupt_health and apply and health_log_path.exists():
        backup = health_log_path.with_name(
            f"{health_log_path.stem}.corrupt.{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}{health_log_path.suffix}"
        )
        backup.write_bytes(health_log_path.read_bytes())
        payload = load_health_log_payload(health_log_path, backup_corrupt=False)
        write_json(
            health_log_path,
            {"entries": payload.get("entries") or [], "updated_at": datetime.now(UTC).isoformat()},
        )
        action = f"normalized corrupt health log; backup at {backup.name}"
        results.append({"action": "repair_health_log", "detail": action})
        for finding in findings:
            if finding.title == "Ingest health log is corrupt":
                finding.fixed = True
                finding.action_taken = action

    stalled = any(row.title == "Buy-tier filing ingest stalled" for row in findings)
    if stalled and apply:
        micro = compile_ingest_engineering_tasks_micro(committed_path=tasks_path)
        if micro.get("compiled_count"):
            ids = ", ".join(micro.get("task_ids") or [])
            action = f"micro-compiled ingest tasks: {ids}"
            results.append({"action": "micro_compile_ingest", "detail": action})
        for finding in findings:
            if finding.title == "Buy-tier filing ingest stalled":
                finding.fixed = True
                finding.action_taken = action

    from value_investor.ingest_post_run_review import SAFE_HEAL_TITLE, apply_pending_safe_heals

    heal_pending = any(
        row.title == SAFE_HEAL_TITLE and row.auto_fixable and not row.fixed for row in findings
    )
    if heal_pending and apply:
        healed = apply_pending_safe_heals(
            health_log_path=health_log_path,
            tasks_path=tasks_path,
        )
        detail = str(healed.get("detail") or "ingest post-run safe heal")
        results.append({"action": "ingest_post_run_safe_heal", "detail": detail})
        if healed.get("cleared"):
            for finding in findings:
                if finding.title == SAFE_HEAL_TITLE:
                    finding.fixed = True
                    finding.action_taken = detail

    from value_investor.hunter_auto_merge import default_filings_path
    from value_investor.source_allowlist_reachability import DEFAULT_STORE_PATH as IR_REACH_STORE
    from value_investor.source_allowlist_reachability import TITLE as IR_REACH_TITLE
    from value_investor.source_allowlist_reachability import (
        load_probe_store,
        queue_validated_repairs,
        repair_landed_in_filings,
        report_from_store,
        write_probe_store,
    )

    ir_rows = [row for row in findings if row.title == IR_REACH_TITLE and not row.fixed]
    if ir_rows and apply:
        report = report_from_store(load_probe_store(IR_REACH_STORE))
        filings_path = default_filings_path()
        filings_text = filings_path.read_text(encoding="utf-8") if filings_path.exists() else ""
        healable = [r for r in report.rows if r.healable and r.alternate_url]
        if healable and all(
            repair_landed_in_filings(r, filings_text=filings_text) for r in healable
        ):
            detail = "; ".join(
                f"{r.ticker}: landed {r.heal_action} {r.alternate_url}" for r in healable[:6]
            )
            results.append({"action": "ir_allowlist_repair_landed", "detail": detail})
            for finding in findings:
                if finding.title == IR_REACH_TITLE:
                    finding.fixed = True
                    finding.action_taken = detail
        elif any(row.auto_fixable for row in ir_rows):
            queued = queue_validated_repairs(report, tasks_path=tasks_path, apply=True)
            if queued:
                detail = "; ".join(
                    f"{row.get('hunter_ticker')}: queued {row.get('task_id')} "
                    f"({row.get('heal_action')})"
                    for row in queued[:6]
                )
                results.append({"action": "ir_allowlist_repair_queued", "detail": detail})
                write_probe_store(report, IR_REACH_STORE)
                for finding in findings:
                    if finding.title == IR_REACH_TITLE:
                        finding.action_taken = detail

    backtest_fixable = any(
        row.category == "backtest" and row.auto_fixable and not row.fixed for row in findings
    )
    if backtest_fixable and apply:
        issues, _ = audit_history_dir(COMMITTED_HISTORY_DIR)
        repairs = repair_history_dir(COMMITTED_HISTORY_DIR, issues, apply=True)
        for repair in repairs:
            results.append({"action": repair.action, "detail": repair.detail})
        if repairs:
            for finding in findings:
                if finding.category == "backtest" and finding.auto_fixable:
                    finding.fixed = True
                    finding.action_taken = "; ".join(row.detail for row in repairs[:3])

    thin_memo_open = any(
        "thin_memo_counted_as_coverage" in row.title and row.auto_fixable and not row.fixed
        for row in findings
    )
    if thin_memo_open and apply:
        from value_investor.cursor_api_key import resolve_cursor_api_key
        from value_investor.thin_memo_clearance import run_thin_memo_factory_heal

        api_key = resolve_cursor_api_key()[0] or None
        heal = run_thin_memo_factory_heal(
            apply_deepen=True,
            apply_rememo=bool(api_key),
            api_key=api_key,
            refresh_system_gaps=True,
        )
        before = heal.get("before") or {}
        after = heal.get("after") or {}
        detail = (
            f"thin_memo factory heal on {heal.get('market_id')}: "
            f"thin {before.get('thin_sample_count')}→{after.get('thin_sample_count')}, "
            f"zero_body {before.get('zero_body_target_count')}→"
            f"{after.get('zero_body_target_count')}, "
            f"rememo_pending {before.get('rememo_pending_count')}→"
            f"{after.get('rememo_pending_count')}"
        )
        results.append({"action": "thin_memo_factory_heal", "detail": detail})
        for finding in findings:
            if "thin_memo_counted_as_coverage" not in finding.title:
                continue
            finding.action_taken = detail
            if heal.get("cleared"):
                finding.fixed = True
            elif heal.get("progressed"):
                # Heal ran; leave fail/warn until sample clears (re-verify may soften).
                finding.action_taken = detail + " (progressed; sample not yet clear)"

    phase_b_stalled = any(
        row.title == "Phase B structured-verdict producer stalled" and not row.fixed
        for row in findings
    )
    if phase_b_stalled and apply:
        from value_investor.email_agent import repair_published_structured_verdict_to_committed
        from value_investor.phase_c_readiness import MIN_STRUCTURED_DOCS

        repaired = repair_published_structured_verdict_to_committed()
        if repaired:
            action = (
                f"landed {repaired} published Phase B memo(s) into docs/data/research "
                "(docs/research → committed store)"
            )
            results.append({"action": "repair_phase_b_published_memos", "detail": action})
            for finding in findings:
                if finding.title != "Phase B structured-verdict producer stalled":
                    continue
                if repaired >= MIN_STRUCTURED_DOCS:
                    finding.fixed = True
                    finding.action_taken = action
                else:
                    finding.action_taken = (
                        f"{action}; still below ≥{MIN_STRUCTURED_DOCS} structured modes"
                    )

    rememo_over = any(
        row.title == "Memo rememo backlog exceeds in-week capacity" and not row.fixed
        for row in findings
    )
    if rememo_over and apply:
        from value_investor.research.weekday_rememo import write_rememo_backlog_status

        status = write_rememo_backlog_status()
        request = status.get("catchup_request") or {}
        elevated = request.get("elevated_cap")
        action = (
            f"wrote memo rememo catch-up request "
            f"(backlog={status.get('backlog_count')}, elevated_cap={elevated})"
        )
        results.append({"action": "activate_memo_rememo_catchup", "detail": action})
        for finding in findings:
            if finding.title == "Memo rememo backlog exceeds in-week capacity":
                finding.fixed = True
                finding.action_taken = action

    if apply:
        for finding in findings:
            if finding.fixed or not finding.auto_fixable:
                continue
            if not finding.title.startswith("Workflow overdue:"):
                continue
            workflow_file = _workflow_file_for_overdue_title(finding.title)
            if not workflow_file or workflow_file not in AUTO_DISPATCH_OVERDUE_WORKFLOWS:
                finding.auto_fixable = False
                continue
            active = active_workflow_runs(workflow_file, repo=repo, token=token)
            if active:
                active_id = active[0].get("id")
                finding.fixed = True
                finding.action_taken = (
                    f"Recovery run in flight (#{active_id}); suppressed from alert"
                )
                continue
            try:
                dispatch_workflow(workflow_file, repo=repo, token=token)
            except Exception as exc:  # noqa: BLE001 — leave supervised on dispatch failure
                logger.warning("Failed to dispatch overdue %s: %s", workflow_file, exc)
                finding.auto_fixable = False
                finding.action_taken = f"auto-dispatch failed: {exc}"
                continue
            action = f"dispatched {workflow_file} recovery run"
            results.append(
                {
                    "action": "dispatch_overdue_workflow",
                    "workflow": workflow_file,
                    "detail": action,
                }
            )
            finding.fixed = True
            finding.action_taken = action

    if apply:
        for finding in findings:
            if finding.fixed or not finding.auto_fixable:
                continue
            workflow_file = LANE_WORKFLOW_HEALS.get(finding.title)
            if not workflow_file:
                continue
            active = active_workflow_runs(workflow_file, repo=repo, token=token)
            if active:
                active_id = active[0].get("id")
                finding.fixed = True
                finding.action_taken = (
                    f"Recovery run in flight (#{active_id}); suppressed from alert"
                )
                results.append(
                    {
                        "action": "dispatch_lane_workflow",
                        "workflow": workflow_file,
                        "detail": finding.action_taken,
                    }
                )
                continue
            try:
                dispatch_workflow(workflow_file, repo=repo, token=token)
            except Exception as exc:  # noqa: BLE001 — leave supervised on dispatch failure
                logger.warning("Failed to dispatch %s: %s", workflow_file, exc)
                finding.auto_fixable = False
                finding.action_taken = f"auto-dispatch failed: {exc}"
                continue
            action = f"dispatched {workflow_file} recovery run"
            results.append(
                {
                    "action": "dispatch_lane_workflow",
                    "workflow": workflow_file,
                    "detail": action,
                }
            )
            finding.fixed = True
            finding.action_taken = action

    if apply:
        stale_closes = [
            row
            for row in findings
            if row.title == "Strategy book closes stale" and row.auto_fixable and not row.fixed
        ]
        if stale_closes:
            workflow_file = "strategy-book-forward.yml"
            active = active_workflow_runs(workflow_file, repo=repo, token=token)
            if active:
                active_id = active[0].get("id")
                action = f"Close refresh in flight (#{active_id}); suppressed from alert"
                results.append(
                    {
                        "action": "dispatch_closes_refresh",
                        "workflow": workflow_file,
                        "detail": action,
                    }
                )
            else:
                try:
                    dispatch_workflow(
                        workflow_file,
                        repo=repo,
                        token=token,
                        inputs={"prices_only": "true"},
                    )
                except Exception as exc:  # noqa: BLE001 — leave supervised on dispatch failure
                    logger.warning("Failed to dispatch close refresh: %s", exc)
                    action = f"auto-dispatch failed: {exc}"
                    for finding in stale_closes:
                        finding.auto_fixable = False
                        finding.action_taken = action
                    stale_closes = []
                else:
                    action = f"dispatched {workflow_file} prices-only close refresh"
                    results.append(
                        {
                            "action": "dispatch_closes_refresh",
                            "workflow": workflow_file,
                            "detail": action,
                        }
                    )
            for finding in stale_closes:
                finding.fixed = True
                finding.action_taken = action

    if apply:
        from value_investor.workflow_dispatch_coalesce import (
            WORKFLOW_DISPATCH_QUEUE_STUCK_TITLE,
            flush_idle_serial_workflow_dispatches,
        )

        flush_results = flush_idle_serial_workflow_dispatches(
            source="ops_monitor",
            repo=repo,
            token=token,
        )
        dispatched = [row for row in flush_results if row.get("action") == "dispatched"]
        if flush_results:
            results.append(
                {
                    "action": "flush_workflow_dispatch_queue",
                    "detail": f"flush_attempts={len(flush_results)} dispatched={len(dispatched)}",
                    "results": flush_results,
                }
            )
        if dispatched:
            action = f"ops-monitor flushed {len(dispatched)} idle workflow_dispatch queue head(s)"
            for finding in findings:
                if finding.title == WORKFLOW_DISPATCH_QUEUE_STUCK_TITLE and not finding.fixed:
                    finding.fixed = True
                    finding.action_taken = action

    if apply:
        from value_investor.workflow_fix_authority import (
            apply_workflow_fix_authority_ladder,
        )

        has_tier0_main_fail = any(
            f.title.startswith("Main workflow failed:") and not f.fixed for f in findings
        )
        if has_tier0_main_fail:
            results.extend(
                apply_workflow_fix_authority_ladder(
                    findings,
                    apply=True,
                    data_dir=Path("docs/data"),
                    tasks_path=tasks_path,
                )
            )
        from value_investor.meta_workflow_health import (
            META_FAILURE_PREFIX,
            apply_meta_workflow_ladder,
        )

        if any(
            str(f.title or "").startswith(META_FAILURE_PREFIX) and not f.fixed for f in findings
        ):
            results.extend(
                apply_meta_workflow_ladder(
                    findings,
                    apply=True,
                    data_dir=Path("docs/data"),
                    tasks_path=tasks_path,
                )
            )

    return results


def _overall_status(findings: list[OpsFinding]) -> str:
    """Grade from unfixed ops_warning rows only — strategy findings do not redden overall."""
    from value_investor.ops_finding_lanes import LANE_OPS_WARNING, finding_lane

    ops_rows = [row for row in findings if finding_lane(row) == LANE_OPS_WARNING]
    if any(row.severity == "fail" and not row.fixed for row in ops_rows):
        return "fail"
    if any(row.severity in {"fail", "warn"} and not row.fixed for row in ops_rows):
        return "warn"
    return "ok"


def findings_email_highlights(findings: list[OpsFinding]) -> list[OpsFinding]:
    """Tier-0 main CI failures (D1) — unfixed registry rows above the fold in ops email."""
    from value_investor.workflow_run_health_surfacing import split_registry_open_and_fixed

    open_rows, _fixed = split_registry_open_and_fixed(findings)
    return list(open_rows)


def findings_needing_ops_email(findings: list[OpsFinding]) -> list[OpsFinding]:
    """Unfixed ops_warning warn/fail rows for daily SMTP and PM handoff."""
    from value_investor.ops_finding_lanes import (
        LANE_OPS_WARNING,
        finding_lane,
        finding_suppressed_by_scheduling_rollup,
        is_observe_only_finding,
    )

    return [
        row
        for row in findings
        if row.severity in {"fail", "warn"}
        and not row.fixed
        and not is_observe_only_finding(row)
        and not finding_suppressed_by_scheduling_rollup(row, findings)
        and finding_lane(row) == LANE_OPS_WARNING
    ]


def findings_observe_only_learning(findings: list[OpsFinding]) -> list[OpsFinding]:
    """Unfixed strategy-lane replay / observe rows for a separate email section."""
    from value_investor.ops_finding_lanes import (
        LANE_STRATEGY_FINDING,
        finding_lane,
        is_observe_only_finding,
    )

    return [
        row
        for row in findings
        if not row.fixed
        and is_observe_only_finding(row)
        and finding_lane(row) == LANE_STRATEGY_FINDING
        and row.severity in {"fail", "warn", "info"}
    ]


def findings_needing_investigation(findings: list[OpsFinding]) -> list[OpsFinding]:
    """Alias for :func:`findings_needing_ops_email` (lane-filtered)."""
    return findings_needing_ops_email(findings)


def _planned_rectification_line(finding: OpsFinding) -> str:
    """Human-readable planned rectification for email bodies."""
    from value_investor.project_traffic import planned_rectification_for_ops_finding

    action_id, detail = planned_rectification_for_ops_finding(finding)
    return f"{action_id} — {detail}"


def _workflow_key_for_name(schedule_name: str) -> str | None:
    name = schedule_name.strip()
    for spec in MONITORED_WORKFLOWS:
        key = str(spec["key"])
        schedule = WORKFLOW_SCHEDULES.get(key, {})
        if str(schedule.get("name") or spec["workflow"]) == name:
            return key
    return None


def _workflow_check_by_name(
    workflow_checks: list[dict[str, Any]], schedule_name: str
) -> dict[str, Any] | None:
    name = schedule_name.strip()
    for row in workflow_checks:
        if str(row.get("name") or "") == name:
            return row
    return None


def _email_report_pending_today(
    workflow_checks: list[dict[str, Any]],
    *,
    now: datetime,
) -> bool:
    """True when today's email-report success is still outstanding or in flight."""
    email_row = next(
        (row for row in workflow_checks if row.get("workflow") == "email-report.yml"),
        None,
    )
    if not email_row:
        return False
    if not email_row.get("expected_today"):
        return False
    last = _parse_github_time(str(email_row.get("last_success_at") or ""))
    if last is not None and last.date() == now.date():
        return False
    ready_h, ready_m = WORKFLOW_EMAIL_READY_UTC.get("email_report", (9, 0))
    if (now.hour, now.minute) < (ready_h, ready_m):
        return True
    # Past ready time but still no today success — not "pending", actionable.
    return False


def finding_email_defer_reason(
    finding: OpsFinding,
    *,
    workflow_checks: list[dict[str, Any]],
    now: datetime | None = None,
) -> str | None:
    """Return a deferral reason when this finding should wait for later-day catch-up."""
    now = now or datetime.now(UTC)
    summary = finding.summary or ""
    action = finding.action_taken or ""

    if "Recovery bundle in flight" in summary or "Recovery run in flight" in action:
        return "recovery run still in flight"

    if finding.category == "paper" and now.weekday() < 5:
        ready_h, ready_m = WORKFLOW_EMAIL_READY_UTC["paper_auto"]
        if (now.hour, now.minute) < (ready_h, ready_m):
            return (
                "paper-auto scheduled slot not reached yet "
                f"(email-ready after {ready_h:02d}:{ready_m:02d} UTC)"
            )

    if finding.title.startswith("Workflow overdue:"):
        schedule_name = finding.title.removeprefix("Workflow overdue:").strip()
        key = _workflow_key_for_name(schedule_name)
        check = _workflow_check_by_name(workflow_checks, schedule_name)
        if check and not check.get("expected_today"):
            return None
        if key and key in WORKFLOW_EMAIL_READY_UTC:
            ready_h, ready_m = WORKFLOW_EMAIL_READY_UTC[key]
            if (now.hour, now.minute) < (ready_h, ready_m):
                return (
                    f"{schedule_name} scheduled slot not reached yet "
                    f"(email-ready after {ready_h:02d}:{ready_m:02d} UTC)"
                )
        return None

    if finding.title == "Dashboard bundle is stale":
        if _email_report_pending_today(workflow_checks, now=now):
            return "dashboard refresh waits on today's email-report"
        overdue_email = next(
            (
                c
                for c in workflow_checks
                if c.get("workflow") == "email-report.yml" and c.get("stale")
            ),
            None,
        )
        if overdue_email:
            ready_h, ready_m = WORKFLOW_EMAIL_READY_UTC.get("email_report", (9, 0))
            if (now.hour, now.minute) < (ready_h, ready_m):
                return "dashboard refresh waits on today's email-report"
        return None

    return None


def evaluate_email_deferral(
    findings: list[OpsFinding],
    workflow_checks: list[dict[str, Any]],
    *,
    now: datetime | None = None,
) -> tuple[bool, list[str]]:
    """Defer alert email when every unfixed issue is still expected to clear today."""
    now = now or datetime.now(UTC)
    needs = findings_needing_investigation(findings)
    if not needs:
        return False, []
    reasons: list[str] = []
    for row in needs:
        reason = finding_email_defer_reason(row, workflow_checks=workflow_checks, now=now)
        if not reason:
            return False, []
        label = f"{row.title}: {reason}"
        if label not in reasons:
            reasons.append(label)
    return True, reasons


def workflow_stale_only_failures(findings: list[OpsFinding]) -> bool:
    """True when every unfixed ops_warning fail is a workflow-overdue stale check."""
    from value_investor.ops_finding_lanes import LANE_OPS_WARNING, finding_lane

    unfixed_fails = [
        row
        for row in findings
        if row.severity == "fail" and not row.fixed and finding_lane(row) == LANE_OPS_WARNING
    ]
    if not unfixed_fails:
        return False
    return all(
        row.category == "workflows" and row.title.startswith("Workflow overdue:")
        for row in unfixed_fails
    )


def _finding_key(finding: OpsFinding) -> tuple[str, str]:
    return (finding.category, finding.title)


def merge_healed_findings(
    before: list[OpsFinding],
    after: list[OpsFinding],
) -> list[OpsFinding]:
    """Keep fixed findings that no longer reproduce after re-verify (audit trail)."""
    after_keys = {_finding_key(row) for row in after}
    healed = [row for row in before if row.fixed and _finding_key(row) not in after_keys]
    return list(after) + healed


CHECK_CRASHED_TITLE = "Ops monitor check crashed"


OBSERVE_FREEZE_CHECK_TITLES: dict[str, str] = {
    "cue_consumer_mft": "Cue-consumer MFT lab frozen",
    "parallel_timing_lenses": "Parallel timing lenses frozen",
}


def _findings_for_frozen_observe_instrument(instrument_id: str) -> list[OpsFinding]:
    from value_investor.observe_freeze import frozen_finding_for_record, instrument_freeze

    freeze = instrument_freeze(instrument_id, data_dir=Path("docs/data"))
    if freeze is None:
        return []
    title = OBSERVE_FREEZE_CHECK_TITLES.get(instrument_id, f"{instrument_id} frozen")
    row = frozen_finding_for_record(
        freeze,
        title=title,
        category="research",
        instrument_id=instrument_id,
    )
    return [
        OpsFinding(
            severity=str(row["severity"]),
            category=str(row["category"]),
            title=str(row["title"]),
            summary=str(row["summary"]),
            auto_fixable=bool(row.get("auto_fixable")),
        )
    ]


def _guarded_check_observe_freeze(
    instrument_id: str,
    check: Any,
    /,
    *args: Any,
    **kwargs: Any,
) -> list[OpsFinding]:
    from value_investor.observe_freeze import instrument_frozen

    if instrument_frozen(instrument_id, data_dir=Path("docs/data")):
        return _findings_for_frozen_observe_instrument(instrument_id)
    return _guarded_check(check, *args, **kwargs)


def _guarded_check(check: Any, /, *args: Any, **kwargs: Any) -> list[OpsFinding]:
    """Run one detection check; a crash becomes a warn finding, not a lost run.

    Without this, one check's exception aborts ``run_ops_monitor`` before
    ``ops_status.json`` is written, so every other finding goes stale.
    """
    try:
        return list(check(*args, **kwargs))
    except Exception as exc:  # noqa: BLE001 — one check must not fail the monitor
        name = getattr(check, "__name__", repr(check))
        logger.exception("ops monitor check %s crashed", name)
        return [
            OpsFinding(
                severity="warn",
                category="ops",
                title=CHECK_CRASHED_TITLE,
                summary=f"{name} raised {type(exc).__name__}: {exc}. Other checks ran; "
                "this check's finding is missing until the crash is fixed.",
                auto_fixable=False,
            )
        ]


PUSH_RACE_TITLE = "Scheduled run lost to push race"
PUSH_RACE_EXHAUSTION_TITLE = "Scheduled push race retries exhausted"
PUSH_RACE_WINDOW_DAYS = 7
PUSH_RACE_RUN_CAP = 150
_PUSH_EXHAUSTION_LOG_RE = re.compile(
    r"(?:Could not push|Failed to push).{0,200}after \d+ attempts",
    re.IGNORECASE | re.DOTALL,
)


def _is_commit_push_step(name: str) -> bool:
    """True when a failed Actions step is the job's commit or push."""
    text = name.strip()
    lowered = text.lower()
    if not lowered:
        return False
    if lowered.startswith("sync main"):
        return False
    if lowered.startswith("skip "):
        return False
    if lowered.startswith("restore committed"):
        return False
    if "check committed" in lowered or "verify committed" in lowered:
        return False
    if "commit" in lowered:
        return True
    return lowered.startswith("push")


def _commit_counts_by_day(
    owner: str,
    name: str,
    *,
    token: str,
    days: int = PUSH_RACE_WINDOW_DAYS,
) -> list[tuple[str, int | None]]:
    """UTC commit counts for each of the last ``days`` calendar dates."""
    from urllib.parse import quote

    today = datetime.now(UTC).date()
    counts: list[tuple[str, int | None]] = []
    for offset in range(days - 1, -1, -1):
        day = today - timedelta(days=offset)
        query = quote(f"repo:{owner}/{name} committer-date:{day.isoformat()}", safe="")
        try:
            payload = github_api_get(f"/search/commits?q={query}&per_page=1", token=token)
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as exc:
            logger.warning("main commit count for %s failed: %s", day.isoformat(), exc)
            counts.append((day.isoformat(), None))
            continue
        total = payload.get("total_count") if isinstance(payload, dict) else None
        counts.append((day.isoformat(), int(total) if total is not None else None))
    return counts


class _GitHubActionsLogsRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Drop Authorization on redirect off api.github.com (Azure log blobs reject Bearer)."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        orig_host = urllib.parse.urlparse(req.full_url).netloc
        new_host = urllib.parse.urlparse(newurl).netloc
        if orig_host == new_host:
            return urllib.request.Request(
                newurl,
                headers=dict(req.header_items()),
                method=req.get_method(),
            )
        clean = {
            header: value
            for header, value in req.header_items()
            if header.lower() != "authorization"
        }
        return urllib.request.Request(newurl, headers=clean, method=req.get_method())


def _github_actions_job_log_api_url(owner: str, name: str, job_id: int | str) -> str:
    return f"https://api.github.com/repos/{owner}/{name}/actions/jobs/{job_id}/logs"


def _open_github_actions_job_logs(request: urllib.request.Request, *, timeout: int = 60):
    opener = urllib.request.build_opener(_GitHubActionsLogsRedirectHandler())
    return opener.open(request, timeout=timeout)


def github_actions_job_log_text(
    job_id: int | str,
    *,
    repo: str,
    token: str,
    max_bytes: int = 512_000,
) -> str:
    """Download and concatenate text from a GitHub Actions job log archive."""
    owner, name = repo.split("/", 1)
    request = urllib.request.Request(
        _github_actions_job_log_api_url(owner, name, job_id),
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": GITHUB_API_VERSION,
        },
    )
    try:
        with _open_github_actions_job_logs(request, timeout=60) as response:
            raw = response.read(max_bytes + 1)
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as exc:
        logger.warning(
            "GitHub Actions job log download failed job_id=%s repo=%s: %s",
            job_id,
            repo,
            exc,
        )
        raise
    if raw.startswith(b"PK"):
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            return "\n".join(
                archive.read(info.filename).decode("utf-8", errors="replace")
                for info in archive.infolist()
                if info.filename.endswith(".txt")
            )
    return raw.decode("utf-8", errors="replace")


def _scheduled_commit_push_failures(
    *,
    repo: str,
    token: str,
    within_days: int = PUSH_RACE_WINDOW_DAYS,
) -> tuple[list[tuple[dict[str, Any], str, int | None]], int]:
    """Failed scheduled runs whose first failing step is commit or push."""
    owner, name = repo.split("/", 1)
    since = datetime.now(UTC) - timedelta(days=within_days)
    start = since.date().isoformat()
    end = datetime.now(UTC).date().isoformat()
    lost: list[tuple[dict[str, Any], str, int | None]] = []
    looked = 0
    page = 1
    stop = False
    while page <= 5 and looked < PUSH_RACE_RUN_CAP and not stop:
        payload = github_api_get(
            f"/repos/{owner}/{name}/actions/runs"
            f"?event=schedule&status=failure&per_page=100&page={page}"
            f"&created={start}..{end}",
            token=token,
        )
        batch = list((payload or {}).get("workflow_runs") or [])
        if not batch:
            break
        for row in batch:
            if not isinstance(row, dict):
                continue
            created = _parse_github_time(str(row.get("created_at") or ""))
            if created is not None and created < since:
                stop = True
                continue
            if str(row.get("conclusion") or "") != "failure":
                continue
            if str(row.get("event") or "") not in {"", "schedule"}:
                continue
            looked += 1
            if looked > PUSH_RACE_RUN_CAP:
                break
            run_id = row.get("id")
            if run_id is None:
                continue
            jobs = github_api_get(
                f"/repos/{owner}/{name}/actions/runs/{run_id}/jobs?per_page=100",
                token=token,
            )
            step_name = ""
            job_id: int | None = None
            for job in list((jobs or {}).get("jobs") or []):
                if not isinstance(job, dict):
                    continue
                for step in list(job.get("steps") or []):
                    if not isinstance(step, dict):
                        continue
                    if str(step.get("conclusion") or "") != "failure":
                        continue
                    candidate = str(step.get("name") or "")
                    if _is_commit_push_step(candidate):
                        step_name = candidate
                        raw_job = job.get("id")
                        job_id = int(raw_job) if raw_job is not None else None
                        break
                if step_name:
                    break
            if step_name:
                lost.append((row, step_name, job_id))
        if len(batch) < 100:
            break
        page += 1
    return lost, looked


def _push_race_workflow_key(row: dict[str, Any]) -> int | str | None:
    workflow_id = row.get("workflow_id")
    if workflow_id is not None:
        return int(workflow_id)
    path = str(row.get("path") or "").strip()
    return path or None


def _successful_run_created_times(
    *,
    owner: str,
    name: str,
    token: str,
    workflow_key: int | str,
    since: datetime,
    end: str,
) -> list[datetime]:
    """Success run start times for one workflow in the push-race window."""
    if isinstance(workflow_key, int):
        base = f"/repos/{owner}/{name}/actions/workflows/{workflow_key}/runs"
    else:
        wf_path = str(workflow_key).lstrip("/")
        if "/" in wf_path:
            wf_path = wf_path.rsplit("/", 1)[-1]
        if not wf_path.endswith(".yml"):
            return []
        base = f"/repos/{owner}/{name}/actions/workflows/{wf_path}/runs"
    times: list[datetime] = []
    page = 1
    while page <= 3:
        payload = github_api_get(
            f"{base}?status=success&per_page=100&page={page}&created={since.date().isoformat()}..{end}",
            token=token,
        )
        batch = list((payload or {}).get("workflow_runs") or [])
        if not batch:
            break
        for row in batch:
            if not isinstance(row, dict):
                continue
            if str(row.get("conclusion") or "") != "success":
                continue
            created = _parse_github_time(str(row.get("created_at") or ""))
            if created is not None and created >= since:
                times.append(created)
        if len(batch) < 100:
            break
        page += 1
    return times


def _partition_recovered_push_race_failures(
    lost: list[tuple[dict[str, Any], str, int | None]],
    *,
    repo: str,
    token: str,
    within_days: int = PUSH_RACE_WINDOW_DAYS,
) -> tuple[
    list[tuple[dict[str, Any], str, int | None]],
    list[tuple[dict[str, Any], str, int | None]],
]:
    """Split push-race failures recovered by a later success on the same workflow."""
    if not lost:
        return [], []
    owner, name = repo.split("/", 1)
    since = datetime.now(UTC) - timedelta(days=within_days)
    end = datetime.now(UTC).date().isoformat()
    keys = {_push_race_workflow_key(row) for row, _, _ in lost}
    keys.discard(None)
    success_by_key: dict[int | str, list[datetime]] = {}
    for key in keys:
        if key is None:
            continue
        success_by_key[key] = _successful_run_created_times(
            owner=owner,
            name=name,
            token=token,
            workflow_key=key,
            since=since,
            end=end,
        )
    unrecovered: list[tuple[dict[str, Any], str, int | None]] = []
    recovered: list[tuple[dict[str, Any], str, int | None]] = []
    for item in lost:
        row, step_name, job_id = item
        failure_at = _parse_github_time(str(row.get("created_at") or ""))
        key = _push_race_workflow_key(row)
        successes = success_by_key.get(key, []) if key is not None else []
        if failure_at is not None and any(ts > failure_at for ts in successes):
            recovered.append(item)
        else:
            unrecovered.append(item)
    return unrecovered, recovered


def _push_race_run_example(row: dict[str, Any], step_name: str) -> str:
    run_name = str(row.get("name") or row.get("display_title") or "run")
    run_id = row.get("id")
    return f"{run_name} #{run_id} ({step_name})"


def check_scheduled_push_race(
    *,
    repo: str | None = None,
    token: str | None = None,
    within_days: int = PUSH_RACE_WINDOW_DAYS,
) -> list[OpsFinding]:
    """Warn when a scheduled run's failing step is a commit or push.

    Counts those runs over the last 7 days and includes main commits per UTC
    day, so a push-race burst is visible next to the commit rate that caused it.
    """
    repo = repo or _github_repo()
    token = token or _github_token()
    if not repo or not token or "/" not in repo:
        return []
    owner, name = repo.split("/", 1)
    lost, looked = _scheduled_commit_push_failures(repo=repo, token=token, within_days=within_days)
    if not lost:
        return []
    unrecovered, recovered = _partition_recovered_push_race_failures(
        lost, repo=repo, token=token, within_days=within_days
    )
    if not unrecovered:
        return []
    day_counts = _commit_counts_by_day(owner, name, token=token, days=within_days)
    day_text = ", ".join(
        f"{day} {count if count is not None else '?'}" for day, count in day_counts
    )
    examples = [_push_race_run_example(row, step_name) for row, step_name, _ in unrecovered[:8]]
    recovered_clause = ""
    if recovered:
        recovered_examples = [
            _push_race_run_example(row, step_name) for row, step_name, _ in recovered[:6]
        ]
        recovered_clause = (
            f" {len(recovered)} older push-step failure(s) on the same workflow "
            f"recovered after a later success (not counted): "
            f"{'; '.join(recovered_examples)}."
        )
    extra = ""
    if looked >= PUSH_RACE_RUN_CAP:
        extra = f" Looked at the newest {PUSH_RACE_RUN_CAP} failed scheduled runs."
    summary = (
        f"{len(unrecovered)} scheduled run(s) in the last {within_days} days failed on a "
        f"commit/push step without a later success on the same workflow "
        f"({looked} scheduled failure(s) checked).{recovered_clause} "
        f"Main commits per UTC day: {day_text}. "
        f"Unrecovered examples: {'; '.join(examples)}.{extra}"
    )
    return [
        OpsFinding(
            severity="warn",
            category="workflows",
            title=PUSH_RACE_TITLE,
            summary=summary,
            auto_fixable=False,
        )
    ]


def check_scheduled_push_race_exhaustion(
    *,
    repo: str | None = None,
    token: str | None = None,
    within_days: int = PUSH_RACE_WINDOW_DAYS,
    log_sample_cap: int = 12,
) -> list[OpsFinding]:
    """Warn when scheduled commit/push steps exhausted their push-retry budget."""
    repo = repo or _github_repo()
    token = token or _github_token()
    if not repo or not token or "/" not in repo:
        return []
    lost, looked = _scheduled_commit_push_failures(repo=repo, token=token, within_days=within_days)
    if not lost:
        return []
    unrecovered, _recovered = _partition_recovered_push_race_failures(
        lost, repo=repo, token=token, within_days=within_days
    )
    if not unrecovered:
        return []
    exhausted: list[tuple[dict[str, Any], str]] = []
    for row, step_name, job_id in unrecovered[:log_sample_cap]:
        if job_id is None:
            continue
        try:
            text = github_actions_job_log_text(job_id, repo=repo, token=token)
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as exc:
            logger.warning("push-race exhaustion log read for job %s failed: %s", job_id, exc)
            continue
        if _PUSH_EXHAUSTION_LOG_RE.search(text):
            exhausted.append((row, step_name))
    if not exhausted:
        return []
    examples = []
    for row, step_name in exhausted[:8]:
        run_name = str(row.get("name") or row.get("display_title") or "run")
        run_id = row.get("id")
        examples.append(f"{run_name} #{run_id} ({step_name})")
    summary = (
        f"{len(exhausted)} scheduled run(s) in the last {within_days} days exhausted "
        f"commit/push retries on a moving main ({looked} scheduled failure(s) checked, "
        f"log tail read for up to {min(len(lost), log_sample_cap)}). "
        f"Examples: {'; '.join(examples)}."
    )
    return [
        OpsFinding(
            severity="warn",
            category="workflows",
            title=PUSH_RACE_EXHAUSTION_TITLE,
            summary=summary,
            auto_fixable=False,
        )
    ]


# Rollup findings with their own remediation loops — not generic ops-monitor drafts.
_OPS_SUPERVISED_DRAFT_SKIP_TITLES: frozenset[str] = frozenset({"Overnight auto-review"})


def _adjust_overnight_ops_finding(finding: OpsFinding) -> OpsFinding:
    """Observe-only overnight digest is informational; T1/T2 drafts run from the 02:45 pass."""
    from value_investor.overnight_auto_review import FINDING_TITLE, MODE_OBSERVE_ONLY

    if finding.title != FINDING_TITLE or finding.severity != "fail":
        return finding
    if f"Mode={MODE_OBSERVE_ONLY}" not in finding.summary:
        return finding
    return replace(finding, severity="warn")


def check_overnight_auto_review(data_dir: Path | None = None) -> list[OpsFinding]:
    from value_investor.overnight_auto_review import check_overnight_auto_review as _check

    return [
        _adjust_overnight_ops_finding(row) for row in _check(data_dir=Path(data_dir or "docs/data"))
    ]


def check_data_self_heal() -> list[OpsFinding]:
    """Loop health. Warns when a signature needs a human. Never auto-fixes itself."""
    from value_investor.data_self_heal import health_findings

    return [
        OpsFinding(
            severity=row["severity"],
            category=row["category"],
            title=row["title"],
            summary=row["summary"],
            auto_fixable=False,
        )
        for row in health_findings()
    ]


def collect_ops_findings(
    *,
    tasks_path: Path = COMMITTED_TASKS_PATH,
    health_log_path: Path = DEFAULT_HEALTH_LOG_PATH,
    latest_path: Path = DEFAULT_LATEST_PATH,
    open_prs: list[dict[str, Any]] | None = None,
    repo: str | None = None,
    token: str | None = None,
    eng_failures: list[dict[str, Any]] | None = None,
) -> tuple[list[OpsFinding], dict[str, Any], list[dict[str, Any]]]:
    """Run all detection checks without applying fixes."""
    findings: list[OpsFinding] = []
    findings.extend(_guarded_check(check_committed_json))
    findings.extend(_guarded_check(check_ci_pytest_durations))
    findings.extend(_guarded_check(check_committed_data_invariants))
    findings.extend(_guarded_check(check_committed_artifact_pairs))
    findings.extend(_guarded_check(check_ingest_health_log, health_log_path))
    findings.extend(_guarded_check(check_latest_bundle, latest_path))
    findings.extend(_guarded_check(check_ops_budget))
    findings.extend(_guarded_check(check_agent_token_usage))
    findings.extend(_guarded_check(check_memo_rememo_backlog))
    findings.extend(_guarded_check(check_buy_tier_flip_lag, latest_path=latest_path))
    findings.extend(_guarded_check(check_decision_input_inventory, latest_path=latest_path))
    findings.extend(_guarded_check(check_library_decision_input_inventory))
    findings.extend(_guarded_check(check_catalogue_decision_input_inventory))
    findings.extend(_guarded_check(check_p1_first_run_pin, latest_path=latest_path))
    findings.extend(_guarded_check(check_library_cold_dual_write))
    findings.extend(_guarded_check(check_universe_filing_archive_miss_rate))
    findings.extend(_guarded_check(check_universe_filing_archive_pack_bottleneck))
    findings.extend(_guarded_check(check_universe_filing_archive_auto_widen))
    findings.extend(_guarded_check(check_ingest_occupancy_mismatch))
    findings.extend(_guarded_check(check_ingest_lane_early_stop))
    findings.extend(_guarded_check(check_catalogue_explorer))
    findings.extend(_guarded_check(check_ingest_post_run_review, health_log_path=health_log_path))
    findings.extend(_guarded_check(check_shard_nav_fx_warp))
    findings.extend(_guarded_check(check_combined_tagged_learning))
    findings.extend(_guarded_check(check_track_statistics))
    findings.extend(_guarded_check(check_decision_review_significance_gate))
    findings.extend(_guarded_check(check_total_return_view))
    findings.extend(_guarded_check(check_hold_period_counterfactual))
    findings.extend(_guarded_check(check_post_sell_cue_digest))
    findings.extend(_guarded_check(check_post_sale_review_queue))
    # MFT first → L652 lenses consume lab episodes → lab learning strip joins both
    # → entry_blind binds lens summary.
    findings.extend(_guarded_check_observe_freeze("cue_consumer_mft", check_cue_consumer_mft))
    findings.extend(
        _guarded_check_observe_freeze("parallel_timing_lenses", check_parallel_timing_lenses)
    )
    findings.extend(_guarded_check(check_lab_learning_progress))
    findings.extend(_guarded_check(check_entry_blind_review_queue))
    findings.extend(_guarded_check(check_entry_news_polarity))
    findings.extend(_guarded_check(check_entry_revisit_review_queue))
    findings.extend(_guarded_check(check_vendor_per_share_rows))
    findings.extend(_guarded_check(check_annual_income_decline_gaps))
    findings.extend(_guarded_check(check_library_sector_earnings_growth_gaps))
    findings.extend(_guarded_check(check_annual_eps_sources))
    findings.extend(_guarded_check(check_source_host_health))
    findings.extend(_guarded_check(check_source_allowlist_reachability))
    findings.extend(_guarded_check(check_operating_decline_gate))
    findings.extend(_guarded_check(check_sector_headwind_gate))
    findings.extend(_guarded_check(check_strategy_book_memo_job))
    findings.extend(_guarded_check(check_memo_model_comparison))
    findings.extend(_guarded_check(check_strategy_book_observe))
    findings.extend(_guarded_check(check_complete_names))
    findings.extend(_guarded_check(check_complete_names_p1_ingest_pins))
    findings.extend(_guarded_check(check_complete_names_stalled_trace))
    findings.extend(_guarded_check(check_strategy_book_reviews))
    findings.extend(_guarded_check(check_strategy_book_review_pack))
    findings.extend(_guarded_check(check_strategy_book_sequential_bounds))
    findings.extend(_guarded_check(check_strategy_book_post_exit_counterfactual))
    findings.extend(_guarded_check(check_strategy_book_demo_mirror))
    findings.extend(_guarded_check(check_strategy_book_fx_rates))
    findings.extend(_guarded_check(check_strategy_book_proof))
    findings.extend(_guarded_check(check_strategy_book_fair_value))
    findings.extend(_guarded_check(check_eodhd_coverage))
    findings.extend(_guarded_check(check_strategy_book_uk_replay))
    findings.extend(_guarded_check(check_ch_failed_name_statements))
    findings.extend(_guarded_check(check_strategy_book_memo_free_shadow))
    findings.extend(_guarded_check(check_strategy_book_regime_wait_shadow))
    findings.extend(_guarded_check(check_strategy_book_memo_ranking_shadow))
    findings.extend(_guarded_check(check_memo_cited_sources))
    findings.extend(_guarded_check(check_strategy_book_slot_ranking_bench))
    findings.extend(_guarded_check(check_strategy_book_memo_calls))
    findings.extend(_guarded_check(check_strategy_book_leading_board))
    findings.extend(_guarded_check(check_strategy_book_candidate_counterfactual_ledger))
    findings.extend(_guarded_check(check_strategy_book_cash_limited_ftl_siblings))
    findings.extend(_guarded_check(check_strategy_book_idle_cash_tracker_twin))
    findings.extend(_guarded_check(check_strategy_book_memo_model_shadow))
    findings.extend(_guarded_check(check_n200_tech_timing_observe))
    findings.extend(_guarded_check(check_n201_value_mom_observe))
    findings.extend(_guarded_check(check_n210_ai_judgment_observe))
    findings.extend(_guarded_check(check_n206_plain_ey_observe))
    findings.extend(_guarded_check(check_n215_technical_veto_observe))
    findings.extend(_guarded_check(check_n215_reentry_observe))
    findings.extend(_guarded_check(check_two_lot_replay))
    findings.extend(_guarded_check(check_sec_companyfacts_coverage))
    findings.extend(_guarded_check(check_sec_filing_aligned_twin))
    findings.extend(_guarded_check(check_hkex_direct_coverage))
    findings.extend(_guarded_check(check_amf_direct_coverage))
    findings.extend(_guarded_check(check_cision_direct_coverage))
    findings.extend(_guarded_check(check_t212_catalogue_freshness))
    findings.extend(_guarded_check(check_chart_high_low_coverage))
    findings.extend(_guarded_check(check_lifecycle_maturity_trajectory))
    findings.extend(_guarded_check(check_ui_state_reconciliation))
    findings.extend(_guarded_check(check_gha_failure_triage))
    findings.extend(_guarded_check(check_agent_push_ruff_guard))
    findings.extend(_guarded_check(check_agent_push_merge_main_guard))
    findings.extend(_guarded_check(check_overnight_auto_review))
    findings.extend(_guarded_check(check_data_self_heal))
    findings.extend(_guarded_check(check_workflow_dispatch_queue))
    findings.extend(_guarded_check(check_cron_job_org_import_job_id_gaps))
    findings.extend(_guarded_check(check_euro_ingest_cron_primary_drift))
    findings.extend(_guarded_check(check_scheduled_push_race, repo=repo, token=token))
    findings.extend(_guarded_check(check_scheduled_push_race_exhaustion, repo=repo, token=token))
    findings.extend(_guarded_check(check_thin_memo_learning_gap))
    findings.extend(_guarded_check(check_missing_ir_allowlist_stall))
    findings.extend(_guarded_check(check_phase_b_producer_progress))
    findings.extend(_guarded_check(check_indicator_integrity))
    findings.extend(_guarded_check(check_backtest_history))
    findings.extend(_guarded_check(check_screen_premise_backtest))
    findings.extend(_guarded_check(check_historical_screen_replay))
    findings.extend(_guarded_check(check_strategy_book_us_rehearsal))
    findings.extend(_guarded_check(check_post_hsr_policy))
    findings.extend(_guarded_check(check_value_factor_base_rate))
    findings.extend(_guarded_check(check_assessment_scoreboard))
    findings.extend(_guarded_check(check_paper_learning_tracks))
    findings.extend(_guarded_check(check_unsettled_corporate_actions))
    findings.extend(_guarded_check(check_investor_yield))
    findings.extend(_guarded_check(check_paper_halt))
    findings.extend(_guarded_check(check_deferred_triggers))
    findings.extend(_guarded_check(check_daily_hub_relevance))
    findings.extend(_guarded_check(check_daily_hub_push_empty))

    engineering_findings, queue_status = check_engineering_queue(
        open_prs=open_prs,
        tasks_path=tasks_path,
        repo=repo,
        token=token,
    )
    engineering_findings.extend(
        _guarded_check(check_stale_open_prs, open_prs=open_prs, repo=repo, token=token)
    )
    engineering_findings.extend(
        _guarded_check(
            check_engineering_pr_ci_not_green,
            open_prs=open_prs,
            tasks_path=tasks_path,
            repo=repo,
            token=token,
        )
    )
    if eng_failures is None:
        eng_failures = recent_workflow_failures(
            ENGINEERING_AGENT_WORKFLOW,
            repo=repo,
            token=token,
            within_hours=6,
        )
    sync_findings, _sync_preview = check_engineering_sync(
        open_prs=open_prs,
        tasks_path=tasks_path,
        repo=repo,
        token=token,
        recent_agent_failures=eng_failures,
    )
    waste_findings = check_automation_waste(
        open_prs=open_prs,
        tasks_path=tasks_path,
        repo=repo,
        token=token,
        recent_agent_failures=eng_failures,
    )
    workflow_findings, workflow_checks = check_workflow_freshness(
        repo=repo,
        token=token,
        queue_status=queue_status,
    )
    findings.extend(workflow_findings)
    findings.extend(_guarded_check(check_workflow_run_health, repo=repo, token=token))
    findings.extend(_guarded_check(check_meta_workflow_failures, repo=repo, token=token))
    findings.extend(engineering_findings)
    findings.extend(sync_findings)
    findings.extend(waste_findings)
    from value_investor.ops_finding_lanes import finalize_ops_findings

    return finalize_ops_findings(findings), queue_status, workflow_checks


def run_ops_monitor(
    *,
    tasks_path: Path = COMMITTED_TASKS_PATH,
    health_log_path: Path = DEFAULT_HEALTH_LOG_PATH,
    latest_path: Path = DEFAULT_LATEST_PATH,
    status_path: Path = DEFAULT_STATUS_PATH,
    apply_fixes: bool = True,
    draft_tasks: bool = True,
    open_prs: list[dict[str, Any]] | None = None,
    repo: str | None = None,
    token: str | None = None,
) -> OpsMonitorReport:
    """Detect → safe auto-fix → re-verify → draft/email only remaining issues."""
    run_at = datetime.now(UTC).isoformat()
    traffic_stuck_snapshot: dict[str, Any] | None = None
    red_prs_triage_snapshot: dict[str, Any] | None = None

    if open_prs is None and _github_token():
        open_prs = list_open_pull_requests(repo=repo, token=token)

    eng_failures = recent_workflow_failures(
        ENGINEERING_AGENT_WORKFLOW,
        repo=repo,
        token=token,
        within_hours=6,
    )
    findings, queue_status, workflow_checks = collect_ops_findings(
        tasks_path=tasks_path,
        health_log_path=health_log_path,
        latest_path=latest_path,
        open_prs=open_prs,
        repo=repo,
        token=token,
        eng_failures=eng_failures,
    )

    auto_fixes = apply_auto_fixes(
        findings,
        tasks_path=tasks_path,
        health_log_path=health_log_path,
        open_prs=open_prs,
        repo=repo,
        token=token,
        apply=apply_fixes,
    )
    if apply_fixes:
        from value_investor.workflow_fix_authority import finalize_t1_dispatches_after_verify

        finalize_t1_dispatches_after_verify(
            findings,
            auto_fixes,
            repo_root=Path(__file__).resolve().parents[2],
        )

    sync_report = run_engineering_sync(
        tasks_path=tasks_path,
        open_prs=open_prs,
        recent_agent_failures=eng_failures,
        apply=apply_fixes,
        repo=repo,
        token=token,
    )
    for repair in sync_report.repairs:
        auto_fixes.append(repair)
    if sync_report.repairs:
        for finding in findings:
            if (
                finding.category == "engineering"
                and finding.auto_fixable
                and finding.title.startswith(
                    ("Engineering agent sync", "Engineering compile would")
                )
            ):
                finding.fixed = True
                finding.action_taken = "; ".join(
                    f"{row['action']}: {row['detail']}" for row in sync_report.repairs[:2]
                )

    # Heal → re-verify: re-run detection so overall/email reflect post-fix truth.
    if apply_fixes and auto_fixes:
        verified, queue_status, workflow_checks = collect_ops_findings(
            tasks_path=tasks_path,
            health_log_path=health_log_path,
            latest_path=latest_path,
            open_prs=open_prs,
            repo=repo,
            token=token,
            eng_failures=eng_failures,
        )
        findings = merge_healed_findings(findings, verified)
        # Immediate re-verify may still see age-based overdue before GitHub shows
        # the dispatched run as active — keep those findings healed.
        dispatched = {
            str(row.get("workflow") or "")
            for row in auto_fixes
            if row.get("action")
            in {
                "dispatch_overdue_workflow",
                "dispatch_lane_workflow",
                "dispatch_closes_refresh",
            }
            and row.get("workflow")
        }
        if dispatched:
            for finding in findings:
                if finding.fixed:
                    continue
                workflow_file = _workflow_file_for_overdue_title(finding.title)
                if workflow_file is None:
                    workflow_file = LANE_WORKFLOW_HEALS.get(finding.title)
                if workflow_file is None and finding.title == "Strategy book closes stale":
                    workflow_file = "strategy-book-forward.yml"
                if not workflow_file or workflow_file not in dispatched:
                    continue
                finding.fixed = True
                finding.auto_fixable = True
                finding.action_taken = f"dispatched {workflow_file} recovery run"

    try:
        from value_investor.project_traffic import (
            ACTION_STOP_AUTOMATION_WASTE,
            AUTOMATION_WASTE_REBURN_TITLE,
            QUEUE_MERGE_SYNC_FINDING_TITLE,
            run_project_traffic,
            traffic_stuck_snapshot_for_ops,
        )

        traffic_report = run_project_traffic(
            tasks_path=tasks_path,
            open_prs=open_prs,
            repo=repo,
            token=token,
            apply=apply_fixes,
            write_digest=True,
            recent_agent_failures=eng_failures,
        )
        traffic_stuck_snapshot = traffic_stuck_snapshot_for_ops(traffic_report)
        findings.extend(
            check_engineering_pr_ci_escalation(
                traffic_report=traffic_report,
                tasks_path=tasks_path,
            )
        )
        if traffic_report.queue_sync_fixed_ids and not traffic_report.queue_sync_remaining_ids:
            action = "project-traffic PM remediated queue merge sync: " + ", ".join(
                traffic_report.queue_sync_fixed_ids
            )
            auto_fixes.append(
                {
                    "action": "traffic_remediate_queue_merge_sync",
                    "detail": action,
                }
            )
            for finding in findings:
                if finding.title in {
                    QUEUE_MERGE_SYNC_FINDING_TITLE,
                } or finding.title.startswith("Orphaned pr_open"):
                    finding.fixed = True
                    finding.action_taken = action
        elif traffic_report.queue_sync_remaining_ids:
            remaining = ", ".join(traffic_report.queue_sync_remaining_ids)
            for finding in findings:
                if finding.title == QUEUE_MERGE_SYNC_FINDING_TITLE:
                    finding.fixed = False
                    finding.summary = (
                        f"PM remediation could not clear merge sync lag for: {remaining}. "
                        "Manual queue stamp / recover-queue required."
                    )
                    finding.action_taken = (
                        "project-traffic attempted recover_engineering_queue; lag remains"
                    )
            if not any(f.title == QUEUE_MERGE_SYNC_FINDING_TITLE for f in findings):
                findings.append(
                    OpsFinding(
                        severity="warn",
                        category="engineering",
                        title=QUEUE_MERGE_SYNC_FINDING_TITLE,
                        summary=(
                            f"PM remediation could not clear merge sync lag for: {remaining}."
                        ),
                        auto_fixable=False,
                        action_taken=(
                            "project-traffic attempted recover_engineering_queue; lag remains"
                        ),
                    )
                )
        waste_actions = [
            a
            for a in traffic_report.actions
            if a.kind == ACTION_STOP_AUTOMATION_WASTE and (a.applied or apply_fixes)
        ]
        if waste_actions:
            detail = "; ".join(a.detail for a in waste_actions)
            auto_fixes.append(
                {
                    "action": "traffic_stop_automation_waste",
                    "detail": detail,
                }
            )
            for finding in findings:
                if finding.title.startswith("Automation waste:") or finding.title in {
                    AUTOMATION_WASTE_REBURN_TITLE,
                }:
                    if finding.auto_fixable:
                        finding.fixed = True
                        finding.action_taken = detail
        if traffic_report.pause_active:
            stuck_n = len(traffic_report.stuck_prs)
            reasons = traffic_report.pause_reasons or (
                ["stuck_prs"] if stuck_n else ["traffic_hold"]
            )
            if stuck_n:
                summary = (
                    f"{stuck_n} stuck PR(s); reasons={reasons}. "
                    "New engineering-agent dispatch is held until CI/conflicts "
                    "clear (or automation-waste hold is lifted)."
                )
            else:
                summary = (
                    f"Dispatch pause still active (reasons={reasons}) but no stuck "
                    "monitored PRs on this run — project-traffic should resume on "
                    "the next controller pass unless automation-waste hold applies."
                )
            findings.append(
                OpsFinding(
                    severity="warn",
                    category="engineering",
                    title="Project traffic pause active",
                    summary=summary,
                    auto_fixable=False,
                )
            )
        for action in traffic_report.actions:
            if action.applied or action.kind in {
                "pause_dispatch",
                "resume_dispatch",
                "remediate_queue_merge_sync",
                "stop_automation_waste",
            }:
                auto_fixes.append(
                    {
                        "action": f"traffic_{action.kind}",
                        "detail": action.detail,
                        "pr_number": action.pr_number,
                        "branch": action.branch,
                    }
                )
    except Exception:  # noqa: BLE001 — traffic controller must not fail ops monitor
        logger.exception("project traffic controller failed")

    try:
        from value_investor.red_prs_triage import (
            check_red_prs_triage_finding,
            red_prs_triage_snapshot_for_ops,
            run_red_prs_triage,
        )

        triage_report = run_red_prs_triage(
            tasks_path=tasks_path,
            repo=repo or default_github_repo(),
            token=token,
            apply=apply_fixes,
        )
        red_prs_triage_snapshot = red_prs_triage_snapshot_for_ops(triage_report)
        triage_finding = check_red_prs_triage_finding(triage_report)
        if triage_finding is not None:
            findings.append(triage_finding)
        for action in triage_report.actions:
            auto_fixes.append(
                {
                    "action": "red_prs_triage",
                    "pr_number": action.get("pr_number"),
                    "detail": action.get("detail"),
                }
            )
    except Exception:  # noqa: BLE001 — triage must not fail ops monitor
        logger.exception("red PRs triage failed")

    email_deferred, email_defer_reasons = evaluate_email_deferral(findings, workflow_checks)

    drafted_ids: list[str] = []
    if draft_tasks and apply_fixes:
        # Do not mint ops tasks for findings that are still expected to clear today.
        from value_investor.ops_finding_lanes import LANE_OPS_WARNING, finding_lane

        draftable = [
            row
            for row in findings
            if not row.fixed
            and finding_lane(row) == LANE_OPS_WARNING
            and finding_email_defer_reason(row, workflow_checks=workflow_checks) is None
        ]
        drafted_ids = draft_ops_engineering_tasks(draftable, tasks_path=tasks_path)

        try:
            from value_investor.complete_names import draft_complete_names_improvement_task

            loop = draft_complete_names_improvement_task(tasks_path=tasks_path)
        except Exception:  # noqa: BLE001 — the data loop must not fail ops monitor
            logger.exception("complete-names improvement loop failed")
            loop = {}
        loop_events = list(loop.get("actions") or [])
        if not loop_events and loop.get("action") not in {None, "none"}:
            loop_events = [loop]
        for event in loop_events:
            action = str(event.get("action") or "")
            if action not in {"drafted", "improved", "escalated", "cleared_escalation"}:
                continue
            auto_fixes.append(
                {
                    "action": f"complete_names_{action}",
                    "detail": ", ".join(
                        f"{k}={v}" for k, v in event.items() if k not in {"action", "actions"}
                    ),
                }
            )
            if action == "drafted" and event.get("task_id"):
                drafted_ids = list(drafted_ids) + [str(event["task_id"])]

    if draft_tasks and apply_fixes:
        so_what_snapshot = apply_so_what_auto_queue(
            dry_run=False,
            tasks_path=tasks_path,
            latest_path=latest_path,
            artifacts_dir=Path("docs/data"),
            snapshot_path=Path("docs/data/so_what_closure.json"),
        )
        created = so_what_snapshot.get("created_tasks") or []
        if created:
            drafted_ids = list(drafted_ids) + [
                str(row.get("task_id") or "") for row in created if row.get("task_id")
            ]
            auto_fixes.append(
                {
                    "action": "so_what_auto_queue",
                    "detail": (
                        f"queued {len(created)} enforcement gap(s); "
                        f"human_gate="
                        f"{((so_what_snapshot.get('counts') or {}).get('human_gate') or 0)}"
                    ),
                }
            )

        from value_investor.idle_compile_backstop import run_idle_compile_backstop

        backstop = run_idle_compile_backstop(
            apply=True,
            tasks_path=tasks_path,
            output_dir=Path("output"),
            latest_path=latest_path,
        )
        compile_result = backstop.get("compile") or {}
        if backstop.get("applied") and int(compile_result.get("added_open_count") or 0) > 0:
            auto_fixes.append(
                {
                    "action": "idle_compile_backstop",
                    "detail": (
                        f"compiled {compile_result.get('added_open_count')} open task(s) from "
                        f"post-run plan: {', '.join(compile_result.get('added_open_task_ids') or [])}"
                    ),
                }
            )
            drafted_ids = list(drafted_ids) + list(compile_result.get("added_open_task_ids") or [])

        from value_investor.market_eng_gap_burndown import try_market_rotating_eng_gap_burndown

        burndown = try_market_rotating_eng_gap_burndown(
            apply=True,
            tasks_path=tasks_path,
        )
        if int(burndown.get("compiled_count") or 0) > 0:
            task_id = str(burndown.get("task_id") or "")
            auto_fixes.append(
                {
                    "action": "market_eng_gap_burndown",
                    "detail": (
                        f"{burndown.get('action')} for {burndown.get('market_id')} → {task_id}"
                    ),
                }
            )
            if task_id:
                drafted_ids = list(drafted_ids) + [task_id]

    dispatch = evaluate_engineering_dispatch(tasks_path=tasks_path, open_prs=open_prs)
    should_dispatch = dispatch.should_dispatch or sync_report.should_redispatch

    try:
        from value_investor.finding_families import (
            family_health_findings,
            handle_finding_families,
        )

        finding_rows = [row.to_dict() for row in findings]
        status_dir = Path(status_path).parent
        committed_status = Path(status_path).resolve() == DEFAULT_STATUS_PATH.resolve()
        handle_finding_families(
            finding_rows,
            log_path=status_dir / "self_heal_log.json",
            tasks_path=tasks_path,
            config_path=status_dir / "self_heal_config.json",
            data_dir=status_dir,
            apply=bool(apply_fixes and committed_status),
        )
        for row in family_health_findings(
            log_path=status_dir / "self_heal_log.json",
            config_path=status_dir / "self_heal_config.json",
        ):
            findings.append(
                OpsFinding(
                    severity=row["severity"],
                    category=row["category"],
                    title=row["title"],
                    summary=row["summary"],
                    auto_fixable=False,
                )
            )
    except Exception:  # noqa: BLE001 — family loop must not drop the ops report
        logger.exception("finding family loop failed")

    try:
        from value_investor.overnight_auto_review import FINDING_TITLE, run_overnight_auto_review

        _, _, overnight_finding = run_overnight_auto_review(
            data_dir=status_path.parent,
            repo=repo,
            token=token,
            findings=findings,
            apply_actions=False,
        )
        findings = [row for row in findings if row.title != FINDING_TITLE]
        findings.append(_adjust_overnight_ops_finding(overnight_finding))
    except Exception:  # noqa: BLE001 — digest must not fail the monitor
        logger.exception("overnight auto-review refresh failed")

    try:
        from value_investor.workflow_run_health_surfacing import refresh_workflow_run_health_hub

        refresh_workflow_run_health_hub(findings, data_dir=status_path.parent)
    except Exception:  # noqa: BLE001 — hub snapshot must not fail the monitor
        logger.exception("workflow_run_health hub refresh failed")

    report = OpsMonitorReport(
        run_at=run_at,
        overall=_overall_status(findings),
        findings=findings,
        auto_fixes=auto_fixes,
        drafted_task_ids=drafted_ids,
        workflow_checks=workflow_checks,
        queue_status=queue_status,
        should_dispatch_engineering=should_dispatch,
        email_deferred=email_deferred,
        email_defer_reasons=email_defer_reasons,
        traffic_stuck_snapshot=traffic_stuck_snapshot,
        red_prs_triage_snapshot=red_prs_triage_snapshot,
    )

    from value_investor.ops_status_store import write_ops_status_json

    write_ops_status_json(status_path, report.to_dict(), compact=False)

    try:
        from value_investor.ops_weekly_digest import refresh_ops_weekly_digest

        refresh_ops_weekly_digest(findings, run_at=run_at)
    except Exception:  # noqa: BLE001 — digest must not fail the monitor
        logger.exception("ops weekly digest refresh failed")

    from value_investor.backtest_health import run_backtest_health

    run_backtest_health(apply_repairs=False, status_path=BACKTEST_HEALTH_STATUS_PATH)

    try:
        from value_investor.queue_health import refresh_queue_health_ui

        refresh_queue_health_ui(open_prs=open_prs)
    except Exception:  # noqa: BLE001 — dashboard slice must not fail ops monitor
        pass

    try:
        from value_investor.human_task_cards import write_human_tasks_board

        write_human_tasks_board(data_dir=Path("docs/data"))
    except Exception:  # noqa: BLE001 — dashboard slice must not fail ops monitor
        pass

    try:
        from value_investor.daily_focus import write_daily_focus
        from value_investor.daily_hub_history import write_daily_hub_history
        from value_investor.ui_state_reconciliation import write_ui_state_reconciliation

        # Cap B may already have written during collect; refresh once more after
        # board rebuild so daily hub sees freshest human_tasks_board counts.
        write_ui_state_reconciliation(data_dir=Path("docs/data"))
        write_daily_focus(data_dir=Path("docs/data"))
        write_daily_hub_history(data_dir=Path("docs/data"))
    except Exception:  # noqa: BLE001 — dashboard slice must not fail ops monitor
        pass

    try:
        from value_investor.universe_filing_archive_status import (
            write_universe_filing_archive_status,
        )

        # Thin L521 Ops panel — hours-since + next-widen from last pack_run.
        write_universe_filing_archive_status()
    except Exception:  # noqa: BLE001 — status panel must not fail ops monitor
        pass

    return report


def append_monitor_log_entry(
    report: OpsMonitorReport,
    *,
    path: Path = DEFAULT_MONITOR_LOG_PATH,
    keep: int = MONITOR_LOG_KEEP,
) -> dict[str, Any]:
    path = Path(path)
    payload: dict[str, Any]
    if path.exists():
        try:
            payload = read_json(path)
        except (OSError, ValueError, TypeError):
            payload = {"entries": []}
    else:
        payload = {"entries": []}
    entries = list(payload.get("entries") or [])
    entries.append(
        {
            "run_at": report.run_at,
            "overall": report.overall,
            "finding_count": len(report.findings),
            "auto_fix_count": len(report.auto_fixes),
            "drafted_task_ids": report.drafted_task_ids,
            "should_dispatch_engineering": report.should_dispatch_engineering,
            "email_deferred": report.email_deferred,
            "email_defer_reasons": report.email_defer_reasons,
        }
    )
    payload["entries"] = entries[-max(1, int(keep)) :]
    payload["updated_at"] = datetime.now(UTC).isoformat()
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, payload, compact=False)
    return payload


def _workflow_freshness_visual(row: dict[str, Any]) -> dict[str, str]:
    """Email-safe colours for one workflow freshness row."""
    stale = bool(row.get("stale"))
    expected = bool(row.get("expected_today"))
    unresolved = int(row.get("unresolved_failures_12h") or 0)
    if stale and expected:
        return {"label": "STALE", "fg": "#9b2c2c", "bg": "#fde8e8", "border": "#e8b4b4"}
    if stale:
        return {"label": "STALE", "fg": "#8a6d00", "bg": "#fff8e6", "border": "#e6d18a"}
    if unresolved:
        return {"label": "FAILURES", "fg": "#8a6d00", "bg": "#fff8e6", "border": "#e6d18a"}
    if expected:
        return {"label": "OK", "fg": "#1b7f3a", "bg": "#e8f5ec", "border": "#b8dfc4"}
    return {"label": "OK", "fg": "#555555", "bg": "#f4f4f4", "border": "#dddddd"}


def _workflow_freshness_notes(row: dict[str, Any]) -> str:
    parts: list[str] = []
    if row.get("stale"):
        parts.append("overdue")
    elif (
        row.get("expected_today")
        and row.get("past_email_ready") is False
        and row.get("age_hours") is not None
        and row.get("max_age_hours") is not None
        and float(row["age_hours"]) > float(row["max_age_hours"])
    ):
        parts.append("awaiting scheduled slot")
    unresolved = int(row.get("unresolved_failures_12h") or 0)
    if unresolved:
        parts.append(f"{unresolved} unresolved failure(s)")
    if not row.get("expected_today"):
        parts.append("not scheduled today")
    return "; ".join(parts)


def format_workflow_freshness_html(rows: list[dict[str, Any]]) -> str:
    """Colour-coded workflow freshness table for ops-monitor email."""
    if not rows:
        return ""
    header = (
        "<table style='border-collapse:collapse;width:100%;font-size:13px;margin-top:8px'>"
        "<thead><tr style='background:#f0f0f0;text-align:left'>"
        "<th style='padding:6px 8px;border:1px solid #ddd'>Status</th>"
        "<th style='padding:6px 8px;border:1px solid #ddd'>Workflow</th>"
        "<th style='padding:6px 8px;border:1px solid #ddd'>Last success</th>"
        "<th style='padding:6px 8px;border:1px solid #ddd'>Age</th>"
        "<th style='padding:6px 8px;border:1px solid #ddd'>Limit</th>"
        "<th style='padding:6px 8px;border:1px solid #ddd'>Notes</th>"
        "</tr></thead><tbody>"
    )
    body_rows: list[str] = []
    for row in rows:
        visual = _workflow_freshness_visual(row)
        age = row.get("age_hours")
        age_text = f"{age}h" if age is not None else "—"
        if row.get("expected_today"):
            limit_text = f"{row.get('max_age_hours')}h"
        else:
            limit_text = "—"
        notes = _workflow_freshness_notes(row)
        notes_cell = notes or "—"
        last_at = row.get("last_success_at") or "never"
        body_rows.append(
            f"<tr style='background:{visual['bg']};color:#222'>"
            f"<td style='padding:6px 8px;border:1px solid {visual['border']};"
            f"font-weight:bold;color:{visual['fg']};white-space:nowrap'>{visual['label']}</td>"
            f"<td style='padding:6px 8px;border:1px solid {visual['border']}'>{row.get('name')}</td>"
            f"<td style='padding:6px 8px;border:1px solid {visual['border']};"
            f"font-family:monospace;font-size:12px'>{last_at}</td>"
            f"<td style='padding:6px 8px;border:1px solid {visual['border']}'>{age_text}</td>"
            f"<td style='padding:6px 8px;border:1px solid {visual['border']}'>{limit_text}</td>"
            f"<td style='padding:6px 8px;border:1px solid {visual['border']};color:#555'>"
            f"{notes_cell}</td></tr>"
        )
    return header + "".join(body_rows) + "</tbody></table>"


def format_ops_monitor_text(report: OpsMonitorReport) -> str:
    lines = [
        f"FTSE Ops Monitor — {report.run_at}",
        f"Overall: {report.overall.upper()}",
        "",
    ]
    if report.email_deferred:
        lines.append("EMAIL DEFERRED — waiting on today's remaining slots / recovery")
        lines.append("-" * 40)
        for reason in report.email_defer_reasons:
            lines.append(f"  • {reason}")
        lines.append("")
    from value_investor.workflow_run_health_surfacing import split_registry_open_and_fixed

    reg_open, reg_fixed = split_registry_open_and_fixed(report.findings)
    if reg_open or reg_fixed:
        lines.append("TIER-0 MAIN CI (workflow_run_health registry)")
        lines.append("-" * 40)
        if reg_open:
            lines.append("Still open:")
            for row in reg_open:
                lines.append(f"[{row.severity.upper()}] {row.title}")
                lines.append(f"  {row.summary}")
                lines.append("")
        if reg_fixed:
            lines.append("Fixed during this ops pass (registry may still show unresolved):")
            for row in reg_fixed:
                lines.append(f"[FIXED] {row.title}")
                lines.append(f"  {row.summary}")
                if row.action_taken:
                    lines.append(f"  Action: {row.action_taken}")
                lines.append("")
    needs = findings_needing_investigation(report.findings)
    observe = findings_observe_only_learning(report.findings)
    healed = [row for row in report.findings if row.fixed]
    if not report.findings:
        lines.append("No issues detected.")
    else:
        if needs:
            section = (
                "PENDING TODAY (email deferred)" if report.email_deferred else "NEEDS INVESTIGATION"
            )
            lines.append(section)
            lines.append("-" * 40)
            for row in needs:
                lines.append(f"[{row.severity.upper()}] {row.title}")
                lines.append(f"  {row.summary}")
                if row.action_taken:
                    lines.append(f"  Action: {row.action_taken}")
                lines.append(f"  Planned rectification: {_planned_rectification_line(row)}")
                lines.append("")
        if observe:
            lines.append("OBSERVE / LEARNING (no action)")
            lines.append("-" * 40)
            for row in observe:
                lines.append(f"[{row.severity.upper()}] {row.title}")
                lines.append(f"  {row.summary}")
                lines.append("")
        if healed:
            lines.append("HEALED (auto-fixed / recovery in flight)")
            lines.append("-" * 40)
            for row in healed:
                lines.append(f"[FIXED] {row.title}")
                lines.append(f"  {row.summary}")
                if row.action_taken:
                    lines.append(f"  Action: {row.action_taken}")
                lines.append("")
        if not needs and not healed:
            lines.append("No issues detected.")
    if report.auto_fixes:
        lines.append("AUTO-FIXES APPLIED")
        lines.append("-" * 40)
        for row in report.auto_fixes:
            lines.append(f"  • {row.get('action')}: {row.get('detail')}")
        lines.append("")
    try:
        from value_investor.engineering_narrow_merge import list_todays_engineering_merges

        merges_today = list_todays_engineering_merges()
    except Exception:  # noqa: BLE001 — email formatting must not crash the monitor
        merges_today = []
    if merges_today:
        lines.append("ENGINEERING MERGES TODAY (independent verify monitor)")
        lines.append("-" * 40)
        for row in merges_today:
            pr = row.get("pr_number")
            pr_bit = f"PR #{pr} " if pr else ""
            verified_label = "verified" if row.get("independently_verified") else "human"
            lines.append(
                f"  • [{row.get('merge_class')}/{verified_label}] {pr_bit}"
                f"{row.get('task_id')}: {row.get('title')}"
            )
        lines.append("")
    if report.drafted_task_ids:
        lines.append("DRAFTED ENGINEERING TASKS")
        lines.append("-" * 40)
        lines.append("  " + ", ".join(report.drafted_task_ids))
        lines.append("")
    if report.workflow_checks:
        lines.append("WORKFLOW FRESHNESS")
        lines.append("-" * 40)
        for row in report.workflow_checks:
            visual = _workflow_freshness_visual(row)
            flag = visual["label"]
            notes = _workflow_freshness_notes(row)
            age = row.get("age_hours")
            age_part = f", age {age}h" if age is not None else ""
            note_part = f" ({notes})" if notes else ""
            lines.append(
                f"  [{flag}] {row.get('name')}: last success "
                f"{row.get('last_success_at') or 'never'}{age_part}{note_part}"
            )
        lines.append("")
    if report.should_dispatch_engineering:
        lines.append("Engineering queue ready to dispatch the next supervised PR.")
    return "\n".join(lines).strip() + "\n"


def format_ops_monitor_html(report: OpsMonitorReport) -> str:
    severity_colors = {"fail": "#b33a3a", "warn": "#b8860b", "ok": "#1b7f3a"}
    needs = findings_needing_investigation(report.findings)
    observe = findings_observe_only_learning(report.findings)
    healed = [row for row in report.findings if row.fixed]
    from value_investor.workflow_run_health_surfacing import split_registry_open_and_fixed

    reg_open, reg_fixed = split_registry_open_and_fixed(report.findings)
    highlight_bits: list[str] = []
    if reg_open or reg_fixed:
        highlight_bits.append("<h3 style='color:#b33a3a'>Tier-0 main CI (registry)</h3>")
        if reg_open:
            open_lis = []
            for row in reg_open:
                open_lis.append(
                    "<li style='margin-bottom:12px;border-left:4px solid #b33a3a;"
                    "padding-left:10px'><strong style='color:#b33a3a'>OPEN</strong> "
                    f"{row.title}<br><span style='color:#555'>{row.summary}</span></li>"
                )
            highlight_bits.append(f"<p><strong>Still open</strong></p><ul>{''.join(open_lis)}</ul>")
        if reg_fixed:
            fixed_lis = []
            for row in reg_fixed:
                action = (
                    f"<br><span style='color:#666;font-size:12px'>Action: {row.action_taken}</span>"
                    if row.action_taken
                    else ""
                )
                fixed_lis.append(
                    "<li style='margin-bottom:12px;border-left:4px solid #1b7f3a;"
                    "padding-left:10px'><strong style='color:#1b7f3a'>FIXED THIS PASS</strong> "
                    f"{row.title}<br><span style='color:#555'>{row.summary}</span>{action}</li>"
                )
            highlight_bits.append(
                f"<p><strong>Fixed during this pass</strong></p><ul>{''.join(fixed_lis)}</ul>"
            )
    highlight_block = "".join(highlight_bits)
    needs_rows = []
    for row in needs:
        color = severity_colors.get(row.severity, "#333")
        action = (
            f"<br><span style='color:#666;font-size:12px'>Action: {row.action_taken}</span>"
            if row.action_taken
            else ""
        )
        planned = (
            "<br><span style='color:#666;font-size:12px'>"
            f"Planned rectification: {_planned_rectification_line(row)}</span>"
        )
        needs_rows.append(
            f"<li style='margin-bottom:10px'><strong style='color:{color}'>{row.severity.upper()}</strong> "
            f"{row.title}<br><span style='color:#555'>{row.summary}</span>{action}{planned}</li>"
        )
    healed_rows = []
    for row in healed:
        action = (
            f"<br><span style='color:#666;font-size:12px'>Action: {row.action_taken}</span>"
            if row.action_taken
            else ""
        )
        healed_rows.append(
            f"<li style='margin-bottom:10px'><strong style='color:{severity_colors['ok']}'>FIXED</strong> "
            f"{row.title}<br><span style='color:#555'>{row.summary}</span>{action}</li>"
        )
    fixes = "".join(
        f"<li>{item.get('action')}: {item.get('detail')}</li>" for item in report.auto_fixes
    )
    workflows = format_workflow_freshness_html(report.workflow_checks)
    needs_heading = (
        "Pending today (email deferred)" if report.email_deferred else "Needs investigation"
    )
    needs_block = (
        f"<h3>{needs_heading}</h3><ul>{''.join(needs_rows)}</ul>"
        if needs_rows
        else "<h3>Needs investigation</h3><ul><li>None — all detected issues were healed or suppressed.</li></ul>"
    )
    observe_rows = []
    for row in observe:
        color = severity_colors.get(row.severity, "#555")
        observe_rows.append(
            f"<li style='margin-bottom:8px'><strong style='color:{color}'>"
            f"{row.severity.upper()}</strong> {row.title}"
            f"<br><span style='color:#666;font-size:13px'>{row.summary}</span></li>"
        )
    observe_block = (
        "<h3>Observe / learning (no action)</h3>"
        "<p style='color:#666;font-size:13px'>Research replay and scoreboards — not backlog items.</p>"
        f"<ul>{''.join(observe_rows)}</ul>"
        if observe_rows
        else ""
    )
    healed_block = f"<h3>Healed</h3><ul>{''.join(healed_rows)}</ul>" if healed_rows else ""
    defer_block = ""
    if report.email_deferred:
        defer_items = "".join(f"<li>{reason}</li>" for reason in report.email_defer_reasons)
        defer_block = (
            "<h3>Email deferred</h3>"
            "<p>Waiting on today's remaining scheduled slots / in-flight recovery. "
            "Afternoon catch-up will email only if issues remain.</p>"
            f"<ul>{defer_items}</ul>"
        )
    try:
        from value_investor.engineering_narrow_merge import list_todays_engineering_merges

        merges_today = list_todays_engineering_merges()
    except Exception:  # noqa: BLE001
        merges_today = []
    if merges_today:
        merge_items = []
        for row in merges_today:
            pr = row.get("pr_number")
            pr_bit = f"PR #{pr} — " if pr else ""
            verified_label = "verified" if row.get("independently_verified") else "human"
            merge_items.append(
                "<li><code>"
                f"{row.get('merge_class')}/{verified_label}</code> {pr_bit}"
                f"{row.get('task_id')}: {row.get('title')}</li>"
            )
        merges_html = (
            "<h3>Engineering merges today (independent verify monitor)</h3>"
            f"<ul>{''.join(merge_items)}</ul>"
        )
    else:
        merges_html = ""
    return f"""<!DOCTYPE html>
<html><body style="font-family:Arial,sans-serif;color:#222;max-width:720px">
  <h2>FTSE Ops Monitor</h2>
  <p style="color:#666">{report.run_at}</p>
  <p><strong>Overall:</strong> {report.overall.upper()}</p>
  {defer_block}
  {highlight_block}
  {needs_block}
  {observe_block}
  {healed_block}
  {"<h3>Auto-fixes</h3><ul>" + fixes + "</ul>" if fixes else ""}
  {merges_html}
  {"<h3>Workflow freshness</h3>" + workflows if workflows else ""}
  {"<p><strong>Engineering queue ready</strong> for next supervised PR.</p>" if report.should_dispatch_engineering else ""}
</body></html>"""


def send_ops_weekly_digest_email(
    *,
    config: EmailConfig | None = None,
    now: datetime | None = None,
) -> bool:
    """Sunday fallback: email the weekly info digest when the bundle has not yet."""
    from value_investor.ops_weekly_digest import (
        format_ops_weekly_digest_html,
        format_ops_weekly_digest_text,
        load_ops_weekly_digest,
        mark_ops_weekly_digest_emailed,
        should_email_ops_weekly_digest,
    )

    digest = load_ops_weekly_digest()
    if not digest or not should_email_ops_weekly_digest(digest, now=now):
        return False
    now = now or datetime.now(UTC)
    week = digest.get("iso_week")
    subject = f"FTSE Ops Monitor — weekly info digest ({week})"
    text_body = format_ops_weekly_digest_text(digest)
    html_body = (
        "<html><body style='font-family:Arial,sans-serif'>"
        + format_ops_weekly_digest_html(digest)
        + "</body></html>"
    )
    config = config or EmailConfig.from_env()
    send_report_email(
        subject=subject,
        text_body=text_body,
        html_body=html_body,
        config=config,
    )
    mark_ops_weekly_digest_emailed(digest, now=now)
    return True


def send_ops_monitor_email(
    report: OpsMonitorReport,
    *,
    config: EmailConfig | None = None,
    only_if_not_ok: bool = True,
) -> bool:
    """Email only when unfixed warn/fail remain after heal/re-verify.

    Skips when overall is ok, or when every remaining finding is still expected to
    clear later today (pre-slot Sunday workflows, recovery in flight, etc.).
    Auto-fixes alone do not trigger email — healed issues stay in ops_status.json.

    Before SMTP, hands the same findings to project-traffic PM with the email body
    and a deterministic planned rectification (L397 thin handoff).
    """
    if only_if_not_ok and report.email_deferred:
        logger.info(
            "Ops monitor email deferred (%s reason(s)) — afternoon catch-up will re-check",
            len(report.email_defer_reasons),
        )
        return False
    if only_if_not_ok and report.overall == "ok":
        logger.info("Ops monitor OK after heal/re-verify — skipping email")
        return False
    config = config or EmailConfig.from_env()
    subject = f"FTSE Ops Monitor — {report.overall.upper()}"
    text_body = format_ops_monitor_text(report)
    html_body = format_ops_monitor_html(report)
    needs = findings_needing_investigation(report.findings)
    try:
        from value_investor.project_traffic import handoff_ops_monitor_email_to_pm

        handoff_ops_monitor_email_to_pm(
            findings=needs,
            email_subject=subject,
            email_text=text_body,
            email_html=html_body,
            drafted_task_ids=list(report.drafted_task_ids or []),
            apply=True,
        )
    except Exception:  # noqa: BLE001 — handoff must not block SMTP
        logger.exception("PM ops-email handoff failed")
    send_report_email(
        subject=subject,
        text_body=text_body,
        html_body=html_body,
        config=config,
    )
    return True
