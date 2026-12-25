"""Screening snapshot persistence and research verdict propagation."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd

from value_investor.research.verdict import compute_adjusted_signal
from value_investor.scoring.dividend_sustainability_overlay import (
    _dividend_fcf_bundle_overlay_kwargs,
    apply_dividend_sustainability_export_enforcement,
    enforce_dividend_filing_headline_reconciliation_in_snapshot,
    enforce_neutral_watchlist_dividend_caution_in_snapshot,
    enrich_screening_snapshot_dividend_dual_fcf_research_prompts,
)
from value_investor.scoring.dividend_yield_overlay import (
    enforce_dividend_yield_family_in_snapshot,
    enforce_neutral_watchlist_dividend_caution_after_yield_export,
    resolve_dividend_overlay_free_cashflow,
)
from value_investor.scoring.fcf import (
    _float_or_none,
    advertising_revenue_share_for_ticker,
    cap_research_verdict_at_accumulate,
    enrich_screening_snapshot_fcf_dividend_coverage,
    resolve_free_cashflow,
    resolve_statutory_fcf_dividend_coverage,
    screen_ttm_from_row,
)
from value_investor.scoring.fcf_basis_overlay import (
    apply_fcf_export_enforcement,
    apply_media_cyclical_thin_fcf_export_enforcement,
    apply_statutory_fcf_moat_leverage_export_enforcement,
)
from value_investor.scoring.fcf_three_way_conviction_overlay import (
    enforce_fcf_three_way_conviction_in_snapshot,
)
from value_investor.scoring.healthcare_overlay import (
    enforce_healthcare_negative_fcf_overlay_in_snapshot,
    piotroski_f_score_int_from_snapshot,
    piotroski_score_for_ticker,
)
from value_investor.scoring.healthcare_price_erosion_overlay import (
    enforce_healthcare_price_erosion_overlay_in_snapshot,
)
from value_investor.scoring.leverage_overlay import (
    cap_research_verdict_for_statutory_fcf_moat_leverage_overlay,
)
from value_investor.storage import read_json, write_json

_RUN_SNAPSHOT_OPTIONAL_SIGNAL_COLUMNS = (
    "name",
    "sector",
    "timing_signal",
    "timing_score",
    "action_note",
    "models_passed",
    "weighted_model_score",
    "research_verdict",
    "adjusted_signal",
    "research_as_of",
    "research_confidence",
    "fcf_basis_overlay",
    "fcf_basis_bound",
    "media_cyclical_thin_fcf_overlay",
    "advertising_revenue_share",
    "dividend_sustainability_overlay",
    "statutory_fcf_moat_leverage_overlay",
    "interim_dividend_cut_flagged",
    "interim_dividend_cut_pct",
    "interim_quality_overlay",
    "earnings_basis_overlay",
    "interim_eps_decline_pct",
    "adjusted_eps_growth_pct",
    "yahoo_normalized_income_growth_pct",
    "signal_trend",
    "weeks_at_signal",
    "passed_families",
    "price_vs_sma200_pct",
    "core_order",
    "core_limit",
    "core_allocation_pct",
    "tactical_limit",
    "tactical_allocation_pct",
    "tactical_stop_loss",
    "tactical_take_profit",
    "trade_plan_summary",
    "atr_14",
    "volume_ratio_20",
    "operating_cashflow",
    "operating_cashflow_gross",
    "fcf_dividend_coverage_gross",
    "fcf_dividend_coverage_net",
    "fcf_definition_divergence",
    "fcf_divergence_flagged",
    "fcf_dividend_coverage",
    "headline_dividend_yield_fcf_mismatch_flagged",
    "dividend_ordinary_special_flagged",
    "dividend_ordinary_pence",
    "dividend_special_pence",
    "research_prompts",
    "fcf_three_way_conviction_overlay",
    "fcf_three_way_conviction_overlay_detail",
    "profit_to_cash_current_pct",
    "profit_to_cash_prior_pct",
    "profit_to_cash_yoy_decline_pp",
)


def save_run_snapshot(
    output_dir: Path,
    *,
    run_at: datetime,
    signals: pd.DataFrame,
) -> Path:
    """Persist run history with labelled dual FCF coverage and divergence flags."""
    from value_investor.backtest import HISTORY_DIR, RunSnapshot, snapshot_prices

    history_dir = output_dir / HISTORY_DIR
    history_dir.mkdir(parents=True, exist_ok=True)

    tickers = signals["ticker"].tolist()
    prices = snapshot_prices(tickers)

    signal_cols = ["ticker", "signal", "conviction_score", "data_quality_score"]
    for optional in _RUN_SNAPSHOT_OPTIONAL_SIGNAL_COLUMNS:
        if optional in signals.columns:
            signal_cols.append(optional)

    snapshot = RunSnapshot(
        run_at=run_at.isoformat(),
        prices=prices,
        signals=signals[signal_cols].to_dict(orient="records"),
    )

    stamp = run_at.strftime("%Y%m%d_%H%M%S")
    path = history_dir / f"run_{stamp}.json"
    write_json(path, snapshot.to_dict(), compact=True, compress=True)
    return path


_SNAPSHOT_RESEARCH_FIELDS = ("research_verdict", "research_confidence", "research_as_of")


def backfill_snapshot_research(snapshot_path: Path, signals: pd.DataFrame) -> int:
    """Fill empty research fields of a saved run snapshot from enriched ``signals``.

    The screen saves its snapshot before the email agent seeds committed memos into
    ``output/research``, so the pipeline's research columns are empty on CI. Only
    research fields are filled; ``adjusted_signal`` keeps the screen's overlay chain.
    Returns the number of rows updated.
    """
    from value_investor.storage import read_json, resolve_json_path

    if "ticker" not in signals.columns or "research_verdict" not in signals.columns:
        return 0
    resolved = resolve_json_path(Path(snapshot_path))
    if resolved is None:
        return 0
    payload = read_json(resolved)
    by_ticker: dict[str, dict[str, Any]] = {}
    for row in signals.to_dict(orient="records"):
        verdict = row.get("research_verdict")
        if verdict is None or (isinstance(verdict, float) and pd.isna(verdict)) or not verdict:
            continue
        by_ticker[str(row.get("ticker") or "")] = {
            field: row.get(field)
            for field in _SNAPSHOT_RESEARCH_FIELDS
            if field in row and not (isinstance(row.get(field), float) and pd.isna(row.get(field)))
        }
    updated = 0
    for row in payload.get("signals") or []:
        if row.get("research_verdict"):
            continue
        fields = by_ticker.get(str(row.get("ticker") or ""))
        if not fields:
            continue
        row.update(fields)
        updated += 1
    if updated:
        write_json(resolved, payload, compact=True, compress=resolved.suffix == ".gz")
    return updated


def enforce_fcf_basis_in_snapshot(
    snapshot: dict[str, Any],
    *,
    adjusted_signal: str | None = None,
    model_results: pd.DataFrame | None = None,
    output_dir: Path | None = None,
) -> dict[str, Any]:
    """Cap buy-tier signals when FCF basis mismatch notes or flags require overlay."""
    updated = dict(snapshot)
    screen_signal = str(updated.get("signal") or "hold")
    base_adjusted = adjusted_signal or str(updated.get("adjusted_signal") or screen_signal)
    fcf = updated.get("fcf") if isinstance(updated.get("fcf"), dict) else {}
    screen_ttm = fcf.get("screen_ttm")
    if screen_ttm is None:
        screen_ttm = screen_ttm_from_row(pd.Series(updated))

    overlay, merged_adjusted, conviction = apply_fcf_export_enforcement(
        signal=screen_signal,
        adjusted_signal=base_adjusted,
        conviction_score=float(updated.get("conviction_score") or 0.0),
        action_note=str(updated.get("action_note") or ""),
        fcf_basis_overlay=bool(updated.get("fcf_basis_overlay")),
        fcf_bundle=fcf if fcf else None,
        screen_ttm=screen_ttm,
    )
    updated["adjusted_signal"] = merged_adjusted
    updated["fcf_basis_overlay"] = overlay
    updated["fcf_basis_bound"] = overlay
    updated["conviction_score"] = conviction
    fcf_out = updated.get("fcf")
    if isinstance(fcf_out, dict):
        from value_investor.scoring.fcf import finalize_fcf_basis_bundle

        updated["fcf"] = finalize_fcf_basis_bundle(fcf_out)

    piotroski_f_score = piotroski_f_score_int_from_snapshot(updated.get("piotroski_f_score"))
    if piotroski_f_score is None and model_results is not None and not model_results.empty:
        ticker = str(updated.get("ticker") or "")
        piotroski_f_score = piotroski_score_for_ticker(
            model_results[model_results["ticker"] == ticker]
        )

    ad_raw = updated.get("advertising_revenue_share")
    advertising_revenue_share = (
        float(ad_raw)
        if ad_raw is not None and not (isinstance(ad_raw, float) and pd.isna(ad_raw))
        else None
    )
    if advertising_revenue_share is None:
        ticker = str(updated.get("ticker") or "")
        if ticker:
            advertising_revenue_share = advertising_revenue_share_for_ticker(
                ticker,
                output_dir=output_dir,
            )
    overlay_fcf = resolve_free_cashflow(pd.Series(updated))
    statutory_cover = resolve_statutory_fcf_dividend_coverage(
        fcf_dividend_coverage_net=_float_or_none(updated.get("fcf_dividend_coverage_net")),
        operating_cashflow=_float_or_none(updated.get("operating_cashflow")),
        capital_expenditure=_float_or_none(updated.get("capital_expenditure")),
        dividends_paid=_float_or_none(updated.get("dividends_paid")),
        free_cashflow=overlay_fcf,
    )
    media_overlay, media_adjusted, media_conviction = (
        apply_media_cyclical_thin_fcf_export_enforcement(
            signal=screen_signal,
            adjusted_signal=str(updated.get("adjusted_signal") or merged_adjusted),
            conviction_score=float(updated.get("conviction_score") or 0.0),
            media_cyclical_thin_fcf_overlay=bool(updated.get("media_cyclical_thin_fcf_overlay")),
            advertising_revenue_share=advertising_revenue_share,
            piotroski_f_score=piotroski_f_score,
            statutory_fcf_dividend_coverage=statutory_cover,
        )
    )
    if media_overlay:
        updated["media_cyclical_thin_fcf_overlay"] = True
        updated["adjusted_signal"] = media_adjusted
        updated["conviction_score"] = media_conviction
        if advertising_revenue_share is not None:
            updated["advertising_revenue_share"] = advertising_revenue_share

    ticker = str(updated.get("ticker") or "")
    ticker_models = pd.DataFrame()
    if model_results is not None and not model_results.empty and ticker:
        ticker_models = model_results[model_results["ticker"] == ticker]

    updated = enforce_dividend_filing_headline_reconciliation_in_snapshot(
        updated,
        output_dir=output_dir,
    )
    dividend_overlay_fcf = resolve_dividend_overlay_free_cashflow(updated, output_dir=output_dir)
    bundle_kwargs = _dividend_fcf_bundle_overlay_kwargs(updated, output_dir=output_dir)

    div_overlay, cut_flagged, div_adjusted, div_conviction = (
        apply_dividend_sustainability_export_enforcement(
            signal=screen_signal,
            adjusted_signal=str(updated.get("adjusted_signal") or merged_adjusted),
            conviction_score=float(updated.get("conviction_score") or 0.0),
            dividend_sustainability_overlay=bool(updated.get("dividend_sustainability_overlay")),
            ticker_models=ticker_models,
            fcf_dividend_coverage_net=_float_or_none(updated.get("fcf_dividend_coverage_net")),
            operating_cashflow=_float_or_none(updated.get("operating_cashflow")),
            capital_expenditure=_float_or_none(updated.get("capital_expenditure")),
            dividends_paid=_float_or_none(updated.get("dividends_paid")),
            free_cashflow=dividend_overlay_fcf or overlay_fcf,
            filing_aligned=bundle_kwargs.get("filing_aligned"),
            screen_ttm=bundle_kwargs.get("screen_ttm"),
            divergence_flagged=bool(bundle_kwargs.get("divergence_flagged")),
            fcf_definition_divergence=bool(bundle_kwargs.get("fcf_definition_divergence")),
            interim_dividend_cut_pct=_float_or_none(updated.get("interim_dividend_cut_pct")),
            research_verdict=updated.get("research_verdict"),
        )
    )
    updated["interim_dividend_cut_flagged"] = cut_flagged
    if div_overlay:
        updated["dividend_sustainability_overlay"] = True
        updated["adjusted_signal"] = div_adjusted
        updated["conviction_score"] = div_conviction
    elif div_adjusted != str(updated.get("adjusted_signal") or merged_adjusted):
        updated["adjusted_signal"] = div_adjusted
        updated["conviction_score"] = div_conviction

    model_failures_raw = updated.get("model_failures")
    model_failures = dict(model_failures_raw) if isinstance(model_failures_raw, dict) else None
    moat_overlay, moat_adjusted, moat_conviction = (
        apply_statutory_fcf_moat_leverage_export_enforcement(
            signal=screen_signal,
            adjusted_signal=str(updated.get("adjusted_signal") or merged_adjusted),
            conviction_score=float(updated.get("conviction_score") or 0.0),
            ticker_models=ticker_models,
            statutory_fcf_moat_leverage_overlay=bool(
                updated.get("statutory_fcf_moat_leverage_overlay")
            ),
            fcf_dividend_coverage_net=_float_or_none(updated.get("fcf_dividend_coverage_net")),
            operating_cashflow=_float_or_none(updated.get("operating_cashflow")),
            capital_expenditure=_float_or_none(updated.get("capital_expenditure")),
            dividends_paid=_float_or_none(updated.get("dividends_paid")),
            free_cashflow=overlay_fcf,
            model_failures=model_failures,
        )
    )
    if moat_overlay:
        updated["statutory_fcf_moat_leverage_overlay"] = True
        updated["adjusted_signal"] = moat_adjusted
        updated["conviction_score"] = moat_conviction

    capped_verdict = cap_research_verdict_for_statutory_fcf_moat_leverage_overlay(
        updated.get("research_verdict"),  # type: ignore[arg-type]
        ticker_models=ticker_models,
        statutory_fcf_moat_leverage_overlay=bool(
            updated.get("statutory_fcf_moat_leverage_overlay")
        ),
        fcf_dividend_coverage_net=_float_or_none(updated.get("fcf_dividend_coverage_net")),
        operating_cashflow=_float_or_none(updated.get("operating_cashflow")),
        capital_expenditure=_float_or_none(updated.get("capital_expenditure")),
        dividends_paid=_float_or_none(updated.get("dividends_paid")),
        free_cashflow=overlay_fcf,
        model_failures=model_failures,
    )
    if capped_verdict != updated.get("research_verdict"):
        updated["research_verdict"] = capped_verdict
    updated = enforce_fcf_three_way_conviction_in_snapshot(updated, output_dir=output_dir)
    updated = enforce_neutral_watchlist_dividend_caution_in_snapshot(updated)

    from value_investor.scoring.fcf import (
        enforce_sector_cyclical_overlay_registry_in_snapshot,
        harmonize_snapshot_fcf_for_sector_overlay_registry,
    )

    fcf_export = updated.get("fcf") if isinstance(updated.get("fcf"), dict) else None
    updated = harmonize_snapshot_fcf_for_sector_overlay_registry(
        updated,
        fcf_bundle=fcf_export,
    )
    updated = enforce_healthcare_negative_fcf_overlay_in_snapshot(
        updated,
        model_results=model_results,
        harmonize_fcf=False,
    )
    updated = enforce_healthcare_price_erosion_overlay_in_snapshot(
        updated,
        model_results=model_results,
        screen_signal=screen_signal,
        fallback_adjusted=merged_adjusted,
    )

    from value_investor.scoring.uk_contractor_overlay import (
        enforce_uk_contractor_overlays_in_snapshot,
    )

    updated = enforce_uk_contractor_overlays_in_snapshot(updated, output_dir=output_dir)

    from value_investor.scoring.fcf import fcf_bundle_for_sector_overlay_registry

    registry_bundle = fcf_bundle_for_sector_overlay_registry(updated, fcf_export)
    return enforce_sector_cyclical_overlay_registry_in_snapshot(
        updated,
        model_results=model_results,
        fcf_bundle=registry_bundle or None,
    )


def _sector_cyclical_overlay_registry_stale(registry: object) -> bool:
    if not isinstance(registry, dict):
        return True
    if registry.get("registry_version") != 1:
        return True
    hooks = registry.get("hooks")
    return not isinstance(hooks, list) or len(hooks) == 0


def _ensure_sector_cyclical_overlay_snapshot_fields(
    snapshot: dict[str, Any],
    *,
    output_dir: Path | None = None,
) -> dict[str, Any]:
    """Backfill uk_contractor / public_capex taxonomy and rebuild stale sector registries."""
    from value_investor.scoring.fcf import (
        enforce_sector_cyclical_overlay_registry_in_snapshot,
        fcf_bundle_for_sector_overlay_registry,
    )
    from value_investor.scoring.uk_contractor_overlay import (
        persist_sector_override_and_contractor_snapshot_fields,
    )

    updated = dict(snapshot)
    if updated.get("uk_contractor") is None or updated.get("public_capex") is None:
        updated = persist_sector_override_and_contractor_snapshot_fields(
            updated,
            output_dir=output_dir,
        )
    if _sector_cyclical_overlay_registry_stale(updated.get("sector_cyclical_overlay_registry")):
        fcf_export = updated.get("fcf") if isinstance(updated.get("fcf"), dict) else None
        bundle = fcf_bundle_for_sector_overlay_registry(updated, fcf_export)
        updated = enforce_sector_cyclical_overlay_registry_in_snapshot(
            updated,
            fcf_bundle=bundle or None,
        )
    return updated


def memo_verdict_from_sources_dir(sources_dir: Path) -> str | None:
    """Read ``research_verdict`` from ``{ticker}/research.json`` beside ``sources/``."""
    from value_investor.storage import read_json

    meta_path = Path(sources_dir).parent / "research.json"
    if not meta_path.is_file():
        return None
    meta = read_json(meta_path)
    if not isinstance(meta, dict):
        return None
    verdict = str(meta.get("research_verdict") or "").strip()
    return verdict or None


def clamp_snapshot_research_verdict_to_memo(
    snapshot: dict[str, Any],
    memo_verdict: str | None,
) -> dict[str, Any]:
    """Ensure publish-side snapshot verdict never reads above the committed memo."""
    from value_investor.research.verdict import more_conservative_research_verdict

    if not memo_verdict:
        return snapshot
    updated = dict(snapshot)
    capped_memo = cap_research_verdict_at_accumulate(memo_verdict)
    published = cap_research_verdict_at_accumulate(updated.get("research_verdict"))  # type: ignore[arg-type]
    clamped = more_conservative_research_verdict(published, capped_memo)
    if clamped:
        updated["research_verdict"] = clamped
    elif "research_verdict" in updated:
        updated.pop("research_verdict", None)
    return updated


def merge_research_verdict_into_snapshot(
    snapshot: dict[str, Any],
    *,
    research_verdict: str | None,
    research_risk_level: str | None = None,
    research_confidence: float | None = None,
    research_rationale: str | None = None,
) -> dict[str, Any]:
    """Overlay structured research verdict fields onto a screening snapshot dict."""
    if not research_verdict:
        return enforce_fcf_basis_in_snapshot(snapshot)

    updated = dict(snapshot)
    updated["research_verdict"] = cap_research_verdict_at_accumulate(research_verdict)
    if research_risk_level is not None:
        updated["research_risk_level"] = research_risk_level
    if research_confidence is not None:
        updated["research_confidence"] = research_confidence
    if research_rationale is not None:
        updated["research_rationale"] = research_rationale

    screen_signal = str(updated.get("signal") or "hold")
    research_adjusted = compute_adjusted_signal(screen_signal, updated["research_verdict"])  # type: ignore[arg-type]
    return enforce_fcf_basis_in_snapshot(updated, adjusted_signal=research_adjusted)


def write_screening_snapshot(sources_dir: Path, snapshot: dict[str, Any]) -> Path:
    from value_investor.scoring.screening_export_guard import guard_screening_snapshot_export

    sources_dir.mkdir(parents=True, exist_ok=True)
    path = sources_dir / "screening_snapshot.json"
    output_dir = _output_dir_from_sources_dir(sources_dir)
    snapshot = clamp_snapshot_research_verdict_to_memo(
        snapshot,
        memo_verdict_from_sources_dir(sources_dir),
    )
    payload = guard_screening_snapshot_export(
        snapshot,
        output_dir=output_dir,
    )
    payload = enforce_fcf_basis_in_snapshot(payload, output_dir=output_dir)
    payload = enrich_screening_snapshot_fcf_dividend_coverage(payload, output_dir=output_dir)
    payload = enforce_dividend_yield_family_in_snapshot(payload, output_dir=output_dir)
    payload = enforce_neutral_watchlist_dividend_caution_after_yield_export(payload)
    payload = enrich_screening_snapshot_dividend_dual_fcf_research_prompts(
        payload,
        output_dir=output_dir,
    )
    payload = _ensure_sector_cyclical_overlay_snapshot_fields(payload, output_dir=output_dir)
    write_json(
        path,
        payload,
        compact=True,
        compress=False,
    )
    return path


def _output_dir_from_sources_dir(sources_dir: Path) -> Path | None:
    path = Path(sources_dir)
    if path.name != "sources":
        return None
    research_dir = path.parent.parent
    if research_dir.name != "research":
        return None
    return research_dir.parent


def refresh_snapshot_from_document(output_dir: Path, doc: Any) -> bool:
    """Merge gap-fill verdict fields into an on-disk ``screening_snapshot.json``."""
    if not doc.research_verdict:
        return False

    snapshot_path = output_dir / "research" / doc.ticker / "sources" / "screening_snapshot.json"
    if not snapshot_path.exists():
        return False

    snapshot = read_json(snapshot_path)
    if not isinstance(snapshot, dict):
        return False

    merged = merge_research_verdict_into_snapshot(
        snapshot,
        research_verdict=doc.research_verdict,
        research_risk_level=doc.research_risk_level,
        research_confidence=doc.research_confidence,
        research_rationale=doc.research_rationale,
    )
    write_screening_snapshot(snapshot_path.parent, merged)
    return True


def sync_committed_research_verdict_snapshots(
    *,
    committed_root: Path,
    tickers: list[str] | None = None,
) -> list[str]:
    """Re-align on-disk screening snapshots with committed memo verdicts (publish layer)."""
    from value_investor.research.document import ResearchDocument
    from value_investor.storage import read_json

    committed_root = Path(committed_root)
    if not committed_root.is_dir():
        return []
    wanted = {str(t).strip().upper() for t in (tickers or []) if str(t).strip()} or None
    healed: list[str] = []
    output_dir = committed_root.parent
    for meta_path in sorted(committed_root.glob("*/research.json")):
        ticker = meta_path.parent.name.strip().upper()
        if wanted is not None and ticker not in wanted:
            continue
        meta = read_json(meta_path)
        if not isinstance(meta, dict) or not str(meta.get("research_verdict") or "").strip():
            continue
        doc = ResearchDocument.from_dict(meta)
        if refresh_snapshot_from_document(output_dir, doc):
            healed.append(ticker)
    return sorted(healed)


def sync_research_verdict_snapshots(
    output_dir: Path,
    reports: list[Any],
    documents: list[Any],
) -> int:
    """Write research overlay fields back to per-ticker screening snapshots."""
    by_ticker = {doc.ticker: doc for doc in documents if doc.research_verdict}
    if not by_ticker:
        return 0

    report_by_ticker = {report.ticker: report for report in reports}
    updated = 0
    for ticker, doc in by_ticker.items():
        report = report_by_ticker.get(ticker)
        sources_dir = output_dir / "research" / ticker / "sources"
        if report is not None:
            snapshot = merge_research_verdict_into_snapshot(
                report.to_dict(),
                research_verdict=doc.research_verdict,
                research_risk_level=doc.research_risk_level,
                research_confidence=doc.research_confidence,
                research_rationale=doc.research_rationale,
            )
            write_screening_snapshot(sources_dir, snapshot)
            updated += 1
        elif refresh_snapshot_from_document(output_dir, doc):
            updated += 1
    return updated
