"""Yahoo sector labels and chart batches for catalogue buy-tier names.

Sector and industry come from the same Yahoo ``info`` fields the library
screen stores. Each name is fetched once and cached. A failed fetch stays
``insufficient_data``. The Trading 212 venue is not the quote: when
``catalogue_home_listings.json`` is present and has resolved a home Yahoo
symbol, that symbol is the one we fetch. The file is written by the home
listing worker; this module only reads it.

Charts use ``ensure_price_charts`` and live under ``docs/data/catalogue_charts``,
not the book chart directory. The weekday close refresh runs them only after
the strategy-book budget has taken every name that was due, and only up to
``charts_per_day``.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from value_investor.catalogue_universe import (
    describe_handoff,
    iter_catalogue_buy_tier,
    load_catalogue_state,
)
from value_investor.data_library import DEFAULT_LIBRARY_ROOT
from value_investor.price_charts import chart_filename, ensure_price_charts
from value_investor.storage import read_json, write_json

DEFAULT_LABEL_CACHE = Path("docs/data/catalogue_sector_labels.json")
DEFAULT_CHART_DIR = Path("docs/data/catalogue_charts")
DEFAULT_REFRESH_POLICY = Path("docs/data/catalogue_refresh_policy.json")
HOME_LISTINGS_NAME = "catalogue_home_listings.json"
DEFAULT_LABELS_PER_DAY = 40
DEFAULT_CHARTS_PER_DAY = 40
DEFAULT_CHARTS_BACKLOG_BOOST = 80
DEFAULT_CHARTS_BACKLOG_BOOST_MIN = 500
LABEL_RETRY_DAYS = 7

SectorFetcher = Callable[[str], dict[str, str | None]]


def load_refresh_policy(path: Path = DEFAULT_REFRESH_POLICY) -> dict[str, int]:
    """Committed batch sizes. A missing file keeps the modest defaults."""
    payload: dict[str, Any] = {}
    file = Path(path)
    if file.is_file():
        try:
            loaded = read_json(file)
        except (OSError, ValueError, TypeError):
            loaded = {}
        if isinstance(loaded, dict):
            payload = loaded

    def _cap(key: str, default: int) -> int:
        try:
            value = int(default if payload.get(key) is None else payload[key])
        except (TypeError, ValueError):
            value = default
        return max(0, value)

    return {
        "sector_labels_per_day": _cap("sector_labels_per_day", DEFAULT_LABELS_PER_DAY),
        "charts_per_day": _cap("charts_per_day", DEFAULT_CHARTS_PER_DAY),
        "charts_per_day_backlog_boost": _cap(
            "charts_per_day_backlog_boost", DEFAULT_CHARTS_BACKLOG_BOOST
        ),
        "charts_backlog_boost_min": _cap(
            "charts_backlog_boost_min", DEFAULT_CHARTS_BACKLOG_BOOST_MIN
        ),
    }


def effective_catalogue_charts_per_day(
    policy: dict[str, int] | None = None,
    *,
    backlog: int,
    p1_waiting: bool,
) -> tuple[int, dict[str, Any]]:
    """Raise the chart batch only when P1 is green and the catalogue backlog is high."""
    loaded = policy or load_refresh_policy()
    base = max(0, int(loaded["charts_per_day"]))
    boost = max(base, int(loaded.get("charts_per_day_backlog_boost") or base))
    threshold = max(
        0, int(loaded.get("charts_backlog_boost_min") or DEFAULT_CHARTS_BACKLOG_BOOST_MIN)
    )
    if p1_waiting:
        return 0, {
            "base_cap": base,
            "boost_cap": boost,
            "boost_active": False,
            "yielded": True,
            "blocked_by": "strategy_book_close_refresh",
            "backlog": int(backlog),
            "effective_cap": 0,
        }
    cap = base
    boost_active = False
    if int(backlog) >= threshold and boost > base:
        cap = boost
        boost_active = True
    return cap, {
        "base_cap": base,
        "boost_cap": boost,
        "boost_active": boost_active,
        "yielded": False,
        "blocked_by": None,
        "backlog": int(backlog),
        "backlog_boost_min": threshold,
        "effective_cap": cap,
    }


def _listing_token(value: Any) -> str:
    return str(value or "").strip()


def load_resolved_home_rows(library_root: Path | None = None) -> dict[str, dict[str, str]]:
    """Resolved home-listing rows, keyed by the stored token and its upper form.

    The home-listing worker stores ``t212_ticker.strip().upper()``. A row is
    kept only when ``resolved`` is true. ``library_market`` is the held
    library market of that home listing, when the worker recorded one.
    An absent or unreadable store means nothing has been resolved yet.
    """
    root = Path(library_root) if library_root is not None else DEFAULT_LIBRARY_ROOT
    path = root / HOME_LISTINGS_NAME
    if not path.is_file():
        return {}
    try:
        payload = read_json(path)
    except (OSError, ValueError, TypeError):
        return {}
    rows = payload.get("rows") if isinstance(payload, dict) else None
    if not isinstance(rows, dict):
        return {}
    out: dict[str, dict[str, str]] = {}
    for key, row in rows.items():
        if not isinstance(row, dict) or not row.get("resolved"):
            continue
        entry: dict[str, str] = {}
        yahoo = str(row.get("home_yahoo") or "").strip()
        market = str(row.get("library_market") or "").strip()
        if yahoo:
            entry["home_yahoo"] = yahoo
        if market:
            entry["library_market"] = market
        token = _listing_token(key)
        if not token or not entry:
            continue
        out[token] = entry
        upper = token.upper()
        if upper != token:
            out[upper] = entry
    return out


def load_home_yahoo_by_t212(library_root: Path | None = None) -> dict[str, str]:
    """Resolved home Yahoo symbols, keyed by Trading 212 ticker.

    An absent or unreadable store means no home listing has been resolved yet.
    """
    return {
        key: row["home_yahoo"]
        for key, row in load_resolved_home_rows(library_root).items()
        if row.get("home_yahoo")
    }


def quote_yahoo(identity: dict[str, Any], home_by_t212: dict[str, str]) -> str:
    """Home Yahoo symbol when one is resolved, otherwise the quoted line."""
    ticker = _listing_token(identity.get("t212_ticker"))
    home = home_by_t212.get(ticker) or home_by_t212.get(ticker.upper())
    if home:
        return home
    return str(identity.get("yahoo") or identity.get("ticker") or "").strip()


def apply_home_listing(identity: dict[str, Any], rows: dict[str, dict[str, str]]) -> None:
    """Use a resolved home listing for the quote and, when useful, the sector market.

    ``library_market`` replaces the ISIN-country market only when that market
    is one the sector gate already scores. An unknown market is left alone.
    """
    ticker = _listing_token(identity.get("t212_ticker"))
    row = rows.get(ticker) or rows.get(ticker.upper()) or {}
    yahoo = str(row.get("home_yahoo") or "").strip()
    if yahoo:
        identity["quote_yahoo"] = yahoo
    market = str(row.get("library_market") or "").strip()
    if not market:
        return
    from value_investor.sector_headwind_gate import REGION_BY_MARKET

    region = REGION_BY_MARKET.get(market)
    if region is None:
        return
    identity["home_market"] = market
    identity["home_region"] = region


def catalogue_identities(library_root: Path) -> list[dict[str, Any]]:
    """In-scope handoffs with the Yahoo symbol to fetch.

    One row per research folder. Two handoffs that share a folder (the AMC.L
    pair) keep a single fetch so the cache and the chart file are not written
    twice under the same ticker.
    """
    root = Path(library_root)
    state = load_catalogue_state(root)
    home_rows = load_resolved_home_rows(root)
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for handoff in iter_catalogue_buy_tier(state, library_root=root):
        identity = describe_handoff(handoff, library_root=root)
        ticker = str(identity.get("ticker") or "").strip()
        if not ticker or ticker in seen:
            continue
        seen.add(ticker)
        apply_home_listing(identity, home_rows)
        if not identity.get("quote_yahoo"):
            identity["quote_yahoo"] = quote_yahoo(identity, {})
        out.append(identity)
    return out


def _rate_limited(exc: BaseException) -> bool:
    return "too many requests" in str(exc).lower() or type(exc).__name__ == "YFRateLimitError"


def load_sector_labels(path: Path = DEFAULT_LABEL_CACHE) -> dict[str, dict[str, Any]]:
    file = Path(path)
    if not file.is_file():
        return {}
    try:
        payload = read_json(file)
    except (OSError, ValueError, TypeError):
        return {}
    rows = payload.get("rows") if isinstance(payload, dict) else None
    if not isinstance(rows, dict):
        return {}
    return {str(key): row for key, row in rows.items() if isinstance(row, dict)}


def _label_due(row: dict[str, Any] | None, now: datetime) -> bool:
    if not row:
        return True
    if row.get("ok") and str(row.get("sector") or "").strip():
        return False
    fetched = str(row.get("fetched_at") or "")
    try:
        moment = datetime.fromisoformat(fetched.replace("Z", "+00:00"))
    except ValueError:
        return True
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return now - moment >= timedelta(days=LABEL_RETRY_DAYS)


def refresh_catalogue_sector_labels(
    library_root: Path,
    *,
    cache_path: Path = DEFAULT_LABEL_CACHE,
    cap: int | None = None,
    now: datetime | None = None,
    fetcher: SectorFetcher | None = None,
    persist: bool = True,
) -> dict[str, Any]:
    """Fetch Yahoo sector/industry for names the cache does not already hold.

    ``cap`` defaults to the committed daily batch. Pass a larger cap for a
    measurement run. A fetcher exception is a failed attempt, not a sector.
    """
    moment = now or datetime.now(UTC)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    policy_cap = load_refresh_policy()["sector_labels_per_day"]
    limit = policy_cap if cap is None else max(0, int(cap))
    # cap is the batch size. Pass a large cap for a full measurement.
    labels = load_sector_labels(cache_path)
    identities = catalogue_identities(library_root)
    due = [
        identity
        for identity in identities
        if _label_due(labels.get(str(identity.get("ticker") or "")), moment)
        and str(identity.get("quote_yahoo") or "").strip()
    ]
    take = due[:limit]
    fetch = fetcher
    if fetch is None:
        from value_investor.fetch import fetch_yahoo_sector

        fetch = fetch_yahoo_sector
    attempted = 0
    for identity in take:
        ticker = str(identity["ticker"])
        yahoo = str(identity.get("quote_yahoo") or "")
        try:
            profile = fetch(yahoo) or {}
        except Exception as exc:  # noqa: BLE001 — a failed fetch stays insufficient_data
            if _rate_limited(exc):
                # Leave this name due. Caching the miss would hide it for a week.
                break
            profile = {}
        sector = str(profile.get("sector") or "").strip() or None
        industry = str(profile.get("industry") or "").strip() or None
        labels[ticker] = {
            "ticker": ticker,
            "yahoo": yahoo,
            "sector": sector,
            "industry": industry,
            "ok": bool(sector),
            "fetched_at": moment.isoformat(),
        }
        attempted += 1
    payload = {
        "schema_version": 1,
        "generated_at": moment.isoformat(),
        "observe_only": True,
        "influences_live": False,
        "source": "yahoo info sector and industry, the same fields as the library screen",
        "rows": dict(sorted(labels.items())),
        "summary": {
            "names": len(identities),
            "cached": len(labels),
            "with_sector": sum(1 for row in labels.values() if row.get("ok")),
            "attempted": attempted,
            "still_due": max(0, len(due) - attempted),
        },
    }
    if persist:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        write_json(cache_path, payload, compact=False)
    return payload


def apply_sector_labels(
    members: list[dict[str, Any]],
    labels: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Copy a cached Yahoo sector onto each member. A miss leaves the snapshot label."""
    for member in members:
        cached = labels.get(str(member.get("ticker") or "")) or {}
        sector = str(cached.get("sector") or "").strip()
        if sector:
            member["sector"] = sector
        industry = str(cached.get("industry") or "").strip()
        if industry:
            member["industry"] = industry
        if cached.get("yahoo"):
            member["quote_yahoo"] = cached.get("yahoo")
    return members


def _chart_stale(path: Path, today: datetime) -> bool:
    """True when the chart is missing or its last close is outside the score window."""
    from value_investor.complete_names import CHART_MAX_AGE_DAYS, CHART_MIN_SESSIONS

    if not path.is_file():
        return True
    try:
        payload = read_json(path)
    except (OSError, ValueError, TypeError):
        return True
    dates = payload.get("dates") if isinstance(payload, dict) else None
    if not isinstance(dates, list) or len(dates) < CHART_MIN_SESSIONS:
        return True
    try:
        last = datetime.fromisoformat(str(dates[-1])[:10]).date()
    except ValueError:
        return True
    return (today.date() - last).days > CHART_MAX_AGE_DAYS


def plan_catalogue_charts(
    library_root: Path,
    *,
    chart_dir: Path = DEFAULT_CHART_DIR,
    cap: int | None = None,
    p1_waiting: bool = False,
    now: datetime | None = None,
    inventory_rows: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Names whose catalogue chart is missing or stale.

    When the strategy-book close refresh still has names past its budget,
    this batch is empty so that refresh keeps the Yahoo time.
    """
    moment = now or datetime.now(UTC)
    due_backlog = 0
    key_bodies = {
        str(row.get("ticker") or "") for row in inventory_rows or [] if row.get("key_filing_bodies")
    }
    due: list[dict[str, Any]] = []
    for identity in catalogue_identities(library_root):
        ticker = str(identity.get("ticker") or "")
        path = Path(chart_dir) / chart_filename(ticker)
        if not _chart_stale(path, moment):
            continue
        due.append(
            {
                "ticker": ticker,
                "name": identity.get("name") or ticker,
                "signal": identity.get("signal") or "",
                "yahoo": identity.get("quote_yahoo") or ticker,
                "key_filing_bodies": ticker in key_bodies,
            }
        )
    due.sort(key=lambda row: (0 if row["key_filing_bodies"] else 1, row["ticker"]))
    due_backlog = len(due)
    if cap is None:
        limit, cap_detail = effective_catalogue_charts_per_day(
            backlog=due_backlog,
            p1_waiting=p1_waiting,
        )
    else:
        limit = max(0, int(cap))
        cap_detail = {
            "effective_cap": limit,
            "boost_active": False,
            "yielded": bool(p1_waiting),
            "blocked_by": "strategy_book_close_refresh" if p1_waiting else None,
        }
    selected = [] if p1_waiting else due[:limit]
    return {
        "yielded": bool(p1_waiting),
        "blocked_by": "strategy_book_close_refresh" if p1_waiting else None,
        "selected": selected,
        "backlog": due_backlog,
        "daily_cap": limit,
        "cap_resolution": cap_detail,
    }


def refresh_catalogue_charts(
    library_root: Path,
    *,
    chart_dir: Path = DEFAULT_CHART_DIR,
    cap: int | None = None,
    p1_waiting: bool = False,
    now: datetime | None = None,
    inventory_rows: list[dict[str, Any]] | None = None,
    fetch: bool = True,
) -> dict[str, Any]:
    """Write the next chart batch through ``ensure_price_charts``."""
    plan = plan_catalogue_charts(
        library_root,
        chart_dir=chart_dir,
        cap=cap,
        p1_waiting=p1_waiting,
        now=now,
        inventory_rows=inventory_rows,
    )
    if not fetch or not plan["selected"]:
        plan["fetched"] = 0
        return plan
    moment = now or datetime.now(UTC)
    ensure_price_charts(
        reports=list(plan["selected"]),
        chart_dir=Path(chart_dir),
        tickers=[row["ticker"] for row in plan["selected"]],
        as_of=moment,
        fetch=True,
        market="catalogue",
        refresh_stale=False,
    )
    plan["fetched"] = len(plan["selected"])
    return plan


def p1_charts_still_waiting(plan: dict[str, Any]) -> bool:
    """True when the book close refresh left names past its budget."""
    return int(plan.get("would_refresh") or 0) > int(plan.get("budget_take") or 0)


__all__ = [
    "DEFAULT_CHART_DIR",
    "DEFAULT_LABEL_CACHE",
    "apply_sector_labels",
    "catalogue_identities",
    "effective_catalogue_charts_per_day",
    "load_home_yahoo_by_t212",
    "load_refresh_policy",
    "load_sector_labels",
    "p1_charts_still_waiting",
    "plan_catalogue_charts",
    "quote_yahoo",
    "refresh_catalogue_charts",
    "refresh_catalogue_sector_labels",
]
