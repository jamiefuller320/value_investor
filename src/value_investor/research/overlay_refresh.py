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


def _gap_fill_committed_research_meta(
    *,
    sources_dir: Path,
    ticker: str,
    market: str | None,
) -> dict[str, Any] | None:
    """Load ``research.json`` for gap-fill verdict reconcile (pack tree, FTSE store, library)."""
    sources_dir = Path(sources_dir)
    candidates: list[Path] = []
    pack_meta = sources_dir.parent / "research.json"
    if pack_meta.is_file():
        candidates.append(pack_meta)
    committed_meta = (
        Path("docs/data/research") / str(ticker or "").strip().upper() / "research.json"
    )
    if committed_meta.is_file():
        candidates.append(committed_meta)
    for lib_sources in _gap_fill_library_sources_candidate_dirs(ticker=ticker, market=market):
        lib_meta = Path(lib_sources).parent / "research.json"
        if lib_meta.is_file():
            candidates.append(lib_meta)
    seen: set[Path] = set()
    for meta_path in candidates:
        key = meta_path.resolve()
        if key in seen:
            continue
        seen.add(key)
        try:
            payload = read_json(meta_path)
        except (OSError, ValueError, TypeError):
            continue
        if isinstance(payload, dict) and str(payload.get("research_verdict") or "").strip():
            return payload
    return None


def _gap_fill_reconcile_screening_snapshot_verdict(
    *,
    sources_dir: Path,
    ticker: str,
    market: str | None = None,
) -> dict[str, Any]:
    """Pull inflated ``screening_snapshot`` verdicts down to the committed memo (observe-only).

    Finding family ``7db2588d0b446574`` (verdict_inflation on MAB.L): structured memo moved to
    neutral while ``screening_snapshot.json`` still published accumulate; committed dashboard
    invariants trip on the snapshot layer even when ``latest.json`` overlay is coherent.
    """
    from value_investor.committed_data_invariants import _published_inflates_memo
    from value_investor.research.ingest import _normalized_research_verdict
    from value_investor.scoring.snapshot import (
        merge_research_verdict_into_snapshot,
        write_screening_snapshot,
    )

    sources_dir = Path(sources_dir)
    snapshot_path = sources_dir / "screening_snapshot.json"
    if not snapshot_path.is_file():
        return {"skipped": True, "note": "no_screening_snapshot", "ticker": ticker}

    meta = _gap_fill_committed_research_meta(
        sources_dir=sources_dir,
        ticker=ticker,
        market=market,
    )
    if not meta:
        return {"skipped": True, "note": "no_committed_research_meta", "ticker": ticker}

    memo_verdict = _normalized_research_verdict(meta.get("research_verdict"))
    if not memo_verdict:
        return {"skipped": True, "note": "no_memo_verdict", "ticker": ticker}

    try:
        snapshot = read_json(snapshot_path)
    except (OSError, ValueError, TypeError) as exc:
        return {"skipped": True, "note": str(exc), "ticker": ticker}
    if not isinstance(snapshot, dict):
        return {"skipped": True, "note": "invalid_snapshot", "ticker": ticker}

    snap_verdict = _normalized_research_verdict(snapshot.get("research_verdict"))
    if not _published_inflates_memo(committed=memo_verdict, published=snap_verdict or ""):
        return {
            "skipped": True,
            "note": "no_verdict_inflation",
            "ticker": ticker,
            "memo_verdict": memo_verdict,
            "snapshot_verdict": snap_verdict,
        }

    merged = merge_research_verdict_into_snapshot(
        snapshot,
        research_verdict=memo_verdict,
        research_risk_level=meta.get("research_risk_level"),
        research_confidence=meta.get("research_confidence"),
        research_rationale=meta.get("research_rationale"),
    )
    write_screening_snapshot(sources_dir, merged)
    updated_dirs = [str(sources_dir)]

    lib_sources = _gap_fill_library_sources_dir(sources_dir, ticker=ticker, market=market)
    if lib_sources is not None and lib_sources.resolve() != sources_dir.resolve():
        lib_snap_path = lib_sources / "screening_snapshot.json"
        if lib_snap_path.is_file():
            try:
                lib_snapshot = read_json(lib_snap_path)
            except (OSError, ValueError, TypeError):
                lib_snapshot = None
            if isinstance(lib_snapshot, dict) and _published_inflates_memo(
                committed=memo_verdict,
                published=_normalized_research_verdict(lib_snapshot.get("research_verdict")) or "",
            ):
                lib_merged = merge_research_verdict_into_snapshot(
                    lib_snapshot,
                    research_verdict=memo_verdict,
                    research_risk_level=meta.get("research_risk_level"),
                    research_confidence=meta.get("research_confidence"),
                    research_rationale=meta.get("research_rationale"),
                )
                write_screening_snapshot(lib_sources, lib_merged)
                updated_dirs.append(str(lib_sources))

    return {
        "skipped": False,
        "updated": True,
        "ticker": ticker,
        "memo_verdict": memo_verdict,
        "snapshot_verdict_before": snap_verdict,
        "snapshot_verdict_after": memo_verdict,
        "sources_dirs": updated_dirs,
        "note": "gap_fill_screening_snapshot_verdict_reconcile",
    }


def _gap_fill_retry_uk_primary_body_refresh(payload: dict[str, Any]) -> bool:
    """True when gap-closure should deepen UK bodies after a thin ``prepare`` pass."""
    if "ch_refetch" not in payload:
        return True
    return int((payload.get("body_refetch") or {}).get("fetched") or 0) <= 0


_DEFAULT_LIBRARY_ROOT = Path("docs/data/library")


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
        return []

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
    else:
        ordered.append(catalogue_sources_dir(root, ticker))
        home = research_home_market(root, ticker)
        if home:
            _append_research_market(home)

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

    for candidate in _gap_fill_library_sources_candidate_dirs(ticker=ticker, market=market):
        filings_index = candidate / "filings" / "filings_index.json"
        if filings_index.is_file() or library_path_available(filings_index):
            return candidate
    return None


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
        "reconcile": reconcile,
        "note": "gap_fill_library_cold_filing_bodies_hydrate",
    }


def _gap_fill_retry_us_exchange_body_refresh(payload: dict[str, Any]) -> bool:
    """True when gap-closure should run the US EDGAR ladder after ``prepare``.

    US packs always include an empty ``ch_refetch`` stub. That must not be treated like a
    successful UK Companies House pass: a partial ``refetch_missing_filing_bodies`` fetch
    still needs ``exchange_filings_full``. Finding family ``a53db6458ccfa100`` (memo model
    comparison workflow failure).
    """
    body = dict(payload.get("body_refetch") or {})
    note = str(body.get("note") or "")
    if "refetch_us_exchange_filing_bodies" in note:
        return False
    ch_fetched = int((payload.get("ch_refetch") or {}).get("fetched") or 0)
    if ch_fetched > 0:
        return int(body.get("fetched") or 0) <= 0
    return True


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
    return resolve_research_documents(
        output_dir=output_dir,
        bundle=bundle,
        committed_dir=committed_dir,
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
    if resolved_committed is not None and Path(resolved_committed).is_dir():
        for doc in documents:
            if not str(doc.research_verdict or "").strip():
                continue
            ticker_key = str(doc.ticker or "").strip().upper()
            if not ticker_key:
                continue
            sources = Path(resolved_committed) / ticker_key / "sources"
            if sources.is_dir():
                _gap_fill_reconcile_screening_snapshot_verdict(
                    sources_dir=sources,
                    ticker=ticker_key,
                )
    repo_root = _repo_root_from_dashboard_bundle(bundle_path)
    if repo_root is not None:
        maybe_refresh_strategy_book_regime_wait_shadow(repo_root=repo_root)
    return len(documents)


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
            install_gap_fill_screening_snapshot_verdict_reconcile_hook()

        ensure_gap_fill_peer_table_hooks_with_sec._sec_after_peer_installed = True  # type: ignore[attr-defined]
        ppt.ensure_gap_fill_peer_table_hooks = ensure_gap_fill_peer_table_hooks_with_sec

    ppt.ensure_gap_fill_peer_table_hooks()
    install_gap_fill_library_cold_filing_bodies_hydrate_hook()
    install_gap_fill_sec_companyfacts_refresh_hook()
    install_gap_fill_uk_filing_bodies_refresh_hook()
    install_gap_fill_euro_filing_bodies_refresh_hook()
    install_gap_fill_asx_filing_bodies_refresh_hook()
    install_gap_fill_us_filing_bodies_refresh_hook()
    install_gap_fill_screening_snapshot_verdict_reconcile_hook()


def install_gap_fill_screening_snapshot_verdict_reconcile_hook() -> None:
    """Reconcile stale ``screening_snapshot`` verdicts during gap-fill ``prepare`` runs.

    Ingest-improvement batching deepens filing bodies without rememo; committed memos can
    move to neutral/caution/pass while per-ticker snapshots still publish accumulate.
    Finding family ``7db2588d0b446574`` (MAB.L verdict_inflation).
    """
    if getattr(install_gap_fill_screening_snapshot_verdict_reconcile_hook, "_installed", False):
        return
    install_gap_fill_screening_snapshot_verdict_reconcile_hook._installed = True  # type: ignore[attr-defined]

    from value_investor.research import gap_fill_sources

    original_prepare = gap_fill_sources.prepare_gap_fill_source_pack
    if getattr(original_prepare, "_gap_fill_screening_snapshot_verdict_hook", False):
        return

    def _prepare_with_screening_snapshot_verdict(**kwargs: Any) -> dict[str, Any]:
        payload = original_prepare(**kwargs)
        ticker = str(kwargs.get("ticker") or "")
        market = kwargs.get("market")
        sources_dir = Path(kwargs["sources_dir"])
        reconcile = _gap_fill_reconcile_screening_snapshot_verdict(
            sources_dir=sources_dir,
            ticker=ticker,
            market=market,
        )
        if reconcile.get("skipped"):
            return payload

        payload = dict(payload)
        payload["screening_snapshot_verdict_reconcile"] = reconcile
        map_path = sources_dir / "gap_fill_source_map.json"
        resolved = resolve_json_path(map_path)
        if resolved is not None:
            try:
                source_map = read_json(resolved)
            except (OSError, ValueError, TypeError):
                source_map = dict(payload)
            else:
                source_map = dict(source_map)
            source_map["screening_snapshot_verdict_reconcile"] = reconcile
            instructions = str(source_map.get("instructions") or "")
            if "screening_snapshot_verdict_reconcile" not in instructions:
                source_map["instructions"] = (
                    instructions.rstrip()
                    + " Review screening_snapshot_verdict_reconcile when committed memos "
                    "downgraded but snapshots still publish accumulate (observe-only)."
                )
            write_json(map_path, source_map, compact=False, compress=False)

        return payload

    _prepare_with_screening_snapshot_verdict._gap_fill_screening_snapshot_verdict_hook = True  # type: ignore[attr-defined]
    gap_fill_sources.prepare_gap_fill_source_pack = _prepare_with_screening_snapshot_verdict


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


def install_gap_fill_library_cold_filing_bodies_hydrate_hook() -> None:
    """Copy cold-store filing bodies into gap-fill packs before regional refetch ladders.

    Installed innermost on ``prepare_gap_fill_source_pack`` so isolated ingest-improvement
    batching can thicken bodies when dual-write uploads fail or lag behind library ingest.
    Finding family ``3640c156c660adda`` (library cold dual-write workflow overdue).
    Finding family ``b19065ad1a3c35bb`` (library cold dual-write workflow failure).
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

        hydrate = _gap_fill_hydrate_library_cold_filing_bodies(
            sources_dir=sources_dir,
            ticker=ticker,
            company_name=company_name,
            market=market,
        )
        if hydrate.get("skipped"):
            return payload

        payload = dict(payload)
        payload["library_cold_body_hydrate"] = hydrate
        materialized = int(hydrate.get("materialized") or 0)
        if materialized <= 0:
            return payload

        payload["inventory"] = gap_fill_sources.inspect_local_sources(sources_dir)
        body = dict(payload.get("body_refetch") or {})
        if int(body.get("fetched") or 0) <= 0:
            payload["body_refetch"] = {
                **body,
                "fetched": materialized,
                "with_body_before": hydrate.get("with_body_before"),
                "with_body_after": hydrate.get("with_body_after"),
                "note": "library_cold_filing_bodies_hydrate",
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
            source_map["library_cold_body_hydrate"] = hydrate
            source_map["inventory"] = payload["inventory"]
            if int((payload.get("body_refetch") or {}).get("fetched") or 0) == materialized:
                source_map["body_refetch"] = payload["body_refetch"]
            instructions = str(source_map.get("instructions") or "")
            if "library_cold_body_hydrate" not in instructions:
                source_map["instructions"] = (
                    instructions.rstrip()
                    + " Compare library_cold_body_hydrate vs body_refetch when dual-write "
                    "lag leaves filing bodies only in cold S3 (observe-only)."
                )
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
                if not gate_refresh.get("skipped"):
                    payload = dict(payload)
                    payload["gate_fields_refresh"] = gate_refresh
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
                        source_map["gate_fields_refresh"] = gate_refresh
                        source_map["inventory"] = payload["inventory"]
                        instructions = str(source_map.get("instructions") or "")
                        if "gate_fields_refresh" not in instructions:
                            source_map["instructions"] = (
                                instructions.rstrip()
                                + " Review gate_fields_refresh.gap_after when the vendor "
                                "left gate-read rows empty on a newly reported fiscal year."
                            )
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
    install_gap_fill_uk_filing_bodies_refresh_hook._installed = True  # type: ignore[attr-defined]

    from value_investor.research import gap_fill_sources

    original_prepare = gap_fill_sources.prepare_gap_fill_source_pack
    if getattr(original_prepare, "_gap_fill_uk_filing_bodies_hook", False):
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
            if _gap_fill_retry_uk_primary_body_refresh(payload):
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
    catalogue workflow fails.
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
                refetch_euro_filings_primary_bodies,
                refresh_sources_yahoo_cashflow_metrics,
            )

            if _gap_fill_retry_uk_primary_body_refresh(payload):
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
    """
    if getattr(install_gap_fill_asx_filing_bodies_refresh_hook, "_installed", False):
        return
    install_gap_fill_asx_filing_bodies_refresh_hook._installed = True  # type: ignore[attr-defined]

    from value_investor.research import gap_fill_sources

    original_prepare = gap_fill_sources.prepare_gap_fill_source_pack
    if getattr(original_prepare, "_gap_fill_asx_filing_bodies_hook", False):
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
            if _gap_fill_retry_uk_primary_body_refresh(payload):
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
            if _gap_fill_retry_us_exchange_body_refresh(payload):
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
