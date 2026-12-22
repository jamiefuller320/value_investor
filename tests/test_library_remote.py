"""LibraryStore read resolution (L760 PR3)."""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path

import pytest

from value_investor.library_remote import (
    LIBRARY_DATA_MODE_GIT,
    LIBRARY_DATA_MODE_HYBRID,
    LIBRARY_DATA_MODE_REMOTE,
    InMemoryColdFetcher,
    LibraryDataMissError,
    LibraryStore,
    filing_body_path_exists,
    read_library_json,
    reset_library_store_for_tests,
)
from value_investor.library_remote_manifest import (
    LibraryRemoteManifest,
    LibraryRemoteObject,
    new_generation_id,
)
from value_investor.research.market_store import filing_body_count


@pytest.fixture(autouse=True)
def _reset_store():
    reset_library_store_for_tests()
    yield
    reset_library_store_for_tests()


def _manifest_for(
    tmp_path: Path, rel: str, payload: bytes, *, bucket_prefix: str
) -> LibraryRemoteManifest:
    digest = hashlib.sha256(payload).hexdigest()
    obj = LibraryRemoteObject(
        rel_path=rel,
        sha256=digest,
        bytes=len(payload),
        s3_key=f"objects/sha256/{digest[:2]}/{digest}",
        content_addressed=True,
    )
    return LibraryRemoteManifest(
        bucket_prefix=bucket_prefix,
        generation_id=new_generation_id(),
        created_at="2026-12-22T08:00:00Z",
        objects=[obj],
        residency=[],
    )


def test_git_mode_unchanged_local_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    library_root = tmp_path / "docs/data/library"
    body = library_root / "markets/m1/screen/research/TICK/sources/filings/bodies/a.txt"
    body.parent.mkdir(parents=True)
    body.write_text("hello git", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    store = LibraryStore(library_root=library_root, mode=LIBRARY_DATA_MODE_GIT)
    assert store.read_text(body) == "hello git"
    assert not filing_body_path_exists(body.with_name("missing.txt"))


def test_hybrid_fetches_from_in_memory_cold(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    library_root = tmp_path / "docs/data/library"
    rel = "markets/m1/screen/research/TICK/sources/filings/bodies/remote.txt"
    path = library_root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = b"from s3"
    bucket_prefix = "s3://test-bucket/ftse-value-investor/backups/ftse-library-cold/"
    manifest = _manifest_for(tmp_path, rel, payload, bucket_prefix=bucket_prefix)
    fetcher = InMemoryColdFetcher()
    fetcher.put(manifest.objects[0].s3_key, payload, bucket_prefix=bucket_prefix)

    store = LibraryStore(
        library_root=library_root,
        mode=LIBRARY_DATA_MODE_HYBRID,
        manifest=manifest,
        fetcher=fetcher,
        cache_dir=tmp_path / "cache",
    )
    monkeypatch.chdir(tmp_path)

    assert store.is_available(path) is True
    assert store.read_text(path) == "from s3"
    cached = tmp_path / "cache" / rel
    assert cached.is_file()
    assert cached.read_bytes() == payload


def test_hybrid_miss_raises_library_data_miss(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    library_root = tmp_path / "docs/data/library"
    rel = "markets/m1/screen/research/TICK/sources/filings/bodies/missing.txt"
    path = library_root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    manifest = LibraryRemoteManifest(
        bucket_prefix="s3://b/cold/",
        generation_id=new_generation_id(),
        created_at="2026-12-22T08:00:00Z",
        objects=[],
        residency=[],
    )
    store = LibraryStore(
        library_root=library_root,
        mode=LIBRARY_DATA_MODE_HYBRID,
        manifest=manifest,
        fetcher=InMemoryColdFetcher(),
    )
    monkeypatch.chdir(tmp_path)

    assert store.is_available(path) is False
    with pytest.raises(LibraryDataMissError) as exc_info:
        store.read_text(path)
    assert exc_info.value.reason == "not_in_manifest"


def test_read_library_json_from_cold(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    library_root = tmp_path / "docs/data/library"
    rel = "markets/m1/screen/research/TICK/sources/filings/filings_index.json"
    path = library_root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"summary": {"with_body": 2}}).encode("utf-8")
    bucket_prefix = "s3://test-bucket/cold/"
    manifest = _manifest_for(tmp_path, rel, payload, bucket_prefix=bucket_prefix)
    fetcher = InMemoryColdFetcher()
    fetcher.put(manifest.objects[0].s3_key, payload, bucket_prefix=bucket_prefix)

    monkeypatch.setenv("LIBRARY_DATA_MODE", LIBRARY_DATA_MODE_HYBRID)
    reset_library_store_for_tests()
    global_store = LibraryStore(
        library_root=library_root,
        mode=LIBRARY_DATA_MODE_HYBRID,
        manifest=manifest,
        fetcher=fetcher,
    )
    import value_investor.library_remote.store as store_mod

    store_mod._store_singleton = global_store
    monkeypatch.chdir(tmp_path)

    doc = read_library_json(path)
    assert doc["summary"]["with_body"] == 2


def test_filing_body_count_swallows_remote_miss_and_logs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
):
    caplog.set_level(logging.WARNING, logger="value_investor.library_remote.miss_log")

    library_root = tmp_path / "docs/data/library"
    ticker_dir = library_root / "markets/m1/screen/research/TICK"
    rel = "markets/m1/screen/research/TICK/sources/filings/filings_index.json"
    ticker_dir.mkdir(parents=True)
    payload = json.dumps({"summary": {"with_body": 5}}).encode("utf-8")
    manifest = _manifest_for(tmp_path, rel, payload, bucket_prefix="s3://b/cold/")
    store = LibraryStore(
        library_root=library_root,
        mode=LIBRARY_DATA_MODE_REMOTE,
        manifest=manifest,
        fetcher=InMemoryColdFetcher(),
    )
    import value_investor.library_remote.store as store_mod

    store_mod._store_singleton = store
    monkeypatch.chdir(tmp_path)

    assert filing_body_count(ticker_dir) == 0
    assert "library cold read miss" in caplog.text
    assert rel in caplog.text
