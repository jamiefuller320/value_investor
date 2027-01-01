"""Trading 212 coverage overlay — tradable north star (catalogue + allowlist fallback).

Primary source: authenticated T212 instrument catalogue
(``GET /api/v0/equity/metadata/instruments``), joined by ISIN then shortName/epic.

Fallback: venue allowlist in ``policy.json`` (legacy exchange heuristics) when the
catalogue is missing or a ticker cannot be matched. Advisory only — does not
filter live FTSE 350 screening.
"""

from __future__ import annotations

import csv
import logging
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from value_investor.data_library import (
    DEFAULT_LIBRARY_ROOT,
    MARKET_REGISTRY,
    load_manifest,
    manifest_path,
    market_dir,
)
from value_investor.storage import read_json, write_json

logger = logging.getLogger(__name__)

FTSE350_MARKET_ID = "ftse350"
DEFAULT_T212_ROOT = DEFAULT_LIBRARY_ROOT / "t212_coverage"
# Legacy path kept for one-release reads / migration.
LEGACY_II_ROOT = DEFAULT_LIBRARY_ROOT / "ii_coverage"

POLICY_NAME = "policy.json"
EXCEPTIONS_NAME = "exceptions.json"
SUMMARY_NAME = "summary.json"
CATALOGUE_DIR = "catalogue"
INSTRUMENTS_NAME = "instruments.json"
EXCHANGES_NAME = "exchanges.json"
INDEX_NAME = "index.json"
META_NAME = "fetched_at.json"
REFRESH_DIAG_NAME = "refresh_diag.json"

# Yahoo suffix → candidate T212 ticker exchange codes (middle segment of AAPL_US_EQ).
DEFAULT_SUFFIX_EXCHANGES: dict[str, list[str]] = {
    "": ["US"],
    ".L": ["LN", "UK", "LSE"],
    ".DE": ["DE", "GY", "XE", "EU"],
    ".PA": ["FP", "PA", "FR"],
    ".AS": ["AS", "NA", "NL"],
    ".BR": ["BB", "BR", "BE"],
    ".MI": ["IM", "MI", "IT"],
    ".MC": ["MC", "SM", "ES"],
    ".IR": ["IR", "ID", "IE"],
    ".TO": ["TO", "TSE", "CA"],
    ".AX": ["AU", "AX", "ASX"],
    ".HK": ["HK"],
    ".SI": ["SI", "SG"],
    ".ST": ["ST", "SS", "SE"],
    ".SW": ["SW", "VX", "CH"],
    ".HE": ["HE", "FH", "FI"],
    ".VI": ["VI", "AV", "AT"],
    ".LS": ["PL", "LS", "PT"],
}


def t212_coverage_root(library_root: Path | None = None) -> Path:
    root = Path(library_root or DEFAULT_LIBRARY_ROOT)
    preferred = root / "t212_coverage"
    if preferred.exists():
        return preferred
    legacy = root / "ii_coverage"
    if legacy.exists():
        return legacy
    return preferred


def ii_coverage_root(library_root: Path | None = None) -> Path:
    """Backward-compatible alias → Trading 212 coverage root."""
    return t212_coverage_root(library_root)


def catalogue_dir(library_root: Path | None = None) -> Path:
    return t212_coverage_root(library_root) / CATALOGUE_DIR


def load_t212_policy(t212_root: Path | None = None) -> dict[str, Any]:
    path = (t212_root or DEFAULT_T212_ROOT) / POLICY_NAME
    if not path.exists():
        # Fall back to legacy II policy during migration.
        legacy = LEGACY_II_ROOT / POLICY_NAME
        if legacy.exists() and t212_root is None:
            return read_json(legacy)
        raise FileNotFoundError(f"T212 coverage policy missing: {path}")
    return read_json(path)


def load_ii_policy(ii_root: Path | None = None) -> dict[str, Any]:
    return load_t212_policy(ii_root)


def load_t212_exceptions(t212_root: Path | None = None) -> dict[str, dict[str, Any]]:
    path = (t212_root or DEFAULT_T212_ROOT) / EXCEPTIONS_NAME
    if not path.exists():
        legacy = LEGACY_II_ROOT / EXCEPTIONS_NAME
        if legacy.exists() and t212_root is None:
            path = legacy
        else:
            return {}
    payload = read_json(path)
    raw = payload.get("exceptions") or {}
    return {str(k): dict(v) for k, v in raw.items() if isinstance(v, dict)}


def load_ii_exceptions(ii_root: Path | None = None) -> dict[str, dict[str, Any]]:
    return load_t212_exceptions(ii_root)


def yahoo_suffix(ticker: str) -> str:
    """Return Yahoo exchange suffix including leading dot, or '' for bare US symbols."""
    text = (ticker or "").strip().upper()
    if "." not in text:
        return ""
    return "." + text.rsplit(".", 1)[-1]


def yahoo_epic(ticker: str) -> str:
    """Yahoo symbol without exchange suffix (SHEL.L → SHEL, BRK-B → BRK-B)."""
    text = (ticker or "").strip().upper()
    if "." not in text:
        return text
    return text.rsplit(".", 1)[0]


def parse_t212_ticker(t212_ticker: str) -> tuple[str, str | None, str | None]:
    """
    Split ``AAPL_US_EQ`` → (``AAPL``, ``US``, ``EQ``).

    Returns (symbol, exchange_code, instrument_kind). Exchange/kind may be None
    when the ticker does not follow the usual pattern.
    """
    text = (t212_ticker or "").strip().upper()
    if not text:
        return "", None, None
    parts = text.split("_")
    if len(parts) >= 3 and parts[-1] in {"EQ", "ETF", "CFD", "WAR"}:
        return "_".join(parts[:-2]), parts[-2], parts[-1]
    if len(parts) == 2:
        return parts[0], parts[1], None
    return text, None, None


# Non-US T212 tickers mark the venue with lowercase letters after the symbol
# (``VODl_EQ`` London, ``BAYNd_EQ`` Xetra, ``ABNa_EQ`` Amsterdam); a trailing
# digit is a second line on the same venue (``BIRG1l_EQ``, ``RRd1_EQ``).
T212_LOWERCASE_VENUES: dict[str, str] = {
    "l": "LSE",
    "d": "DE",
    "p": "PA",
    "s": "SW",
    "m": "MI",
    "a": "AS",
    "e": "MC",
    "es": "MC",
    "o": "OL",
    # A repeated letter is a second line on that venue (``STMpp_EQ`` Paris,
    # ``GAZpl_EQ`` London), not part of the symbol.
    "pp": "PA",
    "pl": "LSE",
}
# ISIN country prefixes of companies at home on each Yahoo venue. A short-name
# hit on another venue counts only when the instrument's ISIN is from here
# (Eni on a Brussels line, Bank of Ireland in London), not a namesake abroad.
HOME_ISIN_COUNTRIES: dict[str, frozenset[str]] = {
    "": frozenset({"US"}),
    ".L": frozenset({"GB", "JE", "GG", "IM"}),
    ".DE": frozenset({"DE"}),
    ".PA": frozenset({"FR"}),
    ".AS": frozenset({"NL"}),
    ".BR": frozenset({"BE"}),
    ".MI": frozenset({"IT"}),
    ".MC": frozenset({"ES"}),
    ".IR": frozenset({"IE"}),
    ".TO": frozenset({"CA"}),
    ".AX": frozenset({"AU"}),
    ".HK": frozenset({"HK"}),
    ".SI": frozenset({"SG"}),
    ".ST": frozenset({"SE"}),
    ".SW": frozenset({"CH"}),
    ".HE": frozenset({"FI"}),
    ".VI": frozenset({"AT"}),
    ".LS": frozenset({"PT"}),
}
_UPPER_VENUE_RE = re.compile(r"_([A-Z]{2})_EQ$|_EQ_([A-Z]{2})$")


def _lower_venue_marker_keys() -> tuple[str, ...]:
    return tuple(sorted(T212_LOWERCASE_VENUES.keys(), key=len, reverse=True))


def _parse_lower_venue_ticker(t212_ticker: str) -> tuple[str, str, str] | None:
    """Split ``AMCl1_EQ`` / ``AAAPl_EQ`` into (base, venue_marker, trailing_digits).

    Venue letters are always lowercase (``l`` London, ``p`` Paris). Uppercase
    letters such as the ``P`` in ``AAAPl`` stay in the listing symbol (``AAAP``).
    """
    text = (t212_ticker or "").strip()
    if not text:
        return None
    upper = text.upper()
    if upper.endswith("_EQ"):
        stem = text[: -len("_EQ")]
    elif upper.endswith("EQ") and len(text) > 2:
        stem = text[: -len("EQ")]
    else:
        return None
    trailing_digits = ""
    while stem and stem[-1].isdigit():
        trailing_digits = stem[-1] + trailing_digits
        stem = stem[:-1]
    for marker in _lower_venue_marker_keys():
        if len(stem) < len(marker) + 1:
            continue
        if stem[-len(marker) :] != marker:
            continue
        base = stem[: -len(marker)]
        if not base:
            continue
        return base, marker, trailing_digits
    return None


def t212_venue(t212_ticker: str) -> str | None:
    """Venue code of a T212 ticker (``AAPL_US_EQ`` → ``US``, ``VODl_EQ`` → ``LSE``)."""
    text = (t212_ticker or "").strip()
    upper = _UPPER_VENUE_RE.search(text)
    if upper:
        return upper.group(1) or upper.group(2)
    lower = _parse_lower_venue_ticker(text)
    if lower:
        _base, marker, _digits = lower
        return T212_LOWERCASE_VENUES.get(marker.lower())
    return None


def t212_symbol(t212_ticker: str) -> str:
    """Listing symbol without the venue marker (``BNp_EQ`` → ``BN``, ``AAPL_US_EQ`` → ``AAPL``)."""
    text = (t212_ticker or "").strip()
    upper = _UPPER_VENUE_RE.search(text)
    if upper:
        return text[: upper.start()].upper()
    lower = _parse_lower_venue_ticker(text)
    if lower:
        base, marker, digits = lower
        if digits:
            return f"{base}{marker.upper()}{digits}".upper()
        return f"{base}{digits}".upper()
    return parse_t212_ticker(text)[0]


_NAME_NOISE = frozenset(
    {
        "the",
        "of",
        "and",
        "group",
        "holdings",
        "holding",
        "plc",
        "ltd",
        "limited",
        "inc",
        "corp",
        "corporation",
        "co",
        "company",
        "sa",
        "ag",
        "nv",
        "se",
        "spa",
        "asa",
        "ab",
        "oyj",
        "class",
        "a",
        "b",
        "adr",
        "reit",
    }
)


def _name_tokens(name: str | None) -> list[str]:
    words = re.findall(r"[a-z0-9]+", str(name or "").lower())
    return [w for w in words if w not in _NAME_NOISE]


def names_agree(ours: str | None, theirs: str | None) -> bool:
    """True when the first distinctive word of either company name is in the other."""
    a, b = _name_tokens(ours), _name_tokens(theirs)
    if not a or not b:
        return False
    return a[0] in b or b[0] in a


def _suffix_index(policy: dict[str, Any]) -> dict[str, dict[str, Any]]:
    index: dict[str, dict[str, Any]] = {}
    for row in policy.get("exchanges") or []:
        for suf in row.get("yahoo_suffixes") or []:
            key = str(suf)
            if key not in index:
                index[key] = row
    return index


def _suffix_exchange_map(policy: dict[str, Any] | None) -> dict[str, list[str]]:
    merged = {k: list(v) for k, v in DEFAULT_SUFFIX_EXCHANGES.items()}
    custom = (policy or {}).get("yahoo_suffix_to_t212_exchanges") or {}
    for suf, codes in custom.items():
        merged[str(suf)] = [str(c).upper() for c in codes]
    return merged


def normalize_instrument(row: dict[str, Any]) -> dict[str, Any]:
    ticker = str(row.get("ticker") or "").strip()
    symbol, exchange, kind = parse_t212_ticker(ticker)
    short = str(row.get("shortName") or symbol or "").strip().upper()
    isin = str(row.get("isin") or "").strip().upper() or None
    return {
        "ticker": ticker,
        "shortName": short or None,
        "name": row.get("name"),
        "isin": isin,
        "type": row.get("type"),
        "currencyCode": row.get("currencyCode"),
        "exchangeCode": exchange,
        "instrumentKind": kind,
        "symbol": symbol or None,
        "extendedHours": row.get("extendedHours"),
        "maxOpenQuantity": row.get("maxOpenQuantity"),
        "addedOn": row.get("addedOn"),
        "workingScheduleId": row.get("workingScheduleId"),
    }


def build_catalogue_index(instruments: list[dict[str, Any]]) -> dict[str, Any]:
    by_isin: dict[str, list[str]] = {}
    by_short: dict[str, list[str]] = {}
    by_ticker: dict[str, dict[str, Any]] = {}
    type_counts: dict[str, int] = {}

    for raw in instruments:
        if not isinstance(raw, dict):
            continue
        norm = normalize_instrument(raw)
        t212 = norm["ticker"]
        if not t212:
            continue
        by_ticker[t212] = norm
        itype = str(norm.get("type") or "UNKNOWN")
        type_counts[itype] = type_counts.get(itype, 0) + 1
        if norm.get("isin"):
            by_isin.setdefault(str(norm["isin"]), []).append(t212)
        if norm.get("shortName"):
            by_short.setdefault(str(norm["shortName"]), []).append(t212)
        symbol = t212_symbol(t212)
        if symbol and symbol != norm.get("shortName"):
            by_short.setdefault(symbol, []).append(t212)

    return {
        "schema_version": 1,
        "instrument_count": len(by_ticker),
        "isin_count": len(by_isin),
        "short_name_count": len(by_short),
        "type_counts": type_counts,
        "by_isin": by_isin,
        "by_short_name": by_short,
        "by_ticker": by_ticker,
    }


def save_catalogue(
    instruments: list[dict[str, Any]],
    *,
    library_root: Path | None = None,
    exchanges: list[dict[str, Any]] | None = None,
    env: str | None = None,
    source: str = "api",
) -> dict[str, Any]:
    """Persist raw instruments + compact index under ``t212_coverage/catalogue/``."""
    cat = catalogue_dir(library_root)
    cat.mkdir(parents=True, exist_ok=True)
    index = build_catalogue_index(instruments)
    fetched_at = datetime.now(UTC).isoformat()
    meta = {
        "schema_version": 1,
        "fetched_at": fetched_at,
        "env": (env or "demo"),
        "source": source,
        "instrument_count": index["instrument_count"],
        "isin_count": index["isin_count"],
        "type_counts": index["type_counts"],
        "exchanges_count": len(exchanges or []),
    }
    write_json(cat / INSTRUMENTS_NAME, instruments, compact=True)
    write_json(cat / INDEX_NAME, index, compact=True)
    write_json(cat / META_NAME, meta, compact=False)
    if exchanges is not None:
        write_json(cat / EXCHANGES_NAME, exchanges, compact=True)
    logger.info(
        "Saved T212 catalogue: %d instruments (%d ISINs) → %s",
        index["instrument_count"],
        index["isin_count"],
        cat,
    )
    return meta


def fetch_and_save_catalogue(
    *,
    library_root: Path | None = None,
    env: str | None = None,
    include_exchanges: bool = True,
    api_key: str | None = None,
    api_secret: str | None = None,
) -> dict[str, Any]:
    from value_investor.t212_client import (
        _auth_header,
        fetch_exchanges,
        fetch_instruments,
        t212_base_url,
        t212_credentials,
    )

    instruments = fetch_instruments(env=env, api_key=api_key, api_secret=api_secret)
    exchanges: list[dict[str, Any]] | None = None
    if include_exchanges:
        try:
            exchanges = fetch_exchanges(env=env, api_key=api_key, api_secret=api_secret)
        except Exception as exc:  # noqa: BLE001 — catalogue is primary
            logger.warning("T212 exchanges fetch failed (continuing): %s", exc)
            exchanges = None
    meta = save_catalogue(
        instruments,
        library_root=library_root,
        exchanges=exchanges,
        env=env,
        source=t212_base_url(env),
    )
    key, secret = t212_credentials(api_key, api_secret)
    resolved_env = env or meta.get("env") or "demo"
    write_json(
        catalogue_dir(library_root) / REFRESH_DIAG_NAME,
        {
            "env": resolved_env,
            "generated_at": datetime.now(UTC).isoformat(),
            "auth_header": _auth_header(key, secret),
        },
        compact=True,
    )
    return meta


def load_catalogue_index(library_root: Path | None = None) -> dict[str, Any] | None:
    path = catalogue_dir(library_root) / INDEX_NAME
    if not path.exists():
        instruments_path = catalogue_dir(library_root) / INSTRUMENTS_NAME
        if instruments_path.exists():
            instruments = read_json(instruments_path)
            if isinstance(instruments, list):
                return build_catalogue_index(instruments)
        return None
    payload = read_json(path)
    return payload if isinstance(payload, dict) else None


def load_catalogue_meta(library_root: Path | None = None) -> dict[str, Any] | None:
    path = catalogue_dir(library_root) / META_NAME
    if not path.exists():
        return None
    payload = read_json(path)
    return payload if isinstance(payload, dict) else None


T212_CATALOGUE_STALE_DAYS = 14
T212_CATALOGUE_STALE_TITLE = "Trading 212 catalogue stale"
T212_CATALOGUE_FRESH_TITLE = "Trading 212 catalogue fresh"
T212_CATALOGUE_REFRESH_WORKFLOW = "t212-catalogue-refresh.yml"
T212_CATALOGUE_REFRESH_RUNBOOK = "docs/ops/t212-catalogue-refresh.md"


def parse_catalogue_fetched_at(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def assess_t212_catalogue_freshness(
    library_root: Path | None = None,
    *,
    now: datetime | None = None,
    stale_after_days: float = T212_CATALOGUE_STALE_DAYS,
) -> dict[str, Any]:
    """Return catalogue age + fresh/stale/missing status for ops-monitor."""
    now = now or datetime.now(UTC)
    meta = load_catalogue_meta(library_root)
    if meta is None:
        return {
            "status": "missing",
            "fetched_at": None,
            "age_days": None,
            "stale_after_days": float(stale_after_days),
            "instrument_count": None,
            "env": None,
        }
    fetched_at = parse_catalogue_fetched_at(str(meta.get("fetched_at") or ""))
    if fetched_at is None:
        return {
            "status": "missing",
            "fetched_at": meta.get("fetched_at"),
            "age_days": None,
            "stale_after_days": float(stale_after_days),
            "instrument_count": meta.get("instrument_count"),
            "env": meta.get("env"),
        }
    if fetched_at.tzinfo is None:
        fetched_at = fetched_at.replace(tzinfo=UTC)
    age = now - fetched_at
    age_days = age.total_seconds() / 86400.0
    status = "fresh" if age <= timedelta(days=stale_after_days) else "stale"
    return {
        "status": status,
        "fetched_at": fetched_at.isoformat(),
        "age_days": round(age_days, 2),
        "stale_after_days": float(stale_after_days),
        "instrument_count": meta.get("instrument_count"),
        "env": meta.get("env"),
    }


def ops_findings_from_t212_catalogue_freshness(assessment: dict[str, Any]) -> list[dict[str, Any]]:
    status = str(assessment.get("status") or "missing")
    stale_after = float(assessment.get("stale_after_days") or T212_CATALOGUE_STALE_DAYS)
    workflow = T212_CATALOGUE_REFRESH_WORKFLOW
    runbook = T212_CATALOGUE_REFRESH_RUNBOOK
    if status == "fresh":
        age = assessment.get("age_days")
        fetched = assessment.get("fetched_at")
        return [
            {
                "severity": "info",
                "category": "research",
                "title": T212_CATALOGUE_FRESH_TITLE,
                "summary": (
                    f"Catalogue age {age} days (fetched {fetched}; limit {stale_after:g}d). "
                    f"Weekly refresh via {workflow}. See {runbook}."
                ),
                "auto_fixable": False,
            }
        ]
    if status == "missing":
        return [
            {
                "severity": "warn",
                "category": "research",
                "title": T212_CATALOGUE_STALE_TITLE,
                "summary": (
                    "Committed catalogue meta is missing or unreadable — the weekly refresh "
                    f"has never succeeded in git. Add repo secrets TRADING212_API_KEY and "
                    f"TRADING212_API_SECRET (TRADING212_ENV=live), then workflow_dispatch "
                    f"{workflow} or wait for Monday 05:00 UTC. Read-only metadata endpoints "
                    f"only. See {runbook}."
                ),
                "auto_fixable": False,
            }
        ]
    age = assessment.get("age_days")
    fetched = assessment.get("fetched_at")
    return [
        {
            "severity": "warn",
            "category": "research",
            "title": T212_CATALOGUE_STALE_TITLE,
            "summary": (
                f"Catalogue age {age} days (fetched {fetched}; limit {stale_after:g}d). "
                f"Ops-monitor dispatches {workflow} when no run is active "
                "(Monday 05:00 UTC otherwise). Read-only metadata; no orders. "
                f"If the workflow soft-skips, add TRADING212_API_KEY / TRADING212_API_SECRET. "
                f"See {runbook}."
            ),
            "auto_fixable": True,
        }
    ]


def _pick_instrument(
    candidates: list[str],
    by_ticker: dict[str, dict[str, Any]],
    *,
    yahoo_suf: str,
    policy: dict[str, Any],
    prefer_types: set[str] | None = None,
    same_security: bool = False,
    name: str | None = None,
) -> dict[str, Any] | None:
    """Pick one catalogue row for a Yahoo ticker.

    ``same_security`` is true when the candidates share the ticker's ISIN, so a
    row on another venue is still the same share. Short-name candidates are not:
    ``CSL`` on the ASX is CSL Ltd, ``CSL_US_EQ`` is Carlisle Companies. They
    match on the ticker's own venue, or on another venue when the instrument's
    ISIN is from the ticker's home country and the company names agree
    (``ALL.AX`` is Aristocrat Leisure; the Australian-registered ``ALL`` in
    London is Atlantic Lithium).
    """
    prefer_types = prefer_types or {"STOCK", "ETF"}
    rows = [by_ticker[t] for t in candidates if t in by_ticker]
    if not rows:
        return None
    typed = [r for r in rows if str(r.get("type") or "").upper() in prefer_types]
    if typed:
        rows = typed

    def _best(found: list[dict[str, Any]]) -> dict[str, Any]:
        stocks = [r for r in found if str(r.get("type") or "").upper() == "STOCK"]
        return stocks[0] if stocks else found[0]

    exch_map = _suffix_exchange_map(policy)
    wanted = {c.upper() for c in exch_map.get(yahoo_suf, [])}
    matched = [r for r in rows if (t212_venue(str(r.get("ticker") or "")) or "") in wanted]
    if matched:
        return _best(matched)
    if same_security:
        return _best(rows)
    home = HOME_ISIN_COUNTRIES.get(yahoo_suf, frozenset())
    domestic = [
        r
        for r in rows
        if str(r.get("isin") or "")[:2].upper() in home and names_agree(name, r.get("name"))
    ]
    if domestic:
        return _best(domestic)
    return None


# Legal and share-class words dropped before a company-name compare.
_COMPANY_LEGAL_WORDS = frozenset(
    {
        "the",
        "of",
        "and",
        "plc",
        "ltd",
        "limited",
        "inc",
        "corp",
        "corporation",
        "co",
        "company",
        "sa",
        "ag",
        "nv",
        "se",
        "spa",
        "asa",
        "ab",
        "oyj",
        "oy",
        "lp",
        "publ",
        "pjsc",
        "jsc",
        "holding",
        "holdings",
        "abp",
        "gmbh",
        "bv",
    }
)
_COMPANY_CLASS_WORDS = frozenset({"class", "series", "ord", "ordinary"})
# Catalogue-only modifiers that still name the same company ("Nordea" /
# "Nordea Bank", "Lenovo" / "Lenovo Group"). Brand words are not included:
# "The Lottery Corporation" is not "Brightstar Lottery".
_COMPANY_EXTRA_WORDS = frozenset(
    {
        "bank",
        "group",
        "international",
        "insurance",
        "technology",
        "products",
        "steel",
        "industries",
        "australia",
        "cayman",
        "islands",
        "information",
        "svenska",
    }
)
# These Yahoo markets have no local currency in the stock catalogue. A company
# there is listed only as a USD/EUR/GBP/CAD/CHF cross-listing. "banking" and
# "airways" are safe on this path (Westpac, Qantas) and are not used for other
# markets, where a foreign ISIN still has to be the home country.
_CROSS_LISTING_SUFFIXES = frozenset({".HK", ".AX", ".SI", ".MI"})
_CROSS_LISTING_EXTRA = _COMPANY_EXTRA_WORDS | frozenset({"banking", "airways"})


def company_name_tokens(name: str | None) -> tuple[str, ...]:
    """Distinctive words of a company name, without legal or class markers."""
    words = re.findall(r"[a-z0-9]+", str(name or "").lower())
    return tuple(
        word
        for word in words
        if word not in _COMPANY_LEGAL_WORDS and word not in _COMPANY_CLASS_WORDS and len(word) > 1
    )


def _company_name_extends(ours: tuple[str, ...], theirs: tuple[str, ...]) -> bool:
    """True when ``theirs`` is ``ours`` plus only generic modifiers, in order."""
    if not ours or len(theirs) <= len(ours):
        return False
    index = 0
    extras: list[str] = []
    for word in theirs:
        if index < len(ours) and word == ours[index]:
            index += 1
        else:
            extras.append(word)
    return index == len(ours) and all(word in _COMPANY_EXTRA_WORDS for word in extras)


def _cross_listing_tokens(name: str | None) -> tuple[str, ...]:
    """Like ``company_name_tokens``, but a trailing class letter is the only single letter dropped."""
    words = re.findall(r"[a-z0-9]+", str(name or "").lower())
    out = [
        word
        for word in words
        if word not in _COMPANY_LEGAL_WORDS
        and word not in _COMPANY_CLASS_WORDS
        and (len(word) > 1 or word.isalpha())
    ]
    if len(out) > 1 and len(out[-1]) == 1:
        out = out[:-1]
    return tuple(word for word in out if len(word) > 1 or (len(out) > 1 and len(word) == 1))


def _cross_listing_extends(shorter: tuple[str, ...], longer: tuple[str, ...]) -> bool:
    if not shorter or len(longer) <= len(shorter):
        return False
    index = 0
    extras: list[str] = []
    for word in longer:
        if index < len(shorter) and word == shorter[index]:
            index += 1
        else:
            extras.append(word)
    return index == len(shorter) and all(word in _CROSS_LISTING_EXTRA for word in extras)


def _match_by_company_name(
    name: str | None,
    *,
    index: dict[str, Any],
    yahoo_suf: str,
    policy: dict[str, Any],
    epic: str,
) -> dict[str, Any] | None:
    """Match a catalogue stock by company name when the ticker symbols differ.

    An exact normalised name wins. One longer catalogue name is accepted only
    when every extra word is a generic modifier and no second catalogue name
    qualifies. Several different names do not match. A row whose short name is
    already this epic was decided by the short-name rule and is not retried.
    The joined line's ISIN must be from the ticker's home country. The same
    home-country line also matches when our name only adds generic words.
    """
    key = company_name_tokens(name)
    if not key:
        return None
    by_ticker = index.get("by_ticker") or {}
    groups: dict[tuple[str, ...], list[dict[str, Any]]] = {}
    exact_on_this_symbol = False
    for row in by_ticker.values():
        if not isinstance(row, dict) or str(row.get("type") or "").upper() != "STOCK":
            continue
        tokens = company_name_tokens(row.get("name"))
        if not tokens or not (tokens == key or _company_name_extends(key, tokens)):
            continue
        short = str(row.get("shortName") or "")
        ticker_id = str(row.get("ticker") or "")
        if epic and (short == epic or t212_symbol(ticker_id) == epic):
            exact_on_this_symbol = exact_on_this_symbol or tokens == key
            continue
        groups.setdefault(tokens, []).append(row)
    home = HOME_ISIN_COUNTRIES.get(yahoo_suf, frozenset())
    chosen: list[dict[str, Any]] | None = None
    if key in groups:
        chosen = groups[key]
    elif not exact_on_this_symbol and len(groups) == 1:
        chosen = next(iter(groups.values()))
    if chosen:
        home_rows = [row for row in chosen if str(row.get("isin") or "")[:2].upper() in home]
        if home_rows:
            return _pick_instrument(
                [str(row.get("ticker") or "") for row in home_rows],
                by_ticker,
                yahoo_suf=yahoo_suf,
                policy=policy,
                name=name,
                same_security=True,
            )
    # Our name is the catalogue name plus only generic words ("Boohoo Group"
    # / "boohoo"). Accept that only when one catalogue name qualifies and its
    # ISIN is from the home country, so APA Group does not become APA Corporation.
    reverse: dict[tuple[str, ...], list[dict[str, Any]]] = {}
    for row in by_ticker.values():
        if not isinstance(row, dict) or str(row.get("type") or "").upper() != "STOCK":
            continue
        tokens = company_name_tokens(row.get("name"))
        if not tokens or not _company_name_extends(tokens, key):
            continue
        short = str(row.get("shortName") or "")
        ticker_id = str(row.get("ticker") or "")
        if epic and (short == epic or t212_symbol(ticker_id) == epic):
            continue
        reverse.setdefault(tokens, []).append(row)
    if len(reverse) != 1:
        return None
    chosen = next(iter(reverse.values()))
    home_rows = [row for row in chosen if str(row.get("isin") or "")[:2].upper() in home]
    if not home_rows:
        return None
    return _pick_instrument(
        [str(row.get("ticker") or "") for row in home_rows],
        by_ticker,
        yahoo_suf=yahoo_suf,
        policy=policy,
        name=name,
        same_security=True,
    )


def _match_cross_listed_company(
    name: str | None,
    *,
    index: dict[str, Any],
    yahoo_suf: str,
    policy: dict[str, Any],
) -> dict[str, Any] | None:
    """Match a Hong Kong, Australian, Singapore, or Milan name to a cross-listing.

    Used only after the home-country company-name match misses. An exact name
    matches on any currency. A longer catalogue name matches only when every
    extra word is generic and only one catalogue name qualifies. The reverse
    does not attach a short foreign namesake (APA Group is not APA Corporation).
    """
    if yahoo_suf not in _CROSS_LISTING_SUFFIXES:
        return None
    key = _cross_listing_tokens(name)
    if not key:
        return None
    by_ticker = index.get("by_ticker") or {}
    groups: dict[tuple[str, ...], list[dict[str, Any]]] = {}
    for row in by_ticker.values():
        if not isinstance(row, dict) or str(row.get("type") or "").upper() != "STOCK":
            continue
        tokens = _cross_listing_tokens(row.get("name"))
        if not tokens:
            continue
        if (
            tokens == key
            or _cross_listing_extends(key, tokens)
            or _cross_listing_extends(tokens, key)
        ):
            groups.setdefault(tokens, []).append(row)
    if key in groups:
        chosen = groups[key]
    else:
        longer = [tok for tok in groups if _cross_listing_extends(key, tok)]
        shorter = [tok for tok in groups if _cross_listing_extends(tok, key)]
        if len(longer) == 1 and not shorter:
            chosen = groups[longer[0]]
        elif len(shorter) == 1 and not longer:
            cat_key = shorter[0]
            home = HOME_ISIN_COUNTRIES.get(yahoo_suf, frozenset())
            rows = groups[cat_key]
            home_rows = [row for row in rows if str(row.get("isin") or "")[:2].upper() in home]
            distinctive = len(cat_key) >= 2 or (len(cat_key) == 1 and len(cat_key[0]) >= 6)
            if not home_rows and not distinctive:
                return None
            chosen = home_rows or rows
        else:
            return None
    home = HOME_ISIN_COUNTRIES.get(yahoo_suf, frozenset())
    home_rows = [row for row in chosen if str(row.get("isin") or "")[:2].upper() in home]
    pool = home_rows or chosen
    return _pick_instrument(
        [str(row.get("ticker") or "") for row in pool],
        by_ticker,
        yahoo_suf=yahoo_suf,
        policy=policy,
        name=name,
        same_security=True,
    )


def match_catalogue(
    ticker: str,
    *,
    isin: str | None = None,
    index: dict[str, Any] | None = None,
    policy: dict[str, Any] | None = None,
    name: str | None = None,
) -> dict[str, Any] | None:
    """Return a normalised T212 instrument for a Yahoo ticker, or None."""
    if index is None:
        return None
    by_ticker = index.get("by_ticker") or {}
    by_isin = index.get("by_isin") or {}
    by_short = index.get("by_short_name") or {}
    policy = policy or {}
    yahoo_suf = yahoo_suffix(ticker)

    isin_key = (isin or "").strip().upper()
    if isin_key and isin_key in by_isin:
        picked = _pick_instrument(
            list(by_isin[isin_key]),
            by_ticker,
            yahoo_suf=yahoo_suf,
            policy=policy,
            same_security=True,
        )
        if picked:
            return picked

    def _listed_as(key: str, tickers: list[str]) -> list[str]:
        # Indexes built before t212_symbol() filed BNp_EQ (Danone) under "BNP".
        return [
            t
            for t in tickers
            if str((by_ticker.get(t) or {}).get("shortName") or "") == key or t212_symbol(t) == key
        ]

    def _soft(text: str) -> str:
        return re.sub(r"[^A-Z0-9]", "", text)

    epic = yahoo_epic(ticker)
    if epic and epic in by_short:
        picked = _pick_instrument(
            _listed_as(epic, list(by_short[epic])),
            by_ticker,
            yahoo_suf=yahoo_suf,
            policy=policy,
            name=name,
        )
        if picked:
            return picked

    # Soft match: strip punctuation from epic (BRK.B / BRK-B variants).
    soft = _soft(epic)
    if soft and soft != epic:
        for key, tickers in by_short.items():
            if _soft(key) == soft:
                picked = _pick_instrument(
                    _listed_as(key, list(tickers)),
                    by_ticker,
                    yahoo_suf=yahoo_suf,
                    policy=policy,
                    name=name,
                )
                if picked:
                    return picked
    picked = _match_by_company_name(
        name,
        index=index,
        yahoo_suf=yahoo_suf,
        policy=policy,
        epic=epic,
    )
    if picked:
        return picked
    return _match_cross_listed_company(
        name,
        index=index,
        yahoo_suf=yahoo_suf,
        policy=policy,
    )


# Maintenance only. Each Yahoo ticker points at the one catalogue ISIN for that
# issuer. The name matcher does not read this. A ticker is kept only when that
# ISIN is present as a stock. Atlas Copco A (ATCO-A.ST) is absent: the catalogue
# has two US ADRs and no Swedish ordinary, so there is no home listing to point at.
_CLOSED_MAINTENANCE_ISIN: dict[str, str] = {
    # One catalogue ISIN for the issuer.
    "SLN.L": "US82686Q1013",
    "NEXN.L": "IL0012165630",
    "AZN.ST": "GB0009895292",
    "HMSO.IR": "GB00BRJQ8J25",
    "BOL.ST": "US09752V1026",
    "EPI-A.ST": "US29429L4023",
    "MB.MI": "US58502K1060",
    "TRN.MI": "US88088L1035",
    "O39.SI": "US6903331097",
    "0388.HK": "US43858F1093",
    "0285.HK": "HK0285041858",
    "0960.HK": "US54303R1014",
    "1177.HK": "KYG8167W1380",
    "6690.HK": "CNE1000031C1",
    "0386.HK": "CNE1000002Q2",
    "FLT.AX": "AU000000FLT9",
    "LTR.AX": "AU000000LTR4",
    "SGM.AX": "US8291601008",
    # Home ordinary, not the ADR or the other share class.
    "MTS.MC": "LU1598757687",
    "ABB.ST": "CH0012221716",
    "ERIC-B.ST": "SE0000108656",
    "NDA-SE.ST": "FI4000297767",
    "0175.HK": "KYG3777B1032",
}


def _closed_isin_is_listed(ticker: str, index: dict[str, Any]) -> bool:
    """True when this ticker's closed-list ISIN is a stock in the catalogue."""
    isin = _CLOSED_MAINTENANCE_ISIN.get(ticker.strip().upper())
    if not isin:
        return False
    by_ticker = index.get("by_ticker") or {}
    for t212 in (index.get("by_isin") or {}).get(isin) or []:
        row = by_ticker.get(t212) or {}
        if (
            str(row.get("type") or "").upper() == "STOCK"
            and str(row.get("isin") or "").upper() == isin
        ):
            return True
    return False


def drop_unlisted_for_maintenance(
    reports: list[Any],
    *,
    market_id: str,
    library_root: Path,
) -> tuple[list[Any], list[str]]:
    """Drop library names the catalogue does not list.

    Used by maintenance ingest only. A missing catalogue keeps every name.
    The live FTSE 350 screen is never filtered here. A cross-listing that
    ``match_catalogue`` hits stays on the run. A closed ticker-to-ISIN list
    also keeps a name when that one ISIN is in the catalogue. It does not
    change the name matcher, and it does not drop any other name.
    """
    if market_id == FTSE350_MARKET_ID:
        return list(reports), []
    index = load_catalogue_index(library_root)
    if not index:
        return list(reports), []
    try:
        policy = load_t212_policy(t212_coverage_root(library_root))
    except FileNotFoundError:
        return list(reports), []
    kept: list[Any] = []
    skipped: list[str] = []
    constituent_names = _names_for_market(library_root, market_id)
    names_by_upper = {key.upper(): value for key, value in constituent_names.items()}
    for report in reports:
        ticker = str(getattr(report, "ticker", "") or "").strip()
        if not ticker:
            kept.append(report)
            continue
        name = (
            constituent_names.get(ticker)
            or names_by_upper.get(ticker.upper())
            or getattr(report, "name", None)
        )
        hit = match_catalogue(
            ticker,
            index=index,
            policy=policy,
            name=name,
        )
        if hit is None and not _closed_isin_is_listed(ticker, index):
            skipped.append(ticker)
        else:
            kept.append(report)
    return kept, skipped


def _exception_tradable_flag(exc: dict[str, Any]) -> bool:
    if "tradable_on_t212" in exc:
        return bool(exc.get("tradable_on_t212"))
    return bool(exc.get("tradable_on_ii"))


def _overlay_row(
    *,
    ticker: str,
    market_id: str | None,
    isin: str | None,
    tradable: bool,
    deal_channel: str,
    confidence: str,
    basis: str,
    exchange_label: str | None,
    exception_reason: str | None,
    t212_hit: dict[str, Any] | None = None,
    updated_at: str,
) -> dict[str, Any]:
    t212_ticker = (t212_hit or {}).get("ticker")
    t212_isin = (t212_hit or {}).get("isin") or isin
    return {
        "ticker": ticker,
        "market": market_id,
        "isin": isin or t212_isin,
        # Canonical Trading 212 fields
        "tradable_on_t212": tradable,
        "t212_ticker": t212_ticker,
        "t212_isin": t212_isin,
        "t212_type": (t212_hit or {}).get("type"),
        "t212_currency": (t212_hit or {}).get("currencyCode"),
        "t212_exchange": (t212_hit or {}).get("exchangeCode") or exchange_label,
        "broker": "trading212",
        "broker_basis": basis,
        "broker_confidence": confidence,
        # Legacy aliases (dashboard / older packs)
        "ii_exchange": exchange_label or (t212_hit or {}).get("exchangeCode"),
        "tradable_on_ii": tradable,
        "deal_channel": deal_channel,
        "confidence": confidence,
        "basis": basis,
        "exception_reason": exception_reason,
        "updated_at": updated_at,
    }


def classify_ticker(
    ticker: str,
    *,
    market_id: str | None = None,
    isin: str | None = None,
    policy: dict[str, Any] | None = None,
    exceptions: dict[str, dict[str, Any]] | None = None,
    catalogue_index: dict[str, Any] | None = None,
    name: str | None = None,
) -> dict[str, Any]:
    """
    Classify one Yahoo ticker for Trading 212 tradability.

    Preference: curated exception → catalogue hit → venue allowlist → unknown.
    """
    policy = policy or load_t212_policy()
    exceptions = exceptions if exceptions is not None else load_t212_exceptions()
    key = (ticker or "").strip()
    now = datetime.now(UTC).date().isoformat()

    if key in exceptions:
        exc = exceptions[key]
        tradable = _exception_tradable_flag(exc)
        return _overlay_row(
            ticker=key,
            market_id=market_id,
            isin=exc.get("isin") or isin,
            tradable=tradable,
            deal_channel=exc.get("deal_channel") or ("online" if tradable else "n/a"),
            confidence=exc.get("confidence") or "curated",
            basis=exc.get("basis") or "exception",
            exchange_label=exc.get("t212_exchange") or exc.get("ii_exchange"),
            exception_reason=exc.get("exception_reason"),
            t212_hit={
                "ticker": exc.get("t212_ticker"),
                "isin": exc.get("isin"),
                "type": exc.get("t212_type"),
                "currencyCode": exc.get("t212_currency"),
                "exchangeCode": exc.get("t212_exchange") or exc.get("ii_exchange"),
            }
            if exc.get("t212_ticker") or exc.get("isin")
            else None,
            updated_at=now,
        )

    hit = match_catalogue(
        key,
        isin=isin,
        index=catalogue_index,
        policy=policy,
        name=name,
    )
    if hit is not None:
        return _overlay_row(
            ticker=key,
            market_id=market_id,
            isin=isin or hit.get("isin"),
            tradable=True,
            deal_channel="online",
            confidence="verified",
            basis="catalogue_hit",
            exchange_label=hit.get("exchangeCode"),
            exception_reason=None,
            t212_hit=hit,
            updated_at=now,
        )

    # --- Venue allowlist fallback (assumed) ---
    suf = yahoo_suffix(key)
    by_suffix = _suffix_index(policy)
    exchange_row = by_suffix.get(suf)

    if exchange_row is not None:
        phone_only = bool(exchange_row.get("phone_only"))
        online = bool(exchange_row.get("online_dealable")) and not phone_only
        venues = exchange_row.get("venues") or [
            exchange_row.get("t212_label") or exchange_row.get("ii_label")
        ]
        label = "/".join(str(v) for v in venues if v)
        return _overlay_row(
            ticker=key,
            market_id=market_id,
            isin=isin,
            tradable=online,
            deal_channel="phone" if phone_only else ("online" if online else "n/a"),
            confidence="assumed",
            basis="exchange_allowlist",
            exchange_label=label,
            exception_reason=(
                "Venue listed as phone orders only on legacy allowlist"
                if phone_only
                else (
                    None if online else "Not matched in T212 catalogue; allowlist marks non-online"
                )
            ),
            updated_at=now,
        )

    defaults = (policy.get("market_defaults") or {}).get(market_id or "", {})
    default_tradable = defaults.get("tradable_on_t212")
    if default_tradable is None:
        default_tradable = defaults.get("tradable_on_ii")
    if defaults and default_tradable is not None:
        tradable = bool(default_tradable)
        return _overlay_row(
            ticker=key,
            market_id=market_id,
            isin=isin,
            tradable=tradable,
            deal_channel=defaults.get("deal_channel") or ("online" if tradable else "n/a"),
            confidence=defaults.get("confidence") or "assumed",
            basis=defaults.get("basis") or "market_default",
            exchange_label=defaults.get("t212_exchange") or defaults.get("ii_exchange"),
            exception_reason=None,
            updated_at=now,
        )

    return _overlay_row(
        ticker=key,
        market_id=market_id,
        isin=isin,
        tradable=False,
        deal_channel="n/a",
        confidence="assumed",
        basis="unknown_venue",
        exchange_label=None,
        exception_reason=(
            f"No T212 catalogue match and Yahoo suffix {suf!r} is not on the "
            "fallback venue allowlist"
        ),
        updated_at=now,
    )


def _isin_lookup_for_market(library_root: Path, market_id: str) -> dict[str, str]:
    """Best-effort Yahoo ticker → ISIN from constituents or overlay artifacts."""
    out: dict[str, str] = {}
    path = market_dir(library_root, market_id) / "constituents" / "latest.json"
    if path.exists():
        rows = read_json(path)
        if isinstance(rows, list):
            for row in rows:
                if not isinstance(row, dict):
                    continue
                t = str(row.get("ticker") or "").strip()
                i = str(row.get("isin") or "").strip().upper()
                if t and i:
                    out[t] = i
    return out


def _names_for_market(library_root: Path, market_id: str) -> dict[str, str]:
    """Yahoo ticker → company name from constituents (or the FTSE 350 screen)."""
    if market_id == FTSE350_MARKET_ID:
        rows: Any = _ftse350_screen_rows(library_root)
    else:
        path = market_dir(library_root, market_id) / "constituents" / "latest.json"
        rows = read_json(path) if path.exists() else []
    out: dict[str, str] = {}
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict) and row.get("ticker") and row.get("name"):
            out[str(row["ticker"]).strip()] = str(row["name"])
    return out


def _ftse350_screen_rows(library_root: Path) -> list[dict[str, Any]]:
    """Rows of the latest live FTSE 350 screen snapshot (no library manifest)."""
    history = Path(library_root).parent / "history"
    runs = sorted(history.glob("run_*.json.gz")) or sorted(history.glob("run_*.json"))
    if not runs:
        return []
    payload = read_json(runs[-1])
    rows = payload.get("signals") if isinstance(payload, dict) else None
    return [row for row in rows or [] if isinstance(row, dict) and row.get("ticker")]


def _tickers_for_market(library_root: Path, market_id: str) -> list[str]:
    if market_id not in MARKET_REGISTRY:
        raise ValueError(f"Unknown market {market_id!r}")
    if market_id == FTSE350_MARKET_ID and not manifest_path(library_root, market_id).exists():
        return [str(row["ticker"]) for row in _ftse350_screen_rows(library_root)]
    manifest = load_manifest(library_root, market_id)
    tickers = [str(t) for t in (manifest.get("tickers") or []) if t]
    if tickers:
        return tickers
    path = market_dir(library_root, market_id) / "constituents" / "latest.json"
    if path.exists():
        rows = read_json(path)
        return [str(r["ticker"]) for r in rows if isinstance(r, dict) and r.get("ticker")]
    return []


def build_market_overlay(
    library_root: Path,
    market_id: str,
    *,
    policy: dict[str, Any] | None = None,
    exceptions: dict[str, dict[str, Any]] | None = None,
    catalogue_index: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    root = t212_coverage_root(library_root)
    policy = policy or load_t212_policy(root)
    exceptions = exceptions if exceptions is not None else load_t212_exceptions(root)
    if catalogue_index is None:
        catalogue_index = load_catalogue_index(library_root)
    isins = _isin_lookup_for_market(library_root, market_id)
    names = _names_for_market(library_root, market_id)
    return [
        classify_ticker(
            ticker,
            market_id=market_id,
            isin=isins.get(ticker),
            policy=policy,
            exceptions=exceptions,
            catalogue_index=catalogue_index,
            name=names.get(ticker),
        )
        for ticker in _tickers_for_market(library_root, market_id)
    ]


def _write_overlay_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = [
        "ticker",
        "market",
        "isin",
        "tradable_on_t212",
        "t212_ticker",
        "t212_isin",
        "t212_type",
        "t212_currency",
        "t212_exchange",
        "broker_basis",
        "broker_confidence",
        "ii_exchange",
        "tradable_on_ii",
        "deal_channel",
        "confidence",
        "basis",
        "exception_reason",
        "updated_at",
    ]
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            out = dict(row)
            for bool_key in ("tradable_on_t212", "tradable_on_ii"):
                if isinstance(out.get(bool_key), bool):
                    out[bool_key] = "true" if out[bool_key] else "false"
            writer.writerow(out)


def _market_stats(rows: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(rows)
    tradable = sum(1 for r in rows if r.get("tradable_on_t212") is True)
    catalogue = sum(1 for r in rows if r.get("broker_basis") == "catalogue_hit")
    phone = sum(1 for r in rows if r.get("deal_channel") == "phone")
    unknown = sum(1 for r in rows if r.get("basis") == "unknown_venue")
    curated = sum(1 for r in rows if r.get("confidence") == "curated")
    return {
        "ticker_count": total,
        "tradable_count": tradable,
        "tradable_pct": round(tradable / total, 4) if total else 0.0,
        "catalogue_hit_count": catalogue,
        "phone_only_count": phone,
        "unknown_venue_count": unknown,
        "curated_exception_count": curated,
    }


def build_t212_overlays(
    library_root: Path | None = None,
    markets: list[str] | None = None,
    *,
    write: bool = True,
) -> dict[str, Any]:
    """
    Build per-market Trading 212 overlays for library markets and the live
    FTSE 350 screen (tickers from its latest run snapshot).
    """
    library_root = Path(library_root or DEFAULT_LIBRARY_ROOT)
    t212_root = t212_coverage_root(library_root)
    t212_root.mkdir(parents=True, exist_ok=True)
    policy = load_t212_policy(t212_root)
    exceptions = load_t212_exceptions(t212_root)
    catalogue_index = load_catalogue_index(library_root)
    catalogue_meta = load_catalogue_meta(library_root)

    if markets is None:
        markets = list(MARKET_REGISTRY)

    per_market: dict[str, Any] = {}
    for market_id in markets:
        rows = build_market_overlay(
            library_root,
            market_id,
            policy=policy,
            exceptions=exceptions,
            catalogue_index=catalogue_index,
        )
        stats = _market_stats(rows)
        non_tradable = [
            {
                "ticker": r["ticker"],
                "t212_exchange": r.get("t212_exchange"),
                "ii_exchange": r.get("ii_exchange"),
                "deal_channel": r.get("deal_channel"),
                "basis": r.get("basis"),
                "exception_reason": r.get("exception_reason"),
            }
            for r in rows
            if r.get("tradable_on_t212") is not True
        ]
        per_market[market_id] = {
            **stats,
            "non_tradable_sample": non_tradable[:20],
            "path": f"by_market/{market_id}.csv",
        }
        if write:
            _write_overlay_csv(t212_root / "by_market" / f"{market_id}.csv", rows)
            write_json(
                t212_root / "by_market" / f"{market_id}.json",
                {
                    "market": market_id,
                    "broker": "trading212",
                    "as_of": datetime.now(UTC).isoformat(),
                    "stats": stats,
                    "rows": rows,
                },
                compact=True,
            )
            logger.info(
                "T212 overlay %s: %d/%d tradable (%d catalogue hits)",
                market_id,
                stats["tradable_count"],
                stats["ticker_count"],
                stats["catalogue_hit_count"],
            )

    summary = {
        "schema_version": 2,
        "broker": "trading212",
        "as_of": datetime.now(UTC).isoformat(),
        "policy_as_of": policy.get("as_of"),
        "catalogue": catalogue_meta,
        "catalogue_loaded": catalogue_index is not None,
        "source_urls": policy.get("source_urls"),
        "note": (
            "Advisory Trading 212 overlay — catalogue hits are verified presence; "
            "allowlist rows are assumed. Does not filter library screens or the live "
            "FTSE 350 path. Fetch catalogue: ftse-library t212-catalogue."
        ),
        "markets": per_market,
        "next_slices": policy.get("next_slices") or [],
        "totals": {
            "markets": len(per_market),
            "tickers": sum(m["ticker_count"] for m in per_market.values()),
            "tradable": sum(m["tradable_count"] for m in per_market.values()),
            "catalogue_hits": sum(m.get("catalogue_hit_count", 0) for m in per_market.values()),
            "unknown_venue": sum(m["unknown_venue_count"] for m in per_market.values()),
        },
    }
    if write:
        write_json(t212_root / SUMMARY_NAME, summary, compact=False)
        (t212_root / "README.md").write_text(
            "\n".join(
                [
                    "# Trading 212 coverage overlay",
                    "",
                    "Tradable north star for library markets and the live FTSE 350 screen.",
                    "",
                    "- `catalogue/` — instruments dump + compact ISIN/shortName index "
                    "(`ftse-library t212-catalogue`)",
                    "- `policy.json` — suffix↔exchange hints + venue allowlist fallback",
                    "- `exceptions.json` — curated ticker overrides",
                    "- `by_market/*` — per-ticker overlay (`ftse-library t212-overlay`)",
                    "- `summary.json` — rollup stats",
                    "- `unavailable_watch.json` — dashboard bypass seed",
                    "",
                    "Does not change live FTSE 350 screening. No live order placement.",
                    "",
                ]
            ),
            encoding="utf-8",
        )
    return summary


def build_ii_overlays(
    library_root: Path | None = None,
    markets: list[str] | None = None,
    *,
    write: bool = True,
) -> dict[str, Any]:
    """Backward-compatible alias for :func:`build_t212_overlays`."""
    return build_t212_overlays(library_root, markets, write=write)


# Advertised / commonly reported Trading 212 Invest venues → suggested library slices.
# Catalogue exchange-code stats refine these when a dump is present.
T212_VENUE_LADDER_GAPS: list[dict[str, Any]] = [
    {
        "id": "atx",
        "label": "ATX (Austria / Wiener Börse)",
        "priority": 1,
        "yahoo_suffix": ".VI",
        "t212_exchange_hints": ["VI", "AT", "VIE"],
        "rationale": (
            "Wiener Börse is listed on Trading 212's Invest instruments marketing; "
            "no offline library market yet."
        ),
        "wikipedia_index": "ATX",
    },
    {
        "id": "psi20",
        "label": "PSI 20 (Portugal / Euronext Lisbon)",
        "priority": 2,
        "yahoo_suffix": ".LS",
        "t212_exchange_hints": ["LS", "PL", "PT"],
        "rationale": (
            "Euronext Lisbon appears on Trading 212 Invest venue lists; library has "
            "other Euronext slices (PA/AS/BR) but not Lisbon."
        ),
        "wikipedia_index": "PSI-20",
    },
    {
        "id": "smi",
        "label": "SMI (Switzerland / SIX)",
        "priority": 3,
        "yahoo_suffix": ".SW",
        "t212_exchange_hints": ["SW", "VX", "CH"],
        "rationale": (
            "SIX Swiss is widely reported on Trading 212 Invest stock coverage; "
            "suffix map exists but no dedicated library market."
        ),
        "wikipedia_index": "Swiss Market Index",
    },
    {
        "id": "omxs30",
        "label": "OMX Stockholm 30",
        "priority": 4,
        "yahoo_suffix": ".ST",
        "t212_exchange_hints": ["ST", "SS", "SE"],
        "rationale": (
            "OMX Nordic coverage is reported for Trading 212 Invest; would also "
            "resolve EURO STOXX 50 Nordic names currently curated as exceptions "
            "(e.g. Helsinki/Stockholm dual listings)."
        ),
        "wikipedia_index": "OMX Stockholm 30",
    },
    {
        "id": "iseq20",
        "label": "ISEQ 20 (Ireland)",
        "priority": 5,
        "yahoo_suffix": ".IR",
        "t212_exchange_hints": ["IR", "ID", "IE"],
        "rationale": (
            "Euronext Dublin / Ireland is in the coverage suffix map (.IR) but has "
            "no offline library slice yet."
        ),
        "wikipedia_index": "ISEQ 20",
    },
]


def _catalogue_exchange_stats(index: dict[str, Any] | None) -> dict[str, Any]:
    if not index:
        return {"exchange_counts": {}, "stock_exchange_counts": {}, "type_counts": {}}
    by_ticker = index.get("by_ticker") or {}
    exchange_counts: dict[str, int] = {}
    stock_exchange_counts: dict[str, int] = {}
    for row in by_ticker.values():
        if not isinstance(row, dict):
            continue
        code = str(row.get("exchangeCode") or "UNKNOWN").upper()
        exchange_counts[code] = exchange_counts.get(code, 0) + 1
        if str(row.get("type") or "").upper() == "STOCK":
            stock_exchange_counts[code] = stock_exchange_counts.get(code, 0) + 1
    return {
        "exchange_counts": dict(sorted(exchange_counts.items(), key=lambda kv: (-kv[1], kv[0]))),
        "stock_exchange_counts": dict(
            sorted(stock_exchange_counts.items(), key=lambda kv: (-kv[1], kv[0]))
        ),
        "type_counts": index.get("type_counts") or {},
    }


def assess_t212_alignment(
    library_root: Path | None = None,
    markets: list[str] | None = None,
    *,
    write: bool = True,
    allowlist_only: bool = False,
) -> dict[str, Any]:
    """
    Compare offline library markets to the Trading 212 catalogue (when present).

    Without a catalogue, reports allowlist-assumed coverage and venue-gap
    suggestions from ``T212_VENUE_LADDER_GAPS`` (provisional).
    """
    library_root = Path(library_root or DEFAULT_LIBRARY_ROOT)
    t212_root = t212_coverage_root(library_root)
    catalogue_index = None if allowlist_only else load_catalogue_index(library_root)
    catalogue_meta = None if allowlist_only else load_catalogue_meta(library_root)
    has_catalogue = catalogue_index is not None

    overlay = build_t212_overlays(
        library_root,
        markets=markets,
        write=False,
    )
    # When catalogue missing, build_t212_overlays still works via allowlist.

    market_rows: list[dict[str, Any]] = []
    for mid, stats in (overlay.get("markets") or {}).items():
        total = int(stats.get("ticker_count") or 0)
        tradable = int(stats.get("tradable_count") or 0)
        catalogue_hits = int(stats.get("catalogue_hit_count") or 0)
        market_rows.append(
            {
                "market": mid,
                "ticker_count": total,
                "tradable_count": tradable,
                "tradable_pct": stats.get("tradable_pct") or 0.0,
                "catalogue_hit_count": catalogue_hits,
                "catalogue_hit_pct": round(catalogue_hits / total, 4) if total else 0.0,
                "unknown_venue_count": stats.get("unknown_venue_count") or 0,
                "curated_exception_count": stats.get("curated_exception_count") or 0,
                "non_tradable_sample": stats.get("non_tradable_sample") or [],
                "mode": "catalogue" if has_catalogue else "allowlist_assumed",
            }
        )
    market_rows.sort(key=lambda r: (r["catalogue_hit_pct"], r["tradable_pct"], r["market"]))

    exch_stats = _catalogue_exchange_stats(catalogue_index)

    suggestions: list[dict[str, Any]] = []
    for gap in T212_VENUE_LADDER_GAPS:
        hints = {str(h).upper() for h in gap.get("t212_exchange_hints") or []}
        in_library = gap["id"] in MARKET_REGISTRY
        catalogue_support = None
        if has_catalogue:
            hits = {h: (exch_stats.get("stock_exchange_counts") or {}).get(h, 0) for h in hints}
            catalogue_support = {
                "matched_hints": {k: v for k, v in hits.items() if v},
                "stock_count_on_hints": sum(hits.values()),
                "supported": sum(hits.values()) > 0,
            }
            # Skip suggesting markets with zero catalogue presence when we have data.
            if catalogue_support["stock_count_on_hints"] == 0:
                continue
        if in_library:
            continue
        suggestions.append(
            {
                **gap,
                "in_library": False,
                "catalogue_support": catalogue_support,
                "status": "candidate",
            }
        )

    # Markets already in library but weak catalogue hit rate (when catalogue present).
    weak_existing: list[dict[str, Any]] = []
    if has_catalogue:
        for row in market_rows:
            if row["ticker_count"] and row["catalogue_hit_pct"] < 0.7:
                weak_existing.append(
                    {
                        "market": row["market"],
                        "catalogue_hit_pct": row["catalogue_hit_pct"],
                        "catalogue_hit_count": row["catalogue_hit_count"],
                        "ticker_count": row["ticker_count"],
                        "note": (
                            "Low catalogue match — verify Yahoo↔T212 ticker mapping "
                            "or trim non-tradable names via unavailable watch."
                        ),
                    }
                )

    report = {
        "schema_version": 1,
        "broker": "trading212",
        "as_of": datetime.now(UTC).isoformat(),
        "catalogue_loaded": has_catalogue,
        "catalogue": catalogue_meta,
        "mode": "catalogue" if has_catalogue else "allowlist_assumed",
        "note": (
            "Catalogue mode uses verified T212 instrument presence. "
            "Allowlist-assumed mode only checks Yahoo-suffix heuristics and "
            "overstates tradability until `ftse-library t212-catalogue` is run."
            if not has_catalogue
            else "Alignment uses ISIN/shortName catalogue hits vs library manifests."
        ),
        "library_totals": overlay.get("totals"),
        "markets": market_rows,
        "catalogue_exchange_stats": exch_stats if has_catalogue else None,
        "suggested_ladder_markets": suggestions,
        "weak_existing_markets": weak_existing,
        "covered_library_markets": sorted(mid for mid in MARKET_REGISTRY if mid != "ftse350"),
    }
    if write:
        t212_root.mkdir(parents=True, exist_ok=True)
        write_json(t212_root / "alignment_report.json", report, compact=False)
    return report


def annotate_shortlist_rows(
    rows: list[dict[str, Any]],
    *,
    market_id: str | None = None,
    library_root: Path | None = None,
) -> list[dict[str, Any]]:
    """Attach Trading 212 overlay fields to shortlist/signal dict rows (advisory)."""
    library_root = Path(library_root or DEFAULT_LIBRARY_ROOT)
    root = t212_coverage_root(library_root)
    policy = load_t212_policy(root)
    exceptions = load_t212_exceptions(root)
    catalogue_index = load_catalogue_index(library_root)
    annotated: list[dict[str, Any]] = []
    for row in rows:
        ticker = str(row.get("ticker") or "")
        mid = market_id or row.get("market")
        overlay = classify_ticker(
            ticker,
            market_id=str(mid) if mid else None,
            isin=str(row["isin"]).strip().upper() if row.get("isin") else None,
            policy=policy,
            exceptions=exceptions,
            catalogue_index=catalogue_index,
            name=str(row["name"]) if row.get("name") else None,
        )
        merged = dict(row)
        merged["tradable_on_t212"] = overlay["tradable_on_t212"]
        merged["t212_ticker"] = overlay.get("t212_ticker")
        merged["t212_isin"] = overlay.get("t212_isin")
        merged["t212_type"] = overlay.get("t212_type")
        merged["t212_currency"] = overlay.get("t212_currency")
        merged["broker_basis"] = overlay.get("broker_basis")
        merged["broker_confidence"] = overlay.get("broker_confidence")
        # Legacy aliases
        merged["tradable_on_ii"] = overlay["tradable_on_t212"]
        merged["ii_tradable"] = overlay["tradable_on_t212"]
        merged["ii_deal_channel"] = overlay["deal_channel"]
        merged["ii_confidence"] = overlay["confidence"]
        merged["ii_exchange"] = overlay.get("ii_exchange")
        merged["ii_basis"] = overlay.get("basis")
        annotated.append(merged)
    return annotated


def annotate_dashboard_reports(
    reports: list[dict[str, Any]],
    *,
    library_root: Path | None = None,
    market_id: str | None = None,
) -> list[dict[str, Any]]:
    """Annotate live dashboard reports with T212 overlay fields (advisory)."""
    try:
        return annotate_shortlist_rows(reports, market_id=market_id, library_root=library_root)
    except FileNotFoundError:
        logger.warning("T212 coverage policy missing — skipping dashboard annotation")
        return reports
