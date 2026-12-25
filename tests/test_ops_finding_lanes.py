"""Ops-monitor finding lanes (ops_warning vs strategy_finding)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from value_investor.committed_data_json import check_path
from value_investor.ops_finding_lanes import (
    CLOSES_SHORT_TITLE,
    LANE_OPS_WARNING,
    LANE_STRATEGY_FINDING,
    OPS_FINDING_LANE_REGISTRY,
    finalize_ops_findings,
    resolve_lane,
    rollup_closes_short_findings,
)
from unittest.mock import patch

from value_investor.ops_monitor import OpsFinding, collect_ops_findings


@pytest.mark.parametrize(
    ("title", "category", "expected"),
    [
        ("Ops monitor check crashed", "ops", LANE_OPS_WARNING),
        ("Overnight auto-review", "ops", LANE_OPS_WARNING),
        ("Data self-heal finding families", "ops", LANE_STRATEGY_FINDING),
        ("FTSE decision-input utilization gap", "ingest", LANE_STRATEGY_FINDING),
        ("Source hosts blocking cloud fetches", "ingest", LANE_OPS_WARNING),
        ("Ingest post-run review", "ingest", LANE_STRATEGY_FINDING),
        ("Longer holds beat live exit buffer in replay", "paper", LANE_STRATEGY_FINDING),
        ("Sector headwind gate price chart coverage gap", "research", LANE_OPS_WARNING),
        ("Strategy book observe refreshed", "research", LANE_STRATEGY_FINDING),
        ("Recent workflow failure: CI main nightly", "workflows", LANE_OPS_WARNING),
        ("GHA failure needs Daily-hub triage", "workflows", LANE_OPS_WARNING),
        ("Committed dashboard data invariants failed", "artifacts", LANE_OPS_WARNING),
        (CLOSES_SHORT_TITLE, "research", LANE_STRATEGY_FINDING),
    ],
)
def test_registry_and_defaults_map_known_titles(title: str, category: str, expected: str) -> None:
    assert resolve_lane(title=title, category=category) == expected
    if title in OPS_FINDING_LANE_REGISTRY:
        assert OPS_FINDING_LANE_REGISTRY[title] == expected


def test_rollup_closes_short_merges_per_market_rows() -> None:
    def row(market: str) -> OpsFinding:
        return OpsFinding(
            severity="info",
            category="research",
            title=CLOSES_SHORT_TITLE,
            summary=f"{market}: 2 of 10 buy-tier charts end before 2026-12-24. First tickers: AAA.",
            auto_fixable=False,
        )

    merged = rollup_closes_short_findings([row("aim"), row("dax"), row("smi")])
    short = [r for r in merged if r.title == CLOSES_SHORT_TITLE]
    assert len(short) == 1
    assert "aim" in short[0].summary and "dax" in short[0].summary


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