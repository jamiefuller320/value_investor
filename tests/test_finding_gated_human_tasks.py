"""Ops-finding title wiring and proof-board step 5.5 gate."""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest

from value_investor.human_task_cards import (
    FINDING_GATED_TASK_TITLES,
    STEP_5_5_DECISION_TASK_ID,
    build_human_tasks_board,
    proof_forward_all_bars_met,
    task_board_surface,
)
from value_investor.storage import write_json

# Each gated task must use the same string constant the ops emitter uses.
GATED_TITLE_CANONICAL: dict[str, tuple[str, str]] = {
    "adhoc-cold-store-retention": ("value_investor.complete_names", "COLD_STORE_TITLE"),
    "adhoc-data-pillar-escalated-target": ("value_investor.complete_names", "ESCALATION_TITLE"),
    "adhoc-t212-demo-cash-top-up": ("value_investor.strategy_book_demo_mirror", "TITLE_CASH_SHORT"),
    "adhoc-t212-demo-new-period": (
        "value_investor.strategy_book_demo_mirror",
        "TITLE_RESET_SUSPECTED",
    ),
    "adhoc-stale-open-pr-rebase": ("value_investor.project_traffic", "STALE_OPEN_PR_FINDING_TITLE"),
    "weekday-ingest-post-run-authorise": (
        "value_investor.ingest_post_run_review",
        "AUTHORISATION_TITLE",
    ),
    "adhoc-strategy-version-review-generated-pack": (
        "value_investor.strategy_book_review_pack",
        "FINDING_DUE_TITLE",
    ),
}


def test_shadow_memo_calibration_gate_matches_emitter_titles():
    mod = importlib.import_module("value_investor.memo_shadow_comparison")
    assert FINDING_GATED_TASK_TITLES[mod.HUMAN_TASK_CALIBRATION_ID] == (
        mod.TITLE_READY_CALIBRATION,
        mod.TITLE_STALE_CALIBRATION,
    )


@pytest.mark.parametrize("task_id", sorted(GATED_TITLE_CANONICAL))
def test_finding_gated_titles_match_emitter_constants(task_id: str):
    mod_name, attr = GATED_TITLE_CANONICAL[task_id]
    mod = importlib.import_module(mod_name)
    expected = getattr(mod, attr)
    assert FINDING_GATED_TASK_TITLES[task_id] == (expected,)


def test_finding_gated_title_strings_present_in_src_emitters():
    """A rename of a constant without updating the gate must still leave the title in src."""
    src_root = Path(__file__).resolve().parents[1] / "src" / "value_investor"
    for task_id, titles in FINDING_GATED_TASK_TITLES.items():
        for title in titles:
            hits = [
                p
                for p in src_root.rglob("*.py")
                if p.name != "human_task_cards.py" and title in p.read_text(encoding="utf-8")
            ]
            assert hits, (
                f"Title {title!r} (task {task_id}) not found under src/value_investor "
                "outside human_task_cards — gated task would never match ops_status."
            )


def test_proof_forward_all_bars_met_uses_forward_block():
    """Matches strategy_book_proof_board.json: forward block plus top-level publish gate."""
    assert proof_forward_all_bars_met(
        {
            "all_bars_met": True,
            "seal_ok": True,
            "forward": {"all_bars_met": True, "verdict": "all_bars_met"},
        }
    )
    assert not proof_forward_all_bars_met(
        {
            "all_bars_met": False,
            "seal_ok": True,
            "forward": {"all_bars_met": False, "verdict": "not_met"},
        }
    )
    # Top-level alone only when forward block is absent (legacy / partial writes).
    assert proof_forward_all_bars_met({"all_bars_met": True})
    assert not proof_forward_all_bars_met({"all_bars_met": False})


def test_step_5_5_board_surface_reads_forward_all_bars_met(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    write_json(
        data_dir / "strategy_book_proof_board.json",
        {
            "generated_at": "2026-12-20T10:00:00+00:00",
            "all_bars_met": True,
            "seal_ok": True,
            "forward": {
                "all_bars_met": True,
                "verdict": "all_bars_met",
                "population": "mature primary episodes",
            },
        },
    )
    assert task_board_surface(STEP_5_5_DECISION_TASK_ID, data_dir=data_dir) is True

    write_json(
        data_dir / "strategy_book_proof_board.json",
        {
            "all_bars_met": False,
            "seal_ok": True,
            "forward": {"all_bars_met": False, "verdict": "not_met"},
        },
    )
    assert task_board_surface(STEP_5_5_DECISION_TASK_ID, data_dir=data_dir) is False


def test_step_5_5_not_dormant_when_forward_bars_met(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    write_json(data_dir / "ops_status.json", {"findings": [], "run_at": "2026-12-20T00:00:00Z"})
    write_json(
        data_dir / "strategy_book_proof_board.json",
        {
            "all_bars_met": True,
            "forward": {"all_bars_met": True},
        },
    )
    write_json(data_dir / "ingest_post_run_review.json", {"authorisation": []})
    board = build_human_tasks_board(data_dir=data_dir)
    dormant = set(board.get("dormant_task_ids") or [])
    assert STEP_5_5_DECISION_TASK_ID not in dormant
