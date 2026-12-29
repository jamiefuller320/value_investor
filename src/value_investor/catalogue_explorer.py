"""Trading 212 catalogue walk for the two spare slots.

After the seated backlog has nothing left to fetch, stream 1 screens the next
STOCK the library does not already hold, commits, and takes another, until the
job must stop so that commit can finish. Venue order is US, then Xetra (DE),
then LSE, then CA, Paris, Madrid, SIX, Brussels (BE and BB), Vienna, Amsterdam,
and Lisbon. Stream 2 does not take catalogue names. It ingests the buy queue one
name at a time and commits each one. An empty queue exits.

Each new row stores the ticker, venue, total seconds, screen seconds, signal,
and outcome on ``docs/data/library/catalogue_explorer.json``. A buy or strong
buy is queued. The research ingest is stream 2's handoff, not part of the
screen. Both lanes reload that file before they write, and a push merges the
two copies, so a handoff commit does not wipe the cursor and a screen commit
does not wipe a finished ingest.

This module does not add a third screener, and it does not add the name to an
index or an investment book. Held overlay rows are skipped. A miss is still
marked completed so the cursor cannot sit on the same line.

After a slot has looked at its seated books, ``work_catalogue_buy_toward_parity``
keeps fetching filing bodies for queued buy and strong_buy names until the
name is at filing parity, the pass adds no bodies, or the window ends. The
slot remembers the name it stopped on so the next run does not start again at
the first open ticker.

A cursor saved before the venue-market quote (``cursor_epoch`` below
``CURSOR_EPOCH``) is cleared on the next screen or handoff. Those rows were
scored on the wrong Yahoo symbol. A later merge keeps the new epoch and does
not union the old names back.

A second listing (an OTC ADR, or a line whose ISIN country is not the venue's)
is screened on the home Yahoo symbol. Names already scored ``insufficient_data``,
or a buy-tier name with no filings, are queued again once that home listing
resolves. Rows that already scored on a usable line stay on the cursor.
"""

from __future__ import annotations

import gzip
import json
import re
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from value_investor.catalogue_home_listing import quoted_yahoo_symbol
from value_investor.data_library import DEFAULT_LIBRARY_ROOT
from value_investor.storage import read_json, write_json
from value_investor.t212_coverage import (
    T212_LOWERCASE_VENUES,
    t212_symbol,
    t212_venue,
    yahoo_suffix,
)

VENUE_ORDER = (
    "US",
    "DE",
    "LSE",
    "CA",
    "PA",
    "MC",
    "SW",
    "BE",
    "AT",
    "AS",
    "PT",
    "BB",
)
# Yahoo market ids for each catalogue venue. A bare US symbol is rewritten
# to ``.L`` when the quote is fetched with no market. BB is Euronext Brussels
# (Trading 212 exchange BB), quoted on the same market as BE.
_VENUE_QUOTE_MARKET = {
    "US": "us",
    "DE": "dax",
    "LSE": "lse",
    "CA": "tsx60",
    "PA": "cac40",
    "MC": "ibex35",
    "SW": "smi",
    "BE": "bel20",
    "AT": "atx",
    "AS": "aex",
    "PT": "psi20",
    "BB": "bel20",
}
# Market id for a home symbol that is not the quoted venue. The id is one
# ``resolve_yahoo_ticker_for_market`` already preserves that suffix for.
_SUFFIX_QUOTE_MARKET = {
    "": "us",
    ".L": "lse",
    ".DE": "dax",
    ".PA": "cac40",
    ".AS": "aex",
    ".BR": "bel20",
    ".MC": "ibex35",
    ".SW": "smi",
    ".VI": "atx",
    ".LS": "psi20",
    ".TO": "tsx60",
    ".V": "tsx60",
    ".HK": "hang_seng",
    ".HE": "euro_depth",
    ".ST": "omxs30",
    ".CO": "euro_depth",
    ".OL": "euro_depth",
    ".MI": "ftse_mib",
    ".AX": "asx200",
    ".SI": "sti",
    ".IR": "iseq20",
}
# How many completed names one screen may inspect while looking for a home
# listing to walk again. A hit is screened instead of a new name. A miss still
# leaves room for the next venue.
HOME_RESCREEN_INSPECT_BUDGET = 50
# Fresh transport failures tried in one pick. Further names wait for the next
# call so a rate limit does not walk the whole queue in one process.
HOME_RESCREEN_NETWORK_ATTEMPTS = 8
HOME_RESCREEN_STALL_AFTER = timedelta(hours=24)
HOME_RESCREEN_STALL_TITLE = "Catalogue home re-screen stalled"
# Rolling re-screen of completed catalogue names (oldest first, tiered). The
# daily budget is shared across slot commits on a UTC day and must not crowd
# out first-time venue walks or home-listing resolves.
ROLLING_RESCREEN_DAILY_BUDGET = 500
ROLLING_RESCREEN_FRESH_DAYS = 14
ROLLING_RESCREEN_INSUFFICIENT_MIN_DAYS = 7
ROLLING_RESCREEN_INSPECT_BUDGET = 80
# Bump when a saved cursor must be walked again. Epoch 1 was the London-symbol
# screen. Epoch 2 rescreens US, Xetra, and LSE with the venue market.
CURSOR_EPOCH = 2
CURSOR_RESET_REASON = (
    "Rescreen US, Xetra, and LSE. Prior rows were scored on the wrong Yahoo symbol."
)
STATE_NAME = "catalogue_explorer.json"
EXPLORER_TITLE = "Catalogue explorer"
EXPLORER_UNREADABLE_TITLE = "Catalogue explorer state unreadable"
HANDOFF_NO_PROGRESS_STALL_TITLE = "Catalogue handoff deepen no-progress"


class CatalogueStateUnreadable(ValueError):
    """The state file exists but is not a JSON object.

    Callers that would save a cursor must leave the file in place. Replacing
    it with an empty cursor would drop the walk.
    """


BODY_CAP = 4
BUY_SIGNALS = frozenset({"buy", "strong_buy"})
# Strict parity (``all_bodies``) needs every indexed filing as a body and at
# least this many bodies. Completion for the catalogue queue uses key bodies
# (F9-B) via ``catalogue_key_bodies_parity``.
FILING_PARITY_MIN_BODIES = 3
SET_ASIDE_NO_IMPROVE_PASSES = 3
FILING_HOLD_AWAITING_HOME = "awaiting_home_listing"
SET_ASIDE_REASONS = frozenset(
    {
        "no_filing_source_us_otc",
        "no_filing_source_de_domestic",
        "no_filing_source_lse",
        "no_body_after_n_passes",
        "no_filing_after_n_passes",
    }
)
# ISIN issuer country (first two chars) treated as home for a T212 listing venue.
_CATALOGUE_VENUE_HOME_ISIN: dict[str, frozenset[str]] = {
    "US": frozenset({"US"}),
    "DE": frozenset({"DE"}),
    "LSE": frozenset({"GB", "JE", "GG", "IM", "IE"}),
}
_CATALOGUE_INDEX: dict[str, Any] | None | bool = False


def _catalogue_instrument_index(library_root: Path | None = None) -> dict[str, Any] | None:
    global _CATALOGUE_INDEX
    if _CATALOGUE_INDEX is False:
        from value_investor.t212_coverage import load_catalogue_index

        root = Path(library_root) if library_root is not None else DEFAULT_LIBRARY_ROOT
        loaded = load_catalogue_index(root)
        _CATALOGUE_INDEX = loaded if isinstance(loaded, dict) else None
    return _CATALOGUE_INDEX if isinstance(_CATALOGUE_INDEX, dict) else None


def reset_catalogue_instrument_index_cache() -> None:
    """Test helper: force a reload of ``t212_coverage/catalogue/index.json``."""
    global _CATALOGUE_INDEX
    _CATALOGUE_INDEX = False


def handoff_isin(row: dict[str, Any], library_root: Path | None = None) -> str | None:
    explicit = str(row.get("isin") or "").strip().upper()
    if explicit:
        return explicit
    token = str(row.get("t212_ticker") or "").strip()
    if not token:
        return None
    index = _catalogue_instrument_index(library_root)
    if not index:
        return None
    by_ticker = index.get("by_ticker") or {}
    instrument = by_ticker.get(token)
    if not isinstance(instrument, dict):
        return None
    isin = str(instrument.get("isin") or "").strip().upper()
    return isin or None


def handoff_isin_country(row: dict[str, Any], library_root: Path | None = None) -> str | None:
    isin = handoff_isin(row, library_root)
    if not isin or len(isin) < 2:
        return None
    return isin[:2].upper()


def _us_adr_style_yahoo_symbol(yahoo: str) -> bool:
    """Pink-sheet ADR tickers (…Y / …F) are second listings, not US-OTC no-source."""
    token = str(yahoo or "").strip().upper()
    return bool(re.match(r"^[A-Z]{4,5}[YF]$", token))


def catalogue_is_home_listing_isin(
    row: dict[str, Any], library_root: Path | None = None
) -> bool | None:
    """True when the catalogue ISIN is from the home country for this T212 venue."""
    country = handoff_isin_country(row, library_root)
    venue = _handoff_venue(row)
    if not country or not venue:
        return None
    home = _CATALOGUE_VENUE_HOME_ISIN.get(venue)
    if not home:
        return None
    return country in home


def catalogue_is_second_listing(
    row: dict[str, Any],
    summary: dict[str, Any] | None = None,
    *,
    library_root: Path | None = None,
) -> bool:
    del summary
    if row.get("awaiting_home_listing") is True or row.get("second_listing") is True:
        return True
    home = catalogue_is_home_listing_isin(row, library_root)
    if home is False:
        return True
    if _handoff_venue(row) == "US" and _us_adr_style_yahoo_symbol(_handoff_yahoo(row)):
        return True
    return False


_SAFE = re.compile(r"[^A-Za-z0-9._-]+")
# Longest marker first so ``es`` (Madrid) is not read as a Swiss ``s``.
_LOWER_MARKERS = tuple(sorted(T212_LOWERCASE_VENUES, key=len, reverse=True))

FetchFn = Callable[[dict[str, Any]], Any]


def state_path(library_root: Path | None = None) -> Path:
    root = Path(library_root) if library_root is not None else DEFAULT_LIBRARY_ROOT
    return root / STATE_NAME


def _empty_state() -> dict[str, Any]:
    return {"schema_version": 1, "completed": [], "runs": [], "last": None}


def read_state_file(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    """Return ``(state, error)``. ``error`` is set when the file exists but is unusable."""
    file = Path(path)
    if not file.exists():
        return _empty_state(), None
    try:
        payload = read_json(file)
    except (OSError, ValueError, TypeError) as exc:
        return None, str(exc)
    if not isinstance(payload, dict):
        return None, "state is not a JSON object"
    payload.setdefault("completed", [])
    payload.setdefault("runs", [])
    return payload, None


def load_state(library_root: Path | None = None) -> dict[str, Any]:
    state, error = read_state_file(state_path(library_root))
    if error or state is None:
        return _empty_state()
    return state


def _cursor_epoch(state: dict[str, Any]) -> int:
    try:
        return int(state.get("cursor_epoch") or 0)
    except (TypeError, ValueError):
        return 0


def restart_cursor(state: dict[str, Any]) -> bool:
    """Drop a cursor scored before the venue-market quote. Keep a current one."""
    if _cursor_epoch(state) >= CURSOR_EPOCH:
        return False
    state["cursor_epoch"] = CURSOR_EPOCH
    state["cursor_reset_reason"] = CURSOR_RESET_REASON
    state["completed"] = []
    state["runs"] = []
    state["handoffs"] = []
    state["last"] = None
    state["totals"] = _empty_totals()
    state["home_rescreen_done"] = []
    state["home_rescreen_complete"] = False
    state["schema_version"] = 1
    state["updated_at"] = datetime.now(UTC).isoformat()
    return True


def _load_ready_state(library_root: Path) -> dict[str, Any]:
    """Load the cursor, clearing one that was scored on the wrong symbol.

    An unreadable file is left on disk. Saving the empty fallback would drop
    the walk.
    """
    path = state_path(library_root)
    state, error = read_state_file(path)
    if error or state is None:
        raise CatalogueStateUnreadable(
            f"{path} is unreadable ({error}); left in place so the walk is not replaced"
        )
    if restart_cursor(state):
        save_state(state, library_root)
    return state


def save_state(state: dict[str, Any], library_root: Path | None = None) -> Path:
    path = state_path(library_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, state, compact=False)
    return path


def yahoo_ticker(
    t212_ticker: str,
    short_name: str | None = None,
    *,
    canada_board: str | None = None,
) -> str | None:
    """Map a catalogue ticker onto the Yahoo symbol of the quoted line."""
    return quoted_yahoo_symbol(t212_ticker, short_name, canada_board=canada_board)


def quote_market_for_symbol(symbol: str) -> str | None:
    """Market id whose quote path keeps this symbol's suffix and currency."""
    suffix = yahoo_suffix(symbol)
    if suffix in _SUFFIX_QUOTE_MARKET:
        return _SUFFIX_QUOTE_MARKET[suffix]
    if suffix:
        return None
    return "us"


def load_held_keys(library_root: Path | None = None) -> set[str]:
    """ISINs, catalogue tickers, and yahoo symbols already on the overlay."""
    root = Path(library_root) if library_root is not None else DEFAULT_LIBRARY_ROOT
    folder = root / "t212_coverage" / "by_market"
    keys: set[str] = set()
    if not folder.exists():
        return keys
    for path in sorted(folder.glob("*.json")):
        try:
            payload = read_json(path)
        except (OSError, ValueError, TypeError):
            continue
        rows = payload.get("rows") if isinstance(payload, dict) else payload
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            for field in ("isin", "t212_isin", "t212_ticker", "ticker"):
                token = str(row.get(field) or "").strip().upper()
                if token:
                    keys.add(token)
    return keys


def count_skipped_held(instruments: list[dict[str, Any]], held: set[str]) -> int:
    """Held STOCK lines on the catalogue venues. A count, not a second queue."""
    skipped = 0
    for row in instruments:
        if not isinstance(row, dict):
            continue
        if str(row.get("type") or "").upper() != "STOCK":
            continue
        ticker = str(row.get("ticker") or "").strip()
        if t212_venue(ticker) not in VENUE_ORDER:
            continue
        if _held(row, held):
            skipped += 1
    return skipped


def _held(row: dict[str, Any], held: set[str]) -> bool:
    raw = str(row.get("ticker") or "").strip()
    ticker = raw.upper()
    isin = str(row.get("isin") or "").strip().upper()
    # Venue letters such as the LSE ``l`` are case-sensitive. Uppercase only the key.
    yahoo = (yahoo_ticker(raw) or "").upper()
    if ticker and ticker in held:
        return True
    if isin and isin in held:
        return True
    if yahoo and yahoo in held:
        return True
    return False


def next_unheld(
    instruments: list[dict[str, Any]],
    *,
    held: set[str],
    completed: set[str],
) -> dict[str, Any] | None:
    """Next STOCK in venue order, then ticker order, that the library does not hold."""
    buckets: dict[str, list[dict[str, Any]]] = {venue: [] for venue in VENUE_ORDER}
    for row in instruments:
        if not isinstance(row, dict):
            continue
        if str(row.get("type") or "").upper() != "STOCK":
            continue
        ticker = str(row.get("ticker") or "").strip()
        venue = t212_venue(ticker)
        if venue not in buckets or not ticker:
            continue
        if ticker.upper() in completed or _held(row, held):
            continue
        buckets[venue].append(row)
    for venue in VENUE_ORDER:
        rows = sorted(buckets[venue], key=lambda item: str(item.get("ticker") or ""))
        if rows:
            return rows[0]
    return None


def _slim_rows(rows: list[Any]) -> list[dict[str, Any]]:
    slim: list[dict[str, Any]] = []
    for row in rows[:20]:
        if not isinstance(row, dict):
            slim.append({"value": str(row)[:200]})
            continue
        slim.append(
            {
                "title": row.get("title") or row.get("name"),
                "date": row.get("date") or row.get("published") or row.get("period_end"),
                "url": row.get("url") or row.get("document_url"),
                "has_body": bool(row.get("has_body") or row.get("body")),
            }
        )
    return slim


def _fetch_record(
    instrument: dict[str, Any],
    *,
    fetch: FetchFn,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Time one catalogue fetch. Does not write the shared state file."""
    ticker = str(instrument.get("ticker") or "").strip()
    started = time.perf_counter()
    outcome = "miss"
    detail: dict[str, Any] = {"rows": 0}
    try:
        payload = fetch(instrument)
        filings, extra = _unpack_fetch(payload)
        outcome = "saved" if filings else "miss"
        detail = {"rows": len(filings), "filings": _slim_rows(filings), **extra}
    except Exception as exc:  # noqa: BLE001 — a failed name must still move the cursor
        outcome = "error"
        detail = {"rows": 0, "error": str(exc)}
    record = {
        "t212_ticker": ticker,
        "venue": t212_venue(ticker),
        "yahoo": yahoo_ticker(ticker, instrument.get("shortName")),
        "isin": instrument.get("isin"),
        "name": instrument.get("shortName") or instrument.get("name"),
        "seconds": round(time.perf_counter() - started, 3),
        "outcome": outcome,
        "at": (now or datetime.now(UTC)).isoformat(),
        **detail,
    }
    _flatten_home_listing(record)
    _stamp_screen_fields(record)
    return record


def _flatten_home_listing(record: dict[str, Any]) -> None:
    home = record.get("home_listing")
    if not isinstance(home, dict):
        return
    record["quoted_yahoo"] = home.get("quoted_yahoo") or record.get("yahoo")
    record["screen_yahoo"] = home.get("screen_yahoo")
    record["home_yahoo"] = home.get("home_yahoo")
    record["home_basis"] = home.get("basis")
    record["library_market"] = home.get("library_market")
    record["library_ticker"] = home.get("library_ticker")
    record["home_resolved"] = bool(home.get("resolved"))
    record.pop("home_listing", None)


def complete_one(
    state: dict[str, Any],
    instrument: dict[str, Any],
    *,
    fetch: FetchFn,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Fetch one catalogue name and record it, including a miss or an error."""
    record = _fetch_record(instrument, fetch=fetch, now=now)
    apply_completion(state, record)
    return record


def default_fetch(instrument: dict[str, Any]) -> list[dict[str, Any]]:
    """Filing list for one name, then up to four bodies. No index membership.

    A resolved home listing reuses the library index when that ticker already
    has one, and otherwise lists filings for the home symbol. Bodies already
    stored on the library ticker are not downloaded again.
    """
    ticker = str(instrument.get("ticker") or "")
    venue = t212_venue(ticker)
    home = (
        instrument.get("_home_listing")
        if isinstance(instrument.get("_home_listing"), dict)
        else None
    )
    yahoo = str(instrument.get("_screen_yahoo") or yahoo_ticker(ticker) or "")
    if home and home.get("resolved") and home.get("home_yahoo"):
        yahoo = str(home["home_yahoo"])
    company = str(instrument.get("shortName") or instrument.get("name") or yahoo)
    library_root = instrument.get("_library_root")
    if yahoo and library_root:
        from value_investor.catalogue_home_listing import (
            filing_rows_from_index,
            library_filings_index,
        )

        index = library_filings_index(Path(library_root), yahoo)
        if index is not None:
            return filing_rows_from_index(index)
    rows: list[dict[str, Any]] = []
    regime = _filing_regime(yahoo, venue)
    if regime == "US":
        from value_investor.research.filings import fetch_filings_sec_edgar

        rows = list(fetch_filings_sec_edgar(ticker=yahoo) or [])
    elif regime == "EU":
        from value_investor.research.filings import fetch_filings_esef_direct

        rows = list(fetch_filings_esef_direct(company_name=company, ticker=yahoo) or [])
    elif regime == "LSE":
        from value_investor.research.companies_house import fetch_filings_companies_house

        rows = list(fetch_filings_companies_house(ticker=yahoo, company_name=company) or [])
    from value_investor.research.filings import fetch_filing_body

    saved = 0
    for row in rows:
        if saved >= BODY_CAP:
            break
        if not isinstance(row, dict):
            continue
        url = str(row.get("url") or row.get("document_url") or "")
        if not url:
            continue
        body = fetch_filing_body(url)
        if body:
            row["has_body"] = True
            saved += 1
    return rows


def _unpack_fetch(payload: Any) -> tuple[list[Any], dict[str, Any]]:
    if isinstance(payload, dict) and "filings" in payload:
        filings = list(payload.get("filings") or [])
        extra: dict[str, Any] = {}
        if payload.get("screen") is not None:
            extra["screen"] = payload["screen"]
        if payload.get("full_ingest") is not None:
            extra["full_ingest"] = payload["full_ingest"]
        if isinstance(payload.get("home_listing"), dict):
            extra["home_listing"] = payload["home_listing"]
        return filings, extra
    if payload is None:
        return [], {}
    return list(payload), {}


def screen_metrics_row(row: dict[str, Any]) -> dict[str, Any]:
    """Score one fundamentals row with the same buy signals as the library screen."""
    import pandas as pd

    from value_investor.data_quality import add_data_quality_scores
    from value_investor.models.ranking import compute_derived_columns
    from value_investor.scoring import evaluate_universe, summarize_by_ticker
    from value_investor.sector_scoring import add_sector_scores
    from value_investor.signals import build_signals

    frame = pd.DataFrame([row])
    if "ticker" not in frame.columns:
        frame["ticker"] = ""
    frame = compute_derived_columns(frame)
    for col in (
        "roic_proxy",
        "fcf_yield",
        "ev_ebitda",
        "ev_ebit",
        "earnings_yield_ebit",
        "earnings_yield_pe",
        "ncav_to_market",
        "asset_turnover",
        "total_assets",
        "total_current_liabilities",
        "ncav",
    ):
        if col not in frame.columns:
            frame[col] = pd.NA
    frame = add_data_quality_scores(frame)
    frame = add_sector_scores(frame)
    model_results = evaluate_universe(frame)
    summary = summarize_by_ticker(model_results)
    signals = build_signals(frame, model_results, summary)
    if signals.empty:
        return {"signal": None, "fits": False, "data_quality_score": None}
    signal = str(signals.iloc[0].get("signal") or "")
    quality = signals.iloc[0].get("data_quality_score")
    quality_value = None if quality is None or pd.isna(quality) else float(quality)
    return {
        "signal": signal or None,
        "fits": signal in BUY_SIGNALS,
        "data_quality_score": quality_value,
    }


def _slim_ingest(result: dict[str, Any], *, seconds: float) -> dict[str, Any]:
    summary = (
        result.get("filings_summary") if isinstance(result.get("filings_summary"), dict) else {}
    )
    return {
        "seconds": seconds,
        "financial_years": result.get("financial_years"),
        "filings_summary": summary,
        "snapshot_path": result.get("snapshot_path"),
        "error": result.get("error"),
    }


_EU_FILING_SUFFIXES = frozenset(
    {
        ".DE",
        ".PA",
        ".AS",
        ".BR",
        ".MC",
        ".SW",
        ".VI",
        ".LS",
        ".HE",
        ".ST",
        ".CO",
        ".MI",
        ".IR",
        ".OL",
    }
)


def _filing_regime(yahoo: str, venue: str | None) -> str | None:
    """Which listing fetch to use. A bare symbol is the US line, not the quoted venue."""
    suffix = yahoo_suffix(yahoo)
    if suffix == ".L":
        return "LSE"
    if suffix == "":
        return "US"
    if suffix in _EU_FILING_SUFFIXES:
        return "EU"
    if venue == "LSE":
        return "LSE"
    if venue == "DE":
        return "EU"
    if venue == "US":
        return "US"
    return None


def _ingest_yahoo(instrument: dict[str, Any]) -> str:
    home = str(instrument.get("home_yahoo") or "").strip()
    if home:
        return home
    ticker = str(instrument.get("ticker") or "")
    return yahoo_ticker(ticker, instrument.get("shortName")) or ticker


def link_catalogue_research_to_library_filings(
    library_root: Path,
    yahoo: str,
    *,
    library_index: Path,
    screening_snapshot: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Point catalogue research ``sources`` at library filings without copying bodies."""
    from value_investor.catalogue_research_sources import link_catalogue_sources_to_library
    from value_investor.catalogue_universe import catalogue_sources_dir

    sources = catalogue_sources_dir(Path(library_root), yahoo)
    return link_catalogue_sources_to_library(
        library_root,
        sources,
        library_index=library_index,
        screening_snapshot=screening_snapshot,
    )


def default_full_ingest(
    instrument: dict[str, Any],
    screen: dict[str, Any],
    library_root: Path,
) -> dict[str, Any]:
    """Research ingest for one name that already fits the buy screen.

    Filings are the home issuer's. A library index is referenced in place.
    """
    from value_investor.catalogue_home_listing import (
        filings_summary_from_index,
        library_filings_index,
    )

    yahoo = _ingest_yahoo(instrument)
    company = str(instrument.get("shortName") or instrument.get("name") or yahoo)
    existing = library_filings_index(Path(library_root), yahoo)
    if existing is not None:
        link_meta = link_catalogue_research_to_library_filings(
            library_root,
            yahoo,
            library_index=existing,
            screening_snapshot={
                "ticker": yahoo,
                "signal": screen.get("signal"),
                "fits": True,
            },
        )
        return {
            "filings_summary": filings_summary_from_index(existing),
            "snapshot_path": str(existing),
            "reused_library_filings": True,
            "catalogue_research_link": link_meta,
            "financial_years": None,
            "error": None,
        }
    from value_investor.research.ingest import ingest_research_sources

    safe = _SAFE.sub("_", yahoo)
    sources = Path(library_root) / "catalogue_explorer" / "research" / safe / "sources"
    return ingest_research_sources(
        ticker=yahoo,
        company_name=company,
        screening_snapshot={
            "ticker": yahoo,
            "signal": screen.get("signal"),
            "fits": True,
        },
        sources_dir=sources,
        include_filings=True,
    )


def _screen_target(
    instrument: dict[str, Any],
    *,
    library_root: Path | None,
) -> tuple[str, str | None, dict[str, Any] | None, str]:
    """Screen symbol, quote market, home listing, and the venue's own Yahoo symbol.

    The screened symbol is the home listing when one resolves. Price and
    fundamentals then come from that one line. The fourth value stays the
    Trading 212 line so a Canada venture suffix is not recomputed as Toronto.
    """
    from value_investor.catalogue_home_listing import (
        canada_board_for,
        is_second_listing,
        resolve_home_listing,
    )

    raw_ticker = str(instrument.get("ticker") or "")
    venue = t212_venue(raw_ticker)
    board = None
    if venue == "CA":
        board = canada_board_for(instrument, library_root=library_root)
    quoted = yahoo_ticker(raw_ticker, instrument.get("shortName"), canada_board=board) or ""
    market = _VENUE_QUOTE_MARKET.get(venue or "")
    listing = None
    if is_second_listing(venue, t212_symbol(raw_ticker), instrument.get("isin")):
        listing = resolve_home_listing(instrument, library_root=library_root)
    if listing and listing.get("resolved") and listing.get("home_yahoo"):
        quoted_home = str(listing["home_yahoo"])
        return quoted_home, quote_market_for_symbol(quoted_home), listing, quoted
    return quoted, market, listing, quoted


def default_walk(
    instrument: dict[str, Any],
    *,
    library_root: Path | None = None,
    filings_fetch: FetchFn | None = None,
    metrics_fetch: Callable[[str, str], Any] | None = None,
    screen: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Filing list and a buy signal. Research ingest is a later handoff."""
    screen_yahoo, market, listing, quoted = _screen_target(instrument, library_root=library_root)
    enriched = {
        **instrument,
        "_home_listing": listing,
        "_screen_yahoo": screen_yahoo,
        "_library_root": str(library_root) if library_root is not None else None,
    }
    fetch_rows = filings_fetch or default_fetch
    filings = list(fetch_rows(enriched) or [])
    screen_started = time.perf_counter()
    screen_result: dict[str, Any]
    try:
        if screen is not None:
            screen_result = dict(screen(enriched))
        else:
            from value_investor.fetch import fetch_company_metrics

            company = str(instrument.get("shortName") or instrument.get("name") or screen_yahoo)
            if metrics_fetch is not None:
                metrics = metrics_fetch(screen_yahoo, company)
            else:
                metrics = fetch_company_metrics(screen_yahoo, company, market=market)
            row = metrics.to_dict() if hasattr(metrics, "to_dict") else dict(metrics)
            row.setdefault("ticker", screen_yahoo)
            screen_result = screen_metrics_row(row)
    except Exception as exc:  # noqa: BLE001 — the cursor still records the screen miss
        screen_result = {"signal": None, "fits": False, "error": str(exc)}
    screen_result["seconds"] = round(time.perf_counter() - screen_started, 3)
    home_fields = {
        "quoted_yahoo": quoted,
        "screen_yahoo": screen_yahoo,
        "home_yahoo": (listing or {}).get("home_yahoo") if isinstance(listing, dict) else None,
        "basis": (listing or {}).get("basis") if isinstance(listing, dict) else None,
        "library_market": (listing or {}).get("library_market")
        if isinstance(listing, dict)
        else None,
        "library_ticker": (listing or {}).get("library_ticker")
        if isinstance(listing, dict)
        else None,
        "resolved": bool(isinstance(listing, dict) and listing.get("resolved")),
        "screen_market": market,
    }
    return {"filings": filings, "screen": screen_result, "home_listing": home_fields}


def _instrument_rows(index: dict[str, Any]) -> list[dict[str, Any]]:
    by_ticker = index.get("by_ticker") if isinstance(index, dict) else None
    if not isinstance(by_ticker, dict):
        return []
    rows: list[dict[str, Any]] = []
    for ticker, row in by_ticker.items():
        if isinstance(row, dict):
            rows.append({**row, "ticker": row.get("ticker") or ticker})
    return rows


def write_name_artifact(
    library_root: Path,
    record: dict[str, Any],
) -> Path | None:
    ticker = str(record.get("t212_ticker") or "")
    if not ticker:
        return None
    safe = _SAFE.sub("_", ticker)
    path = Path(library_root) / "catalogue_explorer" / "names" / f"{safe}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, record, compact=False)
    return path


def _handoff_instrument(row: dict[str, Any]) -> dict[str, Any]:
    """Tradable catalogue line plus the home ticker the filings belong to."""
    return {
        "ticker": row.get("t212_ticker") or row.get("ticker"),
        "shortName": row.get("name") or row.get("shortName"),
        "name": row.get("name"),
        "home_yahoo": row.get("home_yahoo"),
        "screen_yahoo": row.get("screen_yahoo"),
        "library_ticker": row.get("library_ticker"),
        "library_market": row.get("library_market"),
        "home_basis": row.get("home_basis"),
    }


def _copy_home_handoff_fields(item: dict[str, Any], record: dict[str, Any]) -> None:
    item["yahoo"] = record.get("quoted_yahoo") or record.get("yahoo")
    for key in ("home_yahoo", "screen_yahoo", "library_ticker", "library_market", "home_basis"):
        if record.get(key) is not None:
            item[key] = record.get(key)


def _drop_unfiled_handoff(state: dict[str, Any], ticker: str) -> None:
    """Home rescreen only: drop an un-ingested buy queued on the wrong quoted line."""
    token = ticker.upper()
    kept: list[dict[str, Any]] = []
    for row in state.get("handoffs") or []:
        if not isinstance(row, dict) or str(row.get("t212_ticker") or "").upper() != token:
            if isinstance(row, dict):
                kept.append(row)
            continue
        if _summary_int(filings_summary_of(row), "total") > 0:
            kept.append(row)
    state["handoffs"] = kept


def _ticker_candidates(token: str) -> list[str]:
    """Original-case spellings of an uppercased completed ticker.

    The cursor stores ``04Qd_EQ`` as ``04QD_EQ``, which drops the Xetra marker.
    Upper-venue tickers (``AAPL_US_EQ``) already parse and are returned as-is.
    """
    text = str(token or "").strip()
    if not text or t212_venue(text):
        return [text] if text else []
    if not text.upper().endswith("_EQ"):
        return [text]
    head = text[:-3]
    found: list[str] = []
    for marker in _LOWER_MARKERS:
        if len(head) <= len(marker) or not head.upper().endswith(marker.upper()):
            continue
        restored = head[: -len(marker)] + marker.lower() + "_EQ"
        if t212_venue(restored) and restored not in found:
            found.append(restored)
    return found or [text]


def catalogue_ticker(token: str) -> str:
    """One original-case ticker. The catalogue row wins when the caller has it."""
    candidates = _ticker_candidates(token)
    return candidates[0] if candidates else str(token or "").strip()


def ticker_case_map(library_root: Path | None = None) -> dict[str, str]:
    """Uppercased catalogue ticker to the spelling the venue marker needs."""
    from value_investor.t212_coverage import load_catalogue_index

    root = Path(library_root) if library_root is not None else DEFAULT_LIBRARY_ROOT
    try:
        index = load_catalogue_index(root)
    except (OSError, ValueError, TypeError):
        return {}
    by_ticker = index.get("by_ticker") if isinstance(index, dict) else None
    if not isinstance(by_ticker, dict):
        return {}
    mapped: dict[str, str] = {}
    for key, row in by_ticker.items():
        ticker = (
            str((row or {}).get("ticker") or key or "").strip()
            if isinstance(row, dict)
            else str(key)
        )
        if ticker:
            mapped[ticker.upper()] = ticker
    return mapped


def _read_name_artifact(library_root: Path, ticker: str) -> dict[str, Any] | None:
    safe = _SAFE.sub("_", ticker)
    path = Path(library_root) / "catalogue_explorer" / "names" / f"{safe}.json"
    if not path.is_file():
        return None
    try:
        payload = read_json(path)
    except (OSError, ValueError, TypeError):
        return None
    return payload if isinstance(payload, dict) else None


def _needs_home_rescreen(artifact: dict[str, Any] | None, handoff: dict[str, Any] | None) -> bool:
    """True for insufficient_data, or a buy tier name that still has no filings."""
    if isinstance(artifact, dict) and artifact.get("home_resolved") and artifact.get("home_yahoo"):
        return False
    signal = str(artifact.get("signal") or "") if isinstance(artifact, dict) else ""
    if signal == "insufficient_data":
        return True
    buy = signal in BUY_SIGNALS
    if isinstance(handoff, dict) and str(handoff.get("signal") or "") in BUY_SIGNALS:
        buy = True
    if not buy:
        return False
    if _summary_int(filings_summary_of(handoff), "total") > 0:
        return False
    rows = 0
    if isinstance(artifact, dict):
        try:
            rows = int(artifact.get("rows") or 0)
        except (TypeError, ValueError):
            rows = 0
    return rows == 0


def _utc_today() -> str:
    return datetime.now(UTC).date().isoformat()


def _rolling_day_state(state: dict[str, Any]) -> tuple[str, int, int, int]:
    today = _utc_today()
    day = str(state.get("rolling_rescreen_day") or "")
    if day != today:
        return today, 0, 0, 0
    return (
        today,
        int(state.get("rolling_rescreen_count") or 0),
        int(state.get("rolling_rescreen_entered_tier") or 0),
        int(state.get("rolling_rescreen_left_tier") or 0),
    )


def rolling_rescreen_budget_remaining(state: dict[str, Any]) -> int:
    _today, count, _entered, _left = _rolling_day_state(state)
    return max(0, ROLLING_RESCREEN_DAILY_BUDGET - count)


def _parse_screen_timestamp(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        parsed = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _screen_age_days(
    artifact: dict[str, Any] | None, handoff: dict[str, Any] | None
) -> float | None:
    stamp = None
    if isinstance(artifact, dict):
        stamp = _parse_screen_timestamp(artifact.get("at"))
    if stamp is None and isinstance(handoff, dict):
        stamp = _parse_screen_timestamp(handoff.get("queued_at") or handoff.get("finished_at"))
    if stamp is None:
        return None
    return max(0.0, (datetime.now(UTC) - stamp).total_seconds() / 86400.0)


def catalogue_handoff_in_parity_scope(row: dict[str, Any]) -> bool:
    """Buy-tier handoff counted for #1596 parity rollups, ingest slots, and catalogue scope.

    Excludes ``left_tier`` (re-screened to hold/avoid) and set-aside rows. The handoff
    row is retained on file for history and replay.
    """
    if str(row.get("signal") or "") not in BUY_SIGNALS:
        return False
    if str(row.get("status") or "") == "left_tier":
        return False
    if catalogue_handoff_set_aside(row):
        return False
    return True


def _handoff_active_buy(row: dict[str, Any]) -> bool:
    return catalogue_handoff_in_parity_scope(row)


def _handoff_by_token(state: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for row in state.get("handoffs") or []:
        if not isinstance(row, dict):
            continue
        token = str(row.get("t212_ticker") or "").strip().upper()
        if token:
            out[token] = row
    return out


def _rolling_tier_for(
    artifact: dict[str, Any] | None,
    handoff: dict[str, Any] | None,
    *,
    age_days: float | None,
) -> str | None:
    signal = str((artifact or {}).get("signal") or "")
    if isinstance(handoff, dict) and _handoff_active_buy(handoff):
        if age_days is None or age_days >= float(ROLLING_RESCREEN_FRESH_DAYS):
            return "buy_tier"
        return None
    if signal in BUY_SIGNALS and isinstance(handoff, dict) and not _handoff_active_buy(handoff):
        return None
    if signal == "insufficient_data":
        if age_days is not None and age_days < float(ROLLING_RESCREEN_INSUFFICIENT_MIN_DAYS):
            return None
        return "insufficient_data"
    if signal and signal not in BUY_SIGNALS:
        return "hold_avoid"
    if signal == "" and age_days is not None:
        return "hold_avoid"
    return None


def pick_rolling_rescreen(
    state: dict[str, Any],
    instruments: list[dict[str, Any]],
    *,
    library_root: Path,
    held: set[str],
) -> dict[str, Any]:
    """Oldest completed catalogue name in tier (a) → (b) → (c) for another screen."""
    empty: dict[str, Any] = {
        "instrument": None,
        "checked": 0,
        "tier": None,
        "previous": None,
    }
    if rolling_rescreen_budget_remaining(state) <= 0:
        empty["reason"] = "rolling_budget_spent"
        return empty
    by_ticker: dict[str, dict[str, Any]] = {}
    for row in instruments:
        if not isinstance(row, dict):
            continue
        token = str(row.get("ticker") or "").strip().upper()
        if token:
            by_ticker[token] = row
    handoffs = _handoff_by_token(state)
    tier_rank = {"buy_tier": 0, "hold_avoid": 1, "insufficient_data": 2}
    candidates: list[tuple[tuple[int, float], str, dict[str, Any], dict[str, Any] | None]] = []
    checked = 0
    for token in _completed_tokens(state):
        if checked >= ROLLING_RESCREEN_INSPECT_BUDGET:
            break
        checked += 1
        row = by_ticker.get(token)
        if isinstance(row, dict):
            original = str(row.get("ticker") or "").strip()
        else:
            original = catalogue_ticker(token)
        instrument = (
            row
            if isinstance(row, dict)
            else {
                "ticker": original,
                "type": "STOCK",
                "shortName": None,
                "name": None,
            }
        )
        if _held(instrument, held):
            continue
        artifact = _read_name_artifact(library_root, original)
        handoff = handoffs.get(token)
        age = _screen_age_days(artifact, handoff)
        tier = _rolling_tier_for(artifact, handoff, age_days=age)
        if tier is None:
            continue
        sort_age = -(age if age is not None else 9999.0)
        candidates.append(((tier_rank[tier], sort_age), token, instrument, artifact))
    if not candidates:
        empty["checked"] = checked
        empty["reason"] = "rolling_none_due"
        return empty
    candidates.sort(key=lambda item: item[0])
    _sort, token, instrument, artifact = candidates[0]
    tier = _rolling_tier_for(
        artifact, handoffs.get(token), age_days=_screen_age_days(artifact, handoffs.get(token))
    )
    return {
        "instrument": instrument,
        "checked": checked,
        "tier": tier,
        "previous": artifact,
        "t212_ticker": token,
    }


def _history_metrics(record: dict[str, Any]) -> dict[str, Any]:
    screen = record.get("screen") if isinstance(record.get("screen"), dict) else {}
    row: dict[str, Any] = {
        "signal": _row_signal(record),
        "data_quality_score": screen.get("data_quality_score"),
    }
    for key in ("fcf_yield", "ev_ebitda", "roic_proxy", "earnings_yield_pe"):
        value = screen.get(key)
        if value is not None:
            row[key] = value
    return row


def append_screen_history(library_root: Path, record: dict[str, Any]) -> Path | None:
    ticker = str(record.get("t212_ticker") or "").strip()
    stamp = _parse_screen_timestamp(record.get("at"))
    if not ticker or stamp is None:
        return None
    day = stamp.date().isoformat()
    payload = {
        "t212_ticker": ticker,
        "date": day,
        "at": record.get("at"),
        "signal": _row_signal(record),
        "yahoo": record.get("quoted_yahoo") or record.get("yahoo"),
        "metrics": _history_metrics(record),
    }
    folder = Path(library_root) / "catalogue_explorer" / "history"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{day}.jsonl.gz"
    line = json.dumps(payload, separators=(",", ":"), sort_keys=True)
    with gzip.open(path, "at", encoding="utf-8") as handle:
        handle.write(line + "\n")
    return path


def _record_rolling_rescreen(state: dict[str, Any]) -> None:
    today, count, _entered_n, _left_n = _rolling_day_state(state)
    state["rolling_rescreen_day"] = today
    state["rolling_rescreen_count"] = count + 1


def _record_tier_day_counters(
    state: dict[str, Any], *, entered: bool = False, left: bool = False
) -> None:
    today, _count, entered_n, left_n = _rolling_day_state(state)
    state["rolling_rescreen_day"] = today
    if entered:
        state["rolling_rescreen_entered_tier"] = entered_n + 1
    if left:
        state["rolling_rescreen_left_tier"] = left_n + 1


def _apply_tier_transition(state: dict[str, Any], record: dict[str, Any]) -> None:
    ticker = str(record.get("t212_ticker") or "").strip()
    if not ticker:
        return
    token = ticker.upper()
    signal = _row_signal(record) or ""
    handoffs = [row for row in (state.get("handoffs") or []) if isinstance(row, dict)]
    row = next(
        (item for item in handoffs if str(item.get("t212_ticker") or "").upper() == token),
        None,
    )
    if signal in BUY_SIGNALS:
        if row is None:
            queued = queue_handoff(state, record)
            if queued is not None:
                record["entered_tier"] = True
                _record_tier_day_counters(state, entered=True)
            return
        if str(row.get("status") or "") == "left_tier":
            row["status"] = (
                "pending" if not _summary_int(filings_summary_of(row), "total") else "done"
            )
            row.pop("left_tier_at", None)
            row["signal"] = signal
            _copy_home_handoff_fields(row, record)
            record["entered_tier"] = True
            _record_tier_day_counters(state, entered=True)
            return
        if str(row.get("signal") or "") != signal:
            row["signal"] = signal
            _copy_home_handoff_fields(row, record)
        return
    if row is None or str(row.get("signal") or "") not in BUY_SIGNALS:
        return
    row["status"] = "left_tier"
    row["left_tier_at"] = str(record.get("at") or datetime.now(UTC).isoformat())[:10]
    row["signal"] = signal or row.get("signal")
    record["left_tier"] = True
    _record_tier_day_counters(state, left=True)


def buy_tier_screen_freshness(
    state: dict[str, Any] | None,
    *,
    library_root: Path | None = None,
) -> dict[str, Any]:
    """Share of active buy-tier handoffs (not set aside) screened within 14 days."""
    payload = state if isinstance(state, dict) else {}
    root = Path(library_root) if library_root is not None else DEFAULT_LIBRARY_ROOT
    handoffs = _handoff_by_token(payload)
    active = 0
    fresh = 0
    oldest_days: float | None = None
    for row in handoffs.values():
        if not _handoff_active_buy(row):
            continue
        active += 1
        token = str(row.get("t212_ticker") or "").upper()
        original = catalogue_ticker(token)
        age = _screen_age_days(_read_name_artifact(root, original), row)
        if age is not None and age < float(ROLLING_RESCREEN_FRESH_DAYS):
            fresh += 1
        if age is not None and (oldest_days is None or age > oldest_days):
            oldest_days = age
    share = (fresh / active) if active else None
    stale = active - fresh
    budget = rolling_rescreen_budget_remaining(payload)
    days_to_fresh = None
    if stale > 0 and budget > 0:
        days_to_fresh = max(1, int((stale + budget - 1) // budget))
    return {
        "active_buy_tier": active,
        "fresh_within_14d": fresh,
        "stale_buy_tier": stale,
        "fresh_share": share,
        "oldest_buy_tier_screen_days": oldest_days,
        "rolling_budget_remaining": budget,
        "days_until_buy_tier_fresh_at_budget": days_to_fresh,
    }


def t212_yahoo_folder_collisions(
    instruments: list[dict[str, Any]] | None = None,
    *,
    library_root: Path | None = None,
) -> dict[str, list[str]]:
    """Yahoo quote folders (``AMC.L``) referenced by more than one T212 ticker."""
    if instruments is None:
        from value_investor.t212_coverage import load_catalogue_index

        root = Path(library_root) if library_root is not None else DEFAULT_LIBRARY_ROOT
        index = load_catalogue_index(root)
        instruments = _instrument_rows(index) if isinstance(index, dict) else []
    buckets: dict[str, list[str]] = {}
    for row in instruments or []:
        if not isinstance(row, dict):
            continue
        if str(row.get("type") or "").upper() != "STOCK":
            continue
        ticker = str(row.get("ticker") or "").strip()
        if not ticker:
            continue
        yahoo = yahoo_ticker(ticker, row.get("shortName") or row.get("name"))
        if not yahoo:
            continue
        buckets.setdefault(yahoo.upper(), []).append(ticker)
    return {key: sorted(values) for key, values in buckets.items() if len(values) > 1}


def project_rolling_rescreen_slot(
    state: dict[str, Any] | None,
    *,
    library_root: Path | None = None,
    mean_screen_seconds: float | None = None,
    slot_seconds: float = 12900.0,
) -> dict[str, Any]:
    """Rough screens per slot and days until buy-tier rows are under 14 days old."""
    payload = state if isinstance(state, dict) else {}
    fresh = buy_tier_screen_freshness(payload, library_root=library_root)
    seconds = mean_screen_seconds
    if seconds is None:
        totals = payload.get("totals") if isinstance(payload.get("totals"), dict) else {}
        timed = int(totals.get("screen_seconds_n") or 0)
        if timed:
            seconds = float(totals.get("screen_seconds_sum") or 0.0) / timed
        else:
            seconds = 45.0
    per_slot = max(1, int(slot_seconds // max(seconds, 1.0)))
    rolling_per_day = min(ROLLING_RESCREEN_DAILY_BUDGET, per_slot)
    stale = int(fresh.get("stale_buy_tier") or 0)
    days = None
    if stale > 0 and rolling_per_day > 0:
        days = max(1, int((stale + rolling_per_day - 1) // rolling_per_day))
    return {
        **fresh,
        "mean_screen_seconds": round(seconds, 3),
        "projected_screens_per_slot": per_slot,
        "projected_rolling_per_day": rolling_per_day,
        "projected_days_until_buy_tier_fresh": days,
    }


def pick_home_rescreen(
    state: dict[str, Any],
    instruments: list[dict[str, Any]],
    *,
    library_root: Path,
    held: set[str],
) -> dict[str, Any]:
    """One completed second listing whose home symbol should be screened now.

    Ordinary completed names are left in place. At most
    ``HOME_RESCREEN_INSPECT_BUDGET`` candidates are opened per call.
    """
    from value_investor.catalogue_home_listing import (
        is_second_listing,
        listing_retry_waiting,
        load_home_listings,
        load_issuer_index,
        resolve_home_listing,
    )

    empty = {"instrument": None, "checked": [], "complete": True, "previous": None}
    if state.get("home_rescreen_complete"):
        return empty
    done = {str(item).upper() for item in (state.get("home_rescreen_done") or [])}
    by_ticker: dict[str, dict[str, Any]] = {}
    for row in instruments:
        if not isinstance(row, dict):
            continue
        token = str(row.get("ticker") or "").strip().upper()
        if token:
            by_ticker[token] = row
    handoffs = {
        str(row.get("t212_ticker") or "").upper(): row
        for row in (state.get("handoffs") or [])
        if isinstance(row, dict)
    }
    checked: list[str] = []
    exhausted = True
    deferred = False
    network_calls = 0
    now = datetime.now(UTC)
    listings = load_home_listings(library_root)
    issuer_index = load_issuer_index(library_root)
    for token in _completed_tokens(state):
        if token in done:
            continue
        cached = (listings.get("rows") or {}).get(token)
        if listing_retry_waiting(cached if isinstance(cached, dict) else None, now=now):
            deferred = True
            continue
        row = by_ticker.get(token)
        if isinstance(row, dict) and str(row.get("ticker") or "").strip():
            original = str(row.get("ticker") or "").strip()
        else:
            original = catalogue_ticker(token)
        venue = t212_venue(original)
        symbol = t212_symbol(original)
        isin = row.get("isin") if isinstance(row, dict) else None
        artifact: dict[str, Any] | None = None
        if not isinstance(row, dict):
            artifact = _read_name_artifact(library_root, original)
            isin = (artifact or {}).get("isin")
        if not is_second_listing(venue, symbol, str(isin) if isin else None):
            continue
        checked.append(token)
        if artifact is None:
            artifact = _read_name_artifact(library_root, original)
        probe = row if isinstance(row, dict) else {"ticker": original, "isin": isin}
        if _held(probe, held) or not _needs_home_rescreen(artifact, handoffs.get(token)):
            if len(checked) >= HOME_RESCREEN_INSPECT_BUDGET:
                exhausted = False
                break
            continue
        instrument = (
            row
            if isinstance(row, dict)
            else {
                "ticker": original,
                "isin": isin,
                "shortName": (artifact or {}).get("name"),
                "name": (artifact or {}).get("name"),
                "type": "STOCK",
            }
        )
        listing = resolve_home_listing(
            instrument,
            library_root=library_root,
            index=issuer_index,
            listings=listings,
            now=now,
        )
        if isinstance(listing, dict) and listing.get("retry"):
            checked.pop()
            deferred = True
            if listing.get("attempted"):
                network_calls += 1
                if network_calls >= HOME_RESCREEN_NETWORK_ATTEMPTS:
                    exhausted = False
                    break
            continue
        quoted = yahoo_ticker(original, instrument.get("shortName"))
        home = str((listing or {}).get("home_yahoo") or "")
        resolved = bool(isinstance(listing, dict) and listing.get("resolved") and home)
        if not resolved or home.upper() == str(quoted or "").upper():
            if len(checked) >= HOME_RESCREEN_INSPECT_BUDGET:
                exhausted = False
                break
            continue
        return {
            "instrument": instrument,
            "checked": checked,
            "complete": False,
            "previous": artifact,
        }
    return {
        "instrument": None,
        "checked": checked,
        "complete": exhausted and not deferred,
        "previous": None,
    }


def _apply_rescreen_progress(state: dict[str, Any], pick: dict[str, Any]) -> None:
    done = [
        str(item).upper() for item in (state.get("home_rescreen_done") or []) if str(item).strip()
    ]
    before = len(done)
    seen = set(done)
    for token in pick.get("checked") or []:
        upper = str(token).upper()
        if upper and upper not in seen:
            seen.add(upper)
            done.append(upper)
    grew = len(done) > before
    if done:
        state["home_rescreen_done"] = done
    newly_complete = bool(pick.get("complete")) and not state.get("home_rescreen_complete")
    if pick.get("complete"):
        state["home_rescreen_complete"] = True
    if grew or newly_complete:
        state["home_rescreen_progress_at"] = datetime.now(UTC).isoformat()


def _remove_completed(state: dict[str, Any], ticker: str, previous: dict[str, Any] | None) -> None:
    token = ticker.upper()
    completed = [item for item in _completed_tokens(state) if item != token]
    if len(completed) == len(_completed_tokens(state)):
        return
    if isinstance(previous, dict):
        _subtract_row_from_totals(state, previous)
    state["completed"] = completed
    if isinstance(state.get("totals"), dict):
        state["totals"]["screened"] = len(completed)


def _subtract_row_from_totals(state: dict[str, Any], record: dict[str, Any]) -> None:
    totals = state.get("totals")
    if not isinstance(totals, dict):
        return
    signals = totals.get("signals")
    if not isinstance(signals, dict):
        signals = {}
    signal = _row_signal(record) or "none"
    if int(signals.get(signal) or 0) > 0:
        signals[signal] = int(signals[signal]) - 1
        totals["signals_n"] = max(0, int(totals.get("signals_n") or 0) - 1)
    totals["signals"] = signals
    seconds = _row_screen_seconds(record)
    if seconds is not None and int(totals.get("screen_seconds_n") or 0) > 0:
        totals["screen_seconds_sum"] = float(totals.get("screen_seconds_sum") or 0.0) - float(
            seconds
        )
        totals["screen_seconds_n"] = int(totals.get("screen_seconds_n") or 0) - 1
    outcomes = totals.get("outcomes")
    if isinstance(outcomes, dict):
        outcome = str(record.get("outcome") or "")
        if outcome and int(outcomes.get(outcome) or 0) > 0:
            outcomes[outcome] = int(outcomes[outcome]) - 1
            totals["outcomes"] = outcomes


def run_rolling_rescreen_smoke(
    library_root: Path | None = None,
    *,
    limit: int = 20,
    persist: bool = False,
) -> dict[str, Any]:
    """Run bounded rolling re-screens against the live catalogue index."""
    import copy

    root = Path(library_root) if library_root is not None else DEFAULT_LIBRARY_ROOT
    from value_investor.t212_coverage import load_catalogue_index

    index = load_catalogue_index(root)
    if not isinstance(index, dict):
        return {"ran": 0, "reason": "no_catalogue", "persist": persist}
    instruments = _instrument_rows(index)
    held = load_held_keys(root)
    if persist:
        state = _load_ready_state(root)
    else:
        state = copy.deepcopy(load_state(root))
        state["rolling_rescreen_day"] = _utc_today()
        state["rolling_rescreen_count"] = 0

    def mock_fetch(instrument: dict[str, Any]) -> dict[str, Any]:
        return default_walk(
            instrument,
            library_root=root,
            screen=lambda _row: {"signal": "hold", "fits": False, "seconds": 0.01},
        )

    results: list[dict[str, Any]] = []
    tiers: dict[str, int] = {}
    for _ in range(max(0, int(limit))):
        if rolling_rescreen_budget_remaining(state) <= 0:
            break
        pick = pick_rolling_rescreen(state, instruments, library_root=root, held=held)
        instrument = pick.get("instrument")
        if not isinstance(instrument, dict):
            break
        record = _fetch_record(instrument, fetch=mock_fetch)
        record["rescreen"] = True
        record["rescreen_kind"] = "rolling"
        record["rolling_tier"] = pick.get("tier")
        apply_completion(state, record, library_root=root)
        if persist:
            write_name_artifact(root, record)
        tier = str(pick.get("tier") or "unknown")
        tiers[tier] = tiers.get(tier, 0) + 1
        results.append(
            {
                "t212_ticker": record.get("t212_ticker"),
                "tier": tier,
                "signal": _row_signal(record),
                "seconds": record.get("seconds"),
            }
        )
    if persist:
        save_state(state, root)
    projection = project_rolling_rescreen_slot(state, library_root=root)
    return {
        "ran": len(results),
        "results": results,
        "tiers": tiers,
        "persist": persist,
        "projection": projection,
    }


def explore_one(
    library_root: Path | None = None,
    *,
    fetch: FetchFn | None = None,
    instruments: list[dict[str, Any]] | None = None,
    held: set[str] | None = None,
) -> dict[str, Any]:
    """Take one unheld STOCK, or one resolved home listing that needs another screen.

    The fetch runs before the state file is reloaded, so a handoff that finished
    while this name was screening is still there when the screen is saved.
    """
    root = Path(library_root) if library_root is not None else DEFAULT_LIBRARY_ROOT
    state = _load_ready_state(root)
    if instruments is None:
        from value_investor.t212_coverage import load_catalogue_index

        index = load_catalogue_index(root)
        if not isinstance(index, dict):
            return {
                "action": "idle",
                "reason": "no_catalogue",
                "completed": len(state.get("completed") or []),
            }
        instruments = _instrument_rows(index)
    held_keys = held if held is not None else load_held_keys(root)
    pick_home = pick_home_rescreen(state, instruments, library_root=root, held=held_keys)
    rescreen_kind = "home" if isinstance(pick_home.get("instrument"), dict) else None
    completed = {str(item).upper() for item in (state.get("completed") or [])}
    pick_roll: dict[str, Any] | None = None
    if rescreen_kind is None:
        chosen_first = next_unheld(instruments, held=held_keys, completed=completed)
        if isinstance(chosen_first, dict):
            chosen = chosen_first
            rescreen_kind = "first"
        elif rolling_rescreen_budget_remaining(state) > 0:
            pick_roll = pick_rolling_rescreen(state, instruments, library_root=root, held=held_keys)
            if isinstance(pick_roll.get("instrument"), dict):
                chosen = pick_roll["instrument"]
                rescreen_kind = "rolling"
            else:
                chosen = None
        else:
            chosen = None
    else:
        chosen = pick_home.get("instrument")
    if not isinstance(chosen, dict):
        if pick_home.get("checked") or pick_home.get("complete"):
            fresh = _load_ready_state(root)
            _apply_rescreen_progress(fresh, pick_home)
            save_state(fresh, root)
        reason = "catalogue_covered"
        if pick_roll and pick_roll.get("reason") == "rolling_budget_spent":
            reason = "rolling_budget_spent"
        return {
            "action": "idle",
            "reason": reason,
            "completed": len(completed),
            "venues": list(VENUE_ORDER),
        }
    walker = fetch or (lambda instrument: default_walk(instrument, library_root=root))
    record = _fetch_record(chosen, fetch=walker)
    if rescreen_kind in {"home", "rolling"}:
        record["rescreen"] = True
        record["rescreen_kind"] = rescreen_kind
        if rescreen_kind == "rolling":
            record["rolling_tier"] = pick_roll.get("tier") if pick_roll else None
    fresh = _load_ready_state(root)
    _apply_rescreen_progress(fresh, pick_home)
    if rescreen_kind == "home":
        _remove_completed(fresh, str(record.get("t212_ticker") or ""), pick_home.get("previous"))
    queued = apply_completion(
        fresh,
        record,
        skipped_held=count_skipped_held(instruments, held_keys),
        library_root=root,
    )
    save_state(fresh, root)
    write_name_artifact(root, record)
    if queued is not None:
        record["handoff_saved"] = True
    return {"action": "ran", **record}


def queue_handoff(state: dict[str, Any], record: dict[str, Any]) -> dict[str, Any] | None:
    """Record a buy or strong buy for the separate ingest routine."""
    screen = record.get("screen")
    if not isinstance(screen, dict) or not screen.get("fits"):
        return None
    signal = str(screen.get("signal") or "")
    if signal not in BUY_SIGNALS:
        return None
    ticker = str(record.get("t212_ticker") or "").strip()
    if not ticker:
        return None
    handoffs = [row for row in (state.get("handoffs") or []) if isinstance(row, dict)]
    for row in handoffs:
        if str(row.get("t212_ticker") or "").upper() == ticker.upper():
            if record.get("rescreen"):
                row["signal"] = signal
                _copy_home_handoff_fields(row, record)
            record["handoff"] = {
                "status": row.get("status") or "pending",
                "signal": row.get("signal") or signal,
                "t212_ticker": ticker,
            }
            return row
    item = {
        "t212_ticker": ticker,
        "yahoo": record.get("quoted_yahoo") or record.get("yahoo"),
        "name": record.get("name"),
        "signal": signal,
        "status": "pending",
        "queued_at": record.get("at"),
    }
    _copy_home_handoff_fields(item, record)
    handoffs.append(item)
    state["handoffs"] = handoffs
    record["handoff"] = {"status": "pending", "signal": signal, "t212_ticker": ticker}
    state["last"] = record
    return item


def _stamp_screen_fields(record: dict[str, Any]) -> None:
    """Every new row keeps ticker, venue, total seconds, screen seconds, signal, outcome."""
    screen = record.get("screen") if isinstance(record.get("screen"), dict) else None
    if screen is None:
        record["screen_seconds"] = None
        record["signal"] = None
        return
    record["screen_seconds"] = screen.get("seconds")
    record["signal"] = screen.get("signal")


def _row_screen_seconds(row: dict[str, Any]) -> float | None:
    if row.get("screen_seconds") is not None:
        try:
            return float(row["screen_seconds"])
        except (TypeError, ValueError):
            return None
    screen = row.get("screen")
    if isinstance(screen, dict) and screen.get("seconds") is not None:
        try:
            return float(screen["seconds"])
        except (TypeError, ValueError):
            return None
    return None


def _row_signal(row: dict[str, Any]) -> str | None:
    if row.get("signal") is not None:
        return str(row["signal"])
    screen = row.get("screen")
    if isinstance(screen, dict) and screen.get("signal") is not None:
        return str(screen["signal"])
    return None


def _empty_totals() -> dict[str, Any]:
    return {
        "screened": 0,
        "signals": {},
        "signals_n": 0,
        "screen_seconds_sum": 0.0,
        "screen_seconds_n": 0,
        "outcomes": {},
    }


def _add_row_to_totals(state: dict[str, Any], record: dict[str, Any]) -> None:
    totals = state.get("totals")
    if not isinstance(totals, dict):
        totals = _empty_totals()
    signals = totals.get("signals")
    if not isinstance(signals, dict):
        signals = {}
    signal = _row_signal(record)
    key = signal if signal else "none"
    signals[key] = int(signals.get(key) or 0) + 1
    totals["signals"] = signals
    totals["signals_n"] = int(totals.get("signals_n") or 0) + 1
    seconds = _row_screen_seconds(record)
    if seconds is not None:
        totals["screen_seconds_sum"] = float(totals.get("screen_seconds_sum") or 0.0) + seconds
        totals["screen_seconds_n"] = int(totals.get("screen_seconds_n") or 0) + 1
    outcomes = totals.get("outcomes")
    if not isinstance(outcomes, dict):
        outcomes = {}
    outcome = str(record.get("outcome") or "unknown")
    outcomes[outcome] = int(outcomes.get(outcome) or 0) + 1
    totals["outcomes"] = outcomes
    state["totals"] = totals


def _backfill_totals_from_runs(state: dict[str, Any]) -> None:
    """Count rows already on file once, when the saved runs still cover them."""
    totals = state.get("totals") if isinstance(state.get("totals"), dict) else None
    completed = [str(item).upper() for item in (state.get("completed") or []) if str(item).strip()]
    already = int((totals or {}).get("signals_n") or 0)
    if totals is not None and already == len(completed):
        return
    if already > 0:
        return
    by_ticker: dict[str, dict[str, Any]] = {}
    for row in state.get("runs") or []:
        if not isinstance(row, dict):
            continue
        token = str(row.get("t212_ticker") or "").upper()
        if token:
            by_ticker[token] = row
    if any(token not in by_ticker for token in completed):
        return
    state["totals"] = _empty_totals()
    for token in completed:
        _add_row_to_totals(state, by_ticker[token])
    state["totals"]["screened"] = len(completed)


def _update_totals_on_rescreen(
    state: dict[str, Any],
    previous: dict[str, Any] | None,
    record: dict[str, Any],
) -> None:
    if isinstance(previous, dict):
        _subtract_row_from_totals(state, previous)
    _add_row_to_totals(state, record)


def apply_completion(
    state: dict[str, Any],
    record: dict[str, Any],
    *,
    skipped_held: int | None = None,
    library_root: Path | None = None,
) -> dict[str, Any] | None:
    """Merge one screen onto ``state``. Does not drop a handoff it did not queue."""
    _backfill_totals_from_runs(state)
    ticker = str(record.get("t212_ticker") or "").strip()
    token = ticker.upper()
    completed = [str(item).upper() for item in (state.get("completed") or []) if str(item).strip()]
    if token and token not in completed:
        completed.append(token)
        _add_row_to_totals(state, record)
    state["completed"] = completed
    if isinstance(state.get("totals"), dict):
        state["totals"]["screened"] = len(completed)
    runs = [row for row in (state.get("runs") or []) if isinstance(row, dict)]
    slim = {key: value for key, value in record.items() if key != "filings"}
    stamp = str(record.get("at") or "")
    if not any(
        str(row.get("t212_ticker") or "") == ticker and str(row.get("at") or "") == stamp
        for row in runs
    ):
        runs.append(slim)
    state["runs"] = runs[-40:]
    root = Path(library_root) if library_root is not None else DEFAULT_LIBRARY_ROOT
    rescreen_kind = str(record.get("rescreen_kind") or "")
    queued: dict[str, Any] | None
    if rescreen_kind == "rolling":
        previous = _read_name_artifact(root, ticker) or _row_for(state, token)
        _apply_tier_transition(state, record)
        queued = _handoff_by_token(state).get(token)
        _update_totals_on_rescreen(state, previous, record)
        _record_rolling_rescreen(state)
        append_screen_history(root, record)
    elif rescreen_kind == "home" and record.get("rescreen"):
        _drop_unfiled_handoff(state, ticker)
        queued = queue_handoff(state, record)
    else:
        queued = queue_handoff(state, record)
    state["last"] = record
    state["updated_at"] = record.get("at")
    state["schema_version"] = 1
    if skipped_held is not None:
        state["skipped_held"] = int(skipped_held)
    return queued


def _handoff_ingest_eligible(
    row: dict[str, Any],
    *,
    library_root: Path | None = None,
) -> bool:
    if not catalogue_handoff_in_parity_scope(row):
        return False
    status = str(row.get("status") or "")
    if status == "pending":
        return True
    if status not in {"done", "error"}:
        return False
    summary = filings_summary_of(row)
    passes = int(row.get("ingest_no_improve_passes") or 0)
    if classify_catalogue_set_aside_reason(
        row, summary, no_improve_passes=passes, library_root=library_root
    ):
        return False
    return catalogue_handoff_bucket(row, summary, library_root=library_root) == "open_fillable"


def _handoff_ingest_sort_key(
    row: dict[str, Any],
    *,
    library_root: Path | None = None,
) -> tuple[Any, ...]:
    from value_investor.catalogue_research_queue import catalogue_overlay_sort_key

    summary = filings_summary_of(row)
    pending_first = 0 if str(row.get("status") or "") == "pending" else 1
    no_improve = int(row.get("ingest_no_improve_passes") or 0)
    pseudo = {
        "key_filing_bodies": catalogue_key_bodies_parity(summary),
        "signal": row.get("signal"),
        "ticker": str(row.get("t212_ticker") or ""),
    }
    return (pending_first, no_improve, catalogue_overlay_sort_key(pseudo))


def select_next_catalogue_handoff_ingest(
    state: dict[str, Any] | None,
    *,
    library_root: Path | None = None,
) -> tuple[dict[str, Any] | None, int]:
    handoffs = [row for row in (state or {}).get("handoffs") or [] if isinstance(row, dict)]
    eligible = [row for row in handoffs if _handoff_ingest_eligible(row, library_root=library_root)]
    if not eligible:
        return None, 0
    eligible.sort(key=lambda row: _handoff_ingest_sort_key(row, library_root=library_root))
    return eligible[0], len(eligible)


def run_one_handoff(
    library_root: Path | None = None,
    *,
    ingest: Callable[[dict[str, Any], dict[str, Any], Path], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Ingest one queued buy. Stream 2 loops this. Stream 1 does not call it.

    The ingest runs before the state file is reloaded, so a screen saved during
    the parse stays on the cursor.
    """
    root = Path(library_root) if library_root is not None else DEFAULT_LIBRARY_ROOT
    state = _load_ready_state(root)
    pending, queue_depth = select_next_catalogue_handoff_ingest(state, library_root=root)
    if pending is None:
        return {"action": "idle", "reason": "no_handoff", "pending": 0, "deepen_queue": 0}
    deepen = str(pending.get("status") or "") != "pending"
    ticker = str(pending.get("t212_ticker") or "")
    instrument = _handoff_instrument(pending)
    screen = {"signal": pending.get("signal"), "fits": True}
    started = time.perf_counter()
    body_improved = 0
    update: dict[str, Any]
    try:
        runner = ingest or default_full_ingest
        raw = runner(instrument, screen, root)
        update = {
            "status": "done",
            "ingest": _slim_ingest(raw if isinstance(raw, dict) else {}, seconds=0.0),
        }
    except Exception as exc:  # noqa: BLE001 — a failed handoff stays visible and is not retried here
        update = {
            "status": "error",
            "error": str(exc),
            "ingest": {"error": str(exc)},
        }
    ingest_row = update.get("ingest")
    if not isinstance(ingest_row, dict):
        ingest_row = {}
        update["ingest"] = ingest_row
    ingest_row["seconds"] = round(time.perf_counter() - started, 3)
    update["finished_at"] = datetime.now(UTC).isoformat()
    fresh = _load_ready_state(root)
    row = next(
        (
            item
            for item in (fresh.get("handoffs") or [])
            if isinstance(item, dict)
            and str(item.get("t212_ticker") or "").upper() == ticker.upper()
        ),
        None,
    )
    if row is None:
        return {"action": "idle", "reason": "no_handoff", "pending": 0, "deepen_queue": queue_depth}
    before_summary = filings_summary_of(row)
    if deepen:
        row["status"] = "pending"
    row, changed = _apply_handoff_update(fresh, ticker, update)
    if row is None:
        return {"action": "idle", "reason": "no_handoff", "pending": 0, "deepen_queue": queue_depth}
    body_improved = 0
    if changed and update.get("status") == "done":
        ingest_summary = (
            (row.get("ingest") or {}).get("filings_summary")
            if isinstance(row.get("ingest"), dict)
            else None
        )
        summary = dict(ingest_summary) if isinstance(ingest_summary, dict) else {}
        before_bodies = _summary_int(before_summary, "with_body")
        after_bodies = _summary_int(summary, "with_body")
        body_improved = max(0, after_bodies - before_bodies)
        update_catalogue_handoff_after_ingest(
            row,
            before_summary=before_summary,
            after_summary=summary,
            improved=body_improved,
            library_root=root,
        )
    if not changed:
        idle = {key: value for key, value in row.items() if key != "_unchanged"}
        return {"action": "idle", "reason": "already_finished", **idle}
    save_state(fresh, root)
    out = {
        "action": "ran",
        "improved": body_improved,
        "deepen": deepen,
        "deepen_queue": queue_depth,
    }
    out.update(row)
    return out


def _summary_int(summary: dict[str, Any], key: str) -> int:
    try:
        return int(summary.get(key) or 0)
    except (TypeError, ValueError):
        return 0


def filings_summary_of(row: dict[str, Any] | None) -> dict[str, Any]:
    """Filing counts stored on a handoff, if the last ingest wrote them."""
    if not isinstance(row, dict):
        return {}
    ingest = row.get("ingest")
    if isinstance(ingest, dict) and isinstance(ingest.get("filings_summary"), dict):
        return dict(ingest["filings_summary"])
    summary = row.get("filings_summary")
    return dict(summary) if isinstance(summary, dict) else {}


def catalogue_all_bodies_parity(summary: dict[str, Any] | None) -> bool:
    """Strict rule: every indexed filing has a body and at least three bodies."""
    row = summary if isinstance(summary, dict) else {}
    total = _summary_int(row, "total")
    with_body = _summary_int(row, "with_body")
    if "indexed_without_body" in row:
        indexed_without_body = _summary_int(row, "indexed_without_body")
    else:
        indexed_without_body = max(total - with_body, 0)
    return (
        total > 0
        and indexed_without_body == 0
        and with_body >= total
        and with_body >= FILING_PARITY_MIN_BODIES
    )


def catalogue_key_bodies_parity(summary: dict[str, Any] | None) -> bool:
    """F9-B key bodies on a ``filings_summary`` row (annual + interim when filed)."""
    from value_investor.filings_index_dating import key_bodies

    row = summary if isinstance(summary, dict) else {}
    return bool(key_bodies({"summary": row}))


def catalogue_filing_parity(summary: dict[str, Any] | None) -> bool:
    """Catalogue completion uses key bodies, not strict all-bodies parity."""
    return catalogue_key_bodies_parity(summary)


def catalogue_parity_fields(summary: dict[str, Any] | None) -> dict[str, bool]:
    return {
        "filing_parity": catalogue_key_bodies_parity(summary),
        "all_bodies": catalogue_all_bodies_parity(summary),
    }


def _handoff_yahoo(row: dict[str, Any]) -> str:
    return str(row.get("yahoo") or "").strip().upper()


def _handoff_venue(row: dict[str, Any]) -> str | None:
    return t212_venue(str(row.get("t212_ticker") or ""))


def _filing_hold(row: dict[str, Any]) -> dict[str, Any] | None:
    hold = row.get("filing_hold")
    return dict(hold) if isinstance(hold, dict) else None


def catalogue_awaiting_home_listing(
    row: dict[str, Any],
    summary: dict[str, Any] | None = None,
    *,
    library_root: Path | None = None,
) -> bool:
    """Second listings stay on the queue until home-listing lookup resolves them."""
    hold = _filing_hold(row)
    if hold and str(hold.get("reason") or "") == FILING_HOLD_AWAITING_HOME:
        return True
    return catalogue_is_second_listing(row, summary, library_root=library_root)


def handoff_set_aside(row: dict[str, Any]) -> dict[str, Any] | None:
    aside = row.get("set_aside")
    return dict(aside) if isinstance(aside, dict) else None


def catalogue_handoff_set_aside(row: dict[str, Any]) -> bool:
    aside = handoff_set_aside(row)
    return bool(aside and str(aside.get("reason") or "") in SET_ASIDE_REASONS)


def _catalogue_ingest_attempted(row: dict[str, Any]) -> bool:
    return str(row.get("status") or "") in {"done", "error"}


def classify_catalogue_set_aside_reason(
    row: dict[str, Any],
    summary: dict[str, Any] | None,
    *,
    no_improve_passes: int = 0,
    library_root: Path | None = None,
) -> str | None:
    """Reason to park a name off the slot rotation, or None if it stays active."""
    if catalogue_awaiting_home_listing(row, summary, library_root=library_root):
        return None
    if catalogue_key_bodies_parity(summary):
        return None
    total = _summary_int(summary or {}, "total")
    venue = _handoff_venue(row)
    country = handoff_isin_country(row, library_root)
    if total <= 0 and _catalogue_ingest_attempted(row):
        if catalogue_is_second_listing(row, summary, library_root=library_root):
            return None
        if (
            venue == "US"
            and country == "US"
            and not _us_adr_style_yahoo_symbol(_handoff_yahoo(row))
        ):
            return "no_filing_source_us_otc"
        if venue == "DE" and country == "DE":
            return "no_filing_source_de_domestic"
        if venue == "LSE" and country in _CATALOGUE_VENUE_HOME_ISIN["LSE"]:
            return "no_filing_source_lse"
    if (
        no_improve_passes >= SET_ASIDE_NO_IMPROVE_PASSES
        and total > 0
        and not catalogue_key_bodies_parity(summary)
    ):
        return "no_body_after_n_passes"
    if (
        no_improve_passes >= SET_ASIDE_NO_IMPROVE_PASSES
        and total <= 0
        and _catalogue_ingest_attempted(row)
        and not catalogue_is_second_listing(row, summary, library_root=library_root)
    ):
        return "no_filing_after_n_passes"
    return None


def _revisit_trigger_for_set_aside(reason: str) -> str:
    if reason == "no_filing_source_us_otc":
        return "new_us_otc_filing_fetcher_or_catalogue_refresh"
    if reason == "no_filing_source_de_domestic":
        return "new_de_domestic_filing_fetcher_or_catalogue_refresh"
    if reason == "no_filing_source_lse":
        return "new_lse_filing_fetcher_or_catalogue_refresh"
    if reason == "no_body_after_n_passes":
        return "catalogue_refresh_or_ingest_source_improvement"
    if reason == "no_filing_after_n_passes":
        return "catalogue_refresh_or_ingest_source_improvement"
    return "catalogue_refresh"


def apply_catalogue_filing_hold(
    row: dict[str, Any],
    summary: dict[str, Any] | None,
    *,
    library_root: Path | None = None,
) -> None:
    if catalogue_awaiting_home_listing(
        row, summary, library_root=library_root
    ) and not catalogue_key_bodies_parity(summary):
        if not _filing_hold(row):
            row["filing_hold"] = {
                "reason": FILING_HOLD_AWAITING_HOME,
                "at": datetime.now(UTC).isoformat(),
                "revisit_trigger": "home_listing_lookup_resolved",
            }
    else:
        row.pop("filing_hold", None)


def apply_catalogue_set_aside(
    row: dict[str, Any],
    summary: dict[str, Any] | None,
    *,
    no_improve_passes: int = 0,
    library_root: Path | None = None,
) -> None:
    if catalogue_key_bodies_parity(summary):
        row.pop("set_aside", None)
        row.pop("ingest_no_improve_passes", None)
        return
    reason = classify_catalogue_set_aside_reason(
        row, summary, no_improve_passes=no_improve_passes, library_root=library_root
    )
    if reason is None:
        row.pop("set_aside", None)
        return
    row["set_aside"] = {
        "reason": reason,
        "at": datetime.now(UTC).isoformat(),
        "revisit_trigger": _revisit_trigger_for_set_aside(reason),
        "passes_without_improvement": int(no_improve_passes or 0),
    }


def refresh_catalogue_handoff_fields(
    row: dict[str, Any], *, library_root: Path | None = None
) -> dict[str, bool]:
    summary = filings_summary_of(row)
    flags = catalogue_parity_fields(summary)
    isin = handoff_isin(row, library_root)
    if isin:
        row["isin"] = isin
    row["filing_parity"] = flags["filing_parity"]
    row["all_bodies"] = flags["all_bodies"]
    passes = int(row.get("ingest_no_improve_passes") or 0)
    if flags["filing_parity"]:
        row.pop("set_aside", None)
        row.pop("filing_hold", None)
        row.pop("ingest_no_improve_passes", None)
    else:
        apply_catalogue_filing_hold(row, summary, library_root=library_root)
        apply_catalogue_set_aside(row, summary, no_improve_passes=passes, library_root=library_root)
    return flags


def catalogue_handoff_bucket(
    row: dict[str, Any],
    summary: dict[str, Any] | None,
    *,
    library_root: Path | None = None,
) -> str:
    """Mutually exclusive bucket precedence: complete → awaiting → set_aside → open."""
    if catalogue_key_bodies_parity(summary):
        return "at_parity"
    if catalogue_awaiting_home_listing(row, summary, library_root=library_root):
        return "awaiting_home_listing"
    if catalogue_handoff_set_aside(row):
        return "set_aside"
    return "open_fillable"


def update_catalogue_handoff_after_ingest(
    row: dict[str, Any],
    *,
    before_summary: dict[str, Any],
    after_summary: dict[str, Any],
    improved: int,
    library_root: Path | None = None,
) -> dict[str, bool]:
    before_bodies = _summary_int(before_summary, "with_body")
    after_bodies = _summary_int(after_summary, "with_body")
    if improved > 0 or after_bodies > before_bodies:
        row["ingest_no_improve_passes"] = 0
    elif _catalogue_ingest_attempted(row):
        row["ingest_no_improve_passes"] = int(row.get("ingest_no_improve_passes") or 0) + 1
    ingest = row.get("ingest")
    if isinstance(ingest, dict):
        ingest["filings_summary"] = dict(after_summary)
    return refresh_catalogue_handoff_fields(row, library_root=library_root)


def catalogue_parity_rollups(
    state: dict[str, Any] | None,
    *,
    library_root: Path | None = None,
) -> dict[str, int]:
    payload = state if isinstance(state, dict) else {}
    counts: dict[str, int] = {
        "buy_tier": 0,
        "at_parity": 0,
        "open_fillable": 0,
        "awaiting_home_listing": 0,
        "set_aside": 0,
    }
    by_reason: dict[str, int] = {}
    for row in payload.get("handoffs") or []:
        if not isinstance(row, dict):
            continue
        if str(row.get("signal") or "") not in BUY_SIGNALS:
            continue
        if str(row.get("status") or "") == "left_tier":
            continue
        counts["buy_tier"] += 1
        summary = filings_summary_of(row)
        bucket = catalogue_handoff_bucket(row, summary, library_root=library_root)
        counts[bucket] += 1
        if bucket == "set_aside":
            reason = str((handoff_set_aside(row) or {}).get("reason") or "unknown")
            by_reason[reason] = by_reason.get(reason, 0) + 1
    for key, value in sorted(by_reason.items()):
        counts[f"set_aside_{key}"] = value
    return counts


def _buy_tier_handoffs(state: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        row
        for row in (state.get("handoffs") or [])
        if isinstance(row, dict) and str(row.get("signal") or "") in BUY_SIGNALS
    ]


def _stored_complete_key_regression_reason(summary: dict[str, Any]) -> str:
    """Why a strict-complete handoff fails F9-B key bodies (not N295)."""
    pc = summary.get("period_coverage") or {}
    annual = pc.get("annual") or {}
    interim = pc.get("interim") or {}
    other = pc.get("other") or {}
    annual_bodies = int(annual.get("with_body") or 0)
    interim_total = int(interim.get("total") or 0)
    interim_bodies = int(interim.get("with_body") or 0)
    other_total = int(other.get("total") or 0)
    if annual_bodies >= 1:
        if interim_total > 0 and interim_bodies < 1:
            return "interim_indexed_no_body"
        return "other_key_bind_miss"
    if interim_total > 0 and other_total > 0:
        return "no_annual_only_interim_and_other_indexed"
    if interim_total > 0:
        return "no_annual_only_interim_indexed"
    if other_total > 0:
        return "no_annual_only_other_indexed"
    return "no_annual_in_period_coverage"


def catalogue_parity_migration_metrics(
    rows: list[dict[str, Any]],
    *,
    library_root: Path | None = None,
) -> dict[str, Any]:
    """Snapshot counts before rewriting handoff parity fields."""
    del library_root
    stored_filing_parity_true = sum(1 for row in rows if row.get("filing_parity") is True)
    strict_all_bodies = 0
    key_bodies = 0
    us_partial_not_strict: list[dict[str, Any]] = []
    for row in rows:
        summary = filings_summary_of(row)
        if catalogue_all_bodies_parity(summary):
            strict_all_bodies += 1
        if catalogue_key_bodies_parity(summary):
            key_bodies += 1
        if _handoff_venue(row) != "US":
            continue
        total = _summary_int(summary, "total")
        with_body = _summary_int(summary, "with_body")
        if total > 0 and with_body < total and not catalogue_all_bodies_parity(summary):
            us_partial_not_strict.append(row)
    newly_key_from_us_partial = sum(
        1
        for row in us_partial_not_strict
        if catalogue_key_bodies_parity(filings_summary_of(row))
        and not catalogue_all_bodies_parity(filings_summary_of(row))
    )
    still_open_us_partial = sum(
        1
        for row in us_partial_not_strict
        if not catalogue_key_bodies_parity(filings_summary_of(row))
    )
    missing_annual = sum(
        1
        for row in us_partial_not_strict
        if not catalogue_key_bodies_parity(filings_summary_of(row))
        and int(
            ((filings_summary_of(row).get("period_coverage") or {}).get("annual") or {}).get(
                "with_body"
            )
            or 0
        )
        < 1
    )
    regression_reasons: dict[str, int] = {}
    regression_examples: dict[str, list[dict[str, str]]] = {}
    key_not_stored = 0
    for row in rows:
        summary = filings_summary_of(row)
        stored = row.get("filing_parity") is True
        key = catalogue_key_bodies_parity(summary)
        if not stored and key:
            key_not_stored += 1
        if not stored or key:
            continue
        reason = _stored_complete_key_regression_reason(summary)
        regression_reasons[reason] = regression_reasons.get(reason, 0) + 1
        bucket = regression_examples.setdefault(reason, [])
        if len(bucket) < 3:
            bucket.append(
                {
                    "t212_ticker": str(row.get("t212_ticker") or ""),
                    "yahoo": str(row.get("yahoo") or ""),
                }
            )
    net_key_gain = key_bodies - stored_filing_parity_true
    return {
        "stored_filing_parity_true": stored_filing_parity_true,
        "strict_all_bodies_rule": strict_all_bodies,
        "key_bodies_rule": key_bodies,
        "key_complete_not_stored_field": key_not_stored,
        "stored_complete_regression_from_key_bodies": sum(regression_reasons.values()),
        "stored_complete_regression_reasons": regression_reasons,
        "stored_complete_regression_examples": regression_examples,
        "net_key_body_gain_vs_stored_field": net_key_gain,
        "us_listed_partial_not_strict": len(us_partial_not_strict),
        "us_listed_partial_newly_key_complete": newly_key_from_us_partial,
        "us_listed_partial_still_open": still_open_us_partial,
        "us_listed_partial_still_open_missing_annual_body": missing_annual,
    }


def migrate_catalogue_filing_parity_state(
    state: dict[str, Any],
    *,
    library_root: Path | None = None,
) -> dict[str, Any]:
    """Recompute parity / set-aside fields on handoffs without re-ingesting."""
    root = Path(library_root) if library_root is not None else DEFAULT_LIBRARY_ROOT
    rows = _buy_tier_handoffs(state)
    before_metrics = catalogue_parity_migration_metrics(rows, library_root=root)
    before_rollups = catalogue_parity_rollups(state, library_root=root)
    for row in rows:
        refresh_catalogue_handoff_fields(row, library_root=root)
    after_rollups = catalogue_parity_rollups(state, library_root=root)
    state["catalogue_parity_migrated_at"] = datetime.now(UTC).isoformat()
    return {
        "before": before_metrics,
        "before_rollups": before_rollups,
        "after": after_rollups,
    }


def migrate_catalogue_filing_parity(
    library_root: Path | None = None,
    *,
    persist: bool = True,
) -> dict[str, Any]:
    root = Path(library_root) if library_root is not None else DEFAULT_LIBRARY_ROOT
    reset_catalogue_instrument_index_cache()
    state = load_state(root)
    report = migrate_catalogue_filing_parity_state(state, library_root=root)
    if persist:
        save_state(state, root)
    report["persisted"] = bool(persist)
    return report


def catalogue_buy_tier_rows(state: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Queued buy and strong_buy names that are not yet at filing parity.

    Pending rows come first. Hold, sell, parity-complete, and set-aside names stay
    out. Names awaiting home-listing resolution stay in rotation.
    """
    payload = state if isinstance(state, dict) else {}
    rank = {"pending": 0, "error": 1, "done": 2}
    rows: list[dict[str, Any]] = []
    for row in payload.get("handoffs") or []:
        if not isinstance(row, dict):
            continue
        signal = str(row.get("signal") or "")
        if signal not in BUY_SIGNALS:
            continue
        if str(row.get("status") or "") == "left_tier":
            continue
        summary = filings_summary_of(row)
        if catalogue_filing_parity(summary):
            continue
        if catalogue_handoff_set_aside(row):
            continue
        rows.append(row)
    rows.sort(
        key=lambda row: (
            rank.get(str(row.get("status") or ""), 3),
            str(row.get("t212_ticker") or ""),
        )
    )
    return rows


def work_catalogue_buy_toward_parity(
    library_root: Path | None,
    ticker: str,
    *,
    ingest: Callable[[dict[str, Any], dict[str, Any], Path], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Fetch filings for one queued buy or strong_buy. Does not open a book.

    The name must already be on the handoff queue. A successful pass stores the
    new filing counts on that row. A second pass is allowed while parity is
    still open, which the one-shot handoff does not do.
    """
    root = Path(library_root) if library_root is not None else DEFAULT_LIBRARY_ROOT
    token = str(ticker or "").strip()
    state = _load_ready_state(root)
    row = next(
        (
            item
            for item in (state.get("handoffs") or [])
            if isinstance(item, dict)
            and str(item.get("t212_ticker") or "").upper() == token.upper()
        ),
        None,
    )
    if row is None:
        return {"action": "idle", "reason": "not_buy_tier", "targets": 0, "ticker": token}
    signal = str(row.get("signal") or "")
    if signal not in BUY_SIGNALS:
        return {
            "action": "idle",
            "reason": "not_buy_tier",
            "targets": 0,
            "ticker": token,
            "signal": signal,
        }
    before_summary = filings_summary_of(row)
    if catalogue_handoff_set_aside(row):
        return {
            "action": "idle",
            "reason": "set_aside",
            "targets": 0,
            "improved": 0,
            "filing_parity": bool(row.get("filing_parity")),
            "set_aside": handoff_set_aside(row),
            "ticker": token,
            "signal": signal,
        }
    if catalogue_filing_parity(before_summary):
        return {
            "action": "idle",
            "reason": "filing_parity",
            "targets": 0,
            "improved": 0,
            "filing_parity": True,
            "ticker": token,
            "signal": signal,
        }
    before = _summary_int(before_summary, "with_body")
    started = time.perf_counter()
    try:
        runner = ingest or default_full_ingest
        raw = runner(
            _handoff_instrument(row),
            {"signal": signal, "fits": True},
            root,
        )
    except Exception as exc:  # noqa: BLE001 — one name must not drop the rest of the slot
        seconds = round(time.perf_counter() - started, 3)
        fresh = _load_ready_state(root)
        current = next(
            (
                item
                for item in (fresh.get("handoffs") or [])
                if isinstance(item, dict)
                and str(item.get("t212_ticker") or "").upper() == token.upper()
            ),
            None,
        )
        if current is not None:
            current["status"] = "error"
            current["error"] = str(exc)
            current["finished_at"] = datetime.now(UTC).isoformat()
            fresh["updated_at"] = current["finished_at"]
            save_state(fresh, root)
        return {
            "action": "idle",
            "reason": "error",
            "targets": 0,
            "improved": 0,
            "filing_parity": False,
            "runtime_cutoff": False,
            "seconds": seconds,
            "ticker": token,
            "signal": signal,
            "error": str(exc),
        }
    summary = raw.get("filings_summary") if isinstance(raw, dict) else {}
    if not isinstance(summary, dict):
        summary = {}
    after = _summary_int(summary, "with_body")
    seconds = round(time.perf_counter() - started, 3)
    fresh = _load_ready_state(root)
    current = next(
        (
            item
            for item in (fresh.get("handoffs") or [])
            if isinstance(item, dict)
            and str(item.get("t212_ticker") or "").upper() == token.upper()
        ),
        None,
    )
    if current is None:
        return {"action": "idle", "reason": "not_buy_tier", "targets": 0, "ticker": token}
    current["ingest"] = _slim_ingest(raw if isinstance(raw, dict) else {}, seconds=seconds)
    current["status"] = "done"
    current.pop("error", None)
    flags = update_catalogue_handoff_after_ingest(
        current,
        before_summary=before_summary,
        after_summary=summary,
        improved=max(0, after - before),
        library_root=root,
    )
    parity = bool(flags["filing_parity"])
    current["finished_at"] = datetime.now(UTC).isoformat()
    fresh["updated_at"] = current["finished_at"]
    save_state(fresh, root)
    return {
        "action": "ran",
        "reason": "catalogue_buy_tier",
        "targets": 1,
        "improved": 1 if after > before else 0,
        "filing_parity": parity,
        "all_bodies": bool(flags.get("all_bodies")),
        "set_aside": handoff_set_aside(current),
        "runtime_cutoff": False,
        "seconds": seconds,
        "t212_ticker": token,
        "ticker": token,
        "signal": signal,
        "market": "catalogue_buy_tier",
    }


def _apply_handoff_update(
    state: dict[str, Any],
    ticker: str,
    update: dict[str, Any],
) -> tuple[dict[str, Any] | None, bool]:
    handoffs = [row for row in (state.get("handoffs") or []) if isinstance(row, dict)]
    row = next(
        (item for item in handoffs if str(item.get("t212_ticker") or "").upper() == ticker.upper()),
        None,
    )
    if row is None:
        return None, False
    if row.get("status") != "pending":
        return row, False
    row.update(update)
    if update.get("status") != "error":
        row.pop("error", None)
    state["handoffs"] = handoffs
    state["updated_at"] = update.get("finished_at")
    return row, True


_HANDOFF_RANK = {"pending": 0, "error": 1, "done": 2}


def _prefer_handoff(current: dict[str, Any], other: dict[str, Any]) -> dict[str, Any]:
    current_rank = _HANDOFF_RANK.get(str(current.get("status") or ""), 0)
    other_rank = _HANDOFF_RANK.get(str(other.get("status") or ""), 0)
    if other_rank > current_rank:
        winner, loser = other, current
    elif other_rank < current_rank:
        winner, loser = current, other
    else:
        other_at = str(other.get("finished_at") or other.get("queued_at") or "")
        current_at = str(current.get("finished_at") or current.get("queued_at") or "")
        winner, loser = (other, current) if other_at >= current_at else (current, other)
    merged = dict(loser)
    merged.update({key: value for key, value in winner.items() if value is not None})
    if isinstance(winner.get("ingest"), dict):
        merged["ingest"] = winner["ingest"]
    elif isinstance(loser.get("ingest"), dict):
        merged["ingest"] = loser["ingest"]
    if loser.get("queued_at") and not merged.get("queued_at"):
        merged["queued_at"] = loser["queued_at"]
    return merged


def _row_for(state: dict[str, Any], ticker: str) -> dict[str, Any] | None:
    token = ticker.upper()
    matches: list[dict[str, Any]] = []
    last = state.get("last")
    if isinstance(last, dict) and str(last.get("t212_ticker") or "").upper() == token:
        matches.append(last)
    for row in state.get("runs") or []:
        if isinstance(row, dict) and str(row.get("t212_ticker") or "").upper() == token:
            matches.append(row)
    if not matches:
        return None
    with_seconds = [row for row in matches if _row_screen_seconds(row) is not None]
    return with_seconds[-1] if with_seconds else matches[-1]


def _completed_tokens(state: dict[str, Any]) -> list[str]:
    completed: list[str] = []
    seen: set[str] = set()
    for item in state.get("completed") or []:
        token = str(item).upper()
        if token and token not in seen:
            seen.add(token)
            completed.append(token)
    return completed


def _merge_newer_epoch(winner: dict[str, Any], loser: dict[str, Any]) -> dict[str, Any]:
    """Keep the newer cursor. Do not union names scored on the previous epoch."""
    completed = _completed_tokens(winner)
    runs = [row for row in (winner.get("runs") or []) if isinstance(row, dict)]
    runs.sort(key=lambda row: str(row.get("at") or ""))
    handoffs = [dict(row) for row in (winner.get("handoffs") or []) if isinstance(row, dict)]
    totals = winner.get("totals") if isinstance(winner.get("totals"), dict) else None
    if totals is None:
        totals = _empty_totals()
    else:
        totals = {
            "screened": len(completed),
            "signals": dict(totals.get("signals") or {}),
            "signals_n": int(totals.get("signals_n") or 0),
            "screen_seconds_sum": float(totals.get("screen_seconds_sum") or 0.0),
            "screen_seconds_n": int(totals.get("screen_seconds_n") or 0),
            "outcomes": dict(totals.get("outcomes") or {}),
        }
    skipped = winner.get("skipped_held")
    if skipped is None:
        skipped = loser.get("skipped_held")
    updated = max(str(winner.get("updated_at") or ""), str(loser.get("updated_at") or "")) or None
    merged: dict[str, Any] = {
        "schema_version": 1,
        "cursor_epoch": _cursor_epoch(winner),
        "completed": completed,
        "runs": runs[-40:],
        "handoffs": handoffs,
        "last": winner.get("last") if isinstance(winner.get("last"), dict) else None,
        "updated_at": updated,
        "totals": totals,
    }
    reason = winner.get("cursor_reset_reason")
    if reason:
        merged["cursor_reset_reason"] = reason
    if skipped is not None:
        merged["skipped_held"] = skipped
    done = winner.get("home_rescreen_done")
    if isinstance(done, list) and done:
        merged["home_rescreen_done"] = [str(item).upper() for item in done if str(item).strip()]
    if winner.get("home_rescreen_complete"):
        merged["home_rescreen_complete"] = True
    progress_at = _later_stamp(
        winner.get("home_rescreen_progress_at"),
        loser.get("home_rescreen_progress_at"),
    )
    if progress_at:
        merged["home_rescreen_progress_at"] = progress_at
    return merged


def merge_states(base: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    """Union two catalogue states. A finished ingest wins over a stale pending row.

    A higher ``cursor_epoch`` replaces the older cursor, so names scored on the
    wrong Yahoo symbol are not unioned back after the rescreen starts.
    """
    base_epoch = _cursor_epoch(base)
    incoming_epoch = _cursor_epoch(incoming)
    if base_epoch != incoming_epoch:
        if incoming_epoch > base_epoch:
            return _merge_newer_epoch(incoming, base)
        return _merge_newer_epoch(base, incoming)
    completed: list[str] = []
    seen: set[str] = set()
    for source in (base, incoming):
        for item in source.get("completed") or []:
            token = str(item).upper()
            if token and token not in seen:
                seen.add(token)
                completed.append(token)
    by_ticker: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for source in (base, incoming):
        for row in source.get("handoffs") or []:
            if not isinstance(row, dict):
                continue
            key = str(row.get("t212_ticker") or "").upper()
            if not key:
                continue
            if key not in by_ticker:
                order.append(key)
                by_ticker[key] = dict(row)
            else:
                by_ticker[key] = _prefer_handoff(by_ticker[key], row)
    runs: list[dict[str, Any]] = []
    seen_runs: set[tuple[str, str]] = set()
    for source in (base, incoming):
        for row in source.get("runs") or []:
            if not isinstance(row, dict):
                continue
            key = (str(row.get("t212_ticker") or ""), str(row.get("at") or ""))
            if key in seen_runs:
                continue
            seen_runs.add(key)
            runs.append(row)
    runs.sort(key=lambda row: str(row.get("at") or ""))
    lasts = [row for row in (base.get("last"), incoming.get("last")) if isinstance(row, dict)]
    skipped = base.get("skipped_held")
    incoming_skipped = incoming.get("skipped_held")
    if str(incoming.get("updated_at") or "") >= str(base.get("updated_at") or ""):
        if incoming_skipped is not None:
            skipped = incoming_skipped
    elif skipped is None:
        skipped = incoming_skipped
    merged: dict[str, Any] = {
        "schema_version": 1,
        "cursor_epoch": base_epoch,
        "completed": completed,
        "runs": runs[-40:],
        "handoffs": [by_ticker[key] for key in order],
        "last": max(lasts, key=lambda row: str(row.get("at") or "")) if lasts else None,
        "updated_at": max(
            str(base.get("updated_at") or ""),
            str(incoming.get("updated_at") or ""),
        )
        or None,
        "totals": _merge_totals(base, incoming, completed),
    }
    reason = incoming.get("cursor_reset_reason") or base.get("cursor_reset_reason")
    if reason:
        merged["cursor_reset_reason"] = reason
    if skipped is not None:
        merged["skipped_held"] = skipped
    done = _union_rescreen_done(base, incoming)
    if done:
        merged["home_rescreen_done"] = done
    if base.get("home_rescreen_complete") and incoming.get("home_rescreen_complete"):
        merged["home_rescreen_complete"] = True
    progress_at = _later_stamp(
        base.get("home_rescreen_progress_at"),
        incoming.get("home_rescreen_progress_at"),
    )
    if progress_at:
        merged["home_rescreen_progress_at"] = progress_at
    return merged


def _later_stamp(*values: Any) -> str | None:
    best = ""
    for value in values:
        text = str(value or "")
        if text > best:
            best = text
    return best or None


def _stamp(value: Any) -> datetime | None:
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


def handoff_no_progress_stall_summary(
    state: dict[str, Any] | None,
    *,
    library_root: Path | None = None,
    warn_passes: int = 2,
) -> str | None:
    """Warn when open_fillable deepen rows keep recording no body progress."""
    if warn_passes < 1:
        return None
    stalled: list[str] = []
    for row in (state or {}).get("handoffs") or []:
        if not isinstance(row, dict):
            continue
        if str(row.get("signal") or "") not in BUY_SIGNALS:
            continue
        if str(row.get("status") or "") == "left_tier":
            continue
        passes = int(row.get("ingest_no_improve_passes") or 0)
        if passes < warn_passes:
            continue
        summary = filings_summary_of(row)
        if catalogue_handoff_bucket(row, summary, library_root=library_root) != "open_fillable":
            continue
        token = str(row.get("t212_ticker") or "").upper()
        if token:
            stalled.append(f"{token}({passes})")
    if not stalled:
        return None
    sample = ", ".join(stalled[:8])
    extra = len(stalled) - 8
    if extra > 0:
        sample = f"{sample}, +{extra} more"
    return (
        f"{len(stalled)} open fillable handoff(s) have ≥{warn_passes} deepen passes "
        f"without new filing bodies ({sample}). The handoff selector deprioritises "
        f"them and sets aside after {SET_ASIDE_NO_IMPROVE_PASSES} passes; investigate "
        f"stale fetchers or venue gaps."
    )


def home_rescreen_stall_summary(
    state: dict[str, Any] | None,
    home_listings: dict[str, Any] | None = None,
    *,
    now: datetime | None = None,
) -> str | None:
    """Warn text when the home re-screen has not moved for 24 hours.

    A retry row is not progress. The clock is ``home_rescreen_progress_at``,
    or the latest cached resolution that is not waiting on a retry.
    """
    if not isinstance(state, dict) or state.get("home_rescreen_complete"):
        return None
    if not _completed_tokens(state):
        return None
    moment = now or datetime.now(UTC)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    clock = _stamp(state.get("home_rescreen_progress_at"))
    if clock is None:
        clock = _latest_resolution_at(home_listings)
    if clock is None or moment - clock < HOME_RESCREEN_STALL_AFTER:
        return None
    done = len(state.get("home_rescreen_done") or [])
    hours = int((moment - clock).total_seconds() // 3600)
    return (
        f"Home re-screen last moved {hours}h ago ({clock.isoformat()}) "
        f"with {done} names done and candidates still open. "
        "A lookup failure backs off that name and the walk continues. "
        "This check does not fetch."
    )


def _latest_resolution_at(home_listings: dict[str, Any] | None) -> datetime | None:
    rows = home_listings.get("rows") if isinstance(home_listings, dict) else None
    if not isinstance(rows, dict):
        return None
    latest: datetime | None = None
    for row in rows.values():
        if not isinstance(row, dict) or row.get("retry") or "resolved" not in row:
            continue
        stamp = _stamp(row.get("at"))
        if stamp is not None and (latest is None or stamp > latest):
            latest = stamp
    return latest


def _union_rescreen_done(base: dict[str, Any], incoming: dict[str, Any]) -> list[str]:
    done: list[str] = []
    seen: set[str] = set()
    for source in (base, incoming):
        for item in source.get("home_rescreen_done") or []:
            token = str(item).upper()
            if token and token not in seen:
                seen.add(token)
                done.append(token)
    return done


def _merge_totals(
    base: dict[str, Any],
    incoming: dict[str, Any],
    completed: list[str],
) -> dict[str, Any]:
    base_completed = {str(item).upper() for item in (base.get("completed") or [])}
    incoming_completed = {str(item).upper() for item in (incoming.get("completed") or [])}
    base_totals = base.get("totals") if isinstance(base.get("totals"), dict) else None
    incoming_totals = incoming.get("totals") if isinstance(incoming.get("totals"), dict) else None
    if base_totals is not None:
        totals = {
            "screened": int(base_totals.get("screened") or 0),
            "signals": dict(base_totals.get("signals") or {}),
            "signals_n": int(base_totals.get("signals_n") or 0),
            "screen_seconds_sum": float(base_totals.get("screen_seconds_sum") or 0.0),
            "screen_seconds_n": int(base_totals.get("screen_seconds_n") or 0),
            "outcomes": dict(base_totals.get("outcomes") or {}),
        }
        newcomers = [token for token in completed if token not in base_completed]
        source = incoming
    elif incoming_totals is not None:
        totals = {
            "screened": int(incoming_totals.get("screened") or 0),
            "signals": dict(incoming_totals.get("signals") or {}),
            "signals_n": int(incoming_totals.get("signals_n") or 0),
            "screen_seconds_sum": float(incoming_totals.get("screen_seconds_sum") or 0.0),
            "screen_seconds_n": int(incoming_totals.get("screen_seconds_n") or 0),
            "outcomes": dict(incoming_totals.get("outcomes") or {}),
        }
        newcomers = [token for token in completed if token not in incoming_completed]
        source = base
    else:
        totals = _empty_totals()
        newcomers = []
        source = incoming
    holder = {"totals": totals}
    for token in newcomers:
        row = _row_for(source, token) or _row_for(base, token)
        if row is None:
            continue
        _add_row_to_totals(holder, row)
    totals = holder["totals"]
    totals["screened"] = len(completed)
    return totals


def merge_state_files(base_path: Path, incoming_path: Path, dest_path: Path) -> dict[str, Any]:
    """Read two state files and write their union. Used when two lanes commit."""
    base = _read_state_file(base_path)
    incoming = _read_state_file(incoming_path)
    merged = merge_states(base, incoming)
    dest = Path(dest_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    write_json(dest, merged, compact=False)
    return merged


def _read_state_file(path: Path) -> dict[str, Any]:
    file = Path(path)
    if not file.exists():
        return {"schema_version": 1, "completed": [], "runs": [], "handoffs": []}
    try:
        payload = read_json(file)
    except (OSError, ValueError, TypeError):
        return {"schema_version": 1, "completed": [], "runs": [], "handoffs": []}
    if not isinstance(payload, dict):
        return {"schema_version": 1, "completed": [], "runs": [], "handoffs": []}
    return payload


def _timing_rows(state: dict[str, Any]) -> list[dict[str, Any]]:
    rows = [row for row in (state.get("runs") or []) if isinstance(row, dict)]
    last = state.get("last")
    if isinstance(last, dict):
        key = (last.get("t212_ticker"), last.get("at"))
        if not any((row.get("t212_ticker"), row.get("at")) == key for row in rows):
            rows.append(last)
    return rows


def _covered_totals(state: dict[str, Any]) -> dict[str, Any] | None:
    totals = state.get("totals")
    completed = state.get("completed") or []
    count = len(completed) if isinstance(completed, list) else 0
    if not isinstance(totals, dict):
        return None
    if int(totals.get("signals_n") or 0) != count:
        return None
    return totals


def _format_signals(signals: dict[str, Any]) -> str:
    pairs = [(str(key), int(value)) for key, value in signals.items() if int(value or 0) > 0]
    if not pairs:
        return "Signals: none yet."
    pairs.sort(key=lambda item: item[0])
    body = ", ".join(f"{key} {value}" for key, value in pairs)
    return f"Signals: {body}."


def _rate_lines(state: dict[str, Any]) -> tuple[str, str]:
    totals = _covered_totals(state)
    if totals is not None:
        timed = int(totals.get("screen_seconds_n") or 0)
        if timed:
            mean = round(float(totals.get("screen_seconds_sum") or 0.0) / timed, 3)
            seconds_line = f"Seconds per screen {mean} over {timed}."
        else:
            seconds_line = "Seconds per screen not recorded yet."
        signals = totals.get("signals") if isinstance(totals.get("signals"), dict) else {}
        return seconds_line, _format_signals(signals)
    rows = _timing_rows(state)
    timed_values = [
        seconds for seconds in (_row_screen_seconds(row) for row in rows) if seconds is not None
    ]
    if timed_values:
        mean = round(sum(timed_values) / len(timed_values), 3)
        seconds_line = f"Seconds per screen {mean} over {len(timed_values)} saved rows."
    else:
        seconds_line = "Seconds per screen not recorded yet."
    signals: dict[str, int] = {}
    for row in rows:
        if (
            _row_signal(row) is None
            and _row_screen_seconds(row) is None
            and not isinstance(row.get("screen"), dict)
            and "signal" not in row
        ):
            continue
        key = _row_signal(row) or "none"
        signals[key] = signals.get(key, 0) + 1
    note = " from the latest saved rows" if rows else ""
    line = _format_signals(signals)
    if note and line != "Signals: none yet.":
        line = line[:-1] + note + "."
    return seconds_line, line


def finding_summary(
    state: dict[str, Any] | None,
    *,
    home_listings: dict[str, Any] | None = None,
    ticker_case: dict[str, str] | None = None,
    library_root: Path | None = None,
) -> str:
    if not state:
        return (
            "Catalogue explorer has not started. Stream 1 screens one unheld "
            "Trading 212 stock at a time, US then Xetra then LSE, then the "
            "later venues, and stops while the job can still commit. "
            "Stream 2 ingests queued buys. This check does not fetch."
        )
    completed = state.get("completed") or []
    screened = len(completed) if isinstance(completed, list) else 0
    noun = "name" if screened == 1 else "names"
    parts = [f"Screened {screened} catalogue {noun}, one at a time."]
    last = state.get("last") if isinstance(state.get("last"), dict) else None
    if not last:
        parts.append("No last timing record.")
    else:
        detail = f"Last {last.get('t212_ticker')} ({last.get('venue')}) took {last.get('seconds')}s"
        screen_seconds = _row_screen_seconds(last)
        if screen_seconds is not None:
            detail += f", screen {screen_seconds}s"
        signal = _row_signal(last)
        if signal:
            detail += f", signal {signal}"
        detail += f", outcome {last.get('outcome')}."
        parts.append(detail)
    seconds_line, signals_line = _rate_lines(state)
    parts.append(seconds_line)
    parts.append(signals_line)
    handoffs = [row for row in (state.get("handoffs") or []) if isinstance(row, dict)]
    ingested = sum(1 for row in handoffs if row.get("status") == "done")
    errors = sum(1 for row in handoffs if row.get("status") == "error")
    handoff_line = f"Buys handed off {len(handoffs)}, ingested {ingested}."
    if errors:
        handoff_line = (
            f"Buys handed off {len(handoffs)}, ingested {ingested}, ingest errors {errors}."
        )
    parts.append(handoff_line)
    skipped = state.get("skipped_held")
    if skipped is None:
        parts.append("Skips not recorded yet.")
    else:
        parts.append(f"Skips {int(skipped)}.")
    parts.append(_venue_count_line(state, ticker_case=ticker_case))
    parts.append(_home_listing_line(home_listings))
    rollups = catalogue_parity_rollups(state)
    if rollups.get("buy_tier"):
        parity_bits = [
            f"buy-tier key-body parity {rollups['at_parity']}/{rollups['buy_tier']}",
            f"open fillable {rollups['open_fillable']}",
        ]
        if rollups.get("awaiting_home_listing"):
            parity_bits.append(f"awaiting home listing {rollups['awaiting_home_listing']}")
        if rollups.get("set_aside"):
            parity_bits.append(f"set aside {rollups['set_aside']}")
            for key, value in sorted(rollups.items()):
                if key.startswith("set_aside_") and value:
                    parity_bits.append(f"{key.removeprefix('set_aside_')} {value}")
        parts.append("Catalogue filing: " + ", ".join(parity_bits) + ".")
    _today, rescreened, entered_tier, left_tier = _rolling_day_state(state)
    budget_left = rolling_rescreen_budget_remaining(state)
    parts.append(
        f"Rolling re-screen today {rescreened}/{ROLLING_RESCREEN_DAILY_BUDGET} "
        f"(remaining {budget_left}), entered tier {entered_tier}, left tier {left_tier}."
    )
    fresh = buy_tier_screen_freshness(state, library_root=library_root)
    if fresh.get("active_buy_tier"):
        share = fresh.get("fresh_share")
        share_text = f"{round(100 * share, 1)}%" if isinstance(share, float) else "n/a"
        oldest = fresh.get("oldest_buy_tier_screen_days")
        oldest_text = f"{round(oldest, 1)}" if isinstance(oldest, float) else "n/a"
        parts.append(
            "Buy-tier screen age: "
            f"{fresh.get('fresh_within_14d', 0)}/{fresh.get('active_buy_tier', 0)} "
            f"fresher than {ROLLING_RESCREEN_FRESH_DAYS}d ({share_text}), "
            f"oldest active buy-tier screen {oldest_text}d."
        )
    return " ".join(parts)


def _venue_count_line(
    state: dict[str, Any],
    *,
    ticker_case: dict[str, str] | None = None,
) -> str:
    counts: dict[str, int] = {}
    case = ticker_case or {}
    for token in state.get("completed") or []:
        original = case.get(str(token).upper()) or catalogue_ticker(str(token))
        venue = t212_venue(original) or "other"
        counts[venue] = counts.get(venue, 0) + 1
    if not counts:
        return "Screened per venue: none yet."
    ordered = [f"{venue} {counts[venue]}" for venue in VENUE_ORDER if counts.get(venue)]
    for venue in sorted(counts):
        if venue not in VENUE_ORDER:
            ordered.append(f"{venue} {counts[venue]}")
    return "Screened per venue: " + ", ".join(ordered) + "."


def _home_listing_line(home_listings: dict[str, Any] | None) -> str:
    if not isinstance(home_listings, dict) or not home_listings.get("rows"):
        return "Home listings not recorded yet."
    from value_investor.catalogue_home_listing import BASIS_KEYS, cache_counts

    counts = cache_counts(home_listings)
    basis = counts.get("by_basis") if isinstance(counts.get("by_basis"), dict) else {}
    bits = ", ".join(f"{key} {int(basis.get(key) or 0)}" for key in BASIS_KEYS)
    waiting = int(counts.get("waiting") or 0)
    waiting_bit = f" Waiting {waiting}." if waiting else ""
    return (
        f"Home listings resolved {int(counts.get('resolved') or 0)} ({bits}). "
        f"Unresolved {int(counts.get('unresolved') or 0)}.{waiting_bit}"
    )
