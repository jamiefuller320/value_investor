# Strategy book candidate counterfactual ledger

Owner, 2026-12-20. Observe-only instrument (`candidate-counterfactual-v0`).
`influences_live` is false. Every board block carries `leading_only: true` and
must not feed promotion, thickness, or any gate.

**Learning question:** Among strategy-book entry-rule candidates on each signal
day, do fills, slot-skipped names, and gate rejects separate on fair-cost
episode % at short forward horizons — so missed buys and good skips surface
before closed-trade maturity?

Spec: Project store `docs/faster-learning-options.md` (ranked option #2,
candidate ledger).

## What it records

On each strategy-book **signal day**, every primary entry-rule candidate the
book considered:

| Field | Meaning |
| --- | --- |
| `disposition` | `filled`, `skipped_no_slot`, or `gate_rejected` (same enumeration as memo-ranking shadow / memo Call63) |
| `skip_reason` | `taken`, `book_full`, or the gate name (`operating_decline`, `sector_headwind`, F9 bind, …) |
| `fill_session` | Actual fill when filled; otherwise hypothetical next chart session after the signal |

Append-only first-seen rows land in
`docs/data/strategy_book_candidate_counterfactual_ledger.jsonl` (disposition
and skip reason are not rewritten on later runs).

## Scoring

- **Primary metric:** fair-cost **episode %** on the **fixed-stake v0** basis
  (`stake_units` = 100; see [fair-cost-primacy.md](fair-cost-primacy.md)).
- **Horizons:** 10, 21, and 63 chart sessions after the (hypothetical) fill
  close — **hold-to-horizon marks** (`basis: hold_to_horizon_mark_ignores_actual_exit`),
  aligned with the [weekly leading board](ops-monitor.md#strategy-book-weekly-leading-board).
- Pending until the chart reaches the horizon; never zero-filled.
- `matched_excess_*` on each candidate row is report-only context (Call63
  instrument uses matched excess as its primary outcome).

## Related instruments (not duplicated)

| Instrument | Role |
| --- | --- |
| Weekly leading board | Filled primary episodes only — cohort medians at 10/21/63 |
| Memo Call63 (`memo-call-v0`) | Same candidate set; Call63 vs matched excess @20/63 |
| Regime-wait shadow | Macro entry-delay paired test on below-regime signals |

## Store

`docs/data/strategy_book_candidate_counterfactual_ledger.json` — counts, boards
(`by_disposition`, `missed_buys_skipped_vs_filled`, `gate_reject_counterfactual`,
`by_gate`), and the full scored `candidates` list.

## Ops monitor

| Finding | When |
| --- | --- |
| **Strategy book candidate counterfactual ledger refreshed** (info) | After a successful daily refresh |
| **Strategy book candidate counterfactual ledger failed** (warn) | Exception during refresh |

`check_strategy_book_candidate_counterfactual_ledger` runs from daily
`collect_ops_findings` immediately after the weekly leading board refresh.
`auto_fixable=false`.

CLI (drill-down): `ftse-strategy-book-candidate-ledger --repo-root .` (add
`--no-write` to preview).

## What it does not do

- No live capital, no `forward_live`, no fill or gate change.
- No rememo, no ingest, no engineering queue from the finding alone.
- Does not replace memo Call63, the leading board, or the regime-wait shadow.