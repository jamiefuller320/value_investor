"""Guardrails for automation pushes directly to ``main`` (data-only)."""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

# Engineering spend + usage shards (gha_commit_engineering_spend.sh).
ENGINEERING_SPEND_MAIN_PATHS: tuple[str, ...] = (
    "docs/data/library/policy.json",
    "docs/data/agent_usage/",
)

# Engineering park queue state (gha_commit_engineering_park.sh).
ENGINEERING_PARK_MAIN_PATHS: tuple[str, ...] = (
    "docs/data/engineering_tasks.json",
)


def paths_in_commit_range(
    base_ref: str,
    *,
    head_ref: str = "HEAD",
    repo_root: Path | None = None,
) -> tuple[str, ...]:
    cwd = str(repo_root) if repo_root is not None else None
    proc = subprocess.run(
        ["git", "diff", "--name-only", f"{base_ref}..{head_ref}"],
        check=False,
        capture_output=True,
        text=True,
        cwd=cwd,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or f"git diff {base_ref}..{head_ref} failed")
    return tuple(line.strip() for line in proc.stdout.splitlines() if line.strip())


def path_matches_allowlist(path: str, allowlist: tuple[str, ...]) -> bool:
    for entry in allowlist:
        if entry.endswith("/"):
            if path == entry.rstrip("/") or path.startswith(entry):
                return True
        elif path == entry:
            return True
    return False


def find_disallowed_paths(
    paths: tuple[str, ...],
    allowlist: tuple[str, ...],
) -> tuple[str, ...]:
    return tuple(path for path in paths if not path_matches_allowlist(path, allowlist))


def assert_bot_main_push_allowlist(
    paths: tuple[str, ...],
    allowlist: tuple[str, ...],
    *,
    context: str,
) -> None:
    blocked = find_disallowed_paths(paths, allowlist)
    if blocked:
        allowed = ", ".join(allowlist)
        blocked_list = ", ".join(blocked)
        raise ValueError(
            f"{context}: refuse push to main — paths outside allowlist ({allowed}): {blocked_list}"
        )


def _parse_allowlist(raw: list[str]) -> tuple[str, ...]:
    entries: list[str] = []
    for item in raw:
        for part in item.replace("\n", " ").split():
            part = part.strip()
            if part:
                entries.append(part)
    if not entries:
        raise ValueError("allowlist must not be empty")
    return tuple(entries)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--range",
        required=True,
        help="git revision range base..head (e.g. origin/main..HEAD)",
    )
    parser.add_argument(
        "--allow",
        nargs="+",
        required=True,
        help="Allowed path or dir/ prefix (repeatable)",
    )
    parser.add_argument("--context", default="bot main push")
    args = parser.parse_args(argv)
    if ".." not in args.range:
        print("expected RANGE as base..head", file=sys.stderr)
        return 2
    base_ref, head_ref = args.range.split("..", 1)
    allowlist = _parse_allowlist(args.allow)
    try:
        paths = paths_in_commit_range(base_ref, head_ref=head_ref)
        assert_bot_main_push_allowlist(paths, allowlist, context=args.context)
    except (RuntimeError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())