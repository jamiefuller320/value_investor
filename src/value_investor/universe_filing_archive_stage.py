"""Documented cold-store archive pack stage ladder + quiet-night auto-widen.

Extends the runbook stage table (pilot → thin → moderate → thick → broad → wide)
with a committed quiet ``isolation_ok`` streak. After ``QUIET_NIGHTS_REQUIRED``
clean apply nights, promote **one** documented step. The static table ends at
stage 5 (64/256). A further clean streak at that ceiling raises by the next
double (tickers/bodies stay 2/1). That is the only raise — not an ad-hoc cap.

Issues at the current ceiling block the raise. A drifted cap snaps back onto
the documented rung (safe heal) and does not raise. Observe-only archive
problems stay reported and also block the raise. Isolation / suspend /
shared-path failures still fail-closed and reset the streak. No eng-spray.

Persisted on ``universe_filing_archive_status.json`` → ``stage_ladder``.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from value_investor.storage import read_json

SCHEMA_VERSION = 1

# Static ladder. Past the last row, a clean streak appends the next double.
ARCHIVE_STAGE_LADDER: tuple[dict[str, Any], ...] = (
    {
        "stage": 0,
        "name": "pilot",
        "max_units": 2,
        "max_http_fetches": 8,
        "max_tickers_per_unit": 2,
        "max_bodies_per_ticker": 1,
    },
    {
        "stage": 1,
        "name": "thin",
        "max_units": 4,
        "max_http_fetches": 16,
        "max_tickers_per_unit": 2,
        "max_bodies_per_ticker": 1,
    },
    {
        "stage": 2,
        "name": "moderate",
        "max_units": 8,
        "max_http_fetches": 32,
        "max_tickers_per_unit": 2,
        "max_bodies_per_ticker": 1,
    },
    {
        "stage": 3,
        "name": "thick",
        "max_units": 16,
        "max_http_fetches": 64,
        "max_tickers_per_unit": 2,
        "max_bodies_per_ticker": 1,
    },
    {
        "stage": 4,
        "name": "broad",
        "max_units": 32,
        "max_http_fetches": 128,
        "max_tickers_per_unit": 2,
        "max_bodies_per_ticker": 1,
    },
    {
        "stage": 5,
        "name": "wide",
        "max_units": 64,
        "max_http_fetches": 256,
        "max_tickers_per_unit": 2,
        "max_bodies_per_ticker": 1,
    },
)

MAX_DOCUMENTED_STAGE = 5
# Fail-closed bound on a corrupt stored stage. The quiet-night rule still
# adds only one double per clean streak; this is not a volume ceiling.
MAX_EXTENSION_STEPS = 24
# Default pace / post-stage-2 runbook: 5 quiet isolation_ok apply nights.
QUIET_NIGHTS_REQUIRED = 5
# Shipped floor after #1351 (stage-2 moderate quiet).
DEFAULT_STAGE = 2

FINDING_TITLE_AUTO_WIDEN = "Cold-store archive pack auto-widened"
FINDING_TITLE_AT_CEILING = "Cold-store archive pack at max documented stage"
FINDING_TITLE_CEILING_HELD = "Cold-store archive ceiling raise held"
FINDING_TITLE_CEILING_HEALED = "Cold-store archive ceiling issue healed"
_CAP_KEYS = (
    "max_units",
    "max_http_fetches",
    "max_tickers_per_unit",
    "max_bodies_per_ticker",
)
_FIXES_KEPT = 8
# Ops-monitor surfaces a recent promote for one quiet cycle (~36h like bottleneck stale).
AUTO_WIDEN_FINDING_HOURS = 36.0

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
    text = str(raw or "").strip()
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


def _stage_limit() -> int:
    return MAX_DOCUMENTED_STAGE + MAX_EXTENSION_STEPS


def _clamp_stage(stage: int) -> int:
    return max(0, min(int(stage), _stage_limit()))


def stage_row(stage: int) -> dict[str, Any]:
    """Return the ladder row for ``stage``.

    Rows through ``MAX_DOCUMENTED_STAGE`` are the static table. Later rows are
    the next double of the row below (tickers/bodies stay 2/1). A stage past
    the corruption guard clamps to that guard.
    """
    sid = _clamp_stage(stage)
    if sid <= MAX_DOCUMENTED_STAGE:
        for row in ARCHIVE_STAGE_LADDER:
            if int(row["stage"]) == sid:
                return dict(row)
        return dict(ARCHIVE_STAGE_LADDER[DEFAULT_STAGE])
    base = dict(ARCHIVE_STAGE_LADDER[MAX_DOCUMENTED_STAGE])
    steps = sid - MAX_DOCUMENTED_STAGE
    return {
        "stage": sid,
        "name": f"extend-{sid}",
        "max_units": int(base["max_units"]) * (2**steps),
        "max_http_fetches": int(base["max_http_fetches"]) * (2**steps),
        "max_tickers_per_unit": int(base["max_tickers_per_unit"]),
        "max_bodies_per_ticker": int(base["max_bodies_per_ticker"]),
        "extended": True,
    }


def caps_for_stage(stage: int) -> dict[str, int]:
    row = stage_row(stage)
    return {
        "max_units": int(row["max_units"]),
        "max_http_fetches": int(row["max_http_fetches"]),
        "max_tickers_per_unit": int(row["max_tickers_per_unit"]),
        "max_bodies_per_ticker": int(row["max_bodies_per_ticker"]),
    }


def infer_stage_from_caps(
    *,
    max_units: Any = None,
    max_http_fetches: Any = None,
) -> int | None:
    """Match caps to a documented stage, or None if they do not fit the ladder."""
    try:
        units = int(max_units) if max_units is not None else None
        fetches = int(max_http_fetches) if max_http_fetches is not None else None
    except (TypeError, ValueError):
        return None
    if units is None and fetches is None:
        return None
    for row in ARCHIVE_STAGE_LADDER:
        u_ok = units is None or int(row["max_units"]) == units
        f_ok = fetches is None or int(row["max_http_fetches"]) == fetches
        if u_ok and f_ok:
            return int(row["stage"])
    if units is None or fetches is None:
        return None
    top = ARCHIVE_STAGE_LADDER[MAX_DOCUMENTED_STAGE]
    base_units = int(top["max_units"])
    base_fetches = int(top["max_http_fetches"])
    if units < base_units or fetches < base_fetches:
        return None
    if units % base_units != 0 or fetches % base_fetches != 0:
        return None
    unit_ratio = units // base_units
    fetch_ratio = fetches // base_fetches
    if unit_ratio != fetch_ratio or unit_ratio < 2:
        return None
    if unit_ratio & (unit_ratio - 1) != 0:
        return None
    steps = unit_ratio.bit_length() - 1
    if steps < 1 or steps > MAX_EXTENSION_STEPS:
        return None
    return MAX_DOCUMENTED_STAGE + steps


def _issue_list(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    return [dict(item) for item in raw if isinstance(item, dict)]


def _caps_drifted(stored: dict[str, Any], expected: dict[str, int]) -> bool:
    if not stored:
        return False
    for key in _CAP_KEYS:
        if stored.get(key) is None:
            continue
        try:
            if int(stored[key]) != int(expected[key]):
                return True
        except (TypeError, ValueError):
            return True
    return False


def _blocking_issues(issues: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [item for item in issues if str(item.get("lane") or "") in {"observe", "heal"}]


def ceiling_issues_from_review(
    review: dict[str, Any] | None,
    *,
    now: datetime | None = None,
    stale_after_hours: float = AUTO_WIDEN_FINDING_HOURS,
) -> list[dict[str, Any]]:
    """Archive-lane issues that block a ceiling raise.

    Miss-rate is not an input: it stays observe-only and is not a writer gate.
    A review without ``generated_at`` is not treated as stale (fixtures and a
    review written in the same pass).
    """
    payload = _as_dict(review)
    issues: list[dict[str, Any]] = []
    generated = _parse_dt(payload.get("generated_at"))
    if generated is not None:
        clock = now or datetime.now(UTC)
        if clock.tzinfo is None:
            clock = clock.replace(tzinfo=UTC)
        else:
            clock = clock.astimezone(UTC)
        age_h = (clock - generated).total_seconds() / 3600.0
        if age_h > float(stale_after_hours):
            issues.append(
                {
                    "id": "stale_review",
                    "lane": "observe",
                    "severity": "warn",
                    "auto_fixable": False,
                    "summary": (
                        f"Bottleneck review is {age_h:.1f}h old "
                        f"(stale after {stale_after_hours:.0f}h). "
                        "Observe-only — ceiling raise stays held."
                    ),
                }
            )
    for item in _as_list(payload.get("bottlenecks")):
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "")
        summary = str(item.get("summary") or kind or "archive bottleneck")
        if kind == "dominant_stage":
            issues.append(
                {
                    "id": "dominant_stage",
                    "lane": "observe",
                    "severity": "info",
                    "auto_fixable": False,
                    "summary": summary,
                }
            )
        elif kind == "error":
            issues.append(
                {
                    "id": "pack_error",
                    "lane": "observe",
                    "severity": "warn",
                    "auto_fixable": False,
                    "summary": summary,
                }
            )
        elif kind == "gate_block":
            issues.append(
                {
                    "id": "gate_block",
                    "lane": "observe",
                    "severity": "info",
                    "auto_fixable": False,
                    "summary": summary,
                }
            )
    return issues


def _extract_stage_ladder(payload: dict[str, Any]) -> dict[str, Any]:
    """Accept a full status blob or a bare ``stage_ladder`` dict."""
    nested = _as_dict(payload.get("stage_ladder"))
    if nested:
        return nested
    # Bare ladder (e.g. advance() chaining its own return value).
    if "current_stage" in payload or "quiet_isolation_ok_streak" in payload:
        return dict(payload)
    return {}


def load_stage_ladder_state(
    *,
    status_path: Path | None = None,
    status: dict[str, Any] | None = None,
    pack_run: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Load committed stage/streak state, seeding from status or last pack caps."""
    payload = (
        status
        if status is not None
        else (_safe_read(Path(status_path)) if status_path is not None else {})
    )
    prior = _extract_stage_ladder(_as_dict(payload))
    stage = prior.get("current_stage")
    if stage is None:
        caps = _as_dict(payload.get("current_caps"))
        stage = infer_stage_from_caps(
            max_units=caps.get("max_units"),
            max_http_fetches=caps.get("max_http_fetches"),
        )
    if stage is None and pack_run is not None:
        run = _as_dict(pack_run)
        assemble = _as_dict(run.get("assemble_caps"))
        stage = infer_stage_from_caps(
            max_units=run.get("max_units"),
            max_http_fetches=assemble.get("max_http_fetches") or run.get("max_http_fetches"),
        )
    if stage is None:
        stage = DEFAULT_STAGE
    stage = _clamp_stage(int(stage))
    streak = int(prior.get("quiet_isolation_ok_streak") or 0)
    if streak < 0:
        streak = 0
    caps = caps_for_stage(stage)
    next_stage = stage + 1 if stage < _stage_limit() else None
    return {
        "schema_version": SCHEMA_VERSION,
        "current_stage": stage,
        "stage_name": stage_row(stage)["name"],
        "max_documented_stage": MAX_DOCUMENTED_STAGE,
        "at_ceiling": stage >= MAX_DOCUMENTED_STAGE,
        "quiet_isolation_ok_streak": streak,
        "required_streak": QUIET_NIGHTS_REQUIRED,
        "auto_widen_enabled": True,
        "current_caps": caps,
        "next_stage": next_stage,
        "next_stage_caps": caps_for_stage(next_stage) if next_stage is not None else None,
        "last_clean_run_id": prior.get("last_clean_run_id"),
        "last_reset_reason": prior.get("last_reset_reason"),
        "last_auto_widen": prior.get("last_auto_widen"),
        "ceiling_issues": _issue_list(prior.get("ceiling_issues")),
        "fixes_applied": _issue_list(prior.get("fixes_applied")),
        "raise_blocked": bool(prior.get("raise_blocked")),
        "runbook": RUNBOOK,
    }


def resolve_apply_caps(
    *,
    max_units: int | None = None,
    max_http_fetches: int | None = None,
    status_path: Path | None = None,
    status: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve effective apply caps.

    Explicit CLI/workflow overrides win. Otherwise use the committed stage
    ladder (fail-closed to ``DEFAULT_STAGE`` when status is missing).
    """
    state = load_stage_ladder_state(status_path=status_path, status=status)
    caps = dict(state["current_caps"])
    override_units = max_units is not None
    override_fetches = max_http_fetches is not None
    if override_units:
        caps["max_units"] = int(max_units)
    if override_fetches:
        caps["max_http_fetches"] = int(max_http_fetches)
    inferred = infer_stage_from_caps(
        max_units=caps["max_units"],
        max_http_fetches=caps["max_http_fetches"],
    )
    return {
        "max_units": int(caps["max_units"]),
        "max_http_fetches": int(caps["max_http_fetches"]),
        "max_tickers_per_unit": int(caps["max_tickers_per_unit"]),
        "max_bodies_per_ticker": int(caps["max_bodies_per_ticker"]),
        "stage": inferred if inferred is not None else state["current_stage"],
        "from_stage_ladder": not (override_units or override_fetches),
        "override_units": override_units,
        "override_fetches": override_fetches,
        "stage_ladder": state,
    }


def classify_quiet_night(
    *,
    outcome: str,
    dry_run: bool,
    isolation: dict[str, Any] | None = None,
    errors: list[Any] | None = None,
    fourth_equal_sprint_stream: bool | None = None,
) -> tuple[str, str]:
    """Return ``(verdict, reason)`` for streak accounting.

    verdict: ``clean`` | ``reset`` | ``ignore``
    """
    key = str(outcome or "").strip().lower()
    iso = isolation if isinstance(isolation, dict) else {}
    err_list = [str(e) for e in (errors or []) if str(e).strip()]

    if key in {"suspend", "quiet_only"}:
        return "reset", f"outcome={key}"
    if key == "error" or err_list:
        return "reset", "errors" if err_list else "outcome=error"
    if dry_run or key == "dry_complete":
        return "ignore", "dry_run"
    if key != "apply_complete":
        return "reset", f"outcome={key or 'unknown'}"

    if iso.get("isolation_ok") is False:
        return "reset", "isolation_ok=false"
    if bool(iso.get("shared_critical_path")):
        return "reset", "shared_critical_path"
    fourth = fourth_equal_sprint_stream
    if fourth is None:
        fourth = bool(iso.get("fourth_equal_sprint_stream"))
    if fourth:
        return "reset", "fourth_equal_sprint_stream"
    if iso.get("isolation_ok") is not True:
        return "reset", "isolation_ok_missing"

    return "clean", "apply_complete_isolation_ok"


def advance_stage_ladder(
    prior: dict[str, Any] | None,
    *,
    outcome: str,
    dry_run: bool,
    isolation: dict[str, Any] | None = None,
    errors: list[Any] | None = None,
    fourth_equal_sprint_stream: bool | None = None,
    run_id: str | None = None,
    now: datetime | None = None,
    ceiling_issues: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Update streak / promote one documented ladder step when the quiet gate is met.

    A step past the static table is the next double. Issues in ``ceiling_issues``
    (and a cap that is off the rung) hold the streak instead of raising.
    """
    clock = now or datetime.now(UTC)
    if clock.tzinfo is None:
        clock = clock.replace(tzinfo=UTC)
    else:
        clock = clock.astimezone(UTC)

    raw = _extract_stage_ladder(_as_dict(prior))
    base = load_stage_ladder_state(status=prior or {})
    stage = int(base["current_stage"])
    streak = int(base["quiet_isolation_ok_streak"])
    last_auto = base.get("last_auto_widen")
    last_clean = base.get("last_clean_run_id")
    last_reset = base.get("last_reset_reason")
    promoted = False
    promote_from: int | None = None
    promote_to: int | None = None
    raise_blocked = False

    issues = _issue_list(ceiling_issues)
    expected = caps_for_stage(stage)
    if _caps_drifted(_as_dict(raw.get("current_caps")), expected):
        issues.append(
            {
                "id": "snap_caps_to_ladder",
                "lane": "heal",
                "severity": "info",
                "auto_fixable": True,
                "summary": (
                    f"Restored stage {stage} caps to the documented rung "
                    f"({expected['max_units']}/{expected['max_http_fetches']}). "
                    "An off-ladder cap is not a ceiling raise."
                ),
            }
        )
    if stage >= _stage_limit():
        issues.append(
            {
                "id": "extension_guard",
                "lane": "observe",
                "severity": "warn",
                "auto_fixable": False,
                "summary": (
                    "Stored stage is at the corruption guard. "
                    "The quiet-night rule adds one double at a time and will not "
                    "jump further from this stage number."
                ),
            }
        )
    blocking = _blocking_issues(issues)
    fixes_applied = _issue_list(raw.get("fixes_applied"))
    replay = bool(run_id and run_id == last_clean)
    if not replay:
        for item in issues:
            if str(item.get("lane") or "") != "heal":
                continue
            fixes_applied.append({**item, "at": clock.isoformat()})
        if len(fixes_applied) > _FIXES_KEPT:
            fixes_applied = fixes_applied[-_FIXES_KEPT:]

    verdict, reason = classify_quiet_night(
        outcome=outcome,
        dry_run=dry_run,
        isolation=isolation,
        errors=errors,
        fourth_equal_sprint_stream=fourth_equal_sprint_stream,
    )

    if verdict == "reset":
        streak = 0
        last_reset = reason
    elif verdict == "clean":
        # Idempotent: same run_id must not double-count or double-heal.
        if replay:
            raise_blocked = bool(blocking)
            if blocking:
                verdict = "hold"
                reason = "ceiling_issue:" + ",".join(
                    str(item.get("id") or "issue") for item in blocking
                )
        elif blocking:
            verdict = "hold"
            reason = "ceiling_issue:" + ",".join(
                str(item.get("id") or "issue") for item in blocking
            )
            raise_blocked = True
            last_clean = run_id
        else:
            streak += 1
            last_clean = run_id
            last_reset = None
            if streak >= QUIET_NIGHTS_REQUIRED and stage < _stage_limit():
                promote_from = stage
                stage = stage + 1
                promote_to = stage
                streak = 0
                promoted = True
                to_caps = caps_for_stage(promote_to)
                last_auto = {
                    "at": clock.isoformat(),
                    "from_stage": promote_from,
                    "to_stage": promote_to,
                    "from_caps": caps_for_stage(promote_from),
                    "to_caps": to_caps,
                    "run_id": run_id,
                    "required_streak": QUIET_NIGHTS_REQUIRED,
                    "reason": "quiet_isolation_ok_streak_met",
                    "extended": promote_to > MAX_DOCUMENTED_STAGE,
                }

    caps = caps_for_stage(stage)
    next_stage = stage + 1 if stage < _stage_limit() else None
    return {
        "schema_version": SCHEMA_VERSION,
        "current_stage": stage,
        "stage_name": stage_row(stage)["name"],
        "max_documented_stage": MAX_DOCUMENTED_STAGE,
        "at_ceiling": stage >= MAX_DOCUMENTED_STAGE,
        "quiet_isolation_ok_streak": streak,
        "required_streak": QUIET_NIGHTS_REQUIRED,
        "auto_widen_enabled": True,
        "current_caps": caps,
        "next_stage": next_stage,
        "next_stage_caps": caps_for_stage(next_stage) if next_stage is not None else None,
        "last_clean_run_id": last_clean,
        "last_reset_reason": last_reset,
        "last_auto_widen": last_auto,
        "last_verdict": verdict,
        "last_verdict_reason": reason,
        "promoted": promoted,
        "raise_blocked": raise_blocked,
        "ceiling_issues": issues,
        "fixes_applied": fixes_applied,
        "runbook": RUNBOOK,
        "updated_at": clock.isoformat(),
    }


def ops_finding_from_stage_ladder(
    stage_ladder: dict[str, Any] | None,
    *,
    now: datetime | None = None,
    finding_hours: float = AUTO_WIDEN_FINDING_HOURS,
) -> dict[str, Any] | None:
    """Info finding when a recent auto-widen fired (observe-only; no eng-spray)."""
    state = _as_dict(stage_ladder)
    event = _as_dict(state.get("last_auto_widen"))
    if not event:
        return None
    clock = now or datetime.now(UTC)
    if clock.tzinfo is None:
        clock = clock.replace(tzinfo=UTC)
    else:
        clock = clock.astimezone(UTC)
    at = _parse_dt(event.get("at"))
    if at is None:
        return None
    age_h = (clock - at).total_seconds() / 3600.0
    if age_h < 0 or age_h > float(finding_hours):
        return None
    from_stage = event.get("from_stage")
    to_stage = event.get("to_stage")
    to_caps = _as_dict(event.get("to_caps"))
    return {
        "severity": "info",
        "category": "ingest",
        "title": FINDING_TITLE_AUTO_WIDEN,
        "summary": (
            f"Quiet isolation_ok streak met ({event.get('required_streak') or QUIET_NIGHTS_REQUIRED} "
            f"nights); auto-widened cold-store archive pack stage {from_stage}→{to_stage} "
            f"(max_units={to_caps.get('max_units')}, "
            f"max_http_fetches={to_caps.get('max_http_fetches')}). "
            "Next raise is one documented double after another clean quiet streak. "
            "Issues at the current ceiling block the raise. "
            "Observe-only notice — N180/N181 still parked; no fourth sprint / eng-spray."
        ),
        "auto_fixable": False,
        "stage_ladder": {
            "from_stage": from_stage,
            "to_stage": to_stage,
            "at": event.get("at"),
            "run_id": event.get("run_id"),
        },
    }


def _clock(now: datetime | None) -> datetime:
    clock = now or datetime.now(UTC)
    if clock.tzinfo is None:
        return clock.replace(tzinfo=UTC)
    return clock.astimezone(UTC)


def ops_findings_from_ceiling(
    stage_ladder: dict[str, Any] | None,
    *,
    now: datetime | None = None,
    finding_hours: float = AUTO_WIDEN_FINDING_HOURS,
) -> list[dict[str, Any]]:
    """Widen notice, plus held-raise and healed-cap findings for ops-monitor."""
    findings: list[dict[str, Any]] = []
    widen = ops_finding_from_stage_ladder(
        stage_ladder,
        now=now,
        finding_hours=finding_hours,
    )
    if widen:
        findings.append(widen)
    state = _as_dict(stage_ladder)
    clock = _clock(now)
    if state.get("raise_blocked"):
        observe = [
            item
            for item in _issue_list(state.get("ceiling_issues"))
            if str(item.get("lane") or "") == "observe"
        ]
        if observe:
            first = str(observe[0].get("summary") or observe[0].get("id") or "issue")
            findings.append(
                {
                    "severity": "info",
                    "category": "ingest",
                    "title": FINDING_TITLE_CEILING_HELD,
                    "summary": (
                        "Cold-store ceiling raise held. Observe-only archive issue "
                        f"stays reported and blocks the next ladder step: {first}"
                    )[:500],
                    "auto_fixable": False,
                    "fixed": False,
                }
            )
    recent_fixes = []
    for item in _issue_list(state.get("fixes_applied")):
        at = _parse_dt(item.get("at"))
        if at is None:
            continue
        age_h = (clock - at).total_seconds() / 3600.0
        if 0 <= age_h <= float(finding_hours):
            recent_fixes.append(item)
    if recent_fixes:
        summary = str(recent_fixes[-1].get("summary") or "snapped caps to the documented rung")
        findings.append(
            {
                "severity": "info",
                "category": "ingest",
                "title": FINDING_TITLE_CEILING_HEALED,
                "summary": summary[:500],
                "auto_fixable": True,
                "fixed": True,
                "action_taken": summary[:500],
            }
        )
    return findings


__all__ = [
    "ARCHIVE_STAGE_LADDER",
    "AUTO_WIDEN_FINDING_HOURS",
    "DEFAULT_STAGE",
    "FINDING_TITLE_AT_CEILING",
    "FINDING_TITLE_AUTO_WIDEN",
    "FINDING_TITLE_CEILING_HEALED",
    "FINDING_TITLE_CEILING_HELD",
    "MAX_DOCUMENTED_STAGE",
    "MAX_EXTENSION_STEPS",
    "QUIET_NIGHTS_REQUIRED",
    "RUNBOOK",
    "SCHEMA_VERSION",
    "advance_stage_ladder",
    "caps_for_stage",
    "ceiling_issues_from_review",
    "classify_quiet_night",
    "infer_stage_from_caps",
    "load_stage_ladder_state",
    "ops_finding_from_stage_ladder",
    "ops_findings_from_ceiling",
    "resolve_apply_caps",
    "stage_row",
]
