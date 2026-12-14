"""ESEF report packages from the AMF feed (esef_ixbrl) and the XBRL EPS fallback."""

from __future__ import annotations

import io
import json
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from value_investor.research import esef_ixbrl
from value_investor.research import xbrl_annual_eps as xe

RI_LEI = "52990097YFPX9J0H5D87"
NOW = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)
PACKAGE_URL = (
    "https://fr.ftp.opendatasoft.com/datadila/INFOFI/140/8888/01/FC140645982_20260916.xbri"
)

# Shape of Pernod Ricard's FY2026 ESEF report (French, comma decimals, an
# alias prefix for the IFRS taxonomy and a segment-dimensioned fact).
REPORT = f"""<html xmlns:ix="http://www.xbrl.org/2013/inlineXBRL"
 xmlns:ixt="http://www.xbrl.org/inlineXBRL/transformation/2022-02-16"
 xmlns:xbrli="http://www.xbrl.org/2003/instance" xmlns:xbrldi="http://xbrl.org/2006/xbrldi"
 xmlns:ifrs="https://xbrl.ifrs.org/taxonomy/2024-03-27/ifrs-full"
 xmlns:pernod="http://pernod-ricard.com/20260630"><body>
<ix:header><ix:resources>
<xbrli:context id="c-1"><xbrli:entity><xbrli:identifier scheme="http://standards.iso.org/iso/17442">{RI_LEI}</xbrli:identifier></xbrli:entity>
<xbrli:period><xbrli:startDate>2024-07-01</xbrli:startDate><xbrli:endDate>2025-06-30</xbrli:endDate></xbrli:period></xbrli:context>
<xbrli:context id="c-2"><xbrli:entity><xbrli:identifier scheme="http://standards.iso.org/iso/17442">{RI_LEI}</xbrli:identifier></xbrli:entity>
<xbrli:period><xbrli:startDate>2025-07-01</xbrli:startDate><xbrli:endDate>2026-06-30</xbrli:endDate></xbrli:period></xbrli:context>
<xbrli:context id="c-3"><xbrli:entity><xbrli:identifier scheme="http://standards.iso.org/iso/17442">{RI_LEI}</xbrli:identifier>
<xbrli:segment><xbrldi:explicitMember dimension="ifrs:SegmentsAxis">pernod:AmericasMember</xbrldi:explicitMember></xbrli:segment></xbrli:entity>
<xbrli:period><xbrli:startDate>2025-07-01</xbrli:startDate><xbrli:endDate>2026-06-30</xbrli:endDate></xbrli:period></xbrli:context>
<xbrli:context id="i-1"><xbrli:entity><xbrli:identifier scheme="http://standards.iso.org/iso/17442">{RI_LEI}</xbrli:identifier></xbrli:entity>
<xbrli:period><xbrli:instant>2026-06-30</xbrli:instant></xbrli:period></xbrli:context>
<xbrli:unit id="u-1"><xbrli:measure>iso4217:EUR</xbrli:measure></xbrli:unit>
<xbrli:unit id="u-2"><xbrli:divide><xbrli:unitNumerator><xbrli:measure>iso4217:EUR</xbrli:measure></xbrli:unitNumerator>
<xbrli:unitDenominator><xbrli:measure>xbrli:shares</xbrli:measure></xbrli:unitDenominator></xbrli:divide></xbrli:unit>
<xbrli:unit id="u-3"><xbrli:measure>xbrli:shares</xbrli:measure></xbrli:unit>
</ix:resources></ix:header>
<p>EARNINGS PER SHARE – BASIC (€)
<ix:nonFraction unitRef="u-2" contextRef="c-1" decimals="2" name="ifrs:BasicEarningsLossPerShare" format="ixt:num-comma-decimal" scale="0" id="f-37">6,47</ix:nonFraction>
<ix:nonFraction unitRef="u-2" contextRef="c-2" decimals="2" name="ifrs:BasicEarningsLossPerShare" format="ixt:num-comma-decimal" scale="0" id="f-38"><span>4,78</span></ix:nonFraction></p>
<ix:nonFraction unitRef="u-1" contextRef="c-2" decimals="-6" name="ifrs:ProfitLossAttributableToOwnersOfParent" format="ixt:num-comma-decimal" scale="6" id="f-36">1&#160;203</ix:nonFraction>
<ix:nonFraction unitRef="u-1" contextRef="c-3" decimals="-6" name="ifrs:ProfitLossAttributableToOwnersOfParent" format="ixt:num-comma-decimal" scale="6" id="f-90">400</ix:nonFraction>
<ix:nonFraction unitRef="u-3" contextRef="c-2" decimals="0" name="ifrs:WeightedAverageShares" format="ixt:num-comma-decimal" scale="0" id="f-40">251 764 000</ix:nonFraction>
<ix:nonFraction unitRef="u-1" contextRef="i-1" decimals="-6" name="ifrs:Equity" format="ixt:num-comma-decimal" scale="6" id="f-50">15 000</ix:nonFraction>
<ix:nonFraction unitRef="u-1" contextRef="c-2" decimals="-6" name="ifrs:Revenue" format="ixt:num-comma-decimal" scale="6" id="f-60">10 000</ix:nonFraction>
</body></html>"""

CONCEPTS = {c for group in xe.FIELD_CONCEPTS.values() for c in group}


def _package(report: str = REPORT) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as package:
        package.writestr("pernod-2026-06-30-1-fr/reports/pernod-2026-06-30-1-fr.xhtml", report)
        package.writestr("pernod-2026-06-30-1-fr/META-INF/reportPackage.json", "{}")
    return buffer.getvalue()


def test_ixbrl_number_formats():
    assert esef_ixbrl.ixbrl_number("4,78", fmt="ixt:num-comma-decimal") == 4.78
    assert esef_ixbrl.ixbrl_number("1\u00a0203", fmt="ixt:num-comma-decimal", scale="6") == 1.203e9
    assert esef_ixbrl.ixbrl_number("1,203.5", fmt="ixt:num-dot-decimal", scale="3") == 1_203_500.0
    assert esef_ixbrl.ixbrl_number("12", fmt="ixt4:num-dot-decimal", sign="-") == -12.0
    assert esef_ixbrl.ixbrl_number("-", fmt="ixt:fixed-zero") == 0.0
    assert esef_ixbrl.ixbrl_number("n/a", fmt="ixt:num-dot-decimal") is None


def test_ixbrl_to_xbrl_json_feeds_extract_annual_facts():
    payload = esef_ixbrl.ixbrl_to_xbrl_json(REPORT, CONCEPTS)
    # Revenue and Equity are not wanted; the instant context is never a duration.
    concepts = {f["dimensions"]["concept"] for f in payload["facts"].values()}
    assert concepts == {
        "ifrs-full:BasicEarningsLossPerShare",
        "ifrs-full:ProfitLossAttributableToOwnersOfParent",
        "ifrs-full:WeightedAverageShares",
    }
    segment = payload["facts"]["f-90"]["dimensions"]
    assert segment["ifrs-full:SegmentsAxis"] == "pernod:AmericasMember"
    years = xe.extract_annual_facts(payload)
    assert years["2026"]["basic_eps"] == 4.78
    assert years["2026"]["currency"] == "EUR"
    assert years["2026"]["profit_attributable"] == 1_203_000_000.0  # segment fact ignored
    assert years["2026"]["basic_shares"] == 251_764_000.0
    assert years["2026"]["period_end"] == "2026-06-30"
    assert years["2025"]["basic_eps"] == 6.47


class AmfHttp:
    def __init__(self, records: list[dict], package: bytes):
        self.records = records
        self.package = package
        self.calls: list[str] = []

    def __call__(self, url: str, *, timeout: int = 30, headers=None) -> bytes:
        self.calls.append(url)
        if url == PACKAGE_URL:
            return self.package
        return json.dumps({"results": self.records}).encode("utf-8")


def _amf_records() -> list[dict]:
    return [
        {
            "informationdeposee_inf_stp_inf": '["300005", "003000"]',
            "informationdeposee_inf_tit_inf": "DOCUMENT D'ENREGISTREMENT UNIVERSEL 2025/2026",
            "informationdeposee_inf_dat_emt": "2026-09-16T09:00:00+00:00",
            "url_de_recuperation": PACKAGE_URL,
            "uin_idt_uin": "FC140645982",
            "identificationsociete_iso_cd_lei": RI_LEI,
        },
        {
            "informationdeposee_inf_stp_inf": "003000",
            "informationdeposee_inf_tit_inf": "Mise à disposition du DEU",
            "informationdeposee_inf_dat_emt": "2026-09-16T09:05:00+00:00",
            "url_de_recuperation": "https://example.test/notice.pdf",
            "uin_idt_uin": "FC1",
        },
    ]


class XbrlOrgHttp:
    """filings.xbrl.org with only the FY2025 filing indexed (already extracted)."""

    def __init__(self, periods: list[str]):
        self.periods = periods
        self.calls: list[str] = []

    def __call__(self, url: str, *, headers=None, timeout=30) -> bytes:
        self.calls.append(url)
        if f"/api/entities/{RI_LEI}/filings" in url:
            data = [
                {
                    "id": f"fxo-{p}",
                    "attributes": {
                        "fxo_id": f"fxo-{p}",
                        "period_end": p,
                        "date_added": f"{p[:4]}-09-23 10:59:49",
                        "country": "FR",
                        "json_url": f"/{RI_LEI}/{p}/ESEF/FR/0/pernod-{p}-fr.json",
                    },
                }
                for p in self.periods
            ]
            return json.dumps({"data": data}).encode("utf-8")
        if f"/api/entities/{RI_LEI}" in url:
            return json.dumps({"data": {"attributes": {"name": "PERNOD RICARD"}}}).encode("utf-8")
        if "2026-06-30" in url:
            return json.dumps(esef_ixbrl.ixbrl_to_xbrl_json(REPORT, CONCEPTS)).encode("utf-8")
        return json.dumps({"facts": {}}).encode("utf-8")


def _ri_sources(tmp_path: Path) -> Path:
    sources = tmp_path / "RI.PA" / "sources"
    sources.mkdir(parents=True)
    (sources / xe.FINANCIALS_FILENAME).write_text(
        json.dumps(
            {
                "ticker": "RI.PA",
                "income_statement": {
                    "2026": {"Total Revenue": 1.0e10, "Net Income": 1.203e9},
                    "2025": {
                        "Total Revenue": 1.1e10,
                        "Net Income": 1.626e9,
                        "Basic EPS": 6.47,
                        "Diluted EPS": 6.45,
                    },
                },
                "balance_sheet": {},
                "cash_flow": {},
            }
        ),
        encoding="utf-8",
    )
    (sources / xe.SOURCE_FILENAME).write_text(
        json.dumps(
            {
                "lei": RI_LEI,
                "entity_name": "PERNOD RICARD",
                "lei_source": "issuer_identifiers",
                "checked_at": (NOW - timedelta(days=3)).isoformat(),
                "status": "ok",
                "filings": [
                    {
                        "fxo_id": "fxo-2025-06-30",
                        "period_end": "2025-06-30",
                        "date_added": "2025-09-23 10:59:49",
                        "json_url": "x",
                        "years": {"2025": {"basic_eps": 6.47, "currency": "EUR", "concepts": {}}},
                        "extract_version": xe.EXTRACT_VERSION,
                    }
                ],
                "annual": {},
            }
        ),
        encoding="utf-8",
    )
    return sources


def test_refresh_fills_from_amf_package_when_filings_xbrl_org_lags(tmp_path: Path):
    sources = _ri_sources(tmp_path)
    amf = AmfHttp(_amf_records(), _package())
    client = xe.XbrlClient(http_get=XbrlOrgHttp(["2025-06-30"]), amf_http_get=amf, sleep_s=0)
    meta = xe.refresh_xbrl_annual_eps(
        ticker="RI.PA", sources_dir=sources, company_name="Pernod Ricard SA", client=client, now=NOW
    )
    assert meta["downloads"] == 1
    assert amf.calls[-1] == PACKAGE_URL
    source = json.loads((sources / xe.SOURCE_FILENAME).read_text(encoding="utf-8"))
    amf_rows = [f for f in source["filings"] if f.get("source") == xe.AMF_PACKAGE_SOURCE]
    assert len(amf_rows) == 1
    assert amf_rows[0]["fxo_id"] == "amf:FC140645982"
    assert amf_rows[0]["period_end"] == "2026-06-30"
    assert source["annual"]["2026"]["basic_eps"] == 4.78
    financials = json.loads((sources / xe.FINANCIALS_FILENAME).read_text(encoding="utf-8"))
    assert financials["income_statement"]["2026"]["Basic EPS"] == pytest.approx(4.78)
    assert financials[xe.FILL_KEY][0]["basis"] == xe.BASIS_TAGGED

    # Next week: still not on filings.xbrl.org; the extract is kept, no re-download.
    package_calls = amf.calls.count(PACKAGE_URL)
    xe.refresh_xbrl_annual_eps(
        ticker="RI.PA",
        sources_dir=sources,
        company_name="Pernod Ricard SA",
        client=client,
        now=NOW + timedelta(days=8),
    )
    assert amf.calls.count(PACKAGE_URL) == package_calls
    source = json.loads((sources / xe.SOURCE_FILENAME).read_text(encoding="utf-8"))
    assert source["annual"]["2026"]["basic_eps"] == 4.78

    # filings.xbrl.org indexes FY2026: its filing replaces the AMF extract.
    client.http_get = XbrlOrgHttp(["2026-06-30", "2025-06-30"])
    xe.refresh_xbrl_annual_eps(
        ticker="RI.PA",
        sources_dir=sources,
        company_name="Pernod Ricard SA",
        client=client,
        now=NOW + timedelta(days=16),
        force=True,
    )
    source = json.loads((sources / xe.SOURCE_FILENAME).read_text(encoding="utf-8"))
    assert not [f for f in source["filings"] if f.get("source") == xe.AMF_PACKAGE_SOURCE]
    assert source["annual"]["2026"]["fxo_id"] == "fxo-2026-06-30"


def test_amf_package_skipped_for_other_lei_and_non_french(tmp_path: Path):
    sources = _ri_sources(tmp_path)
    records = _amf_records()
    records[0]["identificationsociete_iso_cd_lei"] = "969500AAAAAAAAAAAA00"
    amf = AmfHttp(records, _package())
    client = xe.XbrlClient(http_get=XbrlOrgHttp(["2025-06-30"]), amf_http_get=amf, sleep_s=0)
    meta = xe.refresh_xbrl_annual_eps(
        ticker="RI.PA", sources_dir=sources, company_name="Pernod Ricard SA", client=client, now=NOW
    )
    assert PACKAGE_URL not in amf.calls
    assert meta["downloads"] == 0

    other = tmp_path / "SAP.DE" / "sources"
    other.mkdir(parents=True)
    (other / xe.FINANCIALS_FILENAME).write_text(
        (sources / xe.FINANCIALS_FILENAME).read_text(encoding="utf-8"), encoding="utf-8"
    )
    amf.calls.clear()
    xe.refresh_xbrl_annual_eps(
        ticker="SAP.DE",
        sources_dir=other,
        company_name="SAP SE",
        client=xe.XbrlClient(http_get=XbrlOrgHttp([]), amf_http_get=amf, sleep_s=0),
        now=NOW,
        identifier_path=tmp_path / "ids.json",
    )
    assert amf.calls == []


def test_list_amf_esef_packages_keeps_packages_only():
    amf = AmfHttp(_amf_records(), b"")
    rows = esef_ixbrl.list_amf_esef_packages(
        "RI.PA", since=datetime(2025, 1, 1).date(), http_get=amf
    )
    assert [r["url"] for r in rows] == [PACKAGE_URL]
    assert "identificationsociete_iso_code_tkr_iso_cd_tkr%3D%22RI%22" in amf.calls[0]
    assert (
        esef_ixbrl.package_period_end("pernod-2026-06-30-1-fr/reports/pernod-2026-06-30-1-fr.xhtml")
        == "2026-06-30"
    )
