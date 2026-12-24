"""Tests for cancelled-run job timeout detection (jobs API only)."""

from __future__ import annotations

import builtins
import json
import sys
from pathlib import Path

from value_investor.overnight_cancelled_timeout import (
    MAX_CANCELLED_JOBS_API_LOOKUPS,
    infer_cancelled_job_timeout,
    jobs_fixture_from_json,
    load_workflow_job_timeouts_minutes,
    parse_workflow_job_timeouts_minutes,
    resolve_job_timeout_minutes,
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


def test_named_job_display_name_maps_to_timeout():
    workflow = """
name: Sample
on: workflow_dispatch
jobs:
  sync:
    name: Library cold dual-write
    timeout-minutes: 45
    runs-on: ubuntu-latest
    steps:
      - run: echo ok
"""
    lookup = parse_workflow_job_timeouts_minutes(workflow)
    assert resolve_job_timeout_minutes("Library cold dual-write", lookup) == 45
    assert resolve_job_timeout_minutes("sync", lookup) == 45


def test_matrix_job_display_name_resolves_yaml_job_id_timeout():
    workflow = """
name: CI
on: push
jobs:
  test:
    timeout-minutes: 40
    runs-on: ubuntu-latest
    strategy:
      matrix:
        shard: [0, 1, 2, 3]
    steps:
      - run: echo shard
"""
    lookup = parse_workflow_job_timeouts_minutes(workflow)
    assert resolve_job_timeout_minutes("test (0)", lookup) == 40
    assert resolve_job_timeout_minutes("test (3)", lookup) == 40


def test_templated_display_name_registers_static_prefix():
    workflow = """
name: CI
on: push
jobs:
  test:
    name: Pytest (shard ${{ matrix.shard }}/4)
    timeout-minutes: 40
    runs-on: ubuntu-latest
    strategy:
      matrix:
        shard: [0, 1]
    steps:
      - run: echo ok
"""
    lookup = parse_workflow_job_timeouts_minutes(workflow)
    assert resolve_job_timeout_minutes("Pytest (shard 0/4)", lookup) == 40
    assert resolve_job_timeout_minutes("Pytest (shard 1/4)", lookup) == 40


def test_parse_workflow_timeouts_without_pyyaml_falls_back_to_job_ids(monkeypatch):
    workflow = """
name: Sample
on: workflow_dispatch
jobs:
  sync:
    name: Library cold dual-write
    timeout-minutes: 45
    runs-on: ubuntu-latest
    steps:
      - run: echo ok
"""
    monkeypatch.delitem(sys.modules, "yaml", raising=False)
    real_import = builtins.__import__

    def _block_yaml_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "yaml":
            raise ImportError("simulated missing PyYAML")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", _block_yaml_import)
    lookup = parse_workflow_job_timeouts_minutes(workflow)
    assert lookup["sync"] == 45
    assert "Library cold dual-write" not in lookup
    assert resolve_job_timeout_minutes("sync", lookup) == 45
    assert resolve_job_timeout_minutes("Library cold dual-write", lookup) == 360


def test_matrix_timeout_cancel_at_cap_with_display_name():
    workflow = """
name: CI
on: push
jobs:
  test:
    timeout-minutes: 40
    runs-on: ubuntu-latest
    strategy:
      matrix:
        shard: [0]
    steps:
      - run: echo ok
"""
    lookup = parse_workflow_job_timeouts_minutes(workflow)
    jobs = [
        {
            "name": "test (0)",
            "conclusion": "cancelled",
            "started_at": "2026-12-24T10:00:00Z",
            "completed_at": "2026-12-24T10:39:30Z",
            "steps": [
                {"name": "Run pytest", "status": "completed", "conclusion": "cancelled"},
            ],
        }
    ]
    hit = infer_cancelled_job_timeout(
        workflow_file="ci.yml",
        jobs=jobs,
        job_timeouts_minutes=lookup,
    )
    assert hit is not None
    assert hit["timeout_minutes"] == 40
