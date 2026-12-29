"""Fix-authority ladder (PR4) tests."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from value_investor.ops_monitor import OpsFinding
from value_investor.workflow_failure_classifier import (
    RCA_REGRESSION_CI,
    RCA_TRANSIENT_INFRA,
    RCA_UNKNOWN,
)
from value_investor.workflow_fix_authority import (
    T0_MAX_PER_SIGNATURE_24H,
    T2_MAX_DISPATCH_PER_SIGNATURE_WEEK,
    apply_workflow_fix_authority_ladder,
    build_t2_allowed_paths,
    choose_initial_tier,
    deferred_to_ci_fix_recorded,
    find_open_heal_task,
    ladder_actions_in_window,
    requires_t3_hub_only,
    should_defer_t2_to_ci_fix,
    verify_post_heal_committed_artifacts,
)
from value_investor.workflow_run_health import MAIN_WORKFLOW_FAILED_PREFIX, tier0_display_name

NOW = datetime(2026, 12, 29, 20, 0, tzinfo=UTC)


def test_requires_t3_strategy_forward():
    assert requires_t3_hub_only("strategy-book-forward.yml", "")
    assert not requires_t3_hub_only("ingest-loop.yml", "HTTP 503")


def test_choose_tier_transient_and_escalation():
    log: dict = {"entries": []}
    assert (
        choose_initial_tier(
            rca_class=RCA_TRANSIENT_INFRA,
            workflow_file="ingest-loop.yml",
            log_text="connection reset",
            streak_finding=False,
            log=log,
            signature="sig-a",
            now=NOW,
        )
        == "T0"
    )
    log["entries"] = [
        {
            "tier": "T0",
            "signature": "sig-b",
            "at": NOW.isoformat(),
            "verify_result": "fail",
        },
        {
            "tier": "T0",
            "signature": "sig-b",
            "at": (NOW - timedelta(hours=1)).isoformat(),
            "status": "verify_failed",
        },
    ]
    assert (
        choose_initial_tier(
            rca_class=RCA_TRANSIENT_INFRA,
            workflow_file="ingest-loop.yml",
            log_text="x",
            streak_finding=False,
            log=log,
            signature="sig-b",
            now=NOW,
        )
        == "T2"
    )


def test_ladder_action_caps():
    sig = "cap-sig"
    log = {
        "entries": [
            {
                "tier": "T0",
                "signature": sig,
                "workflow_file": "ingest-loop.yml",
                "at": NOW.isoformat(),
            }
            for _ in range(T0_MAX_PER_SIGNATURE_24H)
        ]
    }
    assert (
        ladder_actions_in_window(
            log, tier="T0", signature=sig, workflow_file="ingest-loop.yml", now=NOW, hours=24
        )
        == T0_MAX_PER_SIGNATURE_24H
    )


def test_find_open_heal_task_by_run_and_workflow(tmp_path: Path):
    tasks_path = tmp_path / "engineering_tasks.json"
    run_id = "4242"
    tasks_path.write_text(
        json.dumps(
            {
                "tasks": [
                    {
                        "id": "eng-20261229-01",
                        "status": "open",
                        "source": "ci_failure",
                        "evidence": {"run_id": run_id},
                    },
                    {
                        "id": "eng-20261229-02",
                        "status": "open",
                        "source": "data_self_heal",
                        "evidence": {"workflow": "ingest-loop.yml"},
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    assert (
        find_open_heal_task(tasks_path, run_id=run_id, workflow_file="ci.yml") == "eng-20261229-01"
    )
    assert (
        find_open_heal_task(tasks_path, run_id="999", workflow_file="ingest-loop.yml")
        == "eng-20261229-02"
    )


def test_regression_ci_defers_before_draft(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    tasks_path = data_dir / "engineering_tasks.json"
    tasks_path.write_text(json.dumps({"tasks": []}), encoding="utf-8")
    log_path = data_dir / "self_heal_log.json"
    log_path.write_text(json.dumps({"entries": []}), encoding="utf-8")
    (data_dir / "self_heal_config.json").write_text(json.dumps({"cron_cooloff_hours": 6}))
    (data_dir / "workflow_run_health.json").write_text(
        json.dumps(
            {
                "workflows": {
                    "ci-main-nightly.yml": {
                        "unresolved_failures": 1,
                        "rca_class": RCA_REGRESSION_CI,
                        "latest_failure_run_id": 77,
                        "log_excerpt": "FAILED tests/test_foo.py::test_bar",
                    }
                }
            }
        )
    )
    assert should_defer_t2_to_ci_fix(RCA_REGRESSION_CI, "ci-main-nightly.yml")
    finding = OpsFinding(
        severity="fail",
        category="workflows",
        title=f"{MAIN_WORKFLOW_FAILED_PREFIX} {tier0_display_name('ci_main_nightly', 'CI Main Nightly')}",
        summary="red",
    )
    results = apply_workflow_fix_authority_ladder(
        [finding],
        apply=True,
        data_dir=data_dir,
        tasks_path=tasks_path,
        now=NOW,
    )
    assert any("deferred" in str(r.get("detail") or "").lower() for r in results)
    heal_log = json.loads(log_path.read_text())
    assert deferred_to_ci_fix_recorded(heal_log, run_id=77, workflow_file="ci-main-nightly.yml")
    assert json.loads(tasks_path.read_text())["tasks"] == []


def test_regression_ci_drafts_after_defer_when_no_ci_task(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    tasks_path = data_dir / "engineering_tasks.json"
    tasks_path.write_text(json.dumps({"tasks": []}), encoding="utf-8")
    log_path = data_dir / "self_heal_log.json"
    log_path.write_text(
        json.dumps(
            {
                "entries": [
                    {
                        "source": "workflow_fix_authority",
                        "action": "deferred_to_ci_fix",
                        "workflow_file": "ci-main-nightly.yml",
                        "run_id": "88",
                        "at": NOW.isoformat(),
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    (data_dir / "self_heal_config.json").write_text(json.dumps({"cron_cooloff_hours": 6}))
    (data_dir / "workflow_run_health.json").write_text(
        json.dumps(
            {
                "workflows": {
                    "ci-main-nightly.yml": {
                        "unresolved_failures": 1,
                        "rca_class": RCA_REGRESSION_CI,
                        "latest_failure_run_id": 88,
                        "log_excerpt": "FAILED tests/test_ops_monitor.py::test_x",
                    }
                }
            }
        )
    )
    finding = OpsFinding(
        severity="fail",
        category="workflows",
        title=f"{MAIN_WORKFLOW_FAILED_PREFIX} {tier0_display_name('ci_main_nightly', 'CI Main Nightly')}",
        summary="red",
    )
    results = apply_workflow_fix_authority_ladder(
        [finding],
        apply=True,
        data_dir=data_dir,
        tasks_path=tasks_path,
        now=NOW,
    )
    assert any(r.get("action") == "fix_authority_t2_task" for r in results)
    tasks = json.loads(tasks_path.read_text())["tasks"]
    assert len(tasks) == 1
    assert tasks[0]["source"] == "workflow_fix_authority"
    assert "tests/" in tasks[0]["allowed_paths"][0] or any(
        p.startswith("tests/") for p in tasks[0]["allowed_paths"]
    )


def test_build_t2_allowed_paths_regression_ci():
    paths = build_t2_allowed_paths(
        workflow_file="ci-main-nightly.yml",
        log_text="FAILED tests/test_foo.py::test_bar",
        rca_class=RCA_REGRESSION_CI,
    )
    assert ".github/workflows/ci-main-nightly.yml" in paths
    assert "tests/test_foo.py" in paths


def test_build_t2_allowed_paths_unknown_includes_broad_scope():
    paths = build_t2_allowed_paths(
        workflow_file="ingest-loop.yml",
        log_text="KeyError in job",
        rca_class=RCA_UNKNOWN,
    )
    assert "src/value_investor/" in paths
    assert "tests/" in paths
    assert ".github/workflows/ingest-loop.yml" in paths


def test_t2_weekly_cap_triggers_hub(tmp_path: Path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    tasks_path = data_dir / "engineering_tasks.json"
    tasks_path.write_text(json.dumps({"tasks": []}), encoding="utf-8")
    log_path = data_dir / "self_heal_log.json"
    sig = "weekly-cap"
    entries = [
        {
            "tier": "T2",
            "signature": sig,
            "workflow_file": "ingest-loop.yml",
            "at": (NOW - timedelta(days=i)).isoformat(),
            "status": "dispatched",
        }
        for i in range(T2_MAX_DISPATCH_PER_SIGNATURE_WEEK)
    ]
    log_path.write_text(json.dumps({"entries": entries}), encoding="utf-8")
    (data_dir / "self_heal_config.json").write_text(
        json.dumps({"cron_cooloff_hours": 6}), encoding="utf-8"
    )
    (data_dir / "workflow_run_health.json").write_text(
        json.dumps(
            {
                "workflows": {
                    "ingest-loop.yml": {
                        "unresolved_failures": 1,
                        "rca_class": RCA_UNKNOWN,
                        "latest_failure_run_id": 99,
                        "signature_key": sig,
                        "log_excerpt": "timeout in ingest step",
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    hub_calls: list[str] = []

    def fake_hub(**kwargs):
        hub_calls.append(str(kwargs.get("kind")))

        return {"appended": True}

    monkeypatch.setattr(
        "value_investor.gha_failure_triage.record_gha_failure_triage",
        fake_hub,
    )
    monkeypatch.setattr(
        "value_investor.workflow_fix_authority.ladder_actions_in_window",
        lambda *args, **kwargs: T2_MAX_DISPATCH_PER_SIGNATURE_WEEK,
    )

    finding = OpsFinding(
        severity="fail",
        category="workflows",
        title=f"{MAIN_WORKFLOW_FAILED_PREFIX} {tier0_display_name('ingest_loop', 'FTSE Ingest Loop')}",
        summary="red",
    )
    results = apply_workflow_fix_authority_ladder(
        [finding],
        apply=True,
        data_dir=data_dir,
        tasks_path=tasks_path,
        now=NOW,
    )
    assert any(r.get("action") == "fix_authority_t2_hub" for r in results)
    assert hub_calls


def test_verify_post_heal_ok_on_minimal_tree(tmp_path: Path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "data").mkdir()
    out = verify_post_heal_committed_artifacts(tmp_path)
    assert "ok" in out
