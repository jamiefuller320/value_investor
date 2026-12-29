"""Tests for authoritative PR green checks."""

from __future__ import annotations

from typing import Any

import pytest

from value_investor.pr_green import (
    CI_WORKFLOW_NAME,
    DEFAULT_EXPECTED_PR_JOB_CHECKS,
    EXIT_GREEN,
    EXIT_NOT_GREEN,
    EXIT_PENDING,
    PrGreenResult,
    UnifiedCheck,
    assess_ci_coverage,
    evaluate_pr_green,
    fetch_checks_for_sha,
    fetch_pr_head_sha,
    format_pr_green_output,
)


def _ci_run(*, status: str = "completed", conclusion: str = "success") -> dict[str, Any]:
    return {"name": CI_WORKFLOW_NAME, "status": status, "conclusion": conclusion}


def _required_success_pages(
    *,
    extra: list[dict[str, Any]] | None = None,
    overrides: dict[str, dict[str, Any]] | None = None,
) -> dict[int, list[dict[str, Any]]]:
    rows: list[dict[str, Any]] = []
    for name in sorted(DEFAULT_EXPECTED_PR_JOB_CHECKS):
        row = overrides.get(name) if overrides else None
        if row is None:
            row = {"name": name, "status": "completed", "conclusion": "success"}
        rows.append(row)
    if extra:
        rows.extend(extra)
    return {1: rows}


def _make_gh(
    *,
    head_sha: str = "a" * 40,
    head_sha_sequence: list[str] | None = None,
    check_pages: dict[int, list[dict[str, Any]]] | None = None,
    status_pages: dict[int, list[dict[str, Any]]] | None = None,
    workflow_runs: list[dict[str, Any]] | None = None,
) -> Any:
    heads = list(head_sha_sequence or [head_sha])
    pull_index = {"i": 0}
    runs = workflow_runs
    if runs is None and check_pages is not None:
        runs = [_ci_run()]

    def gh_api(path: str, *, paginate: bool = False) -> Any:
        if "/pulls/" in path:
            idx = min(pull_index["i"], len(heads) - 1)
            pull_index["i"] += 1
            return {"head": {"sha": heads[idx]}}
        if "actions/runs" in path:
            return {"workflow_runs": runs if runs is not None else []}
        if "/check-runs" in path:
            page = 1
            if "page=" in path:
                page = int(path.rsplit("page=", 1)[-1])
            return {"check_runs": (check_pages or {}).get(page, [])}
        if "/statuses" in path:
            page = 1
            if "page=" in path:
                page = int(path.rsplit("page=", 1)[-1])
            return (status_pages or {}).get(page, [])
        raise AssertionError(f"unexpected path: {path}")

    return gh_api


def test_fetch_pr_head_sha():
    sha = fetch_pr_head_sha(42, repo="o/r", gh_api=_make_gh(head_sha="b" * 40))
    assert sha == "b" * 40


def test_stale_head_different_sha():
    gh = _make_gh(
        head_sha="c" * 40,
        check_pages={1: [{"name": "validate", "status": "completed", "conclusion": "success"}]},
        workflow_runs=[],
    )
    checks = fetch_checks_for_sha("c" * 40, repo="o/r", gh_api=gh)
    assert len(checks) == 1
    assert checks[0].category == "pass"


def test_pending_check_not_green():
    gh = _make_gh(
        check_pages=_required_success_pages(
            overrides={
                "validate": {"name": "validate", "status": "in_progress", "conclusion": None}
            }
        ),
    )
    result = evaluate_pr_green(1, repo="o/r", gh_api=gh, min_settle_seconds=0)
    assert result.exit_code == EXIT_PENDING
    assert result.verdict_line().startswith("NOT GREEN")
    assert result.pending_checks[0].name == "validate"


def test_one_failure_among_many():
    gh = _make_gh(
        check_pages=_required_success_pages(
            overrides={
                "validate": {
                    "name": "validate",
                    "status": "completed",
                    "conclusion": "failure",
                    "details_url": "https://example.com/run/1",
                }
            }
        ),
        status_pages={
            1: [{"context": "legacy/lint", "state": "success", "target_url": "https://ex/2"}],
        },
    )
    result = evaluate_pr_green(9, repo="o/r", gh_api=gh, min_settle_seconds=0)
    assert result.exit_code == EXIT_NOT_GREEN
    assert len(result.failing_checks) == 1
    output = format_pr_green_output(result)
    assert "fail: validate https://example.com/run/1" in output


@pytest.mark.parametrize(
    "conclusion",
    [
        "cancelled",
        "timed_out",
        "action_required",
        "stale",
        "startup_failure",
    ],
)
def test_non_success_conclusions_are_not_green(conclusion: str):
    gh = _make_gh(
        check_pages=_required_success_pages(
            extra=[
                {
                    "name": f"check-{conclusion}",
                    "status": "completed",
                    "conclusion": conclusion,
                }
            ]
        ),
    )
    result = evaluate_pr_green(4, repo="o/r", gh_api=gh, min_settle_seconds=0)
    assert result.exit_code == EXIT_NOT_GREEN
    assert not result.is_green
    assert any(
        row.name == f"check-{conclusion}" and row.category == "fail" for row in result.checks
    )


def test_skipped_and_neutral_count_as_pass():
    gh = _make_gh(
        check_pages=_required_success_pages(
            overrides={
                "test (0)": {"name": "test (0)", "status": "completed", "conclusion": "skipped"},
                "test (1)": {"name": "test (1)", "status": "completed", "conclusion": "neutral"},
            }
        ),
    )
    result = evaluate_pr_green(3, repo="o/r", gh_api=gh, min_settle_seconds=0)
    assert result.is_green
    assert result.verdict_line() == f"GREEN {'a' * 40} 6/6"


def test_check_runs_pagination():
    gh = _make_gh(
        check_pages={
            1: [
                {"name": f"job-{i}", "status": "completed", "conclusion": "success"}
                for i in range(100)
            ],
            2: [{"name": "job-last", "status": "completed", "conclusion": "success"}],
        },
        workflow_runs=[],
    )
    checks = fetch_checks_for_sha("a" * 40, repo="o/r", gh_api=gh)
    assert len(checks) == 101


def test_just_pushed_one_quick_check_is_not_green():
    """Regression: do not GREEN on the first fast check before CI registers."""
    gh = _make_gh(
        check_pages={
            1: [
                {
                    "name": "verify-observer",
                    "status": "completed",
                    "conclusion": "skipped",
                }
            ]
        },
        workflow_runs=[],
    )
    result = evaluate_pr_green(2, repo="o/r", gh_api=gh, min_settle_seconds=0, wait=False)
    assert not result.is_green
    assert result.exit_code == EXIT_PENDING
    assert any("no CI workflow" in note for note in result.coverage_notes)


def test_assess_ci_coverage_rejects_active_workflow_run():
    checks = [
        UnifiedCheck(name, "pass", "", "check_run") for name in DEFAULT_EXPECTED_PR_JOB_CHECKS
    ]
    ready, notes = assess_ci_coverage(
        checks,
        [_ci_run(status="in_progress", conclusion=None)],
        settle_ok=True,
    )
    assert not ready
    assert any("active" in note for note in notes)


def test_wait_until_green():
    poll_calls: list[float] = []
    state: dict[str, Any] = {
        "pages": {1: [{"name": "validate", "status": "queued", "conclusion": None}]},
        "runs": [],
    }

    class Clock:
        value = 100.0

        @classmethod
        def monotonic(cls) -> float:
            return cls.value

    def fake_sleep(seconds: float) -> None:
        poll_calls.append(seconds)
        Clock.value += seconds
        state["pages"] = _required_success_pages()
        state["runs"] = [_ci_run()]

    def gh_api(path: str, *, paginate: bool = False) -> Any:
        if "/pulls/" in path:
            return {"head": {"sha": "a" * 40}}
        if "actions/runs" in path:
            return {"workflow_runs": state["runs"]}
        if "/check-runs" in path:
            return {"check_runs": state["pages"].get(1, [])}
        if "/statuses" in path:
            return []
        raise AssertionError(path)

    result = evaluate_pr_green(
        5,
        repo="o/r",
        gh_api=gh_api,
        wait=True,
        timeout_seconds=60,
        poll_interval_seconds=10,
        min_settle_seconds=0,
        sleep_fn=fake_sleep,
        monotonic_fn=Clock.monotonic,
    )
    assert result.exit_code == EXIT_GREEN
    assert poll_calls


def test_wait_detects_head_move():
    class Clock:
        value = 200.0

        @classmethod
        def monotonic(cls) -> float:
            return cls.value

    def fake_sleep(seconds: float) -> None:
        Clock.value += seconds

    old_sha = "d" * 40
    new_sha = "e" * 40
    pull_calls = {"n": 0}

    def gh_api(path: str, *, paginate: bool = False) -> Any:
        if "/pulls/" in path:
            pull_calls["n"] += 1
            return {"head": {"sha": old_sha if pull_calls["n"] == 1 else new_sha}}
        if "actions/runs" in path:
            return {"workflow_runs": [_ci_run()]}
        if "/check-runs" in path:
            if pull_calls["n"] <= 1:
                return {
                    "check_runs": [
                        {"name": "validate", "status": "in_progress", "conclusion": None}
                    ]
                }
            return {"check_runs": _required_success_pages()[1]}
        if "/statuses" in path:
            return []
        raise AssertionError(path)

    result = evaluate_pr_green(
        7,
        repo="o/r",
        gh_api=gh_api,
        wait=True,
        timeout_seconds=120,
        poll_interval_seconds=5,
        min_settle_seconds=0,
        sleep_fn=fake_sleep,
        monotonic_fn=Clock.monotonic,
    )
    assert result.head_moved is True
    assert result.head_sha == new_sha
    assert result.is_green
    assert "head moved during wait" in format_pr_green_output(result)


def test_wait_timeout_pending():
    class Clock:
        value = 0.0

        @classmethod
        def monotonic(cls) -> float:
            return cls.value

    def fake_sleep(seconds: float) -> None:
        Clock.value += seconds

    gh = _make_gh(
        check_pages={1: [{"name": "slow", "status": "in_progress", "conclusion": None}]},
        workflow_runs=[_ci_run(status="in_progress", conclusion=None)],
    )
    result = evaluate_pr_green(
        8,
        repo="o/r",
        gh_api=gh,
        wait=True,
        timeout_seconds=5,
        poll_interval_seconds=5,
        min_settle_seconds=0,
        sleep_fn=fake_sleep,
        monotonic_fn=Clock.monotonic,
    )
    assert result.timed_out is True
    assert result.exit_code == EXIT_PENDING
    assert "timed out waiting" in format_pr_green_output(result)


def test_pr_green_result_exit_codes():
    green = PrGreenResult(
        pr_number=1,
        head_sha="x",
        checks=[UnifiedCheck("a", "pass", "", "check_run")],
        coverage_ready=True,
    )
    assert green.exit_code == EXIT_GREEN
    fail = PrGreenResult(
        pr_number=1,
        head_sha="x",
        checks=[UnifiedCheck("a", "fail", "", "check_run")],
        coverage_ready=True,
    )
    assert fail.exit_code == EXIT_NOT_GREEN
