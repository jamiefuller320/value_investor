STAGE READINESS
- **North-star focus (stage 2b):** `project_objective_excerpt` names the **strategy book** as the single track to live, with **AI judgment** (`ai_judgment_matched30_fair`) and decision-review as feeders; stages 3–6 (live global screen, automation) are explicitly not current work.
- **Stage 0 baseline:** `stage_signals.stage_0_core: true`, `history_run_count: 38`, `backtest.run_count: 37`, `has_learning_tracks_review: true`; live screen remains **FTSE 350** (`screen_meta.universe: ftse350`, 248 operating companies, 69 buy-tier signals).
- **Richness before breadth:** `stage_signals.richness_before_breadth: true`; P2 offline ladder is active (`library_policy.focus_market: euro_depth`, **22** `admitted_learning_markets`, `research_all_graduated: false`, graduation `auto_advance_disabled`) without changing the live screener.
- **Stage 2b exit criteria — thin:** `assessment_scoreboard` primary `ai_judgment_matched30_fair` has **23 marks**, `excess_total_return: -0.0451` vs FTAL.L, `statistics.verdict: indistinguishable_from_noise`, `years_to_detect_3pct_edge: 168.33`; twin `readiness_gate` still requires **≥48 closed episodes or ≥26 weekly marks** — neither met. `primary_vs_control.difference: +0.0126` is not significance-tested. `ai_gate.binds: false` (87.8% buy-tier pass share).
- **Feeder track:** `paper_track_buckets.suite_b_adoption` shows `beat_market: false`, `beat_control: false`; Suite B identity floors (`buy_tier_level` positive excess) are explicitly **not** adoption truth per payload note.
- **Memo utility (stage signal, not a rememo plan):** `memo_utility_rollup` — **69/69** buy-tier memos, `grade_histogram.strong: 69`, full `risk_tags` coverage, **`with_question_outcomes: 0`**, `recurring_open_questions: []`.
- **Produce-layer hunger:** `system_gaps` flags `research_skipped_already_done` (569 skipped as already researched, **`executed: 0`**) and euro_depth focus library **27/42** memos (`focus_library_research`); ladder `dry_run: true` on last run — research did not execute despite `allow_research: true`.

---

EVIDENCE STRANDS
- **Instrumented — paper cohorts:** Four active fair-cost tracks in `learning_tracks_summary` / `churn_health` (`ai_judgment_matched30_fair`, `buy_tier_matched30_fair`, `buy_tier_level`, `buy_tier_level_dca`); `decision_review.applied: false` everywhere; rebalance guards (exit streaks, buffered holds) logging on primary (**9** buffered holdings).
- **Instrumented — archive / offline sims:** `exit_timing_near_miss` / `exit_timing_reconciliation.archive_near_miss` **ready** (hold **829**, swap **848**, swap_replacement_outperformed_rate **0.4269**); `exclusion_universe` priors ready (`ready_for_priors: true`, recommended **u0**); `exclusion_ladder_replay` replays **21** primary log entries (`recommended_return_delta_vs_actual: +0.0087`) but `ready_for_shadow_spawn: false`.
- **Instrumented — trajectory / screening history:** `trajectory_evidence` — **35** snapshots, **1,691** labeled events, 12w hit rate **0.465**; `backtest.run_count: 37`; `simulation` 37-period overlay comparison; `chart_outcome_review` **1,118** buy-tier charts.
- **Instrumented — rebalance replay:** `exclusion_ladder_replay` and `churn_health` decision-review blocks document cost drag and proposed knob emptiness without apply.
- **Thin / missing — live exit-timing:** `exit_timing_cohorts.readiness.ready_for_probability_analysis: false` — hold_recovery closed **9/15**, **swap_rotation closed 0/10** on primary `ai_judgment_matched30_fair` (live rates not comparable to archive per `exit_timing_reconciliation.comparability`).
- **Thin — exit shadow & thesis linker:** `exit_shadow` tracks show **0** closed exits on legacy books; `hypothesis_outcomes` swap sell legs **0** (target ≥5) across assessed tracks.
- **Thin — knob calibration:** `knob_calibration_priors` primary path **7** acted entries, `ready_for_priors: false`.
- **Thin — learning clocks on admitted shards:** `system_gaps.layers.learning_clock` — only **`sp500`** has `filing_ready/learning_ready/trajectory_ready: true`; most admitted markets show observe snapshots (**38–72** unique days) but **null** filing/learning readiness flags.
- **Not instrumented for counterfactual fairness:** `memo_utility_rollup.coverage.with_question_outcomes: 0`; no decision-time frozen bind flags in payload for enacted primary trades.

---

AUTOMATION RISKS
- **Knob auto-apply:** `exclusion_ladder_replay` and `exclusion_universe` both point to **u0** while replay suggests small uplift — auto-spawn or apply would chase noise on **21** entries and **34** week-pairs, not a validated live gate.
- **Breadth before evidence:** **22** admitted library markets with observe sims (`library_policy.observe_sim_include_admitted: true`) while primary has only **23 marks** — scaling weekday shards or research_markets without P1 serve-order risks factory spend (`library_policy.ladder.last_run.research.executed: 0` but maintenance still rotates **21** markets).
- **Agent / research scale:** `research_skipped_already_done` — green **`remaining_weekly_ops_usd: 222.74`** and **`executed: 0`** mask that dedupe (`already_researched_count: 569`, `fresh_memo` skips) may leave **euro_depth** buy-tier memo gap (**15** names without memos in `focus_library_research`) and **no rememo_eligible** (`rememo_eligible_count: 0`) while overlays expect fresh research.
- **AI gate non-binding:** `assessment_scoreboard` `buy_tier_pass_share: 0.8782`, `binds: false` — scaling `min_conviction` or auto-trading would not discriminate candidates until gate tightens or verdict spread widens.
- **Healthy-counter trap on new markets:** `system_gaps.healthy_counter_distrust` — filing parity, memo file existence, and unused budget can read green while **`learning_ready` is null** for euro_depth/asx200/etc.; inheriting the same produce skip pattern would repeat **research_skipped_already_done**.
- **Apply-layer drift:** `system_gaps.layers.apply.wired_missing_committed_verdicts: 1` — one buy-tier wire could miss committed overlay despite **69/69** screen wiring counts.

---

COUNTERFACTUAL GAPS
- **Does the AI filter add value at fund scale?** Not yet — primary vs control **+1.3pp** on a short window with noise verdict; needs **closed episodes / 26+ marks** per `assessment_scoreboard.twins.readiness_gate`. *Artifact:* continued fair-cost paper marks + paired NAV export.
- **Live hold-vs-swap vs archive prior?** Live primary **9** hold closes, **0** swaps; archive says **0.8758** hold recovery vs **0.4269** swap replacement win — cannot blend (`exit_timing_reconciliation`). *Artifact:* live closed swap cohort on `ai_judgment_matched30_fair`.
- **Would exclusion u2–u5 help the primary book?** `exclusion_universe` cumulative alpha negative from **u2** onward; ladder replay best **u0** — cannot answer staged filter without offline sim on **matched-30** log. *Artifact:* tagged rebalance replay report on primary only.
- **Do 1w opinion flips mispredict because of lag?** `trajectory_evidence.weeks_to_realization.within_4w_rate: 0.7489` vs 1w hit **~0.379** — cannot answer 4w-objective scoring without relabeled offline run. *Artifact:* trajectory re-score tables (no new paper book).
- **Does research produce change decisions?** Sunday ladder **`executed: 0`** — cannot attribute next-month excess to rememo/FCF fixes (`latest_analysis_review.executive_summary` lag warning in fragments). *Artifact:* decision log with `revision_id` / bind flags at trade time.
- **Memo schema vs AI judgment track:** All **strong** grades but **`with_question_outcomes: 0`** — cannot test whether unresolved questions predict churn or underwater episodes on primary (**6/17** underwater, all intact losers). *Artifact:* persisted `question_outcomes` on ResearchDocument (weekly loop owns implementation).
- **System probes (unanswered):** `system_gaps.probe_questions` — e.g. whether learning consumers see paid research, whether Sunday rememo included admitted buy-tier, whether dedupe blocks rememo when bodies deepen — no payload field answers these; needs producer/consumer audit run.

---

FRAGMENT CLUSTERING
**Weeder:** `fragment_weeder.drop_count: 0` — no deterministic **DROP** lines; all **48** fragments are **KEEP** (`reason: unique`). Weeding before any cap raise still means manual duplicate review against **691** open deferred items.

**Cluster A — Exit timing, churn, regret** (`frag-20260811-02/03`, `frag-20260811-10/11/12`, `frag-20261129-03`, `frag-20261201-01/02`): Tension between value downgrades and momentum; archive priors vs thin live cohorts; slot-capacity binds trailing-stop wins; sizing/score labs show regime flip and neutral short-term-low leg.

**Cluster B — Stage 2b evidence vs machinery pace** (`frag-20260811-16`, `frag-20260904-01`, `frag-20261007-01`, `frag-20261010-01`): Primary still underwater while infra runs ahead; restarts reset clocks; machinery commit volume vs **23** marks; unconstrained “what if” strategy simplification parked as thought experiment.

**Cluster C — Ops, CI, agent limits** (`frag-20260811-05/19/20/24`, `frag-20260919-01`, `frag-20260923-02/03`): False-green ingest stalls, cloud dispatch limits, narrow auto-merge, maintenance headroom / `MAX_MARKETS_WHEN_CROWDED`, traffic log blind spots.

**Cluster D — Trajectory / exclusion / labeling hypotheses** (`frag-20261108-01/02`, `frag-20261115-01/02`, `frag-20261122-01/02`, `frag-20261129-01/02`, `frag-20260922-01`): u0 vs u2–u5, 4w vs 1w labels, timing_wait mean-reversion, `signal_unchanged` staleness — all hypothesis-only until offline reruns.

**Cluster E — Data PIT & eligibility bugs** (`frag-20261110-01`, `frag-20261110-02`, `frag-20260903-01`): filings_index `index_at` vs session bind; fund operating-decline false positives; chart hole scoring.

**Cluster F — Product / hub / dialogue parked** (`frag-20261014-01/02`, `frag-20261024-01`, `frag-20261030-*`, `frag-20261006-02/03`): Daily hub forks, LLM debrief not_now, hypothesis slate rubric, Oslo/SEC euro notes, news-in-memo dialogue.

**Confident PROMOTE (optional):**
- PROMOTE frag-20261110-01 → **PIT filings_index bind for strategy-book body gate** — index rescans must not invalidate historical sessions. Revisit when: next forward/strategy-book run logs body-bind failures on FTSE buy-tier with bodies on disk.

No other PROMOTE lines without owner triggers (daily hub waits **#1082**, etc.).

---

## INGEST GAP CLOSURE REVIEW

**294** rows in `ingest_gap_closure_pending_review` (plus alias list mirrors). Batch review (representative **run id** per batch):

| Batch | Representative ids | Outcome | Recommendation |
|--------|-------------------|---------|----------------|
| UK eng-idle depth, already sufficient bodies | `trial-20260812-01` (MEGP.L 64→64), `trial-20260812-02`–`05` (VCT.L 67→67, deepen skipped) | **Δ bodies 0** | **DISMISS** — confirms eng-idle trial fires on green names; do not repeat for policy. |
| UK depth with small gains | `trial-20260812-06` (VCT.L **+1**), `trial-20260812-08`–`11`, `15` (**+1** to **+2**) | Modest **Δ** | **DEFER** as historical — note early UK gap-fill worked; current queue should target true zero-body, not `require_outstanding_gaps` on thick indices. |
| Early library gap-closure wins | `igc-20260813-02` JSG.L **+43**, `igc-20260814-03` DOM.L **+45**, similar Aug **igc-20260813-*` / `14-*` | Large **Δ** | **PROMOTE** (already absorbed) — wire “deepen indexed_without_body” as default for **zero-body** buy-tier, not recurring eng-idle probe. |
| Aug–Nov **igc** single-ticker pass (majority) | e.g. `igc-20261129-01` UNA.AS, `igc-20261126-*`, repeated EVN.VI / MT.AS / G1A.DE chains | **Δ bodies 0**, `runtime_cutoff: false` | **DISMISS** bulk — **~263** runs add no new policy signal; close review queue to reduce noise. |
| Zero-body metric-only touches | `igc-20260923-05` IGR.L, `igc-20261006-02` 0968.HK, `igc-20261115-02` G13.SI (`delta_zero_body_buy_tier: 1`, bodies 0) | Accounting flicker, no body gain | **DISMISS** — verify eng chain `eng-20261204-01` / euro_depth UNA.AS handles real gaps instead. |
| Post-engineering reruns | `igc-20260924-04`, `igc-20261026-01`, `igc-20261118-01` | **Δ 0** verification | **DISMISS** after noting eng verification pattern is satisfied. |

**Policy PROMOTE (from trials, human apply):** Require `zero_body_buy_tier > 0` (or indexed-without-body > 0) before scheduling eng-idle `igc-*`, matching open tasks `eng-20261204-01` (euro_depth/UNA.AS) and parked chain tasks — not another **294**-run retrospective loop.

---

PARK
- **FTSE filings_index point-in-time bind** — Use first-body / session-safe `index_at` so strategy-book `key_filing_bodies` does not fail when a rescan post-dates the trading session (65/65 false failures on 2026-11-06 session per fragment evidence). Revisit when: forward or memo job logs buy-tier body-bind failures with `with_body > 0` on disk.
- **26-week evidence-clock freeze on matched-30 twins** — Document owner policy: no primary/control twin restart until `readiness_gate` (48 episodes / 26 marks) unless material bugfix; counters restart bias while `years_to_detect` is already **168+**. Revisit when: next owner-authorized primary re-base is proposed.
- **Oslo Bors newsreader filing source** — Public issuer JSON API for annual/interim attachments; no `.OL` market in library yet. Revisit when: a Nordic market enters `admitted_learning_markets` or euro_depth depth pass stalls on missing exchange-native filings.

---

ACCELERATE
1. **[paper_churn]** Live swap cohort completion on `ai_judgment_matched30_fair` — expected learning value: unlock **swap_rotation** closed episodes (0/10) so live rates can be compared to archive **0.4269** replacement rate under `exit_timing_reconciliation` contract.
2. **[offline_sim]** Archive hold-vs-swap probability strand using `exit_timing_near_miss` (ready, **848** swaps) — expected learning value: prior for whether early rotation beats hold recovery before live cohort matures (human ack `ana-20260921-04` / `ana-20261108-02` queue).
3. **[offline_sim]** Relabel `trajectory_evidence` opinion flips on **4w** realized outcomes (`within_4w_rate` **0.7489** vs 1w **0.3787**) — expected learning value: separate assessment lag from directional error without spawning paper books.
4. **[ops]** Produce-path audit for **`research_skipped_already_done`** — expected learning value: split `fresh_memo` dedupe from true P1 gaps (euro_depth **15** missing memos, `rememo_eligible_count: 0`) before spending **`remaining_weekly_ops_usd: 222.74`** on more skipped Sundays.
5. **[scoring]** Offline family-weight stress on dividend/garp failures (`experiment_assessment` **ana-20260921-02** recommend; loser forensics + **strong_buy→buy** keys) — expected learning value: test tighter quality gates on avoid/buy-boundary names without changing live `assign_signal`.
