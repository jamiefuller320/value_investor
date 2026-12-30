"""Ops-monitor warn when a scheduled run dies on a commit or push step."""

from __future__ import annotations

import inspect
import urllib.error
from datetime import UTC, datetime, timedelta

import pytest

from value_investor.ops_monitor import (
    PUSH_RACE_EXHAUSTION_TITLE,
    PUSH_RACE_TITLE,
    _is_commit_push_step,
    check_scheduled_push_race,
    check_scheduled_push_race_exhaustion,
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


def test_collect_ops_findings_calls_the_push_race_checks():
    source = inspect.getsource(collect_ops_findings)
    assert "check_scheduled_push_race" in source
    assert "check_scheduled_push_race_exhaustion" in source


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
                    "id": 1101,
                    "steps": [
                        {"name": "Run pytest", "conclusion": "success"},
                        {
                            "name": "Commit library ladder artifacts",
                            "conclusion": "failure",
                        },
                    ],
                }
            ]
        },
        12: {"jobs": [{"id": 1201, "steps": [{"name": "Run pytest", "conclusion": "failure"}]}]},
        13: {
            "jobs": [
                {
                    "id": 1301,
                    "steps": [{"name": "Sync main before commit", "conclusion": "failure"}],
                }
            ]
        },
        14: {
            "jobs": [
                {
                    "id": 1401,
                    "steps": [
                        {
                            "name": "Commit library ladder artifacts",
                            "conclusion": "failure",
                        }
                    ],
                }
            ]
        },
        15: {
            "jobs": [
                {
                    "id": 1501,
                    "steps": [
                        {
                            "name": "Commit and push hunter-fix",
                            "conclusion": "failure",
                        }
                    ],
                }
            ]
        },
    }

    def fake_get(path: str, *, token: str | None = None):
        assert token == "token"
        if "/actions/runs?" in path and "status=failure" in path:
            return {"workflow_runs": runs}
        if "/actions/workflows/" in path and "status=success" in path:
            return {"workflow_runs": []}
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
    assert "Unrecovered examples" in row.summary
    assert "Library Ladder #11" in row.summary
    assert "Main commits per UTC day" in row.summary
    assert " 40" in row.summary
    assert "Old ladder" not in row.summary
    assert "#12" not in row.summary
    assert "#13" not in row.summary


def test_ci_data_invariants_dec28_push_failure_recovered_after_later_success(monkeypatch):
    """Run 52336674630: scheduled push-step failure, success since → not counted (Dec 2026)."""
    failure_at = datetime(2026, 12, 28, 16, 26, 46, tzinfo=UTC)
    success_at = datetime(2026, 12, 30, 14, 10, 45, tzinfo=UTC)
    workflow_id = 991002
    runs = [
        {
            "id": 52336674630,
            "workflow_id": workflow_id,
            "path": ".github/workflows/ci-data-invariants.yml",
            "name": "CI committed data invariants",
            "display_title": "CI committed data invariants",
            "event": "schedule",
            "conclusion": "failure",
            "created_at": _stamp(failure_at),
        },
    ]
    jobs = {
        52336674630: {
            "jobs": [
                {
                    "id": 9001,
                    "steps": [
                        {"name": "Committed data invariant tests", "conclusion": "failure"},
                    ],
                }
            ]
        },
    }
    successes = {
        workflow_id: [
            {
                "id": 52766998023,
                "conclusion": "success",
                "created_at": _stamp(success_at),
            },
        ],
    }

    def fake_get(path: str, *, token: str | None = None):
        if "/actions/runs?" in path and "status=failure" in path:
            return {"workflow_runs": runs}
        if f"/actions/workflows/{workflow_id}/runs" in path and "status=success" in path:
            return {"workflow_runs": successes[workflow_id]}
        if "/jobs" in path:
            run_id = int(path.split("/runs/")[1].split("/")[0])
            return jobs[run_id]
        raise AssertionError(path)

    monkeypatch.setattr("value_investor.ops_monitor.github_api_get", fake_get)
    assert check_scheduled_push_race(repo="acme/value", token="token") == []
    assert check_scheduled_push_race_exhaustion(repo="acme/value", token="token") == []


def test_push_race_summary_lists_recovered_separately_from_unrecovered(monkeypatch):
    now = datetime.now(UTC)
    fresh = _stamp(now)
    workflow_open = 101
    workflow_recovered = 202
    runs = [
        {
            "id": 501,
            "workflow_id": workflow_open,
            "name": "Library Ladder",
            "event": "schedule",
            "conclusion": "failure",
            "created_at": fresh,
        },
        {
            "id": 52336674630,
            "workflow_id": workflow_recovered,
            "name": "CI committed data invariants",
            "event": "schedule",
            "conclusion": "failure",
            "created_at": _stamp(now - timedelta(days=2)),
        },
    ]
    jobs = {
        501: {
            "jobs": [
                {
                    "id": 5011,
                    "steps": [
                        {"name": "Commit library ladder artifacts", "conclusion": "failure"},
                    ],
                }
            ]
        },
        52336674630: {
            "jobs": [
                {
                    "id": 523366746301,
                    "steps": [
                        {"name": "Committed data invariant tests", "conclusion": "failure"},
                    ],
                }
            ]
        },
    }

    def fake_get(path: str, *, token: str | None = None):
        if "/actions/runs?" in path and "status=failure" in path:
            return {"workflow_runs": runs}
        if f"/actions/workflows/{workflow_open}/runs" in path:
            return {"workflow_runs": []}
        if f"/actions/workflows/{workflow_recovered}/runs" in path:
            return {
                "workflow_runs": [
                    {
                        "id": 999,
                        "conclusion": "success",
                        "created_at": fresh,
                    }
                ]
            }
        if "/jobs" in path:
            run_id = int(path.split("/runs/")[1].split("/")[0])
            return jobs[run_id]
        if path.startswith("/search/commits"):
            return {"total_count": 5}
        raise AssertionError(path)

    monkeypatch.setattr("value_investor.ops_monitor.github_api_get", fake_get)
    findings = check_scheduled_push_race(repo="acme/value", token="token")
    assert len(findings) == 1
    summary = findings[0].summary
    assert "1 scheduled run" in summary
    assert "1 older push-step failure" in summary
    assert "recovered after a later success" in summary
    assert "52336674630" in summary
    assert "Unrecovered examples" in summary
    assert "Library Ladder #501" in summary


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


def test_exhaustion_finding_when_job_log_shows_retry_cap(monkeypatch):
    now = _stamp(datetime.now(UTC))
    runs = [
        {
            "id": 21,
            "name": "Strategy book forward",
            "event": "schedule",
            "conclusion": "failure",
            "created_at": now,
        },
        {
            "id": 22,
            "name": "Library epoch-0 weekday marks",
            "event": "schedule",
            "conclusion": "failure",
            "created_at": now,
        },
    ]
    jobs = {
        21: {
            "jobs": [
                {
                    "id": 2101,
                    "steps": [
                        {
                            "name": "Commit strategy-book forward artifacts",
                            "conclusion": "failure",
                        }
                    ],
                }
            ]
        },
        22: {
            "jobs": [
                {
                    "id": 2201,
                    "steps": [
                        {"name": "Commit epoch-0 weekday artifacts", "conclusion": "failure"}
                    ],
                }
            ]
        },
    }
    logs = {
        2101: "##[error]Could not push Strategy book forward artifacts after 5 attempts\n",
        2201: "stash overlay still running\n",
    }

    def fake_get(path: str, *, token: str | None = None):
        if "/actions/runs?" in path and "status=failure" in path:
            return {"workflow_runs": runs}
        if "/actions/workflows/" in path and "status=success" in path:
            return {"workflow_runs": []}
        if "/jobs?" in path:
            run_id = int(path.split("/runs/")[1].split("/")[0])
            return jobs[run_id]
        if path.startswith("/search/commits"):
            return {"total_count": 12}
        raise AssertionError(path)

    def fake_log(job_id: int | str, *, repo: str, token: str, max_bytes: int = 512_000):
        return logs[int(job_id)]

    monkeypatch.setattr("value_investor.ops_monitor.github_api_get", fake_get)
    monkeypatch.setattr("value_investor.ops_monitor.github_actions_job_log_text", fake_log)
    findings = check_scheduled_push_race_exhaustion(repo="acme/value", token="token")
    assert len(findings) == 1
    row = findings[0]
    assert row.title == PUSH_RACE_EXHAUSTION_TITLE
    assert row.severity == "warn"
    assert row.category == "workflows"
    assert row.auto_fixable is False
    assert "1 scheduled run" in row.summary
    assert "Strategy book forward #21" in row.summary
    assert "#22" not in row.summary


def test_exhaustion_finding_omitted_without_retry_cap_line(monkeypatch):
    now = _stamp(datetime.now(UTC))

    def fake_get(path: str, *, token: str | None = None):
        if "/actions/runs?" in path and "status=failure" in path:
            return {
                "workflow_runs": [
                    {
                        "id": 31,
                        "name": "FTSE Ingest Loop",
                        "event": "schedule",
                        "conclusion": "failure",
                        "created_at": now,
                    }
                ]
            }
        if "/actions/workflows/" in path and "status=success" in path:
            return {"workflow_runs": []}
        if "/jobs?" in path:
            return {
                "jobs": [
                    {
                        "id": 3101,
                        "steps": [
                            {
                                "name": "Commit and push ingest loop artifacts",
                                "conclusion": "failure",
                            }
                        ],
                    }
                ]
            }
        raise AssertionError(path)

    def fake_log(job_id: int | str, *, repo: str, token: str, max_bytes: int = 512_000):
        return "git apply stash\nwarning: trailing whitespace\n"

    monkeypatch.setattr("value_investor.ops_monitor.github_api_get", fake_get)
    monkeypatch.setattr("value_investor.ops_monitor.github_actions_job_log_text", fake_log)
    assert check_scheduled_push_race_exhaustion(repo="acme/value", token="token") == []
