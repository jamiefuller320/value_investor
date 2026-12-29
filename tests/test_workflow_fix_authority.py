"""Fix-authority ladder (PR4) tests."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from value_investor.ops_monitor import OpsFinding
from value_investor.workflow_failure_classifier import RCA_REGRESSION_CI, RCA_TRANSIENT_INFRA
from value_investor.workflow_fix_authority import (
    T0_MAX_PER_SIGNATURE_24H,
    T2_MAX_DISPATCH_PER_SIGNATURE_WEEK,
    apply_workflow_fix_authority_ladder,
    choose_initial_tier,
    ladder_actions_in_window,
    requires_t3_hub_only,
    t0_verify_failures_for_signature,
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
            "workflow_file": "ci-main-nightly.yml",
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
                    "ci-main-nightly.yml": {
                        "unresolved_failures": 1,
                        "rca_class": RCA_REGRESSION_CI,
                        "latest_failure_run_id": 99,
                        "signature_key": sig,
                        "log_excerpt": "FAILED tests/test_x.py",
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
    assert any(r.get("action") == "fix_authority_t2_hub" for r in results)
    assert hub_calls


def test_verify_post_heal_ok_on_minimal_tree(tmp_path: Path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "data").mkdir()
    out = verify_post_heal_committed_artifacts(tmp_path)
    assert "ok" in out