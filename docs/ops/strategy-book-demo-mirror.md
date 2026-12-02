# Strategy book demo mirror

Observe-only copy of the strategy book's **primary** orders onto a Trading 212
**practice** account, plus a raw-price ledger. Plan step 5.1. Learning
question: when those orders are real orders sent just before the fill
session's close, how do the fills (price, time, fill rate, partials,
rejections) differ from the book's assumed close fills and assumed spread,
and does the raw-price ledger reconcile to the demo statement?

The book keeps scoring on adjusted closes. This ledger does not feed the book,
its scores, the registration, or any knob. `influences_live` is false.

Registration (read, not edited): [strategy-book-registration.md](strategy-book-registration.md)
sections 3 (entry and fill), 4 (exit), 6 (limits), 7 (costs) and 8 (scoring).
Plan: [strategy-reorientation-plan.md](strategy-reorientation-plan.md) step 5.1
and principle 6 (execution starts early). Phase 3 step 3.2 uses these fills as
the paper implementation check. Ops row: [ops-monitor.md](ops-monitor.md).

## What is mirrored

Each run reads `docs/data/strategy_book_observe.json` and writes
`docs/data/strategy_book_demo_ledger.json`.

A row is a candidate when it is one of:

- an observe **event** with `kind` `pending_fill` (the forward walker records
  the signal here; the episode does not exist until the next close fills it)
- an episode whose `status` is `pending_fill`, if a later walker writes one
- an **open** episode with `pending_exit` set (exit signalled, sale not filled)

Only the **primary** column is sent. Comparison, control, bench and shadow
columns are stored as `not_mirrored` / `not_primary`.

A primary row is sent only when all of the following are true. Anything else
is `not_mirrored` or `insufficient_data`, and no price or quantity is invented:

| Gate | Reason |
|---|---|
| Book `t212_listed` is false, or the overlay is not a `catalogue_hit` | `not_listed` |
| Book `t212_listed` is `unknown`, or the overlay `updated_at` is missing or older than 35 days on the signal date | `t212_unknown` |
| Catalogue hit but no Trading 212 ticker | `unmapped_instrument` |
| Signal-session chart close missing | `insufficient_data` (`no_signal_close` or `no_chart`) |
| Chart has not reached the signal session | `stale_quote` |
| A primary episode with this signal is already `open` or `closed` | `already_open` (the entry catch-up handles it, see [Catch-ups](#catch-ups)) |
| Planning time is after that fill session's registered cash close | `missed_fill_session` |
| The near-close send window for the fill session has passed, but the close has not | `missed_send_window` |
| Stake currency and instrument currency have no rule below | `currency_mismatch` |
| Practice-account currency (known only when a key is present) is missing | `account_currency_missing` (`insufficient_data`) |
| Exit, but the ledger holds no shares from our entry fill | `no_demo_position` |
| Instrument no longer in the catalogue, or a held name vanishes from positions with no sell and no corporate-action quantity | `delisted` (event only; no invented cash) |

The overlay is `docs/data/library/t212_coverage/by_market/{market}.json`, the
same catalogue hit the book uses. The mirror does not call the live catalogue
key.

An open primary episode the demo account does not hold is bought by an entry
catch-up, and demo shares the book never filled are sold by an unwind (see
[Catch-ups](#catch-ups)). A `would_place` row that is still unsent when its
fill session closes becomes `missed_fill_session` on the next run.

## Order timing

The book signals on a session close and assumes a **market buy** filled at
the **next** session's close (`fill_session`, registration section 3). The
public API has limit, market, stop and stop-limit orders. It has no
closing-auction order. So the mirror sends shortly before the close instead
(owner, 2026-11-16).

**Send window.** An order is sent only from 40 to 3 minutes before its
session's registered cash close (`session_close` in `strategy_book_rules`;
`send_window` returns `early`, `open` or `closed`). Before the window the
plan row is `waiting` with `wait_reason` `before_send_window` and nothing is
sent. A planned entry or exit whose window has passed before the close is
`not_mirrored` / `missed_send_window`.

The near-close job runs Monday to Friday at these UTC times. Each local close
has at least one slot 15 to 40 minutes before it in both summer and winter:

| UTC | Closes covered |
|---|---|
| 04:40, 05:40 | ASX 16:00 Sydney |
| 15:10, 16:10 | London 16:30, the continent 17:30 CET, Dublin and Lisbon 16:30 local |
| 19:40, 20:40 | New York 16:00 and Toronto 16:00 |

Hong Kong and Singapore have no slot because they have no Trading 212
listing. The forward job (17:45 and 21:30 UTC) still plans, syncs, cancels
and reconciles. It sends only when a row's window happens to be open at that
moment.

**Order we send:** a capped market order, sent as a limit through the signal
close. A buy limit is the signal session's chart close × 1.03; a sell limit
is that close × 0.97, rounded to 0.01 in the instrument's Trading 212
currency. `timeValidity` is `GOOD_TILL_CANCEL`. Quantity is still the stake
divided by the signal close, so the 3% band is not spent on extra shares.

- Buy (entry): positive quantity. Fills at the best price up to the cap.
- Sell (exit): negative quantity. Fills at the best price down to the floor.
- `extendedHours` is left unset, so the order is regular hours only.

The order row keeps `signal_close`, `limit_band`, `sizing_close`,
`send_session` and `instrument_currency`. The plan's `price_basis` is
`signal_session_chart_close_through_band_as_instrument_currency`.

After the fill session's close the mirror cancels any remainder, as before.
An entry that missed its session is bought by an entry catch-up on the next
near-close run, and an exit that missed is sold the same way. See
[Catch-ups](#catch-ups).

**Trade-off.** The band order fills at the market price in the last minutes,
not the closing auction print. Price slippage against the book's close is
the measurement. A move of more than 3% from the signal close before the
send still leaves the order unfilled; the catch-up then buys or sells at
market on the next session, with `sessions_late` recorded.

Review to 2026-12-01 (no rule change): 8 on-time entries were cancelled
unfilled at `fill_window_ended`. Two came before the band existed (FOUR.L on
2026-11-11 and NWSA on 2026-11-13, limits at the signal close). The other six
(ABDN.L, ACS.MC, BARC.L, FRES.L, GEN.L and VLX.L) were all Friday 2026-11-20
signals filled on Monday 2026-11-23. The book's Monday close was 2.7% to 7.1%
above the signal close, so this was one correlated weekend gap. In five of
the six the close was above the 3% limit. ABDN.L closed 0.3% under its limit,
but the price was above it at the 16:12 send. The median move past the
missed limits is +3.8% (`missed_book_move_median_pct`). The band stays at 3%;
the open owner decision below still applies.

**Holiday.** The next weekday is not an exchange holiday calendar. A bank
holiday can be treated as the fill session and the remainder cancelled that
evening. That case is queued ("Use an exchange holiday calendar for the
strategy-book demo fill window").

## Quantity and currency

The stake depends on the demo period (see
[GBP-equivalent stakes](#gbp-equivalent-stakes-from-period-2)). Period 1
staked the book's fixed 100 units of the market's listing currency
(`STAKE_UNITS`, `costs_for_market`): 100 USD, 100 EUR, 100 GBP. From period 2
each entry stakes about 100 GBP, converted into the listing currency first, and
the table applies to that converted stake. Episode percent does not use the
stake. The broker order does.

| Stake currency | Instrument currency | Shares |
|---|---|---|
| same (USD/USD, EUR/EUR, GBP/GBP) | | `stake / signal close`, floored to 4 decimal places |
| GBP | GBX | `stake × 100 / signal close`, floored to 4 decimal places |

London chart files are labelled `GBP`, but the stored closes are pence, the
same unit as Trading 212 `GBX` (4imprint around 4066, ME Group around 103).
The limit is that chart number. It is not divided or multiplied by 100. A
100× unit guess would either never trade or buy about 100× too much. If the
units ever diverge, the order is wrong in a way this job will not silently
"fix".

Trading 212 accepts fractional quantity (their limit-order example is `0.1`).
We send the floored fraction so the cash outlay stays at or under the stake.
A zero after flooring is `quantity_below_minimum`.

### Quantity decimals

Trading 212 limits the decimals per instrument and answers too many with
`/api-errors/quantity-precision-mismatch` ("invalid quantity precision N").
N is the number of decimals allowed. The public instrument metadata
(`GET /api/v0/equity/metadata/instruments`, `TradableInstrument`) has no
precision or minimum-quantity field, only `maxOpenQuantity`.

All 35 precision rejections in the ledger up to 2026-12-01 (GBX, USD, EUR and
CAD) fit one rule: N = floor(log10(price in pounds, dollars or euros)) + 2.
So the smallest quantity step is worth 0.01 to 0.1 of the currency unit, for
example 3 decimals for 4imprint at 4,066p, 1 for ITV at 62p and 3 for NWSA
at 26 USD. Every resend at the broker's N was accepted. The four orders whose
resend was refused (MAB.L, JD.L, BKG.L and the GL9.IR catch-up) were refused
for insufficient funds, not precision. See [Practice-account cash](#practice-account-cash).

- **Before the first send.** A buy, on time or catch-up, is floored to the
  lower of (a) the rule at the sizing price × 0.9 and (b) the per-instrument
  cap learned in the ledger. The 0.9 margin keeps a price just above a power
  of ten on the lower count, because the broker checks its own live price
  (NEM at 100.05 USD allowed 3). On the ledger's rejections the rule gives
  exactly N 34 times and one fewer once (MEGP.L at 100.4p). One fewer
  decimal costs at most 0.1 of the currency unit, so the stake stays at or
  just under 100 units. The row keeps `quantity_sized` (the four-decimal
  amount) and `quantity_decimals`. Sells send the shares held and are not
  floored first.
- **After a precision rejection.** The mirror floors to min(N, one fewer
  than sent) and sends again in the same run. It does this at most 3 times
  (`PRECISION_RETRY_LIMIT`), and the transport paces each POST. The row keeps
  `quantity_requested`, `precision_retried`, `precision_rejections` and the
  last `precision_detail`. The lowest decimals seen are stored per Trading 212
  ticker in the ledger's `quantity_precision` map, also read back from older
  rows' details. Later entries and catch-ups on that name are sized from it.
- **Zero.** If the allowed decimals floor the quantity to zero (a whole-share
  name priced above the stake), nothing is sent. The plan is `not_mirrored`
  with reason `quantity_below_precision`. If that happens partway through
  the resends, the order is `rejected` with `rejection_reason`
  `quantity_below_precision`. Ops-monitor warns
  **Strategy book demo quantity precision rejected**. This is also the warn
  when a buy already sized by the rule is still refused for precision
  (last 7 days).

A row rejected for precision before the resend existed is sent once more
while its fill window is open. Any other rejection is final for that reference
(whole-share resizing is queued as "Resize a rejected strategy-book demo order
to whole shares"). Rejections carry `rejection_reason` (`quantity_precision`,
`quantity_below_precision`, `insufficient_funds`, or none).

### Practice-account cash

Each placing run stores the account summary's `cash` block before any order
as `account_cash` (`available_to_trade`, `reserved_for_orders`). The
practice account had one 5,000 GBP deposit (2026-11-11). Buys of about
5,030 GBP and sells of 135 GBP had used it up by 2026-11-30, with about 50
primary names held at 100 units each. From then on, entries were refused with
"Insufficient funds". Ops-monitor warns **Strategy book demo cash short**
when an order was refused for insufficient funds in the last 7 days. The
mirror does not resize, skip or top up. Refused entries are bought by the
entry catch-up on later near-close runs, up to 5 attempts. Owner: top up the
practice account (human task `adhoc-t212-demo-cash-top-up`). A practice
account cannot take a deposit, so a top-up is a reset: record the new period
afterwards ([Practice-account reset and new period](#practice-account-reset-and-new-period)).

The observe
dashboard (Analysis → Observe → Strategy book, and the compact Automation
queue strip) shows median practice-account slippage versus the book's
adjusted close from `strategy_book_demo_slippage.json`. The strip is
observe-only: it does not feed the book and it does not replace the assumed
half-spread. The deferred idea "Mirror paper fills onto T212 demo account for
measured execution" stays open.

The account-summary currency is checked only when a demo key is present and
placement is on. The API documents that orders execute only in the account's
primary currency and that multi-currency wallets are not supported: the cash
side of every order is the account currency, and Trading 212 converts a
foreign-currency instrument at its own rate. So a GBP practice account sends
US and euro primary entries too (owner, 2026-11-11). Before that, only GBX
names were sent, and US entries such as CRM and FIS had no measured
execution. The order is still sized and priced in the instrument currency
(100 USD of a US name at the signal close in dollars), so price slippage is in
the instrument currency. The plan and order rows carry `fx_conversion` and
`account_currency`. GBP to GBX is not a conversion.

The fill keeps `fx_rate` (`walletImpact.fxRate`), `fx_fee` (the
`CURRENCY_CONVERSION` rows of `walletImpact.taxes`) and `fx_fee_pct` (fee over
the absolute cash impact). The conversion fee is reported apart from price
slippage (`fx_fee_count`, `fx_fee_median_pct`) and does not replace the book's
assumed half-spread. If Trading 212 rejects a converted order, the rejection
is final for that reference like any other, and ops-monitor warns
**Strategy book demo FX order rejected** with the broker's detail.

## Stale quote, delisting, partial, rejection, cancel

There is no pre-trade quote endpoint on the metadata API. "Stale quote" means
the chart does not yet contain the signal session's close. We do not fetch a
live quote and we do not invent one.

| Broker result | Ledger |
|---|---|
| `PARTIALLY_FILLED` | One fill per history `fill.id`. Remainder stays working until the fill session closes, then `DELETE /api/v0/equity/orders/{id}` cancels it. Slippage uses the filled quantity only. |
| `REJECTED`, or HTTP 400 | `rejected`, with `rejection_reason` when known. The same client reference is not sent again, except the in-run floored resends after a quantity-precision rejection (see [Quantity decimals](#quantity-decimals)). |
| `CANCELLED`, or our post-close cancel | `cancelled`. No fill is invented. A partial keeps the shares already filled. An exit remainder is then flattened by a market catch-up on the next run. |
| HTTP 401 / 403 | Stop the run. The row is `auth_blocked` and may be tried on a later run (the order was not accepted). |
| HTTP 429 | The request was refused before it ran. The transport waits for `x-ratelimit-reset` (5 s when absent, at most 30 s) and retries up to 3 times. Still refused: `rate_limited`, plan `would_place` with reason `rate_limited`, sent again on the next run. |
| Network error, HTTP 408 or 5xx | `submit_unknown`, with the error text in `detail`. See the unknown-result rule below. |
| Position disappears with no sell and no corporate-action quantity | `delisting` event. Quantity is not zeroed and no cash value is invented, so reconciliation stays a mismatch until a real event explains it. |

History fill types other than `TRADE` (`STOCK_SPLIT`, `SPIN_OFF`, and the
other types on `GET /api/v0/equity/history/orders`) are corporate-action
events. `STOCK_SPLIT` is stored as `split`.

## Raw-price ledger

One store, `docs/data/strategy_book_demo_ledger.json`. `schema_version` 1.
`influences_live` false. `base_url` is `https://demo.trading212.com`.

Each ledger write also writes `docs/data/strategy_book_demo_slippage.json`:
measured count, median slippage versus the book's adjusted close, and the
on-time entry, on-time exit and catch-up medians. `influences_live` false,
`feeds_strategy_book` false, `replaces_half_spread` false. The dashboard
reads that file. The strategy book does not.

| Array | Contents |
|---|---|
| `plans` | One row per candidate this run. Includes `observe_data_commit`, `planned_at`, action, reason, limit, quantity, side, currencies, `client_order_ref`. |
| `orders` | Broker order rows. Keyed by `client_order_ref` = `sbdemo:{episode_id}:{entry\|exit\|entry_catchup\|exit_catchup}`. |
| `fills` | Trade fills with raw price, quantity, time, wallet impact, taxes, FX rate and conversion fee for converted fills, and slippage versus the book's adjusted close. |
| `ledger` | Raw-price events: `fill`, `dividend`, `split`, `corporate_action`, `transaction`, `delisting`. |
| `reconciliation` | `match`, `mismatch`, `insufficient_data`, or `skipped`. |

Dividend events use `GET /api/v0/equity/history/dividends`: cash `amount` in
the account currency, `paidOn` as the pay date, `grossAmountPerShare` in the
instrument currency. No pay date or reference means the cash is not invented;
reconciliation is `insufficient_data`.

Transactions (`WITHDRAW`, `DEPOSIT`, `FEE`, `TRANSFER`, and the other types on
`GET /api/v0/equity/history/transactions`) are copied with the broker amount
and currency.

Client references are local. The beta limit endpoint is **not idempotent**:
the same POST can create two orders. The mirror writes `submitting` to the
ledger **before** the POST. A later run will not POST that reference again.
If the POST's result is unknown, the row becomes `submit_unknown`. The next
run settles it only when both `GET /api/v0/equity/orders` and the order
history read cleanly:

- exactly one pending order matching ticker, side, limit and quantity is
  adopted (`placed`);
- otherwise exactly one later fill matching ticker, side and quantity is
  adopted (`filled`);
- otherwise, if no history row for that ticker and side is newer than the
  send, the row becomes `not_placed` (the original error moves to
  `unknown_detail`) and the reference is sent again while its fill window is
  open;
- any other history row for that ticker and side leaves it `submit_unknown`.

Calls are paced per endpoint at the published limits plus 0.25 s: 5 s for
the account summary and the pending-order list, 2 s for limit orders, 1.2 s
for market orders, 3 s for each history list, and 1 s for positions and
cancels. The lock holds only after this
workflow commits the ledger. The mirror step exits 0 once a `submitting` row
exists so that commit still runs. It exits 1 only when the resolved host is
not the demo host, and that check happens before any POST.

Hard cap: **20** new orders per run (`ORDER_CAP`). Order of sending: exit
catch-ups, exits, entry catch-ups, entries. The rest are `capped` and are not sent. The cap is not configurable
upward.

## Slippage

For a fill whose episode is already `open` or `closed`:

- Entry assumed price: `return_entry_fill`, else `entry_fill_first_seen`
  (the book's adjusted close).
- Exit assumed price: `exit_fill` once the episode is closed.
- Buy slippage percent: `raw_fill / book_close − 1` (positive means we paid more).
- Sell slippage percent: `1 − raw_fill / book_close` (positive means we sold for less).
- `vs_half_spread` is that percent minus the market's assumed half-spread
  (`costs_for_market`, 0.025% on FTSE 350). Stamp and FX stay in the fill's
  tax lines; they are not folded into this percent.

Until the book has recorded the fill close, slippage is `insufficient_data`.
Nothing here writes the half-spread back into the book. That replacement is
the rest of step 5.1's "done when" and waits on measured fills.

On-time and catch-up slippage are stored and reported separately for entries
and exits. Exits use the book's `exit_fill` and entry catch-ups use the
book's entry price. The slippage finding states the on-time entry and exit
medians and the catch-up count.

`execution` (in the store and its `summary`) counts on-time entries whose
fill session has closed: `entries_due`, `entries_filled`, `entries_missed`,
`entries_rejected` and `entry_fill_rate`. `missed_book_move_median_pct` is
the book's entry price over the missed limit, minus one: how far the price
ran past the order. It also counts `entry_catchups_sent` and
`exit_catchups_sent`.

## Catch-ups

The demo account has to hold what the book holds. A catch-up is a market
order sent on a later near-close run when the demo account and the book
disagree. It is `POST /api/v0/equity/orders/market`, with no limit price and
no `timeValidity`, and `extendedHours` left unset. It is sent only inside
the send window for that market on that day, so it fills in the last minutes
of a session, not at the next open. A 400 does not create an order.

| Leg | Client reference | When | Reason |
|---|---|---|---|
| Entry catch-up (buy) | `sbdemo:{episode_id}:entry_catchup` | Open primary episode, no `pending_exit`, and the mirror never sent an entry and holds nothing | `missed_entry_order` |
| | | The entry was cancelled or rejected, or only partly filled and the remainder cancelled | `unfilled_entry` |
| Exit catch-up (sell) | `sbdemo:{episode_id}:exit_catchup` | The exit limit was cancelled, rejected or partly filled and shares are still held | `unfilled_exit` |
| | | The book episode is `closed` and the mirror never had an exit order | `missed_exit_order` |
| | | Demo shares exist for a primary signal the book never filled (`memo_not_ready`, `memo_blocked`, `late_signal`, `gap_drop` or `no_next_bar`) | `book_not_filled` |

Entry catch-up quantity is the entry order's quantity minus shares already
held, or, with no entry order, the stake divided by the latest stored chart
close (`sizing_close`). Exit catch-up quantity is all shares the ledger
holds for that episode.

The same run that cancels a limit does not also send the catch-up. A
catch-up uses the same submitting checkpoint as a limit and counts toward
the 20-order cap. `sessions_late` is the number of weekdays after the book's
fill session up to the send day. The fill is tagged `timing: catchup` and
reported apart from the on-time medians.

A catch-up works for the session it was sent in (`send_session`), not the
book's original fill session. The post-close cancel only removes it once
that send session has closed. A catch-up cancelled that way, rejected, or
with an unknown result, is retried on the next due run for whatever the book
still holds that the ledger does not. Earlier broker order ids are kept in
`prior_broker_order_ids` so a late fill on the old order still maps to the
episode. Before an unknown result is retried, a single matching pending
order or a single later fill is adopted so a queued or filled order is not
sent twice. After 5 attempts the row is `stuck` and is not sent again.
Ops-monitor warns **Strategy book demo position stuck**. A catch-up that has
been `waiting` (stamped `waiting_since`) through a full weekday of slots
warns **Strategy book demo catch-up waiting** (the near-close job may not be
firing). Neither finding places,
cancels or repairs anything.

Known edge: a limit that fills between the statement read and the
post-close cancel can make the next entry catch-up overbuy. The
reconciliation then shows a quantity mismatch, and the next exit sells
everything the ledger holds.

## Late entries

A `missed_entry_order` catch-up means the book filled an entry that never had
a `pending_fill` row while its near-close window was open, so nothing was
sent on the fill session. Up to 2026-12-01 there were 22 such rows, and 30
entry catch-ups in all (the other 8 followed cancelled limits). The
near-close job fired on time at every slot on those fill days. cron-job.org
dispatched each one, every run succeeded, and the US slot on 2026-11-19 logged
`skipped_nothing_due`. The slots, the crons and daylight-saving handling were
not the cause. There were three causes:

| Rows | Cause | Fix |
|---|---|---|
| 20: US and Toronto, fill sessions 2026-11-17, 11-19 and 11-23 | The 21:30 UTC walk on the signal day logged F9 pass and wrote `pending_fill`. The 17:45 UTC walk the next day ran before the New York close, so the signal session was still the latest completed one. It re-judged F9 against stores dated after that session: the library ladder had already written the next `latest_summary.json` (06:53 UTC for sp500, 13:51 UTC for tsx60 on 2026-11-19), so the FCF bind became `screen_fcf_after_session`. The pending fill disappeared, the 20:40 slot had nothing to send, and the 21:30 walk then filled the book from the logged pass. | `strategy_book_forward._f9_facts`: when the gate log already covers the latest completed session, the logged verdict is used, as every later walk already does. Replaying the 2026-11-19 17:45 state keeps DELL and ABX.TO pending. |
| 2: BGEO.L and CURY.L, fill session 2026-11-26 | The 13:39 UTC dashboard commit on 2026-11-25 rebuilt 1,134 charts mid-session (`as_of` 10:31). The 18:17 forward refresh saw a bar dated 2026-11-25 and left them alone, so the walk judged the price rule on intraday prints (BGEO 11,860 against the real close of 11,530). The next evening's real closes passed the rule, and the book back-filled the 11-25 signal. | `strategy_book_prices.plan_close_refresh`: a chart whose last bar is the completed session but was built before that session's close is due (`partial_bar`), and `ensure_price_charts(closed_at=…)` rebuilds it. |
| CRM and FIS, fill session 2026-11-11 (3 sessions late) | Before the near-close job and catch-ups existed (2026-11-16). | Historical. |

Ops-monitor warns **Strategy book demo entry missed its fill session** for
any `missed_entry_order` catch-up whose fill session is on or after
2026-12-03 (`MISSED_ENTRY_CHECK_FROM`). Anything it flags is a new cause.

## Reconciliation

When placement runs, the job reads positions, pending orders, historical
orders, dividends and transactions.

- Share quantity by instrument: ledger fills (buy plus, sell minus) plus
  split / corporate-action quantities, versus `GET /api/v0/equity/positions`.
- Each history fill id, dividend reference and transaction reference on our
  names must appear in the ledger with the same quantity, price or cash.
- Cash by currency: sum of ledger wallet nets, dividend amounts and
  transaction amounts, versus the same figures on the statement.

`match` means no difference. `mismatch` is the ops warn. Dry-run (no demo
key) stores `skipped` and does not call the API. Missing broker fields are
`insufficient_data`, not a guessed match. A history order with no fill block
and a status that is not filled (a cancelled or rejected limit) is not a fill
and is skipped; a filled order without a `fill.id` is still a gap.

## Practice-account reset and new period

A Trading 212 practice account cannot take a deposit. Adding funds means a
reset: Trading 212 sets a new balance and removes every position and pending
order. After a reset the ledger no longer describes the account, so the
mirror starts a new **period**. The forward book
(`strategy_book_observe.json`) is the scored instrument and is not touched.

**Owner step after each reset** (human task `adhoc-t212-demo-new-period`):

```bash
ftse-strategy-book-demo --repo-root . --start-period \
  --reset-at 2026-12-02T18:00:00Z --reason account_reset --apply
git add docs/data/strategy_book_demo_periods.json docs/data/strategy_book_demo_periods/
```

Commit both to main. Without `--apply` the command prints what it would do
and writes nothing. It makes no Trading 212 call. Recording the same start
again is a no-op. A start at or before the current period's start, or in the
future, is refused.

**Files.**

| File | Contents |
|---|---|
| `docs/data/strategy_book_demo_periods.json` | The registry. One row per period: `period_id`, `started_at`, `start_reason`, `recorded_at`, `stake`; a closed period also has `ended_at`, `end_reason` and `archive`. Written only by `--start-period`. |
| `docs/data/strategy_book_demo_periods/period_{N}.json` | The closed period's ledger: its plans, orders, fills, raw-price events, its last reconciliation before the reset (with `as_of`), and `closed_summary` (fills, orders, slippage, execution, transactions by type, open positions at the end). `after_end` keeps rows a run wrote for that period after the reset (for example an exit sent to an account that no longer held the name, or a delisting noted because the positions vanished). Those rows count in neither period. `paper` holds the paper positions (below). |
| `docs/data/strategy_book_demo_ledger.json` | The current period. `period` holds its id, `started_at` and `opening_cash`; `prior_periods` holds each closed period's `closed_summary`. |

**The split.** On the first run after the registry has a newer period than the
ledger, the mirror archives the ledger (keeping an archive already on disk as
written) and starts the new one. The new ledger keeps only rows dated at or
after the start for episodes the new period mirrors, so an entry sent between
the reset and the split is not bought twice. With `--apply` (every scheduled
run) the split is written at once, even on an idle near-close slot. Both
workflows commit `docs/data/strategy_book_demo_periods/`.

**In the new period:**

- An episode is in the period when its entry **fill session's cash close** is
  at or after the start. A London entry filled at 16:30 UTC on the reset day is
  before an 18:00 UTC reset; a US entry filling at 21:00 UTC that day is in it.
- Episodes filled before the start are `not_mirrored` / `before_period_start`
  on every leg: no entry catch-up buys them, and no exit or exit catch-up is
  sent for them. Only entries whose fill session closes after the start are
  sent, and then their exits.
- History fills, dividends and transactions dated before the start are dropped
  before ingest and reconciliation (`reconciliation.period_scope` counts
  them). Positions and pending orders are read as they are. The period starts
  expecting no positions.
- Opening cash is read from the first account summary after the start
  (`period.opening_cash`: cash, total value, currency, `observed_at`). `exact`
  is false if the period already had fills by then; `estimated_cash` then adds
  back what those fills spent and takes off what they raised. A reset or deposit row in
  the transaction history is copied with its broker type, whatever it is; an
  unknown type is not an error, a row with no reference or amount is a gap.
- Slippage, execution and reconciliation count this period only. The closed
  period's numbers stay in its archive and in `prior_periods`, and the
  dashboard strip and the **Strategy book demo period** finding show both.

**Unrecorded reset (safety net).** Before sending anything, a placing run reads
positions. If every name the ledger holds is missing from the account and the
account cash differs from the last reading (with no earlier reading: at least
3 held names all missing), the run sends **no order at all**, stores
`reset_signature`, does not write delisting events, and ops-monitor warns
**Strategy book demo account looks reset** (`auto_fixable` false). The hold
stays on every later run until the owner records the period start above.

### Paper tracking of a closed period

The reset removed the positions, but the demo bought them with real fills.
The closed period keeps every position it held at its end as a **paper
position** in its archive (`paper.positions`):

- The real entry fills stay as recorded: price, quantity, the sterling cash
  the broker took (FX fee and stamp duty included) and entry slippage.
- When the forward book exits the episode, the position closes on paper at
  the book's own exit price (`exit_fill`, session `exit_session`), labelled
  `paper_exit: true`, `exit_basis: book_exit_price`. Proceeds are converted
  to pounds at the committed rate on or before the exit session (pence divided
  by 100; with no committed rate, the entry's implied rate, labelled
  `entry_implied_rate`).
- Until then it is marked to the latest stored chart close, the price the
  mirror sizes catch-ups with (`mark.basis: latest_chart_close`).
- Paper rows never enter `fills` or `ledger`, so they never count in fill
  slippage, execution or reconciliation, in that period or the next. A paper
  exit has no exit slippage, FX fee or stamp duty. Dividends after the reset
  are not included. The period's reconciliation stays frozen at its last
  match before the reset, and no order is ever sent for it.
- A fill with no episode (no book exit to follow) is listed under
  `unattributed_at_end` and not tracked.

`paper.summary` completes over time: positions at the end, paper-closed,
still open (marked or not), round trips the broker closed before the end, and
sterling P&L: `realised_broker_gbp` + `realised_paper_gbp` +
`unrealised_mark_gbp` = `pnl_gbp`, with `pnl_complete` true once every paper
position has closed. Every scheduled run updates it (the archive is rewritten
only when a close or mark changed). The ledger's `prior_periods` rows, the
dashboard strip and the **Strategy book demo period** finding carry the
summary.

### GBP-equivalent stakes (from period 2)

Period 1 staked 100 units of each market's own currency, so a Hong Kong entry
was worth about a tenth of a London one. From period 2 each demo entry (and
an entry catch-up with no entry order) stakes `DEMO_STAKE_GBP` = 100 GBP
(owner, 2026-12-02), converted into the market currency at the latest
committed rate on or before the signal session. The rate comes from
`FxHistory` in `strategy_book_proof.py`: dated macro snapshots under
`docs/data/library/macro/` (GBP, EUR, AUD, CAD against USD) plus
`docs/data/strategy_book_fx_rates.json` (CHF, SEK, HKD, SGD). No live quote
and no new network call. The plan and the order record `stake` (market
currency), `stake_gbp`, `fx_rate` (GBP per unit), `fx_rate_source` and
`fx_as_of`. Quantity decimals still apply after the conversion. With no
committed rate the entry is `not_mirrored` / `no_fx_rate` (with `fx_gap`), and
nothing is sent. Exits are never blocked by FX.

Each period row records its `stake` (`{"basis": "local_units", "units": 100}`
for period 1, `{"basis": "gbp_equivalent", "stake_gbp": 100}` from period 2),
so a later period can change it without rewriting history. Period 1's orders
keep their 100-local sizing as recorded.

This is demo sizing only. The forward book's registered stake and its fair-cost
episode % do not change (fixed-stake v0,
[fair-cost-primacy.md](fair-cost-primacy.md#fixed-stake-v0-default-new-observe--models)).
GBP-equivalent sizing for the strategy book itself would be a version-review
decision.

**2026-12-02 reset.** The owner reset the practice account at about 18:00 UTC
to add funds. Period 1 ran from the 5,000 GBP deposit on 2026-11-11 to
2026-12-02T18:00:00Z; its archive was written from the 17:53 UTC ledger, whose
reconciliation was `match`. Period 2 starts at 2026-12-02T18:00:00Z. Runs
between the reset and the merge of the period code still used the period 1
ledger: their exits for the removed names are rejected by Trading 212 and
reconciliation shows a mismatch. The split moves those rows to `after_end`.
Period 1 held 58 book positions at the reset (plus one fill with no episode).
They are paper-tracked from the first run after the merge. Period 2 stakes
100 GBP per entry.

## Safety

- Order HTTP goes to `https://demo.trading212.com` only. Any other host,
  including `https://live.trading212.com`, raises before a socket is opened.
  Redirects are refused.
- Credentials are read only from `TRADING212_DEMO_API_KEY` and
  `TRADING212_DEMO_API_SECRET`. The catalogue key
  (`TRADING212_API_KEY` / `TRADING212_API_SECRET`, live) is not read.
- The catalogue client (`t212_client.py`) is unchanged and still does not
  place orders.
- No key, or `--place` without `--apply`: plan rows with action `would_place`.
  Nothing is sent. Placement without `--apply` is refused so a send cannot
  happen before the `submitting` row is on disk.
- No model calls.

## Automation

`strategy-book-forward.yml` runs `ftse-strategy-book-demo` after the forward
walk. With both demo secrets and a real (not workflow dry-run) walk, it passes
`--apply --place`. With either secret missing, it plans only and exits 0.

`strategy-book-demo-near-close.yml` runs
`ftse-strategy-book-demo --apply --place --only-if-due` at the near-close
slots. cron-job.org is the primary trigger (`strategy-book-demo-near-close-10`
for 15:10 and 16:10 UTC, `strategy-book-demo-near-close-40` for 04:40, 05:40,
19:40 and 20:40 UTC, imported by `import-ingest-crons.yml`); the workflow's
own schedule is a backup. `--only-if-due` returns before any API call or
write when no row is due, so idle slots commit nothing. Without the demo
secrets the step prints that nothing was sent and exits 0.

Both workflows share the concurrency group `strategy-book-forward`, so only
one writes the ledger at a time. The ledger and the slippage strip are on
the forward workflow's `GHA_COMMIT_OWNED` list and on email-report's exclude
list; the near-close workflow commits only those two files.

Ops-monitor `check_strategy_book_demo_mirror` reads the ledger and does not
place orders. All findings are `auto_fixable` false:

| Title | Severity | When |
|---|---|---|
| Strategy book demo mirror not configured | info | Ledger missing, or the last run had no demo credentials |
| Strategy book demo orders placed | info | The last run sent at least one order |
| Strategy book demo reconciliation mismatch | warn | Reconciliation status is `mismatch`, or the ledger is unreadable |
| Strategy book demo slippage | info | At least one fill has measured slippage; reports on-time entry and exit medians, catch-ups, the on-time entry fill rate, the median move past missed entries, and the median FX conversion fee |
| Strategy book demo position stuck | warn | A catch-up is still unfilled after 5 attempts |
| Strategy book demo catch-up waiting | warn | A catch-up has been `waiting` through a full weekday of near-close slots without a send |
| Strategy book demo FX order rejected | warn | Trading 212 rejected an order that converts from the account currency |
| Strategy book demo quantity precision rejected | warn | A buy sized to the expected decimals was still refused for quantity precision (last 7 days), or an order was not sent because the allowed decimals floor it to zero |
| Strategy book demo cash short | warn | The practice account refused an order for insufficient funds in the last 7 days. Owner tops up the account |
| Strategy book demo entry missed its fill session | warn | A `missed_entry_order` entry catch-up with a fill session on or after 2026-12-03 |
| Strategy book demo account looks reset | warn | Every held name is missing from the practice account and its cash moved, with no new period recorded; nothing was sent. See [Practice-account reset and new period](#practice-account-reset-and-new-period) |
| Strategy book demo period | info | The ledger is in period 2 or later: the current period's start, opening cash and entry stake, and the last closed period's summary with its paper tracking (closed on paper, still open, sterling P&L) |

## Owner setup

Create an API key on a Trading 212 **practice** account (not the live
catalogue key) with orders and portfolio scopes. Add GitHub Actions secrets
`TRADING212_DEMO_API_KEY` and `TRADING212_DEMO_API_SECRET`. Human task
`adhoc-t212-demo-mirror-secrets`.

CLI, for a drill-down only:

```bash
ftse-strategy-book-demo --repo-root .
ftse-strategy-book-demo --repo-root . --apply --place
```

## Owner decisions still open

- Confirm the practice account's currency. The current book is London-first;
  GBX orders assume a GBP practice account.
- Confirm the limit unit on the first two names: chart closes 4066 (FOUR.L)
  and 103.4 (MEGP.L) are sent as GBX because that is the pence scale in the
  chart file and on the overlay.
- The cap of 20 and the next-weekday fill window are safety choices. A
  holiday calendar is queued behind this step.
- The 3% band and the 40-to-3-minute send window (owner, 2026-11-16). Widen
  the band only if missed on-time entries keep showing a median move past the
  order above 3%.
