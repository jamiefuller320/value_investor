"""Tests for pre-push scoped ruff automation."""

from __future__ import annotations

import subprocess
from pathlib import Path

from value_investor.agent_push_ruff import (
    FINDING_TITLE,
    SKIP_ENV,
    prepare_ruff_before_push,
    ruff_only_auto_commit_paths,
    scan_workflow_ruff_guard_bypasses,
    skip_ruff_enabled,
)
from value_investor.python_quality import apply_ruff_autofix


def test_skip_ruff_env(monkeypatch):
    monkeypatch.delenv(SKIP_ENV, raising=False)
    assert not skip_ruff_enabled()
    monkeypatch.setenv(SKIP_ENV, "1")
    assert skip_ruff_enabled()
    result = prepare_ruff_before_push()
    assert result.skipped
    assert result.exit_code == 0


def test_prepare_ruff_autofixes_import_order(tmp_path: Path, monkeypatch):
    monkeypatch.delenv(SKIP_ENV, raising=False)
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    path = repo / "src" / "messy.py"
    path.write_text("import os\nimport json\n\nx = 1\n", encoding="utf-8")
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@e.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=repo, check=True)
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True)
    subprocess.run(["git", "branch", "-M", "main"], cwd=repo, check=True)
    subprocess.run(["git", "checkout", "-b", "feature"], cwd=repo, check=True)
    path.write_text("import json\nimport os\n\nx = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "src/messy.py"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "feature"], cwd=repo, check=True)

    result = prepare_ruff_before_push(base_ref="main", repo_root=repo)
    assert result.exit_code == 0
    assert "messy.py" in "".join(result.logs) or result.files_touched


def test_scan_workflow_bypass_detects_skip_env(tmp_path: Path):
    wf = tmp_path / "engineering-agent.yml"
    wf.write_text(f"env:\n  {SKIP_ENV}: '1'\n", encoding="utf-8")
    rows = scan_workflow_ruff_guard_bypasses(tmp_path)
    assert len(rows) == 1
    assert rows[0]["workflow"] == "engineering-agent.yml"


def test_agent_push_workflows_call_ruff_script():
    for name in (
        "engineering-agent.yml",
        "engineering-hunter-fix.yml",
        "engineering-conflict-resolve.yml",
        "ci-pr-autofix.yml",
    ):
        text = Path(".github/workflows") / name
        content = text.read_text(encoding="utf-8")
        assert "scripts/agent_push_ruff.sh" in content or "scripts/agent_push_prep.sh" in content, (
            name
        )
    hook = Path("scripts/git-hooks/pre-push").read_text(encoding="utf-8")
    assert "agent_push_ruff.sh" in hook
    assert FINDING_TITLE


def test_ruff_only_auto_commit_splits_functional_vs_format(tmp_path: Path):
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    Path("pyproject.toml").read_bytes()
    (repo / "pyproject.toml").write_bytes(Path("pyproject.toml").read_bytes())
    path = repo / "src" / "messy.py"
    path.write_text("def foo()->int:\n    return 1\n", encoding="utf-8")
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@e.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=repo, check=True)
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True)
    import os

    prev = os.getcwd()
    os.chdir(repo)
    try:
        assert apply_ruff_autofix([Path("src/messy.py")])[0] == 0
    finally:
        os.chdir(prev)
    eligible, ineligible = ruff_only_auto_commit_paths(repo_root=repo)
    assert "src/messy.py" in eligible
    assert not ineligible

    path.write_text("def foo()->int:\n    return 2\n", encoding="utf-8")
    os.chdir(repo)
    try:
        assert apply_ruff_autofix([Path("src/messy.py")])[0] == 0
    finally:
        os.chdir(prev)
    eligible2, ineligible2 = ruff_only_auto_commit_paths(repo_root=repo)
    assert not eligible2
    assert "src/messy.py" in ineligible2


def test_ops_monitor_check_agent_push_ruff_guard_import():
    from value_investor.ops_monitor import check_agent_push_ruff_guard

    rows = check_agent_push_ruff_guard()
    assert isinstance(rows, list)
