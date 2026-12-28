"""Enable/disable euro_depth ingest + weekday ladder crons on cron-job.org."""

from __future__ import annotations

import logging
from typing import Any

from value_investor.cron_job_org_api import (
    CronApiCallCounter,
    api_key_from_env,
    flush_api_usage_log,
    list_jobs_for_spec_keys,
    sync_enabled_for_keys,
)
from value_investor.euro_depth_ingest_dispatch import (
    EURO_INGEST_CRON_TITLES,
    cron_enabled_for_dispatch,
    evaluate_euro_ingest_dispatch,
    load_euro_ingest_dispatch,
)

logger = logging.getLogger(__name__)

# Distinct from ``None`` (list attempted but unavailable, e.g. HTTP 429).
_JOBS_UNSET: Any = object()

# Import spec keys in scripts/import_cron_jobs.py
EURO_DISPATCH_TO_SPEC_KEY: dict[str, str] = {
    "morning": "euro-ingest-loop-morning",
    "afternoon": "euro-ingest-loop-afternoon",
    "midafternoon": "euro-ingest-loop-midafternoon",
    "evening": "euro-ingest-loop-evening",
    "ladder_weekday": "orchestrator-ladder-weekday",
    "maintenance": "library-ingest-maintenance",
    "maintenance_afternoon": "library-ingest-maintenance-afternoon",
    "maintenance_midafternoon": "library-ingest-maintenance-midafternoon",
    "maintenance_evening": "library-ingest-maintenance-evening",
}

EURO_SYNC_SPEC_KEYS: list[str] = list(EURO_DISPATCH_TO_SPEC_KEY.values())


def list_cron_jobs(api_key: str | None = None) -> list[dict[str, Any]] | None:
    """List jobs or committed stubs; ``None`` on rate limit or missing API key."""
    key = (api_key or api_key_from_env()).strip()
    if not key:
        return None
    CronApiCallCounter.reset()
    return list_jobs_for_spec_keys(EURO_SYNC_SPEC_KEYS, key)


def sync_euro_ingest_cron_jobs(
    evaluation: dict[str, Any] | None = None,
    *,
    api_key: str | None = None,
    dry_run: bool = False,
    jobs: list[dict[str, Any]] | None = _JOBS_UNSET,
) -> dict[str, Any]:
    """Toggle euro ingest crons to match dispatch; quota-free when state matches."""
    api_key = (api_key or api_key_from_env()).strip()
    if evaluation is None:
        evaluation = load_euro_ingest_dispatch() or evaluate_euro_ingest_dispatch()
    desired = cron_enabled_for_dispatch(evaluation)
    title_map = {
        EURO_INGEST_CRON_TITLES[name]: desired[name] for name in EURO_INGEST_CRON_TITLES
    }
    toggles = [
        (EURO_DISPATCH_TO_SPEC_KEY[name], bool(desired[name])) for name in EURO_DISPATCH_TO_SPEC_KEY
    ]
    if dry_run:
        return {
            "mode": evaluation.get("mode"),
            "desired": desired,
            "titles": title_map,
            "dry_run": True,
        }
    if not api_key:
        return {"skipped": True, "reason": "CRONJOB_API_KEY not set", "desired": desired}

    CronApiCallCounter.reset()
    if jobs is _JOBS_UNSET:
        jobs = list_jobs_for_spec_keys(EURO_SYNC_SPEC_KEYS, api_key)
    elif jobs is None:
        flush_api_usage_log()
        return {
            "rate_limited": True,
            "mode": evaluation.get("mode"),
            "desired": desired,
            "results": [],
            "api_calls": CronApiCallCounter.count,
        }
    if jobs is None:
        return {
            "rate_limited": True,
            "mode": evaluation.get("mode"),
            "desired": desired,
            "results": [],
            "api_calls": CronApiCallCounter.count,
        }

    out = sync_enabled_for_keys(toggles, api_key=api_key, jobs=jobs)
    out["mode"] = evaluation.get("mode")
    out["desired"] = desired
    if out.get("rate_limited"):
        logger.warning(
            "Euro ingest cron sync stopped early (cron-job.org 429). "
            "Ingest workflow continues; cool off before retrying."
        )
    return out


__all__ = [
    "EURO_DISPATCH_TO_SPEC_KEY",
    "EURO_SYNC_SPEC_KEYS",
    "list_cron_jobs",
    "sync_euro_ingest_cron_jobs",
]