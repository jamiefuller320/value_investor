"""Dual-write library cold blobs to S3 and refresh the committed manifest (L760 PR5).

Uploads content-addressed objects under ``{BACKUP_S3_URI}ftse-library-cold/objects/sha256/…``,
skips keys that already exist, never deletes. Builds ``remote_manifest.json`` via the active
cohort resolver. Missing ``BACKUP_S3_URI`` or ``AWS_*`` secrets skip cleanly (exit 0).
Use ``--probe-only`` (or workflow ``probe_only``) for a list/put/get IAM smoke test only.
"""

from __future__ import annotations

import argparse
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlparse

from value_investor.data_backup import sha256_file
from value_investor.library_cold_store import backup_s3_uri, library_cold_uri
from value_investor.library_remote_manifest import (
    DEFAULT_MANIFEST_PATH,
    LibraryRemoteManifest,
    LibraryRemoteObject,
    compute_stats,
    content_addressed_s3_key,
    load_manifest,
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


class S3HeadPutClient(Protocol):
    def head_object(self, *, Bucket: str, Key: str) -> dict[str, Any]: ...

    def put_object(self, *, Bucket: str, Key: str, Body: bytes) -> dict[str, Any]: ...


class S3ProbeClient(Protocol):
    def list_objects_v2(self, *, Bucket: str, Prefix: str, MaxKeys: int = 1) -> dict[str, Any]: ...

    def put_object(self, *, Bucket: str, Key: str, Body: bytes) -> dict[str, Any]: ...

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]: ...


@dataclass(frozen=True)
class UploadSummary:
    configured: bool
    ok: bool
    skipped: bool
    reason: str | None
    files_considered: int
    keys_uploaded: int
    keys_skipped: int
    bytes_uploaded: int
    errors: tuple[str, ...]
    confirmed_s3_keys: frozenset[str] = frozenset()

    def to_dict(self) -> dict[str, Any]:
        return {
            "configured": self.configured,
            "ok": self.ok,
            "skipped": self.skipped,
            "reason": self.reason,
            "files_considered": self.files_considered,
            "keys_uploaded": self.keys_uploaded,
            "keys_skipped": self.keys_skipped,
            "bytes_uploaded": self.bytes_uploaded,
            "errors": list(self.errors),
            "confirmed_s3_keys_count": len(self.confirmed_s3_keys),
        }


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


@dataclass(frozen=True)
class ProbeStepResult:
    step: str
    ok: bool
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {"step": self.step, "ok": self.ok, "detail": self.detail}


def probe_marker_body(run_id: str) -> bytes:
    return f"ftse-library-cold-probe\n{run_id}\n".encode()


BOTO3_MISSING_DETAIL = (
    "boto3 package not installed (pip install -e '.[s3]' or bash scripts/gha_pip_install.sh -e '.[s3]')"
)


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
        print(
            "SYNC upload: PASS — "
            f"uploaded_keys={upload.get('keys_uploaded')} "
            f"bytes={upload.get('bytes_uploaded')} "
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


def upload_cold_blobs(
    library_root: Path,
    *,
    bucket_prefix: str,
    client: S3HeadPutClient,
) -> UploadSummary:
    """Upload every cold candidate file (content-addressed). Skips existing keys."""
    root = Path(library_root).resolve()
    errors: list[str] = []
    keys_uploaded = 0
    keys_skipped = 0
    bytes_uploaded = 0
    seen_keys: set[str] = set()
    confirmed_manifest_keys: set[str] = set()
    files = iter_cold_library_files(root)
    for path in files:
        try:
            digest = sha256_file(path)
            s3_key = content_addressed_s3_key(digest)
        except (OSError, ValueError) as exc:
            errors.append(f"{path}: {exc}")
            continue
        bucket, full_key = bucket_and_key(bucket_prefix, s3_key)
        if s3_key in seen_keys:
            continue
        seen_keys.add(s3_key)
        try:
            if _object_exists(client, bucket, full_key):
                keys_skipped += 1
                confirmed_manifest_keys.add(s3_key)
                continue
            payload = path.read_bytes()
            client.put_object(Bucket=bucket, Key=full_key, Body=payload)
            keys_uploaded += 1
            bytes_uploaded += len(payload)
            confirmed_manifest_keys.add(s3_key)
        except Exception as exc:
            errors.append(f"{full_key}: {exc}"[:500])
    ok = not errors
    return UploadSummary(
        configured=True,
        ok=ok,
        skipped=False,
        reason=None,
        files_considered=len(files),
        keys_uploaded=keys_uploaded,
        keys_skipped=keys_skipped,
        bytes_uploaded=bytes_uploaded,
        errors=tuple(errors),
        confirmed_s3_keys=frozenset(confirmed_manifest_keys),
    )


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


def record_status(
    *,
    upload: UploadSummary,
    manifest_generation_id: str | None,
    status_path: Path = DEFAULT_STATUS_PATH,
    run_id: str | None = None,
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
    payload = {
        **previous,
        "schema_version": SCHEMA_VERSION,
        "updated_at": now,
        "run_id": run_id or os.environ.get("GITHUB_RUN_ID") or previous.get("run_id"),
        "sync": {"at": now, "manifest_generation_id": manifest_generation_id, **upload.to_dict()},
    }
    write_json(path, payload, compact=False)
    return payload


def run_dual_write_sync(
    *,
    repo_root: Path,
    library_root: Path | None = None,
    manifest_path: Path = DEFAULT_MANIFEST_PATH,
    status_path: Path = DEFAULT_STATUS_PATH,
    bucket_prefix: str | None = None,
    client: S3HeadPutClient | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    root = Path(repo_root).resolve()
    lib = Path(library_root) if library_root is not None else root / DEFAULT_LIBRARY_ROOT
    prefix = bucket_prefix or library_cold_uri() or ""
    configured, skip_reason = s3_upload_configured()
    parent_manifest = load_manifest(manifest_path) if manifest_path.is_file() else None

    if not configured:
        upload = UploadSummary(
            configured=False,
            ok=True,
            skipped=True,
            reason=skip_reason,
            files_considered=0,
            keys_uploaded=0,
            keys_skipped=0,
            bytes_uploaded=0,
            errors=(),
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
                keys_uploaded=0,
                keys_skipped=0,
                bytes_uploaded=0,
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
            }

    upload = upload_cold_blobs(lib, bucket_prefix=prefix, client=client)
    manifest = build_manifest_from_disk(
        lib,
        bucket_prefix=prefix,
        parent_manifest=parent_manifest,
        git_ref_hint=git_ref_hint(root),
        repo_root=root,
    )
    manifest = apply_manifest_s3_residency_guard(manifest, upload=upload)
    if not dry_run:
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        write_json(manifest_path, manifest.to_dict(), compact=False)
        record_status(
            upload=upload,
            manifest_generation_id=manifest.generation_id,
            status_path=status_path,
        )
    return {
        "upload": upload.to_dict(),
        "manifest_generation_id": manifest.generation_id,
        "manifest_object_count": manifest.stats.object_count if manifest.stats else 0,
        "manifest_unchanged": False,
        "dry_run": dry_run,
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
        "--probe-only",
        action="store_true",
        help="S3 IAM probe: list prefix, put/get _probe/<run_id>.txt only",
    )
    args = parser.parse_args(argv)
    if args.probe_only:
        probe = run_cold_store_s3_probe()
        print_probe_report(probe)
        return 0 if probe.get("ok") else 1
    outcome = run_dual_write_sync(
        repo_root=args.repo_root,
        library_root=args.library_root,
        manifest_path=args.manifest,
        status_path=args.status,
        dry_run=args.dry_run,
    )
    print_sync_report(outcome)
    upload = outcome["upload"]
    return 0 if upload.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
