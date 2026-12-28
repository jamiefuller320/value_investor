"""Read-only P1 active cohort resolver for library hot/cold residency (L760 PR4a)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from value_investor.decision_input_inventory import (
    DEFAULT_STRATEGY_BOOK_PATH,
    load_paper_holdings,
    load_strategy_book_open_tickers,
)
from value_investor.ingest_hunt import market_for_holding
from value_investor.library_remote_manifest import (
    DEMOTION_HYSTERESIS_DAYS,
    REASON_DEMOTED_INACTIVE_30D,
    REASON_FEEDER_CONTROL_BUY_TIER,
    REASON_LAUNCH_QUEUE_HEAD,
    REASON_PENDING_DEMOTION_INACTIVE,
    REASON_PROMOTED_ACTIVE_COHORT,
    REASON_STRATEGY_BOOK_OPEN,
    REASON_STRATEGY_BOOK_SIGNAL_DAY,
    RESIDENCY_GIT,
    RESIDENCY_S3,
    LibraryTickerResidency,
    parse_ticker_from_library_rel,
    residency_by_ticker,
    residency_row_key,
)
from value_investor.paper_fund import BUY_SIGNALS
from value_investor.storage import read_json
from value_investor.strategy_book_signals import universe_markets

DEFAULT_DECISION_INPUT_PATH = Path("docs/data/decision_input_inventory.json")
DEFAULT_LIBRARY_DECISION_INPUT_PATH = Path("docs/data/library_decision_input_inventory.json")
DEFAULT_MARKET_STATUS_PATH = Path("docs/data/market_status.json")
DEFAULT_MEMO_JOB_SUMMARY_PATH = Path("docs/data/strategy_book_memo_job.json")
MEMO_SIGNAL_WINDOW_DAYS = 28
PRIMARY_COLUMN = "primary"
FTSE_MARKET = "ftse350"
# Higher-priority reasons win when a name appears in multiple hot buckets.
_REASON_PRIORITY: dict[str, int] = {
    REASON_STRATEGY_BOOK_OPEN: 0,
    REASON_STRATEGY_BOOK_SIGNAL_DAY: 1,
    REASON_FEEDER_CONTROL_BUY_TIER: 2,
    REASON_LAUNCH_QUEUE_HEAD: 3,
}


def _safe_read(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    if not path.is_file():
        return None, f"missing: {path.as_posix()}"
    try:
        payload = read_json(path)
    except (OSError, ValueError, TypeError) as exc:
        return None, f"unreadable: {path.as_posix()} ({exc})"
    if not isinstance(payload, dict):
        return None, f"invalid root: {path.as_posix()}"
    return payload, None


def _as_date(value: Any) -> date | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _open_positions_all_markets(book: dict[str, Any]) -> set[tuple[str, str]]:
    out: set[tuple[str, str]] = set()
    for episode in book.get("episodes") or []:
        if not isinstance(episode, dict) or episode.get("column") != PRIMARY_COLUMN:
            continue
        if str(episode.get("status") or "") != "open" or episode.get("exit_session"):
            continue
        if not episode.get("fill_session"):
            continue
        market = str(episode.get("market") or "").strip()
        ticker = str(episode.get("ticker") or "").strip().upper()
        if market and ticker:
            out.add((market, ticker))
    return out


def _signal_day_positions(book: dict[str, Any], *, as_of: date) -> set[tuple[str, str]]:
    start = as_of - timedelta(days=MEMO_SIGNAL_WINDOW_DAYS)
    out: set[tuple[str, str]] = set()
    for event in book.get("events") or []:
        if not isinstance(event, dict):
            continue
        kind = str(event.get("kind") or "")
        if kind == "signal_day":
            pass
        elif kind == "pending_fill" and str(event.get("column") or "") == "primary":
            pass
        else:
            continue
        moment = _as_date(
            event.get("session") or event.get("signal_session") or event.get("fill_session")
        )
        if moment is None or moment < start or moment > as_of:
            continue
        market = str(event.get("market") or "").strip()
        ticker = str(event.get("ticker") or "").strip().upper()
        if market and ticker:
            out.add((market, ticker))
    return out


def _memo_job_signal_day(memo_summary: dict[str, Any] | None) -> set[tuple[str, str]]:
    if memo_summary is None:
        return set()
    out: set[tuple[str, str]] = set()
    for row in memo_summary.get("logged") or []:
        if not isinstance(row, dict) or str(row.get("kind") or "") != "signal_day":
            continue
        market = str(row.get("market") or "").strip()
        ticker = str(row.get("ticker") or "").strip().upper()
        if market and ticker:
            out.add((market, ticker))
    return out


def _merge_hot_reason(
    hot: dict[tuple[str, str], str],
    key: tuple[str, str],
    reason: str,
) -> None:
    market_id = str(key[0]).strip()
    ticker = str(key[1]).strip().upper()
    if not market_id or not ticker:
        return
    norm = residency_row_key(market_id, ticker)
    existing = hot.get(norm)
    if existing is None or _REASON_PRIORITY[reason] < _REASON_PRIORITY.get(existing, 99):
        hot[norm] = reason


def _load_feeder_control_buy_tier(
    hot: dict[tuple[str, str], str],
    *,
    decision_input: dict[str, Any] | None,
    library_inventory: dict[str, Any] | None,
    paper_fund_path: Path | None,
) -> None:
    for row in (decision_input or {}).get("rows") or []:
        if not isinstance(row, dict) or not row.get("in_buy_tier"):
            continue
        ticker = str(row.get("ticker") or "").strip().upper()
        if ticker:
            _merge_hot_reason(hot, (FTSE_MARKET, ticker), REASON_FEEDER_CONTROL_BUY_TIER)
    for row in (library_inventory or {}).get("rows") or []:
        if not isinstance(row, dict):
            continue
        signal = str(row.get("signal") or "")
        if signal not in BUY_SIGNALS:
            continue
        market = str(row.get("market_id") or "").strip()
        ticker = str(row.get("ticker") or "").strip().upper()
        if market and ticker:
            _merge_hot_reason(hot, (market, ticker), REASON_FEEDER_CONTROL_BUY_TIER)
    for ticker in sorted(load_paper_holdings(paper_fund_path)):
        market = market_for_holding(ticker)
        if market:
            _merge_hot_reason(hot, (market, ticker), REASON_FEEDER_CONTROL_BUY_TIER)


def _launch_queue_head_library_scope(
    hot: dict[tuple[str, str], str],
    *,
    library_inventory: dict[str, Any] | None,
    market_status_path: Path,
) -> None:
    """Strategy book took launch-queue head at signature — library buy-tier in v0 universe."""
    markets = set(universe_markets(market_status_path))
    for row in (library_inventory or {}).get("rows") or []:
        if not isinstance(row, dict):
            continue
        market = str(row.get("market_id") or "").strip()
        if market not in markets:
            continue
        if str(row.get("signal") or "") not in BUY_SIGNALS:
            continue
        ticker = str(row.get("ticker") or "").strip().upper()
        if market and ticker:
            _merge_hot_reason(hot, (market, ticker), REASON_LAUNCH_QUEUE_HEAD)


@dataclass(frozen=True)
class ActiveCohortSnapshot:
    """P1 hot cohort with per-name winning reason and input miss diagnostics."""

    hot_reasons: dict[tuple[str, str], str]
    missing_inputs: list[str] = field(default_factory=list)
    fail_safe_git: bool = False

    def is_hot(self, market_id: str, ticker: str) -> bool:
        return residency_row_key(market_id, ticker) in self.hot_reasons


def resolve_active_cohort(
    *,
    as_of: date | None = None,
    strategy_book_path: Path = DEFAULT_STRATEGY_BOOK_PATH,
    decision_input_path: Path = DEFAULT_DECISION_INPUT_PATH,
    library_inventory_path: Path = DEFAULT_LIBRARY_DECISION_INPUT_PATH,
    market_status_path: Path = DEFAULT_MARKET_STATUS_PATH,
    memo_job_summary_path: Path = DEFAULT_MEMO_JOB_SUMMARY_PATH,
    paper_fund_path: Path | None = None,
) -> ActiveCohortSnapshot:
    """Load the P1 hot set from committed ops stores (read-only, no S3)."""
    day = as_of or datetime.now(UTC).date()
    missing: list[str] = []
    fail_safe = False

    book, err = _safe_read(strategy_book_path)
    if err:
        missing.append(err)
        fail_safe = True
        book = {}
    decision_input, err = _safe_read(decision_input_path)
    if err:
        missing.append(err)
        fail_safe = True
    library_inventory, err = _safe_read(library_inventory_path)
    if err:
        missing.append(err)
        fail_safe = True
    memo_summary, err = _safe_read(memo_job_summary_path)
    if err:
        missing.append(err)

    hot: dict[tuple[str, str], str] = {}

    for market, ticker in _open_positions_all_markets(book):
        _merge_hot_reason(hot, (market, ticker), REASON_STRATEGY_BOOK_OPEN)

    for market, ticker in _signal_day_positions(book, as_of=day):
        _merge_hot_reason(hot, (market, ticker), REASON_STRATEGY_BOOK_SIGNAL_DAY)
    for market, ticker in _memo_job_signal_day(memo_summary):
        _merge_hot_reason(hot, (market, ticker), REASON_STRATEGY_BOOK_SIGNAL_DAY)

    for ticker in sorted(load_strategy_book_open_tickers(strategy_book_path)):
        _merge_hot_reason(hot, (FTSE_MARKET, ticker), REASON_STRATEGY_BOOK_OPEN)

    _load_feeder_control_buy_tier(
        hot,
        decision_input=decision_input,
        library_inventory=library_inventory,
        paper_fund_path=paper_fund_path,
    )

    if market_status_path.is_file():
        _launch_queue_head_library_scope(
            hot,
            library_inventory=library_inventory,
            market_status_path=market_status_path,
        )
    else:
        missing.append(f"missing: {market_status_path.as_posix()}")
        fail_safe = True

    return ActiveCohortSnapshot(
        hot_reasons=hot,
        missing_inputs=missing,
        fail_safe_git=fail_safe,
    )


def _parse_residency_since(value: str) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


def _iso_z(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


def compute_residency_rows(
    snapshot: ActiveCohortSnapshot,
    *,
    parent_rows: list[LibraryTickerResidency] | None = None,
    object_rel_paths: list[str] | None = None,
    now: datetime | None = None,
) -> list[LibraryTickerResidency]:
    """Apply promote/demote hysteresis rules for manifest ``residency[]``."""
    moment = now or datetime.now(UTC)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    parent_map = residency_by_ticker(list(parent_rows or []))

    keys: set[tuple[str, str]] = set(snapshot.hot_reasons)
    keys.update(parent_map)
    for rel in object_rel_paths or []:
        parsed = parse_ticker_from_library_rel(rel)
        if parsed:
            keys.add(residency_row_key(parsed[0], parsed[1]))

    rows: list[LibraryTickerResidency] = []
    for key in sorted(keys):
        market_id, ticker = key
        in_hot = snapshot.is_hot(market_id, ticker)
        prev = parent_map.get(key)
        hot_reason = snapshot.hot_reasons.get(key, REASON_PROMOTED_ACTIVE_COHORT)

        if in_hot:
            if prev and prev.residency == RESIDENCY_S3 and not snapshot.fail_safe_git:
                since = _iso_z(moment)
            elif prev:
                since = prev.residency_since
            else:
                since = _iso_z(moment)
            rows.append(
                LibraryTickerResidency(
                    market_id=market_id,
                    ticker=ticker,
                    residency=RESIDENCY_GIT,
                    residency_since=since,
                    reason=hot_reason,
                )
            )
            continue

        if snapshot.fail_safe_git:
            if prev:
                rows.append(prev)
            else:
                rows.append(
                    LibraryTickerResidency(
                        market_id=market_id,
                        ticker=ticker,
                        residency=RESIDENCY_GIT,
                        residency_since=_iso_z(moment),
                        reason=REASON_PENDING_DEMOTION_INACTIVE,
                    )
                )
            continue

        if prev and prev.residency == RESIDENCY_S3:
            rows.append(prev)
            continue

        if prev and prev.residency == RESIDENCY_GIT:
            pending = prev.reason == REASON_PENDING_DEMOTION_INACTIVE
            since_dt = _parse_residency_since(prev.residency_since) or moment
            if not pending:
                rows.append(
                    LibraryTickerResidency(
                        market_id=market_id,
                        ticker=ticker,
                        residency=RESIDENCY_GIT,
                        residency_since=_iso_z(moment),
                        reason=REASON_PENDING_DEMOTION_INACTIVE,
                    )
                )
                continue
            if moment - since_dt >= timedelta(days=DEMOTION_HYSTERESIS_DAYS):
                rows.append(
                    LibraryTickerResidency(
                        market_id=market_id,
                        ticker=ticker,
                        residency=RESIDENCY_S3,
                        residency_since=_iso_z(moment),
                        reason=REASON_DEMOTED_INACTIVE_30D,
                    )
                )
            else:
                rows.append(prev)
            continue

        rows.append(
            LibraryTickerResidency(
                market_id=market_id,
                ticker=ticker,
                residency=RESIDENCY_GIT,
                residency_since=_iso_z(moment),
                reason=REASON_PENDING_DEMOTION_INACTIVE,
            )
        )

    return rows


def object_allowed_in_manifest(rel_path: str, residency_rows: list[LibraryTickerResidency]) -> bool:
    """True when a cold blob may appear in ``objects[]`` (S3-resident tickers only)."""
    parsed = parse_ticker_from_library_rel(rel_path)
    if parsed is None:
        return True
    placement = residency_by_ticker(residency_rows).get(residency_row_key(parsed[0], parsed[1]))
    return placement is not None and placement.residency == RESIDENCY_S3
