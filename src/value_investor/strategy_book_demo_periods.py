"""Demo-mirror periods: a practice-account reset starts a new ledger period.

A Trading 212 practice account cannot take a deposit. Adding funds is a reset,
which sets a new balance and removes every position and pending order. The
raw-price ledger written before the reset no longer describes the account, so
the owner records the reset time in ``docs/data/strategy_book_demo_periods.json``
and the mirror's next run archives the old period under
``docs/data/strategy_book_demo_periods/`` and starts an empty one.

Observe-only. Nothing here places an order or calls Trading 212.
See ``docs/ops/strategy-book-demo-mirror.md#practice-account-reset-and-new-period``.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

REGISTRY_NAME = "strategy_book_demo_periods.json"
ARCHIVE_DIR = "strategy_book_demo_periods"
REGISTRY_INSTRUMENT = "strategy-book-demo-periods-v0"
BEFORE_PERIOD_START = "before_period_start"
RESET_SUSPECTED = "account_reset_suspected"
END_REASONS = frozenset({"account_reset", "owner_restart"})
# With no earlier cash reading, a reset is assumed only when at least this many
# held names vanished together; one or two can be a delisting.
RESET_MIN_POSITIONS_WITHOUT_CASH = 3
CASH_TOLERANCE = 0.01
QTY_TOLERANCE = 1e-4
FUTURE_SLACK = timedelta(minutes=5)
# Demo entries from period 2 on are sized to this many pounds at the signal-day
# FX rate (owner, 2026-12-02). Period 1 staked 100 units of the market's own
# currency. Each period row records its stake so a later period can change it.
# The forward book's registered stake and episode % are not affected.
DEMO_STAKE_GBP = 100.0
LEGACY_STAKE_UNITS = 100.0
STAKE_GBP_EQUIVALENT = "gbp_equivalent"
STAKE_LOCAL_UNITS = "local_units"


def gbp_stake(stake_gbp: float = DEMO_STAKE_GBP) -> dict[str, Any]:
    return {"basis": STAKE_GBP_EQUIVALENT, "stake_gbp": float(stake_gbp)}


def legacy_stake() -> dict[str, Any]:
    return {"basis": STAKE_LOCAL_UNITS, "units": LEGACY_STAKE_UNITS}


def stake_policy(
    period: Mapping[str, Any] | None, registry: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """The stake a period sizes demo entries with.

    The ledger's period row wins, then the registry row for that period. Period 1
    (or a ledger with no period) is the legacy 100 local units. A later period
    with no recorded stake uses ``DEMO_STAKE_GBP``.
    """
    row = period if isinstance(period, Mapping) else {}
    recorded = row.get("stake")
    period_id = ledger_period_id({"period": row}) if row else 1
    if not isinstance(recorded, Mapping) and isinstance(registry, Mapping):
        for item in registry.get("periods") or []:
            if isinstance(item, Mapping) and str(item.get("period_id")) == str(period_id):
                recorded = item.get("stake")
    if isinstance(recorded, Mapping):
        basis = recorded.get("basis")
        if basis == STAKE_GBP_EQUIVALENT and _number(recorded.get("stake_gbp")):
            return gbp_stake(float(recorded["stake_gbp"]))
        if basis == STAKE_LOCAL_UNITS and _number(recorded.get("units")):
            return {"basis": STAKE_LOCAL_UNITS, "units": float(recorded["units"])}
    return legacy_stake() if period_id <= 1 else gbp_stake()


def registry_path(repo_root: Path) -> Path:
    return Path(repo_root) / "docs" / "data" / REGISTRY_NAME


def archive_relpath(period_id: int) -> str:
    return f"docs/data/{ARCHIVE_DIR}/period_{int(period_id)}.json"


def archive_path(repo_root: Path, period_id: int) -> Path:
    return Path(repo_root) / archive_relpath(period_id)


def parse_instant(value: Any) -> datetime | None:
    """ISO-8601 instant, or a bare date read as 00:00 UTC. None when unreadable."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    text = str(value or "").strip()
    if not text:
        return None
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        try:
            day = date.fromisoformat(text[:10])
        except ValueError:
            return None
        return datetime(day.year, day.month, day.day, tzinfo=UTC)
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat()


def empty_registry() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "instrument": REGISTRY_INSTRUMENT,
        "influences_live": False,
        "note": (
            "Demo-mirror periods. A Trading 212 practice-account reset starts a new "
            "period; the mirror archives the previous ledger on its next run. "
            "Written by ftse-strategy-book-demo --start-period. "
            "See docs/ops/strategy-book-demo-mirror.md."
        ),
        "periods": [],
    }


def load_registry(repo_root: Path) -> dict[str, Any]:
    """The committed registry, or an empty one. Raises ValueError when malformed."""
    path = registry_path(repo_root)
    if not path.is_file():
        return empty_registry()
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or not isinstance(payload.get("periods", []), list):
        raise ValueError(f"{REGISTRY_NAME} is not an object with a periods list")
    return payload


def write_registry(repo_root: Path, registry: Mapping[str, Any]) -> Path:
    path = registry_path(repo_root)
    write_json(path, dict(registry))
    return path


def write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def read_archive(repo_root: Path, period_id: int) -> dict[str, Any] | None:
    path = archive_path(repo_root, period_id)
    if not path.is_file():
        return None
    payload = json.loads(path.read_text(encoding="utf-8"))
    return payload if isinstance(payload, dict) else None


def current_period(registry: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Latest recorded period start (period 2 or later), or None for the first period."""
    if not isinstance(registry, Mapping):
        return None
    found = None
    for row in registry.get("periods") or []:
        if not isinstance(row, dict):
            continue
        try:
            period_id = int(row.get("period_id"))
        except (TypeError, ValueError):
            continue
        if period_id < 2 or parse_instant(row.get("started_at")) is None:
            continue
        if found is None or period_id > int(found["period_id"]):
            found = row
    return found


def ledger_period_id(ledger: Mapping[str, Any] | None) -> int:
    period = (ledger or {}).get("period")
    if isinstance(period, Mapping):
        try:
            return max(1, int(period.get("period_id") or 1))
        except (TypeError, ValueError):
            return 1
    return 1


def record_period_start(
    registry: Mapping[str, Any],
    *,
    reset_at: datetime,
    reason: str,
    now: datetime,
    note: str | None = None,
) -> tuple[dict[str, Any], bool]:
    """Append a period starting at ``reset_at``. Returns (registry, changed).

    Recording the same start again is a no-op. A start at or before the current
    period's start, or in the future, is refused.
    """
    start = parse_instant(reset_at)
    if start is None:
        raise ValueError("reset_at is not an ISO-8601 instant")
    if start > parse_instant(now) + FUTURE_SLACK:  # type: ignore[operator]
        raise ValueError("reset_at is in the future")
    out = {**empty_registry(), **dict(registry)}
    periods = [dict(row) for row in (out.get("periods") or []) if isinstance(row, dict)]
    if not periods:
        periods.append({"period_id": 1, "started_at": None})
    last = periods[-1]
    last_start = parse_instant(last.get("started_at"))
    if last_start is not None and last_start == start:
        out["periods"] = periods
        return out, False
    if last_start is not None and start <= last_start:
        raise ValueError(
            f"reset_at {_iso(start)} is not after the current period start {_iso(last_start)}"
        )
    last_id = int(last.get("period_id") or len(periods))
    last["ended_at"] = _iso(start)
    last["end_reason"] = reason
    last["archive"] = archive_relpath(last_id)
    row: dict[str, Any] = {
        "period_id": last_id + 1,
        "started_at": _iso(start),
        "start_reason": reason,
        "recorded_at": _iso(parse_instant(now)),  # type: ignore[arg-type]
        "stake": gbp_stake(),
    }
    if note:
        row["note"] = note
    periods.append(row)
    out["periods"] = periods
    return out, True


_EVENT_TIME_KEYS = ("filled_at", "date_time", "event_time", "paid_on", "noted_at")


def event_time(row: Mapping[str, Any]) -> datetime | None:
    for key in _EVENT_TIME_KEYS:
        moment = parse_instant(row.get(key))
        if moment is not None:
            return moment
    return None


def _key(row: Mapping[str, Any], field: str) -> str:
    return str(row.get(field) or "")


def split_ledger(
    prior: Mapping[str, Any],
    *,
    start: datetime,
    in_period: Callable[[str], bool],
    existing_archive: Mapping[str, Any] | None,
) -> dict[str, dict[str, list[dict[str, Any]]]]:
    """Partition the prior ledger at ``start``.

    ``carried`` rows happened on the new account: events at or after ``start``,
    and orders submitted at or after it for episodes the new period mirrors.
    ``archive`` rows are the old period (only built when no archive exists yet).
    ``after_end`` rows were written after the reset for the old period (an exit
    sent to an account that no longer held the name, a delisting noted because
    the positions vanished). They are kept for audit and count in neither period.
    """
    archived: dict[str, set[str]] = {"ledger": set(), "fills": set(), "orders": set()}
    if existing_archive is not None:
        for name, field in (("ledger", "event_id"), ("fills", "event_id")):
            archived[name] = {
                _key(row, field)
                for row in existing_archive.get(name) or []
                if isinstance(row, dict)
            }
        archived["orders"] = {
            _key(row, "client_order_ref")
            for row in existing_archive.get("orders") or []
            if isinstance(row, dict)
        }
    out: dict[str, dict[str, list[dict[str, Any]]]] = {
        "archive": {"ledger": [], "fills": [], "orders": [], "plans": []},
        "carried": {"ledger": [], "fills": [], "orders": []},
        "after_end": {"ledger": [], "fills": [], "orders": []},
    }
    for name in ("ledger", "fills"):
        for row in prior.get(name) or []:
            if not isinstance(row, dict):
                continue
            moment = event_time(row)
            episode = _key(row, "episode_id")
            post = moment is not None and moment >= start
            if post and (not episode or in_period(episode)):
                out["carried"][name].append(dict(row))
            elif existing_archive is None and not post:
                out["archive"][name].append(dict(row))
            elif (
                existing_archive is not None
                and not post
                and _key(row, "event_id") in archived[name]
            ):
                continue
            else:
                out["after_end"][name].append(dict(row))
    for row in prior.get("orders") or []:
        if not isinstance(row, dict):
            continue
        moment = parse_instant(row.get("submitted_at"))
        post = moment is not None and moment >= start
        if post and in_period(_key(row, "episode_id")):
            out["carried"]["orders"].append(dict(row))
        elif existing_archive is None and not post:
            out["archive"]["orders"].append(dict(row))
        elif (
            existing_archive is not None
            and not post
            and _key(row, "client_order_ref") in archived["orders"]
        ):
            continue
        else:
            out["after_end"]["orders"].append(dict(row))
    if existing_archive is None:
        out["archive"]["plans"] = [
            dict(row) for row in prior.get("plans") or [] if isinstance(row, dict)
        ]
    return out


def merge_after_end(
    archive: dict[str, Any], rows: Mapping[str, list[dict[str, Any]]], *, noted_at: str
) -> bool:
    """Add post-reset rows for the old period to ``archive['after_end']``. Returns changed."""
    block = archive.get("after_end") if isinstance(archive.get("after_end"), dict) else {}
    changed = False
    for name, field in (
        ("ledger", "event_id"),
        ("fills", "event_id"),
        ("orders", "client_order_ref"),
    ):
        existing = [row for row in block.get(name) or [] if isinstance(row, dict)]
        seen = {(_key(row, field), str(row.get("submitted_at") or "")) for row in existing}
        for row in rows.get(name) or []:
            token = (_key(row, field), str(row.get("submitted_at") or ""))
            if token in seen:
                continue
            existing.append(dict(row))
            seen.add(token)
            changed = True
        block[name] = existing
    if changed:
        block["note"] = (
            "Rows written after the period ended for positions the reset removed. "
            "Audit only; not counted in this period or the next."
        )
        block["updated_at"] = noted_at
    archive["after_end"] = block
    return changed


def _history_time(raw: Mapping[str, Any]) -> datetime | None:
    fill = raw.get("fill") if isinstance(raw.get("fill"), Mapping) else {}
    order = raw.get("order") if isinstance(raw.get("order"), Mapping) else {}
    for value in (raw.get("filled_at"), fill.get("filledAt"), order.get("createdAt")):
        moment = parse_instant(value)
        if moment is not None:
            return moment
    return None


def _dividend_time(raw: Mapping[str, Any]) -> datetime | None:
    return parse_instant(raw.get("paid_on") or raw.get("paidOn"))


def _transaction_time(raw: Mapping[str, Any]) -> datetime | None:
    return parse_instant(raw.get("date_time") or raw.get("dateTime"))


def in_period_rows(
    rows: Any, start: datetime, clock: Callable[[Mapping[str, Any]], datetime | None]
) -> tuple[list[Any], int]:
    """Rows at or after ``start``. A row with no readable time is kept (it may be a gap)."""
    kept: list[Any] = []
    dropped = 0
    for row in rows or []:
        if isinstance(row, Mapping):
            moment = clock(row)
            if moment is not None and moment < start:
                dropped += 1
                continue
        kept.append(row)
    return kept, dropped


def history_in_period(rows: Any, start: datetime) -> list[Any]:
    return in_period_rows(rows, start, _history_time)[0]


def scope_statement(statement: dict[str, Any], start: datetime) -> dict[str, Any]:
    """Drop history, dividend and transaction rows dated before the period start.

    Positions and pending orders are the account now and stay as read.
    """
    dropped: dict[str, int] = {}
    for key, clock in (
        ("history_orders", _history_time),
        ("dividends", _dividend_time),
        ("transactions", _transaction_time),
    ):
        if isinstance(statement.get(key), list):
            statement[key], dropped[key] = in_period_rows(statement[key], start, clock)
    statement["period_scope"] = {"started_at": _iso(start), "dropped_before_start": dropped}
    return statement


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def account_cash(summary: Mapping[str, Any], currency: str, now: datetime) -> dict[str, Any]:
    """Cash block of ``GET /api/v0/equity/account/summary``, read before any order."""
    cash = summary.get("cash")
    block = cash if isinstance(cash, Mapping) else {}
    available = _number(block.get("availableToTrade"))
    if available is None:
        available = _number(cash) if not isinstance(cash, Mapping) else _number(block.get("free"))
    if available is None:
        available = _number(summary.get("free"))
    return {
        "currency": currency or None,
        "available_to_trade": available,
        "reserved_for_orders": _number(block.get("reservedForOrders")),
        "in_pies": _number(block.get("inPies")),
        "total_value": _number(summary.get("totalValue") or summary.get("total")),
        "read_at": _iso(parse_instant(now)),  # type: ignore[arg-type]
    }


def cash_total(snapshot: Mapping[str, Any] | None) -> float | None:
    if not isinstance(snapshot, Mapping):
        return None
    parts = [
        _number(snapshot.get(key))
        for key in ("available_to_trade", "reserved_for_orders", "in_pies")
    ]
    known = [part for part in parts if part is not None]
    return sum(known) if known else None


def opening_cash(
    snapshot: Mapping[str, Any], events: list[dict[str, Any]], now: datetime
) -> dict[str, Any]:
    """Opening balance of a period, read from the first account summary after its start.

    ``exact`` is false when the period already had fills before that read. Then
    ``estimated_cash`` adds back what those fills spent and takes off what they
    raised (fill cash is read by side, since the broker's sign is not relied on);
    it is None when a fill's cash is missing or in another currency.
    """
    rows = [row for row in events if isinstance(row, dict) and row.get("type") == "fill"]
    cash = cash_total(snapshot)
    estimate = cash
    for row in rows:
        amount = _number(row.get("cash"))
        if (
            estimate is None
            or amount is None
            or row.get("cash_currency") != snapshot.get("currency")
        ):
            estimate = None
            break
        side = str(row.get("side") or "").upper()
        estimate += abs(amount) if side == "BUY" else -abs(amount)
    return {
        "currency": snapshot.get("currency"),
        "cash": cash,
        "total_value": snapshot.get("total_value"),
        "source": "account_summary",
        "observed_at": _iso(parse_instant(now)),  # type: ignore[arg-type]
        "fills_before_observation": len(rows),
        "exact": not rows,
        "estimated_cash": round(estimate, 2) if rows and estimate is not None else None,
    }


def reset_signature(
    expected: Mapping[str, float],
    positions: list[Mapping[str, Any]],
    prior_cash: Mapping[str, Any] | None,
    cash_now: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """A practice-account reset: every name the ledger holds is gone and cash moved.

    With no earlier cash reading, at least ``RESET_MIN_POSITIONS_WITHOUT_CASH``
    held names must all be missing. None when the account does not look reset.
    """
    held = sorted(ticker for ticker, qty in expected.items() if qty > QTY_TOLERANCE)
    if not held:
        return None
    present = {
        str(row.get("ticker") or "")
        for row in positions
        if isinstance(row, Mapping) and abs(_number(row.get("quantity")) or 0.0) > QTY_TOLERANCE
    }
    if present.intersection(held):
        return None
    before = cash_total(prior_cash)
    after = cash_total(cash_now)
    if before is not None and after is not None:
        if abs(before - after) <= CASH_TOLERANCE:
            return None
        basis = "cash_changed"
    elif len(held) >= RESET_MIN_POSITIONS_WITHOUT_CASH:
        basis = "no_prior_cash_reading"
    else:
        return None
    return {
        "expected_positions": len(held),
        "account_positions": len(present),
        "missing_tickers": held[:12],
        "cash_before": before,
        "cash_now": after,
        "cash_currency": (cash_now or {}).get("currency"),
        "basis": basis,
    }
