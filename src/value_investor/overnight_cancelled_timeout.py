"""Detect GitHub Actions job-timeout cancels via the jobs API (no log download)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from value_investor.ops_monitor import _parse_github_time, github_api_get

MAX_CANCELLED_JOBS_API_LOOKUPS = 6
_GITHUB_DEFAULT_JOB_TIMEOUT_MINUTES = 360
_TIMEOUT_TOLERANCE_SECONDS = 180
_JOB_TIMEOUT_ANNOTATION_RE = re.compile(
    r"exceeded the maximum execution time|"
    r"not completed within the maximum allowed time|"
    r"timed out after \d+ minutes",
    re.IGNORECASE,
)
_MATRIX_JOB_NAME_RE = re.compile(r"^(.+?)\s*\([^)]+\)\s*$")
_GHA_EXPR_RE = re.compile(r"\$\{\{[^}]+\}\}")
_WORKFLOW_JOB_BLOCK_RE = re.compile(
    r"^  ([a-zA-Z][\w-]*):\s*\n(.*?)(?=^  [a-zA-Z][\w-]*:\s*$|\Z)",
    re.MULTILINE | re.DOTALL,
)
_WORKFLOW_TIMEOUT_RE = re.compile(r"^\s{4}timeout-minutes:\s*(\d+)\s*$", re.MULTILINE)
_SETUP_COMPLETE_STEP_NAMES = frozenset({"set up job", "complete job"})


def _load_yaml_module() -> Any | None:
    try:
        import yaml
    except ImportError:
        return None
    return yaml


def _parse_job_id_only_timeouts(
    workflow_text: str,
    *,
    default_minutes: int = _GITHUB_DEFAULT_JOB_TIMEOUT_MINUTES,
) -> dict[str, int]:
    """Map workflow job id → timeout-minutes without PyYAML (display names omitted)."""
    if "jobs:" not in workflow_text:
        return {}
    timeouts: dict[str, int] = {}
    for match in _WORKFLOW_JOB_BLOCK_RE.finditer(workflow_text):
        job_id, body = match.group(1), match.group(2)
        cap = _WORKFLOW_TIMEOUT_RE.search(body)
        timeouts[job_id] = int(cap.group(1)) if cap else default_minutes
    return timeouts


def _display_name_lookup_keys(name_value: str, job_id: str) -> list[str]:
    """Static keys for a workflow job ``name:`` (may contain ``${{ }}``)."""
    stripped = _GHA_EXPR_RE.sub("", name_value).strip()
    stripped = re.sub(r"\s+", " ", stripped)
    keys: list[str] = []
    if stripped:
        keys.append(stripped)
        if "(" in stripped:
            prefix = stripped.split("(", 1)[0].strip()
            if prefix:
                keys.append(prefix)
    if job_id not in keys:
        keys.append(job_id)
    return keys


def build_workflow_job_timeout_lookup(
    workflow_data: dict[str, Any],
    *,
    default_minutes: int = _GITHUB_DEFAULT_JOB_TIMEOUT_MINUTES,
) -> dict[str, int]:
    """Map API job names and YAML job ids → timeout-minutes."""
    lookup: dict[str, int] = {}
    jobs = workflow_data.get("jobs")
    if not isinstance(jobs, dict):
        return lookup
    for job_id, job_def in jobs.items():
        if not isinstance(job_def, dict):
            continue
        raw_timeout = job_def.get("timeout-minutes", default_minutes)
        try:
            timeout = int(raw_timeout)
        except (TypeError, ValueError):
            timeout = default_minutes
        lookup[job_id] = timeout
        name = job_def.get("name")
        if isinstance(name, str) and name.strip():
            for key in _display_name_lookup_keys(name, job_id):
                lookup.setdefault(key, timeout)
    return lookup


def parse_workflow_job_timeouts_minutes(
    workflow_text: str,
    *,
    default_minutes: int = _GITHUB_DEFAULT_JOB_TIMEOUT_MINUTES,
) -> dict[str, int]:
    """Parse committed workflow YAML into a timeout lookup table."""
    if not workflow_text.strip():
        return {}
    yaml_mod = _load_yaml_module()
    if yaml_mod is None:
        return _parse_job_id_only_timeouts(workflow_text, default_minutes=default_minutes)
    try:
        data = yaml_mod.safe_load(workflow_text)
    except yaml_mod.YAMLError:
        return _parse_job_id_only_timeouts(workflow_text, default_minutes=default_minutes)
    if not isinstance(data, dict):
        return _parse_job_id_only_timeouts(workflow_text, default_minutes=default_minutes)
    return build_workflow_job_timeout_lookup(data, default_minutes=default_minutes)


def load_workflow_job_timeouts_minutes(
    workflow_file: str,
    *,
    workflows_dir: Path | None = None,
    default_minutes: int = _GITHUB_DEFAULT_JOB_TIMEOUT_MINUTES,
) -> dict[str, int]:
    workflows_dir = workflows_dir or Path(".github/workflows")
    path = workflows_dir / workflow_file
    if not path.is_file():
        return {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    return parse_workflow_job_timeouts_minutes(text, default_minutes=default_minutes)


def resolve_job_timeout_minutes(
    api_job_name: str,
    lookup: dict[str, int],
    *,
    default_minutes: int = _GITHUB_DEFAULT_JOB_TIMEOUT_MINUTES,
) -> int:
    """Resolve GitHub Actions job display name (incl. matrix suffix) to timeout cap."""
    name = str(api_job_name or "").strip()
    if not name:
        return default_minutes
    if name in lookup:
        return lookup[name]
    matrix_match = _MATRIX_JOB_NAME_RE.match(name)
    if matrix_match:
        base = matrix_match.group(1).strip()
        if base in lookup:
            return lookup[base]
    return default_minutes


def _job_duration_seconds(job: dict[str, Any]) -> int | None:
    started = _parse_github_time(str(job.get("started_at") or ""))
    completed = _parse_github_time(str(job.get("completed_at") or ""))
    if started is None or completed is None:
        return None
    return max(0, int((completed - started).total_seconds()))


def _timeout_step_hit(job: dict[str, Any]) -> str | None:
    steps = job.get("steps") or []
    if not isinstance(steps, list):
        return None
    for step in reversed(steps):
        if not isinstance(step, dict):
            continue
        name = str(step.get("name") or "")
        if name.lower() in _SETUP_COMPLETE_STEP_NAMES:
            continue
        conclusion = str(step.get("conclusion") or "")
        status = str(step.get("status") or "")
        if conclusion == "cancelled" or status == "in_progress":
            return name
    return None


def _mentions_job_timeout_in_payload(value: Any) -> bool:
    if isinstance(value, str):
        return bool(_JOB_TIMEOUT_ANNOTATION_RE.search(value))
    if isinstance(value, dict):
        return any(_mentions_job_timeout_in_payload(item) for item in value.values())
    if isinstance(value, list):
        return any(_mentions_job_timeout_in_payload(item) for item in value)
    return False


def infer_cancelled_job_timeout(
    *,
    workflow_file: str,
    jobs: list[dict[str, Any]],
    job_timeouts_minutes: dict[str, int] | None = None,
    workflows_dir: Path | None = None,
    tolerance_seconds: int = _TIMEOUT_TOLERANCE_SECONDS,
) -> dict[str, Any] | None:
    """Return hub routing metadata when a cancelled run hit a job timeout cap."""
    if not jobs:
        return None
    caps = job_timeouts_minutes
    if caps is None:
        caps = load_workflow_job_timeouts_minutes(workflow_file, workflows_dir=workflows_dir)
    for job in jobs:
        if not isinstance(job, dict):
            continue
        conclusion = str(job.get("conclusion") or "")
        if conclusion not in {"cancelled", "timed_out"}:
            continue
        job_name = str(job.get("name") or "")
        duration = _job_duration_seconds(job)
        if duration is None:
            continue
        timeout_minutes = resolve_job_timeout_minutes(job_name, caps)
        cap_seconds = timeout_minutes * 60
        step_name = _timeout_step_hit(job)
        annotation_hit = _mentions_job_timeout_in_payload(job)
        at_cap = duration >= cap_seconds - tolerance_seconds
        is_timeout = conclusion == "timed_out" or annotation_hit or (at_cap and bool(step_name))
        if not is_timeout:
            continue
        step_label = step_name or "(workflow job timeout)"
        summary = (
            f"{workflow_file}: job `{job_name}` cancelled at ~{duration // 60}m "
            f"(cap {timeout_minutes}m); step: {step_label}"
        )
        return {
            "kind": "job_timeout",
            "workflow_file": workflow_file,
            "job_name": job_name,
            "duration_seconds": duration,
            "timeout_minutes": timeout_minutes,
            "step_name": step_label,
            "summary": summary,
        }
    return None


def fetch_workflow_run_jobs(
    run_id: int | str,
    *,
    repo: str,
    token: str,
) -> dict[str, Any]:
    owner, name = repo.split("/", 1)
    payload = github_api_get(
        f"/repos/{owner}/{name}/actions/runs/{run_id}/jobs?per_page=30",
        token=token,
    )
    return payload if isinstance(payload, dict) else {}


def infer_cancelled_job_timeout_from_run(
    run_id: int | str,
    *,
    workflow_file: str,
    repo: str,
    token: str,
    workflows_dir: Path | None = None,
) -> dict[str, Any] | None:
    payload = fetch_workflow_run_jobs(run_id, repo=repo, token=token)
    jobs = list(payload.get("jobs") or [])
    return infer_cancelled_job_timeout(
        workflow_file=workflow_file,
        jobs=jobs,
        workflows_dir=workflows_dir,
    )


def jobs_fixture_from_json(path: Path) -> list[dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict) and "jobs" in data:
        return list(data["jobs"] or [])
    if isinstance(data, list):
        return data
    return []
