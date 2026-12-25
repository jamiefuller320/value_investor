"""Group ops findings into families and route each family.

Data-input defects enter the data self-heal loop. Strategy process changes
become Daily-hub Accept/Discuss proposals and are never applied here. Info
findings are ignored. A family that stays open, or returns after a fix,
gets a root-cause task instead of another symptomatic heal.
"""

from __future__ import annotations

import hashlib
import re
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from value_investor.data_self_heal import (
    COMPOSER_MODEL,
    LOG_PATH,
    SOURCE,
    allocate_task_id,
    dispatch_accepted_models,
    dispatches_today,
    family_dispatches_today,
    load_config,
    load_log,
    paths_merge_class,
    resolve_escalation_model,
    save_log,
)
from value_investor.engineering_tasks import (
    BLOCKED_PATHS,
    EngineeringTask,
    _default_acceptance_criteria,
    _merge_task_rows,
    load_engineering_tasks,
)
from value_investor.storage import write_json

CONFIG_PATH = Path("docs/data/self_heal_config.json")
OPEN_FAMILY_STATUSES = frozenset(
    {
        "open",
        "playbook",
        "dispatched",
        "delegated",
        "proposal",
        "root_cause",
        "scheduled_owner",
        "waiting",
        "cancelled",
        "hub",
    }
)
_MARKET_RE = re.compile(r"\b([a-z][a-z0-9_]{1,24})(?::|\s+\()")
_SHORT_MARKETS = frozenset({"aex", "aim", "atx", "dax", "smi", "sti"})
_TICKER_RE = re.compile(r"\b([A-Z0-9]{1,6}(?:\.[A-Z]{1,3})?)\b")
_COUNT_RE = re.compile(r"\b\d+(?:/\d+)?\b")

# Titles the Inputs tab already treats as investment-relevant, plus any
# finding whose title names a data defect or a strategy knob.
_DATA_CATEGORIES = frozenset(
    {"ingest", "artifacts", "research", "data", "workflows", "engineering"}
)
_DATA_NEEDLES = (
    "coverage gap",
    "closes stale",
    "closes short",
    "input gap",
    "input gaps",
    "stale",
    "missing",
    "short of",
    "overlay_bound",
    "bind gap",
    "utilization gap",
    "incomplete",
    "blocking cloud",
    "push race",
    "workflow failure",
    "parked engineering",
    "observe failed",
    "fill-only",
)
# Owner proposals only when the finding itself asks to change a strategy rule,
# threshold, exit, or book design. Unknown warns are not proposals.
_STRATEGY_NEEDLES = (
    "threshold",
    "knob",
    "rule change",
    "memo policy",
    "memo-policy",
    "book design",
    "gate threshold",
    "exit buffer",
    "longer holds",
    "would change",
    "reconcile_fcf policy",
    "filing_aligned twin",
)
_LOOKBACK_RE = re.compile(r"last\s+(\d+)\s+days", re.IGNORECASE)
_RUN_ID_RE = re.compile(r"#(\d{8,})")
_AREA_FIX_PATHS = {
    "push race": (
        "scripts/gha_commit_artifacts.sh",
        "scripts/push_ingest_loop_artifacts.sh",
        "scripts/push_library_ingest_artifacts.sh",
    ),
}
_INFO_NEEDLES = (
    "refreshed",
    "fresh",
    "(observe)",
    "spend this week",
    "reviews queued",
    "demo period",
    "demo slippage",
    "fx rates",
    "proof board",
    "fair value",
    "memo-ranking cost",
    "fallback reliance",
    "observe refreshed",
    "shadow refreshed",
)

# Stale closes and closes short of session share one root cause: the close
# refresh budget. Ops-monitor dispatches one prices-only refresh for that.
_DELEGATED_TITLES = ("closes stale", "closes short")
# A scheduled job already owns the fix. Record the owner and a due-by date.
# Do not open a code task while that job still has time to close the family.
_SCHEDULED_OWNERS: tuple[tuple[str, str, str], ...] = (
    ("shadow stale", "strategy-book-forward.yml", "weekday strategy-book forward"),
    ("observe failed", "strategy-book-forward.yml", "weekday strategy-book forward"),
    ("annual eps missing", "ingest-loop.yml", "daily XBRL pass"),
    ("chart highs and lows", "strategy-book-prices", "chart rebuild / close refresh"),
    ("source hosts blocking", "source-host-health", "daily source-host probe"),
)
# P1 input gaps on names Investment uses. "No rememo/ingest" means do not spray.
_P1_PIN_TITLES = ("gate fields missing",)
_P1_ROOT_CAUSE_TITLES = (
    "sector headwind gate coverage gap",
    "decision-input utilization",
)
_OBSERVE_HOLD_TITLES = ("sec filed fcf diverges",)
_WORKFLOW_FAILURE_PREFIXES = (
    "recent workflow failure:",
    "workflow overdue:",
    "workflow failure:",
)


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _iso(now: datetime) -> str:
    return now.astimezone(UTC).isoformat()


def normalize_finding_title(title: str) -> str:
    """Collapse counts and dates so per-market copies share one family key."""
    text = str(title or "").strip().lower()
    text = _COUNT_RE.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip(" .:-")
    return text


def family_signature(title: str) -> str:
    key = normalize_finding_title(title)
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def _markets_and_names(summary: str) -> tuple[list[str], list[str]]:
    text = str(summary or "")
    markets: list[str] = []
    for match in _MARKET_RE.finditer(text):
        market = match.group(1)
        market_like = market != "insufficient_data" and (
            market in _SHORT_MARKETS or "_" in market or any(ch.isdigit() for ch in market)
        )
        if market_like and market not in markets:
            markets.append(market)
    names: list[str] = []
    marker = "first tickers:"
    lower = text.lower()
    if marker in lower:
        tail = text[lower.index(marker) + len(marker) :]
        tail = re.split(r"\.\s+", tail, maxsplit=1)[0]
        for part in tail.split(","):
            token = part.strip().strip(".")
            if token and token.lower() != "none" and token not in names:
                names.append(token)
    if not names:
        for match in _TICKER_RE.finditer(text):
            token = match.group(1)
            if "." in token and token not in names:
                names.append(token)
    return markets[:24], names[:24]


def group_families(findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One family per normalised title, with the markets and names it names."""
    grouped: dict[str, dict[str, Any]] = {}
    for finding in findings:
        if not isinstance(finding, dict):
            continue
        if finding.get("fixed"):
            continue
        title = str(finding.get("title") or "").strip()
        if not title or title.lower().startswith("data self-heal"):
            continue
        key = normalize_finding_title(title)
        markets, names = _markets_and_names(str(finding.get("summary") or ""))
        family = grouped.get(key)
        if family is None:
            family = {
                "signature": family_signature(title),
                "title": title,
                "normalized_title": key,
                "severity": str(finding.get("severity") or ""),
                "category": str(finding.get("category") or ""),
                "summaries": [],
                "markets": [],
                "names": [],
                "count": 0,
            }
            explicit_lane = finding.get("lane")
            if explicit_lane in {"ops_warning", "strategy_finding"}:
                family["lane"] = str(explicit_lane)
            grouped[key] = family
        family["count"] = int(family["count"]) + 1
        summary = str(finding.get("summary") or "")
        if summary and summary not in family["summaries"]:
            family["summaries"].append(summary)
        for market in markets:
            if market not in family["markets"]:
                family["markets"].append(market)
        for name in names:
            if name not in family["names"]:
                family["names"].append(name)
        severity = str(finding.get("severity") or "")
        if severity == "fail" or (severity == "warn" and family["severity"] != "fail"):
            family["severity"] = severity
    families = list(grouped.values())
    for family in families:
        family["classification"] = classify_family(family)
    families.sort(key=lambda row: (serve_rank(row), str(row["normalized_title"])))
    return families


def _workflow_failure_name(title: str) -> str:
    lowered = str(title or "").strip().lower()
    for prefix in _WORKFLOW_FAILURE_PREFIXES:
        if lowered.startswith(prefix):
            return str(title).split(":", 1)[-1].strip()
    return ""


def _workflow_lane_for_display(name: str) -> str:
    from value_investor.data_self_heal import load_workflow_registry

    wanted = str(name or "").strip().lower()
    if not wanted:
        return ""
    for row in load_workflow_registry().values():
        display = str(row.get("name") or "").strip().lower()
        if not display:
            continue
        if wanted == display or wanted in display or display in wanted:
            return str(row.get("lane") or "")
    return ""


def _classify_family_legacy(family: dict[str, Any]) -> str:
    title = str(family.get("normalized_title") or family.get("title") or "").lower()
    failure_name = _workflow_failure_name(str(family.get("title") or title))
    if failure_name:
        lane = _workflow_lane_for_display(failure_name)
        if lane != "data":
            return "ops_hub"
        return "data_input"
    if "daily-hub triage" in title or "parked engineering" in title:
        return "ops_hub"
    if str(family.get("severity") or "") == "info" and "twin" in title:
        return "info"
    if any(needle in title for needle in _DATA_NEEDLES):
        return "data_input"
    # Match the title only. Summaries say "no knob edits" on observe refreshes.
    if any(needle in title for needle in _STRATEGY_NEEDLES):
        return "strategy_process"
    if str(family.get("severity") or "") == "info":
        return "info"
    if any(needle in title for needle in _INFO_NEEDLES):
        return "info"
    category = str(family.get("category") or "")
    if category in _DATA_CATEGORIES and str(family.get("severity") or "") in {"warn", "fail"}:
        return "data_input"
    # Unknown warns stay off the owner-proposal path.
    return "info"


def classify_family(family: dict[str, Any]) -> str:
    """data_input, strategy_process, ops_hub, or info."""
    title = str(family.get("normalized_title") or family.get("title") or "").lower()
    if any(token in title for token in _DELEGATED_TITLES):
        return "data_input"
    legacy = _classify_family_legacy(family)
    stored_lane = family.get("lane")
    if stored_lane == "strategy_finding":
        if legacy in {"strategy_process", "info"}:
            return legacy
        return "info"
    if stored_lane == "ops_warning":
        if legacy == "strategy_process":
            return "ops_hub"
        return legacy
    return legacy


def _latest_area_fix_at(title: str) -> datetime | None:
    paths: tuple[str, ...] = ()
    lowered = title.lower()
    for needle, area_paths in _AREA_FIX_PATHS.items():
        if needle in lowered:
            paths = area_paths
            break
    if not paths:
        return None
    try:
        completed = subprocess.run(
            ["git", "log", "-1", "--format=%cI", "origin/main", "--", *paths],
            check=False,
            capture_output=True,
            text=True,
            timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    stamp = (completed.stdout or "").strip()
    if completed.returncode != 0 or not stamp:
        return None
    return _parse_time(stamp)


def _run_created_at(run_id: str) -> datetime | None:
    try:
        completed = subprocess.run(
            ["gh", "run", "view", run_id, "--json", "createdAt", "--jq", ".createdAt"],
            check=False,
            capture_output=True,
            text=True,
            timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        return None
    return _parse_time((completed.stdout or "").strip())


def evidence_predates_area_fix(
    title: str,
    summary: str,
    *,
    now: datetime,
    run_created_at: Any = None,
    fix_at: datetime | None = None,
) -> bool:
    """True when a lookback finding only cites evidence older than the area fix."""
    match = _LOOKBACK_RE.search(summary or "")
    if not match:
        return False
    fixed = fix_at if fix_at is not None else _latest_area_fix_at(title)
    if fixed is None:
        return False
    window_days = int(match.group(1))
    if now - fixed > timedelta(days=window_days):
        return False
    run_ids = _RUN_ID_RE.findall(summary or "")
    if not run_ids:
        return True
    lookup = run_created_at or _run_created_at
    saw_time = False
    for run_id in run_ids:
        created = lookup(run_id)
        if created is None:
            continue
        saw_time = True
        if created >= fixed:
            return False
    return True if saw_time else True


def serve_rank(family: dict[str, Any]) -> int:
    """P1 serve order: strategy-book names, then gate coverage, then the rest."""
    title = str(family.get("normalized_title") or "")
    if "strategy book" in title or "memo-ranking" in title:
        return 0
    if "sector headwind" in title or "decline gate" in title:
        return 1
    return 2


def scheduled_owner_for(family: dict[str, Any]) -> tuple[str, str] | None:
    """Owner job and label when a scheduled job already owns the fix."""
    title = str(family.get("normalized_title") or family.get("title") or "").lower()
    for needle, job, label in _SCHEDULED_OWNERS:
        if needle in title:
            return job, label
    return None


def family_owned_elsewhere(family: dict[str, Any]) -> str:
    """Why this family must not keep an open code task, or empty."""
    title = str(family.get("normalized_title") or family.get("title") or "").lower()
    if str(family.get("classification") or "") == "ops_hub" or "parked engineering" in title:
        return "non-data workflow or human review belongs on the ops hub"
    owner = scheduled_owner_for(family)
    if owner:
        return f"scheduled owner {owner[1]} ({owner[0]}) closes this family"
    if any(token in title for token in _OBSERVE_HOLD_TITLES):
        return "observe-only research finding; live scoring path is unchanged"
    return ""


def family_playbook(family: dict[str, Any]) -> str:
    title = str(family.get("normalized_title") or "")
    if any(token in title for token in _DELEGATED_TITLES):
        return ""
    if "price chart" in title:
        return "chart_refill"
    if any(token in title for token in _P1_PIN_TITLES) and list(family.get("names") or []):
        return "gap_closure_pin"
    return ""


def _p1_needs_root_cause(family: dict[str, Any]) -> str:
    title = str(family.get("normalized_title") or "")
    if any(token in title for token in _P1_PIN_TITLES) and not list(family.get("names") or []):
        return "P1 gate-field gap has no named ticker to pin"
    if any(token in title for token in _P1_ROOT_CAUSE_TITLES):
        if "coverage gap" in title:
            return (
                "P1 sector coverage gap has no scheduled closer and no named ticker "
                "to pin through gap-closure batching"
            )
        return "P1 decision-input gap is refused by the scheduled memo job"
    return ""


def _add_sessions(now: datetime, sessions: int) -> datetime:
    due = now
    added = 0
    while added < max(1, sessions):
        due = due + timedelta(days=1)
        if due.weekday() < 5:
            added += 1
    return due


def _pin_workflow(ticker: str) -> str:
    token = str(ticker or "").strip().upper()
    if token.endswith(".L"):
        return "ingest-loop.yml"
    return "euro-ingest-loop.yml"


def _pin_command(ticker: str) -> list[str]:
    workflow = _pin_workflow(ticker)
    return [
        "gh",
        "workflow",
        "run",
        workflow,
        "-f",
        "record_gap_closure=true",
        "-f",
        f"pin_ticker={ticker}",
        "-f",
        "gap_closure_trigger=manual",
        "-f",
        "max_targets=1",
    ]


def _evidence_changed(row: dict[str, Any], family: dict[str, Any]) -> bool:
    return (
        int(row.get("count") or 0) != int(family.get("count") or 0)
        or list(row.get("markets") or []) != list(family.get("markets") or [])
        or list(row.get("names") or []) != list(family.get("names") or [])[:12]
    )


def _family_rows(log: dict[str, Any], signature: str) -> list[dict[str, Any]]:
    rows = []
    for row in log.get("entries") or []:
        if not isinstance(row, dict):
            continue
        if str(row.get("kind") or "") != "finding":
            continue
        if str(row.get("signature") or "") == signature:
            rows.append(row)
    return rows


def _latest_family_row(log: dict[str, Any], signature: str) -> dict[str, Any] | None:
    rows = _family_rows(log, signature)
    return rows[-1] if rows else None


def _open_family_row(log: dict[str, Any], signature: str) -> dict[str, Any] | None:
    for row in reversed(_family_rows(log, signature)):
        status = str(row.get("status") or "")
        if status in {"closed", "verified"} or str(row.get("verify_result") or "") == "pass":
            return None
        if status in OPEN_FAMILY_STATUSES:
            return row
    return None


def _parse_time(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def family_needs_root_cause(
    log: dict[str, Any],
    signature: str,
    *,
    now: datetime,
    persistence_days: int,
) -> str:
    """Return why a symptomatic heal should stop, or empty if it may continue."""
    rows = _family_rows(log, signature)
    if not rows:
        return ""
    if any(str(row.get("verify_result") or "") == "pass" for row in rows):
        return "recurred after a fix"
    opened = _parse_time(str(rows[0].get("family_opened_at") or rows[0].get("at") or ""))
    if opened is not None and now - opened >= timedelta(days=persistence_days):
        return f"open {persistence_days} days"
    return ""


def _allowed_paths(family: dict[str, Any]) -> list[str]:
    title = str(family.get("normalized_title") or "")
    if "input gap" in title or "overlay" in title:
        return [
            "src/value_investor/research/overlay_refresh.py",
            "tests/test_overlay_refresh.py",
        ]
    if "price chart" in title or "closes short" in title or "closes stale" in title:
        return [
            "src/value_investor/strategy_book_prices.py",
            "src/value_investor/strategy_book_prices_cli.py",
        ]
    if "coverage gap" in title:
        # Pin through existing gap-closure batching. Do not edit the gate.
        return [
            "src/value_investor/ingest_gap_closure.py",
            "tests/test_ingest_gap_closure_orchestration.py",
        ]
    if "gate fields missing" in title or "annual eps missing" in title:
        return [
            "src/value_investor/ingest_gap_closure.py",
            "tests/test_ingest_gap_closure_orchestration.py",
        ]
    if "utilization" in title:
        return [
            "src/value_investor/research/overlay_refresh.py",
            "tests/test_overlay_refresh.py",
        ]
    return ["src/value_investor/research/overlay_refresh.py"]


def _composer_failures(log: dict[str, Any], signature: str) -> int:
    count = 0
    for row in _family_rows(log, signature):
        if str(row.get("model") or "") != COMPOSER_MODEL:
            continue
        if str(row.get("status") or "") in {"verify_failed", "reverted"}:
            count += 1
        elif str(row.get("verify_result") or "") == "fail":
            count += 1
    return count


def draft_family_task(
    *,
    family: dict[str, Any],
    model: str,
    tasks_path: Path,
    now: datetime,
    root_cause: bool,
    log_path: Path | None = None,
    reason: str = "",
) -> str | None:
    """Queue one engineering task. Auto-merge only when every path is data-lane."""
    allowed = [path for path in _allowed_paths(family) if Path(path).exists()]
    if not allowed:
        return None
    merge_class = paths_merge_class(allowed)
    auto_merge = merge_class == "data_self_heal"
    payload = load_engineering_tasks(tasks_path)
    rows = list(payload.get("tasks") or [])
    signature = str(family["signature"])
    for row in rows:
        if not isinstance(row, dict):
            continue
        evidence = row.get("evidence") if isinstance(row.get("evidence"), dict) else {}
        if str(evidence.get("signature") or "") != signature:
            continue
        if str(row.get("status") or "") not in {"merged", "completed", "failed", "cancelled"}:
            return None
    task_id = allocate_task_id(tasks_path, now=now, log_path=log_path)
    kind = "root cause" if root_cause else "data defect"
    label = "Root cause" if root_cause else "Finding family"
    title = f"{label} {signature}: {family.get('title')}"[:160]
    names = ", ".join(str(n) for n in (family.get("names") or [])[:8])
    extra = f" {reason}." if reason else ""
    summary = (
        f"{kind} for {family.get('title')}.{extra} Markets: "
        f"{', '.join(family.get('markets') or []) or 'none named'}. "
        f"Names: {names or 'none named'}. Data lane only; no strategy knob. "
        "Use existing gap-closure batching. No rememo or ingest spray."
    )
    safe_model = model if model in dispatch_accepted_models() else COMPOSER_MODEL
    task = EngineeringTask(
        id=task_id,
        area="ingest",
        title=title,
        summary=summary[:500],
        priority="high",
        priority_score=90.0,
        source=SOURCE,
        evidence={
            "signature": signature,
            "kind": "finding",
            "classification": "data_input",
            "root_cause": root_cause,
            "model": safe_model,
            "merge_class": "data_self_heal" if auto_merge else "supervised",
            "markets": list(family.get("markets") or []),
            "names": list(family.get("names") or [])[:12],
        },
        acceptance_criteria=_default_acceptance_criteria("ingest", allowed),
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


def _record_hub(family: dict[str, Any], *, data_dir: Path, now: datetime, reason: str) -> None:
    from value_investor.gha_failure_triage import record_gha_failure_triage

    evidence = str((family.get("summaries") or [""])[0])[:280]
    record_gha_failure_triage(
        workflow_file="ops-monitor",
        kind=f"finding_family:{family['signature']}",
        proposed_solution=(
            f"Ops hub, not a data task. {reason}. {family.get('title')}. Evidence: {evidence}"
        ),
        data_dir=data_dir,
        now=now,
    )


def _record_proposal(family: dict[str, Any], *, data_dir: Path, now: datetime, reason: str) -> None:
    from value_investor.gha_failure_triage import record_gha_failure_triage

    names = ", ".join(str(n) for n in (family.get("names") or [])[:8]) or "none named"
    markets = ", ".join(str(m) for m in (family.get("markets") or [])[:8]) or "none named"
    evidence = str((family.get("summaries") or [""])[0])[:280]
    solution = (
        f"Strategy proposal, do not auto-apply. {reason}. "
        f"Suggested change: owner review of {family.get('title')}. "
        f"Markets: {markets}. Names: {names}. Evidence: {evidence}"
    )
    record_gha_failure_triage(
        workflow_file="ops-monitor",
        kind=f"finding_family:{family['signature']}",
        proposed_solution=solution,
        data_dir=data_dir,
        now=now,
    )


def _chart_command(budget: int) -> list[str]:
    return ["ftse-strategy-book-prices", "--apply", "--budget", str(budget)]


def _family_dispatch_blocked(
    log: dict[str, Any],
    *,
    now: datetime,
    dispatch_cap: int,
    family_daily_cap: int,
    sweep_cap: int,
    sweep_count: int,
) -> bool:
    if sweep_count >= sweep_cap:
        return True
    if family_dispatches_today(log, now=now) >= family_daily_cap:
        return True
    return dispatches_today(log, now=now) >= dispatch_cap


def _family_cap_reason(
    log: dict[str, Any],
    *,
    now: datetime,
    dispatch_cap: int,
    family_daily_cap: int,
    sweep_cap: int,
    sweep_count: int,
) -> str:
    if sweep_count >= sweep_cap:
        return "per-sweep finding-family dispatch cap"
    if family_dispatches_today(log, now=now) >= family_daily_cap:
        return "finding-family daily dispatch budget; remainder reserved for workflow failures"
    if dispatches_today(log, now=now) >= dispatch_cap:
        return "global daily dispatch cap"
    return "finding-family dispatch cap"


def cancel_blocked_family_tasks(
    *,
    tasks_path: Path,
    log_path: Path,
    now: datetime,
) -> list[dict[str, str]]:
    """Cancel open family tasks that existing batching or a review already owns."""
    payload = load_engineering_tasks(tasks_path)
    rows = list(payload.get("tasks") or [])
    cancelled: list[dict[str, str]] = []
    changed = False
    for row in rows:
        if not isinstance(row, dict):
            continue
        if str(row.get("status") or "open") != "open":
            continue
        if str(row.get("source") or "") != SOURCE:
            continue
        evidence = row.get("evidence") if isinstance(row.get("evidence"), dict) else {}
        if str(evidence.get("kind") or "") != "finding":
            continue
        if evidence.get("root_cause"):
            continue
        title = str(row.get("title") or "")
        family_title = title.split(": ", 1)[-1]
        severity = str(evidence.get("severity") or "warn")
        if "twin" in family_title.lower() and "fill-only" in family_title.lower():
            severity = "info"
        family = {
            "title": family_title,
            "normalized_title": family_title.lower(),
            "summaries": [],
            "severity": severity,
            "category": str(evidence.get("category") or "research"),
        }
        # Stored classification can be the old data-task default. Reclassify.
        family["classification"] = classify_family(family)
        if family["classification"] == "info":
            reason = "info family; no data task"
        else:
            reason = family_owned_elsewhere(family)
        if not reason:
            continue
        row["status"] = "cancelled"
        row["cancelled_reason"] = reason
        row["cancelled_at"] = now.isoformat()
        changed = True
        cancelled.append(
            {"task_id": str(row.get("id") or ""), "reason": reason, "title": family_title}
        )
    if changed:
        payload["tasks"] = rows
        payload["compiled_at"] = now.isoformat()
        payload["generated_at"] = now.isoformat()
        payload["task_count"] = len(rows)
        write_json(tasks_path, payload, compact=False)
        log = load_log(log_path)
        cancelled_ids = {item["task_id"] for item in cancelled}
        for entry in log.get("entries") or []:
            if not isinstance(entry, dict):
                continue
            if str(entry.get("task_id") or "") not in cancelled_ids:
                continue
            if str(entry.get("status") or "") not in {"dispatched", "dispatch_failed"}:
                continue
            entry["status"] = "cancelled"
            entry["reason"] = next(
                item["reason"] for item in cancelled if item["task_id"] == entry.get("task_id")
            )
        save_log(log, log_path, now=now)
    return cancelled


def handle_finding_families(
    findings: list[dict[str, Any]],
    *,
    log_path: Path = LOG_PATH,
    tasks_path: Path | None = None,
    config_path: Path = CONFIG_PATH,
    data_dir: Path | None = None,
    now: datetime | None = None,
    apply: bool = False,
) -> list[dict[str, Any]]:
    """Classify new or changed families and record the action."""
    from value_investor.engineering_tasks import COMMITTED_TASKS_PATH

    now = now or _utcnow()
    tasks_path = Path(tasks_path or COMMITTED_TASKS_PATH)
    data_dir = Path(data_dir or "docs/data")
    config = load_config(config_path)
    persistence = int(config.get("finding_persistence_days") or 3)
    owner_sessions = int(config.get("scheduled_owner_sessions") or 2)
    budget = int(config.get("chart_refill_budget") or 8)
    dispatch_cap = int(config.get("max_dispatches_per_day") or 12)
    sweep_cap = int(config.get("max_family_dispatches_per_sweep") or 3)
    reserve = int(config.get("workflow_dispatch_reserve") or 4)
    family_daily_cap = max(0, dispatch_cap - reserve)
    families = group_families(findings)
    cancel_blocked_family_tasks(tasks_path=tasks_path, log_path=Path(log_path), now=now)
    log = load_log(log_path)
    results: list[dict[str, Any]] = []
    chart_used = False
    pin_used = False
    family_dispatched_this_sweep = 0
    if findings:
        live = {
            str(family["signature"])
            for family in families
            if str(family.get("classification") or "") not in {"info"}
        }
        seen: set[str] = set()
        for row in list(log.get("entries") or []):
            if not isinstance(row, dict) or str(row.get("kind") or "") != "finding":
                continue
            signature = str(row.get("signature") or "")
            if not signature or signature in seen or signature in live:
                continue
            if str(row.get("status") or "") not in OPEN_FAMILY_STATUSES:
                continue
            if _open_family_row(log, signature) is None:
                continue
            seen.add(signature)
            log.setdefault("entries", []).append(
                {
                    "id": f"ff-{signature}-{now.strftime('%H%M%S')}-closed",
                    "kind": "finding",
                    "signature": signature,
                    "title": row.get("title"),
                    "classification": row.get("classification"),
                    "action": "verified",
                    "status": "closed",
                    "verify_result": "pass",
                    "reason": "family cleared on this ops run",
                    "at": _iso(now),
                    "family_opened_at": row.get("family_opened_at") or row.get("at"),
                    "workflow_file": "",
                }
            )
    for family in families:
        classification = str(family["classification"])
        if classification == "info":
            continue
        signature = str(family["signature"])
        root_reason = family_needs_root_cause(log, signature, now=now, persistence_days=persistence)
        open_row = _open_family_row(log, signature)
        latest = _latest_family_row(log, signature)
        if open_row is not None and str(open_row.get("classification") or "") != classification:
            open_row = None
        owner = scheduled_owner_for(family)
        owner_overdue = False
        if open_row is not None and str(open_row.get("status") or "") == "scheduled_owner":
            due = _parse_time(str(open_row.get("due_by") or ""))
            if due is not None and now >= due:
                owner_overdue = True
                job = str(open_row.get("owner_job") or (owner[0] if owner else "scheduled owner"))
                label = str(
                    open_row.get("owner_label") or (owner[1] if owner else "scheduled owner")
                )
                root_reason = (
                    f"scheduled owner {label} ({job}) did not close the family by "
                    f"{open_row.get('due_by')}"
                )
                open_row = None
        if (
            latest is not None
            and str(latest.get("status") or "") == "cancelled"
            and not _evidence_changed(latest, family)
            and not owner
            and not family_playbook(family)
            and not _p1_needs_root_cause(family)
            and classification != "ops_hub"
        ):
            results.append(
                {
                    "action": "deduped",
                    "signature": signature,
                    "reason": str(latest.get("reason") or "cancelled family; evidence unchanged"),
                    "classification": classification,
                }
            )
            continue
        if open_row is not None and str(open_row.get("status") or "") == "cancelled":
            open_row = None
        if open_row is not None and not root_reason:
            changed = _evidence_changed(open_row, family)
            if changed:
                log.setdefault("entries", []).append(
                    {
                        "id": f"ff-{signature}-{now.strftime('%H%M%S')}-changed",
                        "kind": "finding",
                        "signature": signature,
                        "title": family.get("title"),
                        "classification": classification,
                        "markets": list(family.get("markets") or []),
                        "names": list(family.get("names") or [])[:12],
                        "count": family.get("count"),
                        "action": "changed",
                        "status": open_row.get("status"),
                        "reason": "family markets or count changed; open action stands",
                        "at": _iso(now),
                        "family_opened_at": open_row.get("family_opened_at") or open_row.get("at"),
                        "workflow_file": "",
                    }
                )
            results.append(
                {
                    "action": "changed" if changed else "deduped",
                    "signature": signature,
                    "reason": "family changed" if changed else "open family",
                    "classification": classification,
                }
            )
            continue
        if open_row is not None and root_reason and str(open_row.get("status")) == "root_cause":
            results.append(
                {
                    "action": "deduped",
                    "signature": signature,
                    "reason": "root cause already open",
                    "classification": classification,
                }
            )
            continue
        opened_at = ""
        prior = _family_rows(log, signature)
        if prior:
            opened_at = str(prior[0].get("family_opened_at") or prior[0].get("at") or "")
        action = "ignore"
        playbook = ""
        model = ""
        task_id = ""
        reason = ""
        status = "ignored"
        owner_job = ""
        owner_label = ""
        due_by = ""
        pin_ticker = ""
        commands: list[list[str]] = []
        if classification == "ops_hub":
            action = "hub"
            status = "hub"
            reason = "non-data workflow failure or human review belongs on the ops hub"
            _record_hub(family, data_dir=data_dir, now=now, reason=reason)
        elif classification == "strategy_process":
            action = "proposal"
            status = "proposal"
            reason = root_reason or "strategy process change stays with the owner"
            _record_proposal(family, data_dir=data_dir, now=now, reason=reason)
        elif any(token in str(family["normalized_title"]) for token in _DELEGATED_TITLES):
            action = "delegated"
            status = "delegated"
            reason = "prices-only close refresh owns stale and short closes; no separate chart job"
        elif evidence_predates_area_fix(
            str(family.get("title") or ""),
            " ".join(str(s) for s in (family.get("summaries") or [])),
            now=now,
        ):
            action = "waiting"
            status = "waiting"
            reason = "evidence predates the latest fix on this area; waiting for a fresh finding"
        elif owner and not owner_overdue:
            owner_job, owner_label = owner
            due_by = _iso(_add_sessions(now, owner_sessions))
            action = "scheduled_owner"
            status = "scheduled_owner"
            reason = f"scheduled owner {owner_label} ({owner_job}) owns the fix; due by {due_by}"
        elif family_owned_elsewhere(family) and not root_reason:
            action = "delegated"
            status = "delegated"
            reason = family_owned_elsewhere(family)
        elif root_reason or _p1_needs_root_cause(family):
            root_reason = root_reason or _p1_needs_root_cause(family)
            if _family_dispatch_blocked(
                log,
                now=now,
                dispatch_cap=dispatch_cap,
                family_daily_cap=family_daily_cap,
                sweep_cap=sweep_cap,
                sweep_count=family_dispatched_this_sweep,
            ):
                action = "cap_reached"
                status = "capped"
                reason = root_reason
            else:
                model = COMPOSER_MODEL
                if _composer_failures(log, signature) >= 1:
                    model = resolve_escalation_model(str(config.get("escalation_model") or ""))
                task_id = (
                    draft_family_task(
                        family=family,
                        model=model,
                        tasks_path=tasks_path,
                        now=now,
                        root_cause=True,
                        log_path=Path(log_path),
                        reason=root_reason,
                    )
                    or ""
                )
                action = "dispatch" if task_id else "deduped"
                status = "root_cause" if task_id else "deduped"
                reason = root_reason
                if task_id:
                    family_dispatched_this_sweep += 1
        else:
            playbook = family_playbook(family)
            if playbook == "chart_refill" and not chart_used:
                action = "playbook"
                status = "playbook"
                reason = "bounded chart refill through ftse-strategy-book-prices"
                chart_used = True
                if apply:
                    command = _chart_command(budget)
                    try:
                        completed = subprocess.run(command, check=False, timeout=600)
                        if completed.returncode != 0:
                            reason = "chart refill exited nonzero"
                    except (OSError, subprocess.TimeoutExpired):
                        reason = "chart refill did not start"
            elif playbook == "chart_refill" and chart_used:
                action = "deduped"
                status = "deduped"
                reason = "chart refill already queued this run"
            elif playbook == "gap_closure_pin" and not pin_used:
                pin_ticker = str((family.get("names") or [""])[0])
                commands = [_pin_command(pin_ticker)]
                action = "playbook"
                status = "playbook"
                reason = (
                    f"gap-closure pin {pin_ticker} through existing ingest batching; "
                    "no rememo or ingest spray"
                )
                pin_used = True
                if apply:
                    try:
                        completed = subprocess.run(commands[0], check=False, timeout=60)
                        if completed.returncode != 0:
                            reason = f"gap-closure pin {pin_ticker} exited nonzero"
                    except (OSError, subprocess.TimeoutExpired):
                        reason = f"gap-closure pin {pin_ticker} did not start"
            elif playbook == "gap_closure_pin" and pin_used:
                action = "deduped"
                status = "deduped"
                reason = "gap-closure pin already queued this run"
            elif _family_dispatch_blocked(
                log,
                now=now,
                dispatch_cap=dispatch_cap,
                family_daily_cap=family_daily_cap,
                sweep_cap=sweep_cap,
                sweep_count=family_dispatched_this_sweep,
            ):
                action = "cap_reached"
                status = "capped"
                reason = _family_cap_reason(
                    log,
                    now=now,
                    dispatch_cap=dispatch_cap,
                    family_daily_cap=family_daily_cap,
                    sweep_cap=sweep_cap,
                    sweep_count=family_dispatched_this_sweep,
                )
            else:
                model = COMPOSER_MODEL
                task_id = (
                    draft_family_task(
                        family=family,
                        model=model,
                        tasks_path=tasks_path,
                        now=now,
                        root_cause=False,
                        log_path=Path(log_path),
                    )
                    or ""
                )
                action = "dispatch" if task_id else "deduped"
                status = "dispatched" if task_id else "deduped"
                reason = "no safe playbook; composer-2.5 data task"
                if task_id:
                    family_dispatched_this_sweep += 1
        entry = {
            "id": f"ff-{signature}-{now.strftime('%H%M%S')}",
            "kind": "finding",
            "signature": signature,
            "title": family.get("title"),
            "classification": classification,
            "markets": list(family.get("markets") or []),
            "names": list(family.get("names") or [])[:12],
            "count": family.get("count"),
            "action": action,
            "playbook": playbook,
            "task_id": task_id or None,
            "model": model,
            "status": status,
            "reason": reason,
            "at": _iso(now),
            "family_opened_at": opened_at or _iso(now),
            "workflow_file": owner_job,
            "owner_job": owner_job or None,
            "owner_label": owner_label or None,
            "due_by": due_by or None,
            "pin_ticker": pin_ticker or None,
            "agent_dispatched": False if action == "dispatch" else None,
        }
        log.setdefault("entries", []).append(entry)
        results.append(
            {
                "action": action,
                "signature": signature,
                "classification": classification,
                "reason": reason,
                "task_id": task_id,
                "model": model,
                "playbook": playbook,
                "commands": (
                    [_chart_command(budget)]
                    if playbook == "chart_refill" and action == "playbook"
                    else commands
                ),
                "owner_job": owner_job,
                "due_by": due_by,
                "pin_ticker": pin_ticker,
            }
        )
    log["families"] = [
        {
            "signature": family["signature"],
            "title": family["title"],
            "classification": family["classification"],
            "severity": family["severity"],
            "count": family["count"],
            "markets": family["markets"],
            "names": family["names"][:12],
        }
        for family in families
    ]
    save_log(log, log_path, now=now, config=config)
    return results


def family_health_findings(
    log_path: Path = LOG_PATH,
    config_path: Path = CONFIG_PATH,
    *,
    now: datetime | None = None,
) -> list[dict[str, str]]:
    """Health of the finding-family loop. Never auto-fixable."""
    now = now or _utcnow()
    log = load_log(log_path)
    families = log.get("families") if isinstance(log.get("families"), list) else []
    if not families:
        return []
    config = load_config(config_path)
    persistence = int(config.get("finding_persistence_days") or 3)
    overdue = []
    for family in families:
        if not isinstance(family, dict):
            continue
        if str(family.get("classification") or "") in {"info", "ops_hub"}:
            continue
        signature = str(family.get("signature") or "")
        reason = family_needs_root_cause(log, signature, now=now, persistence_days=persistence)
        rows = _family_rows(log, signature)
        rooted = any(str(row.get("status") or "") == "root_cause" for row in rows)
        proposed = any(str(row.get("status") or "") == "proposal" for row in rows)
        delegated = any(str(row.get("status") or "") == "delegated" for row in rows)
        owned = any(str(row.get("status") or "") == "scheduled_owner" for row in rows)
        held = any(str(row.get("status") or "") in {"hub", "cancelled", "waiting"} for row in rows)
        if reason and not rooted and not proposed and not delegated and not owned and not held:
            overdue.append(str(family.get("title") or signature))
    data_n = sum(
        1 for row in families if isinstance(row, dict) and row.get("classification") == "data_input"
    )
    strat_n = sum(
        1
        for row in families
        if isinstance(row, dict) and row.get("classification") == "strategy_process"
    )
    if overdue:
        return [
            {
                "severity": "warn",
                "category": "ops",
                "title": "Data self-heal finding families need a root cause",
                "summary": (
                    f"{len(overdue)} family(ies) stayed open or recurred without a "
                    f"root-cause task: {', '.join(overdue[:4])}."
                ),
            }
        ]
    return [
        {
            "severity": "info",
            "category": "ops",
            "title": "Data self-heal finding families",
            "summary": (
                f"{len(families)} families on the last ops run: "
                f"{data_n} data-input, {strat_n} strategy proposals."
            ),
        }
    ]
