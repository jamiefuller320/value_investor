#!/usr/bin/env bash
# Commit ops-monitor artifacts onto latest origin/main with push retry.
#
# Status files always overlay (this job owns them). Queue / health / backtest
# files overlay only when origin/main has not changed them since checkout, so a
# raced engineering-queue or ingest commit is not clobbered.
#
# Thin wrapper around scripts/gha_commit_artifacts.sh (L348 shared helper).
#
# Usage: bash scripts/gha_commit_ops_monitor.sh
# Env:  GHA_COMMIT_ATTEMPTS (default 5)
#    GHA_COMMIT_SLEEP_BASE (default 3)

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

export GHA_COMMIT_OWNED="${GHA_COMMIT_OWNED:-docs/data/ops_status.json docs/data/ops_monitor_log.json docs/data/workflow_run_health_hub.json docs/data/gate_history docs/data/agent_usage docs/data/agent_usage_cost_backfill.json docs/data/agent_usage_weekly.json}"
export GHA_COMMIT_OPTIONAL="${GHA_COMMIT_OPTIONAL:-docs/data/engineering_tasks.json docs/data/ingest_health_log.json docs/data/backtest_health.json docs/data/screen_premise_backtest.json docs/data/screen_premise_dividend_cache.json docs/data/historical_screen_replay.json docs/data/post_hsr_policy.json docs/data/project_traffic_digest.json docs/data/project_traffic_digest.md docs/data/pr_fix_occasions.json docs/data/queue_health.json docs/data/observe_utilization.json docs/data/lifecycle_maturity_trajectory.json docs/data/lifecycle_board.json docs/data/sealed_lifecycle.json docs/data/human_tasks_board.json docs/data/human_task_acks.json docs/data/buy_tier_flip_lag.json docs/data/decision_input_inventory.json docs/data/library_decision_input_inventory.json docs/data/catalogue_decision_input_inventory.json docs/data/catalogue_sector_labels.json docs/data/p1_first_run_pin.json docs/data/universe_filing_archive_miss_rate.json docs/data/universe_filing_archive_status.json docs/data/shard_nav_fx_warp.json docs/data/combined_tagged_learning.json docs/data/track_statistics.json docs/data/total_return_view.json docs/data/hold_period_counterfactual.json docs/data/post_sell_cue_digest.json docs/data/post_sale_review_queue.json docs/data/post_sale_review_labels.json docs/data/strategy_book_review_queue.json docs/data/strategy_book_review_pack.json docs/ops/strategy-book-version-review-*-pack.generated.md docs/data/strategy_book_post_sale_notes.json docs/data/strategy_book_post_exit_counterfactual.json docs/data/strategy_book_memo_calls.json docs/data/strategy_book_memo_calls_ledger.jsonl docs/data/strategy_book_review_labels.json docs/data/entry_blind_review_queue.json docs/data/entry_blind_review_labels.json docs/data/entry_news_polarity.json docs/data/entry_revisit_review_queue.json docs/data/entry_revisit_review_labels.json docs/data/parallel_timing_lenses.json docs/data/cue_consumer_mft_observe.json docs/data/cue_consumer_mft_registration.json docs/data/cue_consumer_mft_start_gate.json docs/data/operating_decline_gate.json docs/data/sector_headwind_gate.json docs/data/sector_label_history.jsonl docs/data/strategy_book_memo_log.jsonl docs/data/strategy_book_memo_job.json docs/data/n200_tech_timing_observe.json docs/data/n200_tech_timing_registration.json docs/data/n201_value_mom_observe.json docs/data/n201_value_mom_registration.json docs/data/n210_ai_judgment_observe.json docs/data/n210_ai_judgment_registration.json docs/data/n206_plain_ey_observe.json docs/data/n206_plain_ey_registration.json docs/data/n215_technical_veto_observe.json docs/data/n215_technical_veto_registration.json docs/data/n215_reentry_observe.json docs/data/n215_reentry_registration.json docs/data/b3_scoreboard_epoch_registration.json docs/data/two_lot_replay.json docs/data/assessment_scoreboard.json docs/data/paper_halt.json docs/data/deferred_trigger_check.json docs/data/sec_companyfacts_coverage.json docs/data/sec_filing_aligned_twin.json docs/data/hkex_direct_coverage.json docs/data/amf_direct_coverage.json docs/data/cision_direct_coverage.json docs/data/ui_state_reconciliation.json docs/data/daily_focus.json docs/data/daily_focus_acks.json docs/data/daily_discuss_inbox.json docs/data/daily_hub_history.json docs/data/project_daily_seed.json docs/data/gha_failure_triage.json docs/data/self_heal_log.json docs/data/overnight_gha_snapshot.json docs/data/morning_digest.json docs/data/overnight_review_actions.json docs/data/overnight_review_policy.json docs/data/daily_hub_relevance.json docs/data/ops_weekly_digest.json docs/data/ingest_occupancy.json docs/data/ingest_post_run_review.json docs/data/source_host_health.json docs/data/source_allowlist_reachability.json docs/data/complete_names.json docs/data/complete_names_stalled_trace.json docs/data/workflow_run_health.json docs/data/workflow_run_health_hub.json docs/data/meta_workflow_health.json }"
# Memo files the strategy-book memo job wrote this run (research/<ticker>/,
# not sources/). Without them a paid memo is logged but lost with the runner.
MEMO_WRITTEN="$(python3 - <<'PY' 2>/dev/null || true
import json
try:
    with open("docs/data/strategy_book_memo_job.json", encoding="utf-8") as handle:
        paths = json.load(handle).get("written_paths") or []
except (OSError, ValueError):
    paths = []
print("\n".join(str(p) for p in paths if str(p).startswith("docs/data/") and "/research/" in str(p)))
PY
)"
if [ -n "$MEMO_WRITTEN" ]; then
  GHA_COMMIT_OWNED="${GHA_COMMIT_OWNED}
${MEMO_WRITTEN}"
fi

export COMMIT_MESSAGE="${COMMIT_MESSAGE:-chore: ops monitor [skip ci]}"
export GHA_COMMIT_LABEL="${GHA_COMMIT_LABEL:-Ops monitor}"

exec bash "$SCRIPT_DIR/gha_commit_artifacts.sh"
