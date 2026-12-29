"""Catalogue bind inventory, gates, overlay queue, and scoreboard separation."""

from __future__ import annotations

import json
import math
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from value_investor.catalogue_decision_input_inventory import (
    build_catalogue_rows,
    run_catalogue_decision_input_inventory,
)
from value_investor.catalogue_profiles import (
    apply_home_listing,
    effective_catalogue_charts_per_day,
    load_resolved_home_rows,
    plan_catalogue_charts,
    quote_yahoo,
    refresh_catalogue_sector_labels,
)
from value_investor.catalogue_research_queue import (
    catalogue_overlay_sort_key,
    effective_catalogue_overlay_daily_cap,
    load_overlay_policy,
    plan_research_overlay_day,
    rank_catalogue_overlay_rows,
)
from value_investor.catalogue_universe import catalogue_home_market, iter_catalogue_buy_tier
from value_investor.complete_names import run_complete_names
from value_investor.decision_input_inventory import BIND_FIELDS
from value_investor.operating_decline_gate import refresh_operating_decline_gate
from value_investor.sector_headwind_gate import (
    assign_catalogue_sector,
    refresh_sector_headwind_gate,
)
from value_investor.strategy_book_signals import evaluate_market, repo_paths, universe_markets

AS_OF = datetime(2026, 12, 15, tzinfo=UTC)
FETCHED = "2026-12-01T00:00:00+00:00"
SCREEN = "2026-12-10T00:00:00+00:00"


def _state(handoffs: list[dict]) -> dict:
    return {"schema_version": 1, "handoffs": handoffs}


def _handoff(
    folder: str,
    *,
    signal: str = "buy",
    country: str = "US",
    isin: str = "US0000000001",
    set_aside: bool = False,
    awaiting: bool = False,
) -> dict:
    row = {
        "ticker": "T212",
        "name": folder,
        "isin": isin,
        "venue": "US",
        "yahoo": folder,
        "signal": signal,
        "isin_country": country,
        "queued_at": SCREEN,
        "finished_at": SCREEN,
    }
    if set_aside:
        row["set_aside"] = {"reason": "no_filing_source_us_otc"}
    if awaiting:
        row["filing_hold"] = {"reason": "awaiting_home_listing"}
    return row


def _write_index(sources: Path) -> None:
    filings = sources / "filings"
    filings.mkdir(parents=True, exist_ok=True)
    (filings / "filings_index.json").write_text(
        json.dumps(
            {
                "ticker": sources.parent.name,
                "fetched_at": FETCHED,
                "summary": {
                    "total": 2,
                    "with_body": 2,
                    "period_coverage": {
                        "annual": {"total": 1, "with_body": 1},
                        "interim": {"total": 1, "with_body": 1},
                    },
                },
            }
        ),
        encoding="utf-8",
    )


def _write_financials(sources: Path, *, operating: float = 200.0, capex: float = -50.0) -> None:
    sources.mkdir(parents=True, exist_ok=True)
    (sources / "financials_annual.json").write_text(
        json.dumps(
            {
                "ticker": sources.parent.name,
                "fetched_at": FETCHED,
                "cash_flow": {
                    "2024": {
                        "Operating Cash Flow": operating,
                        "Capital Expenditure": capex,
                    }
                },
            }
        ),
        encoding="utf-8",
    )


def _write_snapshot(
    sources: Path, *, signal: str = "buy", free_cashflow: float | None = 150.0
) -> None:
    payload: dict = {
        "signal": signal,
        "research_verdict": "accumulate",
        "adjusted_signal": "buy",
        "sector": "Technology",
    }
    if free_cashflow is not None:
        payload["free_cashflow"] = free_cashflow
    (sources / "screening_snapshot.json").write_text(json.dumps(payload), encoding="utf-8")


def _write_memo(sources: Path, *, verdict: str | None = "accumulate") -> None:
    payload: dict = {
        "created_at": "2026-12-10T00:00:00+00:00",
        "updated_at": "2026-12-10T00:00:00+00:00",
        "memo": "A memo.",
    }
    if verdict is not None:
        payload["research_verdict"] = verdict
    (sources.parent / "research.json").write_text(json.dumps(payload), encoding="utf-8")


def _plant(root: Path, folder: str, *, signal: str = "buy", **handoff_flags: bool) -> Path:
    sources = root / "catalogue_explorer" / "research" / folder / "sources"
    sources.mkdir(parents=True)
    return sources


def test_home_market_uses_isin_country_not_venue() -> None:
    assert catalogue_home_market("DE") == ("dax", "europe")
    assert catalogue_home_market("DK") == (None, "europe")
    assert catalogue_home_market("XX") == (None, None)


def test_inventory_complete_row_and_each_gap(tmp_path: Path) -> None:
    root = tmp_path / "library"
    complete = _plant(root, "PINS")
    _write_index(complete)
    _write_financials(complete)
    _write_snapshot(complete)
    _write_memo(complete)
    no_bodies = _plant(root, "NOBODIES")
    _write_financials(no_bodies)
    _write_snapshot(no_bodies)
    _write_memo(no_bodies)
    no_fcf = _plant(root, "NOFCF")
    _write_index(no_fcf)
    _write_snapshot(no_fcf, free_cashflow=None)
    _write_memo(no_fcf)
    no_overlay = _plant(root, "NOOVERLAY")
    _write_index(no_overlay)
    _write_financials(no_overlay)
    (no_overlay / "screening_snapshot.json").write_text(
        json.dumps({"signal": "buy", "free_cashflow": 150.0, "sector": "Technology"}),
        encoding="utf-8",
    )
    _write_memo(no_overlay, verdict=None)
    no_memo = _plant(root, "NOMEMO")
    _write_index(no_memo)
    _write_financials(no_memo)
    _write_snapshot(no_memo)
    state = _state(
        [
            _handoff("PINS"),
            _handoff("NOBODIES"),
            _handoff("NOFCF"),
            _handoff("NOOVERLAY"),
            _handoff("NOMEMO"),
            _handoff("ASIDE", set_aside=True),
            _handoff("WAIT", awaiting=True),
            _handoff("PINS", isin="VGG042401262"),
        ]
    )
    (root / "catalogue_explorer.json").write_text(json.dumps(state), encoding="utf-8")
    rows = {row["ticker"]: row for row in build_catalogue_rows(library_root=root, as_of=AS_OF)}
    assert "ASIDE" not in rows
    assert rows["WAIT"]["awaiting_home_listing"] is True
    assert rows["PINS"]["all_four_green"] is True
    assert all(rows["PINS"][field] for field in BIND_FIELDS)
    assert rows["NOBODIES"]["key_filing_bodies"] is False
    assert rows["NOFCF"]["fcf_basis_bound"] is False
    assert rows["NOOVERLAY"]["overlay_bound"] is False
    assert rows["NOMEMO"]["has_memo"] is False
    assert rows["NOMEMO"]["all_four_green"] is False
    store = tmp_path / "inventory.json"
    library_store = tmp_path / "library_decision_input_inventory.json"
    payload = run_catalogue_decision_input_inventory(
        library_root=root, store_path=store, as_of=AS_OF
    )
    assert payload["summary"]["buy_tier_names"] == 7
    assert payload["summary"]["all_four_green"] == 2
    assert payload["summary"]["shared_research_folder"] == 2
    assert sum(1 for row in payload["rows"] if row["ticker"] == "PINS") == 2
    assert not library_store.is_file()


def test_sector_mapping_falls_back_only_when_the_market_is_thin() -> None:
    sectors = {
        "sp500:Technology": {
            "verdict": "insufficient_data",
            "reasons": [{"code": "TOO_FEW_SECTOR_MEMBERS"}],
        },
        "region:north_america:Technology": {"verdict": "sound", "reasons": []},
        "dax:Banks": {
            "verdict": "insufficient_data",
            "reasons": [{"code": "EARNINGS_MISSING"}],
        },
        "region:europe:Banks": {
            "verdict": "insufficient_data",
            "reasons": [{"code": "TOO_FEW_SECTOR_MEMBERS"}],
        },
    }
    thin = assign_catalogue_sector(
        sector_label="Technology",
        home_market="sp500",
        region="north_america",
        sectors=sectors,
    )
    assert thin["sector_verdict"] == "sound"
    assert thin["sector_basis"] == "regional"
    other = assign_catalogue_sector(
        sector_label="Banks",
        home_market="dax",
        region="europe",
        sectors=sectors,
    )
    assert other["sector_verdict"] == "insufficient_data"
    assert other["sector_basis"] == "own_market"
    regional_gap = assign_catalogue_sector(
        sector_label="Banks",
        home_market=None,
        region="europe",
        sectors=sectors,
    )
    assert regional_gap["sector_verdict"] == "insufficient_data"
    missing = assign_catalogue_sector(
        sector_label=None,
        home_market="sp500",
        region="north_america",
        sectors=sectors,
    )
    assert missing["sector_verdict"] == "insufficient_data"
    assert missing["reason"] == "missing_sector"


def test_refresh_keeps_catalogue_out_of_live_sector_pools(tmp_path: Path) -> None:
    root = tmp_path / "library"
    sources = _plant(root, "PINS")
    _write_snapshot(sources)
    data = tmp_path / "docs" / "data"
    data.mkdir(parents=True)
    (data / "latest.json").write_text(json.dumps({"reports": []}), encoding="utf-8")
    (root / "catalogue_explorer.json").write_text(
        json.dumps(_state([_handoff("PINS")])),
        encoding="utf-8",
    )
    store = data / "sector_headwind_gate.json"
    payload = refresh_sector_headwind_gate(
        latest_path=data / "latest.json",
        library_root=root,
        market_status_path=data / "missing_status.json",
        store_path=store,
        as_of=AS_OF,
    )
    assert "PINS" not in (payload["names_by_market"].get("ftse350") or {})
    assert "PINS" not in (payload["names_by_market"].get("sp500") or {})
    assert payload["catalogue_names"]["PINS"]["sector_verdict"] in {
        "sound",
        "headwind",
        "insufficient_data",
    }


def test_decline_catalogue_rows_do_not_replace_live_names(tmp_path: Path) -> None:
    root = tmp_path / "library"
    sources = _plant(root, "PINS")
    _write_financials(sources, operating=0.0, capex=0.0)
    data = tmp_path / "docs" / "data"
    data.mkdir(parents=True)
    (data / "latest.json").write_text(
        json.dumps(
            {
                "reports": [
                    {
                        "ticker": "AAA.L",
                        "signal": "buy",
                        "financials": {
                            "statements": [
                                {
                                    "period_end": "2025-12-31",
                                    "operating_cash_flow": 10,
                                    "capital_expenditure": -1,
                                }
                            ]
                        },
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    (root / "catalogue_explorer.json").write_text(
        json.dumps(_state([_handoff("PINS")])),
        encoding="utf-8",
    )
    payload = refresh_operating_decline_gate(
        latest_path=data / "latest.json",
        library_root=root,
        store_path=data / "operating_decline_gate.json",
        persist=False,
        as_of=AS_OF,
    )
    assert "PINS" not in payload["names"]
    assert payload["catalogue_names"]["PINS"]["verdict"] in {
        "clear",
        "declining",
        "insufficient_data",
    }
    assert payload["names"]["AAA.L"]["market"] == "ftse350"


def test_overlay_queue_is_last_and_capped() -> None:
    rows = [
        {
            "ticker": "A",
            "signal": "buy",
            "key_filing_bodies": False,
            "overlay_bound": False,
            "fcf_basis_bound": True,
            "memo_present": True,
            "screen_row_present": True,
        },
        {
            "ticker": "B",
            "signal": "strong_buy",
            "key_filing_bodies": False,
            "overlay_bound": False,
            "fcf_basis_bound": True,
            "memo_present": True,
            "screen_row_present": True,
        },
        {
            "ticker": "C",
            "signal": "buy",
            "key_filing_bodies": True,
            "overlay_bound": False,
            "fcf_basis_bound": False,
            "memo_present": False,
            "screen_row_present": False,
        },
        {
            "ticker": "D",
            "signal": "strong_buy",
            "key_filing_bodies": True,
            "overlay_bound": False,
            "fcf_basis_bound": False,
            "memo_present": False,
            "screen_row_present": False,
        },
        {
            "ticker": "E",
            "signal": "buy",
            "key_filing_bodies": True,
            "overlay_bound": False,
            "fcf_basis_bound": True,
            "memo_present": True,
            "screen_row_present": True,
        },
        {
            "ticker": "DONE",
            "signal": "strong_buy",
            "key_filing_bodies": True,
            "overlay_bound": True,
            "decline_verdict": "clear",
            "sector_verdict": "sound",
            "fcf_basis_bound": True,
            "memo_present": True,
            "screen_row_present": True,
        },
        {
            "ticker": "DECL",
            "signal": "strong_buy",
            "key_filing_bodies": True,
            "overlay_bound": False,
            "decline_verdict": "declining",
            "sector_verdict": "sound",
        },
        {
            "ticker": "WIND",
            "signal": "strong_buy",
            "key_filing_bodies": True,
            "overlay_bound": False,
            "decline_verdict": "clear",
            "sector_verdict": "headwind",
        },
    ]
    for row in rows:
        row.setdefault("decline_verdict", "clear")
        row.setdefault("sector_verdict", "sound")
    ranked = [row["ticker"] for row in rank_catalogue_overlay_rows(rows)]
    assert ranked == ["D", "E", "C"]
    assert catalogue_overlay_sort_key(rows[3]) < catalogue_overlay_sort_key(rows[4])
    filled = plan_research_overlay_day(
        [{"name": "admitted_rememo", "picks": ["LIB"], "unfilled": False}],
        rows,
        daily_cap=2,
    )
    assert [row["ticker"] for row in filled["higher"]] == ["LIB"]
    assert [row["ticker"] for row in filled["catalogue"]] == ["D", "E"]
    assert filled["yielded"] is False
    assert [row["tier"] for row in filled["order"]] == ["admitted_rememo", "catalogue", "catalogue"]
    blocked = plan_research_overlay_day(
        [{"name": "weekday_rememo", "picks": [], "unfilled": True}],
        rows,
        daily_cap=10,
    )
    assert blocked["catalogue"] == []
    assert blocked["yielded"] is True
    assert blocked["blocked_by"] == ["weekday_rememo"]


def test_overlay_cap_boost_when_backlog_high_and_higher_tiers_green() -> None:
    policy = load_overlay_policy()
    cap, detail = effective_catalogue_overlay_daily_cap(
        policy,
        catalogue_backlog=600,
        higher_tiers=[{"name": "weekday_rememo", "picks": [], "unfilled": False}],
        remaining_weekly_ops_usd=100.0,
    )
    assert cap == 80
    assert detail["boost_active"] is True
    rows = [
        {
            "ticker": f"T{i}",
            "signal": "buy",
            "key_filing_bodies": True,
            "overlay_bound": False,
            "decline_verdict": "clear",
            "sector_verdict": "sound",
        }
        for i in range(90)
    ]
    filled = plan_research_overlay_day(
        [{"name": "admitted_rememo", "picks": [], "unfilled": False}],
        rows,
        daily_cap=cap,
    )
    assert filled["yielded"] is False
    assert len(filled["catalogue"]) == 80


def test_overlay_yield_still_blocks_boosted_cap_when_higher_tier_open() -> None:
    policy = load_overlay_policy()
    cap, detail = effective_catalogue_overlay_daily_cap(
        policy,
        catalogue_backlog=900,
        higher_tiers=[{"name": "weekday_rememo", "picks": [], "unfilled": False}],
        remaining_weekly_ops_usd=200.0,
    )
    assert detail["boost_active"] is True
    assert cap == 80
    rows = [
        {
            "ticker": "ONLY",
            "signal": "buy",
            "key_filing_bodies": True,
            "overlay_bound": False,
            "decline_verdict": "clear",
            "sector_verdict": "sound",
        }
    ]
    blocked = plan_research_overlay_day(
        [{"name": "weekday_rememo", "picks": [], "unfilled": True}],
        rows,
        daily_cap=cap,
    )
    assert blocked["yielded"] is True
    assert blocked["catalogue"] == []


def test_catalogue_charts_cap_boost_when_backlog_high_and_p1_green() -> None:
    cap, detail = effective_catalogue_charts_per_day(backlog=600, p1_waiting=False)
    assert cap == 80
    assert detail["boost_active"] is True


def test_overlay_weekly_ceiling_accounts_for_week_to_date_spend(tmp_path: Path) -> None:
    from value_investor.agent_model_policy import load_policy, save_policy
    from value_investor.catalogue_research_queue import (
        DEFAULT_WEEKLY_LLM_CAP_USD,
        record_catalogue_overlay_spend_usd,
    )

    policy_path = tmp_path / "policy.json"
    save_policy(load_policy(), policy_path)
    policy = load_overlay_policy()
    memo = float(policy["estimated_memo_usd"])
    boost_cap = 80
    spent_days = 3
    record_catalogue_overlay_spend_usd(
        spent_days * boost_cap * memo,
        policy_path=policy_path,
    )
    week_spent = spent_days * boost_cap * memo
    remaining_week = max(0.0, DEFAULT_WEEKLY_LLM_CAP_USD - week_spent)
    cap, detail = effective_catalogue_overlay_daily_cap(
        policy,
        catalogue_backlog=900,
        higher_tiers=[{"name": "weekday_rememo", "picks": [], "unfilled": False}],
        remaining_weekly_ops_usd=500.0,
        catalogue_overlay_spent_usd=week_spent,
    )
    assert detail["boost_active"] is True
    assert detail["catalogue_overlay_week_remaining_usd"] == round(remaining_week, 4)
    affordable = int(math.floor((remaining_week - 5.0) / memo))
    assert cap == max(0, min(boost_cap, affordable))
    assert cap < boost_cap


def _book_side(root: Path) -> Path:
    """Book scoreboard inputs. Kept local so a CI shard can load this file alone."""

    def write(path: Path, payload: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload), encoding="utf-8")

    ftse_rows = [
        {
            "ticker": f"F{i}.L",
            "signal": "buy",
            "key_filing_bodies": True,
            "fcf_basis_bound": True,
            "overlay_bound": True,
            "memo_recent": False,
            "in_buy_tier": True,
            "in_strategy_book": False,
        }
        for i in range(3)
    ]
    lib_rows = [
        {
            "ticker": f"L{i}",
            "signal": "buy",
            "market_id": "sp500",
            "signal_as_of": "2026-11-30T07:00:00+00:00",
            "key_filing_bodies": True,
            "fcf_basis_bound": True,
            "overlay_bound": i >= 4,
            "memo_recent": False,
            "fcf_basis_overlay": i % 2 == 0,
        }
        for i in range(6)
    ]
    write(root / "ftse.json", {"screen_run_at": "2026-11-30T07:00:00+00:00", "rows": ftse_rows})
    write(root / "lib.json", {"rows": lib_rows})
    tickers = [row["ticker"] for row in ftse_rows + lib_rows]
    write(
        root / "decline.json",
        {
            "names": {
                ticker: {
                    "verdict": "clear",
                    "checks": {"interim_revenue": {"evaluable": ticker.startswith("F")}},
                }
                for ticker in tickers
            }
        },
    )
    write(
        root / "sector.json",
        {
            "names_by_market": {
                "ftse350": {
                    row["ticker"]: {"sector_verdict": "sound", "sector_basis": "own_market"}
                    for row in ftse_rows
                },
                "sp500": {
                    row["ticker"]: {
                        "sector_verdict": "headwind",
                        "sector_basis": "regional",
                        "earnings_fallback_used": True,
                    }
                    for row in lib_rows
                },
            }
        },
    )
    charts = root / "charts"
    dates = [(date(2026, 9, 1) + timedelta(days=i)).isoformat() for i in range(160)]
    for ticker in tickers:
        write(charts / f"{ticker}.json", {"dates": dates})
    write(root / "book.json", {"episodes": [], "events": [], "counts": {}})
    return charts


def test_scoreboard_catalogue_line_is_separate(tmp_path: Path) -> None:
    charts = _book_side(tmp_path)
    day = date(2026, 12, 15)
    before = run_complete_names(
        store_path=tmp_path / "complete_names.json",
        ftse_inventory_path=tmp_path / "ftse.json",
        library_inventory_path=tmp_path / "lib.json",
        decline_path=tmp_path / "decline.json",
        sector_path=tmp_path / "sector.json",
        strategy_book_path=tmp_path / "book.json",
        charts_dir=charts,
        workflows_dir=tmp_path / "workflows",
        archive_status_path=tmp_path / "archive_status.json",
        archive_run_path=tmp_path / "archive_run.json",
        archive_miss_rate_path=tmp_path / "archive_miss.json",
        archive_persistence_path=tmp_path / "archive_persistence.json",
        as_of=day,
        now=datetime(2026, 12, 15, 12, tzinfo=UTC),
    )
    catalogue = tmp_path / "catalogue_inventory.json"
    catalogue.write_text(
        json.dumps(
            {
                "rows": [
                    {
                        "ticker": "PINS",
                        "market_id": "sp500",
                        "signal": "buy",
                        "signal_as_of": "2026-12-10T00:00:00+00:00",
                        "key_filing_bodies": True,
                        "fcf_basis_bound": True,
                        "overlay_bound": True,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    decline = json.loads((tmp_path / "decline.json").read_text(encoding="utf-8"))
    decline["catalogue_names"] = {"PINS": {"verdict": "clear"}}
    (tmp_path / "decline.json").write_text(json.dumps(decline), encoding="utf-8")
    sector = json.loads((tmp_path / "sector.json").read_text(encoding="utf-8"))
    sector["catalogue_names"] = {"PINS": {"sector_verdict": "sound", "sector_basis": "regional"}}
    (tmp_path / "sector.json").write_text(json.dumps(sector), encoding="utf-8")
    dates = [(date(2026, 11, 1) + timedelta(days=i)).isoformat() for i in range(45)]
    catalogue_charts = tmp_path / "catalogue_charts"
    catalogue_charts.mkdir()
    (catalogue_charts / "PINS.json").write_text(json.dumps({"dates": dates}), encoding="utf-8")
    (charts / "PINS.json").write_text(json.dumps({"dates": dates[:5]}), encoding="utf-8")
    after = run_complete_names(
        store_path=tmp_path / "after.json",
        ftse_inventory_path=tmp_path / "ftse.json",
        library_inventory_path=tmp_path / "lib.json",
        catalogue_inventory_path=catalogue,
        decline_path=tmp_path / "decline.json",
        sector_path=tmp_path / "sector.json",
        strategy_book_path=tmp_path / "book.json",
        charts_dir=charts,
        catalogue_charts_dir=catalogue_charts,
        workflows_dir=tmp_path / "workflows",
        archive_status_path=tmp_path / "archive_status.json",
        archive_run_path=tmp_path / "archive_run.json",
        archive_miss_rate_path=tmp_path / "archive_miss.json",
        archive_persistence_path=tmp_path / "archive_persistence.json",
        as_of=day,
        now=datetime(2026, 12, 15, 12, tzinfo=UTC),
    )
    assert after["today"]["scope"] == before["today"]["scope"]
    assert after["today"]["complete"] == before["today"]["complete"]
    assert after["catalogue"]["scope"] == 1
    assert after["catalogue"]["complete"] == 1
    assert after["catalogue"]["separate_from_book"] is True
    assert "PINS" not in {row["ticker"] for row in after["rows"]}


def test_v0_candidate_set_ignores_catalogue_verdicts(tmp_path: Path) -> None:
    assert "catalogue" not in universe_markets(tmp_path / "missing-status.json")
    history = tmp_path / "docs" / "data" / "history"
    history.mkdir(parents=True)
    (history / "run_20261201_120000.json").write_text(
        json.dumps(
            {
                "run_at": "2026-12-01T12:00:00+00:00",
                "reports": [
                    {"ticker": "AAA.L", "signal": "buy"},
                    {"ticker": "BBB.L", "signal": "hold"},
                ],
            }
        ),
        encoding="utf-8",
    )
    bare_decline = {
        "as_of": "2026-12-01",
        "names": {"AAA.L": {"verdict": "clear", "market": "ftse350"}},
    }
    bare_sector = {
        "as_of": "2026-12-01",
        "names_by_market": {
            "ftse350": {"AAA.L": {"sector_verdict": "sound", "sector_basis": "own_market"}}
        },
    }
    with_catalogue_decline = {
        **bare_decline,
        "catalogue_names": {
            "AAA.L": {"verdict": "declining", "market": "catalogue"},
            "ZZZ": {"verdict": "clear", "market": "catalogue"},
        },
    }
    with_catalogue_sector = {
        **bare_sector,
        "catalogue_names": {
            "AAA.L": {"sector_verdict": "headwind"},
            "ZZZ": {"sector_verdict": "sound"},
        },
        "names_by_market": {
            **bare_sector["names_by_market"],
            "catalogue": {"ZZZ": {"sector_verdict": "sound"}},
        },
    }

    def tickers(decline: dict, sector: dict) -> list[tuple]:
        signals = evaluate_market(
            "ftse350",
            date(2026, 12, 2),
            paths=repo_paths(tmp_path),
            decline_payload=decline,
            sector_payload=sector,
            load_stores=False,
        )
        return [
            (
                name.ticker,
                name.checks["part2_decline"].passed,
                name.checks["part2_decline"].reason,
                name.checks["part3_sector"].passed,
                name.checks["part3_sector"].reason,
            )
            for name in signals.names
        ]

    bare = tickers(bare_decline, bare_sector)
    mixed = tickers(with_catalogue_decline, with_catalogue_sector)
    assert [row[0] for row in bare] == ["AAA.L"]
    assert mixed == bare


def test_home_listing_yahoo_is_preferred_when_the_store_has_one() -> None:
    identity = {"t212_ticker": "AMCl_EQ", "yahoo": "AMC.L", "ticker": "AMC.L"}
    assert quote_yahoo(identity, {}) == "AMC.L"
    assert quote_yahoo(identity, {"AMCl_EQ": "AMCL.L"}) == "AMCL.L"
    assert quote_yahoo(identity, {"AMCL_EQ": "AMCL.L"}) == "AMCL.L"


def test_upper_home_listing_sets_quote_and_known_market(tmp_path: Path) -> None:
    root = tmp_path / "library"
    root.mkdir()
    (root / "catalogue_home_listings.json").write_text(
        json.dumps(
            {
                "rows": {
                    "PINSU_EQ": {
                        "resolved": True,
                        "home_yahoo": "PINS.HOME",
                        "library_market": "sp500",
                    },
                    "NOPES_EQ": {
                        "resolved": True,
                        "home_yahoo": "NOPE.X",
                        "library_market": "not_a_market",
                    },
                    "SKIP_EQ": {
                        "resolved": False,
                        "home_yahoo": "SKIP",
                        "library_market": "dax",
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    rows = load_resolved_home_rows(root)
    pins = {
        "t212_ticker": "PINSu_EQ",
        "yahoo": "PINS",
        "home_market": "dax",
        "home_region": "europe",
    }
    apply_home_listing(pins, rows)
    assert pins["quote_yahoo"] == "PINS.HOME"
    assert pins["home_market"] == "sp500"
    assert pins["home_region"] == "north_america"
    nope = {"t212_ticker": "NOPEs_EQ", "home_market": "dax", "home_region": "europe"}
    apply_home_listing(nope, rows)
    assert nope["quote_yahoo"] == "NOPE.X"
    assert nope["home_market"] == "dax"
    assert nope["home_region"] == "europe"
    skip = {"t212_ticker": "SKIP_EQ", "home_market": "dax", "home_region": "europe"}
    apply_home_listing(skip, rows)
    assert "quote_yahoo" not in skip
    assert skip["home_market"] == "dax"


def test_sector_score_uses_resolved_library_market(tmp_path: Path) -> None:
    root = tmp_path / "library"
    sources = _plant(root, "PINS")
    _write_snapshot(sources)
    data = tmp_path / "docs" / "data"
    data.mkdir(parents=True)
    (data / "latest.json").write_text(json.dumps({"reports": []}), encoding="utf-8")
    handoff = _handoff("PINS", country="DE")
    handoff["t212_ticker"] = "PINSu_EQ"
    (root / "catalogue_explorer.json").write_text(
        json.dumps(_state([handoff])),
        encoding="utf-8",
    )
    (root / "catalogue_home_listings.json").write_text(
        json.dumps(
            {
                "rows": {
                    "PINSU_EQ": {
                        "resolved": True,
                        "home_yahoo": "PINS",
                        "library_market": "sp500",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    payload = refresh_sector_headwind_gate(
        latest_path=data / "latest.json",
        library_root=root,
        market_status_path=data / "missing_status.json",
        store_path=data / "sector_headwind_gate.json",
        as_of=AS_OF,
    )
    assert payload["catalogue_names"]["PINS"]["home_market"] == "sp500"
    assert payload["catalogue_names"]["PINS"]["region"] == "north_america"


def test_sector_label_cache_keeps_a_failure_as_missing(tmp_path: Path) -> None:
    root = tmp_path / "library"
    sources = _plant(root, "PINS")
    _write_snapshot(sources)
    sources_b = _plant(root, "NOPE")
    _write_snapshot(sources_b)
    pins = _handoff("PINS")
    pins["t212_ticker"] = "PINSu_EQ"
    nope = _handoff("NOPE")
    nope["t212_ticker"] = "NOPEu_EQ"
    (root / "catalogue_explorer.json").write_text(
        json.dumps(_state([pins, nope])),
        encoding="utf-8",
    )
    (root / "catalogue_home_listings.json").write_text(
        json.dumps(
            {
                "rows": {
                    "PINSu_EQ": {"resolved": True, "home_yahoo": "PINS.HOME"},
                }
            }
        ),
        encoding="utf-8",
    )
    cache = tmp_path / "labels.json"
    calls: list[str] = []

    def fetcher(yahoo: str) -> dict:
        calls.append(yahoo)
        if yahoo == "NOPE":
            raise RuntimeError("yahoo down")
        return {"sector": "Technology", "industry": "Software"}

    first = refresh_catalogue_sector_labels(
        root, cache_path=cache, cap=10, now=AS_OF, fetcher=fetcher
    )
    assert first["rows"]["PINS"]["sector"] == "Technology"
    assert first["rows"]["PINS"]["yahoo"] == "PINS.HOME"
    assert first["rows"]["PINS"]["ok"] is True
    assert first["rows"]["NOPE"]["sector"] is None
    assert first["rows"]["NOPE"]["ok"] is False
    assert calls == ["NOPE", "PINS.HOME"]
    calls = []

    def again(yahoo: str) -> dict:
        calls.append(yahoo)
        return {"sector": "Energy", "industry": "Oil"}

    second = refresh_catalogue_sector_labels(
        root, cache_path=cache, cap=10, now=AS_OF, fetcher=again
    )
    assert calls == []
    assert second["rows"]["PINS"]["sector"] == "Technology"
    from value_investor.catalogue_profiles import apply_sector_labels
    from value_investor.sector_headwind_gate import score_catalogue_sectors

    members = [
        {
            "ticker": "PINS",
            "sector": None,
            "home_market": "sp500",
            "home_region": "north_america",
        }
    ]
    apply_sector_labels(members, second["rows"])
    scored = score_catalogue_sectors(
        members,
        {
            "sp500:Technology": {
                "verdict": "insufficient_data",
                "reasons": [{"code": "TOO_FEW_SECTOR_MEMBERS"}],
            },
            "region:north_america:Technology": {"verdict": "sound", "reasons": []},
        },
    )
    assert scored["PINS"]["sector_verdict"] == "sound"
    assert scored["PINS"]["sector_basis"] == "regional"
    assert scored["PINS"]["industry"] == "Software"


def test_catalogue_charts_wait_while_the_book_budget_is_short(tmp_path: Path) -> None:
    root = tmp_path / "library"
    _plant(root, "PINS")
    _plant(root, "ZZZ")
    (root / "catalogue_explorer.json").write_text(
        json.dumps(_state([_handoff("PINS"), _handoff("ZZZ", signal="strong_buy")])),
        encoding="utf-8",
    )
    charts = tmp_path / "charts"
    inventory = [
        {"ticker": "ZZZ", "key_filing_bodies": True},
        {"ticker": "PINS", "key_filing_bodies": False},
    ]
    waiting = plan_catalogue_charts(
        root,
        chart_dir=charts,
        cap=10,
        p1_waiting=True,
        now=AS_OF,
        inventory_rows=inventory,
    )
    assert waiting["selected"] == []
    assert waiting["yielded"] is True
    assert waiting["backlog"] == 2
    ready = plan_catalogue_charts(
        root,
        chart_dir=charts,
        cap=1,
        p1_waiting=False,
        now=AS_OF,
        inventory_rows=inventory,
    )
    assert [row["ticker"] for row in ready["selected"]] == ["ZZZ"]
    assert ready["backlog"] == 2


def test_left_tier_handoffs_drop_out_of_catalogue_inventory_scope() -> None:
    state = _state(
        [
            {
                "t212_ticker": "ACTIVE_US_EQ",
                "yahoo": "ACTIVE",
                "name": "Active",
                "signal": "buy",
                "status": "done",
                "queued_at": SCREEN,
            },
            {
                "t212_ticker": "LEFT_US_EQ",
                "yahoo": "LEFT",
                "name": "Left",
                "signal": "hold",
                "status": "left_tier",
                "left_tier_at": "2026-12-16",
                "queued_at": SCREEN,
            },
        ]
    )
    scoped = iter_catalogue_buy_tier(state)
    assert [row["t212_ticker"] for row in scoped] == ["ACTIVE_US_EQ"]


def test_left_tier_handoffs_omitted_from_bind_inventory_rows(tmp_path: Path) -> None:
    root = tmp_path / "library"
    root.mkdir()
    (root / "catalogue_explorer.json").write_text(
        json.dumps(
            _state(
                [
                    {
                        "t212_ticker": "ACTIVE_US_EQ",
                        "yahoo": "ACTIVE",
                        "name": "Active",
                        "signal": "buy",
                        "status": "done",
                        "isin": "US0000000001",
                        "queued_at": SCREEN,
                    },
                    {
                        "t212_ticker": "LEFT_US_EQ",
                        "yahoo": "LEFT",
                        "name": "Left",
                        "signal": "hold",
                        "status": "left_tier",
                        "left_tier_at": "2026-12-16",
                        "isin": "US0000000002",
                        "queued_at": SCREEN,
                    },
                ]
            )
        ),
        encoding="utf-8",
    )
    rows = build_catalogue_rows(library_root=root, as_of=AS_OF)
    assert [row["t212_ticker"] for row in rows] == ["ACTIVE_US_EQ"]
