"""Tests for overnight GHA snapshot classifier and morning digest (observe-only)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from value_investor.ops_monitor import PUSH_RACE_TITLE, OpsFinding
from value_investor.overnight_auto_review import (
    FINDING_TITLE,
    MODE_T0_ENABLED,
    apply_t0_rectification,
    build_morning_digest,
    classify_run_row,
    overnight_finding_from_digest,
    overnight_window_start,
    run_overnight_auto_review,
)


def test_overnight_window_start_before_evening_same_day():
    tz = ZoneInfo("Europe/London")
    # 2026-12-23 10:00 London → window start previous day 18:00
    now = datetime(2026, 12, 23, 10, 0, tzinfo=tz).astimezone(UTC)
    start = overnight_window_start(now, timezone="Europe/London")
    start_local = start.astimezone(tz)
    assert start_local.date().isoformat() == "2026-12-22"
    assert start_local.hour == 18


def test_classify_push_race_suggests_t0():
    run = {
        "id": 1,
        "path": ".github/workflows/ingest-loop.yml",
        "name": "FTSE Ingest Loop",
        "event": "schedule",
        "conclusion": "failure",
    }
    log = "Failed to push ingest artifacts after 4 attempts while main moved fetch first"
    row = classify_run_row(run, log_text=log)
    assert row["suggested_tier"] == "T0"
    assert "playbook:rerun_transient" in row["suggested_action"]


def test_classify_unmatched_meta_hub_tier():
    run = {
        "id": 2,
        "path": ".github/workflows/engineering-queue.yml",
        "name": "FTSE Engineering Queue",
        "event": "schedule",
        "conclusion": "failure",
    }
    log = "AttributeError: 'IngestImprovementTarget' object has no attribute 'reason'"
    row = classify_run_row(run, log_text=log)
    assert row["lane"] == "meta"
    assert row["suggested_tier"] in {"T1", "T3"}


def test_morning_digest_and_finding(tmp_path: Path):
    snapshot = {
        "generated_at": "2026-12-23T02:45:00Z",
        "local_date": "2026-12-23",
        "timezone": "Europe/London",
        "window_start_utc": "2026-12-22T18:00:00Z",
        "summary": {
            "runs_in_window": 30,
            "scheduled_runs": 28,
            "failure_runs": 1,
            "failures_by_lane": {"meta": 1},
            "failures_by_suggested_tier": {"T1": 1},
        },
        "runs": [
            {
                "conclusion": "failure",
                "workflow_file": "engineering-queue.yml",
                "suggested_tier": "T1",
                "suggested_reason": "narrow",
            }
        ],
    }
    digest = build_morning_digest(snapshot=snapshot, data_dir=tmp_path)
    assert "1 failed GHA run" in digest["headline"]
    finding = overnight_finding_from_digest(digest)
    assert finding.title == FINDING_TITLE
    assert finding.auto_fixable is False


def test_run_overnight_persists_stores(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(
        "value_investor.overnight_auto_review.build_overnight_gha_snapshot",
        lambda **_: {
            "generated_at": "2026-12-23T02:45:00Z",
            "local_date": "2026-12-23",
            "timezone": "Europe/London",
            "window_start_utc": "2026-12-22T18:00:00Z",
            "summary": {"failure_runs": 0, "runs_in_window": 0, "scheduled_runs": 0},
            "runs": [],
        },
    )
    _, digest, finding = run_overnight_auto_review(data_dir=tmp_path, apply_actions=False)
    assert (tmp_path / "morning_digest.json").is_file()
    assert (tmp_path / "overnight_gha_snapshot.json").is_file()
    assert finding.title == FINDING_TITLE
    assert digest["mode"] == "observe_only"


def test_build_morning_digest_uses_findings_list(tmp_path: Path):
    snapshot = {
        "generated_at": "2026-12-23T02:45:00Z",
        "local_date": "2026-12-23",
        "timezone": "Europe/London",
        "window_start_utc": "2026-12-22T18:00:00Z",
        "summary": {"failure_runs": 0, "runs_in_window": 0, "scheduled_runs": 0},
        "runs": [],
    }
    findings = [
        OpsFinding(
            severity="warn",
            category="ops",
            title="Other",
            summary="x",
            auto_fixable=False,
        )
    ]
    digest = build_morning_digest(snapshot=snapshot, data_dir=tmp_path, findings=findings)
    assert digest["sections"]["ops_warns"]["open_count"] == 1


def test_apply_t0_push_race_link(tmp_path: Path, monkeypatch):
    calls: list[str] = []

    def fake_rerun(run_id: str | int) -> dict[str, object]:
        calls.append(str(run_id))
        return {"returncode": 0, "argv": []}

    monkeypatch.setattr("value_investor.overnight_auto_review._rerun_failed_run", fake_rerun)
    snapshot = {
        "local_date": "2026-12-23",
        "runs": [
            {
                "conclusion": "failure",
                "run_id": 99,
                "workflow_file": "ingest-loop.yml",
                "suggested_tier": "T3",
                "log_excerpt": "Failed to push ingest artifacts after 2 attempts while main moved",
            }
        ],
    }
    findings = [
        OpsFinding(
            severity="warn",
            category="workflows",
            title=PUSH_RACE_TITLE,
            summary="push race",
            auto_fixable=False,
        )
    ]
    applied = apply_t0_rectification(snapshot, data_dir=tmp_path, findings=findings)
    assert len(applied) == 1
    assert calls == ["99"]


def test_run_overnight_t0_mode(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(
        "value_investor.overnight_auto_review.build_overnight_gha_snapshot",
        lambda **_: {
            "generated_at": "2026-12-23T02:45:00Z",
            "local_date": "2026-12-23",
            "timezone": "Europe/London",
            "window_start_utc": "2026-12-22T18:00:00Z",
            "summary": {"failure_runs": 0, "runs_in_window": 0, "scheduled_runs": 0},
            "runs": [],
        },
    )
    monkeypatch.setattr(
        "value_investor.overnight_auto_review.apply_t0_rectification",
        lambda *a, **k: [{"playbook": "rerun_transient"}],
    )
    _, digest, _ = run_overnight_auto_review(data_dir=tmp_path, apply_actions=True)
    assert digest["mode"] == MODE_T0_ENABLED
