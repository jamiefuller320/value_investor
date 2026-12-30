"""Data self-heal loop: registry, playbooks, caps, merge gate, activity log."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from value_investor.data_self_heal import (
    CONFIG_PATH,
    DATA_WORKFLOW_FILES,
    SELF_HEAL_WORKFLOW,
    WORKFLOW_ALLOWED_PATHS,
    allocate_task_id,
    build_signature,
    choose_playbook,
    commands_for,
    data_self_heal_merge_allowed,
    data_workflow_display_names,
    dispatch_accepted_models,
    handle_event,
    handle_findings,
    health_findings,
    load_config,
    note_merge,
    path_is_data_lane,
    paths_merge_class,
    prepare_dispatch,
    resolve_escalation_model,
    sweep_maintenance,
    unclassified_workflow_files,
    workflow_lane,
)
from value_investor.engineering_agent import resolve_run_model
from value_investor.engineering_tasks import EngineeringTask, load_engineering_tasks

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
PUSH_LOG = """
##[group]Run Push ingest artifacts
ingest-loop\tPush ingest artifacts\t! [rejected] HEAD -> main (fetch first)
Failed to push ingest artifacts after 40 attempts while main moved
##[error]Process completed with exit code 1.
"""
TIMEOUT_LOG = """
##[group]Run Pack filings
##[error]The action 'Pack filings' has timed out after 360 minutes.
"""
CODE_LOG = """
##[group]Run Weekday ingest
##[error]ValueError: filing body parser rejected the payload
"""
GITHUB_CONNECT_LOG = """
##[group]Run actions/checkout@v5
fatal: unable to access 'https://github.com/jamiefuller320/value_investor/': Failed to connect to github.com port 443 after 21050 ms: Could not connect to server
##[error]Process completed with exit code 128.
"""
CRON_429_LOG = """
##[group]Run Import ingest crons
cron-job.org rate limit (HTTP 429). Cool off hours/overnight; do not re-run this workflow or parallel-retry. See docs/ops/dashboard-bridge.md#cron-joborg-429-cool-off
##[error]Process completed with exit code 3.
"""


def _paths(tmp_path: Path) -> dict[str, Path]:
    return {
        "log": tmp_path / "self_heal_log.json",
        "tasks": tmp_path / "engineering_tasks.json",
        "config": tmp_path / "self_heal_config.json",
        "data": tmp_path / "data",
        "ladder_json": tmp_path / "missing_ladder.json",
        "ladder_log": tmp_path / "ladder_log.json",
    }


def _handle(tmp_path: Path, **kwargs):
    paths = _paths(tmp_path)
    paths["config"].write_text(CONFIG_PATH.read_text(encoding="utf-8"), encoding="utf-8")
    return handle_event(
        log_path=paths["log"],
        tasks_path=paths["tasks"],
        config_path=paths["config"],
        now=kwargs.pop("now", NOW),
        data_dir=paths["data"],
        ladder_json_path=paths["ladder_json"],
        ladder_log_path=paths["ladder_log"],
        **kwargs,
    )


def test_registry_classifies_every_workflow_and_matches_the_trigger():
    assert unclassified_workflow_files() == []
    assert workflow_lane(SELF_HEAL_WORKFLOW) == "meta"
    assert workflow_lane("ingest-loop.yml") == "data"
    assert workflow_lane("strategy-book-forward.yml") == "strategy"
    assert SELF_HEAL_WORKFLOW not in DATA_WORKFLOW_FILES
    names = data_workflow_display_names()
    text = Path(".github/workflows/data-self-heal.yml").read_text(encoding="utf-8")
    listed = [
        line.strip()[3:].strip().strip('"').strip("'")
        for line in text.splitlines()
        if line.strip().startswith('- "') or line.strip().startswith("- '")
    ]
    # The workflows: block is the only quoted list of display names.
    trigger = text.split("workflows:", 1)[1].split("types:", 1)[0]
    trigger_names = [
        line.strip()[2:].strip().strip('"')
        for line in trigger.splitlines()
        if line.strip().startswith("- ")
    ]
    assert sorted(trigger_names) == names
    assert "FTSE Ingest Loop" in names
    assert "Universe filing archive pack" in names
    assert "Strategy book forward" not in names
    assert "Workflow Failure Responder" not in names
    assert listed  # the file uses quoted workflow names


def test_allowed_paths_exist_and_stay_in_lane():
    supervised = []
    for workflow, paths in WORKFLOW_ALLOWED_PATHS.items():
        assert workflow in DATA_WORKFLOW_FILES
        for path in paths:
            assert Path(path).exists(), path
        if paths_merge_class(paths) != "data_self_heal":
            supervised.append(workflow)
    assert supervised == ["library-model-review.yml"]


def test_push_race_is_a_bounded_rerun_not_an_engineering_task(tmp_path: Path):
    result = _handle(
        tmp_path,
        workflow_file="ingest-loop.yml",
        conclusion="failure",
        log_text=PUSH_LOG,
        run_id="50307476081",
        run_url="https://github.com/example/run/50307476081",
    )
    assert result["action"] == "playbook"
    assert result["playbook"] == "rerun_transient"
    assert result["commands"] == [["gh", "run", "rerun", "50307476081", "--failed"]]
    assert result.get("task_id") in {None, ""}
    tasks = load_engineering_tasks(_paths(tmp_path)["tasks"])
    assert tasks["tasks"] == []


def test_code_failure_dispatches_composer_and_auto_merge(tmp_path: Path):
    result = _handle(
        tmp_path,
        workflow_file="ingest-loop.yml",
        conclusion="failure",
        log_text=CODE_LOG,
        run_id="11",
        run_url="https://github.com/example/run/11",
    )
    assert result["action"] == "dispatch"
    assert result["model"] == "composer-2.5"
    assert result["merge_class"] == "data_self_heal"
    task = load_engineering_tasks(_paths(tmp_path)["tasks"])["tasks"][0]
    assert task["source"] == "data_self_heal"
    assert task["auto_merge"] is True
    assert task["evidence"]["model"] == "composer-2.5"
    assert task["evidence"]["merge_class"] == "data_self_heal"
    assert "scripts/push_ingest_loop_artifacts.sh" not in task["allowed_paths"]
    again = _handle(
        tmp_path,
        workflow_file="ingest-loop.yml",
        conclusion="failure",
        log_text=CODE_LOG,
        run_id="12",
    )
    assert again["action"] == "deduped"


def test_composer_failure_escalates_model_then_hub(tmp_path: Path):
    first = _handle(
        tmp_path,
        workflow_file="ingest-loop.yml",
        conclusion="failure",
        log_text=CODE_LOG,
        run_id="21",
    )
    assert first["model"] == "composer-2.5"
    log_path = _paths(tmp_path)["log"]
    payload = json.loads(log_path.read_text(encoding="utf-8"))
    payload["entries"][0]["status"] = "verify_failed"
    payload["entries"][0]["verify_result"] = "fail"
    payload["entries"][0]["counts_as_failed_attempt"] = True
    log_path.write_text(json.dumps(payload), encoding="utf-8")
    # Close the open task so the next signature is not deduped on the queue.
    tasks_path = _paths(tmp_path)["tasks"]
    tasks = json.loads(tasks_path.read_text(encoding="utf-8"))
    tasks["tasks"][0]["status"] = "failed"
    tasks_path.write_text(json.dumps(tasks), encoding="utf-8")

    second = _handle(
        tmp_path,
        workflow_file="ingest-loop.yml",
        conclusion="failure",
        log_text=CODE_LOG,
        run_id="22",
    )
    assert second["action"] == "dispatch"
    assert second["model"] == "grok-4.7"
    payload = json.loads(log_path.read_text(encoding="utf-8"))
    for row in payload["entries"]:
        if row["status"] == "dispatched":
            row["status"] = "verify_failed"
            row["verify_result"] = "fail"
            row["counts_as_failed_attempt"] = True
    log_path.write_text(json.dumps(payload), encoding="utf-8")
    tasks = json.loads(tasks_path.read_text(encoding="utf-8"))
    for row in tasks["tasks"]:
        row["status"] = "failed"
    tasks_path.write_text(json.dumps(tasks), encoding="utf-8")

    third = _handle(
        tmp_path,
        workflow_file="ingest-loop.yml",
        conclusion="failure",
        log_text=CODE_LOG,
        run_id="23",
    )
    assert third["action"] == "escalate_hub"
    health = health_findings(log_path, now=NOW)
    assert health[0]["title"] == "Data self-heal needs a human"
    assert health[0]["severity"] == "warn"


def test_daily_dispatch_cap(tmp_path: Path):
    paths = _paths(tmp_path)
    paths["config"].write_text(
        json.dumps({"max_dispatches_per_day": 1, "max_failed_fix_attempts": 5}),
        encoding="utf-8",
    )
    first = handle_event(
        workflow_file="data-backup.yml",
        conclusion="failure",
        log_text=CODE_LOG,
        run_id="31",
        log_path=paths["log"],
        tasks_path=paths["tasks"],
        config_path=paths["config"],
        now=NOW,
        data_dir=paths["data"],
    )
    assert first["action"] == "dispatch"
    tasks = json.loads(paths["tasks"].read_text(encoding="utf-8"))
    tasks["tasks"][0]["status"] = "failed"
    paths["tasks"].write_text(json.dumps(tasks), encoding="utf-8")
    payload = json.loads(paths["log"].read_text(encoding="utf-8"))
    payload["entries"][0]["status"] = "verify_failed"
    payload["entries"][0]["verify_result"] = "fail"
    paths["log"].write_text(json.dumps(payload), encoding="utf-8")
    # Different signature (different workflow) still counts toward the daily cap.
    second = handle_event(
        workflow_file="eodhd-coverage-check.yml",
        conclusion="failure",
        log_text=CODE_LOG,
        run_id="32",
        log_path=paths["log"],
        tasks_path=paths["tasks"],
        config_path=paths["config"],
        now=NOW,
        data_dir=paths["data"],
    )
    assert second["action"] == "cap_reached"
    assert "global daily dispatch cap" in second["reason"]
    logged = json.loads(paths["log"].read_text(encoding="utf-8"))
    caps = logged["summary"]["caps"]
    assert caps["scope"] == "global"
    assert caps["max_dispatches_per_day"] == 1
    assert caps["dispatch_cap_reached"] is True
    assert caps["dispatches_today"] == 1


def test_strategy_workflow_stays_supervised(tmp_path: Path):
    result = _handle(
        tmp_path,
        workflow_file="paper-auto.yml",
        conclusion="failure",
        log_text="##[error]paper_automation crashed",
        run_id="41",
    )
    assert result["action"] == "supervised_draft"
    assert result["merge_class"] == "supervised"
    task = load_engineering_tasks(_paths(tmp_path)["tasks"])["tasks"][0]
    assert task["source"] == "workflow_failure"
    assert task["auto_merge"] is False


def test_self_heal_workflow_does_not_dispatch(tmp_path: Path):
    result = _handle(
        tmp_path,
        workflow_file=SELF_HEAL_WORKFLOW,
        conclusion="failure",
        log_text=CODE_LOG,
        run_id="51",
    )
    assert result["action"] == "escalate_hub"
    assert "itself" in result["reason"] or "recursion" in result["reason"]


def test_success_verifies_and_failure_requests_revert(tmp_path: Path):
    paths = _paths(tmp_path)
    paths["config"].write_text(CONFIG_PATH.read_text(encoding="utf-8"), encoding="utf-8")
    first = handle_event(
        workflow_file="ingest-loop.yml",
        conclusion="failure",
        log_text=CODE_LOG,
        run_id="61",
        log_path=paths["log"],
        tasks_path=paths["tasks"],
        config_path=paths["config"],
        now=NOW,
        data_dir=paths["data"],
    )
    note_merge(
        task_id=first["task_id"],
        merge_sha="abc123def456",
        log_path=paths["log"],
        now=NOW,
    )
    passed = handle_event(
        workflow_file="euro-ingest-loop.yml",
        conclusion="success",
        log_text="",
        run_id="62",
        log_path=paths["log"],
        tasks_path=paths["tasks"],
        config_path=paths["config"],
        now=NOW,
        data_dir=paths["data"],
    )
    assert passed["action"] == "ignore"
    failed = handle_event(
        workflow_file="ingest-loop.yml",
        conclusion="failure",
        log_text=CODE_LOG,
        run_id="63",
        log_path=paths["log"],
        tasks_path=paths["tasks"],
        config_path=paths["config"],
        now=NOW,
        data_dir=paths["data"],
    )
    assert failed["action"] == "revert"
    assert failed["revert_sha"] == "abc123def456"


def test_warning_on_success_is_a_heal_event(tmp_path: Path):
    result = _handle(
        tmp_path,
        workflow_file="ingest-loop.yml",
        conclusion="success",
        log_text="##[group]Run Push ingest artifacts\nFailed to push ingest artifacts after 4 attempts",
        warnings_detected=True,
        run_id="71",
    )
    assert result["action"] == "playbook"
    assert result["playbook"] == "rerun_transient"


def test_missed_slot_redispatches(tmp_path: Path):
    findings = [
        {
            "severity": "warn",
            "category": "workflows",
            "title": "Workflow overdue: FTSE Ingest Loop",
            "summary": "The 07:05 slot has no successful run.",
            "auto_fixable": False,
            "fixed": False,
        }
    ]
    paths = _paths(tmp_path)
    paths["config"].write_text(CONFIG_PATH.read_text(encoding="utf-8"), encoding="utf-8")
    results = handle_findings(
        findings,
        log_path=paths["log"],
        tasks_path=paths["tasks"],
        config_path=paths["config"],
        now=NOW,
        data_dir=paths["data"],
    )
    assert results[0]["action"] == "playbook"
    assert results[0]["playbook"] == "redispatch_missed_slot"
    assert results[0]["commands"] == [
        [
            "ftse-workflow-dispatch",
            "run",
            "--workflow",
            "ingest-loop.yml",
            "--source",
            "data-self-heal-missed-slot",
            "--json",
        ]
    ]


def test_lookback_push_race_finding_does_not_dispatch(tmp_path: Path, monkeypatch):
    from value_investor import finding_families as families

    monkeypatch.setattr(
        families,
        "_latest_area_fix_at",
        lambda _title: datetime(2026, 12, 19, 1, 12, tzinfo=UTC),
    )
    monkeypatch.setattr(
        families,
        "_run_created_at",
        lambda _run_id: datetime(2026, 12, 18, 22, 0, tzinfo=UTC),
    )
    paths = _paths(tmp_path)
    paths["config"].write_text(CONFIG_PATH.read_text(encoding="utf-8"), encoding="utf-8")
    paths["tasks"].write_text(json.dumps({"tasks": []}), encoding="utf-8")
    results = handle_findings(
        [
            {
                "severity": "warn",
                "category": "workflows",
                "title": "Scheduled run lost to push race",
                "summary": (
                    "8 scheduled run(s) in the last 7 days failed on a commit/push step. "
                    "Examples: Library epoch-0 weekday marks #50307476081"
                ),
                "auto_fixable": False,
                "fixed": False,
            }
        ],
        log_path=paths["log"],
        tasks_path=paths["tasks"],
        config_path=paths["config"],
        now=datetime(2026, 12, 19, 8, 14, tzinfo=UTC),
        data_dir=paths["data"],
    )
    assert results[0]["action"] == "waiting"
    tasks = json.loads(paths["tasks"].read_text(encoding="utf-8"))
    assert tasks["tasks"] == []


def test_auto_fixable_findings_stay_with_ops_monitor(tmp_path: Path):
    paths = _paths(tmp_path)
    paths["config"].write_text("{}", encoding="utf-8")
    results = handle_findings(
        [
            {
                "severity": "fail",
                "category": "ingest",
                "title": "Ingest health log corrupt",
                "summary": "ops-monitor heals this",
                "auto_fixable": True,
                "fixed": False,
            }
        ],
        log_path=paths["log"],
        tasks_path=paths["tasks"],
        config_path=paths["config"],
        now=NOW,
    )
    assert results == []


def test_library_ladder_owns_its_transient_rerun(tmp_path: Path):
    result = _handle(
        tmp_path,
        workflow_file="library-grow.yml",
        conclusion="failure",
        log_text="##[error]connection reset by peer",
        run_id="81",
    )
    assert result["action"] == "delegated"


def test_signature_ignores_attempt_counts():
    one = build_signature("ingest-loop.yml", PUSH_LOG)
    other = build_signature(
        "ingest-loop.yml",
        PUSH_LOG.replace("40 attempts", "4 attempts"),
    )
    assert one["signature"] == other["signature"]
    assert one["step"] == "Push ingest artifacts"


def test_merge_gate_blocks_strategy_contended_and_self_heal(tmp_path: Path):
    log = tmp_path / "log.json"
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"max_merges_per_day": 3}), encoding="utf-8")
    ok, reason = data_self_heal_merge_allowed(
        [".github/workflows/ingest-loop.yml", "src/value_investor/ingest_loop.py"],
        log_path=log,
        config_path=config,
        now=NOW,
    )
    assert ok, reason
    blocked, why = data_self_heal_merge_allowed(
        ["src/value_investor/strategy_book.py"],
        log_path=log,
        config_path=config,
        now=NOW,
    )
    assert not blocked
    assert "strategy" in why
    contended, _ = data_self_heal_merge_allowed(
        ["scripts/push_ingest_loop_artifacts.sh"],
        log_path=log,
        config_path=config,
        now=NOW,
    )
    assert not contended
    assert not path_is_data_lane("src/value_investor/data_self_heal.py")
    assert path_is_data_lane("src/value_investor/research/filings.py")


def test_commands_reject_unsafe_ids():
    assert (
        commands_for(
            {
                "action": "playbook",
                "playbook": "rerun_transient",
                "workflow_file": "ingest-loop.yml",
                "run_id": "11; rm -rf /",
            }
        )
        == []
    )
    assert (
        commands_for(
            {
                "action": "dispatch",
                "workflow_file": "ingest-loop.yml",
                "task_id": "eng-20261218-01",
                "model": "composer-2.5",
            }
        )[0][0]
        == "gh"
    )


def test_resolve_run_model_prefers_stamped_escalation():
    task = EngineeringTask(
        id="eng-20261218-01",
        area="ingest",
        title="x",
        summary="x",
        priority="high",
        priority_score=1,
        source="data_self_heal",
        evidence={"model": "grok-4.5"},
    )
    assert resolve_run_model(task, "composer-2.5") == "grok-4.5"
    assert resolve_run_model(task, "grok-4.6") == "grok-4.6"
    assert resolve_run_model(task, "not-a-model") == "composer-2.5"


def test_auto_merge_accepts_a_data_lane_diff_and_refuses_strategy(tmp_path: Path):
    from unittest.mock import patch

    from value_investor.engineering_auto_merge import evaluate_auto_merge

    task = EngineeringTask(
        id="eng-20261218-04",
        area="ingest",
        title="Data self-heal",
        summary="x",
        priority="high",
        priority_score=91.0,
        source="data_self_heal",
        allowed_paths=[
            ".github/workflows/ingest-loop.yml",
            "src/value_investor/ingest_loop.py",
            "src/value_investor/strategy_book.py",
        ],
        auto_merge=True,
        status="pr_open",
        evidence={"merge_class": "data_self_heal"},
    )
    path = tmp_path / "engineering_tasks.json"
    path.write_text(json.dumps({"tasks": [task.to_dict()]}), encoding="utf-8")
    branch = "cursor/eng-20261218-04-1de3"
    with (
        patch(
            "value_investor.engineering_auto_merge.find_open_pr_for_branch",
            return_value={"number": 7, "isDraft": False},
        ),
        patch(
            "value_investor.engineering_auto_merge.pr_checks_successful",
            return_value=(True, "all checks green"),
        ),
        patch(
            "value_investor.engineering_auto_merge.changed_files_for_pr",
            return_value=["src/value_investor/ingest_loop.py"],
        ),
        patch("value_investor.data_self_heal.merges_today", return_value=0),
    ):
        decision = evaluate_auto_merge(branch=branch, tasks_path=path)
    assert decision.should_merge
    assert decision.merge_class == "data_self_heal"
    with (
        patch(
            "value_investor.engineering_auto_merge.find_open_pr_for_branch",
            return_value={"number": 7, "isDraft": False},
        ),
        patch(
            "value_investor.engineering_auto_merge.pr_checks_successful",
            return_value=(True, "all checks green"),
        ),
        patch(
            "value_investor.engineering_auto_merge.changed_files_for_pr",
            return_value=["src/value_investor/strategy_book.py"],
        ),
    ):
        refused = evaluate_auto_merge(branch=branch, tasks_path=path)
    assert not refused.should_merge
    assert "strategy" in refused.reason


def test_escalation_model_is_the_strongest_accepted_grok():
    from value_investor.agent_model_policy import MODEL_API_RATES
    from value_investor.engineering_agent import ALLOWED_ENGINEERING_MODELS
    from value_investor.memo_model_comparison import strongest_configured_grok

    model = resolve_escalation_model("grok-4.5")
    assert model == "grok-4.7"
    assert resolve_escalation_model("not-a-model") == model
    assert resolve_escalation_model(None) == model
    assert model == strongest_configured_grok()
    assert model in MODEL_API_RATES
    assert model in ALLOWED_ENGINEERING_MODELS
    assert model in dispatch_accepted_models()
    workflow = Path(".github/workflows/engineering-agent.yml").read_text(encoding="utf-8")
    assert model in workflow.split("composer-2.5|", 1)[1].split(")", 1)[0]
    refused = commands_for(
        {
            "action": "dispatch",
            "workflow_file": "ingest-loop.yml",
            "task_id": "eng-20261218-01",
            "model": "grok-9",
        }
    )
    assert refused == []
    accepted = commands_for(
        {
            "action": "dispatch",
            "workflow_file": "ingest-loop.yml",
            "task_id": "eng-20261218-01",
            "model": model,
        }
    )
    assert f"model={model}" in accepted[0]


def test_config_defaults_match_the_committed_file():
    config = load_config()
    assert config["max_dispatches_per_day"] == 12
    assert config["max_family_dispatches_per_sweep"] == 3
    assert config["workflow_dispatch_reserve"] == 4
    assert config["scheduled_owner_sessions"] == 2
    assert config["max_merges_per_day"] == 6
    assert config["composer_model"] == "composer-2.5"
    assert config["escalation_model"] == resolve_escalation_model()
    assert config["escalation_model"] == "grok-4.7"
    assert config["max_failed_fix_attempts"] == 2
    log = json.loads(Path("docs/data/self_heal_log.json").read_text(encoding="utf-8"))
    caps = log["summary"]["caps"]
    assert caps["max_dispatches_per_day"] == 12
    assert caps["max_merges_per_day"] == 6
    assert caps["scope"] == "global"


def test_dashboard_and_checklist_name_the_loop():
    # Activity-log human row merged into weekday-daily-hub-glance (2026-12 checklist cleanup).
    app = Path("docs/app.js").read_text(encoding="utf-8")
    assert '["self_heal_log", "data/self_heal_log.json"]' in app
    assert "function renderDataSelfHealPanel(" in app
    assert "Global daily caps" in app
    assert "renderDataSelfHealPanel(data)" in app
    checklist = json.loads(Path("docs/human_tasks_checklist.json").read_text(encoding="utf-8"))
    tasks = [task for section in checklist["sections"] for task in section["tasks"]]
    by_id = {task["id"]: task for task in tasks}
    assert by_id["weekday-data-self-heal"]["automated"] is True
    glance = by_id["weekday-daily-hub-glance"]
    assert glance["automated"] is False
    assert "self_heal_log" in glance["summary"]
    md = Path("docs/ops/human-tasks-checklist.md").read_text(encoding="utf-8")
    assert "self-heal" in md.lower()
    assert "activity log" in md.lower()
    objective = Path("docs/PROJECT_OBJECTIVE.md").read_text(encoding="utf-8")
    assert "2026-12-18" in objective
    assert "self-heal" in objective.lower()
    workflow = Path(".github/workflows/data-self-heal.yml").read_text(encoding="utf-8")
    assert "--defer-dispatch" in workflow
    assert "dispatch-ready --apply --require-on-main" in workflow
    assert 'cron: "47 * * * *"' in workflow
    assert "data-self-heal-${{ github.event_name }}" in workflow
    assert "set('mode', excerpt ? 'warning' : 'reconcile')" in workflow
    classify_at = workflow.index("Classify and record")
    commit_at = workflow.index("Commit activity log")
    dispatch_at = workflow.index("Dispatch persisted engineering tasks")
    assert classify_at < commit_at < dispatch_at


def test_github_connect_failure_is_rerun_transient(tmp_path: Path):
    signature = build_signature("library-ingest-sprint-2.yml", GITHUB_CONNECT_LOG)
    assert choose_playbook(signature) == "rerun_transient"
    result = _handle(
        tmp_path,
        workflow_file="library-ingest-sprint-2.yml",
        conclusion="failure",
        log_text=GITHUB_CONNECT_LOG,
        run_id="50365087816",
    )
    assert result["action"] == "playbook"
    assert result["playbook"] == "rerun_transient"
    assert result["commands"] == [["gh", "run", "rerun", "50365087816", "--failed"]]
    assert load_engineering_tasks(_paths(tmp_path)["tasks"])["tasks"] == []


def test_cron_429_is_cooloff_not_a_code_task(tmp_path: Path):
    signature = build_signature("import-ingest-crons.yml", CRON_429_LOG)
    assert choose_playbook(signature, log_text=CRON_429_LOG) == "wait_cooloff"
    result = _handle(
        tmp_path,
        workflow_file="import-ingest-crons.yml",
        conclusion="failure",
        log_text=CRON_429_LOG,
        run_id="50451987286",
    )
    assert result["action"] == "playbook"
    assert result["playbook"] == "wait_cooloff"
    assert result["commands"] == []
    assert result.get("task_id") in {None, ""}
    log = json.loads(_paths(tmp_path)["log"].read_text(encoding="utf-8"))
    row = log["entries"][0]
    assert row["cooloff_until"]
    assert row["cooloff_retried"] is False
    assert load_engineering_tasks(_paths(tmp_path)["tasks"])["tasks"] == []

    early = sweep_maintenance(
        log_path=_paths(tmp_path)["log"],
        tasks_path=_paths(tmp_path)["tasks"],
        config_path=_paths(tmp_path)["config"],
        now=NOW,
    )
    assert early["commands"] == []
    later = sweep_maintenance(
        log_path=_paths(tmp_path)["log"],
        tasks_path=_paths(tmp_path)["tasks"],
        config_path=_paths(tmp_path)["config"],
        now=datetime(2026, 12, 18, 18, 0, tzinfo=UTC),
    )
    assert later["commands"] == [["gh", "workflow", "run", "import-ingest-crons.yml"]]
    again = sweep_maintenance(
        log_path=_paths(tmp_path)["log"],
        tasks_path=_paths(tmp_path)["tasks"],
        config_path=_paths(tmp_path)["config"],
        now=datetime(2026, 12, 19, 1, 0, tzinfo=UTC),
    )
    assert again["commands"] == []


def test_cooloff_retry_ingest_loop_argv_shape(tmp_path: Path):
    from value_investor.data_self_heal import cooloff_retry_commands

    log = {
        "entries": [
            {
                "playbook": "wait_cooloff",
                "status": "playbook",
                "workflow_file": "ingest-loop.yml",
                "cooloff_until": "2026-12-18T16:00:00+00:00",
                "cooloff_retried": False,
            }
        ]
    }
    commands = cooloff_retry_commands(log, now=datetime(2026, 12, 18, 17, 0, tzinfo=UTC))
    assert commands == [
        [
            "ftse-workflow-dispatch",
            "run",
            "--workflow",
            "ingest-loop.yml",
            "--source",
            "data-self-heal-cooloff",
            "--json",
        ]
    ]


def test_task_id_allocation_uses_log_ids(tmp_path: Path):
    paths = _paths(tmp_path)
    paths["log"].write_text(
        json.dumps({"entries": [{"task_id": "eng-20261218-01", "status": "dispatched"}]}),
        encoding="utf-8",
    )
    task_id = allocate_task_id(
        paths["tasks"],
        now=NOW,
        log_path=paths["log"],
        include_origin_main=False,
    )
    assert task_id == "eng-20261218-02"


def test_dispatch_ready_defers_when_task_local_but_not_on_main_yet(tmp_path: Path):
    paths = _paths(tmp_path)
    task_id = "eng-20261230-05"
    paths["tasks"].write_text(
        json.dumps(
            {
                "tasks": [
                    {
                        "id": task_id,
                        "status": "open",
                        "title": "Finding family",
                        "summary": "x",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    paths["log"].write_text(
        json.dumps(
            {
                "entries": [
                    {
                        "kind": "finding",
                        "action": "dispatch",
                        "status": "dispatched",
                        "task_id": task_id,
                        "model": "composer-2.5",
                        "agent_dispatched": False,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    prepared = prepare_dispatch(
        log_path=paths["log"],
        tasks_path=paths["tasks"],
        config_path=paths["config"],
        now=NOW,
        require_on_main=True,
        origin_ids=set(),
    )
    assert prepared["commands"] == []
    assert prepared["failed"] == []
    assert prepared["ready"] == []
    log = json.loads(paths["log"].read_text(encoding="utf-8"))
    row = log["entries"][0]
    assert row["status"] == "dispatched"
    assert "awaiting origin/main commit" in row["reason"]


def test_dispatch_ready_requires_persisted_task(tmp_path: Path):
    result = _handle(
        tmp_path,
        workflow_file="ingest-loop.yml",
        conclusion="failure",
        log_text=CODE_LOG,
        run_id="91",
    )
    assert result["action"] == "dispatch"
    paths = _paths(tmp_path)
    task_payload = json.loads(paths["tasks"].read_text(encoding="utf-8"))
    paths["tasks"].write_text(json.dumps({"tasks": []}), encoding="utf-8")
    missing = prepare_dispatch(
        log_path=paths["log"],
        tasks_path=paths["tasks"],
        config_path=paths["config"],
        now=NOW,
        require_on_main=True,
        origin_ids=set(),
    )
    assert missing["commands"] == []
    assert missing["failed"] == [result["task_id"]]
    log = json.loads(paths["log"].read_text(encoding="utf-8"))
    row = log["entries"][0]
    assert row["status"] == "dispatch_failed"
    assert row["counts_as_failed_attempt"] is True
    assert log["summary"]["caps"]["dispatches_today"] == 0

    paths["tasks"].write_text(json.dumps(task_payload), encoding="utf-8")

    retry = handle_findings(
        [
            {
                "severity": "fail",
                "category": "workflows",
                "title": "Workflow failed: FTSE Ingest Loop",
                "summary": "ValueError: filing body parser rejected the payload",
                "auto_fixable": False,
                "fixed": False,
            }
        ],
        log_path=paths["log"],
        tasks_path=paths["tasks"],
        config_path=paths["config"],
        now=NOW,
        data_dir=paths["data"],
    )
    assert retry[0]["action"] == "deduped"
    tasks = json.loads(paths["tasks"].read_text(encoding="utf-8"))
    tasks["tasks"][0]["status"] = "failed"
    paths["tasks"].write_text(json.dumps(tasks), encoding="utf-8")
    escalated = handle_event(
        workflow_file="ingest-loop.yml",
        conclusion="failure",
        log_text=CODE_LOG,
        run_id="93",
        log_path=paths["log"],
        tasks_path=paths["tasks"],
        config_path=paths["config"],
        now=NOW,
        data_dir=paths["data"],
    )
    assert escalated["action"] == "dispatch"
    assert escalated["model"] == "grok-4.7"


def test_family_dispatch_goes_through_engineering_queue(tmp_path: Path):
    paths = _paths(tmp_path)
    paths["config"].write_text(CONFIG_PATH.read_text(encoding="utf-8"), encoding="utf-8")
    paths["tasks"].write_text(
        json.dumps(
            {
                "tasks": [
                    {"id": "eng-20261219-03", "status": "open"},
                    {"id": "eng-20261219-04", "status": "open"},
                ]
            }
        ),
        encoding="utf-8",
    )
    paths["log"].write_text(
        json.dumps(
            {
                "entries": [
                    {
                        "kind": "finding",
                        "action": "dispatch",
                        "status": "dispatched",
                        "task_id": "eng-20261219-03",
                        "model": "composer-2.5",
                        "agent_dispatched": False,
                    },
                    {
                        "kind": "finding",
                        "action": "dispatch",
                        "status": "dispatched",
                        "task_id": "eng-20261219-04",
                        "model": "composer-2.5",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    prepared = prepare_dispatch(
        log_path=paths["log"],
        tasks_path=paths["tasks"],
        config_path=paths["config"],
        now=NOW,
        require_on_main=False,
    )
    assert prepared["commands"] == [["gh", "workflow", "run", "engineering-queue.yml"]]
    assert prepared["family_ready"] == ["eng-20261219-03", "eng-20261219-04"]
    assert prepared["failed"] == []


def test_dispatch_ready_skips_cancelled_and_already_open_prs(tmp_path: Path):
    paths = _paths(tmp_path)
    paths["config"].write_text(CONFIG_PATH.read_text(encoding="utf-8"), encoding="utf-8")
    paths["tasks"].write_text(
        json.dumps(
            {
                "tasks": [
                    {"id": "eng-20261219-07", "status": "pr_open"},
                    {
                        "id": "eng-20261220-02",
                        "status": "cancelled",
                        "cancelled_reason": "non-data workflow or human review belongs on the ops hub",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    paths["log"].write_text(
        json.dumps(
            {
                "entries": [
                    {
                        "kind": "finding",
                        "action": "dispatch",
                        "status": "dispatched",
                        "task_id": "eng-20261219-07",
                        "model": "composer-2.5",
                    },
                    {
                        "kind": "finding",
                        "action": "dispatch",
                        "status": "dispatched",
                        "task_id": "eng-20261220-02",
                        "model": "composer-2.5",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    prepared = prepare_dispatch(
        log_path=paths["log"],
        tasks_path=paths["tasks"],
        config_path=paths["config"],
        now=NOW,
        require_on_main=False,
    )
    assert prepared["commands"] == []
    assert prepared["family_ready"] == []
    log = json.loads(paths["log"].read_text(encoding="utf-8"))
    by_id = {row["task_id"]: row for row in log["entries"]}
    assert by_id["eng-20261219-07"]["agent_dispatched"] is True
    assert by_id["eng-20261220-02"]["status"] == "cancelled"


def test_sweep_reconciles_merged_and_parked_and_verifies(tmp_path: Path):
    paths = _paths(tmp_path)
    paths["config"].write_text(CONFIG_PATH.read_text(encoding="utf-8"), encoding="utf-8")
    paths["log"].write_text(
        json.dumps(
            {
                "entries": [
                    {
                        "id": "sh-merged",
                        "signature": "aaaa",
                        "workflow_file": "universe-filing-archive-pack.yml",
                        "action": "dispatch",
                        "task_id": "eng-20261218-02",
                        "status": "dispatched",
                        "merged": False,
                        "verify_result": None,
                        "at": "2026-12-18T22:11:22+00:00",
                        "signature_opened_at": "2026-12-18T22:11:22+00:00",
                    },
                    {
                        "id": "sh-parked",
                        "signature": "bbbb",
                        "workflow_file": "library-ingest-sprint-2.yml",
                        "action": "dispatch",
                        "task_id": "eng-20261218-01",
                        "status": "dispatched",
                        "merged": False,
                        "at": "2026-12-18T20:13:00+00:00",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    paths["tasks"].write_text(
        json.dumps(
            {
                "tasks": [
                    {
                        "id": "eng-20261218-02",
                        "status": "merged",
                        "pr_url": "https://github.com/jamiefuller320/value_investor/pull/1608",
                        "pr_number": 1608,
                        "merged_at": "2026-12-18T23:22:30+00:00",
                    },
                    {
                        "id": "eng-20261218-01",
                        "status": "parked",
                        "parked_reason": "workflow permission",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    def lookup(workflow_file: str):
        if workflow_file != "universe-filing-archive-pack.yml":
            return []
        return [
            {
                "run_id": "509999",
                "conclusion": "success",
                "created_at": "2026-12-19T04:00:00+00:00",
            }
        ]

    maintained = sweep_maintenance(
        log_path=paths["log"],
        tasks_path=paths["tasks"],
        config_path=paths["config"],
        now=datetime(2026, 12, 19, 6, 12, tzinfo=UTC),
        run_lookup=lookup,
    )
    assert maintained["reconciled_tasks"] == 2
    log = json.loads(paths["log"].read_text(encoding="utf-8"))
    by_id = {row["task_id"]: row for row in log["entries"]}
    assert by_id["eng-20261218-02"]["merged"] is True
    assert by_id["eng-20261218-02"]["pr_number"] == 1608
    assert by_id["eng-20261218-02"]["status"] == "verified"
    assert by_id["eng-20261218-02"]["verify_result"] == "pass"
    assert by_id["eng-20261218-01"]["status"] == "parked"


def test_missing_task_after_dispatch_is_a_failed_attempt(tmp_path: Path):
    paths = _paths(tmp_path)
    paths["config"].write_text(
        json.dumps({"max_dispatches_per_day": 1, "max_failed_fix_attempts": 5}),
        encoding="utf-8",
    )
    paths["log"].write_text(
        json.dumps(
            {
                "entries": [
                    {
                        "signature": "cccc",
                        "workflow_file": "import-ingest-crons.yml",
                        "action": "dispatch",
                        "task_id": "eng-20261219-01",
                        "status": "dispatched",
                        "at": "2026-12-18T06:12:10+00:00",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    paths["tasks"].write_text(json.dumps({"tasks": []}), encoding="utf-8")
    sweep_maintenance(
        log_path=paths["log"],
        tasks_path=paths["tasks"],
        config_path=paths["config"],
        now=NOW,
    )
    log = json.loads(paths["log"].read_text(encoding="utf-8"))
    row = log["entries"][0]
    assert row["status"] == "dispatch_failed"
    assert row["counts_as_failed_attempt"] is True
    assert log["summary"]["caps"]["dispatches_today"] == 0
    nxt = handle_event(
        workflow_file="eodhd-coverage-check.yml",
        conclusion="failure",
        log_text=CODE_LOG,
        run_id="92",
        log_path=paths["log"],
        tasks_path=paths["tasks"],
        config_path=paths["config"],
        now=NOW,
        data_dir=paths["data"],
    )
    assert nxt["action"] == "dispatch"
