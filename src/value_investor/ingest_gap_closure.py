"""Record ingest gap-closure runs for horizon / analysis review (observe-only)."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from value_investor.gap_pin_reason import classify_gap_pin_reason
from value_investor.research.gap_fill import DEFAULT_SUGGESTIONS_PATH
from value_investor.storage import read_json, write_json

logger = logging.getLogger(__name__)

DEFAULT_RUNS_PATH = Path("docs/data/ingest_gap_closure_runs.json")
LEGACY_RUNS_PATH = Path("docs/data/ingest_trials.json")
ReviewTrigger = Literal["horizon_scan", "analysis_review", "both"]
MAX_GAP_CLOSURE_CHAIN_ROUNDS = 3
MAX_TRIAL_GAP_CHAIN_ROUNDS = MAX_GAP_CLOSURE_CHAIN_ROUNDS

_STATUS_PENDING = "pending_review"
_STATUS_REVIEWED = "reviewed"
_STATUS_DISMISSED = "dismissed"

# eng-20261219-07 / finding family 8f365801b8121b3e: library markets whose
# buy-tier sectors are mostly insufficient_data on the sector headwind gate.
SECTOR_HEADWIND_GATE_COVERAGE_GAP_SIGNATURE = "8f365801b8121b3e"
SECTOR_HEADWIND_GATE_COVERAGE_GAP_MARKETS: tuple[str, ...] = (
    "aex",
    "atx",
    "cac40",
    "euro_stoxx50",
    "ftse_mib",
    "iseq20",
    "omxs30",
    "psi20",
    "sti",
)
DEFAULT_SECTOR_HEADWIND_GATE_STORE = Path("docs/data/sector_headwind_gate.json")
_DECLINE_COVERAGE_REASON_CODES = frozenset(
    {
        "INSUFFICIENT_CORE_COVERAGE",
        "OPERATING_DECLINE_STORE_THIN_FALLBACK",
        "SCREEN_EARNINGS_GROWTH_FALLBACK",
    }
)


def is_sector_headwind_coverage_gap_market(market_id: str) -> bool:
    return str(market_id or "").strip() in SECTOR_HEADWIND_GATE_COVERAGE_GAP_MARKETS


def _load_sector_headwind_gate_store(path: Path | None = None) -> dict[str, Any]:
    store_path = Path(path) if path is not None else DEFAULT_SECTOR_HEADWIND_GATE_STORE
    if not store_path.is_file():
        return {}
    try:
        payload = read_json(store_path)
    except (OSError, ValueError, TypeError):
        logger.warning("Could not read sector headwind gate store at %s", store_path)
        return {}
    return payload if isinstance(payload, dict) else {}


def _sector_headwind_fetch_priority_rank(sector_row: dict[str, Any]) -> int:
    """Lower ranks first: decline/earnings holes before member-count-only sectors."""
    codes = {
        str(row.get("code") or "")
        for row in (sector_row.get("reasons") or [])
        if isinstance(row, dict)
    }
    if codes & _DECLINE_COVERAGE_REASON_CODES:
        return 0
    if "TOO_FEW_SECTOR_MEMBERS" in codes:
        return 2
    return 1


def sector_headwind_coverage_gap_priority_tickers(
    market_id: str,
    *,
    gate_store_path: Path | None = None,
) -> list[str]:
    """Buy-tier names in insufficient_data sectors — ingest bodies lift decline breadth."""
    market = str(market_id or "").strip()
    if not market or not is_sector_headwind_coverage_gap_market(market):
        return []
    payload = _load_sector_headwind_gate_store(gate_store_path)
    sectors = payload.get("sectors") if isinstance(payload.get("sectors"), dict) else {}
    ranked: list[tuple[int, int, str]] = []
    seen: set[str] = set()
    for key, row in sectors.items():
        if not isinstance(row, dict):
            continue
        if str(row.get("market") or "").strip() != market:
            continue
        if str(key).startswith("region:") or row.get("scope") == "regional":
            continue
        if row.get("verdict") != "insufficient_data":
            continue
        prio = _sector_headwind_fetch_priority_rank(row)
        members = list(row.get("buy_tier_members") or [])
        for idx, token in enumerate(members):
            ticker = str(token or "").strip().upper()
            if not ticker or ticker in seen:
                continue
            seen.add(ticker)
            ranked.append((prio, idx, ticker))
    ranked.sort(key=lambda item: (item[0], item[1], item[2]))
    return [ticker for _, _, ticker in ranked]


def sector_headwind_coverage_gap_markets_with_filing_gaps(
    *,
    library_root: Path | None = None,
) -> list[str]:
    """Gap-market order restricted to markets that still have buy-tier filing gaps."""
    from value_investor.data_library import DEFAULT_LIBRARY_ROOT
    from value_investor.library_ingest_escalation import (
        library_ingest_filing_gaps,
        snapshot_library_buy_tier_filing_health,
    )

    root = Path(library_root) if library_root is not None else DEFAULT_LIBRARY_ROOT
    out: list[str] = []
    for market in SECTOR_HEADWIND_GATE_COVERAGE_GAP_MARKETS:
        health = snapshot_library_buy_tier_filing_health(market, library_root=root)
        if library_ingest_filing_gaps(health) > 0:
            out.append(market)
    return out


# eng-20261222-12 / finding family c8ccffa441ac04ff: holdings / buy-tier names whose
# newly reported fiscal year lacks gate-read fields — filing bodies enable XBRL backfill.
GATE_FIELDS_MISSING_SIGNATURE = "c8ccffa441ac04ff"


def _merge_priority_tickers(*lists: list[str] | None) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for bucket in lists:
        if not bucket:
            continue
        for token in bucket:
            ticker = str(token or "").strip().upper()
            if not ticker or ticker in seen:
                continue
            seen.add(ticker)
            out.append(ticker)
    return out


def gate_fields_gap_priority_tickers(
    market_id: str | None = None,
    *,
    data_dir: Path | None = None,
    library_root: Path | None = None,
) -> list[str]:
    """P1-order tickers with gate-read rows missing on a newly reported fiscal year."""
    from value_investor.quarterly_history_backfill import STATEMENT_NAME, load_financials_dict
    from value_investor.research.xbrl_annual_eps import FTSE_MARKET, p1_targets
    from value_investor.vendor_row_carry_forward import gate_fields_missing

    root_dir = Path(data_dir) if data_dir is not None else Path("docs/data")
    lib_root = Path(library_root) if library_root is not None else root_dir / "library"
    wanted = str(market_id or "").strip()
    out: list[str] = []
    for target in p1_targets(data_dir=root_dir, library_root=lib_root, esef_only=False):
        if wanted:
            if wanted == FTSE_MARKET:
                if str(target.market_id) != FTSE_MARKET:
                    continue
            elif str(target.market_id) != wanted:
                continue
        payload = load_financials_dict(Path(target.sources_dir) / STATEMENT_NAME)
        if gate_fields_missing(payload):
            out.append(str(target.ticker or "").strip().upper())
    return out


def library_gap_closure_fetch_priority_tickers(
    market_id: str,
    *,
    gate_store_path: Path | None = None,
    data_dir: Path | None = None,
    library_root: Path | None = None,
    complete_names_store_path: Path | None = None,
) -> list[str]:
    """P1 complete-names binds, then gate-field gaps, then sector-headwind members."""
    from value_investor.complete_names_p1_ingest_pins import list_p1_ingest_pin_tickers

    market = str(market_id or "").strip()
    sector: list[str] = []
    if is_sector_headwind_coverage_gap_market(market):
        sector = sector_headwind_coverage_gap_priority_tickers(
            market,
            gate_store_path=gate_store_path,
        )
    p1_pins: list[str] = []
    if market:
        if complete_names_store_path is not None:
            p1_pins = list_p1_ingest_pin_tickers(market, store_path=Path(complete_names_store_path))
        else:
            p1_pins = list_p1_ingest_pin_tickers(market)
    return _merge_priority_tickers(
        p1_pins,
        gate_fields_gap_priority_tickers(
            market,
            data_dir=data_dir,
            library_root=library_root,
        ),
        sector,
    )


def gate_fields_gap_markets_with_filing_gaps(
    *,
    library_root: Path | None = None,
    data_dir: Path | None = None,
) -> list[str]:
    """Library markets with both gate-field gaps and buy-tier filing gaps."""
    from value_investor.data_library import DEFAULT_LIBRARY_ROOT
    from value_investor.library_ingest_escalation import (
        library_ingest_filing_gaps,
        snapshot_library_buy_tier_filing_health,
    )
    from value_investor.quarterly_history_backfill import STATEMENT_NAME, load_financials_dict
    from value_investor.research.xbrl_annual_eps import TIER_LIBRARY_BUY, p1_targets
    from value_investor.vendor_row_carry_forward import gate_fields_missing

    root_dir = Path(data_dir) if data_dir is not None else Path("docs/data")
    lib_root = Path(library_root) if library_root is not None else DEFAULT_LIBRARY_ROOT
    out: list[str] = []
    seen: set[str] = set()
    for target in p1_targets(data_dir=root_dir, library_root=lib_root, esef_only=False):
        if str(target.tier) != TIER_LIBRARY_BUY:
            continue
        market = str(target.market_id or "").strip()
        if not market or market in seen:
            continue
        payload = load_financials_dict(Path(target.sources_dir) / STATEMENT_NAME)
        if not gate_fields_missing(payload):
            continue
        health = snapshot_library_buy_tier_filing_health(market, library_root=lib_root)
        if library_ingest_filing_gaps(health) <= 0:
            continue
        seen.add(market)
        out.append(market)
    return out


def _gap_row_pin_reason(row: Any) -> str:
    """Gap-pin reason for library targets (``.reason``) or FTSE ``IngestImprovementTarget`` rows.

    Sort order must match ``select_library_ingest_targets`` in ``library_ingest_loop`` so
    ``_gap_pin_sort_key`` sticky ranks apply consistently across eng-idle and library paths.
    """
    explicit = getattr(row, "reason", None)
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()
    return classify_gap_pin_reason(
        filings_total=int(getattr(row, "filings_total", 0) or 0),
        filings_with_body=int(getattr(row, "filings_with_body", 0) or 0),
        indexed_without_body=int(getattr(row, "indexed_without_body", 0) or 0),
    )


def _apply_coverage_gap_priority_sort(
    targets: list[Any],
    *,
    priority_tickers: list[str] | None,
    sticky_rank: dict[str, int],
) -> list[Any]:
    if not priority_tickers:
        return targets
    rank = {str(token).strip().upper(): idx for idx, token in enumerate(priority_tickers)}
    return sorted(
        targets,
        key=lambda row: (
            rank.get(str(row.ticker or "").strip().upper(), len(rank) + 20),
            *_gap_pin_sort_key(
                reason=_gap_row_pin_reason(row),
                ticker=str(row.ticker or ""),
                priority_score=float(row.priority_score or 0.0),
                sticky_rank=sticky_rank,
            ),
        ),
    )


def resolve_runs_path(path: Path | None = None) -> Path:
    if path is not None:
        return Path(path)
    if DEFAULT_RUNS_PATH.exists():
        return DEFAULT_RUNS_PATH
    if LEGACY_RUNS_PATH.exists():
        return LEGACY_RUNS_PATH
    return DEFAULT_RUNS_PATH


def _runs_key(payload: dict[str, Any]) -> str:
    if isinstance(payload.get("runs"), list):
        return "runs"
    return "trials"


def load_ingest_gap_closure_runs(path: Path | None = None) -> dict[str, Any]:
    path = resolve_runs_path(path)
    if not path.exists():
        return {"runs": [], "updated_at": None}
    try:
        payload = read_json(path)
    except (OSError, ValueError, TypeError):
        logger.warning("Could not read ingest gap closure runs at %s", path)
        return {"runs": [], "updated_at": None}
    if not isinstance(payload, dict):
        return {"runs": [], "updated_at": None}
    key = _runs_key(payload)
    runs = list(payload.get(key) or [])
    if key == "trials" and "runs" not in payload:
        payload = {"runs": runs, "updated_at": payload.get("updated_at")}
    else:
        payload.setdefault("runs", runs)
    return payload


def load_ingest_trials(path: Path | None = None) -> dict[str, Any]:
    """Backward-compatible alias for load_ingest_gap_closure_runs."""
    return load_ingest_gap_closure_runs(path)


def _next_run_id(store: dict[str, Any]) -> str:
    prefix = datetime.now(UTC).strftime("igc-%Y%m%d-")
    legacy_prefix = datetime.now(UTC).strftime("trial-%Y%m%d-")
    existing = {
        str(row.get("id") or "")
        for row in store.get("runs") or []
        if str(row.get("id") or "").startswith(prefix)
        or str(row.get("id") or "").startswith(legacy_prefix)
    }
    index = 1
    while f"{prefix}{index:02d}" in existing:
        index += 1
    return f"{prefix}{index:02d}"


def _resolve_chain_root_id(parent_run_id: str, store: dict[str, Any]) -> str:
    for row in store.get("runs") or []:
        if str(row.get("id") or "") == parent_run_id:
            return str(row.get("chain_root_id") or parent_run_id)
    return parent_run_id


def _count_chain_runs(store: dict[str, Any], chain_root_id: str) -> int:
    return sum(
        1
        for row in store.get("runs") or []
        if str(row.get("chain_root_id") or row.get("id") or "") == chain_root_id
    )


def gap_closure_chain_root_id(
    run: dict[str, Any],
    *,
    path: Path | None = None,
) -> str:
    explicit = str(run.get("chain_root_id") or "").strip()
    if explicit:
        return explicit
    parent = str(run.get("parent_run_id") or run.get("parent_trial_id") or "").strip()
    if parent:
        store = load_ingest_gap_closure_runs(path)
        return _resolve_chain_root_id(parent, store)
    return str(run.get("id") or "")


def trial_chain_root_id(
    trial: dict[str, Any],
    *,
    path: Path | None = None,
) -> str:
    return gap_closure_chain_root_id(trial, path=path)


def count_chain_engineering_rounds(
    chain_root_id: str,
    *,
    tasks_path: Path,
) -> int:
    from value_investor.engineering_tasks import load_engineering_tasks

    if not chain_root_id:
        return 0
    payload = load_engineering_tasks(tasks_path)
    count = 0
    for row in payload.get("tasks") or []:
        source = str(row.get("source") or "")
        if source not in {"ingest_gap_closure", "ingest_trial"}:
            continue
        status = str(row.get("status") or "open")
        if status in {"cancelled", "failed", "parked"}:
            continue
        evidence = row.get("evidence") or {}
        if str(evidence.get("chain_root_id") or "") == chain_root_id:
            count += 1
            continue
        run_id = str(evidence.get("gap_closure_run_id") or evidence.get("trial_id") or "")
        if run_id and run_id == chain_root_id:
            count += 1
    return count


def gap_closure_ticker_has_gaps(
    ticker: str,
    *,
    data_dir: Path = Path("docs/data"),
    market_id: str | None = None,
) -> bool:
    token = str(ticker or "").strip().upper()
    if not token:
        return False
    market = str(market_id or "").strip() or None
    if market:
        from value_investor.data_library import DEFAULT_LIBRARY_ROOT
        from value_investor.library_ingest_escalation import library_ingest_ticker_has_gaps

        library_root = Path(data_dir) / "library"
        if not library_root.is_dir():
            library_root = DEFAULT_LIBRARY_ROOT
        return library_ingest_ticker_has_gaps(
            token,
            market_id=market,
            library_root=library_root,
        )
    from value_investor.research.ingest_improvement import (
        _filing_coverage,
        _has_outstanding_ingest_gap,
    )
    from value_investor.research.store import ResearchStore

    store = ResearchStore(data_dir)
    coverage = _filing_coverage(store, token, data_dir)
    return _has_outstanding_ingest_gap(coverage)


def trial_ticker_has_gaps(
    ticker: str,
    *,
    data_dir: Path = Path("docs/data"),
) -> bool:
    return gap_closure_ticker_has_gaps(ticker, data_dir=data_dir)


def mark_gap_closure_chain_exhausted(
    chain_root_id: str,
    *,
    reason: str = "",
    path: Path | None = None,
    data_dir: Path | None = None,
    prune_failed_residual_fetches: bool = True,
) -> None:
    path = resolve_runs_path(path)
    store = load_ingest_gap_closure_runs(path)
    for row in store.get("runs") or []:
        if str(row.get("id") or "") != chain_root_id:
            continue
        row["chain_status"] = "exhausted"
        row["chain_exhausted_at"] = datetime.now(UTC).isoformat()
        if reason.strip():
            row["chain_exhausted_reason"] = reason.strip()
        store["updated_at"] = datetime.now(UTC).isoformat()
        write_json(path, store, compact=False)
        if prune_failed_residual_fetches and data_dir is not None:
            ticker = str(row.get("ticker") or "").strip().upper()
            if ticker:
                from value_investor.research.filings import refetch_residual_filing_bodies

                filings_dir = Path(data_dir) / "research" / ticker / "sources" / "filings"
                if filings_dir.is_dir():
                    company_name = ticker
                    index_path = filings_dir / "filings_index.json"
                    if index_path.is_file():
                        try:
                            index_payload = json.loads(index_path.read_text(encoding="utf-8"))
                            company_name = str(index_payload.get("company_name") or company_name)
                        except (OSError, ValueError, TypeError):
                            pass
                    refetch_residual_filing_bodies(
                        filings_dir,
                        ticker=ticker,
                        company_name=company_name,
                        max_bodies=40,
                        prune_unfetchable_after_attempt=True,
                    )
        return


def mark_trial_chain_exhausted(
    chain_root_id: str,
    *,
    reason: str = "",
    path: Path | None = None,
    data_dir: Path | None = None,
    prune_failed_residual_fetches: bool = True,
) -> None:
    mark_gap_closure_chain_exhausted(
        chain_root_id,
        reason=reason,
        path=path,
        data_dir=data_dir,
        prune_failed_residual_fetches=prune_failed_residual_fetches,
    )


def has_open_ingest_engineering_for_chain(
    chain_root_id: str,
    *,
    tasks_path: Path,
) -> bool:
    from value_investor.engineering_tasks import load_engineering_tasks

    payload = load_engineering_tasks(tasks_path)
    for row in payload.get("tasks") or []:
        if str(row.get("area") or "").lower() != "ingest":
            continue
        status = str(row.get("status") or "open")
        if status not in {"open", "pr_open"}:
            continue
        if row.get("merged_at"):
            continue
        evidence = row.get("evidence") or {}
        if str(evidence.get("chain_root_id") or "") == chain_root_id:
            return True
        source = str(row.get("source") or "")
        run_id = str(evidence.get("gap_closure_run_id") or evidence.get("trial_id") or "")
        if source in {"ingest_gap_closure", "ingest_trial"} and run_id == chain_root_id:
            return True
    return False


def should_auto_compile_gap_engineering(
    run: dict[str, Any],
    *,
    data_dir: Path = Path("docs/data"),
    tasks_path: Path = Path("docs/data/engineering_tasks.json"),
    runs_path: Path | None = None,
    trials_path: Path | None = None,
) -> tuple[bool, str]:
    """Whether to queue another ingest gap-closure engineering round."""
    effective_runs_path = trials_path or runs_path
    if str(run.get("status") or "") != _STATUS_PENDING:
        return False, "run_not_pending"
    ticker = str(run.get("ticker") or "").strip().upper()
    if not ticker:
        return False, "no_ticker"
    params = run.get("params") or {}
    if not params.get("require_outstanding_gaps"):
        return False, "not_gap_run"
    market_id = str(params.get("market_id") or "").strip() or None
    if not gap_closure_ticker_has_gaps(ticker, data_dir=data_dir, market_id=market_id):
        return False, "gaps_closed"

    chain_root = gap_closure_chain_root_id(run, path=effective_runs_path)
    rounds = count_chain_engineering_rounds(chain_root, tasks_path=tasks_path)
    if rounds >= MAX_GAP_CLOSURE_CHAIN_ROUNDS:
        mark_gap_closure_chain_exhausted(
            chain_root,
            reason=f"max engineering rounds ({MAX_GAP_CLOSURE_CHAIN_ROUNDS}) reached",
            path=effective_runs_path,
            data_dir=data_dir,
        )
        return False, "chain_exhausted"

    if has_open_ingest_engineering_for_chain(chain_root, tasks_path=tasks_path):
        return False, "eng_in_flight_for_chain"

    outcome = run.get("outcome") or {}
    if int(outcome.get("delta_filings_with_body") or 0) > 0:
        if not gap_closure_ticker_has_gaps(ticker, data_dir=data_dir, market_id=market_id):
            return False, "gaps_closed_after_improvement"
    per_ticker = outcome.get("per_ticker") or []
    if per_ticker and per_ticker[0].get("improved"):
        return False, "ticker_improved"

    stats = gap_closure_refetch_stats(run)
    if stats["attempted"] > 0 and stats["fetched"] <= 0:
        return True, "zero_yield_refetch"
    parent = str(run.get("parent_run_id") or run.get("parent_trial_id") or "").strip()
    if parent:
        return True, "verification_gaps_remain"
    if stats["attempted"] <= 0 and gap_closure_ticker_has_gaps(
        ticker, data_dir=data_dir, market_id=market_id
    ):
        if ticker_ir_allowlist_count(ticker) <= 0:
            return True, "gaps_remain_without_allowlist"
        return True, "gaps_remain_without_refetch"
    return False, "no_actionable_failure"


def record_ingest_gap_closure_run(
    *,
    title: str,
    summary: str,
    ticker: str,
    params: dict[str, Any],
    review_trigger: ReviewTrigger = "horizon_scan",
    parent_run_id: str = "",
    trigger: str = "",
    path: Path | None = None,
) -> dict[str, Any]:
    """Append a gap-closure run before dispatch; finalized after ingest loop completes."""
    path = resolve_runs_path(path)
    store = load_ingest_gap_closure_runs(path)
    run_id = _next_run_id(store)
    chain_root_id = run_id
    if parent_run_id.strip():
        chain_root_id = _resolve_chain_root_id(parent_run_id.strip(), store)
    run = {
        "id": run_id,
        "status": _STATUS_PENDING,
        "title": title.strip(),
        "summary": summary.strip(),
        "ticker": str(ticker or "").strip().upper(),
        "params": dict(params),
        "review_trigger": review_trigger,
        "chain_root_id": chain_root_id,
        "chain_attempt": _count_chain_runs(store, chain_root_id) + 1,
        "recorded_at": datetime.now(UTC).isoformat(),
        "completed_at": None,
        "outcome": None,
    }
    if trigger.strip():
        run["trigger"] = trigger.strip()
    if parent_run_id.strip():
        run["parent_run_id"] = parent_run_id.strip()
    runs = list(store.get("runs") or [])
    runs.append(run)
    store["runs"] = runs
    store["updated_at"] = datetime.now(UTC).isoformat()
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, store, compact=False)
    return run


def record_ingest_trial(
    *,
    title: str,
    summary: str,
    ticker: str,
    params: dict[str, Any],
    review_trigger: ReviewTrigger = "horizon_scan",
    parent_trial_id: str = "",
    path: Path | None = None,
) -> dict[str, Any]:
    return record_ingest_gap_closure_run(
        title=title,
        summary=summary,
        ticker=ticker,
        params=params,
        review_trigger=review_trigger,
        parent_run_id=parent_trial_id,
        path=path,
    )


def finalize_pending_gap_closure_run(
    *,
    health_before: dict[str, Any],
    health_after: dict[str, Any],
    ingest_summary: Any | None,
    path: Path | None = None,
) -> dict[str, Any] | None:
    """Attach health deltas and per-ticker results to the latest pending run."""
    path = resolve_runs_path(path)
    store = load_ingest_gap_closure_runs(path)
    runs = list(store.get("runs") or [])
    pending_idx = next(
        (
            idx
            for idx in range(len(runs) - 1, -1, -1)
            if str(runs[idx].get("status") or "") == _STATUS_PENDING
        ),
        None,
    )
    if pending_idx is None:
        return None

    row = dict(runs[pending_idx])
    targets = []
    if ingest_summary is not None:
        raw_targets = getattr(ingest_summary, "targets", None) or []
        for t in raw_targets:
            if isinstance(t, dict):
                targets.append(str(t.get("ticker") or ""))
            else:
                targets.append(str(getattr(t, "ticker", "") or ""))

    outcome: dict[str, Any] = {
        "delta_filings_with_body": int(health_after.get("filings_with_body") or 0)
        - int(health_before.get("filings_with_body") or 0),
        "delta_indexed_without_body": int(health_before.get("indexed_without_body") or 0)
        - int(health_after.get("indexed_without_body") or 0),
        "delta_zero_body_buy_tier": int(health_before.get("zero_body_buy_tier") or 0)
        - int(health_after.get("zero_body_buy_tier") or 0),
        "targets_planned": getattr(ingest_summary, "targets_planned", None),
        "targets_completed": getattr(ingest_summary, "targets_completed", None),
        "runtime_cutoff": bool(getattr(ingest_summary, "runtime_cutoff", False)),
        "tickers": [t for t in targets if t],
        "results": getattr(ingest_summary, "results", None) if ingest_summary else None,
    }
    if ingest_summary is not None and hasattr(ingest_summary, "results"):
        per_ticker: list[dict[str, Any]] = []
        for r in ingest_summary.results or []:
            if not isinstance(r, dict):
                continue
            before = r.get("before") if isinstance(r.get("before"), dict) else {}
            after = r.get("after") if isinstance(r.get("after"), dict) else {}
            per_ticker.append(
                {
                    "ticker": r.get("ticker"),
                    "with_body_before": r.get("with_body_before", before.get("filings_with_body")),
                    "with_body_after": r.get("with_body_after", after.get("filings_with_body")),
                    "improved": r.get("improved"),
                }
            )
        outcome["per_ticker"] = per_ticker

    row["status"] = _STATUS_PENDING
    row["completed_at"] = datetime.now(UTC).isoformat()
    row["outcome"] = outcome
    if not row.get("chain_root_id"):
        row["chain_root_id"] = gap_closure_chain_root_id(row, path=path)
    runs[pending_idx] = row
    store["runs"] = runs
    store["updated_at"] = datetime.now(UTC).isoformat()
    write_json(path, store, compact=False)
    return row


def finalize_pending_ingest_trial(
    *,
    health_before: dict[str, Any],
    health_after: dict[str, Any],
    ingest_summary: Any | None,
    path: Path | None = None,
) -> dict[str, Any] | None:
    return finalize_pending_gap_closure_run(
        health_before=health_before,
        health_after=health_after,
        ingest_summary=ingest_summary,
        path=path,
    )


def list_gap_closure_runs_pending_review(
    *,
    trigger: ReviewTrigger | None = "horizon_scan",
    path: Path | None = None,
) -> list[dict[str, Any]]:
    """Gap-closure runs awaiting strategic review (completed runs with outcomes attached)."""
    store = load_ingest_gap_closure_runs(path)
    rows: list[dict[str, Any]] = []
    for row in store.get("runs") or []:
        if str(row.get("status") or "") != _STATUS_PENDING:
            continue
        if row.get("completed_at") is None:
            continue
        rt = str(row.get("review_trigger") or "horizon_scan")
        if trigger is not None and trigger != "both" and rt not in {trigger, "both"}:
            continue
        rows.append(dict(row))
    return rows


def list_trials_pending_review(
    *,
    trigger: ReviewTrigger | None = "horizon_scan",
    path: Path | None = None,
) -> list[dict[str, Any]]:
    return list_gap_closure_runs_pending_review(trigger=trigger, path=path)


def mark_gap_closure_run_reviewed(
    run_id: str,
    *,
    disposition: Literal["promote", "dismiss", "defer"] = "promote",
    note: str = "",
    path: Path | None = None,
) -> dict[str, Any]:
    """Close a gap-closure run after horizon or analysis review."""
    path = resolve_runs_path(path)
    store = load_ingest_gap_closure_runs(path)
    for row in store.get("runs") or []:
        if str(row.get("id") or "") != run_id:
            continue
        row["status"] = _STATUS_REVIEWED if disposition == "promote" else _STATUS_DISMISSED
        row["reviewed_at"] = datetime.now(UTC).isoformat()
        row["disposition"] = disposition
        if note.strip():
            row["review_note"] = note.strip()
        store["updated_at"] = datetime.now(UTC).isoformat()
        write_json(path, store, compact=False)
        return dict(row)
    raise KeyError(f"Unknown ingest gap closure run id: {run_id}")


def mark_trial_reviewed(
    trial_id: str,
    *,
    disposition: Literal["promote", "dismiss", "defer"] = "promote",
    note: str = "",
    path: Path | None = None,
) -> dict[str, Any]:
    return mark_gap_closure_run_reviewed(
        run_id=trial_id,
        disposition=disposition,
        note=note,
        path=path,
    )


def _refetch_stats_from_improvement_row(row: dict[str, Any]) -> dict[str, int]:
    attempted = 0
    fetched = 0
    for key in (
        "ch_refetch",
        "investegate_refetch",
        "ticker_rns_refetch",
        "indexed_refetch",
        "residual_refetch",
        "ir_refetch",
    ):
        block = row.get(key) or {}
        if not isinstance(block, dict):
            continue
        attempted += int(block.get("attempted") or 0)
        fetched += int(block.get("fetched") or 0)
    alternate = row.get("alternate_sources") or {}
    if isinstance(alternate, dict):
        body_refetch = alternate.get("body_refetch") or {}
        if isinstance(body_refetch, dict):
            attempted += int(body_refetch.get("attempted") or 0)
            fetched += int(body_refetch.get("fetched") or 0)
    return {"attempted": attempted, "fetched": fetched}


def gap_closure_refetch_stats(run: dict[str, Any]) -> dict[str, int]:
    """Sum refetch attempted/fetched across primary ingest-improvement steps."""
    params = run.get("params") or {}
    outcome = run.get("outcome") or {}
    if str(params.get("market_id") or "").strip():
        results = list(outcome.get("results") or [])
        attempted = 0
        fetched = 0
        for row in results:
            if not isinstance(row, dict):
                continue
            stats = _refetch_stats_from_improvement_row(row)
            attempted += stats["attempted"]
            fetched += stats["fetched"]
        if results:
            return {"attempted": attempted, "fetched": fetched}
        per_ticker = list(outcome.get("per_ticker") or [])
        if per_ticker:
            attempted = len(per_ticker)
            fetched = sum(1 for row in per_ticker if row.get("improved"))
            return {"attempted": attempted, "fetched": fetched}
        return {"attempted": 0, "fetched": 0}
    results = outcome.get("results") or []
    if not results or not isinstance(results[0], dict):
        return {"attempted": 0, "fetched": 0}
    return _refetch_stats_from_improvement_row(results[0])


def trial_refetch_stats(trial: dict[str, Any]) -> dict[str, int]:
    return gap_closure_refetch_stats(trial)


ZERO_YIELD_INTENSIVE_COOLDOWN_HOURS = 72.0
_IWB_LIKE_REASONS = frozenset({"indexed_without_body", "thin_bodies"})


def ticker_ir_allowlist_count(ticker: str) -> int:
    """Count manual IR allowlist URLs for a ticker (0 when unset)."""
    token = str(ticker or "").strip()
    if not token:
        return 0
    from value_investor.research.filings import fetch_filings_ir_allowlist

    return len(fetch_filings_ir_allowlist(token))


def intensive_run_was_zero_yield(run: dict[str, Any]) -> bool:
    """True when a completed intensive pin did not improve bodies (often empty allowlist)."""
    outcome = run.get("outcome")
    if not isinstance(outcome, dict):
        return False
    if int(outcome.get("delta_filings_with_body") or 0) > 0:
        return False
    for row in outcome.get("per_ticker") or []:
        if isinstance(row, dict) and row.get("improved"):
            return False
    for row in outcome.get("results") or []:
        if isinstance(row, dict) and row.get("improved"):
            return False
    stats = gap_closure_refetch_stats(run)
    if stats["attempted"] <= 0:
        return True
    return stats["fetched"] <= 0


def has_recent_zero_yield_intensive_for_ticker(
    ticker: str,
    *,
    within_hours: float = ZERO_YIELD_INTENSIVE_COOLDOWN_HOURS,
    runs_path: Path | None = None,
    market_id: str | None = None,
) -> bool:
    """True when this ticker already burned an intensive pin with no body gain.

    Prevents stall_slowdown from re-pinning empty-allowlist / dead-IR names every
    6h; route those to hunter / allowlist eng / exhaustion instead.
    """
    token = str(ticker or "").strip().upper()
    if not token:
        return False
    wanted_market = str(market_id or "").strip()
    store = load_ingest_gap_closure_runs(runs_path)
    now = datetime.now(UTC)
    for row in reversed(store.get("runs") or []):
        if str(row.get("ticker") or "").strip().upper() != token:
            continue
        params = row.get("params") or {}
        if not params.get("intensive_gap_closure"):
            continue
        row_market = str(params.get("market_id") or "").strip()
        row_universe = str(params.get("universe") or "").strip()
        if wanted_market:
            if row_market != wanted_market:
                continue
        elif row_market or row_universe == "library":
            continue
        if not intensive_run_was_zero_yield(row):
            continue
        stamp = str(row.get("completed_at") or row.get("recorded_at") or "")
        if not stamp:
            continue
        try:
            recorded = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        except ValueError:
            continue
        age_hours = (now - recorded).total_seconds() / 3600.0
        if age_hours <= within_hours:
            return True
    return False


def _gap_pin_sort_key(
    *,
    reason: str,
    ticker: str,
    priority_score: float,
    sticky_rank: dict[str, int],
) -> tuple[Any, ...]:
    """Prefer coverage holes, then IWB names that still have IR allowlist URLs."""
    reason_key = str(reason or "")
    allow = ticker_ir_allowlist_count(ticker)
    iwb_without_allowlist = 1 if reason_key in _IWB_LIKE_REASONS and allow <= 0 else 0
    return (
        sticky_rank.get(reason_key, 9),
        iwb_without_allowlist,
        -float(priority_score or 0.0),
        str(ticker),
    )


def gap_closure_needs_engineering(run: dict[str, Any]) -> bool:
    """True when a gap-required run did refetches but did not close indexed gaps."""
    if str(run.get("status") or "") != _STATUS_PENDING:
        return False
    if not str(run.get("ticker") or "").strip():
        return False
    params = run.get("params") or {}
    if not params.get("require_outstanding_gaps"):
        return False
    outcome = run.get("outcome") or {}
    if int(outcome.get("delta_filings_with_body") or 0) > 0:
        return False
    per_ticker = outcome.get("per_ticker") or []
    if per_ticker and per_ticker[0].get("improved"):
        return False
    stats = gap_closure_refetch_stats(run)
    if stats["attempted"] <= 0:
        return False
    return stats["fetched"] <= 0


def trial_needs_gap_engineering(trial: dict[str, Any]) -> bool:
    return gap_closure_needs_engineering(trial)


def attach_engineering_task_to_run(
    run_id: str,
    engineering_task_id: str,
    *,
    path: Path | None = None,
) -> dict[str, Any] | None:
    path = resolve_runs_path(path)
    store = load_ingest_gap_closure_runs(path)
    for row in store.get("runs") or []:
        if str(row.get("id") or "") != run_id:
            continue
        row["engineering_task_id"] = str(engineering_task_id)
        store["updated_at"] = datetime.now(UTC).isoformat()
        write_json(path, store, compact=False)
        return dict(row)
    return None


def attach_engineering_task_to_trial(
    trial_id: str,
    engineering_task_id: str,
    *,
    path: Path | None = None,
) -> dict[str, Any] | None:
    return attach_engineering_task_to_run(trial_id, engineering_task_id, path=path)


def paper_holding_tickers(data_dir: Path = Path("docs/data")) -> set[str]:
    """Tickers held in paper automation funds (any strategy subdirectory)."""
    tickers: set[str] = set()
    base = Path(data_dir) / "paper_automation"
    if not base.is_dir():
        return tickers
    for path in base.rglob("automated_fund.json"):
        try:
            payload = read_json(path)
        except (OSError, ValueError, TypeError):
            continue
        if not isinstance(payload, dict):
            continue
        for ticker in (payload.get("holdings") or {}).keys():
            token = str(ticker or "").strip().upper()
            if token:
                tickers.add(token)
    return tickers


def select_gap_closure_candidate(
    *,
    latest_path: Path = Path("docs/data/latest.json"),
    data_dir: Path = Path("docs/data"),
    suggestions_path: Path = DEFAULT_SUGGESTIONS_PATH,
    prefer_paper_holdings: bool = False,
    runs_path: Path | None = None,
) -> dict[str, Any]:
    """Pick the top buy-tier ticker with outstanding ingest gaps."""
    from value_investor.ingest_loop import reports_from_latest
    from value_investor.research.ingest_improvement import select_ingest_improvement_targets

    reports = reports_from_latest(latest_path)
    if not reports:
        return {"should_dispatch": False, "reason": "no reports in latest.json"}
    candidates = select_ingest_improvement_targets(
        reports,
        output_dir=data_dir,
        suggestions_path=suggestions_path,
        max_targets=20,
        require_outstanding_gaps=True,
    )
    if prefer_paper_holdings:
        paper = paper_holding_tickers(data_dir)
        paper_candidates = [row for row in candidates if row.ticker.upper() in paper]
        if paper_candidates:
            candidates = paper_candidates
    if not candidates:
        return {"should_dispatch": False, "reason": "no buy-tier tickers with outstanding gaps"}

    sticky_rank = {
        "unmeasured": 0,
        "zero_body": 1,
        "indexed_without_body": 2,
        "thin_bodies": 3,
    }
    viable: list[Any] = []
    skipped_zero_yield = 0
    for row in candidates:
        ticker = str(row.ticker or "").strip()
        if has_recent_zero_yield_intensive_for_ticker(
            ticker,
            runs_path=runs_path,
            market_id=None,
        ):
            skipped_zero_yield += 1
            continue
        viable.append(row)
    if not viable:
        return {
            "should_dispatch": False,
            "reason": (
                "all gap candidates recently burned a zero-yield intensive pin — "
                "route to hunter / allowlist eng instead of re-pinning"
            ),
            "skipped_zero_yield": skipped_zero_yield,
        }
    viable = sorted(
        viable,
        key=lambda row: _gap_pin_sort_key(
            reason=_gap_row_pin_reason(row),
            ticker=str(row.ticker or ""),
            priority_score=float(row.priority_score or 0.0),
            sticky_rank=sticky_rank,
        ),
    )
    from value_investor.complete_names_p1_ingest_pins import list_p1_ingest_pin_tickers
    from value_investor.research.xbrl_annual_eps import FTSE_MARKET

    viable = _apply_coverage_gap_priority_sort(
        viable,
        priority_tickers=_merge_priority_tickers(
            list_p1_ingest_pin_tickers(FTSE_MARKET),
            gate_fields_gap_priority_tickers(FTSE_MARKET, data_dir=data_dir),
        ),
        sticky_rank=sticky_rank,
    )
    top = viable[0]
    reason = _gap_row_pin_reason(top)
    allow = ticker_ir_allowlist_count(top.ticker)
    return {
        "should_dispatch": True,
        "pin_ticker": top.ticker,
        "reason": (
            f"top gap candidate {top.ticker} "
            f"(priority_score={top.priority_score}, indexed_without_body="
            f"{getattr(top, 'indexed_without_body', None)}, reason={reason or 'n/a'}, "
            f"ir_allowlist={allow})"
        ),
        "ir_allowlist_count": allow,
        "skipped_zero_yield": skipped_zero_yield,
    }


def has_recent_intensive_gap_closure_run(
    *,
    within_hours: float = 12.0,
    runs_path: Path | None = None,
    market_id: str | None = None,
) -> bool:
    """True when an intensive gap-closure run landed recently.

    ``market_id`` scopes the cooldown to that library market. When omitted
    (live FTSE path), library-universe rows are ignored so euro/sp500
    intensives do not block weekday FTSE follow-up, and vice versa.
    """
    wanted_market = str(market_id or "").strip()
    store = load_ingest_gap_closure_runs(runs_path)
    now = datetime.now(UTC)
    for row in reversed(store.get("runs") or []):
        params = row.get("params") or {}
        if not params.get("intensive_gap_closure"):
            continue
        row_market = str(params.get("market_id") or "").strip()
        row_universe = str(params.get("universe") or "").strip()
        if wanted_market:
            if row_market != wanted_market:
                continue
        elif row_market or row_universe == "library":
            continue
        stamp = str(row.get("recorded_at") or "")
        if not stamp:
            continue
        try:
            recorded = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        except ValueError:
            continue
        age_hours = (now - recorded).total_seconds() / 3600.0
        if age_hours <= within_hours:
            return True
    return False


def _improved_count(improved: Any) -> int:
    if isinstance(improved, list):
        return len(improved)
    try:
        return int(improved or 0)
    except (TypeError, ValueError):
        return 0


def _library_outstanding_ingest_gaps(health: dict[str, Any]) -> int:
    iwb = health.get("effective_indexed_without_body")
    if iwb is None:
        iwb = health.get("indexed_without_body")
    return (
        int(health.get("unmeasured_buy_tier") or 0)
        + int(health.get("zero_body_buy_tier") or 0)
        + int(iwb or 0)
    )


def _library_discovery_did_not_finish(discovery_scan: Any) -> bool:
    return isinstance(discovery_scan, dict) and bool(discovery_scan.get("runtime_cutoff"))


def _library_deepen_result_count(results: Any) -> int:
    if not isinstance(results, list):
        return 0
    return sum(
        1 for row in results if isinstance(row, dict) and str(row.get("ticker") or "").strip()
    )


def deepen_result_moved_parity_needle(row: dict[str, Any]) -> bool:
    """True when one library deepen row closed a parity-relevant filing gap."""
    from value_investor.library_ingest_escalation import library_target_parity_improved

    before = row.get("before")
    after = row.get("after")
    if isinstance(before, dict) and isinstance(after, dict):
        return library_target_parity_improved(
            before,
            after,
            reason=str(row.get("reason") or ""),
        )
    return bool(row.get("improved"))


def _deepen_batch_moved_parity_needles(deepen_results: Any) -> bool:
    if not isinstance(deepen_results, list) or not deepen_results:
        return False
    return any(
        deepen_result_moved_parity_needle(row) for row in deepen_results if isinstance(row, dict)
    )


def _effective_gap_ticker_priority(health: dict[str, Any] | None) -> list[str]:
    """Unparked effective IWB/thin tickers first (post-parking sprint head)."""
    payload = health if isinstance(health, dict) else {}
    ordered: list[str] = []
    seen: set[str] = set()
    for key in (
        "effective_indexed_without_body_tickers",
        "effective_thin_body_tickers",
    ):
        for token in payload.get(key) or []:
            ticker = str(token or "").strip().upper()
            if ticker and ticker not in seen:
                seen.add(ticker)
                ordered.append(ticker)
    return ordered


def select_library_gap_closure_candidate(
    *,
    market_id: str,
    library_root: Path | None = None,
    prefer_ticker: str | None = None,
    health_after: dict[str, Any] | None = None,
    reports: list[Any] | None = None,
    max_candidates: int = 8,
    runs_path: Path | None = None,
    coverage_gap_priority_tickers: list[str] | None = None,
    data_dir: Path | None = None,
    gate_store_path: Path | None = None,
) -> dict[str, Any]:
    """Pick the stickiest library buy-tier ticker with outstanding filing gaps."""
    from value_investor.data_library import DEFAULT_LIBRARY_ROOT
    from value_investor.library_ingest_escalation import library_ingest_ticker_has_gaps
    from value_investor.library_ingest_loop import (
        load_library_buy_tier_reports,
        select_library_ingest_targets,
    )

    market = str(market_id or "").strip()
    if not market:
        return {"should_dispatch": False, "reason": "market_id required"}
    root = Path(library_root) if library_root is not None else DEFAULT_LIBRARY_ROOT
    loaded = reports
    if loaded is None:
        try:
            loaded = load_library_buy_tier_reports(root, market)
        except FileNotFoundError:
            return {"should_dispatch": False, "reason": "library screen shortlist missing"}
    if not loaded:
        return {"should_dispatch": False, "reason": f"no buy-tier reports for {market}"}

    targets = select_library_ingest_targets(
        loaded,
        library_root=root,
        market_id=market,
        max_targets=max(1, int(max_candidates)),
        gap_only=True,
    )
    sticky_rank = {
        "unmeasured": 0,
        "zero_body": 1,
        "indexed_without_body": 2,
        "thin_bodies": 3,
    }
    targets = sorted(
        targets,
        key=lambda row: _gap_pin_sort_key(
            reason=str(row.reason),
            ticker=str(row.ticker),
            priority_score=float(row.priority_score or 0.0),
            sticky_rank=sticky_rank,
        ),
    )
    if coverage_gap_priority_tickers is None:
        coverage_gap_priority_tickers = library_gap_closure_fetch_priority_tickers(
            market,
            gate_store_path=gate_store_path,
            data_dir=data_dir,
            library_root=root,
        )
    targets = _apply_coverage_gap_priority_sort(
        targets,
        priority_tickers=coverage_gap_priority_tickers,
        sticky_rank=sticky_rank,
    )
    effective_order = _effective_gap_ticker_priority(health_after)
    if effective_order:
        rank = {ticker: idx for idx, ticker in enumerate(effective_order)}

        def _effective_rank(row: Any) -> int:
            return rank.get(
                str(row.ticker or "").upper(), len(rank) + sticky_rank.get(str(row.reason), 9)
            )

        targets = sorted(
            targets,
            key=lambda row: (
                _effective_rank(row),
                1
                if str(row.reason) in _IWB_LIKE_REASONS
                and ticker_ir_allowlist_count(row.ticker) <= 0
                else 0,
                -float(row.priority_score or 0.0),
                str(row.ticker),
            ),
        )

    def _viable(row: Any) -> bool:
        return not has_recent_zero_yield_intensive_for_ticker(
            str(row.ticker or ""),
            runs_path=runs_path,
            market_id=market,
        )

    skipped_zero_yield = sum(1 for row in targets if not _viable(row))
    viable = [row for row in targets if _viable(row)]

    prefer = str(prefer_ticker or "").strip().upper()
    if prefer:
        if has_recent_zero_yield_intensive_for_ticker(
            prefer,
            runs_path=runs_path,
            market_id=market,
        ):
            prefer = ""
        else:
            for row in viable:
                if str(row.ticker).upper() == prefer:
                    allow = ticker_ir_allowlist_count(row.ticker)
                    return {
                        "should_dispatch": True,
                        "pin_ticker": row.ticker,
                        "market_id": market,
                        "reason": (
                            f"preferred sticky ticker {row.ticker} "
                            f"(reason={row.reason}, indexed_without_body="
                            f"{row.indexed_without_body}, ir_allowlist={allow})"
                        ),
                        "ir_allowlist_count": allow,
                        "skipped_zero_yield": skipped_zero_yield,
                    }
            if library_ingest_ticker_has_gaps(prefer, market_id=market, library_root=root):
                allow = ticker_ir_allowlist_count(prefer)
                return {
                    "should_dispatch": True,
                    "pin_ticker": prefer,
                    "market_id": market,
                    "reason": (
                        f"preferred sticky ticker {prefer} still has filing gaps "
                        f"(ir_allowlist={allow})"
                    ),
                    "ir_allowlist_count": allow,
                    "skipped_zero_yield": skipped_zero_yield,
                }
    if not viable:
        return {
            "should_dispatch": False,
            "reason": (
                f"no {market} buy-tier gap candidates left after skipping recent "
                "zero-yield intensive pins — route to hunter / allowlist eng"
            ),
            "skipped_zero_yield": skipped_zero_yield,
        }
    top = viable[0]
    allow = ticker_ir_allowlist_count(top.ticker)
    return {
        "should_dispatch": True,
        "pin_ticker": top.ticker,
        "market_id": market,
        "reason": (
            f"top {market} gap candidate {top.ticker} "
            f"(reason={top.reason}, indexed_without_body={top.indexed_without_body}, "
            f"ir_allowlist={allow})"
        ),
        "ir_allowlist_count": allow,
        "skipped_zero_yield": skipped_zero_yield,
    }


def preferred_library_gap_closure_ticker(
    *,
    prefer_ticker: str | None = None,
    blocker_ticker: str | None = None,
    health_after: dict[str, Any] | None = None,
) -> str | None:
    """Coverage holes first; IWB blocker only when unmeasured / zero-body are empty.

    Intensive pins that prefer an IWB ``blocker_ticker`` can starve the unmeasured
    leftover (AED.BR on 5 Sep 2026 never ran after the LEI path merged).
    """
    explicit = str(prefer_ticker or "").strip()
    if explicit:
        return explicit
    health = health_after if isinstance(health_after, dict) else {}
    for key in ("unmeasured_tickers", "zero_body_tickers"):
        sample = [str(token).strip() for token in (health.get(key) or []) if str(token).strip()]
        if sample:
            return sample[0]
    for key in ("effective_indexed_without_body_tickers", "indexed_without_body_tickers"):
        sample = [str(token).strip() for token in (health.get(key) or []) if str(token).strip()]
        if sample:
            return sample[0]
    for key in ("effective_thin_body_tickers",):
        sample = [str(token).strip() for token in (health.get(key) or []) if str(token).strip()]
        if sample:
            return sample[0]
    blocker = str(blocker_ticker or "").strip()
    return blocker or None


def evaluate_library_ingest_gap_closure_followup(
    *,
    market_id: str,
    health_after: dict[str, Any],
    was_gap_closure_run: bool,
    stalled: bool = False,
    improved: Any = None,
    health_before: dict[str, Any] | None = None,
    partial: bool = False,
    runtime_cutoff: bool = False,
    discovery_scan: Any = None,
    deepen_results: Any = None,
    blocker_ticker: str | None = None,
    prefer_ticker: str | None = None,
    library_root: Path | None = None,
    reports: list[Any] | None = None,
    tasks_path: Path = Path("docs/data/engineering_tasks.json"),
    runs_path: Path | None = None,
    gate_store_path: Path | None = None,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    """Dispatch intensive single-ticker gap closure after library stall or slowdown.

    Fires when a weekday batch is stalled, or improved nobody, and buy-tier
    gaps remain. Partial / ``runtime_cutoff`` runs still skip when discovery
    itself was cut off or deepen never started (unfair sample). After the
    discovery time cap, a cutoff deepen that already ran ≥1 ticker and
    improved nobody is a real slowdown and may dispatch. Productive runs
    with leftover IWB still wait for the next deepen.
    """
    market = str(market_id or "").strip()
    if not market:
        return {"should_dispatch": False, "reason": "market_id required"}
    if was_gap_closure_run:
        return {"should_dispatch": False, "reason": "current run was already gap closure"}
    if partial or runtime_cutoff:
        if _library_discovery_did_not_finish(discovery_scan):
            return {
                "should_dispatch": False,
                "reason": "partial or runtime_cutoff run — discovery did not finish",
            }
        if _library_deepen_result_count(deepen_results) <= 0:
            return {
                "should_dispatch": False,
                "reason": "partial or runtime_cutoff run — deepen never started",
            }
    if _library_outstanding_ingest_gaps(health_after) <= 0:
        return {
            "should_dispatch": False,
            "reason": "no outstanding library ingest gaps after batch",
        }
    improved_count = _improved_count(improved)
    if not stalled:
        if isinstance(health_before, dict) and health_after:
            gaps_before = _library_outstanding_ingest_gaps(health_before)
            gaps_after = _library_outstanding_ingest_gaps(health_after)
            if gaps_after < gaps_before:
                return {
                    "should_dispatch": False,
                    "reason": "batch improved coverage; leftover gaps wait for next deepen",
                }
        elif _deepen_batch_moved_parity_needles(deepen_results):
            return {
                "should_dispatch": False,
                "reason": "batch improved coverage; leftover gaps wait for next deepen",
            }
        elif improved_count > 0 and not deepen_results:
            return {
                "should_dispatch": False,
                "reason": "batch improved coverage; leftover gaps wait for next deepen",
            }
    if has_recent_intensive_gap_closure_run(
        runs_path=runs_path,
        within_hours=6.0,
        market_id=market,
    ):
        return {
            "should_dispatch": False,
            "reason": f"intensive gap closure run for {market} within 6h",
        }
    from value_investor.library_ingest_escalation import (
        has_open_library_ingest_task_for_market,
    )

    if has_open_library_ingest_task_for_market(market, tasks_path=tasks_path):
        return {
            "should_dispatch": False,
            "reason": f"open library ingest engineering task for {market}",
        }
    coverage_priority = library_gap_closure_fetch_priority_tickers(
        market,
        gate_store_path=gate_store_path,
        data_dir=data_dir,
        library_root=library_root,
    )
    prefer = preferred_library_gap_closure_ticker(
        prefer_ticker=prefer_ticker,
        blocker_ticker=blocker_ticker,
        health_after=health_after,
    )
    if not prefer and coverage_priority:
        from value_investor.data_library import DEFAULT_LIBRARY_ROOT
        from value_investor.library_ingest_escalation import library_ingest_ticker_has_gaps

        root = Path(library_root) if library_root is not None else DEFAULT_LIBRARY_ROOT
        for token in coverage_priority:
            if library_ingest_ticker_has_gaps(token, market_id=market, library_root=root):
                prefer = token
                break
    candidate = select_library_gap_closure_candidate(
        market_id=market,
        library_root=library_root,
        prefer_ticker=prefer,
        health_after=health_after,
        reports=reports,
        runs_path=runs_path,
        coverage_gap_priority_tickers=coverage_priority or None,
        data_dir=data_dir,
        gate_store_path=gate_store_path,
    )
    if not candidate.get("should_dispatch"):
        return candidate
    if stalled:
        title = "Library ingest stall gap-closure follow-up"
        summary = (
            f"{market} ingest health stalled with outstanding buy-tier filing gaps; "
            "intensive single-ticker pass for the stickiest name."
        )
    elif partial or runtime_cutoff:
        title = "Library ingest slowdown gap-closure follow-up"
        summary = (
            f"{market} weekday deepen finished discovery and improved 0 tickers "
            "before the runtime cutoff; intensive single-ticker pass for the "
            "stickiest name."
        )
    else:
        title = "Library ingest slowdown gap-closure follow-up"
        summary = (
            f"Complete {market} weekday batch improved 0 tickers with outstanding "
            "buy-tier filing gaps; intensive single-ticker pass for the stickiest name."
        )
    return {
        **candidate,
        "trigger": "stall_slowdown",
        "title": title,
        "summary": summary,
    }


def library_ingest_followup_loop_payloads(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract per-market loop dicts from a single-loop or sprint/maintenance JSON."""
    if not isinstance(payload, dict):
        return []
    if isinstance(payload.get("markets"), list) and isinstance(payload.get("results"), list):
        loops = [
            row
            for row in payload.get("results") or []
            if isinstance(row, dict) and str(row.get("market_id") or "").strip()
        ]
        if loops:
            return loops
    if payload.get("market_id") or isinstance(payload.get("health_after"), dict):
        return [payload]
    return []


def library_ingest_followup_dispatch_rows(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Normalize single-market or batch follow-up JSON into dispatch rows."""
    if not isinstance(payload, dict):
        return []
    rows = payload.get("dispatches")
    if isinstance(rows, list):
        return [row for row in rows if isinstance(row, dict) and row.get("should_dispatch")]
    if payload.get("should_dispatch"):
        return [payload]
    return []


def evaluate_library_ingest_gap_closure_followups(
    payload: dict[str, Any],
    *,
    market_id: str | None = None,
    prefer_ticker: str | None = None,
    library_root: Path | None = None,
    tasks_path: Path = Path("docs/data/engineering_tasks.json"),
    runs_path: Path | None = None,
) -> dict[str, Any]:
    """Evaluate stall/slowdown follow-up for one loop JSON or a multi-market batch."""
    wanted = str(market_id or "").strip()
    loops = library_ingest_followup_loop_payloads(payload)
    if wanted:
        filtered = [row for row in loops if str(row.get("market_id") or "").strip() == wanted]
        loops = filtered or [{**payload, "market_id": wanted}]
    if not loops:
        return {"should_dispatch": False, "reason": "no library ingest loop payload"}
    evaluations: list[dict[str, Any]] = []
    for row in loops:
        mid = str(row.get("market_id") or wanted or "").strip()
        result = evaluate_library_ingest_gap_closure_followup(
            market_id=mid,
            health_after=row.get("health_after") or {},
            health_before=row.get("health_before"),
            was_gap_closure_run=bool(row.get("recorded_gap_closure")),
            stalled=bool(row.get("stalled")),
            improved=row.get("improved"),
            partial=bool(row.get("partial")),
            runtime_cutoff=bool(row.get("runtime_cutoff")),
            discovery_scan=row.get("discovery_scan"),
            deepen_results=row.get("results"),
            blocker_ticker=row.get("blocker_ticker"),
            prefer_ticker=prefer_ticker,
            library_root=library_root,
            tasks_path=tasks_path,
            runs_path=runs_path,
        )
        result.setdefault("market_id", mid)
        evaluations.append(result)
    if len(evaluations) == 1:
        return evaluations[0]
    dispatches = [row for row in evaluations if row.get("should_dispatch")]
    return {
        "should_dispatch": bool(dispatches),
        "dispatches": dispatches,
        "evaluations": evaluations,
    }


def evaluate_weekly_gap_closure_followup(
    *,
    health_after: dict[str, Any],
    was_gap_closure_run: bool,
    latest_path: Path = Path("docs/data/latest.json"),
    data_dir: Path = Path("docs/data"),
    suggestions_path: Path = DEFAULT_SUGGESTIONS_PATH,
    tasks_path: Path = Path("docs/data/engineering_tasks.json"),
    runs_path: Path | None = None,
) -> dict[str, Any]:
    """After weekday batch ingest, dispatch intensive single-ticker gap closure when gaps persist."""
    if was_gap_closure_run:
        return {"should_dispatch": False, "reason": "current run was already gap closure"}
    indexed_without_body = int(health_after.get("indexed_without_body") or 0)
    zero_body_buy_tier = int(health_after.get("zero_body_buy_tier") or 0)
    if indexed_without_body <= 0 and zero_body_buy_tier <= 0:
        return {"should_dispatch": False, "reason": "no outstanding ingest gaps after batch"}
    if has_recent_intensive_gap_closure_run(runs_path=runs_path, within_hours=6.0):
        return {"should_dispatch": False, "reason": "intensive gap closure run within 6h"}
    from value_investor.ingest_loop import has_open_ingest_engineering_tasks

    if has_open_ingest_engineering_tasks(tasks_path):
        return {"should_dispatch": False, "reason": "open ingest engineering task in flight"}
    candidate = select_gap_closure_candidate(
        latest_path=latest_path,
        data_dir=data_dir,
        suggestions_path=suggestions_path,
        prefer_paper_holdings=False,
        runs_path=runs_path,
    )
    if not candidate.get("should_dispatch"):
        return candidate
    return {
        **candidate,
        "trigger": "weekly_followup",
        "title": "Weekday ingest gap-closure follow-up",
        "summary": (
            "Automated intensive single-ticker pass after weekday batch left outstanding "
            "indexed_without_body on buy-tier names; review outcome for ingest-loop policy."
        ),
    }


def evaluate_eng_idle_gap_closure_dispatch(
    *,
    open_count: int,
    pr_open_count: int,
    agent_running_count: int = 0,
    latest_path: Path = Path("docs/data/latest.json"),
    data_dir: Path = Path("docs/data"),
    suggestions_path: Path = DEFAULT_SUGGESTIONS_PATH,
    tasks_path: Path = Path("docs/data/engineering_tasks.json"),
    runs_path: Path | None = None,
) -> dict[str, Any]:
    """When engineering queue is idle, dispatch intensive gap closure for paper holdings / buy-tier."""
    if int(open_count) > 0 or int(pr_open_count) > 0:
        return {"should_dispatch": False, "reason": "engineering queue not idle"}
    if int(agent_running_count) > 0:
        return {"should_dispatch": False, "reason": "engineering agent still running"}
    if has_recent_intensive_gap_closure_run(runs_path=runs_path, within_hours=6.0):
        return {"should_dispatch": False, "reason": "intensive gap closure run within 6h"}
    from value_investor.ingest_loop import has_open_ingest_engineering_tasks

    if has_open_ingest_engineering_tasks(tasks_path):
        return {"should_dispatch": False, "reason": "open ingest engineering task in flight"}
    candidate = select_gap_closure_candidate(
        latest_path=latest_path,
        data_dir=data_dir,
        suggestions_path=suggestions_path,
        prefer_paper_holdings=True,
        runs_path=runs_path,
    )
    if not candidate.get("should_dispatch"):
        return candidate
    return {
        **candidate,
        "trigger": "eng_idle",
        "title": "Eng-idle ingest gap-closure pass",
        "summary": (
            "Engineering queue idle with outstanding ingest gaps on paper holdings or top "
            "buy-tier candidate; intensive single-ticker closure for horizon assessment."
        ),
    }


def _gap_closure_eng_compile_sort_key(run: dict[str, Any]) -> tuple[Any, ...]:
    """Prefer current coverage-hole blockers with empty IR allowlists over stale IWB.

    Without this, ``compile_pending_gap_closure_engineering(limit=1)`` can mint eng
    tasks from months-old pending_review rows while today's unmeasured / 0-allowlist
    intensive (e.g. OIZ.IR) never reaches the compile head.
    """
    params = run.get("params") or {}
    ticker = str(run.get("ticker") or "").strip().upper()
    blocker = str(params.get("critical_path_blocker") or "").strip().lower()
    results = run.get("outcome") or {}
    result_rows = list(results.get("results") or results.get("per_ticker") or [])
    reason = ""
    if result_rows and isinstance(result_rows[0], dict):
        reason = str(result_rows[0].get("reason") or "").strip().lower()
    allow = ticker_ir_allowlist_count(ticker) if ticker else 0
    coverage_hole = (
        0
        if (blocker in {"unmeasured", "zero_body"} or reason in {"unmeasured", "zero_body"})
        else 1
    )
    missing_ir = 0 if allow <= 0 else 1
    zero_yield = 0 if intensive_run_was_zero_yield(run) else 1
    # Newest first among equal priority.
    stamp = str(run.get("completed_at") or run.get("recorded_at") or "")
    return (coverage_hole, missing_ir, zero_yield, stamp == "", stamp)


def count_zero_yield_intensives_for_ticker(
    ticker: str,
    *,
    market_id: str | None = None,
    runs_path: Path | None = None,
    min_count: int = 2,
) -> int:
    """Count completed intensive zero-yield pins for a ticker (newest first, no age cap)."""
    token = str(ticker or "").strip().upper()
    if not token:
        return 0
    wanted_market = str(market_id or "").strip()
    store = load_ingest_gap_closure_runs(runs_path)
    count = 0
    for row in reversed(store.get("runs") or []):
        if str(row.get("ticker") or "").strip().upper() != token:
            continue
        params = row.get("params") or {}
        if not params.get("intensive_gap_closure"):
            continue
        row_market = str(params.get("market_id") or "").strip()
        if wanted_market and row_market != wanted_market:
            continue
        if not intensive_run_was_zero_yield(row):
            # Non-zero yield breaks the consecutive stall chain for escalation.
            break
        count += 1
        if count >= max(1, int(min_count)) * 3:
            break
    return count


def stuck_coverage_tickers_missing_ir(
    *,
    market_status: dict[str, Any] | None = None,
    runs_path: Path | None = None,
    min_zero_yield: int = 2,
) -> list[dict[str, Any]]:
    """Focus/sprint unmeasured or zero-body tickers with 0 IR URLs after N zero-yields.

    Used by ops-monitor / Daily hub to escalate IR-seed work instead of endless
    empty deepen pins. Does **not** auto-park unmeasured names.
    """
    status = market_status if isinstance(market_status, dict) else {}
    focus = str(status.get("focus_market") or "").strip()
    out: list[dict[str, Any]] = []
    for market in status.get("markets") or []:
        if not isinstance(market, dict):
            continue
        market_id = str(market.get("market_id") or "").strip()
        if not market_id:
            continue
        is_focus = bool(market.get("is_focus")) or market_id == focus
        # Escalate for focus head; spare streams still surface but lower urgency.
        health = market.get("filing_health") or {}
        if not isinstance(health, dict):
            continue
        progress = market.get("sprint_progress") or {}
        warnings = progress.get("admission_warnings") if isinstance(progress, dict) else []
        warning_ids = {str(w.get("id") or "") for w in (warnings or []) if isinstance(w, dict)}
        candidates: list[tuple[str, str]] = []
        if "unmeasured_stuck" in warning_ids:
            for token in health.get("unmeasured_tickers") or []:
                text = str(token or "").strip().upper()
                if text:
                    candidates.append((text, "unmeasured"))
        if "zero_body_stuck" in warning_ids:
            for token in health.get("zero_body_tickers") or []:
                text = str(token or "").strip().upper()
                if text:
                    candidates.append((text, "zero_body"))
        for ticker, hole in candidates:
            allow = ticker_ir_allowlist_count(ticker)
            if allow > 0:
                continue
            zero_n = count_zero_yield_intensives_for_ticker(
                ticker,
                market_id=market_id,
                runs_path=runs_path,
                min_count=min_zero_yield,
            )
            if zero_n < max(1, int(min_zero_yield)):
                continue
            out.append(
                {
                    "market_id": market_id,
                    "is_focus": is_focus,
                    "ticker": ticker,
                    "coverage_hole": hole,
                    "ir_allowlist_count": allow,
                    "zero_yield_intensives": zero_n,
                }
            )
    return out


def evaluate_sector_headwind_coverage_gap_closure_batch(
    *,
    library_root: Path | None = None,
    gate_store_path: Path | None = None,
    tasks_path: Path = Path("docs/data/engineering_tasks.json"),
    runs_path: Path | None = None,
    stalled: bool = True,
) -> dict[str, Any]:
    """Pick the next sector-headwind gap market for intensive library gap closure.

    Uses existing stall/slowdown follow-up batching; does not rememo or spray ingest.
    """
    from value_investor.library_ingest_escalation import snapshot_library_buy_tier_filing_health

    markets = sector_headwind_coverage_gap_markets_with_filing_gaps(library_root=library_root)
    if not markets:
        return {
            "should_dispatch": False,
            "reason": "no buy-tier filing gaps in sector-headwind coverage markets",
            "finding_signature": SECTOR_HEADWIND_GATE_COVERAGE_GAP_SIGNATURE,
        }
    evaluations: list[dict[str, Any]] = []
    for market in markets:
        health = snapshot_library_buy_tier_filing_health(market, library_root=library_root)
        result = evaluate_library_ingest_gap_closure_followup(
            market_id=market,
            health_after=health,
            was_gap_closure_run=False,
            stalled=stalled,
            library_root=library_root,
            gate_store_path=gate_store_path,
            tasks_path=tasks_path,
            runs_path=runs_path,
        )
        result.setdefault("market_id", market)
        result["finding_signature"] = SECTOR_HEADWIND_GATE_COVERAGE_GAP_SIGNATURE
        evaluations.append(result)
        if result.get("should_dispatch"):
            return {
                **result,
                "evaluations": evaluations,
                "markets_batch": markets,
            }
    return {
        "should_dispatch": False,
        "reason": "sector-headwind coverage markets have gaps but follow-up blocked",
        "evaluations": evaluations,
        "markets_batch": markets,
        "finding_signature": SECTOR_HEADWIND_GATE_COVERAGE_GAP_SIGNATURE,
    }


def evaluate_gate_fields_ftse_gap_closure_followup(
    *,
    data_dir: Path = Path("docs/data"),
    tasks_path: Path = Path("docs/data/engineering_tasks.json"),
    runs_path: Path | None = None,
) -> dict[str, Any]:
    """Intensive FTSE gap closure when gate-read fields are missing on a new fiscal year."""
    from value_investor.complete_names_p1_ingest_pins import list_p1_ingest_pin_tickers
    from value_investor.research.xbrl_annual_eps import FTSE_MARKET

    priority = _merge_priority_tickers(
        list_p1_ingest_pin_tickers(FTSE_MARKET),
        gate_fields_gap_priority_tickers(FTSE_MARKET, data_dir=data_dir),
    )
    if not priority:
        return {"should_dispatch": False, "reason": "no FTSE gate-field gaps on P1 targets"}
    if has_recent_intensive_gap_closure_run(runs_path=runs_path, within_hours=6.0):
        return {"should_dispatch": False, "reason": "intensive gap closure run within 6h"}
    from value_investor.ingest_loop import has_open_ingest_engineering_tasks

    if has_open_ingest_engineering_tasks(tasks_path):
        return {"should_dispatch": False, "reason": "open ingest engineering task in flight"}
    pin: str | None = None
    for token in priority:
        if gap_closure_ticker_has_gaps(token, data_dir=data_dir):
            pin = token
            break
    if not pin:
        return {
            "should_dispatch": False,
            "reason": "FTSE gate-field gaps have no outstanding ingest filing gaps",
        }
    if has_recent_zero_yield_intensive_for_ticker(pin, runs_path=runs_path, market_id=None):
        return {
            "should_dispatch": False,
            "reason": f"FTSE gate-field pin {pin} recently burned a zero-yield intensive",
        }
    allow = ticker_ir_allowlist_count(pin)
    return {
        "should_dispatch": True,
        "pin_ticker": pin,
        "reason": (
            f"FTSE gate-field gap candidate {pin} with outstanding ingest gaps "
            f"(ir_allowlist={allow})"
        ),
        "ir_allowlist_count": allow,
        "trigger": "data_self_heal_gate_fields",
        "title": "Gate-field gap-closure follow-up",
        "summary": (
            "Buy-tier / holding name has gate-read fields missing on a newly reported "
            "fiscal year; intensive ingest pass to fetch filing bodies for XBRL backfill."
        ),
    }


def evaluate_gate_fields_gap_closure_batch(
    *,
    library_root: Path | None = None,
    data_dir: Path | None = None,
    gate_store_path: Path | None = None,
    tasks_path: Path = Path("docs/data/engineering_tasks.json"),
    runs_path: Path | None = None,
    stalled: bool = True,
) -> dict[str, Any]:
    """Pick the next library market for intensive gap closure on gate-field gaps."""
    markets = gate_fields_gap_markets_with_filing_gaps(
        library_root=library_root,
        data_dir=data_dir,
    )
    if not markets:
        return {
            "should_dispatch": False,
            "reason": "no library markets with gate-field and filing gaps",
            "finding_signature": GATE_FIELDS_MISSING_SIGNATURE,
        }
    evaluations: list[dict[str, Any]] = []
    for market in markets:
        from value_investor.library_ingest_escalation import snapshot_library_buy_tier_filing_health

        health = snapshot_library_buy_tier_filing_health(market, library_root=library_root)
        result = evaluate_library_ingest_gap_closure_followup(
            market_id=market,
            health_after=health,
            was_gap_closure_run=False,
            stalled=stalled,
            library_root=library_root,
            gate_store_path=gate_store_path,
            data_dir=data_dir,
            tasks_path=tasks_path,
            runs_path=runs_path,
        )
        result.setdefault("market_id", market)
        result["finding_signature"] = GATE_FIELDS_MISSING_SIGNATURE
        evaluations.append(result)
        if result.get("should_dispatch"):
            return {
                **result,
                "evaluations": evaluations,
                "markets_batch": markets,
            }
    return {
        "should_dispatch": False,
        "reason": "gate-field markets have gaps but follow-up blocked",
        "evaluations": evaluations,
        "markets_batch": markets,
        "finding_signature": GATE_FIELDS_MISSING_SIGNATURE,
    }


def data_self_heal_gate_fields_gap_closure_rerun(
    task: dict[str, Any],
    *,
    library_root: Path | None = None,
    data_dir: Path | None = None,
    gate_store_path: Path | None = None,
    tasks_path: Path = Path("docs/data/engineering_tasks.json"),
    runs_path: Path | None = None,
) -> dict[str, Any]:
    """Rerun params after eng-20261222-12 merges (gate-field intensive gap-closure pin)."""
    evidence = task.get("evidence") if isinstance(task.get("evidence"), dict) else {}
    if str(evidence.get("signature") or "") != GATE_FIELDS_MISSING_SIGNATURE:
        return {"should_dispatch": False, "reason": "not gate-fields missing task"}
    batch = evaluate_gate_fields_gap_closure_batch(
        library_root=library_root,
        data_dir=data_dir,
        gate_store_path=gate_store_path,
        tasks_path=tasks_path,
        runs_path=runs_path,
    )
    if not batch.get("should_dispatch"):
        root_dir = Path(data_dir) if data_dir is not None else Path("docs/data")
        batch = evaluate_gate_fields_ftse_gap_closure_followup(
            data_dir=root_dir,
            tasks_path=tasks_path,
            runs_path=runs_path,
        )
    if not batch.get("should_dispatch"):
        return batch
    pin = str(batch.get("pin_ticker") or "").strip().upper()
    market = str(batch.get("market_id") or "").strip()
    if not pin:
        return {"should_dispatch": False, "reason": "batch follow-up missing pin ticker"}
    rerun_library = bool(market)
    return {
        "should_dispatch": True,
        "reason": "gate-field gap data-self-heal verification pin",
        "pin_ticker": pin,
        "market_id": market or None,
        "rerun_workflow": "euro-ingest-loop.yml" if rerun_library else "ingest-loop.yml",
        "rerun_ingest_gap_closure": True,
        "rerun_library_ingest_loop": rerun_library,
        "gap_closure_trigger": "data_self_heal_gate_fields",
        "finding_signature": GATE_FIELDS_MISSING_SIGNATURE,
        "task_id": str(task.get("id") or ""),
    }


def data_self_heal_sector_headwind_gap_closure_rerun(
    task: dict[str, Any],
    *,
    library_root: Path | None = None,
    gate_store_path: Path | None = None,
    tasks_path: Path = Path("docs/data/engineering_tasks.json"),
    runs_path: Path | None = None,
) -> dict[str, Any]:
    """Rerun params after eng-20261219-07 merges (library intensive gap-closure pin)."""
    evidence = task.get("evidence") if isinstance(task.get("evidence"), dict) else {}
    if str(evidence.get("signature") or "") != SECTOR_HEADWIND_GATE_COVERAGE_GAP_SIGNATURE:
        return {"should_dispatch": False, "reason": "not sector headwind coverage-gap task"}
    batch = evaluate_sector_headwind_coverage_gap_closure_batch(
        library_root=library_root,
        gate_store_path=gate_store_path,
        tasks_path=tasks_path,
        runs_path=runs_path,
    )
    if not batch.get("should_dispatch"):
        return batch
    pin = str(batch.get("pin_ticker") or "").strip().upper()
    market = str(batch.get("market_id") or "").strip()
    if not pin or not market:
        return {"should_dispatch": False, "reason": "batch follow-up missing pin or market"}
    return {
        "should_dispatch": True,
        "reason": "sector headwind coverage gap data-self-heal verification pin",
        "pin_ticker": pin,
        "market_id": market,
        "rerun_workflow": "euro-ingest-loop.yml",
        "rerun_ingest_gap_closure": True,
        "rerun_library_ingest_loop": True,
        "gap_closure_trigger": "data_self_heal_sector_headwind_coverage",
        "finding_signature": SECTOR_HEADWIND_GATE_COVERAGE_GAP_SIGNATURE,
        "task_id": str(task.get("id") or ""),
    }


def compile_pending_gap_closure_engineering(
    *,
    market_id: str | None = None,
    limit: int = 3,
    tasks_path: Path = Path("docs/data/engineering_tasks.json"),
    runs_path: Path | None = None,
    data_dir: Path = Path("docs/data"),
) -> dict[str, Any]:
    """Queue ingest engineering tasks for pending gap-closure runs that need follow-up."""
    from value_investor.engineering_tasks import compile_ingest_engineering_task_from_trial

    wanted = str(market_id or "").strip()
    pending = list_gap_closure_runs_pending_review(path=runs_path)
    # Aim eng compile at today's coverage-hole / empty-allowlist blockers first.
    pending = sorted(pending, key=_gap_closure_eng_compile_sort_key)
    compiled: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    for run in pending:
        if len(compiled) >= max(0, int(limit)):
            break
        params = run.get("params") or {}
        if not params.get("require_outstanding_gaps"):
            continue
        row_market = str(params.get("market_id") or "").strip()
        if wanted and row_market != wanted:
            continue
        should, reason = should_auto_compile_gap_engineering(
            run,
            data_dir=data_dir,
            tasks_path=tasks_path,
            runs_path=runs_path,
        )
        if not should:
            skipped.append({"run_id": str(run.get("id") or ""), "reason": reason})
            continue
        outcome = compile_ingest_engineering_task_from_trial(
            run,
            tasks_path=tasks_path,
            committed_path=tasks_path,
            data_dir=data_dir,
        )
        if int(outcome.get("compiled_count") or 0) > 0:
            task_ids = list(outcome.get("task_ids") or [])
            compiled.append(
                {
                    "run_id": run.get("id"),
                    "task_id": task_ids[0] if task_ids else outcome.get("task_id"),
                    "compile_reason": reason,
                }
            )
        else:
            skipped.append(
                {
                    "run_id": str(run.get("id") or ""),
                    "reason": str(outcome.get("reason") or "compile_skipped"),
                }
            )
    if compiled:
        from value_investor.engineering_queue import refresh_engineering_queue_ui

        refresh_engineering_queue_ui(tasks_path=tasks_path)
    return {
        "compiled_count": len(compiled),
        "compiled": compiled,
        "skipped": skipped,
        "market_id": wanted or None,
    }
