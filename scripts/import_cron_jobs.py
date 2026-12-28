#!/usr/bin/env python3
"""Import production cron-job.org schedules for FTSE Value Investor workflows.

Creates or updates HTTP jobs that POST to GitHub ``workflow_dispatch`` endpoints.
Idempotent by job title.

Required env:
  CRONJOB_API_KEY  — cron-job.org API key (Settings → API)
  WORKFLOW_DISPATCH_PAT — fine-grained PAT with Actions: Read and write on the repo

Examples:
  WORKFLOW_DISPATCH_PAT=… CRONJOB_API_KEY=… ./scripts/import_cron_jobs.py --all
  WORKFLOW_DISPATCH_PAT=… CRONJOB_API_KEY=… ./scripts/import_cron_jobs.py --job data-backup
  ./scripts/import_cron_jobs.py --all --dry-run

Rate limits: on sustained HTTP 429 (especially bare/empty-body), this script aborts
after at most two attempts (exit code 3) and prints a cool-off message. Do not
parallel-retry. Jobs in ``KNOWN_JOB_IDS`` (e.g. dashboard-bridge) PATCH by id and
skip ``GET /jobs`` when every selected key is known.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from value_investor.cron_job_import_specs import CronJobSpec
from value_investor.cron_job_import_specs import job_specs as _job_specs
from value_investor.euro_depth_ingest_dispatch import (
    cron_enabled_for_dispatch,
    evaluate_euro_ingest_dispatch,
    load_euro_ingest_dispatch,
)
from value_investor.workflow_pat import require_workflow_dispatch_pat, resolve_workflow_dispatch_pat

REPO = os.environ.get("REPO", "jamiefuller320/value_investor")
REF = os.environ.get("REF", "main")
CRONJOB_ENDPOINT = "https://api.cron-job.org"
REQUEST_METHOD_POST = 1
_REPO_ROOT = Path(__file__).resolve().parents[1]
_JOB_IDS_JSON = _REPO_ROOT / "docs/ops/cron_job_org_job_ids.json"
_IMPORT_STATE_JSON = _REPO_ROOT / "docs/ops/cron_job_import_state.json"
_PAT_PLACEHOLDER = "__WORKFLOW_DISPATCH_PAT_PLACEHOLDER__"


class CronApiCallCounter:
    """Count cron-job.org REST calls in one process (tests / ops visibility)."""

    count: int = 0


def _load_job_id_store() -> tuple[dict[str, int], dict[str, int], bool, frozenset[str]]:
    data = json.loads(_JOB_IDS_JSON.read_text(encoding="utf-8"))
    job_ids = {str(k): int(v) for k, v in (data.get("job_ids") or {}).items()}
    legacy = {str(k): int(v) for k, v in (data.get("legacy_job_ids") or {}).items()}
    pending = frozenset(str(k) for k in (data.get("pending_keys") or ()))
    return job_ids, legacy, bool(data.get("legacy_all_disabled")), pending


KNOWN_JOB_IDS, KNOWN_LEGACY_JOB_IDS, LEGACY_ALL_DISABLED, PENDING_JOB_ID_KEYS = _load_job_id_store()


def _load_committed_payload_hashes() -> dict[str, str]:
    """SHA-256 of last payload successfully applied to cron-job.org (not current specs)."""
    if not _IMPORT_STATE_JSON.is_file():
        return {}
    data = json.loads(_IMPORT_STATE_JSON.read_text(encoding="utf-8"))
    raw = data.get("payload_sha256") or {}
    return {str(k): str(v) for k, v in raw.items()}


def _record_last_applied_payload(hashes: dict[str, str], spec_key: str, intended_hash: str) -> bool:
    """Persist one key immediately after a successful PATCH/PUT; True when the file changed."""
    if hashes.get(spec_key) == intended_hash:
        return False
    hashes[spec_key] = intended_hash
    return _write_committed_payload_hashes(hashes)


def _write_committed_payload_hashes(hashes: dict[str, str]) -> bool:
    """Persist last-applied fingerprints; True when the file changed."""
    from value_investor.cron_job_org_state import load_import_state, write_import_state

    state = load_import_state()
    state["payload_sha256"] = dict(sorted(hashes.items()))
    state.setdefault("pat_fingerprint_mode", "placeholder")
    return write_import_state(state)


def _euro_dispatch_enabled() -> dict[str, bool]:
    evaluation = load_euro_ingest_dispatch() or evaluate_euro_ingest_dispatch()
    return cron_enabled_for_dispatch(evaluation)


_LEGACY_INGEST_TITLES_TO_DISABLE = (
    "FTSE ingest loop (Mon/Wed/Fri morning)",
    "FTSE ingest loop (Mon/Wed/Fri afternoon)",
    "FTSE ingest loop (Mon/Wed/Fri)",
    "Euro ingest loop (weekday morning)",
    "Euro ingest loop (weekday afternoon)",
    "Euro ingest loop (weekday mid-afternoon)",
    "Euro ingest loop (weekday evening)",
    "Library ingest maintenance (parity markets)",
    "Library ingest maintenance (parity markets afternoon)",
    "Library ingest sprint (parallel morning)",
    "Library ingest sprint (parallel afternoon)",
    "Library ingest sprint (parallel mid-afternoon)",
    "Library ingest sprint (parallel evening)",
)


# cron-job.org often returns bare 429 (empty body, no Retry-After) during account
# bursts. Long exponential backoff + repeated GET /jobs burned the account for
# hours (L470). Fail fast: at most two attempts, then cool-off abort.
_CRONJOB_429_MAX_ATTEMPTS = 2
_CRONJOB_429_RETRY_AFTER_CAP_SECONDS = 120.0
_CRONJOB_429_BARE_RETRY_SECONDS = 2.0
EXIT_RATE_LIMITED = 3

_COOLOFF_MESSAGE = (
    "cron-job.org rate limit (HTTP 429). Cool off for hours (or overnight); "
    "do not parallel-retry, re-dispatch import-ingest-crons, or re-run "
    "import_cron_jobs.py until the account recovers. Prefer one-shot PATCH by "
    "known jobId when available (see KNOWN_JOB_IDS). "
    "Docs: docs/ops/dashboard-bridge.md#cron-joborg-429-cool-off"
)


class CronJobRateLimitedError(RuntimeError):
    """Sustained cron-job.org 429 — cool off; do not thrash."""

    def __init__(self, method: str, path: str, *, detail: str = "") -> None:
        self.method = method
        self.path = path
        self.detail = detail
        suffix = f" Detail: {detail}" if (detail or "").strip() else ""
        super().__init__(
            f"{method} {path} aborted after {_CRONJOB_429_MAX_ATTEMPTS}× HTTP 429. "
            f"{_COOLOFF_MESSAGE}{suffix}"
        )


def _is_bare_429(*, detail: str, retry_after: str | None) -> bool:
    """True when the 429 has no usable Retry-After (thrash-prone account lockout)."""
    return not (retry_after or "").strip()


def _cronjob_429_wait_seconds(*, retry_after: str | None = None, bare: bool = False) -> float:
    """Seconds to sleep once before a final retry (never multi-minute thrash)."""
    if retry_after:
        try:
            return max(1.0, min(_CRONJOB_429_RETRY_AFTER_CAP_SECONDS, float(retry_after)))
        except ValueError:
            pass
    if bare:
        return _CRONJOB_429_BARE_RETRY_SECONDS
    return _CRONJOB_429_BARE_RETRY_SECONDS


def _payload_fingerprint(spec: CronJobSpec, gh_pat: str) -> str:
    """Hash schedule/url/body/enabled without depending on cron-job.org GET."""
    job = _build_job_payload(spec, gh_pat)["job"]
    canonical = {
        "title": job["title"],
        "url": job["url"],
        "enabled": job["enabled"],
        "requestMethod": job["requestMethod"],
        "saveResponses": job["saveResponses"],
        "schedule": job["schedule"],
        "dispatch_body": json.loads(job["extendedData"]["body"]),
    }
    blob = json.dumps(canonical, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _committed_fingerprint_placeholder(spec: CronJobSpec) -> str:
    return _payload_fingerprint(spec, _PAT_PLACEHOLDER)


_SCHEDULE_LIST_FIELDS = frozenset({"hours", "minutes", "mdays", "months", "wdays"})


def _normalize_schedule_field(field: str, value: Any) -> Any:
    """Coerce cron-job.org schedule fragments for equality checks.

      ``GET /jobs`` list entries use scalar ``expiresAt`` (and sometimes scalar slot
      values); our upsert payload uses the same scalars for ``expiresAt`` but list
    fields for slots.
    """
    if field == "timezone":
        return str(value or "UTC")
    if field == "expiresAt":
        if value is None or value == []:
            return 0
        if isinstance(value, (list, tuple)):
            return int(value[0]) if value else 0
        return int(value)
    if field in _SCHEDULE_LIST_FIELDS:
        if value is None:
            return []
        if isinstance(value, (list, tuple)):
            return [int(x) for x in value]
        return [int(value)]
    return value


def _remote_job_matches_built_payload(
    remote: dict[str, Any], *, built: dict[str, Any], dispatch_body: dict[str, Any]
) -> bool:
    """True when live cron-job.org job matches our intended upsert (incl. dispatch body).

    ``GET /jobs`` list entries omit ``extendedData`` (cron-job.org REST docs); without
    ``extendedData.body`` this never matches in production — we do not add per-job GETs.
    """
    job = built["job"]
    if remote.get("url") != job["url"]:
        return False
    if bool(remote.get("enabled", True)) != bool(job["enabled"]):
        return False
    if int(remote.get("requestMethod") or REQUEST_METHOD_POST) != int(job["requestMethod"]):
        return False
    remote_schedule = remote.get("schedule") or {}
    built_schedule = job["schedule"]
    for field in ("timezone", "expiresAt", "hours", "minutes", "mdays", "months", "wdays"):
        remote_val = _normalize_schedule_field(field, remote_schedule.get(field))
        built_val = _normalize_schedule_field(field, built_schedule.get(field))
        if remote_val != built_val:
            return False
    ext = remote.get("extendedData") or {}
    raw_body = ext.get("body")
    if not raw_body:
        return False
    try:
        parsed = json.loads(raw_body)
    except json.JSONDecodeError:
        return False
    return parsed == dispatch_body


def _cronjob_request(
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
            kind = "bare 429" if bare else "429 (Retry-After)"
            print(
                f"cron-job.org {kind} on {method} {path}; "
                f"one short retry in {wait:.0f}s "
                f"(attempt {attempt}/{_CRONJOB_429_MAX_ATTEMPTS}), then abort if still 429",
                file=sys.stderr,
            )
            time.sleep(wait)
    raise CronJobRateLimitedError(method, path, detail=last_detail)


def _list_jobs(api_key: str) -> list[dict[str, Any]]:
    from value_investor.cron_job_org_state import merge_job_ids_from_cron_list

    payload = _cronjob_request("GET", "/jobs", api_key=api_key)
    jobs = list(payload.get("jobs") or [])
    merge_job_ids_from_cron_list(jobs)
    return jobs


def _seed_known_jobs(specs: list[CronJobSpec]) -> dict[str, dict[str, Any]]:
    """Build title→job stubs from KNOWN_JOB_IDS for selected specs."""
    out: dict[str, dict[str, Any]] = {}
    for spec in specs:
        job_id = KNOWN_JOB_IDS.get(spec.key)
        if job_id is not None:
            out[spec.title] = {"title": spec.title, "jobId": job_id}
    return out


def _all_selected_have_known_ids(specs: list[CronJobSpec]) -> bool:
    return bool(specs) and all(spec.key in KNOWN_JOB_IDS for spec in specs)


def _spare_sprint_job(spec: CronJobSpec) -> bool:
    """Spare-stream cron keys stay enabled when the seated backlog is empty.

    Stream 1 uses the idle slot to screen catalogue names. Stream 2 uses it to
    ingest queued buys. Turning the cron-job.org job off because
    ``ingest_parallel_sprint`` / ``_2`` is empty skips that walk. Euro and
    maintenance gates are unchanged.
    """
    return spec.key.startswith("library-ingest-sprint-2-") or spec.key.startswith(
        "library-ingest-sprint-"
    )


def _job_enabled(spec: CronJobSpec) -> bool:
    if _spare_sprint_job(spec):
        return True
    euro_keys = {
        "euro-ingest-loop-morning": "morning",
        "euro-ingest-loop-afternoon": "afternoon",
        "euro-ingest-loop-midafternoon": "midafternoon",
        "euro-ingest-loop-evening": "evening",
        "orchestrator-ladder-weekday": "ladder_weekday",
        "library-ingest-maintenance": "maintenance",
        "library-ingest-maintenance-afternoon": "maintenance_afternoon",
        "library-ingest-maintenance-midafternoon": "maintenance_midafternoon",
        "library-ingest-maintenance-evening": "maintenance_evening",
    }
    slot = euro_keys.get(spec.key)
    if slot is None:
        return True
    return bool(_euro_dispatch_enabled().get(slot))


def _build_job_payload(spec: CronJobSpec, gh_pat: str) -> dict[str, Any]:
    return {
        "job": {
            "title": spec.title,
            "url": spec.url,
            "enabled": _job_enabled(spec),
            "saveResponses": True,
            "requestMethod": REQUEST_METHOD_POST,
            "schedule": {
                "timezone": "UTC",
                "expiresAt": 0,
                "hours": list(spec.hours),
                "minutes": list(spec.minutes),
                "mdays": list(spec.mdays),
                "months": list(spec.months),
                "wdays": list(spec.wdays),
            },
            "extendedData": {
                "headers": {
                    "Accept": "application/vnd.github+json",
                    "Authorization": f"Bearer {gh_pat}",
                },
                "body": json.dumps(spec.dispatch_body),
            },
        }
    }


def import_job(
    spec: CronJobSpec,
    *,
    api_key: str,
    gh_pat: str,
    dry_run: bool = False,
    existing_by_title: dict[str, dict[str, Any]] | None = None,
    committed_hashes: dict[str, str] | None = None,
) -> dict[str, Any]:
    payload = _build_job_payload(spec, gh_pat)
    if dry_run:
        return {"action": "upsert", "title": spec.title, "payload": payload}

    dispatch_body = json.loads(payload["job"]["extendedData"]["body"])
    hashes = committed_hashes if committed_hashes is not None else _load_committed_payload_hashes()
    live: dict[str, Any] | None = None

    existing = existing_by_title
    if existing is None:
        existing = {job.get("title"): job for job in _list_jobs(api_key)}
        for title, stub in _seed_known_jobs([spec]).items():
            existing.setdefault(title, stub)
    current = existing.get(spec.title)
    if current and current.get("jobId") and current.get("url"):
        live = current
    if not current or not current.get("jobId"):
        known_id = KNOWN_JOB_IDS.get(spec.key)
        if known_id is not None:
            current = {"title": spec.title, "jobId": known_id}
            existing[spec.title] = current

    if live and _remote_job_matches_built_payload(live, built=payload, dispatch_body=dispatch_body):
        return {
            "action": "skipped",
            "title": spec.title,
            "jobId": live.get("jobId"),
            "enabled": bool(payload["job"]["enabled"]),
        }

    last_applied_hash = hashes.get(spec.key)
    intended_hash = _committed_fingerprint_placeholder(spec)
    if last_applied_hash and last_applied_hash == intended_hash:
        return {
            "action": "skipped",
            "title": spec.title,
            "jobId": (current or {}).get("jobId"),
            "enabled": bool(payload["job"]["enabled"]),
        }

    if current and current.get("jobId"):
        _cronjob_request(
            "PATCH",
            f"/jobs/{current['jobId']}",
            api_key=api_key,
            payload=payload,
        )
        if committed_hashes is not None:
            _record_last_applied_payload(committed_hashes, spec.key, intended_hash)
        return {
            "action": "updated",
            "title": spec.title,
            "jobId": current["jobId"],
            "enabled": bool(payload["job"]["enabled"]),
            "applied_payload_sha256": intended_hash,
        }

    created = _cronjob_request("PUT", "/jobs", api_key=api_key, payload=payload)
    job_id = created.get("jobId")
    if job_id is not None:
        existing[spec.title] = {"title": spec.title, "jobId": job_id}
    if committed_hashes is not None:
        _record_last_applied_payload(committed_hashes, spec.key, intended_hash)
    return {
        "action": "created",
        "title": spec.title,
        "jobId": job_id,
        "enabled": bool(payload["job"]["enabled"]),
        "applied_payload_sha256": intended_hash,
    }


def disable_legacy_ingest_jobs(
    *,
    api_key: str,
    dry_run: bool = False,
    existing_by_title: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Disable superseded Mon/Wed/Fri ingest crons that double-fire with weekday jobs."""
    results: list[dict[str, Any]] = []
    if LEGACY_ALL_DISABLED and not dry_run:
        return [
            {
                "action": "already_disabled",
                "title": title,
                "jobId": KNOWN_LEGACY_JOB_IDS.get(title),
            }
            for title in _LEGACY_INGEST_TITLES_TO_DISABLE
        ]
    if dry_run and not api_key:
        return [
            {"action": "would_disable", "title": title, "jobId": None}
            for title in _LEGACY_INGEST_TITLES_TO_DISABLE
        ]
    existing = existing_by_title
    if existing is None:
        existing = {job.get("title"): job for job in _list_jobs(api_key)}
    for title in _LEGACY_INGEST_TITLES_TO_DISABLE:
        current = existing.get(title)
        if (not current or not current.get("jobId")) and title in KNOWN_LEGACY_JOB_IDS:
            current = {
                "title": title,
                "jobId": KNOWN_LEGACY_JOB_IDS[title],
                "enabled": False,
            }
        if not current or not current.get("jobId"):
            results.append({"action": "missing", "title": title})
            continue
        if not current.get("enabled", True):
            results.append(
                {"action": "already_disabled", "title": title, "jobId": current["jobId"]}
            )
            continue
        if dry_run:
            results.append({"action": "would_disable", "title": title, "jobId": current["jobId"]})
            continue
        payload = {
            "job": {
                "title": title,
                "url": current.get("url"),
                "enabled": False,
                "saveResponses": bool(current.get("saveResponses", True)),
                "requestMethod": int(current.get("requestMethod") or REQUEST_METHOD_POST),
                "schedule": current.get("schedule") or {},
                "extendedData": current.get("extendedData") or {},
            }
        }
        _cronjob_request(
            "PATCH",
            f"/jobs/{current['jobId']}",
            api_key=api_key,
            payload=payload,
        )
        results.append({"action": "disabled", "title": title, "jobId": current["jobId"]})
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Import cron-job.org production schedules")
    parser.add_argument("--all", action="store_true", help="Import every production job")
    parser.add_argument(
        "--job", action="append", dest="jobs", help="Import one job key (repeatable)"
    )
    parser.add_argument(
        "--disable-legacy-ingest",
        action="store_true",
        help="Disable superseded library/FTSE ingest cron job titles",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="Print payloads without calling cron-job.org"
    )
    parser.add_argument("--json", action="store_true", help="Emit machine-readable results")
    args = parser.parse_args(argv)

    from value_investor import cron_job_org_state as _cron_state

    _cron_state._STATE_PATH = _IMPORT_STATE_JSON

    api_key = os.environ.get("CRONJOB_API_KEY", "").strip()
    if not args.dry_run and not api_key:
        print("CRONJOB_API_KEY is required (cron-job.org → Settings → API)", file=sys.stderr)
        return 1

    specs = {spec.key: spec for spec in _job_specs()}
    selected: list[CronJobSpec] = []
    if args.all:
        selected = list(specs.values())
    elif args.jobs:
        missing = [key for key in args.jobs if key not in specs]
        if missing:
            print(f"Unknown job key(s): {', '.join(missing)}", file=sys.stderr)
            print(f"Known keys: {', '.join(sorted(specs))}", file=sys.stderr)
            return 1
        selected = [specs[key] for key in args.jobs]
    elif not args.disable_legacy_ingest:
        parser.error("pass --all, --disable-legacy-ingest, or at least one --job")

    gh_pat = ""
    if selected:
        if args.dry_run:
            gh_pat = resolve_workflow_dispatch_pat() or "github_pat_dry_run_placeholder"
        else:
            try:
                gh_pat = require_workflow_dispatch_pat()
            except RuntimeError as exc:
                print(str(exc), file=sys.stderr)
                return 1

    committed_hashes = _load_committed_payload_hashes()
    need_list_for_legacy = bool(args.disable_legacy_ingest and not LEGACY_ALL_DISABLED)
    existing_by_title: dict[str, dict[str, Any]] | None = None
    if selected and not args.dry_run:
        known = _seed_known_jobs(selected)
        skip_list = _all_selected_have_known_ids(selected) and not need_list_for_legacy
        try:
            if skip_list:
                print(
                    "Skipping GET /jobs — using committed jobIds for: "
                    + ", ".join(f"{s.key}={KNOWN_JOB_IDS[s.key]}" for s in selected),
                    file=sys.stderr,
                )
                existing_by_title = dict(known)
            else:
                existing_by_title = {job.get("title"): job for job in _list_jobs(api_key)}
                for title, stub in known.items():
                    existing_by_title.setdefault(title, stub)
                if args.disable_legacy_ingest:
                    for title, job_id in KNOWN_LEGACY_JOB_IDS.items():
                        existing_by_title.setdefault(title, {"title": title, "jobId": job_id})
        except CronJobRateLimitedError as exc:
            print(str(exc), file=sys.stderr)
            return EXIT_RATE_LIMITED

    results: list[dict[str, Any]] = []
    exit_code = 0
    state_hashes = committed_hashes if not args.dry_run else None
    try:
        for spec in selected:
            results.append(
                import_job(
                    spec,
                    api_key=api_key,
                    gh_pat=gh_pat,
                    dry_run=args.dry_run,
                    existing_by_title=existing_by_title,
                    committed_hashes=state_hashes,
                )
            )
        if args.disable_legacy_ingest:
            results.extend(
                disable_legacy_ingest_jobs(
                    api_key=api_key,
                    dry_run=args.dry_run,
                    existing_by_title=existing_by_title,
                )
            )
    except CronJobRateLimitedError as exc:
        print(str(exc), file=sys.stderr)
        exit_code = EXIT_RATE_LIMITED
    finally:
        if state_hashes and _write_committed_payload_hashes(state_hashes):
            try:
                label = str(_IMPORT_STATE_JSON.relative_to(_REPO_ROOT))
            except ValueError:
                label = str(_IMPORT_STATE_JSON)
            print(f"Flushed last-applied fingerprints to {label}", file=sys.stderr)

    if exit_code != 0:
        return exit_code

    if args.dry_run:
        print(json.dumps(results, indent=2))
    elif args.json:
        print(
            json.dumps(
                {
                    "results": results,
                    "cron_api_calls": CronApiCallCounter.count,
                },
                indent=2,
            )
        )
    else:
        for row in results:
            title = row.get("title", "?")
            enabled = row.get("enabled")
            enabled_bit = "" if enabled is None else f" enabled={str(bool(enabled)).lower()}"
            print(f"{row['action']}: {title} (jobId={row.get('jobId', '?')}{enabled_bit})")
        from value_investor.cron_job_org_state import record_api_usage

        run_calls, daily = record_api_usage(CronApiCallCounter.count)
        print(
            f"cron-job.org API calls this run: {run_calls} (daily total {daily})",
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
