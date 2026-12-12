"""Freshness for every scheduled workflow, derived from its own cron lines.

Ops-monitor's hand-tuned ``MONITORED_WORKFLOWS`` list covers the workflows with
special windows (email-ready slots, idle cadences). Every other workflow with a
``schedule:`` trigger is watched here, so a new scheduled workflow cannot go
unwatched: its newest due fire (older than the grace) must have a successful run
started at or after it. A primary cron-job.org trigger that was never created is
caught too, because the GitHub fallback cron alone usually starts hours late.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

DEFAULT_WORKFLOWS_DIR = Path(".github/workflows")
# GitHub can start a scheduled run late; cron-job.org dispatches on the minute.
GRACE = timedelta(hours=3)
# A dispatch a little before the slot (catch-up, manual) still covers it.
EARLY = timedelta(minutes=30)
LOOKBACK_DAYS = 35

# workflow file -> why its schedule is not a freshness promise.
EXEMPT: dict[str, str] = {}

_CRON_LINE = re.compile(r"^\s*-\s*cron:\s*['\"]([^'\"]+)['\"]", re.MULTILINE)
_NAME_LINE = re.compile(r"^name:\s*['\"]?(.+?)['\"]?\s*$", re.MULTILINE)


@dataclass(frozen=True)
class ScheduledWorkflow:
    workflow: str
    name: str
    crons: tuple[str, ...]


def _field(spec: str, low: int, high: int) -> tuple[set[int], bool]:
    """Values one cron field allows, and whether the field is restricted."""
    if spec == "*":
        return set(range(low, high + 1)), False
    values: set[int] = set()
    for part in spec.split(","):
        step = 1
        if "/" in part:
            part, raw_step = part.split("/", 1)
            step = int(raw_step)
        if part == "*":
            start, end = low, high
        elif "-" in part:
            left, right = part.split("-", 1)
            start, end = int(left), int(right)
        else:
            start = end = int(part)
        values.update(range(start, end + 1, step))
    return values, True


def cron_fires(cron: str, start: datetime, end: datetime) -> list[datetime]:
    """UTC fire times of a five-field cron in ``[start, end]`` (POSIX day OR rule)."""
    minute, hour, dom, month, dow = cron.split()
    minutes, _ = _field(minute, 0, 59)
    hours, _ = _field(hour, 0, 23)
    days, dom_set = _field(dom, 1, 31)
    months, _ = _field(month, 1, 12)
    weekdays, dow_set = _field(dow, 0, 7)
    weekdays = {0 if day == 7 else day for day in weekdays}
    fires: list[datetime] = []
    day = start.date()
    while day <= end.date():
        cron_dow = (day.weekday() + 1) % 7
        dom_ok = day.day in days
        dow_ok = cron_dow in weekdays
        if dom_set and dow_set:
            day_ok = dom_ok or dow_ok
        else:
            day_ok = dom_ok and dow_ok
        if day.month in months and day_ok:
            for h in sorted(hours):
                for m in sorted(minutes):
                    moment = datetime(day.year, day.month, day.day, h, m, tzinfo=UTC)
                    if start <= moment <= end:
                        fires.append(moment)
        day += timedelta(days=1)
    return fires


def last_due_fire(crons: tuple[str, ...] | list[str], now: datetime) -> datetime | None:
    """Newest fire at least ``GRACE`` old, or None when none falls in the lookback."""
    cutoff = now - GRACE
    start = now - timedelta(days=LOOKBACK_DAYS)
    fires = [fire for cron in crons for fire in cron_fires(cron, start, cutoff)]
    return max(fires) if fires else None


def scheduled_workflows(workflows_dir: Path = DEFAULT_WORKFLOWS_DIR) -> list[ScheduledWorkflow]:
    """Workflows with ``schedule:`` cron lines, read from the checkout."""
    found: list[ScheduledWorkflow] = []
    for path in sorted(Path(workflows_dir).glob("*.y*ml")):
        text = path.read_text(encoding="utf-8")
        crons = tuple(_CRON_LINE.findall(text))
        if not crons:
            continue
        match = _NAME_LINE.search(text)
        found.append(
            ScheduledWorkflow(
                workflow=path.name,
                name=match.group(1) if match else path.name,
                crons=crons,
            )
        )
    return found


def is_overdue(
    crons: tuple[str, ...] | list[str],
    last_success_at: datetime | None,
    now: datetime,
) -> tuple[bool, datetime | None]:
    """True when the newest due fire has no successful run started near or after it."""
    due = last_due_fire(crons, now)
    if due is None:
        return False, None
    if last_success_at is None:
        return True, due
    return last_success_at < due - EARLY, due


__all__ = [
    "DEFAULT_WORKFLOWS_DIR",
    "EARLY",
    "EXEMPT",
    "GRACE",
    "ScheduledWorkflow",
    "cron_fires",
    "is_overdue",
    "last_due_fire",
    "scheduled_workflows",
]
