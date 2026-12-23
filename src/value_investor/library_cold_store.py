"""S3 prefix and URI helpers for the library cold store (L760 PR2).

Bulk bytes live under a sibling prefix of ``BACKUP_S3_URI`` (see
``cold_prefix_from_backup_uri``). Upload/sync: ``library_cold_dual_write``; reads: ``library_remote``.
"""

from __future__ import annotations

import os
from urllib.parse import urlparse

from value_investor.library_remote_manifest import cold_prefix_from_backup_uri

MONTHLY_SUBPREFIX = "monthly/"
"""Monthly generation pins under ``{library_cold_uri}monthly/`` (mirrors tier-1 backup)."""

REQUIRED_ENV_VARS: tuple[str, ...] = (
    "BACKUP_S3_URI",
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
)
"""GitHub Actions / cron dispatch already use these for tier-1 backup and archive packs."""


def backup_s3_uri(explicit: str | None = None) -> str | None:
    """Return ``BACKUP_S3_URI`` when set to an ``s3://`` URI."""
    value = str(explicit if explicit is not None else os.environ.get("BACKUP_S3_URI") or "").strip()
    if not value.startswith("s3://"):
        return None
    if not value.endswith("/"):
        value = f"{value}/"
    return value


def library_cold_uri(explicit_backup: str | None = None) -> str | None:
    """Library cold prefix derived from the backup bucket URI."""
    base = backup_s3_uri(explicit_backup)
    if base is None:
        return None
    return cold_prefix_from_backup_uri(base)


def library_cold_monthly_uri(explicit_backup: str | None = None) -> str | None:
    """Prefix for monthly library cold pins."""
    cold = library_cold_uri(explicit_backup)
    if cold is None:
        return None
    return f"{cold.rstrip('/')}/{MONTHLY_SUBPREFIX}"


def library_cold_prefix_under_backup(explicit_backup: str | None = None) -> str | None:
    """Key prefix relative to bucket root (no ``s3://``), for IAM / lifecycle rules."""
    uri = library_cold_uri(explicit_backup)
    if uri is None:
        return None
    parsed = urlparse(uri)
    path = (parsed.path or "/").lstrip("/")
    return path if path.endswith("/") else f"{path}/"


def s3_configured(explicit_backup: str | None = None) -> bool:
    """True when backup URI is set (credentials are checked at runtime by aws CLI)."""
    return library_cold_uri(explicit_backup) is not None


def cold_store_doc_paths() -> dict[str, str]:
    """Repo-relative ops doc paths for runbooks and IAM templates."""
    return {
        "runbook": "docs/ops/library-cold-store-s3.md",
        "iam_policy": "docs/ops/aws/library-cold-store-iam-policy.json",
        "lifecycle_example": "docs/ops/aws/library-cold-store-lifecycle.example.json",
        "adr": "docs/ops/library-cold-store.md",
    }
