"""Refresh research overlay fields on screen reports before paper automation."""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from value_investor.buy_tier_flip_lag import _index_meta
from value_investor.research.document import ResearchDocument
from value_investor.research.market_store import resolve_research_documents
from value_investor.research.overlay import apply_research_overlay, enrich_signals_with_research
from value_investor.research.store import ResearchStore
from value_investor.storage import read_json, resolve_json_path, write_json
from value_investor.summary import CompanyReport, build_company_reports

logger = logging.getLogger(__name__)

# Keys paper-auto slim / marks still need that CompanyReport.to_dict() omits.
_PASSTHROUGH_KEYS = ("price", "last")

_US_CLASS_SHARE_DOT = re.compile(r"^[A-Z0-9]{1,5}\.[A-Z]$")
_US_CLASS_SHARE_HYPHEN = re.compile(r"^[A-Z0-9]{1,5}-[A-Z]$")
_NON_EURO_EXCHANGE_SUFFIXES = frozenset({".L", ".AX", ".TO", ".HK", ".SI"})


def _gap_fill_market_bucket(market: str | None, ticker: str) -> str:
    """Like ``gap_fill_sources._market_bucket`` with Yahoo-suffix inference for T212 handoffs.

    Catalogue explorer ingests with ``market=None``; dotted US class shares and euro
    suffixes otherwise stay on the ``default`` bucket and skip regional gap-fill hooks.
    Finding family ``3914be657a107a3a`` (Trading 212 catalogue refresh workflow failure).
    """
    from value_investor.research import gap_fill_sources
    from value_investor.research.filings import _EXCHANGE_SUFFIXES

    bucket = gap_fill_sources._market_bucket(market, ticker)
    if bucket != "default":
        return bucket
    upper = str(ticker or "").strip().upper()
    if _US_CLASS_SHARE_DOT.fullmatch(upper) or _US_CLASS_SHARE_HYPHEN.fullmatch(upper):
        return "us"
    if any(
        upper.endswith(suffix)
        for suffix in _EXCHANGE_SUFFIXES
        if suffix not in _NON_EURO_EXCHANGE_SUFFIXES
    ):
        return "euro"
    return bucket


def _gap_fill_euro_catalogue_handoff(market: str | None, ticker: str) -> bool:
    """True for T212-style ingest: no library ``market`` but Yahoo suffix implies euro."""
    if (market or "").strip():
        return False
    return _gap_fill_market_bucket(market, ticker) == "euro"


def _gap_fill_euro_filing_bodies_eligible(market: str | None, ticker: str) -> bool:
    """True when gap-closure should run euro primary refetch (catalogue handoff or library euro)."""
    if _gap_fill_market_bucket(market, ticker) != "euro":
        return False
    if _gap_fill_euro_catalogue_handoff(market, ticker):
        return True
    return bool((market or "").strip())


def _gap_fill_annual_income_decline_eligible(bucket: str) -> bool:
    """True when Yahoo annual re-fetch can close decline revenue YoY gaps (non-US buckets)."""
    return bucket in {"asx", "euro", "uk"}


_GAP_FILL_HYDRATE_NOTES_NEED_REGIONAL_REFETCH = frozenset(
    {
        "refetch_ir_allowlist_filing_bodies",
        "library_cold_filing_bodies_hydrate",
        "library_cold_and_universe_archive_body_hydrate",
        "universe_archive_filing_bodies_hydrate",
        "gap_fill_universe_archive_filing_bodies_hydrate",
    }
)


def _gap_fill_filings_dir_key_bodies_ready(filings_dir: Path) -> bool:
    """True when the isolated gap-fill ``filings_index`` already satisfies flip-lag key bodies."""
    summary = _gap_fill_filings_index_summary(filings_dir)
    total = int(summary.get("total") or 0)
    period_coverage = dict(summary.get("period_coverage") or {})
    return _gap_fill_key_bodies_ready(period_coverage, total)


def _gap_fill_should_run_regional_body_ladder(
    payload: dict[str, Any],
    *,
    filings_dir: Path | None,
    would_retry: bool,
) -> bool:
    """False when ``prepare`` already satisfied key bodies so gap-closure can skip heavy ladders.

    Finding family ``04d8be864de3299d`` (Data pillar runner hours per complete name): library
    sprint gap-closure must not re-run regional exchange/primary refetch when hydrate or thin
    missing-body passes already left annual (and interim when indexed) bodies on disk.
    Finding family ``6b6e419465941688`` (Strategy book memo-ranking memo pass cut short): skipping
    heavy ladders after sibling hydrate preserves ingest-improvement runtime for observe memos.
    """
    if not would_retry:
        return False
    body = dict(payload.get("body_refetch") or {})
    if int(body.get("fetched") or 0) <= 0:
        return True
    if filings_dir is not None and _gap_fill_filings_dir_key_bodies_ready(filings_dir):
        return False
    return True


def _gap_fill_retry_uk_primary_body_refresh(
    payload: dict[str, Any],
    *,
    filings_dir: Path | None = None,
) -> bool:
    """True when gap-closure should deepen UK bodies after a thin ``prepare`` pass.

    ``prepare_gap_fill_source_pack`` runs UK primary then IR allowlist; a partial IR
    fetch overwrites ``body_refetch`` and must not skip the gap-closure UK ladder.
    Finding family ``5fb2c7a3f7da0571`` (FTSE decision-input utilization: BTRW.L, FGP.L,
    IAG.L, KIE.L, LRE.L).
    Finding family ``88469199871c41df`` (FTSE ingest loop workflow failure): committed
    ``docs/data/research`` hydrate may raise ``body_refetch.fetched`` without running the
    UK primary ladder — still refetch after ``library_cold_filing_bodies_hydrate``.
    Finding family ``b5ab3b2028c26f3e`` (cron-job.org import jobId map incomplete): when
    ingest-loop cron slots are pending, Saturday deepen may not run; cold/archive hydrate
    notes must not block the UK primary ladder on Sunday ingest-improvement gap-closure.
    Finding family ``7440e074b2d9fd6d`` (cron-job.org quota): same when daily API quota
    blocks ingest-loop crons and Sunday gap-closure must deepen bodies from hydrate alone.
    Finding family ``04d8be864de3299d`` (Data pillar runner hours per complete name): skip the
    UK primary ladder when hydrate already left key bodies on the gap-fill pack.
    """
    body = dict(payload.get("body_refetch") or {})
    note = str(body.get("note") or "")
    if "refetch_uk_primary_filing_bodies" in note:
        return False
    uk = dict(payload.get("uk_primary_body_refresh") or {})
    if "refetch_uk_primary_filing_bodies" in str(uk.get("note") or ""):
        return False
    if "ch_refetch" not in payload:
        would_retry = True
    elif int(body.get("fetched") or 0) <= 0:
        would_retry = True
    else:
        would_retry = note in _GAP_FILL_HYDRATE_NOTES_NEED_REGIONAL_REFETCH
    return _gap_fill_should_run_regional_body_ladder(
        payload,
        filings_dir=filings_dir,
        would_retry=would_retry,
    )


_DEFAULT_LIBRARY_ROOT = Path("docs/data/library")


def _gap_fill_append_library_sibling_sources(
    ordered: list[Path],
    *,
    library_root: Path,
    market_id: str,
    ticker: str,
) -> None:
    """Peer ``sources/`` trees for one library focus market (memo-ranking bind roots)."""
    from value_investor.research.market_store import is_ftse_market, library_research_dirs

    if is_ftse_market(market_id):
        return
    # Finding family ``6b6e419465941688`` (Strategy book memo-ranking memo pass cut short):
    # L694 binds key filing bodies from sibling library research shards; gap-closure hydrate
    # must read every peer tree (including catalogue handoffs that pass ``market=None``).
    for research_dir in library_research_dirs(library_root, market_id):
        sibling_sources = research_dir / ticker / "sources"
        if sibling_sources.is_dir():
            ordered.append(sibling_sources)


def _gap_fill_append_archive_sibling_market_ids(
    ordered: list[str],
    seen: set[str],
    *,
    library_root: Path,
    market_id: str,
) -> None:
    """Universe archive packs may live under sibling shard ids for the same ticker."""
    from value_investor.research.market_store import is_ftse_market, library_research_dirs

    if is_ftse_market(market_id):
        return
    for research_dir in library_research_dirs(library_root, market_id):
        sibling_market = research_dir.parent.parent.name
        if sibling_market and sibling_market not in seen:
            ordered.append(sibling_market)
            seen.add(sibling_market)


def _gap_fill_library_sources_candidate_dirs(
    *,
    ticker: str,
    market: str | None,
    library_root: Path | None = None,
) -> list[Path]:
    """Library ``…/sources`` trees to read when gap-fill runs in an isolated tmp dir."""
    from value_investor.catalogue_universe import catalogue_sources_dir
    from value_investor.library_dedupe import research_home_market
    from value_investor.research.market_store import (
        committed_research_dir,
        is_ftse_market,
        library_ticker_dir,
    )

    root = Path(library_root or _DEFAULT_LIBRARY_ROOT)
    mid = str(market or "").strip()
    if mid and is_ftse_market(mid):
        from value_investor.research.market_store import DEFAULT_DATA_DIR

        ftse_committed: list[Path] = []
        ftse_root = committed_research_dir(mid, data_dir=DEFAULT_DATA_DIR)
        ticker_dir = library_ticker_dir(ftse_root, ticker)
        if ticker_dir is not None:
            ftse_committed.append(ticker_dir / "sources")
        return ftse_committed

    ordered: list[Path] = []

    def _append_research_market(market_id: str) -> None:
        ticker_dir = library_ticker_dir(
            committed_research_dir(market_id, library_root=root), ticker
        )
        if ticker_dir is not None:
            ordered.append(ticker_dir / "sources")

    if mid:
        _append_research_market(mid)
        home = research_home_market(root, ticker)
        if home and home != mid:
            _append_research_market(home)
        if not is_ftse_market(mid):
            _gap_fill_append_library_sibling_sources(
                ordered,
                library_root=root,
                market_id=mid,
                ticker=ticker,
            )
    else:
        if _gap_fill_market_bucket(market, ticker) == "uk":
            from value_investor.research.market_store import DEFAULT_DATA_DIR

            ftse_root = committed_research_dir("ftse350", data_dir=DEFAULT_DATA_DIR)
            ticker_dir = library_ticker_dir(ftse_root, ticker)
            if ticker_dir is not None:
                ordered.append(ticker_dir / "sources")
        ordered.append(catalogue_sources_dir(root, ticker))
        home = research_home_market(root, ticker)
        if home:
            _append_research_market(home)
            _gap_fill_append_library_sibling_sources(
                ordered,
                library_root=root,
                market_id=home,
                ticker=ticker,
            )

    ordered.append(catalogue_sources_dir(root, ticker))
    deduped: list[Path] = []
    seen: set[Path] = set()
    for candidate in ordered:
        key = candidate.resolve()
        if key in seen:
            continue
        seen.add(key)
        deduped.append(candidate)
    return deduped


def _gap_fill_library_sources_dir(
    sources_dir: Path,
    *,
    ticker: str,
    market: str | None,
) -> Path | None:
    """Committed library ``…/sources`` for gap-closure when ``sources_dir`` is isolated."""
    from value_investor.library_remote import library_path_available

    resolved = Path(sources_dir).resolve()
    library_root = _DEFAULT_LIBRARY_ROOT.resolve()
    try:
        resolved.relative_to(library_root)
        if resolved.name == "sources":
            return resolved
    except ValueError:
        pass

    ftse_research_root = (Path("docs/data") / "research").resolve()
    try:
        resolved.relative_to(ftse_research_root)
        if resolved.name == "sources":
            return resolved
    except ValueError:
        pass

    best_candidate: Path | None = None
    best_score = (-1, -1, -1)
    for candidate in _gap_fill_library_sources_candidate_dirs(ticker=ticker, market=market):
        filings_index = candidate / "filings" / "filings_index.json"
        has_index = filings_index.is_file() or library_path_available(filings_index)
        bodies_dir = candidate / "filings" / "bodies"
        has_warm_bodies = bodies_dir.is_dir() and any(bodies_dir.glob("*.txt"))
        if not has_index and not has_warm_bodies:
            continue
        research_root = candidate.parent.parent
        meta = _index_meta(ticker, research_root=research_root)
        score = (
            1 if meta.get("key_bodies") else 0,
            int(meta.get("filings_with_body") or 0),
            1 if has_warm_bodies else 0,
        )
        if score > best_score:
            best_score = score
            best_candidate = candidate
    return best_candidate


def _gap_fill_merge_lib_filings_index_for_hydrated_bodies(
    *,
    filings_dir: Path,
    lib_sources: Path,
    gap_payload: dict[str, Any],
    materialized_ids: set[str],
) -> int:
    """Merge bind-root index rows for warm-hydrated bodies missing from the gap pack index.

    Finding family ``2cf58483b046652e`` (Memo cited sources not reproducible from git):
    ingest-improvement must reconcile ``with_body`` on rows that now have ``bodies/*.txt``
    even when the isolated gap ``filings_index.json`` started empty or stale.
    """
    from value_investor.research.filings import merge_filings, summarize_filings
    from value_investor.storage import read_json, write_json

    tokens = {str(token or "").strip() for token in materialized_ids if str(token or "").strip()}
    if not tokens:
        return 0
    lib_index = Path(lib_sources) / "filings" / "filings_index.json"
    if not lib_index.is_file():
        return 0
    try:
        lib_payload = read_json(lib_index)
    except (OSError, ValueError, TypeError):
        return 0
    lib_rows: list[dict[str, Any]] = [
        dict(row)
        for row in lib_payload.get("filings") or []
        if isinstance(row, dict) and str(row.get("id") or "").strip() in tokens
    ]
    if not lib_rows:
        return 0
    gap_filings = list(gap_payload.get("filings") or [])
    merged = merge_filings(gap_filings, lib_rows)
    if merged == gap_filings:
        return 0
    gap_payload = dict(gap_payload)
    gap_payload["filings"] = merged
    gap_payload["summary"] = summarize_filings(merged)
    write_json(filings_dir / "filings_index.json", gap_payload, compact=True, compress=False)
    return len(lib_rows)


def _gap_fill_hydrate_library_cold_filing_bodies(
    *,
    sources_dir: Path,
    ticker: str,
    company_name: str,
    market: str | None,
    max_bodies: int = 20,
) -> dict[str, Any]:
    """Materialize cold-only filing bodies into an isolated gap-fill ``sources_dir``.

    When ``library-cold-dual-write`` fails or lags, statutory bodies may exist only in
    S3/manifest while filing indexes still show ``has_body``. Gap-closure batching runs
    in isolated tmp dirs; this copies hybrid reads into ``filings/bodies`` before
    regional refetch ladders hit the network.
    Finding family ``3640c156c660adda`` (library cold dual-write workflow overdue).
    Finding family ``b19065ad1a3c35bb`` (library cold dual-write workflow failure).
    Finding family ``88469199871c41df`` (FTSE ingest loop workflow failure): isolated
    gap-closure must read committed ``docs/data/research`` bodies before UK refetch.
    Finding family ``2cf58483b046652e`` (Memo cited sources not reproducible from git):
    warm committed bodies must copy into isolated gap packs even when ``filings_index``
    lags (otherwise ingest-improvement never reconciles ``with_body`` before commit).
    """
    from value_investor.library_remote import (
        LibraryDataMissError,
        filing_body_path_exists,
        note_library_data_miss,
        read_filing_body_text,
    )
    from value_investor.research.filings import reconcile_filings_index_body_flags
    from value_investor.storage import read_json

    sources_dir = Path(sources_dir)
    filings_dir = sources_dir / "filings"
    index_path = filings_dir / "filings_index.json"
    bodies_dir = filings_dir / "bodies"
    lib_sources = _gap_fill_library_sources_dir(sources_dir, ticker=ticker, market=market)
    if lib_sources is None:
        return {"skipped": True, "note": "not_library_gap_fill", "ticker": ticker}

    if not index_path.is_file():
        return {"skipped": True, "note": "no_local_filings_index", "ticker": ticker}

    try:
        payload = read_json(index_path)
    except (OSError, ValueError, TypeError) as exc:
        return {"skipped": True, "note": str(exc), "ticker": ticker}

    filings = list(payload.get("filings") or [])
    before = sum(1 for row in filings if row.get("has_body"))
    lib_bodies = lib_sources / "filings" / "bodies"
    bodies_dir.mkdir(parents=True, exist_ok=True)
    materialized = 0
    attempted = 0
    materialized_ids: set[str] = set()

    for row in filings:
        if materialized >= max_bodies:
            break
        if not isinstance(row, dict):
            continue
        row_id = str(row.get("id") or "").strip()
        if not row_id:
            continue
        local_path = bodies_dir / f"{row_id}.txt"
        if local_path.is_file():
            continue
        lib_path = lib_bodies / f"{row_id}.txt"
        attempted += 1
        if not filing_body_path_exists(lib_path):
            continue
        try:
            text = read_filing_body_text(lib_path)
        except (OSError, LibraryDataMissError) as exc:
            if isinstance(exc, LibraryDataMissError):
                note_library_data_miss(exc)
            continue
        if not str(text or "").strip():
            continue
        local_path.write_text(text, encoding="utf-8")
        materialized += 1
        materialized_ids.add(row_id)

    if lib_bodies.is_dir() and lib_sources.resolve() != sources_dir.resolve():
        for lib_path in sorted(lib_bodies.glob("*.txt")):
            if materialized >= max_bodies:
                break
            local_path = bodies_dir / lib_path.name
            if local_path.is_file():
                continue
            if not filing_body_path_exists(lib_path):
                continue
            attempted += 1
            try:
                text = read_filing_body_text(lib_path)
            except (OSError, LibraryDataMissError) as exc:
                if isinstance(exc, LibraryDataMissError):
                    note_library_data_miss(exc)
                continue
            if not str(text or "").strip():
                continue
            local_path.write_text(text, encoding="utf-8")
            materialized += 1
            materialized_ids.add(lib_path.stem)

    index_rows_merged = 0
    if materialized_ids and lib_sources.resolve() != sources_dir.resolve():
        index_rows_merged = _gap_fill_merge_lib_filings_index_for_hydrated_bodies(
            filings_dir=filings_dir,
            lib_sources=lib_sources,
            gap_payload=payload,
            materialized_ids=materialized_ids,
        )

    reconcile: dict[str, Any] = {
        "restored": 0,
        "with_body_before": before,
        "with_body_after": before,
    }
    if materialized > 0:
        reconcile = reconcile_filings_index_body_flags(
            filings_dir,
            company_name=company_name,
            ticker=ticker,
        )

    return {
        "skipped": False,
        "ticker": ticker,
        "market": market,
        "attempted": attempted,
        "materialized": materialized,
        "with_body_before": before,
        "with_body_after": int(reconcile.get("with_body_after") or before),
        "index_rows_merged": index_rows_merged,
        "reconcile": reconcile,
        "note": "gap_fill_library_cold_filing_bodies_hydrate",
    }


def _gap_fill_archive_market_ids(
    *,
    market: str | None,
    ticker: str,
    library_root: Path | None = None,
) -> list[str]:
    """Market shards to probe for universe filing archive ``pack_index.json`` hits."""
    from value_investor.library_dedupe import research_home_market

    root = Path(library_root or _DEFAULT_LIBRARY_ROOT)
    ordered: list[str] = []
    seen: set[str] = set()
    mid = str(market or "").strip()
    if mid and mid not in seen:
        ordered.append(mid)
        seen.add(mid)
    home = research_home_market(root, ticker)
    if home and home not in seen:
        ordered.append(home)
        seen.add(home)
    focus_market = mid or (home or "")
    if focus_market:
        _gap_fill_append_archive_sibling_market_ids(
            ordered,
            seen,
            library_root=root,
            market_id=focus_market,
        )
    return ordered


def _gap_fill_archive_url_key(url: str) -> str:
    return str(url or "").strip().rstrip("/")


def _gap_fill_read_archive_object_text(obj: dict[str, Any]) -> str | None:
    """Decode one cold-pack object (raw utf-8 or zstd-normalized). Fail-open per object."""
    raw = str(obj.get("raw_path") or "").strip()
    if raw:
        path = Path(raw)
        if path.is_file():
            try:
                text = path.read_text(encoding="utf-8")
            except OSError:
                text = ""
            if str(text or "").strip():
                return text

    norm = str(obj.get("normalized_path") or "").strip()
    if not norm:
        return None
    path = Path(norm)
    if not path.is_file():
        return None
    try:
        data = path.read_bytes()
    except OSError:
        return None
    codec = str(obj.get("normalized_codec") or "utf-8").strip().lower()
    if codec == "zstd":
        try:
            import zstandard as zstd  # type: ignore[import-not-found]

            data = zstd.ZstdDecompressor().decompress(data)
        except Exception:  # noqa: BLE001 — optional dep / corrupt object
            return None
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return text if str(text or "").strip() else None


def _gap_fill_hydrate_universe_archive_filing_bodies(
    *,
    sources_dir: Path,
    ticker: str,
    company_name: str,
    market: str | None,
    max_bodies: int = 20,
    archive_cold_root: Path | None = None,
) -> dict[str, Any]:
    """Materialize gap-fill bodies from universe filing archive cold packs (fail-open).

    When the nightly archive pack workflow times out, bodies may already sit under
    ``docs/data/archive/universe_filings`` while ingest-improvement gap-closure runs in
    isolated tmp dirs. Match pack URLs to the local filing index and copy text into
    ``filings/bodies`` before regional refetch ladders hit the network.
    Finding family ``1c855b1331d7883f`` (Universe filing archive pack workflow failure).
    """
    from value_investor.research.filings import reconcile_filings_index_body_flags
    from value_investor.universe_filing_archive_hydrate import (
        DEFAULT_COLD_ROOT,
        try_hydrate_pack,
    )

    sources_dir = Path(sources_dir)
    filings_dir = sources_dir / "filings"
    index_path = filings_dir / "filings_index.json"
    bodies_dir = filings_dir / "bodies"
    cold_root = Path(archive_cold_root or DEFAULT_COLD_ROOT)

    if not index_path.is_file():
        return {"skipped": True, "note": "no_local_filings_index", "ticker": ticker}

    try:
        payload = read_json(index_path)
    except (OSError, ValueError, TypeError) as exc:
        return {"skipped": True, "note": str(exc), "ticker": ticker}

    filings = list(payload.get("filings") or [])
    before = sum(1 for row in filings if row.get("has_body"))

    pack_hit: dict[str, Any] | None = None
    pack_market: str | None = None
    url_to_text: dict[str, str] = {}
    for market_id in _gap_fill_archive_market_ids(market=market, ticker=ticker):
        result = try_hydrate_pack(market_id, ticker, cold_root=cold_root)
        if result.status != "hit" or not result.objects:
            continue
        pack_hit = {
            "status": result.status,
            "market_id": result.market_id,
            "pack_path": result.pack_path,
            "object_count": result.object_count,
        }
        pack_market = market_id
        for obj in result.objects:
            if not isinstance(obj, dict):
                continue
            url = _gap_fill_archive_url_key(str(obj.get("url") or ""))
            if not url or url in url_to_text:
                continue
            text = _gap_fill_read_archive_object_text(obj)
            if text:
                url_to_text[url] = text
        break

    if pack_hit is None:
        return {
            "skipped": True,
            "note": "no_universe_archive_pack",
            "ticker": ticker,
            "market": market,
        }

    if not url_to_text:
        return {
            "skipped": True,
            "note": "universe_archive_pack_empty",
            "ticker": ticker,
            "market": pack_market,
            "pack": pack_hit,
        }

    bodies_dir.mkdir(parents=True, exist_ok=True)
    materialized = 0
    attempted = 0
    for row in filings:
        if materialized >= max_bodies:
            break
        if not isinstance(row, dict):
            continue
        row_id = str(row.get("id") or "").strip()
        url = _gap_fill_archive_url_key(str(row.get("url") or ""))
        if not row_id or not url:
            continue
        local_path = bodies_dir / f"{row_id}.txt"
        if local_path.is_file():
            continue
        text = url_to_text.get(url)
        if not text:
            continue
        attempted += 1
        local_path.write_text(text, encoding="utf-8")
        materialized += 1

    reconcile: dict[str, Any] = {
        "restored": 0,
        "with_body_before": before,
        "with_body_after": before,
    }
    if materialized > 0:
        reconcile = reconcile_filings_index_body_flags(
            filings_dir,
            company_name=company_name,
            ticker=ticker,
        )

    return {
        "skipped": False,
        "ticker": ticker,
        "market": pack_market,
        "pack": pack_hit,
        "attempted": attempted,
        "materialized": materialized,
        "with_body_before": before,
        "with_body_after": int(reconcile.get("with_body_after") or before),
        "reconcile": reconcile,
        "note": "gap_fill_universe_archive_filing_bodies_hydrate",
    }


def _gap_fill_retry_us_exchange_body_refresh(
    payload: dict[str, Any],
    *,
    filings_dir: Path | None = None,
) -> bool:
    """True when gap-closure should run the US EDGAR ladder after ``prepare``.

    US packs always include an empty ``ch_refetch`` stub. That must not be treated like a
    successful UK Companies House pass: a partial ``refetch_missing_filing_bodies`` fetch
    still needs ``exchange_filings_full``. Finding family ``a53db6458ccfa100`` (memo model
    comparison workflow failure).
    Finding family ``04d8be864de3299d`` (Data pillar runner hours per complete name): skip
    EDGAR ``exchange_filings_full`` when key bodies are already on the gap-fill pack.
    """
    body = dict(payload.get("body_refetch") or {})
    note = str(body.get("note") or "")
    if "refetch_us_exchange_filing_bodies" in note:
        return False
    ch_fetched = int((payload.get("ch_refetch") or {}).get("fetched") or 0)
    if ch_fetched > 0:
        would_retry = int(body.get("fetched") or 0) <= 0
    else:
        would_retry = True
    return _gap_fill_should_run_regional_body_ladder(
        payload,
        filings_dir=filings_dir,
        would_retry=would_retry,
    )


def _gap_fill_retry_euro_primary_body_refresh(
    payload: dict[str, Any],
    *,
    market: str | None = None,
    ticker: str = "",
    filings_dir: Path | None = None,
) -> bool:
    """True when gap-closure should run ``refetch_euro_filings_primary_bodies`` after ``prepare``.

    ``prepare_gap_fill_source_pack`` often stops after IR allowlist or a thin missing-body
    pass. Graduated euro library shards (atx, cac40, dax) still need the primary euro ladder
    on gap-closure batching. Finding family ``ec5ef90c826457a0`` (Data pillar stalled name
    trace: DTE.DE, TTE.PA, VOE.VI).
    Finding family ``b5ab3b2028c26f3e`` (cron-job.org import jobId map incomplete): same hydrate
    guard as UK when scheduled ingest-loop crons are not yet committed.
    Finding family ``7440e074b2d9fd6d`` (cron-job.org quota): same when API quota blocks
    scheduled ingest-loop runs.
    Finding family ``9a35e3633b34cb6f`` (Catalogue handoff deepen no-progress): T212 handoffs
    with ``market=None`` must still run the euro primary ladder after a partial
    ``refetch_missing_filing_bodies`` pass that does not add key statutory bodies.
    Finding family ``04d8be864de3299d`` (Data pillar runner hours per complete name): skip euro
    primary when hydrate or catalogue missing-body passes already satisfied key bodies.
    """
    body = dict(payload.get("body_refetch") or {})
    note = str(body.get("note") or "")
    if "refetch_euro_filings_primary_bodies" in note:
        return False
    euro = dict(payload.get("euro_primary_body_refresh") or {})
    if "refetch_euro_filings_primary_bodies" in str(euro.get("note") or ""):
        return False
    if int(body.get("fetched") or 0) <= 0:
        would_retry = True
    elif note in _GAP_FILL_HYDRATE_NOTES_NEED_REGIONAL_REFETCH:
        would_retry = True
    elif (
        _gap_fill_euro_catalogue_handoff(market, ticker) and note == "refetch_missing_filing_bodies"
    ):
        would_retry = True
    else:
        would_retry = False
    return _gap_fill_should_run_regional_body_ladder(
        payload,
        filings_dir=filings_dir,
        would_retry=would_retry,
    )


def _gap_fill_retry_exchange_filing_bodies_refresh(
    payload: dict[str, Any],
    *,
    ladder_note: str,
    refresh_key: str,
    filings_dir: Path | None = None,
) -> bool:
    """True when gap-closure should run an ``exchange_filings_full`` ladder after ``prepare``.

    ``prepare_gap_fill_source_pack`` only runs ``refetch_missing_filing_bodies`` for ASX,
    TSX, and Asia library shards; a partial pass with ``fetched`` > 0 must not skip the
    regional exchange re-ingest on ingest-improvement gap-closure. Finding family
    ``afa8f40f7e8d96df`` (Automation scheduling needs attention): P1 filing body gaps when
    factory ingest loops were behind.
    Finding family ``7440e074b2d9fd6d`` (cron-job.org quota): missed ingest-loop crons when
    daily API quota is exhausted leave thin ``prepare`` packs; cold/archive hydrate and
    partial missing-body passes must not block ASX/TSX/Asia ladders on Sunday
    ingest-improvement gap-closure (``ch_refetch`` is always present but empty on these packs,
    so the UK primary retry helper wrongly skipped the ladder).
    Finding family ``04d8be864de3299d`` (Data pillar runner hours per complete name): skip
    exchange ``exchange_filings_full`` when key bodies are already present on the pack.
    """
    body = dict(payload.get("body_refetch") or {})
    note = str(body.get("note") or "")
    if ladder_note in note:
        return False
    prior = dict(payload.get(refresh_key) or {})
    if ladder_note in str(prior.get("note") or ""):
        return False
    return _gap_fill_should_run_regional_body_ladder(
        payload,
        filings_dir=filings_dir,
        would_retry=True,
    )


_GAP_FILL_TSX_ASIA_BUCKETS = frozenset({"tsx", "asia"})


_REGIONAL_GAP_FILL_BODY_NOTES = frozenset(
    {
        "refetch_uk_primary_filing_bodies",
        "refetch_euro_filings_primary_bodies",
        "refetch_us_exchange_filing_bodies",
        "refetch_asx_exchange_filing_bodies",
        "refetch_tsx_exchange_filing_bodies",
        "refetch_asia_exchange_filing_bodies",
        "library_cold_filing_bodies_hydrate",
        "library_cold_and_universe_archive_body_hydrate",
        "universe_archive_filing_bodies_hydrate",
        "gap_fill_universe_archive_filing_bodies_hydrate",
        "refetch_missing_filing_bodies",
    }
)


def _gap_fill_ir_allowlist_refetch_counts(payload: dict[str, Any]) -> tuple[int, int]:
    """``(ir_fetched, allowlist_count)`` from ``ir_refetch`` and optional IR ``body_refetch``."""
    body = dict(payload.get("body_refetch") or {})
    ir = dict(payload.get("ir_refetch") or {})
    if str(body.get("note") or "") == "refetch_ir_allowlist_filing_bodies":
        ir = {
            **ir,
            "fetched": int(ir.get("fetched") if "fetched" in ir else body.get("fetched") or 0),
            "allowlist_count": int(ir.get("allowlist_count") or body.get("allowlist_count") or 0),
        }
    return int(ir.get("fetched") or 0), int(ir.get("allowlist_count") or 0)


def _gap_fill_key_bodies_ready(period_coverage: dict[str, Any], filings_total: int) -> bool:
    """Match ``buy_tier_flip_lag._key_bodies_ready`` for gap-closure retry decisions."""
    if filings_total <= 0:
        return False
    annual = dict(period_coverage.get("annual") or {})
    interim = dict(period_coverage.get("interim") or {})
    annual_bodies = int(annual.get("with_body") or 0)
    interim_total = int(interim.get("total") or 0)
    interim_bodies = int(interim.get("with_body") or 0)
    if annual_bodies < 1:
        return False
    if interim_total > 0 and interim_bodies < 1:
        return False
    return True


def _gap_fill_filings_index_summary(filings_dir: Path) -> dict[str, Any]:
    """Read ``filings_index.json`` summary for key-body checks (isolated gap-fill dirs)."""
    index_path = filings_dir / "filings_index.json"
    if not index_path.is_file():
        return {}
    try:
        payload = read_json(index_path)
    except (OSError, ValueError, TypeError):
        return {}
    if not isinstance(payload, dict):
        return {}
    return dict(payload.get("summary") or {})


def _gap_fill_should_refetch_ir_allowlist_bodies(
    payload: dict[str, Any],
    *,
    filings_dir: Path,
    allowlist_count: int,
) -> bool:
    """True when mandatory IR allowlist URLs still need gap-closure body fetch.

    Finding family ``b678c7c2443e9810`` (New buy-tier not yet usable): smi ``CFR.SW`` gap packs
    built before Richemont IR builtins landed left ``ir_refetch`` empty and ``total`` 0; retry
    until flip-lag key bodies (annual + interim when indexed) are present, not only when fetch
    counts match a stale ``body_refetch`` note.
    Finding family ``04d8be864de3299d`` (Data pillar runner hours per complete name): cold/archive
    hydrate notes must not schedule mandatory IR body fetches when flip-lag key bodies are already
    on the gap-fill ``filings_index`` (regional ladder hooks already skip; IR ran second).
    """
    if allowlist_count <= 0:
        return False
    summary = _gap_fill_filings_index_summary(filings_dir)
    total = int(summary.get("total") or 0)
    period_coverage = dict(summary.get("period_coverage") or {})
    key_ready = _gap_fill_key_bodies_ready(period_coverage, total)
    body = dict(payload.get("body_refetch") or {})
    note = str(body.get("note") or "")
    if key_ready and note in _GAP_FILL_HYDRATE_NOTES_NEED_REGIONAL_REFETCH:
        if note != "refetch_ir_allowlist_filing_bodies":
            return False
        ir_fetched, _ = _gap_fill_ir_allowlist_refetch_counts(payload)
        if ir_fetched >= allowlist_count:
            return False
    if _gap_fill_retry_ir_allowlist_body_refresh(payload):
        return True
    return not key_ready


def _gap_fill_retry_ir_allowlist_body_refresh(payload: dict[str, Any]) -> bool:
    """True when gap-closure should re-run mandatory IR allowlist refetch after regional hooks.

    ``prepare_gap_fill_source_pack`` runs IR allowlist first; UK/euro/US/ASX gap-fill wrappers
    can overwrite ``body_refetch`` so unreachable hunter URLs never get a second fetch pass.
    Finding family ``5bc8b3ea9d39a874`` (IR allowlist source probe failed).
    Finding family ``b84f1eda168f0c16`` (IR allowlist sources unreachable): a partial first pass
    must not block gap-closure from retrying remaining hunter URLs.
    """
    body = dict(payload.get("body_refetch") or {})
    note = str(body.get("note") or "")
    fetched = int(body.get("fetched") or 0)
    ir_fetched, allowlist_count = _gap_fill_ir_allowlist_refetch_counts(payload)
    if note == "refetch_ir_allowlist_filing_bodies" and fetched > 0:
        if allowlist_count > 0 and ir_fetched < allowlist_count:
            return True
        return False
    if fetched <= 0:
        return True
    if note in _REGIONAL_GAP_FILL_BODY_NOTES:
        return True
    return allowlist_count > 0 and ir_fetched < allowlist_count


def _committed_dir_library_context(
    committed_dir: Path | None,
) -> tuple[Path | None, str | None]:
    """Return ``(library_root, market_id)`` when ``committed_dir`` is a library shard research tree."""
    if committed_dir is None:
        return None, None
    resolved = Path(committed_dir).resolve()
    parts = resolved.parts
    if "markets" not in parts or "library" not in parts:
        return None, None
    try:
        lib_idx = parts.index("library")
        markets_idx = parts.index("markets")
    except ValueError:
        return None, None
    if markets_idx != lib_idx + 1 or markets_idx + 3 >= len(parts):
        return None, None
    if parts[markets_idx + 2] != "screen":
        return None, None
    market_id = parts[markets_idx + 1]
    library_root = Path(*parts[: lib_idx + 1])
    return library_root, market_id


def _company_report_from_dict(data: dict[str, Any]) -> CompanyReport:
    """Rebuild a report from a published bundle row without dropping overlay fields."""
    return CompanyReport.from_dict(data)


def _overlay_bound(report: dict[str, Any]) -> bool:
    verdict = report.get("research_verdict")
    adjusted = report.get("adjusted_signal")
    return bool(str(verdict or "").strip()) and bool(str(adjusted or "").strip())


def stamp_p1_live_inputs(
    original: dict[str, Any],
    updated: dict[str, Any],
    *,
    research_root: Path | None,
) -> dict[str, Any]:
    """Join filing-index presence onto the live report the weekday pass reads.

    Observe-only: does not fetch bodies or rememo. Index meta is what is on disk
    at refresh time (decision-time *t*), not a later backfill into old log rows.
    """
    ticker = str(updated.get("ticker") or original.get("ticker") or "").strip().upper()
    if research_root is not None and ticker:
        meta = _index_meta(ticker, research_root=research_root)
        updated["has_index"] = bool(meta.get("has_index"))
        updated["filings_total"] = int(meta.get("filings_total") or 0)
        updated["filings_with_body"] = int(meta.get("filings_with_body") or 0)
        updated["key_filing_bodies"] = bool(meta.get("key_bodies"))
    else:
        for key in ("has_index", "filings_total", "filings_with_body", "key_filing_bodies"):
            if key in original and key not in updated:
                updated[key] = original[key]

    updated["overlay_bound"] = _overlay_bound(updated)
    if "fcf_basis_overlay" not in updated and "fcf_basis_overlay" in original:
        updated["fcf_basis_overlay"] = original.get("fcf_basis_overlay")

    for key in _PASSTHROUGH_KEYS:
        if updated.get(key) is None and original.get(key) is not None:
            updated[key] = original[key]
    return updated


def _load_research_documents(
    output_dir: Path,
    bundle: dict[str, Any],
    *,
    committed_dir: Path | None = None,
) -> list[ResearchDocument]:
    library_root, market_id = _committed_dir_library_context(committed_dir)
    return resolve_research_documents(
        output_dir=output_dir,
        bundle=bundle,
        committed_dir=committed_dir,
        library_root=library_root,
        market_id=market_id,
    )


def refresh_research_overlay(output_dir: Path) -> int:
    """
    Re-apply research fields to ``output/latest_signals.csv`` and ``email_reports.json``.

    Used locally when ``output/`` screen artifacts exist (post ``ftse-screen``).
    """
    output_dir = Path(output_dir)
    signals_path = output_dir / "latest_signals.csv"
    models_path = output_dir / "latest_model_results.csv"
    if not signals_path.exists() or not models_path.exists():
        raise FileNotFoundError(f"Missing screen outputs under {output_dir}")

    signals = pd.read_csv(signals_path)
    signals = enrich_signals_with_research(signals, output_dir)
    signals.to_csv(signals_path, index=False)

    model_results = pd.read_csv(models_path)
    reports = build_company_reports(signals, model_results)
    documents = ResearchStore(output_dir).list_documents()
    reports = apply_research_overlay(reports, documents)
    research_root = output_dir / "research"
    stamped: list[dict[str, Any]] = []
    for report in reports:
        payload = report.to_dict()
        stamped.append(
            stamp_p1_live_inputs(
                payload,
                payload,
                research_root=research_root if research_root.is_dir() else None,
            )
        )
    write_json(output_dir / "email_reports.json", stamped, compact=True)
    return len(documents)


def _repo_root_from_dashboard_bundle(bundle_path: Path) -> Path | None:
    """Resolve repository root from a ``docs/data/*.json`` dashboard bundle path."""
    resolved = Path(bundle_path).resolve()
    for parent in (resolved, *resolved.parents):
        if (parent / "docs" / "data" / "strategy_book_registration.json").is_file():
            return parent
    return None


def _repo_root_from_ingest_publish_reconcile(
    *,
    data_dir: Path,
    dest_dir: Path | None = None,
    latest_path: Path | None = None,
) -> Path | None:
    """Repository root for ingest-improvement publish reconcile (scratch or committed dirs)."""
    latest = Path(latest_path or Path(data_dir) / "latest.json")
    root = _repo_root_from_dashboard_bundle(latest)
    if root is not None:
        return root
    if dest_dir is not None:
        reg = Path(dest_dir) / "data" / "strategy_book_registration.json"
        if reg.is_file():
            return Path(dest_dir).resolve().parent
    return None


def _parse_store_timestamp(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    return stamp


def maybe_refresh_strategy_book_regime_wait_shadow(
    *,
    repo_root: Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Backfill ``strategy_book_regime_wait_shadow.json`` when forward workflow skipped it.

    Finding family ``acfd1b53a24c7d44`` (regime-wait shadow missing): ingest-improvement
    already calls ``refresh_dashboard_bundle`` after gap-closure. Report-only walk;
    does not change live signals or paper-fund behaviour.
    """
    from value_investor.strategy_book_forward import latest_forward_slot
    from value_investor.strategy_book_regime_wait_shadow import load_store, run_regime_wait_shadow

    root = Path(repo_root) if repo_root is not None else Path.cwd()
    moment = now or datetime.now(UTC)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)

    store, unreadable = load_store(root)
    slot = latest_forward_slot(moment)
    stamp = _parse_store_timestamp((store or {}).get("generated_at"))
    if store and unreadable is None and stamp is not None and stamp >= slot:
        return {
            "refreshed": False,
            "skipped": True,
            "generated_at": store.get("generated_at"),
            "slot": slot.isoformat(),
        }

    try:
        summary = run_regime_wait_shadow(repo_root=root, now=moment, apply=True)
    except Exception as exc:  # noqa: BLE001 — overlay refresh must still succeed
        logger.warning("Regime-wait shadow backfill failed for %s: %s", root, exc)
        return {"refreshed": False, "error": str(exc)}
    return {
        "refreshed": bool(summary.get("wrote")),
        "dry_run": summary.get("dry_run"),
        "episodes": summary.get("episodes"),
        "errors": summary.get("errors"),
    }


def _maybe_refresh_strategy_book_instruments(repo_root: Path) -> None:
    """Observe-only strategy-book stores after ingest-improvement / gap-closure batching."""
    maybe_refresh_strategy_book_regime_wait_shadow(repo_root=repo_root)
    maybe_refresh_strategy_book_slot_ranking_bench(repo_root=repo_root)
    maybe_refresh_strategy_book_pending_fill_memo_pass(repo_root=repo_root)


def _refresh_strategy_book_after_ingest_reconcile(
    *,
    data_dir: Any = None,
    dest_dir: Any = None,
    latest_path: Any = None,
) -> None:
    if data_dir is None:
        return
    repo_root = _repo_root_from_ingest_publish_reconcile(
        data_dir=Path(data_dir),
        dest_dir=Path(dest_dir) if dest_dir is not None else None,
        latest_path=Path(latest_path) if latest_path is not None else None,
    )
    if repo_root is not None:
        _maybe_refresh_strategy_book_instruments(repo_root)


def _complete_in_flight_ingest_reconcile_instrument_refresh() -> None:
    """Refresh instruments for the active ingest reconcile still on the stack.

    ``ingest_improvement`` binds ``reconcile_committed_research_publish`` before this hook
    installs (mid-overlay import). The stale reference has no ``finally`` wrapper, and when
    ``overlay_targets`` is empty the overlay never calls ``refresh_dashboard_bundle``.
    """
    import inspect

    for frame_info in inspect.stack()[1:]:
        if frame_info.function not in (
            "reconcile_committed_research_publish",
            "reconcile_committed_research_overlay",
        ):
            continue
        if "value_investor/research/ingest.py" not in frame_info.filename.replace("\\", "/"):
            continue
        locals_ = frame_info.frame.f_locals
        _refresh_strategy_book_after_ingest_reconcile(
            data_dir=locals_.get("data_dir"),
            dest_dir=locals_.get("dest_dir"),
            latest_path=locals_.get("latest_path"),
        )
        return


def install_ingest_improvement_strategy_book_instrument_refresh_hook() -> None:
    """Refresh observe-only strategy-book stores after every ingest-improvement reconcile.

    Finding family ``f9f4e6d1d9416aa7`` (slot-ranking bench stale): ``reconcile_committed_research_overlay``
    skips ``refresh_dashboard_bundle`` when ``reports[]`` already match committed verdicts, so
    the bench backfill in that function's ``finally`` block never runs. Wrap publish reconcile
    so gap-closure batching still clears morning staleness without rememo or live signal changes.
    """
    from value_investor.research import ingest as ingest_mod

    installed_any = False

    original_publish = ingest_mod.reconcile_committed_research_publish
    if not getattr(original_publish, "_strategy_book_instrument_refresh_hook", False):

        def reconcile_committed_research_publish(  # type: ignore[no-redef]
            *args: Any,
            **kwargs: Any,
        ) -> dict[str, Any]:
            try:
                return original_publish(*args, **kwargs)
            finally:
                data_dir = kwargs.get("data_dir")
                if data_dir is None and args:
                    data_dir = args[0]
                _refresh_strategy_book_after_ingest_reconcile(
                    data_dir=data_dir,
                    dest_dir=kwargs.get("dest_dir"),
                    latest_path=kwargs.get("latest_path"),
                )

        reconcile_committed_research_publish._strategy_book_instrument_refresh_hook = True  # type: ignore[attr-defined]
        ingest_mod.reconcile_committed_research_publish = reconcile_committed_research_publish
        installed_any = True

    original_overlay = ingest_mod.reconcile_committed_research_overlay
    if not getattr(original_overlay, "_strategy_book_instrument_refresh_hook", False):

        def reconcile_committed_research_overlay(  # type: ignore[no-redef]
            *args: Any,
            **kwargs: Any,
        ) -> dict[str, Any]:
            try:
                return original_overlay(*args, **kwargs)
            finally:
                data_dir = kwargs.get("data_dir")
                if data_dir is None and args:
                    data_dir = args[0]
                _refresh_strategy_book_after_ingest_reconcile(
                    data_dir=data_dir,
                    latest_path=kwargs.get("latest_path"),
                )

        reconcile_committed_research_overlay._strategy_book_instrument_refresh_hook = True  # type: ignore[attr-defined]
        ingest_mod.reconcile_committed_research_overlay = reconcile_committed_research_overlay
        installed_any = True

    if installed_any:
        _complete_in_flight_ingest_reconcile_instrument_refresh()
    install_ingest_improvement_strategy_book_instrument_refresh_hook._installed = True


def maybe_refresh_strategy_book_slot_ranking_bench(
    *,
    repo_root: Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Backfill ``strategy_book_slot_ranking_bench.json`` when forward workflow skipped it.

    Finding families ``2b91556412762f79`` (missing) and ``f9f4e6d1d9416aa7`` (stale):
    ingest-improvement already calls ``refresh_dashboard_bundle`` after gap-closure.
    Derives the instrument store from the committed observe walk only; stamps
    ``generated_at`` at or after the current forward slot so morning backfill clears
    ops staleness. Does not change live signals or paper-fund behaviour.
    """
    from value_investor.strategy_book_forward import latest_forward_slot
    from value_investor.strategy_book_slot_ranking_bench import load_store, refresh_store

    root = Path(repo_root) if repo_root is not None else Path.cwd()
    moment = now or datetime.now(UTC)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)

    store, unreadable = load_store(root)
    slot = latest_forward_slot(moment)
    stamp = _parse_store_timestamp((store or {}).get("generated_at"))
    refresh_error = str((store or {}).get("refresh_error") or "").strip()
    if store and unreadable is None and not refresh_error and stamp is not None and stamp >= slot:
        return {
            "refreshed": False,
            "skipped": True,
            "generated_at": store.get("generated_at"),
            "slot": slot.isoformat(),
        }

    stamped_at = moment if moment >= slot else slot
    try:
        summary = refresh_store(repo_root=root, apply=True, generated_at=stamped_at)
    except Exception as exc:  # noqa: BLE001 — overlay refresh must still succeed
        logger.warning("Slot-ranking bench backfill failed for %s: %s", root, exc)
        return {"refreshed": False, "error": str(exc)}
    if summary.get("error"):
        logger.warning(
            "Slot-ranking bench backfill incomplete for %s: %s",
            root,
            summary["error"],
        )
        return {"refreshed": False, "error": str(summary["error"])}
    return {
        "refreshed": bool(summary.get("wrote")),
        "kept_entries": summary.get("kept_entries"),
        "primary_entries": summary.get("primary_entries"),
    }


def _forward_status_pending_fill_memo_view(pass_summary: dict[str, Any]) -> dict[str, Any]:
    """Public ``pending_fill_memo_pass`` slice for ``strategy_book_forward_status.json``."""
    view = {
        key: pass_summary[key]
        for key in (
            "spend_enabled",
            "pending_fill_candidates",
            "requested",
            "attempted",
            "backlog_after_pass",
            "stopped_reason",
            "memo_time_budget_seconds",
            "memo_per_run_cap",
            "skipped_budget",
            "skipped_runner",
            "written_paths",
            "observe_only",
        )
        if key in pass_summary
    }
    if pass_summary.get("error"):
        view["error"] = str(pass_summary["error"])
    return view


def maybe_refresh_strategy_book_pending_fill_memo_pass(
    *,
    repo_root: Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Backfill ``pending_fill_memo_pass`` on forward status when the workflow skipped it.

    Finding family ``a176f8190a2ac0e0`` (Strategy book pending-fill memo pass): ingest-improvement
    already calls ``refresh_dashboard_bundle`` after gap-closure. Replays the after-walk memo
    pass against committed observe only; does not change live signals or paper-fund behaviour.
    """
    from value_investor.strategy_book_forward import latest_forward_slot
    from value_investor.strategy_book_memo_job import run_pending_fill_memo_pass
    from value_investor.strategy_book_rules import FORWARD_STATUS_NAME, forward_live
    from value_investor.strategy_book_signals import repo_paths

    root = Path(repo_root) if repo_root is not None else Path.cwd()
    moment = now or datetime.now(UTC)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)

    paths = repo_paths(root)
    status_path = paths.data / FORWARD_STATUS_NAME
    if not status_path.is_file():
        return {"refreshed": False, "skipped": True, "note": "no_forward_status"}

    try:
        status = read_json(status_path)
    except (OSError, ValueError, TypeError) as exc:
        return {"refreshed": False, "error": str(exc)}
    if not isinstance(status, dict):
        return {"refreshed": False, "error": "forward_status_not_object"}

    pass_row = status.get("pending_fill_memo_pass")
    if isinstance(pass_row, dict):
        slot = latest_forward_slot(moment)
        stamp = _parse_store_timestamp(status.get("generated_at"))
        if stamp is not None and stamp >= slot and not pass_row.get("error"):
            return {
                "refreshed": False,
                "skipped": True,
                "generated_at": status.get("generated_at"),
                "slot": slot.isoformat(),
            }

    if not forward_live(paths.registration):
        return {"refreshed": False, "skipped": True, "note": "forward_not_live"}

    try:
        pass_summary = run_pending_fill_memo_pass(
            repo_root=root,
            now=moment,
            persist=True,
        )
    except Exception as exc:  # noqa: BLE001 — overlay refresh must still succeed
        logger.warning("Pending-fill memo pass backfill failed for %s: %s", root, exc)
        return {"refreshed": False, "error": str(exc)}

    status = dict(status)
    status["pending_fill_memo_pass"] = _forward_status_pending_fill_memo_view(pass_summary)
    write_json(status_path, status, compact=False)
    return {
        "refreshed": True,
        "requested": pass_summary.get("requested"),
        "pending_fill_candidates": pass_summary.get("pending_fill_candidates"),
    }


def refresh_dashboard_bundle(
    bundle_path: Path,
    *,
    output_dir: Path | None = None,
    committed_dir: Path | None = None,
) -> int:
    """
    Re-apply memo verdicts to ``reports`` inside a published dashboard bundle.

    Unions this-run ``output/research``, the committed FTSE store
    (``docs/data/research/``), and the bundle ``research[]`` index so weekday
    paper-auto sees every written memo, not only the last publish snapshot.

    Uses ``CompanyReport.from_dict`` so Sunday filing-derived EPS / FCF / overlay
    flags survive the weekday rebuild instead of being zeroed.
    """
    # Ingest-improvement calls this before gap-fill batches; install the full hook
    # chain (peer manifest scope + SEC/Yahoo refresh) even when library inventory
    # was not imported in-process.
    install_gap_fill_peer_manifest_scope_guard()
    bundle_path = Path(bundle_path)
    repo_root = _repo_root_from_dashboard_bundle(bundle_path)
    try:
        bundle = read_json(bundle_path)
        if not isinstance(bundle, dict):
            raise ValueError(f"Expected object JSON at {bundle_path}")

        raw_reports = bundle.get("reports")
        if not isinstance(raw_reports, list) or not raw_reports:
            logger.warning("No reports in dashboard bundle — skipping overlay refresh")
            return 0

        output_dir = Path(output_dir or Path("output"))
        inferred = bundle_path.parent / "research"
        resolved_committed = committed_dir
        if resolved_committed is None and inferred.is_dir():
            resolved_committed = inferred
        documents = _load_research_documents(output_dir, bundle, committed_dir=resolved_committed)
        if not documents:
            logger.warning("No research documents available — skipping overlay refresh")
            return 0

        originals = [item for item in raw_reports if isinstance(item, dict)]
        reports = [_company_report_from_dict(item) for item in originals]
        updated = apply_research_overlay(reports, documents)
        research_root = resolved_committed if resolved_committed is not None else inferred
        stamped: list[dict[str, Any]] = []
        for original, report in zip(originals, updated, strict=False):
            payload = report.to_dict()
            stamped.append(
                stamp_p1_live_inputs(
                    original,
                    payload,
                    research_root=research_root if Path(research_root).is_dir() else None,
                )
            )
        bundle["reports"] = stamped
        # Ops freshness uses updated_at before run_at; overlay reconcile should not
        # leave latest.json looking a week stale after ingest-improvement.
        bundle["updated_at"] = datetime.now(UTC).isoformat()
        write_json(bundle_path, bundle, compact=True)
        return len(documents)
    finally:
        if repo_root is not None:
            _maybe_refresh_strategy_book_instruments(repo_root)


def refresh_paper_auto_reports(
    *,
    bundle_path: Path = Path("docs/data/latest.json"),
    output_dir: Path = Path("output"),
) -> Path:
    """
    Refresh research overlay for weekday paper automation.

    Updates the dashboard bundle when present; also writes ``email_reports.json``
    under ``output_dir`` when screen CSVs exist.
    """
    bundle_path = Path(bundle_path)
    output_dir = Path(output_dir)

    doc_count = 0
    if bundle_path.exists():
        doc_count = refresh_dashboard_bundle(bundle_path, output_dir=output_dir)

    signals_path = output_dir / "latest_signals.csv"
    if signals_path.exists():
        doc_count = max(doc_count, refresh_research_overlay(output_dir))

    return bundle_path if bundle_path.exists() else output_dir / "email_reports.json"


def install_gap_fill_peer_manifest_scope_guard() -> None:
    """Keep isolated gap-fill source dirs from refreshing committed research manifests.

    ``prepare_gap_fill_source_pack`` hooks call ``attach_peer_model_pass_table``.
    When ``sources_dir`` is a flat tmp folder (not ``…/research/{ticker}/sources``),
    the peer helper used to treat ``output_dir=None`` as permission to rewrite manifests
    under ``docs/data/research``. Scope those runs to the isolated dir instead.
    """
    from value_investor.scoring import peer_model_pass_table as ppt

    if getattr(install_gap_fill_peer_manifest_scope_guard, "_installed", False):
        return
    install_gap_fill_peer_manifest_scope_guard._installed = True

    original_attach = ppt.attach_peer_model_pass_table

    def attach_peer_model_pass_table_scoped(
        sources_dir: Path,
        ticker: str,
        *,
        sector: str | None = None,
        output_dir: Path | None = None,
        market: str | None = None,
    ) -> dict[str, Any]:
        if output_dir is None and ppt._output_dir_from_sources_dir(Path(sources_dir)) is None:
            output_dir = Path(sources_dir)
        return original_attach(
            sources_dir,
            ticker,
            sector=sector,
            output_dir=output_dir,
            market=market,
        )

    ppt.attach_peer_model_pass_table = attach_peer_model_pass_table_scoped
    original_ensure = ppt.ensure_gap_fill_peer_table_hooks
    if not getattr(original_ensure, "_sec_after_peer_installed", False):

        def ensure_gap_fill_peer_table_hooks_with_sec() -> None:
            original_ensure()
            install_gap_fill_library_cold_filing_bodies_hydrate_hook()
            install_gap_fill_sec_companyfacts_refresh_hook()
            install_gap_fill_uk_filing_bodies_refresh_hook()
            install_gap_fill_euro_filing_bodies_refresh_hook()
            install_gap_fill_asx_filing_bodies_refresh_hook()
            install_gap_fill_us_filing_bodies_refresh_hook()
            install_gap_fill_tsx_asia_filing_bodies_refresh_hook()
            install_gap_fill_ir_allowlist_filing_bodies_refresh_hook()
            install_gap_fill_library_earnings_growth_backfill_hook()
            install_gap_fill_ch_parse_quality_refresh_hook()
            install_catalogue_handoff_gap_fill_deepen_hook()

        ensure_gap_fill_peer_table_hooks_with_sec._sec_after_peer_installed = True  # type: ignore[attr-defined]
        ppt.ensure_gap_fill_peer_table_hooks = ensure_gap_fill_peer_table_hooks_with_sec

    ppt.ensure_gap_fill_peer_table_hooks()
    install_gap_fill_library_cold_filing_bodies_hydrate_hook()
    install_gap_fill_sec_companyfacts_refresh_hook()
    install_gap_fill_uk_filing_bodies_refresh_hook()
    install_gap_fill_euro_filing_bodies_refresh_hook()
    install_gap_fill_asx_filing_bodies_refresh_hook()
    install_gap_fill_us_filing_bodies_refresh_hook()
    install_gap_fill_tsx_asia_filing_bodies_refresh_hook()
    install_gap_fill_ir_allowlist_filing_bodies_refresh_hook()
    install_gap_fill_library_earnings_growth_backfill_hook()
    install_gap_fill_ch_parse_quality_refresh_hook()
    install_catalogue_handoff_gap_fill_deepen_hook()
    install_ingest_improvement_strategy_book_instrument_refresh_hook()


def _backfill_gate_fields_from_xbrl_extract(
    financials: dict[str, Any],
    source: dict[str, Any] | None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Fill gate-read income rows from cached XBRL profit when the vendor omitted them."""
    from value_investor.research.xbrl_annual_eps import (
        BASIC_EPS,
        BASIC_SHARES,
        DILUTED_EPS,
        DILUTED_SHARES,
        FILL_KEY,
        NET_INCOME_LABELS,
        PROFIT_FIELDS,
    )

    annual = (source or {}).get("annual") if isinstance(source, dict) else None
    if not isinstance(annual, dict) or not annual:
        return financials, []

    income = dict(financials.get("income_statement") or {})
    if not income:
        return financials, []

    entries: list[dict[str, Any]] = list(financials.get(FILL_KEY) or [])
    logged = {(str(e.get("year")), str(e.get("label"))) for e in entries if isinstance(e, dict)}
    changed = False

    def _usable(value: Any) -> bool:
        return isinstance(value, (int, float)) and value == value

    def _profit(row: dict[str, Any]) -> float | None:
        for key in PROFIT_FIELDS:
            value = row.get(key)
            if _usable(value):
                return float(value)
        return None

    for year, xbrl_row in annual.items():
        if not isinstance(xbrl_row, dict):
            continue
        row = income.get(str(year))
        if not isinstance(row, dict):
            continue
        if not any(_usable(row.get(label)) for label in NET_INCOME_LABELS):
            profit = _profit(xbrl_row)
            if profit is not None:
                row["Net Income Common Stockholders"] = profit
                entries.append(
                    {
                        "year": str(year),
                        "label": "Net Income Common Stockholders",
                        "value": profit,
                        "basis": "xbrl_profit_attributable",
                    }
                )
                changed = True
        profit = _profit(xbrl_row)
        if profit is not None:
            for eps_label, share_label in (
                (BASIC_EPS, BASIC_SHARES),
                (DILUTED_EPS, DILUTED_SHARES),
            ):
                eps = row.get(eps_label)
                if not _usable(eps) or _usable(row.get(share_label)):
                    continue
                shares = round(profit / float(eps))
                if shares <= 0:
                    continue
                row[share_label] = float(shares)
                key = (str(year), share_label)
                if key not in logged:
                    entries.append(
                        {
                            "year": str(year),
                            "label": share_label,
                            "value": float(shares),
                            "basis": "xbrl_derived_profit_over_eps",
                            "profit": profit,
                            "eps_label": eps_label,
                            "eps": float(eps),
                        }
                    )
                    logged.add(key)
                    changed = True

    if not changed:
        return financials, entries

    updated = dict(financials)
    updated["income_statement"] = income
    if entries:
        updated[FILL_KEY] = entries
    return updated, entries


def _refresh_gate_fields_on_sources(
    *,
    ticker: str,
    company_name: str,
    sources_dir: Path,
) -> dict[str, Any]:
    """Hydrate gate-read annual rows during ESEF / UK gap-fill when a new FY is thin."""
    from value_investor.quarterly_history_backfill import load_financials_dict
    from value_investor.research.xbrl_annual_eps import (
        load_xbrl_eps_source,
        reapply_from_source,
        refresh_xbrl_annual_eps,
    )
    from value_investor.storage import write_json
    from value_investor.vendor_row_carry_forward import gate_fields_missing

    sources_dir = Path(sources_dir)
    financials_path = sources_dir / "financials_annual.json"
    financials = load_financials_dict(financials_path)
    if not financials:
        return {"skipped": True, "note": "no_financials", "ticker": ticker}

    gap_before = gate_fields_missing(financials)
    if gap_before is None:
        return {"skipped": True, "note": "no_gate_field_gap", "ticker": ticker}

    out: dict[str, Any] = {
        "ticker": ticker,
        "skipped": False,
        "gap_before": gap_before,
    }

    results_text: dict[str, Any] | None = None
    try:
        from value_investor.research.xbrl_annual_eps import _refresh_results_text

        results_text = _refresh_results_text(sources_dir) or {"note": "skipped"}
    except Exception as exc:  # noqa: BLE001
        logger.warning("results_text_eps gap-fill refresh failed for %s: %s", ticker, exc)
        results_text = {"updated": False, "note": str(exc)}
    out["results_text_eps_refresh"] = results_text

    xbrl_refresh: dict[str, Any] | None = None
    try:
        xbrl_refresh = refresh_xbrl_annual_eps(
            ticker=ticker,
            sources_dir=sources_dir,
            company_name=company_name,
            force=True,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("XBRL annual EPS gap-fill refresh failed for %s: %s", ticker, exc)
        xbrl_refresh = {"note": str(exc), "network": False}
    out["xbrl_annual_eps_refresh"] = xbrl_refresh

    try:
        out["xbrl_reapply"] = reapply_from_source(sources_dir)
    except Exception as exc:  # noqa: BLE001
        out["xbrl_reapply"] = {"note": str(exc)}

    financials = load_financials_dict(financials_path) or financials
    before_backfill = financials
    financials, _ = _backfill_gate_fields_from_xbrl_extract(
        financials, load_xbrl_eps_source(sources_dir)
    )
    if financials != before_backfill:
        write_json(financials_path, financials, compact=True, compress=False)

    statement_refresh: dict[str, Any] | None = None
    try:
        from value_investor.ftse_statement_fetch import fetch_one_annual_statement

        fetched = fetch_one_annual_statement(
            ticker,
            sources_dir=sources_dir,
        )
        statement_refresh = {
            "dry_run": fetched.dry_run,
            "written": str(fetched.written) if fetched.written else None,
        }
    except Exception as exc:  # noqa: BLE001
        logger.warning("Yahoo annual statement gap-fill refresh failed for %s: %s", ticker, exc)
        statement_refresh = {"written": None, "note": str(exc)}
    out["yahoo_annual_statement_refresh"] = statement_refresh

    try:
        out["xbrl_reapply_after_yahoo"] = reapply_from_source(sources_dir)
    except Exception as exc:  # noqa: BLE001
        out["xbrl_reapply_after_yahoo"] = {"note": str(exc)}

    financials = load_financials_dict(financials_path) or financials
    before_backfill = financials
    financials, _ = _backfill_gate_fields_from_xbrl_extract(
        financials, load_xbrl_eps_source(sources_dir)
    )
    if financials != before_backfill:
        write_json(financials_path, financials, compact=True, compress=False)

    cashflow_refresh: dict[str, Any] | None = None
    try:
        from value_investor.research.filings import refresh_sources_yahoo_cashflow_metrics
        from value_investor.research.ingest import refresh_financials_cashflow_metrics

        refreshed = refresh_financials_cashflow_metrics(financials, sources_dir=sources_dir)
        if refreshed != financials:
            write_json(financials_path, refreshed, compact=True, compress=False)
            financials = refreshed
        cashflow_refresh = refresh_sources_yahoo_cashflow_metrics(
            ticker=ticker,
            sources_dir=sources_dir,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("Cash-flow metrics gap-fill refresh failed for %s: %s", ticker, exc)
        cashflow_refresh = {"updated": False, "note": str(exc)}
    out["cashflow_metrics_refresh"] = cashflow_refresh

    gap_after = gate_fields_missing(load_financials_dict(financials_path))
    out["gap_after"] = gap_after
    return out


def _annual_income_decline_revenue_gap(financials: dict[str, Any]) -> dict[str, Any] | None:
    """Return a gap dict when operating-decline annual revenue YoY is not evaluable after merge.

    Finding family ``106863a1d493d9f9`` (Annual income gaps for operating-decline P1):
    ASX library names such as ALK.AX often ship the latest FY with EPS only; gate-field
    carry-forward does not run without ``fiscal_years_first_fetched``, but decline still
    needs two revenue years.
    """
    from datetime import UTC, datetime

    from value_investor.operating_decline_gate import (
        REVENUE_LABELS,
        _label_candidates,
        _select_series,
    )
    from value_investor.research.annual_income_statement_merge import (
        merge_supplemental_annual_income_statement,
    )

    merged = merge_supplemental_annual_income_statement(
        _coerce_total_revenue_for_decline(financials)
    )
    income = merged.get("income_statement") or {}
    if not income:
        return {"why": "no_income_statement"}
    as_of = datetime.now(UTC).date()
    picked = _select_series(_label_candidates(income, REVENUE_LABELS, as_of), as_of)
    if picked is not None and picked[1][1] is not None:
        return None
    return {"why": "revenue_yoy_not_evaluable"}


def _coerce_total_revenue_for_decline(financials: dict[str, Any]) -> dict[str, Any]:
    """Copy ``Operating Revenue`` onto ``Total Revenue`` when the latter is missing.

    Yahoo ASX rows often use operating revenue on older FY keys while the latest year
    lands on ``Total Revenue`` only after refetch; decline ``_select_series`` needs one
    label across both years. Finding family ``106863a1d493d9f9``.
    """
    income = financials.get("income_statement")
    if not isinstance(income, dict):
        return financials

    def _usable(value: Any) -> bool:
        return isinstance(value, (int, float)) and value == value

    changed = False
    updated_income: dict[str, Any] = {}
    for year, row in income.items():
        if not isinstance(row, dict):
            updated_income[str(year)] = row
            continue
        patched = dict(row)
        if not _usable(patched.get("Total Revenue")) and _usable(patched.get("Operating Revenue")):
            patched["Total Revenue"] = float(patched["Operating Revenue"])
            changed = True
        updated_income[str(year)] = patched
    if not changed:
        return financials
    out = dict(financials)
    out["income_statement"] = updated_income
    return out


def _persist_annual_income_merge_if_changed(
    financials_path: Path,
    financials: dict[str, Any],
) -> dict[str, Any]:
    from value_investor.quarterly_history_backfill import load_financials_dict
    from value_investor.research.annual_income_statement_merge import (
        merge_supplemental_annual_income_statement,
    )
    from value_investor.storage import write_json

    financials = _coerce_total_revenue_for_decline(financials)
    merged = merge_supplemental_annual_income_statement(financials)
    prior = load_financials_dict(financials_path) or financials
    if merged.get("income_statement") != prior.get("income_statement") or (
        merged.get("annual_income_merged")
        and merged.get("annual_income_merged") != prior.get("annual_income_merged")
    ):
        write_json(financials_path, merged, compact=True, compress=False)
        return merged
    return financials


def _refresh_annual_income_decline_on_sources(
    *,
    ticker: str,
    sources_dir: Path,
) -> dict[str, Any]:
    """Re-fetch Yahoo annual rows when supplemental merge still lacks revenue YoY.

    Runs on ASX / euro / UK gap-closure batching; does not rememo or run the ESEF gate ladder.
    Finding family ``106863a1d493d9f9`` (Annual income gaps for operating-decline P1).
    """
    from value_investor.quarterly_history_backfill import load_financials_dict

    sources_dir = Path(sources_dir)
    financials_path = sources_dir / "financials_annual.json"
    financials = load_financials_dict(financials_path)
    if not financials:
        return {"skipped": True, "note": "no_financials", "ticker": ticker}

    gap_before = _annual_income_decline_revenue_gap(financials)
    if gap_before is None:
        return {"skipped": True, "note": "no_annual_income_decline_gap", "ticker": ticker}

    out: dict[str, Any] = {
        "ticker": ticker,
        "skipped": False,
        "gap_before": gap_before,
        "note": "annual_income_decline_refresh",
    }

    financials = _persist_annual_income_merge_if_changed(financials_path, financials)
    gap_before = _annual_income_decline_revenue_gap(financials)
    if gap_before is None:
        out["gap_after"] = None
        out["merge_only"] = True
        return out

    statement_refresh: dict[str, Any] | None = None
    try:
        from value_investor.ftse_statement_fetch import fetch_one_annual_statement

        fetched = fetch_one_annual_statement(
            ticker,
            sources_dir=sources_dir,
        )
        statement_refresh = {
            "dry_run": fetched.dry_run,
            "written": str(fetched.written) if fetched.written else None,
        }
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Yahoo annual statement annual-income gap-fill refresh failed for %s: %s",
            ticker,
            exc,
        )
        statement_refresh = {"written": None, "note": str(exc)}
    out["yahoo_annual_statement_refresh"] = statement_refresh

    financials = load_financials_dict(financials_path) or financials
    _persist_annual_income_merge_if_changed(financials_path, financials)
    out["gap_after"] = _annual_income_decline_revenue_gap(load_financials_dict(financials_path))
    return out


def install_gap_fill_library_cold_filing_bodies_hydrate_hook() -> None:
    """Copy cold-store filing bodies into gap-fill packs before regional refetch ladders.

    Installed innermost on ``prepare_gap_fill_source_pack`` so isolated ingest-improvement
    batching can thicken bodies when dual-write uploads fail or lag behind library ingest.
    Finding family ``3640c156c660adda`` (library cold dual-write workflow overdue).
    Finding family ``b19065ad1a3c35bb`` (library cold dual-write workflow failure).
    Finding family ``1c855b1331d7883f`` (Universe filing archive pack workflow failure).
    Finding family ``6b6e419465941688`` (Strategy book memo-ranking memo pass cut short):
    sibling library bind roots must hydrate before regional refetch on ingest-improvement.
    Finding family ``2cf58483b046652e`` (Memo cited sources not reproducible from git):
    library shard warm bodies (e.g. ASY.L, NWS.AX) must land before regional refetch.
    """
    if getattr(install_gap_fill_library_cold_filing_bodies_hydrate_hook, "_installed", False):
        return
    install_gap_fill_library_cold_filing_bodies_hydrate_hook._installed = True  # type: ignore[attr-defined]

    from value_investor.research import gap_fill_sources

    original_prepare = gap_fill_sources.prepare_gap_fill_source_pack
    if getattr(original_prepare, "_gap_fill_library_cold_hydrate_hook", False):
        return

    def _prepare_with_library_cold_hydrate(**kwargs: Any) -> dict[str, Any]:
        payload = original_prepare(**kwargs)
        ticker = str(kwargs.get("ticker") or "")
        market = kwargs.get("market")
        sources_dir = Path(kwargs["sources_dir"])
        company_name = str(kwargs.get("company_name") or "")

        library_hydrate = _gap_fill_hydrate_library_cold_filing_bodies(
            sources_dir=sources_dir,
            ticker=ticker,
            company_name=company_name,
            market=market,
        )
        archive_hydrate = _gap_fill_hydrate_universe_archive_filing_bodies(
            sources_dir=sources_dir,
            ticker=ticker,
            company_name=company_name,
            market=market,
        )
        if library_hydrate.get("skipped") and archive_hydrate.get("skipped"):
            return payload

        payload = dict(payload)
        if not library_hydrate.get("skipped"):
            payload["library_cold_body_hydrate"] = library_hydrate
        if not archive_hydrate.get("skipped"):
            payload["universe_archive_body_hydrate"] = archive_hydrate

        lib_materialized = int(library_hydrate.get("materialized") or 0)
        archive_materialized = int(archive_hydrate.get("materialized") or 0)
        materialized = lib_materialized + archive_materialized
        if materialized <= 0:
            return payload

        with_body_before = library_hydrate.get("with_body_before")
        if with_body_before is None:
            with_body_before = archive_hydrate.get("with_body_before")
        with_body_after = archive_hydrate.get("with_body_after")
        if with_body_after is None:
            with_body_after = library_hydrate.get("with_body_after")

        if archive_materialized > 0 and lib_materialized > 0:
            hydrate_note = "library_cold_and_universe_archive_body_hydrate"
        elif archive_materialized > 0:
            hydrate_note = "universe_archive_filing_bodies_hydrate"
        else:
            hydrate_note = "library_cold_filing_bodies_hydrate"

        payload["inventory"] = gap_fill_sources.inspect_local_sources(sources_dir)
        body = dict(payload.get("body_refetch") or {})
        if int(body.get("fetched") or 0) <= 0:
            payload["body_refetch"] = {
                **body,
                "fetched": materialized,
                "with_body_before": with_body_before,
                "with_body_after": with_body_after,
                "note": hydrate_note,
            }

        map_path = sources_dir / "gap_fill_source_map.json"
        resolved = resolve_json_path(map_path)
        if resolved is not None:
            try:
                source_map = read_json(resolved)
            except (OSError, ValueError, TypeError):
                source_map = dict(payload)
            else:
                source_map = dict(source_map)
            if not library_hydrate.get("skipped"):
                source_map["library_cold_body_hydrate"] = library_hydrate
            if not archive_hydrate.get("skipped"):
                source_map["universe_archive_body_hydrate"] = archive_hydrate
            source_map["inventory"] = payload["inventory"]
            if int((payload.get("body_refetch") or {}).get("fetched") or 0) == materialized:
                source_map["body_refetch"] = payload["body_refetch"]
            instructions = str(source_map.get("instructions") or "")
            extra = ""
            if "library_cold_body_hydrate" not in instructions:
                extra += (
                    " Compare library_cold_body_hydrate vs body_refetch when dual-write "
                    "lag leaves filing bodies only in cold S3 (observe-only)."
                )
            if "universe_archive_body_hydrate" not in instructions:
                extra += (
                    " Compare universe_archive_body_hydrate when archive-pack cold objects "
                    "exist but the nightly workflow timed out (observe-only)."
                )
            if extra:
                source_map["instructions"] = instructions.rstrip() + extra
            write_json(map_path, source_map, compact=False, compress=False)

        return payload

    _prepare_with_library_cold_hydrate._gap_fill_library_cold_hydrate_hook = True  # type: ignore[attr-defined]
    gap_fill_sources.prepare_gap_fill_source_pack = _prepare_with_library_cold_hydrate


def install_gap_fill_sec_companyfacts_refresh_hook() -> None:
    """Refresh filed fundamentals during gap-fill ``prepare_gap_fill_source_pack`` runs.

    US: SEC companyfacts and Yahoo cash-flow rows (eng-20261219-14).
    UK / ESEF: XBRL EPS, results text, Yahoo annual rewrite, and profit-derived share
    counts when gate-read rows are missing on a newly reported fiscal year
    (eng-20261219-11).
    """
    if getattr(install_gap_fill_sec_companyfacts_refresh_hook, "_installed", False):
        return
    install_gap_fill_sec_companyfacts_refresh_hook._installed = True  # type: ignore[attr-defined]

    from value_investor.research import gap_fill_sources

    original_prepare = gap_fill_sources.prepare_gap_fill_source_pack
    if getattr(original_prepare, "_gap_fill_sec_companyfacts_hook", False):
        return

    def _prepare_with_sec_companyfacts(**kwargs: Any) -> dict[str, Any]:
        payload = original_prepare(**kwargs)
        ticker = str(kwargs.get("ticker") or "")
        market = kwargs.get("market")
        sources_dir = Path(kwargs["sources_dir"])
        bucket = _gap_fill_market_bucket(market, ticker)
        if bucket != "us":
            if bucket in {"uk", "euro", "asx"}:
                gate_refresh = _refresh_gate_fields_on_sources(
                    ticker=ticker,
                    company_name=str(kwargs.get("company_name") or ""),
                    sources_dir=sources_dir,
                )
                annual_income_refresh: dict[str, Any] | None = None
                if _gap_fill_annual_income_decline_eligible(bucket):
                    annual_income_refresh = _refresh_annual_income_decline_on_sources(
                        ticker=ticker,
                        sources_dir=sources_dir,
                    )
                    if annual_income_refresh is not None and not annual_income_refresh.get(
                        "skipped"
                    ):
                        synced = _sync_gap_fill_financials_to_library(
                            sources_dir,
                            ticker=ticker,
                            market=market,
                        )
                        if synced:
                            annual_income_refresh = dict(annual_income_refresh)
                            annual_income_refresh["synced_library_financials"] = True
                if not gate_refresh.get("skipped") or (
                    annual_income_refresh is not None and not annual_income_refresh.get("skipped")
                ):
                    payload = dict(payload)
                    if not gate_refresh.get("skipped"):
                        payload["gate_fields_refresh"] = gate_refresh
                    if annual_income_refresh is not None and not annual_income_refresh.get(
                        "skipped"
                    ):
                        payload["annual_income_decline_refresh"] = annual_income_refresh
                    payload["inventory"] = gap_fill_sources.inspect_local_sources(sources_dir)
                    map_path = sources_dir / "gap_fill_source_map.json"
                    resolved = resolve_json_path(map_path)
                    if resolved is not None:
                        try:
                            source_map = read_json(resolved)
                        except (OSError, ValueError, TypeError):
                            source_map = dict(payload)
                        else:
                            source_map = dict(source_map)
                        if not gate_refresh.get("skipped"):
                            source_map["gate_fields_refresh"] = gate_refresh
                        if annual_income_refresh is not None and not annual_income_refresh.get(
                            "skipped"
                        ):
                            source_map["annual_income_decline_refresh"] = annual_income_refresh
                        source_map["inventory"] = payload["inventory"]
                        instructions = str(source_map.get("instructions") or "")
                        extra = ""
                        if "gate_fields_refresh" not in instructions and not gate_refresh.get(
                            "skipped"
                        ):
                            extra += (
                                " Review gate_fields_refresh.gap_after when the vendor "
                                "left gate-read rows empty on a newly reported fiscal year."
                            )
                        if (
                            "annual_income_decline_refresh" not in instructions
                            and annual_income_refresh is not None
                            and not annual_income_refresh.get("skipped")
                        ):
                            extra += (
                                " Review annual_income_decline_refresh.gap_after when Yahoo "
                                "annual rows still lack evaluable revenue YoY for decline."
                            )
                        if extra:
                            source_map["instructions"] = instructions.rstrip() + extra
                        write_json(map_path, source_map, compact=False, compress=False)
            return payload
        companyfacts_refresh: dict[str, Any] | None = None
        try:
            from value_investor.research.sec_companyfacts import refresh_sec_companyfacts_source

            companyfacts_refresh = refresh_sec_companyfacts_source(
                ticker=ticker,
                sources_dir=sources_dir,
            )
        except Exception as exc:  # noqa: BLE001 — gap-fill pack is still usable
            logger.warning("SEC companyfacts gap-fill refresh failed for %s: %s", ticker, exc)
            companyfacts_refresh = {"written": False, "ticker": ticker, "note": str(exc)}

        yahoo_refresh: dict[str, Any] | None = None
        try:
            from value_investor.research.filings import refresh_sources_yahoo_cashflow_metrics

            yahoo_refresh = refresh_sources_yahoo_cashflow_metrics(
                ticker=ticker,
                sources_dir=sources_dir,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Yahoo cash-flow gap-fill refresh failed for %s: %s", ticker, exc)
            yahoo_refresh = {"updated": False, "ticker": ticker, "note": str(exc)}

        payload = dict(payload)
        payload["sec_companyfacts_refresh"] = companyfacts_refresh
        payload["yahoo_cashflow_metrics_refresh"] = yahoo_refresh
        payload["inventory"] = gap_fill_sources.inspect_local_sources(sources_dir)

        map_path = sources_dir / "gap_fill_source_map.json"
        resolved = resolve_json_path(map_path)
        if resolved is not None:
            try:
                source_map = read_json(resolved)
            except (OSError, ValueError, TypeError):
                source_map = dict(payload)
            else:
                source_map = dict(source_map)
            source_map["sec_companyfacts_refresh"] = companyfacts_refresh
            source_map["yahoo_cashflow_metrics_refresh"] = yahoo_refresh
            source_map["inventory"] = payload["inventory"]
            instructions = str(source_map.get("instructions") or "")
            if "sec_companyfacts_refresh" not in instructions:
                source_map["instructions"] = (
                    instructions.rstrip()
                    + " Compare sec_companyfacts_refresh vs yahoo_cashflow_metrics_refresh "
                    "when FCF basis diverges on US buy-tier names."
                )
            write_json(map_path, source_map, compact=False, compress=False)

        return payload

    _prepare_with_sec_companyfacts._gap_fill_sec_companyfacts_hook = True  # type: ignore[attr-defined]
    gap_fill_sources.prepare_gap_fill_source_pack = _prepare_with_sec_companyfacts


def install_gap_fill_uk_filing_bodies_refresh_hook() -> None:
    """Re-run UK primary body refetch and screen cash-flow refresh on gap-fill packs.

    ``ingest_research_sources`` / ingest-improvement deepen already run
    ``refetch_uk_primary_filing_bodies`` and ``refresh_sources_yahoo_cashflow_metrics``;
    gap-closure and thin-body ``prepare_gap_fill_source_pack`` paths often stop after the
    first pack build. Finding family ``5fb2c7a3f7da0571`` (FTSE decision-input utilization):
    hydrate filing bodies and ``screen_inputs_refreshed_at`` without rememo spray.
    Finding family ``050eff914ba08e5a`` (FTSE library ladder workflow): retry primary
    refetch when the first pack still reports ``fetched`` 0 so ingest-improvement dry
    runs can thicken bodies without rememo spray.
    """
    if getattr(install_gap_fill_uk_filing_bodies_refresh_hook, "_installed", False):
        return

    from value_investor.research import gap_fill_sources

    original_prepare = gap_fill_sources.prepare_gap_fill_source_pack
    if getattr(original_prepare, "_gap_fill_uk_filing_bodies_hook", False):
        install_gap_fill_uk_filing_bodies_refresh_hook._installed = True  # type: ignore[attr-defined]
        return

    def _prepare_with_uk_filing_bodies(**kwargs: Any) -> dict[str, Any]:
        payload = original_prepare(**kwargs)
        ticker = str(kwargs.get("ticker") or "")
        market = kwargs.get("market")
        if _gap_fill_market_bucket(market, ticker) != "uk":
            return payload

        sources_dir = Path(kwargs["sources_dir"])
        company_name = str(kwargs.get("company_name") or "")
        filings_dir = sources_dir / "filings"

        uk_refresh: dict[str, Any] | None = None
        try:
            from value_investor.research.filings import (
                reconcile_filings_index_body_flags,
                refetch_uk_primary_filing_bodies,
            )

            # Full ``prepare_gap_fill_source_pack`` already ran UK primary refetch when it
            # fetched bodies; gap-closure may still be thin and needs a second pass.
            if _gap_fill_retry_uk_primary_body_refresh(payload, filings_dir=filings_dir):
                uk_refresh = refetch_uk_primary_filing_bodies(
                    filings_dir,
                    ticker=ticker,
                    company_name=company_name,
                    max_bodies=20,
                )
            else:
                uk_refresh = dict(payload.get("body_refetch") or {})
                uk_refresh.setdefault("ticker", ticker)
                uk_refresh.setdefault("note", "refetch_uk_primary_filing_bodies")
            reconcile_filings_index_body_flags(
                filings_dir,
                company_name=company_name,
                ticker=ticker,
            )
        except Exception as exc:  # noqa: BLE001 — gap-fill pack is still usable
            logger.warning("UK primary body gap-fill refresh failed for %s: %s", ticker, exc)
            uk_refresh = {"fetched": 0, "ticker": ticker, "note": str(exc)}

        yahoo_refresh: dict[str, Any] | None = None
        try:
            from value_investor.research.filings import refresh_sources_yahoo_cashflow_metrics

            yahoo_refresh = refresh_sources_yahoo_cashflow_metrics(
                ticker=ticker,
                sources_dir=sources_dir,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Yahoo cash-flow gap-fill refresh failed for %s: %s", ticker, exc)
            yahoo_refresh = {"updated": False, "ticker": ticker, "note": str(exc)}

        payload = dict(payload)
        payload["uk_primary_body_refresh"] = uk_refresh
        payload["yahoo_cashflow_metrics_refresh"] = yahoo_refresh
        if int((uk_refresh or {}).get("fetched") or 0) > 0:
            payload["body_refetch"] = uk_refresh
        payload["inventory"] = gap_fill_sources.inspect_local_sources(sources_dir)

        map_path = sources_dir / "gap_fill_source_map.json"
        resolved = resolve_json_path(map_path)
        if resolved is not None:
            try:
                source_map = read_json(resolved)
            except (OSError, ValueError, TypeError):
                source_map = dict(payload)
            else:
                source_map = dict(source_map)
            source_map["uk_primary_body_refresh"] = uk_refresh
            source_map["yahoo_cashflow_metrics_refresh"] = yahoo_refresh
            source_map["inventory"] = payload["inventory"]
            if int((uk_refresh or {}).get("fetched") or 0) > 0:
                source_map["body_refetch"] = uk_refresh
            instructions = str(source_map.get("instructions") or "")
            if "uk_primary_body_refresh" not in instructions:
                source_map["instructions"] = (
                    instructions.rstrip()
                    + " Compare uk_primary_body_refresh vs yahoo_cashflow_metrics_refresh "
                    "when refreshing FTSE holdings/buy-tier decision inputs (observe-only)."
                )
            write_json(map_path, source_map, compact=False, compress=False)

        return payload

    _prepare_with_uk_filing_bodies._gap_fill_uk_filing_bodies_hook = True  # type: ignore[attr-defined]
    gap_fill_sources.prepare_gap_fill_source_pack = _prepare_with_uk_filing_bodies
    install_gap_fill_uk_filing_bodies_refresh_hook._installed = True  # type: ignore[attr-defined]


def install_gap_fill_euro_filing_bodies_refresh_hook() -> None:
    """Euro primary body refetch on gap-fill packs for catalogue and library euro.

    Trading 212 catalogue handoffs ingest with Yahoo tickers only
    (``default_full_ingest``).     Library ``euro_depth`` ingest sets ``market`` but ``prepare_gap_fill_source_pack``
    still skips ``refetch_euro_filings_primary_bodies``.
    Retry when ``body_refetch.fetched`` is zero so ingest-improvement can deepen
    bodies without overwriting a successful prepare pass (PR 1663). Finding family
    ``b1066e93dab98831`` (euro library ingest loop overdue): same ladder batching.
    Finding family ``3914be657a107a3a`` (T212 catalogue refresh workflow failure):
    suffix/class-share bucket inference keeps handoffs on this path when the weekly
    catalogue workflow fails. Finding family ``9a35e3633b34cb6f`` (Catalogue handoff deepen
    no-progress): retry euro primary after partial missing-body prepare on catalogue handoffs.
    """
    if getattr(install_gap_fill_euro_filing_bodies_refresh_hook, "_installed", False):
        return
    install_gap_fill_euro_filing_bodies_refresh_hook._installed = True  # type: ignore[attr-defined]

    from value_investor.research import gap_fill_sources

    original_prepare = gap_fill_sources.prepare_gap_fill_source_pack
    if getattr(original_prepare, "_gap_fill_euro_filing_bodies_hook", False):
        return

    def _prepare_with_euro_filing_bodies(**kwargs: Any) -> dict[str, Any]:
        payload = original_prepare(**kwargs)
        ticker = str(kwargs.get("ticker") or "")
        market = kwargs.get("market")
        if not _gap_fill_euro_filing_bodies_eligible(market, ticker):
            return payload

        sources_dir = Path(kwargs["sources_dir"])
        company_name = str(kwargs.get("company_name") or "")
        filings_dir = sources_dir / "filings"

        euro_refresh: dict[str, Any] | None = None
        try:
            from value_investor.research.filings import (
                reconcile_filings_index_body_flags,
                refetch_euro_filings_primary_bodies,
                refresh_sources_yahoo_cashflow_metrics,
            )

            if _gap_fill_retry_euro_primary_body_refresh(
                payload,
                market=market,
                ticker=ticker,
                filings_dir=filings_dir,
            ):
                euro_refresh = refetch_euro_filings_primary_bodies(
                    filings_dir,
                    ticker=ticker,
                    company_name=company_name,
                    max_bodies=20,
                )
            else:
                euro_refresh = dict(
                    payload.get("euro_primary_body_refresh") or payload.get("body_refetch") or {}
                )
                euro_refresh.setdefault("ticker", ticker)
                euro_refresh.setdefault("note", "refetch_euro_filings_primary_bodies")
            reconcile_filings_index_body_flags(
                filings_dir,
                company_name=company_name,
                ticker=ticker,
            )
        except Exception as exc:  # noqa: BLE001 — gap-fill pack is still usable
            logger.warning("Euro primary body gap-fill refresh failed for %s: %s", ticker, exc)
            euro_refresh = {"fetched": 0, "ticker": ticker, "note": str(exc)}

        yahoo_refresh: dict[str, Any] | None = None
        try:
            from value_investor.research.filings import refresh_sources_yahoo_cashflow_metrics

            yahoo_refresh = refresh_sources_yahoo_cashflow_metrics(
                ticker=ticker,
                sources_dir=sources_dir,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Yahoo cash-flow gap-fill refresh failed for %s: %s", ticker, exc)
            yahoo_refresh = {"updated": False, "ticker": ticker, "note": str(exc)}

        payload = dict(payload)
        payload["euro_primary_body_refresh"] = euro_refresh
        payload["yahoo_cashflow_metrics_refresh"] = yahoo_refresh
        if int((euro_refresh or {}).get("fetched") or 0) > 0:
            payload["body_refetch"] = euro_refresh
        payload["inventory"] = gap_fill_sources.inspect_local_sources(sources_dir)

        map_path = sources_dir / "gap_fill_source_map.json"
        resolved = resolve_json_path(map_path)
        if resolved is not None:
            try:
                source_map = read_json(resolved)
            except (OSError, ValueError, TypeError):
                source_map = dict(payload)
            else:
                source_map = dict(source_map)
            source_map["euro_primary_body_refresh"] = euro_refresh
            source_map["yahoo_cashflow_metrics_refresh"] = yahoo_refresh
            source_map["inventory"] = payload["inventory"]
            if int((euro_refresh or {}).get("fetched") or 0) > 0:
                source_map["body_refetch"] = euro_refresh
            instructions = str(source_map.get("instructions") or "")
            if "euro_primary_body_refresh" not in instructions:
                source_map["instructions"] = (
                    instructions.rstrip()
                    + " Compare euro_primary_body_refresh vs yahoo_cashflow_metrics_refresh "
                    "when deepening T212 catalogue buy-tier filing bodies (observe-only)."
                )
            write_json(map_path, source_map, compact=False, compress=False)

        return payload

    _prepare_with_euro_filing_bodies._gap_fill_euro_filing_bodies_hook = True  # type: ignore[attr-defined]
    gap_fill_sources.prepare_gap_fill_source_pack = _prepare_with_euro_filing_bodies


def _refetch_asx_exchange_filing_bodies(
    filings_dir: Path,
    *,
    ticker: str,
    company_name: str,
    sources_dir: Path,
    market: str | None,
    max_bodies: int = 20,
) -> dict[str, Any]:
    """Re-ingest ASX announcements then deepen bodies (exchange_filings_full ladder)."""
    from value_investor.research.filings import (
        ingest_filings,
        prune_orphaned_filing_bodies,
        reconcile_filings_index_body_flags,
        refetch_missing_filing_bodies,
        refetch_residual_filing_bodies,
    )

    ingest_filings(
        ticker=ticker,
        company_name=company_name,
        sources_dir=sources_dir,
        market=market,
        deepen_history=True,
    )
    reconcile_filings_index_body_flags(
        filings_dir,
        company_name=company_name,
        ticker=ticker,
    )
    residual = refetch_residual_filing_bodies(
        filings_dir,
        ticker=ticker,
        company_name=company_name,
        max_bodies=max_bodies,
    )
    missing = refetch_missing_filing_bodies(filings_dir, max_bodies=max_bodies)
    prune_orphaned_filing_bodies(filings_dir)
    before = int(missing.get("with_body_before") or residual.get("with_body_before") or 0)
    after = int(missing.get("with_body_after") or residual.get("with_body_after") or before)
    fetched = int(residual.get("fetched") or 0) + int(missing.get("fetched") or 0)
    return {
        "attempted": int(residual.get("attempted") or 0) + int(missing.get("attempted") or 0),
        "fetched": fetched,
        "with_body_before": before,
        "with_body_after": after,
        "residual": residual,
        "missing_refetch": missing,
        "ticker": ticker,
        "note": "refetch_asx_exchange_filing_bodies",
    }


def install_gap_fill_asx_filing_bodies_refresh_hook() -> None:
    """ASX announcement body refetch on gap-fill packs for asx200 library deepen.

    ``prepare_gap_fill_source_pack`` only runs generic ``refetch_missing_filing_bodies``;
    gap-closure batching needs a second pass that re-ingests the Markit announcement feed
    then residual body download (``exchange_filings_full``). Finding family
    ``7ab91c91d4840e7a`` (data_self_heal ingest lane): same hook chain as UK/euro so
    ingest-improvement dry runs thicken bodies without rememo spray.
    Finding family ``afa8f40f7e8d96df`` (Automation scheduling needs attention): P1
    ``IMD.AX`` filing bodies when factory ingest loops lag. Re-wraps ``prepare`` when
    test isolation reloads ``gap_fill_sources`` but leaves ``_installed`` set (eng-20270101-07).
    """
    from value_investor.research import gap_fill_sources

    original_prepare = gap_fill_sources.prepare_gap_fill_source_pack
    if getattr(original_prepare, "_gap_fill_asx_filing_bodies_hook", False):
        install_gap_fill_asx_filing_bodies_refresh_hook._installed = True  # type: ignore[attr-defined]
        return

    def _prepare_with_asx_filing_bodies(**kwargs: Any) -> dict[str, Any]:
        payload = original_prepare(**kwargs)
        ticker = str(kwargs.get("ticker") or "")
        market = kwargs.get("market")
        if _gap_fill_market_bucket(market, ticker) != "asx":
            return payload

        sources_dir = Path(kwargs["sources_dir"])
        company_name = str(kwargs.get("company_name") or "")
        filings_dir = sources_dir / "filings"

        asx_refresh: dict[str, Any] | None = None
        try:
            if _gap_fill_retry_exchange_filing_bodies_refresh(
                payload,
                ladder_note="refetch_asx_exchange_filing_bodies",
                refresh_key="asx_exchange_body_refresh",
                filings_dir=filings_dir,
            ):
                asx_refresh = _refetch_asx_exchange_filing_bodies(
                    filings_dir,
                    ticker=ticker,
                    company_name=company_name,
                    sources_dir=sources_dir,
                    market=market,
                    max_bodies=20,
                )
            else:
                asx_refresh = dict(
                    payload.get("asx_exchange_body_refresh") or payload.get("body_refetch") or {}
                )
                asx_refresh.setdefault("ticker", ticker)
                asx_refresh.setdefault("note", "refetch_asx_exchange_filing_bodies")
        except Exception as exc:  # noqa: BLE001 — gap-fill pack is still usable
            logger.warning("ASX exchange body gap-fill refresh failed for %s: %s", ticker, exc)
            asx_refresh = {"fetched": 0, "ticker": ticker, "note": str(exc)}

        yahoo_refresh: dict[str, Any] | None = None
        try:
            from value_investor.research.filings import refresh_sources_yahoo_cashflow_metrics

            yahoo_refresh = refresh_sources_yahoo_cashflow_metrics(
                ticker=ticker,
                sources_dir=sources_dir,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Yahoo cash-flow gap-fill refresh failed for %s: %s", ticker, exc)
            yahoo_refresh = {"updated": False, "ticker": ticker, "note": str(exc)}

        payload = dict(payload)
        payload["asx_exchange_body_refresh"] = asx_refresh
        payload["yahoo_cashflow_metrics_refresh"] = yahoo_refresh
        if int((asx_refresh or {}).get("fetched") or 0) > 0:
            payload["body_refetch"] = asx_refresh
        payload["inventory"] = gap_fill_sources.inspect_local_sources(sources_dir)

        map_path = sources_dir / "gap_fill_source_map.json"
        resolved = resolve_json_path(map_path)
        if resolved is not None:
            try:
                source_map = read_json(resolved)
            except (OSError, ValueError, TypeError):
                source_map = dict(payload)
            else:
                source_map = dict(source_map)
            source_map["asx_exchange_body_refresh"] = asx_refresh
            source_map["yahoo_cashflow_metrics_refresh"] = yahoo_refresh
            source_map["inventory"] = payload["inventory"]
            if int((asx_refresh or {}).get("fetched") or 0) > 0:
                source_map["body_refetch"] = asx_refresh
            instructions = str(source_map.get("instructions") or "")
            if "asx_exchange_body_refresh" not in instructions:
                source_map["instructions"] = (
                    instructions.rstrip()
                    + " Compare asx_exchange_body_refresh vs yahoo_cashflow_metrics_refresh "
                    "when deepening asx200 buy-tier announcement bodies (observe-only)."
                )
            write_json(map_path, source_map, compact=False, compress=False)

        return payload

    _prepare_with_asx_filing_bodies._gap_fill_asx_filing_bodies_hook = True  # type: ignore[attr-defined]
    gap_fill_sources.prepare_gap_fill_source_pack = _prepare_with_asx_filing_bodies
    install_gap_fill_asx_filing_bodies_refresh_hook._installed = True  # type: ignore[attr-defined]


def _refetch_us_exchange_filing_bodies(
    filings_dir: Path,
    *,
    ticker: str,
    company_name: str,
    sources_dir: Path,
    market: str | None,
    max_bodies: int = 20,
) -> dict[str, Any]:
    """Re-ingest SEC EDGAR index rows then deepen residual bodies (exchange_filings_full)."""
    from value_investor.research.filings import (
        ingest_filings,
        prune_orphaned_filing_bodies,
        reconcile_filings_index_body_flags,
        refetch_missing_filing_bodies,
        refetch_residual_filing_bodies,
    )

    ingest_filings(
        ticker=ticker,
        company_name=company_name,
        sources_dir=sources_dir,
        market=market,
        deepen_history=True,
    )
    reconcile_filings_index_body_flags(
        filings_dir,
        company_name=company_name,
        ticker=ticker,
    )
    residual = refetch_residual_filing_bodies(
        filings_dir,
        ticker=ticker,
        company_name=company_name,
        max_bodies=max_bodies,
    )
    missing = refetch_missing_filing_bodies(filings_dir, max_bodies=max_bodies)
    prune_orphaned_filing_bodies(filings_dir)
    before = int(missing.get("with_body_before") or residual.get("with_body_before") or 0)
    after = int(missing.get("with_body_after") or residual.get("with_body_after") or before)
    fetched = int(residual.get("fetched") or 0) + int(missing.get("fetched") or 0)
    return {
        "attempted": int(residual.get("attempted") or 0) + int(missing.get("attempted") or 0),
        "fetched": fetched,
        "with_body_before": before,
        "with_body_after": after,
        "residual": residual,
        "missing_refetch": missing,
        "ticker": ticker,
        "note": "refetch_us_exchange_filing_bodies",
    }


def install_gap_fill_us_filing_bodies_refresh_hook() -> None:
    """US EDGAR body refetch on gap-fill packs for sp500 / nasdaq library names.

    ``prepare_gap_fill_source_pack`` only runs ``refetch_missing_filing_bodies``;
    gap-closure batching needs a second pass that re-ingests EDGAR submissions then
    residual HTML/PDF download (``exchange_filings_full``). Finding family
    ``fbde8d7756d7d265`` (memo model comparison workflow overdue): frozen manifest
    names include US library tickers whose comparison memos cite ``filings/bodies/``.
    Finding family ``a53db6458ccfa100`` (memo model comparison workflow failure):
    same hook chain as UK/euro/asx so ingest-improvement dry runs thicken bodies
    without rememo spray.
    """
    if getattr(install_gap_fill_us_filing_bodies_refresh_hook, "_installed", False):
        return
    install_gap_fill_us_filing_bodies_refresh_hook._installed = True  # type: ignore[attr-defined]

    from value_investor.research import gap_fill_sources

    original_prepare = gap_fill_sources.prepare_gap_fill_source_pack
    if getattr(original_prepare, "_gap_fill_us_filing_bodies_hook", False):
        return

    def _prepare_with_us_filing_bodies(**kwargs: Any) -> dict[str, Any]:
        payload = original_prepare(**kwargs)
        ticker = str(kwargs.get("ticker") or "")
        market = kwargs.get("market")
        if _gap_fill_market_bucket(market, ticker) != "us":
            return payload

        sources_dir = Path(kwargs["sources_dir"])
        company_name = str(kwargs.get("company_name") or "")
        filings_dir = sources_dir / "filings"

        us_refresh: dict[str, Any] | None = None
        try:
            if _gap_fill_retry_us_exchange_body_refresh(payload, filings_dir=filings_dir):
                us_refresh = _refetch_us_exchange_filing_bodies(
                    filings_dir,
                    ticker=ticker,
                    company_name=company_name,
                    sources_dir=sources_dir,
                    market=market,
                    max_bodies=20,
                )
            else:
                us_refresh = dict(
                    payload.get("us_exchange_body_refresh") or payload.get("body_refetch") or {}
                )
                us_refresh.setdefault("ticker", ticker)
                us_refresh.setdefault("note", "refetch_us_exchange_filing_bodies")
        except Exception as exc:  # noqa: BLE001 — gap-fill pack is still usable
            logger.warning("US exchange body gap-fill refresh failed for %s: %s", ticker, exc)
            us_refresh = {"fetched": 0, "ticker": ticker, "note": str(exc)}

        yahoo_refresh: dict[str, Any] | None = None
        try:
            from value_investor.research.filings import refresh_sources_yahoo_cashflow_metrics

            yahoo_refresh = refresh_sources_yahoo_cashflow_metrics(
                ticker=ticker,
                sources_dir=sources_dir,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Yahoo cash-flow gap-fill refresh failed for %s: %s", ticker, exc)
            yahoo_refresh = {"updated": False, "ticker": ticker, "note": str(exc)}

        payload = dict(payload)
        payload["us_exchange_body_refresh"] = us_refresh
        payload["yahoo_cashflow_metrics_refresh"] = yahoo_refresh
        if int((us_refresh or {}).get("fetched") or 0) > 0:
            payload["body_refetch"] = us_refresh
        payload["inventory"] = gap_fill_sources.inspect_local_sources(sources_dir)

        map_path = sources_dir / "gap_fill_source_map.json"
        resolved = resolve_json_path(map_path)
        if resolved is not None:
            try:
                source_map = read_json(resolved)
            except (OSError, ValueError, TypeError):
                source_map = dict(payload)
            else:
                source_map = dict(source_map)
            source_map["us_exchange_body_refresh"] = us_refresh
            source_map["yahoo_cashflow_metrics_refresh"] = yahoo_refresh
            source_map["inventory"] = payload["inventory"]
            if int((us_refresh or {}).get("fetched") or 0) > 0:
                source_map["body_refetch"] = us_refresh
            instructions = str(source_map.get("instructions") or "")
            if "us_exchange_body_refresh" not in instructions:
                source_map["instructions"] = (
                    instructions.rstrip()
                    + " Compare us_exchange_body_refresh vs yahoo_cashflow_metrics_refresh "
                    "when deepening sp500/nasdaq comparison-manifest filing bodies (observe-only)."
                )
            write_json(map_path, source_map, compact=False, compress=False)

        return payload

    _prepare_with_us_filing_bodies._gap_fill_us_filing_bodies_hook = True  # type: ignore[attr-defined]
    gap_fill_sources.prepare_gap_fill_source_pack = _prepare_with_us_filing_bodies


def _refetch_exchange_filings_full_bodies(
    filings_dir: Path,
    *,
    ticker: str,
    company_name: str,
    sources_dir: Path,
    market: str | None,
    max_bodies: int,
    note: str,
) -> dict[str, Any]:
    """Re-ingest exchange filings then deepen bodies (exchange_filings_full ladder).

    Finding family ``afa8f40f7e8d96df`` (Automation scheduling needs attention): Asia gap-closure
    must re-run ``ensure_hkex_direct_filings_ingested`` on the exchange ladder, not only on the
    thin ``prepare`` pass, so ``1093.HK`` / ``1109.HK`` pins deepen when ingest loops were behind.
    """
    from value_investor.research.filings import (
        ensure_hkex_direct_filings_ingested,
        ingest_filings,
        prune_orphaned_filing_bodies,
        reconcile_filings_index_body_flags,
        refetch_missing_filing_bodies,
        refetch_residual_filing_bodies,
    )

    hkex_ensure: dict[str, Any] = {}
    if _gap_fill_market_bucket(market, ticker) == "asia":
        hkex_ensure = ensure_hkex_direct_filings_ingested(
            sources_dir,
            ticker=ticker,
            company_name=company_name,
            market=market,
            deepen_history=True,
        )

    ingest_filings(
        ticker=ticker,
        company_name=company_name,
        sources_dir=sources_dir,
        market=market,
        deepen_history=True,
    )
    reconcile_filings_index_body_flags(
        filings_dir,
        company_name=company_name,
        ticker=ticker,
    )
    residual = refetch_residual_filing_bodies(
        filings_dir,
        ticker=ticker,
        company_name=company_name,
        max_bodies=max_bodies,
    )
    missing = refetch_missing_filing_bodies(filings_dir, max_bodies=max_bodies)
    prune_orphaned_filing_bodies(filings_dir)
    before = int(
        hkex_ensure.get("with_body_before")
        or missing.get("with_body_before")
        or residual.get("with_body_before")
        or 0
    )
    after = int(missing.get("with_body_after") or residual.get("with_body_after") or before)
    hkex_fetched = int(hkex_ensure.get("fetched") or 0)
    fetched = hkex_fetched + int(residual.get("fetched") or 0) + int(missing.get("fetched") or 0)
    result: dict[str, Any] = {
        "attempted": int(residual.get("attempted") or 0) + int(missing.get("attempted") or 0),
        "fetched": fetched,
        "with_body_before": before,
        "with_body_after": after,
        "residual": residual,
        "missing_refetch": missing,
        "ticker": ticker,
        "note": note,
    }
    if hkex_ensure:
        result["hkex_ensure"] = hkex_ensure
    return result


def _refetch_tsx_exchange_filing_bodies(
    filings_dir: Path,
    *,
    ticker: str,
    company_name: str,
    sources_dir: Path,
    market: str | None,
    max_bodies: int = 20,
) -> dict[str, Any]:
    return _refetch_exchange_filings_full_bodies(
        filings_dir,
        ticker=ticker,
        company_name=company_name,
        sources_dir=sources_dir,
        market=market,
        max_bodies=max_bodies,
        note="refetch_tsx_exchange_filing_bodies",
    )


def _refetch_asia_exchange_filing_bodies(
    filings_dir: Path,
    *,
    ticker: str,
    company_name: str,
    sources_dir: Path,
    market: str | None,
    max_bodies: int = 20,
) -> dict[str, Any]:
    return _refetch_exchange_filings_full_bodies(
        filings_dir,
        ticker=ticker,
        company_name=company_name,
        sources_dir=sources_dir,
        market=market,
        max_bodies=max_bodies,
        note="refetch_asia_exchange_filing_bodies",
    )


def install_gap_fill_tsx_asia_filing_bodies_refresh_hook() -> None:
    """TSX / hang_seng library body refetch on gap-fill packs for library ingest shards.

    ``prepare_gap_fill_source_pack`` only runs ``refetch_missing_filing_bodies``;
    gap-closure batching needs a second pass that re-ingests exchange filings then
    residual body download (``exchange_filings_full``). Finding family
    ``afa8f40f7e8d96df`` (Automation scheduling needs attention): P1 ``filing_bodies``
    gaps on ``MRU.TO``, ``1109.HK``, and ``1093.HK`` skipped the regional hook chain while factory
    ingest loops were behind; Sunday ingest-improvement dry runs can deepen bodies without
    rememo spray. Re-wraps ``prepare`` when autouse test isolation reloads the module but
    leaves ``_installed`` set (eng-20261229-06).
    """
    from value_investor.research import gap_fill_sources

    prepare = gap_fill_sources.prepare_gap_fill_source_pack
    if getattr(prepare, "_gap_fill_tsx_asia_filing_bodies_hook", False):
        install_gap_fill_tsx_asia_filing_bodies_refresh_hook._installed = True  # type: ignore[attr-defined]
        return

    original_prepare = prepare

    def _prepare_with_tsx_asia_filing_bodies(**kwargs: Any) -> dict[str, Any]:
        payload = original_prepare(**kwargs)
        ticker = str(kwargs.get("ticker") or "")
        market = kwargs.get("market")
        bucket = _gap_fill_market_bucket(market, ticker)
        if bucket not in _GAP_FILL_TSX_ASIA_BUCKETS:
            return payload

        sources_dir = Path(kwargs["sources_dir"])
        company_name = str(kwargs.get("company_name") or "")
        filings_dir = sources_dir / "filings"
        refresh_key = (
            "tsx_exchange_body_refresh" if bucket == "tsx" else "asia_exchange_body_refresh"
        )

        exchange_refresh: dict[str, Any] | None = None
        try:
            ladder_note = (
                "refetch_tsx_exchange_filing_bodies"
                if bucket == "tsx"
                else "refetch_asia_exchange_filing_bodies"
            )
            if _gap_fill_retry_exchange_filing_bodies_refresh(
                payload,
                ladder_note=ladder_note,
                refresh_key=refresh_key,
                filings_dir=filings_dir,
            ):
                refetch = (
                    _refetch_tsx_exchange_filing_bodies
                    if bucket == "tsx"
                    else _refetch_asia_exchange_filing_bodies
                )
                exchange_refresh = refetch(
                    filings_dir,
                    ticker=ticker,
                    company_name=company_name,
                    sources_dir=sources_dir,
                    market=market,
                    max_bodies=20,
                )
            else:
                exchange_refresh = dict(
                    payload.get(refresh_key) or payload.get("body_refetch") or {}
                )
                exchange_refresh.setdefault("ticker", ticker)
                exchange_refresh.setdefault("note", ladder_note)
        except Exception as exc:  # noqa: BLE001 — gap-fill pack is still usable
            logger.warning("TSX/Asia exchange body gap-fill refresh failed for %s: %s", ticker, exc)
            exchange_refresh = {"fetched": 0, "ticker": ticker, "note": str(exc)}

        yahoo_refresh: dict[str, Any] | None = None
        try:
            from value_investor.research.filings import refresh_sources_yahoo_cashflow_metrics

            yahoo_refresh = refresh_sources_yahoo_cashflow_metrics(
                ticker=ticker,
                sources_dir=sources_dir,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Yahoo cash-flow gap-fill refresh failed for %s: %s", ticker, exc)
            yahoo_refresh = {"updated": False, "ticker": ticker, "note": str(exc)}

        payload = dict(payload)
        payload[refresh_key] = exchange_refresh
        payload["yahoo_cashflow_metrics_refresh"] = yahoo_refresh
        if int((exchange_refresh or {}).get("fetched") or 0) > 0:
            payload["body_refetch"] = exchange_refresh
        payload["inventory"] = gap_fill_sources.inspect_local_sources(sources_dir)

        map_path = sources_dir / "gap_fill_source_map.json"
        resolved = resolve_json_path(map_path)
        if resolved is not None:
            try:
                source_map = read_json(resolved)
            except (OSError, ValueError, TypeError):
                source_map = dict(payload)
            else:
                source_map = dict(source_map)
            source_map[refresh_key] = exchange_refresh
            source_map["yahoo_cashflow_metrics_refresh"] = yahoo_refresh
            source_map["inventory"] = payload["inventory"]
            if int((exchange_refresh or {}).get("fetched") or 0) > 0:
                source_map["body_refetch"] = exchange_refresh
            instructions = str(source_map.get("instructions") or "")
            if refresh_key not in instructions:
                shard = "tsx60" if bucket == "tsx" else "hang_seng"
                source_map["instructions"] = (
                    instructions.rstrip()
                    + f" Compare {refresh_key} vs yahoo_cashflow_metrics_refresh "
                    f"when deepening {shard} buy-tier announcement bodies (observe-only)."
                )
            write_json(map_path, source_map, compact=False, compress=False)

        return payload

    _prepare_with_tsx_asia_filing_bodies._gap_fill_tsx_asia_filing_bodies_hook = True  # type: ignore[attr-defined]
    gap_fill_sources.prepare_gap_fill_source_pack = _prepare_with_tsx_asia_filing_bodies
    install_gap_fill_tsx_asia_filing_bodies_refresh_hook._installed = True  # type: ignore[attr-defined]


def install_gap_fill_ir_allowlist_filing_bodies_refresh_hook() -> None:
    """Mandatory IR allowlist body refetch after regional gap-fill wrappers on closure packs.

    Hunter IR URLs probed daily can fail transport while UK/euro/US ladders still overwrite
    ``body_refetch`` with a successful regional note. Re-run ``refetch_ir_allowlist_filing_bodies``
    on ingest-improvement batching without rememo spray. Finding family
    ``5bc8b3ea9d39a874`` (IR allowlist source probe failed).
    Finding family ``b84f1eda168f0c16`` (IR allowlist sources unreachable).
    Finding family ``b678c7c2443e9810`` (New buy-tier not yet usable): smi buy-tier names whose
    packs pre-date IR allowlist builtins still need merge + refetch on gap-closure.
    """
    if getattr(install_gap_fill_ir_allowlist_filing_bodies_refresh_hook, "_installed", False):
        return

    from value_investor.research import gap_fill_sources

    original_prepare = gap_fill_sources.prepare_gap_fill_source_pack
    if getattr(original_prepare, "_gap_fill_ir_allowlist_filing_bodies_hook", False):
        install_gap_fill_ir_allowlist_filing_bodies_refresh_hook._installed = True  # type: ignore[attr-defined]
        return

    def _prepare_with_ir_allowlist_filing_bodies(**kwargs: Any) -> dict[str, Any]:
        payload = original_prepare(**kwargs)
        ticker = str(kwargs.get("ticker") or "")
        ir_rows = gap_fill_sources.fetch_filings_ir_allowlist(ticker)
        if not ir_rows:
            return payload

        sources_dir = Path(kwargs["sources_dir"])
        company_name = str(kwargs.get("company_name") or "")
        filings_dir = sources_dir / "filings"
        allowlist_count = len(ir_rows)

        gap_fill_sources.merge_ir_allowlist_filings(ticker, filings_dir)
        if not _gap_fill_should_refetch_ir_allowlist_bodies(
            payload,
            filings_dir=filings_dir,
            allowlist_count=allowlist_count,
        ):
            return payload

        ir_refresh: dict[str, Any] | None = None
        try:
            from value_investor.research.filings import (
                reconcile_filings_index_body_flags,
                refetch_ir_allowlist_filing_bodies,
            )

            ir_refresh = refetch_ir_allowlist_filing_bodies(
                filings_dir,
                ticker,
                company_name=company_name,
                max_bodies=20,
                sources_dir=sources_dir,
            )
            ir_refresh["mandatory"] = True
            ir_refresh["allowlist_count"] = allowlist_count
            reconcile_filings_index_body_flags(
                filings_dir,
                company_name=company_name,
                ticker=ticker,
            )
        except Exception as exc:  # noqa: BLE001 — gap-fill pack is still usable
            logger.warning("IR allowlist body gap-fill refresh failed for %s: %s", ticker, exc)
            ir_refresh = {
                "fetched": 0,
                "ticker": ticker,
                "note": str(exc),
                "mandatory": True,
                "allowlist_count": allowlist_count,
            }

        payload = dict(payload)
        payload["ir_allowlist_body_refresh"] = ir_refresh
        payload["ir_refetch"] = ir_refresh
        if int((ir_refresh or {}).get("fetched") or 0) > 0:
            payload["body_refetch"] = ir_refresh
        payload["inventory"] = gap_fill_sources.inspect_local_sources(sources_dir)

        map_path = sources_dir / "gap_fill_source_map.json"
        resolved = resolve_json_path(map_path)
        if resolved is not None:
            try:
                source_map = read_json(resolved)
            except (OSError, ValueError, TypeError):
                source_map = dict(payload)
            else:
                source_map = dict(source_map)
            source_map["ir_allowlist_body_refresh"] = ir_refresh
            source_map["ir_refetch"] = ir_refresh
            source_map["inventory"] = payload["inventory"]
            if int((ir_refresh or {}).get("fetched") or 0) > 0:
                source_map["body_refetch"] = ir_refresh
            instructions = str(source_map.get("instructions") or "")
            if "ir_allowlist_body_refresh" not in instructions:
                source_map["instructions"] = (
                    instructions.rstrip()
                    + " Compare ir_allowlist_body_refresh when daily source probes mark hunter "
                    "IR URLs unreachable but gap-closure regional ladders overwrote body_refetch "
                    "(observe-only)."
                )
            write_json(map_path, source_map, compact=False, compress=False)

        return payload

    _prepare_with_ir_allowlist_filing_bodies._gap_fill_ir_allowlist_filing_bodies_hook = True  # type: ignore[attr-defined]
    gap_fill_sources.prepare_gap_fill_source_pack = _prepare_with_ir_allowlist_filing_bodies
    install_gap_fill_ir_allowlist_filing_bodies_refresh_hook._installed = True  # type: ignore[attr-defined]


def _is_catalogue_handoff_sources_dir(sources_dir: Path) -> bool:
    """True when ``sources_dir`` is a Trading 212 catalogue explorer research tree."""
    resolved = Path(sources_dir).resolve()
    if resolved.name != "sources":
        return False
    parts = resolved.parts
    if "catalogue_explorer" not in parts:
        return False
    try:
        idx = parts.index("catalogue_explorer")
    except ValueError:
        return False
    return idx + 2 < len(parts) and parts[idx + 1] == "research"


def _merge_catalogue_handoff_gap_fill_deepen(
    result: dict[str, Any],
    *,
    ticker: str,
    company_name: str,
    sources_dir: Path,
) -> dict[str, Any]:
    """Run gap-closure deepen on a catalogue handoff ingest result when bodies are thin."""
    install_gap_fill_peer_manifest_scope_guard()

    from value_investor.research.gap_fill_sources import deepen_thin_filings_if_needed

    filings_summary = dict(result.get("filings_summary") or {})
    deepen_meta = deepen_thin_filings_if_needed(
        ticker=ticker,
        company_name=company_name,
        sources_dir=Path(sources_dir),
        market=None,
        filings_summary=filings_summary,
    )
    merged = dict(result)
    merged["filings_deepen"] = deepen_meta
    if deepen_meta.get("skipped"):
        return merged

    index_path = Path(sources_dir) / "filings" / "filings_index.json"
    resolved_index = resolve_json_path(index_path)
    if resolved_index is not None:
        try:
            index_payload = read_json(resolved_index)
            merged["filings_summary"] = dict(index_payload.get("summary") or filings_summary)
            merged["filings_sources"] = list(index_payload.get("sources_used") or [])
        except (OSError, ValueError, TypeError):
            pass
    return merged


def install_catalogue_handoff_gap_fill_deepen_hook() -> None:
    """Gap-closure deepen after T212 catalogue handoff ingest runs.

    Stream 2 handoff re-ingests call ``default_full_ingest`` without ``deepen_history``,
    so thin filing bodies never reached ``prepare_gap_fill_source_pack`` euro-primary
    retry even after eng merge for finding family ``9a35e3633b34cb6f`` (Catalogue handoff
    deepen no-progress). Reuse ``deepen_thin_filings_if_needed`` and the installed gap-fill
    hooks so catalogue deepen passes can fetch statutory bodies without rememo spray.

    Finding family ``9a35e3633b34cb6f`` (root cause): most buy-tier handoffs reuse a library
    filings symlink via ``default_full_ingest`` and never enter ``ingest_research_sources``,
    so the ingest-only hook from eng-20261231-04 never ran gap-closure deepen on deepen passes.
    """
    if getattr(install_catalogue_handoff_gap_fill_deepen_hook, "_installed", False):
        return

    from value_investor.research import ingest as ingest_mod

    original_ingest = ingest_mod.ingest_research_sources
    if not getattr(original_ingest, "_catalogue_handoff_gap_fill_deepen_hook", False):

        def ingest_research_sources(  # type: ignore[no-redef]
            *,
            ticker: str,
            company_name: str,
            screening_snapshot: dict[str, Any],
            sources_dir: Path,
            since: datetime | None = None,
            include_filings: bool = True,
            market: str | None = None,
            deepen_history: bool = False,
            deadline_monotonic: float | None = None,
        ) -> dict[str, Any]:
            result = original_ingest(
                ticker=ticker,
                company_name=company_name,
                screening_snapshot=screening_snapshot,
                sources_dir=sources_dir,
                since=since,
                include_filings=include_filings,
                market=market,
                deepen_history=deepen_history,
                deadline_monotonic=deadline_monotonic,
            )
            if (
                not include_filings
                or deepen_history
                or (market or "").strip()
                or not _is_catalogue_handoff_sources_dir(sources_dir)
            ):
                return result
            return _merge_catalogue_handoff_gap_fill_deepen(
                result,
                ticker=ticker,
                company_name=company_name,
                sources_dir=Path(sources_dir),
            )

        ingest_research_sources._catalogue_handoff_gap_fill_deepen_hook = True  # type: ignore[attr-defined]
        ingest_mod.ingest_research_sources = ingest_research_sources

    from value_investor import catalogue_explorer as catalogue_mod

    original_full_ingest = catalogue_mod.default_full_ingest
    if not getattr(original_full_ingest, "_catalogue_handoff_gap_fill_deepen_hook", False):

        def default_full_ingest(  # type: ignore[no-redef]
            instrument: dict[str, Any],
            screen: dict[str, Any],
            library_root: Path,
        ) -> dict[str, Any]:
            result = original_full_ingest(instrument, screen, library_root)
            if not isinstance(result, dict) or not result.get("reused_library_filings"):
                return result

            from value_investor.catalogue_explorer import _ingest_yahoo
            from value_investor.catalogue_universe import catalogue_sources_dir

            yahoo = _ingest_yahoo(instrument)
            company_name = str(instrument.get("shortName") or instrument.get("name") or yahoo)
            sources_dir = catalogue_sources_dir(Path(library_root), yahoo)
            if not _is_catalogue_handoff_sources_dir(sources_dir):
                return result
            return _merge_catalogue_handoff_gap_fill_deepen(
                result,
                ticker=yahoo,
                company_name=company_name,
                sources_dir=sources_dir,
            )

        default_full_ingest._catalogue_handoff_gap_fill_deepen_hook = True  # type: ignore[attr-defined]
        catalogue_mod.default_full_ingest = default_full_ingest

    install_catalogue_handoff_gap_fill_deepen_hook._installed = True  # type: ignore[attr-defined]


def _gap_fill_library_market_id(market: str | None, ticker: str) -> str | None:
    """Library shard id for gap-fill earnings_growth backfill (excludes FTSE)."""
    from value_investor.library_dedupe import research_home_market
    from value_investor.research.market_store import is_ftse_market

    mid = str(market or "").strip()
    if mid and not is_ftse_market(mid):
        return mid
    home = research_home_market(_DEFAULT_LIBRARY_ROOT, ticker)
    return str(home).strip() if home else None


def _gap_fill_library_screen_shard_has_ticker(
    *,
    ticker: str,
    market_id: str,
    library_root: Path | None = None,
) -> bool:
    """Whether ``latest_signals.csv`` already lists the ticker on a library market shard."""
    import csv

    token = str(ticker or "").strip().upper()
    market = str(market_id or "").strip()
    if not token or not market:
        return False
    signals_path = (
        Path(library_root or _DEFAULT_LIBRARY_ROOT)
        / "markets"
        / market
        / "screen"
        / "latest_signals.csv"
    )
    if not signals_path.is_file():
        return False
    try:
        with signals_path.open(newline="", encoding="utf-8") as handle:
            for row in csv.DictReader(handle):
                if str(row.get("ticker") or "").strip().upper() == token:
                    return True
    except OSError:
        return False
    return False


def _gap_fill_library_earnings_growth_eligible(
    sources_dir: Path,
    *,
    ticker: str,
    market: str | None,
) -> bool:
    """Library gap-fill may stamp ``earnings_growth`` without a warm committed filings index.

    Finding family ``7afaab6495bfe4ab``: DAX/ATX/Euro names often stay cold-only while
    ``latest_signals.csv`` already lists the ticker — the prior gate required a local
    ``filings_index.json`` on the shard and skipped backfill entirely.
    """
    if _gap_fill_library_sources_dir(sources_dir, ticker=ticker, market=market) is not None:
        return True
    market_id = _gap_fill_library_market_id(market, ticker)
    if not market_id:
        return False
    resolved = Path(sources_dir).resolve()
    library_root = _DEFAULT_LIBRARY_ROOT.resolve()
    try:
        resolved.relative_to(library_root)
        return True
    except ValueError:
        pass
    if _gap_fill_library_screen_shard_has_ticker(ticker=ticker, market_id=market_id):
        return True
    mid = str(market or "").strip()
    if mid and (Path(sources_dir) / "financials_annual.json").is_file():
        return True
    return False


def _sync_gap_fill_financials_to_library(
    sources_dir: Path,
    *,
    ticker: str,
    market: str | None,
) -> bool:
    """Copy refreshed ``financials_annual.json`` from an isolated gap-fill pack to library."""
    market_id = _gap_fill_library_market_id(market, ticker)
    if not market_id:
        return False
    if not _gap_fill_library_earnings_growth_eligible(sources_dir, ticker=ticker, market=market):
        return False
    return _gap_fill_may_sync_financials_annual(
        sources_dir,
        library_root=_DEFAULT_LIBRARY_ROOT,
        market_id=market_id,
        ticker=ticker,
    )


def _gap_fill_may_sync_financials_annual(
    sources_dir: Path,
    *,
    library_root: Path,
    market_id: str,
    ticker: str,
) -> bool:
    """Copy gap-fill ``financials_annual.json`` onto the committed library shard when newer."""
    import shutil

    token = str(ticker or "").strip().upper()
    if not token:
        return False
    src = Path(sources_dir) / "financials_annual.json"
    if not src.is_file():
        return False
    dest = (
        library_root
        / "markets"
        / market_id
        / "screen"
        / "research"
        / token
        / "sources"
        / "financials_annual.json"
    )
    try:
        if src.resolve() == dest.resolve():
            return False
    except OSError:
        pass
    try:
        if dest.is_file() and src.stat().st_mtime <= dest.stat().st_mtime:
            return False
    except OSError:
        pass
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dest)
    return True


def _refresh_library_earnings_growth_on_gap_fill(
    *,
    ticker: str,
    market: str | None,
    sources_dir: Path,
) -> dict[str, Any]:
    """Backfill committed library ``latest_signals.csv`` ``earnings_growth`` after gap-fill.

    Finding family ``7afaab6495bfe4ab`` (Library sector earnings_growth gaps P1): sector
    refresh already runs ``backfill_library_earnings_growth``, but ingest-improvement
    gap-closure batching must stamp screen rows when gate/fundamental refresh lands
    without waiting for a full sector-headwind publish.
    """
    from value_investor.research.library_earnings_growth_backfill import (
        backfill_market_earnings_growth,
    )

    market_id = _gap_fill_library_market_id(market, ticker)
    if not market_id:
        return {"skipped": True, "note": "not_library_market", "ticker": ticker}
    if not _gap_fill_library_earnings_growth_eligible(sources_dir, ticker=ticker, market=market):
        return {"skipped": True, "note": "not_library_gap_fill", "ticker": ticker}

    token = str(ticker or "").strip().upper()
    library_root = _DEFAULT_LIBRARY_ROOT
    synced = _gap_fill_may_sync_financials_annual(
        sources_dir,
        library_root=library_root,
        market_id=market_id,
        ticker=token,
    )
    signals_path = library_root / "markets" / market_id / "screen" / "latest_signals.csv"
    if not signals_path.is_file():
        return {
            "skipped": True,
            "note": "missing_latest_signals",
            "ticker": token,
            "market": market_id,
            "synced_financials": synced,
        }
    try:
        result = backfill_market_earnings_growth(
            library_root,
            market_id,
            tickers={token},
            fetch_yahoo=True,
            persist=True,
        )
    except Exception as exc:  # noqa: BLE001 — gap-fill pack is still usable
        logger.warning(
            "Library earnings_growth gap-fill backfill failed for %s (%s): %s",
            token,
            market_id,
            exc,
        )
        return {
            "skipped": False,
            "error": str(exc),
            "ticker": token,
            "market": market_id,
            "synced_financials": synced,
        }
    out: dict[str, Any] = {
        "skipped": False,
        "note": "library_earnings_growth_backfill",
        "ticker": token,
        "market": market_id,
        "synced_financials": synced,
    }
    out.update(result)
    return out


def install_gap_fill_library_earnings_growth_backfill_hook() -> None:
    """After inner gap-fill prepare, stamp library ``earnings_growth`` on screen rows.

    Runs outside regional filing-body wrappers so SEC/XBRL gate refresh finishes before
    metrics / annual-EPS / Yahoo ``earningsGrowth`` backfill. Finding family
    ``7afaab6495bfe4ab`` (Library sector earnings_growth gaps P1).
    """
    if getattr(install_gap_fill_library_earnings_growth_backfill_hook, "_installed", False):
        return
    install_gap_fill_library_earnings_growth_backfill_hook._installed = True  # type: ignore[attr-defined]

    from value_investor.research import gap_fill_sources

    original_prepare = gap_fill_sources.prepare_gap_fill_source_pack
    if getattr(original_prepare, "_gap_fill_library_earnings_growth_hook", False):
        return

    def _prepare_with_library_earnings_growth(**kwargs: Any) -> dict[str, Any]:
        payload = original_prepare(**kwargs)
        ticker = str(kwargs.get("ticker") or "")
        market = kwargs.get("market")
        sources_dir = Path(kwargs["sources_dir"])
        refresh = _refresh_library_earnings_growth_on_gap_fill(
            ticker=ticker,
            market=market,
            sources_dir=sources_dir,
        )
        if refresh.get("skipped"):
            return payload
        payload = dict(payload)
        payload["library_earnings_growth_backfill"] = refresh
        map_path = sources_dir / "gap_fill_source_map.json"
        resolved = resolve_json_path(map_path)
        if resolved is not None:
            try:
                source_map = read_json(resolved)
            except (OSError, ValueError, TypeError):
                source_map = dict(payload)
            else:
                source_map = dict(source_map)
            source_map["library_earnings_growth_backfill"] = refresh
            instructions = str(source_map.get("instructions") or "")
            if "library_earnings_growth_backfill" not in instructions:
                source_map["instructions"] = (
                    instructions.rstrip()
                    + " Review library_earnings_growth_backfill when P1 sector_verdict "
                    "gaps still lack earnings_growth on latest_signals.csv."
                )
            write_json(map_path, source_map, compact=False, compress=False)
        return payload

    _prepare_with_library_earnings_growth._gap_fill_library_earnings_growth_hook = True  # type: ignore[attr-defined]
    gap_fill_sources.prepare_gap_fill_source_pack = _prepare_with_library_earnings_growth


def install_gap_fill_ch_parse_quality_refresh_hook() -> None:
    """Outermost gap-fill wrapper: stamp Companies House ``body_parse_quality`` on packs.

      ``engineering_sync`` may install this at import, but the overlay hook chain replaces
      ``prepare_gap_fill_source_pack`` when ``install_gap_fill_peer_manifest_scope_guard``
      runs (library inventory / ingest-improvement). Re-apply here so FTSE gap-closure
      batching still exports parse_quality without loading ops modules first.
    Finding family ``e18a564f8c5d2b8c`` (Engineering agent sync failures): keep data-lane
    gap-fill hooks complete when the engineering queue redispatches ingest tasks.
    """
    from value_investor.engineering_sync import enrich_gap_fill_ch_refetch_parse_quality
    from value_investor.research import gap_fill_sources

    prepare = gap_fill_sources.prepare_gap_fill_source_pack
    if getattr(prepare, "_gap_fill_ch_parse_quality_hook", False):
        install_gap_fill_ch_parse_quality_refresh_hook._installed = True  # type: ignore[attr-defined]
        return

    original_prepare = prepare

    def _prepare_with_ch_parse_quality(**kwargs: Any) -> dict[str, Any]:
        payload = original_prepare(**kwargs)
        try:
            return enrich_gap_fill_ch_refetch_parse_quality(Path(kwargs["sources_dir"]), payload)
        except Exception as exc:  # noqa: BLE001 — gap-fill pack is still usable
            logger.debug("CH parse_quality enrichment skipped: %s", exc)
            return payload

    _prepare_with_ch_parse_quality._gap_fill_ch_parse_quality_hook = True  # type: ignore[attr-defined]
    gap_fill_sources.prepare_gap_fill_source_pack = _prepare_with_ch_parse_quality
    install_gap_fill_ch_parse_quality_refresh_hook._installed = True  # type: ignore[attr-defined]


try:
    install_ingest_improvement_strategy_book_instrument_refresh_hook()
except Exception:  # noqa: BLE001 — ingest may not be importable during partial loads
    logger.debug(
        "ingest-improvement strategy-book instrument refresh hook deferred",
        exc_info=True,
    )
