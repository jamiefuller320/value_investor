"""Ops-monitor warn when a scheduled run dies on a commit or push step."""

from __future__ import annotations

import inspect
import urllib.error
from datetime import UTC, datetime, timedelta

import pytest

from value_investor.ops_monitor import (
    PUSH_RACE_TITLE,
    _is_commit_push_step,
    check_scheduled_push_race,
    collect_ops_findings,
)


def test_commit_push_step_names():
    assert _is_commit_push_step("Commit library ladder artifacts")
    assert _is_commit_push_step("Commit and push ingest loop artifacts")
    assert _is_commit_push_step("Commit and push hunter-fix")
    assert _is_commit_push_step("Push resolved branch")
    assert not _is_commit_push_step("Run pytest")
    assert not _is_commit_push_step("Sync main before commit")
    assert not _is_commit_push_step("Skip if CI bot already attempted on latest commit")
    assert not _is_commit_push_step("Always run on PR / push / forced dispatch")
    assert not _is_commit_push_step("Check committed dashboard")
    assert not _is_commit_push_step("Restore committed artifacts")


def test_no_token_returns_no_finding(monkeypatch):
    monkeypatch.setattr(
        "value_investor.ops_monitor._github_token",
        lambda: None,
    )
    monkeypatch.setattr(
        "value_investor.ops_monitor._github_repo",
        lambda: None,
    )
    assert check_scheduled_push_race() == []


def test_collect_ops_findings_calls_the_push_race_check():
    assert "check_scheduled_push_race" in inspect.getsource(collect_ops_findings)


def _stamp(when: datetime) -> str:
    return when.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_a_failed_commit_step_is_a_warn_and_other_failures_are_not(monkeypatch):
    now = datetime.now(UTC)
    fresh = _stamp(now)
    old = _stamp(now - timedelta(days=8))
    runs = [
        {
            "id": 11,
            "name": "Library Ladder",
            "event": "schedule",
            "conclusion": "failure",
            "created_at": fresh,
        },
        {
            "id": 12,
            "name": "CI",
            "event": "schedule",
            "conclusion": "failure",
            "created_at": fresh,
        },
        {
            "id": 13,
            "name": "Library Ingest",
            "event": "schedule",
            "conclusion": "failure",
            "created_at": fresh,
        },
        {
            "id": 14,
            "name": "Old ladder",
            "event": "schedule",
            "conclusion": "failure",
            "created_at": old,
        },
        {
            "id": 15,
            "name": "Manual",
            "event": "workflow_dispatch",
            "conclusion": "failure",
            "created_at": fresh,
        },
    ]
    jobs = {
        11: {
            "jobs": [
                {
                    "steps": [
                        {"name": "Run pytest", "conclusion": "success"},
                        {
                            "name": "Commit library ladder artifacts",
                            "conclusion": "failure",
                        },
                    ]
                }
            ]
        },
        12: {"jobs": [{"steps": [{"name": "Run pytest", "conclusion": "failure"}]}]},
        13: {"jobs": [{"steps": [{"name": "Sync main before commit", "conclusion": "failure"}]}]},
        14: {
            "jobs": [
                {
                    "steps": [
                        {
                            "name": "Commit library ladder artifacts",
                            "conclusion": "failure",
                        }
                    ]
                }
            ]
        },
        15: {
            "jobs": [
                {
                    "steps": [
                        {
                            "name": "Commit and push hunter-fix",
                            "conclusion": "failure",
                        }
                    ]
                }
            ]
        },
    }

    def fake_get(path: str, *, token: str | None = None):
        assert token == "token"
        if "/actions/runs?" in path:
            return {"workflow_runs": runs}
        if "/jobs" in path:
            run_id = int(path.split("/runs/")[1].split("/")[0])
            return jobs[run_id]
        if path.startswith("/search/commits"):
            return {"total_count": 40}
        raise AssertionError(path)

    monkeypatch.setattr("value_investor.ops_monitor.github_api_get", fake_get)
    findings = check_scheduled_push_race(repo="acme/value", token="token")
    assert len(findings) == 1
    row = findings[0]
    assert row.title == PUSH_RACE_TITLE
    assert row.severity == "warn"
    assert row.category == "workflows"
    assert row.auto_fixable is False
    assert "1 scheduled run" in row.summary
    assert "Library Ladder #11" in row.summary
    assert "Main commits per UTC day" in row.summary
    assert " 40" in row.summary
    assert "Old ladder" not in row.summary
    assert "#12" not in row.summary
    assert "#13" not in row.summary


def test_zero_lost_runs_emit_nothing(monkeypatch):
    def fake_get(path: str, *, token: str | None = None):
        if "/actions/runs?" in path:
            return {"workflow_runs": []}
        raise AssertionError(path)

    monkeypatch.setattr("value_investor.ops_monitor.github_api_get", fake_get)
    assert check_scheduled_push_race(repo="acme/value", token="token") == []


def test_a_job_list_failure_is_not_swallowed(monkeypatch):
    now = _stamp(datetime.now(UTC))

    def fake_get(path: str, *, token: str | None = None):
        if "/actions/runs?" in path:
            return {
                "workflow_runs": [
                    {
                        "id": 9,
                        "name": "Library Ladder",
                        "event": "schedule",
                        "conclusion": "failure",
                        "created_at": now,
                    }
                ]
            }
        if "/jobs" in path:
            raise urllib.error.URLError("down")
        raise AssertionError(path)

    monkeypatch.setattr("value_investor.ops_monitor.github_api_get", fake_get)
    with pytest.raises(urllib.error.URLError):
        check_scheduled_push_race(repo="acme/value", token="token")
