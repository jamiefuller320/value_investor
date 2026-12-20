"""Time/size batching for library ingest artifact commits."""

from __future__ import annotations

import re

_SKIP_CI_SUFFIX = " [skip ci]"


def should_flush_batch(
    *,
    pending: int,
    last_push_epoch: int | None,
    now_epoch: int,
    batch_names: int = 10,
    batch_seconds: int = 600,
) -> bool:
    """True when a finished-name batch should commit now (N names or T seconds)."""
    if pending <= 0:
        return False
    if pending >= max(1, int(batch_names)):
        return True
    if last_push_epoch is None:
        return False
    return int(now_epoch) - int(last_push_epoch) >= max(1, int(batch_seconds))


def format_batch_commit_message(base_message: str, finished_names: int) -> str:
    """Keep the lane prefix; add a batch count when more than one name landed."""
    count = max(0, int(finished_names))
    base = str(base_message or "").strip()
    if count <= 1 or not base:
        return base
    if base.endswith(_SKIP_CI_SUFFIX):
        stem = base[: -len(_SKIP_CI_SUFFIX)].rstrip()
        return f"{stem} ({count} names){_SKIP_CI_SUFFIX}"
    return f"{base} ({count} names)"


def parse_batch_env(
    *,
    batch_names: str | None = None,
    batch_seconds: str | None = None,
    deadline_margin: str | None = None,
) -> tuple[int, int, int]:
    """Parse ARTIFACT_COMMIT_* env strings; caller validates digits."""
    names = int(batch_names) if batch_names else 10
    seconds = int(batch_seconds) if batch_seconds else 600
    margin = int(deadline_margin) if deadline_margin else 60
    return names, seconds, margin


_RE_DIGITS = re.compile(r"^[0-9]+$")


def env_digits_ok(*values: str | None) -> bool:
    return all(value is None or _RE_DIGITS.match(str(value)) for value in values)
