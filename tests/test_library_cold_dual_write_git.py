"""Tests for in-run git checkpoint push helper."""

from __future__ import annotations

import subprocess
from pathlib import Path

from value_investor.library_cold_dual_write_git import push_dual_write_checkpoint


def test_push_noop_when_no_changes(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LIBRARY_COLD_CHECKPOINT_PUSH", "1")
    repo = tmp_path / "repo"
    repo.mkdir()
    artifact = repo / "docs/data/library_cold_dual_write.json"
    artifact.parent.mkdir(parents=True)
    artifact.write_text("{}", encoding="utf-8")

    def runner(cmd: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
        if cmd[:3] == ["git", "add", "--"]:
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if cmd[:3] == ["git", "diff", "--cached"]:
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if cmd[:2] == ["git", "commit"]:
            return subprocess.CompletedProcess(cmd, 0, "", "")
        return subprocess.CompletedProcess(cmd, 1, "", "unexpected")

    result = push_dual_write_checkpoint(
        repo,
        (artifact,),
        message="test checkpoint",
        runner=runner,
        sleep_fn=lambda *args: None,
    )
    assert result.attempted
    assert not result.pushed
    assert result.ok


def test_push_retries_until_success(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LIBRARY_COLD_CHECKPOINT_PUSH", "1")
    repo = tmp_path / "repo"
    repo.mkdir()
    artifact = repo / "docs/data/library_cold_dual_write.json"
    artifact.parent.mkdir(parents=True)
    artifact.write_text('{"v":1}', encoding="utf-8")
    pushes = 0

    def runner(cmd: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
        nonlocal pushes
        if cmd[:3] == ["git", "add", "--"]:
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if cmd[:3] == ["git", "diff", "--cached"]:
            return subprocess.CompletedProcess(cmd, 1, "", "")
        if cmd[:2] == ["git", "commit"]:
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if cmd[:2] == ["git", "fetch"]:
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if cmd[:2] == ["git", "rebase"]:
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if cmd[:2] == ["git", "push"]:
            pushes += 1
            if pushes < 2:
                return subprocess.CompletedProcess(cmd, 1, "", "rejected")
            return subprocess.CompletedProcess(cmd, 0, "", "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    result = push_dual_write_checkpoint(
        repo,
        (artifact,),
        message="test checkpoint",
        max_attempts=3,
        runner=runner,
        sleep_fn=lambda *args: None,
    )
    assert result.pushed
    assert result.ok
    assert pushes == 2
