"""Tests for pytest CI sharding."""

from __future__ import annotations

from pathlib import Path

import json

from value_investor.pytest_shard import (
    DEFAULT_DURATIONS_PATH,
    discover_test_files,
    load_duration_table,
    partition_by_duration,
    partition_coverage,
    shard_test_files,
)


def test_partition_covers_every_file_once(tmp_path: Path, monkeypatch):
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_a.py").write_text("def test_x(): pass\n", encoding="utf-8")
    (tests / "test_b.py").write_text("def test_y(): pass\n", encoding="utf-8")
    sub = tests / "sub"
    sub.mkdir()
    (sub / "test_c.py").write_text("def test_z(): pass\n", encoding="utf-8")

    monkeypatch.chdir(tmp_path)
    files = discover_test_files(test_root=Path("tests"))
    assert len(files) == 3
    buckets = partition_coverage(files, num_shards=4)
    merged = [p for bucket in buckets.values() for p in bucket]
    assert sorted(merged) == sorted(files)


def test_duration_partition_balances_heavy_modules(tmp_path: Path, monkeypatch):
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_light_a.py").write_text("def test_x(): pass\n", encoding="utf-8")
    (tests / "test_light_b.py").write_text("def test_y(): pass\n", encoding="utf-8")
    (tests / "test_heavy.py").write_text("def test_z(): pass\n", encoding="utf-8")
    dur = tmp_path / "ci_pytest_durations.json"
    dur.write_text(
        json.dumps(
            {
                "fallback_seconds": 1.0,
                "durations": {
                    "tests/test_light_a.py": 1.0,
                    "tests/test_light_b.py": 1.0,
                    "tests/test_heavy.py": 100.0,
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    files = discover_test_files(test_root=Path("tests"))
    buckets = partition_coverage(files, num_shards=2, durations_path=dur)
    heavy_shard = next(i for i, bucket in buckets.items() if "tests/test_heavy.py" in bucket)
    other = 1 - heavy_shard
    assert buckets[heavy_shard] == ["tests/test_heavy.py"]
    assert set(buckets[other]) == {"tests/test_light_a.py", "tests/test_light_b.py"}


def test_unknown_modules_use_fallback_seconds(tmp_path: Path, monkeypatch):
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_new.py").write_text("def test_x(): pass\n", encoding="utf-8")
    dur = tmp_path / "ci_pytest_durations.json"
    dur.write_text(json.dumps({"fallback_seconds": 42.0, "durations": {}}), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    files = discover_test_files(test_root=Path("tests"))
    buckets = partition_by_duration(
        files,
        num_shards=1,
        durations={},
        fallback_seconds=42.0,
    )
    assert buckets[0] == ["tests/test_new.py"]


def test_committed_duration_store_covers_discovery():
    files = discover_test_files()
    table = load_duration_table(DEFAULT_DURATIONS_PATH)
    assert table is not None, "tests/ci_pytest_durations.json must be committed"
    _durations, fallback = table
    buckets = partition_coverage(files, num_shards=4)
    seen = [p for bucket in buckets.values() for p in bucket]
    assert sorted(seen) == sorted(files)


def test_shard_is_subset_of_discovery(tmp_path: Path, monkeypatch):
    tests = tmp_path / "tests"
    tests.mkdir()
    for i in range(8):
        (tests / f"test_{i}.py").write_text("def test_ok(): pass\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    files = discover_test_files(test_root=Path("tests"))
    for shard in range(4):
        part = shard_test_files(files, shard=shard, num_shards=4)
        assert part
        assert set(part) <= set(files)
