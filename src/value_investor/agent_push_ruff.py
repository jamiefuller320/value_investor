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
    args = parser.parse_args(argv)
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
