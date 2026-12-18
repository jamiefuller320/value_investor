"""Wall-clock and HTTP timeouts for the universe filing archive pack lane."""

from __future__ import annotations

import os
import time
from typing import TypeAlias

from value_investor.library_ingest_budget import deadline_reached

HttpTimeout: TypeAlias = float | tuple[float, float]

# Env read by nightly workflow — a few minutes under the pack step timeout-minutes.
ENV_ARCHIVE_PACK_WALL_CLOCK_SECONDS = "ARCHIVE_PACK_WALL_CLOCK_SECONDS"
ENV_ARCHIVE_HTTP_CONNECT_TIMEOUT_SECONDS = "ARCHIVE_HTTP_CONNECT_TIMEOUT_SECONDS"
ENV_ARCHIVE_HTTP_READ_TIMEOUT_SECONDS = "ARCHIVE_HTTP_READ_TIMEOUT_SECONDS"

# 21 minutes — default when workflow sets step timeout 24 and job timeout 30.
DEFAULT_ARCHIVE_PACK_WALL_CLOCK_SECONDS = 21 * 60
DEFAULT_ARCHIVE_HTTP_CONNECT_SECONDS = 15.0
DEFAULT_ARCHIVE_HTTP_READ_SECONDS = 45.0

BUDGET_REACHED_OUTCOME = "budget_reached"
BUDGET_REACHED_LOG_LINE = (
    "Archive pack wall-clock budget reached; saved progress and exiting successfully."
)


def _positive_float(raw: str | None) -> float | None:
    if raw is None or not str(raw).strip():
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def resolve_archive_pack_wall_clock_seconds() -> float | None:
    """Wall-clock budget for one apply pass. ``None`` disables the deadline."""
    return _positive_float(os.environ.get(ENV_ARCHIVE_PACK_WALL_CLOCK_SECONDS))


def archive_http_connect_read_timeout() -> tuple[float, float]:
    """Connect + read caps for archive-lane filing HTTP (including SSL handshake)."""
    connect = (
        _positive_float(os.environ.get(ENV_ARCHIVE_HTTP_CONNECT_TIMEOUT_SECONDS))
        or DEFAULT_ARCHIVE_HTTP_CONNECT_SECONDS
    )
    read = (
        _positive_float(os.environ.get(ENV_ARCHIVE_HTTP_READ_TIMEOUT_SECONDS))
        or DEFAULT_ARCHIVE_HTTP_READ_SECONDS
    )
    return (connect, read)


def wall_clock_deadline(
    budget_seconds: float | None,
    *,
    now: float | None = None,
) -> float | None:
    """Monotonic deadline for ``budget_seconds`` of wall clock, or ``None`` if unset."""
    budget = float(budget_seconds or 0.0)
    if budget <= 0:
        return None
    start = time.monotonic() if now is None else float(now)
    return start + budget


def wall_clock_budget_exhausted(
    deadline_monotonic: float | None, *, now: float | None = None
) -> bool:
    return deadline_reached(deadline_monotonic, now=now)


def coerce_http_timeout(
    explicit: HttpTimeout | None,
    *,
    default: HttpTimeout,
) -> HttpTimeout:
    return explicit if explicit is not None else default


__all__ = [
    "BUDGET_REACHED_LOG_LINE",
    "BUDGET_REACHED_OUTCOME",
    "DEFAULT_ARCHIVE_HTTP_CONNECT_SECONDS",
    "DEFAULT_ARCHIVE_HTTP_READ_SECONDS",
    "DEFAULT_ARCHIVE_PACK_WALL_CLOCK_SECONDS",
    "ENV_ARCHIVE_HTTP_CONNECT_TIMEOUT_SECONDS",
    "ENV_ARCHIVE_HTTP_READ_TIMEOUT_SECONDS",
    "ENV_ARCHIVE_PACK_WALL_CLOCK_SECONDS",
    "HttpTimeout",
    "archive_http_connect_read_timeout",
    "coerce_http_timeout",
    "resolve_archive_pack_wall_clock_seconds",
    "wall_clock_budget_exhausted",
    "wall_clock_deadline",
]
