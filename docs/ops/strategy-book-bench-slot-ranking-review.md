# Strategy book bench seal — slot ranking (A1, 2026-12-27)

**Status: SIGNED 2026-12-27 — `skip_stale_rank_composite` sealed as the fifth bench column.**  
**Book:** `owner-strategy-book-v0` ([registration](strategy-book-registration.md))  
**Review id:** `bench-slot-ranking-a1-2026-12-27`  
**Seal record:** `bench_seals` in [`docs/data/strategy_book_registration.json`](../data/strategy_book_registration.json)  
**Owner approval:** Buy-tier ranking recommendation A1 (Project store `docs/buy-tier-ranking-recommendations.md`, 2026-12-27); primary fills stay `(fill_session, ticker)`.

## Bench cap amendment (owner, 2026-12-27)

Registration section 8 previously capped the challenger bench at **four** columns (full after `trend_not_falling`, 2026-11-10). At this version review the owner approved **five** columns so `skip_stale_rank_composite` could seal without retiring an incumbent. Code: `strategy_book_rules.BENCH_SLOTS = 5`. Recorded on the `skip_stale_rank_composite` row in `bench_seals`.

## What this review is

A version review seal under the [single track](strategy-reorientation-plan.md#single-track-to-live-owner-2026-11-04): it adds one **observe-only filter challenger** that scores a counterfactual slot order. It promotes nothing and does not change primary entry, exit, gates, or slot fills. Scoring uses **fair-cost episode %** on the book's **fixed 100-unit stake** ([fair-cost-primacy](fair-cost-primacy.md)).

## Learning question (frozen)

Among **primary episodes the book actually filled**, does counterfactual slot order (skip the bottom fifth by `weeks_at_signal` among prior signals, then rank by `composite_score` within each fill day) identify a kept subset with higher **matched excess** at 48+ mature episodes than the full primary set?

**Limitation:** This is a filter challenger on opened primary entries only. Names the primary **skipped for lack of a slot** never become primary episodes; this column cannot open them and cannot credit a name the registered book turned away. Slot-order uplift at the book level is inferred only from which **filled** entries would still win slots under the counterfactual order.

## The sealed rule

The text below is hashed into the seal (`rule_sha256`):

> skip_stale_rank_composite is a filter challenger. It keeps a primary entry when that entry would receive one of the twenty slots under a counterfactual slot book that uses the same entries and exits as the primary. First, drop any signal whose weeks_at_signal at the signal session lies in the bottom fifth among all primary entries with a known weeks_at_signal whose signal session is strictly earlier in the walk (percentile below 0.2; fewer than five such prior entries means no staleness drop). Missing weeks_at_signal is not dropped by this step alone. Among the survivors, offer signals on each fill session in order: higher composite_score at the signal session first, ties by ticker ascending; across fill sessions, earlier fill_session first. The column opens no new episode and is scored under registration section 8 bench rules: 48 counted mature episodes, mean return of kept entries minus mean of all book entries, 2.5 entry-week standard errors, both halves same sign, and capital-days return not below the primary's.

Code: `strategy_book_rules.REVIEW_BENCH`, `strategy_book_slot_ranking_bench`, `strategy_book_observe.walk_book` (bench flags before boards).

### `weeks_at_signal` skip direction (design evidence)

`weeks_at_signal` is the count of **consecutive** prior screen runs on which the name held the same `buy` / `strong_buy` signal ([`signal_stability.py`](../../src/value_investor/signal_stability.py), US rehearsal registration §counts). **Low** values mean a **new or recently reaffirmed** buy-tier membership; **high** values mean the name has sat on the buy tier for many weeks.

US rehearsal selection fifths on mature primary episodes (`docs/data/strategy_book_us_rehearsal.json`, development window): median fair-cost return rises from **fifth 5 (lowest weeks)** **~0.56%** to **fifth 1 (highest weeks)** **~2.53%** (**~2.0 pp** top−bottom spread; matches the buy-tier ranking report). The skip therefore drops the **bottom fifth = lowest `weeks_at_signal`**, i.e. the shorter-tenure tail that underperformed in development — not the long-tenure names.

## Why this candidate

US selection-board fifths and the slot-ranking lab (L691) pointed at `weeks_at_signal` and `composite_score` as modest separators; the registered fill order is unexamined when slots are scarce. Forward confirmation needs the section 8 bench bar (≥48 counted mature, 2.5σ, both halves).

## Forward exercise so far (snapshot)

On the committed forward observe store as of the seal date: **2** fill sessions had more same-day primary signals than free slots at the start of that fill day (partial contention); **23** primary signals in the fill replay would lose a slot to the cap when replaying registered order across **106** primary episodes with `fill_session` (**17** `skipped_no_slot` on the candidate ledger). Bench flags run on every walk; promotion metrics stay thin until mature episodes accumulate.

## After the seal

- Every forward walk sets `bench.skip_stale_rank_composite` on primary episodes and includes the column on the bench board.
- `docs/data/strategy_book_slot_ranking_bench.json` summarizes kept share and promotion progress; ops-monitor reports **Strategy book slot-ranking bench refreshed** when the store is fresh ([runbook](strategy-book-slot-ranking-bench.md)). A failed refresh after observe write is isolated: logged on forward status errors and surfaced as **Strategy book slot-ranking bench unreadable**.
- Promotion, if ever warranted, is a **new** `registration_id` that changes slot order only — not a mid-flight edit of v0 fills.