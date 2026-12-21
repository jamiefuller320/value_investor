"""Tests for Companies House client + historical deepen (mocked HTTP)."""

from __future__ import annotations

import json
import urllib.request
from pathlib import Path
from unittest.mock import patch

import pytest

from value_investor.research.companies_house import (
    CH_DEEPEN_OCR_MAX_PAGES,
    DEEPEN_MAX_ACCOUNTS,
    DEFAULT_MAX_ACCOUNTS,
    MIME_PDF,
    MIME_XHTML,
    _ch_document_downloads_with_pdf_fallback,
    _splice_ch_deepen_note_sections,
    _StripAuthOnRedirect,
    ch_document_id_from_metadata_url,
    ch_document_metadata_url,
    fetch_accounts_filing_rows,
    fetch_companies_house_filing_body,
    fetch_document_bytes,
    fetch_filings_companies_house,
    fetch_uk_listed_ch_filed_accounts_pdf_body,
    is_uk_listed_ticker,
    load_company_number_map,
    register_enhanced_ch_body_fetch,
    resolve_company_number,
    save_company_number_map,
    search_company_number,
)
from value_investor.research.deepen_sources import deepen_sources_for_memo_tickers
from value_investor.research.document import ResearchDocument
from value_investor.research.filings import (
    _BUILTIN_IR_URLS,
    fetch_filings_ir_allowlist,
    ingest_filings,
    load_ir_url_allowlist,
)
from value_investor.research.store import ResearchStore


def test_strip_auth_on_redirect_drops_authorization():
    handler = _StripAuthOnRedirect()
    req = urllib.request.Request(
        "https://document-api.company-information.service.gov.uk/document/x/content",
        headers={
            "Authorization": "Basic dGVzdDo=",
            "Accept": "application/pdf",
            "User-Agent": "test",
        },
        method="GET",
    )

    # Minimal fake redirect response headers
    class _Hdrs(dict):
        def get_all(self, name, default=None):  # noqa: ANN001
            return [self[name]] if name in self else default

    headers = _Hdrs(
        {"Location": "https://s3.eu-west-2.amazonaws.com/bucket/doc?X-Amz-Algorithm=AWS4"}
    )
    new_req = handler.redirect_request(
        req,
        fp=None,
        code=302,
        msg="Found",
        headers=headers,
        newurl=headers["Location"],
    )
    assert new_req is not None
    assert "Authorization" not in new_req.headers
    assert "authorization" not in {k.lower() for k in new_req.headers}
    assert new_req.get_header("Accept") == "application/pdf"


def test_ch_document_id_from_metadata_url():
    url = (
        "https://document-api.company-information.service.gov.uk/document/"
        "7iLf3HQWfOUlSiKOvCISIf9zIePMlIhubeQAUqF0Ivg"
    )
    assert ch_document_id_from_metadata_url(url) == "7iLf3HQWfOUlSiKOvCISIf9zIePMlIhubeQAUqF0Ivg"
    assert ch_document_id_from_metadata_url("https://example.com/doc") is None


def test_ch_document_metadata_url_strips_content_suffix():
    """eng-20261110-02: content-hop URLs in filings_index must resolve to metadata JSON endpoint."""
    doc_id = "7iLf3HQWfOUlSiKOvCISIf9zIePMlIhubeQAUqF0Ivg"
    meta = f"https://document-api.company-information.service.gov.uk/document/{doc_id}"
    content = f"{meta}/content"
    assert ch_document_metadata_url(content) == meta
    assert ch_document_metadata_url(f"/document/{doc_id}/content") == meta
    assert ch_document_id_from_metadata_url(content) == doc_id


def test_fetch_document_bytes_rejects_corrupt_pdf_and_falls_back_to_ixbrl(monkeypatch):
    """eng-20261110-02: garbled PDF hop must fall through to iXBRL for CH accounts."""
    meta = {
        "links": {"document": "/document/eng02/content"},
        "resources": {
            MIME_PDF: {"content_length": 50_000},
            MIME_XHTML: {"content_length": 0},
        },
    }
    calls: list[str] = []

    def fake_get(url, *, api_key, accept="application/json", timeout=60.0, retries=2):
        if url.endswith("/document/eng02"):
            return json.dumps(meta).encode("utf-8")
        calls.append(accept)
        if accept == MIME_PDF:
            return b"<html>error</html>" + (b"x" * 400)
        return b"<html>pension borrowings covenant going concern cash flow " + (b"y" * 300)

    monkeypatch.setattr("value_investor.research.companies_house._ch_get", fake_get)
    monkeypatch.setattr(
        "value_investor.research.companies_house.time.sleep", lambda *_a, **_k: None
    )
    fetched = fetch_document_bytes(
        "https://document-api.company-information.service.gov.uk/document/eng02/content",
        api_key="test-key",
    )
    assert fetched is not None
    assert fetched[1] == MIME_XHTML
    assert MIME_PDF in calls
    assert MIME_XHTML in calls


def test_fetch_accounts_filing_rows_sets_ch_document_id(monkeypatch):
    payload = {
        "items": [
            {
                "transaction_id": "tx1",
                "description": "accounts-with-accounts-type-full",
                "date": "2024-03-15",
                "links": {
                    "document_metadata": (
                        "https://document-api.company-information.service.gov.uk/"
                        "document/abcDocId99"
                    )
                },
            }
        ]
    }

    monkeypatch.setattr(
        "value_investor.research.companies_house._ch_get",
        lambda *a, **k: json.dumps(payload).encode("utf-8"),
    )
    monkeypatch.setattr(
        "value_investor.research.companies_house.time.sleep",
        lambda *_a, **_k: None,
    )
    rows = fetch_accounts_filing_rows(
        company_number="00006400",
        api_key="test-key",
        max_accounts=1,
    )
    assert rows[0]["ch_document_id"] == "abcDocId99"
    assert rows[0]["document_metadata_url"] == rows[0]["url"]


def test_load_and_save_company_number_map(tmp_path: Path):
    path = tmp_path / "ch.json"
    save_company_number_map({"SHEL.L": "00006400"}, path)
    mapping = load_company_number_map(path)
    assert mapping["SHEL.L"] == "00006400"
    save_company_number_map({"BP.L": "00102498"}, path)
    mapping = load_company_number_map(path)
    assert mapping["SHEL.L"] == "00006400"
    assert mapping["BP.L"] == "00102498"


def test_fetch_filings_companies_house_noop_without_api_key(monkeypatch):
    monkeypatch.delenv("COMPANIES_HOUSE_API_KEY", raising=False)
    rows = fetch_filings_companies_house(
        ticker="SHEL.L",
        company_name="Shell plc",
    )
    assert rows == []


def test_search_company_number_prefers_active_name_overlap(monkeypatch):
    payload = {
        "items": [
            {
                "company_number": "99999999",
                "title": "SHELLAC COATINGS LTD",
                "company_status": "dissolved",
            },
            {
                "company_number": "00006400",
                "title": "SHELL PLC",
                "company_status": "active",
            },
        ]
    }

    def fake_get(url, *, api_key, accept="application/json", timeout=60.0, retries=2):
        return json.dumps(payload).encode("utf-8")

    monkeypatch.setattr(
        "value_investor.research.companies_house._ch_get",
        fake_get,
    )
    number = search_company_number(
        company_name="Shell plc",
        ticker="SHEL.L",
        api_key="test-key",
    )
    assert number == "00006400"


@pytest.mark.parametrize(
    "items",
    [
        [
            {
                "company_number": "08700766",
                "title": "ACME WIDGETS LIMITED",
                "company_status": "active",
            }
        ],
        [
            {
                "company_number": "01234567",
                "title": "ORIGIN ENTERPRISES LTD",
                "company_status": "dissolved",
            }
        ],
        [],
    ],
    ids=["unrelated-active", "only-dissolved-match", "no-hits"],
)
def test_search_company_number_returns_none_without_a_real_match(monkeypatch, tmp_path, items):
    monkeypatch.setattr(
        "value_investor.research.companies_house._ch_get",
        lambda *a, **k: json.dumps({"items": items}).encode("utf-8"),
    )
    monkeypatch.setattr("value_investor.research.companies_house.time.sleep", lambda s: None)
    assert (
        search_company_number(company_name="Origin Enterprises plc", ticker="OIZ.IR", api_key="k")
        is None
    )
    path = tmp_path / "ch.json"
    assert (
        resolve_company_number(
            ticker="OIZ.IR", company_name="Origin Enterprises plc", api_key="k", map_path=path
        )
        is None
    )
    assert not path.exists()


def test_resolve_company_number_amc_l_hard_override_skips_wrong_cached_homonym(
    monkeypatch, tmp_path
):
    """eng-20261220-05: Dutch-listed AMC.L must not bind UK micro-entity CH accounts."""
    path = tmp_path / "ch.json"
    save_company_number_map({"AMC.L": "06820460"}, path)

    def boom(*args, **kwargs):
        raise AssertionError("should not search when AMC.L is hard-overridden to none")

    monkeypatch.setattr("value_investor.research.companies_house.search_company_number", boom)
    assert (
        resolve_company_number(
            ticker="AMC.L",
            company_name="Airtel Mobile Commerce N.V.",
            api_key="k",
            map_path=path,
        )
        is None
    )


def test_resolve_company_number_none_marker_skips_search(monkeypatch, tmp_path):
    path = tmp_path / "ch.json"
    save_company_number_map({"RHIM.L": "none"}, path)

    def boom(*args, **kwargs):
        raise AssertionError("should not search an issuer marked none")

    monkeypatch.setattr("value_investor.research.companies_house.search_company_number", boom)
    assert (
        resolve_company_number(
            ticker="RHIM.L", company_name="RHI Magnesita N.V.", api_key="k", map_path=path
        )
        is None
    )


def test_committed_map_corrections_hold():
    mapping = load_company_number_map(Path("docs/data/companies_house_numbers.json"))
    assert mapping["SN.L"] == "00324357"
    assert mapping["ABF.L"] == "00293262"
    assert mapping["KGF.L"] == "01664812"
    assert mapping["N91.L"] == "12245293"
    assert mapping["BGEO.L"] == "10917019"
    assert mapping["RHIM.L"] == "none"
    for ticker in (
        "BME.L",
        "CAPD.L",
        "POLN.L",
        "GCP.L",
        "PTEC.L",
        "PPH.L",
        "ATYM.L",
        "LRE.L",
        "GFTU.L",
        "NEW.L",
    ):
        assert mapping[ticker] == "none"


def test_resolve_company_number_enquest_from_repo_map(monkeypatch):
    """eng-20261025-05: ENQ.L uses cached Companies House number for filing fetch."""
    monkeypatch.setenv("COMPANIES_HOUSE_API_KEY", "test-key")

    def boom(*args, **kwargs):
        raise AssertionError("should not search when ENQ.L is mapped")

    monkeypatch.setattr(
        "value_investor.research.companies_house.search_company_number",
        boom,
    )
    number = resolve_company_number(
        ticker="ENQ.L",
        company_name="EnQuest PLC",
        map_path=Path("docs/data/companies_house_numbers.json"),
    )
    assert number == "07140891"


def test_resolve_company_number_uses_cache_before_search(tmp_path: Path, monkeypatch):
    path = tmp_path / "ch.json"
    save_company_number_map({"SHEL.L": "00006400"}, path)
    called = {"search": 0}

    def boom(*args, **kwargs):
        called["search"] += 1
        raise AssertionError("should not search when cached")

    monkeypatch.setattr(
        "value_investor.research.companies_house.search_company_number",
        boom,
    )
    monkeypatch.setenv("COMPANIES_HOUSE_API_KEY", "test-key")
    number = resolve_company_number(
        ticker="SHEL.L",
        company_name="Shell plc",
        map_path=path,
    )
    assert number == "00006400"
    assert called["search"] == 0


def test_search_company_number_penalizes_dormant(monkeypatch):
    payload = {
        "items": [
            {
                "company_number": "16354310",
                "title": "RIO TINTO PLC",
                "company_status": "dormant",
            },
            {
                "company_number": "00719885",
                "title": "RIO TINTO PLC",
                "company_status": "active",
            },
        ]
    }

    monkeypatch.setattr(
        "value_investor.research.companies_house._ch_get",
        lambda *a, **k: json.dumps(payload).encode("utf-8"),
    )
    number = search_company_number(
        company_name="Rio Tinto plc",
        ticker="RIO.L",
        api_key="test-key",
    )
    assert number == "00719885"


def test_fetch_accounts_filing_rows_skips_dormant(monkeypatch):
    payload = {
        "items": [
            {
                "transaction_id": "tx_dormant",
                "description": "accounts-with-made-up-date-dormant-company-accounts",
                "date": "2025-03-15",
                "links": {
                    "document_metadata": (
                        "https://document-api.company-information.service.gov.uk/document/d"
                    )
                },
            },
            {
                "transaction_id": "tx_full",
                "description": "accounts-with-accounts-type-full",
                "date": "2024-03-15",
                "links": {
                    "document_metadata": (
                        "https://document-api.company-information.service.gov.uk/document/f"
                    )
                },
            },
        ]
    }

    monkeypatch.setattr(
        "value_investor.research.companies_house._ch_get",
        lambda *a, **k: json.dumps(payload).encode("utf-8"),
    )
    monkeypatch.setattr(
        "value_investor.research.companies_house.time.sleep",
        lambda *_a, **_k: None,
    )
    rows = fetch_accounts_filing_rows(
        company_number="00719885",
        api_key="test-key",
        max_accounts=5,
    )
    assert len(rows) == 1
    assert "full" in rows[0]["headline"]


def test_fetch_accounts_filing_rows_canonicalizes_relative_document_metadata_url(
    monkeypatch,
):
    """eng-20261221-01: filing-history relative /document/.../content URLs must normalize."""
    doc_id = "relDocIdEng2026122101"
    payload = {
        "items": [
            {
                "transaction_id": "tx_rel",
                "description": "accounts-with-accounts-type-full",
                "date": "2024-03-15",
                "links": {"document_metadata": f"/document/{doc_id}/content"},
            }
        ]
    }

    monkeypatch.setattr(
        "value_investor.research.companies_house._ch_get",
        lambda *a, **k: json.dumps(payload).encode("utf-8"),
    )
    monkeypatch.setattr(
        "value_investor.research.companies_house.time.sleep",
        lambda *_a, **_k: None,
    )
    rows = fetch_accounts_filing_rows(
        company_number="00006400",
        api_key="test-key",
        max_accounts=1,
    )
    expected = "https://document-api.company-information.service.gov.uk/document/" + doc_id
    assert rows[0]["document_metadata_url"] == expected
    assert rows[0]["url"] == expected
    assert rows[0]["ch_document_id"] == doc_id


def test_fetch_accounts_filing_rows_limits_and_shapes(monkeypatch):
    items = []
    for i in range(8):
        items.append(
            {
                "transaction_id": f"tx{i}",
                "description": f"accounts-with-accounts-type-full-{i}",
                "date": f"202{i % 5}-03-15",
                "links": {
                    "document_metadata": (
                        f"https://document-api.company-information.service.gov.uk/document/{i}"
                    )
                },
            }
        )
    payload = {"items": items}

    monkeypatch.setattr(
        "value_investor.research.companies_house._ch_get",
        lambda *a, **k: json.dumps(payload).encode("utf-8"),
    )
    monkeypatch.setattr(
        "value_investor.research.companies_house.time.sleep",
        lambda *_a, **_k: None,
    )
    rows = fetch_accounts_filing_rows(
        company_number="00006400",
        api_key="test-key",
        max_accounts=3,
    )
    assert len(rows) == 3
    assert rows[0]["source"] == "companies_house"
    assert rows[0]["period"] == "annual"
    assert rows[0]["document_metadata_url"].startswith("https://")


def test_ingest_filings_merges_companies_house_and_deepens(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("COMPANIES_HOUSE_API_KEY", "test-key")
    ch_rows = [
        {
            "id": "ch_00006400_tx1",
            "source": "companies_house",
            "headline": "Companies House accounts — full",
            "published_at": "2025-03-15T00:00:00+00:00",
            "url": "https://document-api.example/doc/1",
            "period": "annual",
            "category": "accounts",
            "summary": "full",
            "has_body": False,
            "body_path": None,
            "priority": 140,
            "document_metadata_url": "https://document-api.example/doc/1",
        }
    ]
    with (
        patch("value_investor.research.filings.fetch_filings_ticker_api", return_value=[]),
        patch("value_investor.research.filings.fetch_filings_google_news", return_value=[]),
        patch(
            "value_investor.research.companies_house.fetch_filings_companies_house",
            return_value=ch_rows,
        ) as ch_mock,
        patch(
            "value_investor.research.filings._fetch_companies_house_body",
            return_value="A" * 250 + " pension deficit going concern",
        ),
        patch("value_investor.research.filings.fetch_filings_ir_allowlist", return_value=[]),
        patch("value_investor.research.filings.resolve_sec_cik", return_value=None),
        patch("value_investor.research.filings.fetch_filings_investegate_company", return_value=[]),
        patch(
            "value_investor.research.filings.enrich_filing_rows",
            side_effect=lambda rows, **kwargs: rows,
        ),
    ):
        meta = ingest_filings(
            ticker="SHEL.L",
            company_name="Shell plc",
            sources_dir=tmp_path,
            market="ftse350",
            deepen_history=True,
        )

    assert ch_mock.call_args.kwargs["max_accounts"] == DEEPEN_MAX_ACCOUNTS
    assert meta["filings_summary"]["annual"] == 1
    assert meta["filings_summary"]["with_body"] == 1
    assert "companies_house" in meta["filings_sources"]


def test_ingest_filings_default_ch_accounts_not_deepen(tmp_path: Path):
    with (
        patch("value_investor.research.filings.fetch_filings_ticker_api", return_value=[]),
        patch("value_investor.research.filings.fetch_filings_google_news", return_value=[]),
        patch(
            "value_investor.research.companies_house.fetch_filings_companies_house",
            return_value=[],
        ) as ch_mock,
        patch("value_investor.research.filings.fetch_filings_ir_allowlist", return_value=[]),
    ):
        ingest_filings(
            ticker="SHEL.L",
            company_name="Shell plc",
            sources_dir=tmp_path,
            market="ftse350",
            deepen_history=False,
        )
    assert ch_mock.call_args.kwargs["max_accounts"] == DEFAULT_MAX_ACCOUNTS


def test_ir_allowlist_load_and_fetch(tmp_path: Path):
    path = tmp_path / "ir.json"
    path.write_text(
        json.dumps(
            {
                "urls": {
                    "HIK.L": [
                        "https://www.hikma.com/investors/annual-report-2024.pdf",
                        "https://www.hikma.com/investors/interim-results.pdf",
                    ],
                    "SHEL.L": [
                        "https://www.sec.gov/Archives/edgar/data/1306965/000162828026017024/shel-20251231.htm",
                    ],
                }
            }
        ),
        encoding="utf-8",
    )
    file_hik_urls = [
        "https://www.hikma.com/investors/annual-report-2024.pdf",
        "https://www.hikma.com/investors/interim-results.pdf",
    ]
    mapping = load_ir_url_allowlist(path)
    builtin_hik = _BUILTIN_IR_URLS.get("HIK.L") or []
    assert all(url in mapping["HIK.L"] for url in file_hik_urls)
    assert len(mapping["HIK.L"]) == len(file_hik_urls) + len(builtin_hik)

    rows = fetch_filings_ir_allowlist("HIK.L", path=path)
    assert len(rows) == len(mapping["HIK.L"])
    assert rows[0]["source"] == "ir_allowlist"
    assert rows[0]["url"] == file_hik_urls[0]
    assert rows[0]["period"] == "annual"
    assert rows[1]["url"] == file_hik_urls[1]
    assert rows[1]["period"] == "interim"
    shel = fetch_filings_ir_allowlist("SHEL.L", path=path)
    builtin_shel = _BUILTIN_IR_URLS.get("SHEL.L") or []
    assert len(mapping["SHEL.L"]) == len(builtin_shel)
    assert len(shel) == len(mapping["SHEL.L"])
    assert shel[0]["period"] == "annual"


def test_deepen_sources_for_memo_tickers(tmp_path: Path):
    store = ResearchStore(tmp_path)
    doc = ResearchDocument(
        ticker="EXAM.L",
        name="Example PLC",
        signal="buy",
        version=1,
        created_at="2026-07-01T00:00:00+00:00",
        updated_at="2026-07-01T00:00:00+00:00",
        mode="initial",
        executive_summary="Summary",
    )
    store.save(doc)

    with patch(
        "value_investor.research.deepen_sources.ingest_research_sources",
        return_value={
            "filings_summary": {"total": 5, "with_body": 3, "annual": 2},
        },
    ) as ingest_mock:
        result = deepen_sources_for_memo_tickers(
            output_dir=tmp_path,
            tickers=["EXAM.L"],
            market="ftse350",
        )

    assert len(result.deepened) == 1
    assert result.deepened[0]["ticker"] == "EXAM.L"
    assert result.deepened[0]["filings_with_body"] == 3
    assert ingest_mock.call_args.kwargs["deepen_history"] is True
    summary_path = tmp_path / "deepen_sources_summary.json"
    assert summary_path.exists()
    payload = json.loads(summary_path.read_text(encoding="utf-8"))
    assert "not backdated" in payload["note"]


def test_deepen_sources_skips_missing_memo(tmp_path: Path):
    result = deepen_sources_for_memo_tickers(
        output_dir=tmp_path,
        tickers=["MISSING.L"],
        market="ftse350",
    )
    assert result.skipped == ["MISSING.L"]
    assert result.deepened == []


def test_splice_ch_deepen_note_sections_reaches_contract_assets_and_jvs():
    """eng-20260919-02: MGNS-style OCR front-matter must not hide consolidated note sections."""
    front_matter = "Annual Report 2025 strategic report chief executive our businesses " + (
        "empowered teams sustainability MSCI " * 400
    )
    notes = (
        " NOTES TO THE CONSOLIDATED FINANCIAL STATEMENTS "
        " NOTE 14 Contract assets £335.4m (2024: £302.9m) trade receivables "
        " NOTE 15 Joint ventures investments in joint ventures share of profit £12.3m "
    )
    merged = _splice_ch_deepen_note_sections(front_matter + notes)
    assert "Contract assets" in merged
    assert "Joint ventures" in merged
    assert "335.4m" in merged


def test_mgns_ch_filing_body_deepens_beyond_ocr_front_matter(monkeypatch):
    """eng-20260919-02: Morgan Sindall amended CH accounts need note depth, not cover OCR."""
    monkeypatch.setenv("COMPANIES_HOUSE_API_KEY", "test-key")
    row = {
        "id": "ch_00521970_MzUzODczOTEzNWFkaXF6a2N4",
        "company_number": "00521970",
        "document_metadata_url": (
            "https://document-api.company-information.service.gov.uk/document/mgns-amended"
        ),
    }
    shallow = "Amended Accounts Annual Report 2025 strategic report chief executive " + (
        "our record performance in 2025 " * 120
    )
    deep_notes = (
        " NOTES TO THE CONSOLIDATED FINANCIAL STATEMENTS "
        " NOTE 14 Contract assets £335.4m (2024: £302.9m) "
        " NOTE 15 Joint ventures investments in joint ventures "
    )

    def fake_iter(*_args, **_kwargs):
        return [(b"%PDF-1.4", MIME_PDF)]

    def fake_extract(_raw, _content_type):
        return shallow

    def fake_ocr(_raw, *, max_pages=None):
        if max_pages is not None and max_pages >= CH_DEEPEN_OCR_MAX_PAGES:
            return shallow + deep_notes
        return shallow

    monkeypatch.setattr(
        "value_investor.research.companies_house.iter_ch_document_downloads",
        fake_iter,
    )
    monkeypatch.setattr(
        "value_investor.research.filings._extract_filing_document_text",
        fake_extract,
    )
    monkeypatch.setattr(
        "value_investor.research.filings._ocr_pdf_text",
        fake_ocr,
    )

    body = fetch_companies_house_filing_body(row)
    assert body is not None
    assert "Contract assets" in body
    assert "Joint ventures" in body
    assert "335.4m" in body


def test_register_enhanced_ch_body_fetch_replaces_filings_hook():
    from value_investor.research import filings as filings_mod

    register_enhanced_ch_body_fetch()
    assert getattr(filings_mod._fetch_companies_house_body, "_ch_deepened", False) is True


def test_is_uk_listed_ticker():
    assert is_uk_listed_ticker("AEP.L") is True
    assert is_uk_listed_ticker("ITV.L") is True
    assert is_uk_listed_ticker("AZN") is False


def test_ch_document_downloads_with_pdf_fallback_when_iter_empty(monkeypatch):
    """eng-20261209-05: PDF-only CH accounts must download when iter_ch returns nothing."""
    meta_url = "https://document-api.company-information.service.gov.uk/document/aep-pdf"
    meta = {
        "links": {"document": "/document/aep-pdf/content"},
        "resources": {MIME_PDF: {"content_length": 4_500_000}},
    }
    calls: list[str] = []

    monkeypatch.setattr(
        "value_investor.research.companies_house.iter_ch_document_downloads",
        lambda *args, **kwargs: [],
    )
    monkeypatch.setattr(
        "value_investor.research.companies_house.fetch_document_metadata",
        lambda *args, **kwargs: meta,
    )

    def fake_fetch_bytes(url, *, api_key, prefer=None, metadata=None):
        calls.append(str(prefer))
        return (b"%PDF-1.4 image-only plantation accounts", MIME_PDF)

    monkeypatch.setattr(
        "value_investor.research.companies_house.fetch_document_bytes",
        fake_fetch_bytes,
    )
    downloads = _ch_document_downloads_with_pdf_fallback(meta_url, api_key="test-key")
    assert len(downloads) == 1
    assert downloads[0][1] == MIME_PDF
    assert MIME_PDF in calls


def test_aep_l_ch_filed_accounts_pdf_pipeline_image_only(monkeypatch):
    """eng-20261209-05: AEP.L-style PDF-only group accounts supply statutory note depth."""
    monkeypatch.setenv("COMPANIES_HOUSE_API_KEY", "test-key")
    ch_row = {
        "id": "ch_01884630_MzUyODQ4NTgzM2FkaXF6a2N4",
        "source": "companies_house",
        "company_number": "01884630",
        "period": "annual",
        "document_metadata_url": (
            "https://document-api.company-information.service.gov.uk/document/aep-fy2025"
        ),
    }
    shallow = "Anglo-Eastern Plantations strategic report cover contents " * 8
    deep_ocr = (
        shallow
        + " NOTES TO THE CONSOLIDATED FINANCIAL STATEMENTS "
        + "Net cash generated from operating activities £83.6 million "
        + "Borrowings covenant going concern plantation segment revenue "
        + ("pension deficit free cash flow dividend " * 40)
    )

    def fake_list(**kwargs):
        return [ch_row]

    def fake_downloads(*_args, **_kwargs):
        return [(b"%PDF-1.4", MIME_PDF)]

    def fake_extract(_raw, _content_type):
        return shallow

    def fake_ocr(_raw, *, max_pages=None):
        if max_pages is not None and max_pages >= CH_DEEPEN_OCR_MAX_PAGES:
            return deep_ocr
        return shallow

    monkeypatch.setattr(
        "value_investor.research.companies_house.fetch_filings_companies_house",
        fake_list,
    )
    monkeypatch.setattr(
        "value_investor.research.companies_house._ch_document_downloads_with_pdf_fallback",
        fake_downloads,
    )
    monkeypatch.setattr(
        "value_investor.research.filings._extract_filing_document_text",
        fake_extract,
    )
    monkeypatch.setattr(
        "value_investor.research.filings._ocr_pdf_text",
        fake_ocr,
    )

    result = fetch_uk_listed_ch_filed_accounts_pdf_body(
        ticker="AEP.L",
        company_name="AEP Plantations Plc",
    )
    assert result.get("skipped") is False
    assert result["body"] is not None
    assert "CONSOLIDATED FINANCIAL STATEMENTS" in result["body"]
    assert "83.6 million" in result["body"]
    assert result["filing_id"] == ch_row["id"]


def test_fetch_uk_listed_ch_filed_accounts_skips_non_uk():
    result = fetch_uk_listed_ch_filed_accounts_pdf_body(
        ticker="IFX.DE",
        company_name="Infineon",
    )
    assert result["skipped"] is True
    assert result["note"] == "not_uk_listed"


_ITV_IXBRL_FIXTURE_HTML = (
    b'<html xmlns:ix="http://www.xbrl.org/2013/inlineXBRL">'
    b"<body><div>Cover and strategic highlights only</div>"
    b'<ix:nonNumeric name="core:DescriptionOfPrincipalRisksAndUncertaintiesTextBlock" '
    b'contextRef="FY" escape="true">'
    b"<p>Principal risks and uncertainties include advertising cyclicality, "
    b"regulatory change, and pension funding volatility across the Group.</p>"
    b"</ix:nonNumeric>"
    b'<ix:nonNumeric name="core:PensionsTextBlock" contextRef="FY" escape="true">'
    b"<p>3.8 Pensions - Defined benefit pension surplus of GBP 198 million after "
    b"GBP 65 million of employer contributions and remeasurement gains.</p>"
    b"</ix:nonNumeric>"
    b'<ix:nonNumeric name="core:FinanceReviewTextBlock" contextRef="FY" escape="true">'
    b"<p>Finance Review - Adjusted free cash flow of GBP 212 million after lease "
    b"payments and pension contributions; dividend policy unchanged.</p>"
    b"</ix:nonNumeric>"
    b"</body></html>"
)


def test_itv_ch_filing_body_prefers_ixbrl_over_garbled_pdf_ocr(monkeypatch):
    """eng-20260919-06: ch_04967001_* group accounts must use iXBRL tags, not PDF OCR highlights."""
    monkeypatch.setenv("COMPANIES_HOUSE_API_KEY", "test-key")
    row = {
        "id": "ch_04967001_MzUyMjc5MjMzMmFkaXF6a2N4",
        "company_number": "04967001",
        "document_metadata_url": (
            "https://document-api.company-information.service.gov.uk/document/itv-fy2025"
        ),
    }
    garbled_pdf_ocr = (
        "Strategic report chairman highlights revenue £3,511m Metdng What Meiers "
        + ("fontsymbol | OCR noise " * 80)
        + " good free cash flow of leverage 1.0x dividend per share 4.5p"
    )

    def fake_iter(*_args, **_kwargs):
        return [(b"%PDF-1.4", MIME_PDF), (_ITV_IXBRL_FIXTURE_HTML, MIME_XHTML)]

    def fake_extract(raw, content_type):
        if content_type == MIME_PDF:
            return garbled_pdf_ocr
        return None

    def fake_ocr(_raw, *, max_pages=None):
        if max_pages is not None and max_pages >= CH_DEEPEN_OCR_MAX_PAGES:
            return garbled_pdf_ocr + (" strategic overview revenue growth " * 200)
        return garbled_pdf_ocr

    monkeypatch.setattr(
        "value_investor.research.companies_house.iter_ch_document_downloads",
        fake_iter,
    )
    monkeypatch.setattr(
        "value_investor.research.filings._extract_filing_document_text",
        fake_extract,
    )
    monkeypatch.setattr(
        "value_investor.research.filings._ocr_pdf_text",
        fake_ocr,
    )

    body = fetch_companies_house_filing_body(row)
    assert body is not None
    assert "fontsymbol" not in body
    assert "Principal risks and uncertainties" in body
    assert "3.8 Pensions" in body
    assert "Finance Review" in body
    assert "Adjusted free cash flow" in body


_FGP_IXBRL_FIXTURE_HTML = (
    b'<html xmlns:ix="http://www.xbrl.org/2013/inlineXBRL">'
    b"<body><div>Cover and strategic highlights only</div>"
    b'<ix:nonFraction name="core:NetCashGeneratedFromUsedInOperatingActivities" '
    b'contextRef="FY" unitRef="GBP" decimals="-3" scale="3" format="ixt:numdotdecimal">'
    b"115500</ix:nonFraction>"
    b'<ix:nonFraction name="core:PurchaseOfPropertyPlantAndEquipment" '
    b'contextRef="FY" unitRef="GBP" decimals="-3" scale="3" sign="-" format="ixt:numdotdecimal">'
    b"41700</ix:nonFraction>"
    b'<ix:nonNumeric name="core:FinanceReviewTextBlock" contextRef="FY" escape="true">'
    b"<p>Financial review - Adjusted free cash flow of GBP 73.8 million before acquisitions "
    b"and disposals; statutory operating cash flow reconciles to the consolidated statement.</p>"
    b"</ix:nonNumeric>"
    b"</body></html>"
)


def test_fgp_ch_filing_body_prefers_ixbrl_cashflow_tags_over_garbled_pdf_ocr(monkeypatch):
    """eng-20260920-06: FGP group accounts use iXBRL cash-flow tags, not PDF OCR numerics."""
    monkeypatch.setenv("COMPANIES_HOUSE_API_KEY", "test-key")
    row = {
        "id": "ch_SC157176_MzUzNzM4MjMyMGFkaXF6a2N4",
        "company_number": "SC157176",
        "document_metadata_url": (
            "https://document-api.company-information.service.gov.uk/document/fgp-fy2026"
        ),
    }
    garbled_pdf_ocr = (
        "First 7p FirstGroup plc Annual Report Better journeys "
        + ("fontsymbol | OCR noise www-firstgroupple.com " * 60)
        + " Free cash flow of £73.8m before acquisitions Adjusted operating profit up 7%"
    )

    def fake_iter(*_args, **_kwargs):
        return [(b"%PDF-1.4", MIME_PDF), (_FGP_IXBRL_FIXTURE_HTML, MIME_XHTML)]

    def fake_extract(raw, content_type):
        if content_type == MIME_PDF:
            return garbled_pdf_ocr
        return None

    def fake_ocr(_raw, *, max_pages=None):
        return garbled_pdf_ocr

    monkeypatch.setattr(
        "value_investor.research.companies_house.iter_ch_document_downloads",
        fake_iter,
    )
    monkeypatch.setattr(
        "value_investor.research.filings._extract_filing_document_text",
        fake_extract,
    )
    monkeypatch.setattr(
        "value_investor.research.filings._ocr_pdf_text",
        fake_ocr,
    )

    body = fetch_companies_house_filing_body(row)
    assert body is not None
    assert "fontsymbol" not in body
    assert "Net Cash Generated From Used In Operating Activities" in body
    assert "115.5m" in body
    assert "Purchase Of Property Plant And Equipment" in body
    assert "41.7m" in body
    assert "Adjusted free cash flow" in body
