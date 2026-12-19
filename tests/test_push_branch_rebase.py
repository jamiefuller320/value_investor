"""Hunter-fix pushes rebase onto the remote branch, or skip a conflict."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "push_branch_rebase.sh"


def _git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=check,
        capture_output=True,
        text=True,
    )


def _pair(tmp_path: Path) -> tuple[Path, Path]:
    remote = tmp_path / "remote.git"
    work = tmp_path / "work"
    other = tmp_path / "other"
    _git(tmp_path, "init", "--bare", str(remote))
    _git(tmp_path, "-C", str(remote), "symbolic-ref", "HEAD", "refs/heads/main")
    _git(tmp_path, "clone", str(remote), str(work))
    _git(work, "config", "user.email", "test@example.com")
    _git(work, "config", "user.name", "test")
    (work / "README").write_text("base\n", encoding="utf-8")
    _git(work, "add", "README")
    _git(work, "commit", "-m", "seed")
    _git(work, "branch", "-M", "main")
    _git(work, "push", "-u", "origin", "main")
    _git(work, "checkout", "-b", "fix")
    _git(tmp_path, "clone", str(remote), str(other))
    _git(other, "config", "user.email", "test@example.com")
    _git(other, "config", "user.name", "test")
    _git(other, "checkout", "-b", "fix")
    return work, other


def _push(work: Path) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "HUNTER_PUSH_SLEEP_BASE": "0"}
    return subprocess.run(
        ["bash", str(SCRIPT), "fix"],
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_push_rebases_onto_an_unrelated_remote_commit(tmp_path: Path):
    work, other = _pair(tmp_path)
    (work / "local.txt").write_text("local\n", encoding="utf-8")
    _git(work, "add", "local.txt")
    _git(work, "commit", "-m", "local change")
    (other / "remote.txt").write_text("remote\n", encoding="utf-8")
    _git(other, "add", "remote.txt")
    _git(other, "commit", "-m", "remote change")
    _git(other, "push", "-u", "origin", "fix")

    result = _push(work)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == "pushed"
    _git(work, "fetch", "origin")
    assert _git(work, "show", "origin/fix:local.txt").stdout == "local\n"
    assert _git(work, "show", "origin/fix:remote.txt").stdout == "remote\n"


def test_push_skips_when_the_remote_commit_conflicts(tmp_path: Path):
    work, other = _pair(tmp_path)
    (work / "README").write_text("local\n", encoding="utf-8")
    _git(work, "add", "README")
    _git(work, "commit", "-m", "local readme")
    (other / "README").write_text("remote\n", encoding="utf-8")
    _git(other, "add", "README")
    _git(other, "commit", "-m", "remote readme")
    _git(other, "push", "-u", "origin", "fix")

    result = _push(work)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == "skipped"
    _git(work, "fetch", "origin")
    log = _git(work, "log", "origin/fix", "--format=%s").stdout
    assert "local readme" not in log
    assert _git(work, "show", "origin/fix:README").stdout == "remote\n"
