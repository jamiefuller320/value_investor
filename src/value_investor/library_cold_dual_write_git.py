"""Git commit + fetch/rebase/push for library cold dual-write checkpoints (in-run)."""

from __future__ import annotations

import os
import subprocess
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

DEFAULT_REMOTE = "origin"
DEFAULT_REF = "main"
DEFAULT_MAX_ATTEMPTS = 5
DEFAULT_SLEEP_BASE = 1.0
DEFAULT_SLEEP_CAP = 8.0

DEFAULT_GIT_USER_NAME = "github-actions[bot]"
DEFAULT_GIT_USER_EMAIL = "41898282+github-actions[bot]@users.noreply.github.com"

CMDRunner = Callable[[list[str], Path], subprocess.CompletedProcess[str]]


@dataclass(frozen=True)
class CheckpointPushResult:
    attempted: bool
    pushed: bool
    ok: bool
    detail: str
    unwound_unpushed_commit: bool = False

    def to_dict(self) -> dict[str, str | bool]:
        return {
            "attempted": self.attempted,
            "pushed": self.pushed,
            "ok": self.ok,
            "detail": self.detail,
            "unwound_unpushed_commit": self.unwound_unpushed_commit,
        }


def git_author_name() -> str:
    return (
        os.environ.get("GIT_AUTHOR_NAME", "").strip()
        or os.environ.get("GIT_COMMITTER_NAME", "").strip()
        or DEFAULT_GIT_USER_NAME
    )


def git_author_email() -> str:
    return (
        os.environ.get("GIT_AUTHOR_EMAIL", "").strip()
        or os.environ.get("GIT_COMMITTER_EMAIL", "").strip()
        or DEFAULT_GIT_USER_EMAIL
    )


def git_identity_config_args() -> list[str]:
    """``git -c`` flags so commits work when repo ``user.*`` is unset (GHA upload step)."""
    return [
        "-c",
        f"user.name={git_author_name()}",
        "-c",
        f"user.email={git_author_email()}",
    ]


def git_commit_command(message: str) -> list[str]:
    return ["git", *git_identity_config_args(), "commit", "-m", message]


def checkpoint_push_enabled() -> bool:
    raw = os.environ.get("LIBRARY_COLD_CHECKPOINT_PUSH", "1").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def _default_runner(cmd: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=cwd,
        text=True,
        capture_output=True,
        check=False,
        env=os.environ.copy(),
    )


def _sleep_backoff(attempt: int, base: float, cap: float) -> None:
    if base <= 0:
        return
    delay = min(cap, base * (2 ** max(0, attempt - 1)))
    time.sleep(delay * 0.5 + (delay * 0.5) * (time.time() % 1.0))


def unwind_unpushed_checkpoint_commit(
    repo_root: Path,
    *,
    remote: str = DEFAULT_REMOTE,
    ref: str = DEFAULT_REF,
    runner: CMDRunner | None = None,
) -> tuple[bool, str]:
    """Drop an unpushed checkpoint commit but keep its file changes staged (``reset --soft``)."""
    run = runner or _default_runner
    root = Path(repo_root).resolve()
    remote_ref = f"{remote}/{ref}"
    fetch = run(["git", "fetch", remote, ref], root)
    if fetch.returncode != 0:
        return False, f"fetch failed: {(fetch.stderr or fetch.stdout or '')[:200]}"
    reset = run(["git", "reset", "--soft", remote_ref], root)
    if reset.returncode != 0:
        return False, f"reset --soft failed: {(reset.stderr or reset.stdout or '')[:200]}"
    return True, f"reset --soft {remote_ref}"


def push_dual_write_checkpoint(
    repo_root: Path,
    artifact_paths: Sequence[Path],
    *,
    message: str,
    remote: str = DEFAULT_REMOTE,
    ref: str = DEFAULT_REF,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    sleep_base: float = DEFAULT_SLEEP_BASE,
    sleep_cap: float = DEFAULT_SLEEP_CAP,
    runner: CMDRunner | None = None,
    sleep_fn: Callable[[int, float, float], None] | None = None,
) -> CheckpointPushResult:
    """Commit ``artifact_paths`` and push onto ``remote``/``ref`` with fetch+rebase retries.

    Never force-pushes. Failures are reported in the result and must not propagate to callers.
    When a commit lands locally but every push attempt fails, unwinds with ``reset --soft`` so
    the final ``gha_commit_artifacts.sh`` step still sees a dirty tree.
    """
    if not checkpoint_push_enabled():
        return CheckpointPushResult(
            attempted=False,
            pushed=False,
            ok=True,
            detail="checkpoint push disabled",
        )
    run = runner or _default_runner
    sleep = sleep_fn or _sleep_backoff
    root = Path(repo_root).resolve()
    rel_paths = [str(p.relative_to(root)) if p.is_absolute() else str(p) for p in artifact_paths]
    existing = [path for path in rel_paths if (root / path).is_file()]
    if not existing:
        return CheckpointPushResult(
            attempted=False,
            pushed=False,
            ok=True,
            detail="no artifact files to commit",
        )

    add = run(["git", "add", "--", *existing], root)
    if add.returncode != 0:
        return CheckpointPushResult(
            attempted=True,
            pushed=False,
            ok=False,
            detail=f"git add failed: {(add.stderr or add.stdout or '')[:300]}",
        )

    diff = run(["git", "diff", "--cached", "--quiet"], root)
    if diff.returncode == 0:
        return CheckpointPushResult(
            attempted=True,
            pushed=False,
            ok=True,
            detail="no staged changes",
        )

    commit = run(git_commit_command(message), root)
    if commit.returncode != 0:
        return CheckpointPushResult(
            attempted=True,
            pushed=False,
            ok=False,
            detail=f"git commit failed: {(commit.stderr or commit.stdout or '')[:300]}",
        )

    remote_ref = f"{remote}/{ref}"
    last_detail = ""
    for attempt in range(1, max(1, int(max_attempts)) + 1):
        fetch = run(["git", "fetch", remote, ref], root)
        if fetch.returncode != 0:
            last_detail = f"fetch failed: {(fetch.stderr or fetch.stdout or '')[:200]}"
            sleep(attempt, sleep_base, sleep_cap)
            continue

        rebase = run(
            ["git", "rebase", "--merge", remote_ref],
            root,
        )
        if rebase.returncode != 0:
            run(["git", "rebase", "--abort"], root)
            last_detail = f"rebase failed: {(rebase.stderr or rebase.stdout or '')[:200]}"
            sleep(attempt, sleep_base, sleep_cap)
            continue

        push = run(["git", "push", remote, f"HEAD:{ref}"], root)
        if push.returncode == 0:
            return CheckpointPushResult(
                attempted=True,
                pushed=True,
                ok=True,
                detail=f"pushed on attempt {attempt}",
            )
        last_detail = f"push rejected: {(push.stderr or push.stdout or '')[:200]}"
        sleep(attempt, sleep_base, sleep_cap)

    unwound, unwind_detail = unwind_unpushed_checkpoint_commit(
        root,
        remote=remote,
        ref=ref,
        runner=run,
    )
    detail = last_detail or "push failed"
    if unwound:
        detail = f"{detail}; {unwind_detail}"
    return CheckpointPushResult(
        attempted=True,
        pushed=False,
        ok=False,
        detail=detail,
        unwound_unpushed_commit=unwound,
    )
