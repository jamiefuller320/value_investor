"""Regression: ingest artifact push must not commit stale ops_status overlays."""

from __future__ import annotations

import os
import subprocess
import textwrap
from pathlib import Path


def _git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=check,
        capture_output=True,
        text=True,
    )


def test_push_ingest_artifacts_does_not_commit_stale_ops_status(tmp_path: Path):
    """
    Simulate the race that clobbered ops_status.json on 2026-08-27:

    1. Job starts on main with ops_status=old
    2. Concurrent ops-monitor updates ops_status=new on origin/main
    3. Ingest restores docs/data from stash WIP tree (includes old ops_status)
    4. Commit must not include ops_status — only ingest allowlisted paths
    """
    remote = tmp_path / "remote.git"
    work = tmp_path / "work"
    _git(tmp_path, "init", "--bare", str(remote))
    _git(tmp_path, "-C", str(remote), "symbolic-ref", "HEAD", "refs/heads/main")
    _git(tmp_path, "clone", str(remote), str(work))
    _git(work, "config", "user.email", "test@example.com")
    _git(work, "config", "user.name", "test")

    data = work / "docs" / "data"
    data.mkdir(parents=True)
    (data / "ops_status.json").write_text('{"run_at":"old","overall":"ok"}\n', encoding="utf-8")
    (data / "ingest_health_log.json").write_text('{"entries":[]}\n', encoding="utf-8")
    (work / "scripts").mkdir()
    for name in ("push_ingest_loop_artifacts.sh", "gha_fast_push.sh"):
        script = work / "scripts" / name
        script.write_text(Path("scripts", name).read_text(encoding="utf-8"), encoding="utf-8")
        os.chmod(script, 0o755)

    _git(work, "add", "docs/data/ops_status.json", "docs/data/ingest_health_log.json", "scripts")
    _git(work, "commit", "-m", "seed")
    _git(work, "branch", "-M", "main")
    _git(work, "push", "-u", "origin", "main")

    # Concurrent ops-monitor update on a second clone.
    other = tmp_path / "other"
    _git(tmp_path, "clone", str(remote), str(other))
    _git(other, "config", "user.email", "test@example.com")
    _git(other, "config", "user.name", "test")
    other_ops = other / "docs" / "data" / "ops_status.json"
    assert other_ops.exists(), _git(other, "ls-files").stdout
    other_ops.write_text(
        '{"run_at":"new","overall":"fail","findings":[1]}\n',
        encoding="utf-8",
    )
    _git(other, "add", "docs/data/ops_status.json")
    _git(other, "commit", "-m", "chore: ops monitor")
    _git(other, "push", "origin", "main")

    # Ingest job still on old tip: modify health log only.
    (data / "ingest_health_log.json").write_text(
        '{"entries":[{"ok":true}]}\n',
        encoding="utf-8",
    )

    env = {**os.environ, "MAX_ATTEMPTS": "2"}
    result = subprocess.run(
        ["bash", "scripts/push_ingest_loop_artifacts.sh", "chore: weekday ingest loop [skip ci]"],
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, textwrap.dedent(
        f"""
        push script failed
        stdout: {result.stdout}
        stderr: {result.stderr}
        """
    )

    _git(work, "fetch", "origin")
    ops = _git(work, "show", "origin/main:docs/data/ops_status.json").stdout
    health = _git(work, "show", "origin/main:docs/data/ingest_health_log.json").stdout
    assert '"run_at":"new"' in ops, f"ops_status was clobbered:\n{ops}"
    assert '"ok": true' in health.replace(" ", "") or '"ok":true' in health.replace(" ", "")


def test_narrow_stash_push_survives_leftover_dirty_ops_status(tmp_path: Path):
    """Partial stash leaves ops_status dirty locally; overlay must reset before checkout."""
    remote = tmp_path / "remote.git"
    work = tmp_path / "work"
    _git(tmp_path, "init", "--bare", str(remote))
    _git(tmp_path, "-C", str(remote), "symbolic-ref", "HEAD", "refs/heads/main")
    _git(tmp_path, "clone", str(remote), str(work))
    _git(work, "config", "user.email", "test@example.com")
    _git(work, "config", "user.name", "test")

    data = work / "docs" / "data"
    data.mkdir(parents=True)
    (data / "ops_status.json").write_text('{"run_at":"old","overall":"ok"}\n', encoding="utf-8")
    (data / "ingest_health_log.json").write_text('{"entries":[]}\n', encoding="utf-8")
    (work / "scripts").mkdir()
    for name in ("push_ingest_loop_artifacts.sh", "gha_fast_push.sh"):
        script = work / "scripts" / name
        script.write_text(Path("scripts", name).read_text(encoding="utf-8"), encoding="utf-8")
        os.chmod(script, 0o755)

    _git(work, "add", "docs/data/ops_status.json", "docs/data/ingest_health_log.json", "scripts")
    _git(work, "commit", "-m", "seed")
    _git(work, "branch", "-M", "main")
    _git(work, "push", "-u", "origin", "main")

    other = tmp_path / "other"
    _git(tmp_path, "clone", str(remote), str(other))
    _git(other, "config", "user.email", "test@example.com")
    _git(other, "config", "user.name", "test")
    (other / "docs" / "data" / "ops_status.json").write_text(
        '{"run_at":"new","overall":"fail"}\n',
        encoding="utf-8",
    )
    _git(other, "add", "docs/data/ops_status.json")
    _git(other, "commit", "-m", "chore: ops monitor")
    _git(other, "push", "origin", "main")

    (data / "ingest_health_log.json").write_text('{"entries":[{"ok":true}]}\n', encoding="utf-8")
    (data / "ops_status.json").write_text(
        '{"run_at":"stale-local","overall":"ok"}\n', encoding="utf-8"
    )

    result = subprocess.run(
        ["bash", "scripts/push_ingest_loop_artifacts.sh", "chore: weekday ingest loop [skip ci]"],
        cwd=work,
        env={**os.environ, "MAX_ATTEMPTS": "2"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, textwrap.dedent(
        f"""
        push script failed
        stdout: {result.stdout}
        stderr: {result.stderr}
        """
    )

    _git(work, "fetch", "origin")
    ops = _git(work, "show", "origin/main:docs/data/ops_status.json").stdout
    health = _git(work, "show", "origin/main:docs/data/ingest_health_log.json").stdout
    log = _git(work, "log", "origin/main", "--format=%s").stdout
    assert '"run_at":"new"' in ops.replace(" ", ""), f"ops_status was clobbered:\n{ops}"
    assert '"stale-local"' not in ops
    assert '"ok":true' in health.replace(" ", "") or '"ok": true' in health
    assert "weekday ingest loop" in log


def test_push_restores_untracked_filing_body_from_stash(tmp_path: Path):
    """Regression: untracked bodies live on stash^3; overlay must not pathspec-fail."""
    remote = tmp_path / "remote.git"
    work = tmp_path / "work"
    _git(tmp_path, "init", "--bare", str(remote))
    _git(tmp_path, "-C", str(remote), "symbolic-ref", "HEAD", "refs/heads/main")
    _git(tmp_path, "clone", str(remote), str(work))
    _git(work, "config", "user.email", "test@example.com")
    _git(work, "config", "user.name", "test")

    data = work / "docs" / "data"
    data.mkdir(parents=True)
    (data / "ingest_health_log.json").write_text('{"entries":[]}\n', encoding="utf-8")
    (work / "scripts").mkdir()
    for name in ("push_ingest_loop_artifacts.sh", "gha_fast_push.sh"):
        script = work / "scripts" / name
        script.write_text(Path("scripts", name).read_text(encoding="utf-8"), encoding="utf-8")
        os.chmod(script, 0o755)

    _git(work, "add", "docs/data/ingest_health_log.json", "scripts")
    _git(work, "commit", "-m", "seed")
    _git(work, "branch", "-M", "main")
    _git(work, "push", "-u", "origin", "main")

    body = data / "research" / "BT-A.L" / "sources" / "filings" / "bodies" / "53a58f03dbad7866.txt"
    body.parent.mkdir(parents=True)
    body.write_text("new filing body\n", encoding="utf-8")
    (data / "ingest_health_log.json").write_text('{"entries":[{"ok":true}]}\n', encoding="utf-8")

    result = subprocess.run(
        ["bash", "scripts/push_ingest_loop_artifacts.sh", "chore: weekday ingest loop [skip ci]"],
        cwd=work,
        env={**os.environ, "MAX_ATTEMPTS": "2"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, textwrap.dedent(
        f"""
        push script failed
        stdout: {result.stdout}
        stderr: {result.stderr}
        """
    )
    assert "pathspec" not in (result.stdout + result.stderr).lower()
    _git(work, "fetch", "origin")
    health = _git(work, "show", "origin/main:docs/data/ingest_health_log.json").stdout
    on_main = _git(
        work,
        "show",
        "origin/main:docs/data/research/BT-A.L/sources/filings/bodies/53a58f03dbad7866.txt",
        check=False,
    )
    assert '"ok":true' in health.replace(" ", "") or '"ok": true' in health
    assert on_main.returncode == 0, on_main.stderr
    assert "new filing body" in on_main.stdout


def test_stash_push_handles_deleted_research_body_path(tmp_path: Path):
    """Regression for ingest-loop run 51872240549 (narrow stash + deleted filing body)."""
    remote = tmp_path / "remote.git"
    work = tmp_path / "work"
    _git(tmp_path, "init", "--bare", str(remote))
    _git(tmp_path, "-C", str(remote), "symbolic-ref", "HEAD", "refs/heads/main")
    _git(tmp_path, "clone", str(remote), str(work))
    _git(work, "config", "user.email", "test@example.com")
    _git(work, "config", "user.name", "test")

    data = work / "docs" / "data"
    body = data / "research" / "BT-A.L" / "sources" / "filings" / "bodies" / "53a58f03dbad7866.txt"
    body.parent.mkdir(parents=True)
    body.write_text("filing body\n", encoding="utf-8")
    (data / "ingest_health_log.json").write_text('{"entries":[]}\n', encoding="utf-8")
    (work / "scripts").mkdir()
    for name in ("push_ingest_loop_artifacts.sh", "gha_fast_push.sh"):
        script = work / "scripts" / name
        script.write_text(Path("scripts", name).read_text(encoding="utf-8"), encoding="utf-8")
        os.chmod(script, 0o755)

    _git(work, "add", "docs/data", "scripts")
    _git(work, "commit", "-m", "seed")
    _git(work, "branch", "-M", "main")
    _git(work, "push", "-u", "origin", "main")

    body.unlink()
    (data / "ingest_health_log.json").write_text(
        '{"entries":[{"ok":true}]}\n',
        encoding="utf-8",
    )

    result = subprocess.run(
        ["bash", "scripts/push_ingest_loop_artifacts.sh", "chore: weekday ingest loop [skip ci]"],
        cwd=work,
        env={**os.environ, "MAX_ATTEMPTS": "2"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, textwrap.dedent(
        f"""
        push script failed
        stdout: {result.stdout}
        stderr: {result.stderr}
        """
    )

    assert "pathspec" not in (result.stdout + result.stderr).lower()
    _git(work, "fetch", "origin")
    health = _git(work, "show", "origin/main:docs/data/ingest_health_log.json").stdout
    assert '"ok":true' in health.replace(" ", "") or '"ok": true' in health


def test_stash_push_two_deleted_bodies_in_different_tickers(tmp_path: Path):
    remote = tmp_path / "remote.git"
    work = tmp_path / "work"
    _git(tmp_path, "init", "--bare", str(remote))
    _git(tmp_path, "-C", str(remote), "symbolic-ref", "HEAD", "refs/heads/main")
    _git(tmp_path, "clone", str(remote), str(work))
    _git(work, "config", "user.email", "test@example.com")
    _git(work, "config", "user.name", "test")

    data = work / "docs" / "data"
    body_a = data / "research" / "BT-A.L" / "sources" / "filings" / "bodies" / "aaa.txt"
    body_b = data / "research" / "VOD.L" / "sources" / "filings" / "bodies" / "bbb.txt"
    body_a.parent.mkdir(parents=True)
    body_b.parent.mkdir(parents=True)
    body_a.write_text("a\n", encoding="utf-8")
    body_b.write_text("b\n", encoding="utf-8")
    (data / "ingest_health_log.json").write_text('{"entries":[]}\n', encoding="utf-8")
    (work / "scripts").mkdir()
    for name in ("push_ingest_loop_artifacts.sh", "gha_fast_push.sh"):
        script = work / "scripts" / name
        script.write_text(Path("scripts", name).read_text(encoding="utf-8"), encoding="utf-8")
        os.chmod(script, 0o755)

    _git(work, "add", "docs/data", "scripts")
    _git(work, "commit", "-m", "seed")
    _git(work, "branch", "-M", "main")
    _git(work, "push", "-u", "origin", "main")

    body_a.unlink()
    body_b.unlink()
    (data / "ingest_health_log.json").write_text('{"entries":[{"ok":true}]}\n', encoding="utf-8")
    _git(work, "add", "-u", "docs/data/research/BT-A.L/sources/filings/bodies/aaa.txt")
    _git(work, "add", "-u", "docs/data/research/VOD.L/sources/filings/bodies/bbb.txt")

    result = subprocess.run(
        ["bash", "scripts/push_ingest_loop_artifacts.sh", "chore: weekday ingest loop [skip ci]"],
        cwd=work,
        env={**os.environ, "MAX_ATTEMPTS": "2"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, textwrap.dedent(
        f"""
        push script failed
        stdout: {result.stdout}
        stderr: {result.stderr}
        """
    )
    assert "pathspec" not in (result.stdout + result.stderr).lower()


def test_push_preserves_untouched_engineering_tasks(tmp_path: Path):
    """
    Reproduce the 2026-09-11 hunter auto-merge break:

    1. Job starts on main without eng-20260911-02
    2. Concurrent engineering-queue adds eng-20260911-02 (pr_open) on origin/main
    3. Weekday ingest only updates health log — must not restore stale tasks JSON
    """
    remote = tmp_path / "remote.git"
    work = tmp_path / "work"
    _git(tmp_path, "init", "--bare", str(remote))
    _git(tmp_path, "-C", str(remote), "symbolic-ref", "HEAD", "refs/heads/main")
    _git(tmp_path, "clone", str(remote), str(work))
    _git(work, "config", "user.email", "test@example.com")
    _git(work, "config", "user.name", "test")

    data = work / "docs" / "data"
    data.mkdir(parents=True)
    (data / "engineering_tasks.json").write_text(
        '{"tasks":[{"id":"eng-old","status":"pr_open"}]}\n',
        encoding="utf-8",
    )
    (data / "ingest_health_log.json").write_text('{"entries":[]}\n', encoding="utf-8")
    (work / "scripts").mkdir()
    for name in ("push_ingest_loop_artifacts.sh", "gha_fast_push.sh"):
        script = work / "scripts" / name
        script.write_text(Path("scripts", name).read_text(encoding="utf-8"), encoding="utf-8")
        os.chmod(script, 0o755)

    _git(
        work,
        "add",
        "docs/data/engineering_tasks.json",
        "docs/data/ingest_health_log.json",
        "scripts",
    )
    _git(work, "commit", "-m", "seed")
    _git(work, "branch", "-M", "main")
    _git(work, "push", "-u", "origin", "main")

    other = tmp_path / "other"
    _git(tmp_path, "clone", str(remote), str(other))
    _git(other, "config", "user.email", "test@example.com")
    _git(other, "config", "user.name", "test")
    (other / "docs" / "data" / "engineering_tasks.json").write_text(
        '{"tasks":[{"id":"eng-20260911-02","status":"pr_open"},'
        '{"id":"eng-old","status":"merged"}]}\n',
        encoding="utf-8",
    )
    _git(other, "add", "docs/data/engineering_tasks.json")
    _git(other, "commit", "-m", "chore: engineering queue recovery")
    _git(other, "push", "origin", "main")

    (data / "ingest_health_log.json").write_text(
        '{"entries":[{"ok":true}]}\n',
        encoding="utf-8",
    )

    env = {**os.environ, "MAX_ATTEMPTS": "2"}
    result = subprocess.run(
        ["bash", "scripts/push_ingest_loop_artifacts.sh", "chore: weekday ingest loop [skip ci]"],
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, textwrap.dedent(
        f"""
        push script failed
        stdout: {result.stdout}
        stderr: {result.stderr}
        """
    )

    _git(work, "fetch", "origin")
    tasks = _git(work, "show", "origin/main:docs/data/engineering_tasks.json").stdout
    health = _git(work, "show", "origin/main:docs/data/ingest_health_log.json").stdout
    assert "eng-20260911-02" in tasks, f"engineering_tasks.json was clobbered:\n{tasks}"
    assert '"status":"pr_open"' in tasks.replace(" ", "") or '"status": "pr_open"' in tasks
    assert '"ok": true' in health.replace(" ", "") or '"ok":true' in health.replace(" ", "")


def test_push_retries_when_main_moves_during_the_push(tmp_path: Path):
    """12 Dec 2026 ingest-loop runs failed after four fetch-first rejections.

    MAX_ATTEMPTS stays 2 here. The main-moved retries are what carry the commit.
    """
    remote = tmp_path / "remote.git"
    work = tmp_path / "work"
    other = tmp_path / "other"
    _git(tmp_path, "init", "--bare", str(remote))
    _git(tmp_path, "-C", str(remote), "symbolic-ref", "HEAD", "refs/heads/main")
    _git(tmp_path, "clone", str(remote), str(work))
    _git(work, "config", "user.email", "test@example.com")
    _git(work, "config", "user.name", "test")

    data = work / "docs" / "data"
    data.mkdir(parents=True)
    (data / "ops_status.json").write_text('{"run_at":"old"}\n', encoding="utf-8")
    (data / "ingest_health_log.json").write_text('{"entries":[]}\n', encoding="utf-8")
    (work / "scripts").mkdir()
    for name in ("push_ingest_loop_artifacts.sh", "gha_fast_push.sh"):
        script = work / "scripts" / name
        script.write_text(Path("scripts", name).read_text(encoding="utf-8"), encoding="utf-8")
        os.chmod(script, 0o755)
    _git(work, "add", "docs/data", "scripts")
    _git(work, "commit", "-m", "seed")
    _git(work, "branch", "-M", "main")
    _git(work, "push", "-u", "origin", "main")

    _git(tmp_path, "clone", str(remote), str(other))
    _git(other, "config", "user.email", "test@example.com")
    _git(other, "config", "user.name", "test")

    (data / "ingest_health_log.json").write_text(
        '{"entries":[{"ok":true}]}\n',
        encoding="utf-8",
    )

    git_real = shutil_which_git()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    advance = tmp_path / "advance.sh"
    advance.write_text(
        "\n".join(
            [
                "#!/bin/bash",
                "set -euo pipefail",
                'n=$(cat "$RACE_COUNT_FILE")',
                f'printf \'%s\\n\' "{{\\"run_at\\":\\"raced-$n\\"}}" > {other}/docs/data/ops_status.json',
                f"{git_real} -C {other} add docs/data/ops_status.json",
                f'{git_real} -C {other} commit -m "chore: racing ops $n [skip ci]"',
                f"{git_real} -C {other} push origin HEAD:main",
                "",
            ]
        ),
        encoding="utf-8",
    )
    advance.chmod(0o755)
    wrapper = bin_dir / "git"
    wrapper.write_text(
        textwrap.dedent(
            """\
            #!/bin/bash
            set -u
            real="$GIT_REAL"
            is_main_push=0
            if [ "${1:-}" = "push" ]; then
              for arg in "$@"; do
                if [ "$arg" = "HEAD:main" ]; then
                  is_main_push=1
                  break
                fi
              done
            fi
            if [ "$is_main_push" -eq 1 ]; then
              n=0
              if [ -f "$RACE_COUNT_FILE" ]; then
                n=$(cat "$RACE_COUNT_FILE")
              fi
              n=$((n + 1))
              printf '%s\\n' "$n" > "$RACE_COUNT_FILE"
              if [ "$n" -le "${RACE_REJECTS:-0}" ]; then
                bash "$RACE_ADVANCE_SCRIPT" || exit 1
              fi
            fi
            exec "$real" "$@"
            """
        ),
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
        "GIT_REAL": git_real,
        "RACE_COUNT_FILE": str(tmp_path / "push_count"),
        "RACE_ADVANCE_SCRIPT": str(advance),
        "RACE_REJECTS": "3",
        "MAX_ATTEMPTS": "2",
        "RACE_MAX_ATTEMPTS": "6",
        "RACE_RETRY_SLEEP": "0",
        "PUSH_BACKOFF_SECONDS": "0",
    }
    result = subprocess.run(
        ["bash", "scripts/push_ingest_loop_artifacts.sh", "chore: weekday ingest loop [skip ci]"],
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, textwrap.dedent(
        f"""
        push script failed
        stdout: {result.stdout}
        stderr: {result.stderr}
        """
    )
    assert "Main moved — retrying" in result.stdout
    assert "overlay fallback" not in result.stderr
    windows = [
        int(line.split("=", 1)[1])
        for line in result.stdout.splitlines()
        if line.startswith("rebase-retry-ms=")
    ]
    assert windows and max(windows) < 5000, result.stdout + "\n" + result.stderr
    assert int((tmp_path / "push_count").read_text(encoding="utf-8")) == 4

    _git(work, "fetch", "origin")
    health = _git(work, "show", "origin/main:docs/data/ingest_health_log.json").stdout
    ops = _git(work, "show", "origin/main:docs/data/ops_status.json").stdout
    assert '"ok":true' in health.replace(" ", "")
    assert '"run_at":"raced-3"' in ops.replace(" ", "")


def shutil_which_git() -> str:
    import shutil

    found = shutil.which("git")
    assert found
    return found
