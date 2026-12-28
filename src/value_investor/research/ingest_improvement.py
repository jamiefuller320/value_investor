"""Deterministic ingest-only improvement pass before gap-fill."""

from __future__ import annotations

import logging
import signal
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from value_investor.ingest_backlog import (
    DEFAULT_BACKLOG_PATH,
    backlog_tickers,
    load_ingest_backlog,
    prioritize_backlog_targets,
    record_ingest_backlog_after_pass,
)
from value_investor.research.filings import (
    fetch_filings_ir_allowlist,
    install_fetch_cashflow_fallback,
    memo_quality_body_fields,
    period_body_coverage,
    refetch_euro_filings_primary_bodies,
    refetch_ir_presentation_sources,
    refetch_uk_primary_filing_bodies,
    refresh_sources_yahoo_cashflow_metrics,
    sanitize_filings_index,
    thin_zero_body_memo_needs_ingest,
)
from value_investor.research.gap_fill import DEFAULT_SUGGESTIONS_PATH
from value_investor.research.gap_fill_sources import (
    ALTERNATE_SOURCE_CATALOG,
    _market_bucket,
    attach_screen_run_manifest,
    deepen_thin_filings_if_needed,
    execute_planned_alternate_sources,
    inspect_local_sources,
    merge_ingest_ir_manifest_into_gap_fill_source_map,
    suggest_alternate_sources,
)
from value_investor.research.ingest import ingest_research_sources
from value_investor.research.ingest_bootstrap import (
    BOOTSTRAP_SEED_CAP,
    bootstrap_buy_tier_research,
    canonical_sources_dir,
    prefer_filing_index_path,
)
from value_investor.research.store import ResearchStore
from value_investor.storage import read_json, resolve_json_path, write_json
from value_investor.summary import CompanyReport

logger = logging.getLogger(__name__)


def _output_dir_under_docs(output_dir: Path) -> bool:
    """True when ``output_dir`` sits under cwd ``docs/`` (same anchor as legacy hard-coded paths)."""
    docs_root = Path("docs").resolve()
    try:
        output_dir.resolve().relative_to(docs_root)
    except ValueError:
        return False
    return True


def _ensure_scratch_latest_json(data_dir: Path) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    latest = data_dir / "latest.json"
    if not latest.is_file():
        write_json(latest, {"research": [], "reports": []}, compact=True)


def _committed_publish_dirs(
    output_dir: Path,
    *,
    committed_data_dir: Path | None,
    committed_dest_dir: Path | None,
) -> tuple[Path, Path]:
    if committed_data_dir is not None:
        data_dir = Path(committed_data_dir)
    elif not _output_dir_under_docs(output_dir):
        data_dir = output_dir.parent / "committed_docs" / "data"
        _ensure_scratch_latest_json(data_dir)
    else:
        data_dir = Path("docs/data")

    if committed_dest_dir is not None:
        dest_dir = Path(committed_dest_dir)
    elif committed_data_dir is not None or not _output_dir_under_docs(output_dir):
        dest_dir = data_dir.parent if data_dir.name == "data" else data_dir
    else:
        dest_dir = Path("docs")

    return data_dir, dest_dir


def refetch_ir_allowlist_filing_bodies(
    filings_dir: Path,
    ticker: str,
    *,
    company_name: str = "",
    max_bodies: int = 20,
    sources_dir: Path | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Ingest-improvement path: allowlisted IR results decks + ``ir_presentation_metrics.json``."""
    resolved_sources = Path(sources_dir) if sources_dir is not None else Path(filings_dir).parent
    return refetch_ir_presentation_sources(
        Path(filings_dir),
        ticker,
        company_name=company_name,
        sources_dir=resolved_sources,
        max_bodies=max_bodies,
        **kwargs,
    )


# Learning-phase default: deepen roughly full FTSE buy-tier in one weekday pass
# when compute is unconstrained (stage 2b). Re-throttle when GHA minutes bind.
DEFAULT_WEEKDAY_BATCH_MAX_TARGETS = 62
# Sunday email ingest (L123) uses the same full-buy-tier cap so new screen names
# have bodies before research/gap-fill. Do not silently drop back to a thin cap.
DEFAULT_INGEST_IMPROVEMENT_CAP = DEFAULT_WEEKDAY_BATCH_MAX_TARGETS
# Sunday email-report also needs a wall budget: without max_runtime_seconds the
# cutoff helper never fires, so OCR/PDF deepen can consume the full 6h GHA job
# and skip Send/commit (2026-09-20). Keep below job timeout-minutes headroom.
DEFAULT_EMAIL_INGEST_MAX_RUNTIME_SECONDS = 5400
DEFAULT_WEEKDAY_BOOTSTRAP_SEED_CAP = 6
DEFAULT_PER_TICKER_MAX_SECONDS = 320.0
PER_TICKER_MIN_BUDGET_SECONDS = 120.0
DEFAULT_INGEST_REFETCH_MAX_BODIES = 40
DEFAULT_BACKFILL_MAX_BODIES = 40
TRANSIENT_FETCH_RETRY_ATTEMPTS = 2
TRANSIENT_FETCH_RETRY_DELAY_SECONDS = 2.0
UNMEASURED_PRIORITY_BONUS = 10.0
# Buy-tier tickers with recurring indexed-without-body gaps — batch-prioritized in ingest pass.
BODY_GAP_BATCH_TICKERS = frozenset(
    {
        "ITV.L",
        "GFTU.L",
        "MGNS.L",
        "AEP.L",
        "FGP.L",
        "MEGP.L",
        "HIK.L",
        "TRST.L",
        # eng-20261123-01: euro_depth EVN.VI recurring indexed_without_body on stale IR hub.
        "EVN.VI",
        # eng-20261201-01: euro_depth IFX.DE thin_body until ESEF H1 rows deepen (igc-20261126-01).
        "IFX.DE",
        # eng-20261202-04: iseq20/euro_depth OIZ.IR unmeasured — allowlisted IR presentation PDFs.
        "OIZ.IR",
    }
)
BODY_GAP_BATCH_PRIORITY_BONUS = 8.0
# Buy-tier tickers with low body penetration (many indexed rows, few substantive bodies).
LOW_PENETRATION_RATIO_THRESHOLD = 0.35
LOW_PENETRATION_MIN_INDEXED = 15
LOW_PENETRATION_BATCH_TICKERS = frozenset(
    {"MEGP.L", "GFTU.L", "GSK.L", "JSG.L", "MGNS.L", "AEP.L", "IMB.L", "KLR.L", "TRST.L"}
)
LOW_PENETRATION_BATCH_PRIORITY_BONUS = 12.0
THIN_ZERO_BODY_MEMO_PRIORITY_BONUS = 14.0
# UK FY indexed without H1 row — listing refresh must run before rememo (eng-20260922-03).
UK_STATUTORY_INTERIM_LISTING_PRIORITY_BONUS = 6.0
# Buy-tier screen rows without research_verdict — queue deepen ahead of full-coverage peers.
BUY_TIER_OVERLAY_UNWIRED_PRIORITY_BONUS = 3.0
KNOWN_SOURCE_IDS = frozenset(
    {
        "companies_house_accounts",
        "investegate_rns_full",
        "company_ir_presentation",
        "sec_exhibits",
        "exchange_filings_full",
    }
)

_SOURCE_KEYWORD_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "companies_house_accounts",
        (
            "companies house",
            "filed accounts",
            "filed-accounts",
            "ixbrl",
            "ch bodies",
            "ch pdf",
            "ocr companies house",
            "consolidated statement",
            "consolidated cash-flow",
            "cash-flow statement",
            "pension note",
            "borrowings",
            "covenant",
            "segment note",
            "segment information",
        ),
    ),
    (
        "investegate_rns_full",
        (
            "investegate",
            "rns direct",
            "lse rns",
            "google news redirect",
            "google news wrapper",
            "full investegate",
        ),
    ),
    (
        "company_ir_presentation",
        (
            "ir presentation",
            "results presentation",
            "investor relations",
            "investor pages",
            "company_ir",
            "annual report pdf",
            "results deck",
            "capital markets",
            "allowlisted ir",
            "ir allowlist",
            "ir url",
            "cash-flow note",
            "cash flow statement",
            "exceptional item",
            "related party",
            "segment information",
            "geographic segment",
        ),
    ),
    (
        "sec_exhibits",
        (
            "sec ",
            "edgar",
            "20-f",
            "6-k",
            "10-k",
            "10-q",
            "sedar",
            "aif",
        ),
    ),
    (
        "exchange_filings_full",
        (
            "euronext",
            "asx announcement",
            "hkex",
            "exchange filing",
            "sedar+",
            "national register",
            "announcement full-text",
        ),
    ),
)


@dataclass
class IngestImprovementTarget:
    ticker: str
    name: str
    signal: str
    filings_total: int = 0
    filings_with_body: int = 0
    indexed_without_body: int = 0
    ingest_suggestion_count: int = 0
    priority_score: float = 0.0


@dataclass
class IngestImprovementSummary:
    targets: list[IngestImprovementTarget] = field(default_factory=list)
    results: list[dict[str, Any]] = field(default_factory=list)
    improved: int = 0
    skipped: int = 0
    errors: list[str] = field(default_factory=list)
    partial: bool = False
    runtime_seconds: float = 0.0
    runtime_cutoff: bool = False
    targets_planned: int = 0
    targets_completed: int = 0
    targets_deferred: int = 0
    cutoff_reason: str | None = None
    discovery_scan: dict[str, Any] | None = None
    research_index_reconcile: dict[str, Any] | None = None
    research_publish_reconcile: dict[str, Any] | None = None
    research_publish_triangle: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "targets": [
                {
                    "ticker": target.ticker,
                    "name": target.name,
                    "signal": target.signal,
                    "filings_total": target.filings_total,
                    "filings_with_body": target.filings_with_body,
                    "indexed_without_body": target.indexed_without_body,
                    "ingest_suggestion_count": target.ingest_suggestion_count,
                    "priority_score": target.priority_score,
                }
                for target in self.targets
            ],
            "results": self.results,
            "improved": self.improved,
            "skipped": self.skipped,
            "errors": self.errors,
            "partial": self.partial,
            "runtime_seconds": round(self.runtime_seconds, 1),
            "runtime_cutoff": self.runtime_cutoff,
            "targets_planned": self.targets_planned,
            "targets_completed": self.targets_completed,
            "targets_deferred": self.targets_deferred,
            "cutoff_reason": self.cutoff_reason,
            "discovery_scan": self.discovery_scan,
            "research_index_reconcile": self.research_index_reconcile,
            "research_publish_reconcile": self.research_publish_reconcile,
            "research_publish_triangle": self.research_publish_triangle,
        }
        return payload


def map_suggestion_to_source_ids(suggestion: str) -> list[str]:
    """Map free-text ingest suggestions to known alternate source fetcher ids."""
    text = str(suggestion or "").lower()
    matched: list[str] = []
    for source_id, keywords in _SOURCE_KEYWORD_RULES:
        if any(keyword in text for keyword in keywords):
            matched.append(source_id)
    return matched


def _load_ingest_suggestions(path: Path) -> dict[str, list[dict[str, Any]]]:
    if not path.exists():
        return {}
    try:
        payload = read_json(path)
    except (OSError, ValueError, TypeError):
        return {}
    by_ticker: dict[str, list[dict[str, Any]]] = {}
    for row in payload.get("suggestions") or []:
        if str(row.get("area") or "").lower() != "ingest":
            continue
        ticker = str(row.get("ticker") or "").strip().upper()
        if not ticker:
            continue
        by_ticker.setdefault(ticker, []).append(row)
    return by_ticker


def _resolve_sources_dir(store: ResearchStore, ticker: str, output_dir: Path) -> Path:
    return canonical_sources_dir(output_dir, ticker)


def _filing_coverage(store: ResearchStore, ticker: str, output_dir: Path) -> dict[str, int]:
    from value_investor.engineering_queue import _coverage_from_index

    coverage = {
        "filings_total": 0,
        "filings_annual": 0,
        "filings_interim": 0,
        "filings_trading_update": 0,
        "filings_with_body": 0,
        "indexed_without_body": 0,
        "annual_with_body": 0,
        "interim_with_body": 0,
        "trading_update_with_body": 0,
    }
    index_path = prefer_filing_index_path(ticker, output_dir=output_dir)
    if index_path is None:
        return coverage
    measured = _coverage_from_index(index_path)
    coverage.update(measured)
    try:
        index = read_json(index_path)
        filings = list(index.get("filings") or [])
        from value_investor.research.filings import (
            _propagate_bodies_across_shared_filing_ids,
            filing_counts_toward_body_penetration,
            filing_lacks_material_body,
        )

        filings, _ = _propagate_bodies_across_shared_filing_ids(filings)
        coverage["indexed_without_body"] = sum(
            1 for row in filings if filing_lacks_material_body(row)
        )

        material = [row for row in filings if filing_counts_toward_body_penetration(row)]
        coverage["material_filings_total"] = len(material)
        coverage["material_filings_with_body"] = sum(1 for row in material if row.get("has_body"))
        period_cov = period_body_coverage(filings)
        coverage["filings_annual"] = int(period_cov["annual"]["total"])
        coverage["filings_interim"] = int(period_cov["interim"]["total"])
        coverage["filings_trading_update"] = int(period_cov["trading_update"]["total"])
        coverage["annual_with_body"] = int(period_cov["annual"]["with_body"])
        coverage["interim_with_body"] = int(period_cov["interim"]["with_body"])
        coverage["trading_update_with_body"] = int(period_cov["trading_update"]["with_body"])
    except (OSError, ValueError, TypeError):
        pass
    return coverage


def _research_json_for_filing_index(index_path: Path) -> Path | None:
    """``.../TICKER/sources/filings/filings_index.json`` → ``research.json``."""
    try:
        candidate = index_path.parent.parent.parent / "research.json"
    except (IndexError, AttributeError):
        return None
    return candidate if candidate.is_file() else None


def _thin_zero_body_memo_ingest_gap(
    *,
    ticker: str,
    company_name: str,
    output_dir: Path,
    coverage: dict[str, int],
) -> bool:
    """Thin focus-library memos with memo_bodies=0 still need ingest before rememo."""
    index_path = prefer_filing_index_path(ticker, output_dir=output_dir)
    if index_path is None:
        return False
    research_json = _research_json_for_filing_index(index_path)
    if research_json is None:
        return False
    try:
        meta = read_json(research_json)
    except (OSError, ValueError, TypeError):
        return False
    if not isinstance(meta, dict):
        return False
    grade, memo_bodies = memo_quality_body_fields(meta)
    return thin_zero_body_memo_needs_ingest(
        grade=grade,
        memo_bodies=memo_bodies,
        filings_dir=index_path.parent,
        company_name=company_name,
        ticker=ticker,
        indexed_without_body=int(coverage.get("indexed_without_body") or 0),
    )


def _penetration_index_counts(coverage: dict[str, int]) -> tuple[int, int]:
    """(indexed_total, with_body) for penetration — prefer material-only when measured."""
    material_total = int(coverage.get("material_filings_total") or 0)
    if material_total > 0:
        return material_total, int(coverage.get("material_filings_with_body") or 0)
    return int(coverage.get("filings_total") or 0), int(coverage.get("filings_with_body") or 0)


def _body_penetration_ratio(coverage: dict[str, int]) -> float:
    """Fraction of indexed filings that carry on-disk bodies."""
    total, with_body = _penetration_index_counts(coverage)
    if total <= 0:
        return 1.0
    return with_body / total


def _is_low_penetration_pack(coverage: dict[str, int], *, ticker: str = "") -> bool:
    """
    True when a buy-tier ticker has many indexed rows but thin body penetration.

    Targets initial-mode memos stuck at adequate source quality despite a full index.
    """
    total, with_body = _penetration_index_counts(coverage)
    if total < LOW_PENETRATION_MIN_INDEXED:
        return False
    ratio = _body_penetration_ratio(coverage)
    if ratio >= LOW_PENETRATION_RATIO_THRESHOLD:
        return False
    upper = ticker.upper()
    if upper in LOW_PENETRATION_BATCH_TICKERS:
        return True
    return with_body <= 20 and total >= 40


def _is_uk_listed(*, market: str | None, ticker: str) -> bool:
    return _market_bucket(market, ticker) == "uk"


def _intensive_refetch_before_source_ingest(
    *,
    intensive_gap_closure: bool,
    require_outstanding_gaps: bool,
    pin_tickers: list[str] | None,
) -> bool:
    """
    Run primary body refetch before ``ingest_research_sources`` on intensive pins.

    Gap-closure verification pins (e.g. ITV.L, igc-20261113-02) otherwise spend the
    per-ticker budget on CH listing deepen and news before Investegate refetch runs,
    yielding 0/0 refetch stats while indexed-without-body gaps remain.
    """
    if not pin_tickers:
        return False
    if intensive_gap_closure:
        return True
    return bool(require_outstanding_gaps)


def _library_thin_body_pack_gap(coverage: dict[str, int], *, ticker: str) -> bool:
    """Buy-tier library names with <3 statutory bodies but no indexed-without-body rows (IFX.DE)."""
    if ticker.upper() not in BODY_GAP_BATCH_TICKERS:
        return False
    total = int(coverage.get("filings_total") or 0)
    with_body = int(coverage.get("filings_with_body") or 0)
    if total == 0 or with_body == 0:
        return False
    if int(coverage.get("indexed_without_body") or 0) > 0:
        return False
    return with_body < max(3, total // 2)


def _uk_statutory_interim_listing_missing(coverage: dict[str, int], *, ticker: str) -> bool:
    """UK issuer with bodied annual index but no interim row (e.g. fresh H1 RNS)."""
    if not ticker.upper().endswith(".L"):
        return False
    if int(coverage.get("filings_annual") or 0) < 1:
        return False
    if int(coverage.get("annual_with_body") or 0) < 1:
        return False
    return int(coverage.get("filings_interim") or 0) == 0


def _has_outstanding_ingest_gap(coverage: dict[str, int], *, ticker: str = "") -> bool:
    """True when indexed filings or period buckets still lack bodies."""
    if coverage["filings_total"] == 0:
        return True
    if _uk_statutory_interim_listing_missing(coverage, ticker=ticker):
        return True
    if coverage["indexed_without_body"] > 0:
        return True
    if _library_thin_body_pack_gap(coverage, ticker=ticker):
        return True
    if _is_low_penetration_pack(coverage, ticker=ticker):
        return True
    if coverage["filings_with_body"] == 0 and coverage["filings_total"] > 0:
        return True
    annual_gap = max(
        0,
        coverage["filings_annual"] - coverage.get("annual_with_body", 0),
    )
    interim_gap = max(
        0,
        coverage["filings_interim"] - coverage.get("interim_with_body", 0),
    )
    trading_gap = max(
        0,
        coverage.get("filings_trading_update", 0) - coverage.get("trading_update_with_body", 0),
    )
    return annual_gap > 0 or interim_gap > 0 or trading_gap > 0


def _priority_score(
    coverage: dict[str, int],
    suggestions: list[dict[str, Any]],
    *,
    signal: str,
    market: str | None = None,
    ticker: str = "",
    discovery_bonus: float = 0.0,
) -> float:
    score = 0.0
    if coverage["filings_total"] == 0:
        score += 12.0 + UNMEASURED_PRIORITY_BONUS
    elif coverage["indexed_without_body"] > 0:
        score += 6.0 + min(coverage["indexed_without_body"], 10)
    else:
        annual_gap = max(
            0,
            coverage["filings_annual"] - coverage.get("annual_with_body", 0),
        )
        interim_gap = max(
            0,
            coverage["filings_interim"] - coverage.get("interim_with_body", 0),
        )
        if annual_gap > 0:
            score += 4.0 + min(annual_gap, 5)
        if interim_gap > 0:
            score += 2.0 + min(interim_gap, 3)
        trading_gap = max(
            0,
            coverage.get("filings_trading_update", 0) - coverage.get("trading_update_with_body", 0),
        )
        if trading_gap > 0:
            score += 0.5
    if (
        coverage["filings_with_body"] == 0
        and coverage["filings_total"] > 0
        and _is_uk_listed(market=market, ticker=ticker)
    ):
        score += 4.0
    if coverage["filings_with_body"] == 0 and coverage["filings_total"] > 0:
        score += 50.0
    if _uk_statutory_interim_listing_missing(coverage, ticker=ticker):
        score += UK_STATUTORY_INTERIM_LISTING_PRIORITY_BONUS
    for row in suggestions:
        priority = str(row.get("priority") or "").lower()
        if priority == "high":
            score += 3.0
        elif priority == "medium":
            score += 1.5
        else:
            score += 0.5
    if signal == "strong_buy":
        score += 2.0
    if ticker.upper() in BODY_GAP_BATCH_TICKERS and (
        coverage["indexed_without_body"] > 0 or _library_thin_body_pack_gap(coverage, ticker=ticker)
    ):
        score += BODY_GAP_BATCH_PRIORITY_BONUS
    if _is_low_penetration_pack(coverage, ticker=ticker):
        score += LOW_PENETRATION_BATCH_PRIORITY_BONUS + min(
            int(coverage["filings_total"] - coverage["filings_with_body"]),
            15,
        )
    if discovery_bonus > 0:
        score += float(discovery_bonus)
    return score


def _priority_score_for_report(
    report: CompanyReport,
    coverage: dict[str, int],
    suggestions: list[dict[str, Any]],
    *,
    market: str | None,
    discovery_bonus: float,
    output_dir: Path,
) -> float:
    score = _priority_score(
        coverage,
        suggestions,
        signal=report.signal,
        market=market,
        ticker=report.ticker,
        discovery_bonus=discovery_bonus,
    )
    if _thin_zero_body_memo_ingest_gap(
        ticker=report.ticker,
        company_name=report.name,
        output_dir=output_dir,
        coverage=coverage,
    ):
        score += THIN_ZERO_BODY_MEMO_PRIORITY_BONUS
    if report.signal in ("strong_buy", "buy") and not str(report.research_verdict or "").strip():
        score += BUY_TIER_OVERLAY_UNWIRED_PRIORITY_BONUS
    return score


def select_ingest_improvement_targets(
    reports: list[CompanyReport],
    *,
    output_dir: Path,
    suggestions_path: Path = DEFAULT_SUGGESTIONS_PATH,
    max_targets: int = DEFAULT_INGEST_IMPROVEMENT_CAP,
    backlog_tickers: list[str] | None = None,
    require_outstanding_gaps: bool = False,
    pin_tickers: list[str] | None = None,
    discovery_bonus_by_ticker: dict[str, float] | None = None,
) -> list[IngestImprovementTarget]:
    """Rank buy-tier tickers that need ingest hardening before gap-fill."""
    store = ResearchStore(output_dir)
    suggestions_by_ticker = _load_ingest_suggestions(suggestions_path)
    discovery_bonus_by_ticker = discovery_bonus_by_ticker or {}
    candidates: list[IngestImprovementTarget] = []
    pin_set = {str(t or "").strip().upper() for t in (pin_tickers or []) if str(t or "").strip()}

    for report in reports:
        if report.signal not in ("strong_buy", "buy"):
            continue
        if pin_set and report.ticker.upper() not in pin_set:
            continue
        coverage = _filing_coverage(store, report.ticker, output_dir)
        suggestions = suggestions_by_ticker.get(report.ticker.upper(), [])
        discovery_bonus = float(discovery_bonus_by_ticker.get(report.ticker.upper()) or 0.0)
        market = "ftse350" if report.ticker.upper().endswith(".L") else None
        score = _priority_score_for_report(
            report,
            coverage,
            suggestions,
            market=market,
            discovery_bonus=discovery_bonus,
            output_dir=output_dir,
        )
        if score <= 0:
            continue
        thin_memo_gap = _thin_zero_body_memo_ingest_gap(
            ticker=report.ticker,
            company_name=report.name,
            output_dir=output_dir,
            coverage=coverage,
        )
        if require_outstanding_gaps and not _has_outstanding_ingest_gap(
            coverage,
            ticker=report.ticker,
        ):
            # Discovery hits still qualify — new index rows need deepen even without
            # prior outstanding gaps.
            if discovery_bonus <= 0 and not thin_memo_gap:
                continue
        candidates.append(
            IngestImprovementTarget(
                ticker=report.ticker,
                name=report.name,
                signal=report.signal,
                filings_total=coverage["filings_total"],
                filings_with_body=coverage["filings_with_body"],
                indexed_without_body=coverage["indexed_without_body"],
                ingest_suggestion_count=len(suggestions),
                priority_score=score,
            )
        )

    candidates.sort(
        key=lambda row: (
            -row.priority_score,
            row.indexed_without_body,
            -row.ingest_suggestion_count,
        )
    )
    if backlog_tickers:
        candidates = prioritize_backlog_targets(candidates, backlog_tickers)
    return candidates[: max(0, int(max_targets))]


def _catalog_item(source_id: str, *, market: str | None, ticker: str) -> dict[str, str] | None:
    bucket = _market_bucket(market, ticker)
    catalog = list(ALTERNATE_SOURCE_CATALOG.get(bucket) or [])
    catalog.extend(
        item
        for item in ALTERNATE_SOURCE_CATALOG["default"]
        if item["id"] not in {row["id"] for row in catalog}
    )
    for item in catalog:
        if item.get("id") == source_id:
            return dict(item)
    return None


def _planned_sources_for_ticker(
    *,
    ticker: str,
    market: str | None,
    inventory: dict[str, Any],
    ingest_suggestions: list[dict[str, Any]],
    open_questions: list[str] | None = None,
    filings_with_body: int | None = None,
) -> list[dict[str, Any]]:
    questions = open_questions or [
        "Obtain annual and interim regulatory filing bodies for FINANCIAL REVIEW."
    ]
    ranked: dict[str, dict[str, Any]] = {}
    with_body = (
        int(filings_with_body)
        if filings_with_body is not None
        else int((inventory.get("filings_summary") or {}).get("with_body") or 0)
    )

    if _is_uk_listed(market=market, ticker=ticker) and with_body == 0:
        ch_item = _catalog_item("companies_house_accounts", market=market, ticker=ticker)
        if ch_item is not None:
            ranked["companies_house_accounts"] = {**ch_item, "score": "10"}

    if fetch_filings_ir_allowlist(ticker):
        ir_item = _catalog_item("company_ir_presentation", market=market, ticker=ticker)
        if ir_item is not None:
            existing = ranked.get("company_ir_presentation")
            score = "8"
            if existing is None or int(existing.get("score") or 0) < int(score):
                ranked["company_ir_presentation"] = {**ir_item, "score": score}

    if _is_uk_listed(market=market, ticker=ticker) and _is_low_penetration_pack(
        {
            "filings_total": int((inventory.get("filings_summary") or {}).get("total") or 0),
            "filings_with_body": with_body,
        },
        ticker=ticker,
    ):
        for source_id in ("companies_house_accounts", "investegate_rns_full"):
            item = _catalog_item(source_id, market=market, ticker=ticker)
            if item is None:
                continue
            existing = ranked.get(source_id)
            score = "9"
            if existing is None or int(existing.get("score") or 0) < int(score):
                ranked[source_id] = {**item, "score": score}

    for row in ingest_suggestions:
        for source_id in map_suggestion_to_source_ids(str(row.get("suggestion") or "")):
            item = _catalog_item(source_id, market=market, ticker=ticker)
            if item is None:
                continue
            priority = str(row.get("priority") or "medium").lower()
            score = {"high": 5, "medium": 3, "low": 1}.get(priority, 2)
            existing = ranked.get(source_id)
            if existing is None or int(existing.get("score") or 0) < score:
                ranked[source_id] = {**item, "score": str(score)}

    for item in suggest_alternate_sources(
        ticker=ticker,
        market=market,
        inventory=inventory,
        open_questions=questions,
    ):
        source_id = str(item.get("id") or "")
        if source_id not in KNOWN_SOURCE_IDS:
            continue
        existing = ranked.get(source_id)
        candidate_score = int(item.get("score") or 0)
        if existing is None or int(existing.get("score") or 0) < candidate_score:
            ranked[source_id] = dict(item)

    planned = sorted(
        ranked.values(),
        key=lambda row: int(row.get("score") or 0),
        reverse=True,
    )
    return planned[:3]


def _is_transient_http_fetch_error(exc: BaseException) -> bool:
    """True for curl_cffi/yfinance-style HTTP failures that may succeed on retry."""
    message = str(exc).lower()
    exc_name = type(exc).__name__.lower()
    if "failed to perform" in message:
        return True
    if "httperror" in exc_name or "curlerror" in exc_name or "httperror" in message:
        if any(code in message for code in ("502", "503", "504", "429", "520")):
            return True
        return True
    return any(
        marker in message
        for marker in (
            "timed out",
            "timeout",
            "temporarily unavailable",
            "connection reset",
            "503",
            "502",
            "429",
        )
    )


def _invoke_with_transient_fetch_retry(
    fn: Any,
    /,
    *args: Any,
    **kwargs: Any,
) -> Any:
    """Call a filing fetch helper once, retrying transient HTTP/curl errors."""
    last_exc: BaseException | None = None
    for attempt in range(1, TRANSIENT_FETCH_RETRY_ATTEMPTS + 1):
        try:
            return fn(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001 — retry only transient fetch failures
            last_exc = exc
            if attempt >= TRANSIENT_FETCH_RETRY_ATTEMPTS or not _is_transient_http_fetch_error(exc):
                raise
            delay = TRANSIENT_FETCH_RETRY_DELAY_SECONDS * attempt
            logger.warning(
                "Transient fetch error in %s (attempt %d/%d): %s; retrying in %.1fs",
                getattr(fn, "__name__", "fetch"),
                attempt,
                TRANSIENT_FETCH_RETRY_ATTEMPTS,
                exc,
                delay,
            )
            time.sleep(delay)
    assert last_exc is not None
    raise last_exc


def _run_improvement_primary_body_refetch(
    *,
    target: IngestImprovementTarget,
    market: str | None,
    sources_dir: Path,
    target_max_bodies: int,
    prune_failed_residual_fetches: bool,
    inventory: dict[str, Any],
    before: int,
) -> dict[str, Any]:
    """UK/Euro primary + mandatory IR refetch for one ingest-improvement ticker."""
    ch_refetch: dict[str, Any] = {}
    ch_annual_year_in_numbers: dict[str, Any] = {}
    investegate_refetch: dict[str, Any] = {}
    ticker_rns_refetch: dict[str, Any] = {}
    indexed_refetch: dict[str, Any] = {}
    residual_refetch: dict[str, Any] = {}
    euro_primary: dict[str, Any] = {}
    ir_refetch: dict[str, Any] = {}
    ir_presentation_metrics: dict[str, Any] = {}
    ir_allowlist_ensure: dict[str, Any] = {}
    if _is_uk_listed(market=market, ticker=target.ticker):
        primary_refetch = _invoke_with_transient_fetch_retry(
            refetch_uk_primary_filing_bodies,
            sources_dir / "filings",
            ticker=target.ticker,
            company_name=target.name,
            max_bodies=target_max_bodies,
        )
        ch_refetch = dict(primary_refetch.get("companies_house") or {})
        indexed_refetch = dict(primary_refetch.get("rns") or {})
        investegate_refetch = dict(indexed_refetch.get("investegate") or {})
        ticker_rns_refetch = dict(indexed_refetch.get("ticker_rns") or {})
        residual_refetch = dict(primary_refetch.get("residual") or {})
        if int(primary_refetch.get("fetched") or 0) > 0:
            inventory = inspect_local_sources(sources_dir)
            before = int(
                (inventory.get("filings_summary") or {}).get("with_body")
                or inventory.get("filings_indexed_bodies")
                or before
            )
        from value_investor.research.filings import extract_ch_annual_year_in_numbers
        from value_investor.research.ingest import attach_ch_annual_year_in_numbers

        ch_annual_year_in_numbers = extract_ch_annual_year_in_numbers(
            sources_dir / "filings",
            target.ticker,
            sources_dir=sources_dir,
        )
        financials_path = sources_dir / "financials_annual.json"
        resolved_financials = resolve_json_path(financials_path)
        if resolved_financials is not None:
            try:
                financials_payload = read_json(resolved_financials)
                merged_financials = attach_ch_annual_year_in_numbers(
                    financials_payload,
                    filings_dir=sources_dir / "filings",
                    ticker=target.ticker,
                    sources_dir=sources_dir,
                )
                if merged_financials.get("ch_annual_year_in_numbers"):
                    write_json(
                        financials_path,
                        merged_financials,
                        compact=True,
                        compress=False,
                    )
            except (OSError, ValueError, TypeError):
                pass
    else:
        from value_investor.research.filings import (
            ensure_ir_allowlist_direct_filings_ingested,
            ir_allowlist_direct_eligible,
        )

        filings_total = int((inventory.get("filings_summary") or {}).get("total") or 0)
        if (
            ir_allowlist_direct_eligible(target.ticker)
            and before <= 0
            and filings_total == 0
        ):
            ir_allowlist_ensure = _invoke_with_transient_fetch_retry(
                ensure_ir_allowlist_direct_filings_ingested,
                sources_dir,
                ticker=target.ticker,
                company_name=target.name,
                market=market,
                deepen_history=True,
                max_bodies=target_max_bodies,
            )
            if int(ir_allowlist_ensure.get("fetched") or 0) > 0:
                inventory = inspect_local_sources(sources_dir)
                before = int(
                    (inventory.get("filings_summary") or {}).get("with_body")
                    or inventory.get("filings_indexed_bodies")
                    or before
                )
        euro_primary = _invoke_with_transient_fetch_retry(
            refetch_euro_filings_primary_bodies,
            sources_dir / "filings",
            ticker=target.ticker,
            company_name=target.name,
            max_bodies=target_max_bodies,
            prune_failed_residual_fetches=prune_failed_residual_fetches,
        )
        residual_refetch = dict(euro_primary.get("residual") or {})
        if int(euro_primary.get("fetched") or 0) > 0:
            inventory = inspect_local_sources(sources_dir)
            before = int(
                (inventory.get("filings_summary") or {}).get("with_body")
                or inventory.get("filings_indexed_bodies")
                or before
            )
    ir_allowlist_rows = fetch_filings_ir_allowlist(target.ticker)
    if ir_allowlist_rows:
        if _is_uk_listed(market=market, ticker=target.ticker):
            ir_refetch = _invoke_with_transient_fetch_retry(
                refetch_ir_allowlist_filing_bodies,
                sources_dir / "filings",
                target.ticker,
                company_name=target.name,
                max_bodies=target_max_bodies,
                sources_dir=sources_dir,
            )
        else:
            ir_refetch = dict(euro_primary.get("ir_allowlist") or {})
            if int(ir_refetch.get("fetched") or 0) <= 0:
                ir_refetch = _invoke_with_transient_fetch_retry(
                    refetch_ir_allowlist_filing_bodies,
                    sources_dir / "filings",
                    target.ticker,
                    company_name=target.name,
                    max_bodies=target_max_bodies,
                    sources_dir=sources_dir,
                )
        ir_refetch["mandatory"] = True
        ir_refetch["allowlist_count"] = len(ir_allowlist_rows)
        if ir_allowlist_ensure and not ir_allowlist_ensure.get("skipped"):
            ensure_ir = dict(ir_allowlist_ensure.get("ir_refetch") or {})
            ir_refetch["attempted"] = max(
                int(ir_refetch.get("attempted") or 0),
                int(ensure_ir.get("attempted") or 0),
                int(ir_allowlist_ensure.get("attempted") or 0),
            )
            ir_refetch["fetched"] = max(
                int(ir_refetch.get("fetched") or 0),
                int(ensure_ir.get("fetched") or 0),
                int(ir_allowlist_ensure.get("fetched") or 0),
            )
        ir_presentation_metrics = dict(ir_refetch.get("ir_presentation_metrics") or {})
        if not ir_presentation_metrics:
            from value_investor.research.filings import extract_ir_presentation_metrics

            full_metrics = extract_ir_presentation_metrics(
                sources_dir / "filings",
                target.ticker,
                sources_dir=sources_dir,
            )
            ir_presentation_metrics = {
                "bridge_count": full_metrics.get("bridge_count", 0),
                "segment_split_count": full_metrics.get("segment_split_count", 0),
                "lease_maturity_count": full_metrics.get("lease_maturity_count", 0),
                "mandatory": full_metrics.get("mandatory", False),
            }
        from value_investor.research.filings import extract_filing_interim_financials
        from value_investor.research.ingest import attach_filing_interim_financials

        extract_filing_interim_financials(
            sources_dir / "filings",
            target.ticker,
            sources_dir=sources_dir,
        )
        financials_path = sources_dir / "financials_annual.json"
        resolved_financials = resolve_json_path(financials_path)
        if resolved_financials is not None:
            try:
                financials_payload = read_json(resolved_financials)
                merged_financials = attach_filing_interim_financials(
                    financials_payload,
                    filings_dir=sources_dir / "filings",
                    ticker=target.ticker,
                    sources_dir=sources_dir,
                )
                if merged_financials.get("filing_interim_financials"):
                    write_json(
                        financials_path,
                        merged_financials,
                        compact=True,
                        compress=False,
                    )
            except (OSError, ValueError, TypeError):
                pass
        if int(ir_refetch.get("fetched") or 0) > 0:
            inventory = inspect_local_sources(sources_dir)
            before = int(
                (inventory.get("filings_summary") or {}).get("with_body")
                or inventory.get("filings_indexed_bodies")
                or before
            )
    return {
        "inventory": inventory,
        "before": before,
        "ch_refetch": ch_refetch,
        "ch_annual_year_in_numbers": ch_annual_year_in_numbers,
        "investegate_refetch": investegate_refetch,
        "ticker_rns_refetch": ticker_rns_refetch,
        "indexed_refetch": indexed_refetch,
        "residual_refetch": residual_refetch,
        "euro_primary": euro_primary,
        "ir_refetch": ir_refetch,
        "ir_presentation_metrics": ir_presentation_metrics,
    }


def _ingest_pass_should_cutoff(
    started: float,
    *,
    max_runtime_seconds: float | None,
    per_ticker_max_seconds: float | None,
) -> tuple[bool, str | None]:
    if max_runtime_seconds is None:
        return False, None
    elapsed = time.monotonic() - started
    if elapsed >= max_runtime_seconds:
        return True, "runtime_budget"
    if (
        per_ticker_max_seconds is not None
        and elapsed + per_ticker_max_seconds > max_runtime_seconds
    ):
        return True, "per_ticker_budget"
    return False, None


class IngestPassInterrupted(BaseException):
    """SIGTERM asked the ingest pass to flush a partial summary and return."""

    def __init__(self, reason: str = "sigterm") -> None:
        self.reason = reason
        super().__init__(reason)


class TickerBudgetExceeded(BaseException):
    """Hard per-ticker deadline fired (SIGALRM). Not an Exception, so fetch retries do not swallow it."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


_SIGTERM_STACK: list[Any] = []
_TICKER_DEADLINE_ARMED = False
_TICKER_DEADLINE_PREVIOUS: Any = None


def ticker_deadline_budget(
    started: float,
    *,
    max_runtime_seconds: float | None,
    per_ticker_max_seconds: float | None,
    now: float | None = None,
) -> tuple[float | None, str | None]:
    """Seconds to allow the current ticker, and why that cap is the tighter one.

    ``None`` seconds means no hard interrupt (no slot budget and no per-ticker cap).
    """
    current = time.monotonic() if now is None else float(now)
    remaining: float | None = None
    if max_runtime_seconds is not None and float(max_runtime_seconds) > 0:
        remaining = max(0.0, float(max_runtime_seconds) - (current - float(started)))
    per_ticker: float | None = None
    if per_ticker_max_seconds is not None and float(per_ticker_max_seconds) > 0:
        per_ticker = float(per_ticker_max_seconds)
    if remaining is None and per_ticker is None:
        return None, None
    if remaining is None:
        return per_ticker, "per_ticker_budget"
    if per_ticker is None or remaining <= per_ticker:
        return remaining, "runtime_budget"
    return per_ticker, "per_ticker_budget"


def _signals_usable() -> bool:
    return (
        threading.current_thread() is threading.main_thread()
        and hasattr(signal, "setitimer")
        and hasattr(signal, "SIGALRM")
    )


def _arm_ticker_deadline(seconds: float | None, reason: str) -> None:
    """Raise ``TickerBudgetExceeded`` when *seconds* elapses inside this ticker."""
    global _TICKER_DEADLINE_ARMED, _TICKER_DEADLINE_PREVIOUS
    if seconds is None or not _signals_usable():
        return
    if seconds <= 0:
        raise TickerBudgetExceeded(reason)

    def _handler(signum: int, frame: Any) -> None:  # noqa: ARG001
        if not _TICKER_DEADLINE_ARMED:
            return
        raise TickerBudgetExceeded(reason)

    _TICKER_DEADLINE_PREVIOUS = signal.signal(signal.SIGALRM, _handler)
    _TICKER_DEADLINE_ARMED = True
    signal.setitimer(signal.ITIMER_REAL, max(float(seconds), 0.001))


def _disarm_ticker_deadline() -> None:
    global _TICKER_DEADLINE_ARMED, _TICKER_DEADLINE_PREVIOUS
    if not _TICKER_DEADLINE_ARMED:
        return
    _TICKER_DEADLINE_ARMED = False
    if _signals_usable():
        signal.setitimer(signal.ITIMER_REAL, 0)
        # Drop a SIGALRM already queued for the deadline handler before restoring
        # the previous disposition (often SIG_DFL, which would kill the process).
        signal.signal(signal.SIGALRM, signal.SIG_IGN)
    previous = _TICKER_DEADLINE_PREVIOUS
    _TICKER_DEADLINE_PREVIOUS = None
    if previous is not None and _signals_usable():
        signal.signal(signal.SIGALRM, previous)


def _push_ingest_sigterm_handler() -> None:
    if not hasattr(signal, "SIGTERM") or threading.current_thread() is not threading.main_thread():
        _SIGTERM_STACK.append(None)
        return
    previous = signal.getsignal(signal.SIGTERM)

    def _handler(signum: int, frame: Any) -> None:  # noqa: ARG001
        raise IngestPassInterrupted("sigterm")

    signal.signal(signal.SIGTERM, _handler)
    _SIGTERM_STACK.append(previous)


def _pop_ingest_sigterm_handler() -> None:
    if not _SIGTERM_STACK:
        return
    previous = _SIGTERM_STACK.pop()
    if previous is not None and hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, previous)


def _record_ticker_budget_hit(
    summary: IngestImprovementSummary,
    target: IngestImprovementTarget,
    reason: str,
) -> None:
    summary.results.append(
        {
            "ticker": target.ticker,
            "name": target.name,
            "improved": False,
            "ticker_budget_hit": True,
            "cutoff_reason": reason,
        }
    )
    summary.errors.append(f"{target.ticker}: ticker deadline ({reason})")
    logger.warning(
        "Ingest ticker %s aborted (%s); keeping bodies already written",
        target.ticker,
        reason,
    )


def _finalize_ingest_cutoff(summary: IngestImprovementSummary, reason: str | None) -> None:
    summary.partial = True
    summary.runtime_cutoff = True
    summary.cutoff_reason = reason
    summary.targets_planned = len(summary.targets)
    summary.targets_completed = len(summary.results)
    summary.targets_deferred = max(0, summary.targets_planned - summary.targets_completed)


def run_ingest_improvement_pass(
    *,
    reports: list[CompanyReport],
    output_dir: Path,
    market: str | None = None,
    max_targets: int = DEFAULT_INGEST_IMPROVEMENT_CAP,
    suggestions_path: Path = DEFAULT_SUGGESTIONS_PATH,
    bootstrap_seed_cap: int | None = None,
    max_runtime_seconds: float | None = None,
    per_ticker_max_seconds: float | None = DEFAULT_PER_TICKER_MAX_SECONDS,
    backlog_path: Path = DEFAULT_BACKLOG_PATH,
    max_bodies: int = DEFAULT_INGEST_REFETCH_MAX_BODIES,
    require_outstanding_gaps: bool = False,
    pin_tickers: list[str] | None = None,
    intensive_gap_closure: bool = False,
    prune_failed_residual_fetches: bool = False,
    discovery_scan: bool = True,
    discovery_scan_cap: int | None = None,
    committed_data_dir: Path | None = None,
    committed_dest_dir: Path | None = None,
) -> IngestImprovementSummary:
    """Run one ingest-improvement pass, flushing a partial summary on SIGTERM."""
    _push_ingest_sigterm_handler()
    try:
        return _execute_ingest_improvement_pass(
            reports=reports,
            output_dir=output_dir,
            market=market,
            max_targets=max_targets,
            suggestions_path=suggestions_path,
            bootstrap_seed_cap=bootstrap_seed_cap,
            max_runtime_seconds=max_runtime_seconds,
            per_ticker_max_seconds=per_ticker_max_seconds,
            backlog_path=backlog_path,
            max_bodies=max_bodies,
            require_outstanding_gaps=require_outstanding_gaps,
            pin_tickers=pin_tickers,
            intensive_gap_closure=intensive_gap_closure,
            prune_failed_residual_fetches=prune_failed_residual_fetches,
            discovery_scan=discovery_scan,
            discovery_scan_cap=discovery_scan_cap,
            committed_data_dir=committed_data_dir,
            committed_dest_dir=committed_dest_dir,
        )
    except IngestPassInterrupted as exc:
        logger.warning(
            "Ingest improvement interrupted (%s) before the pass returned; flushing partial summary",
            exc.reason,
        )
        summary = IngestImprovementSummary(targets=[])
        summary.errors.append(f"interrupted ({exc.reason})")
        _finalize_ingest_cutoff(summary, exc.reason)
        try:
            write_json(
                output_dir / "ingest_improvement_summary.json",
                {
                    "run_at": datetime.now(UTC).isoformat(),
                    **summary.to_dict(),
                },
                compact=True,
            )
        except Exception:
            logger.exception("Failed to write partial ingest summary after interrupt")
        return summary
    finally:
        _pop_ingest_sigterm_handler()


def _execute_ingest_improvement_pass(
    *,
    reports: list[CompanyReport],
    output_dir: Path,
    market: str | None = None,
    max_targets: int = DEFAULT_INGEST_IMPROVEMENT_CAP,
    suggestions_path: Path = DEFAULT_SUGGESTIONS_PATH,
    bootstrap_seed_cap: int | None = None,
    max_runtime_seconds: float | None = None,
    per_ticker_max_seconds: float | None = DEFAULT_PER_TICKER_MAX_SECONDS,
    backlog_path: Path = DEFAULT_BACKLOG_PATH,
    max_bodies: int = DEFAULT_INGEST_REFETCH_MAX_BODIES,
    require_outstanding_gaps: bool = False,
    pin_tickers: list[str] | None = None,
    intensive_gap_closure: bool = False,
    prune_failed_residual_fetches: bool = False,
    discovery_scan: bool = True,
    discovery_scan_cap: int | None = None,
    committed_data_dir: Path | None = None,
    committed_dest_dir: Path | None = None,
) -> IngestImprovementSummary:
    """
    Run bounded ingest hardening on thin buy-tier tickers before gap-fill.

    When ``discovery_scan`` is true (default for FTSE maintenance), listing-only
    discovery runs across buy-tier first; new index rows boost target priority
    so deepen focuses on fresh filings. ``discovery_scan_cap`` is reserved for
    later compute throttling (``None`` = no throttle).

    Wall-clock ``max_runtime_seconds`` covers bootstrap + discovery + deepen
    (library already split the same way). Discovery may use at most a quarter of
    the slot so body refetch still runs before the GHA step hard timeout.
    """
    pass_errors: list[str] = []
    slot_started = time.monotonic()
    try:
        bootstrap_buy_tier_research(
            reports,
            output_dir=output_dir,
            market=market,
            seed_cap=bootstrap_seed_cap if bootstrap_seed_cap is not None else BOOTSTRAP_SEED_CAP,
        )
    except Exception as exc:  # noqa: BLE001 — weekday loop must continue to body refetch
        message = f"bootstrap: {exc}"
        pass_errors.append(message)
        logger.warning("Buy-tier bootstrap failed (continuing ingest-improvement): %s", exc)

    discovery_bonus_by_ticker: dict[str, float] = {}
    discovery_payload: dict[str, Any] | None = None
    if discovery_scan:
        from value_investor.ingest_discovery_scan import run_buy_tier_discovery_scan
        from value_investor.library_ingest_budget import discovery_runtime_budget

        discovery_budget = (
            discovery_runtime_budget(float(max_runtime_seconds))
            if max_runtime_seconds is not None
            else None
        )
        try:
            if discovery_budget is not None and discovery_budget <= 0:
                discovery_payload = {
                    "scanned": 0,
                    "hits": 0,
                    "new_rows_total": 0,
                    "curiosity_total": 0,
                    "errors": 0,
                    "skipped": True,
                    "reason": "no discovery budget remaining after bootstrap",
                    "max_runtime_seconds": discovery_budget,
                }
            else:
                scan = run_buy_tier_discovery_scan(
                    reports,
                    output_dir=output_dir,
                    market=market or "ftse350",
                    scan_cap=discovery_scan_cap,
                    persist_index=True,
                    persist_summary=True,
                    max_runtime_seconds=discovery_budget,
                )
                discovery_bonus_by_ticker = {
                    ticker: hit.priority_bonus(scan.prioritization_weights)
                    for ticker, hit in scan.hits_by_ticker().items()
                }
                discovery_payload = {
                    "scanned": scan.scanned,
                    "hits": scan.hits,
                    "new_rows_total": scan.new_rows_total,
                    "curiosity_total": scan.curiosity_total,
                    "errors": scan.errors,
                    "prioritization_weights": scan.prioritization_weights,
                    "max_runtime_seconds": discovery_budget,
                    "runtime_cutoff": bool(scan.runtime_cutoff),
                }
        except Exception as exc:  # noqa: BLE001 — listing scan must not abort body deepen
            message = f"discovery_scan: {exc}"
            pass_errors.append(message)
            discovery_payload = {"error": str(exc)}
            logger.warning("Buy-tier discovery scan failed (continuing deepen): %s", exc)

    backlog_payload = load_ingest_backlog(backlog_path)
    pending_backlog = backlog_tickers(backlog_payload)
    targets = select_ingest_improvement_targets(
        reports,
        output_dir=output_dir,
        suggestions_path=suggestions_path,
        max_targets=max_targets,
        backlog_tickers=pending_backlog or None,
        require_outstanding_gaps=require_outstanding_gaps,
        pin_tickers=pin_tickers,
        discovery_bonus_by_ticker=discovery_bonus_by_ticker,
    )
    summary = IngestImprovementSummary(targets=targets, discovery_scan=discovery_payload)
    summary.errors.extend(pass_errors)
    summary.targets_planned = len(targets)
    if not targets:
        record_ingest_backlog_after_pass(
            targets=[],
            completed_tickers=[],
            runtime_cutoff=False,
            path=backlog_path,
        )
        return summary

    store = ResearchStore(output_dir)
    suggestions_by_ticker = _load_ingest_suggestions(suggestions_path)
    # Shared wall clock with bootstrap/discovery — not a fresh timer.
    started = slot_started

    for target in targets:
        should_cutoff, cutoff_reason = _ingest_pass_should_cutoff(
            started,
            max_runtime_seconds=max_runtime_seconds,
            per_ticker_max_seconds=per_ticker_max_seconds,
        )
        if should_cutoff:
            _finalize_ingest_cutoff(summary, cutoff_reason)
            logger.warning(
                "Ingest improvement stopped (%s) after %.0fs runtime budget (max=%.0fs)",
                cutoff_reason or "cutoff",
                time.monotonic() - started,
                max_runtime_seconds or 0,
            )
            break

        deadline_s, deadline_reason = ticker_deadline_budget(
            started,
            max_runtime_seconds=max_runtime_seconds,
            per_ticker_max_seconds=per_ticker_max_seconds,
        )
        try:
            _arm_ticker_deadline(deadline_s, deadline_reason or "per_ticker_budget")
            report = next(
                (row for row in reports if row.ticker == target.ticker),
                None,
            )
            if report is None:
                summary.skipped += 1
                continue
            coverage = _filing_coverage(store, target.ticker, output_dir)
            target_max_bodies = (
                max(max_bodies, DEFAULT_BACKFILL_MAX_BODIES)
                if _is_low_penetration_pack(coverage, ticker=target.ticker)
                else max_bodies
            )
            sources_dir = _resolve_sources_dir(store, target.ticker, output_dir)
            sources_dir.mkdir(parents=True, exist_ok=True)
            from value_investor.research.filings import (
                reconcile_filings_index_body_flags,
                resolve_filings_regime,
            )

            sanitize_filings_index(
                sources_dir / "filings",
                company_name=target.name,
                ticker=target.ticker,
                regime=resolve_filings_regime(market, target.ticker),
            )

            reconcile_filings_index_body_flags(
                sources_dir / "filings",
                company_name=target.name,
                ticker=target.ticker,
            )
            ingest_suggestions = suggestions_by_ticker.get(target.ticker.upper(), [])
            refetch_before_sources = _intensive_refetch_before_source_ingest(
                intensive_gap_closure=intensive_gap_closure,
                require_outstanding_gaps=require_outstanding_gaps,
                pin_tickers=pin_tickers,
            )
            inventory = inspect_local_sources(sources_dir)
            before = int(
                (inventory.get("filings_summary") or {}).get("with_body")
                or inventory.get("filings_indexed_bodies")
                or 0
            )
            ch_refetch: dict[str, Any] = {}
            ch_annual_year_in_numbers: dict[str, Any] = {}
            investegate_refetch: dict[str, Any] = {}
            ticker_rns_refetch: dict[str, Any] = {}
            indexed_refetch: dict[str, Any] = {}
            residual_refetch: dict[str, Any] = {}
            euro_primary: dict[str, Any] = {}
            ir_refetch: dict[str, Any] = {}
            ir_presentation_metrics: dict[str, Any] = {}
            body_refetch_completed = False

            def _apply_body_refetch_bundle(bundle: dict[str, Any]) -> None:
                nonlocal inventory, before, ch_refetch, ch_annual_year_in_numbers
                nonlocal investegate_refetch, ticker_rns_refetch, indexed_refetch
                nonlocal residual_refetch, euro_primary, ir_refetch, ir_presentation_metrics
                nonlocal body_refetch_completed
                inventory = dict(bundle["inventory"])
                before = int(bundle["before"])
                ch_refetch = dict(bundle["ch_refetch"])
                ch_annual_year_in_numbers = dict(bundle["ch_annual_year_in_numbers"])
                investegate_refetch = dict(bundle["investegate_refetch"])
                ticker_rns_refetch = dict(bundle["ticker_rns_refetch"])
                indexed_refetch = dict(bundle["indexed_refetch"])
                residual_refetch = dict(bundle["residual_refetch"])
                euro_primary = dict(bundle["euro_primary"])
                ir_refetch = dict(bundle["ir_refetch"])
                ir_presentation_metrics = dict(bundle["ir_presentation_metrics"])
                body_refetch_completed = True

            refetch_kwargs = {
                "target": target,
                "market": market,
                "sources_dir": sources_dir,
                "target_max_bodies": target_max_bodies,
                "prune_failed_residual_fetches": prune_failed_residual_fetches,
                "inventory": inventory,
                "before": before,
            }

            if refetch_before_sources:
                _apply_body_refetch_bundle(_run_improvement_primary_body_refetch(**refetch_kwargs))

            source_meta: dict[str, Any] = {}
            try:
                source_meta = ingest_research_sources(
                    ticker=target.ticker,
                    company_name=target.name,
                    screening_snapshot=report.to_dict(),
                    sources_dir=sources_dir,
                    since=None,
                    market=market,
                    deepen_history=True,
                )
            except Exception as exc:  # noqa: BLE001 — Yahoo/outage must not drop refetch stats
                message = f"{target.ticker}: source ingest ({exc})"
                logger.warning(
                    "Research source ingest failed for %s (continuing ingest improvement): %s",
                    target.ticker,
                    exc,
                )
                summary.errors.append(message)
            if not body_refetch_completed:
                refetch_kwargs["inventory"] = inspect_local_sources(sources_dir)
                refetch_kwargs["before"] = int(
                    (refetch_kwargs["inventory"].get("filings_summary") or {}).get("with_body")
                    or refetch_kwargs["inventory"].get("filings_indexed_bodies")
                    or before
                )
                _apply_body_refetch_bundle(
                    _run_improvement_primary_body_refetch(**refetch_kwargs),
                )
            elif not refetch_before_sources:
                inventory = inspect_local_sources(sources_dir)
                before = int(
                    (inventory.get("filings_summary") or {}).get("with_body")
                    or inventory.get("filings_indexed_bodies")
                    or before
                )
            if body_refetch_completed:
                inventory = inspect_local_sources(sources_dir)
                before = int(
                    (inventory.get("filings_summary") or {}).get("with_body")
                    or inventory.get("filings_indexed_bodies")
                    or before
                )
            planned = _planned_sources_for_ticker(
                ticker=target.ticker,
                market=market,
                inventory=inventory,
                ingest_suggestions=ingest_suggestions,
                filings_with_body=before,
            )
            if ir_refetch and fetch_filings_ir_allowlist(target.ticker):
                merge_ingest_ir_manifest_into_gap_fill_source_map(
                    ticker=target.ticker,
                    company_name=target.name,
                    sources_dir=sources_dir,
                    market=market,
                    ir_refetch=ir_refetch,
                    ir_presentation_metrics=ir_presentation_metrics,
                    planned_alternate_sources=planned,
                    inventory=inventory,
                )
            screen_run_manifest = attach_screen_run_manifest(
                sources_dir,
                target.ticker,
                market=market,
            )
            mapped_source_ids = sorted(
                {
                    source_id
                    for row in ingest_suggestions
                    for source_id in map_suggestion_to_source_ids(str(row.get("suggestion") or ""))
                }
            )

            alternate = execute_planned_alternate_sources(
                ticker=target.ticker,
                company_name=target.name,
                sources_dir=sources_dir,
                planned=planned,
                market=market,
            )
            deepen = deepen_thin_filings_if_needed(
                ticker=target.ticker,
                company_name=target.name,
                sources_dir=sources_dir,
                market=market,
                filings_summary=source_meta.get("filings_summary") or {},
            )
            from value_investor.research.filings import reconcile_filings_index_body_flags

            reconcile_filings_index_body_flags(
                sources_dir / "filings",
                company_name=target.name,
                ticker=target.ticker,
            )
            yahoo_cashflow_refresh = refresh_sources_yahoo_cashflow_metrics(
                ticker=target.ticker,
                sources_dir=sources_dir,
            )
            after_inventory = inspect_local_sources(sources_dir)
            after = int(
                (after_inventory.get("filings_summary") or {}).get("with_body")
                or after_inventory.get("filings_indexed_bodies")
                or before
            )
            improved = after > before
            if improved:
                summary.improved += 1
            elif deepen.get("skipped"):
                summary.skipped += 1

            summary.results.append(
                {
                    "ticker": target.ticker,
                    "name": target.name,
                    "with_body_before": before,
                    "with_body_after": after,
                    "low_penetration_pack": _is_low_penetration_pack(
                        coverage,
                        ticker=target.ticker,
                    ),
                    "body_penetration_ratio": round(_body_penetration_ratio(coverage), 3),
                    "max_bodies_used": target_max_bodies,
                    "improved": improved,
                    "quarterly_cashflow_usable": bool(
                        (after_inventory.get("available") or {}).get("yahoo_quarterly_cashflow")
                    ),
                    "quarterly_income_usable": bool(
                        (after_inventory.get("available") or {}).get("yahoo_quarterly_income")
                    ),
                    "ttm_cashflow_suppressed": bool(
                        (
                            read_json(sources_dir / "financials_annual.json").get(
                                "cashflow_metrics"
                            )
                            or {}
                        ).get("ttm_cashflow_suppressed")
                        if resolve_json_path(sources_dir / "financials_annual.json") is not None
                        else False
                    ),
                    "mapped_source_ids": mapped_source_ids,
                    "planned_sources": [row.get("id") for row in planned],
                    "ch_refetch": ch_refetch,
                    "ch_annual_year_in_numbers": ch_annual_year_in_numbers,
                    "investegate_refetch": investegate_refetch,
                    "ticker_rns_refetch": ticker_rns_refetch,
                    "indexed_refetch": indexed_refetch,
                    "residual_refetch": residual_refetch,
                    "ir_refetch": ir_refetch,
                    "ir_presentation_metrics": ir_presentation_metrics,
                    "screen_run_manifest": screen_run_manifest,
                    "alternate_sources": alternate,
                    "deepen": deepen,
                    "yahoo_cashflow_metrics_refresh": yahoo_cashflow_refresh,
                }
            )
        except TickerBudgetExceeded as exc:
            if exc.reason == "per_ticker_budget":
                # Count the ticker done so the same chain does not start it again.
                # Bodies written before the alarm stay on disk.
                _record_ticker_budget_hit(summary, target, exc.reason)
            else:
                # Slot exhausted mid-ticker: leave it off results so the backlog
                # prepends it for the next chain.
                summary.errors.append(f"{target.ticker}: ticker deadline ({exc.reason})")
                logger.warning(
                    "Ingest ticker %s aborted (%s); keeping bodies already written",
                    target.ticker,
                    exc.reason,
                )
                _finalize_ingest_cutoff(summary, exc.reason)
                logger.warning(
                    "Ingest improvement stopped (%s) inside %s",
                    exc.reason,
                    target.ticker,
                )
                break
        except IngestPassInterrupted as exc:
            _finalize_ingest_cutoff(summary, exc.reason)
            logger.warning(
                "Ingest improvement interrupted (%s) during %s; flushing partial summary",
                exc.reason,
                target.ticker,
            )
            break
        except Exception as exc:  # noqa: BLE001
            message = f"{target.ticker}: {exc}"
            logger.exception("Ingest improvement pass failed for %s", target.ticker)
            summary.errors.append(message)
        finally:
            _disarm_ticker_deadline()

    summary.runtime_seconds = time.monotonic() - started
    if not summary.runtime_cutoff:
        summary.targets_completed = len(summary.results)
        summary.targets_deferred = max(0, summary.targets_planned - summary.targets_completed)
    completed_tickers = [str(row.get("ticker") or "") for row in summary.results]
    backlog_result = record_ingest_backlog_after_pass(
        targets=targets,
        completed_tickers=completed_tickers,
        runtime_cutoff=summary.runtime_cutoff,
        path=backlog_path,
    )
    try:
        from value_investor.research.ingest import (
            overlay_cohesion_ci_violations,
            reconcile_committed_research_publish,
            research_overlay_cohesion_metrics,
            research_publish_triangle_metrics,
        )

        # Index gaps from Sunday research (e.g. HBR.L / MKS.L) are often outside the
        # ingest-improvement batch — reconcile every missing committed verdict.
        publish_data_dir, publish_dest_dir = _committed_publish_dirs(
            output_dir,
            committed_data_dir=committed_data_dir,
            committed_dest_dir=committed_dest_dir,
        )
        summary.research_publish_reconcile = reconcile_committed_research_publish(
            data_dir=publish_data_dir,
            dest_dir=publish_dest_dir,
            output_dir=output_dir,
        )
        summary.research_index_reconcile = (
            summary.research_publish_reconcile.get("index")
            if isinstance(summary.research_publish_reconcile, dict)
            else None
        )
        summary.research_publish_triangle = research_publish_triangle_metrics(
            data_dir=publish_data_dir,
        )
        overlay_after = research_overlay_cohesion_metrics(data_dir=publish_data_dir)
        cohesion_issues = overlay_cohesion_ci_violations(overlay_after)
        if cohesion_issues:
            summary.errors.extend(cohesion_issues)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Research publish reconcile skipped: %s", exc)
    write_json(
        output_dir / "ingest_improvement_summary.json",
        {
            "run_at": datetime.now(UTC).isoformat(),
            "backlog": backlog_result,
            **summary.to_dict(),
        },
        compact=True,
    )
    return summary


install_fetch_cashflow_fallback()
