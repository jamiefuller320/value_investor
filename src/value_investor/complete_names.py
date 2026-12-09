"""Data-pillar scoreboard: complete, usable names for the strategy.

Guiding objective (owner, 2026-12-09): the Data pillar produces complete,
usable names for the strategy book. A name in scope (buy tier on the FTSE 350
screen or a graduated library screen, or an open strategy-book position) is
complete on a day when every input the book checks is usable that day: a
current screen row, decidable decline and sector verdicts, a current chart,
filing bodies, an FCF basis and a research overlay. The memo is delivered on
demand at the fill and is scored separately as memo delivery.

Supporting goals: speed (complete names per day) and quality (accuracy, and
differentiation between similar names).

The daily check joins stores that other checks already refresh. It never
fetches, rememos, ingests or edits a gate. The improvement loop
(``draft_complete_names_improvement_task``) runs only in the ops-monitor apply
pass: it queues at most one engineering task at a time, for a target that
existing automation has not moved for ``STALL_DAYS``, measures it
``MEASURE_DAYS`` after the task closes, retries up to ``MAX_ROUNDS``, then
escalates to the owner. Tasks may only add or correct inputs; gate
thresholds and registration parameters belong to the Strategy pillar.

Definition and baseline: ``docs/PROJECT_OBJECTIVE.md#data-pillar``.
Runbook: ``docs/ops/complete-names-scoreboard.md``.
"""

from __future__ import annotations

import argparse
import re
import statistics
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from value_investor.storage import read_json, write_json

DEFAULT_STORE_PATH = Path("docs/data/complete_names.json")
DEFAULT_FTSE_INVENTORY_PATH = Path("docs/data/decision_input_inventory.json")
DEFAULT_LIBRARY_INVENTORY_PATH = Path("docs/data/library_decision_input_inventory.json")
DEFAULT_DECLINE_PATH = Path("docs/data/operating_decline_gate.json")
DEFAULT_SECTOR_PATH = Path("docs/data/sector_headwind_gate.json")
DEFAULT_STRATEGY_BOOK_PATH = Path("docs/data/strategy_book_observe.json")
DEFAULT_CHARTS_DIR = Path("docs/data/charts")
DEFAULT_TASKS_PATH = Path("docs/data/engineering_tasks.json")

SCHEMA_VERSION = 1
FTSE_MARKET = "ftse350"
PRIMARY_COLUMN = "primary"

SCREEN_MAX_AGE_DAYS = 14
CHART_MAX_AGE_DAYS = 5
CHART_MIN_SESSIONS = 30
MEMO_WINDOW_DAYS = 28
HISTORY_KEEP_DAYS = 400
COMPLETIONS_KEEP_DAYS = 90
EXAMPLES_PER_TARGET = 15

MIN_TARGET_COUNT = 3
STALL_DAYS = 7
MEASURE_DAYS = 7
MAX_ROUNDS = 2
IMPROVED_SHARE = 0.25
REGRESSION_SHARE = 0.05
TASK_PRIORITY_SCORE = 60.0
TASK_SOURCE = "complete_names"

FINDING_TITLE = "Data pillar complete names"
REGRESSION_TITLE = "Data pillar complete names falling"
ESCALATION_TITLE = "Data pillar improvement target needs owner decision"
STORE_FAILED_TITLE = "Data pillar complete names scoreboard failed"

GUIDING_OBJECTIVE = (
    "Produce complete, usable names for the strategy. Supporting goals: speed "
    "(complete names per day) and quality (accuracy, and differentiation "
    "between similar names)."
)

INPUTS = (
    "bind_inventory_row",
    "screen_row",
    "decline_verdict",
    "sector_verdict",
    "price_chart",
    "filing_bodies",
    "fcf_basis",
    "research_overlay",
)
DIFFERENTIATION_FLAGS = (
    "sector_earnings_fallback",
    "sector_regional_basis",
    "decline_annual_only",
)

DOC_PATH = "docs/PROJECT_OBJECTIVE.md"
RUNBOOK_PATH = "docs/ops/complete-names-scoreboard.md"

NO_RULE_CHANGE = (
    "The fix adds or corrects inputs only: no change to gate thresholds, verdict "
    "rules, screen signal thresholds, memo age limits or any strategy-book "
    "registration parameter. Those belong to the Strategy pillar's version review."
)

_LIB_INVENTORY = [
    "src/value_investor/library_decision_input_inventory.py",
    "src/value_investor/decision_input_inventory.py",
    "tests/test_library_decision_input_inventory.py",
    "tests/test_decision_input_inventory.py",
    "docs/ops/decision-input-inventory.md",
]
_LIB_SCREEN = [
    "src/value_investor/library_screen.py",
    "src/value_investor/library_ladder.py",
    "src/value_investor/data_library.py",
    "tests/test_library_screen.py",
    "tests/test_data_library.py",
]
_DECLINE = [
    "src/value_investor/operating_decline_gate.py",
    "tests/test_operating_decline_gate.py",
    "docs/ops/operating-decline-gate.md",
]
_SECTOR = [
    "src/value_investor/sector_headwind_gate.py",
    "tests/test_sector_headwind_gate.py",
    "docs/ops/sector-headwind-gate.md",
]
_INGEST = [
    "src/value_investor/research/filings.py",
    "src/value_investor/research/gap_fill_sources.py",
    "src/value_investor/research/ingest.py",
    "src/value_investor/research/ingest_improvement.py",
    "tests/test_research_filings.py",
    "tests/test_research_ingest.py",
    "tests/test_ingest_improvement.py",
]

TARGETS: dict[str, dict[str, Any]] = {
    "bind_inventory_row": {
        "kind": "completeness",
        "label": "open positions with no decision-input row",
        "lever": (
            "Open strategy-book positions outside the buy tier have no F9-B row, so "
            "their binds are unmeasured. Extend the inventory to cover open positions."
        ),
        "paths": _LIB_INVENTORY,
    },
    "screen_row": {
        "kind": "completeness",
        "label": "screen row missing or stale",
        "lever": (
            f"No signal, or the screen run is older than {SCREEN_MAX_AGE_DAYS} days. "
            "Find why the market's weekly screen did not run or dropped the name."
        ),
        "paths": _LIB_SCREEN,
    },
    "decline_verdict": {
        "kind": "completeness",
        "label": "operating-decline verdict not decidable",
        "lever": (
            "Verdict is insufficient_data or missing. Supply the statement inputs "
            "the gate reads (annual and interim revenue, margin, EPS, FCF)."
        ),
        "paths": _DECLINE,
    },
    "sector_verdict": {
        "kind": "completeness",
        "label": "sector verdict not decidable",
        "lever": (
            "Verdict is insufficient_data or missing. Raise member coverage (charts, "
            "earnings inputs, sector labels) so the sector can be scored. Do not "
            "lower the member-count or coverage thresholds."
        ),
        "paths": _SECTOR + ["src/value_investor/price_charts.py"],
    },
    "price_chart": {
        "kind": "completeness",
        "label": "price chart missing or stale",
        "lever": (
            f"No chart, fewer than {CHART_MIN_SESSIONS} sessions, or last close older "
            f"than {CHART_MAX_AGE_DAYS} days. Check the daily close refresh covers it."
        ),
        "paths": [
            "src/value_investor/price_charts.py",
            "src/value_investor/strategy_book_prices.py",
            "tests/test_price_charts.py",
            "tests/test_strategy_book_prices.py",
        ],
    },
    "filing_bodies": {
        "kind": "completeness",
        "label": "filing bodies missing",
        "lever": "No key filing body text. Fix the fetch path for these names.",
        "paths": _INGEST,
    },
    "fcf_basis": {
        "kind": "completeness",
        "label": "FCF basis not bound",
        "lever": (
            "The screen-versus-filing free-cash-flow check cannot be evaluated: one "
            "side is missing. Supply the filing-side figure or the screen value."
        ),
        "paths": _LIB_INVENTORY
        + ["src/value_investor/scoring/fcf.py", "tests/test_fcf_bridges.py"],
    },
    "research_overlay": {
        "kind": "completeness",
        "label": "research overlay not bound",
        "lever": (
            "No research verdict or no adjusted_signal. Where a memo verdict exists "
            "but the screen run has no row for the name, fix the join so the overlay "
            "is applied."
        ),
        "paths": _LIB_INVENTORY
        + _LIB_SCREEN
        + [
            "src/value_investor/research/overlay_refresh.py",
            "tests/test_overlay_refresh.py",
            "tests/test_research_overlay.py",
        ],
    },
    "memo_delivery": {
        "kind": "memo_delivery",
        "label": "signal-day memo not ready by the fill",
        "lever": (
            "Primary signals that reached the fill with no memo under 21 days. Find "
            "why the memo job missed them (timing, budget skip, other bind)."
        ),
        "paths": [
            "src/value_investor/strategy_book_memo_job.py",
            "src/value_investor/strategy_book_memo_catchup.py",
            "tests/test_strategy_book_memo_job.py",
            "docs/ops/strategy-book-memo-job.md",
        ],
    },
    "sector_earnings_fallback": {
        "kind": "differentiation",
        "label": "sector verdict leans on the screen earnings fallback",
        "lever": (
            "Sector members have no decline-store verdict, so earnings breadth uses "
            "the screen's earnings_growth. Give members their own decline verdicts. "
            "Do not remove the registered fallback."
        ),
        "paths": _SECTOR + _DECLINE,
    },
    "sector_regional_basis": {
        "kind": "differentiation",
        "label": "sector verdict from the regional pool",
        "lever": (
            "The own-market sector has too few covered members. Raise own-market "
            "coverage so the verdict is local. Do not change the pooling rule."
        ),
        "paths": _SECTOR + ["src/value_investor/price_charts.py"],
    },
    "decline_annual_only": {
        "kind": "differentiation",
        "label": "decline verdict from annual figures only",
        "lever": (
            "No evaluable interim revenue or EPS. Supply half-year or quarterly "
            "figures from filings."
        ),
        "paths": _DECLINE + _INGEST,
    },
}
_KIND_ORDER = {"completeness": 0, "memo_delivery": 1, "differentiation": 2}
_OPEN_STATUSES = frozenset({"open", "pr_open", "running", "in_progress", "queued"})


def _as_date(value: Any) -> date | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _read(path: Path) -> dict[str, Any]:
    path = Path(path)
    if not path.exists():
        return {}
    try:
        payload = read_json(path)
    except (OSError, ValueError, TypeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _key(market: str, ticker: str) -> str:
    return f"{market}:{ticker}"


def _open_positions(book: dict[str, Any]) -> set[tuple[str, str]]:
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


def _chart_usable(charts_dir: Path, ticker: str, as_of: date) -> bool:
    payload = _read(Path(charts_dir) / f"{ticker}.json")
    dates = payload.get("dates") or []
    if len(dates) < CHART_MIN_SESSIONS:
        return False
    last = _as_date(dates[-1])
    return last is not None and (as_of - last).days <= CHART_MAX_AGE_DAYS


def _decline_annual_only(decline_row: dict[str, Any]) -> bool:
    checks = decline_row.get("checks") or {}
    return not any(
        bool((checks.get(name) or {}).get("evaluable"))
        for name in checks
        if str(name).startswith(("interim", "eps_interim"))
    )


def _scope_rows(
    ftse_inventory: dict[str, Any],
    library_inventory: dict[str, Any],
    book: dict[str, Any],
) -> list[dict[str, Any]]:
    """One entry per in-scope name with its bind row (or None) and screen time."""
    entries: dict[str, dict[str, Any]] = {}
    ftse_screen_at = ftse_inventory.get("screen_run_at")
    for row in ftse_inventory.get("rows") or []:
        if not isinstance(row, dict):
            continue
        if not (row.get("in_buy_tier") or row.get("in_strategy_book")):
            continue
        ticker = str(row.get("ticker") or "").strip().upper()
        if ticker:
            entries[_key(FTSE_MARKET, ticker)] = {
                "market": FTSE_MARKET,
                "ticker": ticker,
                "bind_row": row,
                "screen_at": ftse_screen_at,
            }
    for row in library_inventory.get("rows") or []:
        if not isinstance(row, dict):
            continue
        market = str(row.get("market_id") or "").strip()
        ticker = str(row.get("ticker") or "").strip().upper()
        if market and ticker:
            entries[_key(market, ticker)] = {
                "market": market,
                "ticker": ticker,
                "bind_row": row,
                "screen_at": row.get("signal_as_of") or row.get("screen_run_at"),
            }
    for market, ticker in sorted(_open_positions(book)):
        entries.setdefault(
            _key(market, ticker),
            {"market": market, "ticker": ticker, "bind_row": None, "screen_at": None},
        )
    return [entries[key] for key in sorted(entries)]


def evaluate_name(
    entry: dict[str, Any],
    *,
    decline_names: dict[str, Any],
    sector_by_market: dict[str, Any],
    charts_dir: Path,
    as_of: date,
) -> dict[str, Any]:
    """Score one in-scope name: which inputs are usable, plus quality flags."""
    market = entry["market"]
    ticker = entry["ticker"]
    bind = entry.get("bind_row")
    gaps: list[str] = []

    if bind is None:
        gaps.append("bind_inventory_row")
    else:
        screen_at = _as_date(entry.get("screen_at"))
        if (
            not str(bind.get("signal") or "").strip()
            or screen_at is None
            or (as_of - screen_at).days > SCREEN_MAX_AGE_DAYS
        ):
            gaps.append("screen_row")

    decline_row = decline_names.get(ticker) or {}
    if decline_row.get("verdict") not in {"clear", "declining"}:
        gaps.append("decline_verdict")

    sector_row = (sector_by_market.get(market) or {}).get(ticker) or {}
    if sector_row.get("sector_verdict") not in {"sound", "headwind"}:
        gaps.append("sector_verdict")

    if not _chart_usable(charts_dir, ticker, as_of):
        gaps.append("price_chart")

    if bind is not None:
        if not bind.get("key_filing_bodies"):
            gaps.append("filing_bodies")
        if not bind.get("fcf_basis_bound"):
            gaps.append("fcf_basis")
        if not bind.get("overlay_bound"):
            gaps.append("research_overlay")

    flags: list[str] = []
    if sector_row.get("earnings_fallback_used"):
        flags.append("sector_earnings_fallback")
    if sector_row.get("sector_basis") == "regional":
        flags.append("sector_regional_basis")
    if decline_row and _decline_annual_only(decline_row):
        flags.append("decline_annual_only")

    overlay_flag = (bind or {}).get("fcf_basis_overlay")
    return {
        "key": _key(market, ticker),
        "market": market,
        "ticker": ticker,
        "complete": not gaps,
        "gaps": gaps,
        "differentiation_flags": flags,
        "fcf_source_disagreement": overlay_flag if isinstance(overlay_flag, bool) else None,
        "memo_recent": bool((bind or {}).get("memo_recent")),
    }


def memo_delivery(book: dict[str, Any], *, as_of: date) -> dict[str, Any]:
    """Primary fills versus memo_not_ready / memo_blocked over the trailing window."""
    start = as_of - timedelta(days=MEMO_WINDOW_DAYS)
    counts = {"filled": 0, "memo_not_ready": 0, "memo_blocked": 0}
    examples: list[str] = []
    for event in book.get("events") or []:
        if not isinstance(event, dict) or event.get("column") != PRIMARY_COLUMN:
            continue
        kind = str(event.get("kind") or "")
        if kind not in counts:
            continue
        moment = _as_date(event.get("fill_session") or event.get("session"))
        if moment is None or moment < start or moment > as_of:
            continue
        counts[kind] += 1
        if kind == "memo_not_ready" and len(examples) < EXAMPLES_PER_TARGET:
            examples.append(_key(str(event.get("market") or ""), str(event.get("ticker") or "")))
    decided = sum(counts.values())
    return {
        "window_days": MEMO_WINDOW_DAYS,
        "primary_fills": counts["filled"],
        "memo_not_ready": counts["memo_not_ready"],
        "memo_blocked": counts["memo_blocked"],
        "not_ready_share": round(counts["memo_not_ready"] / decided, 4) if decided else None,
        "examples": examples,
    }


def _history_entry_on_or_before(history: list[dict[str, Any]], day: date) -> dict[str, Any] | None:
    best: dict[str, Any] | None = None
    for entry in history:
        entry_day = _as_date(entry.get("date"))
        if entry_day is None or entry_day > day:
            continue
        if best is None or entry_day > (_as_date(best.get("date")) or date.min):
            best = entry
    return best


def target_counts(entry: dict[str, Any]) -> dict[str, int]:
    """Counts per improvement target from one history entry (or today's snapshot)."""
    out = {name: int((entry.get("gap_counts") or {}).get(name) or 0) for name in INPUTS}
    for name in DIFFERENTIATION_FLAGS:
        out[name] = int((entry.get("differentiation") or {}).get(name) or 0)
    out["memo_delivery"] = int(entry.get("memo_not_ready") or 0)
    return out


def _ranked_targets(
    today: dict[str, int],
    history: list[dict[str, Any]],
    *,
    as_of: date,
) -> list[dict[str, Any]]:
    week_ago = _history_entry_on_or_before(history, as_of - timedelta(days=STALL_DAYS))
    before = target_counts(week_ago) if week_ago else None
    rows: list[dict[str, Any]] = []
    for target_id, spec in TARGETS.items():
        count = int(today.get(target_id) or 0)
        if count < MIN_TARGET_COUNT:
            continue
        prior = before.get(target_id) if before is not None else None
        rows.append(
            {
                "id": target_id,
                "kind": spec["kind"],
                "label": spec["label"],
                "count": count,
                "count_7d_ago": prior,
                "stalled": prior is not None and count >= prior,
            }
        )
    rows.sort(key=lambda row: (_KIND_ORDER[row["kind"]], -row["count"], row["id"]))
    return rows


def _update_tracking(
    tracking: dict[str, Any],
    *,
    as_of: date,
    scope_keys: set[str],
    complete_keys: set[str],
) -> dict[str, Any]:
    """Day-over-day speed numbers. Reruns on the same day compare to the prior day."""
    today = as_of.isoformat()
    last = tracking.get("last_day") or {}
    prior = tracking.get("prior_day") or {}
    if last.get("date") and last["date"] < today:
        prior = last
    bootstrap = tracking.get("bootstrap_date") or today

    first_in_scope = {
        key: value
        for key, value in (tracking.get("first_in_scope") or {}).items()
        if key in scope_keys
    }
    first_complete = {
        key: value
        for key, value in (tracking.get("first_complete") or {}).items()
        if key in scope_keys
    }
    for key in scope_keys:
        first_in_scope.setdefault(key, today)

    completions = [
        row
        for row in tracking.get("completions") or []
        if (_as_date(row.get("date")) or date.min) >= as_of - timedelta(days=COMPLETIONS_KEEP_DAYS)
        and row.get("date") != today
    ]

    if prior.get("date"):
        prior_complete = set(prior.get("complete_keys") or [])
        newly = sorted(complete_keys - prior_complete)
        dropped = sorted((prior_complete - complete_keys) & scope_keys)
        left_scope = sorted(prior_complete - scope_keys)
    else:
        newly, dropped, left_scope = [], [], []

    for key in newly:
        entered = _as_date(first_in_scope.get(key))
        known = entered is not None and first_in_scope.get(key) != bootstrap
        completions.append(
            {
                "key": key,
                "date": today,
                "days": (as_of - entered).days if known and entered else None,
            }
        )
    for key in complete_keys:
        first_complete.setdefault(key, today)

    return {
        "bootstrap_date": bootstrap,
        "prior_day": prior,
        "last_day": {"date": today, "complete_keys": sorted(complete_keys)},
        "first_in_scope": first_in_scope,
        "first_complete": first_complete,
        "completions": completions,
        "today_delta": {
            "has_prior_day": bool(prior.get("date")),
            "prior_date": prior.get("date"),
            "newly_complete": newly,
            "dropped": dropped,
            "left_scope_while_complete": left_scope,
        },
    }


def _speed(
    history: list[dict[str, Any]], completions: list[dict[str, Any]], *, as_of: date
) -> dict[str, Any]:
    week_start = as_of - timedelta(days=6)
    week = [
        entry
        for entry in history
        if (_as_date(entry.get("date")) or date.min) >= week_start
        and entry.get("newly_complete") is not None
    ]
    newly_7d = sum(int(entry.get("newly_complete") or 0) for entry in week)
    dropped_7d = sum(int(entry.get("dropped") or 0) for entry in week)
    recent_days = [
        int(row["days"])
        for row in completions
        if row.get("days") is not None
        and (_as_date(row.get("date")) or date.min) >= as_of - timedelta(days=MEMO_WINDOW_DAYS)
    ]
    return {
        "days_measured_7d": len(week),
        "newly_complete_7d": newly_7d,
        "dropped_7d": dropped_7d,
        "net_7d": newly_7d - dropped_7d,
        "newly_complete_per_day_7d": round(newly_7d / len(week), 2) if week else None,
        "median_days_to_complete_28d": statistics.median(recent_days) if recent_days else None,
        "completions_with_known_entry_28d": len(recent_days),
    }


def run_complete_names(
    *,
    store_path: Path = DEFAULT_STORE_PATH,
    ftse_inventory_path: Path = DEFAULT_FTSE_INVENTORY_PATH,
    library_inventory_path: Path = DEFAULT_LIBRARY_INVENTORY_PATH,
    decline_path: Path = DEFAULT_DECLINE_PATH,
    sector_path: Path = DEFAULT_SECTOR_PATH,
    strategy_book_path: Path = DEFAULT_STRATEGY_BOOK_PATH,
    charts_dir: Path = DEFAULT_CHARTS_DIR,
    as_of: date | None = None,
    persist: bool = True,
) -> dict[str, Any]:
    """Build today's scoreboard, append to history and optionally persist."""
    now = datetime.now(UTC)
    day = as_of or now.date()
    previous = _read(store_path)
    book = _read(strategy_book_path)
    decline = _read(decline_path)
    sector = _read(sector_path)

    entries = _scope_rows(_read(ftse_inventory_path), _read(library_inventory_path), book)
    rows = [
        evaluate_name(
            entry,
            decline_names=decline.get("names") or {},
            sector_by_market=sector.get("names_by_market") or {},
            charts_dir=charts_dir,
            as_of=day,
        )
        for entry in entries
    ]

    scope_keys = {row["key"] for row in rows}
    complete_keys = {row["key"] for row in rows if row["complete"]}
    gap_counts = {name: 0 for name in INPUTS}
    gap_examples: dict[str, list[str]] = {name: [] for name in INPUTS}
    flag_counts = {name: 0 for name in DIFFERENTIATION_FLAGS}
    flag_examples: dict[str, list[str]] = {name: [] for name in DIFFERENTIATION_FLAGS}
    by_market: dict[str, dict[str, int]] = {}
    for row in rows:
        market = by_market.setdefault(row["market"], {"scope": 0, "complete": 0})
        market["scope"] += 1
        market["complete"] += int(row["complete"])
        for gap in row["gaps"]:
            gap_counts[gap] += 1
            if len(gap_examples[gap]) < EXAMPLES_PER_TARGET:
                gap_examples[gap].append(row["key"])
        for flag in row["differentiation_flags"]:
            flag_counts[flag] += 1
            if len(flag_examples[flag]) < EXAMPLES_PER_TARGET:
                flag_examples[flag].append(row["key"])

    memo = memo_delivery(book, as_of=day)
    disagree = [row for row in rows if row["fcf_source_disagreement"] is not None]

    tracking = _update_tracking(
        previous.get("tracking") or {},
        as_of=day,
        scope_keys=scope_keys,
        complete_keys=complete_keys,
    )
    delta = tracking.pop("today_delta")
    has_prior = delta["has_prior_day"]

    history = [
        entry for entry in previous.get("history") or [] if entry.get("date") != day.isoformat()
    ]
    snapshot = {
        "date": day.isoformat(),
        "scope": len(rows),
        "complete": len(complete_keys),
        "newly_complete": len(delta["newly_complete"]) if has_prior else None,
        "dropped": len(delta["dropped"]) if has_prior else None,
        "gap_counts": gap_counts,
        "differentiation": flag_counts,
        "memo_not_ready": memo["memo_not_ready"],
    }
    history.append(snapshot)
    history = [
        entry
        for entry in history
        if (_as_date(entry.get("date")) or date.min) >= day - timedelta(days=HISTORY_KEEP_DAYS)
    ]
    history.sort(key=lambda entry: str(entry.get("date")))

    week_ago = _history_entry_on_or_before(history, day - timedelta(days=STALL_DAYS))
    targets = _ranked_targets(target_counts(snapshot), history, as_of=day)

    payload: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": now.isoformat(),
        "as_of": day.isoformat(),
        "observe_only": True,
        "influences_live": False,
        "guiding_objective": GUIDING_OBJECTIVE,
        "definition_doc": f"{DOC_PATH}#what-counts-as-a-complete-name",
        "runbook": RUNBOOK_PATH,
        "today": {
            "scope": len(rows),
            "complete": len(complete_keys),
            "complete_share": round(len(complete_keys) / len(rows), 4) if rows else None,
            "complete_7d_ago": int(week_ago["complete"]) if week_ago else None,
            "prior_date": delta["prior_date"],
            "newly_complete": delta["newly_complete"] if has_prior else None,
            "dropped": delta["dropped"] if has_prior else None,
            "left_scope_while_complete": delta["left_scope_while_complete"],
            "by_market": dict(sorted(by_market.items())),
            "gap_counts": gap_counts,
            "gap_examples": gap_examples,
            "complete_with_fresh_memo": sum(
                1 for row in rows if row["complete"] and row["memo_recent"]
            ),
        },
        "speed": _speed(history, tracking["completions"], as_of=day),
        "quality": {
            "accuracy": {
                "fcf_source_disagreement": sum(
                    1 for row in disagree if row["fcf_source_disagreement"]
                ),
                "fcf_source_evaluated": len(disagree),
                "provenance_missing_episodes": int(
                    (book.get("counts") or {}).get("provenance_missing") or 0
                ),
                "note": (
                    "Cross-source signals only. FCF disagreement is the screen figure "
                    "against the filing figure on library rows that carry both. No "
                    "checked-defect audit exists yet."
                ),
            },
            "differentiation": {
                "scope": len(rows),
                "counts": flag_counts,
                "examples": flag_examples,
            },
        },
        "memo_delivery": memo,
        "targets": targets,
        "history": history,
        "tracking": tracking,
        "improvement": previous.get("improvement") or {},
        "rows": rows,
    }
    if persist:
        path = Path(store_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        write_json(path, payload, compact=False)
    return payload


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 100:.0f}%"


def ops_findings_from_complete_names(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Summary info, a regression warn, and an owner-escalation warn. Never auto-fixable."""
    today = payload.get("today") or {}
    speed = payload.get("speed") or {}
    memo = payload.get("memo_delivery") or {}
    diff = ((payload.get("quality") or {}).get("differentiation") or {}).get("counts") or {}
    gaps = today.get("gap_counts") or {}
    top_gaps = sorted(
        ((name, count) for name, count in gaps.items() if count), key=lambda item: -item[1]
    )[:3]
    newly = today.get("newly_complete")
    dropped = today.get("dropped")
    day_text = (
        f"+{len(newly)} newly complete, -{len(dropped)} dropped since {today.get('prior_date')}"
        if newly is not None and dropped is not None
        else "first day: no day-over-day change yet"
    )
    per_day = speed.get("newly_complete_per_day_7d")
    speed_text = (
        f"7-day: {speed.get('newly_complete_7d')} newly complete, net {speed.get('net_7d')}, "
        f"{per_day}/day over {speed.get('days_measured_7d')} measured day(s)"
        if speed.get("days_measured_7d")
        else "7-day speed: not measured yet"
    )
    accuracy = (payload.get("quality") or {}).get("accuracy") or {}
    active = (payload.get("improvement") or {}).get("active") or {}
    summary = (
        f"{today.get('complete')} of {today.get('scope')} in-scope names complete "
        f"({_pct(today.get('complete_share'))}); {day_text}. {speed_text}. Top gaps: "
        + (", ".join(f"{name}={count}" for name, count in top_gaps) or "none")
        + f". Memo delivery ({memo.get('window_days')}d): {memo.get('memo_not_ready')} "
        f"not ready vs {memo.get('primary_fills')} primary fills. Differentiation: "
        + ", ".join(f"{name}={diff.get(name, 0)}" for name in DIFFERENTIATION_FLAGS)
        + f". Accuracy: screen FCF disagrees with filings on "
        f"{accuracy.get('fcf_source_disagreement')} of {accuracy.get('fcf_source_evaluated')}."
        + (
            f" Improvement task {active.get('task_id')} on {active.get('target_id')} "
            f"(round {active.get('round')})."
            if active.get("task_id")
            else ""
        )
        + " Observe-only; the improvement loop queues engineering in the apply pass. "
        "See docs/data/complete_names.json."
    )
    findings = [
        {
            "severity": "info",
            "category": "research",
            "title": FINDING_TITLE,
            "summary": summary,
            "auto_fixable": False,
        }
    ]

    before = today.get("complete_7d_ago")
    complete = int(today.get("complete") or 0)
    if before and complete < before * (1 - REGRESSION_SHARE):
        findings.append(
            {
                "severity": "warn",
                "category": "research",
                "title": REGRESSION_TITLE,
                "summary": (
                    f"Complete names fell from {before} to {complete} over 7 days. "
                    "Top gaps: "
                    + (", ".join(f"{name}={count}" for name, count in top_gaps) or "none")
                    + ". Check which input store went stale before queuing work."
                ),
                "auto_fixable": False,
            }
        )

    escalated = (payload.get("improvement") or {}).get("escalated") or {}
    if escalated:
        parts = [
            f"{target_id} ({row.get('count')} names after {row.get('rounds')} rounds)"
            for target_id, row in sorted(escalated.items())
        ]
        findings.append(
            {
                "severity": "warn",
                "category": "research",
                "title": ESCALATION_TITLE,
                "summary": (
                    "Engineering rounds did not move these targets: "
                    + "; ".join(parts)
                    + ". The loop has moved on. Owner decides: accept the gap, fund an "
                    "input source, or ask Strategy for a rule change at the version "
                    "review. Clear with `python -m value_investor.complete_names "
                    "--clear-escalation <target>`."
                ),
                "auto_fixable": False,
            }
        )
    return findings


def _task_title(target_id: str, round_no: int) -> str:
    return f"Data pillar: raise complete names - {TARGETS[target_id]['label']} (round {round_no})"


def _examples_for(payload: dict[str, Any], target_id: str) -> list[str]:
    if target_id == "memo_delivery":
        return list((payload.get("memo_delivery") or {}).get("examples") or [])
    if target_id in DIFFERENTIATION_FLAGS:
        return list(
            ((payload.get("quality") or {}).get("differentiation") or {})
            .get("examples", {})
            .get(target_id)
            or []
        )
    return list(((payload.get("today") or {}).get("gap_examples") or {}).get(target_id) or [])


def build_improvement_task(
    payload: dict[str, Any],
    target: dict[str, Any],
    *,
    round_no: int,
    task_id: str,
) -> dict[str, Any]:
    """Engineering task row for one target. Inputs only; never a rule change."""
    from value_investor.engineering_tasks import BLOCKED_PATHS, EngineeringTask

    spec = TARGETS[target["id"]]
    examples = _examples_for(payload, target["id"])
    by_market: dict[str, int] = {}
    for row in payload.get("rows") or []:
        hit = target["id"] in row.get("gaps", []) or target["id"] in row.get(
            "differentiation_flags", []
        )
        if hit:
            by_market[row["market"]] = by_market.get(row["market"], 0) + 1
    summary = (
        f"Data pillar improvement ({spec['kind']}): {spec['label']} on {target['count']} "
        f"names (7 days ago: {target.get('count_7d_ago')}). Existing automation has not "
        f"reduced it. {spec['lever']} Examples: {', '.join(examples[:8]) or 'see evidence'}. "
        f"{NO_RULE_CHANGE}"
    )
    task = EngineeringTask(
        id=task_id,
        area="coverage",
        title=_task_title(target["id"], round_no),
        summary=summary[:900],
        priority="high",
        priority_score=TASK_PRIORITY_SCORE,
        source=TASK_SOURCE,
        evidence={
            "target_id": target["id"],
            "kind": spec["kind"],
            "count": target["count"],
            "count_7d_ago": target.get("count_7d_ago"),
            "round": round_no,
            "examples": examples,
            "by_market": dict(sorted(by_market.items(), key=lambda item: -item[1])),
            "store": str(DEFAULT_STORE_PATH),
            "doc": f"{DOC_PATH}#data-pillar",
            "runbook": RUNBOOK_PATH,
            "as_of": payload.get("as_of"),
        },
        acceptance_criteria=[
            "Identify the root cause for the example names and fix it within allowed_paths",
            "Add a regression test on a constructed fixture that fails before the fix",
            NO_RULE_CHANGE,
            "The report states the expected change in the target count; the scoreboard "
            f"measures it {MEASURE_DAYS} days after the task closes",
            "No edits under blocked_paths",
        ],
        allowed_paths=list(dict.fromkeys(spec["paths"])),
        blocked_paths=list(BLOCKED_PATHS),
    )
    return task.to_dict()


def _next_task_id(rows: list[dict[str, Any]], day: date) -> str:
    stamp = day.strftime("%Y%m%d")
    prefix = f"eng-{stamp}-"
    used = [
        int(str(row.get("id") or "").removeprefix(prefix))
        for row in rows
        if str(row.get("id") or "").startswith(prefix)
        and str(row.get("id") or "").removeprefix(prefix).isdigit()
    ]
    return f"{prefix}{max(used, default=0) + 1:02d}"


def _norm_title(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip().lower())


def draft_complete_names_improvement_task(
    *,
    store_path: Path = DEFAULT_STORE_PATH,
    tasks_path: Path = DEFAULT_TASKS_PATH,
    as_of: date | None = None,
) -> dict[str, Any]:
    """Advance the improvement loop by one step. Writes the store and, when due, the queue.

    Returns ``{"action": ..., ...}``. Actions: ``none``, ``waiting``, ``drafted``,
    ``improved``, ``escalated``, ``cleared_escalation``.
    """
    payload = _read(store_path)
    if not payload:
        return {"action": "none", "reason": "scoreboard store missing"}
    day = as_of or _as_date(payload.get("as_of")) or datetime.now(UTC).date()
    counts = target_counts(
        {
            "gap_counts": (payload.get("today") or {}).get("gap_counts") or {},
            "differentiation": ((payload.get("quality") or {}).get("differentiation") or {}).get(
                "counts"
            )
            or {},
            "memo_not_ready": (payload.get("memo_delivery") or {}).get("memo_not_ready"),
        }
    )
    improvement = dict(payload.get("improvement") or {})
    escalated = dict(improvement.get("escalated") or {})
    log = list(improvement.get("log") or [])
    active = dict(improvement.get("active") or {})
    result: dict[str, Any] = {"action": "none"}

    for target_id, row in list(escalated.items()):
        at = int(row.get("count") or 0)
        if counts.get(target_id, 0) <= at * (1 - IMPROVED_SHARE):
            escalated.pop(target_id)
            log.append(
                {"date": day.isoformat(), "target_id": target_id, "event": "escalation_cleared"}
            )
            result = {"action": "cleared_escalation", "target_id": target_id}

    tasks_payload = _read(tasks_path)
    task_rows = list(tasks_payload.get("tasks") or [])
    next_round: tuple[str, int] | None = None

    if active.get("task_id"):
        task_row = next(
            (row for row in task_rows if str(row.get("id")) == active["task_id"]), None
        ) or next(
            (
                row
                for row in task_rows
                if _norm_title(row.get("title")) == _norm_title(active.get("task_title"))
            ),
            None,
        )
        status = str((task_row or {}).get("status") or ("missing" if task_row is None else "open"))
        if status in _OPEN_STATUSES:
            result = {"action": "waiting", "task_id": active["task_id"], "status": status}
        else:
            active.setdefault("closed_on", day.isoformat())
            active["closed_status"] = status
            closed = _as_date(active["closed_on"]) or day
            target_id = active["target_id"]
            now_count = counts.get(target_id, 0)
            if (day - closed).days < MEASURE_DAYS:
                result = {
                    "action": "waiting",
                    "task_id": active["task_id"],
                    "status": status,
                    "measure_on": (closed + timedelta(days=MEASURE_DAYS)).isoformat(),
                }
            elif now_count <= int(active.get("count_at_draft") or 0) * (1 - IMPROVED_SHARE):
                log.append(
                    {
                        "date": day.isoformat(),
                        "target_id": target_id,
                        "event": "improved",
                        "task_id": active["task_id"],
                        "round": active.get("round"),
                        "count_at_draft": active.get("count_at_draft"),
                        "count_after": now_count,
                    }
                )
                result = {"action": "improved", "target_id": target_id, "count": now_count}
                active = {}
            elif int(active.get("round") or 1) < MAX_ROUNDS:
                log.append(
                    {
                        "date": day.isoformat(),
                        "target_id": target_id,
                        "event": "no_effect",
                        "task_id": active["task_id"],
                        "round": active.get("round"),
                        "count_at_draft": active.get("count_at_draft"),
                        "count_after": now_count,
                    }
                )
                next_round = (target_id, int(active.get("round") or 1) + 1)
                active = {}
            else:
                escalated[target_id] = {
                    "on": day.isoformat(),
                    "rounds": int(active.get("round") or 1),
                    "count": now_count,
                    "last_task_id": active["task_id"],
                }
                log.append(
                    {
                        "date": day.isoformat(),
                        "target_id": target_id,
                        "event": "escalated",
                        "task_id": active["task_id"],
                        "count_after": now_count,
                    }
                )
                result = {"action": "escalated", "target_id": target_id, "count": now_count}
                active = {}

    concluded = result.get("action") in {"improved", "escalated"}
    if not active and not concluded:
        targets = {row["id"]: row for row in payload.get("targets") or []}
        chosen: tuple[dict[str, Any], int] | None = None
        if next_round is not None and next_round[0] in targets:
            chosen = (targets[next_round[0]], next_round[1])
        elif next_round is None:
            for row in payload.get("targets") or []:
                if row["id"] in escalated or not row.get("stalled"):
                    continue
                chosen = (row, 1)
                break
        if chosen is not None:
            target, round_no = chosen
            title_key = _norm_title(_task_title(target["id"], round_no))
            existing = next(
                (row for row in task_rows if _norm_title(row.get("title")) == title_key), None
            )
            if existing is not None:
                task_id = str(existing.get("id"))
            else:
                task_id = _next_task_id(task_rows, day)
                task_rows.append(
                    build_improvement_task(payload, target, round_no=round_no, task_id=task_id)
                )
                task_rows.sort(key=lambda row: -float(row.get("priority_score") or 0.0))
                write_json(
                    Path(tasks_path),
                    {
                        **tasks_payload,
                        "compiled_at": datetime.now(UTC).isoformat(),
                        "task_count": len(task_rows),
                        "tasks": task_rows,
                    },
                    compact=False,
                )
            active = {
                "target_id": target["id"],
                "round": round_no,
                "task_id": task_id,
                "task_title": _task_title(target["id"], round_no),
                "drafted_on": day.isoformat(),
                "count_at_draft": target["count"],
            }
            log.append(
                {
                    "date": day.isoformat(),
                    "target_id": target["id"],
                    "event": "drafted",
                    "task_id": task_id,
                    "round": round_no,
                    "count_at_draft": target["count"],
                }
            )
            result = {
                "action": "drafted",
                "target_id": target["id"],
                "task_id": task_id,
                "round": round_no,
                "reused_existing": existing is not None,
            }

    payload["improvement"] = {
        "active": active or None,
        "escalated": escalated,
        "log": log[-200:],
        "rules": {
            "one_task_at_a_time": True,
            "stall_days": STALL_DAYS,
            "measure_days": MEASURE_DAYS,
            "max_rounds": MAX_ROUNDS,
            "improved_share": IMPROVED_SHARE,
            "min_target_count": MIN_TARGET_COUNT,
        },
    }
    write_json(Path(store_path), payload, compact=False)
    return result


def clear_escalation(target_id: str, *, store_path: Path = DEFAULT_STORE_PATH) -> bool:
    """Owner action: put an escalated target back in the loop."""
    payload = _read(store_path)
    improvement = dict(payload.get("improvement") or {})
    escalated = dict(improvement.get("escalated") or {})
    if target_id not in escalated:
        return False
    escalated.pop(target_id)
    improvement["escalated"] = escalated
    log = list(improvement.get("log") or [])
    log.append(
        {
            "date": datetime.now(UTC).date().isoformat(),
            "target_id": target_id,
            "event": "escalation_cleared_by_owner",
        }
    )
    improvement["log"] = log[-200:]
    payload["improvement"] = improvement
    write_json(Path(store_path), payload, compact=False)
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Data-pillar complete-names scoreboard")
    parser.add_argument("--store", type=Path, default=DEFAULT_STORE_PATH)
    parser.add_argument("--refresh", action="store_true", help="rebuild and persist the store")
    parser.add_argument("--clear-escalation", metavar="TARGET")
    args = parser.parse_args(argv)
    if args.clear_escalation:
        ok = clear_escalation(args.clear_escalation, store_path=args.store)
        print("cleared" if ok else f"{args.clear_escalation} is not escalated")
        return 0 if ok else 1
    payload = run_complete_names(store_path=args.store) if args.refresh else _read(args.store)
    for finding in ops_findings_from_complete_names(payload):
        print(f"[{finding['severity']}] {finding['title']}: {finding['summary']}")
    for target in payload.get("targets") or []:
        print(
            f"  target {target['id']} ({target['kind']}): {target['count']} "
            f"(7d ago {target['count_7d_ago']}, stalled={target['stalled']})"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "DEFAULT_STORE_PATH",
    "ESCALATION_TITLE",
    "FINDING_TITLE",
    "REGRESSION_TITLE",
    "STORE_FAILED_TITLE",
    "TARGETS",
    "build_improvement_task",
    "clear_escalation",
    "draft_complete_names_improvement_task",
    "evaluate_name",
    "memo_delivery",
    "ops_findings_from_complete_names",
    "run_complete_names",
    "target_counts",
]
