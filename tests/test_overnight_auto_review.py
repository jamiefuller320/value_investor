"""Tests for overnight GHA snapshot classifier and morning digest (observe-only)."""

from __future__ import annotations

from datetime import UTC, datetime
from io import StringIO
from pathlib import Path
from typing import Any
from unittest.mock import patch
from zoneinfo import ZoneInfo

from value_investor.engineering_tasks import load_engineering_tasks
from value_investor.ops_monitor import PUSH_RACE_TITLE, OpsFinding
from value_investor.overnight_auto_review import (
    ACTIONS_FILENAME,
    FINDING_TITLE,
    MODE_T0_ENABLED,
    _apply_overnight_auto_merge_cap,
    _fetch_job_log_excerpt,
    _workflow_never_auto_fix,
    apply_t0_rectification,
    apply_t1_t2_rectification,
    build_morning_digest,
    build_overnight_gha_snapshot,
    classify_run_row,
    load_overnight_policy,
    overnight_finding_from_digest,
    overnight_window_start,
    patch_ops_status_with_overnight_finding,
    reconcile_overnight_t0_verification,
    run_overnight_auto_review,
    workflow_t0_rerun_allowed,
)
from value_investor.storage import write_json


def test_load_overnight_policy_defaults(tmp_path: Path):
    policy = load_overnight_policy(tmp_path)
    assert policy["allow_meta_narrow_fix"] is True
    assert policy["max_auto_merge_dispatches_per_night"] == 2


def test_fetch_job_log_excerpt_download_path(monkeypatch):
    """Regression: log helper must be github_actions_job_log_text (not removed _download_*)."""

    def fake_api_get(url: str, token: str):
        assert "/actions/runs/42/jobs" in url
        return {"jobs": [{"id": 9001, "conclusion": "failure"}]}

    def fake_log_text(job_id, *, repo, token, max_bytes):
        assert job_id == 9001
        assert repo == "owner/repo"
        assert token == "secret"
        assert max_bytes == 64_000
        return "FAILED tests/test_ci.py::test_smoke - assert 0"

    monkeypatch.setattr("value_investor.overnight_auto_review.github_api_get", fake_api_get)
    monkeypatch.setattr(
        "value_investor.ops_monitor.github_actions_job_log_text",
        fake_log_text,
    )
    excerpt = _fetch_job_log_excerpt(42, repo="owner/repo", token="secret")
    assert "FAILED tests/test_ci.py" in excerpt


def test_classify_hard_failure_empty_log_suggests_daily_hub():
    row = classify_run_row(
        {
            "id": 9,
            "path": ".github/workflows/engineering-queue.yml",
            "conclusion": "failure",
        },
        log_text="",
    )
    assert row["suggested_tier"] == "T3"
    assert row["suggested_action"] == "daily_hub"
    assert "flake/skip" not in (row["suggested_reason"] or "").lower()
    assert "unavailable" in (row["suggested_reason"] or "").lower()


def test_build_snapshot_routes_cancelled_job_timeout_to_hub(monkeypatch, tmp_path: Path):
    timeout_diag = {
        "kind": "job_timeout",
        "summary": "library-cold-dual-write.yml: job sync cancelled at ~120m (cap 120m)",
        "job_name": "sync",
        "duration_seconds": 7200,
        "timeout_minutes": 120,
        "step_name": "Dual-write",
    }

    def fake_infer(**_kwargs):
        return timeout_diag

    jobs_calls: list[int | str] = []

    def fake_jobs(run_id, *, repo, token):
        jobs_calls.append(run_id)
        return {"jobs": []}

    monkeypatch.setattr(
        "value_investor.overnight_auto_review.infer_cancelled_job_timeout",
        fake_infer,
    )
    monkeypatch.setattr(
        "value_investor.overnight_auto_review.fetch_workflow_run_jobs",
        fake_jobs,
    )
    monkeypatch.setattr(
        "value_investor.overnight_auto_review.fetch_overnight_workflow_runs",
        lambda **_k: [
            {
                "id": 51524570651,
                "conclusion": "cancelled",
                "path": ".github/workflows/library-cold-dual-write.yml",
            },
        ],
    )
    snap = build_overnight_gha_snapshot(
        data_dir=tmp_path,
        repo="o/r",
        token="tok",
        now=datetime(2026, 12, 24, 12, 0, tzinfo=UTC),
    )
    assert jobs_calls == [51524570651]
    row = snap["runs"][0]
    assert row["suggested_action"] == "daily_hub"
    assert row["cancelled_timeout"]["kind"] == "job_timeout"
    assert snap["summary"]["cancelled_jobs_api_lookups"] == 1


def test_build_snapshot_fetches_hard_failures_not_cancelled(monkeypatch, tmp_path: Path):
    calls: list[int | str] = []

    def fake_fetch_logs(run_id, *, repo, token, max_bytes=64_000):
        calls.append(run_id)
        return "traceback" if run_id == 2 else ""

    monkeypatch.setattr(
        "value_investor.overnight_auto_review._fetch_job_log_excerpt",
        fake_fetch_logs,
    )
    monkeypatch.setattr(
        "value_investor.overnight_auto_review.fetch_overnight_workflow_runs",
        lambda **_k: [
            {
                "id": 1,
                "conclusion": "cancelled",
                "path": ".github/workflows/ci.yml",
                "event": "push",
            },
            {"id": 2, "conclusion": "failure", "path": ".github/workflows/engineering-queue.yml"},
            {"id": 3, "conclusion": "cancelled", "path": ".github/workflows/ingest-loop.yml"},
            {"id": 4, "conclusion": "failure", "path": ".github/workflows/library-grow.yml"},
        ],
    )
    snap = build_overnight_gha_snapshot(
        data_dir=tmp_path,
        repo="o/r",
        token="tok",
        now=datetime(2026, 12, 24, 3, 0, tzinfo=UTC),
    )
    assert calls == [2, 4]
    assert snap["summary"]["failure_logs_fetched"] == 2
    by_id = {row["run_id"]: row for row in snap["runs"]}
    assert by_id[1]["log_excerpt"] == ""
    assert by_id[2]["suggested_action"] == "daily_hub"
    assert by_id[3]["suggested_action"] == "ignore"
    assert (
        "superseded" in (by_id[3]["suggested_reason"] or "").lower()
        or "cancelled" in (by_id[3]["suggested_reason"] or "").lower()
    )


def test_overnight_review_cli_observe_only_no_network(tmp_path: Path, monkeypatch):
    """Smoke CLI entry used by overnight-auto-review.yml (observe-only, no GitHub API)."""
    from value_investor.ops_monitor_cli import main as ops_main

    status = tmp_path / "data" / "ops_status.json"
    status.parent.mkdir(parents=True)
    write_json(status, {"findings": []})
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)

    with patch("sys.stdout", StringIO()):
        rc = ops_main(
            [
                "overnight-review",
                "--observe-only",
                "--json",
                "--status-path",
                str(status),
            ]
        )
    assert rc == 0


def test_workflow_never_auto_strategy():
    assert _workflow_never_auto_fix("strategy-book-forward.yml") is True
    assert _workflow_never_auto_fix("engineering-queue.yml") is False


def test_reconcile_overnight_t0_verification_pass(tmp_path: Path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    write_json(
        data_dir / ACTIONS_FILENAME,
        {
            "entries": [
                {
                    "tier": "T0",
                    "at": "2026-12-22T20:00:00Z",
                    "returncode": 0,
                    "workflow_file": "ingest-loop.yml",
                    "run_id": "1",
                    "status": "awaiting_verify",
                }
            ]
        },
    )

    def fake_fetch(**_kwargs):
        return [
            {
                "id": 2,
                "created_at": "2026-12-22T21:00:00Z",
                "conclusion": "success",
                "path": ".github/workflows/ingest-loop.yml",
            }
        ]

    monkeypatch.setattr(
        "value_investor.overnight_auto_review.fetch_overnight_workflow_runs",
        fake_fetch,
    )
    updated = reconcile_overnight_t0_verification(data_dir, repo="o/r", token="tok")
    assert len(updated) == 1
    assert updated[0]["status"] == "verified"


def test_patch_ops_status_with_overnight_finding(tmp_path: Path):
    status_path = tmp_path / "ops_status.json"
    write_json(
        status_path,
        {
            "findings": [
                {"title": FINDING_TITLE, "severity": "warn", "category": "ops", "summary": "old"},
                {"title": "Other", "severity": "ok", "category": "ops", "summary": "fine"},
            ]
        },
    )
    finding = OpsFinding(
        severity="warn",
        category="ops",
        title=FINDING_TITLE,
        summary="new digest",
        auto_fixable=False,
    )
    patch_ops_status_with_overnight_finding(status_path, finding)
    from value_investor.storage import read_json

    payload = read_json(status_path)
    titles = [row["title"] for row in payload["findings"]]
    assert titles.count(FINDING_TITLE) == 1
    overnight = next(row for row in payload["findings"] if row["title"] == FINDING_TITLE)
    assert overnight["summary"] == "new digest"
    assert overnight["lane"] == "ops_warning"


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


def test_workflow_t0_rerun_denies_strategy_workflow():
    assert workflow_t0_rerun_allowed("strategy-book-forward.yml") is False
    assert workflow_t0_rerun_allowed("paper-auto.yml") is False
    assert workflow_t0_rerun_allowed("ingest-loop.yml") is True


def test_apply_t0_never_reruns_strategy_workflow(tmp_path: Path, monkeypatch):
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
                "run_id": 1,
                "workflow_file": "strategy-book-forward.yml",
                "suggested_tier": "T0",
                "log_excerpt": "timeout",
            }
        ],
    }
    applied = apply_t0_rectification(snapshot, data_dir=tmp_path)
    assert applied == []
    assert calls == []


def test_apply_t0_skips_run_id_already_in_overnight_actions(tmp_path: Path, monkeypatch):
    calls: list[str] = []

    def fake_rerun(run_id: str | int) -> dict[str, object]:
        calls.append(str(run_id))
        return {"returncode": 0, "argv": []}

    monkeypatch.setattr("value_investor.overnight_auto_review._rerun_failed_run", fake_rerun)
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    write_json(
        data_dir / ACTIONS_FILENAME,
        {"entries": [{"run_id": "42", "tier": "T0", "playbook": "rerun_transient"}]},
    )
    snapshot = {
        "local_date": "2026-12-23",
        "runs": [
            {
                "conclusion": "failure",
                "run_id": 42,
                "workflow_file": "ingest-loop.yml",
                "suggested_tier": "T0",
                "log_excerpt": "error",
            }
        ],
    }
    applied = apply_t0_rectification(snapshot, data_dir=data_dir)
    assert applied == []
    assert calls == []


def test_apply_t0_skips_run_id_in_self_heal_log(tmp_path: Path, monkeypatch):
    calls: list[str] = []

    def fake_rerun(run_id: str | int) -> dict[str, object]:
        calls.append(str(run_id))
        return {"returncode": 0, "argv": []}

    monkeypatch.setattr("value_investor.overnight_auto_review._rerun_failed_run", fake_rerun)
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    write_json(
        data_dir / "self_heal_log.json",
        {
            "schema_version": 1,
            "entries": [{"run_id": "77", "signature": "sig", "action": "playbook"}],
        },
    )
    snapshot = {
        "local_date": "2026-12-23",
        "runs": [
            {
                "conclusion": "failure",
                "run_id": 77,
                "workflow_file": "ingest-loop.yml",
                "suggested_tier": "T0",
                "log_excerpt": "Process completed with exit code 1",
            }
        ],
    }
    applied = apply_t0_rectification(snapshot, data_dir=data_dir)
    assert applied == []
    assert calls == []


def test_apply_t0_respects_playbook_signature_cap(tmp_path: Path, monkeypatch):
    from datetime import UTC, datetime

    from value_investor.data_self_heal import build_signature

    calls: list[str] = []

    def fake_rerun(run_id: str | int) -> dict[str, object]:
        calls.append(str(run_id))
        return {"returncode": 0, "argv": []}

    monkeypatch.setattr("value_investor.overnight_auto_review._rerun_failed_run", fake_rerun)
    log_text = "Process completed with exit code 1"
    sig = build_signature("ingest-loop.yml", log_text)
    now = datetime(2026, 12, 23, 2, 45, tzinfo=UTC)
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    cap_entries = []
    for _ in range(2):
        cap_entries.append(
            {
                "signature": sig["signature"],
                "action": "playbook",
                "playbook": "rerun_transient",
                "at": now.isoformat().replace("+00:00", "Z"),
                "workflow_file": "ingest-loop.yml",
            }
        )
    write_json(data_dir / "self_heal_log.json", {"schema_version": 1, "entries": cap_entries})
    snapshot = {
        "local_date": "2026-12-23",
        "runs": [
            {
                "conclusion": "failure",
                "run_id": 88,
                "workflow_file": "ingest-loop.yml",
                "suggested_tier": "T0",
                "log_excerpt": log_text,
            }
        ],
    }
    applied = apply_t0_rectification(snapshot, data_dir=data_dir, now=now)
    assert applied == []
    assert calls == []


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


def test_apply_overnight_auto_merge_cap(tmp_path: Path):
    tasks_path = tmp_path / "engineering_tasks.json"
    write_json(
        tasks_path,
        {"tasks": [{"id": "eng-20261223-01", "auto_merge": True, "status": "open"}]},
    )
    _apply_overnight_auto_merge_cap(tasks_path, "eng-20261223-01", auto_merge_slots=0)
    row = load_engineering_tasks(tasks_path)["tasks"][0]
    assert row["auto_merge"] is False


def test_draft_overnight_ci_fix_honors_auto_merge_cap(tmp_path: Path, monkeypatch):
    from value_investor.data_self_heal import build_signature
    from value_investor.overnight_auto_review import _draft_overnight_engineering_task

    tasks_path = tmp_path / "engineering_tasks.json"
    log_text = "FAILED tests/test_foo.py::test_bar - AssertionError"
    failures = [{"test_path": "tests/test_foo.py::test_bar", "file": "tests/test_foo.py"}]

    def fake_ci_fix(*_a, **_k):
        write_json(
            tasks_path,
            {
                "tasks": [
                    {
                        "id": "eng-20261223-99",
                        "auto_merge": True,
                        "status": "open",
                        "allowed_paths": ["tests/test_foo.py"],
                    }
                ]
            },
        )
        return ["eng-20261223-99"]

    monkeypatch.setattr(
        "value_investor.ci_fix_tasks.parse_pytest_failures_from_log",
        lambda _log: failures,
    )
    monkeypatch.setattr("value_investor.ci_fix_tasks.draft_ci_fix_task", fake_ci_fix)
    sig = build_signature("ci-main-nightly.yml", log_text)
    task_id = _draft_overnight_engineering_task(
        workflow_file="ci-main-nightly.yml",
        log_text=log_text,
        signature=sig,
        run_id=1,
        run_url=None,
        tasks_path=tasks_path,
        policy={"allow_meta_narrow_fix": True},
        tier="T1",
        auto_merge_slots=0,
        now=datetime.now(UTC),
        data_dir=tmp_path,
    )
    assert task_id == "eng-20261223-99"
    assert load_engineering_tasks(tasks_path)["tasks"][0]["auto_merge"] is False


def test_apply_t1_dedup_same_signature_same_night(tmp_path: Path, monkeypatch):
    drafted_run_ids: list[Any] = []

    def fake_draft(**kwargs):
        drafted_run_ids.append(kwargs.get("run_id"))
        return "eng-20261223-01"

    monkeypatch.setattr(
        "value_investor.overnight_auto_review._draft_overnight_engineering_task",
        fake_draft,
    )
    monkeypatch.setattr(
        "value_investor.overnight_auto_review._dispatch_engineering_queue",
        lambda: {"returncode": 0},
    )
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    write_json(data_dir / "overnight_review_policy.json", {"t1_enabled": True, "t2_enabled": True})
    log_excerpt = "Process completed with exit code 1 at step foo"
    snapshot = {
        "local_date": "2026-12-23",
        "runs": [
            {
                "conclusion": "failure",
                "run_id": 10,
                "workflow_file": "engineering-queue.yml",
                "suggested_tier": "T1",
                "log_excerpt": log_excerpt,
            },
            {
                "conclusion": "failure",
                "run_id": 11,
                "workflow_file": "engineering-queue.yml",
                "suggested_tier": "T1",
                "log_excerpt": log_excerpt,
            },
        ],
    }
    policy = load_overnight_policy(data_dir)
    applied = apply_t1_t2_rectification(snapshot, data_dir=data_dir, policy=policy)
    assert len(applied) == 1
    assert drafted_run_ids == [10]


def test_apply_t1_t2_skips_strategy_and_known_run_id(tmp_path: Path, monkeypatch):
    drafted: list[str] = []

    def fake_draft(**kwargs):
        drafted.append(str(kwargs.get("workflow_file")))
        return "eng-20261223-01"

    monkeypatch.setattr(
        "value_investor.overnight_auto_review._draft_overnight_engineering_task",
        fake_draft,
    )
    monkeypatch.setattr(
        "value_investor.overnight_auto_review._dispatch_engineering_queue",
        lambda: {"returncode": 0},
    )
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    write_json(data_dir / "overnight_review_policy.json", {"t1_enabled": True, "t2_enabled": True})
    write_json(
        data_dir / ACTIONS_FILENAME,
        {"entries": [{"run_id": "5", "tier": "T0", "playbook": "rerun_transient"}]},
    )
    snapshot = {
        "local_date": "2026-12-23",
        "runs": [
            {
                "conclusion": "failure",
                "run_id": 5,
                "workflow_file": "ingest-loop.yml",
                "suggested_tier": "T1",
                "log_excerpt": "FAILED tests/foo",
            },
            {
                "conclusion": "failure",
                "run_id": 6,
                "workflow_file": "strategy-book-forward.yml",
                "suggested_tier": "T1",
                "log_excerpt": "FAILED tests/foo",
            },
        ],
    }
    policy = load_overnight_policy(data_dir)
    applied = apply_t1_t2_rectification(snapshot, data_dir=data_dir, policy=policy)
    assert drafted == []
    assert applied == []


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
