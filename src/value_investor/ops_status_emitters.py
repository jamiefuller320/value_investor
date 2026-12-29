"""Stable exact titles emitted into ``ops_status.json``.

When adding a new ops-monitor emitter with a fixed ``title`` string, register the
module constant here and add the title to ``OPS_FINDING_LANE_REGISTRY`` in
``ops_finding_lanes.py``. Prefix/dynamic titles (e.g. ``Recent workflow failure:``…)
are excluded.
"""

from __future__ import annotations

# (importable module, attribute name exporting the stable title string)
OPS_STATUS_EMITTER_CONSTANTS: tuple[tuple[str, str], ...] = (
    ("value_investor.overnight_auto_review", "FINDING_TITLE"),
    ("value_investor.source_allowlist_reachability", "TITLE"),
    ("value_investor.source_allowlist_reachability", "TITLE_FAILED"),
    ("value_investor.source_allowlist_reachability", "TITLE_REPAIRS_QUEUED"),
    ("value_investor.gha_failure_triage", "FINDING_TITLE"),
    ("value_investor.committed_data_invariants", "COMMITTED_DATA_INVARIANTS_OPS_TITLE"),
    ("value_investor.committed_artifact_pairs", "COMMITTED_ARTIFACT_PAIR_DRIFT_OPS_TITLE"),
    ("value_investor.workflow_run_health", "NIGHTLY_CI_RED_ON_MAIN_TITLE"),
    ("value_investor.complete_names_stalled_trace", "FINDING_TITLE"),
    ("value_investor.hold_period_counterfactual", "FINDING_TITLE"),
    ("value_investor.two_lot_replay", "FINDING_TITLE"),
    ("value_investor.two_lot_tactical_timing", "FINDING_TITLE"),
    ("value_investor.sector_headwind_gate", "COVERAGE_GAP_TITLE"),
    ("value_investor.sector_headwind_gate", "PRICE_CHART_COVERAGE_GAP_TITLE"),
    ("value_investor.strategy_book_forward", "TITLE_CLOSES_STALE"),
    ("value_investor.strategy_book_forward", "TITLE_CLOSES_SHORT"),
    ("value_investor.ops_finding_lanes", "SCHEDULING_ROLLUP_TITLE"),
    ("value_investor.strategy_book_memo_ranking_shadow", "TITLE_STALE"),
    ("value_investor.strategy_book_memo_ranking_shadow", "TITLE_MEMO_PASS_CUT_SHORT"),
    ("value_investor.strategy_book_memo_ranking_shadow", "TITLE_READOUT"),
    ("value_investor.memo_cited_sources", "TITLE_GAPS"),
    ("value_investor.memo_cited_sources", "TITLE_OK"),
    ("value_investor.ui_state_reconciliation", "FINDING_TITLE"),
    ("value_investor.daily_hub_attention", "PARKED_ENG_FINDING_TITLE"),
    ("value_investor.deferred_triggers", "MET_TITLE"),
    ("value_investor.deferred_triggers", "FROZEN_TITLE"),
    ("value_investor.observe_utilization", "DECISION_INPUT_FINDING_TITLE"),
    ("value_investor.automation_waste", "FINDING_TITLE_ENG_AGENT_REBURN"),
    ("value_investor.automation_waste", "FINDING_TITLE_CURSOR_WORKFLOW_LOOP"),
)

__all__ = ["OPS_STATUS_EMITTER_CONSTANTS"]
