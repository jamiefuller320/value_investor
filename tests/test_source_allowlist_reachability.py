"""Tests for daily IR allowlist reachability probe and hunter repair queue."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from value_investor.hunter_auto_merge import live_fetch_hunter_urls as _REAL_LIVE_FETCH_HUNTER_URLS
from value_investor.source_allowlist_reachability import (
    TITLE,
    TRANSPORT_STREAK_WARN_DAYS,
    FailureClass,
    apply_probe_validated_repair,
    classify_live_fetch_failure,
    ops_finding_summary,
    priority_probe_tickers,
    probe_one_url,
    promote_ir_allowlist_alternate,
    queue_validated_repairs,
    repair_landed_in_filings,
    report_from_store,
    run_probe,
    sgx_mirror_candidate,
    update_transport_streaks,
    write_probe_store,
)

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


def test_classify_host_block_and_transport() -> None:
    assert classify_live_fetch_failure(url="https://x/y", ok=False, reason="HTTP 403") == (
        FailureClass.HOST_BLOCK
    )
    assert (
        classify_live_fetch_failure(url="https://x/y", ok=False, reason="TimeoutError")
        == FailureClass.TRANSPORT
    )


def test_sgx_mirror_candidate_returns_validated_issuer_mirror() -> None:
    url = "https://links.sgx.com/FileOpen/FS-fy2526.ashx?App=Announcement&FileID=888804"
    assert "singaporeair.com" in (sgx_mirror_candidate(url) or "")


def test_priority_probe_tickers_uses_strategy_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "value_investor.strategy_book_memo_job.open_primary_holdings",
        lambda paths: {("sti", "HOLD.SI")},
    )
    monkeypatch.setattr(
        "value_investor.source_allowlist_reachability._signal_day_tickers_from_memo_log",
        lambda path, **kwargs: ["SIG.L"],
    )
    monkeypatch.setattr(
        "value_investor.decision_input_inventory.load_strategy_book_open_tickers",
        lambda path: set(),
    )
    monkeypatch.setattr(
        "value_investor.decision_input_inventory.load_paper_holdings",
        lambda: set(),
    )
    monkeypatch.setattr(
        "value_investor.source_allowlist_reachability._library_buy_tier_tickers",
        lambda path: [],
    )
    monkeypatch.setattr(
        "value_investor.source_allowlist_reachability._ftse_buy_tier_tickers",
        lambda path: [],
    )

    def allowlist(ticker: str, path=None):
        return ticker in {"HOLD.SI", "SIG.L"}

    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filings_ir_allowlist",
        lambda ticker, path=None: (
            [{"url": "https://example.com/x.pdf"}] if allowlist(ticker) else []
        ),
    )
    tickers = priority_probe_tickers(repo_root=Path("."))
    assert tickers[:2] == ["HOLD.SI", "SIG.L"]


def test_probe_marks_healable_when_alternate_validates(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_fetch(urls: list[str], ticker: str) -> tuple[bool, str]:
        if "alternate.example" in urls[0]:
            return True, "ok"
        return False, "HTTP 403 https://blocked.example/primary.pdf"

    monkeypatch.setattr(
        "value_investor.source_allowlist_reachability.alternate_candidates_for_row",
        lambda **kwargs: ["https://alternate.example/annual.pdf"],
    )
    row = probe_one_url(
        "TST.L",
        "https://blocked.example/primary.pdf",
        period="annual",
        live_fetch=fake_fetch,
        blocked_hosts=frozenset({"blocked.example"}),
        library_root=None,
    )
    assert row.healable
    assert row.alternate_url and "alternate.example" in row.alternate_url


def test_canonical_match_without_alt_ok_is_not_healable(monkeypatch: pytest.MonkeyPatch) -> None:
    primary = "https://blocked.example/primary.pdf"
    canonical = "https://canonical.example/primary.pdf"

    monkeypatch.setattr(
        "value_investor.hunter_url_monitor.canonical_replacement_url",
        lambda url, ticker=None: canonical if url == primary else None,
    )

    def fake_fetch(urls: list[str], ticker: str) -> tuple[bool, str]:
        return False, "HTTP 403"

    monkeypatch.setattr(
        "value_investor.source_allowlist_reachability.alternate_candidates_for_row",
        lambda **kwargs: [canonical],
    )
    row = probe_one_url(
        "TST.L",
        primary,
        period="annual",
        live_fetch=fake_fetch,
        blocked_hosts=frozenset({"blocked.example"}),
        library_root=None,
    )
    assert not row.healable
    assert row.alternate_url is None


def test_transport_streak_surfaces_on_third_day() -> None:
    from value_investor.source_allowlist_reachability import ProbeReport, ProbeRow

    streaks: dict = {}
    today = date(2026, 12, 26)
    row = ProbeRow(
        "A.L",
        "https://h/u",
        False,
        FailureClass.TRANSPORT,
        detail="timeout",
        host="h",
    )
    update_transport_streaks(streaks, [row], today=today - timedelta(days=2))
    row2 = ProbeRow("A.L", "https://h/u", False, FailureClass.TRANSPORT, host="h")
    update_transport_streaks(streaks, [row2], today=today - timedelta(days=1))
    row3 = ProbeRow("A.L", "https://h/u", False, FailureClass.TRANSPORT, host="h")
    update_transport_streaks(streaks, [row3], today=today)
    assert row3.transport_streak_days == TRANSPORT_STREAK_WARN_DAYS
    report = ProbeReport(probed_at=NOW.isoformat(), rows=[row3], transport_streaks=streaks)
    summary, healable = ops_finding_summary(report)
    assert not healable
    assert "chronic transport" in summary


def test_ops_finding_summary_lists_host_block() -> None:
    from value_investor.source_allowlist_reachability import ProbeReport, ProbeRow

    report = ProbeReport(
        probed_at=NOW.isoformat(),
        rows=[
            ProbeRow("A.L", "https://h/u", False, FailureClass.TRANSPORT, detail="timeout"),
            ProbeRow(
                "B.L",
                "https://block/u",
                False,
                FailureClass.HOST_BLOCK,
                host="block",
                healable=True,
                alternate_url="https://alt/u",
                heal_action="promote_alternate",
            ),
        ],
    )
    summary, healable = ops_finding_summary(report)
    assert healable
    assert "block" in summary
    assert "B.L" in summary


def test_promote_ir_allowlist_alternate_appends(tmp_path: Path) -> None:
    filings = tmp_path / "filings.py"
    filings.write_text(
        'IR = {\n    "FOO.L": [\n        "https://primary.example/a.pdf",\n    ],\n}\n',
        encoding="utf-8",
    )
    result = promote_ir_allowlist_alternate(
        ticker="FOO.L",
        alternate_url="https://mirror.example/a.pdf",
        filings_path=filings,
        apply=True,
    )
    assert result.get("applied")
    text = filings.read_text(encoding="utf-8")
    assert "primary.example" in text
    assert "mirror.example" in text


def test_queue_validated_repairs_drafts_task(tmp_path: Path) -> None:
    from value_investor.source_allowlist_reachability import ProbeReport, ProbeRow

    tasks_path = tmp_path / "engineering_tasks.json"
    tasks_path.write_text(
        json.dumps({"tasks": [], "task_count": 0}),
        encoding="utf-8",
    )
    report = ProbeReport(
        probed_at=NOW.isoformat(),
        rows=[
            ProbeRow(
                ticker="FOO.L",
                url="https://old/x.pdf",
                ok=False,
                failure_class=FailureClass.URL_GONE,
                healable=True,
                alternate_url="https://new/x.pdf",
                heal_action="promote_alternate",
                detail="gone",
            )
        ],
    )
    queued = queue_validated_repairs(report, tasks_path=tasks_path, apply=True)
    assert len(queued) == 1
    payload = json.loads(tasks_path.read_text(encoding="utf-8"))
    task = payload["tasks"][0]
    assert task["source"] == "hunter_url_repair"
    assert task["evidence"]["validated_alternate_url"] == "https://new/x.pdf"
    assert task["evidence"]["probe_source"] == "source_allowlist_reachability"


def test_apply_probe_validated_repair_promote_lands_in_filings(tmp_path: Path) -> None:
    filings = tmp_path / "filings.py"
    filings.write_text(
        'IR = {\n    "FOO.L": [\n        "https://primary.example/a.pdf",\n    ],\n}\n',
        encoding="utf-8",
    )
    result = apply_probe_validated_repair(
        ticker="FOO.L",
        failed_url="https://primary.example/a.pdf",
        alternate_url="https://mirror.example/a.pdf",
        heal_action="promote_alternate",
        filings_path=filings,
        apply=True,
    )
    assert result.get("applied")
    from value_investor.source_allowlist_reachability import ProbeRow

    row = ProbeRow(
        ticker="FOO.L",
        url="https://primary.example/a.pdf",
        ok=False,
        healable=True,
        alternate_url="https://mirror.example/a.pdf",
        heal_action="promote_alternate",
    )
    assert repair_landed_in_filings(row, filings_text=filings.read_text(encoding="utf-8"))


def test_apply_auto_fixes_does_not_mark_fixed_when_only_queued(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from value_investor.ops_monitor import OpsFinding, apply_auto_fixes

    store = tmp_path / "reach.json"
    store.write_text(
        json.dumps(
            {
                "rows": [
                    {
                        "ticker": "FOO.L",
                        "url": "https://old/x.pdf",
                        "ok": False,
                        "failure_class": "url_gone",
                        "healable": True,
                        "alternate_url": "https://new/x.pdf",
                        "heal_action": "promote_alternate",
                        "detail": "gone",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    tasks_path = tmp_path / "engineering_tasks.json"
    tasks_path.write_text(json.dumps({"tasks": [], "task_count": 0}), encoding="utf-8")

    monkeypatch.setattr(
        "value_investor.source_allowlist_reachability.DEFAULT_STORE_PATH",
        store,
    )
    finding = OpsFinding(
        severity="warn",
        category="ingest",
        title=TITLE,
        summary="test",
        auto_fixable=True,
    )
    apply_auto_fixes([finding], apply=True, tasks_path=tasks_path)
    assert not finding.fixed
    assert finding.action_taken


def test_probe_one_url_classifies_stalled_live_fetch_as_transport() -> None:
    import time

    def slow_fetch(_urls: list[str], *, ticker: str) -> tuple[bool, str]:
        time.sleep(2.0)
        return True, "ok"

    started = time.monotonic()
    row = probe_one_url(
        "FOO.L",
        "https://issuer.example/a.pdf",
        period="FY2024",
        live_fetch=slow_fetch,
        blocked_hosts=frozenset(),
        library_root=None,
        fetch_timeout=0.25,
    )
    elapsed = time.monotonic() - started
    assert elapsed < 1.5
    assert not row.ok
    assert row.failure_class == FailureClass.TRANSPORT
    assert "timeout" in (row.detail or "").lower()


def test_run_probe_respects_max_seconds_when_fetch_stalls(monkeypatch: pytest.MonkeyPatch) -> None:
    import time

    def slow_fetch(_urls: list[str], *, ticker: str) -> tuple[bool, str]:
        time.sleep(5.0)
        return True, "ok"

    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filings_ir_allowlist",
        lambda _ticker: [{"url": "https://issuer.example/a.pdf", "period": "FY2024"}],
    )
    started = time.monotonic()
    report = run_probe(
        ticker_order=["FOO.L", "BAR.L"],
        live_fetch=slow_fetch,
        max_requests=50,
        max_seconds=0.6,
        now=NOW,
    )
    elapsed = time.monotonic() - started
    assert elapsed < 4.0
    assert len(report.rows) <= 2
    if report.rows:
        assert report.rows[0].failure_class == FailureClass.TRANSPORT


def test_run_probe_default_live_fetch_guarded_in_tests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filings_ir_allowlist",
        lambda _ticker: [{"url": "https://issuer.example/a.pdf", "period": "FY2024"}],
    )
    with pytest.raises(BaseException, match="live_fetch_hunter_urls ran"):
        run_probe(ticker_order=["FOO.L"], max_requests=1, max_seconds=5.0, now=NOW)


def test_probe_one_url_accepts_live_fetch_hunter_urls(monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression: default fetch uses keyword-only ``ticker=`` (positional call broke ops-monitor)."""
    monkeypatch.setattr(
        "value_investor.research.filings._fetch_ir_allowlist_body",
        lambda row, ticker: ("x" * 250, "ok"),
    )
    monkeypatch.setattr(
        "value_investor.hunter_auto_merge.hunter_live_fetch_retry_config",
        lambda: (1, (0.0,)),
    )
    with pytest.raises(TypeError, match="positional argument"):
        _REAL_LIVE_FETCH_HUNTER_URLS(["https://issuer.example/a.pdf"], "FOO.L")
    row = probe_one_url(
        "FOO.L",
        "https://issuer.example/a.pdf",
        period="FY2024",
        live_fetch=_REAL_LIVE_FETCH_HUNTER_URLS,
        blocked_hosts=frozenset(),
        library_root=None,
    )
    assert row.ok is True


def test_ops_monitor_check_wired() -> None:
    import inspect

    from value_investor.ops_monitor import collect_ops_findings

    assert "check_source_allowlist_reachability" in inspect.getsource(collect_ops_findings)


def test_report_round_trip_store(tmp_path: Path) -> None:
    from value_investor.source_allowlist_reachability import ProbeReport, ProbeRow

    report = ProbeReport(
        probed_at=NOW.isoformat(),
        rows=[
            ProbeRow(
                ticker="X.L",
                url="https://old/x.pdf",
                ok=False,
                failure_class=FailureClass.URL_GONE,
                healable=True,
                alternate_url="https://new/x.pdf",
                heal_action="canonical_map",
            )
        ],
    )
    path = tmp_path / "store.json"
    write_probe_store(report, path)
    loaded = report_from_store(json.loads(path.read_text(encoding="utf-8")))
    assert loaded.rows[0].healable and loaded.rows[0].alternate_url == "https://new/x.pdf"
