"""Schema and validation for library cold-store manifests (L760).

Committed manifest: ``docs/data/library/remote_manifest.json``. Bulk library bytes
live under an S3 prefix (sibling to tier-1 backups); git holds generation metadata
and per-object hashes. Runtime fetch/sync is implemented in later PRs — this module
is parse/validate/serialize only.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlparse

SCHEMA_VERSION = 1
STORE_KIND_S3 = "s3"
DEFAULT_MANIFEST_PATH = Path("docs/data/library/remote_manifest.json")
DEFAULT_COLD_PREFIX_SUFFIX = "ftse-library-cold/"

RESIDENCY_GIT = "git"
RESIDENCY_S3 = "s3"
RESIDENCIES: frozenset[str] = frozenset({RESIDENCY_GIT, RESIDENCY_S3})
"""Where bulk bytes for a name live: ``git`` (hot cohort) or ``s3`` (cold)."""

DEMOTION_HYSTERESIS_DAYS = 30
"""Days out of the active cohort before a name may move to ``s3`` (enforced by promote/demote job)."""

# Documented ``reason`` values for residency rows (free-form string; job emits these).
REASON_STRATEGY_BOOK_OPEN = "strategy_book_open_position"
REASON_STRATEGY_BOOK_SIGNAL_DAY = "strategy_book_signal_day"
REASON_FEEDER_CONTROL_BUY_TIER = "feeder_control_buy_tier"
REASON_LAUNCH_QUEUE_HEAD = "launch_queue_head"
REASON_PROMOTED_ACTIVE_COHORT = "promoted_active_cohort"
REASON_DEMOTED_INACTIVE_30D = "demoted_inactive_cohort_30d"

_SHA256_RE = re.compile(r"^[a-f0-9]{64}$")
_GENERATION_ID_RE = re.compile(
    r"^\d{8}T\d{6}Z-[0-9a-f]{8}$",
)
_TICKER_RESEARCH_PATH_RE = re.compile(
    r"^markets/(?P<market>[^/]+)/screen/research/(?P<ticker>[^/]+)/"
)
_CATALOGUE_RESEARCH_PATH_RE = re.compile(
    r"^catalogue_explorer/research/(?P<ticker>[^/]+)/"
)


@dataclass(frozen=True)
class LibraryTickerResidency:
    """Per-ticker hot/cold placement (bulk bytes in git vs S3 only)."""

    market_id: str
    ticker: str
    residency: str
    residency_since: str
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "market_id": self.market_id,
            "ticker": self.ticker,
            "residency": self.residency,
            "residency_since": self.residency_since,
            "reason": self.reason,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> LibraryTickerResidency:
        return cls(
            market_id=str(data["market_id"]).strip(),
            ticker=str(data["ticker"]).strip(),
            residency=str(data["residency"]).strip().lower(),
            residency_since=str(data["residency_since"]),
            reason=str(data["reason"]).strip(),
        )


@dataclass(frozen=True)
class LibraryRemoteObject:
    rel_path: str
    sha256: str
    bytes: int
    s3_key: str
    content_addressed: bool = True
    first_seen_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "rel_path": self.rel_path,
            "sha256": self.sha256,
            "bytes": self.bytes,
            "s3_key": self.s3_key,
            "content_addressed": self.content_addressed,
        }
        if self.first_seen_at is not None:
            out["first_seen_at"] = self.first_seen_at
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> LibraryRemoteObject:
        return cls(
            rel_path=normalize_library_rel_path(str(data["rel_path"])),
            sha256=str(data["sha256"]).lower(),
            bytes=int(data["bytes"]),
            s3_key=str(data["s3_key"]),
            content_addressed=bool(data.get("content_addressed", True)),
            first_seen_at=(
                str(data["first_seen_at"]) if data.get("first_seen_at") else None
            ),
        )


@dataclass(frozen=True)
class LibraryRemotePrefix:
    rel_prefix: str
    manifest_type: str = "rolling"
    latest_only_in_git: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "rel_prefix": self.rel_prefix,
            "manifest_type": self.manifest_type,
            "latest_only_in_git": self.latest_only_in_git,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> LibraryRemotePrefix:
        return cls(
            rel_prefix=str(data["rel_prefix"]),
            manifest_type=str(data.get("manifest_type") or "rolling"),
            latest_only_in_git=bool(data.get("latest_only_in_git", False)),
        )


@dataclass
class LibraryRemoteManifestStats:
    object_count: int = 0
    total_bytes: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "object_count": self.object_count,
            "total_bytes": self.total_bytes,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> LibraryRemoteManifestStats:
        if not data:
            return cls()
        return cls(
            object_count=int(data.get("object_count") or 0),
            total_bytes=int(data.get("total_bytes") or 0),
        )


@dataclass
class LibraryRemoteManifest:
    bucket_prefix: str
    generation_id: str
    created_at: str
    objects: list[LibraryRemoteObject] = field(default_factory=list)
    prefixes: list[LibraryRemotePrefix] = field(default_factory=list)
    schema_version: int = SCHEMA_VERSION
    store_kind: str = STORE_KIND_S3
    parent_generation_id: str | None = None
    git_ref_hint: str | None = None
    stats: LibraryRemoteManifestStats | None = None
    residency: list[LibraryTickerResidency] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "schema_version": self.schema_version,
            "store_kind": self.store_kind,
            "bucket_prefix": self.bucket_prefix,
            "generation_id": self.generation_id,
            "created_at": self.created_at,
            "objects": [obj.to_dict() for obj in self.objects],
            "prefixes": [pfx.to_dict() for pfx in self.prefixes],
            "residency": [row.to_dict() for row in self.residency],
        }
        if self.parent_generation_id:
            payload["parent_generation_id"] = self.parent_generation_id
        if self.git_ref_hint:
            payload["git_ref_hint"] = self.git_ref_hint
        stats = self.stats or compute_stats(self.objects)
        payload["stats"] = stats.to_dict()
        return payload

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> LibraryRemoteManifest:
        raw_objects = data.get("objects") or []
        objects = [
            LibraryRemoteObject.from_dict(row)
            for row in raw_objects
            if isinstance(row, dict)
        ]
        raw_prefixes = data.get("prefixes") or []
        prefixes = [
            LibraryRemotePrefix.from_dict(row)
            for row in raw_prefixes
            if isinstance(row, dict)
        ]
        return cls(
            schema_version=int(data.get("schema_version") or SCHEMA_VERSION),
            store_kind=str(data.get("store_kind") or STORE_KIND_S3),
            bucket_prefix=str(data["bucket_prefix"]),
            generation_id=str(data["generation_id"]),
            created_at=str(data["created_at"]),
            parent_generation_id=(
                str(data["parent_generation_id"])
                if data.get("parent_generation_id")
                else None
            ),
            git_ref_hint=str(data["git_ref_hint"]) if data.get("git_ref_hint") else None,
            objects=objects,
            prefixes=prefixes,
            residency=[
                LibraryTickerResidency.from_dict(row)
                for row in (data.get("residency") or [])
                if isinstance(row, dict)
            ],
            stats=LibraryRemoteManifestStats.from_dict(data.get("stats")),
        )


def normalize_library_rel_path(raw: str) -> str:
    """Normalize a library-relative path (POSIX, no leading slash, no ``..``)."""
    text = str(raw or "").replace("\\", "/").strip()
    while text.startswith("./"):
        text = text[2:]
    text = text.lstrip("/")
    if text.startswith("docs/data/library/"):
        text = text[len("docs/data/library/") :]
    parts = [part for part in PurePosixPath(text).parts if part and part != "."]
    if any(part == ".." for part in parts):
        raise ValueError(f"invalid library rel_path: {raw!r}")
    return "/".join(parts)


def content_addressed_s3_key(sha256: str) -> str:
    """S3 key for a content-addressed blob under ``objects/sha256/``."""
    digest = str(sha256).lower()
    if not _SHA256_RE.match(digest):
        raise ValueError("sha256 must be 64 lowercase hex digits")
    return f"objects/sha256/{digest[:2]}/{digest}"


def new_generation_id(
    *,
    now: datetime | None = None,
    suffix: str = "00000000",
) -> str:
    """Build a generation id ``YYYYMMDDTHHMMSSZ-xxxxxxxx`` (suffix is 8 hex chars)."""
    current = now or datetime.now(UTC)
    stamp = current.strftime("%Y%m%dT%H%M%SZ")
    suffix = str(suffix).lower().replace("-", "")[:8].ljust(8, "0")
    return f"{stamp}-{suffix}"


def residency_row_key(market_id: str, ticker: str) -> tuple[str, str]:
    return (str(market_id).strip().lower(), str(ticker).strip())


def parse_ticker_from_library_rel(rel_path: str) -> tuple[str, str] | None:
    """Return ``(market_id, ticker)`` when ``rel_path`` is under a known research tree."""
    rel = normalize_library_rel_path(rel_path)
    market_match = _TICKER_RESEARCH_PATH_RE.match(rel)
    if market_match:
        return market_match.group("market"), market_match.group("ticker")
    cat_match = _CATALOGUE_RESEARCH_PATH_RE.match(rel)
    if cat_match:
        return "catalogue_explorer", cat_match.group("ticker")
    return None


def residency_by_ticker(
    rows: list[LibraryTickerResidency],
) -> dict[tuple[str, str], LibraryTickerResidency]:
    return {residency_row_key(row.market_id, row.ticker): row for row in rows}


def compute_stats(objects: list[LibraryRemoteObject]) -> LibraryRemoteManifestStats:
    total_bytes = sum(max(0, int(obj.bytes)) for obj in objects)
    return LibraryRemoteManifestStats(
        object_count=len(objects),
        total_bytes=total_bytes,
    )


def cold_prefix_from_backup_uri(backup_s3_uri: str) -> str:
    """Derive library cold prefix as sibling under the backup bucket (owner default)."""
    text = str(backup_s3_uri or "").strip()
    if not text.endswith("/"):
        text = f"{text}/"
    parsed = urlparse(text)
    if parsed.scheme != "s3" or not parsed.netloc:
        raise ValueError("backup_s3_uri must be an s3://bucket/prefix/ URI")
    path = parsed.path or "/"
    if not path.endswith("/"):
        path = f"{path}/"
    return f"s3://{parsed.netloc}{path}{DEFAULT_COLD_PREFIX_SUFFIX}"


def validate_manifest_dict(data: dict[str, Any]) -> list[str]:
    """Return human-readable validation errors (empty if OK)."""
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["manifest must be a JSON object"]

    version = data.get("schema_version")
    if version != SCHEMA_VERSION:
        errors.append(f"schema_version must be {SCHEMA_VERSION}, got {version!r}")

    store_kind = data.get("store_kind")
    if store_kind != STORE_KIND_S3:
        errors.append(f"store_kind must be {STORE_KIND_S3!r}, got {store_kind!r}")

    prefix = data.get("bucket_prefix")
    if not isinstance(prefix, str) or not prefix.startswith("s3://"):
        errors.append("bucket_prefix must be an s3:// URI")
    elif prefix and not prefix.endswith("/"):
        errors.append("bucket_prefix must end with /")

    generation_id = data.get("generation_id")
    if not isinstance(generation_id, str) or not _GENERATION_ID_RE.match(generation_id):
        errors.append("generation_id must match YYYYMMDDTHHMMSSZ-xxxxxxxx")

    created_at = data.get("created_at")
    if not isinstance(created_at, str) or not created_at.strip():
        errors.append("created_at must be a non-empty ISO-8601 timestamp")

    objects = data.get("objects")
    if objects is None:
        errors.append("objects is required")
    elif not isinstance(objects, list):
        errors.append("objects must be a list")
    else:
        seen_paths: set[str] = set()
        for index, row in enumerate(objects):
            if not isinstance(row, dict):
                errors.append(f"objects[{index}] must be an object")
                continue
            prefix_err = f"objects[{index}]"
            rel_raw = row.get("rel_path")
            try:
                rel = normalize_library_rel_path(str(rel_raw))
            except ValueError:
                errors.append(f"{prefix_err}.rel_path invalid: {rel_raw!r}")
                continue
            if rel in seen_paths:
                errors.append(f"duplicate rel_path: {rel!r}")
            seen_paths.add(rel)

            digest = str(row.get("sha256") or "").lower()
            if not _SHA256_RE.match(digest):
                errors.append(f"{prefix_err}.sha256 must be 64 hex chars")

            try:
                size = int(row.get("bytes"))
            except (TypeError, ValueError):
                errors.append(f"{prefix_err}.bytes must be an integer")
                size = -1
            if size < 0:
                errors.append(f"{prefix_err}.bytes must be >= 0")

            s3_key = row.get("s3_key")
            if not isinstance(s3_key, str) or not s3_key.strip():
                errors.append(f"{prefix_err}.s3_key required")
            elif row.get("content_addressed", True):
                expected = content_addressed_s3_key(digest) if digest else ""
                if s3_key != expected:
                    errors.append(
                        f"{prefix_err}.s3_key must be {expected!r} for content_addressed blob"
                    )

    prefixes = data.get("prefixes")
    if prefixes is not None and not isinstance(prefixes, list):
        errors.append("prefixes must be a list or omitted")

    residency_rows = data.get("residency")
    residency_index: dict[tuple[str, str], str] = {}
    if residency_rows is None:
        errors.append("residency is required (use [] before first promote/demote run)")
    elif not isinstance(residency_rows, list):
        errors.append("residency must be a list")
    else:
        for index, row in enumerate(residency_rows):
            if not isinstance(row, dict):
                errors.append(f"residency[{index}] must be an object")
                continue
            prefix_err = f"residency[{index}]"
            market_id = str(row.get("market_id") or "").strip()
            ticker = str(row.get("ticker") or "").strip()
            if not market_id or not ticker:
                errors.append(f"{prefix_err} requires market_id and ticker")
                continue
            key = residency_row_key(market_id, ticker)
            if key in residency_index:
                errors.append(f"duplicate residency row: {market_id}/{ticker}")
            residency_val = str(row.get("residency") or "").strip().lower()
            if residency_val not in RESIDENCIES:
                errors.append(f"{prefix_err}.residency must be git or s3")
            since = row.get("residency_since")
            if not isinstance(since, str) or not since.strip():
                errors.append(f"{prefix_err}.residency_since required")
            reason = row.get("reason")
            if not isinstance(reason, str) or not reason.strip():
                errors.append(f"{prefix_err}.reason required")
            residency_index[key] = residency_val

    if (
        isinstance(objects, list)
        and isinstance(residency_rows, list)
        and not errors
    ):
        for index, row in enumerate(objects):
            if not isinstance(row, dict):
                continue
            try:
                rel = normalize_library_rel_path(str(row.get("rel_path")))
            except ValueError:
                continue
            parsed = parse_ticker_from_library_rel(rel)
            if parsed is None:
                continue
            key = residency_row_key(parsed[0], parsed[1])
            placement = residency_index.get(key)
            if placement == RESIDENCY_GIT:
                errors.append(
                    f"objects[{index}] is under hot ticker {parsed[0]}/{parsed[1]} "
                    f"and must not be listed (bulk lives in git)"
                )

    stats = data.get("stats")
    if stats is not None:
        if not isinstance(stats, dict):
            errors.append("stats must be an object")
        elif isinstance(objects, list) and all(isinstance(r, dict) for r in objects):
            expected = compute_stats(
                [LibraryRemoteObject.from_dict(r) for r in objects]
            )
            for key, expected_val in expected.to_dict().items():
                if stats.get(key) != expected_val:
                    errors.append(
                        f"stats.{key} is {stats.get(key)!r}, expected {expected_val!r}"
                    )

    return errors


def parse_manifest(data: dict[str, Any]) -> LibraryRemoteManifest:
    """Parse and validate; raise ValueError on schema errors."""
    errors = validate_manifest_dict(data)
    if errors:
        raise ValueError("; ".join(errors))
    return LibraryRemoteManifest.from_dict(data)


def load_manifest(path: Path = DEFAULT_MANIFEST_PATH) -> LibraryRemoteManifest:
    from value_investor.storage import read_json

    payload = read_json(path)
    if not isinstance(payload, dict):
        raise ValueError(f"{path}: manifest root must be an object")
    return parse_manifest(payload)