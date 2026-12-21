# Sibling books

Owner, 2026-12-15. This runbook is the rule. Merging it is the owner's
sign-off. It relaxes "one book at a time" so that up to two sealed sibling
books may run beside `owner-strategy-book-v0` and its promoted successors.
The reason is that one book at a time means a long wait before the next
improvement can start. The comparisons that make a result readable stay.

A sibling is defined here. It is not written into
[`strategy-book-registration.md`](strategy-book-registration.md) or
`docs/data/strategy_book_registration.json`, and it does not change v0's seal.
The plan section this amends is
[Single track to live](strategy-reorientation-plan.md#single-track-to-live-owner-2026-11-04).

## Why

The primary book has to finish a question before a different question can
start, if only one book runs. A sibling starts the next question while the
primary keeps running. Two siblings is the cap, so the set stays small enough
to compare.

The live route does not change. A result is still read on matched excess, on
dates both books were running, with uncertainty from weeks rather than from
single trades. What a sibling does not speed up is in
[What this does not fix](#what-this-does-not-fix).

## Live route

`owner-strategy-book-v0` and the versions promoted from it stay the only route
to live capital. A sibling is forward, observe-only and paper. Each entry is
a fixed stake of 100 units
([fixed-stake v0](fair-cost-primacy.md#fixed-stake-v0-default-new-observe--models)).
A sibling is never mirrored to the Trading 212 demo account. `influences_live`
stays false. A sibling does not open live capital, and it does not change the
primary's fills.

## Cap

At most two sibling books run at once, besides the primary and its bench.
Each one is sealed before any score is read:

- its own `registration_id`
- frozen before scoring
- provenance hashes of the inputs on each record, committed with those inputs,
  the same way v0 stores them

A sibling is never edited mid-run. A changed rule is a new sibling. The old
one is frozen with its history. Sealing a third sibling waits until one of
the two running siblings has been frozen.

## One difference from the primary

Each sibling differs from the current primary in exactly one respect:

- the universe (for example, adding names), or
- one entry rule that changes which names enter

Exit variants, and entry filters that score the primary's own entries, stay
on the bench. Those comparisons are paired on the same trades, so they read
faster. They do not become siblings. A sibling does not change the exit and
the universe in the same registration.

## Same scoring

A sibling uses the primary's costs table, stake, fills and cooldown. Maturity
is 63 sessions, the same as the primary. It uses the same boards and the same
thickness gate: 48 counted mature episodes, at most 6 from any one entry week
([registration section 9](strategy-book-registration.md#thickness-gate-proposed-and-the-owners-decision)).
Meeting that gate does not promote the sibling. Promotion needs the bar in
[Promotion bar](#promotion-bar).

## Comparisons

Siblings are compared with the primary only on dates both were running.

The primary measure is median matched excess: each episode's return minus
holding the same market's buy tier over the same dates. That removes most of
the market's move, so a wider universe is not credited for a rising market.

Where a universe sibling shares a name with the primary, that episode must
match the primary's episode exactly: same fill, same exit, same return. That
match is a wiring check. A mismatch is a warn finding. The sibling's own
question, when the difference is added names, is whether those added names do
as well as the primary's names.

An entry-rule sibling is compared on the same overlap and the same measure.
The exact-match check is for a universe sibling, where the shared names are
supposed to be the same trades.

A name both books traded is one trade. It is not counted twice as independent
evidence: not twice toward the 48, and not as two separate week-clusters in
the standard error. Shared episodes that match contribute the same excess to
both medians, so the gap between the medians comes from the names that differ.

## Promotion bar

A sibling may be promoted only when its median matched excess beats the
primary's on the overlapping dates by at least 2.5 standard errors.

The standard error comes from resampling whole ISO entry weeks. Trades bought
in the same week move together, so a week is the resample unit, not a single
trade.

The sibling also needs:

- at least 48 counted mature episodes
- at most 6 of those episodes from any one entry week
- the same sign in both halves of the overlap

Shared-name episodes are not counted twice, as
[Comparisons](#comparisons) says.

## Version review

The ordinary review is unchanged: at the primary's thickness gate, then at
most every 26 weeks. The owner reads the same evidence pack as today
([registration section 8](strategy-book-registration.md#8-scoring)): overall
and per-market boards, both controls, the bench, the selection board, the
gate-rejected shadows, the US rehearsal, strategy-book reviews and five-lever
scores, the post-sale notes, deferred ideas tagged `strategy-version-review`,
and the closed episodes of the N201 and N206 books. When a sibling is
running, the pack also includes the overlap comparison.

A sibling that has reached its own thickness gate and cleared the
[promotion bar](#promotion-bar) may trigger that review early, instead of
waiting for the primary's gate or the 26-week cadence. Ops-monitor raises an
info finding. The finding does not promote anything (F8).

At the review the owner may promote at most one change, whether a bench
challenger or a sibling, or promote none. A promoted book becomes a new
`registration_id`. The old version is frozen with its history.

The info finding, the overlap board and the shared-name check are not wired
yet. They are required before the first sibling starts. See
[Before the first sibling starts](#before-the-first-sibling-starts).

## Data priority

A sibling joins the existing launch queue. P1 serve order is unchanged
([AGENTS.md](../../AGENTS.md)): open positions on the strategy book, then
signal-day names, then feeder and control books, then accepted F3 repairs,
then the launch-queue head, then waiters.

A sibling never starves holdings, signal-day names, feeder and control books,
or the primary's universe. Its extra names wait behind those. Sealing a
sibling does not move it to the head of the queue.

## What this does not fix

Maturity is still 63 sessions per trade. A small difference, about 2 points
per trade, still takes a long time to read. The plan already states that
([learning rate](strategy-reorientation-plan.md#single-track-to-live-owner-2026-11-04)).

Siblings run iterations side by side. They do not speed any single test. The
question already running on the primary still waits on its own mature
episodes.

## Sealing a sibling

The owner signs each sibling's registration before any score is read. At most
two sibling books run at once. The signature freezes that sibling's one
difference, its `registration_id` and its provenance rule. It does not edit
v0.

This runbook's merge signs the rule. It does not seal a sibling. The catalogue
candidate below stays unsigned until its prerequisites are met.

## Sealed pair: cash-limited FTL (2026-12-20)

Both sibling slots are the **cash-limited fail-to-launch pair**
(`cash-limited-ftl-pair-v0`). Owner approved departing from
[fixed-stake v0](fair-cost-primacy.md#fixed-stake-v0-default-new-observe--models)
for this experiment.

| Slot | Registration | One difference from twin |
| --- | --- | --- |
| 1 | `sibling-cash-limited-ftl-primary-v0` | Session-63 fail-to-launch **on** |
| 2 | `sibling-cash-limited-ftl-no-deadline-v0` | Session-63 fail-to-launch **off** (`ladder_no_deadline`) |

Shared rules: every `owner-strategy-book-v0` primary buy signal (same fill
sessions), cash-limited sizing, pseudo-deposit ramp, cold start 2026-12-20.
Never mirrored to demo; `influences_live=false`. Daily refresh:
[strategy-book-cash-limited-ftl-siblings.md](strategy-book-cash-limited-ftl-siblings.md).

The catalogue-universe sibling (N297) remains queued until bind rows exist; it
cannot use these slots until this pair is frozen.

## First candidate: the catalogue universe

Pending. Not sealed, and not started.

The universe is the primary's universe plus Trading 212 catalogue buy-tier
names (`buy` or `strong_buy` handoffs in
`docs/data/library/catalogue_explorer.json`) that meet F9-B: filing bodies, an
FCF basis, overlay bind, and a fresh memo. Every other rule matches the
primary.

Two things come first:

1. Catalogue names need dated screen rows, a decline verdict, a sector
   verdict, an FCF basis and a research overlay. Today they have filings only.
2. Catalogue names need a screen history, so a rolling re-screen is needed. A
   book cannot score a universe that has no as-of screen.

This candidate is queued as N297 (category `not_now`, section research,
tags `strategy-version-review`, `sibling-book`, `catalogue`). Revisit when
this rule has merged and those bind rows exist. Do not build the book in
the rule change.

## Before the first sibling starts

Three pieces of wiring are required before the first sibling scores, and they
are not in this change, because no sibling exists yet:

- the shared-name wiring check (a mismatch is a warn finding)
- the overlap-date comparison board
- the early-review info finding

They are queued as N298. The revisit trigger is the first sibling
registration being sealed. Ops-monitor does not raise them until that wiring
lands. Nothing promotes itself (F8).
