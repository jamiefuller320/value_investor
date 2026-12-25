"""Blocked source-host registry: observations, daily probe, ingest skip, ops finding, live-test skip."""

from __future__ import annotations

import io
import json
import os
import urllib.error
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from value_investor.research import filings
from value_investor.research import source_host_health as shh

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
EMARKET = "https://www.emarketstorage.it/sites/default/files/comunicati/2026-04/20260402_181268.pdf"
EMARKET_2 = "https://www.emarketstorage.it/sites/default/files/comunicati/2025-07/x.pdf"
KPN_1 = "https://s202.q4cdn.com/886546970/files/doc_downloads/2026/03/AR-2025.pdf"
KPN_2 = "https://s202.q4cdn.com/886546970/files/doc_financials/2025/q2/Interim-2025.pdf"
OTHER_TENANT = "https://s202.q4cdn.com/111111111/files/AR.pdf"
ALLOWLIST = {"AZM.MI": [EMARKET, EMARKET_2], "KPN.AS": [KPN_1, KPN_2], "OTH.L": [OTHER_TENANT]}


@pytest.fixture
def registry(tmp_path: Path) -> Path:
    return tmp_path / "source_host_health.json"


def _statuses(codes: dict[str, int | None]):
    calls: list[str] = []

    def fetch(url: str) -> int | None:
        calls.append(url)
        return codes.get(url, 200)

    fetch.calls = calls  # type: ignore[attr-defined]
    return fetch


def test_source_key_splits_shared_cdn_tenants() -> None:
    assert shh.source_key(EMARKET) == "www.emarketstorage.it"
    assert shh.source_key(KPN_1) == "s202.q4cdn.com/886546970"
    assert shh.source_key(OTHER_TENANT) == "s202.q4cdn.com/111111111"
    assert shh.source_key("ftp://x/y") is None and shh.source_key(None) is None


def test_default_registry_is_isolated_per_test() -> None:
    assert os.environ[shh.ENV_PATH] != str(shh.DEFAULT_PATH)
    assert shh.registry_path() != shh.DEFAULT_PATH


def test_fetch_observation_only_marks_suspect(registry: Path) -> None:
    assert shh.observe_block(EMARKET, 403, now=NOW, path=registry) is True
    assert shh.observe_block(EMARKET, 403, now=NOW, path=registry) is False
    assert shh.observe_block(EMARKET_2, 404, now=NOW, path=registry) is False
    shh.observe_block(EMARKET_2, 403, now=NOW, path=registry)
    entry = shh.load_registry(registry)["hosts"]["www.emarketstorage.it"]
    assert entry["status"] == shh.STATUS_SUSPECT
    assert entry["blocked_urls"] == [EMARKET, EMARKET_2]
    assert entry["observed_by"] == ["fetch"]
    assert shh.blocked_entry(EMARKET, path=registry) is None


def test_probe_confirms_by_root_and_clears_on_200(registry: Path) -> None:
    shh.observe_block(EMARKET, 403, now=NOW, path=registry)
    fetch = _statuses({"https://www.emarketstorage.it/": 403, EMARKET: 403})
    reg = shh.probe_registry(allowlist=ALLOWLIST, fetch_status=fetch, now=NOW, path=registry)
    entry = reg["hosts"]["www.emarketstorage.it"]
    assert entry["status"] == shh.STATUS_BLOCKED and entry["consecutive_blocks"] == 1
    assert entry["root_status"] == 403 and entry["tickers"] == ["AZM.MI"]
    assert fetch.calls == ["https://www.emarketstorage.it/", EMARKET]
    assert "www.emarketstorage.it is registered blocked" in (
        shh.skip_reason(EMARKET_2, path=registry) or ""
    )

    shh.probe_registry(allowlist=ALLOWLIST, fetch_status=fetch, now=NOW, path=registry)
    assert shh.load_registry(registry)["hosts"]["www.emarketstorage.it"]["consecutive_blocks"] == 2

    later = datetime(2026, 12, 6, tzinfo=UTC)
    reg = shh.probe_registry(
        allowlist=ALLOWLIST, fetch_status=_statuses({}), now=later, path=registry
    )
    entry = reg["hosts"]["www.emarketstorage.it"]
    assert entry["status"] == shh.STATUS_CLEAR and entry["cleared_at"] == later.isoformat()
    assert shh.blocked_entry(EMARKET, path=registry) is None


def test_probe_needs_two_urls_when_the_cdn_root_404s(registry: Path) -> None:
    shh.observe_block(KPN_1, 403, now=NOW, path=registry)
    root = "https://s202.q4cdn.com/886546970/"
    fetch = _statuses({root: 404, KPN_1: 403, KPN_2: 403})
    reg = shh.probe_registry(allowlist=ALLOWLIST, fetch_status=fetch, now=NOW, path=registry)
    entry = reg["hosts"]["s202.q4cdn.com/886546970"]
    assert entry["status"] == shh.STATUS_BLOCKED
    assert fetch.calls == [root, KPN_1, KPN_2]
    assert "root_status" not in entry
    assert shh.blocked_entry(OTHER_TENANT, path=registry) is None


def test_one_refused_file_with_a_live_root_is_not_a_block(registry: Path) -> None:
    shh.observe_block(OTHER_TENANT, 403, now=NOW, path=registry)
    fetch = _statuses({"https://s202.q4cdn.com/111111111/": 404, OTHER_TENANT: 403})
    reg = shh.probe_registry(allowlist=ALLOWLIST, fetch_status=fetch, now=NOW, path=registry)
    assert reg["hosts"]["s202.q4cdn.com/111111111"]["status"] == shh.STATUS_SUSPECT

    moved = _statuses({OTHER_TENANT: 404, "https://s202.q4cdn.com/111111111/": 200})
    reg = shh.probe_registry(allowlist=ALLOWLIST, fetch_status=moved, now=NOW, path=registry)
    assert reg["hosts"]["s202.q4cdn.com/111111111"]["status"] == shh.STATUS_CLEAR


def test_probe_network_error_keeps_status(registry: Path) -> None:
    shh.observe_block(EMARKET, 403, now=NOW, path=registry)
    reg = shh.probe_registry(
        allowlist=ALLOWLIST, fetch_status=lambda url: None, now=NOW, path=registry
    )
    entry = reg["hosts"]["www.emarketstorage.it"]
    assert entry["status"] == shh.STATUS_SUSPECT and entry["last_error"]


def _blocked(registry: Path) -> None:
    shh.observe_block(EMARKET, 403, now=NOW, path=registry)
    shh.observe_block(KPN_1, 403, now=NOW, path=registry)
    fetch = _statuses(
        {
            "https://www.emarketstorage.it/": 403,
            EMARKET: 403,
            KPN_1: 403,
            KPN_2: 403,
            "https://s202.q4cdn.com/886546970/": 404,
        }
    )
    shh.probe_registry(allowlist=ALLOWLIST, fetch_status=fetch, now=NOW, path=registry)


def test_finding_escalates_for_buy_tier_names_with_alternative(registry: Path) -> None:
    _blocked(registry)
    later = datetime(2026, 12, 9, 12, tzinfo=UTC)
    rows = shh.ops_findings(
        shh.load_registry(registry),
        allowlist=ALLOWLIST,
        tiers={"KPN.AS": "library buy tier (aex)"},
        now=later,
    )
    assert len(rows) == 1
    row = rows[0]
    assert row["title"] == shh.TITLE and row["severity"] == "warn"
    assert row["auto_fixable"] is False
    assert row["summary"].startswith("Investment-used names affected: KPN.AS")
    assert "filings.xbrl.org" in row["summary"] and "PR #1529" in row["summary"]
    assert "www.emarketstorage.it: HTTP 403 for 4 days" in row["summary"]
    assert "tickers: KPN.AS [library buy tier (aex)] | www.emarketstorage.it" in row["summary"]


def test_finding_without_investment_names_and_none_when_clear(registry: Path) -> None:
    _blocked(registry)
    rows = shh.ops_findings(shh.load_registry(registry), allowlist=ALLOWLIST, tiers={}, now=NOW)
    assert "No holding or buy-tier name is affected" in rows[0]["summary"]
    assert shh.ops_findings({"hosts": {}}, now=NOW) == []
    assert "Companies House" in shh._alternative("BARC.L")
    assert "SEC" in shh._alternative("AAPL")


def test_ops_monitor_check_probes_and_persists(
    registry: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import inspect

    from value_investor.ops_monitor import check_source_host_health, collect_ops_findings

    shh.observe_block(EMARKET, 403, now=NOW, path=registry)
    monkeypatch.setattr(filings, "load_ir_url_allowlist", lambda **_kw: {"AZM.MI": [EMARKET]})
    data = tmp_path / "data"
    data.mkdir()
    (data / "decision_input_inventory.json").write_text(
        json.dumps({"rows": [], "holdings": ["AZM.MI"]}), encoding="utf-8"
    )
    fetch = _statuses({"https://www.emarketstorage.it/": 403, EMARKET: 403})
    rows = check_source_host_health(
        data_dir=data, registry_path=registry, fetch_status=fetch, now=NOW
    )
    assert [r.title for r in rows] == [shh.TITLE]
    assert rows[0].auto_fixable is False and rows[0].category == "ingest"
    assert "AZM.MI (holding" in rows[0].summary
    assert shh.load_registry(registry)["last_probe_at"] == NOW.isoformat()
    assert "check_source_host_health" in inspect.getsource(collect_ops_findings)


def test_ops_monitor_check_empty_registry_makes_no_calls(registry: Path) -> None:
    from value_investor.ops_monitor import check_source_host_health

    fetch = _statuses({})
    assert check_source_host_health(registry_path=registry, fetch_status=fetch, now=NOW) == []
    assert fetch.calls == []


def _http_error(url: str, code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(url, code, "Forbidden", {}, io.BytesIO(b""))  # type: ignore[arg-type]


def test_user_agent_for_emarketstorage_is_browser_like() -> None:
    ua = filings.user_agent_for_url(EMARKET)
    assert ua != filings.USER_AGENT
    assert "Mozilla" in ua
    assert filings.user_agent_for_url(KPN_1) == filings.USER_AGENT


def test_fetch_shell_blocks_body_detects_auth_portal_html() -> None:
    html = b"<!DOCTYPE html><title trspan=\"authPortal\">Authentication portal</title>"
    assert filings.fetch_shell_blocks_body(html, EMARKET)
    assert not filings.fetch_shell_blocks_body(b"%PDF-1.4", EMARKET)


def test_probe_status_uses_browser_ua_for_emarket(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    class _Resp:
        status = 200

        def read(self, n: int = -1) -> bytes:
            return b"%PDF-1.4 test"

        def __enter__(self):
            return self

        def __exit__(self, *args: Any) -> bool:
            return False

    def fake_open(request: urllib.request.Request, *, timeout: int = 0) -> _Resp:
        seen.append(request.get_header("User-agent"))
        return _Resp()

    monkeypatch.setattr(urllib.request, "urlopen", fake_open)
    assert shh.probe_status(EMARKET) == 200
    assert seen and seen[0] != filings.USER_AGENT


def test_fetch_filing_body_records_refusals_and_skips_blocked_hosts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def refuse(url: str, **_kw: Any) -> bytes:
        calls.append(url)
        raise _http_error(url, 403)

    monkeypatch.setattr(filings, "_http_get", refuse)
    assert filings.fetch_filing_body(EMARKET) is None
    entry = shh.load_registry()["hosts"]["www.emarketstorage.it"]
    assert entry["status"] == shh.STATUS_SUSPECT and entry["blocked_urls"] == [EMARKET]

    fetch = _statuses({"https://www.emarketstorage.it/": 403, EMARKET: 403})
    shh.probe_registry(allowlist=ALLOWLIST, fetch_status=fetch, now=NOW)
    calls.clear()
    assert filings.fetch_filing_body(EMARKET_2) is None
    assert calls == []


def test_ir_allowlist_body_fetch_skips_blocked_host_without_retries(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fetch = _statuses({"https://www.emarketstorage.it/": 403, EMARKET: 403})
    shh.observe_block(EMARKET, 403, now=NOW)
    shh.probe_registry(allowlist=ALLOWLIST, fetch_status=fetch, now=NOW)

    attempts: list[str] = []
    monkeypatch.setattr(
        filings,
        "_fetch_ir_allowlist_body",
        lambda item, **_kw: (attempts.append(item["url"]), (None, None))[1],
    )
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {"BLOCK.MI": [EMARKET]}}), encoding="utf-8")
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    result = filings.refetch_ir_allowlist_filing_bodies(
        filings_dir, "BLOCK.MI", allowlist_path=allowlist_path
    )
    assert attempts == []
    index = json.loads((filings_dir / "filings_index.json").read_text())
    row = next(r for r in index["filings"] if r.get("url") == EMARKET)
    assert not row.get("unfetchable")
    assert any(r.get("outcome") == "host_blocked" for r in result.get("retry_log") or [])
