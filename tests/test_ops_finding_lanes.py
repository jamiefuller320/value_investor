"""Ops-monitor finding lanes (ops_warning vs strategy_finding)."""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from value_investor.committed_data_json import check_path
from value_investor.ops_finding_lanes import (
    CLOSES_SHORT_TITLE,
    CLOSES_STALE_TITLE,
    LANE_OPS_WARNING,
    LANE_STRATEGY_FINDING,
    OPS_FINDING_LANE_REGISTRY,
    SCHEDULING_ROLLUP_TITLE,
    append_scheduling_rollup_finding,
    apply_lane_to_finding,
    count_actionable_findings,
    finalize_ops_findings,
    finding_suppressed_by_scheduling_rollup,
    github_actions_job_should_fail,
    is_observe_only_finding,
    resolve_lane,
    rollup_closes_short_findings,
    rollup_closes_stale_findings,
)
from value_investor.ops_monitor import OpsFinding, _overall_status, collect_ops_findings

# Committed ops_status snapshot: expected lane for each warn/fail title (refresh when titles change).
REPORT_WARN_FAIL_LANES: dict[str, str] = {
    "CI pytest shard load imbalanced": LANE_OPS_WARNING,
    "Committed dashboard data invariants failed": LANE_OPS_WARNING,
    "FTSE decision-input utilization gap": LANE_STRATEGY_FINDING,
    "Longer holds beat live exit buffer in replay": LANE_STRATEGY_FINDING,
    "Vendor per-share rows on latest fiscal year (observe)": LANE_STRATEGY_FINDING,
    "Gate fields missing on newly reported fiscal year (holdings / buy tier)": LANE_STRATEGY_FINDING,
    "Annual EPS missing on latest fiscal year (holdings / buy tier)": LANE_STRATEGY_FINDING,
    "Source hosts blocking cloud fetches": LANE_OPS_WARNING,
    "Sector headwind gate price chart coverage gap": LANE_OPS_WARNING,
    "Sector headwind gate coverage gap": LANE_STRATEGY_FINDING,
    "Ops monitor check crashed": LANE_OPS_WARNING,
    "Data pillar stalled name trace": LANE_STRATEGY_FINDING,
    "Strategy book memo-ranking shadow stale": LANE_OPS_WARNING,
    "Strategy book closes stale": LANE_OPS_WARNING,
    "Strategy book memo-ranking memo pass cut short": LANE_OPS_WARNING,
    "Strategy book memo-ranking readout (observe)": LANE_STRATEGY_FINDING,
    "Two-lot retention beats full exit in replay": LANE_STRATEGY_FINDING,
    "SEC filed FCF diverges from Yahoo basis on US buy-tier": LANE_STRATEGY_FINDING,
    "SEC filing_aligned twin would change reconcile_fcf policy on US buy-tier": LANE_STRATEGY_FINDING,
    "UI state reconciliation drift": LANE_OPS_WARNING,
    "GHA failure needs Daily-hub triage": LANE_OPS_WARNING,
    "Data self-heal needs a human": LANE_OPS_WARNING,
    "Scheduled run lost to push race": LANE_OPS_WARNING,
    "Deferred idea triggers met": LANE_STRATEGY_FINDING,
    "Deferred idea triggers name frozen books": LANE_STRATEGY_FINDING,
    "Recent workflow failure: CI main nightly": LANE_OPS_WARNING,
    "Recent workflow failure: FTSE Ingest Loop": LANE_OPS_WARNING,
    "Recent workflow failure: FTSE Ops Monitor": LANE_OPS_WARNING,
    "Recent workflow failure: Universe filing archive pack": LANE_OPS_WARNING,
    "Workflow overdue: CI committed data invariants": LANE_OPS_WARNING,
    "Workflow overdue: CI main nightly": LANE_OPS_WARNING,
    "Parked engineering tasks need manual review": LANE_OPS_WARNING,
    "Engineering PR CI not green": LANE_OPS_WARNING,
    "Engineering PR CI heal exhausted": LANE_OPS_WARNING,
    "Overnight auto-review": LANE_OPS_WARNING,
    SCHEDULING_ROLLUP_TITLE: LANE_OPS_WARNING,
    "cron-job.org quota": LANE_OPS_WARNING,
    "cron-job.org import jobId map incomplete": LANE_OPS_WARNING,
}


@pytest.mark.parametrize(
    ("title", "category", "severity", "expected"),
    [
        ("Ops monitor check crashed", "ops", "warn", LANE_OPS_WARNING),
        ("Overnight auto-review", "ops", "fail", LANE_OPS_WARNING),
        ("Data self-heal finding families", "ops", "info", LANE_STRATEGY_FINDING),
        ("FTSE decision-input utilization gap", "ingest", "warn", LANE_STRATEGY_FINDING),
        ("Source hosts blocking cloud fetches", "ingest", "warn", LANE_OPS_WARNING),
        ("Ingest post-run review", "ingest", "info", LANE_STRATEGY_FINDING),
        ("Longer holds beat live exit buffer in replay", "paper", "warn", LANE_STRATEGY_FINDING),
        ("Sector headwind gate price chart coverage gap", "research", "warn", LANE_OPS_WARNING),
        ("Strategy book observe refreshed", "research", "info", LANE_STRATEGY_FINDING),
        ("Recent workflow failure: CI main nightly", "workflows", "warn", LANE_OPS_WARNING),
        ("GHA failure needs Daily-hub triage", "workflows", "warn", LANE_OPS_WARNING),
        ("Committed dashboard data invariants failed", "artifacts", "warn", LANE_OPS_WARNING),
        (CLOSES_SHORT_TITLE, "research", "info", LANE_STRATEGY_FINDING),
    ],
)
def test_registry_and_defaults_map_known_titles(
    title: str, category: str, severity: str, expected: str
) -> None:
    assert resolve_lane(title=title, category=category, severity=severity) == expected
    if title in OPS_FINDING_LANE_REGISTRY:
        assert OPS_FINDING_LANE_REGISTRY[title] == expected


def test_unknown_research_warn_defaults_ops_warning() -> None:
    assert (
        resolve_lane(
            title="Brand new ingest regression detector",
            category="research",
            severity="warn",
        )
        == LANE_OPS_WARNING
    )


def test_unknown_paper_warn_keeps_strategy_category_default() -> None:
    assert (
        resolve_lane(
            title="Brand new replay counterfactual",
            category="paper",
            severity="warn",
        )
        == LANE_STRATEGY_FINDING
    )


def test_apply_lane_preserves_explicit_lane() -> None:
    row = OpsFinding(
        severity="warn",
        category="research",
        title="Sector headwind gate coverage gap",
        summary="observe",
        auto_fixable=False,
        lane=LANE_OPS_WARNING,
    )
    apply_lane_to_finding(row)
    assert row.lane == LANE_OPS_WARNING


def test_rollup_closes_stale_merges_per_market_rows() -> None:
    def row(market: str, *, fixed: bool = False) -> OpsFinding:
        return OpsFinding(
            severity="warn",
            category="research",
            title=CLOSES_STALE_TITLE,
            summary=f"{market}: 4 of 10 buy-tier names are more than one session behind. First tickers: AAA.",
            auto_fixable=True,
            fixed=fixed,
        )

    merged = rollup_closes_stale_findings([row("smi"), row("dax"), row("atx")])
    stale = [r for r in merged if r.title == CLOSES_STALE_TITLE]
    assert len(stale) == 1
    assert stale[0].auto_fixable is True
    assert "smi" in stale[0].summary and "dax" in stale[0].summary


def test_scheduling_rollup_and_email_suppression() -> None:
    findings = [
        OpsFinding(
            severity="warn",
            category="workflows",
            title="Workflow overdue: Trading 212 catalogue refresh",
            summary="late",
            auto_fixable=False,
        ),
        OpsFinding(
            severity="warn",
            category="workflows",
            title="cron-job.org import jobId map incomplete",
            summary="16 spec keys in pending_keys",
            auto_fixable=False,
        ),
    ]
    finalized = finalize_ops_findings(findings)
    rollup = [r for r in finalized if r.title == SCHEDULING_ROLLUP_TITLE]
    assert len(rollup) == 1
    assert rollup[0].severity in {"warn", "fail"}
    assert finding_suppressed_by_scheduling_rollup(finalized[0], finalized)
    assert count_actionable_findings(finalized) >= 1


def test_observe_only_replay_findings() -> None:
    row = OpsFinding(
        severity="warn",
        category="paper",
        title="Longer holds beat live exit buffer in replay",
        summary="median edge +0.02",
        auto_fixable=False,
    )
    finalized = finalize_ops_findings([row])
    assert finalized[0].observe_only is True
    assert is_observe_only_finding(finalized[0])


def test_rollup_closes_short_merges_per_market_rows() -> None:
    def row(market: str, *, fixed: bool = False) -> OpsFinding:
        return OpsFinding(
            severity="info",
            category="research",
            title=CLOSES_SHORT_TITLE,
            summary=f"{market}: 2 of 10 buy-tier charts end before 2026-12-24. First tickers: AAA.",
            auto_fixable=False,
            fixed=fixed,
        )

    merged = rollup_closes_short_findings([row("aim"), row("dax", fixed=True), row("smi")])
    short = [r for r in merged if r.title == CLOSES_SHORT_TITLE]
    assert len(short) == 1
    assert short[0].fixed is False
    assert "aim" in short[0].summary and "dax" in short[0].summary

    all_fixed = rollup_closes_short_findings([row("aim", fixed=True), row("dax", fixed=True)])
    short2 = [r for r in all_fixed if r.title == CLOSES_SHORT_TITLE]
    assert short2[0].fixed is True


def test_github_actions_job_should_fail_ops_warning_only() -> None:
    findings = [
        OpsFinding(
            severity="warn",
            category="ops",
            title="Data self-heal needs a human",
            summary="human",
            lane=LANE_OPS_WARNING,
        ),
        OpsFinding(
            severity="fail",
            category="paper",
            title="Longer holds beat live exit buffer in replay",
            summary="observe",
            lane=LANE_STRATEGY_FINDING,
        ),
    ]
    assert github_actions_job_should_fail(findings) is False

    findings[0] = OpsFinding(
        severity="fail",
        category="workflows",
        title="Recent workflow failure: FTSE Ops Monitor",
        summary="run failed",
        lane=LANE_OPS_WARNING,
    )
    assert github_actions_job_should_fail([findings[0]]) is True


def test_overall_status_ignores_strategy_lane_warns() -> None:
    findings = [
        OpsFinding(
            severity="fail",
            category="ops",
            title="Overnight auto-review",
            summary="gha",
            lane=LANE_OPS_WARNING,
        ),
        OpsFinding(
            severity="warn",
            category="research",
            title="Vendor per-share rows on latest fiscal year (observe)",
            summary="observe",
            lane=LANE_STRATEGY_FINDING,
        ),
    ]
    assert _overall_status(findings) == "fail"
    strategy_only = [findings[1]]
    assert _overall_status(strategy_only) == "ok"


def test_collect_ops_findings_assigns_lane_on_every_row() -> None:
    """Lane assignment runs inside collect; spot-check without running every check."""
    sample = [
        OpsFinding(
            severity="warn",
            category="research",
            title="FTSE decision-input utilization gap",
            summary="observe",
            auto_fixable=False,
        ),
        OpsFinding(
            severity="warn",
            category="ops",
            title="Ops monitor check crashed",
            summary="x",
            auto_fixable=False,
        ),
    ]

    finalized = finalize_ops_findings(sample)
    for row in finalized:
        assert row.lane in {LANE_OPS_WARNING, LANE_STRATEGY_FINDING}, row.title

    with (
        patch("value_investor.ops_monitor._guarded_check", return_value=[]),
        patch("value_investor.ops_monitor._guarded_check_observe_freeze", return_value=[]),
        patch(
            "value_investor.ops_monitor.check_engineering_queue",
            return_value=([], {"open_count": 0}),
        ),
        patch("value_investor.ops_monitor.check_engineering_sync", return_value=([], {})),
        patch("value_investor.ops_monitor.check_automation_waste", return_value=[]),
        patch(
            "value_investor.ops_monitor.check_workflow_freshness",
            return_value=([], []),
        ),
        patch("value_investor.ops_monitor.recent_workflow_failures", return_value=[]),
    ):
        findings, _, _ = collect_ops_findings(open_prs=[], repo=None, token=None)
    for row in findings:
        assert row.lane in {LANE_OPS_WARNING, LANE_STRATEGY_FINDING}, row.title


def test_committed_ops_status_json_has_lane_on_every_finding() -> None:
    path = Path("docs/data/ops_status.json")
    if not path.is_file():
        pytest.skip("no committed ops status in checkout")
    errors = check_path(path)
    assert not errors, errors


def test_committed_ops_status_warn_fail_match_classification_report() -> None:
    path = Path("docs/data/ops_status.json")
    if not path.is_file():
        pytest.skip("no committed ops status in checkout")
    data = json.loads(path.read_text(encoding="utf-8"))
    for row in data.get("findings") or []:
        if not isinstance(row, dict):
            continue
        severity = str(row.get("severity") or "")
        if severity not in {"warn", "fail"}:
            continue
        title = str(row.get("title") or "")
        category = str(row.get("category") or "")
        resolved = resolve_lane(title=title, category=category, severity=severity)
        if title in REPORT_WARN_FAIL_LANES:
            assert resolved == REPORT_WARN_FAIL_LANES[title], title
        assert row.get("lane") == resolved, title


def test_ops_status_emitter_constants_registered_in_lane_registry() -> None:
    """New stable emitter titles must be listed in ops_status_emitters and lane registry."""
    from value_investor.ops_finding_lanes import title_covered_by_lane_registry
    from value_investor.ops_status_emitters import OPS_STATUS_EMITTER_CONSTANTS

    missing: list[str] = []
    for mod_name, attr in OPS_STATUS_EMITTER_CONSTANTS:
        mod = importlib.import_module(mod_name)
        title = getattr(mod, attr)
        if not title_covered_by_lane_registry(title):
            missing.append(f"{title!r} ({mod_name}.{attr})")
    assert not missing, (
        "Register each emitter title in OPS_FINDING_LANE_REGISTRY "
        "(or a title_prefix rule) in src/value_investor/ops_finding_lanes.py: " + "; ".join(missing)
    )


def test_write_ops_status_json_stamps_lane_on_every_finding(tmp_path: Path) -> None:
    from value_investor.ops_status_store import write_ops_status_json
    from value_investor.storage import read_json

    path = tmp_path / "ops_status.json"
    write_ops_status_json(
        path,
        {
            "run_at": "2026-12-27T00:00:00+00:00",
            "overall": "warn",
            "findings": [
                {
                    "severity": "warn",
                    "category": "ops",
                    "title": "Overnight auto-review",
                    "summary": "x",
                    "auto_fixable": False,
                },
                {
                    "severity": "warn",
                    "category": "research",
                    "title": "Brand new ingest regression detector",
                    "summary": "y",
                    "auto_fixable": False,
                },
            ],
        },
    )
    data = read_json(path)
    for row in data["findings"]:
        assert row.get("lane") in {LANE_OPS_WARNING, LANE_STRATEGY_FINDING}, row


def test_finalize_ops_findings_idempotent_lane() -> None:
    rows = [
        OpsFinding(
            severity="warn",
            category="workflows",
            title="GHA failure needs Daily-hub triage",
            summary="x",
            auto_fixable=False,
        )
    ]
    out = finalize_ops_findings(rows)
    assert out[0].lane == LANE_OPS_WARNING


def test_scheduling_rollup_warn_when_ingest_open_without_cron_pending() -> None:
    """With a complete jobId map, ingest-only scheduling rollup stays warn (GHA exit 0)."""
    with patch(
        "value_investor.ops_finding_lanes._ingest_schedule_bits",
        return_value=(16, 102, ["ingest-loop.yml: 1 lost"]),
    ):
        rolled = append_scheduling_rollup_finding([])
    rollup = [r for r in rolled if r.title == SCHEDULING_ROLLUP_TITLE]
    assert len(rollup) == 1
    assert rollup[0].severity == "warn"


def test_scheduling_rollup_fail_when_ingest_open_and_cron_pending_warn() -> None:
    findings = [
        OpsFinding(
            severity="warn",
            category="workflows",
            title="cron-job.org quota",
            summary="1 spec key(s) in pending_keys lack committed jobIds (ci-data-invariants).",
            auto_fixable=False,
        ),
    ]
    with patch(
        "value_investor.ops_finding_lanes._ingest_schedule_bits",
        return_value=(16, 102, ["ingest-loop.yml: 1 lost"]),
    ):
        rolled = append_scheduling_rollup_finding(findings)
    rollup = [r for r in rolled if r.title == SCHEDULING_ROLLUP_TITLE]
    assert rollup[0].severity == "fail"
