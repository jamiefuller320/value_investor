"""Daily IR allowlist reachability probe (replaces gating live_network CI fetches).

Surfaces failures via ops-monitor. Validated heals queue ``hunter_url_repair`` tasks;
filings.py is not edited on the ops-monitor runner.
"""

from __future__ import annotations

import json
import multiprocessing as mp
import threading
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any

from value_investor.storage import read_json, write_json

DEFAULT_STORE_PATH = Path("docs/data/source_allowlist_reachability.json")
TITLE = "IR allowlist sources unreachable"
TITLE_FAILED = "IR allowlist source probe failed"
TITLE_REPAIRS_QUEUED = "IR allowlist source repairs queued"
SCHEMA_VERSION = 2
TRANSPORT_STREAK_WARN_DAYS = 3
DEFAULT_MAX_PROBE_REQUESTS = 120
DEFAULT_MAX_PROBE_SECONDS = 900.0
DEFAULT_PER_FETCH_TIMEOUT_SECONDS = 120.0
PROBE_RUN_MAX_FETCH_TIMEOUTS = 2
_CHILD_JOIN_GRACE_SECONDS = 5.0
_TEST_BLOCK_HUNTER_LIVE_FETCH_ENV = "FTSE_TEST_BLOCK_HUNTER_LIVE_FETCH"


class LiveFetchBlockedError(RuntimeError):
    """Offline guard: ``live_fetch_hunter_urls`` without ``live_network`` or an explicit mock."""


class FailureClass(StrEnum):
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
    transport_streak_days: int = 0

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
            "transport_streak_days": self.transport_streak_days,
        }


@dataclass
class ProbeReport:
    probed_at: str
    rows: list[ProbeRow] = field(default_factory=list)
    repairs_queued: list[dict[str, Any]] = field(default_factory=list)
    rotation_cursor: int = 0
    transport_streaks: dict[str, dict[str, Any]] = field(default_factory=dict)
    probe_budget: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        bad = [r for r in self.rows if not r.ok and r.failure_class != FailureClass.TRANSPORT]
        chronic_transport = [
            r
            for r in self.rows
            if r.failure_class == FailureClass.TRANSPORT
            and r.transport_streak_days >= TRANSPORT_STREAK_WARN_DAYS
        ]
        return {
            "schema_version": SCHEMA_VERSION,
            "probed_at": self.probed_at,
            "rows": [r.to_dict() for r in self.rows],
            "repairs_queued": self.repairs_queued,
            "rotation_cursor": self.rotation_cursor,
            "transport_streaks": self.transport_streaks,
            "probe_budget": self.probe_budget,
            "unreachable_hosts": sorted({r.host for r in bad if r.host}),
            "unreachable_tickers": sorted({r.ticker for r in bad}),
            "chronic_transport_urls": [r.to_dict() for r in chronic_transport],
        }


def _host(url: str) -> str:
    return (urllib.parse.urlsplit(str(url or "").strip()).hostname or "").lower()


def _streak_key(ticker: str, url: str) -> str:
    return f"{ticker.upper()}|{url}"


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


def _import_path_for_callable(fn: Callable[..., Any]) -> tuple[str, str] | None:
    """Return ``(module, name)`` when ``fn`` is spawn-picklable via import."""
    module = getattr(fn, "__module__", "") or ""
    qualname = getattr(fn, "__qualname__", "") or ""
    name = getattr(fn, "__name__", "") or ""
    if (
        not module
        or not name
        or module == "__main__"
        or "<locals>" in qualname
        or "<lambda>" in qualname
    ):
        return None
    return module, name


def _child_live_fetch_worker(
    result_queue: mp.Queue,
    module_name: str,
    function_name: str,
    urls: list[str],
    ticker: str,
) -> None:
    import os

    try:
        if os.environ.get(_TEST_BLOCK_HUNTER_LIVE_FETCH_ENV) == "1" and (
            module_name,
            function_name,
        ) == ("value_investor.hunter_auto_merge", "live_fetch_hunter_urls"):
            result_queue.put(
                (
                    "blocked",
                    "live_fetch_hunter_urls ran without @pytest.mark.live_network or an explicit "
                    "live_fetch mock (see source_allowlist_reachability / ops_monitor tests)",
                )
            )
            return
        import importlib

        fn = getattr(importlib.import_module(module_name), function_name)
        result_queue.put(("ok", fn(urls, ticker=ticker)))
    except Exception as exc:  # noqa: BLE001
        result_queue.put(("err", str(exc)))


def _bounded_live_fetch_daemon_thread(
    live_fetch: Callable[..., tuple[bool, str]],
    urls: list[str],
    *,
    ticker: str,
    limit: float,
) -> tuple[bool, str]:
    """Fallback when ``live_fetch`` is not importable (tests only); thread is daemon."""
    box: list[tuple[bool, str] | BaseException] = []

    def _run() -> None:
        try:
            box.append(live_fetch(urls, ticker=ticker))
        except BaseException as exc:  # noqa: BLE001
            box.append(exc)

    thread = threading.Thread(target=_run, name="ir-probe-fetch", daemon=True)
    thread.start()
    thread.join(timeout=limit)
    if thread.is_alive():
        return False, f"probe fetch timeout after {limit:.1f}s"
    if not box:
        return False, "probe fetch error: worker returned no result"
    outcome = box[0]
    if isinstance(outcome, LiveFetchBlockedError):
        raise outcome
    if isinstance(outcome, BaseException):
        return False, f"probe fetch error: {outcome}"
    return outcome


def _bounded_live_fetch_process(
    module_name: str,
    function_name: str,
    urls: list[str],
    *,
    ticker: str,
    limit: float,
) -> tuple[bool, str]:
    ctx = mp.get_context("spawn")
    result_queue: mp.Queue = ctx.Queue()
    proc = ctx.Process(
        target=_child_live_fetch_worker,
        args=(result_queue, module_name, function_name, urls, ticker),
        name="ir-probe-fetch",
    )
    proc.start()
    proc.join(timeout=limit)
    if proc.is_alive():
        proc.terminate()
        proc.join(timeout=_CHILD_JOIN_GRACE_SECONDS)
        if proc.is_alive():
            proc.kill()
            proc.join()
        return False, f"probe fetch timeout after {limit:.1f}s"
    try:
        kind, payload = result_queue.get_nowait()
    except Exception:  # noqa: BLE001
        exit_code = proc.exitcode
        return False, f"probe fetch error: child exited without result (code={exit_code})"
    if kind == "blocked":
        raise LiveFetchBlockedError(str(payload))
    if kind == "err":
        return False, f"probe fetch error: {payload}"
    return payload


def bounded_live_fetch(
    live_fetch: Callable[..., tuple[bool, str]],
    urls: list[str],
    *,
    ticker: str,
    timeout_seconds: float,
) -> tuple[bool, str]:
    """Run ``live_fetch`` with a hard wall-clock cap; kills stalled work in a child process."""
    import os

    if timeout_seconds <= 0:
        return False, "probe fetch timed out (no budget remaining)"
    limit = max(0.1, float(timeout_seconds))
    import_path = _import_path_for_callable(live_fetch)
    if import_path is None:
        return _bounded_live_fetch_daemon_thread(live_fetch, urls, ticker=ticker, limit=limit)
    module_name, function_name = import_path
    if os.environ.get("PYTEST_CURRENT_TEST") and (
        module_name,
        function_name,
    ) == ("value_investor.hunter_auto_merge", "live_fetch_hunter_urls"):
        return _bounded_live_fetch_daemon_thread(live_fetch, urls, ticker=ticker, limit=limit)
    return _bounded_live_fetch_process(module_name, function_name, urls, ticker=ticker, limit=limit)


def _is_probe_fetch_timeout(reason: str) -> bool:
    return "probe fetch timeout" in (reason or "").lower()


def _skipped_probe_row(
    ticker: str,
    url: str,
    *,
    period: str,
    detail: str,
) -> ProbeRow:
    return ProbeRow(
        ticker=ticker,
        url=url,
        ok=False,
        failure_class=FailureClass.TRANSPORT,
        detail=detail,
        host=_host(url),
        period=period,
    )


def _signal_day_tickers_from_memo_log(memo_log_path: Path, *, lookback_days: int = 14) -> list[str]:
    if not memo_log_path.exists():
        return []
    cutoff = (datetime.now(UTC) - timedelta(days=lookback_days)).date()
    out: list[str] = []
    seen: set[str] = set()
    try:
        lines = memo_log_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for line in reversed(lines[-4000:]):
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if str(row.get("kind") or "") != "signal_day":
            continue
        session = str(row.get("session") or row.get("signal_session") or "")[:10]
        try:
            day = date.fromisoformat(session)
        except ValueError:
            continue
        if day < cutoff:
            break
        ticker = str(row.get("ticker") or "").strip().upper()
        if ticker and ticker not in seen:
            seen.add(ticker)
            out.append(ticker)
    return out


def _library_buy_tier_tickers(store_path: Path) -> list[str]:
    if not store_path.exists():
        return []
    try:
        payload = read_json(store_path)
    except (OSError, ValueError, TypeError):
        return []
    rows = payload.get("rows") or []
    out: list[str] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        ticker = str(row.get("ticker") or "").strip().upper()
        if ticker and ticker not in seen:
            seen.add(ticker)
            out.append(ticker)
    return out


def _ftse_buy_tier_tickers(latest_path: Path) -> list[str]:
    from value_investor.paper_fund import BUY_SIGNALS

    if not latest_path.exists():
        return []
    try:
        payload = read_json(latest_path)
    except (OSError, ValueError, TypeError):
        return []
    out: list[str] = []
    for row in payload.get("reports") or []:
        if not isinstance(row, dict):
            continue
        if str(row.get("signal") or "") not in BUY_SIGNALS:
            continue
        ticker = str(row.get("ticker") or "").strip().upper()
        if ticker:
            out.append(ticker)
    return out


def priority_probe_tickers(
    *,
    data_dir: Path | None = None,
    repo_root: Path | None = None,
) -> list[str]:
    """Strategy holdings ∪ signal-day ∪ feeder buy-tier (allowlist names only)."""
    from value_investor.decision_input_inventory import (
        load_paper_holdings,
        load_strategy_book_open_tickers,
    )
    from value_investor.research.filings import fetch_filings_ir_allowlist
    from value_investor.strategy_book_memo_job import open_primary_holdings
    from value_investor.strategy_book_signals import repo_paths

    root = Path(repo_root) if repo_root is not None else Path(".")
    data = Path(data_dir) if data_dir is not None else Path("docs/data")
    paths = repo_paths(root)
    ordered: list[str] = []
    seen: set[str] = set()

    def add(ticker: str) -> None:
        token = str(ticker or "").strip().upper()
        if not token or token in seen:
            return
        if not fetch_filings_ir_allowlist(token):
            return
        seen.add(token)
        ordered.append(token)

    for _market, ticker in sorted(open_primary_holdings(paths)):
        add(ticker)
    for ticker in _signal_day_tickers_from_memo_log(paths.memo_log):
        add(ticker)
    for ticker in load_strategy_book_open_tickers(data / "strategy_book_observe.json"):
        add(ticker)
    for ticker in load_paper_holdings():
        add(ticker)
    for ticker in _library_buy_tier_tickers(data / "library_decision_input_inventory.json"):
        add(ticker)
    for ticker in _ftse_buy_tier_tickers(data / "latest.json"):
        add(ticker)
    return ordered


def rotating_allowlist_tickers(
    *,
    priority: list[str],
    cursor: int,
    limit: int,
) -> tuple[list[str], int]:
    """Bounded rotating slice of remaining allowlist tickers."""
    from value_investor.research.filings import load_ir_url_allowlist

    allowlist = load_ir_url_allowlist()
    priority_set = set(priority)
    rest = sorted(t for t in allowlist if t not in priority_set and allowlist.get(t))
    if not rest:
        return [], cursor
    start = cursor % len(rest)
    picked: list[str] = []
    idx = start
    while len(picked) < limit and len(picked) < len(rest):
        picked.append(rest[idx % len(rest)])
        idx += 1
    next_cursor = (start + len(picked)) % len(rest) if rest else 0
    return picked, next_cursor


def build_probe_ticker_order(
    *,
    data_dir: Path | None = None,
    repo_root: Path | None = None,
    store_payload: dict[str, Any] | None = None,
    rotate_limit: int = 40,
) -> tuple[list[str], int]:
    priority = priority_probe_tickers(data_dir=data_dir, repo_root=repo_root)
    cursor = int((store_payload or {}).get("rotation_cursor") or 0)
    rotated, next_cursor = rotating_allowlist_tickers(
        priority=priority, cursor=cursor, limit=rotate_limit
    )
    return priority + rotated, next_cursor


def _library_filings_index_path(ticker: str, library_root: Path) -> Path | None:
    from value_investor.research.filings import resolve_filings_regime

    market = "sti" if ticker.endswith(".SI") else None
    if market is None:
        return None
    if resolve_filings_regime(market, ticker) != "asia_filings":
        return None
    path = (
        library_root
        / "markets"
        / market
        / "screen"
        / "research"
        / ticker
        / "sources"
        / "filings"
        / "filings_index.json"
    )
    return path if path.exists() else None


def alternate_candidates_for_row(
    *,
    ticker: str,
    url: str,
    period: str,
    blocked_hosts: frozenset[str],
    library_root: Path | None = None,
) -> list[str]:
    from value_investor.hunter_url_monitor import canonical_replacement_url
    from value_investor.research.filings import (
        _BUILTIN_IR_URLS,
        _ir_allowlist_period_from_url,
        _is_non_filing_publisher_url,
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

    add(canonical_replacement_url(url, ticker=ticker))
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
    from value_investor.research.sgx_issuer_mirror import issuer_mirror_for_sgx_url

    return issuer_mirror_for_sgx_url(url)


def probe_ticker_urls(
    ticker: str,
    *,
    live_fetch: Callable[..., tuple[bool, str]],
    blocked_hosts: frozenset[str],
    library_root: Path | None = None,
) -> list[ProbeRow]:
    """Probe every allowlist URL for one ticker."""
    from value_investor.research.filings import (
        _ir_allowlist_period_from_url,
        fetch_filings_ir_allowlist,
    )

    rows: list[ProbeRow] = []
    for entry in fetch_filings_ir_allowlist(ticker):
        url = str(entry.get("url") or "").strip()
        period = str(entry.get("period") or _ir_allowlist_period_from_url(url))
        rows.append(
            probe_one_url(
                ticker,
                url,
                period=period,
                live_fetch=live_fetch,
                blocked_hosts=blocked_hosts,
                library_root=library_root,
            )
        )
    return rows


def probe_one_url(
    ticker: str,
    url: str,
    *,
    period: str,
    live_fetch: Callable[..., tuple[bool, str]],
    blocked_hosts: frozenset[str],
    library_root: Path | None,
    fetch_timeout: float = DEFAULT_PER_FETCH_TIMEOUT_SECONDS,
) -> ProbeRow:
    from value_investor.hunter_url_monitor import canonical_replacement_url

    host = _host(url)
    ok, reason = bounded_live_fetch(live_fetch, [url], ticker=ticker, timeout_seconds=fetch_timeout)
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
    if failure == FailureClass.TRANSPORT:
        return probe
    if not ok and failure in {
        FailureClass.URL_GONE,
        FailureClass.HOST_BLOCK,
        FailureClass.VALIDATION,
    }:
        for alt in alternate_candidates_for_row(
            ticker=ticker,
            url=url,
            period=period,
            blocked_hosts=blocked_hosts | {host},
            library_root=library_root,
        ):
            alt_ok, alt_reason = bounded_live_fetch(
                live_fetch, [alt], ticker=ticker, timeout_seconds=fetch_timeout
            )
            if not alt_ok:
                continue
            probe.healable = True
            probe.alternate_url = alt
            if canonical_replacement_url(url, ticker=ticker) == alt:
                probe.heal_action = "canonical_map"
            else:
                probe.heal_action = "promote_alternate"
            probe.detail = f"{reason}; validated alternate {alt} ({alt_reason})"
            break
    return probe


def update_transport_streaks(
    streaks: dict[str, dict[str, Any]],
    rows: list[ProbeRow],
    *,
    today: date,
) -> dict[str, dict[str, Any]]:
    today_s = today.isoformat()
    yesterday_s = (today - timedelta(days=1)).isoformat()
    touched: set[str] = set()
    for row in rows:
        key = _streak_key(row.ticker, row.url)
        touched.add(key)
        if row.ok:
            streaks.pop(key, None)
            row.transport_streak_days = 0
            continue
        if row.failure_class != FailureClass.TRANSPORT:
            streaks.pop(key, None)
            row.transport_streak_days = 0
            continue
        prev = streaks.get(key) or {}
        if str(prev.get("last_fail_date") or "") == yesterday_s:
            days = int(prev.get("days") or 0) + 1
        elif str(prev.get("last_fail_date") or "") == today_s:
            days = int(prev.get("days") or 1)
        else:
            days = 1
        streaks[key] = {"days": days, "last_fail_date": today_s}
        row.transport_streak_days = days
    for key in list(streaks):
        if key not in touched:
            pass
    return streaks


def run_probe(
    *,
    ticker_order: list[str] | None = None,
    library_root: Path | None = None,
    blocked_hosts: frozenset[str] | None = None,
    live_fetch: Callable[..., tuple[bool, str]] | None = None,
    now: datetime | None = None,
    max_requests: int = DEFAULT_MAX_PROBE_REQUESTS,
    max_seconds: float = DEFAULT_MAX_PROBE_SECONDS,
    per_fetch_timeout_seconds: float | None = None,
    store_payload: dict[str, Any] | None = None,
    rotation_cursor: int = 0,
) -> ProbeReport:
    from value_investor.hunter_auto_merge import live_fetch_hunter_urls
    from value_investor.research.filings import (
        _ir_allowlist_period_from_url,
        fetch_filings_ir_allowlist,
    )

    moment = now or datetime.now(UTC)
    fetch = live_fetch or live_fetch_hunter_urls
    if blocked_hosts is None:
        from value_investor.research import source_host_health as shh

        blocked_hosts = frozenset(
            key.split("/")[0]
            for key, entry in (shh.load_registry().get("hosts") or {}).items()
            if isinstance(entry, dict) and entry.get("status") == shh.STATUS_BLOCKED
        )
    streaks = dict((store_payload or {}).get("transport_streaks") or {})
    report = ProbeReport(
        probed_at=moment.isoformat(),
        rotation_cursor=rotation_cursor,
        transport_streaks=streaks,
    )
    targets = ticker_order or build_probe_ticker_order(store_payload=store_payload)[0]
    scheduled: list[tuple[str, str, str]] = []
    for ticker in targets:
        for entry in fetch_filings_ir_allowlist(ticker):
            url = str(entry.get("url") or "").strip()
            period = str(entry.get("period") or _ir_allowlist_period_from_url(url))
            scheduled.append((ticker, url, period))
    started = time.monotonic()
    requests = 0
    fetch_timeouts = 0
    abort_probe_run = False
    skip_detail = (
        f"skipped: probe run aborted after {PROBE_RUN_MAX_FETCH_TIMEOUTS} repeated fetch timeouts"
    )
    for ticker, url, period in scheduled:
        if requests >= max_requests:
            break
        elapsed = time.monotonic() - started
        if elapsed > max_seconds:
            break
        if abort_probe_run:
            report.rows.append(_skipped_probe_row(ticker, url, period=period, detail=skip_detail))
            requests += 1
            continue
        remaining = max_seconds - elapsed
        fetch_cap = (
            DEFAULT_PER_FETCH_TIMEOUT_SECONDS
            if per_fetch_timeout_seconds is None
            else per_fetch_timeout_seconds
        )
        per_fetch = min(fetch_cap, remaining)
        row = probe_one_url(
            ticker,
            url,
            period=period,
            live_fetch=fetch,
            blocked_hosts=blocked_hosts,
            library_root=library_root,
            fetch_timeout=per_fetch,
        )
        report.rows.append(row)
        requests += 1
        if (
            not row.ok
            and row.failure_class == FailureClass.TRANSPORT
            and _is_probe_fetch_timeout(row.detail)
        ):
            fetch_timeouts += 1
            if fetch_timeouts >= PROBE_RUN_MAX_FETCH_TIMEOUTS:
                abort_probe_run = True
    report.transport_streaks = update_transport_streaks(streaks, report.rows, today=moment.date())
    report.probe_budget = {
        "requests": requests,
        "max_requests": max_requests,
        "elapsed_seconds": round(time.monotonic() - started, 2),
        "max_seconds": max_seconds,
        "tickers_scheduled": len(targets),
        "fetch_timeouts": fetch_timeouts,
        "probe_run_aborted": abort_probe_run,
    }
    return report


def ops_finding_summary(report: ProbeReport) -> tuple[str, bool]:
    bad = [r for r in report.rows if not r.ok and r.failure_class != FailureClass.TRANSPORT]
    chronic = [
        r
        for r in report.rows
        if r.failure_class == FailureClass.TRANSPORT
        and r.transport_streak_days >= TRANSPORT_STREAK_WARN_DAYS
    ]
    if not bad and not chronic:
        return "", False
    healable = [r for r in bad if r.healable and r.alternate_url]
    by_host: dict[str, list[str]] = {}
    for row in bad:
        by_host.setdefault(row.host or "unknown", []).append(row.ticker)
    host_lines = [
        f"{host}: {', '.join(sorted(set(tickers)))}" for host, tickers in sorted(by_host.items())
    ]
    class_counts: dict[str, int] = {}
    for row in bad:
        key = row.failure_class.value if row.failure_class else "unknown"
        class_counts[key] = class_counts.get(key, 0) + 1
    class_line = ", ".join(f"{k}={v}" for k, v in sorted(class_counts.items()))
    swaps = [f"{r.ticker} {r.url} → {r.alternate_url} ({r.heal_action})" for r in healable[:8]]
    transport_line = ""
    if chronic:
        transport_line = " chronic transport (≥3d): " + "; ".join(
            f"{r.ticker} {r.host} streak={r.transport_streak_days}d" for r in chronic[:6]
        )
    summary = (
        f"classes: {class_line}. Hosts/tickers: {'; '.join(host_lines[:12])}"
        + transport_line
        + (f" pending repairs ({len(healable)}): " + "; ".join(swaps) if swaps else "")
    )
    return summary[:1200], bool(healable)


def write_probe_store(report: ProbeReport, path: Path | None = None) -> Path:
    target = Path(path) if path is not None else DEFAULT_STORE_PATH
    write_json(target, report.to_dict(), compact=False)
    return target


def promote_ir_allowlist_alternate(
    *,
    ticker: str,
    alternate_url: str,
    filings_path: Path,
    apply: bool = True,
) -> dict[str, Any]:
    """Append a validated alternate URL to the builtin allowlist (used by hunter repair PRs)."""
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


def queue_validated_repairs(
    report: ProbeReport,
    *,
    tasks_path: Path | None = None,
    apply: bool = True,
) -> list[dict[str, Any]]:
    from value_investor.engineering_tasks import COMMITTED_TASKS_PATH
    from value_investor.hunter_url_monitor import draft_validated_allowlist_repair_task

    tasks_path = tasks_path or COMMITTED_TASKS_PATH
    queued: list[dict[str, Any]] = []
    for row in report.rows:
        if not row.healable or not row.alternate_url or not row.heal_action:
            continue
        result = draft_validated_allowlist_repair_task(
            ticker=row.ticker,
            failed_url=row.url,
            alternate_url=row.alternate_url,
            heal_action=row.heal_action,
            failure_reason=row.detail,
            tasks_path=tasks_path,
            committed_path=tasks_path,
            apply=apply,
        )
        if result.get("drafted"):
            queued.append({**result, "probe_url": row.url})
    report.repairs_queued = queued
    return queued


def check_source_allowlist_reachability(
    *,
    library_root: Path | None = None,
    store_path: Path | None = None,
    data_dir: Path | None = None,
    live_fetch: Callable[..., tuple[bool, str]] | None = None,
    now: datetime | None = None,
) -> tuple[list[dict[str, Any]], ProbeReport]:
    from value_investor.ops_finding_lanes import LANE_OPS_WARNING

    store_path = Path(store_path) if store_path is not None else DEFAULT_STORE_PATH
    prior = load_probe_store(store_path)
    try:
        ticker_order, next_cursor = build_probe_ticker_order(
            data_dir=data_dir,
            store_payload=prior,
        )
        report = run_probe(
            ticker_order=ticker_order,
            library_root=library_root,
            live_fetch=live_fetch,
            now=now,
            store_payload=prior,
            rotation_cursor=next_cursor,
        )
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

    summary, has_repairs = ops_finding_summary(report)
    bad = [r for r in report.rows if not r.ok and r.failure_class != FailureClass.TRANSPORT]
    chronic = [
        r
        for r in report.rows
        if r.failure_class == FailureClass.TRANSPORT
        and r.transport_streak_days >= TRANSPORT_STREAK_WARN_DAYS
    ]
    if not bad and not chronic:
        return [], report

    findings: list[dict[str, Any]] = [
        {
            "severity": "warn",
            "category": "ingest",
            "title": TITLE,
            "summary": summary,
            "auto_fixable": has_repairs,
            "lane": LANE_OPS_WARNING,
        }
    ]
    return findings, report


def load_probe_store(path: Path | None = None) -> dict[str, Any]:
    target = Path(path) if path is not None else DEFAULT_STORE_PATH
    try:
        return read_json(target)
    except (OSError, ValueError, TypeError):
        return {}


def report_from_store(payload: dict[str, Any]) -> ProbeReport:
    report = ProbeReport(
        probed_at=str(payload.get("probed_at") or ""),
        rotation_cursor=int(payload.get("rotation_cursor") or 0),
        transport_streaks=dict(payload.get("transport_streaks") or {}),
        repairs_queued=list(payload.get("repairs_queued") or []),
        probe_budget=dict(payload.get("probe_budget") or {}),
    )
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
                transport_streak_days=int(raw.get("transport_streak_days") or 0),
            )
        )
    return report


def apply_probe_validated_repair(
    *,
    ticker: str,
    failed_url: str,
    alternate_url: str,
    heal_action: str,
    filings_path: Path,
    apply: bool = True,
) -> dict[str, Any]:
    """Apply a probe-validated repair to filings.py (reviewed hunter PR path)."""
    from value_investor.hunter_url_monitor import apply_known_canonical_allowlist_repair

    if heal_action == "canonical_map":
        return apply_known_canonical_allowlist_repair(
            ticker=ticker,
            old_url=failed_url,
            new_url=alternate_url,
            filings_path=filings_path,
            apply=apply,
        )
    if heal_action == "promote_alternate":
        return promote_ir_allowlist_alternate(
            ticker=ticker,
            alternate_url=alternate_url,
            filings_path=filings_path,
            apply=apply,
        )
    return {"applied": False, "reason": f"unknown_heal_action:{heal_action}"}


def repair_landed_in_filings(
    row: ProbeRow,
    *,
    filings_text: str,
) -> bool:
    """True when the validated alternate repair is present in committed filings."""
    alt = str(row.alternate_url or "").strip()
    if not alt or not row.healable:
        return False
    if f'"{alt}"' not in filings_text:
        return False
    if row.heal_action == "canonical_map":
        return f'"{row.url}":' in filings_text or f'"{alt}"' in filings_text
    return True


__all__ = [
    "DEFAULT_STORE_PATH",
    "DEFAULT_MAX_PROBE_REQUESTS",
    "DEFAULT_MAX_PROBE_SECONDS",
    "DEFAULT_PER_FETCH_TIMEOUT_SECONDS",
    "LiveFetchBlockedError",
    "bounded_live_fetch",
    "FailureClass",
    "ProbeReport",
    "ProbeRow",
    "TITLE",
    "TITLE_FAILED",
    "TITLE_REPAIRS_QUEUED",
    "TRANSPORT_STREAK_WARN_DAYS",
    "alternate_candidates_for_row",
    "apply_probe_validated_repair",
    "build_probe_ticker_order",
    "check_source_allowlist_reachability",
    "classify_live_fetch_failure",
    "ops_finding_summary",
    "priority_probe_tickers",
    "promote_ir_allowlist_alternate",
    "probe_one_url",
    "probe_ticker_urls",
    "queue_validated_repairs",
    "repair_landed_in_filings",
    "report_from_store",
    "run_probe",
    "sgx_mirror_candidate",
    "update_transport_streaks",
    "write_probe_store",
]
