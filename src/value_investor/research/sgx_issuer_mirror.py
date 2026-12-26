"""Issuer-IR mirrors for STI names when links.sgx.com is blocked from cloud / GitHub runners.

Keep canonical allowlist URLs on links.sgx.com; rewrite only at fetch time when the SGX
host is blocked in ``source_host_health`` (or would be skipped). Listedcompany.com path
mirrors return HTML shells and are not mapped here.
"""

from __future__ import annotations

import urllib.parse

SGX_HOST = "links.sgx.com"

# Validated issuer mirrors for the nine STI regression tickers (L765 / live-source ops-monitor).
_SGX_URL_TO_ISSUER_MIRROR: dict[str, str] = {
    # BS6.SI — Yangzijiang Shipbuilding (eng-20261013-01)
    "https://links.sgx.com/1.0.0/corporate-announcements/EXEMPATSYSZ0D0JI/882837_YZJ%20Shipbuilding%20-%20Annual%20Report%20FY2025.pdf": (
        "https://www.yzjship.com/Upload/ueditor/files/2026-04-16/ANNUALREPORT2025-800a197145c944b6b1f93e7185339d06.pdf"
    ),
    "https://links.sgx.com/1.0.0/corporate-announcements/THA0PLPKRMMPMCGD/839389_YZJ%20-%20Annual%20Report%20FY2024.pdf": (
        "https://www.yzjship.com/Upload/ueditor/files/2025-04-08/YZJAnnualReportFY2024-d47ef5ebb07f48738ccc32b7624b0ad4.pdf"
    ),
    # Y92.SI — Thai Beverage FY2025 FS (eng-20261013-09); FY2024 / 1HFY2025 remain SGX-only
    "https://links.sgx.com/1.0.0/corporate-announcements/XJHFB16NSXYU79R3/871645_THBEV_Annual_Report_2025_EN.pdf": (
        "https://investor.thaibev.com/storage/download/FS/20251126-thaibev-fs-fy2025-sgx.pdf"
    ),
    # U14.SI — UOL Group (eng-20261028-05)
    "https://links.sgx.com/1.0.0/corporate-announcements/IJ2GH7ZTV024QR4R/881833_UOL%20Group%20Limited%20-%20Annual%20Report%202025.pdf": (
        "https://www.uol.com.sg/wp-content/uploads/uol-reports/files/UOL-Annual-Report-2025.pdf"
    ),
    "https://links.sgx.com/1.0.0/corporate-announcements/KYC2VFOK44U16ZK6/838991_UOL%20Group%20Limited%20-%20Annual%20Report%202024.pdf": (
        "https://www.uol.com.sg/wp-content/uploads/uol-reports/files/UOL_Annual_Report_2024.pdf"
    ),
    "https://links.sgx.com/1.0.0/corporate-announcements/U776Y0C8YROX8M8K/855378_1.%20UOL%201H2025_Final.pdf": (
        "https://www.uol.com.sg/wp-content/uploads/uol-financial-results/1H2025_Financial_Results.pdf"
    ),
    # C6L.SI — Singapore Airlines IR CDN (eng-20261114-02)
    "https://links.sgx.com/FileOpen/FS-fy2526.ashx?App=Announcement&FileID=888804": (
        "https://www.singaporeair.com/content/dam/sia/web-assets/pdfs/about-us/information-for-investors/financial-results/FS-fy2526.pdf"
    ),
    "https://links.sgx.com/FileOpen/nr-q2fy2627.ashx?App=Announcement&FileID=911002": (
        "https://www.singaporeair.com/content/dam/sia/web-assets/pdfs/about-us/information-for-investors/financial-results/nr-q2fy2627.pdf"
    ),
    "https://links.sgx.com/FileOpen/slide-q2fy2526.ashx?App=Announcement&FileID=867072": (
        "https://www.singaporeair.com/content/dam/sia/web-assets/pdfs/about-us/information-for-investors/financial-results/slide-q2fy2526.pdf"
    ),
}

# Extra allowlist rows (issuer hosts) keyed by Yahoo ticker; SGX seeds stay in filings.py.
ISSUER_MIRROR_ALLOWLIST_BY_TICKER: dict[str, list[str]] = {
    "BS6.SI": [
        "https://www.yzjship.com/Upload/ueditor/files/2026-04-16/ANNUALREPORT2025-800a197145c944b6b1f93e7185339d06.pdf",
        "https://www.yzjship.com/Upload/ueditor/files/2025-04-08/YZJAnnualReportFY2024-d47ef5ebb07f48738ccc32b7624b0ad4.pdf",
    ],
    "Y92.SI": [
        "https://investor.thaibev.com/storage/download/FS/20251126-thaibev-fs-fy2025-sgx.pdf",
    ],
    "U14.SI": [
        "https://www.uol.com.sg/wp-content/uploads/uol-reports/files/UOL-Annual-Report-2025.pdf",
        "https://www.uol.com.sg/wp-content/uploads/uol-reports/files/UOL_Annual_Report_2024.pdf",
        "https://www.uol.com.sg/wp-content/uploads/uol-financial-results/1H2025_Financial_Results.pdf",
    ],
    "C6L.SI": [
        "https://www.singaporeair.com/content/dam/sia/web-assets/pdfs/about-us/information-for-investors/financial-results/FS-fy2526.pdf",
        "https://www.singaporeair.com/content/dam/sia/web-assets/pdfs/about-us/information-for-investors/financial-results/nr-q2fy2627.pdf",
        "https://www.singaporeair.com/content/dam/sia/web-assets/pdfs/about-us/information-for-investors/financial-results/slide-q2fy2526.pdf",
    ],
}


def _is_sgx_allowlist_url(url: str) -> bool:
    host = urllib.parse.urlparse(str(url or "").strip()).netloc.lower()
    return host == SGX_HOST or host.endswith(f".{SGX_HOST}")


def issuer_mirror_for_sgx_url(url: str) -> str | None:
    cleaned = str(url or "").strip()
    if not cleaned:
        return None
    return _SGX_URL_TO_ISSUER_MIRROR.get(cleaned)


def resolve_sgx_issuer_mirror_fetch_url(url: str) -> str:
    """When links.sgx.com is host-blocked, fetch the validated issuer mirror instead."""
    cleaned = str(url or "").strip()
    if not _is_sgx_allowlist_url(cleaned):
        return cleaned
    mirror = issuer_mirror_for_sgx_url(cleaned)
    if not mirror:
        return cleaned
    from value_investor.research import source_host_health as shh

    if not shh.skip_reason(cleaned):
        return cleaned
    return mirror


def sgx_mirror_candidate(url: str) -> str | None:
    """Compat hook for source_allowlist_reachability (PR #1758) — issuer mirror, not listedcompany."""
    return issuer_mirror_for_sgx_url(url)


def extra_allowlist_urls_for_ticker(ticker: str) -> list[str]:
    return list(ISSUER_MIRROR_ALLOWLIST_BY_TICKER.get(str(ticker or "").strip().upper()) or [])


__all__ = [
    "ISSUER_MIRROR_ALLOWLIST_BY_TICKER",
    "extra_allowlist_urls_for_ticker",
    "issuer_mirror_for_sgx_url",
    "resolve_sgx_issuer_mirror_fetch_url",
    "sgx_mirror_candidate",
]