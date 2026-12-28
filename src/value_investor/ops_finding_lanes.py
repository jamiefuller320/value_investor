"""Lane routing for ops-monitor findings (ops_warning vs strategy_finding)."""

from __future__ import annotations

import re
from typing import Any, Literal, Protocol

Lane = Literal["ops_warning", "strategy_finding"]


class _LaneFinding(Protocol):
    title: str
    category: str
    lane: str | None
    severity: str
    summary: str
    auto_fixable: bool
    fixed: bool
    action_taken: str | None


LANE_OPS_WARNING: Lane = "ops_warning"
LANE_STRATEGY_FINDING: Lane = "strategy_finding"

CLOSES_SHORT_TITLE = "Strategy book closes short of session"

# Unregistered warn/fail defaults to ops_warning except in these categories (fail-safe).
_STRATEGY_ONLY_CATEGORIES = frozenset({"backtest", "paper", "observe"})

# Default lane when a title is not in OPS_FINDING_LANE_REGISTRY (category wins).
CATEGORY_DEFAULT_LANE: dict[str, Lane] = {
    "workflows": LANE_OPS_WARNING,
    "engineering": LANE_OPS_WARNING,
    "ops": LANE_OPS_WARNING,
    "artifacts": LANE_OPS_WARNING,
    "dashboard_health": LANE_OPS_WARNING,
    "dashboard": LANE_OPS_WARNING,
    "research": LANE_STRATEGY_FINDING,
    "backtest": LANE_STRATEGY_FINDING,
    "paper": LANE_STRATEGY_FINDING,
    "observe": LANE_STRATEGY_FINDING,
    "budget": LANE_STRATEGY_FINDING,
    "ingest": LANE_STRATEGY_FINDING,
}

# Exact stable titles → lane (registry wins over category default).
OPS_FINDING_LANE_REGISTRY: dict[str, Lane] = {
    # --- ops / meta ---
    "Data self-heal finding families": LANE_STRATEGY_FINDING,
    "Overnight auto-review": LANE_OPS_WARNING,
    "Ops monitor check crashed": LANE_OPS_WARNING,
    "Data self-heal needs a human": LANE_OPS_WARNING,
    "Parked engineering tasks need manual review": LANE_OPS_WARNING,
    # --- ingest operational ---
    "Ingest health log missing": LANE_OPS_WARNING,
    "Ingest health log is corrupt": LANE_OPS_WARNING,
    "Ingest health log has thin history": LANE_OPS_WARNING,
    "Buy-tier filing ingest stalled": LANE_OPS_WARNING,
    "Ingest loop hit runtime cutoff": LANE_OPS_WARNING,
    "Workflow dispatch queue stuck": LANE_OPS_WARNING,
    "Missing-IR allowlist stall check failed": LANE_OPS_WARNING,
    "Unmeasured/zero-body stall needs IR allowlist seed": LANE_OPS_WARNING,
    "Source hosts blocking cloud fetches": LANE_OPS_WARNING,
    "IR allowlist sources unreachable": LANE_OPS_WARNING,
    "IR allowlist source probe failed": LANE_OPS_WARNING,
    "IR allowlist source repairs queued": LANE_OPS_WARNING,
    "Ingest occupancy mismatch": LANE_OPS_WARNING,
    "Library cold dual-write drift": LANE_OPS_WARNING,
    "Universe filing archive miss rate high": LANE_OPS_WARNING,
    "Universe filing archive pack bottleneck": LANE_OPS_WARNING,
    "Universe filing archive auto-widen blocked": LANE_OPS_WARNING,
    "Catalogue explorer state unreadable": LANE_OPS_WARNING,
    "Catalogue home re-screen stalled": LANE_OPS_WARNING,
    # --- research / strategy instruments (explicit) ---
    "FTSE decision-input utilization gap": LANE_STRATEGY_FINDING,
    "Ingest lane early stop (catalogue_handoff)": LANE_STRATEGY_FINDING,
    "Ingest lane early stop (maintenance)": LANE_STRATEGY_FINDING,
    "Ingest lane early stop (sprint)": LANE_STRATEGY_FINDING,
    "Ingest lane early stop (sprint_2)": LANE_STRATEGY_FINDING,
    "Catalogue explorer": LANE_STRATEGY_FINDING,
    "Ingest post-run review": LANE_STRATEGY_FINDING,
    "Library decision-input binds (observe)": LANE_STRATEGY_FINDING,
    "Catalogue decision-input binds (observe)": LANE_STRATEGY_FINDING,
    "Longer holds beat live exit buffer in replay": LANE_STRATEGY_FINDING,
    "Two-lot retention beats full exit in replay": LANE_STRATEGY_FINDING,
    "Sector headwind gate coverage gap": LANE_STRATEGY_FINDING,
    "Deferred idea triggers met": LANE_STRATEGY_FINDING,
    "Deferred idea triggers name frozen books": LANE_STRATEGY_FINDING,
    "Vendor per-share rows on latest fiscal year (observe)": LANE_STRATEGY_FINDING,
    "Gate fields missing on newly reported fiscal year (holdings / buy tier)": LANE_STRATEGY_FINDING,
    "Annual EPS missing on latest fiscal year (holdings / buy tier)": LANE_STRATEGY_FINDING,
    "Data pillar stalled name trace": LANE_STRATEGY_FINDING,
    "SEC filed FCF diverges from Yahoo basis on US buy-tier": LANE_STRATEGY_FINDING,
    "SEC filing_aligned twin would change reconcile_fcf policy on US buy-tier": LANE_STRATEGY_FINDING,
    CLOSES_SHORT_TITLE: LANE_STRATEGY_FINDING,
    # --- research operational (job / data path) ---
    "Sector headwind gate price chart coverage gap": LANE_OPS_WARNING,
    "Strategy book memo-ranking shadow stale": LANE_OPS_WARNING,
    "Strategy book memo-ranking memo pass cut short": LANE_STRATEGY_FINDING,
    "Strategy book memo-ranking readout (observe)": LANE_STRATEGY_FINDING,
    "Memo cited sources not reproducible from git": LANE_OPS_WARNING,
    "Memo cited sources provenance (observe)": LANE_STRATEGY_FINDING,
    "Strategy book closes stale": LANE_OPS_WARNING,
    "UI state reconciliation drift": LANE_OPS_WARNING,
    "Committed dashboard data invariants failed": LANE_OPS_WARNING,
}

_TITLE_PREFIX_LANE: tuple[tuple[str, Lane], ...] = (
    ("Recent workflow failure:", LANE_OPS_WARNING),
    ("Workflow overdue:", LANE_OPS_WARNING),
    ("Workflow failure:", LANE_OPS_WARNING),
    ("GHA failure needs", LANE_OPS_WARNING),
    ("Scheduled run lost to push race", LANE_OPS_WARNING),
    ("Engineering agent sync", LANE_OPS_WARNING),
    ("Engineering compile would", LANE_OPS_WARNING),
    ("Automation waste", LANE_OPS_WARNING),
)

_MARKET_RE = re.compile(r"\b([a-z][a-z0-9_]{1,24}):\s")


def lane_registry_for_status() -> dict[str, Any]:
    """Persisted alongside ops_status.json for dashboards and maintenance."""
    return {
        "schema_version": 1,
        "category_defaults": dict(CATEGORY_DEFAULT_LANE),
        "title_registry": dict(OPS_FINDING_LANE_REGISTRY),
        "title_prefix_rules": [
            {"prefix": prefix, "lane": lane} for prefix, lane in _TITLE_PREFIX_LANE
        ],
    }


def resolve_lane(*, title: str, category: str, severity: str = "info") -> Lane:
    exact = OPS_FINDING_LANE_REGISTRY.get(title)
    if exact:
        return exact
    lowered = title.lower()
    for prefix, lane in _TITLE_PREFIX_LANE:
        if lowered.startswith(prefix.lower()):
            return lane
    sev = str(severity or "info").lower()
    if sev in {"warn", "fail"}:
        if category in _STRATEGY_ONLY_CATEGORIES:
            return CATEGORY_DEFAULT_LANE.get(category, LANE_STRATEGY_FINDING)
        return LANE_OPS_WARNING
    return CATEGORY_DEFAULT_LANE.get(category, LANE_STRATEGY_FINDING)


def finding_lane(row: _LaneFinding | dict[str, Any]) -> Lane:
    if isinstance(row, dict):
        lane = row.get("lane")
        if lane in (LANE_OPS_WARNING, LANE_STRATEGY_FINDING):
            return lane  # type: ignore[return-value]
        title = str(row.get("title") or "")
        category = str(row.get("category") or "")
        severity = str(row.get("severity") or "info")
    else:
        if row.lane in (LANE_OPS_WARNING, LANE_STRATEGY_FINDING):
            return row.lane  # type: ignore[return-value]
        title = row.title
        category = row.category
        severity = row.severity
    return resolve_lane(title=title, category=category, severity=severity)


def title_covered_by_lane_registry(title: str) -> bool:
    """True when an exact title or prefix rule supplies a lane (for emitter registration tests)."""
    if title in OPS_FINDING_LANE_REGISTRY:
        return True
    lowered = title.lower()
    return any(lowered.startswith(prefix.lower()) for prefix, _lane in _TITLE_PREFIX_LANE)


def apply_lane_to_finding(finding: _LaneFinding | dict[str, Any]) -> None:
    if isinstance(finding, dict):
        lane = finding.get("lane")
        if lane in (LANE_OPS_WARNING, LANE_STRATEGY_FINDING):
            return
        finding["lane"] = resolve_lane(
            title=str(finding.get("title") or ""),
            category=str(finding.get("category") or ""),
            severity=str(finding.get("severity") or "info"),
        )
        return
    if finding.lane in (LANE_OPS_WARNING, LANE_STRATEGY_FINDING):
        return
    finding.lane = resolve_lane(
        title=finding.title,
        category=finding.category,
        severity=finding.severity,
    )


def _open_ops_warning_fail(row: _LaneFinding | dict[str, Any]) -> bool:
    if finding_lane(row) != LANE_OPS_WARNING:
        return False
    if isinstance(row, dict):
        return str(row.get("severity") or "") == "fail" and not bool(row.get("fixed"))
    return row.severity == "fail" and not row.fixed


def github_actions_job_should_fail(findings: list[_LaneFinding | dict[str, Any]]) -> bool:
    """True when the FTSE Ops Monitor workflow should exit non-zero (Actions failure gate)."""
    return any(_open_ops_warning_fail(row) for row in findings)


def rollup_closes_short_findings(findings: list[Any]) -> list[Any]:
    """One row per family: list markets affected instead of per-market duplicates."""
    short_rows = [row for row in findings if row.title == CLOSES_SHORT_TITLE]
    if len(short_rows) <= 1:
        return findings
    others = [row for row in findings if row.title != CLOSES_SHORT_TITLE]
    markets: list[str] = []
    total_short = 0
    sample_bits: list[str] = []
    for row in short_rows:
        summary = str(row.summary or "")
        match = _MARKET_RE.search(summary)
        if match and match.group(1) not in markets:
            markets.append(match.group(1))
        count_match = re.search(r":\s*(\d+)\s+of\s+\d+", summary)
        if count_match:
            total_short += int(count_match.group(1))
        if len(sample_bits) < 2 and summary:
            sample_bits.append(summary.split(". ")[0])
    market_list = ", ".join(markets) if markets else "unknown"
    merged_summary = (
        f"{len(markets)} market(s) ({market_list}): charts still end before session "
        f"closes_through after refresh (~{total_short} name(s) short across markets). "
        "The next forward slot retries. No rememo or ingest."
    )
    if sample_bits:
        merged_summary += f" Example: {sample_bits[0]}."
    from value_investor.ops_monitor import OpsFinding

    merged = OpsFinding(
        severity="info",
        category="research",
        title=CLOSES_SHORT_TITLE,
        summary=merged_summary,
        auto_fixable=False,
        fixed=all(row.fixed for row in short_rows),
        action_taken=short_rows[0].action_taken if short_rows else None,
    )
    return others + [merged]


def finalize_ops_findings(findings: list[Any]) -> list[Any]:
    rolled = rollup_closes_short_findings(findings)
    for row in rolled:
        apply_lane_to_finding(row)
    return rolled


def legacy_infer_lane(finding: dict[str, Any]) -> Lane:
    """Infer lane for committed rows missing ``lane`` (registry + category defaults)."""
    return resolve_lane(
        title=str(finding.get("title") or ""),
        category=str(finding.get("category") or ""),
        severity=str(finding.get("severity") or "info"),
    )


def check_ops_status_findings_have_lane(path) -> list[str]:
    import json
    from pathlib import Path

    p = Path(path)
    if not p.is_file():
        return []
    try:
        payload = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError) as exc:
        return [f"{p}: cannot read ops status ({exc})"]
    if not isinstance(payload, dict):
        return [f"{p}: expected object root"]
    errors: list[str] = []
    for index, row in enumerate(payload.get("findings") or []):
        if not isinstance(row, dict):
            continue
        if row.get("lane") not in (LANE_OPS_WARNING, LANE_STRATEGY_FINDING):
            title = row.get("title") or "?"
            errors.append(f"{p}: findings[{index}] ({title!r}) missing lane")
    return errors


__all__ = [
    "LANE_OPS_WARNING",
    "LANE_STRATEGY_FINDING",
    "CLOSES_SHORT_TITLE",
    "CATEGORY_DEFAULT_LANE",
    "OPS_FINDING_LANE_REGISTRY",
    "apply_lane_to_finding",
    "check_ops_status_findings_have_lane",
    "finalize_ops_findings",
    "finding_lane",
    "github_actions_job_should_fail",
    "lane_registry_for_status",
    "legacy_infer_lane",
    "resolve_lane",
    "rollup_closes_short_findings",
    "title_covered_by_lane_registry",
]
