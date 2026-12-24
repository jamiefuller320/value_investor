"""Build, verify, and diff library cold-store manifests (L760 PR4)."""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from value_investor.data_backup import sha256_file
from value_investor.library_active_cohort import (
    compute_residency_rows,
    object_allowed_in_manifest,
    resolve_active_cohort,
)
from value_investor.library_cold_store import library_cold_uri
from value_investor.library_remote_manifest import (
    DEFAULT_MANIFEST_PATH,
    LibraryRemoteManifest,
    LibraryRemoteObject,
    LibraryRemotePrefix,
    compute_stats,
    content_addressed_s3_key,
    load_manifest,
    new_generation_id,
    normalize_library_rel_path,
    parse_manifest,
    validate_manifest_dict,
)

DEFAULT_MANIFEST_PREFIXES: tuple[LibraryRemotePrefix, ...] = (
    LibraryRemotePrefix(
        rel_prefix="catalogue_explorer/history/",
        manifest_type="rolling",
        latest_only_in_git=False,
    ),
)

MANIFEST_ARTIFACT_BASENAMES = frozenset(
    {
        "remote_manifest.json",
        "remote_manifest.staging.json",
        "remote_manifest.lock.json",
    }
)


def is_library_cold_rel_path(rel: str) -> bool:
    """True when ``rel`` (under ``docs/data/library/``) is a cold-store candidate."""
    path = normalize_library_rel_path(rel)
    name = Path(path).name
    if name in MANIFEST_ARTIFACT_BASENAMES:
        return False
    if path.startswith("catalogue_explorer/research/"):
        return True
    if path.startswith("catalogue_explorer/history/"):
        return True
    if path.startswith("catalogue_explorer/names/"):
        return True
    if not path.startswith("markets/"):
        return False
    if "/sources/filings/bodies/" in path:
        return True
    if "/sources/news/" in path:
        return True
    if "/screen/history/" in path:
        return True
    if "/sources/filings/raw/" in path:
        return True
    return False


def default_bucket_prefix() -> str:
    uri = library_cold_uri()
    if uri:
        return uri if uri.endswith("/") else f"{uri}/"
    return "s3://REPLACE_BUCKET/REPLACE_PREFIX/ftse-library-cold/"


def git_ref_hint(repo_root: Path | None = None) -> str | None:
    root = repo_root or Path.cwd()
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=root,
            stderr=subprocess.DEVNULL,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    hint = str(out or "").strip()
    return hint or None


def iter_cold_library_files(library_root: Path) -> list[Path]:
    """Cold-store candidate paths in stable sorted order (POSIX rel paths)."""
    root = library_root.resolve()
    if not root.is_dir():
        return []
    found: list[Path] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        if is_library_cold_rel_path(rel):
            found.append(path)
    found.sort(key=lambda p: p.relative_to(root).as_posix())
    return found


def build_manifest_from_disk(
    library_root: Path,
    *,
    bucket_prefix: str | None = None,
    parent_manifest: LibraryRemoteManifest | None = None,
    git_ref_hint: str | None = None,
    generation_suffix: str | None = None,
    repo_root: Path | None = None,
    now: datetime | None = None,
) -> LibraryRemoteManifest:
    """Hash cold candidates on disk into a manifest (no S3 I/O)."""
    moment = now or datetime.now(UTC)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    stamp = moment.isoformat().replace("+00:00", "Z")
    parent_objects = (
        {obj.rel_path: obj for obj in parent_manifest.objects} if parent_manifest else {}
    )
    root = Path(repo_root) if repo_root is not None else Path.cwd()
    snapshot = resolve_active_cohort(
        strategy_book_path=root / "docs/data/strategy_book_observe.json",
        decision_input_path=root / "docs/data/decision_input_inventory.json",
        library_inventory_path=root / "docs/data/library_decision_input_inventory.json",
        market_status_path=root / "docs/data/market_status.json",
        memo_job_summary_path=root / "docs/data/strategy_book_memo_job.json",
        as_of=moment.date(),
    )

    built_objects: list[LibraryRemoteObject] = []
    object_rels: list[str] = []
    for path in iter_cold_library_files(library_root):
        rel = normalize_library_rel_path(path.relative_to(library_root.resolve()).as_posix())
        digest = sha256_file(path)
        size = path.stat().st_size
        first_seen = stamp
        parent_obj = parent_objects.get(rel)
        if parent_obj is not None and parent_obj.sha256 == digest:
            first_seen = parent_obj.first_seen_at or stamp
        built_objects.append(
            LibraryRemoteObject(
                rel_path=rel,
                sha256=digest,
                bytes=size,
                s3_key=content_addressed_s3_key(digest),
                content_addressed=True,
                first_seen_at=first_seen,
            )
        )
        object_rels.append(rel)

    residency = compute_residency_rows(
        snapshot,
        parent_rows=(parent_manifest.residency if parent_manifest else None),
        object_rel_paths=object_rels,
        now=moment,
    )
    objects = [obj for obj in built_objects if object_allowed_in_manifest(obj.rel_path, residency)]
    objects.sort(key=lambda row: row.rel_path)
    prefix = str(bucket_prefix or default_bucket_prefix()).strip()
    if not prefix.endswith("/"):
        prefix = f"{prefix}/"
    suffix = generation_suffix or "00000000"
    parent_id = parent_manifest.generation_id if parent_manifest else None
    prefixes = []
    if parent_manifest is not None:
        prefixes = list(parent_manifest.prefixes)
    else:
        prefixes = list(DEFAULT_MANIFEST_PREFIXES)
    return LibraryRemoteManifest(
        bucket_prefix=prefix,
        generation_id=new_generation_id(suffix=suffix),
        created_at=stamp,
        parent_generation_id=parent_id,
        git_ref_hint=git_ref_hint,
        objects=objects,
        prefixes=prefixes,
        residency=residency,
        stats=compute_stats(objects),
    )


@dataclass(frozen=True)
class ManifestVerifyResult:
    ok: bool
    schema_errors: list[str]
    object_errors: list[str]
    checked_objects: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "schema_errors": self.schema_errors,
            "object_errors": self.object_errors,
            "checked_objects": self.checked_objects,
        }


def verify_manifest(
    manifest_path: Path,
    *,
    library_root: Path | None = None,
    schema_only: bool = False,
    spot_check: int | None = None,
    check_all: bool = False,
) -> ManifestVerifyResult:
    """Validate manifest JSON and optionally spot-check on-disk hashes."""
    payload = manifest_path.read_text(encoding="utf-8")
    data = json.loads(payload)
    if not isinstance(data, dict):
        return ManifestVerifyResult(
            ok=False,
            schema_errors=[f"{manifest_path}: root must be an object"],
            object_errors=[],
            checked_objects=0,
        )
    schema_errors = validate_manifest_dict(data)
    if schema_errors or schema_only:
        return ManifestVerifyResult(
            ok=not schema_errors,
            schema_errors=schema_errors,
            object_errors=[],
            checked_objects=0,
        )
    manifest = parse_manifest(data)
    root = (library_root or Path("docs/data/library")).resolve()
    to_check = list(manifest.objects)
    if not check_all and spot_check is not None:
        to_check = to_check[: max(0, int(spot_check))]
    elif not check_all and spot_check is None:
        to_check = []
    object_errors: list[str] = []
    for obj in to_check:
        disk = root / Path(obj.rel_path)
        if not disk.is_file():
            object_errors.append(f"missing on disk: {obj.rel_path}")
            continue
        actual = sha256_file(disk)
        if actual != obj.sha256:
            object_errors.append(
                f"sha256 mismatch {obj.rel_path}: expected {obj.sha256}, got {actual}"
            )
        if disk.stat().st_size != obj.bytes:
            object_errors.append(
                f"bytes mismatch {obj.rel_path}: expected {obj.bytes}, got {disk.stat().st_size}"
            )
    return ManifestVerifyResult(
        ok=not schema_errors and not object_errors,
        schema_errors=schema_errors,
        object_errors=object_errors,
        checked_objects=len(to_check),
    )


@dataclass(frozen=True)
class ManifestDiffResult:
    added: list[str]
    removed: list[str]
    changed: list[str]
    left_generation_id: str
    right_generation_id: str
    left_object_count: int
    right_object_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "added": self.added,
            "removed": self.removed,
            "changed": self.changed,
            "left_generation_id": self.left_generation_id,
            "right_generation_id": self.right_generation_id,
            "left_object_count": self.left_object_count,
            "right_object_count": self.right_object_count,
        }


def diff_manifest_files(left_path: Path, right_path: Path) -> ManifestDiffResult:
    left = load_manifest(left_path)
    right = load_manifest(right_path)
    return diff_manifests(left, right)


def diff_manifests(left: LibraryRemoteManifest, right: LibraryRemoteManifest) -> ManifestDiffResult:
    left_map = {obj.rel_path: obj for obj in left.objects}
    right_map = {obj.rel_path: obj for obj in right.objects}
    left_keys = set(left_map)
    right_keys = set(right_map)
    added = sorted(right_keys - left_keys)
    removed = sorted(left_keys - right_keys)
    changed = sorted(
        key
        for key in left_keys & right_keys
        if left_map[key].sha256 != right_map[key].sha256
        or left_map[key].bytes != right_map[key].bytes
    )
    return ManifestDiffResult(
        added=added,
        removed=removed,
        changed=changed,
        left_generation_id=left.generation_id,
        right_generation_id=right.generation_id,
        left_object_count=len(left.objects),
        right_object_count=len(right.objects),
    )


def check_committed_manifest_schema(path: Path = DEFAULT_MANIFEST_PATH) -> list[str]:
    """CI helper: skip when absent; validate schema when present."""
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [f"{path}: cannot read manifest ({exc})"]
    if not isinstance(data, dict):
        return [f"{path}: root must be an object"]
    return validate_manifest_dict(data)
