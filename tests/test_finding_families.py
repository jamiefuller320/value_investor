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


def _finding(title: str, summary: str, severity: str = "warn") -> dict:
    return {
        "title": title,
        "summary": summary,
        "severity": severity,
        "category": "ops",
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
    }
    for title, expected in cases.items():
        family = {
            "title": title,
            "normalized_title": normalize_finding_title(title),
            "severity": "info"
            if expected == "info" or "short of" in title or "input gaps" in title
            else "warn",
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
