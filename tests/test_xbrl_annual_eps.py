"""Annual EPS from ESEF/UKSEF XBRL (filings.xbrl.org) — extraction, fill, refresh, ops."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from value_investor.research import xbrl_annual_eps as xe

FIXTURES = Path(__file__).parent / "fixtures" / "xbrl_annual_eps"
HBR_LEI = "213800YPC42DYBKVPF97"
TSCO_LEI = "2138002P5RNKC5W2JZ46"
NOW = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)


def _fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _fact(concept: str, period: str, value, unit: str | None = None, **extra) -> dict:
    dims = {"concept": concept, "entity": "scheme:X", "period": period, **extra}
    if unit is not None:
        dims["unit"] = unit
    return {"value": value, "dimensions": dims}


def _financials(years: dict[str, dict], balance: dict[str, dict] | None = None) -> dict:
    return {
        "ticker": "T.L",
        "fetched_at": "2026-12-04T00:00:00+00:00",
        "income_statement": years,
        "balance_sheet": balance or {},
        "cash_flow": {},
    }


def _write_financials(sources: Path, payload: dict) -> Path:
    sources.mkdir(parents=True, exist_ok=True)
    path = sources / xe.FINANCIALS_FILENAME
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


# --------------------------------------------------------------------------- extraction


def test_extract_tesco_tagged_eps_matches_yahoo_scale():
    years = xe.extract_annual_facts(_fixture("tesco_2026-02-28.json"))
    assert list(years) == ["2026", "2025"]
    fy26 = years["2026"]
    assert fy26["basic_eps"] == pytest.approx(0.275)
    assert fy26["diluted_eps"] == pytest.approx(0.271)
    assert fy26["currency"] == "GBP"
    # Exclusive end 2026-03-01T00:00 is fiscal year end 28 Feb 2026.
    assert fy26["period_end"] == "2026-02-28"
    # Segment (adjusting-items) facts are ignored; the plain total is kept.
    assert fy26["profit_attributable"] == pytest.approx(1_787_000_000)
    assert years["2025"]["basic_eps"] == pytest.approx(0.238)


def test_extract_harbour_has_profit_but_no_eps():
    years = xe.extract_annual_facts(_fixture("harbour_2025-12-31.json"))
    assert "basic_eps" not in years["2025"]
    assert years["2025"]["profit_attributable"] == pytest.approx(-263_000_000)
    assert years["2025"]["currency"] == "USD"


def test_extract_barclays_prefers_ordinary_holders_profit_field():
    years = xe.extract_annual_facts(_fixture("barclays_2025-12-31.json"))
    assert years["2025"]["basic_eps"] == pytest.approx(0.438)
    assert years["2025"]["diluted_eps"] == pytest.approx(0.423)
    assert years["2023"]["diluted_eps"] == pytest.approx(0.269)


def test_extract_scales_pence_and_skips_interim_and_instants():
    payload = {
        "facts": {
            "a": _fact(
                "ifrs-full:BasicEarningsLossPerShare",
                "2025-01-01T00:00:00/2026-01-01T00:00:00",
                "12.5",
                "iso4217:GBX/xbrli:shares",
            ),
            "b": _fact(
                "ifrs-full:DilutedEarningsLossPerShare",
                "2025-01-01T00:00:00/2025-07-01T00:00:00",
                "0.05",
                "iso4217:GBP/xbrli:shares",
            ),
            "c": _fact(
                "ifrs-full:WeightedAverageShares",
                "2025-01-01T00:00:00/2026-01-01T00:00:00",
                "1000",
                "xbrli:shares",
            ),
            "d": _fact(
                "ifrs-full:BasicAndDilutedEarningsLossPerShare",
                "2025-01-01T00:00:00/2026-01-01T00:00:00",
                "0.99",
                "iso4217:GBP/xbrli:shares",
            ),
        }
    }
    years = xe.extract_annual_facts(payload)
    row = years["2025"]
    assert row["basic_eps"] == pytest.approx(0.125)
    assert row["currency"] == "GBP"
    # Half-year diluted fact skipped; basic-and-diluted fills diluted.
    assert row["diluted_eps"] == pytest.approx(0.99)
    assert row["basic_shares"] == 1000


def test_extract_reported_member_only_when_no_plain_fact():
    axis = {"vistry:IncomeAxis": "vistry:Reportedmeasuresmember"}
    adjusted = {"vistry:IncomeAxis": "vistry:AdjustedReportedMember"}
    fy25 = "2025-01-01T00:00:00/2026-01-01T00:00:00"
    fy24 = "2024-01-01T00:00:00/2025-01-01T00:00:00"
    unit = "iso4217:GBP/xbrli:shares"
    payload = {
        "facts": {
            "a": _fact("ifrs-full:BasicEarningsLossPerShare", fy25, "0.422", unit, **axis),
            "b": _fact("ifrs-full:DilutedEarningsLossPerShare", fy25, "0.9", unit, **adjusted),
            "c": _fact("ifrs-full:BasicEarningsLossPerShare", fy24, "0.30", unit, **axis),
            "d": _fact("ifrs-full:BasicEarningsLossPerShare", fy24, "0.22", unit),
        }
    }
    years = xe.extract_annual_facts(payload)
    assert years["2025"]["basic_eps"] == pytest.approx(0.422)
    assert years["2025"]["concepts"]["basic_eps"].endswith("|vistry:Reportedmeasuresmember")
    assert "diluted_eps" not in years["2025"]
    assert years["2024"]["basic_eps"] == pytest.approx(0.22)


def test_one_filing_per_period_keeps_newest_added():
    rows = xe.one_filing_per_period(
        [
            {"period_end": "2025-12-31", "date_added": "2026-03-01", "fxo_id": "a"},
            {"period_end": "2025-12-31", "date_added": "2026-04-01", "fxo_id": "b"},
            {"period_end": "2024-12-31", "date_added": "2025-03-01", "fxo_id": "c"},
        ]
    )
    assert [r["fxo_id"] for r in rows] == ["b", "c"]


def test_merge_annual_view_prefers_filing_reporting_its_own_year():
    view = xe.merge_annual_view(
        [
            {
                "fxo_id": "fy25",
                "period_end": "2025-12-31",
                "date_added": "2026-03-01",
                "json_url": "u25",
                "years": {"2025": {"basic_eps": 0.5}, "2024": {"basic_eps": 0.41}},
            },
            {
                "fxo_id": "fy24",
                "period_end": "2024-12-31",
                "date_added": "2025-03-01",
                "json_url": "u24",
                "years": {"2024": {"basic_eps": 0.4}, "2023": {"basic_eps": 0.3}},
            },
        ]
    )
    assert view["2024"]["basic_eps"] == 0.4
    assert view["2024"]["fxo_id"] == "fy24"
    assert view["2024"]["as_comparative"] is False
    assert view["2023"]["as_comparative"] is True


# --------------------------------------------------------------------------- fill


def _source(annual: dict) -> dict:
    return {"annual": annual}


def test_apply_fills_only_missing_rows_and_records_provenance():
    financials = _financials(
        {
            "2026": {"Total Revenue": 70e9, "Net Income Common Stockholders": 1.787e9},
            "2025": {"Total Revenue": 69e9, "Basic EPS": 0.2379, "Diluted EPS": None},
        }
    )
    source = _source(
        {
            "2026": {
                "basic_eps": 0.275,
                "diluted_eps": 0.271,
                "currency": "GBP",
                "profit_attributable": 1.787e9,
                "concepts": {"basic_eps": "ifrs-full:BasicEarningsLossPerShare"},
                "json_url": "https://filings.xbrl.org/x.json",
                "fxo_id": "fx26",
                "filing_period_end": "2026-02-28",
            },
            "2025": {"basic_eps": 0.238, "diluted_eps": 0.235, "currency": "GBP"},
            "2020": {"basic_eps": 0.1, "currency": "GBP"},
        }
    )
    out = xe.apply_xbrl_eps_fills(financials, source)
    rows = out["income_statement"]
    assert rows["2026"]["Basic EPS"] == 0.275
    assert rows["2026"]["Diluted EPS"] == 0.271
    # Vendor value kept; only the null diluted row filled.
    assert rows["2025"]["Basic EPS"] == 0.2379
    assert rows["2025"]["Diluted EPS"] == 0.235
    assert "2020" not in rows
    filled = {(e["year"], e["label"]): e for e in out[xe.FILL_KEY]}
    assert set(filled) == {("2026", "Basic EPS"), ("2026", "Diluted EPS"), ("2025", "Diluted EPS")}
    entry = filled[("2026", "Basic EPS")]
    assert entry["basis"] == xe.BASIS_TAGGED
    assert entry["source_url"] == "https://filings.xbrl.org/x.json"
    assert entry["currency"] == "GBP"
    # Input not mutated.
    assert "Basic EPS" not in financials["income_statement"]["2026"]


def test_apply_derives_basic_eps_from_balance_sheet_shares():
    financials = _financials(
        {"2025": {"Total Revenue": 10e9, "Net Income Common Stockholders": -2.6e8}},
        balance={"2025": {"Ordinary Shares Number": 1_399_080_584.0}},
    )
    source = _source({"2025": {"profit_attributable": -263_000_000.0, "currency": "USD"}})
    out = xe.apply_xbrl_eps_fills(financials, source)
    row = out["income_statement"]["2025"]
    assert row["Basic EPS"] == pytest.approx(-263e6 / 1_399_080_584.0, rel=1e-5)
    assert "Diluted EPS" not in row
    assert "Basic Average Shares" not in row
    (entry,) = out[xe.FILL_KEY]
    assert entry["basis"] == xe.BASIS_DERIVED
    assert entry["derived_basis"] == xe.DERIVED_FROM_BALANCE_SHEET
    assert entry["shares"] == 1_399_080_584.0


def test_apply_derived_prefers_tagged_weighted_shares_and_ordinary_profit():
    financials = _financials(
        {"2025": {"Total Revenue": 1.0}}, balance={"2025": {"Ordinary Shares Number": 5}}
    )
    source = _source(
        {
            "2025": {
                "profit_ordinary": 90.0,
                "profit_attributable": 100.0,
                "basic_shares": 300.0,
                "currency": "EUR",
            }
        }
    )
    out = xe.apply_xbrl_eps_fills(financials, source)
    row = out["income_statement"]["2025"]
    assert row["Basic EPS"] == pytest.approx(0.3)
    assert row["Basic Average Shares"] == 300.0
    eps = next(e for e in out[xe.FILL_KEY] if e["label"] == "Basic EPS")
    assert eps["derived_basis"] == xe.DERIVED_FROM_XBRL_SHARES
    shares = next(e for e in out[xe.FILL_KEY] if e["label"] == "Basic Average Shares")
    assert shares["basis"] == xe.BASIS_TAGGED


def test_apply_leaves_missing_without_any_share_count():
    financials = _financials({"2025": {"Total Revenue": 1.0}})
    out = xe.apply_xbrl_eps_fills(
        financials, _source({"2025": {"profit_attributable": 5.0, "currency": "GBP"}})
    )
    assert "Basic EPS" not in out["income_statement"]["2025"]
    assert xe.FILL_KEY not in out


def test_apply_skips_year_on_net_income_or_currency_mismatch():
    financials = _financials(
        {"2025": {"Total Revenue": 1.0, "Net Income Common Stockholders": 100.0}}
    )
    out = xe.apply_xbrl_eps_fills(
        financials,
        _source({"2025": {"basic_eps": 1.0, "profit_attributable": 1000.0, "currency": "GBP"}}),
    )
    assert "Basic EPS" not in out["income_statement"]["2025"]
    assert out[xe.SKIP_KEY][0]["reason"] == "net_income_mismatch"

    financials["financialCurrency"] = "USD"
    out = xe.apply_xbrl_eps_fills(
        financials, _source({"2025": {"basic_eps": 1.0, "currency": "GBP"}})
    )
    assert out[xe.SKIP_KEY][0]["reason"] == "currency_mismatch"


def test_apply_scales_fill_to_vendor_minor_units():
    # Vistry: Yahoo history 22.0 (pence) for 2024; FY2025 filing tags 0.422 GBP.
    financials = _financials(
        {
            "2025": {"Net Income Common Stockholders": 138e6},
            "2024": {"Net Income Common Stockholders": 74.5e6, "Basic EPS": 22.0},
        },
        balance={
            "2025": {"Ordinary Shares Number": 320e6},
            "2024": {"Ordinary Shares Number": 331e6},
        },
    )
    out = xe.apply_xbrl_eps_fills(
        financials, _source({"2025": {"basic_eps": 0.422, "currency": "GBP"}})
    )
    assert out["income_statement"]["2025"]["Basic EPS"] == pytest.approx(42.2)
    (entry,) = out[xe.FILL_KEY]
    assert entry["xbrl_value"] == 0.422
    assert entry["scaled_to_vendor_units"] == 100.0


def test_apply_scales_pence_tagged_fill_to_major_without_vendor_history():
    financials = _financials(
        {"2024": {"Net Income Common Stockholders": 74.5e6}},
        balance={"2024": {"Ordinary Shares Number": 331e6}},
    )
    out = xe.apply_xbrl_eps_fills(
        financials, _source({"2024": {"basic_eps": 22.0, "currency": "GBP"}})
    )
    assert out["income_statement"]["2024"]["Basic EPS"] == pytest.approx(0.22)
    assert out[xe.FILL_KEY][0]["scaled_to_vendor_units"] == 0.01


def test_strip_and_reapply_replaces_old_fill():
    financials = _financials(
        {"2025": {"Total Revenue": 1.0}}, balance={"2025": {"Ordinary Shares Number": 10}}
    )
    derived = xe.apply_xbrl_eps_fills(
        financials, _source({"2025": {"profit_attributable": 5.0, "currency": "GBP"}})
    )
    assert derived["income_statement"]["2025"]["Basic EPS"] == 0.5
    assert xe.years_missing_eps(derived) == ["2025"]
    tagged = xe.apply_xbrl_eps_fills(
        derived, _source({"2025": {"basic_eps": 0.55, "currency": "GBP"}})
    )
    assert tagged["income_statement"]["2025"]["Basic EPS"] == 0.55
    assert [e["basis"] for e in tagged[xe.FILL_KEY]] == [xe.BASIS_TAGGED]
    stripped = xe.strip_xbrl_fills(tagged)
    assert stripped["income_statement"]["2025"] == {"Total Revenue": 1.0}
    assert xe.FILL_KEY not in stripped


def test_years_missing_eps_only_checks_newest_three_years():
    financials = _financials(
        {
            "2025": {"Total Revenue": 1.0},
            "2024": {"Total Revenue": 1.0, "Diluted EPS": 0.1},
            "2023": {"Total Revenue": 1.0},
            "2022": {"Total Revenue": 1.0},
            "2021": {"Total Revenue": None},
        }
    )
    assert xe.years_missing_eps(financials) == ["2025", "2023"]


def test_statement_fetch_rewrite_keeps_xbrl_fill_labelled_as_xbrl(tmp_path: Path):
    from value_investor.ftse_statement_fetch import StatementFetch, write_fetched_statement

    sources = tmp_path / "sources"
    vendor = _financials({"2025": {"Total Revenue": 1.0, "Net Income Common Stockholders": 0.44}})
    prior = xe.apply_xbrl_eps_fills(
        vendor, _source({"2025": {"basic_eps": 0.438, "currency": "GBP"}})
    )
    _write_financials(sources, prior)
    (sources / xe.SOURCE_FILENAME).write_text(
        json.dumps({"annual": {"2025": {"basic_eps": 0.438, "currency": "GBP", "json_url": "u"}}}),
        encoding="utf-8",
    )
    write_fetched_statement(StatementFetch("T.L", vendor, None, True), sources)
    written = json.loads((sources / xe.FINANCIALS_FILENAME).read_text(encoding="utf-8"))
    assert written["income_statement"]["2025"]["Basic EPS"] == 0.438
    assert written[xe.FILL_KEY][0]["source_url"] == "u"
    assert "carried_forward" not in written


# --------------------------------------------------------------------------- refresh


class FakeHttp:
    def __init__(self, routes: dict[str, object]):
        self.routes = routes
        self.calls: list[str] = []

    def __call__(self, url: str, *, headers=None, timeout=30) -> bytes:
        self.calls.append(url)
        for needle, payload in self.routes.items():
            if needle in url:
                return json.dumps(payload).encode("utf-8")
        return json.dumps({"data": [], "facts": {}}).encode("utf-8")


def _hbr_routes() -> dict[str, object]:
    return {
        f"/api/entities/{HBR_LEI}/filings": _fixture("harbour_filings.json"),
        "/api/entities?": _fixture("harbour_entity_search.json"),
        f"/api/entities/{HBR_LEI}": {"data": {"attributes": {"name": "HARBOUR ENERGY PLC"}}},
        "2025-12-31-T01.json": _fixture("harbour_2025-12-31.json"),
    }


def test_refresh_harbour_end_to_end_then_cache(tmp_path: Path):
    sources = tmp_path / "HBR.L" / "sources"
    _write_financials(
        sources,
        _financials(
            {
                "2025": {"Total Revenue": 9.5e9, "Net Income Common Stockholders": -2.0e8},
                "2024": {"Total Revenue": 1.0e10, "Net Income Common Stockholders": -9.3e7},
            },
            balance={"2025": {"Ordinary Shares Number": 1_399_080_584.0}},
        ),
    )
    http = FakeHttp(_hbr_routes())
    client = xe.XbrlClient(http_get=http, sleep_s=0)
    meta = xe.refresh_xbrl_annual_eps(
        ticker="HBR.L",
        sources_dir=sources,
        company_name="Harbour Energy plc",
        client=client,
        now=NOW,
        identifier_path=tmp_path / "ids.json",
    )
    assert meta["network"] is True
    assert meta["lei"] == HBR_LEI
    assert meta["downloads"] == 1  # FY2025 filing covers 2025 and 2024
    source = json.loads((sources / xe.SOURCE_FILENAME).read_text(encoding="utf-8"))
    assert source["status"] == "ok"
    assert source["lei_source"] == "xbrl_search"
    assert source["annual"]["2024"]["profit_attributable"] == -108_000_000
    financials = json.loads((sources / xe.FINANCIALS_FILENAME).read_text(encoding="utf-8"))
    assert financials["income_statement"]["2025"]["Basic EPS"] == pytest.approx(-0.187981, rel=1e-4)
    # 2024 has profit but no share count on the balance sheet: stays missing.
    assert "Basic EPS" not in financials["income_statement"]["2024"]
    assert len(financials[xe.FILL_KEY]) == 1

    calls = len(http.calls)
    again = xe.refresh_xbrl_annual_eps(
        ticker="HBR.L",
        sources_dir=sources,
        company_name="Harbour Energy plc",
        client=client,
        now=NOW + timedelta(hours=2),
    )
    assert again["network"] is False
    assert again["note"] == "cache_fresh"
    assert len(http.calls) == calls


def test_refresh_unresolved_lei_is_cached(tmp_path: Path):
    sources = tmp_path / "ZZZ.L" / "sources"
    _write_financials(sources, _financials({"2025": {"Total Revenue": 1.0}}))
    http = FakeHttp({})
    client = xe.XbrlClient(http_get=http, sleep_s=0)
    kwargs = dict(
        ticker="ZZZ.L", sources_dir=sources, company_name="Zebra Widgets plc", client=client
    )
    meta = xe.refresh_xbrl_annual_eps(now=NOW, identifier_path=tmp_path / "ids.json", **kwargs)
    assert meta["note"] == "lei_unresolved"
    calls = len(http.calls)
    meta = xe.refresh_xbrl_annual_eps(now=NOW + timedelta(days=3), **kwargs)
    assert meta["note"] == "lei_unresolved_cached"
    assert len(http.calls) == calls


def test_refresh_vendor_complete_makes_no_request(tmp_path: Path):
    sources = tmp_path / "A.L" / "sources"
    _write_financials(sources, _financials({"2025": {"Total Revenue": 1.0, "Basic EPS": 0.2}}))
    http = FakeHttp({})
    meta = xe.refresh_xbrl_annual_eps(
        ticker="A.L",
        sources_dir=sources,
        company_name="A plc",
        client=xe.XbrlClient(http_get=http, sleep_s=0),
        now=NOW,
    )
    assert meta["note"] == "vendor_complete"
    assert http.calls == []


def test_resolve_rejects_entity_with_unrelated_name():
    http = FakeHttp(
        {
            "/api/entities?": {
                "data": [{"attributes": {"identifier": "X" * 20, "name": "OTHER CO PLC"}}]
            }
        }
    )
    client = xe.XbrlClient(http_get=http, sleep_s=0)
    assert xe.resolve_xbrl_lei("HBR.L", "Harbour Energy plc", client, gleif_search=False) is None


def test_get_json_retries_transient_timeout():
    calls: list[str] = []

    def flaky(url, *, headers=None, timeout=30):
        calls.append(url)
        if len(calls) < 2:
            raise TimeoutError("slow")
        return json.dumps({"data": []}).encode()

    client = xe.XbrlClient(http_get=flaky, sleep_s=0)
    assert client.get_json("https://filings.xbrl.org/api/entities/X/filings", timeout=10) == {
        "data": []
    }
    assert len(calls) == 2
    assert not client.errors


def test_list_filings_fail_soft_keeps_previous_extract(tmp_path: Path):
    sources = tmp_path / "HBR.L" / "sources"
    _write_financials(sources, _financials({"2025": {"Total Revenue": 1.0}}))
    previous = {
        "lei": HBR_LEI,
        "status": "ok",
        "checked_at": (NOW - timedelta(days=10)).isoformat(),
        "filings": [],
        "annual": {"2025": {"basic_eps": 0.1, "currency": "USD"}},
    }
    (sources / xe.SOURCE_FILENAME).write_text(json.dumps(previous), encoding="utf-8")

    def broken(url, *, headers=None, timeout=30):
        raise TimeoutError("slow")

    client = xe.XbrlClient(http_get=broken, sleep_s=0)
    meta = xe.refresh_xbrl_annual_eps(
        ticker="HBR.L",
        sources_dir=sources,
        company_name="Harbour Energy plc",
        client=client,
        now=NOW,
    )
    assert meta["note"] == "filings_list_failed"
    assert client.errors
    financials = json.loads((sources / xe.FINANCIALS_FILENAME).read_text(encoding="utf-8"))
    assert financials["income_statement"]["2025"]["Basic EPS"] == 0.1


# --------------------------------------------------------------------------- targets / ops


def _data_dir(tmp_path: Path) -> Path:
    data = tmp_path / "docs" / "data"
    (data / "library").mkdir(parents=True)
    (data / "decision_input_inventory.json").write_text(
        json.dumps(
            {
                "holdings": ["BARC.L"],
                "strategy_book_holdings": ["BARC.L"],
                "rows": [
                    {"ticker": "BARC.L", "name": "Barclays PLC", "in_buy_tier": True},
                    {"ticker": "TSCO.L", "name": "Tesco PLC", "in_buy_tier": True},
                    {"ticker": "NOPE.L", "name": "No File plc", "in_buy_tier": True},
                    {"ticker": "HOLD.L", "name": "Hold plc", "in_buy_tier": False},
                ],
            }
        ),
        encoding="utf-8",
    )
    (data / "strategy_book_observe.json").write_text(
        json.dumps(
            {
                "episodes": [
                    {
                        "column": "primary",
                        "status": "open",
                        "fill_session": "2026-11-01",
                        "market": "dax",
                        "ticker": "FME.DE",
                    },
                    {
                        "column": "primary",
                        "status": "open",
                        "fill_session": "2026-11-01",
                        "market": "sp500",
                        "ticker": "MSFT",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    (data / "library_decision_input_inventory.json").write_text(
        json.dumps(
            {
                "rows": [
                    {"market_id": "cac40", "ticker": "OR.PA", "name": "L'Oreal", "signal": "buy"},
                    {
                        "market_id": "dax",
                        "ticker": "FME.DE",
                        "name": "Fresenius Medical Care",
                        "signal": "buy",
                    },
                    {"market_id": "smi", "ticker": "NESN.SW", "name": "Nestle", "signal": "buy"},
                    {
                        "market_id": "cac40",
                        "ticker": "AI.PA",
                        "name": "Air Liquide",
                        "signal": "hold",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    year_rows = {"2025": {"Total Revenue": 1.0}}
    for ticker in ("BARC.L", "TSCO.L", "HOLD.L"):
        _write_financials(data / "research" / ticker / "sources", _financials(year_rows))
    lib = data / "library" / "markets"
    for market, ticker in (
        ("dax", "FME.DE"),
        ("cac40", "OR.PA"),
        ("smi", "NESN.SW"),
        ("cac40", "AI.PA"),
    ):
        _write_financials(
            lib / market / "screen" / "research" / ticker / "sources", _financials(year_rows)
        )
    return data


def test_p1_targets_order_and_scope(tmp_path: Path):
    data = _data_dir(tmp_path)
    targets = xe.p1_targets(data_dir=data)
    assert [(t.ticker, t.tier) for t in targets] == [
        ("FME.DE", xe.TIER_HOLDING),
        ("BARC.L", xe.TIER_HOLDING),
        ("TSCO.L", xe.TIER_FTSE_BUY),
        ("OR.PA", xe.TIER_LIBRARY_BUY),
    ]
    assert targets[1].name == "Barclays PLC"
    assert [t.ticker for t in xe.p1_targets(data_dir=data, scope="ftse")] == ["BARC.L", "TSCO.L"]
    assert [t.ticker for t in xe.p1_targets(data_dir=data, scope="library")] == ["FME.DE", "OR.PA"]


def test_missing_latest_eps_detail_esef_lag_and_results_text_skip():
    detail = xe.missing_latest_eps_detail(
        latest_year="2026",
        xbrl_source={
            "status": "ok",
            "filings": [{"period_end": "2025-06-30"}],
        },
        results_text={
            "skipped": {
                "2026": {"reason": "no_validated_reading", "estimate": 4.77},
            }
        },
    )
    assert "reported basic EPS not validated" in detail
    assert "ESEF for 2026-06-30 not indexed" in detail


def test_latest_year_ignores_stub_row_without_revenue_or_net_income():
    financials = _financials(
        {
            "2025": {"Normalized Income": 25.0},
            "2024": {"Total Revenue": 100.0, "Basic EPS": 0.2},
        }
    )
    assert xe.latest_year_eps_source(financials) == {
        "latest_year": "2024",
        "source": "vendor",
        "label": "Basic EPS",
    }


def test_coverage_summary_and_findings(tmp_path: Path):
    data = _data_dir(tmp_path)
    barc = data / "research" / "BARC.L" / "sources"
    _write_financials(
        barc,
        xe.apply_xbrl_eps_fills(
            _financials({"2025": {"Total Revenue": 1.0}}),
            _source({"2025": {"basic_eps": 0.438, "diluted_eps": 0.423, "currency": "GBP"}}),
        ),
    )
    tsco = data / "research" / "TSCO.L" / "sources"
    payload = _financials(
        {"2025": {"Total Revenue": 1.0, "Basic EPS": 0.2}, "2024": {"Total Revenue": 1.0}}
    )
    payload["carried_forward"] = [
        {"year": "2025", "label": "Basic EPS", "reason": "vendor_row_missing"}
    ]
    _write_financials(tsco, payload)
    summary = xe.summarize_eps_coverage(xe.p1_targets(data_dir=data))
    assert summary["by_source"] == {"carried_forward": 1, "missing": 2, "xbrl_tagged": 1}
    assert summary["xbrl_rows"] == 2 and summary["carried_rows"] == 1
    assert [r["ticker"] for r in summary["missing"]] == ["FME.DE", "OR.PA"]
    findings = xe.ops_findings_from_eps_coverage(summary)
    assert [f["severity"] for f in findings] == ["info", "warn"]
    assert findings[0]["title"] == xe.OPS_COVERAGE_TITLE
    assert findings[1]["title"] == xe.OPS_MISSING_TITLE
    assert "FME.DE FY2025 (holding)" in findings[1]["summary"]
    assert (
        xe.missing_latest_eps_detail(
            latest_year="2025",
            xbrl_source={"status": "lei_unresolved", "filings": []},
            results_text=None,
        )
        == "XBRL LEI unresolved"
    )
    assert all(f["auto_fixable"] is False for f in findings)


def test_ops_monitor_check_annual_eps_sources(tmp_path: Path):
    from value_investor.ops_monitor import check_annual_eps_sources

    data = _data_dir(tmp_path)
    findings = check_annual_eps_sources(data_dir=data)
    titles = {f.title: f for f in findings}
    assert titles[xe.OPS_COVERAGE_TITLE].severity == "info"
    assert titles[xe.OPS_MISSING_TITLE].severity == "warn"
    assert not any(f.auto_fixable for f in findings)
    assert check_annual_eps_sources(data_dir=tmp_path / "empty") == []


def _transport_only_client_errors(errors: list[str]) -> bool:
    """True when every client error is a live-network transport flake, not API/data."""
    if not errors:
        return False
    for err in errors:
        if err.startswith("HTTP ") or err.startswith("ValueError "):
            return False
        if err.startswith(("TimeoutError ", "URLError ", "OSError ")):
            continue
        lower = err.lower()
        if "ssl" in lower or "connectionerror" in lower:
            continue
        return False
    return True


def test_transport_only_client_errors():
    assert _transport_only_client_errors(
        ["TimeoutError https://filings.xbrl.org/api/x: _ssl.c:994: handshake timed out"]
    )
    assert _transport_only_client_errors(
        ["OSError https://filings.xbrl.org/api/x: [Errno 9] Bad file descriptor"]
    )
    assert not _transport_only_client_errors([])
    assert not _transport_only_client_errors(["HTTP 503 https://filings.xbrl.org/api/x"])
    assert not _transport_only_client_errors(
        [
            "TimeoutError https://filings.xbrl.org/api/x: slow",
            "HTTP 500 https://filings.xbrl.org/api/y",
        ]
    )


def test_run_respects_ticker_budget(tmp_path: Path):
    data = _data_dir(tmp_path)
    client = xe.XbrlClient(http_get=FakeHttp({}), sleep_s=0)
    result = xe.run_xbrl_annual_eps(
        scope="all", data_dir=data, max_tickers=1, client=client, now=NOW
    )
    out = result.to_dict()
    assert out["network"] == 1
    assert out["runtime_cutoff"] is True
    assert out["deferred"]


@pytest.mark.live_network
def test_live_tesco_filings_list_and_extract():
    client = xe.XbrlClient()
    filings = client.list_filings(TSCO_LEI)
    if not filings:
        if _transport_only_client_errors(client.errors):
            pytest.skip(f"filings.xbrl.org transport failure: {client.errors}")
        assert filings, f"list_filings returned nothing; errors={client.errors!r}"
    assert filings[0]["period_end"] >= "2026-02-28"
    payload = client.filing_json(filings[0]["json_url"])
    years = xe.extract_annual_facts(payload or {})
    assert years["2026"]["basic_eps"] == pytest.approx(0.275)
