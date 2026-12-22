"""Tests for library remote-manifest build/verify/diff (L760 PR4)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from value_investor.data_backup import sha256_file
from value_investor.library_remote_manifest import (
    DEMOTION_HYSTERESIS_DAYS,
    LibraryRemoteManifest,
    LibraryRemoteObject,
    content_addressed_s3_key,
    new_generation_id,
    parse_manifest,
)
from value_investor.library_remote_manifest_ops import (
    build_manifest_from_disk,
    check_committed_manifest_schema,
    diff_manifest_files,
    is_library_cold_rel_path,
    iter_cold_library_files,
    verify_manifest,
)


def test_is_library_cold_rel_path_globs():
    assert is_library_cold_rel_path(
        "markets/sp500/screen/research/AAPL/sources/filings/bodies/sec.txt"
    )
    assert is_library_cold_rel_path("catalogue_explorer/research/FOO/body.txt")
    assert not is_library_cold_rel_path("markets/sp500/screen/latest_signals.csv")
    assert not is_library_cold_rel_path("remote_manifest.json")
    assert not is_library_cold_rel_path("policy.json")


def _write_minimal_cohort_fixtures(data_dir: Path) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    for name in (
        "decision_input_inventory.json",
        "library_decision_input_inventory.json",
        "strategy_book_memo_job.json",
    ):
        (data_dir / name).write_text('{"rows": []}', encoding="utf-8")
    (data_dir / "strategy_book_observe.json").write_text(
        '{"episodes": [], "events": []}',
        encoding="utf-8",
    )
    (data_dir / "market_status.json").write_text('{"markets": []}', encoding="utf-8")


def test_build_and_verify_manifest(tmp_path: Path):
    repo = tmp_path
    _write_minimal_cohort_fixtures(repo / "docs" / "data")
    root = tmp_path / "library"
    body = (
        root
        / "markets"
        / "demo"
        / "screen"
        / "research"
        / "AAA"
        / "sources"
        / "filings"
        / "bodies"
        / "one.txt"
    )
    body.parent.mkdir(parents=True)
    body.write_text("hello cold store", encoding="utf-8")
    assert iter_cold_library_files(root) == [body]

    t0 = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    t1 = t0 + timedelta(days=DEMOTION_HYSTERESIS_DAYS + 1)
    seed = build_manifest_from_disk(
        root,
        repo_root=repo,
        bucket_prefix="s3://example-bucket/prefix/ftse-library-cold/",
        now=t0,
    )
    manifest = build_manifest_from_disk(
        root,
        repo_root=repo,
        parent_manifest=seed,
        bucket_prefix="s3://example-bucket/prefix/ftse-library-cold/",
        git_ref_hint="abc1234",
        now=t1,
    )
    assert manifest.git_ref_hint == "abc1234"
    assert len(manifest.objects) == 1
    assert manifest.objects[0].sha256 == sha256_file(body)
    assert manifest.prefixes

    out = tmp_path / "remote_manifest.json"
    out.write_text(json.dumps(manifest.to_dict(), indent=2), encoding="utf-8")
    result = verify_manifest(out, library_root=root, spot_check=1)
    assert result.ok
    assert result.checked_objects == 1

    bad = tmp_path / "bad_manifest.json"
    payload = manifest.to_dict()
    wrong = "b" * 64
    payload["objects"][0]["sha256"] = wrong
    payload["objects"][0]["s3_key"] = content_addressed_s3_key(wrong)
    bad.write_text(json.dumps(payload), encoding="utf-8")
    bad_result = verify_manifest(bad, library_root=root, spot_check=1)
    assert not bad_result.ok
    assert bad_result.object_errors


def test_diff_manifest_files(tmp_path: Path):
    digest = "a" * 64
    left = LibraryRemoteManifest(
        bucket_prefix="s3://b/prefix/",
        generation_id=new_generation_id(),
        created_at="2026-12-22T10:00:00Z",
        objects=[
            LibraryRemoteObject(
                rel_path="markets/m/screen/research/T/sources/filings/bodies/a.txt",
                sha256=digest,
                bytes=10,
                s3_key=content_addressed_s3_key(digest),
            )
        ],
    )
    right = LibraryRemoteManifest(
        bucket_prefix="s3://b/prefix/",
        generation_id=new_generation_id(),
        created_at="2026-12-22T11:00:00Z",
        objects=[
            LibraryRemoteObject(
                rel_path="markets/m/screen/research/T/sources/filings/bodies/b.txt",
                sha256=digest,
                bytes=10,
                s3_key=content_addressed_s3_key(digest),
            )
        ],
    )
    left_path = tmp_path / "left.json"
    right_path = tmp_path / "right.json"
    left_path.write_text(json.dumps(left.to_dict()), encoding="utf-8")
    right_path.write_text(json.dumps(right.to_dict()), encoding="utf-8")
    diff = diff_manifest_files(left_path, right_path)
    assert diff.added and diff.removed
    assert not diff.changed


def test_check_committed_manifest_schema_missing_ok():
    assert check_committed_manifest_schema(Path("/nonexistent/remote_manifest.json")) == []


def test_cli_build_verify_roundtrip(tmp_path: Path, capsys):
    import argparse

    from value_investor.library_remote_manifest_cli import cmd_remote_manifest_build

    _write_minimal_cohort_fixtures(tmp_path / "docs" / "data")

    root = tmp_path / "library"
    root.mkdir()
    hot = root / "policy.json"
    hot.write_text("{}", encoding="utf-8")
    cold = root / "catalogue_explorer" / "research" / "XYZ" / "payload.json"
    cold.parent.mkdir(parents=True)
    cold.write_text('{"k": 1}', encoding="utf-8")
    seed_out = tmp_path / "seed_manifest.json"
    t0 = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    t1 = t0 + timedelta(days=DEMOTION_HYSTERESIS_DAYS + 1)
    seed = build_manifest_from_disk(
        root,
        repo_root=tmp_path,
        bucket_prefix="s3://test/ftse-library-cold/",
        now=t0,
    )
    demoted = build_manifest_from_disk(
        root,
        repo_root=tmp_path,
        parent_manifest=seed,
        bucket_prefix="s3://test/ftse-library-cold/",
        now=t1,
    )
    seed_out.write_text(json.dumps(demoted.to_dict(), indent=2), encoding="utf-8")

    out = tmp_path / "manifest.json"
    args = argparse.Namespace(
        root=root,
        output=out,
        parent=seed_out,
        bucket_prefix="s3://test/ftse-library-cold/",
        repo_root=tmp_path,
        dry_run=False,
        json=False,
    )
    assert cmd_remote_manifest_build(args) == 0
    loaded = parse_manifest(json.loads(out.read_text(encoding="utf-8")))
    assert len(loaded.objects) == 1
