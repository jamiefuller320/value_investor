"""Warning log for swallowed library cold read misses (fail-closed visibility)."""

from __future__ import annotations

import logging

from value_investor.library_remote.errors import LibraryDataMissError

_LOGGER = logging.getLogger(__name__)
_logged_miss_rel_paths: set[str] = set()


def note_library_data_miss(exc: LibraryDataMissError) -> None:
    """Log each ``rel_path`` at most once per process (swallowed miss)."""
    if exc.rel_path in _logged_miss_rel_paths:
        return
    _logged_miss_rel_paths.add(exc.rel_path)
    _LOGGER.warning(
        "library cold read miss (fail-closed): rel_path=%s reason=%s",
        exc.rel_path,
        exc.reason,
    )


def reset_library_miss_log_for_tests() -> None:
    _logged_miss_rel_paths.clear()
