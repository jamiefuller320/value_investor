"""Tests for library active cohort resolver (L760 PR4a)."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from value_investor.data_backup import sha256_file
from value_investor.library_active_cohort import (
    ActiveCohortSnapshot,
    compute_residency_rows,
    resolve_active_cohort,
)
from value_investor.library_remote_manifest import (
    DEMOTION_HYSTERESIS_DAYS,
    REASON_DEMOTED_INACTIVE_30D,
    REASON_PENDING_DEMOTION_INACTIVE,
    REASON_STRATEGY_BOOK_OPEN,
    REASON_STRATEGY_BOOK_SIGNAL_DAY,
    RESIDENCY_GIT,
    RESIDENCY_S3,
    LibraryTickerResidency,
)
from value_investor.library_remote_manifest_ops import build_manifest_from_disk


def _write_strategy_book(path: Path, *, episodes: list[dict], events: list[dict] | None = None):
    path.write_text(
        json.dumps({"episodes": episodes, "events": events or []}),
        encoding="utf-8",
    )


def test_resolve_active_cohort_open_and_signal_day(tmp_path: Path):
    book = tmp_path / "strategy_book_observe.json"
    _write_strategy_book(
        book,
        episodes=[
            {
                "column": "primary",
                "status": "open",
                "fill_session": "2026-12-01",
                "market": "ftse350",
                "ticker": "AAA.L",
            }
        ],
        events=[
            {
                "kind": "signal_day",
                "session": "2026-12-20",
                "market": "sp500",
                "ticker": "MSFT",
            }
        ],
    )
    (tmp_path / "decision_input_inventory.json").write_text(
        json.dumps({"rows": []}),
        encoding="utf-8",
    )
    (tmp_path / "library_decision_input_inventory.json").write_text(
        json.dumps({"rows": []}),
        encoding="utf-8",
    )
    (tmp_path / "market_status.json").write_text(
        json.dumps({"markets": [{"market_id": "sp500", "is_graduated": True}]}),
        encoding="utf-8",
    )
    (tmp_path / "strategy_book_memo_job.json").write_text("{}", encoding="utf-8")

    snap = resolve_active_cohort(
        strategy_book_path=book,
        decision_input_path=tmp_path / "decision_input_inventory.json",
        library_inventory_path=tmp_path / "library_decision_input_inventory.json",
        market_status_path=tmp_path / "market_status.json",
        memo_job_summary_path=tmp_path / "strategy_book_memo_job.json",
        as_of=date(2026, 12, 21),
    )
    assert snap.hot_reasons[("ftse350", "AAA.L")] == REASON_STRATEGY_BOOK_OPEN
    assert snap.hot_reasons[("sp500", "MSFT")] == REASON_STRATEGY_BOOK_SIGNAL_DAY


def test_resolve_active_cohort_treats_primary_pending_fill_as_signal_day(tmp_path: Path):
    book = tmp_path / "strategy_book_observe.json"
    _write_strategy_book(
        book,
        episodes=[],
        events=[
            {
                "kind": "pending_fill",
                "column": "primary",
                "session": "2026-12-20",
                "market": "nasdaq100",
                "ticker": "CPRT",
            }
        ],
    )
    (tmp_path / "decision_input_inventory.json").write_text(
        json.dumps({"rows": []}), encoding="utf-8"
    )
    (tmp_path / "library_decision_input_inventory.json").write_text(
        json.dumps({"rows": []}), encoding="utf-8"
    )
    (tmp_path / "market_status.json").write_text(
        json.dumps({"markets": [{"market_id": "nasdaq100", "is_graduated": True}]}),
        encoding="utf-8",
    )
    (tmp_path / "strategy_book_memo_job.json").write_text("{}", encoding="utf-8")

    snap = resolve_active_cohort(
        strategy_book_path=book,
        decision_input_path=tmp_path / "decision_input_inventory.json",
        library_inventory_path=tmp_path / "library_decision_input_inventory.json",
        market_status_path=tmp_path / "market_status.json",
        memo_job_summary_path=tmp_path / "strategy_book_memo_job.json",
        as_of=date(2026, 12, 21),
    )
    assert snap.hot_reasons[("nasdaq100", "CPRT")] == REASON_STRATEGY_BOOK_SIGNAL_DAY


def test_fail_safe_git_blocks_demotion(tmp_path: Path):
    snap = ActiveCohortSnapshot(hot_reasons={}, fail_safe_git=True)
    now = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
    parent = [
        LibraryTickerResidency(
            market_id="ftse350",
            ticker="ZZZ.L",
            residency=RESIDENCY_GIT,
            residency_since="2026-10-01T00:00:00Z",
            reason=REASON_STRATEGY_BOOK_OPEN,
        )
    ]
    rows = compute_residency_rows(snap, parent_rows=parent, now=now)
    assert len(rows) == 1
    assert rows[0].residency == RESIDENCY_GIT


def test_new_cold_name_starts_pending_demotion_not_s3():
    snap = ActiveCohortSnapshot(hot_reasons={})
    now = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
    rows = compute_residency_rows(
        snap,
        object_rel_paths=["markets/demo/screen/research/NEWCO/sources/filings/bodies/x.txt"],
        now=now,
    )
    assert len(rows) == 1
    assert rows[0].market_id == "demo"
    assert rows[0].ticker == "NEWCO"
    assert rows[0].residency == RESIDENCY_GIT
    assert rows[0].reason == REASON_PENDING_DEMOTION_INACTIVE
    assert rows[0].residency_since == "2026-12-21T12:00:00Z"


def test_fail_safe_git_freezes_s3_parent():
    snap = ActiveCohortSnapshot(hot_reasons={}, fail_safe_git=True)
    now = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
    parent = [
        LibraryTickerResidency(
            market_id="ftse350",
            ticker="COLD.L",
            residency=RESIDENCY_S3,
            residency_since="2026-09-01T00:00:00Z",
            reason=REASON_DEMOTED_INACTIVE_30D,
        )
    ]
    rows = compute_residency_rows(snap, parent_rows=parent, now=now)
    assert rows == parent


def test_fail_safe_git_still_promotes_hot_name():
    snap = ActiveCohortSnapshot(
        hot_reasons={("ftse350", "HOT.L"): REASON_STRATEGY_BOOK_OPEN},
        fail_safe_git=True,
    )
    now = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
    parent = [
        LibraryTickerResidency(
            market_id="ftse350",
            ticker="HOT.L",
            residency=RESIDENCY_S3,
            residency_since="2026-09-01T00:00:00Z",
            reason=REASON_DEMOTED_INACTIVE_30D,
        )
    ]
    rows = compute_residency_rows(snap, parent_rows=parent, now=now)
    assert len(rows) == 1
    assert rows[0].residency == RESIDENCY_GIT
    assert rows[0].reason == REASON_STRATEGY_BOOK_OPEN


def test_demotion_after_hysteresis(tmp_path: Path):
    snap = ActiveCohortSnapshot(hot_reasons={})
    now = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
    left = now - timedelta(days=DEMOTION_HYSTERESIS_DAYS + 1)
    parent = [
        LibraryTickerResidency(
            market_id="ftse350",
            ticker="OLD.L",
            residency=RESIDENCY_GIT,
            residency_since=left.isoformat().replace("+00:00", "Z"),
            reason=REASON_PENDING_DEMOTION_INACTIVE,
        )
    ]
    rows = compute_residency_rows(snap, parent_rows=parent, now=now)
    assert rows[0].residency == RESIDENCY_S3
    assert rows[0].reason == REASON_DEMOTED_INACTIVE_30D


def test_build_preserves_first_seen_and_excludes_hot_objects(tmp_path: Path):
    repo = tmp_path / "repo"
    data = repo / "docs/data"
    data.mkdir(parents=True)
    lib = repo / "docs/data/library"
    hot_path = (
        lib
        / "markets"
        / "demo"
        / "screen"
        / "research"
        / "HOT"
        / "sources"
        / "filings"
        / "bodies"
        / "a.txt"
    )
    cold_path = (
        lib
        / "markets"
        / "demo"
        / "screen"
        / "research"
        / "COLD"
        / "sources"
        / "filings"
        / "bodies"
        / "b.txt"
    )
    hot_path.parent.mkdir(parents=True)
    cold_path.parent.mkdir(parents=True)
    hot_path.write_text("hot bytes", encoding="utf-8")
    cold_path.write_text("cold bytes", encoding="utf-8")

    _write_strategy_book(data / "strategy_book_observe.json", episodes=[], events=[])
    for name in (
        "decision_input_inventory.json",
        "library_decision_input_inventory.json",
        "strategy_book_memo_job.json",
    ):
        (data / name).write_text(json.dumps({"rows": []}), encoding="utf-8")
    (data / "market_status.json").write_text(
        json.dumps({"markets": [{"market_id": "demo", "is_graduated": True}]}),
        encoding="utf-8",
    )

    t0 = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    t_demote = t0 + timedelta(days=DEMOTION_HYSTERESIS_DAYS + 1)
    t_same = t_demote + timedelta(hours=1)
    t_change = t_demote + timedelta(days=1)

    seed = build_manifest_from_disk(lib, repo_root=repo, bucket_prefix="s3://b/p/", now=t0)
    assert not seed.objects
    first = build_manifest_from_disk(
        lib,
        repo_root=repo,
        parent_manifest=seed,
        bucket_prefix="s3://b/p/",
        now=t_demote,
    )
    first_obj = next(
        obj for obj in first.objects if obj.rel_path.endswith("COLD/sources/filings/bodies/b.txt")
    )
    cold_rel = first_obj.rel_path
    assert first_obj.first_seen_at == "2027-01-01T10:00:00Z"

    second = build_manifest_from_disk(
        lib,
        repo_root=repo,
        parent_manifest=first,
        bucket_prefix="s3://b/p/",
        now=t_same,
    )
    cold_unchanged = next(obj for obj in second.objects if obj.rel_path == cold_rel)
    assert cold_unchanged.sha256 == first_obj.sha256
    assert cold_unchanged.first_seen_at == first_obj.first_seen_at

    _write_strategy_book(
        data / "strategy_book_observe.json",
        episodes=[
            {
                "column": "primary",
                "status": "open",
                "fill_session": "2026-12-01",
                "market": "demo",
                "ticker": "HOT",
            }
        ],
    )
    with_hot = build_manifest_from_disk(
        lib,
        repo_root=repo,
        parent_manifest=second,
        bucket_prefix="s3://b/p/",
        now=t_same,
    )
    hot_obj_rel = "markets/demo/screen/research/HOT/sources/filings/bodies/a.txt"
    assert not any(obj.rel_path == hot_obj_rel for obj in with_hot.objects)
    assert any(row.ticker == "HOT" and row.residency == RESIDENCY_GIT for row in with_hot.residency)

    cold_path.write_text("cold bytes v2", encoding="utf-8")
    third = build_manifest_from_disk(
        lib,
        repo_root=repo,
        parent_manifest=first,
        bucket_prefix="s3://b/p/",
        now=t_change,
    )
    cold_changed = next(obj for obj in third.objects if obj.rel_path == cold_rel)
    assert cold_changed.sha256 == sha256_file(cold_path)
    assert cold_changed.sha256 != first_obj.sha256
    assert cold_changed.first_seen_at == "2027-01-02T10:00:00Z"
    assert cold_changed.first_seen_at != first_obj.first_seen_at
