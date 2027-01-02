"""Autofix scoped CI failures on cursor PR branches after CI fails."""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from value_investor.ci_fix_tasks import (
    DOCS_WRITE_GUARD_MARKER,
    parse_docs_write_guard_paths,
    parse_pytest_failures_from_log,
)
from value_investor.engineering_queue import is_engineering_branch, task_id_from_branch
from value_investor.engineering_tasks import (
    COMMITTED_TASKS_PATH,
    expand_task_allowed_paths,
    normalize_repo_path,
    validate_engineering_pr_paths_for_task_id,
)
from value_investor.python_quality import (
    apply_ruff_autofix,
    check_changed_python,
    git_changed_files,
    run_ruff_on_files,
)

CI_BOT_COMMIT_PREFIX = "chore(ci):"
AUTOFIX_COMMIT_PREFIX = "chore(ci): autofix"
PATH_EXPAND_COMMIT_PREFIX = "chore(ci): expand engineering allowed_paths"
PATH_REVERT_COMMIT_PREFIX = "chore(ci): drop incidental research artifacts from path guard"
RUFF_FORMAT_MARKERS = ("ruff format failed", "would be reformatted")
RUFF_CHECK_MARKERS = ("ruff check failed",)
PATH_GUARD_MARKERS = (
    "Engineering path guard failed",
    "outside allowed_paths:",
    "engineering-path-guard",
)
PATH_GUARD_ONLY_ACTIONS = frozenset({"path_guard_expand", "path_guard_revert"})
_OUTSIDE_ALLOWED_RE = re.compile(r"outside allowed_paths:\s+([^\s(]+)")
# Per-ticker source dumps that FCF/scoring agents often write while reproducing
# a live row. They are not needed for overlay unit tests and trip the path guard
# (PR 503 DNLM peer table, PR 507 IMB screening snapshot).
_INCIDENTAL_RESEARCH_ARTIFACT_RE = re.compile(
    r"^docs/(?:data/)?research/[^/]+/sources/[^/]+\.json$"
)
_LIBRARY_CACHE_JSON_RE = re.compile(r"^docs/data/library/[^/]+\.json$")
_VOLATILE_JSON_KEYS = frozenset(
    {"updated_at", "generated_at", "resolved_at", "compiled_at", "evaluated_at"}
)


@dataclass
class AutofixResult:
    fixed: bool
    kinds: list[str]
    reason: str
    logs: list[str]
    actions: list[str] = field(default_factory=list)
    skip_verify_pytest: bool = False
    reverted_paths: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "fixed": self.fixed,
            "kinds": self.kinds,
            "reason": self.reason,
            "logs": self.logs,
            "actions": list(self.actions),
            "skip_verify_pytest": self.skip_verify_pytest,
            "reverted_paths": list(self.reverted_paths),
        }


# Pre-existing live IR/SEC tests. A None body is usually a transient fetch, not a
# logic bug the PR autofix can patch.
_LIVE_FETCH_TEST_RE = re.compile(
    r"(?:has_fetchable_ir|fetchable_ir|live_fetch)",
    re.IGNORECASE,
)
_LIVE_FETCH_LOG_RE = re.compile(
    r"assert None|URLError|Filing body fetch failed|PDF filing body empty",
)


@dataclass
class NoAutofixFollowup:
    """Why PR autofix declined, and whether a safe follow-up action exists."""

    why: str
    implementable: bool
    action: str
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "why": self.why,
            "implementable": self.implementable,
            "action": self.action,
            "detail": self.detail,
        }


@dataclass
class PrCiDiagnosis:
    kinds: list[str]
    branch: str
    engineering_task_id: str | None = None
    path_guard_violations: list[str] = field(default_factory=list)
    pytest_failures: list[dict[str, str]] = field(default_factory=list)
    docs_write_guard_paths: list[str] = field(default_factory=list)
    hints: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kinds": list(self.kinds),
            "branch": self.branch,
            "engineering_task_id": self.engineering_task_id,
            "path_guard_violations": list(self.path_guard_violations),
            "pytest_failures": list(self.pytest_failures),
            "docs_write_guard_paths": list(self.docs_write_guard_paths),
            "hints": list(self.hints),
        }


def classify_ci_log_failures(log_text: str) -> list[str]:
    """Return failure kinds detected in CI log text."""
    text = log_text or ""
    kinds: list[str] = []
    if any(marker in text for marker in RUFF_FORMAT_MARKERS):
        kinds.append("ruff_format")
    if any(marker in text for marker in RUFF_CHECK_MARKERS):
        kinds.append("ruff_check")
    if DOCS_WRITE_GUARD_MARKER in text or parse_docs_write_guard_paths(text):
        kinds.append("docs_write_guard")
    if "FAILED tests/" in text or parse_pytest_failures_from_log(text):
        kinds.append("pytest")
    if "check_committed_data_json" in text:
        kinds.append("data_json")
    if any(marker in text for marker in PATH_GUARD_MARKERS):
        kinds.append("path_guard")
    return kinds


def parse_path_guard_violations(log_text: str) -> list[str]:
    """Extract repo paths from engineering path-guard CI log lines."""
    paths: list[str] = []
    seen: set[str] = set()
    for match in _OUTSIDE_ALLOWED_RE.finditer(log_text or ""):
        normalized = normalize_repo_path(match.group(1))
        if normalized and normalized not in seen:
            seen.add(normalized)
            paths.append(normalized)
    return paths


def last_commit_message(head_ref: str = "HEAD") -> str:
    proc = subprocess.run(
        ["git", "log", "-1", "--pretty=%s", head_ref],
        check=False,
        capture_output=True,
        text=True,
    )
    return (proc.stdout or "").strip()


def ci_bot_already_attempted(head_ref: str = "HEAD") -> bool:
    """True when the latest commit is already a CI bot fix (avoid autofix loops)."""
    return last_commit_message(head_ref).startswith(CI_BOT_COMMIT_PREFIX)


def autofix_already_attempted(head_ref: str = "HEAD") -> bool:
    return ci_bot_already_attempted(head_ref)


def diagnose_pr_ci_failure(
    *,
    branch: str,
    log_text: str,
) -> PrCiDiagnosis:
    kinds = list(classify_ci_log_failures(log_text))
    pytest_failures = parse_pytest_failures_from_log(log_text)
    if pytest_failures and "pytest" not in kinds:
        kinds.append("pytest")
    task_id = task_id_from_branch(branch) if is_engineering_branch(branch) else None
    path_violations = parse_path_guard_violations(log_text) if "path_guard" in kinds else []
    docs_guard_paths = parse_docs_write_guard_paths(log_text) if "docs_write_guard" in kinds else []
    hints: list[str] = []
    if "path_guard" in kinds and task_id:
        hints.append(
            f"Path guard: drop incidental `docs/research` / `docs/data/research` "
            f"source artifacts, revert timestamp-only `docs/data/library` cache "
            f"touching, or add missing paths to `{task_id}` allowed_paths "
            "(CI may auto-revert or auto-expand on engineering branches)."
        )
    if "pytest" in kinds and task_id:
        hints.append(
            "Pytest failure on an engineering PR is not auto-fixed — patch the code/tests "
            "or push an isolated fixture if the test depends on live `docs/data`."
        )
    if "pytest" in kinds and not task_id:
        hints.append(
            "Pytest failure: fix tests/code on this branch or wait for main ci-fix-responder "
            "if the failure is on main."
        )
    if "data_json" in kinds:
        hints.append("Committed data JSON check failed — regenerate or repair docs/data JSON.")
    if "docs_write_guard" in kinds:
        hints.append(
            "Docs/ write guard: run tests against tmp_path (e.g. isolated_cwd / explicit "
            "backlog_path). When main CI is red for the same paths, ci-fix-responder drafts "
            "a main CI task — PR heal is skipped (fails_on_main)."
        )
    if not kinds:
        hints.append("Could not classify CI failure from logs — inspect the failed job manually.")
    return PrCiDiagnosis(
        kinds=kinds,
        branch=branch,
        engineering_task_id=task_id,
        path_guard_violations=path_violations,
        pytest_failures=pytest_failures,
        docs_write_guard_paths=docs_guard_paths,
        hints=hints,
    )


def pytest_failure_node_ids(diagnosis: PrCiDiagnosis) -> list[str]:
    nodes: list[str] = []
    for row in diagnosis.pytest_failures:
        path = (row.get("test_path") or "").strip()
        name = (row.get("test_name") or "").strip()
        if path and name:
            nodes.append(f"{path}::{name}")
        elif path:
            nodes.append(path)
        elif name:
            nodes.append(name)
    return nodes


def function_added_in_diff(test_name: str, diff_text: str) -> bool:
    """True when ``diff_text`` adds ``def test_name``."""
    if not test_name:
        return False
    pattern = re.compile(rf"^\+\s*def {re.escape(test_name)}\b", re.MULTILINE)
    return pattern.search(diff_text or "") is not None


def assess_no_autofix_followup(
    *,
    diagnosis: PrCiDiagnosis,
    autofix_reason: str,
    log_text: str,
    diff_text: str = "",
    run_attempt: int = 1,
) -> NoAutofixFollowup:
    """Explain a declined autofix and pick a safe follow-up when one exists.

    The only automatic action is a single re-run of failed jobs for a
    pre-existing live-fetch flake (``assert None`` / fetch error) that this
    diff did not add. Code patches for pytest stay out of scope.
    """
    kinds = list(diagnosis.kinds)
    reason = (autofix_reason or "").strip() or "no deterministic autofix matched"
    if not kinds:
        return NoAutofixFollowup(
            why=reason,
            implementable=False,
            action="none",
            detail="Could not classify the failure, so no follow-up patch or re-run.",
        )
    if "data_json" in kinds:
        return NoAutofixFollowup(
            why="Committed data JSON failures are diagnosed but not auto-fixed on PRs.",
            implementable=False,
            action="none",
            detail="Repair or regenerate the JSON on the branch; a re-run will not help.",
        )
    if "docs_write_guard" in kinds and "pytest" not in kinds:
        listed = ", ".join(f"`{path}`" for path in list(diagnosis.docs_write_guard_paths)[:4])
        return NoAutofixFollowup(
            why="Docs/ write guard failures are not auto-patched on PRs.",
            implementable=False,
            action="none",
            detail=(
                f"Isolate test fixtures (tmp_path / explicit paths). Touched: {listed or 'see log'}."
            ),
        )
    autofixable = {"ruff_format", "ruff_check", "path_guard"}
    if any(kind in autofixable for kind in kinds) and "pytest" not in kinds:
        return NoAutofixFollowup(
            why=reason,
            implementable=False,
            action="none",
            detail="Ruff or path-guard autofix was in scope but did not produce a push.",
        )

    nodes = pytest_failure_node_ids(diagnosis)
    names = [node.rsplit("::", 1)[-1] for node in nodes]
    live = bool(names) and all(_LIVE_FETCH_TEST_RE.search(name) for name in names)
    log_looks_transient = bool(_LIVE_FETCH_LOG_RE.search(log_text or ""))
    added = [name for name in names if function_added_in_diff(name, diff_text)]
    if kinds == ["pytest"] and live and log_looks_transient and not added and run_attempt <= 1:
        listed = ", ".join(f"`{node}`" for node in nodes[:4])
        return NoAutofixFollowup(
            why=(
                "Pytest-only failure is outside PR autofix (ruff and engineering path-guard only)."
            ),
            implementable=True,
            action="rerun_failed_ci",
            detail=(
                f"Pre-existing live-fetch flake ({listed}); this diff did not add "
                "the test. Re-run failed jobs once."
            ),
        )
    if kinds == ["pytest"] and run_attempt > 1 and live and log_looks_transient:
        return NoAutofixFollowup(
            why="Pytest-only live-fetch failure already re-ran once.",
            implementable=False,
            action="none",
            detail="A second automatic re-run is not applied. Inspect the fetch or skip the test.",
        )
    if "pytest" in kinds:
        extra = ""
        if added:
            extra = " The failing test was added on this branch, so this is not treated as a pre-existing flake."
        return NoAutofixFollowup(
            why="Pytest failures are diagnosed on PRs but not patched by autofix.",
            implementable=False,
            action="none",
            detail=(
                "No safe automatic code change: the failure is not a pre-existing "
                f"live-fetch flake.{extra} Patch the code or tests on the branch."
            ),
        )
    return NoAutofixFollowup(
        why=reason,
        implementable=False,
        action="none",
        detail="No follow-up action for this failure mix.",
    )


def format_pr_ci_comment(
    *,
    diagnosis: PrCiDiagnosis,
    failed_run_id: str,
    failed_run_url: str,
    fixed: bool,
    actions: list[str],
    commit_sha: str | None = None,
    docs_url: str | None = None,
    followup: NoAutofixFollowup | None = None,
) -> str:
    lines = ["## CI monitoring"]
    lines.append("")
    if fixed:
        lines.append(
            "Automated CI fix(es) were applied and pushed. CI should re-run on the new commit."
        )
    else:
        lines.append("CI failed and **no automatic fix** was applied for this push.")
    lines.append("")
    lines.append("| | |")
    lines.append("|--|--|")
    lines.append(f"| Failed run | [{failed_run_id}]({failed_run_url}) |")
    if commit_sha:
        lines.append(f"| Fix commit | `{commit_sha}` |")
    if diagnosis.engineering_task_id:
        lines.append(f"| Engineering task | `{diagnosis.engineering_task_id}` |")
    if diagnosis.kinds:
        lines.append(f"| Failure kinds | {', '.join(diagnosis.kinds)} |")
    if actions:
        lines.append(f"| Actions taken | {', '.join(actions)} |")
    lines.append("")
    if diagnosis.path_guard_violations:
        lines.append("**Path guard violations**")
        for violation in diagnosis.path_guard_violations:
            lines.append(f"- `{violation}`")
        lines.append("")
    if diagnosis.docs_write_guard_paths:
        lines.append("**Docs write guard (committed docs/)**")
        for path in diagnosis.docs_write_guard_paths[:8]:
            lines.append(f"- `{path}`")
        lines.append("")
    if diagnosis.pytest_failures:
        lines.append("**Pytest failures**")
        for row in diagnosis.pytest_failures[:8]:
            name = row.get("test_name") or ""
            path = row.get("test_path") or ""
            lines.append(f"- `{path}::{name}`" if name else f"- `{path}`")
        if len(diagnosis.pytest_failures) > 8:
            lines.append(f"- … and {len(diagnosis.pytest_failures) - 8} more")
        lines.append("")
    if diagnosis.hints:
        lines.append("**Hints**")
        for hint in diagnosis.hints:
            lines.append(f"- {hint}")
        lines.append("")
    if followup is not None and not fixed:
        lines.append("**Why no automatic fix**")
        lines.append(f"- {followup.why}")
        lines.append("")
        lines.append("**Follow-up**")
        verdict = "yes" if followup.implementable else "no"
        lines.append(f"- Implementable now: **{verdict}** (`{followup.action}`)")
        lines.append(f"- {followup.detail}")
        lines.append("")
    if docs_url:
        lines.append(f"Details: [ci-fix-automation]({docs_url})")
    return "\n".join(lines).strip() + "\n"


def is_incidental_research_artifact(path: str) -> bool:
    """True for per-ticker research source JSON that scoring tasks should not commit."""
    return bool(_INCIDENTAL_RESEARCH_ARTIFACT_RE.fullmatch(normalize_repo_path(path)))


def is_library_cache_json(path: str) -> bool:
    """True for shared library cache JSON under docs/data/library/."""
    return bool(_LIBRARY_CACHE_JSON_RE.fullmatch(normalize_repo_path(path)))


def _strip_volatile_json_fields(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _strip_volatile_json_fields(item)
            for key, item in value.items()
            if key not in _VOLATILE_JSON_KEYS
        }
    if isinstance(value, list):
        return [_strip_volatile_json_fields(item) for item in value]
    return value


def _read_json_at_ref(ref: str, path: str) -> Any | None:
    proc = subprocess.run(
        ["git", "show", f"{ref}:{path}"],
        check=False,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return None
    try:
        return json.loads(proc.stdout or "")
    except (json.JSONDecodeError, TypeError):
        return None


def is_timestamp_only_library_cache_change(
    path: str,
    *,
    base_ref: str,
    head_ref: str = "HEAD",
) -> bool:
    """True when a library cache JSON differs from base only on volatile timestamp fields."""
    normalized = normalize_repo_path(path)
    if not normalized or not is_library_cache_json(normalized):
        return False
    if not path_exists_on_ref(base_ref, normalized):
        return False
    base_payload = _read_json_at_ref(base_ref, normalized)
    head_payload = _read_json_at_ref(head_ref, normalized)
    if base_payload is None or head_payload is None:
        return False
    return _strip_volatile_json_fields(base_payload) == _strip_volatile_json_fields(head_payload)


def git_name_only_paths(*diff_args: str) -> list[str]:
    """Return normalized paths from ``git diff --name-only``."""
    proc = subprocess.run(
        ["git", "diff", "--name-only", *diff_args],
        check=False,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or f"git diff failed for {diff_args}")
    paths: list[str] = []
    seen: set[str] = set()
    for line in (proc.stdout or "").splitlines():
        normalized = normalize_repo_path(line.strip())
        if normalized and normalized not in seen:
            seen.add(normalized)
            paths.append(normalized)
    return paths


def working_tree_changed_paths(base_ref: str) -> list[str]:
    """Paths that differ from *base_ref*, including the index and working tree."""
    return list(
        dict.fromkeys(
            [
                *git_name_only_paths(base_ref),
                *git_name_only_paths("--cached", base_ref),
            ]
        )
    )


def committed_changed_paths(base_ref: str, head_ref: str = "HEAD") -> list[str]:
    """Paths in the committed merge-base range ``base_ref...head_ref``."""
    return git_name_only_paths(f"{base_ref}...{head_ref}")


def path_exists_on_ref(ref: str, path: str) -> bool:
    proc = subprocess.run(
        ["git", "cat-file", "-e", f"{ref}:{path}"],
        check=False,
        capture_output=True,
        text=True,
    )
    return proc.returncode == 0


def revert_tracked_path_from_base(path: str, *, base_ref: str) -> bool:
    """Restore a tracked path from *base_ref*."""
    normalized = normalize_repo_path(path)
    if not normalized or not path_exists_on_ref(base_ref, normalized):
        return False
    proc = subprocess.run(
        ["git", "checkout", base_ref, "--", normalized],
        check=False,
        capture_output=True,
        text=True,
    )
    return proc.returncode == 0


def revert_incidental_research_artifact(path: str, *, base_ref: str) -> bool:
    """Restore *path* from *base_ref*, or delete it when it is new on the PR."""
    normalized = normalize_repo_path(path)
    if not normalized or not is_incidental_research_artifact(normalized):
        return False
    if path_exists_on_ref(base_ref, normalized):
        return revert_tracked_path_from_base(normalized, base_ref=base_ref)
    target = Path(normalized)
    if target.exists() or target.is_symlink():
        target.unlink()
    proc = subprocess.run(
        ["git", "rm", "-f", "--ignore-unmatch", "--", normalized],
        check=False,
        capture_output=True,
        text=True,
    )
    return (not target.exists()) and proc.returncode == 0


def revert_timestamp_only_library_cache(
    path: str, *, base_ref: str, head_ref: str = "HEAD"
) -> bool:
    """Drop no-op library cache timestamp refreshes instead of widening hunt allowlists."""
    normalized = normalize_repo_path(path)
    if not normalized or not is_timestamp_only_library_cache_change(
        normalized,
        base_ref=base_ref,
        head_ref=head_ref,
    ):
        return False
    return revert_tracked_path_from_base(normalized, base_ref=base_ref)


def path_guard_effective_changed_paths(
    *,
    base_ref: str,
    head_ref: str = "HEAD",
    reverted: list[str],
    allowed_paths_added: bool,
) -> list[str]:
    """Paths the PR would still change after path-guard autofix (committed range, not side effects)."""
    changed = committed_changed_paths(base_ref, head_ref)
    reverted_set = set(reverted)
    effective = [path for path in changed if path not in reverted_set]
    tasks_path = COMMITTED_TASKS_PATH.as_posix()
    if allowed_paths_added and tasks_path not in effective:
        effective.append(tasks_path)
    return effective


def autofix_skip_verify_pytest(actions: list[str], *, ci_failure_kinds: list[str]) -> bool:
    """Skip full pytest replay when CI did not fail on pytest and autofix only touched safe files."""
    if not actions:
        return False
    if set(actions).issubset(PATH_GUARD_ONLY_ACTIONS):
        return True
    # Ruff-only failures often never reach pytest in CI; replay uses main site-packages and
    # fails on PR-added symbols/tests even when the PR test job would pass after the fix.
    return actions == ["ruff"] and "pytest" not in ci_failure_kinds


def path_guard_actions_skip_verify_pytest(actions: list[str]) -> bool:
    """True when autofix actions are path-guard-only (legacy helper for tests)."""
    return bool(actions) and set(actions).issubset(PATH_GUARD_ONLY_ACTIONS)


def _suggest_companion_paths(paths: list[str]) -> list[str]:
    """When a test or src path is added, suggest the paired module if it exists."""
    extras: list[str] = []
    for path in paths:
        if path.startswith("tests/test_") and path.endswith(".py"):
            stem = path.removeprefix("tests/test_").removesuffix(".py")
            nested = Path("src/value_investor") / f"{stem.replace('_', '/')}.py"
            flat = Path("src/value_investor") / f"{stem}.py"
            if nested.exists():
                extras.append(nested.as_posix())
            elif flat.exists():
                extras.append(flat.as_posix())
        elif path.startswith("src/value_investor/") and path.endswith(".py"):
            stem = path.removeprefix("src/value_investor/").removesuffix(".py")
            candidate = Path("tests") / f"test_{stem.replace('/', '_')}.py"
            if candidate.exists():
                extras.append(candidate.as_posix())
            if not path.endswith("_cli.py"):
                cli_candidate = Path(f"{path[:-3]}_cli.py")
                if cli_candidate.is_file():
                    extras.append(cli_candidate.as_posix())
    return extras


def attempt_engineering_path_guard_autofix(
    *,
    branch: str,
    base_ref: str,
    head_ref: str = "HEAD",
    log_text: str | None = None,
    tasks_path: Path = COMMITTED_TASKS_PATH,
) -> AutofixResult:
    logs: list[str] = []
    kinds = classify_ci_log_failures(log_text or "")
    if "path_guard" not in kinds:
        return AutofixResult(
            fixed=False,
            kinds=kinds,
            reason="no path guard failure in CI log",
            logs=logs,
        )

    task_id = task_id_from_branch(branch)
    if not task_id:
        return AutofixResult(
            fixed=False,
            kinds=kinds,
            reason="not an engineering task branch",
            logs=logs,
        )

    violation_paths = parse_path_guard_violations(log_text or "")
    if not violation_paths:
        try:
            changed = committed_changed_paths(base_ref, head_ref)
        except RuntimeError as exc:
            return AutofixResult(
                fixed=False,
                kinds=kinds,
                reason=f"git diff failed: {exc}",
                logs=logs,
            )
        guard = validate_engineering_pr_paths_for_task_id(
            task_id,
            changed,
            tasks_path=tasks_path,
        )
        violation_paths = [
            normalize_repo_path(line.split("outside allowed_paths: ", 1)[1])
            for line in guard.violations
            if "outside allowed_paths:" in line
        ]

    incidental = [path for path in violation_paths if is_incidental_research_artifact(path)]
    reverted: list[str] = []
    for path in incidental:
        if revert_incidental_research_artifact(path, base_ref=base_ref):
            reverted.append(path)
            logs.append(f"reverted incidental research artifact: {path}")

    for path in violation_paths:
        if path in reverted:
            continue
        if revert_timestamp_only_library_cache(path, base_ref=base_ref, head_ref=head_ref):
            reverted.append(path)
            logs.append(f"reverted timestamp-only library cache: {path}")

    remaining = [path for path in violation_paths if path not in reverted]
    expand_paths = list(dict.fromkeys([*remaining, *_suggest_companion_paths(remaining)]))
    added: list[str] = []
    if expand_paths:
        _, added = expand_task_allowed_paths(
            task_id,
            expand_paths,
            path=tasks_path,
            committed_path=tasks_path,
        )

    if not reverted and not added:
        reason = (
            "path guard failed but no expandable paths found"
            if not expand_paths
            else "no new allowed_paths to add (blocked or already listed)"
        )
        return AutofixResult(
            fixed=False,
            kinds=kinds,
            reason=reason,
            logs=logs,
        )

    try:
        changed = path_guard_effective_changed_paths(
            base_ref=base_ref,
            head_ref=head_ref,
            reverted=reverted,
            allowed_paths_added=bool(added),
        )
    except RuntimeError as exc:
        return AutofixResult(
            fixed=False,
            kinds=kinds,
            reason=f"git diff failed: {exc}",
            logs=logs,
        )
    guard = validate_engineering_pr_paths_for_task_id(
        task_id,
        changed,
        tasks_path=tasks_path,
    )
    if not guard.ok:
        return AutofixResult(
            fixed=False,
            kinds=kinds,
            reason=f"path guard still failing after autofix: {guard.violations[:3]}",
            logs=logs,
        )

    actions: list[str] = []
    if reverted:
        actions.append("path_guard_revert")
    if added:
        actions.append("path_guard_expand")
        logs.append(f"expanded allowed_paths for {task_id}: {added}")
    if reverted and not added:
        reason = f"reverted path-guard violations: {reverted}"
    elif reverted:
        reason = (
            f"reverted path-guard violations and expanded engineering allowed_paths for {task_id}"
        )
    else:
        reason = "expanded engineering allowed_paths for path guard"
    return AutofixResult(
        fixed=True,
        kinds=["path_guard"],
        reason=reason,
        logs=logs,
        actions=actions,
        skip_verify_pytest=autofix_skip_verify_pytest(actions, ci_failure_kinds=kinds),
        reverted_paths=list(reverted),
    )


def attempt_pr_ci_autofix(
    *,
    base_ref: str,
    head_ref: str = "HEAD",
    log_text: str | None = None,
) -> AutofixResult:
    """
    Apply deterministic CI fixes (scoped ruff) when log text indicates ruff failure.

    Does not attempt pytest or data-json fixes — those need human or engineering-agent work.
    """
    logs: list[str] = []
    kinds = classify_ci_log_failures(log_text or "")

    if ci_bot_already_attempted(head_ref):
        return AutofixResult(
            fixed=False,
            kinds=kinds,
            reason="CI bot fix already attempted on latest commit",
            logs=logs,
        )

    ruff_kinds = [k for k in kinds if k in {"ruff_format", "ruff_check"}]
    if not ruff_kinds:
        reason = "no autofixable ruff failure in CI log"
        if "pytest" in kinds:
            reason = "pytest failure — not autofixable via ruff"
        elif "path_guard" in kinds:
            reason = "path guard failure — use engineering path expand autofix"
        elif "data_json" in kinds:
            reason = "committed data JSON check failed — not autofixable"
        elif "docs_write_guard" in kinds:
            reason = "docs/ write guard failure — not autofixable on PRs"
        elif not kinds:
            reason = "could not classify CI failure from log"
        return AutofixResult(fixed=False, kinds=kinds, reason=reason, logs=logs)

    try:
        files = git_changed_files(base_ref=base_ref, head_ref=head_ref)
    except RuntimeError as exc:
        return AutofixResult(
            fixed=False,
            kinds=kinds,
            reason=f"git diff failed: {exc}",
            logs=logs,
        )

    before_code, before_logs = run_ruff_on_files(files)
    logs.extend(before_logs)
    if before_code == 0:
        return AutofixResult(
            fixed=False,
            kinds=kinds,
            reason="ruff already passes locally on changed files",
            logs=logs,
        )

    fix_code, fix_logs = apply_ruff_autofix(files)
    logs.extend(fix_logs)
    if fix_code != 0:
        return AutofixResult(
            fixed=False,
            kinds=kinds,
            reason="ruff autofix command failed",
            logs=logs,
        )

    verify_code, verify_logs = check_changed_python(base_ref=base_ref, head_ref=head_ref)
    logs.extend(verify_logs)
    if verify_code != 0:
        return AutofixResult(
            fixed=False,
            kinds=kinds,
            reason="ruff still failing after autofix",
            logs=logs,
        )

    return AutofixResult(
        fixed=True,
        kinds=ruff_kinds,
        reason="ruff autofix applied and verified",
        logs=logs,
        actions=["ruff"],
        skip_verify_pytest=autofix_skip_verify_pytest(["ruff"], ci_failure_kinds=kinds),
    )


def run_pr_ci_autofix_pipeline(
    *,
    branch: str,
    base_ref: str,
    head_ref: str = "HEAD",
    log_text: str | None = None,
    tasks_path: Path = COMMITTED_TASKS_PATH,
) -> tuple[AutofixResult, PrCiDiagnosis]:
    """Try ruff then engineering path-guard expand; always return diagnosis."""
    diagnosis = diagnose_pr_ci_failure(branch=branch, log_text=log_text or "")

    if ci_bot_already_attempted(head_ref):
        return AutofixResult(
            fixed=False,
            kinds=diagnosis.kinds,
            reason="CI bot fix already attempted on latest commit",
            logs=[],
        ), diagnosis

    ruff_result = attempt_pr_ci_autofix(
        base_ref=base_ref,
        head_ref=head_ref,
        log_text=log_text,
    )
    if ruff_result.fixed:
        return ruff_result, diagnosis

    if is_engineering_branch(branch) and "path_guard" in diagnosis.kinds:
        path_result = attempt_engineering_path_guard_autofix(
            branch=branch,
            base_ref=base_ref,
            head_ref=head_ref,
            log_text=log_text,
            tasks_path=tasks_path,
        )
        if path_result.fixed:
            return path_result, diagnosis
        return path_result, diagnosis

    return ruff_result, diagnosis


def write_autofix_result(path: Path, result: AutofixResult) -> None:
    path.write_text(json.dumps(result.to_dict(), indent=2) + "\n", encoding="utf-8")


def record_ci_autofix_pr_fix_occasion(
    *,
    diagnosis: PrCiDiagnosis,
    followup: NoAutofixFollowup | None,
    pr_number: int | None,
    branch: str,
    head_sha: str | None = None,
    path: Path | None = None,
    apply: bool = True,
) -> dict[str, Any] | None:
    """Persist a fix occasion when autofix declines (feeds common-issues aggregates)."""
    if pr_number is None:
        return None
    from value_investor.pr_fix_occasions import (
        KIND_CI,
        SOURCE_CI_AUTOFIX,
        normalize_failure_reason,
        record_pr_fix_occasion,
    )

    nodes = pytest_failure_node_ids(diagnosis)
    reason = normalize_failure_reason(
        kind=KIND_CI,
        reason=(followup.why if followup else None) or "ci_pr_autofix_declined",
        failed_check_names=[],
    )
    if nodes:
        reason = f"pytest:{nodes[0]}" if len(nodes) == 1 else f"pytest:{nodes[0]} +{len(nodes) - 1}"
    return record_pr_fix_occasion(
        source=SOURCE_CI_AUTOFIX,
        kind=KIND_CI,
        failure_reason=reason,
        pr_number=pr_number,
        branch=branch,
        task_id=diagnosis.engineering_task_id,
        head_sha=head_sha,
        notes=(followup.detail if followup else None),
        path=path,
        apply=apply,
    )


def should_dispatch_red_pr_triage_after_no_autofix(
    *,
    plan: dict[str, Any],
) -> bool:
    """Event-driven triage owns follow-up when ci-pr-autofix did not dispatch heal."""
    return not bool(plan.get("dispatch_engineering_agent"))


def should_dispatch_project_traffic_after_no_autofix(
    *,
    diagnosis: PrCiDiagnosis,
    followup: NoAutofixFollowup | None,
) -> bool:
    """After pytest no-fix, nudge project-traffic to classify stuck PRs without waiting for cron."""
    if followup and followup.action == "rerun_failed_ci":
        return False
    kinds = list(diagnosis.kinds)
    return "pytest" in kinds or ("docs_write_guard" in kinds and "pytest" not in kinds)


def plan_pr_ci_test_heal_dispatch(
    *,
    branch: str,
    diagnosis: PrCiDiagnosis,
    head_sha: str | None,
    tasks_path: Path = COMMITTED_TASKS_PATH,
) -> dict[str, Any]:
    """Expand allowlist and return dispatch plan for a narrow test-only heal round."""
    from value_investor.pr_ci_test_heal import (
        apply_pr_ci_test_heal_allowlist,
        eligible_pr_ci_test_heal,
    )

    eligible, reason, task_id = eligible_pr_ci_test_heal(
        branch=branch,
        diagnosis_kinds=list(diagnosis.kinds),
        pytest_failures=list(diagnosis.pytest_failures),
        tasks_path=tasks_path,
    )
    plan: dict[str, Any] = {
        "eligible": eligible,
        "reason": reason,
        "task_id": task_id,
        "dispatch_engineering_agent": False,
    }

    guard_paths = list(diagnosis.docs_write_guard_paths or [])
    if "docs_write_guard" in diagnosis.kinds and not diagnosis.pytest_failures and guard_paths:
        from value_investor.ops_monitor import _github_repo, _github_token
        from value_investor.pr_ci_test_heal import (
            docs_write_guard_also_fail_on_main,
            record_pr_ci_test_heal_skip,
            resolve_pr_open_task_id,
        )

        repo = _github_repo()
        token = _github_token()
        task_id_guard = resolve_pr_open_task_id(branch=branch, tasks_path=tasks_path)
        if task_id_guard:
            skip_heal, main_reason = docs_write_guard_also_fail_on_main(
                guard_paths,
                repo=repo,
                token=token,
            )
            if skip_heal:
                record_pr_ci_test_heal_skip(
                    task_id=task_id_guard,
                    reason=main_reason,
                    head_sha=head_sha,
                    tasks_path=tasks_path,
                    apply=True,
                    detail="docs_write_guard matches main CI",
                )
                plan["reason"] = main_reason
                plan["eligible"] = False
                plan["task_id"] = task_id_guard
                return plan

    if not eligible or not task_id:
        return plan
    from value_investor.ops_monitor import _github_repo, _github_token
    from value_investor.pr_ci_test_heal import (
        pytest_failures_also_fail_on_main,
        record_pr_ci_test_heal_skip,
    )

    repo = _github_repo()
    token = _github_token()
    skip_heal, main_reason = pytest_failures_also_fail_on_main(
        list(diagnosis.pytest_failures),
        repo=repo,
        token=token,
    )
    if skip_heal:
        plan["reason"] = main_reason
        plan["eligible"] = False
        record_pr_ci_test_heal_skip(
            task_id=task_id,
            reason=main_reason,
            head_sha=head_sha,
            tasks_path=tasks_path,
            apply=True,
        )
        return plan
    expanded = apply_pr_ci_test_heal_allowlist(
        task_id=task_id,
        pytest_failures=list(diagnosis.pytest_failures),
        head_sha=head_sha,
        tasks_path=tasks_path,
        apply=False,
    )
    if not expanded.get("applied") and expanded.get("reason") == "already_dispatched_for_head":
        plan["reason"] = expanded["reason"]
        return plan
    plan["allowlist_preview"] = expanded
    plan["dispatch_engineering_agent"] = True
    return plan


def commit_pr_ci_test_heal_and_mark_dispatched(
    *,
    task_id: str,
    pytest_failures: list[dict[str, str]],
    head_sha: str | None,
    tasks_path: Path = COMMITTED_TASKS_PATH,
) -> dict[str, Any]:
    from value_investor.pr_ci_test_heal import (
        apply_pr_ci_test_heal_allowlist,
        mark_pr_ci_test_heal_dispatched,
    )

    expanded = apply_pr_ci_test_heal_allowlist(
        task_id=task_id,
        pytest_failures=pytest_failures,
        head_sha=head_sha,
        tasks_path=tasks_path,
        apply=True,
    )
    mark_pr_ci_test_heal_dispatched(task_id=task_id, head_sha=head_sha, tasks_path=tasks_path)
    return expanded
