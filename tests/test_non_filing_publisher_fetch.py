"""Offline checks that known news shells never yield filing bodies."""

from __future__ import annotations

import pytest

from value_investor.research.filings import (
    _is_euronext_non_filing_product_url,
    _is_non_filing_publisher_url,
    fetch_filing_body,
)

_NON_FILING_URLS = [
    "https://www.theglobeandmail.com/investing/markets/stocks/CKHUF/"
    "pressreleases/3571678/ck-hutchison-sets-august-board-meeting-to-"
    "approve-interim-results-and-consider-dividend/",
    "https://www.tipranks.com/news/company-announcements/"
    "xinyi-solar-sets-board-meeting-to-approve-interim-results-and-consider-dividend",
    "https://simplywall.st/stock/sehk/2331",
    "https://pluang.com/en/news-feed/laporan-tahunan-trip-com-group-2025",
    "https://www.globenewswire.com/news-release/2026/05/05/3287965/3080/en/"
    "tcom-investor-alert-trip-com-group-limited-securities-fraud-lawsuit.html",
    "https://scanx.trade/stock-market-news/companies/example/39555546",
    "https://www.ad-hoc-news.de/boerse/news/ueberblick/example/69787407",
]


@pytest.mark.parametrize("url", _NON_FILING_URLS)
def test_non_filing_publisher_url_rejected_before_network(url: str):
    assert _is_non_filing_publisher_url(url)


@pytest.mark.parametrize("url", _NON_FILING_URLS)
def test_fetch_filing_body_skips_non_filing_publisher_urls(url: str):
    assert fetch_filing_body(url) is None


def test_euronext_equity_product_shell_not_statutory_filing():
    url = "https://live.euronext.com/en/products/equities/FR0010123456/esg"
    assert _is_euronext_non_filing_product_url(url)


def test_globenewswire_pdf_download_not_blocked():
    pdf = "https://ml-eu.globenewswire.com/Resource/Download/d18b2bea-e144-44ea-9f53-71cd9cca8440"
    assert not _is_non_filing_publisher_url(pdf)
