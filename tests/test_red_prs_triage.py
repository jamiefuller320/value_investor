"""Red PRs triage classifier and action lanes."""

from __future__ import annotations

from pathlib import Path

from value_investor.ci_pr_autofix import PrCiDiagnosis, diagnose_pr_ci_failure
from value_investor.red_prs_triage import (
    _draft_main_ci_fix_if_needed,
    classify_why_not_autofixed,
    decide_lane,
    flake_rerun_may_run,
    format_propose_comment,
    heal_dispatch_plan_readonly,
    record_flake_rerun,
    run_red_prs_triage,
    triage_red_pull_request,
)
from value_investor.storage import write_json


def test_classify_autofix_declined_from_comment_state():
    diagnosis = PrCiDiagnosis(kinds=["pytest"], branch="cursor/foo-bf36", pytest_failures=[])
    why, detail = classify_why_not_autofixed(
        branch="cursor/foo-bf36",
        head_sha="abc123",
        diagnosis=diagnosis,
        followup_action="none",
        followup_implementable=False,
        autofix_state="declined",
        task_row=None,
        traffic_can_fix=True,
        traffic_skip_reason="ok",
        run_attempt=1,
        is_engineering=False,
    )
    assert why == "autofix_declined"
    assert "pytest" in detail


def test_classify_heal_dispatched_still_red_from_evidence():
    diagnosis = PrCiDiagnosis(kinds=["pytest"], branch="cursor/eng-20270101-01-1de3")
    task_row = {
        "evidence": {
            "pr_ci_test_heal": {"dispatched": True, "head_sha": "deadbeef"},
        }
    }
    why, _ = classify_why_not_autofixed(
        branch="cursor/eng-20270101-01-1de3",
        head_sha="deadbeef",
        diagnosis=diagnosis,
        followup_action="none",
        followup_implementable=False,
        autofix_state="declined",
        task_row=task_row,
        traffic_can_fix=True,
        traffic_skip_reason="ok",
        run_attempt=1,
        is_engineering=True,
    )
    assert why == "heal_dispatched_still_red"


def test_decide_lane_initiate_for_flake_rerun():
    assert (
        decide_lane(
            branch="cursor/eng-20270101-01-1de3",
            why="flaky_suspected",
            followup_action="rerun_failed_ci",
            followup_implementable=True,
            heal_plan={},
            is_engineering=True,
        )
        == "initiate"
    )


def test_decide_lane_propose_for_non_engineering():
    assert (
        decide_lane(
            branch="cursor/feature-bf36",
            why="non_engineering_branch",
            followup_action="none",
            followup_implementable=False,
            heal_plan={},
            is_engineering=False,
        )
        == "propose"
    )


def test_format_propose_comment_includes_head_sha():
    diagnosis = diagnose_pr_ci_failure(
        branch="cursor/feature-bf36",
        log_text="FAILED tests/test_foo.py::test_bar\n",
    )
    body, files = format_propose_comment(
        head_sha="abc123def456",
        diagnosis=diagnosis,
        failing_checks=["test (1)"],
        why="autofix_declined",
        why_detail="ci-pr-autofix declined",
    )
    assert "Red PR triage (ops-monitor)" in body
    assert "abc123def456" in body
    assert files


def test_heal_dispatch_plan_readonly_not_engineering(tmp_path: Path):
    write_json(tmp_path / "engineering_tasks.json", {"tasks": []}, compact=False)
    plan = heal_dispatch_plan_readonly(
        branch="cursor/feature-bf36",
        diagnosis=PrCiDiagnosis(kinds=["pytest"], branch="cursor/feature-bf36"),
        head_sha="abc",
        task_row=None,
        tasks_path=tmp_path / "engineering_tasks.json",
    )
    assert plan["eligible"] is False
    assert plan["reason"] == "not_engineering_branch"


def test_run_red_prs_triage_classifies_red_pr(tmp_path: Path, monkeypatch):
    tasks_path = tmp_path / "engineering_tasks.json"
    write_json(tasks_path, {"tasks": []}, compact=False)
    open_prs = [
        {
            "number": 99,
            "headRefName": "cursor/feature-bf36",
            "draft": False,
        }
    ]

    def fake_green(pr_number, **kwargs):
        from value_investor.pr_green import PrGreenResult, UnifiedCheck

        return PrGreenResult(
            pr_number=pr_number,
            head_sha="sha99",
            checks=[
                UnifiedCheck(name="test (1)", category="fail", url="", source="check_run"),
            ],
        )

    monkeypatch.setattr("value_investor.red_prs_triage.evaluate_pr_green", fake_green)
    monkeypatch.setattr(
        "value_investor.red_prs_triage.fetch_latest_failed_ci_context",
        lambda branch: ("FAILED tests/test_x.py::test_y\n", "", 1),
    )
    monkeypatch.setattr(
        "value_investor.red_prs_triage._list_pr_comments",
        lambda *a, **k: [
            {"body": "## CI monitoring\n\nCI failed and **no automatic fix** was applied."}
        ],
    )

    report = run_red_prs_triage(
        open_prs=open_prs,
        tasks_path=tasks_path,
        repo="org/repo",
        token="tok",
        apply=False,
    )
    assert report.red_count == 1
    row = report.rows[0]
    assert row.pr_number == 99
    assert row.why_not_autofixed in {"autofix_declined", "heal_skipped", "non_engineering_branch"}
    assert row.lane == "propose"


def test_flake_rerun_may_run_once_per_head():
    store: dict = {"flake_reruns": {}}
    assert flake_rerun_may_run(run_attempt=1, store=store, pr_number=9, head_sha="abc") is True
    record_flake_rerun(store, pr_number=9, head_sha="abc", run_id="123")
    assert flake_rerun_may_run(run_attempt=1, store=store, pr_number=9, head_sha="abc") is False
    assert flake_rerun_may_run(run_attempt=2, store=store, pr_number=9, head_sha="def") is False


def test_flake_rerun_not_dispatched_twice_on_apply(tmp_path: Path, monkeypatch):
    tasks_path = tmp_path / "engineering_tasks.json"
    data_dir = tmp_path
    write_json(tasks_path, {"tasks": []}, compact=False)
    pr = {"number": 50, "headRefName": "cursor/eng-20270101-01-1de3", "draft": False}
    reruns: list[str] = []

    def fake_green(pr_number, **kwargs):
        from value_investor.pr_green import PrGreenResult, UnifiedCheck

        return PrGreenResult(
            pr_number=pr_number,
            head_sha="head50",
            checks=[UnifiedCheck(name="test (1)", category="fail", url="", source="check_run")],
        )

    live_fetch_log = (
        "FAILED tests/test_foo.py::test_has_fetchable_ir\nassert None is not None\nURLError\n"
    )
    monkeypatch.setattr("value_investor.red_prs_triage.evaluate_pr_green", fake_green)
    monkeypatch.setattr(
        "value_investor.red_prs_triage.fetch_latest_failed_ci_context",
        lambda branch: (live_fetch_log, "", 1),
    )
    monkeypatch.setattr(
        "value_investor.red_prs_triage._list_pr_comments",
        lambda *a, **k: [{"body": "## CI monitoring\nno automatic fix"}],
    )
    monkeypatch.setattr(
        "value_investor.red_prs_triage._latest_failed_ci_run_id",
        lambda branch: ("999", 1),
    )
    monkeypatch.setattr(
        "value_investor.red_prs_triage._rerun_failed_ci_run",
        lambda run_id: (reruns.append(run_id) or True, "ok"),
    )
    monkeypatch.setattr("value_investor.red_prs_triage.post_pr_comment", lambda **k: (True, "ok"))

    row1 = triage_red_pull_request(
        pr,
        tasks_path=tasks_path,
        data_dir=data_dir,
        repo="org/repo",
        token="tok",
        apply=True,
    )
    assert row1 is not None
    assert reruns == ["999"]
    row2 = triage_red_pull_request(
        pr,
        tasks_path=tasks_path,
        data_dir=data_dir,
        repo="org/repo",
        token="tok",
        apply=True,
    )
    assert row2 is not None
    assert reruns == ["999"]
    assert row2.lane == "propose"


def test_fails_on_main_dispatches_queue_only_when_newly_drafted(tmp_path: Path, monkeypatch):
    tasks_path = tmp_path / "engineering_tasks.json"
    write_json(
        tasks_path,
        {
            "tasks": [
                {
                    "id": "eng-20270101-99",
                    "status": "open",
                    "source": "ci_failure",
                    "title": "CI fix: tests/test_x.py",
                }
            ]
        },
        compact=False,
    )
    diagnosis = PrCiDiagnosis(
        kinds=["pytest"],
        branch="cursor/eng-20270101-01-1de3",
        pytest_failures=[{"test_path": "tests/test_x.py", "test_name": "test_y"}],
    )
    dispatched: list[str] = []
    monkeypatch.setattr(
        "value_investor.ops_monitor.dispatch_workflow",
        lambda wf, **k: dispatched.append(wf),
    )
    ids, drafted = _draft_main_ci_fix_if_needed(
        diagnosis,
        tasks_path=tasks_path,
        apply=True,
        repo="org/repo",
        token="tok",
    )
    assert ids == ["eng-20270101-99"]
    assert drafted is False
    assert dispatched == []


def test_run_red_prs_triage_fetches_open_prs_when_none(tmp_path: Path, monkeypatch):
    tasks_path = tmp_path / "engineering_tasks.json"
    write_json(tasks_path, {"tasks": []}, compact=False)
    fetched: list[str] = []

    def fake_list(*, repo, token):
        fetched.append(repo)
        return []

    monkeypatch.setattr("value_investor.ops_monitor.list_open_pull_requests", fake_list)
    report = run_red_prs_triage(
        open_prs=None,
        tasks_path=tasks_path,
        repo="org/repo",
        token="tok",
        apply=False,
    )
    assert report.red_count == 0
    assert fetched == ["org/repo"]


def test_autofix_declined_becomes_heal_skipped_when_heal_ineligible(tmp_path: Path, monkeypatch):
    tasks_path = tmp_path / "engineering_tasks.json"
    branch = "cursor/eng-20270102-04-1de3"
    write_json(
        tasks_path,
        {
            "tasks": [
                {
                    "id": "eng-20270102-04",
                    "status": "pr_open",
                    "branch_name": branch,
                    "allowed_paths": ["src/foo.py"],
                }
            ]
        },
        compact=False,
    )
    pr = {"number": 1850, "headRefName": branch, "draft": False}
    log = (
        "FAILED tests/test_research_overlay_refresh.py::test_ingest_publish_hook\n"
        "AssertionError: expected once\n"
    )

    def fake_green(pr_number, **kwargs):
        from value_investor.pr_green import PrGreenResult, UnifiedCheck

        return PrGreenResult(
            pr_number=pr_number,
            head_sha="a3244b4",
            checks=[UnifiedCheck(name="test (1)", category="fail", url="", source="check_run")],
        )

    monkeypatch.setattr("value_investor.red_prs_triage.evaluate_pr_green", fake_green)
    monkeypatch.setattr(
        "value_investor.red_prs_triage.fetch_latest_failed_ci_context",
        lambda branch: (log, "diff", 1),
    )
    monkeypatch.setattr(
        "value_investor.red_prs_triage._list_pr_comments",
        lambda *a, **k: [
            {"body": "## CI monitoring\nCI failed and **no automatic fix** was applied."}
        ],
    )
    monkeypatch.setattr(
        "value_investor.red_prs_triage.heal_dispatch_plan_readonly",
        lambda **k: {
            "eligible": False,
            "reason": "no_pr_open_task",
            "dispatch_engineering_agent": False,
        },
    )

    row = triage_red_pull_request(
        pr,
        tasks_path=tasks_path,
        repo="org/repo",
        token="tok",
        apply=False,
    )
    assert row is not None
    assert row.why_not_autofixed == "heal_skipped"
    assert "no_pr_open_task" in row.why_detail
    assert row.lane == "propose"


def test_engineering_pytest_heal_initiate_lane(tmp_path: Path, monkeypatch):
    tasks_path = tmp_path / "engineering_tasks.json"
    branch = "cursor/eng-20270102-04-1de3"
    write_json(
        tasks_path,
        {
            "tasks": [
                {
                    "id": "eng-20270102-04",
                    "status": "pr_open",
                    "branch_name": branch,
                    "allowed_paths": ["src/value_investor/research/overlay_refresh.py"],
                }
            ]
        },
        compact=False,
    )
    pr = {"number": 1850, "headRefName": branch, "draft": False}
    log = (
        "FAILED tests/test_research_overlay_refresh.py::test_ingest_publish_hook\n"
        "AssertionError: Expected mock to have been called once.\n"
    )

    def fake_green(pr_number, **kwargs):
        from value_investor.pr_green import PrGreenResult, UnifiedCheck

        return PrGreenResult(
            pr_number=pr_number,
            head_sha="a3244b4",
            checks=[UnifiedCheck(name="test (1)", category="fail", url="", source="check_run")],
        )

    monkeypatch.setattr("value_investor.red_prs_triage.evaluate_pr_green", fake_green)
    monkeypatch.setattr(
        "value_investor.red_prs_triage.fetch_latest_failed_ci_context",
        lambda branch: (log, "", 1),
    )
    monkeypatch.setattr(
        "value_investor.red_prs_triage._list_pr_comments",
        lambda *a, **k: [{"body": "## CI monitoring\n**no automatic fix** pytest"}],
    )
    monkeypatch.setattr(
        "value_investor.pr_ci_test_heal.pytest_failures_also_fail_on_main",
        lambda *a, **k: (False, "pr_specific_failures"),
    )

    row = triage_red_pull_request(
        pr,
        tasks_path=tasks_path,
        repo="org/repo",
        token="tok",
        apply=False,
    )
    assert row is not None
    assert row.lane == "initiate"
    assert row.why_not_autofixed == "autofix_declined"


def test_triage_skips_green_pr(tmp_path: Path, monkeypatch):
    tasks_path = tmp_path / "engineering_tasks.json"
    write_json(tasks_path, {"tasks": []}, compact=False)

    def fake_green(pr_number, **kwargs):
        from value_investor.pr_green import PrGreenResult

        return PrGreenResult(pr_number=pr_number, head_sha="ok", checks=[])

    monkeypatch.setattr("value_investor.red_prs_triage.evaluate_pr_green", fake_green)
    row = triage_red_pull_request(
        {"number": 1, "headRefName": "cursor/eng-20270101-01-1de3"},
        tasks_path=tasks_path,
        repo="org/repo",
        token="tok",
        apply=False,
    )
    assert row is None
