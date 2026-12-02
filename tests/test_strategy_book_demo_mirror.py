"""Strategy-book demo mirror: planning, safety, ledger, and ops findings.

HTTP is mocked. No test opens a network connection.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from value_investor.strategy_book_demo_mirror import (
    CATCHUP_ATTEMPT_LIMIT,
    DEMO_KEY_ENV,
    DEMO_SECRET_ENV,
    MISSED_ENTRY_CHECK_FROM,
    NEAR_CLOSE_SLOTS_UTC,
    NEAR_CLOSE_UNSLOTTED_MARKETS,
    ORDER_CAP,
    PRECISION_RETRY_LIMIT,
    TITLE_CASH_SHORT,
    TITLE_CATCHUP_WAITING,
    TITLE_FX_REJECTED,
    TITLE_MISMATCH,
    TITLE_MISSED_ENTRY,
    TITLE_NOT_CONFIGURED,
    TITLE_ORDERS_PLACED,
    TITLE_PRECISION,
    TITLE_SLIPPAGE,
    TITLE_STUCK,
    DemoMirrorSafetyError,
    DemoOrderRejected,
    DemoRateLimited,
    DemoTransport,
    DemoTransportError,
    _RefuseRedirect,
    account_accepts,
    apply_order_cap,
    attach_exit_quantities,
    build_plans,
    compute_slippage,
    demo_base_url,
    demo_credentials,
    execution_summary,
    findings_from_ledger,
    fx_conversion,
    fx_fee,
    ingest_statement,
    learned_precision,
    main,
    note_delistings,
    predicted_quantity_decimals,
    reconcile,
    run_mirror,
    send_window,
    slippage_dashboard_strip,
)
from value_investor.t212_client import DEMO_BASE, LIVE_BASE

NOW = datetime(2026, 11, 11, 16, 10, tzinfo=UTC)
US_NOW = datetime(2026, 11, 11, 20, 40, tzinfo=UTC)
AFTER_CLOSE = datetime(2026, 11, 11, 17, 0, tzinfo=UTC)
SIGNAL = "2026-11-10"
MODULE = Path(__file__).resolve().parents[1] / "src/value_investor/strategy_book_demo_mirror.py"
FORWARD = Path(__file__).resolve().parents[1] / ".github/workflows/strategy-book-forward.yml"
EMAIL = Path(__file__).resolve().parents[1] / ".github/workflows/email-report.yml"
CLIENT = Path(__file__).resolve().parents[1] / "src/value_investor/t212_client.py"


class FakeTransport:
    """In-memory demo host. ``base`` defaults to the practice origin."""

    def __init__(self, base: str = DEMO_BASE) -> None:
        self.base = base
        self.calls = 0
        self.market_calls = 0
        self.market_orders: list[dict] = []
        self.market_fail: Exception | None = None
        self.placed: list[dict] = []
        self.cancelled: list = []
        self.pending: list[dict] = []
        self.history: list[dict] = []
        self.dividends: list[dict] = []
        self.transactions: list[dict] = []
        self.position_rows: list[dict] = []
        self.summary: dict = {"currency": "GBP", "id": 1}
        self.fail: Exception | None = None
        self.place_status = "NEW"
        self.place_id = 11
        self.on_place = None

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
        self.cancelled.append(order_id)
        return {"id": order_id}

    def place_limit(self, body: dict) -> dict:
        self.calls += 1
        if self.on_place is not None:
            self.on_place(body)
        if self.fail is not None:
            raise self.fail
        self.placed.append(body)
        side = "BUY" if float(body["quantity"]) > 0 else "SELL"
        return {
            "id": self.place_id,
            "status": self.place_status,
            "ticker": body["ticker"],
            "quantity": body["quantity"],
            "limitPrice": body["limitPrice"],
            "side": side,
            "filledQuantity": 0,
        }

    def place_market(self, body: dict) -> dict:
        self.market_calls += 1
        if self.on_place is not None:
            self.on_place(body)
        if self.market_fail is not None:
            raise self.market_fail
        self.market_orders.append(body)
        return {
            "id": 77,
            "status": "FILLED",
            "type": "MARKET",
            "ticker": body["ticker"],
            "quantity": body["quantity"],
            "side": "SELL",
            "filledQuantity": abs(float(body["quantity"])),
        }


def _write(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _chart(root: Path, ticker: str, close: float = 4066.0, last: str = SIGNAL) -> None:
    _write(
        root / "docs/data/charts" / f"{ticker}.json",
        {
            "ticker": ticker,
            "currency": "GBP",
            "as_of": "2026-11-10T19:00:00+00:00",
            "dates": ["2026-11-09", last],
            "closes": [100.0, close],
        },
    )


def _overlay(root: Path, rows: list[dict]) -> None:
    _write(root / "docs/data/library/t212_coverage/by_market/ftse350.json", {"rows": rows})


def _hit(
    ticker: str,
    t212: str = "FOURl_EQ",
    currency: str = "GBX",
    *,
    basis: str = "catalogue_hit",
    tradable: bool = True,
) -> dict:
    return {
        "ticker": ticker,
        "t212_ticker": t212,
        "t212_currency": currency,
        "basis": basis,
        "tradable_on_t212": tradable,
        "updated_at": "2026-11-09",
    }


def _observe(root: Path, events: list[dict], episodes: list[dict] | None = None) -> None:
    _write(
        root / "docs/data/strategy_book_observe.json",
        {
            "registration_id": "owner-strategy-book-v0",
            "influences_live": False,
            "data_commit": "abc123",
            "generated_at": "2026-11-11T09:04:15+00:00",
            "events": events,
            "episodes": episodes or [],
        },
    )


def _pending(ticker: str, column: str = "primary") -> dict:
    return {
        "kind": "pending_fill",
        "market": "ftse350",
        "ticker": ticker,
        "column": column,
        "session": SIGNAL,
        "currency": "GBP",
    }


def _world(root: Path) -> None:
    _overlay(
        root,
        [
            _hit("FOUR.L", "FOURl_EQ"),
            _hit("MEGP.L", "PHTMl_EQ"),
            _hit("CKN.L", "CKNl_EQ"),
            _hit("NONE.L", "NONEl_EQ", basis="not_listed", tradable=False),
        ],
    )
    _chart(root, "FOUR.L", 4066.0)
    _chart(root, "MEGP.L", 103.4)
    _chart(root, "CKN.L", 50.0)
    _chart(root, "NONE.L", 10.0)
    _observe(
        root,
        [
            _pending("FOUR.L"),
            _pending("CKN.L", "decline_rejected_shadow"),
            _pending("NONE.L"),
        ],
        [
            {
                "episode_id": "ftse350:MEGP.L:primary:2026-11-10",
                "market": "ftse350",
                "ticker": "MEGP.L",
                "column": "primary",
                "status": "open",
                "currency": "GBP",
                "signal_session": SIGNAL,
                "pending_exit": True,
                "exit_signal_session": SIGNAL,
                "t212_listed": True,
                "stake": 100,
            }
        ],
    )


def _by_ticker(plans: list[dict]) -> dict[str, dict]:
    return {str(plan["ticker"]): plan for plan in plans}


def test_strategy_book_demo_plans_entry_exit_unlisted_and_non_primary(tmp_path: Path) -> None:
    _world(tmp_path)
    ledger = {
        "ledger": [
            {
                "event_id": "fill:1",
                "type": "fill",
                "t212_ticker": "PHTMl_EQ",
                "side": "BUY",
                "quantity": 2.5,
                "price": 103.4,
                "fill_id": 1,
            }
        ]
    }
    observe = json.loads(
        (tmp_path / "docs/data/strategy_book_observe.json").read_text(encoding="utf-8")
    )
    plans = build_plans(tmp_path, observe, NOW)
    attach_exit_quantities(plans, list(ledger["ledger"]))
    rows = _by_ticker(plans)
    entry = rows["FOUR.L"]
    assert entry["action"] == "would_place"
    assert entry["side"] == "BUY"
    assert entry["t212_ticker"] == "FOURl_EQ"
    assert entry["limit_price"] == 4187.98
    assert entry["chart_close"] == 4066.0
    assert entry["limit_currency"] == "GBX"
    assert entry["quantity"] == 2.4594
    assert entry["time_validity"] == "GOOD_TILL_CANCEL"
    assert entry["fill_session"] == "2026-11-11"
    assert entry["observe_data_commit"] == "abc123"
    assert entry["influences_live"] is False
    assert entry["price_basis"] == "signal_session_chart_close_through_band_as_instrument_currency"

    exit_row = rows["MEGP.L"]
    assert exit_row["action"] == "would_place"
    assert exit_row["side"] == "SELL"
    assert exit_row["leg"] == "exit"
    assert exit_row["quantity"] == 2.5
    assert exit_row["t212_ticker"] == "PHTMl_EQ"

    assert rows["CKN.L"]["action"] == "not_mirrored"
    assert rows["CKN.L"]["reason"] == "not_primary"
    assert rows["NONE.L"]["action"] == "not_mirrored"
    assert rows["NONE.L"]["reason"] == "not_listed"


def test_strategy_book_demo_dry_run_without_key_writes_would_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _world(tmp_path)
    monkeypatch.delenv(DEMO_KEY_ENV, raising=False)
    monkeypatch.delenv(DEMO_SECRET_ENV, raising=False)
    monkeypatch.setenv("TRADING212_API_KEY", "live-key")
    monkeypatch.setenv("TRADING212_API_SECRET", "live-secret")

    def boom(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("demo transport must not be built on a dry run")

    monkeypatch.setattr(
        "value_investor.strategy_book_demo_mirror.DemoTransport.__init__",
        boom,
    )
    store = run_mirror(repo_root=tmp_path, now=NOW, apply=True, place=False)
    assert store["placement"] == "dry_run"
    assert store["demo_credentials_present"] is False
    assert store["influences_live"] is False
    assert store["orders_sent"] == 0
    assert store["base_url"] == DEMO_BASE
    assert any(plan["action"] == "would_place" for plan in store["plans"])
    assert store["reconciliation"]["status"] == "skipped"
    saved = json.loads(
        (tmp_path / "docs/data/strategy_book_demo_ledger.json").read_text(encoding="utf-8")
    )
    assert saved["plans"][0]["observe_data_commit"] == "abc123"
    strip = json.loads(
        (tmp_path / "docs/data/strategy_book_demo_slippage.json").read_text(encoding="utf-8")
    )
    assert strip == slippage_dashboard_strip(saved)
    assert strip["influences_live"] is False
    assert strip["feeds_strategy_book"] is False
    assert strip["replaces_half_spread"] is False


def test_strategy_book_demo_refuses_live_host_and_ignores_live_secrets(
    tmp_path: Path,
) -> None:
    with pytest.raises(DemoMirrorSafetyError):
        demo_base_url(LIVE_BASE)
    with pytest.raises(DemoMirrorSafetyError):
        demo_base_url("https://demo.trading212.com.evil.example")
    with pytest.raises(DemoMirrorSafetyError):
        demo_base_url("http://demo.trading212.com")
    assert demo_base_url(None) == DEMO_BASE
    assert demo_base_url(DEMO_BASE + "/") == DEMO_BASE

    source = MODULE.read_text(encoding="utf-8")
    assert "TRADING212_API_KEY" not in source
    assert "TRADING212_API_SECRET" not in source
    workflow = FORWARD.read_text(encoding="utf-8")
    assert "TRADING212_API_KEY" not in workflow
    assert "TRADING212_DEMO_API_KEY" in workflow
    assert "docs/data/strategy_book_demo_ledger.json" in workflow
    assert "docs/data/strategy_book_demo_slippage.json" in workflow
    email = EMAIL.read_text(encoding="utf-8")
    assert "docs/data/strategy_book_demo_ledger.json" in email
    assert "docs/data/strategy_book_demo_slippage.json" in email
    assert "Does not place orders" in CLIENT.read_text(encoding="utf-8")

    seen: list[str] = []

    class Spy(dict):
        def get(self, key: str, default: object = None) -> object:
            seen.append(key)
            return super().get(key, default)

    env = Spy(
        {
            "TRADING212_API_KEY": "live-key",
            "TRADING212_API_SECRET": "live-secret",
            DEMO_KEY_ENV: "",
            DEMO_SECRET_ENV: "",
        }
    )
    assert demo_credentials(env) is None
    assert seen == [DEMO_KEY_ENV, DEMO_SECRET_ENV]

    _world(tmp_path)
    live = FakeTransport(base=LIVE_BASE)
    with pytest.raises(DemoMirrorSafetyError):
        run_mirror(
            repo_root=tmp_path,
            now=NOW,
            apply=False,
            place=True,
            transport=live,
            env={DEMO_KEY_ENV: "demo-key", DEMO_SECRET_ENV: "demo-secret"},
        )
    assert live.calls == 0

    with pytest.raises(DemoMirrorSafetyError):
        _RefuseRedirect().redirect_request(
            None,
            None,
            302,
            "Found",
            {},
            "https://live.trading212.com/api/v0/equity/orders/limit",
        )


def _seed_exit_shares(root: Path) -> None:
    _write(
        root / "docs/data/strategy_book_demo_ledger.json",
        {
            "orders": [],
            "plans": [],
            "fills": [],
            "ledger": [
                {
                    "event_id": "fill:1",
                    "type": "fill",
                    "t212_ticker": "PHTMl_EQ",
                    "side": "BUY",
                    "quantity": 2.5,
                    "price": 103.4,
                    "fill_id": 1,
                }
            ],
        },
    )


def test_strategy_book_demo_idempotent_rerun_and_submitting_checkpoint(tmp_path: Path) -> None:
    _world(tmp_path)
    _seed_exit_shares(tmp_path)
    fake = FakeTransport()
    seen: list[str] = []

    def on_place(body: dict) -> None:
        saved = json.loads(
            (tmp_path / "docs/data/strategy_book_demo_ledger.json").read_text(encoding="utf-8")
        )
        match = [row for row in saved["orders"] if row.get("t212_ticker") == body["ticker"]]
        seen.append(str(match[-1]["status"]))

    fake.on_place = on_place
    env = {DEMO_KEY_ENV: "demo-key", DEMO_SECRET_ENV: "demo-secret"}
    first = run_mirror(
        repo_root=tmp_path,
        now=NOW,
        apply=True,
        place=True,
        transport=fake,
        env=env,
        min_interval_s=0,
    )
    assert fake.calls == 2  # entry and exit
    assert seen == ["submitting", "submitting"]
    assert first["orders_sent"] == 2
    assert {row["status"] for row in first["orders"]} == {"placed"}
    buy = next(row for row in fake.placed if row["quantity"] > 0)
    sell = next(row for row in fake.placed if row["quantity"] < 0)
    assert buy["timeValidity"] == "GOOD_TILL_CANCEL"
    assert buy["ticker"] == "FOURl_EQ"
    assert buy["quantity"] == 2.459
    assert buy["limitPrice"] == 4187.98
    assert sell["limitPrice"] == 100.3
    assert sell["quantity"] == -2.5
    assert sell["ticker"] == "PHTMl_EQ"

    second = run_mirror(
        repo_root=tmp_path,
        now=NOW,
        apply=True,
        place=True,
        transport=fake,
        env=env,
        min_interval_s=0,
    )
    assert fake.calls == 2
    assert second["orders_sent"] == 0
    working = [plan for plan in second["plans"] if plan["ticker"] in {"FOUR.L", "MEGP.L"}]
    assert {plan["action"] for plan in working} == {"placed"}


def test_strategy_book_demo_rejection_is_not_retried(tmp_path: Path) -> None:
    _world(tmp_path)
    _seed_exit_shares(tmp_path)
    fake = FakeTransport()
    fake.fail = DemoOrderRejected(400, "quantity rejected")
    env = {DEMO_KEY_ENV: "k", DEMO_SECRET_ENV: "s"}
    store = run_mirror(
        repo_root=tmp_path,
        now=NOW,
        apply=True,
        place=True,
        transport=fake,
        env=env,
        min_interval_s=0,
    )
    assert fake.calls == 2
    assert store["orders_sent"] == 0
    assert {row["status"] for row in store["orders"]} == {"rejected"}
    run_mirror(
        repo_root=tmp_path,
        now=NOW,
        apply=True,
        place=True,
        transport=fake,
        env=env,
        min_interval_s=0,
    )
    assert fake.calls == 2


def _run(root: Path, fake: object, now: datetime = NOW) -> dict:
    return run_mirror(
        repo_root=root,
        now=now,
        apply=True,
        place=True,
        transport=fake,
        env={DEMO_KEY_ENV: "k", DEMO_SECRET_ENV: "s"},
        min_interval_s=0,
    )


def test_strategy_book_demo_submit_unknown_is_resent_only_without_any_trace(
    tmp_path: Path,
) -> None:
    _world(tmp_path)
    _seed_exit_shares(tmp_path)
    fake = FakeTransport()
    fake.fail = DemoTransportError("HTTP 502: bad gateway")
    store = _run(tmp_path, fake)
    assert {row["status"] for row in store["orders"]} == {"submit_unknown"}
    assert {row["detail"] for row in store["orders"]} == {
        "DemoTransportError: HTTP 502: bad gateway"
    }
    fake.fail = None

    def pending_down() -> list[dict]:
        raise DemoTransportError("HTTP 429: slow down")

    fake.pending_orders = pending_down  # type: ignore[method-assign]
    _run(tmp_path, fake)
    assert fake.calls == 2

    del fake.pending_orders
    fake.history = [{"order": {"ticker": "PHTMl_EQ", "side": "SELL", "status": "CANCELLED"}}]
    store = _run(tmp_path, fake)
    assert fake.calls == 3
    orders = {row["t212_ticker"]: row for row in store["orders"]}
    assert orders["FOURl_EQ"]["status"] == "placed"
    assert orders["FOURl_EQ"]["quantity"] == 2.459
    assert orders["PHTMl_EQ"]["status"] == "submit_unknown"
    assert fake.placed[-1]["ticker"] == "FOURl_EQ"


def test_strategy_book_demo_submit_unknown_adopts_a_pending_order(tmp_path: Path) -> None:
    _world(tmp_path)
    _seed_exit_shares(tmp_path)
    fake = FakeTransport()
    fake.fail = DemoTransportError("timeout")
    _run(tmp_path, fake)
    fake.fail = None
    fake.pending = [
        {
            "id": 501,
            "ticker": "FOURl_EQ",
            "side": "BUY",
            "quantity": 2.459,
            "limitPrice": 4187.98,
            "status": "NEW",
        }
    ]
    fake.history = [
        {
            "order": {"ticker": "PHTMl_EQ", "side": "SELL", "id": 502},
            "fill": {"id": 9, "quantity": 2.5, "price": 104.0, "filledAt": "2026-11-11T16:15:00Z"},
        }
    ]
    store = _run(tmp_path, fake)
    assert fake.calls == 2
    orders = {row["t212_ticker"]: row for row in store["orders"]}
    assert orders["FOURl_EQ"]["status"] == "placed"
    assert orders["FOURl_EQ"]["broker_order_id"] == 501
    assert orders["PHTMl_EQ"]["status"] == "filled"
    assert orders["PHTMl_EQ"]["broker_order_id"] == 502


def _sent_decimals(quantity: object) -> int:
    number = abs(float(quantity))  # type: ignore[arg-type]
    if number.is_integer():
        return 0
    return len(repr(number).split(".", 1)[1])


def _precision_gate(allowed: int, reported: int | None = None):
    """Refuse more than ``allowed`` decimals, quoting ``reported`` (default ``allowed``)."""

    def on_place(body: dict) -> None:
        if _sent_decimals(body["quantity"]) > allowed:
            raise DemoOrderRejected(
                400,
                json.dumps(
                    {
                        "type": "/api-errors/quantity-precision-mismatch",
                        "title": "Error while placing the order",
                        "status": 400,
                        "detail": f"invalid quantity precision {allowed if reported is None else reported}",
                    }
                ),
            )

    return on_place


class _CountingTransport(FakeTransport):
    """Counts every POST, including the ones the precision gate refuses."""

    def __init__(self) -> None:
        super().__init__()
        self.posted: list[dict] = []

    def place_limit(self, body: dict) -> dict:
        self.posted.append(dict(body))
        return super().place_limit(body)

    def place_market(self, body: dict) -> dict:
        self.posted.append(dict(body))
        return super().place_market(body)


def _four_posts(fake: _CountingTransport) -> list[float]:
    return [row["quantity"] for row in fake.posted if row["ticker"] == "FOURl_EQ"]


@pytest.mark.parametrize(
    ("price", "currency", "allowed"),
    [
        (4066.0, "GBX", 3),  # FOUR.L, broker said 3
        (100.39, "GBX", 2),  # MEGP.L, broker said 2
        (99.05, "GBX", 1),  # PAF.L, broker said 1
        (62.4, "GBX", 1),  # ITV.L, broker said 1
        (26.27, "USD", 3),  # NWSA, broker said 3
        (100.05, "USD", 3),  # NEM, broker said 3 at its live price
        (434.0, "USD", 4),  # CMI, 4 decimals accepted
        (17.21, "EUR", 3),  # UMI.BR, broker said 3
        (12010.0, "GBX", 4),  # BGEO.L, 4 decimals accepted
    ],
)
def test_strategy_book_demo_predicted_decimals_never_exceed_the_broker(
    price: float, currency: str, allowed: int
) -> None:
    predicted = predicted_quantity_decimals(price, currency)
    assert predicted is not None
    assert allowed - 1 <= predicted <= allowed
    assert predicted_quantity_decimals(None, "GBX") is None


def test_strategy_book_demo_buy_is_sized_to_the_expected_decimals_first_time(
    tmp_path: Path,
) -> None:
    _world(tmp_path)
    _seed_exit_shares(tmp_path)
    fake = _CountingTransport()
    fake.on_place = _precision_gate(3)
    store = _run(tmp_path, fake)
    four = {row["t212_ticker"]: row for row in store["orders"]}["FOURl_EQ"]
    assert four["status"] == "placed"
    assert _four_posts(fake) == [2.459]
    assert four["quantity"] == 2.459
    assert four["quantity_sized"] == 2.4594
    assert four["quantity_decimals"] == 3
    assert "precision_retried" not in four
    assert _by_ticker(store["plans"])["FOUR.L"]["quantity"] == 2.459
    sell = next(row for row in fake.posted if row["ticker"] == "PHTMl_EQ")
    assert sell["quantity"] == -2.5


def test_strategy_book_demo_precision_steps_down_until_accepted_and_learns(
    tmp_path: Path,
) -> None:
    _world(tmp_path)
    fake = _CountingTransport()
    # The broker quotes 3 but only takes 1 decimal: each resend drops one more.
    fake.on_place = _precision_gate(1, reported=3)
    store = _run(tmp_path, fake)
    four = {row["t212_ticker"]: row for row in store["orders"]}["FOURl_EQ"]
    assert _four_posts(fake) == [2.459, 2.45, 2.4]
    assert four["status"] == "placed"
    assert four["quantity"] == 2.4
    assert four["quantity_requested"] == 2.459
    assert four["precision_retried"] is True
    assert four["precision_rejections"] == 2
    assert four["quantity_decimals"] == 1
    assert store["quantity_precision"]["FOURl_EQ"]["decimals"] == 1
    saved = json.loads(
        (tmp_path / "docs/data/strategy_book_demo_ledger.json").read_text(encoding="utf-8")
    )
    assert saved["quantity_precision"]["FOURl_EQ"]["decimals"] == 1
    rows = [row for row in findings_from_ledger(store) if row["title"] == TITLE_PRECISION]
    assert len(rows) == 1 and rows[0]["severity"] == "warn"
    assert rows[0]["auto_fixable"] is False and "FOUR.L" in rows[0]["summary"]

    whole = tmp_path / "whole"
    _world(whole)
    fake = _CountingTransport()
    fake.on_place = _precision_gate(0)
    store = _run(whole, fake)
    four = {row["t212_ticker"]: row for row in store["orders"]}["FOURl_EQ"]
    assert _four_posts(fake) == [2.459, 2]
    assert four["status"] == "placed"
    assert four["quantity"] == 2.0


def test_strategy_book_demo_precision_step_down_is_bounded(tmp_path: Path) -> None:
    _world(tmp_path)
    fake = _CountingTransport()
    fake.on_place = _precision_gate(-1, reported=4)
    store = _run(tmp_path, fake)
    four = {row["t212_ticker"]: row for row in store["orders"]}["FOURl_EQ"]
    assert _four_posts(fake) == [2.459, 2.45, 2.4, 2]
    assert len(_four_posts(fake)) == PRECISION_RETRY_LIMIT + 1
    assert four["status"] == "rejected"
    assert four["rejection_reason"] == "quantity_precision"
    assert four["precision_rejections"] == PRECISION_RETRY_LIMIT + 1
    posts = len(fake.posted)
    _run(tmp_path, fake)
    assert len(fake.posted) == posts


def test_strategy_book_demo_learned_precision_sizes_the_next_order(tmp_path: Path) -> None:
    _world(tmp_path)
    _write(
        tmp_path / "docs/data/strategy_book_demo_ledger.json",
        {
            "orders": [],
            "plans": [],
            "fills": [],
            "ledger": [],
            "quantity_precision": {"FOURl_EQ": {"decimals": 1}},
        },
    )
    fake = _CountingTransport()
    fake.on_place = _precision_gate(1)
    store = _run(tmp_path, fake)
    assert _four_posts(fake) == [2.4]
    four = {row["t212_ticker"]: row for row in store["orders"]}["FOURl_EQ"]
    assert four["quantity_decimals"] == 1
    assert "precision_retried" not in four


def test_strategy_book_demo_catchup_uses_learned_precision(tmp_path: Path) -> None:
    _overlay(tmp_path, [_hit("FOUR.L")])
    _chart(tmp_path, "FOUR.L", 4100.0, last="2026-11-11")
    _observe(tmp_path, [], [_open_episode()])
    detail = json.dumps(
        {
            "type": "/api-errors/quantity-precision-mismatch",
            "detail": "invalid quantity precision 2",
        }
    )
    _write(
        tmp_path / "docs/data/strategy_book_demo_ledger.json",
        {
            "orders": [
                {
                    "client_order_ref": "sbdemo:ftse350:FOUR.L:primary:2026-11-03:entry",
                    "leg": "entry",
                    "ticker": "FOUR.L",
                    "t212_ticker": "FOURl_EQ",
                    "status": "placed",
                    "precision_detail": detail,
                }
            ],
            "plans": [],
            "fills": [],
            "ledger": [],
        },
    )
    fake = _CountingTransport()
    fake.on_place = _precision_gate(2)
    store = _run(tmp_path, fake, CATCH_NOW)
    assert fake.market_orders == [{"ticker": "FOURl_EQ", "quantity": 2.43}]
    order = next(row for row in store["orders"] if row["leg"] == "entry_catchup")
    assert order["quantity_decimals"] == 2
    assert order["quantity_sized"] == 2.439
    assert store["quantity_precision"]["FOURl_EQ"]["decimals"] == 2


def _big_world(root: Path) -> None:
    _overlay(root, [_hit("BIG.L", "BIGl_EQ")])
    _chart(root, "BIG.L", 30000.0)
    _observe(root, [_pending("BIG.L")])


def test_strategy_book_demo_quantity_that_floors_to_zero_is_not_sent(tmp_path: Path) -> None:
    _big_world(tmp_path)
    _write(
        tmp_path / "docs/data/strategy_book_demo_ledger.json",
        {
            "orders": [],
            "plans": [],
            "fills": [],
            "ledger": [],
            "quantity_precision": {"BIGl_EQ": {"decimals": 0}},
        },
    )
    fake = _CountingTransport()
    store = _run(tmp_path, fake)
    assert fake.posted == []
    plan = _by_ticker(store["plans"])["BIG.L"]
    assert plan["action"] == "not_mirrored"
    assert plan["reason"] == "quantity_below_precision"
    assert plan["quantity_decimals"] == 0
    rows = [row for row in findings_from_ledger(store) if row["title"] == TITLE_PRECISION]
    assert len(rows) == 1 and "BIG.L" in rows[0]["summary"]
    assert "floor the quantity to zero" in rows[0]["summary"]


def test_strategy_book_demo_step_down_to_zero_is_a_named_rejection(tmp_path: Path) -> None:
    _big_world(tmp_path)
    fake = _CountingTransport()
    fake.on_place = _precision_gate(0)
    store = _run(tmp_path, fake)
    assert [row["quantity"] for row in fake.posted] == [0.3333]
    order = {row["t212_ticker"]: row for row in store["orders"]}["BIGl_EQ"]
    assert order["status"] == "rejected"
    assert order["rejection_reason"] == "quantity_below_precision"
    assert store["quantity_precision"]["BIGl_EQ"]["decimals"] == 0
    plan = _by_ticker(store["plans"])["BIG.L"]
    assert plan["action"] == "rejected"
    assert plan["rejection_reason"] == "quantity_below_precision"


def test_strategy_book_demo_learned_precision_reads_past_rejections() -> None:
    detail = (
        '{"type":"/api-errors/quantity-precision-mismatch","detail":"invalid quantity precision 2"}'
    )
    book = learned_precision(
        {
            "orders": [
                {"t212_ticker": "MABl_EQ", "precision_detail": detail, "status": "rejected"},
                {
                    "t212_ticker": "FOURl_EQ",
                    "detail": detail.replace("2", "3"),
                    "status": "rejected",
                },
                {"t212_ticker": "XYZl_EQ", "detail": "Insufficient funds", "status": "rejected"},
            ],
            "quantity_precision": {"MABl_EQ": {"decimals": 3}, "ABCl_EQ": {"decimals": 1}},
        }
    )
    assert {ticker: row["decimals"] for ticker, row in book.items()} == {
        "MABl_EQ": 2,
        "FOURl_EQ": 3,
        "ABCl_EQ": 1,
    }


def test_strategy_book_demo_insufficient_funds_is_named_and_warns(tmp_path: Path) -> None:
    _world(tmp_path)
    fake = FakeTransport()
    fake.summary = {
        "currency": "GBP",
        "id": 1,
        "cash": {"availableToTrade": 12.5, "reservedForOrders": 0, "inPies": 0},
    }
    fake.fail = DemoOrderRejected(
        400,
        json.dumps({"title": "Error while placing the order", "detail": "Insufficient funds"}),
    )
    store = _run(tmp_path, fake)
    four = {row["t212_ticker"]: row for row in store["orders"]}["FOURl_EQ"]
    assert four["status"] == "rejected"
    assert four["rejection_reason"] == "insufficient_funds"
    assert _by_ticker(store["plans"])["FOUR.L"]["rejection_reason"] == "insufficient_funds"
    assert store["account_cash"]["available_to_trade"] == 12.5
    rows = [row for row in findings_from_ledger(store) if row["title"] == TITLE_CASH_SHORT]
    assert len(rows) == 1
    assert rows[0]["severity"] == "warn" and rows[0]["auto_fixable"] is False
    assert "FOUR.L" in rows[0]["summary"] and "12.50 GBP" in rows[0]["summary"]
    later = {**store, "generated_at": "2026-11-25T17:45:00+00:00"}
    assert not [row for row in findings_from_ledger(later) if row["title"] == TITLE_CASH_SHORT]


def test_strategy_book_demo_warns_on_a_missed_entry_after_the_fix() -> None:
    def catchup(fill_session: str, ticker: str) -> dict:
        return {
            "leg": "entry_catchup",
            "reason": "missed_entry_order",
            "action": "placed",
            "fill_session": fill_session,
            "ticker": ticker,
            "client_order_ref": f"sbdemo:sp500:{ticker}:primary:x:entry_catchup",
        }

    before = (MISSED_ENTRY_CHECK_FROM - timedelta(days=1)).isoformat()
    ledger = {
        "demo_credentials_present": True,
        "generated_at": "2026-12-04T21:30:00+00:00",
        "plans": [catchup(before, "DELL"), catchup(MISSED_ENTRY_CHECK_FROM.isoformat(), "GEV")],
    }
    rows = [row for row in findings_from_ledger(ledger) if row["title"] == TITLE_MISSED_ENTRY]
    assert len(rows) == 1
    assert rows[0]["severity"] == "warn" and rows[0]["auto_fixable"] is False
    assert "GEV" in rows[0]["summary"] and "DELL" not in rows[0]["summary"]


def test_strategy_book_demo_precision_rejected_before_the_fix_is_resent(tmp_path: Path) -> None:
    _world(tmp_path)
    detail = json.dumps(
        {
            "type": "/api-errors/quantity-precision-mismatch",
            "status": 400,
            "detail": "invalid quantity precision 3",
        }
    )
    ref = "sbdemo:ftse350:FOUR.L:primary:2026-11-10:entry"
    _write(
        tmp_path / "docs/data/strategy_book_demo_ledger.json",
        {
            "orders": [
                {
                    "client_order_ref": ref,
                    "episode_id": "ftse350:FOUR.L:primary:2026-11-10",
                    "leg": "entry",
                    "order_type": "LIMIT",
                    "market": "ftse350",
                    "ticker": "FOUR.L",
                    "t212_ticker": "FOURl_EQ",
                    "side": "BUY",
                    "quantity": 2.4594,
                    "limit_price": 4066.0,
                    "fill_session": "2026-11-11",
                    "status": "rejected",
                    "broker_status": 400,
                    "detail": detail,
                }
            ],
            "plans": [
                {
                    "client_order_ref": ref,
                    "ticker": "FOUR.L",
                    "action": "rejected",
                    "reason": "rejected",
                    "market": "ftse350",
                    "fill_session": "2026-11-11",
                }
            ],
            "fills": [],
            "ledger": [],
        },
    )
    fake = FakeTransport()
    fake.on_place = _precision_gate(3)
    store = _run(tmp_path, fake)
    four = {row["t212_ticker"]: row for row in store["orders"]}["FOURl_EQ"]
    assert four["status"] == "placed"
    assert four["quantity"] == 2.459
    assert _by_ticker(store["plans"])["FOUR.L"]["action"] == "placed"


def test_strategy_book_demo_rate_limited_send_is_retried_next_run(tmp_path: Path) -> None:
    _world(tmp_path)
    _seed_exit_shares(tmp_path)
    fake = FakeTransport()
    fake.fail = DemoRateLimited("HTTP 429: too many requests")
    store = _run(tmp_path, fake)
    assert {row["status"] for row in store["orders"]} == {"rate_limited"}
    plans = _by_ticker(store["plans"])
    assert plans["FOUR.L"]["action"] == "would_place"
    assert plans["FOUR.L"]["reason"] == "rate_limited"
    fake.fail = None
    store = _run(tmp_path, fake)
    assert {row["status"] for row in store["orders"]} == {"placed"}
    assert len(fake.placed) == 2


def _transport(responses: list, sleeps: list[float], min_interval_s: float = 0) -> DemoTransport:
    queue = list(responses)
    seen: list[str] = []

    def opener(req: object) -> tuple:
        seen.append(f"{req.get_method()} {req.full_url}")  # type: ignore[attr-defined]
        return queue.pop(0)

    transport = DemoTransport(
        env={DEMO_KEY_ENV: "k", DEMO_SECRET_ENV: "s"},
        opener=opener,
        min_interval_s=min_interval_s,
        sleep=sleeps.append,
    )
    transport.seen = seen  # type: ignore[attr-defined]
    return transport


def test_strategy_book_demo_transport_waits_out_429_then_gives_up() -> None:
    sleeps: list[float] = []
    transport = _transport([(429, "{}", 3.0), (429, "{}", None), (200, "[]")], sleeps)
    assert transport.pending_orders() == []
    assert sleeps == [3.0, 5.0]

    sleeps.clear()
    transport = _transport([(429, "{}", 120.0)] * 4, sleeps)
    with pytest.raises(DemoRateLimited):
        transport.place_limit({"ticker": "FOURl_EQ", "quantity": 1.0, "limitPrice": 1.0})
    assert sleeps == [30.0, 30.0, 30.0]
    assert len(transport.seen) == 4  # type: ignore[attr-defined]


def test_strategy_book_demo_transport_paces_each_endpoint() -> None:
    sleeps: list[float] = []
    transport = _transport(
        [(200, '{"currency": "GBP"}'), (200, "[]"), (200, "[]"), (200, "[]")],
        sleeps,
        min_interval_s=2.0,
    )
    transport.account_summary()
    transport.pending_orders()
    assert sleeps == []
    transport.pending_orders()
    assert len(sleeps) == 1 and 5.0 < sleeps[0] <= 5.25
    transport.positions()
    assert len(sleeps) == 1


def test_strategy_book_demo_partial_fill_dividend_split_and_cancel(tmp_path: Path) -> None:
    _overlay(tmp_path, [_hit("FOUR.L")])
    _chart(tmp_path, "FOUR.L", 4066.0)
    _observe(tmp_path, [_pending("FOUR.L")])
    fake = FakeTransport()
    fake.place_status = "PARTIALLY_FILLED"
    fake.history = [
        {
            "order": {
                "id": 11,
                "ticker": "FOURl_EQ",
                "side": "BUY",
                "status": "PARTIALLY_FILLED",
                "currency": "GBX",
                "instrument": {"ticker": "FOURl_EQ", "currency": "GBX"},
            },
            "fill": {
                "id": 42,
                "price": 4000.0,
                "quantity": 1.0,
                "filledAt": "2026-11-11T15:00:00Z",
                "type": "TRADE",
                "walletImpact": {
                    "netValue": -40.5,
                    "currency": "GBP",
                    "taxes": [{"name": "STAMP_DUTY", "quantity": 0.2, "currency": "GBP"}],
                },
            },
        },
        {
            "order": {
                "id": 11,
                "ticker": "FOURl_EQ",
                "side": "BUY",
                "status": "PARTIALLY_FILLED",
                "currency": "GBX",
            },
            "fill": {
                "id": 43,
                "price": 0,
                "quantity": 1.0,
                "filledAt": "2026-11-12T08:00:00Z",
                "type": "STOCK_SPLIT",
            },
        },
    ]
    fake.dividends = [
        {
            "reference": "DIV1",
            "amount": 1.25,
            "currency": "GBP",
            "paidOn": "2026-11-12T00:00:00Z",
            "ticker": "FOURl_EQ",
            "type": "ORDINARY",
        }
    ]
    fake.transactions = [
        {
            "reference": "DEP1",
            "amount": 1000.0,
            "currency": "GBP",
            "type": "DEPOSIT",
            "dateTime": "2026-11-01T00:00:00Z",
        }
    ]
    fake.position_rows = [
        {"ticker": "FOURl_EQ", "quantity": 2.0, "instrument": {"ticker": "FOURl_EQ"}}
    ]
    env = {DEMO_KEY_ENV: "k", DEMO_SECRET_ENV: "s"}
    store = run_mirror(
        repo_root=tmp_path,
        now=NOW,
        apply=True,
        place=True,
        transport=fake,
        env=env,
        min_interval_s=0,
    )
    kinds = {event["type"] for event in store["ledger"]}
    assert {"fill", "split", "dividend", "transaction"} <= kinds
    fill = next(event for event in store["ledger"] if event["type"] == "fill")
    assert fill["price"] == 4000.0
    assert fill["taxes"][0]["name"] == "STAMP_DUTY"
    assert fill["slippage"]["status"] == "insufficient_data"
    assert store["reconciliation"]["status"] == "match"
    assert store["slippage"]["measured_count"] == 0

    again = run_mirror(
        repo_root=tmp_path,
        now=NOW,
        apply=True,
        place=True,
        transport=fake,
        env=env,
        min_interval_s=0,
    )
    assert sum(1 for event in again["ledger"] if event["type"] == "dividend") == 1
    assert sum(1 for event in again["ledger"] if event["type"] == "split") == 1

    fake.pending = [{"id": 11}]
    cancelled = run_mirror(
        repo_root=tmp_path,
        now=AFTER_CLOSE,
        apply=True,
        place=True,
        transport=fake,
        env=env,
        min_interval_s=0,
    )
    assert fake.cancelled == [11]
    assert any(row.get("remainder_cancelled") for row in cancelled["orders"])
    assert any(row["status"] == "partial" for row in cancelled["orders"])


def test_strategy_book_demo_cancels_unfilled_order_after_the_close(tmp_path: Path) -> None:
    _overlay(tmp_path, [_hit("FOUR.L")])
    _chart(tmp_path, "FOUR.L")
    _observe(tmp_path, [_pending("FOUR.L")])
    fake = FakeTransport()
    env = {DEMO_KEY_ENV: "k", DEMO_SECRET_ENV: "s"}
    run_mirror(
        repo_root=tmp_path,
        now=NOW,
        apply=True,
        place=True,
        transport=fake,
        env=env,
        min_interval_s=0,
    )
    fake.pending = [{"id": 11}]
    cancelled = run_mirror(
        repo_root=tmp_path,
        now=AFTER_CLOSE,
        apply=True,
        place=True,
        transport=fake,
        env=env,
        min_interval_s=0,
    )
    assert fake.cancelled == [11]
    assert cancelled["orders"][0]["status"] == "cancelled"
    assert fake.calls == 1
    assert fake.market_calls == 0


def test_strategy_book_demo_reconciliation_mismatch_and_delisting() -> None:
    events = [
        {
            "event_id": "fill:7",
            "type": "fill",
            "t212_ticker": "FOURl_EQ",
            "side": "BUY",
            "quantity": 1.0,
            "price": 4066.0,
            "fill_id": 7,
            "cash": {"currency": "GBP", "net_value": -40.0},
        }
    ]
    note_delistings(events, [])
    assert events[-1]["type"] == "delisting"
    assert events[-1]["cash"] is None
    mismatch = reconcile(
        events,
        {
            "positions": [{"ticker": "FOURl_EQ", "quantity": 5}],
            "history_orders": [],
            "dividends": [],
            "transactions": [],
            "gaps": [],
        },
    )
    assert mismatch["status"] == "mismatch"
    missing = reconcile(
        events,
        {
            "positions": None,
            "history_orders": [],
            "dividends": [],
            "transactions": [],
            "gaps": [],
        },
    )
    assert missing["status"] == "insufficient_data"
    assert not any(diff["kind"] == "position" for diff in missing["diffs"])


def test_strategy_book_demo_slippage_and_order_cap() -> None:
    buy = compute_slippage(book_price=100.0, raw_price=100.5, side="BUY", half_spread=0.00025)
    assert buy["status"] == "measured"
    assert buy["slippage_pct"] == pytest.approx(0.005)
    assert buy["vs_half_spread"] == pytest.approx(0.005 - 0.00025)
    sell = compute_slippage(book_price=100.0, raw_price=99.0, side="SELL", half_spread=0.00025)
    assert sell["slippage_pct"] == pytest.approx(0.01)
    assert compute_slippage(book_price=None, raw_price=1, side="BUY", half_spread=0)["status"] == (
        "insufficient_data"
    )

    plans = [
        {"action": "would_place", "leg": "entry", "ticker": f"T{i}", "client_order_ref": f"r{i}"}
        for i in range(ORDER_CAP + 1)
    ]
    used = apply_order_cap(plans, order_cap=10_000)
    assert used == ORDER_CAP
    assert sum(plan["action"] == "would_place" for plan in plans) == ORDER_CAP
    assert sum(plan.get("reason") == "order_cap" for plan in plans) == 1


def test_strategy_book_demo_account_currency_and_place_without_apply(tmp_path: Path) -> None:
    _overlay(tmp_path, [_hit("FOUR.L")])
    _chart(tmp_path, "FOUR.L")
    _observe(tmp_path, [_pending("FOUR.L")])
    env = {DEMO_KEY_ENV: "k", DEMO_SECRET_ENV: "s"}
    fake = FakeTransport()
    fake.summary = {"currency": "", "id": 1}
    blocked = run_mirror(
        repo_root=tmp_path,
        now=NOW,
        apply=True,
        place=True,
        transport=fake,
        env=env,
        min_interval_s=0,
    )
    assert fake.calls == 0
    assert blocked["plans"][0]["reason"] == "account_currency_missing"

    refused = run_mirror(
        repo_root=tmp_path,
        now=NOW,
        apply=False,
        place=True,
        transport=FakeTransport(),
        env=env,
        min_interval_s=0,
    )
    assert refused["placement"] == "skipped_place_requires_apply"
    assert refused["orders"] == []


def test_strategy_book_demo_currency_rules() -> None:
    assert account_accepts("GBP", "GBX")
    assert account_accepts("GBP", "USD")
    assert not account_accepts("GBP", "")
    assert not account_accepts("", "USD")
    assert not fx_conversion("GBP", "GBX")
    assert not fx_conversion("GBP", "GBP")
    assert fx_conversion("GBP", "USD")
    assert fx_conversion("GBP", "EUR")
    assert fx_fee([{"name": "STAMP_DUTY", "quantity": 0.2}]) is None
    assert fx_fee(
        [
            {"name": "CURRENCY_CONVERSION_FEE", "quantity": -0.12},
            {"name": "STAMP_DUTY", "quantity": 0.2},
        ]
    ) == pytest.approx(0.12)


def _us_world(root: Path) -> None:
    _write(
        root / "docs/data/library/t212_coverage/by_market/sp500.json",
        {"rows": [_hit("CRM", "CRM_US_EQ", "USD")]},
    )
    _write(
        root / "docs/data/charts/CRM.json",
        {
            "ticker": "CRM",
            "currency": "USD",
            "as_of": "2026-11-10T22:00:00+00:00",
            "dates": ["2026-11-09", SIGNAL],
            "closes": [250.0, 255.0],
        },
    )
    pending = _pending("CRM")
    pending.update({"market": "sp500", "currency": "USD"})
    _observe(root, [pending])


def test_strategy_book_demo_gbp_account_sends_a_us_entry_and_records_the_fx_fee(
    tmp_path: Path,
) -> None:
    _us_world(tmp_path)
    fake = FakeTransport()
    env = {DEMO_KEY_ENV: "k", DEMO_SECRET_ENV: "s"}
    store = run_mirror(
        repo_root=tmp_path,
        now=US_NOW,
        apply=True,
        place=True,
        transport=fake,
        env=env,
        min_interval_s=0,
    )
    assert fake.calls == 1
    assert fake.placed[0]["ticker"] == "CRM_US_EQ"
    assert fake.placed[0]["limitPrice"] == 262.65
    plan = store["plans"][0]
    assert plan["action"] == "placed"
    assert plan["fx_conversion"] is True
    assert plan["account_currency"] == "GBP"
    order = store["orders"][0]
    assert order["fx_conversion"] is True
    assert order["limit_currency"] == "USD"

    fake.history = [
        {
            "order": {
                "id": 11,
                "ticker": "CRM_US_EQ",
                "side": "BUY",
                "status": "FILLED",
                "currency": "USD",
            },
            "fill": {
                "id": 90,
                "price": 255.0,
                "quantity": 0.3921,
                "filledAt": "2026-11-11T15:00:00Z",
                "type": "TRADE",
                "walletImpact": {
                    "netValue": -78.12,
                    "currency": "GBP",
                    "fxRate": 0.78,
                    "taxes": [
                        {"name": "CURRENCY_CONVERSION_FEE", "quantity": 0.12, "currency": "GBP"}
                    ],
                },
            },
        }
    ]
    fake.position_rows = [{"ticker": "CRM_US_EQ", "quantity": 0.3921}]
    again = run_mirror(
        repo_root=tmp_path,
        now=US_NOW,
        apply=True,
        place=True,
        transport=fake,
        env=env,
        min_interval_s=0,
    )
    fill = again["fills"][0]
    assert fill["fx_conversion"] is True
    assert fill["fx_rate"] == 0.78
    assert fill["fx_fee"] == pytest.approx(0.12)
    assert fill["fx_fee_pct"] == pytest.approx(0.12 / 78.12)
    assert fill["currency"] == "USD" and fill["cash_currency"] == "GBP"
    assert again["slippage"]["fx_fee_count"] == 1
    assert again["summary"]["fx_fee_median_pct"] == pytest.approx(0.12 / 78.12)
    assert again["reconciliation"]["status"] == "match"


def test_strategy_book_demo_fx_rejection_is_final_and_warns(tmp_path: Path) -> None:
    _us_world(tmp_path)
    fake = FakeTransport()
    fake.fail = DemoOrderRejected(400, "/api-errors/instrument-currency not supported")
    env = {DEMO_KEY_ENV: "k", DEMO_SECRET_ENV: "s"}
    store = run_mirror(
        repo_root=tmp_path,
        now=US_NOW,
        apply=True,
        place=True,
        transport=fake,
        env=env,
        min_interval_s=0,
    )
    assert store["orders"][0]["status"] == "rejected"
    rows = [row for row in findings_from_ledger(store) if row["title"] == TITLE_FX_REJECTED]
    assert len(rows) == 1
    assert rows[0]["severity"] == "warn" and rows[0]["auto_fixable"] is False
    assert "CRM" in rows[0]["summary"]
    fake.fail = None
    run_mirror(
        repo_root=tmp_path,
        now=US_NOW,
        apply=True,
        place=True,
        transport=fake,
        env=env,
        min_interval_s=0,
    )
    assert fake.calls == 1


def _open_episode(**extra: object) -> dict:
    row = {
        "episode_id": "ftse350:FOUR.L:primary:2026-11-10",
        "market": "ftse350",
        "ticker": "FOUR.L",
        "column": "primary",
        "status": "open",
        "signal_session": SIGNAL,
        "fill_session": "2026-11-11",
        "return_entry_fill": 4136.0,
        "t212_listed": "unknown",
        "currency": "GBP",
    }
    row.update(extra)
    return row


def test_strategy_book_demo_buys_an_open_primary_the_mirror_never_sent(tmp_path: Path) -> None:
    _overlay(tmp_path, [_hit("FOUR.L")])
    _chart(tmp_path, "FOUR.L", 4100.0, last="2026-11-11")
    _observe(tmp_path, [], [_open_episode()])
    fake = FakeTransport()
    early = _run(tmp_path, fake, datetime(2026, 11, 12, 10, 0, tzinfo=UTC))
    plan = next(row for row in early["plans"] if row["leg"] == "entry_catchup")
    assert plan["action"] == "waiting"
    assert plan["reason"] == "missed_entry_order"
    assert fake.market_calls == 0

    store = _run(tmp_path, fake, CATCH_NOW)
    assert fake.market_orders == [{"ticker": "FOURl_EQ", "quantity": 2.439}]
    plan = next(row for row in store["plans"] if row["leg"] == "entry_catchup")
    assert plan["client_order_ref"] == "sbdemo:ftse350:FOUR.L:primary:2026-11-10:entry_catchup"
    assert plan["side"] == "BUY"
    assert plan["order_type"] == "MARKET"
    assert plan["sizing_close"] == 4100.0
    assert plan["sessions_late"] == 1
    order = next(row for row in store["orders"] if row["leg"] == "entry_catchup")
    assert order["catchup_reason"] == "missed_entry_order"
    assert order["attempt_count"] == 1

    fake.history = [
        {
            "order": {"id": 77, "ticker": "FOURl_EQ", "side": "BUY", "status": "FILLED"},
            "fill": {
                "id": 95,
                "price": 4150.0,
                "quantity": 2.439,
                "filledAt": "2026-11-12T16:11:00Z",
                "type": "TRADE",
                "walletImpact": {"netValue": -101.7, "currency": "GBP"},
            },
        }
    ]
    again = _run(tmp_path, fake, CATCH_NOW)
    assert fake.market_calls == 1
    fill = next(row for row in again["fills"] if row["leg"] == "entry_catchup")
    assert fill["timing"] == "catchup"
    assert fill["sessions_late"] == 1
    assert fill["slippage"]["slippage_pct"] == pytest.approx(4150.0 / 4136.0 - 1)
    assert again["slippage"]["catchup_count"] == 1
    assert again["execution"]["entry_catchups_sent"] == 1
    later = _run(tmp_path, fake, datetime(2026, 11, 13, 16, 10, tzinfo=UTC))
    assert fake.market_calls == 1
    assert not any(row["action"] == "would_place" for row in later["plans"])


class _QueuedMarketTransport(FakeTransport):
    """Market orders stay working on the demo host until the test clears them."""

    def __init__(self) -> None:
        super().__init__()
        self.next_id = 77

    def place_market(self, body: dict) -> dict:
        response = super().place_market(body)
        response.update({"id": self.next_id, "status": "NEW", "filledQuantity": 0})
        self.pending.append({"id": self.next_id, "ticker": body["ticker"], "side": "BUY"})
        self.next_id += 1
        return response


def test_strategy_book_demo_catchup_works_its_send_session_then_retries(
    tmp_path: Path,
) -> None:
    _overlay(tmp_path, [_hit("FOUR.L")])
    _chart(tmp_path, "FOUR.L", 4100.0, last="2026-11-11")
    _observe(tmp_path, [], [_open_episode()])
    fake = _QueuedMarketTransport()
    sent = _run(tmp_path, fake, CATCH_NOW)
    assert fake.market_calls == 1
    assert fake.cancelled == []
    order = next(row for row in sent["orders"] if row["leg"] == "entry_catchup")
    assert order["status"] == "placed"
    assert order["send_session"] == "2026-11-12"

    closed = _run(tmp_path, fake, datetime(2026, 11, 12, 17, 45, tzinfo=UTC))
    assert fake.cancelled == [77]
    order = next(row for row in closed["orders"] if row["leg"] == "entry_catchup")
    assert order["status"] == "cancelled"
    assert order["remainder_cancelled"] is True

    fake.pending = []
    retried = _run(tmp_path, fake, datetime(2026, 11, 13, 16, 10, tzinfo=UTC))
    assert fake.market_calls == 2
    assert fake.market_orders[-1] == {"ticker": "FOURl_EQ", "quantity": 2.439}
    order = next(row for row in retried["orders"] if row["leg"] == "entry_catchup")
    assert order["status"] == "placed"
    assert order["attempt_count"] == 2
    assert order["broker_order_id"] == 78
    assert order["prior_broker_order_ids"] == [77]
    assert order["remainder_cancelled"] is False
    assert order["send_session"] == "2026-11-13"

    fake.pending = []
    fake.history = [
        {
            "order": {"id": 77, "ticker": "FOURl_EQ", "side": "BUY", "status": "FILLED"},
            "fill": {
                "id": 96,
                "price": 4150.0,
                "quantity": 1.0,
                "filledAt": "2026-11-12T16:12:00Z",
                "type": "TRADE",
                "walletImpact": {"netValue": -41.7, "currency": "GBP"},
            },
        }
    ]
    late = _run(tmp_path, fake, datetime(2026, 11, 13, 16, 20, tzinfo=UTC))
    fill = next(row for row in late["ledger"] if row.get("fill_id") == 96)
    assert fill["episode_id"] == EPISODE
    assert fill["leg"] == "entry_catchup"


def test_strategy_book_demo_cancelled_catchup_stops_at_the_attempt_limit(
    tmp_path: Path,
) -> None:
    _overlay(tmp_path, [_hit("FOUR.L")])
    _chart(tmp_path, "FOUR.L", 4100.0, last="2026-11-11")
    _observe(tmp_path, [], [_open_episode()])
    catchup = {
        "client_order_ref": f"sbdemo:{EPISODE}:entry_catchup",
        "episode_id": EPISODE,
        "leg": "entry_catchup",
        "order_type": "MARKET",
        "market": "ftse350",
        "ticker": "FOUR.L",
        "t212_ticker": "FOURl_EQ",
        "side": "BUY",
        "quantity": 2.439,
        "fill_session": "2026-11-11",
        "send_session": "2026-11-11",
        "broker_order_id": 70,
        "status": "cancelled",
        "remainder_cancelled": True,
        "attempt_count": CATCHUP_ATTEMPT_LIMIT,
    }
    _write(
        tmp_path / "docs/data/strategy_book_demo_ledger.json",
        {"orders": [catchup], "plans": [], "fills": [], "ledger": []},
    )
    fake = FakeTransport()
    store = _run(tmp_path, fake, CATCH_NOW)
    assert fake.market_calls == 0
    plan = next(row for row in store["plans"] if row["leg"] == "entry_catchup")
    assert plan["action"] == "stuck"
    assert plan["reason"] == "catchup_attempt_limit"


def _entry_order(status: str, **extra: object) -> dict:
    row = {
        "client_order_ref": "sbdemo:ftse350:FOUR.L:primary:2026-11-10:entry",
        "episode_id": "ftse350:FOUR.L:primary:2026-11-10",
        "leg": "entry",
        "order_type": "LIMIT",
        "market": "ftse350",
        "ticker": "FOUR.L",
        "t212_ticker": "FOURl_EQ",
        "side": "BUY",
        "quantity": 2.459,
        "limit_price": 4066.0,
        "limit_currency": "GBX",
        "fill_session": "2026-11-11",
        "broker_order_id": 11,
        "status": status,
    }
    row.update(extra)
    return row


@pytest.mark.parametrize(
    ("order", "held", "bought"),
    [
        (_entry_order("cancelled", remainder_cancelled=True), 0.0, 2.459),
        (_entry_order("partial", remainder_cancelled=True), 1.0, 1.459),
        (_entry_order("placed"), 0.0, None),
        (_entry_order("partial", remainder_cancelled=False), 1.0, None),
    ],
)
def test_strategy_book_demo_unfilled_entry_catches_up_what_the_book_holds(
    tmp_path: Path, order: dict, held: float, bought: float | None
) -> None:
    _overlay(tmp_path, [_hit("FOUR.L")])
    _chart(tmp_path, "FOUR.L", 4100.0, last="2026-11-11")
    _observe(tmp_path, [], [_open_episode()])
    ledger = []
    if held:
        fill = _buy_fill(held)
        fill["client_order_ref"] = order["client_order_ref"]
        ledger.append(fill)
    _write(
        tmp_path / "docs/data/strategy_book_demo_ledger.json",
        {"orders": [order], "plans": [], "fills": [], "ledger": ledger},
    )
    fake = FakeTransport()
    store = _run(tmp_path, fake, CATCH_NOW)
    if bought is None:
        assert fake.market_calls == 0
        assert not any(row["leg"] == "entry_catchup" for row in store["plans"])
        return
    assert fake.market_orders == [{"ticker": "FOURl_EQ", "quantity": bought}]
    plan = next(row for row in store["plans"] if row["leg"] == "entry_catchup")
    assert plan["reason"] == "unfilled_entry"


def test_strategy_book_demo_sells_shares_the_book_never_filled(tmp_path: Path) -> None:
    _overlay(tmp_path, [_hit("FOUR.L")])
    _chart(tmp_path, "FOUR.L")
    _observe(
        tmp_path,
        [
            {
                "kind": "memo_not_ready",
                "market": "ftse350",
                "ticker": "FOUR.L",
                "session": SIGNAL,
                "fill_session": "2026-11-11",
                "column": "primary",
            }
        ],
    )
    _write(
        tmp_path / "docs/data/strategy_book_demo_ledger.json",
        {
            "orders": [_entry_order("placed")],
            "plans": [],
            "fills": [],
            "ledger": [_buy_fill(2.459)],
        },
    )
    fake = FakeTransport()
    store = _run(tmp_path, fake, CATCH_NOW)
    assert fake.market_orders == [{"ticker": "FOURl_EQ", "quantity": -2.459}]
    plan = next(row for row in store["plans"] if row["leg"] == "exit_catchup")
    assert plan["reason"] == "book_not_filled"
    assert plan["market"] == "ftse350"
    assert plan["sessions_late"] == 1


def test_strategy_book_demo_exit_with_unknown_listing_uses_the_overlay(tmp_path: Path) -> None:
    _overlay(tmp_path, [_hit("FOUR.L")])
    _chart(tmp_path, "FOUR.L", 4300.0, last="2026-11-11")
    _observe(
        tmp_path,
        [],
        [_open_episode(pending_exit=True, exit_signal_session="2026-11-11")],
    )
    _write(
        tmp_path / "docs/data/strategy_book_demo_ledger.json",
        {"orders": [], "plans": [], "fills": [], "ledger": [_buy_fill(2.459)]},
    )
    fake = FakeTransport()
    store = _run(tmp_path, fake, CATCH_NOW)
    sell = fake.placed[0]
    assert sell == {
        "ticker": "FOURl_EQ",
        "quantity": -2.459,
        "limitPrice": 4171.0,
        "timeValidity": "GOOD_TILL_CANCEL",
    }
    plan = next(row for row in store["plans"] if row["leg"] == "exit")
    assert plan["fill_session"] == "2026-11-12"
    assert plan["action"] == "placed"


def test_strategy_book_demo_stale_quote_and_missed_session(tmp_path: Path) -> None:
    _overlay(tmp_path, [_hit("FOUR.L")])
    _chart(tmp_path, "FOUR.L", last="2026-11-09")
    _observe(tmp_path, [_pending("FOUR.L")])
    observe = json.loads(
        (tmp_path / "docs/data/strategy_book_observe.json").read_text(encoding="utf-8")
    )
    stale = build_plans(tmp_path, observe, NOW)
    assert stale[0]["reason"] == "stale_quote"
    _chart(tmp_path, "FOUR.L", last=SIGNAL)
    missed = build_plans(tmp_path, observe, AFTER_CLOSE)
    assert missed[0]["reason"] == "missed_fill_session"


def test_strategy_book_demo_ops_monitor_findings(tmp_path: Path) -> None:
    from value_investor.ops_monitor import check_strategy_book_demo_mirror

    missing = check_strategy_book_demo_mirror(repo_root=tmp_path)
    assert [row.title for row in missing] == [TITLE_NOT_CONFIGURED]
    assert missing[0].auto_fixable is False
    assert missing[0].severity == "info"

    ledger_path = tmp_path / "docs/data/strategy_book_demo_ledger.json"
    ledger_path.parent.mkdir(parents=True)
    ledger_path.write_text("{", encoding="utf-8")
    broken = check_strategy_book_demo_mirror(repo_root=tmp_path)
    assert broken[0].title == TITLE_MISMATCH
    assert broken[0].severity == "warn"
    assert broken[0].auto_fixable is False

    payload = {
        "demo_credentials_present": True,
        "summary": {"orders_sent": 2, "would_place": 0},
        "orders_sent": 2,
        "reconciliation": {"status": "mismatch", "diffs": [{"kind": "position"}]},
        "fills": [
            {"slippage": {"status": "measured", "slippage_pct": 0.001}},
            {"slippage": {"status": "measured", "slippage_pct": 0.002}},
            {"slippage": {"status": "measured", "slippage_pct": 0.003}},
        ],
    }
    rows = findings_from_ledger(payload)
    assert {row["title"] for row in rows} == {TITLE_ORDERS_PLACED, TITLE_MISMATCH, TITLE_SLIPPAGE}
    assert all(row["auto_fixable"] is False for row in rows)
    ledger_path.write_text(json.dumps(payload), encoding="utf-8")
    checked = check_strategy_book_demo_mirror(repo_root=tmp_path)
    assert all(row.auto_fixable is False for row in checked)
    assert {row.title for row in checked} == {TITLE_ORDERS_PLACED, TITLE_MISMATCH, TITLE_SLIPPAGE}


def test_strategy_book_demo_cli_dry_run(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _overlay(tmp_path, [_hit("FOUR.L")])
    _chart(tmp_path, "FOUR.L")
    _observe(tmp_path, [_pending("FOUR.L")])
    code = main(["--repo-root", str(tmp_path), "--as-of", "2026-11-11T16:10:00+00:00"])
    assert code == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["placement"] == "dry_run"
    assert printed["would_place"] == 1
    assert printed["influences_live"] is False


def test_strategy_book_demo_ingest_matches_statement() -> None:
    events: list[dict] = []
    fills: list[dict] = []
    statement = {
        "positions": [{"ticker": "FOURl_EQ", "quantity": 2.0}],
        "history_orders": [
            {
                "order": {"id": 11, "ticker": "FOURl_EQ", "side": "BUY", "status": "FILLED"},
                "fill": {
                    "id": 7,
                    "price": 4066,
                    "quantity": 1,
                    "filledAt": "2026-11-11T16:30:00Z",
                    "type": "TRADE",
                    "walletImpact": {"netValue": -40.66, "currency": "GBP"},
                },
            },
            {
                "order": {"id": 11, "ticker": "FOURl_EQ", "side": "BUY"},
                "fill": {
                    "id": 8,
                    "quantity": 1,
                    "filledAt": "2026-11-12T00:00:00Z",
                    "type": "STOCK_SPLIT",
                },
            },
        ],
        "dividends": [
            {
                "reference": "DIV1",
                "amount": 1.25,
                "currency": "GBP",
                "paidOn": "2026-11-12T00:00:00Z",
                "ticker": "FOURl_EQ",
            }
        ],
        "transactions": [
            {
                "reference": "DEP1",
                "amount": 100,
                "currency": "GBP",
                "type": "DEPOSIT",
                "dateTime": "2026-11-01T00:00:00Z",
            }
        ],
        "gaps": [],
    }
    orders = {
        "ref": {
            "client_order_ref": "ref",
            "episode_id": "ep",
            "leg": "entry",
            "broker_order_id": 11,
            "half_spread": 0.00025,
        }
    }
    episodes = {"ep": {"status": "open", "return_entry_fill": 4066.0}}
    gaps = ingest_statement(events, fills, statement, orders, episodes)
    assert gaps == []
    result = reconcile(events, statement)
    assert result["status"] == "match"
    assert {event["type"] for event in events} == {"fill", "split", "dividend", "transaction"}
    fill = next(event for event in events if event["type"] == "fill")
    assert fill["slippage"]["status"] == "measured"
    assert fill["slippage"]["slippage_pct"] == pytest.approx(0.0)


def test_strategy_book_demo_cancelled_order_is_not_a_fill_gap() -> None:
    statement = {
        "history_orders": [
            {"order": {"id": 12, "ticker": "FOURl_EQ", "side": "BUY", "status": "CANCELLED"}},
            {"order": {"id": 13, "ticker": "FOURl_EQ", "side": "BUY", "status": "FILLED"}},
        ]
    }
    gaps = ingest_statement([], [], statement, {}, {})
    assert gaps == ["history fill without fill.id"]


EPISODE = "ftse350:FOUR.L:primary:2026-11-10"
CATCH_NOW = datetime(2026, 11, 12, 16, 10, tzinfo=UTC)
ENV = {DEMO_KEY_ENV: "k", DEMO_SECRET_ENV: "s"}


def _buy_fill(quantity: float, fill_id: int = 1) -> dict:
    return {
        "event_id": f"fill:{fill_id}",
        "type": "fill",
        "episode_id": EPISODE,
        "t212_ticker": "FOURl_EQ",
        "side": "BUY",
        "quantity": quantity,
        "price": 4066.0,
        "currency": "GBX",
        "fill_id": fill_id,
    }


def _exit_order(status: str, **extra: object) -> dict:
    row = {
        "client_order_ref": f"sbdemo:{EPISODE}:exit",
        "episode_id": EPISODE,
        "leg": "exit",
        "order_type": "LIMIT",
        "status": status,
        "side": "SELL",
        "quantity": 2.5,
        "limit_price": 4066.0,
        "limit_currency": "GBX",
        "t212_ticker": "FOURl_EQ",
        "ticker": "FOUR.L",
        "market": "ftse350",
        "column": "primary",
        "fill_session": "2026-11-11",
        "broker_order_id": 11,
        "half_spread": 0.00025,
        "influences_live": False,
    }
    row.update(extra)
    return row


def _closed_episode() -> dict:
    return {
        "episode_id": EPISODE,
        "market": "ftse350",
        "ticker": "FOUR.L",
        "column": "primary",
        "status": "closed",
        "signal_session": SIGNAL,
        "exit_session": "2026-11-11",
        "exit_fill": 4100.0,
        "pending_exit": False,
        "t212_listed": True,
        "currency": "GBP",
    }


def _seed_held(root: Path, orders: list[dict], ledger: list[dict]) -> None:
    _overlay(root, [_hit("FOUR.L")])
    _chart(root, "FOUR.L")
    _observe(root, [], [_closed_episode()])
    _write(
        root / "docs/data/strategy_book_demo_ledger.json",
        {"orders": orders, "plans": [], "fills": [], "ledger": ledger},
    )


def test_strategy_book_demo_unfilled_exit_catches_up_on_the_next_run(tmp_path: Path) -> None:
    _seed_held(tmp_path, [_exit_order("placed")], [_buy_fill(2.5)])
    fake = FakeTransport()
    fake.pending = [
        {"id": 11, "ticker": "FOURl_EQ", "side": "SELL", "quantity": -2.5, "limitPrice": 4066}
    ]
    cancelled = run_mirror(
        repo_root=tmp_path,
        now=CATCH_NOW,
        apply=True,
        place=True,
        transport=fake,
        env=ENV,
        min_interval_s=0,
    )
    assert fake.market_calls == 0
    assert cancelled["orders"][0]["status"] == "cancelled"
    fake.history = [
        {
            "order": {
                "id": 77,
                "ticker": "FOURl_EQ",
                "side": "SELL",
                "status": "FILLED",
                "currency": "GBX",
            },
            "fill": {
                "id": 90,
                "price": 4200.0,
                "quantity": 2.5,
                "filledAt": "2026-11-12T16:35:00Z",
                "type": "TRADE",
                "walletImpact": {"netValue": 105.0, "currency": "GBP"},
            },
        }
    ]
    caught = run_mirror(
        repo_root=tmp_path,
        now=CATCH_NOW,
        apply=True,
        place=True,
        transport=fake,
        env=ENV,
        min_interval_s=0,
    )
    assert fake.market_calls == 1
    assert fake.market_orders == [{"ticker": "FOURl_EQ", "quantity": -2.5}]
    plan = next(row for row in caught["plans"] if row["leg"] == "exit_catchup")
    assert plan["client_order_ref"] == f"sbdemo:{EPISODE}:exit_catchup"
    assert plan["reason"] == "unfilled_exit"
    assert plan["sessions_late"] == 1
    assert plan["order_type"] == "MARKET"
    fill = next(row for row in caught["ledger"] if row.get("timing") == "catchup")
    assert fill["slippage"]["status"] == "measured"
    assert fill["slippage"]["slippage_pct"] == pytest.approx(1 - 4200.0 / 4100.0)
    assert fill["sessions_late"] == 1
    assert caught["slippage"]["catchup_count"] == 1
    assert caught["slippage"]["on_time_count"] == 0
    again = run_mirror(
        repo_root=tmp_path,
        now=CATCH_NOW,
        apply=True,
        place=True,
        transport=fake,
        env=ENV,
        min_interval_s=0,
    )
    assert fake.market_calls == 1
    assert again["orders_sent"] == 0


def test_strategy_book_demo_partial_exit_catches_up_the_remainder_only(tmp_path: Path) -> None:
    sell = _buy_fill(1.0, fill_id=2)
    sell["side"] = "SELL"
    sell["event_id"] = "fill:2"
    _seed_held(
        tmp_path,
        [_exit_order("partial", remainder_cancelled=False)],
        [_buy_fill(2.5), sell],
    )
    fake = FakeTransport()
    fake.pending = [{"id": 11}]
    run_mirror(
        repo_root=tmp_path,
        now=CATCH_NOW,
        apply=True,
        place=True,
        transport=fake,
        env=ENV,
        min_interval_s=0,
    )
    assert fake.market_calls == 0
    assert fake.cancelled == [11]
    caught = run_mirror(
        repo_root=tmp_path,
        now=CATCH_NOW,
        apply=True,
        place=True,
        transport=fake,
        env=ENV,
        min_interval_s=0,
    )
    assert fake.market_orders == [{"ticker": "FOURl_EQ", "quantity": -1.5}]
    plan = next(row for row in caught["plans"] if row["leg"] == "exit_catchup")
    assert plan["reason"] == "unfilled_exit"
    assert plan["quantity"] == 1.5


def test_strategy_book_demo_closed_episode_without_exit_order_catches_up(tmp_path: Path) -> None:
    _seed_held(tmp_path, [], [_buy_fill(2.0)])
    fake = FakeTransport()
    store = run_mirror(
        repo_root=tmp_path,
        now=CATCH_NOW,
        apply=True,
        place=True,
        transport=fake,
        env=ENV,
        min_interval_s=0,
    )
    assert fake.market_orders == [{"ticker": "FOURl_EQ", "quantity": -2.0}]
    plan = next(row for row in store["plans"] if row["leg"] == "exit_catchup")
    assert plan["reason"] == "missed_exit_order"
    assert plan["sessions_late"] == 1
    assert fake.calls == 0


def test_strategy_book_demo_catchup_stuck_after_five_rejections(tmp_path: Path) -> None:
    from value_investor.ops_monitor import check_strategy_book_demo_mirror

    _seed_held(tmp_path, [], [_buy_fill(2.0)])
    fake = FakeTransport()
    fake.market_fail = DemoOrderRejected(400, "market closed")
    store = {}
    for _ in range(CATCHUP_ATTEMPT_LIMIT):
        store = run_mirror(
            repo_root=tmp_path,
            now=CATCH_NOW,
            apply=True,
            place=True,
            transport=fake,
            env=ENV,
            min_interval_s=0,
        )
    assert fake.market_calls == CATCHUP_ATTEMPT_LIMIT
    order = next(row for row in store["orders"] if row["leg"] == "exit_catchup")
    assert order["status"] == "rejected"
    assert order["attempt_count"] == CATCHUP_ATTEMPT_LIMIT
    titles = {row["title"]: row for row in findings_from_ledger(store)}
    assert titles[TITLE_STUCK]["severity"] == "warn"
    assert titles[TITLE_STUCK]["auto_fixable"] is False
    checked = check_strategy_book_demo_mirror(repo_root=tmp_path)
    stuck = next(row for row in checked if row.title == TITLE_STUCK)
    assert stuck.severity == "warn"
    assert stuck.auto_fixable is False
    run_mirror(
        repo_root=tmp_path,
        now=CATCH_NOW,
        apply=True,
        place=True,
        transport=fake,
        env=ENV,
        min_interval_s=0,
    )
    assert fake.market_calls == CATCHUP_ATTEMPT_LIMIT


def test_strategy_book_demo_catchup_unknown_adopts_a_fill_instead_of_resending(
    tmp_path: Path,
) -> None:
    _seed_held(tmp_path, [], [_buy_fill(2.0)])
    fake = FakeTransport()
    fake.market_fail = DemoTransportError("timeout")
    run_mirror(
        repo_root=tmp_path,
        now=CATCH_NOW,
        apply=True,
        place=True,
        transport=fake,
        env=ENV,
        min_interval_s=0,
    )
    assert fake.market_calls == 1
    fake.market_fail = None
    fake.history = [
        {
            "order": {"id": 77, "ticker": "FOURl_EQ", "side": "SELL", "status": "FILLED"},
            "fill": {
                "id": 91,
                "price": 4100.0,
                "quantity": 2.0,
                "filledAt": "2026-11-12T18:05:00Z",
                "type": "TRADE",
            },
        }
    ]
    second = run_mirror(
        repo_root=tmp_path,
        now=CATCH_NOW,
        apply=True,
        place=True,
        transport=fake,
        env=ENV,
        min_interval_s=0,
    )
    assert fake.market_calls == 1
    adopted = next(row for row in second["orders"] if row["leg"] == "exit_catchup")
    assert adopted["status"] == "filled"
    assert adopted["broker_order_id"] == 77


NEAR_CLOSE = (
    Path(__file__).resolve().parents[1] / ".github/workflows/strategy-book-demo-near-close.yml"
)
IMPORT_CRONS = Path(__file__).resolve().parents[1] / ".github/workflows/import-ingest-crons.yml"


def test_strategy_book_demo_send_window_edges() -> None:
    day = "2026-11-11"
    assert send_window("ftse350", day, datetime(2026, 11, 11, 15, 49, tzinfo=UTC)) == "early"
    assert send_window("ftse350", day, datetime(2026, 11, 11, 15, 50, tzinfo=UTC)) == "open"
    assert send_window("ftse350", day, datetime(2026, 11, 11, 16, 27, tzinfo=UTC)) == "open"
    assert send_window("ftse350", day, datetime(2026, 11, 11, 16, 28, tzinfo=UTC)) == "closed"
    assert send_window("sp500", day, datetime(2026, 11, 11, 20, 40, tzinfo=UTC)) == "open"
    assert send_window("sp500", day, NOW) == "early"
    assert send_window("ftse350", "2026-07-15", datetime(2026, 7, 15, 15, 10, tzinfo=UTC)) == "open"
    assert send_window("ftse350", "2026-11-14", datetime(2026, 11, 14, 16, 10, tzinfo=UTC)) == (
        "early"
    )
    assert send_window("nowhere", day, NOW) is None


@pytest.mark.parametrize("day", ["2026-01-14", "2026-07-15", "2026-11-11"])
def test_strategy_book_demo_every_listed_market_has_a_near_close_slot(day: str) -> None:
    from datetime import date, timedelta

    from value_investor.strategy_book_rules import MARKET_CLOSE_LOCAL, session_close

    session = date.fromisoformat(day)
    for market in MARKET_CLOSE_LOCAL:
        if market in NEAR_CLOSE_UNSLOTTED_MARKETS:
            continue
        close_at = session_close(market, session)
        slots = [
            datetime(session.year, session.month, session.day, hour, minute, tzinfo=UTC)
            for hour, minute in NEAR_CLOSE_SLOTS_UTC
        ]
        hits = [slot for slot in slots if send_window(market, session, slot) == "open"]
        assert hits, f"{market} has no near-close slot on {day} (close {close_at})"
        assert all(close_at - slot >= timedelta(minutes=15) for slot in hits), market


def test_strategy_book_demo_entry_waits_for_its_near_close_window(tmp_path: Path) -> None:
    _overlay(tmp_path, [_hit("FOUR.L")])
    _chart(tmp_path, "FOUR.L")
    _observe(tmp_path, [_pending("FOUR.L")])
    fake = FakeTransport()
    morning = _run(tmp_path, fake, datetime(2026, 11, 11, 10, 0, tzinfo=UTC))
    assert fake.calls == 0
    assert morning["plans"][0]["action"] == "waiting"
    assert morning["plans"][0]["send_session"] == "2026-11-11"
    first_wait = morning["plans"][0]["waiting_since"]
    again = _run(tmp_path, fake, datetime(2026, 11, 11, 12, 0, tzinfo=UTC))
    assert again["plans"][0]["waiting_since"] == first_wait
    late = _run(tmp_path, fake, datetime(2026, 11, 11, 16, 29, tzinfo=UTC))
    assert fake.calls == 0
    assert late["plans"][0]["reason"] == "missed_send_window"

    _us_world(tmp_path / "us")
    us = FakeTransport()
    after_london = _run(tmp_path / "us", us, datetime(2026, 11, 11, 17, 45, tzinfo=UTC))
    assert us.calls == 0
    assert after_london["plans"][0]["action"] == "waiting"
    _run(tmp_path / "us", us, US_NOW)
    assert us.calls == 1


def test_strategy_book_demo_only_if_due_makes_no_call_and_no_write(tmp_path: Path) -> None:
    _overlay(tmp_path, [_hit("FOUR.L")])
    _chart(tmp_path, "FOUR.L")
    _observe(tmp_path, [_pending("FOUR.L")])

    class NoCalls(FakeTransport):
        def account_summary(self) -> dict:
            raise AssertionError("no API call when nothing is due")

    store = run_mirror(
        repo_root=tmp_path,
        now=datetime(2026, 11, 11, 10, 0, tzinfo=UTC),
        apply=True,
        place=True,
        transport=NoCalls(),
        env=ENV,
        min_interval_s=0,
        only_if_due=True,
    )
    assert store["placement"] == "skipped_nothing_due"
    assert store["plans"][0]["action"] == "waiting"
    assert not (tmp_path / "docs/data/strategy_book_demo_ledger.json").exists()
    assert not (tmp_path / "docs/data/strategy_book_demo_slippage.json").exists()
    fake = FakeTransport()
    run_mirror(
        repo_root=tmp_path,
        now=NOW,
        apply=True,
        place=True,
        transport=fake,
        env=ENV,
        min_interval_s=0,
        only_if_due=True,
    )
    assert fake.calls == 1


def test_strategy_book_demo_execution_summary_counts_misses_and_their_move() -> None:
    ref = "sbdemo:ftse350:MEGP.L:primary:2026-11-10:entry"
    orders = [
        _entry_order("cancelled", remainder_cancelled=True),
        {
            **_entry_order("placed"),
            "client_order_ref": ref,
            "episode_id": "ftse350:MEGP.L:primary:2026-11-10",
            "ticker": "MEGP.L",
        },
        {
            **_entry_order("placed"),
            "client_order_ref": "sbdemo:sp500:NVDA:primary:2026-11-13:entry",
            "market": "sp500",
            "fill_session": "2026-11-16",
        },
        {"leg": "entry_catchup", "status": "filled"},
    ]
    events = [{"type": "fill", "side": "BUY", "quantity": 96.7, "client_order_ref": ref}]
    episodes = {"ftse350:FOUR.L:primary:2026-11-10": _open_episode()}
    summary = execution_summary(orders, events, episodes, CATCH_NOW)
    assert summary["entries_due"] == 2
    assert summary["entries_filled"] == 1
    assert summary["entries_missed"] == 1
    assert summary["entry_fill_rate"] == pytest.approx(0.5)
    assert summary["missed_book_move_median_pct"] == pytest.approx(4136.0 / 4066.0 - 1)
    assert summary["entry_catchups_sent"] == 1
    text = next(
        row["summary"]
        for row in findings_from_ledger(
            {
                "demo_credentials_present": True,
                "execution": summary,
                "fills": [{"slippage": {"status": "measured", "slippage_pct": 0.005}}],
            }
        )
        if row["title"] == TITLE_SLIPPAGE
    )
    assert "On-time entries filled: 1 of 2 (50%)" in text
    assert "+1.72% from the signal close" in text


def test_strategy_book_demo_warns_when_a_catchup_keeps_waiting() -> None:
    plans = [
        {
            "leg": "entry_catchup",
            "action": "waiting",
            "sessions_late": 4,
            "waiting_since": "2026-11-16T17:45:00+00:00",
            "ticker": "CRM",
        },
        {
            "leg": "exit_catchup",
            "action": "waiting",
            "sessions_late": 4,
            "waiting_since": "2026-11-17T21:30:00+00:00",
            "ticker": "FIS",
        },
    ]
    ledger = {
        "demo_credentials_present": True,
        "generated_at": "2026-11-18T17:45:00+00:00",
        "plans": plans,
    }
    rows = findings_from_ledger(ledger)
    waiting = [row for row in rows if row["title"] == TITLE_CATCHUP_WAITING]
    assert len(waiting) == 1
    assert waiting[0]["severity"] == "warn" and waiting[0]["auto_fixable"] is False
    assert "CRM" in waiting[0]["summary"] and "FIS" not in waiting[0]["summary"]
    friday = {
        **ledger,
        "generated_at": "2026-11-23T17:45:00+00:00",
        "plans": [{**plans[0], "waiting_since": "2026-11-20T21:30:00+00:00"}],
    }
    assert not [
        row for row in findings_from_ledger(friday) if row["title"] == TITLE_CATCHUP_WAITING
    ]


def test_strategy_book_demo_near_close_workflow_wiring() -> None:
    import re

    workflow = NEAR_CLOSE.read_text(encoding="utf-8")
    assert "TRADING212_DEMO_API_KEY" in workflow
    assert "TRADING212_API_KEY" not in workflow
    assert "--only-if-due" in workflow and "--place" in workflow
    assert "docs/data/strategy_book_demo_ledger.json" in workflow
    assert "docs/data/strategy_book_demo_slippage.json" in workflow
    group = re.search(r"concurrency:\n\s+group: (\S+)", workflow)
    forward_group = re.search(r"concurrency:\n\s+group: (\S+)", FORWARD.read_text("utf-8"))
    assert group and forward_group and group.group(1) == forward_group.group(1)
    crons = re.findall(r'cron: "(\d+) ([\d,]+) \* \* 1-5"', workflow)
    slots = {(int(hour), int(minute)) for minute, hours in crons for hour in hours.split(",")}
    assert slots == set(NEAR_CLOSE_SLOTS_UTC)
    imports = IMPORT_CRONS.read_text(encoding="utf-8")
    assert ".github/workflows/strategy-book-demo-near-close.yml" in imports
    for minute in sorted({minute for _, minute in NEAR_CLOSE_SLOTS_UTC}):
        assert f"--job strategy-book-demo-near-close-{minute:02d}" in imports


def test_demo_slippage_strip_is_observe_only_and_matches_the_ledger() -> None:
    ledger = {
        "influences_live": True,
        "generated_at": "2026-11-26T04:13:03+00:00",
        "slippage": {
            "measured_count": 3,
            "median_pct": -0.01,
            "entry_on_time_count": 2,
            "entry_on_time_median_pct": 0.002,
            "on_time_count": 1,
            "on_time_median_pct": -0.004,
            "catchup_count": 0,
            "catchup_median_pct": None,
            "fx_fee_count": 1,
            "fx_fee_median_pct": 0.0015,
            "half_spread": 0.0005,
        },
    }
    strip = slippage_dashboard_strip(ledger)
    assert strip["influences_live"] is False
    assert strip["observe_only"] is True
    assert strip["feeds_strategy_book"] is False
    assert strip["replaces_half_spread"] is False
    assert strip["price_basis"] == "raw_fill_vs_book_adjusted_close"
    assert strip["measured_count"] == 3
    assert strip["median_pct"] == pytest.approx(-0.01)
    assert strip["entry_on_time_median_pct"] == pytest.approx(0.002)
    assert "half_spread" not in strip
    assert "assumed half-spread is not replaced" in strip["note"]
    assert "Does not feed the strategy book" in strip["note"]

    from_fills = slippage_dashboard_strip(
        {
            "generated_at": "2026-11-26T04:13:03+00:00",
            "fills": [
                {"leg": "entry", "slippage": {"status": "measured", "slippage_pct": 0.02}},
                {"leg": "entry", "slippage": {"status": "measured", "slippage_pct": -0.04}},
                {"leg": "exit", "slippage": {"status": "insufficient_data"}},
            ],
        }
    )
    assert from_fills["measured_count"] == 2
    assert from_fills["median_pct"] == pytest.approx(-0.01)
    assert from_fills["feeds_strategy_book"] is False
    assert from_fills["replaces_half_spread"] is False

    repo = Path(__file__).resolve().parents[1]
    committed_ledger = json.loads(
        (repo / "docs/data/strategy_book_demo_ledger.json").read_text(encoding="utf-8")
    )
    committed = json.loads(
        (repo / "docs/data/strategy_book_demo_slippage.json").read_text(encoding="utf-8")
    )
    assert committed == slippage_dashboard_strip(committed_ledger)
    assert committed["measured_count"] >= 1
    assert committed["median_pct"] == committed_ledger["slippage"]["median_pct"]

    book_sources = (
        "strategy_book_observe.py",
        "strategy_book_forward.py",
        "strategy_book_rules.py",
        "market_trading_costs.py",
    )
    for name in book_sources:
        text = (repo / "src/value_investor" / name).read_text(encoding="utf-8")
        assert "strategy_book_demo_slippage" not in text
        assert "slippage_dashboard_strip" not in text

    app = (repo / "docs/app.js").read_text(encoding="utf-8")
    strip_fn = app.split("function renderStrategyBookDemoSlippageStrip(", 1)[1].split(
        "\nfunction ", 1
    )[0]
    assert "Median practice-account slippage" in strip_fn
    assert "versus the book's adjusted close" in strip_fn
    assert "Does not feed the strategy book" in strip_fn
    assert "assumed half-spread is not replaced" in strip_fn
    assert "button" not in strip_fn
    assert "fair_cost" not in strip_fn
    assert "promote" not in strip_fn


def test_strategy_book_demo_sell_fill_with_negative_quantity_is_ledgered() -> None:
    events: list[dict] = []
    fills: list[dict] = []
    orders = {
        "sbdemo:nasdaq100:GOOG:primary:2026-11-19:exit": {
            "client_order_ref": "sbdemo:nasdaq100:GOOG:primary:2026-11-19:exit",
            "episode_id": "nasdaq100:GOOG:primary:2026-11-19",
            "leg": "exit",
            "t212_ticker": "GOOG_US_EQ",
            "side": "SELL",
            "broker_order_id": 58550106278,
        }
    }
    history = [
        {
            "order": {"id": 58550106278, "ticker": "GOOG_US_EQ", "status": "FILLED"},
            "fill": {
                "id": 58550106280,
                "price": 271.5,
                "quantity": -0.3689,
                "filledAt": "2026-11-26T20:40:00Z",
                "type": "TRADE",
            },
        },
        {
            "order": {"id": 9, "ticker": "AAPL_US_EQ", "status": "FILLED"},
            "fill": {"id": 10, "price": 200.0, "quantity": -1.5, "type": "TRADE"},
        },
    ]

    gaps = ingest_statement(events, fills, {"history_orders": history}, orders, {})

    assert gaps == []
    goog = next(row for row in fills if row["fill_id"] == 58550106280)
    assert goog["side"] == "SELL"
    assert goog["quantity"] == pytest.approx(0.3689)
    assert goog["leg"] == "exit"
    unmatched = next(row for row in fills if row["fill_id"] == 10)
    assert unmatched["side"] == "SELL"
    assert unmatched["quantity"] == pytest.approx(1.5)
