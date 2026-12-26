"""Regression: hunter-fix eligibility exit codes and commit staging safety."""

from __future__ import annotations

import json
import subprocess
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from value_investor.engineering_cli import main as engineering_main
from value_investor.engineering_tasks import EngineeringTask
from value_investor.hunter_auto_merge import (
    HUNTER_AUTO_MERGE_ALLOWED_FILES,
    stage_hunter_fix_commit_index,
)

WORKFLOW = Path(".github/workflows/engineering-hunter-fix.yml")


def _init_git_repo(path: Path) -> None:
    subprocess.run(["git", "init"], cwd=path, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=path, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=path, check=True)
    subprocess.run(["git", "checkout", "-b", "main"], cwd=path, check=True, capture_output=True)


def _commit_all(path: Path, message: str) -> None:
    subprocess.run(["git", "add", "-A"], cwd=path, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", message], cwd=path, check=True, capture_output=True)


def test_hunter_fix_eligible_cli_unknown_task_exits_nonzero():
    with patch(
        "value_investor.engineering_cli.load_hunter_task_for_branch",
        return_value=None,
    ):
        out = StringIO()
        with patch("sys.stdout", out):
            code = engineering_main(
                [
                    "hunter-fix-eligible",
                    "--branch",
                    "cursor/eng-20261226-03-1de3",
                    "--json",
                ]
            )
    assert code == 1
    payload = json.loads(out.getvalue())
    assert payload["eligible"] is False
    assert payload["reason"] == "unknown task"


def test_hunter_fix_eligible_cli_not_hunter_task_exits_nonzero():
    task = EngineeringTask(
        id="eng-20261226-03",
        area="ops",
        title="Overnight auto-review",
        summary="x",
        priority="medium",
        priority_score=50.0,
        source="data_self_heal",
        auto_merge=False,
        status="pr_open",
        allowed_paths=["src/value_investor/ops_monitor.py"],
        blocked_paths=[],
        evidence={},
    )
    with patch(
        "value_investor.engineering_cli.load_hunter_task_for_branch",
        return_value=task,
    ):
        out = StringIO()
        with patch("sys.stdout", out):
            code = engineering_main(
                [
                    "hunter-fix-eligible",
                    "--branch",
                    "cursor/eng-20261226-03-1de3",
                    "--json",
                ]
            )
    assert code == 1
    payload = json.loads(out.getvalue())
    assert payload["eligible"] is False
    assert payload["reason"] == "not a hunter task"


def test_hunter_fix_workflow_eligibility_uses_json_not_exit_code_only():
    text = WORKFLOW.read_text(encoding="utf-8")
    block_start = text.index("name: Check hunter-fix eligibility")
    block = text[block_start : block_start + 2500]
    assert "json_eligible = bool(data.get(\"eligible\"))" in block
    assert 'eligible={\'true\' if eligible else \'false\'}' in block
    assert "then\n            echo \"eligible=true\"" not in block


def test_hunter_fix_workflow_commit_step_uses_stage_hunter_fix_commit_index():
    text = WORKFLOW.read_text(encoding="utf-8")
    commit_start = text.index("name: Commit and push hunter-fix")
    commit_block = text[commit_start : commit_start + 1200]
    assert "stage_hunter_fix_commit_index" in commit_block
    assert "strip_unexpected_hunter_files(base_ref=" not in commit_block


def test_stage_hunter_fix_commit_index_unstages_strip_reverts(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    ops = repo / "src/value_investor"
    ops.mkdir(parents=True)
    (ops / "ops_monitor.py").write_text("main_body\n", encoding="utf-8")
    _init_git_repo(repo)
    _commit_all(repo, "main")

    subprocess.run(["git", "checkout", "-b", "feature"], cwd=repo, check=True, capture_output=True)
    (ops / "ops_monitor.py").write_text("feature_body\n", encoding="utf-8")
    _commit_all(repo, "feature change")

    stage_hunter_fix_commit_index(base_ref="main", cwd=repo)

    cached = subprocess.run(
        ["git", "diff", "--cached", "--name-only"],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )
    cached_paths = {line.strip() for line in cached.stdout.splitlines() if line.strip()}
    assert cached_paths <= HUNTER_AUTO_MERGE_ALLOWED_FILES
    assert "src/value_investor/ops_monitor.py" not in cached_paths

    head_ops = subprocess.run(
        ["git", "show", "HEAD:src/value_investor/ops_monitor.py"],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )
    assert "feature_body" in head_ops.stdout