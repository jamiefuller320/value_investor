# Strategy book version-review pack (generated)

Observe-only helper for [plan rule 4](strategy-reorientation-plan.md#single-track-to-live-owner-2026-11-04)
(**versions, not ideas**). When a version review is due, ops-monitor drafts evidence so the owner
decision stays cheap and sign-safe.

## What it does

`check_strategy_book_review_pack` (daily ops-monitor) calls
`refresh_strategy_book_review_pack`, which:

1. Always writes `docs/data/strategy_book_review_pack.json` (`due`, trigger, thickness counts,
   paired comparison columns, bench challengers, promotion shortlist). Every figure cites its
   store path and JSON key.
2. When `due` is true and no pack exists yet for that review id, writes
   `docs/ops/strategy-book-version-review-<n>-pack.generated.md`.
3. Never overwrites a hand-written `strategy-book-version-review-<n>-pack.md` or an existing
   generated pack for that review.

It does **not** promote, edit `strategy_book_registration.json`, or change fills or exits.
No LLM calls. `influences_live=false`.

## Due triggers

| Trigger | When |
|---|---|
| `thickness_gate` | First review only (`completed_count == 0`) and `boards.thickness_gate.ready` on the forward observe store |
| `calendar_26_weeks` | After the first completed review, when ≥26 weeks have passed since the last logged review |
| `none` | Otherwise |

Sign convention: observe `boards.paired_exits.*.mean_difference` is **primary minus challenger**;
the pack and generated markdown express **challenger minus primary**. Bench
`mean_difference` is **kept minus all** (already challenger-minus-primary for filter challengers).
`capital_days_difference` on paired exits is **column minus primary** as stored.

Bench promotion eligibility reuses `boards.bench.<column>.promotion_bar` from
`strategy_book_observe._bench_report`. Comparison exits (`draft_v0_exit`, `ladder_no_deadline`, …)
get the same bar computed from forward episodes: challenger-minus-primary paired mean, entry-week
SE, ≥48 **counted** pairs (provenance present, ≤6 per ISO entry week), both halves same sign via
`period_halves`, and `capital_days_difference` ≥ 0. The shortlist ranks bench and comparison
candidates that met their bar by `t = mean / SE` (at most one recommended).

## Ops-monitor findings

| Title | Severity | When |
|---|---|---|
| **Strategy book version review due** | warn | `due` and review not yet logged |
| **Strategy book review pack refreshed** | info | Store refreshed; not due or already decided |
| **Strategy book review pack failed** | warn | Exception or missing observe store |

## Decide a due strategy-book version review from its generated pack

When the due finding fires, complete the human task
**Decide a due strategy-book version review from its generated pack** in
[human-tasks-checklist.md](human-tasks-checklist.md#decide-a-due-strategy-book-version-review-from-its-generated-pack).
Read the generated markdown and JSON store, then log the decision in
`docs/data/strategy_book_version_reviews.json`. Promote at most one sealed change, or none.

## CLI (drill-down)

```bash
PYTHONPATH=src ftse-strategy-book-review-pack --repo-root .
PYTHONPATH=src ftse-strategy-book-review-pack --repo-root . --json
PYTHONPATH=src ftse-strategy-book-review-pack --repo-root . --print-markdown --no-persist
```

Scheduled path: ops-monitor `collect_ops_findings` → `check_strategy_book_review_pack` (after
`check_strategy_book_reviews`).

## Related stores

- Forward evidence: `docs/data/strategy_book_observe.json`
- Completed reviews: `docs/data/strategy_book_version_reviews.json`
- Registration seal: `docs/data/strategy_book_registration.json`
- Hand-written pack template example: [strategy-book-version-review-1-pack.md](strategy-book-version-review-1-pack.md)