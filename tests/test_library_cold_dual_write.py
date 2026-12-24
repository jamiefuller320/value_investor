"""Tests for library cold dual-write (L760 PR5)."""

from __future__ import annotations

import json
import time
from pathlib import Path

from value_investor.library_cold_dual_write import (
    BOTO3_MISSING_DETAIL,
    CheckpointCadence,
    UploadResumeCursor,
    UploadSummary,
    apply_manifest_s3_residency_guard,
    bucket_and_key,
    full_key_to_manifest_s3_key,
    index_for_anchor_rel_path,
    list_confirmed_manifest_s3_keys,
    manifest_objects_verified_in_s3,
    ops_finding_from_dual_write_status,
    print_probe_report,
    print_sync_report,
    probe_marker_body,
    resolve_upload_resume,
    resolve_upload_tour,
    run_cold_store_s3_probe,
    run_dual_write_sync,
    s3_upload_configured,
    upload_cold_blobs,
    upload_tour_file_indices,
)
from value_investor.library_cold_dual_write_git import CheckpointPushResult
from value_investor.library_remote_manifest import (
    LibraryRemoteManifest,
    LibraryRemoteObject,
    new_generation_id,
)
from value_investor.library_remote_manifest_ops import (
    build_manifest_from_disk,
    is_library_cold_rel_path,
    iter_cold_library_files,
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

    def get_paginator(self, operation_name: str) -> _ListPaginator:
        return _ListPaginator(self)


class _ListPaginator:
    def __init__(self, client: FakeS3) -> None:
        self._client = client

    def paginate(self, *, Bucket: str, Prefix: str, **kwargs: object) -> list[dict]:
        keys = [
            k for (b, k), _ in self._client.objects.items() if b == Bucket and k.startswith(Prefix)
        ]
        return [{"Contents": [{"Key": k} for k in sorted(keys)]}]


class _NotFound(Exception):
    response = {"Error": {"Code": "404"}}


class FailOncePutS3(FakeS3):
    """Fail the first put per full S3 key, then succeed."""

    def __init__(self, fail_full_keys: frozenset[str]) -> None:
        super().__init__()
        self.fail_full_keys = fail_full_keys
        self._failed_once: set[str] = set()

    def put_object(self, *, Bucket: str, Key: str, Body: bytes) -> dict:
        if Key not in self._failed_once and Key in self.fail_full_keys:
            self._failed_once.add(Key)
            raise RuntimeError("fail once")
        return super().put_object(Bucket=Bucket, Key=Key, Body=Body)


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
    first, _ = upload_cold_blobs(lib, bucket_prefix=prefix, client=fake)
    assert first.keys_uploaded == 1
    assert first.complete
    listed = list_confirmed_manifest_s3_keys(fake, prefix)
    assert len(listed) == 1
    second, _ = upload_cold_blobs(
        lib,
        bucket_prefix=prefix,
        client=fake,
        existing_keys=listed,
    )
    assert second.keys_skipped == 1
    assert second.keys_uploaded == 0
    assert fake.put_calls == 1
    heads_after_first = fake.head_calls
    third, _ = upload_cold_blobs(
        lib,
        bucket_prefix=prefix,
        client=fake,
        existing_keys=listed,
    )
    assert third.keys_skipped == 1
    assert fake.head_calls == heads_after_first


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
    upload, _ = upload_cold_blobs(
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
        unique_keys_total=1,
        keys_uploaded=0,
        keys_skipped=0,
        keys_done=0,
        bytes_uploaded=0,
        complete=False,
        stopped_early=False,
        stop_reason=None,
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
    assert outcome["upload"]["complete"]
    status_payload = json.loads(status.read_text(encoding="utf-8"))
    assert status_payload["sync"]["complete"] is True


def test_full_key_to_manifest_s3_key():
    full = "ftse-value-investor/backups/ftse-library-cold/objects/sha256/ab/abcd"
    base = "ftse-value-investor/backups/ftse-library-cold"
    assert full_key_to_manifest_s3_key(full, base) == "objects/sha256/ab/abcd"


def test_checkpoint_cadence_keys():
    cadence = CheckpointCadence(
        interval_seconds=3600,
        every_keys=2,
        _last_checkpoint_monotonic=time.monotonic(),
        _keys_at_last=0,
    )
    assert not cadence.should_checkpoint(1)
    assert cadence.should_checkpoint(2)
    cadence.mark_checkpoint(2)
    assert not cadence.should_checkpoint(3)
    assert cadence.should_checkpoint(4)


def test_checkpoint_cadence_ignores_skips_for_key_threshold():
    cadence = CheckpointCadence(
        interval_seconds=3600,
        every_keys=2,
        _last_checkpoint_monotonic=time.monotonic(),
        _keys_at_last=0,
    )
    assert not cadence.should_checkpoint(0)
    cadence.mark_checkpoint(0)
    assert not cadence.should_checkpoint(1)


def test_checkpoint_cadence_time():
    cadence = CheckpointCadence(
        interval_seconds=0.05,
        every_keys=10_000,
        _last_checkpoint_monotonic=time.monotonic() - 0.1,
        _keys_at_last=0,
    )
    assert cadence.should_checkpoint(1)


def test_upload_stops_on_time_budget(tmp_path: Path):
    lib = tmp_path / "library"
    for idx in range(3):
        body = (
            lib
            / "catalogue_explorer"
            / "research"
            / f"T{idx}"
            / "sources"
            / "filings"
            / "bodies"
            / "a.txt"
        )
        body.parent.mkdir(parents=True)
        body.write_text(f"content-{idx}", encoding="utf-8")
    fake = FakeS3()
    prefix = "s3://bucket/prefix/ftse-library-cold/"
    summary, cursor = upload_cold_blobs(
        lib,
        bucket_prefix=prefix,
        client=fake,
        upload_deadline_epoch=time.time() - 1,
    )
    assert summary.stopped_early
    assert summary.stop_reason == "upload_time_budget"
    assert summary.keys_done < summary.unique_keys_total
    assert cursor is not None
    assert cursor.tour_position == 0
    assert not summary.complete
    assert summary.ok


def test_partial_manifest_written_on_budget_stop(tmp_path: Path):
    lib = tmp_path / "library"
    for idx in range(3):
        body = (
            lib
            / "markets"
            / "m"
            / "screen"
            / "research"
            / f"T{idx}"
            / "sources"
            / "filings"
            / "bodies"
            / "a.txt"
        )
        body.parent.mkdir(parents=True)
        body.write_text(f"payload-{idx}", encoding="utf-8")
    fake = FakeS3()
    prefix = "s3://bucket/prefix/ftse-library-cold/"
    summary, _ = upload_cold_blobs(
        lib,
        bucket_prefix=prefix,
        client=fake,
        upload_deadline_epoch=time.time() - 1,
    )
    assert summary.stopped_early
    repo = tmp_path / "repo"
    _minimal_cohort(repo)
    manifest_path = repo / "docs/data/library/remote_manifest.json"
    status_path = repo / "docs/data/library_cold_dual_write.json"
    from value_investor.library_cold_dual_write import persist_dual_write_artifacts

    persist_dual_write_artifacts(
        repo_root=repo,
        library_root=lib,
        manifest_path=manifest_path,
        status_path=status_path,
        bucket_prefix=prefix,
        parent_manifest=None,
        upload=summary,
        generation_id="20260101T000000Z-00000000",
        dry_run=False,
    )
    payload = json.loads(status_path.read_text(encoding="utf-8"))
    assert payload["sync"]["complete"] is False
    assert manifest_path.is_file()


def test_checkpoint_push_failure_does_not_stop_upload(tmp_path: Path, monkeypatch):
    monkeypatch.setenv(
        "BACKUP_S3_URI",
        "s3://ftse-value-investor-backups/ftse-value-investor/backups/",
    )
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    repo = tmp_path / "repo"
    lib = repo / "docs" / "data" / "library"
    for idx in range(3):
        path = lib / "catalogue_explorer" / "research" / f"K{idx}" / "f.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"i": idx}), encoding="utf-8")
    _minimal_cohort(repo)
    manifest = repo / "docs/data/library/remote_manifest.json"
    status = repo / "docs/data/library_cold_dual_write.json"
    fake = FakeS3()
    push_calls: list[int] = []

    def fail_push(*args, **kwargs) -> CheckpointPushResult:
        push_calls.append(1)
        return CheckpointPushResult(
            attempted=True,
            pushed=False,
            ok=False,
            detail="simulated push rejection",
        )

    outcome = run_dual_write_sync(
        repo_root=repo,
        library_root=lib,
        manifest_path=manifest,
        status_path=status,
        client=fake,
        cadence=CheckpointCadence(
            interval_seconds=0,
            every_keys=1,
            _last_checkpoint_monotonic=time.monotonic(),
            _keys_at_last=0,
        ),
        checkpoint_push_fn=fail_push,
    )
    assert outcome["upload"]["ok"]
    assert outcome["upload"]["keys_uploaded"] == 3
    assert outcome["upload"]["complete"]
    assert len(push_calls) >= 1
    assert manifest.is_file()
    assert outcome["manifest_object_count"] >= 0


def test_run_invokes_checkpoint_cadence(tmp_path: Path, monkeypatch):
    monkeypatch.setenv(
        "BACKUP_S3_URI",
        "s3://ftse-value-investor-backups/ftse-value-investor/backups/",
    )
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    repo = tmp_path / "repo"
    lib = repo / "docs" / "data" / "library"
    for idx in range(2):
        path = lib / "catalogue_explorer" / "research" / f"C{idx}" / "f.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"idx": idx}), encoding="utf-8")
    _minimal_cohort(repo)
    manifest = repo / "docs/data/library/remote_manifest.json"
    status = repo / "docs/data/library_cold_dual_write.json"
    fake = FakeS3()
    checkpoints: list[int] = []

    def track_push(*args, **kwargs) -> CheckpointPushResult:
        checkpoints.append(1)
        return CheckpointPushResult(attempted=True, pushed=True, ok=True, detail="ok")

    run_dual_write_sync(
        repo_root=repo,
        library_root=lib,
        manifest_path=manifest,
        status_path=status,
        client=fake,
        cadence=CheckpointCadence(
            interval_seconds=0,
            every_keys=1,
            _last_checkpoint_monotonic=time.monotonic(),
            _keys_at_last=0,
        ),
        checkpoint_push_fn=track_push,
    )
    assert len(checkpoints) >= 2


def _cold_file(lib: Path, ticker: str, name: str = "a.txt") -> Path:
    body = (
        lib
        / "catalogue_explorer"
        / "research"
        / ticker
        / "sources"
        / "filings"
        / "bodies"
        / name
    )
    body.parent.mkdir(parents=True, exist_ok=True)
    return body


def test_iter_cold_library_files_sorted(tmp_path: Path):
    lib = tmp_path / "library"
    _cold_file(lib, "Z").write_text("z", encoding="utf-8")
    _cold_file(lib, "A").write_text("a", encoding="utf-8")
    files = iter_cold_library_files(lib)
    rels = [p.relative_to(lib.resolve()).as_posix() for p in files]
    assert rels == sorted(rels)


def test_upload_tour_indices_wrap():
    assert upload_tour_file_indices(2, 4) == [2, 3, 0, 1]
    assert upload_tour_file_indices(0, 3) == [0, 1, 2]


def test_resolve_upload_resume_tolerates_unique_keys_growth(tmp_path: Path):
    lib = tmp_path / "library"
    _cold_file(lib, "A").write_text("one", encoding="utf-8")
    files = iter_cold_library_files(lib)
    anchor = files[0].relative_to(lib.resolve()).as_posix()
    cursor = UploadResumeCursor(
        tour_origin_anchor_rel_path=anchor,
        anchor_rel_path=anchor,
        tour_position=0,
        file_index=0,
        keys_done_cumulative=42,
        unique_keys_total=148203,
    ).to_dict()
    start, baseline, validated = resolve_upload_resume(
        stored_cursor=cursor,
        files=files,
        library_root=lib,
        unique_keys_total=148326,
        prior_sync_complete=False,
    )
    assert validated is not None
    assert start == 0
    assert baseline == 42


def test_resolve_upload_resume_rejects_bad_anchor(tmp_path: Path):
    lib = tmp_path / "library"
    _cold_file(lib, "A").write_text("one", encoding="utf-8")
    files = iter_cold_library_files(lib)
    origin = files[0].relative_to(lib.resolve()).as_posix()
    cursor = UploadResumeCursor(
        tour_origin_anchor_rel_path=origin,
        anchor_rel_path="wrong/path.txt",
        tour_position=0,
        file_index=0,
        keys_done_cumulative=0,
        unique_keys_total=1,
    ).to_dict()
    start, _, validated = resolve_upload_resume(
        stored_cursor=cursor,
        files=files,
        library_root=lib,
        unique_keys_total=1,
        prior_sync_complete=False,
    )
    assert start == 0
    assert validated is None


def test_upload_resumes_from_file_index(tmp_path: Path):
    lib = tmp_path / "library"
    paths = []
    for idx in range(4):
        p = _cold_file(lib, f"T{idx}")
        p.write_text(f"payload-{idx}", encoding="utf-8")
        paths.append(p)
    files = iter_cold_library_files(lib)
    assert len(files) == 4
    fake = FakeS3()
    prefix = "s3://bucket/prefix/ftse-library-cold/"
    listed = frozenset()

    first, cursor_after = upload_cold_blobs(
        lib,
        bucket_prefix=prefix,
        client=fake,
        existing_keys=listed,
        upload_deadline_epoch=time.time() - 1,
    )
    assert first.stopped_early
    assert cursor_after is not None
    assert first.keys_done == 0

    resume_idx = 2
    second, _ = upload_cold_blobs(
        lib,
        bucket_prefix=prefix,
        client=fake,
        existing_keys=listed,
        start_file_index=resume_idx,
        keys_done_baseline=10,
        resume_from_file_index=resume_idx,
    )
    assert second.keys_done == 4
    assert second.keys_done_cumulative == 14
    assert second.complete
    assert second.resume_from_file_index == resume_idx
    assert fake.put_calls == 4


def test_run_persists_and_resumes_upload_cursor(tmp_path: Path, monkeypatch):
    monkeypatch.setenv(
        "BACKUP_S3_URI",
        "s3://ftse-value-investor-backups/ftse-value-investor/backups/",
    )
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    repo = tmp_path / "repo"
    lib = repo / "docs" / "data" / "library"
    for idx in range(4):
        _cold_file(lib, f"K{idx}").write_text(json.dumps({"i": idx}), encoding="utf-8")
    _minimal_cohort(repo)
    manifest = repo / "docs/data/library/remote_manifest.json"
    status = repo / "docs/data/library_cold_dual_write.json"
    files = iter_cold_library_files(lib)
    origin_rel = files[0].relative_to(lib.resolve()).as_posix()
    anchor_rel = files[2].relative_to(lib.resolve()).as_posix()
    status.parent.mkdir(parents=True, exist_ok=True)
    status.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "sync": {"complete": False, "configured": True, "ok": True},
                "upload_cursor": {
                    "tour_origin_anchor_rel_path": origin_rel,
                    "anchor_rel_path": anchor_rel,
                    "tour_position": 2,
                    "file_index": 2,
                    "keys_done_cumulative": 2,
                    "unique_keys_total": 4,
                    "errored_file_rel_paths": [],
                },
            }
        ),
        encoding="utf-8",
    )
    fake = FakeS3()
    run_dual_write_sync(
        repo_root=repo,
        library_root=lib,
        manifest_path=manifest,
        status_path=status,
        client=fake,
    )
    payload = json.loads(status.read_text(encoding="utf-8"))
    assert payload["sync"]["resume_from_file_index"] == 0
    assert payload["sync"]["keys_done"] == 2
    assert payload["sync"]["keys_done_cumulative"] == 4
    assert payload["sync"]["complete"] is True
    assert fake.put_calls == 2
    assert "upload_cursor" not in payload


def test_new_files_before_anchor_uploaded_in_wrap(tmp_path: Path):
    lib = tmp_path / "library"
    for ticker in ("T0", "T2", "T3"):
        _cold_file(lib, ticker).write_text(f"body-{ticker}", encoding="utf-8")
    files = iter_cold_library_files(lib)
    anchor_rel = files[1].relative_to(lib.resolve()).as_posix()
    new_path = _cold_file(lib, "T1")
    new_path.write_text("inserted-in-wrap-leg", encoding="utf-8")
    files = iter_cold_library_files(lib)
    assert len(files) == 4
    start = index_for_anchor_rel_path(files, library_root=lib, anchor_rel_path=anchor_rel)
    assert start == 2
    fake = FakeS3()
    prefix = "s3://bucket/prefix/ftse-library-cold/"
    summary, _ = upload_cold_blobs(
        lib,
        bucket_prefix=prefix,
        client=fake,
        existing_keys=frozenset(),
        start_file_index=start,
        resume_from_file_index=start,
    )
    assert summary.complete
    assert fake.put_calls == 4
    from value_investor.data_backup import sha256_file
    from value_investor.library_remote_manifest import content_addressed_s3_key

    _, full_new_key = bucket_and_key(
        prefix,
        content_addressed_s3_key(sha256_file(new_path)),
    )
    assert full_new_key in {k for (_, k) in fake.objects}


def test_forward_end_not_complete_until_wrap(tmp_path: Path, monkeypatch):
    lib = tmp_path / "library"
    for idx in range(4):
        _cold_file(lib, f"T{idx}").write_text(f"c-{idx}", encoding="utf-8")
    fake = FakeS3()
    prefix = "s3://bucket/prefix/ftse-library-cold/"
    real_time = time.time
    checks = {"n": 0}

    def fake_time() -> float:
        checks["n"] += 1
        if checks["n"] > 3:
            return real_time() + 99999
        return real_time()

    monkeypatch.setattr("value_investor.library_cold_dual_write.time.time", fake_time)
    summary, cursor = upload_cold_blobs(
        lib,
        bucket_prefix=prefix,
        client=fake,
        existing_keys=frozenset(),
        start_file_index=2,
        resume_from_file_index=2,
        upload_deadline_epoch=real_time() + 1000,
    )
    assert not summary.complete
    assert summary.stopped_early
    assert cursor is not None
    assert cursor.file_index == 1
    assert fake.put_calls == 3


def test_errored_wrap_file_succeeds_on_following_run(tmp_path: Path):
    lib = tmp_path / "library"
    for idx in range(4):
        _cold_file(lib, f"T{idx}").write_text(f"payload-{idx}", encoding="utf-8")
    files = iter_cold_library_files(lib)
    wrap_target = files[0]
    prefix = "s3://bucket/prefix/ftse-library-cold/"
    from value_investor.data_backup import sha256_file
    from value_investor.library_remote_manifest import content_addressed_s3_key

    digest = sha256_file(wrap_target)
    s3_key = content_addressed_s3_key(digest)
    _, fail_key = bucket_and_key(prefix, s3_key)
    fake = FailOncePutS3(fail_full_keys=frozenset({fail_key}))
    start = index_for_anchor_rel_path(
        files,
        library_root=lib,
        anchor_rel_path=files[2].relative_to(lib.resolve()).as_posix(),
    )
    first, cursor_after = upload_cold_blobs(
        lib,
        bucket_prefix=prefix,
        client=fake,
        existing_keys=frozenset(),
        start_file_index=start,
        resume_from_file_index=start,
    )
    assert not first.complete
    assert cursor_after is not None
    assert any("T0/" in rel for rel in cursor_after.errored_file_rel_paths)
    tour_state, _ = resolve_upload_tour(
        stored_cursor=cursor_after.to_dict(),
        files=iter_cold_library_files(lib),
        library_root=lib,
        unique_keys_total=4,
        prior_sync_complete=False,
    )
    second, second_cursor = upload_cold_blobs(
        lib,
        bucket_prefix=prefix,
        client=fake,
        existing_keys=frozenset(),
        tour_state=tour_state,
    )
    assert second.complete
    assert second_cursor is None


def test_upload_cursor_cleared_when_complete(tmp_path: Path, monkeypatch):
    monkeypatch.setenv(
        "BACKUP_S3_URI",
        "s3://ftse-value-investor-backups/ftse-value-investor/backups/",
    )
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    repo = tmp_path / "repo"
    lib = repo / "docs" / "data" / "library"
    _cold_file(lib, "DONE").write_text("{}", encoding="utf-8")
    _minimal_cohort(repo)
    manifest = repo / "docs/data/library/remote_manifest.json"
    status_path = repo / "docs/data/library_cold_dual_write.json"
    status_path.parent.mkdir(parents=True, exist_ok=True)
    status_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "upload_cursor": {
                    "tour_origin_anchor_rel_path": "catalogue_explorer/research/DONE/sources/filings/bodies/a.txt",
                    "anchor_rel_path": "catalogue_explorer/research/DONE/sources/filings/bodies/a.txt",
                    "tour_position": 0,
                    "file_index": 0,
                    "keys_done_cumulative": 0,
                    "unique_keys_total": 1,
                },
                "sync": {"complete": False},
            }
        ),
        encoding="utf-8",
    )
    run_dual_write_sync(
        repo_root=repo,
        library_root=lib,
        manifest_path=manifest,
        status_path=status_path,
        client=FakeS3(),
    )
    payload = json.loads(status_path.read_text(encoding="utf-8"))
    assert payload["sync"]["complete"] is True
    assert "upload_cursor" not in payload


def test_tour_spans_multiple_runs(tmp_path: Path, monkeypatch):
    lib = tmp_path / "library"
    for idx in range(6):
        _cold_file(lib, f"T{idx}").write_text(f"body-{idx}", encoding="utf-8")
    prefix = "s3://bucket/prefix/ftse-library-cold/"
    fake = FakeS3()
    real_time = time.time
    ticks = {"n": 0}

    def make_deadline(stop_after_files: int):
        ticks["n"] = 0

        def fake_time() -> float:
            ticks["n"] += 1
            if ticks["n"] > stop_after_files:
                return real_time() + 99999
            return real_time()

        monkeypatch.setattr("value_investor.library_cold_dual_write.time.time", fake_time)
        return real_time() + 1000

    deadline = make_deadline(2)
    first, cursor1 = upload_cold_blobs(
        lib,
        bucket_prefix=prefix,
        client=fake,
        existing_keys=frozenset(),
        upload_deadline_epoch=deadline,
    )
    assert not first.complete
    assert cursor1 is not None
    listed = list_confirmed_manifest_s3_keys(fake, prefix)

    state1, _ = resolve_upload_tour(
        stored_cursor=cursor1.to_dict(),
        files=iter_cold_library_files(lib),
        library_root=lib,
        unique_keys_total=6,
        prior_sync_complete=False,
    )
    deadline = make_deadline(2)
    second, cursor2 = upload_cold_blobs(
        lib,
        bucket_prefix=prefix,
        client=fake,
        existing_keys=listed,
        tour_state=state1,
        upload_deadline_epoch=deadline,
    )
    assert not second.complete
    assert cursor2 is not None
    listed = list_confirmed_manifest_s3_keys(fake, prefix)

    state2, _ = resolve_upload_tour(
        stored_cursor=cursor2.to_dict(),
        files=iter_cold_library_files(lib),
        library_root=lib,
        unique_keys_total=6,
        prior_sync_complete=False,
    )
    files_count = len(iter_cold_library_files(lib))
    tour = upload_tour_file_indices(0, files_count)
    remaining = len(tour) - state2.tour_position
    assert remaining == 2

    from value_investor import library_cold_dual_write as lcw
    from value_investor.data_backup import sha256_file as real_sha256

    hash_calls = {"n": 0}

    def counting_sha(path: Path):
        hash_calls["n"] += 1
        return real_sha256(path)

    monkeypatch.setattr(lcw, "count_unique_content_keys", lambda _root: files_count)
    hash_calls["n"] = 0
    monkeypatch.setattr(lcw, "sha256_file", counting_sha)
    deadline = make_deadline(remaining)
    third, cursor3 = upload_cold_blobs(
        lib,
        bucket_prefix=prefix,
        client=fake,
        existing_keys=listed,
        tour_state=state2,
        upload_deadline_epoch=deadline,
    )
    assert third.complete
    assert not third.stopped_early
    assert cursor3 is None
    assert hash_calls["n"] == remaining
    assert fake.put_calls == 6
