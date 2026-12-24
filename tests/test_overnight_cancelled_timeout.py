"""Tests for cancelled-run job timeout detection (jobs API only)."""

from __future__ import annotations

import json
from pathlib import Path

from value_investor.overnight_cancelled_timeout import (
    MAX_CANCELLED_JOBS_API_LOOKUPS,
    infer_cancelled_job_timeout,
    jobs_fixture_from_json,
    load_workflow_job_timeouts_minutes,
    parse_workflow_job_timeouts_minutes,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"
RUN_51524570651 = FIXTURES / "gha_jobs_run_51524570651.json"


def test_parse_library_cold_dual_write_job_timeout_minutes():
    wf = Path(".github/workflows/library-cold-dual-write.yml").read_text(encoding="utf-8")
    caps = parse_workflow_job_timeouts_minutes(wf)
    assert caps["sync"] == 120


def test_infer_timeout_from_run_51524570651_fixture():
    jobs = jobs_fixture_from_json(RUN_51524570651)
    hit = infer_cancelled_job_timeout(
        workflow_file="library-cold-dual-write.yml",
        jobs=jobs,
        job_timeouts_minutes={"sync": 120},
    )
    assert hit is not None
    assert hit["kind"] == "job_timeout"
    assert hit["job_name"] == "sync"
    assert hit["timeout_minutes"] == 120
    assert hit["duration_seconds"] >= 120 * 60 - 180
    assert "Dual-write" in hit["step_name"]
    assert "library-cold-dual-write.yml" in hit["summary"]


def test_short_cancelled_run_not_treated_as_timeout():
    jobs = [
        {
            "name": "sync",
            "conclusion": "cancelled",
            "started_at": "2026-12-24T10:00:00Z",
            "completed_at": "2026-12-24T10:02:00Z",
            "steps": [
                {"name": "Set up job", "status": "completed", "conclusion": "success"},
                {"name": "Build", "status": "completed", "conclusion": "cancelled"},
            ],
        }
    ]
    assert (
        infer_cancelled_job_timeout(
            workflow_file="library-cold-dual-write.yml",
            jobs=jobs,
            job_timeouts_minutes={"sync": 120},
        )
        is None
    )


def test_annotation_phrase_triggers_timeout_without_long_duration():
    jobs = [
        {
            "name": "build",
            "conclusion": "cancelled",
            "started_at": "2026-12-24T10:00:00Z",
            "completed_at": "2026-12-24T10:05:00Z",
            "headline": "The job exceeded the maximum execution time",
            "steps": [
                {"name": "Run", "status": "completed", "conclusion": "success"},
            ],
        }
    ]
    hit = infer_cancelled_job_timeout(
        workflow_file="noop.yml",
        jobs=jobs,
        job_timeouts_minutes={"build": 120},
    )
    assert hit is not None
    assert hit["kind"] == "job_timeout"


def test_load_workflow_job_timeouts_from_repo_path():
    caps = load_workflow_job_timeouts_minutes("library-cold-dual-write.yml")
    assert caps.get("sync") == 120


def test_jobs_fixture_from_json_list_or_object():
    raw = json.loads(RUN_51524570651.read_text(encoding="utf-8"))
    assert len(jobs_fixture_from_json(RUN_51524570651)) == len(raw.get("jobs") or [])


def test_max_cancelled_jobs_api_lookups_is_small():
    assert MAX_CANCELLED_JOBS_API_LOOKUPS <= 10
