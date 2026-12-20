"""Tests for human-task acks and board sort / enrichment."""

from __future__ import annotations

import json
from pathlib import Path

from value_investor.experiment_acks import load_acks as load_experiment_acks
from value_investor.experiment_acks import record_ack
from value_investor.human_task_ack import run_human_task_ack, run_human_task_ack_batch
from value_investor.human_task_acks import load_human_task_acks, record_human_task_ack
from value_investor.human_task_cards import (
    APPROVAL_GATE_IDS,
    KNOB_PRIORS_REVIEW_TASK_ID,
    PARKED_BACKLOG_CLEAR_TASK_ID,
    SHADOW_ENDURANCE_TASK_ID,
    apply_experiment_assessment_observe_auto_ack,
    apply_knob_priors_observe_auto_ack,
    apply_parked_backlog_observe_auto_ack,
    build_human_tasks_board,
    experiment_assessment_gate_status,
    knob_priors_ack_sufficient,
    parked_backlog_ack_sufficient,
    write_human_tasks_board,
)
from value_investor.human_tasks_checklist import load_human_tasks_checklist
from value_investor.storage import read_json, write_json


def _write_low_conf_zero_gap_priors(data_dir: Path) -> None:
    paper = data_dir / "paper_automation"
    paper.mkdir(parents=True, exist_ok=True)
    write_json(
        paper / "knob_calibration_priors.json",
        {
            "scope": "knob_calibration_multi",
            "calibrated_at": "2026-09-28T10:00:00+00:00",
            "tracks": {
                "rules": {
                    "track_id": "rules",
                    "readiness": {
                        "ready_for_priors": False,
                        "ready_for_shadow_bootstrap": False,
                        "score_gap_vs_runner_up": 0.0,
                    },
                    "recommended_prior": {"confidence": "low", "knobs": {"max_positions": 3}},
                },
                "ai_judgment": {
                    "track_id": "ai_judgment",
                    "readiness": {
                        "ready_for_priors": False,
                        "ready_for_shadow_bootstrap": False,
                        "score_gap_vs_runner_up": 0.0,
                    },
                    "recommended_prior": {
                        "confidence": "insufficient",
                        "knobs": {"max_positions": 4},
                    },
                },
            },
        },
    )


def test_knob_priors_ack_sufficient_when_low_conf_and_zero_gap():
    status = knob_priors_ack_sufficient(
        {
            "tracks": {
                "rules": {
                    "readiness": {"score_gap_vs_runner_up": 0.0},
                    "recommended_prior": {"confidence": "low"},
                },
                "ai_judgment": {
                    "readiness": {"score_gap_vs_runner_up": 0.001},
                    "recommended_prior": {"confidence": "insufficient"},
                },
            }
        }
    )
    assert status["ack_sufficient"] is True
    assert status["reason"] == "low_confidence_and_no_discrimination"
    assert len(status["tracks"]) == 2


def test_knob_priors_ack_not_sufficient_when_gap_or_confidence_rises():
    high_gap = knob_priors_ack_sufficient(
        {
            "tracks": {
                "rules": {
                    "readiness": {"score_gap_vs_runner_up": 0.02},
                    "recommended_prior": {"confidence": "low"},
                }
            }
        }
    )
    assert high_gap["ack_sufficient"] is False
    medium = knob_priors_ack_sufficient(
        {
            "tracks": {
                "rules": {
                    "readiness": {"score_gap_vs_runner_up": 0.0},
                    "recommended_prior": {"confidence": "medium"},
                }
            }
        }
    )
    assert medium["ack_sufficient"] is False


def test_board_marks_knob_priors_auto_ackable(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    _write_low_conf_zero_gap_priors(data_dir)
    board = build_human_tasks_board(data_dir=data_dir)
    hit = next(row for row in board["tasks"] if row["id"] == KNOB_PRIORS_REVIEW_TASK_ID)
    assert hit["auto_ackable"] is True
    assert hit["ack_sufficient"] is True
    assert hit["analysis"]["ack_sufficient"] is True
    assert hit["analysis"]["headline"].startswith("Knob priors · ack sufficient")


def test_write_board_auto_acks_knob_priors_observe_only(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    _write_low_conf_zero_gap_priors(data_dir)
    # Promote gate must remain unacked even when review auto-acks.
    board = write_human_tasks_board(data_dir=data_dir)
    review = next(row for row in board["tasks"] if row["id"] == KNOB_PRIORS_REVIEW_TASK_ID)
    promote = next(row for row in board["tasks"] if row["id"] == "sunday-assessment-scoreboard")
    assert review["sort_bucket"] == "acked"
    assert review["ack"]["decision"] == "ack_observe"
    assert review["ack"]["stale"] is False
    assert promote["sort_bucket"] == "unacked"
    store = load_human_task_acks(data_dir)
    row = next(r for r in store["acks"] if r["task_id"] == KNOB_PRIORS_REVIEW_TASK_ID)
    assert row["decision"] == "ack_observe"
    assert row["source"] == "board_auto_no_discrimination"
    assert row["acked_by"] == "system"
    # Idempotent second write
    assert apply_knob_priors_observe_auto_ack(data_dir) is None


def test_knob_priors_auto_ack_skips_when_not_sufficient(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    paper = data_dir / "paper_automation"
    paper.mkdir(parents=True, exist_ok=True)
    write_json(
        paper / "knob_calibration_priors.json",
        {
            "tracks": {
                "rules": {
                    "readiness": {"score_gap_vs_runner_up": 0.05},
                    "recommended_prior": {"confidence": "medium"},
                }
            }
        },
    )
    assert apply_knob_priors_observe_auto_ack(data_dir) is None
    board = write_human_tasks_board(data_dir=data_dir)
    review = next(row for row in board["tasks"] if row["id"] == KNOB_PRIORS_REVIEW_TASK_ID)
    assert review["auto_ackable"] is False
    assert review["sort_bucket"] == "unacked"


def test_timestamp_only_republish_does_not_stale_ack(tmp_path: Path):
    """Ack stays bottom/disabled when artifacts only bump generated_at."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    write_json(
        data_dir / "ingest_deviations.json",
        {
            "updated_at": "2026-09-27T12:00:00+00:00",
            "open_items": [{"id": "x1", "ticker": "AAA", "kind": "leftover", "status": "open"}],
        },
    )
    write_json(
        data_dir / "market_status.json",
        {
            "generated_at": "2026-09-27T12:00:00+00:00",
            "admitted_markets": ["sp500"],
            "markets": [
                {
                    "market_id": "sp500",
                    "is_admitted": True,
                    "epoch0": {
                        "ai_judgment": False,
                        "knob_apply": False,
                        "acted": True,
                        "holdings": 10,
                    },
                    "learning": {"current_phase": 1, "blockers": ["need marks"]},
                }
            ],
        },
    )
    write_json(
        data_dir / "pr_fix_occasions.json",
        {
            "updated_at": "2026-09-27T12:00:00+00:00",
            "occasions": [{"pr": 1}, {"pr": 2}],
            "common_issues": {
                "by_reason": [{"failure_reason": "merge conflict", "count": 2}],
            },
        },
    )
    board = build_human_tasks_board(data_dir=data_dir)
    targets = {
        "adhoc-review-ingest-deviations",
        "sunday-assessment-scoreboard",
        "monthly-horizon-scan",
    }
    fps = {}
    for row in board["tasks"]:
        if row["id"] in targets:
            fps[row["id"]] = row["analysis"]["fingerprint"]
            record_human_task_ack(
                data_dir,
                task_id=row["id"],
                decision="ack_observe",
                finding_fingerprint=row["analysis"]["fingerprint"],
            )
    assert len(fps) == 3

    # Republish with only timestamps changed — content identical
    write_json(
        data_dir / "ingest_deviations.json",
        {
            "updated_at": "2026-09-28T08:00:00+00:00",
            "open_items": [{"id": "x1", "ticker": "AAA", "kind": "leftover", "status": "open"}],
        },
    )
    write_json(
        data_dir / "market_status.json",
        {
            "generated_at": "2026-09-28T08:00:00+00:00",
            "admitted_markets": ["sp500"],
            "markets": [
                {
                    "market_id": "sp500",
                    "is_admitted": True,
                    "epoch0": {
                        "ai_judgment": False,
                        "knob_apply": False,
                        "acted": True,
                        "holdings": 10,
                        "last_run_at": "2026-09-28T07:30:00+00:00",
                        "nav": 999.0,
                    },
                    "learning": {"current_phase": 1, "blockers": ["need marks"]},
                }
            ],
        },
    )
    write_json(
        data_dir / "pr_fix_occasions.json",
        {
            "updated_at": "2026-09-28T08:00:00+00:00",
            "occasions": [{"pr": 1}, {"pr": 2}],
            "common_issues": {
                "by_reason": [{"failure_reason": "merge conflict", "count": 2}],
            },
        },
    )
    board2 = build_human_tasks_board(data_dir=data_dir)
    for row in board2["tasks"]:
        if row["id"] not in targets:
            continue
        assert row["analysis"]["fingerprint"] == fps[row["id"]]
        assert row["sort_bucket"] == "acked"
        assert row["ack"]["acked"] is True
        assert row["ack"]["stale"] is False


def test_content_change_marks_ack_stale(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    write_json(
        data_dir / "ingest_deviations.json",
        {
            "updated_at": "2026-09-27T12:00:00+00:00",
            "open_items": [],
        },
    )
    board = build_human_tasks_board(data_dir=data_dir)
    hit = next(row for row in board["tasks"] if row["id"] == "adhoc-review-ingest-deviations")
    record_human_task_ack(
        data_dir,
        task_id="adhoc-review-ingest-deviations",
        decision="ack_observe",
        finding_fingerprint=hit["analysis"]["fingerprint"],
    )
    write_json(
        data_dir / "ingest_deviations.json",
        {
            "updated_at": "2026-09-27T12:00:00+00:00",
            "open_items": [
                {"id": "y1", "ticker": "BBB", "kind": "buy", "status": "open", "summary": "pin"}
            ],
        },
    )
    board2 = build_human_tasks_board(data_dir=data_dir)
    hit2 = next(row for row in board2["tasks"] if row["id"] == "adhoc-review-ingest-deviations")
    assert hit2["sort_bucket"] == "new_info"
    assert hit2["ack"]["stale"] is True


def test_board_sorts_new_info_before_acked(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    # Minimal analysis artifacts so fingerprints differ
    write_json(
        data_dir / "experiment_assessment.json",
        {
            "generated_at": "2026-09-26T12:00:00+00:00",
            "experiments": [{"experiment_id": "u4", "status": "recommend"}],
        },
    )
    write_json(
        data_dir / "engineering_tasks.json",
        {
            "updated_at": "2026-09-26T11:00:00+00:00",
            "tasks": [
                {
                    "id": "eng-old",
                    "status": "parked",
                    "title": "Old park",
                    "parked_at": "2026-09-01T00:00:00+00:00",
                }
            ],
            "traffic_control": {"pause_active": False},
        },
    )
    # Copy checklist path is default — board loads from repo checklist
    board = build_human_tasks_board(data_dir=data_dir)
    human = board["tasks"]
    assert human
    assert all(not row["automated"] for row in human)
    # Ack one task with matching fingerprint → goes to acked bucket
    target = next(row for row in human if row["id"] == "sunday-assessment-scoreboard")
    fp = target["analysis"]["fingerprint"]
    record_human_task_ack(
        data_dir,
        task_id="sunday-assessment-scoreboard",
        decision="ack_observe",
        finding_fingerprint=fp,
    )
    board2 = build_human_tasks_board(data_dir=data_dir)
    buckets = [row["sort_bucket"] for row in board2["tasks"]]
    assert "acked" in buckets
    acked_ids = [row["id"] for row in board2["tasks"] if row["sort_bucket"] == "acked"]
    assert (
        acked_ids[-1] == "sunday-assessment-scoreboard"
        or "sunday-assessment-scoreboard" in acked_ids
    )
    # Last group should be acked
    assert board2["tasks"][-1]["sort_bucket"] == "acked"

    # Stale fingerprint → new_info rises
    record_human_task_ack(
        data_dir,
        task_id="sunday-assessment-scoreboard",
        decision="ack_observe",
        finding_fingerprint="stale-old-fp",
    )
    board3 = build_human_tasks_board(data_dir=data_dir)
    promote = next(row for row in board3["tasks"] if row["id"] == "sunday-assessment-scoreboard")
    assert promote["sort_bucket"] == "new_info"
    assert board3["tasks"][0]["sort_bucket"] in {"new_info", "unacked"}
    assert promote["ack"]["stale"] is True


def test_approval_gates_cover_promotion_ids():
    assert "sunday-assessment-scoreboard" in APPROVAL_GATE_IDS
    assert "adhoc-live-capital-pack" in APPROVAL_GATE_IDS
    board = build_human_tasks_board(data_dir=Path("docs/data"))
    promote = next(row for row in board["tasks"] if row["id"] == "sunday-assessment-scoreboard")
    assert promote["approval_gate"] is True


def test_run_human_task_ack_rebinds_stale_ui_fingerprint(tmp_path: Path):
    """UI may send a lagging board fingerprint; rebind to live analysis so board is acked."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    write_json(
        data_dir / "analysis_review.json",
        {"generated_at": "2026-09-26T10:00:00+00:00", "summary": "ok"},
    )
    result = run_human_task_ack(
        data_dir,
        task_id="sunday-read-analysis-review",
        decision="ack_observe",
        finding_fingerprint="ui-lagging-fingerprint",
        source="test",
    )
    assert result["ok"] is True
    store = load_human_task_acks(data_dir)
    row = next(r for r in store["acks"] if r["task_id"] == "sunday-read-analysis-review")
    assert row["finding_fingerprint"] != "ui-lagging-fingerprint"
    board = build_human_tasks_board(data_dir=data_dir)
    hit = next(r for r in board["tasks"] if r["id"] == "sunday-read-analysis-review")
    assert hit["sort_bucket"] == "acked"
    assert hit["ack"]["stale"] is False
    assert result["counts"]["acked"] >= 1


def test_run_human_task_ack_batch_records_many_once(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    write_json(
        data_dir / "analysis_review.json",
        {"generated_at": "2026-09-26T10:00:00+00:00", "summary": "ok"},
    )
    write_json(
        data_dir / "project_traffic.json",
        {
            "generated_at": "2026-09-26T10:00:00+00:00",
            "common_issues": [{"failure_reason": "merge conflict", "count": 2}],
        },
    )
    result = run_human_task_ack_batch(
        data_dir,
        [
            {
                "command_id": "c1",
                "task_id": "sunday-read-analysis-review",
                "decision": "ack_observe",
            },
            {
                "command_id": "c2",
                "task_id": "monthly-horizon-scan",
                "decision": "ack_observe",
            },
            {"command_id": "c3", "task_id": "", "decision": "ack_observe"},
        ],
        source="test",
    )
    assert result["command_ids"] == ["c1", "c2"]
    assert len(result["acked"]) == 2
    assert result["errors"]
    store = load_human_task_acks(data_dir)
    ids = {row["task_id"] for row in store["acks"]}
    assert "sunday-read-analysis-review" in ids
    assert "monthly-horizon-scan" in ids
    board = build_human_tasks_board(data_dir=data_dir)
    for tid in ("sunday-read-analysis-review", "monthly-horizon-scan"):
        hit = next(r for r in board["tasks"] if r["id"] == tid)
        assert hit["ack"]["acked"] is True
        assert hit["sort_bucket"] == "acked"
    # Cap C hub must refresh so Daily open list drops the just-acked humans.
    hub_path = data_dir / "daily_focus.json"
    assert hub_path.exists()
    hub = json.loads(hub_path.read_text(encoding="utf-8"))
    open_human_refs = {
        str(t.get("task_ref") or "")
        for t in (hub.get("tasks") or [])
        if isinstance(t, dict) and t.get("source") == "human_tasks" and not t.get("closed")
    }
    assert "human:sunday-read-analysis-review" not in open_human_refs
    assert "human:monthly-horizon-scan" not in open_human_refs
    assert result.get("daily_focus_open_task_count") is not None


def test_euro_ingest_cron_reimport_is_automated():
    payload = load_human_tasks_checklist()
    tasks = [task for section in payload["sections"] for task in section["tasks"]]
    row = next(task for task in tasks if task["id"] == "adhoc-euro-ingest-cron-reimport")
    assert row["automated"] is True
    assert "import-ingest-crons" in row["summary"]


def test_checklist_human_count_matches_board():
    checklist = load_human_tasks_checklist()
    human_ids = {
        task["id"]
        for section in checklist["sections"]
        for task in section["tasks"]
        if not task.get("automated")
    }
    board = build_human_tasks_board(data_dir=Path("docs/data"))
    board_ids = {row["id"] for row in board["tasks"]}
    dormant = set(board.get("dormant_task_ids") or [])
    assert board_ids | dormant == human_ids
    assert not (board_ids & dormant)


def test_checklist_knob_priors_review_summary_mentions_ack_stop():
    payload = load_human_tasks_checklist()
    tasks = [task for section in payload["sections"] for task in section["tasks"]]
    row = next(task for task in tasks if task["id"] == KNOB_PRIORS_REVIEW_TASK_ID)
    assert "Acknowledge" in row["summary"] or "ack" in row["summary"].lower()
    assert "do not promote" in row["summary"].lower() or "Promotion is a separate" in row["summary"]


def test_experiment_assessment_gate_excludes_failed_and_acked_noise(tmp_path: Path):
    """Failed shadows + acked DCA + capacity ana-* are not blocking Sunday urgency."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    write_json(
        data_dir / "experiment_assessment.json",
        {
            "generated_at": "2026-09-28T08:00:00+00:00",
            "summary": {
                "recommend": 3,
                "fail": 2,
                "human_ack_pending": 1,
                "total": 5,
            },
            "experiments": [
                {
                    "experiment_id": "ai_judgment_calibrated",
                    "kind": "calibration_shadow",
                    "status": "fail",
                },
                {
                    "experiment_id": "ai_judgment_exclusion_u4",
                    "kind": "exclusion_shadow",
                    "status": "fail",
                },
                {
                    "experiment_id": "entry_dca_overlay",
                    "kind": "lifecycle_overlay",
                    "status": "recommend",
                    "human_ack_required": True,
                    "forward_evidence": {"leading_cadence": "dca_4x_weekly"},
                },
                {
                    "experiment_id": "ana-20260921-02",
                    "kind": "analysis_task",
                    "status": "recommend",
                    "area": "scoring",
                    "human_ack_required": True,
                },
                {
                    "experiment_id": "ana-20260921-04",
                    "kind": "analysis_task",
                    "status": "recommend",
                    "area": "paper_churn",
                    "human_ack_required": True,
                },
            ],
        },
    )
    record_ack(
        data_dir,
        experiment_id="entry_dca_overlay",
        decision="ack_observe",
        finding={"leading_cadence": "dca_4x_weekly"},
        note="already human_acked",
        source="test",
    )
    assessment = read_json(data_dir / "experiment_assessment.json")
    status = experiment_assessment_gate_status(
        assessment,
        experiment_acks=load_experiment_acks(data_dir),
    )
    assert status["ack_sufficient"] is True
    assert status["recommend_raw_count"] == 3
    assert len(status["recommend_blocking"]) == 0
    assert len(status["failed_shadows"]) == 2
    assert [r["experiment_id"] for r in status["recommend_acked"]] == ["entry_dca_overlay"]
    assert {r["experiment_id"] for r in status["recommend_capacity"]} == {
        "ana-20260921-02",
        "ana-20260921-04",
    }

    board = write_human_tasks_board(data_dir=data_dir)
    hit = next(row for row in board["tasks"] if row["id"] == SHADOW_ENDURANCE_TASK_ID)
    assert hit["ack_sufficient"] is True
    assert hit["auto_ackable"] is True
    assert hit["sort_bucket"] == "acked"
    assert hit["ack"]["acked"] is True
    assert hit["ack"]["stale"] is False
    assert "0 blocking" in hit["analysis"]["headline"]
    assert "4 recommend" not in hit["analysis"]["headline"]
    # Idempotent auto-ack
    again = apply_experiment_assessment_observe_auto_ack(data_dir)
    assert again is None


def test_experiment_assessment_gate_blocking_recommend_stays_open(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    write_json(
        data_dir / "experiment_assessment.json",
        {
            "generated_at": "2026-09-28T08:00:00+00:00",
            "experiments": [
                {
                    "experiment_id": "graduated_allocation",
                    "kind": "experimental_paper_track",
                    "status": "recommend",
                    "human_ack_required": True,
                }
            ],
        },
    )
    status = experiment_assessment_gate_status(read_json(data_dir / "experiment_assessment.json"))
    assert status["ack_sufficient"] is False
    assert [r["experiment_id"] for r in status["recommend_blocking"]] == ["graduated_allocation"]
    board = write_human_tasks_board(data_dir=data_dir)
    hit = next(row for row in board["tasks"] if row["id"] == SHADOW_ENDURANCE_TASK_ID)
    assert hit["sort_bucket"] == "unacked"
    assert hit["ack_sufficient"] is False
    assert "1 blocking" in hit["analysis"]["headline"]


def test_parked_backlog_ack_sufficient_when_quiet():
    status = parked_backlog_ack_sufficient(
        {
            "queue_clearing": {"attention_parked_count": 0, "pause_active": False},
            "tasks": [],
        }
    )
    assert status["ack_sufficient"] is True
    assert status["reason"] == "quiet_zero_attention_no_pause"
    assert status["attention_parked_count"] == 0
    assert status["pause_active"] is False


def test_parked_backlog_ack_not_sufficient_when_pause_or_attention():
    paused = parked_backlog_ack_sufficient(
        {
            "queue_clearing": {"attention_parked_count": 0, "pause_active": True},
            "tasks": [],
        }
    )
    assert paused["ack_sufficient"] is False
    assert paused["reason"] == "queue_clearing_pause_active"
    attention = parked_backlog_ack_sufficient(
        {
            "queue_clearing": {"attention_parked_count": 3, "pause_active": False},
            "tasks": [
                {"id": "eng-1", "status": "parked", "park_kind": "attention"},
                {"id": "eng-2", "status": "parked", "park_kind": "attention"},
                {"id": "eng-3", "status": "parked", "park_kind": "attention"},
            ],
        }
    )
    assert attention["ack_sufficient"] is False
    assert attention["reason"] == "attention_parked_remaining"
    assert attention["attention_parked_count"] == 3


def test_write_board_auto_acks_quiet_parked_backlog(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    write_json(
        data_dir / "engineering_tasks.json",
        {
            "updated_at": "2026-09-30T13:18:00+00:00",
            "queue_clearing": {
                "attention_parked_count": 0,
                "pause_active": False,
                "evaluated_at": "2026-09-30T13:18:00+00:00",
            },
            "traffic_control": {"pause_active": False},
            "tasks": [{"id": "eng-merged", "status": "merged"}],
        },
    )
    board = write_human_tasks_board(data_dir=data_dir)
    hit = next(row for row in board["tasks"] if row["id"] == PARKED_BACKLOG_CLEAR_TASK_ID)
    assert hit["auto_ackable"] is True
    assert hit["ack_sufficient"] is True
    assert hit["sort_bucket"] == "acked"
    assert hit["ack"]["decision"] == "ack_observe"
    assert hit["ack"]["stale"] is False
    assert "quiet" in hit["analysis"]["headline"]
    store = load_human_task_acks(data_dir)
    row = next(r for r in store["acks"] if r["task_id"] == PARKED_BACKLOG_CLEAR_TASK_ID)
    assert row["decision"] == "ack_observe"
    assert row["source"] == "board_auto_quiet_parked_backlog"
    assert row["acked_by"] == "system"
    assert apply_parked_backlog_observe_auto_ack(data_dir) is None


def test_parked_backlog_auto_ack_skips_when_not_quiet(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    write_json(
        data_dir / "engineering_tasks.json",
        {
            "updated_at": "2026-09-30T13:18:00+00:00",
            "queue_clearing": {
                "attention_parked_count": 8,
                "pause_active": True,
                "evaluated_at": "2026-09-30T13:18:00+00:00",
            },
            "tasks": [
                {
                    "id": f"eng-park-{i}",
                    "status": "parked",
                    "park_kind": "attention",
                    "title": f"park {i}",
                }
                for i in range(8)
            ],
        },
    )
    assert apply_parked_backlog_observe_auto_ack(data_dir) is None
    board = write_human_tasks_board(data_dir=data_dir)
    hit = next(row for row in board["tasks"] if row["id"] == PARKED_BACKLOG_CLEAR_TASK_ID)
    assert hit["auto_ackable"] is False
    assert hit["sort_bucket"] == "unacked"
    assert hit["ack_sufficient"] is False


def test_assessment_scoreboard_card_reads_scoreboard(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    write_json(
        data_dir / "assessment_scoreboard.json",
        {
            "generated_at": "2026-10-06T12:00:00+00:00",
            "primary_track": "ai_judgment_fair",
            "control_track": "buy_tier_level",
            "headline": "ai_judgment_fair: total return +1.0% vs FTAL.L +2.0%",
            "tracks": [
                {
                    "track_id": "ai_judgment_fair",
                    "role": "primary",
                    "statistics": {"status": "ok", "verdict": "indistinguishable_from_noise"},
                    "ai_gate": {"binds": False},
                }
            ],
            "primary_vs_control": {"control": "buy_tier_level", "difference": -0.01},
            "twins": [
                {
                    "track_id": "ai_judgment_hold5_fair",
                    "status": "ok",
                    "difference": 0.002,
                    "common_days": 5,
                    "parent_knobs_changed": ["min_conviction"],
                }
            ],
            "policy_changes": [
                {"id": "significance_gate_v1", "effective_at": "2026-10-06T15:24:00+00:00"}
            ],
        },
    )
    board = build_human_tasks_board(data_dir=data_dir)
    card = next(row for row in board["tasks"] if row["id"] == "sunday-assessment-scoreboard")
    analysis = card["analysis"]
    assert card["approval_gate"] is True
    assert analysis["headline"] == "Assessment scoreboard · primary indistinguishable_from_noise"
    text = " ".join(analysis["bullets"])
    assert "CONFOUNDED" in text
    assert "significance_gate_v1 (2026-10-06)" in text


def test_finding_gated_tasks_dormant_when_quiet(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    write_json(data_dir / "ops_status.json", {"findings": [], "run_at": "2026-09-28T00:00:00Z"})
    write_json(
        data_dir / "strategy_book_proof_board.json",
        {"all_bars_met": False, "forward": {"all_bars_met": False}},
    )
    write_json(data_dir / "ingest_post_run_review.json", {"authorisation": []})
    board = build_human_tasks_board(data_dir=data_dir)
    dormant = set(board.get("dormant_task_ids") or [])
    assert "adhoc-cold-store-retention" in dormant
    assert "weekday-ingest-post-run-authorise" in dormant
    assert "adhoc-strategy-book-step-5-5-decision" in dormant


def test_lifecycle_queue_auto_ack_when_empty(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    write_json(
        data_dir / "post_sale_review_queue.json",
        {"generated_at": "2026-09-28T08:00:00Z", "active_count": 0},
    )
    board = write_human_tasks_board(data_dir=data_dir)
    card = next(row for row in board["tasks"] if row["id"] == "sunday-post-sale-reviews")
    assert card["auto_ackable"] is True
    assert card["sort_bucket"] == "acked"


def test_retired_sunday_cards_are_gone():
    ids = {
        task["id"]
        for section in load_human_tasks_checklist().get("sections") or []
        for task in section.get("tasks") or []
    }
    assert "sunday-assessment-scoreboard" in ids
    for retired in (
        "sunday-shadow-vs-primary",
        "sunday-promote-knobs-gate",
        "sunday-fair-cost-promotion-gate",
        "sunday-suite-b-fair-lab",
        "sunday-spawn-fair-twins",
        "sunday-exclusion-shadow-spawn",
        "sunday-shard-epoch0-watch",
        "sunday-triage-plr-director-tasks",
        "monthly-pr-fix-common-issues",
        "monthly-calibrate-token-usage",
        "quarterly-deferred-review",
    ):
        assert retired not in ids
        assert retired not in APPROVAL_GATE_IDS
