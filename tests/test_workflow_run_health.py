"""Tier-0 workflow_run_health registry and classifier (PR1+PR2)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from value_investor.ops_monitor import (
    OpsFinding,
    OpsMonitorReport,
    findings_email_highlights,
    format_ops_monitor_html,
    format_ops_monitor_text,
)
from value_investor.workflow_failure_classifier import (
    RCA_REGRESSION_CI,
    RCA_TRANSIENT_INFRA,
    classify_workflow_failure,
)
from value_investor.workflow_run_health import (
    MAIN_WORKFLOW_FAILED_PREFIX,
    NIGHTLY_CI_RED_ON_MAIN_TITLE,
    TIER_0_WORKFLOW_SPECS,
    build_tier0_registry,
    check_workflow_run_health,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "workflow_run_health"
NOW = datetime(2026, 12, 29, 20, 0, tzinfo=UTC)


def _load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def test_classify_workflow_failure_rca_pytest():
    log = "FAILED tests/test_foo.py::test_bar - AssertionError"
    out = classify_workflow_failure("ci-main-nightly.yml", log, run_conclusion="failure")
    assert out["rca_class"] == RCA_REGRESSION_CI
    assert out["signature_key"].startswith(("sig:", "line:"))


def test_classify_workflow_failure_rca_push_race():
    log = """
 ! [rejected]            HEAD -> main (fetch first)
error: failed to push some refs
"""
    out = classify_workflow_failure("ingest-loop.yml", log, run_conclusion="failure")
    assert out["rca_class"] == RCA_TRANSIENT_INFRA


def test_build_tier0_registry_uses_bounded_api(tmp_path: Path):
    calls: list[str] = []

    def fake_api(path: str, *, token: str) -> dict:
        calls.append(path)
        if "ci-main-nightly.yml" in path:
            return _load("ci_main_nightly_runs.json")
        if "runs/9002/jobs" in path:
            return _load("ci_main_nightly_jobs.json")
        if "ingest-loop.yml" in path:
            return _load("ingest_loop_runs_ok.json")
        return {"workflow_runs": []}

    def fake_log(job_id: int, *, repo: str, token: str, max_bytes: int = 0) -> str:
        return "FAILED tests/test_foo.py::test_bar - AssertionError: nah"

    store, _raw = build_tier0_registry(
        repo="o/r",
        token="t",
        now=NOW,
        api_get=fake_api,
        job_log_text=fake_log,
    )
    assert store["api_calls_used"] == len(TIER_0_WORKFLOW_SPECS) + 1
    nightly = store["workflows"]["ci-main-nightly.yml"]
    assert nightly["unresolved_failures"] == 1
    assert nightly["rca_class"] == RCA_REGRESSION_CI
    assert store["workflows"]["ingest-loop.yml"]["unresolved_failures"] == 0


def test_check_workflow_run_health_emits_fail_and_highlight(tmp_path: Path):
    def fake_api(path: str, *, token: str) -> dict:
        if "ci-main-nightly.yml" in path and "/jobs" not in path:
            return _load("ci_main_nightly_runs.json")
        if "runs/9002/jobs" in path:
            return _load("ci_main_nightly_jobs.json")
        return {
            "workflow_runs": [
                {
                    "id": 1,
                    "conclusion": "success",
                    "created_at": NOW.isoformat().replace("+00:00", "Z"),
                    "event": "schedule",
                    "head_branch": "main",
                }
            ]
        }

    def fake_log(*_a, **_k) -> str:
        return "FAILED tests/test_x.py::test_y"

    findings = check_workflow_run_health(
        repo="o/r",
        token="t",
        data_dir=tmp_path,
        now=NOW,
        api_get=fake_api,
        job_log_text=fake_log,
        active_runs=lambda _wf: [],
    )
    titles = [f.title for f in findings]
    assert any(t.startswith(MAIN_WORKFLOW_FAILED_PREFIX) for t in titles)
    assert NIGHTLY_CI_RED_ON_MAIN_TITLE in titles
    main_fail = next(f for f in findings if f.title.startswith(MAIN_WORKFLOW_FAILED_PREFIX))
    assert main_fail.severity == "fail"
    assert main_fail.email_highlight is True
    assert (tmp_path / "workflow_run_health.json").is_file()


def test_email_highlight_section():
    report = OpsMonitorReport(
        run_at=NOW.isoformat(),
        overall="fail",
        findings=[
            OpsFinding(
                severity="fail",
                category="workflows",
                title="Main workflow failed: CI Main Nightly",
                summary="latest red",
                email_highlight=True,
            )
        ],
    )
    assert findings_email_highlights(report.findings)
    assert "TIER-0 MAIN CI" in format_ops_monitor_text(report)
    assert "Tier-0 main CI" in format_ops_monitor_html(report)
