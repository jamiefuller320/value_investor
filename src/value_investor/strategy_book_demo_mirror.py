"""Mirror strategy-book primary orders onto the Trading 212 practice account.

Observe-only. The ledger never feeds the book, its scores, the registration,
or a knob. The dashboard strip is a copy of measured slippage versus the
book's adjusted close; it does not replace the assumed half-spread. Order
HTTP is allowed only against the demo host, and only with
``TRADING212_DEMO_API_KEY`` / ``TRADING212_DEMO_API_SECRET``.

See ``docs/ops/strategy-book-demo-mirror.md``.
"""

from __future__ import annotations

import argparse
import base64
import json
import logging
import math
import re
import ssl
import time
from collections import Counter
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from datetime import time as clock_time
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

from value_investor import strategy_book_demo_paper as paper
from value_investor import strategy_book_demo_periods as periods
from value_investor.market_trading_costs import costs_for_market
from value_investor.strategy_book_rules import (
    STAKE_UNITS,
    T212_CATALOGUE_MAX_AGE_DAYS,
    UnknownMarketClose,
    session_close,
)
from value_investor.t212_client import DEMO_BASE

logger = logging.getLogger(__name__)

INSTRUMENT_ID = "strategy-book-demo-mirror-v0"
STORE_NAME = "strategy_book_demo_ledger.json"
STRIP_STORE_NAME = "strategy_book_demo_slippage.json"
SCHEMA_VERSION = 1
SLIPPAGE_STRIP_NOTE = (
    "Observe-only. Does not feed the strategy book. The assumed half-spread is not replaced."
)
SLIPPAGE_PRICE_BASIS = "raw_fill_vs_book_adjusted_close"
PRIMARY = "primary"
ORDER_CAP = 20
CATCHUP_LEG = "exit_catchup"
ENTRY_CATCHUP_LEG = "entry_catchup"
CATCHUP_LEGS = frozenset({CATCHUP_LEG, ENTRY_CATCHUP_LEG})
CATCHUP_ATTEMPT_LIMIT = 5
# Orders go out shortly before the cash close of the session they fill in, so a
# fill lands near the close the book scores. Owner, 2026-11-16.
SEND_LEAD_MAX = timedelta(minutes=40)
SEND_LEAD_MIN = timedelta(minutes=3)
# Entry and exit limits sit this far through the signal close, so they fill at
# the market unless the price has moved more than this since the signal.
NEAR_CLOSE_BAND = Decimal("0.03")
BAND_PRICE_QUANTUM = Decimal("0.01")
# UTC (hour, minute) send slots. Each lands 20 minutes before a close in one
# daylight-saving season: ASX (05:00 / 06:00), London and the continent
# (15:30 / 16:30), New York and Toronto (20:00 / 21:00). Hong Kong and
# Singapore have no Trading 212 listing on the overlay, so no slot.
NEAR_CLOSE_SLOTS_UTC: tuple[tuple[int, int], ...] = (
    (4, 40),
    (5, 40),
    (15, 10),
    (16, 10),
    (19, 40),
    (20, 40),
)
NEAR_CLOSE_UNSLOTTED_MARKETS = frozenset({"hang_seng", "sti"})
DEMO_KEY_ENV = "TRADING212_DEMO_API_KEY"
DEMO_SECRET_ENV = "TRADING212_DEMO_API_SECRET"
DEMO_HOST = "demo.trading212.com"
TIME_VALIDITY = "GOOD_TILL_CANCEL"
QTY_QUANTUM = Decimal("0.0001")
PRICE_QUANTUM = Decimal("0.0001")
QTY_TOLERANCE = 1e-4
CASH_TOLERANCE = 0.01
# GBP stake versus a GBX (pence) quote. No other cross-rate is applied.
_MINOR_UNITS = {("GBP", "GBX"): Decimal("100")}
_NO_RETRY = frozenset(
    {
        "submitting",
        "submit_unknown",
        "placed",
        "partial",
        "filled",
        "rejected",
        "cancelled",
        "cancelling",
    }
)
_CORPORATE_FILL_TYPES = frozenset(
    {
        "STOCK_SPLIT",
        "STOCK_DISTRIBUTION",
        "FOP",
        "FOP_CORRECTION",
        "CUSTOM_STOCK_DISTRIBUTION",
        "EQUITY_RIGHTS",
        "SCRIP_STOCK_DIVIDENDS",
        "STOCK_DIVIDENDS",
        "STOCK_ACQUISITION",
        "CASH_AND_STOCK_ACQUISITION",
        "SPIN_OFF",
    }
)

TITLE_NOT_CONFIGURED = "Strategy book demo mirror not configured"
TITLE_ORDERS_PLACED = "Strategy book demo orders placed"
TITLE_MISMATCH = "Strategy book demo reconciliation mismatch"
TITLE_SLIPPAGE = "Strategy book demo slippage"
TITLE_STUCK = "Strategy book demo position stuck"
TITLE_FX_REJECTED = "Strategy book demo FX order rejected"
TITLE_CATCHUP_WAITING = "Strategy book demo catch-up waiting"
TITLE_RESET_SUSPECTED = "Strategy book demo account looks reset"
TITLE_PERIOD = "Strategy book demo period"
RESET_RUNBOOK = "docs/ops/strategy-book-demo-mirror.md#practice-account-reset-and-new-period"
TITLE_PRECISION = "Strategy book demo quantity precision rejected"
TITLE_CASH_SHORT = "Strategy book demo cash short"
TITLE_MISSED_ENTRY = "Strategy book demo entry missed its fill session"

_LIMIT_PATH = "/api/v0/equity/orders/limit"
_MARKET_PATH = "/api/v0/equity/orders/market"
_ORDERS_PATH = "/api/v0/equity/orders"
_POSITIONS_PATH = "/api/v0/equity/positions"
_HISTORY_ORDERS = "/api/v0/equity/history/orders"
_HISTORY_DIVIDENDS = "/api/v0/equity/history/dividends"
_HISTORY_TRANSACTIONS = "/api/v0/equity/history/transactions"
_ACCOUNT_SUMMARY = "/api/v0/equity/account/summary"

# Published per-account limits (docs.trading212.com/api). A 429 is refused before it runs.
_ENDPOINT_GAP_S = {
    ("GET", _ACCOUNT_SUMMARY): 5.0,
    ("GET", _ORDERS_PATH): 5.0,
    ("GET", _POSITIONS_PATH): 1.0,
    ("GET", _HISTORY_ORDERS): 3.0,
    ("GET", _HISTORY_DIVIDENDS): 3.0,
    ("GET", _HISTORY_TRANSACTIONS): 3.0,
    ("POST", _LIMIT_PATH): 2.0,
    ("POST", _MARKET_PATH): 1.2,
}
PACE_MARGIN_S = 0.25
RATE_LIMIT_RETRIES = 3
RATE_LIMIT_DEFAULT_WAIT_S = 5.0
RATE_LIMIT_MAX_WAIT_S = 30.0
QTY_PRECISION_ERROR = "quantity-precision-mismatch"
_PRECISION_RE = re.compile(r"precision\s+(\d+)")
# Trading 212 publishes no quantity precision (the instrument metadata has only
# maxOpenQuantity). Every rejection in the ledger to 2026-12-01 (35 of them,
# GBX, USD, EUR and CAD) allowed floor(log10(price in major units)) + 2 decimals,
# so the smallest step is worth 0.01 to 0.1 of a pound, dollar or euro. The
# margin keeps a price just above a power of ten on the lower count, because
# the broker checks its own live price (NEM at 100.05 USD allowed 3, not 4).
QTY_MAX_DECIMALS = 4
PRECISION_PRICE_MARGIN = Decimal("0.9")
PRECISION_RETRY_LIMIT = 3
INSUFFICIENT_FUNDS = "insufficient funds"
RECENT_REJECTION_DAYS = 7
# Fill sessions from this day on run with the forward walk that keeps the
# logged F9 verdict for the latest completed session and refreshes partial
# bars. A missed entry order after it is a new cause.
MISSED_ENTRY_CHECK_FROM = date(2026, 12, 3)


class DemoMirrorSafetyError(RuntimeError):
    """Placement refused before an order request. The live host is never used."""


class DemoOrderRejected(RuntimeError):
    """The demo host rejected the order. It was not accepted."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


class QuantityBelowPrecision(DemoOrderRejected):
    """The decimals Trading 212 allows floor the quantity to zero. No order exists."""

    def __init__(self, status: int, detail: str, decimals: int) -> None:
        super().__init__(status, detail)
        self.decimals = decimals


class DemoAuthError(DemoMirrorSafetyError):
    """401/403. The order was not accepted. Later runs may try again."""


class DemoTransportError(RuntimeError):
    """Network, timeout, or server error. The order may or may not exist."""


class DemoRateLimited(DemoTransportError):
    """429 after retries. The host refused the request, so no order was created."""


class _RefuseRedirect(HTTPRedirectHandler):
    """Never follow a redirect. A demo call must not land on the live host."""

    def redirect_request(  # type: ignore[override]
        self,
        req: Any,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> None:
        raise DemoMirrorSafetyError(f"refusing redirect ({code}) to {newurl}")


def _require_demo_transport(transport: Any) -> str:
    base = getattr(transport, "base", None)
    if not isinstance(base, str) or not base.strip():
        raise DemoMirrorSafetyError("refusing order transport: no base URL")
    return demo_base_url(base)


def demo_base_url(base: str | None = None) -> str:
    """Return the demo origin, or raise. Live and any other host are refused."""
    raw = (DEMO_BASE if base is None else base).strip()
    from urllib.parse import urlsplit

    parts = urlsplit(raw)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or host != DEMO_HOST:
        raise DemoMirrorSafetyError(f"refusing order transport: host {host!r} is not {DEMO_HOST}")
    if parts.port not in (None, 443):
        raise DemoMirrorSafetyError("refusing order transport: unexpected port")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise DemoMirrorSafetyError("refusing order transport: unexpected base URL")
    if parts.path not in ("", "/"):
        raise DemoMirrorSafetyError("refusing order transport: unexpected base path")
    return f"https://{DEMO_HOST}"


def demo_credentials(env: Mapping[str, str] | None = None) -> tuple[str, str] | None:
    """Demo key pair, or None when either value is missing.

    Reads only the demo secret names. A missing key is a dry run, not an error.
    """
    source: Mapping[str, str] = env if env is not None else _os_environ()
    key = str(source.get(DEMO_KEY_ENV, "") or "").strip()
    secret = str(source.get(DEMO_SECRET_ENV, "") or "").strip()
    if not key or not secret:
        return None
    return key, secret


def _os_environ() -> Mapping[str, str]:
    import os

    return os.environ


def _aware(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        return moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


def _parse_day(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    if len(text) < 10:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _positive(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number <= 0:
        return None
    return number


def _number(value: Any) -> bool:
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def _chart_filename(ticker: str) -> str:
    """Same slug as ``price_charts.chart_filename``."""
    return re.sub(r"[^A-Za-z0-9._-]+", "_", ticker) + ".json"


def next_weekday(day: date) -> date:
    nxt = day + timedelta(days=1)
    while nxt.weekday() >= 5:
        nxt += timedelta(days=1)
    return nxt


def window_open(market: str, fill_session: Any, now: datetime) -> bool | None:
    """True while ``now`` is still at or before the fill session's cash close.

    None when the market has no registered close. Callers fail closed.
    """
    day = _parse_day(fill_session)
    if day is None:
        return None
    try:
        close_at = session_close(str(market or ""), day)
    except UnknownMarketClose:
        return None
    return _aware(now) <= close_at


def send_window(market: str, day: Any, now: datetime) -> str | None:
    """Where ``now`` sits against the send window of ``day``'s cash close.

    ``open`` from 40 to 3 minutes before the close, ``early`` before that,
    ``closed`` after it. A weekend day is ``early`` for no session. None when the
    market has no registered close.
    """
    session = _parse_day(day)
    if session is None:
        return None
    try:
        close_at = session_close(str(market or ""), session)
    except UnknownMarketClose:
        return None
    if session.weekday() >= 5:
        return "early"
    moment = _aware(now)
    if moment > close_at - SEND_LEAD_MIN:
        return "closed"
    if moment < close_at - SEND_LEAD_MAX:
        return "early"
    return "open"


def round_price(value: float) -> float:
    return float(Decimal(str(value)).quantize(PRICE_QUANTUM, rounding=ROUND_HALF_UP))


def band_price(close: float, side: str) -> float:
    """Signal close moved through by ``NEAR_CLOSE_BAND``, to the cent or penny."""
    factor = Decimal("1") + (
        NEAR_CLOSE_BAND if str(side or "").upper() == "BUY" else -NEAR_CLOSE_BAND
    )
    return float(
        (Decimal(str(close)) * factor).quantize(BAND_PRICE_QUANTUM, rounding=ROUND_HALF_UP)
    )


def share_quantity(
    stake: float,
    price: float,
    stake_currency: str,
    price_currency: str,
) -> tuple[float | None, str | None]:
    """Floored share count, or ``(None, reason)`` when the currencies do not match."""
    stake_ccy = str(stake_currency or "").upper()
    price_ccy = str(price_currency or "").upper()
    level = _positive(price)
    notional = _positive(stake)
    if level is None or notional is None:
        return None, "insufficient_data"
    if stake_ccy == price_ccy:
        minor = Decimal("1")
    else:
        minor = _MINOR_UNITS.get((stake_ccy, price_ccy))
        if minor is None:
            return None, "currency_mismatch"
    raw = Decimal(str(notional)) * minor / Decimal(str(level))
    qty = raw.quantize(QTY_QUANTUM, rounding=ROUND_DOWN)
    if qty <= 0:
        return None, "quantity_below_minimum"
    return float(qty), None


STAKE_FIELDS = ("stake_basis", "stake_gbp", "fx_rate", "fx_rate_source", "fx_as_of")
NO_FX_RATE = "no_fx_rate"


class StakeSizer:
    """The period's entry stake in the market's currency.

    ``local_units`` (period 1) stakes that many units of the market currency.
    ``gbp_equivalent`` converts the period's pound stake at the latest committed
    rate on or before the signal session (``FxHistory``: dated macro snapshots
    plus ``strategy_book_fx_rates.json``; no live quote). No rate means no order.
    """

    def __init__(self, policy: Mapping[str, Any] | None, repo_root: Path | None = None) -> None:
        self.policy = dict(policy or periods.legacy_stake())
        self.repo_root = Path(repo_root) if repo_root is not None else Path()
        self._fx: Any = None

    @property
    def gbp(self) -> bool:
        return self.policy.get("basis") == periods.STAKE_GBP_EQUIVALENT

    def _history(self) -> Any:
        if self._fx is None:
            from value_investor.strategy_book_proof import FxHistory

            self._fx = FxHistory.load(self.repo_root)
        return self._fx

    def size(self, currency: str, day: date) -> dict[str, Any]:
        """``stake`` in ``currency`` plus provenance, or ``error`` when it cannot be sized."""
        if not self.gbp:
            return {"stake": float(self.policy.get("units") or STAKE_UNITS)}
        stake_gbp = float(self.policy["stake_gbp"])
        code = str(currency or "").upper()
        if code == "GBP":
            return {
                "stake": stake_gbp,
                "stake_basis": periods.STAKE_GBP_EQUIVALENT,
                "stake_gbp": stake_gbp,
                "fx_rate": 1.0,
                "fx_rate_source": "same_currency",
                "fx_as_of": None,
            }
        history = self._history()
        rate, as_of, gap = history.gbp_per_unit_as_of(code, day)
        if rate is None or rate <= 0:
            return {
                "error": NO_FX_RATE,
                "stake_basis": periods.STAKE_GBP_EQUIVALENT,
                "stake_gbp": stake_gbp,
                "fx_gap": gap or f"no committed GBP rate for {code or 'unknown currency'}",
            }
        local = Decimal(str(stake_gbp)) / Decimal(str(rate))
        return {
            "stake": float(local.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
            "stake_basis": periods.STAKE_GBP_EQUIVALENT,
            "stake_gbp": stake_gbp,
            "fx_rate": rate,
            "fx_rate_source": history.source,
            "fx_as_of": as_of.isoformat() if as_of else None,
        }


def _apply_stake(plan: dict[str, Any], sized: Mapping[str, Any]) -> bool:
    """Copy the stake onto ``plan``. False (and the row marked not_mirrored) when unsized."""
    for key in (*STAKE_FIELDS, "fx_gap"):
        if key in sized:
            plan[key] = sized[key]
    if sized.get("error"):
        plan["stake"] = None
        plan["action"] = "not_mirrored"
        plan["reason"] = str(sized["error"])
        return False
    plan["stake"] = sized["stake"]
    return True


def floor_shares(value: float) -> float | None:
    number = _positive(value)
    if number is None:
        return None
    qty = Decimal(str(number)).quantize(QTY_QUANTUM, rounding=ROUND_DOWN)
    if qty <= 0:
        return None
    return float(qty)


def _currency_code(value: Any) -> str:
    code = str(value or "").upper()
    return code if len(code) == 3 and code.isalpha() else ""


def account_accepts(account_currency: str, instrument_currency: str) -> bool:
    """True when the practice account can send an order for this instrument currency.

    Trading 212 settles every API order in the account's primary currency, converting
    a foreign-currency instrument at its own rate, so any known currency code is sent.
    A broker rejection is recorded, not retried.
    """
    return bool(_currency_code(account_currency) and _currency_code(instrument_currency))


def fx_conversion(account_currency: str, instrument_currency: str) -> bool:
    """True when the fill converts from the account currency (GBP to GBX is not a conversion)."""
    account = _currency_code(account_currency)
    instrument = _currency_code(instrument_currency)
    if not account or not instrument or account == instrument:
        return False
    return not (account == "GBP" and instrument == "GBX")


def fx_fee(taxes: Any) -> float | None:
    """Total currency-conversion fee from a fill's ``walletImpact.taxes``, or None when absent."""
    total = None
    for row in taxes if isinstance(taxes, list) else []:
        if not isinstance(row, dict) or "CURRENCY_CONVERSION" not in str(row.get("name") or ""):
            continue
        try:
            amount = abs(float(row.get("quantity")))
        except (TypeError, ValueError):
            continue
        if math.isfinite(amount):
            total = (total or 0.0) + amount
    return total


def compute_slippage(
    *,
    side: str,
    raw_price: Any,
    book_price: Any,
    half_spread: Any,
) -> dict[str, Any]:
    """Price slippage of a raw fill versus the book's adjusted close.

    Positive means worse than the book (paid more, or sold for less).
    """
    raw = _positive(raw_price)
    book = _positive(book_price)
    if raw is None or book is None:
        return {"status": "insufficient_data", "price_basis": "raw_fill_vs_book_adjusted_close"}
    side_name = str(side or "").upper()
    if side_name == "BUY":
        pct = raw / book - 1.0
        per_share = raw - book
    elif side_name == "SELL":
        pct = 1.0 - (raw / book)
        per_share = book - raw
    else:
        return {"status": "insufficient_data", "price_basis": "raw_fill_vs_book_adjusted_close"}
    spread = _positive(half_spread)
    if spread is None:
        try:
            spread_value = float(half_spread)
        except (TypeError, ValueError):
            spread_value = None
        else:
            spread_value = (
                spread_value if math.isfinite(spread_value) and spread_value >= 0 else None
            )
    else:
        spread_value = spread
    return {
        "status": "measured",
        "slippage_pct": pct,
        "slippage_per_share": per_share,
        "half_spread": spread_value,
        "vs_half_spread": None if spread_value is None else pct - spread_value,
        "raw_price": raw,
        "book_price": book,
        "price_basis": "raw_fill_vs_book_adjusted_close",
    }


def client_order_ref(episode_id: str, leg: str) -> str:
    return f"sbdemo:{episode_id}:{leg}"


def _catchup_retryable(order: Mapping[str, Any]) -> bool:
    """A catch-up that ended without its full quantity and may be sent again."""
    status = str(order.get("status") or "")
    if status in {"rejected", "submit_unknown", "rate_limited", "cancelled"}:
        return True
    return status == "partial" and bool(order.get("remainder_cancelled"))


def _resend_blocked(order: Mapping[str, Any]) -> bool:
    """True when this reference must not be posted again.

    A market catch-up (entry or exit) that was rejected, cancelled unfilled after its
    send session, or whose submit result is unknown, is retried until
    ``CATCHUP_ATTEMPT_LIMIT`` attempts. Any other leg rejected for quantity precision
    gets one more send, floored to the allowed decimals.
    """
    status = str(order.get("status") or "")
    catchup = str(order.get("leg") or "") in CATCHUP_LEGS
    if catchup and _catchup_retryable(order):
        try:
            attempts = int(order.get("attempt_count") or 0)
        except (TypeError, ValueError):
            attempts = 0
        return attempts >= CATCHUP_ATTEMPT_LIMIT
    if (
        status == "rejected"
        and not order.get("precision_retried")
        and precision_quantity(order.get("quantity"), order.get("detail")) is not None
    ):
        return False
    return status in _NO_RETRY


def _place_rank(plan: Mapping[str, Any]) -> tuple[int, str, str]:
    """Catch-up sells, then limit exits, then catch-up buys, then entries."""
    leg = str(plan.get("leg") or "")
    if leg == CATCHUP_LEG:
        rank = 0
    elif leg == "exit":
        rank = 1
    elif leg == ENTRY_CATCHUP_LEG:
        rank = 2
    else:
        rank = 3
    return (rank, str(plan.get("ticker") or ""), str(plan.get("client_order_ref") or ""))


def sessions_late(exit_session: Any, now: datetime) -> int | None:
    """Weekdays after the book's exit session, up to the catch-up planning date.

    The same evening is 0. The next weekday is 1. None when the session is missing.
    """
    start = _parse_day(exit_session)
    if start is None:
        return None
    end = _aware(now).date()
    if end <= start:
        return 0
    count = 0
    day = start + timedelta(days=1)
    while day <= end:
        if day.weekday() < 5:
            count += 1
        day += timedelta(days=1)
    return count


def ledger_path(repo_root: Path) -> Path:
    return Path(repo_root) / "docs" / "data" / STORE_NAME


def slippage_strip_path(repo_root: Path) -> Path:
    return Path(repo_root) / "docs" / "data" / STRIP_STORE_NAME


def load_ledger(repo_root: Path) -> dict[str, Any] | None:
    path = ledger_path(repo_root)
    if not path.is_file():
        return None
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"{STORE_NAME} is not an object")
    return payload


def _count_field(raw: Mapping[str, Any], key: str) -> int:
    try:
        return int(raw.get(key) or 0)
    except (TypeError, ValueError):
        return 0


def _pct_field(raw: Mapping[str, Any], key: str) -> float | None:
    value = raw.get(key)
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def slippage_dashboard_strip(ledger: Mapping[str, Any] | None) -> dict[str, Any]:
    """Observe-only copy of measured slippage for the dashboard strip.

    Reads the ledger summary. Does not change fills, the assumed half-spread,
    or anything the strategy book scores.
    """
    payload = ledger if isinstance(ledger, Mapping) else {}
    raw = payload.get("slippage") if isinstance(payload.get("slippage"), Mapping) else None
    if raw is None or "measured_count" not in raw:
        fills = [row for row in (payload.get("fills") or []) if isinstance(row, dict)]
        raw = slippage_summary(fills)
    strip = {
        "schema_version": SCHEMA_VERSION,
        "instrument": "strategy-book-demo-slippage-strip-v0",
        "observe_only": True,
        "influences_live": False,
        "feeds_strategy_book": False,
        "replaces_half_spread": False,
        "price_basis": SLIPPAGE_PRICE_BASIS,
        "generated_at": payload.get("generated_at"),
        "source": f"docs/data/{STORE_NAME}",
        "measured_count": _count_field(raw, "measured_count"),
        "median_pct": _pct_field(raw, "median_pct"),
        "entry_on_time_count": _count_field(raw, "entry_on_time_count"),
        "entry_on_time_median_pct": _pct_field(raw, "entry_on_time_median_pct"),
        "on_time_count": _count_field(raw, "on_time_count"),
        "on_time_median_pct": _pct_field(raw, "on_time_median_pct"),
        "catchup_count": _count_field(raw, "catchup_count"),
        "catchup_median_pct": _pct_field(raw, "catchup_median_pct"),
        "fx_fee_count": _count_field(raw, "fx_fee_count"),
        "fx_fee_median_pct": _pct_field(raw, "fx_fee_median_pct"),
        "note": SLIPPAGE_STRIP_NOTE,
    }
    if isinstance(payload.get("period"), dict) or payload.get("prior_periods"):
        strip["period"] = _period_brief(payload)
        strip["prior_periods"] = _prior_brief(payload)
    return strip


def _persist_ledger(root: Path, payload: dict[str, Any]) -> None:
    """Write the raw-price ledger and the small dashboard strip together."""
    payload["influences_live"] = False
    _write_json(ledger_path(root), payload)
    _write_json(slippage_strip_path(root), slippage_dashboard_strip(payload))


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _read_json(path: Path) -> Any:
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _overlay_index(repo_root: Path) -> dict[tuple[str, str], dict[str, Any]]:
    root = Path(repo_root) / "docs" / "data" / "library" / "t212_coverage" / "by_market"
    found: dict[tuple[str, str], dict[str, Any]] = {}
    if not root.is_dir():
        return found
    for path in sorted(root.glob("*.json")):
        payload = _read_json(path)
        rows = payload.get("rows") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            continue
        market = path.stem
        for row in rows:
            if not isinstance(row, dict):
                continue
            ticker = str(row.get("ticker") or "")
            if ticker and (market, ticker) not in found:
                found[(market, ticker)] = row
    return found


def _listing_decision(row: dict[str, Any] | None, on_day: date) -> tuple[str, str | None]:
    if not row:
        return "unmapped", "unmapped_instrument"
    updated = _parse_day(row.get("updated_at"))
    if updated is None:
        return "unknown", "t212_unknown"
    if (on_day - updated).days > T212_CATALOGUE_MAX_AGE_DAYS:
        return "unknown", "t212_unknown"
    basis = str(row.get("basis") or row.get("broker_basis") or "")
    tradable = row.get("tradable_on_t212")
    ticker = str(row.get("t212_ticker") or "").strip()
    if basis != "catalogue_hit" or tradable is not True:
        return "not_listed", "not_listed"
    if not ticker:
        return "unmapped", "unmapped_instrument"
    return "mirror", None


def _signal_close(repo_root: Path, ticker: str, session: date) -> dict[str, Any]:
    path = Path(repo_root) / "docs" / "data" / "charts" / _chart_filename(ticker)
    if not path.is_file():
        return {"status": "insufficient_data", "reason": "no_chart"}
    payload = _read_json(path)
    if not isinstance(payload, dict):
        return {"status": "insufficient_data", "reason": "no_chart"}
    dates = payload.get("dates") if isinstance(payload.get("dates"), list) else []
    closes = payload.get("closes") if isinstance(payload.get("closes"), list) else []
    last = str(dates[-1])[:10] if dates else None
    token = session.isoformat()
    close: float | None = None
    for day, value in zip(dates, closes, strict=False):
        if str(day)[:10] == token:
            close = _positive(value)
    if close is None:
        if last is not None and last < token:
            return {"status": "not_mirrored", "reason": "stale_quote", "chart_last": last}
        return {"status": "insufficient_data", "reason": "no_signal_close", "chart_last": last}
    return {
        "status": "ok",
        "close": close,
        "currency_label": payload.get("currency"),
        "as_of": payload.get("as_of"),
        "chart_last": last,
    }


def _blank_plan(
    *,
    episode_id: str,
    leg: str,
    market: str,
    ticker: str,
    column: str,
    signal_session: str | None,
    observe_data_commit: Any,
    planned_at: str,
) -> dict[str, Any]:
    return {
        "client_order_ref": client_order_ref(episode_id, leg),
        "episode_id": episode_id,
        "leg": leg,
        "action": "not_mirrored",
        "reason": None,
        "column": column,
        "market": market,
        "ticker": ticker,
        "signal_session": signal_session,
        "fill_session": None,
        "side": "BUY" if leg == "entry" else "SELL",
        "order_type": "LIMIT",
        "time_validity": TIME_VALIDITY,
        "t212_ticker": None,
        "t212_listed": None,
        "currency": None,
        "instrument_currency": None,
        "stake": None,
        "limit_price": None,
        "limit_currency": None,
        "quantity": None,
        "half_spread": None,
        "chart_close": None,
        "chart_currency_label": None,
        "chart_as_of": None,
        "price_basis": None,
        "observe_data_commit": observe_data_commit,
        "planned_at": planned_at,
        "broker_order_id": None,
        "influences_live": False,
    }


def _plan_candidate(
    *,
    repo_root: Path,
    overlay: dict[tuple[str, str], dict[str, Any]],
    episode_id: str,
    leg: str,
    market: str,
    ticker: str,
    column: str,
    signal_session: str | None,
    listed_override: Any,
    observe_data_commit: Any,
    now: datetime,
    sizer: StakeSizer | None = None,
) -> dict[str, Any]:
    planned_at = _aware(now).isoformat()
    sizer = sizer or StakeSizer(None)
    plan = _blank_plan(
        episode_id=episode_id,
        leg=leg,
        market=market,
        ticker=ticker,
        column=column,
        signal_session=signal_session,
        observe_data_commit=observe_data_commit,
        planned_at=planned_at,
    )
    if column != PRIMARY:
        plan["reason"] = "not_primary"
        return plan
    signal_day = _parse_day(signal_session)
    if not market or not ticker or signal_day is None:
        plan["action"] = "insufficient_data"
        plan["reason"] = "insufficient_data"
        return plan
    plan["signal_session"] = signal_day.isoformat()
    if listed_override is False:
        plan["t212_listed"] = False
        plan["reason"] = "not_listed"
        return plan
    if listed_override is not None and listed_override is not True:
        plan["t212_listed"] = listed_override
        plan["reason"] = "t212_unknown"
        return plan
    row = overlay.get((market, ticker))
    state, reason = _listing_decision(row, signal_day)
    if listed_override is True and state != "mirror":
        plan["t212_listed"] = True
        plan["reason"] = "unmapped_instrument" if state != "not_listed" else "not_listed"
        if state == "unknown":
            plan["reason"] = "t212_unknown"
        return plan
    if state != "mirror" or row is None:
        plan["t212_listed"] = False if state == "not_listed" else "unknown"
        plan["reason"] = reason
        return plan
    plan["t212_listed"] = True
    plan["t212_ticker"] = str(row.get("t212_ticker") or "").strip()
    plan["instrument_currency"] = str(row.get("t212_currency") or "").upper() or None
    plan["limit_currency"] = plan["instrument_currency"]
    costs = costs_for_market(market)
    plan["currency"] = costs.currency
    plan["stake"] = None if sizer.gbp else float(sizer.policy.get("units") or STAKE_UNITS)
    plan["half_spread"] = float(costs.half_spread)
    fill_day = next_weekday(signal_day)
    plan["fill_session"] = fill_day.isoformat()
    quote = _signal_close(repo_root, ticker, signal_day)
    plan["chart_as_of"] = quote.get("as_of")
    plan["chart_currency_label"] = quote.get("currency_label")
    if quote.get("status") != "ok":
        plan["action"] = str(quote.get("status") or "insufficient_data")
        plan["reason"] = quote.get("reason")
        return plan
    plan["chart_close"] = quote["close"]
    plan["limit_price"] = band_price(float(quote["close"]), str(plan["side"]))
    plan["limit_band"] = float(NEAR_CLOSE_BAND)
    plan["price_basis"] = "signal_session_chart_close_through_band_as_instrument_currency"
    open_now = window_open(market, fill_day, now)
    if open_now is None:
        plan["action"] = "insufficient_data"
        plan["reason"] = "no_session_close"
        return plan
    if not open_now:
        plan["reason"] = "missed_fill_session"
        return plan
    if leg == "exit":
        plan["action"] = "would_place"
        plan["reason"] = None
        return plan
    if not _apply_stake(plan, sizer.size(str(costs.currency), signal_day)):
        return plan
    qty, qty_reason = share_quantity(
        float(plan["stake"]),
        float(quote["close"]),
        str(costs.currency),
        str(plan["instrument_currency"] or ""),
    )
    if qty is None:
        plan["reason"] = qty_reason
        if qty_reason == "insufficient_data":
            plan["action"] = "insufficient_data"
        return plan
    plan["quantity"] = qty
    plan["action"] = "would_place"
    plan["reason"] = None
    return plan


def _latest_close(repo_root: Path, ticker: str) -> dict[str, Any]:
    """Last stored chart close, for sizing a catch-up buy. Not a live quote."""
    path = Path(repo_root) / "docs" / "data" / "charts" / _chart_filename(ticker)
    payload = _read_json(path) if path.is_file() else None
    if not isinstance(payload, dict):
        return {"status": "insufficient_data", "reason": "no_chart"}
    dates: list[Any] = payload["dates"] if isinstance(payload.get("dates"), list) else []
    closes: list[Any] = payload["closes"] if isinstance(payload.get("closes"), list) else []
    for day, value in reversed(list(zip(dates, closes, strict=False))):
        close = _positive(value)
        if close is not None:
            return {"status": "ok", "close": close, "session": str(day)[:10]}
    return {"status": "insufficient_data", "reason": "no_signal_close"}


def _episode_id(market: str, ticker: str, column: str, signal_session: str) -> str:
    return f"{market}:{ticker}:{column}:{signal_session}"


def build_plans(
    repo_root: Path,
    observe: Mapping[str, Any],
    now: datetime,
    *,
    overlay: dict[tuple[str, str], dict[str, Any]] | None = None,
    sizer: StakeSizer | None = None,
) -> list[dict[str, Any]]:
    """Plan rows for pending entries and pending exits. Does not place orders."""
    root = Path(repo_root)
    listing = overlay if overlay is not None else _overlay_index(root)
    commit = observe.get("data_commit")
    plans: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(plan: dict[str, Any]) -> None:
        ref = str(plan.get("client_order_ref") or "")
        if not ref or ref in seen:
            return
        seen.add(ref)
        plans.append(plan)

    events = observe.get("events") if isinstance(observe.get("events"), list) else []
    episodes = observe.get("episodes") if isinstance(observe.get("episodes"), list) else []
    open_ids = {
        str(row.get("episode_id") or "")
        for row in episodes
        if isinstance(row, dict) and str(row.get("status") or "") in {"open", "closed"}
    }
    for event in events:
        if not isinstance(event, dict) or event.get("kind") != "pending_fill":
            continue
        market = str(event.get("market") or "")
        ticker = str(event.get("ticker") or "")
        column = str(event.get("column") or "")
        signal = str(event.get("session") or "")[:10] or None
        episode_id = _episode_id(market, ticker, column, signal or "")
        if episode_id in open_ids:
            add(
                {
                    "client_order_ref": client_order_ref(episode_id, "entry"),
                    "episode_id": episode_id,
                    "leg": "entry",
                    "action": "not_mirrored",
                    "reason": "already_open",
                    "market": market,
                    "ticker": ticker,
                    "column": column,
                    "signal_session": signal,
                    "side": "BUY",
                    "observe_data_commit": commit,
                    "planned_at": _aware(now).isoformat(),
                    "influences_live": False,
                }
            )
            continue
        add(
            _plan_candidate(
                repo_root=root,
                overlay=listing,
                episode_id=episode_id,
                leg="entry",
                market=market,
                ticker=ticker,
                column=column,
                signal_session=signal,
                listed_override=None,
                observe_data_commit=commit,
                now=now,
                sizer=sizer,
            )
        )

    for episode in episodes:
        if not isinstance(episode, dict):
            continue
        market = str(episode.get("market") or "")
        ticker = str(episode.get("ticker") or "")
        column = str(episode.get("column") or "")
        signal = str(episode.get("signal_session") or "")[:10] or None
        episode_id = str(
            episode.get("episode_id") or _episode_id(market, ticker, column, signal or "")
        )
        # The walker writes "unknown" when its own catalogue read was missing; the
        # mirror then decides from the overlay, as it does for pending signals.
        listed = episode.get("t212_listed")
        if not isinstance(listed, bool):
            listed = None
        if episode.get("status") == "pending_fill":
            add(
                _plan_candidate(
                    repo_root=root,
                    overlay=listing,
                    episode_id=episode_id,
                    leg="entry",
                    market=market,
                    ticker=ticker,
                    column=column,
                    signal_session=signal,
                    listed_override=listed,
                    observe_data_commit=commit,
                    now=now,
                    sizer=sizer,
                )
            )
        if episode.get("pending_exit"):
            exit_signal = str(episode.get("exit_signal_session") or "")[:10] or signal
            add(
                _plan_candidate(
                    repo_root=root,
                    overlay=listing,
                    episode_id=episode_id,
                    leg="exit",
                    market=market,
                    ticker=ticker,
                    column=column,
                    signal_session=exit_signal,
                    listed_override=listed,
                    observe_data_commit=commit,
                    now=now,
                    sizer=sizer,
                )
            )
    return plans


def ledger_quantities(events: list[dict[str, Any]]) -> dict[str, float]:
    """Share balance by Trading 212 ticker. Delistings do not change the quantity."""
    qty: dict[str, float] = {}
    for event in events:
        if not isinstance(event, dict):
            continue
        ticker = str(event.get("t212_ticker") or "")
        if not ticker:
            continue
        kind = str(event.get("type") or "")
        if kind == "fill":
            shares = _positive(event.get("quantity"))
            if shares is None:
                continue
            sign = 1.0 if str(event.get("side") or "").upper() == "BUY" else -1.0
            qty[ticker] = qty.get(ticker, 0.0) + sign * shares
        elif kind in {"split", "corporate_action"} and event.get("quantity") is not None:
            try:
                qty[ticker] = qty.get(ticker, 0.0) + float(event["quantity"])
            except (TypeError, ValueError):
                continue
    return qty


def attach_exit_quantities(plans: list[dict[str, Any]], events: list[dict[str, Any]]) -> None:
    held = ledger_quantities(events)
    for plan in plans:
        if plan.get("leg") != "exit" or plan.get("action") != "would_place":
            continue
        ticker = str(plan.get("t212_ticker") or "")
        qty = floor_shares(held.get(ticker, 0.0))
        if qty is None:
            plan["action"] = "not_mirrored"
            plan["reason"] = "no_demo_position"
            plan["quantity"] = None
            continue
        plan["quantity"] = qty


def shares_by_episode(events: list[dict[str, Any]]) -> dict[str, float]:
    """Remaining shares by episode. Splits with one owner follow that episode."""
    qty: dict[str, float] = {}
    owners: dict[str, set[str]] = {}
    corporate: list[tuple[str, float]] = []
    for event in events:
        if not isinstance(event, dict):
            continue
        kind = str(event.get("type") or "")
        episode_id = str(event.get("episode_id") or "")
        ticker = str(event.get("t212_ticker") or "")
        if kind == "fill" and episode_id:
            shares = _positive(event.get("quantity"))
            if shares is None:
                continue
            sign = 1.0 if str(event.get("side") or "").upper() == "BUY" else -1.0
            qty[episode_id] = qty.get(episode_id, 0.0) + sign * shares
            if ticker:
                owners.setdefault(ticker, set()).add(episode_id)
        elif kind in {"split", "corporate_action"} and event.get("quantity") is not None:
            try:
                delta = float(event["quantity"])
            except (TypeError, ValueError):
                continue
            if episode_id:
                qty[episode_id] = qty.get(episode_id, 0.0) + delta
            elif ticker:
                corporate.append((ticker, delta))
    for ticker, delta in corporate:
        held_by = owners.get(ticker) or set()
        if len(held_by) == 1:
            episode_id = next(iter(held_by))
            qty[episode_id] = qty.get(episode_id, 0.0) + delta
    return qty


def _catchup_instrument(
    episode_id: str,
    events: list[dict[str, Any]],
    exit_order: Mapping[str, Any] | None,
    episode: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Ticker and currency for a catch-up sell. Missing fields stay empty."""
    buy = None
    for event in events:
        if (
            isinstance(event, dict)
            and event.get("type") == "fill"
            and str(event.get("episode_id") or "") == episode_id
            and str(event.get("side") or "").upper() == "BUY"
        ):
            buy = event
    source = exit_order or {}
    episode = episode or {}
    market = str(source.get("market") or episode.get("market") or "")
    ticker = str(source.get("ticker") or episode.get("ticker") or "")
    t212 = str(source.get("t212_ticker") or (buy or {}).get("t212_ticker") or "")
    currency = str(
        source.get("limit_currency")
        or source.get("instrument_currency")
        or (buy or {}).get("currency")
        or ""
    ).upper()
    column = str(source.get("column") or episode.get("column") or PRIMARY)
    half_spread = source.get("half_spread")
    if half_spread is None and market:
        half_spread = float(costs_for_market(market).half_spread)
    return {
        "market": market,
        "ticker": ticker,
        "t212_ticker": t212,
        "instrument_currency": currency,
        "column": column,
        "half_spread": half_spread,
    }


def plan_exit_catchups(
    plans: list[dict[str, Any]],
    prior_orders: list[dict[str, Any]],
    events: list[dict[str, Any]],
    episodes: Mapping[str, Mapping[str, Any]],
    now: datetime,
    observe_data_commit: Any,
    not_filled: frozenset[str] | set[str] = frozenset(),
) -> None:
    """Market-sell demo shares the book does not hold.

    That is shares the book has already exited and the limit did not, or shares
    bought for a signal the book never filled (``not_filled``: memo not ready,
    late signal, gap). A catch-up uses ``sbdemo:{episode_id}:exit_catchup`` and is
    planned on the run after the limit remainder was cancelled, or as soon as the
    book closed with no exit order. It is sent in the next near-close window.
    """
    held = shares_by_episode(events)
    by_episode: dict[str, list[dict[str, Any]]] = {}
    for order in prior_orders:
        if isinstance(order, dict) and order.get("episode_id"):
            by_episode.setdefault(str(order["episode_id"]), []).append(order)
    seen = {str(plan.get("client_order_ref") or "") for plan in plans}
    for episode_id, shares in held.items():
        remaining = floor_shares(shares)
        if remaining is None:
            continue
        rows = by_episode.get(episode_id, [])
        catchup = next((row for row in rows if str(row.get("leg") or "") == CATCHUP_LEG), None)
        limit_exit = next((row for row in rows if str(row.get("leg") or "") == "exit"), None)
        entry_row = next((row for row in rows if str(row.get("leg") or "") == "entry"), None)
        episode = episodes.get(episode_id)
        ref = client_order_ref(episode_id, CATCHUP_LEG)
        if catchup and _resend_blocked(catchup):
            if _catchup_retryable(catchup):
                facts = _catchup_instrument(episode_id, events, limit_exit or entry_row, episode)
                plans.append(
                    {
                        "client_order_ref": ref,
                        "episode_id": episode_id,
                        "leg": CATCHUP_LEG,
                        "order_type": "MARKET",
                        "action": "stuck",
                        "reason": "catchup_attempt_limit",
                        "side": "SELL",
                        "quantity": remaining,
                        "sessions_late": catchup.get("sessions_late"),
                        "fill_session": catchup.get("fill_session"),
                        "observe_data_commit": observe_data_commit,
                        "planned_at": _aware(now).isoformat(),
                        "influences_live": False,
                        **facts,
                    }
                )
            continue
        if (
            catchup
            and str(catchup.get("status") or "")
            in {"submitting", "placed", "partial", "filled", "cancelling"}
            and not _catchup_retryable(catchup)
        ):
            continue
        reason = None
        if limit_exit is not None:
            status = str(limit_exit.get("status") or "")
            unfilled = status in {"cancelled", "rejected"} or (
                status == "partial" and bool(limit_exit.get("remainder_cancelled"))
            )
            if unfilled:
                reason = "unfilled_exit"
        elif episode is not None and str(episode.get("status") or "") == "closed":
            reason = "missed_exit_order"
        elif episode is None and episode_id in not_filled:
            reason = "book_not_filled"
        if reason is None or ref in seen:
            continue
        if catchup and str(catchup.get("catchup_reason") or "") in {
            "unfilled_exit",
            "missed_exit_order",
            "book_not_filled",
        }:
            reason = str(catchup["catchup_reason"])
        facts = _catchup_instrument(episode_id, events, limit_exit or entry_row, episode)
        if facts["column"] not in {"", PRIMARY}:
            continue
        if not facts["t212_ticker"] or not facts["instrument_currency"]:
            plans.append(
                {
                    "client_order_ref": ref,
                    "episode_id": episode_id,
                    "leg": CATCHUP_LEG,
                    "order_type": "MARKET",
                    "action": "insufficient_data",
                    "reason": "unmapped_instrument",
                    "side": "SELL",
                    "quantity": remaining,
                    "observe_data_commit": observe_data_commit,
                    "planned_at": _aware(now).isoformat(),
                    "influences_live": False,
                    **facts,
                }
            )
            seen.add(ref)
            continue
        exit_session = None
        if episode is not None:
            exit_session = episode.get("exit_session") or episode.get("exit_fill_session")
        if exit_session is None and limit_exit is not None:
            exit_session = limit_exit.get("fill_session")
        if exit_session is None and reason == "book_not_filled" and entry_row is not None:
            exit_session = entry_row.get("fill_session")
        late = sessions_late(exit_session, now)
        if catchup is not None and catchup.get("sessions_late") is not None and late is None:
            late = catchup.get("sessions_late")
        plans.append(
            {
                "client_order_ref": ref,
                "episode_id": episode_id,
                "leg": CATCHUP_LEG,
                "order_type": "MARKET",
                "action": "would_place",
                "reason": reason,
                "side": "SELL",
                "quantity": remaining,
                "sessions_late": late,
                "fill_session": str(exit_session)[:10] if exit_session else None,
                "time_validity": None,
                "limit_price": None,
                "observe_data_commit": observe_data_commit,
                "planned_at": _aware(now).isoformat(),
                "influences_live": False,
                **facts,
            }
        )
        seen.add(ref)


_NOT_FILLED_KINDS = frozenset(
    {"memo_not_ready", "memo_blocked", "late_signal", "gap_drop", "no_next_bar"}
)


def not_filled_episode_ids(observe: Mapping[str, Any]) -> set[str]:
    """Primary signals the book recorded as not filled. Demo shares there are not the book's."""
    found: set[str] = set()
    events = observe.get("events") if isinstance(observe.get("events"), list) else []
    for event in events:
        if not isinstance(event, dict) or event.get("kind") not in _NOT_FILLED_KINDS:
            continue
        if str(event.get("column") or PRIMARY) != PRIMARY:
            continue
        market = str(event.get("market") or "")
        ticker = str(event.get("ticker") or "")
        session = str(event.get("session") or "")[:10]
        if market and ticker and session:
            found.add(_episode_id(market, ticker, PRIMARY, session))
    return found


def plan_entry_catchups(
    plans: list[dict[str, Any]],
    prior_orders: list[dict[str, Any]],
    events: list[dict[str, Any]],
    episodes: Mapping[str, Mapping[str, Any]],
    now: datetime,
    observe_data_commit: Any,
    *,
    repo_root: Path,
    overlay: dict[tuple[str, str], dict[str, Any]] | None = None,
    sizer: StakeSizer | None = None,
) -> None:
    """Market-buy open book positions the demo account does not hold.

    The book filled the episode at a close the demo order missed (the limit was
    cancelled, rejected or only partly filled), or the mirror never sent an entry
    (``missed_entry_order``). Uses ``sbdemo:{episode_id}:entry_catchup``, sized at
    the stake over the latest stored close, and is sent in the next near-close
    window. An entry order that may still be working is left alone.
    """
    root = Path(repo_root)
    listing = overlay if overlay is not None else _overlay_index(root)
    sizer = sizer or StakeSizer(None)
    held = shares_by_episode(events)
    by_episode: dict[str, list[dict[str, Any]]] = {}
    for order in prior_orders:
        if isinstance(order, dict) and order.get("episode_id"):
            by_episode.setdefault(str(order["episode_id"]), []).append(order)
    seen = {str(plan.get("client_order_ref") or "") for plan in plans}
    for episode_id, episode in episodes.items():
        if str(episode.get("column") or "") != PRIMARY:
            continue
        if str(episode.get("status") or "") != "open" or episode.get("pending_exit"):
            continue
        ref = client_order_ref(episode_id, ENTRY_CATCHUP_LEG)
        if ref in seen:
            continue
        market = str(episode.get("market") or "")
        ticker = str(episode.get("ticker") or "")
        rows = by_episode.get(episode_id, [])
        entry = next((row for row in rows if str(row.get("leg") or "") == "entry"), None)
        catchup = next(
            (row for row in rows if str(row.get("leg") or "") == ENTRY_CATCHUP_LEG), None
        )
        have = held.get(episode_id, 0.0)
        base = {
            "client_order_ref": ref,
            "episode_id": episode_id,
            "leg": ENTRY_CATCHUP_LEG,
            "order_type": "MARKET",
            "side": "BUY",
            "column": PRIMARY,
            "market": market,
            "ticker": ticker,
            "signal_session": str(episode.get("signal_session") or "")[:10] or None,
            "fill_session": str(episode.get("fill_session") or "")[:10] or None,
            "time_validity": None,
            "limit_price": None,
            "observe_data_commit": observe_data_commit,
            "planned_at": _aware(now).isoformat(),
            "influences_live": False,
        }
        if catchup is not None and _resend_blocked(catchup):
            if _catchup_retryable(catchup):
                plans.append(
                    {
                        **base,
                        **{
                            key: catchup.get(key)
                            for key in ("t212_ticker", "instrument_currency", "quantity")
                        },
                        "action": "stuck",
                        "reason": "catchup_attempt_limit",
                        "sessions_late": catchup.get("sessions_late"),
                    }
                )
                seen.add(ref)
            continue
        if (
            catchup is not None
            and str(catchup.get("status") or "")
            in {"submitting", "placed", "partial", "filled", "cancelling"}
            and not _catchup_retryable(catchup)
        ):
            continue
        if entry is None:
            if have > QTY_TOLERANCE:
                continue
            reason = "missed_entry_order"
        else:
            status = str(entry.get("status") or "")
            unfilled = status in {"cancelled", "rejected"} or (
                status == "partial" and bool(entry.get("remainder_cancelled"))
            )
            if not unfilled:
                continue
            reason = "unfilled_entry"
        if catchup is not None and catchup.get("catchup_reason"):
            reason = str(catchup["catchup_reason"])
        signal_day = _parse_day(base["signal_session"]) or _aware(now).date()
        state, listing_reason = _listing_decision(listing.get((market, ticker)), signal_day)
        if state != "mirror":
            plans.append({**base, "action": "not_mirrored", "reason": listing_reason})
            seen.add(ref)
            continue
        row = listing[(market, ticker)]
        instrument_ccy = str(row.get("t212_currency") or "").upper() or None
        costs = costs_for_market(market)
        quote = _latest_close(root, ticker)
        sized = dict(base)
        sized.update(
            {
                "t212_ticker": str(row.get("t212_ticker") or "").strip(),
                "t212_listed": True,
                "instrument_currency": instrument_ccy,
                "limit_currency": instrument_ccy,
                "currency": costs.currency,
                "stake": None if sizer.gbp else float(sizer.policy.get("units") or STAKE_UNITS),
                "half_spread": float(costs.half_spread),
                "sizing_close": quote.get("close"),
                "sizing_session": quote.get("session"),
                "sessions_late": sessions_late(base["fill_session"], now),
            }
        )
        target = _positive((entry or {}).get("quantity"))
        if target is None:
            if quote.get("status") != "ok":
                sized.update({"action": "insufficient_data", "reason": quote.get("reason")})
                plans.append(sized)
                seen.add(ref)
                continue
            if not _apply_stake(sized, sizer.size(str(costs.currency), signal_day)):
                plans.append(sized)
                seen.add(ref)
                continue
            target, qty_reason = share_quantity(
                float(sized["stake"]),
                float(quote["close"]),
                str(costs.currency),
                str(instrument_ccy or ""),
            )
            if target is None:
                sized.update(
                    {
                        "action": "insufficient_data"
                        if qty_reason == "insufficient_data"
                        else "not_mirrored",
                        "reason": qty_reason,
                    }
                )
                plans.append(sized)
                seen.add(ref)
                continue
        remaining = floor_shares(target - have)
        if remaining is None:
            continue
        sized.update({"action": "would_place", "reason": reason, "quantity": remaining})
        plans.append(sized)
        seen.add(ref)


def _send_day(plan: Mapping[str, Any], now: datetime) -> Any:
    """Session the order would fill in: the planned fill session, or today for a catch-up."""
    if str(plan.get("leg") or "") in CATCHUP_LEGS:
        return _aware(now).date()
    return plan.get("fill_session")


def apply_send_window(plans: list[dict[str, Any]], now: datetime) -> None:
    """Hold every placeable row until its market's near-close send window.

    A row outside the window becomes ``waiting``. It is planned again on the next
    run. An entry or exit whose window has passed before its close is
    ``missed_send_window``; the catch-up path picks it up once the book has moved.
    """
    for plan in plans:
        if plan.get("action") != "would_place":
            continue
        day = _send_day(plan, now)
        state = send_window(str(plan.get("market") or ""), day, now)
        plan["send_session"] = str(day)[:10] if day else None
        if state == "open":
            continue
        if state is None:
            plan["action"] = "insufficient_data"
            plan["reason"] = "no_session_close"
        elif state == "closed" and str(plan.get("leg") or "") not in CATCHUP_LEGS:
            plan["action"] = "not_mirrored"
            plan["reason"] = "missed_send_window"
        else:
            plan["action"] = "waiting"
            plan["wait_reason"] = "before_send_window"


def stamp_waiting_since(
    plans: list[dict[str, Any]], prior_plans: list[dict[str, Any]], now: datetime
) -> None:
    """Carry the first time each ``waiting`` row began waiting across runs."""
    since = {
        str(row.get("client_order_ref")): row.get("waiting_since")
        for row in prior_plans
        if row.get("action") == "waiting" and row.get("waiting_since")
    }
    for plan in plans:
        if plan.get("action") == "waiting":
            ref = str(plan.get("client_order_ref") or "")
            plan["waiting_since"] = since.get(ref) or _aware(now).isoformat()


def apply_order_cap(plans: list[dict[str, Any]], order_cap: int | None = None) -> int:
    """Mark placeable rows past the hard cap as ``capped``. Returns the cap used."""
    requested = ORDER_CAP if order_cap is None else int(order_cap)
    cap = max(0, min(requested, ORDER_CAP))
    placeable = [plan for plan in plans if plan.get("action") == "would_place"]
    placeable.sort(key=_place_rank)
    for index, plan in enumerate(placeable):
        if index >= cap:
            plan["action"] = "capped"
            plan["reason"] = "order_cap"
    return cap


def merge_prior_plans(
    fresh: list[dict[str, Any]],
    prior_plans: list[dict[str, Any]] | None,
    prior_orders: list[dict[str, Any]] | None,
    now: datetime,
) -> list[dict[str, Any]]:
    """Keep sent orders from being planned again. Close unsent rows whose window ended."""
    by_ref = {str(plan.get("client_order_ref") or ""): plan for plan in fresh}
    orders = {
        str(row.get("client_order_ref") or ""): row
        for row in (prior_orders or [])
        if isinstance(row, dict)
    }
    for old in prior_plans or []:
        if not isinstance(old, dict):
            continue
        ref = str(old.get("client_order_ref") or "")
        if not ref:
            continue
        order = orders.get(ref) or {}
        if order or ref.endswith((":exit_catchup", ":entry_catchup")):
            sent = _resend_blocked(order)
        else:
            sent = str(old.get("action") or "") in _NO_RETRY
        current = by_ref.get(ref)
        if current is not None:
            if sent and current.get("action") == "would_place":
                current["action"] = "already_working"
                current["reason"] = None
                current["broker_order_id"] = order.get("broker_order_id") or old.get(
                    "broker_order_id"
                )
            continue
        if str(old.get("action") or "") not in {"would_place", "capped"} and not sent:
            continue
        if sent:
            if current is None:
                row = dict(old)
                row["planned_at"] = _aware(now).isoformat()
                row["influences_live"] = False
                row["action"] = "already_working"
                row["broker_order_id"] = order.get("broker_order_id") or old.get("broker_order_id")
                fresh.append(row)
                by_ref[ref] = row
            continue
        row = dict(old)
        row["planned_at"] = _aware(now).isoformat()
        row["influences_live"] = False
        closed = window_open(str(row.get("market") or ""), row.get("fill_session"), now)
        row["action"] = "not_mirrored"
        row["reason"] = "missed_fill_session" if closed is False else "signal_gone"
        fresh.append(row)
        by_ref[ref] = row
    return fresh


def entry_fill_close(episode_id: str, episodes: Mapping[str, Mapping[str, Any]]) -> datetime | None:
    """Cash close of the episode's entry fill session (the book's fill), as UTC.

    Falls back to the weekday after the signal in the episode id
    (``market:ticker:column:signal``) when the book has not filled it yet.
    """
    episode = episodes.get(episode_id) or {}
    parts = str(episode_id or "").split(":")
    market = str(episode.get("market") or (parts[0] if len(parts) >= 4 else ""))
    fill_day = _parse_day(episode.get("fill_session"))
    if fill_day is None:
        signal = _parse_day(episode.get("signal_session") or (parts[-1] if len(parts) >= 4 else ""))
        if signal is None:
            return None
        fill_day = next_weekday(signal)
    try:
        return session_close(market, fill_day)
    except UnknownMarketClose:
        return datetime.combine(fill_day, clock_time(23, 59), tzinfo=UTC)


def episode_in_period(
    episode_id: str, episodes: Mapping[str, Mapping[str, Any]], start: datetime | None
) -> bool:
    """True when the episode's entry fills at or after the period start.

    An episode the book filled before a practice-account reset is not the new
    account's. An unreadable episode id is treated as before the start.
    """
    if start is None:
        return True
    close = entry_fill_close(episode_id, episodes)
    return close is not None and close >= start


def apply_period_start(
    plans: list[dict[str, Any]],
    episodes: Mapping[str, Mapping[str, Any]],
    start: datetime | None,
) -> int:
    """Mark primary rows whose entry filled before the period start ``not_mirrored``.

    No entry, exit or catch-up is sent for them. Returns how many rows changed.
    """
    if start is None:
        return 0
    changed = 0
    for plan in plans:
        if str(plan.get("column") or PRIMARY) != PRIMARY:
            continue
        if episode_in_period(str(plan.get("episode_id") or ""), episodes, start):
            continue
        if (
            plan.get("action") == "not_mirrored"
            and plan.get("reason") == periods.BEFORE_PERIOD_START
        ):
            continue
        plan["action"] = "not_mirrored"
        plan["reason"] = periods.BEFORE_PERIOD_START
        plan["period_started_at"] = start.isoformat()
        changed += 1
    return changed


def _open_tickers(events: list[dict[str, Any]]) -> int:
    return sum(1 for qty in ledger_quantities(events).values() if qty > QTY_TOLERANCE)


def closed_period_summary(
    archive: Mapping[str, Any],
    episodes: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """Frozen stats of an archived period, computed from its own rows only."""
    period = archive.get("period") if isinstance(archive.get("period"), dict) else {}
    ended = periods.parse_instant(period.get("ended_at"))
    orders = [row for row in archive.get("orders") or [] if isinstance(row, dict)]
    events = [row for row in archive.get("ledger") or [] if isinstance(row, dict)]
    fills = [row for row in archive.get("fills") or [] if isinstance(row, dict)]
    recon = archive.get("reconciliation") if isinstance(archive.get("reconciliation"), dict) else {}
    transactions: dict[str, float] = {}
    for event in events:
        if event.get("type") != "transaction":
            continue
        kind = str(event.get("transaction_type") or "UNKNOWN")
        try:
            transactions[kind] = transactions.get(kind, 0.0) + float(event.get("cash") or 0)
        except (TypeError, ValueError):
            transactions.setdefault(kind, 0.0)
    return {
        "period_id": period.get("period_id"),
        "started_at": period.get("started_at"),
        "ended_at": period.get("ended_at"),
        "end_reason": period.get("end_reason"),
        "archive": period.get("archive"),
        "orders": len(orders),
        "fills": len(fills),
        "ledger_events": len(events),
        "open_positions_at_end": _open_tickers(events),
        "transactions_by_type": transactions,
        "opening_cash": period.get("opening_cash"),
        "slippage": slippage_summary(fills),
        "execution": execution_summary(orders, events, episodes, ended or datetime.now(UTC)),
        "reconciliation": {
            "status": recon.get("status"),
            "as_of": recon.get("as_of"),
            "diffs": len(recon.get("diffs") or []),
        },
    }


def _first_time(rows: list[dict[str, Any]]) -> str | None:
    stamps = [
        stamp
        for row in rows
        for stamp in (periods.event_time(row), periods.parse_instant(row.get("submitted_at")))
        if stamp is not None
    ]
    return min(stamps).isoformat() if stamps else None


def _build_archive(
    prior: Mapping[str, Any],
    rows: Mapping[str, list[dict[str, Any]]],
    *,
    period_id: int,
    started_at: Any,
    ended_at: datetime,
    end_reason: str,
    now: datetime,
    episodes: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    archive = {
        key: value
        for key, value in prior.items()
        if key not in {"plans", "orders", "fills", "ledger", "summary", "prior_periods"}
    }
    reconciliation = dict(prior.get("reconciliation") or {})
    generated = periods.parse_instant(prior.get("generated_at"))
    if generated is not None and generated < ended_at:
        reconciliation["as_of"] = prior.get("generated_at")
    else:
        reconciliation = {
            "status": "not_recorded_before_end",
            "as_of": None,
            "diffs": [],
            "last_seen": reconciliation,
        }
    archive.update(
        {
            "archived": True,
            "influences_live": False,
            "archived_at": _aware(now).isoformat(),
            "source_generated_at": prior.get("generated_at"),
            "plans": list(rows.get("plans") or []),
            "orders": list(rows.get("orders") or []),
            "fills": list(rows.get("fills") or []),
            "ledger": list(rows.get("ledger") or []),
            "reconciliation": reconciliation,
        }
    )
    period = dict(prior.get("period") or {})
    period.update(
        {
            "period_id": period_id,
            "started_at": started_at or _first_time([*archive["ledger"], *archive["orders"]]),
            "ended_at": ended_at.isoformat(),
            "end_reason": end_reason,
            "archive": periods.archive_relpath(period_id),
        }
    )
    archive["period"] = period
    archive["slippage"] = slippage_summary(archive["fills"])
    archive["execution"] = execution_summary(
        archive["orders"], archive["ledger"], episodes, ended_at
    )
    archive["summary"] = summarize(archive)
    archive["closed_summary"] = closed_period_summary(archive, episodes)
    archive.setdefault("after_end", {"ledger": [], "fills": [], "orders": []})
    return archive


def enter_current_period(
    root: Path,
    prior: Mapping[str, Any],
    registry: Mapping[str, Any] | None,
    episodes: Mapping[str, Mapping[str, Any]],
    now: datetime,
    *,
    apply: bool,
    configured: bool,
) -> tuple[dict[str, Any], bool]:
    """Archive the ledger's period when the registry has a newer start. Returns (ledger, split).

    The new ledger holds only rows dated at or after the start for episodes the
    new period mirrors. An archive already on disk is kept as written; rows the
    old period gained after its end are appended to its ``after_end`` block.
    With ``apply`` the archive and the new ledger are written at once, so even
    an idle near-close run records the split.
    """
    current = periods.current_period(registry)
    ledger_id = periods.ledger_period_id(prior)
    if current is None or int(current["period_id"]) <= ledger_id:
        return dict(prior), False
    start = periods.parse_instant(current["started_at"])
    assert start is not None
    reason = str(current.get("start_reason") or "account_reset")
    old_row = next(
        (
            row
            for row in (registry or {}).get("periods") or []
            if isinstance(row, dict) and str(row.get("period_id")) == str(ledger_id)
        ),
        {},
    )
    existing = periods.read_archive(root, ledger_id)
    parts = periods.split_ledger(
        prior,
        start=start,
        in_period=lambda episode_id: episode_in_period(episode_id, episodes, start),
        existing_archive=existing,
    )
    has_rows = any(prior.get(name) for name in ("orders", "fills", "ledger"))
    write_archive = False
    if existing is None:
        archive = _build_archive(
            prior,
            parts["archive"],
            period_id=ledger_id,
            started_at=(prior.get("period") or {}).get("started_at") or old_row.get("started_at"),
            ended_at=start,
            end_reason=str(old_row.get("end_reason") or reason),
            now=now,
            episodes=episodes,
        )
        write_archive = has_rows
    else:
        archive = dict(existing)
    if periods.merge_after_end(archive, parts["after_end"], noted_at=_aware(now).isoformat()):
        write_archive = True
    closed = archive.get("closed_summary") or closed_period_summary(archive, episodes)
    prior_periods = [
        row
        for row in prior.get("prior_periods") or []
        if isinstance(row, dict) and row.get("period_id") != ledger_id
    ]
    if has_rows or existing is not None:
        prior_periods.append(dict(closed))
    seed = _empty_store(now, placement="period_started", configured=configured, error=None)
    seed.update(
        {
            "registration_id": prior.get("registration_id"),
            "observe_data_commit": prior.get("observe_data_commit"),
            "observe_generated_at": prior.get("observe_generated_at"),
            "orders": parts["carried"]["orders"],
            "fills": parts["carried"]["fills"],
            "ledger": parts["carried"]["ledger"],
            "reconciliation": {"status": "skipped", "reason": "period_started", "diffs": []},
            "period": {
                "period_id": int(current["period_id"]),
                "started_at": start.isoformat(),
                "start_reason": reason,
                "recorded_at": current.get("recorded_at"),
                "opening_cash": None,
                "stake": periods.stake_policy(current),
            },
            "prior_periods": prior_periods,
        }
    )
    precision = learned_precision(prior)
    if precision:
        seed["quantity_precision"] = precision
    seed["slippage"] = slippage_summary(seed["fills"])
    seed["execution"] = execution_summary(seed["orders"], seed["ledger"], episodes, now)
    seed["summary"] = summarize(seed)
    if apply:
        if write_archive:
            periods.write_json(periods.archive_path(root, ledger_id), archive)
        _persist_ledger(root, seed)
    return seed, True


def start_period(
    repo_root: Path,
    *,
    reset_at: datetime,
    reason: str,
    now: datetime,
    apply: bool,
    note: str | None = None,
) -> dict[str, Any]:
    """Record a period start and split the ledger now. No Trading 212 call."""
    root = Path(repo_root)
    registry, changed = periods.record_period_start(
        periods.load_registry(root), reset_at=reset_at, reason=reason, now=now, note=note
    )
    observe = _read_json(root / "docs" / "data" / "strategy_book_observe.json")
    episodes = _episodes_by_id(observe) if isinstance(observe, dict) else {}
    if apply and changed:
        periods.write_registry(root, registry)
    prior = load_ledger(root) or {}
    ledger, split = enter_current_period(
        root,
        prior,
        registry,
        episodes,
        now,
        apply=apply,
        configured=bool(prior.get("demo_credentials_present")),
    )
    if refresh_paper_periods(root, ledger, episodes, now, apply=apply) and apply:
        ledger["summary"] = summarize(ledger)
        _persist_ledger(root, ledger)
    return {
        "influences_live": False,
        "applied": bool(apply),
        "registry_changed": changed,
        "ledger_split": split,
        "registry": str(periods.registry_path(root).relative_to(root)),
        "period": ledger.get("period"),
        "prior_periods": ledger.get("prior_periods") or [],
    }


def refresh_paper_periods(
    root: Path,
    ledger: dict[str, Any],
    episodes: Mapping[str, Mapping[str, Any]],
    now: datetime,
    *,
    apply: bool,
    fx: Any = None,
) -> int:
    """Update each closed period's paper positions from the book. Returns archives changed.

    A position the period held at its end closes on paper when the forward book
    exits the episode, at the book's exit price; until then it is marked to the
    latest stored chart close. The archive's fills, closed summary and frozen
    reconciliation are not touched. The ledger's ``prior_periods`` rows get the
    paper summary.
    """
    rows = [row for row in ledger.get("prior_periods") or [] if isinstance(row, dict)]
    if not rows:
        return 0
    if fx is None:
        from value_investor.strategy_book_proof import FxHistory

        fx = FxHistory.load(root)

    def mark(ticker: str) -> tuple[float, str] | None:
        quote = _latest_close(root, ticker)
        if quote.get("status") != "ok":
            return None
        return float(quote["close"]), str(quote["session"])

    written = 0
    for row in rows:
        try:
            period_id = int(row.get("period_id"))
        except (TypeError, ValueError):
            continue
        archive = periods.read_archive(root, period_id)
        if archive is None:
            continue
        held = shares_by_episode([e for e in archive.get("ledger") or [] if isinstance(e, dict)])
        book = paper.build_paper_book(archive, held, episodes, fx=fx.gbp_per_unit_as_of, mark=mark)
        if paper.changed(archive.get("paper"), book):
            archive["paper"] = paper.stamp(book, _aware(now))
            if apply:
                periods.write_json(periods.archive_path(root, period_id), archive)
                written += 1
        row["paper"] = dict((archive.get("paper") or book)["summary"])
    ledger["prior_periods"] = rows
    return written


def _book_price(episode: Mapping[str, Any] | None, leg: str) -> float | None:
    if not episode:
        return None
    status = str(episode.get("status") or "")
    if leg in {"entry", ENTRY_CATCHUP_LEG}:
        if status not in {"open", "closed"}:
            return None
        value = episode.get("return_entry_fill")
        if value is None:
            value = episode.get("entry_fill_first_seen")
        return _positive(value)
    if leg in {"exit", CATCHUP_LEG} and status == "closed":
        return _positive(episode.get("exit_fill"))
    return None


def _episodes_by_id(observe: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    rows = observe.get("episodes") if isinstance(observe.get("episodes"), list) else []
    found: dict[str, dict[str, Any]] = {}
    for row in rows:
        if isinstance(row, dict) and row.get("episode_id"):
            found[str(row["episode_id"])] = row
    return found


def normalize_history_item(item: Mapping[str, Any]) -> dict[str, Any] | None:
    """One historical order/fill row from ``GET /api/v0/equity/history/orders``."""
    if not isinstance(item, dict):
        return None
    order = item.get("order") if isinstance(item.get("order"), dict) else {}
    fill = item.get("fill") if isinstance(item.get("fill"), dict) else {}
    if not order and not fill:
        return None
    instrument = order.get("instrument") if isinstance(order.get("instrument"), dict) else {}
    wallet = fill.get("walletImpact") if isinstance(fill.get("walletImpact"), dict) else {}
    taxes = wallet.get("taxes") if isinstance(wallet.get("taxes"), list) else []
    ticker = order.get("ticker") or instrument.get("ticker")
    return {
        "order_id": order.get("id"),
        "fill_id": fill.get("id"),
        "ticker": ticker,
        "side": order.get("side"),
        "status": order.get("status"),
        "quantity": fill.get("quantity"),
        "price": fill.get("price"),
        "filled_at": fill.get("filledAt"),
        "fill_type": fill.get("type") or "TRADE",
        "wallet_net": wallet.get("netValue"),
        "wallet_currency": wallet.get("currency"),
        "fx_rate": wallet.get("fxRate"),
        "taxes": [row for row in taxes if isinstance(row, dict)],
        "currency": order.get("currency") or instrument.get("currency"),
    }


def normalize_dividend(item: Mapping[str, Any]) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    instrument = item.get("instrument") if isinstance(item.get("instrument"), dict) else {}
    return {
        "reference": item.get("reference"),
        "ticker": item.get("ticker") or instrument.get("ticker"),
        "amount": item.get("amount"),
        "currency": item.get("currency"),
        "paid_on": item.get("paidOn"),
        "gross_amount_per_share": item.get("grossAmountPerShare"),
        "instrument_currency": item.get("tickerCurrency") or instrument.get("currency"),
        "quantity": item.get("quantity"),
        "dividend_type": item.get("type"),
    }


def normalize_transaction(item: Mapping[str, Any]) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    return {
        "reference": item.get("reference"),
        "amount": item.get("amount"),
        "currency": item.get("currency"),
        "date_time": item.get("dateTime"),
        "transaction_type": item.get("type"),
    }


def normalize_position(item: Mapping[str, Any]) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    instrument = item.get("instrument") if isinstance(item.get("instrument"), dict) else {}
    ticker = item.get("ticker") or instrument.get("ticker")
    if not ticker or item.get("quantity") is None:
        return None
    try:
        quantity = float(item["quantity"])
    except (TypeError, ValueError):
        return None
    return {"ticker": str(ticker), "quantity": quantity}


def _as_list(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    if isinstance(payload, dict) and isinstance(payload.get("items"), list):
        return [row for row in payload["items"] if isinstance(row, dict)]
    return []


def ingest_statement(
    events: list[dict[str, Any]],
    fills: list[dict[str, Any]],
    statement: Mapping[str, Any],
    orders: Mapping[str, Mapping[str, Any]],
    episodes: Mapping[str, Mapping[str, Any]],
) -> list[str]:
    """Append new raw-price events. Returns gap notes. Does not invent missing ids."""
    known = {str(event.get("event_id") or "") for event in events}
    gaps: list[str] = []
    by_broker = {
        str(earlier): row
        for row in orders.values()
        for earlier in row.get("prior_broker_order_ids") or []
    }
    by_broker.update(
        {
            str(row.get("broker_order_id")): row
            for row in orders.values()
            if row.get("broker_order_id") is not None
        }
    )
    for raw in statement.get("history_orders") or []:
        if not isinstance(raw, dict):
            continue
        item = raw if "fill_type" in raw and "order_id" in raw else normalize_history_item(raw)
        if not item:
            continue
        fill_id = item.get("fill_id")
        if fill_id is None:
            status = str(item.get("status") or "").upper()
            unfilled = all(item.get(key) is None for key in ("quantity", "price", "filled_at"))
            if unfilled and "FILLED" not in status:
                continue
            gaps.append("history fill without fill.id")
            continue
        fill_type = str(item.get("fill_type") or "TRADE")
        order = by_broker.get(str(item.get("order_id")))
        ticker = str(item.get("ticker") or (order or {}).get("t212_ticker") or "")
        if fill_type == "TRADE":
            event_id = f"fill:{fill_id}"
            if event_id in known:
                continue
            raw_quantity = item.get("quantity")
            signed = float(raw_quantity) if _number(raw_quantity) else None
            side = str(item.get("side") or (order or {}).get("side") or "").upper()
            if side not in {"BUY", "SELL"} and signed:
                side = "BUY" if signed > 0 else "SELL"
            # Trading 212 history reports sell fills with a negative quantity.
            quantity = _positive(abs(signed)) if signed is not None else None
            price = _positive(item.get("price"))
            if quantity is None or price is None or side not in {"BUY", "SELL"}:
                gaps.append(f"fill {fill_id} missing price, quantity, or side")
                continue
            episode_id = str((order or {}).get("episode_id") or "")
            leg = str((order or {}).get("leg") or "entry")
            slippage = compute_slippage(
                side=side,
                raw_price=price,
                book_price=_book_price(episodes.get(episode_id), leg),
                half_spread=(order or {}).get("half_spread"),
            )
            timing = "catchup" if leg in CATCHUP_LEGS else "on_time"
            converted = bool((order or {}).get("fx_conversion")) or fx_conversion(
                str(item.get("wallet_currency") or ""), str(item.get("currency") or "")
            )
            fee = fx_fee(item.get("taxes"))
            cash = (
                _positive(abs(float(item["wallet_net"])))
                if _number(item.get("wallet_net"))
                else None
            )
            event = {
                "event_id": event_id,
                "type": "fill",
                "episode_id": episode_id or None,
                "client_order_ref": (order or {}).get("client_order_ref"),
                "broker_order_id": item.get("order_id"),
                "fill_id": fill_id,
                "t212_ticker": ticker or None,
                "side": side,
                "quantity": quantity,
                "price": price,
                "currency": item.get("currency"),
                "filled_at": item.get("filled_at"),
                "cash": item.get("wallet_net"),
                "cash_currency": item.get("wallet_currency"),
                "taxes": item.get("taxes") or [],
                "fx_conversion": converted,
                "fx_rate": item.get("fx_rate") if converted else None,
                "fx_fee": fee if converted else None,
                "fx_fee_pct": (fee / cash) if converted and fee is not None and cash else None,
                "slippage": slippage,
                "leg": leg,
                "timing": timing,
                "sessions_late": (order or {}).get("sessions_late") if timing == "catchup" else 0,
                "influences_live": False,
            }
            events.append(event)
            fills.append(event)
            known.add(event_id)
            continue
        event_id = f"corporate:{fill_id}"
        if event_id in known:
            continue
        try:
            quantity = float(item["quantity"]) if item.get("quantity") is not None else None
        except (TypeError, ValueError):
            quantity = None
        if quantity is None:
            gaps.append(f"corporate action {fill_id} missing quantity")
            continue
        kind = "split" if fill_type == "STOCK_SPLIT" else "corporate_action"
        events.append(
            {
                "event_id": event_id,
                "type": kind,
                "fill_type": fill_type,
                "broker_order_id": item.get("order_id"),
                "fill_id": fill_id,
                "t212_ticker": ticker or None,
                "quantity": quantity,
                "price": item.get("price"),
                "event_time": item.get("filled_at"),
                "cash": item.get("wallet_net"),
                "cash_currency": item.get("wallet_currency"),
                "influences_live": False,
            }
        )
        known.add(event_id)
    for raw in statement.get("dividends") or []:
        if not isinstance(raw, dict):
            continue
        item = raw if "paid_on" in raw else normalize_dividend(raw)
        if not item:
            continue
        reference = item.get("reference")
        paid_on = item.get("paid_on")
        if not reference or not paid_on or item.get("amount") is None:
            gaps.append("dividend missing reference, pay date, or amount")
            continue
        event_id = f"dividend:{reference}"
        if event_id in known:
            continue
        events.append(
            {
                "event_id": event_id,
                "type": "dividend",
                "reference": reference,
                "t212_ticker": item.get("ticker"),
                "pay_date": str(paid_on)[:10],
                "paid_on": paid_on,
                "cash": item.get("amount"),
                "currency": item.get("currency"),
                "gross_amount_per_share": item.get("gross_amount_per_share"),
                "instrument_currency": item.get("instrument_currency"),
                "quantity": item.get("quantity"),
                "dividend_type": item.get("dividend_type"),
                "influences_live": False,
            }
        )
        known.add(event_id)
    for raw in statement.get("transactions") or []:
        if not isinstance(raw, dict):
            continue
        item = raw if "transaction_type" in raw else normalize_transaction(raw)
        if not item:
            continue
        reference = item.get("reference")
        if not reference or item.get("amount") is None:
            gaps.append("transaction missing reference or amount")
            continue
        event_id = f"transaction:{reference}"
        if event_id in known:
            continue
        events.append(
            {
                "event_id": event_id,
                "type": "transaction",
                "reference": reference,
                "transaction_type": item.get("transaction_type"),
                "cash": item.get("amount"),
                "currency": item.get("currency"),
                "date_time": item.get("date_time"),
                "influences_live": False,
            }
        )
        known.add(event_id)
    return gaps


def note_delistings(
    events: list[dict[str, Any]],
    positions: list[dict[str, Any]],
    now: datetime | None = None,
) -> None:
    """Record a delisting when shares we ledger are absent from the account.

    Does not zero the quantity and does not invent a cash value.
    """
    held = ledger_quantities(events)
    actual = {str(row.get("ticker") or ""): row for row in positions}
    known = {str(event.get("event_id") or "") for event in events}
    for ticker, quantity in held.items():
        if quantity <= QTY_TOLERANCE:
            continue
        if ticker in actual:
            continue
        event_id = f"delisting:{ticker}"
        if event_id in known:
            continue
        events.append(
            {
                "event_id": event_id,
                "type": "delisting",
                "t212_ticker": ticker,
                "ledger_quantity": quantity,
                "reason": "delisted",
                "cash": None,
                "noted_at": _aware(now).isoformat() if now is not None else None,
                "influences_live": False,
            }
        )


def _cash_totals(
    rows: list[Mapping[str, Any]], amount_key: str, currency_key: str
) -> dict[str, float]:
    totals: dict[str, float] = {}
    for row in rows:
        amount = row.get(amount_key)
        currency = str(row.get(currency_key) or "")
        if amount is None or not currency:
            continue
        try:
            number = float(amount)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(number):
            continue
        totals[currency] = totals.get(currency, 0.0) + number
    return totals


def reconcile(events: list[dict[str, Any]], statement: Mapping[str, Any] | None) -> dict[str, Any]:
    """Compare the ledger to a normalized demo statement."""
    if statement is None:
        return {"status": "skipped", "reason": "not_configured", "diffs": []}
    diffs: list[dict[str, Any]] = []
    gaps: list[str] = list(statement.get("gaps") or [])
    positions = statement.get("positions")
    if isinstance(positions, list):
        expected = ledger_quantities(events)
        actual: dict[str, float] = {}
        for row in positions:
            if (
                not isinstance(row, dict)
                or row.get("ticker") is None
                or row.get("quantity") is None
            ):
                gaps.append("position row incomplete")
                continue
            try:
                actual[str(row["ticker"])] = float(row["quantity"])
            except (TypeError, ValueError):
                gaps.append("position quantity not numeric")
                continue
        for ticker in sorted(set(expected) | set(actual)):
            lhs = expected.get(ticker, 0.0)
            rhs = actual.get(ticker, 0.0)
            if abs(lhs - rhs) > QTY_TOLERANCE:
                diffs.append(
                    {
                        "kind": "position",
                        "ticker": ticker,
                        "ledger_quantity": lhs,
                        "account_quantity": rhs,
                    }
                )
    else:
        gaps.append("positions missing")
    ledger_fills = {
        str(event.get("fill_id")): event
        for event in events
        if event.get("type") == "fill" and event.get("fill_id") is not None
    }
    for raw in statement.get("history_orders") or []:
        if not isinstance(raw, dict):
            continue
        item = raw if "fill_type" in raw else normalize_history_item(raw)
        if not item or str(item.get("fill_type") or "TRADE") != "TRADE":
            continue
        fill_id = item.get("fill_id")
        if fill_id is None:
            continue
        event = ledger_fills.get(str(fill_id))
        if event is None:
            diffs.append({"kind": "fill", "fill_id": fill_id, "detail": "missing_from_ledger"})
            continue
        price = _positive(item.get("price"))
        if price is not None and abs(price - float(event.get("price") or 0)) > CASH_TOLERANCE:
            diffs.append(
                {
                    "kind": "fill",
                    "fill_id": fill_id,
                    "field": "price",
                    "ledger": event.get("price"),
                    "account": price,
                }
            )
    ledger_refs = {
        str(event.get("reference")): event
        for event in events
        if event.get("type") in {"dividend", "transaction"} and event.get("reference")
    }
    for raw in statement.get("dividends") or []:
        if not isinstance(raw, dict):
            continue
        item = raw if "paid_on" in raw else normalize_dividend(raw)
        if not item or not item.get("reference"):
            continue
        event = ledger_refs.get(str(item["reference"]))
        if event is None or event.get("type") != "dividend":
            diffs.append(
                {
                    "kind": "dividend",
                    "reference": item["reference"],
                    "detail": "missing_from_ledger",
                }
            )
            continue
        try:
            if abs(float(item["amount"]) - float(event.get("cash"))) > CASH_TOLERANCE:
                diffs.append(
                    {
                        "kind": "dividend",
                        "reference": item["reference"],
                        "ledger": event.get("cash"),
                        "account": item.get("amount"),
                    }
                )
        except (TypeError, ValueError):
            gaps.append(f"dividend {item['reference']} amount not numeric")
    for raw in statement.get("transactions") or []:
        if not isinstance(raw, dict):
            continue
        item = raw if "transaction_type" in raw else normalize_transaction(raw)
        if not item or not item.get("reference"):
            continue
        event = ledger_refs.get(str(item["reference"]))
        if event is None or event.get("type") != "transaction":
            diffs.append(
                {
                    "kind": "transaction",
                    "reference": item["reference"],
                    "detail": "missing_from_ledger",
                }
            )
    corporate = {
        str(event.get("fill_id")): event
        for event in events
        if event.get("type") in {"split", "corporate_action"} and event.get("fill_id") is not None
    }
    for raw in statement.get("history_orders") or []:
        if not isinstance(raw, dict):
            continue
        item = raw if "fill_type" in raw else normalize_history_item(raw)
        if not item or str(item.get("fill_type") or "TRADE") == "TRADE":
            continue
        fill_id = item.get("fill_id")
        if fill_id is None:
            continue
        if str(fill_id) not in corporate:
            diffs.append(
                {
                    "kind": "corporate_action",
                    "fill_id": fill_id,
                    "detail": "missing_from_ledger",
                }
            )
    if diffs:
        status = "mismatch"
    elif gaps or statement.get("incomplete"):
        status = "insufficient_data"
    else:
        status = "match"
    return {"status": status, "diffs": diffs, "gaps": gaps}


def _median_pct(pcts: list[float]) -> float | None:
    if not pcts:
        return None
    ordered = sorted(pcts)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2.0


def slippage_summary(fills: list[dict[str, Any]]) -> dict[str, Any]:
    """All measured fills, plus on-time entries, on-time exits and catch-ups separately."""
    measured = [
        row
        for row in fills
        if isinstance(row, dict) and (row.get("slippage") or {}).get("status") == "measured"
    ]

    def _bucket(kind: str) -> list[dict[str, Any]]:
        if kind == "catchup":
            return [
                row
                for row in measured
                if str(row.get("leg") or "") in CATCHUP_LEGS or row.get("timing") == "catchup"
            ]
        return [row for row in measured if str(row.get("leg") or "") == "exit"]

    def _pcts(rows: list[dict[str, Any]]) -> list[float]:
        return [float(row["slippage"]["slippage_pct"]) for row in rows]

    on_time = _bucket("on_time")
    catchup = _bucket("catchup")
    entries = [row for row in measured if str(row.get("leg") or "") == "entry"]
    fx_pcts = [
        float(row["fx_fee_pct"])
        for row in fills
        if isinstance(row, dict) and row.get("fx_conversion") and _number(row.get("fx_fee_pct"))
    ]
    return {
        "measured_count": len(measured),
        "fx_fee_count": len(fx_pcts),
        "fx_fee_median_pct": _median_pct(fx_pcts),
        "median_pct": _median_pct(_pcts(measured)),
        "on_time_count": len(on_time),
        "on_time_median_pct": _median_pct(_pcts(on_time)),
        "catchup_count": len(catchup),
        "catchup_median_pct": _median_pct(_pcts(catchup)),
        "entry_on_time_count": len(entries),
        "entry_on_time_median_pct": _median_pct(_pcts(entries)),
    }


_UNSENT_STATUSES = frozenset(
    {"submitting", "submit_unknown", "auth_blocked", "rate_limited", "not_placed"}
)


def execution_summary(
    orders: list[dict[str, Any]],
    events: list[dict[str, Any]],
    episodes: Mapping[str, Mapping[str, Any]],
    now: datetime,
) -> dict[str, Any]:
    """On-time entry fill rate, and how far the book's fill was from the signal close on misses.

    An entry is due once its fill session has closed. A miss is an entry that was
    accepted but has no buy fill. ``missed_book_move_median_pct`` is the book's
    entry close over the signal close, minus one: positive means the price ran up.
    """
    bought: dict[str, float] = {}
    for event in events:
        if not isinstance(event, dict) or event.get("type") != "fill":
            continue
        if str(event.get("side") or "").upper() != "BUY":
            continue
        ref = str(event.get("client_order_ref") or "")
        shares = _positive(event.get("quantity"))
        if ref and shares is not None:
            bought[ref] = bought.get(ref, 0.0) + shares
    due = filled = missed = rejected = 0
    moves: list[float] = []
    catchups: Counter[str] = Counter()
    for record in orders:
        if not isinstance(record, dict):
            continue
        leg = str(record.get("leg") or "")
        status = str(record.get("status") or "")
        if leg in CATCHUP_LEGS and status not in _UNSENT_STATUSES | {"rejected"}:
            catchups[leg] += 1
            continue
        if leg != "entry" or status in _UNSENT_STATUSES:
            continue
        if (
            window_open(str(record.get("market") or ""), record.get("fill_session"), now)
            is not False
        ):
            continue
        due += 1
        if bought.get(str(record.get("client_order_ref") or ""), 0.0) > QTY_TOLERANCE:
            filled += 1
            continue
        if status == "rejected":
            rejected += 1
            continue
        missed += 1
        signal = _positive(record.get("signal_close"))
        if signal is None and record.get("limit_band") is None:
            signal = _positive(record.get("limit_price"))
        book = _book_price(episodes.get(str(record.get("episode_id") or "")), "entry")
        if signal is not None and book is not None:
            moves.append(book / signal - 1.0)
    return {
        "entries_due": due,
        "entries_filled": filled,
        "entries_missed": missed,
        "entries_rejected": rejected,
        "entry_fill_rate": (filled / due) if due else None,
        "missed_book_move_median_pct": _median_pct(moves),
        "missed_book_move_count": len(moves),
        "entry_catchups_sent": catchups.get(ENTRY_CATCHUP_LEG, 0),
        "exit_catchups_sent": catchups.get(CATCHUP_LEG, 0),
    }


def summarize(payload: Mapping[str, Any]) -> dict[str, Any]:
    plans = [row for row in (payload.get("plans") or []) if isinstance(row, dict)]
    counts = Counter(str(row.get("action") or "") for row in plans)
    slip = slippage_summary(list(payload.get("fills") or []))
    names = [
        {
            "ticker": row.get("ticker"),
            "column": row.get("column"),
            "leg": row.get("leg"),
            "action": row.get("action"),
            "reason": row.get("reason"),
            "side": row.get("side"),
            "quantity": row.get("quantity"),
            "limit_price": row.get("limit_price"),
            "limit_currency": row.get("limit_currency"),
            "fill_session": row.get("fill_session"),
            "t212_ticker": row.get("t212_ticker"),
        }
        for row in plans
    ]
    return {
        "influences_live": False,
        "demo_credentials_present": bool(payload.get("demo_credentials_present")),
        "placement": payload.get("placement"),
        "observe_data_commit": payload.get("observe_data_commit"),
        "planned_at": payload.get("planned_at"),
        "order_cap": payload.get("order_cap"),
        "orders_sent": int(payload.get("orders_sent") or 0),
        "would_place": counts.get("would_place", 0),
        "placed": counts.get("placed", 0),
        "not_mirrored": counts.get("not_mirrored", 0),
        "capped": counts.get("capped", 0),
        "insufficient_data": counts.get("insufficient_data", 0),
        "rejected": counts.get("rejected", 0),
        "partial": counts.get("partial", 0),
        "cancelled": counts.get("cancelled", 0),
        "already_working": counts.get("already_working", 0),
        "submit_unknown": counts.get("submit_unknown", 0),
        "actions": dict(counts),
        "reconciliation": (payload.get("reconciliation") or {}).get("status"),
        "slippage_measured": slip["measured_count"],
        "slippage_median_pct": slip["median_pct"],
        "fx_fee_count": slip["fx_fee_count"],
        "fx_fee_median_pct": slip["fx_fee_median_pct"],
        "waiting": counts.get("waiting", 0),
        "execution": payload.get("execution"),
        "period": _period_brief(payload),
        "prior_periods": _prior_brief(payload),
        "reset_signature": payload.get("reset_signature"),
        "names": names,
        "errors": list(payload.get("errors") or []),
    }


def _period_brief(payload: Mapping[str, Any]) -> dict[str, Any]:
    period = payload.get("period") if isinstance(payload.get("period"), dict) else {}
    return {
        "period_id": periods.ledger_period_id(payload),
        "started_at": period.get("started_at"),
        "start_reason": period.get("start_reason"),
        "ended_at": period.get("ended_at"),
        "end_reason": period.get("end_reason"),
        "opening_cash": period.get("opening_cash"),
        "stake": period.get("stake"),
    }


def _prior_brief(payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for row in payload.get("prior_periods") or []:
        if not isinstance(row, dict):
            continue
        slip = row.get("slippage") if isinstance(row.get("slippage"), dict) else {}
        execution = row.get("execution") if isinstance(row.get("execution"), dict) else {}
        recon = row.get("reconciliation") if isinstance(row.get("reconciliation"), dict) else {}
        rows.append(
            {
                "period_id": row.get("period_id"),
                "started_at": row.get("started_at"),
                "ended_at": row.get("ended_at"),
                "end_reason": row.get("end_reason"),
                "archive": row.get("archive"),
                "fills": row.get("fills"),
                "orders": row.get("orders"),
                "measured_count": slip.get("measured_count"),
                "median_pct": slip.get("median_pct"),
                "entry_on_time_median_pct": slip.get("entry_on_time_median_pct"),
                "on_time_median_pct": slip.get("on_time_median_pct"),
                "entry_fill_rate": execution.get("entry_fill_rate"),
                "reconciliation": recon.get("status"),
                "reconciliation_as_of": recon.get("as_of"),
                "paper": row.get("paper") if isinstance(row.get("paper"), dict) else None,
            }
        )
    return rows


def findings_from_ledger(ledger: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """Ops-monitor rows. Does not place orders. Every row is ``auto_fixable`` false."""
    if not isinstance(ledger, dict):
        return [
            {
                "severity": "info",
                "category": "research",
                "title": TITLE_NOT_CONFIGURED,
                "summary": (
                    "No demo-mirror ledger yet, so no practice-account order is sent. "
                    "Add TRADING212_DEMO_API_KEY and TRADING212_DEMO_API_SECRET "
                    "on a Trading 212 practice account. "
                    "See docs/ops/strategy-book-demo-mirror.md."
                ),
                "auto_fixable": False,
            }
        ]
    rows: list[dict[str, Any]] = []
    summary = ledger.get("summary") if isinstance(ledger.get("summary"), dict) else {}
    if not ledger.get("demo_credentials_present"):
        waiting = int(summary.get("would_place") or 0)
        rows.append(
            {
                "severity": "info",
                "category": "research",
                "title": TITLE_NOT_CONFIGURED,
                "summary": (
                    "Demo API secrets are absent, so no practice-account order is sent. "
                    f"Latest plan has {waiting} would_place row(s). "
                    "Add TRADING212_DEMO_API_KEY and TRADING212_DEMO_API_SECRET "
                    "(practice account only). See docs/ops/strategy-book-demo-mirror.md."
                ),
                "auto_fixable": False,
            }
        )
    sent = int(summary.get("orders_sent") or ledger.get("orders_sent") or 0)
    if sent > 0:
        rows.append(
            {
                "severity": "info",
                "category": "research",
                "title": TITLE_ORDERS_PLACED,
                "summary": (
                    f"{sent} order(s) sent to the Trading 212 demo host this run. "
                    "The book is unchanged. See docs/ops/strategy-book-demo-mirror.md."
                ),
                "auto_fixable": False,
            }
        )
    rows.extend(_period_findings(ledger))
    reconciliation = (
        ledger.get("reconciliation") if isinstance(ledger.get("reconciliation"), dict) else {}
    )
    if reconciliation.get("status") == "mismatch":
        diffs = reconciliation.get("diffs") if isinstance(reconciliation.get("diffs"), list) else []
        rows.append(
            {
                "severity": "warn",
                "category": "research",
                "title": TITLE_MISMATCH,
                "summary": (
                    f"{len(diffs)} difference(s) between the raw-price ledger and the demo statement. "
                    "No cash value is invented. See docs/ops/strategy-book-demo-mirror.md."
                ),
                "auto_fixable": False,
            }
        )
    slip = slippage_summary(list(ledger.get("fills") or []))
    if slip["measured_count"]:

        def _pct_text(value: Any) -> str:
            return "n/a" if value is None else f"{float(value):.4%}"

        rows.append(
            {
                "severity": "info",
                "category": "research",
                "title": TITLE_SLIPPAGE,
                "summary": (
                    f"{slip['measured_count']} measured fill(s). "
                    f"On-time entries: {slip.get('entry_on_time_count', 0)}, "
                    f"median {_pct_text(slip.get('entry_on_time_median_pct'))}. "
                    f"On-time exits: {slip['on_time_count']}, "
                    f"median {_pct_text(slip['on_time_median_pct'])}. "
                    f"Catch-ups: {slip['catchup_count']}, "
                    f"median {_pct_text(slip['catchup_median_pct'])}. "
                    "Catch-up slippage is versus the book's fill close, "
                    "kept apart from on-time orders. "
                    f"{_execution_text(ledger.get('execution'))}"
                    f"FX-converted fills with a conversion fee: {slip['fx_fee_count']}, "
                    f"median fee {_pct_text(slip['fx_fee_median_pct'])} of cash, "
                    "not counted as price slippage. "
                    "The assumed half-spread is not replaced. "
                    "See docs/ops/strategy-book-demo-mirror.md."
                ),
                "auto_fixable": False,
            }
        )
    order_rows = ledger.get("orders") if isinstance(ledger.get("orders"), list) else []
    stuck = [
        row
        for row in order_rows
        if isinstance(row, dict)
        and str(row.get("leg") or "") in CATCHUP_LEGS
        and str(row.get("status") or "") in {"rejected", "submit_unknown"}
        and int(row.get("attempt_count") or 0) >= CATCHUP_ATTEMPT_LIMIT
    ]
    fx_rejected = [
        row
        for row in order_rows
        if isinstance(row, dict)
        and row.get("fx_conversion")
        and str(row.get("status") or "") == "rejected"
    ]
    if fx_rejected:
        names = ", ".join(str(row.get("ticker") or "") for row in fx_rejected)
        detail = str(fx_rejected[-1].get("detail") or "")[:160]
        rows.append(
            {
                "severity": "warn",
                "category": "research",
                "title": TITLE_FX_REJECTED,
                "summary": (
                    f"The demo account rejected {len(fx_rejected)} order(s) that convert from "
                    f"the account currency ({names}). Last detail: {detail or 'none'}. "
                    "A rejected reference is not resent. "
                    "See docs/ops/strategy-book-demo-mirror.md."
                ),
                "auto_fixable": False,
            }
        )
    if stuck:
        names = ", ".join(str(row.get("ticker") or row.get("episode_id") or "") for row in stuck)
        rows.append(
            {
                "severity": "warn",
                "category": "research",
                "title": TITLE_STUCK,
                "summary": (
                    f"The demo account still differs from the book after {CATCHUP_ATTEMPT_LIMIT} "
                    f"market-order catch-up attempts ({names}). The catch-up is not retried. "
                    "See docs/ops/strategy-book-demo-mirror.md."
                ),
                "auto_fixable": False,
            }
        )
    plan_rows: list[Any] = ledger["plans"] if isinstance(ledger.get("plans"), list) else []
    generated_day = _parse_day(ledger.get("generated_at"))
    generated = (
        datetime.combine(generated_day, datetime.min.time(), tzinfo=UTC) if generated_day else None
    )
    late_waiting = [
        row
        for row in plan_rows
        if isinstance(row, dict)
        and str(row.get("leg") or "") in CATCHUP_LEGS
        and row.get("action") == "waiting"
        and generated is not None
        and (sessions_late(row.get("waiting_since"), generated) or 0) >= 2
    ]
    if late_waiting:
        names = ", ".join(str(row.get("ticker") or "") for row in late_waiting)
        rows.append(
            {
                "severity": "warn",
                "category": "research",
                "title": TITLE_CATCHUP_WAITING,
                "summary": (
                    f"{len(late_waiting)} catch-up order(s) have waited through a full "
                    f"weekday of near-close slots without a send ({names}). The near-close "
                    "workflow (strategy-book-demo-near-close.yml) may not be firing. "
                    "See docs/ops/strategy-book-demo-mirror.md."
                ),
                "auto_fixable": False,
            }
        )
    rows.extend(_precision_findings(order_rows, plan_rows, ledger))
    rows.extend(_cash_findings(order_rows, ledger))
    rows.extend(_missed_entry_findings(order_rows, plan_rows))
    return rows


def _pct_or_na(value: Any) -> str:
    return "n/a" if value is None else f"{float(value):.2%}"


def _gbp_or_na(value: Any) -> str:
    return "n/a" if value is None else f"GBP {float(value):+.2f}"


def _period_findings(ledger: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Reset warning, and an info row naming the current period and the last closed one."""
    rows: list[dict[str, Any]] = []
    signature = ledger.get("reset_signature")
    if isinstance(signature, dict):
        before = signature.get("cash_before")
        after = signature.get("cash_now")
        currency = signature.get("cash_currency") or ""
        cash_text = (
            f"Cash moved from {before} to {after} {currency}."
            if before is not None
            else f"Cash now {after} {currency}; no earlier reading."
        )
        rows.append(
            {
                "severity": "warn",
                "category": "research",
                "title": TITLE_RESET_SUSPECTED,
                "summary": (
                    f"All {signature.get('expected_positions')} position(s) the demo ledger "
                    f"expects are missing from the practice account. {cash_text} "
                    "No order was sent. If the practice account was reset, start a new demo "
                    "period: ftse-strategy-book-demo --start-period --reset-at <UTC time> "
                    "--reason account_reset --apply, then commit "
                    f"docs/data/{periods.REGISTRY_NAME} and docs/data/{periods.ARCHIVE_DIR}/ "
                    f"(human task adhoc-t212-demo-new-period). See {RESET_RUNBOOK}."
                ),
                "auto_fixable": False,
            }
        )
    period = ledger.get("period") if isinstance(ledger.get("period"), dict) else None
    prior = _prior_brief(ledger)
    if period is None and not prior:
        return rows
    opening = (period or {}).get("opening_cash") or {}
    opening_text = (
        f"opening cash {opening.get('cash')} {opening.get('currency') or ''}".strip()
        if opening
        else "opening cash not read yet"
    )
    if opening and not opening.get("exact") and opening.get("estimated_cash") is not None:
        opening_text = (
            f"opening cash about {opening['estimated_cash']} {opening.get('currency') or ''} "
            f"(first read {opening.get('cash')} after {opening.get('fills_before_observation')} fill(s))"
        )
    text = (
        f"Period {periods.ledger_period_id(ledger)} since {(period or {}).get('started_at')} "
        f"({(period or {}).get('start_reason') or 'start'}), {opening_text}. "
    )
    if prior:
        last = prior[-1]
        text += (
            f"Period {last['period_id']} ({last.get('started_at') or '?'} to "
            f"{last.get('ended_at')}, {last.get('end_reason')}): {last.get('fills') or 0} fill(s), "
            f"median slippage {_pct_or_na(last.get('median_pct'))}, on-time entry fill rate "
            f"{_pct_or_na(last.get('entry_fill_rate'))}, last reconciliation "
            f"{last.get('reconciliation')} at {last.get('reconciliation_as_of')}. "
            f"Archive {last.get('archive')}. "
        )
        tracked = last.get("paper") or {}
        if tracked:
            text += (
                f"Paper tracking of the {tracked.get('positions_at_end')} position(s) held at the "
                f"reset: {tracked.get('paper_closed')} closed at the book's exit price, "
                f"{tracked.get('still_open')} open ({tracked.get('open_marked')} marked); "
                f"period P&L {_gbp_or_na(tracked.get('pnl_gbp'))} "
                f"({'complete' if tracked.get('pnl_complete') else 'includes marks'}). "
            )
    stake = (period or {}).get("stake") or {}
    if stake.get("basis") == periods.STAKE_GBP_EQUIVALENT:
        text += f"Entries stake GBP {stake.get('stake_gbp')} at the signal-day FX rate. "
    rows.append(
        {
            "severity": "info",
            "category": "research",
            "title": TITLE_PERIOD,
            "summary": text + "Stats above are per period and do not mix. "
            "See docs/ops/strategy-book-demo-mirror.md.",
            "auto_fixable": False,
        }
    )
    return rows


def _recent(row: Mapping[str, Any], ledger: Mapping[str, Any]) -> bool:
    sent = _instant(row.get("submitted_at"))
    generated = _instant(ledger.get("generated_at"))
    if sent is None or generated is None:
        return False
    return generated - sent <= timedelta(days=RECENT_REJECTION_DAYS)


def _names(rows: list[Mapping[str, Any]]) -> str:
    return ", ".join(
        sorted({str(row.get("ticker") or row.get("t212_ticker") or "") for row in rows})
    )


def _precision_findings(
    order_rows: list[Any], plan_rows: list[Any], ledger: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """Warn when a buy sized by the precision rule was still refused for precision."""
    recurred = [
        row
        for row in order_rows
        if isinstance(row, dict)
        and row.get("quantity_decimals") is not None
        and int(row.get("precision_rejections") or 0) > 0
        and _recent(row, ledger)
    ]
    below = [
        row
        for row in [*order_rows, *plan_rows]
        if isinstance(row, dict)
        and "quantity_below_precision" in {row.get("reason"), row.get("rejection_reason")}
    ]
    if not recurred and not below:
        return []
    parts = []
    if recurred:
        parts.append(
            f"{len(recurred)} order(s) sized to the expected decimals were still refused for "
            f"quantity precision in the last {RECENT_REJECTION_DAYS} days ({_names(recurred)}); "
            "the decimals the broker allowed are now stored per instrument."
        )
    if below:
        parts.append(
            f"{len(below)} order(s) were not sent because the allowed decimals floor the "
            f"quantity to zero ({_names(below)})."
        )
    return [
        {
            "severity": "warn",
            "category": "research",
            "title": TITLE_PRECISION,
            "summary": " ".join(parts) + " See docs/ops/strategy-book-demo-mirror.md.",
            "auto_fixable": False,
        }
    ]


def _cash_findings(order_rows: list[Any], ledger: Mapping[str, Any]) -> list[dict[str, Any]]:
    short = [
        row
        for row in order_rows
        if isinstance(row, dict)
        and str(row.get("status") or "") == "rejected"
        and (
            row.get("rejection_reason") == "insufficient_funds"
            or rejection_reason(row.get("detail")) == "insufficient_funds"
        )
        and _recent(row, ledger)
    ]
    if not short:
        return []
    cash = ledger.get("account_cash") if isinstance(ledger.get("account_cash"), dict) else {}
    available = cash.get("available_to_trade")
    cash_text = (
        f"Available to trade at the last read: {float(available):.2f} {cash.get('currency') or ''}. "
        if _number(available)
        else ""
    )
    return [
        {
            "severity": "warn",
            "category": "research",
            "title": TITLE_CASH_SHORT,
            "summary": (
                f"The practice account refused {len(short)} order(s) for insufficient funds "
                f"in the last {RECENT_REJECTION_DAYS} days ({_names(short)}). {cash_text}"
                "The demo account cannot hold what the book holds until it has more cash. "
                "Owner: top up the Trading 212 practice account "
                "(human task adhoc-t212-demo-cash-top-up). A top-up is a reset, so then "
                "start a new demo period (adhoc-t212-demo-new-period). "
                "See docs/ops/strategy-book-demo-mirror.md."
            ),
            "auto_fixable": False,
        }
    ]


def _missed_entry_findings(order_rows: list[Any], plan_rows: list[Any]) -> list[dict[str, Any]]:
    """Warn when the book filled an entry the mirror never had a plan for (new fill sessions only)."""
    missed: dict[str, Mapping[str, Any]] = {}
    for row in [*order_rows, *plan_rows]:
        if not isinstance(row, dict):
            continue
        reason = row.get("catchup_reason") or row.get("reason")
        if str(row.get("leg") or "") != ENTRY_CATCHUP_LEG or reason != "missed_entry_order":
            continue
        fill_day = _parse_day(row.get("fill_session"))
        if fill_day is None or fill_day < MISSED_ENTRY_CHECK_FROM:
            continue
        missed.setdefault(str(row.get("client_order_ref") or row.get("ticker")), row)
    if not missed:
        return []
    rows = list(missed.values())
    return [
        {
            "severity": "warn",
            "category": "research",
            "title": TITLE_MISSED_ENTRY,
            "summary": (
                f"{len(rows)} primary entr(y/ies) filled in the book with no entry order on the "
                f"fill session ({_names(rows)}). The near-close run had no pending_fill row to "
                "send, so the signal reached the observe store after its fill close or left it "
                "before. The catch-up buys it a session late. "
                "See docs/ops/strategy-book-demo-mirror.md#late-entries."
            ),
            "auto_fixable": False,
        }
    ]


def _execution_text(execution: Any) -> str:
    if not isinstance(execution, dict) or not execution.get("entries_due"):
        return ""
    rate = execution.get("entry_fill_rate")
    move = execution.get("missed_book_move_median_pct")
    text = (
        f"On-time entries filled: {execution.get('entries_filled', 0)} of "
        f"{execution['entries_due']}" + (f" ({float(rate):.0%})" if rate is not None else "") + "."
    )
    if move is not None:
        text += f" Misses: book fill {float(move):+.2%} from the signal close (median)."
    return text + " "


def _redact(text: str, secrets: tuple[str, ...]) -> str:
    out = text
    for secret in secrets:
        if secret:
            out = out.replace(secret, "[redacted]")
    return out[:300]


def _reset_wait(headers: Any) -> float | None:
    """Seconds until ``x-ratelimit-reset`` (a Unix timestamp), when the header is present."""
    if headers is None:
        return None
    try:
        reset = float(headers.get("x-ratelimit-reset"))
    except (TypeError, ValueError):
        return None
    return reset - time.time()


def _rate_limit_wait(wait: float | None) -> float:
    if wait is None or not math.isfinite(wait):
        return RATE_LIMIT_DEFAULT_WAIT_S
    return min(max(wait, 1.0), RATE_LIMIT_MAX_WAIT_S)


def precision_quantity(quantity: Any, detail: Any) -> float | None:
    """Quantity floored to the decimals a precision rejection allows, or None.

    Trading 212 answers ``/api-errors/quantity-precision-mismatch`` with
    ``invalid quantity precision N``. N is read as the allowed decimals; the
    retry happens only when flooring to N changes the quantity and leaves it positive.
    """
    text = str(detail or "")
    if QTY_PRECISION_ERROR not in text:
        return None
    match = _PRECISION_RE.search(text)
    number = _positive(quantity)
    if match is None or number is None:
        return None
    current = Decimal(str(number))
    floored = current.quantize(Decimal(1).scaleb(-int(match.group(1))), rounding=ROUND_DOWN)
    if floored <= 0 or floored == current:
        return None
    return float(floored)


def precision_detail_decimals(detail: Any) -> int | None:
    """N from ``invalid quantity precision N``, or None for any other rejection."""
    text = str(detail or "")
    if QTY_PRECISION_ERROR not in text:
        return None
    match = _PRECISION_RE.search(text)
    return int(match.group(1)) if match else None


def quantity_decimals(quantity: Any) -> int:
    """Decimal places in ``quantity`` as sent (``2.0`` has none)."""
    number = _positive(abs(float(quantity))) if _number(quantity) else None
    if number is None:
        return 0
    exponent = Decimal(str(number)).normalize().as_tuple().exponent
    return max(0, -int(exponent)) if isinstance(exponent, int) else 0


def floor_to_decimals(quantity: Any, decimals: int) -> float | None:
    """``quantity`` floored to ``decimals`` places, or None when that is zero."""
    number = _positive(quantity)
    if number is None or decimals < 0:
        return None
    floored = Decimal(str(number)).quantize(Decimal(1).scaleb(-decimals), rounding=ROUND_DOWN)
    if floored <= 0:
        return None
    return float(floored)


def predicted_quantity_decimals(price: Any, currency: Any) -> int | None:
    """Decimals Trading 212 is expected to accept at ``price``, or None without a price."""
    level = _positive(price)
    if level is None:
        return None
    major = Decimal(str(level))
    if _currency_code(currency) == "GBX":
        major /= Decimal("100")
    scaled = major * PRECISION_PRICE_MARGIN
    if scaled <= 0:
        return None
    digits = math.floor(scaled.log10())
    return max(0, min(QTY_MAX_DECIMALS, digits + 2))


def learned_precision(prior: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Per-instrument decimal cap from the stored map and every precision rejection on record."""
    book: dict[str, dict[str, Any]] = {}
    stored = prior.get("quantity_precision")
    if isinstance(stored, dict):
        for ticker, row in stored.items():
            if isinstance(row, dict) and isinstance(row.get("decimals"), int):
                book[str(ticker)] = dict(row)
    for order in prior.get("orders") or []:
        if not isinstance(order, dict):
            continue
        allowed = precision_detail_decimals(order.get("precision_detail"))
        if allowed is None:
            allowed = precision_detail_decimals(order.get("detail"))
        ticker = str(order.get("t212_ticker") or "")
        if allowed is None or not ticker:
            continue
        _learn_precision(
            book,
            ticker,
            allowed,
            detail=order.get("precision_detail") or order.get("detail"),
            price=order.get("sizing_close") or order.get("signal_close"),
            ref=order.get("client_order_ref"),
            at=order.get("submitted_at"),
        )
    return book


def _learn_precision(
    book: dict[str, dict[str, Any]],
    ticker: str,
    decimals: int,
    *,
    detail: Any,
    price: Any,
    ref: Any,
    at: Any,
) -> None:
    current = book.get(ticker)
    if current is not None and int(current.get("decimals", QTY_MAX_DECIMALS)) <= decimals:
        return
    book[ticker] = {
        "decimals": int(decimals),
        "price": price,
        "client_order_ref": ref,
        "learned_at": str(at) if at else None,
        "detail": str(detail or "")[:200] or None,
    }


def sizing_decimals(plan: Mapping[str, Any], book: Mapping[str, Mapping[str, Any]]) -> int | None:
    """Decimals a buy is floored to before it is sent: the price rule, capped by what was learned."""
    price = plan.get("sizing_close") or plan.get("chart_close") or plan.get("limit_price")
    predicted = predicted_quantity_decimals(
        price, plan.get("limit_currency") or plan.get("instrument_currency")
    )
    learned_row = book.get(str(plan.get("t212_ticker") or ""))
    learned = learned_row.get("decimals") if isinstance(learned_row, Mapping) else None
    choices = [value for value in (predicted, learned) if isinstance(value, int)]
    return min(choices) if choices else None


def rejection_reason(detail: Any) -> str | None:
    text = str(detail or "")
    if QTY_PRECISION_ERROR in text:
        return "quantity_precision"
    if INSUFFICIENT_FUNDS in text.lower():
        return "insufficient_funds"
    return None


class DemoTransport:
    """HTTP transport that can only talk to the demo host."""

    def __init__(
        self,
        *,
        base: str | None = None,
        env: Mapping[str, str] | None = None,
        opener: Any = None,
        min_interval_s: float = 2.0,
        timeout: float = 60.0,
        sleep: Any = None,
    ) -> None:
        self.base = demo_base_url(base)
        self._env = env
        self._opener = opener
        self.min_interval_s = float(min_interval_s)
        self.timeout = timeout
        self._sleep = sleep or time.sleep
        self._last_call: dict[tuple[str, str], float] = {}
        self._secrets: tuple[str, ...] = ()
        creds = demo_credentials(env)
        if creds:
            self._secrets = creds

    def _pace(self, method: str, path: str, *, mutate: bool) -> None:
        """Space calls per endpoint. ``min_interval_s <= 0`` turns pacing off (tests)."""
        if self.min_interval_s <= 0:
            return
        bare = path.split("?", 1)[0]
        key = (method, bare if (method, bare) in _ENDPOINT_GAP_S else method)
        gap = _ENDPOINT_GAP_S.get((method, bare), 1.0)
        if mutate:
            gap = max(gap, self.min_interval_s)
        gap += PACE_MARGIN_S
        last = self._last_call.get(key)
        if last is not None:
            elapsed = time.monotonic() - last
            if elapsed < gap:
                self._sleep(gap - elapsed)
        self._last_call[key] = time.monotonic()

    def _request(self, method: str, path: str, body: dict[str, Any] | None, *, mutate: bool) -> Any:
        self.base = demo_base_url(self.base)
        if not path.startswith("/api/"):
            raise DemoMirrorSafetyError(f"refusing path {path}")
        url = self.base + path
        if not url.startswith(f"https://{DEMO_HOST}/"):
            raise DemoMirrorSafetyError(f"refusing URL {url}")
        creds = demo_credentials(self._env)
        if creds is None:
            raise DemoMirrorSafetyError("demo credentials missing")
        self._secrets = creds
        data = None if body is None else json.dumps(body).encode("utf-8")
        token = base64.b64encode(f"{creds[0]}:{creds[1]}".encode()).decode("ascii")
        req = Request(
            url,
            data=data,
            headers={
                "Authorization": f"Basic {token}",
                "Accept": "application/json",
                "Content-Type": "application/json",
                "User-Agent": "value-investor-strategy-book-demo/1.0",
            },
            method=method,
        )
        status, raw, wait = 0, "", None
        for attempt in range(RATE_LIMIT_RETRIES + 1):
            self._pace(method, path, mutate=mutate)
            status, raw, wait = self._send(req)
            if status != 429 or attempt == RATE_LIMIT_RETRIES:
                break
            self._sleep(_rate_limit_wait(wait))
        return self._parse(status, raw, method)

    def _send(self, req: Request) -> tuple[int, str, float | None]:
        if self._opener is not None:
            result = self._opener(req)
            wait = result[2] if len(result) > 2 else None
            return int(result[0]), str(result[1]), wait
        opener = build_opener(
            _RefuseRedirect,
            HTTPSHandler(context=ssl.create_default_context()),
        )
        try:
            with opener.open(req, timeout=self.timeout) as resp:
                return int(resp.status), resp.read().decode("utf-8"), None
        except HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", errors="replace")
            except Exception:
                detail = str(exc)
            return int(exc.code), detail, _reset_wait(exc.headers)
        except URLError as exc:
            raise DemoTransportError(f"network error: {exc}") from exc

    def _parse(self, status: int, raw: str, method: str) -> Any:
        detail = _redact(raw, self._secrets)
        if status in {401, 403}:
            raise DemoAuthError(f"Trading 212 demo auth failed ({status}): {detail}")
        if status == 400 and method != "GET":
            raise DemoOrderRejected(status, detail)
        if status == 429:
            raise DemoRateLimited(f"HTTP 429: {detail}")
        if status == 408 or status >= 400:
            raise DemoTransportError(f"HTTP {status}: {detail}")
        if not raw.strip():
            return None
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            raise DemoTransportError(f"invalid JSON ({status})") from exc

    def place_limit(self, body: dict[str, Any]) -> dict[str, Any]:
        payload = self._request("POST", _LIMIT_PATH, body, mutate=True)
        if not isinstance(payload, dict):
            raise DemoTransportError("limit order response was not an object")
        return payload

    def place_market(self, body: dict[str, Any]) -> dict[str, Any]:
        """POST /api/v0/equity/orders/market. Quantity is signed. No timeValidity.

        The published body is ticker, quantity, and optional extendedHours.
        extendedHours is left unset so the order stays in the regular session.
        A closed market queues the order until the next open; a 400 is a rejection.
        """
        payload = self._request("POST", _MARKET_PATH, body, mutate=True)
        if not isinstance(payload, dict):
            raise DemoTransportError("market order response was not an object")
        return payload

    def pending_orders(self) -> list[dict[str, Any]]:
        return _as_list(self._request("GET", _ORDERS_PATH, None, mutate=False))

    def cancel(self, order_id: Any) -> Any:
        return self._request("DELETE", f"/api/v0/equity/orders/{order_id}", None, mutate=True)

    def positions(self) -> list[dict[str, Any]]:
        return _as_list(self._request("GET", _POSITIONS_PATH, None, mutate=False))

    def account_summary(self) -> dict[str, Any]:
        payload = self._request("GET", _ACCOUNT_SUMMARY, None, mutate=False)
        if not isinstance(payload, dict):
            raise DemoTransportError("account summary was not an object")
        return payload

    def _pages(self, path: str) -> list[dict[str, Any]]:
        from urllib.parse import urlsplit

        rows: list[dict[str, Any]] = []
        next_path: str | None = path
        for _ in range(20):
            if not next_path:
                break
            payload = self._request("GET", next_path, None, mutate=False)
            if isinstance(payload, list):
                rows.extend(row for row in payload if isinstance(row, dict))
                break
            if not isinstance(payload, dict):
                raise DemoTransportError(f"history payload from {path} was not an object")
            items = payload.get("items")
            if isinstance(items, list):
                rows.extend(row for row in items if isinstance(row, dict))
            link = payload.get("nextPagePath")
            if not link:
                break
            link_text = str(link)
            if link_text.startswith("http"):
                parts = urlsplit(link_text)
                if (parts.hostname or "").lower() != DEMO_HOST:
                    raise DemoMirrorSafetyError(f"refusing history page host {parts.hostname}")
                next_path = parts.path + (f"?{parts.query}" if parts.query else "")
            elif link_text.startswith("/api/"):
                next_path = link_text
            else:
                raise DemoMirrorSafetyError(f"refusing history page {link_text}")
        return rows

    def history_orders(self) -> list[dict[str, Any]]:
        return self._pages(_HISTORY_ORDERS)

    def history_dividends(self) -> list[dict[str, Any]]:
        return self._pages(_HISTORY_DIVIDENDS)

    def history_transactions(self) -> list[dict[str, Any]]:
        return self._pages(_HISTORY_TRANSACTIONS)


def _order_body(plan: Mapping[str, Any]) -> dict[str, Any]:
    quantity: float | int = float(plan["quantity"])
    if float(quantity).is_integer():
        quantity = int(quantity)
    if str(plan.get("side") or "").upper() == "SELL":
        quantity = -abs(quantity)
    else:
        quantity = abs(quantity)
    if str(plan.get("order_type") or "") == "MARKET":
        return {"ticker": plan["t212_ticker"], "quantity": quantity}
    return {
        "ticker": plan["t212_ticker"],
        "quantity": quantity,
        "limitPrice": plan["limit_price"],
        "timeValidity": TIME_VALIDITY,
    }


def _apply_broker_status(
    plan: dict[str, Any], record: dict[str, Any], response: Mapping[str, Any]
) -> None:
    status = str(response.get("status") or "")
    record["broker_order_id"] = response.get("id")
    record["broker_status"] = status
    record["broker_filled_quantity"] = response.get("filledQuantity")
    plan["broker_order_id"] = response.get("id")
    plan["broker_status"] = status
    mapped = {
        "REJECTED": "rejected",
        "PARTIALLY_FILLED": "partial",
        "FILLED": "filled",
        "CANCELLED": "cancelled",
        "CANCELLING": "cancelling",
    }.get(status, "placed")
    record["status"] = mapped
    plan["action"] = mapped
    if plan.get("leg") not in CATCHUP_LEGS:
        plan["reason"] = "rejected" if mapped == "rejected" else None


def _sync_working(plan: dict[str, Any], record: Mapping[str, Any]) -> None:
    if plan.get("action") == "stuck":
        plan["broker_order_id"] = record.get("broker_order_id")
        plan["broker_status"] = record.get("broker_status")
        return
    status = str(record.get("status") or "")
    if status in _NO_RETRY or status == "auth_blocked":
        plan["broker_order_id"] = record.get("broker_order_id")
        plan["broker_status"] = record.get("broker_status")
    if status in {"placed", "partial", "filled", "rejected", "cancelled", "submit_unknown"}:
        plan["action"] = "partial" if status == "partial" else status
        if status == "rejected" and plan.get("leg") not in CATCHUP_LEGS:
            plan["reason"] = "rejected"


def _adopt_pending(record: dict[str, Any], pending: list[dict[str, Any]]) -> bool:
    market = str(record.get("order_type") or "") == "MARKET"
    matches = []
    for row in pending:
        if str(row.get("ticker") or "") != str(record.get("t212_ticker") or ""):
            continue
        side = str(row.get("side") or "").upper()
        if side != str(record.get("side") or "").upper():
            continue
        try:
            quantity = abs(float(row.get("quantity")))
        except (TypeError, ValueError):
            continue
        if abs(quantity - abs(float(record.get("quantity") or 0))) > 1e-4:
            continue
        if market:
            row_type = str(row.get("type") or "").upper()
            if row_type and row_type != "MARKET":
                continue
            if row.get("limitPrice") not in (None, ""):
                continue
        else:
            try:
                limit = float(row.get("limitPrice"))
            except (TypeError, ValueError):
                continue
            if abs(limit - float(record.get("limit_price") or 0)) > 1e-4:
                continue
        matches.append(row)
    if len(matches) != 1:
        return False
    record["broker_order_id"] = matches[0].get("id")
    record["broker_status"] = matches[0].get("status")
    record["status"] = "partial" if matches[0].get("status") == "PARTIALLY_FILLED" else "placed"
    return True


def _adopt_history_fill(record: dict[str, Any], history: list[dict[str, Any]]) -> bool:
    """Link an order whose POST result was unknown to exactly one later same-side fill."""
    submitted = str(record.get("submitted_at") or "")
    want = abs(float(record.get("quantity") or 0))
    want_side = str(record.get("side") or "SELL").upper()
    matches = []
    for raw in history:
        if not isinstance(raw, dict):
            continue
        item = raw if "fill_type" in raw and "order_id" in raw else normalize_history_item(raw)
        if not item or str(item.get("fill_type") or "TRADE") != "TRADE":
            continue
        if str(item.get("ticker") or "") != str(record.get("t212_ticker") or ""):
            continue
        if str(item.get("side") or "").upper() != want_side:
            continue
        quantity = _positive(item.get("quantity"))
        if quantity is None or abs(quantity - want) > 1e-4:
            continue
        filled_at = str(item.get("filled_at") or "")
        if submitted and filled_at and filled_at < submitted:
            continue
        matches.append(item)
    if len(matches) != 1:
        return False
    record["broker_order_id"] = matches[0].get("order_id")
    record["broker_status"] = "FILLED"
    record["status"] = "filled"
    return True


def _instant(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return _aware(datetime.fromisoformat(text.replace("Z", "+00:00")))
    except ValueError:
        return None


def _history_mentions(record: Mapping[str, Any], history: list[dict[str, Any]]) -> bool:
    """True when any history row for this ticker and side is not clearly older than the send."""
    submitted = _instant(record.get("submitted_at"))
    ticker = str(record.get("t212_ticker") or "")
    side = str(record.get("side") or "").upper()
    for raw in history:
        if not isinstance(raw, dict):
            continue
        order = raw.get("order") if isinstance(raw.get("order"), dict) else {}
        fill = raw.get("fill") if isinstance(raw.get("fill"), dict) else {}
        instrument = order.get("instrument") if isinstance(order.get("instrument"), dict) else {}
        row_ticker = raw.get("ticker") or order.get("ticker") or instrument.get("ticker")
        row_side = raw.get("side") or order.get("side")
        if str(row_ticker or "") != ticker or str(row_side or "").upper() != side:
            continue
        stamps = [
            _instant(value)
            for value in (
                raw.get("filled_at"),
                order.get("createdAt"),
                fill.get("filledAt"),
            )
        ]
        known = [stamp for stamp in stamps if stamp is not None]
        if submitted is None or not known or max(known) >= submitted:
            return True
    return False


def _settle_unknown(
    record: dict[str, Any],
    *,
    pending: list[dict[str, Any]],
    history: list[dict[str, Any]],
) -> bool:
    """Resolve a non-catch-up ``submit_unknown`` once pending and history both read cleanly.

    Adopts a matching pending order or fill. With no trace of the order anywhere,
    marks it ``not_placed`` so the reference may be sent again. An ambiguous history
    row leaves it ``submit_unknown``.
    """
    if _adopt_pending(record, pending) or _adopt_history_fill(record, history):
        return True
    if _history_mentions(record, history):
        return False
    record["status"] = "not_placed"
    record["unknown_detail"] = record.get("detail")
    record["detail"] = "not pending and not in order history after an unknown submit"
    return True


def _settle_unknowns(
    plans: list[dict[str, Any]],
    orders: dict[str, dict[str, Any]],
    pending: list[dict[str, Any]],
    history: list[dict[str, Any]],
    now: datetime,
    checkpoint: Any,
) -> None:
    """Settle unknown non-catch-up sends, and reopen a ``not_placed`` one while its window is open."""
    plans_by_ref = {str(plan.get("client_order_ref") or ""): plan for plan in plans}
    for ref, record in orders.items():
        if str(record.get("leg") or "") in CATCHUP_LEGS:
            continue
        if str(record.get("status") or "") != "submit_unknown" or record.get("broker_order_id"):
            continue
        if not _settle_unknown(record, pending=pending, history=history):
            continue
        plan = plans_by_ref.get(ref)
        if (
            record["status"] == "not_placed"
            and plan is not None
            and plan.get("action") in {"already_working", "submit_unknown"}
            and window_open(str(plan.get("market") or ""), plan.get("fill_session"), now) is True
        ):
            plan["action"] = "would_place"
            plan["reason"] = None
            plan["broker_order_id"] = None
        checkpoint()


def _submit(
    transport: Any,
    plan: dict[str, Any],
    record: dict[str, Any],
    *,
    market: bool,
    precision: dict[str, dict[str, Any]] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """POST the order, stepping the decimals down after each quantity-precision rejection.

    Each step floors to the broker's N, or one fewer decimal than was sent when N
    is missing or not lower. At most ``PRECISION_RETRY_LIMIT`` resends; the
    transport paces every POST. A step that floors to zero raises
    ``QuantityBelowPrecision``. The lowest decimals seen are stored per instrument.
    """
    book = precision if precision is not None else {}
    ticker = str(plan.get("t212_ticker") or "")

    def post() -> dict[str, Any]:
        body = _order_body(plan)
        return transport.place_market(body) if market else transport.place_limit(body)

    rejections = 0
    while True:
        try:
            return post()
        except DemoOrderRejected as exc:
            allowed = precision_detail_decimals(exc.detail)
            if QTY_PRECISION_ERROR not in str(exc.detail or ""):
                raise
            rejections += 1
            sent = quantity_decimals(plan.get("quantity"))
            target = sent - 1 if allowed is None else min(allowed, sent - 1)
            if rejections == 1:
                record["quantity_requested"] = plan.get("quantity")
            record["precision_retried"] = True
            record["precision_detail"] = exc.detail
            record["precision_rejections"] = int(record.get("precision_rejections") or 0) + 1
            if target >= 0 and ticker:
                _learn_precision(
                    book,
                    ticker,
                    target,
                    detail=exc.detail,
                    price=plan.get("sizing_close") or plan.get("chart_close"),
                    ref=plan.get("client_order_ref"),
                    at=_aware(now).isoformat() if now else None,
                )
            if rejections > PRECISION_RETRY_LIMIT or target < 0:
                raise
            smaller = floor_to_decimals(plan.get("quantity"), target)
            if smaller is None:
                raise QuantityBelowPrecision(exc.status, exc.detail, target) from exc
            plan["quantity"] = smaller
            record["quantity"] = smaller
            record["quantity_decimals"] = target


def _execute(
    *,
    plans: list[dict[str, Any]],
    orders: dict[str, dict[str, Any]],
    events: list[dict[str, Any]],
    fills: list[dict[str, Any]],
    transport: Any,
    episodes: Mapping[str, Mapping[str, Any]],
    now: datetime,
    cap: int,
    checkpoint: Any,
    errors: list[str],
    period: dict[str, Any] | None = None,
    prior_cash: Mapping[str, Any] | None = None,
    precision: dict[str, dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], int]:
    _require_demo_transport(transport)
    book = precision if precision is not None else {}
    try:
        summary = transport.account_summary()
    except DemoMirrorSafetyError:
        raise
    except (DemoAuthError, DemoTransportError, OSError) as exc:
        errors.append(f"account summary unavailable: {type(exc).__name__}")
        return {"incomplete": True, "gaps": ["account summary unavailable"], "positions": None}, 0
    account_ccy = str(summary.get("currency") or "").upper()
    cash_now = periods.account_cash(summary, account_ccy, now)
    if not account_ccy:
        for plan in plans:
            if plan.get("action") == "would_place":
                plan["action"] = "insufficient_data"
                plan["reason"] = "account_currency_missing"
        return {"incomplete": True, "gaps": ["account currency missing"], "positions": None}, 0
    start = periods.parse_instant((period or {}).get("started_at"))
    if period is not None and start is not None and not period.get("opening_cash"):
        period["opening_cash"] = periods.opening_cash(cash_now, events, now)
    signature = None
    expected = {
        ticker: qty for ticker, qty in ledger_quantities(events).items() if qty > QTY_TOLERANCE
    }
    if expected:
        try:
            held_now = [
                row for row in (normalize_position(item) for item in transport.positions()) if row
            ]
        except (DemoAuthError, DemoTransportError, OSError) as exc:
            errors.append(f"positions unavailable before placement: {type(exc).__name__}")
        else:
            signature = periods.reset_signature(expected, held_now, prior_cash, cash_now)
    if signature is not None:
        signature["detected_at"] = _aware(now).isoformat()
        for plan in plans:
            if plan.get("action") == "would_place":
                plan["action"] = "not_mirrored"
                plan["reason"] = periods.RESET_SUSPECTED
        errors.append("demo account looks reset; no order sent until a new period is recorded")
    pending_ok = True
    try:
        pending = list(transport.pending_orders())
    except (DemoAuthError, DemoTransportError, OSError) as exc:
        errors.append(f"pending orders unavailable: {type(exc).__name__}")
        pending = []
        pending_ok = False
    for record in orders.values():
        if record.get("broker_order_id"):
            continue
        if str(record.get("status") or "") not in {"submitting", "submit_unknown"}:
            continue
        if _adopt_pending(record, pending):
            checkpoint()
        elif str(record.get("status") or "") == "submitting":
            record["status"] = "submit_unknown"
            checkpoint()
    history_rows: list[dict[str, Any]] = []
    history_ok = True
    unknown_catchup = any(
        str(row.get("leg") or "") in CATCHUP_LEGS
        and str(row.get("status") or "") == "submit_unknown"
        for row in orders.values()
    )
    unknown_other = pending_ok and any(
        str(row.get("leg") or "") not in CATCHUP_LEGS
        and str(row.get("status") or "") == "submit_unknown"
        and not row.get("broker_order_id")
        for row in orders.values()
    )
    if unknown_catchup or unknown_other:
        try:
            history_rows = list(transport.history_orders())
            if start is not None:
                history_rows = periods.history_in_period(history_rows, start)
        except (DemoAuthError, DemoTransportError, DemoMirrorSafetyError, OSError) as exc:
            errors.append(f"history unavailable for unknown-submit adopt: {type(exc).__name__}")
            history_ok = False
        else:
            for record in orders.values():
                if str(record.get("leg") or "") not in CATCHUP_LEGS:
                    continue
                if str(record.get("status") or "") != "submit_unknown":
                    continue
                if record.get("broker_order_id"):
                    continue
                if _adopt_history_fill(record, history_rows):
                    checkpoint()
            if unknown_other:
                _settle_unknowns(plans, orders, pending, history_rows, now, checkpoint)
    attempts = 0
    accepted = 0
    ordered = [plan for plan in plans if plan.get("action") == "would_place"]
    ordered.sort(key=_place_rank)
    for plan in ordered:
        if attempts >= cap:
            plan["action"] = "capped"
            plan["reason"] = "order_cap"
            continue
        if not account_accepts(account_ccy, str(plan.get("instrument_currency") or "")):
            plan["action"] = "not_mirrored"
            plan["reason"] = "account_currency"
            plan["account_currency"] = account_ccy
            continue
        converted = fx_conversion(account_ccy, str(plan.get("instrument_currency") or ""))
        plan["fx_conversion"] = converted
        plan["account_currency"] = account_ccy
        ref = str(plan["client_order_ref"])
        prior = orders.get(ref)
        if prior and _resend_blocked(prior):
            if (
                str(prior.get("leg") or "") in CATCHUP_LEGS
                and int(prior.get("attempt_count") or 0) >= CATCHUP_ATTEMPT_LIMIT
            ):
                plan["action"] = "stuck"
                plan["reason"] = "catchup_attempt_limit"
            else:
                plan["action"] = "already_working"
                plan["broker_order_id"] = prior.get("broker_order_id")
            continue
        decimals = None
        if str(plan.get("side") or "").upper() == "BUY":
            decimals = sizing_decimals(plan, book)
            if decimals is not None:
                plan["quantity_decimals"] = decimals
                sized = floor_to_decimals(plan.get("quantity"), decimals)
                if sized is None:
                    plan["action"] = "not_mirrored"
                    plan["reason"] = "quantity_below_precision"
                    continue
                if sized != plan.get("quantity"):
                    plan["quantity_sized"] = plan.get("quantity")
                    plan["quantity"] = sized
        market = str(plan.get("order_type") or "") == "MARKET"
        retrying = (
            prior is not None
            and str(prior.get("leg") or "") in CATCHUP_LEGS
            and _catchup_retryable(prior)
        )
        if retrying and str(prior.get("status") or "") == "submit_unknown" and not history_ok:
            plan["action"] = "submit_unknown"
            continue
        if retrying:
            record = prior
            assert record is not None
            record["status"] = "submitting"
            record["quantity"] = plan.get("quantity")
            record["quantity_sized"] = plan.get("quantity_sized")
            record["quantity_decimals"] = decimals
            record["precision_rejections"] = 0
            record["rejection_reason"] = None
            record["sessions_late"] = plan.get("sessions_late")
            record["send_session"] = plan.get("send_session")
            record["submitted_at"] = _aware(now).isoformat()
            if record.get("broker_order_id") is not None:
                earlier = list(record.get("prior_broker_order_ids") or [])
                record["prior_broker_order_ids"] = [*earlier, record["broker_order_id"]]
            record["broker_order_id"] = None
            record["remainder_cancelled"] = False
            record["detail"] = None
            record["attempt_count"] = int(record.get("attempt_count") or 0) + 1
        else:
            record = {
                "client_order_ref": ref,
                "episode_id": plan.get("episode_id"),
                "leg": plan.get("leg"),
                "order_type": "MARKET" if market else "LIMIT",
                "market": plan.get("market"),
                "ticker": plan.get("ticker"),
                "t212_ticker": plan.get("t212_ticker"),
                "side": plan.get("side"),
                "quantity": plan.get("quantity"),
                "quantity_sized": plan.get("quantity_sized"),
                "quantity_decimals": decimals,
                "limit_price": plan.get("limit_price"),
                "limit_currency": plan.get("limit_currency") or plan.get("instrument_currency"),
                "instrument_currency": plan.get("instrument_currency"),
                "signal_close": plan.get("chart_close"),
                "limit_band": plan.get("limit_band"),
                "sizing_close": plan.get("sizing_close"),
                "time_validity": None if market else TIME_VALIDITY,
                "fill_session": plan.get("fill_session"),
                "send_session": plan.get("send_session"),
                "half_spread": plan.get("half_spread"),
                "fx_conversion": converted,
                "account_currency": account_ccy,
                "sessions_late": plan.get("sessions_late"),
                "catchup_reason": plan.get("reason") if plan.get("leg") in CATCHUP_LEGS else None,
                "attempt_count": 1 if market else None,
                "status": "submitting",
                "submitted_at": _aware(now).isoformat(),
                "influences_live": False,
            }
            if plan.get("stake_basis"):
                record["stake"] = plan.get("stake")
                record["stake_currency"] = plan.get("currency")
                record.update({key: plan.get(key) for key in STAKE_FIELDS})
        orders[ref] = record
        checkpoint()
        attempts += 1
        try:
            response = _submit(transport, plan, record, market=market, precision=book, now=now)
        except DemoOrderRejected as exc:
            why = (
                "quantity_below_precision"
                if isinstance(exc, QuantityBelowPrecision)
                else rejection_reason(exc.detail)
            )
            record["status"] = "rejected"
            record["broker_status"] = exc.status
            record["detail"] = exc.detail
            record["rejection_reason"] = why
            plan["action"] = "rejected"
            plan["rejection_reason"] = why
            if plan.get("leg") not in CATCHUP_LEGS:
                plan["reason"] = "rejected"
            checkpoint()
            continue
        except DemoAuthError as exc:
            record["status"] = "auth_blocked"
            record["detail"] = str(exc)[:300]
            if market and record.get("attempt_count") is not None:
                record["attempt_count"] = max(0, int(record.get("attempt_count") or 0) - 1)
            plan["action"] = "would_place"
            plan["reason"] = "auth_blocked"
            errors.append("demo auth failed; placement stopped")
            checkpoint()
            break
        except DemoMirrorSafetyError:
            record["status"] = "submit_unknown"
            plan["action"] = "submit_unknown"
            checkpoint()
            raise
        except DemoRateLimited as exc:
            record["status"] = "rate_limited"
            record["detail"] = str(exc)[:300]
            if market and record.get("attempt_count") is not None:
                record["attempt_count"] = max(0, int(record.get("attempt_count") or 0) - 1)
            plan["action"] = "would_place"
            plan["reason"] = "rate_limited"
            errors.append("demo rate limit held; order not sent this run")
            checkpoint()
            continue
        except (DemoTransportError, OSError) as exc:
            record["status"] = "submit_unknown"
            record["detail"] = f"{type(exc).__name__}: {exc}"[:300]
            plan["action"] = "submit_unknown"
            checkpoint()
            continue
        _apply_broker_status(plan, record, response)
        if str(record.get("status") or "") in {"placed", "partial", "filled"}:
            accepted += 1
        checkpoint()
    statement = _fetch_statement(transport, errors)
    statement["account_currency"] = account_ccy
    statement["account_cash"] = cash_now
    statement["reset_signature"] = signature
    if start is not None:
        periods.scope_statement(statement, start)
    gaps = ingest_statement(events, fills, statement, orders, episodes)
    statement.setdefault("gaps", []).extend(gaps)
    if isinstance(statement.get("positions"), list) and signature is None:
        note_delistings(events, list(statement["positions"]), now)
    _cancel_expired(
        plans,
        orders,
        list(statement.get("pending") or pending),
        transport,
        now,
        checkpoint,
    )
    return statement, accepted


def _fetch_statement(transport: Any, errors: list[str]) -> dict[str, Any]:
    statement: dict[str, Any] = {
        "positions": [],
        "history_orders": [],
        "dividends": [],
        "transactions": [],
        "pending": [],
        "gaps": [],
        "incomplete": False,
    }
    try:
        statement["positions"] = [
            row for row in (normalize_position(item) for item in transport.positions()) if row
        ]
    except (DemoAuthError, DemoTransportError, DemoMirrorSafetyError, OSError) as exc:
        errors.append(f"positions unavailable: {type(exc).__name__}")
        statement["incomplete"] = True
        statement["positions"] = None
    for key, method in (
        ("history_orders", "history_orders"),
        ("dividends", "history_dividends"),
        ("transactions", "history_transactions"),
        ("pending", "pending_orders"),
    ):
        try:
            statement[key] = list(getattr(transport, method)())
        except (DemoAuthError, DemoTransportError, DemoMirrorSafetyError, OSError) as exc:
            errors.append(f"{key} unavailable: {type(exc).__name__}")
            statement["incomplete"] = True
    return statement


def _cancel_expired(
    plans: list[dict[str, Any]],
    orders: dict[str, dict[str, Any]],
    pending: list[dict[str, Any]],
    transport: Any,
    now: datetime,
    checkpoint: Any,
) -> None:
    pending_ids = {str(row.get("id")) for row in pending if row.get("id") is not None}
    plans_by_ref = {str(plan.get("client_order_ref") or ""): plan for plan in plans}
    for ref, record in orders.items():
        if str(record.get("status") or "") not in {"placed", "partial"}:
            continue
        session = record.get("fill_session")
        if str(record.get("leg") or "") in CATCHUP_LEGS and record.get("send_session"):
            session = record.get("send_session")
        closed = window_open(str(record.get("market") or ""), session, now)
        if closed is not False:
            continue
        broker_id = record.get("broker_order_id")
        if broker_id is None or str(broker_id) not in pending_ids:
            continue
        try:
            transport.cancel(broker_id)
        except DemoOrderRejected:
            continue
        except (DemoAuthError, DemoTransportError, DemoMirrorSafetyError, OSError):
            record["cancel_error"] = True
            checkpoint()
            continue
        if record["status"] == "placed":
            record["status"] = "cancelled"
        record["remainder_cancelled"] = True
        plan = plans_by_ref.get(ref)
        if plan is not None and record["status"] == "cancelled":
            plan["action"] = "cancelled"
            plan["reason"] = "fill_window_ended"
        checkpoint()


def _empty_store(
    now: datetime, *, placement: str, configured: bool, error: str | None
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "instrument": INSTRUMENT_ID,
        "influences_live": False,
        "registration_id": None,
        "generated_at": _aware(now).isoformat(),
        "demo_credentials_present": configured,
        "placement": placement,
        "base_url": demo_base_url(DEMO_BASE),
        "order_cap": ORDER_CAP,
        "observe_data_commit": None,
        "observe_generated_at": None,
        "planned_at": _aware(now).isoformat(),
        "plans": [],
        "orders": [],
        "fills": [],
        "ledger": [],
        "reconciliation": {"status": "skipped", "reason": "observe_missing", "diffs": []},
        "slippage": {"measured_count": 0, "median_pct": None},
        "orders_sent": 0,
        "errors": [error] if error else [],
    }
    payload["summary"] = summarize(payload)
    return payload


def _cash_before_reset(prior: Mapping[str, Any]) -> dict[str, Any] | None:
    """Cash to compare against: the pre-reset reading while a reset is still suspected.

    Otherwise the second run after a reset would compare the new balance with
    itself and send exits for positions the reset removed.
    """
    signature = prior.get("reset_signature")
    if isinstance(signature, dict):
        before = signature.get("cash_before")
        return None if before is None else {"available_to_trade": before}
    cash = prior.get("account_cash")
    return cash if isinstance(cash, dict) else None


def run_mirror(
    *,
    repo_root: Path | None = None,
    now: datetime | None = None,
    apply: bool = False,
    place: bool = False,
    transport: Any = None,
    env: Mapping[str, str] | None = None,
    order_cap: int | None = None,
    min_interval_s: float = 2.0,
    only_if_due: bool = False,
) -> dict[str, Any]:
    """Plan, and place only when ``place`` and ``apply`` are set and demo keys exist.

    Orders are sent only inside their market's near-close window. With
    ``only_if_due``, a run with nothing in its window returns before any API call
    and writes nothing.
    """
    moment = _aware(now or datetime.now(UTC))
    root = Path(repo_root) if repo_root is not None else Path()
    creds = demo_credentials(env)
    configured = creds is not None
    observe_path = root / "docs" / "data" / "strategy_book_observe.json"
    try:
        observe = _read_json(observe_path)
    except json.JSONDecodeError as exc:
        payload = _empty_store(
            moment,
            placement="skipped",
            configured=configured,
            error=f"observe store unreadable: {exc}",
        )
        if apply:
            _persist_ledger(root, payload)
        return payload
    if not isinstance(observe, dict):
        payload = _empty_store(
            moment,
            placement="skipped",
            configured=configured,
            error="observe store missing",
        )
        if apply:
            _persist_ledger(root, payload)
        return payload
    prior = None
    try:
        prior = load_ledger(root)
    except (OSError, ValueError, TypeError) as exc:
        prior = None
        prior_error = f"prior ledger unreadable: {exc}"
    else:
        prior_error = None
    prior = prior or {}
    episodes = _episodes_by_id(observe)
    try:
        registry: dict[str, Any] | None = periods.load_registry(root)
    except (OSError, ValueError, TypeError) as exc:
        registry = None
        prior_error = "; ".join(
            text for text in (prior_error, f"period registry unreadable: {exc}") if text
        )
    prior, _ = enter_current_period(
        root, prior, registry, episodes, moment, apply=apply, configured=configured
    )
    refresh_paper_periods(root, prior, episodes, moment, apply=apply)
    period = dict(prior["period"]) if isinstance(prior.get("period"), dict) else None
    period_start = periods.parse_instant((period or {}).get("started_at"))
    stake = periods.stake_policy(period, registry)
    if period is not None:
        period["stake"] = stake
    sizer = StakeSizer(stake, root)
    overlay = _overlay_index(root)
    plans = build_plans(root, observe, moment, overlay=overlay, sizer=sizer)
    prior_orders = [row for row in (prior.get("orders") or []) if isinstance(row, dict)]
    prior_plans = [row for row in (prior.get("plans") or []) if isinstance(row, dict)]
    precision = learned_precision(prior)
    events = [dict(row) for row in (prior.get("ledger") or []) if isinstance(row, dict)]
    fills = [dict(row) for row in (prior.get("fills") or []) if isinstance(row, dict)]
    attach_exit_quantities(plans, events)
    plan_exit_catchups(
        plans,
        prior_orders,
        events,
        episodes,
        moment,
        observe.get("data_commit"),
        not_filled_episode_ids(observe),
    )
    plan_entry_catchups(
        plans,
        prior_orders,
        events,
        episodes,
        moment,
        observe.get("data_commit"),
        repo_root=root,
        overlay=overlay,
        sizer=sizer,
    )
    plans = merge_prior_plans(plans, prior_plans, prior_orders, moment)
    apply_period_start(plans, episodes, period_start)
    apply_send_window(plans, moment)
    stamp_waiting_since(plans, prior_plans, moment)
    orders = {
        str(row.get("client_order_ref")): dict(row)
        for row in prior_orders
        if row.get("client_order_ref")
    }
    for plan in plans:
        existing = orders.get(str(plan.get("client_order_ref") or ""))
        if existing and _resend_blocked(existing) and plan.get("action") == "would_place":
            if (
                str(existing.get("leg") or "") in CATCHUP_LEGS
                and int(existing.get("attempt_count") or 0) >= CATCHUP_ATTEMPT_LIMIT
            ):
                plan["action"] = "stuck"
                plan["reason"] = "catchup_attempt_limit"
            else:
                plan["action"] = "already_working"
                plan["broker_order_id"] = existing.get("broker_order_id")
    if only_if_due and not any(plan.get("action") == "would_place" for plan in plans):
        idle = _empty_store(
            moment, placement="skipped_nothing_due", configured=configured, error=None
        )
        idle["plans"] = plans
        if period is not None:
            idle["period"] = period
        if prior.get("prior_periods"):
            idle["prior_periods"] = list(prior["prior_periods"])
        idle["summary"] = summarize(idle)
        return idle
    cap = apply_order_cap(plans, order_cap)
    if transport is not None:
        _require_demo_transport(transport)
    placing = bool(place) and configured and bool(apply)
    if place and not configured:
        placement = "skipped_no_credentials"
    elif place and not apply:
        placement = "skipped_place_requires_apply"
    elif placing:
        placement = "live_demo"
    else:
        placement = "dry_run"
    errors: list[str] = []
    if prior_error:
        errors.append(prior_error)
    payload: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "instrument": INSTRUMENT_ID,
        "influences_live": False,
        "registration_id": observe.get("registration_id"),
        "generated_at": moment.isoformat(),
        "demo_credentials_present": configured,
        "placement": placement,
        "base_url": demo_base_url(DEMO_BASE),
        "order_cap": cap,
        "observe_data_commit": observe.get("data_commit"),
        "observe_generated_at": observe.get("generated_at"),
        "planned_at": moment.isoformat(),
        "plans": plans,
        "orders": list(orders.values()),
        "fills": fills,
        "ledger": events,
        "reconciliation": {"status": "skipped", "reason": placement, "diffs": []},
        "orders_sent": 0,
        "errors": errors,
        "quantity_precision": precision,
        "account_cash": prior.get("account_cash"),
    }
    if period is not None:
        payload["period"] = period
    if prior.get("prior_periods"):
        payload["prior_periods"] = list(prior["prior_periods"])

    def checkpoint() -> None:
        payload["quantity_precision"] = precision
        payload["orders"] = list(orders.values())
        payload["plans"] = plans
        payload["fills"] = fills
        payload["ledger"] = events
        payload["orders_sent"] = sent_box[0]
        payload["slippage"] = slippage_summary(fills)
        payload["execution"] = execution_summary(payload["orders"], events, episodes, moment)
        payload["summary"] = summarize(payload)
        if apply:
            _persist_ledger(root, payload)

    sent_box = [0]
    statement: dict[str, Any] | None = None
    if placing:
        active = transport or DemoTransport(env=env, min_interval_s=min_interval_s)
        # Refuse a non-demo transport before any order, even when nothing is placeable.
        _require_demo_transport(active)
        statement, sent_box[0] = _execute(
            plans=plans,
            orders=orders,
            events=events,
            fills=fills,
            transport=active,
            episodes=episodes,
            now=moment,
            cap=cap,
            checkpoint=checkpoint,
            errors=errors,
            period=period,
            prior_cash=_cash_before_reset(prior),
            precision=precision,
        )
        payload["errors"] = errors
        if statement is not None:
            payload["reconciliation"] = reconcile(events, statement)
            payload["reconciliation"]["as_of"] = moment.isoformat()
            if statement.get("period_scope"):
                payload["reconciliation"]["period_scope"] = statement["period_scope"]
            if statement.get("account_cash"):
                payload["account_cash"] = statement["account_cash"]
            if statement.get("reset_signature"):
                payload["reset_signature"] = statement["reset_signature"]
    else:
        payload["reconciliation"] = {
            "status": "skipped",
            "reason": "not_configured" if not configured else placement,
            "diffs": [],
        }
    for plan in plans:
        record = orders.get(str(plan.get("client_order_ref") or ""))
        if record:
            _sync_working(plan, record)
    payload["orders"] = list(orders.values())
    payload["plans"] = plans
    payload["fills"] = fills
    payload["ledger"] = events
    payload["orders_sent"] = sent_box[0]
    payload["errors"] = errors
    payload["slippage"] = slippage_summary(fills)
    payload["execution"] = execution_summary(payload["orders"], events, episodes, moment)
    payload["summary"] = summarize(payload)
    payload["influences_live"] = False
    if apply:
        _persist_ledger(root, payload)
    return payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Strategy book Trading 212 demo mirror (observe-only, demo host only)"
    )
    parser.add_argument("--repo-root", type=Path, default=Path())
    parser.add_argument(
        "--apply",
        action="store_true",
        help=(
            "Write docs/data/strategy_book_demo_ledger.json and the observe-only "
            "dashboard strip docs/data/strategy_book_demo_slippage.json"
        ),
    )
    parser.add_argument(
        "--place",
        action="store_true",
        help=(
            "Send orders that are inside their near-close window. Requires demo secrets "
            "and --apply. Demo host only."
        ),
    )
    parser.add_argument(
        "--only-if-due",
        action="store_true",
        help="Exit before any API call or write when no order is inside its send window.",
    )
    parser.add_argument("--as-of", help="Planning time (ISO-8601). Default: now UTC.")
    parser.add_argument(
        "--start-period",
        action="store_true",
        help=(
            "Record a new demo period after a practice-account reset and archive the "
            f"current ledger period. Writes docs/data/{periods.REGISTRY_NAME} and "
            f"docs/data/{periods.ARCHIVE_DIR}/ with --apply. No Trading 212 call."
        ),
    )
    parser.add_argument("--reset-at", help="Period start (ISO-8601 UTC), e.g. the reset time.")
    parser.add_argument(
        "--reason",
        default="account_reset",
        choices=sorted(periods.END_REASONS),
        help="Why the previous period ended. Default: account_reset.",
    )
    parser.add_argument("--note", help="Optional note stored on the period row.")
    args = parser.parse_args(argv)
    moment = None
    if args.as_of:
        moment = datetime.fromisoformat(args.as_of.replace("Z", "+00:00"))
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
    if args.start_period:
        reset_at = periods.parse_instant(args.reset_at)
        if reset_at is None:
            parser.error("--start-period needs --reset-at as an ISO-8601 instant")
        try:
            result = start_period(
                args.repo_root,
                reset_at=reset_at,
                reason=args.reason,
                now=moment or datetime.now(UTC),
                apply=args.apply,
                note=args.note,
            )
        except ValueError as exc:
            print(json.dumps({"influences_live": False, "errors": [str(exc)]}, indent=2))
            return 1
        print(json.dumps(result, indent=2))
        return 0
    try:
        store = run_mirror(
            repo_root=args.repo_root,
            now=moment,
            apply=args.apply,
            place=args.place,
            only_if_due=args.only_if_due,
        )
    except DemoMirrorSafetyError as exc:
        print(json.dumps({"influences_live": False, "errors": [str(exc)]}, indent=2))
        return 1
    print(json.dumps(summarize(store), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
