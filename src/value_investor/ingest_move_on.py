"""Move-on reasons and the ``improved`` count, without the scheduler's imports.

``scripts/ingest_hunt_commit.sh`` imports this from a bare interpreter in CI,
where pandas (pulled in by ``library_ingest_scheduler``) is not installed.
"""

from __future__ import annotations

from typing import Any

MOVE_ON_LIST_DONE = "list_done"
MOVE_ON_NOTHING_IMPROVES = "nothing_improves"


def improved_count(value: Any) -> int | None:
    """Normalize a loop ``improved`` field. Missing stays unknown."""
    if value is None:
        return None
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, list):
        return len(value)
    return None
