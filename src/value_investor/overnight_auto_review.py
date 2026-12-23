"""Overnight GitHub Actions review — snapshot, digest, and (later) rectification tiers.

PR1: observe-only classification and Daily hub digest. Rectification hooks are
stubbed with ``mode=observe_only``.
"""

from __future__ import annotations

import logging
import re
import subprocess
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
ACTIONS_FILENAME = "overnight_review_actions.json"
FINDING_TITLE = "Overnight auto-review"
OVERNIGHT_TASK_SOURCE = "overnight_auto_review"
MODE_T0_ENABLED = "t0_rectify"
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
        "log_excerpt": (log_text or "")[:2000],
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
        f"Mode={mode}."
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


_LIVE_NETWORK_ONLY_RE = re.compile(
    r"live_network|has_fetchable_ir|@pytest\.mark\.live_network",
    re.I,
)


def _live_network_only_failure(log_text: str) -> bool:
    text = log_text or ""
    return bool(_LIVE_NETWORK_ONLY_RE.search(text)) and "FAILED tests/" in text


def _push_race_log(log_text: str) -> bool:
    from value_investor.data_self_heal import build_signature, choose_playbook

    sig = build_signature("ingest-loop.yml", log_text)
    return choose_playbook(sig, kind="failure", log_text=log_text) == "rerun_transient"


_T0_RERUN_DENY_MARKERS = (
    "paper-auto",
    "strategy-book",
    "decision-review",
    "paper-learning",
    "learning-director",
    "lifecycle-experiment",
)


def workflow_t0_rerun_allowed(workflow_file: str) -> bool:
    """T0 reruns only on data/meta workflows; never strategy or live-capital lanes."""
    from value_investor.data_self_heal import STRATEGY_WORKFLOW_FILES, workflow_lane

    name = str(workflow_file or "").strip()
    if not name:
        return False
    if name in STRATEGY_WORKFLOW_FILES:
        return False
    lane = workflow_lane(name)
    if lane not in {"data", "meta"}:
        return False
    lowered = name.lower()
    return not any(marker in lowered for marker in _T0_RERUN_DENY_MARKERS)


def _known_rerun_run_ids(data_dir: Path, store: dict[str, Any]) -> set[str]:
    from value_investor.data_self_heal import load_log

    ids: set[str] = set()
    for row in store.get("entries") or []:
        if isinstance(row, dict) and row.get("run_id"):
            ids.add(str(row["run_id"]))
    heal_path = Path(data_dir) / "self_heal_log.json"
    for row in load_log(heal_path).get("entries") or []:
        if isinstance(row, dict) and row.get("run_id"):
            ids.add(str(row["run_id"]))
    return ids


def _overnight_playbook_within_bounds(
    log: dict[str, Any],
    config: dict[str, Any],
    signature: dict[str, str],
    *,
    now: datetime,
) -> tuple[bool, str]:
    from value_investor.data_self_heal import (
        open_entry_for_signature,
        playbook_actions_today,
    )

    sig = signature["signature"]
    cap = int(config.get("max_playbook_actions_per_signature_per_day") or 2)
    if open_entry_for_signature(log, sig):
        return False, "open self_heal entry for signature"
    if playbook_actions_today(log, sig, now=now) >= cap:
        return False, "max playbook actions for signature today"
    return True, ""


def _append_self_heal_playbook_entry(
    *,
    data_dir: Path,
    signature: dict[str, str],
    playbook: str,
    run_id: str | int,
    run_url: str | None,
    reason: str,
    now: datetime,
) -> None:
    from value_investor.data_self_heal import (
        LOG_PATH,
        _entry_from_plan,
        load_config,
        load_log,
        save_log,
    )

    log_path = Path(data_dir) / LOG_PATH.name
    config = load_config(Path(data_dir) / "self_heal_config.json")
    log = load_log(log_path)
    plan = {
        "action": "playbook",
        "playbook": playbook,
        "reason": reason,
        "model": "",
        "merge_class": "",
    }
    entry = _entry_from_plan(
        signature=signature,
        plan=plan,
        run_id=str(run_id),
        run_url=run_url,
        now=now,
    )
    entry["source"] = OVERNIGHT_TASK_SOURCE
    entries = list(log.get("entries") or [])
    entries.append(entry)
    log["entries"] = entries
    save_log(log, log_path, now=now, config=config)


def _load_actions_store(data_dir: Path) -> dict[str, Any]:
    path = data_dir / ACTIONS_FILENAME
    if not path.is_file():
        return {"schema_version": SCHEMA_VERSION, "entries": []}
    try:
        payload = read_json(path)
    except (OSError, ValueError, TypeError):
        return {"schema_version": SCHEMA_VERSION, "entries": []}
    return (
        payload if isinstance(payload, dict) else {"schema_version": SCHEMA_VERSION, "entries": []}
    )


def _live_network_rerun_used(store: dict[str, Any], local_date: str) -> bool:
    for row in store.get("entries") or []:
        if not isinstance(row, dict):
            continue
        if str(row.get("local_date") or "") != local_date:
            continue
        if str(row.get("playbook") or "") == "live_network_rerun_once":
            return True
    return False


def _rerun_failed_run(run_id: str | int) -> dict[str, Any]:
    argv = ["gh", "run", "rerun", str(run_id), "--failed"]
    try:
        completed = subprocess.run(argv, check=False, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"argv": argv, "returncode": -1, "stderr": str(exc)}
    return {
        "argv": argv,
        "returncode": completed.returncode,
        "stderr": (completed.stderr or "")[-400:],
    }


def apply_t0_rectification(
    snapshot: dict[str, Any],
    *,
    data_dir: Path,
    findings: list[OpsFinding] | None = None,
    now: datetime | None = None,
    timezone: str = DEFAULT_TIMEZONE,
    max_actions: int = 8,
) -> list[dict[str, Any]]:
    """Run bounded T0 reruns via existing playbook rules (+ push-race / live_network)."""
    from value_investor.data_self_heal import build_signature, choose_playbook
    from value_investor.ops_monitor import PUSH_RACE_TITLE

    now = now or _utcnow()
    local_date = str(
        snapshot.get("local_date") or local_date_for_timezone(now=now, timezone=timezone)
    )
    from value_investor.data_self_heal import load_config, load_log

    push_race_finding = any((f.title == PUSH_RACE_TITLE and not f.fixed) for f in (findings or []))
    store = _load_actions_store(data_dir)
    entries = [row for row in (store.get("entries") or []) if isinstance(row, dict)]
    known_run_ids = _known_rerun_run_ids(data_dir, store)
    heal_log = load_log(data_dir / "self_heal_log.json")
    heal_config = load_config(data_dir / "self_heal_config.json")
    applied: list[dict[str, Any]] = []

    for row in snapshot.get("runs") or []:
        if not isinstance(row, dict):
            continue
        if str(row.get("conclusion") or "") not in FAILURE_CONCLUSIONS:
            continue
        if len(applied) >= max_actions:
            break
        run_id = row.get("run_id")
        if run_id is None:
            continue
        run_id_s = str(run_id)
        if run_id_s in known_run_ids:
            continue
        log_text = str(row.get("log_excerpt") or "")
        workflow_file = str(row.get("workflow_file") or "")
        if not workflow_t0_rerun_allowed(workflow_file):
            continue
        playbook = None
        sig = build_signature(workflow_file or "unknown.yml", log_text)
        if str(row.get("suggested_tier") or "") == "T0":
            playbook = choose_playbook(sig, kind="failure", log_text=log_text)
        elif push_race_finding and _push_race_log(log_text):
            playbook = "rerun_transient"
        elif (
            workflow_file == "ci-main-nightly.yml"
            and _live_network_only_failure(log_text)
            and not _live_network_rerun_used(store, local_date)
        ):
            playbook = "live_network_rerun_once"
        if not playbook:
            continue
        ok_bound, bound_reason = _overnight_playbook_within_bounds(
            heal_log, heal_config, sig, now=now
        )
        if not ok_bound:
            logger.info(
                "overnight T0 skip run=%s workflow=%s: %s",
                run_id_s,
                workflow_file,
                bound_reason,
            )
            continue
        result = _rerun_failed_run(run_id)
        rc = result.get("returncode")
        if rc == 0:
            _append_self_heal_playbook_entry(
                data_dir=data_dir,
                signature=sig,
                playbook=playbook,
                run_id=run_id,
                run_url=row.get("run_url"),
                reason=f"overnight auto-review T0 ({playbook})",
                now=now,
            )
            heal_log = load_log(data_dir / "self_heal_log.json")
        action_row = {
            "at": _iso(now),
            "local_date": local_date,
            "playbook": playbook,
            "run_id": run_id_s,
            "workflow_file": workflow_file,
            "tier": "T0",
            "returncode": rc,
            "signature": sig.get("signature"),
        }
        entries.append(action_row)
        applied.append(action_row)
        known_run_ids.add(run_id_s)

    store["entries"] = entries[-200:]
    store["last_t0_run_at"] = _iso(now)
    write_json(data_dir / ACTIONS_FILENAME, store, compact=False)
    return applied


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
    """Build snapshot + digest; optional T0 rectification when *apply_actions* is true."""
    data_dir = Path(data_dir or DEFAULT_DATA_DIR)
    snapshot = build_overnight_gha_snapshot(
        data_dir=data_dir,
        repo=repo,
        token=token,
        now=now,
        timezone=timezone,
    )
    mode = MODE_OBSERVE_ONLY
    t0_actions: list[dict[str, Any]] = []
    if apply_actions:
        t0_actions = apply_t0_rectification(
            snapshot,
            data_dir=data_dir,
            findings=findings,
            now=now,
            timezone=timezone,
        )
        if t0_actions:
            mode = MODE_T0_ENABLED
    snapshot["mode"] = mode
    digest = build_morning_digest(snapshot=snapshot, data_dir=data_dir, findings=findings)
    digest["mode"] = mode
    if t0_actions:
        digest.setdefault("sections", {})["t0_actions"] = {
            "count": len(t0_actions),
            "actions": t0_actions,
        }
    finding = overnight_finding_from_digest(digest)
    if t0_actions:
        finding.summary = (
            f"{finding.summary} T0 reruns applied: {len(t0_actions)} "
            f"({', '.join(str(a.get('playbook')) for a in t0_actions[:3])})."
        )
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
    "workflow_t0_rerun_allowed",
]
