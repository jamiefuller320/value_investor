"""Meta-lane workflow failures (PR7): coalesce JSON, eng-agent stale task_id, import-cron 401."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from value_investor.storage import read_json, write_json
from value_investor.ui_state_reconciliation import local_date_for_timezone
from value_investor.workflow_failure_classifier import RCA_META_CONFIG

logger = logging.getLogger(__name__)

STORE_FILENAME = "meta_workflow_health.json"
STORE_SCHEMA_VERSION = 1
META_FAILURE_PREFIX = "Meta workflow failure:"
META_SCAN_HOURS = 36
MAX_LOG_FETCHES_PER_PASS = 4

_PAT_TOKEN_SKIP_RE = re.compile(
    r"(?i)WORKFLOW_DISPATCH_PAT|Resource not accessible by integration|"
    r"could not create workflow dispatch event|"
    r"engineering.queue.*token|queue dispatch.*PAT",
)

_META_SPECS: tuple[dict[str, Any], ...] = (
    {
        "signature": "meta/coalesce_json_decode",
        "workflow_file": "serial-workflow-coalesce-dispatch.yml",
        "title": f"{META_FAILURE_PREFIX} coalesce JSON decode",
        "log_patterns": (
            re.compile(r"JSONDecodeError", re.I),
            re.compile(r"json\.decoder\.JSONDecodeError", re.I),
            re.compile(r"Extra data:\s*line\s+1", re.I),
        ),
        "allowed_paths": [
            ".github/workflows/serial-workflow-coalesce-dispatch.yml",
            "src/value_investor/workflow_dispatch_cli.py",
            "src/value_investor/workflow_dispatch_coalesce.py",
            "tests/test_workflow_dispatch_coalesce.py",
        ],
    },
    {
        "signature": "meta/eng_agent_stale_task_id",
        "workflow_file": "engineering-agent.yml",
        "title": f"{META_FAILURE_PREFIX} engineering agent stale task_id",
        "log_patterns": (
            re.compile(r"No open engineering tasks in queue", re.I),
            re.compile(r"Resolve engineering task id", re.I),
        ),
        "allowed_paths": [
            ".github/workflows/engineering-agent.yml",
            "src/value_investor/engineering_sync.py",
            "tests/test_engineering_sync.py",
        ],
    },
    {
        "signature": "meta/import_cron_401",
        "workflow_file": "import-ingest-crons.yml",
        "title": f"{META_FAILURE_PREFIX} import-cron 401 flake",
        "log_patterns": (
            re.compile(r"\b401\b", re.I),
            re.compile(r"HTTPError.*401|Unauthorized", re.I),
        ),
        "allowed_paths": [
            ".github/workflows/import-ingest-crons.yml",
            "scripts/import_cron_jobs.py",
            "tests/test_import_cron_jobs.py",
        ],
    },
)

_SPECS_BY_WORKFLOW: dict[str, list[dict[str, Any]]] = {}
for _spec in _META_SPECS:
    _SPECS_BY_WORKFLOW.setdefault(str(_spec["workflow_file"]), []).append(_spec)


@dataclass(frozen=True)
class MetaFailureMatch:
    signature: str
    workflow_file: str
    title: str
    allowed_paths: tuple[str, ...]
    run_id: str | None
    run_url: str | None
    log_excerpt: str


def meta_spec_for_signature(signature: str) -> dict[str, Any] | None:
    for spec in _META_SPECS:
        if str(spec["signature"]) == signature:
            return spec
    return None


def classify_meta_failure_log(
    workflow_file: str,
    log_text: str,
    *,
    exclude_pat_rollups: bool = True,
) -> dict[str, Any] | None:
    """Return matching meta spec dict when log matches (no PAT/token rollup)."""
    if exclude_pat_rollups and _PAT_TOKEN_SKIP_RE.search(log_text or ""):
        return None
    specs = _SPECS_BY_WORKFLOW.get(workflow_file.strip()) or []
    for spec in specs:
        if any(pat.search(log_text or "") for pat in spec["log_patterns"]):
            return spec
    return None


def load_meta_workflow_health(data_dir: Path) -> dict[str, Any]:
    path = Path(data_dir) / STORE_FILENAME
    if not path.is_file():
        return {"schema_version": STORE_SCHEMA_VERSION, "signatures": {}}
    try:
        payload = read_json(path)
    except (OSError, ValueError, TypeError):
        return {"schema_version": STORE_SCHEMA_VERSION, "signatures": {}}
    return payload if isinstance(payload, dict) else {"schema_version": STORE_SCHEMA_VERSION}


def write_meta_workflow_health(store: dict[str, Any], *, data_dir: Path) -> None:
    path = Path(data_dir) / STORE_FILENAME
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, store, compact=False)


def _parse_github_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _dedupe_matches(matches: list[MetaFailureMatch]) -> list[MetaFailureMatch]:
    by_sig: dict[str, MetaFailureMatch] = {}
    for row in matches:
        by_sig[row.signature] = row
    return list(by_sig.values())


def scan_meta_failures_from_runs(
    runs_by_workflow: dict[str, list[dict[str, Any]]],
    *,
    logs_by_run_id: dict[str, str] | None = None,
    now: datetime | None = None,
) -> list[MetaFailureMatch]:
    """Classify injected or fetched failure runs (main branch)."""
    now = now or datetime.now(UTC)
    cutoff = now.replace(microsecond=0) - timedelta(hours=META_SCAN_HOURS)
    logs_by_run_id = logs_by_run_id or {}
    matches: list[MetaFailureMatch] = []
    for workflow_file in _SPECS_BY_WORKFLOW:
        for run in runs_by_workflow.get(workflow_file) or []:
            if str(run.get("conclusion") or "") not in {"failure", "timed_out"}:
                continue
            run_at = _parse_github_time(str(run.get("created_at") or ""))
            if run_at is not None and run_at < cutoff:
                continue
            branch = str(run.get("head_branch") or "")
            event = str(run.get("event") or "")
            if event == "push" and branch != "main":
                continue
            run_id = str(run.get("id") or "")
            log_text = logs_by_run_id.get(run_id, "")
            spec = classify_meta_failure_log(workflow_file, log_text)
            if spec is None:
                continue
            matches.append(
                MetaFailureMatch(
                    signature=str(spec["signature"]),
                    workflow_file=workflow_file,
                    title=str(spec["title"]),
                    allowed_paths=tuple(spec["allowed_paths"]),
                    run_id=run_id or None,
                    run_url=str(run.get("html_url") or "") or None,
                    log_excerpt=(log_text or "")[:4000],
                )
            )
    return _dedupe_matches(matches)


def build_meta_registry(
    matches: list[MetaFailureMatch],
    *,
    store: dict[str, Any],
    local_date: str,
    now: datetime,
) -> dict[str, Any]:
    sigs = dict(store.get("signatures") or {})
    for row in matches:
        sigs[row.signature] = {
            "workflow_file": row.workflow_file,
            "title": row.title,
            "latest_run_id": row.run_id,
            "latest_run_url": row.run_url,
            "last_local_date": local_date,
            "last_seen_at": now.isoformat(),
            "log_excerpt": row.log_excerpt[:2000],
        }
    return {
        "schema_version": STORE_SCHEMA_VERSION,
        "generated_at": now.isoformat(),
        "local_date": local_date,
        "signatures": sigs,
    }


def meta_findings_for_matches(
    matches: list[MetaFailureMatch],
    *,
    local_date: str,
    store: dict[str, Any],
) -> list[Any]:
    from value_investor.ops_monitor import OpsFinding

    _ = store
    findings: list[OpsFinding] = []
    for row in matches:
        summary = (
            f"Meta lane ({row.signature}) on {row.workflow_file}; "
            f"latest run {row.run_id or 'unknown'}."
        )
        if row.run_url:
            summary += f" {row.run_url}"
        summary = f"{summary} signature={row.signature}"
        findings.append(
            OpsFinding(
                severity="warn",
                category="workflows",
                title=row.title,
                summary=summary,
                auto_fixable=False,
            )
        )
    return findings


def check_meta_workflow_failures(
    *,
    repo: str | None = None,
    token: str | None = None,
    data_dir: Path | None = None,
    now: datetime | None = None,
    timezone: str = "Europe/London",
    runs_by_workflow: dict[str, list[dict[str, Any]]] | None = None,
    logs_by_run_id: dict[str, str] | None = None,
) -> list[Any]:
    """Daily-deduped meta lane findings + registry update."""
    from value_investor.ops_monitor import OpsFinding, _github_repo, _github_token

    now = now or datetime.now(UTC)
    data_dir = Path(data_dir or Path("docs/data"))
    local_date = local_date_for_timezone(now=now, timezone=timezone)
    store = load_meta_workflow_health(data_dir)

    if runs_by_workflow is None:
        repo = repo or _github_repo()
        token = token or _github_token()
        if not repo or not token:
            return [
                OpsFinding(
                    severity="warn",
                    category="workflows",
                    title="Meta workflow health skipped",
                    summary="GitHub API token or repo not configured.",
                )
            ]
        runs_by_workflow, logs_by_run_id = _fetch_meta_failure_runs(
            repo=repo,
            token=token,
            now=now,
        )

    matches = scan_meta_failures_from_runs(
        runs_by_workflow or {},
        logs_by_run_id=logs_by_run_id,
        now=now,
    )
  # Daily dedupe: at most one finding per signature per local_date unless new run_id
    deduped: list[MetaFailureMatch] = []
    sigs = store.get("signatures") or {}
    for row in matches:
        prior = sigs.get(row.signature) or {}
        if str(prior.get("last_local_date") or "") == local_date:
            continue
        deduped.append(row)

    new_store = build_meta_registry(matches, store=store, local_date=local_date, now=now)
    write_meta_workflow_health(new_store, data_dir=data_dir)
    return meta_findings_for_matches(deduped, local_date=local_date, store=store)


def _fetch_meta_failure_runs(
    *,
    repo: str,
    token: str,
    now: datetime,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, str]]:
    from value_investor.ops_monitor import github_api_get
    from value_investor.workflow_run_health import (
        _ApiBudget,
        fetch_workflow_run_list,
    )

    owner, name = repo.split("/", 1)
    budget = _ApiBudget(limit=12)
    logs: dict[str, str] = {}
    runs_by_workflow: dict[str, list[dict[str, Any]]] = {}
    log_budget = MAX_LOG_FETCHES_PER_PASS
    for workflow_file in _SPECS_BY_WORKFLOW:
        try:
            rows = fetch_workflow_run_list(
                workflow_file,
                repo=repo,
                token=token,
                budget=budget,
                api_get=github_api_get,
                per_page=8,
            )
        except RuntimeError:
            rows = []
        failures = [
            r
            for r in rows
            if str(r.get("conclusion") or "") in {"failure", "timed_out"}
        ]
        runs_by_workflow[workflow_file] = failures
        for run in failures[:2]:
            if log_budget <= 0:
                break
            run_id = run.get("id")
            if run_id is None:
                continue
            log_budget -= 1
            try:
                jobs = budget.get(
                    f"/repos/{owner}/{name}/actions/runs/{run_id}/jobs",
                    token=token,
                    api_get=github_api_get,
                )
            except RuntimeError:
                continue
            parts: list[str] = []
            for job in (jobs or {}).get("jobs") or []:
                for step in job.get("steps") or []:
                    name_s = str(step.get("name") or "")
                    conclusion = str(step.get("conclusion") or "")
                    if conclusion == "failure" and name_s:
                        parts.append(f"== {name_s} ==")
            logs[str(run_id)] = "\n".join(parts)[:8000]
    return runs_by_workflow, logs


def apply_meta_workflow_ladder(
    findings: list[Any],
    *,
    apply: bool,
    data_dir: Path | None = None,
    tasks_path: Path | None = None,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """T2 once per meta signature via fix-authority ladder helpers."""
    from value_investor.data_self_heal import build_signature, load_log
    from value_investor.workflow_fix_authority import apply_t2_workflow_heal

    now = now or datetime.now(UTC)
    data_dir = Path(data_dir or Path("docs/data"))
    tasks_path = Path(tasks_path or Path("docs/data/engineering_tasks.json"))
    log_path = data_dir / "self_heal_log.json"
    heal_log = load_log(log_path)
    store = load_meta_workflow_health(data_dir)
    sig_rows = store.get("signatures") or {}

    results: list[dict[str, Any]] = []
    meta_findings = [
        f
        for f in findings
        if str(getattr(f, "title", "") or "").startswith(META_FAILURE_PREFIX)
        and not getattr(f, "fixed", False)
    ]
    title_to_sig = {str(s["title"]): str(s["signature"]) for s in _META_SPECS}
    for finding in meta_findings:
        signature_key = title_to_sig.get(str(finding.title or ""), "")
        if not signature_key and "signature=" in str(finding.summary or ""):
            signature_key = str(finding.summary).split("signature=")[-1].strip().split()[0]
        spec = meta_spec_for_signature(signature_key)
        if spec is None:
            row = sig_rows.get(signature_key) or {}
            workflow_file = str(row.get("workflow_file") or "")
        else:
            workflow_file = str(spec["workflow_file"])
        row = sig_rows.get(signature_key) or {}
        run_id = row.get("latest_run_id")
        run_url = row.get("latest_run_url")
        log_text = str(row.get("log_excerpt") or finding.summary or "")

        if not apply:
            results.append(
                {
                    "action": "meta_fix_authority_dry_run",
                    "detail": f"would T2 {signature_key}",
                    "signature": signature_key,
                }
            )
            continue

        signature = build_signature(workflow_file, log_text)
        signature["signature"] = signature_key
        status, meta = apply_t2_workflow_heal(
            workflow_file=workflow_file,
            signature=signature,
            log_text=log_text,
            rca_class=RCA_META_CONFIG,
            run_id=run_id,
            run_url=str(run_url) if run_url else None,
            tasks_path=tasks_path,
            log_path=log_path,
            data_dir=data_dir,
            heal_log=heal_log,
            now=now,
            allowed_paths_override=list(spec["allowed_paths"]) if spec else None,
        )
        heal_log = load_log(log_path)
        if status == "applied":
            finding.fixed = True
            finding.action_taken = f"T2 task {meta.get('task_id')}"
            results.append(
                {
                    "action": "meta_fix_authority_t2_task",
                    "detail": finding.action_taken,
                    "signature": signature_key,
                }
            )
        elif status == "hub":
            finding.action_taken = meta.get("reason")
            results.append(
                {
                    "action": "meta_fix_authority_t2_hub",
                    "detail": meta.get("reason"),
                    "signature": signature_key,
                }
            )
        else:
            results.append(
                {
                    "action": "meta_fix_authority_t2_skipped",
                    "detail": meta.get("reason", status),
                    "signature": signature_key,
                }
            )
    return results


__all__ = [
    "META_FAILURE_PREFIX",
    "META_SCAN_HOURS",
    "STORE_FILENAME",
    "MetaFailureMatch",
    "apply_meta_workflow_ladder",
    "build_meta_registry",
    "check_meta_workflow_failures",
    "classify_meta_failure_log",
    "load_meta_workflow_health",
    "meta_spec_for_signature",
    "scan_meta_failures_from_runs",
    "write_meta_workflow_health",
]