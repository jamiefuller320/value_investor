STAGE READINESS
- North-star focus is stage **2b** (strategy book as primary learning track; AI-judgment matched-30 and decision-review as feeders), with **stage_signals.stage_0_core: true** and **richness_before_breadth: true** — library depth (euro_depth focus) is explicitly ahead of live universe expansion per **project_objective_excerpt**.
- Stage **0** plumbing looks met on payload evidence: **history_run_count** / **backtest.run_count** = **47**, **screen_meta** FTSE 350 screen live (**company_count** 249, **unavailable_watch_count** 0), weekday paper tracks acting (**learning_tracks_summary** all four active tracks **acted: true**), **guardrails** block live auto-apply.
- Stage **2b** exit criteria are thin: **assessment_scoreboard** primary **ai_judgment_matched30_fair** **total_return** −1.86% vs benchmark +2.19%, **statistics.verdict** **indistinguishable_from_noise** (38 marks, **years_to_detect_3pct_edge** 107.91); **primary_vs_control.difference** +2.63% on the common window is not significance-tested. **paper_track_buckets.suite_b_adoption.beat_market** and **beat_control** are both **false**.
- Memo richness signal (**memo_utility_rollup**): **buy_tier_count** / **memo_count** **68/68**; **coverage.with_memo_quality** and **with_risk_tags** **68** each; **grade_histogram** all **strong** (68); **coverage.with_question_outcomes** **0** — files exist and grade uniformly strong, but unresolved-question persistence is empty (not a weekly gap-fill plan).
- Library ladder compliance: **library_policy.focus_market** **euro_depth**, **research_all_graduated** **false**, **ladder.last_run** executed 7 researches with **remaining_usd_before** 164.64 and **dedupe.fresh_skipped_count** 567 — spend is producing/rememoing, not green-fielding every name. **focus_library_research** (system_gaps): euro_depth **buy_tier_count** 39, **memo_count** 27, **mode_initial** 1 — focus book memo coverage still lags buy-tier count.
- **system_gaps.flag_count** **0**, but **learning_clock** shows **filing_ready** / **learning_ready** / **trajectory_ready** null for most markets (only **sp500** true on all three) — filing/screen health can look fine while cross-market learning clocks are unset.

EVIDENCE STRANDS
- **Paper cohorts (instrumented):** Fair-cost matched-30 pair **ai_judgment_matched30_fair** (primary) and **buy_tier_matched30_fair** (control); Suite B floors **buy_tier_level** (67 positions, **hypothesis_integrity** intact/weakening only) and **buy_tier_level_dca**; **churn_health** 7d trade counts and **decision_review** with **applied: false** on all active tracks.
- **Rebalance-log replay (instrumented):** **exclusion_ladder_replay** — **primary_log_entries_replayed** 33, **replay_beats_actual** true, **primary_return_delta_vs_actual** +0.67% at recommended **u2**; **tracks_slim** shows primary best replay **u0**, control best **u5** (+0.21%).
- **Archive near-miss exit-timing (thick):** **exit_timing_near_miss.readiness.ready_for_probability_analysis** **true** — **hold_closed_count** 1054, **swap_closed_count** 1073; hold recovery **914/1054** to breakeven; swap verdicts replacement_outperformed 452 vs exit_outperformed 590.
- **Live exit-timing cohorts (thin):** **exit_timing_cohorts.readiness.ready_for_probability_analysis** **false** — **hold_closed_count** 26, **swap_closed_count** 0 (gap: target ≥10 swap rotations). **exit_timing_reconciliation** blocks blended narratives (**blended_rate_narrative_allowed** false).
- **Trajectory / assessment labeling:** **trajectory_evidence** — **labeled_event_count** path with **prediction_hit_rate_by_horizon** 1w **0.3893** (n=1626), 4w **0.4483**; **weeks_to_realization.within_4w_rate** **0.8241**; **boundary_watch_count** **101**.
- **Weekly archives / backtest:** **historical_analysis.run_count** 47; **backtest** buy-signal 84d excess +3.04% (n=1083) — long-horizon screen history exists, distinct from fair paper epoch.
- **Missing / immature:** **exit_shadow** active tracks show **closed_count** 0 (observe-only, no closed post-exit learning); live swap strand empty; **entry_dca_adoption** stuck at **out_of_sample_first_entry** (not execution truth).

AUTOMATION RISKS
- **Knob auto-apply:** **churn_health** shows **decision_review.applied: false** and empty **proposed_changes** everywhere; **latest_analysis_review.defer** explicitly parks live decision-review apply until **statistics.verdict** positive with ≥48 marks. Auto-applying now would encode −4.08% **excess_after_costs** on the primary (**paper_track_buckets**) as if tunable signal.
- **Breadth expansion early:** **library_policy.research_markets** spans 22 markets while **research_all_graduated** false and **stage_signals.richness_before_breadth** true — widening equal-support sprints or live non-UK screen would multiply **dedupe_skipped_count**-style “green” memos without moving **ai_judgment_matched30_fair** noise verdict.
- **Agent decisions at scale:** Primary **ai_gate.binds** **false** (**buy_tier_pass_share** 0.8766) — research accumulate gate rarely constrains; scaling agent judgment before **loser_snapshot_cards** top family **garp** (10 cards) is addressed risks decorrelated churn without edge.
- **Healthy-counter blind spots (flags empty):** **system_gaps.healthy_counter_distrust** — **remaining_weekly_ops_usd** 155.44 and ladder **executed** 7 can coexist with **focus_library_research.memo_count** 27/39 and **apply.wired_missing_committed_verdicts** 2; **filing_parity_is_not_learning_ready** true while most **learning_clock** markets have null **learning_ready**. A new admitted market could inherit publish/apply wiring gaps with flags still at **flag_count** 0.
- **Ingest stall automation:** 236 **stall_slowdown** gap-closure runs with **delta_filings_with_body** 0 — auto-spawning more single-ticker passes on idle detection burns queue attention without bodies (**ingest_gap_closure_pending_review** aggregate).

COUNTERFACTUAL GAPS
- Would **tighter exclusion (u2 vs u5)** improve matched-30 outcomes net of turnover? **exclusion_ladder_replay** recommends **u2** for primary replay delta but fragments/alternate tier alphas disagree — needs cost-aware **offline_sim** on full **rebalance_log**, not shadow spawn (**ready_for_shadow_spawn** false, **shadow_spawn_supported** false).
- Did **early swap vs hold-to-recovery** hurt the primary book? Live **swap_rotation_closed.count** **0** vs archive **1073** — cannot answer on live track; artifact: closed live swap episodes on **ai_judgment_matched30_fair** plus **exit_timing_reconciliation** comparability flip.
- Does **1w directional scoring** matter vs **4w realization**? **trajectory_evidence** median weeks 1 but 1w hit 38.9% vs **within_4w_rate** 82.4% — artifact: offline relabel / objective experiment on frozen trajectory panel, not production **assign_signal** search (**latest_analysis_review.defer**).
- Are **memo verdict vs screen overlay** mismatches costing the AI gate? **rememo_eligible_count** 7 with overlay-stale reasons in **library_policy** — artifact: post-rememo A/B on names where **adjusted_buy** diverges from verdict (e.g. UMI.BR, TTE.PA samples).
- **system_gaps.probe_questions** (no flags): Is the learning consumer seeing paid research? Would a new market inherit produce/persist/publish/apply misses? Do green memo-file counts hide zero quality/freshness? Are observe clocks accumulating on ingest-healthy markets? Did Sunday rememo cover admitted buy-tier beyond focus book?
- **memo_utility_rollup:** Should memo schema (**verdict** vs confidence, **risk_tags**, unresolved questions) support **ai_judgment** paper track when **with_question_outcomes** is 0 and **recurring_open_questions** is empty — judgment feed may lack structured doubt/outcome hooks.

FRAGMENT CLUSTERING
- **fragment_weeder:** **drop_count** **0** — no deterministic DROP lines this scan (all 60 **KEEP**). Stale-duplicate DROP not asserted without weeder **action=DROP**.

**Exit timing & churn (archive vs live, grace, exit-shadow)**  
Synthesizes tension between thick **exit_timing_near_miss** archive cohorts and live **swap_closed_count** 0, plus value-downgrade vs momentum (**frag-20260811-10/11/12**, **frag-20261129-03**, **frag-20261227-01**).

**Assessment / trajectory / exclusion labeling**  
Clusters 1w vs 4w hit rates, **signal_unchanged** dominance, boundary watch (**frag-20261115-01/02**, **frag-20261129-02**, **frag-20261213-01/02**, **frag-20261214-01/02**, **frag-20261220-01/02**, **frag-20261227-02**), and u2/u5 ladder paradox.

**Stage-2b vs machinery pace / doctrine**  
Primary negative excess while infra runs (**frag-20260811-16**, **frag-20260904-01**, **frag-20261007-01**, **frag-20261201-01/02/03**), decision-review vs daily paper-auto narrative (**frag-20260811-14**), L314/L315 scope (**frag-20260906-01**).

**Ops, ingest, CI, agents, budget**  
Autofix/CI limits, ingest false-green stalls, PAT/cron/agent dispatch (**frag-20260811-05/19/20/24/25**, **frag-20260919-01**, **frag-20260923-02/03**, **frag-20261110-01**), library maintenance slack, daily-hub attention forks (**frag-20261014-01/02**).

**Data quality, charts, markets, filings adapters**  
Chart holes, S&P archive Sunday skips, funds mis-scored, Oslo API, SEC euro limits, euro IWB/regime hypotheses (**frag-20260903-01**, **frag-20260908-01**, **frag-20261110-02**, **frag-20261006-02/03**, **frag-20261108-01**).

**Hypothesis / packaging / owner dialogue**  
Slate eval questions, rubric half-formed, parked news/sentiment, internal formula park (**frag-20261024-01**, **frag-20261030-01/02/03**, **frag-20260923-01**, **frag-20261030-01**).

**Counterfactual capture / decision freeze**  
Only fields frozen at decision time support later replay (**frag-20260914-01**); absolute edge decomposition (**frag-20260922-01**).

No **PROMOTE** lines — no fragment met a clear defer title + revisit trigger beyond existing L/N backlog.

INGEST GAP CLOSURE REVIEW

300 rows in **ingest_gap_closure_pending_review** (duplicate alias **ingest_trials_pending_review**). Recommendations below; all unlisted **igc-20260904-01** through **igc-20261227-01** are the 236 **stall_slowdown** rows with **delta_filings_with_body** 0 and **improved** false.

**DISMISS — stall_slowdown library passes (236):** **igc-20260904-01** … **igc-20261227-01** — zero filing-body delta; names already at maintenance saturation. Do not auto-enqueue on stall alone.

**DISMISS — mature FTSE/library zero-delta trials (11):** **trial-20260812-01** (MEGP.L), **02–03** (VCT.L), **05** (VCT.L), **07** (GSK.L), **12–14** (HLN/JD.L), **igc-20260913-05**, **igc-20260924-04**, **igc-20261019-01** — completed targets, no improvement.

**DISMISS — regression run (1):** **trial-20260812-04** (VCT.L) **delta_filings_with_body** **−13** — harmful rerun; do not repeat without eng fix.

**DISMISS — marginal single-ticker deltas (7):** **trial-20260812-06/08/09/10/11/15**, **igc-20260826-01** (MEGP.L followup) — **delta** +1 to +2 only; not worth policy promotion vs cost.

**PROMOTE — eng_idle FTSE depth burst (24):** **igc-20260812-01** (+3 BP.L), **igc-20260813-01** (+1 BTRW.L), **igc-20260813-02** through **igc-20260820-02** (+9 to +56 bodies on JSG, JUP, MGNS, VTY, POLN, DOM, IMB, RS1, KNOS, VSVS, KGF, BME, ATYM, INCH, ABDN, N91, DATA, TSCO, GAMA, etc.) — when engineering queue idle, orchestrated single-ticker **max_bodies~40** passes materially deepened FTSE buy-tier names. Wire as documented **eng_idle** policy (cap, ticker priority, skip when **with_body** already high).

**DEFER — improved=true, delta=0 library leftovers (21):** **igc-20260907-01** (FOXT.L), **igc-20260911-04** (SHL.AX), **igc-20260913-04** (SU.TO), **igc-20260916-03/17-03** (BPT.AX), **igc-20260918-01** (ALL), **igc-20260919-03/05/06** (FME.DE, TEP.PA, VIE.PA), **igc-20260921-05** (ULTP.L), **igc-20260923-03** (KGH.L), **igc-20260924-03/05** (FME.DE, IGR.L), **igc-20260928-08** (TUA.AX), **igc-20261005-05** (2020.HK), **igc-20261018-01** (ASM.AS), **igc-20261021-02** (STLD), **igc-20261026-01** (HEI.DE), **igc-20261115-01/02** (CTC-A.TO, G13.SI), **igc-20261118-01** (BN.PA) — internal quality improved without new bodies; park per-market adapter hypotheses (verification_rerun / stall), revisit on next IWB regression or national filing adapter merge.

**PROMOTE — horizon_scan early trials as historical precedent only (15):** same tickers as above DISMISS/DISMISS marginal — retrospective confirms single-ticker trial machinery works; current policy should prefer **eng_idle** orchestration over **horizon_scan** spam.

**Open engineering link:** **eng-20270101-02** (BARC.L chain **igc-20270101-01**) — complete stubborn gap chain before more stall passes.

PARK
- **Ingest pending-review queue hygene** — Batch-close or archive the 236 zero-delta **stall_slowdown** rows so **ingest_gap_closure_pending_review** reflects actionable trials only. Revisit when: next completed **igc-*** run shows **delta_filings_with_body** > 0 or **improved** true.

- **Apply-layer committed verdict wiring audit** — Resolve **system_gaps.layers.apply.wired_missing_committed_verdicts** (2) so buy-tier wiring truth matches **committed_with_verdict** 109/109 narrative. Revisit when: **wired_missing_committed_verdicts** > 0 after a Sunday research overlay publish.

- **4w-primary trajectory labeling experiment** — Offline relabel panel using **weeks_to_realization.within_4w_rate** vs 1w **prediction_hit_rate**; does not change live screen. Revisit when: analysis task authored and scored on frozen **trajectory_evidence** export.

- **Euro_depth rememo parity sprint** — Close **focus_library_research** gap (27 memos vs 39 buy-tier) and **rememo_eligible** overlay-stale tickers in **library_policy** before expanding research_markets breadth. Revisit when: **memo_count** ≥ **buy_tier_count** for euro_depth or **mode_initial** → 0.

- **Live swap-rotation episode collector** — Instrument paper sells that fund replacements on **ai_judgment_matched30_fair** to feed **exit_timing_cohorts** swap target. Revisit when: **swap_closed_count** ≥ 10 on live primary.

ACCELERATE
1. **[offline_sim] Matched-30 exclusion ladder u5 vs u2 replay** — Replay **exclusion_ladder_replay** steps on **buy_tier_matched30_fair** / primary logs with costs; expected learning: whether **tracks_slim** **u5** +0.21% control delta overturns **recommended_step_id** **u2** before any human shadow spawn.

2. **[paper_churn] Archive-informed hold-vs-swap on primary paper** — Use **exit_timing_near_miss** swap verdict rates (452/590) as priors; design observe-only paper overlay gated by **exit_timing_reconciliation** until live **swap_closed_count** ≥ 10; expected learning: churn cost of early rotation on matched-30 book.

3. **[scoring] Garp / dividend failure offline stress** — **loser_snapshot_cards** top **garp** (10) plus **trajectory_evidence** weak transition keys; expected learning: whether family gates improve 4w hit rate without touching **assign_signal** live.

4. **[analysis] 4w vs 1w assessment calibration study** — **prediction_hit_rate_by_horizon** monotonic rise to 12w 48.5%; expected learning: relabel objective for opinion flips vs **signal_unchanged** stability (per **latest_analysis_review** calibration gap).

5. **[monitoring] Ingest trial review SLA** — Auto-dismiss **stall_slowdown** +0-delta pattern (**268/300** rows) from pending queue; expected learning: restore signal on **eng_idle**-class runs that still deliver +40 body deltas (Aug 2026 cohort).
