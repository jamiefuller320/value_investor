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

    first = build_manifest_from_disk(lib, repo_root=repo, bucket_prefix="s3://b/p/")
    parent = first
    first_obj = next(
        obj
        for obj in first.objects
        if obj.rel_path.endswith("COLD/sources/filings/bodies/b.txt")
    )
    assert first_obj is not None
    assert not any("HOT" in obj.rel_path for obj in first.objects)
    assert any(row.ticker == "HOT" and row.residency == RESIDENCY_GIT for row in first.residency)

    cold_path.write_text("cold bytes v2", encoding="utf-8")
    second = build_manifest_from_disk(lib, repo_root=repo, parent_manifest=parent, bucket_prefix="s3://b/p/")
    hot_obj_rel = "markets/demo/screen/research/HOT/sources/filings/bodies/a.txt"
    assert not any(obj.rel_path == hot_obj_rel for obj in second.objects)
    cold_obj = next(obj for obj in second.objects if "COLD" in obj.rel_path)
    unchanged_parent = next(obj for obj in parent.objects if obj.rel_path == cold_obj.rel_path)
    if unchanged_parent.sha256 == cold_obj.sha256:
        assert cold_obj.first_seen_at == unchanged_parent.first_seen_at
    else:
        assert sha256_file(cold_path) == cold_obj.sha256