"""Daily IR allowlist reachability probe (replaces gating live_network CI fetches).

Classifies fetch failures, surfaces them via ops-monitor, and applies safe heals:
known canonical URL swaps and validated alternate hosts (original URLs kept).
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import Any, Callable

from value_investor.storage import read_json, write_json

DEFAULT_STORE_PATH = Path("docs/data/source_allowlist_reachability.json")
TITLE = "IR allowlist sources unreachable"
TITLE_FAILED = "IR allowlist source probe failed"
SCHEMA_VERSION = 1

# Nine sti live ``has_fetchable_ir`` regressions from CI nightly shard 1 (2026-12-26).
SGX_STI_LIVE_PROBE_TICKERS: frozenset[str] = frozenset(
    {
        "J36.SI",
        "BS6.SI",
        "Y92.SI",
        "N2IU.SI",
        "ME8U.SI",
        "U14.SI",
        "C6L.SI",
        "G13.SI",
        "5E2.SI",
    }
)

BLOCKED_HOST_EXAMPLE_TICKERS: frozenset[str] = frozenset({"ASY.L", "PEBB.L"})


class FailureClass(str, Enum):
    TRANSPORT = "transport"
    URL_GONE = "url_gone"
    HOST_BLOCK = "host_block"
    VALIDATION = "validation"
    PUBLISHER_REJECT = "publisher_reject"
    UNKNOWN = "unknown"


@dataclass
class ProbeRow:
    ticker: str
    url: str
    ok: bool
    failure_class: FailureClass | None = None
    detail: str = ""
    host: str = ""
    period: str = ""
    healable: bool = False
    heal_action: str | None = None
    alternate_url: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ticker": self.ticker,
            "url": self.url,
            "ok": self.ok,
            "failure_class": (self.failure_class.value if self.failure_class else None),
            "detail": self.detail,
            "host": self.host,
            "period": self.period,
            "healable": self.healable,
            "heal_action": self.heal_action,
            "alternate_url": self.alternate_url,
        }


@dataclass
class ProbeReport:
    probed_at: str
    rows: list[ProbeRow] = field(default_factory=list)
    heals_applied: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "probed_at": self.probed_at,
            "rows": [r.to_dict() for r in self.rows],
            "heals_applied": self.heals_applied,
            "unreachable_hosts": sorted({r.host for r in self.rows if not r.ok and r.host}),
            "unreachable_tickers": sorted({r.ticker for r in self.rows if not r.ok}),
        }


def _host(url: str) -> str:
    return (urllib.parse.urlsplit(str(url or "").strip()).hostname or "").lower()


def classify_http_status(code: int | None) -> FailureClass:
    if code is None:
        return FailureClass.TRANSPORT
    if code in {401, 403, 451}:
        return FailureClass.HOST_BLOCK
    if code in {404, 410}:
        return FailureClass.URL_GONE
    if code >= 400:
        return FailureClass.UNKNOWN
    return FailureClass.UNKNOWN


def classify_live_fetch_failure(
    *,
    url: str,
    ok: bool,
    reason: str,
    http_code: int | None = None,
) -> FailureClass | None:
    if ok:
        return None
    from value_investor.research.filings import _is_non_filing_publisher_url

    if _is_non_filing_publisher_url(url):
        return FailureClass.PUBLISHER_REJECT
    if http_code is not None:
        return classify_http_status(http_code)
    lower = (reason or "").lower()
    if "http 404" in lower or "http 410" in lower:
        return FailureClass.URL_GONE
    if "http 403" in lower or "http 401" in lower or "http 451" in lower:
        return FailureClass.HOST_BLOCK
    if any(token in lower for token in ("timeout", "urlerror", "ssl", "connection")):
        return FailureClass.TRANSPORT
    if "body too short" in lower or "validation" in lower or "title_mismatch" in lower:
        return FailureClass.VALIDATION
    return FailureClass.UNKNOWN


def discover_live_ir_probe_tickers(*, tests_path: Path | None = None) -> frozenset[str]:
    """Tickers exercised by ``test_*_has_fetchable_ir`` in test_research_filings."""
    path = tests_path or Path("tests/test_research_filings.py")
    if not path.exists():
        return frozenset()
    text = path.read_text(encoding="utf-8")
    tickers: set[str] = set()
    for match in re.finditer(
        r"def (test_\w+_has_fetchable_ir\w*)\([^)]*\):(.*?)(?=\ndef test_|\Z)",
        text,
        flags=re.DOTALL,
    ):
        body = match.group(2)
        for ticker_match in re.finditer(
            r'fetch_filings_ir_allowlist\(\s*"([A-Z0-9.]+)"', body
        ):
            tickers.add(ticker_match.group(1).upper())
    return frozenset(tickers)


def default_probe_tickers() -> frozenset[str]:
    discovered = discover_live_ir_probe_tickers()
    return discovered | SGX_STI_LIVE_PROBE_TICKERS | BLOCKED_HOST_EXAMPLE_TICKERS


def _library_filings_index_path(ticker: str, library_root: Path) -> Path | None:
    from value_investor.research.filings import resolve_filings_regime

    market = "sti" if ticker.endswith(".SI") else None
    if market is None:
        return None
    regime = resolve_filings_regime(market, ticker)
    if regime != "asia_filings":
        return None
    rel = (
        Path("markets")
        / market
        / "screen"
        / "research"
        / ticker
        / "sources"
        / "filings"
        / "filings_index.json"
    )
    path = library_root / rel
    return path if path.exists() else None


def alternate_candidates_for_row(
    *,
    ticker: str,
    url: str,
    period: str,
    blocked_hosts: frozenset[str],
    library_root: Path | None = None,
) -> list[str]:
    """Other fetchable-looking URLs for the same ticker and period on non-blocked hosts."""
    from value_investor.hunter_url_monitor import canonical_replacement_url
    from value_investor.research.filings import (
        _BUILTIN_IR_URLS,
        _is_non_filing_publisher_url,
        _ir_allowlist_period_from_url,
        load_ir_url_allowlist,
    )

    out: list[str] = []
    seen: set[str] = set()

    def add(candidate: str | None) -> None:
        cleaned = str(candidate or "").strip()
        if not cleaned or cleaned == url or cleaned in seen:
            return
        if _is_non_filing_publisher_url(cleaned):
            return
        host = _host(cleaned)
        if host in blocked_hosts:
            return
        if period and _ir_allowlist_period_from_url(cleaned) != period:
            return
        seen.add(cleaned)
        out.append(cleaned)

    replacement = canonical_replacement_url(url, ticker=ticker)
    add(replacement)
    add(sgx_mirror_candidate(url))

    for allow_url in load_ir_url_allowlist().get(ticker.upper()) or []:
        add(allow_url)
    for allow_url in _BUILTIN_IR_URLS.get(ticker.upper()) or []:
        add(allow_url)

    if library_root is not None:
        index_path = _library_filings_index_path(ticker, library_root)
        if index_path is not None:
            try:
                payload = json.loads(index_path.read_text(encoding="utf-8"))
            except (OSError, ValueError, TypeError):
                payload = {}
            for row in payload.get("filings") or []:
                if not isinstance(row, dict):
                    continue
                cand = str(row.get("url") or "").strip()
                if not cand.lower().endswith(".pdf") and "pdf" not in cand.lower():
                    continue
                row_period = str(row.get("period") or _ir_allowlist_period_from_url(cand))
                if period and row_period != period:
                    continue
                add(cand)
    return out


def sgx_mirror_candidate(url: str) -> str | None:
    """Best-effort non-sgx host mirror (listedcompany shares announcement paths)."""
    cleaned = str(url or "").strip()
    if "links.sgx.com" not in cleaned:
        return None
    if "/corporate-announcements/" in cleaned:
        return cleaned.replace("links.sgx.com", "www.listedcompany.com", 1)
    return None


def probe_ticker_urls(
    ticker: str,
    *,
    live_fetch: Callable[[list[str], str], tuple[bool, str]] | None = None,
    blocked_hosts: frozenset[str] | None = None,
    library_root: Path | None = None,
) -> list[ProbeRow]:
    from value_investor.hunter_auto_merge import live_fetch_hunter_urls
    from value_investor.research.filings import fetch_filings_ir_allowlist, _ir_allowlist_period_from_url

    fetch = live_fetch or live_fetch_hunter_urls
    blocked = blocked_hosts or frozenset()
    rows: list[ProbeRow] = []
    allowlist_rows = fetch_filings_ir_allowlist(ticker)
    if not allowlist_rows:
        return rows
    for entry in allowlist_rows:
        url = str(entry.get("url") or "").strip()
        period = str(entry.get("period") or _ir_allowlist_period_from_url(url))
        host = _host(url)
        ok, reason = fetch([url], ticker)
        failure = classify_live_fetch_failure(url=url, ok=ok, reason=reason)
        probe = ProbeRow(
            ticker=ticker,
            url=url,
            ok=ok,
            failure_class=failure,
            detail=reason if not ok else "",
            host=host,
            period=period,
        )
        if failure in {FailureClass.TRANSPORT}:
            rows.append(probe)
            continue
        if not ok and failure in {
            FailureClass.URL_GONE,
            FailureClass.HOST_BLOCK,
            FailureClass.VALIDATION,
        }:
            for alt in alternate_candidates_for_row(
                ticker=ticker,
                url=url,
                period=period,
                blocked_hosts=blocked | {host},
                library_root=library_root,
            ):
                alt_ok, alt_reason = fetch([alt], ticker)
                if alt_ok:
                    probe.healable = True
                    probe.heal_action = "promote_alternate"
                    probe.alternate_url = alt
                    probe.detail = f"{reason}; validated alternate {alt} ({alt_reason})"
                    break
                from value_investor.hunter_url_monitor import canonical_replacement_url

                if canonical_replacement_url(url, ticker=ticker) == alt:
                    probe.healable = True
                    probe.heal_action = "canonical_map"
                    probe.alternate_url = alt
        rows.append(probe)
    return rows


def run_probe(
    *,
    tickers: frozenset[str] | None = None,
    library_root: Path | None = None,
    blocked_hosts: frozenset[str] | None = None,
    live_fetch: Callable[[list[str], str], tuple[bool, str]] | None = None,
    now: datetime | None = None,
) -> ProbeReport:
    moment = (now or datetime.now(UTC)).isoformat()
    targets = tickers or default_probe_tickers()
    if blocked_hosts is None:
        from value_investor.research import source_host_health as shh

        blocked_hosts = frozenset(
            key.split("/")[0]
            for key, entry in (shh.load_registry().get("hosts") or {}).items()
            if isinstance(entry, dict) and entry.get("status") == shh.STATUS_BLOCKED
        )
    report = ProbeReport(probed_at=moment)
    for ticker in sorted(targets):
        report.rows.extend(
            probe_ticker_urls(
                ticker,
                live_fetch=live_fetch,
                blocked_hosts=blocked_hosts,
                library_root=library_root,
            )
        )
    return report


def ops_finding_summary(report: ProbeReport) -> tuple[str, bool]:
    """Summary text and whether any healable failures remain."""
    bad = [r for r in report.rows if not r.ok and r.failure_class != FailureClass.TRANSPORT]
    if not bad:
        return "", False
    healable = [r for r in bad if r.healable and r.alternate_url]
    by_host: dict[str, list[str]] = {}
    for row in bad:
        by_host.setdefault(row.host or "unknown", []).append(row.ticker)
    host_lines = [
        f"{host}: {', '.join(sorted(set(tickers)))}"
        for host, tickers in sorted(by_host.items())
    ]
    class_counts: dict[str, int] = {}
    for row in bad:
        key = row.failure_class.value if row.failure_class else "unknown"
        class_counts[key] = class_counts.get(key, 0) + 1
    class_line = ", ".join(f"{k}={v}" for k, v in sorted(class_counts.items()))
    swaps = [
        f"{r.ticker} {r.url} → {r.alternate_url} ({r.heal_action})"
        for r in healable[:8]
    ]
    summary = (
        f"classes: {class_line}. Hosts/tickers: {'; '.join(host_lines[:12])}"
        + (f" pending heals ({len(healable)}): " + "; ".join(swaps) if swaps else "")
    )
    return summary[:1200], bool(healable)


def write_probe_store(report: ProbeReport, path: Path | None = None) -> Path:
    target = Path(path) if path is not None else DEFAULT_STORE_PATH
    payload = report.to_dict()
    write_json(target, payload, compact=False)
    return target


def promote_ir_allowlist_alternate(
    *,
    ticker: str,
    alternate_url: str,
    filings_path: Path,
    apply: bool = True,
) -> dict[str, Any]:
    """Append a validated alternate URL to the builtin allowlist (primary URLs kept)."""
    from value_investor.hunter_auto_merge import default_filings_path

    filings_path = Path(filings_path) if filings_path else default_filings_path()
    ticker = ticker.upper().strip()
    alternate_url = str(alternate_url or "").strip()
    if not ticker or not alternate_url:
        return {"applied": False, "reason": "missing_ticker_or_url"}
    if not filings_path.exists():
        return {"applied": False, "reason": "filings_missing"}
    text = filings_path.read_text(encoding="utf-8")
    marker = f'"{ticker}": ['
    idx = text.find(marker)
    if idx < 0:
        return {"applied": False, "reason": "ticker_not_in_builtin_allowlist"}
    if f'"{alternate_url}"' in text:
        return {"applied": False, "reason": "alternate_already_present"}
    close_idx = text.find("]", idx)
    if close_idx < 0:
        return {"applied": False, "reason": "malformed_allowlist"}
    insert = f'\n        "{alternate_url}",'
    new_text = text[:close_idx] + insert + text[close_idx:]
    if not apply:
        return {"applied": True, "dry_run": True, "ticker": ticker, "alternate_url": alternate_url}
    filings_path.write_text(new_text, encoding="utf-8")
    return {"applied": True, "ticker": ticker, "alternate_url": alternate_url}


def apply_pending_heals(
    report: ProbeReport,
    *,
    filings_path: Path | None = None,
    apply: bool = True,
) -> list[dict[str, Any]]:
    from value_investor.hunter_auto_merge import default_filings_path
    from value_investor.hunter_url_monitor import apply_known_canonical_allowlist_repair

    filings_path = filings_path or default_filings_path()
    applied: list[dict[str, Any]] = []
    for row in report.rows:
        if not row.healable or not row.alternate_url:
            continue
        if row.heal_action == "canonical_map":
            result = apply_known_canonical_allowlist_repair(
                ticker=row.ticker,
                old_url=row.url,
                new_url=row.alternate_url,
                filings_path=filings_path,
                apply=apply,
            )
            if result.get("applied"):
                applied.append({**result, "heal_action": row.heal_action, "probe_url": row.url})
        elif row.heal_action == "promote_alternate":
            result = promote_ir_allowlist_alternate(
                ticker=row.ticker,
                alternate_url=row.alternate_url,
                filings_path=filings_path,
                apply=apply,
            )
            if result.get("applied"):
                applied.append({**result, "heal_action": row.heal_action, "probe_url": row.url})
    report.heals_applied = applied
    return applied


def check_source_allowlist_reachability(
    *,
    library_root: Path | None = None,
    store_path: Path | None = None,
    live_fetch: Callable[[list[str], str], tuple[bool, str]] | None = None,
    now: datetime | None = None,
    apply_heals: bool = False,
) -> tuple[list[dict[str, Any]], ProbeReport]:
    """Run probe, optionally apply heals, return ops finding dicts + report."""
    from value_investor.ops_finding_lanes import LANE_OPS_WARNING

    try:
        report = run_probe(library_root=library_root, live_fetch=live_fetch, now=now)
        if apply_heals:
            apply_pending_heals(report, apply=True)
        write_probe_store(report, store_path)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return (
            [
                {
                    "severity": "warn",
                    "category": "ingest",
                    "title": TITLE_FAILED,
                    "summary": str(exc)[:500],
                    "auto_fixable": False,
                    "lane": LANE_OPS_WARNING,
                }
            ],
            ProbeReport(probed_at=(now or datetime.now(UTC)).isoformat()),
        )

    summary, has_heals = ops_finding_summary(report)
    bad = [r for r in report.rows if not r.ok and r.failure_class != FailureClass.TRANSPORT]
    if not bad:
        return [], report

    findings: list[dict[str, Any]] = [
        {
            "severity": "warn",
            "category": "ingest",
            "title": TITLE,
            "summary": summary,
            "auto_fixable": has_heals,
            "lane": LANE_OPS_WARNING,
        }
    ]
    if report.heals_applied:
        heal_line = "; ".join(
            f"{h.get('ticker')}: {h.get('probe_url')} → "
            f"{h.get('new_url') or h.get('alternate_url')} ({h.get('heal_action')})"
            for h in report.heals_applied[:10]
        )
        findings.append(
            {
                "severity": "info",
                "category": "ingest",
                "title": "IR allowlist source heals applied",
                "summary": heal_line[:1200],
                "auto_fixable": False,
                "lane": LANE_OPS_WARNING,
            }
        )
    return findings, report


def load_probe_store(path: Path | None = None) -> dict[str, Any]:
    target = Path(path) if path is not None else DEFAULT_STORE_PATH
    try:
        return read_json(target)
    except (OSError, ValueError, TypeError):
        return {}


def report_from_store(payload: dict[str, Any]) -> ProbeReport:
    report = ProbeReport(probed_at=str(payload.get("probed_at") or ""))
    for raw in payload.get("rows") or []:
        if not isinstance(raw, dict):
            continue
        fc = raw.get("failure_class")
        report.rows.append(
            ProbeRow(
                ticker=str(raw.get("ticker") or ""),
                url=str(raw.get("url") or ""),
                ok=bool(raw.get("ok")),
                failure_class=FailureClass(fc) if fc else None,
                detail=str(raw.get("detail") or ""),
                host=str(raw.get("host") or ""),
                period=str(raw.get("period") or ""),
                healable=bool(raw.get("healable")),
                heal_action=raw.get("heal_action"),
                alternate_url=raw.get("alternate_url"),
            )
        )
    for raw in payload.get("heals_applied") or []:
        if isinstance(raw, dict):
            report.heals_applied.append(raw)
    return report


__all__ = [
    "BLOCKED_HOST_EXAMPLE_TICKERS",
    "DEFAULT_STORE_PATH",
    "FailureClass",
    "ProbeReport",
    "ProbeRow",
    "SGX_STI_LIVE_PROBE_TICKERS",
    "TITLE",
    "TITLE_FAILED",
    "alternate_candidates_for_row",
    "apply_pending_heals",
    "check_source_allowlist_reachability",
    "classify_live_fetch_failure",
    "default_probe_tickers",
    "discover_live_ir_probe_tickers",
    "ops_finding_summary",
    "promote_ir_allowlist_alternate",
    "probe_ticker_urls",
    "run_probe",
    "sgx_mirror_candidate",
    "write_probe_store",
]