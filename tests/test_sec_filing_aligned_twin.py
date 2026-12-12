"""Tests for L546 SEC filing_aligned observe twin."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from value_investor.scoring.fcf import reconcile_fcf
from value_investor.sec_filing_aligned_twin import (
    EPOCH_ID,
    FILL_ONLY_EPOCH_ID,
    FILL_ONLY_FINDING_TITLE,
    FILL_ROWS_MISSING,
    FILL_YEAR_ABSENT,
    GAP_CAPEX_DEFINITION,
    GAP_CURRENCY_OR_SCALE,
    GAP_IMMATERIAL,
    GAP_OCF_DEFINITION,
    GAP_YAHOO_ROWS_MISSING,
    SKIP_NO_UNIT_ANCHOR,
    SKIP_UNIT_ANCHOR_MISMATCH,
    SKIP_YAHOO_ROWS_PRESENT,
    TWIN_FINDING_TITLE,
    build_sec_filing_aligned_twin,
    fill_only_decision,
    fill_only_rules_sha256,
    gap_decomposition,
    ops_findings_from_fill_only_twin,
    ops_findings_from_sec_filing_aligned_twin,
    refresh_sec_filing_aligned_twin,
    twin_row,
)


def _write_us_memo(
    library_root: Path,
    *,
    market_id: str,
    ticker: str,
    signal: str,
    yahoo_ocf: float,
    yahoo_capex: float,
    sec_ocf: float,
    sec_capex: float,
    year: str = "2025",
) -> Path:
    ticker_dir = library_root / "markets" / market_id / "screen" / "research" / ticker
    sources = ticker_dir / "sources"
    sources.mkdir(parents=True)
    (ticker_dir / "research.json").write_text(
        json.dumps({"ticker": ticker, "signal": signal}),
        encoding="utf-8",
    )
    (sources / "financials_annual.json").write_text(
        json.dumps(
            {
                "ticker": ticker,
                "cash_flow": {
                    year: {
                        "Operating Cash Flow": yahoo_ocf,
                        "Capital Expenditure": yahoo_capex,
                        "Free Cash Flow": yahoo_ocf + yahoo_capex,
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    (sources / "sec_companyfacts.json").write_text(
        json.dumps(
            {
                "ticker": ticker,
                "fetched_at": "2026-11-01T00:00:00+00:00",
                "latest": {
                    "period_end": f"{year}-12-31",
                    "fiscal_year_label": year,
                    "currency": "USD",
                    "operating_cashflow": {"value": sec_ocf, "filed": "2026-02-01"},
                    "capital_expenditure": {"value": sec_capex, "filed": "2026-02-01"},
                    "free_cashflow": sec_ocf - sec_capex,
                },
                "annual": [],
            }
        ),
        encoding="utf-8",
    )
    return ticker_dir


def test_reconcile_fcf_accepts_sec_filing_aligned_override():
    financials = {
        "cash_flow": {
            "2025": {
                "Operating Cash Flow": 100.0,
                "Capital Expenditure": -40.0,
                "Free Cash Flow": 60.0,
            }
        }
    }
    yahoo = reconcile_fcf(screen_ttm=60.0, financials=financials, filing_currency="USD")
    assert yahoo["filing_aligned"] == 60.0
    assert yahoo["filing_aligned_source"] == "yahoo_annual"

    sec = reconcile_fcf(
        screen_ttm=60.0,
        financials=financials,
        filing_currency="USD",
        filing_aligned_override=200.0,
        filing_aligned_source="sec_companyfacts",
        fiscal_year_override="2025",
    )
    assert sec["filing_aligned"] == 200.0
    assert sec["filing_aligned_source"] == "sec_companyfacts"
    assert sec["fiscal_year"] == "2025"
    # Live default path unchanged when override omitted.
    again = reconcile_fcf(screen_ttm=60.0, financials=financials, filing_currency="USD")
    assert again["filing_aligned"] == 60.0
    assert again["filing_aligned_source"] == "yahoo_annual"


def test_twin_row_flags_policy_change_when_sec_diverges(tmp_path: Path):
    ticker_dir = _write_us_memo(
        tmp_path,
        market_id="sp500",
        ticker="EXM",
        signal="strong_buy",
        yahoo_ocf=100_000_000.0,
        yahoo_capex=-40_000_000.0,  # Yahoo filing_aligned = 60M
        sec_ocf=100_000_000.0,
        sec_capex=10_000_000.0,  # SEC FCF = 90M — can change majority vs screen
    )
    # Make screen disagree with Yahoo filing so SEC override can flip policy.
    # Yahoo Free Cash Flow stand-in is 60M; with company_adjusted absent,
    # Yahoo path falls back to filing_aligned=60M. SEC override=90M still
    # filing_aligned path — set screen far away so both stay filing-aligned
    # but filing_aligned value itself changes (policy_fcf changes).
    row = twin_row(ticker_dir)
    assert row is not None
    assert row["influences_live"] is False
    assert row["buy_tier"] is True
    assert row["yahoo"]["filing_aligned_source"] == "yahoo_annual"
    assert row["sec_twin"]["filing_aligned_source"] == "sec_companyfacts"
    assert row["sec_twin"]["filing_aligned"] == 90_000_000.0
    assert row["yahoo"]["filing_aligned"] == 60_000_000.0
    assert row["policy_changed"] is True


def test_build_twin_store_and_ops_finding(tmp_path: Path):
    _write_us_memo(
        tmp_path,
        market_id="sp500",
        ticker="AAA",
        signal="buy",
        yahoo_ocf=50_000_000.0,
        yahoo_capex=-10_000_000.0,
        sec_ocf=50_000_000.0,
        sec_capex=5_000_000.0,
    )
    _write_us_memo(
        tmp_path,
        market_id="nasdaq100",
        ticker="BBB",
        signal="strong_buy",
        yahoo_ocf=80_000_000.0,
        yahoo_capex=-20_000_000.0,
        sec_ocf=80_000_000.0,
        sec_capex=5_000_000.0,
    )
    _write_us_memo(
        tmp_path,
        market_id="sp500",
        ticker="CCC",
        signal="buy",
        yahoo_ocf=40_000_000.0,
        yahoo_capex=-5_000_000.0,
        sec_ocf=40_000_000.0,
        sec_capex=2_000_000.0,
    )
    # Agreeing name should not count as policy change when values match.
    _write_us_memo(
        tmp_path,
        market_id="sp500",
        ticker="DDD",
        signal="hold",
        yahoo_ocf=30_000_000.0,
        yahoo_capex=-10_000_000.0,
        sec_ocf=30_000_000.0,
        sec_capex=10_000_000.0,  # SEC FCF = Yahoo OCF+CapEx = 20M
    )

    payload = build_sec_filing_aligned_twin(tmp_path)
    assert payload["influences_live"] is False
    assert payload["observe_only"] is True
    assert payload["epoch_id"] == EPOCH_ID
    assert payload["summary"]["compared"] >= 3
    assert payload["summary"]["policy_changed_buy_tier"] >= 3

    findings = ops_findings_from_sec_filing_aligned_twin(payload)
    assert len(findings) == 1
    assert findings[0]["title"] == TWIN_FINDING_TITLE
    assert findings[0]["severity"] == "warn"
    assert findings[0]["auto_fixable"] is False
    assert "influences_live=false" in findings[0]["summary"]
    assert payload["summary"]["gap_classes_buy_tier"][GAP_CAPEX_DEFINITION] == 3
    assert "Why they differ: 3 capex definition." in findings[0]["summary"]


def test_gap_decomposition_classes():
    def classify(sec_ocf, sec_capex, rows, sec_fcf=None, yahoo_fcf=None, unit="USD"):
        facts = {
            "latest": {
                "currency": unit,
                "operating_cashflow": {"value": sec_ocf},
                "capital_expenditure": {"value": sec_capex, "concept": "us-gaap:X"},
            }
        }
        sec = sec_ocf - sec_capex if sec_fcf is None else sec_fcf
        yahoo = (
            rows.get("Operating Cash Flow", 0) + rows.get("Capital Expenditure", 0)
            if yahoo_fcf is None
            else yahoo_fcf
        )
        return gap_decomposition(facts, rows, sec_fcf=sec, yahoo_fcf=yahoo)

    # FANG FY2025: same OCF, Yahoo capex includes property acquisitions.
    fang = classify(8758.0, 5938.0, {"Operating Cash Flow": 8758.0, "Capital Expenditure": -9461.0})
    assert fang["gap_class"] == GAP_CAPEX_DEFINITION
    assert (fang["sec_capex"], fang["yahoo_capex"]) == (5938.0, 9461.0)
    # JD FY2025: SEC latest year is the 20-F USD convenience translation, Yahoo is CNY.
    jd = classify(2716.0, 1118.0, {"Operating Cash Flow": 18991.0, "Capital Expenditure": -14184.0})
    assert jd["gap_class"] == GAP_CURRENCY_OR_SCALE
    # AAPL FY2026: Yahoo has only the Free Cash Flow row.
    aapl = classify(145097.0, 9041.0, {"Free Cash Flow": 98767.0}, yahoo_fcf=98767.0)
    assert aapl["gap_class"] == GAP_YAHOO_ROWS_MISSING
    dltr = classify(2191.0, 1134.0, {"Operating Cash Flow": 2534.0, "Capital Expenditure": -1134.0})
    assert dltr["gap_class"] == GAP_OCF_DEFINITION
    bdx = classify(3430.0, 760.0, {"Operating Cash Flow": 3431.0, "Capital Expenditure": -760.0})
    assert bdx["gap_class"] == GAP_IMMATERIAL


def _write_fill_memo(
    library_root: Path,
    *,
    ticker: str,
    cash_flow: dict,
    annual: list[dict],
    signal: str = "buy",
    market_id: str = "sp500",
) -> Path:
    ticker_dir = library_root / "markets" / market_id / "screen" / "research" / ticker
    sources = ticker_dir / "sources"
    sources.mkdir(parents=True, exist_ok=True)
    (ticker_dir / "research.json").write_text(
        json.dumps({"ticker": ticker, "signal": signal}), encoding="utf-8"
    )
    (sources / "financials_annual.json").write_text(
        json.dumps({"ticker": ticker, "cash_flow": cash_flow}), encoding="utf-8"
    )
    periods = [
        {
            "period_end": f"{year}-12-31",
            "fiscal_year_label": year,
            "currency": "USD",
            "operating_cashflow": {"value": ocf, "filed": f"{int(year) + 1}-02-01"},
            "capital_expenditure": {"value": capex, "filed": f"{int(year) + 1}-02-01"},
            "free_cashflow": ocf - capex,
        }
        for year, ocf, capex in ((p["year"], p["ocf"], p["capex"]) for p in annual)
    ]
    (sources / "sec_companyfacts.json").write_text(
        json.dumps(
            {
                "ticker": ticker,
                "fetched_at": "2026-12-01T00:00:00+00:00",
                "annual": periods,
                "latest": periods[0],
            }
        ),
        encoding="utf-8",
    )
    return ticker_dir


def _yahoo(ocf: float, capex: float) -> dict:
    return {"Operating Cash Flow": ocf, "Capital Expenditure": capex, "Free Cash Flow": ocf + capex}


def test_fill_only_decision_reasons():
    facts = {
        "annual": [
            {
                "period_end": "2026-09-30",
                "fiscal_year_label": "2026",
                "operating_cashflow": {"value": 550.0},
            },
            {
                "period_end": "2025-09-30",
                "fiscal_year_label": "2025",
                "operating_cashflow": {"value": 1300.0},
            },
        ]
    }
    # SWKS FY2026: Yahoo has not published the year; FY2025 OCF anchors the unit.
    absent = fill_only_decision(facts, {"cash_flow": {"2025": _yahoo(1300.0, -225.0)}}, "2026")
    assert absent == {
        "filled": True,
        "reason": FILL_YEAR_ABSENT,
        "anchor_year": "2025",
        "anchor_ocf_ratio": 1.0,
    }
    # REIT: Yahoo has OCF but no capex row for the year.
    reit = fill_only_decision(
        facts,
        {"cash_flow": {"2026": {"Operating Cash Flow": 560.0, "Free Cash Flow": 560.0}}},
        "2026",
    )
    assert reit["filled"] is True and reit["reason"] == FILL_ROWS_MISSING
    assert reit["anchor_year"] == "2026"
    present = fill_only_decision(facts, {"cash_flow": {"2026": _yahoo(550.0, -300.0)}}, "2026")
    assert present == {"filled": False, "reason": SKIP_YAHOO_ROWS_PRESENT}
    # 20-F style unit join: SEC reads ~1/7 of Yahoo's local-currency OCF.
    mismatch = fill_only_decision(facts, {"cash_flow": {"2025": _yahoo(9100.0, -100.0)}}, "2026")
    assert mismatch["filled"] is False
    assert mismatch["reason"] == SKIP_UNIT_ANCHOR_MISMATCH
    assert mismatch["gap"] == FILL_YEAR_ABSENT
    none = fill_only_decision(facts, {"cash_flow": {"2019": _yahoo(9.0, -1.0)}}, "2026")
    assert none == {"filled": False, "reason": SKIP_NO_UNIT_ANCHOR, "gap": FILL_YEAR_ABSENT}


def test_fill_only_rules_are_sealed():
    # Changing FILL_ONLY_RULES is a new epoch: bump FILL_ONLY_EPOCH_ID and this hash together.
    assert FILL_ONLY_EPOCH_ID == "sec-fill-only-twin-v0"
    assert fill_only_rules_sha256() == (
        "a51007966d9eb392bda7ce408033859b637961e933132c515414f8b363488745"
    )


def test_fill_only_section_ledger_resolves_on_later_yahoo_rows(tmp_path: Path):
    library = tmp_path / "library"
    store = tmp_path / "twin.json"
    _write_fill_memo(
        library,
        ticker="SWK",
        cash_flow={"2025": _yahoo(1300.0e6, -225.0e6)},
        annual=[
            {"year": "2026", "ocf": 550.0e6, "capex": 320.0e6},
            {"year": "2025", "ocf": 1300.0e6, "capex": 195.0e6},
        ],
    )
    _write_fill_memo(
        library,
        ticker="FAR",
        cash_flow={"2025": _yahoo(100.0e6, -10.0e6)},
        annual=[
            {"year": "2026", "ocf": 120.0e6, "capex": 20.0e6},
            {"year": "2025", "ocf": 100.0e6, "capex": 10.0e6},
        ],
    )
    _write_fill_memo(
        library,
        ticker="HAS",
        cash_flow={"2026": _yahoo(80.0e6, -5.0e6)},
        annual=[{"year": "2026", "ocf": 80.0e6, "capex": 30.0e6}],
    )
    first = refresh_sec_filing_aligned_twin(
        library, store_path=store, now=datetime(2026, 12, 12, tzinfo=UTC)
    )
    section = first["fill_only"]
    assert section["epoch_id"] == FILL_ONLY_EPOCH_ID
    assert section["influences_live"] is False
    assert section["rules_sha256"] == fill_only_rules_sha256()
    assert section["summary"]["filled_buy_tier"] == 2
    assert section["summary"]["decisions_buy_tier"][SKIP_YAHOO_ROWS_PRESENT] == 1
    assert {r["ticker"] for r in section["policy_changed"]} == {"SWK", "FAR"}
    assert section["summary"]["ledger_open"] == 2
    swk = section["ledger"]["sp500:SWK:2026"]
    assert (swk["status"], swk["sec_fcf"], swk["reason"]) == ("open", 230.0e6, FILL_YEAR_ABSENT)
    # Full-replacement twin still reports HAS; the fill arm leaves it on Yahoo.
    assert "HAS" in {r["ticker"] for r in first["policy_changed"]}

    findings = ops_findings_from_fill_only_twin(first)
    assert len(findings) == 1
    assert findings[0]["title"] == FILL_ONLY_FINDING_TITLE
    assert findings[0]["auto_fixable"] is False
    assert "2 US buy-tier memo name(s)" in findings[0]["summary"]
    assert "SWK (year absent)" in findings[0]["summary"]

    # Yahoo then publishes FY2026: SWK agrees with the SEC fill, FAR does not.
    for ticker, rows in (("SWK", _yahoo(552.0e6, -320.0e6)), ("FAR", _yahoo(120.0e6, -60.0e6))):
        path = library / "markets/sp500/screen/research" / ticker / "sources/financials_annual.json"
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["cash_flow"]["2026"] = rows
        path.write_text(json.dumps(payload), encoding="utf-8")
    second = refresh_sec_filing_aligned_twin(
        library, store_path=store, now=datetime(2027, 1, 5, tzinfo=UTC)
    )
    ledger = second["fill_only"]["ledger"]
    assert ledger["sp500:SWK:2026"]["status"] == "agreed"
    assert ledger["sp500:SWK:2026"]["first_filled_at"].startswith("2026-12-12")
    assert ledger["sp500:FAR:2026"]["status"] == "disagreed"
    assert ledger["sp500:FAR:2026"]["yahoo_fcf_on_resolve"] == 60.0e6
    summary = second["fill_only"]["summary"]
    assert (summary["filled"], summary["ledger_agreed"], summary["ledger_disagreed"]) == (0, 1, 1)
    assert ops_findings_from_fill_only_twin(second) == []


def test_fill_only_ledger_restarts_on_a_new_epoch_and_corrupt_store_raises(tmp_path: Path):
    library = tmp_path / "library"
    _write_fill_memo(
        library,
        ticker="SWK",
        cash_flow={"2025": _yahoo(1300.0e6, -225.0e6)},
        annual=[
            {"year": "2026", "ocf": 550.0e6, "capex": 320.0e6},
            {"year": "2025", "ocf": 1300.0e6, "capex": 195.0e6},
        ],
    )
    stale = {
        "fill_only": {
            "epoch_id": "sec-fill-only-twin-old",
            "ledger": {
                "x:Y:2020": {
                    "market_id": "x",
                    "ticker": "Y",
                    "fiscal_year": "2020",
                    "sec_fcf": 1.0,
                    "status": "open",
                }
            },
        }
    }
    payload = build_sec_filing_aligned_twin(library, previous=stale)
    assert list(payload["fill_only"]["ledger"]) == ["sp500:SWK:2026"]

    store = tmp_path / "twin.json"
    store.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError):
        refresh_sec_filing_aligned_twin(library, store_path=store)
