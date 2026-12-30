"""Root-cause classification for failed GitHub Actions workflow runs (PR1+2).

Maps logs and run metadata to fix-authority buckets. Dispatch routing
(draft vs hub vs ignore) stays in ``workflow_failure_tasks.classify_workflow_failure_dispatch``.
"""

from __future__ import annotations

import re
from typing import Any

from value_investor.workflow_failure_tasks import (
    is_dispatch_403_log,
    is_known_gha_flake_log,
    match_workflow_failure_signature,
)

RCA_TRANSIENT_INFRA = "transient_infra"
RCA_REGRESSION_CI = "regression_ci"
RCA_REGRESSION_ARTIFACT = "regression_artifact"
RCA_DATA_STUCK = "data_stuck"
RCA_META_CONFIG = "meta_config"
RCA_UNKNOWN = "unknown"
RCA_FINDINGS_EXIT = "findings_exit"

OPS_MONITOR_WORKFLOW = "ops-monitor.yml"

_PYTEST_FAIL_RE = re.compile(r"\b=F+\b|FAILED tests/|pytest.*failed", re.I)
_ARTIFACT_RE = re.compile(
    r"committed_data|check-pairs|pair drift|invariants failed|Committed artifact",
    re.I,
)
_DATA_STUCK_RE = re.compile(
    r"handoff no.progress|set.aside|GIMB|stalled ingest|buy.tier filing ingest",
    re.I,
)
_META_JSON_RE = re.compile(r"JSONDecodeError|Expecting.*delimiter", re.I)
_PUSH_RACE_RE = re.compile(r"failed to push some refs|\[rejected\].*fetch first", re.I)
_FINDINGS_EXIT_LOG_RE = re.compile(
    r"ftse-ops-monitor exited [1-9]|monitor_rc=[1-9]",
    re.I,
)


STOPPED_RUN_CONCLUSIONS_FOR_ALIVE = frozenset(
    {"failure", "timed_out", "action_required", "startup_failure"}
)


def is_ops_monitor_findings_exit_run(jobs: list[dict[str, Any]]) -> bool:
    """True when ops-monitor failed only on the intentional findings gate (not a crash)."""
    for job in jobs:
        if str(job.get("name") or "") != "monitor":
            continue
        steps = list(job.get("steps") or [])
        by_name = {str(step.get("name") or ""): str(step.get("conclusion") or "") for step in steps}
        run_ops = by_name.get("Run ops monitor")
        fail_gate = by_name.get("Fail job if ops monitor exited non-zero")
        if run_ops != "success" or fail_gate != "failure":
            return False
        for step in steps:
            name = str(step.get("name") or "")
            concl = str(step.get("conclusion") or "")
            if concl != "failure":
                continue
            if name == "Fail job if ops monitor exited non-zero":
                continue
            return False
        return True
    return False


def failure_signature_key(workflow_file: str, log_text: str) -> str:
    """Stable key for streak detection across runs."""
    spec = match_workflow_failure_signature(workflow_file, log_text)
    if spec:
        kind = str(spec.get("kind") or "signature")
        title = str(spec.get("title") or "")[:120]
        return f"sig:{kind}:{title}"
    text = log_text or ""
    for line in reversed(text.splitlines()):
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("##[error]") or "Error:" in stripped or "FAILED" in stripped:
            return f"line:{stripped[:160]}"
    return "unknown"


def classify_workflow_failure(
    workflow_file: str,
    log_text: str,
    *,
    run_id: int | str | None = None,
    run_conclusion: str | None = None,
    run_jobs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Classify a failed run for the workflow_run_health registry and fix ladder."""
    workflow_file = str(workflow_file or "").strip()
    text = log_text or ""
    conclusion = str(run_conclusion or "").lower()
    if (
        workflow_file == OPS_MONITOR_WORKFLOW
        and run_jobs
        and is_ops_monitor_findings_exit_run(run_jobs)
    ):
        return {
            "rca_class": RCA_FINDINGS_EXIT,
            "signature_key": "findings_exit:ops_monitor_gate",
            "run_id": run_id,
            "dispatch_action": "ignore",
            "dispatch_kind": "findings_exit",
            "proposed_solution": (
                "Intentional non-zero exit after unfixed ops findings — not an ops-monitor crash."
            ),
        }
    if workflow_file == OPS_MONITOR_WORKFLOW and _FINDINGS_EXIT_LOG_RE.search(text):
        if "check crashed" not in text.lower() and "traceback" not in text.lower():
            return {
                "rca_class": RCA_FINDINGS_EXIT,
                "signature_key": "findings_exit:ops_monitor_log",
                "run_id": run_id,
                "dispatch_action": "ignore",
                "dispatch_kind": "findings_exit",
                "proposed_solution": (
                    "Ops monitor exit gate fired; treat as findings-driven failure, not workflow crash."
                ),
            }
    signature_key = failure_signature_key(workflow_file, text)

    from value_investor.workflow_failure_tasks import classify_workflow_failure_dispatch

    dispatch = classify_workflow_failure_dispatch(
        workflow_file,
        text,
        run_conclusion=run_conclusion,
    )
    dispatch_kind = str(dispatch.get("kind") or "")
    dispatch_action = str(dispatch.get("action") or "")

    rca: str
    if is_known_gha_flake_log(text) or dispatch_kind in {"flake", "cancelled", "skip_draft"}:
        rca = RCA_TRANSIENT_INFRA
    elif _PUSH_RACE_RE.search(text):
        rca = RCA_TRANSIENT_INFRA
    elif is_dispatch_403_log(text) or dispatch_kind == "dispatch_403":
        rca = RCA_META_CONFIG
    elif _META_JSON_RE.search(text):
        rca = RCA_META_CONFIG
    elif _ARTIFACT_RE.search(text):
        rca = RCA_REGRESSION_ARTIFACT
    elif _DATA_STUCK_RE.search(text):
        rca = RCA_DATA_STUCK
    elif _PYTEST_FAIL_RE.search(text) or workflow_file in {
        "ci-main-nightly.yml",
        "ci-data-invariants.yml",
        "ci.yml",
    }:
        rca = RCA_REGRESSION_CI
    elif dispatch_action == "draft":
        area = str((dispatch.get("signature") or {}).get("area") or "")
        rca = RCA_DATA_STUCK if area in {"ingest", "data"} else RCA_REGRESSION_CI
    elif dispatch_action == "hub" or conclusion in {"failure", "timed_out", "action_required"}:
        rca = RCA_UNKNOWN
    else:
        rca = RCA_TRANSIENT_INFRA

    return {
        "rca_class": rca,
        "signature_key": signature_key,
        "run_id": run_id,
        "dispatch_action": dispatch_action,
        "dispatch_kind": dispatch_kind,
        "proposed_solution": dispatch.get("proposed_solution"),
    }


def run_counts_as_workflow_schedule_success(
    workflow_file: str,
    run: dict[str, Any],
    *,
    run_jobs: list[dict[str, Any]] | None = None,
) -> bool:
    """True when a completed main run satisfies schedule freshness (not a missed slot)."""
    conclusion = str(run.get("conclusion") or "")
    if conclusion == "success":
        return True
    if (
        workflow_file == OPS_MONITOR_WORKFLOW
        and conclusion in STOPPED_RUN_CONCLUSIONS_FOR_ALIVE
        and run_jobs
        and is_ops_monitor_findings_exit_run(run_jobs)
    ):
        return True
    return False


__all__ = [
    "OPS_MONITOR_WORKFLOW",
    "STOPPED_RUN_CONCLUSIONS_FOR_ALIVE",
    "RCA_DATA_STUCK",
    "RCA_FINDINGS_EXIT",
    "RCA_META_CONFIG",
    "RCA_REGRESSION_ARTIFACT",
    "RCA_REGRESSION_CI",
    "RCA_TRANSIENT_INFRA",
    "RCA_UNKNOWN",
    "classify_workflow_failure",
    "failure_signature_key",
    "is_ops_monitor_findings_exit_run",
    "run_counts_as_workflow_schedule_success",
]
