"""Paper tracking of a closed demo period's open positions.

A practice-account reset removes every position, but the demo ledger bought
them with real demo fills. The closed period keeps each position it held at the
reset as a paper position: the real entry fills (price, quantity, cash and entry
slippage) stay as recorded, and the position is closed on paper when the forward
book exits the episode, at the book's own exit price. Until then it is marked to
the latest stored chart close, the price source the mirror sizes catch-ups with.

Paper rows never enter ``fills`` or ``ledger``, so they never count in fill
slippage, execution or reconciliation. The period's reconciliation stays frozen
at its last match before the reset. Observe-only: nothing here places an order.
See ``docs/ops/strategy-book-demo-mirror.md#paper-tracking-of-a-closed-period``.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from datetime import date, datetime
from typing import Any

PAPER_EXIT_BASIS = "book_exit_price"
MARK_BASIS = "latest_chart_close"
FX_COMMITTED = "committed_rate_on_or_before_session"
FX_ENTRY_IMPLIED = "entry_implied_rate"
FX_PENCE = "pence_to_pounds"
QTY_TOLERANCE = 1e-4
PAPER_NOTE = (
    "Paper exits are not broker fills. They close at the forward book's exit price "
    "with no exit slippage, FX fee or stamp duty, and never count in fill "
    "slippage, execution or reconciliation. Dividends after the reset are not "
    "included."
)

# (currency, day) -> (GBP per unit, quote date, gap reason)
FxLookup = Callable[[str, date], tuple[float | None, date | None, str]]
# ticker -> (close, session) or None
MarkLookup = Callable[[str], tuple[float, str] | None]


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _day(value: Any) -> date | None:
    text = str(value or "")[:10]
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _money(value: float | None) -> float | None:
    return None if value is None else round(value, 2)


def _ticker(episode_id: str, episode: Mapping[str, Any]) -> str:
    parts = episode_id.split(":")
    return str(episode.get("ticker") or (parts[1] if len(parts) >= 4 else ""))


def _instrument_currency(
    episode_id: str, orders: list[Mapping[str, Any]], plans: list[Mapping[str, Any]]
) -> str:
    for row in [*orders, *plans]:
        if str(row.get("episode_id") or "") == episode_id and row.get("instrument_currency"):
            return str(row["instrument_currency"]).upper()
    return ""


def gbp_value(
    quantity: float,
    price: float,
    currency: str,
    day: date | None,
    fx: FxLookup,
    implied_rate: float | None,
) -> dict[str, Any]:
    """Sterling value of ``quantity`` at ``price`` (instrument currency) on ``day``."""
    code = str(currency or "").upper()
    if code == "GBX":
        rate, as_of, basis = 0.01, None, FX_PENCE
    elif code == "GBP":
        rate, as_of, basis = 1.0, None, "same_currency"
    else:
        rate, quote_day, gap = fx(code, day) if day is not None else (None, None, "no date")
        as_of = quote_day.isoformat() if quote_day else None
        basis = FX_COMMITTED
        if rate is None:
            if implied_rate is None:
                return {"value_gbp": None, "fx_rate": None, "fx_basis": None, "fx_gap": gap}
            rate, as_of, basis = implied_rate, None, FX_ENTRY_IMPLIED
    return {
        "value_gbp": quantity * price * rate,
        "fx_rate": rate,
        "fx_as_of": as_of,
        "fx_basis": basis,
    }


def _entry_fill(row: Mapping[str, Any]) -> dict[str, Any]:
    slip = row.get("slippage") if isinstance(row.get("slippage"), Mapping) else {}
    return {
        "event_id": row.get("event_id"),
        "leg": row.get("leg"),
        "quantity": row.get("quantity"),
        "price": row.get("price"),
        "cash": row.get("cash"),
        "cash_currency": row.get("cash_currency"),
        "filled_at": row.get("filled_at"),
        "timing": row.get("timing"),
        "slippage_pct": slip.get("slippage_pct") if slip.get("status") == "measured" else None,
    }


def paper_position(
    episode_id: str,
    held: float,
    fills: list[Mapping[str, Any]],
    episode: Mapping[str, Any] | None,
    currency: str,
    *,
    fx: FxLookup,
    mark: MarkLookup,
) -> dict[str, Any]:
    """One position held at the period end, closed on paper or marked."""
    book = episode or {}
    buys = [row for row in fills if str(row.get("side") or "").upper() == "BUY"]
    sells = [row for row in fills if str(row.get("side") or "").upper() == "SELL"]
    bought = sum(_number(row.get("quantity")) or 0.0 for row in buys)
    spent = sum(abs(_number(row.get("cash")) or 0.0) for row in buys)
    raised = sum(abs(_number(row.get("cash")) or 0.0) for row in sells)
    cost_local = sum(
        (_number(row.get("quantity")) or 0.0) * (_number(row.get("price")) or 0.0) for row in buys
    )
    avg_price = cost_local / bought if bought > 0 else None
    implied = spent / cost_local if cost_local > 0 and spent > 0 else None
    cash_known = all(
        _number(row.get("cash")) is not None and row.get("cash_currency") == "GBP"
        for row in [*buys, *sells]
    )
    row: dict[str, Any] = {
        "episode_id": episode_id,
        "ticker": _ticker(episode_id, book),
        "market": book.get("market") or episode_id.split(":")[0],
        "t212_ticker": next((r.get("t212_ticker") for r in buys if r.get("t212_ticker")), None),
        "instrument_currency": currency or None,
        "quantity_held": round(held, 6),
        "entry": {
            "quantity_bought": round(bought, 6),
            "avg_price": avg_price,
            "cash_gbp": _money(spent),
            "fills": [_entry_fill(item) for item in buys],
        },
        "sold_before_end_gbp": _money(raised) if sells else None,
        "paper": True,
        "influences_live": False,
    }
    exit_price = _number(book.get("exit_fill"))
    exit_day = _day(book.get("exit_session"))
    closed = str(book.get("status") or "") == "closed" and exit_price and exit_day
    if closed:
        valued = gbp_value(held, exit_price, currency, exit_day, fx, implied)  # type: ignore[arg-type]
        row["status"] = "paper_closed"
        row["paper_exit"] = {
            "paper_exit": True,
            "exit_basis": PAPER_EXIT_BASIS,
            "exit_session": exit_day.isoformat(),  # type: ignore[union-attr]
            "exit_reason": book.get("exit_reason"),
            "exit_price": exit_price,
            "quantity": round(held, 6),
            "proceeds_gbp": _money(valued.get("value_gbp")),
            **{key: valued.get(key) for key in ("fx_rate", "fx_as_of", "fx_basis", "fx_gap")},
        }
        value = valued.get("value_gbp")
    else:
        row["status"] = "open"
        quote = mark(row["ticker"]) if row["ticker"] else None
        if quote is None:
            row["mark"] = {"basis": MARK_BASIS, "price": None, "gap": "no stored close"}
            value = None
        else:
            price, session = quote
            valued = gbp_value(held, price, currency, _day(session), fx, implied)
            row["mark"] = {
                "basis": MARK_BASIS,
                "price": price,
                "session": session,
                "value_gbp": _money(valued.get("value_gbp")),
                **{key: valued.get(key) for key in ("fx_rate", "fx_as_of", "fx_basis", "fx_gap")},
            }
            value = valued.get("value_gbp")
    pnl = None if value is None or not cash_known else value + raised - spent
    row["pnl_gbp"] = _money(pnl)
    row["return_pct"] = None if pnl is None or spent <= 0 else round(pnl / spent, 6)
    if avg_price and closed:
        row["return_local_pct"] = round(exit_price / avg_price - 1.0, 6)  # type: ignore[operator]
    return row


def _closed_round_trips(
    by_episode: Mapping[str, list[Mapping[str, Any]]], held: Mapping[str, float]
) -> tuple[int, float | None]:
    count = 0
    total = 0.0
    for episode_id, rows in by_episode.items():
        if held.get(episode_id, 0.0) > QTY_TOLERANCE:
            continue
        if not any(str(row.get("side") or "").upper() == "SELL" for row in rows):
            continue
        if not all(
            _number(row.get("cash")) is not None and row.get("cash_currency") == "GBP"
            for row in rows
        ):
            return count, None
        count += 1
        for row in rows:
            cash = abs(_number(row.get("cash")) or 0.0)
            total += cash if str(row.get("side") or "").upper() == "SELL" else -cash
    return count, total


def build_paper_book(
    archive: Mapping[str, Any],
    held: Mapping[str, float],
    episodes: Mapping[str, Mapping[str, Any]],
    *,
    fx: FxLookup,
    mark: MarkLookup,
) -> dict[str, Any]:
    """Paper positions and the period's sterling P&L. Pure; the caller writes."""
    fills = [
        row
        for row in archive.get("ledger") or []
        if isinstance(row, Mapping) and row.get("type") == "fill" and row.get("episode_id")
    ]
    by_episode: dict[str, list[Mapping[str, Any]]] = {}
    for row in fills:
        by_episode.setdefault(str(row["episode_id"]), []).append(row)
    orders = [row for row in archive.get("orders") or [] if isinstance(row, Mapping)]
    plans = [row for row in archive.get("plans") or [] if isinstance(row, Mapping)]
    positions = [
        paper_position(
            episode_id,
            qty,
            by_episode.get(episode_id, []),
            episodes.get(episode_id),
            _instrument_currency(episode_id, orders, plans),
            fx=fx,
            mark=mark,
        )
        for episode_id, qty in sorted(held.items())
        if qty > QTY_TOLERANCE and episode_id in by_episode
    ]
    loose: dict[str, float] = {}
    for row in archive.get("ledger") or []:
        if not isinstance(row, Mapping) or row.get("type") != "fill" or row.get("episode_id"):
            continue
        shares = _number(row.get("quantity")) or 0.0
        sign = 1.0 if str(row.get("side") or "").upper() == "BUY" else -1.0
        ticker = str(row.get("t212_ticker") or "")
        loose[ticker] = loose.get(ticker, 0.0) + sign * shares
    closed = [row for row in positions if row["status"] == "paper_closed"]
    still_open = [row for row in positions if row["status"] == "open"]
    marked = [row for row in still_open if row.get("pnl_gbp") is not None]
    broker_closed, broker_pnl = _closed_round_trips(by_episode, held)

    def total(rows: list[dict[str, Any]]) -> float | None:
        values = [row.get("pnl_gbp") for row in rows]
        if any(value is None for value in values):
            return None
        return _money(float(sum(values)))  # type: ignore[arg-type]

    realised_paper = total(closed)
    unrealised = _money(sum(row["pnl_gbp"] for row in marked)) if marked else 0.0
    parts = [_money(broker_pnl), realised_paper, unrealised]
    summary = {
        "positions_at_end": len(positions),
        "paper_closed": len(closed),
        "still_open": len(still_open),
        "open_marked": len(marked),
        "open_unmarked": len(still_open) - len(marked),
        "broker_closed_before_end": broker_closed,
        "realised_broker_gbp": _money(broker_pnl),
        "realised_paper_gbp": realised_paper,
        "unrealised_mark_gbp": unrealised,
        "pnl_gbp": None if any(part is None for part in parts) else _money(sum(parts)),  # type: ignore[arg-type]
        "pnl_complete": not still_open,
        "entry_cash_gbp": _money(sum(row["entry"]["cash_gbp"] or 0.0 for row in positions)),
        # A fill with no episode has no book exit to close it on paper.
        "unattributed_at_end": [
            {"t212_ticker": ticker, "quantity": round(qty, 6)}
            for ticker, qty in sorted(loose.items())
            if qty > QTY_TOLERANCE
        ],
        "fx_basis": sorted(
            {
                str((row.get("paper_exit") or row.get("mark") or {}).get("fx_basis"))
                for row in positions
                if (row.get("paper_exit") or row.get("mark") or {}).get("fx_basis")
            }
        ),
    }
    return {
        "influences_live": False,
        "exit_basis": PAPER_EXIT_BASIS,
        "mark_basis": MARK_BASIS,
        "note": PAPER_NOTE,
        "summary": summary,
        "positions": positions,
    }


def changed(old: Mapping[str, Any] | None, new: Mapping[str, Any]) -> bool:
    if not isinstance(old, Mapping):
        return True
    strip = {"updated_at"}
    return {k: v for k, v in old.items() if k not in strip} != {
        k: v for k, v in new.items() if k not in strip
    }


def stamp(book: dict[str, Any], now: datetime) -> dict[str, Any]:
    book["updated_at"] = now.isoformat()
    return book
