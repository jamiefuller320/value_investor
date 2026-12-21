"""Tests for library cold-store manifest schema (L760 PR1)."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from value_investor.library_remote_manifest import (
    SCHEMA_VERSION,
    LibraryRemoteManifest,
    LibraryRemoteObject,
    cold_prefix_from_backup_uri,
    compute_stats,
    content_addressed_s3_key,
    new_generation_id,
    normalize_library_rel_path,
    parse_manifest,
    validate_manifest_dict,
)


def _sample_object(**overrides: object) -> dict[str, object]:
    digest = "a" * 64
    base = {
        "rel_path": "markets/sp500/screen/research/AAPL/sources/filings/bodies/sec.txt",
        "sha256": digest,
        "bytes": 100,
        "s3_key": content_addressed_s3_key(digest),
        "content_addressed": True,
        "first_seen_at": "2026-12-21T12:00:00Z",
    }
    base.update(overrides)
    return base


def _minimal_manifest(**overrides: object) -> dict[str, object]:
    generation = new_generation_id(now=datetime(2026, 12, 21, 15, 30, tzinfo=UTC))
    payload: dict[str, object] = {
        "schema_version": SCHEMA_VERSION,
        "store_kind": "s3",
        "bucket_prefix": "s3://ftse-backups/ftse-value-investor/ftse-library-cold/",
        "generation_id": generation,
        "created_at": "2026-12-21T15:30:00Z",
        "objects": [],
        "prefixes": [
            {
                "rel_prefix": "catalogue_explorer/history/",
                "manifest_type": "rolling",
                "latest_only_in_git": False,
            }
        ],
        "stats": {"object_count": 0, "total_bytes": 0},
    }
    payload.update(overrides)
    return payload


def test_normalize_library_rel_path_strips_docs_prefix():
    assert (
        normalize_library_rel_path(
            "docs/data/library/markets/dax/screen/latest_signals.csv"
        )
        == "markets/dax/screen/latest_signals.csv"
    )
    assert normalize_library_rel_path("./markets/x/foo") == "markets/x/foo"


def test_normalize_library_rel_path_rejects_parent_segments():
    with pytest.raises(ValueError):
        normalize_library_rel_path("markets/../secret")


def test_content_addressed_s3_key_layout():
    digest = "ab" + "c" * 62
    assert content_addressed_s3_key(digest) == f"objects/sha256/ab/{digest}"


def test_cold_prefix_from_backup_uri_sibling():
    uri = "s3://my-bucket/ftse-value-investor/backups/"
    assert cold_prefix_from_backup_uri(uri) == (
        "s3://my-bucket/ftse-value-investor/backups/ftse-library-cold/"
    )


def test_validate_empty_manifest_ok():
    errors = validate_manifest_dict(_minimal_manifest())
    assert errors == []


def test_validate_rejects_bad_generation_and_stats():
    obj = _sample_object()
    manifest = _minimal_manifest(
        generation_id="not-a-generation",
        objects=[obj],
        stats={"object_count": 0, "total_bytes": 0},
    )
    errors = validate_manifest_dict(manifest)
    assert any("generation_id" in e for e in errors)
    assert any("stats.object_count" in e for e in errors)


def test_validate_rejects_mismatched_content_addressed_key():
    digest = "d" * 64
    manifest = _minimal_manifest(
        objects=[
            _sample_object(
                sha256=digest,
                s3_key="legacy/path/body.txt",
                content_addressed=True,
            )
        ],
    )
    errors = validate_manifest_dict(manifest)
    assert any("s3_key must be" in e for e in errors)


def test_parse_manifest_roundtrip():
    obj = LibraryRemoteObject.from_dict(_sample_object())
    stats = compute_stats([obj])
    manifest = _minimal_manifest(objects=[obj.to_dict()], stats=stats.to_dict())
    parsed = parse_manifest(manifest)
    stats = compute_stats(parsed.objects)
    assert parsed.schema_version == SCHEMA_VERSION
    assert len(parsed.objects) == 1
    assert parsed.objects[0].rel_path.startswith("markets/")
    assert stats.total_bytes == 100

    again = parse_manifest(parsed.to_dict())
    assert again.generation_id == parsed.generation_id
    assert again.objects[0].sha256 == parsed.objects[0].sha256


def test_manifest_json_serializable():
    manifest = LibraryRemoteManifest.from_dict(_minimal_manifest())
    text = json.dumps(manifest.to_dict())
    reparsed = parse_manifest(json.loads(text))
    assert reparsed.bucket_prefix.endswith("ftse-library-cold/")