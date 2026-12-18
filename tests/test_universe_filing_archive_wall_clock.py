"""Wall-clock budget and archive HTTP timeout behavior for the cold-store pack."""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

from value_investor.universe_filing_archive_pack_run import run_universe_filing_archive_pack
from value_investor.universe_filing_archive_wall_clock import (
    BUDGET_REACHED_LOG_LINE,
    BUDGET_REACHED_OUTCOME,
    wall_clock_deadline,
)
from value_investor.universe_filing_archive_writer import assemble_archive_pack_units


def test_assemble_stops_when_wall_clock_budget_exhausted(tmp_path: Path) -> None:
    library = tmp_path / "library"
    cold = tmp_path / "cold"
    for mid in ("ftse350", "sp500"):
        screen = library / "markets" / mid / "screen"
        screen.mkdir(parents=True)
        (screen / "latest_universe.csv").write_text("ticker,name\nAAA,Ltd\n", encoding="utf-8")

    plan = {
        "unit_count": 4,
        "units": [
            {"unit_id": "2026-W50:ftse350", "market_id": "ftse350", "iso_week": 50},
            {"unit_id": "2026-W50:sp500", "market_id": "sp500", "iso_week": 50},
            {"unit_id": "2026-W49:ftse350", "market_id": "ftse350", "iso_week": 49},
            {"unit_id": "2026-W49:sp500", "market_id": "sp500", "iso_week": 49},
        ],
    }

    calls = {"n": 0}

    def slow_discover(market_id: str, ticker: str, company_name: str) -> list[dict]:
        _ = market_id, ticker, company_name
        calls["n"] += 1
        time.sleep(0.05)
        return [
            {
                "url": f"https://example.test/{calls['n']}",
                "source": "sec",
                "title": "10-K",
            }
        ]

    started = time.monotonic()
    deadline = wall_clock_deadline(0.08, now=started)
    result = assemble_archive_pack_units(
        plan,
        cold_root=cold,
        library_root=library,
        max_http_fetches=32,
        wall_clock_deadline=deadline,
        discover_fn=slow_discover,
        body_fetch_fn=lambda url, _src: "body " * 40,
    )
    assert result["wall_clock_budget_reached"] is True
    assert result["units_attempted"] >= 1
    assert calls["n"] <= 3
    skipped = [r for r in result["unit_results"] if r.get("status") == "skipped_wall_clock"]
    assert skipped


def test_pack_run_budget_reached_exits_success(tmp_path: Path) -> None:
    pack_run_path = tmp_path / "pack_run.json"
    bottleneck_path = tmp_path / "bottleneck.json"
    status = tmp_path / "market_status.json"
    policy = tmp_path / "policy.json"
    library = tmp_path / "library"
    cold = tmp_path / "cold"
    screen = library / "markets" / "sp500" / "screen"
    screen.mkdir(parents=True)
    (screen / "latest_universe.csv").write_text(
        "ticker,name\nAAA,Alpha\nBBB,Beta\n", encoding="utf-8"
    )
    status.write_text(json.dumps({"admitted_markets": ["sp500"]}), encoding="utf-8")
    policy.write_text("{}", encoding="utf-8")

    started = time.monotonic()

    def discover(_mid: str, _tick: str, _name: str) -> list[dict]:
        time.sleep(0.2)
        return [{"url": "https://example.test/a", "source": "sec", "title": "K"}]

    result = run_universe_filing_archive_pack(
        now=datetime(2026, 12, 17, 22, 0, tzinfo=UTC),
        dry_run=False,
        lookback_weeks=2,
        max_units=6,
        max_http_fetches=32,
        pack_run_path=pack_run_path,
        bottleneck_path=bottleneck_path,
        market_status_path=status,
        policy_path=policy,
        library_root=library,
        cold_root=cold,
        persist=True,
        force_allow_for_test=True,
        wall_clock_budget_seconds=0.05,
        wall_clock_started_monotonic=started,
        discover_fn=discover,
        body_fetch_fn=lambda _url, _src: "x" * 200,
    )
    assert result["exit_code"] == 0
    assert result["pack_run"]["outcome"] == BUDGET_REACHED_OUTCOME
    assert result["budget_message"] == BUDGET_REACHED_LOG_LINE
    assert pack_run_path.exists()


def test_fetch_filing_body_passes_connect_read_timeout() -> None:
    from value_investor.research.filings import fetch_filing_body

    html = b"<html><body><p>" + b"revenue earnings cash flow " * 50 + b"</p></body></html>"
    with mock.patch("value_investor.research.filings._http_get") as getter:
        getter.return_value = html
        text = fetch_filing_body("https://example.test/report.html", http_timeout=(11.0, 22.0))
        assert text
        getter.assert_called_once()
        _args, kwargs = getter.call_args
        assert kwargs["timeout"] == (11.0, 22.0)
