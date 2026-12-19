"""Observe-only post-exit counterfactual for closed primary strategy-book episodes.

After an early primary close, this store records the name's return from the
exit through maturity (63 chart sessions from the fill) and matched excess
versus the same market's cheap names over that post-exit window.

It does not walk the book, reopen a position, change the sealed entry or
exit, or rewrite post-sale notes. ``influences_live`` is false. A path is
frozen once the chart reaches maturity.
"""

from __future__ import annotations

import argparse
import json
import statistics
from bisect import bisect_left, bisect_right
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from value_investor.price_charts import chart_filename
from value_investor.storage import read_json, write_json
from value_investor.strategy_book_replay import _chart_file, _read_chart
from value_investor.strategy_book_rules import (
    BASKET_MIN_NAMES,
    COLUMN_PRIMARY,
    INFLUENCES_LIVE,
    MATURITY_SESSIONS,
    OBSERVE_STORE_NAME,
    REGISTRATION_ID,
)

STORE_NAME = "strategy_book_post_exit_counterfactual.json"
SCHEMA_VERSION = 1
STALE_AFTER = timedelta(days=5)
OPS_DOC = "docs/ops/strategy-book-post-exit-counterfactual.md"

TITLE_INFO = "Strategy book post-exit counterfactual refreshed"
TITLE_MISSING = "Strategy book post-exit counterfactual missing"
TITLE_UNREADABLE = "Strategy book post-exit counterfactual unreadable"
TITLE_STALE = "Strategy book post-exit counterfactual stale"
TITLE_FAILED = "Strategy book post-exit counterfactual failed"

LEARNING_QUESTION = (
    "After an early primary close, what did the name and the same market's "
    "cheap names return from the exit through session 63 from the fill?"
)

STATUS_OPEN = "open"
STATUS_FROZEN = "frozen"


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _day(value: Any) -> date | None:
    text = str(value or "").strip()
    if len(text) < 10:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _finite(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in {float("inf"), float("-inf")}:
        return None
    return number


def _is_closed(episode: dict[str, Any]) -> bool:
    status = str(episode.get("status") or "").strip().lower()
    return status == "closed" or bool(str(episode.get("exit_session") or "").strip())


def _sessions_after(calendar: list[date], start: date, end: date) -> int:
    """Days with ``start < day <= end`` in a sorted, duplicate-free calendar."""
    if end <= start:
        return 0
    return bisect_right(calendar, end) - bisect_right(calendar, start)


def _close_on(calendar: list[date], closes: list[float], session: date) -> float | None:
    index = bisect_left(calendar, session)
    if index >= len(calendar) or calendar[index] != session:
        return None
    price = _finite(closes[index])
    if price is None or price <= 0:
        return None
    return price


def _maturity_session(calendar: list[date], fill: date) -> date | None:
    """The session that is ``MATURITY_SESSIONS`` chart sessions after the fill."""
    after = bisect_right(calendar, fill)
    index = after + MATURITY_SESSIONS - 1
    if index >= len(calendar):
        return None
    return calendar[index]


def _window_end(
    calendar: list[date],
    fill: date,
    exit_session: date,
) -> tuple[date | None, date | None, bool]:
    """Return ``(window_end, maturity_session, reached_maturity)``.

    The window runs from the exit through session 63 from the fill. If the
    chart has not reached that session, the end is the last bar on or after
    the exit.
    """
    maturity = _maturity_session(calendar, fill)
    last = calendar[-1] if calendar else None
    if last is None or last < exit_session:
        return None, maturity, False
    if maturity is not None and last >= maturity:
        return maturity, maturity, True
    return last, maturity, False


def _path_rows(
    calendar: list[date],
    closes: list[float],
    start: date,
    end: date,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    left = bisect_left(calendar, start)
    right = bisect_right(calendar, end)
    for index in range(left, right):
        price = _finite(closes[index])
        if price is None:
            continue
        rows.append({"session": calendar[index].isoformat(), "close": price})
    return rows


def _load_chart(charts_dir: Path, ticker: str) -> tuple[list[date], list[float]] | None:
    path = _chart_file(charts_dir, ticker)
    if path is None:
        named = charts_dir / chart_filename(ticker)
        path = named if named.is_file() else None
    if path is None:
        return None
    parsed = _read_chart(path)
    if parsed is None:
        return None
    sessions, closes, _highs, _lows = parsed
    return sessions, closes


def _basket_members(episode: dict[str, Any]) -> tuple[str, list[str]]:
    basket = episode.get("basket") if isinstance(episode.get("basket"), dict) else {}
    source = str(basket.get("source") or "buy_tier")
    members: list[str] = []
    seen: set[str] = set()
    for row in basket.get("members") or []:
        if not isinstance(row, dict):
            continue
        ticker = str(row.get("ticker") or "").strip().upper()
        if not ticker or ticker in seen:
            continue
        seen.add(ticker)
        members.append(ticker)
    return source, members


def _matched_excess(
    *,
    charts_dir: Path,
    members: list[str],
    start: date,
    end: date,
    name_return: float,
    chart_cache: dict[str, tuple[list[date], list[float]] | None],
) -> tuple[float | None, dict[str, Any]]:
    used: list[dict[str, Any]] = []
    grosses: list[float] = []
    for ticker in members:
        if ticker not in chart_cache:
            chart_cache[ticker] = _load_chart(charts_dir, ticker)
        chart = chart_cache[ticker]
        if chart is None:
            continue
        calendar, closes = chart
        start_px = _close_on(calendar, closes, start)
        end_px = _close_on(calendar, closes, end)
        if start_px is None or end_px is None:
            continue
        gross = end_px / start_px - 1.0
        grosses.append(gross)
        used.append(
            {
                "ticker": ticker,
                "start": start_px,
                "end": end_px,
                "gross": gross,
            }
        )
    detail = {
        "source": "episode_basket",
        "count": len(grosses),
        "fallback": len(grosses) < BASKET_MIN_NAMES,
        "members": used,
    }
    if not grosses:
        return None, detail
    basket_gross = statistics.fmean(grosses)
    detail["basket_gross"] = basket_gross
    detail["episode_gross"] = name_return
    return name_return - basket_gross, detail


def _early_close(episode: dict[str, Any], calendar: list[date] | None) -> bool:
    fill = _day(episode.get("fill_session"))
    exit_session = _day(episode.get("exit_session"))
    if fill is None or exit_session is None:
        return False
    held = episode.get("held_sessions")
    if isinstance(held, int) and not isinstance(held, bool):
        return held < MATURITY_SESSIONS
    if calendar:
        return _sessions_after(calendar, fill, exit_session) < MATURITY_SESSIONS
    return True


def _frozen_row(row: dict[str, Any] | None) -> bool:
    if not isinstance(row, dict):
        return False
    return bool(row.get("frozen")) or str(row.get("status") or "") == STATUS_FROZEN


def score_episode(
    episode: dict[str, Any],
    *,
    charts_dir: Path,
    chart_cache: dict[str, tuple[list[date], list[float]] | None] | None = None,
    previous: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Score one closed primary episode. Frozen rows are returned unchanged."""
    if str(episode.get("column") or "") != COLUMN_PRIMARY:
        return None
    if not _is_closed(episode):
        return None
    if _frozen_row(previous):
        kept = dict(previous or {})
        kept["influences_live"] = False
        kept["reopened"] = False
        kept["frozen"] = True
        kept["status"] = STATUS_FROZEN
        return kept

    cache = chart_cache if chart_cache is not None else {}
    ticker = str(episode.get("ticker") or "").strip().upper()
    fill = _day(episode.get("fill_session"))
    exit_session = _day(episode.get("exit_session"))
    episode_id = str(episode.get("episode_id") or "")
    missing: list[str] = []
    if not ticker:
        missing.append("ticker")
    if fill is None:
        missing.append("fill_session")
    if exit_session is None:
        missing.append("exit_session")

    if ticker not in cache:
        cache[ticker] = _load_chart(charts_dir, ticker) if ticker else None
    chart = cache.get(ticker)
    calendar = chart[0] if chart is not None else None
    if not _early_close(episode, calendar):
        return None

    row: dict[str, Any] = {
        "episode_id": episode_id,
        "market": episode.get("market"),
        "ticker": ticker or None,
        "column": COLUMN_PRIMARY,
        "fill_session": None if fill is None else fill.isoformat(),
        "exit_session": None if exit_session is None else exit_session.isoformat(),
        "exit_reason": episode.get("exit_reason"),
        "held_sessions": episode.get("held_sessions"),
        "maturity_sessions": MATURITY_SESSIONS,
        "maturity_session": None,
        "window_start": None if exit_session is None else exit_session.isoformat(),
        "window_end": None,
        "sessions_from_fill_to_window_end": None,
        "sessions_in_window": None,
        "start_close": None,
        "end_close": None,
        "name_return": None,
        "matched_excess": None,
        "basket": None,
        "path": [],
        "status": STATUS_OPEN,
        "frozen": False,
        "frozen_at": None,
        "reopened": False,
        "influences_live": False,
        "missing_inputs": missing,
    }
    if missing or chart is None or fill is None or exit_session is None:
        if chart is None:
            row["missing_inputs"] = [*missing, "chart"]
        return row

    closes = chart[1]
    window_end, maturity, reached = _window_end(calendar, fill, exit_session)
    row["maturity_session"] = None if maturity is None else maturity.isoformat()
    if window_end is None:
        row["missing_inputs"] = [*row["missing_inputs"], "window_end"]
        return row

    start_close = _close_on(calendar, closes, exit_session)
    if start_close is None:
        start_close = _finite(episode.get("exit_fill"))
    end_close = _close_on(calendar, closes, window_end)
    row["window_end"] = window_end.isoformat()
    row["sessions_from_fill_to_window_end"] = _sessions_after(calendar, fill, window_end)
    row["sessions_in_window"] = _sessions_after(calendar, exit_session, window_end)
    row["start_close"] = start_close
    row["end_close"] = end_close
    row["path"] = _path_rows(calendar, closes, exit_session, window_end)
    if start_close is None or start_close <= 0:
        row["missing_inputs"] = [*row["missing_inputs"], "start_close"]
    if end_close is None:
        row["missing_inputs"] = [*row["missing_inputs"], "end_close"]
    if start_close is not None and start_close > 0 and end_close is not None:
        name_return = end_close / start_close - 1.0
        row["name_return"] = name_return
        _source, members = _basket_members(episode)
        excess, basket = _matched_excess(
            charts_dir=charts_dir,
            members=members,
            start=exit_session,
            end=window_end,
            name_return=name_return,
            chart_cache=cache,
        )
        basket["source"] = _source or basket.get("source")
        row["matched_excess"] = excess
        row["basket"] = basket
        if excess is None:
            row["missing_inputs"] = [*row["missing_inputs"], "matched_excess"]
    if reached:
        row["status"] = STATUS_FROZEN
        row["frozen"] = True
        row["frozen_at"] = window_end.isoformat()
    return row


def _closed_primary(observe: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not isinstance(observe, dict):
        return []
    rows: list[dict[str, Any]] = []
    for episode in observe.get("episodes") or []:
        if not isinstance(episode, dict):
            continue
        if str(episode.get("column") or "") != COLUMN_PRIMARY:
            continue
        if _is_closed(episode):
            rows.append(episode)
    return rows


def _previous_rows(store: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    if not isinstance(store, dict):
        return found
    for row in store.get("episodes") or []:
        if not isinstance(row, dict):
            continue
        episode_id = str(row.get("episode_id") or "")
        if episode_id:
            found[episode_id] = row
    return found


def build_store(
    observe: dict[str, Any] | None,
    *,
    charts_dir: Path,
    previous: dict[str, Any] | None = None,
    now: datetime | None = None,
    observe_status: str = "ok",
) -> dict[str, Any]:
    """Build the observe store. Does not write the observe book."""
    moment = now or _utcnow()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    prior = _previous_rows(previous)
    cache: dict[str, tuple[list[date], list[float]] | None] = {}
    scored: list[dict[str, Any]] = []
    seen: set[str] = set()
    for episode in _closed_primary(observe):
        episode_id = str(episode.get("episode_id") or "")
        row = score_episode(
            episode,
            charts_dir=charts_dir,
            chart_cache=cache,
            previous=prior.get(episode_id),
        )
        if row is None:
            continue
        scored.append(row)
        if episode_id:
            seen.add(episode_id)
    for episode_id, row in prior.items():
        if episode_id in seen:
            continue
        if _frozen_row(row):
            kept = dict(row)
            kept["influences_live"] = False
            kept["reopened"] = False
            scored.append(kept)
    scored.sort(key=lambda item: str(item.get("episode_id") or ""))
    open_n = sum(1 for row in scored if not row.get("frozen"))
    frozen_n = sum(1 for row in scored if row.get("frozen"))
    missing_n = sum(1 for row in scored if row.get("missing_inputs"))
    return {
        "schema_version": SCHEMA_VERSION,
        "registration_id": REGISTRATION_ID,
        "influences_live": INFLUENCES_LIVE,
        "reopens_positions": False,
        "learning_question": LEARNING_QUESTION,
        "generated_at": moment.isoformat(),
        "observe_status": observe_status,
        "observe_generated_at": None
        if not isinstance(observe, dict)
        else observe.get("generated_at"),
        "observe_scoring_date": None
        if not isinstance(observe, dict)
        else observe.get("scoring_date"),
        "maturity_sessions": MATURITY_SESSIONS,
        "counts": {
            "episodes": len(scored),
            "open": open_n,
            "frozen": frozen_n,
            "missing_inputs": missing_n,
        },
        "episodes": scored,
        "ops_doc": OPS_DOC,
    }


def store_path(repo_root: Path) -> Path:
    return Path(repo_root) / "docs" / "data" / STORE_NAME


def _read_store(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    payload = read_json(path)
    return payload if isinstance(payload, dict) else None


def refresh_post_exit_counterfactual(
    *,
    repo_root: Path | None = None,
    data_dir: Path | None = None,
    charts_dir: Path | None = None,
    observe_path: Path | None = None,
    store_path_override: Path | None = None,
    now: datetime | None = None,
    persist: bool = True,
) -> dict[str, Any]:
    """Read the observe store and committed charts, then rewrite this store."""
    root = Path(repo_root) if repo_root is not None else Path()
    data = Path(data_dir) if data_dir is not None else root / "docs" / "data"
    charts = Path(charts_dir) if charts_dir is not None else data / "charts"
    observe_file = (
        Path(observe_path) if observe_path is not None else data / OBSERVE_STORE_NAME
    )
    dest = (
        Path(store_path_override)
        if store_path_override is not None
        else data / STORE_NAME
    )
    previous = None
    if dest.is_file():
        try:
            previous = _read_store(dest)
        except (OSError, ValueError, TypeError):
            previous = None
    observe_obj: dict[str, Any] | None = None
    observe_status = "ok"
    if not observe_file.is_file():
        observe_status = "missing"
    else:
        loaded = read_json(observe_file)
        if not isinstance(loaded, dict):
            raise ValueError(f"strategy book observe store is not a JSON object: {observe_file}")
        observe_obj = loaded
    payload = build_store(
        observe_obj,
        charts_dir=charts,
        previous=previous,
        now=now,
        observe_status=observe_status,
    )
    payload["observe_path"] = str(observe_file)
    payload["charts_dir"] = str(charts)
    if persist:
        dest.parent.mkdir(parents=True, exist_ok=True)
        write_json(dest, payload, compact=False)
        payload["path"] = str(dest)
    return payload


def findings_for_store(
    repo_root: Path,
    *,
    now: datetime | None = None,
    persist: bool = True,
) -> list[dict[str, Any]]:
    """Refresh the store from committed charts, then emit observe findings."""
    moment = now or _utcnow()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    root = Path(repo_root)
    path = store_path(root)
    try:
        payload = refresh_post_exit_counterfactual(
            repo_root=root,
            now=moment,
            persist=persist,
        )
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return [
            {
                "severity": "warn",
                "category": "research",
                "title": TITLE_FAILED,
                "summary": str(exc),
                "auto_fixable": False,
            }
        ]
    if payload.get("observe_status") == "missing":
        return [
            {
                "severity": "warn",
                "category": "research",
                "title": TITLE_FAILED,
                "summary": (
                    "strategy_book_observe.json is missing. "
                    "The post-exit counterfactual was not scored."
                ),
                "auto_fixable": False,
            }
        ]
    generated = payload.get("generated_at")
    counts = payload.get("counts") if isinstance(payload.get("counts"), dict) else {}
    return [
        {
            "severity": "info",
            "category": "research",
            "title": TITLE_INFO,
            "summary": (
                f"{int(counts.get('episodes') or 0)} early primary closes, "
                f"{int(counts.get('open') or 0)} still open, "
                f"{int(counts.get('frozen') or 0)} frozen at session "
                f"{MATURITY_SESSIONS}. "
                f"generated_at {generated}. "
                "Observe-only; influences_live is false. "
                "The sealed exit is unchanged and no position is reopened."
            ),
            "auto_fixable": False,
        }
    ]


def read_findings_for_store(
    repo_root: Path,
    *,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Read-only findings. Used when a caller must not rewrite the store."""
    moment = now or _utcnow()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    path = store_path(repo_root)
    if not path.is_file():
        return [
            {
                "severity": "warn",
                "category": "research",
                "title": TITLE_MISSING,
                "summary": f"{path.as_posix()} is missing. The forward job writes it.",
                "auto_fixable": False,
            }
        ]
    try:
        payload = read_json(path)
    except (OSError, ValueError, TypeError) as exc:
        return [
            {
                "severity": "warn",
                "category": "research",
                "title": TITLE_UNREADABLE,
                "summary": f"{path.name} could not be read: {exc}",
                "auto_fixable": False,
            }
        ]
    if not isinstance(payload, dict) or not isinstance(payload.get("counts"), dict):
        return [
            {
                "severity": "warn",
                "category": "research",
                "title": TITLE_UNREADABLE,
                "summary": f"{path.name} has no counts block.",
                "auto_fixable": False,
            }
        ]
    generated_raw = payload.get("generated_at")
    generated = None
    if generated_raw:
        try:
            generated = datetime.fromisoformat(str(generated_raw).replace("Z", "+00:00"))
        except ValueError:
            generated = None
    if generated is None or moment - generated > STALE_AFTER:
        age = "missing generated_at" if generated is None else generated.date().isoformat()
        return [
            {
                "severity": "warn",
                "category": "research",
                "title": TITLE_STALE,
                "summary": (
                    f"{path.name} generated_at is {age}. "
                    f"Stale means older than {STALE_AFTER.days} days."
                ),
                "auto_fixable": False,
            }
        ]
    counts = payload["counts"]
    live = payload.get("influences_live")
    return [
        {
            "severity": "info",
            "category": "research",
            "title": TITLE_INFO,
            "summary": (
                f"{int(counts.get('episodes') or 0)} early primary closes, "
                f"{int(counts.get('open') or 0)} still open, "
                f"{int(counts.get('frozen') or 0)} frozen. "
                f"influences_live is {live}."
            ),
            "auto_fixable": False,
        }
    ]


def _summary(payload: dict[str, Any]) -> dict[str, Any]:
    counts = payload.get("counts") if isinstance(payload.get("counts"), dict) else {}
    return {
        "influences_live": payload.get("influences_live"),
        "reopens_positions": payload.get("reopens_positions"),
        "registration_id": payload.get("registration_id"),
        "generated_at": payload.get("generated_at"),
        "counts": counts,
        "episodes": [
            {
                "episode_id": row.get("episode_id"),
                "ticker": row.get("ticker"),
                "exit_session": row.get("exit_session"),
                "window_end": row.get("window_end"),
                "status": row.get("status"),
                "name_return": row.get("name_return"),
                "matched_excess": row.get("matched_excess"),
                "frozen": row.get("frozen"),
                "reopened": row.get("reopened"),
            }
            for row in payload.get("episodes") or []
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Observe-only post-exit counterfactual for early strategy-book "
            "closes. Does not change the book or reopen a position."
        )
    )
    parser.add_argument("--repo-root", type=Path, default=Path())
    parser.add_argument(
        "--no-write",
        action="store_true",
        help="Print the summary without writing the store",
    )
    parser.add_argument("--json", action="store_true", help="Print the full store")
    args = parser.parse_args(argv)
    payload = refresh_post_exit_counterfactual(
        repo_root=args.repo_root,
        persist=not args.no_write,
    )
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        summary = _summary(payload)
        summary["store"] = None if args.no_write else str(store_path(args.repo_root))
        print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
