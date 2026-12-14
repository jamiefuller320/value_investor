EXECUTIVE SUMMARY
The assessment scoreboard names **ai_judgment_matched30_fair** as primary and **buy_tier_matched30_fair** as control (unfiltered buy-tier matched-30). Headline: primary total return **-2.7%** vs **FTAL.L +2.3%** since 2026-10-15 — not yet distinguishable from the market; on the common window the AI filter beat control by **+1.9%** (not significance-tested). Primary **-2.73%** vs benchmark **+2.28%** with **statistics.verdict** `indistinguishable_from_noise` (24 marks); control **-4.13%** vs **+2.28%**, same verdict (24 marks). Active Suite B cohorts **buy_tier_level** **+0.58%** vs **+1.62%** and **buy_tier_level_dca** **+0.51%** vs **+2.69%**, both `indistinguishable_from_noise` (51 and 40 marks). Running twins: **ai_judgment_matched30_fair** vs parent over 10 common days shows twin **-3.12%** vs parent **-1.54%** (**-1.58%** difference); **buy_tier_matched30_fair** over 23 days twin **-4.63%** vs parent **-0.02%** (**-4.61%**). **learning_tracks_review** verdict is **underperforming** (**beat_market** and **beat_control** both false). Paper evidence is not yet improving versus the market; the filter shows a modest positive spread versus control only. The single biggest modelling gap this week is **trajectory_evidence** at **1w prediction_hit_rate 0.3844** (n=1540) with **signal_unchanged** and opinion-flip keys flagged in **model_focus_candidates**, compounded by **loser_snapshot_cards** **garp** failures (12 of 78 cards).

PERFORMANCE DIAGNOSIS
- **Primary vs market:** **excess_total_return -5.01%** lifetime; **excess_total_return_at_stress_cost -15.83%** at 3% round-trip stress — cost drag is material on thin history.
- **Control vs market:** **excess -6.41%**; stress-cost excess **-14.05%**.
- **Primary vs control (common window):** **+1.91%** total-return difference — directional filter benefit, not a promoted skill claim.
- **After-costs (learning_tracks_review reviews, FTAL.L basis):** primary **excess_after_costs -4.09%** (cost_drag **1.38%**, 87 trades); control **-2.48%** (cost_drag **1.03%**, 88 trades) — primary is worse after costs than control on this slice despite headline filter spread.
- **Marks thickness:** 24 equity marks on both matched-30 books; **years_to_detect_3pct_edge** **~148** (primary) and **~111** (control) — all active assessment rows carry **verdict** `indistinguishable_from_noise`; nothing warrants promotion or auto **decision-review** knob applies.
- **Suite B context (not adoption):** **buy_tier_level** excess_after_costs **-0.92%** (152 trades); **buy_tier_level_dca** **-2.84%** (213 trades) — legacy breadth books, not the assessment pair.

SIGNAL & BACKTEST FINDINGS
- **Archived backtests (**run_count** 42):** **buy** at **84d** horizon **avg_return +4.02%**, **excess_return +4.34%** (n=776); **hold** **84d** **+1.53%** excess (n=2348); **avoid** **84d** **-1.11%** avg, **-0.79%** excess (n=655). History is past the seeding threshold (run_count ≥ 2).
- **Historical analysis (**run_count** 42, window to 2026-12-13):** **84d** **overlay_comparison** screen smoothed excess **+1.53%** vs overlay smoothed **-0.66%** (sample_count 1083) — long-horizon overlay smoothing does not beat screen on this archive window.
- **Offline sim (**42** periods):** **static_levels** / **trailing_levels** **excess -4.51%** (14 trades); **research_overlay** **excess -50.14%** (211 trades) — high-churn overlay path is archive-negative versus benchmark **-0.71%**.
- **trajectory_evidence:** **labeled_event_count 2088**; hit rates **1w 0.3844**, **4w 0.4538**, **8w 0.46**, **12w 0.478**; **realized_within_12w_rate 0.7344**, **median_weeks 1.0**, **within_4w_rate 0.8157**. **model_focus_candidates** highlight **signal_unchanged** 1w (n=1539, positive_rate 0.3866), **hold→buy**, **avoid→hold**, **strong_buy→buy** 1w flips, and **1w/4w horizon_hit_rate** below chance — assessment-model timing/conviction hypotheses, not live-screen mutation (N3).
- **loser_snapshot_cards:** **card_count 78**; cohorts **avoid 53**, **failed_buy_alumni 29**; **top_failed_families** **garp 12**, **quality 7**, **dividend 7**, **cheapness 5**, **risk 4** — repeated pattern: conviction ≥0.35 + “passes [failed] family” opinion-flip triggers (e.g. **3IN.L**, **BBY.L** garp/dividend).
- **chart_outcome_review:** **verdict** `has_terrible`; **terrible 120**, **stop_hit 10**, **well_timed 268** of 1313 charts; well-timed example **ACN** (strong_buy, **+66.55%** return_since); weakest **GQG.AX** (**-67.18%**, terrible) — observe-only entry path context, not knob/scoring input.
- **exclusion_universe:** **readiness.ready_for_priors true** (41 week_pairs); **recommended_step u2** “Exclude avoid + timing wait” with **cumulative_exclusion_alpha -0.003427** (not positive); ladder **u5** shows **+0.015541** alpha but is not the recommended rung — priors are wired, best labeled step is still net-negative on cumulative alpha.

PAPER TRACK COMPARISON
- **Assessment pair (scoreboard):** Primary **-2.73%** vs FTAL **+2.28%**; control **-4.13%**; filter spread **+1.91%** on common window; twins as above.
- **learning_tracks_review:** **verdict underperforming**; **primary_excess_after_costs -0.0409** vs **control -0.0248**; all four active books: **applied false**, **proposed_changes {}** (“No knob change warranted”).
- **knob_calibration_priors:** Only **rules** / **ai_judgment** (frozen-era) in payload — **no recommended_prior** block for matched-30 books; matched-30 knobs unchanged (**max_positions 30**, **min_conviction 0.6** primary vs **0.0** control, **sector_cap 0.2**).
- **exit_shadow:** Primary **open_count 18**, **closed_count 0**; control **open_count 29**, **closed_count 0** — open cohorts accumulating, no settled exit-shadow verdicts yet.
- **exit_timing_cohorts (live primary):** **ready_for_probability_analysis false**; **hold_closed_count 18** (15 recovered_at_close), **swap_closed_count 0** (gap: target ≥10 swaps).
- **exit_timing_reconciliation:** **hold_recovery_rates_directly_comparable false**; **blended_rate_narrative_allowed false**; **archive_may_inform_priors_while_live_collects true**. Live primary **hold_recovery_rate 0.8333** (18 closed) must not be blended with archive **0.8546** (1004 hold closed) / swap **replacement_outperformed_rate 0.4213** (1023 swap closed).
- **exclusion_ladder_replay:** **ready_for_shadow_spawn false** (replay_beats_actual true, **primary_return_delta_vs_actual +0.0078**, 23 log entries) — monitor only, no spawn.
- **hypothesis_integrity (active):** Primary **loser_share 0.2222**, **within_tolerance true**, **balancing_hint tolerate_intact_losers**, **broken_loser_count 0**, no **selection_feedback_flags**. Control **loser_share 0.4333**, **within_tolerance false**, **trim_weakening_losers** (13 intact underwater). **buy_tier_level** **within_tolerance false**, **trim_weakening_losers** (39% loser share, 29 weakening theses) — intact losers expected on value books; control/full buy-tier exceed band via weakening share, not broken theses.
- **hypothesis_outcomes:** Primary **ready_for_thesis_outcome_analysis false** (18 hold closed; thin broken bucket); archive-style rates not ready for policy.
- **entry_dca_overlay:** **ready_for_cadence_analysis true**; **closed_episodes 346**, **tracks_with_closed 17**; **leading_cadence dca_4x_weekly** (127 wins); **model_independent_hint true**.
- **entry_dca_adoption:** **acked true**; **current_stage out_of_sample_first_entry** (open, not ready) — follow plan gates; do not execute DCA on primary.
- **7d churn:** Primary **full_exits 9** vs control **3** (trades_last_7d totals 16 vs 6) — higher exit velocity on filter book despite fewer positions (9 vs 30).

SYSTEM GAPS
**probe_questions (JSON-only answers):**

- Is the learning consumer seeing paid research? **Apply** wires **78/78** buy-tier and **17/17** strong-buy names but **wired_missing_committed_verdicts 1**; **publish** index 108 with **index_missing_committed_verdicts 0** — mostly wired, one consumer-path gap.
- Would a new in-scope market inherit the same miss? **learning_clock** shows **filing_ready/learning_ready/trajectory_ready** **null** for nine listed markets; only **sp500** is **true** on all three — new markets would not automatically feed trajectory learning.
- Which green counters hide zero quality? **ladder_research executed 7** with **dedupe_skipped_count 388** and **fresh_memo** skips in sample — execution ≠ net-new depth; **live_committed committed_with_verdict 108** with **thin_or_zero_body 0** counts files, not trajectory calibration.
- File existence vs freshness? **rememo_backlog_count 0**, **rememo_action none**; **admitted_rememo weekday_backlog 23** — Sunday path may lag weekday admit queue.
- Observe-sim on ingest-healthy markets? **observe_snapshots** 76–104 on active markets with screens through **2026-12-10** — clocks tick while **learning_ready** mostly unset off sp500.
- Sunday rememo on admitted buy-tier? **admitted** lists 22 markets, **starved []**, focus **euro_depth** **buy_tier_count 42** vs **memo_count 27** — partial buy-tier memo coverage in focus library.

**flags:** **flag_count 0** — no raised layer flags.

**healthy_counter_distrust:** Despite zero flags, **filing_parity_is_not_learning_ready** is exemplified by **ftse_smallcap** / **euro_depth** etc. with **observe_snapshots** in the 80s but **learning_ready null** — ingest/screen green does not prove assessment learning is fed; **remaining_weekly_ops_usd 45.78** (**near_limit**) is not proof demand is met when **dedupe** dominates queue consumption.

PROPOSED EXPERIMENTS
1. **[scoring]** Offline conviction/timing replay for **signal_unchanged** and **hold→buy** 1w **model_focus_candidates** (n=1539 / 111; hit_rate **0.3844** at 1w) — expected learning value: quantify whether timing/conviction weights improve next-week directional calibration without live-screen mutation.  
2. **[scoring]** Family-composite stress on **garp**-failed avoid + **failed_buy_alumni** cards (12 garp; patterns **BBY.L** / **BME.L** “passes garp while failed”) — expected learning value: test scoring gates on failed-family flips before filter adoption.  
3. **[offline_sim]** Cost-aware exclusion prior replay at recommended **u2** (ready_for_priors **true**, **cumulative_exclusion_alpha -0.003427**, 41 week_pairs) vs **u5** (+0.015541) under human gate — expected learning value: separate harmful recommended rung from positive ladder tail before any **paper_knobs** shadow.  
4. **[paper_churn]** Archive hold-vs-swap strand via **exit_timing_near_miss** (**hold_closed 1004**, **swap_closed 1023**, **ready_for_probability_analysis true**), paired with **exit_timing_reconciliation** (archive priors only; live hold **18** / swap **0**) — expected learning value: prior on swap vs hold without blending live/archive rates.  
5. **[monitoring]** Clear **experiment_assessment** recommend queue (**human_ack_pending 33**): prioritize **ana-20261129-01**, **ana-20260921-02**, **ana-20260921-04**, **ldr-20261206-01** (status recommend; **gate_marks** / **gate_excess_after_costs** unset) — expected learning value: unlock scoring/churn work already assessed, no auto-apply.

**DEFER (triggers):**

- Auto-apply **decision-review** / knob changes on matched-30 — revisit when **statistics.verdict** is **positive** and **≥48** closed episodes or **≥26** weekly marks per twin **readiness_gate**.  
- **ftse-exclusion-ladder-replay spawn-shadow** — revisit when **ready_for_shadow_spawn true** (currently **false** despite **+0.0078** replay delta).  
- Promote **u2** exclusion to live filter — revisit after offline_sim sign on **u2** vs **u5** and human gate; do not merge on negative recommended cumulative alpha alone.  
- Execute **DCA** on primary — **entry_dca_adoption** stage **out_of_sample_first_entry** not ready; **beat_market false** blocks **primary_or_live**.  
- Live **assign_signal** / N3 threshold search from trajectory keys — revisit only via labeled **offline_sim** on assessment model, not screen evolution.  
- Blended live/archive exit-timing rates — revisit when **hold_recovery_rates_directly_comparable true** and live **swap_closed_count ≥10**.
