"""Finding families: group, classify, and route ops findings."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from value_investor.finding_families import (
    classify_family,
    family_needs_root_cause,
    group_families,
    handle_finding_families,
    normalize_finding_title,
)


def _finding(title: str, summary: str, severity: str = "warn", category: str = "ops") -> dict:
    return {
        "title": title,
        "summary": summary,
        "severity": severity,
        "category": category,
        "auto_fixable": False,
        "fixed": False,
    }


def test_normalize_collapses_counts_and_markets_share_a_family() -> None:
    assert normalize_finding_title("Strategy book closes stale") == "strategy book closes stale"
    rows = [
        _finding(
            "Strategy book closes stale",
            "sp500: 136 of 136 buy-tier names are more than one session behind. First tickers: FIS, CVS.",
        ),
        _finding(
            "Strategy book closes stale",
            "nasdaq100: 42 of 42 buy-tier names are more than one session behind. First tickers: CMCSA, MU.",
        ),
    ]
    families = group_families(rows)
    assert len(families) == 1
    assert families[0]["count"] == 2
    assert families[0]["markets"] == ["sp500", "nasdaq100"]
    assert "FIS" in families[0]["names"]
    assert "CMCSA" in families[0]["names"]
    assert families[0]["classification"] == "data_input"


def test_current_titles_classify() -> None:
    cases = {
        "Strategy book closes stale": "data_input",
        "Strategy book closes short of session": "data_input",
        "Sector headwind gate price chart coverage gap": "data_input",
        "Sector headwind gate coverage gap": "data_input",
        "Strategy book memo-ranking input gaps": "data_input",
        "Strategy book memo job refreshed": "info",
        "Trading 212 catalogue fresh": "info",
        "Sector headwind gate fallback reliance (observe)": "info",
        "Operating-decline gate refreshed (observe)": "info",
        "Sector headwind gate refreshed (observe)": "info",
        "Recent workflow failure: Email report": "ops_hub",
        "Recent workflow failure: CI main nightly": "ops_hub",
        "GHA failure needs Daily-hub triage": "ops_hub",
        "Parked engineering tasks need manual review": "ops_hub",
        "Source hosts blocking cloud fetches": "data_input",
        "Scheduled run lost to push race": "data_input",
        "Scheduled push race retries exhausted": "data_input",
        "Chart highs and lows incomplete": "data_input",
        "FTSE decision-input utilization gap": "data_input",
        "Strategy book observe failed": "data_input",
        "Longer holds beat live exit buffer in replay": "strategy_process",
        "SEC filing_aligned twin would change reconcile_fcf policy on US buy-tier": "strategy_process",
        "SEC fill-only twin would fill missing Yahoo cash-flow rows on US buy-tier": "info",
    }
    for title, expected in cases.items():
        category = "ops"
        if (
            title.startswith("Recent workflow")
            or title.startswith("Scheduled run")
            or "Daily-hub" in title
        ):
            category = "workflows"
        elif title.startswith("Parked engineering"):
            category = "engineering"
        elif "utilization" in title or "Source hosts" in title:
            category = "ingest"
        elif "Chart highs" in title or "filing_aligned" in title:
            category = "research"
        family = {
            "title": title,
            "normalized_title": normalize_finding_title(title),
            "severity": "info"
            if expected == "info" or "short of" in title or "input gaps" in title
            else "warn",
            "category": category,
            "summaries": ["Observe-only; no book or knob edits."],
        }
        assert classify_family(family) == expected, title
    strategy = {
        "title": "Raise the sector headwind gate threshold",
        "normalized_title": "raise the sector headwind gate threshold",
        "severity": "warn",
        "summaries": ["Owner review of the gate threshold."],
    }
    assert classify_family(strategy) == "strategy_process"


def test_close_families_share_the_prices_only_heal(tmp_path: Path) -> None:
    log_path = tmp_path / "self_heal_log.json"
    tasks_path = tmp_path / "engineering_tasks.json"
    tasks_path.write_text(json.dumps({"tasks": []}), encoding="utf-8")
    results = handle_finding_families(
        [
            _finding(
                "Strategy book closes stale",
                "sp500: 2 of 2 buy-tier names are more than one session behind. First tickers: FIS, CVS.",
            ),
            _finding(
                "Strategy book closes short of session",
                "ftse350: 78 of 78 buy-tier charts end before 2026-12-17 after the fetch. First tickers: AEP.L.",
                severity="info",
            ),
            _finding("Strategy book memo job refreshed", "Spend on.", severity="info"),
        ],
        log_path=log_path,
        tasks_path=tasks_path,
        config_path=tmp_path / "missing-config.json",
        data_dir=tmp_path,
        apply=False,
        now=datetime(2026, 12, 19, 8, 0, tzinfo=UTC),
    )
    delegated = [row for row in results if row["action"] == "delegated"]
    assert len(delegated) == 2
    assert all(not row.get("commands") for row in delegated)
    assert not any(row.get("playbook") == "chart_refill" for row in results)
    assert not any(row.get("task_id") for row in results)
    tasks = json.loads(tasks_path.read_text(encoding="utf-8"))
    assert tasks["tasks"] == []
    log = json.loads(log_path.read_text(encoding="utf-8"))
    kinds = {row.get("kind") for row in log["entries"]}
    assert kinds == {"finding"}
    assert all(row.get("status") != "proposal" for row in log["entries"])


def test_chart_playbook_is_bounded_and_strategy_proposal_does_not_apply(tmp_path: Path) -> None:
    log_path = tmp_path / "self_heal_log.json"
    tasks_path = tmp_path / "engineering_tasks.json"
    tasks_path.write_text(json.dumps({"tasks": []}), encoding="utf-8")
    results = handle_finding_families(
        [
            _finding(
                "Sector headwind gate price chart coverage gap",
                "asx200:Consumer Defensive (3/7 charts). 31 buy-tier names blocked.",
            ),
            _finding(
                "Raise the memo policy threshold",
                "Owner should review the memo policy threshold for the strategy book.",
            ),
        ],
        log_path=log_path,
        tasks_path=tasks_path,
        config_path=tmp_path / "missing-config.json",
        data_dir=tmp_path,
        apply=False,
        now=datetime(2026, 12, 19, 9, 0, tzinfo=UTC),
    )
    chart = next(row for row in results if row.get("playbook") == "chart_refill")
    assert chart["commands"] == [["ftse-strategy-book-prices", "--apply", "--budget", "8"]]
    assert any(row["action"] == "proposal" for row in results)
    triage = json.loads((tmp_path / "gha_failure_triage.json").read_text(encoding="utf-8"))
    blob = json.dumps(triage)
    assert "finding_family:" in blob
    assert "do not auto-apply" in blob
    tasks = json.loads(tasks_path.read_text(encoding="utf-8"))
    assert tasks["tasks"] == []


def test_open_family_dedupes_then_persistence_and_recurrence_need_root_cause(
    tmp_path: Path,
) -> None:
    log_path = tmp_path / "self_heal_log.json"
    tasks_path = tmp_path / "engineering_tasks.json"
    tasks_path.write_text(json.dumps({"tasks": []}), encoding="utf-8")
    finding = _finding(
        "Strategy book memo-ranking input gaps",
        "P1 cite rank on strategy-book candidates, top overlay_bound. 1.overlay_bound unlocks 53. No ingest.",
        severity="info",
    )
    start = datetime(2026, 12, 16, 8, 0, tzinfo=UTC)
    first = handle_finding_families(
        [finding],
        log_path=log_path,
        tasks_path=tasks_path,
        config_path=tmp_path / "missing-config.json",
        data_dir=tmp_path,
        now=start,
    )
    assert first[0]["action"] == "dispatch"
    assert first[0]["model"] == "composer-2.5"
    second = handle_finding_families(
        [finding],
        log_path=log_path,
        tasks_path=tasks_path,
        config_path=tmp_path / "missing-config.json",
        data_dir=tmp_path,
        now=start + timedelta(hours=2),
    )
    assert second[0]["action"] == "deduped"
    payload = json.loads(tasks_path.read_text(encoding="utf-8"))
    for row in payload["tasks"]:
        row["status"] = "merged"
    tasks_path.write_text(json.dumps(payload), encoding="utf-8")
    later = handle_finding_families(
        [finding],
        log_path=log_path,
        tasks_path=tasks_path,
        config_path=tmp_path / "missing-config.json",
        data_dir=tmp_path,
        now=start + timedelta(days=3),
    )
    assert later[0]["action"] == "dispatch"
    assert "open 3 days" in later[0]["reason"]
    log = json.loads(log_path.read_text(encoding="utf-8"))
    signature = first[0]["signature"]
    assert family_needs_root_cause(
        log, signature, now=start + timedelta(days=3), persistence_days=3
    )

    # Clear the family, then bring it back. The return is a recurrence.
    handle_finding_families(
        [_finding("Trading 212 catalogue fresh", "Catalogue age 1 day.", severity="info")],
        log_path=log_path,
        tasks_path=tasks_path,
        config_path=tmp_path / "missing-config.json",
        data_dir=tmp_path,
        now=start + timedelta(days=4),
    )
    # Mark the drafted tasks terminal so a new root-cause task can be queued.
    payload = json.loads(tasks_path.read_text(encoding="utf-8"))
    for row in payload["tasks"]:
        row["status"] = "merged"
    tasks_path.write_text(json.dumps(payload), encoding="utf-8")
    again = handle_finding_families(
        [finding],
        log_path=log_path,
        tasks_path=tasks_path,
        config_path=tmp_path / "missing-config.json",
        data_dir=tmp_path,
        now=start + timedelta(days=5),
    )
    assert again[0]["action"] == "dispatch"
    assert "recurred after a fix" in again[0]["reason"]


def test_daily_cap_is_not_a_one_dispatch_sweep_limit(tmp_path: Path) -> None:
    log_path = tmp_path / "self_heal_log.json"
    tasks_path = tmp_path / "engineering_tasks.json"
    tasks_path.write_text(json.dumps({"tasks": []}), encoding="utf-8")
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"max_dispatches_per_day": 12}), encoding="utf-8")
    results = handle_finding_families(
        [
            _finding("Filing bodies missing on buy tier", "filing body absent"),
            _finding("Overlay bind missing on holdings", "overlay bind absent"),
            _finding("FCF basis missing on buy tier", "fcf basis absent"),
        ],
        log_path=log_path,
        tasks_path=tasks_path,
        config_path=config,
        data_dir=tmp_path,
        now=datetime(2026, 12, 19, 8, 14, tzinfo=UTC),
    )
    dispatched = [row for row in results if row["action"] == "dispatch"]
    assert len(dispatched) == 3
    assert not any(row["action"] == "cap_reached" for row in results)
    ids = [row["task_id"] for row in dispatched]
    assert len(set(ids)) == 3
    log = json.loads(log_path.read_text(encoding="utf-8"))
    family_rows = [
        row for row in log["entries"] if row.get("kind") == "finding" and row.get("task_id")
    ]
    assert family_rows
    assert all(row.get("agent_dispatched") is False for row in family_rows)


def test_family_sweep_cap_stops_at_three(tmp_path: Path) -> None:
    log_path = tmp_path / "self_heal_log.json"
    tasks_path = tmp_path / "engineering_tasks.json"
    tasks_path.write_text(json.dumps({"tasks": []}), encoding="utf-8")
    config = tmp_path / "config.json"
    config.write_text(
        json.dumps(
            {
                "max_dispatches_per_day": 12,
                "max_family_dispatches_per_sweep": 3,
                "workflow_dispatch_reserve": 4,
            }
        ),
        encoding="utf-8",
    )
    results = handle_finding_families(
        [
            _finding("Filing bodies missing on buy tier", "filing body absent"),
            _finding("Overlay bind missing on holdings", "overlay bind absent"),
            _finding("FCF basis missing on buy tier", "fcf basis absent"),
            _finding("Library filing body missing", "filing body absent"),
        ],
        log_path=log_path,
        tasks_path=tasks_path,
        config_path=config,
        data_dir=tmp_path,
        now=datetime(2026, 12, 19, 13, 32, tzinfo=UTC),
    )
    assert len([row for row in results if row["action"] == "dispatch"]) == 3
    capped = [row for row in results if row["action"] == "cap_reached"]
    assert len(capped) == 1
    assert "per-sweep" in capped[0]["reason"]


def test_scheduled_owner_and_hub_families_do_not_open_code_tasks(tmp_path: Path) -> None:
    log_path = tmp_path / "self_heal_log.json"
    tasks_path = tmp_path / "engineering_tasks.json"
    tasks_path.write_text(json.dumps({"tasks": []}), encoding="utf-8")
    results = handle_finding_families(
        [
            _finding(
                "Strategy book memo model shadow stale",
                "Shadow store is older than the slot. No rememo and no model switch.",
                category="research",
            ),
            _finding(
                "Annual EPS missing on latest fiscal year (holdings / buy tier)",
                "OIZ.IR FY2026. The scheduled XBRL pass retries daily; no rememo or ingest.",
                category="research",
            ),
            _finding(
                "Parked engineering tasks need manual review",
                "1 parked task(s): eng-20261218-01",
                category="engineering",
            ),
            _finding(
                "Recent workflow failure: Email report",
                "1 unresolved run(s) since last success (failure; runs: 50321257895).",
                category="workflows",
            ),
        ],
        log_path=log_path,
        tasks_path=tasks_path,
        config_path=tmp_path / "missing-config.json",
        data_dir=tmp_path,
        now=datetime(2026, 12, 19, 13, 32, tzinfo=UTC),
    )
    assert any(row["action"] == "scheduled_owner" for row in results)
    owned = [row for row in results if row["action"] == "scheduled_owner"]
    assert len(owned) == 2
    assert all(row.get("owner_job") for row in owned)
    assert all(row.get("due_by") for row in owned)
    assert any(row["action"] == "hub" for row in results)
    assert all(row["classification"] == "ops_hub" for row in results if row["action"] == "hub")
    tasks = json.loads(tasks_path.read_text(encoding="utf-8"))
    assert tasks["tasks"] == []
    triage = json.loads((tmp_path / "gha_failure_triage.json").read_text(encoding="utf-8"))
    assert "Ops hub, not a data task" in json.dumps(triage)


def test_cancel_drops_regenerated_hub_and_info_tasks(tmp_path: Path) -> None:
    from value_investor.finding_families import cancel_blocked_family_tasks

    tasks_path = tmp_path / "engineering_tasks.json"
    log_path = tmp_path / "self_heal_log.json"
    tasks_path.write_text(
        json.dumps(
            {
                "tasks": [
                    {
                        "id": "eng-20261220-01",
                        "status": "open",
                        "source": "data_self_heal",
                        "title": "Finding family 86d6f952f350e2c5: GHA failure needs Daily-hub triage",
                        "evidence": {"kind": "finding"},
                    },
                    {
                        "id": "eng-20261220-03",
                        "status": "open",
                        "source": "data_self_heal",
                        "title": (
                            "Finding family 29f0fbc8f41c5c01: SEC fill-only twin would fill "
                            "missing Yahoo cash-flow rows on US buy-tier"
                        ),
                        "evidence": {"kind": "finding"},
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    log_path.write_text(json.dumps({"entries": []}), encoding="utf-8")
    cancelled = cancel_blocked_family_tasks(
        tasks_path=tasks_path,
        log_path=log_path,
        now=datetime(2026, 12, 20, 0, 20, tzinfo=UTC),
    )
    assert {row["task_id"] for row in cancelled} == {"eng-20261220-01", "eng-20261220-03"}
    tasks = json.loads(tasks_path.read_text(encoding="utf-8"))
    assert all(row["status"] == "cancelled" for row in tasks["tasks"])


def test_scheduled_owner_opens_root_cause_after_due_by(tmp_path: Path) -> None:
    log_path = tmp_path / "self_heal_log.json"
    tasks_path = tmp_path / "engineering_tasks.json"
    tasks_path.write_text(json.dumps({"tasks": []}), encoding="utf-8")
    finding = _finding(
        "Strategy book observe failed",
        "Missed the 2026-12-18T21:30:00+00:00 slot.",
        category="research",
    )
    start = datetime(2026, 12, 17, 13, 32, tzinfo=UTC)
    first = handle_finding_families(
        [finding],
        log_path=log_path,
        tasks_path=tasks_path,
        config_path=tmp_path / "missing-config.json",
        data_dir=tmp_path,
        now=start,
    )
    assert first[0]["action"] == "scheduled_owner"
    later = handle_finding_families(
        [finding],
        log_path=log_path,
        tasks_path=tasks_path,
        config_path=tmp_path / "missing-config.json",
        data_dir=tmp_path,
        now=start + timedelta(days=5),
    )
    assert later[0]["action"] == "dispatch"
    assert "did not close the family" in later[0]["reason"]
    assert "strategy-book-forward.yml" in later[0]["reason"]


def test_p1_gate_fields_pin_and_coverage_gap_opens_root_cause(tmp_path: Path) -> None:
    log_path = tmp_path / "self_heal_log.json"
    tasks_path = tmp_path / "engineering_tasks.json"
    tasks_path.write_text(json.dumps({"tasks": []}), encoding="utf-8")
    results = handle_finding_families(
        [
            _finding(
                "Gate fields missing on newly reported fiscal year (holdings / buy tier)",
                "ASHM.L FY2026 (ftse_buy_tier: average_shares). No rememo or ingest.",
                category="research",
            ),
            _finding(
                "Sector headwind gate coverage gap",
                "Buy-tier sectors lack enough point-in-time gate data. No automated ingest.",
                category="research",
            ),
        ],
        log_path=log_path,
        tasks_path=tasks_path,
        config_path=tmp_path / "missing-config.json",
        data_dir=tmp_path,
        now=datetime(2026, 12, 19, 13, 32, tzinfo=UTC),
    )
    pin = next(row for row in results if row.get("playbook") == "gap_closure_pin")
    assert pin["action"] == "playbook"
    assert pin["commands"][0][3] == "ingest-loop.yml"
    assert "pin_ticker=ASHM.L" in pin["commands"][0]
    rooted = next(row for row in results if row["action"] == "dispatch")
    assert "coverage gap" in rooted["reason"]
    tasks = json.loads(tasks_path.read_text(encoding="utf-8"))
    assert len(tasks["tasks"]) == 1
    assert tasks["tasks"][0]["evidence"]["root_cause"] is True


def test_cancelled_family_is_not_redispatched_unless_evidence_changes(tmp_path: Path) -> None:
    log_path = tmp_path / "self_heal_log.json"
    tasks_path = tmp_path / "engineering_tasks.json"
    tasks_path.write_text(json.dumps({"tasks": []}), encoding="utf-8")
    finding = _finding(
        "SEC filed FCF diverges from Yahoo basis on US buy-tier",
        "10 US buy-tier memo name(s) diverge. Observe-only.",
        category="research",
    )
    first = handle_finding_families(
        [finding],
        log_path=log_path,
        tasks_path=tasks_path,
        config_path=tmp_path / "missing-config.json",
        data_dir=tmp_path,
        now=datetime(2026, 12, 19, 13, 32, tzinfo=UTC),
    )
    assert first[0]["action"] == "delegated"
    log = json.loads(log_path.read_text(encoding="utf-8"))
    log["entries"][-1]["status"] = "cancelled"
    log["entries"][-1]["reason"] = "observe-only research finding; live scoring path is unchanged"
    log_path.write_text(json.dumps(log), encoding="utf-8")
    again = handle_finding_families(
        [finding],
        log_path=log_path,
        tasks_path=tasks_path,
        config_path=tmp_path / "missing-config.json",
        data_dir=tmp_path,
        now=datetime(2026, 12, 19, 14, 32, tzinfo=UTC),
    )
    assert again[0]["action"] == "deduped"
    changed = handle_finding_families(
        [
            _finding(
                "SEC filed FCF diverges from Yahoo basis on US buy-tier",
                "nasdaq100: FANG diverges. Observe-only.",
                category="research",
            ),
            _finding(
                "SEC filed FCF diverges from Yahoo basis on US buy-tier",
                "sp500: GM diverges. Observe-only.",
                category="research",
            ),
        ],
        log_path=log_path,
        tasks_path=tasks_path,
        config_path=tmp_path / "missing-config.json",
        data_dir=tmp_path,
        now=datetime(2026, 12, 19, 15, 32, tzinfo=UTC),
    )
    assert changed[0]["action"] == "delegated"


def test_lookback_finding_waits_when_evidence_predates_the_fix() -> None:
    from value_investor.finding_families import evidence_predates_area_fix

    fix_at = datetime(2026, 12, 19, 1, 12, tzinfo=UTC)
    summary = (
        "8 scheduled run(s) in the last 7 days failed on a commit/push step. "
        "Examples: FTSE Ingest Loop #50307476081"
    )
    assert evidence_predates_area_fix(
        "Scheduled run lost to push race",
        summary,
        now=datetime(2026, 12, 19, 8, 14, tzinfo=UTC),
        fix_at=fix_at,
        run_created_at=lambda _run_id: datetime(2026, 12, 18, 22, 0, tzinfo=UTC),
    )
    assert not evidence_predates_area_fix(
        "Scheduled run lost to push race",
        summary,
        now=datetime(2026, 12, 19, 8, 14, tzinfo=UTC),
        fix_at=fix_at,
        run_created_at=lambda _run_id: datetime(2026, 12, 19, 2, 0, tzinfo=UTC),
    )


def test_stale_lookback_family_waits_instead_of_dispatching(tmp_path: Path, monkeypatch) -> None:
    from value_investor import finding_families as families

    monkeypatch.setattr(
        families,
        "_latest_area_fix_at",
        lambda _title: datetime(2026, 12, 19, 1, 12, tzinfo=UTC),
    )
    monkeypatch.setattr(
        families,
        "_run_created_at",
        lambda _run_id: datetime(2026, 12, 18, 22, 0, tzinfo=UTC),
    )
    log_path = tmp_path / "self_heal_log.json"
    tasks_path = tmp_path / "engineering_tasks.json"
    tasks_path.write_text(json.dumps({"tasks": []}), encoding="utf-8")
    results = handle_finding_families(
        [
            _finding(
                "Scheduled run lost to push race",
                "8 scheduled run(s) in the last 7 days failed on a commit/push step. "
                "Examples: FTSE Ingest Loop #50307476081",
                category="workflows",
            )
        ],
        log_path=log_path,
        tasks_path=tasks_path,
        config_path=tmp_path / "missing-config.json",
        data_dir=tmp_path,
        now=datetime(2026, 12, 19, 8, 14, tzinfo=UTC),
    )
    assert results[0]["action"] == "waiting"
    assert results[0]["classification"] == "data_input"
    tasks = json.loads(tasks_path.read_text(encoding="utf-8"))
    assert tasks["tasks"] == []
