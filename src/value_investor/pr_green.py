"""Authoritative PR CI green check pinned to the current head SHA.

Lists every GitHub check run and legacy status context on that exact commit,
optionally waits until nothing is queued or in progress, and emits a one-line
verdict suitable for agent reports.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

# Check-run API (status + conclusion)
_CHECK_RUN_PENDING = frozenset({"queued", "in_progress", "pending", "waiting"})
_CHECK_RUN_PASS = frozenset({"success", "skipped", "neutral"})
_CHECK_RUN_FAIL = frozenset(
    {
        "failure",
        "cancelled",
        "timed_out",
        "action_required",
        "stale",
        "startup_failure",
    }
)

# Legacy commit status API (state)
_STATUS_PENDING = frozenset({"pending"})
_STATUS_PASS = frozenset({"success"})
_STATUS_FAIL = frozenset({"failure", "error"})

EXIT_GREEN = 0
EXIT_NOT_GREEN = 1
EXIT_PENDING = 2

DEFAULT_WAIT_TIMEOUT_SECONDS = 1800.0
DEFAULT_POLL_INTERVAL_SECONDS = 15.0
DEFAULT_MIN_SETTLE_SECONDS = 60.0
CI_WORKFLOW_NAME = "CI"
# PR CI job names as reported on check runs (see .github/workflows/ci.yml).
DEFAULT_EXPECTED_PR_JOB_CHECKS = frozenset(
    {
        "validate",
        "engineering-path-guard",
        "test (0)",
        "test (1)",
        "test (2)",
        "test (3)",
    }
)
_ACTIVE_WORKFLOW_RUN_STATUSES = frozenset(
    {"queued", "in_progress", "waiting", "pending", "requested"}
)


@dataclass(frozen=True)
class UnifiedCheck:
    """One CI row after merging check-runs and status contexts."""

    name: str
    category: str  # pass | fail | pending
    url: str
    source: str  # check_run | status


@dataclass
class PrGreenResult:
    pr_number: int
    head_sha: str
    checks: list[UnifiedCheck] = field(default_factory=list)
    head_moved: bool = False
    timed_out: bool = False
    initial_head_sha: str | None = None
    coverage_ready: bool = True
    coverage_notes: list[str] = field(default_factory=list)

    @property
    def total_count(self) -> int:
        return len(self.checks)

    @property
    def pass_count(self) -> int:
        return sum(1 for row in self.checks if row.category == "pass")

    @property
    def is_green(self) -> bool:
        return (
            self.coverage_ready
            and bool(self.checks)
            and all(row.category == "pass" for row in self.checks)
        )

    @property
    def has_pending(self) -> bool:
        return any(row.category == "pending" for row in self.checks)

    @property
    def failing_checks(self) -> list[UnifiedCheck]:
        return [row for row in self.checks if row.category == "fail"]

    @property
    def pending_checks(self) -> list[UnifiedCheck]:
        return [row for row in self.checks if row.category == "pending"]

    @property
    def exit_code(self) -> int:
        if self.is_green:
            return EXIT_GREEN
        if self.failing_checks:
            return EXIT_NOT_GREEN
        return EXIT_PENDING

    def verdict_line(self) -> str:
        sha = self.head_sha
        if self.is_green:
            return f"GREEN {sha} {self.pass_count}/{self.total_count}"
        return f"NOT GREEN {sha}"

    def detail_lines(self) -> list[str]:
        lines: list[str] = []
        if self.head_moved and self.initial_head_sha and self.initial_head_sha != self.head_sha:
            lines.append(f"head moved during wait: {self.initial_head_sha} -> {self.head_sha}")
        if not self.checks:
            lines.append("no check runs or status contexts on head commit yet")
        for row in self.failing_checks + self.pending_checks:
            suffix = f" {row.url}" if row.url else ""
            tag = "fail" if row.category == "fail" else "pending"
            lines.append(f"{tag}: {row.name}{suffix}")
        if self.timed_out and self.has_pending:
            lines.append("timed out waiting for checks to finish")
        for note in self.coverage_notes:
            lines.append(f"coverage: {note}")
        return lines


class GhApiCaller(Protocol):
    def __call__(self, path: str, *, paginate: bool = False) -> Any: ...


def _default_repo() -> str | None:
    value = os.environ.get("GITHUB_REPOSITORY", "").strip()
    if value and "/" in value:
        return value
    result = subprocess.run(
        ["gh", "repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode == 0:
        repo = (result.stdout or "").strip()
        return repo or None
    return None


def _run_gh_api(path: str, *, paginate: bool = False) -> Any:
    args = ["gh", "api"]
    if paginate:
        args.append("--paginate")
    args.append(path)
    result = subprocess.run(args, check=False, capture_output=True, text=True)
    if result.returncode != 0:
        message = (result.stderr or result.stdout or "gh api failed").strip()
        raise RuntimeError(message)
    raw = (result.stdout or "").strip()
    if not raw:
        return []
    if paginate:
        # gh --paginate concatenates JSON arrays across pages.
        if raw.startswith("["):
            merged: list[Any] = []
            decoder = json.JSONDecoder()
            idx = 0
            while idx < len(raw):
                while idx < len(raw) and raw[idx].isspace():
                    idx += 1
                if idx >= len(raw):
                    break
                chunk, end = decoder.raw_decode(raw, idx)
                if isinstance(chunk, list):
                    merged.extend(chunk)
                elif chunk is not None:
                    merged.append(chunk)
                idx = end
            return merged
        return json.loads(raw)
    return json.loads(raw)


def _paginate_list(
    path_template: str,
    list_key: str,
    *,
    gh_api: GhApiCaller,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    page = 1
    while True:
        path = path_template.format(page=page)
        payload = gh_api(path, paginate=False)
        if isinstance(payload, list):
            batch = payload
        elif isinstance(payload, dict):
            batch = payload.get(list_key) if list_key else []
        else:
            batch = []
        if not isinstance(batch, list):
            break
        chunk = [row for row in batch if isinstance(row, dict)]
        if not chunk:
            break
        rows.extend(chunk)
        if len(chunk) < 100:
            break
        page += 1
    return rows


def _check_run_category(row: dict[str, Any]) -> str:
    status = str(row.get("status") or "").strip().lower()
    if status in _CHECK_RUN_PENDING or status not in {"completed"}:
        return "pending"
    conclusion = str(row.get("conclusion") or "").strip().lower()
    if conclusion in _CHECK_RUN_PASS:
        return "pass"
    if conclusion in _CHECK_RUN_FAIL:
        return "fail"
    if not conclusion:
        return "pending"
    return "fail"


def _status_category(row: dict[str, Any]) -> str:
    state = str(row.get("state") or "").strip().lower()
    if state in _STATUS_PASS:
        return "pass"
    if state in _STATUS_FAIL:
        return "fail"
    if state in _STATUS_PENDING:
        return "pending"
    return "fail"


def _merge_checks(rows: list[UnifiedCheck]) -> list[UnifiedCheck]:
    """Dedupe by source+name, keeping the strictest category (fail > pending > pass)."""
    rank = {"pass": 0, "pending": 1, "fail": 2}
    best: dict[tuple[str, str], UnifiedCheck] = {}
    for row in rows:
        key = (row.source, row.name)
        current = best.get(key)
        if current is None or rank[row.category] > rank[current.category]:
            best[key] = row
    return sorted(best.values(), key=lambda r: (r.source, r.name.lower()))


def fetch_pr_head_sha(
    pr_number: int,
    *,
    repo: str,
    gh_api: GhApiCaller | None = None,
) -> str:
    caller = gh_api or _run_gh_api
    owner, name = repo.split("/", 1)
    payload = caller(f"/repos/{owner}/{name}/pulls/{pr_number}", paginate=False)
    if not isinstance(payload, dict):
        raise RuntimeError(f"unexpected pull response for #{pr_number}")
    head = payload.get("head") or {}
    sha = str(head.get("sha") or "").strip()
    if not sha:
        raise RuntimeError(f"pull #{pr_number} has no head.sha")
    return sha


def fetch_checks_for_sha(
    sha: str,
    *,
    repo: str,
    gh_api: GhApiCaller | None = None,
) -> list[UnifiedCheck]:
    caller = gh_api or _run_gh_api
    owner, name = repo.split("/", 1)
    base = f"/repos/{owner}/{name}/commits/{sha}"

    check_rows = _paginate_list(
        base + "/check-runs?per_page=100&page={page}",
        "check_runs",
        gh_api=caller,
    )
    status_rows = _paginate_list(
        base + "/statuses?per_page=100&page={page}",
        "statuses",
        gh_api=caller,
    )

    unified: list[UnifiedCheck] = []
    for row in check_rows:
        name = str(row.get("name") or "").strip()
        if not name:
            continue
        unified.append(
            UnifiedCheck(
                name=name,
                category=_check_run_category(row),
                url=str(row.get("details_url") or row.get("html_url") or "").strip(),
                source="check_run",
            )
        )
    for row in status_rows:
        name = str(row.get("context") or row.get("name") or "").strip()
        if not name:
            continue
        unified.append(
            UnifiedCheck(
                name=name,
                category=_status_category(row),
                url=str(row.get("target_url") or "").strip(),
                source="status",
            )
        )
    return _merge_checks(unified)


def fetch_workflow_runs_for_sha(
    sha: str,
    *,
    repo: str,
    gh_api: GhApiCaller | None = None,
) -> list[dict[str, Any]]:
    caller = gh_api or _run_gh_api
    owner, name = repo.split("/", 1)
    return _paginate_list(
        f"/repos/{owner}/{name}/actions/runs?head_sha={sha}&per_page=100&page={{page}}",
        "workflow_runs",
        gh_api=caller,
    )


def fetch_commit_for_sha(
    sha: str,
    *,
    repo: str,
    gh_api: GhApiCaller | None = None,
) -> dict[str, Any]:
    caller = gh_api or _run_gh_api
    owner, name = repo.split("/", 1)
    payload = caller(f"/repos/{owner}/{name}/commits/{sha}", paginate=False)
    return payload if isinstance(payload, dict) else {}


def _parse_utc_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)
    except ValueError:
        return None


def head_landed_at_utc(
    *,
    workflow_runs: list[dict[str, Any]],
    commit: dict[str, Any] | None,
) -> datetime | None:
    """When the head commit landed: earliest workflow run on the SHA, else committer date."""
    earliest: datetime | None = None
    for row in workflow_runs:
        ts = _parse_utc_datetime(str(row.get("created_at") or ""))
        if ts is not None and (earliest is None or ts < earliest):
            earliest = ts
    if earliest is not None:
        return earliest
    commit_body = (commit or {}).get("commit")
    if isinstance(commit_body, dict):
        for key in ("committer", "author"):
            block = commit_body.get(key)
            if not isinstance(block, dict):
                continue
            ts = _parse_utc_datetime(str(block.get("date") or ""))
            if ts is not None:
                return ts
    return None


def settle_ok_for_head(
    *,
    landed_at: datetime | None,
    now_utc: datetime,
    settle_required: float,
) -> bool:
    if landed_at is None:
        return False
    return (now_utc - landed_at).total_seconds() >= settle_required


def _min_settle_seconds(override: float | None) -> float:
    if override is not None:
        return max(0.0, float(override))
    raw = os.environ.get("PR_GREEN_MIN_SETTLE_SECONDS", "").strip()
    if raw:
        try:
            return max(0.0, float(raw))
        except ValueError:
            pass
    return DEFAULT_MIN_SETTLE_SECONDS


def assess_ci_coverage(
    checks: list[UnifiedCheck],
    workflow_runs: list[dict[str, Any]],
    *,
    settle_ok: bool,
    expected_job_names: frozenset[str] | None = None,
) -> tuple[bool, list[str]]:
    """Return whether required CI jobs/workflows registered and settled on the head."""
    expected = expected_job_names or DEFAULT_EXPECTED_PR_JOB_CHECKS
    notes: list[str] = []

    if not settle_ok:
        notes.append("settle window not elapsed for head")
        return False, notes

    ci_runs = [row for row in workflow_runs if str(row.get("name") or "") == CI_WORKFLOW_NAME]
    if not ci_runs:
        notes.append("no CI workflow run registered for head yet")
        return False, notes

    active = [
        row
        for row in ci_runs
        if str(row.get("status") or "").strip().lower() in _ACTIVE_WORKFLOW_RUN_STATUSES
    ]
    if active:
        names = ", ".join(str(row.get("name") or CI_WORKFLOW_NAME) for row in active[:4])
        notes.append(f"CI workflow run(s) still active on head: {names}")
        return False, notes

    present = {row.name for row in checks}
    missing = sorted(name for name in expected if name not in present)
    if missing:
        notes.append("checks not registered yet: " + ", ".join(missing))
        return False, notes

    return True, notes


def evaluate_pr_green(
    pr_number: int,
    *,
    repo: str | None = None,
    gh_api: GhApiCaller | None = None,
    wait: bool = False,
    timeout_seconds: float = DEFAULT_WAIT_TIMEOUT_SECONDS,
    poll_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS,
    min_settle_seconds: float | None = None,
    expected_job_names: frozenset[str] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    monotonic_fn: Callable[[], float] = time.monotonic,
    now_fn: Callable[[], datetime] | None = None,
) -> PrGreenResult:
    """Return CI verdict for ``pr_number`` pinned to the current head SHA."""
    resolved_repo = repo or _default_repo()
    if not resolved_repo:
        raise RuntimeError("GITHUB_REPOSITORY not set and gh repo view failed")

    caller = gh_api or _run_gh_api
    deadline = monotonic_fn() + max(0.0, timeout_seconds)
    initial_head = fetch_pr_head_sha(pr_number, repo=resolved_repo, gh_api=caller)
    head_sha = initial_head
    head_moved = False
    settle_required = _min_settle_seconds(min_settle_seconds)
    current_time = now_fn or (lambda: datetime.now(UTC))

    while True:
        now_utc = current_time()
        checks = fetch_checks_for_sha(head_sha, repo=resolved_repo, gh_api=caller)
        workflow_runs = fetch_workflow_runs_for_sha(head_sha, repo=resolved_repo, gh_api=caller)
        commit = fetch_commit_for_sha(head_sha, repo=resolved_repo, gh_api=caller)
        landed_at = head_landed_at_utc(workflow_runs=workflow_runs, commit=commit)
        settle_ok = settle_ok_for_head(
            landed_at=landed_at,
            now_utc=now_utc,
            settle_required=settle_required,
        )
        coverage_ready, coverage_notes = assess_ci_coverage(
            checks,
            workflow_runs,
            settle_ok=settle_ok,
            expected_job_names=expected_job_names,
        )
        result = PrGreenResult(
            pr_number=pr_number,
            head_sha=head_sha,
            checks=checks,
            head_moved=head_moved,
            initial_head_sha=initial_head,
            coverage_ready=coverage_ready,
            coverage_notes=coverage_notes,
        )
        if result.is_green or result.failing_checks:
            return result

        if not wait:
            return result

        if monotonic_fn() >= deadline:
            result.timed_out = True
            return result

        sleep_fn(max(0.0, poll_interval_seconds))

        latest_head = fetch_pr_head_sha(pr_number, repo=resolved_repo, gh_api=caller)
        if latest_head != head_sha:
            head_moved = True
            head_sha = latest_head

    raise AssertionError("unreachable")


def format_pr_green_output(result: PrGreenResult) -> str:
    lines = [result.verdict_line(), *result.detail_lines()]
    return "\n".join(lines)
