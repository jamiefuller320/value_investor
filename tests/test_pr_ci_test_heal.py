"""pr_ci_test_heal narrow dispatch helpers."""

from __future__ import annotations

from pathlib import Path

from value_investor.ci_pr_autofix import (
    PrCiDiagnosis,
    plan_pr_ci_test_heal_dispatch,
    record_ci_autofix_pr_fix_occasion,
    should_dispatch_project_traffic_after_no_autofix,
)
from value_investor.pr_ci_test_heal import (
    docs_write_guard_paths_all_on_main,
    eligible_pr_ci_test_heal,
    pytest_failures_all_on_main,
    pytest_failures_also_fail_on_main,
    pytest_failures_test_only,
)
from value_investor.pr_fix_occasions import SOURCE_CI_AUTOFIX, load_pr_fix_occasions
from value_investor.storage import write_json


def test_pytest_failures_test_only():
    assert pytest_failures_test_only([{"test_path": "tests/test_foo.py", "test_name": "t"}])
    assert not pytest_failures_test_only([{"test_path": "src/foo.py", "test_name": ""}])


def test_eligible_pr_ci_test_heal(tmp_path: Path):
    tasks_path = tmp_path / "engineering_tasks.json"
    write_json(
        tasks_path,
        {
            "tasks": [
                {
                    "id": "eng-20261231-02",
                    "status": "pr_open",
                    "branch_name": "cursor/eng-20261231-02-1de3",
                    "allowed_paths": ["src/x.py"],
                }
            ]
        },
        compact=False,
    )
    ok, reason, task_id = eligible_pr_ci_test_heal(
        branch="cursor/eng-20261231-02-1de3",
        diagnosis_kinds=["pytest"],
        pytest_failures=[{"test_path": "tests/test_foo.py", "test_name": "t"}],
        tasks_path=tasks_path,
    )
    assert ok and task_id == "eng-20261231-02"


def test_record_ci_autofix_and_traffic_dispatch(tmp_path: Path):
    log_path = tmp_path / "pr_fix_occasions.json"
    diag = PrCiDiagnosis(
        kinds=["pytest"],
        branch="cursor/eng-20261231-02-1de3",
        engineering_task_id="eng-20261231-02",
        pytest_failures=[{"test_path": "tests/test_foo.py", "test_name": "t"}],
    )
    assert should_dispatch_project_traffic_after_no_autofix(diagnosis=diag, followup=None)
    record_ci_autofix_pr_fix_occasion(
        diagnosis=diag,
        followup=None,
        pr_number=99,
        branch=diag.branch,
        path=log_path,
    )
    payload = load_pr_fix_occasions(log_path)
    assert payload["occasions"][0]["source"] == SOURCE_CI_AUTOFIX
    assert payload["occasions"][0]["pr_number"] == 99


def test_plan_pr_ci_test_heal_dispatch(tmp_path: Path):
    tasks_path = tmp_path / "engineering_tasks.json"
    write_json(
        tasks_path,
        {
            "tasks": [
                {
                    "id": "eng-20261231-02",
                    "status": "pr_open",
                    "branch_name": "cursor/eng-20261231-02-1de3",
                    "allowed_paths": ["src/value_investor/foo.py"],
                }
            ]
        },
        compact=False,
    )
    diag = PrCiDiagnosis(
        kinds=["pytest"],
        branch="cursor/eng-20261231-02-1de3",
        pytest_failures=[{"test_path": "tests/test_foo.py", "test_name": "t"}],
    )
    plan = plan_pr_ci_test_heal_dispatch(
        branch=diag.branch,
        diagnosis=diag,
        head_sha="abc",
        tasks_path=tasks_path,
    )
    assert plan["dispatch_engineering_agent"] is True
    assert plan["task_id"] == "eng-20261231-02"


def test_pytest_failures_all_on_main():
    failures = [{"test_path": "tests/test_foo.py", "test_name": "t"}]
    assert pytest_failures_all_on_main(failures, {"tests/test_foo.py::t", "tests/test_bar.py::u"})
    assert not pytest_failures_all_on_main(failures, {"tests/test_bar.py::u"})


def test_plan_skips_heal_when_failures_on_main(tmp_path: Path, monkeypatch):
    tasks_path = tmp_path / "engineering_tasks.json"
    write_json(
        tasks_path,
        {
            "tasks": [
                {
                    "id": "eng-20261231-02",
                    "status": "pr_open",
                    "branch_name": "cursor/eng-20261231-02-1de3",
                    "allowed_paths": ["src/x.py"],
                }
            ]
        },
        compact=False,
    )
    diag = PrCiDiagnosis(
        kinds=["pytest"],
        branch="cursor/eng-20261231-02-1de3",
        pytest_failures=[
            {"test_path": "tests/test_midcap.py", "test_name": "test_timebomb"},
        ],
    )
    monkeypatch.setattr(
        "value_investor.pr_ci_test_heal.pytest_failures_also_fail_on_main",
        lambda *a, **k: (True, "fails_on_main"),
    )
    plan = plan_pr_ci_test_heal_dispatch(
        branch=diag.branch,
        diagnosis=diag,
        head_sha="abc",
        tasks_path=tasks_path,
    )
    assert plan["eligible"] is False
    assert plan["reason"] == "fails_on_main"
    assert plan["dispatch_engineering_agent"] is False


def test_docs_write_guard_paths_all_on_main():
    paths = ["docs/data/ingest_backlog.json"]
    assert docs_write_guard_paths_all_on_main(paths, {"docs/data/ingest_backlog.json"})
    assert not docs_write_guard_paths_all_on_main(paths, {"docs/data/latest.json"})


def test_plan_skips_heal_when_docs_write_guard_on_main(tmp_path: Path, monkeypatch):
    tasks_path = tmp_path / "engineering_tasks.json"
    write_json(
        tasks_path,
        {
            "tasks": [
                {
                    "id": "eng-20261231-02",
                    "status": "pr_open",
                    "branch_name": "cursor/eng-20261231-02-1de3",
                    "allowed_paths": ["src/x.py"],
                }
            ]
        },
        compact=False,
    )
    diag = PrCiDiagnosis(
        kinds=["docs_write_guard"],
        branch="cursor/eng-20261231-02-1de3",
        docs_write_guard_paths=["docs/data/ingest_backlog.json"],
    )
    monkeypatch.setattr(
        "value_investor.pr_ci_test_heal.docs_write_guard_also_fail_on_main",
        lambda *a, **k: (True, "fails_on_main"),
    )
    plan = plan_pr_ci_test_heal_dispatch(
        branch=diag.branch,
        diagnosis=diag,
        head_sha="abc",
        tasks_path=tasks_path,
    )
    assert plan["reason"] == "fails_on_main"
    assert plan["dispatch_engineering_agent"] is False


def test_pytest_failures_also_fail_on_main_with_injected_ids():
    failures = [{"test_path": "tests/a.py", "test_name": "t"}]
    skip, reason = pytest_failures_also_fail_on_main(failures, main_node_ids={"tests/a.py::t"})
    assert skip and reason == "fails_on_main"
    skip2, _ = pytest_failures_also_fail_on_main(failures, main_node_ids=set())
    assert not skip2
