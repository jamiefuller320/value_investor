"""Event-driven red-PR triage triggers and main task snapshot for heal."""

from __future__ import annotations

from pathlib import Path

from value_investor.ci_pr_autofix import (
    PrCiDiagnosis,
    plan_pr_ci_test_heal_dispatch,
    should_dispatch_red_pr_triage_after_no_autofix,
)
from value_investor.engineering_queue import IN_FLIGHT_STATUS
from value_investor.red_pr_triage_trigger import heal_already_recorded_for_head
from value_investor.red_prs_triage import run_red_prs_triage
from value_investor.storage import write_json


def test_should_dispatch_red_pr_triage_only_when_heal_not_dispatched():
    assert should_dispatch_red_pr_triage_after_no_autofix(
        plan={"dispatch_engineering_agent": False}
    )
    assert not should_dispatch_red_pr_triage_after_no_autofix(
        plan={"dispatch_engineering_agent": True}
    )


def test_heal_already_recorded_for_head(tmp_path: Path):
    tasks_path = tmp_path / "engineering_tasks.json"
    write_json(
        tasks_path,
        {
            "tasks": [
                {
                    "id": "eng-20270102-04",
                    "status": IN_FLIGHT_STATUS,
                    "branch_name": "cursor/eng-20270102-04-1de3",
                    "evidence": {
                        "pr_ci_test_heal": {
                            "dispatched": True,
                            "head_sha": "abc123",
                        }
                    },
                }
            ]
        },
    )
    assert heal_already_recorded_for_head(
        branch="cursor/eng-20270102-04-1de3",
        head_sha="abc123",
        tasks_path=tasks_path,
    )
    assert not heal_already_recorded_for_head(
        branch="cursor/eng-20270102-04-1de3",
        head_sha="other",
        tasks_path=tasks_path,
    )


def test_plan_pr_ci_test_heal_uses_main_task_status(tmp_path: Path, monkeypatch):
    main_tasks = tmp_path / "main_tasks.json"
    pr_tasks = tmp_path / "pr_tasks.json"
    write_json(
        main_tasks,
        {
            "tasks": [
                {
                    "id": "eng-20270102-04",
                    "status": IN_FLIGHT_STATUS,
                    "branch_name": "cursor/eng-20270102-04-1de3",
                    "allowed_paths": ["src/foo.py"],
                }
            ]
        },
    )
    write_json(
        pr_tasks,
        {
            "tasks": [
                {
                    "id": "eng-20270102-04",
                    "status": "open",
                    "branch_name": "cursor/eng-20270102-04-1de3",
                    "allowed_paths": ["src/foo.py"],
                }
            ]
        },
    )
    diag = PrCiDiagnosis(
        kinds=["pytest"],
        branch="cursor/eng-20270102-04-1de3",
        pytest_failures=[
            {"test_path": "tests/test_foo.py", "node_id": "tests/test_foo.py::test_x"}
        ],
    )
    monkeypatch.setattr(
        "value_investor.pr_ci_test_heal.pytest_failures_also_fail_on_main",
        lambda *a, **k: (False, "ok"),
    )
    plan_main = plan_pr_ci_test_heal_dispatch(
        branch="cursor/eng-20270102-04-1de3",
        diagnosis=diag,
        head_sha="deadbeef",
        tasks_path=main_tasks,
    )
    plan_pr = plan_pr_ci_test_heal_dispatch(
        branch="cursor/eng-20270102-04-1de3",
        diagnosis=diag,
        head_sha="deadbeef",
        tasks_path=pr_tasks,
    )
    assert plan_main.get("eligible") is True
    assert plan_pr.get("eligible") is False
    assert plan_pr.get("reason") == "no_pr_open_task"


def test_run_red_prs_triage_filters_pr_numbers(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(
        "value_investor.red_prs_triage.evaluate_pr_green",
        lambda pr_number, **k: type(
            "R",
            (),
            {
                "is_green": False,
                "failing_checks": [type("C", (), {"name": "test (0)"})()],
                "head_sha": "sha1",
            },
        )(),
    )
    monkeypatch.setattr(
        "value_investor.red_prs_triage.fetch_latest_failed_ci_context",
        lambda branch: ("log", "", 1),
    )
    monkeypatch.setattr(
        "value_investor.red_prs_triage.diagnose_pr_ci_failure",
        lambda **k: PrCiDiagnosis(kinds=["pytest"], branch=k.get("branch", "")),
    )
    monkeypatch.setattr(
        "value_investor.red_prs_triage.assess_no_autofix_followup",
        lambda **k: type("F", (), {"action": "none", "implementable": False})(),
    )
    monkeypatch.setattr("value_investor.red_prs_triage._list_pr_comments", lambda *a, **k: [])
    open_prs = [
        {"number": 1, "headRefName": "cursor/a-bf36"},
        {"number": 2, "headRefName": "cursor/b-bf36"},
    ]
    report = run_red_prs_triage(
        open_prs=open_prs,
        tasks_path=tmp_path / "tasks.json",
        apply=False,
        only_pr_numbers=frozenset({2}),
    )
    assert report.red_count == 1
    assert report.rows[0].pr_number == 2
