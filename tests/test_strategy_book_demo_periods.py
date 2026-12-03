"""Strategy-book demo mirror periods: a practice-account reset starts a new ledger period.

HTTP is mocked. No test opens a network connection.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from value_investor import strategy_book_demo_periods as periods
from value_investor.ops_monitor import check_strategy_book_demo_mirror
from value_investor.strategy_book_demo_mirror import (
    DEMO_KEY_ENV,
    DEMO_SECRET_ENV,
    TITLE_PERIOD,
    TITLE_RESET_SUSPECTED,
    episode_in_period,
    findings_from_ledger,
    ingest_statement,
    main,
    reconcile,
    run_mirror,
    slippage_dashboard_strip,
)
from value_investor.t212_client import DEMO_BASE

REPO = Path(__file__).resolve().parents[1]
RESET = datetime(2026, 12, 2, 18, 0, tzinfo=UTC)
LONDON_SLOT = datetime(2026, 12, 3, 16, 10, tzinfo=UTC)
ENV = {DEMO_KEY_ENV: "demo-key", DEMO_SECRET_ENV: "demo-secret"}
PRE_EPISODE = "ftse350:FOUR.L:primary:2026-12-01"
NEW_SIGNAL = "2026-12-02"
NEW_EPISODE = f"ftse350:MEGP.L:primary:{NEW_SIGNAL}"


class FakeTransport:
    """In-memory demo host."""

    def __init__(self) -> None:
        self.base = DEMO_BASE
        self.summary: dict = {"currency": "GBP", "id": 1}
        self.position_rows: list[dict] = []
        self.pending: list[dict] = []
        self.history: list[dict] = []
        self.dividends: list[dict] = []
        self.transactions: list[dict] = []
        self.limit_orders: list[dict] = []
        self.market_orders: list[dict] = []

    def account_summary(self) -> dict:
        return dict(self.summary)

    def pending_orders(self) -> list[dict]:
        return list(self.pending)

    def positions(self) -> list[dict]:
        return list(self.position_rows)

    def history_orders(self) -> list[dict]:
        return list(self.history)

    def history_dividends(self) -> list[dict]:
        return list(self.dividends)

    def history_transactions(self) -> list[dict]:
        return list(self.transactions)

    def cancel(self, order_id: object) -> dict:
        return {"id": order_id}

    def place_limit(self, body: dict) -> dict:
        self.limit_orders.append(body)
        return {"id": 500 + len(self.limit_orders), "status": "NEW", "filledQuantity": 0}

    def place_market(self, body: dict) -> dict:
        self.market_orders.append(body)
        return {"id": 900 + len(self.market_orders), "status": "NEW", "filledQuantity": 0}


def _write(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _hit(ticker: str, t212: str) -> dict:
    return {
        "ticker": ticker,
        "t212_ticker": t212,
        "t212_currency": "GBX",
        "basis": "catalogue_hit",
        "tradable_on_t212": True,
        "updated_at": "2026-11-30",
    }


def _world(root: Path) -> None:
    """One pre-reset open episode with an exit signal, one pre-reset open episode, one new signal."""
    _write(
        root / "docs/data/library/t212_coverage/by_market/ftse350.json",
        {
            "rows": [
                _hit("FOUR.L", "FOURl_EQ"),
                _hit("MEGP.L", "PHTMl_EQ"),
                _hit("CKN.L", "CKNl_EQ"),
            ]
        },
    )
    for ticker, close in (("FOUR.L", 4066.0), ("MEGP.L", 103.4), ("CKN.L", 50.0)):
        _write(
            root / "docs/data/charts" / f"{ticker}.json",
            {
                "ticker": ticker,
                "currency": "GBP",
                "as_of": "2026-12-02T19:00:00+00:00",
                "dates": ["2026-12-01", NEW_SIGNAL],
                "closes": [close, close],
            },
        )
    _write(
        root / "docs/data/strategy_book_observe.json",
        {
            "registration_id": "owner-strategy-book-v0",
            "data_commit": "abc123",
            "generated_at": "2026-12-02T21:30:00+00:00",
            "events": [
                {
                    "kind": "pending_fill",
                    "market": "ftse350",
                    "ticker": "MEGP.L",
                    "column": "primary",
                    "session": NEW_SIGNAL,
                }
            ],
            "episodes": [
                {
                    "episode_id": PRE_EPISODE,
                    "market": "ftse350",
                    "ticker": "FOUR.L",
                    "column": "primary",
                    "status": "open",
                    "signal_session": "2026-12-01",
                    "fill_session": "2026-12-02",
                    "return_entry_fill": 4066.0,
                    "pending_exit": True,
                    "exit_signal_session": NEW_SIGNAL,
                    "t212_listed": True,
                },
                {
                    "episode_id": "ftse350:CKN.L:primary:2026-11-20",
                    "market": "ftse350",
                    "ticker": "CKN.L",
                    "column": "primary",
                    "status": "open",
                    "signal_session": "2026-11-20",
                    "fill_session": "2026-11-23",
                    "return_entry_fill": 50.0,
                    "t212_listed": True,
                },
            ],
        },
    )


def _registry(root: Path) -> None:
    registry, changed = periods.record_period_start(
        periods.empty_registry(),
        reset_at=RESET,
        reason="account_reset",
        now=datetime(2026, 12, 2, 18, 30, tzinfo=UTC),
    )
    assert changed
    periods.write_registry(root, registry)


def _fill(event_id: str, episode: str, ticker: str, side: str, at: str, qty: float = 1.0) -> dict:
    return {
        "event_id": event_id,
        "type": "fill",
        "episode_id": episode,
        "client_order_ref": f"sbdemo:{episode}:entry",
        "fill_id": event_id.split(":")[-1],
        "t212_ticker": ticker,
        "side": side,
        "quantity": qty,
        "price": 100.0,
        "currency": "GBX",
        "filled_at": at,
        "cash": -1.0,
        "cash_currency": "GBP",
        "leg": "entry",
        "timing": "on_time",
        "slippage": {"status": "measured", "slippage_pct": 0.01},
    }


def _period_one_ledger() -> dict:
    """Period 1 as of the last run before the reset, plus rows a later run added after it."""
    pre_fill = _fill("fill:1", PRE_EPISODE, "FOURl_EQ", "BUY", "2026-12-02T16:25:00Z", 0.02)
    ckn_fill = _fill(
        "fill:2", "ftse350:CKN.L:primary:2026-11-20", "CKNl_EQ", "BUY", "2026-11-23T16:20:00Z", 2
    )
    deposit = {
        "event_id": "transaction:dep1",
        "type": "transaction",
        "reference": "dep1",
        "transaction_type": "DEPOSIT",
        "cash": 5000.0,
        "currency": "GBP",
        "date_time": "2026-11-11T10:36:29Z",
    }
    new_fill = _fill("fill:3", NEW_EPISODE, "PHTMl_EQ", "BUY", "2026-12-03T16:20:00Z", 0.9)
    return {
        "schema_version": 1,
        "generated_at": "2026-12-02T17:53:37+00:00",
        "demo_credentials_present": True,
        "plans": [{"client_order_ref": f"sbdemo:{PRE_EPISODE}:entry", "action": "filled"}],
        "orders": [
            {
                "client_order_ref": f"sbdemo:{PRE_EPISODE}:entry",
                "episode_id": PRE_EPISODE,
                "leg": "entry",
                "market": "ftse350",
                "status": "placed",
                "fill_session": "2026-12-02",
                "submitted_at": "2026-12-02T15:50:00+00:00",
            },
            {
                "client_order_ref": f"sbdemo:{PRE_EPISODE}:exit",
                "episode_id": PRE_EPISODE,
                "leg": "exit",
                "market": "ftse350",
                "status": "rejected",
                "fill_session": "2026-12-03",
                "submitted_at": "2026-12-03T15:55:00+00:00",
            },
            {
                "client_order_ref": f"sbdemo:{NEW_EPISODE}:entry",
                "episode_id": NEW_EPISODE,
                "leg": "entry",
                "market": "ftse350",
                "t212_ticker": "PHTMl_EQ",
                "side": "BUY",
                "quantity": 0.9,
                "status": "placed",
                "broker_order_id": 41,
                "fill_session": "2026-12-03",
                "submitted_at": "2026-12-03T15:55:00+00:00",
            },
        ],
        "fills": [pre_fill, ckn_fill, new_fill],
        "ledger": [
            deposit,
            pre_fill,
            ckn_fill,
            new_fill,
            {
                "event_id": "delisting:CKNl_EQ",
                "type": "delisting",
                "t212_ticker": "CKNl_EQ",
                "ledger_quantity": 2,
            },
        ],
        "reconciliation": {"status": "match", "diffs": [], "gaps": []},
    }


def test_strategy_book_demo_period_split_archives_and_carries(tmp_path: Path) -> None:
    _world(tmp_path)
    _registry(tmp_path)
    prior = _period_one_ledger()
    prior["quantity_precision"] = {"FOURl_EQ": {"decimals": 3}}
    prior["account_cash"] = {"currency": "GBP", "available_to_trade": 12.5}
    _write(tmp_path / "docs/data/strategy_book_demo_ledger.json", prior)

    store = run_mirror(
        repo_root=tmp_path, now=datetime(2026, 12, 3, 17, 45, tzinfo=UTC), apply=True
    )
    assert store["quantity_precision"] == {"FOURl_EQ": {"decimals": 3}}
    assert store.get("account_cash") is None

    archive = json.loads(
        (tmp_path / "docs/data/strategy_book_demo_periods/period_1.json").read_text("utf-8")
    )
    assert archive["archived"] is True
    assert archive["period"]["period_id"] == 1
    assert archive["period"]["ended_at"] == RESET.isoformat()
    assert archive["period"]["end_reason"] == "account_reset"
    assert archive["reconciliation"]["status"] == "match"
    assert archive["reconciliation"]["as_of"] == "2026-12-02T17:53:37+00:00"
    assert {row["event_id"] for row in archive["fills"]} == {"fill:1", "fill:2"}
    assert {row["event_id"] for row in archive["ledger"]} == {
        "transaction:dep1",
        "fill:1",
        "fill:2",
        "delisting:CKNl_EQ",
    }
    assert [row["client_order_ref"] for row in archive["orders"]] == [f"sbdemo:{PRE_EPISODE}:entry"]
    assert [row["client_order_ref"] for row in archive["after_end"]["orders"]] == [
        f"sbdemo:{PRE_EPISODE}:exit"
    ]
    closed = archive["closed_summary"]
    assert closed["fills"] == 2
    assert closed["slippage"]["measured_count"] == 2
    assert closed["transactions_by_type"] == {"DEPOSIT": 5000.0}
    assert closed["open_positions_at_end"] == 2

    assert store["period"]["period_id"] == 2
    assert store["period"]["started_at"] == RESET.isoformat()
    assert [row["event_id"] for row in store["fills"]] == ["fill:3"]
    assert [row["event_id"] for row in store["ledger"]] == ["fill:3"]
    assert [row["client_order_ref"] for row in store["orders"]] == [f"sbdemo:{NEW_EPISODE}:entry"]
    assert store["slippage"]["measured_count"] == 1
    assert store["prior_periods"][0]["period_id"] == 1
    assert store["prior_periods"][0]["fills"] == 2
    new_entry = next(
        row for row in store["plans"] if row["client_order_ref"] == f"sbdemo:{NEW_EPISODE}:entry"
    )
    assert new_entry["action"] != "would_place"

    on_disk = json.loads((tmp_path / "docs/data/strategy_book_demo_ledger.json").read_text("utf-8"))
    assert on_disk["period"]["period_id"] == 2
    strip = json.loads((tmp_path / "docs/data/strategy_book_demo_slippage.json").read_text("utf-8"))
    assert strip == slippage_dashboard_strip(on_disk)
    assert strip["period"]["period_id"] == 2
    assert strip["prior_periods"][0]["reconciliation"] == "match"

    again = run_mirror(
        repo_root=tmp_path, now=datetime(2026, 12, 3, 21, 30, tzinfo=UTC), apply=True
    )
    assert len(again["prior_periods"]) == 1
    assert [row["event_id"] for row in again["fills"]] == ["fill:3"]


def test_strategy_book_demo_existing_archive_is_kept_and_late_rows_go_after_end(
    tmp_path: Path,
) -> None:
    _world(tmp_path)
    _registry(tmp_path)
    ledger = _period_one_ledger()
    archived = {
        **ledger,
        "orders": ledger["orders"][:1],
        "fills": ledger["fills"][:2],
        "ledger": ledger["ledger"][:3],
        "period": {"period_id": 1, "ended_at": RESET.isoformat()},
        "closed_summary": {"period_id": 1, "fills": 2, "ended_at": RESET.isoformat()},
    }
    path = tmp_path / "docs/data/strategy_book_demo_periods/period_1.json"
    _write(path, archived)
    _write(tmp_path / "docs/data/strategy_book_demo_ledger.json", ledger)

    store = run_mirror(
        repo_root=tmp_path, now=datetime(2026, 12, 3, 17, 45, tzinfo=UTC), apply=True
    )

    after = json.loads(path.read_text("utf-8"))
    assert after["closed_summary"] == archived["closed_summary"]
    assert len(after["fills"]) == 2
    assert {row["event_id"] for row in after["after_end"]["ledger"]} == {"delisting:CKNl_EQ"}
    assert [row["client_order_ref"] for row in after["after_end"]["orders"]] == [
        f"sbdemo:{PRE_EPISODE}:exit"
    ]
    assert [
        {key: value for key, value in row.items() if key != "paper"}
        for row in store["prior_periods"]
    ] == [archived["closed_summary"]]
    assert [row["event_id"] for row in store["fills"]] == ["fill:3"]


def test_strategy_book_demo_pre_period_episodes_are_not_mirrored(tmp_path: Path) -> None:
    _world(tmp_path)
    _registry(tmp_path)
    fake = FakeTransport()
    fake.summary = {"currency": "GBP", "cash": {"availableToTrade": 10000.0}, "totalValue": 10000.0}

    store = run_mirror(
        repo_root=tmp_path,
        now=LONDON_SLOT,
        apply=True,
        place=True,
        transport=fake,
        env=ENV,
        min_interval_s=0,
    )

    by_ref = {row["client_order_ref"]: row for row in store["plans"]}
    exit_plan = by_ref[f"sbdemo:{PRE_EPISODE}:exit"]
    assert exit_plan["action"] == "not_mirrored"
    assert exit_plan["reason"] == periods.BEFORE_PERIOD_START
    catchup = by_ref["sbdemo:ftse350:CKN.L:primary:2026-11-20:entry_catchup"]
    assert catchup["action"] == "not_mirrored"
    assert catchup["reason"] == periods.BEFORE_PERIOD_START
    assert fake.market_orders == []
    assert all(float(body["quantity"]) > 0 for body in fake.limit_orders)
    assert [body["ticker"] for body in fake.limit_orders] == ["PHTMl_EQ"]
    assert by_ref[f"sbdemo:{NEW_EPISODE}:entry"]["action"] == "placed"
    assert store["reconciliation"]["status"] == "match"


def test_strategy_book_demo_episode_in_period_uses_the_fill_session_close() -> None:
    episodes = {
        "ftse350:A.L:primary:2026-12-01": {"market": "ftse350", "fill_session": "2026-12-02"},
        "nasdaq100:MSFT:primary:2026-12-01": {"market": "nasdaq100", "fill_session": "2026-12-02"},
    }
    assert not episode_in_period("ftse350:A.L:primary:2026-12-01", episodes, RESET)
    assert episode_in_period("nasdaq100:MSFT:primary:2026-12-01", episodes, RESET)
    assert episode_in_period("ftse350:B.L:primary:2026-12-02", {}, RESET)
    assert not episode_in_period("garbage", {}, RESET)
    assert episode_in_period("garbage", {}, None)


def test_strategy_book_demo_reconciliation_is_scoped_to_the_period(tmp_path: Path) -> None:
    _world(tmp_path)
    _registry(tmp_path)
    fake = FakeTransport()
    fake.history = [
        {
            "order": {"id": 3, "ticker": "FOURl_EQ", "side": "BUY", "status": "FILLED"},
            "fill": {
                "id": 7001,
                "price": 4066.0,
                "quantity": 0.02,
                "filledAt": "2026-12-02T16:25:00Z",
                "type": "TRADE",
                "walletImpact": {"netValue": -0.81, "currency": "GBP"},
            },
        }
    ]
    fake.transactions = [
        {"reference": "dep1", "amount": 5000.0, "currency": "GBP", "dateTime": "2026-11-11T10:36Z"},
        {
            "reference": "reset-1",
            "amount": 10000.0,
            "currency": "GBP",
            "dateTime": "2026-12-02T18:01:00Z",
            "type": "PRACTICE_RESET",
        },
    ]
    fake.dividends = [
        {"reference": "div-old", "amount": 1.2, "currency": "GBP", "paidOn": "2026-11-20"}
    ]

    store = run_mirror(
        repo_root=tmp_path,
        now=datetime(2026, 12, 3, 9, 0, tzinfo=UTC),
        apply=True,
        place=True,
        transport=fake,
        env=ENV,
        min_interval_s=0,
    )

    recon = store["reconciliation"]
    assert recon["status"] == "match", recon
    assert recon["period_scope"]["dropped_before_start"] == {
        "history_orders": 1,
        "dividends": 1,
        "transactions": 1,
    }
    assert [row["event_id"] for row in store["ledger"]] == ["transaction:reset-1"]
    assert store["ledger"][0]["transaction_type"] == "PRACTICE_RESET"


def test_strategy_book_demo_opening_cash_is_read_once(tmp_path: Path) -> None:
    _world(tmp_path)
    _registry(tmp_path)
    fake = FakeTransport()
    fake.summary = {
        "currency": "GBP",
        "cash": {"availableToTrade": 10000.0, "reservedForOrders": 0, "inPies": 0},
        "totalValue": 10000.0,
    }
    when = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)
    store = run_mirror(
        repo_root=tmp_path,
        now=when,
        apply=True,
        place=True,
        transport=fake,
        env=ENV,
        min_interval_s=0,
    )
    opening = store["period"]["opening_cash"]
    assert opening["cash"] == 10000.0
    assert opening["currency"] == "GBP"
    assert opening["total_value"] == 10000.0
    assert opening["exact"] is True
    assert opening["observed_at"] == when.isoformat()
    assert store["account_cash"]["available_to_trade"] == 10000.0

    fake.summary["cash"]["availableToTrade"] = 9900.0
    later = run_mirror(
        repo_root=tmp_path,
        now=datetime(2026, 12, 3, 10, 0, tzinfo=UTC),
        apply=True,
        place=True,
        transport=fake,
        env=ENV,
        min_interval_s=0,
    )
    assert later["period"]["opening_cash"] == opening
    assert later["account_cash"]["available_to_trade"] == 9900.0
    finding = next(row for row in findings_from_ledger(later) if row["title"] == TITLE_PERIOD)
    assert "Period 2 since 2026-12-02T18:00:00+00:00" in finding["summary"]
    assert "opening cash 10000.0 GBP" in finding["summary"]
    assert finding["auto_fixable"] is False


def test_strategy_book_demo_opening_cash_estimate_backs_out_earlier_fills() -> None:
    snapshot = {"currency": "GBP", "available_to_trade": 9800.0, "reserved_for_orders": 0.0}
    events = [
        {"type": "fill", "side": "BUY", "cash": 250.0, "cash_currency": "GBP"},
        {"type": "fill", "side": "SELL", "cash": -50.0, "cash_currency": "GBP"},
        {"type": "transaction", "cash": 10000.0, "currency": "GBP"},
    ]
    opening = periods.opening_cash(snapshot, events, RESET)
    assert opening["exact"] is False
    assert opening["fills_before_observation"] == 2
    assert opening["cash"] == 9800.0
    assert opening["estimated_cash"] == 10000.0
    foreign = [{"type": "fill", "side": "BUY", "cash": 10.0, "cash_currency": "USD"}]
    assert periods.opening_cash(snapshot, foreign, RESET)["estimated_cash"] is None
    assert periods.opening_cash(snapshot, [], RESET)["estimated_cash"] is None


def _held_ledger(cash: float | None) -> dict:
    ledger = {
        "schema_version": 1,
        "generated_at": "2026-12-02T17:53:37+00:00",
        "demo_credentials_present": True,
        "orders": [
            {
                "client_order_ref": f"sbdemo:{PRE_EPISODE}:entry",
                "episode_id": PRE_EPISODE,
                "leg": "entry",
                "market": "ftse350",
                "t212_ticker": "FOURl_EQ",
                "status": "placed",
                "fill_session": "2026-12-02",
                "submitted_at": "2026-12-02T15:50:00+00:00",
            }
        ],
        "fills": [],
        "ledger": [
            _fill("fill:1", PRE_EPISODE, "FOURl_EQ", "BUY", "2026-12-02T16:25:00Z", 0.02),
            _fill(
                "fill:2",
                "ftse350:CKN.L:primary:2026-11-20",
                "CKNl_EQ",
                "BUY",
                "2026-11-23T16:20:00Z",
                2,
            ),
        ],
        "reconciliation": {"status": "match", "diffs": []},
    }
    if cash is not None:
        ledger["account_cash"] = {"currency": "GBP", "available_to_trade": cash}
    return ledger


def test_strategy_book_demo_reset_signature_holds_orders_and_warns(tmp_path: Path) -> None:
    _world(tmp_path)
    _write(tmp_path / "docs/data/strategy_book_demo_ledger.json", _held_ledger(12.5))
    fake = FakeTransport()
    fake.summary = {"currency": "GBP", "cash": {"availableToTrade": 10000.0}}

    store = run_mirror(
        repo_root=tmp_path,
        now=LONDON_SLOT,
        apply=True,
        place=True,
        transport=fake,
        env=ENV,
        min_interval_s=0,
    )

    assert fake.limit_orders == [] and fake.market_orders == []
    exit_plan = next(
        row for row in store["plans"] if row["client_order_ref"] == f"sbdemo:{PRE_EPISODE}:exit"
    )
    assert exit_plan["action"] == "not_mirrored"
    assert exit_plan["reason"] == periods.RESET_SUSPECTED
    signature = store["reset_signature"]
    assert signature["expected_positions"] == 2
    assert signature["cash_before"] == 12.5
    assert signature["cash_now"] == 10000.0
    assert not any(row.get("type") == "delisting" for row in store["ledger"])
    warn = next(row for row in findings_from_ledger(store) if row["title"] == TITLE_RESET_SUSPECTED)
    assert warn["severity"] == "warn"
    assert warn["auto_fixable"] is False
    assert "--start-period" in warn["summary"]
    assert "practice-account-reset-and-new-period" in warn["summary"]
    monitor = check_strategy_book_demo_mirror(repo_root=tmp_path)
    assert any(row.title == TITLE_RESET_SUSPECTED and not row.auto_fixable for row in monitor)

    second = run_mirror(
        repo_root=tmp_path,
        now=datetime(2026, 12, 3, 16, 12, tzinfo=UTC),
        apply=True,
        place=True,
        transport=fake,
        env=ENV,
        min_interval_s=0,
    )
    assert fake.limit_orders == [] and fake.market_orders == []
    assert second["reset_signature"]["cash_before"] == 12.5


def test_strategy_book_demo_reset_signature_rules() -> None:
    gone: list[dict] = []
    two = {"A": 1.0, "B": 2.0}
    assert periods.reset_signature(two, gone, None, {"available_to_trade": 5.0}) is None
    assert (
        periods.reset_signature(two, gone, {"available_to_trade": 5.0}, {"available_to_trade": 5.0})
        is None
    )
    assert (
        periods.reset_signature(
            two,
            [{"ticker": "A", "quantity": 1.0}],
            {"available_to_trade": 1.0},
            {"available_to_trade": 9.0},
        )
        is None
    )
    three = {"A": 1.0, "B": 2.0, "C": 3.0}
    found = periods.reset_signature(three, gone, None, {"available_to_trade": 9.0})
    assert found is not None and found["basis"] == "no_prior_cash_reading"
    assert periods.reset_signature({}, gone, None, None) is None


def test_strategy_book_demo_unknown_transaction_types_do_not_crash() -> None:
    events: list[dict] = []
    fills: list[dict] = []
    statement = {
        "positions": [],
        "history_orders": [],
        "dividends": [],
        "transactions": [
            {"reference": "r1", "amount": 10000, "currency": "GBP", "type": "ACCOUNT_RESET"},
            {"reference": "r2", "amount": "not-a-number", "currency": "GBP", "type": None},
            {"amount": 3.0, "currency": "GBP", "type": "MYSTERY"},
            "not-a-row",
        ],
    }
    gaps = ingest_statement(events, fills, statement, {}, {})
    assert gaps == ["transaction missing reference or amount"]
    assert [row["transaction_type"] for row in events] == ["ACCOUNT_RESET", None]
    result = reconcile(events, {**statement, "gaps": gaps})
    assert result["status"] == "insufficient_data"


def test_strategy_book_demo_start_period_cli(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _world(tmp_path)
    _write(tmp_path / "docs/data/strategy_book_demo_ledger.json", _period_one_ledger())
    args = ["--repo-root", str(tmp_path), "--start-period", "--reset-at", "2026-12-02T18:00:00Z"]
    assert main([*args, "--as-of", "2026-12-02T18:30:00Z"]) == 0
    dry = json.loads(capsys.readouterr().out)
    assert dry["applied"] is False and dry["ledger_split"] is True
    assert not periods.registry_path(tmp_path).exists()
    assert not periods.archive_path(tmp_path, 1).exists()

    assert main([*args, "--as-of", "2026-12-02T18:30:00Z", "--apply"]) == 0
    applied = json.loads(capsys.readouterr().out)
    assert applied["period"]["period_id"] == 2
    assert periods.archive_path(tmp_path, 1).exists()
    registry = periods.load_registry(tmp_path)
    assert [row["period_id"] for row in registry["periods"]] == [1, 2]
    assert registry["periods"][0]["end_reason"] == "account_reset"

    assert main([*args, "--as-of", "2026-12-02T19:00:00Z", "--apply"]) == 0
    again = json.loads(capsys.readouterr().out)
    assert again["registry_changed"] is False and again["ledger_split"] is False
    early = ["--repo-root", str(tmp_path), "--start-period", "--reset-at", "2026-12-01T00:00:00Z"]
    assert main([*early, "--apply"]) == 1
    assert "not after" in capsys.readouterr().out
    future = ["--repo-root", str(tmp_path), "--start-period", "--reset-at", "2030-01-01T00:00:00Z"]
    assert main([*future, "--apply"]) == 1


def test_strategy_book_demo_committed_reset_of_2026_12_02() -> None:
    registry = periods.load_registry(REPO)
    current = periods.current_period(registry)
    assert current is not None
    assert current["period_id"] == 2
    assert current["started_at"] == "2026-12-02T18:00:00+00:00"
    assert current["start_reason"] == "account_reset"
    archive = periods.read_archive(REPO, 1)
    assert archive is not None
    assert archive["period"]["ended_at"] == current["started_at"]
    assert archive["period"]["end_reason"] == "account_reset"
    assert archive["reconciliation"]["status"] == "match"
    assert archive["reconciliation"]["as_of"].startswith("2026-12-02T17:53")
    closed = archive["closed_summary"]
    assert closed["fills"] == len(archive["fills"])
    assert closed["orders"] == len(archive["orders"])
    assert closed["transactions_by_type"] == {"DEPOSIT": 5000.0}
    assert archive["influences_live"] is False


def test_strategy_book_demo_period_files_are_committed_by_the_jobs() -> None:
    owned = f"docs/data/{periods.ARCHIVE_DIR}"
    for name in ("strategy-book-forward.yml", "strategy-book-demo-near-close.yml"):
        assert owned in (REPO / ".github/workflows" / name).read_text("utf-8"), name
    email = (REPO / ".github/workflows/email-report.yml").read_text("utf-8")
    assert f"{owned}/" in email
    assert f"docs/data/{periods.REGISTRY_NAME}" in email


def _with_currencies(prior: dict) -> dict:
    prior["orders"].append(
        {
            "client_order_ref": "sbdemo:ftse350:CKN.L:primary:2026-11-20:entry",
            "episode_id": "ftse350:CKN.L:primary:2026-11-20",
            "leg": "entry",
            "market": "ftse350",
            "instrument_currency": "GBX",
            "status": "filled",
            "submitted_at": "2026-11-23T15:50:00+00:00",
        }
    )
    prior["orders"][0]["instrument_currency"] = "GBX"
    return prior


def _close_episode(root: Path, episode_id: str, exit_session: str, exit_fill: float) -> None:
    path = root / "docs/data/strategy_book_observe.json"
    observe = json.loads(path.read_text("utf-8"))
    for row in observe["episodes"]:
        if row["episode_id"] == episode_id:
            row.update(
                {
                    "status": "closed",
                    "pending_exit": None,
                    "exit_session": exit_session,
                    "exit_fill": exit_fill,
                    "exit_reason": "thesis_break",
                }
            )
    _write(path, observe)


def _archive(root: Path) -> dict:
    return json.loads(
        (root / "docs/data/strategy_book_demo_periods/period_1.json").read_text("utf-8")
    )


def test_strategy_book_demo_paper_positions_close_at_book_exit_price(tmp_path: Path) -> None:
    _world(tmp_path)
    _registry(tmp_path)
    _write(
        tmp_path / "docs/data/strategy_book_demo_ledger.json",
        _with_currencies(_period_one_ledger()),
    )
    store = run_mirror(
        repo_root=tmp_path, now=datetime(2026, 12, 3, 17, 45, tzinfo=UTC), apply=True
    )
    first = _archive(tmp_path)
    book = first["paper"]
    assert book["exit_basis"] == "book_exit_price"
    assert book["summary"]["positions_at_end"] == 2
    assert book["summary"]["still_open"] == 2
    assert book["summary"]["pnl_complete"] is False
    ckn = next(row for row in book["positions"] if row["ticker"] == "CKN.L")
    assert ckn["status"] == "open"
    assert ckn["quantity_held"] == 2
    assert ckn["entry"]["cash_gbp"] == 1.0
    assert ckn["entry"]["fills"][0]["slippage_pct"] == 0.01
    # Marked to the latest stored close (50 GBX): 2 x 0.50 GBP - 1.00 GBP paid.
    assert ckn["mark"]["basis"] == "latest_chart_close"
    assert ckn["mark"]["fx_basis"] == "pence_to_pounds"
    assert ckn["pnl_gbp"] == 0.0
    assert store["prior_periods"][0]["paper"]["still_open"] == 2

    _close_episode(tmp_path, "ftse350:CKN.L:primary:2026-11-20", "2026-12-04", 120.0)
    run_mirror(repo_root=tmp_path, now=datetime(2026, 12, 4, 17, 45, tzinfo=UTC), apply=True)
    second = _archive(tmp_path)
    ckn = next(row for row in second["paper"]["positions"] if row["ticker"] == "CKN.L")
    assert ckn["status"] == "paper_closed"
    assert ckn["paper_exit"]["paper_exit"] is True
    assert ckn["paper_exit"]["exit_basis"] == "book_exit_price"
    assert ckn["paper_exit"]["exit_price"] == 120.0
    assert ckn["paper_exit"]["exit_session"] == "2026-12-04"
    assert ckn["paper_exit"]["proceeds_gbp"] == 2.4
    assert ckn["pnl_gbp"] == 1.4
    assert ckn["return_local_pct"] == 0.2
    assert second["paper"]["summary"]["paper_closed"] == 1
    assert second["paper"]["summary"]["still_open"] == 1


def test_strategy_book_demo_paper_rows_stay_out_of_fill_stats(tmp_path: Path) -> None:
    _world(tmp_path)
    _registry(tmp_path)
    _write(
        tmp_path / "docs/data/strategy_book_demo_ledger.json",
        _with_currencies(_period_one_ledger()),
    )
    run_mirror(repo_root=tmp_path, now=datetime(2026, 12, 3, 17, 45, tzinfo=UTC), apply=True)
    first = _archive(tmp_path)
    _close_episode(tmp_path, "ftse350:CKN.L:primary:2026-11-20", "2026-12-04", 120.0)
    _close_episode(tmp_path, PRE_EPISODE, "2026-12-03", 4100.0)
    store = run_mirror(
        repo_root=tmp_path, now=datetime(2026, 12, 4, 17, 45, tzinfo=UTC), apply=True
    )
    second = _archive(tmp_path)
    for key in ("fills", "ledger", "orders", "slippage", "execution", "closed_summary"):
        assert second[key] == first[key], key
    assert second["reconciliation"] == first["reconciliation"]
    assert second["reconciliation"]["as_of"] == "2026-12-02T17:53:37+00:00"
    # The new period's stats see only its own broker fills.
    assert store["slippage"]["measured_count"] == 1
    assert all("paper_exit" not in row for row in [*store["fills"], *store["ledger"]])
    assert not store["orders_sent"]
    assert not [
        row
        for row in store["plans"]
        if row.get("episode_id") == PRE_EPISODE
        and row.get("action") in {"would_place", "waiting", "capped"}
    ]


def test_strategy_book_demo_period_one_pnl_completes(tmp_path: Path) -> None:
    _world(tmp_path)
    _registry(tmp_path)
    _write(
        tmp_path / "docs/data/strategy_book_demo_ledger.json",
        _with_currencies(_period_one_ledger()),
    )
    run_mirror(repo_root=tmp_path, now=datetime(2026, 12, 3, 17, 45, tzinfo=UTC), apply=True)
    _close_episode(tmp_path, "ftse350:CKN.L:primary:2026-11-20", "2026-12-04", 120.0)
    _close_episode(tmp_path, PRE_EPISODE, "2026-12-03", 4100.0)
    store = run_mirror(
        repo_root=tmp_path, now=datetime(2026, 12, 4, 17, 45, tzinfo=UTC), apply=True
    )
    summary = _archive(tmp_path)["paper"]["summary"]
    # FOUR.L: 0.02 x 41.00 GBP - 1.00 = -0.18. CKN.L: 2 x 1.20 GBP - 1.00 = +1.40.
    assert summary["paper_closed"] == 2
    assert summary["still_open"] == 0
    assert summary["pnl_complete"] is True
    assert summary["realised_paper_gbp"] == 1.22
    assert summary["realised_broker_gbp"] == 0.0
    assert summary["unrealised_mark_gbp"] == 0.0
    assert summary["pnl_gbp"] == 1.22
    assert store["prior_periods"][0]["paper"]["pnl_complete"] is True
    strip = slippage_dashboard_strip(store)
    assert strip["prior_periods"][0]["paper"]["pnl_gbp"] == 1.22
    text = next(row for row in findings_from_ledger(store) if row["title"] == TITLE_PERIOD)
    assert "2 closed at the book's exit price" in text["summary"]
    assert "GBP +1.22 (complete)" in text["summary"]
    stamp = _archive(tmp_path)["paper"]["updated_at"]
    run_mirror(repo_root=tmp_path, now=datetime(2026, 12, 5, 17, 45, tzinfo=UTC), apply=True)
    assert _archive(tmp_path)["paper"]["updated_at"] == stamp


USD_SIGNAL = "2026-12-02"
USD_EPISODE = f"nasdaq100:MSFT:primary:{USD_SIGNAL}"
US_SLOT = datetime(2026, 12, 3, 20, 40, tzinfo=UTC)


def _usd_world(root: Path, *, gbp_usd: float | None) -> None:
    _write(
        root / "docs/data/library/t212_coverage/by_market/nasdaq100.json",
        {
            "rows": [
                {
                    "ticker": "MSFT",
                    "t212_ticker": "MSFT_US_EQ",
                    "t212_currency": "USD",
                    "basis": "catalogue_hit",
                    "tradable_on_t212": True,
                    "updated_at": "2026-11-30",
                }
            ]
        },
    )
    _write(
        root / "docs/data/charts/MSFT.json",
        {
            "ticker": "MSFT",
            "currency": "USD",
            "as_of": "2026-12-02T22:00:00+00:00",
            "dates": ["2026-12-01", USD_SIGNAL],
            "closes": [395.0, 400.0],
        },
    )
    _write(
        root / "docs/data/strategy_book_observe.json",
        {
            "registration_id": "owner-strategy-book-v0",
            "data_commit": "abc123",
            "generated_at": "2026-12-02T23:00:00+00:00",
            "events": [
                {
                    "kind": "pending_fill",
                    "market": "nasdaq100",
                    "ticker": "MSFT",
                    "column": "primary",
                    "session": USD_SIGNAL,
                }
            ],
            "episodes": [],
        },
    )
    if gbp_usd is not None:
        _write(
            root / "docs/data/library/macro/2026-12-01.json",
            {
                "domains": {
                    "uk": {"markers": {"gbp_usd": {"value": gbp_usd, "as_of": "2026-12-01"}}}
                }
            },
        )


def _period_two_ledger(**extra: object) -> dict:
    return {
        "schema_version": 1,
        "generated_at": "2026-12-03T16:00:00+00:00",
        "period": {
            "period_id": 2,
            "started_at": RESET.isoformat(),
            "start_reason": "account_reset",
            "stake": periods.gbp_stake(),
        },
        "plans": [],
        "orders": [],
        "fills": [],
        "ledger": [],
        **extra,
    }


def _msft_entry(store: dict) -> dict:
    return next(
        row for row in store["plans"] if row["client_order_ref"] == f"sbdemo:{USD_EPISODE}:entry"
    )


def test_strategy_book_demo_period_two_stakes_gbp_at_recorded_rate(tmp_path: Path) -> None:
    _usd_world(tmp_path, gbp_usd=1.25)
    _registry(tmp_path)
    _write(tmp_path / "docs/data/strategy_book_demo_ledger.json", _period_two_ledger())
    store = run_mirror(repo_root=tmp_path, now=US_SLOT, apply=True)
    plan = _msft_entry(store)
    assert plan["action"] == "would_place"
    assert plan["stake_basis"] == "gbp_equivalent"
    assert plan["stake_gbp"] == 100.0
    assert plan["fx_rate"] == 0.8
    assert plan["fx_as_of"] == "2026-12-01"
    assert "library/macro" in plan["fx_rate_source"]
    assert plan["currency"] == "USD"
    assert plan["stake"] == 125.0
    assert plan["quantity"] == 0.3125
    assert store["period"]["stake"] == {"basis": "gbp_equivalent", "stake_gbp": 100.0}
    assert periods.load_registry(tmp_path)["periods"][-1]["stake"] == periods.gbp_stake()


def test_strategy_book_demo_missing_fx_rate_fails_closed(tmp_path: Path) -> None:
    _usd_world(tmp_path, gbp_usd=None)
    _registry(tmp_path)
    _write(tmp_path / "docs/data/strategy_book_demo_ledger.json", _period_two_ledger())
    transport = FakeTransport()
    store = run_mirror(
        repo_root=tmp_path, now=US_SLOT, apply=True, place=True, transport=transport, env=ENV
    )
    plan = _msft_entry(store)
    assert plan["action"] == "not_mirrored"
    assert plan["reason"] == "no_fx_rate"
    assert "GBPUSD" in plan["fx_gap"]
    assert plan["stake"] is None
    assert plan["quantity"] is None
    assert transport.limit_orders == []
    assert transport.market_orders == []


def test_strategy_book_demo_precision_applies_after_gbp_conversion(tmp_path: Path) -> None:
    _usd_world(tmp_path, gbp_usd=1.25)
    _registry(tmp_path)
    _write(
        tmp_path / "docs/data/strategy_book_demo_ledger.json",
        _period_two_ledger(quantity_precision={"MSFT_US_EQ": {"decimals": 2}}),
    )
    transport = FakeTransport()
    store = run_mirror(
        repo_root=tmp_path, now=US_SLOT, apply=True, place=True, transport=transport, env=ENV
    )
    assert [body["quantity"] for body in transport.limit_orders] == [0.31]
    order = next(row for row in store["orders"] if row["episode_id"] == USD_EPISODE)
    assert order["quantity"] == 0.31
    assert order["quantity_sized"] == 0.3125
    assert order["quantity_decimals"] == 2
    assert order["stake"] == 125.0
    assert order["stake_currency"] == "USD"
    assert order["stake_gbp"] == 100.0
    assert order["fx_rate"] == 0.8
    assert order["fx_as_of"] == "2026-12-01"


def test_strategy_book_demo_period_one_keeps_local_unit_sizing(tmp_path: Path) -> None:
    _usd_world(tmp_path, gbp_usd=1.25)
    store = run_mirror(repo_root=tmp_path, now=US_SLOT, apply=True)
    plan = _msft_entry(store)
    assert plan["stake"] == 100.0
    assert plan["quantity"] == 0.25
    assert not any(key in plan for key in ("stake_basis", "stake_gbp", "fx_rate"))
    assert periods.stake_policy(None) == periods.legacy_stake()
    assert periods.stake_policy({"period_id": 1}) == periods.legacy_stake()
    committed = periods.load_registry(REPO)
    assert committed["periods"][0]["stake"] == periods.legacy_stake()
    assert committed["periods"][1]["stake"] == periods.gbp_stake(periods.DEMO_STAKE_GBP)


def test_strategy_book_demo_gbp_stake_leaves_forward_book_stake(tmp_path: Path) -> None:
    from value_investor import strategy_book_rules

    _usd_world(tmp_path, gbp_usd=1.25)
    _registry(tmp_path)
    _write(tmp_path / "docs/data/strategy_book_demo_ledger.json", _period_two_ledger())
    observe = (tmp_path / "docs/data/strategy_book_observe.json").read_bytes()
    run_mirror(repo_root=tmp_path, now=US_SLOT, apply=True)
    assert strategy_book_rules.STAKE_UNITS == 100
    assert (tmp_path / "docs/data/strategy_book_observe.json").read_bytes() == observe
