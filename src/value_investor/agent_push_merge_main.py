"""Merge ``origin/main`` into agent branches before push (stale-branch guard)."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from value_investor.deferred_ideas import DEFAULT_MARKDOWN, DEFAULT_STORE, write_markdown
from value_investor.pr_fix_occasions import summarize_common_failure_reasons

SKIP_ENV = "AGENT_PUSH_SKIP_MERGE_MAIN"
FINDING_TITLE = "Agent push merge-main guard bypass in workflow"
MERGE_COMMIT_MESSAGE = "chore: merge origin/main before agent push"
MANUAL_RESOLVE_HINT = (
    "agent_push_merge_main: merge origin/main manually, resolve conflicts, then push"
)

AGENT_PUSH_WORKFLOW_NAMES = (
    "engineering-agent.yml",
    "engineering-hunter-fix.yml",
    "engineering-conflict-resolve.yml",
    "ci-pr-autofix.yml",
)

# Bot-written churn logs — PRs should not intentionally edit these; main wins on conflict.
BOT_DATA_TAKE_MAIN: frozenset[str] = frozenset(
    {
        "docs/data/self_heal_log.json",
        "docs/data/ops_monitor_log.json",
        "docs/data/automation.json",
        "docs/data/latest.json",
        "docs/data/post_run_clearance.json",
    }
)

DEFAULT_WORKFLOWS_DIR = Path(".github/workflows")

MergeJsonFn = Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]]


def skip_merge_enabled() -> bool:
    return os.environ.get(SKIP_ENV, "").strip().lower() in {"1", "true", "yes"}


@dataclass(frozen=True)
class MergeMainResult:
    exit_code: int
    logs: tuple[str, ...]
    merged: bool = False
    skipped: bool = False

    def to_dict(self) -> dict[str, object]:
        return {
            "exit_code": self.exit_code,
            "logs": list(self.logs),
            "merged": self.merged,
            "skipped": self.skipped,
        }


def _run_git(
    args: list[str],
    *,
    repo_root: Path,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(repo_root),
        check=check,
        capture_output=True,
        text=True,
    )


def _unmerged_paths(repo_root: Path) -> list[str]:
    proc = _run_git(
        ["diff", "--name-only", "--diff-filter=U"],
        repo_root=repo_root,
        check=False,
    )
    if proc.returncode != 0:
        return []
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def _is_up_to_date_with_main(base_ref: str, *, repo_root: Path) -> bool:
    proc = _run_git(
        ["merge-base", "--is-ancestor", base_ref, "HEAD"],
        repo_root=repo_root,
        check=False,
    )
    return proc.returncode == 0


def _read_index_stage_json(repo_root: Path, path: str, stage: int) -> dict[str, Any] | None:
    proc = _run_git(["show", f":{stage}:{path}"], repo_root=repo_root, check=False)
    if proc.returncode != 0:
        return None
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None


def _write_json_file(repo_root: Path, path: str, payload: dict[str, Any]) -> None:
    target = repo_root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def union_engineering_tasks(
    ours: dict[str, Any],
    theirs: dict[str, Any],
) -> dict[str, Any]:
    """Union task rows by id; branch (ours) wins on the same id."""
    by_id: dict[str, dict[str, Any]] = {}
    for row in theirs.get("tasks") or []:
        if isinstance(row, dict) and row.get("id"):
            by_id[str(row["id"])] = dict(row)
    for row in ours.get("tasks") or []:
        if isinstance(row, dict) and row.get("id"):
            by_id[str(row["id"])] = dict(row)
    out = dict(theirs)
    for key, value in ours.items():
        if key != "tasks":
            out[key] = value
    out["tasks"] = list(by_id.values())
    return out


def union_pr_fix_occasions(
    ours: dict[str, Any],
    theirs: dict[str, Any],
) -> dict[str, Any]:
    """Union occasions by id; branch rows override main on collision."""
    by_id: dict[str, dict[str, Any]] = {}
    for row in theirs.get("occasions") or []:
        if isinstance(row, dict) and row.get("id"):
            by_id[str(row["id"])] = dict(row)
    for row in ours.get("occasions") or []:
        if isinstance(row, dict) and row.get("id"):
            by_id[str(row["id"])] = dict(row)
    occasions = list(by_id.values())
    summary = summarize_common_failure_reasons(occasions)
    out = dict(theirs)
    for key, value in ours.items():
        if key not in {"occasions", "occasion_count", "common_issues"}:
            out[key] = value
    out["occasions"] = occasions
    out["occasion_count"] = len(occasions)
    out["common_issues"] = {
        "by_reason": summary["by_reason"],
        "by_kind": summary["by_kind"],
        "by_source": summary["by_source"],
    }
    return out


def union_ops_status_findings(
    ours: dict[str, Any],
    theirs: dict[str, Any],
) -> dict[str, Any]:
    """Union findings by title; branch finding wins on duplicate title."""
    by_title: dict[str, dict[str, Any]] = {}
    for row in theirs.get("findings") or []:
        if isinstance(row, dict) and row.get("title"):
            by_title[str(row["title"])] = dict(row)
    for row in ours.get("findings") or []:
        if isinstance(row, dict) and row.get("title"):
            by_title[str(row["title"])] = dict(row)
    out = dict(theirs)
    for key, value in ours.items():
        if key != "findings":
            out[key] = value
    out["findings"] = list(by_title.values())
    return out


def union_human_tasks_checklist(
    ours: dict[str, Any],
    theirs: dict[str, Any],
) -> dict[str, Any]:
    """Union sections and tasks by id; branch rows win on collision."""

    def _index_sections(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
        sections: dict[str, dict[str, Any]] = {}
        for section in payload.get("sections") or []:
            if not isinstance(section, dict) or not section.get("id"):
                continue
            sid = str(section["id"])
            tasks: dict[str, dict[str, Any]] = {}
            for task in section.get("tasks") or []:
                if isinstance(task, dict) and task.get("id"):
                    tasks[str(task["id"])] = dict(task)
            sections[sid] = {**section, "tasks": tasks}
        return sections

    merged_sections = _index_sections(theirs)
    for sid, section in _index_sections(ours).items():
        if sid not in merged_sections:
            merged_sections[sid] = section
            continue
        for tid, task in section["tasks"].items():
            merged_sections[sid]["tasks"][tid] = task
    out = dict(theirs)
    for key, value in ours.items():
        if key != "sections":
            out[key] = value
    out["sections"] = []
    for section in merged_sections.values():
        row = dict(section)
        row["tasks"] = list(section["tasks"].values())
        out["sections"].append(row)
    return out


UNION_JSON_MERGE: dict[str, MergeJsonFn] = {
    "docs/data/engineering_tasks.json": union_engineering_tasks,
    "docs/data/pr_fix_occasions.json": union_pr_fix_occasions,
    "docs/data/ops_status.json": union_ops_status_findings,
    "docs/human_tasks_checklist.json": union_human_tasks_checklist,
}


def _commit_deferred_store_if_dirty(*, repo_root: Path) -> tuple[int, list[str]]:
    logs: list[str] = []
    paths = [str(DEFAULT_STORE), str(DEFAULT_MARKDOWN)]
    proc = _run_git(["diff", "--quiet", "--", *paths], repo_root=repo_root, check=False)
    if proc.returncode == 0:
        return 0, logs
    stage = _run_git(["add", "--", *paths], repo_root=repo_root, check=False)
    if stage.returncode != 0:
        return stage.returncode, [stage.stderr.strip() or "git add deferred store failed"]
    commit = _run_git(
        ["commit", "-m", "chore: rebase deferred IDs onto main before push"],
        repo_root=repo_root,
        check=False,
    )
    if commit.returncode != 0:
        return commit.returncode, [commit.stderr.strip() or "deferred ID commit failed"]
    logs.append("committed deferred store after rebase-ids")
    return 0, logs


def _git_object_exists(ref: str, path: str, *, repo_root: Path) -> bool:
    proc = _run_git(["cat-file", "-e", f"{ref}:{path}"], repo_root=repo_root, check=False)
    return proc.returncode == 0


def _apply_deferred_rebase(base_ref: str, *, repo_root: Path) -> tuple[int, list[str]]:
    from value_investor.deferred_ideas_rebase import rebase_ids

    logs: list[str] = []
    store_rel = DEFAULT_STORE.as_posix()
    if (
        not _git_object_exists("HEAD", store_rel, repo_root=repo_root)
        and not (repo_root / DEFAULT_STORE).is_file()
    ):
        logs.append("deferred store absent — skipping rebase-ids")
        return 0, logs
    result = rebase_ids(base_ref, repo=repo_root, apply=True)
    store_abs = repo_root / DEFAULT_STORE
    markdown_abs = repo_root / DEFAULT_MARKDOWN
    write_markdown(store_path=store_abs, markdown_path=markdown_abs)
    renames = result.get("renames") or {}
    if renames:
        logs.append(f"deferred ID renames: {renames}")
    problems = result.get("problems") or []
    for problem in problems:
        logs.append(f"deferred rebase problem: {problem}")
    if problems:
        return 1, logs
    logs.append("ftse-defer rebase-ids applied")
    stage_paths = [DEFAULT_STORE.as_posix()]
    if markdown_abs.is_file():
        stage_paths.append(DEFAULT_MARKDOWN.as_posix())
    stage = _run_git(["add", "--", *stage_paths], repo_root=repo_root, check=False)
    if stage.returncode != 0:
        return stage.returncode, logs + [stage.stderr.strip() or "git add deferred store failed"]
    return 0, logs


def _resolve_deferred_conflict(
    *,
    base_ref: str,
    repo_root: Path,
    logs: list[str],
) -> tuple[int, list[str]]:
    code, def_logs = _apply_deferred_rebase(base_ref, repo_root=repo_root)
    logs.extend(def_logs)
    if code != 0:
        return code, logs
    logs.append("resolved deferred-ideas conflict via rebase-ids (branch entries kept)")
    return 0, logs


def _resolve_merge_conflicts(
    unmerged: list[str],
    *,
    base_ref: str,
    repo_root: Path,
) -> tuple[int, list[str]]:
    logs: list[str] = []
    deferred_conflict = str(DEFAULT_STORE) in unmerged or str(DEFAULT_MARKDOWN) in unmerged

    for path in unmerged:
        if path == str(DEFAULT_STORE) or path == str(DEFAULT_MARKDOWN):
            continue
        if path in BOT_DATA_TAKE_MAIN:
            proc = _run_git(["checkout", base_ref, "--", path], repo_root=repo_root, check=False)
            if proc.returncode != 0:
                logs.append(proc.stderr.strip() or f"checkout {base_ref} -- {path} failed")
                return proc.returncode, logs
            logs.append(f"took {base_ref} for bot log conflict: {path}")
            continue
        merge_fn = UNION_JSON_MERGE.get(path)
        if merge_fn is None:
            logs.append(f"cannot auto-resolve merge conflict in {path} — {MANUAL_RESOLVE_HINT}")
            print(
                f"agent_push_merge_main: cannot auto-resolve merge conflict in {path}\n"
                f"{MANUAL_RESOLVE_HINT}",
                file=sys.stderr,
            )
            return 1, logs
        ours = _read_index_stage_json(repo_root, path, 2)
        theirs = _read_index_stage_json(repo_root, path, 3)
        if ours is None or theirs is None:
            logs.append(f"cannot read merge stages for {path} — {MANUAL_RESOLVE_HINT}")
            print(
                f"agent_push_merge_main: cannot read merge stages for {path}\n"
                f"{MANUAL_RESOLVE_HINT}",
                file=sys.stderr,
            )
            return 1, logs
        try:
            merged = merge_fn(ours, theirs)
        except (TypeError, ValueError, KeyError) as exc:
            logs.append(f"semantic merge failed for {path}: {exc}")
            return 1, logs
        _write_json_file(repo_root, path, merged)
        _run_git(["add", "--", path], repo_root=repo_root, check=False)
        logs.append(f"union-merged conflict: {path}")

    if deferred_conflict:
        code, logs = _resolve_deferred_conflict(base_ref=base_ref, repo_root=repo_root, logs=logs)
        if code != 0:
            return code, logs

    remaining = _unmerged_paths(repo_root)
    if remaining:
        logs.append(f"unresolved merge conflicts remain: {', '.join(remaining)}")
        return 1, logs
    stage = _run_git(["add", "-A"], repo_root=repo_root, check=False)
    if stage.returncode != 0:
        logs.append(stage.stderr.strip() or "git add failed after conflict resolution")
        return stage.returncode, logs
    commit = _run_git(
        ["commit", "--no-edit"],
        repo_root=repo_root,
        check=False,
    )
    if commit.returncode != 0:
        commit = _run_git(
            ["commit", "-m", MERGE_COMMIT_MESSAGE],
            repo_root=repo_root,
            check=False,
        )
    if commit.returncode != 0:
        logs.append(commit.stderr.strip() or "merge commit failed after conflict resolution")
        return commit.returncode, logs
    logs.append("merge commit completed after conflict resolution")
    return 0, logs


def merge_origin_main_before_push(
    *,
    base_ref: str = "origin/main",
    fetch: bool = False,
    repo_root: Path | None = None,
) -> MergeMainResult:
    """Fetch and merge ``base_ref``; resolve safe JSON unions; abort on risky conflicts."""
    root = repo_root or Path(".")
    if skip_merge_enabled():
        return MergeMainResult(
            exit_code=0,
            logs=(f"{SKIP_ENV} set — skipping merge-main before push",),
            skipped=True,
        )
    logs: list[str] = []
    if fetch:
        remote_branch = base_ref.split("/", 1)
        if len(remote_branch) == 2 and remote_branch[0] == "origin":
            fetch_proc = _run_git(
                ["fetch", "origin", remote_branch[1]], repo_root=root, check=False
            )
            if fetch_proc.returncode != 0:
                msg = fetch_proc.stderr.strip() or f"git fetch origin {remote_branch[1]} failed"
                return MergeMainResult(exit_code=2, logs=(msg,))
            logs.append(f"Fetched {base_ref}")
    if _is_up_to_date_with_main(base_ref, repo_root=root):
        logs.append(f"Already contains {base_ref} — merge not needed")
        return MergeMainResult(exit_code=0, logs=tuple(logs), merged=False)

    merge_proc = _run_git(
        ["merge", base_ref, "-m", MERGE_COMMIT_MESSAGE],
        repo_root=root,
        check=False,
    )
    if merge_proc.returncode == 0:
        logs.append(merge_proc.stdout.strip() or f"Merged {base_ref}")
        code, def_logs = _apply_deferred_rebase(base_ref, repo_root=root)
        logs.extend(def_logs)
        if code != 0:
            return MergeMainResult(exit_code=code, logs=tuple(logs))
        logs.append("merge-main before push succeeded")
        return MergeMainResult(exit_code=0, logs=tuple(logs), merged=True)

    unmerged = _unmerged_paths(root)
    if not unmerged:
        msg = merge_proc.stderr.strip() or f"git merge {base_ref} failed"
        return MergeMainResult(exit_code=merge_proc.returncode or 1, logs=(msg,))

    logs.append(f"merge conflict in {len(unmerged)} file(s)")
    code, resolve_logs = _resolve_merge_conflicts(unmerged, base_ref=base_ref, repo_root=root)
    logs.extend(resolve_logs)
    if code != 0:
        _run_git(["merge", "--abort"], repo_root=root, check=False)
        logs.append("merge aborted — push blocked")
        return MergeMainResult(exit_code=code, logs=tuple(logs))
    logs.append("merge-main before push succeeded after conflict resolution")
    return MergeMainResult(exit_code=0, logs=tuple(logs), merged=True)


def scan_workflow_merge_guard_bypasses(
    workflows_dir: Path = DEFAULT_WORKFLOWS_DIR,
) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    if not workflows_dir.is_dir():
        return rows
    for name in AGENT_PUSH_WORKFLOW_NAMES:
        path = workflows_dir / name
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        if SKIP_ENV not in text:
            continue
        rows.append(
            {
                "workflow": name,
                "detail": f"{SKIP_ENV} appears in workflow — merge-main guard bypass",
            }
        )
    return rows


def check_agent_push_merge_main_guard(
    workflows_dir: Path = DEFAULT_WORKFLOWS_DIR,
) -> list[dict[str, str]]:
    bypasses = scan_workflow_merge_guard_bypasses(workflows_dir)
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
                "Branches should merge origin/main before push unless explicitly exempt."
            ),
            "auto_fixable": False,
        }
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--base", default="origin/main", help="Remote base to merge (default origin/main)"
    )
    parser.add_argument(
        "--fetch",
        action="store_true",
        help="git fetch origin before merge (automation paths)",
    )
    args = parser.parse_args(argv)
    result = merge_origin_main_before_push(base_ref=args.base, fetch=args.fetch)
    for line in result.logs:
        print(line)
    return result.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
