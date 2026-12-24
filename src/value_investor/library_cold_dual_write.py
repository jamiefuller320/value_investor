"""Dual-write library cold blobs to S3 and refresh the committed manifest (L760 PR5).

Uploads content-addressed objects under ``{BACKUP_S3_URI}ftse-library-cold/objects/sha256/…``,
skips keys that already exist (S3 prefix listing + per-run confirmations), never deletes.
Builds ``remote_manifest.json`` via the active cohort resolver. Missing ``BACKUP_S3_URI`` or
``AWS_*`` secrets skip cleanly (exit 0). Long runs stop before the GHA job timeout, write
incremental manifest/status, and optionally checkpoint-push to git during upload.
Use ``--probe-only`` (or workflow ``probe_only``) for a list/put/get IAM smoke test only.
"""

from __future__ import annotations

import argparse
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlparse

from value_investor.data_backup import sha256_file
from value_investor.library_cold_dual_write_git import (
    CheckpointPushResult,
    push_dual_write_checkpoint,
)
from value_investor.library_cold_store import backup_s3_uri, library_cold_uri
from value_investor.library_remote_manifest import (
    DEFAULT_MANIFEST_PATH,
    LibraryRemoteManifest,
    LibraryRemoteObject,
    compute_stats,
    content_addressed_s3_key,
    load_manifest,
    new_generation_id,
)
from value_investor.library_remote_manifest_ops import (
    build_manifest_from_disk,
    git_ref_hint,
    iter_cold_library_files,
)
from value_investor.storage import read_json, write_json

DEFAULT_STATUS_PATH = Path("docs/data/library_cold_dual_write.json")
SCHEMA_VERSION = 1
DEFAULT_LIBRARY_ROOT = Path("docs/data/library")

DEFAULT_JOB_TIMEOUT_MINUTES = 120
DEFAULT_JOB_END_RESERVE_MINUTES = 25
DEFAULT_CHECKPOINT_INTERVAL_SECONDS = 20 * 60
DEFAULT_CHECKPOINT_EVERY_KEYS = 500
NIGHTLY_CRON_SCHEDULE = "45 4 * * *"
# cron-job.org primary fires at :00; GitHub schedule backup is offset to :15 (see workflow).
CATCHUP_CRON_SCHEDULE = "0 */3 * * *"
CATCHUP_BACKUP_CRON_SCHEDULE = "15 */3 * * *"
CATCHUP_CRON_SCHEDULES = frozenset({CATCHUP_CRON_SCHEDULE, CATCHUP_BACKUP_CRON_SCHEDULE})


class S3HeadPutClient(Protocol):
    def head_object(self, *, Bucket: str, Key: str) -> dict[str, Any]: ...

    def put_object(self, *, Bucket: str, Key: str, Body: bytes) -> dict[str, Any]: ...

    def get_paginator(self, operation_name: str) -> Any: ...


class S3ProbeClient(Protocol):
    def list_objects_v2(self, *, Bucket: str, Prefix: str, MaxKeys: int = 1) -> dict[str, Any]: ...

    def put_object(self, *, Bucket: str, Key: str, Body: bytes) -> dict[str, Any]: ...

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]: ...


@dataclass(frozen=True)
class UploadResumeCursor:
    """Persisted scan position for library cold dual-write upload walks."""

    file_index: int
    keys_done_cumulative: int
    unique_keys_total: int
    anchor_rel_path: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "file_index": self.file_index,
            "keys_done_cumulative": self.keys_done_cumulative,
            "unique_keys_total": self.unique_keys_total,
            "anchor_rel_path": self.anchor_rel_path,
        }

    @classmethod
    def from_payload(cls, raw: Any) -> UploadResumeCursor | None:
        if not isinstance(raw, dict):
            return None
        try:
            file_index = int(raw.get("file_index"))
            keys_done_cumulative = int(raw.get("keys_done_cumulative"))
            unique_keys_total = int(raw.get("unique_keys_total"))
        except (TypeError, ValueError):
            return None
        anchor = raw.get("anchor_rel_path")
        anchor_rel = str(anchor).strip() if anchor else None
        return cls(
            file_index=file_index,
            keys_done_cumulative=keys_done_cumulative,
            unique_keys_total=unique_keys_total,
            anchor_rel_path=anchor_rel or None,
        )


def _rel_path_in_library(path: Path, library_root: Path) -> str:
    return path.relative_to(library_root.resolve()).as_posix()


def index_for_anchor_rel_path(
    files: list[Path],
    *,
    library_root: Path,
    anchor_rel_path: str,
) -> int | None:
    matches = [
        idx
        for idx, path in enumerate(files)
        if _rel_path_in_library(path, library_root) == anchor_rel_path
    ]
    if not matches:
        return None
    return matches[0]


def upload_tour_file_indices(start_file_index: int, file_count: int) -> list[int]:
    """Indices to visit in one full catalog tour (forward leg then wrap to ``start``)."""
    if file_count <= 0:
        return []
    start = start_file_index % file_count
    return list(range(start, file_count)) + list(range(0, start))


def resolve_upload_resume(
    *,
    stored_cursor: Any,
    files: list[Path],
    library_root: Path,
    unique_keys_total: int,
    prior_sync_complete: bool | None,
) -> tuple[int, int, UploadResumeCursor | None]:
    """Return ``(start_file_index, keys_done_baseline, validated_cursor)``.

    Position is resolved from ``anchor_rel_path`` in the current sorted file list.
    Invalid cursors (missing anchor, bad payload) fall back to a full walk from file zero.
    ``unique_keys_total`` is accepted for reporting continuity only — growth does not invalidate.
    """
    _ = unique_keys_total
    if prior_sync_complete is True:
        return 0, 0, None
    cursor = UploadResumeCursor.from_payload(stored_cursor)
    if cursor is None:
        return 0, 0, None
    if cursor.keys_done_cumulative < 0:
        return 0, 0, None
    root = library_root.resolve()
    if cursor.anchor_rel_path:
        found = index_for_anchor_rel_path(
            files,
            library_root=root,
            anchor_rel_path=cursor.anchor_rel_path,
        )
        if found is None:
            return 0, 0, None
        return found, max(0, cursor.keys_done_cumulative), cursor
    if cursor.file_index < 0 or cursor.file_index >= len(files):
        return 0, 0, None
    return cursor.file_index, max(0, cursor.keys_done_cumulative), cursor


@dataclass(frozen=True)
class UploadSummary:
    configured: bool
    ok: bool
    skipped: bool
    reason: str | None
    files_considered: int
    unique_keys_total: int
    keys_uploaded: int
    keys_skipped: int
    keys_done: int
    bytes_uploaded: int
    complete: bool
    stopped_early: bool
    stop_reason: str | None
    errors: tuple[str, ...]
    confirmed_s3_keys: frozenset[str] = frozenset()
    listed_s3_keys_count: int = 0
    keys_done_cumulative: int = 0
    resume_from_file_index: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "configured": self.configured,
            "ok": self.ok,
            "skipped": self.skipped,
            "reason": self.reason,
            "files_considered": self.files_considered,
            "unique_keys_total": self.unique_keys_total,
            "keys_uploaded": self.keys_uploaded,
            "keys_skipped": self.keys_skipped,
            "keys_done": self.keys_done,
            "keys_done_cumulative": self.keys_done_cumulative,
            "resume_from_file_index": self.resume_from_file_index,
            "bytes_uploaded": self.bytes_uploaded,
            "complete": self.complete,
            "stopped_early": self.stopped_early,
            "stop_reason": self.stop_reason,
            "errors": list(self.errors),
            "confirmed_s3_keys_count": len(self.confirmed_s3_keys),
            "listed_s3_keys_count": self.listed_s3_keys_count,
        }


def upload_cursor_from_summary(
    summary: UploadSummary,
    *,
    next_file_index: int,
    anchor_rel_path: str | None,
) -> dict[str, Any] | None:
    if summary.complete:
        return None
    return {
        "file_index": next_file_index,
        "keys_done_cumulative": summary.keys_done_cumulative,
        "unique_keys_total": summary.unique_keys_total,
        "anchor_rel_path": anchor_rel_path,
    }


@dataclass
class CheckpointCadence:
    """Trigger when either interval seconds or key count threshold is reached."""

    interval_seconds: float
    every_keys: int
    _last_checkpoint_monotonic: float
    _keys_at_last: int

    @classmethod
    def from_env(cls) -> CheckpointCadence:
        seconds = _env_float("LIBRARY_COLD_CHECKPOINT_SECONDS", DEFAULT_CHECKPOINT_INTERVAL_SECONDS)
        keys = _env_int("LIBRARY_COLD_CHECKPOINT_KEYS", DEFAULT_CHECKPOINT_EVERY_KEYS)
        now = time.monotonic()
        return cls(
            interval_seconds=max(1.0, seconds),
            every_keys=max(1, keys),
            _last_checkpoint_monotonic=now,
            _keys_at_last=0,
        )

    def should_checkpoint(self, keys_done: int) -> bool:
        if keys_done <= self._keys_at_last:
            return False
        if self.every_keys > 0 and (keys_done - self._keys_at_last) >= self.every_keys:
            return True
        elapsed = time.monotonic() - self._last_checkpoint_monotonic
        return elapsed >= self.interval_seconds

    def mark_checkpoint(self, keys_done: int) -> None:
        self._last_checkpoint_monotonic = time.monotonic()
        self._keys_at_last = keys_done


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def default_max_upload_seconds() -> float:
    explicit = _env_float("LIBRARY_COLD_MAX_UPLOAD_SECONDS", 0.0)
    if explicit > 0:
        return explicit
    timeout_min = _env_float("LIBRARY_COLD_JOB_TIMEOUT_MINUTES", DEFAULT_JOB_TIMEOUT_MINUTES)
    reserve_min = _env_float(
        "LIBRARY_COLD_JOB_END_RESERVE_MINUTES", DEFAULT_JOB_END_RESERVE_MINUTES
    )
    return max(60.0, (timeout_min - reserve_min) * 60.0)


def upload_deadline_epoch(*, max_upload_seconds: float | None = None) -> float | None:
    """Wall-clock deadline for the upload loop (seconds since epoch).

    When ``GITHUB_RUN_STARTED_AT`` is set (GitHub Actions), deadline is job start plus
    timeout minus end reserve. Otherwise uses ``now + default_max_upload_seconds()``.
    """
    reserve_sec = _env_float(
        "LIBRARY_COLD_JOB_END_RESERVE_SECONDS",
        DEFAULT_JOB_END_RESERVE_MINUTES * 60.0,
    )
    timeout_sec = _env_float(
        "LIBRARY_COLD_JOB_TIMEOUT_SECONDS",
        DEFAULT_JOB_TIMEOUT_MINUTES * 60.0,
    )
    started_raw = os.environ.get("GITHUB_RUN_STARTED_AT", "").strip()
    if started_raw:
        try:
            started = datetime.fromisoformat(started_raw.replace("Z", "+00:00"))
            return started.timestamp() + timeout_sec - reserve_sec
        except ValueError:
            pass
    seconds = max_upload_seconds if max_upload_seconds is not None else default_max_upload_seconds()
    if seconds <= 0:
        return None
    return time.time() + seconds


def s3_credentials_configured() -> bool:
    return bool(
        os.environ.get("AWS_ACCESS_KEY_ID", "").strip()
        and os.environ.get("AWS_SECRET_ACCESS_KEY", "").strip()
    )


def s3_upload_configured(explicit_backup: str | None = None) -> tuple[bool, str | None]:
    if backup_s3_uri(explicit_backup) is None:
        return False, "BACKUP_S3_URI not set"
    if not s3_credentials_configured():
        return False, "AWS credentials not configured"
    if library_cold_uri(explicit_backup) is None:
        return False, "library cold URI invalid"
    return True, None


def bucket_and_key(bucket_prefix: str, manifest_s3_key: str) -> tuple[str, str]:
    parsed = urlparse(bucket_prefix.rstrip("/") + "/")
    bucket = parsed.netloc
    base = (parsed.path or "/").lstrip("/")
    rel = str(manifest_s3_key).lstrip("/")
    key = f"{base}/{rel}" if base else rel
    return bucket, key.replace("//", "/")


def s3_bucket_and_prefix(uri: str) -> tuple[str, str]:
    """Return ``(bucket, key_prefix)`` for an ``s3://`` URI (prefix ends with ``/``)."""
    parsed = urlparse(uri.rstrip("/") + "/")
    bucket = parsed.netloc
    base = (parsed.path or "/").lstrip("/")
    prefix = f"{base}/" if base else ""
    return bucket, prefix


def full_key_to_manifest_s3_key(full_key: str, base_path_prefix: str) -> str | None:
    base = base_path_prefix.rstrip("/")
    if base:
        needle = f"{base}/"
        if not full_key.startswith(needle):
            return None
        rel = full_key[len(needle) :]
    else:
        rel = full_key.lstrip("/")
    if rel.startswith("objects/sha256/"):
        return rel
    return None


def list_confirmed_manifest_s3_keys(client: S3HeadPutClient, bucket_prefix: str) -> frozenset[str]:
    """List existing content-addressed keys under ``objects/sha256/`` (manifest ``s3_key`` form)."""
    bucket, base = s3_bucket_and_prefix(bucket_prefix)
    base_trim = base.rstrip("/")
    list_prefix = f"{base_trim}/objects/sha256/" if base_trim else "objects/sha256/"
    base_for_strip = base_trim
    keys: set[str] = set()
    paginator = client.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix=list_prefix):
        for row in page.get("Contents") or []:
            full_key = row.get("Key")
            if not full_key:
                continue
            manifest_key = full_key_to_manifest_s3_key(str(full_key), base_for_strip)
            if manifest_key:
                keys.add(manifest_key)
    return frozenset(keys)


@dataclass(frozen=True)
class ProbeStepResult:
    step: str
    ok: bool
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {"step": self.step, "ok": self.ok, "detail": self.detail}


def probe_marker_body(run_id: str) -> bytes:
    return f"ftse-library-cold-probe\n{run_id}\n".encode()


BOTO3_MISSING_DETAIL = "boto3 package not installed (pip install -e '.[s3]' or bash scripts/gha_pip_install.sh -e '.[s3]')"


def create_s3_client() -> tuple[Any | None, str | None]:
    """Return ``(s3_client, error_detail)``; client is None when boto3 is not installed."""
    try:
        import boto3
    except ModuleNotFoundError:
        return None, BOTO3_MISSING_DETAIL
    return boto3.client("s3"), None


def run_cold_store_s3_probe(
    *,
    run_id: str | None = None,
    explicit_backup: str | None = None,
    client: S3ProbeClient | None = None,
) -> dict[str, Any]:
    """List cold prefix, write ``_probe/<run_id>.txt``, read it back (no bulk upload)."""
    rid = str(
        run_id or os.environ.get("GITHUB_RUN_ID") or datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    ).strip()
    steps: list[ProbeStepResult] = []
    configured, reason = s3_upload_configured(explicit_backup)
    if not configured:
        steps.append(ProbeStepResult("configure", False, reason or "not configured"))
        return _probe_result(steps, rid, library_cold_uri(explicit_backup))

    cold_uri = library_cold_uri(explicit_backup)
    assert cold_uri is not None
    bucket, prefix = s3_bucket_and_prefix(cold_uri)
    marker_key = f"{prefix}_probe/{rid}.txt"

    if client is None:
        client, boto_err = create_s3_client()
        if client is None:
            steps.append(ProbeStepResult("boto3", False, boto_err or BOTO3_MISSING_DETAIL))
            return _probe_result(steps, rid, cold_uri)

    try:
        listing = client.list_objects_v2(Bucket=bucket, Prefix=prefix, MaxKeys=5)
        count = int(listing.get("KeyCount") or 0)
        steps.append(
            ProbeStepResult(
                "list_prefix",
                True,
                f"list s3://{bucket}/{prefix} ok (KeyCount>={count})",
            )
        )
    except Exception as exc:
        steps.append(ProbeStepResult("list_prefix", False, str(exc)[:400]))
        return _probe_result(steps, rid, cold_uri)

    body = probe_marker_body(rid)
    try:
        client.put_object(Bucket=bucket, Key=marker_key, Body=body)
        steps.append(
            ProbeStepResult(
                "put_marker",
                True,
                f"wrote s3://{bucket}/{marker_key} ({len(body)} bytes)",
            )
        )
    except Exception as exc:
        steps.append(ProbeStepResult("put_marker", False, str(exc)[:400]))
        return _probe_result(steps, rid, cold_uri)

    try:
        response = client.get_object(Bucket=bucket, Key=marker_key)
        payload = response["Body"].read()
        ok = payload == body
        detail = (
            f"read s3://{bucket}/{marker_key} ({len(payload)} bytes)"
            if ok
            else f"read mismatch: expected {len(body)} bytes, got {len(payload)}"
        )
        steps.append(ProbeStepResult("get_marker", ok, detail))
    except Exception as exc:
        steps.append(ProbeStepResult("get_marker", False, str(exc)[:400]))

    return _probe_result(steps, rid, cold_uri)


def _probe_result(
    steps: list[ProbeStepResult],
    run_id: str,
    cold_uri: str | None,
) -> dict[str, Any]:
    overall = all(step.ok for step in steps) and bool(steps)
    return {
        "probe": True,
        "run_id": run_id,
        "cold_uri": cold_uri,
        "ok": overall,
        "steps": [step.to_dict() for step in steps],
    }


def print_probe_report(result: dict[str, Any]) -> None:
    for row in result.get("steps") or []:
        status = "PASS" if row.get("ok") else "FAIL"
        print(f"PROBE {row.get('step')}: {status} — {row.get('detail')}")
    overall = "PASS" if result.get("ok") else "FAIL"
    print(f"PROBE overall: {overall}")


def print_sync_report(outcome: dict[str, Any]) -> None:
    upload = outcome.get("upload") or {}
    if not upload.get("configured"):
        print(f"SYNC configure: PASS — skipped ({upload.get('reason')})")
        print("SYNC overall: PASS")
        return
    print("SYNC configure: PASS — S3 dual-write configured")
    reason = upload.get("reason")
    if reason and "boto3" in str(reason).lower():
        print(f"SYNC boto3: FAIL — {reason}")
        print("SYNC overall: FAIL")
        return
    print("SYNC boto3: PASS — client available")
    if upload.get("ok"):
        complete = upload.get("complete")
        stopped = upload.get("stopped_early")
        print(
            "SYNC upload: PASS — "
            f"uploaded_keys={upload.get('keys_uploaded')} "
            f"skipped_keys={upload.get('keys_skipped')} "
            f"keys_done={upload.get('keys_done')}/{upload.get('unique_keys_total')} "
            f"keys_done_cumulative={upload.get('keys_done_cumulative')} "
            f"bytes={upload.get('bytes_uploaded')} "
            f"complete={complete} "
            f"stopped_early={stopped} "
            f"manifest_objects={outcome.get('manifest_object_count')}"
        )
        print("SYNC overall: PASS")
        return
    errors = upload.get("errors") or []
    err_snip = "; ".join(str(row) for row in errors[:3]) if errors else "upload failed"
    print(f"SYNC upload: FAIL — {err_snip}")
    print("SYNC overall: FAIL")


def _object_exists(client: S3HeadPutClient, bucket: str, key: str) -> bool:
    try:
        client.head_object(Bucket=bucket, Key=key)
        return True
    except OSError:
        raise
    except Exception as exc:
        response = getattr(exc, "response", None)
        if isinstance(response, dict):
            code = response.get("Error", {}).get("Code")
            if code in ("404", "NoSuchKey", "NotFound"):
                return False
        try:
            from botocore.exceptions import ClientError

            if isinstance(exc, ClientError):
                code = exc.response.get("Error", {}).get("Code")
                if code in ("404", "NoSuchKey", "NotFound"):
                    return False
        except ImportError:
            pass
        raise


def count_unique_content_keys(library_root: Path) -> int:
    root = Path(library_root).resolve()
    seen: set[str] = set()
    for path in iter_cold_library_files(root):
        try:
            digest = sha256_file(path)
            seen.add(content_addressed_s3_key(digest))
        except (OSError, ValueError):
            continue
    return len(seen)


def upload_cold_blobs(
    library_root: Path,
    *,
    bucket_prefix: str,
    client: S3HeadPutClient,
    existing_keys: frozenset[str] | None = None,
    upload_deadline_epoch: float | None = None,
    cadence: CheckpointCadence | None = None,
    on_checkpoint: Callable[[UploadSummary, int, str | None], None] | None = None,
    start_file_index: int = 0,
    keys_done_baseline: int = 0,
    resume_from_file_index: int = 0,
) -> tuple[UploadSummary, int, str | None]:
    """Upload every cold candidate file (content-addressed). Skips existing keys.

    Returns ``(summary, next_file_index, anchor_rel_path)`` for persisting ``upload_cursor``.
    """
    root = Path(library_root).resolve()
    errors: list[str] = []
    keys_uploaded = 0
    keys_skipped = 0
    bytes_uploaded = 0
    seen_keys: set[str] = set()
    confirmed_manifest_keys: set[str] = set()
    if existing_keys is not None:
        confirmed_manifest_keys.update(existing_keys)
    listed_count = len(existing_keys) if existing_keys is not None else 0
    files = iter_cold_library_files(root)
    unique_keys_total = count_unique_content_keys(root)
    stopped_early = False
    stop_reason: str | None = None
    use_listing = existing_keys is not None  # includes empty listing (no HEAD per object)
    file_count = len(files)
    start_idx = 0 if file_count == 0 else max(0, min(start_file_index, file_count - 1))
    if file_count == 0:
        start_idx = 0
    tour = upload_tour_file_indices(start_idx, file_count)
    next_file_index = start_idx
    tour_completed = file_count == 0
    file_errors: dict[int, str] = {}

    def _anchor_at(index: int) -> str | None:
        if index < 0 or index >= len(files):
            return None
        return _rel_path_in_library(files[index], root)

    def _sync_errors() -> None:
        errors.clear()
        for idx in sorted(file_errors):
            errors.append(file_errors[idx])

    def _summary() -> UploadSummary:
        keys_done = keys_uploaded + keys_skipped
        keys_done_cumulative = keys_done_baseline + keys_done
        _sync_errors()
        complete = (
            tour_completed
            and not stopped_early
            and not file_errors
            and (file_count > 0 or not errors)
        )
        if file_count == 0 and not stopped_early:
            complete = True
        return UploadSummary(
            configured=True,
            ok=not file_errors,
            skipped=False,
            reason=None,
            files_considered=file_count,
            unique_keys_total=unique_keys_total,
            keys_uploaded=keys_uploaded,
            keys_skipped=keys_skipped,
            keys_done=keys_done,
            keys_done_cumulative=keys_done_cumulative,
            resume_from_file_index=resume_from_file_index,
            bytes_uploaded=bytes_uploaded,
            complete=complete,
            stopped_early=stopped_early,
            stop_reason=stop_reason,
            errors=tuple(errors),
            confirmed_s3_keys=frozenset(confirmed_manifest_keys),
            listed_s3_keys_count=listed_count,
        )

    def _maybe_checkpoint() -> None:
        if on_checkpoint is None or cadence is None:
            return
        summary = _summary()
        if not cadence.should_checkpoint(summary.keys_done):
            return
        on_checkpoint(summary, next_file_index, _anchor_at(next_file_index))
        cadence.mark_checkpoint(summary.keys_done)

    for tour_pos, file_index in enumerate(tour):
        path = files[file_index]
        if upload_deadline_epoch is not None and time.time() >= upload_deadline_epoch:
            stopped_early = True
            stop_reason = "upload_time_budget"
            next_file_index = file_index
            break
        try:
            digest = sha256_file(path)
            s3_key = content_addressed_s3_key(digest)
        except (OSError, ValueError) as exc:
            file_errors[file_index] = f"{path}: {exc}"
            next_file_index = (
                tour[tour_pos + 1] if tour_pos + 1 < len(tour) else start_idx
            )
            continue
        bucket, full_key = bucket_and_key(bucket_prefix, s3_key)
        if s3_key in seen_keys:
            file_errors.pop(file_index, None)
            next_file_index = tour[tour_pos + 1] if tour_pos + 1 < len(tour) else start_idx
            continue
        seen_keys.add(s3_key)
        try:
            if s3_key in confirmed_manifest_keys:
                keys_skipped += 1
                file_errors.pop(file_index, None)
                _maybe_checkpoint()
                next_file_index = (
                    tour[tour_pos + 1] if tour_pos + 1 < len(tour) else start_idx
                )
                continue
            if use_listing:
                payload = path.read_bytes()
                client.put_object(Bucket=bucket, Key=full_key, Body=payload)
                keys_uploaded += 1
                bytes_uploaded += len(payload)
                confirmed_manifest_keys.add(s3_key)
            elif _object_exists(client, bucket, full_key):
                keys_skipped += 1
                confirmed_manifest_keys.add(s3_key)
            else:
                payload = path.read_bytes()
                client.put_object(Bucket=bucket, Key=full_key, Body=payload)
                keys_uploaded += 1
                bytes_uploaded += len(payload)
                confirmed_manifest_keys.add(s3_key)
            file_errors.pop(file_index, None)
            _maybe_checkpoint()
        except Exception as exc:
            file_errors[file_index] = f"{full_key}: {exc}"[:500]
        next_file_index = tour[tour_pos + 1] if tour_pos + 1 < len(tour) else start_idx
    else:
        tour_completed = True
        if file_errors:
            next_file_index = min(file_errors)
        else:
            next_file_index = start_idx
    return _summary(), next_file_index, _anchor_at(next_file_index)


def manifest_objects_verified_in_s3(
    manifest: LibraryRemoteManifest,
    *,
    confirmed_s3_keys: frozenset[str],
) -> list[LibraryRemoteObject]:
    """Keep only rows whose content-addressed key was confirmed in S3 this run."""
    return [obj for obj in manifest.objects if obj.s3_key in confirmed_s3_keys]


def apply_manifest_s3_residency_guard(
    manifest: LibraryRemoteManifest,
    *,
    upload: UploadSummary,
) -> LibraryRemoteManifest:
    objects = manifest_objects_verified_in_s3(
        manifest,
        confirmed_s3_keys=upload.confirmed_s3_keys,
    )
    manifest.objects = objects
    manifest.stats = compute_stats(objects)
    return manifest


def sync_complete_from_status(payload: dict[str, Any] | None) -> bool | None:
    """Return ``True``/``False`` when known; ``None`` when status absent or not applicable."""
    if payload is None:
        return None
    sync = payload.get("sync")
    if not isinstance(sync, dict):
        return None
    if sync.get("skipped") and not sync.get("configured"):
        return None
    if "complete" not in sync:
        return None
    return bool(sync.get("complete"))


def evaluate_schedule_gate(
    *,
    status_path: Path = DEFAULT_STATUS_PATH,
    cron_schedule: str | None = None,
    catchup_only_if_incomplete: bool = False,
    workflow_dispatch: bool = False,
) -> dict[str, Any]:
    """Decide whether a scheduled/dispatched run should perform upload + commit."""
    payload = load_dual_write_status(status_path)
    complete = sync_complete_from_status(payload)
    cron = (cron_schedule or "").strip()
    if workflow_dispatch and not catchup_only_if_incomplete:
        return {"run_sync": True, "reason": "workflow_dispatch full run"}
    if cron == NIGHTLY_CRON_SCHEDULE:
        return {"run_sync": True, "reason": "nightly 04:45 UTC slot"}
    is_catchup = catchup_only_if_incomplete or cron in CATCHUP_CRON_SCHEDULES
    if is_catchup:
        if complete is True:
            return {
                "run_sync": False,
                "reason": "catch-up slot skipped: library_cold_dual_write.json complete=true",
            }
        return {
            "run_sync": True,
            "reason": "catch-up while sync incomplete"
            if complete is False
            else "catch-up (no prior status)",
        }
    return {"run_sync": True, "reason": "default run"}


def record_status(
    *,
    upload: UploadSummary,
    manifest_generation_id: str | None,
    status_path: Path = DEFAULT_STATUS_PATH,
    run_id: str | None = None,
    last_checkpoint_push: CheckpointPushResult | None = None,
    manifest_objects_committed: int | None = None,
    manifest_unique_keys_eligible: int | None = None,
    manifest_objects_before_s3_guard: int | None = None,
    next_file_index: int | None = None,
    upload_cursor_anchor: str | None = None,
) -> dict[str, Any]:
    path = Path(status_path)
    previous: dict[str, Any] = {}
    if path.exists():
        try:
            loaded = read_json(path)
            previous = loaded if isinstance(loaded, dict) else {}
        except (OSError, ValueError, TypeError):
            previous = {}
    now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    sync_payload: dict[str, Any] = {
        "at": now,
        "manifest_generation_id": manifest_generation_id,
        **upload.to_dict(),
    }
    if last_checkpoint_push is not None:
        sync_payload["last_checkpoint_push"] = last_checkpoint_push.to_dict()
    if manifest_objects_committed is not None:
        sync_payload["manifest_objects_committed"] = manifest_objects_committed
    if manifest_unique_keys_eligible is not None:
        sync_payload["manifest_unique_keys_eligible"] = manifest_unique_keys_eligible
    if manifest_objects_before_s3_guard is not None:
        sync_payload["manifest_objects_before_s3_guard"] = manifest_objects_before_s3_guard
    payload = {
        **previous,
        "schema_version": SCHEMA_VERSION,
        "updated_at": now,
        "run_id": run_id or os.environ.get("GITHUB_RUN_ID") or previous.get("run_id"),
        "sync": sync_payload,
    }
    if next_file_index is not None:
        built = upload_cursor_from_summary(
            upload,
            next_file_index=next_file_index,
            anchor_rel_path=upload_cursor_anchor,
        )
        if built is not None:
            payload["upload_cursor"] = built
        else:
            payload.pop("upload_cursor", None)
    elif upload.complete:
        payload.pop("upload_cursor", None)
    write_json(path, payload, compact=False)
    return payload


def persist_dual_write_artifacts(
    *,
    repo_root: Path,
    library_root: Path,
    manifest_path: Path,
    status_path: Path,
    bucket_prefix: str,
    parent_manifest: LibraryRemoteManifest | None,
    upload: UploadSummary,
    generation_id: str,
    dry_run: bool,
    last_checkpoint_push: CheckpointPushResult | None = None,
    next_file_index: int | None = None,
    upload_cursor_anchor: str | None = None,
) -> LibraryRemoteManifest:
    manifest = build_manifest_from_disk(
        library_root,
        bucket_prefix=bucket_prefix,
        parent_manifest=parent_manifest,
        git_ref_hint=git_ref_hint(repo_root),
        repo_root=repo_root,
        generation_suffix=generation_id.split("-")[-1],
    )
    manifest.generation_id = generation_id
    before_guard = list(manifest.objects)
    manifest_unique_keys = len({obj.s3_key for obj in before_guard})
    manifest = apply_manifest_s3_residency_guard(manifest, upload=upload)
    committed = len(manifest.objects)
    if not dry_run:
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        write_json(manifest_path, manifest.to_dict(), compact=False)
        record_status(
            upload=upload,
            manifest_generation_id=manifest.generation_id,
            status_path=status_path,
            last_checkpoint_push=last_checkpoint_push,
            manifest_objects_committed=committed,
            manifest_unique_keys_eligible=manifest_unique_keys,
            manifest_objects_before_s3_guard=len(before_guard),
            next_file_index=next_file_index,
            upload_cursor_anchor=upload_cursor_anchor,
        )
    return manifest


def run_dual_write_sync(
    *,
    repo_root: Path,
    library_root: Path | None = None,
    manifest_path: Path = DEFAULT_MANIFEST_PATH,
    status_path: Path = DEFAULT_STATUS_PATH,
    bucket_prefix: str | None = None,
    client: S3HeadPutClient | None = None,
    dry_run: bool = False,
    max_upload_seconds: float | None = None,
    cadence: CheckpointCadence | None = None,
    checkpoint_push_fn: Callable[..., CheckpointPushResult] | None = None,
) -> dict[str, Any]:
    root = Path(repo_root).resolve()
    lib = Path(library_root) if library_root is not None else root / DEFAULT_LIBRARY_ROOT
    prefix = bucket_prefix or library_cold_uri() or ""
    configured, skip_reason = s3_upload_configured()
    parent_manifest = load_manifest(manifest_path) if manifest_path.is_file() else None
    run_id = os.environ.get("GITHUB_RUN_ID")
    generation_id = new_generation_id(
        suffix=(str(run_id or "local")[-8:]).lower().replace("-", "")[:8] or "00000000"
    )
    checkpoint_pushes: list[CheckpointPushResult] = []
    push_fn = checkpoint_push_fn or push_dual_write_checkpoint
    cadence_tracker = cadence if cadence is not None else CheckpointCadence.from_env()

    def _empty_upload(**overrides: Any) -> UploadSummary:
        base = {
            "configured": False,
            "ok": True,
            "skipped": True,
            "reason": skip_reason,
            "files_considered": 0,
            "unique_keys_total": 0,
            "keys_uploaded": 0,
            "keys_skipped": 0,
            "keys_done": 0,
            "bytes_uploaded": 0,
            "complete": True,
            "stopped_early": False,
            "stop_reason": None,
            "errors": (),
            "confirmed_s3_keys": frozenset(),
            "listed_s3_keys_count": 0,
        }
        base.update(overrides)
        return UploadSummary(**base)

    if not configured:
        upload = _empty_upload(skipped=True, reason=skip_reason)
        parent_id = parent_manifest.generation_id if parent_manifest else None
        parent_count = (
            parent_manifest.stats.object_count
            if parent_manifest and parent_manifest.stats
            else (len(parent_manifest.objects) if parent_manifest else 0)
        )
        if not dry_run:
            record_status(
                upload=upload,
                manifest_generation_id=parent_id,
                status_path=status_path,
            )
        return {
            "upload": upload.to_dict(),
            "manifest_generation_id": parent_id,
            "manifest_object_count": parent_count,
            "manifest_unchanged": True,
            "dry_run": dry_run,
            "checkpoint_pushes": [],
        }

    if client is None:
        client, boto_err = create_s3_client()
        if client is None:
            detail = boto_err or BOTO3_MISSING_DETAIL
            upload = UploadSummary(
                configured=True,
                ok=False,
                skipped=False,
                reason=detail,
                files_considered=0,
                unique_keys_total=0,
                keys_uploaded=0,
                keys_skipped=0,
                keys_done=0,
                bytes_uploaded=0,
                complete=False,
                stopped_early=False,
                stop_reason=None,
                errors=(detail,),
                confirmed_s3_keys=frozenset(),
            )
            parent_id = parent_manifest.generation_id if parent_manifest else None
            parent_count = (
                parent_manifest.stats.object_count
                if parent_manifest and parent_manifest.stats
                else (len(parent_manifest.objects) if parent_manifest else 0)
            )
            if not dry_run:
                record_status(
                    upload=upload,
                    manifest_generation_id=parent_id,
                    status_path=status_path,
                )
            return {
                "upload": upload.to_dict(),
                "manifest_generation_id": parent_id,
                "manifest_object_count": parent_count,
                "manifest_unchanged": True,
                "dry_run": dry_run,
                "checkpoint_pushes": [],
            }

    listed_keys: frozenset[str] | None = None
    try:
        listed_keys = list_confirmed_manifest_s3_keys(client, prefix)
    except Exception as exc:
        listed_keys = None
        print(f"SYNC list_existing: WARN — falling back to per-key HEAD ({exc})"[:500])

    deadline = upload_deadline_epoch(max_upload_seconds=max_upload_seconds)

    prior_status = load_dual_write_status(status_path)
    prior_sync_complete = sync_complete_from_status(prior_status)
    cold_files = iter_cold_library_files(lib)
    unique_keys_total = count_unique_content_keys(lib)
    stored_cursor = prior_status.get("upload_cursor") if prior_status else None
    start_file_index, keys_done_baseline, validated_cursor = resolve_upload_resume(
        stored_cursor=stored_cursor,
        files=cold_files,
        library_root=lib,
        unique_keys_total=unique_keys_total,
        prior_sync_complete=prior_sync_complete,
    )
    if validated_cursor is not None and start_file_index > 0:
        print(
            "SYNC resume: "
            f"file_index={start_file_index}/{len(cold_files)} "
            f"keys_done_cumulative={keys_done_baseline} "
            f"unique_keys_total={unique_keys_total}"
        )

    last_push: CheckpointPushResult | None = None

    def on_checkpoint(
        partial: UploadSummary,
        cursor_file_index: int,
        cursor_anchor: str | None,
    ) -> None:
        nonlocal last_push
        manifest = persist_dual_write_artifacts(
            repo_root=root,
            library_root=lib,
            manifest_path=manifest_path,
            status_path=status_path,
            bucket_prefix=prefix,
            parent_manifest=parent_manifest,
            upload=partial,
            generation_id=generation_id,
            dry_run=dry_run,
            next_file_index=cursor_file_index,
            upload_cursor_anchor=cursor_anchor,
        )
        _ = manifest
        if dry_run:
            return
        last_push = push_fn(
            root,
            (manifest_path, status_path),
            message="chore: library cold dual-write checkpoint [skip ci]",
        )
        checkpoint_pushes.append(last_push)
        record_status(
            upload=partial,
            manifest_generation_id=generation_id,
            status_path=status_path,
            last_checkpoint_push=last_push,
            next_file_index=cursor_file_index,
            upload_cursor_anchor=cursor_anchor,
        )
        status = "ok" if last_push.ok else "FAIL"
        print(
            f"SYNC checkpoint_push: {status} — {last_push.detail} "
            f"(keys_done={partial.keys_done}/{partial.unique_keys_total} "
            f"cumulative={partial.keys_done_cumulative})"
        )

    upload, next_file_index, cursor_anchor = upload_cold_blobs(
        lib,
        bucket_prefix=prefix,
        client=client,
        existing_keys=listed_keys,
        upload_deadline_epoch=deadline,
        cadence=cadence_tracker,
        on_checkpoint=on_checkpoint if not dry_run else None,
        start_file_index=start_file_index,
        keys_done_baseline=keys_done_baseline,
        resume_from_file_index=start_file_index,
    )

    manifest = persist_dual_write_artifacts(
        repo_root=root,
        library_root=lib,
        manifest_path=manifest_path,
        status_path=status_path,
        bucket_prefix=prefix,
        parent_manifest=parent_manifest,
        upload=upload,
        generation_id=generation_id,
        dry_run=dry_run,
        last_checkpoint_push=last_push,
        next_file_index=next_file_index,
        upload_cursor_anchor=cursor_anchor,
    )
    return {
        "upload": upload.to_dict(),
        "manifest_generation_id": manifest.generation_id,
        "manifest_object_count": manifest.stats.object_count if manifest.stats else 0,
        "manifest_unchanged": False,
        "dry_run": dry_run,
        "checkpoint_pushes": [row.to_dict() for row in checkpoint_pushes],
    }


def load_dual_write_status(status_path: Path = DEFAULT_STATUS_PATH) -> dict[str, Any] | None:
    path = Path(status_path)
    if not path.is_file():
        return None
    try:
        payload = read_json(path)
    except (OSError, ValueError, TypeError):
        return None
    return payload if isinstance(payload, dict) else None


def ops_finding_from_dual_write_status(payload: dict[str, Any] | None) -> dict[str, Any] | None:
    """Ops-monitor helper: warn when the last dual-write sync failed uploads."""
    if payload is None:
        return None
    sync = payload.get("sync")
    if not isinstance(sync, dict):
        return None
    if sync.get("skipped") and not sync.get("configured"):
        return None
    if sync.get("ok"):
        if sync.get("complete") is False:
            return None
        return None
    errors = sync.get("errors") or []
    err_snip = "; ".join(str(e) for e in errors[:3])[:400]
    uploaded = int(sync.get("bytes_uploaded") or 0)
    return {
        "severity": "warn",
        "category": "data",
        "title": "Library cold dual-write upload failed",
        "summary": (
            f"Last sync uploaded {uploaded} bytes before failure. "
            f"{err_snip or 'See docs/data/library_cold_dual_write.json'}."
        ),
        "auto_fixable": False,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Library cold-store dual-write (S3 + manifest)")
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    parser.add_argument("--library-root", type=Path, default=None)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST_PATH)
    parser.add_argument("--status", type=Path, default=DEFAULT_STATUS_PATH)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--max-upload-seconds",
        type=float,
        default=None,
        help="Stop upload after this many seconds (default: job timeout minus reserve)",
    )
    parser.add_argument(
        "--checkpoint-seconds",
        type=float,
        default=None,
        help="Checkpoint cadence interval in seconds",
    )
    parser.add_argument(
        "--checkpoint-keys",
        type=int,
        default=None,
        help="Checkpoint after this many newly confirmed keys",
    )
    parser.add_argument(
        "--probe-only",
        action="store_true",
        help="S3 IAM probe: list prefix, put/get _probe/<run_id>.txt only",
    )
    parser.add_argument(
        "--schedule-gate",
        action="store_true",
        help="Print whether this invocation should run sync (true/false) and exit",
    )
    parser.add_argument("--cron-schedule", default=None, help="GitHub schedule cron expression")
    parser.add_argument(
        "--catchup-only-if-incomplete",
        action="store_true",
        help="workflow_dispatch catch-up: skip when sync complete=true",
    )
    args = parser.parse_args(argv)
    if args.schedule_gate:
        decision = evaluate_schedule_gate(
            status_path=args.status,
            cron_schedule=args.cron_schedule,
            catchup_only_if_incomplete=args.catchup_only_if_incomplete,
            workflow_dispatch=os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch",
        )
        print("true" if decision["run_sync"] else "false")
        reason = decision.get("reason")
        if reason:
            print(f"SCHEDULE_GATE reason: {reason}")
        return 0
    if args.probe_only:
        probe = run_cold_store_s3_probe()
        print_probe_report(probe)
        return 0 if probe.get("ok") else 1
    cadence: CheckpointCadence | None = None
    if args.checkpoint_seconds is not None or args.checkpoint_keys is not None:
        cadence = CheckpointCadence(
            interval_seconds=args.checkpoint_seconds or DEFAULT_CHECKPOINT_INTERVAL_SECONDS,
            every_keys=args.checkpoint_keys or DEFAULT_CHECKPOINT_EVERY_KEYS,
            _last_checkpoint_monotonic=time.monotonic(),
            _keys_at_last=0,
        )
    outcome = run_dual_write_sync(
        repo_root=args.repo_root,
        library_root=args.library_root,
        manifest_path=args.manifest,
        status_path=args.status,
        dry_run=args.dry_run,
        max_upload_seconds=args.max_upload_seconds,
        cadence=cadence,
    )
    print_sync_report(outcome)
    upload = outcome["upload"]
    return 0 if upload.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
