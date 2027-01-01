"""Fix-authority ladder (PR4) for tier-0 workflow failures."""

from __future__ import annotations

import logging
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from value_investor.storage import write_json
from value_investor.workflow_failure_classifier import (
    RCA_DATA_STUCK,
    RCA_FINDINGS_EXIT,
    RCA_META_CONFIG,
    RCA_REGRESSION_ARTIFACT,
    RCA_REGRESSION_CI,
    RCA_TRANSIENT_INFRA,
    RCA_UNKNOWN,
    classify_workflow_failure,
)
from value_investor.workflow_run_health import (
    MAIN_WORKFLOW_FAILED_PREFIX,
    TIER_0_WORKFLOW_SPECS,
    WORKFLOW_FAILURE_STREAK_PREFIX,
    load_workflow_run_health,
    tier0_display_name,
    write_workflow_run_health,
)

logger = logging.getLogger(__name__)

SOURCE = "workflow_fix_authority"
T0_MAX_PER_SIGNATURE_24H = 2
T2_MAX_DISPATCH_PER_SIGNATURE_WEEK = 3
T0_VERIFY_FAIL_ESCALATE_T2 = 2
LOG_EXCERPT_MAX = 4000

# Open engineering tasks from any heal path block a duplicate T2 draft.
HEAL_TASK_SOURCES = frozenset(
    {
        "ci_failure",
        "data_self_heal",
        "workflow_failure",
        SOURCE,
    }
)

CI_FIX_WORKFLOW_FILES = frozenset(
    {
        "ci.yml",
        "ci-main-nightly.yml",
    }
)

_T2_BROAD_ALLOWED_PREFIXES = (
    "src/value_investor/",
    "tests/",
    "scripts/",
    "docs/ops/",
)

T1_DISPATCH_ACTIONS = frozenset(
    {
        "dispatch_overdue_workflow",
        "dispatch_lane_workflow",
        "dispatch_closes_refresh",
        "fix_authority_t0_rerun",
    }
)

_T3_LOG_MARKERS = (
    "llm_agree_veto",
    "authorize_live_llm",
    "sealed_lifecycle",
    "strategy_book_version",
    "owner-strategy-book",
    "live capital",
    "gate rule",
)

_T3_WORKFLOWS = frozenset(
    {
        "strategy-book-forward.yml",
        "paper-auto.yml",
        "decision-review.yml",
    }
)


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _workflow_file_for_display(display_name: str) -> str | None:
    target = display_name.strip().lower()
    for workflow_file, key, fallback in TIER_0_WORKFLOW_SPECS:
        if tier0_display_name(key, fallback).lower() == target:
            return workflow_file
    return None


def requires_t3_hub_only(
    workflow_file: str,
    log_text: str,
    *,
    rca_class: str | None = None,
) -> bool:
    if rca_class == RCA_FINDINGS_EXIT:
        return True
    if workflow_file in _T3_WORKFLOWS:
        return True
    from value_investor.data_self_heal import STRATEGY_WORKFLOW_FILES

    if workflow_file in STRATEGY_WORKFLOW_FILES:
        return True
    lowered = (log_text or "").lower()
    return any(marker in lowered for marker in _T3_LOG_MARKERS)


def _entries(log: dict[str, Any]) -> list[dict[str, Any]]:
    return [row for row in (log.get("entries") or []) if isinstance(row, dict)]


def ladder_actions_in_window(
    log: dict[str, Any],
    *,
    tier: str,
    signature: str,
    workflow_file: str | None = None,
    now: datetime | None = None,
    hours: int | None = None,
    days: int | None = None,
) -> int:
    now = now or _utcnow()
    cutoff = None
    if hours is not None:
        cutoff = now - timedelta(hours=hours)
    elif days is not None:
        cutoff = now - timedelta(days=days)
    count = 0
    for row in _entries(log):
        if str(row.get("tier") or "") != tier:
            continue
        if signature and str(row.get("signature") or "") != signature:
            continue
        if workflow_file and str(row.get("workflow_file") or "") != workflow_file:
            continue
        at = _parse_time(str(row.get("at") or ""))
        if cutoff is not None and (at is None or at < cutoff):
            continue
        if str(row.get("status") or "") in {"skipped", "cooloff"}:
            continue
        count += 1
    return count


def t0_verify_failures_for_signature(
    log: dict[str, Any],
    signature: str,
    *,
    now: datetime | None = None,
    hours: int = 24,
) -> int:
    now = now or _utcnow()
    cutoff = now - timedelta(hours=hours)
    count = 0
    for row in _entries(log):
        if str(row.get("signature") or "") != signature:
            continue
        if str(row.get("tier") or "") != "T0":
            continue
        at = _parse_time(str(row.get("at") or ""))
        if at is None or at < cutoff:
            continue
        if str(row.get("verify_result") or "") == "fail" or str(row.get("status") or "") in {
            "verify_failed",
            "failed",
        }:
            count += 1
    return count


def choose_initial_tier(
    *,
    rca_class: str,
    workflow_file: str,
    log_text: str,
    streak_finding: bool,
    log: dict[str, Any],
    signature: str,
    now: datetime,
) -> str:
    if requires_t3_hub_only(workflow_file, log_text, rca_class=rca_class):
        return "T3"
    if (
        streak_finding
        or t0_verify_failures_for_signature(log, signature, now=now) >= T0_VERIFY_FAIL_ESCALATE_T2
    ):
        return "T2"
    if rca_class == RCA_TRANSIENT_INFRA:
        return "T0"
    if rca_class in {
        RCA_UNKNOWN,
        RCA_REGRESSION_CI,
        RCA_REGRESSION_ARTIFACT,
        RCA_DATA_STUCK,
        RCA_META_CONFIG,
    }:
        return "T2"
    return "T3"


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


def _append_self_heal_row(
    log_path: Path,
    row: dict[str, Any],
    *,
    now: datetime,
) -> None:
    from value_investor.data_self_heal import load_config, load_log, save_log

    log = load_log(log_path)
    config = load_config(log_path.parent / "self_heal_config.json")
    log.setdefault("entries", []).append(row)
    save_log(log, log_path, now=now, config=config)


def _record_health_ladder_action(
    data_dir: Path,
    workflow_file: str,
    action: dict[str, Any],
    *,
    now: datetime,
) -> None:
    store = load_workflow_run_health(data_dir) or {
        "schema_version": 1,
        "generated_at": now.isoformat(),
        "workflows": {},
    }
    wf = dict((store.get("workflows") or {}).get(workflow_file) or {})
    ladder = list(wf.get("ladder_actions") or [])
    ladder.append({**action, "at": now.isoformat()})
    wf["ladder_actions"] = ladder[-50:]
    store.setdefault("workflows", {})[workflow_file] = wf
    store["generated_at"] = now.isoformat()
    write_workflow_run_health(store, data_dir)


def _normalize_run_id(run_id: Any) -> str | None:
    if run_id is None or run_id == "":
        return None
    return str(run_id)


def find_open_heal_task(
    tasks_path: Path,
    *,
    run_id: Any,
    workflow_file: str,
) -> str | None:
    """Return an open task id from ci-fix / data_self_heal / workflow_failure / ladder."""
    from value_investor.engineering_tasks import TERMINAL_TASK_STATUSES, load_engineering_tasks

    run_s = _normalize_run_id(run_id)
    workflow = (workflow_file or "").strip()
    payload = load_engineering_tasks(tasks_path)
    for row in payload.get("tasks") or []:
        if not isinstance(row, dict):
            continue
        if str(row.get("status") or "open") in TERMINAL_TASK_STATUSES:
            continue
        if str(row.get("source") or "") not in HEAL_TASK_SOURCES:
            continue
        evidence = row.get("evidence") or {}
        ev_run = _normalize_run_id(evidence.get("run_id"))
        ev_workflow = str(evidence.get("workflow") or "").strip()
        if run_s and ev_run and ev_run == run_s:
            return str(row.get("id") or "")
        if workflow and ev_workflow and ev_workflow == workflow:
            return str(row.get("id") or "")
    return None


def deferred_to_ci_fix_recorded(
    heal_log: dict[str, Any],
    *,
    run_id: Any,
    workflow_file: str,
) -> bool:
    run_s = _normalize_run_id(run_id)
    workflow = (workflow_file or "").strip()
    for row in _entries(heal_log):
        if str(row.get("source") or "") != SOURCE:
            continue
        if str(row.get("action") or "") != "deferred_to_ci_fix":
            continue
        if workflow and str(row.get("workflow_file") or "") != workflow:
            continue
        row_run = _normalize_run_id(row.get("run_id"))
        if run_s and row_run and row_run == run_s:
            return True
        if not run_s and not row_run and workflow:
            return True
    return False


def should_defer_t2_to_ci_fix(rca_class: str, workflow_file: str) -> bool:
    return rca_class == RCA_REGRESSION_CI and workflow_file in CI_FIX_WORKFLOW_FILES


def build_t2_allowed_paths(
    *,
    workflow_file: str,
    log_text: str,
    rca_class: str,
) -> list[str]:
    """Scope supervised T2 tasks so path-guard allows real fixes."""
    from value_investor.data_self_heal import _allowed_paths_for, workflow_lane

    paths: list[str] = []
    seen: set[str] = set()

    def add(path: str) -> None:
        normalized = path.strip().removeprefix("./")
        if not normalized or normalized in seen:
            return
        seen.add(normalized)
        paths.append(normalized)

    add(f".github/workflows/{workflow_file}")
    lane_paths = _allowed_paths_for(workflow_file)
    for path in lane_paths:
        add(path)
    narrowed_regression_ci = False
    if rca_class == RCA_REGRESSION_CI and "FAILED tests/" in (log_text or ""):
        from value_investor.ci_fix_tasks import (
            build_allowed_paths_for_failures,
            parse_pytest_failures_from_log,
        )

        failures = parse_pytest_failures_from_log(log_text)
        for path in build_allowed_paths_for_failures(failures):
            add(path)
        narrowed_regression_ci = bool(failures)
    elif rca_class == RCA_REGRESSION_CI:
        from value_investor.ci_fix_tasks import (
            build_allowed_paths_for_docs_write_guard,
            parse_docs_write_guard_paths,
        )

        guard_paths = parse_docs_write_guard_paths(log_text)
        if guard_paths:
            for path in build_allowed_paths_for_docs_write_guard(guard_paths, log_text=log_text):
                add(path)
            narrowed_regression_ci = True
    if not narrowed_regression_ci:
        for prefix in _T2_BROAD_ALLOWED_PREFIXES:
            add(prefix)
        import re

        for match in re.finditer(
            r"(?:src/value_investor|tests)/[a-zA-Z0-9_/]+\.py", log_text or ""
        ):
            add(match.group(0))
    if workflow_lane(workflow_file) == "data" and not lane_paths:
        add(f".github/workflows/{workflow_file}")
        for prefix in _T2_BROAD_ALLOWED_PREFIXES:
            add(prefix)
    return paths[:24]


def _record_hub(
    *,
    workflow_file: str,
    kind: str,
    proposed_solution: str,
    run_id: Any,
    run_url: str | None,
    data_dir: Path,
) -> None:
    from value_investor.gha_failure_triage import record_gha_failure_triage

    record_gha_failure_triage(
        workflow_file=workflow_file,
        kind=kind,
        proposed_solution=proposed_solution,
        run_id=run_id,
        run_url=run_url,
        data_dir=data_dir,
    )


def _draft_t2_engineering_task(
    *,
    workflow_file: str,
    signature: dict[str, str],
    log_text: str,
    rca_class: str,
    run_id: Any,
    run_url: str | None,
    tasks_path: Path,
    log_path: Path,
    now: datetime,
    allowed_paths_override: list[str] | None = None,
) -> str | None:
    from value_investor.data_self_heal import BLOCKED_PATHS, allocate_task_id, workflow_lane
    from value_investor.engineering_tasks import (
        EngineeringTask,
        _merge_task_rows,
        load_engineering_tasks,
    )

    excerpt = (log_text or "")[:LOG_EXCERPT_MAX]
    payload = load_engineering_tasks(tasks_path)
    rows = list(payload.get("tasks") or [])
    task_id = allocate_task_id(tasks_path, now=now, log_path=log_path)
    lane = workflow_lane(workflow_file)
    area = (
        "ci" if workflow_file in CI_FIX_WORKFLOW_FILES or workflow_file.startswith("ci") else "ops"
    )
    if lane == "data":
        area = "ingest"
    allowed = (
        list(allowed_paths_override)
        if allowed_paths_override
        else build_t2_allowed_paths(
            workflow_file=workflow_file,
            log_text=log_text,
            rca_class=rca_class,
        )
    )
    task = EngineeringTask(
        id=task_id,
        area=area,
        title=f"Workflow fix ({rca_class}): {workflow_file}"[:160],
        summary=(
            f"Tier-0 workflow failure ({rca_class}). "
            f"Signature {signature.get('signature', '')[:120]}. "
            f"Log excerpt: {excerpt[:500]}"
        )[:500],
        priority="high",
        priority_score=90.0,
        source=SOURCE,
        evidence={
            "workflow": workflow_file,
            "rca_class": rca_class,
            "signature": signature.get("signature"),
            "run_id": str(run_id) if run_id is not None else None,
            "run_url": run_url,
            "log_excerpt": excerpt[:2000],
        },
        acceptance_criteria=[
            "Fix the root cause of the workflow failure on main.",
            "CI / committed checks pass on the engineering PR.",
        ],
        allowed_paths=allowed,
        blocked_paths=list(BLOCKED_PATHS),
        auto_merge=False,
    )
    merged = _merge_task_rows(rows, [task])
    write_json(
        tasks_path,
        {
            **payload,
            "compiled_at": now.isoformat(),
            "task_count": len(merged),
            "tasks": merged,
            f"{SOURCE}_compiled": True,
        },
        compact=False,
    )
    return task_id


def _apply_t0(
    *,
    workflow_file: str,
    signature: dict[str, str],
    log_text: str,
    run_id: Any,
    run_url: str | None,
    log_path: Path,
    data_dir: Path,
    config: dict[str, Any],
    heal_log: dict[str, Any],
    now: datetime,
) -> tuple[str, dict[str, Any]]:
    from value_investor.data_self_heal import choose_playbook, open_entry_for_signature
    from value_investor.overnight_auto_review import workflow_t0_rerun_allowed

    sig_key = str(signature.get("signature") or "")
    if not workflow_t0_rerun_allowed(workflow_file):
        return "skipped", {"reason": "workflow not eligible for T0 rerun"}
    if open_entry_for_signature(heal_log, sig_key):
        return "skipped", {"reason": "open self_heal entry for signature"}
    if (
        ladder_actions_in_window(
            heal_log,
            tier="T0",
            signature=sig_key,
            workflow_file=workflow_file,
            now=now,
            hours=24,
        )
        >= T0_MAX_PER_SIGNATURE_24H
    ):
        return "skipped", {"reason": "T0 cap (2 per signature / 24h)"}

    playbook = choose_playbook(signature, kind="failure", log_text=log_text)
    if playbook == "wait_cooloff":
        hours = int(config.get("cron_cooloff_hours") or 6)
        row = {
            "at": now.isoformat(),
            "source": SOURCE,
            "tier": "T0",
            "action": "playbook",
            "playbook": playbook,
            "status": "cooloff",
            "workflow_file": workflow_file,
            "signature": sig_key,
            "run_id": str(run_id) if run_id is not None else None,
            "reason": f"cron cooloff ({hours}h) — no rerun",
        }
        _append_self_heal_row(log_path, row, now=now)
        _record_health_ladder_action(data_dir, workflow_file, row, now=now)
        return "cooloff", {"reason": row["reason"]}
    if playbook not in {"rerun_transient", "clear_stale_lock"}:
        return "skipped", {"reason": f"no safe T0 playbook ({playbook})"}

    if run_id is None:
        return "skipped", {"reason": "missing run_id for rerun"}

    result = _rerun_failed_run(run_id)
    ok = int(result.get("returncode") or 1) == 0
    row = {
        "at": now.isoformat(),
        "source": SOURCE,
        "tier": "T0",
        "action": "playbook",
        "playbook": playbook,
        "status": "awaiting_verify" if ok else "dispatch_failed",
        "workflow_file": workflow_file,
        "signature": sig_key,
        "run_id": str(run_id),
        "run_url": run_url,
        "reason": f"T0 {playbook} via ops-monitor apply",
    }
    _append_self_heal_row(log_path, row, now=now)
    _record_health_ladder_action(data_dir, workflow_file, row, now=now)
    detail = "rerun dispatched" if ok else f"rerun failed: {result.get('stderr')}"
    return ("applied" if ok else "failed"), {"detail": detail, "playbook": playbook}


def _apply_t2(
    *,
    workflow_file: str,
    signature: dict[str, str],
    log_text: str,
    rca_class: str,
    run_id: Any,
    run_url: str | None,
    tasks_path: Path,
    log_path: Path,
    data_dir: Path,
    heal_log: dict[str, Any],
    now: datetime,
    allowed_paths_override: list[str] | None = None,
) -> tuple[str, dict[str, Any]]:
    sig_key = str(signature.get("signature") or "")
    open_task = find_open_heal_task(
        tasks_path,
        run_id=run_id,
        workflow_file=workflow_file,
    )
    if open_task:
        return "skipped", {"reason": f"open heal task {open_task} (run/workflow dedupe)"}

    if should_defer_t2_to_ci_fix(rca_class, workflow_file):
        if not deferred_to_ci_fix_recorded(
            heal_log,
            run_id=run_id,
            workflow_file=workflow_file,
        ):
            row = {
                "at": now.isoformat(),
                "source": SOURCE,
                "tier": "T2",
                "action": "deferred_to_ci_fix",
                "status": "skipped",
                "workflow_file": workflow_file,
                "signature": sig_key,
                "run_id": _normalize_run_id(run_id),
                "rca_class": rca_class,
                "reason": "deferred to ci-fix — give ci-fix-responder one ops pass first",
            }
            _append_self_heal_row(log_path, row, now=now)
            _record_health_ladder_action(data_dir, workflow_file, row, now=now)
            return "skipped", {"reason": row["reason"]}
        open_task = find_open_heal_task(
            tasks_path,
            run_id=run_id,
            workflow_file=workflow_file,
        )
        if open_task:
            return "skipped", {"reason": f"ci-fix path owns heal task {open_task}"}

    if (
        ladder_actions_in_window(
            heal_log,
            tier="T2",
            signature=sig_key,
            workflow_file=workflow_file,
            now=now,
            days=7,
        )
        >= T2_MAX_DISPATCH_PER_SIGNATURE_WEEK
    ):
        kind = f"{SOURCE}:hub_weekly_cap"
        solution = (
            f"T2 auto-dispatch cap ({T2_MAX_DISPATCH_PER_SIGNATURE_WEEK}/week) for signature "
            f"{sig_key} — Daily hub triage."
        )
        _record_hub(
            workflow_file=workflow_file,
            kind=kind,
            proposed_solution=solution,
            run_id=run_id,
            run_url=run_url,
            data_dir=data_dir,
        )
        row = {
            "at": now.isoformat(),
            "source": SOURCE,
            "tier": "T3",
            "action": "escalate_hub",
            "status": "escalated",
            "workflow_file": workflow_file,
            "signature": sig_key,
            "reason": solution,
        }
        _append_self_heal_row(log_path, row, now=now)
        _record_health_ladder_action(data_dir, workflow_file, row, now=now)
        return "hub", {"reason": "weekly T2 cap — hub"}

    task_id = _draft_t2_engineering_task(
        workflow_file=workflow_file,
        signature=signature,
        log_text=log_text,
        rca_class=rca_class,
        run_id=run_id,
        run_url=run_url,
        tasks_path=tasks_path,
        log_path=log_path,
        now=now,
        allowed_paths_override=allowed_paths_override,
    )
    if not task_id:
        return "skipped", {"reason": "T2 draft declined"}
    row = {
        "at": now.isoformat(),
        "source": SOURCE,
        "tier": "T2",
        "action": "dispatch",
        "status": "dispatched",
        "task_id": task_id,
        "workflow_file": workflow_file,
        "signature": sig_key,
        "run_id": str(run_id) if run_id is not None else None,
        "rca_class": rca_class,
        "reason": "supervised engineering task (no auto-merge)",
    }
    _append_self_heal_row(log_path, row, now=now)
    _record_health_ladder_action(data_dir, workflow_file, row, now=now)
    return "applied", {"task_id": task_id}


def _apply_t3(
    *,
    workflow_file: str,
    signature: dict[str, str],
    rca_class: str,
    run_id: Any,
    run_url: str | None,
    log_path: Path,
    data_dir: Path,
    now: datetime,
    reason: str,
) -> tuple[str, dict[str, Any]]:
    kind = f"{SOURCE}:{rca_class}"
    _record_hub(
        workflow_file=workflow_file,
        kind=kind,
        proposed_solution=reason,
        run_id=run_id,
        run_url=run_url,
        data_dir=data_dir,
    )
    sig_key = str(signature.get("signature") or "")
    row = {
        "at": now.isoformat(),
        "source": SOURCE,
        "tier": "T3",
        "action": "escalate_hub",
        "status": "escalated",
        "workflow_file": workflow_file,
        "signature": sig_key,
        "rca_class": rca_class,
        "reason": reason,
    }
    _append_self_heal_row(log_path, row, now=now)
    _record_health_ladder_action(data_dir, workflow_file, row, now=now)
    return "hub", {"reason": reason}


def apply_t2_workflow_heal(
    *,
    workflow_file: str,
    signature: dict[str, str],
    log_text: str,
    rca_class: str,
    run_id: Any,
    run_url: str | None,
    tasks_path: Path,
    log_path: Path,
    data_dir: Path,
    heal_log: dict[str, Any],
    now: datetime,
    allowed_paths_override: list[str] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Public T2 entry for meta lane and other supervised heal callers."""
    return _apply_t2(
        workflow_file=workflow_file,
        signature=signature,
        log_text=log_text,
        rca_class=rca_class,
        run_id=run_id,
        run_url=run_url,
        tasks_path=tasks_path,
        log_path=log_path,
        data_dir=data_dir,
        heal_log=heal_log,
        now=now,
        allowed_paths_override=allowed_paths_override,
    )


def verify_post_heal_committed_artifacts(repo_root: Path | None = None) -> dict[str, Any]:
    """Pair + committed-data subset after T1-style workflow dispatches."""
    root = Path(repo_root or Path.cwd())
    data_dir = root / "docs" / "data"
    if not (data_dir / "strategy_book_observe.json").is_file():
        return {
            "ok": True,
            "skipped": True,
            "detail": "committed pair artifacts absent — verify skipped",
        }
    from value_investor.committed_artifact_pairs import assess_committed_artifact_pairs
    from value_investor.committed_data_invariants import assess_committed_data_invariants

    pair_report = assess_committed_artifact_pairs(repo_root=root)
    inv_report = assess_committed_data_invariants(repo_root=root)
    ok = pair_report.ok and inv_report.ok
    details: list[str] = []
    if not pair_report.ok:
        details.extend(f"pair:{issue.check}" for issue in pair_report.issues[:3])
    if not inv_report.ok:
        details.extend(f"inv:{issue.check}" for issue in inv_report.issues[:3])
    return {
        "ok": ok,
        "detail": "; ".join(details) if details else "pairs and committed_data invariants ok",
    }


def apply_workflow_fix_authority_ladder(
    findings: list[Any],
    *,
    apply: bool,
    data_dir: Path | None = None,
    tasks_path: Path | None = None,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Run T0/T2/T3 actions for tier-0 main workflow failures (T1 = existing auto_fixes)."""
    from value_investor.data_self_heal import build_signature, load_config, load_log

    now = now or _utcnow()
    data_dir = Path(data_dir or Path("docs/data"))
    tasks_path = Path(tasks_path or Path("docs/data/engineering_tasks.json"))
    log_path = data_dir / "self_heal_log.json"
    heal_log = load_log(log_path)
    config = load_config(data_dir / "self_heal_config.json")
    health = load_workflow_run_health(data_dir)
    workflows = health.get("workflows") or {}

    streak_workflows = {
        _workflow_file_for_display(
            str(f.title or "").removeprefix(WORKFLOW_FAILURE_STREAK_PREFIX).strip()
        )
        for f in findings
        if str(getattr(f, "title", "") or "").startswith(WORKFLOW_FAILURE_STREAK_PREFIX)
    }

    results: list[dict[str, Any]] = []
    main_fail_findings = [
        f
        for f in findings
        if str(getattr(f, "title", "") or "").startswith(MAIN_WORKFLOW_FAILED_PREFIX)
        and not getattr(f, "fixed", False)
    ]

    for finding in main_fail_findings:
        display = str(finding.title).removeprefix(MAIN_WORKFLOW_FAILED_PREFIX).strip()
        workflow_file = _workflow_file_for_display(display)
        if not workflow_file:
            continue
        wf_row = workflows.get(workflow_file) or {}
        if int(wf_row.get("unresolved_failures") or 0) <= 0:
            continue
        rca_class = str(wf_row.get("rca_class") or RCA_UNKNOWN)
        if rca_class == RCA_FINDINGS_EXIT:
            continue

        run_id = wf_row.get("latest_failure_run_id")
        run_url = wf_row.get("latest_failure_url")
        log_text = str(wf_row.get("log_excerpt") or "")
        if not log_text and run_id:
            log_text = f"workflow failure run_id={run_id} rca={rca_class}"
        classification = classify_workflow_failure(
            workflow_file,
            log_text,
            run_id=run_id,
            run_conclusion="failure",
        )
        signature = build_signature(workflow_file, log_text)
        sig_key = str(classification.get("signature_key") or signature.get("signature") or "")
        signature["signature"] = sig_key

        tier = choose_initial_tier(
            rca_class=rca_class,
            workflow_file=workflow_file,
            log_text=log_text,
            streak_finding=workflow_file in streak_workflows,
            log=heal_log,
            signature=sig_key,
            now=now,
        )

        if not apply:
            results.append(
                {
                    "action": "fix_authority_dry_run",
                    "workflow": workflow_file,
                    "detail": f"would run {tier} for {rca_class}",
                    "tier": tier,
                }
            )
            continue

        if tier == "T0":
            status, meta = _apply_t0(
                workflow_file=workflow_file,
                signature=signature,
                log_text=log_text,
                run_id=run_id,
                run_url=str(run_url) if run_url else None,
                log_path=log_path,
                data_dir=data_dir,
                config=config,
                heal_log=heal_log,
                now=now,
            )
            heal_log = load_log(log_path)
            if status == "applied":
                finding.fixed = True
                finding.action_taken = meta.get("detail")
                results.append(
                    {
                        "action": "fix_authority_t0_rerun",
                        "workflow": workflow_file,
                        "detail": meta.get("detail"),
                    }
                )
            elif status == "cooloff":
                results.append(
                    {
                        "action": "fix_authority_t0_cooloff",
                        "workflow": workflow_file,
                        "detail": meta.get("reason"),
                    }
                )
            else:
                results.append(
                    {
                        "action": "fix_authority_t0_skipped",
                        "workflow": workflow_file,
                        "detail": meta.get("reason", status),
                    }
                )
            continue

        if tier == "T2":
            status, meta = _apply_t2(
                workflow_file=workflow_file,
                signature=signature,
                log_text=log_text,
                rca_class=rca_class,
                run_id=run_id,
                run_url=str(run_url) if run_url else None,
                tasks_path=tasks_path,
                log_path=log_path,
                data_dir=data_dir,
                heal_log=heal_log,
                now=now,
            )
            heal_log = load_log(log_path)
            if status == "applied":
                finding.action_taken = f"T2 task {meta.get('task_id')}"
                results.append(
                    {
                        "action": "fix_authority_t2_task",
                        "workflow": workflow_file,
                        "detail": finding.action_taken,
                    }
                )
            elif status == "hub":
                finding.action_taken = meta.get("reason")
                results.append(
                    {
                        "action": "fix_authority_t2_hub",
                        "workflow": workflow_file,
                        "detail": meta.get("reason"),
                    }
                )
            else:
                results.append(
                    {
                        "action": "fix_authority_t2_skipped",
                        "workflow": workflow_file,
                        "detail": meta.get("reason", status),
                    }
                )
            continue

        reason = f"Live-capital / strategy / gate / LLM path — hub only (T3). rca={rca_class}."
        status, meta = _apply_t3(
            workflow_file=workflow_file,
            signature=signature,
            rca_class=rca_class,
            run_id=run_id,
            run_url=str(run_url) if run_url else None,
            log_path=log_path,
            data_dir=data_dir,
            now=now,
            reason=reason,
        )
        finding.action_taken = meta.get("reason")
        results.append(
            {
                "action": "fix_authority_t3_hub",
                "workflow": workflow_file,
                "detail": reason,
            }
        )

    return results


def finalize_t1_dispatches_after_verify(
    findings: list[Any],
    auto_fixes: list[dict[str, Any]],
    *,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Run pair/invariant verify before leaving T1 dispatch findings fixed."""
    dispatched = [row for row in auto_fixes if str(row.get("action") or "") in T1_DISPATCH_ACTIONS]
    if not dispatched:
        return {"ok": True, "skipped": True}
    verify = verify_post_heal_committed_artifacts(repo_root)
    if not verify.get("skipped"):
        auto_fixes.append(
            {
                "action": "post_heal_artifact_verify",
                "detail": verify["detail"],
                "ok": verify["ok"],
            }
        )
    if verify.get("skipped") or verify["ok"]:
        return verify
    for finding in findings:
        if (
            getattr(finding, "fixed", False)
            and finding.action_taken
            and "dispatched" in str(finding.action_taken)
        ):
            finding.fixed = False
            finding.action_taken = (
                f"{finding.action_taken}; post-heal verify failed: {verify['detail']}"
            )
    return verify


__all__ = [
    "SOURCE",
    "T0_MAX_PER_SIGNATURE_24H",
    "T2_MAX_DISPATCH_PER_SIGNATURE_WEEK",
    "T1_DISPATCH_ACTIONS",
    "HEAL_TASK_SOURCES",
    "CI_FIX_WORKFLOW_FILES",
    "apply_t2_workflow_heal",
    "apply_workflow_fix_authority_ladder",
    "build_t2_allowed_paths",
    "choose_initial_tier",
    "deferred_to_ci_fix_recorded",
    "find_open_heal_task",
    "finalize_t1_dispatches_after_verify",
    "ladder_actions_in_window",
    "requires_t3_hub_only",
    "should_defer_t2_to_ci_fix",
    "verify_post_heal_committed_artifacts",
]
