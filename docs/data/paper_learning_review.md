CHURN SUMMARY
Over the seven-day churn panel (as of 2026-11-27), all four active books report `trades_last_7d.total` 0, `adjacent_flip_count` 0, and `duplicate_day_skip` false on the last run, so short-window flip and duplicate-day churn cannot be judged from fresh activity. Hold-buffer guards are live everywhere (`exit_confirm_screens` 2, `reentry_cooldown_screens` 1, `min_rebalance_notional_gbp` 10.0) with empty `exit_streak` / `reentry_cooldown` and `buffered_holdings` 0, while `last_run.buffer_holds_planned` is 5–6 and `acted` is false (“waiting for open settle”). Lifetime `decision_review.cost_drag` remains highest on the primary matched-30 book (`ai_judgment_matched30_fair` 0.0111, `trade_count` 71) versus the control (`buy_tier_matched30_fair` 0.0098, 82 trades); the 7-day buffered-hold replay shows `trade_count_delta_lower_minus_higher` 0 and `cost_drag_delta_lower_minus_higher` 0.0 for both matched-30 tracks with only one `log_entries_replayed`, so guard benefit at screens 1 vs 2 is not observable in this window. The largest operational learning gap is evidence depth: `learning_track_epoch_datum.summary` has `tracks_benchmark_span_ready` 0, `all_benchmark_spans_insufficient` true, significance gates at 0 FTAL.L periods (need 20), and exit_shadow `closed_count` 0 on active books—churn and guard tuning lack closed exits, epoch marks, and multi-pass replay.

PER-TRACK DIAGNOSIS
- **ai_judgment_matched30_fair** (primary): `cost_drag` 0.0111, `total_costs` 11.14, `trade_count` 71; guards `exit_confirm_screens` 2, `reentry_cooldown_screens` 1, `min_rebalance_notional_gbp` 10.0. `rebalance_state`: empty `exit_streak` / `reentry_cooldown`, `buffered_holdings` 0. Last run: `trade_count` 0, `duplicate_day_skip` false, `buffer_holds_planned` 5, `reentry_skips_planned` 0. `trades_last_7d`: total 0, `adjacent_flip_count` 0, `adjacent_side_flips` []. Buffered-hold (7d): `full_exits_in_window` 0, `log_entries_in_window` 1; comparison `trade_count_delta_lower_minus_higher` 0, `cost_drag_delta_lower_minus_higher` 0.0, `logged_exit_confirm_screens` 2; variants 1 and 2 both `simulated_trade_count` 0 on the single replayed pass.

- **buy_tier_matched30_fair** (control): `cost_drag` 0.0098, `total_costs` 9.78, `trade_count` 82; same guard triple as primary. `rebalance_state`: empty streaks/cooldown, `buffered_holdings` 0. Last run: `trade_count` 0, `duplicate_day_skip` false, `buffer_holds_planned` 6. `trades_last_7d`: total 0, `adjacent_flip_count` 0. Buffered-hold: same zero deltas as primary (`trade_count_delta_lower_minus_higher` 0, `cost_drag_delta_lower_minus_higher` 0.0), `log_entries_in_window` 1, `used_screen_buy_tier_pool` true on variants.

- **buy_tier_level** (running twin): `cost_drag` 0.0089, `total_costs` 8.94, `trade_count` 145; guards 2/1/10.0. `rebalance_state` clear; last run `buffer_holds_planned` 5, no trades. `trades_last_7d` all zeros, no adjacent flips. Not in `buffered_hold_counterfactual.tracks` for this payload (matched-30 only).

- **buy_tier_level_dca** (running twin): `cost_drag` 0.0067, `total_costs` 13.48, `trade_count` 179; same guards. Last run `buffer_holds_planned` 6; 7d trade stats zero; no buffered-hold block in payload for this track.

- **learning_tracks_review** (cross-cut): primary `excess_after_costs` 0.016 vs control 0.0253 (`beat_control` false); all reviewed tracks `applied` false, empty `proposed_changes`; churn `alerts` [].

PROPOSED EXPERIMENTS
1. [paper_churn] Re-run buffered-hold on `ai_judgment_matched30_fair` and `buy_tier_matched30_fair` with `--lookback-days 28` and `--exit-confirm-variants 1,2` — expected learning value: see whether the current 7d tie (`trade_count_delta_lower_minus_higher` 0, `cost_drag_delta_lower_minus_higher` 0.0 with one replayed pass) holds over more logged passes before hand-editing guard fields in `output/paper_automation/*/config.json`. **Task:** `plr-20261122-02` (same intent as `plr-20261108-02`).

2. [paper_churn] Extend `ftse-rebalance-log buffered-hold` to `buy_tier_level` and `buy_tier_level_dca` with variants 1,2 and 28-day lookback — expected learning value: test whether high lifetime churn (145 / 179 trades) shows any screens=1 vs 2 separation on books absent from this week’s 7d counterfactual panel. **Task:** `plr-20261122-01` (`plr-20261108-01`).

3. [monitoring] Cross-read matched-30 `exit_shadow` open cohorts (control `open_count` 26 vs primary `open_count` 9; both `closed_count` 0) with churn replay `full_exits_in_window` 0 on both matched-30 books — expected learning value: establish exit-kind mix and cohort thickness before guard retune while shadows stay all-open. **Task:** `plr-20261122-03` (aligned with `ana-20260728-04`; same line as `plr-20261108-03`).

DEFER
- **Decision-review apply and knob auto-promote**: all active books show `applied` false, empty `proposed_changes`, and payload `guardrails.no_decision_review_apply` true; epoch panel `applied` false on every track with `post_apply_trade_count` 0.

- **FTAL.L / significance-gated knob proposals**: every review cites “Total-return epoch vs FTAL.L needs two marks” and gates fail with 0 daily periods (need 20); `learning_track_epoch_datum` reports `enough_epoch_history` false and `benchmark_span_available` false for all four tracks.

- **Live `exit_confirm_screens` or guard mutation from 7d counterfactual**: replay limitations state observe-only logged-pass replay; pre-logging history still needs archive lab (L111); this week’s comparison is identically null with one pass replayed.

- **Exit-shadow-driven guard retune**: active matched-30 and cohort books have `closed_count` 0; shadow note defers knob auto-tune until closed cohorts thicken.

- **Frozen assessment-model books** (listed in `excluded_frozen_tracks` / `frozen_tracks`): observe history only; no churn_health diagnosis or retune in this review cycle.
