"""Pre-push scoped ruff autofix for agent and engineering workflows.

Matches validate's ``python_quality`` ruff invocation (``src/`` and ``tests/`` only)
using a three-dot diff vs the merge-base with ``origin/main``.
"""

from __future__ import annotations

import argparse
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

from value_investor.python_quality import (
    apply_ruff_autofix,
    check_changed_python,
    git_changed_files,
    run_ruff_on_files,
)

SKIP_ENV = "AGENT_PUSH_SKIP_RUFF"
FINDING_TITLE = "Agent push ruff guard bypass in workflow"
AGENT_PUSH_WORKFLOW_NAMES = (
    "engineering-agent.yml",
    "engineering-hunter-fix.yml",
    "engineering-conflict-resolve.yml",
    "ci-pr-autofix.yml",
)

DEFAULT_WORKFLOWS_DIR = Path(".github/workflows")


def skip_ruff_enabled() -> bool:
    return os.environ.get(SKIP_ENV, "").strip().lower() in {"1", "true", "yes"}


@dataclass(frozen=True)
class RuffPrepResult:
    exit_code: int
    logs: tuple[str, ...]
    files_touched: tuple[str, ...]
    skipped: bool = False

    def to_dict(self) -> dict[str, object]:
        return {
            "exit_code": self.exit_code,
            "logs": list(self.logs),
            "files_touched": list(self.files_touched),
            "skipped": self.skipped,
        }


def _git_fetch_base(base_ref: str, *, cwd: Path | None = None) -> None:
    remote_ref = base_ref.split("/", 1)
    if len(remote_ref) == 2 and remote_ref[0] == "origin":
        branch = remote_ref[1]
        proc = subprocess.run(
            ["git", "fetch", "origin", branch],
            check=False,
            capture_output=True,
            text=True,
            cwd=str(cwd) if cwd else None,
        )
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip() or f"git fetch origin {branch} failed")


def prepare_ruff_before_push(
    *,
    base_ref: str = "origin/main",
    head_ref: str = "HEAD",
    fetch: bool = False,
    repo_root: Path | None = None,
) -> RuffPrepResult:
    """Apply ruff --fix + format on changed Python, then verify like CI validate."""
    if skip_ruff_enabled():
        return RuffPrepResult(
            exit_code=0,
            logs=(f"{SKIP_ENV} set — skipping agent push ruff prep",),
            files_touched=(),
            skipped=True,
        )
    logs: list[str] = []
    if fetch:
        try:
            _git_fetch_base(base_ref, cwd=repo_root)
            logs.append(f"Fetched {base_ref}")
        except RuntimeError as exc:
            return RuffPrepResult(exit_code=2, logs=(str(exc),), files_touched=())

    try:
        files = git_changed_files(
            base_ref=base_ref,
            head_ref=head_ref,
            repo_root=repo_root,
            merge_base=True,
        )
    except RuntimeError as exc:
        return RuffPrepResult(exit_code=2, logs=(str(exc),), files_touched=())

    before_dirty = _dirty_paths(files, repo_root=repo_root)
    fix_code, fix_logs = apply_ruff_autofix(files)
    logs.extend(fix_logs)
    if fix_code != 0:
        return RuffPrepResult(exit_code=fix_code, logs=tuple(logs), files_touched=before_dirty)

    verify_code, verify_logs = run_ruff_on_files(files)
    logs.extend(verify_logs)
    if verify_code != 0:
        return RuffPrepResult(exit_code=verify_code, logs=tuple(logs), files_touched=before_dirty)

    after_dirty = _dirty_paths(files, repo_root=repo_root)
    touched = tuple(sorted(set(before_dirty) | set(after_dirty)))
    logs.append("agent push ruff prep passed")
    return RuffPrepResult(exit_code=0, logs=tuple(logs), files_touched=touched)


def _dirty_paths(files: list[Path], *, repo_root: Path | None) -> tuple[str, ...]:
    if not files:
        return ()
    cwd = str(repo_root) if repo_root is not None else None
    paths = [path.as_posix() for path in files]
    proc = subprocess.run(
        ["git", "diff", "--name-only", "--", *paths],
        check=False,
        capture_output=True,
        text=True,
        cwd=cwd,
    )
    if proc.returncode != 0:
        return ()
    return tuple(line.strip() for line in proc.stdout.splitlines() if line.strip())


def scan_workflow_ruff_guard_bypasses(
    workflows_dir: Path = DEFAULT_WORKFLOWS_DIR,
) -> list[dict[str, str]]:
    """Return warn rows when agent push workflows set ``AGENT_PUSH_SKIP_RUFF``."""
    rows: list[dict[str, str]] = []
    if not workflows_dir.is_dir():
        return rows
    needle = SKIP_ENV
    for name in AGENT_PUSH_WORKFLOW_NAMES:
        path = workflows_dir / name
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        if needle not in text:
            continue
        rows.append(
            {
                "workflow": name,
                "detail": f"{needle} appears in workflow — pre-push ruff guard bypass",
            }
        )
    return rows


def check_agent_push_ruff_guard(
    workflows_dir: Path = DEFAULT_WORKFLOWS_DIR,
) -> list[dict[str, str]]:
    """Ops-monitor shape: stable title + severity for bypass scan."""
    bypasses = scan_workflow_ruff_guard_bypasses(workflows_dir)
    if not bypasses:
        return []
    names = ", ".join(row["workflow"] for row in bypasses)
    return [
        {
            "title": FINDING_TITLE,
            "severity": "warn",
            "category": "ops",
            "summary": (
                f"Agent push workflows reference {SKIP_ENV} ({names}). "
                "Pre-push scoped ruff should not be bypassed in automation."
            ),
            "auto_fixable": False,
        }
    ]


def current_git_branch(*, repo_root: Path | None = None) -> str:
    cwd = str(repo_root) if repo_root is not None else None
    proc = subprocess.run(
        ["git", "branch", "--show-current"],
        check=False,
        capture_output=True,
        text=True,
        cwd=cwd,
    )
    if proc.returncode != 0:
        return ""
    return proc.stdout.strip()


def _git_show_bytes_at_head(rel_path: str, *, repo_root: Path) -> bytes | None:
    proc = subprocess.run(
        ["git", "show", f"HEAD:{rel_path}"],
        check=False,
        capture_output=True,
        cwd=str(repo_root),
    )
    if proc.returncode != 0:
        return None
    return proc.stdout


def _dirty_paths_under_src_tests(*, repo_root: Path) -> tuple[str, ...]:
    proc = subprocess.run(
        ["git", "status", "--porcelain", "src/", "tests/"],
        check=False,
        capture_output=True,
        text=True,
        cwd=str(repo_root),
    )
    if proc.returncode != 0:
        return ()
    paths: list[str] = []
    for line in proc.stdout.splitlines():
        if len(line) < 4:
            continue
        raw = line[3:].strip()
        if " -> " in raw:
            raw = raw.split(" -> ", 1)[1].strip()
        if raw:
            paths.append(raw)
    return tuple(paths)


def _ruff_normalized_head_bytes(rel: str, *, repo_root: Path) -> bytes | None:
    """Apply repo-scoped ruff autofix to the ``HEAD`` tree copy of ``rel``."""
    worktree = repo_root / rel
    if not worktree.is_file():
        return None
    saved = worktree.read_bytes()
    checkout = subprocess.run(
        ["git", "checkout", "HEAD", "--", rel],
        check=False,
        capture_output=True,
        cwd=str(repo_root),
    )
    if checkout.returncode != 0:
        worktree.write_bytes(saved)
        return None
    prev_cwd = os.getcwd()
    try:
        os.chdir(repo_root)
        code, _logs = apply_ruff_autofix([Path(rel)])
        if code != 0:
            return None
        normalized = worktree.read_bytes()
    finally:
        os.chdir(prev_cwd)
        worktree.write_bytes(saved)
    return normalized


def ruff_only_auto_commit_paths(
    *, repo_root: Path | None = None
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Split dirty src/tests paths into ruff-only (safe to auto-commit) vs functional."""
    root = repo_root or Path.cwd()
    dirty = _dirty_paths_under_src_tests(repo_root=root)
    if not dirty:
        return (), ()
    eligible: list[str] = []
    ineligible: list[str] = []
    for rel in dirty:
        if not rel.endswith(".py"):
            ineligible.append(rel)
            continue
        worktree_path = root / rel
        if not worktree_path.is_file():
            ineligible.append(rel)
            continue
        if _git_show_bytes_at_head(rel, repo_root=root) is None:
            ineligible.append(rel)
            continue
        ruffed = _ruff_normalized_head_bytes(rel, repo_root=root)
        if ruffed is None:
            ineligible.append(rel)
            continue
        if ruffed == worktree_path.read_bytes():
            eligible.append(rel)
        else:
            ineligible.append(rel)
    return tuple(eligible), tuple(ineligible)


def verify_changed_python_like_validate(
    *,
    base_ref: str = "origin/main",
    head_ref: str = "HEAD",
) -> tuple[int, list[str]]:
    """Read-only check using the same module CI validate calls."""
    return check_changed_python(base_ref=base_ref, head_ref=head_ref, merge_base=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="origin/main", help="Base ref for three-dot diff")
    parser.add_argument("--head", default="HEAD", help="Head ref for diff (default HEAD)")
    parser.add_argument(
        "--fetch",
        action="store_true",
        help="git fetch origin before diff (automation paths)",
    )
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="Verify only (no autofix); same as check_changed_python on merge-base range",
    )
    parser.add_argument(
        "--ruff-only-plan",
        action="store_true",
        help="Print eligible: and ineligible: paths for ruff auto-commit (no git writes)",
    )
    args = parser.parse_args(argv)
    if args.ruff_only_plan:
        eligible, ineligible = ruff_only_auto_commit_paths()
        if eligible:
            print("eligible:" + ",".join(eligible))
        else:
            print("eligible:")
        if ineligible:
            print("ineligible:" + ",".join(ineligible))
        else:
            print("ineligible:")
        return 0
    if args.check_only:
        code, logs = verify_changed_python_like_validate(base_ref=args.base, head_ref=args.head)
        for line in logs:
            print(line)
        return code
    result = prepare_ruff_before_push(
        base_ref=args.base,
        head_ref=args.head,
        fetch=args.fetch,
    )
    for line in result.logs:
        print(line)
    return result.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
