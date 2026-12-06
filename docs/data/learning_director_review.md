REGIME & ASSUMPTION CHECK
At `history_run_count` **39**, the only active window in `regime_summary.windows` is `full_sample` (38 exclusion week-pairs): cumulative exclusion alpha is **-0.31%** with `positive_alpha_rate` **39.47%**, matching flag `exclusion_alpha_inconsistent:<50%_positive_weeks`; cohort quality still looks asymmetric (`bottom_quartile_exclude_rate` **4.78%**, `top_quartile_retain_rate` **94.67%**) but the recommended rung `u2` does not yet deliver positive ladder alpha (`exclusion_universe.recommended_step.cumulative_exclusion_alpha` **-0.003136**). Primary-track evidence remains weak: `regime_summary.windows[0].primary_excess_after_costs` **-0.67%**, `beat_market` / `beat_control` **false** (also `learning_tracks_review.verdict` **underperforming**), so the winner-pick story is not extending cleanly even though `exclusion_ladder_replay.readiness.replay_beats_actual` is **true** (`primary_return_delta_vs_actual` **+0.68%**). Trajectory change dominates static fit: `trajectory_evidence.model_focus_candidates` flag weak 1w alignment on opinion flips (`strong_buy->buy` positive_rate **0.3654**, n=52; `hold->buy` **0.3918**, n=97), while `prediction_hit_rate_by_horizon` only rises from **39.6%** (1w) to **47.0%** (12w) and `weeks_to_realization.median_weeks` **1.0** with **77.44%** realized within 12w — timely updates are slow to monetize at short horizons.

CONVERGENCE
`convergence_summary.strands` still split top vs bottom: `live_primary` (`ai_judgment_matched30_fair`, `min_conviction` **0.6**, `applied` **false**) sits above `exclusion_ladder` at **u2** (`min_conviction` **0.0**), with `exclusion_shadow` frozen at **u4** (`min_conviction` **0.35**). `convergence_summary.tensions` — `live_primary_min_conviction_above_ladder:0.6>0.0@u2`, `calibration_shadow_frozen_at_0.0_live_at_0.6`, `bet_gate_unmet:filtered_cohort_track_not_active` — and `bet_gate_met` **false** mean strands are **not** converging on a deployable filtered cohort yet (`cross_shard_phase_status` **planned**). `convergence_summary.look_now` correctly blocks auto `knob_calibration_priors` while priors/timing conflicts persist. Top-pick weakness aligns with `trajectory_evidence.model_focus_candidates`: assessment-model calibration on **downgrades/upgrades** (`strong_buy->buy`, `hold->buy`, `buy->hold`, `hold->avoid`) is the implied gap, not sleeve mechanics alone; `analysis_review.sections.signal_backtest_findings` ties the same keys to loser forensics (**dividend** / **garp** in `top_failed_families`). On the bottom filter, `exclusion_universe.ladder_results_slim` shows **u5** positive cumulative alpha (**+1.47%**) vs recommended **u2** negative — ladder replay favors **u0** on primary and **u5** on control (`exclusion_ladder_replay.tracks_slim`), so the exclusion narrative and portfolio replay narrative are **tensioned**, not aligned. `hypothesis_integrity.tracks.ai_judgment_matched30_fair` is `within_tolerance` **true** (one intact underwater, empty `selection_feedback_flags`) — favor thesis review over crude stops; `buy_tier_matched30_fair` is **false** (41% weakening-heavy book, `balancing_hint` **trim_weakening_losers**) but still no `selection_feedback_flags` → scoring/filter gap is observational, not wired to feedback yet. `hypothesis_outcomes.tracks.ai_judgment_matched30_fair.readiness.ready_for_thesis_outcome_analysis` **false** (9 closed holds, linker collecting); no intact/broken `recovery_rate` to cite. `entry_dca_overlay.lifecycle_coverage.perpetual` **true** (27 factors, 18 observing); `readiness.ready_for_cadence_analysis` **true**, `leading_cadence` **dca_4x_weekly**, `model_independent_hint` **true** — cadence signal is mature but collect-only per overlay note. `entry_dca_adoption` is **acked** at stage **`out_of_sample_first_entry`** (not ready); do **not** re-ack or execute on primary/new DCA books until **`paper_execute_graduated`** unblocks. `system_gaps.flags` is **empty**, but `analysis_review.sections.system_gaps` still documents produce/publish/apply drift: **1** `wired_missing_committed_verdict`, **euro_depth** **27/43** buy-tier memos, **399** dedupe skips vs **1** ladder execute — **written ≠ wired**, **memo coverage ≠ learning_ready**; no `thin_memo_counted_as_coverage` flag this week.

COMPLEXITY & EXPERIMENT INVENTORY
`experiment_inventory.complexity` reports **53** discretionary open vs `budget.max_discretionary_tasks` **12**, `over_budget` / `needs_agent_triage` **true**, while `expensive_shadows` **4** / `max_expensive_shadow_tracks` **8** and `lifecycle_overlays.factor_coverage.perpetual` **true** with `coverage_gap` **false** — **do not** retire lifecycle/DCA overlay slots to “make room.” Guidance: park/merge **losing discretionary** lines (keep cheap marks); soft-warn does not override `experiment_assessment` outcomes. `experiment_assessment.summary`: **28** `recommend`, **11** `proposed`, **27** `human_ack_pending`, **0** `fail` — human ack is the binding queue, not shadow capacity. Top trajectory focus **`strong_buy->buy`** is already covered in analysis-review: **`ana-20261129-01`** (`status` **recommend**, area scoring) plus related **`ana-20261108-01`** / **`ana-20260921-02`**; do not open a parallel director scoring wrapper. Paper-learning-review queued **`plr-20261129-01`–`03`** (28d buffered-hold) for churn thickness; director triage proposals **`ldr-20261129-04`** align with complexity parking. Lifecycle refinement **`entry_dca_timing_shift_overlay`** is **proposed** (child of acked overlay) — observe-only refinement, not a new paper book.

VISION ROADMAP REVIEW
| Phase | Recommendation | Rationale (payload) |
|--------|----------------|---------------------|
| `v1_weekly_director` | **HOLD** (active) | Core orchestration; always on. |
| `regime_slices_8_16_24` | **ACTIVATE** (proposal only) | `revisit_when` **history_run_count ≥ 16** met (**39**); 38 week-pairs; only `full_sample` in `regime_summary.windows` — slices would test decay/reversal vs current flags. |
| `buy_tier_level_book` | **HOLD** (active) | Suite B level book still epoch/compare lane per phase note. |
| `buy_cross_archive_lab` | **HOLD** (active) | Sunday analysis-review observe path; no live cross book. |
| `filtered_cohort_track` | **HOLD** | `revisit_when` needs **u4** positive full-sample alpha — `ladder_results_slim` **u4** alpha **-1.25%**; `ready_for_shadow_spawn` **false**. |
| `loser_pattern_lab` | **HOLD** | Depends `regime_slices_8_16_24`; `filtered_cohort_track` not active; `history_run_count` **39** ≥ 20 but slice dependency first. |
| `filter_invention_loop` | **HOLD** | Blocked on loser_pattern_lab patterns. |
| `dual_objective_calibration` | **HOLD** | Needs filtered cohort ≥ 8 marks. |
| `graduated_allocation_track` | **HOLD** (active) | DCA adoption execute path points here; marks gate for v2 not cited ready. |
| `capital_rotation_coordinator` | **HOLD** | Exit-timing live primary swap/hold counts thin. |
| `conviction_weighted_sizing` | **HOLD** | Downstream of graduated + rotation gates. |
| `cross_shard_winner_selection` | **HOLD** | FTSE filtered cohort + multi-shard Phase 3 not met. |
| `entry_lifecycle_experiments` | **HOLD** (active) | Overlay at `ready_for_cadence_analysis`; adoption still **out_of_sample_first_entry**. |
| `hypothesis_first_exit` | **HOLD** (active) | Primary `hypothesis_outcomes` not `ready_for_thesis_outcome_analysis`. |
| `experiment_lineage_and_park` | **ACTIVATE** (proposal only) | `complexity.needs_agent_triage` **true** now; matches `revisit_when` triage trigger (alongside DCA cadence readiness). |
| `super_director_auto_promote` | **RETIRE** (stay deferred) | Human promote gates remain; no payload case to revisit. |

PROPOSED ACTIONS
1. [monitoring] Human-ack scoring/churn bundle (`ana-20261129-01` strong_buy→buy/hold→buy calibration, `ana-20260921-02` family-weight, `ana-20260921-04` archive hold-vs-swap) via existing `experiment_assessment.recommend` — expected learning value: unlock offline assessment-model experiments already tied to `trajectory_evidence` and loser cards without auto-apply.

2. [ops] Execute park/merge triage per `ldr-20261129-04` / `ldr-20261122-03` (merge duplicate `plr-20261108-*` vs `plr-20261122-*` churn lines) — expected learning value: cut `complexity.discretionary_open` **53** toward budget **12** while keeping `lifecycle_overlays.factor_coverage.perpetual` marks.

3. [monitoring] Proposal-only activation packet for `regime_slices_8_16_24` (human ack for engineering slice rollups) — expected learning value: replace single `full_sample` read with 8/16/24-week decay signals on `exclusion_alpha_inconsistent` and primary underperformance flags.

4. [research] Prioritize euro_depth buy-tier memo gap (**16** names) and consumer-path hunger per `analysis_review.sections.system_gaps` (pair with proposed `ana-20261129-05` / `ldr-20261129-05` intent, not `weekly_ops` volume) — expected learning value: close apply-layer hunger (`dedupe_skipped_count` **399**) without mistaking filing index green for learning_ready.

5. [paper_churn] Run 28d buffered-hold panel `plr-20261129-01` on matched-30 books — expected learning value: thicken churn evidence before any `exit_confirm_screens` retune (`paper_learning_review` 7d replay has `log_entries_in_window` **1**).

HORIZON FRAGMENTS
- [hypothesis,trajectory,boundary] If `boundary_summary.pre_buy` (n=23) and `strong_buy_candidate` (n=10) names with `mean_weeks_on_boundary` ~10 precede bad 1w flip outcomes, monthly scan could test “slow boundary dwell” as a downgrade **warning** feature instead of post-flip penalties only.

- [hypothesis,exclusion,u5] **u5** shows positive `cumulative_exclusion_alpha` (+1.47%) while recommended **u2** is negative — speculative: optimize “cohort floor vs pool size” on the ladder objective rather than maximal exclude rate, and treat u2 selection rule as mis-specified for FTSE timing-wait cohort.

DEFER
- **`filtered_cohort_track`**, **`dual_objective_calibration`**, **`filter_invention_loop`**: until u4/full-sample exclusion story turns positive and/or `exclusion_ladder_replay.ready_for_shadow_spawn` sustains — current u4 alpha negative and spawn **false**.

- **`capital_rotation_coordinator`**, live hold-vs-swap promotion: until `exit_timing_cohorts` live primary meets closed-count gates (`analysis_review.sections.defer`); archive near-miss remains priors-only.

- **`paper_execute_graduated`** / primary DCA (`entry_dca_adoption` stages): stay blocked at `out_of_sample_first_entry`; acked — no re-request, no primary execution while `beat_market` **false**.

- **Decision-review knob apply** on any book: `guardrails.no_decision_review_apply` and significance gate closed (`learning_tracks_review.beat_market` **false**).

- **Auto exclusion shadow spawn**: `exclusion_ladder_replay.readiness.ready_for_shadow_spawn` **false** despite replay beat — human spawn gate only.

- **`hypothesis_first_exit` outcome policy**: defer thesis-based exits until `hypothesis_outcomes` primary `ready_for_thesis_outcome_analysis` **true**.
