# Strategy book memo Call63 scoring

Owner, 2026-12-19. Observe-only instrument (`memo-call-v0`, sealed
2026-12-19). Report-only. `influences_live` is false. It does not change a
fill, gate, rememo request, or ingest job.

**Learning question:** Do research memos' 63-session relative calls (Call63)
on strategy-book entry-rule candidates rank those names' subsequent matched
excess, so that names called outperform beat names called underperform?

## Seal

- Epoch `memo-call-v0`; rules hash in `strategy_book_memo_calls.json` →
  `rules_sha256` (pinned in unit tests).
- Candidates: every strategy-book **primary** entry-rule hit on a buy-tier
  name — filled, skipped-because-full, and gate-rejected — same enumeration as
  the memo-ranking shadow (`collect_candidates`).
- **Call cutoff:** latest research revision whose timestamp is at or before
  the fill-session cash close, and whose `updated_at` is no more than 21 days
  before that close. Field `research_call_63` on the revision document (or
  legacy `research.json` when no timeline exists).
- **Outcomes:** gross return from the fill close to +20 and +63 chart sessions
  after the fill, minus the equal-weight buy-tier basket over those sessions
  (whole-screen fallback when buy-tier count &lt; 5). Pending until the chart
  reaches the horizon — never zero-filled.
- **Ledger:** append-only
  `docs/data/strategy_book_memo_calls_ledger.jsonl` — one row per
  `(market, ticker, signal_session)` the first time a call is resolved; later
  runs do not rewrite the recorded call.

## Store

`docs/data/strategy_book_memo_calls.json` — counts, boards, readout,
`influences_live: false`.

Boards include means/medians by call level, top-minus-bottom spread
(strong_outperform+outperform vs underperform+strong_underperform) with a 90%
block-bootstrap interval over ISO entry weeks (seed and draws in `RULES`),
mean same-week Spearman correlation of call points vs 63-session matched
excess, parallel boards for `research_verdict` and `research_confidence`, and
splits by memo-quality grade and market.

## Readout gate

`awaiting_data` until at least **200** matured 63-session calls across **12**
ISO entry weeks with **30** in the top call pair and **30** in the bottom pair.
Then:

| Verdict | Rule |
| --- | --- |
| `calls_discriminate` | Bootstrap interval lower end &gt; 0 |
| `no_discrimination` | Interval spans 0 |
| `calls_inverted` | Interval upper end &lt; 0 |

Readout is report-only; it never changes a fill, gate, or memo.

## Ops monitor

| Finding | When |
| --- | --- |
| **Strategy book memo calls refreshed** (info) | After a successful refresh (counts, coverage share, readout) |
| **Strategy book memo calls coverage low** (warn) | Last ISO week's call coverage &lt; 80% (only after 2026-12-28) |
| **Strategy book memo calls failed** (warn) | Exception during refresh |

`check_strategy_book_memo_calls` runs from daily `collect_ops_findings`
immediately after the memo-ranking shadow check. `auto_fixable=false`.

CLI (drill-down): `ftse-strategy-book-memo-calls --repo-root .` (add
`--no-write` to preview).

## What it does not do

- No live capital, no `forward_live`, no fill or gate change.
- No rememo, no ingest, no engineering queue from the finding alone.
- Does not edit research memos or backdate `research_call_63`.