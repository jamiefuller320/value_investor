"""ESEF report packages from the AMF feed, read into xBRL-JSON-shaped facts.

filings.xbrl.org indexes French ESEF annual reports late or not at all (Pernod
Ricard FY2026: filed with the AMF 2026-09-16, not indexed by December). The
AMF / DILA open-data feed (``amf_direct``) carries the report package itself
(``.xbri`` / ``.zip``) under the annual financial report subtypes. This module
finds that package and turns the inline-XBRL facts for a given set of concepts
into the ``{"facts": {id: {"value", "dimensions"}}}`` shape that
``xbrl_annual_eps.extract_annual_facts`` reads.

Only ``ix:nonFraction`` facts are read (numbers); contexts give entity,
duration and explicit dimension members; units give ``iso4217:EUR`` or
``iso4217:EUR/xbrli:shares``.
"""

from __future__ import annotations

import html
import io
import logging
import re
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Callable, Iterable
from datetime import date, timedelta
from typing import Any

from value_investor.research.amf_direct import (
    AMF_RECORDS_URL,
    ANNUAL_REPORT_CODES,
    USER_AGENT,
    amf_issuer_filter,
    parse_records_payload,
    record_subtype_code,
)

logger = logging.getLogger(__name__)

HttpGet = Callable[..., bytes]

SOURCE = "amf_esef_package"
PACKAGE_EXTENSIONS = (".xbri", ".zip")
# Pernod Ricard's FY2026 package is 95 MB (145 MB report); larger is refused.
MAX_PACKAGE_BYTES = 250_000_000
PACKAGE_TIMEOUT_S = 300
LIST_TIMEOUT_S = 40
AMF_LOOKBACK_DAYS = 800

IFRS_NAMESPACE_RE = re.compile(r"xbrl\.ifrs\.org/taxonomy")
_XMLNS_RE = re.compile(r'xmlns:([\w.-]+)="([^"]+)"')
_CONTEXT_RE = re.compile(r"<xbrli:context\b[^>]*\bid=\"([^\"]+)\"[^>]*>(.*?)</xbrli:context>", re.S)
_UNIT_RE = re.compile(r"<xbrli:unit\b[^>]*\bid=\"([^\"]+)\"[^>]*>(.*?)</xbrli:unit>", re.S)
_MEASURE_RE = re.compile(r"<xbrli:measure>\s*([^<\s]+)\s*</xbrli:measure>")
_NUMERATOR_RE = re.compile(r"<xbrli:unitNumerator>(.*?)</xbrli:unitNumerator>", re.S)
_DENOMINATOR_RE = re.compile(r"<xbrli:unitDenominator>(.*?)</xbrli:unitDenominator>", re.S)
_IDENTIFIER_RE = re.compile(r"<xbrli:identifier\b[^>]*>\s*([^<\s]+)\s*</xbrli:identifier>")
_START_RE = re.compile(r"<xbrli:startDate>\s*([\d-]+)\s*</xbrli:startDate>")
_END_RE = re.compile(r"<xbrli:endDate>\s*([\d-]+)\s*</xbrli:endDate>")
_MEMBER_RE = re.compile(
    r"<xbrldi:explicitMember\b[^>]*\bdimension=\"([^\"]+)\"[^>]*>\s*([^<\s]+)\s*</xbrldi:explicitMember>"
)
_TYPED_MEMBER_RE = re.compile(r"<xbrldi:typedMember\b")
_NONFRACTION_RE = re.compile(r"<ix:nonFraction\b([^>]*)>(.*?)</ix:nonFraction>", re.S)
_ATTR_RE = re.compile(r'([\w:.-]+)="([^"]*)"')
_TAG_RE = re.compile(r"<[^>]+>")


def _prefix_map(document: str) -> dict[str, str]:
    """Document prefix → canonical prefix (``ifrs-full`` for any IFRS namespace)."""
    out: dict[str, str] = {}
    for prefix, namespace in _XMLNS_RE.findall(document[:200_000]):
        out[prefix] = "ifrs-full" if IFRS_NAMESPACE_RE.search(namespace) else prefix
    return out


def _canonical(name: str, prefixes: dict[str, str]) -> str:
    if ":" not in name:
        return name
    prefix, local = name.split(":", 1)
    return f"{prefixes.get(prefix, prefix)}:{local}"


def _contexts(document: str, prefixes: dict[str, str]) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for context_id, body in _CONTEXT_RE.findall(document):
        start, end = _START_RE.search(body), _END_RE.search(body)
        if start is None or end is None or _TYPED_MEMBER_RE.search(body):
            continue
        try:
            start_day = date.fromisoformat(start.group(1))
            end_day = date.fromisoformat(end.group(1))
        except ValueError:
            continue
        entity = _IDENTIFIER_RE.search(body)
        # xBRL-JSON convention: midnight-to-midnight, end exclusive.
        dims = {
            "entity": entity.group(1) if entity else "",
            "period": (
                f"{start_day.isoformat()}T00:00:00/"
                f"{(end_day + timedelta(days=1)).isoformat()}T00:00:00"
            ),
        }
        for dimension, member in _MEMBER_RE.findall(body):
            dims[_canonical(dimension, prefixes)] = _canonical(member, prefixes)
        out[context_id] = dims
    return out


def _units(document: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for unit_id, body in _UNIT_RE.findall(document):
        numerator, denominator = _NUMERATOR_RE.search(body), _DENOMINATOR_RE.search(body)
        if numerator and denominator:
            top = _MEASURE_RE.search(numerator.group(1))
            bottom = _MEASURE_RE.search(denominator.group(1))
            if top and bottom:
                out[unit_id] = f"{top.group(1)}/{bottom.group(1)}"
            continue
        measure = _MEASURE_RE.search(body)
        if measure:
            out[unit_id] = measure.group(1)
    return out


def ixbrl_number(text: str, *, fmt: str = "", scale: str = "", sign: str = "") -> float | None:
    """Inline XBRL displayed number → value (``ixt`` comma/dot decimal, scale, sign)."""
    shown = html.unescape(_TAG_RE.sub("", text or ""))
    fmt_name = fmt.rsplit(":", 1)[-1].lower()
    if "zero" in fmt_name or fmt_name in {"fixed-zero", "zerodash"}:
        value = 0.0
    else:
        digits = re.sub(r"[\s\u00a0\u202f']", "", shown)
        if "comma" in fmt_name and "decimal" in fmt_name:
            digits = digits.replace(".", "").replace(",", ".")
        else:
            digits = digits.replace(",", "")
        if not re.fullmatch(r"\d+(?:\.\d+)?", digits):
            return None
        value = float(digits)
    try:
        exponent = int(scale) if scale else 0
    except ValueError:
        return None
    value *= 10**exponent
    return -value if sign == "-" else value


def ixbrl_to_xbrl_json(document: str, concepts: Iterable[str]) -> dict[str, Any]:
    """``{"facts": {...}}`` for the wanted concepts, in xBRL-JSON dimension form."""
    wanted = set(concepts)
    prefixes = _prefix_map(document)
    contexts = _contexts(document, prefixes)
    units = _units(document)
    facts: dict[str, Any] = {}
    for index, (attr_text, inner) in enumerate(_NONFRACTION_RE.findall(document)):
        attrs = dict(_ATTR_RE.findall(attr_text))
        concept = _canonical(attrs.get("name", ""), prefixes)
        if concept not in wanted:
            continue
        context = contexts.get(attrs.get("contextRef", ""))
        unit = units.get(attrs.get("unitRef", ""))
        if context is None or unit is None:
            continue
        if attrs.get("xsi:nil") == "true":
            continue
        value = ixbrl_number(
            inner,
            fmt=attrs.get("format", ""),
            scale=attrs.get("scale", ""),
            sign=attrs.get("sign", ""),
        )
        if value is None:
            continue
        fact_id = attrs.get("id") or f"f{index}"
        facts[fact_id] = {
            "value": value,
            "dimensions": {"concept": concept, "unit": unit, **context},
        }
    return {"facts": facts}


def _package_report(raw: bytes) -> tuple[str, str] | None:
    """(report member name, xhtml text) of the package's ``reports/`` document."""
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as package:
            names = [
                n
                for n in package.namelist()
                if "/reports/" in f"/{n}" and n.lower().endswith((".xhtml", ".html", ".htm"))
            ]
            if not names:
                return None
            name = max(names, key=lambda n: package.getinfo(n).file_size)
            return name, package.read(name).decode("utf-8", "replace")
    except (zipfile.BadZipFile, OSError, KeyError) as exc:
        logger.warning("ESEF package unreadable: %s", exc)
        return None


_PERIOD_IN_NAME_RE = re.compile(r"(20\d{2}-\d{2}-\d{2})")


def package_period_end(member_name: str) -> str | None:
    """``pernod-2026-06-30-1-fr/reports/…`` → ``2026-06-30`` (ESEF naming)."""
    found = _PERIOD_IN_NAME_RE.search(member_name)
    return found.group(1) if found else None


def _http_get(url: str, *, timeout: int, accept: str = "application/json") -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        length = response.headers.get("Content-Length")
        if length and int(length) > MAX_PACKAGE_BYTES:
            raise OSError(f"package too large ({length} bytes)")
        data = response.read(MAX_PACKAGE_BYTES + 1)
    if len(data) > MAX_PACKAGE_BYTES:
        raise OSError("package too large")
    return data


def list_amf_esef_packages(
    ticker: str,
    *,
    identity: dict[str, Any] | None = None,
    since: date,
    http_get: HttpGet | None = None,
) -> list[dict[str, Any]]:
    """AMF annual-report records whose document is an ESEF package, newest first."""
    issuer = amf_issuer_filter(ticker, identity)
    if issuer is None:
        return []
    # Packages are multi-tagged (``["300005", "003000"]``, stored as one string),
    # so an exact ``in`` match misses them; search() matches inside the list.
    codes = " or ".join(
        f'search(informationdeposee_inf_stp_inf,"{c}")' for c in sorted(ANNUAL_REPORT_CODES)
    )
    where = f'{issuer} and informationdeposee_inf_dat_emt>="{since.isoformat()}" and ({codes})'
    query = urllib.parse.urlencode(
        {"where": where, "order_by": "informationdeposee_inf_dat_emt desc", "limit": "50"}
    )
    try:
        payload = (http_get or _http_get)(f"{AMF_RECORDS_URL}?{query}", timeout=LIST_TIMEOUT_S)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        logger.warning("AMF ESEF package query failed for %s: %s", ticker, exc)
        return []
    out: list[dict[str, Any]] = []
    for raw in parse_records_payload(payload):
        url = str(raw.get("url_de_recuperation") or "").strip()
        if not url.lower().endswith(PACKAGE_EXTENSIONS):
            continue
        if (
            record_subtype_code(raw.get("informationdeposee_inf_stp_inf"))
            not in ANNUAL_REPORT_CODES
        ):
            continue
        out.append(
            {
                "uin": str(raw.get("uin_idt_uin") or "").strip() or url,
                "url": url,
                "published_at": str(raw.get("informationdeposee_inf_dat_emt") or ""),
                "lei": str(raw.get("identificationsociete_iso_cd_lei") or "").strip() or None,
                "title": " ".join(str(raw.get("informationdeposee_inf_tit_inf") or "").split()),
            }
        )
    out.sort(key=lambda r: r["published_at"], reverse=True)
    return out


def fetch_package_facts(
    url: str,
    concepts: Iterable[str],
    *,
    http_get: HttpGet | None = None,
) -> dict[str, Any] | None:
    """Download one package; ``{"period_end", "report", "payload"}`` or None."""
    try:
        if http_get is None:
            raw = _http_get(url, timeout=PACKAGE_TIMEOUT_S, accept="*/*")
        else:
            raw = http_get(url, timeout=PACKAGE_TIMEOUT_S)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        logger.warning("AMF ESEF package download failed %s: %s", url, exc)
        return None
    report = _package_report(raw)
    if report is None:
        return None
    name, document = report
    return {
        "period_end": package_period_end(name),
        "report": name,
        "payload": ixbrl_to_xbrl_json(document, concepts),
    }


__all__ = [
    "SOURCE",
    "fetch_package_facts",
    "ixbrl_number",
    "ixbrl_to_xbrl_json",
    "list_amf_esef_packages",
    "package_period_end",
]
