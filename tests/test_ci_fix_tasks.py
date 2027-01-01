"""Tests for CI failure → engineering task drafting."""

from __future__ import annotations

import json
from pathlib import Path

from value_investor.ci_fix_tasks import (
    build_allowed_paths_for_docs_write_guard,
    build_allowed_paths_for_failures,
    draft_ci_fix_docs_write_guard_task,
    draft_ci_fix_task,
    parse_docs_write_guard_paths,
    parse_pytest_failures_from_log,
    task_allowed_paths_eligible_for_auto_merge,
    task_eligible_for_auto_merge,
)
from value_investor.engineering_tasks import BLOCKED_PATHS, EngineeringTask, load_engineering_tasks

SAMPLE_LOG = """
tests/test_ops_monitor.py:275: AssertionError
=========================== short test summary info ============================
FAILED tests/test_ops_monitor.py::test_run_ops_monitor_writes_status - json.decoder.JSONDecodeError
FAILED tests/test_data_library.py::test_cli_list_and_status - json.decoder.JSONDecodeError
8 failed, 519 passed in 71.88s
"""

GHA_SAMPLE_LOG = """
test (1)\tPytest (shard 1/4)\t2026-12-31T07:41:26.2990790Z =========================== short test summary info ============================
test (1)\tPytest (shard 1/4)\t2026-12-31T07:41:26.2991366Z FAILED tests/test_historical_screen_replay.py::test_midcap_sibling_status_findings_and_deletion - ValueError: too many values to unpack (expected 1)
test (1)\tPytest (shard 1/4)\t2026-12-31T07:41:26.2991917Z 1 failed, 1114 passed, 1 warning in 225.97s (0:03:45)
"""


def test_parse_pytest_failures_from_log_extracts_unique_tests():
    failures = parse_pytest_failures_from_log(SAMPLE_LOG)
    paths = {row["test_path"] for row in failures}
    assert "tests/test_ops_monitor.py" in paths
    assert "tests/test_data_library.py" in paths


def test_parse_pytest_failures_from_log_strips_github_actions_prefixes():
    failures = parse_pytest_failures_from_log(GHA_SAMPLE_LOG)
    assert len(failures) == 1
    assert failures[0]["test_path"] == "tests/test_historical_screen_replay.py"
    assert failures[0]["test_name"] == "test_midcap_sibling_status_findings_and_deletion"


def test_build_allowed_paths_for_failures_includes_tests_and_sources():
    failures = parse_pytest_failures_from_log(SAMPLE_LOG)
    paths = build_allowed_paths_for_failures(failures)
    assert "tests/test_ops_monitor.py" in paths
    assert "src/value_investor/ops_monitor.py" in paths
    assert "tests/conftest.py" in paths
    assert ".github/workflows/ci.yml" in paths


def test_task_allowed_paths_eligible_for_auto_merge_rejects_blocked_paths():
    assert not task_allowed_paths_eligible_for_auto_merge(["docs/data/library/policy.json"])
    assert task_allowed_paths_eligible_for_auto_merge(
        ["tests/test_ops_monitor.py", "src/value_investor/ops_monitor.py"]
    )


def test_draft_ci_fix_task_appends_open_task(tmp_path: Path):
    tasks_path = tmp_path / "engineering_tasks.json"
    tasks_path.write_text(json.dumps({"tasks": []}), encoding="utf-8")
    failures = parse_pytest_failures_from_log(SAMPLE_LOG)
    drafted = draft_ci_fix_task(failures, run_id=123, tasks_path=tasks_path)
    assert drafted
    payload = load_engineering_tasks(tasks_path)
    task = payload["tasks"][0]
    assert task["area"] == "ci"
    assert task["source"] == "ci_failure"
    assert task["auto_merge"] is True
    assert task["priority_score"] == 95.0


def _docs_write_guard_fixture_log() -> Path:
    return Path(__file__).resolve().parent / "fixtures/ci_logs/docs-write-guard-53162160905.log"


def test_parse_docs_write_guard_paths_from_run_53162160905_fixture():
    log_text = _docs_write_guard_fixture_log().read_text(encoding="utf-8")
    paths = parse_docs_write_guard_paths(log_text)
    assert paths == ["docs/data/ingest_backlog.json"]


def test_build_allowed_paths_for_docs_write_guard_includes_ingest_tests():
    log_text = _docs_write_guard_fixture_log().read_text(encoding="utf-8")
    doc_paths = parse_docs_write_guard_paths(log_text)
    allowed = build_allowed_paths_for_docs_write_guard(doc_paths, log_text=log_text)
    assert "docs/data/ingest_backlog.json" in allowed
    assert "tests/conftest.py" in allowed
    assert "tests/test_ingest_loop.py" in allowed
    assert "tests/test_ingest_improvement.py" in allowed
    assert "src/value_investor/research/ingest_improvement.py" in allowed


def test_draft_ci_fix_docs_write_guard_task_appends_open_task(tmp_path: Path):
    tasks_path = tmp_path / "engineering_tasks.json"
    tasks_path.write_text(json.dumps({"tasks": []}), encoding="utf-8")
    log_text = _docs_write_guard_fixture_log().read_text(encoding="utf-8")
    doc_paths = parse_docs_write_guard_paths(log_text)
    drafted = draft_ci_fix_docs_write_guard_task(
        doc_paths,
        log_text=log_text,
        run_id=53162160905,
        tasks_path=tasks_path,
    )
    assert drafted
    payload = load_engineering_tasks(tasks_path)
    task = payload["tasks"][0]
    assert task["source"] == "ci_failure"
    assert task["evidence"]["failure_kind"] == "docs_write_guard"
    assert task["evidence"]["doc_paths"] == doc_paths
    assert "ingest_backlog.json" in task["title"]


def test_task_eligible_for_auto_merge_requires_flag_and_scope():
    task = EngineeringTask(
        id="eng-20260802-01",
        area="ci",
        title="CI fix",
        summary="x",
        priority="high",
        priority_score=95.0,
        source="ci_failure",
        allowed_paths=["tests/test_ops_monitor.py", "src/value_investor/ops_monitor.py"],
        blocked_paths=list(BLOCKED_PATHS),
        auto_merge=True,
    )
    assert task_eligible_for_auto_merge(task)
    task.auto_merge = False
    assert not task_eligible_for_auto_merge(task)
