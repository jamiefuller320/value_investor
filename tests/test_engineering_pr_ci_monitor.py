"""Engineering PR CI monitoring (ops finding + stuck classification helpers)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from value_investor.ops_monitor import (
    ENGINEERING_PR_CI_NOT_GREEN_TITLE,
    ENGINEERING_PR_CI_RED_ESCALATE_HOURS,
    check_engineering_pr_ci_not_green,
)
from value_investor.pr_green import PrGreenResult, UnifiedCheck
from value_investor.project_traffic import classify_stuck_prs
from value_investor.storage import write_json


def test_check_engineering_pr_ci_not_green_when_head_fails(tmp_path: Path, monkeypatch):
    tasks_path = tmp_path / "engineering_tasks.json"
    write_json(
        tasks_path,
        {
            "tasks": [
                {
                    "id": "eng-20261231-02",
                    "status": "pr_open",
                    "branch_name": "cursor/eng-20261231-02-1de3",
                }
            ]
        },
        compact=False,
    )
    open_prs = [
        {
            "number": 1830,
            "headRefName": "cursor/eng-20261231-02-1de3",
        }
    ]

    def fake_green(pr_number, *, repo=None, wait=False, **kwargs):
        assert pr_number == 1830
        return PrGreenResult(
            pr_number=pr_number,
            head_sha="abc",
            checks=[
                UnifiedCheck(name="validate", category="pass", url="", source="check_run"),
                UnifiedCheck(name="test (1)", category="fail", url="", source="check_run"),
            ],
        )

    monkeypatch.setattr("value_investor.pr_green.evaluate_pr_green", fake_green)
    findings = check_engineering_pr_ci_not_green(
        open_prs=open_prs,
        tasks_path=tasks_path,
        repo="org/repo",
        token="tok",
    )
    assert len(findings) == 1
    assert findings[0].title == ENGINEERING_PR_CI_NOT_GREEN_TITLE
    assert findings[0].severity == "warn"
    assert "eng-20261231-02" in findings[0].summary


def test_check_engineering_pr_ci_not_green_escalates_after_heal_closed_and_24h(
    tmp_path: Path, monkeypatch
):
    tasks_path = tmp_path / "engineering_tasks.json"
    old = datetime.now(UTC) - timedelta(hours=ENGINEERING_PR_CI_RED_ESCALATE_HOURS + 1)
    write_json(
        tasks_path,
        {
            "tasks": [
                {
                    "id": "eng-20261231-02",
                    "status": "pr_open",
                    "branch_name": "cursor/eng-20261231-02-1de3",
                    "evidence": {
                        "pr_ci_test_heal": {
                            "dispatched": True,
                            "head_sha": "abc",
                        }
                    },
                }
            ]
        },
        compact=False,
    )
    open_prs = [{"number": 1830, "headRefName": "cursor/eng-20261231-02-1de3"}]

    def fake_green(pr_number, *, repo=None, wait=False, **kwargs):
        return PrGreenResult(
            pr_number=pr_number,
            head_sha="abc",
            checks=[
                UnifiedCheck(name="test (1)", category="fail", url="", source="check_run"),
            ],
        )

    monkeypatch.setattr("value_investor.pr_green.evaluate_pr_green", fake_green)
    monkeypatch.setattr(
        "value_investor.engineering_recovery._pr_check_state",
        lambda pr_number, **kwargs: {
            "available": True,
            "head_sha": "abc",
            "earliest_required_failure_at": old,
        },
    )
    findings = check_engineering_pr_ci_not_green(
        open_prs=open_prs,
        tasks_path=tasks_path,
        repo="org/repo",
        token="tok",
    )
    assert findings[0].severity == "fail"
    assert "escalate" in findings[0].summary.lower()


def test_check_engineering_pr_ci_not_green_stays_warn_when_heal_ineligible_but_fresh(
    tmp_path: Path, monkeypatch
):
    tasks_path = tmp_path / "engineering_tasks.json"
    write_json(
        tasks_path,
        {
            "tasks": [
                {
                    "id": "eng-20261231-02",
                    "status": "pr_open",
                    "branch_name": "cursor/eng-20261231-02-1de3",
                    "evidence": {
                        "pr_ci_test_heal_skip": {
                            "reason": "fails_on_main",
                            "head_sha": "abc",
                        }
                    },
                }
            ]
        },
        compact=False,
    )
    open_prs = [{"number": 1830, "headRefName": "cursor/eng-20261231-02-1de3"}]
    monkeypatch.setattr(
        "value_investor.pr_green.evaluate_pr_green",
        lambda *a, **k: PrGreenResult(
            pr_number=1830,
            head_sha="abc",
            checks=[
                UnifiedCheck(name="test (1)", category="fail", url="", source="check_run"),
            ],
        ),
    )
    monkeypatch.setattr(
        "value_investor.engineering_recovery._pr_check_state",
        lambda pr_number, **kwargs: {
            "available": True,
            "head_sha": "abc",
            "earliest_required_failure_at": datetime.now(UTC) - timedelta(hours=1),
        },
    )
    findings = check_engineering_pr_ci_not_green(
        open_prs=open_prs,
        tasks_path=tasks_path,
        repo="org/repo",
        token="tok",
    )
    assert findings[0].severity == "warn"


def test_classify_stuck_prs_flags_partial_shard_failure(monkeypatch, tmp_path: Path):
    tasks_path = tmp_path / "engineering_tasks.json"
    write_json(tasks_path, {"tasks": []}, compact=False)

    monkeypatch.setattr(
        "value_investor.project_traffic._checks_failed_for_pr",
        lambda pr_number, **kwargs: {
            "available": True,
            "all_failed": False,
            "ci_red": True,
            "any_success": True,
            "failed_check_names": ["test (1)"],
            "latest_check_at": datetime.now(UTC) - timedelta(hours=1),
        },
    )
    monkeypatch.setattr(
        "value_investor.project_traffic._enrich_pr_merge_state",
        lambda row, **kwargs: row,
    )
    stuck = classify_stuck_prs(
        [
            {
                "number": 42,
                "title": "partial red",
                "headRefName": "cursor/eng-20261231-02-1de3",
                "mergeable": True,
            }
        ],
        tasks_path=tasks_path,
        now=datetime.now(UTC),
        policy={"monitor_cursor_prs": True, "min_fail_age_minutes": 0},
    )
    assert len(stuck) == 1
    assert stuck[0].number == 42
    assert "ci_failing" in stuck[0].reasons
