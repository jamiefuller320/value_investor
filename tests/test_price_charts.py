"""Tests for buy-tier price chart payloads."""

from datetime import UTC, datetime
from pathlib import Path

import pandas as pd

from value_investor.price_charts import (
    build_price_chart_payload,
    chart_filename,
    chart_payload_needs_refresh,
    copy_charts_to_dashboard,
    ensure_buy_tier_charts,
    ensure_price_charts,
    first_level_crossings,
    levels_from_trade_plan,
    prospective_trade_plan_from_series,
    write_buy_tier_charts_from_history,
    write_price_charts_from_history,
)
from value_investor.storage import write_json


def _series(start: float = 100.0, days: int = 220) -> pd.Series:
    index = pd.date_range("2025-01-01", periods=days, freq="B")
    values = [start + (i % 17) - 8 for i in range(days)]
    return pd.Series(values, index=index)


def test_build_price_chart_payload_normalizes_gbp_unit_flip():
    index = pd.date_range("2026-08-01", periods=8, freq="B")
    # BCG-like: pence then pounds mid-series.
    values = [210.0, 208.0, 200.0, 2.0, 2.02, 2.05, 2.04, 2.05]
    series = pd.Series(values, index=index)
    payload = build_price_chart_payload(
        ticker="BCG.L",
        name="Baltic",
        series=series,
        signal="buy",
        signal_since="2026-08-02",
        as_of=datetime(2026, 8, 12, tzinfo=UTC),
        snapshot_dirs=[],
        initial_levels={"last": 208.0, "stop_loss": 180.0, "take_profit": 240.0},
        initial_levels_as_of="2026-08-02",
    )
    assert payload is not None
    assert payload["price_unit_normalization"]["kind"] == "yahoo_gbp_unit_flip"
    assert payload["closes"][-1] == 2.05
    assert payload["closes"][0] == 2.1
    assert payload["initial_levels"]["last"] == 2.08


def test_build_price_chart_payload_includes_levels():
    series = _series()
    volume = pd.Series(
        [1_000 + i * 10 for i in range(len(series))],
        index=series.index,
    )
    payload = build_price_chart_payload(
        ticker="AAA.L",
        name="Alpha",
        series=series,
        signal="strong_buy",
        signal_since="2025-06-15",
        as_of=datetime(2025, 6, 15, tzinfo=UTC),
        snapshot_dirs=[],
        trade_plan={
            "core_limit": 98.0,
            "tactical_limit": 95.0,
            "tactical_stop_loss": 90.0,
            "tactical_take_profit": 110.0,
        },
        volume=volume,
    )
    assert payload is not None
    assert payload["ticker"] == "AAA.L"
    assert len(payload["dates"]) == len(payload["closes"])
    assert payload["levels"]["tactical_limit"] == 95.0
    assert payload["levels"]["stop_loss"] == 90.0
    assert payload["levels"]["take_profit"] == 110.0
    assert payload["levels"]["last"] == payload["closes"][-1]
    assert payload["signal_since"] == "2025-06-15"
    assert payload["levels_as_of"]
    assert payload["initial_levels"] is not None
    assert payload["initial_levels_as_of"] == "2025-06-15"
    assert isinstance(payload["level_crossings"], list)
    assert len(payload["sma50_series"]) == len(payload["closes"])
    assert len(payload["sma200_series"]) == len(payload["closes"])
    assert payload["sma50_series"][-1] == payload["levels"]["sma50"]
    assert any(value is not None for value in payload["sma50_series"])
    assert any(value is not None for value in payload["sma200_series"])
    assert payload["levels_basis"] == "trade_plan"
    assert payload["currency"] == "GBP"
    assert payload["period"] == "2y"
    assert payload["clip_warmup_calendar_days"] == 220
    assert "volumes" in payload
    assert len(payload["volumes"]) == len(payload["closes"])
    assert any(v is not None for v in payload["volumes"])
    assert len(payload["dates"]) <= 280


def test_build_price_chart_payload_prospective_levels_for_hold_not_held():
    series = _series()
    payload = build_price_chart_payload(
        ticker="HOLD.L",
        name="Hold Co",
        series=series,
        signal="hold",
        held=False,
        snapshot_dirs=[],
        as_of=datetime(2025, 6, 15, tzinfo=UTC),
    )
    assert payload is not None
    assert payload["levels_basis"] == "prospective"
    assert payload["levels"]["tactical_limit"] is not None
    assert payload["levels"]["take_profit"] is not None
    assert "sma50_series" in payload


def test_build_price_chart_payload_skips_prospective_when_held():
    series = _series()
    payload = build_price_chart_payload(
        ticker="OWN.L",
        name="Owned",
        series=series,
        signal="hold",
        held=True,
        snapshot_dirs=[],
        as_of=datetime(2025, 6, 15, tzinfo=UTC),
    )
    assert payload is not None
    assert payload["levels_basis"] == "none"
    assert payload["levels"]["tactical_limit"] is None


def test_build_price_chart_payload_skips_avoid_prospect():
    series = _series()
    payload = build_price_chart_payload(
        ticker="BAD.L",
        name="Avoid Co",
        series=series,
        signal="avoid",
        held=False,
        snapshot_dirs=[],
        as_of=datetime(2025, 6, 15, tzinfo=UTC),
    )
    assert payload is not None
    assert payload["levels_basis"] == "none"


def test_build_price_chart_payload_market_currency_usd():
    series = _series()
    payload = build_price_chart_payload(
        ticker="AAPL",
        name="Apple",
        series=series,
        signal="buy",
        market="sp500",
        trade_plan={"tactical_limit": 100.0, "tactical_take_profit": 120.0},
        snapshot_dirs=[],
        as_of=datetime(2025, 6, 15, tzinfo=UTC),
    )
    assert payload is not None
    assert payload["currency"] == "USD"
    assert payload["market"] == "sp500"


def test_chart_payload_needs_refresh_and_prospective_helper():
    assert chart_payload_needs_refresh(None) is True
    assert (
        chart_payload_needs_refresh(
            {"sma50_series": [1], "sma200_series": [1], "dates": ["a"], "levels": {}},
            signal="hold",
        )
        is True
    )
    assert (
        chart_payload_needs_refresh(
            {
                "sma50_series": [1],
                "sma200_series": [1],
                "dates": ["a"],
                "volumes": [10],
                "period": "1y",
                "levels": {"core_limit": 1},
            },
            signal="hold",
        )
        is True
    )
    assert (
        chart_payload_needs_refresh(
            {
                "sma50_series": [1],
                "sma200_series": [1],
                "dates": ["a"],
                "volumes": [10],
                "highs": [1],
                "lows": [1],
                "period": "2y",
                "levels": {"core_limit": 1},
            },
            signal="hold",
        )
        is False
    )
    assert (
        chart_payload_needs_refresh(
            {
                "sma50_series": [1],
                "sma200_series": [1],
                "dates": ["a"],
                "volumes": [10],
                "period": "2y",
                "levels": {"core_limit": 1},
            },
            signal="hold",
        )
        is True
    )
    assert (
        chart_payload_needs_refresh(
            {
                "sma50_series": [1],
                "sma200_series": [1],
                "dates": ["a"],
                "period": "2y",
                "levels": {"core_limit": 1},
            },
            signal="hold",
        )
        is True
    )
    plan = prospective_trade_plan_from_series(_series(), signal="hold")
    assert plan is not None
    assert plan.get("tactical_limit") is not None
    assert prospective_trade_plan_from_series(_series(), signal="avoid") is None


def test_ensure_price_charts_refreshes_stale_schema(tmp_path: Path):
    chart_dir = tmp_path / "charts"
    chart_dir.mkdir()
    stale = chart_dir / chart_filename("AAA.L")
    write_json(
        stale,
        {
            "ticker": "AAA.L",
            "dates": ["2025-01-01"],
            "closes": [100.0],
            "levels": {"last": 100.0},
            "signal": "hold",
        },
    )
    payload = __import__("json").loads(stale.read_text(encoding="utf-8"))
    assert chart_payload_needs_refresh(payload, signal="hold") is True
    # fetch=False keeps the stale file on disk but does not rewrite it.
    written = ensure_price_charts(
        reports=[{"ticker": "AAA.L", "signal": "hold", "name": "A", "held": False}],
        chart_dir=chart_dir,
        tickers=["AAA.L"],
        fetch=False,
        refresh_stale=True,
    )
    assert written == [stale]
    assert "sma50_series" not in __import__("json").loads(stale.read_text(encoding="utf-8"))


def test_write_price_charts_from_history_includes_non_buy_when_unfiltered(tmp_path: Path):
    signals = pd.DataFrame(
        [
            {"ticker": "AAA.L", "name": "Alpha", "signal": "strong_buy"},
            {"ticker": "BBB.L", "name": "Beta", "signal": "hold"},
        ]
    )
    history = {"AAA.L": _series(), "BBB.L": _series(80)}
    written = write_price_charts_from_history(
        signals=signals,
        history=history,
        chart_dir=tmp_path / "charts",
        signal_filter=None,
    )
    names = sorted(path.name for path in written)
    assert names == ["AAA.L.json", "BBB.L.json"]


def test_ensure_price_charts_covers_explicit_non_buy_tickers(tmp_path: Path):
    chart_dir = tmp_path / "charts"
    chart_dir.mkdir()
    existing = chart_dir / chart_filename("BUY.L")
    existing.write_text('{"ticker":"BUY.L"}', encoding="utf-8")
    written = ensure_price_charts(
        reports=[
            {"ticker": "BUY.L", "signal": "buy", "name": "Buy Co"},
            {"ticker": "HOLD.L", "signal": "hold", "name": "Hold Co"},
        ],
        chart_dir=chart_dir,
        tickers=["BUY.L", "HOLD.L"],
        fetch=False,
    )
    assert existing in written
    # HOLD.L missing and fetch=False → not created, only existing returned paths for present files
    assert chart_filename("HOLD.L") not in {path.name for path in written}


def test_write_buy_tier_charts_from_history(tmp_path: Path):
    signals = pd.DataFrame(
        [
            {
                "ticker": "AAA.L",
                "name": "Alpha",
                "signal": "strong_buy",
                "core_limit": 98.0,
                "tactical_limit": 95.0,
                "tactical_stop_loss": 90.0,
                "tactical_take_profit": 110.0,
            },
            {
                "ticker": "BBB.L",
                "name": "Beta",
                "signal": "hold",
            },
        ]
    )
    history = {"AAA.L": _series(), "BBB.L": _series(80)}
    written = write_buy_tier_charts_from_history(
        signals=signals,
        history=history,
        chart_dir=tmp_path / "charts",
    )
    assert len(written) == 1
    assert written[0].name == "AAA.L.json"
    assert written[0].exists()


def test_copy_charts_to_dashboard_filters_tickers(tmp_path: Path):
    source = tmp_path / "output_charts"
    dest = tmp_path / "docs" / "data" / "charts"
    source.mkdir(parents=True)
    (source / "AAA.L.json").write_text('{"ticker":"AAA.L"}', encoding="utf-8")
    (source / "BBB.L.json").write_text('{"ticker":"BBB.L"}', encoding="utf-8")
    paths = copy_charts_to_dashboard(source_dir=source, dest_dir=dest, tickers=["AAA.L"])
    assert paths == ["data/charts/AAA.L.json"]
    assert (dest / "AAA.L.json").exists()
    assert not (dest / "BBB.L.json").exists()


def test_ensure_buy_tier_charts_skips_fetch_when_present(tmp_path: Path):
    chart_dir = tmp_path / "charts"
    chart_dir.mkdir()
    path = chart_dir / chart_filename("AAA.L")
    path.write_text('{"ticker":"AAA.L"}', encoding="utf-8")
    written = ensure_buy_tier_charts(
        reports=[{"ticker": "AAA.L", "signal": "strong_buy", "name": "Alpha"}],
        chart_dir=chart_dir,
        fetch=False,
    )
    assert written == [path]


def test_levels_from_trade_plan_reads_legacy_keys():
    levels = levels_from_trade_plan({"stop_loss": 90.0, "take_profit": 110.0}, last=100.0)
    assert levels["stop_loss"] == 90.0
    assert levels["take_profit"] == 110.0
    assert levels["last"] == 100.0


def test_first_level_crossings_records_first_touch_after_since():
    dates = ["2026-08-01", "2026-08-02", "2026-08-03", "2026-08-04"]
    closes = [100.0, 99.0, 94.0, 111.0]
    rows = first_level_crossings(
        dates,
        closes,
        {"stop_loss": 95.0, "take_profit": 110.0, "core_limit": 98.0},
        since="2026-08-02",
    )
    by_key = {row["key"]: row for row in rows}
    assert by_key["stop_loss"]["date"] == "2026-08-03"
    assert by_key["stop_loss"]["direction"] == "down"
    assert by_key["take_profit"]["date"] == "2026-08-04"
    assert by_key["take_profit"]["direction"] == "up"
    assert by_key["core_limit"]["date"] == "2026-08-03"


def test_build_payload_uses_archived_initial_levels(tmp_path: Path):
    history_dir = tmp_path / "history"
    history_dir.mkdir()
    write_json(
        history_dir / "run_20250616_070000.json",
        {
            "run_at": "2025-06-16T07:00:00+00:00",
            "prices": {},
            "signals": [
                {
                    "ticker": "AAA.L",
                    "signal": "strong_buy",
                    "core_limit": 91.0,
                    "tactical_limit": 88.0,
                    "tactical_stop_loss": 80.0,
                    "tactical_take_profit": 120.0,
                }
            ],
        },
        compact=True,
    )
    payload = build_price_chart_payload(
        ticker="AAA.L",
        name="Alpha",
        series=_series(),
        signal="strong_buy",
        signal_since="2025-06-15",
        trade_plan={
            "core_limit": 98.0,
            "tactical_limit": 95.0,
            "tactical_stop_loss": 90.0,
            "tactical_take_profit": 110.0,
        },
        snapshot_dirs=[history_dir],
    )
    assert payload is not None
    assert payload["levels"]["core_limit"] == 98.0
    assert payload["initial_levels"]["core_limit"] == 91.0
    assert payload["initial_levels"]["stop_loss"] == 80.0
    assert payload["initial_levels_as_of"] == "2025-06-16"
    assert payload["initial_levels"]["sma50"] is not None


def _dated_chart(chart_dir: Path, ticker: str, last: str) -> Path:
    path = chart_dir / chart_filename(ticker)
    write_json(
        path,
        {
            "ticker": ticker,
            "period": "2y",
            "dates": ["2026-10-29", last],
            "closes": [100.0, 101.0],
            "volumes": [1, 1],
            "highs": [100.0, 101.0],
            "lows": [100.0, 101.0],
            "sma50_series": [None, None],
            "sma200_series": [None, None],
            "levels": {"core_limit": 95.0},
            "signal": "buy",
        },
    )
    return path


def test_ensure_price_charts_rebuilds_charts_behind_closes_through(tmp_path: Path, monkeypatch):
    from datetime import date

    from value_investor import technical_analysis

    chart_dir = tmp_path / "charts"
    chart_dir.mkdir()
    _dated_chart(chart_dir, "OLD.L", "2026-10-30")
    _dated_chart(chart_dir, "NEW.L", "2026-11-04")
    fetched: list[list[str]] = []

    def fake_fetch(tickers, period, market=None):
        fetched.append(list(tickers))
        return {}

    monkeypatch.setattr(technical_analysis, "fetch_price_history", fake_fetch)
    reports = [
        {"ticker": "OLD.L", "signal": "buy", "name": "Old"},
        {"ticker": "NEW.L", "signal": "buy", "name": "New"},
    ]

    ensure_price_charts(reports=reports, chart_dir=chart_dir, tickers=["OLD.L", "NEW.L"])
    assert fetched == []

    ensure_price_charts(
        reports=reports,
        chart_dir=chart_dir,
        tickers=["OLD.L", "NEW.L"],
        closes_through=date(2026, 11, 4),
    )
    assert fetched == [["OLD.L"]]


def test_write_price_chart_keeps_a_newer_last_date(tmp_path: Path):
    from value_investor.price_charts import write_price_chart
    from value_investor.storage import read_json

    chart_dir = tmp_path / "charts"
    chart_dir.mkdir()
    kept = {
        "ticker": "AEP.L",
        "dates": ["2026-12-15", "2026-12-18"],
        "closes": [100.0, 101.0],
    }
    write_json(chart_dir / chart_filename("AEP.L"), kept)
    path = write_price_chart(
        chart_dir,
        {
            "ticker": "AEP.L",
            "dates": ["2026-12-15", "2026-12-16"],
            "closes": [99.0, 100.0],
        },
    )
    assert path == chart_dir / chart_filename("AEP.L")
    assert read_json(path)["dates"][-1] == "2026-12-18"


def test_ensure_price_charts_does_not_regress_last_date(tmp_path: Path, monkeypatch):
    from datetime import date

    from value_investor import technical_analysis
    from value_investor.storage import read_json

    chart_dir = tmp_path / "charts"
    chart_dir.mkdir()
    _dated_chart(chart_dir, "AEP.L", "2026-12-18")

    def fake_fetch(tickers, period, market=None):
        index = pd.to_datetime(["2026-12-15", "2026-12-16"])
        frame = pd.DataFrame({"Close": [100.0, 101.0]}, index=index)
        return {"AEP.L": frame}

    monkeypatch.setattr(technical_analysis, "fetch_price_history", fake_fetch)
    ensure_price_charts(
        reports=[{"ticker": "AEP.L", "signal": "buy", "name": "AEP"}],
        chart_dir=chart_dir,
        tickers=["AEP.L"],
        closes_through=date(2026, 12, 19),
        refresh_stale=False,
    )
    payload = read_json(chart_dir / chart_filename("AEP.L"))
    assert payload["dates"][-1] == "2026-12-18"


def test_chart_last_close_date_reads_last_bar():
    from datetime import date

    from value_investor.price_charts import chart_last_close_date

    assert chart_last_close_date({"dates": ["2026-10-29", "2026-10-30"]}) == date(2026, 10, 30)
    assert chart_last_close_date({"dates": []}) is None
    assert chart_last_close_date(None) is None
    assert chart_last_close_date({"dates": ["junk"]}) is None


def test_chart_payload_stores_highs_and_lows_on_the_close_unit():
    from value_investor.price_charts import build_price_chart_payload

    index = pd.bdate_range("2026-01-01", periods=5)
    close = pd.Series([100.0, 101.0, 102.0, 103.0, 104.0], index=index)
    high = pd.Series([101.0, 102.5, 101.0, 104.0, 105.0], index=index)
    low = pd.Series([99.0, 100.0, 101.5, None, 103.0], index=index)
    payload = build_price_chart_payload(
        ticker="AAA.L", name="A", series=close, signal="hold", high=high, low=low
    )
    assert payload["highs"] == [101.0, 102.5, 102.0, 104.0, 105.0]
    assert payload["lows"] == [99.0, 100.0, 101.5, None, 103.0]
    assert len(payload["highs"]) == len(payload["dates"])

    bare = build_price_chart_payload(ticker="AAA.L", name="A", series=close, signal="hold")
    assert bare["highs"] == [None] * 5
    assert bare["lows"] == [None] * 5


def test_chart_highs_and_lows_follow_the_close_unit_fix():
    from value_investor.price_charts import build_price_chart_payload

    index = pd.bdate_range("2026-01-01", periods=6)
    close = pd.Series([100.0, 101.0, 1.02, 103.0, 104.0, 105.0], index=index)
    high = pd.Series([101.0, 102.0, 1.03, 104.0, 105.0, 106.0], index=index)
    low = pd.Series([99.0, 100.0, 1.01, 102.0, 103.0, 104.0], index=index)
    payload = build_price_chart_payload(
        ticker="AAA.L", name="A", series=close, signal="hold", high=high, low=low
    )
    assert payload["closes"][2] == 102.0
    assert payload["highs"][2] == 103.0
    assert payload["lows"][2] == 101.0
