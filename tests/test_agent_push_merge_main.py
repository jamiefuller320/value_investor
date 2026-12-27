"""Tests for merge-origin/main-before-push automation."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from value_investor.agent_push_merge_main import (
    BOT_DATA_TAKE_MAIN,
    FINDING_TITLE,
    SKIP_ENV,
    merge_origin_main_before_push,
    scan_workflow_merge_guard_bypasses,
    skip_merge_enabled,
)
from value_investor.deferred_ideas import DEFAULT_STORE


def _init_repo(repo: Path) -> None:
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@e.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=repo, check=True)


def test_skip_merge_env(monkeypatch):
    monkeypatch.delenv(SKIP_ENV, raising=False)
    assert not skip_merge_enabled()
    monkeypatch.setenv(SKIP_ENV, "1")
    result = merge_origin_main_before_push()
    assert result.skipped


def test_merge_takes_main_for_bot_data_conflict(tmp_path: Path, monkeypatch):
    monkeypatch.delenv(SKIP_ENV, raising=False)
    repo = tmp_path / "repo"
    tasks = repo / "docs/data/engineering_tasks.json"
    tasks.parent.mkdir(parents=True)
    tasks.write_text(json.dumps({"tasks": []}), encoding="utf-8")
    _init_repo(repo)
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True)
    subprocess.run(["git", "branch", "-M", "main"], cwd=repo, check=True)
    subprocess.run(["git", "checkout", "-b", "feature"], cwd=repo, check=True)
    tasks.write_text(
        json.dumps({"tasks": [{"id": "on-branch", "status": "open"}]}), encoding="utf-8"
    )
    subprocess.run(["git", "add", tasks], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "branch tasks"], cwd=repo, check=True)
    subprocess.run(["git", "checkout", "main"], cwd=repo, check=True)
    tasks.write_text(json.dumps({"tasks": [{"id": "on-main", "status": "open"}]}), encoding="utf-8")
    subprocess.run(["git", "add", tasks], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "main tasks"], cwd=repo, check=True)
    subprocess.run(["git", "checkout", "feature"], cwd=repo, check=True)

    result = merge_origin_main_before_push(base_ref="main", repo_root=repo)
    assert result.exit_code == 0, result.logs
    assert result.merged
    data = json.loads(tasks.read_text(encoding="utf-8"))
    assert data["tasks"][0]["id"] == "on-main"


def test_merge_aborts_on_non_bot_conflict(tmp_path: Path, monkeypatch):
    monkeypatch.delenv(SKIP_ENV, raising=False)
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    path = repo / "src" / "module.py"
    path.write_text("branch = 1\n", encoding="utf-8")
    _init_repo(repo)
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True)
    subprocess.run(["git", "branch", "-M", "main"], cwd=repo, check=True)
    subprocess.run(["git", "checkout", "-b", "feature"], cwd=repo, check=True)
    path.write_text("branch = 3\n", encoding="utf-8")
    subprocess.run(["git", "add", path], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "branch change"], cwd=repo, check=True)
    subprocess.run(["git", "checkout", "main"], cwd=repo, check=True)
    path.write_text("main = 2\n", encoding="utf-8")
    subprocess.run(["git", "add", path], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "main change"], cwd=repo, check=True)
    subprocess.run(["git", "checkout", "feature"], cwd=repo, check=True)

    result = merge_origin_main_before_push(base_ref="main", repo_root=repo)
    assert result.exit_code != 0
    assert any("aborted" in line.lower() for line in result.logs)


def test_bot_data_paths_include_deferred_store():
    assert str(DEFAULT_STORE) in BOT_DATA_TAKE_MAIN


def test_workflows_use_agent_push_prep():
    for name in (
        "engineering-agent.yml",
        "engineering-hunter-fix.yml",
        "engineering-conflict-resolve.yml",
        "ci-pr-autofix.yml",
    ):
        text = Path(".github/workflows", name).read_text(encoding="utf-8")
        assert "scripts/agent_push_prep.sh" in text, name
    assert FINDING_TITLE


def test_ops_monitor_merge_guard_import():
    from value_investor.ops_monitor import check_agent_push_merge_main_guard

    assert isinstance(check_agent_push_merge_main_guard(), list)


def test_scan_workflow_bypass(tmp_path: Path):
    (tmp_path / "engineering-agent.yml").write_text(f"{SKIP_ENV}=1\n", encoding="utf-8")
    rows = scan_workflow_merge_guard_bypasses(tmp_path)
    assert rows
