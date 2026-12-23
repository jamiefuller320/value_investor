"""Overnight GitHub Actions review — snapshot, digest, and (later) rectification tiers.

PR1: observe-only classification and Daily hub digest. Rectification hooks are
stubbed with ``mode=observe_only``.
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from value_investor.data_self_heal import choose_playbook, workflow_lane
from value_investor.ops_monitor import (
    OpsFinding,
    _parse_github_time,
    github_api_get,
    workflow_failure_actionable,
)
from value_investor.storage import read_json, write_json
from value_investor.ui_state_reconciliation import local_date_for_timezone
from value_investor.workflow_failure_tasks import classify_workflow_failure

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
DEFAULT_TIMEZONE = "Europe/London"
WINDOW_LOCAL_START_HOUR = 18
DEFAULT_DATA_DIR = Path("docs/data")
SNAPSHOT_FILENAME = "overnight_gha_snapshot.json"
DIGEST_FILENAME = "morning_digest.json"
FINDING_TITLE = "Overnight auto-review"
MAX_RUNS = 200
MAX_FAILURE_LOG_RUNS = 8
FAILURE_CONCLUSIONS = frozenset({"failure", "timed_out", "cancelled", "action_required"})
MODE_OBSERVE_ONLY = "observe_only"

_PYTEST_FAIL_RE = re.compile(r"FAILED tests/", re.I)


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _iso(when: datetime) -> str:
    return when.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _workflow_file_from_run(run: dict[str, Any]) -> str:
    path = str(run.get("path") or "")
    if path.startswith(".github/workflows/"):
        return path.removeprefix(".github/workflows/")
    name = str(run.get("name") or "")
    from value_investor.data_self_heal import file_for_display_name

    return file_for_display_name(name) or ""


def overnight_window_start(
    now: datetime | None = None,
    *,
    timezone: str = DEFAULT_TIMEZONE,
) -> datetime:
    """Previous calendar evening 18:00 in operator TZ, as UTC."""
    now = now or _utcnow()
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    tz = ZoneInfo(timezone)
    local = now.astimezone(tz)
    anchor = datetime.combine(local.date(), time(WINDOW_LOCAL_START_HOUR, 0), tzinfo=tz)
    if local < anchor:
        anchor -= timedelta(days=1)
    return anchor.astimezone(UTC)


def _github_repo_token(
    repo: str | None,
    token: str | None,
) -> tuple[str | None, str | None]:
    import os

    repo = repo or os.environ.get("GITHUB_REPOSITORY")
    token = token or os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    return repo, token


def _fetch_job_log_excerpt(
    run_id: int | str,
    *,
    repo: str,
    token: str,
    max_bytes: int = 64_000,
) -> str:
    from value_investor.ops_monitor import _download_job_log_text

    owner, name = repo.split("/", 1)
    jobs = github_api_get(
        f"/repos/{owner}/{name}/actions/runs/{run_id}/jobs?per_page=30",
        token=token,
    )
    for job in list((jobs or {}).get("jobs") or []):
        if str(job.get("conclusion") or "") != "failure":
            continue
        job_id = job.get("id")
        if job_id is None:
            continue
        try:
            return _download_job_log_text(job_id, repo=repo, token=token, max_bytes=max_bytes)
        except OSError as exc:
            logger.debug("job log fetch failed run=%s job=%s: %s", run_id, job_id, exc)
    return ""


def fetch_overnight_workflow_runs(
    *,
    repo: str | None = None,
    token: str | None = None,
    window_start: datetime,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """List main-branch workflow runs since *window_start* (newest first, capped)."""
    repo, token = _github_repo_token(repo, token)
    if not repo or not token or "/" not in repo:
        return []
    now = now or _utcnow()
    owner, name = repo.split("/", 1)
    collected: list[dict[str, Any]] = []
    page = 1
    stop = False
    while page <= 5 and len(collected) < MAX_RUNS and not stop:
        payload = github_api_get(
            f"/repos/{owner}/{name}/actions/runs?branch=main&per_page=100&page={page}",
            token=token,
        )
        batch = list((payload or {}).get("workflow_runs") or [])
        if not batch:
            break
        for row in batch:
            if not isinstance(row, dict):
                continue
            created = _parse_github_time(str(row.get("created_at") or ""))
            if created is not None and created < window_start:
                stop = True
                break
            if created is not None and created > now:
                continue
            if not workflow_failure_actionable(row):
                continue
            collected.append(row)
            if len(collected) >= MAX_RUNS:
                break
        if len(batch) < 100:
            break
        page += 1
    return collected


def _suggest_route(
    *,
    workflow_file: str,
    lane: str,
    conclusion: str,
    log_text: str,
) -> dict[str, str]:
    """Observe-only planner label (PR1); execution deferred to PR2–PR3."""
    if conclusion not in FAILURE_CONCLUSIONS:
        return {"tier": "none", "action": "none", "reason": "not a failure"}
    signature = {
        "workflow": workflow_file,
        "error_line": (log_text.splitlines()[-1] if log_text else "")[:500],
        "normalized_error": log_text[:500],
    }
    playbook = choose_playbook(signature, kind="failure", log_text=log_text)
    if playbook:
        return {
            "tier": "T0",
            "action": f"playbook:{playbook}",
            "reason": "transient or missed-slot playbook (PR2)",
        }
    if workflow_file == "ci-main-nightly.yml" and _PYTEST_FAIL_RE.search(log_text):
        if "live_network" in log_text.lower() or "has_fetchable_ir" in log_text:
            return {
                "tier": "T0",
                "action": "live_network_rerun_once",
                "reason": "one nightly rerun then hub (PR2)",
            }
        return {
            "tier": "T1",
            "action": "ci_fix_draft",
            "reason": "pytest failure → draft-ci-fix path (PR3)",
        }
    classification = classify_workflow_failure(workflow_file, log_text)
    action = str(classification.get("action") or "ignore")
    if action == "hub":
        return {
            "tier": "T3",
            "action": "daily_hub",
            "reason": str(classification.get("proposed_solution") or "")[:200],
        }
    if action == "draft":
        if lane == "meta":
            return {
                "tier": "T1",
                "action": "narrow_eng_fix",
                "reason": "allow_meta_narrow_fix when policy on (PR3)",
            }
        if lane == "data":
            return {
                "tier": "T1",
                "action": "data_self_heal",
                "reason": "data lane eng + auto-merge when narrow (PR3)",
            }
        return {
            "tier": "T2",
            "action": "supervised_draft",
            "reason": "strategy or broad scope (PR3)",
        }
    if action == "ignore":
        return {
            "tier": "T3",
            "action": "ignore",
            "reason": str(classification.get("proposed_solution") or "flake/skip")[:200],
        }
    return {"tier": "T3", "action": "observe", "reason": "unclassified"}


def classify_run_row(
    run: dict[str, Any],
    *,
    log_text: str = "",
) -> dict[str, Any]:
    workflow_file = _workflow_file_from_run(run)
    lane = workflow_lane(workflow_file) if workflow_file else "unclassified"
    conclusion = str(run.get("conclusion") or "")
    route = _suggest_route(
        workflow_file=workflow_file,
        lane=lane,
        conclusion=conclusion,
        log_text=log_text,
    )
    return {
        "run_id": run.get("id"),
        "run_url": run.get("html_url"),
        "workflow_file": workflow_file,
        "workflow_name": run.get("name"),
        "event": run.get("event"),
        "conclusion": conclusion,
        "created_at": run.get("created_at"),
        "lane": lane,
        "suggested_tier": route["tier"],
        "suggested_action": route["action"],
        "suggested_reason": route["reason"],
    }


def build_overnight_gha_snapshot(
    *,
    data_dir: Path | None = None,
    repo: str | None = None,
    token: str | None = None,
    now: datetime | None = None,
    timezone: str = DEFAULT_TIMEZONE,
    fetch_logs: bool = True,
) -> dict[str, Any]:
    data_dir = Path(data_dir or DEFAULT_DATA_DIR)
    now = now or _utcnow()
    start = overnight_window_start(now, timezone=timezone)
    repo, token = _github_repo_token(repo, token)
    runs = fetch_overnight_workflow_runs(
        repo=repo,
        token=token,
        window_start=start,
        now=now,
    )
    failures = [r for r in runs if str(r.get("conclusion") or "") in FAILURE_CONCLUSIONS]
    log_fetches = 0
    rows: list[dict[str, Any]] = []
    for run in runs:
        log_text = ""
        conclusion = str(run.get("conclusion") or "")
        if (
            fetch_logs
            and repo
            and token
            and conclusion in FAILURE_CONCLUSIONS
            and log_fetches < MAX_FAILURE_LOG_RUNS
        ):
            run_id = run.get("id")
            if run_id is not None:
                log_text = _fetch_job_log_excerpt(run_id, repo=repo, token=token)
                log_fetches += 1
        rows.append(classify_run_row(run, log_text=log_text))

    scheduled = sum(1 for r in runs if str(r.get("event") or "") == "schedule")
    by_lane: dict[str, int] = {}
    by_tier: dict[str, int] = {}
    for row in rows:
        if str(row.get("conclusion") or "") not in FAILURE_CONCLUSIONS:
            continue
        lane = str(row.get("lane") or "unknown")
        by_lane[lane] = by_lane.get(lane, 0) + 1
        tier = str(row.get("suggested_tier") or "T3")
        by_tier[tier] = by_tier.get(tier, 0) + 1

    return {
        "schema_version": SCHEMA_VERSION,
        "mode": MODE_OBSERVE_ONLY,
        "generated_at": _iso(now),
        "timezone": timezone,
        "local_date": local_date_for_timezone(now=now, timezone=timezone),
        "window_start_utc": _iso(start),
        "window_end_utc": _iso(now),
        "github_available": bool(repo and token),
        "summary": {
            "runs_in_window": len(runs),
            "scheduled_runs": scheduled,
            "failure_runs": len(failures),
            "failures_by_lane": by_lane,
            "failures_by_suggested_tier": by_tier,
            "failure_logs_fetched": log_fetches,
        },
        "runs": rows,
    }


def build_morning_digest(
    *,
    snapshot: dict[str, Any],
    data_dir: Path | None = None,
    findings: list[OpsFinding] | None = None,
) -> dict[str, Any]:
    data_dir = Path(data_dir or DEFAULT_DATA_DIR)
    ops = (
        read_json(data_dir / "ops_status.json") if (data_dir / "ops_status.json").is_file() else {}
    )
    if not isinstance(ops, dict):
        ops = {}
    eng = (
        read_json(data_dir / "engineering_tasks.json")
        if (data_dir / "engineering_tasks.json").is_file()
        else {}
    )
    tasks = [t for t in (eng.get("tasks") or []) if isinstance(t, dict)]
    eng_open = [
        t
        for t in tasks
        if str(t.get("status") or "") in {"open", "pr_open", "parked", "in_progress"}
    ]
    heal = (
        read_json(data_dir / "self_heal_log.json")
        if (data_dir / "self_heal_log.json").is_file()
        else {}
    )
    triage = (
        read_json(data_dir / "gha_failure_triage.json")
        if (data_dir / "gha_failure_triage.json").is_file()
        else {}
    )
    open_hub = triage.get("open") if isinstance(triage.get("open"), dict) else {}
    hub_failures = open_hub.get("failures") if isinstance(open_hub, dict) else None
    if not isinstance(hub_failures, list):
        hub_failures = []

    warn_fail: list[dict[str, Any]] = []
    if findings:
        warn_fail = [
            {"severity": f.severity, "title": f.title, "category": f.category}
            for f in findings
            if f.severity in {"warn", "fail"} and not f.fixed
        ]
    else:
        warn_fail = [
            f
            for f in (ops.get("findings") or [])
            if isinstance(f, dict)
            and str(f.get("severity") or "") in {"warn", "fail"}
            and not f.get("fixed")
        ]

    snap_summary = snapshot.get("summary") if isinstance(snapshot.get("summary"), dict) else {}
    failure_rows = [
        r
        for r in (snapshot.get("runs") or [])
        if isinstance(r, dict) and str(r.get("conclusion") or "") in FAILURE_CONCLUSIONS
    ][:12]

    headline_parts = [
        f"{snap_summary.get('failure_runs', 0)} failed GHA run(s)",
        f"{len(warn_fail)} open ops warn/fail",
    ]
    if eng_open:
        headline_parts.append(f"{len(eng_open)} eng task(s) open/parked/pr_open")

    return {
        "schema_version": SCHEMA_VERSION,
        "mode": MODE_OBSERVE_ONLY,
        "generated_at": snapshot.get("generated_at"),
        "local_date": snapshot.get("local_date"),
        "timezone": snapshot.get("timezone"),
        "window_start_utc": snapshot.get("window_start_utc"),
        "headline": "; ".join(headline_parts),
        "sections": {
            "actions_overnight": {
                "runs_in_window": snap_summary.get("runs_in_window"),
                "scheduled_runs": snap_summary.get("scheduled_runs"),
                "failure_runs": snap_summary.get("failure_runs"),
                "failures_by_lane": snap_summary.get("failures_by_lane"),
                "failures_by_suggested_tier": snap_summary.get("failures_by_suggested_tier"),
                "failures": failure_rows,
            },
            "ops_warns": {"open_count": len(warn_fail), "top": warn_fail[:15]},
            "engineering_queue": {
                "open_count": len(eng_open),
                "head": [
                    {
                        "id": t.get("id"),
                        "status": t.get("status"),
                        "title": (t.get("title") or "")[:80],
                    }
                    for t in eng_open[:6]
                ],
            },
            "hub_escalations": {
                "local_date": open_hub.get("local_date") if isinstance(open_hub, dict) else None,
                "failure_kinds": [
                    str(row.get("kind") or "") for row in hub_failures if isinstance(row, dict)
                ],
            },
            "self_heal": {
                "open_entries": sum(
                    1
                    for row in (heal.get("entries") or [])
                    if isinstance(row, dict)
                    and str(row.get("status") or "") not in {"verified", "closed", "reverted"}
                ),
            },
        },
        "owner_decisions_pending": [
            row.get("suggested_reason")
            for row in failure_rows
            if str(row.get("suggested_tier") or "") in {"T2", "T3"}
        ][:8],
    }


def overnight_finding_from_digest(digest: dict[str, Any]) -> OpsFinding:
    snap = digest.get("sections", {}).get("actions_overnight", {})
    fail_n = int(snap.get("failure_runs") or 0)
    ops_n = int((digest.get("sections", {}).get("ops_warns") or {}).get("open_count") or 0)
    mode = str(digest.get("mode") or MODE_OBSERVE_ONLY)
    severity = "info"
    if fail_n > 0 or ops_n >= 12:
        severity = "warn"
    if fail_n >= 5:
        severity = "fail"
    summary = (
        f"{digest.get('headline') or 'overnight review'}. "
        f"Window from {digest.get('window_start_utc') or '?'}. "
        f"Mode={mode}; rectification disabled until PR2–PR3."
    )
    return OpsFinding(
        severity=severity,
        category="ops",
        title=FINDING_TITLE,
        summary=summary,
        auto_fixable=False,
    )


def check_overnight_auto_review(
    data_dir: Path | None = None,
    *,
    timezone: str = DEFAULT_TIMEZONE,
    now: datetime | None = None,
) -> list[OpsFinding]:
    """Surface the latest committed digest (used mid-run before refresh)."""
    data_dir = Path(data_dir or DEFAULT_DATA_DIR)
    path = data_dir / DIGEST_FILENAME
    if not path.is_file():
        return [
            OpsFinding(
                severity="warn",
                category="ops",
                title=FINDING_TITLE,
                summary="morning_digest.json not built yet on this run — refresh pending.",
                auto_fixable=False,
            )
        ]
    try:
        digest = read_json(path)
    except (OSError, ValueError, TypeError):
        return [
            OpsFinding(
                severity="warn",
                category="ops",
                title=FINDING_TITLE,
                summary="morning_digest.json unreadable.",
                auto_fixable=False,
            )
        ]
    if not isinstance(digest, dict):
        return []
    now = now or _utcnow()
    local_date = local_date_for_timezone(now=now, timezone=timezone)
    if str(digest.get("local_date") or "") != local_date:
        return [
            OpsFinding(
                severity="warn",
                category="ops",
                title=FINDING_TITLE,
                summary=(
                    f"Digest local_date={digest.get('local_date')!r} "
                    f"≠ today {local_date} — overnight pass may not have run."
                ),
                auto_fixable=False,
            )
        ]
    return [overnight_finding_from_digest(digest)]


def run_overnight_auto_review(
    *,
    data_dir: Path | None = None,
    repo: str | None = None,
    token: str | None = None,
    now: datetime | None = None,
    timezone: str = DEFAULT_TIMEZONE,
    findings: list[OpsFinding] | None = None,
    apply_actions: bool = False,
) -> tuple[dict[str, Any], dict[str, Any], OpsFinding]:
    """Build snapshot + digest, persist stores. *apply_actions* is false until PR2–PR3."""
    if apply_actions:
        logger.warning("overnight rectification not enabled (observe-only build)")
    data_dir = Path(data_dir or DEFAULT_DATA_DIR)
    snapshot = build_overnight_gha_snapshot(
        data_dir=data_dir,
        repo=repo,
        token=token,
        now=now,
        timezone=timezone,
    )
    digest = build_morning_digest(snapshot=snapshot, data_dir=data_dir, findings=findings)
    finding = overnight_finding_from_digest(digest)
    data_dir.mkdir(parents=True, exist_ok=True)
    write_json(data_dir / SNAPSHOT_FILENAME, snapshot, compact=False)
    write_json(data_dir / DIGEST_FILENAME, digest, compact=False)
    return snapshot, digest, finding


__all__ = [
    "DIGEST_FILENAME",
    "FINDING_TITLE",
    "SNAPSHOT_FILENAME",
    "build_morning_digest",
    "build_overnight_gha_snapshot",
    "check_overnight_auto_review",
    "classify_run_row",
    "fetch_overnight_workflow_runs",
    "overnight_finding_from_digest",
    "overnight_window_start",
    "run_overnight_auto_review",
]
