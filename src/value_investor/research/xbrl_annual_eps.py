"""Annual EPS from ESEF / UKSEF iXBRL filings (filings.xbrl.org) for non-US names.

Since 2026-12-01 Yahoo no longer returns ``Basic EPS``, ``Diluted EPS``, ``Basic
Average Shares`` and ``Diluted Average Shares`` on annual income statements for
non-US listings. ``vendor_row_carry_forward`` (when merged) keeps values already
fetched; it cannot cover a newly reported fiscal year. This module reads the same
rows from the issuer's own annual report as indexed by the free filings.xbrl.org
API (UK main market and EEA issuers since FY2021).

Flow per ticker:

1. Resolve the LEI: the ``sources/xbrl_annual_eps.json`` cache, then the shared
   issuer-identifier cache, then a scored filings.xbrl.org ``ilike`` name search,
   then one GLEIF lookup. The resolved entity name must share a word with the
   company name.
2. List the entity's filings (newest first) and download only the xBRL-JSON of
   filings that cover fiscal years still missing EPS. Each download is reduced
   to a small per-year extract kept in ``sources/xbrl_annual_eps.json``; the
   multi-megabyte JSON is never stored.
3. ``apply_xbrl_eps_fills`` fills only rows the vendor (or vendor carry-forward)
   left missing for fiscal years ``financials_annual.json`` already has, and
   lists each one under ``filled_from_xbrl`` with year, label, value, source URL
   and basis. Vendor values always win.

Basis:

* ``xbrl_tagged`` — the filing tags the value as a numeric fact with no
  dimensions (``ifrs-full:BasicEarningsLossPerShare`` etc.).
* ``xbrl_derived_profit_over_shares`` — EPS is not tagged (e.g. Harbour Energy
  only tags it inside the EPS note text). Basic EPS is profit attributable to
  ordinary equity holders of the parent (else to all owners of the parent) over
  the tagged weighted average share count, otherwise
  over the Yahoo balance-sheet ``Ordinary Shares Number`` for the same year
  (``derived_basis`` names which). Otherwise left missing. Derived rows fill
  ``Basic EPS`` only; share-count rows are filled only from tagged facts.
* ``results_text_validated`` — no XBRL EPS for the year; ``Basic EPS`` read from
  stored results text and cross-checked (``results_text_eps``).

Units follow Yahoo's convention: reporting currency per share (Tesco FY2026
0.275 GBP, not 27.5p). A filing tagged in pence (``GBX``) is divided by 100.

Every rewrite of ``financials_annual.json`` (research ingest, statement fetch)
calls ``strip_xbrl_fills`` on the previous file before any vendor carry-forward
and ``apply_xbrl_eps_fills`` afterwards, so XBRL values are never relabelled as
vendor values and are refreshed from the per-ticker extract.

Runbook: docs/ops/xbrl-annual-eps.md.
"""

from __future__ import annotations

import argparse
import gzip
import http.client
import json
import logging
import math
import re
import sys
import time
import urllib.error
import urllib.parse
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from value_investor.research import esef_ixbrl
from value_investor.storage import read_json, resolve_json_path, write_json

logger = logging.getLogger(__name__)

API_BASE = "https://filings.xbrl.org/api"
FILINGS_BASE = "https://filings.xbrl.org"
SOURCE_FILENAME = "xbrl_annual_eps.json"
FINANCIALS_FILENAME = "financials_annual.json"
SCHEMA_VERSION = 1
# Bump when extraction rules change so cached extracts covering a needed year are re-read.
EXTRACT_VERSION = 2
SOURCE_NAME = "filings_xbrl_org"
AMF_PACKAGE_SOURCE = esef_ixbrl.SOURCE

FILL_KEY = "filled_from_xbrl"
SKIP_KEY = "xbrl_fill_skipped"
CARRIED_FORWARD_KEY = "carried_forward"
STATEMENT = "income_statement"
BALANCE_SHEET = "balance_sheet"
BALANCE_SHARES_LABEL = "Ordinary Shares Number"
NET_INCOME_LABELS = ("Net Income Common Stockholders", "Net Income")
REPORTING_CURRENCY_KEYS = ("reporting_currency", "financialCurrency", "currency")

BASIS_TAGGED = "xbrl_tagged"
BASIS_DERIVED = "xbrl_derived_profit_over_shares"
BASIS_RESULTS_TEXT = "results_text_validated"
RESULTS_TEXT_KEY = "results_text"
DERIVED_FROM_XBRL_SHARES = "xbrl_weighted_average_shares"
DERIVED_FROM_BALANCE_SHEET = "yahoo_balance_sheet_ordinary_shares_year_end"

BASIC_EPS = "Basic EPS"
DILUTED_EPS = "Diluted EPS"
BASIC_SHARES = "Basic Average Shares"
DILUTED_SHARES = "Diluted Average Shares"
EPS_LABELS = (DILUTED_EPS, BASIC_EPS)
FILL_LABELS = (BASIC_EPS, DILUTED_EPS, BASIC_SHARES, DILUTED_SHARES)

# Extract field per income-statement label.
LABEL_FIELDS = {
    BASIC_EPS: "basic_eps",
    DILUTED_EPS: "diluted_eps",
    BASIC_SHARES: "basic_shares",
    DILUTED_SHARES: "diluted_shares",
}

# Concept priority per field; the first concept tagged for a period wins.
FIELD_CONCEPTS: dict[str, tuple[str, ...]] = {
    "basic_eps": (
        "ifrs-full:BasicEarningsLossPerShare",
        "ifrs-full:BasicAndDilutedEarningsLossPerShare",
    ),
    "diluted_eps": (
        "ifrs-full:DilutedEarningsLossPerShare",
        "ifrs-full:BasicAndDilutedEarningsLossPerShare",
    ),
    "basic_shares": ("ifrs-full:WeightedAverageShares",),
    "diluted_shares": ("ifrs-full:AdjustedWeightedAverageShares",),
    "profit_ordinary": ("ifrs-full:ProfitLossAttributableToOrdinaryEquityHoldersOfParentEntity",),
    "profit_attributable": ("ifrs-full:ProfitLossAttributableToOwnersOfParent",),
}
# EPS numerator first (excludes AT1 / hybrid holders), then all owners of the parent.
PROFIT_FIELDS = ("profit_ordinary", "profit_attributable")
PER_SHARE_FIELDS = frozenset({"basic_eps", "diluted_eps"})
SHARE_FIELDS = frozenset({"basic_shares", "diluted_shares"})
# concept, entity, period, unit — anything more is a segment / member breakdown.
PLAIN_DIMENSIONS = frozenset({"concept", "entity", "period", "unit"})
MEMBER_RANK_OFFSET = 100
_REPORTED_MEMBER_RE = re.compile(r"reported|statutory")
_EXCLUDED_MEMBER_RE = re.compile(
    r"adjust|underlying|before|exclud|alternative|proforma|pro_forma|continuing|discontinu|segment"
)
# EPS / implied EPS (profit ÷ shares): ~1 in major units, ~100 when tagged in pence.
MAJOR_UNIT_RATIO = (0.5, 2.0)
MINOR_UNIT_RATIO = (50.0, 200.0)

# Annual duration window (52/53-week years included).
MIN_ANNUAL_DAYS = 340
MAX_ANNUAL_DAYS = 380
# Net income cross-check band (XBRL profit vs Yahoo net income for the same year).
NET_INCOME_RATIO_MIN = 0.4
NET_INCOME_RATIO_MAX = 2.5

REQUEST_SLEEP_S = 1.0
FILINGS_PAGE_SIZE = 8
MAX_FILINGS_KEPT = 6
DEFAULT_MAX_DOWNLOADS_PER_TICKER = 2
# Fetch for the newest fiscal years only; two filings cover three years.
NEEDED_RECENT_YEARS = 3
FILINGS_RECHECK_DAYS = 7
MISSING_YEAR_RECHECK_DAYS = 1
UNRESOLVED_RECHECK_DAYS = 14
LIST_TIMEOUT_S = 40
JSON_TIMEOUT_S = 120
# Nightly shards hit filings.xbrl.org in parallel; occasional 40s timeouts and 5xx.
JSON_GET_RETRIES = 2
_RETRYABLE_HTTP_CODES = frozenset({429, 502, 503, 504})

DEFAULT_DATA_DIR = Path("docs/data")
DEFAULT_LIBRARY_ROOT = Path("docs/data/library")
DEFAULT_SUMMARY_PATH = DEFAULT_DATA_DIR / "xbrl_annual_eps.json"
DEFAULT_MAX_TICKERS = 80
DEFAULT_MAX_RUNTIME_SECONDS = 900

# Library markets whose issuers file ESEF / UKSEF annual reports.
ESEF_MARKETS = (
    "aex",
    "aim",
    "atx",
    "bel20",
    "cac40",
    "dax",
    "euro_stoxx50",
    "ftse_mib",
    "ftse_smallcap",
    "ibex35",
    "iseq20",
    "omxs30",
    "psi20",
)
FTSE_MARKET = "ftse350"
BUY_TIER_SIGNALS = frozenset({"buy", "strong_buy"})

TIER_HOLDING = "holding"
TIER_FTSE_BUY = "ftse_buy_tier"
TIER_LIBRARY_BUY = "library_buy_tier"
TIER_ORDER = {TIER_HOLDING: 0, TIER_FTSE_BUY: 1, TIER_LIBRARY_BUY: 2}

OPS_COVERAGE_TITLE = "Annual EPS sources on holdings and buy tier (observe)"
OPS_MISSING_TITLE = "Annual EPS missing on latest fiscal year (holdings / buy tier)"
OPS_FAILED_TITLE = "Annual EPS source check failed"
OPS_MISSING_LIST_LIMIT = 10

_NAME_STOPWORDS = frozenset(
    {
        "plc",
        "ltd",
        "limited",
        "group",
        "holdings",
        "holding",
        "the",
        "and",
        "company",
        "corporation",
        "international",
        "sa",
        "se",
        "nv",
        "ag",
        "spa",
        "ab",
        "asa",
        "oyj",
    }
)

HttpGet = Callable[..., bytes]


# --------------------------------------------------------------------------- helpers


def _usable(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(float(value))


def _num(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _year_sort(year: Any) -> int:
    try:
        return int(str(year)[:4])
    except ValueError:
        return 0


def _parse_dt(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        out = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return out if out.tzinfo else out.replace(tzinfo=UTC)


def _absolute_url(path: str) -> str:
    path = str(path or "").strip()
    if not path:
        return ""
    return path if path.startswith("http") else f"{FILINGS_BASE}{path}"


def _name_tokens(value: str) -> set[str]:
    return {
        tok
        for tok in re.split(r"[^a-z0-9]+", (value or "").lower())
        if len(tok) >= 3 and tok not in _NAME_STOPWORDS
    }


def names_match(company_name: str, entity_name: str) -> bool:
    """True when the filer name shares a significant word with the company name."""
    left, right = _name_tokens(company_name), _name_tokens(entity_name)
    return bool(left and right and left & right)


def _period_bounds(period: str) -> tuple[date, date] | None:
    """``start/end`` (xBRL-JSON, end exclusive at midnight) → inclusive dates."""
    if "/" not in str(period or ""):
        return None
    start_raw, end_raw = str(period).split("/", 1)
    try:
        start_dt = datetime.fromisoformat(start_raw)
        end_dt = datetime.fromisoformat(end_raw)
    except ValueError:
        return None
    end = end_dt.date()
    if end_dt.time() == datetime.min.time() and "T" in end_raw:
        end -= timedelta(days=1)
    return start_dt.date(), end


def _unit_currency(unit: str) -> tuple[str | None, float]:
    """Currency and scale-to-major for ``iso4217:GBP[/xbrli:shares]`` units."""
    numerator = str(unit or "").split("/", 1)[0]
    if not numerator.startswith("iso4217:"):
        return None, 1.0
    code = numerator.split(":", 1)[1]
    if code in {"GBX", "GBp"}:
        return "GBP", 0.01
    return code.upper(), 1.0


# --------------------------------------------------------------------------- extraction


def extract_annual_facts(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Per fiscal year (period-end year): EPS, weighted shares and owners' profit.

    Uses facts with no extra dimensions and an annual duration; a fact with one
    extra dimension whose member is the reported / statutory measure (Vistry
    FY2025) is used only when no plain fact exists. Fields are
    ``basic_eps`` / ``diluted_eps`` (currency units per share), ``basic_shares`` /
    ``diluted_shares``, ``profit_ordinary`` / ``profit_attributable``, plus ``currency``,
    ``period_start``, ``period_end`` and ``concepts`` (field → concept used).
    """
    facts = payload.get("facts") if isinstance(payload, dict) else None
    if not isinstance(facts, dict):
        return {}
    wanted: dict[str, list[tuple[str, int]]] = {}
    for fld, concepts in FIELD_CONCEPTS.items():
        for rank, concept in enumerate(concepts):
            wanted.setdefault(concept, []).append((fld, rank))
    # (year, field) → (rank, value, concept, currency, start, end)
    best: dict[tuple[str, str], tuple[int, float, str, str | None, date, date]] = {}
    for fact in facts.values():
        if not isinstance(fact, dict):
            continue
        dims = fact.get("dimensions")
        if not isinstance(dims, dict) or not PLAIN_DIMENSIONS <= set(dims):
            continue
        extra = set(dims) - PLAIN_DIMENSIONS
        member = ""
        if extra:
            if len(extra) != 1:
                continue
            member = str(dims[next(iter(extra))])
            if not _reported_member(member):
                continue
        concept = str(dims.get("concept") or "")
        hits = wanted.get(concept)
        if not hits:
            continue
        bounds = _period_bounds(str(dims.get("period") or ""))
        if bounds is None:
            continue
        start, end = bounds
        if not MIN_ANNUAL_DAYS <= (end - start).days <= MAX_ANNUAL_DAYS:
            continue
        raw_value = _num(fact.get("value"))
        if raw_value is None:
            continue
        for fld, base_rank in hits:
            rank = base_rank + (MEMBER_RANK_OFFSET if member else 0)
            value = raw_value
            currency: str | None = None
            if fld not in SHARE_FIELDS:
                currency, scale = _unit_currency(str(dims.get("unit") or ""))
                if currency is None:
                    continue
                value *= scale
            key = (str(end.year), fld)
            prior = best.get(key)
            if prior is None or rank < prior[0]:
                label = f"{concept}|{member}" if member else concept
                best[key] = (rank, value, label, currency, start, end)

    years: dict[str, dict[str, Any]] = {}
    for (year, fld), (_rank, value, concept, currency, start, end) in best.items():
        row = years.setdefault(year, {"concepts": {}})
        row[fld] = value
        row["concepts"][fld] = concept
        if currency and fld in PER_SHARE_FIELDS:
            row["currency"] = currency
        elif currency and "currency" not in row:
            row["currency"] = currency
        row.setdefault("period_start", start.isoformat())
        row.setdefault("period_end", end.isoformat())
    return dict(sorted(years.items(), key=lambda item: -_year_sort(item[0])))


def _reported_member(member: str) -> bool:
    """True for a member naming the reported / statutory total, not an adjusted view."""
    name = member.rsplit(":", 1)[-1].lower()
    return bool(_REPORTED_MEMBER_RE.search(name)) and not _EXCLUDED_MEMBER_RE.search(name)


def _filing_row(item: dict[str, Any]) -> dict[str, Any] | None:
    attrs = item.get("attributes") if isinstance(item, dict) else None
    if not isinstance(attrs, dict):
        return None
    period_end = str(attrs.get("period_end") or "")[:10]
    json_url = _absolute_url(str(attrs.get("json_url") or ""))
    if not period_end or not json_url:
        return None
    return {
        "fxo_id": str(attrs.get("fxo_id") or item.get("id") or ""),
        "period_end": period_end,
        "date_added": str(attrs.get("date_added") or ""),
        "country": str(attrs.get("country") or ""),
        "json_url": json_url,
    }


def one_filing_per_period(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Newest-added filing per period end, newest period first."""
    best: dict[str, dict[str, Any]] = {}
    for row in rows:
        current = best.get(row["period_end"])
        if current is None or str(row.get("date_added")) > str(current.get("date_added")):
            best[row["period_end"]] = row
    return [best[key] for key in sorted(best, reverse=True)]


def merge_annual_view(filings: Iterable[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """One row per fiscal year from all extracts.

    A year is taken from the filing whose own period ends in that year (as first
    reported) when that filing tagged it, otherwise from the newest filing that
    carries it as a comparative.
    """
    candidates: dict[str, list[tuple[int, str, dict[str, Any], dict[str, Any]]]] = {}
    for filing in filings:
        years = filing.get("years")
        if not isinstance(years, dict):
            continue
        own_year = str(filing.get("period_end") or "")[:4]
        for year, row in years.items():
            if not isinstance(row, dict):
                continue
            primary = 0 if str(year) == own_year else 1
            candidates.setdefault(str(year), []).append(
                (primary, str(filing.get("date_added") or ""), filing, row)
            )
    view: dict[str, dict[str, Any]] = {}
    for year, rows in candidates.items():
        rows.sort(key=lambda item: item[1], reverse=True)
        rows.sort(key=lambda item: item[0])
        primary, _added, filing, row = rows[0]
        merged = {k: v for k, v in row.items() if k != "concepts"}
        merged["concepts"] = dict(row.get("concepts") or {})
        merged["fxo_id"] = filing.get("fxo_id")
        merged["filing_period_end"] = filing.get("period_end")
        merged["json_url"] = filing.get("json_url")
        merged["as_comparative"] = bool(primary)
        view[year] = merged
    return dict(sorted(view.items(), key=lambda item: -_year_sort(item[0])))


# --------------------------------------------------------------------------- source file


def _load_xbrl_file(sources_dir: Path) -> dict[str, Any] | None:
    resolved = resolve_json_path(Path(sources_dir) / SOURCE_FILENAME)
    if resolved is None:
        return None
    try:
        payload = read_json(resolved)
    except (OSError, ValueError, TypeError):
        return None
    return payload if isinstance(payload, dict) else None


def load_xbrl_eps_source(sources_dir: Path) -> dict[str, Any] | None:
    """XBRL extract plus ``results_text`` (``sources/results_text_eps.json`` annual)."""
    from value_investor.research.results_text_eps import load_results_text_eps

    payload = _load_xbrl_file(sources_dir)
    text = load_results_text_eps(sources_dir)
    text_annual = (text or {}).get("annual")
    if not isinstance(text_annual, dict) or not text_annual:
        return payload
    return {**(payload or {}), RESULTS_TEXT_KEY: text_annual}


def _write_source(sources_dir: Path, payload: dict[str, Any]) -> Path:
    path = Path(sources_dir) / SOURCE_FILENAME
    path.parent.mkdir(parents=True, exist_ok=True)
    return write_json(path, payload, compact=True, compress=False)


# --------------------------------------------------------------------------- merge


def _statement(payload: Any, key: str = STATEMENT) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    block = payload.get(key)
    return block if isinstance(block, dict) else {}


def strip_xbrl_fills(payload: Any) -> dict[str, Any]:
    """Copy of ``payload`` without values a previous XBRL fill wrote.

    Call on the previous ``financials_annual.json`` before vendor carry-forward
    so an XBRL value is not kept as if the vendor had returned it.
    """
    if not isinstance(payload, dict):
        return {}
    out = dict(payload)
    entries = out.pop(FILL_KEY, None)
    out.pop(SKIP_KEY, None)
    rows = _statement(out)
    if not rows or not isinstance(entries, list):
        return out
    copied = {year: dict(row) if isinstance(row, dict) else row for year, row in rows.items()}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        row = copied.get(str(entry.get("year") or ""))
        label = str(entry.get("label") or "")
        if isinstance(row, dict):
            row.pop(label, None)
    out[STATEMENT] = copied
    return out


def _net_income(row: dict[str, Any]) -> float | None:
    for label in NET_INCOME_LABELS:
        value = _num(row.get(label))
        if value is not None:
            return value
    return None


def _xbrl_profit(xbrl_row: dict[str, Any]) -> tuple[float, str] | None:
    for fld in PROFIT_FIELDS:
        value = _num(xbrl_row.get(fld))
        if value is not None:
            return value, fld
    return None


def _net_income_mismatch(vendor_row: dict[str, Any], xbrl_row: dict[str, Any]) -> bool:
    picked = _xbrl_profit(xbrl_row)
    profit = picked[0] if picked else None
    vendor = _net_income(vendor_row)
    if profit is None or vendor is None or profit == 0 or vendor == 0:
        return False
    ratio = vendor / profit
    return not NET_INCOME_RATIO_MIN <= ratio <= NET_INCOME_RATIO_MAX


def _implied_eps(row: dict[str, Any], balance_row: dict[str, Any]) -> float | None:
    income = _net_income(row)
    shares = _num(balance_row.get(BALANCE_SHARES_LABEL))
    if income is None or income == 0 or shares is None or shares <= 0:
        return None
    return income / shares


def _unit_class(value: float | None, implied: float | None) -> str | None:
    """``major`` (currency units per share), ``minor`` (pence-like ×100) or None."""
    if value is None or value == 0 or implied is None:
        return None
    ratio = value / implied
    if MAJOR_UNIT_RATIO[0] <= ratio <= MAJOR_UNIT_RATIO[1]:
        return "major"
    if MINOR_UNIT_RATIO[0] <= ratio <= MINOR_UNIT_RATIO[1]:
        return "minor"
    return None


def _vendor_unit_class(rows: dict[str, Any], balance: dict[str, Any]) -> str | None:
    """Majority unit class of the vendor EPS rows on this file."""
    counts = {"major": 0, "minor": 0}
    for year, row in rows.items():
        if not isinstance(row, dict):
            continue
        balance_row = balance.get(year) if isinstance(balance.get(year), dict) else {}
        implied = _implied_eps(row, balance_row)
        for label in EPS_LABELS:
            cls = _unit_class(_num(row.get(label)), implied)
            if cls:
                counts[cls] += 1
    if counts["minor"] > counts["major"]:
        return "minor"
    if counts["major"]:
        return "major"
    return None


def _reporting_currency(financials: dict[str, Any]) -> str | None:
    for key in REPORTING_CURRENCY_KEYS:
        value = str(financials.get(key) or "").strip().upper()
        if len(value) == 3 and value.isalpha():
            return value
    return None


def _derived_basic_eps(
    xbrl_row: dict[str, Any], balance_row: dict[str, Any]
) -> tuple[float, float, str, str] | None:
    picked = _xbrl_profit(xbrl_row)
    if picked is None:
        return None
    profit, profit_field = picked
    shares = _num(xbrl_row.get("basic_shares"))
    basis = DERIVED_FROM_XBRL_SHARES
    if shares is None or shares <= 0:
        shares = _num(balance_row.get(BALANCE_SHARES_LABEL))
        basis = DERIVED_FROM_BALANCE_SHEET
    if shares is None or shares <= 0:
        return None
    return profit / shares, shares, basis, profit_field


def xbrl_fill_values(
    xbrl_row: dict[str, Any], balance_row: dict[str, Any]
) -> dict[str, dict[str, Any]]:
    """Label → fill (value, basis, concept/derivation) for one fiscal year."""
    out: dict[str, dict[str, Any]] = {}
    concepts = xbrl_row.get("concepts") or {}
    for label, fld in LABEL_FIELDS.items():
        value = _num(xbrl_row.get(fld))
        if value is None:
            continue
        out[label] = {"value": value, "basis": BASIS_TAGGED, "concept": concepts.get(fld)}
    if BASIC_EPS not in out and DILUTED_EPS not in out:
        derived = _derived_basic_eps(xbrl_row, balance_row)
        if derived is not None:
            value, shares, basis, profit_field = derived
            out[BASIC_EPS] = {
                "value": round(value, 6),
                "basis": BASIS_DERIVED,
                "derived_basis": basis,
                "concept": concepts.get(profit_field),
                "profit": xbrl_row.get(profit_field),
                "shares": shares,
            }
    return out


def _results_text_fills(rows: dict[str, Any], text_annual: dict[str, Any]) -> list[dict[str, Any]]:
    """Fill ``Basic EPS`` in ``rows`` (in place) where no EPS row is usable yet."""
    entries: list[dict[str, Any]] = []
    for year, found in text_annual.items():
        row = rows.get(str(year))
        if not isinstance(row, dict) or not isinstance(found, dict):
            continue
        value = _num(found.get("value"))
        if value is None or any(_usable(row.get(label)) for label in EPS_LABELS):
            continue
        row[BASIC_EPS] = value
        entries.append(
            {
                "year": str(year),
                "label": BASIC_EPS,
                "value": value,
                "basis": BASIS_RESULTS_TEXT,
                "body": found.get("body"),
                "quote": found.get("quote"),
                "prior_vendor_eps": found.get("prior_vendor_eps"),
                "estimate": found.get("estimate"),
            }
        )
    return entries


def apply_xbrl_eps_fills(
    financials: Any,
    source: dict[str, Any] | None,
    *,
    labels: tuple[str, ...] = FILL_LABELS,
) -> dict[str, Any]:
    """Return ``financials`` with rows the vendor left missing filled from XBRL.

    Only fiscal years already on ``income_statement`` are touched, and only rows
    that are absent, null or NaN after vendor carry-forward. Earlier XBRL fills on
    ``financials`` are replaced. Each fill is listed under ``filled_from_xbrl``;
    years skipped by the net-income or currency cross-check under
    ``xbrl_fill_skipped``. Inputs are not mutated.
    """
    base = strip_xbrl_fills(financials)
    rows = _statement(base)
    annual = (source or {}).get("annual") if isinstance(source, dict) else None
    annual = annual if isinstance(annual, dict) else {}
    text_annual = (source or {}).get(RESULTS_TEXT_KEY) if isinstance(source, dict) else None
    text_annual = text_annual if isinstance(text_annual, dict) else {}
    if not rows or not (annual or text_annual):
        return base
    balance = _statement(base, BALANCE_SHEET)
    reporting = _reporting_currency(base)
    copied = {year: dict(row) if isinstance(row, dict) else row for year, row in rows.items()}
    # Some filers tag pence under a GBP unit, and Yahoo follows the filing for some
    # names (Vistry 22.0 for 22p). Fills match the file's own vendor scale.
    target_units = _vendor_unit_class(copied, balance) or "major"
    entries: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for year, row in copied.items():
        if not isinstance(row, dict):
            continue
        xbrl_row = annual.get(str(year))
        if not isinstance(xbrl_row, dict):
            continue
        missing = [label for label in labels if not _usable(row.get(label))]
        if not missing:
            continue
        currency = str(xbrl_row.get("currency") or "").upper() or None
        if reporting and currency and reporting != currency:
            skipped.append({"year": str(year), "reason": "currency_mismatch", "xbrl": currency})
            continue
        if _net_income_mismatch(row, xbrl_row):
            skipped.append(
                {
                    "year": str(year),
                    "reason": "net_income_mismatch",
                    "xbrl_profit": (_xbrl_profit(xbrl_row) or (None,))[0],
                    "vendor_net_income": _net_income(row),
                }
            )
            continue
        balance_row = balance.get(str(year)) if isinstance(balance.get(str(year)), dict) else {}
        fills = xbrl_fill_values(xbrl_row, balance_row)
        implied = _implied_eps(row, balance_row)
        for label in missing:
            fill = fills.get(label)
            if fill is None:
                continue
            value = fill["value"]
            factor = 1.0
            if label in EPS_LABELS:
                found = _unit_class(value, implied)
                if found and found != target_units:
                    factor = 100.0 if target_units == "minor" else 0.01
                    value = round(value * factor, 6)
            row[label] = value
            entry = {
                "year": str(year),
                "label": label,
                "value": value,
                "basis": fill["basis"],
                "concept": fill.get("concept"),
                "currency": currency,
                "source_url": xbrl_row.get("json_url"),
                "fxo_id": xbrl_row.get("fxo_id"),
                "filing_period_end": xbrl_row.get("filing_period_end"),
            }
            for extra in ("derived_basis", "profit", "shares"):
                if extra in fill:
                    entry[extra] = fill[extra]
            if factor != 1.0:
                entry["xbrl_value"] = fill["value"]
                entry["scaled_to_vendor_units"] = factor
            entries.append(entry)
    if BASIC_EPS in labels:
        entries.extend(_results_text_fills(copied, text_annual))
    order = {label: i for i, label in enumerate(FILL_LABELS)}
    if entries:
        entries.sort(key=lambda e: (-_year_sort(e["year"]), order.get(e["label"], 99)))
        base[STATEMENT] = copied
        base[FILL_KEY] = entries
    if skipped:
        base[SKIP_KEY] = sorted(skipped, key=lambda e: -_year_sort(e["year"]))
    return base


def years_missing_eps(financials: Any, *, recent: int = NEEDED_RECENT_YEARS) -> list[str]:
    """Newest ``recent`` fiscal years (newest first) with no vendor or carried EPS.

    XBRL fills do not count, so a derived value is upgraded once a tagged one is
    available. Years with no figures at all are ignored.
    """
    rows = _statement(strip_xbrl_fills(financials))
    years = sorted(
        (
            str(year)
            for year, row in rows.items()
            if isinstance(row, dict) and any(_usable(v) for v in row.values())
        ),
        key=lambda y: -_year_sort(y),
    )[: max(0, int(recent))]
    return [y for y in years if not any(_usable(rows[y].get(label)) for label in EPS_LABELS)]


def reapply_from_source(sources_dir: Path) -> dict[str, Any]:
    """Re-apply the cached extract to ``financials_annual.json`` (no network)."""
    from value_investor.quarterly_history_backfill import load_financials_dict

    sources_dir = Path(sources_dir)
    path = sources_dir / FINANCIALS_FILENAME
    current = load_financials_dict(path)
    if not current:
        return {"changed": False, "filled": 0, "note": "no_financials"}
    updated = apply_xbrl_eps_fills(current, load_xbrl_eps_source(sources_dir))
    changed = updated != current
    if changed:
        write_json(path, updated, compact=True, compress=False)
    return {"changed": changed, "filled": len(updated.get(FILL_KEY) or [])}


# --------------------------------------------------------------------------- network


class _Throttle:
    def __init__(self, sleep_s: float) -> None:
        self.sleep_s = max(0.0, float(sleep_s))
        self._last = 0.0

    def wait(self) -> None:
        if self.sleep_s <= 0:
            return
        gap = time.monotonic() - self._last
        if gap < self.sleep_s:
            time.sleep(self.sleep_s - gap)
        self._last = time.monotonic()


class _KeepAliveGet:
    """GET over one reused HTTPS connection to filings.xbrl.org.

    The server's TLS handshake often takes 10-15 s while responses are fast, so a
    new connection per request (urllib) dominates the run. Other hosts (GLEIF) go
    through the shared ``filings._http_get``.
    """

    def __init__(self, host: str = "filings.xbrl.org") -> None:
        self.host = host
        self.conn: http.client.HTTPSConnection | None = None

    def close(self) -> None:
        if self.conn is not None:
            self.conn.close()
        self.conn = None

    def __call__(
        self, url: str, *, headers: dict[str, str] | None = None, timeout: int = 30
    ) -> bytes:
        from value_investor.research.filings import USER_AGENT, _http_get

        parts = urllib.parse.urlsplit(url)
        if parts.hostname != self.host or parts.scheme != "https":
            return _http_get(url, headers=headers, timeout=timeout)
        path = parts.path + (f"?{parts.query}" if parts.query else "")
        request_headers = {"User-Agent": USER_AGENT, "Accept-Encoding": "gzip", **(headers or {})}
        for attempt in (0, 1):
            if self.conn is None:
                self.conn = http.client.HTTPSConnection(self.host, timeout=timeout)
            else:
                try:
                    if self.conn.sock is not None:
                        self.conn.sock.settimeout(timeout)
                except OSError:
                    self.close()
                    self.conn = http.client.HTTPSConnection(self.host, timeout=timeout)
            try:
                self.conn.request("GET", path, headers=request_headers)
                response = self.conn.getresponse()
                data = response.read()
            except TimeoutError:
                self.close()
                raise
            except OSError:
                # Stale keep-alive socket (including errno 9 after a prior timeout).
                self.close()
                if attempt:
                    raise
                continue
            except (http.client.HTTPException, ConnectionError):
                # A kept-alive socket the server already closed: reconnect once.
                self.close()
                if attempt:
                    raise
                continue
            if (response.getheader("Connection") or "").lower() == "close":
                self.close()
            if response.status >= 400:
                raise urllib.error.HTTPError(
                    url, response.status, response.reason, response.headers, None
                )
            if (response.getheader("Content-Encoding") or "").lower() == "gzip" or data[
                :2
            ] == b"\x1f\x8b":
                data = gzip.decompress(data)
            return data
        raise ConnectionError(url)


@dataclass
class XbrlClient:
    """filings.xbrl.org access with one throttle and fail-soft JSON reads."""

    http_get: HttpGet | None = None
    # AMF open data and ESEF package downloads (None: esef_ixbrl defaults).
    amf_http_get: HttpGet | None = None
    sleep_s: float = REQUEST_SLEEP_S
    requests: int = 0
    errors: list[str] = field(default_factory=list)
    _throttle: _Throttle | None = None

    def _getter(self) -> HttpGet:
        if self.http_get is None:
            self.http_get = _KeepAliveGet()
        return self.http_get

    def get_json(self, url: str, *, timeout: int) -> Any:
        if self._throttle is None:
            self._throttle = _Throttle(self.sleep_s)
        for attempt in range(JSON_GET_RETRIES + 1):
            self._throttle.wait()
            self.requests += 1
            try:
                raw = self._getter()(
                    url, headers={"Accept": "application/json"}, timeout=timeout
                )
                return json.loads(raw.decode("utf-8"))
            except urllib.error.HTTPError as exc:
                if exc.code == 404:
                    return None
                if exc.code in _RETRYABLE_HTTP_CODES and attempt < JSON_GET_RETRIES:
                    if exc.code == 429:
                        retry_after = 5.0
                        if exc.headers is not None:
                            try:
                                retry_after = float(exc.headers.get("Retry-After") or 5)
                            except (TypeError, ValueError):
                                pass
                        time.sleep(min(30.0, max(self.sleep_s, retry_after)))
                    else:
                        time.sleep(self.sleep_s * (attempt + 1))
                    continue
                self.errors.append(f"HTTP {exc.code} {url}")
                return None
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                if attempt < JSON_GET_RETRIES:
                    getter = self.http_get
                    if getter is None:
                        getter = self._getter()
                    if isinstance(getter, _KeepAliveGet):
                        getter.close()
                    time.sleep(self.sleep_s * (attempt + 1))
                    continue
                self.errors.append(f"{type(exc).__name__} {url}: {exc}")
                return None
            except ValueError as exc:
                self.errors.append(f"{type(exc).__name__} {url}: {exc}")
                return None
        return None

    def search_entities(self, name: str) -> list[dict[str, str]]:
        filt = json.dumps([{"name": "name", "op": "ilike", "val": f"%{name}%"}])
        url = f"{API_BASE}/entities?{urllib.parse.urlencode({'filter': filt, 'page[size]': '10'})}"
        payload = self.get_json(url, timeout=LIST_TIMEOUT_S)
        data = payload.get("data") if isinstance(payload, dict) else None
        out: list[dict[str, str]] = []
        for row in data or []:
            attrs = row.get("attributes") if isinstance(row, dict) else None
            if isinstance(attrs, dict) and attrs.get("identifier"):
                out.append({"lei": str(attrs["identifier"]), "name": str(attrs.get("name") or "")})
        return out

    def entity_name(self, lei: str) -> str | None:
        payload = self.get_json(
            f"{API_BASE}/entities/{urllib.parse.quote(lei)}", timeout=LIST_TIMEOUT_S
        )
        data = payload.get("data") if isinstance(payload, dict) else None
        attrs = data.get("attributes") if isinstance(data, dict) else None
        return str(attrs.get("name") or "") if isinstance(attrs, dict) else None

    def list_filings(self, lei: str) -> list[dict[str, Any]] | None:
        query = urllib.parse.urlencode(
            {"page[size]": str(FILINGS_PAGE_SIZE), "sort": "-period_end"}
        )
        payload = self.get_json(
            f"{API_BASE}/entities/{urllib.parse.quote(lei)}/filings?{query}",
            timeout=LIST_TIMEOUT_S,
        )
        if not isinstance(payload, dict):
            return None
        rows = [_filing_row(item) for item in payload.get("data") or []]
        return one_filing_per_period(row for row in rows if row)

    def filing_json(self, json_url: str) -> dict[str, Any] | None:
        payload = self.get_json(json_url, timeout=JSON_TIMEOUT_S)
        return payload if isinstance(payload, dict) else None


def _name_variants(company_name: str) -> list[str]:
    raw = " ".join(str(company_name or "").split())
    if not raw:
        return []
    variants = [raw]
    simplified = re.sub(
        r"\b(plc|ltd|limited|group|holdings|s\.?a\.?|n\.?v\.?|ag|se|spa|s\.p\.a\.)\b\.?",
        "",
        raw,
        flags=re.I,
    )
    simplified = " ".join(simplified.replace(",", " ").split()).strip(" .-&")
    if simplified and simplified.lower() != raw.lower():
        variants.append(simplified)
    return variants


def _score_entity(company_name: str, entity_name: str) -> int:
    q, n = company_name.strip().lower(), entity_name.strip().lower()
    if not names_match(company_name, entity_name):
        return -1
    score = 0
    if q == n:
        score += 20
    qt, nt = _name_tokens(company_name), _name_tokens(entity_name)
    score += 4 * len(qt & nt) - 2 * len(nt - qt)
    return score


def resolve_xbrl_lei(
    ticker: str,
    company_name: str,
    client: XbrlClient,
    *,
    identifier_path: Path | None = None,
    gleif_search: bool = True,
) -> dict[str, str] | None:
    """``{lei, entity_name, lei_source}`` or None.

    Order: shared issuer-identifier cache, filings.xbrl.org name search (scored),
    GLEIF. A cached or GLEIF LEI must name an entity whose name matches.
    """
    from value_investor.research.issuer_identifiers import cached_lei, search_lei_gleif

    cached = cached_lei(ticker, path=identifier_path)
    if cached:
        name = client.entity_name(cached)
        if name and names_match(company_name, name):
            return {"lei": cached, "entity_name": name, "lei_source": "issuer_identifiers"}
    best: tuple[int, dict[str, str]] | None = None
    for variant in _name_variants(company_name):
        for row in client.search_entities(variant):
            score = _score_entity(company_name, row["name"])
            if score < 0:
                continue
            if best is None or score > best[0]:
                best = (score, row)
        if best is not None:
            break
    if best is not None:
        return {"lei": best[1]["lei"], "entity_name": best[1]["name"], "lei_source": "xbrl_search"}
    if not gleif_search:
        return None
    from value_investor.research.filings import _esef_country_hint

    hint = "GB" if ticker.upper().endswith(".L") else _esef_country_hint(ticker)
    found = search_lei_gleif(
        company_name=company_name,
        ticker=ticker,
        country_hint=hint,
        name_variants=_name_variants(company_name),
        http_get=client._getter(),
    )
    if not found:
        return None
    name = client.entity_name(found["lei"])
    if not name:
        return None
    return {"lei": found["lei"], "entity_name": name, "lei_source": "gleif"}


# --------------------------------------------------------------------------- refresh


def _filing_covers(filing: dict[str, Any], years: set[str]) -> bool:
    """A filing reports its own year and the prior year as a comparative."""
    own = _year_sort(filing.get("period_end"))
    return bool({str(own), str(own - 1)} & years)


def _amf_package_filings(
    *,
    ticker: str,
    lei: str | None,
    still: set[str],
    known: list[dict[str, Any]],
    client: XbrlClient,
    now: datetime,
    budget: int,
) -> tuple[list[dict[str, Any]], int]:
    """French issuers: ESEF packages on the AMF feed for years filings.xbrl.org lacks.

    Each package is downloaded once; its extract is kept in ``filings`` like a
    filings.xbrl.org filing (``source=amf_esef_package``).
    """
    from value_investor.research.amf_direct import _cached_identity, amf_eligible

    if budget <= 0 or not still or not amf_eligible(ticker):
        return [], 0
    extracted = {str(f.get("fxo_id")) for f in known if f.get("extract_version") == EXTRACT_VERSION}
    newest_needed = max(_year_sort(y) for y in still)
    since = date(newest_needed - 1, 1, 1)
    packages = esef_ixbrl.list_amf_esef_packages(
        ticker, identity=_cached_identity(ticker), since=since, http_get=client.amf_http_get
    )
    concepts = {c for group in FIELD_CONCEPTS.values() for c in group}
    added: list[dict[str, Any]] = []
    downloads = 0
    for package in packages:
        fxo_id = f"amf:{package['uin']}"
        if fxo_id in extracted:
            continue
        if lei and package.get("lei") and package["lei"] != lei:
            continue
        if downloads >= budget or not still:
            break
        result = esef_ixbrl.fetch_package_facts(
            package["url"], concepts, http_get=client.amf_http_get
        )
        downloads += 1
        if result is None:
            client.errors.append(f"AMF ESEF package unreadable {package['url']}")
            continue
        payload = result["payload"]
        if lei:
            payload = {
                "facts": {
                    k: v
                    for k, v in payload["facts"].items()
                    if v["dimensions"].get("entity") in {"", lei}
                }
            }
        years = extract_annual_facts(payload)
        period_end = result.get("period_end") or str(package["published_at"])[:10]
        added.append(
            {
                "fxo_id": fxo_id,
                "source": esef_ixbrl.SOURCE,
                "period_end": period_end,
                "date_added": package["published_at"],
                "country": "FR",
                "json_url": package["url"],
                "report": result.get("report"),
                "years": years,
                "extracted_at": now.isoformat(),
                "annual_facts": bool(years),
                "extract_version": EXTRACT_VERSION,
            }
        )
        still -= set(years)
    return added, downloads


def refresh_xbrl_annual_eps(
    *,
    ticker: str,
    sources_dir: Path,
    company_name: str,
    client: XbrlClient | None = None,
    now: datetime | None = None,
    max_downloads: int = DEFAULT_MAX_DOWNLOADS_PER_TICKER,
    force: bool = False,
    identifier_path: Path | None = None,
) -> dict[str, Any]:
    """Fetch what is needed for ``ticker`` and fill ``financials_annual.json``.

    No network when every fiscal year already has vendor EPS and the cache is
    fresh, or while an unresolved LEI is inside its recheck window.
    """
    from value_investor.quarterly_history_backfill import load_financials_dict

    ticker = ticker.strip().upper()
    sources_dir = Path(sources_dir)
    now = now or datetime.now(UTC)
    client = client or XbrlClient()
    meta: dict[str, Any] = {"ticker": ticker, "network": False}
    financials = load_financials_dict(sources_dir / FINANCIALS_FILENAME)
    if not _statement(financials):
        meta["note"] = "no_financials"
        return meta
    needed = set(years_missing_eps(financials))
    source = load_xbrl_eps_source(sources_dir) or {}
    checked = _parse_dt(source.get("checked_at"))
    age_days = (now - checked).total_seconds() / 86400.0 if checked else None
    filings: list[dict[str, Any]] = [
        f for f in source.get("filings") or [] if isinstance(f, dict) and f.get("period_end")
    ]
    covered = {y for y in (source.get("annual") or {}) if y in needed}
    uncovered = needed - covered

    if not force:
        skip_note: str | None = None
        if not needed:
            skip_note = "vendor_complete"
        elif source.get("status") == "lei_unresolved":
            if age_days is not None and age_days < UNRESOLVED_RECHECK_DAYS:
                skip_note = "lei_unresolved_cached"
        else:
            recheck = MISSING_YEAR_RECHECK_DAYS if uncovered else FILINGS_RECHECK_DAYS
            if age_days is not None and age_days < recheck:
                skip_note = "cache_fresh"
        if skip_note is not None:
            meta["note"] = skip_note
            meta.update(reapply_from_source(sources_dir))
            return meta

    meta["network"] = True
    out: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "source": SOURCE_NAME,
        "ticker": ticker,
        "company_name": company_name,
        "lei": source.get("lei"),
        "entity_name": source.get("entity_name"),
        "lei_source": source.get("lei_source"),
        "checked_at": now.isoformat(),
        "note": (
            "Annual EPS / weighted shares / owners' profit from ESEF-UKSEF xBRL-JSON "
            "(filings.xbrl.org; French issuers also the AMF ESEF package when "
            "filings.xbrl.org lacks the year), plain facts only, currency units per share. Applied to "
            "financials_annual.json only where the vendor row is missing (filled_from_xbrl)."
        ),
    }
    if not out["lei"]:
        resolved = resolve_xbrl_lei(ticker, company_name, client, identifier_path=identifier_path)
        if resolved is None:
            out.update(status="lei_unresolved", filings=[], annual={})
            _write_source(sources_dir, out)
            meta["note"] = "lei_unresolved"
            meta.update(reapply_from_source(sources_dir))
            return meta
        out.update(resolved)

    listed = client.list_filings(str(out["lei"]))
    if listed is None:
        # Keep the previous extract; retry next run.
        out.update(status="fetch_failed", filings=filings, annual=source.get("annual") or {})
        out["checked_at"] = source.get("checked_at")
        _write_source(sources_dir, out)
        meta["note"] = "filings_list_failed"
        meta.update(reapply_from_source(sources_dir))
        return meta

    known = {f.get("fxo_id"): f for f in filings if f.get("fxo_id")}
    merged_filings: list[dict[str, Any]] = []
    for row in listed[:MAX_FILINGS_KEPT]:
        merged = dict(row)
        prior = known.get(row["fxo_id"]) or {}
        for key in ("years", "extracted_at", "annual_facts", "extract_version"):
            if key in prior:
                merged[key] = prior[key]
        merged_filings.append(merged)

    downloads = 0
    still = set(needed) if force else set(uncovered)
    for filing in merged_filings:
        if downloads >= max(0, int(max_downloads)) or not still:
            break
        current = filing.get("extract_version") == EXTRACT_VERSION and "years" in filing
        if current or not _filing_covers(filing, still):
            continue
        payload = client.filing_json(filing["json_url"])
        downloads += 1
        if payload is None:
            continue
        years = extract_annual_facts(payload)
        filing["years"] = years
        filing["extracted_at"] = now.isoformat()
        filing["annual_facts"] = bool(years)
        filing["extract_version"] = EXTRACT_VERSION
        still -= set(years)
    # filings.xbrl.org wins a period once it indexes it; AMF extracts fill the rest.
    listed_periods = {f["period_end"] for f in merged_filings}
    amf_kept = [
        f
        for f in filings
        if f.get("source") == AMF_PACKAGE_SOURCE and f["period_end"] not in listed_periods
    ]
    for filing in merged_filings:
        if filing.get("years"):
            still -= set(filing["years"])
    for filing in amf_kept:
        still -= set(filing.get("years") or {})
    amf_new, amf_downloads = _amf_package_filings(
        ticker=ticker,
        lei=str(out.get("lei") or "") or None,
        still=still,
        known=[f for f in filings if f.get("source") == AMF_PACKAGE_SOURCE],
        client=client,
        now=now,
        budget=max(0, int(max_downloads)) - downloads,
    )
    downloads += amf_downloads
    merged_filings = merged_filings + amf_kept + amf_new
    annual = merge_annual_view(merged_filings)
    out.update(
        status="ok" if merged_filings else "no_filings",
        filings=merged_filings,
        annual=annual,
    )
    _write_source(sources_dir, out)
    meta.update(
        note=out["status"],
        lei=out["lei"],
        downloads=downloads,
        needed_years=sorted(needed, key=lambda y: -_year_sort(y)),
        xbrl_years=list(annual),
    )
    meta.update(reapply_from_source(sources_dir))
    return meta


# --------------------------------------------------------------------------- targets


@dataclass(frozen=True)
class EpsTarget:
    ticker: str
    market_id: str
    tier: str
    name: str
    sources_dir: Path


def _read(path: Path) -> Any:
    try:
        return read_json(path) if Path(path).exists() else None
    except (OSError, ValueError, TypeError):
        return None


def _snapshot_name(sources_dir: Path) -> str:
    snap = _read(Path(sources_dir) / "screening_snapshot.json")
    return str(snap.get("name") or "") if isinstance(snap, dict) else ""


def p1_targets(
    *,
    data_dir: Path = DEFAULT_DATA_DIR,
    library_root: Path | None = None,
    scope: str = "all",
    esef_only: bool = True,
) -> list[EpsTarget]:
    """Holdings, then FTSE buy tier, then ESEF-market library buy tier (P1 order).

    Reads the committed decision-input inventories and strategy-book store; no
    network. ``scope`` is ``ftse`` (FTSE research names), ``library`` (ESEF
    library markets) or ``all``. ``esef_only=False`` keeps library names in every
    market. Names without ``financials_annual.json`` are dropped.
    """
    from value_investor.research.market_store import committed_research_dir

    data_dir = Path(data_dir)
    library_root = Path(library_root) if library_root is not None else data_dir / "library"
    picked: dict[str, EpsTarget] = {}

    def _add(ticker: str, market_id: str, tier: str, name: str) -> None:
        ticker = str(ticker or "").strip().upper()
        if not ticker:
            return
        is_ftse = market_id == FTSE_MARKET
        if scope == "ftse" and not is_ftse:
            return
        if scope == "library" and is_ftse:
            return
        if not is_ftse and (not market_id or (esef_only and market_id not in ESEF_MARKETS)):
            return
        prior = picked.get(ticker)
        if prior is not None and TIER_ORDER[prior.tier] <= TIER_ORDER[tier]:
            return
        if is_ftse:
            research = data_dir / "research"
        else:
            research = committed_research_dir(market_id, library_root=library_root)
        sources = research / ticker / "sources"
        if not (sources / FINANCIALS_FILENAME).exists():
            return
        picked[ticker] = EpsTarget(
            ticker=ticker,
            market_id=market_id,
            tier=tier,
            name=name or (prior.name if prior else "") or _snapshot_name(sources),
            sources_dir=sources,
        )

    inventory = _read(data_dir / "decision_input_inventory.json") or {}
    rows = [r for r in inventory.get("rows") or [] if isinstance(r, dict)]
    names = {str(r.get("ticker") or "").upper(): str(r.get("name") or "") for r in rows}
    for ticker in [
        *(inventory.get("holdings") or []),
        *(inventory.get("strategy_book_holdings") or []),
    ]:
        _add(ticker, FTSE_MARKET, TIER_HOLDING, names.get(str(ticker).upper(), ""))
    book = _read(data_dir / "strategy_book_observe.json") or {}
    for ep in book.get("episodes") or []:
        if not isinstance(ep, dict) or ep.get("column") != "primary":
            continue
        if (
            str(ep.get("status") or "") != "open"
            or ep.get("exit_session")
            or not ep.get("fill_session")
        ):
            continue
        market = str(ep.get("market") or "")
        _add(str(ep.get("ticker") or ""), market, TIER_HOLDING, "")
    for row in rows:
        if row.get("in_buy_tier"):
            _add(
                str(row.get("ticker") or ""), FTSE_MARKET, TIER_FTSE_BUY, str(row.get("name") or "")
            )
    library = _read(data_dir / "library_decision_input_inventory.json") or {}
    for row in library.get("rows") or []:
        if not isinstance(row, dict) or str(row.get("signal") or "") not in BUY_TIER_SIGNALS:
            continue
        _add(
            str(row.get("ticker") or ""),
            str(row.get("market_id") or ""),
            TIER_LIBRARY_BUY,
            str(row.get("name") or ""),
        )
    return sorted(picked.values(), key=lambda t: (TIER_ORDER[t.tier], t.market_id, t.ticker))


# --------------------------------------------------------------------------- run


@dataclass
class XbrlEpsRunResult:
    scope: str
    targets: int = 0
    attempted: list[str] = field(default_factory=list)
    network: list[str] = field(default_factory=list)
    filled: dict[str, int] = field(default_factory=dict)
    notes: dict[str, str] = field(default_factory=dict)
    deferred: list[str] = field(default_factory=list)
    requests: int = 0
    errors: list[str] = field(default_factory=list)
    runtime_cutoff: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "scope": self.scope,
            "targets": self.targets,
            "attempted": len(self.attempted),
            "network": len(self.network),
            "names_filled": len([t for t, n in self.filled.items() if n]),
            "rows_filled": sum(self.filled.values()),
            "filled": self.filled,
            "notes": self.notes,
            "deferred": self.deferred,
            "requests": self.requests,
            "errors": self.errors[:20],
            "runtime_cutoff": self.runtime_cutoff,
        }


def _refresh_results_text(sources_dir: Path) -> dict[str, Any] | None:
    """Re-read results text for years vendor and XBRL leave without EPS; re-apply."""
    from value_investor.quarterly_history_backfill import load_financials_dict
    from value_investor.research.results_text_eps import SOURCE_FILENAME as TEXT_FILENAME
    from value_investor.research.results_text_eps import refresh_results_text_eps

    sources_dir = Path(sources_dir)
    financials = load_financials_dict(sources_dir / FINANCIALS_FILENAME)
    rows = _statement(financials)
    xbrl_years = {
        str(e.get("year"))
        for e in financials.get(FILL_KEY) or []
        if isinstance(e, dict)
        and e.get("label") in EPS_LABELS
        and e.get("basis") != BASIS_RESULTS_TEXT
    }
    years = [y for y in years_missing_eps(financials) if y not in xbrl_years and y in rows]
    if not years and not (sources_dir / TEXT_FILENAME).exists():
        return None
    refresh_results_text_eps(sources_dir, years)
    return reapply_from_source(sources_dir)


def run_xbrl_annual_eps(
    *,
    scope: str = "all",
    data_dir: Path = DEFAULT_DATA_DIR,
    library_root: Path | None = None,
    max_tickers: int = DEFAULT_MAX_TICKERS,
    max_runtime_seconds: float = DEFAULT_MAX_RUNTIME_SECONDS,
    client: XbrlClient | None = None,
    tickers: Iterable[str] | None = None,
    force: bool = False,
    now: datetime | None = None,
) -> XbrlEpsRunResult:
    """Bounded P1-ordered pass. One name never stops the batch."""
    client = client or XbrlClient()
    targets = p1_targets(data_dir=data_dir, library_root=library_root, scope=scope)
    if tickers:
        wanted = {t.strip().upper() for t in tickers if t.strip()}
        targets = [t for t in targets if t.ticker in wanted]
    result = XbrlEpsRunResult(scope=scope, targets=len(targets))
    started = time.monotonic()
    budget = max(0, int(max_tickers))
    for target in targets:
        if len(result.network) >= budget or (
            max_runtime_seconds and time.monotonic() - started > max_runtime_seconds
        ):
            result.runtime_cutoff = True
            result.deferred.append(target.ticker)
            continue
        result.attempted.append(target.ticker)
        try:
            meta = refresh_xbrl_annual_eps(
                ticker=target.ticker,
                sources_dir=target.sources_dir,
                company_name=target.name,
                client=client,
                force=force,
                now=now,
            )
        except Exception as exc:  # noqa: BLE001 — one name must not stop the batch
            result.notes[target.ticker] = f"error: {exc}"
            result.errors.append(f"{target.ticker}: {exc}")
            continue
        if meta.get("network"):
            result.network.append(target.ticker)
        try:
            text_meta = _refresh_results_text(target.sources_dir)
        except Exception as exc:  # noqa: BLE001 — one name must not stop the batch
            result.errors.append(f"{target.ticker}: results_text: {exc}")
        else:
            if text_meta is not None:
                meta.update(text_meta)
        result.filled[target.ticker] = int(meta.get("filled") or 0)
        result.notes[target.ticker] = str(meta.get("note") or "")
    result.requests = client.requests
    result.errors.extend(client.errors[:20])
    return result


def write_run_summary(
    result: XbrlEpsRunResult,
    *,
    path: Path = DEFAULT_SUMMARY_PATH,
    coverage: dict[str, Any] | None = None,
) -> Path:
    payload = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now(UTC).isoformat(),
        "observe_only": True,
        "doc": "docs/ops/xbrl-annual-eps.md",
        "last_run": result.to_dict(),
        "coverage": coverage,
    }
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    return write_json(Path(path), payload)


# --------------------------------------------------------------------------- coverage / ops


_SUBSTANTIVE_ANNUAL_LABELS = (
    "Total Revenue",
    "Operating Revenue",
    "Net Income Common Stockholders",
    "Net Income",
)


def _substantive_annual_row(row: Any) -> bool:
    """Ignore stub rows (e.g. one normalised field from a partial vendor pull)."""
    if not isinstance(row, dict):
        return False
    return any(_usable(row.get(label)) for label in _SUBSTANTIVE_ANNUAL_LABELS)


def _latest_year(rows: dict[str, Any]) -> str | None:
    years = [str(y) for y, row in rows.items() if _substantive_annual_row(row)]
    return max(years, key=_year_sort) if years else None


def latest_year_eps_source(financials: Any) -> dict[str, Any]:
    """EPS source on the latest fiscal year: vendor, carried_forward, xbrl_* or missing."""
    rows = _statement(financials)
    year = _latest_year(rows)
    out: dict[str, Any] = {"latest_year": year, "source": "missing"}
    if year is None:
        out["source"] = "no_statement"
        return out
    row = rows.get(year) or {}
    xbrl = {
        (str(e.get("year")), str(e.get("label"))): e
        for e in (financials.get(FILL_KEY) or [])
        if isinstance(e, dict)
    }
    carried = {
        (str(e.get("year")), str(e.get("label")))
        for e in (financials.get(CARRIED_FORWARD_KEY) or [])
        if isinstance(e, dict)
    }
    for label in EPS_LABELS:
        if not _usable(row.get(label)):
            continue
        key = (year, label)
        if key in xbrl:
            basis = str(xbrl[key].get("basis") or BASIS_TAGGED)
            out["source"] = {
                BASIS_DERIVED: "xbrl_derived",
                BASIS_RESULTS_TEXT: "results_text",
            }.get(basis, "xbrl_tagged")
        elif key in carried:
            out["source"] = "carried_forward"
        else:
            out["source"] = "vendor"
        out["label"] = label
        return out
    return out


def _expected_fiscal_period_end(latest_year: str, newest_filing_period_end: str) -> str | None:
    """Infer period end for ``latest_year`` from the newest indexed ESEF filing."""
    label = str(latest_year or "").strip()
    anchor = str(newest_filing_period_end or "").strip()[:10]
    if len(label) < 4 or len(anchor) < 10:
        return None
    return f"{label[:4]}-{anchor[5:10]}"


def missing_latest_eps_detail(
    *,
    latest_year: str | None,
    xbrl_source: dict[str, Any] | None,
    results_text: dict[str, Any] | None,
) -> str | None:
    """Short, human reason when latest-year EPS is still missing (ops triage)."""
    year = str(latest_year or "").strip()
    if not year:
        return "no substantive latest fiscal year on income statement"
    parts: list[str] = []
    skipped = (results_text or {}).get("skipped") if isinstance(results_text, dict) else None
    skip_row = skipped.get(year) if isinstance(skipped, dict) else None
    if isinstance(skip_row, dict):
        reason = str(skip_row.get("reason") or "")
        if reason == "no_validated_reading":
            parts.append("reported basic EPS not validated in stored filing text")
        elif reason:
            parts.append(f"results text: {reason}")
    source = xbrl_source if isinstance(xbrl_source, dict) else {}
    status = str(source.get("status") or "")
    if status == "lei_unresolved":
        parts.append("XBRL LEI unresolved")
    newest = None
    for filing in source.get("filings") or []:
        if not isinstance(filing, dict):
            continue
        period_end = str(filing.get("period_end") or "")[:10]
        if period_end and (newest is None or period_end > newest):
            newest = period_end
    if newest and _year_sort(year) > _year_sort(newest[:4]):
        expected = _expected_fiscal_period_end(year, newest)
        if expected:
            parts.append(f"ESEF for {expected} not indexed on filings.xbrl.org yet")
    if not parts:
        parts.append("reported basic EPS not on file")
    return "; ".join(parts)


def summarize_eps_coverage(targets: Iterable[EpsTarget]) -> dict[str, Any]:
    from value_investor.quarterly_history_backfill import load_financials_dict
    from value_investor.research.results_text_eps import load_results_text_eps

    rows: list[dict[str, Any]] = []
    xbrl_rows = carried_rows = 0
    xbrl_names: set[str] = set()
    carried_names: set[str] = set()
    for target in targets:
        financials = load_financials_dict(target.sources_dir / FINANCIALS_FILENAME)
        fills = [e for e in financials.get(FILL_KEY) or [] if isinstance(e, dict)]
        carried = [e for e in financials.get(CARRIED_FORWARD_KEY) or [] if isinstance(e, dict)]
        xbrl_rows += len(fills)
        carried_rows += len(carried)
        if fills:
            xbrl_names.add(target.ticker)
        if carried:
            carried_names.add(target.ticker)
        latest = latest_year_eps_source(financials)
        source = load_xbrl_eps_source(target.sources_dir) or {}
        text_eps = load_results_text_eps(target.sources_dir)
        newest_filing = next(
            (
                f.get("period_end")
                for f in source.get("filings") or []
                if isinstance(f, dict) and f.get("period_end")
            ),
            None,
        )
        row = {
            "ticker": target.ticker,
            "market_id": target.market_id,
            "tier": target.tier,
            "latest_year": latest.get("latest_year"),
            "eps_source": latest.get("source"),
            "xbrl_status": source.get("status"),
            "xbrl_newest_filing": newest_filing,
            "xbrl_rows": len(fills),
            "carried_rows": len(carried),
        }
        if latest.get("source") == "missing":
            row["missing_detail"] = missing_latest_eps_detail(
                latest_year=latest.get("latest_year"),
                xbrl_source=source,
                results_text=text_eps,
            )
        rows.append(row)
    by_source: dict[str, int] = {}
    for row in rows:
        by_source[row["eps_source"]] = by_source.get(row["eps_source"], 0) + 1
    missing = [r for r in rows if r["eps_source"] == "missing"]
    missing.sort(key=lambda r: (TIER_ORDER.get(r["tier"], 9), r["market_id"], r["ticker"]))
    return {
        "names": len(rows),
        "by_source": dict(sorted(by_source.items())),
        "xbrl_rows": xbrl_rows,
        "xbrl_names": len(xbrl_names),
        "carried_rows": carried_rows,
        "carried_names": len(carried_names),
        "missing": missing,
        "rows": rows,
    }


def ops_findings_from_eps_coverage(summary: dict[str, Any]) -> list[dict[str, Any]]:
    by_source = summary.get("by_source") or {}
    findings = [
        {
            "severity": "info",
            "category": "research",
            "title": OPS_COVERAGE_TITLE,
            "summary": (
                f"{summary.get('names', 0)} FTSE + ESEF-market holdings / buy-tier names. "
                f"Latest fiscal year EPS from vendor {by_source.get('vendor', 0)}, vendor "
                f"carry-forward {by_source.get('carried_forward', 0)}, XBRL tagged "
                f"{by_source.get('xbrl_tagged', 0)}, XBRL derived "
                f"{by_source.get('xbrl_derived', 0)}, results text "
                f"{by_source.get('results_text', 0)}, missing {by_source.get('missing', 0)}. "
                f"Rows filled from XBRL: {summary.get('xbrl_rows', 0)} on "
                f"{summary.get('xbrl_names', 0)} names; carried forward: "
                f"{summary.get('carried_rows', 0)} on {summary.get('carried_names', 0)} names. "
                "Observe-only; see docs/ops/xbrl-annual-eps.md."
            ),
            "auto_fixable": False,
        }
    ]
    missing = summary.get("missing") or []
    if missing:

        def _missing_line(r: dict[str, Any]) -> str:
            line = (
                f"{r['ticker']} FY{r.get('latest_year')} ({r['tier']}"
                + (f", xbrl {r['xbrl_status']}" if r.get("xbrl_status") else "")
                + (f" newest {r['xbrl_newest_filing']}" if r.get("xbrl_newest_filing") else "")
                + ")"
            )
            detail = r.get("missing_detail")
            if detail:
                line += f" — {detail}"
            return line

        listed = ", ".join(_missing_line(r) for r in missing[:OPS_MISSING_LIST_LIMIT])
        more = len(missing) - OPS_MISSING_LIST_LIMIT
        findings.append(
            {
                "severity": "warn",
                "category": "research",
                "title": OPS_MISSING_TITLE,
                "summary": (
                    f"{len(missing)} holding / buy-tier name(s) have no EPS on their latest "
                    f"fiscal year from vendor, carry-forward, XBRL or results text: {listed}"
                    + (f" and {more} more" if more > 0 else "")
                    + ". Operating-decline gate and fair value read EPS as missing (fail "
                    "closed). The scheduled XBRL pass (ingest loop / library maintenance) "
                    "retries daily; no rememo or ingest from this finding. See "
                    "docs/ops/xbrl-annual-eps.md."
                ),
                "auto_fixable": False,
            }
        )
    return findings


# --------------------------------------------------------------------------- library hook


def backfill_library_xbrl_eps(
    *,
    library_root: Path = DEFAULT_LIBRARY_ROOT,
    data_dir: Path = DEFAULT_DATA_DIR,
    max_tickers: int = 40,
    max_runtime_seconds: float = 600,
) -> dict[str, Any]:
    """Library-maintenance hook: ESEF-market holdings then buy tier."""
    return run_xbrl_annual_eps(
        scope="library",
        data_dir=data_dir,
        library_root=library_root,
        max_tickers=max_tickers,
        max_runtime_seconds=max_runtime_seconds,
    ).to_dict()


# --------------------------------------------------------------------------- CLI


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ftse-xbrl-eps",
        description="Fill missing annual EPS rows from ESEF/UKSEF XBRL (filings.xbrl.org).",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run", help="Fetch and fill for P1 names (network)")
    run.add_argument("--scope", choices=("ftse", "library", "all"), default="ftse")
    run.add_argument("--max-tickers", type=int, default=DEFAULT_MAX_TICKERS)
    run.add_argument("--max-runtime-seconds", type=float, default=DEFAULT_MAX_RUNTIME_SECONDS)
    run.add_argument("--ticker", action="append", default=[], help="Limit to ticker(s)")
    run.add_argument("--force", action="store_true", help="Ignore cache windows")
    run.add_argument("--summary-path", type=Path, default=None)
    run.add_argument("--json", action="store_true")
    cov = sub.add_parser("coverage", help="Latest-year EPS source per P1 name (no network)")
    cov.add_argument("--scope", choices=("ftse", "library", "all"), default="all")
    cov.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    if args.cmd == "run":
        result = run_xbrl_annual_eps(
            scope=args.scope,
            max_tickers=args.max_tickers,
            max_runtime_seconds=args.max_runtime_seconds,
            tickers=args.ticker or None,
            force=args.force,
        )
        coverage = summarize_eps_coverage(p1_targets(scope=args.scope))
        coverage_brief = {k: v for k, v in coverage.items() if k != "rows"}
        if args.summary_path is not None:
            write_run_summary(result, path=args.summary_path, coverage=coverage_brief)
        out = {**result.to_dict(), "coverage": coverage_brief}
        print(json.dumps(out, indent=2, default=str) if args.json else _brief(out))
        return 0
    coverage = summarize_eps_coverage(p1_targets(scope=args.scope))
    print(json.dumps(coverage, indent=2, default=str) if args.json else _brief(coverage))
    return 0


def _brief(payload: dict[str, Any]) -> str:
    cov = payload.get("coverage") or payload
    return (
        f"names={cov.get('names')} by_source={cov.get('by_source')} "
        f"xbrl_rows={cov.get('xbrl_rows')} missing={len(cov.get('missing') or [])}"
    )


if __name__ == "__main__":
    sys.exit(main())
