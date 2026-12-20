"""Refresh research overlay fields on screen reports before paper automation."""

from __future__ import annotations

import logging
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
    install_gap_fill_sec_companyfacts_refresh_hook()
    install_gap_fill_euro_esef_alternative_hook()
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
    write_json(bundle_path, bundle, compact=True)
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
            install_gap_fill_sec_companyfacts_refresh_hook()
            install_gap_fill_euro_esef_alternative_hook()

        ensure_gap_fill_peer_table_hooks_with_sec._sec_after_peer_installed = True  # type: ignore[attr-defined]
        ppt.ensure_gap_fill_peer_table_hooks = ensure_gap_fill_peer_table_hooks_with_sec

    ppt.ensure_gap_fill_peer_table_hooks()
    install_gap_fill_sec_companyfacts_refresh_hook()
    install_gap_fill_euro_esef_alternative_hook()


def _ir_allowlist_on_blocked_host(ticker: str) -> bool:
    """True when a ticker IR allowlist URL sits on a confirmed blocked host."""
    from value_investor.research.filings import fetch_filings_ir_allowlist
    from value_investor.research.source_host_health import blocked_entry

    for row in fetch_filings_ir_allowlist(ticker):
        if blocked_entry(str(row.get("url") or "")):
            return True
    return False


def install_gap_fill_euro_esef_alternative_hook() -> None:
    """Hydrate ESEF / XBRL alternative sources during euro gap-fill when IR hosts block cloud IPs.

    ``ingest_improvement`` already calls ``refetch_euro_filings_primary_bodies`` on weekday
    passes; gap-closure ``prepare_gap_fill_source_pack`` did not, so names such as KPN.AS
    (q4cdn) and AZM.MI (eMarket) saw zero new bodies when allowlist PDFs were skipped.
    """
    if getattr(install_gap_fill_euro_esef_alternative_hook, "_installed", False):
        return
    install_gap_fill_euro_esef_alternative_hook._installed = True  # type: ignore[attr-defined]

    from value_investor.research import gap_fill_sources

    original_prepare = gap_fill_sources.prepare_gap_fill_source_pack

    def _prepare_with_euro_esef_alternative(**kwargs: Any) -> dict[str, Any]:
        payload = original_prepare(**kwargs)
        ticker = str(kwargs.get("ticker") or "").strip().upper()
        company_name = str(kwargs.get("company_name") or "")
        market = kwargs.get("market")
        if gap_fill_sources._market_bucket(market, ticker) != "euro":
            return payload

        sources_dir = Path(kwargs["sources_dir"])
        filings_dir = sources_dir / "filings"
        euro_primary: dict[str, Any] | None = None
        try:
            from value_investor.research.filings import refetch_euro_filings_primary_bodies

            euro_primary = refetch_euro_filings_primary_bodies(
                filings_dir,
                ticker=ticker,
                company_name=company_name,
                max_bodies=20,
            )
        except Exception as exc:  # noqa: BLE001 — gap-fill pack is still usable
            logger.warning("Euro primary gap-fill refetch failed for %s: %s", ticker, exc)
            euro_primary = {"fetched": 0, "ticker": ticker, "note": str(exc)}

        esef_ingest: dict[str, Any] | None = None
        if _ir_allowlist_on_blocked_host(ticker):
            try:
                from value_investor.research.filings import ingest_filings

                esef_ingest = ingest_filings(
                    ticker=ticker,
                    company_name=company_name,
                    sources_dir=sources_dir,
                    market=market,
                    deepen_history=True,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("ESEF ingest gap-fill refresh failed for %s: %s", ticker, exc)
                esef_ingest = {"filings_summary": {}, "note": str(exc)}

        xbrl_refresh: dict[str, Any] | None = None
        try:
            from value_investor.research.xbrl_annual_eps import refresh_xbrl_annual_eps

            xbrl_refresh = refresh_xbrl_annual_eps(
                ticker=ticker,
                sources_dir=sources_dir,
                company_name=company_name,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("XBRL annual EPS gap-fill refresh failed for %s: %s", ticker, exc)
            xbrl_refresh = {"ticker": ticker, "note": str(exc)}

        payload = dict(payload)
        payload["euro_primary_refetch"] = euro_primary
        payload["esef_ingest_refresh"] = esef_ingest
        payload["xbrl_annual_eps_refresh"] = xbrl_refresh
        if int((euro_primary or {}).get("fetched") or 0) > 0:
            payload["body_refetch"] = euro_primary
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
            source_map["euro_primary_refetch"] = euro_primary
            source_map["esef_ingest_refresh"] = esef_ingest
            source_map["xbrl_annual_eps_refresh"] = xbrl_refresh
            source_map["inventory"] = payload["inventory"]
            instructions = str(source_map.get("instructions") or "")
            if "filings.xbrl.org" not in instructions:
                source_map["instructions"] = (
                    instructions.rstrip()
                    + " When IR hosts block cloud fetches, prefer esef_direct bodies "
                    "and xbrl_annual_eps_refresh over blocked allowlist PDFs."
                )
            write_json(map_path, source_map, compact=False, compress=False)

        return payload

    gap_fill_sources.prepare_gap_fill_source_pack = _prepare_with_euro_esef_alternative


def install_gap_fill_sec_companyfacts_refresh_hook() -> None:
    """Refresh SEC companyfacts and Yahoo cash-flow rows during US gap-fill batches.

    ``ingest_filings`` already writes ``sec_companyfacts.json`` on full US ingest;
    ingest-improvement and thin-body deepen paths often call ``prepare_gap_fill_source_pack``
    without that pass. Hydrate both SEC filed FCF and Yahoo ``financials_annual`` cash-flow
    here so gap-closure agents see comparable bases (L544 divergence observe lane).
    """
    if getattr(install_gap_fill_sec_companyfacts_refresh_hook, "_installed", False):
        return
    install_gap_fill_sec_companyfacts_refresh_hook._installed = True  # type: ignore[attr-defined]

    from value_investor.research import gap_fill_sources

    original_prepare = gap_fill_sources.prepare_gap_fill_source_pack

    def _prepare_with_sec_companyfacts(**kwargs: Any) -> dict[str, Any]:
        payload = original_prepare(**kwargs)
        ticker = str(kwargs.get("ticker") or "")
        market = kwargs.get("market")
        if gap_fill_sources._market_bucket(market, ticker) != "us":
            return payload

        sources_dir = Path(kwargs["sources_dir"])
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

    gap_fill_sources.prepare_gap_fill_source_pack = _prepare_with_sec_companyfacts
