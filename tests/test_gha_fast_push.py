"""Unit tests for scripts/gha_fast_push.sh helpers."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path


def _bash_snippet(snippet: str) -> subprocess.CompletedProcess[str]:
    lib = Path("scripts/gha_fast_push.sh").resolve()
    return subprocess.run(
        ["bash", "-c", f'source "{lib}"; {snippet}'],
        capture_output=True,
        text=True,
        env={**os.environ, "RACE_RETRY_SLEEP": "0"},
    )


def test_main_moved_under_push_detects_fetch_first(tmp_path: Path):
    log = tmp_path / "push.log"
    log.write_text(
        " ! [rejected] HEAD -> main (fetch first)\nerror: failed to push some refs\n",
        encoding="utf-8",
    )
    proc = _bash_snippet(f'main_moved_under_push "{log}" && echo yes || echo no')
    assert proc.returncode == 0
    assert proc.stdout.strip() == "yes"


def test_main_moved_under_push_ignores_hook_errors(tmp_path: Path):
    log = tmp_path / "push.log"
    log.write_text("remote: error: GH006: Protected branch hook declined\n", encoding="utf-8")
    proc = _bash_snippet(f'main_moved_under_push "{log}" && echo yes || echo no')
    assert proc.returncode == 0
    assert proc.stdout.strip() == "no"


def test_fast_push_sleep_zero_base_is_instant():
    proc = _bash_snippet("fast_push_sleep 1 0 8")
    assert proc.returncode == 0


def test_paths_present_in_ref_includes_stash_untracked_blob(tmp_path: Path):
    work = tmp_path / "work"
    work.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=work, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "t@example.com"],
        cwd=work,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "t"],
        cwd=work,
        check=True,
        capture_output=True,
    )
    (work / "docs").mkdir()
    (work / "docs" / "ingest_health_log.json").write_text("{}\n", encoding="utf-8")
    subprocess.run(["git", "add", "docs"], cwd=work, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "s"], cwd=work, check=True, capture_output=True)
    body = (
        work
        / "docs"
        / "data"
        / "research"
        / "BT-A.L"
        / "sources"
        / "filings"
        / "bodies"
        / "53a58f03dbad7866.txt"
    )
    body.parent.mkdir(parents=True)
    body.write_text("new body\n", encoding="utf-8")
    subprocess.run(
        ["git", "stash", "push", "-u", "-m", "t", "--", "docs/data/research"],
        cwd=work,
        check=True,
        capture_output=True,
    )
    path = "docs/data/research/BT-A.L/sources/filings/bodies/53a58f03dbad7866.txt"
    list_file = tmp_path / "paths.txt"
    list_file.write_text(f"{path}\n", encoding="utf-8")
    proc = _bash_snippet(
        f'cd "{work}"; ref=$(git stash list --format="%gd %s" | awk \'/t/{{print $1; exit}}\'); '
        f'paths_present_in_ref "$ref" "{list_file}"'
    )
    assert proc.returncode == 0
    assert proc.stdout.strip() == path


def test_stash_pathspec_for_deleted_body_uses_bodies_dir(tmp_path: Path):
    work = tmp_path / "work"
    work.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=work, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "t@example.com"],
        cwd=work,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "t"],
        cwd=work,
        check=True,
        capture_output=True,
    )
    body = (
        work
        / "docs"
        / "data"
        / "research"
        / "BT-A.L"
        / "sources"
        / "filings"
        / "bodies"
        / "dead.txt"
    )
    body.parent.mkdir(parents=True)
    body.write_text("x\n", encoding="utf-8")
    subprocess.run(["git", "add", "docs"], cwd=work, check=True)
    subprocess.run(["git", "commit", "-m", "s"], cwd=work, check=True, capture_output=True)
    body.unlink()
    subprocess.run(
        ["git", "add", "-u", "docs/data/research/BT-A.L/sources/filings/bodies/dead.txt"],
        cwd=work,
        check=True,
    )
    lib = Path("scripts/gha_fast_push.sh").resolve()
    path = "docs/data/research/BT-A.L/sources/filings/bodies/dead.txt"
    proc = subprocess.run(
        ["bash", "-c", f'source "{lib}"; stash_pathspec_for_dirty_path "{path}"'],
        cwd=work,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    assert proc.stdout == "docs/data/research/BT-A.L/sources/filings/bodies"


def test_discard_unstashed_worktree_clears_leftover_dirty(tmp_path: Path):
    work = tmp_path / "work"
    work.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=work, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "t@example.com"],
        cwd=work,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "t"],
        cwd=work,
        check=True,
        capture_output=True,
    )
    data = work / "docs" / "data"
    data.mkdir(parents=True)
    (data / "ops_status.json").write_text('{"run_at":"committed"}\n', encoding="utf-8")
    subprocess.run(["git", "add", "docs/data/ops_status.json"], cwd=work, check=True)
    subprocess.run(["git", "commit", "-m", "seed"], cwd=work, check=True, capture_output=True)
    (data / "ops_status.json").write_text('{"run_at":"dirty"}\n', encoding="utf-8")
    (data / "automation.json").write_text("{}\n", encoding="utf-8")
    proc = _bash_snippet(f'cd "{work}" && discard_unstashed_worktree')
    assert proc.returncode == 0
    status = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=work,
        check=True,
        capture_output=True,
        text=True,
    )
    assert status.stdout.strip() == ""
    assert (data / "ops_status.json").read_text(encoding="utf-8") == '{"run_at":"committed"}\n'
    assert not (data / "automation.json").exists()


def test_try_rebase_onto_reports_empty_when_no_delta(tmp_path: Path):
    work = tmp_path / "work"
    work.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=work, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "t@example.com"],
        cwd=work,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "t"],
        cwd=work,
        check=True,
        capture_output=True,
    )
    (work / "f.txt").write_text("a\n", encoding="utf-8")
    subprocess.run(["git", "add", "f.txt"], cwd=work, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "seed"], cwd=work, check=True, capture_output=True)
    onto = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=work, text=True).strip()
    proc = _bash_snippet(
        f'cd "{work}" && try_rebase_onto "{onto}"',
    )
    assert proc.returncode == 0
    assert proc.stdout.strip() == "empty"
