"""Offline tests for STI links.sgx.com → issuer IR fetch mirrors (L765)."""

from __future__ import annotations

import json
from unittest.mock import patch

from value_investor.research import source_host_health
from value_investor.research.filings import (
    _resolve_ir_allowlist_fetch_url,
    fetch_filing_body,
    fetch_filings_ir_allowlist,
    load_ir_url_allowlist,
)
from value_investor.research.sgx_issuer_mirror import (
    issuer_mirror_for_sgx_url,
    resolve_sgx_issuer_mirror_fetch_url,
)


def _sgx_host_blocked_only(url: str, **kwargs):
    if "links.sgx.com" in str(url or ""):
        return "blocked host"
    return None


def test_issuer_mirror_map_covers_c6l_sgx_fileopen_slugs():
    annual = issuer_mirror_for_sgx_url(
        "https://links.sgx.com/FileOpen/FS-fy2526.ashx?App=Announcement&FileID=888804"
    )
    assert annual and "singaporeair.com" in annual and "FS-fy2526.pdf" in annual


@patch("value_investor.research.source_host_health.skip_reason", side_effect=_sgx_host_blocked_only)
def test_resolve_sgx_mirror_when_sgx_host_blocked(_mock_skip):
    sgx = "https://links.sgx.com/1.0.0/corporate-announcements/U776Y0C8YROX8M8K/855378_1.%20UOL%201H2025_Final.pdf"
    fetch_url = resolve_sgx_issuer_mirror_fetch_url(sgx)
    assert "uol.com.sg" in fetch_url
    assert fetch_url == _resolve_ir_allowlist_fetch_url(sgx)


@patch("value_investor.research.source_host_health.skip_reason", return_value=None)
def test_resolve_keeps_sgx_when_host_clear(_mock_skip):
    sgx = "https://links.sgx.com/FileOpen/FS-fy2526.ashx?App=Announcement&FileID=888804"
    assert resolve_sgx_issuer_mirror_fetch_url(sgx) == sgx


def test_load_ir_allowlist_keeps_sgx_only_urls_for_mirrored_tickers():
    mapping = load_ir_url_allowlist()
    for ticker in ("C6L.SI", "U14.SI", "BS6.SI", "Y92.SI"):
        urls = mapping[ticker]
        assert all("links.sgx.com" in u for u in urls)
        assert not any("singaporeair.com" in u for u in urls)
        assert not any("uol.com.sg" in u for u in urls)
        assert not any("yzjship.com" in u for u in urls)
        assert not any("thaibev.com" in u for u in urls)


@patch("value_investor.research.source_host_health.skip_reason", side_effect=_sgx_host_blocked_only)
def test_fetch_allowlist_rows_unchanged_periods_when_sgx_blocked(_mock_skip, tmp_path):
    """Allowlist rows stay canonical SGX; only fetch URL rewrites to issuer mirror."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text('{"urls": {}}', encoding="utf-8")
    rows = fetch_filings_ir_allowlist("U14.SI", path=allowlist_path)
    assert len(rows) == 3
    assert all("links.sgx.com" in row["url"] for row in rows)
    assert sum(1 for row in rows if row["period"] == "annual") == 2
    assert sum(1 for row in rows if row["period"] == "interim") == 1
    annual_sgx = next(row for row in rows if "Annual%20Report%202025.pdf" in row["url"])
    fetch_url = _resolve_ir_allowlist_fetch_url(annual_sgx["url"])
    assert annual_sgx["url"] != fetch_url
    assert "uol.com.sg" in fetch_url


def test_fetch_filing_body_http_gets_mirror_when_sgx_registered_blocked(monkeypatch, tmp_path):
    """Production fetch_filing_body resolves before skip_reason; mirror host is fetched."""
    sgx = "https://links.sgx.com/FileOpen/FS-fy2526.ashx?App=Announcement&FileID=888804"
    mirror = issuer_mirror_for_sgx_url(sgx)
    assert mirror and "singaporeair.com" in mirror

    registry = tmp_path / "source_host_health.json"
    registry.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "hosts": {
                    "links.sgx.com": {
                        "status": "blocked",
                        "http_status": 403,
                        "first_seen": "2026-12-26T00:00:00+00:00",
                        "last_checked": "2026-12-26T00:00:00+00:00",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv(source_host_health.ENV_PATH, str(registry))
    source_host_health._cache.clear()

    fetched: list[str] = []

    def stub_http_get(url, **kwargs):
        fetched.append(str(url))
        return b""

    fetch_filing_body(sgx, http_get=stub_http_get)
    assert fetched == [mirror]
