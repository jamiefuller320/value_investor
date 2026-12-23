"""Tests for library cold dual-write (L760 PR5)."""

from __future__ import annotations

import json
from pathlib import Path

from value_investor.library_cold_dual_write import (
    BOTO3_MISSING_DETAIL,
    UploadSummary,
    apply_manifest_s3_residency_guard,
    bucket_and_key,
    manifest_objects_verified_in_s3,
    ops_finding_from_dual_write_status,
    print_probe_report,
    print_sync_report,
    probe_marker_body,
    run_cold_store_s3_probe,
    run_dual_write_sync,
    s3_upload_configured,
    upload_cold_blobs,
)
from value_investor.library_remote_manifest import (
    LibraryRemoteManifest,
    LibraryRemoteObject,
    new_generation_id,
)
from value_investor.library_remote_manifest_ops import (
    build_manifest_from_disk,
    is_library_cold_rel_path,
)


class _Body:
    def __init__(self, data: bytes) -> None:
        self._data = data

    def read(self) -> bytes:
        return self._data


class FakeS3:
    def __init__(self, *, fail_put_keys: frozenset[str] | None = None) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}
        self.put_calls = 0
        self.head_calls = 0
        self.fail_put_keys = fail_put_keys or frozenset()

    def head_object(self, *, Bucket: str, Key: str) -> dict:
        self.head_calls += 1
        if (Bucket, Key) not in self.objects:
            raise _NotFound()
        return {"ContentLength": len(self.objects[(Bucket, Key)])}

    def put_object(self, *, Bucket: str, Key: str, Body: bytes) -> dict:
        self.put_calls += 1
        if Key in self.fail_put_keys:
            raise RuntimeError("put denied")
        self.objects[(Bucket, Key)] = bytes(Body)
        return {}

    def list_objects_v2(self, *, Bucket: str, Prefix: str, MaxKeys: int = 1) -> dict:
        keys = [k for (b, k), _ in self.objects.items() if b == Bucket and k.startswith(Prefix)]
        keys = sorted(keys)[:MaxKeys]
        return {
            "KeyCount": len(keys),
            "Contents": [{"Key": k} for k in keys],
        }

    def get_object(self, *, Bucket: str, Key: str) -> dict:
        if (Bucket, Key) not in self.objects:
            raise _NotFound()
        return {"Body": _Body(self.objects[(Bucket, Key)])}


class _NotFound(Exception):
    response = {"Error": {"Code": "404"}}


def _minimal_cohort(repo: Path) -> None:
    data = repo / "docs" / "data"
    data.mkdir(parents=True, exist_ok=True)
    for name in (
        "decision_input_inventory.json",
        "library_decision_input_inventory.json",
        "strategy_book_memo_job.json",
    ):
        (data / name).write_text('{"rows": []}', encoding="utf-8")
    (data / "strategy_book_observe.json").write_text(
        '{"episodes": [], "events": []}',
        encoding="utf-8",
    )
    (data / "market_status.json").write_text('{"markets": []}', encoding="utf-8")


def test_bucket_and_key():
    bucket, key = bucket_and_key(
        "s3://ftse-value-investor-backups/ftse-value-investor/backups/ftse-library-cold/",
        "objects/sha256/ab/abcd",
    )
    assert bucket == "ftse-value-investor-backups"
    assert key.endswith("ftse-library-cold/objects/sha256/ab/abcd")


def test_upload_skips_existing(tmp_path: Path):
    lib = tmp_path / "library"
    body = (
        lib
        / "markets"
        / "m"
        / "screen"
        / "research"
        / "T"
        / "sources"
        / "filings"
        / "bodies"
        / "a.txt"
    )
    body.parent.mkdir(parents=True)
    body.write_text("same-content", encoding="utf-8")
    fake = FakeS3()
    prefix = "s3://bucket/prefix/ftse-library-cold/"
    first = upload_cold_blobs(lib, bucket_prefix=prefix, client=fake)
    assert first.keys_uploaded == 1
    second = upload_cold_blobs(lib, bucket_prefix=prefix, client=fake)
    assert second.keys_skipped == 1
    assert second.keys_uploaded == 0
    assert fake.put_calls == 1


def test_run_skips_without_aws(monkeypatch, tmp_path: Path):
    monkeypatch.delenv("BACKUP_S3_URI", raising=False)
    monkeypatch.delenv("AWS_ACCESS_KEY_ID", raising=False)
    repo = tmp_path / "repo"
    lib = repo / "docs" / "data" / "library"
    cold = lib / "catalogue_explorer" / "research" / "X" / "payload.json"
    cold.parent.mkdir(parents=True)
    cold.write_text("{}", encoding="utf-8")
    _minimal_cohort(repo)
    manifest = repo / "docs/data/library/remote_manifest.json"
    status = repo / "docs/data/library_cold_dual_write.json"
    outcome = run_dual_write_sync(
        repo_root=repo,
        library_root=lib,
        manifest_path=manifest,
        status_path=status,
    )
    assert outcome["upload"]["skipped"]
    assert outcome.get("manifest_unchanged") is True
    assert not manifest.is_file()
    assert status.is_file()
    assert s3_upload_configured() == (False, "BACKUP_S3_URI not set")


def test_run_without_aws_leaves_existing_manifest_unchanged(monkeypatch, tmp_path: Path):
    monkeypatch.delenv("BACKUP_S3_URI", raising=False)
    repo = tmp_path / "repo"
    lib = repo / "docs" / "data" / "library"
    lib.mkdir(parents=True)
    _minimal_cohort(repo)
    manifest = repo / "docs/data/library/remote_manifest.json"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    before = json.dumps(
        {
            "schema_version": 1,
            "store_kind": "s3",
            "bucket_prefix": "s3://bucket/prefix/ftse-library-cold/",
            "generation_id": "20260101T000000Z-00000000",
            "created_at": "2026-01-01T00:00:00Z",
            "objects": [],
            "prefixes": [],
            "residency": [],
            "stats": {"object_count": 0, "total_bytes": 0},
        }
    )
    manifest.write_text(before, encoding="utf-8")
    status = repo / "docs/data/library_cold_dual_write.json"
    outcome = run_dual_write_sync(
        repo_root=repo,
        library_root=lib,
        manifest_path=manifest,
        status_path=status,
    )
    assert outcome["manifest_generation_id"] == "20260101T000000Z-00000000"
    assert manifest.read_text(encoding="utf-8") == before


def test_manifest_excludes_objects_when_upload_fails(tmp_path: Path, monkeypatch):
    monkeypatch.setenv(
        "BACKUP_S3_URI",
        "s3://ftse-value-investor-backups/ftse-value-investor/backups/",
    )
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    repo = tmp_path / "repo"
    lib = repo / "docs" / "data" / "library"
    cold = lib / "catalogue_explorer" / "research" / "Z" / "fail.json"
    cold.parent.mkdir(parents=True)
    cold.write_text('{"fail":true}', encoding="utf-8")
    _minimal_cohort(repo)
    prefix = "s3://bucket/prefix/ftse-library-cold/"
    from value_investor.data_backup import sha256_file
    from value_investor.library_remote_manifest import content_addressed_s3_key

    digest = sha256_file(cold)
    s3_key = content_addressed_s3_key(digest)
    _, full_key = bucket_and_key(prefix, s3_key)
    upload = upload_cold_blobs(
        lib,
        bucket_prefix=prefix,
        client=FakeS3(fail_put_keys=frozenset({full_key})),
    )
    assert not upload.ok
    assert s3_key not in upload.confirmed_s3_keys
    built = build_manifest_from_disk(lib, bucket_prefix=prefix, repo_root=repo)
    guarded = apply_manifest_s3_residency_guard(built, upload=upload)
    assert guarded.objects == []


def test_manifest_drops_parent_row_when_upload_not_confirmed():
    prefix = "s3://bucket/prefix/ftse-library-cold/"
    rel = "catalogue_explorer/research/P/keep.json"
    digest = "a" * 64
    s3_key = f"objects/sha256/{digest[:2]}/{digest}"
    obj = LibraryRemoteObject(
        rel_path=rel,
        sha256=digest,
        bytes=12,
        s3_key=s3_key,
        content_addressed=True,
        first_seen_at="2026-01-01T00:00:00Z",
    )
    parent = LibraryRemoteManifest(
        bucket_prefix=prefix,
        generation_id=new_generation_id(),
        created_at="2026-01-01T00:00:00Z",
        objects=[obj],
    )
    manifest = LibraryRemoteManifest(
        bucket_prefix=prefix,
        generation_id=new_generation_id(),
        created_at="2026-01-02T00:00:00Z",
        objects=[obj],
        parent_generation_id=parent.generation_id,
    )
    upload = UploadSummary(
        configured=True,
        ok=False,
        skipped=False,
        reason=None,
        files_considered=1,
        keys_uploaded=0,
        keys_skipped=0,
        bytes_uploaded=0,
        errors=("put denied",),
        confirmed_s3_keys=frozenset(),
    )
    kept = manifest_objects_verified_in_s3(manifest, confirmed_s3_keys=upload.confirmed_s3_keys)
    assert kept == []


def test_ops_finding_on_upload_failure():
    finding = ops_finding_from_dual_write_status(
        {
            "sync": {
                "configured": True,
                "ok": False,
                "skipped": False,
                "bytes_uploaded": 12,
                "errors": ["key: denied"],
            }
        }
    )
    assert finding is not None
    assert "upload failed" in finding["title"].lower()
    assert "12" in finding["summary"]


def test_probe_fails_without_boto3(monkeypatch, capsys):
    monkeypatch.setenv(
        "BACKUP_S3_URI",
        "s3://ftse-value-investor-backups/ftse-value-investor/backups/",
    )
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    monkeypatch.setattr(
        "value_investor.library_cold_dual_write.create_s3_client",
        lambda: (None, BOTO3_MISSING_DETAIL),
    )
    result = run_cold_store_s3_probe(run_id="run-missing-boto3")
    assert not result["ok"]
    assert any(step["step"] == "boto3" and not step["ok"] for step in result["steps"])
    print_probe_report(result)
    out = capsys.readouterr().out
    assert "PROBE boto3: FAIL" in out
    assert "PROBE overall: FAIL" in out


def test_dual_write_fails_without_boto3(tmp_path: Path, monkeypatch, capsys):
    monkeypatch.setenv(
        "BACKUP_S3_URI",
        "s3://ftse-value-investor-backups/ftse-value-investor/backups/",
    )
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    repo = tmp_path / "repo"
    _minimal_cohort(repo)
    monkeypatch.setattr(
        "value_investor.library_cold_dual_write.create_s3_client",
        lambda: (None, BOTO3_MISSING_DETAIL),
    )
    outcome = run_dual_write_sync(
        repo_root=repo,
        library_root=repo / "docs" / "data" / "library",
        manifest_path=repo / "docs/data/library/remote_manifest.json",
        status_path=repo / "docs/data/library_cold_dual_write.json",
    )
    assert not outcome["upload"]["ok"]
    assert "boto3" in str(outcome["upload"]["reason"]).lower()
    print_sync_report(outcome)
    out = capsys.readouterr().out
    assert "SYNC boto3: FAIL" in out
    assert "SYNC overall: FAIL" in out


def test_s3_probe_passes_with_fake_client(monkeypatch):
    monkeypatch.setenv(
        "BACKUP_S3_URI",
        "s3://ftse-value-investor-backups/ftse-value-investor/backups/",
    )
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    fake = FakeS3()
    result = run_cold_store_s3_probe(run_id="run-99", client=fake)
    assert result["ok"]
    assert len(result["steps"]) == 3
    assert all(step["ok"] for step in result["steps"])
    marker_keys = [k for (_, k) in fake.objects if k.endswith("_probe/run-99.txt")]
    assert len(marker_keys) == 1
    assert fake.objects[("ftse-value-investor-backups", marker_keys[0])] == probe_marker_body(
        "run-99"
    )


def test_dual_write_with_fake_client(tmp_path: Path, monkeypatch):
    monkeypatch.setenv(
        "BACKUP_S3_URI",
        "s3://ftse-value-investor-backups/ftse-value-investor/backups/",
    )
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    repo = tmp_path / "repo"
    lib = repo / "docs" / "data" / "library"
    cold = lib / "catalogue_explorer" / "research" / "Y" / "p.json"
    cold.parent.mkdir(parents=True)
    cold.write_text('{"n":1}', encoding="utf-8")
    _minimal_cohort(repo)
    manifest = repo / "docs/data/library/remote_manifest.json"
    fake = FakeS3()
    status = repo / "docs/data/library_cold_dual_write.json"
    outcome = run_dual_write_sync(
        repo_root=repo,
        library_root=lib,
        manifest_path=manifest,
        status_path=status,
        client=fake,
    )
    assert outcome["upload"]["ok"]
    assert manifest.is_file()
    loaded = json.loads(manifest.read_text(encoding="utf-8"))
    assert loaded["schema_version"] == 1
    assert is_library_cold_rel_path("catalogue_explorer/research/Y/p.json")
