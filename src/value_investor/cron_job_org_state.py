"""Committed cron-job.org sync state (payload fingerprints, enabled toggles, API usage)."""

from __future__ import annotations

import importlib.util
import json
import logging
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_STATE_PATH = Path(__file__).resolve().parents[2] / "docs/ops/cron_job_import_state.json"
_JOB_IDS_PATH = Path(__file__).resolve().parents[2] / "docs/ops/cron_job_org_job_ids.json"


def cron_job_import_state_path() -> Path:
    return _STATE_PATH


def load_job_id_store() -> tuple[dict[str, int], dict[str, int], bool, frozenset[str]]:
    data = json.loads(_JOB_IDS_PATH.read_text(encoding="utf-8"))
    job_ids = {str(k): int(v) for k, v in (data.get("job_ids") or {}).items()}
    legacy = {str(k): int(v) for k, v in (data.get("legacy_job_ids") or {}).items()}
    pending = frozenset(str(k) for k in (data.get("pending_keys") or ()))
    return job_ids, legacy, bool(data.get("legacy_all_disabled")), pending


def load_import_state() -> dict[str, Any]:
    if not _STATE_PATH.is_file():
        return {
            "schema_version": 3,
            "pat_fingerprint_mode": "placeholder",
            "payload_sha256": {},
            "enabled_applied": {},
        }
    data = json.loads(_STATE_PATH.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return {
            "schema_version": 3,
            "pat_fingerprint_mode": "placeholder",
            "payload_sha256": {},
            "enabled_applied": {},
        }
    data.setdefault("payload_sha256", {})
    data.setdefault("enabled_applied", {})
    data.setdefault("pat_fingerprint_mode", "placeholder")
    data["schema_version"] = max(int(data.get("schema_version") or 0), 3)
    return data


def _state_text(state: dict[str, Any]) -> str:
    normalized = {
        "schema_version": 3,
        "pat_fingerprint_mode": state.get("pat_fingerprint_mode", "placeholder"),
        "payload_sha256": dict(sorted((state.get("payload_sha256") or {}).items())),
        "enabled_applied": {
            str(k): bool(v) for k, v in sorted((state.get("enabled_applied") or {}).items())
        },
        "api_usage_date": state.get("api_usage_date"),
        "api_usage_count": int(state.get("api_usage_count") or 0),
    }
    if not normalized["api_usage_date"]:
        del normalized["api_usage_date"]
        if normalized["api_usage_count"] == 0:
            del normalized["api_usage_count"]
    return json.dumps(normalized, indent=2) + "\n"


def write_import_state(state: dict[str, Any]) -> bool:
    text = _state_text(state)
    if _STATE_PATH.is_file() and _STATE_PATH.read_text(encoding="utf-8") == text:
        return False
    _STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    _STATE_PATH.write_text(text, encoding="utf-8")
    return True


def enabled_applied_map() -> dict[str, bool]:
    raw = load_import_state().get("enabled_applied") or {}
    return {str(k): bool(v) for k, v in raw.items()}


def record_enabled_applied(spec_key: str, enabled: bool) -> bool:
    state = load_import_state()
    applied = state.setdefault("enabled_applied", {})
    key = str(spec_key)
    if applied.get(key) is not None and bool(applied[key]) == bool(enabled):
        return False
    applied[key] = bool(enabled)
    return write_import_state(state)


def record_payload_applied(spec_key: str, payload_hash: str) -> bool:
    state = load_import_state()
    hashes = state.setdefault("payload_sha256", {})
    if hashes.get(spec_key) == payload_hash:
        return False
    hashes[str(spec_key)] = str(payload_hash)
    return write_import_state(state)


def record_api_usage(api_calls: int) -> tuple[int, int]:
    """Add ``api_calls`` to today's UTC tally; return (run_calls, daily_total)."""
    if api_calls < 0:
        api_calls = 0
    state = load_import_state()
    today = datetime.now(UTC).date().isoformat()
    if state.get("api_usage_date") != today:
        state["api_usage_date"] = today
        state["api_usage_count"] = 0
    state["api_usage_count"] = int(state.get("api_usage_count") or 0) + int(api_calls)
    write_import_state(state)
    return api_calls, int(state["api_usage_count"])


def daily_api_usage() -> tuple[str | None, int]:
    state = load_import_state()
    return state.get("api_usage_date"), int(state.get("api_usage_count") or 0)


def cron_job_org_job_ids_path() -> Path:
    return _JOB_IDS_PATH


@lru_cache
def cron_spec_title_to_key() -> dict[str, str]:
    """Map cron-job.org job title → import spec key (offline; loads import script once)."""
    repo = Path(__file__).resolve().parents[2]
    script = repo / "scripts" / "import_cron_jobs.py"
    spec = importlib.util.spec_from_file_location("_import_cron_jobs_titles", script)
    if spec is None or spec.loader is None:
        return {}
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    out = {str(s.title): str(s.key) for s in mod._job_specs()}
    from value_investor.epoch0_weekday_cron import EPOCH0_WEEKDAY_SLOTS

    for key, meta in EPOCH0_WEEKDAY_SLOTS.items():
        out[str(meta["title"])] = str(key)
    return out


def merge_job_ids_from_cron_list(jobs: list[dict[str, Any]]) -> list[str]:
    """Persist jobIds discovered from GET /jobs for pending or unmapped spec keys.

    Returns spec keys newly written to ``docs/ops/cron_job_org_job_ids.json``.
    """
    if not jobs:
        return []
    title_to_key = cron_spec_title_to_key()
    if not title_to_key:
        return []
    if not _JOB_IDS_PATH.is_file():
        return []
    data = json.loads(_JOB_IDS_PATH.read_text(encoding="utf-8"))
    job_ids = {str(k): int(v) for k, v in (data.get("job_ids") or {}).items()}
    pending = [str(k) for k in (data.get("pending_keys") or ())]
    pending_set = set(pending)
    added: list[str] = []
    for row in jobs:
        title = str(row.get("title") or "").strip()
        raw_id = row.get("jobId")
        if not title or raw_id is None:
            continue
        spec_key = title_to_key.get(title)
        if not spec_key:
            continue
        job_id = int(raw_id)
        if spec_key in job_ids and job_ids[spec_key] == job_id:
            if spec_key in pending_set:
                pending_set.discard(spec_key)
            continue
        if spec_key in job_ids and job_ids[spec_key] != job_id:
            logger.warning(
                "cron-job.org jobId mismatch for %s (%s): committed=%s api=%s — keeping committed",
                spec_key,
                title,
                job_ids[spec_key],
                job_id,
            )
            continue
        if spec_key not in pending_set and spec_key in job_ids:
            continue
        job_ids[spec_key] = job_id
        pending_set.discard(spec_key)
        added.append(spec_key)
    if not added and pending_set == set(pending):
        return []
    data["job_ids"] = {k: job_ids[k] for k in sorted(job_ids)}
    data["pending_keys"] = sorted(pending_set)
    text = json.dumps(data, indent=2) + "\n"
    if _JOB_IDS_PATH.read_text(encoding="utf-8") == text:
        return []
    _JOB_IDS_PATH.write_text(text, encoding="utf-8")
    logger.info(
        "Merged cron-job.org jobIds from GET /jobs: %s",
        ", ".join(f"{k}={job_ids[k]}" for k in added),
    )
    return added
