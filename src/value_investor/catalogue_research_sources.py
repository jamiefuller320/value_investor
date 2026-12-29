"""Catalogue research folders that reuse library filings (pointer + relative links)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from value_investor.storage import read_json, resolve_json_path, write_json

POINTER_NAME = "library_filings_pointer.json"
PATH_BASIS_LIBRARY_ROOT = "library_root"


def _relative_symlink(link: Path, target: Path) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    if link.exists() or link.is_symlink():
        return
    rel = os.path.relpath(target.resolve(), start=link.parent.resolve())
    link.symlink_to(rel, target_is_directory=target.is_dir())


def path_relative_to_library(path: Path, library_root: Path) -> str:
    """POSIX path under ``library_root`` for committed pointers."""
    return path.resolve().relative_to(Path(library_root).resolve()).as_posix()


def read_library_filings_pointer(
    sources_dir: Path,
    *,
    library_root: Path,
) -> dict[str, Any] | None:
    pointer = Path(sources_dir) / POINTER_NAME
    if not pointer.is_file():
        return None
    try:
        payload = read_json(pointer)
    except (OSError, ValueError, TypeError):
        return None
    return payload if isinstance(payload, dict) else None


def filings_index_from_pointer(
    sources_dir: Path,
    *,
    library_root: Path,
) -> Path | None:
    """Resolve a library filings index from a catalogue ``sources`` pointer."""
    payload = read_library_filings_pointer(sources_dir, library_root=library_root)
    if not payload:
        return None
    rel = str(payload.get("library_filings_index") or "").strip()
    if (
        not rel
        or str(payload.get("path_basis") or PATH_BASIS_LIBRARY_ROOT) != PATH_BASIS_LIBRARY_ROOT
    ):
        return None
    candidate = (Path(library_root) / rel).resolve()
    return resolve_json_path(candidate)


def filings_index_in_sources(
    sources_dir: Path,
    *,
    library_root: Path | None = None,
) -> Path | None:
    """Filings index under catalogue ``sources``: symlink first, then pointer."""
    direct = resolve_json_path(Path(sources_dir) / "filings" / "filings_index.json")
    if direct is not None:
        return direct
    if library_root is not None:
        return filings_index_from_pointer(sources_dir, library_root=Path(library_root))
    return None


def library_sources_from_catalogue_pointer(
    sources_dir: Path,
    *,
    library_root: Path,
) -> Path | None:
    """Library ``sources`` dir for FCF helpers when catalogue reuses library filings."""
    index = filings_index_from_pointer(sources_dir, library_root=library_root)
    if index is None:
        return None
    return index.parent.parent


def link_catalogue_sources_to_library(
    library_root: Path,
    sources_dir: Path,
    *,
    library_index: Path,
    screening_snapshot: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Relative symlinks plus a library-root-relative pointer (bind readers use both)."""
    root = Path(library_root)
    sources = Path(sources_dir)
    sources.mkdir(parents=True, exist_ok=True)
    linked: list[str] = []
    snapshot = dict(screening_snapshot or {})
    snap_path = sources / "screening_snapshot.json"
    if not snap_path.is_file():
        write_json(snap_path, snapshot, compact=False)
        linked.append("screening_snapshot.json")
    lib_sources = Path(library_index).parent.parent
    lib_filings = Path(library_index).parent
    cat_filings = sources / "filings"
    if not cat_filings.exists():
        _relative_symlink(cat_filings, lib_filings)
        linked.append("filings")
    for name in ("financials_annual.json", "fcf_bridge.json", "sec_companyfacts.json"):
        src = lib_sources / name
        dst = sources / name
        if src.is_file() and not dst.exists():
            _relative_symlink(dst, src)
            linked.append(name)
    pointer = sources / POINTER_NAME
    rel_index = path_relative_to_library(Path(library_index), root)
    if not pointer.is_file():
        write_json(
            pointer,
            {
                "library_filings_index": rel_index,
                "path_basis": PATH_BASIS_LIBRARY_ROOT,
                "read_only": True,
            },
            compact=False,
        )
        linked.append(POINTER_NAME)
    return {
        "catalogue_sources": str(sources),
        "linked": linked,
        "library_filings_index": rel_index,
        "library_filings_pointer": str(pointer),
    }


__all__ = [
    "POINTER_NAME",
    "filings_index_from_pointer",
    "filings_index_in_sources",
    "library_sources_from_catalogue_pointer",
    "link_catalogue_sources_to_library",
    "path_relative_to_library",
    "read_library_filings_pointer",
]
