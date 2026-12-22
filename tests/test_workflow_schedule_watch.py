"""Every scheduled workflow is watched for freshness, from its own cron lines."""

from __future__ import annotations

import importlib.util
import sys
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from value_investor import workflow_schedule_watch as watch
from value_investor.ops_monitor import (
    MONITORED_WORKFLOWS,
    STOPPED_RUN_CONCLUSIONS,
    check_workflow_freshness,
    recent_workflow_failures,
)


def _at(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


def _cron_specs():
    spec = importlib.util.spec_from_file_location("import_cron_jobs", "scripts/import_cron_jobs.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["import_cron_jobs"] = module
    spec.loader.exec_module(module)
    return module._job_specs()


def test_cron_fires_use_cron_weekdays_and_the_posix_day_or_rule() -> None:
    weekday = watch.cron_fires("45 17 * * 1-5", _at("2026-12-11T00:00"), _at("2026-12-14T23:59"))
    assert weekday == [_at("2026-12-11T17:45"), _at("2026-12-14T17:45")]
    sunday = watch.cron_fires("45 10 * * 0", _at("2026-12-01T00:00"), _at("2026-12-13T23:59"))
    assert sunday == [_at("2026-12-06T10:45"), _at("2026-12-13T10:45")]
    both = watch.cron_fires("0 11 1-7 * 0", _at("2026-12-05T00:00"), _at("2026-12-13T23:59"))
    assert both == [
        _at("2026-12-05T11:00"),
        _at("2026-12-06T11:00"),
        _at("2026-12-07T11:00"),
        _at("2026-12-13T11:00"),
    ]
    lists = watch.cron_fires("40 4,5 * * *", _at("2026-12-12T00:00"), _at("2026-12-12T23:59"))
    assert lists == [_at("2026-12-12T04:40"), _at("2026-12-12T05:40")]


def test_missing_archive_primary_on_dec_9_would_have_been_overdue() -> None:
    """The 22:00 cron-job.org job was never created; the GitHub fallback ran 12h late."""
    crons = ("0 22 * * *",)
    last_success = _at("2026-12-09T06:33:41")
    overdue, due = watch.is_overdue(crons, last_success, _at("2026-12-10T02:30"))
    assert overdue is True
    assert due == _at("2026-12-09T22:00")
    on_time, _ = watch.is_overdue(crons, _at("2026-12-11T22:01:10"), _at("2026-12-12T02:30"))
    assert on_time is False


def test_inside_the_grace_the_slot_is_not_yet_due() -> None:
    crons = ("30 21 * * 1-5",)
    overdue, due = watch.is_overdue(crons, _at("2026-12-10T21:30:49"), _at("2026-12-11T23:00"))
    assert overdue is False
    assert due == _at("2026-12-10T21:30")


def test_a_dispatch_shortly_before_the_slot_covers_it() -> None:
    overdue, _ = watch.is_overdue(("0 22 * * *",), _at("2026-12-11T21:40"), _at("2026-12-12T07:45"))
    assert overdue is False


def test_every_scheduled_workflow_is_watched() -> None:
    scheduled = {row.workflow: row for row in watch.scheduled_workflows()}
    assert "strategy-book-forward.yml" in scheduled
    assert "universe-filing-archive-pack.yml" in scheduled
    for row in scheduled.values():
        assert row.name and row.name != row.workflow, row.workflow
        for cron in row.crons:
            watch.cron_fires(cron, _at("2026-12-01T00:00"), _at("2026-12-08T00:00"))
    for workflow, reason in watch.EXEMPT.items():
        assert workflow in scheduled and reason


def test_every_cron_job_org_workflow_has_a_watch() -> None:
    """A primary-only trigger would otherwise stop with nothing noticing."""
    scheduled = {row.workflow for row in watch.scheduled_workflows()}
    monitored = {str(spec["workflow"]) for spec in MONITORED_WORKFLOWS}
    for spec in _cron_specs():
        assert spec.workflow in scheduled | monitored, spec.key


def _run(conclusion: str, created_at: str, run_id: int) -> dict:
    return {"id": run_id, "conclusion": conclusion, "created_at": created_at}


def test_cancelled_and_timed_out_runs_count_only_when_asked() -> None:
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    runs = {
        "workflow_runs": [
            _run("cancelled", now, 1),
            _run("timed_out", now, 2),
            _run("success", now, 3),
            _run("failure", now, 4),
        ]
    }
    with patch("value_investor.ops_monitor.github_api_get", return_value=runs) as api:
        stopped = recent_workflow_failures(
            "x.yml", repo="o/r", token="t", conclusions=STOPPED_RUN_CONCLUSIONS
        )
        assert "status=completed" in api.call_args.args[0]
    assert [row["id"] for row in stopped] == [2, 4]
    with patch("value_investor.ops_monitor.github_api_get", return_value=runs):
        stopped_ids = {
            row["id"]
            for row in recent_workflow_failures(
                "x.yml", repo="o/r", token="t", conclusions=STOPPED_RUN_CONCLUSIONS
            )
        }
    assert 1 not in stopped_ids  # cancelled excluded from workflow_checks counts
    with patch("value_investor.ops_monitor.github_api_get", return_value=runs) as api:
        default = recent_workflow_failures("x.yml", repo="o/r", token="t")
        assert "status=failure" in api.call_args.args[0]
    assert [row["id"] for row in default] == [4]


def _workflows_dir(tmp_path: Path) -> Path:
    root = tmp_path / "workflows"
    root.mkdir()
    (root / "nightly-pack.yml").write_text(
        'name: Nightly pack\non:\n  schedule:\n    - cron: "0 22 * * *"\n',
        encoding="utf-8",
    )
    (root / "manual.yml").write_text("name: Manual\non:\n  workflow_dispatch:\n")
    (root / "ops-monitor.yml").write_text(
        'name: FTSE Ops Monitor\non:\n  schedule:\n    - cron: "45 7 * * *"\n'
    )
    return root


def _freshness(tmp_path: Path, *, last_success: str, stopped: list[dict], active: list[dict]):
    def latest(workflow, **_kwargs):
        return {"id": 9, "created_at": last_success}

    def failures(workflow, **kwargs):
        assert kwargs.get("conclusions") == STOPPED_RUN_CONCLUSIONS
        raw = stopped if workflow == "nightly-pack.yml" else []
        return [
            row
            for row in raw
            if str(row.get("conclusion") or "") in STOPPED_RUN_CONCLUSIONS
        ]

    with (
        patch("value_investor.ops_monitor.MONITORED_WORKFLOWS", ()),
        patch("value_investor.ops_monitor.latest_workflow_run", side_effect=latest),
        patch("value_investor.ops_monitor.recent_workflow_failures", side_effect=failures),
        patch("value_investor.ops_monitor.active_workflow_runs", return_value=active),
        patch("value_investor.ops_monitor.recovery_bundle_in_flight", return_value=(False, [])),
    ):
        return check_workflow_freshness(
            repo="o/r",
            token="t",
            now=_at("2026-12-10T07:45"),
            workflows_dir=_workflows_dir(tmp_path),
        )


def test_unlisted_scheduled_workflow_raises_overdue_and_cancelled(tmp_path: Path) -> None:
    stopped = [_run("cancelled", "2026-12-09T22:00:10Z", 7)]
    findings, checks = _freshness(
        tmp_path, last_success="2026-12-09T06:33:41Z", stopped=stopped, active=[]
    )
    by_title = {row.title: row for row in findings}
    overdue = by_title["Workflow overdue: Nightly pack"]
    assert overdue.severity == "warn"
    assert "2026-12-09 22:00 UTC" in overdue.summary
    assert "cron-job.org" in overdue.summary
    assert "Recent workflow failure: Nightly pack" not in by_title
    rows = {row["workflow"]: row for row in checks}
    assert set(rows) == {"nightly-pack.yml", "ops-monitor.yml"}
    assert rows["nightly-pack.yml"]["source"] == "schedule"
    assert rows["nightly-pack.yml"]["stale"] is True
    assert rows["nightly-pack.yml"]["recent_failures_24h"] == 0


def test_stopped_run_conclusions_exclude_cancelled() -> None:
    assert "cancelled" not in STOPPED_RUN_CONCLUSIONS
    assert "failure" in STOPPED_RUN_CONCLUSIONS


def test_cancelled_slot_with_no_later_success_still_overdue(tmp_path: Path) -> None:
    """Cancelled is not a failure count; last_success age still marks the schedule stale."""
    last_success_before_cancel = "2026-12-09T06:33:41Z"
    cancelled_at_slot = "2026-12-09T22:00:10Z"
    stopped = [_run("cancelled", cancelled_at_slot, 7)]
    findings, checks = _freshness(
        tmp_path,
        last_success=last_success_before_cancel,
        stopped=stopped,
        active=[],
    )
    # now is 2026-12-10T07:45 — past the 22:00 slot with no success since cancel
    assert not any(row.title.startswith("Recent workflow failure:") for row in findings)
    by_title = {row.title: row for row in findings}
    assert "Workflow overdue: Nightly pack" in by_title
    row = next(r for r in checks if r["workflow"] == "nightly-pack.yml")
    assert row["stale"] is True
    assert row["recent_failures_24h"] == 0
    assert row["last_success_at"] == _at(
        last_success_before_cancel.replace("Z", "")
    ).isoformat()
    assert _at(cancelled_at_slot) > _at(last_success_before_cancel.replace("Z", ""))


def test_in_flight_run_suppresses_the_derived_overdue(tmp_path: Path) -> None:
    findings, _ = _freshness(
        tmp_path,
        last_success="2026-12-09T06:33:41Z",
        stopped=[],
        active=[{"id": 11}],
    )
    assert not any(row.title.startswith("Workflow overdue:") for row in findings)


def test_fresh_run_raises_nothing(tmp_path: Path) -> None:
    findings, _ = _freshness(tmp_path, last_success="2026-12-09T22:01:00Z", stopped=[], active=[])
    assert findings == []
