"""Draft supervised engineering tasks from non-pytest workflow failure logs."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from value_investor.engineering_tasks import (
    BLOCKED_PATHS,
    TERMINAL_TASK_STATUSES,
    EngineeringTask,
    _allowed_paths_for_area,
    _default_acceptance_criteria,
    _merge_task_rows,
    load_engineering_tasks,
)
from value_investor.storage import write_json

COMMITTED_TASKS_PATH = Path("docs/data/engineering_tasks.json")

_WORKFLOW_SIGNATURES: tuple[dict[str, Any], ...] = (
    {
        "workflow": "library-grow.yml",
        "patterns": (r"JSONDecodeError.*last_ladder", r"json\.decoder\.JSONDecodeError"),
        "title": "Workflow fix: library ladder last_ladder.json parse failure",
        "area": "ops",
        "allowed_paths": [
            ".github/workflows/library-grow.yml",
            "src/value_investor/library_ladder.py",
            "tests/test_library_ladder.py",
        ],
    },
    # Prefer timeout-specific match before the broad HTTP/ingest patterns so
    # GHA step kills are not drafted as CurlError eng tasks (L408).
    {
        "workflow": "ingest-loop.yml",
        "patterns": (r"CurlError", r"HTTPError", r"curl_cffi"),
        "title": "Workflow fix: ingest-loop HTTP/curl failure on main",
        "area": "ingest",
        "allowed_paths": [
            ".github/workflows/ingest-loop.yml",
            "src/value_investor/ingest_loop.py",
            "src/value_investor/research/ingest_improvement.py",
            "tests/test_ingest_loop.py",
        ],
    },
    {
        "workflow": "ingest-loop.yml",
        "patterns": (
            r"The action 'Run weekday ingest loop' has timed out after \d+ minutes",
            r"ftse-ingest-loop hit outer wall-clock timeout",
        ),
        "title": "Workflow fix: ingest-loop GHA step timeout on main",
        "area": "ingest",
        "skip_draft": True,
        "skip_reason": (
            "GHA step/outer wall-clock timeout after soft runtime_cutoff is handled by "
            "budget-includes-discovery + workflow timeout headroom; do not mint a "
            "high-priority eng task that blocks compile-cap drain."
        ),
        "allowed_paths": [
            ".github/workflows/ingest-loop.yml",
            "src/value_investor/ingest_loop.py",
            "src/value_investor/research/ingest_improvement.py",
            "src/value_investor/ingest_discovery_scan.py",
            "tests/test_ingest_loop.py",
        ],
    },
    # Prefer the main-moved push race before the broad ingest patterns.
    # 12 Dec 2026 runs 48904804066 and 48941404934 exhausted 4 attempts
    # (`fetch first`) and were left as unmatched:ingest-loop.yml.
    {
        "workflow": "ingest-loop.yml",
        "patterns": (
            r"(?:fetch first|cannot lock ref|non-fast-forward)"
            r".*Failed to push ingest artifacts after \d+ attempts",
            r"Failed to push ingest artifacts after \d+ attempts while main moved",
        ),
        "title": "Workflow fix: ingest-loop main push race on main",
        "area": "ingest",
        "skip_draft": True,
        "skip_reason": (
            "Weekday ingest artifacts were written; the push lost a main-moved "
            "race (fetch first / cannot lock ref). "
            "scripts/push_ingest_loop_artifacts.sh rebases that commit onto "
            "main and retries until it lands or the same artifacts are already "
            "on main. "
            "Do not mint a high-priority eng task that blocks compile-cap drain."
        ),
        "allowed_paths": [
            "scripts/push_ingest_loop_artifacts.sh",
            "tests/test_push_ingest_loop_artifacts.py",
            "tests/test_workflow_failure_tasks.py",
        ],
    },
    {
        "workflow": "ingest-loop.yml",
        "patterns": (r"ingest.improvement", r"ftse-ingest-loop"),
        "title": "Workflow fix: ingest-loop failure on main",
        "area": "ingest",
        "allowed_paths": [
            ".github/workflows/ingest-loop.yml",
            "src/value_investor/ingest_loop.py",
            "src/value_investor/research/ingest_improvement.py",
            "tests/test_ingest_loop.py",
        ],
    },
    {
        "workflow": "email-report.yml",
        "patterns": (r"ftse-email", r"email.report", r"SMTP", r"post_run_review"),
        "title": "Workflow fix: Sunday email report failure",
        "area": "ops",
        "allowed_paths": [
            ".github/workflows/email-report.yml",
            "src/value_investor/email_agent.py",
            "tests/test_email.py",
        ],
    },
    {
        "workflow": "analysis-review.yml",
        "patterns": (r"analysis.review", r"ftse-analysis-review"),
        "title": "Workflow fix: analysis review failure",
        "area": "ops",
        "allowed_paths": [
            ".github/workflows/analysis-review.yml",
            "src/value_investor/analysis_review.py",
            "tests/test_analysis_review.py",
        ],
    },
    {
        "workflow": "library-model-review.yml",
        "patterns": (
            r"model.review",
            r"agent_model_policy",
            r"review_model",
            r"recommend_cheapest_model",
        ),
        "title": "Workflow fix: library model review failure",
        "area": "ops",
        "allowed_paths": [
            ".github/workflows/library-model-review.yml",
            "src/value_investor/agent_model_policy.py",
            "docs/data/library/policy.json",
            "tests/test_agent_model_policy.py",
        ],
    },
    {
        "workflow": "data-backup.yml",
        "patterns": (
            r"ftse-data-backup",
            r"data.backup",
            r"BACKUP_",
            r"tarfile",
            r"manifest",
        ),
        "title": "Workflow fix: data backup failure",
        "area": "ops",
        "allowed_paths": [
            ".github/workflows/data-backup.yml",
            "src/value_investor/data_backup.py",
            "src/value_investor/data_backup_cli.py",
            "tests/test_data_backup.py",
        ],
    },
    {
        "workflow": "paper-auto.yml",
        "patterns": (
            r"paper.auto",
            r"ftse-paper",
            r"paper_automation",
            r"surveillance",
        ),
        "title": "Workflow fix: paper automation failure",
        "area": "ops",
        "allowed_paths": [
            ".github/workflows/paper-auto.yml",
            "src/value_investor/paper_automation.py",
            "docs/data/paper_automation/",
            "tests/test_paper_automation.py",
        ],
    },
    {
        "workflow": "horizon-scan.yml",
        "patterns": (
            r"horizon.scan",
            r"ftse-horizon",
            r"horizon_scan",
            r"compile_horizon_tasks",
        ),
        "title": "Workflow fix: horizon scan failure",
        "area": "ops",
        "allowed_paths": [
            ".github/workflows/horizon-scan.yml",
            "src/value_investor/horizon_scan.py",
            "src/value_investor/horizon_scan_cli.py",
            "docs/data/horizon_scan.json",
            "tests/test_horizon_scan.py",
        ],
    },
    {
        "workflow": "automation-orchestrator.yml",
        "patterns": (
            r"orchestrator",
            r"dispatch_github_workflow",
            r"workflow_dispatch",
            r"automation.orchestrator",
        ),
        "title": "Workflow fix: automation orchestrator failure",
        "area": "ops",
        "allowed_paths": [
            ".github/workflows/automation-orchestrator.yml",
            "scripts/dispatch_orchestrator.sh",
            "scripts/dispatch_github_workflow.sh",
            "src/value_investor/automation_status.py",
            "tests/test_import_cron_jobs.py",
        ],
    },
)

_LIBRARY_INGEST_FAILURE_PATHS = [
    "src/value_investor/scoring/",
    "src/value_investor/summary.py",
    "src/value_investor/library_screen.py",
    "src/value_investor/library_ingest_dispatch.py",
    "src/value_investor/library_ingest_escalation.py",
    "src/value_investor/library_ingest_loop.py",
    "tests/test_pipeline.py",
    "tests/test_summary.py",
    "tests/test_workflow_failure_tasks.py",
]

_GENERIC_WORKFLOW_SPECS: dict[str, dict[str, Any]] = {
    "euro-ingest-loop.yml": {
        "workflow": "euro-ingest-loop.yml",
        "title": "Workflow fix: euro library ingest loop failure",
        "area": "scoring",
        "allowed_paths": [
            ".github/workflows/euro-ingest-loop.yml",
            *_LIBRARY_INGEST_FAILURE_PATHS,
        ],
    },
    "library-ingest-sprint.yml": {
        "workflow": "library-ingest-sprint.yml",
        "title": "Workflow fix: library ingest sprint failure",
        "area": "scoring",
        "allowed_paths": [
            ".github/workflows/library-ingest-sprint.yml",
            *_LIBRARY_INGEST_FAILURE_PATHS,
        ],
    },
    "library-ingest-sprint-2.yml": {
        "workflow": "library-ingest-sprint-2.yml",
        "title": "Workflow fix: library ingest sprint 2 failure",
        "area": "scoring",
        "allowed_paths": [
            ".github/workflows/library-ingest-sprint-2.yml",
            *_LIBRARY_INGEST_FAILURE_PATHS,
        ],
    },
    "library-ingest-maintenance.yml": {
        "workflow": "library-ingest-maintenance.yml",
        "title": "Workflow fix: library ingest maintenance failure",
        "area": "scoring",
        "allowed_paths": [
            ".github/workflows/library-ingest-maintenance.yml",
            *_LIBRARY_INGEST_FAILURE_PATHS,
        ],
    },
    "library-model-review.yml": {
        "workflow": "library-model-review.yml",
        "title": "Workflow fix: library model review failure",
        "area": "ops",
        "allowed_paths": [
            ".github/workflows/library-model-review.yml",
            "src/value_investor/agent_model_policy.py",
            "docs/data/library/policy.json",
            "tests/test_agent_model_policy.py",
        ],
    },
    "data-backup.yml": {
        "workflow": "data-backup.yml",
        "title": "Workflow fix: data backup failure",
        "area": "ops",
        "allowed_paths": [
            ".github/workflows/data-backup.yml",
            "src/value_investor/data_backup.py",
            "src/value_investor/data_backup_cli.py",
            "tests/test_data_backup.py",
        ],
    },
    "paper-auto.yml": {
        "workflow": "paper-auto.yml",
        "title": "Workflow fix: paper automation failure",
        "area": "ops",
        "allowed_paths": [
            ".github/workflows/paper-auto.yml",
            "src/value_investor/paper_automation.py",
            "docs/data/paper_automation/",
            "tests/test_paper_automation.py",
        ],
    },
    "horizon-scan.yml": {
        "workflow": "horizon-scan.yml",
        "title": "Workflow fix: horizon scan failure",
        "area": "ops",
        "allowed_paths": [
            ".github/workflows/horizon-scan.yml",
            "src/value_investor/horizon_scan.py",
            "src/value_investor/horizon_scan_cli.py",
            "docs/data/horizon_scan.json",
            "tests/test_horizon_scan.py",
        ],
    },
    "automation-orchestrator.yml": {
        "workflow": "automation-orchestrator.yml",
        "title": "Workflow fix: automation orchestrator failure",
        "area": "ops",
        "allowed_paths": [
            ".github/workflows/automation-orchestrator.yml",
            "scripts/dispatch_orchestrator.sh",
            "scripts/dispatch_github_workflow.sh",
            "src/value_investor/automation_status.py",
            "tests/test_import_cron_jobs.py",
        ],
    },
}

_FAILURE_LOG_MARKERS = re.compile(
    r"(?i)(##\[error\]|process completed with exit code [1-9]|traceback \(most recent|"
    r"AssertionError|fatal error|command failed)",
)
_DISPATCH_403_RE = re.compile(
    r"could not create workflow dispatch event|HTTP 403: Resource not accessible by integration",
    re.IGNORECASE,
)
_FLAKE_RE = re.compile(
    r"The (?:job|run) was not acquired by Runner|higher priority waiting request|"
    r"startup_failure",
    re.IGNORECASE,
)
_DISPATCH_403_ALLOWED = (
    "src/value_investor/gha_secret_hygiene.py",
    "tests/test_gha_secret_hygiene.py",
)


def _looks_like_failure_log(log_text: str) -> bool:
    text = (log_text or "").strip()
    if not text:
        return False
    return bool(_FAILURE_LOG_MARKERS.search(text))


def is_dispatch_403_log(log_text: str) -> bool:
    return bool(_DISPATCH_403_RE.search(log_text or ""))


def is_known_gha_flake_log(log_text: str) -> bool:
    return bool(_FLAKE_RE.search(log_text or ""))


def _dispatch_403_signature(workflow_file: str) -> dict[str, Any]:
    yaml_path = f".github/workflows/{workflow_file}"
    return {
        "workflow": workflow_file,
        "patterns": (
            r"could not create workflow dispatch event",
            r"HTTP 403: Resource not accessible by integration",
        ),
        "title": "Workflow fix: GITHUB_TOKEN needs actions: write for workflow_dispatch",
        "area": "ops",
        "kind": "dispatch_403",
        "allowed_paths": [yaml_path, *_DISPATCH_403_ALLOWED],
    }


def match_workflow_failure_signature(
    workflow_file: str,
    log_text: str,
) -> dict[str, Any] | None:
    """Return the first matching workflow failure signature for *workflow_file*."""
    workflow_file = str(workflow_file or "").strip()
    text = log_text or ""
    if workflow_file and is_dispatch_403_log(text):
        return _dispatch_403_signature(workflow_file)
    for spec in _WORKFLOW_SIGNATURES:
        if str(spec.get("workflow") or "") != workflow_file:
            continue
        for pattern in spec.get("patterns") or ():
            if re.search(pattern, text, re.IGNORECASE | re.DOTALL):
                return dict(spec)
    generic = _GENERIC_WORKFLOW_SPECS.get(workflow_file)
    if generic is not None and _looks_like_failure_log(text):
        return dict(generic)
    return None


_HARD_FAILURE_CONCLUSIONS = frozenset({"failure", "timed_out", "action_required"})


def classify_workflow_failure_dispatch(
    workflow_file: str,
    log_text: str,
    *,
    run_conclusion: str | None = None,
) -> dict[str, Any]:
    """Classify a failed run: allowlisted draft, skip/flake, or Daily-hub bundle."""
    workflow_file = str(workflow_file or "").strip()
    text = log_text or ""
    conclusion = str(run_conclusion or "").lower()
    if is_known_gha_flake_log(text):
        return {
            "action": "ignore",
            "kind": "flake",
            "signature": None,
            "proposed_solution": (
                "Known GHA flake (runner acquisition / cancelled supersede / "
                "startup_failure) — re-run or ignore; see docs/ops/github-actions-flakes.md."
            ),
        }
    signature = match_workflow_failure_signature(workflow_file, text)
    if signature and signature.get("skip_draft"):
        return {
            "action": "ignore",
            "kind": "skip_draft",
            "signature": signature,
            "proposed_solution": str(signature.get("skip_reason") or "skip_draft"),
        }
    if signature:
        kind = str(signature.get("kind") or "signature")
        if kind == "dispatch_403" or is_dispatch_403_log(text):
            return {
                "action": "draft",
                "kind": "dispatch_403",
                "signature": signature,
                "proposed_solution": (
                    f"Set `permissions.actions: write` on `{workflow_file}` "
                    "(same as email-report.yml) so GITHUB_TOKEN can "
                    "`gh workflow run`. Keep dispatch `continue-on-error` so a "
                    "403 cannot skip later jobs."
                ),
            }
        return {
            "action": "draft",
            "kind": kind,
            "signature": signature,
            "proposed_solution": (
                f"Matched workflow-failure signature for `{workflow_file}` — "
                "supervised engineering task (not Daily-hub)."
            ),
        }
    if _looks_like_failure_log(text):
        return {
            "action": "hub",
            "kind": f"unmatched:{workflow_file or 'unknown'}",
            "signature": None,
            "proposed_solution": (
                f"Inspect failed run logs for `{workflow_file}`. If it matches "
                "docs/ops/github-actions-flakes.md, re-run or ignore. Otherwise "
                "add a workflow-failure signature or a supervised YAML/code fix; "
                "Discuss if scope is unclear. Do not auto-patch pytest/logic."
            ),
        }
    if conclusion in _HARD_FAILURE_CONCLUSIONS:
        return {
            "action": "hub",
            "kind": "log_unavailable",
            "signature": None,
            "proposed_solution": (
                f"Hard failure ({conclusion}) on `{workflow_file or 'unknown'}` but job "
                "log empty or unavailable — inspect in Daily hub; not a flake."
            ),
        }
    if conclusion == "cancelled":
        return {
            "action": "ignore",
            "kind": "cancelled",
            "signature": None,
            "proposed_solution": (
                "Run cancelled (superseded or manual); overnight pass skips log fetch."
            ),
        }
    return {
        "action": "ignore",
        "kind": "no_failure_markers",
        "signature": None,
        "proposed_solution": "No failure markers in log excerpt.",
    }


# Backward-compatible alias for draft/hub routing (RCA: workflow_failure_classifier).
classify_workflow_failure = classify_workflow_failure_dispatch


def _next_engineering_seq(existing_rows: list[dict[str, Any]], run_stamp: str) -> int:
    prefix = f"eng-{run_stamp}-"
    used = [
        int(str(row.get("id") or "").removeprefix(prefix))
        for row in existing_rows
        if str(row.get("id") or "").startswith(prefix)
        and str(row.get("id") or "").removeprefix(prefix).isdigit()
    ]
    return max(used, default=0) + 1


def draft_workflow_failure_task(
    *,
    workflow_file: str,
    log_text: str,
    run_id: int | str | None = None,
    run_url: str | None = None,
    tasks_path: Path = COMMITTED_TASKS_PATH,
    signature: dict[str, Any] | None = None,
) -> list[str]:
    """Queue a scoped workflow-failure engineering task when logs match a signature."""
    signature = signature or match_workflow_failure_signature(workflow_file, log_text)
    if signature is None:
        return []
    if signature.get("skip_draft"):
        return []

    title = str(signature.get("title") or f"Workflow fix: {workflow_file}")[:160]
    title_key = title.strip().lower()
    area = str(signature.get("area") or "ops")
    allowed_paths = list(signature.get("allowed_paths") or _allowed_paths_for_area(area))

    payload = load_engineering_tasks(tasks_path)
    existing_rows = list(payload.get("tasks") or [])
    for row in existing_rows:
        if str(row.get("status") or "open") in TERMINAL_TASK_STATUSES:
            continue
        if str(row.get("title") or "").strip().lower() == title_key:
            return []
        if (
            str(row.get("source") or "") == "workflow_failure"
            and str(row.get("status") or "") == "open"
            and str((row.get("evidence") or {}).get("workflow") or "") == workflow_file
        ):
            return []

    run_stamp = datetime.now(UTC).strftime("%Y%m%d")
    seq = _next_engineering_seq(existing_rows, run_stamp)
    task_id = f"eng-{run_stamp}-{seq:02d}"
    summary_bits = [
        f"GitHub workflow {workflow_file} failed on main.",
        "Investigate the failed run log and fix the workflow or underlying code within allowed_paths.",
    ]
    if run_url:
        summary_bits.append(f"Run: {run_url}")

    drafted = EngineeringTask(
        id=task_id,
        area=area,
        title=title,
        summary=" ".join(summary_bits)[:500],
        priority="high",
        priority_score=90.0,
        source="workflow_failure",
        evidence={
            "workflow": workflow_file,
            "run_id": str(run_id) if run_id is not None else None,
            "run_url": run_url,
            "signature": signature.get("patterns"),
        },
        acceptance_criteria=_default_acceptance_criteria(area, allowed_paths),
        allowed_paths=allowed_paths,
        blocked_paths=list(BLOCKED_PATHS),
    )

    merged_rows = _merge_task_rows(existing_rows, [drafted])
    payload = {
        **payload,
        "compiled_at": datetime.now(UTC).isoformat(),
        "task_count": len(merged_rows),
        "tasks": merged_rows,
        "workflow_failure_compiled": True,
    }
    tasks_path = Path(tasks_path)
    tasks_path.parent.mkdir(parents=True, exist_ok=True)
    write_json(tasks_path, payload, compact=False)
    return [task_id]


def respond_to_workflow_failure(
    *,
    workflow_file: str,
    log_text: str,
    run_id: int | str | None = None,
    run_url: str | None = None,
    tasks_path: Path = COMMITTED_TASKS_PATH,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    """Draft an allowlisted eng task, or append onto the Daily-hub GHA bundle."""
    classification = classify_workflow_failure_dispatch(workflow_file, log_text)
    action = str(classification.get("action") or "ignore")
    drafted: list[str] = []
    hub_recorded = False
    hub_appended = False
    if action == "draft":
        drafted = draft_workflow_failure_task(
            workflow_file=workflow_file,
            log_text=log_text,
            run_id=run_id,
            run_url=run_url,
            tasks_path=tasks_path,
            signature=classification.get("signature"),
        )
    elif action == "hub":
        from value_investor.gha_failure_triage import record_gha_failure_triage

        result = record_gha_failure_triage(
            workflow_file=workflow_file,
            kind=str(classification.get("kind") or ""),
            proposed_solution=str(classification.get("proposed_solution") or ""),
            run_id=run_id,
            run_url=run_url,
            data_dir=data_dir or Path("docs/data"),
        )
        hub_recorded = bool(result.get("recorded"))
        hub_appended = bool(result.get("appended"))
    return {
        "drafted": drafted,
        "hub_recorded": hub_recorded,
        "hub_appended": hub_appended,
        "changed": bool(drafted or hub_recorded),
        "classification": {
            "action": action,
            "kind": classification.get("kind"),
            "proposed_solution": classification.get("proposed_solution"),
        },
    }


__all__ = [
    "classify_workflow_failure_dispatch",
    "classify_workflow_failure",
    "draft_workflow_failure_task",
    "is_dispatch_403_log",
    "is_known_gha_flake_log",
    "match_workflow_failure_signature",
    "respond_to_workflow_failure",
]
