"""Tests for observe-only buy-tier flip → usable lag pin."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from value_investor.buy_tier_flip_lag import (
    FTSE_MARKET_ID,
    FlipMarketSource,
    format_flip_lag_summary,
    name_key,
    ops_finding_from_flip_lag,
    select_flip_cohort,
    update_buy_tier_flip_lag,
)
from value_investor.ops_monitor import check_buy_tier_flip_lag


def _write_index(
    research_root: Path,
    ticker: str,
    *,
    fetched_at: str,
    annual_bodies: int = 1,
    interim_bodies: int = 1,
    interim_total: int | None = None,
) -> None:
    interim_total = interim_bodies if interim_total is None else interim_total
    filings_dir = research_root / ticker / "sources" / "filings"
    filings_dir.mkdir(parents=True)
    filings = []
    for i in range(max(annual_bodies, 1)):
        filings.append(
            {
                "period": "annual",
                "has_body": i < annual_bodies,
                "body_path": f"bodies/a{i}.txt" if i < annual_bodies else None,
            }
        )
    for i in range(max(interim_total, 0)):
        filings.append(
            {
                "period": "interim",
                "has_body": i < interim_bodies,
                "body_path": f"bodies/i{i}.txt" if i < interim_bodies else None,
            }
        )
    bodies = filings_dir / "bodies"
    bodies.mkdir(exist_ok=True)
    for row in filings:
        if row.get("has_body") and row.get("body_path"):
            (filings_dir / row["body_path"]).write_text("body", encoding="utf-8")
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "ticker": ticker,
                "fetched_at": fetched_at,
                "filings": filings,
                "summary": {
                    "total": len(filings),
                    "with_body": sum(1 for r in filings if r.get("has_body")),
                    "period_coverage": {
                        "annual": {"total": max(annual_bodies, 1), "with_body": annual_bodies},
                        "interim": {"total": interim_total, "with_body": interim_bodies},
                        "trading_update": {"total": 0, "with_body": 0},
                        "other": {"total": 0, "with_body": 0},
                    },
                },
            }
        ),
        encoding="utf-8",
    )


def _write_research_json(
    research_root: Path,
    ticker: str,
    *,
    created_at: str,
    verdict: str = "accumulate",
) -> None:
    path = research_root / ticker / "research.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "ticker": ticker,
                "created_at": created_at,
                "updated_at": created_at,
                "research_verdict": verdict,
            }
        ),
        encoding="utf-8",
    )


def test_select_flip_cohort_lookback():
    now = datetime(2026, 9, 24, 12, 0, tzinfo=UTC)
    reports = [
        {"ticker": "OLD.L", "signal": "buy", "signal_since": "2026-08-01"},
        {"ticker": "NEW.L", "signal": "buy", "signal_since": "2026-09-21"},
        {"ticker": "HOLD.L", "signal": "hold", "signal_since": "2026-09-21"},
    ]
    cohort = select_flip_cohort(reports, lookback_days=21, now=now)
    assert [r["ticker"] for r in cohort] == ["NEW.L"]


def test_update_flip_lag_tracks_stages_and_surface_events(tmp_path: Path):
    latest = tmp_path / "latest.json"
    research = tmp_path / "research"
    memo_dir = tmp_path / "memos"
    memo_dir.mkdir()
    store = tmp_path / "buy_tier_flip_lag.json"
    flip_day = "2026-09-21"
    now = datetime(2026, 9, 24, 12, 0, tzinfo=UTC)

    # NEW.A: no research yet → open, blocking no_index
    # NEW.B: index + key bodies, no memo
    # NEW.C: full path usable
    _write_index(
        research,
        "NEW.B",
        fetched_at="2026-09-23T17:00:00+00:00",
        annual_bodies=1,
        interim_bodies=1,
    )
    _write_index(
        research,
        "NEW.C",
        fetched_at="2026-09-21T10:00:00+00:00",
        annual_bodies=1,
        interim_bodies=1,
    )
    _write_research_json(
        research,
        "NEW.C",
        created_at="2026-09-22T08:00:00+00:00",
        verdict="accumulate",
    )

    latest.write_text(
        json.dumps(
            {
                "reports": [
                    {
                        "ticker": "NEW.A",
                        "name": "No Index plc",
                        "signal": "buy",
                        "signal_since": flip_day,
                    },
                    {
                        "ticker": "NEW.B",
                        "name": "No Memo plc",
                        "signal": "buy",
                        "signal_since": flip_day,
                    },
                    {
                        "ticker": "NEW.C",
                        "name": "Usable plc",
                        "signal": "buy",
                        "signal_since": flip_day,
                        "research_verdict": "accumulate",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    payload = update_buy_tier_flip_lag(
        latest_path=latest,
        research_root=research,
        memo_dir=memo_dir,
        store_path=store,
        include_admitted=False,
        now=now,
        persist=True,
    )
    assert store.is_file()
    assert payload["schema_version"] == 2
    assert payload["summary"]["cohort_count"] == 3
    assert payload["summary"]["open_not_usable"] == 2
    assert payload["summary"]["usable_in_window"] == 1
    assert payload["summary"]["blocking_stage_counts"]["no_index"] == 1
    assert payload["summary"]["blocking_stage_counts"]["no_memo"] == 1
    assert FTSE_MARKET_ID in payload["summary"]["by_market"]

    by_ticker = {row["ticker"]: row for row in payload["open"] + payload["recently_usable"]}
    assert by_ticker["NEW.A"]["blocking_stage"] == "no_index"
    assert by_ticker["NEW.A"]["market_id"] == FTSE_MARKET_ID
    assert by_ticker["NEW.B"]["blocking_stage"] == "no_memo"
    assert by_ticker["NEW.B"]["has_index"] is True
    assert by_ticker["NEW.B"]["key_bodies"] is True
    assert by_ticker["NEW.C"]["usable"] is True
    assert by_ticker["NEW.C"]["hours_to_usable"] is not None
    assert by_ticker["NEW.C"]["hours_to_usable"] >= 24.0
    assert name_key(FTSE_MARKET_ID, "NEW.A") in payload["names"]

    events = payload["surface_events"]
    assert any(e["event"] == "flip_surfaced" and e["ticker"] == "NEW.A" for e in events)

    # Second pass: NEW.B gets memo → became_usable event; preserve first_surfaced_at
    first_a = by_ticker["NEW.A"]["first_surfaced_at"]
    _write_research_json(
        research,
        "NEW.B",
        created_at="2026-09-24T11:00:00+00:00",
        verdict="accumulate",
    )
    latest_payload = json.loads(latest.read_text(encoding="utf-8"))
    for row in latest_payload["reports"]:
        if row["ticker"] == "NEW.B":
            row["research_verdict"] = "accumulate"
    latest.write_text(json.dumps(latest_payload), encoding="utf-8")

    later = now + timedelta(hours=1)
    payload2 = update_buy_tier_flip_lag(
        latest_path=latest,
        research_root=research,
        memo_dir=memo_dir,
        store_path=store,
        include_admitted=False,
        now=later,
        persist=True,
    )
    assert payload2["summary"]["open_not_usable"] == 1
    assert payload2["names"][name_key(FTSE_MARKET_ID, "NEW.A")]["first_surfaced_at"] == first_a
    assert any(
        e["event"] == "became_usable" and e["ticker"] == "NEW.B" for e in payload2["surface_events"]
    )

    finding = ops_finding_from_flip_lag(payload2)
    assert finding is not None
    assert finding["title"] == "New buy-tier not yet usable"
    assert "NEW.A" in finding["summary"]
    assert "no_index" in finding["summary"]
    assert "unmeasured" not in finding["title"].lower()

    text = format_flip_lag_summary(payload2)
    assert "not yet usable" in text.lower() or "Open not yet usable" in text


def test_admitted_market_factory_path_usable_without_accumulate(tmp_path: Path):
    """Shards: index + key bodies + memo = usable; accumulate gate is FTSE-only."""
    store = tmp_path / "flip_lag.json"
    research = tmp_path / "lib" / "markets" / "sp500" / "screen" / "research"
    flip_day = "2026-09-20"
    now = datetime(2026, 9, 24, 12, 0, tzinfo=UTC)
    _write_index(
        research,
        "AAA",
        fetched_at="2026-09-21T10:00:00+00:00",
        annual_bodies=1,
        interim_bodies=1,
    )
    _write_research_json(
        research,
        "AAA",
        created_at="2026-09-22T08:00:00+00:00",
        verdict="hold",
    )
    sources = [
        FlipMarketSource(
            market_id="sp500",
            reports=[
                {
                    "ticker": "AAA",
                    "name": "Shard Hold Co",
                    "signal": "buy",
                    "signal_since": flip_day,
                    "research_verdict": "hold",
                }
            ],
            research_root=research,
            memo_dir=research,
            usable_mode="factory_path",
            screen_source="test://sp500",
        )
    ]
    payload = update_buy_tier_flip_lag(
        sources=sources,
        store_path=store,
        now=now,
        persist=True,
    )
    assert payload["summary"]["cohort_count"] == 1
    assert payload["summary"]["usable_in_window"] == 1
    assert payload["summary"]["open_not_usable"] == 0
    row = payload["recently_usable"][0]
    assert row["market_id"] == "sp500"
    assert row["usable_mode"] == "factory_path"
    assert row["usable"] is True
    assert row["ai_track_buy_eligible"] is None
    assert row["blocking_stage"] is None
    assert name_key("sp500", "AAA") in payload["names"]
    assert ops_finding_from_flip_lag(payload) is None


def test_admitted_market_path_incomplete_ops_warn(tmp_path: Path):
    store = tmp_path / "flip_lag.json"
    research = tmp_path / "research"
    research.mkdir()
    flip_day = (datetime.now(UTC) - timedelta(days=3)).date().isoformat()
    sources = [
        FlipMarketSource(
            market_id="asx200",
            reports=[
                {
                    "ticker": "BBB.AX",
                    "name": "Lag Co",
                    "signal": "buy",
                    "signal_since": flip_day,
                }
            ],
            research_root=research,
            memo_dir=research,
            usable_mode="factory_path",
            screen_source="test://asx200",
        )
    ]
    payload = update_buy_tier_flip_lag(sources=sources, store_path=store, persist=True)
    assert payload["summary"]["warn_not_usable"] == 1
    assert payload["warn_open"][0]["market_id"] == "asx200"
    finding = ops_finding_from_flip_lag(payload)
    assert finding is not None
    assert finding["title"] == "New buy-tier not yet usable"
    assert "asx200/BBB.AX" in finding["summary"]


def test_multi_market_cohort_keys_do_not_collide(tmp_path: Path):
    store = tmp_path / "flip_lag.json"
    ftse_research = tmp_path / "ftse_research"
    shard_research = tmp_path / "shard_research"
    flip_day = "2026-09-21"
    now = datetime(2026, 9, 24, 12, 0, tzinfo=UTC)
    sources = [
        FlipMarketSource(
            market_id=FTSE_MARKET_ID,
            reports=[{"ticker": "SAME", "name": "FTSE", "signal": "buy", "signal_since": flip_day}],
            research_root=ftse_research,
            memo_dir=tmp_path / "memos",
            usable_mode="ai_eligible",
            screen_source="test://ftse",
        ),
        FlipMarketSource(
            market_id="nasdaq100",
            reports=[{"ticker": "SAME", "name": "NDX", "signal": "buy", "signal_since": flip_day}],
            research_root=shard_research,
            memo_dir=shard_research,
            usable_mode="factory_path",
            screen_source="test://nasdaq100",
        ),
    ]
    payload = update_buy_tier_flip_lag(sources=sources, store_path=store, now=now, persist=True)
    assert payload["summary"]["cohort_count"] == 2
    assert name_key(FTSE_MARKET_ID, "SAME") in payload["names"]
    assert name_key("nasdaq100", "SAME") in payload["names"]
    assert payload["names"][name_key(FTSE_MARKET_ID, "SAME")]["market_id"] == FTSE_MARKET_ID
    assert payload["names"][name_key("nasdaq100", "SAME")]["market_id"] == "nasdaq100"


def test_check_buy_tier_flip_lag_ops_finding(tmp_path: Path):
    latest = tmp_path / "latest.json"
    research = tmp_path / "research"
    memo_dir = tmp_path / "memos"
    memo_dir.mkdir()
    store = tmp_path / "flip_lag.json"
    flip_day = (datetime.now(UTC) - timedelta(days=3)).date().isoformat()
    latest.write_text(
        json.dumps(
            {
                "reports": [
                    {
                        "ticker": "LAG.L",
                        "name": "Lagging plc",
                        "signal": "buy",
                        "signal_since": flip_day,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    findings = check_buy_tier_flip_lag(
        latest_path=latest,
        research_root=research,
        memo_dir=memo_dir,
        store_path=store,
        include_admitted=False,
        persist=True,
    )
    assert len(findings) == 1
    assert findings[0].title == "New buy-tier not yet usable"
    assert findings[0].severity == "warn"
    assert findings[0].auto_fixable is False
    assert "LAG.L" in findings[0].summary
    assert store.is_file()


def test_check_buy_tier_flip_lag_quiet_when_fresh_or_usable(tmp_path: Path):
    latest = tmp_path / "latest.json"
    research = tmp_path / "research"
    memo_dir = tmp_path / "memos"
    memo_dir.mkdir()
    store = tmp_path / "flip_lag.json"
    # Flip today (< warn_after_hours) → no finding even if incomplete
    today = datetime.now(UTC).date().isoformat()
    latest.write_text(
        json.dumps(
            {
                "reports": [
                    {
                        "ticker": "FRESH.L",
                        "name": "Fresh plc",
                        "signal": "buy",
                        "signal_since": today,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    findings = check_buy_tier_flip_lag(
        latest_path=latest,
        research_root=research,
        memo_dir=memo_dir,
        store_path=store,
        include_admitted=False,
        persist=True,
    )
    assert findings == []


def test_ops_warn_skips_non_accumulate_when_memo_exists(tmp_path: Path):
    """Hold/watch memo completes factory path; accumulate miss is tracked but not ops-warned."""
    latest = tmp_path / "latest.json"
    research = tmp_path / "research"
    memo_dir = tmp_path / "memos"
    memo_dir.mkdir()
    store = tmp_path / "flip_lag.json"
    flip_day = (datetime.now(UTC) - timedelta(days=5)).date().isoformat()
    _write_index(
        research,
        "HOLD.L",
        fetched_at=f"{flip_day}T12:00:00+00:00",
        annual_bodies=1,
        interim_bodies=1,
    )
    _write_research_json(
        research,
        "HOLD.L",
        created_at=f"{flip_day}T18:00:00+00:00",
        verdict="hold",
    )
    latest.write_text(
        json.dumps(
            {
                "reports": [
                    {
                        "ticker": "HOLD.L",
                        "name": "Hold Memo plc",
                        "signal": "buy",
                        "signal_since": flip_day,
                        "research_verdict": "hold",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    payload = update_buy_tier_flip_lag(
        latest_path=latest,
        research_root=research,
        memo_dir=memo_dir,
        store_path=store,
        include_admitted=False,
        persist=True,
    )
    assert payload["summary"]["open_not_usable"] == 1
    assert payload["open"][0]["blocking_stage"] == "no_accumulate_verdict"
    assert payload["warn_open"] == []
    assert ops_finding_from_flip_lag(payload) is None
    assert (
        check_buy_tier_flip_lag(
            latest_path=latest,
            research_root=research,
            memo_dir=memo_dir,
            store_path=store,
            include_admitted=False,
            persist=True,
        )
        == []
    )


def test_legacy_store_migrates_ticker_keys(tmp_path: Path):
    store = tmp_path / "flip_lag.json"
    store.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "names": {
                    "OLD.L": {
                        "ticker": "OLD.L",
                        "signal": "buy",
                        "signal_since": "2026-09-01",
                        "status": "open",
                        "hours_since_flip": 100,
                        "blocking_stage": "no_memo",
                    }
                },
                "open": [],
                "recently_usable": [],
                "surface_events": [],
            }
        ),
        encoding="utf-8",
    )
    latest = tmp_path / "latest.json"
    latest.write_text(json.dumps({"reports": []}), encoding="utf-8")
    research = tmp_path / "research"
    research.mkdir()
    memo_dir = tmp_path / "memos"
    memo_dir.mkdir()
    now = datetime(2026, 9, 24, 12, 0, tzinfo=UTC)
    payload = update_buy_tier_flip_lag(
        latest_path=latest,
        research_root=research,
        memo_dir=memo_dir,
        store_path=store,
        include_admitted=False,
        now=now,
        persist=True,
    )
    assert payload["schema_version"] == 2
    assert name_key(FTSE_MARKET_ID, "OLD.L") in payload["names"]
    assert payload["names"][name_key(FTSE_MARKET_ID, "OLD.L")]["market_id"] == FTSE_MARKET_ID


def _library_research_md(
    root: Path,
    market_id: str,
    ticker: str,
    *,
    created_at: str | None = None,
) -> Path:
    research = root / "markets" / market_id / "screen" / "research" / ticker
    research.mkdir(parents=True, exist_ok=True)
    path = research / "research.md"
    path.write_text("# sibling memo\n", encoding="utf-8")
    if created_at:
        (research / "research.json").write_text(
            json.dumps(
                {
                    "ticker": ticker,
                    "created_at": created_at,
                    "updated_at": created_at,
                    "research_verdict": "hold",
                }
            ),
            encoding="utf-8",
        )
    return research


def test_factory_path_empty_local_joins_sibling_memo_home(tmp_path: Path):
    library = tmp_path / "library"
    local_research = library / "markets" / "nasdaq100" / "screen" / "research"
    _write_index(
        local_research,
        "AAA",
        fetched_at="2026-09-21T10:00:00+00:00",
        annual_bodies=1,
        interim_bodies=1,
    )
    _library_research_md(library, "euro_depth", "AAA", created_at="2026-09-22T08:00:00+00:00")
    assert not (local_research / "AAA" / "research.md").exists()
    store = tmp_path / "flip_lag.json"
    now = datetime(2026, 9, 24, 12, 0, tzinfo=UTC)
    sources = [
        FlipMarketSource(
            market_id="nasdaq100",
            reports=[
                {
                    "ticker": "AAA",
                    "name": "Empty Home Co",
                    "signal": "buy",
                    "signal_since": "2026-09-20",
                }
            ],
            research_root=local_research,
            memo_dir=local_research,
            usable_mode="factory_path",
            screen_source="test://nasdaq100",
            library_root=library,
        )
    ]
    payload = update_buy_tier_flip_lag(sources=sources, store_path=store, now=now, persist=True)
    row = payload["recently_usable"][0]
    assert row["has_memo"] is True
    assert row["memo_home_market"] == "euro_depth"
    assert row["usable"] is True
    assert row["blocking_stage"] is None
    assert not (local_research / "AAA" / "research.md").exists()
    assert ops_finding_from_flip_lag(payload) is None


def test_factory_path_local_memo_home_is_this_market(tmp_path: Path):
    library = tmp_path / "library"
    local_research = library / "markets" / "sp500" / "screen" / "research"
    _write_index(
        local_research,
        "AAA",
        fetched_at="2026-09-21T10:00:00+00:00",
        annual_bodies=1,
        interim_bodies=1,
    )
    _write_research_json(local_research, "AAA", created_at="2026-09-22T08:00:00+00:00")
    (local_research / "AAA" / "research.md").write_text("# local\n", encoding="utf-8")
    _library_research_md(library, "euro_depth", "AAA", created_at="2026-09-21T08:00:00+00:00")
    store = tmp_path / "flip_lag.json"
    now = datetime(2026, 9, 24, 12, 0, tzinfo=UTC)
    sources = [
        FlipMarketSource(
            market_id="sp500",
            reports=[
                {
                    "ticker": "AAA",
                    "name": "Local Memo Co",
                    "signal": "buy",
                    "signal_since": "2026-09-20",
                    "research_verdict": "hold",
                }
            ],
            research_root=local_research,
            memo_dir=local_research,
            usable_mode="factory_path",
            screen_source="test://sp500",
            library_root=library,
        )
    ]
    payload = update_buy_tier_flip_lag(sources=sources, store_path=store, now=now, persist=True)
    row = payload["recently_usable"][0]
    assert row["has_memo"] is True
    assert row["memo_home_market"] == "sp500"
    assert row["usable"] is True


def test_factory_path_dual_suffix_does_not_join(tmp_path: Path):
    library = tmp_path / "library"
    local_research = library / "markets" / "ftse_smallcap" / "screen" / "research"
    _write_index(
        local_research,
        "SHEL.L",
        fetched_at="2026-09-21T10:00:00+00:00",
        annual_bodies=1,
        interim_bodies=1,
    )
    _library_research_md(library, "sp500", "SHEL", created_at="2026-09-22T08:00:00+00:00")
    store = tmp_path / "flip_lag.json"
    now = datetime(2026, 9, 24, 12, 0, tzinfo=UTC)
    sources = [
        FlipMarketSource(
            market_id="ftse_smallcap",
            reports=[
                {
                    "ticker": "SHEL.L",
                    "name": "Shell UK",
                    "signal": "buy",
                    "signal_since": "2026-09-20",
                }
            ],
            research_root=local_research,
            memo_dir=local_research,
            usable_mode="factory_path",
            screen_source="test://ftse_smallcap",
            library_root=library,
        )
    ]
    payload = update_buy_tier_flip_lag(sources=sources, store_path=store, now=now, persist=True)
    assert payload["summary"]["open_not_usable"] == 1
    row = payload["open"][0]
    assert row["ticker"] == "SHEL.L"
    assert row["has_memo"] is False
    assert row["memo_home_market"] is None
    assert row["blocking_stage"] == "no_memo"
    assert not (local_research / "SHEL.L" / "research.md").exists()


def test_ftse_live_does_not_join_library_sibling(tmp_path: Path):
    library = tmp_path / "library"
    _library_research_md(library, "sp500", "LAG.L")
    _write_index(
        library / "markets" / "sp500" / "screen" / "research",
        "LAG.L",
        fetched_at="2026-09-21T10:00:00+00:00",
        annual_bodies=1,
        interim_bodies=1,
    )
    latest = tmp_path / "latest.json"
    research = tmp_path / "research"
    research.mkdir()
    memo_dir = tmp_path / "memos"
    memo_dir.mkdir()
    store = tmp_path / "flip_lag.json"
    flip_day = (datetime.now(UTC) - timedelta(days=3)).date().isoformat()
    latest.write_text(
        json.dumps(
            {
                "reports": [
                    {
                        "ticker": "LAG.L",
                        "name": "Lagging plc",
                        "signal": "buy",
                        "signal_since": flip_day,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    findings = check_buy_tier_flip_lag(
        latest_path=latest,
        research_root=research,
        memo_dir=memo_dir,
        store_path=store,
        library_root=library,
        include_admitted=False,
        persist=True,
    )
    assert len(findings) == 1
    assert findings[0].auto_fixable is False
    payload = json.loads(store.read_text(encoding="utf-8"))
    row = payload["open"][0]
    assert row["has_memo"] is False
    assert row["has_index"] is False
    assert row["index_home_market"] is None
    assert row["blocking_stage"] == "no_index"


def test_factory_path_missing_local_index_binds_sibling_index(tmp_path: Path):
    """nasdaq100/CEG shape: exact-ticker filings index lives on the research home."""
    library = tmp_path / "library"
    local_research = library / "markets" / "nasdaq100" / "screen" / "research"
    local_research.mkdir(parents=True)
    _write_index(
        library / "markets" / "sp500" / "screen" / "research",
        "CEG",
        fetched_at="2026-11-22T13:51:15+00:00",
        annual_bodies=2,
        interim_bodies=1,
    )
    _library_research_md(library, "sp500", "CEG", created_at="2026-11-22T07:00:21+00:00")
    store = tmp_path / "flip_lag.json"
    now = datetime(2026, 12, 8, 8, 0, tzinfo=UTC)
    sources = [
        FlipMarketSource(
            market_id="nasdaq100",
            reports=[
                {
                    "ticker": "CEG",
                    "name": "Constellation Energy Corporation",
                    "signal": "buy",
                    "signal_since": "2026-12-06",
                }
            ],
            research_root=local_research,
            memo_dir=local_research,
            usable_mode="factory_path",
            screen_source="test://nasdaq100",
            library_root=library,
        )
    ]
    payload = update_buy_tier_flip_lag(sources=sources, store_path=store, now=now, persist=True)
    assert payload["open"] == []
    assert ops_finding_from_flip_lag(payload) is None
    row = payload["recently_usable"][0]
    assert row["has_index"] is True
    assert row["key_bodies"] is True
    assert row["has_memo"] is True
    assert row["index_home_market"] == "sp500"
    assert row["memo_home_market"] == "sp500"
    assert row["usable"] is True
    assert row["blocking_stage"] is None
    assert not (local_research / "CEG" / "sources" / "filings" / "filings_index.json").exists()


def test_factory_path_sibling_index_without_key_bodies(tmp_path: Path):
    library = tmp_path / "library"
    local_research = library / "markets" / "nasdaq100" / "screen" / "research"
    local_research.mkdir(parents=True)
    _write_index(
        library / "markets" / "sp500" / "screen" / "research",
        "CEG",
        fetched_at="2026-11-22T13:51:15+00:00",
        annual_bodies=0,
        interim_bodies=0,
        interim_total=0,
    )
    store = tmp_path / "flip_lag.json"
    now = datetime(2026, 12, 8, 8, 0, tzinfo=UTC)
    sources = [
        FlipMarketSource(
            market_id="nasdaq100",
            reports=[
                {
                    "ticker": "CEG",
                    "name": "Constellation Energy Corporation",
                    "signal": "buy",
                    "signal_since": "2026-12-06",
                }
            ],
            research_root=local_research,
            memo_dir=local_research,
            usable_mode="factory_path",
            screen_source="test://nasdaq100",
            library_root=library,
        )
    ]
    payload = update_buy_tier_flip_lag(sources=sources, store_path=store, now=now, persist=True)
    row = payload["open"][0]
    assert row["has_index"] is True
    assert row["key_bodies"] is False
    assert row["index_home_market"] == "sp500"
    assert row["blocking_stage"] == "no_key_bodies"
    assert not (local_research / "CEG").exists()


def test_factory_path_different_suffix_index_stays_unbound(tmp_path: Path):
    library = tmp_path / "library"
    local_research = library / "markets" / "ftse_smallcap" / "screen" / "research"
    local_research.mkdir(parents=True)
    _write_index(
        library / "markets" / "sp500" / "screen" / "research",
        "SHEL",
        fetched_at="2026-09-21T10:00:00+00:00",
        annual_bodies=1,
        interim_bodies=1,
    )
    store = tmp_path / "flip_lag.json"
    now = datetime(2026, 9, 24, 12, 0, tzinfo=UTC)
    sources = [
        FlipMarketSource(
            market_id="ftse_smallcap",
            reports=[
                {
                    "ticker": "SHEL.L",
                    "name": "Shell UK",
                    "signal": "buy",
                    "signal_since": "2026-09-20",
                }
            ],
            research_root=local_research,
            memo_dir=local_research,
            usable_mode="factory_path",
            screen_source="test://ftse_smallcap",
            library_root=library,
        )
    ]
    payload = update_buy_tier_flip_lag(sources=sources, store_path=store, now=now, persist=True)
    row = payload["open"][0]
    assert row["has_index"] is False
    assert row["index_home_market"] is None
    assert row["blocking_stage"] == "no_index"
    assert not (local_research / "SHEL.L").exists()


def test_factory_path_prefers_sibling_index_with_key_bodies(tmp_path: Path):
    library = tmp_path / "library"
    local_research = library / "markets" / "nasdaq100" / "screen" / "research"
    local_research.mkdir(parents=True)
    _write_index(
        library / "markets" / "aex" / "screen" / "research",
        "CEG",
        fetched_at="2026-11-01T00:00:00+00:00",
        annual_bodies=0,
        interim_bodies=0,
        interim_total=0,
    )
    _write_index(
        library / "markets" / "sp500" / "screen" / "research",
        "CEG",
        fetched_at="2026-11-22T13:51:15+00:00",
        annual_bodies=1,
        interim_bodies=1,
    )
    store = tmp_path / "flip_lag.json"
    now = datetime(2026, 12, 8, 8, 0, tzinfo=UTC)
    sources = [
        FlipMarketSource(
            market_id="nasdaq100",
            reports=[
                {
                    "ticker": "CEG",
                    "name": "Constellation Energy Corporation",
                    "signal": "buy",
                    "signal_since": "2026-12-06",
                }
            ],
            research_root=local_research,
            memo_dir=local_research,
            usable_mode="factory_path",
            screen_source="test://nasdaq100",
            library_root=library,
        )
    ]
    payload = update_buy_tier_flip_lag(sources=sources, store_path=store, now=now, persist=True)
    row = payload["open"][0]
    assert row["has_index"] is True
    assert row["key_bodies"] is True
    assert row["has_memo"] is False
    assert row["index_home_market"] == "sp500"
    assert row["blocking_stage"] == "no_memo"


def test_factory_path_local_index_is_not_replaced_by_sibling(tmp_path: Path):
    library = tmp_path / "library"
    local_research = library / "markets" / "nasdaq100" / "screen" / "research"
    _write_index(
        local_research,
        "CEG",
        fetched_at="2026-12-07T00:00:00+00:00",
        annual_bodies=0,
        interim_bodies=0,
        interim_total=0,
    )
    _write_index(
        library / "markets" / "sp500" / "screen" / "research",
        "CEG",
        fetched_at="2026-11-22T13:51:15+00:00",
        annual_bodies=1,
        interim_bodies=1,
    )
    store = tmp_path / "flip_lag.json"
    now = datetime(2026, 12, 8, 8, 0, tzinfo=UTC)
    sources = [
        FlipMarketSource(
            market_id="nasdaq100",
            reports=[
                {
                    "ticker": "CEG",
                    "name": "Constellation Energy Corporation",
                    "signal": "buy",
                    "signal_since": "2026-12-06",
                }
            ],
            research_root=local_research,
            memo_dir=local_research,
            usable_mode="factory_path",
            screen_source="test://nasdaq100",
            library_root=library,
        )
    ]
    payload = update_buy_tier_flip_lag(sources=sources, store_path=store, now=now, persist=True)
    row = payload["open"][0]
    assert row["has_index"] is True
    assert row["key_bodies"] is False
    assert row["index_home_market"] == "nasdaq100"
    assert row["blocking_stage"] == "no_key_bodies"
