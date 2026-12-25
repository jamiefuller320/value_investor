"""Daily close refresh for the strategy book (registration section 11).

Rebuilds a chart whose last close is behind that market's latest completed
session and leaves a current chart alone. Uses ``ensure_price_charts`` and
``fetch_price_history`` (adjusted closes, ``auto_adjust=True``). Does not
score episodes.

Ops limits below are not registration thresholds. They keep one run inside
the weekday job's time and Yahoo's batch behaviour. The trigger is a named
weekday cron after the cash closes, not ops-monitor: see
``docs/ops/strategy-book-observe.md``.
"""

from __future__ import annotations

import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from value_investor.price_charts import (
    chart_filename,
    chart_has_partial_bar,
    chart_last_close_date,
    ensure_price_charts,
)
from value_investor.sector_gate_chart_members import (
    SECTOR_GATE_CHART_REFILL_STATE,
    chart_usable_for_sector_gate,
    load_sector_gate_members_by_market,
    order_sector_pool_chart_refill,
    sector_pool_reports,
)
from value_investor.sector_headwind_gate import (
    market_price_chart_coverage_ranks,
    summarize_price_chart_coverage_gaps,
)
from value_investor.storage import read_json, write_json
from value_investor.strategy_book_rules import (
    CLOSES_STATE_NAME,
    COLUMN_PRIMARY,
    MARKET_CLOSE_LOCAL,
    MATURITY_SESSIONS,
    STALE_CLOSE_MAX_SHARE,
    UnknownMarketClose,
    session_close,
)
from value_investor.strategy_book_signals import (
    BUY_SIGNALS,
    RepoPaths,
    history_dir_for,
    newest_screen_run,
    repo_paths,
    screen_rows,
    universe_markets,
)

# One run may download this many names. The rest wait for the next weekday slot.
# Sized from weekday GHA ``forward`` job timings (Dec 2025): ~0.36 s/name at the
# cap with ``PAUSE_SECONDS`` between markets; ~3 min for 500 fetches; no observed
# yfinance 429s on those runs. Two cron slots (17:45 and 21:30 UTC) already exist;
# 1000 names per slot is ~6.5 min, within ~2x headroom before the ranking shadow.
NAMES_PER_RUN = 1000
# Sector-pool rotation must not let one large market spend the whole post-buy cap.
SECTOR_POOL_MAX_PER_MARKET_PER_RUN = 48
# When the sector gate store reports price-chart coverage gaps, hold back buy-tier
# budget so sector-pool refill still runs (buy-tier stale names can exceed NAMES_PER_RUN).
SECTOR_POOL_GAP_RESERVE_BUDGET = 64
SECTOR_HEADWIND_GATE_STORE = "sector_headwind_gate.json"
# Pause between market batches. Tests pass 0.
PAUSE_SECONDS = 1.0
SAMPLE_TICKERS = 8


def previous_weekday(day: date) -> date:
    """The weekday before ``day``. Monday returns Friday."""
    step = day - timedelta(days=1)
    while step.weekday() >= 5:
        step -= timedelta(days=1)
    return step


def latest_completed_session(market: str, now: datetime) -> date | None:
    """Latest weekday whose cash close is at or before ``now``.

    Unknown markets return None. Weekends are not sessions.
    """
    moment = now if now.tzinfo is not None else now.replace(tzinfo=UTC)
    try:
        zone_name, _hhmm = MARKET_CLOSE_LOCAL[market]
    except KeyError:
        return None
    local_day = moment.astimezone(ZoneInfo(zone_name)).date()
    for offset in range(12):
        day = local_day - timedelta(days=offset)
        if day.weekday() >= 5:
            continue
        try:
            closed = session_close(market, day)
        except UnknownMarketClose:
            return None
        if closed <= moment:
            return day
    return None


def _aware(now: datetime) -> datetime:
    return now if now.tzinfo is not None else now.replace(tzinfo=UTC)


def _chart_payload(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        payload = read_json(path)
    except (OSError, ValueError, TypeError):
        return None
    return payload if isinstance(payload, dict) else None


def _last_close(path: Path) -> date | None:
    payload = _chart_payload(path)
    return chart_last_close_date(payload) if payload is not None else None


def _completed_close(market: str, completed: date) -> datetime | None:
    try:
        return session_close(market, completed)
    except UnknownMarketClose:
        return None


def _buy_rows(history: Path, session: date) -> dict[str, dict[str, Any]]:
    _path, payload, _day = newest_screen_run(history, session)
    rows: dict[str, dict[str, Any]] = {}
    for ticker, row in screen_rows(payload).items():
        if str(row.get("signal") or "").strip() in BUY_SIGNALS:
            rows[ticker] = row
    return rows


def _sector_pool_budget_reserve(
    gate_payload: dict[str, Any] | None,
    pending: list[dict[str, Any]],
) -> int:
    """Names to reserve for sector-pool when the gate store has chart-coverage gaps."""
    if not gate_payload or not pending:
        return 0
    gaps = summarize_price_chart_coverage_gaps(gate_payload)
    if not int(gaps.get("sector_rows") or 0):
        return 0
    due = sum(len(item.get("sector_due") or []) for item in pending)
    if due <= 0:
        return 0
    return min(SECTOR_POOL_GAP_RESERVE_BUDGET, due)


def _sector_pool_order_key(paths: RepoPaths) -> dict[str, float]:
    """Per-market lowest sector price coverage; lower values sort earlier."""
    gate_path = paths.data / SECTOR_HEADWIND_GATE_STORE
    if not gate_path.is_file():
        return {}
    try:
        payload = read_json(gate_path)
    except (OSError, ValueError, TypeError):
        return {}
    if not isinstance(payload, dict):
        return {}
    return market_price_chart_coverage_ranks(payload)


def _allocate_sector_pool_takes(
    sector_order: list[dict[str, Any]],
    *,
    remaining: int,
) -> dict[str, list[str]]:
    """Capped fair share first, then spend leftover budget in the same order."""
    takes: dict[str, list[str]] = {item["market"]: [] for item in sector_order}
    budget = max(int(remaining), 0)
    for item in sector_order:
        if budget <= 0:
            break
        market = item["market"]
        rotated: list[str] = list(item["rotated"])
        cap = min(len(rotated), SECTOR_POOL_MAX_PER_MARKET_PER_RUN)
        take = rotated[: min(cap, budget)]
        takes[market] = take
        budget -= len(take)
    for item in sector_order:
        if budget <= 0:
            break
        market = item["market"]
        rotated = list(item["rotated"])
        rest = rotated[len(takes[market]) :]
        if not rest:
            continue
        extra = rest[:budget]
        takes[market] = [*takes[market], *extra]
        budget -= len(extra)
    return takes


def _library_inventory_buy_rows(paths: RepoPaths, market: str) -> dict[str, dict[str, Any]]:
    """Buy-tier rows from the library decision-input inventory (P1 scope).

    ``latest_signals.csv`` can list more buy-tier names than the newest archived
    ``run_*`` history file exposes to ``newest_screen_run``. The inventory and
    complete-names scoreboard follow the CSV; close refresh must refresh their
    charts too or buy-tier charts go stale while the job thinks it is current.
    """
    inventory_path = paths.data / "library_decision_input_inventory.json"
    if not inventory_path.is_file():
        return {}
    try:
        payload = read_json(inventory_path)
    except (OSError, ValueError, TypeError):
        return {}
    if not isinstance(payload, dict):
        return {}
    rows: dict[str, dict[str, Any]] = {}
    for row in payload.get("rows") or []:
        if not isinstance(row, dict):
            continue
        if str(row.get("market_id") or "").strip() != market:
            continue
        if str(row.get("signal") or "").strip() not in BUY_SIGNALS:
            continue
        ticker = str(row.get("ticker") or "").strip().upper()
        if not ticker:
            continue
        rows[ticker] = {
            "ticker": ticker,
            "name": str(row.get("name") or ticker),
            "signal": str(row.get("signal") or ""),
        }
    return rows


def _extra_tickers(observe_path: Path) -> dict[str, set[str]]:
    """Open-episode names, early-close primary names, and basket members, by market."""
    extra: dict[str, set[str]] = {}
    if not observe_path.is_file():
        return extra
    try:
        payload = read_json(observe_path)
    except (OSError, ValueError, TypeError):
        return extra
    if not isinstance(payload, dict):
        return extra
    for episode in payload.get("episodes") or []:
        if not isinstance(episode, dict):
            continue
        market = str(episode.get("market") or "")
        if not market:
            continue
        bucket = extra.setdefault(market, set())
        if episode.get("status") == "open" and episode.get("ticker"):
            bucket.add(str(episode["ticker"]).upper())
        # Closed primary names stay on the refresh list until the chart has
        # 63 sessions after the fill, so the post-exit counterfactual can
        # advance. This does not reopen the position.
        if (
            str(episode.get("column") or "") == COLUMN_PRIMARY
            and episode.get("status") != "open"
            and episode.get("ticker")
        ):
            held = episode.get("held_sessions")
            mature_close = (
                isinstance(held, int) and not isinstance(held, bool) and held >= MATURITY_SESSIONS
            )
            if not mature_close:
                bucket.add(str(episode["ticker"]).upper())
        basket = episode.get("basket") if isinstance(episode.get("basket"), dict) else {}
        for member in basket.get("members") or []:
            if isinstance(member, dict) and member.get("ticker"):
                bucket.add(str(member["ticker"]).upper())
    return extra


def _chart_due_for_session(
    path: Path,
    *,
    completed: date,
    closed_at: datetime | None,
) -> tuple[bool, bool]:
    """Buy-tier due rule: missing/stale close or an intraday partial bar only."""
    payload = _chart_payload(path)
    last = chart_last_close_date(payload) if payload is not None else None
    if last is None or last < completed:
        return True, False
    if closed_at is not None and chart_has_partial_bar(payload, completed, closed_at):
        return True, True
    return False, False


def _chart_due_for_sector_pool(
    path: Path,
    *,
    completed: date,
    closed_at: datetime | None,
    gate_as_of: date,
) -> bool:
    """Sector-pool due rule: session rule plus missing 126d/SMA history for the gate."""
    due, _partial = _chart_due_for_session(path, completed=completed, closed_at=closed_at)
    if due:
        return True
    payload = _chart_payload(path)
    return not chart_usable_for_sector_gate(payload, gate_as_of)


def _sector_fetch_sessions(
    path: Path,
    *,
    completed: date,
    closed_at: datetime | None,
    gate_as_of: date,
) -> tuple[date, date]:
    """``(closes_through, last_session)`` for sector-pool ``ensure_price_charts`` calls.

    Session-current charts that are still too short for the sector headwind gate
    are due in ``plan_close_refresh`` but were skipped on apply because
    ``ensure_price_charts(..., refresh_stale=False)`` only refetches behind
    session closes. Nudge ``closes_through`` one day ahead so the sector batch
    still fetches while ``last_session`` clips at the completed session.
    """
    payload = _chart_payload(path)
    due_session, _partial = _chart_due_for_session(path, completed=completed, closed_at=closed_at)
    if (
        not due_session
        and payload is not None
        and not chart_usable_for_sector_gate(payload, gate_as_of)
    ):
        return completed + timedelta(days=1), completed
    return completed, completed


def _ensure_sector_pool_charts(
    *,
    reports: list[dict[str, Any]],
    chart_dir: Path,
    tickers: list[str],
    as_of: datetime,
    market: str,
    completed: date,
    closed_at: datetime | None,
) -> None:
    """Fetch sector-pool charts with gate-depth session bounds and schema refresh."""
    groups: dict[tuple[date, date], list[str]] = {}
    for ticker in tickers:
        path = chart_dir / chart_filename(ticker)
        closes_through, last_session = _sector_fetch_sessions(
            path,
            completed=completed,
            closed_at=closed_at,
            gate_as_of=completed,
        )
        groups.setdefault((closes_through, last_session), []).append(ticker)
    for (closes_through, last_session), group in groups.items():
        ensure_price_charts(
            reports=reports,
            chart_dir=chart_dir,
            tickers=group,
            as_of=as_of,
            fetch=True,
            market=market,
            refresh_stale=True,
            closes_through=closes_through,
            last_session=last_session,
            closed_at=closed_at,
        )


def _sector_gate_refill_cursor(paths: RepoPaths, market: str) -> int:
    state_path = paths.data / SECTOR_GATE_CHART_REFILL_STATE
    if not state_path.is_file():
        return 0
    try:
        state = read_json(state_path)
    except (OSError, ValueError, TypeError):
        return 0
    if not isinstance(state, dict):
        return 0
    markets = state.get("markets") if isinstance(state.get("markets"), dict) else {}
    row = markets.get(market) if isinstance(markets.get(market), dict) else {}
    return int(row.get("cursor") or 0)


def _advance_sector_gate_refill_cursor(
    paths: RepoPaths,
    market: str,
    *,
    cursor: int,
    pool_size: int,
) -> None:
    if pool_size <= 0:
        return
    state_path = paths.data / SECTOR_GATE_CHART_REFILL_STATE
    state: dict[str, Any] = {}
    if state_path.is_file():
        try:
            loaded = read_json(state_path)
            if isinstance(loaded, dict):
                state = loaded
        except (OSError, ValueError, TypeError):
            state = {}
    markets = state.setdefault("markets", {})
    if not isinstance(markets, dict):
        markets = {}
        state["markets"] = markets
    markets[market] = {"cursor": cursor % pool_size, "pool_size": pool_size}


def _report(ticker: str, row: dict[str, Any] | None) -> dict[str, Any]:
    source = row or {}
    return {
        "ticker": ticker,
        "name": str(source.get("name") or ticker),
        "signal": str(source.get("signal") or ""),
    }


def plan_close_refresh(
    *,
    repo_root: Path | None = None,
    now: datetime | None = None,
    budget: int = NAMES_PER_RUN,
) -> dict[str, Any]:
    """Which charts would refresh. Does not download or write.

    Buy-tier and open-episode names are due when their last close is missing or
    earlier than that market's latest completed session, when their last bar is
    that session but the chart was built before the session's close, or when the
    file is too short for the sector gate's 126d trend and SMA inputs.

    Sector-pool members (every screened name the headwind gate scores) use the
    same due rules. The per-run budget serves every market's buy-tier and
    open-episode due names first, then sector-pool due names rotated through
    ``sector_gate_chart_refill.json``. Sector refill in an earlier market must
    not consume the cap before a later market's buy tier is taken.
    """
    moment = _aware(now or datetime.now(UTC))
    paths = repo_paths(repo_root)
    markets = universe_markets(paths.market_status)
    extras = _extra_tickers(paths.observe)
    sector_members_by_market, _sector_skipped = load_sector_gate_members_by_market(
        latest_path=paths.data / "latest.json",
        market_status_path=paths.market_status,
        library_root=paths.library,
    )
    gate_payload: dict[str, Any] | None = None
    gate_path = paths.data / SECTOR_HEADWIND_GATE_STORE
    if gate_path.is_file():
        try:
            loaded_gate = read_json(gate_path)
        except (OSError, ValueError, TypeError):
            loaded_gate = None
        gate_payload = loaded_gate if isinstance(loaded_gate, dict) else None
    remaining = max(int(budget), 0)
    planned: dict[str, Any] = {}
    errors: list[str] = []
    pending: list[dict[str, Any]] = []
    for market in markets:
        completed = latest_completed_session(market, moment)
        if completed is None:
            errors.append(f"{market}: unknown close")
            continue
        prior = previous_weekday(completed)
        rows = _buy_rows(history_dir_for(paths, market), completed)
        for ticker, row in _library_inventory_buy_rows(paths, market).items():
            rows.setdefault(ticker, row)
        wanted = list(rows)
        for ticker in sorted(extras.get(market) or ()):
            if ticker not in rows:
                wanted.append(ticker)
        closed_at = _completed_close(market, completed)
        buy_due: list[str] = []
        current: list[str] = []
        behind_session: list[str] = []
        partial: list[str] = []
        for ticker in wanted:
            chart_path = paths.charts / chart_filename(ticker)
            due_ticker, partial_bar = _chart_due_for_session(
                chart_path,
                completed=completed,
                closed_at=closed_at,
            )
            payload = _chart_payload(chart_path)
            last = chart_last_close_date(payload) if payload is not None else None
            if due_ticker:
                buy_due.append(ticker)
                if partial_bar:
                    partial.append(ticker)
            else:
                current.append(ticker)
            if ticker in rows and (last is None or last < prior):
                behind_session.append(ticker)

        pool_rows = sector_members_by_market.get(market) or []
        buy_set = set(wanted)
        sector_only = sorted(
            {
                str(row.get("ticker") or "").strip()
                for row in pool_rows
                if isinstance(row, dict) and str(row.get("ticker") or "").strip()
            }
            - buy_set
        )
        sector_due: list[str] = []
        for ticker in sector_only:
            if _chart_due_for_sector_pool(
                paths.charts / chart_filename(ticker),
                completed=completed,
                closed_at=closed_at,
                gate_as_of=completed,
            ):
                sector_due.append(ticker)

        sector_due = order_sector_pool_chart_refill(
            market,
            sector_due=sector_due,
            gate_payload=gate_payload,
        )
        cursor = _sector_gate_refill_cursor(paths, market) if sector_due else 0
        rotated = sector_due[cursor:] + sector_due[:cursor] if sector_due else []
        episode_set = extras.get(market) or set()
        episode_due = [ticker for ticker in buy_due if ticker in episode_set]
        buy_tier_due = [ticker for ticker in buy_due if ticker not in episode_set]
        pending.append(
            {
                "market": market,
                "completed": completed,
                "prior": prior,
                "rows": rows,
                "wanted": wanted,
                "closed_at": closed_at,
                "buy_due": buy_due,
                "episode_due": episode_due,
                "buy_tier_due": buy_tier_due,
                "current": current,
                "behind_session": behind_session,
                "partial": partial,
                "sector_only": sector_only,
                "sector_due": sector_due,
                "cursor": cursor,
                "rotated": rotated,
                "pool_rows": pool_rows,
            }
        )

    # Open-episode and immature held primary names, then sector-pool reserve when
    # the gate store has chart gaps, then buy-tier backlog, then sector takes.
    # A per-market pass let the first markets' sector pools spend the whole cap
    # (16 Dec 2026: sp500 and nasdaq100 buy-tier budget_take 0).
    takes: dict[str, dict[str, list[str]]] = {
        item["market"]: {"episode": [], "buy": [], "sector": []} for item in pending
    }
    for item in pending:
        take_episode = item["episode_due"][:remaining]
        remaining -= len(take_episode)
        takes[item["market"]]["episode"] = take_episode
    sector_reserve = min(_sector_pool_budget_reserve(gate_payload, pending), remaining)
    buy_budget = max(0, remaining - sector_reserve)
    remaining_buy = buy_budget
    for item in pending:
        take_buy = item["buy_tier_due"][:remaining_buy]
        remaining_buy -= len(take_buy)
        takes[item["market"]]["buy"] = take_buy
    remaining = max(
        0,
        int(budget) - sum(len(bucket["episode"]) + len(bucket["buy"]) for bucket in takes.values()),
    )
    coverage_rank = _sector_pool_order_key(paths)
    sector_order = sorted(
        pending,
        key=lambda item: (
            coverage_rank.get(item["market"], 1.0),
            item["market"],
        ),
    )
    sector_takes = _allocate_sector_pool_takes(sector_order, remaining=remaining)
    for market, take_sector in sector_takes.items():
        takes[market]["sector"] = take_sector

    for item in pending:
        market = item["market"]
        take_episode = takes[market]["episode"]
        take_buy = takes[market]["buy"]
        take_sector = takes[market]["sector"]
        take = [*take_episode, *take_buy, *take_sector]
        report_lookup = sector_pool_reports(item["pool_rows"], buy_reports=item["rows"])
        buy_count = len(item["rows"])
        behind_session = item["behind_session"]
        share = (len(behind_session) / buy_count) if buy_count else 0.0
        sector_only = item["sector_only"]
        sector_due = item["sector_due"]
        closed_at = item["closed_at"]
        planned[market] = {
            "closes_through": item["completed"].isoformat(),
            "prior_session": item["prior"].isoformat(),
            "buy_tier": buy_count,
            "episode_due": len(item["episode_due"]),
            "episode_take": len(take_episode),
            "buy_tier_backlog_due": len(item["buy_tier_due"]),
            "buy_tier_backlog_take": len(take_buy),
            "sector_pool": len(sector_only),
            "sector_pool_due": len(sector_due),
            "sector_pool_take": len(take_sector),
            "sector_pool_cursor": item["cursor"],
            "covered": len(item["wanted"]) + len(sector_only),
            "would_refresh": len(item["buy_due"]) + len(sector_due),
            "partial_bar": len(item["partial"]),
            "closed_at": closed_at.isoformat() if closed_at is not None else None,
            "left_alone": len(item["current"]) + len(sector_only) - len(sector_due),
            "budget_take": len(take),
            "refresh_tickers": take,
            "more_than_one_session_behind": len(behind_session),
            "stale_share": round(share, 4),
            "stale": share > STALE_CLOSE_MAX_SHARE,
            "sample_tickers": behind_session[:SAMPLE_TICKERS],
            "reports": {ticker: _report(ticker, report_lookup.get(ticker)) for ticker in take},
        }
    return {
        "generated_at": moment.isoformat(),
        "dry_run": True,
        "budget": int(budget),
        "markets": planned,
        "errors": errors,
        "session_due": {
            "episode_due": sum(int(row.get("episode_due") or 0) for row in planned.values()),
            "episode_take": sum(int(row.get("episode_take") or 0) for row in planned.values()),
            "buy_tier_backlog_due": sum(
                int(row.get("buy_tier_backlog_due") or 0) for row in planned.values()
            ),
            "buy_tier_backlog_take": sum(
                int(row.get("buy_tier_backlog_take") or 0) for row in planned.values()
            ),
            "sector_pool_due": sum(
                int(row.get("sector_pool_due") or 0) for row in planned.values()
            ),
            "sector_pool_take": sum(
                int(row.get("sector_pool_take") or 0) for row in planned.values()
            ),
        },
        "would_refresh": sum(int(row["would_refresh"]) for row in planned.values()),
        "left_alone": sum(int(row["left_alone"]) for row in planned.values()),
        "budget_take": sum(int(row["budget_take"]) for row in planned.values()),
    }


def run_close_refresh(
    *,
    repo_root: Path | None = None,
    now: datetime | None = None,
    apply: bool = False,
    persist: bool | None = None,
    budget: int = NAMES_PER_RUN,
    pause_seconds: float = PAUSE_SECONDS,
) -> dict[str, Any]:
    """Refresh due charts when ``apply`` is true. A dry run only lists them.

    ``persist`` defaults to ``apply``. The state file records ``closes_through``
    per market. Charts that are already current are not rewritten.
    """
    moment = _aware(now or datetime.now(UTC))
    plan = plan_close_refresh(repo_root=repo_root, now=moment, budget=budget)
    # Each market's due list is keyed on its latest completed session, so a
    # Friday slot that GitHub starts on Saturday still fetches Friday's closes.
    # A weekend run with nothing due fetches and writes nothing.
    if apply and moment.weekday() >= 5 and int(plan.get("budget_take") or 0) == 0:
        plan["dry_run"] = True
        plan["skipped"] = "weekend"
        plan["fetched"] = 0
        return _public_plan(plan)
    paths = repo_paths(repo_root)
    fetched = 0
    if apply:
        for market, row in plan["markets"].items():
            take = list(row.get("refresh_tickers") or [])
            if not take:
                continue
            reports = list((row.get("reports") or {}).values())
            completed = date.fromisoformat(str(row["closes_through"]))
            closed_at = (
                datetime.fromisoformat(str(row["closed_at"])) if row.get("closed_at") else None
            )
            sector_take_count = int(row.get("sector_pool_take") or 0)
            buy_tickers = take[:-sector_take_count] if sector_take_count else take
            sector_tickers = take[-sector_take_count:] if sector_take_count else []
            try:
                if buy_tickers:
                    ensure_price_charts(
                        reports=reports,
                        chart_dir=paths.charts,
                        tickers=buy_tickers,
                        as_of=moment,
                        fetch=True,
                        market=market,
                        refresh_stale=False,
                        closes_through=completed,
                        last_session=completed,
                        closed_at=closed_at,
                    )
                if sector_tickers:
                    _ensure_sector_pool_charts(
                        reports=reports,
                        chart_dir=paths.charts,
                        tickers=sector_tickers,
                        as_of=moment,
                        market=market,
                        completed=completed,
                        closed_at=closed_at,
                    )
            except (OSError, ValueError, TypeError) as exc:
                plan["errors"].append(f"{market}: {exc}")
                continue
            fetched += len(take)
            sector_take = int(row.get("sector_pool_take") or 0)
            sector_due = int(row.get("sector_pool_due") or 0)
            if sector_take > 0 and sector_due > 0:
                cursor = int(row.get("sector_pool_cursor") or 0)
                _advance_sector_gate_refill_cursor(
                    paths,
                    market,
                    cursor=(cursor + sector_take) % sector_due,
                    pool_size=sector_due,
                )
            if pause_seconds > 0:
                time.sleep(pause_seconds)
        plan["dry_run"] = False
    plan["fetched"] = fetched
    from value_investor.catalogue_profiles import p1_charts_still_waiting, refresh_catalogue_charts

    inventory_rows: list[dict[str, Any]] = []
    inventory_path = paths.data / "catalogue_decision_input_inventory.json"
    if inventory_path.is_file():
        try:
            loaded = read_json(inventory_path)
        except (OSError, ValueError, TypeError):
            loaded = {}
        if isinstance(loaded, dict):
            inventory_rows = [row for row in (loaded.get("rows") or []) if isinstance(row, dict)]
    try:
        catalogue_charts = refresh_catalogue_charts(
            paths.library,
            chart_dir=paths.data / "catalogue_charts",
            p1_waiting=p1_charts_still_waiting(plan),
            now=moment,
            inventory_rows=inventory_rows,
            fetch=bool(apply) and plan.get("skipped") != "weekend",
        )
    except Exception as exc:  # noqa: BLE001 — book closes stay committed if the catalogue batch fails
        plan.setdefault("errors", []).append(f"catalogue_charts: {exc}")
        catalogue_charts = {
            "yielded": False,
            "blocked_by": None,
            "backlog": 0,
            "daily_cap": 0,
            "fetched": 0,
            "selected": [],
        }
    plan["catalogue_charts"] = {
        "yielded": catalogue_charts["yielded"],
        "blocked_by": catalogue_charts["blocked_by"],
        "backlog": catalogue_charts["backlog"],
        "daily_cap": catalogue_charts["daily_cap"],
        "fetched": catalogue_charts.get("fetched") or 0,
        "selected": [row["ticker"] for row in catalogue_charts["selected"]],
    }
    plan["fetched"] = fetched + int(catalogue_charts.get("fetched") or 0)
    # Remember the buy-tier names that were behind so the post-refresh
    # measure does not need another screen read. The planner already counted
    # them; remeasure reads the chart dates again after a fetch.
    for market, row in plan["markets"].items():
        completed = date.fromisoformat(str(row["closes_through"]))
        prior = date.fromisoformat(str(row["prior_session"]))
        rows = _buy_rows(history_dir_for(paths, market), completed)
        behind: list[str] = []
        short: list[str] = []
        for ticker in rows:
            last = _last_close(paths.charts / chart_filename(ticker))
            if last is None or last < prior:
                behind.append(ticker)
            if last is None or last < completed:
                short.append(ticker)
        buy_count = len(rows)
        share = (len(behind) / buy_count) if buy_count else 0.0
        row["more_than_one_session_behind"] = len(behind)
        row["stale_share"] = round(share, 4)
        row["stale"] = share > STALE_CLOSE_MAX_SHARE
        row["sample_tickers"] = behind[:SAMPLE_TICKERS]
        # Not the registration stale rule. Counts buy-tier charts that still
        # end before closes_through, e.g. when Yahoo has not yet published the
        # session's daily bar. The next slot retries them.
        row["short_of_session"] = len(short)
        row["short_sample_tickers"] = short[:SAMPLE_TICKERS]
        row.pop("reports", None)
    public = _public_plan(plan)
    should_persist = apply if persist is None else persist
    if should_persist:
        state = {
            "generated_at": public["generated_at"],
            "dry_run": public["dry_run"],
            "fetched": public["fetched"],
            "closes_through": {
                market: row["closes_through"] for market, row in public["markets"].items()
            },
            "markets": public["markets"],
            "errors": public["errors"],
        }
        dest = paths.data / CLOSES_STATE_NAME
        dest.parent.mkdir(parents=True, exist_ok=True)
        stored = {
            **state,
            "markets": {
                market: {key: value for key, value in row.items() if key != "refresh_tickers"}
                for market, row in state["markets"].items()
            },
        }
        write_json(dest, stored, compact=False)
        public["wrote"] = str(dest)
    return public


def _public_plan(plan: dict[str, Any]) -> dict[str, Any]:
    """Drop the in-memory report rows. Counts and ticker names stay."""
    markets: dict[str, Any] = {}
    for market, row in (plan.get("markets") or {}).items():
        markets[market] = {key: value for key, value in row.items() if key != "reports"}
    return {
        "generated_at": plan.get("generated_at"),
        "dry_run": bool(plan.get("dry_run", True)),
        "skipped": plan.get("skipped"),
        "budget": plan.get("budget"),
        "fetched": int(plan.get("fetched") or 0),
        "catalogue_charts": plan.get("catalogue_charts"),
        "would_refresh": int(plan.get("would_refresh") or 0),
        "left_alone": int(plan.get("left_alone") or 0),
        "budget_take": int(plan.get("budget_take") or 0),
        "markets": markets,
        "errors": list(plan.get("errors") or []),
    }


def short_markets(state: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Markets whose buy-tier charts still end before ``closes_through`` after a fetch."""
    if not isinstance(state, dict) or state.get("dry_run"):
        return []
    found: list[dict[str, Any]] = []
    markets = state.get("markets") if isinstance(state.get("markets"), dict) else {}
    for market, row in markets.items():
        if not isinstance(row, dict) or int(row.get("short_of_session") or 0) <= 0:
            continue
        found.append(
            {
                "market": market,
                "closes_through": row.get("closes_through"),
                "buy_tier": row.get("buy_tier"),
                "short": int(row.get("short_of_session") or 0),
                "sample_tickers": list(row.get("short_sample_tickers") or []),
            }
        )
    return found


def stale_markets(state: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Markets whose post-refresh buy tier is more than a tenth behind."""
    if not isinstance(state, dict):
        return []
    found: list[dict[str, Any]] = []
    markets = state.get("markets") if isinstance(state.get("markets"), dict) else {}
    for market, row in markets.items():
        if not isinstance(row, dict) or not row.get("stale"):
            continue
        found.append(
            {
                "market": market,
                "buy_tier": row.get("buy_tier"),
                "behind": row.get("more_than_one_session_behind"),
                "sample_tickers": list(row.get("sample_tickers") or []),
            }
        )
    return found
