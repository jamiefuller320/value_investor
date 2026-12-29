"""Trading 212 catalogue walk: stream 1 screens, stream 2 ingests buys."""

from __future__ import annotations

import json
import os
import shutil
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from value_investor.catalogue_explorer import (
    CURSOR_EPOCH,
    VENUE_ORDER,
    CatalogueStateUnreadable,
    catalogue_buy_tier_rows,
    complete_one,
    count_skipped_held,
    default_full_ingest,
    default_walk,
    explore_one,
    finding_summary,
    merge_states,
    next_unheld,
    run_one_handoff,
    work_catalogue_buy_toward_parity,
    yahoo_ticker,
)
from value_investor.ops_monitor import check_catalogue_explorer


def _rows() -> list[dict]:
    return [
        {"ticker": "BBB_US_EQ", "type": "STOCK", "isin": "US2", "shortName": "Bee"},
        {"ticker": "AAA_US_EQ", "type": "STOCK", "isin": "US1", "shortName": "Aaa"},
        {"ticker": "ETF_US_EQ", "type": "ETF", "isin": "US9", "shortName": "Etf"},
        {"ticker": "ZZZd_EQ", "type": "STOCK", "isin": "DE1", "shortName": "Zed"},
        {"ticker": "VODl_EQ", "type": "STOCK", "isin": "GB1", "shortName": "Vodafone"},
    ]


def test_us_catalogue_ticker_is_not_fetched_as_london(monkeypatch):
    """Quote the catalogue line. A bare US ticker must not be fetched as ``.L``."""
    from value_investor.providers import ProviderResult

    fetched: list[str] = []

    def fake_load(ticker: str):
        fetched.append(ticker)
        raise RuntimeError("no quote")

    class Recording:
        name = "recording"

        def fetch(self, ticker: str) -> ProviderResult:
            fetched.append(ticker)
            return ProviderResult(source=self.name, errors=["miss"])

    monkeypatch.setattr("value_investor.fetch._load_ticker_payload", fake_load)
    monkeypatch.setattr(
        "value_investor.providers.DEFAULT_FALLBACK_PROVIDERS",
        (Recording(),),
    )

    cases = (
        ("CGBD_US_EQ", "CGBD"),
        ("ZZZd_EQ", "ZZZ.DE"),
        ("VODl_EQ", "VOD.L"),
    )
    for ticker, expected in cases:
        fetched.clear()
        result = default_walk(
            {"ticker": ticker, "type": "STOCK", "shortName": ticker},
            filings_fetch=lambda _row: [],
        )
        assert fetched, ticker
        assert set(fetched) == {expected}
        assert result["screen"]["signal"] == "insufficient_data"
        assert result["screen"]["fits"] is False


def test_venue_order_is_us_then_xetra_then_lse_and_one_name_at_a_time():
    assert VENUE_ORDER[:3] == ("US", "DE", "LSE")
    assert VENUE_ORDER[-1] == "BB"
    first = next_unheld(_rows(), held=set(), completed=set())
    assert first is not None
    assert first["ticker"] == "AAA_US_EQ"
    second = next_unheld(_rows(), held={"US1"}, completed={"AAA_US_EQ"})
    assert second is not None
    assert second["ticker"] == "BBB_US_EQ"
    after_us = next_unheld(_rows(), held={"US1", "US2"}, completed=set())
    assert after_us is not None
    assert after_us["ticker"] == "ZZZd_EQ"
    lse = next_unheld(_rows(), held={"US1", "US2", "DE1"}, completed=set())
    assert lse is not None
    assert lse["ticker"] == "VODl_EQ"
    assert yahoo_ticker("VODl_EQ") == "VOD.L"
    assert yahoo_ticker("AAA_US_EQ") == "AAA"
    assert yahoo_ticker("ZZZd_EQ") == "ZZZ.DE"


def test_held_yahoo_symbol_is_skipped_and_a_miss_still_advances():
    skipped = next_unheld(_rows(), held={"VOD.L", "US1", "US2", "DE1"}, completed=set())
    assert skipped is None
    state: dict = {"completed": [], "runs": []}

    def slow(instrument: dict) -> list:
        del instrument
        time.sleep(0.02)
        return []

    record = complete_one(
        state, {"ticker": "AAA_US_EQ", "type": "STOCK", "isin": "US1"}, fetch=slow
    )
    assert record["outcome"] == "miss"
    assert record["venue"] == "US"
    assert record["seconds"] >= 0.01
    assert "AAA_US_EQ" in state["completed"]
    nxt = next_unheld(_rows(), held=set(), completed=set(state["completed"]))
    assert nxt is not None
    assert nxt["ticker"] == "BBB_US_EQ"


def test_explore_one_writes_the_timing_record(tmp_path: Path):
    def fetch(_instrument: dict) -> list:
        return [{"title": "10-K", "url": "https://example.test/10k"}]

    payload = explore_one(
        tmp_path,
        fetch=fetch,
        instruments=_rows(),
        held=set(),
    )
    assert payload["action"] == "ran"
    assert payload["t212_ticker"] == "AAA_US_EQ"
    assert "seconds" in payload
    state_path = tmp_path / "catalogue_explorer.json"
    assert state_path.exists()
    again = explore_one(tmp_path, fetch=fetch, instruments=_rows(), held=set())
    assert again["t212_ticker"] == "BBB_US_EQ"


def test_buy_screen_hit_is_handed_off_before_the_next_name(tmp_path: Path):
    ingested: list[str] = []

    def filings(_instrument: dict) -> list:
        return [{"title": "10-K", "url": "https://example.test/10k"}]

    def screen(instrument: dict) -> dict:
        fits = instrument["ticker"] == "AAA_US_EQ"
        return {"signal": "buy" if fits else "hold", "fits": fits}

    def ingest(instrument: dict, _screen: dict, root: Path) -> dict:
        ingested.append(instrument["ticker"])
        target = root / "catalogue_explorer" / "research" / "AAA" / "sources"
        target.mkdir(parents=True, exist_ok=True)
        (target / "screening_snapshot.json").write_text("{}", encoding="utf-8")
        return {
            "financial_years": 4,
            "filings_summary": {
                "total": 2,
                "with_body": 2,
                "period_coverage": {
                    "annual": {"total": 1, "with_body": 1},
                    "interim": {"total": 1, "with_body": 1},
                },
            },
            "snapshot_path": str(target / "screening_snapshot.json"),
        }

    def walk(instrument: dict) -> dict:
        return default_walk(
            instrument,
            library_root=tmp_path,
            filings_fetch=filings,
            screen=screen,
        )

    first = explore_one(tmp_path, fetch=walk, instruments=_rows(), held=set())
    assert first["t212_ticker"] == "AAA_US_EQ"
    assert first["screen"]["signal"] == "buy"
    assert first["screen"]["seconds"] >= 0
    assert first["signal"] == "buy"
    assert first["screen_seconds"] == first["screen"]["seconds"]
    assert first["venue"] == "US"
    assert first["outcome"] == "saved"
    assert first["handoff"]["status"] == "pending"
    assert first["handoff_saved"] is True
    assert "full_ingest" not in first
    assert ingested == []
    saved = (tmp_path / "catalogue_explorer.json").read_text(encoding="utf-8")
    assert "pending" in saved

    second = explore_one(tmp_path, fetch=walk, instruments=_rows(), held=set())
    assert second["t212_ticker"] == "BBB_US_EQ"
    assert second["screen"]["signal"] == "hold"
    assert "handoff" not in second
    assert ingested == []

    done = run_one_handoff(tmp_path, ingest=ingest)
    assert done["action"] == "ran"
    assert done["t212_ticker"] == "AAA_US_EQ"
    assert done["status"] == "done"
    assert done["ingest"]["financial_years"] == 4
    assert ingested == ["AAA_US_EQ"]
    idle = run_one_handoff(tmp_path, ingest=ingest)
    assert idle["action"] == "idle"
    assert ingested == ["AAA_US_EQ"]


def test_ops_finding_is_info_and_not_auto_fixable(tmp_path: Path):
    missing = check_catalogue_explorer(state_path=tmp_path / "missing.json")
    assert len(missing) == 1
    assert missing[0].title == "Catalogue explorer"
    assert missing[0].severity == "info"
    assert missing[0].auto_fixable is False
    assert "has not started" in missing[0].summary

    path = tmp_path / "catalogue_explorer.json"
    path.write_text(
        '{"completed": ["AAA_US_EQ"], "last": {"t212_ticker": "AAA_US_EQ", '
        '"venue": "US", "seconds": 12.5, "outcome": "saved"}}',
        encoding="utf-8",
    )
    found = check_catalogue_explorer(state_path=path)
    assert found[0].auto_fixable is False
    assert "12.5" in found[0].summary
    assert "AAA_US_EQ" in found[0].summary
    assert "one at a time" in finding_summary(
        {
            "completed": ["AAA_US_EQ"],
            "last": {"t212_ticker": "AAA_US_EQ", "venue": "US", "seconds": 1, "outcome": "saved"},
        }
    )
    assert found[0].category == "ingest"
    assert "Screened 1" in found[0].summary
    assert "Buys handed off 0" in found[0].summary
    assert "Skips not recorded yet" in found[0].summary


def test_unreadable_state_is_left_in_place(tmp_path: Path):
    path = tmp_path / "catalogue_explorer.json"
    path.write_text("{not json", encoding="utf-8")
    found = check_catalogue_explorer(state_path=path)
    assert found[0].title == "Catalogue explorer state unreadable"
    assert found[0].severity == "warn"
    assert found[0].auto_fixable is False
    assert path.read_text(encoding="utf-8") == "{not json"
    with pytest.raises(CatalogueStateUnreadable):
        explore_one(tmp_path, instruments=_rows(), held=set(), fetch=lambda _row: {})
    assert path.read_text(encoding="utf-8") == "{not json"


def test_new_row_keeps_screen_seconds_and_signal(tmp_path: Path):
    state: dict = {"completed": [], "runs": []}

    def fetch(_instrument: dict) -> dict:
        return {
            "filings": [{"title": "10-K"}],
            "screen": {"signal": "strong_buy", "fits": True, "seconds": 3.25},
        }

    record = complete_one(
        state,
        {"ticker": "AAA_US_EQ", "type": "STOCK", "isin": "US1", "shortName": "Aaa"},
        fetch=fetch,
    )
    assert record["t212_ticker"] == "AAA_US_EQ"
    assert record["venue"] == "US"
    assert record["seconds"] >= 0
    assert record["screen_seconds"] == 3.25
    assert record["signal"] == "strong_buy"
    assert record["outcome"] == "saved"
    assert state["totals"]["signals"]["strong_buy"] == 1
    assert state["totals"]["screened"] == 1
    assert state["handoffs"][0]["status"] == "pending"


def test_screen_reload_keeps_a_finished_handoff(tmp_path: Path):
    (tmp_path / "catalogue_explorer.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "cursor_epoch": CURSOR_EPOCH,
                "completed": ["OLD_US_EQ"],
                "runs": [],
                "handoffs": [
                    {
                        "t212_ticker": "OLD_US_EQ",
                        "signal": "buy",
                        "status": "pending",
                        "name": "Old",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    def fetch(instrument: dict) -> dict:
        del instrument
        run_one_handoff(
            tmp_path,
            ingest=lambda *_args: {"financial_years": 1, "filings_summary": {}},
        )
        return {"filings": [], "screen": {"signal": "hold", "fits": False, "seconds": 1.5}}

    payload = explore_one(tmp_path, fetch=fetch, instruments=_rows(), held={"DE1"})
    saved = json.loads((tmp_path / "catalogue_explorer.json").read_text(encoding="utf-8"))
    assert payload["t212_ticker"] == "AAA_US_EQ"
    assert payload["signal"] == "hold"
    assert payload["screen_seconds"] == 1.5
    assert "AAA_US_EQ" in saved["completed"]
    old = next(row for row in saved["handoffs"] if row["t212_ticker"] == "OLD_US_EQ")
    assert old["status"] == "done"
    assert saved["skipped_held"] == count_skipped_held(_rows(), {"DE1"}) == 1


def test_handoff_reload_keeps_a_screen_saved_during_the_ingest(tmp_path: Path):
    (tmp_path / "catalogue_explorer.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "cursor_epoch": CURSOR_EPOCH,
                "completed": ["AAA_US_EQ"],
                "runs": [],
                "handoffs": [
                    {
                        "t212_ticker": "AAA_US_EQ",
                        "yahoo": "AAA",
                        "signal": "buy",
                        "status": "pending",
                        "name": "Aaa",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    def ingest(instrument: dict, _screen: dict, root: Path) -> dict:
        del instrument, root

        def filings(_row: dict) -> list:
            return [{"title": "10-K"}]

        explore_one(
            tmp_path,
            fetch=lambda row: default_walk(
                row,
                filings_fetch=filings,
                screen=lambda _row: {
                    "signal": "hold",
                    "fits": False,
                },
            ),
            instruments=_rows(),
            held=set(),
        )
        return {"financial_years": 2, "filings_summary": {"with_body": 1}}

    done = run_one_handoff(tmp_path, ingest=ingest)
    saved = json.loads((tmp_path / "catalogue_explorer.json").read_text(encoding="utf-8"))
    assert done["status"] == "done"
    assert done["t212_ticker"] == "AAA_US_EQ"
    assert "BBB_US_EQ" in saved["completed"]
    assert saved["handoffs"][0]["status"] == "done"


def test_wrong_symbol_cursor_is_dropped_and_the_walk_starts_again(tmp_path: Path):
    (tmp_path / "catalogue_explorer.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "completed": ["CGBD_US_EQ", "CCC_US_EQ"],
                "runs": [
                    {
                        "t212_ticker": "CGBD_US_EQ",
                        "at": "2026-11-22T18:00:00+00:00",
                        "signal": "insufficient_data",
                    }
                ],
                "handoffs": [
                    {
                        "t212_ticker": "CCC_US_EQ",
                        "status": "pending",
                        "signal": "buy",
                        "name": "London namesake",
                    }
                ],
                "last": {
                    "t212_ticker": "CCC_US_EQ",
                    "at": "2026-11-22T21:00:00+00:00",
                    "signal": "buy",
                },
                "totals": {
                    "screened": 2,
                    "signals": {"insufficient_data": 1, "buy": 1},
                    "signals_n": 2,
                    "screen_seconds_sum": 10.0,
                    "screen_seconds_n": 2,
                    "outcomes": {"saved": 2},
                },
            }
        ),
        encoding="utf-8",
    )

    payload = explore_one(
        tmp_path,
        fetch=lambda _row: {
            "filings": [],
            "screen": {"signal": "hold", "fits": False, "seconds": 0.2},
        },
        instruments=_rows(),
        held=set(),
    )
    saved = json.loads((tmp_path / "catalogue_explorer.json").read_text(encoding="utf-8"))
    assert payload["t212_ticker"] == "AAA_US_EQ"
    assert payload["screen"]["signal"] == "hold"
    assert saved["cursor_epoch"] == CURSOR_EPOCH
    assert saved["completed"] == ["AAA_US_EQ"]
    assert saved["handoffs"] == []
    assert "CGBD_US_EQ" not in saved["completed"]
    assert "wrong Yahoo symbol" in saved["cursor_reset_reason"]


def test_pre_reset_buy_is_not_ingested(tmp_path: Path):
    ingested: list[str] = []

    def ingest(instrument: dict, _screen: dict, root: Path) -> dict:
        del root
        ingested.append(str(instrument.get("ticker")))
        return {"financial_years": 1, "filings_summary": {}}

    (tmp_path / "catalogue_explorer.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "completed": ["CCC_US_EQ"],
                "handoffs": [
                    {
                        "t212_ticker": "CCC_US_EQ",
                        "status": "pending",
                        "signal": "buy",
                        "name": "London namesake",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    result = run_one_handoff(tmp_path, ingest=ingest)
    saved = json.loads((tmp_path / "catalogue_explorer.json").read_text(encoding="utf-8"))
    assert result["action"] == "idle"
    assert ingested == []
    assert saved["handoffs"] == []
    assert saved["cursor_epoch"] == CURSOR_EPOCH
    assert saved["completed"] == []


def test_newer_epoch_is_not_unioned_with_the_wrong_symbol_cursor():
    old = {
        "completed": ["CGBD_US_EQ", "AAA_US_EQ"],
        "handoffs": [{"t212_ticker": "CCC_US_EQ", "status": "pending", "signal": "buy"}],
        "runs": [
            {
                "t212_ticker": "CGBD_US_EQ",
                "at": "2026-11-22T18:00:00+00:00",
                "signal": "insufficient_data",
            }
        ],
        "last": {"t212_ticker": "AAA_US_EQ", "at": "2026-11-22T21:00:00+00:00"},
        "updated_at": "2026-11-22T21:36:00+00:00",
        "totals": {
            "screened": 2,
            "signals": {"buy": 1, "insufficient_data": 1},
            "signals_n": 2,
            "screen_seconds_sum": 4.0,
            "screen_seconds_n": 2,
            "outcomes": {"saved": 2},
        },
    }
    restarted = {
        "cursor_epoch": CURSOR_EPOCH,
        "cursor_reset_reason": "Rescreen US, Xetra, and LSE.",
        "completed": ["BBB_US_EQ"],
        "handoffs": [],
        "runs": [
            {
                "t212_ticker": "BBB_US_EQ",
                "at": "2026-11-22T22:05:00+00:00",
                "signal": "hold",
            }
        ],
        "last": {"t212_ticker": "BBB_US_EQ", "at": "2026-11-22T22:05:00+00:00"},
        "updated_at": "2026-11-22T22:05:00+00:00",
        "totals": {
            "screened": 1,
            "signals": {"hold": 1},
            "signals_n": 1,
            "screen_seconds_sum": 1.0,
            "screen_seconds_n": 1,
            "outcomes": {"miss": 1},
        },
    }
    merged = merge_states(old, restarted)
    assert merged["cursor_epoch"] == CURSOR_EPOCH
    assert merged["completed"] == ["BBB_US_EQ"]
    assert merged["handoffs"] == []
    assert merged["last"]["t212_ticker"] == "BBB_US_EQ"
    assert merged["totals"]["signals"] == {"hold": 1}
    again = merge_states(
        restarted,
        {
            "cursor_epoch": CURSOR_EPOCH,
            "completed": ["BBB_US_EQ", "ZZZd_EQ"],
            "handoffs": [{"t212_ticker": "BBB_US_EQ", "status": "pending", "signal": "buy"}],
            "updated_at": "2026-11-22T22:10:00+00:00",
        },
    )
    assert again["completed"] == ["BBB_US_EQ", "ZZZD_EQ"]
    assert again["handoffs"][0]["t212_ticker"] == "BBB_US_EQ"


def test_merge_keeps_the_cursor_and_a_finished_ingest():
    base = {
        "completed": ["AAA_US_EQ"],
        "runs": [{"t212_ticker": "AAA_US_EQ", "at": "2026-11-21T00:00:00+00:00"}],
        "handoffs": [
            {
                "t212_ticker": "AAA_US_EQ",
                "status": "done",
                "signal": "buy",
                "ingest": {"seconds": 9},
            }
        ],
        "last": {"t212_ticker": "AAA_US_EQ", "at": "2026-11-21T00:00:00+00:00", "seconds": 1},
        "updated_at": "2026-11-21T00:01:00+00:00",
        "skipped_held": 4,
        "totals": {
            "screened": 1,
            "signals": {"buy": 1},
            "signals_n": 1,
            "screen_seconds_sum": 1.0,
            "screen_seconds_n": 1,
            "outcomes": {"saved": 1},
        },
    }
    incoming = {
        "completed": ["AAA_US_EQ", "BBB_US_EQ"],
        "runs": [
            {"t212_ticker": "AAA_US_EQ", "at": "2026-11-21T00:00:00+00:00"},
            {
                "t212_ticker": "BBB_US_EQ",
                "at": "2026-11-21T00:02:00+00:00",
                "signal": "hold",
                "screen_seconds": 2.0,
                "outcome": "miss",
                "seconds": 2.5,
                "venue": "US",
            },
        ],
        "handoffs": [
            {"t212_ticker": "AAA_US_EQ", "status": "pending", "signal": "buy"},
            {"t212_ticker": "BBB_US_EQ", "status": "pending", "signal": "hold"},
        ],
        "last": {
            "t212_ticker": "BBB_US_EQ",
            "at": "2026-11-21T00:02:00+00:00",
            "seconds": 2.5,
            "signal": "hold",
        },
        "updated_at": "2026-11-21T00:02:00+00:00",
        "skipped_held": 5,
    }
    merged = merge_states(base, incoming)
    assert merged["completed"] == ["AAA_US_EQ", "BBB_US_EQ"]
    statuses = {row["t212_ticker"]: row["status"] for row in merged["handoffs"]}
    assert statuses == {"AAA_US_EQ": "done", "BBB_US_EQ": "pending"}
    assert merged["handoffs"][0]["ingest"]["seconds"] == 9
    assert merged["last"]["t212_ticker"] == "BBB_US_EQ"
    assert merged["skipped_held"] == 5
    assert merged["totals"]["signals"]["buy"] == 1
    assert merged["totals"]["signals"]["hold"] == 1
    assert merged["totals"]["screened"] == 2
    assert merged["totals"]["screen_seconds_n"] == 2
    assert merged["totals"]["screen_seconds_sum"] == 3.0


def test_monitor_quotes_screened_names_signals_and_skips():
    summary = finding_summary(
        {
            "completed": ["AAA_US_EQ", "BBB_US_EQ"],
            "last": {
                "t212_ticker": "BBB_US_EQ",
                "venue": "US",
                "seconds": 10.0,
                "screen_seconds": 9.5,
                "signal": "buy",
                "outcome": "saved",
            },
            "runs": [
                {
                    "t212_ticker": "AAA_US_EQ",
                    "at": "t1",
                    "signal": "hold",
                    "screen_seconds": 4.0,
                    "outcome": "miss",
                },
                {
                    "t212_ticker": "BBB_US_EQ",
                    "at": "t2",
                    "signal": "buy",
                    "screen_seconds": 9.5,
                    "outcome": "saved",
                },
            ],
            "handoffs": [
                {"t212_ticker": "BBB_US_EQ", "status": "done", "signal": "buy"},
            ],
            "skipped_held": 12,
            "totals": {
                "screened": 2,
                "signals": {"hold": 1, "buy": 1},
                "signals_n": 2,
                "screen_seconds_sum": 13.5,
                "screen_seconds_n": 2,
                "outcomes": {"miss": 1, "saved": 1},
            },
        }
    )
    assert "Screened 2 catalogue names" in summary
    assert "BBB_US_EQ" in summary
    assert "10.0" in summary
    assert "screen 9.5s" in summary
    assert "signal buy" in summary
    assert "Seconds per screen 6.75 over 2" in summary
    assert "Signals: buy 1, hold 1" in summary
    assert "Buys handed off 1, ingested 1" in summary
    assert "Skips 12" in summary


def test_buy_tier_rows_are_buy_and_strong_buy_short_of_parity():
    state = {
        "handoffs": [
            {"t212_ticker": "HOLD_US_EQ", "signal": "hold", "status": "pending"},
            {"t212_ticker": "SELL_US_EQ", "signal": "sell", "status": "pending"},
            {
                "t212_ticker": "DONE_US_EQ",
                "signal": "buy",
                "status": "done",
                "ingest": {
                    "filings_summary": {
                        "total": 4,
                        "with_body": 4,
                        "period_coverage": {
                            "annual": {"total": 2, "with_body": 2},
                            "interim": {"total": 2, "with_body": 2},
                        },
                    }
                },
            },
            {
                "t212_ticker": "ASIDE_US_EQ",
                "signal": "buy",
                "status": "done",
                "set_aside": {"reason": "no_filing_source_us_otc"},
            },
            {"t212_ticker": "BBB_US_EQ", "signal": "strong_buy", "status": "done"},
            {"t212_ticker": "AAA_US_EQ", "signal": "buy", "status": "pending"},
        ]
    }
    from value_investor.catalogue_explorer import (
        catalogue_all_bodies_parity,
        catalogue_key_bodies_parity,
    )

    assert catalogue_all_bodies_parity({"total": 4, "with_body": 4}) is True
    assert catalogue_key_bodies_parity(
        {
            "total": 2,
            "with_body": 2,
            "period_coverage": {"annual": {"total": 1, "with_body": 1}},
        }
    )
    assert not catalogue_key_bodies_parity({"total": 4, "with_body": 4})
    assert [row["t212_ticker"] for row in catalogue_buy_tier_rows(state)] == [
        "AAA_US_EQ",
        "BBB_US_EQ",
    ]


def test_buy_tier_work_stays_on_the_handoff_and_does_not_open_a_book(tmp_path: Path):
    from value_investor.catalogue_explorer import save_state

    save_state(
        {
            "schema_version": 1,
            "cursor_epoch": CURSOR_EPOCH,
            "handoffs": [
                {
                    "t212_ticker": "AAA_US_EQ",
                    "signal": "strong_buy",
                    "status": "pending",
                    "name": "Aaa",
                },
                {
                    "t212_ticker": "HOLD_US_EQ",
                    "signal": "hold",
                    "status": "pending",
                    "name": "Hold",
                },
            ],
        },
        tmp_path,
    )

    def ingest(instrument: dict, screen: dict, root: Path) -> dict:
        del instrument, root
        assert screen["signal"] == "strong_buy"
        return {
            "filings_summary": {
                "total": 4,
                "with_body": 2,
                "annual": 2,
                "interim": 2,
                "period_coverage": {
                    "annual": {"total": 2, "with_body": 2},
                    "interim": {"total": 2, "with_body": 0},
                },
            }
        }

    first = work_catalogue_buy_toward_parity(tmp_path, "AAA_US_EQ", ingest=ingest)
    assert first["action"] == "ran"
    assert first["improved"] == 1
    assert first["filing_parity"] is False
    assert not (tmp_path / "policy.json").exists()
    assert not (tmp_path / "markets").exists()
    saved = json.loads((tmp_path / "catalogue_explorer.json").read_text(encoding="utf-8"))
    row = next(item for item in saved["handoffs"] if item["t212_ticker"] == "AAA_US_EQ")
    assert row["status"] == "done"
    assert row["ingest"]["filings_summary"]["with_body"] == 2

    def deepen(instrument: dict, screen: dict, root: Path) -> dict:
        del instrument, screen, root
        return {
            "filings_summary": {
                "total": 4,
                "with_body": 4,
                "annual": 2,
                "interim": 2,
                "period_coverage": {
                    "annual": {"total": 2, "with_body": 2},
                    "interim": {"total": 2, "with_body": 2},
                },
            }
        }

    second = work_catalogue_buy_toward_parity(tmp_path, "AAA_US_EQ", ingest=deepen)
    assert second["filing_parity"] is True
    assert second["improved"] == 1
    held = work_catalogue_buy_toward_parity(
        tmp_path,
        "HOLD_US_EQ",
        ingest=lambda *_args: (_ for _ in ()).throw(AssertionError("opened a hold")),
    )
    assert held["reason"] == "not_buy_tier"


def _catalogue_rows() -> list[dict]:
    return [
        {"ticker": "HOLDY_US_EQ", "type": "STOCK", "isin": "US0000000001", "shortName": "HOLDY"},
        {
            "ticker": "AAGIY_US_EQ",
            "type": "STOCK",
            "isin": "US0013172053",
            "shortName": "AAGIY",
            "name": "AIA",
        },
        {
            "ticker": "FSZ_CA_EQ",
            "type": "STOCK",
            "isin": "CA31660A1030",
            "shortName": "FSZ",
            "name": "Fiera",
        },
    ]


def test_new_venues_follow_the_three_and_use_the_quote_market():
    from value_investor.catalogue_explorer import _VENUE_QUOTE_MARKET
    from value_investor.fetch import normalize_yahoo_ticker

    assert yahoo_ticker("FSZ_CA_EQ") == "FSZ.TO"
    assert yahoo_ticker("FSZ_CA_EQ", canada_board="V") == "FSZ.V"
    assert yahoo_ticker("BBDB_CA_EQ", "BBD/B") == "BBD-B.TO"
    assert yahoo_ticker("FLUIes_EQ", "FDR") == "FDR.MC"
    assert yahoo_ticker("VASTB_BB_EQ") == "VASTB.BR"
    assert yahoo_ticker("EXM_BE_EQ") == "EXM.BR"
    assert yahoo_ticker("SUp_EQ") == "SU.PA"
    assert yahoo_ticker("NESNs_EQ") == "NESN.SW"
    assert yahoo_ticker("JMT_PT_EQ") == "JMT.LS"
    assert yahoo_ticker("SWUT_AT_EQ") == "SWUT.VI"
    assert yahoo_ticker("ABNa_EQ") == "ABN.AS"
    assert _VENUE_QUOTE_MARKET["BB"] == "bel20"
    assert _VENUE_QUOTE_MARKET["CA"] == "tsx60"
    assert normalize_yahoo_ticker("ABC.V", "tsx60") == "ABC.V"
    assert normalize_yahoo_ticker("FSZ.TO", "tsx60") == "FSZ.TO"
    nxt = next_unheld(
        _rows() + [{"ticker": "FSZ_CA_EQ", "type": "STOCK", "isin": "CA1", "shortName": "FSZ"}],
        held={"US1", "US2", "DE1", "GB1"},
        completed=set(),
    )
    assert nxt is not None
    assert nxt["ticker"] == "FSZ_CA_EQ"


def test_xetra_foreign_line_screens_the_home_symbol(monkeypatch, tmp_path: Path):
    seen: list[tuple[str, str | None]] = []

    def post(url: str, body: list) -> bytes:
        del url
        assert body[0]["idValue"] == "FI4000297767"
        payload = [
            {
                "data": [
                    {
                        "ticker": "NDA-FI",
                        "exchCode": "FH",
                        "marketSector": "Equity",
                        "securityType2": "Common Stock",
                    }
                ]
            }
        ]
        return json.dumps(payload).encode()

    def fail_get(url: str) -> bytes:
        raise AssertionError(f"GLEIF was not needed for {url}")

    def fake_metrics(ticker: str, name: str | None = None, market: str | None = None):
        del name
        seen.append((ticker, market))

        class Metrics:
            def to_dict(self) -> dict:
                return {"ticker": ticker}

        return Metrics()

    monkeypatch.setattr("value_investor.catalogue_home_listing._default_post", post)
    monkeypatch.setattr("value_investor.catalogue_home_listing._default_get", fail_get)
    monkeypatch.setattr("value_investor.fetch.fetch_company_metrics", fake_metrics)
    foreign = default_walk(
        {
            "ticker": "04Qd_EQ",
            "type": "STOCK",
            "isin": "FI4000297767",
            "shortName": "04Q",
            "name": "Nordea Bank",
        },
        library_root=tmp_path,
        filings_fetch=lambda _row: [],
    )
    assert seen == [("NDA-FI.HE", "euro_depth")]
    assert foreign["home_listing"]["basis"] == "isin"
    assert foreign["home_listing"]["home_yahoo"] == "NDA-FI.HE"
    assert foreign["home_listing"]["quoted_yahoo"] == "04Q.DE"
    seen.clear()
    calls: list[str] = []

    def post_unused(url: str, body: list) -> bytes:
        del url, body
        calls.append("post")
        return b"[{}]"

    monkeypatch.setattr("value_investor.catalogue_home_listing._default_post", post_unused)
    home = default_walk(
        {
            "ticker": "BAYNd_EQ",
            "type": "STOCK",
            "isin": "DE000BAY0017",
            "shortName": "BAYN",
            "name": "Bayer",
        },
        library_root=tmp_path,
        filings_fetch=lambda _row: [],
    )
    assert seen == [("BAYN.DE", "dax")]
    assert calls == []
    assert home["home_listing"]["resolved"] is False


def test_rescreen_picks_up_a_resolved_adr_and_leaves_a_scored_row(monkeypatch, tmp_path: Path):
    from value_investor.catalogue_explorer import save_state

    save_state(
        {
            "schema_version": 1,
            "cursor_epoch": CURSOR_EPOCH,
            "completed": ["HOLDY_US_EQ", "AAGIY_US_EQ"],
            "runs": [],
            "handoffs": [],
            "totals": {
                "screened": 2,
                "signals": {"hold": 1, "insufficient_data": 1},
                "signals_n": 2,
                "screen_seconds_sum": 2.0,
                "screen_seconds_n": 2,
                "outcomes": {"miss": 2},
            },
        },
        tmp_path,
    )
    names = tmp_path / "catalogue_explorer" / "names"
    names.mkdir(parents=True)
    (names / "HOLDY_US_EQ.json").write_text(
        json.dumps(
            {
                "t212_ticker": "HOLDY_US_EQ",
                "signal": "hold",
                "screen_seconds": 1.0,
                "outcome": "miss",
                "rows": 1,
                "isin": "US0000000001",
            }
        ),
        encoding="utf-8",
    )
    (names / "AAGIY_US_EQ.json").write_text(
        json.dumps(
            {
                "t212_ticker": "AAGIY_US_EQ",
                "signal": "insufficient_data",
                "screen_seconds": 1.0,
                "outcome": "miss",
                "rows": 0,
                "isin": "US0013172053",
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "catalogue_home_listings.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "rows": {
                    "AAGIY_US_EQ": {
                        "t212_ticker": "AAGIY_US_EQ",
                        "second_listing": True,
                        "resolved": True,
                        "basis": "lei",
                        "home_yahoo": "1299.HK",
                        "quoted_yahoo": "AAGIY",
                        "isin": "US0013172053",
                    },
                    "HOLDY_US_EQ": {
                        "t212_ticker": "HOLDY_US_EQ",
                        "second_listing": True,
                        "resolved": True,
                        "basis": "lei",
                        "home_yahoo": "0005.HK",
                        "quoted_yahoo": "HOLDY",
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    seen: list[str] = []

    def fake_metrics(ticker: str, name: str | None = None, market: str | None = None):
        del name, market
        seen.append(ticker)

        class Metrics:
            def to_dict(self) -> dict:
                return {"ticker": ticker}

        return Metrics()

    monkeypatch.setattr("value_investor.fetch.fetch_company_metrics", fake_metrics)
    monkeypatch.setattr(
        "value_investor.catalogue_explorer.screen_metrics_row",
        lambda _row: {"signal": "insufficient_data", "fits": False},
    )
    monkeypatch.setattr("value_investor.catalogue_explorer.default_fetch", lambda _row: [])
    payload = explore_one(tmp_path, instruments=_catalogue_rows(), held=set())
    assert payload["t212_ticker"] == "AAGIY_US_EQ"
    assert payload["rescreen"] is True
    assert seen == ["1299.HK"]
    assert payload["home_yahoo"] == "1299.HK"
    assert payload["yahoo"] == "AAGIY"
    saved = json.loads((tmp_path / "catalogue_explorer.json").read_text(encoding="utf-8"))
    assert "AAGIY_US_EQ" in saved["completed"]
    assert "HOLDY_US_EQ" in saved["completed"]
    assert "HOLDY_US_EQ" in saved["home_rescreen_done"]
    assert saved["totals"]["signals"]["insufficient_data"] == 1
    assert saved["totals"]["screened"] == 2


def test_uppercased_xetra_cursor_rescreens_the_home_line(monkeypatch, tmp_path: Path):
    from value_investor.catalogue_explorer import save_state

    save_state(
        {
            "schema_version": 1,
            "cursor_epoch": CURSOR_EPOCH,
            "completed": ["04QD_EQ"],
            "runs": [],
            "handoffs": [],
            "totals": {
                "screened": 1,
                "signals": {"insufficient_data": 1},
                "signals_n": 1,
                "screen_seconds_sum": 1.0,
                "screen_seconds_n": 1,
                "outcomes": {"miss": 1},
            },
        },
        tmp_path,
    )
    names = tmp_path / "catalogue_explorer" / "names"
    names.mkdir(parents=True)
    (names / "04Qd_EQ.json").write_text(
        json.dumps(
            {
                "t212_ticker": "04Qd_EQ",
                "signal": "insufficient_data",
                "screen_seconds": 1.0,
                "outcome": "miss",
                "rows": 0,
                "isin": "FI4000297767",
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "catalogue_home_listings.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "rows": {
                    "04QD_EQ": {
                        "t212_ticker": "04QD_EQ",
                        "second_listing": True,
                        "resolved": True,
                        "basis": "isin",
                        "home_yahoo": "NDA-FI.HE",
                        "quoted_yahoo": "04Q.DE",
                        "isin": "FI4000297767",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    seen: list[tuple[str, str | None]] = []

    def fake_metrics(ticker: str, name: str | None = None, market: str | None = None):
        del name
        seen.append((ticker, market))

        class Metrics:
            def to_dict(self) -> dict:
                return {"ticker": ticker}

        return Metrics()

    monkeypatch.setattr("value_investor.fetch.fetch_company_metrics", fake_metrics)
    monkeypatch.setattr(
        "value_investor.catalogue_explorer.screen_metrics_row",
        lambda _row: {"signal": "insufficient_data", "fits": False},
    )
    monkeypatch.setattr("value_investor.catalogue_explorer.default_fetch", lambda _row: [])
    payload = explore_one(
        tmp_path,
        instruments=[
            {
                "ticker": "04Qd_EQ",
                "type": "STOCK",
                "isin": "FI4000297767",
                "shortName": "04Q",
                "name": "Nordea Bank",
            }
        ],
        held=set(),
    )
    assert payload["t212_ticker"] == "04Qd_EQ"
    assert payload["rescreen"] is True
    assert seen == [("NDA-FI.HE", "euro_depth")]
    summary = finding_summary({"completed": ["04QD_EQ", "AAA_US_EQ"]})
    assert "DE 1" in summary
    assert "US 1" in summary
    assert "other" not in summary


def test_foreign_issuer_partial_bodies_complete_on_key_annual_and_interim():
    from value_investor.catalogue_explorer import (
        catalogue_all_bodies_parity,
        catalogue_key_bodies_parity,
    )

    summary = {
        "total": 31,
        "with_body": 16,
        "period_coverage": {
            "annual": {"total": 2, "with_body": 2},
            "interim": {"total": 29, "with_body": 14},
        },
    }
    assert catalogue_key_bodies_parity(summary)
    assert not catalogue_all_bodies_parity(summary)


def test_old_annual_only_stays_open_under_key_bodies_until_n295():
    from value_investor.catalogue_explorer import catalogue_key_bodies_parity

    summary = {
        "total": 1,
        "with_body": 1,
        "period_coverage": {"annual": {"total": 1, "with_body": 1}},
    }
    assert catalogue_key_bodies_parity(summary)


def test_zero_source_us_otc_set_aside_not_second_listing():
    from value_investor.catalogue_explorer import (
        classify_catalogue_set_aside_reason,
        refresh_catalogue_handoff_fields,
    )

    row = {
        "t212_ticker": "ABBB_US_EQ",
        "yahoo": "ABBB",
        "isin": "US1234567890",
        "signal": "buy",
        "status": "done",
    }
    summary = {"total": 0, "with_body": 0, "period_coverage": {}}
    assert classify_catalogue_set_aside_reason(row, summary) == "no_filing_source_us_otc"
    refresh_catalogue_handoff_fields(row)
    assert row["set_aside"]["reason"] == "no_filing_source_us_otc"


def test_us_adr_zero_filings_await_home_not_set_aside():
    from value_investor.catalogue_explorer import (
        catalogue_awaiting_home_listing,
        classify_catalogue_set_aside_reason,
        refresh_catalogue_handoff_fields,
    )

    row = {
        "t212_ticker": "AACAY_US_EQ",
        "yahoo": "AACAY",
        "isin": "CA1234567890",
        "signal": "buy",
        "status": "done",
    }
    summary = {"total": 0, "with_body": 0}
    assert catalogue_awaiting_home_listing(row, summary)
    assert classify_catalogue_set_aside_reason(row, summary) is None
    refresh_catalogue_handoff_fields(row)
    assert row.get("set_aside") is None
    assert row["filing_hold"]["reason"] == "awaiting_home_listing"


def test_second_listing_flag_blocks_set_aside():
    from value_investor.catalogue_explorer import classify_catalogue_set_aside_reason

    row = {
        "t212_ticker": "HUB_DE_EQ",
        "yahoo": "HUBS",
        "isin": "US1234567890",
        "signal": "buy",
        "status": "done",
    }
    summary = {"total": 0, "with_body": 0}
    assert classify_catalogue_set_aside_reason(row, summary) is None


def test_no_improve_passes_set_aside_and_reopen_on_parity():
    from value_investor.catalogue_explorer import (
        SET_ASIDE_NO_IMPROVE_PASSES,
        refresh_catalogue_handoff_fields,
        update_catalogue_handoff_after_ingest,
    )

    stuck_summary = {
        "total": 5,
        "with_body": 2,
        "period_coverage": {
            "annual": {"total": 2, "with_body": 0},
            "interim": {"total": 3, "with_body": 2},
        },
    }
    row = {
        "t212_ticker": "STUCK_US_EQ",
        "yahoo": "STUCK",
        "signal": "buy",
        "status": "done",
        "ingest_no_improve_passes": SET_ASIDE_NO_IMPROVE_PASSES,
        "ingest": {"filings_summary": stuck_summary},
    }
    refresh_catalogue_handoff_fields(row)
    assert row["set_aside"]["reason"] == "no_body_after_n_passes"

    complete = {
        "total": 5,
        "with_body": 4,
        "period_coverage": {
            "annual": {"total": 2, "with_body": 2},
            "interim": {"total": 3, "with_body": 2},
        },
    }
    update_catalogue_handoff_after_ingest(
        row,
        before_summary=stuck_summary,
        after_summary=complete,
        improved=2,
    )
    assert row["filing_parity"] is True
    assert "set_aside" not in row


def test_parity_rollups_are_mutually_exclusive():
    from value_investor.catalogue_explorer import catalogue_parity_rollups

    rollups = catalogue_parity_rollups(
        {
            "handoffs": [
                {
                    "t212_ticker": "OK_US_EQ",
                    "signal": "buy",
                    "status": "done",
                    "ingest": {
                        "filings_summary": {
                            "total": 2,
                            "with_body": 2,
                            "period_coverage": {
                                "annual": {"total": 1, "with_body": 1},
                                "interim": {"total": 1, "with_body": 1},
                            },
                        }
                    },
                },
                {
                    "t212_ticker": "ADR_US_EQ",
                    "yahoo": "AACAY",
                    "isin": "CA1234567890",
                    "signal": "buy",
                    "status": "done",
                    "ingest": {"filings_summary": {"total": 0, "with_body": 0}},
                },
                {
                    "t212_ticker": "ABBB_US_EQ",
                    "yahoo": "ABBB",
                    "isin": "US1234567890",
                    "signal": "buy",
                    "status": "done",
                    "ingest": {"filings_summary": {"total": 0, "with_body": 0}},
                    "set_aside": {"reason": "no_filing_source_us_otc"},
                },
                {"t212_ticker": "OPEN_US_EQ", "signal": "buy", "status": "pending"},
            ]
        }
    )
    assert rollups["buy_tier"] == 4
    total = (
        rollups["at_parity"]
        + rollups["awaiting_home_listing"]
        + rollups["set_aside"]
        + rollups["open_fillable"]
    )
    assert total == rollups["buy_tier"]


def test_finding_summary_includes_parity_rollups():
    text = finding_summary(
        {
            "completed": [],
            "handoffs": [
                {
                    "t212_ticker": "OK_US_EQ",
                    "signal": "buy",
                    "status": "done",
                    "ingest": {
                        "filings_summary": {
                            "total": 2,
                            "with_body": 2,
                            "period_coverage": {
                                "annual": {"total": 1, "with_body": 1},
                                "interim": {"total": 1, "with_body": 1},
                            },
                        }
                    },
                },
                {
                    "t212_ticker": "ADR_US_EQ",
                    "yahoo": "AACAY",
                    "isin": "CA1234567890",
                    "signal": "strong_buy",
                    "status": "done",
                    "ingest": {"filings_summary": {"total": 0, "with_body": 0}},
                },
            ],
            "skipped_held": 0,
        }
    )
    assert "Catalogue filing:" in text
    assert "awaiting home listing" in text


def test_rolling_rescreen_prefers_stale_buy_tier_over_hold(tmp_path: Path):
    from value_investor.catalogue_explorer import (
        ROLLING_RESCREEN_FRESH_DAYS,
        pick_rolling_rescreen,
    )

    old = (datetime.now(UTC) - timedelta(days=ROLLING_RESCREEN_FRESH_DAYS + 2)).isoformat()
    names = tmp_path / "catalogue_explorer" / "names"
    names.mkdir(parents=True)
    (names / "STALE_US_EQ.json").write_text(
        json.dumps({"t212_ticker": "STALE_US_EQ", "at": old, "signal": "buy"}),
        encoding="utf-8",
    )
    (names / "HOLDY_US_EQ.json").write_text(
        json.dumps({"t212_ticker": "HOLDY_US_EQ", "at": old, "signal": "hold"}),
        encoding="utf-8",
    )
    state = {
        "completed": ["STALE_US_EQ", "HOLDY_US_EQ"],
        "handoffs": [
            {
                "t212_ticker": "STALE_US_EQ",
                "signal": "buy",
                "status": "done",
                "queued_at": old,
            }
        ],
        "rolling_rescreen_day": datetime.now(UTC).date().isoformat(),
        "rolling_rescreen_count": 0,
    }
    instruments = [
        {"ticker": "STALE_US_EQ", "type": "STOCK", "isin": "US1"},
        {"ticker": "HOLDY_US_EQ", "type": "STOCK", "isin": "US2"},
    ]
    pick = pick_rolling_rescreen(state, instruments, library_root=tmp_path, held=set())
    assert pick.get("tier") == "buy_tier"
    assert pick.get("t212_ticker") == "STALE_US_EQ"


def test_rolling_rescreen_left_tier_on_signal_drop(tmp_path: Path):
    from value_investor.catalogue_explorer import apply_completion

    state = {
        "completed": ["AAA_US_EQ"],
        "handoffs": [
            {
                "t212_ticker": "AAA_US_EQ",
                "signal": "buy",
                "status": "done",
                "ingest": {"filings_summary": {"total": 0, "with_body": 0}},
            }
        ],
        "runs": [],
        "totals": _empty_totals_for_test(),
    }
    record = {
        "t212_ticker": "AAA_US_EQ",
        "at": datetime.now(UTC).isoformat(),
        "outcome": "miss",
        "screen": {"signal": "hold", "fits": False, "seconds": 0.1},
        "screen_seconds": 0.1,
        "signal": "hold",
        "rescreen": True,
        "rescreen_kind": "rolling",
    }
    apply_completion(state, record, library_root=tmp_path)
    handoff = state["handoffs"][0]
    assert handoff["status"] == "left_tier"
    assert handoff.get("left_tier_at")
    assert not catalogue_buy_tier_rows(state)


def test_append_screen_history_writes_jsonl_gz(tmp_path: Path):
    from value_investor.catalogue_explorer import append_screen_history

    record = {
        "t212_ticker": "AAA_US_EQ",
        "at": "2026-12-16T12:00:00+00:00",
        "signal": "hold",
        "screen": {"signal": "hold", "data_quality_score": 0.5},
    }
    path = append_screen_history(tmp_path, record)
    assert path is not None
    assert path.name == "2026-12-16.jsonl.gz"
    import gzip

    lines = gzip.open(path, "rt", encoding="utf-8").read().strip().splitlines()
    assert json.loads(lines[0])["t212_ticker"] == "AAA_US_EQ"


def test_amc_london_tickers_do_not_collide_yahoo():
    from value_investor.catalogue_explorer import t212_yahoo_folder_collisions, yahoo_ticker

    instruments = [
        {
            "ticker": "AMCl_EQ",
            "type": "STOCK",
            "isin": "VGG042401262",
            "shortName": "Crism",
        },
        {
            "ticker": "AMCl1_EQ",
            "type": "STOCK",
            "isin": "NL0015074C60",
            "shortName": "Airtel Mobile",
        },
    ]
    assert yahoo_ticker("AMCl_EQ", "Crism") == "AMC.L"
    assert yahoo_ticker("AMCl1_EQ", "Airtel Mobile") == "AMCL1.L"
    collisions = t212_yahoo_folder_collisions(instruments)
    assert "AMC.L" not in collisions
    assert "AMCL1.L" not in collisions


def test_lookup_retry_moves_on_and_stays_cached(monkeypatch, tmp_path: Path):
    from value_investor.catalogue_explorer import pick_home_rescreen, save_state
    from value_investor.catalogue_home_listing import _LookupFailed

    save_state(
        {
            "schema_version": 1,
            "cursor_epoch": CURSOR_EPOCH,
            "completed": ["FAILY_US_EQ", "AAGIY_US_EQ"],
            "runs": [],
            "handoffs": [],
            "totals": {
                "screened": 2,
                "signals": {"insufficient_data": 2},
                "signals_n": 2,
                "screen_seconds_sum": 2.0,
                "screen_seconds_n": 2,
                "outcomes": {"miss": 2},
            },
        },
        tmp_path,
    )
    names = tmp_path / "catalogue_explorer" / "names"
    names.mkdir(parents=True)
    for token, isin in (("FAILY_US_EQ", "US0000000001"), ("AAGIY_US_EQ", "US0013172053")):
        (names / f"{token}.json").write_text(
            json.dumps(
                {
                    "t212_ticker": token,
                    "signal": "insufficient_data",
                    "screen_seconds": 1.0,
                    "outcome": "miss",
                    "rows": 0,
                    "isin": isin,
                }
            ),
            encoding="utf-8",
        )
    (tmp_path / "catalogue_home_listings.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "rows": {
                    "AAGIY_US_EQ": {
                        "t212_ticker": "AAGIY_US_EQ",
                        "second_listing": True,
                        "resolved": True,
                        "basis": "lei",
                        "home_yahoo": "1299.HK",
                        "quoted_yahoo": "AAGIY",
                        "isin": "US0013172053",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    calls: list[str] = []

    def fail_get(url: str) -> bytes:
        calls.append(url)
        raise _LookupFailed("HTTP 429")

    monkeypatch.setattr("value_investor.catalogue_home_listing._default_get", fail_get)
    monkeypatch.setattr("value_investor.fetch.fetch_company_metrics", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        "value_investor.catalogue_explorer.screen_metrics_row",
        lambda _row: {"signal": "insufficient_data", "fits": False},
    )
    monkeypatch.setattr("value_investor.catalogue_explorer.default_fetch", lambda _row: [])
    instruments = [
        {
            "ticker": "FAILY_US_EQ",
            "type": "STOCK",
            "isin": "US0000000001",
            "shortName": "FAILY",
            "name": "Failure",
        },
        {
            "ticker": "AAGIY_US_EQ",
            "type": "STOCK",
            "isin": "US0013172053",
            "shortName": "AAGIY",
            "name": "AIA",
        },
    ]
    payload = explore_one(tmp_path, instruments=instruments, held=set())
    assert payload["t212_ticker"] == "AAGIY_US_EQ"
    assert calls
    cache = json.loads((tmp_path / "catalogue_home_listings.json").read_text(encoding="utf-8"))
    waiting = cache["rows"]["FAILY_US_EQ"]
    assert waiting["retry"] is True
    assert waiting["retry_count"] == 1
    assert waiting["next_try_at"]
    assert waiting["last_error"] == "HTTP 429"
    saved = json.loads((tmp_path / "catalogue_explorer.json").read_text(encoding="utf-8"))
    assert "FAILY_US_EQ" not in saved.get("home_rescreen_done", [])
    assert "AAGIY_US_EQ" in saved["home_rescreen_done"]
    assert saved.get("home_rescreen_complete") is not True
    assert saved.get("home_rescreen_progress_at")
    seen = len(calls)
    again = pick_home_rescreen(saved, instruments, library_root=tmp_path, held=set())
    assert again["instrument"] is None
    assert again["complete"] is False
    assert len(calls) == seen


def test_home_rescreen_stall_warns_after_a_day(tmp_path: Path):
    from value_investor.catalogue_explorer import home_rescreen_stall_summary

    now = datetime(2026, 12, 18, tzinfo=UTC)
    state = {
        "completed": ["FAILY_US_EQ"],
        "home_rescreen_done": ["AACAY_US_EQ"],
        "home_rescreen_progress_at": (now - timedelta(hours=25)).isoformat(),
        "last": {"t212_ticker": "AACAY_US_EQ", "venue": "US", "seconds": 1, "outcome": "saved"},
    }
    assert "25h" in (home_rescreen_stall_summary(state, now=now) or "")
    fresh = dict(state)
    fresh["home_rescreen_progress_at"] = (now - timedelta(hours=2)).isoformat()
    assert home_rescreen_stall_summary(fresh, now=now) is None
    retry_only = {"completed": ["FAILY_US_EQ"]}
    waiting = {
        "rows": {
            "FAILY_US_EQ": {
                "retry": True,
                "resolved": False,
                "second_listing": True,
                "at": (now - timedelta(hours=48)).isoformat(),
            }
        }
    }
    assert home_rescreen_stall_summary(retry_only, waiting, now=now) is None
    settled = {
        "rows": {
            "AACAY_US_EQ": {
                "resolved": False,
                "second_listing": True,
                "at": (now - timedelta(hours=30)).isoformat(),
            }
        }
    }
    assert "30h" in (home_rescreen_stall_summary(retry_only, settled, now=now) or "")
    path = tmp_path / "catalogue_explorer.json"
    path.write_text(json.dumps(state), encoding="utf-8")
    found = check_catalogue_explorer(state_path=path)
    warn = next(row for row in found if row.title == "Catalogue home re-screen stalled")
    assert warn.severity == "warn"
    assert warn.auto_fixable is False
    assert found[0].title == "Catalogue explorer"


def _empty_totals_for_test() -> dict:
    return {
        "screened": 1,
        "signals": {"buy": 1},
        "signals_n": 1,
        "screen_seconds_sum": 1.0,
        "screen_seconds_n": 1,
        "outcomes": {"miss": 1},
    }


def test_run_one_handoff_redoes_open_fillable_done_rows(tmp_path: Path) -> None:
    from value_investor.catalogue_explorer import save_state, select_next_catalogue_handoff_ingest

    gap_summary = {
        "total": 2,
        "with_body": 1,
        "period_coverage": {
            "annual": {"total": 1, "with_body": 0},
            "interim": {"total": 1, "with_body": 1},
        },
    }
    complete_summary = {
        "total": 2,
        "with_body": 2,
        "period_coverage": {
            "annual": {"total": 1, "with_body": 1},
            "interim": {"total": 1, "with_body": 1},
        },
    }
    state = {
        "schema_version": 1,
        "cursor_epoch": CURSOR_EPOCH,
        "handoffs": [
            {
                "t212_ticker": "GAP_US_EQ",
                "yahoo": "GAP",
                "signal": "buy",
                "status": "done",
                "ingest": {"filings_summary": gap_summary},
            }
        ],
    }
    save_state(state, tmp_path)
    picked, depth = select_next_catalogue_handoff_ingest(state, library_root=tmp_path)
    assert depth == 1
    assert picked is not None
    assert picked["t212_ticker"] == "GAP_US_EQ"

    def ingest(inst: dict, _screen: dict, _root: Path) -> dict:
        assert inst["ticker"] == "GAP_US_EQ"
        assert inst.get("home_yahoo") in (None, "GAP")
        return {"filings_summary": complete_summary, "financial_years": 2}

    out = run_one_handoff(tmp_path, ingest=ingest)
    assert out["action"] == "ran"
    assert out["deepen"] is True
    assert out["filing_parity"] is True


def test_run_one_handoff_skips_set_aside_and_no_improve_parked(tmp_path: Path) -> None:
    from value_investor.catalogue_explorer import save_state, select_next_catalogue_handoff_ingest

    state = {
        "schema_version": 1,
        "cursor_epoch": CURSOR_EPOCH,
        "handoffs": [
            {
                "t212_ticker": "PARK_US_EQ",
                "yahoo": "PARK",
                "signal": "buy",
                "status": "done",
                "set_aside": {"reason": "no_filing_source_us_otc"},
                "ingest": {"filings_summary": {"total": 0, "with_body": 0}},
            },
            {
                "t212_ticker": "OPEN_US_EQ",
                "yahoo": "OPEN",
                "signal": "strong_buy",
                "status": "done",
                "ingest": {
                    "filings_summary": {
                        "total": 2,
                        "with_body": 1,
                        "period_coverage": {
                            "annual": {"total": 1, "with_body": 0},
                            "interim": {"total": 1, "with_body": 1},
                        },
                    }
                },
            },
        ],
    }
    save_state(state, tmp_path)
    picked, depth = select_next_catalogue_handoff_ingest(state, library_root=tmp_path)
    assert depth == 1
    assert picked is not None
    assert picked["t212_ticker"] == "OPEN_US_EQ"


def test_handoff_selector_deprioritises_no_improve_passes(tmp_path: Path) -> None:
    from value_investor.catalogue_explorer import save_state, select_next_catalogue_handoff_ingest

    gap = {
        "total": 2,
        "with_body": 1,
        "period_coverage": {
            "annual": {"total": 1, "with_body": 0},
            "interim": {"total": 1, "with_body": 1},
        },
    }
    state = {
        "schema_version": 1,
        "cursor_epoch": CURSOR_EPOCH,
        "handoffs": [
            {
                "t212_ticker": "STUCK_BE_EQ",
                "yahoo": "STUCK",
                "signal": "strong_buy",
                "status": "done",
                "ingest_no_improve_passes": 2,
                "ingest": {"filings_summary": gap},
            },
            {
                "t212_ticker": "FRESH_US_EQ",
                "yahoo": "FRESH",
                "signal": "buy",
                "status": "done",
                "ingest": {"filings_summary": gap},
            },
        ],
    }
    save_state(state, tmp_path)
    picked, depth = select_next_catalogue_handoff_ingest(state, library_root=tmp_path)
    assert depth == 2
    assert picked is not None
    assert picked["t212_ticker"] == "FRESH_US_EQ"


def test_deepen_handoff_records_no_improve_passes(tmp_path: Path) -> None:
    from value_investor.catalogue_explorer import save_state, select_next_catalogue_handoff_ingest

    stuck_summary = {"total": 0, "with_body": 0}
    state = {
        "schema_version": 1,
        "cursor_epoch": CURSOR_EPOCH,
        "handoffs": [
            {
                "t212_ticker": "GIMB_BE_EQ",
                "yahoo": "GIMB.BR",
                "signal": "buy",
                "status": "done",
                "ingest": {"filings_summary": stuck_summary},
            }
        ],
    }
    save_state(state, tmp_path)

    def ingest(inst: dict, _screen: dict, _root: Path) -> dict:
        return {"filings_summary": stuck_summary, "financial_years": 0}

    out = run_one_handoff(tmp_path, ingest=ingest)
    assert out["action"] == "ran"
    assert out["deepen"] is True
    assert out["improved"] == 0

    saved = json.loads((tmp_path / "catalogue_explorer.json").read_text(encoding="utf-8"))
    row = saved["handoffs"][0]
    assert row["ingest_no_improve_passes"] == 1

    picked, depth = select_next_catalogue_handoff_ingest(saved, library_root=tmp_path)
    assert depth == 1
    assert picked is not None
    assert picked["t212_ticker"] == "GIMB_BE_EQ"


def test_no_filing_after_n_passes_set_aside(tmp_path: Path) -> None:
    from value_investor.catalogue_explorer import (
        SET_ASIDE_NO_IMPROVE_PASSES,
        classify_catalogue_set_aside_reason,
        refresh_catalogue_handoff_fields,
    )

    row = {
        "t212_ticker": "GIMB_BE_EQ",
        "yahoo": "GIMB.BR",
        "signal": "buy",
        "status": "done",
    }
    summary = {"total": 0, "with_body": 0}
    assert (
        classify_catalogue_set_aside_reason(
            row, summary, no_improve_passes=SET_ASIDE_NO_IMPROVE_PASSES
        )
        == "no_filing_after_n_passes"
    )
    row["ingest_no_improve_passes"] = SET_ASIDE_NO_IMPROVE_PASSES
    row["ingest"] = {"filings_summary": summary}
    refresh_catalogue_handoff_fields(row)
    assert row["set_aside"]["reason"] == "no_filing_after_n_passes"


def test_handoff_no_progress_ops_finding(tmp_path: Path) -> None:
    from value_investor.catalogue_explorer import save_state

    gap = {
        "total": 1,
        "with_body": 0,
        "period_coverage": {"annual": {"total": 1, "with_body": 0}},
    }
    state = {
        "schema_version": 1,
        "cursor_epoch": CURSOR_EPOCH,
        "handoffs": [
            {
                "t212_ticker": "GIMB_BE_EQ",
                "yahoo": "GIMB.BR",
                "signal": "buy",
                "status": "done",
                "ingest_no_improve_passes": 2,
                "ingest": {"filings_summary": gap},
            }
        ],
    }
    path = tmp_path / "catalogue_explorer.json"
    save_state(state, tmp_path)
    found = check_catalogue_explorer(state_path=path)
    titles = [row.title for row in found]
    assert "Catalogue handoff deepen no-progress" in titles
    warn = next(row for row in found if row.title == "Catalogue handoff deepen no-progress")
    assert warn.severity == "warn"
    assert warn.auto_fixable is False
    assert "GIMB_BE_EQ" in warn.summary


def test_default_full_ingest_links_catalogue_sources_when_reusing_library(tmp_path: Path) -> None:
    from value_investor.catalogue_universe import catalogue_sources_dir

    lib_root = tmp_path / "library"
    filings = (
        lib_root / "markets" / "sp500" / "screen" / "research" / "REUSE" / "sources" / "filings"
    )
    filings.mkdir(parents=True)
    (filings / "filings_index.json").write_text(
        json.dumps(
            {
                "summary": {
                    "total": 2,
                    "with_body": 2,
                    "period_coverage": {
                        "annual": {"total": 1, "with_body": 1},
                        "interim": {"total": 1, "with_body": 1},
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    raw = default_full_ingest(
        {"ticker": "REUSE_US_EQ", "shortName": "Reuse Co", "home_yahoo": "REUSE"},
        {"signal": "buy"},
        lib_root,
    )
    assert raw["reused_library_filings"] is True
    sources = catalogue_sources_dir(lib_root, "REUSE")
    assert (sources / "screening_snapshot.json").is_file()
    assert (sources / "filings").is_symlink()
    assert not os.path.isabs(os.readlink(sources / "filings"))
    assert (sources / "filings" / "filings_index.json").is_file()
    pointer = json.loads((sources / "library_filings_pointer.json").read_text(encoding="utf-8"))
    assert pointer["path_basis"] == "library_root"
    assert not str(pointer["library_filings_index"]).startswith("/")
    assert pointer["library_filings_index"].startswith("markets/")


def test_catalogue_library_links_survive_repo_copy_for_binds(tmp_path: Path) -> None:
    from datetime import UTC, datetime

    from value_investor.catalogue_research_sources import link_catalogue_sources_to_library
    from value_investor.catalogue_universe import catalogue_research_root, catalogue_sources_dir
    from value_investor.library_decision_input_inventory import _row_for_name

    root_a = tmp_path / "repo_a"
    lib_a = root_a / "docs" / "data" / "library"
    filings = lib_a / "markets" / "sp500" / "screen" / "research" / "MOVE" / "sources" / "filings"
    filings.mkdir(parents=True)
    summary = {
        "total": 2,
        "with_body": 2,
        "period_coverage": {
            "annual": {"total": 1, "with_body": 1},
            "interim": {"total": 1, "with_body": 1},
        },
    }
    index_path = filings / "filings_index.json"
    index_path.write_text(
        json.dumps(
            {
                "summary": summary,
                "fetched_at": "2026-01-01T00:00:00+00:00",
            }
        ),
        encoding="utf-8",
    )
    fcf_path = filings.parent / "financials_annual.json"
    fcf_path.write_text(
        json.dumps(
            {
                "ticker": "MOVE",
                "fetched_at": "2026-01-01T00:00:00+00:00",
                "cash_flow": {
                    "2024": {
                        "Operating Cash Flow": 100.0,
                        "Capital Expenditure": -40.0,
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    sources_a = catalogue_sources_dir(lib_a, "MOVE")
    link_catalogue_sources_to_library(
        lib_a,
        sources_a,
        library_index=index_path,
        screening_snapshot={"ticker": "MOVE", "signal": "buy", "free_cashflow": 10.0},
    )
    root_b = tmp_path / "repo_b"
    shutil.copytree(root_a, root_b, symlinks=True)
    lib_b = root_b / "docs" / "data" / "library"
    research_b = catalogue_research_root(lib_b)
    folder = research_b / sources_a.parent.name
    as_of = datetime(2026, 6, 1, tzinfo=UTC)
    row = _row_for_name(
        market_id="",
        ticker=folder.name,
        member={"name": "Move", "signal": "buy", "free_cashflow": 10.0},
        run_row={"signal": "buy", "free_cashflow": 10.0},
        run_at=as_of,
        run_name="screening_snapshot.json",
        signal_as_of=as_of,
        signal_source="screening_snapshot",
        research_root=research_b,
        as_of=as_of,
        memo_max_age_days=30,
        library_root=lib_b,
    )
    assert row["key_filing_bodies"] is True
    assert row["fcf_basis_bound"] is True

    sources_b = folder / "sources"
    (sources_b / "filings").unlink()
    row_from_pointer = _row_for_name(
        market_id="",
        ticker=folder.name,
        member={"name": "Move", "signal": "buy", "free_cashflow": 10.0},
        run_row={"signal": "buy", "free_cashflow": 10.0},
        run_at=as_of,
        run_name="screening_snapshot.json",
        signal_as_of=as_of,
        signal_source="screening_snapshot",
        research_root=research_b,
        as_of=as_of,
        memo_max_age_days=30,
        library_root=lib_b,
    )
    assert row_from_pointer["key_filing_bodies"] is True
