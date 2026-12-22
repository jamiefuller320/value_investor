"""Tests for library cold-store S3 URI helpers (L760 PR2)."""

from __future__ import annotations

import json
from pathlib import Path

from value_investor.library_cold_store import (
    MONTHLY_SUBPREFIX,
    library_cold_monthly_uri,
    library_cold_prefix_under_backup,
    library_cold_uri,
    s3_configured,
)
from value_investor.library_remote_manifest import DEFAULT_COLD_PREFIX_SUFFIX


def test_library_cold_uri_sibling_prefix():
    backup = "s3://my-bucket/ftse-value-investor/backups/"
    assert library_cold_uri(backup) == (
        f"s3://my-bucket/ftse-value-investor/backups/{DEFAULT_COLD_PREFIX_SUFFIX}"
    )


def test_monthly_uri():
    backup = "s3://b/prefix/"
    assert (
        library_cold_monthly_uri(backup)
        == f"s3://b/prefix/{DEFAULT_COLD_PREFIX_SUFFIX}{MONTHLY_SUBPREFIX}"
    )


def test_prefix_under_backup_for_iam():
    backup = "s3://b/ftse/backups/"
    assert library_cold_prefix_under_backup(backup) == f"ftse/backups/{DEFAULT_COLD_PREFIX_SUFFIX}"


def test_s3_configured_false_without_uri():
    assert s3_configured("") is False
    assert s3_configured("https://not-s3") is False
    assert s3_configured("s3://bucket/path/") is True


_REPO_ROOT = Path(__file__).resolve().parents[1]
_LIFECYCLE_EXAMPLE = _REPO_ROOT / "docs/ops/aws/library-cold-store-lifecycle.example.json"
_OBJECTS_PREFIX_PLACEHOLDER = "REPLACE_LIBRARY_COLD_OBJECTS_PREFIX"


def test_lifecycle_example_no_current_expiration_on_objects_prefix():
    """Current-object Expiration on objects/ would delete manifest-referenced blobs."""
    doc = json.loads(_LIFECYCLE_EXAMPLE.read_text(encoding="utf-8"))
    rules = doc["Rules"]
    objects_rules = [
        r for r in rules if r.get("Filter", {}).get("Prefix") == _OBJECTS_PREFIX_PLACEHOLDER
    ]
    assert len(objects_rules) == 1
    rule = objects_rules[0]
    assert "Expiration" not in rule
    assert rule["NoncurrentVersionExpiration"]["NoncurrentDays"] == 90
    assert rule["AbortIncompleteMultipartUpload"]["DaysAfterInitiation"] == 7
