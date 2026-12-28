"""Tests for merge-origin/main-before-push automation."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from value_investor.agent_push_json_merge import (
    JsonMergeConflictError,
    merge_engineering_tasks,
)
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


def _idea(idea_id: str, title: str) -> dict[str, object]:
    return {"id": idea_id, "title": title, "status": "open", "updated_at": "2026-01-01T00:00:00Z"}


def _deferred_store(ideas: list[dict[str, object]]) -> dict[str, object]:
    return {
        "schema_version": 1,
        "ideas": ideas,
        "fragments": [],
        "sessions_mined": [],
    }


def test_skip_merge_env(monkeypatch):
    monkeypatch.delenv(SKIP_ENV, raising=False)
    assert not skip_merge_enabled()
    monkeypatch.setenv(SKIP_ENV, "1")
    result = merge_origin_main_before_push()
    assert result.skipped


def test_merge_takes_main_for_bot_log_conflict(tmp_path: Path, monkeypatch):
    monkeypatch.delenv(SKIP_ENV, raising=False)
    repo = tmp_path / "repo"
    bot = repo / "docs/data/automation.json"
    bot.parent.mkdir(parents=True)
    bot.write_text(json.dumps({"runs": []}), encoding="utf-8")
    _init_repo(repo)
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True)
    subprocess.run(["git", "branch", "-M", "main"], cwd=repo, check=True)
    subprocess.run(["git", "checkout", "-b", "feature"], cwd=repo, check=True)
    bot.write_text(json.dumps({"runs": [{"id": "branch"}]}), encoding="utf-8")
    subprocess.run(["git", "add", bot], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "branch bot"], cwd=repo, check=True)
    subprocess.run(["git", "checkout", "main"], cwd=repo, check=True)
    bot.write_text(json.dumps({"runs": [{"id": "main"}]}), encoding="utf-8")
    subprocess.run(["git", "add", bot], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "main bot"], cwd=repo, check=True)
    subprocess.run(["git", "checkout", "feature"], cwd=repo, check=True)

    result = merge_origin_main_before_push(base_ref="main", repo_root=repo)
    assert result.exit_code == 0, result.logs
    data = json.loads(bot.read_text(encoding="utf-8"))
    assert data["runs"][0]["id"] == "main"


def test_eng_task_branch_edit_survives_merge(tmp_path: Path, monkeypatch):
    monkeypatch.delenv(SKIP_ENV, raising=False)
    repo = tmp_path / "repo"
    tasks = repo / "docs/data/engineering_tasks.json"
    tasks.parent.mkdir(parents=True)
    shared = {
        "id": "eng-20261227-01-1de3",
        "status": "open",
        "allowed_paths": ["src/a.py"],
    }
    tasks.write_text(json.dumps({"tasks": [shared]}), encoding="utf-8")
    _init_repo(repo)
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True)
    subprocess.run(["git", "branch", "-M", "main"], cwd=repo, check=True)
    subprocess.run(["git", "checkout", "-b", "feature"], cwd=repo, check=True)
    branch_task = {**shared, "allowed_paths": ["src/a.py", "tests/test_a.py"]}
    tasks.write_text(json.dumps({"tasks": [branch_task]}), encoding="utf-8")
    subprocess.run(["git", "add", tasks], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "widen allowlist"], cwd=repo, check=True)
    subprocess.run(["git", "checkout", "main"], cwd=repo, check=True)
    main_task = {**shared, "allowed_paths": ["src/a.py"], "status": "merged"}
    tasks.write_text(
        json.dumps({"tasks": [main_task, {"id": "eng-main-only", "status": "open"}]}),
        encoding="utf-8",
    )
    subprocess.run(["git", "add", tasks], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "main queue"], cwd=repo, check=True)
    subprocess.run(["git", "checkout", "feature"], cwd=repo, check=True)

    result = merge_origin_main_before_push(base_ref="main", repo_root=repo)
    assert result.exit_code == 0, result.logs
    data = json.loads(tasks.read_text(encoding="utf-8"))
    by_id = {row["id"]: row for row in data["tasks"]}
    assert by_id["eng-20261227-01-1de3"]["allowed_paths"] == ["src/a.py", "tests/test_a.py"]
    assert by_id["eng-20261227-01-1de3"]["status"] == "merged"
    assert "eng-main-only" in by_id


def test_eng_task_merge_aborts_when_both_edit_same_field(tmp_path: Path, monkeypatch):
    monkeypatch.delenv(SKIP_ENV, raising=False)
    repo = tmp_path / "repo"
    tasks = repo / "docs/data/engineering_tasks.json"
    tasks.parent.mkdir(parents=True)
    shared = {
        "id": "eng-20261227-01-1de3",
        "status": "open",
        "allowed_paths": ["src/a.py"],
    }
    tasks.write_text(json.dumps({"tasks": [shared]}), encoding="utf-8")
    _init_repo(repo)
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True)
    subprocess.run(["git", "branch", "-M", "main"], cwd=repo, check=True)
    subprocess.run(["git", "checkout", "-b", "feature"], cwd=repo, check=True)
    branch_task = {**shared, "status": "parked", "allowed_paths": ["src/a.py"]}
    tasks.write_text(json.dumps({"tasks": [branch_task]}), encoding="utf-8")
    subprocess.run(["git", "add", tasks], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "branch status"], cwd=repo, check=True)
    subprocess.run(["git", "checkout", "main"], cwd=repo, check=True)
    main_task = {**shared, "status": "merged", "allowed_paths": ["src/a.py"]}
    tasks.write_text(json.dumps({"tasks": [main_task]}), encoding="utf-8")
    subprocess.run(["git", "add", tasks], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "main status"], cwd=repo, check=True)
    subprocess.run(["git", "checkout", "feature"], cwd=repo, check=True)

    result = merge_origin_main_before_push(base_ref="main", repo_root=repo)
    assert result.exit_code != 0
    assert any("aborted" in line.lower() for line in result.logs)
    assert any("three-way" in line for line in result.logs)


def test_deferred_branch_entry_survives_with_renumber(tmp_path: Path, monkeypatch):
    monkeypatch.delenv(SKIP_ENV, raising=False)
    repo = tmp_path / "repo"
    store = repo / DEFAULT_STORE
    store.parent.mkdir(parents=True)
    store.write_text(json.dumps(_deferred_store([_idea("L1", "Old")])) + "\n", encoding="utf-8")
    _init_repo(repo)
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True)
    subprocess.run(["git", "branch", "-M", "main"], cwd=repo, check=True)
    subprocess.run(["git", "checkout", "-b", "feature"], cwd=repo, check=True)
    store.write_text(
        json.dumps(_deferred_store([_idea("L1", "Old"), _idea("L2", "Branch idea")])) + "\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", store], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "branch defer"], cwd=repo, check=True)
    subprocess.run(["git", "checkout", "main"], cwd=repo, check=True)
    store.write_text(
        json.dumps(_deferred_store([_idea("L1", "Old"), _idea("L2", "Main idea")])) + "\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", store], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "main defer"], cwd=repo, check=True)
    subprocess.run(["git", "checkout", "feature"], cwd=repo, check=True)

    result = merge_origin_main_before_push(base_ref="main", repo_root=repo)
    assert result.exit_code == 0, result.logs
    ideas = json.loads(store.read_text(encoding="utf-8"))["ideas"]
    titles = [(row["id"], row["title"]) for row in ideas]
    assert ("L1", "Old") in titles
    assert ("L2", "Main idea") in titles
    assert ("L3", "Branch idea") in titles


def test_three_way_engineering_tasks_status_and_allowlist_both_survive():
    base = {
        "tasks": [
            {"id": "x", "status": "open", "allowed_paths": ["src/a.py"]},
        ]
    }
    ours = {
        "tasks": [
            {"id": "x", "status": "open", "allowed_paths": ["src/a.py", "tests/test_a.py"]},
        ]
    }
    theirs = {
        "tasks": [
            {"id": "x", "status": "merged", "allowed_paths": ["src/a.py"]},
        ]
    }
    merged = merge_engineering_tasks(base, ours, theirs)
    row = merged["tasks"][0]
    assert row["status"] == "merged"
    assert row["allowed_paths"] == ["src/a.py", "tests/test_a.py"]


def test_three_way_engineering_tasks_aborts_when_both_change_same_field():
    base = {"tasks": [{"id": "x", "status": "open", "allowed_paths": ["a"]}]}
    ours = {"tasks": [{"id": "x", "status": "parked", "allowed_paths": ["a"]}]}
    theirs = {"tasks": [{"id": "x", "status": "merged", "allowed_paths": ["a"]}]}
    with pytest.raises(JsonMergeConflictError):
        merge_engineering_tasks(base, ours, theirs)


def test_merge_aborts_on_non_json_conflict(tmp_path: Path, monkeypatch):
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


def test_bot_data_take_main_is_bot_logs_only():
    assert "docs/data/automation.json" in BOT_DATA_TAKE_MAIN
    assert "docs/data/engineering_tasks.json" not in BOT_DATA_TAKE_MAIN
    assert str(DEFAULT_STORE) not in BOT_DATA_TAKE_MAIN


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
