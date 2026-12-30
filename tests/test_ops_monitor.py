"""Tests for operational health monitor."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from pinned_time import weekday_noon_utc

from value_investor.backtest import BENCHMARK_TICKER
from value_investor.engineering_tasks import load_engineering_tasks
from value_investor.ops_monitor import (
    MONITORED_WORKFLOWS,
    OpsFinding,
    OpsMonitorReport,
    _adjust_overnight_ops_finding,
    _is_orphaned_pr_open_task,
    _overall_status,
    apply_auto_fixes,
    check_backtest_history,
    check_committed_json,
    check_cron_job_org_import_job_id_gaps,
    check_engineering_queue,
    check_euro_ingest_cron_primary_drift,
    check_ingest_health_log,
    check_latest_bundle,
    check_overnight_auto_review,
    check_paper_learning_tracks,
    check_phase_b_producer_progress,
    check_workflow_freshness,
    draft_ops_engineering_tasks,
    filter_unresolved_workflow_failures,
    findings_needing_investigation,
    format_ops_monitor_html,
    format_ops_monitor_text,
    format_workflow_freshness_html,
    merge_healed_findings,
    recent_workflow_failures,
    recovery_bundle_in_flight,
    run_ops_monitor,
    send_ops_monitor_email,
    workflow_failure_actionable,
    workflow_stale_only_failures,
)
from value_investor.storage import write_json


def test_check_workflow_freshness_engineering_queue_idle_uses_relaxed_threshold():
    eight_hours_ago = (weekday_noon_utc() - timedelta(hours=8)).strftime("%Y-%m-%dT%H:%M:%SZ")
    idle_queue = {
        "open_count": 0,
        "pr_open_count": 0,
        "in_flight_branch": None,
        "in_flight_pr": None,
    }
    with (
        patch("value_investor.ops_monitor._github_token", return_value="test-token"),
        patch(
            "value_investor.ops_monitor.latest_workflow_run",
            return_value={"id": 1, "created_at": eight_hours_ago},
        ),
        patch("value_investor.ops_monitor.active_workflow_runs", return_value=[]),
        patch("value_investor.ops_monitor.recent_workflow_failures", return_value=[]),
        patch("value_investor.ops_monitor.recovery_bundle_in_flight", return_value=(False, [])),
    ):
        findings, checks = check_workflow_freshness(queue_status=idle_queue, now=weekday_noon_utc())
    eng_checks = [row for row in checks if row["workflow"] == "engineering-queue.yml"]
    assert eng_checks and eng_checks[0]["max_age_hours"] == 26
    assert eng_checks[0]["stale"] is False
    assert not [row for row in findings if "Engineering Queue" in row.title]


def test_check_workflow_freshness_dashboard_bridge_one_hour_weekday():
    """External every-10m primary; 1h without success is stale any day."""
    two_hours_ago = (weekday_noon_utc() - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    with (
        patch("value_investor.ops_monitor._github_token", return_value="test-token"),
        patch(
            "value_investor.ops_monitor.latest_workflow_run",
            return_value={"id": 9, "created_at": two_hours_ago},
        ),
        patch("value_investor.ops_monitor.active_workflow_runs", return_value=[]),
        patch("value_investor.ops_monitor.recent_workflow_failures", return_value=[]),
        patch("value_investor.ops_monitor.recovery_bundle_in_flight", return_value=(False, [])),
    ):
        findings, checks = check_workflow_freshness(now=weekday_noon_utc())
    bridge = [row for row in checks if row["workflow"] == "dashboard-bridge.yml"]
    assert bridge and bridge[0]["max_age_hours"] == 1
    assert bridge[0]["stale"] is True
    assert any("Dashboard bridge" in row.title for row in findings)
    success_at = weekday_noon_utc()
    older = (success_at - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    newer = (success_at + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    failures = [
        {"id": 1, "created_at": older},
        {"id": 2, "created_at": newer},
    ]
    unresolved = filter_unresolved_workflow_failures(failures, success_at)
    assert [row["id"] for row in unresolved] == [2]


def test_workflow_failure_actionable_ignores_pr_push_validation() -> None:
    assert workflow_failure_actionable({"event": "schedule", "head_branch": "main"}) is True
    assert workflow_failure_actionable({"event": "push", "head_branch": "main"}) is True
    assert (
        workflow_failure_actionable(
            {"event": "push", "head_branch": "cursor/github-storage-ci-wins-e248"}
        )
        is False
    )


def test_recent_workflow_failures_skips_non_main_push_runs() -> None:
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    runs = {
        "workflow_runs": [
            {
                "id": 1,
                "conclusion": "failure",
                "created_at": now,
                "event": "push",
                "head_branch": "cursor/feature",
            },
            {
                "id": 2,
                "conclusion": "failure",
                "created_at": now,
                "event": "push",
                "head_branch": "main",
            },
        ]
    }
    with patch("value_investor.ops_monitor.github_api_get", return_value=runs):
        stopped = recent_workflow_failures("x.yml", repo="o/r", token="t")
    assert [row["id"] for row in stopped] == [2]


def test_check_workflow_freshness_ignores_resolved_failures():
    success_at = weekday_noon_utc()
    one_hour_ago = (success_at - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    idle_queue = {
        "open_count": 0,
        "pr_open_count": 0,
        "in_flight_branch": None,
        "in_flight_pr": None,
    }
    with (
        patch("value_investor.ops_monitor._github_token", return_value="test-token"),
        patch(
            "value_investor.ops_monitor.latest_workflow_run",
            return_value={"id": 2, "created_at": success_at.strftime("%Y-%m-%dT%H:%M:%SZ")},
        ),
        patch(
            "value_investor.ops_monitor.recent_workflow_failures",
            return_value=[{"id": 1, "created_at": one_hour_ago}],
        ),
        patch("value_investor.ops_monitor.active_workflow_runs", return_value=[]),
        patch("value_investor.ops_monitor.recovery_bundle_in_flight", return_value=(False, [])),
    ):
        findings, checks = check_workflow_freshness(queue_status=idle_queue, now=success_at)
    assert not [row for row in findings if "workflow failure" in row.title.lower()]
    eng_checks = [row for row in checks if row["workflow"] == "engineering-queue.yml"]
    assert eng_checks[0]["unresolved_failures_12h"] == 0


def test_check_engineering_queue_skips_informational_parked(tmp_path: Path):
    tasks_path = tmp_path / "engineering_tasks.json"
    tasks_path.write_text(
        json.dumps(
            {
                "tasks": [
                    {
                        "id": "eng-20260726-05",
                        "area": "scoring",
                        "title": "Merged task",
                        "status": "merged",
                    },
                    {
                        "id": "eng-20260804-36",
                        "area": "scoring",
                        "title": "Duplicate task",
                        "status": "parked",
                        "parked_policy": "duplicate",
                        "duplicate_of": "eng-20260726-05",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    findings, _ = check_engineering_queue(tasks_path=tasks_path, open_prs=[])
    assert not [row for row in findings if row.title.startswith("Parked engineering")]


def test_check_workflow_freshness_engineering_queue_active_requires_hourly():
    eight_hours_ago = (weekday_noon_utc() - timedelta(hours=8)).strftime("%Y-%m-%dT%H:%M:%SZ")
    active_queue = {
        "open_count": 2,
        "pr_open_count": 0,
        "in_flight_branch": None,
        "in_flight_pr": None,
    }
    with (
        patch("value_investor.ops_monitor._github_token", return_value="test-token"),
        patch(
            "value_investor.ops_monitor.latest_workflow_run",
            return_value={"id": 1, "created_at": eight_hours_ago},
        ),
        patch("value_investor.ops_monitor.active_workflow_runs", return_value=[]),
        patch("value_investor.ops_monitor.recent_workflow_failures", return_value=[]),
        patch("value_investor.ops_monitor.recovery_bundle_in_flight", return_value=(False, [])),
    ):
        findings, checks = check_workflow_freshness(
            queue_status=active_queue, now=weekday_noon_utc()
        )
    eng_checks = [row for row in checks if row["workflow"] == "engineering-queue.yml"]
    assert eng_checks and eng_checks[0]["max_age_hours"] == 3
    assert eng_checks[0]["stale"] is True
    assert any("Engineering Queue" in row.title for row in findings)


def test_check_workflow_freshness_ops_monitor_findings_exit_not_overdue():
    """Findings-gate exits count as a fresh ops-monitor run (no self-lock overdue)."""
    anchor_at = weekday_noon_utc() - timedelta(hours=3)
    anchor_run = {
        "id": 52705668628,
        "created_at": anchor_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "conclusion": "failure",
        "event": "schedule",
        "head_branch": "main",
    }
    idle_queue = {
        "open_count": 0,
        "pr_open_count": 0,
        "in_flight_branch": None,
        "in_flight_pr": None,
    }

    def fake_latest(workflow_file, **kwargs):
        if workflow_file == "ops-monitor.yml" and kwargs.get("status") == "success":
            return None
        return {"id": 2, "created_at": weekday_noon_utc().strftime("%Y-%m-%dT%H:%M:%SZ")}

    with (
        patch("value_investor.ops_monitor._github_token", return_value="test-token"),
        patch(
            "value_investor.ops_monitor.latest_workflow_freshness_anchor",
            return_value=(anchor_run, anchor_at),
        ),
        patch("value_investor.ops_monitor.latest_workflow_run", side_effect=fake_latest),
        patch("value_investor.ops_monitor.recent_workflow_failures", return_value=[]),
        patch("value_investor.ops_monitor.recovery_bundle_in_flight", return_value=(False, [])),
        patch(
            "value_investor.ops_monitor._running_inside_ops_monitor_workflow",
            return_value=False,
        ),
    ):
        findings, checks = check_workflow_freshness(queue_status=idle_queue, now=weekday_noon_utc())

    ops_overdue = [row for row in findings if row.title == "Workflow overdue: FTSE Ops Monitor"]
    assert ops_overdue == []
    ops_checks = [row for row in checks if row["workflow"] == "ops-monitor.yml"]
    assert ops_checks and ops_checks[0]["stale"] is False
    assert ops_checks[0]["last_success_run_id"] == 52705668628


def test_check_workflow_freshness_suppresses_ops_monitor_self_when_running_in_actions():
    thirty_hours_ago = (weekday_noon_utc() - timedelta(hours=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    stale_at = datetime.fromisoformat(thirty_hours_ago.replace("Z", "+00:00"))
    idle_queue = {
        "open_count": 0,
        "pr_open_count": 0,
        "in_flight_branch": None,
        "in_flight_pr": None,
    }

    def fake_latest(workflow_file, **kwargs):
        if workflow_file == "ops-monitor.yml" and kwargs.get("status") == "success":
            return {"id": 1, "created_at": thirty_hours_ago}
        return {"id": 2, "created_at": weekday_noon_utc().strftime("%Y-%m-%dT%H:%M:%SZ")}

    def fake_anchor(workflow_file, **kwargs):
        if workflow_file == "ops-monitor.yml":
            return (
                {"id": 1, "created_at": thirty_hours_ago, "conclusion": "success"},
                stale_at,
            )
        return None, None

    with (
        patch("value_investor.ops_monitor._github_token", return_value="test-token"),
        patch(
            "value_investor.ops_monitor.latest_workflow_freshness_anchor", side_effect=fake_anchor
        ),
        patch("value_investor.ops_monitor.latest_workflow_run", side_effect=fake_latest),
        patch("value_investor.ops_monitor.recent_workflow_failures", return_value=[]),
        patch("value_investor.ops_monitor.recovery_bundle_in_flight", return_value=(False, [])),
        patch(
            "value_investor.ops_monitor._running_inside_ops_monitor_workflow",
            return_value=True,
        ),
    ):
        findings, checks = check_workflow_freshness(queue_status=idle_queue, now=weekday_noon_utc())

    ops_overdue = [row for row in findings if row.title == "Workflow overdue: FTSE Ops Monitor"]
    assert len(ops_overdue) == 1
    assert ops_overdue[0].fixed is True
    assert "self-check suppressed" in (ops_overdue[0].action_taken or "")
    assert _overall_status(findings) != "fail"
    ops_checks = [row for row in checks if row["workflow"] == "ops-monitor.yml"]
    assert ops_checks and ops_checks[0]["stale"] is True


def test_check_workflow_freshness_suppresses_ops_monitor_overdue_when_recovery_active():
    thirty_hours_ago = (weekday_noon_utc() - timedelta(hours=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    stale_at = datetime.fromisoformat(thirty_hours_ago.replace("Z", "+00:00"))
    idle_queue = {
        "open_count": 0,
        "pr_open_count": 0,
        "in_flight_branch": None,
        "in_flight_pr": None,
    }

    def fake_latest(workflow_file, **kwargs):
        if workflow_file == "ops-monitor.yml" and kwargs.get("status") == "success":
            return {"id": 1, "created_at": thirty_hours_ago}
        return {"id": 2, "created_at": weekday_noon_utc().strftime("%Y-%m-%dT%H:%M:%SZ")}

    def fake_anchor(workflow_file, **kwargs):
        if workflow_file == "ops-monitor.yml":
            return (
                {"id": 1, "created_at": thirty_hours_ago, "conclusion": "success"},
                stale_at,
            )
        return None, None

    def fake_active(workflow_file, **kwargs):
        if workflow_file == "ops-monitor.yml":
            return [{"id": 34225171185, "status": "in_progress"}]
        return []

    with (
        patch("value_investor.ops_monitor._github_token", return_value="test-token"),
        patch(
            "value_investor.ops_monitor.latest_workflow_freshness_anchor", side_effect=fake_anchor
        ),
        patch("value_investor.ops_monitor.latest_workflow_run", side_effect=fake_latest),
        patch("value_investor.ops_monitor.active_workflow_runs", side_effect=fake_active),
        patch("value_investor.ops_monitor.recent_workflow_failures", return_value=[]),
        patch("value_investor.ops_monitor.recovery_bundle_in_flight", return_value=(False, [])),
        patch(
            "value_investor.ops_monitor._running_inside_ops_monitor_workflow",
            return_value=False,
        ),
    ):
        findings, _checks = check_workflow_freshness(
            queue_status=idle_queue, now=weekday_noon_utc()
        )

    ops_overdue = [row for row in findings if row.title == "Workflow overdue: FTSE Ops Monitor"]
    assert len(ops_overdue) == 1
    assert ops_overdue[0].fixed is True
    assert "Recovery run in flight" in (ops_overdue[0].action_taken or "")
    assert _overall_status(findings) != "fail"


def test_check_workflow_freshness_suppresses_ingest_overdue_when_run_in_flight():
    forty_hours_ago = (weekday_noon_utc() - timedelta(hours=40)).strftime("%Y-%m-%dT%H:%M:%SZ")
    idle_queue = {
        "open_count": 0,
        "pr_open_count": 0,
        "in_flight_branch": None,
        "in_flight_pr": None,
    }

    def fake_latest(workflow_file, **kwargs):
        if workflow_file == "ingest-loop.yml" and kwargs.get("status") == "success":
            return {"id": 1, "created_at": forty_hours_ago}
        return {"id": 2, "created_at": weekday_noon_utc().strftime("%Y-%m-%dT%H:%M:%SZ")}

    def fake_active(workflow_file, **kwargs):
        if workflow_file == "ingest-loop.yml":
            return [{"id": 34816237004, "status": "in_progress"}]
        return []

    with (
        patch("value_investor.ops_monitor._github_token", return_value="test-token"),
        patch("value_investor.ops_monitor.latest_workflow_run", side_effect=fake_latest),
        patch("value_investor.ops_monitor.active_workflow_runs", side_effect=fake_active),
        patch("value_investor.ops_monitor.recent_workflow_failures", return_value=[]),
        patch("value_investor.ops_monitor.recovery_bundle_in_flight", return_value=(False, [])),
    ):
        findings, _checks = check_workflow_freshness(
            queue_status=idle_queue, now=weekday_noon_utc()
        )

    ingest_overdue = [row for row in findings if row.title == "Workflow overdue: FTSE Ingest Loop"]
    assert len(ingest_overdue) == 1
    assert ingest_overdue[0].fixed is True
    assert "Recovery run in flight" in (ingest_overdue[0].action_taken or "")
    assert _overall_status(findings) != "fail"


def test_check_workflow_freshness_suppresses_overdue_before_email_ready_slot():
    """Monday morning cliff: weekend age exceeds max_age before primary cron finishes.

    Schedule-aware freshness must not mark stale (or emit overdue findings) until
    WORKFLOW_EMAIL_READY_UTC — soften alone is not enough for the freshness table.
    """
    monday_morning = datetime(2026, 9, 14, 7, 46, tzinfo=UTC)
    friday_success = datetime(2026, 9, 11, 8, 26, tzinfo=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    idle_queue = {
        "open_count": 0,
        "pr_open_count": 0,
        "in_flight_branch": None,
        "in_flight_pr": None,
    }

    def fake_latest(workflow_file, **kwargs):
        if (
            workflow_file in {"ingest-loop.yml", "paper-auto.yml"}
            and kwargs.get("status") == "success"
        ):
            return {"id": 1, "created_at": friday_success}
        return {"id": 2, "created_at": monday_morning.strftime("%Y-%m-%dT%H:%M:%SZ")}

    with (
        patch("value_investor.ops_monitor._github_token", return_value="test-token"),
        patch("value_investor.ops_monitor.latest_workflow_run", side_effect=fake_latest),
        patch("value_investor.ops_monitor.active_workflow_runs", return_value=[]),
        patch("value_investor.ops_monitor.recent_workflow_failures", return_value=[]),
        patch("value_investor.ops_monitor.recovery_bundle_in_flight", return_value=(False, [])),
    ):
        findings, checks = check_workflow_freshness(queue_status=idle_queue, now=monday_morning)

    overdue = [
        row
        for row in findings
        if row.title
        in {
            "Workflow overdue: FTSE Ingest Loop",
            "Workflow overdue: FTSE Paper Automation",
        }
    ]
    assert overdue == []
    by_workflow = {row["workflow"]: row for row in checks}
    assert by_workflow["ingest-loop.yml"]["stale"] is False
    assert by_workflow["ingest-loop.yml"]["past_email_ready"] is False
    assert by_workflow["paper-auto.yml"]["stale"] is False
    assert by_workflow["paper-auto.yml"]["past_email_ready"] is False
    assert _overall_status(findings) != "fail"


def test_check_workflow_freshness_sunday_morning_weekly_jobs_not_stale_pre_slot():
    """Sunday ~07:46: weekly jobs are ~7d since last success but not yet due."""
    sunday_morning = datetime(2026, 9, 27, 7, 46, tzinfo=UTC)
    last_sunday = datetime(2026, 9, 20, 13, 6, tzinfo=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    midweek_email = datetime(2026, 9, 23, 17, 7, tzinfo=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    recent = sunday_morning.strftime("%Y-%m-%dT%H:%M:%SZ")
    idle_queue = {
        "open_count": 0,
        "pr_open_count": 0,
        "in_flight_branch": None,
        "in_flight_pr": None,
    }

    def fake_latest(workflow_file, **kwargs):
        if kwargs.get("status") != "success":
            return None
        if workflow_file == "analysis-review.yml":
            return {"id": 1, "created_at": last_sunday}
        if workflow_file == "data-backup.yml":
            return {"id": 2, "created_at": last_sunday}
        if workflow_file == "email-report.yml":
            return {"id": 3, "created_at": midweek_email}
        return {"id": 9, "created_at": recent}

    with (
        patch("value_investor.ops_monitor._github_token", return_value="test-token"),
        patch("value_investor.ops_monitor.latest_workflow_run", side_effect=fake_latest),
        patch("value_investor.ops_monitor.active_workflow_runs", return_value=[]),
        patch("value_investor.ops_monitor.recent_workflow_failures", return_value=[]),
        patch("value_investor.ops_monitor.recovery_bundle_in_flight", return_value=(False, [])),
    ):
        findings, checks = check_workflow_freshness(queue_status=idle_queue, now=sunday_morning)

    overdue_titles = {row.title for row in findings if row.title.startswith("Workflow overdue:")}
    assert "Workflow overdue: Modelling analysis review" not in overdue_titles
    assert "Workflow overdue: FTSE Data Backup" not in overdue_titles
    assert "Workflow overdue: Email report" not in overdue_titles
    by_workflow = {row["workflow"]: row for row in checks}
    for wf in ("analysis-review.yml", "data-backup.yml", "email-report.yml"):
        assert by_workflow[wf]["expected_today"] is True
        assert by_workflow[wf]["past_email_ready"] is False
        assert by_workflow[wf]["stale"] is False
        assert by_workflow[wf]["age_hours"] > 36
    from value_investor.ops_monitor import _workflow_freshness_notes

    assert "awaiting scheduled slot" in _workflow_freshness_notes(
        by_workflow["analysis-review.yml"]
    )


def test_check_workflow_freshness_sunday_after_ready_flags_missed_weekly():
    """Past email-ready with last-week success → real overdue (do not widen max_age)."""
    sunday_afternoon = datetime(2026, 9, 27, 13, 30, tzinfo=UTC)
    last_sunday = datetime(2026, 9, 20, 16, 18, tzinfo=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    recent = sunday_afternoon.strftime("%Y-%m-%dT%H:%M:%SZ")
    idle_queue = {
        "open_count": 0,
        "pr_open_count": 0,
        "in_flight_branch": None,
        "in_flight_pr": None,
    }

    def fake_latest(workflow_file, **kwargs):
        if kwargs.get("status") != "success":
            return None
        if workflow_file == "data-backup.yml":
            return {"id": 1, "created_at": last_sunday}
        return {"id": 9, "created_at": recent}

    with (
        patch("value_investor.ops_monitor._github_token", return_value="test-token"),
        patch("value_investor.ops_monitor.latest_workflow_run", side_effect=fake_latest),
        patch("value_investor.ops_monitor.active_workflow_runs", return_value=[]),
        patch("value_investor.ops_monitor.recent_workflow_failures", return_value=[]),
        patch("value_investor.ops_monitor.recovery_bundle_in_flight", return_value=(False, [])),
    ):
        findings, checks = check_workflow_freshness(queue_status=idle_queue, now=sunday_afternoon)

    overdue = [row for row in findings if row.title == "Workflow overdue: FTSE Data Backup"]
    assert len(overdue) == 1
    assert overdue[0].fixed is False
    backup = next(row for row in checks if row["workflow"] == "data-backup.yml")
    assert backup["past_email_ready"] is True
    assert backup["stale"] is True
    assert _overall_status(findings) == "fail"


def test_check_workflow_freshness_marks_ingest_paper_overdue_auto_fixable_past_ready():
    forty_hours_ago = (weekday_noon_utc() - timedelta(hours=40)).strftime("%Y-%m-%dT%H:%M:%SZ")
    idle_queue = {
        "open_count": 0,
        "pr_open_count": 0,
        "in_flight_branch": None,
        "in_flight_pr": None,
    }

    def fake_latest(workflow_file, **kwargs):
        if (
            workflow_file
            in {
                "ci-data-invariants.yml",
                "ci-main-nightly.yml",
                "ingest-loop.yml",
                "paper-auto.yml",
            }
            and kwargs.get("status") == "success"
        ):
            return {"id": 1, "created_at": forty_hours_ago}
        return {"id": 2, "created_at": weekday_noon_utc().strftime("%Y-%m-%dT%H:%M:%SZ")}

    with (
        patch("value_investor.ops_monitor._github_token", return_value="test-token"),
        patch("value_investor.ops_monitor.latest_workflow_run", side_effect=fake_latest),
        patch("value_investor.ops_monitor.active_workflow_runs", return_value=[]),
        patch("value_investor.ops_monitor.recent_workflow_failures", return_value=[]),
        patch("value_investor.ops_monitor.recovery_bundle_in_flight", return_value=(False, [])),
    ):
        findings, _checks = check_workflow_freshness(
            queue_status=idle_queue, now=weekday_noon_utc()
        )

    ingest = next(row for row in findings if row.title == "Workflow overdue: FTSE Ingest Loop")
    paper = next(row for row in findings if row.title == "Workflow overdue: FTSE Paper Automation")
    nightly = next(row for row in findings if row.title == "Workflow overdue: CI main nightly")
    invariants = next(
        row for row in findings if row.title == "Workflow overdue: CI committed data invariants"
    )
    assert ingest.auto_fixable is True and ingest.fixed is False
    assert paper.auto_fixable is True and paper.fixed is False
    assert nightly.auto_fixable is True and nightly.fixed is False
    assert invariants.auto_fixable is True and invariants.fixed is False


def test_workflow_file_for_overdue_title_maps_ci_data_invariants():
    from value_investor.ops_monitor import _workflow_file_for_overdue_title

    title = "Workflow overdue: CI committed data invariants"
    assert _workflow_file_for_overdue_title(title) == "ci-data-invariants.yml"


def test_apply_auto_fixes_dispatches_overdue_ingest_and_paper():
    from value_investor.engineering_recovery import RecoveryResult

    findings = [
        OpsFinding(
            severity="fail",
            category="workflows",
            title="Workflow overdue: FTSE Ingest Loop",
            summary="No successful run within 30h.",
            auto_fixable=True,
        ),
        OpsFinding(
            severity="fail",
            category="workflows",
            title="Workflow overdue: FTSE Paper Automation",
            summary="No successful run within 28h.",
            auto_fixable=True,
        ),
        OpsFinding(
            severity="fail",
            category="workflows",
            title="Workflow overdue: CI main nightly",
            summary="No successful run within 28h.",
            auto_fixable=True,
        ),
        OpsFinding(
            severity="fail",
            category="workflows",
            title="Workflow overdue: CI committed data invariants",
            summary="No successful run within 28h (last: never).",
            auto_fixable=True,
        ),
    ]
    dispatched: list[str] = []

    def fake_dispatch(workflow_file, **kwargs):
        dispatched.append(workflow_file)

    with (
        patch("value_investor.ops_monitor.active_workflow_runs", return_value=[]),
        patch("value_investor.ops_monitor.dispatch_workflow", side_effect=fake_dispatch),
        patch(
            "value_investor.ops_monitor.recover_engineering_queue",
            return_value=RecoveryResult(),
        ),
    ):
        fixes = apply_auto_fixes(findings, apply=True)

    assert dispatched == [
        "ingest-loop.yml",
        "paper-auto.yml",
        "ci-main-nightly.yml",
        "ci-data-invariants.yml",
    ]
    assert {row["action"] for row in fixes} == {"dispatch_overdue_workflow"}
    assert all(row.fixed for row in findings)
    assert all("dispatched" in (row.action_taken or "") for row in findings)


def test_check_cron_job_org_import_job_id_gaps_no_pending_pending_keys(tmp_path: Path) -> None:
    job_ids = tmp_path / "cron_job_org_job_ids.json"
    job_ids.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "pending_keys": [],
                "job_ids": {"ci-data-invariants": 9194304, "ci-main-nightly": 8211777},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    findings = check_cron_job_org_import_job_id_gaps(job_ids_path=job_ids)
    assert not any("pending_keys" in (row.summary or "").lower() for row in findings)


def test_apply_auto_fixes_dispatches_stale_catalogue_and_quiet_archive():
    from value_investor.engineering_recovery import RecoveryResult

    findings = [
        OpsFinding(
            severity="warn",
            category="research",
            title="Trading 212 catalogue stale",
            summary="Catalogue age 20 days.",
            auto_fixable=True,
        ),
        OpsFinding(
            severity="warn",
            category="research",
            title="Trading 212 catalogue stale",
            summary="Meta missing; add secrets.",
            auto_fixable=False,
        ),
        OpsFinding(
            severity="warn",
            category="ingest",
            title="Universe archive pack bottleneck review stale",
            summary="Review age 40h.",
            auto_fixable=True,
        ),
        OpsFinding(
            severity="warn",
            category="ingest",
            title="Universe archive pack processing bottleneck",
            summary="Errors recorded.",
            auto_fixable=False,
        ),
        OpsFinding(
            severity="info",
            category="research",
            title="Strategy book memo job refreshed",
            summary="Signed exception only.",
            auto_fixable=False,
        ),
    ]
    dispatched: list[str] = []

    def fake_dispatch(workflow_file, **kwargs):
        dispatched.append(workflow_file)

    with (
        patch("value_investor.ops_monitor.active_workflow_runs", return_value=[]),
        patch("value_investor.ops_monitor.dispatch_workflow", side_effect=fake_dispatch),
        patch(
            "value_investor.ops_monitor.recover_engineering_queue",
            return_value=RecoveryResult(),
        ),
    ):
        fixes = apply_auto_fixes(findings, apply=True)

    assert dispatched == ["t212-catalogue-refresh.yml", "universe-filing-archive-pack.yml"]
    assert {row["workflow"] for row in fixes} == set(dispatched)
    assert findings[0].fixed is True
    assert findings[1].fixed is False and findings[1].auto_fixable is False
    assert findings[2].fixed is True
    assert findings[3].fixed is False
    assert findings[4].fixed is False and findings[4].auto_fixable is False


def test_apply_auto_fixes_dispatches_full_forward_for_pending_fill_pass():
    from value_investor.engineering_recovery import RecoveryResult

    findings = [
        OpsFinding(
            severity="warn",
            category="research",
            title="Strategy book pending-fill memo pass",
            summary="Forward status has no pending_fill_memo_pass summary.",
            auto_fixable=True,
        )
    ]
    calls: list[tuple[str, dict]] = []

    def fake_dispatch(workflow_file, **kwargs):
        calls.append((workflow_file, kwargs.get("inputs") or {}))

    with (
        patch("value_investor.ops_monitor.active_workflow_runs", return_value=[]),
        patch("value_investor.ops_monitor.dispatch_workflow", side_effect=fake_dispatch),
        patch(
            "value_investor.ops_monitor.recover_engineering_queue",
            return_value=RecoveryResult(),
        ),
    ):
        fixes = apply_auto_fixes(findings, apply=True)

    assert calls == [("strategy-book-forward.yml", {})]
    assert any(row["action"] == "dispatch_lane_workflow" for row in fixes)
    assert findings[0].fixed


def test_apply_auto_fixes_dispatches_prices_only_close_refresh():
    from value_investor.engineering_recovery import RecoveryResult

    findings = [
        OpsFinding(
            severity="warn",
            category="research",
            title="Strategy book closes stale",
            summary="sp500: 136 of 136 buy-tier names are more than one session behind.",
            auto_fixable=True,
        ),
        OpsFinding(
            severity="warn",
            category="research",
            title="Strategy book closes stale",
            summary="nasdaq100: 42 of 42 buy-tier names are more than one session behind.",
            auto_fixable=True,
        ),
    ]
    calls: list[tuple[str, dict]] = []

    def fake_dispatch(workflow_file, **kwargs):
        calls.append((workflow_file, kwargs.get("inputs") or {}))

    with (
        patch("value_investor.ops_monitor.active_workflow_runs", return_value=[]),
        patch("value_investor.ops_monitor.dispatch_workflow", side_effect=fake_dispatch),
        patch(
            "value_investor.ops_monitor.recover_engineering_queue",
            return_value=RecoveryResult(),
        ),
    ):
        fixes = apply_auto_fixes(findings, apply=True)

    assert calls == [("strategy-book-forward.yml", {"prices_only": "true"})]
    assert [row["action"] for row in fixes] == ["dispatch_closes_refresh"]
    assert all(row.fixed for row in findings)


def test_apply_auto_fixes_dispatch_failure_leaves_supervised():
    from value_investor.engineering_recovery import RecoveryResult

    findings = [
        OpsFinding(
            severity="fail",
            category="workflows",
            title="Workflow overdue: FTSE Ingest Loop",
            summary="No successful run within 30h.",
            auto_fixable=True,
        )
    ]
    with (
        patch("value_investor.ops_monitor.active_workflow_runs", return_value=[]),
        patch(
            "value_investor.ops_monitor.dispatch_workflow",
            side_effect=RuntimeError("403 Workflows permission"),
        ),
        patch(
            "value_investor.ops_monitor.recover_engineering_queue",
            return_value=RecoveryResult(),
        ),
    ):
        fixes = apply_auto_fixes(findings, apply=True)

    assert fixes == []
    assert findings[0].fixed is False
    assert findings[0].auto_fixable is False
    assert "auto-dispatch failed" in (findings[0].action_taken or "")


def test_ops_monitor_cli_email_failure_still_exits_zero_when_stale_only():
    from value_investor.ops_monitor_cli import main

    with patch("value_investor.ops_monitor_cli.run_ops_monitor") as mock_run:
        mock_run.return_value = OpsMonitorReport(
            run_at="2026-09-08T07:45:00+00:00",
            overall="fail",
            findings=[
                OpsFinding(
                    severity="fail",
                    category="workflows",
                    title="Workflow overdue: FTSE Ops Monitor",
                    summary="No successful run within 28h.",
                )
            ],
        )
        with patch("value_investor.ops_monitor_cli.append_monitor_log_entry"):
            with patch(
                "value_investor.ops_monitor_cli.send_ops_monitor_email",
                side_effect=ValueError("Missing required email env vars: SMTP_HOST"),
            ):
                rc = main(
                    [
                        "run",
                        "--json",
                        "--no-apply",
                        "--no-draft",
                        "--email",
                        "--allow-workflow-stale-exit-zero",
                    ]
                )
    assert rc == 0


def test_check_workflow_freshness_softens_orchestrator_when_recovery_bundle_active():
    thirty_hours_ago = (weekday_noon_utc() - timedelta(hours=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    idle_queue = {
        "open_count": 0,
        "pr_open_count": 0,
        "in_flight_branch": None,
        "in_flight_pr": None,
    }

    def fake_latest(workflow_file, **kwargs):
        if workflow_file == "automation-orchestrator.yml" and kwargs.get("status") == "success":
            return {"id": 99, "created_at": thirty_hours_ago}
        return None

    def fake_active(workflow_file, **kwargs):
        if workflow_file == "automation-orchestrator.yml":
            return [{"id": 100, "status": "in_progress"}]
        return []

    with (
        patch("value_investor.ops_monitor._github_token", return_value="test-token"),
        patch("value_investor.ops_monitor.latest_workflow_run", side_effect=fake_latest),
        patch("value_investor.ops_monitor.active_workflow_runs", side_effect=fake_active),
        patch("value_investor.ops_monitor.recent_workflow_failures", return_value=[]),
    ):
        findings, checks = check_workflow_freshness(queue_status=idle_queue, now=weekday_noon_utc())

    orch = [row for row in findings if "Automation Orchestrator" in row.title]
    assert orch and orch[0].severity == "warn"
    assert "Recovery bundle in flight" in orch[0].summary
    orch_checks = [row for row in checks if row["workflow"] == "automation-orchestrator.yml"]
    assert orch_checks and orch_checks[0]["stale"] is True


def test_recovery_bundle_in_flight_detects_active_orchestrator():
    with (
        patch("value_investor.ops_monitor._github_token", return_value="test-token"),
        patch(
            "value_investor.ops_monitor.active_workflow_runs",
            side_effect=lambda wf, **kw: [{"id": 1}] if wf == "automation-orchestrator.yml" else [],
        ),
    ):
        active, labels = recovery_bundle_in_flight()
    assert active is True
    assert any("automation-orchestrator.yml" in label for label in labels)


def test_workflow_stale_only_failures_true_for_overdue_only():
    findings = [
        OpsFinding(
            severity="fail",
            category="workflows",
            title="Workflow overdue: Automation Orchestrator",
            summary="No successful run within 28h.",
        )
    ]
    assert workflow_stale_only_failures(findings) is True


def test_workflow_stale_only_failures_false_when_other_failures_present():
    findings = [
        OpsFinding(
            severity="fail",
            category="workflows",
            title="Workflow overdue: Automation Orchestrator",
            summary="stale",
        ),
        OpsFinding(
            severity="fail",
            category="dashboard",
            title="Published dashboard bundle missing",
            summary="missing",
        ),
    ]
    assert workflow_stale_only_failures(findings) is False


def test_workflow_stale_only_failures_ignores_strategy_lane_fail():
    from value_investor.ops_finding_lanes import LANE_OPS_WARNING, LANE_STRATEGY_FINDING

    findings = [
        OpsFinding(
            severity="fail",
            category="workflows",
            title="Workflow overdue: FTSE Ops Monitor",
            summary="stale",
            lane=LANE_OPS_WARNING,
        ),
        OpsFinding(
            severity="fail",
            category="paper",
            title="Longer holds beat live exit buffer in replay",
            summary="observe",
            lane=LANE_STRATEGY_FINDING,
        ),
    ]
    assert workflow_stale_only_failures(findings) is True


def test_resolve_run_exit_code_warn_ops_warning_stays_zero():
    import argparse

    from value_investor.ops_monitor_cli import _resolve_run_exit_code

    args = argparse.Namespace(allow_workflow_stale_exit_zero=False)
    report = OpsMonitorReport(
        run_at="2026-12-26T07:45:00+00:00",
        overall="warn",
        findings=[
            OpsFinding(
                severity="warn",
                category="ops",
                title="Overnight auto-review",
                summary="rollup",
                lane="ops_warning",
            )
        ],
        email_deferred=False,
    )
    assert _resolve_run_exit_code(report, args) == 0


def test_resolve_run_exit_code_ops_warning_fail_is_one():
    import argparse

    from value_investor.ops_monitor_cli import _resolve_run_exit_code

    args = argparse.Namespace(allow_workflow_stale_exit_zero=False)
    report = OpsMonitorReport(
        run_at="2026-12-26T07:45:00+00:00",
        overall="fail",
        findings=[
            OpsFinding(
                severity="fail",
                category="workflows",
                title="Recent workflow failure: CI main nightly",
                summary="failed",
                lane="ops_warning",
            )
        ],
        email_deferred=False,
    )
    assert _resolve_run_exit_code(report, args) == 1


def test_ops_monitor_cli_exit_zero_when_only_workflow_stale_fail():
    from value_investor.ops_monitor_cli import main

    with patch("value_investor.ops_monitor_cli.run_ops_monitor") as mock_run:
        mock_run.return_value = OpsMonitorReport(
            run_at="2026-07-29T00:00:00+00:00",
            overall="fail",
            findings=[
                OpsFinding(
                    severity="fail",
                    category="workflows",
                    title="Workflow overdue: Automation Orchestrator",
                    summary="stale",
                )
            ],
        )
        with patch("value_investor.ops_monitor_cli.append_monitor_log_entry"):
            rc = main(
                ["run", "--json", "--no-apply", "--no-draft", "--allow-workflow-stale-exit-zero"]
            )
    assert rc == 0


def test_check_committed_json_flags_corrupt_file(tmp_path: Path):
    path = tmp_path / "bad.json"
    path.write_text("{broken", encoding="utf-8")
    findings = check_committed_json([path])
    assert len(findings) == 1
    assert findings[0].severity == "fail"


def test_check_latest_bundle_warns_when_stale(tmp_path: Path):
    latest = tmp_path / "latest.json"
    old = (datetime.now(UTC) - timedelta(days=10)).isoformat()
    latest.write_text(json.dumps({"updated_at": old, "reports": []}), encoding="utf-8")
    findings = check_latest_bundle(latest, max_age_hours=24)
    assert findings and findings[0].title == "Dashboard bundle is stale"


def _history_snapshot() -> dict:
    signals = [
        {
            "ticker": f"AAA{i}.L",
            "signal": "buy",
            "conviction_score": 0.5,
            "data_quality_score": 0.9,
        }
        for i in range(60)
    ]
    prices = {row["ticker"]: 100.0 + i for i, row in enumerate(signals)}
    prices[BENCHMARK_TICKER] = 8000.0
    return {"run_at": "2026-08-02T12:34:17+00:00", "prices": prices, "signals": signals}


def test_check_backtest_history_warns_when_seeding(tmp_path: Path):
    history = tmp_path / "history"
    history.mkdir()
    write_json(history / "run_20260802_123417.json.gz", _history_snapshot(), compress=True)

    findings = check_backtest_history(history)

    seeding = [row for row in findings if row.title == "Backtest history still seeding"]
    assert len(seeding) == 1
    assert seeding[0].severity == "warn"
    assert seeding[0].category == "backtest"


def test_check_backtest_history_flags_corrupt_snapshot(tmp_path: Path):
    history = tmp_path / "history"
    history.mkdir()
    (history / "run_20260802_123417.json.gz").write_bytes(b"{broken")

    findings = check_backtest_history(history)

    corrupt = [row for row in findings if row.title.startswith("Backtest history: corrupt_json")]
    assert len(corrupt) == 1
    assert corrupt[0].severity == "fail"
    assert corrupt[0].auto_fixable is True


def test_apply_auto_fixes_quarantines_corrupt_backtest_history(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    history = tmp_path / "history"
    history.mkdir()
    bad = history / "run_20260802_123417.json.gz"
    bad.write_bytes(b"{broken")
    findings = check_backtest_history(history)
    with patch("value_investor.ops_monitor.COMMITTED_HISTORY_DIR", history):
        fixes = apply_auto_fixes(findings, apply=True)
    assert fixes
    assert not bad.exists()
    assert list((history / "quarantine").glob("*run_20260802_123417.json.gz"))
    assert all(row.fixed for row in findings if row.category == "backtest" and row.auto_fixable)


def test_pr_open_with_pr_url_not_orphan_when_open_prs_omitted():
    row = {
        "status": "pr_open",
        "branch_name": "cursor/eng-20260914-04-1de3",
        "pr_url": "https://github.com/org/repo/pull/636",
        "pr_number": 636,
    }
    assert not _is_orphaned_pr_open_task(row, None)
    assert _is_orphaned_pr_open_task(row, [])


def test_pr_open_matches_rest_head_ref_and_gh_headRefName():
    row = {
        "status": "pr_open",
        "branch_name": "cursor/eng-20261030-03-1de3",
    }
    assert not _is_orphaned_pr_open_task(
        row, [{"number": 1235, "head": {"ref": "cursor/eng-20261030-03-1de3"}}]
    )
    assert not _is_orphaned_pr_open_task(
        row, [{"number": 1235, "headRefName": "cursor/eng-20261030-03-1de3"}]
    )
    assert _is_orphaned_pr_open_task(row, [{"number": 99, "head": {"ref": "cursor/other-1de3"}}])


def test_list_open_pull_requests_normalizes_rest_head_ref(monkeypatch):
    from value_investor import ops_monitor as om

    monkeypatch.setattr(om, "_github_repo", lambda: "org/repo")
    monkeypatch.setattr(om, "_github_token", lambda: "tok")
    monkeypatch.setattr(
        om,
        "github_api_get",
        lambda url, token=None: [
            {
                "number": 1235,
                "html_url": "https://github.com/org/repo/pull/1235",
                "head": {"ref": "cursor/eng-20261030-03-1de3"},
                "title": "overlay",
            }
        ],
    )
    rows = om.list_open_pull_requests()
    assert rows == [
        {
            "headRefName": "cursor/eng-20261030-03-1de3",
            "number": 1235,
            "html_url": "https://github.com/org/repo/pull/1235",
            "url": "https://github.com/org/repo/pull/1235",
        }
    ]


def test_apply_auto_fixes_marks_orphan_fixed_when_pr_merged(tmp_path: Path):
    from value_investor.engineering_recovery import RecoveryResult

    tasks_path = tmp_path / "engineering_tasks.json"
    tasks_path.write_text(json.dumps({"tasks": []}), encoding="utf-8")
    findings = [
        OpsFinding(
            severity="warn",
            category="engineering",
            title="Orphaned pr_open engineering tasks",
            summary="eng-20260912-08",
            auto_fixable=True,
        )
    ]
    with patch(
        "value_investor.ops_monitor.recover_engineering_queue",
        return_value=RecoveryResult(merged=["eng-20260912-08"]),
    ):
        fixes = apply_auto_fixes(findings, tasks_path=tasks_path, open_prs=[], apply=True)
    assert fixes
    assert findings[0].fixed
    assert "marked merged" in (findings[0].action_taken or "")


def test_apply_auto_fixes_reconciles_orphan_pr_open(tmp_path: Path):
    tasks_path = tmp_path / "engineering_tasks.json"
    tasks_path.write_text(
        json.dumps(
            {
                "tasks": [
                    {
                        "id": "eng-20260729-01",
                        "area": "ingest",
                        "title": "Fix fetch",
                        "summary": "x",
                        "priority": "high",
                        "priority_score": 50.0,
                        "source": "ops_monitor",
                        "status": "pr_open",
                        "branch_name": "cursor/eng-20260729-01-1de3",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    findings = [
        OpsFinding(
            severity="warn",
            category="engineering",
            title="Orphaned pr_open engineering tasks",
            summary="eng-20260729-01",
            auto_fixable=True,
        )
    ]
    with (
        patch("value_investor.ops_monitor.active_workflow_runs", return_value=[]),
        patch("value_investor.engineering_recovery._github_token", return_value=None),
        patch("value_investor.engineering_recovery._github_repo", return_value=None),
    ):
        fixes = apply_auto_fixes(findings, tasks_path=tasks_path, open_prs=[], apply=True)
    assert fixes
    payload = load_engineering_tasks(tasks_path)
    assert payload["tasks"][0]["status"] == "open"


def test_draft_ops_engineering_tasks_appends_open_ops_task(tmp_path: Path):
    tasks_path = tmp_path / "engineering_tasks.json"
    tasks_path.write_text(json.dumps({"tasks": []}), encoding="utf-8")
    findings = [
        OpsFinding(
            severity="fail",
            category="workflows",
            title="Workflow overdue: FTSE Ingest Loop",
            summary="No successful run within 30h.",
        )
    ]
    ids = draft_ops_engineering_tasks(findings, tasks_path=tasks_path)
    assert len(ids) == 1
    payload = load_engineering_tasks(tasks_path)
    assert payload["tasks"][0]["area"] == "ops"
    assert payload["tasks"][0]["source"] == "ops_monitor"


def test_draft_ops_engineering_tasks_skips_overnight_rollup(tmp_path: Path):
    tasks_path = tmp_path / "engineering_tasks.json"
    tasks_path.write_text(json.dumps({"tasks": []}), encoding="utf-8")
    findings = [
        OpsFinding(
            severity="fail",
            category="ops",
            title="Overnight auto-review",
            summary="15 failed GHA run(s). Mode=observe_only.",
        )
    ]
    assert draft_ops_engineering_tasks(findings, tasks_path=tasks_path) == []


def test_adjust_overnight_observe_only_caps_fail_to_warn():
    finding = OpsFinding(
        severity="fail",
        category="ops",
        title="Overnight auto-review",
        summary=(
            "15 failed GHA run(s); 8 open ops_warning warn/fail. "
            "Window from 2026-12-25T18:00:00Z. Mode=observe_only."
        ),
    )
    adjusted = _adjust_overnight_ops_finding(finding)
    assert adjusted.severity == "warn"


def test_adjust_overnight_keeps_fail_when_t0_rectify_enabled():
    finding = OpsFinding(
        severity="fail",
        category="ops",
        title="Overnight auto-review",
        summary="3 failed GHA run(s). Window from 2026-12-25T18:00:00Z. Mode=t0_rectify.",
    )
    assert _adjust_overnight_ops_finding(finding).severity == "fail"


def test_check_overnight_auto_review_caps_observe_only_fail(tmp_path: Path, monkeypatch):
    from value_investor.overnight_auto_review import FINDING_TITLE, MODE_OBSERVE_ONLY

    digest = {
        "local_date": "2026-12-26",
        "mode": MODE_OBSERVE_ONLY,
        "window_start_utc": "2026-12-25T18:00:00Z",
        "headline": "6 failed GHA run(s)",
        "sections": {
            "actions_overnight": {"failure_runs": 6},
            "ops_warns": {"open_count": 0},
        },
    }
    write_json(tmp_path / "morning_digest.json", digest)
    monkeypatch.setattr(
        "value_investor.ui_state_reconciliation.local_date_for_timezone",
        lambda **_: "2026-12-26",
    )
    rows = check_overnight_auto_review(data_dir=tmp_path)
    assert len(rows) == 1
    assert rows[0].title == FINDING_TITLE
    assert rows[0].severity == "warn"


def test_format_ops_monitor_text_includes_findings():
    report = OpsMonitorReport(
        run_at="2026-07-29T07:00:00+00:00",
        overall="ok",
        findings=[
            OpsFinding(
                severity="warn",
                category="ingest",
                title="Buy-tier filing ingest stalled",
                summary="zero_body unchanged",
                fixed=True,
                action_taken="micro-compiled ingest tasks: eng-20260729-02",
            )
        ],
        auto_fixes=[{"action": "micro_compile_ingest", "detail": "eng-20260729-02"}],
    )
    text = format_ops_monitor_text(report)
    assert "FTSE Ops Monitor" in text
    assert "HEALED" in text
    assert "FIXED" in text
    assert "micro_compile_ingest" in text
    assert "NEEDS INVESTIGATION" not in text


def test_format_workflow_freshness_html_colour_codes_stale_and_ok():
    html = format_workflow_freshness_html(
        [
            {
                "name": "FTSE Paper Automation",
                "expected_today": True,
                "stale": True,
                "last_success_at": "2026-09-11T08:26:19+00:00",
                "age_hours": 71.3,
                "max_age_hours": 28,
                "unresolved_failures_12h": 0,
            },
            {
                "name": "Automation Orchestrator",
                "expected_today": True,
                "stale": False,
                "last_success_at": "2026-09-15T07:38:38+00:00",
                "age_hours": 0.1,
                "max_age_hours": 28,
                "unresolved_failures_12h": 0,
            },
            {
                "name": "Email report",
                "expected_today": False,
                "stale": False,
                "last_success_at": "2026-09-13T06:54:59+00:00",
                "age_hours": 48.0,
                "max_age_hours": 36,
                "unresolved_failures_12h": 0,
            },
        ]
    )
    assert "STALE" in html
    assert "#fde8e8" in html
    assert "OK" in html
    assert "#e8f5ec" in html
    assert "not scheduled today" in html
    assert "<table" in html


def test_format_ops_monitor_html_includes_workflow_table():
    report = OpsMonitorReport(
        run_at="2026-09-15T07:46:32+00:00",
        overall="fail",
        workflow_checks=[
            {
                "name": "FTSE Ingest Loop",
                "expected_today": False,
                "stale": False,
                "last_success_at": "2026-09-14T16:18:31+00:00",
                "age_hours": 15.5,
                "max_age_hours": 30,
                "unresolved_failures_12h": 0,
            }
        ],
    )
    html = format_ops_monitor_html(report)
    assert "Workflow freshness" in html
    assert "<table" in html
    assert "FTSE Ingest Loop" in html


def test_format_ops_monitor_text_workflow_freshness_labels():
    report = OpsMonitorReport(
        run_at="2026-09-15T07:46:32+00:00",
        overall="ok",
        workflow_checks=[
            {
                "name": "Stale workflow",
                "expected_today": True,
                "stale": True,
                "last_success_at": "2026-09-11T08:00:00+00:00",
                "age_hours": 95.0,
                "max_age_hours": 28,
                "unresolved_failures_12h": 0,
            }
        ],
    )
    text = format_ops_monitor_text(report)
    assert "[STALE]" in text
    assert "overdue" in text


def test_overall_status_ignores_fixed_findings():
    findings = [
        OpsFinding(
            severity="fail",
            category="ingest",
            title="Ingest health log is corrupt",
            summary="bad json",
            fixed=True,
            action_taken="normalized",
            lane="ops_warning",
        )
    ]
    assert _overall_status(findings) == "ok"
    assert findings_needing_investigation(findings) == []


def test_merge_healed_findings_keeps_audit_trail():
    before = [
        OpsFinding(
            severity="fail",
            category="ingest",
            title="Ingest health log is corrupt",
            summary="bad",
            fixed=True,
            action_taken="normalized",
        ),
        OpsFinding(
            severity="warn",
            category="dashboard",
            title="Dashboard bundle is stale",
            summary="old",
            lane="ops_warning",
        ),
    ]
    after = [
        OpsFinding(
            severity="warn",
            category="dashboard",
            title="Dashboard bundle is stale",
            summary="old",
            lane="ops_warning",
        )
    ]
    merged = merge_healed_findings(before, after)
    assert len(merged) == 2
    assert merged[0].title == "Dashboard bundle is stale"
    assert merged[1].fixed is True
    assert _overall_status(merged) == "warn"


def test_send_ops_monitor_email_skips_when_only_healed(monkeypatch):
    sent: list[str] = []

    def _fake_send(**kwargs):
        sent.append(kwargs["subject"])

    monkeypatch.setattr("value_investor.ops_monitor.send_report_email", _fake_send)
    monkeypatch.setattr(
        "value_investor.ops_monitor.EmailConfig.from_env",
        lambda: object(),
    )
    report = OpsMonitorReport(
        run_at="2026-07-29T07:00:00+00:00",
        overall="ok",
        findings=[
            OpsFinding(
                severity="fail",
                category="ingest",
                title="Ingest health log is corrupt",
                summary="bad",
                fixed=True,
            )
        ],
        auto_fixes=[{"action": "repair_health_log", "detail": "normalized"}],
    )
    assert send_ops_monitor_email(report, only_if_not_ok=True) is False
    assert sent == []


def test_send_ops_monitor_email_sends_for_unfixed(monkeypatch):
    sent: list[dict] = []
    handoffs: list[dict] = []

    def _fake_send(**kwargs):
        sent.append(kwargs)

    def _fake_handoff(**kwargs):
        handoffs.append(kwargs)
        return {"open_count": 1, "resolved_count": 0, "items": []}

    monkeypatch.setattr("value_investor.ops_monitor.send_report_email", _fake_send)
    monkeypatch.setattr(
        "value_investor.ops_monitor.EmailConfig.from_env",
        lambda: object(),
    )
    monkeypatch.setattr(
        "value_investor.project_traffic.handoff_ops_monitor_email_to_pm",
        _fake_handoff,
    )
    report = OpsMonitorReport(
        run_at="2026-07-29T07:00:00+00:00",
        overall="fail",
        findings=[
            OpsFinding(
                severity="fail",
                category="workflows",
                title="Workflow overdue: FTSE Ingest Loop",
                summary="stale",
            )
        ],
    )
    assert send_ops_monitor_email(report, only_if_not_ok=True) is True
    assert [row["subject"] for row in sent] == ["FTSE Ops Monitor — FAIL"]
    assert "Planned rectification:" in sent[0]["text_body"]
    assert len(handoffs) == 1
    assert handoffs[0]["email_subject"] == "FTSE Ops Monitor — FAIL"
    assert len(handoffs[0]["findings"]) == 1


def test_ops_monitor_email_body_includes_planned_rectification():
    from value_investor.ops_monitor import format_ops_monitor_html, format_ops_monitor_text

    report = OpsMonitorReport(
        run_at="2026-09-15T19:00:00+00:00",
        overall="warn",
        findings=[
            OpsFinding(
                severity="warn",
                category="ingest",
                title="Buy-tier filing ingest stalled",
                summary="zero bodies",
            )
        ],
    )
    text_body = format_ops_monitor_text(report)
    html_body = format_ops_monitor_html(report)
    assert "Planned rectification: human_triage" in text_body
    assert "Planned rectification: human_triage" in html_body


def test_check_workflow_freshness_suppresses_failure_when_recovery_in_flight():
    success_at = weekday_noon_utc() - timedelta(hours=2)
    failure_at = (weekday_noon_utc() - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    idle_queue = {
        "open_count": 0,
        "pr_open_count": 0,
        "in_flight_branch": None,
        "in_flight_pr": None,
    }

    def _latest(workflow, **_kwargs):
        return {
            "id": 10,
            "created_at": success_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
        }

    def _failures(workflow, **_kwargs):
        return [{"id": 99, "created_at": failure_at}]

    def _active(workflow, **_kwargs):
        return [{"id": 100, "status": "in_progress"}]

    with (
        patch("value_investor.ops_monitor._github_token", return_value="test-token"),
        patch("value_investor.ops_monitor.latest_workflow_run", side_effect=_latest),
        patch("value_investor.ops_monitor.recent_workflow_failures", side_effect=_failures),
        patch("value_investor.ops_monitor.active_workflow_runs", side_effect=_active),
        patch("value_investor.ops_monitor.recovery_bundle_in_flight", return_value=(False, [])),
    ):
        findings, _checks = check_workflow_freshness(
            queue_status=idle_queue, now=weekday_noon_utc()
        )
    failure_rows = [row for row in findings if "workflow failure" in row.title.lower()]
    assert failure_rows
    assert all(row.fixed for row in failure_rows)
    assert _overall_status(findings) != "fail" or not any(
        row.severity == "fail" and not row.fixed for row in failure_rows
    )


@patch("value_investor.ops_monitor.list_open_pull_requests", return_value=[])
@patch("value_investor.ops_monitor.check_workflow_freshness", return_value=([], []))
@patch("value_investor.ops_monitor.check_indicator_integrity", return_value=[])
@patch("value_investor.ops_monitor.check_phase_b_producer_progress", return_value=[])
@patch("value_investor.ops_monitor.check_thin_memo_learning_gap", return_value=[])
@patch("value_investor.ops_monitor.check_lifecycle_maturity_trajectory", return_value=[])
@patch("value_investor.ops_monitor.check_cision_direct_coverage", return_value=[])
@patch("value_investor.ops_monitor.check_amf_direct_coverage", return_value=[])
@patch("value_investor.ops_monitor.check_hkex_direct_coverage", return_value=[])
@patch("value_investor.ops_monitor.check_sec_companyfacts_coverage", return_value=[])
@patch("value_investor.ops_monitor.check_post_sell_cue_digest", return_value=[])
@patch("value_investor.ops_monitor.check_hold_period_counterfactual", return_value=[])
@patch("value_investor.ops_monitor.check_total_return_view", return_value=[])
@patch("value_investor.ops_monitor.check_track_statistics", return_value=[])
@patch("value_investor.ops_monitor.check_combined_tagged_learning", return_value=[])
@patch("value_investor.ops_monitor.check_shard_nav_fx_warp", return_value=[])
@patch("value_investor.ops_monitor.check_universe_filing_archive_miss_rate", return_value=[])
@patch("value_investor.ops_monitor.check_p1_first_run_pin", return_value=[])
@patch("value_investor.ops_monitor.check_decision_input_inventory", return_value=[])
@patch("value_investor.ops_monitor.check_buy_tier_flip_lag", return_value=[])
@patch("value_investor.ops_monitor.check_memo_rememo_backlog", return_value=[])
@patch("value_investor.ops_monitor.check_ops_budget", return_value=[])
@patch("value_investor.ops_monitor.check_paper_learning_tracks", return_value=[])
@patch("value_investor.ops_monitor.check_source_allowlist_reachability", return_value=[])
def test_run_ops_monitor_reverifies_after_health_log_repair(
    _allowlist_reach,
    _paper,
    _budget,
    _rememo,
    _flip_lag,
    _decision_inputs,
    _p1_pin,
    _archive_miss,
    _shard_fx,
    _tagged,
    _track_stats,
    _total_return,
    _hold_period,
    _post_sell_digest,
    _sec_companyfacts,
    _hkex_direct,
    _amf_direct,
    _cision_direct,
    _lifecycle,
    _thin_memo,
    _phase_b,
    _integrity,
    _workflows,
    _prs,
    tmp_path: Path,
    monkeypatch,
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "value_investor.ops_finding_lanes._ingest_schedule_bits",
        lambda *a, **k: (0, 0, []),
    )
    monkeypatch.setattr(
        "value_investor.ops_finding_lanes.append_scheduling_rollup_finding",
        lambda findings: findings,
    )
    latest = tmp_path / "latest.json"
    latest.write_text(
        json.dumps(
            {"updated_at": datetime.now(UTC).isoformat(), "reports": [{"ticker": "BT-A.L"}]}
        ),
        encoding="utf-8",
    )
    health = tmp_path / "ingest_health_log.json"
    health.write_text("{not-json", encoding="utf-8")
    tasks = tmp_path / "engineering_tasks.json"
    tasks.write_text(json.dumps({"tasks": []}), encoding="utf-8")
    status_path = tmp_path / "ops_status.json"

    with (
        patch("value_investor.ops_monitor.COMMITTED_TASKS_PATH", tasks),
        patch("value_investor.ops_monitor.recent_workflow_failures", return_value=[]),
        patch(
            "value_investor.ops_monitor.check_engineering_sync",
            return_value=([], type("R", (), {"repairs": [], "should_redispatch": False})()),
        ),
        patch(
            "value_investor.ops_monitor.run_engineering_sync",
            return_value=type("R", (), {"repairs": [], "should_redispatch": False})(),
        ),
        patch(
            "value_investor.ops_monitor.evaluate_engineering_dispatch",
            return_value=type("D", (), {"should_dispatch": False})(),
        ),
        patch("value_investor.ops_monitor.check_committed_json", return_value=[]),
        patch("value_investor.ops_monitor.check_backtest_history", return_value=[]),
        patch("value_investor.ops_monitor.check_screen_premise_backtest", return_value=[]),
        patch("value_investor.ops_monitor.check_latest_bundle", return_value=[]),
        patch(
            "value_investor.ops_monitor.check_engineering_queue",
            return_value=([], {"open_count": 0, "pr_open_count": 0}),
        ),
        patch("value_investor.backtest_health.run_backtest_health", return_value=None),
    ):
        report = run_ops_monitor(
            latest_path=latest,
            health_log_path=health,
            tasks_path=tasks,
            status_path=status_path,
            apply_fixes=True,
            draft_tasks=False,
        )

    assert report.auto_fixes
    needs = findings_needing_investigation(report.findings)
    assert not any(row.severity == "fail" for row in needs)
    assert any(row.fixed and "corrupt" in row.title.lower() for row in report.findings)
    # Re-verify replaces the corrupt fail with post-repair truth (thin history warn).
    assert any("thin history" in row.title.lower() for row in needs) or report.overall == "ok"
    assert json.loads(health.read_text(encoding="utf-8")).get("entries") == []


@patch("value_investor.ops_monitor.list_open_pull_requests", return_value=[])
@patch("value_investor.ops_monitor.check_workflow_freshness", return_value=([], []))
@patch("value_investor.ops_monitor.check_indicator_integrity", return_value=[])
@patch("value_investor.ops_monitor.check_phase_b_producer_progress", return_value=[])
@patch("value_investor.ops_monitor.check_thin_memo_learning_gap", return_value=[])
@patch("value_investor.ops_monitor.check_lifecycle_maturity_trajectory", return_value=[])
@patch("value_investor.ops_monitor.check_cision_direct_coverage", return_value=[])
@patch("value_investor.ops_monitor.check_amf_direct_coverage", return_value=[])
@patch("value_investor.ops_monitor.check_hkex_direct_coverage", return_value=[])
@patch("value_investor.ops_monitor.check_sec_companyfacts_coverage", return_value=[])
@patch("value_investor.ops_monitor.check_post_sell_cue_digest", return_value=[])
@patch("value_investor.ops_monitor.check_hold_period_counterfactual", return_value=[])
@patch("value_investor.ops_monitor.check_total_return_view", return_value=[])
@patch("value_investor.ops_monitor.check_track_statistics", return_value=[])
@patch("value_investor.ops_monitor.check_combined_tagged_learning", return_value=[])
@patch("value_investor.ops_monitor.check_shard_nav_fx_warp", return_value=[])
@patch("value_investor.ops_monitor.check_universe_filing_archive_miss_rate", return_value=[])
@patch("value_investor.ops_monitor.check_p1_first_run_pin", return_value=[])
@patch("value_investor.ops_monitor.check_decision_input_inventory", return_value=[])
@patch("value_investor.ops_monitor.check_buy_tier_flip_lag", return_value=[])
@patch("value_investor.ops_monitor.check_memo_rememo_backlog", return_value=[])
@patch("value_investor.ops_monitor.check_ops_budget", return_value=[])
@patch("value_investor.ops_monitor.check_paper_learning_tracks", return_value=[])
@patch("value_investor.ops_monitor.check_source_allowlist_reachability", return_value=[])
def test_run_ops_monitor_writes_status(
    _allowlist_reach,
    _paper,
    _budget,
    _rememo,
    _flip_lag,
    _decision_inputs,
    _p1_pin,
    _archive_miss,
    _shard_fx,
    _tagged,
    _track_stats,
    _total_return,
    _hold_period,
    _post_sell_digest,
    _sec_companyfacts,
    _hkex_direct,
    _amf_direct,
    _cision_direct,
    _lifecycle,
    _thin_memo,
    _phase_b,
    _integrity,
    _workflows,
    _prs,
    tmp_path: Path,
    monkeypatch,
):
    monkeypatch.chdir(tmp_path)
    latest = tmp_path / "latest.json"
    latest.write_text(
        json.dumps(
            {"updated_at": datetime.now(UTC).isoformat(), "reports": [{"ticker": "BT-A.L"}]}
        ),
        encoding="utf-8",
    )
    health = tmp_path / "ingest_health_log.json"
    health.write_text(
        json.dumps({"entries": [], "updated_at": datetime.now(UTC).isoformat()}), encoding="utf-8"
    )
    status_path = tmp_path / "ops_status.json"

    with patch("value_investor.ops_monitor.check_screen_premise_backtest", return_value=[]):
        report = run_ops_monitor(
            latest_path=latest,
            health_log_path=health,
            status_path=status_path,
            apply_fixes=False,
            draft_tasks=False,
        )
    assert status_path.exists()
    assert report.overall in {"ok", "warn", "fail"}


def test_restored_health_log_passes_ingest_checks():
    findings = check_ingest_health_log(Path("docs/data/ingest_health_log.json"))
    corrupt = [row for row in findings if row.title == "Ingest health log is corrupt"]
    assert not corrupt


_NEXT_OPS_SLOT = datetime(2026, 12, 15, 13, 15, tzinfo=UTC)


def _write_ingest_health_log(directory: Path, entries: list[dict]) -> Path:
    path = directory / "ingest_health_log.json"
    path.write_text(json.dumps({"entries": entries}), encoding="utf-8")
    return path


def _health_cutoff(run_at: str, deferred: int, *, completed: int = 5) -> dict:
    return {
        "run_at": run_at,
        "runtime_cutoff": True,
        "targets_deferred": deferred,
        "targets_completed": completed,
        "cutoff_reason": "per_ticker_budget",
    }


def _health_finished(run_at: str) -> dict:
    return {
        "run_at": run_at,
        "runtime_cutoff": False,
        "targets_deferred": 0,
        "targets_completed": 1,
    }


def _runtime_cutoff_findings(findings: list[OpsFinding]) -> list[OpsFinding]:
    return [row for row in findings if row.title == "Ingest loop hit runtime cutoff"]


def _assert_cutoff_warning(finding: OpsFinding) -> None:
    assert finding.title == "Ingest loop hit runtime cutoff"
    assert finding.severity == "warn"
    assert finding.category == "ingest"
    assert finding.auto_fixable is False


def test_check_ingest_health_log_warns_on_runtime_cutoff(tmp_path: Path):
    health = tmp_path / "ingest_health_log.json"
    health.write_text(
        json.dumps(
            {
                "entries": [
                    {"run_at": "2026-08-10T07:00:00+00:00", "targets_deferred": 0},
                    {
                        "run_at": "2026-08-11T07:34:00+00:00",
                        "runtime_cutoff": True,
                        "targets_deferred": 7,
                        "targets_completed": 5,
                        "cutoff_reason": "per_ticker_budget",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    findings = check_ingest_health_log(
        health,
        now=datetime(2026, 8, 11, 11, 0, tzinfo=UTC),
    )
    cutoff = _runtime_cutoff_findings(findings)
    assert len(cutoff) == 1
    _assert_cutoff_warning(cutoff[0])
    assert "7 ticker" in cutoff[0].summary


def test_runtime_cutoff_first_after_non_cutoff_is_suppressed(tmp_path: Path):
    health = _write_ingest_health_log(
        tmp_path,
        [
            _health_cutoff("2026-12-15T04:22:00+00:00", 4),
            _health_finished("2026-12-15T08:24:00+00:00"),
            _health_cutoff("2026-12-15T12:50:00+00:00", 7, completed=14),
        ],
    )
    findings = check_ingest_health_log(health, now=_NEXT_OPS_SLOT)
    assert _runtime_cutoff_findings(findings) == []


def test_runtime_cutoff_deferred_count_fell_is_suppressed(tmp_path: Path):
    """A follow-up that reduced the deferred set stays quiet at the next slot.

    13:15 UTC is the slot after the 07:50 cutoff. The 09:00 chunk is already
    older than three hours, and targets_deferred fell, so the finding stays off.
    """
    health = _write_ingest_health_log(
        tmp_path,
        [
            _health_finished("2026-12-15T06:00:00+00:00"),
            _health_cutoff("2026-12-15T07:50:00+00:00", 7, completed=14),
            _health_cutoff("2026-12-15T09:00:00+00:00", 3, completed=4),
        ],
    )
    findings = check_ingest_health_log(health, now=_NEXT_OPS_SLOT)
    assert _runtime_cutoff_findings(findings) == []


def test_runtime_cutoff_deferred_count_stuck_is_warned(tmp_path: Path):
    for latest_deferred in (7, 8):
        health = _write_ingest_health_log(
            tmp_path,
            [
                _health_cutoff("2026-12-15T12:00:00+00:00", 7, completed=14),
                _health_cutoff(
                    "2026-12-15T12:40:00+00:00",
                    latest_deferred,
                    completed=0,
                ),
            ],
        )
        findings = check_ingest_health_log(health, now=_NEXT_OPS_SLOT)
        cutoff = _runtime_cutoff_findings(findings)
        assert len(cutoff) == 1
        _assert_cutoff_warning(cutoff[0])
        assert f"{latest_deferred} ticker" in cutoff[0].summary


def test_runtime_cutoff_older_than_three_hours_without_followup_is_warned(tmp_path: Path):
    health = _write_ingest_health_log(
        tmp_path,
        [
            _health_finished("2026-12-15T06:00:00+00:00"),
            _health_cutoff("2026-12-15T07:50:00+00:00", 7, completed=14),
        ],
    )
    findings = check_ingest_health_log(health, now=_NEXT_OPS_SLOT)
    cutoff = _runtime_cutoff_findings(findings)
    assert len(cutoff) == 1
    _assert_cutoff_warning(cutoff[0])
    assert "7 ticker" in cutoff[0].summary
    assert "3 hours" in cutoff[0].summary


def test_runtime_cutoff_non_cutoff_latest_entry_is_not_warned(tmp_path: Path):
    health = _write_ingest_health_log(
        tmp_path,
        [
            _health_cutoff("2026-12-15T07:50:00+00:00", 7, completed=14),
            _health_finished("2026-12-15T08:24:00+00:00"),
        ],
    )
    findings = check_ingest_health_log(health, now=_NEXT_OPS_SLOT)
    assert _runtime_cutoff_findings(findings) == []


def test_ops_monitor_cli_accepts_run_json_after_subcommand():
    from value_investor.ops_monitor_cli import main

    with patch("value_investor.ops_monitor_cli.run_ops_monitor") as mock_run:
        mock_run.return_value = OpsMonitorReport(
            run_at="2026-07-29T00:00:00+00:00",
            overall="ok",
        )
        with patch("value_investor.ops_monitor_cli.append_monitor_log_entry"):
            rc = main(["run", "--json", "--no-apply", "--no-draft"])
    assert rc == 0


def test_monitored_workflows_include_library_ladder():
    ladder = next(row for row in MONITORED_WORKFLOWS if row["key"] == "library_ladder")
    assert ladder["workflow"] == "library-grow.yml"
    assert ladder["weekdays"] == {6}
    assert ladder["max_age_hours"] == 36


def test_monitored_workflows_include_safe_extensions():
    keys = {row["key"] for row in MONITORED_WORKFLOWS}
    assert {
        "model_review",
        "email_report",
        "data_backup",
        "paper_auto",
        "ops_monitor",
    } <= keys
    sunday = {row["key"] for row in MONITORED_WORKFLOWS if row["weekdays"] == {6}}
    assert {"model_review", "email_report", "data_backup"} <= sunday
    paper = next(row for row in MONITORED_WORKFLOWS if row["key"] == "paper_auto")
    assert paper["weekdays"] == {0, 1, 2, 3, 4}
    assert paper["max_age_hours"] == 28


def _sunday_morning_checks() -> list[dict]:
    return [
        {
            "workflow": "analysis-review.yml",
            "name": "Modelling analysis review",
            "expected_today": True,
            "stale": True,
            "last_success_at": "2026-08-23T10:35:11+00:00",
        },
        {
            "workflow": "data-backup.yml",
            "name": "FTSE Data Backup",
            "expected_today": True,
            "stale": True,
            "last_success_at": "2026-08-23T13:06:48+00:00",
        },
        {
            "workflow": "email-report.yml",
            "name": "Email report",
            "expected_today": True,
            "stale": True,
            "last_success_at": "2026-08-23T06:21:15+00:00",
        },
    ]


def test_evaluate_email_deferral_sunday_morning_pre_slot():
    from value_investor.ops_monitor import evaluate_email_deferral

    now = datetime(2026, 8, 30, 7, 46, tzinfo=UTC)  # Sunday 07:46
    findings = [
        OpsFinding(
            severity="fail",
            category="workflows",
            title="Workflow overdue: Modelling analysis review",
            summary="No successful run within 36h.",
        ),
        OpsFinding(
            severity="fail",
            category="workflows",
            title="Workflow overdue: FTSE Data Backup",
            summary="No successful run within 36h.",
        ),
        OpsFinding(
            severity="warn",
            category="workflows",
            title="Workflow overdue: Email report",
            summary="No successful run within 36h. Recovery bundle in flight (email-report.yml#1).",
        ),
        OpsFinding(
            severity="warn",
            category="dashboard",
            title="Dashboard bundle is stale",
            summary="latest.json updated 2026-08-23T06:22:09+00:00",
        ),
    ]
    deferred, reasons = evaluate_email_deferral(findings, _sunday_morning_checks(), now=now)
    assert deferred is True
    assert len(reasons) >= 3


def test_evaluate_email_deferral_after_slots_is_actionable():
    from value_investor.ops_monitor import evaluate_email_deferral

    now = datetime(2026, 8, 30, 13, 30, tzinfo=UTC)  # after data-backup ready
    findings = [
        OpsFinding(
            severity="fail",
            category="workflows",
            title="Workflow overdue: FTSE Data Backup",
            summary="No successful run within 36h.",
        ),
    ]
    deferred, reasons = evaluate_email_deferral(findings, _sunday_morning_checks(), now=now)
    assert deferred is False
    assert reasons == []


def test_send_ops_monitor_email_skips_when_deferred(monkeypatch):
    sent: list[str] = []

    def _fake_send(**kwargs):
        sent.append(kwargs["subject"])

    monkeypatch.setattr("value_investor.ops_monitor.send_report_email", _fake_send)
    monkeypatch.setattr(
        "value_investor.ops_monitor.EmailConfig.from_env",
        lambda: object(),
    )
    report = OpsMonitorReport(
        run_at="2026-08-30T07:46:00+00:00",
        overall="fail",
        findings=[
            OpsFinding(
                severity="fail",
                category="workflows",
                title="Workflow overdue: Modelling analysis review",
                summary="stale",
            )
        ],
        email_deferred=True,
        email_defer_reasons=["Modelling analysis review: scheduled slot not reached yet"],
    )
    assert send_ops_monitor_email(report, only_if_not_ok=True) is False
    assert sent == []


def test_ops_monitor_cli_exit_zero_when_email_deferred():
    from value_investor.ops_monitor_cli import main

    with patch("value_investor.ops_monitor_cli.run_ops_monitor") as mock_run:
        mock_run.return_value = OpsMonitorReport(
            run_at="2026-08-30T07:46:00+00:00",
            overall="fail",
            findings=[
                OpsFinding(
                    severity="fail",
                    category="workflows",
                    title="Workflow overdue: Modelling analysis review",
                    summary="stale",
                )
            ],
            email_deferred=True,
            email_defer_reasons=["pre-slot"],
        )
        with patch("value_investor.ops_monitor_cli.append_monitor_log_entry"):
            with patch("value_investor.ops_monitor_cli.send_ops_monitor_email") as mock_email:
                mock_email.return_value = False
                rc = main(["run", "--json", "--email", "--allow-workflow-stale-exit-zero"])
    assert rc == 0


_CORE_TRACK_IDS = ("rules", "ai_judgment", "buy_tier_level")


def _track_row(*, acted: bool = True) -> dict:
    return {"acted": acted, "trades": 1, "note": "ok"}


def _write_paper_learning_root(
    tmp_path: Path,
    *,
    after_settle: bool = True,
    acted: bool = True,
    holdings: bool = True,
    include_shadow: bool = True,
    shadow_in_review: bool = True,
    omit_review_tracks: tuple[str, ...] = (),
    omit_summary_tracks: tuple[str, ...] = (),
    omit_review: bool = False,
) -> Path:
    paper = tmp_path / "paper_automation"
    paper.mkdir()
    (paper / "last_run.json").write_text(
        json.dumps(
            {
                "acted": acted,
                "gate": {"after_settle": after_settle, "can_act": after_settle},
                "generated_at": "2026-09-11T08:30:00+00:00",
            }
        ),
        encoding="utf-8",
    )
    tracks = {track_id: _track_row(acted=acted) for track_id in _CORE_TRACK_IDS}
    for track_id in omit_summary_tracks:
        tracks.pop(track_id, None)
    if include_shadow:
        tracks["ai_judgment_calibrated"] = _track_row(acted=True)
        shadow_dir = paper / "ai_judgment_calibrated"
        shadow_dir.mkdir()
        (shadow_dir / "config.json").write_text("{}", encoding="utf-8")
    (paper / "learning_tracks_summary.json").write_text(
        json.dumps({"tracks": tracks}),
        encoding="utf-8",
    )
    if not omit_review:
        reviews = {track_id: {"metrics": {"excess_after_costs": -0.28}} for track_id in tracks}
        if include_shadow and not shadow_in_review:
            reviews.pop("ai_judgment_calibrated", None)
        for track_id in omit_review_tracks:
            reviews.pop(track_id, None)
        (paper / "learning_tracks_review.json").write_text(
            json.dumps(
                {
                    "reviews": reviews,
                    "beat_market": False,
                    "beat_control": True,
                    "verdict": "underperforming",
                }
            ),
            encoding="utf-8",
        )
    buy_dir = paper / "buy_tier_level"
    buy_dir.mkdir()
    fund_holdings = {"FOO.L": {"ticker": "FOO.L"}} if holdings else {}
    (buy_dir / "automated_fund.json").write_text(
        json.dumps({"cash": 0.0 if holdings else 1000.0, "holdings": fund_holdings}),
        encoding="utf-8",
    )
    # Observe-only agree/veto rollup present when core tracks have acted.
    # Non-empty tracks — an empty/bootstrap stub now warns (publish allowlist gap).
    (paper / "learning_tracks_llm_agree_veto.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "observe_only": True,
                "influences_live": False,
                "tracks": {
                    "buy_tier_level": {
                        "track_id": "buy_tier_level",
                        "card_count": 1,
                        "observe_only": True,
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    return paper


def test_check_paper_learning_tracks_healthy_ignores_underperforming_excess(tmp_path: Path):
    paper = _write_paper_learning_root(tmp_path)
    assert check_paper_learning_tracks(paper) == []


def test_check_paper_learning_tracks_warns_when_agree_veto_rollup_missing(tmp_path: Path):
    paper = _write_paper_learning_root(tmp_path)
    (paper / "learning_tracks_llm_agree_veto.json").unlink()
    titles = [row.title for row in check_paper_learning_tracks(paper)]
    assert "LLM agree/veto shadow rollup missing" in titles


def test_check_paper_learning_tracks_warns_when_agree_veto_rollup_empty(tmp_path: Path):
    paper = _write_paper_learning_root(tmp_path)
    (paper / "learning_tracks_llm_agree_veto.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "observe_only": True,
                "influences_live": False,
                "tracks": {},
                "note": "Bootstrap stub so ops-monitor does not warn before the next pass.",
            }
        ),
        encoding="utf-8",
    )
    titles = [row.title for row in check_paper_learning_tracks(paper)]
    assert "LLM agree/veto shadow rollup empty" in titles


def test_check_paper_learning_tracks_flags_missing_review(tmp_path: Path):
    paper = _write_paper_learning_root(tmp_path, omit_review=True)
    titles = [row.title for row in check_paper_learning_tracks(paper)]
    assert "Learning-tracks review missing" in titles


def test_check_paper_learning_tracks_flags_missing_core_review_track(tmp_path: Path):
    paper = _write_paper_learning_root(tmp_path, omit_review_tracks=("ai_judgment",))
    titles = [row.title for row in check_paper_learning_tracks(paper)]
    assert "Learning-tracks review missing core tracks" in titles


def test_check_paper_learning_tracks_flags_shadow_omitted_from_review(tmp_path: Path):
    paper = _write_paper_learning_root(tmp_path, shadow_in_review=False)
    titles = [row.title for row in check_paper_learning_tracks(paper)]
    assert "Calibrated shadows missing from decision-review" in titles


def test_check_paper_learning_tracks_flags_empty_buy_tier_level(tmp_path: Path):
    paper = _write_paper_learning_root(tmp_path, holdings=False)
    titles = [row.title for row in check_paper_learning_tracks(paper)]
    assert "Buy-tier level cohort empty after acted pass" in titles


def test_check_paper_learning_tracks_warns_on_pre_settle_last_run(tmp_path: Path):
    paper = _write_paper_learning_root(tmp_path, after_settle=False)
    findings = check_paper_learning_tracks(paper)
    assert any(row.title == "Paper-auto last_run is pre-settle only" for row in findings)


def test_check_paper_learning_tracks_warns_when_root_missing(tmp_path: Path):
    findings = check_paper_learning_tracks(tmp_path / "missing")
    assert findings[0].title == "Paper automation root missing"


def test_paper_learning_findings_defer_before_paper_auto_ready():
    from value_investor.ops_monitor import finding_email_defer_reason

    finding = OpsFinding(
        severity="fail",
        category="paper",
        title="Learning-tracks review missing",
        summary="missing",
    )
    morning = datetime(2026, 9, 11, 7, 45, tzinfo=UTC)  # Friday before 10:00
    reason = finding_email_defer_reason(finding, workflow_checks=[], now=morning)
    assert reason is not None
    assert "10:00" in reason
    afternoon = datetime(2026, 9, 11, 13, 15, tzinfo=UTC)
    assert finding_email_defer_reason(finding, workflow_checks=[], now=afternoon) is None


def test_check_paper_learning_tracks_warns_on_saturated_knobs(tmp_path: Path):
    paper = _write_paper_learning_root(tmp_path)
    review_path = paper / "learning_tracks_review.json"
    review = json.loads(review_path.read_text(encoding="utf-8"))
    review["reviews"]["ai_judgment"]["saturated_knobs"] = [
        {"knob": "min_conviction", "pressure": "raise", "bound": 0.6, "trigger": "cost drag"},
        {"knob": "max_positions", "pressure": "lower", "bound": 3, "trigger": "excess"},
    ]
    review_path.write_text(json.dumps(review), encoding="utf-8")
    findings = check_paper_learning_tracks(paper)
    saturated = [
        row for row in findings if row.title == "Decision-review knobs saturated at bounds"
    ]
    assert len(saturated) == 1
    assert saturated[0].severity == "warn"
    assert saturated[0].auto_fixable is False
    assert "ai_judgment: min_conviction raise at 0.6, max_positions lower at 3" in (
        saturated[0].summary
    )


def test_saturated_knobs_skip_frozen_books_and_fixed_knob_labs(tmp_path: Path):
    paper = _write_paper_learning_root(tmp_path)
    review_path = paper / "learning_tracks_review.json"
    review = json.loads(review_path.read_text(encoding="utf-8"))
    pressure = [{"knob": "sector_cap", "pressure": "lower", "bound": 0.2, "trigger": "x"}]
    for track_id in ("ai_judgment", "rules", "ai_judgment_hold5_fair"):
        review["reviews"][track_id] = {"saturated_knobs": pressure}
    review_path.write_text(json.dumps(review), encoding="utf-8")
    (paper / "assessment_model.json").write_text(
        json.dumps({"frozen_tracks": {"rules": {"reason": "stress"}}}), encoding="utf-8"
    )
    twin_dir = paper / "ai_judgment_hold5_fair"
    twin_dir.mkdir()
    (twin_dir / "config.json").write_text(
        json.dumps({"track_id": "ai_judgment_hold5_fair", "is_churn_policy_twin": True}),
        encoding="utf-8",
    )

    saturated = [
        row
        for row in check_paper_learning_tracks(paper)
        if row.title == "Decision-review knobs saturated at bounds"
    ]

    assert len(saturated) == 1
    assert "ai_judgment: sector_cap lower at 0.2" in saturated[0].summary
    assert "rules:" not in saturated[0].summary
    assert "ai_judgment_hold5_fair" not in saturated[0].summary


def test_committed_paper_learning_tracks_are_complete():
    # Saturation, empty agree/veto rollup, pre-settle last_run, and post-settle
    # acted=false skips are data-dependent observe findings (rollup stays a
    # bootstrap stub until the next paper-auto publish with F1 overlays;
    # last_run / acted flip with each paper-auto pass), not structural gaps in
    # the committed track layout.
    _observe_only = {
        "Decision-review knobs saturated at bounds",
        "LLM agree/veto shadow rollup empty",
        "Paper-auto last_run is pre-settle only",
        "Core learning tracks did not act",
    }
    structural = [row for row in check_paper_learning_tracks() if row.title not in _observe_only]
    assert structural == []


def test_check_phase_b_producer_progress_flags_essay_only_store(tmp_path: Path):
    research_root = tmp_path / "research"
    ticker = research_root / "AAA.L"
    ticker.mkdir(parents=True)
    (ticker / "research.json").write_text(
        json.dumps({"ticker": "AAA.L", "mode": "initial", "research_verdict": "accumulate"}),
        encoding="utf-8",
    )
    findings = check_phase_b_producer_progress(research_root, min_structured=3)
    assert len(findings) == 1
    assert findings[0].severity == "fail"
    assert "structured-verdict producer stalled" in findings[0].title.lower()
    assert "do not widen rememo_reason" in findings[0].summary.lower()


def test_check_phase_b_producer_progress_passes_when_structured_modes_present(tmp_path: Path):
    research_root = tmp_path / "research"
    for idx, mode in enumerate(
        ("structured_verdict", "structured_verdict_update", "structured_verdict_gap_fill")
    ):
        ticker = research_root / f"T{idx}.L"
        ticker.mkdir(parents=True)
        (ticker / "research.json").write_text(
            json.dumps({"ticker": ticker.name, "mode": mode, "research_verdict": "neutral"}),
            encoding="utf-8",
        )
    assert check_phase_b_producer_progress(research_root) == []


def test_parse_published_research_mode_from_structured_memo_header():
    from value_investor.email_agent import _parse_published_research_mode

    markdown = (
        "# Example plc (EX.L) — Research memo\n\n"
        "_Version 1 · Updated 2026-09-14T09:48:32+00:00 · Mode: structured_verdict_\n"
    )
    parsed = _parse_published_research_mode(markdown)
    assert parsed == ("2026-09-14T09:48:32+00:00", "structured_verdict")


def test_apply_auto_fixes_lands_phase_b_from_published_memos(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    research_root = tmp_path / "research"
    ticker = research_root / "AAA.L"
    ticker.mkdir(parents=True)
    (ticker / "research.json").write_text(
        json.dumps({"ticker": "AAA.L", "mode": "initial", "research_verdict": "accumulate"}),
        encoding="utf-8",
    )
    findings = check_phase_b_producer_progress(research_root)
    assert findings[0].auto_fixable is True

    with patch(
        "value_investor.email_agent.repair_published_structured_verdict_to_committed",
        return_value=3,
    ) as repair_mock:
        fixes = apply_auto_fixes(findings, apply=True)

    repair_mock.assert_called_once()
    assert any(row.get("action") == "repair_phase_b_published_memos" for row in fixes)
    assert findings[0].fixed is True
    assert "landed 3 published" in (findings[0].action_taken or "")


def test_repair_published_structured_verdict_to_committed(tmp_path: Path):
    from value_investor.email_agent import repair_published_structured_verdict_to_committed

    memo_dir = tmp_path / "docs" / "research"
    committed_root = tmp_path / "docs" / "data" / "research"
    memo_dir.mkdir(parents=True)
    ticker_dir = committed_root / "EX.L"
    ticker_dir.mkdir(parents=True)
    (ticker_dir / "research.json").write_text(
        json.dumps(
            {
                "ticker": "EX.L",
                "name": "Example plc",
                "mode": "initial",
                "research_verdict": "accumulate",
                "risk_tags": ["cyclical"],
            }
        ),
        encoding="utf-8",
    )
    (memo_dir / "EX.L.md").write_text(
        "# Example plc (EX.L) — Research memo\n\n"
        "_Version 1 · Updated 2026-09-14T10:00:00+00:00 · Mode: structured_verdict_\n\n"
        "## RESEARCH VERDICT\n"
        "Verdict: neutral\n"
        "Risk: medium\n"
        "Confidence: 0.55\n"
        "Rationale: Slim Phase B landing.\n"
        "RiskTags: cyclical, leverage\n",
        encoding="utf-8",
    )

    repaired = repair_published_structured_verdict_to_committed(
        memo_dir=memo_dir,
        committed_root=committed_root,
    )
    assert repaired == 1
    payload = json.loads((ticker_dir / "research.json").read_text(encoding="utf-8"))
    assert payload["mode"] == "structured_verdict"
    assert payload["updated_at"] == "2026-09-14T10:00:00+00:00"
    assert payload["research_verdict"] == "neutral"
    assert payload["research_confidence"] == 0.55
    assert (ticker_dir / "research.md").exists()


def test_check_engineering_queue_reports_merge_sync_lag(tmp_path: Path, monkeypatch):
    from value_investor.project_traffic import QUEUE_MERGE_SYNC_FINDING_TITLE

    tasks_path = tmp_path / "engineering_tasks.json"
    tasks_path.write_text(
        json.dumps(
            {
                "tasks": [
                    {
                        "id": "eng-20260915-04",
                        "status": "pr_open",
                        "branch_name": "cursor/eng-20260915-04-1de3",
                        "area": "ingest",
                        "title": "cashflow",
                        "summary": "x",
                        "priority": "high",
                        "priority_score": 50,
                        "source": "test",
                        "allowed_paths": ["src/value_investor/research/ingest.py"],
                        "blocked_paths": [],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "value_investor.engineering_recovery.list_merge_sync_lag_tasks",
        lambda **kwargs: [
            {
                "task_id": "eng-20260915-04",
                "branch": "cursor/eng-20260915-04-1de3",
                "pr_number": 652,
                "merged_at": "2026-09-15T13:49:04Z",
            }
        ],
    )
    findings, _ = check_engineering_queue(tasks_path=tasks_path, open_prs=[], token="x")
    titles = [row.title for row in findings]
    assert QUEUE_MERGE_SYNC_FINDING_TITLE in titles
    sync = next(row for row in findings if row.title == QUEUE_MERGE_SYNC_FINDING_TITLE)
    assert sync.auto_fixable is True
    assert sync.severity == "warn"


def test_check_engineering_queue_reports_pr_open_stamp_lag(tmp_path: Path, monkeypatch):
    from value_investor.engineering_recovery import PR_OPEN_STAMP_LAG_FINDING_TITLE

    tasks_path = tmp_path / "engineering_tasks.json"
    tasks_path.write_text(
        json.dumps(
            {
                "tasks": [
                    {
                        "id": "eng-20260917-06",
                        "status": "open",
                        "area": "scoring",
                        "title": "fcf",
                        "summary": "x",
                        "priority": "high",
                        "priority_score": 50,
                        "source": "test",
                        "auto_merge": True,
                        "allowed_paths": ["src/value_investor/scoring/fcf.py"],
                        "blocked_paths": [],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "value_investor.engineering_recovery.list_pr_open_stamp_lag_tasks",
        lambda **kwargs: [
            {
                "task_id": "eng-20260917-06",
                "branch": "cursor/eng-20260917-06-1de3",
                "pr_number": 686,
            }
        ],
    )
    monkeypatch.setattr(
        "value_investor.engineering_recovery.list_merge_sync_lag_tasks",
        lambda **kwargs: [],
    )
    findings, _ = check_engineering_queue(tasks_path=tasks_path, open_prs=[], token="x")
    titles = [row.title for row in findings]
    assert PR_OPEN_STAMP_LAG_FINDING_TITLE in titles
    lag = next(row for row in findings if row.title == PR_OPEN_STAMP_LAG_FINDING_TITLE)
    assert lag.auto_fixable is True


def test_apply_auto_fixes_marks_stamp_lag_fixed(tmp_path: Path):
    from value_investor.engineering_recovery import (
        PR_OPEN_STAMP_LAG_FINDING_TITLE,
        RecoveryResult,
    )

    tasks_path = tmp_path / "engineering_tasks.json"
    tasks_path.write_text(json.dumps({"tasks": []}), encoding="utf-8")
    findings = [
        OpsFinding(
            severity="warn",
            category="engineering",
            title=PR_OPEN_STAMP_LAG_FINDING_TITLE,
            summary="eng-20260917-06",
            auto_fixable=True,
        )
    ]
    with patch(
        "value_investor.ops_monitor.recover_engineering_queue",
        return_value=RecoveryResult(restamped=["eng-20260917-06"]),
    ):
        fixes = apply_auto_fixes(findings, tasks_path=tasks_path, open_prs=[], apply=True)
    assert fixes
    assert findings[0].fixed
    assert "restamped open → pr_open" in (findings[0].action_taken or "")


def test_send_ops_monitor_email_skips_when_sync_lag_healed():
    from value_investor.ops_monitor import OpsMonitorReport, send_ops_monitor_email
    from value_investor.project_traffic import QUEUE_MERGE_SYNC_FINDING_TITLE

    report = OpsMonitorReport(
        run_at="2026-09-15T14:00:00+00:00",
        overall="ok",
        findings=[
            OpsFinding(
                severity="warn",
                category="engineering",
                title=QUEUE_MERGE_SYNC_FINDING_TITLE,
                summary="fixed",
                auto_fixable=True,
                fixed=True,
                action_taken="project-traffic PM remediated",
            )
        ],
    )
    with patch("value_investor.ops_monitor.send_report_email") as send:
        assert send_ops_monitor_email(report, only_if_not_ok=True) is False
        send.assert_not_called()


def test_check_strategy_book_us_rehearsal_reports_blocks_and_deletion_clock(tmp_path: Path) -> None:
    from value_investor import strategy_book_us_rehearsal as rehearsal
    from value_investor.ops_monitor import check_strategy_book_us_rehearsal

    assert check_strategy_book_us_rehearsal(repo_root=tmp_path) == []
    store = tmp_path / rehearsal.STORE_PATH
    store.parent.mkdir(parents=True)
    store.write_text("{not json", encoding="utf-8")
    [failed] = check_strategy_book_us_rehearsal(repo_root=tmp_path)
    assert (failed.title, failed.severity, failed.auto_fixable) == (
        rehearsal.TITLE_FAILED,
        "warn",
        False,
    )

    payload = {
        "development": {"computed_at": "2026-11-07T10:00:00+00:00", "primary": {"mature": 40}},
        "reveal": {"at": "2026-11-08T10:00:00+00:00"},
        "confirmation": {"verdicts": {"primary": "inconclusive", "bench": "fail_costs"}},
        "licensed_data": {"first_used_at": "2026-11-06T09:00:00+00:00", "deleted_at": None},
    }
    store.write_text(json.dumps(payload), encoding="utf-8")
    now = datetime(2026, 11, 20, 12, tzinfo=UTC)
    findings = check_strategy_book_us_rehearsal(repo_root=tmp_path, now=now)
    by_title = {finding.title: finding for finding in findings}
    assert set(by_title) == {
        rehearsal.TITLE_DEVELOPMENT,
        rehearsal.TITLE_REVEALED,
        rehearsal.TITLE_DELETION_DUE,
    }
    assert by_title[rehearsal.TITLE_DEVELOPMENT].severity == "info"
    assert by_title[rehearsal.TITLE_REVEALED].severity == "info"
    due = by_title[rehearsal.TITLE_DELETION_DUE]
    assert due.severity == "warn"
    assert "2026-12-06" in due.summary and "(16 days)" in due.summary
    assert not any(finding.auto_fixable for finding in findings)

    payload["licensed_data"]["deleted_at"] = "2026-11-21T09:00:00+00:00"
    store.write_text(json.dumps(payload), encoding="utf-8")
    titles = {finding.title for finding in check_strategy_book_us_rehearsal(repo_root=tmp_path)}
    assert rehearsal.TITLE_DELETION_DUE not in titles


def test_check_stale_open_prs_warns_on_pr_conflicting_with_main():
    from value_investor.ops_monitor import check_stale_open_prs
    from value_investor.project_traffic import STALE_OPEN_PR_FINDING_TITLE

    open_prs = [
        {
            "number": 1527,
            "headRefName": "cursor/spike-lab-results-5ced",
            "title": "Spike lab results",
            "mergeable": "CONFLICTING",
        },
        {"number": 1530, "headRefName": "cursor/other-5ced", "mergeable_state": "clean"},
        {"number": 1531, "headRefName": "cursor/eng-20261205-01-1de3", "mergeable_state": "dirty"},
    ]
    findings = check_stale_open_prs(open_prs=open_prs)
    assert len(findings) == 1
    finding = findings[0]
    assert finding.title == STALE_OPEN_PR_FINDING_TITLE
    assert finding.severity == "warn"
    assert finding.category == "engineering"
    assert finding.auto_fixable is False
    assert "#1527 cursor/spike-lab-results-5ced" in finding.summary
    assert "#1531" in finding.summary
    assert "#1530" not in finding.summary


def test_check_stale_open_prs_quiet_when_all_mergeable():
    from value_investor.ops_monitor import check_stale_open_prs

    assert check_stale_open_prs(open_prs=[]) == []
    assert (
        check_stale_open_prs(
            open_prs=[{"number": 1, "headRefName": "cursor/a-5ced", "mergeable": "MERGEABLE"}]
        )
        == []
    )


def test_runner_hours_finding_reaches_ops_status_via_run_ops_monitor(
    isolated_cwd, tmp_path: Path, monkeypatch
) -> None:
    from value_investor import ops_monitor
    from value_investor.complete_names import RUNNER_HOURS_PER_COMPLETE_NAME_TITLE

    def fake_guarded(check, /, *args, **kwargs):
        if getattr(check, "__name__", "") == "check_complete_names":
            return [
                OpsFinding(
                    severity="info",
                    category="research",
                    title=RUNNER_HOURS_PER_COMPLETE_NAME_TITLE,
                    summary="7d in-scope ingest runner hours 400.0 (410.0 total).",
                    auto_fixable=False,
                )
            ]
        return []

    monkeypatch.setattr(ops_monitor, "_guarded_check", fake_guarded)
    status_path = tmp_path / "ops_status.json"
    tasks_path = tmp_path / "engineering_tasks.json"
    tasks_path.write_text(json.dumps({"tasks": []}), encoding="utf-8")
    latest = tmp_path / "latest.json"
    latest.write_text(json.dumps({"updated_at": datetime.now(UTC).isoformat()}), encoding="utf-8")
    health = tmp_path / "ingest_health_log.json"
    health.write_text(json.dumps({"entries": []}), encoding="utf-8")

    sync_report = type(
        "R",
        (),
        {"repairs": [], "should_redispatch": False, "dropped_open_task_ids": []},
    )()

    with (
        patch("value_investor.ops_monitor.recent_workflow_failures", return_value=[]),
        patch("value_investor.ops_monitor.check_engineering_sync", return_value=([], sync_report)),
        patch("value_investor.ops_monitor.run_engineering_sync", return_value=sync_report),
        patch(
            "value_investor.ops_monitor.evaluate_engineering_dispatch",
            return_value=type("D", (), {"should_dispatch": False})(),
        ),
    ):
        run_ops_monitor(
            latest_path=latest,
            health_log_path=health,
            tasks_path=tasks_path,
            status_path=status_path,
            apply_fixes=False,
            draft_tasks=False,
        )

    payload = json.loads(status_path.read_text(encoding="utf-8"))
    titles = [row["title"] for row in payload.get("findings") or []]
    assert RUNNER_HOURS_PER_COMPLETE_NAME_TITLE in titles


def test_euro_ingest_cron_primary_drift_when_sprint_wants_enabled_jobs(monkeypatch):
    monkeypatch.setattr(
        "value_investor.library_ingest_dispatch.load_euro_ingest_dispatch",
        lambda: {
            "mode": "sprint",
            "cron_morning": True,
            "cron_afternoon": True,
            "cron_midafternoon": True,
            "cron_evening": True,
        },
    )
    monkeypatch.setattr(
        "value_investor.cron_job_org_state.enabled_applied_map",
        lambda: {
            "euro-ingest-loop-morning": False,
            "euro-ingest-loop-afternoon": False,
        },
    )
    findings = check_euro_ingest_cron_primary_drift()
    assert len(findings) == 1
    assert findings[0].title == "Euro ingest cron-job.org primary drift"
    assert "euro-ingest-loop-morning" in findings[0].summary


def test_euro_ingest_cron_primary_drift_quiet_when_exhausted_synced(monkeypatch):
    monkeypatch.setattr(
        "value_investor.library_ingest_dispatch.load_euro_ingest_dispatch",
        lambda: {
            "mode": "exhausted",
            "cron_morning": False,
            "cron_afternoon": False,
            "cron_midafternoon": False,
            "cron_evening": False,
        },
    )
    monkeypatch.setattr(
        "value_investor.cron_job_org_state.enabled_applied_map",
        lambda: {
            "euro-ingest-loop-morning": False,
            "euro-ingest-loop-afternoon": False,
        },
    )
    assert check_euro_ingest_cron_primary_drift() == []
