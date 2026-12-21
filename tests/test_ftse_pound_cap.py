"""FTSE 350 pound caps from stored prices, share counts, and repo FX."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from value_investor.committed_data_invariants import MIN_FTSE350_COMPUTABLE_POUND_CAPS
from value_investor.ftse_pound_cap import (
    SCREEN_PRICE_RUN_PREFIX,
    _financial_shares,
    _fx_to_gbp,
    _fx_usd_per_unit,
    _library_caps,
    _screen_prices,
    _sourced_shares,
    _stable_cap,
    compute_ftse350_pound_caps,
    normalize_issuer_name,
)

ROOT = Path(__file__).resolve().parents[1]

# The screen price run is pinned, so every constituent swap in latest.json can
# only lower coverage (250 on 2026-10-16, 247 on 2026-12-20). 225 leaves room
# for about two index reviews of churn; a broken price, share or FX path drops
# far below it.


def test_issuer_name_keeps_group_and_folds_plc():
    assert normalize_issuer_name("Unilever PLC") == normalize_issuer_name("Unilever PLC")
    assert normalize_issuer_name("Domino's Pizza Group plc") != normalize_issuer_name(
        "Domino's Pizza, Inc."
    )


@pytest.mark.committed_data
def test_ftse350_pound_caps_cover_priced_names():
    rows = compute_ftse350_pound_caps(ROOT)
    assert len(rows) == 350
    computable = [row for row in rows if row.cap_gbp is not None]
    missing = [row for row in rows if row.cap_gbp is None]
    by_ticker = {row.ticker: row for row in rows}

    prices = _screen_prices(ROOT)
    shares = _financial_shares(ROOT).keys() | _sourced_shares(ROOT).keys()
    priced_with_shares = [row for row in rows if row.ticker in prices and row.ticker in shares]
    assert [row.ticker for row in priced_with_shares if row.cap_gbp is None] == []
    assert len(computable) >= MIN_FTSE350_COMPUTABLE_POUND_CAPS

    shel = by_ticker["SHEL.L"]
    assert shel.method == "price_x_financials_shares"
    assert shel.cap_gbp == 3793.5 * 5_689_891_670 / 100

    # These four now have their own statement share counts, so the cap uses
    # that count instead of a same-name listing.
    ulvr = by_ticker["ULVR.L"]
    assert ulvr.method == "price_x_financials_shares"
    assert ulvr.cap_gbp == 4673.5 * 2_179_482_192 / 100

    rel = by_ticker["REL.L"]
    assert rel.method == "price_x_financials_shares"
    assert rel.cap_gbp == 2720.0 * 1_819_061_446 / 100

    ccep = by_ticker["CCEP.L"]
    assert ccep.method == "price_x_financials_shares"
    assert ccep.cap_gbp == 7875.0 * 448_645_963 / 100

    ynga = by_ticker["YNGA.L"]
    assert ynga.method == "price_x_financials_shares"
    assert ynga.cap_gbp == 996.0 * 60_775_998 / 100

    iag = by_ticker["IAG.L"]
    assert iag.method == "price_x_financials_shares"
    assert iag.cap_gbp == 415.8999938964844 * 4_565_025_872 / 100

    hmso = by_ticker["HMSO.L"]
    assert hmso.method == "same_name_fx_cap"
    # Library caps refresh with every ingest, so read the stored value rather than pin it.
    library = _library_caps(ROOT)
    hmso_eur = _stable_cap([(market, cap) for market, _, cap in library["HMSO.IR"]])
    assert hmso_eur is not None
    assert abs(hmso.cap_gbp - _fx_to_gbp(hmso_eur, "EUR", _fx_usd_per_unit(ROOT))) < 1

    grow = by_ticker["GROW.L"]
    assert grow.method == "library_gbp_cap"
    assert grow.cap_gbp == _stable_cap([(market, cap) for market, _, cap in library["GROW.L"]])
    assert grow.cap_gbp > 0

    for ticker in ("HSBA.L", "AZN.L", "BA.L", "CRDA.L", "PNN.L", "CPG.L"):
        assert by_ticker[ticker].cap_gbp is not None
        assert by_ticker[ticker].method == "price_x_financials_shares"

    # Compass and IHG are quoted in USD, Baltic Classifieds and Metlen in EUR.
    # The statement share count uses that label. Dividing those prices by 100
    # would shrink the cap by 100.
    for ticker in ("CPG.L", "IHG.L", "BCG.L", "MTLN.L"):
        assert by_ticker[ticker].method == "price_x_financials_shares"
    assert by_ticker["CPG.L"].cap_gbp > 10_000_000_000
    assert by_ticker["IHG.L"].cap_gbp > 5_000_000_000
    assert by_ticker["BCG.L"].cap_gbp > 100_000_000
    assert by_ticker["MTLN.L"].cap_gbp > 1_000_000_000

    pnn = by_ticker["PNN.L"]
    assert pnn.cap_gbp == 357.0 * 471_730_860 / 100

    for row in missing:
        assert row.method == "missing"
        assert row.ticker not in {"HSBA.L", "AZN.L", "GROW.L", "HMSO.L", "SHEL.L"}

    assert by_ticker["LAND.L"].cap_gbp is None
    assert by_ticker["SMT.L"].cap_gbp is None
    assert by_ticker["3IN.L"].cap_gbp is not None
    assert by_ticker["III.L"].cap_gbp is not None
    assert SCREEN_PRICE_RUN_PREFIX == "20261011"


def test_sourced_share_file_labels_every_figure():
    payload = json.loads((ROOT / "docs/data/ftse350_ordinary_shares.json").read_text())
    tickers = payload["tickers"]
    assert len(tickers) == 150
    for ticker, row in tickers.items():
        assert row["ordinary_shares"] > 0
        assert row["quote_currency"] in {"GBp", "USD", "EUR"}
        assert row["source"]
        assert row["source_url"].startswith("https://")
        assert ticker.endswith(".L")
    assert "RNS" in tickers["PNN.L"]["source"]
    assert "Financial Times" in tickers["CRDA.L"]["source"]
    assert "sharesOutstanding" in tickers["HSBA.L"]["source"]
    assert tickers["CPG.L"]["quote_currency"] == "USD"
    assert tickers["BCG.L"]["quote_currency"] == "EUR"
