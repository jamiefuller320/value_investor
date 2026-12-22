"""Errors for library remote resolution (fail-closed binds)."""

from __future__ import annotations


class LibraryDataMissError(Exception):
    """Library object absent on disk and not retrievable from cold store."""

    def __init__(self, rel_path: str, reason: str) -> None:
        self.rel_path = str(rel_path)
        self.reason = str(reason)
        super().__init__(f"library data miss: {self.rel_path} ({self.reason})")
