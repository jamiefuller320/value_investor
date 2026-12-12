"""Scheduling helpers for weekday paper-auto orchestration."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

LAST_RUN_FILENAME = "last_run.json"

# London 08:00 + 75m settle = 09:15 local. Use 08:25 UTC primary dispatch so BST
# (09:25 local) and GMT (08:25 local, pre-market) both stay clear of mis-timed crons.
# In GMT the 08:25 pass is pre-settle; the 11:25 catch-up is the post-settle pass.
WEEKDAY_PAPER_UTC_HOUR = 8
WEEKDAY_PAPER_UTC_MINUTE = 25
WEEKDAY_PAPER_CATCHUP_UTC_HOUR = 11
WEEKDAY_PAPER_CATCHUP_UTC_MINUTE = 25

_TRACK_LAST_RUN_RELATIVE = (
    LAST_RUN_FILENAME,
    f"ai_judgment/{LAST_RUN_FILENAME}",
    f"momentum_grace/{LAST_RUN_FILENAME}",
    f"ai_judgment_fair/{LAST_RUN_FILENAME}",
    f"buy_tier_level/{LAST_RUN_FILENAME}",
)


def last_run_after_settle(payload: dict[str, Any]) -> bool:
    """True when a last_run snapshot recorded a post-settle gate."""
    gate = payload.get("gate") or {}
    return bool(gate.get("after_settle"))


def load_last_run(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
    return raw if isinstance(raw, dict) else None


def paper_auto_artifacts_satisfied(base_dir: Path) -> bool:
    """
    True when committed paper-auto artifacts include a post-settle pass.

    ``ftse-paper-auto`` writes the same gate to every track in a run, so any
    track's ``last_run.json`` with ``after_settle`` is sufficient.
    """
    from value_investor.assessment_model import frozen_tracks

    base = Path(base_dir)
    frozen = frozen_tracks(base)
    for relative in _TRACK_LAST_RUN_RELATIVE:
        parent = Path(relative).parent.name
        if parent and parent in frozen:
            continue
        payload = load_last_run(base / relative)
        if payload is None:
            continue
        if last_run_after_settle(payload):
            return True
    return False


def rules_automation_config(base_dir: Path):
    """Settle clock for the rules track, or the London 09:15 default."""
    from value_investor.paper_automation import CONFIG_FILENAME, AutomationConfig

    path = Path(base_dir) / CONFIG_FILENAME
    if not path.is_file():
        return AutomationConfig()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return AutomationConfig()
    if not isinstance(raw, dict):
        return AutomationConfig()
    return AutomationConfig.from_dict(raw)


def paper_post_settle_redispatch_due(
    base_dir: Path,
    now: datetime | None = None,
) -> bool:
    """True when this London session still needs a post-settle paper-auto pass.

    Winter 08:25 UTC is before 09:15 London, so the morning pass records
    ``after_settle=false`` and must not count as the day's pass. A later
    orchestrator run the same weekday (the 11:25 catch-up, or a GitHub cron
    that drifted past the 08–13 UTC window) dispatches again. Saturday is not
    a trading day, so a Friday miss cannot be filled over the weekend.
    """
    if paper_auto_artifacts_satisfied(base_dir):
        return False
    from value_investor.paper_automation import is_after_open_settle

    moment = now or datetime.now(UTC)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return is_after_open_settle(rules_automation_config(base_dir), moment)
