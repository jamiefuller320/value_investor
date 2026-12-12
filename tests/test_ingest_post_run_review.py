"""Daily ingest last-run review: existing heals only, authorisation for the rest."""

from __future__ import annotations

import inspect
import json
from pathlib import Path

from value_investor.daily_hub_attention import _PUSH_FINDING_MAP
from value_investor.ingest_post_run_review import (
    ADMITTED_BODY_LAG_REMEMO_CAP,
    AUTHORISATION_TITLE,
    CHECKLIST_TASK_ID,
    DEFAULT_AUTHORISATIONS_PATH,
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
    assert "James Fuller" in row["summary"]
    assert "WDS.AX" in row["summary"]
    assert "memo_recent" in row["summary"]
    assert "restored to 3" in row["summary"]
    assert "2026-12-08" in row["summary"]
    monthly = next(
        task for task in tasks if task["id"] == "monthly-strategy-book-memo-spend-review"
    )
    assert "restored the admitted body-lag rememo cap of 3" in monthly["summary"]
    assert "2026-12-08" in monthly["summary"]
    assert "memo_recent" in monthly["summary"]
    assert "N138" in monthly["summary"]
    markdown = Path("docs/ops/human-tasks-checklist.md").read_text(encoding="utf-8")
    assert "Authorise ingest review items outside the safe lanes" in markdown
    assert "ops-monitor.md#ingest-post-run-review" in markdown
    assert "James Fuller" in markdown
    assert "WDS.AX" in markdown
    assert "N138" in markdown
    assert "restored the admitted body-lag rememo cap of 3" in markdown


_HISTORICAL_GRADES = {
    "asx200:WDS.AX": ("strong_grade_large_body_lag_57", "162/162"),
    "tsx60:OTEX.TO": ("stale_adequate_grade_zero_body_catchup_12", "12/12"),
    "ftse_mib:TIT.MI": ("stale_adequate_grade_zero_body_catchup_2", "2/2"),
    "sti:5E2.SI": ("stale_adequate_grade_zero_body_catchup_2", "2/3"),
    "sti:A17U.SI": ("stale_adequate_grade_zero_body_catchup_7", "7/7"),
}


def _admitted_payload(grades: dict[str, tuple[str, str]], *, cap: int = 3) -> dict:
    markets: dict[str, dict] = {}
    names = list(grades)
    for name, (reason, bodies) in grades.items():
        market, ticker = name.split(":", 1)
        row = markets.setdefault(
            market,
            {
                "action": "maintain",
                "effective_cap": cap,
                "selected": [],
                "grades_after": {},
            },
        )
        row["selected"].append(ticker)
        row["grades_after"][ticker] = {
            "grade": "strong",
            "bodies": bodies,
            "reason": reason,
            "action": "created",
        }
    return {
        "run_at": "2026-11-30T01:36:44.169423+00:00",
        "dry_run": False,
        "markets": markets,
        "selected": names,
        "rememoed": names,
    }


def _review_admitted(tmp_path: Path, payload: dict, *, authorisations: Path | None):
    paths = _layout(tmp_path)
    _write(paths["admitted"], payload)
    return review_ingest_last_runs(
        library_root=paths["library"],
        policy=POLICY,
        health_log_path=paths["health"],
        tasks_path=paths["tasks"],
        weekday_rememo_path=paths["rememo"],
        admitted_rememo_path=paths["admitted"],
        authorisations_path=authorisations,
    )


_WITHIN_CAP_GRADES = {
    "asx200:WDS.AX": _HISTORICAL_GRADES["asx200:WDS.AX"],
    "sti:5E2.SI": _HISTORICAL_GRADES["sti:5E2.SI"],
    "sti:A17U.SI": _HISTORICAL_GRADES["sti:A17U.SI"],
}


def _grades_over_cap() -> dict[str, tuple[str, str]]:
    """Eleven names, well above the cross-market cap of 3."""
    grades = dict(_HISTORICAL_GRADES)
    for index in range(6):
        grades[f"m{index}:T{index}.XX"] = ("strong_grade_large_body_lag_12", "12/12")
    return grades


def test_three_name_batch_is_within_the_cap(tmp_path: Path) -> None:
    assert ADMITTED_BODY_LAG_REMEMO_CAP == 3
    report = _review_admitted(
        tmp_path,
        _admitted_payload(_WITHIN_CAP_GRADES),
        authorisations=DEFAULT_AUTHORISATIONS_PATH,
    )
    assert report["authorisation"] == []
    assert report["authorised"] == []
    findings = findings_for_review(report)
    assert [row["title"] for row in findings] == [REVIEW_TITLE]
    assert "Authorisation items: 0." in findings[0]["summary"]


def test_historical_five_name_batch_is_accepted_by_the_standing_authorisation(
    tmp_path: Path,
) -> None:
    report = _review_admitted(
        tmp_path,
        _admitted_payload(_HISTORICAL_GRADES),
        authorisations=DEFAULT_AUTHORISATIONS_PATH,
    )
    assert report["authorisation"] == []
    assert report["authorised"][0]["names"] == list(_HISTORICAL_GRADES)
    findings = findings_for_review(report)
    assert [row["title"] for row in findings] == [REVIEW_TITLE]
    assert "Authorisation items: 0." in findings[0]["summary"]


def test_standing_authorisation_accepts_a_batch_above_the_cap(
    tmp_path: Path,
) -> None:
    grades = _grades_over_cap()
    report = _review_admitted(
        tmp_path,
        _admitted_payload(grades),
        authorisations=DEFAULT_AUTHORISATIONS_PATH,
    )
    assert report["authorisation"] == []
    assert report["authorised"][0]["apply"] == "already_rememoed"
    assert report["authorised"][0]["names"] == list(grades)
    assert report["authorised"][0]["authorisation_id"] == "auth-20261130-admitted-rememo"
    findings = findings_for_review(report)
    assert [row["title"] for row in findings] == [REVIEW_TITLE]
    assert "Authorisation items: 0." in findings[0]["summary"]


def test_mixed_batch_above_the_cap_keeps_only_body_lag(tmp_path: Path) -> None:
    """Above 3, body-lag names are covered and the others stay for a person."""
    grades = {
        "asx200:WDS.AX": ("strong_grade_large_body_lag_58", "163/163"),
        "aex:RAND.AS": ("stale_missing_grade_memo_penetration_10_of_59", "4/4"),
        "euro_depth:UNA.AS": ("stale_adequate_grade_memo_penetration_1_of_4", "2/5"),
        "tsx60:OTEX.TO": ("stale_adequate_grade_zero_body_catchup_12", "12/12"),
        "dax:HEI.DE": ("stale_missing_grade_memo_penetration_9_of_25", "3/3"),
        "aim:POLR.L": ("stale_adequate_grade_memo_penetration_40_of_50", "53/53"),
        "sti:A17U.SI": ("stale_adequate_grade_zero_body_catchup_7", "7/7"),
    }
    for index in range(4):
        grades[f"m{index}:T{index}.XX"] = ("strong_grade_large_body_lag_12", "12/12")
    report = _review_admitted(
        tmp_path,
        _admitted_payload(grades),
        authorisations=DEFAULT_AUTHORISATIONS_PATH,
    )
    assert report["authorised"][0]["apply"] == "already_rememoed"
    assert report["authorised"][0]["names"] == [
        "asx200:WDS.AX",
        "tsx60:OTEX.TO",
        "sti:A17U.SI",
        "m0:T0.XX",
        "m1:T1.XX",
        "m2:T2.XX",
        "m3:T3.XX",
    ]
    left = next(row for row in report["authorisation"] if "left unauthorised" in row["detail"])
    assert "aex:RAND.AS" in left["detail"]
    assert "euro_depth:UNA.AS" in left["detail"]
    assert "dax:HEI.DE" in left["detail"]
    assert "aim:POLR.L" in left["detail"]
    assert "WDS.AX" not in left["detail"]
    assert "above the cap of" not in left["detail"]


def test_batch_outside_body_lag_stays_unauthorised(tmp_path: Path) -> None:
    grades = {
        f"m{index}:T{index}.XX": ("stale_adequate_grade_memo_penetration_1_of_4", "2/2")
        for index in range(11)
    }
    report = _review_admitted(
        tmp_path,
        _admitted_payload(grades),
        authorisations=DEFAULT_AUTHORISATIONS_PATH,
    )
    assert report["authorised"] == []
    assert any("above the cap of 3" in row["detail"] for row in report["authorisation"])


def test_same_batch_still_asks_without_the_authorisation(tmp_path: Path) -> None:
    report = _review_admitted(
        tmp_path,
        _admitted_payload(_grades_over_cap()),
        authorisations=tmp_path / "missing.json",
    )
    assert report["authorised"] == []
    assert any(
        row["stream"] == "admitted_rememo" and "above the cap of 3" in row["detail"]
        for row in report["authorisation"]
    )
    titles = {row["title"] for row in findings_for_review(report)}
    assert AUTHORISATION_TITLE in titles


def test_dec1_eight_name_pass_covers_only_body_lag_names(tmp_path: Path) -> None:
    """The 1 Dec pass was 8 names; above the cap of 3 only body-lag names are covered."""
    payload = _admitted_payload(
        {
            "asx200:WDS.AX": ("strong_grade_large_body_lag_58", "163/163"),
            "euro_depth:UNA.AS": ("stale_adequate_grade_memo_penetration_1_of_4", "2/5"),
            "tsx60:OTEX.TO": ("stale_adequate_grade_zero_body_catchup_12", "12/12"),
            "dax:HEI.DE": ("stale_missing_grade_memo_penetration_9_of_25", "3/3"),
            "aim:POLR.L": ("stale_adequate_grade_memo_penetration_40_of_50", "53/53"),
            "aex:RAND.AS": ("stale_missing_grade_memo_penetration_10_of_59", "4/4"),
            "sti:A17U.SI": ("stale_adequate_grade_zero_body_catchup_7", "7/7"),
            "euro_depth:RAND.AS": ("stale_missing_grade_memo_penetration_10_of_59", "4/4"),
        }
    )
    payload["rememoed"] = [
        "asx200:WDS.AX",
        "aex:RAND.AS",
        "euro_depth:UNA.AS",
        "tsx60:OTEX.TO",
        "dax:HEI.DE",
        "aim:POLR.L",
        "aex:RAND.AS",
        "sti:A17U.SI",
    ]
    report = _review_admitted(
        tmp_path,
        payload,
        authorisations=DEFAULT_AUTHORISATIONS_PATH,
    )
    assert report["authorised"][0]["names"] == [
        "asx200:WDS.AX",
        "tsx60:OTEX.TO",
        "sti:A17U.SI",
    ]
    left = next(row for row in report["authorisation"] if "left unauthorised" in row["detail"])
    for name in ("aex:RAND.AS", "euro_depth:UNA.AS", "dax:HEI.DE", "aim:POLR.L"):
        assert name in left["detail"]


def test_later_body_lag_batch_of_the_same_kind_is_accepted(tmp_path: Path) -> None:
    grades = _grades_over_cap()
    grades["dax:AAA.DE"] = ("ingest_improved_bodies", "4/4")
    grades["cac40:CCC.PA"] = ("stale_adequate_grade_body_lag_3", "3/3")
    report = _review_admitted(
        tmp_path,
        _admitted_payload(grades),
        authorisations=DEFAULT_AUTHORISATIONS_PATH,
    )
    assert report["authorisation"] == []
    assert report["authorised"][0]["names"] == list(grades)


def test_thin_memo_and_bad_reason_and_market_over_cap_stay_unauthorised(
    tmp_path: Path,
) -> None:
    thin = dict(_WITHIN_CAP_GRADES)
    thin["sti:5E2.SI"] = ("stale_adequate_grade_zero_body_catchup_2", "0/3")
    thin_report = _review_admitted(
        tmp_path,
        _admitted_payload(thin),
        authorisations=DEFAULT_AUTHORISATIONS_PATH,
    )
    assert thin_report["authorised"] == []
    assert any("no filing bodies" in row["detail"] for row in thin_report["authorisation"])
    assert not any("above the cap of" in row["detail"] for row in thin_report["authorisation"])

    bad = dict(_WITHIN_CAP_GRADES)
    bad["asx200:WDS.AX"] = ("widen_everything", "162/162")
    bad_payload = _admitted_payload(bad)
    bad_payload["reasons"] = {"WDS.AX": "widen_everything"}
    bad_report = _review_admitted(
        tmp_path / "bad",
        bad_payload,
        authorisations=DEFAULT_AUTHORISATIONS_PATH,
    )
    assert bad_report["authorised"] == []
    assert any("widen_everything" in row["detail"] for row in bad_report["authorisation"])

    over = _admitted_payload(_WITHIN_CAP_GRADES)
    over["markets"]["sti"]["effective_cap"] = 3
    over["markets"]["sti"]["selected"] = ["5E2.SI", "A17U.SI", "EXTRA.SI", "MORE.SI"]
    over_report = _review_admitted(
        tmp_path / "over",
        over,
        authorisations=DEFAULT_AUTHORISATIONS_PATH,
    )
    assert over_report["authorised"] == []
    assert any(
        "sti selected 4, above its effective cap of 3" in row["detail"]
        for row in over_report["authorisation"]
    )

    catchup = _admitted_payload(_WITHIN_CAP_GRADES)
    catchup["markets"]["sti"]["effective_cap"] = 6
    catchup_report = _review_admitted(
        tmp_path / "catchup",
        catchup,
        authorisations=DEFAULT_AUTHORISATIONS_PATH,
    )
    assert catchup_report["authorised"] == []
    assert any(
        "sti effective cap 6 is above the catch-up cap of 5" in row["detail"]
        for row in catchup_report["authorisation"]
    )


def test_n138_and_weekday_widening_are_not_covered_by_the_rememo_authorisation(
    tmp_path: Path,
) -> None:
    payload = _admitted_payload(_WITHIN_CAP_GRADES)
    payload["off_buy_tier_zero_filing"] = ["ZZ.L"]
    report = _review_admitted(
        tmp_path,
        payload,
        authorisations=DEFAULT_AUTHORISATIONS_PATH,
    )
    assert [row["kind"] for row in report["authorisation"]] == ["n138_off_buy_tier"]
    assert report["authorised"] == []
    findings = findings_for_review(report)
    auth = next(row for row in findings if row["title"] == AUTHORISATION_TITLE)
    assert "n138" in auth["summary"]
    assert "above the cap of" not in auth["summary"]

    paths = _layout(tmp_path / "weekday")
    _write(
        paths["rememo"],
        {
            "rememoed": ["A", "B", "C", "D", "E"],
            "reasons": {ticker: "ingest_improved_bodies" for ticker in "ABCDE"},
        },
    )
    weekday = review_ingest_last_runs(
        library_root=paths["library"],
        policy=POLICY,
        health_log_path=paths["health"],
        tasks_path=paths["tasks"],
        weekday_rememo_path=paths["rememo"],
        admitted_rememo_path=paths["admitted"],
        authorisations_path=DEFAULT_AUTHORISATIONS_PATH,
    )
    assert weekday["authorised"] == []
    assert any(row["stream"] == "weekday_rememo" for row in weekday["authorisation"])


def test_closed_authorisation_does_not_cover_the_batch(tmp_path: Path) -> None:
    closed = {
        "authorisations": [
            {
                "id": "auth-closed",
                "status": "closed",
                "kind": "rememo_widening",
                "stream": "admitted_rememo",
                "scope": "further_body_lag_within_market_cap",
            }
        ]
    }
    path = tmp_path / "authorisations.json"
    _write(path, closed)
    report = _review_admitted(
        tmp_path,
        _admitted_payload(_grades_over_cap()),
        authorisations=path,
    )
    assert report["authorised"] == []
    assert any("above the cap of 3" in row["detail"] for row in report["authorisation"])


def test_check_omits_the_warn_for_the_authorised_batch(tmp_path: Path) -> None:
    paths = _layout(tmp_path)
    _write(paths["admitted"], _admitted_payload(_WITHIN_CAP_GRADES))
    store = tmp_path / "ingest_post_run_review.json"
    findings = check_ingest_post_run_review(
        library_root=paths["library"],
        policy=POLICY,
        health_log_path=paths["health"],
        tasks_path=paths["tasks"],
        weekday_rememo_path=paths["rememo"],
        admitted_rememo_path=paths["admitted"],
        authorisations_path=DEFAULT_AUTHORISATIONS_PATH,
        store_path=store,
    )
    assert AUTHORISATION_TITLE not in {row.title for row in findings}
    saved = json.loads(store.read_text(encoding="utf-8"))
    assert saved["authorisation"] == []
    assert saved["authorised"] == []


_DEC11_OVERLAY_GRADES = {
    "asx200:A2M.AX": ("overlay_stale_adjusted_buy_vs_verdict_caution", "3/3"),
    "asx200:BWP.AX": ("overlay_stale_adjusted_buy_vs_verdict_accumulate", "22/22"),
    "euro_stoxx50:TTE.PA": ("overlay_stale_adjusted_strong_buy_vs_verdict_accumulate", "161/161"),
    "aim:CAM.L": ("overlay_stale_adjusted_hold_vs_verdict_neutral", "52/52"),
    "tsx60:OTEX.TO": ("stale_adequate_grade_zero_body_catchup_12", "12/12"),
}


def test_overlay_stale_batch_is_accepted_by_its_own_authorisation(tmp_path: Path) -> None:
    """Owner, 2026-12-12: overlay-stale rememos with bodies, inside each market cap."""
    report = _review_admitted(
        tmp_path,
        _admitted_payload(_DEC11_OVERLAY_GRADES),
        authorisations=DEFAULT_AUTHORISATIONS_PATH,
    )
    assert report["authorisation"] == []
    by_id = {row["authorisation_id"]: row["names"] for row in report["authorised"]}
    assert by_id == {
        "auth-20261130-admitted-rememo": ["tsx60:OTEX.TO"],
        "auth-20261212-overlay-stale-rememo": [
            "asx200:A2M.AX",
            "asx200:BWP.AX",
            "euro_stoxx50:TTE.PA",
            "aim:CAM.L",
        ],
    }
    assert AUTHORISATION_TITLE not in {row["title"] for row in findings_for_review(report)}


def test_overlay_stale_without_bodies_or_over_cap_stays_unauthorised(tmp_path: Path) -> None:
    grades = dict(_DEC11_OVERLAY_GRADES)
    grades["aim:CAM.L"] = ("overlay_stale_adjusted_hold_vs_verdict_neutral", "0/52")
    report = _review_admitted(
        tmp_path,
        _admitted_payload(grades),
        authorisations=DEFAULT_AUTHORISATIONS_PATH,
    )
    left = next(row for row in report["authorisation"] if "left unauthorised" in row["detail"])
    assert left["detail"] == "left unauthorised: aim:CAM.L"
    over = _review_admitted(
        tmp_path,
        _admitted_payload(_DEC11_OVERLAY_GRADES, cap=6),
        authorisations=DEFAULT_AUTHORISATIONS_PATH,
    )
    assert over["authorised"] == []


def test_overlay_stale_is_not_covered_by_the_body_lag_authorisation(tmp_path: Path) -> None:
    path = tmp_path / "authorisations.json"
    payload = json.loads(DEFAULT_AUTHORISATIONS_PATH.read_text(encoding="utf-8"))
    payload["authorisations"] = [
        row for row in payload["authorisations"] if row["id"] == "auth-20261130-admitted-rememo"
    ]
    _write(path, payload)
    report = _review_admitted(
        tmp_path,
        _admitted_payload(_DEC11_OVERLAY_GRADES),
        authorisations=path,
    )
    assert [row["names"] for row in report["authorised"]] == [["tsx60:OTEX.TO"]]
    left = next(row for row in report["authorisation"] if "left unauthorised" in row["detail"])
    assert "asx200:A2M.AX" in left["detail"]


def test_rememoed_research_home_uses_the_selecting_market_row(tmp_path: Path) -> None:
    """2026-12-11: euro_depth selected PRX.AS and the memo landed in its aex home."""
    payload = _admitted_payload(
        {
            **_DEC11_OVERLAY_GRADES,
            "euro_depth:PRX.AS": ("overlay_stale_adjusted_hold_vs_verdict_accumulate", "5/5"),
        }
    )
    payload["rememoed"] = [
        "aex:PRX.AS" if name == "euro_depth:PRX.AS" else name for name in payload["rememoed"]
    ]
    report = _review_admitted(tmp_path, payload, authorisations=DEFAULT_AUTHORISATIONS_PATH)
    assert report["authorisation"] == []
    names = [name for row in report["authorised"] for name in row["names"]]
    assert "aex:PRX.AS" in names
