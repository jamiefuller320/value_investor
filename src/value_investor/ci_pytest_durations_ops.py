"""Freshness and balance checks for tests/ci_pytest_durations.json (ops-monitor)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from value_investor.pytest_shard import (
    DEFAULT_DURATIONS_PATH,
    discover_test_files,
    load_duration_table,
    partition_coverage,
)

CI_PYTEST_DURATIONS_STALE_TITLE = "CI pytest durations store stale"
CI_PYTEST_SHARD_IMBALANCE_TITLE = "CI pytest shard load imbalanced"
DEFAULT_MAX_AGE_DAYS = 14
DEFAULT_MAX_LOAD_SPREAD_SECONDS = 600.0


@dataclass(frozen=True)
class CiPytestDurationsIssue:
    title: str
    detail: str


def _load_store_meta(path: Path) -> dict | None:
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def assess_ci_pytest_durations(
    *,
    repo_root: Path | None = None,
    path: Path = DEFAULT_DURATIONS_PATH,
    max_age_days: int = DEFAULT_MAX_AGE_DAYS,
    max_load_spread_seconds: float = DEFAULT_MAX_LOAD_SPREAD_SECONDS,
    num_shards: int = 4,
) -> list[CiPytestDurationsIssue]:
    """Return issues when the duration store is missing, stale, or poorly balanced."""
    root = Path(repo_root or Path.cwd()).resolve()
    store_path = path if path.is_absolute() else root / path
    issues: list[CiPytestDurationsIssue] = []
    meta = _load_store_meta(store_path)
    if meta is None:
        return [
            CiPytestDurationsIssue(
                title=CI_PYTEST_DURATIONS_STALE_TITLE,
                detail=(
                    f"Missing {store_path.relative_to(root).as_posix()} — "
                    "CI shards fall back to round-robin."
                ),
            )
        ]

    generated = meta.get("generated_at")
    if isinstance(generated, str):
        try:
            when = datetime.fromisoformat(generated.replace("Z", "+00:00"))
            if when.tzinfo is None:
                when = when.replace(tzinfo=UTC)
            age = datetime.now(UTC) - when
            if age > timedelta(days=max_age_days):
                issues.append(
                    CiPytestDurationsIssue(
                        title=CI_PYTEST_DURATIONS_STALE_TITLE,
                        detail=(
                            f"Store is {age.days}d old (>{max_age_days}d); "
                            "nightly refresh may have failed."
                        ),
                    )
                )
        except ValueError:
            issues.append(
                CiPytestDurationsIssue(
                    title=CI_PYTEST_DURATIONS_STALE_TITLE,
                    detail=f"Invalid generated_at in {store_path.as_posix()!r}.",
                )
            )

    table = load_duration_table(store_path)
    if table is None:
        return issues
    durations, fallback = table
    prev = Path.cwd()
    try:
        import os

        os.chdir(root)
        files = discover_test_files()
    finally:
        os.chdir(prev)
    buckets = partition_coverage(files, num_shards=num_shards, durations_path=store_path)
    loads = [sum(durations.get(p, fallback) for p in buckets[i]) for i in range(num_shards)]
    if not loads:
        return issues
    spread = max(loads) - min(loads)
    if spread > max_load_spread_seconds:
        issues.append(
            CiPytestDurationsIssue(
                title=CI_PYTEST_SHARD_IMBALANCE_TITLE,
                detail=(
                    f"Estimated shard loads (s): {[int(x) for x in loads]}; "
                    f"spread {int(spread)}s exceeds {int(max_load_spread_seconds)}s — "
                    "refresh from nightly full checkout."
                ),
            )
        )
    return issues
