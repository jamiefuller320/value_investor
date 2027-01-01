"""Primary regulatory filings for research memos (separate from Yahoo).

Memo-eligible names only. Yahoo remains the screening source; this module
collects primary filings for FINANCIAL REVIEW.

Regimes:
- ``uk_rns`` (FTSE / ``.L``): Ticker.app RNS API + Investegate via Google News
- ``sec_edgar`` (S&P 500 / bare US tickers): SEC EDGAR submissions + HTML bodies
- ``asx_announcements`` (ASX 200 / ``.AX``): Markit Digital JSON feed (direct PDFs) + Google News fallback
- ``euro_filings`` (EURO STOXX 50 / DAX / CAC): ESEF by LEI then name search, AMF open data (France OAM) for ``.PA`` / French LEIs, Cision newsroom RSS for mapped Stockholm issuers, Belgium official / Euronext Brussels for ``.BR``, Google News, IR allowlist, SEC 20-F/6-K when dual-listed
- ``tsx_announcements`` (TSX 60 / ``.TO``): SEDAR+ / issuer headlines via Google News

UK RNS headlines are tagged ``period=annual|interim|trading_update|other`` via
:classify_rns_headline`; SEC forms use annual/interim/other from form type.
Companies House rows also carry ``entity_type=consolidated|s838_holding|holding_disclosure|other``
so parent-company s.838 distributable-reserve stubs are not treated as group results.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import logging
import os
import re
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from html import unescape
from io import BytesIO
from pathlib import Path
from typing import Any

from value_investor.research import source_host_health
from value_investor.research.amf_direct import amf_eligible, fetch_filings_amf_direct
from value_investor.research.belgium_official import fetch_filings_belgium_official
from value_investor.research.cision_direct import cision_eligible, fetch_filings_cision_direct
from value_investor.research.hkex_direct import (
    drop_allowlist_rows_covered_by_hkex,
    fetch_filings_hkex_direct,
    is_hkex_ticker,
)
from value_investor.research.issuer_identifiers import resolve_lei

logger = logging.getLogger(__name__)

USER_AGENT = "value-investor-research/0.1 (+filings)"
# Some IR hosts (CONSOB eMarket STORAGE) answer 403 to the ingest User-Agent but serve
# PDFs to a normal browser UA — not a missing Referer or rate limit (cloud VM probe).
_BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)
_BROWSER_USER_AGENT_HOST_SUFFIXES = ("emarketstorage.it",)


def user_agent_for_url(url: str | None) -> str:
    """User-Agent for a filing URL; some hosts block the ingest bot label only."""
    parsed = urllib.parse.urlparse(str(url or "").strip())
    host = (parsed.hostname or "").lower()
    if any(
        host == suffix or host.endswith(f".{suffix}")
        for suffix in _BROWSER_USER_AGENT_HOST_SUFFIXES
    ):
        return _BROWSER_USER_AGENT
    return USER_AGENT


# Third-party news / quote shells indexed via Google News — never statutory filings.
_NON_FILING_PUBLISHER_HOST_SUFFIXES = (
    "ad-hoc-news.de",
    "pluang.com",
    "scanx.trade",
    "simplywall.st",
    "theglobeandmail.com",
    "tipranks.com",
)


def _is_non_filing_publisher_url(url: str | None) -> bool:
    """True for known news-aggregator hosts and GNW press-release HTML (not PDF)."""
    text = str(url or "").strip()
    if not text:
        return False
    lower = text.lower()
    if "globenewswire.com/news-release/" in lower:
        return True
    parsed = urllib.parse.urlparse(lower)
    host = (parsed.hostname or "").lower()
    if not host:
        return False
    return any(
        host == suffix or host.endswith(f".{suffix}")
        for suffix in _NON_FILING_PUBLISHER_HOST_SUFFIXES
    )


def fetch_shell_blocks_body(raw: bytes, url: str | None) -> bool:
    """True when a 2xx body is an HTML WAF/login shell rather than a filing."""
    if not raw or raw[:4] == b"%PDF":
        return False
    path = urllib.parse.urlparse(str(url or "")).path.lower()
    if not (path.endswith(".pdf") or path.endswith(".xhtml") or path.endswith(".html")):
        return False
    head = raw[:4096].decode("utf-8", errors="replace").lower()
    if not head.lstrip().startswith("<!"):
        return False
    # emarketstorage returns 200 with an SSO portal; other edges return explicit 403 HTML.
    needles = (
        "authentication portal",
        "403 forbidden",
        "request forbidden by administrative rules",
    )
    return any(needle in head for needle in needles)


FILINGS_LOOKBACK_DAYS = 800  # ~2.2 years — cover annual + several interims
# When lookback drops every official ESEF package (aggregator lag), keep this
# many latest distinct period-ends so identity still yields a current annual.
ESEF_OFFICIAL_ANNUAL_FLOOR = 2
FILINGS_MAX_ITEMS = 40
FILINGS_BODY_MAX_CHARS = 80_000
# Lead narrative kept from the start; depth sections are spliced from later pages.
_PDF_DEPTH_LEAD_CHARS = 28_000
_PDF_DEPTH_SECTION_CHARS = 6_000
_PDF_DEPTH_MAX_SECTIONS = 8
_PDF_EXTRACT_MAX_PAGES = 200
CH_OCR_MAX_PAGES = int(os.environ.get("COMPANIES_HOUSE_OCR_MAX_PAGES", "12"))
CH_OCR_DPI = int(os.environ.get("COMPANIES_HOUSE_OCR_DPI", "150"))
TICKER_API_BASE = "https://api.tickerapp.net/v2"
DEFAULT_IR_URLS_PATH = Path("docs/data/research_ir_urls.json")
# Code-shipped IR URLs for tickers not yet in research_ir_urls.json (or needing extra decks).
_BUILTIN_IR_URLS: dict[str, list[str]] = {
    "HIK.L": [
        "https://www.hikma.com/media/wsnfgf3v/1-2025-annual-report.pdf",
        "https://www.hikma.com/media/etij3sft/hikma-pharmaceuticals-plc-2025-full-year-results-combined-press-release-vfinal.pdf",
        # eng-20261206-05: FY results deck — segment/OCF slides missing from press-release PDF alone.
        "https://www.hikma.com/media/d54itxkb/hikma-pharmaceuticals-plc-2025-fy-presentation-vfinal-260226.pdf",
        "https://www.hikma.com/media/5nyls5gx/hikma-2025-interim-results-presentation-07-aug-2025.pdf",
        "https://www.hikma.com/media/1u2besjf/april-2026-trading-update-vfinal.pdf",
    ],
    # eng-20261224-02: ftse350 HLN.L igc-20261224-01 — 0 refetch (empty IR allowlist); LSE RNS + SEC 20-F.
    "HLN.L": [
        "https://www.rns-pdf.londonstockexchange.com/rns/2433U_1-2026-2-24.pdf",
        "https://www.rns-pdf.londonstockexchange.com/rns/4443O_1-2026-7-29.pdf",
        "https://www.sec.gov/Archives/edgar/data/1900304/000110465926027443/hln-20251231x20f.htm",
        "https://www.rns-pdf.londonstockexchange.com/rns/4049F_1-2025-10-29.pdf",
    ],
    # eng-20261007-02: ftse350 HOC.L gap-closure had 0/0 refetch (empty IR allowlist); hochschildmining.com PDFs.
    "HOC.L": [
        "https://www.hochschildmining.com/media/ntek4iun/hm-plc-2025-ara-for-website.pdf",
        "https://www.hochschildmining.com/media/g15je1zy/1i_annual-results_-final-better-pdf.pdf",
        "https://www.hochschildmining.com/media/mfdmgodd/1b_annual-results_final.pdf",
        "https://www.hochschildmining.com/media/mzal0lnt/2b_h1-2026_final.pdf",
        "https://www.hochschildmining.com/media/zdejiy4h/1f_h1-2026_final.pdf",
    ],
    "ITV.L": [
        "https://www.itvplc.com/~/media/Files/I/ITV-PLC-V2/ITV%20Plc%202025%20FY%20Results%20Presentation.pdf",
        "https://www.itvplc.com/~/media/Files/I/ITV-PLC-V2/ITV%20Plc%20_%202025%20Interim%20Results%20Presentation.pdf",
        "https://www.itvplc.com/~/media/Files/I/ITV-PLC-V2/ITV%20Plc%20FY%202024%20Results%20Presentation%20-%2006032025.pdf",
        # Statutory FY25 accounts — filing-aligned FCF vs Yahoo/screen TTM (eng-20260918-15).
        "https://www.itvplc.com/~/media/Files/I/ITV-PLC-V2/downloads/annual-report-2025.pdf",
        # Live-path period gap — 2026 H1 statutory report + deck (held name).
        "https://www.itvplc.com/~/media/Files/I/ITV-PLC-V2/2026-IR/2026-half-year-results-materials/ITV-plc-2026-half-year-report.pdf",
        "https://www.itvplc.com/~/media/Files/I/ITV-PLC-V2/2026-IR/2026-half-year-results-materials/ITV-plc-2026-half-year-results-presentation.pdf",
        # Q1 2026 trading update — ad-revenue cyclicality when Yahoo quarterlies are empty.
        "https://www.itvplc.com/~/media/Files/I/ITV-PLC-V2/2026-IR/ITV%20Plc%20Q1%202026%20Trading%20Update.pdf",
    ],
    # eng-20261015-03: ftse350 KGF.L gap-closure had 0/0 refetch (empty IR allowlist); kingfisher.com PDFs.
    "KGF.L": [
        "https://www.kingfisher.com/~/media/Files/K/Kingfisher-Plc/Universal/investors/result-reports-presentation/2026/2526-annual-report-and-accounts.pdf",
        "https://www.kingfisher.com/~/media/Files/K/Kingfisher-Plc/Universal/investors/result-reports-presentation/2026/2026-half-year-results.pdf",
        "https://www.kingfisher.com/~/media/Files/K/Kingfisher-Plc/Universal/investors/result-reports-presentation/2026/2026-27-half-year-results-presentation.pdf",
    ],
    # eng-20261009-03: ftse350 JD.L gap-closure 0/3 refetch (empty IR allowlist; Investegate href <br> junk).
    "JD.L": [
        "https://www.jdplc.com/wp-content/uploads/2026/07/2026-Annual-Report-and-Accounts.pdf",
        "https://www.jdplc.com/wp-content/uploads/2026/05/20260507-2025_26-Full-year-results_RNS_vF.pdf",
        "https://www.jdplc.com/wp-content/uploads/2026/09/HY27-Results-Statement.pdf",
        "https://www.jdplc.com/wp-content/uploads/2026/08/20260820-2026_27-Q2-trading-statement_RNS_vF.pdf",
        "https://www.jdplc.com/wp-content/uploads/2026/07/20260121-2025_26-Q4-trading-update_RNS.pdf",
    ],
    # eng-20261019-01: ftse350 ICG.L gap-closure had 0/0 refetch (empty IR allowlist); icgam.com PDFs.
    "ICG.L": [
        "https://www.icgam.com/wp-content/uploads/2026/06/7jjrt92iiq5v-ICG-Annual-Report-and-Accounts-2026.pdf",
        "https://www.icgam.com/wp-content/uploads/2026/05/9w84jioef96t-ICG-FY26-RNS-1.pdf",
        "https://www.icgam.com/wp-content/uploads/2026/05/ki66dv27jijt-ICG-FY26-results-presentation.pdf",
        "https://www.icgam.com/wp-content/uploads/2025/11/ICG_H1-FY26-RNS.pdf",
        "https://www.icgam.com/wp-content/uploads/2025/11/ICG-H1-FY26-results-presentation_vF.pdf",
        "https://www.icgam.com/wp-content/uploads/2026/07/j6J3er5HwjJ1-RNS-Q1_FY27-Trading-Statement_vF.pdf",
    ],
    # eng-20261008-02: ftse350 IGG.L gap-closure had 0/0 refetch (empty IR allowlist); iggroup.com PDFs.
    "IGG.L": [
        "https://www.iggroup.com/~/media/Files/I/IG-Group/documents/investors/financial-results/results-reports-and-presentations/2026/annual-report-31-December-2025.pdf",
        "https://www.iggroup.com/~/media/Files/I/IG-Group/documents/investors/financial-results/results-reports-and-presentations/2025/annual-report-2025.pdf",
        "https://www.iggroup.com/~/media/Files/I/IG-Group/documents/investors/financial-results/results-reports-and-presentations/2026/ig-group-h1-2026-results-rns.pdf",
        "https://www.iggroup.com/~/media/Files/I/IG-Group/documents/investors/financial-results/results-reports-and-presentations/2026/ig-group-h1-2026-results-presentation.pdf",
        "https://www.iggroup.com/~/media/Files/I/IG-Group/documents/investors/financial-results/results-reports-and-presentations/2026/igg-cy25-results-presentation.pdf",
    ],
    # Live-path target — IMB index is own-shares/TVR; HY26 RNS was missing. IR hub is bot-gated.
    "IMB.L": [
        "https://www.rns-pdf.londonstockexchange.com/rns/8727D_1-2026-5-11.pdf",
    ],
    # eng-20261213-03: legacy photo-me.co.uk IR PDFs use a broken TLS cert; me-group.com paths serve.
    "MEGP.L": [
        "https://me-group.com/wp-content/uploads/2026/03/ME-Group-Annual-Report-2025.pdf",
        "https://me-group.com/wp-content/uploads/2026/03/ME-Group-2025-Annual-Results.pdf",
        "https://me-group.com/wp-content/uploads/2026/03/ME-Group-2025-Annual-Results-Presentation.pdf",
        "https://me-group.com/wp-content/uploads/2026/06/260601-ME-Group-Trading-Update.pdf",
        "https://me-group.com/wp-content/uploads/2026/07/260713-ME-Group-2026-Interim-Results-RNS-FINAL.pdf",
        "https://me-group.com/wp-content/uploads/2026/07/260713-ME-Group-2026-Interim-Results-Presentation.pdf",
        "https://me-group.com/wp-content/uploads/2025/02/ME-Group-Annual-Report-2024.pdf",
    ],
    "MGNS.L": [
        "https://d3s3eeezfmyz8l.cloudfront.net/pdfs/MSG-FY-2025-presentation_2026-03-16-145529_wjhq.pdf",
        "https://d3s3eeezfmyz8l.cloudfront.net/pdfs/FY-2025-RNS-FINAL.pdf",
        "https://d3s3eeezfmyz8l.cloudfront.net/pdfs/MSG_HY26_Presentation_FINAL_22072026.pdf",
        "https://d3s3eeezfmyz8l.cloudfront.net/pdfs/HY2026-V12-220726-FINAL.pdf",
        "https://d3s3eeezfmyz8l.cloudfront.net/pdfs/PPT-HY2025-FINAL.pdf",
        "https://d3s3eeezfmyz8l.cloudfront.net/pdfs/HY-2025-RNS-FINAL.pdf",
    ],
    "GFTU.L": [
        "https://www.graftonplc.com/~/media/Files/G/Grafton-Group/2025%20FULL%20YEAR%20RESULTS%20march%202026/Grafton-Group%20plc-Final%20Results-31-December-2025-FINAL.pdf",
        "https://www.graftonplc.com/~/media/Files/G/Grafton-Group/2025%20FULL%20YEAR%20RESULTS%20march%202026/Grafton-Group%20plc-Final-Results-2025-Presentation-FINAL.pdf",
        "https://www.graftonplc.com/~/media/Files/G/Grafton-Group/2025%20FULL%20YEAR%20RESULTS%20march%202026/Grafton-Annual-Report-2025.pdf",
        "https://www.graftonplc.com/~/media/Files/G/Grafton-Group/Grafton%20CME26%20all%20docs/Grafton_CME26_Full_Presentation_FINAL_website.pdf",
        "https://www.graftonplc.com/~/media/Files/G/Grafton-Group/trading%20updates%202026/Trading_Update_July_2026_Final.pdf",
        "https://www.graftonplc.com/~/media/Files/G/Grafton-Group/2025%20HYR/Grafton%20Group%20plc%20-%20Interim%20Results%20-%2030%20June%202025%20Final.pdf",
    ],
    "FGP.L": [
        "https://www.firstgroupplc.com/~/media/Files/F/Firstgroup-Plc/reports-and-presentations/presentation/260618-firstgroup-plc-fy-2026-results-presentation.pdf",
        # FY2026 statutory annual report — APM glossary + note reconciliations (eng-20260927-03).
        "https://www.firstgroupplc.com/~/media/Files/F/Firstgroup-Plc/reports-and-presentations/annual-report/260701-firstgroup-plc-annual-report-and-accounts-2026.pdf",
        "https://www.firstgroupplc.com/~/media/Files/F/Firstgroup-Plc/reports-and-presentations/presentation/firstgroup-plc-fy-2025-results-presentation.pdf",
        "https://www.firstgroupplc.com/~/media/Files/F/Firstgroup-Plc/reports-and-presentations/presentation/251118-firstgroup-plc-h1-2026-results-presentation.pdf",
        "https://www.firstgroupplc.com/~/media/Files/F/Firstgroup-Plc/reports-and-presentations/press-release/firstgroup-plc-h1-2026-results.pdf",
    ],
    # eng-20260923-09: TRST.L gap-closure had 0/0 refetch (no IR allowlist); issuer PDFs on ctfassets.
    "TRST.L": [
        "https://downloads.ctfassets.net/wonkqgvit51x/3ZteL0rrKrX9tFmBauBuPX/010202ae42bdac8e876e0f28384bcc88/Trustpilot_Annual_Report_2025_FINAL.pdf",
        "https://assets.ctfassets.net/wonkqgvit51x/2WWj44BFNmKw9G8YtHr2dh/dc1d227af7d4da701b02237c52bf299f/Trustpilot_-_FY_2025_-_Prelims_FINAL.pdf",
        "https://assets.ctfassets.net/wonkqgvit51x/6QmrQNW4amCt0091L7NaB6/3190aab8a78d51e4a333b5589e91fac4/FY25_Investor_presentation_FINAL_2.pptx.pdf",
        "https://images.ctfassets.net/wonkqgvit51x/54xred4udXVr4NktIfZGQd/472c8ba6301bb3a312644b5c78cabc5e/FY25_Trading_Update_FINAL__1_.pdf",
        "https://assets.ctfassets.net/wonkqgvit51x/4Bu64w8O1N70GkDYTswhfX/1271472bb018cd9b1acf95b6d2d72984/Trustpilot_-_H1-26_Results_FINAL.pdf",
    ],
    # ftse_smallcap IWB blocker — BOOT.L parked unfetchable_iwb; CH PDFs fail but henryboot.co.uk statutory PDFs fetch.
    "BOOT.L": [
        "https://www.henryboot.co.uk/media/qlhercoe/32783-henry-boot-ar2025-interactive.pdf",
        "https://www.henryboot.co.uk/media/fv0nuosu/32326-henry-boot-ar2024-web.pdf",
        "https://www.henryboot.co.uk/media/tqvbhcvt/interim-results-25_main.pdf",
    ],
    # eng-20261210-05: ftse350 BNZL.L buy-tier no_key_bodies — Investegate listing is buyback/TVR
    # noise with zero annual rows; bunzl.com statutory pack + FCA NSM annual report fetch.
    "BNZL.L": [
        "https://www.bunzl.com/media/lm2jwlft/financial-statements-2025.pdf",
        "https://data.fca.org.uk/artefacts/NSM/DirectUpload/NI-000140907/reports/213800Q1Q9DV4L78UM09-2025-12-31-T01.xhtml",
    ],
    # eng-20261106-01: ftse350 BARC.L intensive pin had 0 refetch (empty IR allowlist); home.barclays statutory PDFs.
    "BARC.L": [
        "https://home.barclays/content/dam/home-barclays/documents/investor-relations/reports-and-events/annual-reports/2025/Barclays-PLC-Annual-Report-2025.pdf",
        "https://home.barclays/content/dam/home-barclays/documents/investor-relations/ResultAnnouncements/H12026Results/H126-Barclays-PLC-6-K.pdf",
        "https://home.barclays/content/dam/home-barclays/documents/investor-relations/ResultAnnouncements/H12026Results/Q226-BPLC-Results-RA.pdf",
    ],
    # eng-20261110-08: ftse350 BGEO.L buy-tier body-lag sweep had empty IR allowlist; Lion Finance Group PDFs.
    "BGEO.L": [
        "https://ramad.bog.ge/s3/BogGroup/49872-Lion-Finance-Group-AR-25.pdf",
        "https://ramad.bog.ge/s3/BogGroup/Lion-Finance-Group-publishes-Annual-Report-2025-003.pdf",
    ],
    # eng-20261110-08: ftse350 IAG.L buy-tier body-lag sweep — iairgroup.com FY2025 statutory PDF.
    "IAG.L": [
        "https://www.iairgroup.com/media/ktnlp1jx/iag-annual-report-and-accounts-2025.pdf",
    ],
    # eng-20261030-03: ftse350 KIE.L buy-tier unwired — no filings index; kier.co.uk statutory PDFs.
    "KIE.L": [
        "https://www.kier.co.uk/media/3lvnd42r/kier-ar2025.pdf",
        "https://www.kier.co.uk/media/a24baq5w/hy25-interim-results.pdf",
        "https://www.kier.co.uk/media/d5kag4pk/hy26-interim-results.pdf",
        "https://www.kier.co.uk/media/3j5ht5c5/hy25-presentation-final2.pdf",
    ],
    # eng-20261030-03: ftse350 JMAT.L buy-tier unwired — no filings index; matthey.com statutory PDFs.
    "JMAT.L": [
        "https://matthey.com/documents/d/guest/jma014_full",
    ],
    # eng-20261025-05: ftse_smallcap ENQ.L gap-closure had empty IR allowlist; FY/H1 statutory PDFs on enquest.com.
    "ENQ.L": [
        "https://www.enquest.com/fileadmin/content/Annual_Reports/Annual_Report_2025/50243_EnQuest_Annual_Report_2025.pdf",
        "https://www.enquest.com/fileadmin/content/press_release_pdfs/2026/EnQuest_ARA25_RNS_vF.pdf",
        "https://www.enquest.com/fileadmin/content/press_release_pdfs/2026/EnQuest_2025_Full_Year_Results_vFinal.pdf",
        "https://www.enquest.com/fileadmin/content/press_release_pdfs/2026/EnQuest_HY26_Results_Combined_vF.pdf",
    ],
    # eng-20261117-03: ftse_smallcap CNE.L buy-tier no_key_bodies — Investegate index is Form 8.3 noise only;
    # capricornenergy.com FY2025/2024 AR + H1 2026 interim statutory PDFs fetch.
    "CNE.L": [
        "https://www.capricornenergy.com/media/foop2124/capricorn_ar25_final.pdf",
        "https://www.capricornenergy.com/media/qqogvtdy/capricorn-energy-ar-2024.pdf",
        "https://www.capricornenergy.com/media/cgoiklie/capricorn-energy-plc-interim-results-2026.pdf",
    ],
    # eng-20261120-02: ftse_smallcap LSL.L buy-tier no_key_bodies — Investegate has H1 RNS bodies but
    # zero annual rows; lslps.co.uk /uploads/media_file/ statutory AR PDFs fetch (interim via RNS).
    "LSL.L": [
        "https://www.lslps.co.uk/uploads/media_file/Annual%20Report%202025.pdf",
        "https://www.lslps.co.uk/uploads/media_file/Annual%20report%202024.pdf",
    ],
    # eng-20261104-01: AIM leftover PAF.L parked unfetchable_iwb. Integrated annual report
    # for the year ended 30 June 2026. Bare GET is Cloudflare 403; fetch needs the IR Referer.
    "PAF.L": [
        "https://www.panafricanresources.com/wp-content/uploads/2026/09/Pan-African-Resources-integrated-annual-report-2026.pdf",
    ],
    # eng-20261214-01: AIM leftover ASY.L parked unfetchable_iwb. Companies House annual
    # account PDFs fail extraction; andrews-sykes.com/wp-content/uploads statutory AR PDFs fetch
    # (investor hub is Cloudflare-gated; bare GET on direct upload paths works).
    "ASY.L": [
        "https://www.andrews-sykes.com/wp-content/uploads/2026/05/ASG-annual-report-2025.pdf",
        "https://www.andrews-sykes.com/wp-content/uploads/2025/05/ASG-annual-report-2024.pdf",
        "https://www.andrews-sykes.com/wp-content/uploads/2025/04/Andrews-Sykes-AR2023-indexed-linked.pdf",
    ],
    # eng-20261102-01: ftse350 EZJ.L gap-closure had empty IR allowlist (0 refetch); Q4 CDN issuer PDFs.
    "EZJ.L": [
        "https://s203.q4cdn.com/522538739/files/doc_financials/2025/ar/easyJetARA25_DIGITAL_sm.pdf",
        "https://s203.q4cdn.com/522538739/files/doc_financials/2025/q4/FY25-RNS.pdf",
        "https://s203.q4cdn.com/522538739/files/doc_financials/2025/q4/FY25-Investor-Presentation-vf.pdf",
        "https://s203.q4cdn.com/522538739/files/doc_financials/2026/q2/1-HY26-Combined-RNS-FINAL.pdf",
        "https://s203.q4cdn.com/522538739/files/doc_financials/2026/q2/3-H126-Investor-Presentation-vf.pdf",
    ],
    # eng-20261105-01: ftse350 RKT.L gap-closure had empty IR allowlist (0 refetch); reckitt.com Contentstack CDN.
    "RKT.L": [
        "https://eu-assets.contentstack.com/v3/assets/blt93c8bc7a598af9f0/blt3a6f2cd6ab14bf47/69c2b35aa17ac75c0a18f6f2/Reckitt_Annual_Report_and_Accounts_2025_(2).pdf",
        "https://eu-assets.contentstack.com/v3/assets/blt93c8bc7a598af9f0/blt1a1c57bc86611bdf/69c2a423de510e75f7c99854/reckitt-fy-2025-results-announcement.pdf",
        "https://eu-assets.contentstack.com/v3/assets/blt93c8bc7a598af9f0/bltff6ca84d2437f204/6989ec3f8b35d03c92ec6c79/reckitt-rns-hy-2025.pdf",
        "https://eu-assets.contentstack.com/v3/assets/blt93c8bc7a598af9f0/blt95cf941f3c07d9ff/6a6987914fedb5b67f067a59/Reckitt_RNS_H1_2026_Final_Signed.pdf",
        "https://eu-assets.contentstack.com/v3/assets/blt93c8bc7a598af9f0/blta7c90c34aecde716/699eaa94f855a500087abc10/reckitt-q3-2025-rns.pdf",
        "https://eu-assets.contentstack.com/v3/assets/blt93c8bc7a598af9f0/blt11d765003a0859f4/6ae03fb7c163f70b4f5cb85f/Reckitt_RNS_Q3_2026.pdf",
    ],
    # ftse_smallcap IWB blocker — MER.L parked unfetchable_iwb; CH PDFs fail but mearsgroup.co.uk statutory PDFs fetch.
    "MER.L": [
        "https://www.mearsgroup.co.uk/media/jc1hix2m/mears-group-plc-annual-report-and-accounts-2025.pdf",
        "https://www.mearsgroup.co.uk/media/4mape5as/mears-group-plc-annual-report-and-accounts-20242.pdf",
        "https://www.mearsgroup.co.uk/media/q0zbvllk/mears-group-plc-half-year-results-2025.pdf",
    ],
    # ftse_smallcap IWB blocker — TPT.L parked unfetchable_iwb; CH PDFs fail but toppsgroup.com statutory PDFs fetch.
    "TPT.L": [
        "https://www.toppsgroup.com/media/3c2bwa1e/topps-group-annual-report-2025.pdf",
        "https://www.toppsgroup.com/media/4p1mmmbg/topps-tiles-ar2024-web.pdf",
        "https://www.toppsgroup.com/media/zbndsl2b/2025-interims.pdf",
    ],
    # ftse_smallcap IWB blocker — APTD.L parked unfetchable_iwb; CH PDFs fail but aptitudesoftware.com ESEF/PDFs fetch.
    "APTD.L": [
        "https://www.aptitudesoftware.com/wp-content/uploads/reports/2138009VHA1WI2VKMA28-2025-12-31-T01.xhtml",
        "https://www.aptitudesoftware.com/wp-content/uploads/Annual-Report.pdf",
        "https://www.aptitudesoftware.com/wp-content/uploads/2024-H1-results-presentation-FINAL-PDF.pdf",
    ],
    # ftse_smallcap IWB blocker — DFS.L parked unfetchable_iwb; CH PDFs fail but dfscorporate.co.uk statutory PDFs fetch.
    "DFS.L": [
        "https://www.dfscorporate.co.uk/media/ckzjqq2k/fy25-preliminary-results.pdf",
        "https://www.dfscorporate.co.uk/media/qz5kd4bw/44642-dfs-ar-2024-web.pdf",
        "https://www.dfscorporate.co.uk/media/kftaxgtd/dfs-interim-report-h1-fy25.pdf",
    ],
    # ftse_smallcap IWB blocker — FOXT.L parked unfetchable_iwb; CH PDFs fail but foxtonsgroup.co.uk statutory PDFs fetch.
    "FOXT.L": [
        "https://www.foxtonsgroup.co.uk/sites/foxtons/files/2026-03/foxtons-annual-report-and-accounts-2025.pdf",
        "https://www.foxtonsgroup.co.uk/sites/foxtons/files/foxtons/investor-relations/results-centre/2024/foxtons-annual-report-and-accounts-2024.pdf",
        "https://www.foxtonsgroup.co.uk/sites/foxtons/files/foxtons/investor-relations/results-centre/2026/foxtons-group-plc-interim-results-2026.pdf",
    ],
    # ftse_smallcap IWB blocker — GLE.L parked unfetchable_iwb; CH PDFs fail but mjgleesonplc.com statutory PDFs fetch.
    "GLE.L": [
        "https://www.mjgleesonplc.com/media/11xbnc3y/mj-gleeson-ar-2025.pdf",
        "https://www.mjgleesonplc.com/media/h4he2vmc/mjgleeson-ar-2024-web.pdf",
        "https://www.mjgleesonplc.com/media/nwwdqr2z/results-for-the-half-year-ended-31-december-2024.pdf",
    ],
    # ftse_smallcap IWB blocker — REC.L parked unfetchable_iwb; CH PDFs fail but recordfg.com statutory PDFs fetch.
    "REC.L": [
        "https://recordfg.com/wp-content/uploads/2025/06/2025-Annual-Report-Record-plc-1.pdf",
        "https://recordfg.com/wp-content/uploads/2025/06/2024-Annual-Report-Record-plc.pdf",
        "https://recordfg.com/wp-content/uploads/2025/06/2024-Half-Year-Report-Record-plc.pdf",
    ],
    # ftse_smallcap IWB blocker — CLIG.L parked unfetchable_iwb; CH PDFs fail but clig.com statutory PDFs fetch.
    "CLIG.L": [
        "https://clig.com/wp-content/uploads/2026/09/Annual-Report-June-2026-City-of-London-Investment-Group-PLC.pdf",
        "https://clig.com/wp-content/uploads/2025/09/Annual-Report-June-2025-City-of-London-Investment-Group-PLC.pdf",
        "https://clig.com/wp-content/uploads/2026/02/City-of-London-Investment-Group-PLC-Interim-Dec-25.pdf",
    ],
    # aim buy-tier no_key_bodies — MPE.L has memo but RNS index misses statutory PDF bodies; mpevans.co.uk CDN fetch.
    "MPE.L": [
        "https://d1jgvns6wxbcsj.cloudfront.net/app/uploads/2026/03/25_03_25-annual-report.pdf",
        "https://d1jgvns6wxbcsj.cloudfront.net/app/uploads/2025/03/2025-03-25-annual-report-2024.pdf",
        "https://d1jgvns6wxbcsj.cloudfront.net/app/uploads/2025/09/2025-09-15-Interim-report.pdf",
    ],
    # aim buy-tier no_key_bodies — DOTD.L has memo but RNS index misses statutory PDF bodies; cdn.dotdigitalgroup.com IR PDFs fetch.
    "DOTD.L": [
        "https://cdn.dotdigitalgroup.com/group/2025/11/Annual-report-2025.pdf",
        "https://cdn.dotdigitalgroup.com/group/2024/11/Annual-Report-2024.pdf",
        "https://cdn.dotdigitalgroup.com/group/2026/03/Interim-Results-Dec-2025.pdf",
    ],
    # aim buy-tier no_key_bodies — CAML.L has memo but RNS index misses statutory annual PDF bodies; centralasiametals.com S3 IR PDFs fetch.
    "CAML.L": [
        "https://wp-caml-2023.s3.eu-west-2.amazonaws.com/media/2025/12/CAML_AR25_WEB.pdf",
        "https://wp-caml-2023.s3.eu-west-2.amazonaws.com/media/2025/04/CAML-2024-Annual-Report.pdf",
        "https://wp-caml-2023.s3.eu-west-2.amazonaws.com/media/2026/08/CAML_H1_2026_results_paged-1.pdf",
    ],
    # aim buy-tier no_key_bodies — PEBB.L has memo but RNS index misses statutory annual PDF bodies; thepebblegroup.com IR PDFs fetch.
    "PEBB.L": [
        "https://www.thepebblegroup.com/application/files/7117/7505/8006/272947_Pebble_Group_AR_Interactive.pdf",
        "https://www.thepebblegroup.com/application/files/3417/4587/6836/270065_Pebble_ARA_2024_INTERACTIVE3_FINAL.pdf",
        "https://www.thepebblegroup.com/application/files/1717/8880/8359/The_Pebble_Group_-_HY_26_Results_Statement_-_07.09.2026.pdf",
    ],
    # aim buy-tier no_key_bodies — YNGN.L has memo but RNS index misses statutory annual/interim PDF bodies; youngs.co.uk IR PDFs fetch.
    "YNGN.L": [
        "https://www.youngs.co.uk/wp-content/uploads/2026/04/2025-Annual-Reports-and-Accounts.pdf",
        "https://www.youngs.co.uk/wp-content/uploads/2024/09/2024-annual-report-website-01-04-2024.pdf",
        "https://www.youngs.co.uk/wp-content/uploads/2026/04/HY26-Interim-Accounts.pdf",
    ],
    # eng-20261127-03: POLR.L buy-tier no_key_bodies — Investegate has interim RNS HTML only; polarcapital.co.uk static audited/interim PDFs fetch.
    "POLR.L": [
        "https://www.polarcapital.co.uk/static/documents/25_RNS_30.03.2025_Final_mJFpY0SkYp.pdf",
        "https://www.polarcapital.co.uk/static/documents/PCH_Final_Results_31-March-2024.pdf",
        "https://www.polarcapital.co.uk/static/documents/25_RNS_30.09.2024_Final_xqvcj9NChW.pdf",
    ],
    # euro_depth buy-tier deepen — representative periphery / STOXX names without ESEF hits.
    "ACKB.BR": [
        "https://www.avh.be/~/media/Files/A/avh/corp/annual-report-2025-UK/2025-AvH-annualreport_UK_A4.pdf",
        # Belgian regulated H1 2025 press release (VFB archive; avh.be results-centre is JS-only).
        "https://www.vfb.be/Media/Default/pdf/avh-halfjaarresultaten-2025-persbericht-20250829.pdf",
    ],
    # euro_depth buy-tier deepen — unmeasured AED.BR (ESEF index miss; IR PDF seed).
    "AED.BR": [
        "https://aedifica.eu/wp-content/uploads/2026/03/AEDIFICA-RA25_EN_2026-03-24b.pdf",
        "https://aedifica.eu/wp-content/uploads/2026/02/AED_CP2026_EN_FY-2025_2026-02-12d_BB.pdf",
    ],
    "AED": [
        "https://aedifica.eu/wp-content/uploads/2026/03/AEDIFICA-RA25_EN_2026-03-24b.pdf",
        "https://aedifica.eu/wp-content/uploads/2026/02/AED_CP2026_EN_FY-2025_2026-02-12d_BB.pdf",
    ],
    "UMI.BR": [
        "https://www.umicore.com/files/secure-documents/7cfa416e-e500-4fbd-a040-2b45c0575430.pdf",
        "https://www.umicore.com/files/secure-documents/8b39d7eb-8694-4c9b-9dfc-5b12a2d2cf81.pdf",
    ],
    "MELE.BR": [
        # Consolidated IFRS group annual report (not the Belgian parent statutory PDF).
        "https://media.melexis.com/-/media/files/documents/investor-relations/reports/annual-reports/en/2025-annual-report-melexis-en.pdf",
        "https://www.melexis.com/-/media/files/documents/investor-relations/2026/en/260204-melexis-q4-2025-investor-presentation.pdf?ts=20260205t0821293810",
        "https://www.melexis.com/-/media/files/documents/press-releases/2026/pr_eng_melexis_q4-2025.pdf?ts=20260203t1849342568",
        "https://www.melexis.com/-/media/files/documents/investor-relations/reports/statutory-reports/en/2024-statutory-report-melexis-en.pdf?ts=20250410t1351177737",
    ],
    "SHEL.L": [
        "https://www.sec.gov/Archives/edgar/data/1306965/000162828026017024/shel-20251231.htm",
        "https://www.sec.gov/Archives/edgar/data/1306965/000130696525000007/shel-20241231.htm",
        "https://www.sec.gov/Archives/edgar/data/1306965/000130696524000026/shel-20231231.htm",
        "https://www.sec.gov/Archives/edgar/data/1306965/000162828026031628/shellq120266-k.htm",
    ],
    "VOE.VI": [
        "https://www.voestalpine.com/group/static/sites/group/.downloads/en/publications-2025-26/2025-26-annual-report.pdf",
    ],
    # euro_depth IWB blocker — BAS.DE parked awaiting_periodic_report; FY2025 annual PDF.
    "BAS.DE": [
        "https://report.basf.com/2025/en/_assets/downloads/full-basf-report-2025-basf-ar25.pdf",
    ],
    "ESSITY-B.ST": [
        "https://assets.www.essity.com/essity/Annual-Report-2025-digital.pdf",
    ],
    # euro_depth zero_body stuck — HM-B.ST indexed bogus google_news (HM Prison /
    # Parliament) with 0 bodies; ESEF miss on Finance-AB LEI. Seed hmgroup.com
    # statutory PDFs so the next euro pin clears zero_body without a priority-slot divert.
    "HM-B.ST": [
        "https://hmgroup.com/wp-content/uploads/2026/03/HM-Group-Annual-and-sustainability-report-2025.pdf",
        "https://hmgroup.com/wp-content/uploads/2026/01/H-M-Hennes-Mauritz-AB-Full-year-report-2025.pdf",
        "https://hmgroup.com/wp-content/uploads/2026/09/H-M-Hennes-Mauritz-AB-Nine-month-report-2026.pdf",
        "https://hmgroup.com/wp-content/uploads/2026/06/H-M-Hennes-Mauritz-AB-Six-month-report-2026.pdf",
    ],
    "HM-B": [
        "https://hmgroup.com/wp-content/uploads/2026/03/HM-Group-Annual-and-sustainability-report-2025.pdf",
        "https://hmgroup.com/wp-content/uploads/2026/01/H-M-Hennes-Mauritz-AB-Full-year-report-2025.pdf",
        "https://hmgroup.com/wp-content/uploads/2026/09/H-M-Hennes-Mauritz-AB-Nine-month-report-2026.pdf",
        "https://hmgroup.com/wp-content/uploads/2026/06/H-M-Hennes-Mauritz-AB-Six-month-report-2026.pdf",
    ],
    # euro_depth IWB blocker — ASSA-B.ST parked awaiting_periodic_report; FY2025 English IR PDF.
    "ASSA-B.ST": [
        "https://www.assaabloy.com/group/en/documents/investors/annual-reports/2025/Annual%20Report%202025.pdf",
    ],
    "DOC.VI": [
        "https://www.doco.com/Portals/8/berichte/jahres-und-quartalsberichte/en/q4_2526.pdf",
        "https://www.doco.com/Portals/8/berichte/jahres-und-quartalsberichte/en/q4_2425.pdf",
    ],
    "VIG.VI": [
        "https://group.vig/media/kyij42ig/2025-vig-group-annual-report.pdf",
    ],
    # euro_depth IWB blocker — APAM.AS parked awaiting_periodic_report; FY2025 annual PDF.
    "APAM.AS": [
        "https://www.aperam.com/sites/default/files/documents/Aperam_AnnualReport_2025.pdf",
    ],
    # euro_depth unmeasured stuck — UNA.AS (Unilever N.V.): unilever.com PDFs 403 from datacenter
    # ingest (igc-20261005-02); SEC 20-F / half-year 6-K fetch like SHELL.AS (eng-20261120-03).
    "UNA.AS": [
        "https://www.unilever.com/files/unilever-annual-report-and-accounts-2025.pdf",
        "https://www.unilever.com/files/ir-q2-2025-full-announcement.pdf",
        "https://www.unilever.com/files/ir-q4-2025-full-announcement.pdf",
        "https://www.sec.gov/Archives/edgar/data/217410/000021741026000007/ul-20251231.htm",
        "https://www.sec.gov/Archives/edgar/data/217410/000021741025000041/ul-20250630.htm",
    ],
    "UNA": [
        "https://www.unilever.com/files/unilever-annual-report-and-accounts-2025.pdf",
        "https://www.unilever.com/files/ir-q2-2025-full-announcement.pdf",
        "https://www.unilever.com/files/ir-q4-2025-full-announcement.pdf",
        "https://www.sec.gov/Archives/edgar/data/217410/000021741026000007/ul-20251231.htm",
        "https://www.sec.gov/Archives/edgar/data/217410/000021741025000041/ul-20250630.htm",
    ],
    # euro_depth leftover awaiting_periodic_report — ADYEN.AS thin ESEF-only; brand.adyen.com PDFs.
    "ADYEN.AS": [
        "https://brand.adyen.com/api/asset/eyJjbGllbnRJZCI6bnVsbCwiaWQiOjEyMjMwOCwidGltZXN0YW1wIjoxNzc1NTY0MjQ0LCJ2ZXJzaW9uIjoxNzcyNjkwMjA3fQ:adyen:DEcCEo4XPo3eDfzj-fjMZ366g2pQkuoZMPARCHC5BoE/download",
        "https://brand.adyen.com/api/asset/eyJjbGllbnRJZCI6bnVsbCwiaWQiOjU2NjkxLCJ0aW1lc3RhbXAiOjE3NDEzNDgzNDEsInZlcnNpb24iOjE3NDEzNDgyMDV9:adyen:kj44Bpqibw5DHCvRHFCwtnzOuM88_WWzAKJ1odHfCfY/download",
        "https://brand.adyen.com/api/asset/eyJjbGllbnRJZCI6bnVsbCwiaWQiOjEzNjc2OSwidGltZXN0YW1wIjoxNzg2NjAzNzE2LCJ2ZXJzaW9uIjoxNzg2NjAzNzExfQ:adyen:XGlhBkieVPoOb5QUYl1kHKT87C66iBYXjr2Pk52kHIE/download",
    ],
    # eng-20261015-01: euro_depth PRX.AS awaiting_periodic_report — ESEF through FY2024; prosus.com PDFs.
    "PRX.AS": [
        "https://www.prosus.com/~/media/Files/P/prosus-corp-v2/results-reports-and-events-archive/annual-report/2026/fy2026-annual-report.pdf",
        "https://www.prosus.com/~/media/Files/P/prosus-corp-v2/results-reports-and-events-archive/annual-report/2025/fy2025-annual-report.pdf",
        "https://www.prosus.com/~/media/Files/P/prosus-corp-v2/results-reports-and-events-archive/latest-results/hy2026/hy2026-summary-consolidated-financial-statements.pdf",
    ],
    # aex leftover awaiting_periodic_report — s202.q4cdn.com/ir.kpn.com block cloud IPs;
    # FY2025 statutory annual via filings.xbrl.org ESEF (FY2024 backup annual for depth).
    "KPN.AS": [
        "https://filings.xbrl.org/549300YO0JZHAL7FVP81/2025-12-31/ESEF/NL/0/"
        "549300YO0JZHAL7FVP81-2025-12-31-1-en/reports/"
        "549300YO0JZHAL7FVP81-2025-12-31-1-en.html",
        "https://filings.xbrl.org/549300YO0JZHAL7FVP81/2024-12-31/ESEF/NL/0/"
        "KONI-2024-12-31-en/reports/KONI-2024-12-31-en.html",
    ],
    # aex parked leftover — eng-20261017-10: MT.AS unfetchable_iwb; corporate.arcelormittal.com is
    # Cloudflare-gated and cdn.arcelormittal.com PDFs 403 with ingest UA; SEC FY2025 20-F + H1 2026 6-K.
    "MT.AS": [
        "https://www.sec.gov/Archives/edgar/data/1243429/000124342926000020/mt-20251231.htm",
        "https://www.sec.gov/Archives/edgar/data/1243429/000124342926000072/arcelormittalform6-kjuly30.htm",
    ],
    # aex parked leftover — eng-20261020-01: ASML.AS unfetchable_iwb; asml.com annual-report hub is
    # Vercel/JS-only (empty body); SEC FY2025 20-F fetches for ir_allowlist deepen.
    "ASML.AS": [
        "https://www.sec.gov/Archives/edgar/data/937966/000162828026011378/asml-20251231.htm",
    ],
    # aex parked leftover — eng-20261021-02: ASM.AS awaiting_periodic_report; ESEF lag before FY2025
    # package is indexed; asm.com/media statutory PDFs fetch for ir_allowlist deepen.
    "ASM.AS": [
        "https://www.asm.com/media/3skhiimk/asm-2025-annual-report.pdf",
        "https://www.asm.com/media/3xpkxmck/statutory-interim-report-2025-text.pdf",
    ],
    # aex parked leftover — eng-20261103-01: SHELL.AS unfetchable_iwb; SEC FY2025 20-F + Q1 2026
    # quarterly 6-K fetch; shellq* slug needs Shell issuer tokens for IR title gate.
    "SHELL.AS": [
        "https://www.sec.gov/Archives/edgar/data/1306965/000162828026017024/shel-20251231.htm",
        "https://www.sec.gov/Archives/edgar/data/1306965/000162828026031628/shellq120266-k.htm",
    ],
    # euro_depth no_key_bodies — the indexed interim is a recirculated Wiener Börse
    # “AUSTRIAN POST Q1 2012” Google News hit with no body. Same assets.post.at
    # host as the FY2025 annual; Q1–3 2026 interim report (period end 30 Sep 2026).
    "POST.VI": [
        "https://assets.post.at/-/media/Dokumente/En/Investor-Relations/Geschaefts--und-Nachhaltigkeitsberichte/AustrianPost_Annual_Report_2025.pdf",
        "https://assets.post.at/-/media/Dokumente/En/Investor-Relations/Quartalsergebnisse/2026/Q1-3-2026/Q1-3-2026-Austrian-Post-Interim-Report.pdf",
    ],
    "OMV.VI": [
        "https://reports.omv.com/en/annual-report/2025/_assets/downloads/entire-omv-ar25.pdf",
    ],
    "NVG.LS": [
        "https://thenavigatorcompany.com/wp-content/uploads/2026/02/NVG_Divulgacao_Resultados_2025-1.pdf",
        "https://thenavigatorcompany.com/wp-content/uploads/2025/02/Navigator-l-Divulgacao_Resultados_2024.pdf",
    ],
    # euro_depth parked DQ7A.IR — eng-20260910-01: prior allowlist misattributed DCC plc PDF.
    # eng-20260912-01 / eng-20261111-01 / eng-20261114-01 / eng-20261115-01: donegaligroup.com
    # https TLS is reset from datacenter ingest; http serves PDFs; stale unfetchable flags on
    # live allowlisted rows must be cleared on refetch (igc-20260912-01 zero_body / skipped).
    "DQ7A.IR": [
        "http://www.donegaligroup.com/media/1316/donegal-investment-group-annual-report-financial-statements-310825-final.pdf",
        "http://www.donegaligroup.com/media/1314/stock-exchange-release-280225-final-v2.pdf",
    ],
    # dax spare unmeasured stuck — G1A.DE (GEA Group): ESEF/news discovery
    # repeatedly 0-improve with empty IR allowlist. Seed gea.com CDN statutory PDFs
    # on the spare factory path only (do not divert the euro_depth priority slot).
    "G1A.DE": [
        "https://cdn.gea.com/-/media/investors/annual-report/2025/annual-report-2025-en.pdf",
        "https://cdn.gea.com/-/media/investors/annual-report/2025/consolidated-financial-statements-2025-en.pdf",
        "https://cdn.gea.com/-/media/investors/events-and-releases/quarterly-reports/2026/q2-half-year/q2-26-half-yearly-statement-gea-group-ag-en.pdf",
        "https://cdn.gea.com/-/media/investors/events-and-releases/quarterly-reports/2026/q1/gea-q1-2026-en.pdf",
        "https://cdn.gea.com/-/media/investors/events-and-releases/quarterly-reports/2025/q3/gea-q3-2025-en.pdf",
    ],
    "G1A": [
        "https://cdn.gea.com/-/media/investors/annual-report/2025/annual-report-2025-en.pdf",
        "https://cdn.gea.com/-/media/investors/annual-report/2025/consolidated-financial-statements-2025-en.pdf",
        "https://cdn.gea.com/-/media/investors/events-and-releases/quarterly-reports/2026/q2-half-year/q2-26-half-yearly-statement-gea-group-ag-en.pdf",
        "https://cdn.gea.com/-/media/investors/events-and-releases/quarterly-reports/2026/q1/gea-q1-2026-en.pdf",
        "https://cdn.gea.com/-/media/investors/events-and-releases/quarterly-reports/2025/q3/gea-q3-2025-en.pdf",
    ],
    # euro_depth unmeasured stuck — OIZ.IR (Origin Enterprises): ESEF/news discovery
    # repeatedly 0-improve with empty IR allowlist. Seed originenterprises.com IR PDFs.
    "OIZ.IR": [
        "https://wp-origin-resources-2024.s3.eu-west-2.amazonaws.com/media/2025/10/Origin-Enterprises-Annual-Report-FY25.pdf",
        "https://wp-origin-resources-2024.s3.eu-west-2.amazonaws.com/media/2026/09/Origin-Enterprises-plc-Preliminary-Results-FY26.pdf",
        "https://wp-origin-resources-2024.s3.eu-west-2.amazonaws.com/media/2026/03/Origin-Enterprises-plc-Interim-Results-FY26-Presentation.pdf",
        "https://wp-origin-resources-2024.s3.eu-west-2.amazonaws.com/media/2026/06/Origin-Enterprises-plc-Q3-Trading-Update-11.06.26.pdf",
        "https://wp-origin-resources-2024.s3.eu-west-2.amazonaws.com/media/2025/11/Q1-FY26-Trading-Update.pdf",
    ],
    "OIZ": [
        "https://wp-origin-resources-2024.s3.eu-west-2.amazonaws.com/media/2025/10/Origin-Enterprises-Annual-Report-FY25.pdf",
        "https://wp-origin-resources-2024.s3.eu-west-2.amazonaws.com/media/2026/09/Origin-Enterprises-plc-Preliminary-Results-FY26.pdf",
        "https://wp-origin-resources-2024.s3.eu-west-2.amazonaws.com/media/2026/03/Origin-Enterprises-plc-Interim-Results-FY26-Presentation.pdf",
        "https://wp-origin-resources-2024.s3.eu-west-2.amazonaws.com/media/2026/06/Origin-Enterprises-plc-Q3-Trading-Update-11.06.26.pdf",
        "https://wp-origin-resources-2024.s3.eu-west-2.amazonaws.com/media/2025/11/Q1-FY26-Trading-Update.pdf",
    ],
    # euro_depth IWB blocker — EG7.IR parked unfetchable_iwb; prior allowlist misattributed C5H.IR hub.
    "EG7.IR": [
        "https://www.fbdgroup.com/sites/default/files/migrated/media/fbdgroup/files/2025_FBD_HOLDINGS_ANNUAL_REPORT.pdf",
        "https://www.fbdgroup.com/sites/default/files/2026-08/2026-half-year-results-statement.pdf",
    ],
    "NBA.LS": [
        "https://content.novabase.com/storage/uploads/relatorio-contas-novabase-2025-versao-ingles-nao-esef.pdf",
    ],
    # euro_depth parked KRX.IR — eng-20261019-02: awaiting_periodic_report; annual-report.kingspan.com
    # FY2025 financial statements PDF (KS_AR25_Web fails IR title_mismatch on ar25/web tokens).
    # kingspangroup.com Storyblok H1 2026 interim statement PDF.
    "KRX.IR": [
        "https://annual-report.kingspan.com/wp-content/uploads/2026/03/KS_AR25_Financial_Statements.pdf",
        "https://a.storyblok.com/f/289849314402549/x/202fe2e0ba/kgr-interim-statement-hy-2026.pdf",
    ],
    "KRX": [
        "https://annual-report.kingspan.com/wp-content/uploads/2026/03/KS_AR25_Financial_Statements.pdf",
        "https://a.storyblok.com/f/289849314402549/x/202fe2e0ba/kgr-interim-statement-hy-2026.pdf",
    ],
    # iseq20 parked GL9.IR — eng-20261022-01: awaiting_periodic_report; glanbia.com FY2025 annual + HY26 PDFs.
    "GL9.IR": [
        "https://www.glanbia.com/sites/glanbia-plc/files/glanbia/investors/annual-report/2026/Glanbia-Annual-Report-2025.pdf",
        "https://www.glanbia.com/sites/glanbia-plc/files/glanbia/investors/results-presentations/2026/Glanbia-HY26-Results.pdf",
    ],
    # euro_depth IWB blocker — JMT.LS parked awaiting_periodic_report; FY2025 entire annual PDF.
    "JMT.LS": [
        "https://reports.jeronimomartins.com/annual-report/2025/_assets/downloads/entire-jeronimomartins-ar25.pdf",
    ],
    # psi20 IWB blocker — GALP.LS parked awaiting_periodic_report; galp.com/corp IR PDFs.
    # IMR2025 ConsolidatedandIndividualFinancialStatements.pdf title-token fails
    # (concatenated slug). Use FY25 results + spaced 1H/1Q26 report filenames.
    "GALP.LS": [
        "https://www.galp.com/corp/Portals/0/Recursos/Inv_4Q25/Results_4Q25.pdf",
        "https://www.galp.com/corp/Portals/0/Recursos/Inv 2Q26/2Q26 Report.pdf",
        "https://www.galp.com/corp/Portals/0/Recursos/Inv 1Q26/1Q26 Report.pdf",
    ],
    # ibex35 IWB blocker — eng-20261013-05: REP.MC buy-tier no_key_bodies; google_news_euro
    # only indexed CNMV entity pages; repsol.com IR statutory PDFs (FY2025 + H1/2Q26).
    "REP.MC": [
        "https://www.repsol.com/content/dam/repsol-corporate/en_gb/accionistas-e-inversores/informes-anuales/2025/consolidated-annual-financial-report-2025.pdf",
        "https://www.repsol.com/content/dam/repsol-corporate/en_gb/accionistas-e-inversores/resultados/2026/2t/interim-consolidated-management-report-first-half-2026.pdf",
        "https://www.repsol.com/content/dam/repsol-corporate/en_gb/accionistas-e-inversores/resultados/2026/2t/periodic-public-information-2q26.pdf",
    ],
    # ibex35 IWB blocker — eng-20261113-05: LOG.MC awaiting_periodic_report; ESEF packs
    # period=other — logista.com/content/dam FY26 consolidated annual + H1 interim PDFs.
    "LOG.MC": [
        "https://www.logista.com/content/dam/documents/logista-corporate/economic-financial-information/financial-reports/en/Consolidated%20Report%20-%20Logista%20(English%20Version)%20FY26.pdf",
        "https://www.logista.com/content/dam/documents/logista-corporate/economic-financial-information/results-presentations/en/2026/Results%20Announcement%20H126.pdf",
    ],
    "MUV2.DE": [
        "https://www.munichre.com/content/dam/munichre/mrwebsiteslaunches/2025-annual-report/MunichRe-Group-Annual-Report-2025-en.pdf/_jcr_content/renditions/original./MunichRe-Group-Annual-Report-2025-en.pdf",
    ],
    # euro_depth buy-tier deepen — remaining unmeasured STOXX/periphery names (2026-08-27).
    "STR.VI": [
        "https://www.strabag.com/site/strabag-company-locale/get/params_E1717455665/2418307/Annual_and_Sustainability_Report_2025.pdf",
        "https://www.strabag.com/site/strabag-company-locale/get/params_E815001242/2418311/STRABAG_Annual%20Financial%20Report%202025_e.pdf",
    ],
    "VOLV-B.ST": [
        "https://www.volvogroup.com/content/dam/volvo-group/markets/master/news/2026/feb/Volvo-Group-Annual-Report-2025.pdf",
        "https://www.volvogroup.com/content/dam/volvo-group/markets/master/investors/reports-and-presentations/interim-reports/2025/volvo-group-q4-2025-eng.pdf",
    ],
    # omxs30 buy-tier deepen — eng-20261003-03: SAND.ST unmeasured — not on filings.xbrl.org; IR PDF seeds.
    "SAND.ST": [
        "https://www.annualreport.sandvik/en/2025/_assets/downloads/entire-en-svk-ar25.pdf",
        "https://www.sandvik.com/siteassets/investors/reports--presentations/interim-reports/2026/interim-report-second-quarter-2026.pdf",
    ],
    "SAND": [
        "https://www.annualreport.sandvik/en/2025/_assets/downloads/entire-en-svk-ar25.pdf",
        "https://www.sandvik.com/siteassets/investors/reports--presentations/interim-reports/2026/interim-report-second-quarter-2026.pdf",
    ],
    # omxs30 parked leftover — eng-20261021-09: NIBE-B.ST awaiting_periodic_report; not on
    # Cision; euro_filings/ESEF thin — seed nibegroup.com MFN-hosted statutory PDFs.
    "NIBE-B.ST": [
        "https://www.nibegroup.com/download/18.6de1034419d7225b18639e/1776148811225/GB-W-AR25-NIBE.pdf",
        "https://www.nibegroup.com/download/18.7a7a546d19c4da3cab34/1770881343351/12-2-GB-Q4-25.pdf",
    ],
    # omxs30 parked leftover — eng-20261026-04: LIFCO-B.ST awaiting_periodic_report; Cision
    # newsroom empty since 2023; lifco.se Next.js embeds network.s-z.se FY2025 annual PDF.
    "LIFCO-B.ST": [
        "https://network.s-z.se/app/uploads/sites/16/Lifco-annual-report-2025.pdf",
    ],
    # omxs30 buy-tier deepen — eng-20261003-03: SKF-B.ST — GLEIF may cache a non-filing subsidiary LEI; IR backup when ESEF misses.
    "SKF-B.ST": [
        "https://cdn.skfmediahub.skf.com/api/public/096ee325b273e74a/pdf_preview_medium/SKF_ASR_2025_ENG_locked_pdf_preview_medium.pdf",
    ],
    "SKF-B": [
        "https://cdn.skfmediahub.skf.com/api/public/096ee325b273e74a/pdf_preview_medium/SKF_ASR_2025_ENG_locked_pdf_preview_medium.pdf",
    ],
    "GVR.IR": [
        "https://glenveagh.ie/download/annual-report-and-accounts-2025",
    ],
    # euro_depth critical-path seed (2026-08-30) — thin/unmeasured + iwb body-fill.
    "PHIA.AS": [
        "https://www.results.philips.com/app/uploads/2026/04/Philips20F-2025.pdf",
        "https://www.sec.gov/Archives/edgar/data/313216/000162828026009469/philipsfullannualreport2.htm",
    ],
    "HEIA.AS": [
        "https://www.theheinekencompany.com/sites/heineken-corp/files/2025-12/heineken-nv-annual-report-interactive-2025.pdf",
        "https://www.theheinekencompany.com/sites/heineken-corp/files/2026-03/heineken-nv-bezoldigingsverslag-2025-uitsluitend-engelse-versie.pdf",
    ],
    "AKZA.AS": [
        "https://www.akzonobel.com/en/investors/results-center",
    ],
    "UCB.BR": [
        "https://www.ucb.com/sites/default/files/2026-03/UCB%20SA_Management%20Report_Statutory%20Acccounts%202025_EN.pdf",
        "https://reports.ucb.com/",
    ],
    # euro_depth thin_memo_counted_as_coverage — ageas.com is Cloudflare-gated; Contentful PDF + Euronext FY25.
    "AGS.BR": [
        "https://downloads.ctfassets.net/o6mf177wvfka/KuRHStfskhn2PLR18lgoi/efc6b1dcba3a29dab7da646009b0a2b1/Ageas-AR-ENG-FULL-25.pdf",
        "https://live.euronext.com/sites/default/files/company_press_releases/attachments/2026/02/25/cpr01_notified_EN_Results_FY25_003_25022026.pdf",
    ],
    # bel20 unmeasured stuck — eng-20261018-04: SOLB.BR indexed_without_body; ESEF/news discovery
    # repeatedly 0-improve with empty IR allowlist (igc-20260929-06). Seed solvay.com statutory PDFs.
    "SOLB.BR": [
        "https://www.solvay.com/sites/g/files/srpend616/files/2026-03/Solvay_Annual%20Integrated%20Report_2025_0.pdf",
        "https://www.solvay.com/sites/solvay_solvay/files/2026-07/2026Q2_Financialreport_EN_0.pdf",
        "https://www.solvay.com/sites/solvay_solvay/files/2026-05/2026Q1_Financialreport_EN.pdf",
    ],
    "SOLB": [
        "https://www.solvay.com/sites/g/files/srpend616/files/2026-03/Solvay_Annual%20Integrated%20Report_2025_0.pdf",
        "https://www.solvay.com/sites/solvay_solvay/files/2026-07/2026Q2_Financialreport_EN_0.pdf",
        "https://www.solvay.com/sites/solvay_solvay/files/2026-05/2026Q1_Financialreport_EN.pdf",
    ],
    # euro_depth critical-path unmeasured — BN.PA / EL.PA (system_gaps thin_memo_counted_as_coverage).
    # eng-20261118-01: igc-20260922-01 gaps_remain_without_refetch — URD already bodied; add H1 2025
    # statutory interim so mandatory IR refetch attempts a third filing (thin_memo ≥3 bodies).
    "BN.PA": [
        "https://www.danone.com/content/dam/corp/global/danonecom/investors/en-all-publications/2026/registrationdocuments/danoneurdaccessible.pdf",
        "https://www.danone.com/content/dam/corp/global/danonecom/investors/en-all-publications/2025/interimfinancialreport/danoneinterimfinancialreport2025.pdf",
    ],
    "EL.PA": [
        "https://www.essilorluxottica.com/api/getCapContent/?download=true&id=284350",
    ],
    # euro_depth thin ingest — eng-20261201-01: igc-20261126-01 gaps_remain_without_refetch;
    # FY2025 annual is bodied but library parity needs ≥3 statutory bodies (ESEF lag).
    "IFX.DE": [
        "https://www.infineon.com/assets/row/public/documents/corporate/investors/annual-reports/2025/2025-annual-report-v01-00-en.pdf",
        # Statutory half-year report (EQS); investor presentation PDF is image-only — no extractable text.
        "https://www.eqs-news.com/media/document/007a05a6-db94-406f-a198-8b3c79bdf600/assets/DE0006231004-Q2-2025-EQ-E-00.pdf",
    ],
    # dax buy-tier deepen — eng-20260922-05: ESEF index empty; IR PDF seeds unmeasured names.
    # eng-20261006-01: igc-20260920-03 0/0 — add H1 statutory report so library deepen clears thin_body (≥3).
    # eng-20261026-02: igc-20260922-07 gaps_remain_without_refetch — parked unfetchable_iwb; H1 PDF
    # fetches via ir_allowlist_direct surface release + mandatory IR refetch.
    "HEI.DE": [
        "https://www.heidelbergmaterials.com/system/files/2026-03/HM_Annual_Financial_Statements_2025.pdf",
        "https://www.eqs-news.com/media/document/86940b2a-a5f1-41b6-8b27-6ee13543a147/assets/DE0006047004-JA-2025-EQ-D-00.pdf",
        "https://www.heidelbergmaterials.com/system/files/2025-07/Heidelberg_Materials_Half-year_financial_report_2025.pdf",
    ],
    "DTG.DE": [
        "https://www.eqs-news.com/media/document/b1126fe6-ed3f-4d89-8d25-6c6d0e5aef50/assets/DE000DTR0CK8-JA-2025-EQ-E-00.pdf",
    ],
    "FRE.DE": [
        "https://www.fresenius.com/sites/default/files/2026-03/fresenius_annual_report_2025_0.pdf",
    ],
    "HNR1.DE": [
        "https://www.eqs-news.com/media/document/22ee41c6-c9f1-4e10-9033-7e82455c96f5/assets/DE0008402215-JA-2025-EQ-E-00.pdf",
    ],
    "HEN3.DE": [
        "https://ir-api.eqs.com/storage/ir/deb4b5/documents/34b94849-45e1-46c9-88f4-15e01195eafc/DE0006048432-JA-2025-EQ-E-00.pdf",
    ],
    # ftse_mib buy-tier deepen — eng-20260926-01: ESEF index empty; IR PDF seeds unmeasured names.
    # eng-20261003-01: two statutory PDFs left BZU.MI thin_body (needs ≥3 bodies); add March 2026 trading update.
    "BZU.MI": [
        "https://www.buzzi.com/documents/20143/276716/Annual%20Report%20Buzzi%20SpA%20-%202025.pdf/f0a2ac3f-5cf7-42db-225b-0d1fc45c27e0",
        "https://www.buzzi.com/documents/20143/3983778/2026%20Half%20Year%20results.pdf/ce754f87-b94f-8f2b-30ff-83455cbf2f76",
        "https://www.buzzi.com/documents/20143/276903/Trading%20update%20March%202026.pdf/2cd0d4e7-e6e8-e300-47a5-d6a26471d536",
    ],
    "PST.MI": [
        "https://www.posteitaliane.it/files/1476646637138/Annual-Report-2025.pdf",
        "https://www.posteitaliane.it/files/1476642553365/Interim-Report-at-30-June-2025.pdf",
    ],
    # ftse_mib parked leftover — eng-20261017-05: FCT.MI awaiting_periodic_report; ESEF 2024
    # folder still maps to FY2023 xhtml; dam.fincantieri.com FY2025 English statutory PDF.
    "FCT.MI": [
        "https://dam.fincantieri.com/adobe/assets/urn:aaid:aem:70e649ee-1812-4049-8a98-704bad03f385/renditions/original/as/FINCANTIERI%20Annual%20report%202025%20(English%20translation%20-%20non%20ESEF).pdf",
    ],
    # ftse_mib parked leftover — eng-20261017-06: INW.MI awaiting_periodic_report; ESEF annual
    # only (thin, no interim); inwit.it wp-content statutory integrated + semestrale PDFs.
    "INW.MI": [
        "https://www.inwit.it/wp-content/uploads/2026/04/inwit-integrated-report-2025.pdf",
        "https://www.inwit.it/wp-content/uploads/2025/08/INWIT_relazione_finanziaria_semestrale_30_giugno_2025.pdf",
        "https://www.inwit.it/wp-content/uploads/2025/11/INWIT-resoconto-intermedio-di-gestione-al-30-settembre-2025.pdf",
    ],
    # ftse_mib parked leftover — eng-20261017-07: MONC.MI awaiting_periodic_report; ESEF annual
    # only (no interim); monclergroup.com under maintenance — Contentstack CDN press-release PDFs.
    "MONC.MI": [
        "https://azure-eu-assets.contentstack.com/v3/assets/blt61bda6b71f29a239/blt48f3ab2962e62ae4/69973d944147a5b95c8024f1/Moncler-Group-Press-Release-FY-2025.pdf",
        "https://azure-eu-assets.contentstack.com/v3/assets/blt61bda6b71f29a239/bltce845f477399bb12/68d3ad29f9b53a6fe4b7df32/moncler-group-press-release-h1-2025.pdf",
        "https://azure-eu-assets.contentstack.com/v3/assets/blt61bda6b71f29a239/blt5e5cf046226f8afc/68d4ff1e34ecced40e036350/moncler-group-press-release-q1-2025_(3).pdf",
    ],
    # ftse_mib parked leftover — eng-20261017-08: UNI.MI awaiting_periodic_report; ESEF annual
    # only (thin, no interim); unipol.com statutory consolidated annual + H1-2025 PDFs.
    "UNI.MI": [
        "https://www.unipol.com/sites/default/files/documents/2026-03/unipol_bilancio-consolidato_2025_en.pdf",
        "https://www.unipol.com/sites/default/files/documents/2025-08/unipol_relazione-finanziaria-semestrale-consolidata-al-30-6-2025_en.pdf",
    ],
    # ftse_mib parked leftover — eng-20261017-09: LTMC.MI awaiting_periodic_report; ESEF thin;
    # lottomaticagroup.com FY2025 statutory annual + Jul-2025 H1 results presentation PDFs.
    "LTMC.MI": [
        "https://lottomaticagroup.com/Lottomaticagroup.com/media/library1_folder/Lottomatica-Annual-Report-2025-ENG.pdf",
        "https://lottomaticagroup.com/Lottomaticagroup.com/media/library_documents/Investors/2025-07-31-Lottomatica-Group-Q2-2025-Results-presentation_vF_1.pdf",
    ],
    # ftse_mib parked leftover — eng-20261101-06: IG.MI awaiting_periodic_report; ESEF index thin;
    # italgas.it wp-content FY2025 integrated annual + H1-2025 consolidated interim PDFs.
    "IG.MI": [
        "https://www.italgas.it/wp-content/uploads/sites/2/2026/03/2025-Integrated-Annual-Report.pdf",
        "https://www.italgas.it/wp-content/uploads/sites/2/2025/08/Consolidated-interim-financial-statements-as-at-30-June-2025-.pdf",
    ],
    # ftse_mib parked leftover — eng-20261107-02 / eng-20261225-01: AZM.MI Azimut Holding;
    # emarketstorage returns 403 or an SSO HTML shell from cloud; issuer PDFs on
    # backend.azimut.it fetch with the ingest User-Agent (ESEF annual also available).
    "AZM.MI": [
        "https://backend.azimut.it/documents/154279/602374/annual-report-31-12-2025.pdf/"
        "88911031-35dc-8f5d-f23c-9a6e72e561cf",
        "https://backend.azimut.it/documents/154279/602374/"
        "Consolidated%20interim%20financial%20report%20as%20of%2030%20June%202025.pdf/"
        "b9bb429d-8923-30da-cef6-a3254739be6f",
    ],
    # ftse_mib parked leftover — eng-20261127-01: TIT.MI buy_tier_no_key_bodies; ESEF thin;
    # gruppotim.it FY2025 English annual + H1-2025 semestrale statutory PDFs.
    # eng-20261130-01: 9M-2025 financial information is the third statutory body
    # (thin-body floor is with_body < 3; the Nov 26 pin was unmeasured, 0 allowlist).
    "TIT.MI": [
        "https://www.gruppotim.it/content/dam/gt/investitori/doc---report-finanziari/2025/Annual%20report%202025.pdf",
        "https://www.gruppotim.it/content/dam/gt/investitori/doc---report-finanziari/2025/Relazione%20Finanziaria%20Semestrale%20al%2030%20Giugno%202025.pdf",
        "https://www.gruppotim.it/content/dam/gt/investitori/doc---report-finanziari/2025/Financial%20Information%20at%20September%2030%2c%202025.pdf",
    ],
    # ftse_mib buy-tier deepen — eng-20261005-01 / eng-20261010-02: TEN.MI unmeasured — Yahoo base
    # TEN collides with Tsakos on SEC; pin Tenaris S.A. FY2025 20-F + Q1 2026 FS 6-K (CIK 1190723).
    "TEN.MI": [
        "https://www.sec.gov/Archives/edgar/data/1190723/000155485526000490/ts-20251231.htm",
        "https://www.sec.gov/Archives/edgar/data/1190723/000117184326003164/f6k_050626fs.htm",
    ],
    "TTE.PA": [
        "https://totalenergies.com/system/files/documents/totalenergies_universal-registration-document-2025_2026_en.pdf",
    ],
    # euro_depth IWB blocker — DG.PA unfetchable_iwb resolved; GlobeNewswire HTML → vinci.com PDFs.
    "DG.PA": [
        "https://www.vinci.com/sites/default/files/medias/file/2026/02/2025-vinci-consolidated-financial-statements.pdf",
        "https://www.vinci.com/sites/default/files/medias/file/2026/07/2026-vinci_consolidated_interim_financial_statements.pdf",
        "https://www.vinci.com/sites/default/files/medias/communiques/file/2026-07/CP%20VINCI%20H1%202026%20EN.pdf",
        "https://www.vinci.com/sites/default/files/medias/communiques/file/2026-04/first-quarter-2026-stable-revenue-increase-in-order-intake.pdf",
    ],
    # euro_depth IWB blocker — MC.PA unfetchable_iwb resolved; GlobeNewswire HTML times out →
    # ml-eu PDF with Content-Disposition filename (UUID-only slug fails IR title_mismatch).
    "MC.PA": [
        "https://ml-eu.globenewswire.com/Resource/Download/d18b2bea-e144-44ea-9f53-71cd9cca8440/press-release-lvmh-2025-annual-results.pdf",
    ],
    # euro_depth IWB blocker — WKL.AS unfetchable_iwb resolved; contenthub PDFs (wolterskluwer.com is Cloudflare-gated).
    "WKL.AS": [
        "https://assets.contenthub.wolterskluwer.com/api/public/content/3210406-wolters-kluwer-2025-annual-report-pdf-8bb01b4e47?v=ddef685b",
        "https://assets.contenthub.wolterskluwer.com/api/public/content/3118646-2026-02-25-wolters-kluwer-2025-full-year-results-7391945524?v=2c966da9",
        "https://assets.contenthub.wolterskluwer.com/api/public/content/3775537-2026-08-05-wolters-kluwer-2026-half-year-results-7d85c04c6c?v=15135ed1",
    ],
    # euro_depth IWB blocker — ab-inbev.com IR is age-gated; SEC 20-F / HY 6-K (CIK 1668717).
    "ABI.BR": [
        "https://www.sec.gov/Archives/edgar/data/1668717/000119312526088105/d65314d20f.htm",
        "https://www.sec.gov/Archives/edgar/data/1668717/000119312525052976/d899194d20f.htm",
        "https://www.sec.gov/Archives/edgar/data/1668717/000119312526326320/d142827dex991.htm",
        "https://www.sec.gov/Archives/edgar/data/1668717/000119312526326285/d175040d6k.htm",
    ],
    "RAND.AS": [
        "https://www.randstad.com/s3fs-media/rscom/public/2026-02/Randstad_Annual_Report_2025_F.pdf",
        "https://www.randstad.com/s3fs-media/rscom/public/2026-02/Q4_2025_Press_Release.pdf",
    ],
    # euro_depth IWB blocker — NOVN.SW unfetchable_iwb resolved; SEC 20-F + novartis.com statutory PDFs.
    "NOVN.SW": [
        "https://www.sec.gov/Archives/edgar/data/1114448/000111444826000004/nvs-20251231.htm",
        "https://www.novartis.com/sites/novartis_com/files/q4-2025-interim-financial-report-en.pdf",
        "https://www.novartis.com/sites/novartis_com/files/2025-01-interim-financial-report-en.pdf",
    ],
    # smi buy-tier deepen — eng-20261003-02: PGHN.SW unmeasured — ESEF/news empty; IR PDF seeds.
    # eng-20261027-01: two bodied IR rows still fail library parity (needs ≥3 bodies); FY2025 results deck.
    "PGHN.SW": [
        "https://www.partnersgroup.com/~/media/Files/P/Partnersgroup/Universal/shareholders/reports-and-presentations/2026/annual-report-2025.pdf",
        "https://www.partnersgroup.com/~/media/Files/P/Partnersgroup/Universal/shareholders/reports-and-presentations/2026/pghn-interim-report-2026.pdf",
        "https://www.partnersgroup.com/~/media/Files/P/Partnersgroup/Universal/shareholders/reports-and-presentations/2026/annual-results-presentation-2025.pdf",
    ],
    "PGHN": [
        "https://www.partnersgroup.com/~/media/Files/P/Partnersgroup/Universal/shareholders/reports-and-presentations/2026/annual-report-2025.pdf",
        "https://www.partnersgroup.com/~/media/Files/P/Partnersgroup/Universal/shareholders/reports-and-presentations/2026/pghn-interim-report-2026.pdf",
        "https://www.partnersgroup.com/~/media/Files/P/Partnersgroup/Universal/shareholders/reports-and-presentations/2026/annual-results-presentation-2025.pdf",
    ],
    # smi buy-tier deepen — eng-20261003-02: RO.SW (Roche bearer) unmeasured — roche.com CDN PDFs.
    "RO.SW": [
        "https://assets.roche.com/f/250698/x/840001eb3d/rocheannualreport2025.pdf",
        "https://assets.roche.com/f/176343/x/2d95c66259/hy25e.pdf",
    ],
    "RO": [
        "https://assets.roche.com/f/250698/x/840001eb3d/rocheannualreport2025.pdf",
        "https://assets.roche.com/f/176343/x/2d95c66259/hy25e.pdf",
    ],
    # smi buy-tier deepen — eng-20261227-05: CFR.SW igc-20261227-01 — 0 refetch (empty IR allowlist);
    # ESEF/news discovery empty; richemont.com statutory PDFs.
    "CFR.SW": [
        "https://www.richemont.com/media/ud3bety3/richemont-fy26-annual-report.pdf",
        "https://www.richemont.com/media/w0abjnh4/richemont-fy27-interim-report-en.pdf",
        "https://www.richemont.com/media/ngtd2kgn/richemont-fy26-annual-results-presentation-en.pdf",
    ],
    # euro_depth IWB blocker — Andritz CMS reshuffled blob IDs; annual report PDF.
    "ANDR.VI": [
        "https://www.andritz.com/resource/blob/689306/6ad9400073c46323b95b1be977870245/andritz-annual-report-2025-data.pdf",
    ],
    # atx parked leftover — eng-20261021-08: CAI.VI awaiting_periodic_report; ESEF annual only;
    # caimmo.com fileadmin statutory PDFs (FY2025 annual + H1 2026 interim).
    "CAI.VI": [
        "https://www.caimmo.com/fileadmin/documents/Finanzberichte/2025/CAImmo-Annual-Report-2025-final.pdf",
        "https://www.caimmo.com/fileadmin/documents/Finanzberichte/2026/CAImmo-Interim-Financial-Report-as-at-30-June-2026.pdf",
    ],
    # euro_depth IWB blocker — C5H.IR parked unfetchable_iwb; cairnhomes.com is Cloudflare-gated.
    "C5H.IR": [
        "https://cdn.prod.website-files.com/69b7ef256b857dda4aea6179/69c2b338210820632d00ff19_2a0d98224d9897df732ad96934d79ca9_Cairn%20Homes%20AR25%20Financial%20statementspdf.pdf",
    ],
    "C5H": [
        "https://cdn.prod.website-files.com/69b7ef256b857dda4aea6179/69c2b338210820632d00ff19_2a0d98224d9897df732ad96934d79ca9_Cairn%20Homes%20AR25%20Financial%20statementspdf.pdf",
    ],
    # euro_depth IWB blocker — eng-20261121-02: /en/investor-relations/publications/ 404s;
    # evn.at getmedia Jahresfinanzbericht FY2024-25 + H1 2025-26 interim PDFs fetch.
    "EVN.VI": [
        "https://www.evn.at/getmedia/cf5d1356-1622-4d84-ae5a-5cb5c7dbecb6/EVN_Jahresfinanzbericht-2024-25.pdf",
        "https://www.evn.at/getmedia/0c27139b-a913-4269-9f01-93da1382a10d/EVN-Ergebnis-1-HJ-2025-26.pdf",
    ],
    "WIE.VI": [
        "https://www.wienerberger.com/en/investors/reports-presentations.html",
    ],
    "SKA-B.ST": [
        "https://group.skanska.com/investors/reports-publications/",
    ],
    # euro_depth — AZE.BR unfetchable_iwb resolved; /en/investors 404s; FY2025 PDFs on azelis.com.
    "AZE.BR": [
        "https://www.azelis.com/sites/default/files/uploads/Azelis%20Group%20NV%20-%20Integrated%20report%202025%20(2).pdf",
        "https://www.azelis.com/sites/default/files/uploads/AZELIS~1_1.PDF",
    ],
    # cac40 / euro IWB blocker — SGO.PA saint-gobain.com regulated-information hub is Akamai 403;
    # FY2025 results statutory PDF mirrors on webdisclosure (Euronext press release).
    "SGO.PA": [
        "https://media.saint-gobain.com/group/lettreauxactionnaires/letter-to-shareholders-n102/",
        "https://files.webdisclosure.com/1391369/CP_Resultats_2025_VA_t.pdf",
    ],
    # euro_stoxx50 IWB blocker — SAN.PA unfetchable_iwb; sanofi.com Form 20-F/HY PDFs fetch.
    "SAN.PA": [
        "https://www.sanofi.com/assets/dotcom/content-app/publications/annual-report-on-form-20-f/2025-01-01-form-20-f-2025-en.pdf",
        "https://www.sanofi.com/assets/dotcom/content-app/publications/half-year-financial-reports/Half-year-financial-report-2025.pdf",
        "https://www.sanofi.com/assets/dotcom/content-app/publications/annual-report-on-form-20-f/2024-01-01-form-20-f-2024-en.pdf",
    ],
    # euro_stoxx50 IWB blocker — eng-20261026-03: NOKIA.HE unfetchable_iwb; nokia.com newsroom
    # HTML bodies are site chrome; ml-eu GlobeNewswire statutory PDF attachments fetch
    # (filename suffix supplies title tokens — bare UUID Resource/Download fails title_mismatch).
    "NOKIA.HE": [
        "https://ml-eu.globenewswire.com/Resource/Download/29eadcd8-8f27-42a4-be91-f509e03ea12f/nokia-in-2024-annual-report.pdf",
        "https://ml-eu.globenewswire.com/Resource/Download/b3e238ec-c204-4bb0-8531-e0802350d19e/nokia-in-2025-annual-report.pdf",
        "https://ml-eu.globenewswire.com/Resource/Download/3f0c9c33-04b4-4498-b6d8-f6705ef358a8/nokia-corporation-report-q2-half-year-2026.pdf",
    ],
    # dax leftover VOW3.DE — eng-20261017-03: annual-report-2025-1886 hub 404; FY2025 PDF + H1/9M interim.
    "VOW.DE": [
        "https://www.volkswagen-group.com/en/press-releases/volkswagen-group-strengthens-financial-resilience-in-2025-strong-fourth-quarter-in-a-challenging-environment-20202/download?disposition=attachment",
        "https://www.volkswagen-group.com/en/publications/more/annual-report-2025-3212/download?disposition=attachment",
        "https://www.volkswagen-group.com/en/publications/more/half-yearly-financial-report-2025-3077/download?disposition=attachment",
        "https://www.volkswagen-group.com/en/publications/more/interim-report-january-september-2025-3129/download?disposition=attachment",
    ],
    # Preferred-share DAX line — do not inherit VOW.DE (research_ir_urls.json still lists 404 annual hub).
    "VOW3.DE": [
        "https://www.volkswagen-group.com/en/publications/more/annual-report-2025-3212/download?disposition=attachment",
        "https://www.volkswagen-group.com/en/publications/more/interim-report-january-september-2025-3129/download?disposition=attachment",
    ],
    # euro_depth IWB blocker — DTE.DE parked awaiting_periodic_report; FY2025 entire annual report PDF.
    "DTE.DE": [
        "https://report.telekom.com/annual-report-2025/_assets/downloads/entire-dtag-ar25.pdf",
    ],
    # dax leftover DHL.DE — eng-20261017-04: parked awaiting_periodic_report; FY2025 annual PDF.
    "DHL.DE": [
        "https://reporting-hub.group.dhl.com/ecomaXL/files/DHL-Group-2025-Annual-Report.pdf",
    ],
    # dax leftover SIE.DE — eng-20261021-04: parked awaiting_periodic_report; ESEF lag;
    # assets.new.siemens.com uuid: paths 400 after _sanitize_http_url; EQS statutory PDFs fetch.
    "SIE.DE": [
        "https://www.eqs-news.com/media/document/53433340-4eb8-4612-836a-b20b58ed33de/assets/DE0007236101-JA-2024-EQ-E-00.pdf",
        "https://ir-api.eqs.com/storage/ir/f63333/documents/db728c41-10af-4deb-b10e-9b162a9b7f8a/DE0007236101-Q1-2025-EQ-E-00.pdf",
    ],
    # dax leftover MTX.DE — eng-20261113-01: buy_tier_no_key_bodies; ESEF/Google empty;
    # mtu.de fileadmin FY2025 annual report + H1-2025 interim report PDFs fetch.
    "MTX.DE": [
        "https://www.mtu.de/fileadmin/DE/5_Investoren/Financial_Report/2025_Results/MTUAeroEnginesAG_AnnualReport_2025_en_locked.pdf",
        "https://www.mtu.de/fileadmin/EN/5_Investors/7_Financial_Reports/PDFs/2025_H1_Finanzbericht2025_EN.pdf",
    ],
    # dax leftover BNR.DE — eng-20261113-04: unfetchable_iwb; Investegate BNR epic is Burning
    # Rock Biotech (NASDAQ), not Brenntag SE; corporate.brenntag.com is Cloudflare-gated;
    # brenntagprod-media.e-spirit.cloud FY2024 annual + H1 2025 half-year PDFs fetch.
    "BNR.DE": [
        "https://brenntagprod-media.e-spirit.cloud/06432017-be1f-41ce-8d1d-564e2a66d213/documents/corporate/investor-relations/2024/annual-report-2024/brenntag_annual-report-2024_en.pdf",
        "https://brenntagprod-media.e-spirit.cloud/06432017-be1f-41ce-8d1d-564e2a66d213/documents/corporate/investor-relations/2025/q2-2025/brenntag_half-year-financial-report-2025_en.pdf",
    ],
    # asx200 buy-tier deepen — unmeasured EBO.AX (Markit latest-five feed is capital-change only).
    "EBO.AX": [
        "https://asx.api.markitdigital.com/asx-research/1.0/file/2924-02984095-2A1616605",
        "https://asx.api.markitdigital.com/asx-research/1.0/file/2924-03060541-2A1655632",
        "https://announcements.asx.com.au/asxpdf/20250827/pdf/06nczkd8fndm9c.pdf",
        "https://announcements.asx.com.au/asxpdf/20260225/pdf/06wpt1yrhc6dtq.pdf",
    ],
    # asx200 buy-tier deepen — unmeasured CDA.AX (Markit latest-five is capital-change / index noise).
    "CDA.AX": [
        "https://codan.com.au/wp-content/uploads/2025/09/Codan-Limited_Annual-Report_2025.pdf",
        "https://codan.com.au/wp-content/uploads/2025/08/Combined-Cover-Letter-and-Investor-Presentation.pdf",
        "https://codan.com.au/wp-content/uploads/2026/02/CDA-H1-FY26-Statutory-Accounts.pdf",
        "https://codan.com.au/wp-content/uploads/2026/02/CDA-H1-FY26-Investor-Presentation.pdf",
    ],
    # asx200 buy-tier deepen — unmeasured BSL.AX (Markit results headlines omit issuer tokens).
    "BSL.AX": [
        "https://asx.api.markitdigital.com/asx-research/1.0/file/2924-03121440-3A698870",
        "https://asx.api.markitdigital.com/asx-research/1.0/file/2924-03121441-3A698871",
        "https://www.bluescope.com/content/dam/bluescope/corporate/bluescope-com/investor/documents/fy2026-full-year/FY2026_BlueScope_Full_Year_Results_Investor_Presentation.pdf",
        "https://www.bluescope.com/content/dam/bluescope/corporate/bluescope-com/investor/documents/fy2026-full-year/FY2026_BlueScope_ASX_Release_Full_Year_Results.pdf",
    ],
    # asx200 buy-tier deepen — unmeasured PXA.AX (Markit latest-five is ELNO fee / director notices).
    "PXA.AX": [
        "https://company-announcements.afr.com/asx/pxa/04c2f7ba-845d-11f0-8c97-9ec1d8f4dacb.pdf",
        "https://www.pexa-group.com/staticly-media/2026/02/ASX-Release-1H26-results-27.2.26-sm-1772151035.pdf",
        "https://www.pexa-group.com/staticly-media/2026/02/Appendix-4D-and-half-year-report-FY26-sm-1772150824.pdf",
        "https://www.pexa-group.com/staticly-media/2025/08/PEXA-FY25-Results-ASX-Announcement-sm-1756420792.pdf",
    ],
    # asx200 thin buy-tier — Markit latest-five is dividend/capital; Google News is
    # marketindex commentary, not statutory reports.
    "JBH.AX": [
        "https://announcements.asx.com.au/asxpdf/20260817/pdf/072tbcc9lp0x8b.pdf",
        "https://assets.ctfassets.net/xa93kvziwaye/4lDiO6pXReSpSZrNa0uJ7x/c9ed3a070c0aca69702aebbf7c302622/2026_Full_Year_Results.pdf",
    ],
    "DNL.AX": [
        "https://investorpa.com/announcement-pdf/20251117/220734.pdf",
        "https://announcements.asx.com.au/asxpdf/20250512/pdf/06jmnm30pch1kv.pdf",
        # 1H26 Appendix 4D / half-year financial report (ASX 06zg0w0pw5rswl is the
        # earnings-guidance cover PDF; IR refetch failed title_mismatch on the hash name).
        "https://investorpa.com/announcement-pdf/20260511/291611.pdf",
    ],
    # asx200 IWB blocker — YAL.AX parked unfetchable_iwb; google_news Market Index HTML
    # shells lack embedded PDF links; Markit file URLs for the same documentKeys fetch.
    # Cap at HUNTER_MAX_NEW_URLS (3): ASX PDF + two Markit statutory leftovers.
    "YAL.AX": [
        "https://announcements.asx.com.au/asxpdf/20250220/pdf/06frjf61kmrm39.pdf",
        "https://asx.api.markitdigital.com/asx-research/1.0/file/2924-03139235-2A1698934",
        "https://asx.api.markitdigital.com/asx-research/1.0/file/2924-03142935-2A1700926",
    ],
    # asx200 IWB blocker — FMG.AX parked unfetchable_iwb; Market Index HTML shells for leftover
    # rows lack embedded PDFs in CI. Cap at HUNTER_MAX_NEW_URLS (3): ASX PDF + two Markit filings.
    "FMG.AX": [
        "https://asx.api.markitdigital.com/asx-research/1.0/file/2924-03066248-6A1315517",
        "https://asx.api.markitdigital.com/asx-research/1.0/file/2924-03123284-6A1339357",
        "https://announcements.asx.com.au/asxpdf/20251007/pdf/06q63y7tn13n1k.pdf",
    ],
    # asx200 buy-tier leftover — eng-20261103-05: NEM.AX no_key_bodies; Markit latest-five feed
    # rolled off FY2025 Form 10-K while 10-Q interim rows bodied; SEC primary HTML fetchable.
    "NEM.AX": [
        "https://www.sec.gov/Archives/edgar/data/1164727/000116472726000010/nem-20251231.htm",
    ],
    "NEM": [
        "https://www.sec.gov/Archives/edgar/data/1164727/000116472726000010/nem-20251231.htm",
    ],
    # asx200 IWB blocker — eng-20261106-02: ALK.AX parked unfetchable_iwb; investors.alkane.com.au
    # statutory annual + ASX-released quarterly + post-merger FY2025 presentation PDFs (HTTP 200).
    "ALK.AX": [
        "https://investors.alkane.com.au/site/pdf/f73e6e17-4884-40cf-b4de-67c965d62734/Annual-Report-to-shareholders.pdf",
        "https://investors.alkane.com.au/site/pdf/a2f52449-00e5-4db3-a9c9-d95b2dd8b3ac/March-Quarterly-Activities-Report.pdf",
        "https://investors.alkane.com.au/site/pdf/6eb31bb9-e360-4099-9c4c-d7024932ca87/Diggers-amp-Dealers-Mining-Forum-Presentation.pdf",
    ],
    # asx200 buy-tier leftover — eng-20261109-01: IMD.AX no_key_bodies; Markit/google_news_asx
    # rows lack FY26 annual / 1H26 statutory bodies; imdex.com IR + Weblink Appendix 4D fetch.
    "IMD.AX": [
        "https://www.imdex.com/getmedia/9ff86649-1fbc-46ab-b045-ba87a03a3365/30-FY26-Imdex-Annual-Report.pdf",
        "https://wcsecure.weblink.com.au/pdf/IMD/03059253.pdf",
    ],
    # asx200 buy-tier leftover — eng-20261115-02: NHC.AX no_key_bodies; Markit latest-five feed
    # is capital-change only; FY26 Appendix 4E / 4D statutory packs on ASX + newhopegroup.com IR.
    "NHC.AX": [
        "https://announcements.asx.com.au/asxpdf/20260915/pdf/07434xc906mx0p.pdf",
        "https://newhopegroup.com.au/wp-content/uploads/2026/03/New-Hope-Group-Appendix-4D-and-Half-Year-Financial-Report-2026.pdf",
    ],
    # asx200 buy-tier leftover — eng-20261117-02: HVN.AX no_key_bodies; Markit/latest-five rows
    # index as period=other; FY26 and 1H26 results presentation PDFs fetch via documentKey paths.
    "HVN.AX": [
        "https://asx.api.markitdigital.com/asx-research/1.0/file/2924-03127979-2A1693078",
        "https://asx.api.markitdigital.com/asx-research/1.0/file/2924-03062425-2A1656711",
    ],
    # eng-20261103-09: asx200 leftover SMR.AX parked unfetchable_iwb. Half-year report /
    # Appendix 4D for the six months ended 30 June 2026 (opaque "Website-Report" slug).
    "SMR.AX": [
        "https://www.stanmore.au/wp-content/uploads/2026/08/6.-Website-Report.pdf",
    ],
    # tsx60 buy-tier deepen — unmeasured GIB-A.TO (class-share news query + no GIB-A SEC ticker).
    "GIB-A.TO": [
        "https://www.sec.gov/Archives/edgar/data/1061574/000119312525322911/d88305d40f.htm",
        "https://www.sec.gov/Archives/edgar/data/1061574/000106157425000006/cgi-fy25_q4xmda.htm",
        "https://www.sec.gov/Archives/edgar/data/1061574/000106157426000012/cgi-fy26_q2xmda.htm",
        "https://www.sec.gov/Archives/edgar/data/1061574/000106157426000017/cgi-fy26_q3xpressrelease.htm",
    ],
    "GIB-A": [
        "https://www.sec.gov/Archives/edgar/data/1061574/000119312525322911/d88305d40f.htm",
        "https://www.sec.gov/Archives/edgar/data/1061574/000106157425000006/cgi-fy25_q4xmda.htm",
        "https://www.sec.gov/Archives/edgar/data/1061574/000106157426000012/cgi-fy26_q2xmda.htm",
        "https://www.sec.gov/Archives/edgar/data/1061574/000106157426000017/cgi-fy26_q3xpressrelease.htm",
    ],
    # tsx60 IWB blocker — CNQ.TO parked unfetchable_iwb; keep the one cnrl.com AIF PDF
    # that live-fetches (SEC 40-F HTML + Q2 interim PDF currently fail the gate).
    "CNQ.TO": [
        "https://www.cnrl.com/content/uploads/2026/03/CNQ_2025-AIF-March-25-2026.pdf",
    ],
    "CNQ": [
        "https://www.cnrl.com/content/uploads/2026/03/CNQ_2025-AIF-March-25-2026.pdf",
    ],
    # tsx60 IWB blocker — NTR.TO parked unfetchable_iwb; SEC FY2025 40-F + exhibit PDFs.
    "NTR.TO": [
        "https://www.sec.gov/Archives/edgar/data/1725964/000119312526081326/d56746d40f.htm",
        "https://www.sec.gov/Archives/edgar/data/1725964/000119312526081326/d56746dex9931.pdf",
    ],
    "NTR": [
        "https://www.sec.gov/Archives/edgar/data/1725964/000119312526081326/d56746d40f.htm",
        "https://www.sec.gov/Archives/edgar/data/1725964/000119312526081326/d56746dex9931.pdf",
    ],
    # tsx60 IWB blocker — SU.TO gap-closure had no allowlist; suncor.com IR PDFs are bot-gated (403).
    # SEC FY2025 40-F financial-statement exhibits + Q2 2026 interim MD&A packs (live-fetchable HTML).
    "SU.TO": [
        "https://www.sec.gov/Archives/edgar/data/311337/000110465926020411/su-20251231xex99d1.htm",
        "https://www.sec.gov/Archives/edgar/data/311337/000110465926020411/su-20251231xex99d2.htm",
        "https://www.sec.gov/Archives/edgar/data/311337/000110465926020411/su-20251231xex99d3.htm",
        "https://www.sec.gov/Archives/edgar/data/311337/000155837025010330/su-20250630xex99d1.htm",
        "https://www.sec.gov/Archives/edgar/data/311337/000155837025010330/su-20250630xex99d2.htm",
    ],
    "SU": [
        "https://www.sec.gov/Archives/edgar/data/311337/000110465926020411/su-20251231xex99d1.htm",
        "https://www.sec.gov/Archives/edgar/data/311337/000110465926020411/su-20251231xex99d2.htm",
        "https://www.sec.gov/Archives/edgar/data/311337/000110465926020411/su-20251231xex99d3.htm",
        "https://www.sec.gov/Archives/edgar/data/311337/000155837025010330/su-20250630xex99d1.htm",
        "https://www.sec.gov/Archives/edgar/data/311337/000155837025010330/su-20250630xex99d2.htm",
    ],
    # tsx60 buy-tier leftover — eng-20261103-03: SAP.TO no_key_bodies; Saputo does not file on SEC.
    # saputo.com shareholder reports host live-fetchable Canto PDFs (annual + FY26 Q4 MD&A).
    "SAP.TO": [
        "https://saputo.canto.com/direct/document/ktttikfhit00nc426o68h5354i/K7mjvYr4GAkEi4jVcOcEEemI6j0/original?content-type=application%2Fpdf&name=SAP_Annual+Report+2026+ENG.pdf",
        "https://saputo.canto.com/direct/document/revps0nld92avdoqvc7mvpsk7q/Y1MhSkfuMcu9ntY_BvUj7lnKJXc/original?content-type=application%2Fpdf&name=Q4_2026_MD%26A_EN.pdf",
    ],
    # tsx60 buy-tier leftover — eng-20261103-04: TECK-B.TO no_key_bodies; Teck Resources SEC
    # FY2025 40-F AIF/MD&A exhibits + Q2 2026 interim results 6-K EX-99.1 (live-fetchable HTML).
    "TECK-B.TO": [
        "https://www.sec.gov/Archives/edgar/data/886986/000088698626000004/teck-20251231xexx991aif.htm",
        "https://www.sec.gov/Archives/edgar/data/886986/000088698626000004/teck-20251231xexx993mda.htm",
        "https://www.sec.gov/Archives/edgar/data/886986/000095014226002318/eh260819956_ex9901.htm",
    ],
    "TECK-B": [
        "https://www.sec.gov/Archives/edgar/data/886986/000088698626000004/teck-20251231xexx991aif.htm",
        "https://www.sec.gov/Archives/edgar/data/886986/000088698626000004/teck-20251231xexx993mda.htm",
        "https://www.sec.gov/Archives/edgar/data/886986/000095014226002318/eh260819956_ex9901.htm",
    ],
    # tsx60 buy-tier leftover — eng-20261103-06: MG.TO no_key_bodies; google_news_tsx mis-tags
    # pharma PR; Magna International SEC FY2025 40-F AIF/MD&A + Q2 2026 interim 6-K EX-99.2 HTML.
    "MG.TO": [
        "https://www.sec.gov/Archives/edgar/data/749098/000119312526128771/d20215dex991.htm",
        "https://www.sec.gov/Archives/edgar/data/749098/000119312526128771/d20215dex992.htm",
        "https://www.sec.gov/Archives/edgar/data/749098/000110465926088923/tm2618646d1_ex99-2.htm",
    ],
    "MG": [
        "https://www.sec.gov/Archives/edgar/data/749098/000119312526128771/d20215dex991.htm",
        "https://www.sec.gov/Archives/edgar/data/749098/000119312526128771/d20215dex992.htm",
        "https://www.sec.gov/Archives/edgar/data/749098/000110465926088923/tm2618646d1_ex99-2.htm",
    ],
    "MGA": [
        "https://www.sec.gov/Archives/edgar/data/749098/000119312526128771/d20215dex991.htm",
        "https://www.sec.gov/Archives/edgar/data/749098/000119312526128771/d20215dex992.htm",
        "https://www.sec.gov/Archives/edgar/data/749098/000110465926088923/tm2618646d1_ex99-2.htm",
    ],
    # tsx60 buy-tier leftover — eng-20261103-02: ABX.TO no_key_bodies; Barrick Gold SEC FY2025
    # 40-F AIF exhibit + Q2 2026 interim 6-K EX-99.1/99.2 (live-fetchable HTML).
    "ABX.TO": [
        "https://www.sec.gov/Archives/edgar/data/756894/000119312526079253/d833573dex991.htm",
        "https://www.sec.gov/Archives/edgar/data/756894/000119312526343857/d67611dex991.htm",
        "https://www.sec.gov/Archives/edgar/data/756894/000119312526343857/d67611dex992.htm",
    ],
    "ABX": [
        "https://www.sec.gov/Archives/edgar/data/756894/000119312526079253/d833573dex991.htm",
        "https://www.sec.gov/Archives/edgar/data/756894/000119312526343857/d67611dex991.htm",
        "https://www.sec.gov/Archives/edgar/data/756894/000119312526343857/d67611dex992.htm",
    ],
    "GOLD": [
        "https://www.sec.gov/Archives/edgar/data/756894/000119312526079253/d833573dex991.htm",
        "https://www.sec.gov/Archives/edgar/data/756894/000119312526343857/d67611dex991.htm",
        "https://www.sec.gov/Archives/edgar/data/756894/000119312526343857/d67611dex992.htm",
    ],
    # tsx60 IWB blocker — eng-20261104-03: CVE.TO parked unfetchable_iwb; SEC FY2025 40-F
    # AIF/MD&A exhibits + Q3 2026 interim MD&A HTML (live-fetchable; cenovus.com IR is JS-only).
    "CVE.TO": [
        "https://www.sec.gov/Archives/edgar/data/1475260/000147526026000008/a2025annualinformationform.htm",
        "https://www.sec.gov/Archives/edgar/data/1475260/000147526026000008/a2025managementsdiscussion.htm",
        "https://www.sec.gov/Archives/edgar/data/1475260/000147526026000041/q32026managementsdiscussio.htm",
    ],
    "CVE": [
        "https://www.sec.gov/Archives/edgar/data/1475260/000147526026000008/a2025annualinformationform.htm",
        "https://www.sec.gov/Archives/edgar/data/1475260/000147526026000008/a2025managementsdiscussion.htm",
        "https://www.sec.gov/Archives/edgar/data/1475260/000147526026000041/q32026managementsdiscussio.htm",
    ],
    # tsx60 IWB blocker — eng-20261107-01: MFC.TO parked unfetchable_iwb; SEC FY2025 40-F
    # AIF/MD&A exhibits + Q3 2026 interim report-to-shareholders HTML (live-fetchable).
    "MFC.TO": [
        "https://www.sec.gov/Archives/edgar/data/1086888/000108688826000003/a2025annualmdareport.htm",
        "https://www.sec.gov/Archives/edgar/data/1086888/000108688826000003/aiffebruary2026.htm",
        "https://www.sec.gov/Archives/edgar/data/1086888/000108688826000105/a3q26form6-kxreporttoshare.htm",
    ],
    "MFC": [
        "https://www.sec.gov/Archives/edgar/data/1086888/000108688826000003/a2025annualmdareport.htm",
        "https://www.sec.gov/Archives/edgar/data/1086888/000108688826000003/aiffebruary2026.htm",
        "https://www.sec.gov/Archives/edgar/data/1086888/000108688826000105/a3q26form6-kxreporttoshare.htm",
    ],
    # tsx60 buy-tier leftover — eng-20261108-02: PPL.TO no_key_bodies; base PPL is US PPL Corp
    # homonym — Pembina Pipeline SEC (PBA) FY2025 40-F AIF + Q3 2026 interim report HTML.
    "PPL.TO": [
        "https://www.sec.gov/Archives/edgar/data/1546066/000154606626000014/aifppcq42025.htm",
        "https://www.sec.gov/Archives/edgar/data/1546066/000154606626000082/q32026interimreport.htm",
    ],
    # tsx60 IWB blocker — eng-20261112-04: AEM.TO parked unfetchable_iwb; SEC FY2025 40-F
    # EX-99.3 annual MD&A + Q2 2026 interim 6-K EX-99.1 HTML (live-fetchable; 40-F cover alone
    # is thin vs full statutory MD&A exhibit).
    "AEM.TO": [
        "https://www.sec.gov/Archives/edgar/data/2809/000110465926032153/aem-20251231xex99d3.htm",
        "https://www.sec.gov/Archives/edgar/data/2809/000110465926088216/tm2619289d3_ex99-1.htm",
    ],
    "AEM": [
        "https://www.sec.gov/Archives/edgar/data/2809/000110465926032153/aem-20251231xex99d3.htm",
        "https://www.sec.gov/Archives/edgar/data/2809/000110465926088216/tm2619289d3_ex99-1.htm",
    ],
    # tsx60 IWB blocker — eng-20261115-08: CTC-A.TO parked unfetchable_iwb; no SEC listing;
    # google_news_tsx PR Newswire/SEDAR indexed rows fail live-fetch; q4cdn FY2025 AR + AIF PDFs.
    "CTC-A.TO": [
        "https://s201.q4cdn.com/326551073/files/doc_financials/2025/ar/2025-Annual-Report-to-Shareholders-ENG-AODA-File_FINAL.pdf",
        "https://s201.q4cdn.com/326551073/files/doc_financials/2025/ar/AIF-EN.pdf",
    ],
    "CTC-A": [
        "https://s201.q4cdn.com/326551073/files/doc_financials/2025/ar/2025-Annual-Report-to-Shareholders-ENG-AODA-File_FINAL.pdf",
        "https://s201.q4cdn.com/326551073/files/doc_financials/2025/ar/AIF-EN.pdf",
    ],
    # tsx60 IWB blocker — eng-20261119-02: K.TO parked unfetchable_iwb; SEC FY2025 40-F
    # EX-99.2 annual MD&A + Q2 2026 interim 6-K EX-99.1 HTML (live-fetchable; indexed 6-K
    # primaries below the substantiveness gate).
    "K.TO": [
        "https://www.sec.gov/Archives/edgar/data/701818/000110465926035268/kgc-20251231xex99d2.htm",
        "https://www.sec.gov/Archives/edgar/data/701818/000110465926088237/tm2621038d1_ex99-1.htm",
    ],
    "K": [
        "https://www.sec.gov/Archives/edgar/data/701818/000110465926035268/kgc-20251231xex99d2.htm",
        "https://www.sec.gov/Archives/edgar/data/701818/000110465926088237/tm2621038d1_ex99-1.htm",
    ],
    "KGC": [
        "https://www.sec.gov/Archives/edgar/data/701818/000110465926035268/kgc-20251231xex99d2.htm",
        "https://www.sec.gov/Archives/edgar/data/701818/000110465926088237/tm2621038d1_ex99-1.htm",
    ],
    # tsx60 IWB blocker — eng-20261221-14: MRU.TO parked unfetchable_iwb; no SEC listing;
    # google_news_tsx newswire.ca PR rows fail live-fetch (403); corpo.metro.ca statutory PDFs.
    "MRU.TO": [
        "https://corpo.metro.ca/userfiles/file/PDF/Rapport-Annuel/2025/en/annual_report_2025_EN.pdf",
        "https://corpo.metro.ca/userfiles/file/PDF/Rapport-trimestriel/2026/2026-Third-Quarter-Results.pdf",
    ],
    "MRU": [
        "https://corpo.metro.ca/userfiles/file/PDF/Rapport-Annuel/2025/en/annual_report_2025_EN.pdf",
        "https://corpo.metro.ca/userfiles/file/PDF/Rapport-trimestriel/2026/2026-Third-Quarter-Results.pdf",
    ],
    # hang_seng buy-tier deepen — eng-20260930-03: asia_filings Google News miss / zero-body;
    # seed HKEX statutory PDFs and issuer IR mirrors for stalled buy-tier names.
    "1099.HK": [
        "https://www.hkexnews.hk/listedco/listconews/sehk/2026/0424/2026042400680.pdf",
        "https://www.hkexnews.hk/listedco/listconews/sehk/2026/0323/2026032300021.pdf",
    ],
    "1378.HK": [
        "http://www.hongqiaochina.com/Uploads/File/2026/04/24/C26013969-Hongqiao-AR25.20260424202105.pdf",
    ],
    "0762.HK": [
        "https://www.chinaunicom.com.hk/en/ir/reports/ar2025.pdf",
        "https://www.hkexnews.hk/listedco/listconews/sehk/2026/0428/2026042801719.pdf",
    ],
    "2382.HK": [
        "https://www.hkexnews.hk/listedco/listconews/sehk/2026/0424/2026042401983.pdf",
    ],
    "6862.HK": [
        "https://www.hkexnews.hk/listedco/listconews/sehk/2026/0424/2026042401135_c.pdf",
    ],
    "0288.HK": [
        "https://www.hkexnews.hk/listedco/listconews/sehk/2026/0415/2026041501042.pdf",
        "https://www.eqs-news.com/media/custom-news/60043f86-d31d-4d95-9c95-adf5fbccecd3/assets/2e041d93-d10f-4914-8767-52bad2eacfdc/20260324165601476912064360_en.pdf",
    ],
    "0857.HK": [
        "https://www.petrochina.com.cn/ptr/ndbg/202605/c734755cc9764eb5ba8628aac4e3230c/files/c7e4f2a5e9aa4c9eacafb02ff2367d78.pdf",
        "https://www.hkexnews.hk/listedco/listconews/sehk/2026/0429/2026042906260.pdf",
    ],
    "0868.HK": [
        "https://www.hkexnews.hk/listedco/listconews/sehk/2026/0430/2026043002475.pdf",
    ],
    "1113.HK": [
        "https://www.hkexnews.hk/listedco/listconews/sehk/2026/0417/2026041700385.pdf",
    ],
    "0285.HK": [
        "https://www1.hkexnews.hk/listedco/listconews/sehk/2026/0422/2026042200749_c.pdf",
        "https://www.hkexnews.hk/listedco/listconews/sehk/2026/0327/2026032702072.pdf",
    ],
    # hang_seng buy-tier deepen — eng-20261001-01: remaining unmeasured (6618/0101/0291).
    # eng-20261007-01: igc-20260930-10 0/0 — add interim HKEX PDFs so IR merge/refetch clears
    # library thin_body (≥3) when HKEX direct ingest is skipped by slot budget.
    "6618.HK": [
        "https://www.hkexnews.hk/listedco/listconews/sehk/2026/0424/2026042401364.pdf",
        "https://www.hkexnews.hk/listedco/listconews/sehk/2026/0904/2026090400644.pdf",
        "https://www.hkexnews.hk/listedco/listconews/sehk/2026/0813/2026081300236.pdf",
    ],
    "0101.HK": [
        "https://www.hkexnews.hk/listedco/listconews/sehk/2026/0326/2026032600824.pdf",
    ],
    "0291.HK": [
        "https://www.hkexnews.hk/listedco/listconews/sehk/2026/0423/2026042300830.pdf",
    ],
    # hang_seng parked leftover — eng-20261018-05: 1109.HK unfetchable_iwb / no_key_bodies;
    # hkex_direct indexes statutory PDFs but deepen budget leaves annual/interim without bodies;
    # seed HKEX annual/interim reports for mandatory IR refetch and empty-index bootstrap.
    "1109.HK": [
        "https://www.hkexnews.hk/listedco/listconews/sehk/2026/0428/2026042800937.pdf",
        "https://www.hkexnews.hk/listedco/listconews/sehk/2026/0924/2026092400694.pdf",
        "https://www.hkexnews.hk/listedco/listconews/sehk/2025/0926/2025092601132.pdf",
    ],
    # sti buy-tier deepen — eng-20261002-14: BUOU.SI unmeasured — asia_filings Google News
    # misses statutory results; seed SGX links.sgx.com PDFs (flct.frasersproperty.com is WAF-gated).
    "BUOU.SI": [
        "https://links.sgx.com/1.0.0/corporate-announcements/531D1L1A4ZGIBBAO/870400_FLCT%20-%20Annual%20Report%202025.pdf",
        "https://links.sgx.com/1.0.0/corporate-announcements/WKFS34K5F6T83U1G/866254_FLCT%20-%202HFY25%20Condensed%20Interim%20FS.pdf",
        "https://links.sgx.com/1.0.0/corporate-announcements/WKFS34K5F6T83U1G/866255_FLCT%20-%20FY2025%20Press%20Release.pdf",
    ],
    # sti parked leftover — eng-20261012-01: J36.SI awaiting_periodic_report; asia_filings
    # only indexed Google News; seed SGX statutory PDFs (jardines.com IR is HTML microsite).
    "J36.SI": [
        "https://links.sgx.com/1.0.0/corporate-announcements/NNROSHY4H9NUAP7W/839235_Annual%20Report%202024.pdf",
        "https://links.sgx.com/1.0.0/corporate-announcements/Q8J0WJFOI16JD3R1/877984_JMH.pdf",
        "https://links.sgx.com/1.0.0/corporate-announcements/0A4G5Y7TN4CAYJOX/853959_JMH.pdf",
    ],
    # sti parked leftover — eng-20261013-01: BS6.SI awaiting_periodic_report; asia_filings
    # only indexed Google News; seed SGX statutory PDFs (yzjship.com / listedcompany WAF-gated).
    "BS6.SI": [
        "https://links.sgx.com/1.0.0/corporate-announcements/THA0PLPKRMMPMCGD/839389_YZJ%20-%20Annual%20Report%20FY2024.pdf",
        "https://links.sgx.com/1.0.0/corporate-announcements/EXEMPATSYSZ0D0JI/882837_YZJ%20Shipbuilding%20-%20Annual%20Report%20FY2025.pdf",
        "https://links.sgx.com/1.0.0/corporate-announcements/BVOFJZ13W8GQU8N6/854456_YZJSH_1H2025_results%20announcement_Final.pdf",
    ],
    # sti buy-tier leftover — eng-20261013-09: Y92.SI no_key_bodies; asia_filings only indexed
    # Google News; seed SGX statutory PDFs (investor.thaibev.com IR is CloudFront-gated).
    "Y92.SI": [
        "https://links.sgx.com/1.0.0/corporate-announcements/XJHFB16NSXYU79R3/871645_THBEV_Annual_Report_2025_EN.pdf",
        "https://links.sgx.com/1.0.0/corporate-announcements/X3Q953SWG85J70UD/830150_THBEV_Annual_Report_2024_EN.pdf",
        "https://links.sgx.com/FileOpen/1HFY2025_SGX%20Format.ashx?App=Announcement&FileID=845031",
    ],
    # sti parked leftover — eng-20261016-02: N2IU.SI unfetchable_iwb; asia_filings indexed
    # duplicate Edge Singapore news; seed SGX statutory PDFs (mapletreepact.com IR is WAF-gated).
    "N2IU.SI": [
        "https://links.sgx.com/1.0.0/corporate-announcements/A865ED2W965R9N0P/850083_20250627-MPACT_Annual%20Report%202024_25.pdf",
        "https://links.sgx.com/1.0.0/corporate-announcements/RSO9M5FJCQ0PWK0I/864566_20251022_MPACT%202QFY2526%20SGXNet.pdf",
        "https://links.sgx.com/1.0.0/corporate-announcements/CFWDF8Y9LG5KO2LJ/822876_20241024_MPACT%202QFY2425%20SGXNet.pdf",
    ],
    # sti parked leftover — eng-20261023-01: ME8U.SI unfetchable_iwb; asia_filings indexed
    # Google News summaries (incl. wrong-issuer MPACT annual); seed SGX statutory PDFs
    # (investor.mapletreeindustrialtrust.com IR is WAF-gated).
    "ME8U.SI": [
        "https://links.sgx.com/FileOpen/20250625_MIT_AR2024_2025.ashx?App=Announcement&FileID=849749",
        "https://links.sgx.com/FileOpen/20250728_1QFY25%20Results_Financial%20Statement.ashx?App=Announcement&FileID=853321",
        "https://links.sgx.com/FileOpen/20241029_2QFY24%20Results_Financial%20Statement.ashx?App=Announcement&FileID=823421",
    ],
    # sti parked leftover — eng-20261028-05 / eng-20261102-02: U14.SI unfetchable_iwb;
    # asia_filings indexed misattributed U14 sports news and Simply Wall Street shells;
    # seed SGX statutory PDFs (uol.com.sg IR is Cloudflare-gated). Surface ships as
    # asia_filings+ir_allowlist_direct so exhaustion releases the parked name for refetch.
    "U14.SI": [
        "https://links.sgx.com/1.0.0/corporate-announcements/IJ2GH7ZTV024QR4R/881833_UOL%20Group%20Limited%20-%20Annual%20Report%202025.pdf",
        "https://links.sgx.com/1.0.0/corporate-announcements/KYC2VFOK44U16ZK6/838991_UOL%20Group%20Limited%20-%20Annual%20Report%202024.pdf",
        "https://links.sgx.com/1.0.0/corporate-announcements/U776Y0C8YROX8M8K/855378_1.%20UOL%201H2025_Final.pdf",
    ],
    # sti buy-tier leftover — eng-20261114-02: C6L.SI no_key_bodies; asia_filings indexed
    # Google News / third-party shells. Glossy SGX annual-report PDFs (SIA AR 2024/25,
    # FY2023/24) do not yield a body on the hunter live-fetch; seed the audited
    # financial statements, the half-year news release, and the results slides.
    "C6L.SI": [
        "https://links.sgx.com/FileOpen/FS-fy2526.ashx?App=Announcement&FileID=888804",
        "https://links.sgx.com/FileOpen/nr-q2fy2627.ashx?App=Announcement&FileID=911002",
        "https://links.sgx.com/FileOpen/slide-q2fy2526.ashx?App=Announcement&FileID=867072",
    ],
    # sti buy-tier leftover — eng-20261115-03: G13.SI no_key_bodies; asia_filings indexed
    # Smart Investor dividend listicles only; seed SGX statutory PDFs (listedcompany.com
    # mirrors exist but prefer links.sgx.com).
    "G13.SI": [
        "https://links.sgx.com/FileOpen/Annual%20Report%202025.ashx?App=Announcement&FileID=880160",
        "https://links.sgx.com/FileOpen/Annual%20Report%202024.ashx?App=Announcement&FileID=837141",
        "https://links.sgx.com/1.0.0/corporate-announcements/ICQRGNBFANVDT4A4/854607_GENS%201H2025%20SGX%20Results%20Announcement.pdf",
    ],
    # sti buy-tier zero_body — 5E2.SI Seatrium: asia_filings indexed only a Simply Wall St
    # shell (0 bodies). SGX FY2025 annual report + 1H2026 condensed interim financial
    # statements fetch. AGM*_AR slug has no annual token (period override below).
    "5E2.SI": [
        "https://links.sgx.com/1.0.0/corporate-announcements/VT3AYY5ZC44RU0T7/880042_Seatrium_AGM%202026_AR.pdf",
        "https://links.sgx.com/1.0.0/corporate-announcements/ZM0D35B0EV95QEGD/898060_1H2026%20Interim%20Financial%20Statements.pdf",
    ],
}

# Parked leftover tickers where a source-hunter pass found no fetchable IR/statutory URL.
# Keys are Yahoo tickers; values are one-line reasons for tests and future hunter compiles.
PARKED_SOURCE_HUNTER_SKIP: dict[str, str] = {
    "APTV": (
        "Leftover indexed-without-body rows are third-party 8-K cover HTML "
        "(tender-offer EX-99.1); EX-99.1 exhibits fetch but are not the indexed URLs "
        "and IR PDFs duplicate already-bodied 10-K/10-Q."
    ),
    "BXP": (
        "Leftover indexed-without-body rows are misattributed Investegate RNS for "
        "Beximco Pharmaceuticals (AIM epic BXP collision); refetch rejects period_mismatch "
        "and SEC 10-K/10-Q are already bodied."
    ),
    "CRH": (
        "Leftover indexed-without-body rows are Item 1.04 mine-safety 8-K iXBRL primaries "
        "below the substantiveness gate; SEC complete-submission .txt is fetchable but not "
        "the indexed URL and 10-K/10-Q are already bodied."
    ),
    "EME": (
        "sp500 leftover IWB: indexed-without-body row is Item 1.04 MSHA mine-safety 8-K iXBRL "
        "primary below the substantiveness gate; SEC complete-submission .txt is fetchable but "
        "not the indexed URL and 10-K/10-Q are already bodied; emcorgroup.com IR only lists "
        "Form SD/sustainability PDFs."
    ),
    "FICO": (
        "Leftover indexed-without-body rows are Item 2.02 earnings-release 8-K cover HTML; "
        "primary fails the substantiveness gate and EX-99.1 exhibits fetch but are not the "
        "indexed URLs and duplicate already-bodied 10-Q filings."
    ),
    "INTU": (
        "Leftover indexed-without-body row is Item 9.01 8-K cover HTML (Nov 2025 Q1 exhibit "
        "filing); primary fails the substantiveness gate and EX-99.01 fetches but is not the "
        "indexed URL and duplicates the same-day 10-Q already bodied."
    ),
    "JD": (
        "us_adr_asia leftover IWB: nine SEC 6-K cover HTML primaries are board-meeting "
        "date notices below the substantiveness/financial gate; EX-99.1 exhibits are the "
        "same notice stubs and are not the indexed URLs; quarterly/interim results 6-Ks "
        "and 20-F are already bodied via sec_edgar; ir.jd.com is bot-gated (403)."
    ),
    "PDD": (
        "us_adr_asia leftover IWB: single SEC 6-K cover HTML primary is an AGM/proxy "
        "exhibit-index stub below the substantiveness/financial gate; linked EX-99.x "
        "exhibits are notice/proxy HTML that fetch but are not the indexed URL; "
        "interim results 6-Ks and 20-F are already bodied via sec_edgar; "
        "investor.pddholdings.com is bot-gated (403)."
    ),
    "TME": (
        "us_adr_asia leftover IWB: twelve SEC 6-K cover HTML primaries are board/AGM/"
        "proxy/record-date notice stubs below the substantiveness/financial gate; "
        "linked EX-99.x press releases fetch but are not the indexed URLs and fail "
        "the financial gate; interim results 6-Ks and 20-F are already bodied via "
        "sec_edgar; ir.tencentmusic.com is JS-only (no static statutory PDF hrefs)."
    ),
    "UMC": (
        "us_adr_asia leftover IWB: seventeen SEC 6-K cover HTML primaries are monthly "
        "revenue announcement stubs below the substantiveness/financial gate; linked "
        "EX-99.1 exhibits are the same revenue notices and are not the indexed URLs; "
        "interim results 6-Ks and 20-F are already bodied via sec_edgar; umc.com IR "
        "is bot-gated (403)."
    ),
    "LDOS": (
        "Leftover indexed-without-body row is Item 2.01/7.01/9.01 acquisition-closing 8-K "
        "primary below the substantiveness gate; EX-99.1 press release fetches but is not the "
        "indexed URL and 10-K/10-Q are already bodied."
    ),
    "LH": (
        "sp500 leftover IWB: indexed-without-body row is Item 7.01 Regulation FD PAMA/CMS "
        "8-K iXBRL primary below the substantiveness gate; narrative extraction trims at a "
        "forward-looking Management's Discussion cross-reference and the submission has no "
        "EX-99 exhibits; ir.labcorp.com is bot-gated and 10-K/10-Q are already bodied."
    ),
    "LMT": (
        "Leftover indexed-without-body row is Item 8.01 pension buy-out 8-K iXBRL primary "
        "below the substantiveness gate; narrative extraction trims at a forward-looking "
        "Management's Discussion cross-reference and SEC complete-submission .txt is fetchable "
        "but not the indexed URL and 10-K/10-Q are already bodied."
    ),
    "NRG": (
        "sp500 leftover IWB: indexed-without-body row is Item 7.01 Regulation FD LS Power "
        "asset-sale 8-K iXBRL primary below the substantiveness gate; EX-99.1 press release "
        "fetches but is not the indexed URL and duplicates same-day Item 2.02 earnings 8-K "
        "already bodied; investors.nrg.com IR is bot-gated (403); 10-K/10-Q are already "
        "bodied via sec_edgar."
    ),
    "TSN": (
        "Leftover indexed-without-body row is Item 8.01 segment-reporting recast 8-K iXBRL "
        "primary below the substantiveness gate; narrative extraction trims at a "
        "Management's Discussion cross-reference to the 2025 Form 10-K and EX-99.1 recast "
        "financials fetch but are not the indexed URL and 10-K/10-Q are already bodied."
    ),
    "ABI.BR": (
        "Leftover indexed-without-body rows are SEC 6-K cover HTML primaries below the "
        "substantiveness gate; ab-inbev.com IR is age-gated/JS-only and statutory 20-F/ESEF "
        "plus HY EX-99.1 are already bodied via the SEC allowlist."
    ),
    "SAP.DE": (
        "Leftover indexed-without-body row is IR allowlist hub HTML "
        "(financial-documents.html); sap.com is Akamai bot-gated (403) and "
        "FY2025 20-F PDF on sap.com/docs also 403; SEC 20-F/6-K are already "
        "bodied via sec_edgar."
    ),
    "ULTP.L": (
        "ftse_smallcap leftover IWB: Investegate RNS URLs fetch narrative but fail "
        "IR allowlist live-fetch title_mismatch (slug ends in numeric RNS id); "
        "issuer IR at upplc.com/investors.upplc.com is bot-gated (403/429) and "
        "Companies House annual PDFs still fail extraction."
    ),
    "TRI.TO": (
        "tsx60 leftover IWB: seven SEC 6-K cover HTML primaries below the "
        "substantiveness gate; linked EX-99.1 exhibits are dividend/notice stubs "
        "under the financial gate and are not the indexed URLs; FY2025 40-F "
        "(tri-20251231.htm), interim SEC packs, and newswire are already bodied."
    ),
    "SAN.PA": (
        "euro_stoxx50 leftover IWB: google_news_euro Euronext company-news HTML "
        "(live.euronext.com WAF challenge, empty body); sanofi.com Form 20-F/HY "
        "PDFs and ESEF filings.xbrl.org packs are already bodied via ir_allowlist/"
        "esef_direct."
    ),
    "BPT.AX": (
        "asx200 leftover IWB: indexed-without-body rows are misattributed Investegate "
        "RNS for Bridgepoint Group (UK BPT epic collision); beachenergy.com.au IR "
        "paths 404 and Beach Energy FY26 Markit/ASX statutory PDFs are already bodied."
    ),
    "CCEP": (
        "nasdaq100 leftover IWB: indexed-without-body rows are duplicate investegate_direct "
        "URLs for LSE rns-pdf buyback/PDMR RNS already bodied on the paired row; "
        "coca-colaep.com IR returns empty and SEC 20-F/HY 6-K filings are already "
        "bodied via sec_edgar."
    ),
    "COR": (
        "sp500 leftover IWB: indexed-without-body rows are misattributed Investegate RNS "
        "for Corpus Resources plc (AIM epic COR collision) plus TR-1/holding-disclosure "
        "stubs; refetch prunes issuer_mismatch on statutory rows; one Item 7.01 Regulation "
        "FD 8-K iXBRL primary below the substantiveness gate; investor.cencora.com IR is "
        "Cloudflare-gated (403) with no static statutory PDF hrefs; 10-K/10-Q are already "
        "bodied via sec_edgar."
    ),
    "CP.TO": (
        "tsx60 leftover IWB: nine google_news_tsx PR Newswire rows without body — six "
        "misattributed CP ticker collisions (CJF journalism, unrelated PR); three CPKC "
        "issuer rows fail live-fetch (newswire.ca 403); investor.cpkcr.com IR is JS-only "
        "with no static statutory PDF hrefs; SEC 10-K/10-Q are already bodied via "
        "sec_edgar."
    ),
    "TRI": (
        "nasdaq100 leftover IWB: eight SEC 6-K cover HTML primaries below the "
        "substantiveness gate; linked EX-99.x exhibits are dividend/notice stubs "
        "under the financial gate and are not the indexed URLs; Investegate "
        "trifast--tri RNS rows are AIM epic TRI collision (already bodied, not "
        "Thomson Reuters); thomsonreuters.com IR paths 404; FY2025 40-F, interim "
        "SEC packs, and interim-report HTML are already bodied via sec_edgar."
    ),
    "0001.HK": (
        "hang_seng leftover IWB: indexed-without-body row is google_news_asia "
        "The Globe and Mail press-release HTML shell (fetch_filing_body None); "
        "hkex_direct annual/interim HKEX PDFs including FY2025 annual report and "
        "2026 interim report are already bodied."
    ),
    "0968.HK": (
        "hang_seng leftover IWB: indexed-without-body row is google_news_asia "
        "TipRanks company-announcement HTML (403 bot-gate); hkex_direct annual/"
        "interim HKEX PDFs including FY2025 annual report are already bodied."
    ),
    "2331.HK": (
        "hang_seng leftover IWB: indexed-without-body rows are google_news_asia "
        "Simply Wall Street stock-price/forecast HTML shells (fetch_filing_body "
        "None); hkex_direct annual/interim HKEX PDFs including FY2025 results and "
        "interim reports are already bodied."
    ),
    "9961.HK": (
        "hang_seng leftover IWB: indexed-without-body rows are google_news_asia "
        "Pluang/Google News RSS/GlobeNewswire lawsuit HTML shells (fetch_filing_body "
        "None or below substantiveness gate); hkex_direct annual/interim HKEX PDFs "
        "including FY2025 annual report are already bodied; investors.trip.com IR is "
        "Akamai bot-gated (403)."
    ),
    "0941.HK": (
        "hang_seng leftover IWB: indexed-without-body row is google_news_asia "
        "Simply Wall Street stock-forecast HTML shell (fetch_filing_body None); "
        "hkex_direct annual/interim HKEX PDFs including FY2025 annual report and "
        "Interim Report 2026 are already bodied."
    ),
    "0175.HK": (
        "hang_seng leftover IWB: indexed-without-body row is google_news_asia "
        "TipRanks company-announcement HTML (403 bot-gate); hkex_direct annual/"
        "interim HKEX PDFs including FY2025 annual report and 2025 interim results "
        "are already bodied."
    ),
    "0883.HK": (
        "hang_seng leftover IWB: indexed-without-body row is google_news_asia "
        "TipRanks company-announcement HTML (403 bot-gate); hkex_direct annual/"
        "interim HKEX PDFs including FY2025 annual report and Interim Report 2026 "
        "are already bodied."
    ),
    "2020.HK": (
        "hang_seng leftover IWB: indexed-without-body row is google_news_asia "
        "scanx.trade misattributed Maxgrow India BSE annual-report news "
        "(fetch_filing_body None); hkex_direct annual/interim HKEX PDFs including "
        "FY2025 annual report and results announcement are already bodied."
    ),
    "0027.HK": (
        "hang_seng leftover IWB: indexed-without-body row is google_news_asia "
        "AD HOC NEWS third-party stock-overview HTML (fetch_filing_body None); "
        "hkex_direct annual/interim HKEX PDFs including FY2025/FY2026 annual "
        "results, Annual Report 2025, and Interim Report 2026 are already bodied."
    ),
}

# Yahoo base symbol → SEC EDGAR ticker for verified dual-listed EU issuers.
_SEC_TICKER_ALIASES: dict[str, str] = {
    "SHELL": "SHEL",
    "NOVN": "NVS",
    "ABI": "BUD",
    "LOGN": "LOGI",
    "C5H": "CRH",
    "GIB-A": "GIB",
    # hang_seng — Yahoo base symbols for .HK tickers → SEC ADR/OTC tickers.
    "0857": "PCCYF",
    "857": "PCCYF",
    "0285": "BYDIF",
    "285": "BYDIF",
}

# Verified dual-listed issuers — used when SEC company_tickers.json is unreachable (CI/rate limits).
_SEC_TICKER_CIK_FALLBACK: dict[str, int] = {
    "GIB": 1061574,
    "SHEL": 1306965,
    "NVS": 1114448,
    "BUD": 1668717,
    "LOGI": 1032975,
    "CRH": 849395,
    "PCCYF": 1108329,
    "BYDIF": 1447956,
}

# Registrant names for _SEC_TICKER_CIK_FALLBACK — used when submissions metadata fetch fails.
_SEC_ENTITY_NAME_FALLBACK: dict[int, str] = {
    1061574: "CGI INC",
    1306965: "Shell plc",
    1114448: "NOVARTIS AG",
    1668717: "Anheuser-Busch InBev SA/NV",
    1032975: "LOGITECH INTERNATIONAL S.A.",
    849395: "CRH PUBLIC LTD CO",
    1108329: "PETROCHINA CO LTD",
    1447956: "BYD Electronic (International) Co Ltd",
}

# Cross-listing inheritance for manual IR allowlist URLs (e.g. Amsterdam vs LSE Shell).
_IR_ALLOWLIST_TICKER_ALIASES: dict[str, tuple[str, ...]] = {
    "SHELL.AS": ("SHEL.L",),
    "VOW3": ("VOW.DE", "VOW"),
}

# Do not inherit IR URLs from the Yahoo base symbol (SEC homonyms vs pinned full tickers).
_IR_ALLOWLIST_SKIP_BASE_SYMBOL: frozenset[str] = frozenset(
    {
        # eng-20261010-02: TEN.MI Tenaris vs US-listed TEN (Tsakos) on EDGAR.
        "TEN.MI",
        # eng-20261108-02: PPL.TO Pembina vs US-listed PPL Corp on EDGAR.
        "PPL.TO",
        # eng-20261227-05: CFR.SW Richemont vs catalogue CFR (different issuer) on base symbol.
        "CFR.SW",
    }
)

# filings.xbrl.org entity search aliases when Yahoo/legal names miss the ESEF index.
_ESEF_ENTITY_SEARCH_ALIASES: dict[str, tuple[str, ...]] = {
    "SKF": ("SKF Group",),
    "SKF-B": ("SKF Group",),
    "SAND": ("Sandvik AB", "Sandvik"),
    "AZM": ("Azimut Holding", "Azimut Holding S.p.A.", "Azimut", "AZIMUT HOLDING"),
    "AZM.MI": ("Azimut Holding", "Azimut Holding S.p.A.", "Azimut", "AZIMUT HOLDING"),
    "KPN": ("Koninklijke KPN", "Koninklijke KPN N.V.", "KPN"),
    "KPN.AS": ("Koninklijke KPN", "Koninklijke KPN N.V.", "KPN"),
    "PHIA": ("Koninklijke Philips", "Philips", "Koninklijke Philips N.V."),
    "HEIA": ("Heineken", "Heineken N.V."),
    "AKZA": ("Akzo Nobel", "AkzoNobel"),
    "ANDR": ("Andritz", "ANDRITZ AG"),
    "EVN": ("EVN AG",),
    "WIE": ("Wienerberger", "Wienerberger AG"),
    "C5H": ("Cairn Homes", "Cairn Homes plc"),
    "DQ7A": ("Donegal Investment Group", "Donegal Investment"),
    "OIZ": (
        "Origin Enterprises",
        "Origin Enterprises plc",
        "Origin Enterprises Public Limited Company",
    ),
    # eng-20261119-01: UNA.AS — unilever.com slugs lack issuer tokens for IR title gate.
    "UNA": ("Unilever", "Unilever PLC", "Unilever N.V."),
    "UNA.AS": ("Unilever", "Unilever PLC", "Unilever N.V."),
    "G1A": (
        "GEA Group",
        "GEA Group AG",
        "GEA Group Aktiengesellschaft",
    ),
    "AZE": ("Azelis", "Azelis Group"),
    "AGS": ("ageas", "Ageas SA/NV"),
    "UCB": ("UCB", "UCB SA"),
    "VOW": ("Volkswagen", "Volkswagen AG", "Volkswagen Group"),
    # dax VOW3.DE preferred share — base symbol VOW3 needs issuer tokens for IR title gate.
    "VOW3": ("Volkswagen", "Volkswagen AG", "Volkswagen Group"),
    "DTE": ("Deutsche Telekom", "Deutsche Telekom AG"),
    # dax SIE.DE — EQS JA/Q1 slugs are ISIN-only; need issuer tokens for IR title gate.
    "SIE": ("Siemens", "Siemens AG", "Siemens Aktiengesellschaft"),
    "BAS": ("BASF", "BASF SE"),
    "TTE": ("TotalEnergies", "TotalEnergies SE"),
    "ABI": ("Anheuser-Busch InBev", "Anheuser Busch InBev"),
    "RAND": ("Randstad", "Randstad N.V."),
    "NOVN": ("Novartis", "Novartis AG"),
    # aex MT.AS — mt-* SEC slugs lack issuer tokens for _ir_body_title_tokens_match.
    "MT": ("ArcelorMittal",),
    # aex SHELL.AS — shellq* SEC slugs lack issuer tokens for _ir_body_title_tokens_match.
    "SHELL": ("Shell plc", "Shell"),
    "SHEL": ("Shell plc", "Shell"),
    "RO": ("Roche Holding AG", "Roche"),
    "PGHN": ("Partners Group", "Partners Group Holding AG"),
    "CFR.SW": (
        "Richemont",
        "Compagnie Financière Richemont",
        "Compagnie Financiere Richemont",
    ),
    "NTR": ("Nutrien", "Nutrien Ltd."),
    "TRI": ("Thomson Reuters",),
    "SU": ("Suncor", "Suncor Energy"),
    # tsx60 SAP.TO — sap* URL tokens collide with SAP SE; Saputo issuer name required.
    # Keyed on the listed symbol: the bare "SAP" base symbol is also SAP SE (SAP.DE).
    "SAP.TO": ("Saputo", "Saputo Inc."),
    # tsx60 MG.TO — d20215* / tm2618646* SEC slugs lack issuer tokens for IR title gate.
    "MG": ("Magna International", "Magna International Inc."),
    "MGA": ("Magna International", "Magna International Inc."),
    # tsx60 ABX.TO — d833573* / d67611* SEC slugs lack issuer tokens for IR title gate.
    "ABX": ("Barrick", "Barrick Gold", "Barrick Gold Corporation"),
    "GOLD": ("Barrick", "Barrick Gold", "Barrick Gold Corporation"),
    # tsx60 AEM.TO — aem-* / tm2619289* SEC slugs lack issuer tokens for IR title gate.
    "AEM": ("Agnico", "Agnico Eagle", "Agnico Eagle Mines"),
    "AEM.TO": ("Agnico", "Agnico Eagle", "Agnico Eagle Mines"),
    # tsx60 K.TO — kgc-* / tm2621038* SEC slugs lack issuer tokens for IR title gate.
    "K": ("Kinross", "Kinross Gold", "Kinross Gold Corporation"),
    "KGC": ("Kinross", "Kinross Gold", "Kinross Gold Corporation"),
    "K.TO": ("Kinross", "Kinross Gold", "Kinross Gold Corporation"),
    # tsx60 MRU.TO — annual_report_* / Rapport-trimestriel slugs lack MRU issuer tokens.
    "MRU.TO": ("Metro", "Metro Inc.", "METRO INC"),
    "MRU": ("Metro", "Metro Inc.", "METRO INC"),
    # tsx60 CVE.TO — a2025annualinformationform / q32026managementsdiscussio SEC slugs
    # are run-together words, so the IR title gate needs the issuer name.
    "CVE": ("Cenovus", "Cenovus Energy", "Cenovus Energy Inc."),
    # tsx60 MFC.TO — a2025annualmdareport / a3q26form6-kxreporttoshare SEC slugs lack
    # issuer tokens for _ir_body_title_tokens_match.
    "MFC": ("Manulife", "Manulife Financial", "Manulife Financial Corporation"),
    "MFC.TO": ("Manulife", "Manulife Financial", "Manulife Financial Corporation"),
    # tsx60 PPL.TO — aifppcq42025 / q32026interimreport SEC slugs lack issuer tokens.
    "PPL.TO": ("Pembina", "Pembina Pipeline", "Pembina Pipeline Corporation"),
    "DNL": ("Dyno Nobel", "Incitec Pivot"),
    "YAL": ("Yancoal", "Yancoal Australia"),
    # asx200 FMG.AX Markit/ASX allowlist PDFs — opaque documentKey URLs need issuer tokens
    # for _ir_body_title_tokens_match (same pattern as YAL.AX).
    "FMG": ("Fortescue", "Fortescue Ltd"),
    # asx200 NEM.AX SEC allowlist — nem-* slugs need issuer tokens for IR title gate.
    "NEM": ("Newmont", "Newmont Corporation"),
    # asx200 IMD.AX Weblink allowlist — numeric wcsecure slugs need issuer tokens for IR title gate.
    "IMD": ("Imdex", "IMDEX Limited", "IMDEX"),
    # asx200 NHC.AX — opaque ASX Appendix 4E hash slugs need issuer tokens for IR title gate.
    "NHC": ("New Hope", "New Hope Corporation", "New Hope Group"),
    # asx200 HVN.AX Markit allowlist — opaque documentKey URLs need issuer tokens for IR title gate.
    "HVN": ("Harvey Norman", "Harvey Norman Holdings", "Harvey Norman Holdings Limited"),
    # eng-20261103-09: SMR.AX "6.-Website-Report.pdf" slug has no issuer token for the IR title gate.
    "SMR": ("Stanmore", "Stanmore Resources", "Stanmore Resources Limited"),
    # sti J36.SI SGX allowlist — opaque 877984_JMH.pdf / 853959_JMH.pdf slugs need issuer
    # tokens for _ir_body_title_tokens_match (same pattern as FMG.AX / YAL.AX).
    "J36": ("Jardine Matheson", "Jardine Matheson Holdings"),
    # sti BS6.SI SGX allowlist — %20-encoded slugs yield 20annual/20shipbuilding tokens.
    "BS6": (
        "Yangzijiang Shipbuilding",
        "Yangzijiang Shipbuilding (Holdings)",
        "YZJ Shipbuilding",
    ),
    # sti Y92.SI SGX allowlist — THBEV slugs and 1HFY2025 token need issuer match (fy false-positive).
    "Y92": ("Thai Beverage", "ThaiBev", "THBEV"),
    # sti N2IU.SI SGX allowlist — MPACT 2QFY* SGXNet slugs need issuer tokens (fy false-positive).
    "N2IU": (
        "Mapletree Pan Asia Commercial Trust",
        "Mapletree Pan Asia",
        "MPACT",
    ),
    # sti ME8U.SI SGX allowlist — MIT_AR* / *QFY* FileOpen slugs need issuer tokens (fy false-positive).
    "ME8U": (
        "Mapletree Industrial Trust",
        "Mapletree Industrial",
        "MIT",
    ),
    # sti U14.SI SGX allowlist — UOL slugs and 1H2025 token need issuer match (fy false-positive).
    "U14": ("UOL Group", "UOL Group Limited", "UOL"),
    # sti C6L.SI SGX allowlist — FS-fy* / nr-q2fy* / slide-q2fy* need issuer match (fy false-positive).
    "C6L": ("Singapore Airlines", "Singapore Airlines Limited", "SIA"),
    # sti G13.SI SGX allowlist — GENS / FileOpen Annual Report* slugs need issuer match.
    "G13": ("Genting Singapore", "Genting Singapore Limited", "GENS"),
    # sti 5E2.SI SGX allowlist — 1H2026 Interim Financial Statements slug has no issuer token.
    "5E2": ("Seatrium", "Seatrium Limited"),
    "AED": ("Aedifica", "Aedifica NV/SA", "Aedifica SA/NV"),
    "ASSA-B": ("ASSA ABLOY", "ASSA ABLOY AB", "ASSA ABLOY AB (publ)"),
    "HM-B": (
        "H & M Hennes & Mauritz",
        "H&M Hennes & Mauritz",
        "H & M Hennes & Mauritz AB",
        "H&M Group",
    ),
    "BN": ("Danone", "Danone SA"),
    "EL": ("EssilorLuxottica", "EssilorLuxottica SA"),
    "IFX": ("Infineon", "Infineon Technologies AG"),
    "HEI": ("Heidelberg Materials", "Heidelberg Materials AG"),
    "DTG": ("Daimler Truck", "Daimler Truck Holding AG"),
    "FRE": ("Fresenius", "Fresenius SE & Co. KGaA"),
    "HNR1": ("Hannover Re", "Hannover Rück SE", "Hannover Rueck SE"),
    "HEN3": ("Henkel", "Henkel AG & Co. KGaA"),
    "BZU": ("Buzzi", "Buzzi SpA", "Buzzi S.p.A."),
    "PST": ("Poste Italiane", "Poste Italiane SpA", "Poste Italiane S.p.A."),
    "TEN": ("Tenaris", "Tenaris S.A.", "Tenaris SA"),
    "ADYEN": ("Adyen N.V.", "Adyen"),
    # euro_stoxx50 NOKIA.HE — ml-eu GlobeNewswire UUID slugs need issuer tokens for IR title gate.
    "NOKIA": ("Nokia Oyj", "Nokia Corporation", "Nokia"),
    # hang_seng 1109.HK — opaque HKEX listconews slugs need issuer tokens for
    # _ir_body_title_tokens_match (same pattern as FMG.AX / J36.SI).
    "1109": ("China Resources Land", "China Resources Land Limited"),
    # hang_seng 6618.HK — eng-20261024-01: igc-20260930-10 IR refetch 0/yield;
    # listconews filenames lack title tokens; statutory PDFs cite JD Health / 6618.
    "6618": (
        "JD Health International",
        "JD Health International Inc.",
        "JD Health",
    ),
}

SEC_COMPANY_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SEC_SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik10}.json"
SEC_ARCHIVE_URL = "https://www.sec.gov/Archives/edgar/data/{cik}/{accession_nodash}/{document}"
SEC_ANNUAL_FORMS = frozenset({"10-K", "10-K/A", "20-F", "20-F/A", "40-F", "40-F/A"})
SEC_INTERIM_FORMS = frozenset({"10-Q", "10-Q/A", "6-K"})
SEC_OTHER_FORMS = frozenset({"8-K", "8-K/A"})
SEC_FORM_ALLOWLIST = SEC_ANNUAL_FORMS | SEC_INTERIM_FORMS | SEC_OTHER_FORMS
ASX_MARKIT_API_BASE = "https://asx.api.markitdigital.com/asx-research/1.0"
ASX_MARKIT_ANNOUNCEMENTS_URL = ASX_MARKIT_API_BASE + "/companies/{symbol}/announcements"
ASX_MARKIT_FILE_URL = ASX_MARKIT_API_BASE + "/file/{document_key}"
# Markit returns at most five rows per request (no public pagination).
ASX_MARKIT_MAX_ITEMS = 5
_ASX_SKIP_ANNOUNCEMENT_TYPES = frozenset(
    {
        "ISSUED CAPITAL",
        "SECURITY HOLDER DETAILS",
        "CHANGE OF AUDITOR",
        "CHANGE OF COMPANY DETAILS",
    }
)

_sec_ticker_cik_cache: dict[str, int] | None = None

# Headline cues for regulatory results packs.
_ANNUAL_PATTERNS = (
    r"\bfull[- ]year\b",
    r"\bfinal results\b",
    r"\bpreliminary results\b",
    r"\bresults for the year ended\b",
    r"\bannual financial report\b",
    r"\bannual report\b",
    r"\bannual results\b",
    r"\bannual information form\b",
    r"\baif\b",
    r"\byear[- ]end results\b",
    r"\baudited results\b",
    r"\bfy\d+\s+results\b",
)
_INTERIM_PATTERNS = (
    r"\bhalf[- ]year\b",
    r"\binterim results\b",
    r"\binterim report\b",
    r"\bsix months ended\b",
    r"\bh1 results\b",
    r"\bh2 results\b",
    r"\bq[1-4]\b",
    r"\bfirst quarter\b",
    r"\bsecond quarter\b",
    r"\bthird quarter\b",
    r"\bfourth quarter\b",
)
_TRADING_UPDATE_PATTERNS = (
    r"\btrading update\b",
    r"\btrading statement\b",
)

# Prefer results / accounts over buybacks and trivia when ranking.
_PRIORITY_PATTERNS = (
    _ANNUAL_PATTERNS
    + _INTERIM_PATTERNS
    + _TRADING_UPDATE_PATTERNS
    + (r"\bannual report and accounts\b",)
)

_CORPORATE_ACTION_PATTERNS = (
    r"\bsale of\b",
    r"\bdisposal of\b",
    r"\bacquisition of\b",
    r"\brecommended offer\b",
    r"\brecommended cash offer\b",
)

_MATERIAL_FINANCING_PATTERNS = (
    r"\bconsent solicitation\b",
    r"\bbondholder consent\b",
    r"\bnoteholder consent\b",
    r"\bnotes consent\b",
)

_BUYBACK_PROGRAMME_PATTERNS = (
    r"\bcommencement of (?:a )?(?:share )?(?:buyback|repurchase)\b",
    r"\bcompletion of (?:a )?(?:share )?(?:buyback|repurchase) programme\b",
    r"\bshare (?:buyback|repurchase) programme\b",
    r"\b(?:buyback|repurchase) programme\b",
)

_NON_RESULTS_RNS_PATTERNS = (
    r"\bdirectorate change\b",
    r"\bholding\(s\)? in company\b",
    r"\btotal voting rights\b",
    r"\bblock listing\b",
    r"\b(?:annual )?general meetings?\b",
    r"\bnotice of agm\b",
    r"\bagm results?\b",
    r"\bpayments to governments\b",
    r"\bprospectus\b",
    r"\bmineral resources\b",
    r"\bore reserves\b",
    r"\btomago\b",
    r"\bboyne\b.*\bsmelter\b",
)

# Headlines that must stay ``other`` / ``trading_update`` even when body text looks like results.
_HEADLINE_BODY_PERIOD_BLOCK_PATTERNS = (
    _NON_RESULTS_RNS_PATTERNS
    + _CORPORATE_ACTION_PATTERNS
    + (
        r"^svm\b",
        r"\brio collab\b",
        r"\b(?:first|second|third|fourth|1st|2nd|3rd|4th)\s+quarter\s+"
        r"(?:production|operations?)\b",
        r"\bdrilling/?production\s+report\b",
    )
)

_OPERATIONS_PRODUCTION_UPDATE_PATTERNS = (
    r"\b(?:first|second|third|fourth|1st|2nd|3rd|4th)\s+quarter\s+"
    r"(?:production|operations?)\s*(?:results?|report)?\b",
    r"\bdrilling/?production\s+report\b",
)


def _strip_html(text: str) -> str:
    cleaned = re.sub(r"<script[\s\S]*?</script>", " ", text or "", flags=re.I)
    cleaned = re.sub(r"<style[\s\S]*?</style>", " ", cleaned, flags=re.I)
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    return re.sub(r"\s+", " ", unescape(cleaned)).strip()


_SEC_NARRATIVE_MARKERS: tuple[tuple[str, int], ...] = (
    (r"\bCONSOLIDATED (?:INCOME|STATEMENT OF COMPREHENSIVE)\b", 1),
    (r"\bFINANCIAL REVIEW\b", 2),
    (r"\bMANAGEMENT[\u2019']S DISCUSSION AND ANALYSIS\b", 2),
    (r"\bTABLE OF CONTENTS\b", 3),
    (r"\bITEM\s+1[\.\s\-–]", 4),
)
_SEC_XBRL_TOKEN = re.compile(
    r"\b(?:[a-z]{2,10}[-:]){1,3}[\w:-]+\b",
    flags=re.I,
)
_SEC_MEMBER_TOKEN = re.compile(r"\b[A-Z][a-z]+(?:[A-Z][a-z]+){3,}Member\b")


def _extract_sec_html_text(html: str) -> str:
    """Extract readable narrative text from SEC inline-XBRL HTML filings."""
    cleaned = re.sub(r"<ix:header[\s\S]*?</ix:header>", " ", html or "", flags=re.I)
    cleaned = re.sub(r"<ix:hidden[\s\S]*?</ix:hidden>", " ", cleaned, flags=re.I)
    cleaned = re.sub(r"<!--[\s\S]*?-->", " ", cleaned)
    text = _strip_html(cleaned)

    best_start: int | None = None
    best_rank = 99
    for pattern, rank in _SEC_NARRATIVE_MARKERS:
        match = re.search(pattern, text, flags=re.I)
        if not match:
            continue
        start = match.start()
        if rank < best_rank or (rank == best_rank and (best_start is None or start < best_start)):
            best_rank = rank
            best_start = start
    if best_start:
        text = text[best_start:]

    text = _SEC_XBRL_TOKEN.sub(" ", text)
    text = re.sub(r"\b\d{10}\b", " ", text)
    text = re.sub(r"\b20\d{2}-\d{2}-\d{2}\b", " ", text)
    text = _SEC_MEMBER_TOKEN.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


_IXBRL_NARRATIVE_MARKERS: tuple[tuple[str, int], ...] = (
    (r"\bCONSOLIDATED (?:INCOME|STATEMENT OF COMPREHENSIVE|BALANCE SHEET|CASH FLOW)\b", 1),
    (r"\bSTRATEGIC REPORT\b", 2),
    (r"\bDIRECTORS[\u2019'] REPORT\b", 2),
    (r"\bNOTES TO THE (?:FINANCIAL|GROUP) STATEMENTS\b", 2),
    (r"\bGOING CONCERN\b", 3),
    (r"\b(?:DEFINED BENEFIT|PENSION)\b", 3),
    (r"\b(?:FINANCIAL )?COVENANTS?\b", 3),
    (r"\bBORROWINGS\b", 3),
    (r"\bSEGMENT(?:AL)? (?:INFORMATION|ANALYSIS|REPORTING)\b", 3),
)
_IXBRL_NARRATIVE_TAG_HINTS: tuple[str, ...] = (
    "principalrisksanduncertainties",
    "principalrisk",
    "risksanduncertainties",
    "pensions",
    "definedbenefit",
    "borrowings",
    "covenant",
    "goingconcern",
    "cashflow",
    "segment",
    "relatedparty",
    "directorsreport",
    "strategicreport",
    "financereview",
    "alternativeperformance",
)
_IXBRL_NONNUMERIC_RE = re.compile(
    r"<(?:ix:)?nonNumeric\b[^>]*\bname=(['\"])([^'\"]+)\1[^>]*>"
    r"([\s\S]*?)</(?:ix:)?nonNumeric>",
    flags=re.I,
)
_INVESTEGATE_COMPANY_URL = "https://www.investegate.co.uk/company/{epic}"
_INVESTEGATE_USER_AGENT = "value-investor-research/0.1 (+investegate; research@local)"
_INVESTEGATE_MAX_ITEMS = 50
_LSE_RNS_PDF_HOSTS = ("rns-pdf.londonstockexchange.com", "docs.londonstockexchange.com")
_INVESTEGATE_LSE_PDF_PATTERNS = (
    r'https?://(?:www\.)?rns-pdf\.londonstockexchange\.com/rns/[^"\s<>]+\.pdf',
    r'https?://(?:www\.)?docs\.londonstockexchange\.com/[^"\s<>]+\.pdf',
    r'https?://(?:www\.)?londonstockexchange\.com/rns-attachment/pdf/[^"\s<>]+\.pdf',
)
_LSE_RNS_NEWS_ARTICLE_URL_RE = re.compile(
    r'https?://(?:www\.)?londonstockexchange\.com(?:/en)?/news-article/[^"\s<>]+',
    re.I,
)
# Stub RNS pages ("publishes annual report") often link to IR microsites instead of LSE PDFs.
_INVESTEGATE_PUBLISHER_LINK_PATTERNS = (r"https?://annualreport\.[a-z0-9.-]+",)
_SUBSTANTIVE_FILING_TERMS = (
    "revenue",
    "earnings",
    "profit",
    "ebitda",
    "dividend",
    "million",
    "billion",
    "cash flow",
    "net debt",
    "pension",
    "going concern",
    "covenant",
    "borrowings",
    "results",
)


def _is_ixbrl_html(raw: bytes | str) -> bool:
    sample = raw[:8000] if isinstance(raw, bytes) else (raw or "")[:8000]
    if isinstance(sample, bytes):
        sample = sample.decode("utf-8", errors="ignore")
    lower = sample.lower()
    return "xmlns:ix=" in lower or "<ix:" in lower or "xbrl" in lower


def _ixbrl_tag_narrative_rank(tag_name: str) -> int:
    normalized = re.sub(r"[^a-z0-9]", "", (tag_name or "").lower())
    for index, hint in enumerate(_IXBRL_NARRATIVE_TAG_HINTS):
        if hint in normalized:
            return index
    return len(_IXBRL_NARRATIVE_TAG_HINTS)


def _extract_ixbrl_tag_narrative(html: str) -> str:
    """Pull narrative blocks from inline XBRL ``ix:nonNumeric`` tags (CH accounts API)."""
    blocks: list[tuple[int, int, str]] = []
    for index, match in enumerate(_IXBRL_NONNUMERIC_RE.finditer(html or "")):
        tag_name = match.group(2)
        inner = _strip_html(match.group(3))
        if len(inner) < 40:
            continue
        blocks.append((_ixbrl_tag_narrative_rank(tag_name), index, inner))
    if not blocks:
        return ""
    blocks.sort(key=lambda item: (item[0], item[1]))
    return "\n\n".join(block for _, _, block in blocks)


def _extract_ixbrl_html_text(html: str) -> str:
    """Extract readable narrative from UK Companies House iXBRL/XHTML accounts."""
    tag_narrative = _extract_ixbrl_tag_narrative(html or "")
    cleaned = re.sub(r"<ix:header[\s\S]*?</ix:header>", " ", html or "", flags=re.I)
    cleaned = re.sub(r"<ix:hidden[\s\S]*?</ix:hidden>", " ", cleaned, flags=re.I)
    cleaned = re.sub(r"<!--[\s\S]*?-->", " ", cleaned)
    text = _strip_html(cleaned)

    best_start: int | None = None
    best_rank = 99
    for pattern, rank in _IXBRL_NARRATIVE_MARKERS:
        match = re.search(pattern, text, flags=re.I)
        if not match:
            continue
        start = match.start()
        if rank < best_rank or (rank == best_rank and (best_start is None or start < best_start)):
            best_rank = rank
            best_start = start
    if best_start:
        text = text[best_start:]

    text = _SEC_XBRL_TOKEN.sub(" ", text)
    text = re.sub(r"\b\d{10}\b", " ", text)
    text = re.sub(r"\b20\d{2}-\d{2}-\d{2}\b", " ", text)
    text = _SEC_MEMBER_TOKEN.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip()
    if tag_narrative:
        text = f"{tag_narrative}\n\n{text}".strip() if text else tag_narrative
    composed = _compose_filing_body_with_depth_sections(text)
    return composed or text


def _score_ch_body_text(text: str) -> int:
    """Prefer iXBRL narrative and penalise OCR front-matter noise."""
    lower = (text or "").lower()
    score = min(len(text), 20_000)
    for term in _SUBSTANTIVE_FILING_TERMS:
        if term in lower:
            score += 400
    if lower.count("fontsymbol") > 2 or lower.count("|") > 30:
        score -= 2_000
    if "consolidated" in lower and "income" in lower:
        score += 800
    if "consolidated" in lower and "cash flow" in lower:
        score += 900
    if "exceptional item" in lower:
        score += 700
    if "related party" in lower:
        score += 700
    if "segment" in lower and any(
        token in lower for token in ("information", "analysis", "reporting")
    ):
        score += 500
    if "borrowings" in lower and any(token in lower for token in ("covenant", "facility", "note")):
        score += 600
    if "principal risk" in lower:
        score += 500
    if "defined benefit" in lower or "pension scheme" in lower:
        score += 400
    return score


_CH_FINANCIAL_DEPTH_MARKERS: tuple[str, ...] = (
    "cash flow",
    "defined benefit",
    "pension scheme",
    "borrowings",
    "covenant",
    "principal risk",
    "going concern",
    "related party",
)
_CH_FINANCIAL_DEPTH_STRONG_MARKERS: tuple[str, ...] = (
    "defined benefit",
    "pension scheme",
    "borrowings",
    "covenant",
    "principal risk",
    "principal risks",
    "risks and uncertainties",
)


def _ch_body_lacks_financial_depth(text: str) -> bool:
    """True when extracted PDF text looks like front-matter only (no notes/statements)."""
    lower = (text or "").lower()
    if any(marker in lower for marker in _CH_FINANCIAL_DEPTH_STRONG_MARKERS):
        return False
    hits = sum(1 for marker in _CH_FINANCIAL_DEPTH_MARKERS if marker in lower)
    return hits < 2


def _ch_body_is_garbled_ocr(text: str) -> bool:
    """True when on-disk CH extract looks like degraded OCR rather than filed accounts."""
    if not text or not text.strip():
        return False
    lower = text.lower()
    if lower.count("fontsymbol") > 2:
        return True
    if lower.count("|") > 30 and _score_ch_body_text(text) < 500:
        return True
    if _ch_body_lacks_financial_depth(text) and len(text) >= 400:
        letters = sum(1 for ch in text if ch.isalpha())
        if letters / len(text) < 0.45:
            return True
    return False


def _ch_mime_priority_rank(content_type: str) -> int:
    """Lower rank = preferred MIME (iXBRL before PDF)."""
    from value_investor.research.companies_house import DOCUMENT_MIME_PRIORITY

    ct = (content_type or "").lower()
    for index, mime in enumerate(DOCUMENT_MIME_PRIORITY):
        if ct == mime or mime in ct:
            return index
    return len(DOCUMENT_MIME_PRIORITY)


def _is_ch_pdf_content_type(content_type: str) -> bool:
    ct = (content_type or "").lower()
    return ct == "application/pdf" or "pdf" in ct


def _select_best_ch_body_text(candidates: list[tuple[str, str]]) -> str | None:
    """Pick the best CH extract, preferring iXBRL over shallow strategic PDF/OCR."""
    best_text: str | None = None
    best_key: tuple[int, int] = (-1, -1)
    for text, content_type in candidates:
        score = _score_ch_body_text(text)
        if _is_ch_pdf_content_type(content_type) and _ch_body_lacks_financial_depth(text):
            score -= 5_000
        if not _is_ch_pdf_content_type(content_type):
            score += 2_500
        rank = _ch_mime_priority_rank(content_type)
        key = (score, -rank)
        if key > best_key:
            best_key = key
            best_text = text
    return best_text


def _extract_investegate_html_text(html: str) -> str:
    """Extract the RNS announcement body from an Investegate HTML page."""
    lower = (html or "").lower()
    start = lower.find("<h1")
    if start < 0:
        start = 0
    end_markers = (
        "related announcements",
        "cookie policy",
        "sign up for investor",
        "all information",
    )
    end = len(html)
    for marker in end_markers:
        pos = lower.find(marker, start)
        if pos > start:
            end = min(end, pos)
    chunk = html[start:end]
    text = _strip_html(chunk)
    text = re.sub(
        r"^.*?Summary by AI.*?(?=\b[A-Z0-9])",
        "",
        text,
        count=1,
        flags=re.I | re.S,
    )
    text = re.sub(r"\s+", " ", text).strip()
    return _strip_investegate_ai_wrapper(text)


def _extract_investegate_html_headline(html: str) -> str | None:
    """Extract the announcement ``<h1>`` title from an Investegate HTML page."""
    match = re.search(r"<h1[^>]*>([\s\S]*?)</h1>", html or "", flags=re.I)
    if not match:
        return None
    headline = _strip_html(match.group(1))
    return headline or None


def _infer_filing_period_from_row(row: dict[str, Any]) -> str:
    """Resolve the effective period tag from indexed metadata and headline/URL cues."""
    period = str(row.get("period") or "other")
    if period != "other":
        return period
    headline = str(row.get("headline") or "")
    inferred = classify_filing_period(headline, category=row.get("category"))
    if inferred != "other":
        return inferred
    url_slug = str(row.get("url") or "").rsplit("/", 1)[-1].replace("-", " ")
    return classify_filing_period(url_slug, category=row.get("category"))


def _is_other_results_rns_row(row: dict[str, Any]) -> bool:
    """True when an indexed ``period=other`` row looks like FY/interim results worth refetching."""
    if str(row.get("period") or "other") != "other" or row.get("has_body"):
        return False
    headline = str(row.get("headline") or "").lower()
    headline = re.sub(r"\s*-\s*investegate\s*$", "", headline, flags=re.I)
    blob = f"{headline} {str(row.get('url') or '').rsplit('/', 1)[-1].replace('-', ' ')}"
    if classify_filing_period(blob, category=row.get("category")) != "other":
        return True
    return bool(re.search(r"\bfy\s*20\d{2}\b|\bfy20\d{2}\b", blob))


def _other_results_rns_priority(row: dict[str, Any]) -> int:
    """Rank ``period=other`` results rows ahead of routine RNS trivia during refetch."""
    if not _is_other_results_rns_row(row):
        return 0
    headline = str(row.get("headline") or "").lower()
    if any(re.search(pat, headline) for pat in _ANNUAL_PATTERNS):
        return 120
    if any(re.search(pat, headline) for pat in _INTERIM_PATTERNS):
        return 110
    if any(re.search(pat, headline) for pat in _TRADING_UPDATE_PATTERNS):
        return 100
    return 90


def _filing_text_is_substantive(text: str, *, min_chars: int = 200) -> bool:
    if not text or len(text) < min_chars:
        return False
    lower = text.lower()
    hits = sum(1 for term in _SUBSTANTIVE_FILING_TERMS if term in lower)
    return hits >= 2 or len(text) >= 1_200


def _filing_text_has_financial_terms(text: str, *, min_hits: int = 2) -> bool:
    lower = (text or "").lower()
    return sum(1 for term in _SUBSTANTIVE_FILING_TERMS if term in lower) >= min_hits


def _sec_exhibit_body_is_financial(text: str) -> bool:
    """True when an exhibit is a results/MD&A pack, not a policy or dividend stub."""
    return bool(text) and len(text) >= 3_000 and _filing_text_has_financial_terms(text)


def _sec_filing_base_url(url: str) -> str | None:
    match = re.match(
        r"(https://www\.sec\.gov/Archives/edgar/data/\d+/\d+)/",
        url,
        flags=re.I,
    )
    return match.group(1) if match else None


_SEC_IX_DOC_RE = re.compile(r"(?:^|/)?ix\?doc=([^&]+)", flags=re.I)


def _sec_href_to_archive_url(href: str, *, base: str | None) -> str | None:
    """Resolve EDGAR index hrefs, including site-root /Archives/ and /ix?doc= viewer links."""
    raw = unescape(str(href or "").strip())
    if not raw:
        return None
    ix = _SEC_IX_DOC_RE.search(raw)
    if ix:
        doc = urllib.parse.unquote(ix.group(1))
        if doc.startswith("/"):
            return f"https://www.sec.gov{doc}"
        if doc.startswith("http"):
            return doc
        raw = doc
    if raw.startswith("http://") or raw.startswith("https://"):
        return raw
    if "/archives/edgar/" in raw.lower():
        path = raw if raw.startswith("/") else f"/{raw}"
        if path.lower().startswith("/archives/edgar/"):
            return f"https://www.sec.gov{path}"
    if raw.startswith("/"):
        return None
    if base:
        return f"{base}/{raw.lstrip('/')}"
    return None


def _resolve_sec_pdf_candidates(url: str, html: str | None = None) -> list[str]:
    """Build candidate PDF URLs when a SEC primary doc is cover-only HTML."""
    candidates: list[str] = []
    seen: set[str] = set()
    base = _sec_filing_base_url(url)

    def _add(candidate: str | None) -> None:
        cleaned = str(candidate or "").strip()
        if cleaned and cleaned not in seen:
            candidates.append(cleaned)
            seen.add(cleaned)

    if url.lower().endswith("-pdf.htm"):
        _add(url[:-8] + ".pdf")

    if html:
        for href in re.findall(r'href=["\']([^"\']+\.pdf)["\']', html, flags=re.I):
            _add(_sec_href_to_archive_url(href, base=base))

    return candidates


def _try_sec_linked_pdf_body(url: str, html: str) -> str | None:
    """Follow SEC -pdf.htm wrappers and inline PDF hrefs to the substantive exhibit."""
    for pdf_url in _resolve_sec_pdf_candidates(url, html):
        body = fetch_filing_body(pdf_url, allow_sec_exhibits=False)
        if body and _sec_exhibit_body_is_financial(body):
            return body
        if body and _filing_text_is_substantive(body, min_chars=400):
            return body
    return None


def _sec_exhibit_candidate_rank(candidate: str) -> tuple[int, int, str]:
    name = candidate.rsplit("/", 1)[-1].lower()
    exhibit = 0 if re.search(r"ex[-_]?99|exhibit", name) else 1
    kind = 0 if name.endswith(".pdf") else 1
    return (exhibit, kind, name)


def _try_sec_exhibit_body(url: str) -> str | None:
    """When a 6-K primary doc is cover-only, try linked exhibits from the filing index."""
    match = re.match(
        r"(https://www\.sec\.gov/Archives/edgar/data/\d+/\d+)/([^/]+)$",
        url,
        flags=re.I,
    )
    if not match:
        return None
    base, primary_name = match.groups()
    primary_lower = primary_name.lower()
    accession_nodash = base.rsplit("/", 1)[-1]
    if len(accession_nodash) != 18:
        return None
    accession = f"{accession_nodash[:10]}-{accession_nodash[10:12]}-{accession_nodash[12:]}"
    index_url = f"{base}/{accession}-index.htm"
    try:
        raw = _http_get(index_url, headers={"User-Agent": _sec_user_agent()}, timeout=40)
        html = raw.decode("utf-8", errors="replace")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        logger.debug("SEC index fetch failed for %s: %s", index_url, exc)
        return None

    candidates: list[str] = []
    seen: set[str] = set()
    for href in re.findall(r"""href=["']([^"']+\.(?:htm|html|pdf))["']""", html, flags=re.I):
        if any(skip in href.lower() for skip in ("-index.htm", ".xsd", ".xml", ".xsl")):
            continue
        candidate = _sec_href_to_archive_url(href, base=base)
        if not candidate:
            continue
        name = candidate.rsplit("/", 1)[-1].lower()
        if name == primary_lower:
            continue
        if candidate in seen:
            continue
        seen.add(candidate)
        candidates.append(candidate)

    candidates.sort(key=_sec_exhibit_candidate_rank)
    for exhibit_url in candidates[:8]:
        body = fetch_filing_body(exhibit_url, allow_sec_exhibits=False)
        if body and _sec_exhibit_body_is_financial(body):
            return body
    return None


def _parse_investegate_company_page_html(
    html: str,
    *,
    max_items: int,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    seen_urls: set[str] = set()

    def _append_row(*, date_s: str, link: str, headline: str) -> bool:
        headline_clean = unescape(headline.strip())
        try:
            published = datetime.strptime(date_s, "%d %b %Y").replace(tzinfo=UTC).isoformat()
        except ValueError:
            published = None
        period = classify_filing_period(headline_clean)
        link_clean = _sanitize_investegate_announcement_url(link)
        if not link_clean or link_clean in seen_urls:
            return False
        seen_urls.add(link_clean)
        rows.append(
            {
                "id": _filing_id("investegate", link_clean),
                "source": "investegate_direct",
                "headline": headline_clean,
                "published_at": published,
                "url": link_clean,
                "period": period,
                "category": None,
                "summary": headline_clean,
                "has_body": False,
                "body_path": None,
                "priority": (
                    125
                    if period in ("annual", "interim")
                    else 100
                    if period == "trading_update"
                    else 90
                ),
            }
        )
        return len(rows) >= max_items

    legacy_pattern = re.compile(
        r"<tr>\s*<td>(\d{2} \w{3} \d{4})</td>\s*<td>([^<]*)</td>[\s\S]*?"
        r'href="(https://www\.investegate\.co\.uk/announcement/[^"]+)"[^>]*>'
        r"([^<]+)</a>",
        flags=re.I,
    )
    for match in legacy_pattern.finditer(html):
        date_s, _time_s, link, headline = match.groups()
        if _append_row(date_s=date_s, link=link, headline=headline):
            return rows

    # Investegate company tables now nest RNS links under ``announcement-link``.
    announcement_pattern = re.compile(
        r"<tr>\s*<td>(\d{2} \w{3} \d{4})</td>[\s\S]*?"
        r'<a class="announcement-link" href="(https://www\.investegate\.co\.uk/announcement/[^"]+)">'
        r"([^<]+)</a>",
        flags=re.I,
    )
    for match in announcement_pattern.finditer(html):
        date_s, link, headline = match.groups()
        if _append_row(date_s=date_s, link=link, headline=headline):
            return rows
    return rows


def _fetch_filings_investegate_company_for_epic(
    *,
    epic: str,
    max_items: int = _INVESTEGATE_MAX_ITEMS,
) -> list[dict[str, Any]]:
    url = _INVESTEGATE_COMPANY_URL.format(epic=urllib.parse.quote(epic))
    try:
        raw = _http_get(url, headers={"User-Agent": _INVESTEGATE_USER_AGENT}, timeout=40)
        html = raw.decode("utf-8", errors="replace")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        logger.debug("Investegate company page failed for EPIC %s: %s", epic, exc)
        return []
    return _parse_investegate_company_page_html(html, max_items=max_items)


def fetch_filings_investegate_company(
    *,
    ticker: str,
    company_name: str,
    max_items: int = _INVESTEGATE_MAX_ITEMS,
) -> list[dict[str, Any]]:
    """Fetch recent RNS announcements from the issuer's Investegate company page."""
    primary = _base_symbol(ticker)
    if not primary:
        return []
    for epic in _uk_rns_epics(ticker):
        rows = _fetch_filings_investegate_company_for_epic(epic=epic, max_items=max_items)
        rows = [
            row
            for row in rows
            if _investegate_row_matches_issuer(row, ticker=ticker, company_name=company_name)
        ]
        if rows:
            if epic != primary:
                logger.info(
                    "Investegate company page: %s matched via alternate EPIC %s (%d rows)",
                    ticker,
                    epic,
                    len(rows),
                )
            else:
                logger.info("Investegate company page: %s → %d announcements", ticker, len(rows))
            return rows
    logger.warning("Investegate company page returned no rows for %s", ticker)
    return []


def _is_lse_rns_url(url: str | None) -> bool:
    """True for LSE RNS hosts including HTML wrapper pages and direct PDFs."""
    lower = (url or "").lower()
    if any(host in lower for host in _LSE_RNS_PDF_HOSTS):
        return True
    if "londonstockexchange.com" in lower:
        return "/rns-attachment/" in lower or "/news-article/" in lower
    return False


def _is_lse_rns_pdf_url(url: str | None) -> bool:
    lower = (url or "").lower()
    if not _is_lse_rns_url(url):
        return False
    if "/rns-attachment/" in lower and lower.rstrip("/").endswith(".pdf"):
        return True
    return lower.endswith(".pdf")


def resolve_lse_document_url(html: str) -> str | None:
    """Extract an embedded LSE RNS PDF URL from an LSE HTML wrapper page."""
    for pattern in _INVESTEGATE_LSE_PDF_PATTERNS:
        match = re.search(pattern, html or "", flags=re.I)
        if match:
            return match.group(0)
    return None


def resolve_lse_rns_document_url(url: str | None) -> str | None:
    """
    Upgrade an LSE RNS HTML wrapper to the linked PDF when present.

    Returns ``url`` unchanged when it already points at a PDF or is not LSE RNS.
    """
    if not url or not url.startswith("http"):
        return url
    if _is_lse_rns_pdf_url(url):
        return url
    if not _is_lse_rns_url(url):
        return url
    try:
        raw = _http_get(url, headers={"User-Agent": _INVESTEGATE_USER_AGENT}, timeout=40)
        html = raw.decode("utf-8", errors="replace")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        logger.debug("LSE RNS page fetch failed for %s: %s", url, exc)
        return url
    pdf_url = resolve_lse_document_url(html)
    return pdf_url or url


_RNS_BODY_FETCH_SOURCES = frozenset(
    {
        "google_news_investegate",
        "investegate_direct",
        "investegate_resolved",
        "ticker_rns_api",
    }
)

_INDEX_NOISE_HEADLINE_MARKERS = (
    "share price",
    "interactive stock chart",
    "interactive chart",
    "stock chart",
    "yahoo finance",
    "kalkine media",
    "simplywall.st",
    "across the markets:",
    "euronext markets",
)

# Euronext equity product shells (quotes / ESG / overview) — not statutory filings.
# Keep company-news and /sites/default/files PDF attachments as fetch candidates.
_EURONEXT_NON_FILING_PRODUCT_RE = re.compile(
    r"live\.euronext\.com/.*/product[s]?/equities/"
    r"(?!company-news/)[^?#]+?(?:/(?:esg|order-book|quotes?|chart|overview))?/?$",
    re.I,
)


def _is_euronext_non_filing_product_url(url: str | None) -> bool:
    """True for Euronext equity product pages (ESG/quotes), not company-news or PDFs."""
    text = str(url or "").strip()
    if not text:
        return False
    lower = text.lower()
    if "live.euronext.com" not in lower and "www.euronext.com" not in lower:
        return False
    if lower.endswith(".pdf") or "/sites/default/files/" in lower:
        return False
    if "/company-news/" in lower:
        return False
    if "/esg" in lower and "/product" in lower:
        return True
    return bool(_EURONEXT_NON_FILING_PRODUCT_RE.search(lower))


def _is_index_noise_row(row: dict[str, Any]) -> bool:
    """True when an indexed row without body is headline/URL noise, not a real filing."""
    if row.get("has_body"):
        return False
    url = str(row.get("url") or "").lower()
    headline = str(row.get("headline") or "").lower()
    source = str(row.get("source") or "")
    if _is_non_filing_publisher_url(url):
        return True
    if "news.google.com" in url:
        # UK RNS ingest rows keep Google News wrappers until unified fetch decodes them;
        # still drop share-price / chart shells (eng-20261206-01).
        if source in _RNS_BODY_FETCH_SOURCES:
            if any(marker in headline for marker in _INDEX_NOISE_HEADLINE_MARKERS):
                return True
            if "share price" in headline and "investegate" in headline:
                return True
            return False
        return True
    # ASX code listing pages (year=2008 etc.), not downloadable announcements.
    if "asx.com.au/asx/v2/statistics/announcements.do" in url:
        return True
    # Euronext ESG / equity product shells from Google News (e.g. C5H.IR).
    if _is_euronext_non_filing_product_url(url):
        return True
    if source.startswith("google_news"):
        return any(marker in headline for marker in _INDEX_NOISE_HEADLINE_MARKERS)
    if "share price" in headline and (
        "investegate" in headline or source.startswith("google_news")
    ):
        return True
    return False


def drop_index_noise_filing_rows(
    filings: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], int]:
    """Drop bodiless Euronext ESG/product shells so they cannot reappear as IWB.

    Narrow on purpose: only resolved Euronext equity product pages (ESG/quotes/
    overview). Unresolved ``news.google.com`` wrappers, company-news, PDF
    attachments, and other google_news filing headlines stay indexed; residual
    refetch still prunes the broader ``_is_index_noise_row`` set.
    """
    kept: list[dict[str, Any]] = []
    dropped = 0
    for row in filings:
        if not row.get("has_body") and _is_euronext_non_filing_product_url(
            str(row.get("url") or "")
        ):
            dropped += 1
            continue
        kept.append(row)
    return kept, dropped


_ROUTINE_OWN_SHARE_HEADLINE_RE = re.compile(r"\btransactions? in own shares\b", re.I)


def _is_routine_own_share_or_pdmr_row(row: dict[str, Any]) -> bool:
    """Daily buyback / PDMR RNS — not a statutory or material financing gap."""
    headline = _headline_blob(row)
    return bool(_ROUTINE_OWN_SHARE_HEADLINE_RE.search(headline)) or "director/pdmr" in headline


def _is_routine_governance_rns_row(row: dict[str, Any]) -> bool:
    """CEO/directorate RNS — indexed for leadership events, not statutory ingest gaps."""
    headline = _headline_blob(row)
    if "directorate change" in headline:
        return True
    if re.search(r"\bappoints\b.*\b(?:new\s+)?(?:chief executive|ceo)\b", headline):
        return True
    return bool(re.search(r"\b(?:chief executive|ceo)\s+appointment\b", headline))


_BUYBACK_PROGRAMME_COMPLETION_PATTERNS = (
    r"\bcompletion of (?:a )?(?:share )?(?:buyback|repurchase) programme\b",
)


def _is_routine_buyback_programme_wrap_row(row: dict[str, Any]) -> bool:
    """Buyback programme completion RNS — not a statutory ingest gap."""
    headline = _headline_blob(row)
    return any(re.search(pat, headline) for pat in _BUYBACK_PROGRAMME_COMPLETION_PATTERNS)


def _is_holding_disclosure_row(row: dict[str, Any]) -> bool:
    """Form 8.3/8.5 and major-holding RNS — indexed for audit, not ingest ROI."""
    if str(row.get("entity_type") or "") == "holding_disclosure":
        return True
    return classify_filing_entity_type(row) == "holding_disclosure"


def filing_lacks_material_body(row: dict[str, Any]) -> bool:
    """
    True when a missing body should count toward ingest gap / IWB scoring.

    Excludes index-noise wrappers and routine own-shares / PDMR rows so names
    like IMB.L (statutory covered; leftover TVR buybacks) do not keep minting
    stubborn gap-closure engineering tasks. M&A completion RNS (``period=other``)
    is indexed for corporate-action extraction but must not block gap closure
    when Investegate body fetch fails (SHEL.L ARC Resources).
    """
    if row.get("has_body"):
        return False
    if _is_index_noise_row(row):
        return False
    if _is_routine_own_share_or_pdmr_row(row):
        return False
    if _is_routine_governance_rns_row(row):
        return False
    if _is_routine_buyback_programme_wrap_row(row):
        return False
    if _is_holding_disclosure_row(row):
        return False
    if str(row.get("period") or "") == "other" and _is_material_corporate_action_row(row):
        return False
    return True


def filing_counts_toward_body_penetration(row: dict[str, Any]) -> bool:
    """
    True when an indexed row belongs in the ingest body-penetration denominator.

    Excludes audit-only holding disclosures and routine noise so names like
    RAT.L (statutory + material RNS bodied; many Form 8.3 stubs indexed) do
    not read as low-penetration gap packs.
    """
    if _is_index_noise_row(row):
        return False
    if _is_routine_own_share_or_pdmr_row(row):
        return False
    if _is_routine_governance_rns_row(row):
        return False
    if _is_routine_buyback_programme_wrap_row(row):
        return False
    if _is_holding_disclosure_row(row):
        return False
    return True


def _is_rns_body_fetch_candidate(row: dict[str, Any]) -> bool:
    """True when a row points at Investegate or LSE RNS content worth body-fetching."""
    url = str(row.get("url") or "")
    if not url:
        return False
    source = str(row.get("source") or "")
    if source in _RNS_BODY_FETCH_SOURCES:
        return True
    if "news.google.com" in url:
        return False
    return "investegate.co.uk" in url or _is_lse_rns_url(url)


_INVESTEGATE_AI_SUMMARY_RE = re.compile(r"^BETA\s+Close\s+X\b", re.I)


def _strip_investegate_ai_wrapper(text: str) -> str:
    """
    Drop Investegate ``BETA Close X`` AI preambles when statutory RNS narrative follows.

    Buyback and PDMR pages (e.g. GFTU.L) often embed the full RNS after a
    ``Disclaimer*`` marker while the fetch gate previously rejected the whole extract.
    """
    cleaned = (text or "").strip()
    if not cleaned or not _INVESTEGATE_AI_SUMMARY_RE.match(cleaned):
        return cleaned
    for marker in (
        "Disclaimer*",
        "Disclaimer",
        "submitted in full unedited text",
    ):
        pos = cleaned.find(marker)
        if pos > 0:
            return cleaned[pos:].strip()
    return cleaned


def _is_investegate_ai_summary_body(text: str) -> bool:
    """True for Investegate HTML AI-summary wrappers, not statutory RNS PDF extracts."""
    raw = (text or "").strip()
    if not _INVESTEGATE_AI_SUMMARY_RE.match(raw):
        return False
    stripped = _strip_investegate_ai_wrapper(raw)
    if stripped != raw and _filing_text_is_substantive(stripped, min_chars=200):
        return False
    return True


def _normalize_rns_document_url(url: str | None) -> str:
    """Stable dedupe key for the same LSE/Investegate PDF attachment."""
    text = _sanitize_investegate_announcement_url(str(url or "").strip())
    if not text.startswith("http"):
        return text.lower()
    parsed = urllib.parse.urlparse(text)
    host = parsed.netloc.lower().removeprefix("www.")
    return f"{host}{parsed.path.rstrip('/').lower()}"


def _rns_results_document_key(row: dict[str, Any]) -> str | None:
    """Group annual/interim rows that share the same downloadable results document."""
    period = str(row.get("period") or "")
    if period not in {"annual", "interim"}:
        return None
    norm_url = _normalize_rns_document_url(str(row.get("url") or ""))
    if not norm_url:
        return None
    return f"{period}|{norm_url}"


def _rns_investegate_announcement_key(row: dict[str, Any]) -> str | None:
    """Group investegate_direct vs investegate_resolved rows for one announcement page."""
    url = str(row.get("url") or "")
    if "investegate.co.uk/announcement/" not in url.lower():
        return None
    parsed = urllib.parse.urlparse(url)
    path = parsed.path.rstrip("/").lower()
    if not path:
        return None
    return f"announce|{path}"


def _rns_body_quality_score(row: dict[str, Any], filings_dir: Path) -> int:
    """Higher scores win when two index rows share the same results PDF."""
    snippet = _body_snippet_for_row(row, filings_dir) or ""
    if not snippet:
        return 0
    if _is_investegate_ai_summary_body(snippet):
        return 10
    score = 30
    if "submitted in full unedited text" in snippet.lower():
        score += 50
    if _filing_text_is_substantive(snippet, min_chars=500):
        score += 20
    if len(snippet) >= 3_000:
        score += 15
    return score


def _prefer_rns_results_row(
    existing: dict[str, Any],
    candidate: dict[str, Any],
    *,
    filings_dir: Path,
) -> dict[str, Any]:
    """Pick the index row that best represents a statutory results announcement."""
    ex_pub = str(existing.get("published_at") or "")
    cand_pub = str(candidate.get("published_at") or "")
    if cand_pub > ex_pub:
        winner, loser = dict(candidate), existing
    elif ex_pub > cand_pub:
        winner, loser = dict(existing), candidate
    elif _rns_body_quality_score(candidate, filings_dir) > _rns_body_quality_score(
        existing, filings_dir
    ):
        winner, loser = dict(candidate), existing
    elif _rns_body_quality_score(existing, filings_dir) > _rns_body_quality_score(
        candidate, filings_dir
    ):
        winner, loser = dict(existing), candidate
    else:
        winner, loser = dict(existing), candidate
    if not winner.get("has_body") and loser.get("has_body"):
        winner = {
            **winner,
            "has_body": True,
            "body_path": loser.get("body_path"),
            "body_content_hash": loser.get("body_content_hash"),
        }
    return winner


def _dedupe_rns_rows_by_key(
    filings: list[dict[str, Any]],
    *,
    filings_dir: Path,
    key_fn: Callable[[dict[str, Any]], str | None],
) -> tuple[list[dict[str, Any]], int]:
    winners: dict[str, dict[str, Any]] = {}
    for row in filings:
        key = key_fn(row)
        if not key:
            continue
        current = winners.get(key)
        winners[key] = (
            _prefer_rns_results_row(current, row, filings_dir=filings_dir) if current else dict(row)
        )
    if not winners:
        return filings, 0
    pruned = 0
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in filings:
        key = key_fn(row)
        if not key:
            out.append(row)
            continue
        if key in seen:
            pruned += 1
            continue
        seen.add(key)
        out.append(winners[key])
    return out, pruned


def dedupe_rns_results_document_rows(
    filings: list[dict[str, Any]],
    *,
    filings_dir: Path,
) -> tuple[list[dict[str, Any]], int]:
    """
    Collapse duplicate annual/interim rows that share one LSE PDF.

    Keeps the latest ``published_at`` announcement (not the period-end stub date)
    and prefers full statutory extracts over Investegate AI-summary wrappers.
    """
    return _dedupe_rns_rows_by_key(
        filings,
        filings_dir=filings_dir,
        key_fn=_rns_results_document_key,
    )


def dedupe_rns_investegate_announcement_rows(
    filings: list[dict[str, Any]],
    *,
    filings_dir: Path,
) -> tuple[list[dict[str, Any]], int]:
    """Collapse duplicate Investegate HTML rows (direct vs resolved) for one RNS page."""
    return _dedupe_rns_rows_by_key(
        filings,
        filings_dir=filings_dir,
        key_fn=_rns_investegate_announcement_key,
    )


def dedupe_rns_index_rows(
    filings: list[dict[str, Any]],
    *,
    filings_dir: Path,
) -> tuple[list[dict[str, Any]], int]:
    """Apply results-PDF and Investegate announcement dedupe passes."""
    merged, pruned_pdf = dedupe_rns_results_document_rows(filings, filings_dir=filings_dir)
    merged, pruned_page = dedupe_rns_investegate_announcement_rows(
        merged,
        filings_dir=filings_dir,
    )
    return merged, pruned_pdf + pruned_page


def _propagate_bodies_across_shared_document_urls(
    filings: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], int]:
    """
    Copy ``has_body`` when multiple index entries point at the same document URL.

    Dual-listed UK names (e.g. SHEL.L) often index the same SEC 20-F/6-K twice as
    ``sec_edgar`` and ``ir_allowlist`` with different row ids; only one row is fetched.
    """
    donors_by_url: dict[str, dict[str, Any]] = {}
    for row in filings:
        if not row.get("has_body") or not row.get("body_path"):
            continue
        url_key = _normalize_rns_document_url(str(row.get("url") or ""))
        if not url_key:
            continue
        existing = donors_by_url.get(url_key)
        if existing is None:
            donors_by_url[url_key] = row
            continue
        if str(row.get("published_at") or "") > str(existing.get("published_at") or ""):
            donors_by_url[url_key] = row
    propagated = 0
    updated: list[dict[str, Any]] = []
    for row in filings:
        item = dict(row)
        if not item.get("has_body"):
            url_key = _normalize_rns_document_url(str(item.get("url") or ""))
            donor = donors_by_url.get(url_key) if url_key else None
            if donor is not None:
                item["has_body"] = True
                item["body_path"] = donor.get("body_path")
                if donor.get("body_content_hash"):
                    item["body_content_hash"] = donor["body_content_hash"]
                propagated += 1
        updated.append(item)
    return updated, propagated


def _propagate_bodies_across_shared_filing_ids(
    filings: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], int]:
    """
    Copy ``has_body`` from a sibling row when multiple index entries share one ``id``.

    Investegate often indexes both the HTML announcement and the LSE PDF under the
    same filing id; only one URL may have been fetched (IMB.L own-shares leftovers).
    """
    by_id: dict[str, list[dict[str, Any]]] = {}
    for row in filings:
        row_id = str(row.get("id") or "").strip()
        if row_id:
            by_id.setdefault(row_id, []).append(row)
    propagated = 0
    updated: list[dict[str, Any]] = []
    for row in filings:
        item = dict(row)
        row_id = str(item.get("id") or "").strip()
        if row_id and not item.get("has_body"):
            donor = next(
                (
                    sibling
                    for sibling in by_id.get(row_id, [])
                    if sibling.get("has_body") and sibling.get("body_path")
                ),
                None,
            )
            if donor is not None:
                item["has_body"] = True
                item["body_path"] = donor.get("body_path")
                if donor.get("body_content_hash"):
                    item["body_content_hash"] = donor["body_content_hash"]
                propagated += 1
        updated.append(item)
    updated, url_propagated = _propagate_bodies_across_shared_document_urls(updated)
    return updated, propagated + url_propagated


def _reconcile_ir_allowlist_row_metadata(
    filings: list[dict[str, Any]],
    *,
    bodies_dir: Path,
) -> tuple[list[dict[str, Any]], int]:
    """Re-apply allowlist URL period overrides and body-derived tags for IR rows."""
    reconciled = 0
    updated: list[dict[str, Any]] = []
    for row in filings:
        if not _is_ir_allowlist_row(row):
            updated.append(row)
            continue
        snippet = _body_snippet_for_row(row, bodies_dir)
        refreshed = _apply_headline_period(dict(row), body_snippet=snippet)
        if (
            refreshed.get("period") != row.get("period")
            or refreshed.get("priority") != row.get("priority")
            or refreshed.get("entity_type") != row.get("entity_type")
        ):
            reconciled += 1
        updated.append(refreshed)
    return updated, reconciled


def _rns_row_needs_body_refetch(row: dict[str, Any], filings_dir: Path) -> bool:
    """True when an RNS row lacks a body or only has an Investegate AI-summary wrapper."""
    if not _is_rns_body_fetch_candidate(row):
        return False
    if not row.get("has_body"):
        return True
    snippet = _body_snippet_for_row(row, filings_dir)
    return bool(snippet and _is_investegate_ai_summary_body(snippet))


def _headline_blob(row: dict[str, Any] | str) -> str:
    if isinstance(row, str):
        return (row or "").lower()
    return str(row.get("headline") or "").lower()


def _is_material_corporate_action_row(row: dict[str, Any]) -> bool:
    """True for sale/disposal/acquisition RNS rows that should keep body-fetch budget."""
    headline = _headline_blob(row)
    return any(re.search(pat, headline) for pat in _CORPORATE_ACTION_PATTERNS)


def _is_material_financing_or_programme_row(row: dict[str, Any]) -> bool:
    """Notes consent packs and buyback programme launches (not daily own-share purchases)."""
    headline = _headline_blob(row)
    if any(re.search(pat, headline) for pat in _MATERIAL_FINANCING_PATTERNS):
        return True
    if _ROUTINE_OWN_SHARE_HEADLINE_RE.search(headline) or "director/pdmr" in headline:
        return False
    return any(re.search(pat, headline) for pat in _BUYBACK_PROGRAMME_PATTERNS)


def _is_priority_other_body_row(row: dict[str, Any]) -> bool:
    """``period=other`` rows that should not be dropped by ingest body budgets."""
    return _is_material_corporate_action_row(row) or _is_material_financing_or_programme_row(row)


def _material_other_rns_refetch_priority(row: dict[str, Any]) -> int:
    """Rank non-results RNS for Investegate refetch (ITV Sky sale, consent, buyback, TU)."""
    if _is_material_corporate_action_row(row):
        return 130
    headline = _headline_blob(row)
    if any(re.search(pat, headline) for pat in _MATERIAL_FINANCING_PATTERNS):
        return 125
    if _is_material_financing_or_programme_row(row):
        return 115
    period = str(row.get("period") or "")
    if period == "trading_update":
        return 100
    return 0


def _tagged_statutory_period_refetch_priority(row: dict[str, Any]) -> int:
    """
    Prefer indexed annual/interim statutory results when refetching UK RNS bodies.

    Filings-first is adequate for intra-year numbers when these gaps close before
    M&A/trading ``other`` rows (ITV.L H1 statutory vs Sky sale; eng-20260918-12).
    """
    period = str(row.get("period") or "")
    if period not in {"annual", "interim"}:
        return 0
    if not _is_statutory_results_headline(str(row.get("headline") or "")):
        return 0
    return 200 if period == "annual" else 195


def _investegate_refetch_rank_key(row: dict[str, Any]) -> tuple:
    return (
        -_tagged_statutory_period_refetch_priority(row),
        -_material_other_rns_refetch_priority(row),
        -_other_results_rns_priority(row),
        -(int(row.get("priority") or 0)),
    )


def _body_write_rank_key(row: dict[str, Any]) -> tuple:
    """Sort key for residual body downloads — annual/interim statutory results first."""
    period = str(row.get("period") or "other")
    period_rank = _ir_period_rank(period)
    headline = str(row.get("headline") or "")
    statutory = 0 if _is_statutory_results_headline(headline) else 1
    if period not in {"annual", "interim", "trading_update"}:
        period_rank = 3
    return (
        period_rank,
        statutory,
        -int(row.get("priority") or 0),
        str(row.get("published_at") or ""),
    )


def _is_statutory_results_headline(headline: str) -> bool:
    """True when a headline is a results pack rather than AGM notice or IR deck."""
    blob = (headline or "").lower()
    if any(re.search(pat, blob) for pat in _TRADING_UPDATE_PATTERNS):
        return False
    if re.search(r"\bnotice of agm\b", blob):
        return False
    if re.search(r"\bannual report and accounts and notice\b", blob):
        return False
    if re.search(r"\bpresentation\b", blob) and not re.search(
        r"\b(interim results|full year results|half[- ]year results)\b",
        blob,
    ):
        return False
    if any(re.search(pat, blob) for pat in _ANNUAL_PATTERNS + _INTERIM_PATTERNS):
        return True
    return bool(re.search(r"\bfull year results\b|\binterim results\b", blob))


def select_research_filing_slot_rows(
    filings: list[dict[str, Any]],
    *,
    filings_dir: Path,
    max_filing_slots: int = 3,
) -> list[dict[str, Any]]:
    """
    Pick bodied filings for a bounded director-style read budget.

    Prefer the latest dated annual and interim *results* bodies, then one material
    sale/disposal or trading update ahead of routine ``other`` trivia.
    """
    deduped, _ = dedupe_rns_index_rows(filings, filings_dir=filings_dir)
    picked: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    def _take(row: dict[str, Any]) -> None:
        if len(picked) >= max_filing_slots:
            return
        row_id = str(row.get("id") or "")
        if not row_id or row_id in seen_ids or not row.get("has_body"):
            return
        seen_ids.add(row_id)
        picked.append(row)

    def _latest_results(period: str) -> dict[str, Any] | None:
        candidates = [
            row
            for row in deduped
            if str(row.get("period") or "") == period
            and row.get("has_body")
            and _is_statutory_results_headline(str(row.get("headline") or ""))
        ]
        if not candidates:
            return None
        return max(candidates, key=lambda row: str(row.get("published_at") or ""))

    annual = _latest_results("annual")
    if annual:
        _take(annual)
    interim = _latest_results("interim")
    if interim:
        _take(interim)

    reserved: list[dict[str, Any]] = []
    for row in deduped:
        period = str(row.get("period") or "")
        if not row.get("has_body"):
            continue
        if period == "trading_update":
            reserved.append(row)
        elif period == "other" and _is_priority_other_body_row(row):
            reserved.append(row)
    reserved.sort(
        key=lambda row: (
            0 if _is_priority_other_body_row(row) else 1,
            -_material_other_rns_refetch_priority(row),
            -(int(row.get("priority") or 0)),
            str(row.get("published_at") or ""),
        )
    )
    for row in reserved:
        _take(row)
        if len(picked) >= max_filing_slots:
            break
    return picked


def _annual_report_microsite_media_base(publisher_url: str) -> str:
    """Map annual-report microsite hosts to the corporate media CDN base URL."""
    parsed = urllib.parse.urlparse(publisher_url)
    host = parsed.netloc.lower()
    if host.startswith("annualreport."):
        brand = host.split("annualreport.", 1)[1]
        return f"https://www.{brand}"
    return f"{parsed.scheme}://{parsed.netloc}"


def _score_annual_report_pdf_href(href: str) -> int:
    """Prefer full annual-report PDFs over section splits or 20-F duplicates."""
    lower = href.lower()
    score = 0
    if "annual-report" in lower or "annual_report" in lower:
        score += 100
    if re.search(r"annual-report-20\d{2}\.pdf", lower):
        score += 50
    if "financial-statements" in lower:
        score += 40
    if "form-20-f" in lower or "/20-f" in lower:
        score -= 30
    year_match = re.search(r"20\d{2}", lower)
    if year_match:
        score += int(year_match.group(0)) - 2000
    return score


def _resolve_annual_report_microsite_pdf(publisher_url: str) -> str | None:
    """
    Follow annual-report microsites (e.g. annualreport.gsk.com) to a downloadable PDF.

    Microsites often serve HTML shells at ``/media/*.pdf`` paths; the real PDFs live on
    the parent ``www.{brand}.com/media/...`` CDN.
    """
    if not publisher_url or not publisher_url.startswith("http"):
        return None
    try:
        raw = _http_get(
            publisher_url.rstrip("/"),
            headers={"User-Agent": _INVESTEGATE_USER_AGENT},
            timeout=40,
        )
        page_html = raw.decode("utf-8", errors="replace")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        logger.debug("Annual-report microsite fetch failed for %s: %s", publisher_url, exc)
        return None

    hrefs = re.findall(r'href="([^"]+\.pdf[^"]*)"', page_html, flags=re.I)
    if not hrefs:
        return None

    media_base = _annual_report_microsite_media_base(publisher_url)
    ranked = sorted(set(hrefs), key=_score_annual_report_pdf_href, reverse=True)
    for href in ranked:
        if href.startswith("http"):
            candidate = href
        elif href.startswith("/"):
            candidate = urllib.parse.urljoin(media_base, href)
        else:
            candidate = urllib.parse.urljoin(publisher_url.rstrip("/") + "/", href)
        if candidate.startswith("http"):
            return candidate
    return None


def _resolve_investegate_publisher_annual_report_pdf(html: str) -> str | None:
    """Resolve stub Investegate RNS pages that link to IR annual-report microsites."""
    for pattern in _INVESTEGATE_PUBLISHER_LINK_PATTERNS:
        for match in re.finditer(pattern, html or "", flags=re.I):
            publisher_url = match.group(0).rstrip("/\"'")
            pdf_url = _resolve_annual_report_microsite_pdf(publisher_url)
            if pdf_url:
                return pdf_url
    return None


def _resolve_lse_news_article_embedded_pdf(html: str) -> str | None:
    """
    Follow an LSE ``news-article`` link embedded in Investegate RNS HTML to the PDF.

    Treasury-service and similar RNS pages often only paste a main-market news-article URL
    rather than an ``rns-pdf`` href (eng-20261213-01).
    """
    match = _LSE_RNS_NEWS_ARTICLE_URL_RE.search(html or "")
    if not match:
        return None
    article_url = match.group(0).rstrip("/\"'")
    if _is_lse_rns_pdf_url(article_url):
        return article_url
    return resolve_lse_rns_document_url(article_url)


def resolve_investegate_document_url(html: str) -> str | None:
    """Extract a direct document URL embedded in an Investegate announcement page."""
    pdf_url = resolve_lse_document_url(html)
    if pdf_url:
        return pdf_url
    pdf_url = _resolve_lse_news_article_embedded_pdf(html)
    if pdf_url:
        return pdf_url
    return _resolve_investegate_publisher_annual_report_pdf(html)


def resolve_investegate_lse_pdf_url(url: str | None) -> str | None:
    """
    Upgrade an Investegate announcement URL to the linked LSE RNS PDF when present.

    Returns ``url`` unchanged when it already points at an LSE PDF or is not Investegate.
    """
    if not url or not url.startswith("http"):
        return url
    if _is_lse_rns_pdf_url(url):
        return url
    if "investegate.co.uk/announcement/" not in url:
        return url
    try:
        raw = _http_get(url, headers={"User-Agent": _INVESTEGATE_USER_AGENT}, timeout=40)
        html = raw.decode("utf-8", errors="replace")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        logger.debug("Investegate page fetch failed for %s: %s", url, exc)
        return url
    pdf_url = resolve_investegate_document_url(html)
    return pdf_url or url


_IR_ALLOWLIST_HEADLINE_PREFIX = re.compile(
    r"^ir allowlist document(?:\s+[—–-]\s*)?",
    flags=re.I,
)


def _headline_for_period_classify(row: dict[str, Any], headline: str) -> str:
    """Drop the synthetic IR-allowlist prefix so FCA ``IR`` is not read as interim."""
    cleaned = _IR_ALLOWLIST_HEADLINE_PREFIX.sub("", headline or "").strip()
    if cleaned:
        return cleaned
    url = str(row.get("url") or "")
    filename = url.rsplit("/", 1)[-1] if url else ""
    return filename or headline


def _apply_headline_period(
    row: dict[str, Any],
    *,
    candidate: dict[str, Any] | None = None,
    body_snippet: str | None = None,
) -> dict[str, Any]:
    """Re-classify period and entity_type from headline, CH metadata, and body cues."""
    item = dict(row)
    if candidate:
        if candidate.get("headline"):
            item["headline"] = candidate["headline"]
        if candidate.get("published_at") and not item.get("published_at"):
            item["published_at"] = candidate["published_at"]
    headline = str(item.get("headline") or "")
    summary = str(item.get("summary") or "")
    category = item.get("category")
    classify_headline = _headline_for_period_classify(item, headline)
    period = classify_companies_house_period(summary or classify_headline, category=category)
    if period is None:
        period = classify_filing_period(
            classify_headline,
            category=category,
            form=item.get("form"),
        )
    url_period = None
    if _is_ir_allowlist_row(item) or str(category or "") == "ir_allowlist":
        url_period = _ir_allowlist_period_from_url(str(item.get("url") or ""))
    if url_period and url_period != "other":
        # Curated allowlist URLs (RA25 / FY-2025) beat body H1/Q4 comparatives
        # and the synthetic "IR allowlist document" headline.
        period = url_period
    elif item.get("source") == "hkex_direct" and item.get("hkex_period"):
        # HKEX headline category (Quarterly Results, Profit Warning) is the
        # regulator's own label; "RESULTS FOR THE THREE MONTHS ENDED…" is not.
        period = str(item["hkex_period"])
    elif item.get("source") == "amf_direct" and item.get("amf_period"):
        # AMF subtype code + bilingual headline cues; French titles
        # ("Résultats du 1er semestre") do not classify via the RNS rules.
        period = str(item["amf_period"])
    elif item.get("source") == "cision_direct" and item.get("cision_period"):
        # Swedish report headlines ("Volvo Group – the second quarter 2026",
        # "Interim report 1 January - 30 June") carry no RNS period wording.
        period = str(item["cision_period"])
    elif item.get("source") == "esef_direct":
        # Headlines are "ESEF report period end YYYY-MM-DD". iXBRL extracts
        # often start mid-statement, so RNS headline/body rules return other.
        # The ESEF mandate is the annual financial report, including a June
        # or September year-end (Pernod Ricard). An explicit interim marker
        # is the only reason to consult the month.
        esef_period = _esef_period_from_period_end(
            str(item.get("period_end") or ""),
            row=item,
        )
        if esef_period:
            period = esef_period
    elif (
        period == "other"
        and body_snippet
        and not _headline_blocks_body_period_reclassify(classify_headline)
    ):
        body_period = classify_filing_period(
            body_snippet[:4000],
            category=category,
            form=item.get("form"),
        )
        if body_period != "other":
            period = body_period
    item["period"] = period
    item["entity_type"] = classify_filing_entity_type(item, body_snippet=body_snippet)
    item["priority"] = _priority_score(
        headline,
        period,
        entity_type=str(item.get("entity_type") or "other"),
    )
    return item


def resolve_investegate_url(
    row: dict[str, Any],
    *,
    ticker: str,
    company_name: str,
    cache: list[dict[str, Any]] | None = None,
) -> str | None:
    """Resolve a Google News wrapper URL to a direct Investegate announcement URL."""
    url = str(row.get("url") or "")
    if "investegate.co.uk/announcement/" in url or _is_lse_rns_url(url):
        return url
    if "news.google.com" in url:
        decoded = resolve_google_news_publisher_url(url)
        if decoded and "news.google.com" not in decoded:
            lower = decoded.lower()
            if "investegate.co.uk/announcement/" in lower or _is_lse_rns_url(decoded):
                return decoded
    if "news.google.com" not in url:
        return None
    candidates = cache or fetch_filings_investegate_company(
        ticker=ticker,
        company_name=company_name,
    )
    headline = str(row.get("headline") or "").strip().lower()
    headline = re.sub(r"\s*-\s*investegate\s*$", "", headline, flags=re.I)
    date_prefix = str(row.get("published_at") or "")[:10]
    for candidate in candidates:
        cand_headline = str(candidate.get("headline") or "").strip().lower()
        cand_date = str(candidate.get("published_at") or "")[:10]
        if date_prefix and cand_date and date_prefix != cand_date:
            continue
        if headline and (
            headline in cand_headline
            or cand_headline in headline
            or headline_relevant_to_issuer(cand_headline, headline, ticker)
        ):
            return str(candidate.get("url") or "") or None
    return None


def enrich_filing_rows(
    rows: list[dict[str, Any]],
    *,
    ticker: str,
    company_name: str,
) -> list[dict[str, Any]]:
    """Rewrite wrapper URLs and merge direct Investegate links where possible."""
    investegate_rows = fetch_filings_investegate_company(
        ticker=ticker,
        company_name=company_name,
    )
    by_url = {str(row.get("url") or ""): row for row in investegate_rows if row.get("url")}
    enriched: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    for row in rows:
        item = dict(row)
        resolved = resolve_investegate_url(
            item,
            ticker=ticker,
            company_name=company_name,
            cache=investegate_rows,
        )
        candidate = by_url.get(resolved) if resolved else None
        if resolved:
            item["url"] = resolved
            if item.get("source") == "google_news_investegate":
                item["source"] = "investegate_resolved"
        item = _apply_headline_period(item, candidate=candidate)
        item = _standardise_rns_index_row_url(item)
        url = str(item.get("url") or "")
        if url:
            seen_urls.add(url)
        enriched.append(item)
    for row in investegate_rows:
        url = str(row.get("url") or "")
        if url and url not in seen_urls:
            enriched.append(_apply_headline_period(row))
            seen_urls.add(url)
    return enriched


_EXCHANGE_SUFFIXES = (
    ".L",
    ".AX",
    ".TO",
    ".DE",
    ".PA",
    ".AS",
    ".MI",
    ".BR",
    ".HE",
    ".MC",
    ".IR",
    ".LS",
    ".AT",
    ".VI",
    ".ST",
    ".SW",
    ".HK",
    ".SI",
)


def _epic(ticker: str) -> str:
    return ticker.replace(".L", "").replace(".l", "").strip().upper()


def _base_symbol(ticker: str) -> str:
    """Strip common Yahoo exchange suffixes for headline matching."""
    t = (ticker or "").strip().upper()
    for suf in _EXCHANGE_SUFFIXES:
        if t.endswith(suf):
            return t[: -len(suf)]
    return t


_CLASS_SHARE_EPIC = re.compile(r"^([A-Z0-9]{1,6})-[A-Z]$")


def _google_news_quote_term(token: str) -> str:
    """Quote tokens that contain Google search operators (hyphen is NOT)."""
    cleaned = (token or "").strip()
    if not cleaned:
        return ""
    if any(ch in cleaned for ch in "-./"):
        return f'"{cleaned}"'
    return cleaned


def _google_news_symbol_clause(ticker: str) -> str:
    """Issuer symbol terms for Google News, with class-share aliases quoted."""
    terms: list[str] = []
    seen: set[str] = set()

    def _add(token: str) -> None:
        quoted = _google_news_quote_term(token)
        if quoted and quoted not in seen:
            seen.add(quoted)
            terms.append(quoted)

    _add(ticker)
    epic = _base_symbol(ticker)
    _add(epic)
    match = _CLASS_SHARE_EPIC.match(epic)
    if match:
        # Bare 2-letter class roots (HM from HM-B) collide with unrelated acronyms
        # (HM Prison) and drown real issuer hits — require at least 3 chars (GIB).
        root = match.group(1)
        if len(root) >= 3:
            _add(root)
    return " OR ".join(terms)


# Alternate LSE/ISE EPICs seen in RNS headlines and Ticker.app metadata (primary EPIC first).
_UK_RNS_EPIC_ALIASES: dict[str, tuple[str, ...]] = {
    "GFTU": ("GN5",),  # Grafton Group: LSE GFTU / ISE GN5
    "C5H": ("CRN",),  # Cairn Homes: ISE C5H.IR / LSE CRN CDI Investegate epic
}

# EPIC collisions on Investegate RNS slugs (prior issuer still indexed under same EPIC).
_UK_RNS_INVESTEGATE_URL_SLUG_MARKERS: dict[str, tuple[str, ...]] = {
    "AMC": ("airtel-mobile-commerce",),
}


def _uk_rns_epics(ticker: str) -> list[str]:
    """Return primary UK EPIC plus known alternate symbols for the issuer."""
    primary = _base_symbol(ticker).upper()
    if not primary:
        return []
    epics = [primary]
    for alias in _UK_RNS_EPIC_ALIASES.get(primary, ()):
        alias_u = str(alias).strip().upper()
        if alias_u and alias_u not in epics:
            epics.append(alias_u)
    return epics


def _investegate_row_matches_issuer(
    row: dict[str, Any],
    *,
    ticker: str,
    company_name: str,
) -> bool:
    """Reject Investegate rows whose RNS slug belongs to a different issuer (AMC epic reuse)."""
    url = str(row.get("url") or "").lower()
    epic = _base_symbol(ticker).upper()
    markers = _UK_RNS_INVESTEGATE_URL_SLUG_MARKERS.get(epic)
    if markers:
        if not any(marker in url for marker in markers):
            return False
        return True
    headline = str(row.get("headline") or "")
    source = str(row.get("source") or "")
    if source in {"investegate_direct", "investegate_resolved"} and headline:
        if headline_relevant_to_issuer(headline, company_name, ticker):
            return True
        # Bare titles on the issuer company page (e.g. "Half-year Financial Results").
        if source == "investegate_direct":
            return True
        return False
    return True


_ISSUER_STOPWORDS = frozenset(
    {
        "plc",
        "ltd",
        "limited",
        "group",
        "holdings",
        "holding",
        "company",
        "companies",
        "the",
        "and",
        "inc",
        "corp",
        "corporation",
        "sa",
        "ag",
        "nv",
        "se",
        # Swedish "(publ)" — bare token must not match English "public"/"publication".
        "publ",
    }
)

# Sector/generic tokens must not alone prove issuer relevance (HBR.L vs DCC Energy plc).
_ISSUER_WEAK_HEADLINE_TOKENS = frozenset(
    {
        "energy",
        "resources",
        "mining",
        "capital",
        "financial",
        "international",
        "global",
        "media",
        "digital",
        "health",
        "pharma",
        "technology",
    }
)

# Headline brand aliases when Yahoo legal names omit the trading brand (e.g. H&M).
_ISSUER_HEADLINE_BRAND_ALIASES: dict[str, tuple[str, ...]] = {
    "HM-B": (
        "h&m",
        "h & m",
        "hm group",
        "hennes & mauritz",
        "hennes and mauritz",
    ),
}


def _strip_legal_name_noise(company_name: str) -> str:
    """Drop trailing legal forms / parentheticals before issuer token extraction."""
    lower = (company_name or "").lower()
    lower = re.sub(r"\([^)]*publ[^)]*\)", " ", lower)
    for suf in (
        " plc",
        " limited",
        " ltd",
        " sa",
        " se",
        " ag",
        " nv",
        " ab",
        " inc",
        " corp",
        " corporation",
    ):
        if lower.endswith(suf):
            lower = lower[: -len(suf)].strip()
    return re.sub(r"\s+", " ", lower).strip(" ,.-/")


def _issuer_name_phrases(company_name: str) -> list[str]:
    """Leading multi-word brand phrases (e.g. ``me group`` from ME Group International)."""
    lower = _strip_legal_name_noise(company_name)
    words = [w for w in re.split(r"[^a-z0-9]+", lower) if w]
    phrases: list[str] = []
    if len(words) >= 2:
        phrases.append(f"{words[0]} {words[1]}")
    if len(words) >= 3:
        phrases.append(f"{words[0]} {words[1]} {words[2]}")
    return phrases


# UK EPICs that collide with unrelated issuer tokens (VCT = Victrex vs Venture Capital Trust).
_AMBIGUOUS_UK_EPICS: frozenset[str] = frozenset({"VCT"})

_VCT_TRUST_HEADLINE = re.compile(
    r"\b(?:\d+\s+)?(?:[\w&]+\s+)*vct\s+plc\b",
    re.I,
)


def _issuer_distinctive_tokens(company_name: str) -> list[str]:
    cleaned = _strip_legal_name_noise(company_name)
    return [
        tok
        for tok in re.split(r"[^a-z0-9]+", cleaned)
        if len(tok) >= 4 and tok not in _ISSUER_STOPWORDS
    ]


def _epic_match_is_ambiguous_noise(
    text: str,
    epic: str,
    *,
    company_name: str,
) -> bool:
    """True when an EPIC word-boundary hit is a known homonym (e.g. VCT trust vs Victrex)."""
    if epic.upper() not in _AMBIGUOUS_UK_EPICS:
        return False
    lower = (text or "").lower()
    if any(tok in lower for tok in _issuer_distinctive_tokens(company_name)):
        return False
    epic_l = epic.lower()
    # Victrex RNS often ends with " - VCT".
    if re.search(rf"[-–]\s*{re.escape(epic_l)}\s*$", lower):
        return False
    if _VCT_TRUST_HEADLINE.search(lower):
        return True
    # "ProVen VCT", "Foresight 4 VCT", etc.
    return bool(re.search(r"\b\w+\s+vct\b", lower))


def _headline_blocks_body_period_reclassify(headline: str) -> bool:
    """True when body OCR must not promote a routine/operating headline to results."""
    blob = (headline or "").lower()
    return any(re.search(pat, blob) for pat in _HEADLINE_BODY_PERIOD_BLOCK_PATTERNS)


def _is_third_party_collateral_rns_headline(headline: str) -> bool:
    """
    Investegate/Google rows that mention Rio (EPIC collision) but are another issuer's RNS.
    """
    blob = (headline or "").strip().lower()
    if not blob:
        return False
    if re.match(r"^svm\b", blob) and "rio" in blob:
        return True
    if re.match(r"^sovereign metals\b", blob):
        return True
    return False


def headline_relevant_to_issuer(headline: str, company_name: str, ticker: str) -> bool:
    """True when the headline mentions the EPIC or a meaningful company-name token."""
    text = (headline or "").lower()
    if not text:
        return False
    for epic in _uk_rns_epics(ticker):
        epic_l = epic.lower()
        if epic_l and re.search(rf"\b{re.escape(epic_l)}\b", text, flags=re.IGNORECASE):
            if _epic_match_is_ambiguous_noise(text, epic, company_name=company_name):
                continue
            return True
        # ASX Markit headlines often end with " - CSL" / " - WOR".
        if epic_l and re.search(rf"[-–]\s*{re.escape(epic_l)}\s*$", text, flags=re.IGNORECASE):
            return True
    base = _base_symbol(ticker).upper()
    for alias in _ISSUER_HEADLINE_BRAND_ALIASES.get(base, ()):
        if alias and alias.lower() in text:
            return True
    for phrase in _issuer_name_phrases(company_name):
        if phrase in text:
            return True
    tokens = _issuer_distinctive_tokens(company_name)
    # Prefer word-boundary hits so short legal scraps (e.g. ``publ``) cannot
    # match unrelated English words like ``public``.
    matched = [tok for tok in tokens[:4] if re.search(rf"\b{re.escape(tok)}\b", text)]
    if not matched:
        return False
    if any(tok not in _ISSUER_WEAK_HEADLINE_TOKENS for tok in matched):
        return True
    return False


def _companies_house_ocr_enabled() -> bool:
    flag = (os.environ.get("COMPANIES_HOUSE_OCR") or "1").strip().lower()
    return flag not in {"0", "false", "no", "off"}


def _ocr_pdf_text(raw: bytes, *, max_pages: int | None = None) -> str | None:
    """OCR image-only PDF pages when pypdf returns no text layer."""
    if not _companies_house_ocr_enabled():
        return None
    try:
        import fitz  # pymupdf
        import pytesseract
        from PIL import Image
    except ImportError:
        logger.info(
            "Companies House OCR skipped — install pymupdf, pytesseract, Pillow "
            "and system tesseract-ocr"
        )
        return None

    page_limit = max_pages if max_pages is not None else CH_OCR_MAX_PAGES
    try:
        doc = fitz.open(stream=raw, filetype="pdf")
        scale = max(72, CH_OCR_DPI) / 72.0
        matrix = fitz.Matrix(scale, scale)
        chunks: list[str] = []
        for index, page in enumerate(doc):
            if index >= page_limit:
                break
            pixmap = page.get_pixmap(matrix=matrix, alpha=False)
            image = Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)
            page_text = (pytesseract.image_to_string(image) or "").strip()
            if page_text:
                chunks.append(page_text)
            joined = "\n\n".join(chunks)
            if len(joined) >= FILINGS_BODY_MAX_CHARS:
                break
        text = "\n\n".join(chunks).strip()
        if text:
            logger.info(
                "Companies House OCR extracted %s chars from %s page(s)",
                len(text),
                min(page_limit, len(doc)),
            )
        return text or None
    except Exception as exc:  # noqa: BLE001
        logger.debug("Companies House OCR failed: %s", exc)
        return None


def _extract_ch_zip_ixbrl(raw: bytes) -> str | None:
    """Extract narrative text from a Companies House iXBRL zip package."""
    try:
        with zipfile.ZipFile(BytesIO(raw)) as zf:
            html_names = sorted(
                (
                    name
                    for name in zf.namelist()
                    if name.lower().endswith((".html", ".xhtml", ".htm"))
                    and not name.startswith("__MACOSX")
                ),
                key=lambda name: zf.getinfo(name).file_size,
                reverse=True,
            )
            for name in html_names:
                try:
                    payload = zf.read(name)
                except (KeyError, OSError):
                    continue
                text = _extract_ixbrl_html_text(payload.decode("utf-8", errors="replace"))
                if not text or len(text) < 200:
                    text = _strip_html(payload.decode("utf-8", errors="replace"))
                if text and len(text) >= 200:
                    composed = _compose_filing_body_with_depth_sections(text)
                    return composed or text
    except (zipfile.BadZipFile, OSError) as exc:
        logger.debug("CH zip iXBRL extract failed: %s", exc)
    return None


def _extract_filing_document_text(raw: bytes, content_type: str) -> str | None:
    """Extract searchable text from a filing document (PDF, HTML, iXBRL, or zip)."""
    ct = (content_type or "").lower()
    if ct == "application/zip" or raw[:2] == b"PK":
        return _extract_ch_zip_ixbrl(raw)
    if raw[:4] == b"%PDF" or "pdf" in ct:
        text = _extract_pdf_text(raw)
        if not text or len(text) < 200:
            text = _extract_pdf_text_fitz(raw)
        needs_ocr = not text or len(text) < 200 or _ch_body_lacks_financial_depth(text)
        if needs_ocr:
            ocr_text = _ocr_pdf_text(raw)
            if ocr_text:
                ocr_composed = _compose_filing_body_with_depth_sections(ocr_text) or ocr_text
                if text and len(text) >= 200:
                    return (
                        ocr_composed
                        if _score_ch_body_text(ocr_composed) > _score_ch_body_text(text)
                        else text
                    )
                return ocr_composed
        if text and len(text) >= 200:
            return text
        return text
    if _is_ixbrl_html(raw) or "xhtml" in ct:
        return _extract_ixbrl_html_text(raw.decode("utf-8", errors="replace"))
    return _strip_html(raw.decode("utf-8", errors="replace"))


_PDF_DEPTH_SECTION_MARKERS: tuple[tuple[str, int], ...] = (
    (r"Profit to Cash Conversion and Free Cash Flow", 1),
    (r"\bCONSOLIDATED (?:STATEMENT OF )?CASH FLOW", 1),
    (r"\bCONSOLIDATED CASH FLOW STATEMENT", 1),
    (r"\bSTATEMENT OF CASH FLOWS\b", 1),
    (r"\bCASH FLOW STATEMENT\b", 1),
    (r"\bCONSOLIDATED (?:INCOME|STATEMENT OF COMPREHENSIVE INCOME)\b", 1),
    (r"\bCONSOLIDATED BALANCE SHEET\b", 1),
    (r"\bCONSOLIDATED STATEMENT OF FINANCIAL POSITION\b", 1),
    (r"\b(?:NOTE|NOTES)\s+(?:TO THE )?(?:FINANCIAL|GROUP) STATEMENTS\b", 2),
    (r"\bEXCEPTIONAL ITEMS?\b", 2),
    (r"\bADJUSTING ITEMS?\b", 2),
    (r"\b(?:NOTE|NOTES)\s+\d+[\.\s\-–—]*(?:Exceptional|Adjusting items?)", 2),
    (r"\b(?:NOTE|NOTES)\s+\d+[\.\s\-–—]*Borrowings\b", 2),
    (r"\b(?:NON[- ]CURRENT )?BORROWINGS\b", 2),
    (r"\b(?:DEFINED BENEFIT|PENSION(?: SCHEME| OBLIGATIONS?)?)\b", 2),
    (r"\b(?:FINANCIAL )?COVENANTS?\b", 2),
    (r"\bGOING CONCERN\b", 2),
    (r"\bRELATED PARTY TRANSACTIONS?\b", 3),
    (r"\bRELATED PARTIES\b", 3),
    (r"\bSEGMENT(?:AL)? (?:INFORMATION|ANALYSIS|REPORTING)\b", 3),
    (r"\bGEOGRAPHIC(?:AL)? (?:INFORMATION|SEGMENTS?|ANALYSIS)\b", 3),
    (r"\bANALYSIS BY SEGMENT\b", 3),
    (r"\bOPERATING SEGMENTS?\b", 3),
    (r"\bPRINCIPAL RISKS?(?: AND UNCERTAINTIES)?\b", 2),
    (r"\bVIABILITY STATEMENT\b", 2),
    (r"\b(?:LEGAL|REGULATORY)[-/ ]RISKS?\b", 2),
    (r"\bRISK MANAGEMENT\b", 3),
)


def _extract_pdf_depth_sections(full_text: str, *, skip_before: int = 0) -> list[str]:
    """Pull windows for cash-flow, pensions, covenants, adjusting items, and segment tables."""
    sections: list[str] = []
    used_ranges: list[tuple[int, int]] = []
    for pattern, _rank in _PDF_DEPTH_SECTION_MARKERS:
        for match in re.finditer(pattern, full_text, flags=re.I):
            if match.start() < skip_before:
                continue
            start = max(skip_before, match.start() - 150)
            end = min(len(full_text), match.end() + _PDF_DEPTH_SECTION_CHARS)
            if any(start < used_end and end > used_start for used_start, used_end in used_ranges):
                continue
            chunk = full_text[start:end].strip()
            if len(chunk) < 80:
                continue
            sections.append(chunk)
            used_ranges.append((start, end))
            if len(sections) >= _PDF_DEPTH_MAX_SECTIONS:
                return sections
    return sections


def _compose_filing_body_with_depth_sections(full_text: str) -> str | None:
    """
    Compose filing body text with page-range depth extract.

    Keeps the opening narrative, then splices consolidated cash-flow statements,
    pension/covenant notes, adjusting items, and related-party / segment disclosures
    that often sit beyond the first ~30 pages of annual reports and filed accounts.
    """
    if not full_text.strip():
        return None

    stripped = full_text.strip()
    if len(stripped) <= FILINGS_BODY_MAX_CHARS:
        # IR results decks and mid-size PDFs often place FCF/pension bridges after ~28k chars;
        # keep the full extract when it already fits the body budget.
        return stripped

    lead_limit = min(_PDF_DEPTH_LEAD_CHARS, len(full_text))
    lead = full_text[:lead_limit].rstrip()
    depth_sections = _extract_pdf_depth_sections(full_text, skip_before=lead_limit)

    parts = [lead]
    for section in depth_sections:
        parts.append("\n\n---\n\n" + section)

    text = "".join(parts).strip()
    if len(text) > FILINGS_BODY_MAX_CHARS:
        text = text[:FILINGS_BODY_MAX_CHARS] + "\n\n[truncated]"
    return text or None


def _compose_pdf_body_text(pages: list[str]) -> str | None:
    """Compose filing body text from PDF pages (see :func:`_compose_filing_body_with_depth_sections`)."""
    full = "\n".join(page.strip() for page in pages if page and page.strip())
    return _compose_filing_body_with_depth_sections(full)


def _extract_pdf_text(raw: bytes) -> str | None:
    """Best-effort PDF text extract; returns None when pypdf is unavailable or empty."""
    try:
        from io import BytesIO

        from pypdf import PdfReader
    except ImportError:
        logger.info("pypdf not installed — cannot parse PDF filing bodies")
        return None
    try:
        reader = PdfReader(BytesIO(raw))
        pages: list[str] = []
        from value_investor.library_ingest_budget import active_hang_watch

        watch = active_hang_watch()
        if watch is not None:
            watch.begin_parse()
        for index, page in enumerate(reader.pages):
            if index >= _PDF_EXTRACT_MAX_PAGES:
                break
            if watch is not None and watch.parse_stall():
                logger.warning("PDF parse stopped (%s) after %s pages", watch.stop_reason, index)
                break
            try:
                page_text = page.extract_text() or ""
            except Exception:  # noqa: BLE001
                continue
            if page_text.strip():
                pages.append(page_text)
            if watch is not None:
                watch.note_parse_progress()
        return _compose_pdf_body_text(pages)
    except Exception as exc:  # noqa: BLE001
        logger.debug("PDF extract failed: %s", exc)
        return None


def _extract_pdf_text_fitz(raw: bytes) -> str | None:
    """Alternate PDF text extract via pymupdf when pypdf output fails validation."""
    try:
        import fitz  # pymupdf
    except ImportError:
        return None
    try:
        doc = fitz.open(stream=raw, filetype="pdf")
        pages: list[str] = []
        for index, page in enumerate(doc):
            if index >= _PDF_EXTRACT_MAX_PAGES:
                break
            try:
                page_text = page.get_text() or ""
            except Exception:  # noqa: BLE001
                continue
            if page_text.strip():
                pages.append(page_text)
        return _compose_pdf_body_text(pages)
    except Exception as exc:  # noqa: BLE001
        logger.debug("pymupdf PDF extract failed: %s", exc)
        return None


def resolve_filings_regime(market: str | None, ticker: str) -> str:
    """
    Choose filing source regime for a ticker.

    Explicit market ids win; otherwise infer from Yahoo-style suffixes.
    """
    m = (market or "").strip().lower()
    if m in {"sp500", "nasdaq100", "sp400", "us", "nyse", "nasdaq", "us_adr_asia"}:
        return "sec_edgar"
    if m in {"ftse350", "ftse_smallcap", "aim", "uk", "lse"}:
        return "uk_rns"
    if m in {"asx200", "asx"}:
        return "asx_announcements"
    if m in {
        "euro_stoxx50",
        "euro_depth",
        "dax",
        "cac40",
        "ibex35",
        "ftse_mib",
        "aex",
        "bel20",
        "atx",
        "psi20",
        "smi",
        "omxs30",
        "iseq20",
        "eu",
    }:
        return "euro_filings"
    if m in {"tsx60", "tsx", "canada"}:
        return "tsx_announcements"
    if m in {"hang_seng", "sti", "hk", "sgx", "asia"}:
        return "asia_filings"

    t = (ticker or "").strip().upper()
    if t.endswith(".L"):
        return "uk_rns"
    if t.endswith(".AX"):
        return "asx_announcements"
    if t.endswith(".TO"):
        return "tsx_announcements"
    if t.endswith(".HK") or t.endswith(".SI"):
        return "asia_filings"
    if any(
        t.endswith(suf)
        for suf in _EXCHANGE_SUFFIXES
        if suf not in {".L", ".AX", ".TO", ".HK", ".SI"}
    ):
        return "euro_filings"
    # Bare US-style symbols (library research) → EDGAR
    if re.fullmatch(r"[A-Z]{1,5}", _epic(t)):
        return "sec_edgar"
    return "uk_rns"


def ir_allowlist_direct_eligible(ticker: str) -> bool:
    """True when configured IR allowlist URLs can deepen indexed rows lacking bodies."""
    return bool(fetch_filings_ir_allowlist(ticker))


def filing_source_surface(market: str | None, ticker: str) -> str:
    """Fetch-surface label for a ticker: the regime plus any direct adapter it gains.

    Parked ingest leftovers are stamped with this; when it changes (a new adapter
    ships for the regime) the parked name is released for one retry. Bare regime
    is the baseline for rows parked before stamping existed.
    """
    regime = resolve_filings_regime(market, ticker)
    if regime == "asia_filings" and is_hkex_ticker(ticker):
        return f"{regime}+hkex_direct"
    if regime == "asia_filings" and ir_allowlist_direct_eligible(ticker):
        return f"{regime}+ir_allowlist_direct"
    if regime == "euro_filings" and amf_eligible(ticker):
        return f"{regime}+amf_direct"
    if regime == "euro_filings" and cision_eligible(ticker):
        return f"{regime}+cision_direct"
    if regime == "euro_filings" and ir_allowlist_direct_eligible(ticker):
        return f"{regime}+ir_allowlist_direct"
    return regime


def _sec_user_agent() -> str:
    # SEC fair-access policy expects an identifying UA with a contact email.
    return (
        os.environ.get("SEC_USER_AGENT")
        or "value-investor-research/0.1 (contact: research@example.com)"
    )


def classify_rns_headline(
    headline: str,
    *,
    category: str | None = None,
) -> str:
    """
    Tag UK RNS announcement headlines as ``annual``, ``interim``, ``trading_update``, or ``other``.

    Trading updates are classified before interim quarter cues so a headline like
    "Q1 Trading Update" is not treated as interim results.
    """
    blob = f"{headline or ''} {category or ''}".lower()

    if re.search(r"\bannual report and accounts\b", blob):
        return "annual"

    # Dividends / buybacks / exchange offers are not results packs.
    if re.search(
        r"\b(interim dividend|final dividend|dividend timetable|equivalent dividend payments?|"
        r"transactions? in own shares|director/?pdmr|exchange offers?|total voting rights|"
        r"block listing)\b",
        blob,
    ):
        return "other"
    if any(re.search(pat, blob) for pat in _NON_RESULTS_RNS_PATTERNS):
        return "other"
    if any(re.search(pat, blob) for pat in _MATERIAL_FINANCING_PATTERNS):
        return "other"
    if any(re.search(pat, blob) for pat in _BUYBACK_PROGRAMME_PATTERNS):
        return "other"

    if any(re.search(pat, blob) for pat in _TRADING_UPDATE_PATTERNS):
        return "trading_update"

    if any(re.search(pat, blob) for pat in _OPERATIONS_PRODUCTION_UPDATE_PATTERNS):
        return "trading_update"

    if re.search(r"\b20\d{2}\s*fy\b|\bfy\s*20\d{2}\b", blob) and re.search(
        r"\bresults presentation\b|\bfy results\b",
        blob,
    ):
        return "annual"

    # Dr. Martens-style "H1 FY27 Results" must not match ``fy\d+ results`` annual cues alone.
    if re.search(r"\bh[12]\s+(?:fy\s*)?\d{2,4}\s+results\b", blob):
        return "interim"

    if any(re.search(pat, blob) for pat in _ANNUAL_PATTERNS):
        return "annual"
    if any(re.search(pat, blob) for pat in _INTERIM_PATTERNS):
        if re.search(r"\b(?:production|operations?)\b", blob) and not re.search(
            r"\b(?:interim|half[- ]year)\s+results\b",
            blob,
        ):
            return "trading_update"
        if re.search(r"\bpresentation\b", blob) and not re.search(
            r"\binterim results\b|\bhalf[- ]year results\b",
            blob,
        ):
            return "other"
        return "interim"
    # FCA-style codes sometimes appear in provider metadata.
    # Do not treat the synthetic "IR allowlist document" prefix as interim results.
    if "allowlist" not in blob:
        if re.search(r"\b(fr|final results)\b", blob):
            return "annual"
        if re.search(r"\bannual\b", blob) and not re.search(
            r"\b(?:annual )?general meetings?\b|\bagm\b",
            blob,
        ):
            return "annual"
        if re.search(r"\b(ir|half[- ]year report|interim results)\b", blob):
            return "interim"
    elif re.search(r"\b(half[- ]year report|interim results|hy\d{2})\b", blob, re.I):
        return "interim"
    if "allowlist" in blob:
        if re.search(r"(annual[-_]report|full[-_]year|ara\d{2})", blob, re.I):
            return "annual"
        if re.search(r"hy\d{2}", blob, re.I):
            return "interim"
    return "other"


def classify_filing_period(
    headline: str,
    *,
    category: str | None = None,
    form: str | None = None,
) -> str:
    """
    Return ``annual``, ``interim``, ``trading_update``, or ``other``.

    Uses SEC form types when present, else :func:`classify_rns_headline`.
    """
    if form:
        form_u = str(form).strip().upper()
        if form_u in SEC_ANNUAL_FORMS:
            return "annual"
        if form_u in SEC_INTERIM_FORMS:
            return "interim"
        if form_u in SEC_OTHER_FORMS or form_u.startswith("8-K"):
            return "other"

    return classify_rns_headline(headline, category=category)


def classify_companies_house_period(
    description: str,
    *,
    category: str | None = None,
) -> str | None:
    """Map Companies House account filing descriptions to ``period`` tags."""
    blob = f"{description or ''} {category or ''}".lower()
    if re.search(r"accounts-type-(?:group|full|total-exemption-full|medium|small)", blob):
        return "annual"
    if re.search(r"accounts-type-interim", blob):
        return "interim"
    if (category or "").lower() == "accounts":
        if re.search(r"\binterim\b", blob):
            return "interim"
        if re.search(
            r"\b(?:group|full|medium|small|micro(?:-entity)?|total-exemption-full)\b",
            blob,
        ):
            return "annual"
    return None


_S838_BODY_PATTERNS = (
    r"\bs\.?\s*838\b",
    r"\bsection\s+838\b",
    r"\bsections\s+836\s+and\s+838\b",
    r"\bparent company financial statements\b",
    r"\bsolely as an individual company\b",
    r"\binformation about .+ solely as an individual company\b",
    r"\bdistributable reserves?\b",
)
_HOLDING_DISCLOSURE_PATTERNS = (
    r"\bform\s*8\.3\b",
    r"\bform\s*8\.5\b",
    # Irish Takeover Panel EPT stubs (Form 38.5) and dealer disclosures on other issuers.
    r"\bform\s*38\.5\b",
    # eng-20261230-04: BARC.L igc-20261230-01 — Investegate slugs drop spaces (form8-5…, irishform38-5…).
    # eng-20270101-02: BARC.L igc-20270101-01 — form8-3… major-holding stubs (Sprott PUT).
    r"form8[\-\.]3",
    r"form8[\-\.]5",
    r"form38[\-\.]5",
    r"\birishform38\b",
    r"\birish takeover panel\b",
    r"\bept/non-ri\b",
    r"\bnotification of major holdings\b",
    r"\bsection\s+838\b.*\bdisclosure\b",
    r"\bholding[s]?\s+disclosure\b",
    r"\bholding\(s\)\s+in\s+company\b",
)


def classify_filing_entity_type(
    row: dict[str, Any],
    *,
    body_snippet: str | None = None,
) -> str:
    """
    Tag whether a filing is consolidated group results vs a holding / s.838 stub.

    Returns ``consolidated``, ``s838_holding``, ``holding_disclosure``, or ``other``.
    """
    headline = str(row.get("headline") or "")
    summary = str(row.get("summary") or "")
    category = str(row.get("category") or "")
    source = str(row.get("source") or "")
    url = str(row.get("url") or "")
    blob = f"{headline} {summary} {category} {url}".lower()

    if any(re.search(pat, blob, flags=re.I) for pat in _HOLDING_DISCLOSURE_PATTERNS):
        return "holding_disclosure"

    body = (body_snippet or "").lower()
    if body and any(re.search(pat, body, flags=re.I) for pat in _S838_BODY_PATTERNS):
        if re.search(r"\bparent company\b", body, flags=re.I) or re.search(
            r"\bindividual company\b", body, flags=re.I
        ):
            return "s838_holding"

    if source == "companies_house":
        if re.search(r"accounts-type-interim", blob):
            return "s838_holding" if body and "s838" in body else "consolidated"
        if re.search(r"accounts-type-(?:group|full)\b", blob):
            return "consolidated"
        # Parent-only / SME CH forms are not group accounts — keep them out of the
        # consolidated bucket so refetch ranking can spend budget on group filings.
        if re.search(
            r"accounts-type-(?:small|micro(?:-entity)?|medium|total-exemption(?:-full)?)\b",
            blob,
        ):
            return "other"

    form = str(row.get("form") or category or "").upper()
    if form in SEC_ANNUAL_FORMS | SEC_INTERIM_FORMS:
        return "consolidated"

    if classify_filing_period(headline, category=category or None, form=row.get("form")) in {
        "annual",
        "interim",
    }:
        return "consolidated"

    # Period was set from the ESEF period-end month; the headline does not
    # contain "annual" / "interim", so the check above stays other.
    if str(row.get("source") or "") == "esef_direct" and str(row.get("period") or "") in {
        "annual",
        "interim",
    }:
        return "consolidated"

    return "other"


def _body_snippet_for_row(row: dict[str, Any], filings_dir: Path) -> str | None:
    """Read a short body excerpt for entity-type classification."""
    filings_dir = Path(filings_dir)
    body_path = row.get("body_path")
    candidates: list[Path] = []
    if body_path:
        path = Path(str(body_path))
        candidates.append(path if path.is_absolute() else filings_dir.parent / path)
        candidates.append(filings_dir / "bodies" / path.name)
    row_id = str(row.get("id") or "")
    if row_id:
        candidates.append(filings_dir / "bodies" / f"{row_id}.txt")
    from value_investor.library_remote import (
        LibraryDataMissError,
        filing_body_path_exists,
        note_library_data_miss,
        read_filing_body_text,
    )

    for path in candidates:
        if not filing_body_path_exists(path):
            continue
        try:
            return read_filing_body_text(path)[:4000]
        except (OSError, LibraryDataMissError) as exc:
            if isinstance(exc, LibraryDataMissError):
                note_library_data_miss(exc)
            continue
    return None


def _filing_id(*parts: str) -> str:
    raw = "|".join(parts)
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


def _parse_rss_date(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return parsedate_to_datetime(value).astimezone(UTC).isoformat()
    except (TypeError, ValueError):
        return value


_INVESTEGATE_URL_HTML_JUNK_RE = re.compile(r"(?i)(?:%3[cC]br%3[eE]|<br\s*/?>)+$")


def _sanitize_investegate_announcement_url(url: str) -> str:
    """Strip HTML tag debris accidentally captured in Investegate announcement hrefs."""
    text = str(url or "").strip()
    if not text or "investegate.co.uk/announcement/" not in text.lower():
        return text
    cleaned = _INVESTEGATE_URL_HTML_JUNK_RE.sub("", text)
    unquoted = urllib.parse.unquote(cleaned)
    cleaned = _INVESTEGATE_URL_HTML_JUNK_RE.sub("", unquoted)
    return cleaned


def _sanitize_http_url(url: str) -> str:
    """Quote unsafe path/query bytes (e.g. spaces in ESEF package paths)."""
    text = str(url or "").strip()
    if not text.startswith("http"):
        return text
    parsed = urllib.parse.urlsplit(text)
    path = urllib.parse.quote(parsed.path, safe="/%")
    # Preserve ``+`` in query strings: urlencode uses ``+`` for spaces and must not
    # be re-encoded to ``%2B`` or filings.xbrl.org entity name search returns empty.
    query = urllib.parse.quote(parsed.query, safe="=&%/+")
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, path, query, parsed.fragment))


# Issuer PDFs that 403 a bare GET unless the IR page is sent as Referer (Cloudflare).
_IR_ALLOWLIST_FETCH_REFERER: dict[str, str] = {
    # eng-20261104-01: PAF.L FY2026 integrated annual report.
    "https://www.panafricanresources.com/wp-content/uploads/2026/09/Pan-African-Resources-integrated-annual-report-2026.pdf": (
        "https://www.panafricanresources.com/investors/financial-reports/"
    ),
}


def _ir_allowlist_fetch_headers(url: str) -> dict[str, str]:
    """Extra headers a specific allowlist URL needs before the body will download."""
    text = str(url or "").strip()
    headers: dict[str, str] = {}
    referer = _IR_ALLOWLIST_FETCH_REFERER.get(text)
    if referer:
        headers["Referer"] = referer
    # eng-20261204-01: unilever.com /files/*.pdf is Akamai 403 unless Accept
    # names application/pdf. The ingest UA alone is not enough (igc-20261129-01, 0/3).
    parsed = urllib.parse.urlparse(text)
    if parsed.netloc.lower().endswith("unilever.com") and parsed.path.lower().endswith(".pdf"):
        headers["Accept"] = "application/pdf,*/*"
    return headers


def _http_get(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: int | float | tuple[float, float] = 30,
) -> bytes:
    url = _sanitize_http_url(url)
    request_headers = {
        "User-Agent": user_agent_for_url(url),
        "Accept-Encoding": "gzip, deflate",
        **_ir_allowlist_fetch_headers(url),
        **(headers or {}),
    }
    request = urllib.request.Request(url, headers=request_headers)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        data = response.read()
        encoding = (response.headers.get("Content-Encoding") or "").lower()
        if encoding == "gzip" or data[:2] == b"\x1f\x8b":
            try:
                data = gzip.decompress(data)
            except OSError:
                pass
        return data


def _http_post(
    url: str,
    *,
    data: bytes,
    headers: dict[str, str] | None = None,
    timeout: int = 30,
) -> bytes:
    request_headers = {
        "User-Agent": USER_AGENT,
        "Accept-Encoding": "gzip, deflate",
        **(headers or {}),
    }
    request = urllib.request.Request(url, data=data, headers=request_headers, method="POST")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = response.read()
        encoding = (response.headers.get("Content-Encoding") or "").lower()
        if encoding == "gzip" or payload[:2] == b"\x1f\x8b":
            try:
                payload = gzip.decompress(payload)
            except OSError:
                pass
        return payload


def _load_sec_ticker_cik_map() -> dict[str, int]:
    global _sec_ticker_cik_cache
    if _sec_ticker_cik_cache is not None:
        return _sec_ticker_cik_cache
    try:
        payload = _http_get(
            SEC_COMPANY_TICKERS_URL,
            headers={"User-Agent": _sec_user_agent()},
            timeout=40,
        )
        data = json.loads(payload.decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        logger.warning("SEC company_tickers fetch failed: %s", exc)
        _sec_ticker_cik_cache = dict(_SEC_TICKER_CIK_FALLBACK)
        return _sec_ticker_cik_cache
    mapping: dict[str, int] = {}
    if isinstance(data, dict):
        rows = data.values()
    elif isinstance(data, list):
        rows = data
    else:
        rows = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        ticker = str(row.get("ticker") or "").strip().upper()
        cik = row.get("cik_str")
        if ticker and cik is not None:
            try:
                mapping[ticker] = int(cik)
            except (TypeError, ValueError):
                continue
    for ticker, cik in _SEC_TICKER_CIK_FALLBACK.items():
        mapping.setdefault(ticker, cik)
    _sec_ticker_cik_cache = mapping
    return mapping


def resolve_sec_cik(ticker: str) -> int | None:
    """Map a US ticker to SEC CIK, or None if unknown."""
    epic = _epic(ticker)
    mapping = _load_sec_ticker_cik_map()
    cik = mapping.get(epic)
    if cik is not None:
        return cik
    alias = _SEC_TICKER_ALIASES.get(epic)
    if alias:
        return mapping.get(alias)
    return None


def _sec_submissions_entity_name(cik: int) -> str | None:
    """Return the registrant name from SEC submissions metadata."""
    cik10 = f"{cik:010d}"
    url = SEC_SUBMISSIONS_URL.format(cik10=cik10)
    try:
        payload = _http_get(url, headers={"User-Agent": _sec_user_agent()}, timeout=40)
        data = json.loads(payload.decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        logger.debug("SEC submissions name lookup failed for CIK %s: %s", cik, exc)
        return _SEC_ENTITY_NAME_FALLBACK.get(cik)
    name = str(data.get("name") or "").strip()
    return name or _SEC_ENTITY_NAME_FALLBACK.get(cik)


def _issuer_matches_sec_name(company_name: str, sec_name: str, ticker: str) -> bool:
    """True when a non-US issuer name plausibly matches an SEC registrant."""
    norm_company = " ".join(
        tok for tok in re.split(r"[^a-z0-9]+", (company_name or "").lower()) if tok
    ).strip()
    norm_sec = " ".join(
        tok for tok in re.split(r"[^a-z0-9]+", (sec_name or "").lower()) if tok
    ).strip()
    if norm_company and norm_company == norm_sec:
        return True
    tokens = [
        tok
        for tok in re.split(r"[^a-z0-9]+", (company_name or "").lower())
        if len(tok) >= 4 and tok not in _ISSUER_STOPWORDS
    ]
    sec_l = (sec_name or "").lower()
    hits = sum(1 for tok in tokens[:6] if tok in sec_l)
    if hits >= 2:
        return True
    if hits == 1 and any(len(tok) >= 5 and tok in sec_l for tok in tokens):
        return True
    if norm_company and sec_l:
        short_token = norm_company.split()[0]
        if len(short_token) >= 3 and sec_l.startswith(short_token):
            return True
    epic = _base_symbol(ticker).lower()
    if len(epic) >= 4 and re.search(rf"\b{re.escape(epic)}\b", sec_l, flags=re.I):
        return any(len(tok) >= 5 and tok in sec_l for tok in tokens)
    return False


def _uk_ticker_sec_dual_listed(ticker: str, company_name: str) -> bool:
    """True when a `.L` ticker maps to an SEC CIK for the same issuer (not a US homonym)."""
    if not (ticker or "").upper().endswith(".L"):
        return False
    return _sec_edgar_supplement_allowed(ticker, company_name)


def _sec_edgar_supplement_allowed(ticker: str, company_name: str) -> bool:
    """
    True when SEC EDGAR is a same-issuer supplement for a non-US listing.

    Prevents homonym collisions (e.g. Vinci ``DG.PA`` vs Dollar General ``DG``).
    """
    base = _base_symbol(ticker)
    if not base or base == (ticker or "").strip().upper():
        return False
    cik = resolve_sec_cik(base)
    if cik is None:
        return False
    sec_name = _sec_submissions_entity_name(cik)
    if not sec_name:
        return False
    return _issuer_matches_sec_name(company_name, sec_name, ticker)


def _is_investegate_aggregator_row(row: dict[str, Any]) -> bool:
    """Investegate hub pages that are not issuer primary RNS (Short Positions, market digests)."""
    url = str(row.get("url") or "").lower()
    headline = str(row.get("headline") or "").lower()
    if "/short-positions" in url or re.search(r"\bshort positions\b", headline):
        return True
    if "/across-the-markets/" in url or headline.startswith("across the markets:"):
        return True
    return False


def filter_misattributed_filings(
    rows: list[dict[str, Any]],
    *,
    company_name: str,
    ticker: str,
    regime: str,
) -> list[dict[str, Any]]:
    """Drop SEC (and noisy headline) rows that clearly belong to a different issuer."""
    if regime == "sec_edgar":
        return rows
    sec_supplement_ok = _sec_edgar_supplement_allowed(ticker, company_name)
    kept: list[dict[str, Any]] = []
    for row in rows:
        headline = str(row.get("headline") or "")
        source = str(row.get("source") or "")
        if regime == "uk_rns" and _is_investegate_aggregator_row(row):
            continue
        if regime == "uk_rns" and _is_third_party_collateral_rns_headline(headline):
            continue
        if regime == "uk_rns" and source in {"investegate_direct", "investegate_resolved"}:
            if not _investegate_row_matches_issuer(row, ticker=ticker, company_name=company_name):
                continue
        if regime == "uk_rns" and (
            source == "ticker_rns_api"
            or source == "investegate_resolved"
            or source.startswith("google_news")
        ):
            if not headline_relevant_to_issuer(headline, company_name, ticker):
                continue
        # Euro (and peer) Google News discovery can latch onto acronym collisions
        # (HM-B.ST → HM Prison annual report). Require issuer relevance.
        if regime in {
            "euro_filings",
            "asx_announcements",
            "tsx_announcements",
            "asia_filings",
        } and source.startswith("google_news"):
            if not headline_relevant_to_issuer(headline, company_name, ticker):
                continue
        if source == "sec_edgar":
            if sec_supplement_ok:
                kept.append(row)
                continue
            form = str(row.get("form") or row.get("category") or "").upper()
            # Foreign listings should not pull domestic 10-K/10-Q from a homonym US ticker.
            if form in {"10-K", "10-Q"} and not headline_relevant_to_issuer(
                headline, company_name, ticker
            ):
                continue
            if not headline_relevant_to_issuer(headline, company_name, ticker):
                continue
        kept.append(row)
    return kept


def enrich_global_filing_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Resolve Google News wrapper URLs to publisher links before body fetch."""
    enriched: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        url = str(item.get("url") or "")
        if "news.google.com" in url:
            resolved = resolve_google_news_publisher_url(url)
            if resolved and "news.google.com" not in resolved:
                item["url"] = resolved
                src = str(item.get("source") or "google_news")
                if not src.endswith("_resolved"):
                    item["source"] = f"{src}_resolved"
        url = str(item.get("url") or "")
        doc_url = resolve_asx_publisher_document_url(url)
        if doc_url and doc_url != url:
            item["url"] = doc_url
            src = str(item.get("source") or "google_news")
            if not src.endswith("_resolved"):
                item["source"] = f"{src}_resolved"
        enriched.append(item)
    return enriched


def fetch_filings_sec_edgar(
    *,
    ticker: str,
    max_items: int = FILINGS_MAX_ITEMS,
    lookback_days: int = FILINGS_LOOKBACK_DAYS,
    include_current_reports: bool = True,
) -> list[dict[str, Any]]:
    """
    Fetch recent SEC EDGAR filings (10-K / 10-Q / optional 8-K) for a US ticker.

    Returns metadata rows with direct archive HTML URLs suitable for body extract.
    """
    cik = resolve_sec_cik(ticker)
    if cik is None:
        logger.warning("SEC CIK not found for ticker %s", ticker)
        return []

    cik10 = f"{cik:010d}"
    url = SEC_SUBMISSIONS_URL.format(cik10=cik10)
    try:
        payload = _http_get(url, headers={"User-Agent": _sec_user_agent()}, timeout=40)
        data = json.loads(payload.decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        logger.warning("SEC submissions fetch failed for %s: %s", ticker, exc)
        return []

    recent = (data.get("filings") or {}).get("recent") or {}
    forms = recent.get("form") or []
    dates = recent.get("filingDate") or []
    accessions = recent.get("accessionNumber") or []
    documents = recent.get("primaryDocument") or []
    descriptions = recent.get("primaryDocDescription") or []

    cutoff = datetime.now(UTC) - timedelta(days=lookback_days)
    annual_rows: list[dict[str, Any]] = []
    fill_rows: list[dict[str, Any]] = []
    other_count = 0
    # Prefer keeping room for 10-K/10-Q; cap noisy 8-Ks.
    max_other = max(4, max_items // 4) if include_current_reports else 0
    max_annual = max(3, max_items // 6)

    for idx, form in enumerate(forms):
        form_s = str(form or "").strip()
        if form_s not in SEC_FORM_ALLOWLIST:
            continue
        if form_s in SEC_OTHER_FORMS and not include_current_reports:
            continue

        filing_date = dates[idx] if idx < len(dates) else None
        published = None
        if filing_date:
            try:
                published_dt = datetime.strptime(str(filing_date), "%Y-%m-%d").replace(tzinfo=UTC)
                if published_dt < cutoff:
                    break
                published = published_dt.isoformat()
            except ValueError:
                published = str(filing_date)

        accession = accessions[idx] if idx < len(accessions) else None
        document = documents[idx] if idx < len(documents) else None
        if not accession or not document:
            continue
        # Skip binary primary docs; we only extract HTML/text bodies.
        doc_l = str(document).lower()
        if doc_l.endswith(".pdf") or doc_l.endswith(".zip"):
            continue

        period = classify_filing_period(form_s, form=form_s)
        desc = descriptions[idx] if idx < len(descriptions) else ""
        headline = f"{form_s}: {desc}".strip(": ").strip() if desc else form_s
        archive_url = SEC_ARCHIVE_URL.format(
            cik=cik,
            accession_nodash=str(accession).replace("-", ""),
            document=document,
        )
        row = {
            "id": _filing_id("sec", str(accession), form_s),
            "source": "sec_edgar",
            "headline": headline,
            "published_at": published,
            "url": archive_url,
            "period": period,
            "category": form_s,
            "form": form_s,
            "summary": "",
            "has_body": False,
            "body_path": None,
            "priority": _priority_score(headline, period)
            + (10 if form_s in SEC_ANNUAL_FORMS else 0),
            "provider_id": str(accession),
            "cik": cik,
        }
        if period == "annual":
            if len(annual_rows) < max_annual:
                annual_rows.append(row)
            continue
        fill_budget_full = len(fill_rows) >= max_items
        if fill_budget_full:
            continue
        if period == "other":
            if other_count >= max_other:
                continue
            other_count += 1
        fill_rows.append(row)

    rows = annual_rows + fill_rows
    annual_interim = sum(1 for row in rows if row.get("period") in {"annual", "interim"})

    if not rows:
        logger.info("No SEC filings in lookback for %s (CIK %s)", ticker, cik)
    else:
        logger.info(
            "SEC EDGAR: %s → %d filings (%d annual/interim)",
            ticker,
            len(rows),
            annual_interim,
        )
    return rows


def _priority_score(
    headline: str,
    period: str,
    *,
    entity_type: str = "other",
) -> int:
    score = 0
    if period == "annual":
        score += 100
    elif period == "interim":
        score += 80
    elif period == "trading_update":
        score += 60
    lower = (headline or "").lower()
    if period == "other" and any(re.search(pat, lower) for pat in _CORPORATE_ACTION_PATTERNS):
        score += 70
    if period == "other" and any(re.search(pat, lower) for pat in _MATERIAL_FINANCING_PATTERNS):
        score += 68
    if period == "other" and any(re.search(pat, lower) for pat in _BUYBACK_PROGRAMME_PATTERNS):
        score += 65
    if any(re.search(pat, lower) for pat in _PRIORITY_PATTERNS):
        score += 20
    if _ROUTINE_OWN_SHARE_HEADLINE_RE.search(lower) or "director/pdmr" in lower:
        score -= 50
    if entity_type == "s838_holding":
        score -= 40
    elif entity_type == "holding_disclosure":
        score -= 60
    return score


# Recirculated exchange adhocs stay inside the publication lookback. A headline
# whose newest results year is this many years behind the publication year is not
# a current filing (Wiener Börse “AUSTRIAN POST Q1 2012”, published 2026).
_GOOGLE_NEWS_STALE_RESULTS_YEARS = 5
_HEADLINE_YEAR_RE = re.compile(r"\b(?:19|20)\d{2}\b")


def _google_news_results_year_is_stale(headline: str, published: str | None) -> bool:
    """True when a Google News headline only names a long-past results year."""
    years = [int(year) for year in _HEADLINE_YEAR_RE.findall(headline or "")]
    if not years or not published:
        return False
    try:
        anchor = datetime.fromisoformat(str(published).replace("Z", "+00:00")).year
    except ValueError:
        return False
    return max(years) <= anchor - _GOOGLE_NEWS_STALE_RESULTS_YEARS


def _drop_stale_google_news_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop bodiless Google News rows that only cite a long-past results year."""
    kept: list[dict[str, Any]] = []
    for row in rows:
        source = str(row.get("source") or "")
        if (
            not row.get("has_body")
            and source.startswith("google_news")
            and _google_news_results_year_is_stale(
                str(row.get("headline") or ""),
                str(row.get("published_at") or "") or None,
            )
        ):
            continue
        kept.append(row)
    return kept


def fetch_filings_google_news(
    *,
    company_name: str,
    ticker: str,
    max_items: int = FILINGS_MAX_ITEMS,
    lookback_days: int = FILINGS_LOOKBACK_DAYS,
    query: str | None = None,
    source_label: str = "google_news_investegate",
    hl: str = "en-GB",
    gl: str = "GB",
    ceid: str = "GB:en",
) -> list[dict[str, Any]]:
    """
    Discover results / announcement headlines via Google News RSS.

    Returns metadata rows (title, date, url, period). Full text is usually not
    available from the Google wrapper URL; bodies are filled later when a direct
    publisher URL is known.
    """
    if query is None:
        symbol_terms = " OR ".join(_uk_rns_epics(ticker))
        query = (
            f'site:investegate.co.uk "{company_name}" OR {symbol_terms} '
            f'(Results OR "Annual Report" OR Interim OR "Half-year" OR "Trading Update" OR RNS)'
        )
    url = (
        "https://news.google.com/rss/search?q="
        + urllib.parse.quote(query)
        + f"&hl={hl}&gl={gl}&ceid={ceid}"
    )
    try:
        payload = _http_get(url)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        logger.warning("Google News filings fetch failed for %s: %s", ticker, exc)
        return []

    root = ET.fromstring(payload)
    cutoff = datetime.now(UTC) - timedelta(days=lookback_days)
    rows: list[dict[str, Any]] = []
    for item in root.findall(".//item"):
        title = _strip_html(item.findtext("title") or "")
        if not title:
            continue
        # Drop index/landing pages
        if re.search(r"\bRNS Announcements\b", title) and "results" not in title.lower():
            continue
        # Drop mis-attributed headlines that never mention the issuer.
        if not headline_relevant_to_issuer(title, company_name, ticker):
            continue
        link = item.findtext("link")
        published = _parse_rss_date(item.findtext("pubDate"))
        if published:
            try:
                published_dt = datetime.fromisoformat(published.replace("Z", "+00:00"))
                if published_dt < cutoff:
                    continue
            except ValueError:
                pass
        if _google_news_results_year_is_stale(title, published):
            continue
        period = classify_filing_period(title)
        summary = _strip_html(item.findtext("description") or "")
        rows.append(
            {
                "id": _filing_id("gnews", source_label, title, published or "", link or ""),
                "source": source_label,
                "headline": title,
                "published_at": published,
                "url": link,
                "period": period,
                "category": None,
                "summary": summary[:1000] if summary else "",
                "has_body": False,
                "body_path": None,
                "priority": _priority_score(title, period),
            }
        )
        if len(rows) >= max_items:
            break
    return rows


def asx_markit_file_url(document_key: str) -> str:
    """Direct PDF URL for an ASX announcement document key from the Markit feed."""
    return ASX_MARKIT_FILE_URL.format(document_key=document_key)


def fetch_filings_asx_direct(
    *,
    company_name: str,
    ticker: str,
    max_items: int = ASX_MARKIT_MAX_ITEMS,
    lookback_days: int = FILINGS_LOOKBACK_DAYS,
) -> list[dict[str, Any]]:
    """
    Fetch recent ASX announcements via the public Markit Digital JSON feed.

    Returns metadata rows with direct PDF URLs (``asx.api.markitdigital.com``).
    The feed exposes only the latest handful of announcements per symbol.
    """
    epic = _base_symbol(ticker)
    if not epic:
        return []
    url = (
        ASX_MARKIT_ANNOUNCEMENTS_URL.format(symbol=urllib.parse.quote(epic))
        + "?market=asx"
        + f"&count={max(ASX_MARKIT_MAX_ITEMS, min(max_items, ASX_MARKIT_MAX_ITEMS))}"
    )
    try:
        payload = _http_get(url, timeout=40)
        data = json.loads(payload.decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        logger.warning("ASX Markit announcements fetch failed for %s: %s", ticker, exc)
        return []

    items = (data.get("data") or {}).get("items") or []
    cutoff = datetime.now(UTC) - timedelta(days=lookback_days)
    rows: list[dict[str, Any]] = []
    for item in items:
        headline = _strip_html(str(item.get("headline") or ""))
        if not headline:
            continue
        ann_type = str(item.get("announcementType") or "").strip().upper()
        if ann_type in _ASX_SKIP_ANNOUNCEMENT_TYPES and not any(
            token in headline.lower()
            for token in ("result", "annual", "interim", "half year", "full year", "report")
        ):
            continue
        period = classify_filing_period(headline, form=ann_type)
        # Symbol-scoped Markit feed; accept results packs and periodic reports even when
        # headlines omit issuer tokens (e.g. BlueScope "FY2026 Results Presentation").
        if (
            not headline_relevant_to_issuer(headline, company_name, ticker)
            and period == "other"
            and ann_type != "PERIODIC REPORTS"
        ):
            continue
        published_raw = str(item.get("date") or "")
        published: str | None = None
        if published_raw:
            try:
                published_dt = datetime.fromisoformat(published_raw.replace("Z", "+00:00"))
                if published_dt < cutoff:
                    continue
                published = published_dt.isoformat()
            except ValueError:
                published = published_raw
        document_key = str(item.get("documentKey") or "").strip()
        if not document_key:
            continue
        file_url = asx_markit_file_url(document_key)
        rows.append(
            {
                "id": _filing_id("asx_direct", document_key),
                "source": "asx_direct",
                "headline": headline,
                "published_at": published,
                "url": file_url,
                "period": period,
                "category": ann_type or None,
                "summary": headline,
                "has_body": False,
                "body_path": None,
                "priority": _priority_score(headline, period) + 15,
                "document_key": document_key,
            }
        )
        if len(rows) >= max_items:
            break
    if rows:
        logger.info("ASX Markit direct: %s → %d announcements", ticker, len(rows))
    return rows


def fetch_filings_asx_news(
    *,
    company_name: str,
    ticker: str,
    max_items: int = FILINGS_MAX_ITEMS,
    lookback_days: int = FILINGS_LOOKBACK_DAYS,
) -> list[dict[str, Any]]:
    """Discover ASX results / announcements via Google News (ASX + Market Index)."""
    query = (
        f"(site:asx.com.au OR site:marketindex.com.au) "
        f'("{company_name}" OR {_google_news_symbol_clause(ticker)}) '
        f'(Results OR "Annual Report" OR "Half Year" OR "Half-year" OR Interim OR '
        f'"Full Year" OR "Preliminary Final" OR "Quarterly Activities")'
    )
    return fetch_filings_google_news(
        company_name=company_name,
        ticker=ticker,
        max_items=max_items,
        lookback_days=lookback_days,
        query=query,
        source_label="google_news_asx",
        hl="en-AU",
        gl="AU",
        ceid="AU:en",
    )


ESEF_API_BASE = "https://filings.xbrl.org/api"
ESEF_FILINGS_BASE = "https://filings.xbrl.org"


def _esef_entity_name_variants(company_name: str, *, ticker: str = "") -> list[str]:
    """Candidate legal names for filings.xbrl.org entity search."""
    raw = (company_name or "").strip()
    if not raw:
        return []
    variants: list[str] = []
    seen: set[str] = set()

    def _add(name: str) -> None:
        cleaned = " ".join(name.split()).strip()
        if cleaned and cleaned.lower() not in seen:
            seen.add(cleaned.lower())
            variants.append(cleaned)

    _add(raw)
    simplified = re.sub(
        r"\b("
        r"AG|SE|SA|S\.A\.|S\.A/NV|SA/NV|NV|N\.V\.|B\.V\.|BV|"
        r"plc|PLC|Ltd|Limited|GmbH|SpA|S\.p\.A\.|"
        r"AB|A/S|ASA|Oyj|Oy|SAS|SCA|S\.p\.A|"
        r"SE & Co\. KGaA|KGaA|S\.A\.S\."
        r")\b",
        "",
        raw,
        flags=re.I,
    )
    simplified = re.sub(r"\s+", " ", simplified).strip(" ,.-/")
    if simplified:
        _add(simplified)
    parts = raw.replace(",", " ").split()
    if len(parts) >= 2:
        _add(" ".join(parts[:2]))
    if len(parts) >= 3:
        _add(" ".join(parts[:3]))
    upper = (ticker or "").strip().upper()
    base = _base_symbol(ticker)
    for key in (upper, base):
        for alias in _ESEF_ENTITY_SEARCH_ALIASES.get(key, ()):
            _add(str(alias))
    return variants


_ESEF_TICKER_COUNTRY: dict[str, str] = {
    "DE": "DE",
    "PA": "FR",
    "AS": "NL",
    "BR": "BE",
    "MI": "IT",
    "MC": "ES",
    "SW": "CH",
    "ST": "SE",
    "HE": "FI",
    "VI": "AT",
    "LS": "PT",
    "IR": "IE",
    "CO": "DK",
}


def _esef_country_hint(ticker: str) -> str | None:
    upper = (ticker or "").strip().upper()
    if "." not in upper:
        return None
    suffix = upper.rsplit(".", 1)[-1]
    return _ESEF_TICKER_COUNTRY.get(suffix)


def _esef_entity_search_rows(
    name: str,
    *,
    country: str | None,
    http_timeout: int | float | tuple[float, float] = 30,
) -> list[dict[str, Any]]:
    """Fetch ESEF entity search rows for a legal-name variant."""
    params: dict[str, str] = {
        "filter[name]": name,
        "page[size]": "8",
    }
    if country:
        params["filter[country]"] = country
    query = urllib.parse.urlencode(params)
    url = f"{ESEF_API_BASE}/entities?{query}"
    try:
        payload = json.loads(_http_get(url, timeout=http_timeout).decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        logger.debug("ESEF entity search failed for %r (country=%s): %s", name, country, exc)
        return []
    return list(payload.get("data") or [])


def _esef_search_entity_identifier(
    company_name: str,
    *,
    ticker: str = "",
    http_timeout: int | float | tuple[float, float] = 30,
) -> str | None:
    """Resolve an ESEF entity LEI/identifier via name search."""
    country = _esef_country_hint(ticker)
    for name in _esef_entity_name_variants(company_name, ticker=ticker):
        rows = _esef_entity_search_rows(name, country=country, http_timeout=http_timeout)
        # filings.xbrl.org dropped filter[country]; retry without it on empty/error.
        if not rows and country:
            rows = _esef_entity_search_rows(name, country=None, http_timeout=http_timeout)
        for row in rows:
            attrs = row.get("attributes") or {}
            identifier = str(attrs.get("identifier") or "").strip()
            if identifier:
                return identifier
    return None


def _esef_report_language_score(url: str) -> int:
    """Prefer English ESEF packages when the same period is filed in several languages."""
    lower = (url or "").lower()
    if re.search(r"[-_/]en(?:[./_-]|$)", lower):
        return 30
    if re.search(r"[-_/](nl|fr|de|sv|it|es|fi|da|pt)(?:[./_-]|$)", lower):
        return 10
    return 20


def _esef_one_report_per_period(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep the best language variant per ``period_end`` (English first)."""
    best: dict[str, dict[str, Any]] = {}
    passthrough: list[dict[str, Any]] = []
    for row in rows:
        period_end = str(row.get("period_end") or "").strip()
        if not period_end:
            passthrough.append(row)
            continue
        score = _esef_report_language_score(str(row.get("url") or ""))
        current = best.get(period_end)
        current_score = (
            _esef_report_language_score(str(current.get("url") or "")) if current else -1
        )
        if current is None or score > current_score:
            best[period_end] = row
    ordered = sorted(best.items(), key=lambda item: item[0], reverse=True)
    return [row for _period, row in ordered] + passthrough


_ESEF_INTERIM_MARKER = re.compile(
    r"\b(?:interim|half[- ]year|halfyear|semi[- ]annual|semestre|halbjahr)\b",
    re.I,
)
_ESEF_PACKAGE_DATE = re.compile(r"(\d{4}-\d{2}-\d{2})")


def _esef_row_has_interim_marker(row: dict[str, Any] | None) -> bool:
    """True when the row itself says interim or half-year, not merely a month."""
    if not row:
        return False
    blob = " ".join(str(row.get(key) or "") for key in ("headline", "summary", "url", "category"))
    return bool(_ESEF_INTERIM_MARKER.search(blob))


def _esef_period_from_period_end(
    period_end: str | None,
    *,
    row: dict[str, Any] | None = None,
) -> str | None:
    """Classify an ESEF package as annual unless it is explicitly an interim.

    ESEF covers the annual financial report, so the period-end month is not a
    half-year signal. Pernod Ricard's 30 June year-end is an annual. June and
    September become interim only when the row also carries an interim or
    half-year marker. Returns None when ``period_end`` is missing or not a date.
    """
    text = str(period_end or "").strip()
    if len(text) < 7 or not text[5:7].isdigit():
        return None
    month = int(text[5:7])
    if month < 1 or month > 12:
        return None
    if _esef_row_has_interim_marker(row) and month in {6, 9}:
        return "interim"
    return "annual"


def _esef_package_period_end(url: str) -> str | None:
    """Period date embedded in the package filename, not the API directory.

    filings.xbrl.org sometimes files a package under the wrong ``period_end``
    directory. ``mele-2024-12-31-nl.xhtml`` stored under ``2025-12-31`` is the
    FY2024 Dutch annual, the same report as the English ``mele-2024-12-31-en``
    package.
    """
    name = str(url or "").rsplit("/", 1)[-1]
    match = _ESEF_PACKAGE_DATE.search(name)
    if match is None or _esef_period_end_dt(match.group(1)) is None:
        return None
    return match.group(1)


def _esef_align_row_period_end(row: dict[str, Any]) -> dict[str, Any]:
    """Trust the package filename when it disagrees with the indexed period end."""
    if str(row.get("source") or "") != "esef_direct":
        return row
    package_end = _esef_package_period_end(str(row.get("url") or ""))
    if not package_end:
        return row
    current = str(row.get("period_end") or "")[:10]
    if current == package_end:
        return row
    item = dict(row)
    item["period_end"] = package_end
    period_dt = _esef_period_end_dt(package_end)
    item["published_at"] = period_dt.isoformat() if period_dt else package_end
    headline = f"ESEF report period end {package_end}"
    item["headline"] = headline
    item["summary"] = headline
    return item


def _esef_prefer_language_row(
    current: dict[str, Any],
    candidate: dict[str, Any],
) -> dict[str, Any]:
    """Keep the better language variant; English wins, then a row that has a body."""
    current_score = _esef_report_language_score(str(current.get("url") or ""))
    candidate_score = _esef_report_language_score(str(candidate.get("url") or ""))
    if candidate_score != current_score:
        return candidate if candidate_score > current_score else current
    if candidate.get("has_body") and not current.get("has_body"):
        return candidate
    return current


def _reconcile_esef_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Align package dates, then keep one ESEF row per period (English first)."""
    aligned = [_esef_align_row_period_end(row) for row in rows]
    best: dict[str, dict[str, Any]] = {}
    for row in aligned:
        if str(row.get("source") or "") != "esef_direct":
            continue
        period_end = str(row.get("period_end") or "").strip()
        if not period_end:
            continue
        current = best.get(period_end)
        best[period_end] = row if current is None else _esef_prefer_language_row(current, row)
    kept = {id(row) for row in best.values()}
    reconciled: list[dict[str, Any]] = []
    for row in aligned:
        if str(row.get("source") or "") != "esef_direct":
            reconciled.append(row)
            continue
        period_end = str(row.get("period_end") or "").strip()
        if not period_end or id(row) in kept:
            reconciled.append(row)
    return reconciled


def _esef_period_end_dt(period_end: str) -> datetime | None:
    text = (period_end or "").strip()
    if not text:
        return None
    try:
        return datetime.strptime(text[:10], "%Y-%m-%d").replace(tzinfo=UTC)
    except ValueError:
        return None


def _esef_apply_recency_bound(
    rows: list[dict[str, Any]],
    *,
    lookback_days: int,
    official_annual_floor: int,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Drop stale rows, but keep the latest official annuals if lookback empties the set.

    Identity (LEI) is durable. This bound is the time-limited influence: we do not
    ingest unbounded history, and we do not treat a single old annual as coverage
    forever when a newer package exists.
    """
    now_dt = now or datetime.now(UTC)
    cutoff = now_dt - timedelta(days=max(0, int(lookback_days)))
    recent: list[dict[str, Any]] = []
    older: list[dict[str, Any]] = []
    for row in rows:
        period_dt = _esef_period_end_dt(str(row.get("period_end") or ""))
        if period_dt is None or period_dt >= cutoff:
            recent.append(row)
        else:
            older.append(row)
    if recent:
        return recent
    floor = max(0, int(official_annual_floor))
    if floor <= 0 or not older:
        return []
    older_sorted = sorted(
        older,
        key=lambda row: str(row.get("period_end") or ""),
        reverse=True,
    )
    kept: list[dict[str, Any]] = []
    seen_periods: set[str] = set()
    for row in older_sorted:
        period_end = str(row.get("period_end") or "")
        if period_end in seen_periods:
            continue
        seen_periods.add(period_end)
        kept.append(row)
        if len(kept) >= floor:
            break
    return kept


def _esef_identifier_has_filings(
    identifier: str,
    *,
    http_timeout: int | float | tuple[float, float] = 20,
) -> bool:
    """True when filings.xbrl.org lists at least one package for this LEI."""
    lei = str(identifier or "").strip()
    if not lei:
        return False
    query = urllib.parse.urlencode(
        {
            "filter[entity.identifier]": lei,
            "page[size]": "1",
        }
    )
    url = f"{ESEF_API_BASE}/filings?{query}"
    try:
        payload = json.loads(_http_get(url, timeout=http_timeout).decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
        return False
    return bool(payload.get("data"))


def _esef_resolve_identifier(
    company_name: str,
    *,
    ticker: str,
    identifier_map_path: Path | None = None,
    http_timeout: int | float | tuple[float, float] | None = None,
    http_get: Any | None = None,
) -> str | None:
    """LEI cache first, then filings.xbrl.org name search, then one GLEIF lookup."""
    esef_timeout = http_timeout if http_timeout is not None else 30
    variants = _esef_entity_name_variants(company_name, ticker=ticker)
    country = _esef_country_hint(ticker)
    gleif_getter = http_get
    cached = resolve_lei(
        ticker,
        company_name=company_name,
        country_hint=country,
        path=identifier_map_path,
        search=False,
        persist=False,
        name_variants=variants,
        http_get=gleif_getter,
    )
    if cached and _esef_identifier_has_filings(cached, http_timeout=esef_timeout):
        return cached
    identifier = _esef_search_entity_identifier(
        company_name,
        ticker=ticker,
        http_timeout=esef_timeout,
    )
    if identifier:
        return identifier
    return resolve_lei(
        ticker,
        company_name=company_name,
        country_hint=country,
        path=identifier_map_path,
        search=True,
        persist=True,
        name_variants=variants,
        http_get=gleif_getter,
    )


def fetch_filings_esef_direct(
    *,
    company_name: str,
    ticker: str,
    max_items: int = FILINGS_MAX_ITEMS,
    lookback_days: int = FILINGS_LOOKBACK_DAYS,
    official_annual_floor: int = ESEF_OFFICIAL_ANNUAL_FLOOR,
    identifier_map_path: Path | None = None,
    now: datetime | None = None,
    http_timeout: int | float | tuple[float, float] | None = None,
    http_get: Any | None = None,
) -> list[dict[str, Any]]:
    """
    Fetch EU annual/interim ESEF/iXBRL filings via the public filings.xbrl.org API.

    Resolves the entity by cached/GLEIF LEI when name search misses, then queries
    filings by identifier. Language variants of the same period-end collapse to
    one row (English preferred). Lookback bounds recency; if that window is empty
    the latest ``official_annual_floor`` period-ends are still returned.

    Returns metadata rows with direct XHTML report URLs suitable for body extraction.
    """
    filings_timeout = http_timeout if http_timeout is not None else 40
    getter = http_get or _http_get
    identifier = _esef_resolve_identifier(
        company_name,
        ticker=ticker,
        identifier_map_path=identifier_map_path,
        http_timeout=filings_timeout,
        http_get=getter if http_get is not None else None,
    )
    if not identifier:
        return []
    query = urllib.parse.urlencode(
        {
            "filter[entity.identifier]": identifier,
            "page[size]": str(max(1, min(max_items, 20))),
            "sort": "-period_end",
        }
    )
    url = f"{ESEF_API_BASE}/filings?{query}"
    try:
        payload = json.loads(getter(url, timeout=filings_timeout).decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        logger.warning("ESEF filings fetch failed for %s (%s): %s", ticker, company_name, exc)
        return []

    raw_rows: list[dict[str, Any]] = []
    for item in payload.get("data") or []:
        attrs = item.get("attributes") or {}
        period_end = str(attrs.get("period_end") or "")
        published: str | None = period_end or None
        if period_end:
            period_dt = _esef_period_end_dt(period_end)
            published = period_dt.isoformat() if period_dt else period_end
        report_path = str(attrs.get("report_url") or "").strip()
        if not report_path:
            continue
        file_url = (
            report_path if report_path.startswith("http") else f"{ESEF_FILINGS_BASE}{report_path}"
        )
        headline = f"ESEF report period end {period_end or 'unknown'}"
        package_end = _esef_package_period_end(file_url)
        if package_end and package_end != (period_end or "")[:10]:
            period_end = package_end
            period_dt = _esef_period_end_dt(period_end)
            published = period_dt.isoformat() if period_dt else period_end
            headline = f"ESEF report period end {period_end}"
        provisional = {
            "headline": headline,
            "summary": headline,
            "url": file_url,
            "category": "ESEF",
            "period_end": period_end,
        }
        period = classify_filing_period(headline, form="ESEF")
        if period == "other":
            period = _esef_period_from_period_end(period_end, row=provisional) or period
        raw_rows.append(
            {
                "id": _filing_id("esef_direct", report_path),
                "source": "esef_direct",
                "headline": headline,
                "published_at": published,
                "url": file_url,
                "period": period,
                "period_end": period_end,
                "category": "ESEF",
                "summary": headline,
                "has_body": False,
                "body_path": None,
                "priority": _priority_score(headline, period) + 20,
                "entity_identifier": identifier,
            }
        )

    rows = _esef_apply_recency_bound(
        _esef_one_report_per_period(raw_rows),
        lookback_days=lookback_days,
        official_annual_floor=official_annual_floor,
        now=now,
    )
    if len(rows) > max_items:
        rows = rows[: max(1, int(max_items))]
    if rows:
        logger.info("ESEF direct: %s → %d filings", ticker, len(rows))
    return rows


def fetch_filings_euro_news(
    *,
    company_name: str,
    ticker: str,
    max_items: int = FILINGS_MAX_ITEMS,
    lookback_days: int = FILINGS_LOOKBACK_DAYS,
    market: str | None = None,
) -> list[dict[str, Any]]:
    """Discover Euro-listed results releases via Google News headlines."""
    from value_investor.research.news_locale import euro_filing_site_clause, resolve_news_locale

    site_clause = euro_filing_site_clause(ticker)
    locale = resolve_news_locale(market, ticker)
    query = (
        f"{site_clause}"
        f'("{company_name}" OR {_google_news_symbol_clause(ticker)}) '
        f'("Annual Report" OR "Full Year Results" OR "Half-year Results" OR '
        f'"Interim Results" OR "Quarterly Results" OR "Half Year Results" OR '
        f'"Preliminary Results" OR "Geschäftsbericht" OR "Résultats")'
    )
    return fetch_filings_google_news(
        company_name=company_name,
        ticker=ticker,
        max_items=max_items,
        lookback_days=lookback_days,
        query=query,
        source_label="google_news_euro",
        hl=locale["hl"],
        gl=locale["gl"],
        ceid=locale["ceid"],
    )


def fetch_filings_tsx_news(
    *,
    company_name: str,
    ticker: str,
    max_items: int = FILINGS_MAX_ITEMS,
    lookback_days: int = FILINGS_LOOKBACK_DAYS,
) -> list[dict[str, Any]]:
    """Discover Canadian issuer results / SEDAR+ headlines via Google News."""
    query = (
        f"(site:sedarplus.ca OR site:sedar.com OR site:newswire.ca) "
        f'("{company_name}" OR {_google_news_symbol_clause(ticker)}) '
        f'(Results OR "Annual Report" OR "Annual Financial" OR Interim OR '
        f'"Management\'s Discussion" OR "MD&A" OR "Quarterly Report")'
    )
    return fetch_filings_google_news(
        company_name=company_name,
        ticker=ticker,
        max_items=max_items,
        lookback_days=lookback_days,
        query=query,
        source_label="google_news_tsx",
        hl="en-CA",
        gl="CA",
        ceid="CA:en",
    )


def fetch_filings_asia_news(
    *,
    company_name: str,
    ticker: str,
    max_items: int = FILINGS_MAX_ITEMS,
    lookback_days: int = FILINGS_LOOKBACK_DAYS,
) -> list[dict[str, Any]]:
    """Discover HK / Singapore results headlines via Google News."""
    query = (
        f'("{company_name}" OR {_google_news_symbol_clause(ticker)}) '
        f'("Annual Report" OR "Full Year Results" OR "Interim Results" OR '
        f'"Half-year Results" OR "Quarterly Results" OR "Final Results")'
    )
    gl = "HK" if ticker.upper().endswith(".HK") else "SG"
    return fetch_filings_google_news(
        company_name=company_name,
        ticker=ticker,
        max_items=max_items,
        lookback_days=lookback_days,
        query=query,
        source_label="google_news_asia",
        hl="en",
        gl=gl,
        ceid=f"{gl}:en",
    )


def _ticker_rns_item_symbol(item: dict[str, Any]) -> str:
    """Best-effort EPIC/symbol from a Ticker.app RNS API item."""
    for key in ("symbol", "ticker", "epic"):
        val = str(item.get(key) or "").strip().upper()
        if val:
            return _base_symbol(val)
    company = item.get("company") or item.get("issuer") or {}
    if isinstance(company, dict):
        for key in ("symbol", "ticker", "epic"):
            val = str(company.get(key) or "").strip().upper()
            if val:
                return _base_symbol(val)
    symbols = item.get("symbols")
    if isinstance(symbols, list) and symbols:
        first = symbols[0]
        if isinstance(first, str):
            return _base_symbol(first)
        if isinstance(first, dict):
            val = str(first.get("symbol") or first.get("ticker") or "").strip().upper()
            if val:
                return _base_symbol(val)
    return ""


def _ticker_rns_item_matches_issuer(
    item: dict[str, Any],
    *,
    company_name: str,
    ticker: str,
) -> bool:
    """True when API metadata or headline plausibly belongs to the requested issuer."""
    allowed = {sym.upper() for sym in _uk_rns_epics(ticker)}
    item_sym = _ticker_rns_item_symbol(item)
    if item_sym and item_sym.upper() not in allowed:
        return False
    if item_sym and item_sym.upper() in allowed:
        return True
    headline = str(item.get("headline") or item.get("title") or "").strip()
    return headline_relevant_to_issuer(headline, company_name, ticker)


def _is_ticker_rns_pdf_url(url: str | None) -> bool:
    lower = (url or "").lower()
    return "newswire.tickerapp.net" in lower or (
        "tickerapp.net" in lower and lower.endswith(".pdf")
    )


def _fetch_filings_ticker_api_for_epic(
    *,
    epic: str,
    ticker: str,
    company_name: str,
    api_key: str,
    max_items: int,
    lookback_days: int,
) -> list[dict[str, Any]]:
    """Fetch Ticker.app RNS rows for a single EPIC symbol."""
    date_from = (datetime.now(UTC) - timedelta(days=lookback_days)).strftime("%Y-%m-%d")
    params = urllib.parse.urlencode(
        {
            "symbol": epic,
            "pageSize": min(max_items, 50),
            "dateFrom": date_from,
        }
    )
    url = f"{TICKER_API_BASE}/disclosures/sources/rns/items?{params}"
    try:
        payload = _http_get(url, headers={"x-api-key": api_key, "Accept": "application/json"})
        data = json.loads(payload.decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        logger.warning("Ticker RNS API failed for %s (%s): %s", ticker, epic, exc)
        return []

    warnings = data.get("warnings") if isinstance(data, dict) else None
    if warnings:
        logger.info("Ticker RNS API warnings for %s (%s): %s", ticker, epic, warnings)

    items = data.get("data") if isinstance(data, dict) else data
    if not isinstance(items, list):
        return []

    rows: list[dict[str, Any]] = []
    skipped_unrelated = 0
    for item in items[: max(max_items * 3, max_items)]:
        if len(rows) >= max_items:
            break
        if not isinstance(item, dict):
            continue
        headline = str(item.get("headline") or item.get("title") or "").strip()
        if not headline:
            continue
        if not _ticker_rns_item_matches_issuer(
            item,
            company_name=company_name or epic,
            ticker=ticker,
        ):
            skipped_unrelated += 1
            continue
        categories = item.get("category") or []
        category_label = None
        if isinstance(categories, list) and categories:
            first = categories[0]
            if isinstance(first, dict):
                category_label = str(first.get("name") or first.get("code") or "")
            else:
                category_label = str(first)
        elif isinstance(categories, str):
            category_label = categories

        published = item.get("timestamp") or item.get("published_at") or item.get("date")
        if isinstance(published, (int, float)):
            published = datetime.fromtimestamp(published, tz=UTC).isoformat()

        # Prefer direct PDF (newswire/LSE) over HTML wrappers for body extract.
        pub_url = None
        pdf_url = None
        html_url = None
        publications = item.get("publication") or item.get("publications") or []
        if isinstance(publications, list):
            for pub in publications:
                if not isinstance(pub, dict):
                    continue
                candidate = pub.get("url") or pub.get("href")
                if not candidate or not str(candidate).startswith("http"):
                    continue
                candidate_s = str(candidate)
                if _is_ticker_rns_pdf_url(candidate_s) or candidate_s.lower().endswith(".pdf"):
                    pdf_url = candidate_s
                elif str(pub.get("type") or "").lower() in ("html", "text", ""):
                    html_url = candidate_s
        pub_url = pdf_url or html_url or item.get("url") or item.get("sourceUrl")
        if pub_url and not _is_ticker_rns_pdf_url(pub_url):
            for fallback in (item.get("url"), item.get("sourceUrl")):
                if fallback and _is_ticker_rns_pdf_url(str(fallback)):
                    pub_url = str(fallback)
                    break

        period = classify_filing_period(headline, category=category_label)
        rns_id = str(item.get("rnsId") or item.get("id") or "")
        rows.append(
            {
                "id": _filing_id("ticker", rns_id or headline, str(published or "")),
                "source": "ticker_rns_api",
                "headline": headline,
                "published_at": published,
                "url": pub_url,
                "period": period,
                "category": category_label,
                "summary": "",
                "has_body": False,
                "body_path": None,
                "priority": _priority_score(headline, period),
                "provider_id": rns_id or None,
            }
        )
    if skipped_unrelated:
        logger.info(
            "Ticker RNS API (%s): dropped %s unrelated headline(s) for %s (kept %s)",
            epic,
            skipped_unrelated,
            ticker,
            len(rows),
        )
    return rows


def fetch_filings_ticker_api(
    *,
    ticker: str,
    company_name: str = "",
    api_key: str | None = None,
    max_items: int = FILINGS_MAX_ITEMS,
    lookback_days: int = FILINGS_LOOKBACK_DAYS,
) -> list[dict[str, Any]]:
    """
    Fetch RNS items from Ticker.app when ``TICKER_API_KEY`` is configured.

    Free/lite tiers vary; failures are logged and return an empty list so the
    Google News path can still populate the index.

    Some plans ignore the ``symbol`` filter and return a global RNS feed — we
    always drop headlines that do not mention the issuer EPIC / name tokens.
    When the primary EPIC returns no rows, known alternate symbols (e.g. GN5
    for GFTU) are tried before giving up.
    """
    key = api_key or os.environ.get("TICKER_API_KEY") or os.environ.get("RNS_API_KEY")
    if not key:
        return []

    for epic in _uk_rns_epics(ticker):
        rows = _fetch_filings_ticker_api_for_epic(
            epic=epic,
            ticker=ticker,
            company_name=company_name,
            api_key=key,
            max_items=max_items,
            lookback_days=lookback_days,
        )
        if rows:
            if epic != _base_symbol(ticker):
                logger.info(
                    "Ticker RNS API: %s matched via alternate EPIC %s (%d rows)",
                    ticker,
                    epic,
                    len(rows),
                )
            return rows
    return []


def _google_news_article_id(url: str) -> str | None:
    parsed = urllib.parse.urlparse(url)
    if parsed.netloc.lower() != "news.google.com":
        return None
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) < 2 or parts[-2] not in {"articles", "read"}:
        return None
    return parts[-1] or None


def _google_news_decoding_params(article_id: str) -> tuple[str, str] | None:
    for prefix in ("articles", "rss/articles"):
        page_url = f"https://news.google.com/{prefix}/{article_id}"
        try:
            raw = _http_get(page_url, headers={"User-Agent": USER_AGENT}, timeout=20)
            html = raw.decode("utf-8", errors="replace")
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            logger.debug("Google News params fetch failed for %s: %s", page_url, exc)
            continue
        signature = re.search(r'data-n-a-sg="([^"]+)"', html)
        timestamp = re.search(r'data-n-a-ts="([^"]+)"', html)
        if signature and timestamp and timestamp.group(1).isdigit():
            return signature.group(1), timestamp.group(1)
    return None


def _decode_google_news_article_url(url: str) -> str | None:
    """Resolve post-2024 Google News article wrappers via batchexecute."""
    article_id = _google_news_article_id(url)
    if not article_id:
        return None
    params = _google_news_decoding_params(article_id)
    if not params:
        return None
    signature, timestamp = params
    payload = [
        "Fbv4je",
        (
            '["garturlreq",[["X","X",["X","X"],null,null,1,1,"US:en",null,1,null,null,null,null,null,0,1],'
            f'"X","X",1,[1,1,1],1,1,null,0,0,null,0],"{article_id}",{timestamp},"{signature}"]'
        ),
    ]
    post_body = urllib.parse.urlencode(
        {"f.req": json.dumps([[payload]], separators=(",", ":"))}
    ).encode("utf-8")
    try:
        raw = _http_post(
            "https://news.google.com/_/DotsSplashUi/data/batchexecute",
            data=post_body,
            headers={
                "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
                "User-Agent": USER_AGENT,
            },
            timeout=20,
        )
        parsed = json.loads(raw.decode("utf-8", errors="replace").split("\n\n", 1)[1])
        if isinstance(parsed, list) and len(parsed) >= 3:
            parsed = parsed[:-2]
        decoded = json.loads(parsed[0][2])
    except (
        urllib.error.URLError,
        TimeoutError,
        OSError,
        json.JSONDecodeError,
        IndexError,
        TypeError,
    ) as exc:
        logger.debug("Google News batchexecute decode failed for %s: %s", article_id, exc)
        return None
    if (
        isinstance(decoded, list)
        and len(decoded) >= 2
        and decoded[0] == "garturlres"
        and isinstance(decoded[1], str)
        and decoded[1].startswith("http")
    ):
        return decoded[1]
    return None


def resolve_google_news_publisher_url(url: str | None) -> str | None:
    """Follow Google News wrapper redirects to the publisher URL when possible."""
    if not url or "news.google.com" not in url:
        return url
    try:
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(request, timeout=20) as response:
            final = response.geturl()
            if final and "news.google.com" not in final:
                return final
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        logger.debug("Google News URL resolve failed for %s: %s", url, exc)
    return _decode_google_news_article_url(url)


def standardise_investegate_lse_fetch_url(url: str | None) -> str | None:
    """
    Resolve Google News wrappers and upgrade Investegate/LSE HTML to direct PDF URLs.

    Shared entry point for indexed RNS body fetch (ingest, refetch, gap-fill).
    """
    if not url or not url.startswith("http"):
        return url
    url = _sanitize_investegate_announcement_url(url)
    if "news.google.com" in url:
        resolved = resolve_google_news_publisher_url(url)
        if not resolved or "news.google.com" in resolved:
            return url
        url = resolved
    if "investegate.co.uk/announcement/" in url:
        return resolve_investegate_lse_pdf_url(url) or url
    if _is_lse_rns_url(url) and not _is_lse_rns_pdf_url(url):
        return resolve_lse_rns_document_url(url) or url
    return url


def _normalize_rns_wrapper_index_url(row: dict[str, Any]) -> dict[str, Any]:
    """
    Rewrite Google News wrappers to publisher URLs without live Investegate page fetches.

    Used during ``sanitize_filings_index`` so ingest-improvement indexes direct URLs
    before body refetch. Full PDF upgrade stays in :func:`standardise_investegate_lse_fetch_url`.
    """
    url = str(row.get("url") or "")
    if not url or not url.startswith("http"):
        return row
    item = dict(row)
    url = _sanitize_investegate_announcement_url(url)
    if "news.google.com" in url:
        resolved = resolve_google_news_publisher_url(url)
        if resolved and "news.google.com" not in resolved:
            url = resolved
            if item.get("source") == "google_news_investegate":
                item["source"] = "investegate_resolved"
    item["url"] = url
    return item


def _standardise_rns_index_row_url(row: dict[str, Any]) -> dict[str, Any]:
    """Persist direct Investegate/LSE fetch URLs on indexed RNS rows (not Google News wrappers)."""
    url = str(row.get("url") or "")
    if not url:
        return row
    std_url = standardise_investegate_lse_fetch_url(url)
    if not std_url or std_url == url or "news.google.com" in std_url:
        return row
    item = dict(row)
    item["url"] = std_url
    if item.get("source") == "google_news_investegate":
        item["source"] = "investegate_resolved"
    return item


_ASX_MARKETINDEX_ANNOUNCEMENT_PATH_RE = re.compile(
    r"/asx/(?P<epic>[^/]+)/announcements/(?P<slug>.+)-(?P<dockey>[0-9]+[A-Za-z][0-9]+)/?$",
    re.I,
)


def _marketindex_inline_pdf_url_from_landing(url: str) -> str | None:
    """Synthesize Market Index data-api inline PDF URL from an announcement landing path."""
    path = urllib.parse.urlparse(url).path
    match = _ASX_MARKETINDEX_ANNOUNCEMENT_PATH_RE.search(path)
    if not match:
        return None
    epic = match.group("epic").upper()
    slug = match.group("slug")
    dockey = match.group("dockey").upper()
    return (
        "https://www.marketindex.com.au/data-api/api/v1/announcements/"
        f"XASX:{epic}:{dockey}/pdf/inline/{slug}"
    )


def resolve_asx_publisher_document_url(url: str | None) -> str | None:
    """
    Upgrade ASX publisher landing pages to direct PDF/document URLs when possible.

    Market Index announcement pages and Google News wrappers often point at HTML
    shells; this follows embedded PDF links (including data-api inline PDFs).
    """
    if not url or not url.startswith("http"):
        return None
    if url.lower().endswith(".pdf") or "/asxpdf/" in url.lower():
        return url
    host = urllib.parse.urlparse(url).netloc.lower()
    if "marketindex.com.au" not in host:
        return url
    if "/pdf/" in url.lower() or "data-api" in url.lower():
        return url
    inline_fallback = _marketindex_inline_pdf_url_from_landing(url)
    try:
        raw = _http_get(url, headers={"User-Agent": USER_AGENT}, timeout=30)
        html = raw.decode("utf-8", errors="replace")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        logger.debug("ASX publisher page fetch failed for %s: %s", url, exc)
        return inline_fallback or url
    for pattern in (
        r'"(https://www\.marketindex\.com\.au/data-api/api/v1/announcements/[^"]+/pdf/[^"]+)"',
        r'"(https://asx\.api\.markitdigital\.com/[^"]+)"',
        r'"(https://announcements\.asx\.com\.au/asxpdf/[^"]+\.pdf)"',
        r'href="([^"]+\.pdf[^"]*)"',
    ):
        match = re.search(pattern, html, flags=re.I)
        if match:
            candidate = match.group(1)
            if candidate.startswith("http"):
                return candidate
    return inline_fallback or url


def _is_ch_document_url(url: str | None) -> bool:
    """True for Companies House document-api metadata or content URLs."""
    return bool(url) and "document-api.company-information.service.gov.uk" in url


def _is_ch_filing_row(row: dict[str, Any]) -> bool:
    """True when a filing row points at Companies House filed accounts."""
    if str(row.get("source") or "") == "companies_house":
        return True
    return _is_ch_document_url(str(row.get("document_metadata_url") or "")) or _is_ch_document_url(
        str(row.get("url") or "")
    )


def _ch_accounts_description_blob(row: dict[str, Any]) -> str:
    """Lowercased CH description/headline/category blob for account-type ranking."""
    return (
        f"{row.get('summary') or ''} {row.get('headline') or ''} {row.get('category') or ''}"
    ).lower()


def _ch_accounts_type_rank(row: dict[str, Any]) -> int:
    """Lower is better: prefer group accounts over parent/SME CH forms."""
    blob = _ch_accounts_description_blob(row)
    if re.search(r"accounts-type-group\b", blob) or re.search(r"\bgroup accounts\b", blob):
        return 0
    if re.search(r"accounts-type-full\b", blob):
        return 1
    if re.search(r"accounts-type-interim\b", blob):
        return 2
    if re.search(r"accounts-type-(?:medium|total-exemption(?:-full)?)\b", blob):
        return 3
    if re.search(r"accounts-type-(?:small|micro(?:-entity)?)\b", blob):
        return 4
    return 3


def _ch_entity_type_rank(entity_type: str | None) -> int:
    """Lower is better for CH refetch budget."""
    return {
        "consolidated": 0,
        "other": 1,
        "s838_holding": 2,
        "holding_disclosure": 3,
    }.get(str(entity_type or "other"), 1)


def _ch_refetch_rank_key(row: dict[str, Any]) -> tuple:
    """
    Sort key for Companies House body refetch.

    Prefer current-period consolidated/group accounts; deprioritise parent-only
    s.838 / holding disclosures and older SME forms (MEGP-style budget waste).
    """
    published = str(row.get("published_at") or "").strip()
    return (
        _ch_entity_type_rank(row.get("entity_type")),
        _ch_accounts_type_rank(row),
        0 if published else 1,
        # Invert ISO timestamps so newer dates sort first under ascending order.
        "".join(chr(255 - ord(ch)) for ch in published[:32].ljust(32, " ")),
        -(int(row.get("priority") or 0)),
        str(row.get("id") or ""),
    )


def _rank_ch_refetch_candidates(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Enrich CH rows with headline period/entity tags, then rank for refetch."""
    enriched = [_apply_headline_period(row) for row in rows]
    enriched.sort(key=_ch_refetch_rank_key)
    return enriched


def _ir_period_rank(period: str | None) -> int:
    """Lower is better for IR allowlist refetch."""
    return {
        "annual": 0,
        "interim": 1,
        "trading_update": 2,
    }.get(str(period or "other"), 3)


def _ir_allowlist_statutory_rank(row: dict[str, Any]) -> int:
    """0 = statutory report PDF; 1 = results presentation deck (ITV IR allowlist)."""
    if str(row.get("source") or "") != "ir_allowlist":
        return 0
    url = str(row.get("url") or "").lower()
    headline = str(row.get("headline") or "").lower()
    if "half-year-report" in url or "interim-report" in url:
        return 0
    if re.search(r"annual-report-\d{4}\.pdf", url) or (
        "annual-report" in url and "presentation" not in url
    ):
        return 0
    if "presentation" in url or "presentation" in headline:
        return 1
    if "interim results" in headline and "presentation" not in headline:
        return 0
    return 1


def _ir_refetch_rank_key(
    row: dict[str, Any],
    *,
    statutory_periods_with_body: set[str],
    presentation_periods_with_body: set[str],
) -> tuple:
    """Prefer current-period IR docs; demote periods that already have a good body."""
    period = str(row.get("period") or "other")
    if period in {"annual", "interim"}:
        if _ir_allowlist_statutory_rank(row) == 1:
            occupied_penalty = 1 if period in presentation_periods_with_body else 0
        else:
            occupied_penalty = 1 if period in statutory_periods_with_body else 0
    else:
        occupied_penalty = 0
    published = str(row.get("published_at") or "").strip()
    return (
        occupied_penalty,
        _ir_allowlist_statutory_rank(row),
        _ir_period_rank(period),
        0 if published else 1,
        "".join(chr(255 - ord(ch)) for ch in published[:32].ljust(32, " ")),
        -(int(row.get("priority") or 0)),
        str(row.get("id") or ""),
    )


def _rank_ir_refetch_candidates(
    missing: list[dict[str, Any]],
    *,
    ir_rows: list[dict[str, Any]],
    bodies_dir: Path,
) -> list[dict[str, Any]]:
    """Rank IR allowlist refetch candidates; prefer periods without an existing body."""
    statutory_periods_with_body: set[str] = set()
    presentation_periods_with_body: set[str] = set()
    for row in ir_rows:
        period = str(row.get("period") or "other")
        if period not in {"annual", "interim"}:
            continue
        if not row.get("has_body") or _ir_allowlist_row_needs_body_refetch(row, bodies_dir):
            continue
        if _ir_allowlist_statutory_rank(row) == 1:
            presentation_periods_with_body.add(period)
        else:
            statutory_periods_with_body.add(period)
    enriched = [_apply_headline_period(row) for row in missing]
    enriched.sort(
        key=lambda row: _ir_refetch_rank_key(
            row,
            statutory_periods_with_body=statutory_periods_with_body,
            presentation_periods_with_body=presentation_periods_with_body,
        )
    )
    return enriched


def normalize_companies_house_index_rows(
    filings: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Map CH document-api URLs and ids onto ``filings_index`` rows for refetch."""
    from value_investor.research.companies_house import (
        ch_document_id_from_metadata_url,
        ch_document_metadata_url,
    )

    normalized: list[dict[str, Any]] = []
    for row in filings:
        item = dict(row)
        if not _is_ch_filing_row(item):
            normalized.append(item)
            continue
        meta_url = ch_document_metadata_url(
            str(item.get("document_metadata_url") or item.get("url") or "").strip()
        )
        if meta_url and _is_ch_document_url(meta_url):
            item["document_metadata_url"] = meta_url
            item["url"] = meta_url
            doc_id = ch_document_id_from_metadata_url(meta_url)
            if doc_id:
                item["ch_document_id"] = doc_id
        if str(item.get("source") or "") != "companies_house" and _is_ch_document_url(meta_url):
            item["source"] = "companies_house"
        normalized.append(item)
    return normalized


def _ch_row_needs_body_refetch(row: dict[str, Any], bodies_dir: Path) -> bool:
    """True when an indexed CH row lacks a substantive on-disk body extract."""
    if not _is_ch_filing_row(row):
        return False
    if not row.get("has_body"):
        return True
    row_id = str(row.get("id") or "")
    body_path = row.get("body_path")
    candidate = Path(str(body_path)) if body_path else Path(bodies_dir) / f"{row_id}.txt"
    if not candidate.is_file():
        return True
    try:
        text = candidate.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return True
    if not _filing_text_is_substantive(text, min_chars=200):
        return True
    if "[truncated]" in text:
        return True
    if _ch_body_is_garbled_ocr(text):
        return True
    return _ch_body_lacks_financial_depth(text)


def _url_path_endswith(url: str, suffix: str) -> bool:
    """True when the URL path (ignoring query/fragment) ends with ``suffix``."""
    path = urllib.parse.urlparse(str(url or "")).path.lower()
    return path.endswith(suffix.lower())


def _resolve_ir_allowlist_fetch_url(url: str) -> str:
    """Rewrite fetch URLs when https is blocked but plain http serves the same IR PDF."""
    from value_investor.research.sgx_issuer_mirror import resolve_sgx_issuer_mirror_fetch_url

    cleaned = str(url or "").strip()
    cleaned = resolve_sgx_issuer_mirror_fetch_url(cleaned)
    parsed = urllib.parse.urlparse(cleaned)
    host = parsed.netloc.lower()
    if host.endswith("donegaligroup.com") and parsed.scheme == "https":
        return urllib.parse.urlunparse(parsed._replace(scheme="http"))
    return cleaned


def fetch_filing_body(
    url: str | None,
    *,
    allow_sec_exhibits: bool = True,
    http_timeout: int | float | tuple[float, float] | None = None,
    http_get: Any | None = None,
) -> str | None:
    """Download and extract plain text from a direct announcement URL."""
    if not url or not url.startswith("http"):
        return None
    if _is_non_filing_publisher_url(url):
        logger.debug("Filing body fetch skipped non-filing publisher URL: %s", url)
        return None
    url = _sanitize_http_url(url)
    url = _resolve_ir_allowlist_fetch_url(url)
    if _is_ch_document_url(url):
        from value_investor.research.companies_house import ch_document_metadata_url

        meta_url = ch_document_metadata_url(url) or url
        return _fetch_companies_house_body(
            {"url": meta_url, "document_metadata_url": meta_url, "source": "companies_house"}
        )
    url = standardise_investegate_lse_fetch_url(url) or url
    if "news.google.com" in url:
        return None
    url = resolve_asx_publisher_document_url(url) or url
    headers: dict[str, str] = {}
    if "sec.gov" in url:
        headers["User-Agent"] = _sec_user_agent()
    elif "investegate.co.uk" in url or _is_lse_rns_url(url):
        headers["User-Agent"] = _INVESTEGATE_USER_AGENT
    blocked = source_host_health.skip_reason(url)
    if blocked:
        logger.info("Filing body fetch skipped for %s: %s", url, blocked)
        return None
    body_timeout = http_timeout if http_timeout is not None else 60
    getter = http_get or _http_get
    try:
        raw = getter(url, headers=headers, timeout=body_timeout)
    except urllib.error.HTTPError as exc:
        source_host_health.observe_block(url, exc.code)
        logger.debug("Filing body fetch failed for %s: HTTP %s", url, exc.code)
        return None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        logger.debug("Filing body fetch failed for %s: %s", url, exc)
        return None
    if fetch_shell_blocks_body(raw, url):
        source_host_health.observe_block(url, 403)
        logger.info("Filing body fetch blocked by HTML shell for %s", url)
        return None

    # urlopen doesn't return headers here easily — sniff
    if raw[:4] == b"%PDF" or _url_path_endswith(url, ".pdf"):
        text = _extract_filing_document_text(raw, "application/pdf")
        if not text or len(text) < 200:
            logger.info("PDF filing body empty/unreadable: %s", url)
            return None
    else:
        if "sec.gov" in url:
            html = raw.decode("utf-8", errors="replace")
            text = _extract_sec_html_text(html)
            primary_ok = _filing_text_is_substantive(
                text, min_chars=400
            ) and _filing_text_has_financial_terms(text)
            if allow_sec_exhibits and not primary_ok:
                pdf_body = _try_sec_linked_pdf_body(url, html)
                if pdf_body:
                    text = pdf_body
                else:
                    exhibit = _try_sec_exhibit_body(url)
                    if exhibit:
                        text = exhibit
        elif "investegate.co.uk" in url:
            html = raw.decode("utf-8", errors="replace")
            text = _extract_investegate_html_text(html)
            if not _filing_text_is_substantive(text):
                pdf_url = resolve_investegate_document_url(html)
                if pdf_url and pdf_url != url:
                    pdf_body = fetch_filing_body(pdf_url, allow_sec_exhibits=allow_sec_exhibits)
                    if pdf_body:
                        text = pdf_body
        elif _is_lse_rns_url(url):
            html = raw.decode("utf-8", errors="replace")
            pdf_url = resolve_lse_document_url(html)
            if pdf_url and pdf_url != url:
                pdf_body = fetch_filing_body(pdf_url, allow_sec_exhibits=allow_sec_exhibits)
                if pdf_body:
                    text = pdf_body
                else:
                    text = _extract_investegate_html_text(html) or _strip_html(html)
            else:
                text = _extract_investegate_html_text(html) or _strip_html(html)
        else:
            html = raw.decode("utf-8", errors="replace")
            text = _extract_ixbrl_html_text(html) if _is_ixbrl_html(html) else _strip_html(html)
        if not _filing_text_is_substantive(text):
            return None
    if len(text) > FILINGS_BODY_MAX_CHARS:
        text = text[:FILINGS_BODY_MAX_CHARS] + "\n\n[truncated]"
    return text


def _source_bonus(source: str | None) -> int:
    if source in {"ticker_rns_api", "sec_edgar", "companies_house"}:
        return 30
    if source in {"investegate_direct", "investegate_resolved"}:
        return 28
    if source in {"asx_direct", "hkex_direct", "amf_direct", "cision_direct"}:
        return 27
    if source in {"esef_direct", "belgium_official"}:
        return 26
    if source == "ir_allowlist":
        return 25
    return 0


# Dead IR allowlist URLs superseded by a live statutory PDF on the same issuer site.
_IR_ALLOWLIST_URL_CANONICAL: dict[str, str] = {
    # eng-20260908-21: blob/520884 404s; investors-downloads annual report still serves.
    "https://www.andritz.com/resource/blob/520884/andritz-annual-financial-report-2025-en.pdf": (
        "https://www.andritz.com/resource/blob/689306/6ad9400073c46323b95b1be977870245/andritz-annual-report-2025-data.pdf"
    ),
    # eng-20261121-02: EVN.VI dead publications hub 404s; FY2024-25 Jahresfinanzbericht PDF serves.
    "https://www.evn.at/en/investor-relations/publications/": (
        "https://www.evn.at/getmedia/cf5d1356-1622-4d84-ae5a-5cb5c7dbecb6/EVN_Jahresfinanzbericht-2024-25.pdf"
    ),
    # eng-20260908-24: /en/investors 404s; 2025 integrated report PDF still serves.
    "https://www.azelis.com/en/investors": (
        "https://www.azelis.com/sites/default/files/uploads/Azelis%20Group%20NV%20-%20Integrated%20report%202025%20(2).pdf"
    ),
    # eng-20260909-09: cairnhomes.com/investors is Cloudflare-gated; AR25 financials on CDN.
    "https://www.cairnhomes.com/investors/": (
        "https://cdn.prod.website-files.com/69b7ef256b857dda4aea6179/69c2b338210820632d00ff19_2a0d98224d9897df732ad96934d79ca9_Cairn%20Homes%20AR25%20Financial%20statementspdf.pdf"
    ),
    # eng-20260910-01: DQ7A.IR allowlist wrongly pointed at DCC plc annual report.
    "https://www.dcc.ie/~/media/Files/D/Dcc-Corp-v3/documents/investors/annual-and-sustainability-reports/2025/annual-report-2025.pdf": (
        "http://www.donegaligroup.com/media/1316/donegal-investment-group-annual-report-financial-statements-310825-final.pdf"
    ),
    # eng-20260912-01: donegaligroup.com https resets TLS; http serves the same statutory PDFs.
    "https://www.donegaligroup.com/media/1316/donegal-investment-group-annual-report-financial-statements-310825-final.pdf": (
        "http://www.donegaligroup.com/media/1316/donegal-investment-group-annual-report-financial-statements-310825-final.pdf"
    ),
    "https://www.donegaligroup.com/media/1314/stock-exchange-release-280225-final-v2.pdf": (
        "http://www.donegaligroup.com/media/1314/stock-exchange-release-280225-final-v2.pdf"
    ),
    # eng-20260909-10: GlobeNewswire HTML IR rows fail validation; vinci.com statutory PDFs serve.
    "https://www.globenewswire.com/news-release/2026/02/05/3233287/0/en/VINCI-2025-full-year-results-Outstanding-performance-record-free-cash-flow.html": (
        "https://www.vinci.com/sites/default/files/medias/file/2026/02/2025-vinci-consolidated-financial-statements.pdf"
    ),
    "https://www.globenewswire.com/news-release/2026/04/23/3280202/0/en/VINCI-FIRST-QUARTER-2026-STABLE-REVENUE-INCREASE-IN-ORDER-INTAKE.html": (
        "https://www.vinci.com/sites/default/files/medias/communiques/file/2026-04/first-quarter-2026-stable-revenue-increase-in-order-intake.pdf"
    ),
    # eng-20260930-02: GlobeNewswire HTML IR row times out; ml-eu FY2025 results PDF serves
    # (filename suffix supplies title tokens — bare UUID Resource/Download fails title_mismatch).
    "https://www.globenewswire.com/news-release/2026/01/27/3226833/0/en/LVMH-Solid-performance-in-a-disrupted-global-economic-and-geopolitical-environment.html": (
        "https://ml-eu.globenewswire.com/Resource/Download/d18b2bea-e144-44ea-9f53-71cd9cca8440/press-release-lvmh-2025-annual-results.pdf"
    ),
    "https://ml-eu.globenewswire.com/Resource/Download/d18b2bea-e144-44ea-9f53-71cd9cca8440": (
        "https://ml-eu.globenewswire.com/Resource/Download/d18b2bea-e144-44ea-9f53-71cd9cca8440/press-release-lvmh-2025-annual-results.pdf"
    ),
    # eng-20261026-03: NOKIA.HE bare GlobeNewswire UUIDs → suffix PDFs (title tokens + period).
    "https://ml-eu.globenewswire.com/Resource/Download/29eadcd8-8f27-42a4-be91-f509e03ea12f": (
        "https://ml-eu.globenewswire.com/Resource/Download/29eadcd8-8f27-42a4-be91-f509e03ea12f/nokia-in-2024-annual-report.pdf"
    ),
    "https://ml-eu.globenewswire.com/Resource/Download/b3e238ec-c204-4bb0-8531-e0802350d19e": (
        "https://ml-eu.globenewswire.com/Resource/Download/b3e238ec-c204-4bb0-8531-e0802350d19e/nokia-in-2025-annual-report.pdf"
    ),
    "https://ml-eu.globenewswire.com/Resource/Download/3f0c9c33-04b4-4498-b6d8-f6705ef358a8": (
        "https://ml-eu.globenewswire.com/Resource/Download/3f0c9c33-04b4-4498-b6d8-f6705ef358a8/nokia-corporation-report-q2-half-year-2026.pdf"
    ),
    # eng-20260911-01: GlobeNewswire HTML/PDF IR rows fail validation; contenthub statutory PDFs serve.
    "https://www.globenewswire.com/news-release/2026/02/25/3244280/0/en/Wolters-Kluwer-2025-Full-Year-Report.html": (
        "https://assets.contenthub.wolterskluwer.com/api/public/content/3118646-2026-02-25-wolters-kluwer-2025-full-year-results-7391945524?v=2c966da9"
    ),
    "https://ml-eu.globenewswire.com/Resource/Download/38679066-656c-433a-8fcd-02c538a9b417": (
        "https://assets.contenthub.wolterskluwer.com/api/public/content/3118646-2026-02-25-wolters-kluwer-2025-full-year-results-7391945524?v=2c966da9"
    ),
    # eng-20260910-02: blob/1101986 404s; report.telekom.com entire-dtag-ar25.pdf serves.
    "https://www.telekom.com/resource/blob/1101986/912628a6116bb7b1ecdfc36b578d66ef/dt-25-annual-report-data.pdf": (
        "https://report.telekom.com/annual-report-2025/_assets/downloads/entire-dtag-ar25.pdf"
    ),
    "https://www.telekom.com/en/investor-relations/publications": (
        "https://report.telekom.com/annual-report-2025/_assets/downloads/entire-dtag-ar25.pdf"
    ),
    # DNL.AX ir_exhausted: ASX 1H26 guidance PDF failed the IR title gate; HY accounts.
    "https://announcements.asx.com.au/asxpdf/20260511/pdf/06zg0w0pw5rswl.pdf": (
        "https://investorpa.com/announcement-pdf/20260511/291611.pdf"
    ),
    # eng-20261002-13: H1 2025 Frontify asset slug fails monitor live-fetch; H1 2026 letter on IR.
    "https://brand.adyen.com/api/asset/eyJjbGllbnRJZCI6bnVsbCwiaWQiOjgyOTA3LCJ0aW1lc3RhbXAiOjE3NTU3NjI1ODEsInZlcnNpb24iOjE3NTU3NjI1NTh9:adyen:AnY4yqsJ-O5B_fRhiYXZpTaJ2RO2xhk5zUPFwcJanNc/download": (
        "https://brand.adyen.com/api/asset/eyJjbGllbnRJZCI6bnVsbCwiaWQiOjEzNjc2OSwidGltZXN0YW1wIjoxNzg2NjAzNzE2LCJ2ZXJzaW9uIjoxNzg2NjAzNzExfQ:adyen:XGlhBkieVPoOb5QUYl1kHKT87C66iBYXjr2Pk52kHIE/download"
    ),
    # eng-20260924-01: saint-gobain.com regulated-information hub is bot-gated (403).
    "https://www.saint-gobain.com/en/finance/regulated-information": (
        "https://files.webdisclosure.com/1391369/CP_Resultats_2025_VA_t.pdf"
    ),
    "https://www.saint-gobain.com/en/finance/regulated-information/": (
        "https://files.webdisclosure.com/1391369/CP_Resultats_2025_VA_t.pdf"
    ),
    # eng-20261020-01: ASML.AS aex leftover IWB — asml.com annual-report hub is Vercel/JS-only.
    "https://www.asml.com/en/investors/annual-report": (
        "https://www.sec.gov/Archives/edgar/data/937966/000162828026011378/asml-20251231.htm"
    ),
}

# Per-ticker dead URL overrides when a global canonical target would hit the wrong issuer.
_IR_ALLOWLIST_TICKER_URL_CANONICAL: dict[str, dict[str, str]] = {
    # eng-20260910-03: EG7.IR wrongly inherited cairnhomes.com/investors/ (C5H.IR hub).
    "EG7.IR": {
        "https://www.cairnhomes.com/investors/": (
            "https://www.fbdgroup.com/sites/default/files/migrated/media/fbdgroup/files/2025_FBD_HOLDINGS_ANNUAL_REPORT.pdf"
        ),
    },
    "EG7": {
        "https://www.cairnhomes.com/investors/": (
            "https://www.fbdgroup.com/sites/default/files/migrated/media/fbdgroup/files/2025_FBD_HOLDINGS_ANNUAL_REPORT.pdf"
        ),
    },
}

# Hostnames that fail TLS or 404 but share wp-content paths on a live issuer domain.
_IR_ALLOWLIST_HOST_ALIASES: dict[str, str] = {
    "photo-me.co.uk": "me-group.com",
    "www.photo-me.co.uk": "me-group.com",
}


def _rewrite_ir_allowlist_host_alias(url: str) -> str:
    """Map dead or mis-certificate IR hosts onto the live fetch domain (MEGP.L legacy photo-me)."""
    cleaned = str(url or "").strip()
    if not cleaned:
        return cleaned
    parsed = urllib.parse.urlparse(cleaned)
    host = parsed.netloc.lower()
    replacement = _IR_ALLOWLIST_HOST_ALIASES.get(host)
    if not replacement and host.startswith("www."):
        replacement = _IR_ALLOWLIST_HOST_ALIASES.get(host[4:])
    if not replacement:
        return cleaned
    return urllib.parse.urlunparse(parsed._replace(netloc=replacement))


def _resolve_ir_allowlist_canonical(url: str, ticker: str = "") -> str:
    cleaned = str(url or "").strip()
    if not cleaned:
        return cleaned
    upper = str(ticker or "").strip().upper()
    if upper:
        for key in _ir_allowlist_ticker_keys(ticker):
            override = (_IR_ALLOWLIST_TICKER_URL_CANONICAL.get(key) or {}).get(cleaned)
            if override:
                return _rewrite_ir_allowlist_host_alias(override)
    mapped = _IR_ALLOWLIST_URL_CANONICAL.get(cleaned, cleaned)
    return _rewrite_ir_allowlist_host_alias(mapped)


def _canonicalize_ir_url_list(urls: list[str], *, ticker: str = "") -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for url in urls:
        cleaned = str(url).strip()
        if not cleaned:
            continue
        canon = _resolve_ir_allowlist_canonical(cleaned, ticker)
        if canon not in seen:
            out.append(canon)
            seen.add(canon)
    return out


def _migrate_ir_allowlist_row_url(
    row: dict[str, Any],
    ticker: str = "",
) -> tuple[dict[str, Any], bool]:
    """Rewrite indexed IR rows when a dead allowlist URL has a known live replacement."""
    item = dict(row)
    if not _is_ir_allowlist_row(item):
        return item, False
    url = str(item.get("url") or "").strip()
    canon = _resolve_ir_allowlist_canonical(url, ticker)
    if canon == url:
        return item, False
    item["url"] = canon
    item["headline"] = f"IR allowlist document — {canon.rsplit('/', 1)[-1] or canon}"
    item["period"] = _ir_allowlist_period_from_url(canon)
    digest = hashlib.sha256(canon.encode("utf-8")).hexdigest()[:16]
    item["id"] = f"ir_{digest}"
    for key in (
        "unfetchable",
        "unfetchable_reason",
        "unfetchable_at",
        "has_body",
        "body_path",
        "body_content_hash",
        "body_fetch_parser",
    ):
        item.pop(key, None)
    return item, True


def _ir_allowlist_unfetchable_may_retry(
    row: dict[str, Any],
    *,
    allowlist_urls: set[str],
    ticker: str,
) -> bool:
    """True when a prior fetch failure should be retried (URL still on the live allowlist)."""
    if not row.get("unfetchable"):
        return False
    if row.get("has_body"):
        return False
    url = str(row.get("url") or "").strip()
    if not url:
        return False
    reason = str(row.get("unfetchable_reason") or "").strip()
    if reason == "allowlist_removed":
        canon = _resolve_ir_allowlist_canonical(url, ticker)
        fetch_url = _resolve_ir_allowlist_fetch_url(canon)
        # eng-20261125-02: EVN.VI live evn.at getmedia rows stayed skipped_unfetchable when
        # stale allowlist_removed survived URL migration (igc-20261102-01 refetch 0/0).
        if any(candidate in allowlist_urls for candidate in (url, canon, fetch_url)):
            return True
        return False
    canon = _resolve_ir_allowlist_canonical(url, ticker)
    fetch_url = _resolve_ir_allowlist_fetch_url(canon)
    on_allowlist = any(candidate in allowlist_urls for candidate in {url, canon, fetch_url})
    if not on_allowlist:
        return False
    host = urllib.parse.urlparse(canon).netloc.lower()
    # eng-20261115-01: Donegal IR PDFs stayed skipped_unfetchable under legacy reasons during
    # igc-20260912-01; any live allowlisted donegaligroup row should retry before 0/0 refetch.
    if host.endswith("donegaligroup.com"):
        return True
    # eng-20261116-02: sti C6L.SI SGX FileOpen PDFs stayed skipped_unfetchable after a prior
    # transient ir_allowlist_fetch_failed; links.sgx.com rows must retry like Donegal IR.
    if host.endswith("links.sgx.com"):
        return True
    # eng-20261120-01: UNA.AS unilever.com IR PDFs stayed skipped_unfetchable after prior
    # ir_allowlist_fetch_failed (issuer title gate fixed in eng-20261119-01; igc-20261005-02).
    if host.endswith("unilever.com"):
        return True
    # eng-20261120-03: UNA.AS SEC rows stayed skipped_unfetchable with has_body (stale flags).
    if host.endswith("sec.gov"):
        return True
    # eng-20261121-02: EVN.VI evn.at getmedia PDFs stayed skipped_unfetchable after publications hub 404.
    if host.endswith("evn.at"):
        return True
    if reason != "ir_allowlist_fetch_failed":
        return False
    # Canonical / scheme rewrites since the last failure (e.g. https→http Donegal IR PDFs).
    return canon != url or fetch_url != url


_IR_ALLOWLIST_PERIOD_DEDUPE_RANK = {
    "annual": 3,
    "interim": 2,
    "trading_update": 1,
    "other": 0,
}


def _ir_allowlist_row_dedupe_score(row: dict[str, Any]) -> tuple[int, int, int, int]:
    url = str(row.get("url") or "")
    url_digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
    id_matches = 1 if str(row.get("id") or "") == f"ir_{url_digest}" else 0
    period_rank = _IR_ALLOWLIST_PERIOD_DEDUPE_RANK.get(str(row.get("period") or ""), 0)
    has_body = 1 if row.get("has_body") and row.get("body_path") else int(row.get("has_body") or 0)
    unfetchable = 0 if row.get("unfetchable") else 1
    return (has_body, id_matches, period_rank, unfetchable)


def _dedupe_ir_allowlist_rows_by_url(
    filings: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], int]:
    """Drop redundant IR allowlist rows that index the same document URL."""
    best_by_url: dict[str, tuple[tuple[int, int, int, int], dict[str, Any], int]] = {}
    passthrough: list[tuple[int, dict[str, Any]]] = []
    pruned = 0
    for idx, row in enumerate(filings):
        if not _is_ir_allowlist_row(row):
            passthrough.append((idx, row))
            continue
        url_key = _normalize_rns_document_url(str(row.get("url") or ""))
        if not url_key:
            passthrough.append((idx, row))
            continue
        score = _ir_allowlist_row_dedupe_score(row)
        prev = best_by_url.get(url_key)
        if prev is None:
            best_by_url[url_key] = (score, dict(row), idx)
            continue
        pruned += 1
        if score > prev[0]:
            best_by_url[url_key] = (score, dict(row), idx)
    if pruned <= 0:
        return filings, 0
    merged = passthrough + [(idx, row) for _, row, idx in best_by_url.values()]
    merged.sort(key=lambda item: item[0])
    return [row for _, row in merged], pruned


def _merge_ir_url_lists(*groups: dict[str, list[str]]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for group in groups:
        for key, urls in group.items():
            ticker = str(key).upper()
            seen = set(out.get(ticker) or [])
            merged = list(out.get(ticker) or [])
            for url in urls:
                cleaned = str(url).strip()
                if cleaned and cleaned not in seen:
                    merged.append(cleaned)
                    seen.add(cleaned)
            if merged:
                out[ticker] = merged
    return out


def _ir_allowlist_ticker_keys(ticker: str) -> list[str]:
    """Return lookup keys for IR URL allowlist (primary ticker + cross-listing aliases)."""
    upper = (ticker or "").strip().upper()
    keys: list[str] = []
    seen: set[str] = set()

    def _add(key: str) -> None:
        cleaned = str(key or "").strip().upper()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            keys.append(cleaned)

    _add(upper)
    base = _base_symbol(ticker)
    if upper not in _IR_ALLOWLIST_SKIP_BASE_SYMBOL:
        _add(base)
    for alias in _IR_ALLOWLIST_TICKER_ALIASES.get(upper, ()):
        _add(str(alias))
    return keys


def load_ir_url_allowlist(path: Path | None = None) -> dict[str, list[str]]:
    """Manual IR/results PDF URLs by Yahoo ticker (MVP until a generic crawler)."""
    path = path or DEFAULT_IR_URLS_PATH
    file_urls: dict[str, list[str]] = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            data = {}
        urls = data.get("urls") if isinstance(data, dict) else data
        if isinstance(urls, dict):
            for key, value in urls.items():
                if isinstance(value, str) and value.strip():
                    file_urls[str(key).upper()] = [value.strip()]
                elif isinstance(value, list):
                    cleaned = [str(u).strip() for u in value if str(u).strip()]
                    if cleaned:
                        file_urls[str(key).upper()] = cleaned
    merged = _merge_ir_url_lists(file_urls, _BUILTIN_IR_URLS)
    return {
        ticker: _canonicalize_ir_url_list(urls, ticker=ticker) for ticker, urls in merged.items()
    }


# Opaque investorpa / ASX hash names that would otherwise classify as "other".
_IR_ALLOWLIST_URL_PERIOD: dict[str, str] = {
    "https://investorpa.com/announcement-pdf/20251117/220734.pdf": "annual",
    "https://investorpa.com/announcement-pdf/20260511/291611.pdf": "interim",
    # Imperial Brands HY26 statutory RNS — opaque LSE rns-pdf slug (eng-20260921-07).
    "https://www.rns-pdf.londonstockexchange.com/rns/8727D_1-2026-5-11.pdf": "interim",
    # eng-20261224-02: Haleon opaque LSE rns-pdf slugs (FY/HY results + Q3 trading).
    "https://www.rns-pdf.londonstockexchange.com/rns/2433U_1-2026-2-24.pdf": "annual",
    "https://www.rns-pdf.londonstockexchange.com/rns/4443O_1-2026-7-29.pdf": "interim",
    "https://www.rns-pdf.londonstockexchange.com/rns/4049F_1-2025-10-29.pdf": "trading_update",
    # eng-20260924-01: Saint-Gobain FY2025 results PDF (opaque webdisclosure filename).
    "https://files.webdisclosure.com/1391369/CP_Resultats_2025_VA_t.pdf": "annual",
    # eng-20260930-01: Adyen brand.adyen.com Frontify asset slugs (opaque; avoid false FY token hits).
    "https://brand.adyen.com/api/asset/eyJjbGllbnRJZCI6bnVsbCwiaWQiOjEyMjMwOCwidGltZXN0YW1wIjoxNzc1NTY0MjQ0LCJ2ZXJzaW9uIjoxNzcyNjkwMjA3fQ:adyen:DEcCEo4XPo3eDfzj-fjMZ366g2pQkuoZMPARCHC5BoE/download": "annual",
    "https://brand.adyen.com/api/asset/eyJjbGllbnRJZCI6bnVsbCwiaWQiOjU2NjkxLCJ0aW1lc3RhbXAiOjE3NDEzNDgzNDEsInZlcnNpb24iOjE3NDEzNDgyMDV9:adyen:kj44Bpqibw5DHCvRHFCwtnzOuM88_WWzAKJ1odHfCfY/download": "annual",
    "https://brand.adyen.com/api/asset/eyJjbGllbnRJZCI6bnVsbCwiaWQiOjEzNjc2OSwidGltZXN0YW1wIjoxNzg2NjAzNzE2LCJ2ZXJzaW9uIjoxNzg2NjAzNzExfQ:adyen:XGlhBkieVPoOb5QUYl1kHKT87C66iBYXjr2Pk52kHIE/download": "interim",
    # euro_depth thin_memo — opaque issuer CMS/API filenames (system_gaps BN.PA / EL.PA).
    "https://www.danone.com/content/dam/corp/global/danonecom/investors/en-all-publications/2026/registrationdocuments/danoneurdaccessible.pdf": "annual",
    # eng-20261118-01: BN.PA danoneinterimfinancialreport2025 slug has no half-year token.
    "https://www.danone.com/content/dam/corp/global/danonecom/investors/en-all-publications/2025/interimfinancialreport/danoneinterimfinancialreport2025.pdf": "interim",
    # eng-20261119-01: UNA.AS — ir-q4* slug has no annual/interim token (igc-20261005-02).
    "https://www.unilever.com/files/ir-q4-2025-full-announcement.pdf": "annual",
    # eng-20261120-03: UNA.AS — ul-20250630.htm slug has no interim token (igc-20261005-02).
    "https://www.sec.gov/Archives/edgar/data/217410/000021741025000041/ul-20250630.htm": "interim",
    "https://www.essilorluxottica.com/api/getCapContent/?download=true&id=284350": "annual",
    # eng-20260930-03: opaque HKEX listconews slugs for hang_seng IR allowlist seeds.
    "https://www.hkexnews.hk/listedco/listconews/sehk/2026/0424/2026042400680.pdf": "annual",
    "https://www.hkexnews.hk/listedco/listconews/sehk/2026/0323/2026032300021.pdf": "annual",
    "http://www.hongqiaochina.com/Uploads/File/2026/04/24/C26013969-Hongqiao-AR25.20260424202105.pdf": "annual",
    "https://www.chinaunicom.com.hk/en/ir/reports/ar2025.pdf": "annual",
    "https://www.hkexnews.hk/listedco/listconews/sehk/2026/0428/2026042801719.pdf": "annual",
    "https://www.hkexnews.hk/listedco/listconews/sehk/2026/0424/2026042401983.pdf": "annual",
    "https://www.hkexnews.hk/listedco/listconews/sehk/2026/0424/2026042401135_c.pdf": "annual",
    "https://www.hkexnews.hk/listedco/listconews/sehk/2026/0415/2026041501042.pdf": "annual",
    "https://www.eqs-news.com/media/custom-news/60043f86-d31d-4d95-9c95-adf5fbccecd3/assets/2e041d93-d10f-4914-8767-52bad2eacfdc/20260324165601476912064360_en.pdf": "annual",
    "https://www.petrochina.com.cn/ptr/ndbg/202605/c734755cc9764eb5ba8628aac4e3230c/files/c7e4f2a5e9aa4c9eacafb02ff2367d78.pdf": "annual",
    "https://www.hkexnews.hk/listedco/listconews/sehk/2026/0429/2026042906260.pdf": "annual",
    "https://www.hkexnews.hk/listedco/listconews/sehk/2026/0430/2026043002475.pdf": "annual",
    "https://www.hkexnews.hk/listedco/listconews/sehk/2026/0417/2026041700385.pdf": "annual",
    "https://www1.hkexnews.hk/listedco/listconews/sehk/2026/0422/2026042200749_c.pdf": "annual",
    "https://www.hkexnews.hk/listedco/listconews/sehk/2026/0327/2026032702072.pdf": "annual",
    # eng-20261001-01: hang_seng unmeasured — opaque HKEX annual report slugs.
    "https://www.hkexnews.hk/listedco/listconews/sehk/2026/0424/2026042401364.pdf": "annual",
    # eng-20261007-01: 6618.HK interim HKEX slugs (opaque listconews paths).
    "https://www.hkexnews.hk/listedco/listconews/sehk/2026/0904/2026090400644.pdf": "interim",
    "https://www.hkexnews.hk/listedco/listconews/sehk/2026/0813/2026081300236.pdf": "interim",
    "https://www.hkexnews.hk/listedco/listconews/sehk/2026/0326/2026032600824.pdf": "annual",
    "https://www.hkexnews.hk/listedco/listconews/sehk/2026/0423/2026042300830.pdf": "annual",
    # eng-20261018-05: 1109.HK — opaque HKEX China Resources Land statutory report slugs.
    "https://www.hkexnews.hk/listedco/listconews/sehk/2026/0428/2026042800937.pdf": "annual",
    "https://www.hkexnews.hk/listedco/listconews/sehk/2026/0924/2026092400694.pdf": "interim",
    "https://www.hkexnews.hk/listedco/listconews/sehk/2025/0926/2025092601132.pdf": "interim",
    # eng-20261002-14: BUOU.SI — 2HFY25 slug reads interim but is full-year condensed FS.
    "https://links.sgx.com/1.0.0/corporate-announcements/WKFS34K5F6T83U1G/866254_FLCT%20-%202HFY25%20Condensed%20Interim%20FS.pdf": "annual",
    # eng-20261012-01: J36.SI — opaque SGX JMH.pdf slugs (half-year vs preliminary full-year).
    "https://links.sgx.com/1.0.0/corporate-announcements/0A4G5Y7TN4CAYJOX/853959_JMH.pdf": "interim",
    "https://links.sgx.com/1.0.0/corporate-announcements/Q8J0WJFOI16JD3R1/877984_JMH.pdf": "annual",
    # eng-20261013-01: BS6.SI — 1H2025 slug has no half-year token (would classify other).
    "https://links.sgx.com/1.0.0/corporate-announcements/BVOFJZ13W8GQU8N6/854456_YZJSH_1H2025_results%20announcement_Final.pdf": "interim",
    # eng-20261013-09: Y92.SI — 1HFY2025 slug contains fy token (would classify annual).
    "https://links.sgx.com/FileOpen/1HFY2025_SGX%20Format.ashx?App=Announcement&FileID=845031": "interim",
    # eng-20261016-02: N2IU.SI — 2QFY* SGXNet slugs contain fy token (would classify annual).
    "https://links.sgx.com/1.0.0/corporate-announcements/RSO9M5FJCQ0PWK0I/864566_20251022_MPACT%202QFY2526%20SGXNet.pdf": "interim",
    "https://links.sgx.com/1.0.0/corporate-announcements/CFWDF8Y9LG5KO2LJ/822876_20241024_MPACT%202QFY2425%20SGXNet.pdf": "interim",
    # eng-20261023-01: ME8U.SI — MIT_AR* FileOpen slug lacks annual token (would classify other).
    "https://links.sgx.com/FileOpen/20250625_MIT_AR2024_2025.ashx?App=Announcement&FileID=849749": "annual",
    # eng-20261023-01: ME8U.SI — 1QFY*/2QFY* FileOpen slugs contain fy token (would classify annual).
    "https://links.sgx.com/FileOpen/20250728_1QFY25%20Results_Financial%20Statement.ashx?App=Announcement&FileID=853321": "interim",
    "https://links.sgx.com/FileOpen/20241029_2QFY24%20Results_Financial%20Statement.ashx?App=Announcement&FileID=823421": "interim",
    # eng-20261028-05: U14.SI — 1H2025_Final slug has no half-year token (would classify other).
    "https://links.sgx.com/1.0.0/corporate-announcements/U776Y0C8YROX8M8K/855378_1.%20UOL%201H2025_Final.pdf": "interim",
    # eng-20261114-02 / eng-20261116-01: C6L.SI — FileOpen slugs need explicit periods (fy token).
    "https://links.sgx.com/FileOpen/FS-fy2526.ashx?App=Announcement&FileID=888804": "annual",
    "https://links.sgx.com/FileOpen/nr-q2fy2627.ashx?App=Announcement&FileID=911002": "interim",
    "https://links.sgx.com/FileOpen/slide-q2fy2526.ashx?App=Announcement&FileID=867072": "interim",
    # eng-20261115-03: G13.SI — 1H2025 Results Announcement slug has no half-year token.
    "https://links.sgx.com/1.0.0/corporate-announcements/ICQRGNBFANVDT4A4/854607_GENS%201H2025%20SGX%20Results%20Announcement.pdf": "interim",
    # 5E2.SI — Seatrium_AGM*_AR.pdf has no annual token (would classify other).
    # 1H2026%20Financial slug false-matches the 20f token inside "%20f".
    "https://links.sgx.com/1.0.0/corporate-announcements/VT3AYY5ZC44RU0T7/880042_Seatrium_AGM%202026_AR.pdf": "annual",
    "https://links.sgx.com/1.0.0/corporate-announcements/ZM0D35B0EV95QEGD/898060_1H2026%20Interim%20Financial%20Statements.pdf": "interim",
    # eng-20261109-01: IMD.AX — Weblink Appendix 4D slug is numeric-only (would classify other).
    "https://wcsecure.weblink.com.au/pdf/IMD/03059253.pdf": "interim",
    # eng-20261115-02: NHC.AX — opaque ASX Appendix 4E hash slug (would classify other).
    "https://announcements.asx.com.au/asxpdf/20260915/pdf/07434xc906mx0p.pdf": "annual",
    # eng-20261117-02: HVN.AX — opaque Markit documentKey slugs (would classify other).
    "https://asx.api.markitdigital.com/asx-research/1.0/file/2924-03127979-2A1693078": "annual",
    "https://asx.api.markitdigital.com/asx-research/1.0/file/2924-03062425-2A1656711": "interim",
    # eng-20261117-03: CNE.L — capricorn-energy-ar-2024 slug lacks ar\d{2} token (would classify other).
    "https://www.capricornenergy.com/media/qqogvtdy/capricorn-energy-ar-2024.pdf": "annual",
    # eng-20261004-01: GALP.LS — Inv_4Q25 path contains q2 so would classify interim.
    "https://www.galp.com/corp/Portals/0/Recursos/Inv_4Q25/Results_4Q25.pdf": "annual",
    # eng-20261009-03: JD.L HY27 slug has no half-year token (would classify other).
    "https://www.jdplc.com/wp-content/uploads/2026/09/HY27-Results-Statement.pdf": "interim",
    # eng-20261010-02: Tenaris TEN.MI Q1 2026 FS 6-K slug (f6k_*fs.htm) has no interim token.
    "https://www.sec.gov/Archives/edgar/data/1190723/000117184326003164/f6k_050626fs.htm": "interim",
    # eng-20261017-10: MT.AS Jul-2026 half-year 6-K exhibit slug has no interim token.
    "https://www.sec.gov/Archives/edgar/data/1243429/000124342926000072/arcelormittalform6-kjuly30.htm": "interim",
    # eng-20261015-01: PRX.AS hy2026 condensed FS slug has no half-year token (would classify other).
    "https://www.prosus.com/~/media/Files/P/prosus-corp-v2/results-reports-and-events-archive/latest-results/hy2026/hy2026-summary-consolidated-financial-statements.pdf": "interim",
    # eng-20261127-03: POLR.L — polarcapital.co.uk RNS_PDF slugs (25_RNS_* / PCH_Final_Results_*) lack period tokens.
    "https://www.polarcapital.co.uk/static/documents/25_RNS_30.03.2025_Final_mJFpY0SkYp.pdf": "annual",
    "https://www.polarcapital.co.uk/static/documents/PCH_Final_Results_31-March-2024.pdf": "annual",
    "https://www.polarcapital.co.uk/static/documents/25_RNS_30.09.2024_Final_xqvcj9NChW.pdf": "interim",
    # eng-20261202-04: OIZ.IR — Origin Enterprises S3 slugs lack interim/trading tokens.
    "https://wp-origin-resources-2024.s3.eu-west-2.amazonaws.com/media/2026/03/Origin-Enterprises-plc-Interim-Results-FY26-Presentation.pdf": "interim",
    "https://wp-origin-resources-2024.s3.eu-west-2.amazonaws.com/media/2026/06/Origin-Enterprises-plc-Q3-Trading-Update-11.06.26.pdf": "trading_update",
    "https://wp-origin-resources-2024.s3.eu-west-2.amazonaws.com/media/2025/11/Q1-FY26-Trading-Update.pdf": "trading_update",
    # eng-20261013-08: PEBB.L — Concrete5 IR filenames (AR_Interactive / ARA_2024 / HY_26) lack annual/interim tokens.
    "https://www.thepebblegroup.com/application/files/7117/7505/8006/272947_Pebble_Group_AR_Interactive.pdf": "annual",
    "https://www.thepebblegroup.com/application/files/3417/4587/6836/270065_Pebble_ARA_2024_INTERACTIVE3_FINAL.pdf": "annual",
    "https://www.thepebblegroup.com/application/files/1717/8880/8359/The_Pebble_Group_-_HY_26_Results_Statement_-_07.09.2026.pdf": "interim",
    # eng-20261013-04: YNGN.L — HY26-Interim-Accounts slug contains accounts token (would classify annual).
    "https://www.youngs.co.uk/wp-content/uploads/2026/04/HY26-Interim-Accounts.pdf": "interim",
    # eng-20261017-06: INW.MI — Italian integrated/semestrale/resoconto slugs lack annual/interim tokens.
    "https://www.inwit.it/wp-content/uploads/2026/04/inwit-integrated-report-2025.pdf": "annual",
    "https://www.inwit.it/wp-content/uploads/2025/08/INWIT_relazione_finanziaria_semestrale_30_giugno_2025.pdf": "interim",
    "https://www.inwit.it/wp-content/uploads/2025/11/INWIT-resoconto-intermedio-di-gestione-al-30-settembre-2025.pdf": "interim",
    "https://www.unipol.com/sites/default/files/documents/2026-03/unipol_bilancio-consolidato_2025_en.pdf": "annual",
    "https://www.unipol.com/sites/default/files/documents/2025-08/unipol_relazione-finanziaria-semestrale-consolidata-al-30-6-2025_en.pdf": "interim",
    # eng-20261019-01: ICG.L H1-FY26 / Q1-FY27 icgam slugs contain fy token (would classify annual).
    "https://www.icgam.com/wp-content/uploads/2025/11/ICG_H1-FY26-RNS.pdf": "interim",
    "https://www.icgam.com/wp-content/uploads/2025/11/ICG-H1-FY26-results-presentation_vF.pdf": "interim",
    "https://www.icgam.com/wp-content/uploads/2026/07/j6J3er5HwjJ1-RNS-Q1_FY27-Trading-Statement_vF.pdf": "trading_update",
    # eng-20261022-01: GL9.IR — Glanbia-HY26-Results slug has hy26 before -results (regex needs . or $).
    "https://www.glanbia.com/sites/glanbia-plc/files/glanbia/investors/results-presentations/2026/Glanbia-HY26-Results.pdf": "interim",
    # eng-20261103-03: SAP.TO — Q4_2026 MD&A Canto slug has no q1/q2/q3 interim token.
    "https://saputo.canto.com/direct/document/revps0nld92avdoqvc7mvpsk7q/Y1MhSkfuMcu9ntY_BvUj7lnKJXc/original?content-type=application%2Fpdf&name=Q4_2026_MD%26A_EN.pdf": "interim",
    # eng-20261103-04: TECK-B.TO — FY2025 MD&A + Q2 2026 6-K EX-99.1 slugs lack annual/interim tokens.
    "https://www.sec.gov/Archives/edgar/data/886986/000088698626000004/teck-20251231xexx993mda.htm": "annual",
    "https://www.sec.gov/Archives/edgar/data/886986/000095014226002318/eh260819956_ex9901.htm": "interim",
    # eng-20261103-06: MG.TO — FY2025 40-F EX-99.1/99.2 + Q2 2026 6-K EX-99.2 slugs lack period tokens.
    "https://www.sec.gov/Archives/edgar/data/749098/000119312526128771/d20215dex991.htm": "annual",
    "https://www.sec.gov/Archives/edgar/data/749098/000119312526128771/d20215dex992.htm": "annual",
    "https://www.sec.gov/Archives/edgar/data/749098/000110465926088923/tm2618646d1_ex99-2.htm": "interim",
    # eng-20261103-02: ABX.TO — FY2025 40-F EX-99.1 + Q2 2026 6-K EX-99.1/99.2 slugs lack period tokens.
    "https://www.sec.gov/Archives/edgar/data/756894/000119312526079253/d833573dex991.htm": "annual",
    "https://www.sec.gov/Archives/edgar/data/756894/000119312526343857/d67611dex991.htm": "interim",
    "https://www.sec.gov/Archives/edgar/data/756894/000119312526343857/d67611dex992.htm": "interim",
    # eng-20261112-04: AEM.TO — FY2025 40-F EX-99.3 + Q2 2026 6-K EX-99.1 slugs lack period tokens.
    "https://www.sec.gov/Archives/edgar/data/2809/000110465926032153/aem-20251231xex99d3.htm": "annual",
    "https://www.sec.gov/Archives/edgar/data/2809/000110465926088216/tm2619289d3_ex99-1.htm": "interim",
    # eng-20261119-02: K.TO — FY2025 40-F EX-99.2 + Q2 2026 6-K EX-99.1 slugs lack period tokens.
    "https://www.sec.gov/Archives/edgar/data/701818/000110465926035268/kgc-20251231xex99d2.htm": "annual",
    "https://www.sec.gov/Archives/edgar/data/701818/000110465926088237/tm2621038d1_ex99-1.htm": "interim",
    # eng-20261121-02: EVN.VI evn.at getmedia slugs lack annual/interim tokens.
    "https://www.evn.at/getmedia/cf5d1356-1622-4d84-ae5a-5cb5c7dbecb6/EVN_Jahresfinanzbericht-2024-25.pdf": "annual",
    "https://www.evn.at/getmedia/0c27139b-a913-4269-9f01-93da1382a10d/EVN-Ergebnis-1-HJ-2025-26.pdf": "interim",
    # eng-20261107-02: AZM.MI — emarketstorage CONSOB comunicati slugs are date_hash only.
    "https://www.emarketstorage.it/sites/default/files/comunicati/2026-04/20260402_181268.pdf": "annual",
    "https://www.emarketstorage.it/sites/default/files/comunicati/2025-07/20250731_170567.pdf": "interim",
    # eng-20261225-01: AZM.MI — backend.azimut.it Liferay PDF slugs lack annual/interim tokens.
    "https://backend.azimut.it/documents/154279/602374/annual-report-31-12-2025.pdf/"
    "88911031-35dc-8f5d-f23c-9a6e72e561cf": "annual",
    "https://backend.azimut.it/documents/154279/602374/"
    "Consolidated%20interim%20financial%20report%20as%20of%2030%20June%202025.pdf/"
    "b9bb429d-8923-30da-cef6-a3254739be6f": "interim",
    # eng-20261225-01: KPN.AS — ESEF xhtml slugs lack annual/interim tokens.
    "https://filings.xbrl.org/549300YO0JZHAL7FVP81/2025-12-31/ESEF/NL/0/"
    "549300YO0JZHAL7FVP81-2025-12-31-1-en/reports/"
    "549300YO0JZHAL7FVP81-2025-12-31-1-en.html": "annual",
    "https://filings.xbrl.org/549300YO0JZHAL7FVP81/2024-12-31/ESEF/NL/0/"
    "KONI-2024-12-31-en/reports/KONI-2024-12-31-en.html": "annual",
    # eng-20261127-01: TIT.MI — Finanziaria slug false-matches aif token; semestrale is H1 interim.
    "https://www.gruppotim.it/content/dam/gt/investitori/doc---report-finanziari/2025/Relazione%20Finanziaria%20Semestrale%20al%2030%20Giugno%202025.pdf": "interim",
    # eng-20261130-01: 9M financial-information slug has no interim token (would classify other).
    "https://www.gruppotim.it/content/dam/gt/investitori/doc---report-finanziari/2025/Financial%20Information%20at%20September%2030%2c%202025.pdf": "interim",
    # eng-20261103-09: SMR.AX — "6.-Website-Report.pdf" has no half-year token (would classify other).
    "https://www.stanmore.au/wp-content/uploads/2026/08/6.-Website-Report.pdf": "interim",
    # eng-20261227-05: CFR.SW — richemont-fy27-* slugs false-match fy annual token before interim.
    "https://www.richemont.com/media/w0abjnh4/richemont-fy27-interim-report-en.pdf": "interim",
    # eng-20261210-05: BNZL.L — financial-statements slug lacks annual token; FCA LEI embeds false q1 hit.
    "https://www.bunzl.com/media/lm2jwlft/financial-statements-2025.pdf": "annual",
    "https://data.fca.org.uk/artefacts/NSM/DirectUpload/NI-000140907/reports/213800Q1Q9DV4L78UM09-2025-12-31-T01.xhtml": "annual",
    # eng-20261214-01: ASY.L — AR2023 slug lacks annual token (would classify other).
    "https://www.andrews-sykes.com/wp-content/uploads/2025/04/Andrews-Sykes-AR2023-indexed-linked.pdf": "annual",
    # eng-20261221-14: MRU.TO — Third-Quarter slug has no q3/interim token (would classify other).
    "https://corpo.metro.ca/userfiles/file/PDF/Rapport-trimestriel/2026/2026-Third-Quarter-Results.pdf": "interim",
}


def _ir_allowlist_period_from_url(url: str) -> str:
    """Classify IR allowlist PDF/HTML URLs into annual / interim / trading / other."""
    cleaned = str(url or "").strip()
    override = _IR_ALLOWLIST_URL_PERIOD.get(cleaned)
    if override:
        return override
    lower = cleaned.lower()
    if any(
        token in lower
        for token in (
            "annual",
            "aif",  # Canadian Annual Information Form (e.g. CNQ_2025-AIF-….pdf)
            "ndbg",  # PetroChina annual report path segment (Chinese site)
            "fy",
            "full-year",
            "full_year",
            "accounts",
            "20-f",
            "20f",
            "40-f",
            "40f",
            "10-k",
            "10k",
        )
    ) or re.search(r"-\d{4}1231\.(htm|html|pdf)(?:$|\?)", lower):
        return "annual"
    # SEC / dual-listed half-year 6-K slugs (e.g. Unilever ul-20250630.htm).
    if re.search(r"-\d{4}0630\.(htm|html)(?:$|\?)", lower):
        return "interim"
    # Belgian / Benelux annual report packs (e.g. AEDIFICA-RA25_EN).
    if re.search(r"[-_/]ra\d{2}(?:[_\-]|\.|$)", lower):
        return "annual"
    # DACH annual-report shorthand (e.g. BASF/OMV *-ar25.pdf).
    if re.search(r"[-_/]ar\d{2}(?:[_\-]|\.|$)", lower):
        return "annual"
    # EnQuest-style annual report announcement slugs (e.g. EnQuest_ARA25_RNS_vF.pdf).
    if re.search(r"ara\d{2}", lower):
        return "annual"
    # EQS statutory annual report slugs (e.g. DE000…-JA-2025-EQ-E-00.pdf).
    if re.search(r"-ja-20\d{2}-eq-[de]", lower):
        return "annual"
    if any(token in lower for token in ("trading",)):
        return "trading_update"
    # Q4 full-year results packs (e.g. unilever.com ir-q4-*-full-announcement).
    if re.search(r"ir-q4[-_]", lower) and any(
        token in lower for token in ("announcement", "results", "full")
    ):
        return "annual"
    if any(token in lower for token in ("interim", "half", "h1", "q1", "q2", "q3", "10-q", "10q")):
        return "interim"
    # Roche half-year CDN slugs (e.g. hy25e.pdf) — eng-20261003-02 smi RO.SW IR allowlist.
    if re.search(r"[-_/]hy\d{2}[a-z]?(?:[.?]|$)", lower):
        return "interim"
    # EnQuest-style HY26 combined results (underscore suffix after period code).
    if re.search(r"hy\d{2}_", lower):
        return "interim"
    if "stock-exchange-release" in lower and re.search(r"2802\d{2}", lower):
        return "interim"
    # SEC Form 6-K financial-statement exhibits (e.g. Tenaris f6k_*fs.htm — eng-20261010-02).
    if re.search(r"/f6k_\d+fs\.htm(?:$|\?)", lower):
        return "interim"
    return "other"


def fetch_filings_ir_allowlist(
    ticker: str,
    *,
    path: Path | None = None,
) -> list[dict[str, Any]]:
    """Build filing rows from the optional per-ticker IR URL allowlist."""
    mapping = load_ir_url_allowlist(path)
    urls: list[str] = []
    seen_urls: set[str] = set()
    for key in _ir_allowlist_ticker_keys(ticker):
        for url in mapping.get(key) or []:
            cleaned = str(url).strip()
            if cleaned and cleaned not in seen_urls:
                urls.append(cleaned)
                seen_urls.add(cleaned)
    rows: list[dict[str, Any]] = []
    for url in urls:
        canon = _resolve_ir_allowlist_canonical(url, ticker)
        period = _ir_allowlist_period_from_url(canon)
        digest = hashlib.sha256(canon.encode("utf-8")).hexdigest()[:16]
        rows.append(
            {
                "id": f"ir_{digest}",
                "source": "ir_allowlist",
                "headline": f"IR allowlist document — {canon.rsplit('/', 1)[-1] or canon}",
                "published_at": None,
                "url": canon,
                "period": period,
                "category": "ir_allowlist",
                "summary": "Manual IR/results URL from docs/data/research_ir_urls.json",
                "has_body": False,
                "body_path": None,
                "priority": 130,
            }
        )
    return rows


def _is_ir_allowlist_row(row: dict[str, Any]) -> bool:
    return str(row.get("source") or "") == "ir_allowlist"


IR_BODY_FETCH_RETRIES = 2
IR_BODY_MIN_CHARS = 200
_IR_ROW_TOKEN_SKIP = frozenset(
    {"pdf", "vfinal", "final", "allowlist", "document", "media", "files", "presentation"}
)
_IR_PERIOD_HEADLINE_CUES: dict[str, tuple[str, ...]] = {
    "annual": ("full year", "final results", "annual results", "annual report", "fy "),
    "interim": ("half year", "interim", "h1 ", "h2 "),
    "trading_update": (
        "trading update",
        "trading statement",
        "trading",
        "production report",
        "production",
    ),
}
_IR_WRONG_PERIOD_MARKERS: dict[str, tuple[str, ...]] = {
    "trading_update": (
        r"\bhalf[- ]year results\b",
        r"\binterim results\b",
        r"\bh1 results\b",
        r"\bsix months ended\b",
        r"\binterim report\b",
    ),
    "interim": (
        r"\bfull[- ]year results\b",
        r"\bfinal results\b",
        r"\bannual results\b",
        r"\bannual report\b",
    ),
    "annual": (
        r"\btrading update\b",
        r"\btrading statement\b",
        r"\bhalf[- ]year results\b",
        r"\binterim results\b",
        r"\bh1 results\b",
        r"\bsix months ended\b",
        r"\binterim report\b",
    ),
}


def _ir_body_content_hash(body: str) -> str:
    normalized = re.sub(r"\s+", " ", (body or "").strip().lower())[:8000]
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


def _filing_body_hashes_from_rows(
    filings: list[dict[str, Any]],
    *,
    bodies_dir: Path | None = None,
) -> dict[str, str]:
    """Map ``body_content_hash`` to row id for indexed filings that already have bodies."""
    out: dict[str, str] = {}
    for row in filings:
        if not row.get("has_body"):
            continue
        row_id = str(row.get("id") or "")
        if not row_id:
            continue
        content_hash = row.get("body_content_hash")
        if not content_hash and bodies_dir is not None:
            body_path = row.get("body_path")
            path = Path(str(body_path)) if body_path else bodies_dir / f"{row_id}.txt"
            if path.is_file():
                try:
                    content_hash = _ir_body_content_hash(
                        path.read_text(encoding="utf-8", errors="replace")
                    )
                except OSError:
                    content_hash = None
        if content_hash:
            out[str(content_hash)] = row_id
    return out


def _reject_duplicate_filing_body_hash(
    row_id: str,
    body: str,
    known_hashes: dict[str, str],
) -> tuple[str, str | None]:
    """Return ``(content_hash, reject_reason)`` when hash already belongs to another row."""
    content_hash = _ir_body_content_hash(body)
    owner = known_hashes.get(content_hash)
    if owner and owner != row_id:
        return content_hash, "duplicate_body"
    return content_hash, None


def _ir_body_title_tokens_match(row: dict[str, Any], body: str, *, ticker: str = "") -> bool:
    tokens = _ir_row_search_tokens(row)
    if ticker:
        upper = ticker.strip().upper()
        base = _base_symbol(ticker)
        for key in dict.fromkeys((upper, base)):
            for alias in _ESEF_ENTITY_SEARCH_ALIASES.get(key, ()):
                for tok in re.split(r"[^a-z0-9]+", alias.lower()):
                    if len(tok) >= 3 and tok not in _IR_ROW_TOKEN_SKIP:
                        tokens.add(tok)
    if not tokens:
        return True
    sample_cap = 4000
    url_lower = str(row.get("url") or "").lower()
    if "sec.gov" in url_lower and ticker:
        upper = ticker.strip().upper()
        base = _base_symbol(ticker)
        if any(_ESEF_ENTITY_SEARCH_ALIASES.get(k) for k in dict.fromkeys((upper, base))):
            # ul-* slugs lack issuer tokens; Unilever name appears after auditor boilerplate.
            sample_cap = 16000
    sample = (body or "")[:sample_cap].lower()
    meaningful = [t for t in tokens if len(t) >= 4 or re.fullmatch(r"20\d{2}", t)]
    if not meaningful:
        return True
    return any(tok in sample for tok in meaningful)


def _validate_rns_html_headline_match(
    row: dict[str, Any],
    extracted_headline: str | None,
) -> tuple[bool, str | None]:
    """Reject Investegate HTML when the page ``<h1>`` period disagrees with the indexed row."""
    if not extracted_headline:
        return True, None
    expected = _infer_filing_period_from_row(row)
    if expected not in ("annual", "interim", "trading_update"):
        return True, None
    extracted_period = classify_filing_period(
        extracted_headline,
        category=row.get("category"),
    )
    if extracted_period != "other" and extracted_period != expected:
        return False, "headline_mismatch"
    return True, None


def _validate_filing_body_period_content(row: dict[str, Any], body: str) -> tuple[bool, str | None]:
    """Reject bodies whose period cues clearly mismatch the indexed row tag."""
    expected = _infer_filing_period_from_row(row)
    if expected not in ("annual", "interim", "trading_update"):
        return True, None
    headline_blob = str(row.get("headline") or "").lower()
    if expected == "trading_update" and any(
        re.search(pat, headline_blob) for pat in _OPERATIONS_PRODUCTION_UPDATE_PATTERNS
    ):
        # Mining production reports (HOC.L Q2) cite upcoming interim results in narrative.
        return True, None
    sample = (body or "")[:4000].lower()
    wrong_markers = _IR_WRONG_PERIOD_MARKERS.get(expected, ())
    if wrong_markers and any(re.search(pat, sample) for pat in wrong_markers):
        expected_cues = _IR_PERIOD_HEADLINE_CUES.get(expected, ())
        if not any(cue in sample for cue in expected_cues):
            return False, "period_mismatch"
    return True, None


def _validate_rns_filing_body_content(
    row: dict[str, Any],
    body: str,
    *,
    company_name: str,
    ticker: str,
    extracted_headline: str | None = None,
) -> tuple[bool, str | None]:
    """
    Period/headline/issuer gate before marking UK RNS rows ``has_body``.

    Used by Investegate/LSE and ticker_rns_api refetch passes to reject
    misattributed or period-mismatched PDF/HTML extracts.
    """
    if not body or len(body) < IR_BODY_MIN_CHARS:
        return False, "too_short"
    if _is_investegate_ai_summary_body(body):
        return False, "investegate_summary"
    if extracted_headline:
        valid, reason = _validate_rns_html_headline_match(row, extracted_headline)
        if not valid:
            return False, reason
    valid, reason = _validate_filing_body_period_content(row, body)
    if not valid:
        return False, reason
    if _body_clearly_misattributed(body[:4000], company_name, ticker):
        return False, "issuer_mismatch"
    return True, None


def _try_persist_rns_filing_body(
    item: dict[str, Any],
    body: str,
    *,
    company_name: str,
    ticker: str,
    bodies_dir: Path,
    extracted_headline: str | None = None,
    known_body_hashes: dict[str, str] | None = None,
) -> tuple[dict[str, Any], str | None]:
    """Validate, reclassify ``period``, and persist an RNS body when the gate passes."""
    valid, reason = _validate_rns_filing_body_content(
        item,
        body,
        company_name=company_name,
        ticker=ticker,
        extracted_headline=extracted_headline,
    )
    if not valid:
        return item, reason
    period_candidate = (
        {"headline": extracted_headline.strip()}
        if extracted_headline and extracted_headline.strip()
        else None
    )
    updated = _apply_headline_period(
        item,
        candidate=period_candidate,
        body_snippet=body[:4000],
    )
    row_id = str(updated.get("id") or "")
    content_hash, dup_reason = _reject_duplicate_filing_body_hash(
        row_id,
        body,
        known_body_hashes or {},
    )
    if dup_reason:
        return item, dup_reason
    filename = f"{updated['id']}.txt"
    path = bodies_dir / filename
    path.write_text(body, encoding="utf-8")
    updated["has_body"] = True
    updated["body_path"] = str(path)
    updated["body_content_hash"] = content_hash
    if known_body_hashes is not None and row_id:
        known_body_hashes[content_hash] = row_id
    return updated, None


def _validate_ir_allowlist_body_content(
    row: dict[str, Any],
    body: str,
    *,
    ticker: str = "",
) -> tuple[bool, str | None]:
    """
    Title/period/hash gate before marking IR allowlist rows ``has_body``.

    Rejects bodies whose period cues or URL title tokens clearly mismatch the row.
    """
    if not _filing_text_is_substantive(body, min_chars=IR_BODY_MIN_CHARS):
        return False, "too_short"

    valid, reason = _validate_filing_body_period_content(row, body)
    if not valid:
        return False, reason

    if not _ir_body_title_tokens_match(row, body, ticker=ticker):
        return False, "title_mismatch"

    if _ir_body_fcf_bridge_incomplete(body):
        return False, "incomplete_fcf_bridge"

    url = str(row.get("url") or "")
    row_id = str(row.get("id") or "")
    if row_id.startswith("ir_") and url:
        url_digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
        if row_id != f"ir_{url_digest}":
            return False, "id_hash_mismatch"

    return True, None


def _fetch_ir_pdf_alternate_candidates(url: str) -> list[tuple[str, str]]:
    """Try alternate PDF parsers (pymupdf, OCR) when the primary extract fails validation."""
    if not url or not url.startswith("http"):
        return []
    url = _resolve_ir_allowlist_fetch_url(url)
    try:
        raw = _http_get(url, timeout=60)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        logger.debug("IR PDF alternate download failed for %s: %s", url, exc)
        return []
    if raw[:4] != b"%PDF" and not _url_path_endswith(url, ".pdf"):
        return []

    seen: set[str] = set()
    candidates: list[tuple[str, str]] = []

    def _add(text: str | None, parser: str) -> None:
        if not text or not _filing_text_is_substantive(text, min_chars=IR_BODY_MIN_CHARS):
            return
        key = text[:500]
        if key in seen:
            return
        seen.add(key)
        candidates.append((text, parser))

    _add(_extract_pdf_text(raw), "pypdf")
    _add(_extract_pdf_text_fitz(raw), "pymupdf")
    ocr_text = _ocr_pdf_text(raw)
    if ocr_text:
        _add(_compose_filing_body_with_depth_sections(ocr_text) or ocr_text, "ocr")
    return candidates


def _ir_row_search_tokens(row: dict[str, Any]) -> set[str]:
    """Tokens from an IR allowlist URL/headline for Investegate headline matching."""
    url = str(row.get("url") or "")
    headline = str(row.get("headline") or "")
    filename = url.rsplit("/", 1)[-1].lower()
    blob = f"{filename} {headline.lower()}"
    return {
        tok
        for tok in re.split(r"[^a-z0-9]+", blob)
        if len(tok) >= 3 and tok not in _IR_ROW_TOKEN_SKIP
    }


def _match_ir_row_to_investegate(
    row: dict[str, Any],
    candidates: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Pick the best Investegate RNS row for an IR allowlist PDF that failed extraction."""
    if not candidates:
        return None
    period = str(row.get("period") or "other")
    tokens = _ir_row_search_tokens(row)
    years = {tok for tok in tokens if re.fullmatch(r"20\d{2}", tok)}

    best: dict[str, Any] | None = None
    best_score = -1
    for candidate in candidates:
        headline = str(candidate.get("headline") or "").lower()
        cand_period = str(candidate.get("period") or classify_filing_period(headline))
        score = 0
        if period != "other" and cand_period == period:
            score += 50
        elif period != "other":
            cues = _IR_PERIOD_HEADLINE_CUES.get(period, ())
            if any(cue in headline for cue in cues):
                score += 30
        score += sum(10 for tok in tokens if tok in headline)
        if years and any(year in headline for year in years):
            score += 20
        if score > best_score:
            best_score = score
            best = candidate
    return best if best_score >= 20 else None


def _fetch_investegate_html_body(url: str) -> str | None:
    """Download Investegate RNS HTML narrative without upgrading to the LSE PDF."""
    if "investegate.co.uk/announcement/" not in url:
        return None
    try:
        raw = _http_get(url, headers={"User-Agent": _INVESTEGATE_USER_AGENT}, timeout=40)
        html = raw.decode("utf-8", errors="replace")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        logger.debug("Investegate HTML body fetch failed for %s: %s", url, exc)
        return None
    text = _extract_investegate_html_text(html)
    if not _filing_text_is_substantive(text, min_chars=IR_BODY_MIN_CHARS):
        return None
    if len(text) > FILINGS_BODY_MAX_CHARS:
        text = text[:FILINGS_BODY_MAX_CHARS] + "\n\n[truncated]"
    return text


def _fetch_rns_html_body_fallback(url: str) -> tuple[str | None, str | None]:
    """
    Download Investegate or LSE RNS HTML narrative when PDF extract fails.

    Returns ``(body, extracted_h1_headline)`` for period/headline validation.
    """
    if "investegate.co.uk/announcement/" not in url and not _is_lse_rns_url(url):
        return None, None
    if _is_lse_rns_pdf_url(url):
        return None, None
    try:
        raw = _http_get(url, headers={"User-Agent": _INVESTEGATE_USER_AGENT}, timeout=40)
        html = raw.decode("utf-8", errors="replace")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        logger.debug("RNS HTML body fallback failed for %s: %s", url, exc)
        return None, None
    extracted_headline = _extract_investegate_html_headline(html)
    text = _extract_investegate_html_text(html)
    if not _filing_text_is_substantive(text, min_chars=IR_BODY_MIN_CHARS):
        text = _strip_html(html)
    if not _filing_text_is_substantive(text, min_chars=IR_BODY_MIN_CHARS):
        return None, extracted_headline
    if len(text) > FILINGS_BODY_MAX_CHARS:
        text = text[:FILINGS_BODY_MAX_CHARS] + "\n\n[truncated]"
    return text, extracted_headline


def fetch_rns_filing_body(url: str | None) -> tuple[str | None, str | None]:
    """
    Unified UK RNS body fetch for ingest and refetch passes.

    Resolves Google News wrappers to Investegate/LSE direct URLs, extracts PDF text,
    then falls back to Investegate/LSE HTML narrative when PDF extract fails.
    Returns ``(body, extracted_h1_headline)``; the headline is set only on HTML fallback
    and drives FY/H1/trading re-tagging when persisting the body.
    """
    if not url or not str(url).startswith("http"):
        return None, None
    fetch_url = standardise_investegate_lse_fetch_url(url) or url
    if "news.google.com" in fetch_url:
        return None, None
    body = fetch_filing_body(fetch_url)
    if body:
        return body, None
    return _fetch_rns_html_body_fallback(fetch_url)


def _fetch_rns_filing_body_for_refetch(url: str) -> tuple[str | None, str | None]:
    """Backward-compatible alias for :func:`fetch_rns_filing_body`."""
    return fetch_rns_filing_body(url)


def _ir_body_fcf_bridge_incomplete(body: str) -> bool:
    """True when an IR deck advertises profit-to-cash but the FCF bridge tail is missing."""
    if not body or not body.strip():
        return False
    lower = body.lower()
    if "profit to cash conversion and free cash flow" not in lower:
        return False
    if parse_ir_adjusted_cash_flow_bridge(body):
        return False
    profit_to_cash = parse_ir_profit_to_cash_bridge(body)
    if profit_to_cash and any(
        str(row.get("label", "")).startswith("free_cash_flow")
        for row in profit_to_cash.get("lines") or []
    ):
        return False
    tail = body[-160:]
    if re.search(r"Pension fundin\s*$", tail, re.IGNORECASE):
        return True
    if (
        "profit to cash conversion and free cash flow" in lower
        and "free cash flow" not in lower[-900:]
    ):
        return True
    return False


def _ir_allowlist_row_needs_body_refetch(row: dict[str, Any], bodies_dir: Path) -> bool:
    """True when an on-disk IR allowlist body was truncated or lost late-slide FCF/pension lines."""
    if not _is_ir_allowlist_row(row) or not row.get("has_body"):
        return False
    row_id = str(row.get("id") or "")
    body_path = row.get("body_path")
    candidate = Path(str(body_path)) if body_path else Path(bodies_dir) / f"{row_id}.txt"
    if not candidate.is_file():
        return False
    try:
        text = candidate.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    if not text.strip():
        return False
    if "[truncated]" in text:
        return True
    lower = text.lower()
    if (
        "profit to cash conversion and free cash flow" in lower
        and "free cash flow" not in lower[-800:]
    ):
        return True
    tail = text[-120:]
    if re.search(r"Pension fundin\s*$", tail, re.IGNORECASE):
        return True
    if len(text) == _PDF_DEPTH_LEAD_CHARS and "free cash flow" not in lower[-1200:]:
        return True
    return False


def _fetch_ir_allowlist_body(
    row: dict[str, Any],
    *,
    ticker: str,
    company_name: str = "",
    investegate_cache: list[dict[str, Any]] | None = None,
) -> tuple[str | None, str | None]:
    """
    Fetch IR allowlist text from the PDF URL, falling back to Investegate RNS HTML.

    Returns ``(body, source)`` where ``source`` is ``pdf``, ``pdf_pymupdf``, ``pdf_ocr``,
    ``investegate_html``, or ``None``. Bodies must pass title/period/hash validation before
    acceptance; alternate PDF parsers are tried when the primary extract fails validation.
    """
    url = _resolve_ir_allowlist_canonical(str(row.get("url") or "").strip(), ticker)
    if not url:
        return None, None

    body = fetch_filing_body(url)
    if body:
        valid, reason = _validate_ir_allowlist_body_content(row, body, ticker=ticker)
        if valid:
            return body, "pdf"
        logger.debug(
            "IR allowlist primary PDF body rejected for %s: %s",
            row.get("id"),
            reason,
        )

    for alt_body, parser in _fetch_ir_pdf_alternate_candidates(url):
        valid, reason = _validate_ir_allowlist_body_content(row, alt_body, ticker=ticker)
        if valid:
            source = "pdf" if parser == "pypdf" else f"pdf_{parser}"
            return alt_body, source
        logger.debug(
            "IR allowlist alternate PDF body rejected for %s via %s: %s",
            row.get("id"),
            parser,
            reason,
        )

    if not str(ticker or "").upper().endswith(".L"):
        return None, None

    cache = investegate_cache
    if cache is None:
        cache = fetch_filings_investegate_company(ticker=ticker, company_name=company_name)
    matched = _match_ir_row_to_investegate(row, cache)
    if not matched:
        return None, None
    ig_url = str(matched.get("url") or "")
    html_body = _fetch_investegate_html_body(ig_url)
    if html_body:
        valid, reason = _validate_ir_allowlist_body_content(row, html_body, ticker=ticker)
        if valid:
            return html_body, "investegate_html"
        logger.debug(
            "IR allowlist Investegate body rejected for %s: %s",
            row.get("id"),
            reason,
        )
    return None, None


def merge_ir_allowlist_filings(
    ticker: str,
    filings_dir: Path,
    *,
    path: Path | None = None,
) -> dict[str, Any]:
    """Ensure manual IR allowlist rows are present in ``filings_index.json``."""
    filings_dir = Path(filings_dir)
    index_path = filings_dir / "filings_index.json"
    allowlist_rows = fetch_filings_ir_allowlist(ticker, path=path)
    if not allowlist_rows:
        return {"added": 0, "total_allowlist": 0, "note": "no allowlist urls for ticker"}

    if index_path.exists():
        try:
            payload = json.loads(index_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            payload = {}
    else:
        payload = {}
        filings_dir.mkdir(parents=True, exist_ok=True)

    filings = list(payload.get("filings") or [])
    migrated_urls = 0
    refreshed_filings: list[dict[str, Any]] = []
    for row in filings:
        item, migrated = _migrate_ir_allowlist_row_url(row, ticker)
        if migrated:
            migrated_urls += 1
        refreshed_filings.append(item)
    filings = refreshed_filings
    filings, url_deduped = _dedupe_ir_allowlist_rows_by_url(filings)
    known_ids = {row.get("id") for row in filings}
    known_urls = {str(row.get("url") or "").strip() for row in filings if row.get("url")}
    added = 0
    for row in allowlist_rows:
        url = str(row.get("url") or "").strip()
        if row.get("id") in known_ids or url in known_urls:
            continue
        filings.append(row)
        known_ids.add(row.get("id"))
        known_urls.add(url)
        added += 1

    filings, shared_body_propagated = _propagate_bodies_across_shared_filing_ids(filings)
    payload["filings"] = filings
    payload["summary"] = summarize_filings(filings)
    sources_used = sorted(
        {
            str(row.get("source") or "").strip()
            for row in filings
            if str(row.get("source") or "").strip()
        }
    )
    if sources_used:
        payload["sources_used"] = sources_used
    if added or migrated_urls:
        payload["ir_allowlist_merged_at"] = datetime.now(UTC).isoformat()
    if added or shared_body_propagated or migrated_urls or url_deduped:
        payload["ir_allowlist_body_synced_at"] = datetime.now(UTC).isoformat()
    index_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return {
        "added": added,
        "migrated_urls": migrated_urls,
        "url_deduped": url_deduped,
        "total_allowlist": len(allowlist_rows),
        "note": "merge_ir_allowlist_filings",
    }


def refetch_ir_allowlist_filing_bodies(
    filings_dir: Path,
    ticker: str,
    *,
    company_name: str = "",
    max_bodies: int = 20,
    max_retries: int = IR_BODY_FETCH_RETRIES,
    allowlist_path: Path | None = None,
    deadline_monotonic: float | None = None,
    skip_unfetchable: bool = True,
    mark_unfetchable_on_fail: bool = True,
) -> dict[str, Any]:
    """
    Merge IR allowlist URLs then re-download bodies with retries.

    Used when ``gap_fill_source_map.json`` plans ``company_ir_presentation`` or
    when indexed IR PDF rows (e.g. ``ir_a9733d0de6aec27d``) still lack bodies.
    """
    filings_dir = Path(filings_dir)
    index_path = filings_dir / "filings_index.json"
    bodies_dir = filings_dir / "bodies"

    pre_merge_migrated = 0
    if index_path.exists():
        try:
            pre_payload = json.loads(index_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            pre_payload = None
        if isinstance(pre_payload, dict):
            pre_filings = list(pre_payload.get("filings") or [])
            refreshed_pre: list[dict[str, Any]] = []
            for row in pre_filings:
                item, migrated = _migrate_ir_allowlist_row_url(row, ticker)
                if migrated:
                    pre_merge_migrated += 1
                refreshed_pre.append(item)
            refreshed_pre, pre_deduped = _dedupe_ir_allowlist_rows_by_url(refreshed_pre)
            if pre_merge_migrated or pre_deduped:
                pre_payload["filings"] = refreshed_pre
                pre_payload["summary"] = summarize_filings(refreshed_pre)
                index_path.write_text(
                    json.dumps(pre_payload, indent=2) + "\n",
                    encoding="utf-8",
                )

    merge_meta = merge_ir_allowlist_filings(ticker, filings_dir, path=allowlist_path)
    if not index_path.exists():
        return {
            "attempted": 0,
            "fetched": 0,
            "with_body_before": 0,
            "with_body_after": 0,
            "investegate_fallbacks": 0,
            "merge": merge_meta,
            "note": "no filings_index.json",
        }
    reconcile_filings_index_body_flags(
        filings_dir,
        company_name=company_name,
        ticker=ticker,
    )
    try:
        payload = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError) as exc:
        return {
            "attempted": 0,
            "fetched": 0,
            "with_body_before": 0,
            "with_body_after": 0,
            "investegate_fallbacks": 0,
            "merge": merge_meta,
            "note": f"unreadable index: {exc}",
        }

    from value_investor.library_ingest_budget import deadline_reached

    filings = list(payload.get("filings") or [])
    filings, ir_url_deduped = _dedupe_ir_allowlist_rows_by_url(filings)
    if ir_url_deduped:
        payload["filings"] = filings
        payload["summary"] = summarize_filings(filings)
        index_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    allowlist_rows = fetch_filings_ir_allowlist(ticker, path=allowlist_path)
    allowlist_urls = {
        str(row.get("url") or "").strip()
        for row in allowlist_rows
        if str(row.get("url") or "").strip()
    }
    stale_marked = 0
    if allowlist_urls:
        refreshed: list[dict[str, Any]] = []
        for row in filings:
            item = dict(row)
            url = str(item.get("url") or "").strip()
            if _is_ir_allowlist_row(item) and url and url not in allowlist_urls:
                # eng-20261122-02: EVN.VI dead publications hub was marked allowlist_removed
                # while live Jahresfinanzbericht PDFs stayed on builtins — migrate instead of
                # parking skip_unfetchable rows so ingest-improvement does not report 0/0 refetch.
                canon = _resolve_ir_allowlist_canonical(url, ticker)
                if canon != url and canon in allowlist_urls:
                    item, migrated = _migrate_ir_allowlist_row_url(item, ticker)
                    if migrated:
                        refreshed.append(item)
                        continue
                item["unfetchable"] = True
                item["unfetchable_reason"] = "allowlist_removed"
                item["unfetchable_at"] = datetime.now(UTC).isoformat()
                stale_marked += 1
            refreshed.append(item)
        filings = refreshed

    retry_cleared = 0
    if allowlist_urls:
        refreshed: list[dict[str, Any]] = []
        for row in filings:
            item = dict(row)
            if _is_ir_allowlist_row(item):
                if str(item.get("unfetchable_reason") or "") == "allowlist_removed":
                    item, migrated = _migrate_ir_allowlist_row_url(item, ticker)
                    if migrated:
                        retry_cleared += 1
                        refreshed.append(item)
                        continue
                if _ir_allowlist_unfetchable_may_retry(
                    item,
                    allowlist_urls=allowlist_urls,
                    ticker=ticker,
                ):
                    for key in ("unfetchable", "unfetchable_reason", "unfetchable_at"):
                        item.pop(key, None)
                    retry_cleared += 1
            refreshed.append(item)
        filings = refreshed
        if retry_cleared:
            payload["filings"] = filings
            payload["summary"] = summarize_filings(filings)
            index_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    before = sum(1 for row in filings if row.get("has_body"))
    filings, shared_body_propagated = _propagate_bodies_across_shared_filing_ids(filings)
    filings, ir_metadata_reconciled = _reconcile_ir_allowlist_row_metadata(
        filings,
        bodies_dir=bodies_dir,
    )
    metadata_synced = (
        stale_marked > 0
        or shared_body_propagated > 0
        or ir_metadata_reconciled > 0
        or ir_url_deduped > 0
    )
    if metadata_synced:
        payload["filings"] = filings
        payload["summary"] = summarize_filings(filings)
        payload["ir_allowlist_metadata_synced_at"] = datetime.now(UTC).isoformat()
        index_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    ir_rows = [row for row in filings if _is_ir_allowlist_row(row)]
    missing = [
        row
        for row in ir_rows
        if row.get("url")
        and not (skip_unfetchable and row.get("unfetchable"))
        and (not row.get("has_body") or _ir_allowlist_row_needs_body_refetch(row, bodies_dir))
    ]
    skipped_unfetchable = sum(
        1
        for row in ir_rows
        if row.get("url") and not row.get("has_body") and row.get("unfetchable")
    )
    if not missing:
        after_sync = sum(1 for row in filings if row.get("has_body"))
        return {
            "attempted": 0,
            "fetched": max(0, after_sync - before),
            "failed": 0,
            "with_body_before": before,
            "with_body_after": after_sync,
            "investegate_fallbacks": 0,
            "skipped_unfetchable": skipped_unfetchable,
            "retry_cleared": retry_cleared,
            "deadline_hit": False,
            "merge": merge_meta,
            "shared_body_propagated": shared_body_propagated,
            "ir_metadata_reconciled": ir_metadata_reconciled,
            "note": "no missing IR allowlist bodies",
        }

    ranked_missing = _rank_ir_refetch_candidates(
        missing,
        ir_rows=ir_rows,
        bodies_dir=bodies_dir,
    )
    selected_ids = {
        str(row.get("id") or "")
        for row in ranked_missing[: max(0, int(max_bodies))]
        if str(row.get("id") or "")
    }
    enriched_by_id = {
        str(row.get("id") or ""): row for row in ranked_missing if str(row.get("id") or "")
    }

    investegate_cache: list[dict[str, Any]] | None = None
    if str(ticker or "").upper().endswith(".L"):
        investegate_cache = fetch_filings_investegate_company(
            ticker=ticker,
            company_name=company_name,
        )

    bodies_dir.mkdir(parents=True, exist_ok=True)
    downloaded = 0
    retries_used = 0
    failed = 0
    deadline_hit = False
    investegate_fallbacks = 0
    retry_log: list[dict[str, Any]] = []
    known_body_hashes = _filing_body_hashes_from_rows(filings, bodies_dir=bodies_dir)
    updated: list[dict[str, Any]] = []
    for row in filings:
        item = dict(row)
        row_id = str(item.get("id") or "")
        enriched = enriched_by_id.get(row_id)
        if enriched is not None:
            for key in ("period", "entity_type", "priority"):
                if enriched.get(key) is not None:
                    item[key] = enriched[key]
        if (
            downloaded < max_bodies
            and row_id in selected_ids
            and _is_ir_allowlist_row(item)
            and item.get("url")
            and not (skip_unfetchable and item.get("unfetchable"))
            and (not item.get("has_body") or _ir_allowlist_row_needs_body_refetch(item, bodies_dir))
        ):
            if deadline_reached(deadline_monotonic):
                deadline_hit = True
                updated.append(item)
                continue
            if _ir_allowlist_row_needs_body_refetch(item, bodies_dir):
                item.pop("unfetchable", None)
                item.pop("unfetchable_reason", None)
                item.pop("unfetchable_at", None)
            body = None
            fetch_source: str | None = None
            row_url = str(item.get("url") or "")
            row_id = str(item.get("id") or "")
            host_block = source_host_health.blocked_entry(row_url)
            for attempt in range(0 if host_block else max_retries + 1):
                if deadline_reached(deadline_monotonic):
                    deadline_hit = True
                    break
                body, fetch_source = _fetch_ir_allowlist_body(
                    item,
                    ticker=ticker,
                    company_name=company_name,
                    investegate_cache=investegate_cache,
                )
                if body:
                    if fetch_source == "investegate_html":
                        outcome = "fetched_investegate"
                    elif fetch_source and fetch_source.startswith("pdf"):
                        outcome = "fetched_pdf"
                    else:
                        outcome = "fetched"
                    retry_log.append(
                        {
                            "filing_id": row_id,
                            "url": row_url,
                            "attempt": attempt + 1,
                            "outcome": outcome,
                            "source": fetch_source,
                        }
                    )
                    logger.info(
                        "IR allowlist body fetched for %s (%s) on attempt %d via %s",
                        ticker,
                        row_id,
                        attempt + 1,
                        fetch_source,
                    )
                    break
                if attempt < max_retries:
                    retries_used += 1
                    retry_log.append(
                        {
                            "filing_id": row_id,
                            "url": row_url,
                            "attempt": attempt + 1,
                            "outcome": "retry",
                            "source": None,
                        }
                    )
                    logger.info(
                        "IR allowlist body fetch retry for %s (%s) attempt %d/%d",
                        ticker,
                        row_id,
                        attempt + 1,
                        max_retries + 1,
                    )
            if host_block:
                # Host-wide refusal: other sources carry the name; the row stays fetchable
                # so it is retried once the daily probe clears the host.
                retry_log.append(
                    {
                        "filing_id": row_id,
                        "url": row_url,
                        "attempt": 0,
                        "outcome": "host_blocked",
                        "source": host_block["key"],
                    }
                )
            elif not body and deadline_hit:
                retry_log.append(
                    {
                        "filing_id": row_id,
                        "url": row_url,
                        "attempt": attempt + 1,
                        "outcome": "deadline",
                        "source": None,
                    }
                )
            elif not body:
                retry_log.append(
                    {
                        "filing_id": row_id,
                        "url": row_url,
                        "attempt": max_retries + 1,
                        "outcome": "failed",
                        "source": None,
                    }
                )
                logger.warning(
                    "IR allowlist body fetch failed for %s (%s) after %d attempt(s)",
                    ticker,
                    row_id,
                    max_retries + 1,
                )
                failed += 1
                if mark_unfetchable_on_fail:
                    item["unfetchable"] = True
                    item["unfetchable_reason"] = "ir_allowlist_fetch_failed"
                    item["unfetchable_at"] = datetime.now(UTC).isoformat()
                    skipped_unfetchable += 1
            if body:
                content_hash, dup_reason = _reject_duplicate_filing_body_hash(
                    row_id,
                    body,
                    known_body_hashes,
                )
                if dup_reason:
                    logger.debug(
                        "IR allowlist body rejected for %s: %s",
                        row_id,
                        dup_reason,
                    )
                    body = None
                else:
                    filename = f"{item['id']}.txt"
                    path = bodies_dir / filename
                    path.write_text(body, encoding="utf-8")
                    item["has_body"] = True
                    item["body_path"] = str(path)
                    item["body_content_hash"] = content_hash
                    item = _apply_headline_period(item, body_snippet=body[:4000])
                    known_body_hashes[content_hash] = row_id
                    if fetch_source and fetch_source.startswith("pdf_"):
                        item["body_fetch_parser"] = fetch_source.removeprefix("pdf_")
                    if fetch_source == "investegate_html":
                        investegate_fallbacks += 1
                    downloaded += 1
        updated.append(item)

    updated, _extra_propagated = _propagate_bodies_across_shared_filing_ids(updated)
    after = sum(1 for row in updated if row.get("has_body"))
    payload["filings"] = updated
    payload["summary"] = summarize_filings(updated)
    payload["ir_refetched_at"] = datetime.now(UTC).isoformat()
    index_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return {
        "attempted": len(missing),
        "fetched": max(0, after - before),
        "failed": failed,
        "with_body_before": before,
        "with_body_after": after,
        "retries_used": retries_used,
        "retry_log": retry_log,
        "investegate_fallbacks": investegate_fallbacks,
        "skipped_unfetchable": skipped_unfetchable,
        "retry_cleared": retry_cleared,
        "pre_merge_migrated": pre_merge_migrated,
        "deadline_hit": deadline_hit,
        "merge": merge_meta,
        "mandatory": True,
        "note": "refetch_ir_allowlist_filing_bodies",
    }


_BRIDGE_HEADER_RE = re.compile(
    r"\b("
    r"net\s+cash\s+bridge|free\s+cash\s+flow\s+bridge|cash\s+flow\s+bridge|"
    r"adjusted\s+free\s+cash\s+flow"
    r")\b",
    re.IGNORECASE,
)
_CURRENCY_MILLIONS_RE = re.compile(
    r"£\s*(\d+(?:\.\d+)?)\s*m(?!illion)",
    re.IGNORECASE,
)
_SCRAMBLED_AMOUNT_RE = re.compile(r"\((\d+(?:\.\d+)?)\)|(?<![(\d.])(\d+(?:\.\d+)?)(?!\d)")
_MIDDLE_BRIDGE_LABELS = (
    "operating_cash_flow",
    "purchase_of_own_shares",
    "acquisitions",
    "sales_of_assets",
    "capex_infrastructure",
    "released_from_restricted_deposits",
    "tax",
    "dividends_paid",
    "interest_finance_lease",
)


def _parse_bridge_amount_millions(raw: str, *, negative: bool = False) -> float:
    value = float(raw)
    return -value if negative else value


def _currency_amounts_millions(section: str) -> list[float]:
    return [
        _parse_bridge_amount_millions(match.group(1))
        for match in _CURRENCY_MILLIONS_RE.finditer(section)
    ]


def _opening_closing_net_cash(section: str) -> tuple[float | None, float | None]:
    """Opening/closing £m markers near slide labels (avoids narrative £9 million noise)."""
    opening = closing = None
    open_match = re.search(r"Opening\s+Net\s+Cash", section, re.IGNORECASE)
    if open_match:
        window = section[open_match.start() : open_match.start() + 220]
        amounts = _currency_amounts_millions(window)
        opening = amounts[0] if amounts else None
    close_match = re.search(r"Closing\s+Net\s+Cash", section, re.IGNORECASE)
    if close_match:
        window = section[close_match.start() : close_match.start() + 320]
        amounts = _currency_amounts_millions(window)
        if len(amounts) >= 2:
            closing = amounts[-1]
        elif amounts:
            closing = amounts[0]
    if opening is None or closing is None:
        fallback = _currency_amounts_millions(section)
        if opening is None and fallback:
            opening = fallback[0]
        if closing is None and len(fallback) >= 2:
            closing = fallback[1]
    return opening, closing


def _preprocess_bridge_amount_blob(blob: str) -> str:
    """Fix common ME Group PDF glue (``0.438.7``) and footnote digits after ``£Xm``."""
    blob = re.sub(r"(\d\.\d)(\d{2}\.\d)", r"\1\n\2", blob)
    blob = re.sub(r"(\d\.\d)\((\d\.\d)\)", r"\1\n(\2)", blob)
    blob = re.sub(r"(£\s*\d+(?:\.\d+)?\s*m)\d", r"\1", blob, flags=re.IGNORECASE)
    return blob


def _bridge_labels_present(section: str) -> set[str]:
    labels: set[str] = set()
    if re.search(r"operating\s+cash\s*flow", section, re.IGNORECASE):
        labels.add("operating_cash_flow")
    if re.search(r"purchase\s+of\s+own\s+shares", section, re.IGNORECASE):
        labels.add("purchase_of_own_shares")
    if re.search(r"\bacquisitions\b", section, re.IGNORECASE):
        labels.add("acquisitions")
    if re.search(r"sales\s+of\s+assets", section, re.IGNORECASE):
        labels.add("sales_of_assets")
    if re.search(r"investment\s+in", section, re.IGNORECASE):
        labels.add("capex_infrastructure")
    if re.search(r"released\s+from\s+restricted", section, re.IGNORECASE):
        labels.add("released_from_restricted_deposits")
    if re.search(r"\btax\b", section, re.IGNORECASE):
        labels.add("tax")
    if re.search(r"dividends\s+paid", section, re.IGNORECASE):
        labels.add("dividends_paid")
    if re.search(r"interest,\s*finance", section, re.IGNORECASE):
        labels.add("interest_finance_lease")
    return labels


def _derive_closing_net_cash(opening: float, middle_lines: list[dict[str, Any]]) -> float:
    total = opening
    for row in middle_lines:
        total += float(row["amount_millions"])
    return total


def _extract_bridge_section(text: str) -> tuple[str, str] | None:
    """Return (bridge_type, section_text) when a cash-bridge slide block is found."""
    match = _BRIDGE_HEADER_RE.search(text)
    if not match:
        return None
    start = match.start()
    tail = text[start : start + 3500]
    # Stop at the next major narrative section after label/amount cluster.
    stop = re.search(
        r"\n(?:Continental Europe|North America|United Kingdom|Group overview|"
        r"Appendix|Notes to|ME Group International plc\d+\n£\d)",
        tail,
        re.IGNORECASE,
    )
    section = tail[: stop.start()] if stop else tail
    bridge_type = re.sub(r"\s+", "_", match.group(1).strip().lower())
    return bridge_type, section


def _middle_bridge_amounts(section: str) -> list[float]:
    closing_idx = re.search(r"closing\s+net\s+cash", section, re.IGNORECASE)
    if not closing_idx:
        return []
    amount_blob = section[closing_idx.end() :]
    # Drop explicit opening/closing currency markers; keep the scrambled numeric cluster.
    amount_blob = _preprocess_bridge_amount_blob(amount_blob)
    amount_blob = _CURRENCY_MILLIONS_RE.sub(" ", amount_blob)
    amounts: list[float] = []
    for match in _SCRAMBLED_AMOUNT_RE.finditer(amount_blob):
        raw = match.group(1) or match.group(2)
        negative = bool(match.group(1))
        try:
            value = _parse_bridge_amount_millions(raw, negative=negative)
        except ValueError:
            continue
        # Skip chart-axis ticks, footnote markers, and calendar years from slide headers.
        if abs(value) >= 1900 or abs(value) > 200:
            continue
        if value in {28.0, 29.0, 30.0, 31.0} and value == int(value):
            continue
        if value > 0 and value < 0.35:
            continue
        amounts.append(value)
    return amounts


def _map_middle_bridge_lines(
    amounts: list[float],
    *,
    section: str = "",
) -> list[dict[str, Any]]:
    """Heuristically map scrambled slide amounts onto bridge line labels."""
    if not amounts:
        return []

    present = _bridge_labels_present(section) if section else set()
    remaining = list(amounts)
    lines: list[dict[str, Any]] = []

    def _take(label: str, predicate, *, pick: str = "first") -> None:
        nonlocal remaining
        matches = [(idx, amount) for idx, amount in enumerate(remaining) if predicate(amount)]
        if not matches:
            return
        if pick == "min":
            idx, amount = min(matches, key=lambda row: row[1])
        elif pick == "max":
            idx, amount = max(matches, key=lambda row: row[1])
        else:
            idx, amount = matches[0]
        lines.append({"label": label, "amount_millions": amount})
        remaining.pop(idx)

    _take("operating_cash_flow", lambda value: 50 < value <= 200)
    if "operating_cash_flow" in present:
        _take("operating_cash_flow", lambda value: 30 <= value <= 55)
    _take("capex_infrastructure", lambda value: value <= -50)
    _take("dividends_paid", lambda value: -40 <= value <= -20, pick="min")
    if not any(row["label"] == "capex_infrastructure" for row in lines):
        _take("capex_infrastructure", lambda value: -45 <= value <= -25)
    if "acquisitions" in present or not present:
        _take("acquisitions", lambda value: -25 <= value <= -15)
    if "purchase_of_own_shares" in present:
        _take("purchase_of_own_shares", lambda value: -5 <= value <= -2)
    _take("interest_finance_lease", lambda value: -20 <= value <= -5, pick="min")
    if not any(row["label"] == "capex_infrastructure" for row in lines):
        _take("capex_infrastructure", lambda value: -10 <= value <= -3)
    _take("sales_of_assets", lambda value: 0 < value <= 2)
    if not any(row["label"] == "sales_of_assets" for row in lines):
        _take("sales_of_assets", lambda value: 0 < value <= 10)
    if "released_from_restricted_deposits" in present or not present:
        _take("released_from_restricted_deposits", lambda value: value == 1.0)
    _take("tax", lambda value: -5 <= value <= -1.5)
    if not any(row["label"] == "operating_cash_flow" for row in lines):
        _take("operating_cash_flow", lambda value: -20 <= value <= 29)

    known = {row["label"] for row in lines}
    label_cycle = [label for label in _MIDDLE_BRIDGE_LABELS if label not in known]
    if present:
        label_cycle = [label for label in label_cycle if label in present]
    for amount, label in zip(remaining, label_cycle, strict=False):
        lines.append({"label": label, "amount_millions": amount})
    return lines


def parse_ir_cash_bridge_slides(body_text: str) -> dict[str, Any] | None:
    """
    Parse IR presentation cash-bridge slides into structured bridge metrics.

    Handles PDF extraction noise where labels and amounts are interleaved
    (e.g. ME Group ``Net cash bridge`` deck).
    """
    if not body_text or not body_text.strip():
        return None
    extracted = _extract_bridge_section(body_text)
    if extracted is None:
        return None
    bridge_type, section = extracted
    opening, closing = _opening_closing_net_cash(section)
    middle_amounts = _middle_bridge_amounts(section)
    middle_lines = _map_middle_bridge_lines(middle_amounts, section=section)
    lines: list[dict[str, Any]] = []
    if opening is not None:
        lines.append({"label": "opening_net_cash", "amount_millions": opening})
    lines.extend(middle_lines)
    if opening is not None and middle_lines:
        derived_closing = _derive_closing_net_cash(opening, middle_lines)
        if closing is None or (opening == closing and abs(derived_closing - opening) > 0.75):
            closing = derived_closing
    if closing is not None:
        lines.append({"label": "closing_net_cash", "amount_millions": closing})
    if len(lines) < 2:
        return None

    by_label = {row["label"]: row["amount_millions"] for row in lines}
    derived: dict[str, Any] = {}
    operating = by_label.get("operating_cash_flow")
    capex = by_label.get("capex_infrastructure")
    if operating is not None and capex is not None:
        derived["operating_minus_capex_millions"] = operating + capex
    dividends = by_label.get("dividends_paid")
    if operating is not None and capex is not None and dividends is not None:
        derived["fcf_minus_dividends_millions"] = operating + capex + dividends

    confidence = "high" if opening is not None and closing is not None else "medium"
    return {
        "bridge_type": bridge_type,
        "currency": "GBP",
        "lines": lines,
        "derived": derived,
        "parse_confidence": confidence,
    }


_FCF_DIVISION_SECTION_RE = re.compile(
    r"(?:Appendix:\s*)?Cash flow by division",
    re.IGNORECASE,
)
_FCF_DIVISION_LABELS = (
    "open_access_other_rail",
    "dft_tocs",
    "first_bus",
    "group_items",
    "total",
)
_SEGMENT_REVENUE_HEADER_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bTotal Studios revenue\d*\b", re.IGNORECASE), "total_studios_revenue"),
    (re.compile(r"\bTotal M&E revenue\b", re.IGNORECASE), "total_me_revenue"),
    (re.compile(r"\bITV Studios revenue\d*\b", re.IGNORECASE), "itv_studios_revenue"),
    (re.compile(r"\bM&E revenue\b", re.IGNORECASE), "me_revenue"),
    (re.compile(r"\bSegmental core revenue\b", re.IGNORECASE), "segmental_core_revenue"),
    (re.compile(r"\bRevenue by (?:business )?segment\b", re.IGNORECASE), "revenue_by_segment"),
    (re.compile(r"\bSegment revenue\b", re.IGNORECASE), "segment_revenue"),
)
_SEGMENT_REVENUE_LINE_RE = re.compile(
    r"^\s*([A-Za-z][A-Za-z0-9 \.&'-]+?)\s+([\d,]+(?:\.\d+)?)\s+([\d,]+(?:\.\d+)?)\s*$"
)
_ITV_STUDIOS_SEGMENT_LINE_RE = re.compile(
    r"^\s*(Studios UK|Studios US|International|Global Partnerships)\s+"
    r"([\d,]+(?:\.\d+)?)\s+([\d,]+(?:\.\d+)?)\b",
    re.IGNORECASE | re.MULTILINE,
)
_GEOGRAPHIC_REGION_NAMES = (
    "Island of Ireland",
    "Great Britain",
    "Northern Europe",
    "Continental Europe",
    "North America",
    "United Kingdom",
    "Iberia",
    "GB",
    "MENA",
)


def _split_geographic_region_line(line: str) -> list[str]:
    remaining = line.strip()
    regions: list[str] = []
    ordered = sorted(_GEOGRAPHIC_REGION_NAMES, key=len, reverse=True)
    while remaining:
        matched = False
        for name in ordered:
            if remaining.lower().startswith(name.lower()):
                regions.append(name if name != "GB" else "GB")
                remaining = remaining[len(name) :].strip()
                matched = True
                break
        if not matched:
            break
    return regions


def _recent_percentage_block(lines: list[str], end_index: int, count: int) -> list[float] | None:
    values: list[float] = []
    for line in reversed(lines[max(0, end_index - 15) : end_index]):
        match = re.search(r"(\d+(?:\.\d+)?)\s*%", line)
        if match is None:
            break
        value = float(match.group(1))
        if 0 < value < 100:
            values.append(value)
    if len(values) < count:
        return None
    values.reverse()
    return values[:count]


def parse_ir_geographic_revenue_share(body_text: str) -> dict[str, Any] | None:
    """Parse geographic revenue share percentages from IR deck region slides."""
    if not body_text or not body_text.strip():
        return None

    best: tuple[list[str], list[float]] | None = None
    lines = body_text.splitlines()
    for index, line in enumerate(lines):
        regions = _split_geographic_region_line(line)
        if len(regions) < 3:
            continue
        share_values = _recent_percentage_block(lines, index, len(regions))
        if share_values is None:
            continue
        if best is None or len(regions) > len(best[0]):
            best = (regions, share_values)

    if best is None:
        return None
    regions, share_values = best
    segments = [
        {"segment": region, "group_revenue_pct": pct}
        for region, pct in zip(regions, share_values, strict=True)
    ]
    return {
        "split_type": "geographic_revenue_share",
        "currency": "GBP",
        "segments": segments,
        "parse_confidence": "medium",
    }


_MEGP_PRODUCT_MARKERS_RE = re.compile(r"\bPhoto\.ME\b.*\bWash\.ME\b", re.IGNORECASE | re.DOTALL)
_MEGP_GEO_SEGMENT_SECTION_RE = re.compile(
    r"analysis of performance by geographic segment",
    re.IGNORECASE,
)
_MEGP_GEO_PRODUCT_LINE_RE = re.compile(
    r"^(Photo\.ME|Wash\.ME)\s+([\d,]+)\s+([\d,]+)\s+([\d,]+)\s+(?:-\s+)?([\d,]+)\s*$",
    re.IGNORECASE | re.MULTILINE,
)
_MEGP_PRODUCT_SEGMENT_SECTION_RE = re.compile(
    r"results by product segment",
    re.IGNORECASE,
)
_MEGP_PRODUCT_VENDING_LINE_RE = re.compile(
    r"^Vending revenue\s+([\d,]+)\s+([\d,]+)\s+([\d,]+)\s+([\d,]+)",
    re.IGNORECASE | re.MULTILINE,
)
_MEGP_PRODUCT_EBITDA_LINE_RE = re.compile(
    r"^EBITDA\s+([\d,]+)\s+([\d,]+)\s+([\d,]+)\s+([\d,]+)",
    re.IGNORECASE | re.MULTILINE,
)
_MEGP_REPORTING_DATE_RE = re.compile(
    r"\b(3[01]\s+(?:April|October)\s+20\d{2})\b",
    re.IGNORECASE,
)
_MEGP_CORE_PHOTO_MARKER = "Integrated biometric photo identification"
_MEGP_CORE_WASH_MARKER = "Unattended 24/7 laundry"
_MEGP_CORE_VENDING_PAIR_RE = re.compile(
    r"£([\d.]+)m\s+£([\d.]+)m\s+VENDING REVENUE\s*1?",
    re.IGNORECASE,
)
_MEGP_CORE_EBITDA_BEFORE_LABEL_RE = re.compile(
    r"£([\d.]+)m\s+£([\d.]+)m\s+EBITDA\b",
    re.IGNORECASE,
)
_MEGP_CORE_EBITDA_AFTER_LABEL_RE = re.compile(
    r"\bEBITDA\b\s*[\n\r]+\s*£([\d.]+)m\s+£([\d.]+)m",
    re.IGNORECASE,
)
_MEGP_SITE_TYPE_TAG_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("airport", re.compile(r"\bairports?\b", re.IGNORECASE)),
    ("transport_hub", re.compile(r"transport hubs?", re.IGNORECASE)),
    ("retail", re.compile(r"\bretail\b", re.IGNORECASE)),
    ("supermarket", re.compile(r"\bsupermarkets?\b", re.IGNORECASE)),
    ("petrol_forecourt", re.compile(r"petrol forecourts?", re.IGNORECASE)),
    ("shopping_mall", re.compile(r"shopping malls?", re.IGNORECASE)),
)
_MEGP_PRODUCT_SEGMENT_NAMES = ("Photo.ME", "Wash.ME", "Print.ME", "Other vending")


def _megp_site_type_tags(body_text: str) -> list[str]:
    tags: list[str] = []
    for label, pattern in _MEGP_SITE_TYPE_TAG_PATTERNS:
        if pattern.search(body_text):
            tags.append(label)
    return tags


def _megp_split_meta(body_text: str, **extra: Any) -> dict[str, Any]:
    payload: dict[str, Any] = dict(extra)
    tags = _megp_site_type_tags(body_text)
    if tags:
        payload["site_type_tags"] = tags
    return payload


def parse_ir_megp_geographic_vending_revenue(body_text: str) -> dict[str, Any] | None:
    """Parse ME Group IFRS 8 geographic segment vending revenue (Photo.ME vs Wash.ME)."""
    if not body_text or not _MEGP_PRODUCT_MARKERS_RE.search(body_text):
        return None
    section_match = _MEGP_GEO_SEGMENT_SECTION_RE.search(body_text)
    if section_match is None:
        return None
    section = body_text[section_match.start() : section_match.start() + 3500]
    reporting_date = None
    date_match = _MEGP_REPORTING_DATE_RE.search(section[:400])
    if date_match:
        reporting_date = date_match.group(1)
    segments: list[dict[str, Any]] = []
    for row_match in _MEGP_GEO_PRODUCT_LINE_RE.finditer(section):
        segments.append(
            {
                "segment": row_match.group(1).strip(),
                "continental_europe_thousands": _parse_table_number(row_match.group(2)),
                "united_kingdom_ireland_thousands": _parse_table_number(row_match.group(3)),
                "asia_pacific_thousands": _parse_table_number(row_match.group(4)),
                "total_thousands": _parse_table_number(row_match.group(5)),
            }
        )
    if len(segments) < 2:
        return None
    return _megp_split_meta(
        body_text,
        split_type="megp_geographic_vending_revenue",
        currency="GBP",
        unit="thousands",
        reporting_date=reporting_date,
        segments=segments,
        parse_confidence="high",
    )


def parse_ir_megp_product_vending_ebitda(body_text: str) -> dict[str, Any] | None:
    """Parse ME Group product-segment vending revenue and EBITDA (£'000 tables)."""
    if not body_text or not _MEGP_PRODUCT_MARKERS_RE.search(body_text):
        return None
    section_match = _MEGP_PRODUCT_SEGMENT_SECTION_RE.search(body_text)
    if section_match is None:
        return None
    section = body_text[section_match.start() : section_match.start() + 2500]
    reporting_date = None
    date_match = _MEGP_REPORTING_DATE_RE.search(section[:250])
    if date_match:
        reporting_date = date_match.group(1)
    vending_match = _MEGP_PRODUCT_VENDING_LINE_RE.search(section)
    ebitda_match = _MEGP_PRODUCT_EBITDA_LINE_RE.search(section)
    if vending_match is None or ebitda_match is None:
        return None
    segments: list[dict[str, Any]] = []
    for index, name in enumerate(_MEGP_PRODUCT_SEGMENT_NAMES):
        revenue = _parse_table_number(vending_match.group(index + 1))
        ebitda = _parse_table_number(ebitda_match.group(index + 1))
        if revenue is None or ebitda is None:
            continue
        segments.append(
            {
                "segment": name,
                "vending_revenue_thousands": revenue,
                "ebitda_thousands": ebitda,
            }
        )
    if len(segments) < 2:
        return None
    return _megp_split_meta(
        body_text,
        split_type="megp_product_vending_ebitda",
        currency="GBP",
        unit="thousands",
        reporting_date=reporting_date,
        segments=segments,
        parse_confidence="high",
    )


def parse_ir_megp_presentation_fy_product_mix(body_text: str) -> dict[str, Any] | None:
    """Parse ME Group FY results deck evolution slides (vending revenue + EBITDA by product)."""
    if not body_text or not _MEGP_PRODUCT_MARKERS_RE.search(body_text):
        return None
    vend_anchor = re.search(r"FY 2025 TOTAL VENDING REVENUE1", body_text, re.IGNORECASE)
    ebitda_anchor = re.search(r"FY 2025 GROUP EBITDA", body_text, re.IGNORECASE)
    if vend_anchor is None or ebitda_anchor is None:
        return None

    def _evolution_amounts(anchor_start: int, *, limit: float) -> list[float]:
        window = body_text[max(0, anchor_start - 900) : anchor_start]
        evolutions = list(re.finditer(r"Evolution of business mix", window, re.IGNORECASE))
        if not evolutions:
            return []
        slide = window[evolutions[-1].start() :]
        return [float(value) for value in re.findall(r"£([\d.]+)m", slide) if float(value) < limit]

    vending_amounts = _evolution_amounts(vend_anchor.start(), limit=500)[:4]
    ebitda_values = _evolution_amounts(ebitda_anchor.start(), limit=100)
    ebitda_amounts = ebitda_values[-4:] if len(ebitda_values) >= 4 else []
    if len(vending_amounts) < 4 or len(ebitda_amounts) < 4:
        return None
    segments: list[dict[str, Any]] = []
    for index, name in enumerate(_MEGP_PRODUCT_SEGMENT_NAMES):
        segments.append(
            {
                "segment": name,
                "vending_revenue_millions": vending_amounts[index],
                "ebitda_millions": ebitda_amounts[index],
            }
        )
    return _megp_split_meta(
        body_text,
        split_type="megp_presentation_fy_product_mix",
        currency="GBP",
        unit="millions",
        fiscal_year=2025,
        segments=segments,
        parse_confidence="high",
    )


def _megp_core_business_metric_quartet(chunk: str) -> tuple[float, float, float, float] | None:
    vending = _MEGP_CORE_VENDING_PAIR_RE.search(chunk)
    if vending is None:
        return None
    tail = chunk[vending.end() : vending.end() + 900]
    ebitda_before = _MEGP_CORE_EBITDA_BEFORE_LABEL_RE.search(tail)
    if ebitda_before is not None:
        return (
            float(vending.group(1)),
            float(vending.group(2)),
            float(ebitda_before.group(1)),
            float(ebitda_before.group(2)),
        )
    ebitda_after = _MEGP_CORE_EBITDA_AFTER_LABEL_RE.search(tail)
    if ebitda_after is not None:
        return (
            float(vending.group(1)),
            float(vending.group(2)),
            float(ebitda_after.group(1)),
            float(ebitda_after.group(2)),
        )
    return None


def parse_ir_megp_presentation_h1_core_business(body_text: str) -> dict[str, Any] | None:
    """Parse ME Group H1 results deck Photo.ME / Wash.ME vending revenue and EBITDA pairs."""
    if not body_text or not _MEGP_PRODUCT_MARKERS_RE.search(body_text):
        return None
    if "Core Business Activity" not in body_text:
        return None
    segments: list[dict[str, Any]] = []
    for marker, segment_name in (
        (_MEGP_CORE_PHOTO_MARKER, "Photo.ME"),
        (_MEGP_CORE_WASH_MARKER, "Wash.ME"),
    ):
        start = body_text.find(marker)
        if start < 0:
            continue
        chunk = body_text[start : start + 3200]
        metrics = _megp_core_business_metric_quartet(chunk)
        if metrics is None:
            continue
        segments.append(
            {
                "segment": segment_name,
                "vending_revenue_prior_millions": metrics[0],
                "vending_revenue_current_millions": metrics[1],
                "ebitda_prior_millions": metrics[2],
                "ebitda_current_millions": metrics[3],
            }
        )
    if len(segments) < 2:
        return None
    return _megp_split_meta(
        body_text,
        split_type="megp_presentation_h1_core_business",
        currency="GBP",
        unit="millions",
        period_labels=["H1_2025", "H1_2026"],
        segments=segments,
        parse_confidence="high",
    )


_LEASE_MATURITY_SECTION_RE = re.compile(
    r"maturity profile of the Group.s financial liabilities",
    re.IGNORECASE,
)
_LEASES_MATURITY_ROW_RE = re.compile(
    r"^Leases\s+([\d,]+)\s+([\d,]+)\s+([\d,]+)\s+([\d,]+)\s+([\d,]+)\s+([\d,–\-]+)\s+([\d,]+)",
    re.MULTILINE | re.IGNORECASE,
)
_IFRS16_LIABILITY_TOTAL_RE = re.compile(
    r"£\s*([\d,.]+)\s*m(?:illion)?\s+of\s+IFRS\s*16\s+lease\s+liabilities",
    re.IGNORECASE | re.DOTALL,
)
_LEASE_MATURITY_BUCKETS = (
    "within_one_year",
    "year_2",
    "year_3",
    "year_4",
    "year_5",
    "over_5_years",
    "total",
)


def _parse_signed_bridge_amounts(blob: str) -> list[float]:
    amounts: list[float] = []
    for match in re.finditer(r"\((\d+(?:\.\d+)?)\)|(-?\d+(?:\.\d+)?)", blob):
        if match.group(1):
            amounts.append(-float(match.group(1)))
        else:
            amounts.append(float(match.group(2)))
    return amounts


def _parse_table_number(raw: str) -> float | None:
    cleaned = raw.strip().replace(",", "").replace("–", "").replace("-", "")
    if not cleaned:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def parse_ir_fcf_division_bridge(body_text: str) -> dict[str, Any] | None:
    """Parse divisional free-cash-flow bridge tables (e.g. FirstGroup appendix)."""
    if not body_text or not body_text.strip():
        return None
    match = _FCF_DIVISION_SECTION_RE.search(body_text)
    if match is None:
        return None
    # FY2026 decks place the division table before the slide title; include lookback.
    start = max(0, match.start() - 1800)
    section = body_text[start : match.start() + 2500]
    for line in section.splitlines():
        if not re.match(r"^\s*Free cash flow\b", line, re.IGNORECASE):
            continue
        tail = re.split(r"Free cash flow", line, maxsplit=1, flags=re.IGNORECASE)[-1]
        amounts = _parse_signed_bridge_amounts(tail)
        if len(amounts) < 5:
            continue
        period_amounts = amounts[:5]
        bridge_lines = [
            {"label": label, "amount_millions": amount}
            for label, amount in zip(_FCF_DIVISION_LABELS, period_amounts, strict=True)
        ]
        return {
            "bridge_type": "fcf_by_division",
            "currency": "GBP",
            "lines": bridge_lines,
            "derived": {"total_fcf_millions": period_amounts[-1]},
            "parse_confidence": "high",
        }
    return None


_FGP_STATUTORY_TO_ADJUSTED_SECTION_RE = re.compile(
    r"Appendix:\s*Reconciliation of Statutory to Adjusted cash flows|"
    r"Statutory Ring fenced cash\s+movements IFRS 16 Other movements Adjusted",
    re.IGNORECASE,
)
_FGP_STATUTORY_TO_ADJUSTED_ROW_RE = re.compile(
    r"^(Cash flow from operations|Free [Cc]ash [Ff]low)\s+(.+)$",
    re.MULTILINE,
)


def _parse_fgp_statutory_adjusted_five_column_row(tail: str) -> list[float] | None:
    """Parse FirstGroup appendix rows: Statutory … Adjusted (five numeric columns)."""
    amounts: list[float] = []
    remaining = tail.strip()
    while remaining and len(amounts) < 5:
        remaining = remaining.lstrip()
        if not remaining:
            break
        if remaining[0] in "-–":
            amounts.append(0.0)
            remaining = remaining[1:]
            continue
        match = re.match(r"\((\d+(?:\.\d+)?)\)|(-?\d+(?:\.\d+)?)", remaining)
        if match is None:
            break
        if match.group(1):
            amounts.append(-float(match.group(1)))
        else:
            amounts.append(float(match.group(2)))
        remaining = remaining[match.end() :]
    if len(amounts) < 5:
        return None
    return amounts[:5]


def parse_ir_statutory_to_adjusted_cash_flow_bridge(body_text: str) -> dict[str, Any] | None:
    """Parse FirstGroup statutory-to-adjusted cash-flow appendix (FY/H1 results decks)."""
    if not body_text or not body_text.strip():
        return None
    match = _FGP_STATUTORY_TO_ADJUSTED_SECTION_RE.search(body_text)
    if match is None:
        return None
    section = body_text[match.start() : match.start() + 2800]
    cfo_stat: float | None = None
    cfo_adj: float | None = None
    fcf_stat: float | None = None
    fcf_adj: float | None = None
    for row_match in _FGP_STATUTORY_TO_ADJUSTED_ROW_RE.finditer(section):
        label = row_match.group(1).strip().lower()
        columns = _parse_fgp_statutory_adjusted_five_column_row(row_match.group(2))
        if columns is None:
            continue
        statutory, adjusted = columns[0], columns[4]
        if label.startswith("cash flow from operations"):
            cfo_stat, cfo_adj = statutory, adjusted
        elif label.startswith("free cash flow"):
            fcf_stat, fcf_adj = statutory, adjusted
    if fcf_stat is None or fcf_adj is None:
        return None
    lines: list[dict[str, Any]] = []
    if cfo_stat is not None and cfo_adj is not None:
        lines.extend(
            [
                {"label": "cash_flow_from_operations_statutory", "amount_millions": cfo_stat},
                {"label": "cash_flow_from_operations_adjusted", "amount_millions": cfo_adj},
            ]
        )
    lines.extend(
        [
            {"label": "free_cash_flow_statutory", "amount_millions": fcf_stat},
            {"label": "free_cash_flow_adjusted", "amount_millions": fcf_adj},
        ]
    )
    return {
        "bridge_type": "statutory_to_adjusted_cash_flow",
        "currency": "GBP",
        "lines": lines,
        "derived": {
            "statutory_free_cash_flow_millions": fcf_stat,
            "adjusted_free_cash_flow_millions": fcf_adj,
            "total_fcf_millions": fcf_adj,
            "statutory_to_adjusted_fcf_delta_millions": fcf_adj - fcf_stat,
        },
        "parse_confidence": "high",
    }


_GRAFTON_FCF_TABLE_MARKER_RE = re.compile(
    r"Free Cash Flow[\s\n]+20\d{2}[\s\n]+£['\u2019]?m",
    re.IGNORECASE,
)
_GRAFTON_FCF_TABLE_END_RE = re.compile(
    r"Adjusted Return on Capital Employed",
    re.IGNORECASE,
)
_GRAFTON_FCF_ROW_LABELS: tuple[tuple[str, str], ...] = (
    (r"Cash generated from operations", "cash_generated_from_operations"),
    (r"Replacement capital expenditure", "replacement_capital_expenditure"),
    (r"Proceeds on sale of property, plant and equipment", "ppe_disposal_proceeds"),
    (
        r"Proceeds on sale of held for sale/investment properties",
        "investment_property_disposal_proceeds",
    ),
    (r"Interest received", "interest_received"),
    (r"Interest paid", "interest_paid"),
    (r"Payment of lease liabilities", "lease_liability_payments"),
    (r"Deferred acquisition consideration paid", "deferred_acquisition_consideration_paid"),
    (r"Income taxes paid", "income_taxes_paid"),
    (r"Free cash flow", "free_cash_flow"),
)
_MGNS_APPENDIX_CASH_FLOW_RE = re.compile(r"4\.\s*Cash flow\.", re.IGNORECASE)
_MGNS_APPENDIX_CASH_FLOW_END_RE = re.compile(r"5\.\s*Net cash\.", re.IGNORECASE)
_MGNS_CASH_FLOW_ROW_LABELS: tuple[tuple[str, str], ...] = (
    (r"Operating profit\s*[–-]\s*adjusted", "adjusted_operating_profit"),
    (r"Depreciation", "depreciation"),
    (r"Share option expense", "share_option_expense"),
    (r"Change in working capital", "change_in_working_capital"),
    (r"Net capital expenditure", "net_capital_expenditure"),
    (r"Operating cash flow", "operating_cash_flow"),
    (r"Income taxes paid", "income_taxes_paid"),
    (r"Net interest received", "net_interest_received"),
    (r"Free cash flow", "free_cash_flow"),
)
_IR_METRIC_DEFINITION_NAMES = (
    r"Free cash flow|Adjusted operating profit|Adjusted earnings|Adjusted EPS|"
    r"Adjusted net debt(?:/\(cash\))?|Adjusted revenue|Rail adjusted EBITDA|"
    r"Return on Capital Employed|Return on Invested Capital"
)
_MANAGEMENT_FCF_DEFINITION_RE = re.compile(
    rf"['\u2018\u2019]?({_IR_METRIC_DEFINITION_NAMES})"
    rf"['\u2018\u2019]?\s+is\s+"
    rf"(.+?)"
    rf"(?=\n\s*•|\n\s*['\u2018\u2019]?(?:Adjusted|Free |Commercial |Employee |Net |The Group|Return on |\Z))",
    re.IGNORECASE | re.DOTALL,
)
_APM_DASH_DEFINITION_RE = re.compile(
    rf"(?:^\s*•\s*)?['\u2018\u2019]?({_IR_METRIC_DEFINITION_NAMES})"
    rf"['\u2018\u2019]?\s+[–\-]\s+"
    rf"(.+?)"
    rf"(?=\n\s*(?:•\s*)?['\u2018\u2019]?(?:Adjusted|Free |Commercial |Employee |Net |The Group|Return on )|\Z)",
    re.IGNORECASE | re.DOTALL | re.MULTILINE,
)
_APM_GLOSSARY_SECTION_RE = re.compile(
    r"(?:alternative performance measures|glossary of alternative performance measures|"
    r"note\s+\d+\s+[–-]\s+alternative performance measures)",
    re.IGNORECASE,
)
_GRAFTON_FCF_DEFINITION_RE = re.compile(
    r"Free cash flow is\s+(.+?)(?=\n\s*•|\Z)",
    re.IGNORECASE | re.DOTALL,
)


def _normalize_ir_metric_definition(raw: str) -> str:
    return re.sub(r"\s+", " ", str(raw or "").strip())


def _metric_slug(raw: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", raw.lower()).strip("_")


def _merge_ir_metric_definitions(*groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep the longest definition per metric slug when multiple IR parsers overlap."""
    by_metric: dict[str, dict[str, Any]] = {}
    for group in groups:
        for item in group:
            metric = str(item.get("metric") or "")
            if not metric:
                continue
            existing = by_metric.get(metric)
            if existing is None or len(str(item.get("definition") or "")) > len(
                str(existing.get("definition") or "")
            ):
                by_metric[metric] = item
    return list(by_metric.values())


def _parse_ir_labeled_amount_pair_line(
    line: str,
    label_patterns: tuple[tuple[str, str], ...],
) -> dict[str, Any] | None:
    stripped = line.strip()
    if not stripped:
        return None
    for pattern, slug in label_patterns:
        match = re.match(rf"^{pattern}\s+(.+)$", stripped, re.IGNORECASE)
        if match is None:
            continue
        amounts = _parse_signed_bridge_amounts(match.group(1))
        if len(amounts) < 2:
            continue
        return {
            "label": slug,
            "amount_current": amounts[0],
            "amount_prior": amounts[1],
        }
    return None


def parse_ir_grafton_free_cash_flow_bridge(body_text: str) -> dict[str, Any] | None:
    """Parse Grafton-style appendix free-cash-flow reconciliation tables."""
    if not body_text or not body_text.strip():
        return None
    marker = _GRAFTON_FCF_TABLE_MARKER_RE.search(body_text)
    if marker is None:
        return None
    tail = body_text[marker.start() :]
    end = _GRAFTON_FCF_TABLE_END_RE.search(tail)
    section = tail[: end.start()] if end else tail[:2500]
    lines: list[dict[str, Any]] = []
    for raw_line in section.splitlines():
        parsed = _parse_ir_labeled_amount_pair_line(raw_line, _GRAFTON_FCF_ROW_LABELS)
        if parsed is None:
            continue
        lines.append(
            {
                "label": parsed["label"],
                "amount_millions": parsed["amount_current"],
                "prior_amount_millions": parsed["amount_prior"],
            }
        )
    if not lines:
        return None
    by_label = {row["label"]: row for row in lines}
    fcf_row = by_label.get("free_cash_flow")
    derived: dict[str, Any] = {}
    if fcf_row is not None:
        derived["free_cash_flow_current_millions"] = fcf_row["amount_millions"]
        derived["free_cash_flow_prior_millions"] = fcf_row.get("prior_amount_millions")
        derived["total_fcf_millions"] = fcf_row["amount_millions"]
    ocf = by_label.get("cash_generated_from_operations")
    capex = by_label.get("replacement_capital_expenditure")
    if ocf is not None and capex is not None:
        derived["operating_minus_replacement_capex_millions"] = (
            ocf["amount_millions"] + capex["amount_millions"]
        )
    return {
        "bridge_type": "management_free_cash_flow_bridge",
        "currency": "GBP",
        "lines": lines,
        "derived": derived,
        "parse_confidence": "high" if fcf_row is not None else "medium",
    }


def parse_ir_mgns_cash_flow_bridge(body_text: str) -> dict[str, Any] | None:
    """Parse Morgan Sindall appendix cash-flow tables (operating cash flow to FCF)."""
    if not body_text or not body_text.strip():
        return None
    start_match = _MGNS_APPENDIX_CASH_FLOW_RE.search(body_text)
    if start_match is None:
        return None
    tail = body_text[start_match.start() :]
    end_match = _MGNS_APPENDIX_CASH_FLOW_END_RE.search(tail)
    section = tail[: end_match.start()] if end_match else tail[:4000]
    lines: list[dict[str, Any]] = []
    for raw_line in section.splitlines():
        parsed = _parse_ir_labeled_amount_pair_line(raw_line, _MGNS_CASH_FLOW_ROW_LABELS)
        if parsed is None:
            continue
        lines.append(
            {
                "label": parsed["label"],
                "amount_millions": parsed["amount_current"],
                "prior_amount_millions": parsed["amount_prior"],
            }
        )
    if not lines:
        return None
    by_label = {row["label"]: row for row in lines}
    fcf_row = by_label.get("free_cash_flow")
    ocf_row = by_label.get("operating_cash_flow")
    derived: dict[str, Any] = {}
    if fcf_row is not None:
        derived["free_cash_flow_current_millions"] = fcf_row["amount_millions"]
        derived["free_cash_flow_prior_millions"] = fcf_row.get("prior_amount_millions")
        derived["total_fcf_millions"] = fcf_row["amount_millions"]
    if ocf_row is not None and fcf_row is not None:
        derived["operating_to_free_cash_flow_delta_millions"] = (
            fcf_row["amount_millions"] - ocf_row["amount_millions"]
        )
    return {
        "bridge_type": "management_cash_flow_bridge",
        "currency": "GBP",
        "lines": lines,
        "derived": derived,
        "parse_confidence": "high" if fcf_row is not None and ocf_row is not None else "medium",
    }


def parse_ir_management_fcf_definitions(body_text: str) -> list[dict[str, Any]]:
    """Extract issuer-defined FCF and adjacent KPI definitions from IR decks."""
    if not body_text or not body_text.strip():
        return []
    definitions: list[dict[str, Any]] = []
    seen: set[str] = set()
    for match in _MANAGEMENT_FCF_DEFINITION_RE.finditer(body_text):
        metric_raw = match.group(1).strip()
        metric = _metric_slug(metric_raw)
        definition = _normalize_ir_metric_definition(match.group(2))
        if not metric or not definition or metric in seen:
            continue
        seen.add(metric)
        definitions.append(
            {
                "metric": metric,
                "definition": definition,
                "parse_confidence": "high",
            }
        )
    grafton = _GRAFTON_FCF_DEFINITION_RE.search(body_text)
    if grafton and "free_cash_flow" not in seen:
        definition = _normalize_ir_metric_definition(grafton.group(1))
        definitions.append(
            {
                "metric": "free_cash_flow",
                "definition": definition,
                "parse_confidence": "high",
            }
        )
    return definitions


def parse_ir_apm_glossary_definitions(body_text: str) -> list[dict[str, Any]]:
    """Extract alternative performance measure glossary lines from annual reports and decks."""
    if not body_text or not body_text.strip():
        return []
    section = body_text
    anchor = _APM_GLOSSARY_SECTION_RE.search(body_text)
    if anchor is not None:
        section = body_text[anchor.start() : anchor.start() + 14000]
    definitions: list[dict[str, Any]] = []
    seen: set[str] = set()
    for match in _APM_DASH_DEFINITION_RE.finditer(section):
        metric_raw = match.group(1).strip()
        metric = _metric_slug(metric_raw)
        definition = _normalize_ir_metric_definition(match.group(2))
        if not metric or not definition or metric in seen:
            continue
        seen.add(metric)
        definitions.append(
            {
                "metric": metric,
                "definition": definition,
                "parse_confidence": "high",
                "definition_source": "apm_glossary",
            }
        )
    return definitions


def _find_segment_revenue_anchor(body_text: str) -> tuple[int, str] | None:
    """Prefer issuer segment totals over footnote 'segment revenue' mentions."""
    best: tuple[int, str] | None = None
    for pattern, split_type in _SEGMENT_REVENUE_HEADER_PATTERNS:
        match = pattern.search(body_text)
        if match is None:
            continue
        if best is None or match.start() < best[0]:
            best = (match.start(), split_type)
    return best


def _parse_itv_studios_segment_block(body_text: str, anchor: int) -> list[dict[str, Any]]:
    """Parse ITV Studios UK/US/International/Global Partnerships revenue pairs."""
    window = body_text[max(0, anchor - 900) : anchor + 200]
    segments: list[dict[str, Any]] = []
    for row_match in _ITV_STUDIOS_SEGMENT_LINE_RE.finditer(window):
        current = _parse_table_number(row_match.group(2))
        prior = _parse_table_number(row_match.group(3))
        if current is None or prior is None:
            continue
        segments.append(
            {
                "segment": row_match.group(1).strip(),
                "revenue_current": current,
                "revenue_prior": prior,
            }
        )
    return segments


def parse_ir_segment_revenue_splits(body_text: str) -> dict[str, Any] | None:
    """Parse segment revenue split tables from IR presentation PDF extracts."""
    if not body_text or not body_text.strip():
        return None
    anchor = _find_segment_revenue_anchor(body_text)
    if anchor is None:
        return None
    start, split_type = anchor
    section = body_text[start : start + 900]
    currency = "USD" if "$" in section[:250] else "GBP"
    segments = _parse_itv_studios_segment_block(body_text, start)
    if len(segments) < 2:
        segments = []
        for line in section.splitlines()[1:]:
            if re.match(r"^\s*Total\b", line, re.IGNORECASE):
                break
            row_match = _SEGMENT_REVENUE_LINE_RE.match(line)
            if row_match is None:
                continue
            name = row_match.group(1).strip()
            if name.lower() in {"total", "group", "notes"}:
                continue
            current = _parse_table_number(row_match.group(2))
            prior = _parse_table_number(row_match.group(3))
            if current is None or prior is None:
                continue
            segments.append(
                {
                    "segment": name,
                    "revenue_current": current,
                    "revenue_prior": prior,
                }
            )
            if len(segments) >= 8:
                break
    if len(segments) < 2:
        return None
    return {
        "split_type": split_type,
        "currency": currency,
        "segments": segments,
        "parse_confidence": "high" if len(segments) >= 3 else "medium",
    }


def parse_ir_ifrs16_lease_maturity(body_text: str) -> dict[str, Any] | None:
    """Parse IFRS 16 lease maturity tables or headline lease liability totals."""
    if not body_text or not body_text.strip():
        return None

    section_match = _LEASE_MATURITY_SECTION_RE.search(body_text)
    if section_match is not None:
        section = body_text[section_match.start() : section_match.start() + 2500]
        date_markers = list(re.finditer(r"At\s+31\s+\w+\s+\d{4}", section, flags=re.IGNORECASE))
        search_from = date_markers[-1].start() if date_markers else 0
        leases_match = _LEASES_MATURITY_ROW_RE.search(section[search_from:])
        if leases_match is not None:
            values = [_parse_table_number(raw) for raw in leases_match.groups()]
            if all(value is not None for value in values):
                rows = [
                    {"bucket": bucket, "amount_thousands": value}
                    for bucket, value in zip(_LEASE_MATURITY_BUCKETS, values, strict=True)
                ]
                reporting_date = date_markers[-1].group(0) if date_markers else None
                return {
                    "table_type": "ifrs16_lease_maturity",
                    "currency": "GBP",
                    "unit": "thousands",
                    "reporting_date": reporting_date,
                    "buckets": rows,
                    "parse_confidence": "high",
                }

    total_match = _IFRS16_LIABILITY_TOTAL_RE.search(body_text)
    if total_match is not None:
        total = _parse_table_number(total_match.group(1))
        if total is not None:
            return {
                "table_type": "ifrs16_lease_liability_total",
                "currency": "GBP",
                "unit": "millions",
                "total_lease_liabilities": total,
                "parse_confidence": "medium",
            }
    return None


_OCF_HIGHLIGHT_SECTION_RE = re.compile(
    r"Cash flow,\s*capex,\s*and balance sheet",
    re.IGNORECASE,
)
_OCF_HIGHLIGHT_PAIR_RE = re.compile(
    r"Operating cash flow\s+([\d,]+)\s+([\d,]+)",
    re.IGNORECASE,
)
_OCF_ACTIVITIES_HIGHLIGHTS_RE = re.compile(
    r"Cashflow from operating activities\s+([\d,]+)\s+([\d,]+)",
    re.IGNORECASE,
)
_OCF_PROSE_MILLIONS_RE = re.compile(
    r"(?:The Group generated )?operating cash flow of \$?\s*([\d,]+(?:\.\d+)?)\s*million\s*"
    r"\(\s*2024:\s*\$?\s*([\d,]+(?:\.\d+)?)\s*million\)",
    re.IGNORECASE,
)
_OCF_ACTIVITIES_PROSE_RE = re.compile(
    r"Cashflow from operating activities of \$?\s*([\d,]+(?:\.\d+)?)\s*million\s*"
    r"\(\s*2024:\s*\$?\s*([\d,]+(?:\.\d+)?)\s*million\)",
    re.IGNORECASE,
)
_SEGMENT_MARGIN_BLOCK_RE = re.compile(
    r"Core\s+operating\s+margin\s+((?:\d+(?:\.\d+)?%\s*){3,8})",
    re.IGNORECASE | re.DOTALL,
)
_INTERIM_SEGMENT_SLIDE_RE = re.compile(
    r"Three high quality businesses|Core\s+Op\s*\nProfit\s*\nCore\s*\nRevenue",
    re.IGNORECASE,
)
_INTERIM_PERIOD_MARKER_RE = re.compile(r"\b1H24\s+1H25\b", re.IGNORECASE)
_INTERIM_NUMBER_PAIR_RE = re.compile(r"^\s*([\d,]+)\s+([\d,]+)\s*$")
_HIKMA_SEGMENT_NAMES = ("Injectables", "Branded", "Hikma Rx")


_PROFIT_TO_CASH_SECTION_RE = re.compile(
    r"Profit to Cash Conversion and Free Cash Flow",
    re.IGNORECASE,
)
_ADJUSTED_CASH_FLOW_BRIDGE_RE = re.compile(
    r"Adjusted cash flow\s+(\d+(?:\.\d+)?)\s+(\d+(?:\.\d+)?)\s+"
    r"Net cash interest paid[^\n]*\(\s*(\d+(?:\.\d+)?)\)[^\n]*\(\s*(\d+(?:\.\d+)?)\)\s+"
    r"Adjusted cash tax[^\n]*\(\s*(\d+(?:\.\d+)?)\)[^\n]*\(\s*(\d+(?:\.\d+)?)\)\s+"
    r"Pension funding[^\n]*\(\s*(\d+(?:\.\d+)?)\)[^\n]*\(\s*(\d+(?:\.\d+)?)\)\s+"
    r"Free cash flow\s+(\d+(?:\.\d+)?)\s+(\d+(?:\.\d+)?)",
    re.IGNORECASE | re.DOTALL,
)


def parse_ir_adjusted_cash_flow_bridge(body_text: str) -> dict[str, Any] | None:
    """Parse ITV-style profit-to-cash / adjusted FCF bridge slides (FY/HY results decks)."""
    if not body_text or not _PROFIT_TO_CASH_SECTION_RE.search(body_text):
        return None
    match = _ADJUSTED_CASH_FLOW_BRIDGE_RE.search(body_text)
    if match is None:
        return None
    groups = [float(value) for value in match.groups()]
    (
        adj_cf_current,
        adj_cf_prior,
        interest_current,
        interest_prior,
        tax_current,
        tax_prior,
        pension_current,
        pension_prior,
        fcf_current,
        fcf_prior,
    ) = groups
    lines = [
        {"label": "adjusted_cash_flow_current", "amount_millions": adj_cf_current},
        {"label": "adjusted_cash_flow_prior", "amount_millions": adj_cf_prior},
        {
            "label": "net_cash_interest_paid_current",
            "amount_millions": -interest_current,
        },
        {"label": "net_cash_interest_paid_prior", "amount_millions": -interest_prior},
        {"label": "adjusted_cash_tax_current", "amount_millions": -tax_current},
        {"label": "adjusted_cash_tax_prior", "amount_millions": -tax_prior},
        {"label": "pension_funding_current", "amount_millions": -pension_current},
        {"label": "pension_funding_prior", "amount_millions": -pension_prior},
        {"label": "free_cash_flow_current", "amount_millions": fcf_current},
        {"label": "free_cash_flow_prior", "amount_millions": fcf_prior},
    ]
    return {
        "bridge_type": "adjusted_cash_flow_bridge",
        "currency": "GBP",
        "lines": lines,
        "derived": {
            "free_cash_flow_change_millions": fcf_current - fcf_prior,
            "adjusted_cash_flow_change_millions": adj_cf_current - adj_cf_prior,
        },
        "parse_confidence": "high",
    }


_PROFIT_TO_CASH_OPERATING_TABLE_RE = re.compile(
    r"Adjusted EBITA\s+(\d+(?:\.\d+)?)\s+(\d+(?:\.\d+)?)\s+"
    r"Working capital movement[^\n]*\(\s*(\d+(?:\.\d+)?)\)[^\n]*\(\s*(\d+(?:\.\d+)?)\)\s+"
    r"(?:Adjustment for production tax credits\s+(\d+(?:\.\d+)?)\s+(\d+(?:\.\d+)?)\s+)?"
    r"Depreciation\s+(\d+(?:\.\d+)?)\s+(\d+(?:\.\d+)?)\s+"
    r"Share-based compensation\s+(\d+(?:\.\d+)?)\s+(\d+(?:\.\d+)?)\s+"
    r"Acquisition of property[^\n]+\(\s*(\d+(?:\.\d+)?)\)[^\n]*\(\s*(\d+(?:\.\d+)?)\)\s+"
    r"Lease liability payments[^\n]+\(\s*(\d+(?:\.\d+)?)\)[^\n]*\(\s*(\d+(?:\.\d+)?)\)\s+"
    r"Adjusted cash flow\s+(\d+(?:\.\d+)?)\s+(\d+(?:\.\d+)?)",
    re.IGNORECASE | re.DOTALL,
)
_PROFIT_TO_CASH_RATIO_INLINE_RE = re.compile(
    r"Profit to cash ratio\s+(\d+(?:\.\d+)?)\s*%\s+(\d+(?:\.\d+)?)\s*%",
    re.IGNORECASE,
)
_ORDINARY_DIVIDEND_POLICY_RE = re.compile(
    r"ordinary dividend of\s+([\d.]+)\s*p(?:er share)?",
    re.IGNORECASE,
)
_INTERIM_DIVIDEND_POLICY_RE = re.compile(
    r"interim dividend of\s+([\d.]+)\s*p(?:er share)?",
    re.IGNORECASE,
)
_INTERIM_DIVIDEND_PER_SHARE_TABLE_RE = re.compile(
    r"INTERIM\s+DIVIDEND\s+PER\s+SHARE[\s\S]{0,400}?H1\s+2026[\s\S]{0,120}?([\d.]+)\s*p",
    re.IGNORECASE,
)
_INTERIM_DIVIDEND_CASH_RE = re.compile(
    r"Interim dividend will return\s+£?\s*([\d,]+(?:\.\d+)?)\s*m(?:illion)?",
    re.IGNORECASE,
)
_PROPOSED_DIVIDEND_CASH_RE = re.compile(
    r"c\.?\s*£?\s*([\d,]+)\s*m(?:illion)?",
    re.IGNORECASE,
)
_FINAL_DIVIDEND_PROPOSED_RE = re.compile(
    r"final dividend of\s+([\d.]+)\s*p",
    re.IGNORECASE,
)
_PROPOSED_FINAL_DIVIDEND_RE = re.compile(
    r"proposed a final dividend of\s+([\d.]+)\s*p",
    re.IGNORECASE,
)
_FULL_YEAR_DIVIDEND_RE = re.compile(
    r"Full year dividend of\s+([\d.]+)\s*p",
    re.IGNORECASE,
)
_TOTAL_DIVIDEND_PER_SHARE_RE = re.compile(
    r"Total dividend per share\s+([\d.]+)\s*p\s+([\d.]+)\s*p",
    re.IGNORECASE,
)
_DIVIDEND_COVER_RANGE_RE = re.compile(
    r"dividend cover is expected to be in the range of\s+([\d.]+)x\s*-\s*([\d.]+)x",
    re.IGNORECASE,
)
_FINANCIAL_HIGHLIGHTS_ORDINARY_DIVIDEND_RE = re.compile(
    r"Ordinary dividend\s+([\d.]+)\s*p\s+([\d.]+)\s*p",
    re.IGNORECASE,
)
_FINAL_DIVIDEND_CENTS_RE = re.compile(
    r"(?:recommending )?(?:a )?final dividend of\s+([\d.]+)\s+cents per share",
    re.IGNORECASE,
)
_PROPOSED_FINAL_DIVIDEND_CENTS_RE = re.compile(
    r"proposed final dividend for the year ended[^.]{0,40}?is\s+([\d.]+)\s+cents",
    re.IGNORECASE,
)
_TOTAL_DIVIDEND_FULL_YEAR_CENTS_RE = re.compile(
    r"total dividend for the full year to\s+([\d.]+)\s+cents per share\s*"
    r"\(\s*2024:\s*([\d.]+)\s+cents per share\)",
    re.IGNORECASE,
)
_TOTAL_DIVIDEND_PER_SHARE_CENTS_TABLE_RE = re.compile(
    r"Total dividend per share\s*\(cents\)\s+([\d.]+)\s+([\d.]+)",
    re.IGNORECASE,
)
_TOTAL_DIVIDEND_CENTS_HEADLINE_RE = re.compile(
    r"Total dividend of\s+([\d.]+)\s+cents per share",
    re.IGNORECASE,
)
_INTERIM_DIVIDEND_CENTS_RE = re.compile(
    r"interim dividend of\s+([\d.]+)\s+cents(?: per share)?",
    re.IGNORECASE,
)
_INTERIM_DIVIDEND_DURING_YEAR_CENTS_RE = re.compile(
    r"Interim dividend during the year[^.]{0,80}?of\s+([\d.]+)\s+cents\s*"
    r"\(\s*31 December 2024:\s*([\d.]+)\s+cents\)",
    re.IGNORECASE,
)


def parse_ir_profit_to_cash_bridge(body_text: str) -> dict[str, Any] | None:
    """Parse ITV-style profit-to-cash operating bridge and optional FCF walk."""
    if not body_text or not _PROFIT_TO_CASH_SECTION_RE.search(body_text):
        return None
    match = _PROFIT_TO_CASH_OPERATING_TABLE_RE.search(body_text)
    if match is None:
        return None
    values = [float(value) for value in match.groups() if value is not None]
    if len(values) == 16:
        (
            ebita_current,
            ebita_prior,
            wc_current,
            wc_prior,
            _tax_credit_current,
            _tax_credit_prior,
            depreciation_current,
            depreciation_prior,
            sbc_current,
            sbc_prior,
            capex_current,
            capex_prior,
            lease_current,
            lease_prior,
            adj_cf_current,
            adj_cf_prior,
        ) = values
    elif len(values) == 14:
        (
            ebita_current,
            ebita_prior,
            wc_current,
            wc_prior,
            depreciation_current,
            depreciation_prior,
            sbc_current,
            sbc_prior,
            capex_current,
            capex_prior,
            lease_current,
            lease_prior,
            adj_cf_current,
            adj_cf_prior,
        ) = values
    else:
        return None
    lines: list[dict[str, Any]] = [
        {"label": "adjusted_ebita_current", "amount_millions": ebita_current},
        {"label": "adjusted_ebita_prior", "amount_millions": ebita_prior},
        {"label": "working_capital_movement_current", "amount_millions": -wc_current},
        {"label": "working_capital_movement_prior", "amount_millions": -wc_prior},
        {"label": "depreciation_current", "amount_millions": depreciation_current},
        {"label": "depreciation_prior", "amount_millions": depreciation_prior},
        {"label": "share_based_compensation_current", "amount_millions": sbc_current},
        {"label": "share_based_compensation_prior", "amount_millions": sbc_prior},
        {"label": "capex_current", "amount_millions": -capex_current},
        {"label": "capex_prior", "amount_millions": -capex_prior},
        {"label": "lease_payments_current", "amount_millions": -lease_current},
        {"label": "lease_payments_prior", "amount_millions": -lease_prior},
        {"label": "adjusted_cash_flow_current", "amount_millions": adj_cf_current},
        {"label": "adjusted_cash_flow_prior", "amount_millions": adj_cf_prior},
    ]
    derived: dict[str, Any] = {
        "adjusted_cash_flow_change_millions": adj_cf_current - adj_cf_prior,
    }
    ratio_match = _PROFIT_TO_CASH_RATIO_INLINE_RE.search(
        body_text[match.start() : match.end() + 400]
    )
    if ratio_match:
        derived["profit_to_cash_ratio_current_pct"] = float(ratio_match.group(1))
        derived["profit_to_cash_ratio_prior_pct"] = float(ratio_match.group(2))

    fcf_tail = parse_ir_adjusted_cash_flow_bridge(body_text)
    confidence = "medium"
    if fcf_tail is not None:
        confidence = "high"
        for row in fcf_tail.get("lines") or []:
            if str(row.get("label", "")).startswith("free_cash_flow"):
                lines.append(row)
        derived.update(fcf_tail.get("derived") or {})
    return {
        "bridge_type": "profit_to_cash_bridge",
        "currency": "GBP",
        "lines": lines,
        "derived": derived,
        "parse_confidence": confidence,
    }


def parse_ir_dividend_policy(body_text: str) -> dict[str, Any] | None:
    """Extract proposed ordinary/final dividend policy lines from IR results decks."""
    if not body_text or not body_text.strip():
        return None
    policy: dict[str, Any] = {"currency": "GBP", "parse_confidence": "medium"}
    # FY combined press releases (e.g. HIK.L) place dividend policy after financial statements.
    window = body_text[: min(len(body_text), 120_000)]
    for match in _ORDINARY_DIVIDEND_POLICY_RE.finditer(window):
        policy["ordinary_dividend_pence"] = float(match.group(1))
        tail = window[match.start() : match.end() + 120]
        cash_match = _PROPOSED_DIVIDEND_CASH_RE.search(tail)
        if cash_match:
            policy["proposed_cash_millions"] = _parse_table_number(cash_match.group(1))
        break
    interim_match = _INTERIM_DIVIDEND_POLICY_RE.search(window)
    if interim_match:
        policy["interim_dividend_pence"] = float(interim_match.group(1))
        tail = window[interim_match.start() : interim_match.end() + 160]
        cash_match = _PROPOSED_DIVIDEND_CASH_RE.search(tail)
        if cash_match:
            policy["interim_cash_millions"] = _parse_table_number(cash_match.group(1))
    if "interim_dividend_pence" not in policy:
        table_match = _INTERIM_DIVIDEND_PER_SHARE_TABLE_RE.search(window)
        if table_match:
            policy["interim_dividend_pence"] = float(table_match.group(1))
    interim_cash = _INTERIM_DIVIDEND_CASH_RE.search(window)
    if interim_cash and "interim_cash_millions" not in policy:
        policy["interim_cash_millions"] = _parse_table_number(interim_cash.group(1))
    final_match = _FINAL_DIVIDEND_PROPOSED_RE.search(window)
    if final_match:
        policy["final_dividend_pence"] = float(final_match.group(1))
    proposed_final = _PROPOSED_FINAL_DIVIDEND_RE.search(window)
    if proposed_final:
        policy["final_dividend_pence"] = float(proposed_final.group(1))
    full_year = _FULL_YEAR_DIVIDEND_RE.search(window)
    if full_year:
        policy["full_year_dividend_pence"] = float(full_year.group(1))
    total_dps = _TOTAL_DIVIDEND_PER_SHARE_RE.search(window)
    if total_dps:
        policy["total_dividend_pence"] = float(total_dps.group(1))
        policy["prior_total_dividend_pence"] = float(total_dps.group(2))
    cover_range = _DIVIDEND_COVER_RANGE_RE.search(window)
    if cover_range:
        policy["dividend_cover_min"] = float(cover_range.group(1))
        policy["dividend_cover_max"] = float(cover_range.group(2))
    highlights = _FINANCIAL_HIGHLIGHTS_ORDINARY_DIVIDEND_RE.search(window)
    if highlights and "ordinary_dividend_pence" not in policy:
        policy["ordinary_dividend_pence"] = float(highlights.group(1))
        policy["prior_ordinary_dividend_pence"] = float(highlights.group(2))
    final_cents = _FINAL_DIVIDEND_CENTS_RE.search(window)
    if final_cents:
        policy["currency"] = "USD"
        policy["final_dividend_cents"] = float(final_cents.group(1))
    proposed_final_cents = _PROPOSED_FINAL_DIVIDEND_CENTS_RE.search(window)
    if proposed_final_cents and "final_dividend_cents" not in policy:
        policy["currency"] = "USD"
        policy["final_dividend_cents"] = float(proposed_final_cents.group(1))
    total_fy_cents = _TOTAL_DIVIDEND_FULL_YEAR_CENTS_RE.search(window)
    if total_fy_cents:
        policy["currency"] = "USD"
        policy["full_year_dividend_cents"] = float(total_fy_cents.group(1))
        policy["prior_full_year_dividend_cents"] = float(total_fy_cents.group(2))
    total_table_cents = _TOTAL_DIVIDEND_PER_SHARE_CENTS_TABLE_RE.search(window)
    if total_table_cents and "full_year_dividend_cents" not in policy:
        policy["currency"] = "USD"
        policy["full_year_dividend_cents"] = float(total_table_cents.group(1))
        policy["prior_full_year_dividend_cents"] = float(total_table_cents.group(2))
    total_headline_cents = _TOTAL_DIVIDEND_CENTS_HEADLINE_RE.search(window)
    if total_headline_cents and "full_year_dividend_cents" not in policy:
        policy["currency"] = "USD"
        policy["full_year_dividend_cents"] = float(total_headline_cents.group(1))
    interim_cents = _INTERIM_DIVIDEND_CENTS_RE.search(window)
    if interim_cents:
        policy["currency"] = "USD"
        policy["interim_dividend_cents"] = float(interim_cents.group(1))
    interim_year_cents = _INTERIM_DIVIDEND_DURING_YEAR_CENTS_RE.search(window)
    if interim_year_cents:
        policy["currency"] = "USD"
        policy["interim_dividend_cents"] = float(interim_year_cents.group(1))
        policy["prior_interim_dividend_cents"] = float(interim_year_cents.group(2))
    if (
        "ordinary_dividend_pence" not in policy
        and "final_dividend_pence" not in policy
        and "full_year_dividend_pence" not in policy
        and "total_dividend_pence" not in policy
        and "dividend_cover_min" not in policy
        and "interim_dividend_pence" not in policy
        and "full_year_dividend_cents" not in policy
        and "final_dividend_cents" not in policy
        and "interim_dividend_cents" not in policy
    ):
        return None
    if policy.get("proposed_cash_millions") and policy.get("ordinary_dividend_pence"):
        policy["parse_confidence"] = "high"
    elif policy.get("interim_cash_millions") and policy.get("interim_dividend_pence"):
        policy["parse_confidence"] = "high"
    elif policy.get("total_dividend_pence") or policy.get("full_year_dividend_pence"):
        policy["parse_confidence"] = "high"
    elif policy.get("full_year_dividend_cents") and policy.get("final_dividend_cents"):
        policy["parse_confidence"] = "high"
    elif policy.get("full_year_dividend_cents"):
        policy["parse_confidence"] = "high"
    return policy


_STATUTORY_INTERIM_FCF_RE = re.compile(
    r"free cash flow of £(\d+(?:\.\d+)?)\s*million\s*\([^)]*:\s*£(\d+(?:\.\d+)?)\s*million\)",
    re.IGNORECASE | re.DOTALL,
)
_STATUTORY_INTERIM_ADJ_EPS_RE = re.compile(
    r"Adjusted EPS for the period was\s+([\d.]+)p\s*\([^)]*:\s*([\d.]+)p\)",
    re.IGNORECASE,
)
_STATUTORY_INTERIM_STAT_EPS_RE = re.compile(
    r"Statutory EPS increased from\s+([\d.]+)p to\s+([\d.]+)p",
    re.IGNORECASE,
)
_STATUTORY_INTERIM_PROFIT_TO_CASH_RE = re.compile(
    r"profit to cash conversion on a 12-month rolling basis was\s+(\d+(?:\.\d+)?)%"
    r"\s*\([^)]*:\s*(\d+(?:\.\d+)?)%\)",
    re.IGNORECASE | re.DOTALL,
)
_TRADING_UPDATE_TOTAL_AD_REVENUE_RE = re.compile(
    r"Total advertising revenue\s+([\d,]+)\s+([\d,]+)\s*\(([-\d]+)\)",
    re.IGNORECASE,
)
_DISPOSAL_RNS_CONSIDERATION_RE = re.compile(
    r"(?:up to )?£([\d.]+)\s*b(?:illion|n)?\s+(?:of )?(?:total )?consideration",
    re.IGNORECASE,
)
_CH_YEAR_IN_NUMBERS_HEADING_RE = re.compile(r"(20\d{2})\s+in\s+numbers\b", re.IGNORECASE)
_CH_YEAR_IN_NUMBERS_SECTION_END_RE = re.compile(
    r"\bMateriality\b|\bFinancial strength\b|\bSocial and environmental value\b",
    re.IGNORECASE,
)
_CH_PRIOR_YEAR_PAREN_AMOUNT_RE = re.compile(
    r"\(\s*(?:20\d{2})\s*[:£]?\s*£?\s*([\d\s,.]+?)\s*m(?:illion)?\s*\)",
    re.IGNORECASE,
)


def _parse_ch_spaced_million_amount(raw: str) -> float | None:
    """Parse £m amounts from CH OCR (e.g. ``4 546 2`` → 4546.2)."""
    cleaned = raw.strip()
    if not cleaned:
        return None
    if re.fullmatch(r"\d+\./", cleaned):
        cleaned = cleaned[:-1] + "7"
    cleaned = cleaned.replace(",", "")
    parts = cleaned.split()
    if (
        len(parts) >= 2
        and len(parts[-1]) <= 2
        and all(part.replace(".", "").isdigit() for part in parts)
    ):
        decimal_part = parts[-1].replace(".", "")
        whole = "".join(part.replace(".", "") for part in parts[:-1])
        if whole and decimal_part:
            try:
                return float(f"{whole}.{decimal_part}")
            except ValueError:
                return None
    compact = cleaned.replace(" ", "").replace("/", "")
    if compact.count(".") > 1:
        compact = compact.replace(".", "", compact.count(".") - 1)
    return _parse_table_number(compact)


def _ch_year_in_numbers_section(body_text: str) -> tuple[int, str] | None:
    match = _CH_YEAR_IN_NUMBERS_HEADING_RE.search(body_text)
    if match is None:
        return None
    year = int(match.group(1))
    tail = body_text[match.end() :]
    end = _CH_YEAR_IN_NUMBERS_SECTION_END_RE.search(tail)
    section = tail[: end.start()] if end else tail[:2500]
    return year, section


def _ch_labeled_million_pair(section: str, label_pattern: str) -> tuple[float | None, float | None]:
    label_match = re.search(label_pattern, section, re.IGNORECASE)
    if label_match is None:
        return None, None
    tail = section[label_match.end() : label_match.end() + 400]
    current_match = re.search(
        r"£\s*([\d\s,./]+)\s*(?:m(?:illion)?|M)\b",
        tail,
        re.IGNORECASE,
    )
    if current_match is None:
        return None, None
    current = _parse_ch_spaced_million_amount(current_match.group(1))
    prior_match = _CH_PRIOR_YEAR_PAREN_AMOUNT_RE.search(tail[current_match.end() :])
    prior = (
        _parse_ch_spaced_million_amount(prior_match.group(1)) if prior_match is not None else None
    )
    return current, prior


def _ch_year_in_numbers_amount_sequences(
    section: str,
) -> tuple[list[float], list[float]]:
    block_match = re.search(
        r"Strong operating performance([\s\S]*?)(?:Financial strength|Materiality|Social and environmental)",
        section,
        re.IGNORECASE,
    )
    block = block_match.group(1) if block_match else section[:1500]
    amount_token_re = re.compile(r"£\s*([\d\s,./]+)\s*(?:m(?:illion)?|M)\b", re.IGNORECASE)
    currents: list[float] = []
    for line in block.splitlines():
        stripped = line.strip()
        if stripped.startswith("("):
            continue
        for match in amount_token_re.finditer(line):
            parsed = _parse_ch_spaced_million_amount(match.group(1))
            if parsed is not None:
                currents.append(parsed)
    priors: list[float] = []
    for match in _CH_PRIOR_YEAR_PAREN_AMOUNT_RE.finditer(block):
        parsed = _parse_ch_spaced_million_amount(match.group(1))
        if parsed is not None:
            priors.append(parsed)
    return currents, priors


def parse_ch_year_in_numbers_highlights(body_text: str) -> dict[str, Any] | None:
    """
    Parse Morgan Sindall-style ``YYYY in numbers`` blocks from CH annual report OCR.

    Extracts revenue, adjusted operating profit, and secured workload for margin and
    backlog/revenue overlays.
    """
    if not body_text or not body_text.strip():
        return None
    located = _ch_year_in_numbers_section(body_text)
    if located is None:
        return None
    year, section = located
    currents, priors = _ch_year_in_numbers_amount_sequences(section)
    revenue: float | None = None
    adj_op: float | None = None
    secured: float | None = None
    prior_revenue: float | None = None
    prior_adj_op: float | None = None
    prior_secured: float | None = None
    if len(currents) >= 3:
        revenue = currents[0]
        adj_op = currents[1]
        secured = currents[3] if len(currents) >= 4 else currents[-1]
        if len(priors) >= 3:
            prior_revenue = priors[0]
            prior_adj_op = priors[1]
            prior_secured = priors[3] if len(priors) >= 4 else priors[-1]
    if revenue is None or adj_op is None or secured is None:
        revenue, prior_revenue = _ch_labeled_million_pair(section, r"\bRevenue\b")
        adj_op, prior_adj_op = _ch_labeled_million_pair(
            section,
            r"Operating profit\s*\(\s*adjusted",
        )
        secured, prior_secured = _ch_labeled_million_pair(
            section,
            r"Secured work(?:load|toad)",
        )
    if revenue is None or adj_op is None or secured is None:
        return None
    payload: dict[str, Any] = {
        "source_type": "ch_year_in_numbers",
        "year": year,
        "currency": "GBP",
        "unit": "millions",
        "revenue_millions": revenue,
        "adjusted_operating_profit_millions": adj_op,
        "secured_workload_millions": secured,
    }
    if prior_revenue is not None:
        payload["prior_revenue_millions"] = prior_revenue
    if prior_adj_op is not None:
        payload["prior_adjusted_operating_profit_millions"] = prior_adj_op
    if prior_secured is not None:
        payload["prior_secured_workload_millions"] = prior_secured
    if revenue:
        payload["adjusted_operating_margin_pct"] = round(adj_op / revenue * 100, 2)
    if prior_revenue and prior_adj_op is not None:
        payload["prior_adjusted_operating_margin_pct"] = round(
            prior_adj_op / prior_revenue * 100,
            2,
        )
    if revenue:
        payload["secured_workload_to_revenue_ratio"] = round(secured / revenue, 3)
    if prior_revenue and prior_secured is not None:
        payload["prior_secured_workload_to_revenue_ratio"] = round(
            prior_secured / prior_revenue,
            3,
        )
    payload["parse_confidence"] = (
        "high"
        if all(
            value is not None
            for value in (
                prior_revenue,
                prior_adj_op,
                prior_secured,
            )
        )
        else "medium"
    )
    return payload


def parse_statutory_interim_results_highlights(body_text: str) -> dict[str, Any] | None:
    """Parse UK half-year statutory report prose for interim FCF, EPS, and profit-to-cash."""
    if not body_text or not body_text.strip():
        return None
    if not re.search(r"\binterim results\b|\bhalf year\b", body_text, re.IGNORECASE):
        return None
    payload: dict[str, Any] = {"source_type": "statutory_interim_highlights", "currency": "GBP"}
    fcf_match = _STATUTORY_INTERIM_FCF_RE.search(body_text)
    if fcf_match:
        payload["free_cash_flow_millions"] = float(fcf_match.group(1))
        payload["prior_free_cash_flow_millions"] = float(fcf_match.group(2))
    adj_eps = _STATUTORY_INTERIM_ADJ_EPS_RE.search(body_text)
    if adj_eps:
        payload["adjusted_eps_pence"] = float(adj_eps.group(1))
        payload["prior_adjusted_eps_pence"] = float(adj_eps.group(2))
        if payload["prior_adjusted_eps_pence"]:
            payload["adjusted_eps_change_pct"] = (
                payload["adjusted_eps_pence"] - payload["prior_adjusted_eps_pence"]
            ) / payload["prior_adjusted_eps_pence"]
    stat_eps = _STATUTORY_INTERIM_STAT_EPS_RE.search(body_text)
    if stat_eps:
        payload["prior_statutory_eps_pence"] = float(stat_eps.group(1))
        payload["statutory_eps_pence"] = float(stat_eps.group(2))
    ptc = _STATUTORY_INTERIM_PROFIT_TO_CASH_RE.search(body_text)
    if ptc:
        payload["profit_to_cash_pct"] = float(ptc.group(1))
        payload["prior_profit_to_cash_pct"] = float(ptc.group(2))
    if len(payload) <= 2:
        return None
    payload["parse_confidence"] = "high" if fcf_match and adj_eps else "medium"
    return payload


def parse_trading_update_advertising_revenue(body_text: str) -> dict[str, Any] | None:
    """Parse total advertising revenue table lines from UK trading-update PDFs."""
    if not body_text or not body_text.strip():
        return None
    match = _TRADING_UPDATE_TOTAL_AD_REVENUE_RE.search(body_text)
    if match is None:
        return None
    current = _parse_table_number(match.group(1))
    prior = _parse_table_number(match.group(2))
    change_raw = match.group(3)
    change_pct = _parse_table_number(change_raw)
    if change_pct is not None and change_raw.strip().startswith("-"):
        change_pct = -abs(change_pct)
    elif change_pct is not None and "(" in match.group(0):
        change_pct = -abs(change_pct)
    if current is None or prior is None:
        return None
    return {
        "metric": "total_advertising_revenue",
        "currency": "GBP",
        "unit": "million",
        "current": current,
        "prior": prior,
        "change_pct": change_pct,
        "parse_confidence": "high",
    }


def parse_disposal_rns_highlights(body_text: str, *, headline: str = "") -> dict[str, Any] | None:
    """Extract carve-out / disposal terms from sale-of-business RNS bodies."""
    blob = f"{headline}\n{body_text}".lower()
    if not any(token in blob for token in ("sale of", "disposal", "carve-out", "carve out")):
        return None
    payload: dict[str, Any] = {"source_type": "corporate_action_disposal"}
    if re.search(r"\bm&e\b|media & entertainment", blob):
        payload["perimeter"] = "itv_me_disposal"
    consideration = _DISPOSAL_RNS_CONSIDERATION_RE.search(body_text)
    if consideration:
        payload["headline_consideration_gbp_billions"] = float(consideration.group(1))
    if "sky" in blob:
        payload["counterparty"] = "Sky"
    if len(payload) <= 1:
        return None
    payload["parse_confidence"] = "high" if payload.get("counterparty") else "medium"
    return payload


def resolve_filing_body_path_for_row(row: dict[str, Any], bodies_dir: Path) -> Path | None:
    """Find the text for one filings-index row.

    ``body_path`` is often ``output/research/...``, which is not in the repo.
    The file is kept at ``filings/bodies/<basename>`` or ``filings/bodies/<id>.txt``.
    The on-disk bodies directory is preferred over a stored path that happens to
    exist somewhere else.
    """
    bodies_dir = Path(bodies_dir)
    raw = str(row.get("body_path") or "").strip()
    filing_id = str(row.get("id") or "").strip()
    candidates: list[Path] = []
    if raw:
        name = Path(raw).name
        if name:
            candidates.append(bodies_dir / name)
        candidates.append(Path(raw))
    if filing_id:
        candidates.append(bodies_dir / f"{filing_id}.txt")
    seen: set[Path] = set()
    for candidate in candidates:
        if candidate in seen:
            continue
        seen.add(candidate)
        try:
            from value_investor.library_remote import filing_body_path_exists

            if filing_body_path_exists(candidate):
                return candidate
        except OSError:
            continue
    return None


def _resolve_filing_body_path_for_row(row: dict[str, Any], bodies_dir: Path) -> Path | None:
    return resolve_filing_body_path_for_row(row, bodies_dir)


def _interim_filing_row_rank(row: dict[str, Any]) -> tuple:
    headline = str(row.get("headline") or "").lower()
    url = str(row.get("url") or "").lower()
    statutory = 0 if ("half-year-report" in url or "interim results" in headline) else 1
    return (
        statutory,
        str(row.get("published_at") or ""),
    )


def _published_date_text(value: Any) -> str:
    text = str(value or "").strip()
    return text[:10] if len(text) >= 10 else ""


def _reject_period_after_publication(record: dict[str, Any]) -> dict[str, Any]:
    """A results period that ends after the filing was published is not usable."""
    period_end = str(record.get("period_end") or "")
    published = _published_date_text(record.get("published_at"))
    if period_end and published and period_end > published:
        record["status"] = "not_extracted"
        record["why"] = "period_after_publication"
        record["revenue"] = None
        record["eps"] = []
        record["parse_confidence"] = None
    return record


def _half_year_comparison_records(index: dict[str, Any], bodies_dir: Path) -> list[dict[str, Any]]:
    """One record per half-year results row, newest publication first."""
    from value_investor.research.half_year_extract import (
        is_half_year_results_row,
        parse_half_year_results,
    )

    records: list[dict[str, Any]] = []
    for row in index.get("filings") or []:
        if not isinstance(row, dict) or not is_half_year_results_row(row):
            continue
        published = str(row.get("published_at") or "").strip()
        common = {
            "source_filing_id": str(row.get("id") or ""),
            "published_at": published or None,
            "headline": row.get("headline"),
        }
        path = resolve_filing_body_path_for_row(row, bodies_dir)
        if path is None:
            records.append(
                {
                    "status": "not_extracted",
                    "why": "body_missing",
                    "period_end": None,
                    "prior_period_end": None,
                    "prior_period_basis": None,
                    "revenue": None,
                    "eps": [],
                    "parse_confidence": None,
                    "revenue_why": None,
                    "eps_why": None,
                    **common,
                }
            )
            continue
        try:
            from value_investor.library_remote import (
                LibraryDataMissError,
                note_library_data_miss,
                read_filing_body_text,
            )

            body_text = read_filing_body_text(path)
        except (OSError, LibraryDataMissError) as exc:
            if isinstance(exc, LibraryDataMissError):
                note_library_data_miss(exc)
            records.append(
                {
                    "status": "not_extracted",
                    "why": "body_unreadable",
                    "period_end": None,
                    "prior_period_end": None,
                    "prior_period_basis": None,
                    "revenue": None,
                    "eps": [],
                    "parse_confidence": None,
                    "revenue_why": None,
                    "eps_why": None,
                    **common,
                }
            )
            continue
        parsed = parse_half_year_results(body_text)
        parsed.update(common)
        records.append(_reject_period_after_publication(parsed))
    records.sort(
        key=lambda item: (
            str(item.get("published_at") or ""),
            str(item.get("source_filing_id") or ""),
        ),
        reverse=True,
    )
    return records


def _newest_extracted_half_year(records: list[dict[str, Any]]) -> dict[str, Any] | None:
    for record in records:
        if record.get("status") == "extracted":
            return record
    return None


def _semantic_interim_payload(payload: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in payload.items() if key != "extracted_at"}


def _store_filing_interim_financials(
    sources_dir: Path | None, payload: dict[str, Any]
) -> dict[str, Any]:
    """Write the extract unless only ``extracted_at`` would change."""
    if sources_dir is None:
        return payload
    from value_investor.storage import write_json

    path = Path(sources_dir) / "filing_interim_financials.json"
    if path.is_file():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError, UnicodeDecodeError):
            existing = None
        if isinstance(existing, dict):
            for key, value in existing.items():
                if key not in payload and key != "extracted_at":
                    payload[key] = value
            if _semantic_interim_payload(existing) == _semantic_interim_payload(payload):
                payload["extracted_at"] = existing.get("extracted_at", payload["extracted_at"])
                return payload
    write_json(path, payload, compact=False, compress=False)
    return payload


def extract_filing_interim_financials(
    filings_dir: Path,
    ticker: str,
    *,
    sources_dir: Path | None = None,
) -> dict[str, Any]:
    """
    Build structured interim/trading/corporate-action extracts from bodied filings.

    Used when Yahoo quarterly income/cash-flow series are empty (typical UK half-year reporters).
    """
    filings_dir = Path(filings_dir)
    index_path = filings_dir / "filings_index.json"
    payload: dict[str, Any] = {
        "ticker": ticker.strip().upper(),
        "extracted_at": datetime.now(UTC).isoformat(),
        "interim_highlights": None,
        "trading_update_advertising": None,
        "corporate_actions": [],
        "half_year_comparisons": [],
        "half_year_comparison": None,
    }
    if not index_path.is_file():
        payload["note"] = "no filings_index.json"
        return _store_filing_interim_financials(sources_dir, payload)

    try:
        index = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError) as exc:
        payload["note"] = f"unreadable index: {exc}"
        return _store_filing_interim_financials(sources_dir, payload)

    bodies_dir = filings_dir / "bodies"
    interim_rows = [
        row
        for row in index.get("filings") or []
        if isinstance(row, dict)
        and str(row.get("period") or "") == "interim"
        and row.get("has_body")
    ]
    statutory_interim = [row for row in interim_rows if _interim_filing_row_rank(row)[0] == 0]
    interim_candidates = statutory_interim or interim_rows
    if interim_candidates:
        row = max(interim_candidates, key=lambda item: str(item.get("published_at") or ""))
        interim_candidates = [row]
    for row in interim_candidates:
        path = _resolve_filing_body_path_for_row(row, bodies_dir)
        if path is None:
            continue
        try:
            from value_investor.library_remote import (
                LibraryDataMissError,
                note_library_data_miss,
                read_filing_body_text,
            )

            body_text = read_filing_body_text(path)
        except (OSError, LibraryDataMissError) as exc:
            if isinstance(exc, LibraryDataMissError):
                note_library_data_miss(exc)
            continue
        highlights = parse_statutory_interim_results_highlights(body_text)
        if highlights:
            payload["interim_highlights"] = {
                **highlights,
                "source_body_id": row.get("id"),
                "headline": row.get("headline"),
            }
            break

    trading_rows = [
        row
        for row in index.get("filings") or []
        if isinstance(row, dict)
        and str(row.get("period") or "") == "trading_update"
        and row.get("has_body")
    ]
    trading_rows.sort(key=lambda row: str(row.get("published_at") or ""), reverse=True)
    for row in trading_rows:
        path = _resolve_filing_body_path_for_row(row, bodies_dir)
        if path is None:
            continue
        try:
            from value_investor.library_remote import (
                LibraryDataMissError,
                note_library_data_miss,
                read_filing_body_text,
            )

            body_text = read_filing_body_text(path)
        except (OSError, LibraryDataMissError) as exc:
            if isinstance(exc, LibraryDataMissError):
                note_library_data_miss(exc)
            continue
        ad_rev = parse_trading_update_advertising_revenue(body_text)
        if ad_rev:
            payload["trading_update_advertising"] = {
                **ad_rev,
                "source_body_id": row.get("id"),
                "headline": row.get("headline"),
            }
            break

    for row in index.get("filings") or []:
        if not isinstance(row, dict) or not row.get("has_body"):
            continue
        if str(row.get("period") or "") != "other" or not _is_material_corporate_action_row(row):
            continue
        path = _resolve_filing_body_path_for_row(row, bodies_dir)
        if path is None:
            continue
        try:
            from value_investor.library_remote import (
                LibraryDataMissError,
                note_library_data_miss,
                read_filing_body_text,
            )

            body_text = read_filing_body_text(path)
        except (OSError, LibraryDataMissError) as exc:
            if isinstance(exc, LibraryDataMissError):
                note_library_data_miss(exc)
            continue
        action = parse_disposal_rns_highlights(
            body_text,
            headline=str(row.get("headline") or ""),
        )
        if action:
            payload["corporate_actions"].append(
                {
                    **action,
                    "source_body_id": row.get("id"),
                    "headline": row.get("headline"),
                }
            )

    if isinstance(index, dict):
        comparisons = _half_year_comparison_records(index, bodies_dir)
        payload["half_year_comparisons"] = comparisons
        payload["half_year_comparison"] = _newest_extracted_half_year(comparisons)
    return _store_filing_interim_financials(sources_dir, payload)


def backfill_filing_interim_financials(
    research_root: Path,
    library_root: Path | None = None,
) -> dict[str, int]:
    """Refresh ``filing_interim_financials.json`` for every filings index on disk.

    Covers FTSE research folders and, when ``library_root`` is set, each library
    market's screen research tree plus catalogue buy-tier research folders.
    Unchanged extracts keep their ``extracted_at``.
    """
    indexes: list[Path] = []
    research_root = Path(research_root)
    if research_root.is_dir():
        indexes.extend(sorted(research_root.glob("*/sources/filings/filings_index.json")))
    if library_root is not None:
        markets = Path(library_root) / "markets"
        if markets.is_dir():
            indexes.extend(
                sorted(markets.glob("*/screen/research/*/sources/filings/filings_index.json"))
            )
        catalogue = Path(library_root) / "catalogue_explorer" / "research"
        if catalogue.is_dir():
            indexes.extend(sorted(catalogue.glob("*/sources/filings/filings_index.json")))
    written = 0
    unchanged = 0
    for index_path in indexes:
        sources = index_path.parent.parent
        ticker = sources.parent.name
        out = sources / "filing_interim_financials.json"
        before: bytes | None = None
        if out.is_file():
            try:
                before = out.read_bytes()
            except OSError:
                before = None
        extract_filing_interim_financials(index_path.parent, ticker, sources_dir=sources)
        try:
            after = out.read_bytes() if out.is_file() else None
        except OSError:
            after = None
        if before is not None and before == after:
            unchanged += 1
        else:
            written += 1
    return {"indexes": len(indexes), "written": written, "unchanged": unchanged}


def extract_ch_annual_year_in_numbers(
    filings_dir: Path,
    ticker: str,
    *,
    sources_dir: Path | None = None,
) -> dict[str, Any]:
    """
    Scan Companies House annual filing bodies for ``YYYY in numbers`` highlight tables.

    Writes ``ch_annual_year_in_numbers.json`` when ``sources_dir`` is set.
    """
    from value_investor.storage import write_json

    filings_dir = Path(filings_dir)
    index_path = filings_dir / "filings_index.json"
    payload: dict[str, Any] = {
        "ticker": ticker.strip().upper(),
        "extracted_at": datetime.now(UTC).isoformat(),
        "years": [],
    }
    if not index_path.is_file():
        payload["note"] = "no filings_index.json"
        if sources_dir is not None:
            write_json(
                Path(sources_dir) / "ch_annual_year_in_numbers.json",
                payload,
                compact=False,
                compress=False,
            )
        return payload

    try:
        index = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError) as exc:
        payload["note"] = f"unreadable index: {exc}"
        if sources_dir is not None:
            write_json(
                Path(sources_dir) / "ch_annual_year_in_numbers.json",
                payload,
                compact=False,
                compress=False,
            )
        return payload

    bodies_dir = filings_dir / "bodies"
    annual_ch_rows = [
        row
        for row in index.get("filings") or []
        if isinstance(row, dict)
        and str(row.get("period") or "") == "annual"
        and row.get("has_body")
        and _is_ch_filing_row(row)
    ]
    by_year: dict[int, dict[str, Any]] = {}
    for row in annual_ch_rows:
        path = _resolve_filing_body_path_for_row(row, bodies_dir)
        if path is None:
            continue
        try:
            from value_investor.library_remote import (
                LibraryDataMissError,
                note_library_data_miss,
                read_filing_body_text,
            )

            body_text = read_filing_body_text(path)
        except (OSError, LibraryDataMissError) as exc:
            if isinstance(exc, LibraryDataMissError):
                note_library_data_miss(exc)
            continue
        parsed = parse_ch_year_in_numbers_highlights(body_text)
        if parsed is None:
            continue
        year = int(parsed["year"])
        existing = by_year.get(year)
        candidate = {
            **parsed,
            "source_body_id": row.get("id"),
            "headline": row.get("headline"),
            "published_at": row.get("published_at"),
        }
        if existing is None or str(row.get("published_at") or "") >= str(
            existing.get("published_at") or ""
        ):
            by_year[year] = candidate

    years = [by_year[year] for year in sorted(by_year)]
    payload["years"] = years
    payload["year_count"] = len(years)
    if years:
        margins = [
            row["adjusted_operating_margin_pct"]
            for row in years
            if row.get("adjusted_operating_margin_pct") is not None
        ]
        if len(margins) >= 2:
            payload["adjusted_margin_trend_pct_points"] = round(margins[-1] - margins[0], 2)
        ratios = [
            row["secured_workload_to_revenue_ratio"]
            for row in years
            if row.get("secured_workload_to_revenue_ratio") is not None
        ]
        if ratios:
            payload["latest_secured_workload_to_revenue_ratio"] = ratios[-1]

    if sources_dir is not None:
        write_json(
            Path(sources_dir) / "ch_annual_year_in_numbers.json",
            payload,
            compact=False,
            compress=False,
        )
    return payload


def parse_ir_operating_cash_flow_highlights(body_text: str) -> dict[str, Any] | None:
    """Parse USD/GBP IR deck operating-cash-flow period pairs (e.g. Hikma H1 slides)."""
    if not body_text or not body_text.strip():
        return None
    prior: float | None = None
    current: float | None = None
    currency = "GBP"
    section_match = _OCF_HIGHLIGHT_SECTION_RE.search(body_text)
    if section_match is not None:
        section = body_text[section_match.start() : section_match.start() + 1200]
        pair_match = _OCF_HIGHLIGHT_PAIR_RE.search(section)
        if pair_match is not None:
            prior = _parse_table_number(pair_match.group(1))
            current = _parse_table_number(pair_match.group(2))
            currency = "USD" if "$" in section[:400] else "GBP"
    if prior is None or current is None:
        window = body_text[:48000]
        for pattern in (
            _OCF_PROSE_MILLIONS_RE,
            _OCF_ACTIVITIES_PROSE_RE,
            _OCF_ACTIVITIES_HIGHLIGHTS_RE,
        ):
            match = pattern.search(window)
            if match is None:
                continue
            current = _parse_table_number(match.group(1))
            prior = _parse_table_number(match.group(2))
            if current is not None and prior is not None:
                snippet = match.group(0)
                currency = (
                    "USD"
                    if "$" in snippet or "cents per share" in window[:12000].lower()
                    else "GBP"
                )
                break
    if prior is None or current is None:
        return None
    lines = [
        {"label": "operating_cash_flow_prior", "amount_millions": prior},
        {"label": "operating_cash_flow_current", "amount_millions": current},
    ]
    return {
        "bridge_type": "operating_cash_flow_highlight",
        "currency": currency,
        "lines": lines,
        "derived": {"operating_cash_flow_change_millions": current - prior},
        "parse_confidence": "high",
    }


def parse_ir_segment_operating_margins(body_text: str) -> dict[str, Any] | None:
    """Parse segment core operating margin percentages from IR presentation decks."""
    if not body_text or not body_text.strip():
        return None
    margin_match = _SEGMENT_MARGIN_BLOCK_RE.search(body_text)
    if margin_match is None:
        return None
    percentages = [
        float(value)
        for value in re.findall(r"(\d+(?:\.\d+)?)\s*%", margin_match.group(1))
        if 0 < float(value) < 100
    ]
    if len(percentages) < 4 or len(percentages) % 2 != 0:
        return None
    segment_names = list(_HIKMA_SEGMENT_NAMES)
    if not re.search(r"\bInjectables\b", body_text, re.IGNORECASE):
        segment_names = [f"segment_{index + 1}" for index in range(len(percentages) // 2)]
    segments: list[dict[str, Any]] = []
    for index in range(len(percentages) // 2):
        name = segment_names[index] if index < len(segment_names) else f"segment_{index + 1}"
        segments.append(
            {
                "segment": name,
                "margin_prior_pct": percentages[index * 2],
                "margin_current_pct": percentages[index * 2 + 1],
            }
        )
    if len(segments) < 2:
        return None
    return {
        "split_type": "segment_operating_margin",
        "currency": "USD" if "$" in body_text else "GBP",
        "segments": segments,
        "parse_confidence": "high" if len(segments) >= 3 else "medium",
    }


def _interim_segment_number_pairs(section: str) -> list[tuple[float, float]]:
    pairs: list[tuple[float, float]] = []
    for line in section.splitlines():
        match = _INTERIM_NUMBER_PAIR_RE.match(line)
        if match is None:
            continue
        prior = _parse_table_number(match.group(1))
        current = _parse_table_number(match.group(2))
        if prior is None or current is None:
            continue
        if prior >= 900 or current >= 900:
            continue
        pairs.append((prior, current))
    return pairs


def parse_ir_interim_segment_revenue(body_text: str) -> dict[str, Any] | None:
    """Parse interim segment revenue and core operating profit pairs from IR decks."""
    if not body_text or not body_text.strip():
        return None
    slide_match = _INTERIM_SEGMENT_SLIDE_RE.search(body_text)
    if slide_match is None or not _INTERIM_PERIOD_MARKER_RE.search(body_text):
        return None
    section = body_text[max(0, slide_match.start() - 1200) : slide_match.start()]
    pairs = _interim_segment_number_pairs(section)
    if len(pairs) < 6:
        return None
    revenue_pairs = pairs[1::2][:3]
    profit_pairs = pairs[0::2][:3]
    if len(revenue_pairs) < 3 or len(profit_pairs) < 3:
        return None
    segment_names = list(_HIKMA_SEGMENT_NAMES)
    if not re.search(r"\bInjectables\b", body_text, re.IGNORECASE):
        segment_names = [f"segment_{index + 1}" for index in range(3)]
    segments = [
        {
            "segment": segment_names[index],
            "core_operating_profit_prior": profit_pairs[index][0],
            "core_operating_profit_current": profit_pairs[index][1],
            "revenue_prior": revenue_pairs[index][0],
            "revenue_current": revenue_pairs[index][1],
        }
        for index in range(3)
    ]
    return {
        "split_type": "interim_segment_revenue",
        "currency": "USD" if "$" in section else "GBP",
        "period_labels": ["1H24", "1H25"],
        "segments": segments,
        "parse_confidence": "high",
    }


def _write_ir_presentation_metrics_payload(
    payload: dict[str, Any],
    *,
    sources_dir: Path | None,
) -> None:
    from value_investor.storage import write_json

    payload["bridge_count"] = len(payload.get("bridges") or [])
    payload["segment_split_count"] = len(payload.get("segment_revenue_splits") or [])
    payload["lease_maturity_count"] = len(payload.get("ifrs_16_lease_maturity") or [])
    payload["dividend_policy_count"] = len(payload.get("dividend_policy") or [])
    payload["management_fcf_definition_count"] = len(
        payload.get("management_fcf_definitions") or []
    )
    if sources_dir is not None:
        write_json(
            Path(sources_dir) / "ir_presentation_metrics.json",
            payload,
            compact=False,
            compress=False,
        )


def extract_ir_presentation_metrics(
    filings_dir: Path,
    ticker: str,
    *,
    sources_dir: Path | None = None,
) -> dict[str, Any]:
    """
    Scan IR allowlist filing bodies and extract presentation-grade metrics.

    Parses cash-flow bridges, segment revenue splits, and IFRS 16 lease tables
    when present in IR PDF body extracts. Writes ``ir_presentation_metrics.json``
    under ``sources_dir`` when provided.
    """
    filings_dir = Path(filings_dir)
    index_path = filings_dir / "filings_index.json"
    payload: dict[str, Any] = {
        "ticker": ticker,
        "extracted_at": datetime.now(UTC).isoformat(),
        "bridges": [],
        "segment_revenue_splits": [],
        "ifrs_16_lease_maturity": [],
        "dividend_policy": [],
        "management_fcf_definitions": [],
        "mandatory": bool(fetch_filings_ir_allowlist(ticker)),
    }
    if not index_path.exists():
        payload["note"] = "no filings_index.json"
        _write_ir_presentation_metrics_payload(payload, sources_dir=sources_dir)
        return payload

    try:
        index = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError) as exc:
        payload["note"] = f"unreadable index: {exc}"
        _write_ir_presentation_metrics_payload(payload, sources_dir=sources_dir)
        return payload

    bodies_dir = filings_dir / "bodies"
    for row in index.get("filings") or []:
        if not _is_ir_allowlist_row(row) or not row.get("has_body"):
            continue
        body_path = row.get("body_path")
        path = Path(str(body_path)) if body_path else bodies_dir / f"{row['id']}.txt"
        if not path.is_file():
            continue
        try:
            from value_investor.library_remote import (
                LibraryDataMissError,
                note_library_data_miss,
                read_filing_body_text,
            )

            body_text = read_filing_body_text(path)
        except (OSError, LibraryDataMissError) as exc:
            if isinstance(exc, LibraryDataMissError):
                note_library_data_miss(exc)
            continue

        source_meta = {
            "source_body_id": row.get("id"),
            "headline": row.get("headline"),
            "period": row.get("period"),
        }
        cash_bridge = parse_ir_cash_bridge_slides(body_text)
        if cash_bridge:
            payload["bridges"].append({**source_meta, **cash_bridge})
        profit_to_cash_bridge = parse_ir_profit_to_cash_bridge(body_text)
        if profit_to_cash_bridge:
            payload["bridges"].append({**source_meta, **profit_to_cash_bridge})
        else:
            adjusted_cash_bridge = parse_ir_adjusted_cash_flow_bridge(body_text)
            if adjusted_cash_bridge:
                payload["bridges"].append({**source_meta, **adjusted_cash_bridge})
        ocf_highlight = parse_ir_operating_cash_flow_highlights(body_text)
        if ocf_highlight:
            payload["bridges"].append({**source_meta, **ocf_highlight})
        fcf_division = parse_ir_fcf_division_bridge(body_text)
        if fcf_division:
            payload["bridges"].append({**source_meta, **fcf_division})
        statutory_adjusted = parse_ir_statutory_to_adjusted_cash_flow_bridge(body_text)
        if statutory_adjusted:
            payload["bridges"].append({**source_meta, **statutory_adjusted})
        grafton_fcf = parse_ir_grafton_free_cash_flow_bridge(body_text)
        if grafton_fcf:
            payload["bridges"].append({**source_meta, **grafton_fcf})
        mgns_cash_flow = parse_ir_mgns_cash_flow_bridge(body_text)
        if mgns_cash_flow:
            payload["bridges"].append({**source_meta, **mgns_cash_flow})
        metric_definitions = _merge_ir_metric_definitions(
            parse_ir_management_fcf_definitions(body_text),
            parse_ir_apm_glossary_definitions(body_text),
        )
        for definition in metric_definitions:
            payload["management_fcf_definitions"].append({**source_meta, **definition})
        segment_split = parse_ir_segment_revenue_splits(body_text)
        if segment_split:
            payload["segment_revenue_splits"].append({**source_meta, **segment_split})
        interim_segment = parse_ir_interim_segment_revenue(body_text)
        if interim_segment:
            payload["segment_revenue_splits"].append({**source_meta, **interim_segment})
        segment_margin = parse_ir_segment_operating_margins(body_text)
        if segment_margin:
            payload["segment_revenue_splits"].append({**source_meta, **segment_margin})
        geo_share = parse_ir_geographic_revenue_share(body_text)
        if geo_share:
            payload["segment_revenue_splits"].append({**source_meta, **geo_share})
        for megp_split in (
            parse_ir_megp_geographic_vending_revenue(body_text),
            parse_ir_megp_product_vending_ebitda(body_text),
            parse_ir_megp_presentation_fy_product_mix(body_text),
            parse_ir_megp_presentation_h1_core_business(body_text),
        ):
            if megp_split:
                payload["segment_revenue_splits"].append({**source_meta, **megp_split})
        lease_table = parse_ir_ifrs16_lease_maturity(body_text)
        if lease_table:
            payload["ifrs_16_lease_maturity"].append({**source_meta, **lease_table})
        dividend_policy = parse_ir_dividend_policy(body_text)
        if dividend_policy:
            payload["dividend_policy"].append({**source_meta, **dividend_policy})

    _write_ir_presentation_metrics_payload(payload, sources_dir=sources_dir)
    return payload


def _ir_presentation_metrics_summary(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "bridge_count": int(payload.get("bridge_count") or 0),
        "segment_split_count": int(payload.get("segment_split_count") or 0),
        "lease_maturity_count": int(payload.get("lease_maturity_count") or 0),
        "dividend_policy_count": int(payload.get("dividend_policy_count") or 0),
        "management_fcf_definition_count": int(payload.get("management_fcf_definition_count") or 0),
        "mandatory": bool(payload.get("mandatory")),
    }


def refetch_ir_presentation_sources(
    filings_dir: Path,
    ticker: str,
    *,
    company_name: str = "",
    sources_dir: Path | None = None,
    max_bodies: int = 20,
    allowlist_path: Path | None = None,
    deadline_monotonic: float | None = None,
    **refetch_kwargs: Any,
) -> dict[str, Any]:
    """
    Standard IR pipeline: merge/refetch allowlist PDF bodies, then extract presentation metrics.

    Writes ``ir_presentation_metrics.json`` when ``sources_dir`` is provided. Returns refetch
    stats plus an ``ir_presentation_metrics`` summary block for ingest telemetry.
    """
    filings_dir = Path(filings_dir)
    allowlist_rows = fetch_filings_ir_allowlist(ticker, path=allowlist_path)
    if not allowlist_rows:
        metrics_payload = extract_ir_presentation_metrics(
            filings_dir,
            ticker,
            sources_dir=sources_dir,
        )
        return {
            "attempted": 0,
            "fetched": 0,
            "with_body_before": 0,
            "with_body_after": 0,
            "mandatory": False,
            "allowlist_count": 0,
            "ir_presentation_metrics": _ir_presentation_metrics_summary(metrics_payload),
            "note": "refetch_ir_presentation_sources",
        }

    refetch = refetch_ir_allowlist_filing_bodies(
        filings_dir,
        ticker,
        company_name=company_name,
        max_bodies=max_bodies,
        allowlist_path=allowlist_path,
        deadline_monotonic=deadline_monotonic,
        **refetch_kwargs,
    )
    metrics_payload = extract_ir_presentation_metrics(
        filings_dir,
        ticker,
        sources_dir=sources_dir,
    )
    refetch["mandatory"] = True
    refetch["allowlist_count"] = len(allowlist_rows)
    refetch["ir_presentation_metrics"] = _ir_presentation_metrics_summary(metrics_payload)
    refetch["note"] = "refetch_ir_presentation_sources"
    return refetch


def _merge_filings_row_key(row: dict[str, Any]) -> tuple:
    """Dedup key; CH accounts rows stay distinct from same-day RNS headlines."""
    published = (str(row.get("published_at") or ""))[:10]
    if _is_ch_filing_row(row):
        stable = (
            str(row.get("id") or "")
            or str(row.get("ch_document_id") or "")
            or str(row.get("document_metadata_url") or row.get("url") or "")
        )
        return ("ch", stable, published)
    return (
        (row.get("headline") or "").strip().lower(),
        published,
    )


def merge_filings(*groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge filing rows, preferring entries with bodies and higher priority."""
    merged: dict[str, dict[str, Any]] = {}
    for group in groups:
        for row in group:
            key = _merge_filings_row_key(row)
            existing = merged.get(str(key))
            if existing is None:
                merged[str(key)] = row
                continue
            # Prefer primary regulator / body-bearing rows
            existing_score = (
                int(existing.get("priority") or 0)
                + (50 if existing.get("has_body") else 0)
                + _source_bonus(existing.get("source"))
            )
            new_score = (
                int(row.get("priority") or 0)
                + (50 if row.get("has_body") else 0)
                + _source_bonus(row.get("source"))
            )
            if new_score >= existing_score:
                # Keep body path if new row lacks one
                if not row.get("body_path") and existing.get("body_path"):
                    row = {**row, "body_path": existing["body_path"], "has_body": True}
                merged[str(key)] = row
    return sorted(
        merged.values(),
        key=lambda item: (
            -int(item.get("priority") or 0),
            item.get("published_at") or "",
        ),
    )


def _write_bodies(
    filings: list[dict[str, Any]],
    bodies_dir: Path,
    *,
    max_bodies: int = 12,
    attempted_ids: set[str] | None = None,
    ticker: str = "",
    company_name: str = "",
    deadline_monotonic: float | None = None,
) -> list[dict[str, Any]]:
    """Fetch bodies for the highest-priority filings with direct URLs."""
    from value_investor.library_ingest_budget import deadline_reached

    bodies_dir.mkdir(parents=True, exist_ok=True)
    candidates = sorted(filings, key=_body_write_rank_key)
    downloaded = 0
    known_body_hashes = _filing_body_hashes_from_rows(filings, bodies_dir=bodies_dir)
    updated: list[dict[str, Any]] = []
    for row in candidates:
        row = dict(row)
        if downloaded < max_bodies and not row.get("has_body"):
            if deadline_reached(deadline_monotonic):
                updated.append(row)
                continue
            period = row.get("period")
            if period in ("annual", "interim", "trading_update", "other"):
                # Always try annual/interim/trading updates; only try a few "other" if slots remain
                if (
                    period == "other"
                    and downloaded >= max(4, max_bodies // 2)
                    and not _is_priority_other_body_row(row)
                ):
                    updated.append(row)
                    continue
                row_id = str(row.get("id") or "").strip()
                if row_id and attempted_ids is not None:
                    attempted_ids.add(row_id)
                if _is_index_noise_row(row):
                    updated.append(row)
                    continue
                body = None
                extracted_headline: str | None = None
                if _is_ch_filing_row(row):
                    body = _fetch_companies_house_body(row)
                elif row.get("url"):
                    if ticker and company_name:
                        row = _standardise_rns_index_row_url(row)
                    url = str(row["url"])
                    if ticker and company_name and _is_rns_body_fetch_candidate(row):
                        body, extracted_headline = _fetch_rns_filing_body_for_refetch(url)
                    else:
                        body = fetch_filing_body(url)
                if body:
                    if ticker and company_name and _is_rns_body_fetch_candidate(row):
                        row, _reject_reason = _try_persist_rns_filing_body(
                            row,
                            body,
                            company_name=company_name,
                            ticker=ticker,
                            bodies_dir=bodies_dir,
                            extracted_headline=extracted_headline,
                            known_body_hashes=known_body_hashes,
                        )
                        if row.get("has_body"):
                            downloaded += 1
                    else:
                        filename = f"{row['id']}.txt"
                        path = bodies_dir / filename
                        path.write_text(body, encoding="utf-8")
                        row["has_body"] = True
                        row["body_path"] = str(path)
                        downloaded += 1
        updated.append(row)
    return updated


def _fetch_companies_house_body(row: dict[str, Any]) -> str | None:
    """Download filed-accounts PDF/iXBRL via document-api and extract research text."""
    from value_investor.research.companies_house import fetch_companies_house_filing_body

    return fetch_companies_house_filing_body(row)


def _body_clearly_misattributed(text: str, company_name: str, ticker: str) -> bool:
    """
    True when body text is clearly from a different issuer (homonym collision).

    Conservative: generic filing prose without issuer tokens is kept.
    """
    if headline_relevant_to_issuer(text, company_name, ticker):
        return False
    lower = (text or "").lower()
    foreign_markers = (
        "dollar general",
        "banco santander",
        "costco wholesale",
    )
    return any(marker in lower for marker in foreign_markers)


def _scrub_misattributed_filing_rows(
    filings: list[dict[str, Any]],
    bodies_dir: Path,
    *,
    company_name: str,
    ticker: str,
) -> list[dict[str, Any]]:
    """Remove body files and clear flags when text does not match the issuer."""
    bodies_dir = Path(bodies_dir)
    cleaned: list[dict[str, Any]] = []
    for row in filings:
        item = dict(row)
        if not item.get("has_body"):
            cleaned.append(item)
            continue
        row_id = str(item.get("id") or "")
        body_path = item.get("body_path")
        candidate = Path(str(body_path)) if body_path else bodies_dir / f"{row_id}.txt"
        if not candidate.is_file():
            item["has_body"] = False
            item["body_path"] = None
            cleaned.append(item)
            continue
        try:
            sample = candidate.read_text(encoding="utf-8", errors="replace")[:4000]
        except OSError:
            item["has_body"] = False
            item["body_path"] = None
            cleaned.append(item)
            continue
        if not _body_clearly_misattributed(sample, company_name, ticker):
            cleaned.append(item)
            continue
        try:
            candidate.unlink()
        except OSError:
            pass
        item["has_body"] = False
        item["body_path"] = None
        cleaned.append(item)
    return cleaned


def _load_prior_filings_rows(filings_dir: Path) -> list[dict[str, Any]]:
    """Return rows from an existing ``filings_index.json`` when re-ingesting."""
    index_path = Path(filings_dir) / "filings_index.json"
    if not index_path.exists():
        return []
    try:
        payload = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError) as exc:
        logger.debug("Could not read prior filings index at %s: %s", index_path, exc)
        return []
    filings = payload.get("filings")
    return list(filings) if isinstance(filings, list) else []


# Direct-feed sources whose bodiless rows are dropped after a body attempt
# (e.g. AMF PDFs with outlined text and no text layer); otherwise each
# re-ingest or discovery merge would leave them as indexed-without-body.
UNEXTRACTABLE_BODY_SOURCES = frozenset({"amf_direct", "cision_direct"})
UNEXTRACTABLE_BODY_RETRY_DAYS = 30
UNEXTRACTABLE_BODY_URLS_KEY = "unextractable_body_urls"


def load_unextractable_body_urls(
    filings_dir: Path, *, now: datetime | None = None
) -> dict[str, str]:
    """``url → first-failed date`` from the prior index, minus entries due a retry."""
    index_path = Path(filings_dir) / "filings_index.json"
    if not index_path.exists():
        return {}
    try:
        payload = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    raw = payload.get(UNEXTRACTABLE_BODY_URLS_KEY) if isinstance(payload, dict) else None
    if not isinstance(raw, dict):
        return {}
    cutoff = (now or datetime.now(UTC)) - timedelta(days=UNEXTRACTABLE_BODY_RETRY_DAYS)
    kept: dict[str, str] = {}
    for url, stamp in raw.items():
        try:
            when = datetime.fromisoformat(str(stamp))
        except ValueError:
            continue
        if (when if when.tzinfo else when.replace(tzinfo=UTC)) >= cutoff:
            kept[str(url)] = str(stamp)
    return kept


def drop_known_unextractable_rows(
    rows: list[dict[str, Any]], known: dict[str, str]
) -> list[dict[str, Any]]:
    """Drop bodiless direct-feed rows whose URL already failed body extraction."""
    if not known:
        return rows
    return [
        row
        for row in rows
        if row.get("has_body")
        or str(row.get("source") or "") not in UNEXTRACTABLE_BODY_SOURCES
        or str(row.get("url") or "") not in known
    ]


def drop_attempted_unextractable_rows(
    rows: list[dict[str, Any]],
    attempted_ids: set[str],
    known: dict[str, str],
    *,
    now: datetime | None = None,
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Drop direct-feed rows still bodiless after a body attempt; record their URLs."""
    stamp = (now or datetime.now(UTC)).isoformat()
    updated = dict(known)
    kept: list[dict[str, Any]] = []
    for row in rows:
        url = str(row.get("url") or "")
        if (
            not row.get("has_body")
            and str(row.get("source") or "") in UNEXTRACTABLE_BODY_SOURCES
            and str(row.get("id") or "") in attempted_ids
            and url
        ):
            updated.setdefault(url, stamp)
            continue
        kept.append(row)
    return kept, updated


def refresh_uk_filing_listings_into_index(
    filings_dir: Path,
    *,
    ticker: str,
    company_name: str,
    market: str | None = "ftse350",
    max_investegate_items: int = _INVESTEGATE_MAX_ITEMS,
    max_rns_items: int = 40,
    max_ch_accounts: int | None = None,
) -> dict[str, Any]:
    """
    Merge fresh Investegate / ticker-api / CH listing rows before UK body refetch.

    Gap-closure refetch only downloads bodies for indexed rows. Issuer pages can
    publish new statutory RNS (e.g. KGF.L Half Year Results) after the last index
    write; listing refresh merges them so refetch and reconcile can attach bodies.
    """
    from value_investor.research.companies_house import (
        DEFAULT_MAX_ACCOUNTS,
        fetch_filings_companies_house,
    )
    from value_investor.storage import write_json

    filings_dir = Path(filings_dir)
    filings_dir.mkdir(parents=True, exist_ok=True)
    index_path = filings_dir / "filings_index.json"
    prior = _load_prior_filings_rows(filings_dir)
    prior_keys = {_merge_filings_row_key(row) for row in prior}
    if max_ch_accounts is None:
        max_ch_accounts = DEFAULT_MAX_ACCOUNTS
    listing_groups = [
        fetch_filings_ticker_api(
            ticker=ticker,
            company_name=company_name,
            max_items=max_rns_items,
        ),
        fetch_filings_investegate_company(
            ticker=ticker,
            company_name=company_name,
            max_items=max_investegate_items,
        ),
        fetch_filings_companies_house(
            ticker=ticker,
            company_name=company_name,
            max_accounts=int(max_ch_accounts),
        ),
        fetch_filings_ir_allowlist(ticker),
    ]
    discovered = merge_filings(*listing_groups)
    cleaned_discovered: list[dict[str, Any]] = []
    for row in discovered:
        item = dict(row)
        if not item.get("has_body"):
            item["has_body"] = False
            item["body_path"] = None
        cleaned_discovered.append(item)
    merged = merge_filings(prior, cleaned_discovered)
    merged_keys = {_merge_filings_row_key(row) for row in merged}
    added_keys = merged_keys - prior_keys
    added_interim = sum(
        1
        for row in merged
        if _merge_filings_row_key(row) in added_keys and str(row.get("period") or "") == "interim"
    )
    if not added_keys and prior:
        return {
            "prior_count": len(prior),
            "merged_count": len(merged),
            "added": 0,
            "added_interim": 0,
            "note": "unchanged",
        }
    payload: dict[str, Any] = {}
    if index_path.exists():
        try:
            payload = json.loads(index_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            payload = {}
    sources_used = sorted({str(row.get("source")) for row in merged if row.get("source")})
    index = {
        "ticker": ticker,
        "company_name": company_name,
        "market": payload.get("market") or market,
        "regime": payload.get("regime") or "uk_rns",
        "fetched_at": payload.get("fetched_at") or datetime.now(UTC).isoformat(),
        "note": payload.get("note")
        or (
            "Scan-then-target listing merge (no body download). "
            "Bodies filled by subsequent deepen pass."
        ),
        "sources_used": sources_used,
        "summary": summarize_filings(merged),
        "filings": merged,
        "listing_refresh_at": datetime.now(UTC).isoformat(),
    }
    write_json(index_path, index, compact=True, compress=False)
    return {
        "prior_count": len(prior),
        "merged_count": len(merged),
        "added": len(added_keys),
        "added_interim": added_interim,
        "note": "refresh_uk_filing_listings_into_index",
    }


def reconcile_filing_body_flags(
    filings: list[dict[str, Any]],
    bodies_dir: Path,
    *,
    company_name: str,
    ticker: str,
) -> list[dict[str, Any]]:
    """
    Re-link on-disk body files when index rows lost ``has_body`` during a rewrite.

    Refetch passes may download ``bodies/{id}.txt`` then a later ``ingest_filings``
    re-ingest clears flags without deleting the files. Book metrics use index
    ``summary.with_body``, so reconciliation prevents silent net-downgrades.
    """
    bodies_dir = Path(bodies_dir)
    reconciled: list[dict[str, Any]] = []
    restored = 0
    for row in filings:
        item = dict(row)
        if item.get("has_body"):
            reconciled.append(item)
            continue
        row_id = str(item.get("id") or "").strip()
        if not row_id:
            reconciled.append(item)
            continue
        candidate = bodies_dir / f"{row_id}.txt"
        if not candidate.is_file():
            reconciled.append(item)
            continue
        try:
            sample = candidate.read_text(encoding="utf-8", errors="replace")[:4000]
        except OSError:
            reconciled.append(item)
            continue
        if _body_clearly_misattributed(sample, company_name, ticker):
            reconciled.append(item)
            continue
        if not _filing_text_is_substantive(sample):
            reconciled.append(item)
            continue
        item["has_body"] = True
        item["body_path"] = str(candidate)
        restored += 1
        reconciled.append(item)
    if restored:
        logger.info(
            "Reconciled %d filing body flag(s) from disk for %s",
            restored,
            ticker,
        )
    return reconciled


def reconcile_filings_index_body_flags(
    filings_dir: Path,
    *,
    company_name: str,
    ticker: str,
) -> dict[str, Any]:
    """Reconcile ``filings_index.json`` body flags against on-disk ``bodies/*.txt``."""
    from value_investor.storage import read_json, write_json

    filings_dir = Path(filings_dir)
    index_path = filings_dir / "filings_index.json"
    if not index_path.exists():
        return {"restored": 0, "with_body_before": 0, "with_body_after": 0, "note": "no index"}
    try:
        payload = read_json(index_path)
    except (OSError, ValueError, TypeError) as exc:
        return {
            "restored": 0,
            "with_body_before": 0,
            "with_body_after": 0,
            "note": str(exc),
        }
    filings = list(payload.get("filings") or [])
    before = sum(1 for row in filings if row.get("has_body"))
    reconciled = reconcile_filing_body_flags(
        filings,
        filings_dir / "bodies",
        company_name=company_name,
        ticker=ticker,
    )
    after = sum(1 for row in reconciled if row.get("has_body"))
    restored = after - before
    if restored > 0:
        payload["filings"] = reconciled
        payload["summary"] = summarize_filings(reconciled)
        payload["reconciled_at"] = datetime.now(UTC).isoformat()
        write_json(index_path, payload, compact=True, compress=False)
    return {
        "restored": restored,
        "with_body_before": before,
        "with_body_after": after,
        "note": "reconcile_filings_index_body_flags",
    }


def prune_orphaned_filing_bodies(filings_dir: Path) -> dict[str, Any]:
    """
    Delete ``bodies/*.txt`` files not referenced by ``filings_index.json``.

    Orphaned bodies can remain after SEC homonym collisions or index rewrites.
    """
    filings_dir = Path(filings_dir)
    index_path = filings_dir / "filings_index.json"
    bodies_dir = filings_dir / "bodies"
    if not bodies_dir.is_dir():
        return {"removed": 0, "kept": 0, "removed_paths": []}
    referenced: set[str] = set()
    if index_path.exists():
        try:
            payload = json.loads(index_path.read_text(encoding="utf-8"))
            for row in payload.get("filings") or []:
                row_id = str(row.get("id") or "").strip()
                if row_id:
                    referenced.add(row_id)
        except (OSError, ValueError, TypeError):
            referenced = set()
    removed_paths: list[str] = []
    kept = 0
    for path in sorted(bodies_dir.glob("*.txt")):
        if path.stem in referenced:
            kept += 1
            continue
        try:
            path.unlink()
            removed_paths.append(str(path))
        except OSError as exc:
            logger.debug("Failed to prune orphaned body %s: %s", path, exc)
    if removed_paths:
        logger.info(
            "Pruned %d orphaned filing body file(s) under %s", len(removed_paths), bodies_dir
        )
    return {"removed": len(removed_paths), "kept": kept, "removed_paths": removed_paths}


def prune_misattributed_filing_bodies(
    filings_dir: Path,
    *,
    company_name: str,
    ticker: str,
) -> dict[str, Any]:
    """
    Drop body files whose text clearly belongs to a different issuer.

    Clears ``has_body`` on affected index rows and deletes the body file.
    """
    filings_dir = Path(filings_dir)
    index_path = filings_dir / "filings_index.json"
    bodies_dir = filings_dir / "bodies"
    if not index_path.exists() or not bodies_dir.is_dir():
        return {"removed": 0, "cleared_rows": 0, "removed_paths": []}
    try:
        payload = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError) as exc:
        return {"removed": 0, "cleared_rows": 0, "removed_paths": [], "note": str(exc)}
    filings = list(payload.get("filings") or [])
    removed_paths: list[str] = []
    cleared_rows = 0
    for row in filings:
        if not row.get("has_body"):
            continue
        row_id = str(row.get("id") or "")
        body_path = row.get("body_path")
        candidate = Path(str(body_path)) if body_path else bodies_dir / f"{row_id}.txt"
        if not candidate.is_file():
            continue
        try:
            sample = candidate.read_text(encoding="utf-8", errors="replace")[:4000]
        except OSError:
            continue
        if not _body_clearly_misattributed(sample, company_name, ticker):
            continue
        try:
            candidate.unlink()
            removed_paths.append(str(candidate))
        except OSError:
            pass
        row["has_body"] = False
        row["body_path"] = None
        cleared_rows += 1
    if cleared_rows:
        payload["filings"] = filings
        payload["summary"] = summarize_filings(filings)
        from value_investor.storage import write_json

        write_json(index_path, payload, compact=True, compress=False)
        logger.info(
            "Pruned %d misattributed filing body file(s) for %s",
            len(removed_paths),
            ticker,
        )
    return {
        "removed": len(removed_paths),
        "cleared_rows": cleared_rows,
        "removed_paths": removed_paths,
    }


def _ir_allowlist_statutory_annual_report_row(ticker: str) -> dict[str, Any] | None:
    """Best IR allowlist row for the statutory annual report PDF (FCA NSM / issuer mirror)."""
    rows = fetch_filings_ir_allowlist(ticker)
    annual = [
        row
        for row in rows
        if str(row.get("period") or "") == "annual" and _ir_allowlist_statutory_rank(row) == 0
    ]
    if not annual:
        return None
    annual.sort(
        key=lambda row: (
            0 if re.search(r"annual-report-20\d{2}", str(row.get("url") or ""), re.I) else 1,
            str(row.get("url") or ""),
        )
    )
    return annual[0]


def _investegate_fca_nsm_annual_report_url(
    ticker: str,
    company_name: str,
    *,
    investegate_cache: list[dict[str, Any]] | None = None,
) -> str | None:
    """Resolve an LSE RNS PDF URL for the annual report (FCA National Storage Mechanism)."""
    cache = investegate_cache
    if cache is None:
        cache = fetch_filings_investegate_company(ticker=ticker, company_name=company_name)
    best_url: str | None = None
    best_score = -1
    for row in cache:
        headline = str(row.get("headline") or "").lower()
        if "annual report" not in headline:
            continue
        score = 0
        if classify_filing_period(headline) == "annual":
            score += 40
        if "accounts" in headline:
            score += 20
        if re.search(r"20\d{2}", headline):
            score += 10
        ig_url = str(row.get("url") or "")
        pdf_url = resolve_investegate_lse_pdf_url(ig_url)
        if not pdf_url or not _is_lse_rns_pdf_url(pdf_url):
            continue
        if score > best_score:
            best_score = score
            best_url = pdf_url
    return best_url


def _fetch_fca_nsm_annual_report_body(
    ticker: str,
    company_name: str,
    *,
    investegate_cache: list[dict[str, Any]] | None = None,
) -> tuple[str | None, str | None]:
    """
    Download FY annual report narrative from IR allowlist or FCA NSM (LSE RNS PDF).

    Returns ``(body, source)`` where ``source`` is ``ir_allowlist`` or ``fca_nsm_lse_pdf``.
    """
    ir_row = _ir_allowlist_statutory_annual_report_row(ticker)
    if ir_row:
        body, fetch_source = _fetch_ir_allowlist_body(
            ir_row,
            ticker=ticker,
            company_name=company_name,
            investegate_cache=investegate_cache,
        )
        if body:
            return body, fetch_source or "ir_allowlist"
    nsm_url = _investegate_fca_nsm_annual_report_url(
        ticker,
        company_name,
        investegate_cache=investegate_cache,
    )
    if nsm_url:
        body = fetch_filing_body(nsm_url)
        if body and _filing_text_is_substantive(body, min_chars=400):
            return body, "fca_nsm_lse_pdf"
        for alt_body, _parser in _fetch_ir_pdf_alternate_candidates(nsm_url):
            if _filing_text_is_substantive(alt_body, min_chars=400):
                return alt_body, "fca_nsm_lse_pdf"
    return None, None


def _merge_ch_body_with_annual_report_supplement(ch_text: str, supplement: str) -> str:
    """Replace garbled CH OCR with the annual report extract; otherwise prepend supplement."""
    if _ch_body_is_garbled_ocr(ch_text):
        merged = supplement
    else:
        merged = f"{supplement.strip()}\n\n---\n\n{ch_text.strip()}".strip()
    if len(merged) > FILINGS_BODY_MAX_CHARS:
        merged = merged[:FILINGS_BODY_MAX_CHARS] + "\n\n[truncated]"
    return merged


def supplement_garbled_ch_filing_bodies(
    filings_dir: Path,
    *,
    ticker: str,
    company_name: str,
    max_bodies: int = 3,
) -> dict[str, Any]:
    """
    Replace or supplement garbled Companies House OCR with FY annual report PDF/iXBRL text.

    Prefers IR allowlist statutory annual reports, then FCA NSM (LSE RNS PDF) via Investegate.
    """
    filings_dir = Path(filings_dir)
    index_path = filings_dir / "filings_index.json"
    bodies_dir = filings_dir / "bodies"
    if not index_path.exists() or not str(ticker or "").upper().endswith(".L"):
        return {
            "attempted": 0,
            "supplemented": 0,
            "note": "skip_non_uk_or_missing_index",
        }
    try:
        payload = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError) as exc:
        return {"attempted": 0, "supplemented": 0, "note": f"unreadable index: {exc}"}

    filings = normalize_companies_house_index_rows(list(payload.get("filings") or []))
    ch_rows = [row for row in filings if _is_ch_filing_row(row)]
    targets: list[tuple[dict[str, Any], str]] = []
    for row in ch_rows:
        if not row.get("has_body"):
            continue
        row_id = str(row.get("id") or "")
        body_path = row.get("body_path")
        candidate = Path(str(body_path)) if body_path else bodies_dir / f"{row_id}.txt"
        if not candidate.is_file():
            continue
        try:
            text = candidate.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if not _ch_body_is_garbled_ocr(text) and not (
            _ch_body_lacks_financial_depth(text) and str(row.get("period") or "") == "annual"
        ):
            continue
        targets.append((row, text))

    if not targets:
        return {"attempted": 0, "supplemented": 0, "note": "no garbled CH bodies"}

    investegate_cache = fetch_filings_investegate_company(
        ticker=ticker,
        company_name=company_name,
    )
    supplement_body, supplement_source = _fetch_fca_nsm_annual_report_body(
        ticker,
        company_name,
        investegate_cache=investegate_cache,
    )
    if not supplement_body:
        return {
            "attempted": len(targets),
            "supplemented": 0,
            "note": "annual_report_supplement_unavailable",
        }

    supplemented = 0
    updated_by_id = {str(row.get("id") or ""): row for row in filings}
    bodies_dir.mkdir(parents=True, exist_ok=True)
    for row, existing in targets[: max(0, int(max_bodies))]:
        row_id = str(row.get("id") or "")
        merged = _merge_ch_body_with_annual_report_supplement(existing, supplement_body)
        if _ch_body_lacks_financial_depth(merged):
            continue
        path = bodies_dir / f"{row_id}.txt"
        path.write_text(merged, encoding="utf-8")
        item = dict(updated_by_id.get(row_id) or row)
        item["has_body"] = True
        item["body_path"] = str(path)
        item["annual_report_supplement_source"] = supplement_source
        item["annual_report_supplement_at"] = datetime.now(UTC).isoformat()
        updated_by_id[row_id] = item
        supplemented += 1

    if supplemented:
        refreshed = [updated_by_id.get(str(row.get("id") or ""), row) for row in filings]
        payload["filings"] = refreshed
        payload["summary"] = summarize_filings(refreshed)
        payload["ch_annual_report_supplemented_at"] = datetime.now(UTC).isoformat()
        index_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    return {
        "attempted": len(targets),
        "supplemented": supplemented,
        "supplement_source": supplement_source,
        "note": "supplement_garbled_ch_filing_bodies",
    }


UK_RNS_THIN_BODY_MIN_TOTAL = 3
_UK_RNS_NON_CH_BODY_SOURCES = frozenset(
    {
        "sec_edgar",
        "ir_allowlist",
        "companies_house",
    }
)


def _is_uk_rns_body_row(row: dict[str, Any]) -> bool:
    """Indexed UK announcement row that is not CH statutory accounts or IR/SEC supplements."""
    if _is_ch_filing_row(row):
        return False
    source = str(row.get("source") or "")
    if source in _UK_RNS_NON_CH_BODY_SOURCES:
        return False
    return True


def uk_rns_bodies_empty_or_thin(
    filings: list[dict[str, Any]],
    *,
    bodies_dir: Path,
    min_total_bodies: int = UK_RNS_THIN_BODY_MIN_TOTAL,
) -> bool:
    """
    True when RNS-derived bodies are missing or too thin to support FINANCIAL REVIEW.

    Triggers Companies House filed-accounts PDF supplement (document-api → ``bodies/``).
    """
    bodies_dir = Path(bodies_dir)
    rns_rows = [row for row in filings if _is_uk_rns_body_row(row)]
    substantive_rns = 0
    statutory_rns = 0
    indexed_statutory = False
    for row in rns_rows:
        period = str(row.get("period") or "")
        headline = str(row.get("headline") or "")
        if period in {"annual", "interim"} and _is_statutory_results_headline(headline):
            indexed_statutory = True
        if not row.get("has_body"):
            continue
        path = _resolve_filing_body_path_for_row(row, bodies_dir)
        if path is None:
            continue
        try:
            from value_investor.library_remote import (
                LibraryDataMissError,
                note_library_data_miss,
                read_filing_body_text,
            )

            text = read_filing_body_text(path)
        except (OSError, LibraryDataMissError) as exc:
            if isinstance(exc, LibraryDataMissError):
                note_library_data_miss(exc)
            continue
        if not _filing_text_is_substantive(text, min_chars=200):
            continue
        substantive_rns += 1
        if period in {"annual", "interim"} and _is_statutory_results_headline(headline):
            statutory_rns += 1
    total_with_body = sum(1 for row in filings if row.get("has_body"))
    if substantive_rns == 0:
        return True
    if total_with_body < min_total_bodies:
        return True
    if indexed_statutory and statutory_rns == 0:
        return True
    return False


def supplement_companies_house_pdf_bodies_when_rns_thin(
    filings_dir: Path,
    *,
    ticker: str,
    company_name: str,
    max_bodies: int = 6,
) -> dict[str, Any]:
    """
    When UK RNS bodies are empty or thin, index CH accounts (if needed) and fetch PDF/iXBRL bodies.

    Writes plain-text extracts under ``filings/bodies/*.txt`` via document-api download.
    """
    from value_investor.research.companies_house import fetch_filings_companies_house

    filings_dir = Path(filings_dir)
    bodies_dir = filings_dir / "bodies"
    index_path = filings_dir / "filings_index.json"
    prior = _load_prior_filings_rows(filings_dir)
    if not prior:
        return {"skipped": True, "note": "no filings_index"}
    if not uk_rns_bodies_empty_or_thin(prior, bodies_dir=bodies_dir):
        return {"skipped": True, "note": "rns_bodies_sufficient"}

    ch_rows = fetch_filings_companies_house(ticker=ticker, company_name=company_name)
    if ch_rows:
        payload: dict[str, Any] = {}
        if index_path.is_file():
            try:
                payload = json.loads(index_path.read_text(encoding="utf-8"))
            except (OSError, ValueError, TypeError):
                payload = {}
        merged = normalize_companies_house_index_rows(
            merge_filings(list(payload.get("filings") or prior), ch_rows)
        )
        payload["filings"] = merged
        payload["summary"] = summarize_filings(merged)
        payload["ch_supplement_listing_at"] = datetime.now(UTC).isoformat()
        index_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    refetch = refetch_companies_house_filing_bodies(
        filings_dir,
        max_bodies=max_bodies,
        ticker=ticker,
        company_name=company_name,
    )
    refetch["skipped"] = False
    refetch["note"] = "supplement_companies_house_pdf_bodies_when_rns_thin"
    return refetch


def _ch_refetch_zero_body_listed_accounts_retry(
    filings_dir: Path,
    *,
    ticker: str,
    company_name: str,
) -> dict[str, Any]:
    """
    When CH refetch leaves zero bodies, run document-api → PDF/OCR listed-accounts fetch.

    Merges fresh CH filing rows into the index when missing and persists extract text.
    """
    from value_investor.research.companies_house import (
        fetch_filings_companies_house,
        fetch_uk_listed_ch_filed_accounts_pdf_body,
    )

    norm = (ticker or "").strip().upper()
    if not norm.endswith(".L"):
        return {"attempted": 0, "fetched": 0, "note": "not_uk_listed"}
    index_path = filings_dir / "filings_index.json"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True, exist_ok=True)
    try:
        payload = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError) as exc:
        return {"attempted": 0, "fetched": 0, "note": str(exc)}

    filings = normalize_companies_house_index_rows(list(payload.get("filings") or []))
    before = sum(1 for row in filings if row.get("has_body"))
    pipeline = fetch_uk_listed_ch_filed_accounts_pdf_body(
        ticker=norm,
        company_name=company_name,
    )
    retry_log: list[dict[str, Any]] = [
        {
            "outcome": "listed_accounts_pipeline",
            "note": str(pipeline.get("note") or ""),
            "document_metadata_url": pipeline.get("document_metadata_url"),
            "skipped": bool(pipeline.get("skipped")),
        }
    ]
    if pipeline.get("skipped") or not pipeline.get("body"):
        return {
            "attempted": 1,
            "fetched": 0,
            "with_body_before": before,
            "with_body_after": before,
            "retry_log": retry_log,
            "note": str(pipeline.get("note") or "listed_accounts_no_body"),
        }

    body = str(pipeline["body"])
    filing_id = str(pipeline.get("filing_id") or "").strip()
    meta_url = str(pipeline.get("document_metadata_url") or "")
    ch_rows = fetch_filings_companies_house(ticker=norm, company_name=company_name)
    merged = (
        normalize_companies_house_index_rows(merge_filings(filings, ch_rows))
        if ch_rows
        else list(filings)
    )

    target_id = ""
    if meta_url:
        for row in merged:
            row_url = str(row.get("document_metadata_url") or row.get("url") or "")
            if row_url == meta_url:
                target_id = str(row.get("id") or "")
                break
    if not target_id:
        target_id = filing_id or f"ch_listed_{hashlib.sha256(meta_url.encode()).hexdigest()[:12]}"
    if not any(str(row.get("id") or "") == target_id for row in merged):
        merged = normalize_companies_house_index_rows(
            [
                *merged,
                {
                    "id": target_id,
                    "source": "companies_house",
                    "headline": "Companies House accounts — listed retry",
                    "url": meta_url,
                    "document_metadata_url": meta_url,
                    "period": "annual",
                    "has_body": False,
                    "priority": 140,
                },
            ]
        )

    known_body_hashes = _filing_body_hashes_from_rows(merged, bodies_dir=bodies_dir)
    content_hash, dup_reason = _reject_duplicate_filing_body_hash(
        target_id,
        body,
        known_body_hashes,
    )
    if dup_reason:
        return {
            "attempted": 1,
            "fetched": 0,
            "with_body_before": before,
            "with_body_after": before,
            "retry_log": retry_log,
            "note": dup_reason,
        }

    path = bodies_dir / f"{target_id}.txt"
    path.write_text(body, encoding="utf-8")
    updated: list[dict[str, Any]] = []
    fetched = 0
    for row in merged:
        item = dict(row)
        if str(item.get("id") or "") == target_id:
            item["has_body"] = True
            item["body_path"] = str(path)
            item["body_content_hash"] = content_hash
            item = _apply_headline_period(item, body_snippet=body[:4000])
            fetched = 1
        updated.append(item)

    payload["filings"] = updated
    payload["summary"] = summarize_filings(updated)
    payload["ch_zero_body_listed_retry_at"] = datetime.now(UTC).isoformat()
    index_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    after = sum(1 for row in updated if row.get("has_body"))
    retry_log.append(
        {
            "filing_id": target_id,
            "url": meta_url,
            "outcome": "fetched",
            "source": "document_api_pdf_ocr",
        }
    )
    return {
        "attempted": 1,
        "fetched": fetched,
        "with_body_before": before,
        "with_body_after": after,
        "retry_log": retry_log,
        "note": "ch_zero_body_listed_accounts_retry",
    }


def refetch_companies_house_filing_bodies(
    filings_dir: Path,
    *,
    max_bodies: int = 20,
    max_retries: int = 1,
    ticker: str = "",
    company_name: str = "",
) -> dict[str, Any]:
    """
    Re-download filed-accounts PDF/iXBRL bodies for indexed CH rows without text.

    Used by ingest-improvement and gap-fill when ``filings_with_body`` is zero
    but ``filings_index.json`` already lists Companies House document URLs.
    """
    filings_dir = Path(filings_dir)
    index_path = filings_dir / "filings_index.json"
    bodies_dir = filings_dir / "bodies"
    if not index_path.exists():
        return {
            "attempted": 0,
            "fetched": 0,
            "with_body_before": 0,
            "with_body_after": 0,
            "note": "no filings_index.json",
        }
    try:
        payload = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError) as exc:
        return {
            "attempted": 0,
            "fetched": 0,
            "with_body_before": 0,
            "with_body_after": 0,
            "note": f"unreadable index: {exc}",
        }

    filings = normalize_companies_house_index_rows(list(payload.get("filings") or []))
    before = sum(1 for row in filings if row.get("has_body"))
    bodies_dir.mkdir(parents=True, exist_ok=True)
    ch_rows = [row for row in filings if _is_ch_filing_row(row)]
    missing = [row for row in ch_rows if _ch_row_needs_body_refetch(row, bodies_dir)]
    if not missing:
        empty_result: dict[str, Any] = {
            "attempted": 0,
            "fetched": 0,
            "failed": 0,
            "retries_used": 0,
            "retry_log": [],
            "with_body_before": before,
            "with_body_after": before,
            "zero_success_alert": False,
            "note": "no missing CH bodies",
        }
        if before == 0 and ticker and company_name:
            zero_retry = _ch_refetch_zero_body_listed_accounts_retry(
                filings_dir,
                ticker=ticker,
                company_name=company_name,
            )
            empty_result["zero_body_listed_retry"] = zero_retry
            empty_result["fetched"] = int(zero_retry.get("fetched") or 0)
            empty_result["with_body_after"] = int(zero_retry.get("with_body_after") or before)
            empty_result["retry_log"] = list(zero_retry.get("retry_log") or [])
            empty_result["zero_success_alert"] = (
                int(zero_retry.get("attempted") or 0) > 0 and int(empty_result["fetched"]) == 0
            )
        return empty_result

    ranked_missing = _rank_ch_refetch_candidates(missing)
    selected_ids = {
        str(row.get("id") or "")
        for row in ranked_missing[: max(0, int(max_bodies))]
        if str(row.get("id") or "")
    }
    enriched_by_id = {
        str(row.get("id") or ""): row for row in ranked_missing if str(row.get("id") or "")
    }

    downloaded = 0
    retries_used = 0
    failed = 0
    retry_log: list[dict[str, Any]] = []
    known_body_hashes = _filing_body_hashes_from_rows(filings, bodies_dir=bodies_dir)
    updated: list[dict[str, Any]] = []
    for row in filings:
        item = dict(row)
        row_id = str(item.get("id") or "")
        enriched = enriched_by_id.get(row_id)
        if enriched is not None:
            for key in ("period", "entity_type", "priority"):
                if enriched.get(key) is not None:
                    item[key] = enriched[key]
        if (
            downloaded < max_bodies
            and row_id in selected_ids
            and _ch_row_needs_body_refetch(item, bodies_dir)
        ):
            row_url = str(item.get("document_metadata_url") or item.get("url") or "")
            body = None
            for attempt in range(max_retries + 1):
                body = _fetch_companies_house_body(item)
                if body:
                    retry_log.append(
                        {
                            "filing_id": row_id,
                            "url": row_url,
                            "attempt": attempt + 1,
                            "outcome": "fetched",
                            "source": "document_api",
                        }
                    )
                    break
                if attempt < max_retries:
                    retries_used += 1
                    retry_log.append(
                        {
                            "filing_id": row_id,
                            "url": row_url,
                            "attempt": attempt + 1,
                            "outcome": "retry",
                            "source": None,
                        }
                    )
                else:
                    failed += 1
                    retry_log.append(
                        {
                            "filing_id": row_id,
                            "url": row_url,
                            "attempt": attempt + 1,
                            "outcome": "failed",
                            "source": None,
                        }
                    )
            if body:
                item = _apply_headline_period(item, body_snippet=body[:4000])
                valid, _reason = _validate_filing_body_period_content(item, body)
                if not valid:
                    body = None
                else:
                    content_hash, dup_reason = _reject_duplicate_filing_body_hash(
                        row_id,
                        body,
                        known_body_hashes,
                    )
                    if dup_reason:
                        body = None
                    else:
                        filename = f"{item['id']}.txt"
                        path = bodies_dir / filename
                        path.write_text(body, encoding="utf-8")
                        item["has_body"] = True
                        item["body_path"] = str(path)
                        item["body_content_hash"] = content_hash
                        known_body_hashes[content_hash] = row_id
                        downloaded += 1
            if body is None and item.get("has_body"):
                item["has_body"] = False
                item["body_path"] = None
        updated.append(item)

    after = sum(1 for row in updated if row.get("has_body"))
    payload["filings"] = updated
    payload["summary"] = summarize_filings(updated)
    payload["ch_refetched_at"] = datetime.now(UTC).isoformat()
    index_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    zero_success_alert = len(missing) > 0 and downloaded == 0 and after == before
    zero_retry: dict[str, Any] | None = None
    if zero_success_alert and ticker and company_name:
        zero_retry = _ch_refetch_zero_body_listed_accounts_retry(
            filings_dir,
            ticker=ticker,
            company_name=company_name,
        )
        retry_log.extend(list(zero_retry.get("retry_log") or []))
        if int(zero_retry.get("fetched") or 0) > 0:
            downloaded += int(zero_retry.get("fetched") or 0)
            after = int(zero_retry.get("with_body_after") or after)
            zero_success_alert = False
    elif zero_success_alert:
        logger.warning(
            "Companies House refetch fetched zero bodies for %s (%d indexed gap(s))",
            ticker or "unknown",
            len(missing),
        )

    result: dict[str, Any] = {
        "attempted": len(missing),
        "fetched": downloaded,
        "failed": failed,
        "retries_used": retries_used,
        "retry_log": retry_log,
        "with_body_before": before,
        "with_body_after": after,
        "zero_success_alert": zero_success_alert,
        "note": "refetch_companies_house_filing_bodies",
    }
    if zero_retry is not None:
        result["zero_body_listed_retry"] = zero_retry
    if ticker and company_name:
        supplement = supplement_garbled_ch_filing_bodies(
            filings_dir,
            ticker=ticker,
            company_name=company_name,
            max_bodies=max(1, min(3, max_bodies)),
        )
        result["annual_report_supplement"] = supplement
        if int(supplement.get("supplemented") or 0) > 0:
            try:
                payload = json.loads(index_path.read_text(encoding="utf-8"))
            except (OSError, ValueError, TypeError):
                pass
            else:
                result["with_body_after"] = sum(
                    1 for row in payload.get("filings") or [] if row.get("has_body")
                )
    return result


def refetch_investegate_filing_bodies(
    filings_dir: Path,
    *,
    ticker: str,
    company_name: str,
    max_bodies: int = 20,
) -> dict[str, Any]:
    """
    Resolve Google News wrappers to Investegate/LSE PDFs and download RNS bodies.

    Used by ingest-improvement and gap-fill when indexed UK RNS rows lack text.
    """
    filings_dir = Path(filings_dir)
    index_path = filings_dir / "filings_index.json"
    bodies_dir = filings_dir / "bodies"
    if not index_path.exists():
        return {
            "attempted": 0,
            "fetched": 0,
            "with_body_before": 0,
            "with_body_after": 0,
            "note": "no filings_index.json",
        }
    try:
        payload = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError) as exc:
        return {
            "attempted": 0,
            "fetched": 0,
            "with_body_before": 0,
            "with_body_after": 0,
            "note": f"unreadable index: {exc}",
        }

    filings = list(payload.get("filings") or [])
    before = sum(1 for row in filings if row.get("has_body"))
    enriched = enrich_filing_rows(
        filings,
        ticker=ticker,
        company_name=company_name,
    )
    filtered = filter_misattributed_filings(
        enriched,
        company_name=company_name,
        ticker=ticker,
        regime="uk_rns",
    )
    misattributed_pruned = len(enriched) - len(filtered)
    if misattributed_pruned:
        logger.info(
            "Pruned %d misattributed filing row(s) for %s during Investegate refetch",
            misattributed_pruned,
            ticker,
        )
    enriched = filtered
    enriched, rns_doc_deduped = dedupe_rns_index_rows(
        enriched,
        filings_dir=filings_dir,
    )
    google_news_rejected = sum(
        1
        for row in enriched
        if not row.get("has_body") and "news.google.com" in str(row.get("url") or "")
    )
    missing = [row for row in enriched if _rns_row_needs_body_refetch(row, filings_dir)]
    missing.sort(key=_investegate_refetch_rank_key)
    other_results_candidates = sum(1 for row in missing if _is_other_results_rns_row(row))
    index_changed = enriched != filings or misattributed_pruned > 0 or rns_doc_deduped > 0
    if not missing:
        if index_changed:
            payload["filings"] = enriched
            payload["summary"] = summarize_filings(enriched)
            index_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        return {
            "attempted": 0,
            "fetched": 0,
            "with_body_before": before,
            "with_body_after": before,
            "google_news_rejected": google_news_rejected,
            "misattributed_pruned": misattributed_pruned,
            "note": "no missing Investegate/LSE bodies",
        }

    bodies_dir.mkdir(parents=True, exist_ok=True)
    downloaded = 0
    body_rejected = 0
    html_fallbacks = 0
    lse_html_fallbacks = 0
    known_body_hashes = _filing_body_hashes_from_rows(enriched, bodies_dir=bodies_dir)
    updated: list[dict[str, Any]] = []
    missing_ids = {row.get("id") for row in missing}
    enriched.sort(
        key=lambda row: (
            0 if row.get("id") in missing_ids else 1,
            *_investegate_refetch_rank_key(row),
        )
    )
    for row in enriched:
        item = dict(row)
        if (
            downloaded < max_bodies
            and item.get("id") in missing_ids
            and item.get("url")
            and _rns_row_needs_body_refetch(item, filings_dir)
        ):
            if item.get("has_body"):
                item = {**item, "has_body": False, "body_path": None, "body_content_hash": None}
            item = _standardise_rns_index_row_url(item)
            body, extracted_headline = _fetch_rns_filing_body_for_refetch(str(item["url"]))
            if body:
                if extracted_headline:
                    html_fallbacks += 1
                    if _is_lse_rns_url(str(item["url"])):
                        lse_html_fallbacks += 1
                item, reject_reason = _try_persist_rns_filing_body(
                    item,
                    body,
                    company_name=company_name,
                    ticker=ticker,
                    bodies_dir=bodies_dir,
                    extracted_headline=extracted_headline,
                    known_body_hashes=known_body_hashes,
                )
                if reject_reason:
                    body_rejected += 1
                elif item.get("has_body"):
                    downloaded += 1
        updated.append(item)

    after = sum(1 for row in updated if row.get("has_body"))
    payload["filings"] = updated
    payload["summary"] = summarize_filings(updated)
    payload["investegate_refetched_at"] = datetime.now(UTC).isoformat()
    index_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return {
        "attempted": len(missing),
        "fetched": max(0, after - before),
        "with_body_before": before,
        "with_body_after": after,
        "google_news_rejected": google_news_rejected,
        "misattributed_pruned": misattributed_pruned,
        "body_rejected": body_rejected,
        "html_fallbacks": html_fallbacks,
        "lse_html_fallbacks": lse_html_fallbacks,
        "other_results_candidates": other_results_candidates,
        "note": "refetch_investegate_filing_bodies",
    }


def refetch_indexed_without_body_filing_bodies(
    filings_dir: Path,
    *,
    ticker: str,
    company_name: str,
    max_bodies: int = 20,
) -> dict[str, Any]:
    """
    Universal pipeline for indexed rows lacking bodies on UK RNS tickers.

    Resolves Google News wrappers to Investegate/LSE direct HTML/PDF URLs,
    rejects unresolvable Google News wrappers, then downloads announcement text.
    """
    investegate = refetch_investegate_filing_bodies(
        filings_dir,
        ticker=ticker,
        company_name=company_name,
        max_bodies=max_bodies,
    )
    ticker_rns = refetch_ticker_rns_api_filing_bodies(
        filings_dir,
        ticker=ticker,
        company_name=company_name,
        max_bodies=max_bodies,
    )
    before = int(investegate.get("with_body_before") or 0)
    after = int(ticker_rns.get("with_body_after") or investegate.get("with_body_after") or before)
    return {
        "investegate": investegate,
        "ticker_rns": ticker_rns,
        "attempted": int(investegate.get("attempted") or 0) + int(ticker_rns.get("attempted") or 0),
        "fetched": int(investegate.get("fetched") or 0) + int(ticker_rns.get("fetched") or 0),
        "with_body_before": before,
        "with_body_after": after,
        "google_news_rejected": int(investegate.get("google_news_rejected") or 0),
        "note": "refetch_indexed_without_body_filing_bodies",
    }


def _prune_residual_index_rows(
    rows: list[dict[str, Any]],
    *,
    attempted_ids: set[str],
    prune_index_noise: bool,
    prune_unfetchable_after_attempt: bool,
) -> tuple[list[dict[str, Any]], int, int]:
    """Drop noise rows and (when intensive) rows that failed a residual body fetch."""
    kept: list[dict[str, Any]] = []
    pruned_noise = 0
    pruned_unfetchable = 0
    for row in rows:
        if row.get("has_body"):
            kept.append(row)
            continue
        row_id = str(row.get("id") or "").strip()
        if prune_index_noise and _is_index_noise_row(row):
            pruned_noise += 1
            continue
        if (
            prune_unfetchable_after_attempt
            and row_id
            and row_id in attempted_ids
            and not row.get("has_body")
        ):
            pruned_unfetchable += 1
            continue
        kept.append(row)
    return kept, pruned_noise, pruned_unfetchable


def refetch_residual_filing_bodies(
    filings_dir: Path,
    *,
    ticker: str,
    company_name: str,
    max_bodies: int = 20,
    prune_index_noise: bool = True,
    prune_unfetchable_after_attempt: bool = False,
    deadline_monotonic: float | None = None,
) -> dict[str, Any]:
    """
    Final sweep for indexed rows still lacking bodies after source-specific pipelines.

    Covers SEC Edgar HTML, direct PDFs, and other URLs skipped by Investegate/CH
    refetch. Prunes index-noise rows (Google News wrappers, share-price headlines).
    When ``prune_unfetchable_after_attempt`` is set (ingest trials with intensive gap
    closure), also drops rows that were fetched in this pass but still lack bodies.
    """
    from value_investor.library_ingest_budget import deadline_reached

    filings_dir = Path(filings_dir)
    index_path = filings_dir / "filings_index.json"
    bodies_dir = filings_dir / "bodies"
    empty = {
        "attempted": 0,
        "fetched": 0,
        "pruned": 0,
        "pruned_noise": 0,
        "pruned_unfetchable": 0,
        "with_body_before": 0,
        "with_body_after": 0,
        "deadline_hit": False,
    }
    if not index_path.exists():
        return {**empty, "note": "no filings_index.json"}
    reconcile_filings_index_body_flags(
        filings_dir,
        company_name=company_name,
        ticker=ticker,
    )
    coverage_before = filings_index_coverage(
        filings_dir,
        company_name=company_name,
        ticker=ticker,
    )
    try:
        payload = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError) as exc:
        return {**empty, "note": f"unreadable index: {exc}"}

    filings = list(payload.get("filings") or [])
    before = sum(1 for row in filings if row.get("has_body"))
    enriched = enrich_filing_rows(
        filings,
        ticker=ticker,
        company_name=company_name,
    )
    missing = [row for row in enriched if row.get("url") and not row.get("has_body")]
    if not missing:
        return {
            **empty,
            "with_body_before": before,
            "with_body_after": before,
            "note": "no residual gaps",
        }

    bodies_dir.mkdir(parents=True, exist_ok=True)
    attempted_ids: set[str] = set()
    updated = _write_bodies(
        enriched,
        bodies_dir,
        max_bodies=max_bodies,
        attempted_ids=attempted_ids,
        ticker=ticker,
        company_name=company_name,
        deadline_monotonic=deadline_monotonic,
    )
    updated, pruned_noise, pruned_unfetchable = _prune_residual_index_rows(
        updated,
        attempted_ids=attempted_ids,
        prune_index_noise=prune_index_noise,
        prune_unfetchable_after_attempt=prune_unfetchable_after_attempt,
    )
    pruned = pruned_noise + pruned_unfetchable

    after = sum(1 for row in updated if row.get("has_body"))
    payload["filings"] = updated
    payload["summary"] = summarize_filings(updated)
    payload["residual_refetched_at"] = datetime.now(UTC).isoformat()
    index_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    if pruned:
        prune_orphaned_filing_bodies(filings_dir)
    post_reconcile = reconcile_filings_index_body_flags(
        filings_dir,
        company_name=company_name,
        ticker=ticker,
    )
    after = int(post_reconcile.get("with_body_after") or after)
    coverage_after = filings_index_coverage(
        filings_dir,
        company_name=company_name,
        ticker=ticker,
    )
    return {
        "attempted": len(attempted_ids),
        "fetched": max(0, after - before),
        "pruned": pruned,
        "pruned_noise": pruned_noise,
        "pruned_unfetchable": pruned_unfetchable,
        "with_body_before": before,
        "with_body_after": after,
        "filings_total_before": int(coverage_before.get("filings_total") or 0),
        "filings_total_after": int(coverage_after.get("filings_total") or 0),
        "indexed_without_body_before": int(coverage_before.get("indexed_without_body") or 0),
        "indexed_without_body_after": int(coverage_after.get("indexed_without_body") or 0),
        "deadline_hit": deadline_reached(deadline_monotonic),
        "note": "refetch_residual_filing_bodies",
    }


def refetch_uk_primary_filing_bodies(
    filings_dir: Path,
    *,
    ticker: str,
    company_name: str,
    max_bodies: int = 20,
    prune_failed_residual_fetches: bool = False,
) -> dict[str, Any]:
    """
    UK primary-body pipeline: Companies House filed accounts + LSE/Investegate RNS.

    Resolves Google News wrappers to Investegate/LSE direct URLs, downloads CH
    PDF/iXBRL bodies (with page-range depth extract for pensions, covenants,
    adjusting items, and cash-flow statements), then fills remaining RNS rows.
    A residual sweep runs last for SEC Edgar and other direct URLs still lacking bodies.
    """
    listing_refresh = refresh_uk_filing_listings_into_index(
        filings_dir,
        ticker=ticker,
        company_name=company_name,
    )
    body_reconcile = reconcile_filings_index_body_flags(
        filings_dir,
        company_name=company_name,
        ticker=ticker,
    )
    ch = refetch_companies_house_filing_bodies(
        filings_dir,
        max_bodies=max_bodies,
        ticker=ticker,
        company_name=company_name,
    )
    rns = refetch_indexed_without_body_filing_bodies(
        filings_dir,
        ticker=ticker,
        company_name=company_name,
        max_bodies=max_bodies,
    )
    residual = refetch_residual_filing_bodies(
        filings_dir,
        ticker=ticker,
        company_name=company_name,
        max_bodies=max_bodies,
        prune_unfetchable_after_attempt=prune_failed_residual_fetches,
    )
    ch_pdf_supplement = supplement_companies_house_pdf_bodies_when_rns_thin(
        filings_dir,
        ticker=ticker,
        company_name=company_name,
        max_bodies=max(4, max_bodies // 2),
    )
    before = int(ch.get("with_body_before") or 0)
    after = int(
        ch_pdf_supplement.get("with_body_after")
        or residual.get("with_body_after")
        or rns.get("with_body_after")
        or before
    )
    return {
        "companies_house": ch,
        "rns": rns,
        "residual": residual,
        "listing_refresh": listing_refresh,
        "body_reconcile": body_reconcile,
        "companies_house_pdf_supplement": ch_pdf_supplement,
        "attempted": (
            int(ch.get("attempted") or 0)
            + int(rns.get("attempted") or 0)
            + int(residual.get("attempted") or 0)
            + (
                int(ch_pdf_supplement.get("attempted") or 0)
                if not ch_pdf_supplement.get("skipped")
                else 0
            )
        ),
        "fetched": (
            int(ch.get("fetched") or 0)
            + int(rns.get("fetched") or 0)
            + int(residual.get("fetched") or 0)
            + (
                int(ch_pdf_supplement.get("fetched") or 0)
                if not ch_pdf_supplement.get("skipped")
                else 0
            )
        ),
        "with_body_before": before,
        "with_body_after": after,
        "google_news_rejected": int(rns.get("google_news_rejected") or 0),
        "note": "refetch_uk_primary_filing_bodies",
    }


BUY_TIER_BODY_LAG_SWEEP_PRIORITY_TICKERS: frozenset[str] = frozenset(
    {"BGEO.L", "IAG.L", "IGG.L", "INCH.L"}
)


def prioritize_buy_tier_body_lag_sweep_targets(
    filing_coverage: list[dict[str, Any]],
    *,
    priority_tickers: frozenset[str] = BUY_TIER_BODY_LAG_SWEEP_PRIORITY_TICKERS,
) -> list[dict[str, Any]]:
    """Rank post-run ``filing_coverage`` rows with indexed-without-body gaps for body-lag sweep."""
    candidates = [
        dict(row)
        for row in filing_coverage
        if int(row.get("indexed_without_body") or 0) > 0 and str(row.get("ticker") or "").strip()
    ]
    candidates.sort(
        key=lambda row: (
            0 if str(row.get("ticker") or "").strip().upper() in priority_tickers else 1,
            -int(row.get("indexed_without_body") or 0),
            str(row.get("ticker") or "").strip().upper(),
        )
    )
    return candidates


def run_buy_tier_body_lag_sweep(
    *,
    filing_coverage: list[dict[str, Any]],
    output_dir: Path,
    company_names: dict[str, str] | None = None,
    max_bodies: int = 20,
    priority_tickers: frozenset[str] = BUY_TIER_BODY_LAG_SWEEP_PRIORITY_TICKERS,
    uk_refetch: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """
    Refetch UK primary filing bodies for buy-tier names flagged with indexed-without-body gaps.

    Prioritizes the pinned post-run review tickers (BGEO.L, IAG.L, IGG.L, INCH.L) before
    wider backlog rows. Returns per-ticker success metrics and ``zero_success_alert`` when
    every attempted name fetched zero new bodies.
    """
    from value_investor.research.ingest_bootstrap import canonical_sources_dir

    output_dir = Path(output_dir)
    company_names = company_names or {}
    refetch = uk_refetch or refetch_uk_primary_filing_bodies
    targets = prioritize_buy_tier_body_lag_sweep_targets(
        filing_coverage,
        priority_tickers=priority_tickers,
    )
    results: list[dict[str, Any]] = []
    total_fetched = 0
    iwb_before = 0
    iwb_after = 0

    for row in targets:
        ticker = str(row.get("ticker") or "").strip().upper()
        if not ticker:
            continue
        name = str(company_names.get(ticker) or row.get("name") or ticker).strip()
        filings_dir = canonical_sources_dir(output_dir, ticker) / "filings"
        coverage_before = filings_index_coverage(
            filings_dir,
            company_name=name,
            ticker=ticker,
        )
        if int(row.get("indexed_without_body") or 0) > int(
            coverage_before.get("indexed_without_body") or 0
        ):
            coverage_before = {
                **coverage_before,
                "indexed_without_body": int(row.get("indexed_without_body") or 0),
            }
        refetch_result: dict[str, Any] = {}
        if filings_dir.joinpath("filings_index.json").exists():
            refetch_result = refetch(
                filings_dir,
                ticker=ticker,
                company_name=name,
                max_bodies=max_bodies,
            )
            sanitize_filings_index(
                filings_dir,
                company_name=name,
                ticker=ticker,
            )
        coverage_after = filings_index_coverage(
            filings_dir,
            company_name=name,
            ticker=ticker,
        )
        fetched = int(refetch_result.get("fetched") or 0)
        total_fetched += fetched
        iwb_before += int(coverage_before.get("indexed_without_body") or 0)
        iwb_after += int(coverage_after.get("indexed_without_body") or 0)
        results.append(
            {
                "ticker": ticker,
                "priority": ticker in priority_tickers,
                "indexed_without_body_before": int(
                    coverage_before.get("indexed_without_body") or 0
                ),
                "indexed_without_body_after": int(coverage_after.get("indexed_without_body") or 0),
                "filings_with_body_before": int(coverage_before.get("filings_with_body") or 0),
                "filings_with_body_after": int(coverage_after.get("filings_with_body") or 0),
                "fetched": fetched,
                "refetch": refetch_result,
            }
        )

    attempted = len(results)
    zero_success_alert = attempted > 0 and total_fetched == 0
    if zero_success_alert:
        logger.warning(
            "Buy-tier body-lag sweep fetched zero bodies across %s ticker(s): %s",
            attempted,
            [row["ticker"] for row in results],
        )

    return {
        "note": "run_buy_tier_body_lag_sweep",
        "targets": results,
        "tickers_attempted": attempted,
        "total_fetched": total_fetched,
        "indexed_without_body_before": iwb_before,
        "indexed_without_body_after": iwb_after,
        "zero_success_alert": zero_success_alert,
        "priority_tickers": sorted(priority_tickers),
    }


def refetch_euro_filings_primary_bodies(
    filings_dir: Path,
    *,
    ticker: str,
    company_name: str,
    max_bodies: int = 20,
    prune_failed_residual_fetches: bool = False,
) -> dict[str, Any]:
    """
    Euro / ESEF primary-body pipeline: reconcile disk bodies, residual fetch, IR allowlist.

    Mirrors ``refetch_uk_primary_filing_bodies`` for ``euro_filings`` regimes so
    weekday ingest and library deepen can land statutory PDFs before body-lag rememo.
    """
    body_reconcile = reconcile_filings_index_body_flags(
        filings_dir,
        company_name=company_name,
        ticker=ticker,
    )
    residual = refetch_residual_filing_bodies(
        filings_dir,
        ticker=ticker,
        company_name=company_name,
        max_bodies=max_bodies,
        prune_unfetchable_after_attempt=prune_failed_residual_fetches,
    )
    ir: dict[str, Any] = {}
    allowlist_rows = fetch_filings_ir_allowlist(ticker)
    if allowlist_rows:
        ir = refetch_ir_allowlist_filing_bodies(
            filings_dir,
            ticker,
            company_name=company_name,
            max_bodies=max_bodies,
        )
        ir["mandatory"] = True
        ir["allowlist_count"] = len(allowlist_rows)
    final_reconcile = reconcile_filings_index_body_flags(
        filings_dir,
        company_name=company_name,
        ticker=ticker,
    )
    before = int(body_reconcile.get("with_body_after") or residual.get("with_body_before") or 0)
    after = int(
        final_reconcile.get("with_body_after")
        or ir.get("with_body_after")
        or residual.get("with_body_after")
        or before
    )
    return {
        "body_reconcile": body_reconcile,
        "residual": residual,
        "ir_allowlist": ir,
        "final_reconcile": final_reconcile,
        "attempted": int(residual.get("attempted") or 0) + int(ir.get("attempted") or 0),
        "fetched": max(0, after - before),
        "with_body_before": before,
        "with_body_after": after,
        "note": "refetch_euro_filings_primary_bodies",
    }


def refetch_ticker_rns_api_filing_bodies(
    filings_dir: Path,
    *,
    ticker: str,
    company_name: str,
    max_bodies: int = 20,
) -> dict[str, Any]:
    """
    Download PDF/text bodies for indexed ``ticker_rns_api`` rows (newswire URLs).

    Prunes mis-attributed global-feed headlines, then fetches direct PDF bodies.
    """
    filings_dir = Path(filings_dir)
    index_path = filings_dir / "filings_index.json"
    bodies_dir = filings_dir / "bodies"
    if not index_path.exists():
        return {
            "attempted": 0,
            "fetched": 0,
            "with_body_before": 0,
            "with_body_after": 0,
            "pruned": 0,
            "note": "no filings_index.json",
        }
    try:
        payload = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError) as exc:
        return {
            "attempted": 0,
            "fetched": 0,
            "with_body_before": 0,
            "with_body_after": 0,
            "pruned": 0,
            "note": f"unreadable index: {exc}",
        }

    filings = list(payload.get("filings") or [])
    before = sum(1 for row in filings if row.get("has_body"))
    filtered = filter_misattributed_filings(
        filings,
        company_name=company_name,
        ticker=ticker,
        regime="uk_rns",
    )
    pruned = len(filings) - len(filtered)
    missing = [
        row
        for row in filtered
        if str(row.get("source") or "") == "ticker_rns_api"
        and row.get("url")
        and not row.get("has_body")
    ]
    if not missing:
        if pruned:
            payload["filings"] = filtered
            payload["summary"] = summarize_filings(filtered)
            payload["ticker_rns_pruned_at"] = datetime.now(UTC).isoformat()
            index_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        return {
            "attempted": 0,
            "fetched": 0,
            "with_body_before": before,
            "with_body_after": before,
            "pruned": pruned,
            "note": "no missing ticker_rns_api bodies",
        }

    bodies_dir.mkdir(parents=True, exist_ok=True)
    downloaded = 0
    body_rejected = 0
    known_body_hashes = _filing_body_hashes_from_rows(filtered, bodies_dir=bodies_dir)
    missing_ids = {row.get("id") for row in missing}
    updated: list[dict[str, Any]] = []
    for row in filtered:
        item = dict(row)
        if (
            downloaded < max_bodies
            and item.get("id") in missing_ids
            and item.get("url")
            and not item.get("has_body")
        ):
            item = _standardise_rns_index_row_url(item)
            body, extracted_headline = fetch_rns_filing_body(str(item["url"]))
            if body:
                item, reject_reason = _try_persist_rns_filing_body(
                    item,
                    body,
                    company_name=company_name,
                    ticker=ticker,
                    bodies_dir=bodies_dir,
                    extracted_headline=extracted_headline,
                    known_body_hashes=known_body_hashes,
                )
                if reject_reason:
                    body_rejected += 1
                elif item.get("has_body"):
                    downloaded += 1
        updated.append(item)

    after = sum(1 for row in updated if row.get("has_body"))
    payload["filings"] = updated
    payload["summary"] = summarize_filings(updated)
    payload["ticker_rns_refetched_at"] = datetime.now(UTC).isoformat()
    index_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return {
        "attempted": len(missing),
        "fetched": max(0, after - before),
        "with_body_before": before,
        "with_body_after": after,
        "pruned": pruned,
        "body_rejected": body_rejected,
        "note": "refetch_ticker_rns_api_filing_bodies",
    }


def buy_tier_indexed_without_body_ch_investegate_pipeline_eligible(
    *,
    sources_dir: Path | None,
    filings_dir: Path,
    ticker: str,
    regime: str | None = None,
    company_name: str | None = None,
) -> bool:
    """
    When UK screening signal is buy-tier and index rows lack bodies.

    eng-20261222-01: pipeline rule for backlog names (e.g. AEP.L CH accounts,
    ITV.L Investegate HTML/PDF) — auto-queue CH PDF + Investegate extract.
    """
    norm = str(ticker or "").strip().upper()
    regime_key: str | None = str(regime or "").strip() or None
    if not regime_key:
        regime_key = resolve_filings_regime(None, norm)
    if regime_key != "uk_rns":
        return False
    snapshot = _load_sources_screening_snapshot(sources_dir)
    signal = str((snapshot or {}).get("signal") or "").strip().lower()
    if signal not in BUY_TIER_SCREEN_SIGNALS:
        return False
    name = str(company_name or (snapshot or {}).get("name") or norm).strip()
    coverage = filings_index_coverage(
        filings_dir,
        company_name=name,
        ticker=norm,
    )
    return int(coverage.get("indexed_without_body") or 0) > 0


def queue_buy_tier_ch_investegate_body_refetch(
    *,
    sources_dir: Path,
    filings_dir: Path,
    ticker: str,
    company_name: str,
    regime: str | None = None,
    max_bodies: int = 20,
) -> dict[str, Any]:
    """Run UK primary CH + Investegate body pipeline for eligible buy-tier IWB gaps."""
    filings_dir = Path(filings_dir)
    sources_dir = Path(sources_dir)
    skipped: dict[str, Any] = {
        "skipped": True,
        "queued": False,
        "note": "buy_tier_ch_investegate_pipeline_not_queued",
    }
    if not buy_tier_indexed_without_body_ch_investegate_pipeline_eligible(
        sources_dir=sources_dir,
        filings_dir=filings_dir,
        ticker=ticker,
        regime=regime,
        company_name=company_name,
    ):
        return skipped
    result = refetch_uk_primary_filing_bodies(
        filings_dir,
        ticker=ticker,
        company_name=company_name,
        max_bodies=max_bodies,
    )
    return {
        **result,
        "skipped": False,
        "queued": True,
        "note": "buy_tier_indexed_without_body_ch_investegate_pipeline",
    }


def refetch_missing_filing_bodies(
    filings_dir: Path,
    *,
    max_bodies: int = 12,
) -> dict[str, Any]:
    """
    Re-attempt body downloads for an existing filings index (PDF-capable).

    Used by gap-fill so previously skipped PDFs / direct RNS URLs are filled
    before the agent answers open questions.
    """
    filings_dir = Path(filings_dir)
    index_path = filings_dir / "filings_index.json"
    bodies_dir = filings_dir / "bodies"
    if not index_path.exists():
        return {
            "attempted": 0,
            "fetched": 0,
            "with_body_before": 0,
            "with_body_after": 0,
            "note": "no filings_index.json",
        }
    try:
        payload = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError) as exc:
        return {
            "attempted": 0,
            "fetched": 0,
            "with_body_before": 0,
            "with_body_after": 0,
            "note": f"unreadable index: {exc}",
        }
    filings = list(payload.get("filings") or [])
    before = sum(1 for row in filings if row.get("has_body"))
    ticker = str(payload.get("ticker") or "")
    company_name = str(payload.get("company_name") or "")
    sources_dir = filings_dir.parent
    regime = str(payload.get("regime") or "").strip() or resolve_filings_regime(
        payload.get("market"),
        ticker,
    )
    if buy_tier_indexed_without_body_ch_investegate_pipeline_eligible(
        sources_dir=sources_dir,
        filings_dir=filings_dir,
        ticker=ticker,
        regime=regime,
        company_name=company_name,
    ):
        primary = refetch_uk_primary_filing_bodies(
            filings_dir,
            ticker=ticker,
            company_name=company_name,
            max_bodies=max_bodies,
        )
        return {
            **primary,
            "with_body_before": int(primary.get("with_body_before") or before),
            "note": "refetch_missing_filing_bodies_buy_tier_ch_investegate_pipeline",
        }
    if ticker and company_name:
        filings = enrich_filing_rows(
            filings,
            ticker=ticker,
            company_name=company_name,
        )
    bodies_dir.mkdir(parents=True, exist_ok=True)
    ch_result = refetch_companies_house_filing_bodies(filings_dir, max_bodies=max_bodies)
    try:
        payload = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        payload = {"filings": filings}
    filings = list(payload.get("filings") or filings)
    remaining = max(0, max_bodies - int(ch_result.get("fetched") or 0))
    mid = int(ch_result.get("with_body_after") or before)
    missing = [row for row in filings if row.get("url") and not row.get("has_body")]
    updated = _write_bodies(
        filings,
        bodies_dir,
        max_bodies=remaining,
        ticker=ticker,
        company_name=company_name,
    )
    after = sum(1 for row in updated if row.get("has_body"))
    payload["filings"] = updated
    payload["summary"] = summarize_filings(updated)
    payload["refetched_at"] = datetime.now(UTC).isoformat()
    index_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return {
        "attempted": int(ch_result.get("attempted") or 0) + len(missing),
        "fetched": int(ch_result.get("fetched") or 0) + max(0, after - mid),
        "with_body_before": before,
        "with_body_after": after,
        "note": "refetch_missing_filing_bodies",
    }


def count_filings_with_body(
    filings_dir: Path,
    *,
    company_name: str | None = None,
    ticker: str | None = None,
    persist_reconcile: bool = False,
) -> int:
    """Indexed body count for ladder/rememo body-lag comparisons.

    When ``summary.with_body`` lags on-disk ``bodies/*.txt`` (index rewrite cleared
    ``has_body``), optionally reconcile from disk so zero-body catchup rememo and
    ingest-improved signals are not stuck at ``rememo_eligible_count`` 0.
    """
    filings_dir = Path(filings_dir)
    index_path = filings_dir / "filings_index.json"
    if not index_path.exists():
        return 0
    if persist_reconcile and company_name and ticker:
        reconciled = reconcile_filings_index_body_flags(
            filings_dir,
            company_name=str(company_name),
            ticker=str(ticker),
        )
        return int(reconciled.get("with_body_after") or 0)
    try:
        payload = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return 0
    if not isinstance(payload, dict):
        return 0
    summary = payload.get("summary") or {}
    filings = list(payload.get("filings") or [])
    indexed = int(summary.get("with_body") or 0)
    row_count = sum(1 for row in filings if isinstance(row, dict) and row.get("has_body"))
    base = max(indexed, row_count)
    if base > 0 or not filings or not (company_name and ticker):
        return base
    reconciled_rows = reconcile_filing_body_flags(
        filings,
        filings_dir / "bodies",
        company_name=str(company_name),
        ticker=str(ticker),
    )
    return sum(1 for row in reconciled_rows if isinstance(row, dict) and row.get("has_body"))


MEMO_SOURCE_QUALITY_REMEMO_THRESHOLD = 0.55
THIN_MEMO_GRADES = frozenset({"thin", "poor", "adequate", ""})


def filings_index_coverage(
    filings_dir: Path,
    *,
    company_name: str | None = None,
    ticker: str | None = None,
) -> dict[str, int]:
    """``filings_index.json`` totals for dedupe fresh_memo vs body-lag reconciliation."""
    filings_dir = Path(filings_dir)
    empty = {"filings_total": 0, "filings_with_body": 0, "indexed_without_body": 0}
    index_path = filings_dir / "filings_index.json"
    if not index_path.exists():
        return empty
    try:
        payload = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return empty
    if not isinstance(payload, dict):
        return empty
    filings = list(payload.get("filings") or [])
    summary = payload.get("summary") or {}
    total = int(summary.get("total") or len(filings))
    with_body = count_filings_with_body(
        filings_dir,
        company_name=company_name,
        ticker=ticker,
    )
    if with_body == 0:
        with_body = int(summary.get("with_body") or 0)
        if with_body == 0:
            with_body = sum(1 for row in filings if isinstance(row, dict) and row.get("has_body"))
    indexed_without_body = max(0, total - with_body)
    return {
        "filings_total": total,
        "filings_with_body": with_body,
        "indexed_without_body": indexed_without_body,
    }


def _supplemental_fresh_memo_rememo_reason(
    *,
    grade: str | None,
    memo_bodies: int,
    memo_filings_total: int,
    memo_source_quality_score: float | None,
    disk_bodies: int,
    disk_filings_total: int,
    has_verdict: bool,
) -> str | None:
    """
    Rememo when dedupe would skip a weak memo as ``fresh_memo`` but filings coverage
    or memo source quality still lags the index (without widening ``rememo_reason``).
    """
    if not has_verdict:
        return None
    grade_key = str(grade or "").strip().lower()
    if grade_key not in THIN_MEMO_GRADES:
        return None
    memo_bodies_i = int(memo_bodies)
    memo_total = int(memo_filings_total)
    disk_bodies_i = int(disk_bodies)
    disk_total = int(disk_filings_total)
    label = grade_key or "missing"

    if memo_total > 0 and memo_bodies_i < memo_total:
        return f"stale_{label}_grade_memo_penetration_{memo_bodies_i}_of_{memo_total}"

    if (
        disk_total > 0
        and disk_bodies_i < disk_total
        and memo_bodies_i >= disk_bodies_i
        and disk_bodies_i > 0
    ):
        return f"stale_{label}_grade_index_body_gap_{disk_bodies_i}_of_{disk_total}"

    if disk_bodies_i > memo_bodies_i and memo_bodies_i > 0:
        return f"stale_{label}_grade_ingest_body_refresh_{disk_bodies_i}_was_{memo_bodies_i}"

    if memo_source_quality_score is not None:
        try:
            score = float(memo_source_quality_score)
        except (TypeError, ValueError):
            score = None
        if score is not None and score < MEMO_SOURCE_QUALITY_REMEMO_THRESHOLD:
            return f"stale_{label}_grade_source_quality_{score:.3f}"

    return None


BUY_TIER_SCREEN_SIGNALS = frozenset({"strong_buy", "buy"})
_SCREEN_FCF_FINGERPRINT_KEYS = (
    "free_cashflow",
    "free_cashflow_ttm",
    "filing_aligned_fcf_canonical",
    "filing_vs_yahoo_ttm_delta",
)


def _load_sources_screening_snapshot(sources_dir: Path | None) -> dict[str, Any] | None:
    if sources_dir is None:
        return None
    from value_investor.storage import read_json, resolve_json_path

    snapshot_path = Path(sources_dir) / "screening_snapshot.json"
    resolved = resolve_json_path(snapshot_path)
    if resolved is None:
        return None
    try:
        payload = read_json(resolved)
    except (OSError, ValueError, TypeError):
        return None
    return payload if isinstance(payload, dict) else None


def _screen_fcf_inputs_fingerprint(sources_dir: Path | None) -> dict[str, float]:
    if sources_dir is None:
        return {}
    from value_investor.storage import read_json, resolve_json_path

    fingerprint: dict[str, float] = {}
    financials_path = Path(sources_dir) / "financials_annual.json"
    resolved_fin = resolve_json_path(financials_path)
    if resolved_fin is not None:
        try:
            financials = read_json(resolved_fin)
        except (OSError, ValueError, TypeError):
            financials = None
        if isinstance(financials, dict):
            metrics = financials.get("cashflow_metrics") or {}
            if isinstance(metrics, dict):
                for key in _SCREEN_FCF_FINGERPRINT_KEYS:
                    coerced = _coerce_cashflow_metric_number(metrics.get(key))
                    if coerced is not None:
                        fingerprint[key] = round(float(coerced), 2)
    snapshot = _load_sources_screening_snapshot(sources_dir)
    if snapshot:
        fcf_block = snapshot.get("fcf")
        if isinstance(fcf_block, dict):
            screen_ttm = _coerce_cashflow_metric_number(fcf_block.get("screen_ttm"))
            if screen_ttm is not None:
                fingerprint["snapshot_screen_ttm"] = round(float(screen_ttm), 2)
        km = snapshot.get("key_metrics")
        if isinstance(km, dict):
            km_fcf = _coerce_cashflow_metric_number(km.get("FCF"))
            if km_fcf is not None:
                fingerprint["snapshot_key_fcf"] = round(float(km_fcf), 2)
    return fingerprint


def _parse_iso_datetime(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def _screen_fcf_inputs_changed_since_memo(
    meta: dict[str, Any],
    sources_dir: Path | None,
) -> bool:
    current = _screen_fcf_inputs_fingerprint(sources_dir)
    if not current:
        return False
    mq = meta.get("memo_quality") or {}
    if not isinstance(mq, dict):
        mq = {}
    memo_fp = mq.get("screen_fcf_fingerprint")
    if isinstance(memo_fp, dict) and memo_fp:
        return memo_fp != current
    from value_investor.storage import read_json, resolve_json_path

    financials_path = Path(sources_dir or "") / "financials_annual.json"
    resolved = resolve_json_path(financials_path) if sources_dir is not None else None
    refreshed_at = None
    if resolved is not None:
        try:
            financials = read_json(resolved)
        except (OSError, ValueError, TypeError):
            financials = None
        if isinstance(financials, dict):
            metrics = financials.get("cashflow_metrics") or {}
            if isinstance(metrics, dict):
                refreshed_at = metrics.get("screen_inputs_refreshed_at")
    memo_updated = _parse_iso_datetime(meta.get("updated_at"))
    refresh_dt = _parse_iso_datetime(refreshed_at)
    if memo_updated is not None and refresh_dt is not None and refresh_dt > memo_updated:
        return True
    return False


def _supplemental_overlay_stale_rememo_reason(
    *,
    meta: dict[str, Any],
    sources_dir: Path | None,
    has_verdict: bool,
) -> str | None:
    """
    Rememo buy-tier memos skipped as ``fresh_memo`` when a stored screening
    snapshot overlay does not match the committed research verdict, or when
    FCF/Yahoo TTM inputs refresh.

    Does not widen ``market_store.rememo_reason`` body-lag thresholds.
    """
    if not has_verdict:
        return None
    verdict = str(meta.get("research_verdict") or "").strip().lower()
    if not verdict:
        return None
    snapshot = _load_sources_screening_snapshot(sources_dir)
    screen_signal = str((snapshot or meta).get("signal") or "").strip().lower()
    if screen_signal not in BUY_TIER_SCREEN_SIGNALS:
        return None
    # Compare only a stored snapshot overlay. Recomputing adjusted_signal from the
    # current verdict keeps the screen signal for accumulate/neutral, so buy !=
    # accumulate is not evidence the overlay is stale.
    if snapshot:
        adjusted = str(snapshot.get("adjusted_signal") or "").strip().lower()
        snap_verdict = str(snapshot.get("research_verdict") or verdict).strip().lower()
        if adjusted and snap_verdict and adjusted != snap_verdict:
            return f"overlay_stale_adjusted_{adjusted}_vs_verdict_{snap_verdict}"
    if _screen_fcf_inputs_changed_since_memo(meta, sources_dir):
        return "overlay_stale_screen_fcf_inputs"
    return None


def body_lag_rememo_gate(
    *,
    grade: str | None,
    memo_bodies: int,
    filings_dir: Path,
    body_lag_threshold: int = 10,
    has_verdict: bool = True,
    ingest_improved: bool = False,
    company_name: str | None = None,
    ticker: str | None = None,
    memo_filings_total: int = 0,
    memo_source_quality_score: float | None = None,
) -> dict[str, Any]:
    """
    Whether a thin/zero-body memo should rememo after filing bodies land.

    Uses the shared ``rememo_reason`` rule — thin grade alone does not qualify;
    disk must exceed the memo snapshot (zero-body catchup or full body-lag).
    Also reconciles ``fresh_memo`` dedupe with index penetration and memo
    ``source_quality`` for weak grades (Phase B does not widen ``rememo_reason``).
    """
    from value_investor.research.market_store import rememo_reason

    coverage = filings_index_coverage(
        filings_dir,
        company_name=company_name,
        ticker=ticker,
    )
    disk_bodies = int(coverage["filings_with_body"])
    reason = rememo_reason(
        grade=grade,
        memo_bodies=int(memo_bodies),
        disk_bodies=disk_bodies,
        body_lag_threshold=int(body_lag_threshold),
        ingest_improved=bool(ingest_improved),
        has_verdict=has_verdict,
    )
    if reason is None:
        reason = _supplemental_fresh_memo_rememo_reason(
            grade=grade,
            memo_bodies=int(memo_bodies),
            memo_filings_total=int(memo_filings_total),
            memo_source_quality_score=memo_source_quality_score,
            disk_bodies=disk_bodies,
            disk_filings_total=int(coverage["filings_total"]),
            has_verdict=has_verdict,
        )
    return {
        "eligible": reason is not None,
        "reason": reason,
        "disk_bodies": disk_bodies,
        "disk_filings_total": int(coverage["filings_total"]),
        "indexed_without_body": int(coverage["indexed_without_body"]),
        "memo_bodies": int(memo_bodies),
        "memo_filings_total": int(memo_filings_total),
        "body_lag": max(0, disk_bodies - int(memo_bodies)),
        "ingest_improved": bool(ingest_improved),
    }


def rememo_eligibility_from_research_meta(
    meta: dict[str, Any],
    filings_dir: Path,
    *,
    company_name: str | None = None,
    ticker: str | None = None,
    body_lag_threshold: int = 10,
    ingest_improved: bool = False,
) -> dict[str, Any]:
    """Body-lag rememo gate from committed ``research.json`` metadata."""
    fields = memo_quality_filing_fields(meta)
    has_verdict = bool(str(meta.get("research_verdict") or "").strip())
    gate = body_lag_rememo_gate(
        grade=fields.get("grade"),
        memo_bodies=int(fields.get("filings_with_body") or 0),
        memo_filings_total=int(fields.get("filings_total") or 0),
        memo_source_quality_score=fields.get("source_quality_score"),
        filings_dir=filings_dir,
        body_lag_threshold=int(body_lag_threshold),
        has_verdict=has_verdict,
        ingest_improved=bool(ingest_improved),
        company_name=company_name,
        ticker=ticker,
    )
    if not gate.get("eligible"):
        overlay_reason = _supplemental_overlay_stale_rememo_reason(
            meta=meta,
            sources_dir=filings_dir.parent,
            has_verdict=has_verdict,
        )
        if overlay_reason:
            gate = {**gate, "eligible": True, "reason": overlay_reason}
    return gate


def _library_filings_dir_for_rememo(
    canonical_dir: Path | None,
    home_dir: Path | None,
) -> Path | None:
    """Prefer canonical ingest index, else home-market sources."""
    for base in (canonical_dir, home_dir):
        if base is None:
            continue
        filings_dir = base / "sources" / "filings"
        if (filings_dir / "filings_index.json").exists():
            return filings_dir
    return None


def library_rememo_eligible_tickers(
    library_root: Path,
    *,
    tickers: Iterable[str],
    market_id: str,
    body_lag_threshold: int = 10,
) -> dict[str, str]:
    """
    Buy-tier tickers whose library memo is stale vs filing index coverage.

    Reconciles Sunday ``fresh_memo`` dedupe with ``body_lag_rememo_gate`` (index
    penetration, ``indexed_without_body``, and post-ingest body refresh).
    """
    from value_investor.library_dedupe import canonical_library_ticker, research_home_market
    from value_investor.research.market_store import (
        committed_research_dir,
        library_ticker_dir,
    )

    root = Path(library_root)
    canonical = committed_research_dir(market_id, library_root=root)
    eligible: dict[str, str] = {}
    for raw in tickers:
        ticker = canonical_library_ticker(str(raw or ""))
        if not ticker:
            continue
        home_id = research_home_market(root, ticker)
        home_dir = (
            library_ticker_dir(committed_research_dir(home_id, library_root=root), ticker)
            if home_id
            else None
        )
        canonical_dir = library_ticker_dir(canonical, ticker)
        meta_dir = home_dir
        if meta_dir is None or not (meta_dir / "research.json").exists():
            meta_dir = canonical_dir
        if meta_dir is None or not (meta_dir / "research.json").exists():
            continue
        try:
            meta = json.loads((meta_dir / "research.json").read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            continue
        if not isinstance(meta, dict):
            continue
        filings_dir = _library_filings_dir_for_rememo(canonical_dir, home_dir)
        if filings_dir is None:
            continue
        company_name = str(meta.get("name") or meta.get("company_name") or ticker).strip()
        gate = rememo_eligibility_from_research_meta(
            meta,
            filings_dir,
            company_name=company_name or None,
            ticker=ticker,
            body_lag_threshold=int(body_lag_threshold),
        )
        reason = gate.get("reason")
        if gate.get("eligible") and reason:
            eligible[ticker] = str(reason)
    return eligible


def install_library_rememo_reconciliation() -> None:
    """Route ``market_store.library_rememo_eligible_tickers`` through filings coverage gate."""
    import sys

    from value_investor.research import market_store as ms

    if getattr(install_library_rememo_reconciliation, "_installed", False):
        return
    ms.library_rememo_eligible_tickers = library_rememo_eligible_tickers
    for mod_name in (
        "value_investor.library_ladder",
        "value_investor.library_equal_support",
    ):
        mod = sys.modules.get(mod_name)
        if mod is not None and getattr(mod, "library_rememo_eligible_tickers", None) is not None:
            mod.library_rememo_eligible_tickers = library_rememo_eligible_tickers
    install_library_rememo_reconciliation._installed = True  # type: ignore[attr-defined]


def memo_quality_body_fields(meta: dict[str, Any]) -> tuple[str | None, int]:
    """Grade and filings-with-body snapshot from committed ``research.json``."""
    mq = meta.get("memo_quality") or {}
    if not isinstance(mq, dict):
        mq = {}
    grade = str(mq.get("grade") or "").strip().lower() or None
    bodies = int(
        mq.get("filings_with_body")
        or (meta.get("source_counts") or {}).get("filings_with_body")
        or 0
    )
    return grade, bodies


def memo_quality_filing_fields(meta: dict[str, Any]) -> dict[str, Any]:
    """Grade, body counts, and source-quality snapshot from ``research.json``."""
    mq = meta.get("memo_quality") or {}
    if not isinstance(mq, dict):
        mq = {}
    sc = meta.get("source_counts") or {}
    if not isinstance(sc, dict):
        sc = {}
    grade, bodies = memo_quality_body_fields(meta)
    total = int(mq.get("filings_total") or sc.get("filings_total") or 0)
    score = mq.get("source_quality_score")
    if score is None:
        score = mq.get("score")
    try:
        score_f = float(score) if score is not None else None
    except (TypeError, ValueError):
        score_f = None
    return {
        "grade": grade,
        "filings_with_body": bodies,
        "filings_total": total,
        "source_quality_score": score_f,
    }


def thin_zero_body_memo_needs_ingest(
    *,
    grade: str | None,
    memo_bodies: int,
    filings_dir: Path,
    company_name: str,
    ticker: str,
    indexed_without_body: int = 0,
) -> bool:
    """
    True when a thin first-pass memo still needs ingest before body-lag rememo.

    Covers focus-library ``thin_or_zero_body`` shells: memo metadata records 0
    bodies while the filing index still has gaps or no reconciled disk bodies.
    Does not widen ``rememo_reason`` — ingest must land bodies first.
    """
    grade_key = str(grade or "").strip().lower()
    if grade_key not in THIN_MEMO_GRADES or int(memo_bodies) > 0:
        return False
    if int(indexed_without_body) > 0:
        return True
    disk = count_filings_with_body(
        filings_dir,
        company_name=company_name,
        ticker=ticker,
    )
    if disk <= 0:
        return True
    gate = body_lag_rememo_gate(
        grade=grade,
        memo_bodies=int(memo_bodies),
        filings_dir=filings_dir,
        company_name=company_name,
        ticker=ticker,
    )
    return not gate["eligible"]


def _row_counts_toward_period_coverage(row: dict[str, Any]) -> bool:
    """Parent-only s.838 stubs must not satisfy interim/annual body-gap scoring."""
    entity = str(row.get("entity_type") or "other")
    return entity not in ("s838_holding", "holding_disclosure")


def period_body_coverage(filings: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    """Count indexed filings and downloaded bodies per ``period`` tag."""
    periods = ("annual", "interim", "trading_update", "other")
    coverage = {period: {"total": 0, "with_body": 0} for period in periods}
    for row in filings:
        if not _row_counts_toward_period_coverage(row):
            continue
        period = str(row.get("period") or "other")
        if period not in coverage:
            period = "other"
        coverage[period]["total"] += 1
        if row.get("has_body"):
            coverage[period]["with_body"] += 1
    return coverage


def summarize_filings(filings: list[dict[str, Any]]) -> dict[str, Any]:
    annual = sum(1 for f in filings if f.get("period") == "annual")
    interim = sum(1 for f in filings if f.get("period") == "interim")
    trading_update = sum(1 for f in filings if f.get("period") == "trading_update")
    other = sum(1 for f in filings if f.get("period") == "other")
    with_body = sum(1 for f in filings if f.get("has_body"))
    return {
        "total": len(filings),
        "annual": annual,
        "interim": interim,
        "trading_update": trading_update,
        "other": other,
        "with_body": with_body,
        "period_coverage": period_body_coverage(filings),
    }


def sanitize_filings_index(
    filings_dir: Path,
    *,
    company_name: str,
    ticker: str,
    regime: str = "uk_rns",
) -> dict[str, Any]:
    """
    Prune mis-attributed index rows and reclassify annual/interim/trading_update periods.

    Safe to call at the start of an ingest-improvement pass before refetching bodies.
    """
    from value_investor.storage import read_json, write_json

    filings_dir = Path(filings_dir)
    index_path = filings_dir / "filings_index.json"
    if not index_path.exists():
        return {
            "pruned": 0,
            "reclassified": 0,
            "with_body_before": 0,
            "with_body_after": 0,
            "note": "no filings_index.json",
        }
    try:
        payload = read_json(index_path)
    except (OSError, ValueError, TypeError) as exc:
        return {
            "pruned": 0,
            "reclassified": 0,
            "with_body_before": 0,
            "with_body_after": 0,
            "note": str(exc),
        }

    filings = normalize_companies_house_index_rows(list(payload.get("filings") or []))
    before = sum(1 for row in filings if row.get("has_body"))
    filtered = filter_misattributed_filings(
        filings,
        company_name=company_name,
        ticker=ticker,
        regime=regime,
    )
    filtered, _noise_dropped = drop_index_noise_filing_rows(filtered)
    if regime == "uk_rns":
        filtered = [_normalize_rns_wrapper_index_url(row) for row in filtered]
    reclassified = normalize_companies_house_index_rows(
        [
            _apply_headline_period(
                row,
                body_snippet=_body_snippet_for_row(row, filings_dir),
            )
            for row in filtered
        ]
    )
    reclassified, shared_body_propagated = _propagate_bodies_across_shared_filing_ids(reclassified)
    reclassified, rns_doc_deduped = dedupe_rns_index_rows(
        reclassified,
        filings_dir=filings_dir,
    )
    pruned = len(filings) - len(reclassified)
    changed = (
        pruned > 0 or reclassified != filings or rns_doc_deduped > 0 or shared_body_propagated > 0
    )
    if changed:
        payload["filings"] = reclassified
        payload["summary"] = summarize_filings(reclassified)
        payload["sanitized_at"] = datetime.now(UTC).isoformat()
        write_json(index_path, payload, compact=True, compress=False)
        prune_orphaned_filing_bodies(filings_dir)
        prune_misattributed_filing_bodies(
            filings_dir,
            company_name=company_name,
            ticker=ticker,
        )

    after = sum(1 for row in reclassified if row.get("has_body"))
    return {
        "pruned": pruned,
        "reclassified": len(reclassified),
        "with_body_before": before,
        "with_body_after": after,
        "note": "sanitize_filings_index",
    }


def filings_index_hkex_direct_gap(payload: dict[str, Any]) -> bool:
    """True when a ``.HK`` index lacks HKEX direct coverage or library body parity."""
    summary = payload.get("summary") if isinstance(payload.get("summary"), dict) else {}
    with_body = int(summary.get("with_body") or 0)
    total = int(summary.get("total") or 0)
    sources = {str(item).strip() for item in (payload.get("sources_used") or []) if item}
    if "hkex_direct" not in sources:
        return True
    if total == 0 or with_body == 0:
        return True
    return with_body < max(3, total // 2)


def filings_index_ir_allowlist_direct_gap(payload: dict[str, Any]) -> bool:
    """True when a ticker with builtin IR URLs still lacks key statutory bodies."""
    from value_investor.filings_index_dating import key_bodies

    if not isinstance(payload, dict):
        return True
    if not key_bodies(payload):
        return True
    filings = list(payload.get("filings") or [])
    ir_rows = [row for row in filings if _is_ir_allowlist_row(row)]
    if ir_rows and not any(row.get("has_body") for row in ir_rows):
        return True
    return int((payload.get("summary") or {}).get("with_body") or 0) == 0


def ensure_ir_allowlist_direct_filings_ingested(
    sources_dir: Path,
    *,
    ticker: str,
    company_name: str,
    market: str | None,
    deepen_history: bool = False,
    max_bodies: int = 20,
    deadline_monotonic: float | None = None,
) -> dict[str, Any]:
    """
    Merge builtin IR allowlist rows and refetch bodies when key bodies are still missing.

    Listing-only ``asia_filings`` indexes (google_news_asia only) left sti names such as
    C6L.SI at zero_body with 0/0 gap-closure refetch before allowlist URLs shipped.
    """
    if not ir_allowlist_direct_eligible(ticker):
        return {"skipped": True, "reason": "no_ir_allowlist_direct"}

    sources_dir = Path(sources_dir)
    filings_dir = sources_dir / "filings"
    index_path = filings_dir / "filings_index.json"
    before = 0
    if index_path.exists():
        try:
            raw = json.loads(index_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            raw = None
        if isinstance(raw, dict):
            before = int((raw.get("summary") or {}).get("with_body") or 0)
            if not deepen_history and not filings_index_ir_allowlist_direct_gap(raw):
                return {
                    "skipped": True,
                    "reason": "ir_allowlist_sufficient",
                    "with_body_before": before,
                    "with_body_after": before,
                }

    merge_meta = merge_ir_allowlist_filings(ticker, filings_dir)
    if int(merge_meta.get("total_allowlist") or 0) <= 0:
        return {
            "skipped": True,
            "reason": "no_allowlist_urls",
            "merge": merge_meta,
            "with_body_before": before,
            "with_body_after": before,
        }

    from value_investor.library_ingest_budget import deadline_reached

    ir_refetch: dict[str, Any] = {}
    if not deadline_reached(deadline_monotonic):
        ir_refetch = refetch_ir_presentation_sources(
            filings_dir,
            ticker,
            company_name=company_name,
            sources_dir=sources_dir,
            max_bodies=max_bodies,
            deadline_monotonic=deadline_monotonic,
        )

    after = before
    if index_path.exists():
        try:
            post = json.loads(index_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            post = None
        if isinstance(post, dict):
            after = int((post.get("summary") or {}).get("with_body") or before)

    return {
        "skipped": False,
        "merge": merge_meta,
        "ir_refetch": ir_refetch,
        "with_body_before": before,
        "with_body_after": after,
        "fetched": max(0, after - before),
        "attempted": int(ir_refetch.get("attempted") or 0),
        "note": "ensure_ir_allowlist_direct_filings_ingested",
    }


def ensure_hkex_direct_filings_ingested(
    sources_dir: Path,
    *,
    ticker: str,
    company_name: str,
    market: str | None,
    deepen_history: bool = False,
) -> dict[str, Any]:
    """
    Re-run ``ingest_filings`` when a HKEX ticker index is still thin or missing ``hkex_direct``.

    Listing-only discovery merges can leave ``.HK`` memos on a hand-seeded IR row without
    pulling the HKEXnews title-search feed; library gap closure then reports 0/0 refetch.
    """
    from value_investor.research.hkex_direct import is_hkex_ticker

    if not is_hkex_ticker(ticker):
        return {"skipped": True, "reason": "not_hk_ticker"}
    if resolve_filings_regime(market, ticker) != "asia_filings":
        return {"skipped": True, "reason": "not_asia_filings"}

    sources_dir = Path(sources_dir)
    filings_dir = sources_dir / "filings"
    index_path = filings_dir / "filings_index.json"
    before = 0
    if index_path.exists():
        try:
            payload = json.loads(index_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            payload = {}
        if isinstance(payload, dict):
            before = int((payload.get("summary") or {}).get("with_body") or 0)
            if not filings_index_hkex_direct_gap(payload):
                return {
                    "skipped": True,
                    "reason": "hkex_sufficient",
                    "with_body_before": before,
                    "with_body_after": before,
                }

    ingest_meta = ingest_filings(
        ticker=ticker,
        company_name=company_name,
        sources_dir=sources_dir,
        market=market,
        deepen_history=deepen_history,
    )
    after = int((ingest_meta.get("filings_summary") or {}).get("with_body") or 0)
    return {
        "skipped": False,
        "with_body_before": before,
        "with_body_after": after,
        "fetched": max(0, after - before),
        "ingest": ingest_meta,
        "note": "ensure_hkex_direct_filings_ingested",
    }


def ingest_filings(
    *,
    ticker: str,
    company_name: str,
    sources_dir: Path,
    api_key: str | None = None,
    market: str | None = None,
    deepen_history: bool = False,
    max_ch_accounts: int | None = None,
) -> dict[str, Any]:
    """
    Build ``sources/filings/`` for a memo ticker.

    Writes:
    - ``filings_index.json`` — catalog with period labels (annual/interim/other)
    - ``bodies/*.txt`` — plain-text announcement extracts when downloadable

    When ``deepen_history`` is true (memo tickers), pull more Companies House
    accounts years. Does **not** backdate research revisions — sources deepen
    for forward learning only.
    """
    from value_investor.research.companies_house import (
        DEEPEN_MAX_ACCOUNTS,
        DEFAULT_MAX_ACCOUNTS,
        fetch_filings_companies_house,
    )

    filings_dir = sources_dir / "filings"
    bodies_dir = filings_dir / "bodies"
    filings_dir.mkdir(parents=True, exist_ok=True)

    regime = resolve_filings_regime(market, ticker)
    groups: list[list[dict[str, Any]]] = []
    hkex_rows: list[dict[str, Any]] = []
    prior_filings = _load_prior_filings_rows(filings_dir)
    unextractable_urls = load_unextractable_body_urls(filings_dir)
    if prior_filings:
        groups.append(_drop_stale_google_news_rows(prior_filings))
    ch_accounts = max_ch_accounts
    if ch_accounts is None:
        ch_accounts = DEEPEN_MAX_ACCOUNTS if deepen_history else DEFAULT_MAX_ACCOUNTS

    if regime == "uk_rns":
        groups.append(
            fetch_filings_ticker_api(
                ticker=ticker,
                company_name=company_name,
                api_key=api_key,
            )
        )
        groups.append(fetch_filings_google_news(company_name=company_name, ticker=ticker))
        groups.append(
            fetch_filings_investegate_company(
                ticker=ticker,
                company_name=company_name,
            )
        )
        groups.append(
            fetch_filings_companies_house(
                ticker=ticker,
                company_name=company_name,
                max_accounts=int(ch_accounts),
            )
        )
        # Dual-listed UK names (e.g. RIO.L, SHEL.L) also file 20-F with the SEC.
        if _sec_edgar_supplement_allowed(ticker, company_name):
            groups.append(
                fetch_filings_sec_edgar(
                    ticker=_base_symbol(ticker),
                    include_current_reports=False,
                )
            )
    elif regime == "sec_edgar":
        groups.append(fetch_filings_sec_edgar(ticker=ticker))
    elif regime == "asx_announcements":
        groups.append(fetch_filings_asx_direct(company_name=company_name, ticker=ticker))
        groups.append(fetch_filings_asx_news(company_name=company_name, ticker=ticker))
    elif regime == "euro_filings":
        from value_investor.research.issuer_identifiers import issuer_identifiers_path

        groups.append(
            fetch_filings_esef_direct(
                company_name=company_name,
                ticker=ticker,
                identifier_map_path=issuer_identifiers_path(),
            )
        )
        if amf_eligible(ticker):
            groups.append(fetch_filings_amf_direct(ticker=ticker, company_name=company_name))
        if cision_eligible(ticker):
            groups.append(fetch_filings_cision_direct(ticker=ticker, company_name=company_name))
        groups.append(fetch_filings_belgium_official(company_name=company_name, ticker=ticker))
        groups.append(
            fetch_filings_euro_news(company_name=company_name, ticker=ticker, market=market)
        )
        groups.append(
            fetch_filings_investegate_company(
                ticker=ticker,
                company_name=company_name,
            )
        )
        if _sec_edgar_supplement_allowed(ticker, company_name):
            groups.append(
                fetch_filings_sec_edgar(
                    ticker=_base_symbol(ticker),
                    include_current_reports=False,
                )
            )
    elif regime == "tsx_announcements":
        groups.append(fetch_filings_tsx_news(company_name=company_name, ticker=ticker))
        if _sec_edgar_supplement_allowed(ticker, company_name):
            groups.append(
                fetch_filings_sec_edgar(
                    ticker=_base_symbol(ticker),
                    include_current_reports=False,
                )
            )
    elif regime == "asia_filings":
        if is_hkex_ticker(ticker):
            hkex_rows = fetch_filings_hkex_direct(ticker=ticker, company_name=company_name)
            groups.append(hkex_rows)
        groups.append(fetch_filings_asia_news(company_name=company_name, ticker=ticker))
        if _sec_edgar_supplement_allowed(ticker, company_name):
            groups.append(
                fetch_filings_sec_edgar(
                    ticker=_base_symbol(ticker),
                    include_current_reports=False,
                )
            )
    else:
        logger.info(
            "No filings regime for market=%s ticker=%s — writing empty index",
            market,
            ticker,
        )

    # Optional manual IR/results PDFs (MVP until a generic IR crawler).
    groups.append(
        drop_allowlist_rows_covered_by_hkex(fetch_filings_ir_allowlist(ticker), hkex_rows)
    )

    merged = merge_filings(*groups) if groups else []
    merged = _reconcile_esef_rows(merged)
    merged = normalize_companies_house_index_rows(merged)
    if regime in {"uk_rns", "euro_filings"}:
        merged = enrich_filing_rows(
            merged,
            ticker=ticker,
            company_name=company_name,
        )
    elif regime in {"asx_announcements", "tsx_announcements", "asia_filings"}:
        merged = enrich_global_filing_rows(merged)
    merged = filter_misattributed_filings(
        merged,
        company_name=company_name,
        ticker=ticker,
        regime=regime,
    )
    if regime in {"uk_rns", "euro_filings"}:
        merged, _ = dedupe_rns_index_rows(merged, filings_dir=filings_dir)
    # Drop Euronext ESG/product shells before body fetch so they never become
    # durable indexed-without-body leftovers. Does not touch google_news wrappers
    # or company-news / PDF rows.
    merged, _ = drop_index_noise_filing_rows(merged)
    merged = drop_known_unextractable_rows(merged, unextractable_urls)
    # Allow more bodies when deepening historical accounts for memo names.
    max_bodies = 20 if deepen_history else 12
    body_attempted: set[str] = set()
    merged = _write_bodies(
        merged,
        bodies_dir,
        max_bodies=max_bodies,
        attempted_ids=body_attempted,
        ticker=ticker,
        company_name=company_name,
    )
    merged = _scrub_misattributed_filing_rows(
        merged,
        bodies_dir,
        company_name=company_name,
        ticker=ticker,
    )
    merged = reconcile_filing_body_flags(
        merged,
        bodies_dir,
        company_name=company_name,
        ticker=ticker,
    )
    ch_pdf_supplement: dict[str, Any] = {"skipped": True, "note": "not_uk_rns"}
    if regime == "uk_rns":
        ch_pdf_supplement = supplement_companies_house_pdf_bodies_when_rns_thin(
            filings_dir,
            ticker=ticker,
            company_name=company_name,
            max_bodies=max(4, max_bodies),
        )
        if not ch_pdf_supplement.get("skipped"):
            merged = _load_prior_filings_rows(filings_dir) or merged
            merged = reconcile_filing_body_flags(
                merged,
                bodies_dir,
                company_name=company_name,
                ticker=ticker,
            )
    merged, unextractable_urls = drop_attempted_unextractable_rows(
        merged, body_attempted, unextractable_urls
    )
    merged = [
        _apply_headline_period(
            row,
            body_snippet=_body_snippet_for_row(row, filings_dir),
        )
        for row in merged
    ]
    if regime in {"uk_rns", "euro_filings"}:
        merged, _ = dedupe_rns_index_rows(merged, filings_dir=filings_dir)
    merged, _ = _propagate_bodies_across_shared_filing_ids(merged)
    if regime in {"uk_rns", "euro_filings"}:
        merged, _ = dedupe_rns_index_rows(merged, filings_dir=filings_dir)

    if regime == "sec_edgar":
        note = (
            "Primary regulatory filings via SEC EDGAR (separate from Yahoo). "
            "period=annual (10-K/20-F) | interim (10-Q) | other (8-K). "
            "Bodies are plain-text extracts from the primary HTML document "
            f"(truncated at {FILINGS_BODY_MAX_CHARS:,} chars). Filed XBRL annual "
            "cash-flow facts (OCF, capex, dividends) sit in ../sec_companyfacts.json."
        )
    elif regime == "uk_rns":
        note = (
            "Primary regulatory filings for research (separate from Yahoo): "
            "Ticker RNS / Investegate discovery plus Companies House accounts "
            f"(up to {ch_accounts} filings"
            + (", historical deepen" if deepen_history else "")
            + "), optional IR allowlist URLs, Investegate direct RNS, and SEC 20-F when dual-listed. "
            "period=annual|interim|trading_update|other. Bodies from PDF/HTML/iXBRL when available."
        )
    elif regime == "asx_announcements":
        note = (
            "Primary ASX announcements via Markit Digital JSON feed (direct PDF URLs) "
            "plus Google News fallback (asx.com.au / marketindex.com.au). "
            "period=annual|interim|other. Bodies from downloadable PDF/HTML."
        )
    elif regime == "euro_filings":
        note = (
            "Euro-listed results discovery via ESEF (filings.xbrl.org when available), "
            "AMF open data (info-financiere.gouv.fr, France OAM: half-year reports and "
            "results releases with direct PDF URLs) for .PA names and French LEIs, "
            "Cision newsroom RSS (news.cision.com: interim, year-end and annual reports "
            "with the report PDF attachment) for mapped Stockholm issuers, "
            "Belgium official / Euronext Brussels regulated-information for .BR names, "
            "Google News, optional IR allowlist URLs, Investegate (when listed), "
            "plus SEC 20-F/6-K when the issuer is dual-listed. period=annual|interim|other. "
            "Bodies when a direct HTML/PDF URL is available."
        )
    elif regime == "tsx_announcements":
        note = (
            "Canadian issuer announcement discovery via Google News (SEDAR+ / "
            "newswire), optional IR allowlist URLs, plus SEC filings when dual-listed. "
            "period=annual|interim|other."
        )
    elif regime == "asia_filings":
        note = (
            "Hong Kong results announcements and annual/interim reports via the "
            "HKEXnews title-search feed (direct PDF URLs; period from the HKEX "
            "headline category) for .HK names; Singapore via Google News and "
            "optional IR allowlist URLs (SGX announcements API is token-gated). "
            "Google News fallback for both, plus SEC filings when dual-listed. "
            "period=annual|interim|trading_update|other."
        )
    else:
        note = (
            f"No primary filings source configured for market={market!r} "
            f"(regime={regime}). Yahoo financials remain available as secondary context."
        )

    index = {
        "ticker": ticker,
        "company_name": company_name,
        "market": market,
        "regime": regime,
        "fetched_at": datetime.now(UTC).isoformat(),
        "note": note,
        "sources_used": sorted({str(row.get("source")) for row in merged if row.get("source")}),
        "summary": summarize_filings(merged),
        "filings": merged,
    }
    if unextractable_urls:
        index[UNEXTRACTABLE_BODY_URLS_KEY] = unextractable_urls

    from value_investor.storage import resolve_json_path, write_json

    index_path = filings_dir / "filings_index.json"
    write_json(index_path, index, compact=True, compress=False)
    prune_orphaned_filing_bodies(filings_dir)
    written = resolve_json_path(index_path) or index_path

    buy_tier_ch_investegate = queue_buy_tier_ch_investegate_body_refetch(
        sources_dir=sources_dir,
        filings_dir=filings_dir,
        ticker=ticker,
        company_name=company_name,
        regime=regime,
        max_bodies=20 if deepen_history else max(12, max_bodies),
    )
    if not buy_tier_ch_investegate.get("skipped"):
        try:
            refreshed = json.loads(index_path.read_text(encoding="utf-8"))
            if isinstance(refreshed, dict):
                index["summary"] = dict(refreshed.get("summary") or index["summary"])
                index["filings"] = list(refreshed.get("filings") or index["filings"])
        except (OSError, ValueError, TypeError):
            pass

    cashflow_refresh = refresh_sources_yahoo_cashflow_metrics(
        ticker=ticker,
        sources_dir=sources_dir,
    )

    companyfacts_refresh = None
    if regime == "sec_edgar":
        from value_investor.research.sec_companyfacts import refresh_sec_companyfacts_source

        try:
            companyfacts_refresh = refresh_sec_companyfacts_source(
                ticker=ticker,
                sources_dir=sources_dir,
            )
        except Exception as exc:  # noqa: BLE001 — filings index is already written
            logger.warning("SEC companyfacts refresh failed for %s: %s", ticker, exc)
            companyfacts_refresh = {"written": False, "note": str(exc)}

    return {
        "filings_index_path": str(written),
        "filings_dir": str(filings_dir),
        "filings_summary": index["summary"],
        "filings_sources": index["sources_used"],
        "filings_regime": regime,
        "companies_house_pdf_supplement": ch_pdf_supplement,
        "buy_tier_ch_investegate_refetch": buy_tier_ch_investegate,
        "yahoo_cashflow_metrics_refresh": cashflow_refresh,
        "sec_companyfacts_refresh": companyfacts_refresh,
    }


def _sync_screening_snapshot_fcf_from_cashflow_metrics(
    *,
    sources_dir: Path,
    financials: dict[str, Any],
    merged_metrics: dict[str, Any],
) -> dict[str, Any]:
    """Push refreshed Yahoo/filing FCF fields onto ``screening_snapshot.json`` for overlay parity."""
    from value_investor.research.ingest import apply_cashflow_metrics_fallback
    from value_investor.storage import read_json, resolve_json_path, write_json

    snapshot_path = sources_dir / "screening_snapshot.json"
    resolved = resolve_json_path(snapshot_path)
    if resolved is None:
        return {"updated": False, "note": "screening_snapshot_missing"}
    try:
        snapshot = read_json(resolved)
    except (OSError, ValueError, TypeError):
        return {"updated": False, "note": "screening_snapshot_unreadable"}
    if not isinstance(snapshot, dict):
        return {"updated": False, "note": "screening_snapshot_invalid"}

    payload_financials = {**financials, "cashflow_metrics": merged_metrics}
    filled = apply_cashflow_metrics_fallback(snapshot, payload_financials)
    nested = dict(snapshot.get("cashflow_metrics") or {})
    for key in (
        "free_cashflow",
        "free_cashflow_ttm",
        "filing_aligned_fcf_canonical",
        "filing_vs_yahoo_ttm_delta",
    ):
        value = merged_metrics.get(key)
        if value is not None and nested.get(key) != value:
            nested[key] = value
            if f"cashflow_metrics.{key}" not in filled:
                filled.append(f"cashflow_metrics.{key}")
    if nested and nested != (snapshot.get("cashflow_metrics") or {}):
        snapshot["cashflow_metrics"] = nested
        if "cashflow_metrics" not in filled:
            filled.append("cashflow_metrics")
    fcf_block = dict(snapshot.get("fcf") or {})
    screen_ttm = merged_metrics.get("free_cashflow_ttm")
    if screen_ttm is not None:
        coerced_ttm = _coerce_cashflow_metric_number(screen_ttm)
        if coerced_ttm is not None and fcf_block.get("screen_ttm") != coerced_ttm:
            fcf_block["screen_ttm"] = coerced_ttm
            snapshot["fcf"] = fcf_block
            filled.append("fcf.screen_ttm")
    if not filled:
        return {"updated": False, "note": "screening_snapshot_unchanged"}
    write_json(snapshot_path, snapshot, compact=True, compress=False)
    return {"updated": True, "fields": filled}


def refresh_sources_yahoo_cashflow_metrics(
    *,
    ticker: str,
    sources_dir: Path,
) -> dict[str, Any]:
    """
    Mirror Yahoo operating/free cash-flow fields onto ``financials_annual.json``.

    Keeps ``cashflow_metrics`` aligned with annual ``cash_flow`` rows so
    ``CompanyMetrics`` fetch backfill can read OCF when yfinance returns null.
    Also backfills top-level ``operating_cashflow`` on ``screening_snapshot.json``
    when that snapshot was written before fetch fallback ran.
    """
    from value_investor.research.ingest import (
        apply_cashflow_metrics_fallback,
        extract_cashflow_metrics_from_annual_financials,
    )
    from value_investor.storage import read_json, resolve_json_path, write_json

    normalized = ticker.strip().upper()
    financials_path = sources_dir / "financials_annual.json"
    resolved_financials = resolve_json_path(financials_path)
    if resolved_financials is None:
        return {"updated": False, "note": "financials_annual_missing", "ticker": normalized}

    try:
        financials = read_json(resolved_financials)
    except (OSError, ValueError, TypeError) as exc:
        return {
            "updated": False,
            "note": f"financials_annual_unreadable: {exc}",
            "ticker": normalized,
        }
    if not isinstance(financials, dict):
        return {"updated": False, "note": "financials_annual_invalid", "ticker": normalized}

    extracted = extract_cashflow_metrics_from_annual_financials(financials)
    for key, value in _extract_yahoo_statement_cashflow_metrics(financials).items():
        if value is not None and (extracted or {}).get(key) is None:
            extracted = dict(extracted or {})
            extracted[key] = value
    existing_metrics = dict(financials.get("cashflow_metrics") or {})
    merged_metrics = dict(existing_metrics)
    for key, value in (extracted or {}).items():
        if value is not None:
            merged_metrics[key] = value
    for key, value in _filing_derived_cashflow_metrics(sources_dir).items():
        if merged_metrics.get(key) is None:
            merged_metrics[key] = value

    overlay = resolve_filing_aligned_fcf_canonical(
        sources_dir=sources_dir,
        financials={**financials, "cashflow_metrics": merged_metrics},
    )
    merged_metrics = _merge_fcf_canonical_overlay(merged_metrics, overlay)

    if not any(
        merged_metrics.get(key) is not None
        for key in (
            "operating_cashflow",
            "free_cashflow",
            "operating_cashflow_prev",
            "free_cashflow_prev",
        )
    ):
        return {"updated": False, "note": "no_cashflow_rows", "ticker": normalized}

    financials_updated = merged_metrics != existing_metrics
    if financials_updated:
        merged_metrics["screen_inputs_refreshed_at"] = datetime.now(UTC).isoformat()
        financials["cashflow_metrics"] = merged_metrics
        write_json(financials_path, financials, compact=True, compress=False)

    snapshot_path = sources_dir / "screening_snapshot.json"
    snapshot_updated = False
    resolved_snapshot = resolve_json_path(snapshot_path)
    if resolved_snapshot is not None:
        try:
            snapshot = read_json(resolved_snapshot)
        except (OSError, ValueError, TypeError):
            snapshot = None
        if isinstance(snapshot, dict):
            filled = apply_cashflow_metrics_fallback(snapshot, financials)
            nested = dict(snapshot.get("cashflow_metrics") or {})
            for key, value in merged_metrics.items():
                if value is not None and nested.get(key) is None:
                    nested[key] = value
                    filled.append(f"cashflow_metrics.{key}")
            if nested and nested != (snapshot.get("cashflow_metrics") or {}):
                snapshot["cashflow_metrics"] = nested
                if "cashflow_metrics" not in filled:
                    filled.append("cashflow_metrics")
            if filled:
                write_json(snapshot_path, snapshot, compact=True, compress=False)
                snapshot_updated = True

    snapshot_sync = _sync_screening_snapshot_fcf_from_cashflow_metrics(
        sources_dir=sources_dir,
        financials=financials,
        merged_metrics=merged_metrics,
    )
    snapshot_updated = snapshot_updated or bool(snapshot_sync.get("updated"))

    return {
        "updated": financials_updated or snapshot_updated,
        "financials_updated": financials_updated,
        "snapshot_updated": snapshot_updated,
        "operating_cashflow": merged_metrics.get("operating_cashflow"),
        "fcf_canonical_overlay": overlay,
        "ticker": normalized,
    }


def _default_research_sources_dir(ticker: str, output_dir: Path | None = None) -> Path:
    base = output_dir if output_dir is not None else Path("output")
    return base / "research" / ticker.strip().upper() / "sources"


def _research_sources_dir_for_cashflow_backfill(
    *,
    ticker: str | None,
    normalized_ticker: str | None,
    output_dir: Path | None,
) -> Path:
    """Prefer a cached ``financials_annual.json`` under raw or normalized research paths."""
    from value_investor.storage import resolve_json_path

    fallback = _default_research_sources_dir(
        normalized_ticker or ticker or "",
        output_dir,
    )
    seen: set[str] = set()
    for candidate in (ticker, normalized_ticker):
        if not candidate:
            continue
        key = candidate.strip().upper()
        if not key or key in seen:
            continue
        seen.add(key)
        sources_dir = _default_research_sources_dir(key, output_dir)
        if resolve_json_path(sources_dir / "financials_annual.json") is not None:
            return sources_dir
    return fallback


def _normalize_yahoo_statement_label(label: str) -> str:
    """Split yfinance-concatenated IFRS cash-flow row labels for heuristic matching."""
    text = str(label or "").strip()
    if not text:
        return ""
    text = re.sub(r"(?i)flows(from)", r"flows \1", text)
    text = re.sub(r"(?i)from(used)", r"from \1", text)
    text = re.sub(r"(?i)used(in)\b", r"used \1", text)
    text = re.sub(r"(?i)receipts(from)", r"receipts \1", text)
    text = re.sub(r"(?i)payments(from)", r"payments \1", text)
    text = re.sub(r"(?i)classes(of)", r"classes \1", text)
    return re.sub(r"\s+", " ", text).strip().lower()


def _score_yahoo_operating_cashflow_label(label: str) -> int:
    """Rank annual cash-flow row labels so net operating lines beat receipt/payment parts."""
    normalized = _normalize_yahoo_statement_label(label)
    compact = normalized.replace(" ", "")
    if not compact:
        return -1
    if compact in {"freecashflow", "operatingcashflow"}:
        return 100 if compact == "operatingcashflow" else -1
    if any(token in compact for token in ("investingcash", "financingcash", "cashdividend")):
        return -1
    if any(token in compact for token in ("receiptsfrom", "paymentsfrom", "classesof")):
        return 1
    if "operatingactivities" in compact and ("cashflows" in compact or "cashflow" in compact):
        return 90
    if "operatingcashflow" in compact:
        return 95
    if normalized == "operating cash flow":
        return 100
    if "operating" in normalized and "cash" in normalized:
        return 5
    return -1


def _coerced_annual_label_value(year_rows: dict[str, Any], labels: list[str]) -> float | None:
    """Read a cash-flow row label, coercing filing-style ``{value: ...}`` payloads."""
    for label in labels:
        coerced = _coerce_cashflow_metric_number(year_rows.get(label))
        if coerced is not None:
            return coerced
    from value_investor.research.ingest import _YFINANCE_CASHFLOW_CAMEL_TO_LABEL

    for raw_label, canonical in _YFINANCE_CASHFLOW_CAMEL_TO_LABEL.items():
        if canonical not in labels:
            continue
        coerced = _coerce_cashflow_metric_number(year_rows.get(raw_label))
        if coerced is not None:
            return coerced
    return None


def _pick_yahoo_operating_cashflow_from_year_rows(year_rows: dict[str, Any]) -> float | None:
    from value_investor.research.ingest import _CASHFLOW_LABEL_ALIASES

    direct = _coerced_annual_label_value(year_rows, _CASHFLOW_LABEL_ALIASES["operating_cashflow"])
    if direct is not None:
        return direct

    best_score = 0
    best_value: float | None = None
    for label, raw in year_rows.items():
        score = _score_yahoo_operating_cashflow_label(str(label))
        if score < 50:
            continue
        coerced = _coerce_cashflow_metric_number(raw)
        if coerced is None:
            continue
        if score > best_score:
            best_score = score
            best_value = coerced
    return best_value


def _extract_yahoo_statement_cashflow_metrics(financials: dict[str, Any]) -> dict[str, float]:
    """
    Pull OCF/FCF from cached Yahoo ``cash_flow`` rows when standard aliases are absent.

    yfinance sometimes serializes IFRS lines like
    ``Cash Flowsfromusedin Operating Activities Direct`` without the quote-summary
    spellings ``extract_cashflow_metrics_from_annual_financials`` recognises.
    """
    from value_investor.research.ingest import (
        _CASHFLOW_LABEL_ALIASES,
        CASHFLOW_METRIC_KEYS,
        _sorted_financial_years,
    )

    metrics: dict[str, float] = {}

    for key in CASHFLOW_METRIC_KEYS:
        top = _coerce_cashflow_metric_number(financials.get(key))
        if top is not None:
            metrics[key] = top

    cash_flow = financials.get("cash_flow") or {}
    if not cash_flow:
        return metrics

    years = _sorted_financial_years(cash_flow)
    if years:
        latest_rows = cash_flow.get(years[0]) or {}
        ocf = _pick_yahoo_operating_cashflow_from_year_rows(latest_rows)
        if ocf is not None:
            metrics.setdefault("operating_cashflow", ocf)
        fcf = _coerced_annual_label_value(latest_rows, _CASHFLOW_LABEL_ALIASES["free_cashflow"])
        if fcf is not None:
            metrics.setdefault("free_cashflow", fcf)

    if len(years) > 1:
        prior_rows = cash_flow.get(years[1]) or {}
        ocf_prev = _pick_yahoo_operating_cashflow_from_year_rows(prior_rows)
        if ocf_prev is not None:
            metrics.setdefault("operating_cashflow_prev", ocf_prev)
        fcf_prev = _coerced_annual_label_value(prior_rows, _CASHFLOW_LABEL_ALIASES["free_cashflow"])
        if fcf_prev is not None:
            metrics.setdefault("free_cashflow_prev", fcf_prev)

    return metrics


def _load_sources_json_payload(sources_dir: Path, filename: str) -> dict[str, Any] | None:
    from value_investor.storage import read_json, resolve_json_path

    resolved = resolve_json_path(sources_dir / filename)
    if resolved is None:
        return None
    try:
        payload = read_json(resolved)
    except (OSError, ValueError, TypeError):
        return None
    return payload if isinstance(payload, dict) else None


def _millions_to_absolute(millions: Any) -> float | None:
    coerced = _coerce_cashflow_metric_number(millions)
    if coerced is None:
        return None
    return float(coerced) * 1_000_000.0


def _statutory_fcf_from_ir_presentation(sources_dir: Path) -> tuple[float | None, str | None]:
    """Prefer statutory FCF lines from cached ``ir_presentation_metrics.json`` bridges."""
    payload = _load_sources_json_payload(sources_dir, "ir_presentation_metrics.json")
    if not payload:
        return None, None
    from value_investor.scoring.fcf import _annual_period_label

    best_amount: float | None = None
    best_rank = (1, 1)
    for bridge in payload.get("bridges") or []:
        if not isinstance(bridge, dict):
            continue
        derived = bridge.get("derived") or {}
        if not isinstance(derived, dict):
            continue
        amount = _millions_to_absolute(derived.get("statutory_free_cash_flow_millions"))
        if amount is None:
            continue
        period = str(bridge.get("period") or "")
        annual_rank = 0 if _annual_period_label(period) else 1
        bridge_rank = (
            0 if str(bridge.get("bridge_type") or "") == "statutory_to_adjusted_cash_flow" else 1
        )
        rank = (bridge_rank, annual_rank)
        if best_amount is None or rank < best_rank:
            best_amount = amount
            best_rank = rank
    if best_amount is not None:
        return best_amount, "ir_presentation_statutory"
    return None, None


def _statutory_fcf_from_filing_interim(sources_dir: Path) -> tuple[float | None, str | None]:
    payload = _load_sources_json_payload(sources_dir, "filing_interim_financials.json")
    if not payload:
        return None, None
    highlights = payload.get("interim_highlights")
    if not isinstance(highlights, dict):
        return None, None
    amount = _millions_to_absolute(highlights.get("free_cash_flow_millions"))
    if amount is None:
        return None, None
    return amount, "filing_interim_bodies"


def resolve_filing_aligned_fcf_canonical(
    *,
    sources_dir: Path | None,
    financials: dict[str, Any],
) -> dict[str, Any]:
    """
    Filing-aligned statutory FCF plus Yahoo TTM delta for overlay payloads.

    Priority: Yahoo annual ``cash_flow`` OCF−CapEx, SEC companyfacts, IR statutory
    bridges, then half-year statutory prose on ``filing_interim_financials.json``.
    """
    from value_investor.research.ingest import extract_cashflow_metrics_from_annual_financials
    from value_investor.scoring.fcf import compute_filing_aligned_fcf

    overlay: dict[str, Any] = {
        "filing_aligned": None,
        "filing_aligned_source": None,
        "yahoo_ttm": None,
        "filing_vs_yahoo_ttm_delta": None,
        "fiscal_year": None,
    }

    filing_aligned, fiscal_year = compute_filing_aligned_fcf(financials)
    source: str | None = "financials_annual" if filing_aligned is not None else None

    if filing_aligned is None and sources_dir is not None:
        sources_dir = Path(sources_dir)
        derived = _filing_derived_cashflow_metrics(sources_dir)
        if derived.get("free_cashflow") is not None:
            filing_aligned = float(derived["free_cashflow"])
            source = "sec_companyfacts"
        if filing_aligned is None:
            filing_aligned, source = _statutory_fcf_from_ir_presentation(sources_dir)
        if filing_aligned is None:
            filing_aligned, source = _statutory_fcf_from_filing_interim(sources_dir)

    metrics = extract_cashflow_metrics_from_annual_financials(financials)
    yahoo_ttm = _coerce_cashflow_metric_number(metrics.get("free_cashflow_ttm"))
    if yahoo_ttm is None:
        stored_metrics = financials.get("cashflow_metrics") or {}
        yahoo_ttm = _coerce_cashflow_metric_number(stored_metrics.get("free_cashflow_ttm"))

    overlay["filing_aligned"] = filing_aligned
    overlay["filing_aligned_source"] = source
    overlay["yahoo_ttm"] = yahoo_ttm
    overlay["fiscal_year"] = fiscal_year
    if filing_aligned is not None and yahoo_ttm is not None:
        overlay["filing_vs_yahoo_ttm_delta"] = float(filing_aligned) - float(yahoo_ttm)
    return overlay


def _merge_fcf_canonical_overlay(
    cashflow_metrics: dict[str, Any],
    overlay: dict[str, Any],
) -> dict[str, Any]:
    merged = dict(cashflow_metrics)
    filing_aligned = overlay.get("filing_aligned")
    if isinstance(filing_aligned, (int, float)) and filing_aligned == filing_aligned:
        merged["filing_aligned_fcf_canonical"] = float(filing_aligned)
    source = overlay.get("filing_aligned_source")
    if source:
        merged["filing_aligned_fcf_source"] = str(source)
    delta = overlay.get("filing_vs_yahoo_ttm_delta")
    if isinstance(delta, (int, float)) and delta == delta:
        merged["filing_vs_yahoo_ttm_delta"] = float(delta)
    yahoo_ttm = overlay.get("yahoo_ttm")
    if isinstance(yahoo_ttm, (int, float)) and yahoo_ttm == yahoo_ttm:
        merged.setdefault("free_cashflow_ttm", float(yahoo_ttm))
    compact_overlay = {key: value for key, value in overlay.items() if value is not None}
    if compact_overlay:
        merged["fcf_canonical_overlay"] = compact_overlay
    return merged


def _coerce_cashflow_metric_number(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, dict):
        value = value.get("value")
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:  # NaN
        return None
    return number


def _filing_derived_cashflow_metrics(sources_dir: Path | None) -> dict[str, float]:
    """Read filed OCF/FCF from ``sec_companyfacts.json`` when Yahoo annual rows omit them."""
    if sources_dir is None:
        return {}
    from value_investor.research.sec_companyfacts import load_companyfacts_source

    payload = load_companyfacts_source(Path(sources_dir))
    if not payload:
        return {}

    metrics: dict[str, float] = {}
    latest = payload.get("latest") or {}
    ocf = _coerce_cashflow_metric_number(latest.get("operating_cashflow"))
    if ocf is not None:
        metrics["operating_cashflow"] = ocf
    fcf = latest.get("free_cashflow")
    if isinstance(fcf, (int, float)) and fcf == fcf:
        metrics["free_cashflow"] = float(fcf)

    annual = payload.get("annual") or []
    if len(annual) > 1:
        prior = annual[1]
        ocf_prev = _coerce_cashflow_metric_number(prior.get("operating_cashflow"))
        if ocf_prev is not None:
            metrics["operating_cashflow_prev"] = ocf_prev
        fcf_prev = prior.get("free_cashflow")
        if isinstance(fcf_prev, (int, float)) and fcf_prev == fcf_prev:
            metrics["free_cashflow_prev"] = float(fcf_prev)
    return metrics


def _load_screening_snapshot_cashflow_metrics(
    sources_dir: Path | None,
) -> dict[str, float]:
    """Read OCF/FCF from ``screening_snapshot.json`` when annual rows omit them."""
    if sources_dir is None:
        return {}
    from value_investor.research.ingest import CASHFLOW_METRIC_KEYS
    from value_investor.storage import read_json, resolve_json_path

    snapshot_path = sources_dir / "screening_snapshot.json"
    resolved = resolve_json_path(snapshot_path)
    if resolved is None:
        return {}
    try:
        snapshot = read_json(resolved)
    except (OSError, ValueError, TypeError):
        return {}
    if not isinstance(snapshot, dict):
        return {}

    metrics: dict[str, float] = {}
    nested = snapshot.get("cashflow_metrics")
    for key in CASHFLOW_METRIC_KEYS:
        for block in (nested, snapshot):
            if not isinstance(block, dict):
                continue
            coerced = _coerce_cashflow_metric_number(block.get(key))
            if coerced is not None and key not in metrics:
                metrics[key] = coerced
    return metrics


def _financials_with_merged_yahoo_cashflow(
    financials: dict[str, Any],
    *,
    sources_dir: Path | None = None,
) -> dict[str, Any]:
    """Ensure ``cashflow_metrics`` reflects Yahoo rows and filing-derived OCF for fetch backfill."""
    from value_investor.research.ingest import (
        CASHFLOW_METRIC_KEYS,
        extract_cashflow_metrics_from_annual_financials,
    )

    merged_metrics = dict(financials.get("cashflow_metrics") or {})
    changed = False

    for key in CASHFLOW_METRIC_KEYS:
        coerced = _coerce_cashflow_metric_number(merged_metrics.get(key))
        if coerced is None:
            if key in merged_metrics and merged_metrics[key] is not None:
                del merged_metrics[key]
                changed = True
            continue
        if merged_metrics.get(key) != coerced:
            merged_metrics[key] = coerced
            changed = True

    for key, value in _load_screening_snapshot_cashflow_metrics(sources_dir).items():
        if merged_metrics.get(key) is None:
            merged_metrics[key] = value
            changed = True

    extracted = extract_cashflow_metrics_from_annual_financials(financials)
    for key, value in (extracted or {}).items():
        if value is not None and merged_metrics.get(key) != value:
            merged_metrics[key] = value
            changed = True

    for key, value in _extract_yahoo_statement_cashflow_metrics(financials).items():
        if value is not None and merged_metrics.get(key) is None:
            merged_metrics[key] = value
            changed = True

    for key in CASHFLOW_METRIC_KEYS:
        top = _coerce_cashflow_metric_number(financials.get(key))
        if top is not None and merged_metrics.get(key) is None:
            merged_metrics[key] = top
            changed = True

    for key, value in _filing_derived_cashflow_metrics(sources_dir).items():
        if merged_metrics.get(key) is None:
            merged_metrics[key] = value
            changed = True

    overlay = resolve_filing_aligned_fcf_canonical(
        sources_dir=sources_dir,
        financials={**financials, "cashflow_metrics": merged_metrics},
    )
    merged_with_overlay = _merge_fcf_canonical_overlay(merged_metrics, overlay)
    if merged_with_overlay != merged_metrics:
        merged_metrics = merged_with_overlay
        changed = True

    if not changed:
        return financials

    updated = dict(financials)
    updated["cashflow_metrics"] = merged_metrics
    return updated


def _iter_financials_annual_payloads(
    ticker: str,
    *,
    output_dir: Path | None,
    sources_dir: Path | None,
) -> list[dict[str, Any]]:
    """Collect distinct ``financials_annual.json`` payloads from output and committed stores."""
    from value_investor.research.ingest import _resolve_cached_annual_financials
    from value_investor.scoring.fcf import _financials_candidates
    from value_investor.storage import read_json, resolve_json_path

    payloads: list[dict[str, Any]] = []
    seen_paths: set[str] = set()

    def add_path(path: Path) -> None:
        resolved = resolve_json_path(path)
        if resolved is None:
            return
        key = str(resolved)
        if key in seen_paths:
            return
        seen_paths.add(key)
        try:
            payload = read_json(resolved)
        except (OSError, ValueError, TypeError):
            return
        if isinstance(payload, dict):
            from value_investor.research.ingest import financials_annual_matches_ticker

            if financials_annual_matches_ticker(payload, ticker):
                payloads.append(payload)

    if sources_dir is not None:
        add_path(sources_dir / "financials_annual.json")

    primary = _resolve_cached_annual_financials(
        ticker,
        output_dir=output_dir,
        sources_dir=sources_dir,
    )
    from value_investor.research.ingest import financials_annual_matches_ticker

    if isinstance(primary, dict) and financials_annual_matches_ticker(primary, ticker):
        payloads.append(primary)

    for path in _financials_candidates(ticker, output_dir):
        add_path(path)

    return payloads


def _pick_financials_for_cashflow_backfill(
    metrics: Any,
    *,
    financials: dict[str, Any] | None,
    ticker: str | None,
    output_dir: Path | None,
    sources_dir: Path | None,
) -> dict[str, Any] | None:
    """
    Prefer a cached annual financials payload that can fill missing OCF/FCF.

    A stale ``output/research`` mirror may include ``cash_flow`` rows without
    operating cash-flow lines while ``docs/data/research`` already holds OCF in
    ``cashflow_metrics``; ingest resolution stops at the first ``cash_flow`` block.
    """
    from value_investor.research.ingest import (
        CASHFLOW_METRIC_KEYS,
        _cashflow_backfill_score,
        apply_cashflow_metrics_fallback,
        company_metrics_cashflow_field_missing,
    )

    resolved_ticker = ticker or getattr(metrics, "ticker", None)
    needed = [
        key for key in CASHFLOW_METRIC_KEYS if company_metrics_cashflow_field_missing(metrics, key)
    ]

    best: dict[str, Any] | None = None
    best_score = -1
    seen_payloads: set[int] = set()
    from value_investor.research.ingest import financials_annual_matches_ticker

    candidates: list[dict[str, Any]] = []
    if financials is not None and (
        not resolved_ticker or financials_annual_matches_ticker(financials, str(resolved_ticker))
    ):
        candidates.append(financials)
    if resolved_ticker:
        candidates.extend(
            _iter_financials_annual_payloads(
                str(resolved_ticker),
                output_dir=output_dir,
                sources_dir=sources_dir,
            )
        )

    for raw in candidates:
        payload_id = id(raw)
        if payload_id in seen_payloads:
            continue
        seen_payloads.add(payload_id)

        merged = _financials_with_merged_yahoo_cashflow(raw, sources_dir=sources_dir)
        if needed:
            probe = dict.fromkeys(CASHFLOW_METRIC_KEYS)
            apply_cashflow_metrics_fallback(probe, merged)
            score = sum(1 for key in needed if probe.get(key) is not None)
            if score > best_score:
                best_score = score
                best = merged
            if score >= len(needed):
                break
        else:
            score = _cashflow_backfill_score(merged)
            if score > best_score:
                best_score = score
                best = merged
            if score >= len(CASHFLOW_METRIC_KEYS):
                break

    return best


def _cashflow_metrics_within_tolerance(
    actual: Any,
    expected: float,
    *,
    relative_tolerance: float,
) -> bool:
    if actual is None:
        return False
    try:
        act_f = float(actual)
        exp_f = float(expected)
    except (TypeError, ValueError):
        return False
    if act_f != act_f or exp_f != exp_f:
        return False
    denom = max(abs(exp_f), 1.0)
    return abs(act_f - exp_f) / denom <= relative_tolerance


def _filing_validated_cashflow_reference(
    financials: dict[str, Any],
    sources_dir: Path | None,
) -> tuple[dict[str, float], dict[str, str]]:
    """Yahoo annual reference with SEC ``sec_companyfacts.json`` overrides on mismatch."""
    from value_investor.research.ingest import (
        CASHFLOW_METRIC_KEYS,
        CASHFLOW_VALIDATION_REL_TOLERANCE,
        _reference_cashflow_metrics_from_financials,
    )

    raw_ref = _reference_cashflow_metrics_from_financials(financials)
    filing_derived = _filing_derived_cashflow_metrics(sources_dir)
    tol = CASHFLOW_VALIDATION_REL_TOLERANCE

    reference: dict[str, float] = {}
    sources: dict[str, str] = {}
    for key in CASHFLOW_METRIC_KEYS:
        yahoo_val = raw_ref.get(key)
        filed_val = filing_derived.get(key)
        if filed_val is not None:
            if yahoo_val is None or not _cashflow_metrics_within_tolerance(
                yahoo_val, filed_val, relative_tolerance=tol
            ):
                reference[key] = float(filed_val)
                sources[key] = "sec_companyfacts"
                continue
        if yahoo_val is not None:
            reference[key] = float(yahoo_val)
            sources[key] = "yahoo_financials_annual"
    return reference, sources


def _reconcile_company_metrics_cashflow_with_filings(
    metrics: Any,
    *,
    financials: dict[str, Any] | None,
    sources_dir: Path | None,
) -> list[str]:
    """Align populated OCF/FCF on ``CompanyMetrics`` with filing-validated annual references."""
    if not isinstance(financials, dict):
        return []

    from value_investor.research.ingest import (
        CASHFLOW_METRIC_KEYS,
        CASHFLOW_VALIDATION_REL_TOLERANCE,
    )

    reference, source_map = _filing_validated_cashflow_reference(financials, sources_dir)
    if not reference:
        return []

    updated: list[str] = []
    data_sources = getattr(metrics, "data_sources", None)
    if data_sources is None and hasattr(metrics, "data_sources"):
        metrics.data_sources = {}
        data_sources = metrics.data_sources
    if not isinstance(data_sources, dict):
        data_sources = {}

    for key in CASHFLOW_METRIC_KEYS:
        expected = reference.get(key)
        if expected is None:
            continue
        actual = getattr(metrics, key, None)
        if _cashflow_metrics_within_tolerance(
            actual, expected, relative_tolerance=CASHFLOW_VALIDATION_REL_TOLERANCE
        ):
            continue
        if hasattr(metrics, key):
            setattr(metrics, key, expected)
            updated.append(key)
            if isinstance(getattr(metrics, "data_sources", None), dict):
                metrics.data_sources[key] = source_map.get(key, "yahoo_financials_annual")
    return updated


def supplement_company_metrics_cashflow(
    metrics: Any,
    *,
    financials: dict[str, Any] | None = None,
    ticker: str | None = None,
    output_dir: Path | None = None,
    sources_dir: Path | None = None,
    allow_live_fetch: bool = True,
) -> list[str]:
    """Backfill ``CompanyMetrics`` cash-flow fields from cached ``financials_annual.json``."""
    from value_investor.research.ingest import (
        CASHFLOW_METRIC_KEYS,
        apply_cashflow_metrics_fallback,
        company_metrics_cashflow_field_missing,
    )
    from value_investor.research.ingest import (
        supplement_company_metrics_cashflow as _ingest_supplement,
    )

    resolved_ticker = ticker or getattr(metrics, "ticker", None)
    payload = _pick_financials_for_cashflow_backfill(
        metrics,
        financials=financials,
        ticker=str(resolved_ticker) if resolved_ticker else None,
        output_dir=output_dir,
        sources_dir=sources_dir,
    )
    preferred_financials = payload if isinstance(payload, dict) else financials

    filled = _ingest_supplement(
        metrics,
        financials=preferred_financials,
        ticker=ticker,
        output_dir=output_dir,
        sources_dir=sources_dir,
        allow_live_fetch=allow_live_fetch,
    )
    still_missing = [
        key for key in CASHFLOW_METRIC_KEYS if company_metrics_cashflow_field_missing(metrics, key)
    ]
    if still_missing and isinstance(payload, dict):
        metrics_dict = metrics.to_dict() if hasattr(metrics, "to_dict") else dict(metrics)
        extra = apply_cashflow_metrics_fallback(metrics_dict, payload)
        if extra:
            for key in extra:
                if hasattr(metrics, key):
                    setattr(metrics, key, metrics_dict[key])
            source_map = getattr(metrics, "data_sources", None)
            if isinstance(source_map, dict):
                for key in extra:
                    source_map[key] = "yahoo_financials_annual"
            for key in extra:
                if key not in filled:
                    filled.append(key)

    reconciled = _reconcile_company_metrics_cashflow_with_filings(
        metrics,
        financials=payload,
        sources_dir=sources_dir,
    )
    if not reconciled:
        return filled

    merged = list(filled)
    for key in reconciled:
        if key not in merged:
            merged.append(key)
    return merged


def install_fetch_cashflow_fallback() -> None:
    """Patch ``fetch_company_metrics`` to backfill OCF/FCF from ``financials_annual.json``."""
    from value_investor import fetch as fetch_mod

    current = fetch_mod.fetch_company_metrics
    if getattr(current, "_filings_cashflow_fallback_installed", False):
        # Tests may clear ``_cashflow_fallback_installed`` on the live wrapper; keep flags aligned.
        current._cashflow_fallback_installed = True  # type: ignore[attr-defined]
        return

    def fetch_company_metrics_with_cashflow_fallback(
        ticker: str,
        name: str | None = None,
        sector: str | None = None,
        *,
        market: str | None = None,
    ):
        metrics = current(ticker, name=name, sector=sector, market=market)
        try:
            raw_ticker = (ticker or "").strip().upper()
            resolved = (metrics.ticker or raw_ticker).strip().upper()
            output_dir = Path("output")
            supplement_company_metrics_cashflow(
                metrics,
                ticker=raw_ticker or resolved,
                output_dir=output_dir,
                sources_dir=_research_sources_dir_for_cashflow_backfill(
                    ticker=raw_ticker,
                    normalized_ticker=resolved,
                    output_dir=output_dir,
                ),
                allow_live_fetch=False,
            )
        except Exception as exc:  # noqa: BLE001 — screening should continue
            logger.debug("Cash-flow fallback failed for %s: %s", ticker, exc)
        return metrics

    fetch_company_metrics_with_cashflow_fallback._filings_cashflow_fallback_installed = True  # type: ignore[attr-defined]
    fetch_company_metrics_with_cashflow_fallback._cashflow_fallback_installed = True  # type: ignore[attr-defined]
    fetch_mod.fetch_company_metrics = fetch_company_metrics_with_cashflow_fallback


def _install_peer_output_dir_guard() -> None:
    """Keep peer manifest materialization off committed research for flat tmp_path packs."""
    try:
        from value_investor.scoring import peer_model_pass_table as peer_mod
    except ImportError:
        return
    if getattr(peer_mod, "_output_dir_flat_tmp_guard", False):
        return

    _original = peer_mod._output_dir_from_sources_dir
    committed_research = Path(__file__).resolve().parents[3] / "docs" / "data" / "research"

    def _output_dir_from_sources_dir(sources_dir: Path) -> Path | None:
        resolved = _original(sources_dir)
        if resolved is not None:
            return resolved
        path = Path(sources_dir).resolve()
        if path.name == "sources":
            return None
        try:
            if path.is_relative_to(committed_research.resolve()):
                return None
        except (ValueError, OSError):
            pass
        return path

    peer_mod._output_dir_from_sources_dir = _output_dir_from_sources_dir
    peer_mod._output_dir_flat_tmp_guard = True


install_library_rememo_reconciliation()
install_fetch_cashflow_fallback()
_install_peer_output_dir_guard()
