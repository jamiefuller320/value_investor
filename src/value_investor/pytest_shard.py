"""Stable pytest file sharding for parallel CI jobs."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

DEFAULT_TEST_ROOT = Path("tests")
DEFAULT_NUM_SHARDS = 4
DEFAULT_DURATIONS_PATH = Path("tests/ci_pytest_durations.json")


def _stable_bucket(index: int, num_shards: int) -> int:
    """Round-robin by sorted file order — even split, no empty shard when len >= num_shards."""
    return index % num_shards


def discover_test_files(*, test_root: Path = DEFAULT_TEST_ROOT) -> list[str]:
    """Repo-relative paths of test modules under ``tests/``."""
    repo = Path.cwd().resolve()
    root = test_root.resolve()
    if not root.is_dir():
        return []
    files: list[str] = []
    for path in sorted(root.rglob("*.py")):
        name = path.name
        if not (name.startswith("test_") or name.endswith("_test.py")):
            continue
        rel = path.relative_to(repo).as_posix()
        files.append(rel)
    return sorted(files)


def load_duration_table(path: Path = DEFAULT_DURATIONS_PATH) -> tuple[dict[str, float], float] | None:
    """Return (path → seconds, fallback seconds) or None when the store is absent."""
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    raw = data.get("durations") or {}
    durations = {str(k): float(v) for k, v in raw.items()}
    fallback = float(data.get("fallback_seconds", 60.0))
    return durations, fallback


def partition_round_robin(files: list[str], *, num_shards: int) -> dict[int, list[str]]:
    buckets: dict[int, list[str]] = {i: [] for i in range(num_shards)}
    for i, path in enumerate(sorted(files)):
        buckets[_stable_bucket(i, num_shards)].append(path)
    return buckets


def partition_by_duration(
    files: list[str],
    *,
    num_shards: int,
    durations: dict[str, float],
    fallback_seconds: float,
) -> dict[int, list[str]]:
    """Greedy LPT bin-packing by recorded module duration (unknown → fallback)."""
    if num_shards < 1:
        raise ValueError("num_shards must be >= 1")
    buckets: dict[int, list[str]] = {i: [] for i in range(num_shards)}
    loads = [0.0] * num_shards
    weighted = [
        (path, durations.get(path, fallback_seconds))
        for path in sorted(files)
    ]
    for path, weight in sorted(weighted, key=lambda item: (-item[1], item[0])):
        shard = min(range(num_shards), key=lambda i: (loads[i], i))
        buckets[shard].append(path)
        loads[shard] += weight
    for shard in buckets:
        buckets[shard].sort()
    return buckets


def partition_coverage(
    files: list[str],
    *,
    num_shards: int,
    durations_path: Path = DEFAULT_DURATIONS_PATH,
) -> dict[int, list[str]]:
    table = load_duration_table(durations_path)
    if table is None:
        return partition_round_robin(files, num_shards=num_shards)
    durations, fallback = table
    return partition_by_duration(
        files,
        num_shards=num_shards,
        durations=durations,
        fallback_seconds=fallback,
    )


def shard_test_files(
    files: list[str],
    *,
    shard: int,
    num_shards: int,
    durations_path: Path = DEFAULT_DURATIONS_PATH,
) -> list[str]:
    if num_shards < 1:
        raise ValueError("num_shards must be >= 1")
    if shard < 0 or shard >= num_shards:
        raise ValueError(f"shard must be in [0, {num_shards})")
    buckets = partition_coverage(files, num_shards=num_shards, durations_path=durations_path)
    return buckets[shard]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Print pytest file paths for one CI shard")
    parser.add_argument("--shard", type=int, required=True)
    parser.add_argument("--shards", type=int, default=DEFAULT_NUM_SHARDS)
    parser.add_argument("--test-root", type=Path, default=DEFAULT_TEST_ROOT)
    parser.add_argument(
        "--durations-path",
        type=Path,
        default=DEFAULT_DURATIONS_PATH,
        help="Committed module timing store (optional; round-robin when missing)",
    )
    parser.add_argument(
        "--check-coverage",
        action="store_true",
        help="Verify all discovered files are assigned exactly once (exit 1 on gap/overlap)",
    )
    args = parser.parse_args(argv)

    files = discover_test_files(test_root=args.test_root)
    if args.check_coverage:
        buckets = partition_coverage(
            files,
            num_shards=args.shards,
            durations_path=args.durations_path,
        )
        seen = [p for bucket in buckets.values() for p in bucket]
        if len(seen) != len(files) or len(set(seen)) != len(files):
            print("shard coverage check failed", file=sys.stderr)
            return 1
        return 0

    selected = shard_test_files(
        files,
        shard=args.shard,
        num_shards=args.shards,
        durations_path=args.durations_path,
    )
    if not selected:
        print("no test files in shard", file=sys.stderr)
        return 1
    print(" ".join(selected))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())