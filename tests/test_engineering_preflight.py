"""Tests for engineering preflight and clash-aware dispatch."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from value_investor.engineering_preflight import (
    CLASH_KIND_ALLOWLIST,
    CLASH_KIND_FILE,
    CLASH_KIND_SHARED,
    SHARED_MUTABLE_FILES,
    build_open_pr_file_index,
    estimated_task_files,
    file_overlap,
    predict_task_clashes,
    run_local_preflight,
    select_clash_aware_dispatch_tasks,
)
from value_investor.engineering_queue import (
    build_engineering_queue_dashboard,
    evaluate_engineering_dispatch,
    select_path_disjoint_engineering_tasks,
)
from value_investor.engineering_tasks import EngineeringTask
from value_investor.engineering_verify import preflight_pytest_paths


def _task(
    task_id: str,
    *,
    status: str = "open",
    area: str = "ingest",
    allowed_paths: list[str] | None = None,
    branch_name: str | None = None,
) -> EngineeringTask:
    return EngineeringTask(
        id=task_id,
        area=area,
        title=f"Task {task_id}",
        summary=f"Task {task_id}",
        priority="high",
        priority_score=90.0,
        source="post_run_review",
        status=status,
        allowed_paths=allowed_paths or ["src/value_investor/research/ingest.py"],
        branch_name=branch_name,
    )


def test_file_overlap_and_shared_mutable():
    overlap = file_overlap(
        ["docs/data/engineering_tasks.json", "src/foo.py"],
        ["docs/data/engineering_tasks.json"],
    )
    assert overlap == ["docs/data/engineering_tasks.json"]


def test_predict_task_clashes_allowlist():
    task = _task("eng-20260726-01", allowed_paths=["src/value_investor/summary.py"])
    report = predict_task_clashes(
        task,
        occupied_paths=["src/value_investor/summary.py"],
        open_pr_index=[],
        candidate_files=["src/value_investor/summary.py"],
    )
    assert not report.dispatch_eligible
    assert report.blocked_by[0].kind == CLASH_KIND_ALLOWLIST


def test_predict_task_clashes_file_overlap_on_open_pr():
    task = _task("eng-20260726-01", allowed_paths=["src/value_investor/research/ingest.py"])
    pr_index = [
        {
            "number": 42,
            "branch": "cursor/eng-20260726-02-1de3",
            "title": "other",
            "task_id": "eng-20260726-02",
            "changed_files": ["src/value_investor/research/ingest.py"],
        }
    ]
    report = predict_task_clashes(
        task,
        occupied_paths=[],
        open_pr_index=pr_index,
        candidate_files=["src/value_investor/research/ingest.py"],
        skip_merge_tree=True,
    )
    assert not report.dispatch_eligible
    assert report.blocked_by[0].kind == CLASH_KIND_FILE
    assert report.blocked_by[0].pr_number == 42


@pytest.mark.parametrize(
    "hot_path",
    [
        "docs/data/engineering_tasks.json",
        "docs/deferred-ideas.json",
        "docs/deferred-review.md",
    ],
)
def test_predict_task_clashes_shared_mutable(hot_path: str):
    task = _task("eng-20260726-01")
    pr_index = [
        {
            "number": 7,
            "branch": "cursor/other-1de3",
            "title": "other",
            "task_id": None,
            "changed_files": [hot_path],
        }
    ]
    report = predict_task_clashes(
        task,
        occupied_paths=[],
        open_pr_index=pr_index,
        candidate_files=[hot_path, "src/foo.py"],
        skip_merge_tree=True,
    )
    assert not report.dispatch_eligible
    assert report.blocked_by[0].kind == CLASH_KIND_SHARED


def test_shared_mutable_includes_deferred_store():
    assert "docs/deferred-ideas.json" in SHARED_MUTABLE_FILES
    assert "docs/deferred-review.md" in SHARED_MUTABLE_FILES


def test_select_clash_aware_prefers_complementary_area(monkeypatch):
    """Second slot prefers a different area when paths do not clash."""
    payload = {
        "tasks": [
            _task(
                "eng-20260726-01",
                area="ingest",
                allowed_paths=["src/value_investor/research/ingest.py"],
            ).to_dict(),
            _task(
                "eng-20260726-02",
                area="ingest",
                allowed_paths=["src/value_investor/research/filings.py"],
            ).to_dict(),
            _task(
                "eng-20260726-03",
                area="scoring",
                allowed_paths=["src/value_investor/summary.py"],
            ).to_dict(),
        ]
    }
    # Lower score on scoring so priority alone would pick both ingest tasks first.
    payload["tasks"][2]["priority_score"] = 80.0
    monkeypatch.setattr(
        "value_investor.engineering_preflight.build_open_pr_file_index",
        lambda *args, **kwargs: [],
    )
    monkeypatch.setattr(
        "value_investor.engineering_preflight.git_changed_files_vs_main",
        lambda *args, **kwargs: [],
    )
    selected, _reports = select_clash_aware_dispatch_tasks(
        payload,
        max_tasks=2,
        open_prs=[],
        skip_merge_tree=True,
    )
    assert [task.id for task in selected] == ["eng-20260726-01", "eng-20260726-03"]
    assert [task.area for task in selected] == ["ingest", "scoring"]


def test_select_clash_aware_overtakes_blocked_task(monkeypatch):
    payload = {
        "tasks": [
            _task(
                "eng-20260726-01",
                allowed_paths=["src/value_investor/summary.py"],
            ).to_dict(),
            _task(
                "eng-20260726-02",
                status="pr_open",
                area="scoring",
                allowed_paths=["src/value_investor/summary.py"],
                branch_name="cursor/eng-20260726-02-1de3",
            ).to_dict(),
            _task(
                "eng-20260726-03",
                allowed_paths=["src/value_investor/research/ingest.py"],
            ).to_dict(),
        ]
    }
    pr_index = [
        {
            "number": 112,
            "branch": "cursor/eng-20260726-02-1de3",
            "title": "scoring",
            "task_id": "eng-20260726-02",
            "changed_files": ["src/value_investor/summary.py"],
        }
    ]
    monkeypatch.setattr(
        "value_investor.engineering_preflight.build_open_pr_file_index",
        lambda *args, **kwargs: pr_index,
    )
    selected, reports = select_clash_aware_dispatch_tasks(
        payload,
        max_tasks=1,
        blocked_paths=["src/value_investor/summary.py"],
        open_prs=[{"number": 112, "headRefName": "cursor/eng-20260726-02-1de3", "title": "x"}],
    )
    assert [task.id for task in selected] == ["eng-20260726-03"]
    blocked = next(row for row in reports if row.task.id == "eng-20260726-01")
    assert not blocked.dispatch_eligible


def test_select_path_disjoint_uses_open_prs(monkeypatch):
    payload = {
        "tasks": [
            _task("eng-20260726-01", allowed_paths=["src/value_investor/summary.py"]).to_dict(),
            _task(
                "eng-20260726-03",
                allowed_paths=["src/value_investor/research/ingest.py"],
            ).to_dict(),
        ]
    }

    def fake_index(open_prs, *, repo=None, cache=None):
        return [
            {
                "number": 9,
                "branch": "cursor/other-1de3",
                "title": "blocker",
                "task_id": None,
                "changed_files": ["src/value_investor/research/ingest.py"],
            }
        ]

    monkeypatch.setattr(
        "value_investor.engineering_preflight.build_open_pr_file_index",
        fake_index,
    )
    picked = select_path_disjoint_engineering_tasks(
        payload,
        max_tasks=1,
        open_prs=[{"number": 9, "headRefName": "cursor/other-1de3"}],
    )
    assert [task.id for task in picked] == ["eng-20260726-01"]


def test_evaluate_dispatch_blocks_on_shared_mutable_clash(tmp_path: Path, monkeypatch):
    tasks_path = tmp_path / "engineering_tasks.json"
    payload = {
        "tasks": [
            _task("eng-20260726-01", allowed_paths=["src/value_investor/summary.py"]).to_dict(),
            _task(
                "eng-20260726-02",
                status="pr_open",
                allowed_paths=["src/value_investor/summary.py"],
                branch_name="cursor/eng-20260726-02-1de3",
            ).to_dict(),
        ]
    }
    tasks_path.write_text(json.dumps(payload), encoding="utf-8")

    def fake_index(open_prs, *, repo=None, cache=None):
        return [
            {
                "number": 112,
                "branch": "cursor/eng-20260726-02-1de3",
                "title": "scoring",
                "task_id": "eng-20260726-02",
                "changed_files": ["src/value_investor/summary.py"],
            }
        ]

    monkeypatch.setattr(
        "value_investor.engineering_preflight.build_open_pr_file_index",
        fake_index,
    )
    decision = evaluate_engineering_dispatch(
        tasks_path=tasks_path,
        open_prs=[{"number": 112, "headRefName": "cursor/eng-20260726-02-1de3"}],
        max_parallel=2,
    )
    assert decision.should_dispatch is False
    assert "dispatch-eligible" in decision.reason


def test_build_dashboard_includes_dispatch_metadata(tmp_path: Path, monkeypatch):
    tasks_path = tmp_path / "engineering_tasks.json"
    payload = {"tasks": [_task("eng-20260726-01").to_dict()]}
    tasks_path.write_text(json.dumps(payload), encoding="utf-8")

    monkeypatch.setattr(
        "value_investor.engineering_preflight.build_open_pr_file_index",
        lambda *args, **kwargs: [],
    )
    dash = build_engineering_queue_dashboard(tasks_path=tasks_path, open_prs=[])
    row = dash["queued_tasks"][0]
    assert "dispatch_eligible" in row
    assert "clash_summary" in dash


def test_preflight_pytest_paths_prefers_changed_test_modules():
    task = _task(
        "eng-20260726-01",
        allowed_paths=[
            "src/value_investor/research/filings.py",
            "tests/test_research_filings.py",
            "tests/test_research_ingest.py",
        ],
    )
    scoped = preflight_pytest_paths(
        task,
        [
            "src/value_investor/research/filings.py",
            "tests/test_research_filings.py",
        ],
    )
    assert scoped == ["tests/test_research_filings.py"]


def test_run_local_preflight_path_guard(tmp_path: Path):
    task = _task(
        "eng-20260726-01",
        allowed_paths=["src/value_investor/research/ingest.py"],
    )
    report = run_local_preflight(
        task,
        changed_files=["src/value_investor/paper_fund.py"],
        skip_pytest=True,
        skip_clash=True,
    )
    assert not report.ok
    assert report.checks[0].name == "path_guard"
    assert not report.checks[0].ok


def test_estimated_task_files_include_shared_mutable():
    task = _task("eng-20260726-01", allowed_paths=["src/value_investor/research/ingest.py"])
    files = estimated_task_files(task)
    for path in (
        "docs/data/engineering_tasks.json",
        "docs/deferred-ideas.json",
        "docs/deferred-review.md",
    ):
        assert path in files
        assert path in SHARED_MUTABLE_FILES


def test_git_merge_tree_conflicts_in_repo():
    proc = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        check=False,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return
    head = proc.stdout.strip()
    from value_investor.engineering_preflight import git_merge_tree_conflicts

    assert git_merge_tree_conflicts(head, head) is False


def test_build_open_pr_file_index_uses_cache(monkeypatch):
    calls: list[int] = []

    def fake_changed_files(pr_number, *, repo=None):
        calls.append(pr_number)
        return [f"file{pr_number}.py"]

    monkeypatch.setattr(
        "value_investor.engineering_preflight.changed_files_for_pr",
        fake_changed_files,
    )
    rows = [{"number": 5, "headRefName": "cursor/eng-20260726-01-1de3", "title": "t"}]
    cache: dict[int, list[str]] = {}
    first = build_open_pr_file_index(rows, cache=cache)
    second = build_open_pr_file_index(rows, cache=cache)
    assert first[0]["changed_files"] == ["file5.py"]
    assert second[0]["changed_files"] == ["file5.py"]
    assert calls == [5]


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        [
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip()


def _commit_files(repo: Path, files: dict[str, str], message: str) -> str:
    for name, body in files.items():
        (repo / name).write_text(body, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


def _publish(repo: Path, branch: str, sha: str) -> None:
    _git(repo, "update-ref", f"refs/remotes/origin/{branch}", sha)


@pytest.fixture
def clash_repo(tmp_path: Path) -> Path:
    """origin/main moved past a stale PR branch that edits the same line as main."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    old_main = _commit_files(
        repo, {"a.txt": "base\n", "b.txt": "base\n", "c.txt": "base\n"}, "base"
    )

    _git(repo, "checkout", "-q", "-b", "stale-pr", old_main)
    stale = _commit_files(repo, {"a.txt": "pr edit\n", "b.txt": "pr edit\n"}, "stale pr")
    _publish(repo, "cursor/spike-lab-results-5ced", stale)

    _git(repo, "checkout", "-q", "main")
    new_main = _commit_files(repo, {"a.txt": "main edit\n"}, "main moves")
    _publish(repo, "main", new_main)

    _git(repo, "checkout", "-q", "-b", "task-disjoint", new_main)
    disjoint = _commit_files(repo, {"c.txt": "task edit\n"}, "task touches c only")
    _publish(repo, "cursor/eng-20261204-01-1de3", disjoint)

    _git(repo, "checkout", "-q", "-b", "task-own-clash", new_main)
    own = _commit_files(repo, {"b.txt": "task edit\n"}, "task touches b")
    _publish(repo, "cursor/eng-20261204-02-1de3", own)

    _git(repo, "checkout", "-q", "-b", "fresh-pr", new_main)
    fresh = _commit_files(repo, {"c.txt": "fresh pr edit\n"}, "fresh pr touches c")
    _publish(repo, "cursor/fresh-pr-5ced", fresh)
    _git(repo, "checkout", "-q", "main")
    return repo


def _pr_row(number: int, branch: str, files: list[str] | None = None) -> dict:
    return {
        "number": number,
        "branch": branch,
        "title": f"PR {number}",
        "task_id": None,
        "changed_files": list(files or []),
    }


def test_merge_tree_conflict_files_lists_paths(clash_repo: Path):
    from value_investor.engineering_preflight import git_merge_tree_conflict_files

    assert git_merge_tree_conflict_files(
        "origin/main", "origin/cursor/spike-lab-results-5ced", repo_root=clash_repo
    ) == ["a.txt"]
    assert (
        git_merge_tree_conflict_files(
            "origin/main", "origin/cursor/fresh-pr-5ced", repo_root=clash_repo
        )
        == []
    )


def test_stale_pr_conflicting_with_main_does_not_block_disjoint_task(clash_repo: Path):
    """Incident 2026-12-03: #1527 conflicted with main, so merge-tree blamed every task."""
    branch = "cursor/eng-20261204-01-1de3"
    task = _task("eng-20261204-01", branch_name=branch, allowed_paths=["c.txt"])
    pr = _pr_row(1527, "cursor/spike-lab-results-5ced", ["a.txt", "b.txt"])
    report = predict_task_clashes(
        task,
        occupied_paths=[],
        open_pr_index=[pr],
        candidate_files=["c.txt"],
        candidate_branch=branch,
        repo_root=clash_repo,
    )
    assert report.dispatch_eligible is True
    assert report.blocked_by == []
    assert [note.pr_number for note in report.stale_prs] == [1527]
    assert report.stale_prs[0].main_conflict_files == ["a.txt"]
    assert report.to_dict()["stale_prs"][0]["kind"] == "stale_pr"
    assert pr["conflicts_with_main"] is True


def test_stale_pr_still_blocks_on_files_the_task_changed(clash_repo: Path):
    branch = "cursor/eng-20261204-02-1de3"
    task = _task("eng-20261204-02", branch_name=branch, allowed_paths=["b.txt"])
    # Empty changed_files (GitHub lookup failed) leaves merge-tree as the only signal.
    pr = _pr_row(1527, "cursor/spike-lab-results-5ced", [])
    report = predict_task_clashes(
        task,
        occupied_paths=[],
        open_pr_index=[pr],
        candidate_files=["b.txt"],
        candidate_branch=branch,
        repo_root=clash_repo,
    )
    assert report.dispatch_eligible is False
    assert len(report.blocked_by) == 1
    assert report.blocked_by[0].kind == "merge_tree"
    assert report.blocked_by[0].clash_files == ["b.txt"]
    assert report.stale_prs == []


def test_merge_tree_blocks_real_conflict_with_fresh_pr(clash_repo: Path):
    branch = "cursor/eng-20261204-01-1de3"
    task = _task("eng-20261204-01", branch_name=branch, allowed_paths=["c.txt"])
    pr = _pr_row(1600, "cursor/fresh-pr-5ced", [])
    report = predict_task_clashes(
        task,
        occupied_paths=[],
        open_pr_index=[pr],
        candidate_files=["c.txt"],
        candidate_branch=branch,
        repo_root=clash_repo,
    )
    assert report.dispatch_eligible is False
    assert report.blocked_by[0].kind == "merge_tree"
    assert report.blocked_by[0].clash_files == ["c.txt"]
    assert pr["conflicts_with_main"] is False


def test_clash_aware_dispatch_uses_stale_pr_attribution(clash_repo: Path, monkeypatch):
    branch = "cursor/eng-20261204-01-1de3"
    data = {
        "tasks": [
            _task("eng-20261204-01", branch_name=branch, allowed_paths=["c.txt"]).to_dict(),
        ]
    }
    monkeypatch.setattr(
        "value_investor.engineering_preflight.changed_files_for_pr",
        lambda number, *, repo=None: ["a.txt", "b.txt"],
    )
    monkeypatch.setattr(
        "value_investor.engineering_preflight.git_changed_files_vs_main",
        lambda branch, **kwargs: ["c.txt"],
    )
    selected, reports = select_clash_aware_dispatch_tasks(
        data,
        max_tasks=1,
        open_prs=[{"number": 1527, "headRefName": "cursor/spike-lab-results-5ced"}],
        repo_root=clash_repo,
        skip_merge_tree=False,
    )
    assert [task.id for task in selected] == ["eng-20261204-01"]
    assert [note.pr_number for note in reports[0].stale_prs] == [1527]


def test_run_local_preflight_reports_stale_pr_as_non_blocking(clash_repo: Path, monkeypatch):
    monkeypatch.setattr(
        "value_investor.engineering_preflight.changed_files_for_pr",
        lambda number, *, repo=None: ["a.txt", "b.txt"],
    )
    branch = "cursor/eng-20261204-01-1de3"
    task = _task("eng-20261204-01", branch_name=branch, allowed_paths=["c.txt"])
    report = run_local_preflight(
        task,
        changed_files=["c.txt"],
        open_prs=[{"number": 1527, "headRefName": "cursor/spike-lab-results-5ced"}],
        branch=branch,
        repo_root=clash_repo,
        skip_pytest=True,
    )
    clash = next(row for row in report.checks if row.name == "clash")
    assert clash.ok is True
    assert "non-blocking #1527 stale_pr" in clash.detail
    assert "a.txt" in clash.detail
    assert report.to_dict()["clash"]["stale_prs"][0]["pr_number"] == 1527


def test_preflight_failure_entry_records_checks_and_blocking_prs():
    from value_investor.engineering_preflight import (
        is_clash_only_failure,
        preflight_failure_entry,
    )

    payload = {
        "task_id": "eng-20261204-01",
        "ok": False,
        "checks": [
            {"name": "ruff", "ok": True, "detail": "ok"},
            {"name": "clash", "ok": False, "detail": "#1527 merge_tree "},
        ],
        "clash": {
            "blocked_by": [{"pr_number": 1527, "kind": "merge_tree", "clash_files": []}],
            "stale_prs": [{"pr_number": 1530}],
        },
    }
    entry = preflight_failure_entry(payload, run_id="47288322120", at="2026-12-04T07:27:05Z")
    assert entry["checks"] == ["clash"]
    assert entry["clash_prs"] == [1527]
    assert entry["clash_kinds"] == ["merge_tree"]
    assert entry["stale_prs"] == [1530]
    assert entry["run_id"] == "47288322120"
    assert is_clash_only_failure(entry) is True

    payload["checks"].append({"name": "pytest", "ok": False, "detail": "F"})
    assert is_clash_only_failure(preflight_failure_entry(payload)) is False
