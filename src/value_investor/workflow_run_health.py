"""Tier-0 workflow run health registry (PR1) + ops-monitor findings."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from value_investor.automation_status import WORKFLOW_SCHEDULES
from value_investor.storage import read_json, write_json
from value_investor.workflow_failure_classifier import classify_workflow_failure

logger = logging.getLogger(__name__)

STORE_FILENAME = "workflow_run_health.json"
STORE_SCHEMA_VERSION = 1

MAIN_WORKFLOW_FAILED_PREFIX = "Main workflow failed:"
WORKFLOW_FAILURE_STREAK_PREFIX = "Workflow failure streak:"
NIGHTLY_CI_RED_ON_MAIN_TITLE = "Nightly CI red on main"

# D5 tier-0 workflows (workflow file, automation_status key, fallback display name).
TIER_0_WORKFLOW_SPECS: tuple[tuple[str, str, str], ...] = (
    ("ci-main-nightly.yml", "ci_main_nightly", "CI Main Nightly"),
    ("ci-data-invariants.yml", "ci_data_invariants", "CI committed data invariants"),
    ("ops-monitor.yml", "ops_monitor", "FTSE Ops Monitor"),
    ("ingest-loop.yml", "ingest_loop", "FTSE Ingest Loop"),
    ("strategy-book-forward.yml", "strategy_book_forward", "Strategy book forward"),
)

STOPPED_RUN_CONCLUSIONS = frozenset({"failure", "timed_out", "action_required"})
FAILURE_STREAK_IDENTICAL_MIN = 2
FAILURE_STREAK_COUNT_MIN = 3
FAILURE_STREAK_HOURS = 24
FAILURE_BURST_HOURS = 6

MAX_API_CALLS_PER_PASS = 24
RUN_LIST_PER_PAGE = 20
MAX_LOG_FETCHES_PER_PASS = 5
OPS_MONITOR_FAILURE_JOB_CHECKS = 8
NIGHTLY_ROLLUP_SUMMARY_SUFFIX = (
    " Nightly CI red on main — use engineering queue / ci-fix; see workflow_run_health.json."
)


def tier0_display_name(key: str, fallback: str) -> str:
    schedule = WORKFLOW_SCHEDULES.get(key) or {}
    return str(schedule.get("name") or fallback)


def _parse_github_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _workflow_failure_actionable(run: dict[str, Any]) -> bool:
    event = str(run.get("event") or "")
    branch = str(run.get("head_branch") or "")
    if event == "push" and branch != "main":
        return False
    return True


def _filter_unresolved_failures(
    failures: list[dict[str, Any]],
    last_success_at: datetime | None,
) -> list[dict[str, Any]]:
    if last_success_at is None:
        return list(failures)
    out: list[dict[str, Any]] = []
    for row in failures:
        run_at = _parse_github_time(str(row.get("created_at") or ""))
        if run_at is None or run_at > last_success_at:
            out.append(row)
    return out


class _ApiBudget:
    def __init__(self, *, limit: int = MAX_API_CALLS_PER_PASS) -> None:
        self.limit = limit
        self.used = 0

    def get(
        self,
        path: str,
        *,
        token: str,
        api_get: Callable[..., Any],
    ) -> Any:
        if self.used >= self.limit:
            raise RuntimeError(f"github api budget exhausted ({self.limit})")
        self.used += 1
        return api_get(path, token=token)


def fetch_workflow_run_list(
    workflow_file: str,
    *,
    repo: str,
    token: str,
    budget: _ApiBudget,
    api_get: Callable[..., Any],
    per_page: int = RUN_LIST_PER_PAGE,
) -> list[dict[str, Any]]:
    owner, name = repo.split("/", 1)
    path = (
        f"/repos/{owner}/{name}/actions/workflows/{workflow_file}/runs"
        f"?per_page={per_page}&branch=main"
    )
    payload = budget.get(path, token=token, api_get=api_get)
    return [
        row for row in list((payload or {}).get("workflow_runs") or []) if isinstance(row, dict)
    ]


def _latest_success(
    runs: list[dict[str, Any]],
    *,
    workflow_file: str = "",
    repo: str | None = None,
    token: str | None = None,
    budget: _ApiBudget | None = None,
    api_get: Callable[..., Any] | None = None,
) -> tuple[dict[str, Any] | None, datetime | None]:
    from value_investor.workflow_failure_classifier import (
        OPS_MONITOR_WORKFLOW,
        STOPPED_RUN_CONCLUSIONS_FOR_ALIVE,
        run_counts_as_workflow_schedule_success,
    )

    failure_job_checks = 0
    for row in runs:
        if not _workflow_failure_actionable(row):
            continue
        created = _parse_github_time(str(row.get("created_at") or ""))
        if created is None:
            continue
        conclusion = str(row.get("conclusion") or "")
        jobs: list[dict[str, Any]] | None = None
        if (
            workflow_file == OPS_MONITOR_WORKFLOW
            and conclusion in STOPPED_RUN_CONCLUSIONS_FOR_ALIVE
            and budget is not None
            and api_get is not None
            and repo
            and token
        ):
            if failure_job_checks >= OPS_MONITOR_FAILURE_JOB_CHECKS:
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
                    api_get=api_get,
                )
            except RuntimeError:
                continue
        if run_counts_as_workflow_schedule_success(workflow_file, row, run_jobs=jobs):
            return row, created
    return None, None


def _failures_within(
    runs: list[dict[str, Any]],
    *,
    now: datetime,
    within_hours: int,
) -> list[dict[str, Any]]:
    cutoff = now - timedelta(hours=within_hours)
    failures: list[dict[str, Any]] = []
    for row in runs:
        if not _workflow_failure_actionable(row):
            continue
        conclusion = str(row.get("conclusion") or "")
        if conclusion not in STOPPED_RUN_CONCLUSIONS:
            continue
        created = _parse_github_time(str(row.get("created_at") or ""))
        if created is None or created < cutoff:
            continue
        failures.append(row)
    return failures


def fetch_run_jobs(
    run_id: int | str,
    *,
    repo: str,
    token: str,
    budget: _ApiBudget,
    api_get: Callable[..., Any],
) -> list[dict[str, Any]]:
    owner, name = repo.split("/", 1)
    jobs_path = f"/repos/{owner}/{name}/actions/runs/{run_id}/jobs?per_page=20"
    payload = budget.get(jobs_path, token=token, api_get=api_get)
    return [job for job in list((payload or {}).get("jobs") or []) if isinstance(job, dict)]


def fetch_run_jobs_and_log(
    run_id: int | str,
    *,
    repo: str,
    token: str,
    budget: _ApiBudget,
    api_get: Callable[..., Any],
    job_log_text: Callable[..., str],
    max_bytes: int = 48_000,
) -> tuple[list[dict[str, Any]], str]:
    jobs = fetch_run_jobs(run_id, repo=repo, token=token, budget=budget, api_get=api_get)
    log_text = ""
    for job in jobs:
        if str(job.get("conclusion") or "") != "failure":
            continue
        job_id = job.get("id")
        if job_id is None:
            continue
        try:
            text = job_log_text(int(job_id), repo=repo, token=token, max_bytes=max_bytes)
            if text:
                log_text = text
                break
        except OSError as exc:
            logger.warning("workflow_run_health log fetch failed run=%s: %s", run_id, exc)
    return jobs, log_text


def _exclude_ops_monitor_findings_exit_failures(
    workflow_file: str,
    failures: list[dict[str, Any]],
    *,
    repo: str,
    token: str,
    budget: _ApiBudget,
    api_get: Callable[..., Any],
) -> list[dict[str, Any]]:
    from value_investor.workflow_failure_classifier import (
        OPS_MONITOR_WORKFLOW,
        is_ops_monitor_findings_exit_run,
    )

    if workflow_file != OPS_MONITOR_WORKFLOW or not failures:
        return failures
    kept: list[dict[str, Any]] = []
    checked = 0
    for row in failures:
        if checked >= OPS_MONITOR_FAILURE_JOB_CHECKS:
            kept.append(row)
            continue
        checked += 1
        run_id = row.get("id")
        if run_id is None:
            kept.append(row)
            continue
        try:
            jobs = fetch_run_jobs(run_id, repo=repo, token=token, budget=budget, api_get=api_get)
        except RuntimeError:
            kept.append(row)
            continue
        if is_ops_monitor_findings_exit_run(jobs):
            continue
        kept.append(row)
    return kept


def build_tier0_registry(
    *,
    repo: str | None,
    token: str | None,
    now: datetime | None = None,
    api_get: Callable[..., Any] | None = None,
    job_log_text: Callable[..., str] | None = None,
) -> tuple[dict[str, Any], dict[str, list[dict[str, Any]]]]:
    """One GH API pass per tier-0 workflow (bounded)."""
    from value_investor.ops_monitor import github_actions_job_log_text, github_api_get

    now = now or datetime.now(UTC)
    api_get = api_get or github_api_get
    job_log_text = job_log_text or github_actions_job_log_text
    budget = _ApiBudget()

    if not repo or not token:
        return (
            {
                "schema_version": STORE_SCHEMA_VERSION,
                "generated_at": now.isoformat(),
                "skipped": "missing_github_credentials",
                "api_calls_used": 0,
                "workflows": {},
            },
            {},
        )

    workflows_out: dict[str, Any] = {}
    raw_failures: dict[str, list[dict[str, Any]]] = {}
    log_fetches = 0

    for workflow_file, key, fallback_name in TIER_0_WORKFLOW_SPECS:
        display = tier0_display_name(key, fallback_name)
        try:
            runs = fetch_workflow_run_list(
                workflow_file, repo=repo, token=token, budget=budget, api_get=api_get
            )
        except (OSError, RuntimeError) as exc:
            logger.warning("workflow_run_health list failed %s: %s", workflow_file, exc)
            workflows_out[workflow_file] = {
                "name": display,
                "error": str(exc)[:200],
            }
            continue

        last_success, last_success_at = _latest_success(
            runs,
            workflow_file=workflow_file,
            repo=repo,
            token=token,
            budget=budget,
            api_get=api_get,
        )
        failures_24h = _failures_within(runs, now=now, within_hours=FAILURE_STREAK_HOURS)
        failures_6h = _failures_within(runs, now=now, within_hours=FAILURE_BURST_HOURS)
        failures_24h = _exclude_ops_monitor_findings_exit_failures(
            workflow_file,
            failures_24h,
            repo=repo,
            token=token,
            budget=budget,
            api_get=api_get,
        )
        failures_6h = _exclude_ops_monitor_findings_exit_failures(
            workflow_file,
            failures_6h,
            repo=repo,
            token=token,
            budget=budget,
            api_get=api_get,
        )
        unresolved = _filter_unresolved_failures(failures_24h, last_success_at)
        raw_failures[workflow_file] = unresolved

        latest_row: dict[str, Any] | None = unresolved[0] if unresolved else None
        log_excerpt = ""
        run_jobs: list[dict[str, Any]] = []
        classification: dict[str, Any] | None = None
        if latest_row and log_fetches < MAX_LOG_FETCHES_PER_PASS:
            try:
                run_jobs, log_excerpt = fetch_run_jobs_and_log(
                    latest_row.get("id"),
                    repo=repo,
                    token=token,
                    budget=budget,
                    api_get=api_get,
                    job_log_text=job_log_text,
                )
                log_fetches += 1
            except RuntimeError:
                log_excerpt = ""
                run_jobs = []
            classification = classify_workflow_failure(
                workflow_file,
                log_excerpt,
                run_id=latest_row.get("id"),
                run_conclusion=str(latest_row.get("conclusion") or ""),
                run_jobs=run_jobs,
            )

        sig_key = (classification or {}).get("signature_key")
        unresolved_with_same_sig = (
            len(unresolved)
            if sig_key and sig_key != "unknown" and len(unresolved) >= FAILURE_STREAK_IDENTICAL_MIN
            else 0
        )
        identical_streak = unresolved_with_same_sig

        workflows_out[workflow_file] = {
            "name": display,
            "key": key,
            "last_success_at": last_success_at.isoformat() if last_success_at else None,
            "last_success_run_id": (last_success or {}).get("id"),
            "unresolved_failures": len(unresolved),
            "failures_24h": len(failures_24h),
            "failures_6h": len(failures_6h),
            "latest_failure_run_id": latest_row.get("id") if latest_row else None,
            "latest_failure_url": latest_row.get("html_url") if latest_row else None,
            "rca_class": (classification or {}).get("rca_class"),
            "signature_key": (classification or {}).get("signature_key"),
            "identical_signature_streak": identical_streak,
            "dispatch_kind": (classification or {}).get("dispatch_kind"),
            "log_excerpt": (log_excerpt or "")[:4000] if log_excerpt else "",
        }

    store = {
        "schema_version": STORE_SCHEMA_VERSION,
        "generated_at": now.isoformat(),
        "api_calls_used": budget.used,
        "log_fetches": log_fetches,
        "workflows": workflows_out,
    }
    return store, raw_failures


def load_workflow_run_health(data_dir: Path | None = None) -> dict[str, Any]:
    root = Path(data_dir or Path("docs/data"))
    path = root / STORE_FILENAME
    if not path.is_file():
        return {}
    try:
        payload = read_json(path)
    except (OSError, ValueError, TypeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def write_workflow_run_health(store: dict[str, Any], data_dir: Path | None = None) -> Path:
    root = Path(data_dir or Path("docs/data"))
    path = root / STORE_FILENAME
    write_json(path, store)
    return path


def _main_workflow_failed_title(display_name: str) -> str:
    return f"{MAIN_WORKFLOW_FAILED_PREFIX} {display_name}"


def _workflow_failure_streak_title(display_name: str) -> str:
    return f"{WORKFLOW_FAILURE_STREAK_PREFIX} {display_name}"


def check_workflow_run_health(
    *,
    repo: str | None = None,
    token: str | None = None,
    data_dir: Path | None = None,
    now: datetime | None = None,
    api_get: Callable[..., Any] | None = None,
    job_log_text: Callable[..., str] | None = None,
    active_runs: Callable[[str], list[dict[str, Any]]] | None = None,
) -> list[Any]:
    """Ops-monitor check: tier-0 main failures, streaks, nightly rollup."""
    from value_investor.ops_monitor import OpsFinding, _github_repo, _github_token

    repo = repo or _github_repo()
    token = token or _github_token()
    now = now or datetime.now(UTC)
    data_dir = Path(data_dir or Path("docs/data"))

    store, _raw = build_tier0_registry(
        repo=repo,
        token=token,
        now=now,
        api_get=api_get,
        job_log_text=job_log_text,
    )
    write_workflow_run_health(store, data_dir=data_dir)

    if store.get("skipped"):
        return [
            OpsFinding(
                severity="warn",
                category="workflows",
                title="GitHub workflow checks skipped",
                summary=str(store.get("skipped")),
            )
        ]

    findings: list[OpsFinding] = []
    active_runs_fn = active_runs
    if active_runs_fn is None:
        from value_investor.ops_monitor import active_workflow_runs

        active_runs_fn = lambda wf: active_workflow_runs(wf, repo=repo, token=token)  # noqa: E731

    for workflow_file, row in (store.get("workflows") or {}).items():
        if not isinstance(row, dict):
            continue
        display = str(row.get("name") or workflow_file)
        unresolved = int(row.get("unresolved_failures") or 0)
        if unresolved <= 0:
            continue

        run_url = row.get("latest_failure_url") or ""
        rca = row.get("rca_class") or "unknown"
        sig = row.get("signature_key") or "unknown"
        summary = (
            f"{unresolved} unresolved main failure(s) since last success; "
            f"latest run {row.get('latest_failure_run_id')} rca={rca} signature={sig}."
        )
        if workflow_file == "ci-main-nightly.yml":
            summary += NIGHTLY_ROLLUP_SUMMARY_SUFFIX
        if run_url:
            summary += f" {run_url}"

        fail_finding = OpsFinding(
            severity="fail",
            category="workflows",
            title=_main_workflow_failed_title(display),
            summary=summary,
            auto_fixable=False,
            email_highlight=True,
        )
        in_flight = active_runs_fn(workflow_file)
        if in_flight:
            fail_finding.fixed = True
            fail_finding.action_taken = (
                f"Recovery run in flight (#{in_flight[0].get('id')}); "
                "tier-0 fail retained for registry"
            )
        findings.append(fail_finding)

        identical = int(row.get("identical_signature_streak") or 0)
        failures_6h = int(row.get("failures_6h") or 0)
        streak = (
            identical >= FAILURE_STREAK_IDENTICAL_MIN or failures_6h >= FAILURE_STREAK_COUNT_MIN
        )
        if streak:
            streak_summary = (
                f"identical_signature_streak={identical} (24h), failures_6h={failures_6h}; "
                f"rca={rca} signature={sig}."
            )
            if run_url:
                streak_summary += f" {run_url}"
            findings.append(
                OpsFinding(
                    severity="fail",
                    category="workflows",
                    title=_workflow_failure_streak_title(display),
                    summary=streak_summary,
                    auto_fixable=False,
                    email_highlight=True,
                )
            )

    return findings


__all__ = [
    "MAIN_WORKFLOW_FAILED_PREFIX",
    "NIGHTLY_CI_RED_ON_MAIN_TITLE",
    "STORE_FILENAME",
    "TIER_0_WORKFLOW_SPECS",
    "WORKFLOW_FAILURE_STREAK_PREFIX",
    "build_tier0_registry",
    "check_workflow_run_health",
    "load_workflow_run_health",
    "write_workflow_run_health",
]
