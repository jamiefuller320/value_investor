"""Tests for library cold-store S3 URI helpers (L760 PR2)."""

from __future__ import annotations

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
