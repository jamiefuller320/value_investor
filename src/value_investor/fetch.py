"""Fetch fundamental data for screening."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any

import pandas as pd
import yfinance as yf

from value_investor.constituents import to_lse_ticker
from value_investor.financials import extract_statement_metrics
from value_investor.providers import apply_fallback_providers

logger = logging.getLogger(__name__)

# Yahoo exchange suffixes that must not be rewritten via ``to_lse_ticker`` (→ ``.L``).
YAHOO_KNOWN_SUFFIXES: tuple[str, ...] = (
    ".AX",
    ".CO",
    ".DE",
    ".HE",
    ".IR",
    ".LS",
    ".OL",
    ".PA",
    ".AS",
    ".MI",
    ".MC",
    ".BR",
    ".SW",
    ".HK",
    ".SI",
    ".ST",
    ".T",
    ".TO",
    ".V",
    ".VI",
    ".SS",
    ".SZ",
    ".L",
)

FETCH_ATTEMPTS = 3
FETCH_RETRY_DELAY_SECONDS = 2.0

METRIC_KEYS = [
    "ticker",
    "name",
    "sector",
    "market_cap",
    "trailing_pe",
    "forward_pe",
    "price_to_book",
    "dividend_yield",
    "current_ratio",
    "debt_to_equity",
    "return_on_equity",
    "return_on_assets",
    "profit_margins",
    "revenue_growth",
    "earnings_growth",
    "free_cashflow",
    "enterprise_value",
    "ebitda",
    "ebit",
    "total_revenue",
    "total_debt",
    "total_cash",
    "book_value",
    "total_assets",
    "total_current_assets",
    "total_liabilities",
    "total_current_liabilities",
    "net_income",
    "operating_cashflow",
    "gross_margin",
    "ncav",
    "shares_outstanding",
    "return_on_assets_prev",
    "gross_margin_prev",
    "current_ratio_bs",
    "current_ratio_bs_prev",
    "leverage",
    "leverage_prev",
    "asset_turnover",
    "asset_turnover_prev",
    "shares_outstanding_prev",
    "interest_expense",
]


@dataclass
class CompanyMetrics:
    ticker: str
    name: str | None = None
    sector: str | None = None
    market_cap: float | None = None
    trailing_pe: float | None = None
    forward_pe: float | None = None
    price_to_book: float | None = None
    dividend_yield: float | None = None
    current_ratio: float | None = None
    debt_to_equity: float | None = None
    return_on_equity: float | None = None
    return_on_assets: float | None = None
    profit_margins: float | None = None
    revenue_growth: float | None = None
    earnings_growth: float | None = None
    free_cashflow: float | None = None
    enterprise_value: float | None = None
    ebitda: float | None = None
    ebit: float | None = None
    total_revenue: float | None = None
    total_debt: float | None = None
    total_cash: float | None = None
    book_value: float | None = None
    total_assets: float | None = None
    total_current_assets: float | None = None
    total_liabilities: float | None = None
    total_current_liabilities: float | None = None
    net_income: float | None = None
    operating_cashflow: float | None = None
    gross_margin: float | None = None
    ncav: float | None = None
    shares_outstanding: float | None = None
    return_on_assets_prev: float | None = None
    gross_margin_prev: float | None = None
    current_ratio_bs: float | None = None
    current_ratio_bs_prev: float | None = None
    leverage: float | None = None
    leverage_prev: float | None = None
    asset_turnover: float | None = None
    asset_turnover_prev: float | None = None
    shares_outstanding_prev: float | None = None
    interest_expense: float | None = None
    last_price: float | None = None
    errors: list[str] = field(default_factory=list)
    data_sources: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        data = {k: getattr(self, k) for k in METRIC_KEYS}
        data["last_price"] = self.last_price
        data["errors"] = self.errors
        data["data_sources"] = self.data_sources
        return data


def _safe_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        f = float(value)
        if pd.isna(f):
            return None
        return f
    except (TypeError, ValueError):
        return None


def _safe_fast_info_attr(fast: Any, attr: str) -> Any:
    """Read yfinance ``fast_info`` fields without raising on missing keys."""
    if fast is None:
        return None
    try:
        return getattr(fast, attr)
    except (AttributeError, KeyError):
        return None


def _is_transient_fetch_error(exc: BaseException) -> bool:
    message = str(exc).lower()
    transient_markers = (
        "timed out",
        "timeout",
        "temporarily unavailable",
        "connection reset",
        "connection aborted",
        "remote end closed",
        "503",
        "502",
        "429",
        "too many requests",
    )
    return any(marker in message for marker in transient_markers)


def _load_ticker_payload(ticker: str) -> tuple[Any, dict[str, Any], Any]:
    """Fetch yfinance ticker payload with retries for transient network errors."""
    last_exc: BaseException | None = None
    for attempt in range(1, FETCH_ATTEMPTS + 1):
        try:
            stock = yf.Ticker(ticker)
            try:
                info = stock.info or {}
            except KeyError as exc:
                # yfinance may raise KeyError (e.g. exchangeTimezoneName) for bad symbols.
                info = {}
                last_exc = exc
            fast = getattr(stock, "fast_info", None)
            if info or fast is not None:
                return stock, info, fast
            if last_exc is not None:
                logger.debug("Soft yfinance info failure for %s: %s", ticker, last_exc)
                return stock, {}, fast
            return stock, info, fast
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if attempt >= FETCH_ATTEMPTS or not _is_transient_fetch_error(exc):
                raise
            delay = FETCH_RETRY_DELAY_SECONDS * attempt
            logger.warning(
                "Transient fetch error for %s (attempt %s/%s): %s; retrying in %.1fs",
                ticker,
                attempt,
                FETCH_ATTEMPTS,
                exc,
                delay,
            )
            time.sleep(delay)
    assert last_exc is not None
    raise last_exc


def repair_mangled_yahoo_ticker(ticker: str) -> str:
    """
    Undo mistaken LSE conversion of non-UK Yahoo suffixes.

    ``to_lse_ticker`` treats dots as class shares and appends ``.L``, which breaks
    Euronext Dublin ``.IR`` (``A5G-IR.L`` → ``A5G.IR``) and Nordic ``.ST``
    (``ABB-ST.L`` → ``ABB.ST``) when market context was missing.
    """
    upper = str(ticker or "").strip().upper()
    for yahoo_suffix in (".IR", ".ST", ".HE", ".OL", ".CO", ".VI", ".LS"):
        mangled = yahoo_suffix.replace(".", "-") + ".L"
        if upper.endswith(mangled) and not upper.endswith(yahoo_suffix):
            return f"{upper[: -len(mangled)]}{yahoo_suffix}"
    return upper


def _has_yahoo_suffix(ticker: str) -> bool:
    upper = str(ticker or "").strip().upper()
    return any(upper.endswith(suffix) for suffix in YAHOO_KNOWN_SUFFIXES)


def normalize_yahoo_ticker(ticker: str, market: str | None = None) -> str:
    """Repair legacy mangled symbols, then resolve for Yahoo/yfinance fetch."""
    repaired = repair_mangled_yahoo_ticker(ticker)
    if market:
        return resolve_yahoo_ticker_for_market(repaired, market)
    return resolve_yahoo_ticker(repaired)


def resolve_yahoo_ticker(ticker: str) -> str:
    """
    Resolve a ticker for Yahoo Finance.

    LSE EPICs (bare or ``.L``) map via ``to_lse_ticker``. Other Yahoo symbols
    (US bare tickers, ``.AX``, ``.DE``, etc.) are left intact so offline
    multi-market libraries are not rewritten to ``.L``.
    """
    raw = repair_mangled_yahoo_ticker(ticker)
    if not raw:
        return raw
    upper = raw.upper()
    if _has_yahoo_suffix(upper):
        return upper
    # Default project universe is LSE (bare EPICs, class shares like BT.A, and .L).
    # Non-LSE bare symbols (e.g. US) must pass market= via resolve_yahoo_ticker_for_market.
    return to_lse_ticker(upper)


def resolve_yahoo_ticker_for_market(ticker: str, market: str | None = None) -> str:
    """Market-aware Yahoo symbol resolution for offline libraries."""
    raw = str(ticker or "").strip()
    if not raw:
        return raw
    market_id = (market or "").strip().lower()
    if market_id in {"sp500", "nasdaq100", "sp400", "us", "us_adr_asia"}:
        return raw.replace(".", "-").upper() if not raw.endswith(".L") else to_lse_ticker(raw)
    if market_id in {"asx200", "asx"}:
        base = raw.upper()
        return base if base.endswith(".AX") else f"{base.replace('.', '-')}.AX"
    if market_id in {"tsx60", "tsx", "canada"}:
        base = raw.upper()
        if base.endswith(".TO") or base.endswith(".V"):
            return base
        return f"{base.replace('.', '-')}.TO"
    if market_id in {"hang_seng", "hk", "hkex"}:
        from value_investor.data_library import _to_hk_yahoo

        return _to_hk_yahoo(raw)
    if market_id in {"sti", "singapore", "sgx"}:
        from value_investor.data_library import _to_sg_yahoo

        return _to_sg_yahoo(raw)
    if market_id in {
        "euro_stoxx50",
        "euro_depth",
        "dax",
        "cac40",
        "ibex35",
        "ftse_mib",
        "aex",
        "bel20",
        "eu",
    }:
        # Prefer ADS.DE; recover ADS-DE from an earlier mistaken hyphen conversion.
        t = raw.strip().upper()
        for suf in (
            ".AS",
            ".PA",
            ".DE",
            ".MI",
            ".BR",
            ".HE",
            ".MC",
            ".IR",
            ".LS",
            ".AT",
            ".VI",
            ".ST",
            ".SW",
        ):
            hyphen = suf.replace(".", "-")
            if t.endswith(hyphen) and t.count("-") >= 1 and "." not in t:
                return t[: -len(hyphen)] + suf
        return t
    if market_id in {
        "ftse350",
        "ftse_smallcap",
        "aim",
        "ftse100",
        "ftse250",
        "uk",
        "lse",
    }:
        upper = repair_mangled_yahoo_ticker(raw)
        if _has_yahoo_suffix(upper) and not upper.endswith(".L"):
            return upper
        return to_lse_ticker(upper)
    if market_id in {"omxs30", "stockholm", "sweden"}:
        base = raw.strip().upper()
        return base if base.endswith(".ST") else f"{base.replace('.', '-')}.ST"
    if market_id in {"iseq20", "ireland", "dublin"}:
        base = raw.strip().upper()
        return base if base.endswith(".IR") else f"{base.replace('.', '-')}.IR"
    if market_id in {"psi20", "lisbon"}:
        base = raw.strip().upper()
        return base if base.endswith(".LS") else f"{base.replace('.', '-')}.LS"
    if market_id in {"atx", "vienna"}:
        base = raw.strip().upper()
        return base if base.endswith(".VI") else f"{base.replace('.', '-')}.VI"
    if market_id in {"smi", "swiss", "switzerland"}:
        base = raw.strip().upper()
        return base if base.endswith(".SW") else f"{base.replace('.', '-')}.SW"
    if market_id == "catalogue":
        # Catalogue symbols are already Yahoo symbols (quoted line, or the
        # home listing when that store has resolved one). Do not append .L.
        return str(raw or "").strip()
    return resolve_yahoo_ticker(raw)


def fetch_yahoo_sector(ticker: str) -> dict[str, str | None]:
    """Sector and industry from the same Yahoo ``info`` the library screen uses.

    A network or empty-info failure leaves both fields null. Callers cache the
    attempt and keep the name ``insufficient_data`` until a sector is present.
    """
    _stock, info, _fast = _load_ticker_payload(str(ticker or "").strip())
    sector = str(info.get("sector") or "").strip() or None
    industry = str(info.get("industry") or "").strip() or None
    return {"sector": sector, "industry": industry}


def fetch_company_metrics(
    ticker: str,
    name: str | None = None,
    sector: str | None = None,
    *,
    market: str | None = None,
) -> CompanyMetrics:
    """Pull screening metrics via yfinance + fallbacks (LSE by default)."""
    resolved = normalize_yahoo_ticker(ticker, market)
    metrics = CompanyMetrics(ticker=resolved, name=name, sector=sector)

    try:
        stock, info, fast = _load_ticker_payload(resolved)

        # Quote-summary 404s often yield empty info without raising.
        if not info and fast is None:
            metrics.errors.append("no market data returned")
        else:
            metrics.name = info.get("longName") or info.get("shortName") or name
            metrics.sector = info.get("sector") or sector
            metrics.market_cap = _safe_float(
                info.get("marketCap") or _safe_fast_info_attr(fast, "market_cap")
            )
            metrics.trailing_pe = _safe_float(info.get("trailingPE"))
            metrics.forward_pe = _safe_float(info.get("forwardPE"))
            metrics.price_to_book = _safe_float(info.get("priceToBook"))
            from value_investor.trust_metrics import normalize_yield

            # L571 / hsr-v2: Yahoo often returns percent (2.5 = 2.5%); models use fractions.
            metrics.dividend_yield = normalize_yield(_safe_float(info.get("dividendYield")))
            metrics.current_ratio = _safe_float(info.get("currentRatio"))
            metrics.debt_to_equity = _safe_float(info.get("debtToEquity"))
            metrics.return_on_equity = _safe_float(info.get("returnOnEquity"))
            metrics.return_on_assets = _safe_float(info.get("returnOnAssets"))
            metrics.profit_margins = _safe_float(info.get("profitMargins"))
            metrics.revenue_growth = _safe_float(info.get("revenueGrowth"))
            metrics.earnings_growth = _safe_float(info.get("earningsGrowth"))
            metrics.free_cashflow = _safe_float(info.get("freeCashflow"))
            metrics.enterprise_value = _safe_float(info.get("enterpriseValue"))
            metrics.ebitda = _safe_float(info.get("ebitda"))
            metrics.ebit = _safe_float(info.get("ebit") or info.get("operatingIncome"))
            metrics.total_revenue = _safe_float(info.get("totalRevenue"))
            metrics.total_debt = _safe_float(info.get("totalDebt"))
            metrics.total_cash = _safe_float(info.get("totalCash"))
            metrics.book_value = _safe_float(info.get("bookValue"))
            metrics.shares_outstanding = _safe_float(
                info.get("sharesOutstanding") or info.get("impliedSharesOutstanding")
            )
            metrics.last_price = _safe_float(
                info.get("regularMarketPrice")
                or info.get("currentPrice")
                or _safe_fast_info_attr(fast, "last_price")
                or _safe_fast_info_attr(fast, "lastPrice")
            )

            stmt: dict[str, Any] = {}
            try:
                stmt = extract_statement_metrics(
                    getattr(stock, "balance_sheet", None),
                    getattr(stock, "income_stmt", None),
                    getattr(stock, "cashflow", None),
                )
                for key, value in stmt.items():
                    if value is not None and hasattr(metrics, key):
                        setattr(metrics, key, value)
            except Exception as stmt_exc:  # noqa: BLE001
                logger.debug("Statement fetch partial for %s: %s", resolved, stmt_exc)

            if metrics.ebit is None and stmt.get("operating_income") is not None:
                metrics.ebit = stmt["operating_income"]

            if metrics.return_on_assets is None and stmt.get("return_on_assets") is not None:
                metrics.return_on_assets = stmt["return_on_assets"]

            if metrics.current_ratio is None and metrics.current_ratio_bs is not None:
                metrics.current_ratio = metrics.current_ratio_bs

            if metrics.market_cap is None and not info:
                metrics.errors.append("no market data returned")

    except Exception as exc:  # noqa: BLE001 — collect per-ticker failures for batch runs
        logger.warning("Failed to fetch %s: %s", resolved, exc)
        metrics.errors.append(str(exc))

    _apply_metric_fallbacks(metrics, market=market)
    return metrics


def _apply_metric_fallbacks(metrics: CompanyMetrics, *, market: str | None = None) -> None:
    """Fill gaps from curated alternate providers when primary data is incomplete."""
    payload = metrics.to_dict()
    updated, source_map, provider_errors = apply_fallback_providers(
        metrics.ticker, payload, market=market
    )
    for key, value in updated.items():
        if key in ("errors", "data_sources"):
            continue
        if hasattr(metrics, key) and getattr(metrics, key) is None and value is not None:
            setattr(metrics, key, value)

    if source_map:
        metrics.data_sources = source_map
        from value_investor.library_screen import metrics_row_is_usable

        payload = metrics.to_dict()
        if metrics_row_is_usable(payload):
            metrics.errors = []
        elif metrics.market_cap is not None or metrics.last_price is not None:
            metrics.errors = [
                error
                for error in metrics.errors
                if "no market data returned" not in str(error).lower()
                and "exchangetimezonename" not in str(error).lower()
            ]

    for error in provider_errors:
        # Keep provider errors only when nothing useful was recovered from that attempt
        # and the field set is still sparse — avoids quality penalties on successful fills.
        if source_map:
            continue
        if error and error not in metrics.errors:
            metrics.errors.append(error)


def fetch_universe(
    tickers: pd.DataFrame,
    *,
    limit: int | None = None,
) -> pd.DataFrame:
    """
    Fetch metrics for all tickers in a constituents DataFrame.

    Args:
        tickers: DataFrame with at least `ticker`; optional `name`, `sector`.
        limit: Optional cap for dry runs / development.
    """
    rows: list[dict[str, Any]] = []
    subset = tickers.head(limit) if limit else tickers

    for _, row in subset.iterrows():
        metrics = fetch_company_metrics(
            ticker=row["ticker"],
            name=row.get("name"),
            sector=row.get("sector"),
        )
        rows.append(metrics.to_dict())

    return pd.DataFrame(rows)
