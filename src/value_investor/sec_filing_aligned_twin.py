"""L546 observe twin: feed SEC companyfacts into US ``filing_aligned`` via reconcile_fcf.

Learning question: if SEC-filed OCF − PP&E capex replaced Yahoo annual cash-flow as
the US ``filing_aligned`` input to ``reconcile_fcf``, how often would policy FCF /
basis / mismatch flags change on buy-tier memos?

Observe-only (``influences_live=false``). Never edits live scoring, overlays,
paper books, or memos. Daily ops-monitor refreshes
``docs/data/sec_filing_aligned_twin.json``. Live Yahoo path stays the default
until a separate cold-start / epoch promotion.

Docs: ``docs/ops/sec-companyfacts.md``.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from value_investor.research.market_store import committed_research_dir
from value_investor.research.sec_companyfacts import (
    US_SEC_MARKETS,
    load_companyfacts_source,
)
from value_investor.scoring.fcf import (
    _CAPEX_LABELS,
    _OPERATING_CASHFLOW_LABELS,
    _annual_label_value,
    _filing_aligned_fcf_from_year_rows,
    compute_filing_aligned_fcf,
    reconcile_fcf,
)
from value_investor.sec_companyfacts_coverage import (
    BUY_TIER_SIGNALS,
    DIVERGENCE_THRESHOLD,
    divergence_ratio,
)
from value_investor.storage import read_json, resolve_json_path

DEFAULT_LIBRARY_ROOT = Path("docs/data/library")
DEFAULT_STORE_PATH = Path("docs/data/sec_filing_aligned_twin.json")
SCHEMA_VERSION = 1
MAX_LISTED_ROWS = 25
# Surface buy-tier policy flips; 1–2 stay info, ≥3 warn (same cadence as L544).
POLICY_DELTA_WARN_MIN_BUY_TIER = 3

LEARNING_QUESTION = (
    "If SEC companyfacts OCF − PP&E replaced Yahoo annual cash-flow as US "
    "filing_aligned in reconcile_fcf, how often would policy FCF / basis / "
    "mismatch flags change on buy-tier memos?"
)
EPOCH_ID = "sec-filing-aligned-twin-v0"

# Why SEC and Yahoo FCF differ on a changed row (first match wins).
GAP_IMMATERIAL = "immaterial"
GAP_YAHOO_ROWS_MISSING = "yahoo_rows_missing"
GAP_CURRENCY_OR_SCALE = "currency_or_scale"
GAP_CAPEX_DEFINITION = "capex_definition"
GAP_OCF_DEFINITION = "ocf_definition"
GAP_CLASSES = (
    GAP_IMMATERIAL,
    GAP_YAHOO_ROWS_MISSING,
    GAP_CURRENCY_OR_SCALE,
    GAP_CAPEX_DEFINITION,
    GAP_OCF_DEFINITION,
)
IMMATERIAL_GAP = 0.02
SAME_OCF_GAP = 0.02
# SEC/Yahoo OCF outside this band is a unit join (20-F USD convenience
# translation vs Yahoo local currency), not a definition difference.
SAME_UNIT_OCF_RATIO = (0.5, 2.0)
TWIN_FINDING_TITLE = "SEC filing_aligned twin would change reconcile_fcf policy on US buy-tier"
STORE_FAILED_TITLE = "SEC filing_aligned twin observe failed"

# N292 sealed fill-only arm: SEC enters filing_aligned only where Yahoo has no
# OCF or capex row for SEC's latest fiscal year. Editing FILL_ONLY_RULES breaks
# the sealed fingerprint test; a rule change is a new epoch id, not an edit.
FILL_ONLY_EPOCH_ID = "sec-fill-only-twin-v0"
FILL_ONLY_SEALED_AT = "2026-12-12"
FILL_ONLY_LEARNING_QUESTION = (
    "If SEC companyfacts OCF − capex filled US filing_aligned only where Yahoo "
    "annual cash-flow lacks the OCF or capex row for SEC's latest fiscal year, "
    "how many buy-tier memos would change policy FCF / basis, and do the fills "
    "agree with the next Yahoo vendor refresh?"
)
FILL_YEAR_ABSENT = "year_absent"
FILL_ROWS_MISSING = "rows_missing"
SKIP_YAHOO_ROWS_PRESENT = "yahoo_rows_present"
SKIP_NO_UNIT_ANCHOR = "no_unit_anchor"
SKIP_UNIT_ANCHOR_MISMATCH = "unit_anchor_mismatch"
FILL_ONLY_RULES: dict[str, Any] = {
    "fill_when": [
        f"{FILL_YEAR_ABSENT}: Yahoo cash_flow has no row for SEC latest fiscal_year_label",
        f"{FILL_ROWS_MISSING}: Yahoo row lacks Operating Cash Flow or Capital Expenditure",
    ],
    "fill_value": "SEC latest free_cashflow (OCF − capex, extract version 2)",
    "fiscal_year": "SEC latest fiscal_year_label",
    "unit_anchor": (
        "newest SEC annual period with a Yahoo Operating Cash Flow for the same "
        "label; SEC/Yahoo OCF ratio must sit in SAME_UNIT_OCF_RATIO, else no fill"
    ),
    "same_unit_ocf_ratio": list(SAME_UNIT_OCF_RATIO),
    "otherwise": "Yahoo filing_aligned unchanged",
    "influences_live": False,
}
FILL_ONLY_FINDING_TITLE = (
    "SEC fill-only twin would fill missing Yahoo cash-flow rows on US buy-tier"
)
# A fill is checked against Yahoo once the vendor publishes that year's rows.
FILL_AGREE_GAP = 0.10


def fill_only_rules_sha256() -> str:
    import hashlib

    blob = json.dumps(FILL_ONLY_RULES, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _memo_signal(ticker_dir: Path) -> str:
    try:
        payload = json.loads((ticker_dir / "research.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    return str(payload.get("signal") or "") if isinstance(payload, dict) else ""


def _load_financials(sources_dir: Path) -> dict[str, Any] | None:
    resolved = resolve_json_path(sources_dir / "financials_annual.json")
    if resolved is None:
        return None
    try:
        payload = read_json(resolved)
    except (OSError, ValueError, TypeError):
        return None
    return payload if isinstance(payload, dict) else None


def _yahoo_screen_ttm_stand_in(financials: dict[str, Any], year_label: str | None) -> float | None:
    """Library memos rarely keep live TTM; use Yahoo annual Free Cash Flow when present."""
    cash_flow = financials.get("cash_flow") or {}
    if not isinstance(cash_flow, dict) or not cash_flow:
        return None
    label = str(year_label) if year_label else None
    if not label:
        years = sorted((str(y) for y in cash_flow.keys()), reverse=True)
        label = years[0] if years else None
    if not label:
        return None
    rows = cash_flow.get(label)
    if not isinstance(rows, dict):
        return None
    for key in ("Free Cash Flow", "free_cashflow", "FCF"):
        value = rows.get(key)
        if value is None:
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        return number
    return None


def _bundle_summary(bundle: dict[str, Any]) -> dict[str, Any]:
    return {
        "filing_aligned": bundle.get("filing_aligned"),
        "filing_aligned_source": bundle.get("filing_aligned_source"),
        "canonical": bundle.get("canonical"),
        "policy_fcf": bundle.get("policy_fcf"),
        "policy_basis": bundle.get("policy_basis"),
        "source": bundle.get("source"),
        "fiscal_year": bundle.get("fiscal_year"),
        "currency": bundle.get("currency"),
        "filing_screen_mismatch": bool(bundle.get("filing_screen_mismatch")),
        "fcf_divergence_flagged": bool(bundle.get("fcf_divergence_flagged")),
        "divergence_flagged": bool(bundle.get("divergence_flagged")),
        "auto_policy_resolved": bool(bundle.get("auto_policy_resolved")),
    }


def _policy_changed(yahoo: dict[str, Any], sec: dict[str, Any]) -> bool:
    for key in ("policy_basis", "source"):
        if yahoo.get(key) != sec.get(key):
            return True
    for key in ("canonical", "policy_fcf", "filing_aligned"):
        left = yahoo.get(key)
        right = sec.get(key)
        if left is None and right is None:
            continue
        if left is None or right is None:
            return True
        if abs(float(left) - float(right)) > 1.0:  # ignore sub-dollar noise
            return True
    for key in ("filing_screen_mismatch", "fcf_divergence_flagged", "divergence_flagged"):
        if bool(yahoo.get(key)) != bool(sec.get(key)):
            return True
    return False


def sec_filing_aligned_from_source(source: dict[str, Any]) -> tuple[float | None, str | None, str]:
    """Return (sec_fcf, fiscal_year_label, currency) from companyfacts payload."""
    latest = source.get("latest") or {}
    if not isinstance(latest, dict):
        return None, None, "USD"
    sec_fcf = latest.get("free_cashflow")
    year_label = str(latest.get("fiscal_year_label") or "") or None
    currency = str(latest.get("currency") or "USD")
    if sec_fcf is None:
        return None, year_label, currency
    return float(sec_fcf), year_label, currency


def _rel_gap(left: float | None, right: float | None) -> float | None:
    if left is None or right is None:
        return None
    scale = max(abs(left), abs(right))
    return 0.0 if scale == 0 else abs(left - right) / scale


def _fact_value(latest: dict[str, Any], key: str) -> float | None:
    fact = latest.get(key)
    if not isinstance(fact, dict):
        return None
    try:
        return float(fact["value"])
    except (KeyError, TypeError, ValueError):
        return None


def gap_decomposition(
    companyfacts: dict[str, Any],
    year_rows: dict[str, Any] | None,
    *,
    sec_fcf: float,
    yahoo_fcf: float,
) -> dict[str, Any]:
    """SEC vs Yahoo OCF and capex for the compared year, plus a ``gap_class``."""
    latest = companyfacts.get("latest") if isinstance(companyfacts.get("latest"), dict) else {}
    rows = year_rows if isinstance(year_rows, dict) else {}
    sec_ocf = _fact_value(latest, "operating_cashflow")
    sec_capex = _fact_value(latest, "capital_expenditure")
    yahoo_ocf = _annual_label_value(rows, _OPERATING_CASHFLOW_LABELS)
    yahoo_capex = _annual_label_value(rows, _CAPEX_LABELS)
    capex_fact = latest.get("capital_expenditure")
    out: dict[str, Any] = {
        "sec_ocf": sec_ocf,
        "yahoo_ocf": yahoo_ocf,
        "sec_capex": abs(sec_capex) if sec_capex is not None else None,
        "yahoo_capex": abs(yahoo_capex) if yahoo_capex is not None else None,
        "sec_capex_concept": capex_fact.get("concept") if isinstance(capex_fact, dict) else None,
        "sec_unit": latest.get("currency"),
    }
    fcf_gap = _rel_gap(sec_fcf, yahoo_fcf)
    if fcf_gap is not None and fcf_gap <= IMMATERIAL_GAP:
        out["gap_class"] = GAP_IMMATERIAL
    elif yahoo_ocf is None or yahoo_capex is None:
        out["gap_class"] = GAP_YAHOO_ROWS_MISSING
    elif (
        sec_ocf
        and yahoo_ocf
        and not SAME_UNIT_OCF_RATIO[0] <= sec_ocf / yahoo_ocf <= SAME_UNIT_OCF_RATIO[1]
    ):
        out["gap_class"] = GAP_CURRENCY_OR_SCALE
    elif (_rel_gap(sec_ocf, yahoo_ocf) or 0.0) <= SAME_OCF_GAP:
        out["gap_class"] = GAP_CAPEX_DEFINITION
    else:
        out["gap_class"] = GAP_OCF_DEFINITION
    return out


def _yahoo_year_rows(financials: dict[str, Any], label: str | None) -> dict[str, Any] | None:
    cash_flow = financials.get("cash_flow") or {}
    rows = cash_flow.get(label) if isinstance(cash_flow, dict) and label else None
    return rows if isinstance(rows, dict) else None


def fill_only_decision(
    companyfacts: dict[str, Any],
    financials: dict[str, Any],
    year_label: str | None,
) -> dict[str, Any]:
    """Whether the sealed fill-only arm feeds SEC for this name, and why."""
    rows = _yahoo_year_rows(financials, year_label)
    if rows is None:
        reason = FILL_YEAR_ABSENT
    elif (
        _annual_label_value(rows, _OPERATING_CASHFLOW_LABELS) is None
        or _annual_label_value(rows, _CAPEX_LABELS) is None
    ):
        reason = FILL_ROWS_MISSING
    else:
        return {"filled": False, "reason": SKIP_YAHOO_ROWS_PRESENT}
    periods = companyfacts.get("annual")
    if not isinstance(periods, list) or not periods:
        latest = companyfacts.get("latest")
        periods = [latest] if isinstance(latest, dict) else []
    for period in sorted(
        (p for p in periods if isinstance(p, dict)),
        key=lambda p: str(p.get("period_end") or ""),
        reverse=True,
    ):
        sec_ocf = _fact_value(period, "operating_cashflow")
        anchor_rows = _yahoo_year_rows(financials, str(period.get("fiscal_year_label") or ""))
        yahoo_ocf = (
            _annual_label_value(anchor_rows, _OPERATING_CASHFLOW_LABELS) if anchor_rows else None
        )
        if not sec_ocf or not yahoo_ocf:
            continue
        ratio = sec_ocf / yahoo_ocf
        anchor = {
            "anchor_year": str(period.get("fiscal_year_label")),
            "anchor_ocf_ratio": round(ratio, 4),
        }
        if not SAME_UNIT_OCF_RATIO[0] <= ratio <= SAME_UNIT_OCF_RATIO[1]:
            return {"filled": False, "reason": SKIP_UNIT_ANCHOR_MISMATCH, "gap": reason, **anchor}
        return {"filled": True, "reason": reason, **anchor}
    return {"filled": False, "reason": SKIP_NO_UNIT_ANCHOR, "gap": reason}


def twin_row(ticker_dir: Path) -> dict[str, Any] | None:
    """Compare Yahoo vs SEC filing_aligned inside reconcile_fcf for one memo."""
    sources_dir = ticker_dir / "sources"
    if not sources_dir.is_dir():
        return None
    signal = _memo_signal(ticker_dir)
    companyfacts = load_companyfacts_source(sources_dir)
    if not companyfacts:
        return None
    sec_fcf, year_label, currency = sec_filing_aligned_from_source(companyfacts)
    if sec_fcf is None:
        return None
    financials = _load_financials(sources_dir)
    if not financials:
        return None
    yahoo_aligned = None
    rows: Any = None
    if year_label:
        rows = (financials.get("cash_flow") or {}).get(year_label)
        if isinstance(rows, dict):
            yahoo_aligned = _filing_aligned_fcf_from_year_rows(rows)
    if yahoo_aligned is None:
        yahoo_aligned, yahoo_year = compute_filing_aligned_fcf(financials)
        year_label = year_label or yahoo_year
    if yahoo_aligned is None:
        return None

    screen_ttm = _yahoo_screen_ttm_stand_in(financials, year_label)
    yahoo_bundle = reconcile_fcf(
        screen_ttm=screen_ttm,
        financials=financials,
        filing_currency=currency,
    )
    sec_bundle = reconcile_fcf(
        screen_ttm=screen_ttm,
        financials=financials,
        filing_currency=currency,
        filing_aligned_override=sec_fcf,
        filing_aligned_source="sec_companyfacts",
        fiscal_year_override=year_label,
    )
    ratio = divergence_ratio(float(sec_fcf), float(yahoo_aligned))
    yahoo_summary = _bundle_summary(yahoo_bundle)
    sec_summary = _bundle_summary(sec_bundle)
    changed = _policy_changed(yahoo_summary, sec_summary)
    fill = fill_only_decision(companyfacts, financials, year_label)
    fill["policy_changed"] = bool(fill["filled"] and changed)
    return {
        "ticker": ticker_dir.name,
        "signal": signal,
        "buy_tier": signal in BUY_TIER_SIGNALS,
        "fiscal_year_label": year_label,
        "currency": currency,
        "sec_fcf": sec_fcf,
        "yahoo_filing_aligned": yahoo_aligned,
        "divergence": round(ratio, 4) if ratio is not None else None,
        "raw_diverged": bool(ratio is not None and ratio > DIVERGENCE_THRESHOLD),
        "policy_changed": changed,
        "yahoo": yahoo_summary,
        "sec_twin": sec_summary,
        "gap": gap_decomposition(
            companyfacts, rows, sec_fcf=float(sec_fcf), yahoo_fcf=float(yahoo_aligned)
        ),
        "fill_only": fill,
        "influences_live": False,
    }


def gap_class_counts(rows: list[dict[str, Any]]) -> dict[str, int]:
    counts = {name: 0 for name in GAP_CLASSES}
    for row in rows:
        name = (row.get("gap") or {}).get("gap_class")
        if name in counts:
            counts[name] += 1
    return counts


def _ledger_key(market_id: str, ticker: str, fiscal_year: str) -> str:
    return f"{market_id}:{ticker}:{fiscal_year}"


def _resolve_fill(entry: dict[str, Any], financials: dict[str, Any] | None, now: str) -> None:
    """Score an open fill once Yahoo publishes OCF and capex for that year."""
    rows = _yahoo_year_rows(financials or {}, str(entry.get("fiscal_year") or ""))
    if rows is None or _annual_label_value(rows, _OPERATING_CASHFLOW_LABELS) is None:
        return
    if _annual_label_value(rows, _CAPEX_LABELS) is None:
        return
    yahoo_fcf = _filing_aligned_fcf_from_year_rows(rows)
    if yahoo_fcf is None:
        return
    gap = _rel_gap(float(entry["sec_fcf"]), float(yahoo_fcf))
    entry.update(
        {
            "status": "agreed" if gap is not None and gap <= FILL_AGREE_GAP else "disagreed",
            "resolved_at": now,
            "yahoo_fcf_on_resolve": yahoo_fcf,
            "resolve_gap": round(gap, 4) if gap is not None else None,
        }
    )


def build_fill_only_section(
    rows: list[dict[str, Any]],
    *,
    previous: dict[str, Any] | None,
    financials_by_name: dict[tuple[str, str], dict[str, Any] | None],
    now: str,
) -> dict[str, Any]:
    prior = (previous or {}).get("fill_only") if isinstance(previous, dict) else None
    ledger: dict[str, dict[str, Any]] = {}
    if isinstance(prior, dict) and prior.get("epoch_id") == FILL_ONLY_EPOCH_ID:
        ledger = {
            str(k): dict(v) for k, v in (prior.get("ledger") or {}).items() if isinstance(v, dict)
        }
    filled = [r for r in rows if (r.get("fill_only") or {}).get("filled")]
    for row in filled:
        key = _ledger_key(row["market_id"], row["ticker"], str(row["fiscal_year_label"]))
        entry = ledger.setdefault(
            key,
            {
                "market_id": row["market_id"],
                "ticker": row["ticker"],
                "fiscal_year": str(row["fiscal_year_label"]),
                "reason": row["fill_only"]["reason"],
                "sec_fcf": row["sec_fcf"],
                "first_filled_at": now,
                "status": "open",
            },
        )
        entry["last_seen_at"] = now
        if entry.get("status") == "open":
            entry["sec_fcf"] = row["sec_fcf"]
            entry["buy_tier"] = row["buy_tier"]
    for entry in ledger.values():
        if entry.get("status") == "open":
            _resolve_fill(
                entry,
                financials_by_name.get((str(entry.get("market_id")), str(entry.get("ticker")))),
                now,
            )

    reasons = (
        FILL_YEAR_ABSENT,
        FILL_ROWS_MISSING,
        SKIP_YAHOO_ROWS_PRESENT,
        SKIP_NO_UNIT_ANCHOR,
        SKIP_UNIT_ANCHOR_MISMATCH,
    )
    buy = [r for r in rows if r["buy_tier"]]
    decisions = {
        name: sum(1 for r in buy if (r.get("fill_only") or {}).get("reason") == name)
        for name in reasons
    }
    changed = [r for r in filled if r["fill_only"]["policy_changed"]]
    changed.sort(key=lambda r: (0 if r["buy_tier"] else 1, r["market_id"], r["ticker"]))
    statuses = [str(e.get("status")) for e in ledger.values()]
    return {
        "epoch_id": FILL_ONLY_EPOCH_ID,
        "deferred_id": "N292",
        "status": "sealed_observe_only",
        "sealed_at": FILL_ONLY_SEALED_AT,
        "rules": FILL_ONLY_RULES,
        "rules_sha256": fill_only_rules_sha256(),
        "learning_question": FILL_ONLY_LEARNING_QUESTION,
        "observe_only": True,
        "influences_live": False,
        "summary": {
            "filled": len(filled),
            "filled_buy_tier": sum(1 for r in filled if r["buy_tier"]),
            "policy_changed": len(changed),
            "policy_changed_buy_tier": sum(1 for r in changed if r["buy_tier"]),
            "decisions_buy_tier": decisions,
            "ledger_open": statuses.count("open"),
            "ledger_agreed": statuses.count("agreed"),
            "ledger_disagreed": statuses.count("disagreed"),
            "agree_gap": FILL_AGREE_GAP,
        },
        "policy_changed": [
            {
                "market_id": r["market_id"],
                "ticker": r["ticker"],
                "signal": r["signal"],
                "buy_tier": r["buy_tier"],
                "fiscal_year_label": r["fiscal_year_label"],
                "reason": r["fill_only"]["reason"],
                "sec_fcf": r["sec_fcf"],
                "yahoo_filing_aligned": r["yahoo_filing_aligned"],
                "yahoo": r["yahoo"],
                "fill_twin": r["sec_twin"],
            }
            for r in changed[:MAX_LISTED_ROWS]
        ],
        "ledger": dict(sorted(ledger.items())),
    }


def build_sec_filing_aligned_twin(
    library_root: Path = DEFAULT_LIBRARY_ROOT,
    *,
    markets: tuple[str, ...] = US_SEC_MARKETS,
    now: datetime | None = None,
    previous: dict[str, Any] | None = None,
) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    rows: list[dict[str, Any]] = []
    by_market: dict[str, Any] = {}
    prior_fill = (previous or {}).get("fill_only") if isinstance(previous, dict) else None
    open_names = {
        (str(e.get("market_id")), str(e.get("ticker")))
        for e in ((prior_fill or {}).get("ledger") or {}).values()
        if isinstance(e, dict) and e.get("status") == "open"
    }
    financials_by_name: dict[tuple[str, str], dict[str, Any] | None] = {}
    for market_id in markets:
        research_dir = committed_research_dir(market_id, library_root=Path(library_root))
        if not research_dir.is_dir():
            continue
        market_rows: list[dict[str, Any]] = []
        for ticker_dir in sorted(p for p in research_dir.iterdir() if p.is_dir()):
            if (market_id, ticker_dir.name) in open_names:
                financials_by_name[(market_id, ticker_dir.name)] = _load_financials(
                    ticker_dir / "sources"
                )
            row = twin_row(ticker_dir)
            if row is None:
                continue
            row = {**row, "market_id": market_id}
            market_rows.append(row)
            rows.append(row)
        by_market[market_id] = {
            "compared": len(market_rows),
            "policy_changed": sum(1 for r in market_rows if r["policy_changed"]),
            "policy_changed_buy_tier": sum(
                1 for r in market_rows if r["policy_changed"] and r["buy_tier"]
            ),
            "raw_diverged_buy_tier": sum(
                1 for r in market_rows if r["raw_diverged"] and r["buy_tier"]
            ),
        }

    changed = [r for r in rows if r["policy_changed"]]
    changed_buy = [r for r in changed if r["buy_tier"]]
    changed.sort(
        key=lambda r: (
            0 if r["buy_tier"] else 1,
            -(r.get("divergence") or 0.0),
            r["ticker"],
        )
    )
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": now.isoformat(),
        "epoch_id": EPOCH_ID,
        "learning_question": LEARNING_QUESTION,
        "observe_only": True,
        "influences_live": False,
        "method": {
            "yahoo_path": "reconcile_fcf with Yahoo annual cash-flow filing_aligned",
            "sec_twin_path": (
                "reconcile_fcf with filing_aligned_override=SEC companyfacts "
                "free_cashflow (OCF − PP&E)"
            ),
            "screen_ttm": "Yahoo annual Free Cash Flow stand-in when live TTM absent",
            "divergence_threshold": DIVERGENCE_THRESHOLD,
            "policy_delta_warn_min_buy_tier": POLICY_DELTA_WARN_MIN_BUY_TIER,
        },
        "summary": {
            "compared": len(rows),
            "policy_changed": len(changed),
            "policy_changed_buy_tier": len(changed_buy),
            "raw_diverged_buy_tier": sum(1 for r in rows if r["raw_diverged"] and r["buy_tier"]),
            "gap_classes_buy_tier": gap_class_counts(changed_buy),
        },
        "markets": by_market,
        "policy_changed": changed[:MAX_LISTED_ROWS],
        "fill_only": build_fill_only_section(
            rows,
            previous=previous,
            financials_by_name=financials_by_name,
            now=now.isoformat(),
        ),
        "limitations": (
            "SEC capex is PP&E-tagged only; Yahoo CapEx can include software/intangibles. "
            "ADR unit/currency joins can inflate raw divergence. Twin does not rewrite live "
            "scoring, overlays, paper books, or memos (influences_live=false)."
        ),
    }


def refresh_sec_filing_aligned_twin(
    library_root: Path = DEFAULT_LIBRARY_ROOT,
    *,
    store_path: Path = DEFAULT_STORE_PATH,
    persist: bool = True,
    now: datetime | None = None,
) -> dict[str, Any]:
    path = Path(store_path)
    previous: dict[str, Any] | None = None
    if path.is_file():
        # A corrupt store raises (observe-failed finding) rather than wiping the fill ledger.
        loaded = json.loads(path.read_text(encoding="utf-8"))
        previous = loaded if isinstance(loaded, dict) else None
    payload = build_sec_filing_aligned_twin(library_root, now=now, previous=previous)
    if persist:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return payload


def ops_findings_from_sec_filing_aligned_twin(payload: dict[str, Any]) -> list[dict[str, Any]]:
    summary = payload.get("summary") or {}
    buy_tier = [r for r in payload.get("policy_changed") or [] if r.get("buy_tier")]
    if not buy_tier:
        return []
    listed = "; ".join(
        f"{r['ticker']} ({r.get('market_id')}) "
        f"Yahoo {r.get('yahoo', {}).get('policy_basis')}/"
        f"{_short_fcf(r.get('yahoo', {}).get('policy_fcf'))} → "
        f"SEC {r.get('sec_twin', {}).get('policy_basis')}/"
        f"{_short_fcf(r.get('sec_twin', {}).get('policy_fcf'))}"
        for r in buy_tier[:5]
    )
    count = int(summary.get("policy_changed_buy_tier") or len(buy_tier))
    classes = summary.get("gap_classes_buy_tier") or {}
    why = ", ".join(
        f"{classes[name]} {name.replace('_', ' ')}" for name in GAP_CLASSES if classes.get(name)
    )
    return [
        {
            "severity": "warn" if count >= POLICY_DELTA_WARN_MIN_BUY_TIER else "info",
            "category": "research",
            "title": TWIN_FINDING_TITLE,
            "summary": (
                f"{count} US buy-tier memo name(s) where feeding SEC companyfacts into "
                f"reconcile_fcf filing_aligned would change policy FCF/basis or mismatch "
                f"flags vs the live Yahoo path ({summary.get('policy_changed')} of "
                f"{summary.get('compared')} compared overall): {listed}. "
                + (f"Why they differ: {why}. " if why else "")
                + f"Observe twin {payload.get('epoch_id')} "
                f"(influences_live=false); live scoring still reads Yahoo. See "
                "docs/ops/sec-companyfacts.md."
            ),
            "auto_fixable": False,
        }
    ]


def ops_findings_from_fill_only_twin(payload: dict[str, Any]) -> list[dict[str, Any]]:
    section = payload.get("fill_only") or {}
    summary = section.get("summary") or {}
    filled = int(summary.get("filled_buy_tier") or 0)
    if not filled:
        return []
    changed = int(summary.get("policy_changed_buy_tier") or 0)
    decisions = summary.get("decisions_buy_tier") or {}
    listed = "; ".join(
        [
            f"{r['ticker']} ({str(r.get('reason') or '').replace('_', ' ')}) "
            f"Yahoo {_short_fcf((r.get('yahoo') or {}).get('policy_fcf'))} → "
            f"SEC {_short_fcf((r.get('fill_twin') or {}).get('policy_fcf'))}"
            for r in (section.get("policy_changed") or [])
            if r.get("buy_tier")
        ][:5]
    )
    skipped = int(decisions.get(SKIP_NO_UNIT_ANCHOR) or 0) + int(
        decisions.get(SKIP_UNIT_ANCHOR_MISMATCH) or 0
    )
    return [
        {
            "severity": "info",
            "category": "research",
            "title": FILL_ONLY_FINDING_TITLE,
            "summary": (
                f"{filled} US buy-tier memo name(s) lack the Yahoo OCF or capex row for "
                f"SEC's latest fiscal year ({decisions.get(FILL_YEAR_ABSENT, 0)} year not "
                f"yet in Yahoo, {decisions.get(FILL_ROWS_MISSING, 0)} row missing); the "
                f"sealed fill-only arm would change policy FCF/basis on {changed}"
                + (f": {listed}" if listed else "")
                + ". "
                + (f"{skipped} skipped for no matching-unit anchor year. " if skipped else "")
                + f"Fill ledger vs later Yahoo rows: {summary.get('ledger_agreed', 0)} agreed, "
                f"{summary.get('ledger_disagreed', 0)} disagreed, "
                f"{summary.get('ledger_open', 0)} open. Sealed twin "
                f"{section.get('epoch_id')} (influences_live=false); live scoring still "
                "reads Yahoo. See docs/ops/sec-companyfacts.md."
            ),
            "auto_fixable": False,
        }
    ]


def _short_fcf(value: Any) -> str:
    try:
        return f"{float(value) / 1e6:,.0f}M"
    except (TypeError, ValueError):
        return "?"
