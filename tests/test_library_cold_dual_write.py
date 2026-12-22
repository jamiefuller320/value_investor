"""Tests for library cold dual-write (L760 PR5)."""

from __future__ import annotations

import json
from pathlib import Path

from value_investor.library_cold_dual_write import (
    bucket_and_key,
    ops_finding_from_dual_write_status,
    run_dual_write_sync,
    s3_upload_configured,
    upload_cold_blobs,
)
from value_investor.library_remote_manifest_ops import is_library_cold_rel_path


class FakeS3:
    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}
        self.put_calls = 0
        self.head_calls = 0

    def head_object(self, *, Bucket: str, Key: str) -> dict:
        self.head_calls += 1
        if (Bucket, Key) not in self.objects:
            raise _NotFound()
        return {"ContentLength": len(self.objects[(Bucket, Key)])}

    def put_object(self, *, Bucket: str, Key: str, Body: bytes) -> dict:
        self.put_calls += 1
        self.objects[(Bucket, Key)] = bytes(Body)
        return {}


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
    assert manifest.is_file()
    assert s3_upload_configured() == (False, "BACKUP_S3_URI not set")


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
