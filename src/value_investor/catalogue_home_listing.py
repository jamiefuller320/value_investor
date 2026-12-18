"""Home listing for a Trading 212 line that is not the issuer's primary quote.

An ADR, a US OTC foreign ordinary, or a Xetra line of a non-German issuer is
screened on the home Yahoo symbol. The Trading 212 instrument stays the
tradable line. Price and fundamentals both come from the home symbol, so a
valuation ratio is not an ADR price over home-currency figures.

Identifiers, in order: the catalogue ISIN, the ISIN country, GLEIF
(ISIN to LEI, then that LEI's ISINs), and the library
``issuer_identifiers.json`` plus per-market overlays (Yahoo ticker to LEI or
ISIN). ``_CLOSED_MAINTENANCE_ISIN`` is the ISIN fallback. The cross-listed
name matcher is not a resolver: a shared name with a different ISIN stays
unresolved.

Each attempt is cached, including a miss and a transport failure. A miss is
not a guess. GLEIF's ``filter[isin]`` accepts a comma-separated list, but the
LEI record does not include the ISIN, so a multi-ISIN response cannot be
joined back to the names that were asked. Lookups stay one ISIN per request.
A transport failure is stored with a retry count and a next-try time, and the
caller moves on.
"""

from __future__ import annotations

import json
import logging
import re
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from value_investor.data_library import DEFAULT_LIBRARY_ROOT
from value_investor.storage import read_json, write_json
from value_investor.t212_coverage import (
    _CLOSED_MAINTENANCE_ISIN,
    HOME_ISIN_COUNTRIES,
    t212_symbol,
    t212_venue,
    yahoo_suffix,
)

logger = logging.getLogger(__name__)

HOME_LISTINGS_NAME = "catalogue_home_listings.json"
BASIS_KEYS = ("isin", "lei", "library_sibling", "manual")
GLEIF_LEI_RECORDS_URL = "https://api.gleif.org/api/v1/lei-records"
# GLEIF allows 60 requests a minute. Four failures, then the name is a miss.
HOME_LOOKUP_MAX_ATTEMPTS = 4
HOME_LOOKUP_BACKOFFS = (
    timedelta(minutes=20),
    timedelta(hours=2),
    timedelta(hours=8),
)
OPENFIGI_MAPPING_URL = "https://api.openfigi.com/v3/mapping"
OPENFIGI_SEARCH_URL = "https://api.openfigi.com/v3/search"
# Same common-stock ticker on more than one of these boards is a Yahoo
# country infix (NDA on Helsinki and Stockholm is NDA-FI.HE, not NDA.HE).
_NORDIC_INFIX: dict[str, tuple[str, str]] = {
    "FH": ("FI", ".HE"),
    "SS": ("SE", ".ST"),
    "DC": ("DK", ".CO"),
}
# LEI country to the OpenFIGI exchange codes of that country's main equity boards.
_COUNTRY_EXCH: dict[str, tuple[str, ...]] = {
    "HK": ("HK",),
    "FI": ("FH",),
    "NL": ("NA",),
    "DK": ("DC",),
    "SE": ("SS",),
    "NO": ("NO",),
    "DE": ("GR", "GY"),
    "FR": ("FP",),
    "GB": ("LN",),
    "CH": ("SW", "VX"),
    "CA": ("CT", "CV"),
    "JP": ("JT",),
    "AU": ("AU", "AT"),
    "SG": ("SP",),
    "IT": ("IM",),
    "ES": ("SM",),
    "BE": ("BB",),
    "AT": ("AV",),
    "PT": ("PL",),
    "IE": ("ID",),
    "US": ("US", "UW", "UN"),
}

# Yahoo suffix for each catalogue venue the explorer screens. CA defaults to
# the Toronto board; ``canada_board="V"`` selects TSX Venture. BB is Euronext
# Brussels (Trading 212 exchange code BB, Bloomberg Brussels), same Yahoo
# suffix as the BE venue.
VENUE_YAHOO_SUFFIX: dict[str, str] = {
    "US": "",
    "DE": ".DE",
    "LSE": ".L",
    "CA": ".TO",
    "PA": ".PA",
    "MC": ".MC",
    "SW": ".SW",
    "BE": ".BR",
    "AT": ".VI",
    "AS": ".AS",
    "PT": ".LS",
    "BB": ".BR",
}
_NEW_VENUES = frozenset({"CA", "PA", "MC", "SW", "BE", "AT", "AS", "PT", "BB"})
_VENTURE_BOARDS = frozenset({"V", "TSXV", "XTSX", "CV"})
_OTC_FOREIGN = re.compile(r"^[A-Z]{4}[YF]$")
_ISIN_RE = re.compile(r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$")

# OpenFIGI exchCode to a Yahoo suffix. US boards stay bare.
FIGI_EXCH_SUFFIX: dict[str, str] = {
    "US": "",
    "UW": "",
    "UN": "",
    "UA": "",
    "UQ": "",
    "UV": "",
    "HK": ".HK",
    "GR": ".DE",
    "GY": ".DE",
    "GF": ".DE",
    "FP": ".PA",
    "NA": ".AS",
    "BB": ".BR",
    "SM": ".MC",
    "SW": ".SW",
    "VX": ".SW",
    "AV": ".VI",
    "PL": ".LS",
    "FH": ".HE",
    "SS": ".ST",
    "DC": ".CO",
    "NO": ".OL",
    "IM": ".MI",
    "ID": ".IR",
    "LN": ".L",
    "CT": ".TO",
    "CV": ".V",
    "AU": ".AX",
    "AT": ".AX",
    "JT": ".T",
    "JP": ".T",
    "SP": ".SI",
}
_COMPOSITE_MARKETS = frozenset({"euro_depth", "euro_stoxx50"})
_NAME_STOP = frozenset(
    {
        "the",
        "and",
        "group",
        "holdings",
        "holding",
        "limited",
        "ltd",
        "plc",
        "inc",
        "corp",
        "corporation",
        "company",
        "co",
        "sa",
        "nv",
        "ag",
        "oyj",
        "abp",
        "class",
        "common",
        "stock",
        "international",
        "global",
        "technologies",
        "technology",
        "capital",
        "financial",
        "resources",
    }
)

HttpGet = Callable[[str], bytes]
HttpPost = Callable[[str, list[dict[str, Any]] | dict[str, Any]], bytes]


@dataclass
class LibraryHit:
    yahoo: str
    market: str | None
    isin: str | None
    lei: str | None
    held: bool


class IssuerIndex:
    def __init__(self) -> None:
        self.by_isin: dict[str, list[LibraryHit]] = {}
        self.by_lei: dict[str, list[LibraryHit]] = {}
        self.by_yahoo: dict[str, list[LibraryHit]] = {}

    def add(self, hit: LibraryHit) -> None:
        yahoo = hit.yahoo.strip().upper()
        if not yahoo:
            return
        hit.yahoo = yahoo
        self.by_yahoo.setdefault(yahoo, []).append(hit)
        if hit.isin:
            self.by_isin.setdefault(hit.isin, []).append(hit)
        if hit.lei:
            self.by_lei.setdefault(hit.lei, []).append(hit)


def home_listings_path(library_root: Path | None = None) -> Path:
    root = Path(library_root) if library_root is not None else DEFAULT_LIBRARY_ROOT
    return root / HOME_LISTINGS_NAME


def empty_home_listings() -> dict[str, Any]:
    return {"schema_version": 1, "updated_at": None, "rows": {}}


def load_home_listings(library_root: Path | None = None) -> dict[str, Any]:
    path = home_listings_path(library_root)
    if not path.exists():
        return empty_home_listings()
    try:
        payload = read_json(path)
    except (OSError, ValueError, TypeError):
        return empty_home_listings()
    if not isinstance(payload, dict):
        return empty_home_listings()
    rows = payload.get("rows")
    if not isinstance(rows, dict):
        rows = {}
    cleaned = {str(key).upper(): dict(row) for key, row in rows.items() if isinstance(row, dict)}
    return {
        "schema_version": 1,
        "updated_at": payload.get("updated_at"),
        "rows": cleaned,
    }


def cache_counts(payload: dict[str, Any] | None) -> dict[str, Any]:
    """Resolved and unresolved second listings, split by the identifier used."""
    rows = payload.get("rows") if isinstance(payload, dict) else None
    by_basis = {key: 0 for key in BASIS_KEYS}
    resolved = 0
    unresolved = 0
    waiting = 0
    if not isinstance(rows, dict):
        return {"resolved": 0, "unresolved": 0, "waiting": 0, "by_basis": by_basis}
    for row in rows.values():
        if not isinstance(row, dict) or not row.get("second_listing"):
            continue
        if row.get("retry"):
            waiting += 1
        elif row.get("resolved"):
            resolved += 1
            basis = str(row.get("basis") or "")
            if basis in by_basis:
                by_basis[basis] += 1
        else:
            unresolved += 1
    return {
        "resolved": resolved,
        "unresolved": unresolved,
        "waiting": waiting,
        "by_basis": by_basis,
    }


def merge_home_listings(base: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    """Union two caches. A resolved row wins over a miss. A locked row stays."""
    rows: dict[str, dict[str, Any]] = {}
    for source in (base, incoming):
        raw = source.get("rows") if isinstance(source, dict) else None
        if not isinstance(raw, dict):
            continue
        for key, row in raw.items():
            if not isinstance(row, dict):
                continue
            token = str(key).upper()
            current = rows.get(token)
            rows[token] = row if current is None else _prefer_listing_row(current, row)
    updated = max(
        str((base or {}).get("updated_at") or ""),
        str((incoming or {}).get("updated_at") or ""),
    )
    return {"schema_version": 1, "updated_at": updated or None, "rows": rows}


def merge_home_listing_files(
    base_path: Path, incoming_path: Path, dest_path: Path
) -> dict[str, Any]:
    base = _read_cache_file(base_path)
    incoming = _read_cache_file(incoming_path)
    merged = merge_home_listings(base, incoming)
    dest = Path(dest_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    write_json(dest, merged, compact=False)
    return merged


def _read_cache_file(path: Path) -> dict[str, Any]:
    file = Path(path)
    if not file.exists():
        return empty_home_listings()
    try:
        payload = read_json(file)
    except (OSError, ValueError, TypeError):
        return empty_home_listings()
    if not isinstance(payload, dict):
        return empty_home_listings()
    return payload


def _prefer_listing_row(current: dict[str, Any], other: dict[str, Any]) -> dict[str, Any]:
    if current.get("locked") and not other.get("locked"):
        return current
    if other.get("locked") and not current.get("locked"):
        return other
    if other.get("resolved") and not current.get("resolved"):
        winner, loser = other, current
    elif current.get("resolved") and not other.get("resolved"):
        winner, loser = current, other
    elif _finished_miss(current) and other.get("retry"):
        return current
    elif _finished_miss(other) and current.get("retry"):
        return other
    else:
        other_at = str(other.get("at") or "")
        current_at = str(current.get("at") or "")
        winner, loser = (other, current) if other_at >= current_at else (current, other)
        if winner.get("retry") and loser.get("retry"):
            winner_count = int(winner.get("retry_count") or 0)
            loser_count = int(loser.get("retry_count") or 0)
            if loser_count > winner_count:
                winner, loser = loser, winner
    merged = dict(loser)
    merged.update({key: value for key, value in winner.items() if value is not None})
    if loser.get("canada_board") and not merged.get("canada_board"):
        merged["canada_board"] = loser["canada_board"]
    return merged


def quoted_yahoo_symbol(
    t212_ticker: str,
    short_name: str | None = None,
    *,
    canada_board: str | None = None,
) -> str | None:
    """Yahoo symbol of the quoted Trading 212 line, including the venue suffix."""
    venue = t212_venue(t212_ticker)
    symbol = t212_symbol(t212_ticker)
    if not venue or not symbol or venue not in VENUE_YAHOO_SUFFIX:
        return None
    root = _listing_root(venue, symbol, short_name)
    if venue == "CA":
        board = str(canada_board or "").upper()
        suffix = ".V" if board in _VENTURE_BOARDS else ".TO"
        return f"{root}{suffix}"
    suffix = VENUE_YAHOO_SUFFIX[venue]
    if not suffix:
        return root
    return f"{root}{suffix}"


def _listing_root(venue: str, symbol: str, short_name: str | None) -> str:
    """Prefer the venue short name on the new venues when it differs.

    Trading 212's ticker prefix is often an internal id (``FLUIes_EQ`` is
    Fluidra, short name ``FDR``). US, Xetra, and LSE keep the prefix the
    walk already screened.
    """
    if venue not in _NEW_VENUES:
        return symbol
    short = re.sub(r"[^A-Za-z0-9./-]", "", str(short_name or "")).upper().replace("/", "-")
    if short and short != symbol:
        return short.replace(".", "-")
    return symbol.replace(".", "-")


def is_second_listing(venue: str | None, symbol: str | None, isin: str | None) -> bool:
    """True when this quoted line is not the issuer's primary listing.

    A five-letter US ticker ending in Y or F is an OTC ADR or foreign
    ordinary even when the ADR's own ISIN is American. Any other line is a
    second listing when the ISIN country is outside the venue's home set.
    A missing ISIN is not treated as foreign.
    """
    if not venue:
        return False
    if venue == "US" and _OTC_FOREIGN.match(str(symbol or "").upper()):
        return True
    country = _isin_country(isin)
    if not country:
        return False
    home = _venue_home_countries(venue)
    if not home:
        return False
    return country not in home


def _venue_home_countries(venue: str) -> frozenset[str]:
    suffix = VENUE_YAHOO_SUFFIX.get(venue)
    if suffix is None:
        return frozenset()
    return HOME_ISIN_COUNTRIES.get(suffix, frozenset())


def _isin_country(isin: str | None) -> str | None:
    text = _normalize_isin(isin)
    if not text:
        return None
    return text[:2]


def _normalize_isin(isin: str | None) -> str | None:
    text = re.sub(r"[^A-Z0-9]", "", str(isin or "").upper())
    if _ISIN_RE.match(text):
        return text
    return None


def _name_tokens(value: str | None) -> set[str]:
    words = re.findall(r"[a-z0-9]+", str(value or "").lower())
    return {word for word in words if len(word) >= 3 and word not in _NAME_STOP}


def names_share_token(left: str | None, right: str | None) -> bool:
    one, two = _name_tokens(left), _name_tokens(right)
    if not one or not two:
        return False
    return bool(one & two)


def listing_retry_waiting(row: dict[str, Any] | None, *, now: datetime | None = None) -> bool:
    """True when a cached transport failure is still inside its backoff."""
    if not isinstance(row, dict) or not row.get("retry"):
        return False
    due = _parse_time(row.get("next_try_at"))
    if due is None:
        return False
    moment = now or datetime.now(UTC)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment < due


def resolve_home_listing(
    instrument: dict[str, Any],
    *,
    library_root: Path | None = None,
    http_get: HttpGet | None = None,
    http_post: HttpPost | None = None,
    use_network: bool = True,
    persist: bool = True,
    index: IssuerIndex | None = None,
    listings: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """Resolve a second listing. ``None`` when the quoted line is already home.

    A transport failure is cached with ``retry``, ``retry_count`` and
    ``next_try_at``. The caller skips that name until the time arrives and
    tries the next candidate. After ``HOME_LOOKUP_MAX_ATTEMPTS`` the name is
    a cached miss. A cached miss stays unresolved.
    """
    ticker = str(instrument.get("ticker") or "").strip()
    venue = t212_venue(ticker)
    symbol = t212_symbol(ticker)
    isin = _normalize_isin(instrument.get("isin"))
    if not is_second_listing(venue, symbol, isin):
        return None
    root = Path(library_root) if library_root is not None else DEFAULT_LIBRARY_ROOT
    moment = now or datetime.now(UTC)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    cached = _cached_row(root, ticker, listings)
    if cached is not None and "resolved" in cached and not cached.get("retry"):
        return cached
    if listing_retry_waiting(cached, now=moment):
        return dict(cached)
    quoted = quoted_yahoo_symbol(
        ticker,
        instrument.get("shortName"),
        canada_board=instrument.get("canada_board"),
    )
    name = str(instrument.get("name") or instrument.get("shortName") or "")
    issuer_index = index if index is not None else load_issuer_index(root)
    try:
        row = _resolve_uncached(
            ticker=ticker,
            venue=venue or "",
            isin=isin,
            quoted=quoted,
            name=name,
            index=issuer_index,
            http_get=http_get,
            http_post=http_post,
            use_network=use_network,
        )
    except _LookupFailed as exc:
        return _persist_retry(
            root,
            cached,
            ticker=ticker,
            isin=isin,
            quoted=quoted,
            error=str(exc),
            retry_after=exc.retry_after,
            now=moment,
            persist=persist,
            listings=listings,
        )
    row["at"] = moment.isoformat()
    if persist:
        _store_row(root, row, listings)
    return row


def load_issuer_index(library_root: Path | None = None) -> IssuerIndex:
    """Yahoo ticker, ISIN, and LEI from the library overlays and identifier file."""
    root = Path(library_root) if library_root is not None else DEFAULT_LIBRARY_ROOT
    index = IssuerIndex()
    _add_identifier_file(index, root / "issuer_identifiers.json")
    folder = root / "t212_coverage" / "by_market"
    if folder.exists():
        for path in sorted(folder.glob("*.json")):
            _add_overlay(index, path)
    for yahoo, isin in _CLOSED_MAINTENANCE_ISIN.items():
        normalized = _normalize_isin(isin)
        if not normalized:
            continue
        index.add(
            LibraryHit(
                yahoo=str(yahoo).upper(),
                market=None,
                isin=normalized,
                lei=None,
                held=False,
            )
        )
    return index


def canada_board_for(
    instrument: dict[str, Any],
    *,
    library_root: Path | None = None,
    http_post: HttpPost | None = None,
    use_network: bool = True,
    persist: bool = True,
) -> str | None:
    """``V`` for TSX Venture, ``TO`` for Toronto, from the ISIN when it is known.

    A miss leaves the board unset so the quoted symbol stays on ``.TO``.
    """
    ticker = str(instrument.get("ticker") or "").strip()
    if t212_venue(ticker) != "CA":
        return None
    root = Path(library_root) if library_root is not None else DEFAULT_LIBRARY_ROOT
    cached = _cached_row(root, ticker)
    if cached is not None and cached.get("canada_board"):
        return str(cached["canada_board"])
    isin = _normalize_isin(instrument.get("isin"))
    if not isin or not use_network:
        return None
    try:
        listings = figi_listings_for_isin(isin, http_post=http_post)
    except _LookupFailed:
        return None
    boards = set()
    for row in listings:
        suffix = FIGI_EXCH_SUFFIX.get(str(row.get("exchCode") or "").upper())
        if suffix == ".V":
            boards.add("V")
        elif suffix == ".TO":
            boards.add("TO")
    if not boards:
        return None
    board = "V" if boards == {"V"} else "TO"
    if persist:
        _store_canada_board(root, ticker, board)
    return board


def library_filings_index(library_root: Path, yahoo: str) -> Path | None:
    """Existing filings index for a library ticker. Does not copy bodies."""
    token = str(yahoo or "").strip().upper()
    if not token:
        return None
    root = Path(library_root)
    markets = root / "markets"
    if markets.exists():
        for market_dir in sorted(path for path in markets.iterdir() if path.is_dir()):
            candidate = market_dir / "screen" / "research" / token
            candidate = candidate / "sources" / "filings" / "filings_index.json"
            if candidate.is_file():
                return candidate
    live = root.parent / "research" / token / "sources" / "filings" / "filings_index.json"
    if live.is_file():
        return live
    return None


def filings_summary_from_index(path: Path) -> dict[str, Any]:
    try:
        payload = read_json(path)
    except (OSError, ValueError, TypeError):
        return {"total": 0, "with_body": 0}
    if not isinstance(payload, dict):
        return {"total": 0, "with_body": 0}
    summary = payload.get("summary")
    if isinstance(summary, dict):
        return dict(summary)
    filings = payload.get("filings")
    if not isinstance(filings, list):
        return {"total": 0, "with_body": 0}
    rows = [row for row in filings if isinstance(row, dict)]
    return {
        "total": len(rows),
        "with_body": sum(1 for row in rows if row.get("has_body")),
    }


def filing_rows_from_index(path: Path, *, limit: int = 4) -> list[dict[str, Any]]:
    """Slim index rows for the screen record. Does not download a body."""
    try:
        payload = read_json(path)
    except (OSError, ValueError, TypeError):
        return []
    if not isinstance(payload, dict):
        return []
    filings = payload.get("filings")
    if not isinstance(filings, list):
        return []
    slim: list[dict[str, Any]] = []
    for row in filings:
        if not isinstance(row, dict):
            continue
        slim.append(
            {
                "title": row.get("title") or row.get("name"),
                "date": row.get("date") or row.get("published") or row.get("period_end"),
                "url": row.get("url") or row.get("document_url"),
                "has_body": bool(row.get("has_body") or row.get("body")),
            }
        )
        if len(slim) >= limit:
            break
    return slim


def _cached_row(
    library_root: Path,
    ticker: str,
    listings: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    token = ticker.strip().upper()
    if not token:
        return None
    payload = listings if listings is not None else load_home_listings(library_root)
    row = (payload.get("rows") or {}).get(token)
    if not isinstance(row, dict):
        return None
    if "second_listing" not in row and "resolved" not in row:
        return None
    return dict(row)


def _store_row(
    library_root: Path,
    row: dict[str, Any],
    listings: dict[str, Any] | None = None,
) -> None:
    token = str(row.get("t212_ticker") or "").strip().upper()
    if not token:
        return
    payload = listings if listings is not None else load_home_listings(library_root)
    rows = dict(payload.get("rows") or {})
    current = rows.get(token)
    stored = dict(row)
    stored.pop("attempted", None)
    if isinstance(current, dict):
        stored = _prefer_listing_row(current, stored)
    rows[token] = stored
    payload["rows"] = rows
    payload["updated_at"] = stored.get("at") or datetime.now(UTC).isoformat()
    path = home_listings_path(library_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, payload, compact=False)


def _finished_miss(row: dict[str, Any]) -> bool:
    return bool(
        row.get("second_listing")
        and "resolved" in row
        and not row.get("resolved")
        and not row.get("retry")
    )


def _parse_time(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed


def _retry_after_seconds(exc: urllib.error.HTTPError) -> float | None:
    headers = getattr(exc, "headers", None)
    raw = headers.get("Retry-After") if headers is not None else None
    if raw is None:
        return None
    try:
        seconds = float(str(raw).strip())
    except (TypeError, ValueError):
        return None
    if seconds < 0:
        return None
    return seconds


def _persist_retry(
    library_root: Path,
    cached: dict[str, Any] | None,
    *,
    ticker: str,
    isin: str | None,
    quoted: str | None,
    error: str,
    retry_after: float | None,
    now: datetime,
    persist: bool,
    listings: dict[str, Any] | None,
) -> dict[str, Any]:
    prior = int((cached or {}).get("retry_count") or 0)
    attempt = prior + 1
    note = error.strip()[:200]
    row: dict[str, Any] = {
        "t212_ticker": ticker,
        "second_listing": True,
        "resolved": False,
        "isin": isin,
        "quoted_yahoo": quoted,
        "basis": None,
        "home_yahoo": None,
        "retry_count": attempt,
        "last_error": note or "lookup failed",
        "at": now.isoformat(),
    }
    if attempt >= HOME_LOOKUP_MAX_ATTEMPTS:
        row["retry"] = False
        logger.warning(
            "home listing lookup gave up on %s after %s attempts: %s",
            ticker,
            attempt,
            row["last_error"],
        )
    else:
        delay = HOME_LOOKUP_BACKOFFS[min(attempt - 1, len(HOME_LOOKUP_BACKOFFS) - 1)]
        if retry_after is not None:
            delay = max(delay, timedelta(seconds=min(retry_after, 24 * 60 * 60)))
        row["retry"] = True
        row["next_try_at"] = (now + delay).isoformat()
        row["attempted"] = True
        logger.warning(
            "home listing lookup failed for %s (attempt %s, next try %s): %s",
            ticker,
            attempt,
            row["next_try_at"],
            row["last_error"],
        )
    if persist:
        _store_row(library_root, row, listings)
    return row


def _store_canada_board(library_root: Path, ticker: str, board: str) -> None:
    token = ticker.strip().upper()
    payload = load_home_listings(library_root)
    rows = dict(payload.get("rows") or {})
    current = dict(rows.get(token) or {})
    if current.get("locked"):
        return
    current.setdefault("t212_ticker", token)
    current.setdefault("second_listing", False)
    current["canada_board"] = board
    rows[token] = current
    payload["rows"] = rows
    payload["updated_at"] = datetime.now(UTC).isoformat()
    path = home_listings_path(library_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, payload, compact=False)


def _resolve_uncached(
    *,
    ticker: str,
    venue: str,
    isin: str | None,
    quoted: str | None,
    name: str,
    index: IssuerIndex,
    http_get: HttpGet | None,
    http_post: HttpPost | None,
    use_network: bool,
) -> dict[str, Any]:
    base = {
        "t212_ticker": ticker,
        "second_listing": True,
        "resolved": False,
        "basis": None,
        "isin": isin,
        "lei": None,
        "quoted_yahoo": quoted,
        "home_yahoo": None,
        "library_market": None,
        "library_ticker": None,
        "screen_line": quoted,
    }
    if isin:
        home_country = _isin_country(isin)
        held = _choose_hits(
            [hit for hit in index.by_isin.get(isin, []) if hit.held],
            home_country=home_country,
            quoted=quoted,
            require_country=True,
        )
        if held is not None:
            return _resolved(base, held.yahoo, basis="library_sibling", index=index, lei=held.lei)
        # An OTC ADR's own ISIN is American, so a FIGI hit on it is the ADR.
        # The foreign home comes from the LEI. A foreign ISIN (Xetra of a
        # Finnish share, a US line of a Canadian issuer) is the share itself.
        isin_is_foreign = bool(home_country and home_country not in _venue_home_countries(venue))
        if use_network and isin_is_foreign:
            figi_home = _home_from_figi(
                isin,
                home_country=home_country,
                quoted=quoted,
                http_post=http_post,
            )
            if figi_home:
                return _resolved(base, figi_home, basis="isin", index=index)
        closed = _closed_list_yahoo(isin, quoted=quoted, home_country=_isin_country(isin))
        if closed:
            return _resolved(base, closed, basis="isin", index=index)
        lei_row = _resolve_via_lei(
            base,
            isin=isin,
            name=name,
            quoted=quoted,
            index=index,
            http_get=http_get,
            http_post=http_post,
            use_network=use_network,
        )
        if lei_row is not None:
            return lei_row
        mismatched = _choose_hits(
            [hit for hit in index.by_isin.get(isin, []) if hit.held],
            home_country=_isin_country(isin),
            quoted=quoted,
            require_country=False,
        )
        if mismatched is not None:
            return _resolved(
                base,
                mismatched.yahoo,
                basis="library_sibling",
                index=index,
                lei=mismatched.lei,
            )
    elif use_network:
        # OTC line with no usable ISIN cannot be joined. Leave it unresolved.
        pass
    return base


def _resolve_via_lei(
    base: dict[str, Any],
    *,
    isin: str,
    name: str,
    quoted: str | None,
    index: IssuerIndex,
    http_get: HttpGet | None,
    http_post: HttpPost | None,
    use_network: bool,
) -> dict[str, Any] | None:
    if not use_network:
        return None
    found = gleif_lei_for_isin(isin, http_get=http_get)
    if not found:
        return None
    if not names_share_token(name, found.get("lei_name")):
        return None
    lei = str(found.get("lei") or "")
    country = str(found.get("lei_country") or "").upper()
    base["lei"] = lei
    held = _choose_hits(
        index.by_lei.get(lei, []),
        home_country=country or None,
        quoted=quoted,
        require_country=bool(country),
    )
    if held is not None:
        return _resolved(base, held.yahoo, basis="lei", index=index, lei=lei)
    if not country:
        return None
    yahoos: list[str] = []
    for other in gleif_isins_for_lei(lei, http_get=http_get):
        if other == isin or other[:2] != country:
            continue
        sibling = _choose_hits(
            [hit for hit in index.by_isin.get(other, []) if hit.held],
            home_country=country,
            quoted=quoted,
            require_country=False,
        )
        if sibling is not None:
            yahoos.append(sibling.yahoo)
            continue
        figi_home = _home_from_figi(
            other,
            home_country=country,
            quoted=quoted,
            http_post=http_post,
        )
        if figi_home:
            yahoos.append(figi_home)
    unique = {item.upper() for item in yahoos}
    if len(unique) == 1:
        return _resolved(base, yahoos[0], basis="lei", index=index, lei=lei)
    if len(unique) > 1:
        return None
    searched = _search_home_equity(
        str(found.get("lei_name") or ""),
        country,
        quoted=quoted,
        http_post=http_post,
    )
    if searched:
        return _resolved(base, searched, basis="lei", index=index, lei=lei)
    return None


def _resolved(
    base: dict[str, Any],
    home_yahoo: str,
    *,
    basis: str,
    index: IssuerIndex,
    lei: str | None = None,
) -> dict[str, Any]:
    yahoo = home_yahoo.strip().upper()
    row = dict(base)
    row["resolved"] = True
    row["basis"] = basis
    row["home_yahoo"] = yahoo
    row["screen_line"] = yahoo
    if lei:
        row["lei"] = lei
    held = _prefer_hit(index.by_yahoo.get(yahoo, []))
    if held is not None and held.held:
        row["library_ticker"] = held.yahoo
        row["library_market"] = held.market
    return row


def _closed_list_yahoo(isin: str, *, quoted: str | None, home_country: str | None) -> str | None:
    hits = [
        ticker for ticker, listed in _CLOSED_MAINTENANCE_ISIN.items() if str(listed).upper() == isin
    ]
    if len(hits) != 1:
        return None
    yahoo = str(hits[0]).upper()
    if quoted and yahoo == quoted.upper():
        return None
    if home_country and not _suffix_agrees(yahoo, home_country):
        return None
    return yahoo


def _home_from_figi(
    isin: str,
    *,
    home_country: str | None,
    quoted: str | None,
    http_post: HttpPost | None,
) -> str | None:
    if not home_country:
        return None
    listings = figi_listings_for_isin(isin, http_post=http_post)
    return pick_figi_yahoo(listings, home_country=home_country, quoted=quoted)


def pick_figi_yahoo(
    listings: list[dict[str, Any]],
    *,
    home_country: str,
    quoted: str | None = None,
) -> str | None:
    """One home-country equity, or None when the listings disagree or are absent."""
    clashes = _nordic_clash_tickers(listings)
    yahoos: list[str] = []
    for row in listings:
        if not isinstance(row, dict):
            continue
        if not _figi_equity(row):
            continue
        yahoo = _nordic_yahoo(row, clashes) or yahoo_from_figi(row)
        if not yahoo:
            continue
        if not _suffix_agrees(yahoo, home_country):
            continue
        if quoted and yahoo.upper() == quoted.upper():
            continue
        yahoos.append(yahoo.upper())
    return _one_yahoo(yahoos)


def _nordic_clash_tickers(listings: list[dict[str, Any]]) -> set[str]:
    """Tickers that are the same common stock on more than one Nordic board."""
    boards: dict[str, set[str]] = {}
    for row in listings:
        if not isinstance(row, dict) or not _figi_equity(row):
            continue
        exch = str(row.get("exchCode") or "").upper()
        if exch not in _NORDIC_INFIX:
            continue
        ticker = _figi_ticker(row)
        if not ticker:
            continue
        boards.setdefault(ticker, set()).add(exch)
    return {ticker for ticker, exchs in boards.items() if len(exchs) > 1}


def _nordic_yahoo(row: dict[str, Any], clashes: set[str]) -> str | None:
    exch = str(row.get("exchCode") or "").upper()
    infix = _NORDIC_INFIX.get(exch)
    ticker = _figi_ticker(row)
    if infix is None or not ticker or ticker not in clashes:
        return None
    country, suffix = infix
    return f"{ticker}-{country}{suffix}"


def _figi_ticker(row: dict[str, Any]) -> str:
    ticker = str(row.get("ticker") or "").upper().replace("/", "-").replace(".", "-")
    return re.sub(r"[^A-Z0-9-]", "", ticker)


def _one_yahoo(yahoos: list[str]) -> str | None:
    """One symbol. An 8-prefixed Hong Kong counter is the same line as the HKD share."""
    unique = list(dict.fromkeys(item.upper() for item in yahoos if item))
    hk = [item for item in unique if item.endswith(".HK")]
    rest = [item for item in unique if not item.endswith(".HK")]
    if hk:
        primary = [item for item in hk if not _hk_dual_counter(item)]
        duals = [item for item in hk if _hk_dual_counter(item)]
        if len(primary) == 1 and all(_hk_dual_of(item) == primary[0] for item in duals):
            hk = primary
        elif len(hk) != 1:
            return None
    chosen = rest + hk
    if len(chosen) == 1:
        return chosen[0]
    return None


def _hk_dual_counter(yahoo: str) -> bool:
    epic = yahoo[: -len(".HK")] if yahoo.endswith(".HK") else yahoo
    return epic.isdigit() and epic.startswith("8") and len(epic) == 5


def _hk_dual_of(yahoo: str) -> str | None:
    if not _hk_dual_counter(yahoo):
        return None
    epic = yahoo[: -len(".HK")]
    return f"{int(epic[1:]):04d}.HK"


def yahoo_from_figi(row: dict[str, Any]) -> str | None:
    exch = str(row.get("exchCode") or "").upper()
    if exch not in FIGI_EXCH_SUFFIX:
        return None
    ticker = str(row.get("ticker") or "").upper().replace("/", "-").replace(".", "-")
    ticker = re.sub(r"[^A-Z0-9-]", "", ticker)
    if not ticker:
        return None
    suffix = FIGI_EXCH_SUFFIX[exch]
    if suffix == ".HK" and ticker.isdigit():
        ticker = f"{int(ticker):04d}"
    if not suffix:
        return ticker
    if ticker.endswith(suffix):
        return ticker
    return f"{ticker}{suffix}"


def _figi_equity(row: dict[str, Any]) -> bool:
    sector = str(row.get("marketSector") or "").lower()
    kind = str(row.get("securityType2") or row.get("securityType") or "").lower()
    if sector and sector != "equity":
        return False
    if kind and "stock" not in kind and "equity" not in kind:
        return False
    return True


def _search_query(legal_name: str) -> str:
    words = re.findall(r"[A-Za-z0-9]+", legal_name)
    kept = [word for word in words if len(word) >= 3 and word.lower() not in _NAME_STOP]
    return " ".join(kept[:6])


def _search_home_equity(
    legal_name: str,
    country: str,
    *,
    quoted: str | None,
    http_post: HttpPost | None,
) -> str | None:
    """One common stock on the LEI's home exchange.

    The LEI already came from the instrument ISIN and the legal name already
    shares a token with the catalogue name. A search that returns two
    different shares stays unresolved.
    """
    query = _search_query(legal_name)
    exchanges = _COUNTRY_EXCH.get(country)
    if not query or not exchanges:
        return None
    found: list[str] = []
    for exch in exchanges:
        for row in figi_search(query, exch, http_post=http_post):
            if not _figi_equity(row):
                continue
            row = {**row, "exchCode": row.get("exchCode") or exch}
            yahoo = yahoo_from_figi(row)
            if not yahoo or not _suffix_agrees(yahoo, country):
                continue
            if quoted and yahoo.upper() == quoted.upper():
                continue
            found.append(yahoo)
    return _one_yahoo(found)


def figi_search(
    query: str, exch_code: str, *, http_post: HttpPost | None = None
) -> list[dict[str, Any]]:
    poster = http_post or _default_post
    body = {"query": query, "exchCode": exch_code, "securityType": "Common Stock"}
    try:
        raw = poster(OPENFIGI_SEARCH_URL, body)
    except _LookupFailed:
        raise
    except (OSError, TimeoutError, ValueError, TypeError) as exc:
        raise _LookupFailed(str(exc)) from exc
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise _LookupFailed(str(exc)) from exc
    if isinstance(payload, dict) and payload.get("error"):
        return []
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list):
        return []
    return [row for row in data if isinstance(row, dict)]


def figi_listings_for_isin(isin: str, *, http_post: HttpPost | None = None) -> list[dict[str, Any]]:
    poster = http_post or _default_post
    try:
        raw = poster(OPENFIGI_MAPPING_URL, [{"idType": "ID_ISIN", "idValue": isin}])
    except _LookupFailed:
        raise
    except (OSError, TimeoutError, ValueError, TypeError) as exc:
        raise _LookupFailed(str(exc)) from exc
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise _LookupFailed(str(exc)) from exc
    if not isinstance(payload, list) or not payload:
        return []
    first = payload[0]
    if not isinstance(first, dict):
        return []
    if first.get("error"):
        return []
    data = first.get("data")
    if not isinstance(data, list):
        return []
    return [row for row in data if isinstance(row, dict)]


def gleif_lei_for_isin(isin: str, *, http_get: HttpGet | None = None) -> dict[str, str] | None:
    """One ISIN. ``filter[isin]`` accepts a comma list, but the record has no ISIN.

    A multi-ISIN response cannot be joined back to the names that were asked,
    and the relationship endpoints that would carry the ISIN return 404.
    """
    getter = http_get or _default_get
    url = f"{GLEIF_LEI_RECORDS_URL}?filter[isin]={isin}&page[size]=1"
    payload = _get_json(getter, url)
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list) or not data:
        return None
    record = data[0]
    if not isinstance(record, dict):
        return None
    lei = str(record.get("id") or "").strip().upper()
    if not lei:
        return None
    attributes = record.get("attributes") if isinstance(record.get("attributes"), dict) else {}
    entity = attributes.get("entity") if isinstance(attributes.get("entity"), dict) else {}
    legal = entity.get("legalName") if isinstance(entity.get("legalName"), dict) else {}
    name = str(legal.get("name") or "").strip()
    country = ""
    for field in ("legalAddress", "headquartersAddress"):
        addr = entity.get(field)
        if isinstance(addr, dict) and addr.get("country"):
            country = str(addr.get("country") or "").strip().upper()
            break
    return {"lei": lei, "lei_name": name, "lei_country": country}


def gleif_isins_for_lei(lei: str, *, http_get: HttpGet | None = None) -> list[str]:
    getter = http_get or _default_get
    url = f"{GLEIF_LEI_RECORDS_URL}/{lei}/isins?page[size]=50"
    payload = _get_json(getter, url)
    found: list[str] = []
    data = payload.get("data") if isinstance(payload, dict) else None
    records: list[Any]
    if isinstance(data, list):
        records = data
    elif isinstance(data, dict):
        records = [data]
    else:
        records = []
    for record in records:
        if not isinstance(record, dict):
            continue
        attributes = record.get("attributes") if isinstance(record.get("attributes"), dict) else {}
        values = attributes.get("isin")
        if isinstance(values, str):
            values = [values]
        if not isinstance(values, list):
            single = attributes.get("isin")
            values = [single] if isinstance(single, str) else []
        for value in values:
            normalized = _normalize_isin(str(value))
            if normalized and normalized not in found:
                found.append(normalized)
    return found


def _get_json(getter: HttpGet, url: str) -> dict[str, Any]:
    try:
        raw = getter(url)
    except _LookupFailed:
        raise
    except (OSError, TimeoutError, ValueError, TypeError) as exc:
        raise _LookupFailed(str(exc)) from exc
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise _LookupFailed(str(exc)) from exc
    return payload if isinstance(payload, dict) else {}


class _LookupFailed(Exception):
    """A transport failure. The listing is cached with a backoff."""

    def __init__(self, message: str, *, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


def _default_get(url: str) -> bytes:
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.api+json, application/json",
            "User-Agent": "value-investor-catalogue/1.0",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.read()
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return b"{}"
        if exc.code >= 500 or exc.code == 429:
            raise _LookupFailed(
                f"HTTP {exc.code}",
                retry_after=_retry_after_seconds(exc),
            ) from exc
        return b"{}"
    except urllib.error.URLError as exc:
        raise _LookupFailed(str(exc.reason)) from exc


def _default_post(url: str, body: list[dict[str, Any]] | dict[str, Any]) -> bytes:
    data = json.dumps(body).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "value-investor-catalogue/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.read()
    except urllib.error.HTTPError as exc:
        if exc.code >= 500 or exc.code == 429:
            raise _LookupFailed(
                f"HTTP {exc.code}",
                retry_after=_retry_after_seconds(exc),
            ) from exc
        return b"[{}]"
    except urllib.error.URLError as exc:
        raise _LookupFailed(str(exc.reason)) from exc


def _choose_hits(
    hits: list[LibraryHit],
    *,
    home_country: str | None,
    quoted: str | None,
    require_country: bool,
) -> LibraryHit | None:
    pool = [
        hit for hit in hits if hit.yahoo and (not quoted or hit.yahoo.upper() != quoted.upper())
    ]
    if require_country and home_country:
        pool = [hit for hit in pool if _suffix_agrees(hit.yahoo, home_country)]
    by_yahoo: dict[str, LibraryHit] = {}
    for hit in pool:
        current = by_yahoo.get(hit.yahoo)
        if current is None or _hit_rank(hit) > _hit_rank(current):
            by_yahoo[hit.yahoo] = hit
    if len(by_yahoo) != 1:
        return None
    return next(iter(by_yahoo.values()))


# Suffixes the catalogue can resolve that are not in the cross-list home map.
# ``.V`` is the same country as ``.TO``. Copenhagen, Oslo, and Tokyo are common
# homes of a Xetra or OTC line.
_EXTRA_SUFFIX_COUNTRIES: dict[str, frozenset[str]] = {
    ".CO": frozenset({"DK"}),
    ".OL": frozenset({"NO"}),
    ".V": frozenset({"CA"}),
    ".T": frozenset({"JP"}),
}


def _suffix_agrees(yahoo: str, home_country: str) -> bool:
    suffix = yahoo_suffix(yahoo)
    countries = HOME_ISIN_COUNTRIES.get(suffix) or _EXTRA_SUFFIX_COUNTRIES.get(suffix, frozenset())
    return home_country in countries


def _hit_rank(hit: LibraryHit) -> tuple[int, int]:
    specific = 1 if hit.market and hit.market not in _COMPOSITE_MARKETS else 0
    return (1 if hit.held else 0, specific)


def _prefer_hit(hits: list[LibraryHit]) -> LibraryHit | None:
    held = [hit for hit in hits if hit.held]
    pool = held or list(hits)
    if not pool:
        return None
    return max(pool, key=_hit_rank)


def _add_identifier_file(index: IssuerIndex, path: Path) -> None:
    if not path.exists():
        return
    try:
        payload = read_json(path)
    except (OSError, ValueError, TypeError):
        return
    issuers = payload.get("issuers") if isinstance(payload, dict) else None
    if not isinstance(issuers, dict):
        return
    for key, row in issuers.items():
        if not isinstance(row, dict):
            continue
        index.add(
            LibraryHit(
                yahoo=str(key).upper(),
                market=None,
                isin=_normalize_isin(row.get("isin")),
                lei=str(row.get("lei") or "").strip().upper() or None,
                held=True,
            )
        )


def _add_overlay(index: IssuerIndex, path: Path) -> None:
    try:
        payload = read_json(path)
    except (OSError, ValueError, TypeError):
        return
    if not isinstance(payload, dict):
        return
    market = str(payload.get("market") or path.stem)
    rows = payload.get("rows")
    if not isinstance(rows, list):
        return
    for row in rows:
        if not isinstance(row, dict):
            continue
        yahoo = str(row.get("ticker") or "").strip().upper()
        if not yahoo:
            continue
        isin = _normalize_isin(row.get("isin") or row.get("t212_isin"))
        index.add(LibraryHit(yahoo=yahoo, market=market, isin=isin, lei=None, held=True))
