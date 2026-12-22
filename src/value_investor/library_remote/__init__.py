"""Library cold-store read resolution (L760 PR3).

``LIBRARY_DATA_MODE`` (default ``git``) controls whether reads use only the
working tree or can fill misses from the committed manifest + S3.
"""

from __future__ import annotations

from pathlib import Path

from value_investor.library_remote.errors import LibraryDataMissError
from value_investor.library_remote.fetcher import InMemoryColdFetcher, LibraryColdFetcher
from value_investor.library_remote.miss_log import (
    note_library_data_miss,
    reset_library_miss_log_for_tests,
)
from value_investor.library_remote.store import (
    LIBRARY_DATA_MODE_GIT,
    LIBRARY_DATA_MODE_HYBRID,
    LIBRARY_DATA_MODE_REMOTE,
    LibraryStore,
    get_library_store,
    library_data_mode,
    library_path_available,
    path_is_library_data,
    read_library_json,
    read_library_text,
    reset_library_store_for_tests,
)


def filing_body_path_exists(path: Path) -> bool:
    """True when a filing body exists locally or in the cold manifest."""
    candidate = Path(path)
    if path_is_library_data(candidate):
        return library_path_available(candidate)
    try:
        return candidate.is_file()
    except OSError:
        return False


def read_filing_body_text(path: Path) -> str:
    """Read filing body text (library-aware; raises ``LibraryDataMissError`` on cold miss)."""
    candidate = Path(path)
    if path_is_library_data(candidate):
        return read_library_text(candidate, errors="replace")
    return candidate.read_text(encoding="utf-8", errors="replace")


__all__ = [
    "LIBRARY_DATA_MODE_GIT",
    "LIBRARY_DATA_MODE_HYBRID",
    "LIBRARY_DATA_MODE_REMOTE",
    "InMemoryColdFetcher",
    "LibraryColdFetcher",
    "LibraryDataMissError",
    "note_library_data_miss",
    "reset_library_miss_log_for_tests",
    "LibraryStore",
    "get_library_store",
    "library_data_mode",
    "library_path_available",
    "path_is_library_data",
    "read_library_json",
    "read_library_text",
    "read_filing_body_text",
    "filing_body_path_exists",
    "reset_library_store_for_tests",
]
