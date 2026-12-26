"""Tests for daily IR allowlist reachability probe and heals."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from value_investor.source_allowlist_reachability import (
    FailureClass,
    TITLE,
    apply_pending_heals,
    classify_live_fetch_failure,
    discover_live_ir_probe_tickers,
    ops_finding_summary,
    promote_ir_allowlist_alternate,
    probe_ticker_urls,
    report_from_store,
    sgx_mirror_candidate,
    write_probe_store,
)

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


def test_classify_host_block_and_transport() -> None:
    assert classify_live_fetch_failure(url="https://x/y", ok=False, reason="HTTP 403") == (
        FailureClass.HOST_BLOCK
    )
    assert classify_live_fetch_failure(
        url="https://x/y", ok=False, reason="TimeoutError"
    ) == FailureClass.TRANSPORT


def test_sgx_mirror_candidate_rewrites_host() -> None:
    url = (
        "https://links.sgx.com/1.0.0/corporate-announcements/AB/839235_Annual.pdf"
    )
    assert "listedcompany.com" in (sgx_mirror_candidate(url) or "")


def test_discover_live_ir_probe_tickers_includes_sgx() -> None:
    tickers = discover_live_ir_probe_tickers()
    assert "J36.SI" in tickers
    assert "ASY.L" in tickers or "PEBB.L" in tickers


def test_probe_marks_healable_when_alternate_validates(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def fake_fetch(urls: list[str], ticker: str) -> tuple[bool, str]:
        calls.append(list(urls))
        if "alternate.example" in urls[0]:
            return True, "ok"
        return False, "HTTP 403 https://blocked.example/primary.pdf"

    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filings_ir_allowlist",
        lambda ticker, path=None: [
            {
                "url": "https://blocked.example/primary.pdf",
                "period": "annual",
                "source": "ir_allowlist",
            }
        ],
    )
    monkeypatch.setattr(
        "value_investor.source_allowlist_reachability.alternate_candidates_for_row",
        lambda **kwargs: ["https://alternate.example/annual.pdf"],
    )
    rows = probe_ticker_urls("TST.L", live_fetch=fake_fetch, blocked_hosts=frozenset({"blocked.example"}))
    assert len(rows) == 1
    assert rows[0].healable
    assert rows[0].alternate_url and "alternate.example" in rows[0].alternate_url


def test_ops_finding_summary_omits_transport() -> None:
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
    loaded = report_from_store(__import__("json").loads(path.read_text(encoding="utf-8")))
    assert loaded.rows[0].healable and loaded.rows[0].alternate_url == "https://new/x.pdf"