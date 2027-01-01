"""Lane routing for ops-monitor findings (ops_warning vs strategy_finding)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Literal, Protocol

from value_investor.strategy_book_forward import TITLE_CLOSES_STALE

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
CLOSES_STALE_TITLE = TITLE_CLOSES_STALE
SCHEDULING_ROLLUP_TITLE = "Automation scheduling needs attention"
SCHEDULING_PUSH_RACE_TITLE = "Scheduled run lost to push race"
SCHEDULING_PUSH_RACE_EXHAUSTION_TITLE = "Scheduled push race retries exhausted"
_LEGACY_CRON_JOBID_TITLE = "cron-job.org import jobId map incomplete"
_CRON_QUOTA_TITLES = frozenset({"cron-job.org quota", _LEGACY_CRON_JOBID_TITLE})

_P1_OVERDUE_SCHEDULE_NEEDLES = (
    "ingest loop",
    "strategy book",
    "trading 212 catalogue",
    "universe filing archive",
)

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
    "Tactical timing overlay beats replay baseline on two-lot sleeve": LANE_STRATEGY_FINDING,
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
    SCHEDULING_ROLLUP_TITLE: LANE_OPS_WARNING,
    "cron-job.org quota": LANE_OPS_WARNING,
    _LEGACY_CRON_JOBID_TITLE: LANE_OPS_WARNING,
    "UI state reconciliation drift": LANE_OPS_WARNING,
    "Committed dashboard data invariants failed": LANE_OPS_WARNING,
    "Committed artifact pair drift": LANE_OPS_WARNING,
    "Red PRs triage": LANE_OPS_WARNING,
    "Engineering PR CI not green": LANE_OPS_WARNING,
    "Engineering PR CI heal exhausted": LANE_OPS_WARNING,
}

# Exact titles that are observe-only replay / scoreboards (not backlog items).
OPS_FINDING_OBSERVE_ONLY_REGISTRY: frozenset[str] = frozenset(
    {
        "Longer holds beat live exit buffer in replay",
        "Two-lot retention beats full exit in replay",
        "FTSE decision-input utilization gap",
        "Library decision-input binds (observe)",
        "Catalogue decision-input binds (observe)",
        "Ingest post-run review",
        "Catalogue explorer",
        "Strategy book memo-ranking readout (observe)",
        "Data pillar complete names",
        "Data pillar runner hours per complete name",
        "Data pillar fresh ingest efficiency trend",
        "Vendor per-share rows on latest fiscal year (observe)",
        "SEC filed FCF diverges from Yahoo basis on US buy-tier",
        "SEC filing_aligned twin would change reconcile_fcf policy on US buy-tier",
        "Combined tagged learning (observe)",
    }
)

_TITLE_PREFIX_LANE: tuple[tuple[str, Lane], ...] = (
    ("Recent workflow failure:", LANE_OPS_WARNING),
    ("Main workflow failed:", LANE_OPS_WARNING),
    ("Workflow failure streak:", LANE_OPS_WARNING),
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
        "observe_only_titles": sorted(OPS_FINDING_OBSERVE_ONLY_REGISTRY),
    }


_MEMO_RANKING_PASS_CUT_SHORT = "Strategy book memo-ranking memo pass cut short"


def resolve_lane(*, title: str, category: str, severity: str = "info") -> Lane:
    if title == _MEMO_RANKING_PASS_CUT_SHORT:
        sev = str(severity or "info").lower()
        if sev in {"warn", "fail"}:
            return LANE_OPS_WARNING
        return LANE_STRATEGY_FINDING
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


def resolve_observe_only(*, title: str, category: str, summary: str) -> bool:
    title_text = str(title or "").strip()
    if title_text in OPS_FINDING_OBSERVE_ONLY_REGISTRY:
        return True
    lowered = title_text.lower()
    if "(observe)" in lowered:
        return True
    summary_l = str(summary or "").lower()
    if "observe-only" in summary_l or "observe only" in summary_l:
        return True
    if category in {"paper", "observe", "backtest"} and "replay" in lowered:
        return True
    return False


def is_observe_only_finding(row: _LaneFinding | dict[str, Any]) -> bool:
    if isinstance(row, dict):
        if row.get("observe_only") is True:
            return True
        return resolve_observe_only(
            title=str(row.get("title") or ""),
            category=str(row.get("category") or ""),
            summary=str(row.get("summary") or ""),
        )
    if getattr(row, "observe_only", False):
        return True
    return resolve_observe_only(title=row.title, category=row.category, summary=row.summary)


def apply_observe_only_to_finding(finding: _LaneFinding | dict[str, Any]) -> None:
    if isinstance(finding, dict):
        if finding.get("observe_only") is True:
            return
        if resolve_observe_only(
            title=str(finding.get("title") or ""),
            category=str(finding.get("category") or ""),
            summary=str(finding.get("summary") or ""),
        ):
            finding["observe_only"] = True
        return
    if finding.observe_only:
        return
    if resolve_observe_only(
        title=finding.title, category=finding.category, summary=finding.summary
    ):
        finding.observe_only = True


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
        sev = str(row.get("severity") or "")
        return sev in {"fail", "critical"} and not bool(row.get("fixed"))
    return row.severity in {"fail", "critical"} and not row.fixed


def github_actions_job_should_fail(findings: list[_LaneFinding | dict[str, Any]]) -> bool:
    """True when the FTSE Ops Monitor workflow should exit non-zero (Actions failure gate)."""
    return any(_open_ops_warning_fail(row) for row in findings)


def ops_monitor_github_actions_exit_code(
    findings: list[_LaneFinding | dict[str, Any]],
) -> int:
    """D3 (PR8): exit 0 when every ops_warning fail/critical was fixed during the pass."""
    return 1 if github_actions_job_should_fail(findings) else 0


def _merge_per_market_rows(
    findings: list[Any],
    *,
    title: str,
    severity: str,
    category: str,
    summary_template: str,
    auto_fixable: bool,
) -> list[Any]:
    """Collapse duplicate rows that share one stable title (markets listed in summary)."""
    family = [row for row in findings if row.title == title]
    if len(family) <= 1:
        return findings
    others = [row for row in findings if row.title != title]
    markets: list[str] = []
    total_behind = 0
    sample_bits: list[str] = []
    for row in family:
        summary = str(row.summary or "")
        match = _MARKET_RE.search(summary)
        if match and match.group(1) not in markets:
            markets.append(match.group(1))
        count_match = re.search(r":\s*(\d+)\s+of\s+\d+", summary)
        if count_match:
            total_behind += int(count_match.group(1))
        if len(sample_bits) < 2 and summary:
            sample_bits.append(summary.split(". ")[0])
    market_list = ", ".join(markets) if markets else "unknown"
    merged_summary = summary_template.format(
        market_count=len(markets),
        market_list=market_list,
        total_behind=total_behind,
    )
    if sample_bits:
        merged_summary += f" Example: {sample_bits[0]}."
    from value_investor.ops_monitor import OpsFinding

    merged = OpsFinding(
        severity=severity,
        category=category,
        title=title,
        summary=merged_summary,
        auto_fixable=auto_fixable and any(row.auto_fixable for row in family),
        fixed=all(row.fixed for row in family),
        action_taken=next((row.action_taken for row in family if row.action_taken), None),
    )
    return others + [merged]


def rollup_closes_short_findings(findings: list[Any]) -> list[Any]:
    """One row per family: list markets affected instead of per-market duplicates."""
    return _merge_per_market_rows(
        findings,
        title=CLOSES_SHORT_TITLE,
        severity="info",
        category="research",
        auto_fixable=False,
        summary_template=(
            "{market_count} market(s) ({market_list}): charts still end before session "
            "closes_through after refresh (~{total_behind} name(s) short across markets). "
            "The next forward slot retries. No rememo or ingest."
        ),
    )


def rollup_closes_stale_findings(findings: list[Any]) -> list[Any]:
    return _merge_per_market_rows(
        findings,
        title=CLOSES_STALE_TITLE,
        severity="warn",
        category="research",
        auto_fixable=True,
        summary_template=(
            "{market_count} market(s) ({market_list}): more than a tenth of each market's "
            "buy tier is more than one session behind (~{total_behind} name(s) behind across "
            "markets). Ops-monitor dispatches one prices-only close refresh. No rememo or ingest."
        ),
    )


def _ingest_schedule_bits(
    complete_names_path: Path | None = None,
) -> tuple[int, int, list[str]]:
    path = complete_names_path or Path("docs/data/complete_names.json")
    if not path.is_file():
        return 0, 0, []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return 0, 0, []
    schedule = payload.get("ingest_schedule") if isinstance(payload, dict) else None
    if not isinstance(schedule, dict):
        return 0, 0, []
    lost_7d = int(schedule.get("lost_7d") or 0)
    issues_7d = int(schedule.get("issues_7d") or lost_7d)
    examples = [str(item) for item in (schedule.get("examples") or [])][:6]
    return lost_7d, issues_7d, examples


def _scheduling_rollup_p1_affected(
    *,
    overdue_bits: list[str],
    push_race_open: bool,
    ingest_lost_7d: int,
    cron_pending: int,
) -> bool:
    if push_race_open:
        return True
    if ingest_lost_7d > 0:
        return True
    for bit in overdue_bits:
        lowered = bit.lower()
        if any(needle in lowered for needle in _P1_OVERDUE_SCHEDULE_NEEDLES):
            return True
    if cron_pending > 0:
        return True
    return False


def _collect_scheduling_rollup_signals(findings: list[Any]) -> tuple[list[str], bool, str, str]:
    """Return detail lines, whether any signal is open, worst severity hint, cron pending note."""
    lines: list[str] = []
    overdue_open = False
    push_open = False
    cron_open = False
    cron_severity = "info"
    cron_pending = 0

    for row in findings:
        if row.fixed:
            continue
        title = str(row.title or "")
        if title.startswith("Workflow overdue:"):
            overdue_open = True
            lines.append(title.removeprefix("Workflow overdue:").strip())
        elif title in {SCHEDULING_PUSH_RACE_TITLE, SCHEDULING_PUSH_RACE_EXHAUSTION_TITLE}:
            push_open = True
            lines.append(title)
        elif title in _CRON_QUOTA_TITLES or title == "cron-job.org API usage":
            if row.severity in {"warn", "fail", "critical"}:
                cron_open = True
                cron_severity = str(row.severity)
            summary = str(row.summary or "")
            pending_match = re.search(r"(\d+)\s+spec key", summary)
            if pending_match:
                cron_pending = max(cron_pending, int(pending_match.group(1)))

    lost_7d, issues_7d, examples = _ingest_schedule_bits()
    ingest_open = issues_7d > 0 or lost_7d > 0
    if ingest_open:
        example_text = (
            "; ".join(examples) if examples else "see complete_names.json ingest_schedule"
        )
        lines.append(f"ingest schedule 7d: {lost_7d} lost, {issues_7d} issues ({example_text})")

    any_open = overdue_open or push_open or cron_open or ingest_open
    p1 = _scheduling_rollup_p1_affected(
        overdue_bits=[line for line in lines if not line.startswith("ingest schedule")],
        push_race_open=push_open,
        ingest_lost_7d=lost_7d,
        cron_pending=cron_pending,
    )
    if not any_open:
        return [], False, "info", ""
    if p1 and (overdue_open or push_open or cron_severity in {"warn", "fail", "critical"}):
        severity = "fail"
    elif overdue_open or push_open or cron_open or ingest_open:
        severity = "warn"
    else:
        severity = "info"
    return lines, True, severity, str(cron_pending)


def append_scheduling_rollup_finding(findings: list[Any]) -> list[Any]:
    """One ops banner for workflow overdue, ingest losses, push races, and cron-job.org gaps."""
    lines, any_open, severity, _pending = _collect_scheduling_rollup_signals(findings)
    if not any_open:
        return findings
    from value_investor.ops_monitor import OpsFinding

    summary = (
        "Factory scheduling needs attention: "
        + "; ".join(lines[:10])
        + (" …" if len(lines) > 10 else "")
        + ". Harvest cron-job.org jobIds (docs/ops/cron_job_org_job_ids.json), verify primaries, "
        "and triage ingest-loop / forward lost runs before widening parallel ingest."
    )
    existing = [row for row in findings if row.title == SCHEDULING_ROLLUP_TITLE]
    if existing:
        return findings
    return findings + [
        OpsFinding(
            severity=severity,
            category="workflows",
            title=SCHEDULING_ROLLUP_TITLE,
            summary=summary,
            auto_fixable=False,
        )
    ]


def _finding_title(row: _LaneFinding | dict[str, Any]) -> str:
    return row.title if hasattr(row, "title") else str(row.get("title") or "")


def _finding_is_open(row: _LaneFinding | dict[str, Any]) -> bool:
    if hasattr(row, "fixed"):
        return not row.fixed
    return not bool(row.get("fixed"))


def finding_suppressed_by_scheduling_rollup(
    row: _LaneFinding | dict[str, Any], findings: list[Any]
) -> bool:
    """Hide rolled-up scheduling crumbs from daily email when the banner is open."""
    rollup_open = any(
        _finding_is_open(candidate) and _finding_title(candidate) == SCHEDULING_ROLLUP_TITLE
        for candidate in findings
    )
    if not rollup_open:
        return False
    title = _finding_title(row)
    if title.startswith("Workflow overdue:"):
        return True
    if title in {
        SCHEDULING_PUSH_RACE_TITLE,
        SCHEDULING_PUSH_RACE_EXHAUSTION_TITLE,
        *_CRON_QUOTA_TITLES,
        "cron-job.org API usage",
    }:
        return True
    return False


def count_actionable_findings(findings: list[Any]) -> int:
    """Unfixed warn/fail rows that need operator action (excludes observe-only and rollup crumbs)."""
    return sum(
        1
        for row in findings
        if (row.severity if hasattr(row, "severity") else row.get("severity"))
        in {"warn", "fail", "critical"}
        and not (row.fixed if hasattr(row, "fixed") else row.get("fixed"))
        and not is_observe_only_finding(row)
        and not finding_suppressed_by_scheduling_rollup(row, findings)
    )


def finalize_ops_findings(findings: list[Any]) -> list[Any]:
    rolled = rollup_closes_short_findings(findings)
    rolled = rollup_closes_stale_findings(rolled)
    rolled = append_scheduling_rollup_finding(rolled)
    for row in rolled:
        apply_observe_only_to_finding(row)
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
    "CLOSES_STALE_TITLE",
    "SCHEDULING_ROLLUP_TITLE",
    "CATEGORY_DEFAULT_LANE",
    "OPS_FINDING_LANE_REGISTRY",
    "OPS_FINDING_OBSERVE_ONLY_REGISTRY",
    "apply_lane_to_finding",
    "apply_observe_only_to_finding",
    "append_scheduling_rollup_finding",
    "check_ops_status_findings_have_lane",
    "count_actionable_findings",
    "finalize_ops_findings",
    "finding_lane",
    "finding_suppressed_by_scheduling_rollup",
    "github_actions_job_should_fail",
    "is_observe_only_finding",
    "lane_registry_for_status",
    "legacy_infer_lane",
    "resolve_lane",
    "resolve_observe_only",
    "rollup_closes_short_findings",
    "rollup_closes_stale_findings",
    "title_covered_by_lane_registry",
]
