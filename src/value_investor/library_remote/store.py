"""Resolve reads under ``docs/data/library`` via git, hybrid, or remote cold store."""

from __future__ import annotations

import gzip
import json
import os
from pathlib import Path
from typing import Any

from value_investor.library_cold_store import library_cold_uri
from value_investor.library_remote.errors import LibraryDataMissError
from value_investor.library_remote.fetcher import Boto3ColdFetcher, LibraryColdFetcher
from value_investor.library_remote_manifest import (
    DEFAULT_MANIFEST_PATH,
    LibraryRemoteManifest,
    LibraryRemoteObject,
    load_manifest,
    normalize_library_rel_path,
)
from value_investor.storage import resolve_json_path

LIBRARY_DATA_MODE_GIT = "git"
LIBRARY_DATA_MODE_HYBRID = "hybrid"
LIBRARY_DATA_MODE_REMOTE = "remote"
_LIBRARY_DATA_MODES = frozenset(
    {LIBRARY_DATA_MODE_GIT, LIBRARY_DATA_MODE_HYBRID, LIBRARY_DATA_MODE_REMOTE}
)

DEFAULT_LIBRARY_ROOT = Path("docs/data/library")

_store_singleton: LibraryStore | None = None


def library_data_mode(explicit: str | None = None) -> str:
    raw = (
        str(
            explicit
            if explicit is not None
            else os.environ.get("LIBRARY_DATA_MODE") or LIBRARY_DATA_MODE_GIT
        )
        .strip()
        .lower()
    )
    if raw not in _LIBRARY_DATA_MODES:
        return LIBRARY_DATA_MODE_GIT
    return raw


def path_is_library_data(path: Path, *, library_root: Path | None = None) -> bool:
    return LibraryStore(library_root=library_root).is_under_library(path)


def reset_library_store_for_tests() -> None:
    global _store_singleton
    _store_singleton = None
    from value_investor.library_remote.miss_log import reset_library_miss_log_for_tests

    reset_library_miss_log_for_tests()


def get_library_store() -> LibraryStore:
    global _store_singleton
    if _store_singleton is None:
        _store_singleton = LibraryStore.from_env()
    return _store_singleton


def library_path_available(path: Path) -> bool:
    return get_library_store().is_available(path)


def read_library_text(path: Path, *, encoding: str = "utf-8", errors: str = "replace") -> str:
    return get_library_store().read_text(path, encoding=encoding, errors=errors)


def read_library_json(path: Path) -> Any:
    return get_library_store().read_json(path)


class LibraryStore:
    """Read library paths from disk and/or S3 per ``LIBRARY_DATA_MODE``."""

    def __init__(
        self,
        *,
        library_root: Path | None = None,
        mode: str | None = None,
        manifest: LibraryRemoteManifest | None = None,
        manifest_path: Path | None = None,
        fetcher: LibraryColdFetcher | None = None,
        cache_dir: Path | None = None,
    ) -> None:
        self.library_root = Path(library_root or DEFAULT_LIBRARY_ROOT).resolve()
        self.mode = library_data_mode(mode)
        self.manifest_path = Path(manifest_path or DEFAULT_MANIFEST_PATH)
        self._manifest = manifest
        self._objects_by_rel: dict[str, LibraryRemoteObject] | None = None
        self.fetcher = fetcher
        self.cache_dir = Path(cache_dir) if cache_dir is not None else None

    @classmethod
    def from_env(cls) -> LibraryStore:
        mode = library_data_mode()
        manifest = None
        if mode != LIBRARY_DATA_MODE_GIT and DEFAULT_MANIFEST_PATH.is_file():
            try:
                manifest = load_manifest(DEFAULT_MANIFEST_PATH)
            except (OSError, ValueError, TypeError):
                manifest = None
        prefix_override = os.environ.get("LIBRARY_S3_PREFIX", "").strip()
        if manifest is not None and prefix_override.startswith("s3://"):
            manifest = LibraryRemoteManifest.from_dict(
                {**manifest.to_dict(), "bucket_prefix": prefix_override.rstrip("/") + "/"}
            )
        fetcher: LibraryColdFetcher | None = None
        if mode != LIBRARY_DATA_MODE_GIT:
            cold_uri = (
                prefix_override if prefix_override.startswith("s3://") else library_cold_uri()
            )
            if cold_uri:
                fetcher = Boto3ColdFetcher()
        return cls(mode=mode, manifest=manifest, fetcher=fetcher)

    def is_under_library(self, path: Path) -> bool:
        try:
            path.resolve().relative_to(self.library_root)
            return True
        except ValueError:
            return False

    def rel_path_for(self, path: Path) -> str | None:
        if not self.is_under_library(path):
            return None
        rel = path.resolve().relative_to(self.library_root)
        return normalize_library_rel_path(rel.as_posix())

    def _manifest_loaded(self) -> LibraryRemoteManifest | None:
        if self._manifest is not None:
            return self._manifest
        if self.mode == LIBRARY_DATA_MODE_GIT:
            return None
        if not self.manifest_path.is_file():
            return None
        try:
            self._manifest = load_manifest(self.manifest_path)
        except (OSError, ValueError, TypeError):
            self._manifest = None
        return self._manifest

    def _object_index(self) -> dict[str, LibraryRemoteObject]:
        if self._objects_by_rel is not None:
            return self._objects_by_rel
        manifest = self._manifest_loaded()
        if manifest is None:
            self._objects_by_rel = {}
            return self._objects_by_rel
        self._objects_by_rel = {obj.rel_path: obj for obj in manifest.objects}
        return self._objects_by_rel

    def _disk_available(self, path: Path) -> bool:
        if path.is_file():
            return True
        if path.suffix == ".json" or path.name.endswith(".json"):
            return resolve_json_path(path) is not None
        return False

    def is_available(self, path: Path) -> bool:
        path = Path(path)
        if self._disk_available(path):
            return True
        if self.mode == LIBRARY_DATA_MODE_GIT:
            return False
        rel = self.rel_path_for(path)
        if rel is None:
            return self._disk_available(path)
        return rel in self._object_index()

    def read_text(self, path: Path, *, encoding: str = "utf-8", errors: str = "replace") -> str:
        data = self.read_bytes(path)
        return data.decode(encoding, errors=errors)

    def read_bytes(self, path: Path) -> bytes:
        path = Path(path)
        if self._disk_available(path):
            resolved = resolve_json_path(path) if path.suffix in {".json", ".gz"} else path
            target = resolved if resolved is not None and resolved.is_file() else path
            return target.read_bytes()

        rel = self.rel_path_for(path)
        if rel is None or self.mode == LIBRARY_DATA_MODE_GIT:
            raise FileNotFoundError(path)

        obj = self._object_index().get(rel)
        if obj is None:
            raise LibraryDataMissError(rel, "not_in_manifest")

        manifest = self._manifest_loaded()
        if manifest is None:
            raise LibraryDataMissError(rel, "manifest_unavailable")

        cached = self._cache_path(rel)
        if cached is not None and cached.is_file():
            payload = cached.read_bytes()
            if self._sha_matches(payload, obj):
                return payload

        fetcher = self.fetcher
        if fetcher is None:
            raise LibraryDataMissError(rel, "no_fetcher")

        try:
            payload = fetcher.fetch_object(
                bucket_prefix=manifest.bucket_prefix,
                s3_key=obj.s3_key,
                expected_sha256=obj.sha256,
                expected_bytes=obj.bytes,
            )
        except (KeyError, OSError, ValueError) as exc:
            raise LibraryDataMissError(rel, f"fetch_failed:{exc}") from exc

        if cached is not None:
            cached.parent.mkdir(parents=True, exist_ok=True)
            cached.write_bytes(payload)
        return payload

    def read_json(self, path: Path) -> Any:
        path = Path(path)
        if self._disk_available(path):
            from value_investor.storage import read_json as storage_read_json

            return storage_read_json(path)

        rel = self.rel_path_for(path)
        if rel is None or self.mode == LIBRARY_DATA_MODE_GIT:
            from value_investor.storage import read_json as storage_read_json

            return storage_read_json(path)

        resolved_rel = rel
        if not rel.endswith(".json") and not rel.endswith(".json.gz"):
            gzip_rel = f"{rel}.json.gz"
            plain_rel = f"{rel}.json"
            index = self._object_index()
            if gzip_rel in index:
                resolved_rel = gzip_rel
            elif plain_rel in index:
                resolved_rel = plain_rel

        payload = self.read_bytes(self.library_root / resolved_rel)
        if resolved_rel.endswith(".gz") or resolved_rel.endswith(".json.gz"):
            return json.loads(gzip.decompress(payload).decode("utf-8"))
        return json.loads(payload.decode("utf-8"))

    def _cache_path(self, rel_path: str) -> Path | None:
        if self.cache_dir is None:
            return None
        return self.cache_dir / Path(rel_path)

    @staticmethod
    def _sha_matches(payload: bytes, obj: LibraryRemoteObject) -> bool:
        import hashlib

        return hashlib.sha256(payload).hexdigest() == str(obj.sha256).lower()


__all__ = ["LibraryStore"]
