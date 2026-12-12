"""Annual basic EPS read from results-announcement text already in ``filings/bodies``.

Fallback after the vendor, vendor carry-forward and filings.xbrl.org. It covers
names with no ESEF/UKSEF filing (AIM, e.g. Pan African Resources) and names whose
newest filing is not indexed yet. No network: it reads the filing bodies the
research ingest already stored.

A figure is kept only when the same sentence or table row also gives the prior
year, and both checks pass:

* the prior-year figure matches the vendor's own prior-year ``Basic EPS`` (within
  ``PRIOR_TOLERANCE``) after scaling pence/cents. That fixes the unit (the file's
  vendor scale) and rejects a sentence about another year or another measure;
* the current figure is within ``ESTIMATE_TOLERANCE`` of the vendor's current-year
  ``Net Income Common Stockholders`` over the year's share count (balance-sheet
  ordinary shares, else the prior year's weighted average). That rejects a
  half-year figure and gross misreads.

Labels with adjusted / headline / underlying / diluted / core / normalised are
not basic EPS and are not read. When readings for a year disagree, none is kept.

Output: ``sources/results_text_eps.json`` (``annual`` by fiscal year, each with
value, quote and body path). ``xbrl_annual_eps.load_xbrl_eps_source`` merges it as
``results_text`` and ``apply_xbrl_eps_fills`` fills ``Basic EPS`` from it with
basis ``results_text_validated`` only where vendor and XBRL left the row missing,
so every financials rewrite strips and re-applies it with the XBRL fills.

Runbook: docs/ops/xbrl-annual-eps.md.
"""

from __future__ import annotations

import json
import math
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from value_investor.storage import write_json

SOURCE_FILENAME = "results_text_eps.json"
FINANCIALS_FILENAME = "financials_annual.json"
SCHEMA_VERSION = 1
BASIS = "results_text_validated"
PRIOR_TOLERANCE = 0.015
PRIOR_ABS_TOLERANCE = 0.0005
ESTIMATE_TOLERANCE = 0.20
AGREE_TOLERANCE = 0.01
MAX_BODY_CHARS = 2_000_000

_EXCLUDED_LABEL = re.compile(
    r"\b(adjusted|headline|underlying|diluted|core|normali[sz]ed|pro[ -]?forma|"
    r"comparable|recurring|cash)\b",
    re.I,
)
_UNIT = r"(cents|cent|c|pence|p|euro\s*cents|€|eur|usd|us\$|\$|£|gbp)?"
_VALUE = (
    r"(?:US\s*\$?|USD\s*|€|EUR\s*|£|GBP\s*|\$)?\s*(-?\d{1,4}(?:[.,]\d{1,4})?)(?![\d%.,])\s*"
    + _UNIT
    + r"(?![a-z])"
)
_LABEL = r"(?:basic\s+)?earnings\s+per\s+(?:ordinary\s+)?share"
# "EPS up 145.8% to US 17.60 cents per share (FY25: US 7.16 cents per share)"
_SENTENCE = re.compile(
    _LABEL
    + r"(?:\s*\((?:basic\s+)?eps\))?[^\n(]{0,80}?"
    + _VALUE
    + r"[^()\n]{0,40}\(\s*(?:restated\s+)?(?:FY\s?\d{2,4}|20\d\d|prior\s+year|PY)[^\d()\n]{0,20}"
    + _VALUE
    + r"[^()\n]{0,25}\)",
    re.I,
)
# "Basic earnings per share (pence) 17.1 13.6"
_ROW = re.compile(
    _LABEL
    + r"(?:\s*\((?:in\s+)?(pence|cents|p|c|euro\s*cents|€|eur|euros?|usd|\$|£|gbp)\))?[ \t:–-]{0,6}"
    + _VALUE
    + r"[ \t]+"
    + _VALUE
    + r"(?=[ \t]|$)",
    re.I | re.M,
)
# Prosus annual report: "(US cents)" header then "Basic earnings per ordinary share N 529 514".
_US_CENTS = re.compile(r"\(US cents\)", re.I)
_PROSUS_EPS = re.compile(
    r"basic\s+earnings\s+per\s+ordinary\s+share\s+\w+\s+(\d+)\s+(\d+)",
    re.I | re.M,
)
# Pernod Ricard FY press release: recurring profit in prose, headline EPS without a prior-year pair.
_PRESS_EPS_EUR = re.compile(
    r"Earnings Per Share in decline of [-\d.]+% to €([\d.]+)\.",
    re.I,
)
_RECURRING_GROUP_PROFIT = re.compile(
    r"Group share of Net Profit from Recurring Operations was €([\d,]+)m",
    re.I,
)


def _num(value: Any) -> float | None:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(out) or math.isinf(out) else out


def _minor(unit: str | None) -> bool:
    text = re.sub(r"\s+", " ", str(unit or "").strip().lower())
    return text in {"cents", "cent", "c", "pence", "p", "euro cents"}


def _major_value(raw: str, unit: str | None) -> float:
    value = float(raw.replace(",", "."))
    return round(value / 100.0 if _minor(unit) else value, 6)


def _excluded(text: str, start: int) -> bool:
    return bool(_EXCLUDED_LABEL.search(text[max(0, start - 30) : start]))


def readings(text: str) -> list[dict[str, Any]]:
    """Every (current, prior) basic-EPS pair in ``text``, in major units."""
    out: list[dict[str, Any]] = []
    for pattern, kind in ((_SENTENCE, "sentence"), (_ROW, "table_row")):
        for match in pattern.finditer(text):
            if _excluded(text, match.start()) or _EXCLUDED_LABEL.search(match.group(0)):
                continue
            groups = match.groups()
            label_unit = groups[0] if kind == "table_row" else None
            cur_raw, cur_unit, prior_raw, prior_unit = groups[-4:]
            out.append(
                {
                    "kind": kind,
                    "current": _major_value(cur_raw, cur_unit or prior_unit or label_unit),
                    "prior": _major_value(prior_raw, prior_unit or cur_unit or label_unit),
                    "quote": " ".join(match.group(0).split())[:240],
                }
            )
    for match in _PROSUS_EPS.finditer(text):
        if _excluded(text, match.start()) or _EXCLUDED_LABEL.search(match.group(0)):
            continue
        window = text[max(0, match.start() - 160) : match.start()]
        if not _US_CENTS.search(window):
            continue
        cur_raw, prior_raw = match.groups()
        out.append(
            {
                "kind": "prosus_us_cents_table",
                "current": _major_value(cur_raw, "cents"),
                "prior": _major_value(prior_raw, "cents"),
                "quote": " ".join(match.group(0).split())[:240],
            }
        )
    recurring = _RECURRING_GROUP_PROFIT.search(text)
    press = _PRESS_EPS_EUR.search(text)
    if recurring and press:
        value = float(press.group(1).replace(",", "."))
        profit_m = float(recurring.group(1).replace(",", ""))
        out.append(
            {
                "kind": "press_recurring_eur",
                "current": round(value, 6),
                "prior": None,
                "quote": " ".join(press.group(0).split())[:240],
                "recurring_profit": profit_m * 1_000_000.0,
            }
        )
    return out


def _year_shares(income: dict[str, Any], balance: dict[str, Any], year: str) -> float | None:
    shares = _num((balance.get(year) or {}).get("Ordinary Shares Number"))
    if shares and shares > 0:
        return shares
    prior = _num((income.get(str(int(year) - 1)) or {}).get("Basic Average Shares"))
    return prior if prior and prior > 0 else None


def validate(
    reading: dict[str, Any], *, prior_eps: float, estimate: float
) -> tuple[float, float] | None:
    """``(value in the vendor's units, scale)`` when both checks pass, else None."""
    if reading.get("kind") == "press_recurring_eur":
        value = reading["current"]
        if estimate and abs(value - estimate) <= ESTIMATE_TOLERANCE * abs(estimate):
            return round(value, 6), 1.0
        return None
    if reading.get("prior") is None:
        return None
    for scale in (1.0, 100.0):
        prior = reading["prior"] * scale
        if abs(prior - prior_eps) > max(
            PRIOR_TOLERANCE * abs(prior_eps), PRIOR_ABS_TOLERANCE * scale
        ):
            continue
        value = reading["current"] * scale
        if estimate and abs(value - estimate * scale) <= ESTIMATE_TOLERANCE * abs(estimate * scale):
            return round(value, 6), scale
    return None


def extract_year(
    sources_dir: Path, income: dict[str, Any], balance: dict[str, Any], year: str
) -> dict[str, Any]:
    """The validated reading for ``year``, or a ``reason`` it was not kept."""
    prior_eps = _num((income.get(str(int(year) - 1)) or {}).get("Basic EPS"))
    row = income.get(year) or {}
    net_income = _num(row.get("Net Income Common Stockholders")) or _num(row.get("Net Income"))
    shares = _year_shares(income, balance, year)
    if prior_eps is None or prior_eps == 0:
        return {"reason": "no_prior_year_vendor_eps"}
    if net_income is None or not shares:
        return {"reason": "no_net_income_estimate"}
    estimate = net_income / shares
    kept: list[dict[str, Any]] = []
    bodies = Path(sources_dir) / "filings" / "bodies"
    for path in sorted(bodies.glob("*.txt")) if bodies.is_dir() else []:
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")[:MAX_BODY_CHARS]
        except OSError:
            continue
        for reading in readings(text):
            if reading.get("kind") == "press_recurring_eur":
                shares = _year_shares(income, balance, year)
                recurring = reading.get("recurring_profit")
                if not shares or not recurring:
                    continue
                checked = validate(
                    reading,
                    prior_eps=prior_eps,
                    estimate=recurring / shares,
                )
            else:
                checked = validate(reading, prior_eps=prior_eps, estimate=estimate)
            if checked is None:
                continue
            kept.append(
                {
                    "value": checked[0],
                    "vendor_scale": checked[1],
                    "kind": reading["kind"],
                    "quote": reading["quote"],
                    "body": path.name,
                }
            )
    if not kept:
        return {"reason": "no_validated_reading", "estimate": round(estimate, 6)}
    first = kept[0]["value"]
    if any(abs(k["value"] - first) > AGREE_TOLERANCE * abs(first) for k in kept):
        return {
            "reason": "readings_disagree",
            "values": sorted({k["value"] for k in kept}),
        }
    return {
        **kept[0],
        "prior_vendor_eps": prior_eps,
        "estimate": round(estimate, 6),
        "readings": len(kept),
    }


def refresh_results_text_eps(
    sources_dir: Path, years: list[str], *, now: datetime | None = None
) -> dict[str, Any]:
    """Rewrite ``results_text_eps.json`` for ``years`` (EPS-missing fiscal years)."""
    from value_investor.quarterly_history_backfill import load_financials_dict
    from value_investor.research.xbrl_annual_eps import strip_xbrl_fills

    sources_dir = Path(sources_dir)
    financials = strip_xbrl_fills(load_financials_dict(sources_dir / FINANCIALS_FILENAME))
    income = financials.get("income_statement") or {}
    balance = financials.get("balance_sheet") or {}
    annual: dict[str, Any] = {}
    skipped: dict[str, Any] = {}
    for year in years:
        if not isinstance(income.get(year), dict):
            continue
        found = extract_year(sources_dir, income, balance, year)
        if "value" in found:
            annual[year] = found
        else:
            skipped[year] = found
    path = sources_dir / SOURCE_FILENAME
    result = {"filled_years": sorted(annual), "skipped": skipped}
    if not annual and not skipped:
        if path.exists():
            path.unlink()
        return result
    previous = load_results_text_eps(sources_dir) or {}
    if previous.get("annual") == annual and previous.get("skipped") == skipped:
        return result
    payload = {
        "schema_version": SCHEMA_VERSION,
        "basis": BASIS,
        "checked_at": (now or datetime.now(UTC)).isoformat(),
        "note": (
            "Basic EPS read from results text in filings/bodies; kept only when the "
            "quoted prior year matches vendor Basic EPS and the value is within 20% "
            "of vendor net income over shares. Applied only where vendor and XBRL "
            "left Basic EPS missing."
        ),
        "annual": annual,
        "skipped": skipped,
    }
    write_json(path, payload, compact=False, compress=False)
    return result


def load_results_text_eps(sources_dir: Path) -> dict[str, Any] | None:
    path = Path(sources_dir) / SOURCE_FILENAME
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None
