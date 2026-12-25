"""Weekly roll-up of info ops-monitor findings."""

from __future__ import annotations

from datetime import UTC, datetime

from value_investor.ops_monitor import OpsFinding, findings_needing_investigation
from value_investor.ops_weekly_digest import (
    finding_in_daily_email_lane,
    finding_in_weekly_digest_lane,
    format_ops_weekly_digest_text,
    refresh_ops_weekly_digest,
    should_email_ops_weekly_digest,
)
from value_investor.storage import read_json


def test_info_goes_weekly_not_daily():
    row = OpsFinding(
        severity="info",
        category="research",
        title="Parallel timing lenses frozen",
        summary="store kept",
        auto_fixable=False,
    )
    assert finding_in_weekly_digest_lane(row)
    assert not finding_in_daily_email_lane(row)
    assert findings_needing_investigation([row]) == []


def test_warn_stays_daily():
    row = OpsFinding(
        severity="warn",
        category="workflows",
        title="Workflow overdue: email-report",
        summary="stale",
        auto_fixable=False,
        lane="ops_warning",
    )
    assert not finding_in_weekly_digest_lane(row)
    assert finding_in_daily_email_lane(row)
    assert findings_needing_investigation([row]) == [row]


def test_strategy_warn_goes_weekly_not_daily():
    row = OpsFinding(
        severity="warn",
        category="research",
        title="Longer holds beat live exit buffer in replay",
        summary="observe replay",
        auto_fixable=False,
        lane="strategy_finding",
    )
    assert finding_in_weekly_digest_lane(row)
    assert not finding_in_daily_email_lane(row)
    assert findings_needing_investigation([row]) == []


def test_digest_rollup_tracks_summary_change(tmp_path):
    path = tmp_path / "ops_weekly_digest.json"
    t0 = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
    findings = [
        OpsFinding(
            severity="info",
            category="research",
            title="Cue-consumer MFT lab frozen",
            summary="alpha",
            auto_fixable=False,
        )
    ]
    refresh_ops_weekly_digest(findings, run_at=t0, digest_path=path)
    refresh_ops_weekly_digest(
        [
            OpsFinding(
                severity="info",
                category="research",
                title="Cue-consumer MFT lab frozen",
                summary="beta",
                auto_fixable=False,
            )
        ],
        run_at=t0,
        digest_path=path,
    )
    payload = read_json(path)
    titles = payload["titles"]
    assert len(titles) == 1
    assert titles[0]["value_changed"] is True
    assert titles[0]["occurrence_count"] == 2
    assert "research" in payload["category_counts"]
    text = format_ops_weekly_digest_text(payload)
    assert "Cue-consumer MFT lab frozen" in text


def test_sunday_email_gate():
    digest = {
        "iso_week": "2026-W51",
        "titles": [{"title": "x", "category": "ops"}],
        "last_emailed_iso_week": None,
    }
    sunday = datetime(2026, 12, 20, 8, 0, tzinfo=UTC)
    assert should_email_ops_weekly_digest(digest, now=sunday)
    digest["last_emailed_iso_week"] = "2026-W51"
    assert not should_email_ops_weekly_digest(digest, now=sunday)
