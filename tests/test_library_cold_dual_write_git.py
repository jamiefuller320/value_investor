"""Tests for in-run git checkpoint push helper."""

from __future__ import annotations

import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

from value_investor.library_cold_dual_write import (
    default_max_upload_seconds,
    upload_deadline_epoch,
)
from value_investor.library_cold_dual_write_git import (
    DEFAULT_GIT_USER_EMAIL,
    DEFAULT_GIT_USER_NAME,
    git_commit_command,
    git_identity_config_args,
    push_dual_write_checkpoint,
    unwind_unpushed_checkpoint_commit,
)


def test_git_commit_uses_github_actions_identity():
    args = git_identity_config_args()
    assert args == [
        "-c",
        f"user.name={DEFAULT_GIT_USER_NAME}",
        "-c",
        f"user.email={DEFAULT_GIT_USER_EMAIL}",
    ]
    cmd = git_commit_command("msg")
    assert cmd[0] == "git"
    assert f"user.name={DEFAULT_GIT_USER_NAME}" in cmd
    assert f"user.email={DEFAULT_GIT_USER_EMAIL}" in cmd
    assert cmd[-2:] == ["-m", "msg"]


def test_default_upload_budget_is_95_minutes(monkeypatch):
    monkeypatch.delenv("LIBRARY_COLD_MAX_UPLOAD_SECONDS", raising=False)
    monkeypatch.delenv("LIBRARY_COLD_JOB_TIMEOUT_MINUTES", raising=False)
    monkeypatch.delenv("LIBRARY_COLD_JOB_END_RESERVE_MINUTES", raising=False)
    assert default_max_upload_seconds() == 95 * 60


def test_upload_deadline_from_github_run_started_at(monkeypatch):
    started = datetime(2026, 12, 24, 4, 0, 0, tzinfo=UTC)
    monkeypatch.setenv("GITHUB_RUN_STARTED_AT", started.strftime("%Y-%m-%dT%H:%M:%SZ"))
    monkeypatch.setenv("LIBRARY_COLD_JOB_TIMEOUT_SECONDS", "7200")
    monkeypatch.setenv("LIBRARY_COLD_JOB_END_RESERVE_SECONDS", "1500")
    deadline = upload_deadline_epoch()
    expected = (started + timedelta(seconds=7200 - 1500)).timestamp()
    assert deadline is not None
    assert abs(deadline - expected) < 0.001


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
        if "commit" in cmd:
            raise AssertionError(f"commit must not run: {cmd}")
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
    commit_cmds: list[list[str]] = []

    def runner(cmd: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
        nonlocal pushes
        if cmd[:3] == ["git", "add", "--"]:
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if cmd[:3] == ["git", "diff", "--cached"]:
            return subprocess.CompletedProcess(cmd, 1, "", "")
        if "commit" in cmd:
            commit_cmds.append(cmd)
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
    assert commit_cmds
    assert f"user.name={DEFAULT_GIT_USER_NAME}" in commit_cmds[0]
    assert f"user.email={DEFAULT_GIT_USER_EMAIL}" in commit_cmds[0]


def test_failed_push_unwinds_with_soft_reset(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LIBRARY_COLD_CHECKPOINT_PUSH", "1")
    repo = tmp_path / "repo"
    repo.mkdir()
    artifact = repo / "docs/data/library_cold_dual_write.json"
    artifact.parent.mkdir(parents=True)
    artifact.write_text('{"v":1}', encoding="utf-8")
    resets: list[list[str]] = []

    def runner(cmd: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
        if cmd[:3] == ["git", "add", "--"]:
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if cmd[:3] == ["git", "diff", "--cached"]:
            return subprocess.CompletedProcess(cmd, 1, "", "")
        if "commit" in cmd:
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if cmd[:2] == ["git", "fetch"]:
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if cmd[:2] == ["git", "rebase"]:
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if cmd[:2] == ["git", "push"]:
            return subprocess.CompletedProcess(cmd, 1, "", "rejected")
        if cmd[:3] == ["git", "reset", "--soft"]:
            resets.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "", "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    result = push_dual_write_checkpoint(
        repo,
        (artifact,),
        message="test checkpoint",
        max_attempts=1,
        runner=runner,
        sleep_fn=lambda *args: None,
    )
    assert not result.pushed
    assert not result.ok
    assert result.unwound_unpushed_commit
    assert resets and resets[-1][:4] == ["git", "reset", "--soft", "origin/main"]


def test_unwind_unpushed_checkpoint_commit_invokes_reset_soft():
    calls: list[list[str]] = []

    def runner(cmd: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    ok, detail = unwind_unpushed_checkpoint_commit(Path("/tmp/x"), runner=runner)
    assert ok
    assert "reset --soft" in detail
    assert ["git", "fetch", "origin", "main"] in calls
    assert ["git", "reset", "--soft", "origin/main"] in calls
