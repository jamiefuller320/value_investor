"""Daily ingest last-run review: existing heals only, authorisation for the rest."""

from __future__ import annotations

import inspect
import json
from pathlib import Path

from value_investor.daily_hub_attention import _PUSH_FINDING_MAP
from value_investor.ingest_post_run_review import (
    AUTHORISATION_TITLE,
    CHECKLIST_TASK_ID,
    DOES_NOT,
    REVIEW_TITLE,
    SAFE_HEAL_TITLE,
    apply_pending_safe_heals,
    findings_for_review,
    review_ingest_last_runs,
)
from value_investor.ops_monitor import (
    OpsFinding,
    apply_auto_fixes,
    check_ingest_post_run_review,
    collect_ops_findings,
)
from value_investor.ops_monitor_cli import main as ops_monitor_main

POLICY = {
    "focus_market": "euro_depth",
    "ingest_parallel_sprint": ["sp500"],
    "ingest_parallel_sprint_2": ["asx200"],
    "market_queue": ["dax"],
    "ingest_parity_markets": ["dax"],
}


def _write(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _layout(tmp_path: Path) -> dict[str, Path]:
    library = tmp_path / "library"
    _write(
        library / "maintenance_slot_cursor.json",
        {"selected": ["dax"], "last_head": "dax"},
    )
    _write(
        library / "markets" / "sp500" / "ingest_summary.json",
        {
            "run_at": "2026-11-28T08:00:00+00:00",
            "market_id": "sp500",
            "improved": ["AAA"],
            "runtime_cutoff": False,
            "stalled": False,
            "targets": ["AAA"],
        },
    )
    _write(
        library / "markets" / "asx200" / "ingest_summary.json",
        {
            "run_at": "2026-11-28T09:00:00+00:00",
            "market_id": "asx200",
            "improved": [],
            "runtime_cutoff": True,
            "stalled": False,
            "targets": ["BBB"],
        },
    )
    _write(
        library / "markets" / "euro_depth" / "ingest_summary.json",
        {
            "run_at": "2026-11-28T07:30:00+00:00",
            "market_id": "euro_depth",
            "improved": ["CCC"],
            "stalled": False,
        },
    )
    _write(
        library / "markets" / "dax" / "ingest_summary.json",
        {
            "run_at": "2026-11-28T12:00:00+00:00",
            "market_id": "dax",
            "maintenance_mode": True,
            "improved": ["DDD"],
            "stalled": False,
        },
    )
    _write(
        library / "catalogue_explorer.json",
        {
            "schema_version": 1,
            "updated_at": "2026-11-28T10:00:00+00:00",
            "completed": ["X"],
            "runs": [],
            "last": {"t212_ticker": "X_US_EQ", "outcome": "screened", "seconds": 3},
        },
    )
    health = tmp_path / "ingest_health_log.json"
    _write(
        health,
        {
            "entries": [
                {
                    "run_at": "2026-11-27T07:00:00+00:00",
                    "health_before": {"zero_body_buy_tier": 2},
                    "health_after": {"zero_body_buy_tier": 1},
                    "runtime_cutoff": False,
                    "targets_deferred": 0,
                },
                {
                    "run_at": "2026-11-28T07:00:00+00:00",
                    "health_before": {"zero_body_buy_tier": 1},
                    "health_after": {"zero_body_buy_tier": 1},
                    "runtime_cutoff": True,
                    "targets_deferred": 4,
                    "source": "weekday_ingest_loop",
                },
            ]
        },
    )
    tasks = tmp_path / "engineering_tasks.json"
    _write(tasks, {"tasks": []})
    rememo = tmp_path / "rememo.json"
    admitted = tmp_path / "admitted.json"
    _write(
        rememo,
        {
            "run_at": "2026-11-28T08:00:00+00:00",
            "rememoed": ["AAA"],
            "reasons": {"AAA": "ingest_improved_bodies"},
        },
    )
    _write(admitted, {"run_at": "2026-11-28T08:00:00+00:00", "rememoed": [], "markets": {}})
    return {
        "library": library,
        "health": health,
        "tasks": tasks,
        "rememo": rememo,
        "admitted": admitted,
    }


def _review(paths: dict[str, Path]):
    return review_ingest_last_runs(
        library_root=paths["library"],
        policy=POLICY,
        health_log_path=paths["health"],
        tasks_path=paths["tasks"],
        weekday_rememo_path=paths["rememo"],
        admitted_rememo_path=paths["admitted"],
    )


def test_quiet_review_names_every_stream_and_refuses_the_closed_list(tmp_path: Path) -> None:
    report = _review(_layout(tmp_path))
    ids = [row["id"] for row in report["streams"]]
    assert ids == [
        "catalogue_walker",
        "deepen_slot_1",
        "deepen_slot_2",
        "ftse_ingest_loop",
        "seated_maintenance",
    ]
    assert report["head_claim"]["market_id"] == "euro_depth"
    assert "runtime cutoff left with the next slot" in report["streams"][2]["detail"]
    assert report["pending_heals"] == []
    assert report["authorisation"] == []
    for item in DOES_NOT:
        assert item in report["does_not"]
    findings = findings_for_review(report)
    assert [row["title"] for row in findings] == [REVIEW_TITLE]
    assert findings[0]["auto_fixable"] is False


def test_empty_slot_lists_still_review_the_shared_seated_walk(tmp_path: Path) -> None:
    paths = _layout(tmp_path)
    _write(
        paths["library"] / "ingest_slot_rotation.json",
        {"last_completed": "omxs30", "updated_at": "2026-11-28T11:00:00+00:00"},
    )
    _write(
        paths["library"] / "markets" / "omxs30" / "ingest_summary.json",
        {
            "run_at": "2026-11-28T11:00:00+00:00",
            "market_id": "omxs30",
            "improved": [],
            "stalled": False,
            "visited_markets": ["brand_new_market"],
        },
    )
    policy = {
        "focus_market": "euro_depth",
        "ingest_parallel_sprint": [],
        "ingest_parallel_sprint_2": [],
        "ingest_parity_markets": ["omxs30"],
        "market_queue": ["dax"],
    }
    report = review_ingest_last_runs(
        library_root=paths["library"],
        policy=policy,
        health_log_path=paths["health"],
        tasks_path=paths["tasks"],
        weekday_rememo_path=paths["rememo"],
        admitted_rememo_path=paths["admitted"],
    )
    for stream_id in ("deepen_slot_1", "deepen_slot_2"):
        detail = next(row["detail"] for row in report["streams"] if row["id"] == stream_id)
        assert "no pinned market" in detail
        assert "omxs30" in detail
    assert "omxs30" in report["seated_walk"]["books"]
    assert any(row["kind"] == "new_market_sprint" for row in report["authorisation"])
    assert report["pending_heals"] == []


def test_runtime_cutoff_does_not_become_a_task_or_an_authorisation(tmp_path: Path) -> None:
    report = _review(_layout(tmp_path))
    assert "targets_deferred" not in json.dumps(report["pending_heals"])
    assert report["authorisation"] == []
    detail = next(row["detail"] for row in report["streams"] if row["id"] == "ftse_ingest_loop")
    assert "runtime cutoff left with the next slot" in detail


def test_corrupt_health_log_is_the_existing_repair(tmp_path: Path) -> None:
    paths = _layout(tmp_path)
    paths["health"].write_text("{not json", encoding="utf-8")
    report = _review(paths)
    assert [row["kind"] for row in report["pending_heals"]] == ["repair_health_log"]
    result = apply_pending_safe_heals(
        library_root=paths["library"],
        policy=POLICY,
        health_log_path=paths["health"],
        tasks_path=paths["tasks"],
        weekday_rememo_path=paths["rememo"],
        admitted_rememo_path=paths["admitted"],
        report=report,
    )
    assert result["cleared"] is True
    restored = json.loads(paths["health"].read_text(encoding="utf-8"))
    assert isinstance(restored["entries"], list)
    assert list(paths["health"].parent.glob("ingest_health_log.corrupt.*.json"))
    assert result["authorisation"] == []


def test_stalled_ftse_queues_one_existing_micro_compile(tmp_path: Path, monkeypatch) -> None:
    paths = _layout(tmp_path)
    _write(
        paths["health"],
        {
            "entries": [
                {
                    "health_before": {"zero_body_buy_tier": 4},
                    "health_after": {"zero_body_buy_tier": 4},
                },
                {
                    "health_before": {"zero_body_buy_tier": 4},
                    "health_after": {"zero_body_buy_tier": 4},
                },
            ]
        },
    )
    calls: list[str] = []

    def _fake_compile(**kwargs):
        calls.append("ftse")
        assert kwargs["tasks_path"] == paths["tasks"]
        return {"compiled_count": 1, "task_ids": ["eng-test"], "reason": "queued"}

    monkeypatch.setattr(
        "value_investor.ingest_post_run_review.compile_ingest_engineering_tasks_micro",
        _fake_compile,
    )
    monkeypatch.setattr(
        "value_investor.ingest_post_run_review.compile_library_ingest_engineering_tasks_micro",
        lambda **_kwargs: (_ for _ in ()).throw(AssertionError("library compile")),
    )
    report = _review(paths)
    assert [row["kind"] for row in report["pending_heals"]] == ["micro_compile_ftse"]
    result = apply_pending_safe_heals(
        library_root=paths["library"],
        policy=POLICY,
        health_log_path=paths["health"],
        tasks_path=paths["tasks"],
        weekday_rememo_path=paths["rememo"],
        admitted_rememo_path=paths["admitted"],
        report=report,
    )
    assert calls == ["ftse"]
    assert result["cleared"] is True
    assert result["applied"][0]["task_ids"] == ["eng-test"]


def test_open_ingest_task_blocks_a_second_compile(tmp_path: Path, monkeypatch) -> None:
    paths = _layout(tmp_path)
    _write(
        paths["health"],
        {
            "entries": [
                {
                    "health_before": {"zero_body_buy_tier": 4},
                    "health_after": {"zero_body_buy_tier": 4},
                },
                {
                    "health_before": {"zero_body_buy_tier": 4},
                    "health_after": {"zero_body_buy_tier": 4},
                },
            ]
        },
    )
    _write(
        paths["tasks"],
        {
            "tasks": [
                {
                    "id": "eng-open",
                    "area": "ingest",
                    "status": "open",
                    "source": "weekday_ingest_loop",
                }
            ]
        },
    )
    monkeypatch.setattr(
        "value_investor.ingest_post_run_review.compile_ingest_engineering_tasks_micro",
        lambda **_kwargs: (_ for _ in ()).throw(AssertionError("compile")),
    )
    report = _review(paths)
    assert report["pending_heals"] == []
    assert any("already has an open ingest task" in note for note in report["lane_notes"])


def test_library_stall_uses_one_library_micro_compile(tmp_path: Path, monkeypatch) -> None:
    paths = _layout(tmp_path)
    summary = json.loads(
        (paths["library"] / "markets" / "sp500" / "ingest_summary.json").read_text(encoding="utf-8")
    )
    summary["stalled"] = True
    summary["health_after"] = {"zero_body_buy_tier": 2, "unmeasured_buy_tier": 1}
    _write(paths["library"] / "markets" / "sp500" / "ingest_summary.json", summary)
    seen: dict[str, object] = {}

    def _fake_library(**kwargs):
        seen.update(kwargs)
        return {"compiled_count": 1, "task_ids": ["eng-lib"], "reason": "queued"}

    monkeypatch.setattr(
        "value_investor.ingest_post_run_review.compile_library_ingest_engineering_tasks_micro",
        _fake_library,
    )
    report = _review(paths)
    assert [row["kind"] for row in report["pending_heals"]] == ["micro_compile_library"]
    result = apply_pending_safe_heals(
        library_root=paths["library"],
        policy=POLICY,
        health_log_path=paths["health"],
        tasks_path=paths["tasks"],
        weekday_rememo_path=paths["rememo"],
        admitted_rememo_path=paths["admitted"],
        report=report,
    )
    assert seen["market_id"] == "sp500"
    assert result["applied"][0]["compiled_count"] == 1


def test_out_of_remit_is_observe_only_and_not_applied(tmp_path: Path, monkeypatch) -> None:
    paths = _layout(tmp_path)
    summary = json.loads(
        (paths["library"] / "markets" / "asx200" / "ingest_summary.json").read_text(
            encoding="utf-8"
        )
    )
    summary["visited_markets"] = ["brand_new_market"]
    summary["thin_memo_counted_as_coverage"] = True
    summary["off_buy_tier_zero_filing"] = ["ZZ.L"]
    _write(paths["library"] / "markets" / "asx200" / "ingest_summary.json", summary)
    _write(
        paths["library"] / "catalogue_explorer.json",
        {
            "last": {"t212_ticker": "X", "pipeline": "generic_buy_tier"},
            "runs": [],
        },
    )
    _write(
        paths["rememo"],
        {
            "rememoed": ["A", "B", "C", "D"],
            "reasons": {"A": "widen_everything"},
        },
    )
    monkeypatch.setattr(
        "value_investor.ingest_post_run_review.compile_ingest_engineering_tasks_micro",
        lambda **_kwargs: (_ for _ in ()).throw(AssertionError("compile")),
    )
    monkeypatch.setattr(
        "value_investor.ingest_post_run_review.compile_library_ingest_engineering_tasks_micro",
        lambda **_kwargs: (_ for _ in ()).throw(AssertionError("library")),
    )
    monkeypatch.setattr(
        "value_investor.ingest_post_run_review.repair_corrupt_ftse_health_log",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("repair")),
    )
    report = _review(paths)
    kinds = {row["kind"] for row in report["authorisation"]}
    assert kinds == {
        "rememo_widening",
        "new_market_sprint",
        "generic_buy_tier_pipeline",
        "thin_memo",
        "n138_off_buy_tier",
    }
    result = apply_pending_safe_heals(
        library_root=paths["library"],
        policy=POLICY,
        health_log_path=paths["health"],
        tasks_path=paths["tasks"],
        weekday_rememo_path=paths["rememo"],
        admitted_rememo_path=paths["admitted"],
        report=report,
    )
    assert result["applied"] == []
    assert result["authorisation"]
    findings = findings_for_review(report)
    auth = next(row for row in findings if row["title"] == AUTHORISATION_TITLE)
    assert auth["auto_fixable"] is False
    assert auth["severity"] == "warn"
    assert CHECKLIST_TASK_ID in auth["summary"]
    assert not any(row["title"] == SAFE_HEAL_TITLE for row in findings)


def test_check_persists_store_and_ops_monitor_applies_the_heal(tmp_path: Path, monkeypatch) -> None:
    paths = _layout(tmp_path)
    paths["health"].write_text("{not json", encoding="utf-8")
    store = tmp_path / "ingest_post_run_review.json"
    findings = check_ingest_post_run_review(
        library_root=paths["library"],
        policy=POLICY,
        health_log_path=paths["health"],
        tasks_path=paths["tasks"],
        weekday_rememo_path=paths["rememo"],
        admitted_rememo_path=paths["admitted"],
        store_path=store,
    )
    assert store.is_file()
    titles = {row.title for row in findings}
    assert REVIEW_TITLE in titles
    assert SAFE_HEAL_TITLE in titles
    heal = next(row for row in findings if row.title == SAFE_HEAL_TITLE)
    assert heal.auto_fixable is True

    def _fake(**_kwargs):
        return {
            "cleared": True,
            "detail": "normalized corrupt health log",
            "applied": [{"kind": "repair_health_log"}],
            "authorisation": [],
            "does_not": list(DOES_NOT),
        }

    monkeypatch.setattr(
        "value_investor.ingest_post_run_review.apply_pending_safe_heals",
        _fake,
    )
    copied = [OpsFinding(**row.to_dict()) for row in findings]
    fixed = apply_auto_fixes(
        copied,
        tasks_path=paths["tasks"],
        health_log_path=paths["health"],
        apply=True,
    )
    assert any(row["action"] == "ingest_post_run_safe_heal" for row in fixed)
    assert next(row for row in copied if row.title == SAFE_HEAL_TITLE).fixed is True


def test_collect_wires_the_check_and_hub_maps_authorisation() -> None:
    source = inspect.getsource(collect_ops_findings)
    assert "check_ingest_post_run_review" in source
    assert any(
        row[0] == AUTHORISATION_TITLE and row[1] == CHECKLIST_TASK_ID for row in _PUSH_FINDING_MAP
    )


def test_cli_drill_down_does_not_apply_without_the_flag(tmp_path: Path, capsys) -> None:
    paths = _layout(tmp_path)
    paths["health"].write_text("{not json", encoding="utf-8")
    code = ops_monitor_main(
        [
            "ingest-post-run-review",
            "--json",
            "--library-root",
            str(paths["library"]),
            "--health-log-path",
            str(paths["health"]),
            "--tasks-path",
            str(paths["tasks"]),
        ]
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["pending_heals"][0]["kind"] == "repair_health_log"
    assert paths["health"].read_text(encoding="utf-8").startswith("{not")


def test_commit_script_keeps_the_review_store() -> None:
    text = Path("scripts/gha_commit_ops_monitor.sh").read_text(encoding="utf-8")
    assert "docs/data/ingest_post_run_review.json" in text


def test_checklist_registers_the_authorisation_gate() -> None:
    from value_investor.human_tasks_checklist import load_human_tasks_checklist

    payload = load_human_tasks_checklist()
    tasks = [task for section in payload["sections"] for task in section["tasks"]]
    row = next(task for task in tasks if task["id"] == CHECKLIST_TASK_ID)
    assert row["automated"] is False
    assert row["doc_anchor"] == "ingest-post-run-review"
    assert "N280" in row["summary"]
    assert "N138" in row["summary"]
    markdown = Path("docs/ops/human-tasks-checklist.md").read_text(encoding="utf-8")
    assert "Authorise ingest review items outside the safe lanes" in markdown
    assert "ops-monitor.md#ingest-post-run-review" in markdown
