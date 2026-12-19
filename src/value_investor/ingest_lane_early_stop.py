"""Early stop when an ingest lane's backlog is empty or gains nothing."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from value_investor.library_ingest_scheduler import improved_count
from value_investor.storage import read_json, write_json

DEFAULT_IDLE_STREAK_LIMIT = 3
DEFAULT_LANE_RUN_PATH = Path("docs/data/library/ingest_lane_last_run.json")

EMPTY_BACKLOG_REASONS = frozenset(
    {
        "maintenance_idle",
        "backlog_idle",
        "no_gaps",
        "empty_strand",
        "no_handoff",
        "catalogue_covered",
        "rolling_budget_spent",
        "no_catalogue",
        "already_finished",
    }
)

_CATALOGUE_SCREEN_GAIN_KEYS = ("handoff_saved",)


def idle_streak_limit() -> int:
    raw = os.environ.get("INGEST_EARLY_STOP_IDLE_STREAK", str(DEFAULT_IDLE_STREAK_LIMIT))
    try:
        return max(1, int(raw))
    except (TypeError, ValueError):
        return DEFAULT_IDLE_STREAK_LIMIT


def slice_improved_count(payload: dict[str, Any]) -> int | None:
    """Bodies/fields improved on this pass, when the payload reports it."""
    if "improved" in payload:
        return improved_count(payload.get("improved"))
    loop = payload.get("loop")
    if isinstance(loop, dict) and "improved" in loop:
        return improved_count(loop.get("improved"))
    ingest = payload.get("ingest")
    if isinstance(ingest, dict) and isinstance(ingest.get("filings_summary"), dict):
        summary = ingest["filings_summary"]
        if "with_body" in summary:
            try:
                return int(summary.get("with_body") or 0)
            except (TypeError, ValueError):
                return 0
    return None


def slice_gained(payload: dict[str, Any]) -> bool:
    """Conservative: unknown signals count as gained (do not advance idle streak)."""
    if str(payload.get("action") or "") != "ran":
        return False
    for key in _CATALOGUE_SCREEN_GAIN_KEYS:
        if payload.get(key):
            return True
    if payload.get("filing_parity"):
        return True
    move_on = str(payload.get("move_on") or "")
    if move_on == "nothing_improves":
        return False
    improved = slice_improved_count(payload)
    if improved is not None:
        return improved > 0
    return True


def empty_backlog(payload: dict[str, Any]) -> bool:
    return (
        str(payload.get("action") or "") == "idle"
        and str(payload.get("reason") or "") in EMPTY_BACKLOG_REASONS
    )


def catalogue_explore_gained(payload: dict[str, Any]) -> bool:
    """Catalogue screen: handoff queue growth is the filing-path signal."""
    if str(payload.get("action") or "") != "ran":
        return False
    if payload.get("handoff_saved"):
        return True
    return False


def catalogue_handoff_gained(payload: dict[str, Any]) -> bool:
    if str(payload.get("action") or "") != "ran":
        return False
    improved = slice_improved_count(payload)
    if improved is not None:
        return improved > 0
    ingest = payload.get("ingest")
    if isinstance(ingest, dict) and ingest.get("error"):
        return False
    return False


def record_hunt_slice(state: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any] | None:
    """Update run counters; return early_stop when this run should end."""
    limit = idle_streak_limit()
    names = int(state.get("run_names_processed") or 0)
    streak = int(state.get("run_idle_streak") or 0)

    if empty_backlog(payload):
        state["run_last_early_stop"] = {
            "reason": "empty_backlog",
            "names_processed": names,
            "idle_streak": streak,
            "detail": str(payload.get("reason") or ""),
        }
        state.pop("early_stop", None)
        return None

    if str(payload.get("action") or "") == "ran":
        names += 1
        state["run_names_processed"] = names
        if slice_gained(payload):
            streak = 0
        else:
            streak += 1
        state["run_idle_streak"] = streak
        if streak >= limit:
            early = {
                "reason": "idle_streak",
                "names_processed": names,
                "idle_streak": streak,
            }
            state["early_stop"] = early
            return early
    return None


def hunt_should_stop(state: dict[str, Any]) -> dict[str, Any] | None:
    raw = state.get("early_stop")
    return raw if isinstance(raw, dict) and raw.get("reason") else None


def hunt_run_early_stop(state: dict[str, Any]) -> dict[str, Any] | None:
    """Latched idle-streak stop or the last natural empty-backlog idle."""
    stop = hunt_should_stop(state)
    if stop is not None:
        return stop
    raw = state.get("run_last_early_stop")
    return raw if isinstance(raw, dict) and raw.get("reason") else None


def idle_payload_from_early_stop(
    state: dict[str, Any], early_stop: dict[str, Any], *, lane: str
) -> dict[str, Any]:
    return {
        "action": "idle",
        "reason": "early_stop",
        "lane": lane,
        "early_stop": early_stop,
        "run_names_processed": int(state.get("run_names_processed") or 0),
        "run_idle_streak": int(state.get("run_idle_streak") or 0),
    }


def record_catalogue_slice(
    state: dict[str, Any],
    payload: dict[str, Any],
    *,
    mode: str,
) -> dict[str, Any] | None:
    limit = idle_streak_limit()
    names = int(state.get("run_names_processed") or 0)
    streak = int(state.get("run_idle_streak") or 0)

    if empty_backlog(payload):
        state["run_last_early_stop"] = {
            "reason": "empty_backlog",
            "names_processed": names,
            "idle_streak": streak,
            "detail": str(payload.get("reason") or ""),
            "lane": f"catalogue_{mode}",
        }
        state.pop("early_stop", None)
        return None

    if str(payload.get("action") or "") != "ran":
        return None

    names += 1
    state["run_names_processed"] = names
    gained = (
        catalogue_handoff_gained(payload)
        if mode == "handoff"
        else catalogue_explore_gained(payload)
    )
    if gained:
        streak = 0
    else:
        streak += 1
    state["run_idle_streak"] = streak
    if streak >= limit:
        early = {
            "reason": "idle_streak",
            "names_processed": names,
            "idle_streak": streak,
            "lane": f"catalogue_{mode}",
        }
        state["early_stop"] = early
        return early
    return None


def catalogue_should_stop(state: dict[str, Any]) -> bool:
    return hunt_should_stop(state) is not None


def write_lane_run_summary(
    *,
    lane: str,
    early_stop: dict[str, Any] | None,
    names_processed: int,
    path: Path = DEFAULT_LANE_RUN_PATH,
) -> None:
    """Persist last lane stop for ops dashboards (observe-only)."""
    row = {
        "schema_version": 1,
        "updated_at": datetime.now(UTC).isoformat(),
        "lane": lane,
        "names_processed": int(names_processed),
        "early_stop": early_stop,
    }
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        payload = read_json(path)
    except (OSError, ValueError, TypeError):
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    by_lane = payload.get("by_lane")
    if not isinstance(by_lane, dict):
        by_lane = {}
    by_lane[str(lane)] = row
    payload["by_lane"] = by_lane
    payload["updated_at"] = row["updated_at"]
    write_json(path, payload, compact=False)
