"""Home listing resolution uses ISIN and LEI, and leaves a miss unresolved."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from value_investor.catalogue_home_listing import (
    cache_counts,
    is_second_listing,
    merge_home_listings,
    quoted_yahoo_symbol,
    resolve_home_listing,
)


def _overlay(root: Path, market: str, rows: list[dict]) -> None:
    folder = root / "t212_coverage" / "by_market"
    folder.mkdir(parents=True)
    (folder / f"{market}.json").write_text(
        json.dumps({"market": market, "rows": rows}),
        encoding="utf-8",
    )


def _empty_http(url: str) -> bytes:
    del url
    return b'{"data":[]}'


def _empty_post(url: str, body: list) -> bytes:
    del url, body
    return b'[{"data":[]}]'


def test_library_sibling_matches_the_same_isin(tmp_path: Path):
    _overlay(tmp_path, "sp500", [{"ticker": "HUBS", "isin": "US4435731009"}])
    row = resolve_home_listing(
        {
            "ticker": "096d_EQ",
            "isin": "US4435731009",
            "name": "HubSpot",
            "shortName": "096",
            "type": "STOCK",
        },
        library_root=tmp_path,
        http_get=_empty_http,
        http_post=_empty_post,
        use_network=False,
    )
    assert row is not None
    assert row["resolved"] is True
    assert row["basis"] == "library_sibling"
    assert row["home_yahoo"] == "HUBS"
    assert row["library_ticker"] == "HUBS"
    assert row["library_market"] == "sp500"
    assert row["quoted_yahoo"] == "096.DE"
    assert row["screen_line"] == "HUBS"


def test_lei_joins_an_adr_to_the_library_ordinary(tmp_path: Path):
    _overlay(tmp_path, "hang_seng", [{"ticker": "1299.HK", "isin": "HK0000069689"}])

    def get(url: str) -> bytes:
        if "filter[isin]" in url:
            return json.dumps(
                {
                    "data": [
                        {
                            "id": "549300TESTLEI0000001",
                            "attributes": {
                                "entity": {
                                    "legalName": {"name": "AIA Group Limited"},
                                    "legalAddress": {"country": "HK"},
                                }
                            },
                        }
                    ]
                }
            ).encode()
        assert "/isins" in url
        return json.dumps({"data": [{"attributes": {"isin": "HK0000069689"}}]}).encode()

    def post(url: str, body: list) -> bytes:
        raise AssertionError(f"FIGI not required for a library ISIN {url} {body}")

    row = resolve_home_listing(
        {
            "ticker": "AAGIY_US_EQ",
            "isin": "US0013172053",
            "name": "AIA",
            "shortName": "AAGIY",
            "type": "STOCK",
        },
        library_root=tmp_path,
        http_get=get,
        http_post=post,
    )
    assert row is not None
    assert row["resolved"] is True
    assert row["basis"] == "lei"
    assert row["home_yahoo"] == "1299.HK"
    assert row["library_market"] == "hang_seng"
    assert row["lei"] == "549300TESTLEI0000001"


def test_figi_on_the_share_isin_names_the_home_line(tmp_path: Path):
    def post(url: str, body: list) -> bytes:
        del url
        assert body[0]["idValue"] == "DK0060252690"
        return json.dumps(
            [
                {
                    "data": [
                        {
                            "ticker": "PNDORA",
                            "exchCode": "DC",
                            "marketSector": "Equity",
                            "securityType2": "Common Stock",
                        }
                    ]
                }
            ]
        ).encode()

    row = resolve_home_listing(
        {
            "ticker": "3P7d_EQ",
            "isin": "DK0060252690",
            "name": "Pandora",
            "shortName": "3P7",
            "type": "STOCK",
        },
        library_root=tmp_path,
        http_get=_empty_http,
        http_post=post,
    )
    assert row is not None
    assert row["basis"] == "isin"
    assert row["home_yahoo"] == "PNDORA.CO"
    assert row["library_ticker"] is None


def test_unresolved_stays_unresolved_and_is_not_a_name_match(tmp_path: Path, monkeypatch):
    _overlay(tmp_path, "smi", [{"ticker": "NESN.SW", "isin": "CH0038863350"}])
    calls = {"get": 0}

    def spy(*_args, **_kwargs):
        raise AssertionError("cross-list name matcher must not resolve a home listing")

    monkeypatch.setattr("value_investor.t212_coverage._match_cross_listed_company", spy)

    def get(url: str) -> bytes:
        calls["get"] += 1
        return _empty_http(url)

    instrument = {
        "ticker": "NESNd_EQ",
        "isin": "XX0000000001",
        "name": "Nestlé",
        "shortName": "NESN",
        "type": "STOCK",
    }
    # XX is not a real ISIN country of Xetra, so the line is a second listing.
    assert is_second_listing("DE", "NESN", "XX0000000001") is True
    first = resolve_home_listing(
        instrument,
        library_root=tmp_path,
        http_get=get,
        http_post=_empty_post,
    )
    assert first is not None
    assert first["resolved"] is False
    assert first["home_yahoo"] is None
    assert first["basis"] is None

    def boom(url: str) -> bytes:
        raise AssertionError(f"cached miss must not be fetched again {url}")

    second = resolve_home_listing(
        instrument,
        library_root=tmp_path,
        http_get=boom,
        http_post=boom,
    )
    assert second is not None
    assert second["resolved"] is False
    assert calls["get"] >= 1


def test_ambiguous_figi_listings_stay_unresolved(tmp_path: Path):
    def post(url: str, body: list) -> bytes:
        del url, body
        return json.dumps(
            [
                {
                    "data": [
                        {
                            "ticker": "AAA",
                            "exchCode": "FH",
                            "marketSector": "Equity",
                            "securityType2": "Common Stock",
                        },
                        {
                            "ticker": "BBB",
                            "exchCode": "FH",
                            "marketSector": "Equity",
                            "securityType2": "Common Stock",
                        },
                    ]
                }
            ]
        ).encode()

    row = resolve_home_listing(
        {
            "ticker": "04Qd_EQ",
            "isin": "FI4000297767",
            "name": "Nordea Bank",
            "shortName": "04Q",
            "type": "STOCK",
        },
        library_root=tmp_path,
        http_get=_empty_http,
        http_post=post,
    )
    assert row is not None
    assert row["resolved"] is False


def test_manual_row_is_kept(tmp_path: Path):
    payload = {
        "schema_version": 1,
        "rows": {
            "AAGIY_US_EQ": {
                "t212_ticker": "AAGIY_US_EQ",
                "second_listing": True,
                "resolved": True,
                "locked": True,
                "basis": "manual",
                "home_yahoo": "1299.HK",
                "quoted_yahoo": "AAGIY",
            }
        },
    }
    (tmp_path / "catalogue_home_listings.json").write_text(json.dumps(payload), encoding="utf-8")

    def boom(*_args, **_kwargs):
        raise AssertionError("a locked manual row is not looked up again")

    row = resolve_home_listing(
        {"ticker": "AAGIY_US_EQ", "isin": "US0013172053", "name": "AIA", "type": "STOCK"},
        library_root=tmp_path,
        http_get=boom,
        http_post=boom,
    )
    assert row is not None
    assert row["basis"] == "manual"
    assert row["home_yahoo"] == "1299.HK"


def test_a_home_country_line_is_not_a_second_listing():
    assert is_second_listing("DE", "BAYN", "DE000BAY0017") is False
    assert is_second_listing("US", "AAGIY", "US0013172053") is True
    assert is_second_listing("US", "AAPL", "US0378331005") is False
    assert quoted_yahoo_symbol("VASTB_BB_EQ") == "VASTB.BR"


def test_lei_search_picks_the_hkd_line_not_the_dual_counter(tmp_path: Path):
    def get(url: str) -> bytes:
        if "filter[isin]" in url:
            return json.dumps(
                {
                    "data": [
                        {
                            "id": "ZP5ILWVSYE4LJGMMVD57",
                            "attributes": {
                                "entity": {
                                    "legalName": {"name": "AIA Group Limited"},
                                    "legalAddress": {"country": "HK"},
                                }
                            },
                        }
                    ]
                }
            ).encode()
        return json.dumps({"data": [{"attributes": {"isin": "US00131MZT34"}}]}).encode()

    def post(url: str, body: dict) -> bytes:
        assert "search" in url
        assert body["query"] == "AIA"
        assert body["exchCode"] == "HK"
        return json.dumps(
            {
                "data": [
                    {
                        "ticker": "1299",
                        "exchCode": "HK",
                        "securityType": "Common Stock",
                        "securityType2": "Common Stock",
                    },
                    {
                        "ticker": "81299",
                        "exchCode": "HK",
                        "securityType": "Common Stock",
                        "securityType2": "Common Stock",
                    },
                ]
            }
        ).encode()

    row = resolve_home_listing(
        {
            "ticker": "AAGIY_US_EQ",
            "isin": "US0013172053",
            "name": "AIA",
            "shortName": "AAGIY",
            "type": "STOCK",
        },
        library_root=tmp_path,
        http_get=get,
        http_post=post,
    )
    assert row is not None
    assert row["resolved"] is True
    assert row["basis"] == "lei"
    assert row["home_yahoo"] == "1299.HK"


def test_two_search_hits_stay_unresolved(tmp_path: Path):
    def get(url: str) -> bytes:
        if "filter[isin]" in url:
            return json.dumps(
                {
                    "data": [
                        {
                            "id": "LEI123",
                            "attributes": {
                                "entity": {
                                    "legalName": {"name": "Example Holdings"},
                                    "legalAddress": {"country": "HK"},
                                }
                            },
                        }
                    ]
                }
            ).encode()
        return b'{"data":[]}'

    def post(url: str, body: dict) -> bytes:
        del body
        assert "search" in url
        return json.dumps(
            {
                "data": [
                    {
                        "ticker": "0001",
                        "exchCode": "HK",
                        "securityType": "Common Stock",
                        "securityType2": "Common Stock",
                    },
                    {
                        "ticker": "0002",
                        "exchCode": "HK",
                        "securityType": "Common Stock",
                        "securityType2": "Common Stock",
                    },
                ]
            }
        ).encode()

    row = resolve_home_listing(
        {
            "ticker": "EXMPY_US_EQ",
            "isin": "US0000000001",
            "name": "Example",
            "shortName": "EXMPY",
            "type": "STOCK",
        },
        library_root=tmp_path,
        http_get=get,
        http_post=post,
    )
    assert row is not None
    assert row["resolved"] is False


def test_nordic_ticker_on_several_boards_uses_the_yahoo_infix(tmp_path: Path):
    from value_investor.catalogue_home_listing import pick_figi_yahoo

    listings = [
        {
            "ticker": "NDA",
            "exchCode": exch,
            "marketSector": "Equity",
            "securityType2": "Common Stock",
        }
        for exch in ("FH", "SS", "DC")
    ]
    assert pick_figi_yahoo(listings, home_country="FI") == "NDA-FI.HE"
    assert (
        pick_figi_yahoo(
            [
                {
                    "ticker": "NOKIA",
                    "exchCode": "FH",
                    "marketSector": "Equity",
                    "securityType2": "Common Stock",
                }
            ],
            home_country="FI",
        )
        == "NOKIA.HE"
    )

    def post(url: str, body: list) -> bytes:
        del url, body
        return json.dumps([{"data": listings}]).encode()

    row = resolve_home_listing(
        {
            "ticker": "04Qd_EQ",
            "isin": "FI4000297767",
            "name": "Nordea Bank",
            "shortName": "04Q",
            "type": "STOCK",
        },
        library_root=tmp_path,
        http_get=_empty_http,
        http_post=post,
    )
    assert row is not None
    assert row["basis"] == "isin"
    assert row["home_yahoo"] == "NDA-FI.HE"


def test_merge_prefers_a_resolved_row_and_counts_basis():
    base = {
        "rows": {
            "A_US_EQ": {"t212_ticker": "A_US_EQ", "second_listing": True, "resolved": False},
        }
    }
    incoming = {
        "rows": {
            "A_US_EQ": {
                "t212_ticker": "A_US_EQ",
                "second_listing": True,
                "resolved": True,
                "basis": "isin",
                "home_yahoo": "AAA.L",
            },
            "B_US_EQ": {
                "t212_ticker": "B_US_EQ",
                "second_listing": True,
                "resolved": True,
                "basis": "lei",
                "home_yahoo": "BBB.HK",
            },
        }
    }
    merged = merge_home_listings(base, incoming)
    assert merged["rows"]["A_US_EQ"]["resolved"] is True
    assert merged["rows"]["A_US_EQ"]["home_yahoo"] == "AAA.L"
    counts = cache_counts(merged)
    assert counts["resolved"] == 2
    assert counts["unresolved"] == 0
    assert counts["by_basis"]["isin"] == 1
    assert counts["by_basis"]["lei"] == 1
    assert counts["waiting"] == 0


def test_transport_failure_backs_off_then_stays_a_miss(tmp_path: Path):
    from value_investor.catalogue_home_listing import HOME_LOOKUP_MAX_ATTEMPTS, _LookupFailed

    start = datetime(2026, 12, 18, tzinfo=UTC)
    instrument = {
        "ticker": "FAILY_US_EQ",
        "isin": "US0000000001",
        "shortName": "FAILY",
        "name": "Failure",
        "type": "STOCK",
    }

    def fail(url: str) -> bytes:
        del url
        raise _LookupFailed("HTTP 429", retry_after=90)

    first = resolve_home_listing(
        instrument,
        library_root=tmp_path,
        http_get=fail,
        http_post=_empty_post,
        now=start,
    )
    assert first is not None
    assert first["retry"] is True
    assert first["retry_count"] == 1
    assert first["attempted"] is True
    quiet_calls: list[str] = []

    def explode(url: str) -> bytes:
        quiet_calls.append(url)
        raise AssertionError(url)

    quiet = resolve_home_listing(
        instrument,
        library_root=tmp_path,
        http_get=explode,
        http_post=_empty_post,
        now=start + timedelta(minutes=19),
    )
    assert quiet is not None
    assert quiet["retry"] is True
    assert quiet_calls == []
    moment = start
    row = first
    for _attempt in range(2, HOME_LOOKUP_MAX_ATTEMPTS + 1):
        moment = datetime.fromisoformat(row["next_try_at"])
        row = resolve_home_listing(
            instrument,
            library_root=tmp_path,
            http_get=fail,
            http_post=_empty_post,
            now=moment,
        )
        assert row is not None
    assert row["retry"] is False
    assert row["resolved"] is False
    assert row["retry_count"] == HOME_LOOKUP_MAX_ATTEMPTS
    later = resolve_home_listing(
        instrument,
        library_root=tmp_path,
        http_get=explode,
        http_post=_empty_post,
        now=moment + timedelta(days=2),
    )
    assert later is not None
    assert later["resolved"] is False
    assert later.get("retry") is False
    stored = json.loads((tmp_path / "catalogue_home_listings.json").read_text(encoding="utf-8"))
    assert stored["rows"]["FAILY_US_EQ"]["resolved"] is False
    assert cache_counts(stored)["unresolved"] == 1
    assert cache_counts(stored)["waiting"] == 0


def test_retry_does_not_replace_a_resolved_or_finished_miss():
    resolved = {
        "t212_ticker": "A_US_EQ",
        "second_listing": True,
        "resolved": True,
        "basis": "lei",
        "home_yahoo": "AAA.HK",
        "at": "2026-12-16T00:00:00+00:00",
    }
    retry = {
        "t212_ticker": "A_US_EQ",
        "second_listing": True,
        "resolved": False,
        "retry": True,
        "retry_count": 2,
        "at": "2026-12-18T00:00:00+00:00",
    }
    kept = merge_home_listings({"rows": {"A_US_EQ": resolved}}, {"rows": {"A_US_EQ": retry}})
    assert kept["rows"]["A_US_EQ"]["home_yahoo"] == "AAA.HK"
    miss = {
        "t212_ticker": "A_US_EQ",
        "second_listing": True,
        "resolved": False,
        "at": "2026-12-16T00:00:00+00:00",
    }
    still_miss = merge_home_listings({"rows": {"A_US_EQ": miss}}, {"rows": {"A_US_EQ": retry}})
    assert still_miss["rows"]["A_US_EQ"].get("retry") is not True
