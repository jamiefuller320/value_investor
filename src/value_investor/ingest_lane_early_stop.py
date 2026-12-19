"""Early stop when an ingest lane's backlog is empty or gains nothing."""

from __future__ import annotations

import math
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from value_investor.library_ingest_scheduler import MOVE_ON_NOTHING_IMPROVES, improved_count
from value_investor.storage import read_json, write_json

DEFAULT_LANE_RUN_PATH = Path("docs/data/library/ingest_lane_last_run.json")
_FALSE_STOP_TARGET = 0.05
_STREAK_FLOOR = 10
_STREAK_FALLBACK = 25

# Measured from committed logs (2026-12-19). K is the smallest integer ≥ floor with
# N * p * (1-p)^K < 0.05 (union-bound false-stop risk within one run).
LANE_CALIBRATION: dict[str, dict[str, float | int]] = {
    "maintenance": {
        "N": 199,
        "p": 0.1982,
        "K": 31,
        "source": "docs/data/library/maintenance_capacity.json target_count_total (mean); "
        "p from docs/data/library/euro_ingest_health_log.json improved/targets (recent)",
    },
    "sprint": {
        "N": 24,
        "p": 0.7605,
        "K": 10,
        "source": "N=workflow max_targets; p from markets/sp500/ingest_health_log.json",
    },
    "sprint_2": {
        "N": 24,
        "p": 0.8916,
        "K": 10,
        "source": "N=workflow max_targets; p from markets/nasdaq100/ingest_health_log.json (stream-2 proxy)",
    },
    "catalogue_handoff": {
        "N": 24,
        "p": 0.6931,
        "K": 10,
        "source": "N=handoff budget; p from catalogue_explorer.json done handoffs "
        "(ingest_no_improve_passes==0)",
    },
}

LANE_DEFAULT_K: dict[str, int] = {lane: int(row["K"]) for lane, row in LANE_CALIBRATION.items()}


def calibrated_idle_streak_limit(
    lane: str,
    *,
    false_stop_target: float = _FALSE_STOP_TARGET,
    floor: int = _STREAK_FLOOR,
    fallback: int = _STREAK_FALLBACK,
) -> int:
    """K from calibration table, env override, or recompute from stored N/p."""
    env_key = f"INGEST_EARLY_STOP_IDLE_STREAK_{lane.upper()}"
    if env_key in os.environ:
        try:
            return max(1, int(os.environ[env_key]))
        except (TypeError, ValueError):
            pass
    if "INGEST_EARLY_STOP_IDLE_STREAK" in os.environ:
        try:
            return max(1, int(os.environ["INGEST_EARLY_STOP_IDLE_STREAK"]))
        except (TypeError, ValueError):
            pass
    row = LANE_CALIBRATION.get(lane)
    if row:
        return int(row["K"])
    return fallback


def compute_idle_streak_k(
    N: float,
    p: float,
    *,
    false_stop_target: float = _FALSE_STOP_TARGET,
    floor: int = _STREAK_FLOOR,
    fallback: int = _STREAK_FALLBACK,
) -> int:
    """Smallest K≥floor with N * p * (1-p)^K below false_stop_target."""
    if N <= 0 or p <= 0 or p >= 1:
        return fallback
    for k in range(floor, 500):
        if N * p * ((1.0 - p) ** k) < false_stop_target:
            return k
    return fallback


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


def explicit_non_gain(payload: dict[str, Any]) -> bool:
    """True only when the slice explicitly reports zero improvement."""
    if str(payload.get("action") or "") != "ran":
        return False
    move_on = str(payload.get("move_on") or "")
    if move_on == MOVE_ON_NOTHING_IMPROVES:
        return True
    if "improved" not in payload:
        loop = payload.get("loop")
        if not (isinstance(loop, dict) and "improved" in loop):
            return False
    improved = slice_improved_count(payload)
    return improved is not None and improved <= 0


def pass_improves_nothing(payload: dict[str, Any]) -> bool:
    return str(payload.get("action") or "") == "ran" and str(
        payload.get("move_on") or ""
    ) == MOVE_ON_NOTHING_IMPROVES


def empty_backlog(payload: dict[str, Any]) -> bool:
    return (
        str(payload.get("action") or "") == "idle"
        and str(payload.get("reason") or "") in EMPTY_BACKLOG_REASONS
    )


def catalogue_handoff_gained(payload: dict[str, Any]) -> bool:
    if str(payload.get("action") or "") != "ran":
        return False
    ingest = payload.get("ingest")
    if isinstance(ingest, dict) and ingest.get("error"):
        return False
    improved = slice_improved_count(payload)
    if improved is not None:
        return improved > 0
    return True


def _latch_early_stop(
    state: dict[str, Any],
    *,
    reason: str,
    names: int,
    streak: int,
    lane: str | None = None,
    detail: str | None = None,
) -> dict[str, Any]:
    early: dict[str, Any] = {
        "reason": reason,
        "names_processed": names,
        "idle_streak": streak,
    }
    if lane:
        early["lane"] = lane
    if detail:
        early["detail"] = detail
    state["early_stop"] = early
    return early


def record_hunt_slice(
    state: dict[str, Any], payload: dict[str, Any], *, lane: str
) -> dict[str, Any] | None:
    """Update run counters; return early_stop when this run should end."""
    limit = calibrated_idle_streak_limit(lane)
    names = int(state.get("run_names_processed") or 0)
    streak = int(state.get("run_idle_streak") or 0)

    if empty_backlog(payload):
        state["run_last_early_stop"] = {
            "reason": "empty_backlog",
            "names_processed": names,
            "idle_streak": streak,
            "detail": str(payload.get("reason") or ""),
            "lane": lane,
        }
        state.pop("early_stop", None)
        return None

    if pass_improves_nothing(payload):
        names += 1
        state["run_names_processed"] = names
        return _latch_early_stop(
            state,
            reason="nothing_improves",
            names=names,
            streak=streak,
            lane=lane,
        )

    if str(payload.get("action") or "") == "ran":
        names += 1
        state["run_names_processed"] = names
        if explicit_non_gain(payload):
            streak += 1
            state["run_idle_streak"] = streak
        else:
            streak = 0
            state["run_idle_streak"] = 0
        if streak >= limit:
            return _latch_early_stop(
                state,
                reason="idle_streak",
                names=names,
                streak=streak,
                lane=lane,
            )
    return None


def hunt_should_stop(state: dict[str, Any]) -> dict[str, Any] | None:
    raw = state.get("early_stop")
    return raw if isinstance(raw, dict) and raw.get("reason") else None


def hunt_run_early_stop(state: dict[str, Any]) -> dict[str, Any] | None:
    """Latched stop or the last natural empty-backlog idle."""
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
    lane = "catalogue_handoff" if mode == "handoff" else "catalogue_screen"
    names = int(state.get("run_names_processed") or 0)
    streak = int(state.get("run_idle_streak") or 0)

    if empty_backlog(payload):
        state["run_last_early_stop"] = {
            "reason": "empty_backlog",
            "names_processed": names,
            "idle_streak": streak,
            "detail": str(payload.get("reason") or ""),
            "lane": lane,
        }
        state.pop("early_stop", None)
        return None

    if mode == "screen":
        if str(payload.get("action") or "") == "ran":
            state["run_names_processed"] = names + 1
        return None

    limit = calibrated_idle_streak_limit("catalogue_handoff")
    if str(payload.get("action") or "") != "ran":
        return None

    names += 1
    state["run_names_processed"] = names
    imp = slice_improved_count(payload)
    if catalogue_handoff_gained(payload):
        streak = 0
    elif imp is not None and imp <= 0:
        streak += 1
    else:
        streak = 0
    state["run_idle_streak"] = streak
    if streak >= limit:
        return _latch_early_stop(
            state,
            reason="idle_streak",
            names=names,
            streak=streak,
            lane=lane,
        )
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


def false_stop_check(N: float, p: float, K: int) -> float:
    """Return N * p * (1-p)^K for runbook arithmetic."""
    if p <= 0 or p >= 1:
        return math.nan
    return float(N) * float(p) * ((1.0 - float(p)) ** int(K))