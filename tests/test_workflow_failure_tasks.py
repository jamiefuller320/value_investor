"""Tests for workflow failure signature matching and task drafting."""

from __future__ import annotations

import json
from pathlib import Path

from value_investor.engineering_tasks import load_engineering_tasks
from value_investor.workflow_failure_tasks import (
    classify_workflow_failure,
    draft_workflow_failure_task,
    match_workflow_failure_signature,
)

INGEST_LOG = """
ftse-ingest-loop run failed
curl_cffi.requests.exceptions.HTTPError: Failed to perform
"""

TIMEOUT_LOG = """
##[error]The action 'Run weekday ingest loop' has timed out after 90 minutes.
"""


def test_match_ingest_loop_signature():
    spec = match_workflow_failure_signature("ingest-loop.yml", INGEST_LOG)
    assert spec is not None
    assert spec["area"] == "ingest"
    assert "HTTP" in spec["title"] or "curl" in spec["title"].lower()
    assert not spec.get("skip_draft")


PUSH_RACE_LOG = """
 ! [rejected]            HEAD -> main (fetch first)
error: failed to push some refs
Failed to push ingest artifacts after 4 attempts
##[error]Process completed with exit code 1.
"""


def test_match_ingest_loop_main_push_race_skips_draft():
    spec = match_workflow_failure_signature("ingest-loop.yml", PUSH_RACE_LOG)
    assert spec is not None
    assert spec.get("skip_draft") is True
    classified = classify_workflow_failure("ingest-loop.yml", PUSH_RACE_LOG)
    assert classified["action"] == "ignore"
    assert classified["kind"] == "skip_draft"
    assert "unmatched" not in str(classified["kind"])


def test_match_ingest_loop_timeout_skips_draft():
    spec = match_workflow_failure_signature("ingest-loop.yml", TIMEOUT_LOG)
    assert spec is not None
    assert spec.get("skip_draft") is True
    assert (
        draft_workflow_failure_task(
            workflow_file="ingest-loop.yml",
            log_text=TIMEOUT_LOG,
            run_id=1,
            tasks_path=Path("/tmp/should_not_write_workflow_failure.json"),
        )
        == []
    )


def test_match_library_grow_json_error():
    log = "json.decoder.JSONDecodeError: Expecting ':' delimiter while reading last_ladder.json"
    spec = match_workflow_failure_signature("library-grow.yml", log)
    assert spec is not None
    assert "library-grow.yml" in spec["allowed_paths"][0]


def test_no_match_returns_none():
    assert match_workflow_failure_signature("ingest-loop.yml", "everything ok") is None


def test_classify_hard_failure_empty_log_escalates_to_hub():
    classified = classify_workflow_failure(
        "engineering-queue.yml",
        "",
        run_conclusion="failure",
    )
    assert classified["action"] == "hub"
    assert classified["kind"] == "log_unavailable"
    assert "not a flake" in classified["proposed_solution"]


def test_classify_cancelled_empty_log_explicit_ignore():
    classified = classify_workflow_failure(
        "ci.yml",
        "",
        run_conclusion="cancelled",
    )
    assert classified["action"] == "ignore"
    assert classified["kind"] == "cancelled"
    assert "skips log fetch" in classified["proposed_solution"]


def test_draft_workflow_failure_task_appends_open_task(tmp_path: Path):
    tasks_path = tmp_path / "engineering_tasks.json"
    tasks_path.write_text(json.dumps({"tasks": []}), encoding="utf-8")
    drafted = draft_workflow_failure_task(
        workflow_file="ingest-loop.yml",
        log_text=INGEST_LOG,
        run_id=99,
        tasks_path=tasks_path,
    )
    assert drafted
    payload = load_engineering_tasks(tasks_path)
    task = payload["tasks"][0]
    assert task["source"] == "workflow_failure"
    assert task["evidence"]["workflow"] == "ingest-loop.yml"


def test_match_library_model_review_signature():
    log = "agent_model_policy.review_model failed: CURSOR_API_KEY missing"
    spec = match_workflow_failure_signature("library-model-review.yml", log)
    assert spec is not None
    assert "library-model-review.yml" in spec["allowed_paths"][0]


def test_generic_fallback_matches_data_backup_failure():
    log = "##[error]Process completed with exit code 1."
    spec = match_workflow_failure_signature("data-backup.yml", log)
    assert spec is not None
    assert spec["title"] == "Workflow fix: data backup failure"


def test_generic_fallback_matches_euro_ingest_attribute_error():
    log = """
AttributeError: 'float' object has no attribute 'lower'
##[error]Process completed with exit code 1.
"""
    spec = match_workflow_failure_signature("euro-ingest-loop.yml", log)
    assert spec is not None
    assert spec["area"] == "scoring"
    assert ".github/workflows/euro-ingest-loop.yml" in spec["allowed_paths"]
    assert any("uk_heavyside" in p or p.endswith("scoring/") for p in spec["allowed_paths"])


def test_generic_fallback_matches_library_ingest_sprint_failure():
    log = "Traceback (most recent call last):\n##[error]Process completed with exit code 1."
    for workflow in (
        "library-ingest-sprint.yml",
        "library-ingest-sprint-2.yml",
        "library-ingest-maintenance.yml",
    ):
        spec = match_workflow_failure_signature(workflow, log)
        assert spec is not None, workflow
        assert spec["area"] == "scoring"


def test_match_dispatch_403_signature():
    log = (
        "could not create workflow dispatch event: HTTP 403: Resource not accessible by integration"
    )
    spec = match_workflow_failure_signature("analysis-review.yml", log)
    assert spec is not None
    assert spec.get("kind") == "dispatch_403"
    assert ".github/workflows/analysis-review.yml" in spec["allowed_paths"]
    assert spec["title"].startswith("Workflow fix: GITHUB_TOKEN needs actions")


def test_generic_fallback_ignored_for_unlisted_workflow():
    log = "##[error]Process completed with exit code 1."
    assert match_workflow_failure_signature("pages.yml", log) is None


def test_generic_fallback_requires_failure_markers():
    log = "workflow finished normally with no issues"
    assert match_workflow_failure_signature("paper-auto.yml", log) is None
    assert match_workflow_failure_signature("euro-ingest-loop.yml", log) is None
