CHURN SUMMARY
Across the four active churn_health books, hold-buffer guards are behaving cleanly on flip and duplicate-day risk: every track shows `adjacent_flip_count` 0, `last_run.duplicate_day_skip` false, empty `exit_streak` and `reentry_cooldown`, and `buffered_holdings` 0 with `buffer_holds_planned` 0 on the latest pass (0 trades each). Lifetime cost drag still concentrates on the primary assessment book (`ai_judgment_matched30_fair` `cost_drag` 0.0176 vs control `buy_tier_matched30_fair` 0.0122), and the 7d buffered-hold replay only weakly separates screens=1 vs 2 (primary `trade_count_delta_lower_minus_higher` 2 and `cost_drag_delta_lower_minus_higher` 0.0002; control tie at 0 on both deltas). That panel is thin (`log_entries_in_window` 5, `log_entries_replayed` 5 per matched-30 book), so week-on-week improvement in drag cannot be claimed from guards alone. The single biggest operational learning gap is evidence depth: `learning_track_epoch_datum.summary` reports `tracks_benchmark_span_ready` 0, `tracks_with_post_apply_trades` 0, and `all_benchmark_spans_insufficient` true, while matched-30 `exit_shadow` still has `closed_count` 0 on primary and control—so neither epoch NAV nor post-exit verdicts can yet discipline guard or knob choices.

PER-TRACK DIAGNOSIS
- **ai_judgment_matched30_fair** (primary): `decision_review.cost_drag` 0.0176, `trade_count` 118, `total_costs` 17.62; guards `exit_confirm_screens` 2, `reentry_cooldown_screens` 1, `min_rebalance_notional_gbp` 10.0. `rebalance_state`: empty `exit_streak` and `reentry_cooldown`, `buffered_holdings` 0. Last run: `trade_count` 0, `duplicate_day_skip` false, `buffer_holds_planned` 0, `reentry_skips_planned` 0, note “Rebalanced after open settle (0 trade(s)).” 7d: `total` 31 (buys 20, sells 2, trims 9, `full_exits` 2), `adjacent_flip_count` 0. Buffered-hold (`churn_context`: `full_exits_in_window` 2): screens 1 vs 2 → `trade_count_delta_lower_minus_higher` 2, `cost_drag_delta_lower_minus_higher` 0.0002, `return_delta_lower_minus_higher` −0.0003; logged `exit_confirm_screens` 2. `learning_tracks_review`: `excess_after_costs` −0.0105, `verdict` underperforming, `applied` false. Epoch datum: `post_apply_trade_count` 0, `benchmark_span_available` false, `enough_epoch_history` false.

- **buy_tier_matched30_fair** (control): `cost_drag` 0.0122, `trade_count` 110, `total_costs` 12.19; same guard triple (2 / 1 / 10.0). Empty streak/cooldown, `buffered_holdings` 0; last run 0 trades, no duplicate-day skip, no planned buffer/reentry skips. 7d: `total` 22 (buys 11, sells 11, `full_exits` 11), `adjacent_flip_count` 0. Buffered-hold (`full_exits_in_window` 11): `trade_count_delta_lower_minus_higher` 0, `cost_drag_delta_lower_minus_higher` 0.0, `return_delta_lower_minus_higher` 0.0021 (screens=1 higher simulated return in replay, not extra trades). `excess_after_costs` −0.0035 (less negative than primary). Epoch datum: same insufficient benchmark span and zero post-apply trades.

- **buy_tier_level** (Suite B running twin): `cost_drag` 0.0095, `trade_count` 162, `total_costs` 9.53; guards 2 / 1 / 10.0. No active buffer state; last run 0 trades, `duplicate_day_skip` false. 7d: `total` 10 (buys 6, sells 3, trims 1, `full_exits` 3), `adjacent_flip_count` 0. Not in `buffered_hold_counterfactual.tracks` (7d panel is matched-30 only). `excess_after_costs` 0.0323 on price basis; significance_gate `periods` 0 vs need 20 for FTAL.L proposals.

- **buy_tier_level_dca** (DCA running twin): `cost_drag` 0.0071, `trade_count` 226, `total_costs` 17.78; guards 2 / 1 / 10.0. Empty buffer/cooldown; last run 0 trades, no duplicate-day skip. 7d: `total` 13 (buys 9, sells 4, `full_exits` 4), `adjacent_flip_count` 0. Absent from 7d buffered-hold counterfactual. Higher lifetime `trade_count` than matched-30 books; epoch/benchmark panel same as peers (not ready).

PROPOSED EXPERIMENTS
1. [paper_churn] Re-run buffered-hold on `ai_judgment_matched30_fair` and `buy_tier_matched30_fair` with `--lookback-days 28` and `--exit-confirm-variants 1,2` — test whether the current 7d split (`trade_count_delta_lower_minus_higher` 2, `cost_drag_delta_lower_minus_higher` 0.0002 on five replayed passes) persists before any hand-edit to `exit_confirm_screens` in track config. **Task:** `plr-20261214-01`.

2. [paper_churn] Extend buffered-hold to `buy_tier_level` and `buy_tier_level_dca` with variants 1,2 and 28-day lookback — quantify screens=1 vs 2 on lifetime `trade_count` 162 / 226 books missing from this week’s 7d counterfactual, including `buy_tier_level_dca`’s 13 trades in 7d. **Task:** `plr-20261214-02`.

3. [monitoring] Cross-read matched-30 `exit_shadow` cohorts (control `open_count` 40 vs primary 20; both `closed_count` 0) with buffered-hold `full_exits_in_window` (11 control, 2 primary) — establish exit-kind mix and cohort thickness before guard retune while shadows stay all-open. **Task:** `plr-20261214-03`.

DEFER
- Decision-review `--apply`, auto knob promotion, or any live mutation of `exit_confirm_screens`, `reentry_cooldown_screens`, or `min_rebalance_notional_gbp` while `guardrails.no_decision_review_apply` and counterfactual `observe_only` remain in force.

- Knob or guard changes justified by `learning_track_epoch_datum` or FTAL.L proposal basis until `tracks_benchmark_span_ready` > 0 and `post_apply_trade_count` ≥ 1 per policy note (`all_benchmark_spans_insufficient` true today).

- Guard retune driven by matched-30 `exit_shadow` until `closed_count` > 0 on primary/control (still 0 in payload).

- Full pre-logging archive replay for guard P&L (counterfactual `limitations` cite L111); not a substitute for the logged-pass replays above.

- Live capital cutover and disabling weekly observe-only `paper_learning_review` / learning_director gates until owner policy explicitly allows.

- Re-opening cancelled N58/N59 knob-retune, notional-floor probes, or calibrated-replay rows (explicitly out of scope for this synthesis).
