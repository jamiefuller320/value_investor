"""Source hosts that refuse cloud fetches host-wide (HTTP 401/403/451). Observe-only.

Some issuer IR hosts block datacenter IPs outright: every URL, often the home
page too, answers 403 from a GitHub runner or cloud VM while working from a
home connection. Retrying does not help. This registry
(``docs/data/source_host_health.json``) keeps those hosts visible instead of
letting them fail ingest slowly and turn the live-source nightly red.

Writers:

- ``fetch_filing_body`` records each 401/403/451 it sees (``observe_block``).
  An observation alone only makes a host ``suspect``.
- The daily ops-monitor probe (``probe_registry`` via ``check_source_host_health``)
  re-checks every suspect or blocked host: its root plus one allowlisted URL.
  A host is ``blocked`` when that URL is refused and either the root is refused
  or at least ``MIN_BLOCKED_URLS`` distinct URLs were refused. A 2xx on the URL
  clears it; a 404 with a reachable root clears it too (a moved file, not a block).

Readers: ``fetch_filing_body`` and the IR allowlist body fetch return at once
for a blocked host (no retries, row not marked unfetchable), so other configured
sources carry the name; live tests for allowlist URLs on a blocked host skip
with the registry entry as the reason. Runbook: docs/ops/source-host-health.md.
"""

from __future__ import annotations

import os
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from value_investor.storage import read_json, write_json

SCHEMA_VERSION = 1
DEFAULT_PATH = Path("docs/data/source_host_health.json")
ENV_PATH = "FTSE_SOURCE_HOST_HEALTH_PATH"
BLOCK_STATUSES = frozenset({401, 403, 451})
MIN_BLOCKED_URLS = 2
MAX_URLS = 5
PROBE_TIMEOUT_SECONDS = 20
# Shared CDNs serve many issuers from one host and block per issuer path.
_TENANT_HOST_SUFFIXES = ("q4cdn.com",)

STATUS_BLOCKED = "blocked"
STATUS_SUSPECT = "suspect"
STATUS_CLEAR = "clear"

TITLE = "Source hosts blocking cloud fetches"
TITLE_FAILED = "Source host health probe failed"

_ESEF_SUFFIXES = frozenset(
    {"AS", "MI", "PA", "DE", "MC", "BR", "LS", "HE", "ST", "CO", "OL", "VI", "IR", "AT", "WA"}
)

_cache: dict[Path, tuple[float, dict[str, Any]]] = {}


def registry_path(path: Path | None = None) -> Path:
    if path is not None:
        return Path(path)
    override = os.environ.get(ENV_PATH)
    return Path(override) if override else DEFAULT_PATH


def source_key(url: str | None) -> str | None:
    """Registry key: the host, plus the first path segment on shared CDNs."""
    parsed = urllib.parse.urlsplit(str(url or "").strip())
    host = (parsed.hostname or "").lower()
    if not host or parsed.scheme not in {"http", "https"}:
        return None
    if host.endswith(_TENANT_HOST_SUFFIXES):
        segment = next((p for p in parsed.path.split("/") if p), "")
        return f"{host}/{segment}" if segment else host
    return host


def root_url(key: str) -> str:
    return f"https://{key}/"


def _is_root(url: str, key: str) -> bool:
    parsed = urllib.parse.urlsplit(url)
    return f"{(parsed.hostname or '').lower()}{parsed.path}".rstrip("/") == key


def _empty() -> dict[str, Any]:
    return {"schema_version": SCHEMA_VERSION, "hosts": {}}


def load_registry(path: Path | None = None) -> dict[str, Any]:
    target = registry_path(path)
    try:
        mtime = target.stat().st_mtime
    except OSError:
        return _empty()
    cached = _cache.get(target)
    if cached and cached[0] == mtime:
        return cached[1]
    try:
        payload = read_json(target)
    except (OSError, ValueError, TypeError):
        return _empty()
    if not isinstance(payload, dict) or not isinstance(payload.get("hosts"), dict):
        return _empty()
    _cache[target] = (mtime, payload)
    return payload


def save_registry(payload: dict[str, Any], path: Path | None = None) -> Path:
    target = registry_path(path)
    payload["hosts"] = dict(sorted((payload.get("hosts") or {}).items()))
    write_json(target, payload, compact=False)
    _cache.pop(target, None)
    return target


def blocked_entry(url: str | None, *, path: Path | None = None) -> dict[str, Any] | None:
    """The registry entry when ``url``'s host is confirmed blocked, else None."""
    key = source_key(url)
    if not key:
        return None
    entry = (load_registry(path).get("hosts") or {}).get(key)
    if isinstance(entry, dict) and entry.get("status") == STATUS_BLOCKED:
        return {**entry, "key": key}
    return None


def skip_reason(url: str | None, *, path: Path | None = None) -> str | None:
    """One line naming the registry entry, for skips and logs."""
    entry = blocked_entry(url, path=path)
    if entry is None:
        return None
    return (
        f"{entry['key']} is registered blocked in docs/data/{registry_path(path).name} "
        f"(HTTP {entry.get('http_status')} since {str(entry.get('first_seen') or '')[:10]}, "
        f"last checked {str(entry.get('last_checked') or '')[:10]})"
    )


def _record_block(
    entry: dict[str, Any], url: str, key: str, http_status: int, when: str, by: str
) -> None:
    if entry.get("status") in {None, STATUS_CLEAR}:
        entry["first_seen"] = when
        entry["consecutive_blocks"] = 0
        entry.pop("cleared_at", None)
        entry["blocked_urls"] = []
    urls = list(entry.get("blocked_urls") or [])
    if url not in urls:
        urls = (urls + [url])[-MAX_URLS:]
    entry["blocked_urls"] = urls
    entry["http_status"] = int(http_status)
    entry["last_blocked_at"] = when
    if _is_root(url, key):
        entry["root_status"] = int(http_status)
    observed = list(entry.get("observed_by") or [])
    if by not in observed:
        entry["observed_by"] = observed + [by]
    entry.setdefault("status", STATUS_SUSPECT)
    if entry["status"] == STATUS_CLEAR:
        entry["status"] = STATUS_SUSPECT


def observe_block(
    url: str,
    http_status: int,
    *,
    now: datetime | None = None,
    path: Path | None = None,
) -> bool:
    """Record a refused fetch from the ingest path. Returns True when the file changed.

    Never promotes to ``blocked``: one run's refusals may be rate limits, so only
    the daily probe confirms. Writes at most once per URL per day.
    """
    if int(http_status) not in BLOCK_STATUSES:
        return False
    key = source_key(url)
    if not key:
        return False
    moment = (now or datetime.now(UTC)).isoformat()
    payload = load_registry(path)
    hosts = payload.setdefault("hosts", {})
    entry = dict(hosts.get(key) or {})
    seen_today = str(entry.get("last_blocked_at") or "")[:10] == moment[:10]
    if seen_today and url in (entry.get("blocked_urls") or []):
        return False
    _record_block(entry, url, key, int(http_status), moment, "fetch")
    hosts[key] = entry
    try:
        save_registry(payload, path)
    except OSError:
        return False
    return True


def probe_status(url: str, *, timeout: int = PROBE_TIMEOUT_SECONDS) -> int | None:
    """HTTP status for a small ranged GET; None on network error."""
    from value_investor.research.filings import USER_AGENT, user_agent_for_url

    ua = user_agent_for_url(url)
    headers: dict[str, str] = {"User-Agent": ua}
    # Browser-UA hosts may 403 on ranged bot requests; send a normal GET head-equivalent.
    if ua == USER_AGENT:
        headers["Range"] = "bytes=0-2047"
    request = urllib.request.Request(url, headers=headers)
    try:
        from value_investor.research.filings import fetch_shell_blocks_body

        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = int(response.status)
            if status < 400:
                sample = response.read(8192)
                if fetch_shell_blocks_body(sample, url):
                    return 403
            return status
    except urllib.error.HTTPError as exc:
        return int(exc.code)
    except (urllib.error.URLError, TimeoutError, OSError):
        return None


def urls_by_key(allowlist: dict[str, list[str]]) -> dict[str, dict[str, list[str]]]:
    """Allowlist grouped by registry key: ``{key: {"urls": [...], "tickers": [...]}}``."""
    out: dict[str, dict[str, list[str]]] = {}
    for ticker, urls in allowlist.items():
        for url in urls or []:
            key = source_key(url)
            if not key:
                continue
            row = out.setdefault(key, {"urls": [], "tickers": []})
            if url not in row["urls"]:
                row["urls"].append(url)
            if ticker not in row["tickers"]:
                row["tickers"].append(ticker)
    return out


def probe_registry(
    *,
    allowlist: dict[str, list[str]] | None = None,
    fetch_status: Callable[[str], int | None] = probe_status,
    now: datetime | None = None,
    path: Path | None = None,
    seed_urls: Iterable[str] = (),
) -> dict[str, Any]:
    """Re-check every suspect or blocked host (and any ``seed_urls``); write the registry."""
    moment = (now or datetime.now(UTC)).isoformat()
    payload = load_registry(path)
    payload = {**payload, "hosts": {k: dict(v) for k, v in (payload.get("hosts") or {}).items()}}
    hosts = payload["hosts"]
    by_key = urls_by_key(allowlist or {})
    for url in seed_urls:
        key = source_key(url)
        if key and key not in hosts:
            hosts[key] = {"status": STATUS_SUSPECT, "blocked_urls": [url], "first_seen": moment}
    for key, entry in hosts.items():
        if entry.get("status") not in {STATUS_SUSPECT, STATUS_BLOCKED}:
            continue
        candidates = [u for u in entry.get("blocked_urls") or [] if not _is_root(u, key)]
        candidates += [u for u in (by_key.get(key) or {}).get("urls", []) if u not in candidates]
        root = root_url(key)
        root_code = fetch_status(root)
        url = candidates[0] if candidates else root
        url_code = root_code if url == root else fetch_status(url)
        entry["last_checked"] = moment
        entry["probe"] = {"root": root, "root_status": root_code, "url": url, "status": url_code}
        allowlist_tickers = (by_key.get(key) or {}).get("tickers") or []
        if allowlist is not None:
            entry["tickers"] = sorted(allowlist_tickers)
        elif allowlist_tickers:
            entry["tickers"] = sorted(set(entry.get("tickers") or []) | set(allowlist_tickers))
        if url_code is None:
            entry["last_error"] = "network error (no HTTP status)"
            continue
        entry.pop("last_error", None)
        root_ok = root_code is not None and root_code < 400
        if 200 <= url_code < 300 or (url_code == 404 and root_ok):
            entry["status"] = STATUS_CLEAR
            entry["cleared_at"] = moment
            entry["consecutive_blocks"] = 0
            continue
        if url_code not in BLOCK_STATUSES:
            continue
        if root_code in BLOCK_STATUSES:
            _record_block(entry, root, key, int(root_code), moment, "probe")
        _record_block(entry, url, key, int(url_code), moment, "probe")
        refused = {u for u in entry.get("blocked_urls") or [] if not _is_root(u, key)}
        if root_code not in BLOCK_STATUSES and len(refused) < MIN_BLOCKED_URLS:
            # The root cannot confirm (shared CDN roots 404), so a second URL must.
            for other in candidates[1:]:
                code = fetch_status(other)
                if code in BLOCK_STATUSES:
                    _record_block(entry, other, key, int(code), moment, "probe")
                    refused.add(other)
                if code is not None:
                    break
        if root_code in BLOCK_STATUSES or len(refused) >= MIN_BLOCKED_URLS:
            entry["status"] = STATUS_BLOCKED
            entry["consecutive_blocks"] = int(entry.get("consecutive_blocks") or 0) + 1
    payload["schema_version"] = SCHEMA_VERSION
    payload["last_probe_at"] = moment
    save_registry(payload, path)
    return payload


def _alternative(ticker: str) -> str:
    suffix = ticker.rsplit(".", 1)[1].upper() if "." in ticker else ""
    if suffix == "L":
        return "Companies House statutory accounts (companies_house) and RNS via Investegate"
    if suffix in _ESEF_SUFFIXES:
        return (
            "filings.xbrl.org ESEF annual report (annual EPS via the XBRL source, PR #1529) "
            "and the ESEF/OAM filing sources"
        )
    if not suffix:
        return "SEC EDGAR filings"
    if suffix == "AX":
        return "ASX announcements (asx_direct)"
    return "no alternative source configured; add one by hand"


def investment_tiers(data_dir: Path = Path("docs/data")) -> dict[str, str]:
    """Holding / buy-tier label per ticker from the committed decision-input inventories."""

    def _read(name: str) -> dict[str, Any]:
        try:
            payload = read_json(Path(data_dir) / name)
        except (OSError, ValueError, TypeError):
            return {}
        return payload if isinstance(payload, dict) else {}

    tiers: dict[str, str] = {}
    library = _read("library_decision_input_inventory.json")
    for row in library.get("rows") or []:
        if isinstance(row, dict) and str(row.get("signal") or "") in {"buy", "strong_buy"}:
            market = str(row.get("market_id") or "")
            tiers[str(row.get("ticker") or "").upper()] = f"library buy tier ({market})"
    inventory = _read("decision_input_inventory.json")
    for row in inventory.get("rows") or []:
        if isinstance(row, dict) and row.get("in_buy_tier"):
            tiers[str(row.get("ticker") or "").upper()] = "FTSE buy tier"
    book = _read("strategy_book_observe.json")
    for ep in book.get("episodes") or []:
        if (
            isinstance(ep, dict)
            and ep.get("column") == "primary"
            and str(ep.get("status") or "") == "open"
            and not ep.get("exit_session")
            and ep.get("fill_session")
        ):
            tiers[str(ep.get("ticker") or "").upper()] = "strategy-book holding"
    for ticker in [
        *(inventory.get("holdings") or []),
        *(inventory.get("strategy_book_holdings") or []),
    ]:
        tiers[str(ticker).upper()] = "holding"
    tiers.pop("", None)
    return tiers


def _days(raw: Any, moment: datetime) -> int:
    try:
        when = datetime.fromisoformat(str(raw or "").replace("Z", "+00:00"))
    except ValueError:
        return 0
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0, (moment - when).days)


def ops_findings(
    registry: dict[str, Any],
    *,
    allowlist: dict[str, list[str]] | None = None,
    tiers: dict[str, str] | None = None,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """One warn listing blocked hosts, affected tickers and alternatives. Never auto-fixable."""
    moment = now or datetime.now(UTC)
    tiers = tiers or {}
    by_key = urls_by_key(allowlist or {})
    lines: list[str] = []
    used: dict[str, str] = {}
    for key, entry in sorted((registry.get("hosts") or {}).items()):
        if entry.get("status") != STATUS_BLOCKED:
            continue
        from_allowlist = (by_key.get(key) or {}).get("tickers") or []
        if allowlist is not None:
            tickers = sorted(from_allowlist)
        else:
            tickers = sorted(set(entry.get("tickers") or []) | set(from_allowlist))
        labelled = []
        for ticker in tickers:
            tier = tiers.get(ticker.upper())
            if tier:
                used[ticker] = f"{ticker} ({tier}; alternative: {_alternative(ticker)})"
                labelled.append(f"{ticker} [{tier}]")
            else:
                labelled.append(ticker)
        lines.append(
            f"{key}: HTTP {entry.get('http_status')} for "
            f"{_days(entry.get('first_seen'), moment)} days "
            f"({entry.get('consecutive_blocks') or 0} probe(s) in a row); tickers: "
            f"{', '.join(labelled) or 'none on the allowlist'}"
        )
    if not lines:
        return []
    lead = (
        f"Investment-used names affected: {'; '.join(used.values())}. "
        if used
        else "No holding or buy-tier name is affected. "
    )
    summary = (
        lead
        + f"{len(lines)} host(s) refuse cloud fetches host-wide: "
        + " | ".join(lines)
        + ". Ingest skips them without retries and live tests skip with the registry "
        "reason; the daily probe clears an entry when the host answers 200. "
        "See docs/ops/source-host-health.md."
    )
    return [
        {
            "severity": "warn",
            "category": "ingest",
            "title": TITLE,
            "summary": summary,
            "auto_fixable": False,
        }
    ]
