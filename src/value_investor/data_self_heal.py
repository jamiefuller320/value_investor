"""Data-side self-heal loop.

Owner decision (2026-12-18): on the Data side, performance outranks per-fix
human approval. Failures and detectable warnings are repaired automatically.
The activity log is the review surface. Strategy and investment paths keep
their existing gates.

The loop classifies a failure signature, prefers a bounded playbook, and
otherwise dispatches the existing engineering agent (composer-2.5, then one
stronger model). It does not keep a second task queue.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from value_investor.engineering_tasks import (
    BLOCKED_PATHS,
    COMMITTED_TASKS_PATH,
    TERMINAL_TASK_STATUSES,
    EngineeringTask,
    _default_acceptance_criteria,
    _merge_task_rows,
    load_engineering_tasks,
)
from value_investor.storage import read_json, write_json

LOG_PATH = Path("docs/data/self_heal_log.json")
CONFIG_PATH = Path("docs/data/self_heal_config.json")
SCHEMA_VERSION = 1
SOURCE = "data_self_heal"
SELF_HEAL_WORKFLOW = "data-self-heal.yml"
COMPOSER_MODEL = "composer-2.5"
# Recorded default. plan_action dispatches resolve_escalation_model(), which
# is the strongest grok-* that both has a rate and is accepted by the
# engineering-agent workflow. A stale or unknown slug in config is not used.
ESCALATION_MODEL = "grok-4.7"
_ENGINEERING_AGENT_WORKFLOW = (
    Path(__file__).resolve().parents[2] / ".github" / "workflows" / "engineering-agent.yml"
)


def _grok_rank(model_id: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", model_id))


def dispatch_accepted_models() -> frozenset[str]:
    """Models the engineering-agent resolver and its workflow case both accept.

    The workflow exits 1 on any other slug. Escalation must stay inside this set.
    """
    from value_investor.engineering_agent import ALLOWED_ENGINEERING_MODELS

    accepted = set(ALLOWED_ENGINEERING_MODELS)
    path = _ENGINEERING_AGENT_WORKFLOW
    if path.is_file():
        text = path.read_text(encoding="utf-8")
        arms = re.findall(r"^\s+((?:[A-Za-z0-9._-]+\|)+[A-Za-z0-9._-]+)\)\s*$", text, re.M)
        if arms:
            accepted &= set(arms[0].split("|"))
    return frozenset(accepted)


def resolve_escalation_model(configured: str | None = None) -> str:
    """Strongest grok-* the dispatch path accepts.

    ``configured`` is used only when it is that strongest accepted slug.
    A weaker pin or an unknown id is ignored, so a stale config cannot
    dispatch a slug the workflow would reject.
    """
    from value_investor.agent_model_policy import MODEL_API_RATES

    accepted = dispatch_accepted_models()
    ranked = sorted(
        (
            model_id
            for model_id in MODEL_API_RATES
            if str(model_id).startswith("grok-") and model_id in accepted
        ),
        key=_grok_rank,
    )
    if not ranked:
        return COMPOSER_MODEL
    strongest = ranked[-1]
    requested = (configured or "").strip()
    if requested == strongest and requested in accepted:
        return requested
    return strongest


OPEN_STATUSES = frozenset({"open", "dispatched", "playbook", "awaiting_verify"})
FAILURE_CONCLUSIONS = frozenset({"failure", "timed_out"})
DATA_FINDING_CATEGORIES = frozenset({"ingest", "artifacts"})

# Paths other workers own in this change window. The loop may rerun a job that
# failed on them. It does not dispatch an edit of the file.
CONTENDED_PATHS = frozenset(
    {
        "scripts/gha_commit_artifacts.sh",
        "scripts/push_library_ingest_artifacts.sh",
        "scripts/push_ingest_loop_artifacts.sh",
        ".github/workflows/universe-filing-archive-pack.yml",
    }
)

SELF_HEAL_PATHS = frozenset(
    {
        "src/value_investor/data_self_heal.py",
        "src/value_investor/data_self_heal_cli.py",
        ".github/workflows/data-self-heal.yml",
        "docs/data/self_heal_log.json",
        "docs/data/self_heal_config.json",
        "tests/test_data_self_heal.py",
        "src/value_investor/finding_families.py",
        "tests/test_finding_families.py",
    }
)

# Lane is the registry. A workflow file is in exactly one set. data-self-heal.yml
# is meta so the loop cannot trigger itself.
DATA_WORKFLOW_FILES = frozenset(
    {
        "data-backup.yml",
        "eodhd-coverage-check.yml",
        "euro-ingest-loop.yml",
        "import-ingest-crons.yml",
        "ingest-loop.yml",
        "library-epoch0-weekday.yml",
        "library-cold-dual-write.yml",
        "library-grow.yml",
        "library-ingest-maintenance.yml",
        "library-ingest-sprint-2.yml",
        "library-ingest-sprint.yml",
        "library-model-review.yml",
        "memo-backfill.yml",
        "memo-model-comparison.yml",
        "t212-catalogue-refresh.yml",
        "universe-filing-archive-pack.yml",
    }
)

META_WORKFLOW_FILES = frozenset(
    {
        "automation-orchestrator.yml",
        "ci-data-invariants.yml",
        "ci-fix-responder.yml",
        "ci-main-nightly.yml",
        "ci-pr-autofix.yml",
        "ci.yml",
        "daily-discuss.yml",
        "daily-focus-ack.yml",
        "dashboard-bridge.yml",
        "data-self-heal.yml",
        "email-report-schedule.yml",
        "email-report.yml",
        "engineering-agent.yml",
        "engineering-auto-merge.yml",
        "engineering-conflict-resolve.yml",
        "engineering-hunter-fix.yml",
        "engineering-hunter-verify.yml",
        "engineering-queue.yml",
        "gha-secret-hygiene.yml",
        "horizon-scan.yml",
        "human-task-ack.yml",
        "library-ladder-responder.yml",
        "ops-monitor.yml",
        "overnight-auto-review.yml",
        "pages.yml",
        "progress-report.yml",
        "project-traffic.yml",
        "red-pr-triage.yml",
        "serial-workflow-coalesce-dispatch.yml",
        "workflow-failure-responder.yml",
    }
)

STRATEGY_WORKFLOW_FILES = frozenset(
    {
        "analysis-review.yml",
        "entry-blind-review-ack.yml",
        "entry-revisit-review-ack.yml",
        "learning-director-review.yml",
        "lifecycle-experiment-ack.yml",
        "lifecycle-experiment-start.yml",
        "paper-auto.yml",
        "paper-learning-review.yml",
        "post-sale-review-ack.yml",
        "strategy-book-demo-near-close.yml",
        "strategy-book-forward.yml",
        "strategy-book-uk-replay.yml",
    }
)

# Draft scope per data workflow. Contended files stay off the list.
WORKFLOW_ALLOWED_PATHS: dict[str, list[str]] = {
    "ingest-loop.yml": [
        ".github/workflows/ingest-loop.yml",
        "src/value_investor/ingest_loop.py",
        "src/value_investor/research/ingest_improvement.py",
        "tests/test_ingest_loop.py",
    ],
    "euro-ingest-loop.yml": [
        ".github/workflows/euro-ingest-loop.yml",
        "src/value_investor/library_ingest_loop.py",
        "tests/test_library_ingest_loop.py",
    ],
    "library-ingest-sprint.yml": [
        ".github/workflows/library-ingest-sprint.yml",
        "src/value_investor/library_ingest_loop.py",
        "tests/test_library_ingest_sprint.py",
    ],
    "library-ingest-sprint-2.yml": [
        ".github/workflows/library-ingest-sprint-2.yml",
        "src/value_investor/library_ingest_loop.py",
        "tests/test_library_ingest_sprint.py",
    ],
    "library-ingest-maintenance.yml": [
        ".github/workflows/library-ingest-maintenance.yml",
        "src/value_investor/library_ingest_loop.py",
        "tests/test_library_ingest_maintenance.py",
    ],
    "library-cold-dual-write.yml": [
        ".github/workflows/library-cold-dual-write.yml",
        "src/value_investor/library_cold_dual_write.py",
        "src/value_investor/library_cold_dual_write_git.py",
        "src/value_investor/library_remote_manifest_cli.py",
        "tests/test_library_cold_dual_write.py",
        "tests/test_library_remote_manifest_ops.py",
    ],
    "library-grow.yml": [
        ".github/workflows/library-grow.yml",
        "src/value_investor/library_ladder.py",
        "tests/test_library_ladder_responder.py",
    ],
    "library-epoch0-weekday.yml": [
        ".github/workflows/library-epoch0-weekday.yml",
        "src/value_investor/epoch0_weekday_cron.py",
        "tests/test_epoch0_weekday_cron.py",
    ],
    "library-model-review.yml": [
        ".github/workflows/library-model-review.yml",
        "src/value_investor/agent_model_policy.py",
        "tests/test_agent_model_policy.py",
    ],
    "data-backup.yml": [
        ".github/workflows/data-backup.yml",
        "src/value_investor/data_backup.py",
        "src/value_investor/data_backup_cli.py",
        "tests/test_data_backup.py",
    ],
    "eodhd-coverage-check.yml": [
        ".github/workflows/eodhd-coverage-check.yml",
        "src/value_investor/eodhd_coverage_check.py",
        "tests/test_eodhd_coverage_check.py",
    ],
    "t212-catalogue-refresh.yml": [
        ".github/workflows/t212-catalogue-refresh.yml",
        "src/value_investor/catalogue_explorer.py",
        "tests/test_catalogue_explorer.py",
    ],
    "universe-filing-archive-pack.yml": [
        "src/value_investor/universe_filing_archive_pack_run.py",
        "src/value_investor/universe_filing_archive_pack_order.py",
        "tests/test_universe_filing_archive_pack.py",
    ],
    "memo-backfill.yml": [
        ".github/workflows/memo-backfill.yml",
        "src/value_investor/research/memo_backfill.py",
        "tests/test_memo_backfill.py",
    ],
    "memo-model-comparison.yml": [
        ".github/workflows/memo-model-comparison.yml",
        "src/value_investor/memo_model_comparison.py",
        "tests/test_memo_model_comparison.py",
    ],
    "import-ingest-crons.yml": [
        ".github/workflows/import-ingest-crons.yml",
        "scripts/import_cron_jobs.py",
        "tests/test_import_cron_jobs.py",
    ],
}

_DATA_NAME_TOKENS = (
    "ingest",
    "library",
    "catalogue",
    "catalog",
    "filing",
    "eodhd",
    "data_backup",
    "data_library",
    "memo_backfill",
    "memo_model",
    "t212",
    "universe_filing",
    "companies_house",
    "gap_fill",
    "import_cron",
    "epoch0",
    "overlay",
)

_STRATEGY_MARKERS = (
    "strategy_book",
    "strategy-book",
    "paper_auto",
    "paper-auto",
    "paper_fund",
    "decision_review",
    "llm_agree_veto",
    "simulator.py",
    "/scoring/",
    "value_investor/scoring/",
    "value_investor/models/",
)

_EXACT_DATA_FILES = frozenset(
    {
        "src/value_investor/fetch.py",
        "src/value_investor/providers.py",
    }
)

DEFAULT_CONFIG: dict[str, Any] = {
    "schema_version": SCHEMA_VERSION,
    "max_dispatches_per_day": 12,
    "max_family_dispatches_per_sweep": 3,
    "workflow_dispatch_reserve": 4,
    "max_merges_per_day": 6,
    "max_playbook_actions_per_signature_per_day": 2,
    "max_failed_fix_attempts": 2,
    "composer_model": COMPOSER_MODEL,
    "escalation_model": ESCALATION_MODEL,
    "self_heal_recursion_cap": 1,
    "finding_persistence_days": 3,
    "scheduled_owner_sessions": 2,
    "chart_refill_budget": 8,
    "cron_cooloff_hours": 6,
}

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_NOISE_RE = re.compile(
    r"\d{4}-\d{2}-\d{2}[t ]\d{2}:\d{2}:\d{2}(?:\.\d+)?z?"
    r"|https?://\S+"
    r"|/home/runner/\S+"
    r"|\b[0-9a-f]{7,40}\b"
    r"|\b\d+\b",
    re.IGNORECASE,
)
_GROUP_RE = re.compile(r"##\[group\]Run (.+)")
_ERROR_RE = re.compile(r"##\[error\]\s*(.*)")
_LOCK_RE = re.compile(
    r"index\.lock|unable to create .*\.lock|another git process",
    re.IGNORECASE,
)
_PUSH_RACE_RE = re.compile(
    r"fetch first|cannot lock ref|non-fast-forward|failed to push",
    re.IGNORECASE,
)
_TRANSIENT_RE = re.compile(
    r"connection reset|connection timed out|temporary failure in name resolution|"
    r"curl: \(28\)|curlerror|http(?:error)?\s*50[234]|502 bad gateway|"
    r"503 service|504 gateway|the (?:job|run) was not acquired by runner|"
    r"startup_failure|higher priority waiting request|"
    r"unable to access|failed to connect to github\.com|could not connect to server",
    re.IGNORECASE,
)
_COOLOFF_RE = re.compile(
    r"cron-job\.org rate limit|cool off hours|do not re-run this workflow|"
    r"http(?:\s*error)?\s*429|\b429\b",
    re.IGNORECASE,
)
_STEP_TIMEOUT_RE = re.compile(
    r"has timed out after|the job has exceeded the maximum|job .+ timed out|"
    r"ftse-ingest-loop hit outer wall-clock timeout|workflow timed out",
    re.IGNORECASE,
)


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _iso(when: datetime) -> str:
    return when.astimezone(UTC).isoformat()


def workflow_lane(filename: str) -> str:
    """Return data, strategy, meta, or unclassified."""
    name = str(filename or "").strip()
    if name in DATA_WORKFLOW_FILES:
        return "data"
    if name in STRATEGY_WORKFLOW_FILES:
        return "strategy"
    if name in META_WORKFLOW_FILES or name == SELF_HEAL_WORKFLOW:
        return "meta"
    return "unclassified"


def workflow_display_name(text: str) -> str:
    """First top-level ``name:`` in a workflow file."""
    for line in text.splitlines():
        if line.startswith("name:"):
            return line.split(":", 1)[1].strip().strip('"').strip("'")
        if line.startswith("on:"):
            break
    return ""


def load_workflow_registry(workflow_dir: Path | None = None) -> dict[str, dict[str, str]]:
    """Map workflow filename → lane and display name. Source of the trigger list."""
    root = Path(workflow_dir or ".github/workflows")
    registry: dict[str, dict[str, str]] = {}
    if not root.is_dir():
        return registry
    for path in sorted(root.glob("*.yml")):
        display = workflow_display_name(path.read_text(encoding="utf-8", errors="replace"))
        registry[path.name] = {"lane": workflow_lane(path.name), "name": display}
    return registry


def data_workflow_display_names(workflow_dir: Path | None = None) -> list[str]:
    registry = load_workflow_registry(workflow_dir)
    names = [
        row["name"]
        for filename, row in registry.items()
        if row["lane"] == "data" and row["name"] and filename != SELF_HEAL_WORKFLOW
    ]
    return sorted(names)


def unclassified_workflow_files(workflow_dir: Path | None = None) -> list[str]:
    registry = load_workflow_registry(workflow_dir)
    return sorted(name for name, row in registry.items() if row["lane"] == "unclassified")


def file_for_display_name(display_name: str, workflow_dir: Path | None = None) -> str:
    wanted = str(display_name or "").strip()
    if not wanted:
        return ""
    for filename, row in load_workflow_registry(workflow_dir).items():
        if row["name"] == wanted:
            return filename
    return ""


def load_config(path: Path = CONFIG_PATH) -> dict[str, Any]:
    config = dict(DEFAULT_CONFIG)
    path = Path(path)
    if not path.is_file():
        return config
    try:
        payload = read_json(path)
    except (OSError, ValueError, TypeError):
        return config
    if isinstance(payload, dict):
        config.update(payload)
    return config


def _empty_log(now: datetime | None = None) -> dict[str, Any]:
    stamp = _iso(now or _utcnow())
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": stamp,
        "updated_at": stamp,
        "entries": [],
        "summary": summarize_log([]),
    }


def load_log(path: Path = LOG_PATH) -> dict[str, Any]:
    path = Path(path)
    if not path.is_file():
        return _empty_log()
    try:
        payload = read_json(path)
    except (OSError, ValueError, TypeError):
        return _empty_log()
    if not isinstance(payload, dict):
        return _empty_log()
    payload.setdefault("entries", [])
    return payload


def global_cap_snapshot(
    log: dict[str, Any],
    config: dict[str, Any] | None = None,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Today's global dispatch and merge usage against the configured caps."""
    now = now or _utcnow()
    settings = config if config is not None else load_config()
    dispatch_cap = int(settings.get("max_dispatches_per_day") or 12)
    merge_cap = int(settings.get("max_merges_per_day") or 6)
    sent = dispatches_today(log, now=now)
    merged = merges_today(log, now=now)
    return {
        "scope": "global",
        "max_dispatches_per_day": dispatch_cap,
        "max_family_dispatches_per_sweep": int(
            settings.get("max_family_dispatches_per_sweep") or 3
        ),
        "workflow_dispatch_reserve": int(settings.get("workflow_dispatch_reserve") or 4),
        "family_dispatches_today": family_dispatches_today(log, now=now),
        "max_merges_per_day": merge_cap,
        "max_playbook_actions_per_signature_per_day": int(
            settings.get("max_playbook_actions_per_signature_per_day") or 2
        ),
        "dispatches_today": sent,
        "merges_today": merged,
        "dispatch_cap_reached": sent >= dispatch_cap,
        "merge_cap_reached": merged >= merge_cap,
    }


def save_log(
    payload: dict[str, Any],
    path: Path = LOG_PATH,
    *,
    now: datetime | None = None,
    config: dict[str, Any] | None = None,
) -> None:
    stamp = _iso(now or _utcnow())
    entries = list(payload.get("entries") or [])
    summary = summarize_log(entries)
    summary["caps"] = global_cap_snapshot({"entries": entries}, config, now=now or _utcnow())
    payload = {
        **payload,
        "schema_version": SCHEMA_VERSION,
        "generated_at": stamp,
        "updated_at": stamp,
        "entries": entries[-400:],
        "summary": summary,
    }
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, payload, compact=False)


def normalize_error_line(text: str) -> str:
    cleaned = _ANSI_RE.sub(" ", text or "")
    cleaned = _NOISE_RE.sub(" ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip().lower()
    return cleaned[:180]


def extract_step_and_error(log_text: str) -> tuple[str, str]:
    """Return (step name, raw error line) from a GitHub Actions log.

    A specific fault (push race, lock, network, step timeout) wins over the
    generic ``Process completed with exit code`` line Actions always appends.
    """
    step = ""
    specific = ""
    generic = ""
    fallback = ""
    for raw in (log_text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        group = _GROUP_RE.search(line)
        if group:
            step = group.group(1).strip()
        if (
            _PUSH_RACE_RE.search(line)
            or _LOCK_RE.search(line)
            or _TRANSIENT_RE.search(line)
            or _STEP_TIMEOUT_RE.search(line)
        ):
            specific = line
        err = _ERROR_RE.search(line)
        if err and not generic:
            generic = err.group(1).strip() or line
        elif re.search(r"traceback|error:|exception", line, re.IGNORECASE):
            fallback = line
    if not step:
        step = "unknown"
    return step, specific or generic or fallback


def signature_id(workflow_file: str, step: str, normalized: str) -> str:
    raw = f"{workflow_file}|{step}|{normalized}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def build_signature(
    workflow_file: str,
    log_text: str,
    *,
    step: str | None = None,
    conclusion: str = "failure",
) -> dict[str, str]:
    found_step, error_line = extract_step_and_error(log_text)
    step_name = (step or found_step or "unknown").strip() or "unknown"
    if not error_line and conclusion == "timed_out":
        error_line = "workflow timed out"
    if not error_line:
        error_line = (log_text or "").strip().splitlines()[-1:] or ["empty log"]
        error_line = error_line[0]
    normalized = normalize_error_line(error_line)
    return {
        "workflow_file": workflow_file,
        "step": step_name,
        "error_line": error_line[:300],
        "normalized_error": normalized,
        "signature": signature_id(workflow_file, step_name, normalized),
    }


def _norm_path(path: str) -> str:
    """Normalize a repo path. ``lstrip("./")`` would eat the dot in ``.github``."""
    text = str(path or "").replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    return text.lstrip("/")


def path_is_contended(path: str) -> bool:
    return _norm_path(path) in CONTENDED_PATHS


def path_is_self_heal(path: str) -> bool:
    return _norm_path(path) in SELF_HEAL_PATHS


def path_is_strategy(path: str) -> bool:
    norm = _norm_path(path).lower()
    return any(marker in norm for marker in _STRATEGY_MARKERS)


def path_is_data_lane(path: str) -> bool:
    """True when an auto-merge may touch this path."""
    norm = _norm_path(path)
    if not norm or path_is_contended(norm) or path_is_self_heal(norm) or path_is_strategy(norm):
        return False
    if norm.startswith(".github/workflows/"):
        return norm.split("/")[-1] in DATA_WORKFLOW_FILES
    if norm in _EXACT_DATA_FILES:
        return True
    if norm.startswith(("src/value_investor/", "tests/", "scripts/")):
        base = norm.rsplit("/", 1)[-1].lower()
        return any(token in base for token in _DATA_NAME_TOKENS)
    return False


def paths_merge_class(paths: list[str]) -> str:
    """auto when every path is data-lane, otherwise supervised."""
    if not paths:
        return "supervised"
    if all(path_is_data_lane(path) for path in paths):
        return "data_self_heal"
    return "supervised"


def data_self_heal_merge_allowed(
    changed_files: list[str],
    *,
    log_path: Path = LOG_PATH,
    config_path: Path = CONFIG_PATH,
    now: datetime | None = None,
) -> tuple[bool, str]:
    """Second gate used by engineering auto-merge after CI is green."""
    files = [_norm_path(path) for path in changed_files if _norm_path(path)]
    if not files:
        return False, "data self-heal diff is empty"
    if any(path_is_strategy(path) for path in files):
        return False, "diff touches a strategy or investment path"
    if any(path_is_contended(path) for path in files):
        return False, "diff touches a contended path held by another worker"
    if any(path_is_self_heal(path) for path in files):
        return False, "diff touches the self-heal loop"
    if not all(path_is_data_lane(path) for path in files):
        return False, "diff leaves the data-lane allowlist"
    merge_cap = int(load_config(config_path).get("max_merges_per_day") or 6)
    if merges_today(load_log(log_path), now=now) >= merge_cap:
        return False, f"global daily merge cap ({merge_cap})"
    return True, "diff stays inside the data-lane allowlist"


def _entries(log: dict[str, Any]) -> list[dict[str, Any]]:
    rows = log.get("entries") or []
    return [row for row in rows if isinstance(row, dict)]


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def _same_day(stamp: str | None, now: datetime) -> bool:
    parsed = _parse_time(stamp)
    if parsed is None:
        return False
    return parsed.astimezone(UTC).date() == now.astimezone(UTC).date()


def entries_for_signature(log: dict[str, Any], signature: str) -> list[dict[str, Any]]:
    return [row for row in _entries(log) if str(row.get("signature") or "") == signature]


def open_entry_for_signature(log: dict[str, Any], signature: str) -> dict[str, Any] | None:
    for row in reversed(entries_for_signature(log, signature)):
        if str(row.get("status") or "") in OPEN_STATUSES:
            return row
    return None


def failed_fix_attempts(log: dict[str, Any], signature: str) -> int:
    count = 0
    for row in entries_for_signature(log, signature):
        if row.get("counts_as_failed_attempt"):
            count += 1
        elif str(row.get("verify_result") or "") == "fail":
            count += 1
        elif str(row.get("status") or "") in {"reverted", "verify_failed"}:
            count += 1
    return count


def composer_failures(log: dict[str, Any], signature: str, composer: str) -> int:
    count = 0
    for row in entries_for_signature(log, signature):
        if str(row.get("model") or "") != composer:
            continue
        if row.get("counts_as_failed_attempt") or str(row.get("verify_result") or "") == "fail":
            count += 1
        elif str(row.get("status") or "") in {"reverted", "verify_failed"}:
            count += 1
    return count


def playbook_actions_today(
    log: dict[str, Any], signature: str, *, now: datetime | None = None
) -> int:
    now = now or _utcnow()
    return sum(
        1
        for row in entries_for_signature(log, signature)
        if str(row.get("action") or "") == "playbook" and _same_day(str(row.get("at") or ""), now)
    )


def dispatches_today(log: dict[str, Any], *, now: datetime | None = None) -> int:
    now = now or _utcnow()
    count = 0
    for row in _entries(log):
        if str(row.get("action") or "") != "dispatch":
            continue
        if not _same_day(str(row.get("at") or ""), now):
            continue
        # A dispatch that never persisted or whose engineering run failed
        # does not burn the daily cap.
        if str(row.get("status") or "") in {"dispatch_failed", "cancelled"}:
            continue
        count += 1
    return count


def family_dispatches_today(log: dict[str, Any], *, now: datetime | None = None) -> int:
    now = now or _utcnow()
    count = 0
    for row in _entries(log):
        if str(row.get("kind") or "") != "finding":
            continue
        if str(row.get("action") or "") != "dispatch":
            continue
        if not _same_day(str(row.get("at") or ""), now):
            continue
        if str(row.get("status") or "") in {"dispatch_failed", "cancelled"}:
            continue
        count += 1
    return count


def merges_today(log: dict[str, Any], *, now: datetime | None = None) -> int:
    now = now or _utcnow()
    return sum(
        1
        for row in _entries(log)
        if row.get("merged") and _same_day(str(row.get("merged_at") or row.get("at") or ""), now)
    )


def choose_playbook(
    signature: dict[str, str], *, kind: str = "failure", log_text: str = ""
) -> str | None:
    """Return a playbook id when a deterministic action is safe."""
    if kind == "missed_slot":
        return "redispatch_missed_slot"
    text = (
        f"{signature.get('error_line') or ''} {signature.get('normalized_error') or ''} {log_text}"
    )
    if _LOCK_RE.search(text):
        return "clear_stale_lock"
    if _COOLOFF_RE.search(text):
        return "wait_cooloff"
    if _PUSH_RACE_RE.search(text) or _TRANSIENT_RE.search(text):
        return "rerun_transient"
    return None


def _allowed_paths_for(workflow_file: str) -> list[str]:
    mapped = list(WORKFLOW_ALLOWED_PATHS.get(workflow_file) or [])
    if mapped:
        return mapped
    if workflow_file in DATA_WORKFLOW_FILES:
        return [f".github/workflows/{workflow_file}"]
    return []


def _next_task_seq(existing_rows: list[dict[str, Any]], run_stamp: str) -> int:
    prefix = f"eng-{run_stamp}-"
    used = [
        int(str(row.get("id") or "").removeprefix(prefix))
        for row in existing_rows
        if str(row.get("id") or "").startswith(prefix)
        and str(row.get("id") or "").removeprefix(prefix).isdigit()
    ]
    return max(used, default=0) + 1


def _git_json(ref_path: str) -> dict[str, Any] | None:
    try:
        completed = subprocess.run(
            ["git", "show", ref_path],
            check=False,
            capture_output=True,
            text=True,
            timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0 or not completed.stdout.strip():
        return None
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None


def known_task_id_rows(
    tasks_path: Path,
    *,
    log_path: Path | None = None,
    include_origin_main: bool = True,
) -> list[dict[str, Any]]:
    """Union of local tasks, origin/main tasks, and task ids already in the log."""
    rows: list[dict[str, Any]] = [
        row
        for row in (load_engineering_tasks(tasks_path).get("tasks") or [])
        if isinstance(row, dict)
    ]
    if include_origin_main:
        remote = _git_json("origin/main:docs/data/engineering_tasks.json")
        if remote:
            rows.extend(row for row in (remote.get("tasks") or []) if isinstance(row, dict))
        remote_log = _git_json("origin/main:docs/data/self_heal_log.json")
        if remote_log:
            for entry in remote_log.get("entries") or []:
                if isinstance(entry, dict) and entry.get("task_id"):
                    rows.append({"id": str(entry.get("task_id"))})
    if log_path is not None:
        for entry in _entries(load_log(log_path)):
            if entry.get("task_id"):
                rows.append({"id": str(entry.get("task_id"))})
    return rows


def allocate_task_id(
    tasks_path: Path,
    *,
    now: datetime,
    log_path: Path | None = None,
    include_origin_main: bool = True,
) -> str:
    stamp = now.strftime("%Y%m%d")
    rows = known_task_id_rows(
        tasks_path, log_path=log_path, include_origin_main=include_origin_main
    )
    return f"eng-{stamp}-{_next_task_seq(rows, stamp):02d}"


def task_ids_on_origin_main() -> set[str] | None:
    """Task ids currently on origin/main. None when git cannot read the file."""
    remote = _git_json("origin/main:docs/data/engineering_tasks.json")
    if remote is None:
        return None
    return {
        str(row.get("id") or "")
        for row in (remote.get("tasks") or [])
        if isinstance(row, dict) and row.get("id")
    }


def _open_task_for_signature(tasks_path: Path, signature: str, workflow_file: str) -> str | None:
    payload = load_engineering_tasks(tasks_path)
    for row in payload.get("tasks") or []:
        if str(row.get("status") or "open") in TERMINAL_TASK_STATUSES:
            continue
        evidence = row.get("evidence") or {}
        if str(evidence.get("signature") or "") == signature:
            return str(row.get("id") or "")
        if (
            str(row.get("source") or "") in {SOURCE, "workflow_failure"}
            and str(evidence.get("workflow") or "") == workflow_file
            and str(evidence.get("signature") or "") in {"", signature}
            and str(row.get("status") or "") == "open"
            and not evidence.get("signature")
        ):
            # An older supervised draft for this file has no signature. One open
            # draft is enough until it closes. A signed open task does not block
            # a different signature.
            return str(row.get("id") or "")
    return None


def draft_data_task(
    *,
    workflow_file: str,
    signature: dict[str, str],
    model: str,
    run_id: str | None,
    run_url: str | None,
    tasks_path: Path,
    merge_class: str,
    now: datetime | None = None,
    log_path: Path | None = None,
) -> str | None:
    """Queue one engineering task on the existing queue. Returns the task id."""
    existing_open = _open_task_for_signature(tasks_path, signature["signature"], workflow_file)
    if existing_open:
        return None
    allowed = _allowed_paths_for(workflow_file)
    auto_merge = merge_class == "data_self_heal" and paths_merge_class(allowed) == "data_self_heal"
    if not auto_merge:
        merge_class = "supervised"
    now = now or _utcnow()
    payload = load_engineering_tasks(tasks_path)
    rows = list(payload.get("tasks") or [])
    task_id = allocate_task_id(tasks_path, now=now, log_path=log_path)
    title = f"Data self-heal {signature['signature']}: {workflow_file}"[:160]
    summary = (
        f"Data workflow {workflow_file} failed step {signature['step']}. "
        f"Error: {signature['normalized_error'][:220]}"
    )
    if run_url:
        summary = f"{summary} Run: {run_url}"
    area = "ingest" if "ingest" in workflow_file or "library" in workflow_file else "ops"
    task = EngineeringTask(
        id=task_id,
        area=area,
        title=title,
        summary=summary[:500],
        priority="high",
        priority_score=91.0,
        source=SOURCE,
        evidence={
            "workflow": workflow_file,
            "signature": signature["signature"],
            "step": signature["step"],
            "normalized_error": signature["normalized_error"],
            "run_id": run_id,
            "run_url": run_url,
            "model": model if model in dispatch_accepted_models() else COMPOSER_MODEL,
            "merge_class": "data_self_heal" if auto_merge else "supervised",
        },
        acceptance_criteria=_default_acceptance_criteria(area, allowed),
        allowed_paths=allowed,
        blocked_paths=list(BLOCKED_PATHS),
        auto_merge=auto_merge,
    )
    merged = _merge_task_rows(rows, [task])
    tasks_path = Path(tasks_path)
    tasks_path.parent.mkdir(parents=True, exist_ok=True)
    write_json(
        tasks_path,
        {
            **payload,
            "compiled_at": _iso(now),
            "generated_at": _iso(now),
            "task_count": len(merged),
            "tasks": merged,
            "data_self_heal_compiled": True,
        },
        compact=False,
    )
    return task_id


def _ladder_should_own(
    log_text: str,
    *,
    ladder_json_path: Path | None,
    ladder_log_path: Path | None,
    workflow_path: Path | None,
) -> bool:
    """True when the library ladder responder will rerun or draft this failure."""
    from value_investor.library_ladder_responder import (
        classify_library_ladder_failure,
        evaluate_library_ladder_response,
    )

    kwargs: dict[str, Any] = {}
    if ladder_json_path is not None:
        kwargs["ladder_json_path"] = ladder_json_path
    if workflow_path is not None:
        kwargs["workflow_path"] = workflow_path
    classification = classify_library_ladder_failure(log_text, **kwargs)
    eval_kwargs: dict[str, Any] = {}
    if ladder_log_path is not None:
        eval_kwargs["log_path"] = ladder_log_path
    decision = evaluate_library_ladder_response(classification, **eval_kwargs)
    return bool(decision.should_rerun or decision.should_draft_task)


def plan_action(
    *,
    log: dict[str, Any],
    signature: dict[str, str],
    kind: str,
    config: dict[str, Any],
    tasks_path: Path,
    now: datetime | None = None,
    log_text: str = "",
    ladder_json_path: Path | None = None,
    ladder_log_path: Path | None = None,
    ladder_workflow_path: Path | None = None,
) -> dict[str, Any]:
    """Decide the next action for one signature. Does not write."""
    now = now or _utcnow()
    workflow_file = signature["workflow_file"]
    sig = signature["signature"]
    lane = workflow_lane(workflow_file)
    composer = str(config.get("composer_model") or COMPOSER_MODEL)
    if composer not in dispatch_accepted_models():
        composer = COMPOSER_MODEL
    stronger = resolve_escalation_model(str(config.get("escalation_model") or ""))
    max_fails = int(config.get("max_failed_fix_attempts") or 2)
    recursion_cap = int(config.get("self_heal_recursion_cap") or 1)
    playbook_cap = int(config.get("max_playbook_actions_per_signature_per_day") or 2)
    dispatch_cap = int(config.get("max_dispatches_per_day") or 12)
    merge_cap = int(config.get("max_merges_per_day") or 6)

    if lane == "strategy":
        return {
            "action": "supervised_draft",
            "reason": "strategy workflow keeps the existing supervised draft",
            "model": "",
            "playbook": "",
            "merge_class": "supervised",
        }
    if workflow_file == SELF_HEAL_WORKFLOW:
        fails_self = failed_fix_attempts(log, sig)
        reason = (
            "self-heal recursion cap"
            if fails_self >= recursion_cap
            else "the loop does not dispatch a fix of itself"
        )
        return {
            "action": "escalate_hub",
            "reason": reason,
            "model": "",
            "playbook": "",
            "merge_class": "supervised",
        }
    if lane != "data":
        return {
            "action": "ignore",
            "reason": f"workflow {workflow_file} is not on the data registry",
            "model": "",
            "playbook": "",
            "merge_class": "",
        }
    if open_entry_for_signature(log, sig):
        return {
            "action": "deduped",
            "reason": "open fix already recorded for this signature",
            "model": "",
            "playbook": "",
            "merge_class": "",
        }
    latest = None
    for row in reversed(entries_for_signature(log, sig)):
        latest = row
        break
    if (
        latest is not None
        and str(latest.get("status") or "") == "dispatch_failed"
        and not str(signature.get("run_id") or "")
    ):
        return {
            "action": "deduped",
            "reason": "failed engineering dispatch is not retried from a finding sweep",
            "model": "",
            "playbook": "",
            "merge_class": "",
        }
    existing = _open_task_for_signature(tasks_path, sig, workflow_file)
    if existing:
        return {
            "action": "deduped",
            "reason": f"open engineering task {existing}",
            "model": "",
            "playbook": "",
            "merge_class": "",
            "task_id": existing,
        }

    fails = failed_fix_attempts(log, sig)
    if fails >= max_fails:
        return {
            "action": "escalate_hub",
            "reason": f"{fails} failed fix attempts",
            "model": "",
            "playbook": "",
            "merge_class": "supervised",
        }

    if workflow_file == "library-grow.yml" and kind != "missed_slot":
        try:
            owned = _ladder_should_own(
                log_text,
                ladder_json_path=ladder_json_path,
                ladder_log_path=ladder_log_path,
                workflow_path=ladder_workflow_path,
            )
        except (OSError, ValueError, TypeError):
            owned = False
        if owned:
            return {
                "action": "delegated",
                "reason": "library ladder responder owns this failure",
                "model": "",
                "playbook": "",
                "merge_class": "",
            }

    playbook = choose_playbook(signature, kind=kind, log_text=log_text)
    if playbook and playbook_actions_today(log, sig, now=now) < playbook_cap:
        if playbook == "rerun_transient" and _PUSH_RACE_RE.search(
            signature.get("error_line") or ""
        ):
            # Push races are repaired by rerun. The contended push scripts are
            # not an engineering target from this loop.
            return {
                "action": "playbook",
                "playbook": playbook,
                "reason": "bounded rerun for a main push race",
                "model": "",
                "merge_class": "",
            }
        if playbook == "wait_cooloff":
            hours = int(config.get("cron_cooloff_hours") or 6)
            return {
                "action": "playbook",
                "playbook": playbook,
                "reason": f"cron-job.org cool-off; retry once after {hours} hours",
                "model": "",
                "merge_class": "",
                "cooloff_hours": hours,
            }
        if playbook != "rerun_transient" or not _STEP_TIMEOUT_RE.search(
            signature.get("error_line") or ""
        ):
            return {
                "action": "playbook",
                "playbook": playbook,
                "reason": f"playbook {playbook}",
                "model": "",
                "merge_class": "",
            }

    if (
        playbook in {"rerun_transient", "clear_stale_lock"}
        and _PUSH_RACE_RE.search(signature.get("error_line") or "")
        and playbook_actions_today(log, sig, now=now) >= playbook_cap
    ):
        return {
            "action": "escalate_hub",
            "reason": "push-race reruns exhausted; contended scripts are not edited here",
            "model": "",
            "playbook": playbook,
            "merge_class": "supervised",
        }

    sent = dispatches_today(log, now=now)
    if sent >= dispatch_cap:
        return {
            "action": "cap_reached",
            "reason": f"global daily dispatch cap ({dispatch_cap})",
            "model": "",
            "playbook": "",
            "merge_class": "",
            "caps": {
                "scope": "global",
                "max_dispatches_per_day": dispatch_cap,
                "max_merges_per_day": merge_cap,
                "dispatches_today": sent,
                "merges_today": merges_today(log, now=now),
            },
        }

    model = composer
    if composer_failures(log, sig, composer) >= 1:
        model = stronger
    allowed = _allowed_paths_for(workflow_file)
    merge_class = paths_merge_class(allowed)
    if workflow_file == "universe-filing-archive-pack.yml" and _STEP_TIMEOUT_RE.search(
        signature.get("error_line") or ""
    ):
        # The workflow file is contended. A timeout whose only lever is that
        # file goes to the hub until the other worker lands.
        if not any(path_is_data_lane(path) and not path.endswith(".yml") for path in allowed):
            return {
                "action": "escalate_hub",
                "reason": "archive-pack workflow file is contended",
                "model": "",
                "playbook": "",
                "merge_class": "supervised",
            }
    return {
        "action": "dispatch",
        "reason": f"engineering task on {model}",
        "model": model,
        "playbook": "",
        "merge_class": merge_class,
        "allowed_paths": allowed,
    }


def _entry_from_plan(
    *,
    signature: dict[str, str],
    plan: dict[str, Any],
    run_id: str | None,
    run_url: str | None,
    now: datetime,
    task_id: str | None = None,
) -> dict[str, Any]:
    action = str(plan.get("action") or "ignore")
    status = {
        "playbook": "playbook",
        "dispatch": "dispatched",
        "supervised_draft": "dispatched",
        "escalate_hub": "escalated",
        "cap_reached": "capped",
        "deduped": "deduped",
        "delegated": "delegated",
        "ignore": "ignored",
        "revert": "revert_pending",
    }.get(action, action)
    return {
        "id": f"sh-{signature['signature']}-{now.strftime('%H%M%S')}",
        "signature": signature["signature"],
        "workflow_file": signature["workflow_file"],
        "step": signature["step"],
        "normalized_error": signature["normalized_error"],
        "run_id": str(run_id) if run_id else None,
        "run_url": run_url,
        "action": action,
        "playbook": plan.get("playbook") or "",
        "task_id": task_id or plan.get("task_id"),
        "model": plan.get("model") or "",
        "caps": plan.get("caps") or None,
        "pr_url": None,
        "pr_number": None,
        "merge_class": plan.get("merge_class") or "",
        "merged": False,
        "merge_sha": None,
        "merged_at": None,
        "verify_result": None,
        "reverted": False,
        "status": status,
        "reason": plan.get("reason") or "",
        "at": _iso(now),
        "counts_as_failed_attempt": False,
        "agent_dispatched": False if action == "dispatch" else None,
        "cooloff_until": (
            _iso(now + timedelta(hours=int(plan.get("cooloff_hours") or 6)))
            if plan.get("playbook") == "wait_cooloff"
            else None
        ),
        "cooloff_retried": False,
    }


def _workflow_redispatch_argv(workflow_file: str, *, source: str) -> list[str]:
    from value_investor.workflow_dispatch_coalesce import uses_dispatch_coalesce

    if uses_dispatch_coalesce(workflow_file):
        return [
            "ftse-workflow-dispatch",
            "run",
            "--workflow",
            workflow_file,
            "--source",
            source,
            "--json",
        ]
    return ["gh", "workflow", "run", workflow_file]


def commands_for(entry: dict[str, Any]) -> list[list[str]]:
    """Argv lists for --apply. Empty when the action is log-only."""
    action = str(entry.get("action") or "")
    workflow_file = str(entry.get("workflow_file") or "")
    run_id = str(entry.get("run_id") or "")
    model = str(entry.get("model") or "")
    task_id = str(entry.get("task_id") or "")
    if workflow_file not in DATA_WORKFLOW_FILES and action == "playbook":
        return []
    if action == "playbook" and entry.get("playbook") in {"rerun_transient", "clear_stale_lock"}:
        if re.fullmatch(r"\d{1,15}", run_id):
            return [["gh", "run", "rerun", run_id, "--failed"]]
        return []
    if action == "playbook" and entry.get("playbook") == "redispatch_missed_slot":
        if workflow_file in DATA_WORKFLOW_FILES:
            return [_workflow_redispatch_argv(workflow_file, source="data-self-heal-missed-slot")]
        return []
    if (
        action in {"dispatch", "supervised_draft"}
        and task_id
        and model in dispatch_accepted_models()
    ):
        if not re.fullmatch(r"eng-\d{8}-\d{2}", task_id):
            return []
        # Finding families enter the clash-aware queue (max 2 in flight).
        # A direct engineering-agent dispatch would start every family at once.
        if str(entry.get("kind") or "") == "finding":
            return [["gh", "workflow", "run", "engineering-queue.yml"]]
        return [
            [
                "gh",
                "workflow",
                "run",
                "engineering-agent.yml",
                "-f",
                f"task_id={task_id}",
                "-f",
                f"model={model}",
            ]
        ]
    if action == "supervised_draft" and task_id and not model:
        if not re.fullmatch(r"eng-\d{8}-\d{2}", task_id):
            return []
        return [["gh", "workflow", "run", "engineering-queue.yml"]]
    return []


def _mark_failed(row: dict[str, Any], *, now: datetime) -> None:
    row["verify_result"] = "fail"
    row["status"] = "verify_failed"
    row["counts_as_failed_attempt"] = True
    row["verified_at"] = _iso(now)


def reconcile_open_entries(
    log: dict[str, Any],
    *,
    workflow_file: str,
    conclusion: str,
    signature: dict[str, str] | None,
    now: datetime,
    warnings: bool,
) -> list[dict[str, Any]]:
    """Close playbook and awaiting-verify rows when a later run of the workflow arrives."""
    updated: list[dict[str, Any]] = []
    for row in _entries(log):
        if str(row.get("workflow_file") or "") != workflow_file:
            continue
        if str(row.get("status") or "") not in {"playbook", "awaiting_verify"}:
            continue
        if signature and str(row.get("run_id") or "") == str(signature.get("run_id") or ""):
            continue
        same = signature is None or str(row.get("signature") or "") == signature.get("signature")
        if conclusion == "success" and not warnings:
            row["verify_result"] = "pass"
            row["status"] = "verified"
            row["verified_at"] = _iso(now)
            opened = _parse_time(str(row.get("signature_opened_at") or row.get("at") or ""))
            if opened is not None:
                row["fix_latency_seconds"] = max(0, int((now - opened).total_seconds()))
            updated.append(row)
            continue
        if conclusion in FAILURE_CONCLUSIONS and same:
            _mark_failed(row, now=now)
            if str(row.get("status") or "") == "verify_failed" and row.get("merge_sha"):
                row["revert_sha"] = row.get("merge_sha")
            updated.append(row)
    return updated


def _signature_opened_at(log: dict[str, Any], signature: str) -> str | None:
    rows = entries_for_signature(log, signature)
    if not rows:
        return None
    return str(rows[0].get("at") or "") or None


def handle_event(
    *,
    workflow_file: str,
    conclusion: str,
    log_text: str = "",
    run_id: str | None = None,
    run_url: str | None = None,
    head_branch: str = "main",
    warnings_detected: bool = False,
    step: str | None = None,
    kind: str = "failure",
    log_path: Path = LOG_PATH,
    tasks_path: Path = COMMITTED_TASKS_PATH,
    config_path: Path = CONFIG_PATH,
    now: datetime | None = None,
    ladder_json_path: Path | None = None,
    ladder_log_path: Path | None = None,
    ladder_workflow_path: Path | None = None,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    """Classify one run or finding, record it, and return the action."""
    now = now or _utcnow()
    log = load_log(log_path)
    config = load_config(config_path)
    conclusion = str(conclusion or "").strip().lower()
    workflow_file = str(workflow_file or "").strip()
    if run_id and any(str(row.get("run_id") or "") == str(run_id) for row in _entries(log)):
        return {"action": "deduped", "reason": "run_already_logged", "commands": []}

    branch = str(head_branch or "main").strip()
    if branch and branch != "main":
        return {"action": "ignore", "reason": "not on main", "commands": []}

    signature = None
    if workflow_file and (log_text or conclusion in FAILURE_CONCLUSIONS or warnings_detected):
        signature = build_signature(
            workflow_file, log_text, step=step, conclusion=conclusion or "failure"
        )
        signature["run_id"] = str(run_id) if run_id else ""

    reconciled = []
    if workflow_file and conclusion:
        reconciled = reconcile_open_entries(
            log,
            workflow_file=workflow_file,
            conclusion=conclusion,
            signature=signature,
            now=now,
            warnings=warnings_detected,
        )

    revert_sha = ""
    for row in reconciled:
        if row.get("revert_sha") and not row.get("reverted"):
            revert_sha = str(row.get("revert_sha") or "")
            row["status"] = "revert_pending"
            row["action"] = "revert"

    if conclusion == "success" and not warnings_detected:
        if reconciled:
            save_log(log, log_path, now=now, config=config)
        return {
            "action": "verify" if reconciled else "ignore",
            "reason": "success" if not reconciled else "next run passed",
            "reconciled": len(reconciled),
            "revert_sha": revert_sha,
            "commands": [],
        }
    if conclusion in {"cancelled", "skipped", "neutral"} and kind == "failure":
        if reconciled:
            save_log(log, log_path, now=now, config=config)
        return {"action": "ignore", "reason": conclusion or "ignored", "commands": []}
    if not workflow_file or signature is None:
        if reconciled:
            save_log(log, log_path, now=now, config=config)
        return {"action": "ignore", "reason": "no workflow event", "commands": []}

    # A verify failure already consumed this run. Dispatch waits for the next one
    # when a revert is in flight, so the loop does not fix and revert together.
    if revert_sha:
        save_log(log, log_path, now=now, config=config)
        return {
            "action": "revert",
            "reason": "post-merge verify failed",
            "signature": signature["signature"],
            "revert_sha": revert_sha,
            "commands": [],
            "reconciled": len(reconciled),
        }

    plan = plan_action(
        log=log,
        signature=signature,
        kind=kind,
        config=config,
        tasks_path=tasks_path,
        now=now,
        log_text=log_text,
        ladder_json_path=ladder_json_path,
        ladder_log_path=ladder_log_path,
        ladder_workflow_path=ladder_workflow_path,
    )
    task_id = plan.get("task_id")
    if plan.get("action") == "dispatch":
        task_id = draft_data_task(
            workflow_file=workflow_file,
            signature=signature,
            model=str(plan.get("model") or COMPOSER_MODEL),
            run_id=str(run_id) if run_id else None,
            run_url=run_url,
            tasks_path=tasks_path,
            merge_class=str(plan.get("merge_class") or "supervised"),
            now=now,
            log_path=log_path,
        )
        if task_id is None:
            plan = {
                **plan,
                "action": "deduped",
                "reason": "open engineering task already covers this signature",
            }
    elif plan.get("action") == "supervised_draft":
        from value_investor.workflow_failure_tasks import respond_to_workflow_failure

        supervised = respond_to_workflow_failure(
            workflow_file=workflow_file,
            log_text=log_text or signature["error_line"],
            run_id=run_id,
            run_url=run_url,
            tasks_path=tasks_path,
            data_dir=data_dir or Path("docs/data"),
        )
        drafted = list(supervised.get("drafted") or [])
        task_id = drafted[0] if drafted else None
        if task_id is None and not supervised.get("hub_recorded"):
            plan = {
                **plan,
                "action": "ignore",
                "reason": str(
                    (supervised.get("classification") or {}).get("proposed_solution")
                    or "existing supervised path left this run unchanged"
                ),
            }
        elif task_id is None:
            plan = {**plan, "reason": "recorded on the Daily-hub bundle"}
    elif plan.get("action") == "escalate_hub":
        from value_investor.gha_failure_triage import record_gha_failure_triage

        record_gha_failure_triage(
            workflow_file=workflow_file,
            kind=f"data_self_heal:{signature['signature']}",
            proposed_solution=str(plan.get("reason") or "escalate to human"),
            run_id=run_id,
            run_url=run_url,
            data_dir=data_dir or Path("docs/data"),
        )

    entry = _entry_from_plan(
        signature=signature,
        plan=plan,
        run_id=str(run_id) if run_id else None,
        run_url=run_url,
        now=now,
        task_id=str(task_id) if task_id else None,
    )
    entry["signature_opened_at"] = _signature_opened_at(log, signature["signature"]) or entry["at"]
    log.setdefault("entries", []).append(entry)
    save_log(log, log_path, now=now, config=config)
    return {
        "action": entry["action"],
        "reason": entry["reason"],
        "signature": signature["signature"],
        "task_id": entry.get("task_id"),
        "model": entry.get("model") or "",
        "playbook": entry.get("playbook") or "",
        "merge_class": entry.get("merge_class") or "",
        "status": entry["status"],
        "revert_sha": "",
        "commands": commands_for(entry),
        "entry": entry,
    }


def finding_workflow_file(title: str, summary: str, workflow_dir: Path | None = None) -> str:
    text = f"{title} {summary}"
    registry = load_workflow_registry(workflow_dir)
    matches = [
        (len(row["name"]), filename)
        for filename, row in registry.items()
        if row["name"] and row["name"] in text and row["lane"] == "data"
    ]
    if not matches:
        return ""
    matches.sort(reverse=True)
    return matches[0][1]


def finding_in_data_scope(finding: dict[str, Any], workflow_dir: Path | None = None) -> bool:
    if str(finding.get("severity") or "") not in {"warn", "fail"}:
        return False
    if finding.get("fixed"):
        return False
    if finding.get("auto_fixable"):
        return False
    title = str(finding.get("title") or "")
    if title.startswith("Data self-heal"):
        return False
    category = str(finding.get("category") or "")
    if category in DATA_FINDING_CATEGORIES:
        return True
    if category == "workflows" and finding_workflow_file(
        title, str(finding.get("summary") or ""), workflow_dir
    ):
        return True
    return False


def handle_findings(
    findings: list[dict[str, Any]],
    *,
    log_path: Path = LOG_PATH,
    tasks_path: Path = COMMITTED_TASKS_PATH,
    config_path: Path = CONFIG_PATH,
    now: datetime | None = None,
    workflow_dir: Path | None = None,
    data_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """Hourly sweep of unfixed data-category findings."""
    results: list[dict[str, Any]] = []
    for finding in findings:
        if not finding_in_data_scope(finding, workflow_dir):
            continue
        title = str(finding.get("title") or "")
        summary = str(finding.get("summary") or "")
        workflow_file = finding_workflow_file(title, summary, workflow_dir)
        kind = "failure"
        log_text = f"{title}. {summary}"
        if "overdue" in title.lower() or "missed slot" in summary.lower():
            kind = "missed_slot"
        if not workflow_file and str(finding.get("category") or "") in DATA_FINDING_CATEGORIES:
            workflow_file = "ingest-loop.yml" if "ingest" in title.lower() else ""
        if not workflow_file:
            continue
        from value_investor.finding_families import evidence_predates_area_fix

        if evidence_predates_area_fix(title, summary, now=now or _utcnow()):
            results.append(
                {
                    "action": "waiting",
                    "reason": "evidence predates the latest fix on this area",
                    "workflow_file": workflow_file,
                    "title": title,
                }
            )
            continue
        # A live open fix for this workflow already covers a vague finding.
        log = load_log(log_path)
        if any(
            str(row.get("workflow_file") or "") == workflow_file
            and str(row.get("status") or "") in OPEN_STATUSES
            for row in _entries(log)
        ):
            results.append(
                {
                    "action": "deduped",
                    "reason": "open fix for workflow",
                    "workflow_file": workflow_file,
                }
            )
            continue
        if any(
            str(row.get("workflow_file") or "") == workflow_file
            and str(row.get("status") or "") == "dispatch_failed"
            for row in _entries(log)
        ):
            results.append(
                {
                    "action": "deduped",
                    "reason": "failed engineering dispatch is not retried from a finding sweep",
                    "workflow_file": workflow_file,
                }
            )
            continue
        results.append(
            handle_event(
                workflow_file=workflow_file,
                conclusion="failure",
                log_text=log_text,
                run_id=None,
                run_url=None,
                head_branch="main",
                kind=kind,
                log_path=log_path,
                tasks_path=tasks_path,
                config_path=config_path,
                now=now,
                data_dir=data_dir,
            )
        )
    return results


def note_merge(
    *,
    task_id: str,
    merge_sha: str,
    pr_url: str | None = None,
    pr_number: int | None = None,
    log_path: Path = LOG_PATH,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """Record that an engineering task merged and is waiting for the next run."""
    now = now or _utcnow()
    log = load_log(log_path)
    for row in reversed(_entries(log)):
        if str(row.get("task_id") or "") != task_id:
            continue
        if str(row.get("status") or "") in {"verified", "reverted", "escalated"}:
            return row
        row["merged"] = True
        row["merge_sha"] = merge_sha
        row["merged_at"] = _iso(now)
        row["status"] = "awaiting_verify"
        if pr_url:
            row["pr_url"] = pr_url
        if pr_number is not None:
            row["pr_number"] = pr_number
        save_log(log, log_path, now=now)
        return row
    return None


def mark_revert(
    *,
    merge_sha: str,
    ok: bool,
    log_path: Path = LOG_PATH,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    now = now or _utcnow()
    log = load_log(log_path)
    for row in reversed(_entries(log)):
        if str(row.get("merge_sha") or row.get("revert_sha") or "") != merge_sha:
            continue
        row["reverted"] = bool(ok)
        row["status"] = "reverted" if ok else "escalate_pending"
        row["verify_result"] = "fail"
        row["counts_as_failed_attempt"] = True
        if not ok:
            row["reason"] = "auto-revert did not push"
        save_log(log, log_path, now=now)
        return row
    return None


def _task_index(tasks_path: Path) -> dict[str, dict[str, Any]]:
    index: dict[str, dict[str, Any]] = {}
    for row in load_engineering_tasks(tasks_path).get("tasks") or []:
        if isinstance(row, dict) and row.get("id"):
            index[str(row["id"])] = row
    return index


def _mark_dispatch_failed(row: dict[str, Any], *, now: datetime, reason: str) -> None:
    row["status"] = "dispatch_failed"
    row["counts_as_failed_attempt"] = True
    row["agent_dispatched"] = False
    row["reason"] = reason
    row["failed_at"] = _iso(now)


def _legacy_dispatched(row: dict[str, Any]) -> bool:
    """Rows written before agent_dispatched existed were sent immediately."""
    if "agent_dispatched" not in row or row.get("agent_dispatched") is None:
        return str(row.get("action") or "") == "dispatch"
    return bool(row.get("agent_dispatched"))


def reconcile_from_tasks(
    log: dict[str, Any],
    *,
    tasks_path: Path,
    now: datetime,
) -> list[dict[str, Any]]:
    """Advance dispatched rows from engineering_tasks.json."""
    tasks = _task_index(tasks_path)
    updated: list[dict[str, Any]] = []
    for row in _entries(log):
        if str(row.get("action") or "") != "dispatch":
            continue
        if str(row.get("status") or "") not in {"dispatched", "dispatch_failed"}:
            continue
        task_id = str(row.get("task_id") or "")
        if not task_id:
            continue
        task = tasks.get(task_id)
        if task is None:
            if str(row.get("status") or "") == "dispatched" and _legacy_dispatched(row):
                _mark_dispatch_failed(
                    row,
                    now=now,
                    reason=f"engineering task {task_id} never reached the queue",
                )
                updated.append(row)
            continue
        status = str(task.get("status") or "open")
        if status in {"merged", "completed"}:
            row["merged"] = True
            row["merged_at"] = str(task.get("merged_at") or row.get("merged_at") or _iso(now))
            if task.get("pr_url"):
                row["pr_url"] = task.get("pr_url")
            if task.get("pr_number") is not None:
                row["pr_number"] = task.get("pr_number")
            if task.get("merge_sha"):
                row["merge_sha"] = task.get("merge_sha")
            row["status"] = "awaiting_verify"
            row["reason"] = f"engineering task {task_id} merged; waiting for the next run"
            updated.append(row)
            continue
        if status == "parked":
            row["status"] = "parked"
            row["reason"] = str(task.get("parked_reason") or f"engineering task {task_id} parked")
            updated.append(row)
            continue
        if status == "cancelled":
            row["status"] = "cancelled"
            row["reason"] = str(
                task.get("cancelled_reason") or f"engineering task {task_id} cancelled"
            )
            updated.append(row)
            continue
        if status == "failed":
            _mark_dispatch_failed(
                row,
                now=now,
                reason=f"engineering task {task_id} {status}",
            )
            updated.append(row)
            continue
        if status == "pr_open":
            if task.get("pr_url"):
                row["pr_url"] = task.get("pr_url")
            if task.get("pr_number") is not None:
                row["pr_number"] = task.get("pr_number")
            updated.append(row)
    return updated


def reconcile_from_runs(
    log: dict[str, Any],
    *,
    now: datetime,
    run_lookup: Any,
) -> list[dict[str, Any]]:
    """Verify playbook and awaiting-verify rows from later workflow runs."""
    if run_lookup is None:
        return []
    updated: list[dict[str, Any]] = []
    cache: dict[str, list[dict[str, Any]]] = {}
    for row in _entries(log):
        status = str(row.get("status") or "")
        if status not in {"playbook", "awaiting_verify"}:
            continue
        workflow_file = str(row.get("workflow_file") or "")
        if not workflow_file:
            continue
        if workflow_file not in cache:
            try:
                cache[workflow_file] = list(run_lookup(workflow_file) or [])
            except (OSError, TypeError, ValueError):
                cache[workflow_file] = []
        opened = _parse_time(
            str(row.get("merged_at") or row.get("cooloff_retried_at") or row.get("at") or "")
        )
        later = []
        for run in cache[workflow_file]:
            created = _parse_time(str(run.get("created_at") or run.get("createdAt") or ""))
            if opened is not None and created is not None and created <= opened:
                continue
            if str(run.get("run_id") or run.get("databaseId") or "") == str(
                row.get("run_id") or ""
            ):
                continue
            later.append(run)
        if not later:
            continue
        later.sort(key=lambda item: str(item.get("created_at") or item.get("createdAt") or ""))
        conclusion = str(later[-1].get("conclusion") or "").lower()
        if conclusion == "success":
            row["verify_result"] = "pass"
            row["status"] = "verified"
            row["verified_at"] = _iso(now)
            opened_sig = _parse_time(str(row.get("signature_opened_at") or row.get("at") or ""))
            if opened_sig is not None:
                row["fix_latency_seconds"] = max(0, int((now - opened_sig).total_seconds()))
            updated.append(row)
        elif conclusion in FAILURE_CONCLUSIONS and status == "awaiting_verify":
            _mark_failed(row, now=now)
            if row.get("merge_sha"):
                row["revert_sha"] = row.get("merge_sha")
            updated.append(row)
    return updated


def cooloff_retry_commands(
    log: dict[str, Any],
    *,
    now: datetime,
) -> list[list[str]]:
    """One delayed workflow_dispatch after the cron-job.org cool-off."""
    commands: list[list[str]] = []
    for row in _entries(log):
        if str(row.get("playbook") or "") != "wait_cooloff":
            continue
        if str(row.get("status") or "") != "playbook":
            continue
        if row.get("cooloff_retried"):
            continue
        until = _parse_time(str(row.get("cooloff_until") or ""))
        if until is None or now < until:
            continue
        workflow_file = str(row.get("workflow_file") or "")
        if workflow_file not in DATA_WORKFLOW_FILES:
            continue
        row["cooloff_retried"] = True
        row["cooloff_retried_at"] = _iso(now)
        row["reason"] = "cron-job.org cool-off elapsed; one workflow retry"
        commands.append(_workflow_redispatch_argv(workflow_file, source="data-self-heal-cooloff"))
    return commands


def pending_dispatch_entries(log: dict[str, Any]) -> list[dict[str, Any]]:
    pending: list[dict[str, Any]] = []
    for row in _entries(log):
        if str(row.get("action") or "") != "dispatch":
            continue
        if str(row.get("status") or "") not in {"dispatched", "root_cause"}:
            continue
        if row.get("agent_dispatched") is True:
            continue
        if "agent_dispatched" not in row:
            # Finding-family rows written before this field was set were never
            # sent. Other legacy rows were dispatched in the same step.
            if str(row.get("kind") or "") != "finding":
                continue
        pending.append(row)
    return pending


def prepare_dispatch(
    *,
    log_path: Path = LOG_PATH,
    tasks_path: Path = COMMITTED_TASKS_PATH,
    config_path: Path = CONFIG_PATH,
    now: datetime | None = None,
    require_on_main: bool = False,
    origin_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Return dispatch commands only for task rows that are persisted."""
    now = now or _utcnow()
    log = load_log(log_path)
    config = load_config(config_path)
    local_ids = set(_task_index(tasks_path))
    remote_ids = origin_ids
    if require_on_main and remote_ids is None:
        remote_ids = task_ids_on_origin_main()
    commands: list[list[str]] = []
    ready: list[str] = []
    failed: list[str] = []
    family_ready: list[str] = []
    for row in pending_dispatch_entries(log):
        task_id = str(row.get("task_id") or "")
        task = _task_index(tasks_path).get(task_id) or {}
        task_status = str(task.get("status") or "open")
        if (
            str(row.get("kind") or "") == "finding"
            and task_id in local_ids
            and task_status != "open"
        ):
            # The queue already opened a PR, or the family task was cancelled.
            # Do not send it again.
            if task_status == "cancelled":
                row["status"] = "cancelled"
                row["reason"] = str(task.get("cancelled_reason") or "family task cancelled")
            else:
                row["agent_dispatched"] = True
                row["reason"] = f"engineering task {task_id} is already {task_status}"
            continue
        persisted = task_id in local_ids
        if require_on_main:
            if remote_ids is None:
                persisted = False
                reason = f"could not confirm {task_id} on origin/main"
            elif task_id not in remote_ids:
                if task_id in local_ids:
                    row["reason"] = (
                        f"engineering task {task_id} awaiting origin/main commit; retry next sweep"
                    )
                    continue
                persisted = False
                reason = f"engineering task {task_id} is not on origin/main"
            else:
                reason = ""
        else:
            reason = f"engineering task {task_id} is not in the queue"
        if not persisted:
            _mark_dispatch_failed(row, now=now, reason=reason or "task was not persisted")
            failed.append(task_id)
            continue
        row_commands = commands_for(row)
        if not row_commands:
            _mark_dispatch_failed(row, now=now, reason=f"no dispatch command for {task_id}")
            failed.append(task_id)
            continue
        if str(row.get("kind") or "") == "finding":
            family_ready.append(task_id)
            if row_commands[0] not in commands:
                commands.extend(row_commands)
        else:
            commands.extend(row_commands)
        ready.append(task_id)
    save_log(log, log_path, now=now, config=config)
    return {
        "commands": commands,
        "ready": ready,
        "failed": failed,
        "family_ready": family_ready,
    }


def confirm_dispatches(
    task_ids: list[str],
    *,
    ok: bool,
    log_path: Path = LOG_PATH,
    config_path: Path = CONFIG_PATH,
    now: datetime | None = None,
    reason: str = "",
) -> None:
    now = now or _utcnow()
    log = load_log(log_path)
    wanted = set(task_ids)
    for row in _entries(log):
        if str(row.get("task_id") or "") not in wanted:
            continue
        if str(row.get("status") or "") != "dispatched":
            continue
        if ok:
            row["agent_dispatched"] = True
        else:
            _mark_dispatch_failed(
                row,
                now=now,
                reason=reason or "engineering-agent dispatch failed",
            )
    save_log(log, log_path, now=now, config=load_config(config_path))


def sweep_maintenance(
    *,
    log_path: Path = LOG_PATH,
    tasks_path: Path = COMMITTED_TASKS_PATH,
    config_path: Path = CONFIG_PATH,
    now: datetime | None = None,
    run_lookup: Any = None,
) -> dict[str, Any]:
    """Reconcile the activity log, verify later runs, and queue cool-off retries."""
    now = now or _utcnow()
    from value_investor.finding_families import cancel_blocked_family_tasks

    cancel_blocked_family_tasks(tasks_path=Path(tasks_path), log_path=Path(log_path), now=now)
    log = load_log(log_path)
    config = load_config(config_path)
    from_tasks = reconcile_from_tasks(log, tasks_path=tasks_path, now=now)
    from_runs = reconcile_from_runs(log, now=now, run_lookup=run_lookup)
    commands = cooloff_retry_commands(log, now=now)
    revert_sha = ""
    for row in from_runs:
        if row.get("revert_sha") and not row.get("reverted"):
            revert_sha = str(row.get("revert_sha") or "")
            row["status"] = "revert_pending"
            row["action"] = "revert"
    if from_tasks or from_runs or commands:
        save_log(log, log_path, now=now, config=config)
    return {
        "reconciled_tasks": len(from_tasks),
        "verified": len(from_runs),
        "commands": commands,
        "revert_sha": revert_sha,
    }


def summarize_log(entries: list[dict[str, Any]]) -> dict[str, Any]:
    verified = [row for row in entries if str(row.get("verify_result") or "") == "pass"]
    reverted = [
        row for row in entries if row.get("reverted") or str(row.get("status") or "") == "reverted"
    ]
    escalated = [row for row in entries if str(row.get("status") or "") == "escalated"]
    decided = len(verified) + len(reverted) + len(escalated)
    rate = round(len(verified) / decided, 3) if decided else None
    latencies = [
        int(row["fix_latency_seconds"])
        for row in verified
        if isinstance(row.get("fix_latency_seconds"), int)
    ]
    latency = None
    if latencies:
        ordered = sorted(latencies)
        latency = ordered[len(ordered) // 2]
    open_rows = [row for row in entries if str(row.get("status") or "") in OPEN_STATUSES]
    recent = list(reversed(entries[-12:]))
    return {
        "recent": recent,
        "open_signatures": open_rows,
        "success_rate": rate,
        "fix_latency_seconds": latency,
        "verified": len(verified),
        "reverted": len(reverted),
        "escalated": len(escalated),
        "decided": decided,
    }


def health_findings(
    log_path: Path = LOG_PATH, *, now: datetime | None = None
) -> list[dict[str, str]]:
    """Ops-monitor rows for the loop itself. Never auto-fixable."""
    now = now or _utcnow()
    log = load_log(log_path)
    entries = _entries(log)
    if not entries:
        return []
    summary = log.get("summary") if isinstance(log.get("summary"), dict) else summarize_log(entries)
    escalated = [row for row in entries if str(row.get("status") or "") == "escalated"]
    # Only unresolved escalations (no later verified row for the signature).
    open_escalations = []
    for row in escalated:
        sig = str(row.get("signature") or "")
        later_ok = any(
            str(other.get("signature") or "") == sig
            and str(other.get("verify_result") or "") == "pass"
            for other in entries
        )
        if not later_ok:
            open_escalations.append(row)
    if open_escalations:
        sample = ", ".join(str(row.get("signature") or "") for row in open_escalations[:4])
        return [
            {
                "severity": "warn",
                "category": "ops",
                "title": "Data self-heal needs a human",
                "summary": (
                    f"{len(open_escalations)} signature(s) exhausted automatic repair "
                    f"({sample}). Review docs/data/self_heal_log.json. "
                    "Strategy and investment gates are unchanged."
                ),
            }
        ]
    updated = _parse_time(str(log.get("updated_at") or ""))
    if updated is not None and now - updated > timedelta(hours=36):
        return [
            {
                "severity": "warn",
                "category": "ops",
                "title": "Data self-heal loop stale",
                "summary": (
                    f"Activity log last updated {log.get('updated_at')}. "
                    "The hourly data self-heal workflow should append a row."
                ),
            }
        ]
    rate = summary.get("success_rate")
    rate_text = "n/a" if rate is None else f"{float(rate):.0%}"
    latency = summary.get("fix_latency_seconds")
    latency_text = "n/a" if latency is None else f"{int(latency)}s"
    return [
        {
            "severity": "info",
            "category": "ops",
            "title": "Data self-heal loop",
            "summary": (
                f"Success rate {rate_text}, median fix latency {latency_text}, "
                f"open signatures {len(summary.get('open_signatures') or [])}."
            ),
        }
    ]


def revert_allowed(merge_sha: str) -> bool:
    return bool(re.fullmatch(r"[0-9a-f]{7,40}", str(merge_sha or "").strip()))


__all__ = [
    "COMPOSER_MODEL",
    "CONFIG_PATH",
    "DATA_WORKFLOW_FILES",
    "ESCALATION_MODEL",
    "LOG_PATH",
    "SELF_HEAL_WORKFLOW",
    "SOURCE",
    "STRATEGY_WORKFLOW_FILES",
    "build_signature",
    "commands_for",
    "data_self_heal_merge_allowed",
    "data_workflow_display_names",
    "allocate_task_id",
    "confirm_dispatches",
    "handle_event",
    "handle_findings",
    "health_findings",
    "prepare_dispatch",
    "sweep_maintenance",
    "load_workflow_registry",
    "mark_revert",
    "note_merge",
    "path_is_data_lane",
    "plan_action",
    "summarize_log",
    "unclassified_workflow_files",
    "workflow_lane",
]
