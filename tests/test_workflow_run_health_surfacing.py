"""PR8 owner surfacing for workflow_run_health registry."""

from __future__ import annotations

import json
from pathlib import Path

from value_investor.ops_finding_lanes import ops_monitor_github_actions_exit_code
from value_investor.ops_monitor import (
    OpsFinding,
    OpsMonitorReport,
    format_ops_monitor_html,
    format_ops_monitor_text,
)
from value_investor.workflow_run_health import (
    MAIN_WORKFLOW_FAILED_PREFIX,
    WORKFLOW_FAILURE_STREAK_PREFIX,
)
from value_investor.workflow_run_health_surfacing import (
    HUB_STORE_FILENAME,
    TASK_REF,
    build_registry_hub_items_from_store,
    refresh_workflow_run_health_hub,
    split_registry_open_and_fixed,
)


def _main_fail(display: str = "CI Main Nightly") -> OpsFinding:
    return OpsFinding(
        severity="fail",
        category="workflows",
        title=f"{MAIN_WORKFLOW_FAILED_PREFIX} {display}",
        summary="unresolved",
        email_highlight=True,
    )


def test_split_registry_open_and_fixed():
    open_f = _main_fail()
    fixed_f = OpsFinding(
        severity="fail",
        category="workflows",
        title=f"{WORKFLOW_FAILURE_STREAK_PREFIX} CI Main Nightly",
        summary="streak",
        fixed=True,
        action_taken="dispatched recovery",
        email_highlight=True,
    )
    other = OpsFinding(severity="fail", category="data", title="Other fail", summary="x")
    open_rows, fixed_rows = split_registry_open_and_fixed([open_f, fixed_f, other])
    assert len(open_rows) == 1
    assert open_rows[0].title.startswith(MAIN_WORKFLOW_FAILED_PREFIX)
    assert len(fixed_rows) == 1
    assert fixed_rows[0].title.startswith(WORKFLOW_FAILURE_STREAK_PREFIX)


def test_email_shows_open_and_fixed_sections():
    report = OpsMonitorReport(
        run_at="2026-12-30T00:00:00+00:00",
        overall="fail",
        findings=[
            _main_fail(),
            OpsFinding(
                severity="fail",
                category="workflows",
                title=f"{MAIN_WORKFLOW_FAILED_PREFIX} FTSE Ingest Loop",
                summary="healing",
                fixed=True,
                action_taken="rerun queued",
                email_highlight=True,
            ),
        ],
    )
    text = format_ops_monitor_text(report)
    assert "workflow_run_health registry" in text
    assert "Still open:" in text
    assert "Fixed during this ops pass" in text
    html = format_ops_monitor_html(report)
    assert "Still open" in html
    assert "Fixed during this pass" in html


def test_refresh_hub_snapshot_status(tmp_path: Path):
    registry = {
        "workflows": {
            "ci-main-nightly.yml": {
                "name": "CI Main Nightly",
                "unresolved_failures": 1,
                "rca_class": "regression_ci",
                "latest_failure_url": "https://example/run/1",
            },
            "ingest-loop.yml": {
                "name": "FTSE Ingest Loop",
                "unresolved_failures": 0,
            },
        }
    }
    (tmp_path / "workflow_run_health.json").write_text(json.dumps(registry), encoding="utf-8")
    findings = [
        _main_fail(),
        OpsFinding(
            severity="fail",
            category="workflows",
            title=f"{MAIN_WORKFLOW_FAILED_PREFIX} FTSE Ingest Loop",
            summary="x",
            fixed=True,
            email_highlight=True,
        ),
    ]
    payload = refresh_workflow_run_health_hub(findings, data_dir=tmp_path)
    assert payload["open_count"] == 1
    assert (tmp_path / HUB_STORE_FILENAME).is_file()
    items = payload["items"]
    assert len(items) == 1
    assert items[0]["status"] == "open"


def test_build_registry_hub_items_marks_fixed_in_pass():
    store = {
        "workflows": {
            "ci-main-nightly.yml": {
                "name": "CI Main Nightly",
                "unresolved_failures": 1,
            }
        }
    }
    findings = [
        OpsFinding(
            severity="fail",
            category="workflows",
            title=f"{MAIN_WORKFLOW_FAILED_PREFIX} CI Main Nightly",
            summary="x",
            fixed=True,
            action_taken="recovery in flight",
        )
    ]
    items = build_registry_hub_items_from_store(store, findings=findings)
    assert items[0]["status"] == "fixed_in_pass"
    assert items[0]["action_taken"] == "recovery in flight"


def test_d3_exit_code_fixed_vs_open():
    open_fail = _main_fail()
    assert ops_monitor_github_actions_exit_code([open_fail]) == 1
    healed = OpsFinding(
        severity="fail",
        category="workflows",
        title="Main workflow failed: X",
        summary="",
        fixed=True,
    )
    assert ops_monitor_github_actions_exit_code([healed]) == 0
    assert ops_monitor_github_actions_exit_code([open_fail, healed]) == 1


def test_daily_hub_task_ref_constant():
    assert TASK_REF == "gha:main-ci-red"
