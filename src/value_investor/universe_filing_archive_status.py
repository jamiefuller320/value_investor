"""Compact UI status for the universe filing archive pack lane (thin L521).

Derives a low-distraction Ops panel payload from the last pack run + bottleneck
review. Observe-only for eng-spray / deepen. The quiet-night streak raises
one documented ladder step (the next double past the static table). Issues at
the current ceiling block that raise — not N181 eng-spray.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from value_investor.storage import read_json, write_json
from value_investor.universe_filing_archive_stage import (
    DEFAULT_STAGE,
    MAX_DOCUMENTED_STAGE,
    QUIET_NIGHTS_REQUIRED,
    advance_stage_ladder,
    caps_for_stage,
    ceiling_issues_from_review,
    load_stage_ladder_state,
)

SCHEMA_VERSION = 1
DEFAULT_PACK_RUN_PATH = Path("docs/data/universe_filing_archive_pack_run.json")
DEFAULT_BOTTLENECK_PATH = Path("docs/data/universe_filing_archive_bottleneck_review.json")
DEFAULT_STATUS_PATH = Path("docs/data/universe_filing_archive_status.json")

# Fallback caps when pack_run / stage ladder are missing (stage-2 floor).
PILOT_CAPS = caps_for_stage(DEFAULT_STAGE)

WIDEN_CRITERIA = (
    f"{QUIET_NIGHTS_REQUIRED} quiet apply nights with "
    "capacity_isolation.isolation_ok=true "
    "and no shared 429/runner collision vs euro maintenance or spare sprints; "
    "auto-raise one documented ladder step (next double; tickers/bodies stay 2/1). "
    "Issues at the current ceiling block the raise. "
    "A safe heal snaps drifted caps back onto the rung and does not raise. "
    "Observe-only archive problems stay reported and block the raise. "
    f"Static table through stage {MAX_DOCUMENTED_STAGE}."
)

RUNBOOK = "docs/ops/universe-filing-archive-pack.md"


def _as_dict(raw: Any) -> dict[str, Any]:
    return raw if isinstance(raw, dict) else {}


def _as_list(raw: Any) -> list[Any]:
    return raw if isinstance(raw, list) else []


def _safe_read(path: Path) -> dict[str, Any]:
    path = Path(path)
    if not path.exists():
        return {}
    try:
        payload = read_json(path)
    except (OSError, ValueError, TypeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _parse_dt(raw: Any) -> datetime | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _hours_since(as_of: datetime | None, *, now: datetime) -> float | None:
    if as_of is None:
        return None
    return round(max(0.0, (now - as_of).total_seconds() / 3600.0), 2)


def _outcome_badge(outcome: str, *, dry_run: bool, errors: list[Any]) -> str:
    key = str(outcome or "").strip().lower()
    if key == "error" or errors:
        return "fail"
    if key in {"suspend", "quiet_only"}:
        return "warn"
    if key in {"apply_complete", "dry_complete"}:
        return "ok"
    if dry_run:
        return "ok"
    return "warn" if key else "missing"


def _next_widen_step(
    *,
    outcome: str,
    dry_run: bool,
    isolation: dict[str, Any],
    gate: dict[str, Any],
    errors: list[Any],
    caps: dict[str, Any],
    stage_ladder: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return next-widen guidance from gate + committed quiet-night streak."""
    ladder = stage_ladder if isinstance(stage_ladder, dict) else {}
    max_units = caps.get("max_units", PILOT_CAPS["max_units"])
    max_fetches = caps.get("max_http_fetches", PILOT_CAPS["max_http_fetches"])
    caps_label = f"max_units={max_units}, max_http_fetches={max_fetches}"
    streak = int(ladder.get("quiet_isolation_ok_streak") or 0)
    required = int(ladder.get("required_streak") or QUIET_NIGHTS_REQUIRED)
    stage = ladder.get("current_stage")
    stage_bit = f" stage {stage}" if stage is not None else ""

    key = str(outcome or "").strip().lower()
    pressure = list(gate.get("focus_pressure_reasons") or [])
    isolation_ok = isolation.get("isolation_ok")
    shared = bool(isolation.get("shared_critical_path"))
    fourth = bool(isolation.get("fourth_equal_sprint_stream"))

    if ladder.get("promoted"):
        to_caps = _as_dict(_as_dict(ladder.get("last_auto_widen")).get("to_caps")) or caps
        return {
            "id": "auto_widened",
            "label": f"Auto-widened to stage {ladder.get('current_stage')}",
            "detail": (
                f"Quiet streak met; promoted to{stage_bit} "
                f"(max_units={to_caps.get('max_units', max_units)}, "
                f"max_http_fetches={to_caps.get('max_http_fetches', max_fetches)}). "
                "Streak reset. The next raise is one documented double after "
                f"{required} clean nights. Issues at that ceiling block it."
            ),
            "current_caps": caps,
            "widen_criteria": WIDEN_CRITERIA,
            "stage_ladder": {
                "current_stage": ladder.get("current_stage"),
                "streak": 0,
                "required": required,
            },
        }

    if key in {"suspend", "quiet_only"} or gate.get("allowed") is False:
        reason = ", ".join(str(r) for r in pressure) if pressure else key or "gate_block"
        return {
            "id": "wait_gate",
            "label": "Hold widen — wait for archive_lane_gate allow",
            "detail": (
                f"Last outcome={key or 'unknown'} ({reason}). "
                f"Streak reset. Keep{stage_bit} {caps_label} until quiet allow nights resume."
            ),
            "current_caps": caps,
            "widen_criteria": WIDEN_CRITERIA,
            "stage_ladder": {
                "current_stage": stage,
                "streak": 0,
                "required": required,
            },
        }

    if errors or key == "error":
        first = str(errors[0]) if errors else "see bottleneck review"
        return {
            "id": "fix_failures",
            "label": "Hold widen — fix last-run failures first",
            "detail": (
                f"Errors on last pass (first={first[:160]}). "
                f"Streak reset. Keep{stage_bit} {caps_label}."
            ),
            "current_caps": caps,
            "widen_criteria": WIDEN_CRITERIA,
            "stage_ladder": {
                "current_stage": stage,
                "streak": 0,
                "required": required,
            },
        }

    if shared or fourth or isolation_ok is False:
        return {
            "id": "hold_isolation",
            "label": "Hold widen — capacity isolation not clean",
            "detail": (
                f"isolation_ok={isolation_ok}, shared_critical_path={shared}, "
                f"fourth_equal_sprint_stream={fourth}. Streak reset. "
                f"Keep{stage_bit} {caps_label}."
            ),
            "current_caps": caps,
            "widen_criteria": WIDEN_CRITERIA,
            "stage_ladder": {
                "current_stage": stage,
                "streak": 0,
                "required": required,
            },
        }

    if dry_run or key == "dry_complete":
        return {
            "id": "need_apply_nights",
            "label": "Next: quiet --apply nights (still hold scale)",
            "detail": (
                "Last pass was dry/plan-only. Cron should run thin --apply; "
                f"accumulate {required} isolation_ok apply nights before auto-promote "
                f"from{stage_bit} {caps_label}."
            ),
            "current_caps": caps,
            "widen_criteria": WIDEN_CRITERIA,
            "stage_ladder": {
                "current_stage": stage,
                "streak": streak,
                "required": required,
            },
        }

    if str(ladder.get("last_verdict") or "") == "hold":
        held = _as_list(ladder.get("ceiling_issues"))
        first = ""
        for item in held:
            if isinstance(item, dict) and item.get("summary"):
                first = str(item.get("summary"))
                break
        return {
            "id": "ceiling_issue",
            "label": "Hold ceiling — issue at the current rung",
            "detail": (
                f"Keep{stage_bit} {caps_label}. Streak held at {streak}/{required}. "
                "A safe heal snaps drifted caps back onto the rung and does not raise. "
                "Observe-only problems stay reported and block the raise. "
                + (f"First issue: {first[:180]}." if first else "")
            ),
            "current_caps": caps,
            "widen_criteria": WIDEN_CRITERIA,
            "stage_ladder": {
                "current_stage": stage,
                "streak": streak,
                "required": required,
                "raise_blocked": True,
            },
        }

    if ladder.get("at_ceiling") and not ladder.get("next_stage"):
        return {
            "id": "at_max_stage",
            "label": f"Ceiling extension guard (stage {stage})",
            "detail": (
                f"Keep{stage_bit} {caps_label}. Stored stage is at the corruption "
                "guard. The quiet-night rule adds one double at a time and will "
                "not jump further from this stage number."
            ),
            "current_caps": caps,
            "widen_criteria": WIDEN_CRITERIA,
            "stage_ladder": {
                "current_stage": stage,
                "streak": streak,
                "required": required,
                "at_ceiling": True,
            },
        }

    if isolation_ok is True and not dry_run:
        next_caps = _as_dict(ladder.get("next_stage_caps"))
        next_label = (
            f"stage {ladder.get('next_stage')} "
            f"(max_units={next_caps.get('max_units')}, "
            f"max_http_fetches={next_caps.get('max_http_fetches')})"
            if next_caps
            else "next documented stage"
        )
        return {
            "id": "accumulate_quiet_nights",
            "label": (
                f"Next auto-widen: {streak}/{required} quiet isolation_ok nights "
                f"toward {next_label}"
            ),
            "detail": (
                f"Last apply looked isolated. Keep{stage_bit} {caps_label}; "
                f"auto-promote after {required} clean nights "
                f"(streak {streak}/{required}). Fail-closed reset on suspend/"
                "isolation/shared-path."
            ),
            "current_caps": caps,
            "widen_criteria": WIDEN_CRITERIA,
            "stage_ladder": {
                "current_stage": stage,
                "streak": streak,
                "required": required,
                "next_stage": ladder.get("next_stage"),
            },
        }

    return {
        "id": "observe",
        "label": "Observe — hold current stage caps",
        "detail": f"Keep{stage_bit} {caps_label}. {WIDEN_CRITERIA}.",
        "current_caps": caps,
        "widen_criteria": WIDEN_CRITERIA,
        "stage_ladder": {
            "current_stage": stage,
            "streak": streak,
            "required": required,
        },
    }


def _ceiling_view(stage_ladder: dict[str, Any], caps: dict[str, Any]) -> dict[str, Any]:
    ladder = stage_ladder if isinstance(stage_ladder, dict) else {}
    nxt = _as_dict(ladder.get("next_stage_caps"))
    return {
        "stage": ladder.get("current_stage"),
        "name": ladder.get("stage_name"),
        "max_units": caps.get("max_units"),
        "max_http_fetches": caps.get("max_http_fetches"),
        "max_tickers_per_unit": caps.get("max_tickers_per_unit"),
        "max_bodies_per_ticker": caps.get("max_bodies_per_ticker"),
        "quiet_streak": ladder.get("quiet_isolation_ok_streak"),
        "required_streak": ladder.get("required_streak"),
        "next_stage": ladder.get("next_stage"),
        "next_max_units": nxt.get("max_units"),
        "next_max_http_fetches": nxt.get("max_http_fetches"),
        "raise_blocked": bool(ladder.get("raise_blocked")),
        "static_ceiling_stage": MAX_DOCUMENTED_STAGE,
        "page": "#automation/archive",
    }


def _off_ladder_run_issue(run: dict[str, Any], expected: dict[str, Any]) -> dict[str, Any] | None:
    """Heal record when a run used caps that are not the committed rung."""
    if not expected:
        return None
    assemble = _as_dict(run.get("assemble_caps"))
    units = run.get("max_units")
    fetches = assemble.get("max_http_fetches")
    if fetches is None:
        fetches = run.get("max_http_fetches")
    drifted = False
    try:
        if units is not None and int(units) != int(expected["max_units"]):
            drifted = True
        if fetches is not None and int(fetches) != int(expected["max_http_fetches"]):
            drifted = True
    except (TypeError, ValueError):
        drifted = True
    if not drifted:
        return None
    return {
        "id": "off_ladder_run_caps",
        "lane": "heal",
        "severity": "info",
        "auto_fixable": True,
        "summary": (
            f"Last run caps units={units} fetches={fetches} are not the documented rung "
            f"{expected.get('max_units')}/{expected.get('max_http_fetches')}. "
            "Ceiling stays on the ladder; this night does not raise."
        ),
    }


def build_universe_filing_archive_status(
    *,
    pack_run: dict[str, Any] | None = None,
    bottleneck: dict[str, Any] | None = None,
    pack_run_path: Path = DEFAULT_PACK_RUN_PATH,
    bottleneck_path: Path = DEFAULT_BOTTLENECK_PATH,
    status_path: Path = DEFAULT_STATUS_PATH,
    prior_status: dict[str, Any] | None = None,
    now: datetime | None = None,
    advance_ladder: bool = True,
) -> dict[str, Any]:
    """Assemble compact Ops status from last pack run + bottleneck review."""
    clock = now or datetime.now(UTC)
    if clock.tzinfo is None:
        clock = clock.replace(tzinfo=UTC)
    else:
        clock = clock.astimezone(UTC)

    run = _as_dict(pack_run if pack_run is not None else _safe_read(Path(pack_run_path)))
    review = _as_dict(bottleneck if bottleneck is not None else _safe_read(Path(bottleneck_path)))
    prior = prior_status if prior_status is not None else _safe_read(Path(status_path))

    present = bool(run)
    generated_at = _parse_dt(run.get("generated_at"))
    outcome = str(run.get("outcome") or "")
    dry_run = bool(run.get("dry_run", True)) if present else True
    gate = _as_dict(run.get("gate"))
    isolation = _as_dict(run.get("capacity_isolation") or review.get("capacity_isolation"))
    errors = [str(e) for e in _as_list(review.get("errors"))]
    if not errors and outcome == "error":
        errors = ["pack_run outcome=error"]

    ceiling_issues = ceiling_issues_from_review(review, now=clock)
    if present and not dry_run:
        committed = load_stage_ladder_state(status=prior)
        off_ladder = _off_ladder_run_issue(run, _as_dict(committed.get("current_caps")))
        if off_ladder is not None:
            ceiling_issues.append(off_ladder)

    if present and advance_ladder:
        stage_ladder = advance_stage_ladder(
            prior,
            outcome=outcome,
            dry_run=dry_run,
            isolation=isolation,
            errors=errors,
            fourth_equal_sprint_stream=(
                run.get("fourth_equal_sprint_stream")
                if run.get("fourth_equal_sprint_stream") is not None
                else isolation.get("fourth_equal_sprint_stream")
            ),
            run_id=str(run.get("run_id") or "") or None,
            now=clock,
            ceiling_issues=ceiling_issues,
        )
    else:
        stage_ladder = load_stage_ladder_state(status=prior, pack_run=run or None)

    caps = dict(stage_ladder.get("current_caps") or PILOT_CAPS)

    clash_flags = {
        "isolation_ok": isolation.get("isolation_ok"),
        "shared_critical_path": bool(isolation.get("shared_critical_path")) if isolation else None,
        "fourth_equal_sprint_stream": bool(
            run.get("fourth_equal_sprint_stream")
            if run.get("fourth_equal_sprint_stream") is not None
            else isolation.get("fourth_equal_sprint_stream")
        )
        if present
        else None,
        "preemptible": bool(run.get("preemptible", True)) if present else None,
        "focus_pressure": bool(_as_list(gate.get("focus_pressure_reasons"))),
        "gate_decision": gate.get("decision"),
        "in_quiet_window": gate.get("in_quiet_window"),
    }

    next_widen = _next_widen_step(
        outcome=outcome,
        dry_run=dry_run,
        isolation=isolation,
        gate=gate,
        errors=errors,
        caps=caps,
        stage_ladder=stage_ladder,
    )

    badge = _outcome_badge(outcome, dry_run=dry_run, errors=errors) if present else "missing"
    throughput = _as_dict(review.get("throughput"))

    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": clock.isoformat(),
        "id": "universe_filing_archive_pack",
        "title": "Cold-store archive pack",
        "observe_only": True,
        "auto_fixable": False,
        "present": present,
        "runbook": RUNBOOK,
        "last_run": {
            "at": run.get("generated_at"),
            "hours_since": _hours_since(generated_at, now=clock),
            "run_id": run.get("run_id"),
            "outcome": outcome or None,
            "dry_run": dry_run if present else None,
            "mode": ("dry" if dry_run else "apply") if present else None,
            "badge": badge,
            "pack_order": run.get("pack_order"),
            "units_attempted": run.get("units_attempted", throughput.get("units_attempted")),
            "units_completed": run.get("units_completed", throughput.get("units_completed")),
            "objects_written": run.get("objects_written", throughput.get("objects_written")),
            "plan_unit_count": run.get("plan_unit_count"),
            "unit_status_counts": (
                _as_dict(run.get("unit_status_counts"))
                or _as_dict(review.get("unit_status_counts"))
                or None
            ),
            "errors": errors[:5],
            "error_count": len(errors),
            "dominant_stage": (_as_dict(review.get("dominant_stage")).get("id")),
            "bottleneck_count": len(_as_list(review.get("bottlenecks"))),
        },
        "capacity_isolation": isolation or None,
        "clash_flags": clash_flags,
        "current_caps": caps,
        "ceiling": _ceiling_view(stage_ladder, caps),
        "issues": _as_list(stage_ladder.get("ceiling_issues")),
        "fixes_applied": _as_list(stage_ladder.get("fixes_applied")),
        "stage_ladder": stage_ladder,
        "next_widen_step": next_widen,
        "note": (
            "Thin Ops status from last pack_run + bottleneck review. "
            f"Quiet-night auto-raise one documented step "
            f"(static table through stage {MAX_DOCUMENTED_STAGE}, then the next double). "
            "Issues at the current ceiling block the raise. "
            "No eng-spray / fourth sprint (N180/N181)."
            if present
            else "No pack_run artifact yet — nightly 22:00 UTC workflow writes it."
        ),
    }


def write_universe_filing_archive_status(
    *,
    pack_run: dict[str, Any] | None = None,
    bottleneck: dict[str, Any] | None = None,
    pack_run_path: Path = DEFAULT_PACK_RUN_PATH,
    bottleneck_path: Path = DEFAULT_BOTTLENECK_PATH,
    status_path: Path = DEFAULT_STATUS_PATH,
    prior_status: dict[str, Any] | None = None,
    now: datetime | None = None,
    advance_ladder: bool = True,
) -> dict[str, Any]:
    """Persist ``universe_filing_archive_status.json`` and return the payload."""
    payload = build_universe_filing_archive_status(
        pack_run=pack_run,
        bottleneck=bottleneck,
        pack_run_path=pack_run_path,
        bottleneck_path=bottleneck_path,
        status_path=status_path,
        prior_status=prior_status,
        now=now,
        advance_ladder=advance_ladder,
    )
    write_json(Path(status_path), payload)
    return payload


__all__ = [
    "DEFAULT_BOTTLENECK_PATH",
    "DEFAULT_PACK_RUN_PATH",
    "DEFAULT_STATUS_PATH",
    "PILOT_CAPS",
    "WIDEN_CRITERIA",
    "build_universe_filing_archive_status",
    "write_universe_filing_archive_status",
]
