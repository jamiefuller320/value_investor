"""Shared cron-job.org REST helpers (ingest sync + import)."""

from __future__ import annotations

import json
import logging
import os
import time
import urllib.error
import urllib.request
from typing import Any

from value_investor.cron_job_org_state import (
    enabled_applied_map,
    load_job_id_store,
    merge_job_ids_from_cron_list,
    record_api_usage,
    record_enabled_applied,
)

logger = logging.getLogger(__name__)

CRONJOB_ENDPOINT = "https://api.cron-job.org"
_CRONJOB_429_MAX_ATTEMPTS = 2
_CRONJOB_429_RETRY_AFTER_CAP_SECONDS = 120.0
_CRONJOB_429_BARE_RETRY_SECONDS = 2.0


class CronJobRateLimitedError(RuntimeError):
    def __init__(self, method: str, path: str, *, detail: str = "") -> None:
        self.method = method
        self.path = path
        self.detail = detail
        super().__init__(f"{method} {path} aborted after 2× HTTP 429")


class CronApiCallCounter:
    count: int = 0

    @classmethod
    def reset(cls) -> None:
        cls.count = 0


def _is_bare_429(*, detail: str, retry_after: str | None) -> bool:
    if retry_after:
        return False
    return not (detail or "").strip()


def _cronjob_429_wait_seconds(*, retry_after: str | None, bare: bool) -> float:
    if bare:
        return _CRONJOB_429_BARE_RETRY_SECONDS
    if retry_after:
        try:
            return min(float(retry_after), _CRONJOB_429_RETRY_AFTER_CAP_SECONDS)
        except ValueError:
            pass
    return _CRONJOB_429_BARE_RETRY_SECONDS


def cronjob_request(
    method: str,
    path: str,
    *,
    api_key: str,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
    last_detail = ""
    for attempt in range(1, _CRONJOB_429_MAX_ATTEMPTS + 1):
        request = urllib.request.Request(
            f"{CRONJOB_ENDPOINT}{path}",
            data=data,
            headers=headers,
            method=method,
        )
        try:
            CronApiCallCounter.count += 1
            with urllib.request.urlopen(request, timeout=60) as response:
                body = response.read().decode("utf-8")
                return json.loads(body) if body else {}
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            last_detail = detail
            if exc.code != 429:
                raise RuntimeError(f"{method} {path} failed ({exc.code}): {detail}") from exc
            retry_after = exc.headers.get("Retry-After") if exc.headers else None
            bare = _is_bare_429(detail=detail, retry_after=retry_after)
            if attempt >= _CRONJOB_429_MAX_ATTEMPTS:
                raise CronJobRateLimitedError(method, path, detail=detail) from exc
            wait = _cronjob_429_wait_seconds(retry_after=retry_after, bare=bare)
            time.sleep(wait)
    raise CronJobRateLimitedError(method, path, detail=last_detail)


def list_cron_jobs(api_key: str) -> list[dict[str, Any]]:
    payload = cronjob_request("GET", "/jobs", api_key=api_key)
    jobs = list(payload.get("jobs") or [])
    try:
        merge_job_ids_from_cron_list(jobs)
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "merge_job_ids_from_cron_list failed after GET /jobs (continuing): %s",
            exc,
        )
    return jobs


def stubs_for_spec_keys(spec_keys: list[str]) -> list[dict[str, Any]] | None:
    """Job stubs from committed ids when every key is mapped — no GET."""
    job_ids, _, _, _ = load_job_id_store()
    if not spec_keys or any(k not in job_ids for k in spec_keys):
        return None
    return [{"title": k, "jobId": job_ids[k]} for k in spec_keys]


def list_jobs_for_spec_keys(spec_keys: list[str], api_key: str) -> list[dict[str, Any]] | None:
    stubs = stubs_for_spec_keys(spec_keys)
    if stubs is not None:
        job_ids, _, _, _ = load_job_id_store()
        logger.info(
            "Skipping GET /jobs — committed jobIds for: %s",
            ", ".join(f"{k}={job_ids[k]}" for k in spec_keys),
        )
        return stubs
    try:
        return list_cron_jobs(api_key)
    except CronJobRateLimitedError as exc:
        logger.warning("%s", exc)
        return None
    except Exception as exc:  # noqa: BLE001
        logger.warning("cron-job.org list unavailable: %s", exc)
        return None


def patch_job_enabled(*, job_id: int, enabled: bool, api_key: str) -> None:
    cronjob_request(
        "PATCH",
        f"/jobs/{job_id}",
        api_key=api_key,
        payload={"job": {"enabled": bool(enabled)}},
    )


def sync_enabled_for_keys(
    toggles: list[tuple[str, bool]],
    *,
    api_key: str,
    jobs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """PATCH only when desired enabled differs from last-applied committed state."""
    job_ids, _, _, _ = load_job_id_store()
    applied = enabled_applied_map()
    spec_keys = [k for k, _ in toggles]
    listed = jobs
    if listed is None:
        listed = list_jobs_for_spec_keys(spec_keys, api_key)
    if listed is None:
        flush_api_usage_log()
        return {
            "rate_limited": True,
            "results": [],
            "api_calls": CronApiCallCounter.count,
        }

    results: list[dict[str, Any]] = []
    try:
        for spec_key, desired in toggles:
            job_id = job_ids.get(spec_key)
            if job_id is None:
                results.append(
                    {"key": spec_key, "skipped": True, "reason": "missing committed jobId"}
                )
                continue
            if applied.get(spec_key) is not None and applied[spec_key] == bool(desired):
                results.append(
                    {
                        "key": spec_key,
                        "jobId": job_id,
                        "enabled": bool(desired),
                        "action": "unchanged",
                    }
                )
                continue
            patch_job_enabled(job_id=job_id, enabled=desired, api_key=api_key)
            record_enabled_applied(spec_key, desired)
            applied[spec_key] = bool(desired)
            results.append(
                {
                    "key": spec_key,
                    "jobId": job_id,
                    "enabled": bool(desired),
                    "action": "updated",
                }
            )
    except CronJobRateLimitedError as exc:
        logger.warning("%s", exc)
        flush_api_usage_log()
        return {
            "rate_limited": True,
            "results": results,
            "api_calls": CronApiCallCounter.count,
        }

    flush_api_usage_log()
    return {"results": results, "api_calls": CronApiCallCounter.count}


def flush_api_usage_log() -> None:
    run_calls, daily = record_api_usage(CronApiCallCounter.count)
    if run_calls:
        logger.info(
            "cron-job.org API calls this run: %d (daily total %d)",
            run_calls,
            daily,
        )


def api_key_from_env() -> str:
    return (os.environ.get("CRONJOB_API_KEY") or "").strip()
