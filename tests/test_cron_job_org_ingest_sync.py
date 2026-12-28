"""Tests for quota-free ingest-side cron-job.org sync."""

from __future__ import annotations

import json

import pytest

from value_investor.cron_job_org_api import (
    CronApiCallCounter,
    CronJobRateLimitedError,
    sync_enabled_for_keys,
)
from value_investor.cron_job_org_state import merge_job_ids_from_cron_list, write_import_state


@pytest.fixture(autouse=True)
def _cron_import_state_tmp(tmp_path, monkeypatch):
    path = tmp_path / "cron_job_import_state.json"
    monkeypatch.setattr("value_investor.cron_job_org_state._STATE_PATH", path)


def test_sync_enabled_skips_get_when_all_keys_mapped(monkeypatch):
    keys = ["euro-ingest-loop-morning", "euro-ingest-loop-evening"]
    job_ids = {"euro-ingest-loop-morning": 1, "euro-ingest-loop-evening": 2}
    monkeypatch.setattr(
        "value_investor.cron_job_org_api.load_job_id_store",
        lambda: (job_ids, {}, True, frozenset()),
    )
    write_import_state(
        {
            "schema_version": 3,
            "enabled_applied": {keys[0]: True, keys[1]: True},
            "payload_sha256": {},
        }
    )

    def boom(*_a, **_k):
        raise AssertionError("GET /jobs must be skipped")

    monkeypatch.setattr("value_investor.cron_job_org_api.list_cron_jobs", boom)
    CronApiCallCounter.reset()
    out = sync_enabled_for_keys(
        [(keys[0], True), (keys[1], True)],
        api_key="k",
        jobs=None,
    )
    assert CronApiCallCounter.count == 0
    assert out["results"][0]["action"] == "unchanged"


def test_sync_enabled_returns_rate_limited_on_list_429(monkeypatch):
    monkeypatch.setattr(
        "value_investor.cron_job_org_api.load_job_id_store",
        lambda: ({}, {}, True, frozenset({"euro-ingest-loop-morning"})),
    )

    def boom_get(_k):
        raise CronJobRateLimitedError("GET", "/jobs")

    monkeypatch.setattr("value_investor.cron_job_org_api.list_cron_jobs", boom_get)
    write_import_state({"schema_version": 3, "enabled_applied": {}, "payload_sha256": {}})
    out = sync_enabled_for_keys([("euro-ingest-loop-morning", True)], api_key="k")
    assert out["rate_limited"] is True


def test_merge_job_ids_from_list_fills_pending(tmp_path, monkeypatch):
    job_ids_path = tmp_path / "cron_job_org_job_ids.json"
    job_ids_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "pending_keys": ["orchestrator-ladder-weekday", "ingest-loop-afternoon"],
                "job_ids": {"ingest-loop-morning": 8480669},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "value_investor.cron_job_org_state._JOB_IDS_PATH",
        job_ids_path,
    )
    monkeypatch.setattr(
        "value_investor.cron_job_org_state.cron_spec_title_to_key",
        lambda: {
            "FTSE orchestrator (weekday ladder)": "orchestrator-ladder-weekday",
            "FTSE ingest loop (weekday afternoon)": "ingest-loop-afternoon",
        },
    )
    added = merge_job_ids_from_cron_list(
        [
            {"title": "FTSE orchestrator (weekday ladder)", "jobId": 9001},
            {"title": "FTSE ingest loop (weekday afternoon)", "jobId": 9002},
            {"title": "Unknown cron", "jobId": 1},
        ]
    )
    assert added == ["orchestrator-ladder-weekday", "ingest-loop-afternoon"]
    data = json.loads(job_ids_path.read_text(encoding="utf-8"))
    assert data["job_ids"]["orchestrator-ladder-weekday"] == 9001
    assert data["pending_keys"] == []


def test_sync_enabled_returns_rate_limited_on_patch_429(monkeypatch):
    monkeypatch.setattr(
        "value_investor.cron_job_org_api.load_job_id_store",
        lambda: ({"euro-ingest-loop-morning": 1}, {}, True, frozenset()),
    )
    monkeypatch.setattr(
        "value_investor.cron_job_org_api.list_jobs_for_spec_keys",
        lambda _keys, _api: [{"title": "euro-ingest-loop-morning", "jobId": 1}],
    )
    write_import_state({"schema_version": 3, "enabled_applied": {}, "payload_sha256": {}})

    def boom(**_kwargs):
        raise CronJobRateLimitedError("PATCH", "/jobs/1")

    monkeypatch.setattr("value_investor.cron_job_org_api.patch_job_enabled", boom)
    out = sync_enabled_for_keys([("euro-ingest-loop-morning", False)], api_key="k")
    assert out["rate_limited"] is True
