"""Committed artifact pair gate (pre-push + ops-monitor)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from value_investor.committed_artifact_pairs import (
    COMMITTED_ARTIFACT_PAIR_DRIFT_OPS_TITLE,
    OBSERVE_PATH,
    assess_committed_artifact_pairs,
    assess_observe_post_sale_notes_pair,
)
from value_investor.ops_monitor import check_committed_artifact_pairs
from value_investor.strategy_book_post_sale_notes import build_strategy_book_post_sale_notes

NOW = datetime(2026, 11, 25, 6, 0, tzinfo=UTC)


def test_touch_paths_skip_unrelated_ingest_file(tmp_path: Path) -> None:
    (tmp_path / "docs/data/library").mkdir(parents=True)
    ingest = tmp_path / "docs/data/library/foo.json"
    ingest.write_text("{}", encoding="utf-8")
    report = assess_committed_artifact_pairs(
        repo_root=tmp_path,
        touch_paths={"docs/data/library/foo.json"},
    )
    assert report.ok


def test_observe_only_touch_lag_tolerant_notes_ok(tmp_path: Path) -> None:
    """Observe-only push path is ok when on-disk notes lag within nightly tolerance."""
    observe = {
        "scoring_date": "2026-12-02",
        "generated_at": "b",
        "episodes": [],
    }
    notes = build_strategy_book_post_sale_notes(
        {**observe, "generated_at": "a", "episodes": []},
        now=NOW,
    )
    # Notes from older observe generation; scoring_date trails by 1 day (< 4d lag).
    notes["scoring_date"] = "2026-12-01"
    data = tmp_path / "docs/data"
    data.mkdir(parents=True)
    (data / "strategy_book_observe.json").write_text(json.dumps(observe), encoding="utf-8")
    (data / "strategy_book_post_sale_notes.json").write_text(json.dumps(notes), encoding="utf-8")

    report = assess_committed_artifact_pairs(
        repo_root=tmp_path,
        touch_paths={OBSERVE_PATH},
        now=NOW,
    )
    assert report.ok, report.issues


def test_observe_only_touch_stale_notes_fails(tmp_path: Path) -> None:
    data = tmp_path / "docs/data"
    data.mkdir(parents=True)
    observe = {"generated_at": "new", "scoring_date": "2026-12-10", "episodes": []}
    notes = {
        "generated_at": "old",
        "scoring_date": "2026-12-01",
        "observe_generated_at": "older",
        "counts": {"notes": 0, "primary_closed": 0, "grounded": 0, "fail_closed": 0},
        "notes": [],
    }
    (data / "strategy_book_observe.json").write_text(json.dumps(observe), encoding="utf-8")
    (data / "strategy_book_post_sale_notes.json").write_text(json.dumps(notes), encoding="utf-8")
    report = assess_committed_artifact_pairs(
        repo_root=tmp_path,
        touch_paths={OBSERVE_PATH},
        now=NOW,
    )
    assert not report.ok
    assert any(row.check == "observe_post_sale" for row in report.issues)


def test_ops_status_missing_lane(tmp_path: Path) -> None:
    data = tmp_path / "docs/data"
    data.mkdir(parents=True)
    payload = {
        "findings": [
            {
                "title": "Example finding",
                "severity": "warn",
                "category": "ops",
            }
        ]
    }
    (data / "ops_status.json").write_text(json.dumps(payload), encoding="utf-8")
    report = assess_committed_artifact_pairs(
        repo_root=tmp_path,
        touch_paths={"docs/data/ops_status.json"},
    )
    assert not report.ok
    assert report.issues[0].check == "ops_status_lanes"


def test_observe_post_sale_mismatch_on_disk(tmp_path: Path) -> None:
    repo = Path(__file__).resolve().parents[1]
    observe = json.loads(
        (repo / "docs/data/strategy_book_observe.json").read_text(encoding="utf-8")
    )
    notes = json.loads(
        (repo / "docs/data/strategy_book_post_sale_notes.json").read_text(encoding="utf-8")
    )
    notes["notes"] = []
    notes["counts"] = {"notes": 0, "primary_closed": 0, "grounded": 0, "fail_closed": 0}
    data = tmp_path / "docs/data"
    data.mkdir(parents=True)
    (data / "strategy_book_observe.json").write_text(json.dumps(observe), encoding="utf-8")
    (data / "strategy_book_post_sale_notes.json").write_text(json.dumps(notes), encoding="utf-8")
    issues = assess_observe_post_sale_notes_pair(data_dir=data, now=NOW)
    assert issues


def test_committed_main_pair_gate_ok() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    report = assess_committed_artifact_pairs(repo_root=repo_root)
    assert report.ok, report.issues


def test_ops_monitor_no_drift_on_main() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    findings = check_committed_artifact_pairs(repo_root=repo_root)
    assert findings == []


def test_ops_monitor_emits_fail_finding_on_drift(tmp_path: Path) -> None:
    data = tmp_path / "docs/data"
    data.mkdir(parents=True)
    observe = {"generated_at": "b", "scoring_date": "2026-12-05", "episodes": []}
    notes = build_strategy_book_post_sale_notes(observe, now=NOW)
    notes["observe_generated_at"] = "a"
    notes["scoring_date"] = "2026-11-01"
    (data / "strategy_book_observe.json").write_text(json.dumps(observe), encoding="utf-8")
    (data / "strategy_book_post_sale_notes.json").write_text(json.dumps(notes), encoding="utf-8")

    findings = check_committed_artifact_pairs(repo_root=tmp_path)
    assert len(findings) == 1
    assert findings[0].title == COMMITTED_ARTIFACT_PAIR_DRIFT_OPS_TITLE
    assert findings[0].severity == "fail"


def test_strategy_book_observe_writers_on_main() -> None:
    """GHA jobs that may commit observe: forward walk (not prices_only); email-report owned list."""
    repo = Path(__file__).resolve().parents[1]
    forward = (repo / ".github/workflows/strategy-book-forward.yml").read_text(encoding="utf-8")
    prices_start = forward.index("  prices:")
    forward_start = forward.index("  forward:")
    prices_job = forward[prices_start:forward_start]
    assert "strategy_book_observe.json" not in prices_job
    assert "strategy_book_observe.json" in forward[forward_start:]
    email = (repo / ".github/workflows/email-report.yml").read_text(encoding="utf-8")
    assert "strategy_book_observe.json" in email
