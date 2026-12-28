"""Slot-ranking bench challenger (A1): skip_stale_rank_composite.

Observe-only filter challenger sealed at version review. When concurrent entry
signals contend for the twenty-slot book, the primary still fills by
``(fill_session, ticker)``. This column keeps only primary entries that would
have received a slot under a counterfactual order: drop the bottom fifth by
``weeks_at_signal`` among prior signals, then rank by ``composite_score``
within each fill session (ticker tie-break).

``influences_live`` is false. Scores use fair-cost episode % on the book's fixed
stake (registration section 6). It does not back-label prior marks.
"""

from __future__ import annotations

import argparse
import bisect
import hashlib
import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from value_investor.storage import read_json, write_json
from value_investor.strategy_book_forward import latest_forward_slot
from value_investor.strategy_book_memo_ranking_shadow import _cid, slot_take
from value_investor.strategy_book_observe import COLUMN_PRIMARY
from value_investor.strategy_book_rules import (
    BENCH_MIN_COUNTED,
    OBSERVE_STORE_NAME,
    REGISTRATION_ID,
    SLOT_COUNT,
    STAKE_UNITS,
)
from value_investor.strategy_book_signals import repo_paths

COLUMN = "skip_stale_rank_composite"
STORE_NAME = "strategy_book_slot_ranking_bench.json"
REVIEW_ID = "bench-slot-ranking-a1-2026-12-27"
REVIEW_DOC = "docs/ops/strategy-book-bench-slot-ranking-review.md"

SKIP_STALE_FIFTH = 0.2
STALE_MIN_PRIOR = 5

LEARNING_QUESTION = (
    "Among primary episodes the book actually filled, does counterfactual slot order "
    "(skip the bottom fifth by weeks_at_signal among prior signals, then rank by "
    "composite_score within each fill day) identify a kept subset with higher "
    "matched excess at 48+ mature episodes than the full primary set? Names the "
    "primary skipped for lack of a slot are not opened and cannot be credited here."
)

SEAL_RULE = (
    f"{COLUMN} is a filter challenger. It keeps a primary entry when that entry "
    "would receive one of the twenty slots under a counterfactual slot book that "
    "uses the same entries and exits as the primary. First, drop any signal whose "
    "weeks_at_signal at the signal session lies in the bottom fifth among all "
    "primary entries with a known weeks_at_signal whose signal session is strictly "
    "earlier in the walk (percentile below 0.2; fewer than five such prior entries "
    "means no staleness drop). Missing weeks_at_signal is not dropped by this step "
    "alone. Among the survivors, offer signals on each fill session in order: higher "
    "composite_score at the signal session first, ties by ticker ascending; across "
    "fill sessions, earlier fill_session first. The column opens no new episode and "
    "is scored under registration section 8 bench rules: 48 counted mature episodes, "
    "mean return of kept entries minus mean of all book entries, 2.5 entry-week "
    "standard errors, both halves same sign, and capital-days return not below the "
    "primary's."
)

TITLE_REFRESHED = "Strategy book slot-ranking bench refreshed"
TITLE_MISSING = "Strategy book slot-ranking bench missing"
TITLE_STALE = "Strategy book slot-ranking bench stale"
TITLE_UNREADABLE = "Strategy book slot-ranking bench unreadable"

logger = logging.getLogger(__name__)


def rule_sha256() -> str:
    return hashlib.sha256(SEAL_RULE.encode()).hexdigest()


def _finite(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:  # NaN
        return None
    return number


def _episode_key(episode: dict[str, Any]) -> tuple[str, str, str]:
    return (
        str(episode.get("market") or ""),
        str(episode.get("ticker") or ""),
        str(episode.get("signal_session") or "")[:10],
    )


def _candidate_id(episode: dict[str, Any]) -> str:
    return f"{episode['market']}:{episode['ticker']}:{episode['signal_session'][:10]}"


def stale_dropped_ids(episodes: list[dict[str, Any]]) -> set[str]:
    """Primary episode ids dropped by the bottom-fifth weeks_at_signal rule."""
    primary = [
        episode
        for episode in episodes
        if episode.get("column") == COLUMN_PRIMARY and episode.get("signal_session")
    ]
    ordered = sorted(primary, key=lambda row: (row.get("signal_session"), row.get("ticker")))
    seen: list[float] = []
    dropped: set[str] = set()
    for episode in ordered:
        weeks = _finite((episode.get("snapshot") or {}).get("weeks_at_signal"))
        if weeks is not None and len(seen) >= STALE_MIN_PRIOR:
            below = bisect.bisect_left(seen, weeks)
            percentile = below / len(seen)
            if percentile < SKIP_STALE_FIFTH:
                eid = str(episode.get("episode_id") or _candidate_id(episode))
                dropped.add(eid)
        if weeks is not None:
            bisect.insort(seen, weeks)
    return dropped


def challenger_order_key(episode: dict[str, Any]) -> tuple[str, float, str]:
    composite = _finite((episode.get("snapshot") or {}).get("composite_score"))
    rank_score = -(composite if composite is not None else float("-inf"))
    return (str(episode.get("fill_session") or ""), rank_score, str(episode.get("ticker") or ""))


def kept_primary_ids(episodes: list[dict[str, Any]]) -> set[str]:
    """Episode ids the filter challenger keeps."""
    dropped_stale = stale_dropped_ids(episodes)
    pool: list[dict[str, Any]] = []
    cid_to_episode: dict[str, str] = {}
    for episode in episodes:
        if episode.get("column") != COLUMN_PRIMARY or not episode.get("fill_session"):
            continue
        eid = str(episode.get("episode_id") or _candidate_id(episode))
        if eid in dropped_stale:
            continue
        row = {
            "market": episode.get("market"),
            "ticker": episode.get("ticker"),
            "session": episode.get("signal_session"),
            "fill_session": episode.get("fill_session"),
            "exit_session": episode.get("exit_session"),
        }
        pool.append(row)
        cid_to_episode[_cid(row)] = eid
    taken_cids, _open = slot_take(pool, challenger_order_key, slot_count=SLOT_COUNT)
    return {cid_to_episode[cid] for cid in taken_cids if cid in cid_to_episode}


def apply_bench_flags(episodes: list[dict[str, Any]]) -> None:
    """Set ``bench[COLUMN]`` on every primary episode (in place)."""
    kept = kept_primary_ids(episodes)
    for episode in episodes:
        if episode.get("column") != COLUMN_PRIMARY:
            continue
        eid = str(episode.get("episode_id") or _candidate_id(episode))
        flags = episode.setdefault("bench", {})
        flags[COLUMN] = eid in kept


def build_store_from_observe(
    observe: dict[str, Any],
    *,
    generated_at: datetime | None = None,
) -> dict[str, Any]:
    moment = generated_at or datetime.now(UTC)
    episodes = list(observe.get("episodes") or [])
    boards = observe.get("boards") or {}
    bench_row = (boards.get("bench") or {}).get(COLUMN) or {}
    primary = [row for row in episodes if row.get("column") == COLUMN_PRIMARY]
    kept_ids = kept_primary_ids(episodes)
    kept = [row for row in primary if str(row.get("episode_id") or _candidate_id(row)) in kept_ids]
    return {
        "registration_id": REGISTRATION_ID,
        "instrument": "strategy_book_slot_ranking_bench",
        "column": COLUMN,
        "influences_live": False,
        "learning_question": LEARNING_QUESTION,
        "rule": SEAL_RULE,
        "rule_sha256": rule_sha256(),
        "review_id": REVIEW_ID,
        "review_doc": REVIEW_DOC,
        "stake_units": STAKE_UNITS,
        "metric": "fair_cost_episode_pct",
        "generated_at": moment.isoformat(),
        "scoring_date": observe.get("scoring_date"),
        "primary_entries": len(primary),
        "kept_entries": len(kept),
        "kept_share": None if not primary else len(kept) / len(primary),
        "bench_promotion": bench_row,
        "min_counted_for_promotion": BENCH_MIN_COUNTED,
        "registered_slot_order": "(fill_session, ticker)",
        "challenger_slot_order": (
            "skip bottom fifth by weeks_at_signal among prior signals, then "
            "(fill_session, descending composite_score, ticker)"
        ),
    }


def refresh_store(
    *,
    repo_root: Path | None = None,
    apply: bool = False,
    generated_at: datetime | None = None,
) -> dict[str, Any]:
    paths = repo_paths(repo_root)
    observe_path = paths.data / OBSERVE_STORE_NAME
    summary: dict[str, Any] = {"ok": False, "wrote": False}
    if not observe_path.is_file():
        summary["error"] = f"{OBSERVE_STORE_NAME} missing"
        return summary
    try:
        observe = read_json(observe_path)
    except (OSError, ValueError, TypeError) as exc:
        summary["error"] = str(exc)
        return summary
    payload = build_store_from_observe(observe, generated_at=generated_at)
    summary.update(
        {
            "ok": True,
            "kept_entries": payload.get("kept_entries"),
            "primary_entries": payload.get("primary_entries"),
        }
    )
    if apply:
        dest = paths.data / STORE_NAME
        dest.parent.mkdir(parents=True, exist_ok=True)
        write_json(dest, payload, compact=False)
        summary["wrote"] = True
    return summary


def record_refresh_failure(
    *,
    repo_root: Path | None = None,
    generated_at: datetime | None = None,
    error: str,
    apply: bool = False,
) -> None:
    """Persist a failed refresh so ops-monitor can emit TITLE_UNREADABLE."""
    moment = generated_at or datetime.now(UTC)
    paths = repo_paths(repo_root)
    payload = {
        "registration_id": REGISTRATION_ID,
        "instrument": "strategy_book_slot_ranking_bench",
        "column": COLUMN,
        "generated_at": moment.isoformat(),
        "refresh_error": error,
    }
    if not apply:
        return
    dest = paths.data / STORE_NAME
    dest.parent.mkdir(parents=True, exist_ok=True)
    write_json(dest, payload, compact=False)


def load_store(repo_root: Path | None = None) -> tuple[dict[str, Any] | None, str | None]:
    path = repo_paths(repo_root).data / STORE_NAME
    if not path.is_file():
        return None, None
    try:
        payload = read_json(path)
    except (OSError, ValueError, TypeError) as exc:
        return None, str(exc)
    if not isinstance(payload, dict):
        return None, "slot-ranking bench store is not an object"
    return payload, None


def findings_from_store(
    store: dict[str, Any] | None,
    *,
    now: datetime | None = None,
    unreadable: str | None = None,
) -> list[dict[str, Any]]:
    moment = now or datetime.now(UTC)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)

    def _finding(severity: str, title: str, summary: str) -> dict[str, Any]:
        return {
            "severity": severity,
            "category": "research",
            "title": title,
            "summary": summary,
            "auto_fixable": False,
        }

    if unreadable:
        return [_finding("warn", TITLE_UNREADABLE, unreadable)]
    refresh_error = str(store.get("refresh_error") or "").strip() if store else ""
    if refresh_error:
        return [
            _finding(
                "warn",
                TITLE_UNREADABLE,
                f"Slot-ranking bench refresh failed: {refresh_error}",
            )
        ]
    if not store:
        return [
            _finding(
                "warn",
                TITLE_MISSING,
                f"docs/data/{STORE_NAME} is missing. "
                "The weekday forward workflow writes it after the book walk.",
            )
        ]
    slot = latest_forward_slot(moment)
    stamp = _parse_dt(store.get("generated_at"))
    if stamp is None or stamp < slot:
        return [
            _finding(
                "warn",
                TITLE_STALE,
                f"Slot-ranking bench store is older than the {slot.isoformat()} slot "
                f"(generated_at {store.get('generated_at')}).",
            )
        ]
    promo = store.get("bench_promotion") or {}
    counted = promo.get("counted") or promo.get("counted_mature") or 0
    diff = promo.get("mean_difference")
    diff_s = f"{float(diff):+.4g}" if diff is not None else "n/a"
    share = store.get("kept_share")
    share_s = f"{float(share):.0%}" if share is not None else "n/a"
    return [
        _finding(
            "info",
            TITLE_REFRESHED,
            f"{COLUMN}: kept {store.get('kept_entries')}/{store.get('primary_entries')} "
            f"primary entries (share {share_s}). "
            f"Bench counted mature {counted}/{BENCH_MIN_COUNTED}; "
            f"mean fair-cost lift vs all entries {diff_s}. "
            "Observe-only; primary fills unchanged.",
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
    parser = argparse.ArgumentParser(
        description="Slot-ranking bench challenger store (observe-only; does not steer fills)"
    )
    parser.add_argument("--repo-root", type=Path, default=Path())
    parser.add_argument("--apply", action="store_true", help="Write the instrument store")
    parser.add_argument("--as-of", help="Override generated_at (ISO-8601)")
    args = parser.parse_args(argv)
    moment = None
    if args.as_of:
        moment = datetime.fromisoformat(args.as_of.replace("Z", "+00:00"))
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
    summary = refresh_store(repo_root=args.repo_root, apply=args.apply, generated_at=moment)
    print(json.dumps(summary, indent=2, default=str))
    return 1 if summary.get("error") else 0


if __name__ == "__main__":
    raise SystemExit(main())
