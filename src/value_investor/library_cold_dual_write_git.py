"""Git commit + fetch/push for library cold dual-write checkpoints (in-run)."""

from __future__ import annotations

import os
import random
import subprocess
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

DEFAULT_REMOTE = "origin"
DEFAULT_REF = "main"
DEFAULT_MAX_ATTEMPTS = 12
DEFAULT_SLEEP_BASE = 1.0
DEFAULT_SLEEP_CAP = 16.0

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
    push_attempts: int = 0

    def to_dict(self) -> dict[str, str | bool | int]:
        return {
            "attempted": self.attempted,
            "pushed": self.pushed,
            "ok": self.ok,
            "detail": self.detail,
            "unwound_unpushed_commit": self.unwound_unpushed_commit,
            "push_attempts": self.push_attempts,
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
    time.sleep(delay * 0.5 + random.random() * delay * 0.5)


def restore_artifact_files(repo_root: Path, contents: dict[str, bytes]) -> None:
    root = Path(repo_root).resolve()
    for rel, data in contents.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def leave_artifacts_dirty_for_final_commit(
    repo_root: Path,
    artifact_paths: Sequence[str],
    *,
    remote: str = DEFAULT_REMOTE,
    ref: str = DEFAULT_REF,
    runner: CMDRunner | None = None,
) -> tuple[bool, str]:
    """After failed pushes, reset to ``origin/main`` and rewrite artifacts for ``gha_commit``."""
    run = runner or _default_runner
    root = Path(repo_root).resolve()
    contents: dict[str, bytes] = {}
    for rel in artifact_paths:
        path = root / rel
        if path.is_file():
            contents[rel] = path.read_bytes()
    if not contents:
        return False, "no artifact bytes to retain"
    remote_ref = f"{remote}/{ref}"
    fetch = run(["git", "fetch", remote, ref], root)
    if fetch.returncode != 0:
        return False, f"fetch failed: {(fetch.stderr or fetch.stdout or '')[:200]}"
    reset = run(["git", "reset", "--mixed", remote_ref], root)
    if reset.returncode != 0:
        return False, f"reset --mixed failed: {(reset.stderr or reset.stdout or '')[:200]}"
    restore_artifact_files(root, contents)
    add = run(["git", "add", "--", *contents.keys()], root)
    if add.returncode != 0:
        return False, f"git add failed: {(add.stderr or add.stdout or '')[:200]}"
    return True, f"artifacts restaged against {remote_ref}"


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
    """Commit artifact JSON on top of fresh ``origin/main`` and push (overlay, no rebase).

    Never force-pushes. Reads artifact bytes from disk, hard-resets to ``origin/main``,
    rewrites those files, commits, and pushes. Retries with jitter when ``main`` moves.
    On total failure, restages artifacts on a mixed reset so the final commit step can push.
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

    try:
        file_map = {rel: (root / rel).read_bytes() for rel in existing}
    except OSError as exc:
        return CheckpointPushResult(
            attempted=True,
            pushed=False,
            ok=False,
            detail=f"read artifacts failed: {exc}"[:300],
        )

    remote_ref = f"{remote}/{ref}"
    last_detail = ""
    attempts = 0
    for attempt in range(1, max(1, int(max_attempts)) + 1):
        attempts = attempt
        fetch = run(["git", "fetch", remote, ref], root)
        if fetch.returncode != 0:
            last_detail = f"fetch failed: {(fetch.stderr or fetch.stdout or '')[:200]}"
            sleep(attempt, sleep_base, sleep_cap)
            continue

        hard = run(["git", "reset", "--hard", remote_ref], root)
        if hard.returncode != 0:
            last_detail = f"reset --hard failed: {(hard.stderr or hard.stdout or '')[:200]}"
            sleep(attempt, sleep_base, sleep_cap)
            continue

        restore_artifact_files(root, file_map)
        add = run(["git", "add", "--", *existing], root)
        if add.returncode != 0:
            last_detail = f"git add failed: {(add.stderr or add.stdout or '')[:200]}"
            sleep(attempt, sleep_base, sleep_cap)
            continue

        diff = run(["git", "diff", "--cached", "--quiet"], root)
        if diff.returncode == 0:
            return CheckpointPushResult(
                attempted=True,
                pushed=True,
                ok=True,
                detail="already on origin",
                push_attempts=attempt,
            )

        commit = run(git_commit_command(message), root)
        if commit.returncode != 0:
            last_detail = f"git commit failed: {(commit.stderr or commit.stdout or '')[:300]}"
            sleep(attempt, sleep_base, sleep_cap)
            continue

        push = run(["git", "push", remote, f"HEAD:{ref}"], root)
        if push.returncode == 0:
            return CheckpointPushResult(
                attempted=True,
                pushed=True,
                ok=True,
                detail=f"pushed on attempt {attempt}",
                push_attempts=attempt,
            )
        err = (push.stderr or push.stdout or "")[:240]
        if "non-fast-forward" in err.lower() or "rejected" in err.lower():
            last_detail = f"push rejected (non-fast-forward): {err}"
        else:
            last_detail = f"push failed: {err}"
        sleep(attempt, sleep_base, sleep_cap)

    restaged, restage_detail = leave_artifacts_dirty_for_final_commit(
        root,
        existing,
        remote=remote,
        ref=ref,
        runner=run,
    )
    detail = last_detail or "push failed"
    if restaged:
        detail = f"{detail}; {restage_detail}"
    return CheckpointPushResult(
        attempted=True,
        pushed=False,
        ok=False,
        detail=detail,
        unwound_unpushed_commit=restaged,
        push_attempts=attempts,
    )
