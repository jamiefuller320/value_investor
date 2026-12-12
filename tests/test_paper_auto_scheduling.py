"""Tests for paper-auto orchestration scheduling helpers."""

from datetime import UTC, datetime
from pathlib import Path

from value_investor.paper_auto_scheduling import (
    last_run_after_settle,
    paper_auto_artifacts_satisfied,
    paper_post_settle_redispatch_due,
)


def test_last_run_after_settle():
    assert last_run_after_settle({"gate": {"after_settle": True}}) is True
    assert last_run_after_settle({"gate": {"after_settle": False}}) is False
    assert last_run_after_settle({}) is False


def test_paper_auto_artifacts_satisfied_when_any_track_post_settle(tmp_path: Path):
    base = tmp_path / "paper_automation"
    (base / "momentum_grace").mkdir(parents=True)
    (base / "momentum_grace" / "last_run.json").write_text(
        '{"gate": {"after_settle": false}}',
        encoding="utf-8",
    )
    (base / "last_run.json").write_text(
        '{"gate": {"after_settle": true}}',
        encoding="utf-8",
    )
    assert paper_auto_artifacts_satisfied(base) is True


def test_paper_auto_artifacts_not_satisfied_pre_settle_only(tmp_path: Path):
    base = tmp_path / "paper_automation"
    base.mkdir()
    (base / "last_run.json").write_text(
        '{"gate": {"after_settle": false, "reason": "waiting for open settle"}}',
        encoding="utf-8",
    )
    (base / "ai_judgment").mkdir()
    (base / "ai_judgment" / "last_run.json").write_text(
        '{"gate": {"after_settle": false}}',
        encoding="utf-8",
    )
    assert paper_auto_artifacts_satisfied(base) is False


def test_paper_auto_artifacts_missing_files(tmp_path: Path):
    assert paper_auto_artifacts_satisfied(tmp_path / "missing") is False


def _pre_settle(base: Path) -> None:
    base.mkdir(parents=True, exist_ok=True)
    (base / "last_run.json").write_text(
        '{"gate": {"after_settle": false}}',
        encoding="utf-8",
    )


def test_post_settle_redispatch_due_after_london_settle_when_pre_settle(tmp_path: Path):
    """11 Dec 2026: 08:30 UTC is before 09:15 London; 11:25 and 22:16 are not."""
    base = tmp_path / "paper_automation"
    _pre_settle(base)
    before = datetime(2026, 12, 11, 8, 30, tzinfo=UTC)
    catchup = datetime(2026, 12, 11, 11, 25, tzinfo=UTC)
    drifted = datetime(2026, 12, 11, 22, 16, tzinfo=UTC)
    assert paper_post_settle_redispatch_due(base, now=before) is False
    assert paper_post_settle_redispatch_due(base, now=catchup) is True
    assert paper_post_settle_redispatch_due(base, now=drifted) is True


def test_post_settle_redispatch_not_due_on_saturday_or_after_post_settle(tmp_path: Path):
    base = tmp_path / "paper_automation"
    _pre_settle(base)
    saturday = datetime(2026, 12, 12, 1, 38, tzinfo=UTC)
    assert paper_post_settle_redispatch_due(base, now=saturday) is False

    (base / "last_run.json").write_text(
        '{"gate": {"after_settle": true}}',
        encoding="utf-8",
    )
    friday_afternoon = datetime(2026, 12, 11, 11, 25, tzinfo=UTC)
    assert paper_post_settle_redispatch_due(base, now=friday_afternoon) is False


def test_post_settle_redispatch_due_at_0825_utc_during_bst(tmp_path: Path):
    """BST: 08:25 UTC is 09:25 London, already past 09:15 settle."""
    base = tmp_path / "paper_automation"
    _pre_settle(base)
    bst_morning = datetime(2026, 7, 10, 8, 25, tzinfo=UTC)
    assert paper_post_settle_redispatch_due(base, now=bst_morning) is True


def test_orchestrator_workflow_dispatches_post_settle_catchup():
    workflow = Path(".github/workflows/automation-orchestrator.yml").read_text(encoding="utf-8")
    assert "paper_post_settle_redispatch_due" in workflow
    assert "PAPER_POST_SETTLE_DUE" in workflow
    assert 'cron: "25 11 * * 1-5"' in workflow
    importer = Path(".github/workflows/import-ingest-crons.yml").read_text(encoding="utf-8")
    assert "--job orchestrator-weekday-paper-catchup" in importer
