"""Market-regime entry-wait forward shadow for owner-strategy-book-v0.

Report-only development evidence. Uses ``WalkOptions.session_hooks`` during this
walk only; the sealed forward job never sets hooks. Never writes the observe store.
"""

from __future__ import annotations

import argparse
import json
import statistics
from bisect import bisect_right
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from value_investor.storage import read_json, write_json
from value_investor.strategy_book_forward import (
    _head_commit,
    _load_forward_specs,
    _read_log,
    latest_forward_slot,
)
from value_investor.strategy_book_memo_free_shadow import covered_markets
from value_investor.strategy_book_observe import (
    COLUMN_PRIMARY,
    WalkOptions,
    capital_days_return,
    options_for,
    walk_book,
)
from value_investor.strategy_book_rules import GATE_LOG_NAME, forward_start_date
from value_investor.strategy_book_signals import repo_paths

STORE_NAME = "strategy_book_regime_wait_shadow.json"
TITLE_REFRESHED = "Strategy book regime-wait shadow refreshed"
TITLE_MISSING = "Strategy book regime-wait shadow missing"
TITLE_STALE = "Strategy book regime-wait shadow stale"
TITLE_UNREADABLE = "Strategy book regime-wait shadow unreadable"

COLUMN_REGIME_WAIT_SHADOW = "regime_wait_shadow"
FILTER_COLUMN = "skip_entry_regime_below"
REGIME_WAIT_EXPIRE_SESSIONS = 126

DESIGN: dict[str, Any] = {
    "influences_live": False,
    "counts_as_evidence": False,
    "counts_toward_thickness_gate": False,
    "counts_toward_bench": False,
    "filter_column_when_sealed": FILTER_COLUMN,
    "regime_wait_expire_sessions": REGIME_WAIT_EXPIRE_SESSIONS,
    "why": (
        "Tests whether pausing new entries while the market regime is below, "
        "then re-entering on recovery, beats entering on the primary signal. "
        "Shadow results are development evidence only: a sealed bench column "
        "scores from its seal date forward and shadow marks do not count toward "
        "its promotion bar."
    ),
    "regime_at_signal": (
        "Registration section 8 market regime on the signal session: below when "
        "fewer than 50% of charted names in that market closed above their own "
        "200-session average; only closes on or before the session."
    ),
    "recovery": (
        "First later session in the same market where regime is above. "
        "regime_unknown is not recovery."
    ),
    "rearm_entry": (
        "On that recovery session, same forward primary entry checks. Opens "
        "regime_wait_shadow linked to the original below-regime signal."
    ),
    "pending_expiry": (
        f"If the market has not reached recovery within {REGIME_WAIT_EXPIRE_SESSIONS} "
        "chart sessions after the original signal session, the pending re-arm is "
        "dropped and counted as expired."
    ),
}

SEAL_RULE_FOR_VERSION_REVIEW = (
    "skip_entry_regime_below is a filter challenger with a paired recovery entry. "
    "On each primary signal when the signal-session market regime is below "
    "(fewer than 50% of charted names in that market closed above their own "
    "200-session average on that session, same definition as registration "
    "section 8), the filter does not keep that entry. The observe paired column "
    "regime_wait_bench opens no episode on that signal and re-arms on the first "
    "later session in the same market where regime is above, using only closes on "
    "or before that session. On that recovery session, if the name still meets the "
    "same entry conditions as the forward primary (value screen, short-term-low "
    "price rule, and gates when applied), it opens one regime_wait_bench episode "
    "linked to the original signal. If the market has not recovered within "
    f"{REGIME_WAIT_EXPIRE_SESSIONS} chart sessions after the original signal, the "
    "pending re-arm expires and is dropped. Scored under section 8 bench rules: "
    "48 counted mature episodes on the filter kept set, 2.5 entry-week standard "
    "errors, both halves same sign, capital-days return not below the primary's; "
    "the paired board also reports below-regime signal cohort wait-minus-primary "
    "fair-cost deltas."
)


@dataclass
class _ShadowState:
    pending: dict[int, list[date]]
    pair_at_signal: dict[tuple[str, str, str], str]
    expired_count: int


def _sessions_after(calendar: list[date], start: date, end: date) -> int:
    if end <= start:
        return 0
    return bisect_right(calendar, end) - bisect_right(calendar, start)


def _find_name(names: list[Any], market: str, ticker: str) -> Any | None:
    for name in names:
        if name.spec.market == market and name.spec.ticker == ticker:
            return name
    return None


def _make_session_hook(ob: Any, state: _ShadowState) -> Any:
    def hook(
        names: list[Any],
        session: date,
        calendar: list[date],
        options: WalkOptions,
        events: list[dict[str, Any]],
    ) -> None:
        for event in events:
            if (
                event.get("kind") == "pending_fill"
                and event.get("column") == COLUMN_PRIMARY
                and event.get("session") == session.isoformat()
            ):
                market = str(event.get("market"))
                ticker = str(event.get("ticker"))
                name = _find_name(names, market, ticker)
                if name is None:
                    continue
                if ob._regime(names, market, session) == "below":
                    key = id(name)
                    if session not in state.pending[key]:
                        state.pending[key].append(session)

        for name in names:
            if name.refusal:
                continue
            key = id(name)
            if not state.pending[key]:
                continue
            market = name.spec.market
            recovered = ob._regime(names, market, session) == "above"
            still: list[date] = []
            for orig in state.pending[key]:
                if session <= orig:
                    still.append(orig)
                    continue
                if _sessions_after(calendar, orig, session) > REGIME_WAIT_EXPIRE_SESSIONS:
                    events.append(
                        {
                            "kind": "regime_wait_expired",
                            "market": market,
                            "ticker": name.spec.ticker,
                            "orig_signal": orig.isoformat(),
                            "session": session.isoformat(),
                        }
                    )
                    state.expired_count += 1
                    continue
                if not recovered:
                    still.append(orig)
                    continue
                ok, _reason = ob._base_eligible(name, session, options, price=True)
                events.append(
                    {
                        "kind": "regime_wait_recovery",
                        "market": market,
                        "ticker": name.spec.ticker,
                        "orig_signal": orig.isoformat(),
                        "recovery_session": session.isoformat(),
                        "eligible": ok,
                    }
                )
                if ok and not ob._book_busy(name, COLUMN_REGIME_WAIT_SHADOW):
                    state.pair_at_signal[(market, name.spec.ticker, session.isoformat())] = (
                        orig.isoformat()
                    )
                    ob._schedule(name, COLUMN_REGIME_WAIT_SHADOW, session, options, events)
            state.pending[key] = still

    return hook


@contextmanager
def _regime_wait_walk_context():
    import value_investor.strategy_book_observe as ob

    orig_entry = ob._ENTRY_COLUMNS
    orig_ladder = ob._LADDER_COLUMNS
    ob._ENTRY_COLUMNS = (*orig_entry, COLUMN_REGIME_WAIT_SHADOW)
    ob._LADDER_COLUMNS = (*orig_ladder, COLUMN_REGIME_WAIT_SHADOW)
    try:
        yield ob
    finally:
        ob._ENTRY_COLUMNS = orig_entry
        ob._LADDER_COLUMNS = orig_ladder


def _attach_pairing(episodes: list[dict[str, Any]], state: _ShadowState) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for episode in episodes:
        row = dict(episode)
        if row.get("column") == COLUMN_REGIME_WAIT_SHADOW:
            key = (
                str(row.get("market")),
                str(row.get("ticker")),
                str(row.get("signal_session")),
            )
            orig = state.pair_at_signal.get(key)
            if orig:
                row["paired_primary_signal"] = orig
        out.append(row)
    return out


def shadow_options(
    *,
    start: date | None = None,
    scoring: date | None = None,
    commit: str | None = None,
) -> WalkOptions:
    options = options_for("forward")
    options.include_controls = False
    options.boards = False
    options.entry_not_before = start
    options.scoring_date = scoring
    options.data_commit = commit
    return options


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    return float(statistics.median(values))


def _numbers(rows: list[dict[str, Any]], key: str) -> list[float]:
    found: list[float] = []
    for row in rows:
        value = row.get(key)
        if isinstance(value, (int, float)):
            found.append(float(value))
    return found


def _group_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    mature = [row for row in rows if row.get("mature")]
    return {
        "counted": len(rows),
        "open": sum(1 for row in rows if row.get("status") == "open"),
        "mature": len(mature),
        "median_decision_return_floor": _median(_numbers(mature, "decision_return_floor")),
        "median_matched_excess": _median(_numbers(mature, "matched_excess")),
        "capital_days_return": capital_days_return(mature),
    }


def iter_paired_below_regime(
    episodes: list[dict[str, Any]],
) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    primary_by_key: dict[tuple[str, str, str], dict[str, Any]] = {}
    for episode in episodes:
        if episode.get("column") != COLUMN_PRIMARY or not episode.get("mature"):
            continue
        if episode.get("regime") != "below":
            continue
        key = (
            str(episode.get("market")),
            str(episode.get("ticker")),
            str(episode.get("signal_session")),
        )
        primary_by_key[key] = episode
    pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for episode in episodes:
        if episode.get("column") != COLUMN_REGIME_WAIT_SHADOW or not episode.get("mature"):
            continue
        orig = episode.get("paired_primary_signal")
        if not orig:
            continue
        key = (str(episode.get("market")), str(episode.get("ticker")), str(orig))
        primary = primary_by_key.get(key)
        if primary is not None:
            pairs.append((primary, episode))
    return pairs


def build_shadow_boards(
    episodes: list[dict[str, Any]], *, expired_count: int = 0
) -> dict[str, Any]:
    primary = [e for e in episodes if e.get("column") == COLUMN_PRIMARY]
    wait = [e for e in episodes if e.get("column") == COLUMN_REGIME_WAIT_SHADOW]
    immediate = [e for e in primary if e.get("regime") != "below"]
    below_signals = [e for e in primary if e.get("regime") == "below"]
    pairs = iter_paired_below_regime(episodes)
    deltas: list[float] = []
    for prim, shadow in pairs:
        p_ret = prim.get("decision_return_floor")
        w_ret = shadow.get("decision_return_floor")
        if p_ret is not None and w_ret is not None:
            deltas.append(float(w_ret) - float(p_ret))
    return {
        "primary": _group_summary(primary),
        "immediate_entry_not_below": _group_summary(immediate),
        "below_regime_primary_signals": {
            "counted": len(below_signals),
            "mature": sum(1 for e in below_signals if e.get("mature")),
        },
        "regime_wait_shadow": _group_summary(wait),
        "regime_wait_expired": {"count": expired_count},
        "paired_below_regime": {
            "n": len(deltas),
            "median_delta_wait_minus_primary": _median(deltas),
        },
    }


def _slim(episode: dict[str, Any]) -> dict[str, Any]:
    keys = (
        "episode_id",
        "market",
        "ticker",
        "column",
        "status",
        "signal_session",
        "fill_session",
        "paired_primary_signal",
        "regime",
        "mature",
        "decision_return_floor",
        "fair_cost_return",
        "matched_excess",
        "launched",
        "exit_reason",
        "exit_session",
    )
    return {key: episode.get(key) for key in keys}


def score_shadow(specs: list[Any], options: WalkOptions) -> dict[str, Any]:
    state = _ShadowState(pending=defaultdict(list), pair_at_signal={}, expired_count=0)
    with _regime_wait_walk_context() as ob:
        hook = _make_session_hook(ob, state)
        options.session_hooks = (hook,)
        result = walk_book(specs, options=options)
    episodes = _attach_pairing(list(result.get("episodes") or []), state)
    return {
        "episodes": episodes,
        "events": list(result.get("events") or []),
        "boards": build_shadow_boards(episodes, expired_count=state.expired_count),
        "scoring_date": result.get("scoring_date"),
        "expired_count": state.expired_count,
    }


def run_regime_wait_shadow(
    *,
    repo_root: Path | None = None,
    now: datetime | None = None,
    apply: bool = False,
) -> dict[str, Any]:
    moment = now if now is not None and now.tzinfo is not None else (now or datetime.now(UTC))
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    paths = repo_paths(repo_root)
    start = forward_start_date(paths.registration, decision=moment.date())
    commit = _head_commit(paths.root)
    log_rows = _read_log(paths.data / GATE_LOG_NAME)
    loaded = _load_forward_specs(
        paths,
        start=start,
        now=moment,
        commit=commit,
        log_rows=log_rows,
    )
    options = shadow_options(start=start, scoring=moment.date(), commit=commit)
    scored = score_shadow(loaded["specs"], options)
    markets = covered_markets(paths.market_status)
    store = {
        "instrument": "strategy_book_regime_wait_shadow",
        "registration_id": "owner-strategy-book-v0",
        "influences_live": False,
        "counts_as_evidence": False,
        "generated_at": moment.isoformat(),
        "start_date": start.isoformat(),
        "scoring_date": scored.get("scoring_date"),
        "data_commit": commit,
        "design": DESIGN,
        "seal_rule_draft_for_version_review_1": SEAL_RULE_FOR_VERSION_REVIEW,
        "markets_covered": markets,
        "errors": list(loaded.get("errors") or []),
        "episodes": [_slim(episode) for episode in scored["episodes"]],
        "boards": scored["boards"],
        "regime_wait_expired_count": scored.get("expired_count", 0),
    }
    wrote = False
    if apply:
        dest = paths.data / STORE_NAME
        dest.parent.mkdir(parents=True, exist_ok=True)
        write_json(dest, store, compact=False)
        wrote = True
    summary = public_summary(store)
    summary["wrote"] = wrote
    summary["dry_run"] = not apply
    return summary


def public_summary(store: dict[str, Any]) -> dict[str, Any]:
    boards = store.get("boards") if isinstance(store.get("boards"), dict) else {}
    paired = (
        boards.get("paired_below_regime")
        if isinstance(boards.get("paired_below_regime"), dict)
        else {}
    )
    primary = boards.get("primary") if isinstance(boards.get("primary"), dict) else {}
    wait = (
        boards.get("regime_wait_shadow")
        if isinstance(boards.get("regime_wait_shadow"), dict)
        else {}
    )
    expired = (
        boards.get("regime_wait_expired")
        if isinstance(boards.get("regime_wait_expired"), dict)
        else {}
    )
    return {
        "episodes": len(store.get("episodes") or []),
        "primary_mature": primary.get("mature"),
        "wait_mature": wait.get("mature"),
        "paired_n": paired.get("n"),
        "median_delta": paired.get("median_delta_wait_minus_primary"),
        "expired_count": expired.get("count"),
        "errors": len(store.get("errors") or []),
    }


def findings_from_store(
    store: dict[str, Any] | None,
    *,
    now: datetime | None = None,
    unreadable: str | None = None,
) -> list[dict[str, Any]]:
    moment = now or datetime.now(UTC)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    if unreadable:
        return [_finding("warn", TITLE_UNREADABLE, unreadable)]
    if not store:
        return [
            _finding(
                "warn",
                TITLE_MISSING,
                "docs/data/strategy_book_regime_wait_shadow.json is missing. "
                "The weekday forward workflow writes it after the book walk.",
            )
        ]
    slot = latest_forward_slot(moment)
    stamp = _parse_dt(store.get("generated_at"))
    if stamp is None or stamp < slot:
        seen = store.get("generated_at")
        return [
            _finding(
                "warn",
                TITLE_STALE,
                f"Shadow store is older than the {slot.isoformat()} slot (generated_at {seen}).",
            )
        ]
    summary = public_summary(store)
    med = summary.get("median_delta")
    med_s = f"{float(med):.4g}" if med is not None else "n/a"
    return [
        _finding(
            "info",
            TITLE_REFRESHED,
            f"Regime-wait shadow: {summary.get('episodes')} episodes "
            f"(primary mature {summary.get('primary_mature')}, "
            f"recovery mature {summary.get('wait_mature')}, "
            f"expired re-arms {summary.get('expired_count')}). "
            f"Paired below-regime n={summary.get('paired_n')}; "
            f"median wait−primary fair-cost {med_s}. "
            "Report-only; does not count toward bench promotion.",
        )
    ]


def _parse_dt(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    return stamp


def _finding(severity: str, title: str, summary: str) -> dict[str, Any]:
    return {
        "severity": severity,
        "category": "research",
        "title": title,
        "summary": summary,
        "auto_fixable": False,
    }


def load_store(repo_root: Path | None = None) -> tuple[dict[str, Any] | None, str | None]:
    path = repo_paths(repo_root).data / STORE_NAME
    if not path.is_file():
        return None, None
    try:
        payload = read_json(path)
    except (OSError, ValueError, TypeError) as exc:
        return None, str(exc)
    if not isinstance(payload, dict):
        return None, "shadow store is not an object"
    return payload, None


def check_findings(
    *,
    repo_root: Path | None = None,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    store, error = load_store(repo_root)
    if error:
        return findings_from_store(None, now=now, unreadable=error)
    return findings_from_store(store, now=now)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Regime-wait forward shadow (report-only)")
    parser.add_argument("--repo-root", type=Path, default=Path())
    parser.add_argument("--apply", action="store_true", help="Write the shadow store")
    parser.add_argument("--as-of", help="Override run timestamp (ISO-8601)")
    args = parser.parse_args(argv)
    moment = None
    if args.as_of:
        moment = datetime.fromisoformat(args.as_of.replace("Z", "+00:00"))
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
    summary = run_regime_wait_shadow(repo_root=args.repo_root, now=moment, apply=args.apply)
    print(json.dumps(summary, indent=2, default=str))
    return 1 if summary.get("errors") else 0


if __name__ == "__main__":
    raise SystemExit(main())
