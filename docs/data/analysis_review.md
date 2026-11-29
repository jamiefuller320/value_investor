EXECUTIVE SUMMARY
**Primary** `ai_judgment_matched30_fair` vs **control** `buy_tier_matched30_fair`: headline total return **-6.2%** vs FTAL.L **-2.2%** (not yet distinguishable from the market); **primary_vs_control.difference +1.2pp** on the common window (-5.69% vs -6.92%), so the AI filter is marginally ahead of unfiltered buy-tier but still underwater vs benchmark. Both active assessment rows carry **22 marks**, statistics.verdict **indistinguishable_from_noise** (primary annualized active **-38.6%**, control **-49.2%**); **running twins** show thin common windows (10–21 days) and are not adoption evidence. Paper learning is not yet improving measurable excess; trajectory PIT hit rates top out at **46.5%** at 12w despite **1,691** labeled events — the biggest modelling gap is **miscalibrated opinion transitions** (e.g. **strong_buy→buy** 1w positive_rate **0.318**) plus **dividend/garp** failed-family concentration in loser forensics, while the **produce** layer skipped **569** memos as already-done with **executed=0** despite **$181.76** weekly_ops remaining.

PERFORMANCE DIAGNOSIS
- **Primary** `ai_judgment_matched30_fair`: total_return **-6.18%**, benchmark **-2.16%**, excess **-4.02%**; **configured_buy_cost_pct 0.525%**; stress-cost excess **-12.23%** (3% per side reference).
- **Control** `buy_tier_matched30_fair`: total_return **-6.92%**, same benchmark, excess **-4.75%**; stress-cost excess **-11.87%**; filter skill on the window **+1.23pp** primary over control — not significance-tested.
- **Legacy Suite B active books** (scoreboard context only): `buy_tier_level` **-2.35%** vs benchmark **-2.80%**; `buy_tier_level_dca` **-2.03%** vs **-1.77%** — all **indistinguishable_from_noise**, **49** and **38** marks respectively; not fair-policy adoption truth per suite identity rules.
- **Cost drag (learning_tracks_review metrics)**: primary cost_drag **1.11%** on **71** trades; control **0.98%** on **82** trades; significance_gate **passed: false** (0 fund periods vs FTAL.L — proposals closed).
- **Marks thickness**: **22** equity marks on matched-30 pair; **years_to_detect_3pct_edge** **216** (primary) and **156** (control) — too thin to trust positive promotion; **ai_gate binds: false** (pass_share **87.9%** at min_conviction **0.6**).
- **learning_tracks_review** aggregate: primary excess_after_costs **+1.6%** vs benchmark window, control **+2.53%** — primary **beat_market: true**, **beat_control: false**; still observe-only under significance_gate_v1.

SIGNAL & BACKTEST FINDINGS
- **Archived backtest** (`run_count` **35**, `history_run_count` **35**): at **84d**, **buy** excess **+4.94%** (n=553) vs benchmark **-1.39%**; **hold** **+1.91%**; **avoid** **-1.58%**; **strong_buy** **+1.49%** — seeding is mature (≥2 runs).
- **Offline simulation** (`periods` **35**): comparison_note **research_overlay +1.7%** vs screen-only on total return; research_overlay excess **-42.92%** gross of narrative (high trade_count **177**, costs **$465.83**).
- **trajectory_evidence**: **labeled_event_count 1,691**; hit rates **1w 37.9%**, **4w 43.9%**, **8w 44.4%**, **12w 46.5%**; **realized_within_12w_rate 74.9%**, median **2.0** weeks; **model_focus_candidates** (assessment hypotheses, not live-screen mutation): **strong_buy→buy** 1w positive_rate **0.318** mean **-1.47%** n=44; **hold→buy** **0.342** / **-0.65%** n=82; **signal_unchanged** **0.368** n=1,248; **avoid→hold**, **hold→avoid**, **buy→strong_buy** similarly weak at 1w.
- **loser_snapshot_cards**: **card_count 92**; cohorts **avoid 62**, **failed_buy_alumni 34**; **top_failed_families** **dividend 12**, **garp 12**, **quality 7**, **cheapness 5**, **risk 4**; sample pattern **ADM.L** — failed cheapness/dividend/garp with opinion-flip on conviction ≥0.35.
- **chart_outcome_review** (observe-only): verdict **has_terrible**; **stop_hit 0**, **terrible 111** / **1,304** charts; well-timed example **HEAD.L** (+100%); weakest **LNZ.VI** (-59.4%).
- **exclusion_universe**: **readiness.ready_for_priors true** (34 week_pairs); **recommended_step u0** cumulative_exclusion_alpha **0.0** (u2–u4 negative alpha; u4 **-1.17%** with **48.5%** bottom-quartile exclude rate) — ladder says **do not tighten** from archive sim.

PAPER TRACK COMPARISON
- **assessment_scoreboard**: primary **-6.18%** vs control **-6.92%** vs FTAL.L **-2.16%**; twins **ai_judgment_matched30_fair** common-window difference **-1.58%** vs parent; **buy_tier_matched30_fair** twin **-7.20%** vs parent **-2.77%**.
- **learning_tracks_review** (active books only): primary total_return **-1.98%**, excess_after_costs **+1.6%**, **17** positions, **cost_drag 1.11%**; control **-1.05%**, excess_after_costs **+2.53%**, **30** positions — control still ahead on recent FTAL.L window; **applied: false** on both.
- **knob_calibration_priors**: only **rules** / **ai_judgment** (frozen parents); **no recommended_prior** for matched-30 primary — knob calibration not wired to current assessment pair.
- **exit_shadow** (primary): **open_count 9**, **closed_count 0** — no post-exit learning yet.
- **exit_timing_cohorts** (live primary): **hold_closed 9** / target ≥15, **swap_closed 0** / target ≥10; **ready_for_probability_analysis false**; hold recovery **6/9** to breakeven.
- **exit_timing_reconciliation**: **hold_recovery_rates_directly_comparable false**; live primary hold rate **66.7%** (n=9) vs archive_near_miss **87.6%** (n=829) — **do not blend**; **archive_may_inform_priors_while_live_collects true**.
- **exit_timing_near_miss** (archive): **ready_for_probability_analysis true**; hold **829**, swap **848**; swap verdicts **replacement_outperformed 362**, **exit_outperformed 480**.
- **exclusion_ladder_replay**: **ready_for_shadow_spawn false** (shadow_spawn_supported false); primary replay **+0.87%** delta vs actual at **u0**, **21** log entries.
- **hypothesis_integrity** (primary / control): primary **loser_share 41.2%**, **within_tolerance false**, **balancing_hint hold_intact_review_selection**, **7** intact underwater, **0** broken; control **46.7%** losers, **trim_weakening_losers**, **12** weakening names — selection_feedback_flags empty.
- **hypothesis_outcomes**: **ready_for_thesis_outcome_analysis false** (primary hold_closed **9**, swap legs **0**).
- **entry_dca_overlay**: **ready_for_cadence_analysis true**, **343** closed episodes, **leading_cadence dca_4x_weekly**, **tracks_with_closed 17**, **model_independent_hint true**.
- **entry_dca_adoption**: **acked true**, **current_stage out_of_sample_first_entry** (execute on **graduated_allocation** only per plan; do not execute DCA on primary).

SYSTEM GAPS
- **Is the learning consumer seeing paid research?** Partially on **apply**: buy_tier **69/69** wired, strong_buy **18/18**, but **wired_missing_committed_verdicts 1**; **produce** ran with **executed=0**, **569** already_researched skips, **393** dedupe skips — overlay may not ingest fresh conviction moves despite memo files existing.
- **Would a new market inherit the miss?** Yes: same ladder pattern (focus **euro_depth**, **already_researched_count 569**, dedupe **fresh_memo** skips) plus **learning_ready null** on most graduated markets — only **sp500** shows filing/learning/trajectory ready true.
- **Green counters if memo quality were zero?** **remaining_weekly_ops_usd 181.76** and **104/104 committed_with_verdict** stay green while **executed=0**; **rememo_eligible_count 0** despite thin-body rememo policy in dedupe_note.
- **File existence vs freshness?** **dedupe_skipped_count 393** with reasons **fresh_memo** — rememo blocked; **rememo_backlog_count 0**, **rememo_action none**; Sunday path did not expand bodies (**rememo_eligible_count 0**).
- **Observe clocks on ingest-healthy markets?** **observe_snapshots** accumulating (e.g. euro_depth **70**, asx200 **93**) while **learning_ready null** — clocks run without learning_ready parity.
- **Sunday rememo on admitted buy-tier?** **admitted_rememo** lists 22 markets, **weekday_backlog 0**, but ladder **focus_market euro_depth** with **buy_tier_count 42** / **memo_count 27** — not full buy-tier rememo coverage implied.

**Flags**

1. **research_skipped_already_done** (severity **high**, layer **produce**): hidden by **already_researched_count 569** and **dedupe_skipped_count 393** while **executed=0**.
2. **unused_budget_zero_research** (medium**, produce**): hidden by **remaining_weekly_ops_usd 181.76** with **executed=0**.

**healthy_counter_distrust**: unused budget is not demand met; **memo_file_existence_is_not_quality_or_freshness**; **filing_parity_is_not_learning_ready** (most markets null learning_ready).

PROPOSED EXPERIMENTS
1. **[scoring] Offline conviction/timing calibration for strong_buy→buy and hold→buy 1w transitions** — expected learning: test whether downgrade/upgrade timing weights reduce false opinion flips (n=44/82, positive rates 0.32–0.34) without live-screen mutation.
2. **[scoring] Family-composite stress on dividend+garp failed alumni (ADM.L / ABF.L patterns)** — expected learning: quantify whether tightening failed-family gates on avoid and failed_buy_alumni reduces forensics load (12+12 cards).
3. **[offline_sim] Exclusion ladder prior lock at step_id u0 (cumulative_exclusion_alpha 0.0, 34 week_pairs)** — expected learning: human-gated confirmation that tighter u2–u4 rungs destroy exclusion alpha before any paper_knobs shadow.
4. **[paper_churn] Archive hold-vs-swap strand from exit_timing_near_miss (hold 829, swap 848, ready_for_probability_analysis true)** — expected learning: prior on swap vs hold using exit_timing_reconciliation (archive only; live hold 9 / swap 0 not comparable).
5. **[ops] Consumer-path audit for research_skipped_already_done (produce: executed=0, 569 already_researched)** — expected learning: wire overlay/rememo so skipped memos still refresh verdicts consumed by assessment scoring.

**DEFER (triggers):**

- Auto-apply decision-review knobs — revisit when statistics.verdict is **positive** or **negative** (not indistinguishable_from_noise) on matched-30 pair with ≥48 closed episodes twin gate.
- ftse-exclusion-ladder-replay spawn-shadow — revisit when **ready_for_shadow_spawn true** and replay_beats_actual holds (currently false).
- Live exclusion u4+ conviction filters — revisit when **recommended_step** shows **positive cumulative_exclusion_alpha** (currently u0 at 0.0).
- DCA execution on primary — **entry_dca_adoption** stage **out_of_sample_first_entry** until matched-30 first_entry gates clear and **beat_market** true.
- Blended live/archive exit rates — revisit when **hold_recovery_rates_directly_comparable true** (live hold_closed ≥15, swap ≥10).
