# Strategy book bench seal — slot ranking (A1, 2026-12-27)

**Status: SIGNED 2026-12-27 — `skip_stale_rank_composite` sealed as the fifth bench column.**  
**Book:** `owner-strategy-book-v0` ([registration](strategy-book-registration.md))  
**Review id:** `bench-slot-ranking-a1-2026-12-27`  
**Seal record:** `bench_seals` in [`docs/data/strategy_book_registration.json`](../data/strategy_book_registration.json)  
**Owner approval:** Buy-tier ranking recommendation A1 (Project store `docs/buy-tier-ranking-recommendations.md`, 2026-12-27); primary fills stay `(fill_session, ticker)`.

## What this review is

A version review seal under the [single track](strategy-reorientation-plan.md#single-track-to-live-owner-2026-11-04): it adds one **observe-only filter challenger** that scores a counterfactual slot order. It promotes nothing and does not change primary entry, exit, gates, or slot fills. The bench grows from four to five columns; no incumbent is retired. Scoring uses **fair-cost episode %** on the book's **fixed 100-unit stake** ([fair-cost-primacy](fair-cost-primacy.md)).

## Learning question (frozen)

When the 20-slot book is full, do fills ordered by **screen quality plus a weeks_at_signal staleness skip** beat `(fill_session, ticker)` on **matched excess** at 48+ mature episodes?

## The sealed rule

The text below is hashed into the seal (`rule_sha256`):

> skip_stale_rank_composite is a filter challenger. It keeps a primary entry when that entry would receive one of the twenty slots under a counterfactual slot book that uses the same entries and exits as the primary. First, drop any signal whose weeks_at_signal at the signal session lies in the bottom fifth among all primary entries with a known weeks_at_signal whose signal session is strictly earlier in the walk (percentile below 0.2; fewer than five such prior entries means no staleness drop). Missing weeks_at_signal is not dropped by this step alone. Among the survivors, offer signals on each fill session in order: higher composite_score at the signal session first, ties by ticker ascending; across fill sessions, earlier fill_session first. The column opens no new episode and is scored under registration section 8 bench rules: 48 counted mature episodes, mean return of kept entries minus mean of all book entries, 2.5 entry-week standard errors, both halves same sign, and capital-days return not below the primary's.

Code: `strategy_book_rules.REVIEW_BENCH`, `strategy_book_slot_ranking_bench`, `strategy_book_observe.walk_book` (bench flags before boards).

## Why this candidate

US selection-board fifths and the slot-ranking lab (L691) pointed at **staleness** (`weeks_at_signal`) and **screen composite** as modest separators; the registered fill order is unexamined when slots are scarce. Forward confirmation needs the section 8 bench bar (≥48 counted mature, 2.5σ, both halves).

## After the seal

- Every forward walk sets `bench.skip_stale_rank_composite` on primary episodes and includes the column on the bench board.
- `docs/data/strategy_book_slot_ranking_bench.json` summarizes kept share and promotion progress; ops-monitor reports **Strategy book slot-ranking bench refreshed** when the store is fresh ([runbook](strategy-book-slot-ranking-bench.md)).
- Promotion, if ever warranted, is a **new** `registration_id` that changes slot order only — not a mid-flight edit of v0 fills.