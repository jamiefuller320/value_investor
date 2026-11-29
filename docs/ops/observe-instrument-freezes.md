# Observe instrument freezes (owner, 2026-11-29)

Strategy plan principle 5 said that when step 2.3 starts, the owner decides
which observe instruments to freeze
([plan](strategy-reorientation-plan.md#single-track-to-live-owner-2026-11-04)).
This page records that decision and how a freeze works.

## Decision

| Instrument | Decision | Why |
|------------|----------|-----|
| Cue-consumer MFT lab book (`cue_consumer_mft`, the super book) | **Frozen** | Its buy-on-cue, hold-63 policy already runs as the strategy book's buy-on-signal control on the same universe. Its own scores are declared incomparable, so it cannot become evidence for live. Its code (five-lever scoring, the judgment rubric) stays in use by strategy-book reviews. |
| Parallel timing lenses (`parallel_timing_lenses`, L652) | **Frozen** | Runs only on super-book and entry-blind candidates. The strategy book's registration already rules its lens rules out as entry rules. |
| N201 and N206 sealed books | **Keep running** | Their exits no longer go to the [post-sale review queue](post-sale-review-queue.md). Their closed-episode results go to the strategy-book version review as candidate evidence (plan principle 4). |
| Spawn, novelty and cull (N223, N226, N227) | **Queued** | Deferred trigger: two completed version reviews (`completed_count >= 2` in `docs/data/strategy_book_version_reviews.json`). |

## How a freeze works

The record is `docs/data/observe_instrument_freezes.json`. An entry with a
`frozen_at` date freezes that instrument (`value_investor.observe_freeze`).

- The daily refresh keeps the store's prior fields, adds a `frozen` block,
  and sets `pipeline_status` to `frozen`. It records no new marks or entries
  and writes no registration or start-gate files.
- Readers of the store (entry-revisit, observe utilization, the dashboard)
  still see the history.
- Ops-monitor reports a single `info` finding per frozen instrument and
  nothing else: **Cue-consumer MFT lab frozen** and **Parallel timing lenses
  frozen** (`auto_fixable=False`, category `research`).

Do not unfreeze a frozen instrument or back-fill the frozen period. If the
owner wants the idea again, it starts as a new twin or epoch with its own
registration, under plan principle 5
([human tasks checklist](human-tasks-checklist.md#ad-hoc-when-triggered)).

## Version review log

`docs/data/strategy_book_version_reviews.json` lists completed strategy-book
version reviews. Append one row (`id`, `completed_at`, outcome) per completed
review and keep `completed_count` equal to the number of rows. The deferred
triggers on N223, N226 and N227 read `completed_count`.
