# Strategy book signal-day memo job

Observe-only job for registration [section 11](strategy-book-registration.md#11-data-compute-and-the-launch-queue). It asks for a memo when a buy-tier name passes every check except a fresh memo, and on review dates of launched episodes. It does not place a fill, edit a screen, a knob, a paper book, strand A, or N200, and it does not run `decision-review --apply`.

The forward walker is plan step 2.3 and is not built yet. This job and that walker share one entry signal, `src/value_investor/strategy_book_signals.py`. The registration's later name `strategy_book_memo.py` is the package that will read walker output; this step ships the shared signal and the job that evaluates it directly.

## Schedule

`check_strategy_book_memo_job` runs inside `collect_ops_findings`, immediately after the decline check and the sector check. No separate cron.

A session is due when the market's local calendar date (the zone in `session_defaults_for_market`; FTSE and any unmapped market use Europe/London) is after that session. That is "the close has passed" without inventing a close clock. The existing ops-monitor crons already cover the window the registration asks for (after each close, before the next):

- **02:30 UTC** runs before the next Asia / Australia close (ASX cash opens around 23:00 UTC the previous evening and the next local date is already under way by about 05:00 UTC). The workflow gate ignores pre-06:00 UTC successes, so this run does not suppress the morning run (`.github/workflows/ops-monitor.yml`).
- **07:45 UTC** scores the US and European previous session before those markets' next close.
- **13:15 UTC** is the email catch-up. It also calls `collect_ops_findings` when that slot runs.

A forward chart whose latest bar is more than 5 calendar days behind the UTC decision date produces no signal that day (`STALE_CHART_CALENDAR_DAYS = 5`, registration section 3). The cursor advances only through a close that was scored, so a stale chart does not consume the replay window. The CLI `--latest` / `--allow-stale` flags replay those bars for measurement and are not the scheduled path. `--no-persist` leaves the log and the cursor unchanged.

## What it scores

Universe: FTSE 350 (`ftse350`, always included) plus each library market with `is_graduated` true in `docs/data/market_status.json` (registration section 2).

For each due close *t*, every current buy-tier name (`signal` `buy` or `strong_buy` on the newest screen run whose calendar date is strictly before *t*) gets one structured result. Missing input fails closed. Files dated after *t* are not read as a pass. A screen run and a gate store apply only to sessions strictly after their own calendar date (a store dated *t* is `verdict_not_in_force`; a store dated after *t* is `store_after_session`).

| Check | Pass | Constant | Registration |
|-------|------|----------|--------------|
| Part 1 | raw `signal` in `{buy, strong_buy}` | `paper_fund.BUY_SIGNALS` | section 2 |
| Primary RSI | RSI(14) of closes through *t* strictly below 35, via `technical_analysis._rsi` | `RSI_PERIOD = 14`, `RSI_LEVEL = 35` | section 3 |
| Primary low | close equals the minimum of the 10 chart sessions ending at *t* (ties count; shorter history does not fire) | `LOW_WINDOW_SESSIONS = 10` | section 3 |
| Part 2 | operating-decline `verdict` exactly `clear` | — | section 2 |
| Part 3 | `names_by_market[market][ticker].sector_verdict` exactly `sound` | — | section 2 |
| F9-B | `key_filing_bodies`, `fcf_basis_bound`, `overlay_bound`. Key bodies count when the filings index's body stamp (latest of `fetched_at` and the body re-fetch stamps; not `discovery_scan_at` or `listing_refresh_at`) is on or before the session end ([dating](ingest-scan-then-target.md#filings-index-dating)). Library FCF is `free_cashflow` on `screen/latest_signals.csv` when `latest_summary.json` `run_at` is on or before the session close (the inventory's dating). A later CSV is `screen_fcf_after_session`; a missing figure is `screen_fcf_missing`. History run rows do not carry the figure. FTSE still uses the boolean `fcf_basis_overlay` on the run row | — | section 2 |
| Memo | missing, or older than 21 days at the next session | `MEMO_MAX_AGE_DAYS = 21` | section 2 |
| Fill gap | no memo when the next stored bar is more than 5 calendar days after *t*. No stored next bar is not a drop: the memo is for the next close, which may not be on disk yet | `MAX_FILL_GAP_CALENDAR_DAYS = 5` | section 3 |

The pre-registered alternative (RSI(14) below 40 and the close at least 3 percent under SMA(10); `ALT_RSI_LEVEL = 40`, `ALT_SMA_WINDOW = 10`, `ALT_SMA_DISTANCE = 0.03`) is reported as `alternative_entry` and does not request a memo and does not open an episode (section 3). The primary rule has no SMA distance test.

A thinned chart (median calendar gap between stored dates greater than 1 day) fails closed. The registration refuses a thinned tape because it changes RSI(14).

Review dates are session indexes 63, 126 and 189 (`REVIEW_INDEXES`) on launched episodes in `docs/data/strategy_book_observe.json` (section 5). The file does not exist yet, so this path yields nothing. Memo age for a review is read at the review session itself. A review memo does not re-check the price rule or the F9-B binds. Fixture shape the walker can write later: `episodes[]` with `market`, `ticker`, launched (`launched`, `launched_at`, `launch_session`, or `state` `launched`), not closed, and `reviews: [{index, session}]` or `review_sessions` keyed by index.

## Replays on past closes

The decline store, the sector store, filings indexes, and each library market's `latest_signals.csv` (dated by `latest_summary.json`) are single overwritten snapshots. A point-in-time replay of a close before those dates correctly finds nothing: the files are not yet in force, and the job does not pretend they were. The forward job reads the same files after each refresh and before the next close, which is when their dates sit on the session being scored. There is no dating-override flag.

## Call coverage (owner, 2026-12-19)

A second request kind, `call_coverage`, runs beside the signed `signal_day` exception. For every buy-tier name that hits the primary entry rule on a due session (RSI(14) below 35 and a 10-session closing low), regardless of the decline gate, sector gate, or F9-B binds, the job requests a memo when there is no memo within 21 days at the next session that carries a non-null `research_call_63` (the fixed forward call on every research memo). It uses the same runner (`research.runner._process_ticker`), the same `spend_enabled()` gate, the same weekly_ops headroom check and $0.40 estimate, and the same dedupe key `(market, ticker, kind, session)`. If `signal_day` already requested a memo for that close, `call_coverage` does not request twice. Budget skips log `memo_not_ready_budget` and increment `call_skipped_budget`, not the signal-day `skipped_budget` counter used by memo-routine-falling-behind.

Observe-only: no fill, no gate change, `influences_live` false. Owner approval: "Yes, memo every candidate." Sizing is up to about 100 primary-rule candidates a week (~$40 at $0.40) inside the $640 `weekly_ops` ceiling. This is a deliberate owner-approved exception to the rule against widening rememo for thin memos without filing bodies, for strategy-book entry-rule candidates only; N138 off-buy-tier names are untouched.

Log rows use `kind: call_coverage`. Weekly counters: `call_candidates`, `call_requested`, `call_skipped_budget`. Existing `all_but_memo`, `memo_needed`, memo-routine-falling-behind, and `fed` tagging in `strategy_book_memo_use.py` are unchanged — `call_coverage` rows are not signal-day rows there.

## Spend gate

**Spend is on since 2026-11-10 (owner).** `spend_enabled()` in `strategy_book_memo_job.py` reads `docs/data/strategy_book_registration.json` and returns true only when that file exists, `spend_enabled` is boolean true, and a signature is present (`signed_at`, `signed: true`, or a non-empty `signature` string or object). The flag alone does not turn spend on. While it is false every request is logged `action: dry_run` with `estimated_spend_usd` 0.40 and no model call.

The owner turned spend on before forward go-live: "From a spending point of view I am willing to be generous and resource this as much as necessary initially, assess what is useful (and used) and if budget demands prove excessive economise later," then "Lets switch it on now." The switch is logged in `operational_switches` on the seal with the quote, the budget and the review date. It supersedes the signature note and the sealed registration's status line ("spend stays off until go-live"), which recorded the owner's choice at signature; section 11's rule makes this flag the switch, and the sealed text is not edited. `forward_live` is unchanged (false). This job never reads `forward_live`, so memos are written while the forward book still dry-runs.

**Budget.** The `weekly_ops` safety ceiling is $640 a week (`budget.weekly_ops_cap_usd` in `docs/data/library/policy.json`). On 2026-11-22 the owner lifted the practical cap (it was $124.50, and week 2026-W47 had skipped 32 of 137 otherwise-eligible signals at $116.40 of that cap) because Composer credit is spare. $640 is four times the busier of that cap and the previous $160 L694 observe ceiling. Current volume cannot reach it. The same figure is `previous_weekly_ops_cap_usd`, so a cycle-surplus revert does not restore the practical cap. `budget.strategy_book_memo_raise` stays the original $40 sizing note (100 memos at $0.40), not the live skip gate. Sizing: with every gate passing, 29–44 distinct buy-tier names a week hit the entry rule with a missing or stale memo (ISO weeks 43–45 of 2026), $12–18 a week. The registration's after-gates estimate is 25–35 ($10–14). The pool is shared with the Sunday bundle and ladder research, so the headroom check below still applies, and it only bites above the safety ceiling.

The job writes a memo only for the signed exception: a name that already passes parts 1–3 and the other three F9-B binds (key filing bodies, FCF basis, overlay), when the memo is missing or older than 21 days, and a launched episode at review index 63, 126, or 189 whose memo is older than 21 days. A name without filing bodies fails F9-B and gets no memo. Spend does not reach thin memos without filing bodies. The FTSE holdings∪buy-tier `memo_recent` gap stays an observe-only finding. N138 (off-buy-tier zero-filing memos) is untouched.

**Zero requests at switch-on are not low demand.** On the 2026-11-10 run every entry-rule hit (83 in ISO week 45) failed Part 2 and Part 3 as `store_after_session`. `check_operating_decline_gate` and `check_sector_headwind_gate` rewrite their stores with `as_of` set to the run date just before this job, and this job scores closes before the run date, so the in-force rule (a verdict applies strictly after its `as_of`) never passes. `all_but_memo` and `memo_needed` stay 0 and no memo is requested until the job reads the store version that was in force at each close. The forward job's gate shows the same thing.

When the flag is on, the job checks `weekly_ops` headroom first (`weekday_rememo.DEFAULT_MIN_HEADROOM_USD` of $8 plus the $0.40 estimate, and not `constraining`). A short budget is `action: skipped`, `skip_reason: memo_not_ready_budget` (the registration's label is `memo_not_ready`; the log uses the budget-specific reason). A request calls `research.runner._process_ticker`, the same runner admitted rememo uses. The as-of-only instruction is already appended inside the research agent (plan step 1.3); the job does not build a second prompt. It does not delete an existing memo. Estimated spend is recorded on `weekly_ops` only after a successful `requested` row.

A second run for the same `(market, ticker, kind, session)` does not append another row once a memo was requested. A `dry_run` does not block a later `requested` row if signature turns spend on for that same close. A `requested` row blocks a repeat. A runner-error skip blocks a repeat. A `memo_not_ready_budget` skip does not: it is a deferral, and a later run requests the memo once `weekly_ops` headroom allows.

## Memo routine falling behind

Registration section 12 asks for a warn when `memo_not_ready` exceeds a fifth of a week's otherwise-eligible signals (`MEMO_NOT_READY_MAX_SHARE = 0.2`, strict greater-than, so exactly one fifth does not fire). Otherwise-eligible is `all_but_memo`. `memo_routine_falling_behind` returns no finding while `spend_enabled` is false, because dry runs are not budget skips. The function is called on every ops-monitor pass and is live since spend went on (2026-11-10). The finding does not rememo or ingest.

## Spend review

Generosity at switch-on is not a silent default. Every 4 weeks (first 2026-12-08; the date is `operational_switches[].review.next_review_on` on the seal) the owner reviews spend against use ([human task](human-tasks-checklist.md#monthly) `monthly-strategy-book-memo-spend-review`) and keeps, lowers or raises `budget.strategy_book_memo_raise`.

The 2026-12-08 review restored the admitted body-lag rememo cap of 3 (a cross-market total; each market stays weekday 3, catch-up at most 5). The temporary cap of 10 was used once, by the 8-name pass on 1 Dec; every pass from 2 to 9 Dec selected 3 names or fewer (N281, closed). This review does not rememo thin memos without filing bodies, N138, or the observe-only FTSE holdings∪buy-tier `memo_recent` gap.

Input: the info finding **Strategy book memo spend this week** (`strategy_book_memo_spend.memo_spend_finding`, called from `check_strategy_book_memo_job`). It reports the latest ISO week's `requested` memos and their $0.40 estimate, budget skips, memo-needed count, the total since switch-on, the `weekly_ops` cap and remaining headroom, whether the review is due, and used/unused counts for that week and since switch-on. It is silent while spend is off.

Each requested row in the memo log carries `fed`, written by the same ops-monitor pass (`strategy_book_memo_use.apply_strategy_book_memo_use`). The pass reads the forward book's stored events and does not walk it again.

| `fed` | What the memo fed |
|-------|-------------------|
| `fill` | The primary entry filled on this memo. It had finished by the fill session's cash close, the verdict did not block, and the episode records that signal-job memo (or no episode is stored). |
| `memo_blocked` | The memo had finished by that close and its verdict blocked the entry. |
| `memo_not_ready` | The memo finished after the fill close, or it was older than 21 days at that close. |
| `nothing` | The signal never reached one of those decisions, or a different memo was the one the book used. Already open, still pending, a shadow column, and the buy-on-signal control are `nothing`. |

Used is `fill` plus `memo_blocked`. Unused is `memo_not_ready` plus `nothing`. A review-date request is `nothing`: it is not an entry decision. Tags follow the primary column only. The pass does not rememo, ingest, or change a fill, a bench slot, or an exit challenger. `ftse-strategy-book-memo --show-use` prints the totals and does not write.

## Stores and findings

| Path | Role |
|------|------|
| `docs/data/strategy_book_memo_log.jsonl` | Append-only for new requests. Ticker, market, kind (`signal_day` / `call_coverage` / `review_date`), session, action (`dry_run` / `requested` / `skipped`), skip reason, memo finish time and verdict when a model ran, estimated spend, `inputs` (repo-relative path and SHA-256 of each file read), `data_commit`. A requested row also has `fed` (`fill`, `memo_blocked`, `memo_not_ready`, or `nothing`), rewritten in place when that tag changes. |
| `docs/data/strategy_book_memo_job.json` | Last run per market, counts by ISO week and market (signals, all-but-memo, memo needed, dry-run requests, estimated spend), and that week's memo-needed count versus the 25–35 estimate (registration section 11). |

Both paths are in `GHA_COMMIT_OPTIONAL` (`scripts/gha_commit_ops_monitor.sh`). Ops-monitor commits them with the other observe stores. The memo files themselves (`research/<ticker>/` under the FTSE data folder or the name's library screen folder, not `sources/`) are listed in the summary's `written_paths` for that run, and the same script commits them as owned paths. Before 2026-11-10 they were not committed: the first three paid memos (SCT.L, ASY.L, NWS.AX on the forced run of 2026-11-10) were logged as `requested` but their files were lost with the runner.

Findings (`category: research`, `auto_fixable: false`). The job itself performs the signed-exception write above. These findings do not rememo the FTSE holdings∪buy-tier `memo_recent` gap, thin memos without filing bodies, or N138, and they do not ingest or change a fill:

| Title | Severity | When |
|-------|----------|------|
| Strategy book memo job refreshed | info | Every run. Counts and the first few tickers. |
| Strategy book memo job failed | warn | The job raised, or a market reported an error. |
| Strategy book memo job not run on a weekday | warn | UTC weekday and `last_run_at` is missing or before today. A weekend does not warn. |
| Strategy book memo routine falling behind | warn | Spend is on and budget skips exceed one fifth of the week's otherwise-eligible signals. Inert while spend is off. |
| Strategy book memo spend this week | info | Spend is on. Week's requested memos and estimated spend, budget skips, total since switch-on, `weekly_ops` headroom, review date, and used/unused counts ([spend review](#spend-review)). |

None of these findings mint an engineering task or widen rememo past the signed exception.

## CLI

Drill-down only. `ftse-strategy-book-memo` (`strategy_book_memo_cli`). `--latest N` replays the last N qualified closes per market, including stale charts, and `--no-persist` prints the summary without writing the log. Do not point a measurement replay at the committed log: it would advance `last_session` and mix a one-time historical burst into the week's rate.

A `memo_not_ready_budget` row is not replayed by the next due-close pass once `last_session` has moved past that close. Each ops-monitor pass retries open skips in two passes before scoring new closes: **imminent** skips whose fill close is still in the future, then **past-fill** skips whose fill close has passed, both using the pinned `latest_signals.csv` / `latest_summary.json` recorded on the skip (same restore rules as catch-up). Ops-monitor uses a shallow `actions/checkout` (depth 1); before checking out a pinned screen file, `restore_pinned_screens` runs `git fetch --depth=1 origin <data_commit>` when that SHA is missing. If fetch still fails, the memo job records **Strategy book memo job failed** with the skip reason and continues scoring today's signal-day closes rather than crashing the ops-monitor check. New requests are sorted with **holdings first**, then the soonest fill close. A market's `last_session` cursor is not cleared when a run scores zero closes. Dispatch **Strategy book forward** with `memo_budget_catchup` only for a one-off bulk replay or publish onto `main`; the scheduled job already replays past-fill skips when `weekly_ops` headroom allows. The catch-up workflow checks out the screen snapshots recorded on each skip, requests memos, then puts those files back. It appends new log rows onto `main` and copies the memo files. It does not publish screen snapshots, `policy.json`, or vendor source files, and it does not set `influences_live`. A name that no longer passes the filing-body gate stays a budget skip. The week's estimated spend stays on the runner checkout until the $640 ceiling is on `main`, so `main`'s ledger does not go over the old cap in the meantime.

After each live forward walk (`strategy-book-forward.yml`, 17:45 and 21:30 UTC), the same job requests memos for primary `pending_fill` signals from the observe store (`signal_day` when F9-B passes except memo; otherwise `call_coverage` when the entry rule fired). That closes the gap between the ops-monitor memo slot (before today's chart refresh) and the fill bar. Spend, `weekly_ops` headroom, and `influences_live` follow the rules above.
