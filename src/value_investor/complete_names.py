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

Two machinery variables sit beside the name counts. The ingest schedule is
scored from GitHub Actions run history (runner hours, runs lost, scheduled
starts that drifted) against names made complete, and is an improvement
target like any input gap. The cold store (universe filing archive) is scored
on whether its packs are retained from run to run and on the buy-tier entry
miss rate it exists to lower.

The daily check joins stores that other checks already refresh. It never
fetches, rememos, ingests or edits a gate. The improvement loop
(``draft_complete_names_improvement_task``) runs only in the ops-monitor apply
pass: it queues up to ``IMPROVEMENT_MAX_CONCURRENT_TASKS`` non-overlapping
engineering tasks at a time (owner, 2026-12-21), for targets that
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
DEFAULT_CATALOGUE_INVENTORY_PATH = Path("docs/data/catalogue_decision_input_inventory.json")
CATALOGUE_MARKET = "catalogue"
DEFAULT_DECLINE_PATH = Path("docs/data/operating_decline_gate.json")
DEFAULT_SECTOR_PATH = Path("docs/data/sector_headwind_gate.json")
DEFAULT_STRATEGY_BOOK_PATH = Path("docs/data/strategy_book_observe.json")
DEFAULT_CHARTS_DIR = Path("docs/data/charts")
DEFAULT_CATALOGUE_CHARTS_DIR = Path("docs/data/catalogue_charts")
DEFAULT_TASKS_PATH = Path("docs/data/engineering_tasks.json")
DEFAULT_WORKFLOWS_DIR = Path(".github/workflows")
DEFAULT_ARCHIVE_STATUS_PATH = Path("docs/data/universe_filing_archive_status.json")
DEFAULT_ARCHIVE_RUN_PATH = Path("docs/data/universe_filing_archive_pack_run.json")
DEFAULT_ARCHIVE_MISS_RATE_PATH = Path("docs/data/universe_filing_archive_miss_rate.json")
DEFAULT_ARCHIVE_PERSISTENCE_PATH = Path("docs/data/universe_filing_archive_persistence.json")

INGEST_WORKFLOWS = (
    "ingest-loop.yml",
    "euro-ingest-loop.yml",
    "library-ingest-sprint.yml",
    "library-ingest-sprint-2.yml",
    "library-ingest-maintenance.yml",
    "universe-filing-archive-pack.yml",
)
SCHEDULE_WINDOW_DAYS = 7
INGEST_RUN_FETCH_DAYS = 28
FRESH_EFFICIENCY_BASELINE_DAYS = 28
LATE_START_MINUTES = 60
LOST_CONCLUSIONS = frozenset({"failure", "cancelled", "timed_out", "startup_failure"})
# Cancelled ingest runs superseded by concurrency coalesce or preemptible dispatch
# usually see a successful sibling within one schedule slot.
SUPERSEDE_REPLACEMENT_HOURS = 24


def ingest_run_superseded_by_later_success(
    run: dict[str, Any],
    runs_chronological: list[dict[str, Any]],
    run_index: int,
    *,
    replacement_hours: float = SUPERSEDE_REPLACEMENT_HOURS,
) -> bool:
    """True when a cancelled run was replaced by a later success in the same workflow."""
    if str(run.get("conclusion") or "") != "cancelled":
        return False
    created = _parse_time(run.get("created_at"))
    if created is None:
        return False
    deadline = created + timedelta(hours=replacement_hours)
    for later in runs_chronological[run_index + 1 :]:
        later_created = _parse_time(later.get("created_at"))
        if later_created is None:
            continue
        if later_created > deadline:
            break
        if str(later.get("conclusion") or "") == "success":
            return True
    return False


def ingest_run_counts_as_lost(run: dict[str, Any], workflow_file: str) -> bool:
    """True when a completed run should count toward ingest_schedule ``lost``."""
    conclusion = str(run.get("conclusion") or "")
    if conclusion not in LOST_CONCLUSIONS:
        return False
    if conclusion != "cancelled":
        return True
    from value_investor.workflow_dispatch_coalesce import SERIAL_COALESCE_WORKFLOWS

    if workflow_file not in SERIAL_COALESCE_WORKFLOWS:
        return True
    # Overlapping workflow_dispatch siblings are cancelled before any job starts once
    # a newer dispatch enters the serial concurrency group (PR #1763 coalesce stops
    # new ones; historical runs still appear as cancelled).
    return str(run.get("event") or "") != "workflow_dispatch"


COLD_STORE_WINDOW_DAYS = 28
COLD_STORE_KEEP_DAYS = 120
COLD_STORE_MIN_APPLY_RUNS = 2
COLD_STORE_REWRITE_SHARE = 0.5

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
IMPROVEMENT_MAX_CONCURRENT_TASKS = 2
IMPROVED_SHARE = 0.25
REGRESSION_SHARE = 0.05
TASK_PRIORITY_SCORE = 60.0
TASK_SOURCE = "complete_names"

FINDING_TITLE = "Data pillar complete names"
REGRESSION_TITLE = "Data pillar complete names falling"
ESCALATION_TITLE = "Data pillar improvement target needs owner decision"
STORE_FAILED_TITLE = "Data pillar complete names scoreboard failed"
COLD_STORE_TITLE = "Data pillar cold store not retaining packs"
RUNNER_HOURS_PER_COMPLETE_NAME_TITLE = "Data pillar runner hours per complete name"
RUNNER_HOURS_FRESH_EFFICIENCY_TREND_TITLE = "Data pillar fresh ingest efficiency trend"
ARCHIVE_INGEST_WORKFLOW = "universe-filing-archive-pack.yml"
MIN_RUNNER_HOURS_EFFICIENCY_DENOMINATOR = 5
MIN_FRESH_COMPLETES_28D = 10
RUNNER_HOURS_PER_FRESH_WARN = 15.0
RUNNER_HOURS_PER_FRESH_WARN_RISE = 0.25
FRESH_EFFICIENCY_REGRESSION_VS_BASELINE = 0.25
FRESH_EFFICIENCY_SUSTAINED_REGRESSION_DAYS = 3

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
    "ingest_schedule": {
        "kind": "capacity",
        "label": "ingest runs lost or started late",
        "lever": (
            f"Ingest workflow runs in the last {SCHEDULE_WINDOW_DAYS} days that failed, "
            "were cancelled or timed out, or whose scheduled start landed more than "
            f"{LATE_START_MINUTES} minutes after its cron slot. Refine the schedule: "
            "stagger slots that collide, move a lane whose GitHub schedule drifts onto "
            "the external cron path, gate or drop a GitHub backup that fires hours "
            "after its external primary already ran, merge slots that find nothing to "
            "do, or resize slot timeouts. When fresh runner-hours per first-time complete "
            f"regresses ≥{int(FRESH_EFFICIENCY_REGRESSION_VS_BASELINE * 100)}% above its "
            f"{FRESH_EFFICIENCY_BASELINE_DAYS}d baseline for "
            f"{FRESH_EFFICIENCY_SUSTAINED_REGRESSION_DAYS} consecutive days, the improvement "
            "loop picks this schedule lever (timing only). Keep the owner's P2 cascade order, "
            "FTSE-volume maintenance "
            "for every admitted slice, the cold-store quiet window and single archive "
            "run, and no fourth equal sprint stream. Re-import cron-job.org once after "
            "merge and respect its 429 cool-off. Report fresh runner hours per complete "
            "name before and after."
        ),
        "paths": [
            *(f".github/workflows/{name}" for name in INGEST_WORKFLOWS),
            ".github/workflows/import-ingest-crons.yml",
            "scripts/import_cron_jobs.py",
            "src/value_investor/euro_ingest_cron_sync.py",
            "src/value_investor/library_ingest_scheduler.py",
            "src/value_investor/library_ingest_budget.py",
            "tests/test_import_cron_jobs.py",
            "tests/test_library_ingest_scheduler.py",
            "tests/test_library_ingest_budget.py",
            "docs/ops/orchestrator-cron.md",
        ],
    },
}
_KIND_ORDER = {"completeness": 0, "memo_delivery": 1, "capacity": 2, "differentiation": 3}
_COUNT_UNAVAILABLE_TARGETS = frozenset({"ingest_schedule"})
_OPEN_STATUSES = frozenset({"open", "pr_open", "running", "in_progress", "queued"})
P1_TIER_HOLDING = 0
P1_TIER_SIGNAL_DAY = 1
P1_TIER_FEEDER_REST = 2
GAP_CLOSURE_TASK_SOURCES = frozenset({"ingest_gap_closure", "ingest_trial"})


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


def _signal_day_keys(book: dict[str, Any], *, as_of: date) -> set[str]:
    """Names touched by the signal-day memo job in the trailing memo-delivery window."""
    start = as_of - timedelta(days=MEMO_WINDOW_DAYS)
    out: set[str] = set()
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
            out.add(_key(market, ticker))
    return out


def _p1_tier_key(
    key: str,
    *,
    open_positions: set[tuple[str, str]],
    signal_day_keys: set[str],
) -> int:
    market, _, ticker = key.partition(":")
    if (market, ticker) in open_positions:
        return P1_TIER_HOLDING
    if key in signal_day_keys:
        return P1_TIER_SIGNAL_DAY
    return P1_TIER_FEEDER_REST


def _gap_min_p1_tier_from_rows(rows: list[dict[str, Any]]) -> dict[str, int]:
    """Best (lowest) P1 tier among names carrying each input gap or quality flag."""
    tiers = {
        name: P1_TIER_FEEDER_REST for name in (*INPUTS, *DIFFERENTIATION_FLAGS, "ingest_schedule")
    }
    tiers["memo_delivery"] = P1_TIER_SIGNAL_DAY
    for row in rows:
        tier = int(row.get("p1_tier") or P1_TIER_FEEDER_REST)
        for gap in row.get("gaps") or []:
            tiers[str(gap)] = min(tiers.get(str(gap), P1_TIER_FEEDER_REST), tier)
        for flag in row.get("differentiation_flags") or []:
            tiers[str(flag)] = min(tiers.get(str(flag), P1_TIER_FEEDER_REST), tier)
    return tiers


def market_net_complete_7d(
    history: list[dict[str, Any]],
    market: str,
    *,
    as_of: date,
) -> int | None:
    """Net change in complete names for one market over the trailing 7 days (history)."""
    week_start = as_of - timedelta(days=6)
    points: list[tuple[date, int]] = []
    for entry in history:
        entry_day = _as_date(entry.get("date"))
        if entry_day is None or entry_day < week_start or entry_day > as_of:
            continue
        block = (entry.get("by_market") or {}).get(market)
        if not isinstance(block, dict):
            continue
        points.append((entry_day, int(block.get("complete") or 0)))
    if len(points) < 2:
        return None
    points.sort(key=lambda item: item[0])
    return points[-1][1] - points[0][1]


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


def _parse_time(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _cron_field(field: str, low: int, high: int) -> set[int]:
    values: set[int] = set()
    for part in field.split(","):
        step = 1
        if "/" in part:
            part, step_text = part.split("/", 1)
            step = int(step_text)
        if part == "*":
            start, stop = low, high
        elif "-" in part:
            start_text, stop_text = part.split("-", 1)
            start, stop = int(start_text), int(stop_text)
        else:
            start = stop = int(part)
        values.update(range(start, stop + 1, step))
    return values


def workflow_crons(workflow: str, *, workflows_dir: Path = DEFAULT_WORKFLOWS_DIR) -> list[str]:
    """``schedule`` cron expressions declared in a workflow file."""
    path = Path(workflows_dir) / workflow
    if not path.exists():
        return []
    return re.findall(r"cron:\s*[\"']([^\"']+)[\"']", path.read_text(encoding="utf-8"))


def _last_cron_slot(crons: list[str], moment: datetime) -> datetime | None:
    """Latest slot at or before ``moment`` for plain ``M H * * DOW`` crons (UTC)."""
    best: datetime | None = None
    for expr in crons:
        fields = expr.split()
        if len(fields) != 5 or fields[2] != "*" or fields[3] != "*":
            continue
        try:
            minutes = _cron_field(fields[0], 0, 59)
            hours = _cron_field(fields[1], 0, 23)
            dows = {value % 7 for value in _cron_field(fields[4], 0, 7)}
        except ValueError:
            continue
        for back in range(8):
            day = (moment - timedelta(days=back)).date()
            if (day.weekday() + 1) % 7 not in dows:
                continue
            for hour in sorted(hours, reverse=True):
                for minute in sorted(minutes, reverse=True):
                    slot = datetime(day.year, day.month, day.day, hour, minute, tzinfo=UTC)
                    if slot <= moment and (best is None or slot > best):
                        best = slot
            if best is not None and best.date() == day:
                break
    return best


def ingest_schedule_stats(
    runs_by_workflow: dict[str, list[dict[str, Any]]] | None,
    *,
    crons_by_workflow: dict[str, list[str]],
    now: datetime,
) -> dict[str, Any]:
    """Runner hours, lost runs and late scheduled starts per ingest workflow."""
    if runs_by_workflow is None:
        return {
            "available": False,
            "reason": "GitHub Actions run history not fetched (no token, or a local run)",
            "window_days": SCHEDULE_WINDOW_DAYS,
        }
    start_7 = now - timedelta(days=SCHEDULE_WINDOW_DAYS)
    start_28 = now - timedelta(days=INGEST_RUN_FETCH_DAYS)

    def _run_created(run: dict[str, Any]) -> datetime:
        return _parse_time(run.get("created_at")) or datetime.min.replace(tzinfo=UTC)

    from value_investor.library_ingest_dispatch import (
        euro_sprint_cron_slots_promised,
        load_euro_ingest_dispatch,
    )

    euro_dispatch = load_euro_ingest_dispatch()
    by_workflow: dict[str, dict[str, Any]] = {}
    examples: list[str] = []
    for workflow in INGEST_WORKFLOWS:
        runs_28 = [
            run for run in runs_by_workflow.get(workflow) or [] if _run_created(run) >= start_28
        ]
        runs = [run for run in runs_28 if _run_created(run) >= start_7]
        minutes_28 = 0.0
        for run in runs_28:
            started = _parse_time(run.get("run_started_at") or run.get("created_at"))
            ended = _parse_time(run.get("updated_at"))
            if run.get("status") == "completed" and started and ended and ended >= started:
                minutes_28 += (ended - started).total_seconds() / 60
        crons = crons_by_workflow.get(workflow) or []
        minutes = 0.0
        lost = 0
        superseded = 0
        late = 0
        lateness: list[float] = []
        runs_chrono = sorted(runs, key=_run_created)
        for idx, run in enumerate(runs_chrono):
            started = _parse_time(run.get("run_started_at") or run.get("created_at"))
            ended = _parse_time(run.get("updated_at"))
            if run.get("status") == "completed" and started and ended and ended >= started:
                minutes += (ended - started).total_seconds() / 60
            conclusion = str(run.get("conclusion") or "")
            if conclusion == "cancelled" and not ingest_run_counts_as_lost(run, workflow):
                superseded += 1
            elif ingest_run_counts_as_lost(run, workflow):
                if ingest_run_superseded_by_later_success(run, runs_chrono, idx):
                    superseded += 1
                else:
                    lost += 1
            created = _parse_time(run.get("created_at"))
            if run.get("event") == "schedule" and created is not None:
                if workflow == "euro-ingest-loop.yml" and not euro_sprint_cron_slots_promised(
                    euro_dispatch
                ):
                    continue
                slot = _last_cron_slot(crons, created)
                if slot is not None:
                    delay = (created - slot).total_seconds() / 60
                    lateness.append(delay)
                    if delay > LATE_START_MINUTES:
                        late += 1
        by_workflow[workflow] = {
            "runs": len(runs),
            "runner_hours": round(minutes / 60, 1),
            "runner_hours_28d": round(minutes_28 / 60, 1),
            "lost": lost,
            "superseded_cancellations": superseded,
            "late_scheduled_starts": late,
            "scheduled_runs": len(lateness),
            "median_schedule_delay_minutes": (
                round(statistics.median(lateness)) if lateness else None
            ),
            "fetch_error": (runs_by_workflow.get("_errors") or {}).get(workflow),
        }
        if lost or late:
            examples.append(f"{workflow}: {lost} lost, {late} late of {len(runs)} runs")
    return {
        "available": True,
        "window_days": SCHEDULE_WINDOW_DAYS,
        "late_start_minutes": LATE_START_MINUTES,
        "runs_7d": sum(row["runs"] for row in by_workflow.values()),
        "runner_hours_7d": round(sum(row["runner_hours"] for row in by_workflow.values()), 1),
        "runner_hours_28d": round(sum(row["runner_hours_28d"] for row in by_workflow.values()), 1),
        "lost_7d": sum(row["lost"] for row in by_workflow.values()),
        "late_scheduled_starts_7d": sum(
            row["late_scheduled_starts"] for row in by_workflow.values()
        ),
        "issues_7d": sum(
            row["lost"] + row["late_scheduled_starts"] for row in by_workflow.values()
        ),
        "by_workflow": by_workflow,
        "examples": examples,
    }


def fetch_ingest_workflow_runs(*, now: datetime | None = None) -> dict[str, Any] | None:
    """Recent runs per ingest workflow from the GitHub API, or None without credentials."""
    from value_investor.ops_monitor import _github_repo, _github_token, github_api_get

    repo = _github_repo()
    token = _github_token()
    if not repo or not token:
        return None
    since = ((now or datetime.now(UTC)) - timedelta(days=INGEST_RUN_FETCH_DAYS)).date()
    out: dict[str, Any] = {"_errors": {}}
    for workflow in INGEST_WORKFLOWS:
        runs: list[dict[str, Any]] = []
        try:
            for page in (1, 2, 3):
                payload = github_api_get(
                    f"/repos/{repo}/actions/workflows/{workflow}/runs"
                    f"?per_page=100&page={page}&created=%3E%3D{since.isoformat()}",
                    token=token,
                )
                batch = list((payload or {}).get("workflow_runs") or [])
                runs.extend(batch)
                if len(batch) < 100:
                    break
        except Exception as exc:  # noqa: BLE001 - one workflow must not sink the rest
            out["_errors"][workflow] = str(exc)[:200]
        out[workflow] = runs
    return out


def _persistence_summary(record: dict[str, Any]) -> dict[str, Any]:
    """Last restore/persist outcome from the archive workflow's status file."""
    if not record:
        return {"recorded": False, "ok": None, "error": None}
    restore = record.get("restore") or {}
    persist = record.get("persist") or {}
    steps = [step for step in (restore, persist) if step]
    failed = [step for step in steps if not step.get("ok")]
    return {
        "recorded": True,
        "backend": record.get("backend"),
        "updated_at": record.get("updated_at"),
        "configured": all(step.get("configured", True) for step in steps),
        "restored_indexes": restore.get("files"),
        "uploaded_files": persist.get("files"),
        "ok": not failed,
        "error": (failed[0].get("error") if failed else None),
    }


def cold_store_stats(
    *,
    status: dict[str, Any],
    last_run: dict[str, Any],
    miss_rate: dict[str, Any],
    ledger: dict[str, Any],
    as_of: date,
    persistence: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Cold-store retention and miss rate. Returns (section, updated ledger).

    Every apply run's written (ISO-week unit, ticker) pairs go into the ledger.
    A pair written again by a later run means the earlier pack was not kept.
    """
    keys = {
        key: seen
        for key, seen in (ledger.get("keys") or {}).items()
        if (_as_date(seen) or date.min) >= as_of - timedelta(days=COLD_STORE_KEEP_DAYS)
    }
    runs = [
        row
        for row in ledger.get("runs") or []
        if (_as_date(row.get("date")) or date.min) >= as_of - timedelta(days=COLD_STORE_KEEP_DAYS)
    ]
    run_id = str(last_run.get("run_id") or "")
    applied = (
        bool(run_id)
        and not last_run.get("dry_run")
        and int(last_run.get("units_completed") or 0) > 0
    )
    if applied and run_id not in {row.get("run_id") for row in runs}:
        written = {
            f"{unit.get('unit_id')}|{ticker}"
            for unit in last_run.get("unit_results") or []
            if isinstance(unit, dict) and unit.get("status") == "completed"
            for ticker in unit.get("tickers") or []
        }
        rewrites = written & set(keys)
        run_day = _as_date(last_run.get("generated_at")) or as_of
        for key in written - rewrites:
            keys[key] = run_day.isoformat()
        runs.append(
            {
                "run_id": run_id,
                "date": run_day.isoformat(),
                "writes": len(written),
                "rewrites": len(rewrites),
                "compared": bool(runs),
                "objects_written": int(last_run.get("objects_written") or 0),
            }
        )
    window = [
        row
        for row in runs
        if (_as_date(row.get("date")) or date.min) >= as_of - timedelta(days=COLD_STORE_WINDOW_DAYS)
    ]
    compared = [row for row in window if row.get("compared") and row.get("writes")]
    writes = sum(int(row.get("writes") or 0) for row in compared)
    rewrites_total = sum(int(row.get("rewrites") or 0) for row in compared)
    share = round(rewrites_total / writes, 4) if writes else None
    retained: bool | None = None
    if len(window) >= COLD_STORE_MIN_APPLY_RUNS and share is not None:
        retained = share < COLD_STORE_REWRITE_SHARE
    summary = miss_rate.get("summary") or {}
    ladder = status.get("stage_ladder") or {}
    section = {
        "available": bool(status or last_run or persistence),
        "runbook": "docs/ops/universe-filing-archive-pack.md",
        "last_run": {
            "at": last_run.get("generated_at"),
            "outcome": last_run.get("outcome"),
            "objects_written": last_run.get("objects_written"),
            "stage": ladder.get("current_stage", last_run.get("stage")),
            "max_units": last_run.get("max_units"),
        },
        "apply_runs_28d": len(window),
        "pairs_written_28d": sum(int(row.get("writes") or 0) for row in window),
        "pairs_compared_28d": writes,
        "pairs_rewritten_28d": rewrites_total,
        "rewrite_share_28d": share,
        "distinct_pairs_seen": len(keys),
        "retained": retained,
        "entry_miss_rate": summary.get("miss_rate"),
        "entry_miss_count": summary.get("enter_body_miss_count"),
        "entry_cohort": summary.get("cohort_count"),
        "persistence": _persistence_summary(persistence or {}),
        "note": (
            "A (week, ticker) pair written again by a later run was not kept between "
            "runs. Only the last pack run before each ops-monitor run is seen."
        ),
    }
    return section, {"keys": keys, "runs": runs[-200:]}


def _history_entry_on_or_before(history: list[dict[str, Any]], day: date) -> dict[str, Any] | None:
    best: dict[str, Any] | None = None
    for entry in history:
        entry_day = _as_date(entry.get("date"))
        if entry_day is None or entry_day > day:
            continue
        if best is None or entry_day > (_as_date(best.get("date")) or date.min):
            best = entry
    return best


def _complete_flat_days(history: list[dict[str, Any]], *, as_of: date, min_days: int) -> int:
    """Consecutive days through ``as_of`` with the same ``complete`` count."""
    by_day = {
        d: int(entry.get("complete") or 0)
        for entry in history
        if (d := _as_date(entry.get("date"))) is not None and d <= as_of
    }
    if not by_day:
        return 0
    latest = by_day.get(as_of)
    if latest is None:
        return 0
    streak = 0
    cursor = as_of
    while cursor in by_day and by_day[cursor] == latest:
        streak += 1
        cursor -= timedelta(days=1)
    return streak if streak >= min_days else 0


def target_counts(entry: dict[str, Any]) -> dict[str, int | None]:
    """Counts per improvement target from one history entry (or today's snapshot).

    ``ingest_schedule`` is None on a day the run history was not fetched.
    """
    out: dict[str, int | None] = {
        name: int((entry.get("gap_counts") or {}).get(name) or 0) for name in INPUTS
    }
    for name in DIFFERENTIATION_FLAGS:
        out[name] = int((entry.get("differentiation") or {}).get(name) or 0)
    out["memo_delivery"] = int(entry.get("memo_not_ready") or 0)
    issues = entry.get("ingest_schedule_issues")
    out["ingest_schedule"] = int(issues) if issues is not None else None
    return out


def _ranked_targets(
    today: dict[str, int | None],
    history: list[dict[str, Any]],
    *,
    as_of: date,
    gap_min_p1_tier: dict[str, int] | None = None,
    efficiency: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    week_ago = _history_entry_on_or_before(history, as_of - timedelta(days=STALL_DAYS))
    before = target_counts(week_ago) if week_ago else None
    complete_flat = _complete_flat_days(history, as_of=as_of, min_days=STALL_DAYS)
    tiers = gap_min_p1_tier or {}
    rows: list[dict[str, Any]] = []
    for target_id, spec in TARGETS.items():
        count = int(today.get(target_id) or 0)
        ingest_efficiency_stalled = (
            target_id == "ingest_schedule"
            and efficiency
            and efficiency.get("sustained_regression")
            and today.get("ingest_schedule") is not None
        )
        if ingest_efficiency_stalled:
            count = max(count, MIN_TARGET_COUNT)
        if count < MIN_TARGET_COUNT:
            continue
        prior = before.get(target_id) if before is not None else None
        p1_tier = int(tiers.get(target_id, P1_TIER_FEEDER_REST))
        if target_id == "memo_delivery":
            p1_tier = P1_TIER_SIGNAL_DAY
        stalled = prior is not None and count >= prior
        if ingest_efficiency_stalled:
            stalled = True
        if (
            not stalled
            and complete_flat >= STALL_DAYS
            and spec["kind"] == "completeness"
            and p1_tier <= P1_TIER_SIGNAL_DAY
        ):
            stalled = True
        rows.append(
            {
                "id": target_id,
                "kind": spec["kind"],
                "label": spec["label"],
                "count": count,
                "count_7d_ago": prior,
                "stalled": stalled,
                "p1_tier": p1_tier,
            }
        )
    rows.sort(
        key=lambda row: (
            row["p1_tier"],
            _KIND_ORDER[row["kind"]],
            -row["count"],
            row["id"],
        )
    )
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

    fresh_complete = [key for key in newly if key not in first_complete]
    repair_complete = [key for key in newly if key in first_complete]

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
            "fresh_complete": fresh_complete,
            "repair_complete": repair_complete,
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
    fresh_7d = 0
    repair_7d = 0
    for entry in week:
        if entry.get("fresh_complete") is not None:
            fresh_7d += int(entry.get("fresh_complete") or 0)
            repair_7d += int(entry.get("repair_complete") or 0)
        elif entry.get("newly_complete") is not None:
            # History before fresh/repair split: treat as fresh first-time completes.
            fresh_7d += int(entry.get("newly_complete") or 0)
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
        "fresh_complete_7d": fresh_7d,
        "repair_complete_7d": repair_7d,
        "dropped_7d": dropped_7d,
        "net_7d": newly_7d - dropped_7d,
        "newly_complete_per_day_7d": round(newly_7d / len(week), 2) if week else None,
        "median_days_to_complete_28d": statistics.median(recent_days) if recent_days else None,
        "completions_with_known_entry_28d": len(recent_days),
    }


def _runner_hours_ratio(
    hours: float,
    count: int,
    *,
    min_denominator: int,
    days_measured: int | None,
) -> float | None:
    if not days_measured or count < min_denominator:
        return None
    return round(hours / count, 1)


def _daily_fresh_repair_totals(
    history: list[dict[str, Any]], *, as_of: date, window_days: int
) -> tuple[int, int, int]:
    """Sum daily fresh/repair completes over ``window_days`` through ``as_of``."""
    start = as_of - timedelta(days=window_days - 1)
    fresh = repair = measured = 0
    for entry in history:
        day = _as_date(entry.get("date"))
        if day is None or day < start or day > as_of:
            continue
        if entry.get("fresh_complete") is None:
            continue
        measured += 1
        fresh += int(entry.get("fresh_complete") or 0)
        repair += int(entry.get("repair_complete") or 0)
    return fresh, repair, measured


def _fresh_efficiency_trend(
    per_fresh_7d: float | None,
    baseline_28d: float | None,
) -> tuple[str | None, bool]:
    """Direction vs the 28d baseline and whether the 7d ratio regressed past threshold."""
    if per_fresh_7d is None or baseline_28d is None or baseline_28d <= 0:
        return None, False
    delta = (per_fresh_7d - baseline_28d) / baseline_28d
    warn = delta >= FRESH_EFFICIENCY_REGRESSION_VS_BASELINE
    if delta <= -FRESH_EFFICIENCY_REGRESSION_VS_BASELINE:
        direction = "improving"
    elif warn:
        direction = "worsening"
    else:
        direction = "flat"
    return direction, warn


def _update_fresh_efficiency_regression_streak(
    tracking: dict[str, Any],
    *,
    as_of: date,
    regression_today: bool,
) -> int:
    """Consecutive days the 7d fresh ratio regressed vs the 28d baseline."""
    last_day = tracking.get("fresh_efficiency_regression_last_day")
    prior_streak = int(tracking.get("fresh_efficiency_regression_streak") or 0)
    if regression_today:
        if last_day == as_of.isoformat():
            streak = prior_streak
        elif last_day == (as_of - timedelta(days=1)).isoformat():
            streak = prior_streak + 1
        else:
            streak = 1
    else:
        streak = 0
    tracking["fresh_efficiency_regression_streak"] = streak
    tracking["fresh_efficiency_regression_last_day"] = (
        as_of.isoformat() if regression_today else None
    )
    return streak


def build_runner_hours_per_complete_name(
    schedule: dict[str, Any],
    speed: dict[str, Any],
    history: list[dict[str, Any]],
    *,
    as_of: date,
) -> dict[str, Any]:
    """Runner hours per fresh first-time complete vs repair completes (7d rolling)."""
    if not schedule.get("available"):
        return {
            "available": False,
            "reason": schedule.get("reason")
            or "GitHub Actions run history not fetched (no token, or a local run)",
            "window_days": SCHEDULE_WINDOW_DAYS,
        }
    rh_total = float(schedule.get("runner_hours_7d") or 0)
    rh_total_28 = float(schedule.get("runner_hours_28d") or rh_total)
    by_wf_raw = schedule.get("by_workflow") or {}
    rh_archive = float((by_wf_raw.get(ARCHIVE_INGEST_WORKFLOW) or {}).get("runner_hours") or 0)
    rh_archive_28 = float(
        (by_wf_raw.get(ARCHIVE_INGEST_WORKFLOW) or {}).get("runner_hours_28d") or rh_archive
    )
    rh_in_scope = round(rh_total - rh_archive, 1)
    rh_in_scope_28 = round(rh_total_28 - rh_archive_28, 1)
    by_workflow: dict[str, Any] = {}
    for wf, row in by_wf_raw.items():
        hours = float(row.get("runner_hours") or 0)
        by_workflow[wf] = {
            **row,
            "runner_hours_share_7d": round(hours / rh_total, 4) if rh_total else None,
        }
    fresh_7d = int(speed.get("fresh_complete_7d") or 0)
    repair_7d = int(speed.get("repair_complete_7d") or 0)
    newly_7d = int(speed.get("newly_complete_7d") or 0)
    days_measured = speed.get("days_measured_7d")
    min_d = MIN_RUNNER_HOURS_EFFICIENCY_DENOMINATOR
    per_fresh = _runner_hours_ratio(
        rh_in_scope, fresh_7d, min_denominator=min_d, days_measured=days_measured
    )
    per_repair = _runner_hours_ratio(
        rh_in_scope, repair_7d, min_denominator=min_d, days_measured=days_measured
    )
    per_all = _runner_hours_ratio(
        rh_total, newly_7d, min_denominator=min_d, days_measured=days_measured
    )
    fresh_28d, repair_28d, days_measured_28d = _daily_fresh_repair_totals(
        history, as_of=as_of, window_days=FRESH_EFFICIENCY_BASELINE_DAYS
    )
    per_fresh_28d = _runner_hours_ratio(
        rh_in_scope_28,
        fresh_28d,
        min_denominator=MIN_FRESH_COMPLETES_28D,
        days_measured=days_measured_28d if days_measured_28d >= 7 else None,
    )
    per_repair_28d = _runner_hours_ratio(
        rh_in_scope_28,
        repair_28d,
        min_denominator=MIN_FRESH_COMPLETES_28D,
        days_measured=days_measured_28d if days_measured_28d >= 7 else None,
    )
    trend_direction, warn_vs_baseline = _fresh_efficiency_trend(per_fresh, per_fresh_28d)
    week_ago = _history_entry_on_or_before(history, as_of - timedelta(days=STALL_DAYS))
    per_fresh_7d_ago = (week_ago or {}).get("runner_hours_per_fresh_complete_7d")
    warn_fresh_high = per_fresh is not None and per_fresh >= RUNNER_HOURS_PER_FRESH_WARN
    warn_fresh_rise = False
    if per_fresh is not None and per_fresh_7d_ago is not None and float(per_fresh_7d_ago) > 0:
        warn_fresh_rise = per_fresh >= float(per_fresh_7d_ago) * (
            1 + RUNNER_HOURS_PER_FRESH_WARN_RISE
        )
    return {
        "available": True,
        "window_days": SCHEDULE_WINDOW_DAYS,
        "baseline_window_days": FRESH_EFFICIENCY_BASELINE_DAYS,
        "min_denominator": min_d,
        "min_fresh_completes_28d": MIN_FRESH_COMPLETES_28D,
        "runner_hours_7d": rh_total,
        "runner_hours_7d_in_scope_ingest": rh_in_scope,
        "runner_hours_28d": rh_total_28,
        "runner_hours_28d_in_scope_ingest": rh_in_scope_28,
        "by_workflow": by_workflow,
        "fresh_complete_7d": fresh_7d,
        "repair_complete_7d": repair_7d,
        "newly_complete_7d": newly_7d,
        "fresh_complete_28d": fresh_28d,
        "repair_complete_28d": repair_28d,
        "days_measured_28d": days_measured_28d,
        "runner_hours_per_fresh_complete_7d": per_fresh,
        "runner_hours_per_repair_complete_7d": per_repair,
        "runner_hours_per_newly_complete_7d": per_all,
        "runner_hours_per_fresh_complete_28d": per_fresh_28d,
        "runner_hours_per_repair_complete_28d": per_repair_28d,
        "runner_hours_per_fresh_complete_7d_ago": per_fresh_7d_ago,
        "trend_vs_28d_baseline": trend_direction,
        "regression_vs_28d_baseline": warn_vs_baseline,
        "sustained_regression": False,
        "warn": warn_fresh_high or warn_fresh_rise,
        "warn_reasons": [
            *(["fresh_ratio_above_threshold"] if warn_fresh_high else []),
            *(["fresh_ratio_rise_7d"] if warn_fresh_rise else []),
        ],
    }


def runner_hours_per_complete_name_finding(efficiency: dict[str, Any]) -> dict[str, Any]:
    """Daily observe finding for runner hours per complete name (never auto-fixable)."""
    if not efficiency.get("available"):
        summary = (
            "Runner hours per complete name: ingest workflow history not available "
            f"({efficiency.get('reason')}). See docs/ops/complete-names-scoreboard.md."
        )
        severity = "info"
    else:
        wf_bits = sorted(
            f"{wf}={row.get('runner_hours')}h"
            for wf, row in (efficiency.get("by_workflow") or {}).items()
        )
        per_fresh = efficiency.get("runner_hours_per_fresh_complete_7d")
        per_repair = efficiency.get("runner_hours_per_repair_complete_7d")
        fresh_n = efficiency.get("fresh_complete_7d")
        repair_n = efficiency.get("repair_complete_7d")
        min_d = int(efficiency.get("min_denominator") or MIN_RUNNER_HOURS_EFFICIENCY_DENOMINATOR)
        fresh_ratio_text = (
            str(per_fresh) if per_fresh is not None else f"n/a (need >={min_d} fresh in 7d)"
        )
        repair_ratio_text = (
            str(per_repair) if per_repair is not None else f"n/a (need >={min_d} repairs in 7d)"
        )
        summary = (
            f"7d in-scope ingest runner hours {efficiency.get('runner_hours_7d_in_scope_ingest')} "
            f"({efficiency.get('runner_hours_7d')} total incl. archive). "
            f"Fresh first-time completes: {fresh_n}; {fresh_ratio_text} h per fresh. "
            f"Repairs (regressed gap closed): {repair_n}; {repair_ratio_text} h per repair. "
            f"By workflow: {', '.join(wf_bits)}. Observe-only. "
            "See docs/ops/complete-names-scoreboard.md#runner-hours-per-complete-name."
        )
        severity = "warn" if efficiency.get("warn") else "info"
    return {
        "severity": severity,
        "category": "research",
        "title": RUNNER_HOURS_PER_COMPLETE_NAME_TITLE,
        "summary": summary,
        "auto_fixable": False,
    }


def runner_hours_fresh_efficiency_trend_finding(efficiency: dict[str, Any]) -> dict[str, Any]:
    """Trend line for fresh-only ingest efficiency vs the 28d baseline (observe-only)."""
    if not efficiency.get("available"):
        summary = (
            "Fresh ingest efficiency trend: ingest workflow history not available "
            f"({efficiency.get('reason')}). See docs/ops/complete-names-scoreboard.md."
        )
        severity = "info"
    else:
        per_7 = efficiency.get("runner_hours_per_fresh_complete_7d")
        per_28 = efficiency.get("runner_hours_per_fresh_complete_28d")
        direction = efficiency.get("trend_vs_28d_baseline") or "not_enough_history"
        min_7 = int(efficiency.get("min_denominator") or MIN_RUNNER_HOURS_EFFICIENCY_DENOMINATOR)
        min_28 = int(efficiency.get("min_fresh_completes_28d") or MIN_FRESH_COMPLETES_28D)
        ratio_7 = str(per_7) if per_7 is not None else f"n/a (need >={min_7} fresh in 7d)"
        ratio_28 = (
            str(per_28)
            if per_28 is not None
            else f"n/a (need >={min_28} fresh in {FRESH_EFFICIENCY_BASELINE_DAYS}d)"
        )
        streak = int(efficiency.get("fresh_efficiency_regression_streak") or 0)
        sustained = efficiency.get("sustained_regression")
        summary = (
            f"7d fresh: {ratio_7} h/name ({efficiency.get('fresh_complete_7d')} completes); "
            f"28d baseline: {ratio_28} h/name ({efficiency.get('fresh_complete_28d')} fresh, "
            f"{efficiency.get('repair_complete_28d')} repairs). "
            f"Direction vs 28d baseline: {direction}. "
            f"Regression streak: {streak} day(s)"
            + (
                f" (sustained ≥{FRESH_EFFICIENCY_SUSTAINED_REGRESSION_DAYS} — improvement loop "
                "may pick the ingest schedule)."
                if sustained
                else "."
            )
            + " Observe-only. "
            "See docs/ops/complete-names-scoreboard.md#runner-hours-per-complete-name."
        )
        severity = "warn" if efficiency.get("regression_vs_28d_baseline") or sustained else "info"
    return {
        "severity": severity,
        "category": "research",
        "title": RUNNER_HOURS_FRESH_EFFICIENCY_TREND_TITLE,
        "summary": summary,
        "auto_fixable": False,
    }


def _catalogue_block(
    inventory: dict[str, Any],
    decline: dict[str, Any],
    sector: dict[str, Any],
    *,
    charts_dir: Path,
    previous: dict[str, Any],
    as_of: date,
) -> dict[str, Any]:
    """Catalogue buy-tier completeness. Not merged into the book's today counts."""
    entries: list[dict[str, Any]] = []
    for row in inventory.get("rows") or []:
        if not isinstance(row, dict):
            continue
        ticker = str(row.get("ticker") or "").strip()
        if not ticker:
            continue
        entries.append(
            {
                "market": CATALOGUE_MARKET,
                "ticker": ticker,
                "bind_row": row,
                "screen_at": row.get("signal_as_of") or row.get("screen_run_at"),
            }
        )
    scored = [
        evaluate_name(
            entry,
            decline_names=decline.get("catalogue_names") or {},
            sector_by_market={CATALOGUE_MARKET: sector.get("catalogue_names") or {}},
            charts_dir=charts_dir,
            as_of=as_of,
        )
        for entry in entries
    ]
    scope_keys = {row["key"] for row in scored}
    complete_keys = {row["key"] for row in scored if row["complete"]}
    gap_counts = {name: 0 for name in INPUTS}
    for row in scored:
        for gap in row["gaps"]:
            gap_counts[gap] += 1
    tracking = _update_tracking(
        previous.get("tracking") or {},
        as_of=as_of,
        scope_keys=scope_keys,
        complete_keys=complete_keys,
    )
    delta = tracking.pop("today_delta")
    has_prior = delta["has_prior_day"]
    newly = delta["newly_complete"] if has_prior else None
    history = [
        entry for entry in previous.get("history") or [] if entry.get("date") != as_of.isoformat()
    ]
    history.append(
        {
            "date": as_of.isoformat(),
            "scope": len(scored),
            "complete": len(complete_keys),
            "newly_complete": len(newly) if newly is not None else None,
            "gap_counts": gap_counts,
        }
    )
    history = [
        entry
        for entry in history
        if (_as_date(entry.get("date")) or date.min) >= as_of - timedelta(days=HISTORY_KEEP_DAYS)
    ]
    history.sort(key=lambda entry: str(entry.get("date")))
    return {
        "scope": len(scored),
        "complete": len(complete_keys),
        "complete_share": round(len(complete_keys) / len(scored), 4) if scored else None,
        "newly_complete": len(newly) if newly is not None else None,
        "newly_complete_names": newly,
        "gap_counts": gap_counts,
        "separate_from_book": True,
        "history": history,
        "tracking": tracking,
        "note": (
            "Trading 212 catalogue buy and strong_buy names that are not set aside. "
            "Not included in today.scope or today.complete."
        ),
    }


def run_complete_names(
    *,
    store_path: Path = DEFAULT_STORE_PATH,
    ftse_inventory_path: Path = DEFAULT_FTSE_INVENTORY_PATH,
    library_inventory_path: Path = DEFAULT_LIBRARY_INVENTORY_PATH,
    catalogue_inventory_path: Path = DEFAULT_CATALOGUE_INVENTORY_PATH,
    decline_path: Path = DEFAULT_DECLINE_PATH,
    sector_path: Path = DEFAULT_SECTOR_PATH,
    strategy_book_path: Path = DEFAULT_STRATEGY_BOOK_PATH,
    charts_dir: Path = DEFAULT_CHARTS_DIR,
    catalogue_charts_dir: Path = DEFAULT_CATALOGUE_CHARTS_DIR,
    workflow_runs: dict[str, Any] | None = None,
    workflows_dir: Path = DEFAULT_WORKFLOWS_DIR,
    archive_status_path: Path = DEFAULT_ARCHIVE_STATUS_PATH,
    archive_run_path: Path = DEFAULT_ARCHIVE_RUN_PATH,
    archive_miss_rate_path: Path = DEFAULT_ARCHIVE_MISS_RATE_PATH,
    archive_persistence_path: Path = DEFAULT_ARCHIVE_PERSISTENCE_PATH,
    as_of: date | None = None,
    now: datetime | None = None,
    persist: bool = True,
) -> dict[str, Any]:
    """Build today's scoreboard, append to history and optionally persist.

    ``workflow_runs`` is GitHub Actions run history per ingest workflow (see
    ``fetch_ingest_workflow_runs``); without it the schedule is marked unavailable.
    """
    now = now or datetime.now(UTC)
    day = as_of or now.date()
    previous = _read(store_path)
    book = _read(strategy_book_path)
    decline = _read(decline_path)
    sector = _read(sector_path)

    entries = _scope_rows(_read(ftse_inventory_path), _read(library_inventory_path), book)
    open_positions = _open_positions(book)
    signal_day_keys = _signal_day_keys(book, as_of=day)
    rows = []
    for entry in entries:
        scored = evaluate_name(
            entry,
            decline_names=decline.get("names") or {},
            sector_by_market=sector.get("names_by_market") or {},
            charts_dir=charts_dir,
            as_of=day,
        )
        scored["p1_tier"] = _p1_tier_key(
            scored["key"],
            open_positions=open_positions,
            signal_day_keys=signal_day_keys,
        )
        rows.append(scored)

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

    schedule = ingest_schedule_stats(
        workflow_runs,
        crons_by_workflow={
            name: workflow_crons(name, workflows_dir=workflows_dir) for name in INGEST_WORKFLOWS
        },
        now=now,
    )
    cold_store, cold_ledger = cold_store_stats(
        status=_read(archive_status_path),
        last_run=_read(archive_run_path),
        miss_rate=_read(archive_miss_rate_path),
        ledger=(previous.get("tracking") or {}).get("cold_store") or {},
        as_of=day,
        persistence=_read(archive_persistence_path),
    )
    tracking["cold_store"] = cold_ledger

    history = [
        entry for entry in previous.get("history") or [] if entry.get("date") != day.isoformat()
    ]
    existing_today = next(
        (entry for entry in previous.get("history") or [] if entry.get("date") == day.isoformat()),
        None,
    )
    # Same-day rerun with unchanged complete count: keep recorded speed counts (ops-monitor
    # can run twice daily; recomparing prior_day would double-count day-over-day deltas).
    if (
        existing_today
        and int(existing_today.get("complete") or 0) == len(complete_keys)
        and existing_today.get("newly_complete") is not None
        and has_prior
    ):
        newly_count = int(existing_today.get("newly_complete") or 0)
        fresh_count = existing_today.get("fresh_complete")
        repair_count = existing_today.get("repair_complete")
        dropped_count = int(existing_today.get("dropped") or 0)
    else:
        newly_count = len(delta["newly_complete"]) if has_prior else None
        fresh_count = len(delta["fresh_complete"]) if has_prior else None
        repair_count = len(delta["repair_complete"]) if has_prior else None
        dropped_count = len(delta["dropped"]) if has_prior else None

    snapshot = {
        "date": day.isoformat(),
        "scope": len(rows),
        "complete": len(complete_keys),
        "newly_complete": newly_count,
        "fresh_complete": fresh_count,
        "repair_complete": repair_count,
        "dropped": dropped_count,
        "gap_counts": gap_counts,
        "differentiation": flag_counts,
        "memo_not_ready": memo["memo_not_ready"],
        "ingest_schedule_issues": schedule.get("issues_7d"),
        "ingest_runner_hours_7d": schedule.get("runner_hours_7d"),
        "by_market": dict(by_market),
    }
    history.append(snapshot)
    history = [
        entry
        for entry in history
        if (_as_date(entry.get("date")) or date.min) >= day - timedelta(days=HISTORY_KEEP_DAYS)
    ]
    history.sort(key=lambda entry: str(entry.get("date")))

    week_ago = _history_entry_on_or_before(history, day - timedelta(days=STALL_DAYS))
    gap_min_p1_tier = _gap_min_p1_tier_from_rows(rows)
    speed = _speed(history, tracking["completions"], as_of=day)
    efficiency = build_runner_hours_per_complete_name(schedule, speed, history, as_of=day)
    regression_streak = _update_fresh_efficiency_regression_streak(
        tracking,
        as_of=day,
        regression_today=bool(efficiency.get("regression_vs_28d_baseline")),
    )
    efficiency["fresh_efficiency_regression_streak"] = regression_streak
    efficiency["sustained_regression"] = (
        regression_streak >= FRESH_EFFICIENCY_SUSTAINED_REGRESSION_DAYS
    )
    targets = _ranked_targets(
        target_counts(snapshot),
        history,
        as_of=day,
        gap_min_p1_tier=gap_min_p1_tier,
        efficiency=efficiency,
    )
    if schedule.get("available"):
        schedule["newly_complete_7d"] = efficiency.get("newly_complete_7d")
        schedule["runner_hours_per_newly_complete_7d"] = efficiency.get(
            "runner_hours_per_newly_complete_7d"
        )
    if history:
        history[-1].update(
            {
                "ingest_runner_hours_7d_in_scope": efficiency.get(
                    "runner_hours_7d_in_scope_ingest"
                ),
                "runner_hours_per_fresh_complete_7d": efficiency.get(
                    "runner_hours_per_fresh_complete_7d"
                ),
                "runner_hours_per_repair_complete_7d": efficiency.get(
                    "runner_hours_per_repair_complete_7d"
                ),
                "runner_hours_per_newly_complete_7d": efficiency.get(
                    "runner_hours_per_newly_complete_7d"
                ),
                "fresh_complete_7d": efficiency.get("fresh_complete_7d"),
                "repair_complete_7d": efficiency.get("repair_complete_7d"),
                "fresh_complete_28d": efficiency.get("fresh_complete_28d"),
                "repair_complete_28d": efficiency.get("repair_complete_28d"),
                "runner_hours_per_fresh_complete_28d": efficiency.get(
                    "runner_hours_per_fresh_complete_28d"
                ),
                "runner_hours_per_repair_complete_28d": efficiency.get(
                    "runner_hours_per_repair_complete_28d"
                ),
            }
        )

    catalogue = _catalogue_block(
        _read(catalogue_inventory_path),
        decline,
        sector,
        charts_dir=catalogue_charts_dir,
        previous=previous.get("catalogue") or {},
        as_of=day,
    )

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
        "speed": speed,
        "runner_hours_per_complete_name": efficiency,
        "ingest_schedule": schedule,
        "cold_store": cold_store,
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
        "catalogue": catalogue,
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


def _schedule_text(schedule: dict[str, Any]) -> str:
    if not schedule.get("available"):
        return "Ingest schedule: run history not fetched."
    per_name = schedule.get("runner_hours_per_newly_complete_7d")
    return (
        f"Ingest schedule (7d): {schedule.get('runs_7d')} runs, "
        f"{schedule.get('runner_hours_7d')} runner hours, {schedule.get('lost_7d')} lost, "
        f"{schedule.get('late_scheduled_starts_7d')} scheduled starts over "
        f"{schedule.get('late_start_minutes')} min late"
        + (f", {per_name} runner hours per newly complete name." if per_name else ".")
    )


def _cold_store_text(cold: dict[str, Any]) -> str:
    if not cold.get("available"):
        return "Cold store: no archive status."
    last = cold.get("last_run") or {}
    retained = {True: "yes", False: "no"}.get(cold.get("retained"), "not measured yet")
    miss = cold.get("entry_miss_rate")
    persistence = cold.get("persistence") or {}
    if not persistence.get("recorded"):
        stored = "no S3 record yet"
    elif persistence.get("ok"):
        stored = (
            f"S3 ok ({persistence.get('restored_indexes')} indexes restored, "
            f"{persistence.get('uploaded_files') or 0} files uploaded)"
        )
    else:
        stored = f"S3 failed ({persistence.get('error')})"
    return (
        f"Cold store: last run {last.get('outcome')} at stage {last.get('stage')}, "
        f"{cold.get('apply_runs_28d')} apply runs seen in 28d, packs retained: {retained}, "
        f"{stored}, buy-tier entry miss rate {_pct(miss) if miss is not None else 'n/a'}."
    )


def _catalogue_finding_text(catalogue: dict[str, Any]) -> str:
    """One sentence on the separate catalogue line. It is not the book's scope."""
    scope = int(catalogue.get("scope") or 0)
    if scope <= 0:
        return " Catalogue buy-tier line: no in-scope names (separate from the book)."
    gaps = catalogue.get("gap_counts") or {}
    top = sorted(
        ((name, count) for name, count in gaps.items() if count),
        key=lambda item: -item[1],
    )[:3]
    newly = catalogue.get("newly_complete")
    newly_text = "first day" if newly is None else f"{newly} newly complete"
    gap_text = ", ".join(f"{name}={count}" for name, count in top) or "none"
    return (
        f" Catalogue buy-tier, separate from the book: {catalogue.get('complete')} of "
        f"{scope} complete ({_pct(catalogue.get('complete_share'))}); {newly_text}. "
        f"Gaps: {gap_text}."
    )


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
    active_slots = normalize_improvement_active((payload.get("improvement") or {}).get("active"))
    active_text = ""
    if active_slots:
        parts = [
            f"{slot.get('task_id')} on {slot.get('target_id')} (round {slot.get('round')})"
            for slot in active_slots
        ]
        active_text = f" Improvement task(s): {'; '.join(parts)}."
    summary = (
        f"{today.get('complete')} of {today.get('scope')} in-scope names complete "
        f"({_pct(today.get('complete_share'))}); {day_text}. {speed_text}. Top gaps: "
        + (", ".join(f"{name}={count}" for name, count in top_gaps) or "none")
        + f". Memo delivery ({memo.get('window_days')}d): {memo.get('memo_not_ready')} "
        f"not ready vs {memo.get('primary_fills')} primary fills. Differentiation: "
        + ", ".join(f"{name}={diff.get(name, 0)}" for name in DIFFERENTIATION_FLAGS)
        + f". Accuracy: screen FCF disagrees with filings on "
        f"{accuracy.get('fcf_source_disagreement')} of {accuracy.get('fcf_source_evaluated')}."
        + f" {_schedule_text(payload.get('ingest_schedule') or {})}"
        + f" {_cold_store_text(payload.get('cold_store') or {})}"
        + active_text
        + _catalogue_finding_text(payload.get("catalogue") or {})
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

    cold = payload.get("cold_store") or {}
    persistence = cold.get("persistence") or {}
    if persistence.get("recorded") and not persistence.get("ok"):
        findings.append(
            {
                "severity": "warn",
                "category": "research",
                "title": COLD_STORE_TITLE,
                "summary": (
                    "The archive's S3 restore or upload failed on its last run "
                    f"({persistence.get('error')}), so packs written that night may be lost. "
                    "Check BACKUP_S3_URI and the AWS_* secrets on the universe filing "
                    "archive pack workflow. See docs/ops/universe-filing-archive-pack.md."
                ),
                "auto_fixable": False,
            }
        )
    elif cold.get("retained") is False:
        findings.append(
            {
                "severity": "warn",
                "category": "research",
                "title": COLD_STORE_TITLE,
                "summary": (
                    f"{cold.get('pairs_rewritten_28d')} of {cold.get('pairs_compared_28d')} "
                    "(ISO week, ticker) packs written by recent archive runs had already "
                    f"been written by an earlier run ({cold.get('apply_runs_28d')} apply runs "
                    "in 28 days), so packs are not kept between runs and the cold store is "
                    "not accumulating. Check that the workflow's S3 restore step runs before "
                    "the pack step and restores pack indexes. See "
                    "docs/ops/universe-filing-archive-pack.md."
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
    efficiency_block = payload.get("runner_hours_per_complete_name") or {}
    findings.append(runner_hours_per_complete_name_finding(efficiency_block))
    findings.append(runner_hours_fresh_efficiency_trend_finding(efficiency_block))
    return findings


def _task_title(target_id: str, round_no: int) -> str:
    return f"Data pillar: raise complete names - {TARGETS[target_id]['label']} (round {round_no})"


def _examples_for(payload: dict[str, Any], target_id: str) -> list[str]:
    if target_id == "memo_delivery":
        return list((payload.get("memo_delivery") or {}).get("examples") or [])
    if target_id == "ingest_schedule":
        return list((payload.get("ingest_schedule") or {}).get("examples") or [])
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
    unit = "names"
    if target["id"] == "ingest_schedule":
        unit = "runs"
        by_market = {
            workflow: int(row.get("lost") or 0) + int(row.get("late_scheduled_starts") or 0)
            for workflow, row in (
                (payload.get("ingest_schedule") or {}).get("by_workflow") or {}
            ).items()
            if row.get("lost") or row.get("late_scheduled_starts")
        }
    summary = (
        f"Data pillar improvement ({spec['kind']}): {spec['label']} on {target['count']} "
        f"{unit} (7 days ago: {target.get('count_7d_ago')}). Existing automation has not "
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
            "ingest_schedule": {
                key: (payload.get("ingest_schedule") or {}).get(key)
                for key in (
                    "runs_7d",
                    "runner_hours_7d",
                    "lost_7d",
                    "late_scheduled_starts_7d",
                    "runner_hours_per_newly_complete_7d",
                )
            },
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


def target_allowed_paths(target_id: str) -> set[str]:
    return set(TARGETS.get(target_id, {}).get("paths") or [])


def improvement_targets_overlap(target_a: str, target_b: str) -> bool:
    """True when engineering allowlists for two targets share a path."""
    if target_a == target_b:
        return True
    return bool(target_allowed_paths(target_a) & target_allowed_paths(target_b))


def normalize_improvement_active(active: Any) -> list[dict[str, Any]]:
    """Legacy single-slot ``active`` dicts become a one-element list."""
    if not active:
        return []
    if isinstance(active, list):
        return [dict(row) for row in active if isinstance(row, dict) and row.get("task_id")]
    if isinstance(active, dict) and active.get("task_id"):
        return [dict(active)]
    return []


def _active_target_ids(active_slots: list[dict[str, Any]]) -> set[str]:
    return {str(row["target_id"]) for row in active_slots if row.get("target_id")}


def _can_draft_target(
    target_id: str,
    *,
    active_slots: list[dict[str, Any]],
    escalated: dict[str, Any],
    task_rows: list[dict[str, Any]],
) -> bool:
    if target_id in escalated or target_id in _active_target_ids(active_slots):
        return False
    return not any(
        improvement_targets_overlap(target_id, str(row.get("target_id") or ""))
        for row in active_slots
        if row.get("target_id") and _slot_in_flight(row, task_rows)
    )


def _slot_task_title(active: dict[str, Any]) -> str:
    return _norm_title(active.get("task_title"))


def _task_row_belongs_to_slot(active: dict[str, Any], task_row: dict[str, Any] | None) -> bool:
    if task_row is None:
        return False
    if str(task_row.get("source") or "") == TASK_SOURCE:
        return _norm_title(task_row.get("title")) == _slot_task_title(active)
    return _norm_title(task_row.get("title")) == _slot_task_title(active)


def _task_row_for_slot(
    active: dict[str, Any], task_rows: list[dict[str, Any]]
) -> dict[str, Any] | None:
    title = _slot_task_title(active)
    task_id = str(active.get("task_id") or "")
    by_id = next((row for row in task_rows if str(row.get("id")) == task_id), None)
    if by_id is not None and _task_row_belongs_to_slot(active, by_id):
        return by_id
    if by_id is not None:
        pass  # id collision with a non-improvement task — fall back to title/source match
    return next(
        (
            row
            for row in task_rows
            if str(row.get("source") or "") == TASK_SOURCE
            and _norm_title(row.get("title")) == title
        ),
        next(
            (row for row in task_rows if _norm_title(row.get("title")) == title),
            None,
        ),
    )


def _slot_in_flight(active: dict[str, Any], task_rows: list[dict[str, Any]]) -> bool:
    task_row = _task_row_for_slot(active, task_rows)
    if task_row is None:
        return True
    status = str(task_row.get("status") or "open")
    return status in _OPEN_STATUSES


def _in_flight_slot_count(
    active_slots: list[dict[str, Any]], task_rows: list[dict[str, Any]]
) -> int:
    return sum(1 for slot in active_slots if _slot_in_flight(slot, task_rows))


def _advance_improvement_slot(
    active: dict[str, Any],
    *,
    day: date,
    counts: dict[str, int | None],
    task_rows: list[dict[str, Any]],
    log: list[dict[str, Any]],
    escalated: dict[str, Any],
) -> tuple[dict[str, Any] | None, tuple[str, int] | None, dict[str, Any] | None]:
    """Update one in-flight slot. Returns (kept_slot, next_round, result_event)."""
    task_row = _task_row_for_slot(active, task_rows)
    status = str((task_row or {}).get("status") or ("missing" if task_row is None else "open"))
    target_id = str(active.get("target_id") or "")
    if task_row is None:
        active = {
            key: value for key, value in active.items() if key not in {"closed_on", "closed_status"}
        }
        round_no = int(active.get("round") or 1)
        return (
            None,
            (target_id, round_no),
            {
                "action": "reopen",
                "target_id": target_id,
                "task_id": active.get("task_id"),
                "reason": "improvement task missing or id collision",
                "slot": target_id,
            },
        )
    if status in _OPEN_STATUSES:
        return (
            active,
            None,
            {
                "action": "waiting",
                "task_id": active["task_id"],
                "target_id": target_id,
                "status": status,
                "slot": target_id,
            },
        )

    active = dict(active)
    active.setdefault("closed_on", day.isoformat())
    active["closed_status"] = status
    closed = _as_date(active["closed_on"]) or day
    now_count = counts.get(target_id)
    if now_count is None and target_id not in _COUNT_UNAVAILABLE_TARGETS:
        now_count = 0
    if now_count is None:
        return (
            active,
            None,
            {
                "action": "waiting",
                "task_id": active["task_id"],
                "target_id": target_id,
                "status": status,
                "reason": "target not measured today",
                "slot": target_id,
            },
        )

    draft_count = int(active.get("count_at_draft") or 0)
    improved_threshold = draft_count * (1 - IMPROVED_SHARE)
    improved = now_count <= improved_threshold
    if improved:
        log.append(
            {
                "date": day.isoformat(),
                "target_id": target_id,
                "event": "improved",
                "task_id": active["task_id"],
                "round": active.get("round"),
                "count_at_draft": active.get("count_at_draft"),
                "count_after": now_count,
                "fast_path": (day - closed).days < MEASURE_DAYS,
            }
        )
        return (
            None,
            None,
            {
                "action": "improved",
                "target_id": target_id,
                "count": now_count,
                "task_id": active["task_id"],
                "slot": target_id,
            },
        )
    if (day - closed).days < MEASURE_DAYS:
        return (
            active,
            None,
            {
                "action": "waiting",
                "task_id": active["task_id"],
                "target_id": target_id,
                "status": status,
                "measure_on": (closed + timedelta(days=MEASURE_DAYS)).isoformat(),
                "slot": target_id,
            },
        )
    if int(active.get("round") or 1) < MAX_ROUNDS:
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
        return (
            None,
            (target_id, int(active.get("round") or 1) + 1),
            {
                "action": "no_effect",
                "target_id": target_id,
                "task_id": active["task_id"],
                "slot": target_id,
            },
        )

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
    return (
        None,
        None,
        {
            "action": "escalated",
            "target_id": target_id,
            "count": now_count,
            "task_id": active["task_id"],
            "slot": target_id,
        },
    )


def record_ingest_gap_closure_merge_log(
    task_row: dict[str, Any],
    *,
    store_path: Path = DEFAULT_STORE_PATH,
    as_of: date | None = None,
) -> dict[str, Any]:
    """Append a scoreboard outcome row when an ingest gap-closure engineering task merges."""
    source = str(task_row.get("source") or "")
    if source not in GAP_CLOSURE_TASK_SOURCES:
        return {"skipped": True, "reason": "not a gap-closure task"}
    evidence = dict(task_row.get("evidence") or {})
    market = str(evidence.get("market_id") or evidence.get("library_market") or "").strip()
    ticker = str(evidence.get("ticker") or "").strip().upper()
    if not ticker:
        tickers = evidence.get("tickers") or []
        ticker = str(tickers[0] or "").strip().upper() if tickers else ""
    if not market or str(evidence.get("universe") or "") == "ftse350":
        market = FTSE_MARKET
    if not ticker:
        return {"skipped": True, "reason": "no ticker on task"}

    payload = _read(store_path)
    if not payload:
        return {"skipped": True, "reason": "scoreboard store missing"}
    day = as_of or _as_date(payload.get("as_of")) or datetime.now(UTC).date()
    key = _key(market, ticker)
    row = next((item for item in payload.get("rows") or [] if item.get("key") == key), None)
    gaps_now = list((row or {}).get("gaps") or [])
    gaps_before = list(evidence.get("gaps_before") or gaps_now)
    gaps_after = list(gaps_now)

    improvement = dict(payload.get("improvement") or {})
    log = list(improvement.get("log") or [])
    entry = {
        "date": day.isoformat(),
        "event": "gap_closure_merge",
        "task_id": task_row.get("id"),
        "source": source,
        "market": market,
        "ticker": ticker,
        "key": key,
        "gaps_before": gaps_before,
        "gaps_after": gaps_after,
        "complete": (row or {}).get("complete"),
        "market_net_complete_7d": market_net_complete_7d(
            payload.get("history") or [], market, as_of=day
        ),
    }
    log.append(entry)
    improvement["log"] = log[-200:]
    payload["improvement"] = improvement
    write_json(Path(store_path), payload, compact=False)
    return {"logged": True, "key": key, "entry": entry}


def draft_complete_names_improvement_task(
    *,
    store_path: Path = DEFAULT_STORE_PATH,
    tasks_path: Path = DEFAULT_TASKS_PATH,
    as_of: date | None = None,
) -> dict[str, Any]:
    """Advance the improvement loop by one step. Writes the store and, when due, the queue.

    Returns ``{"action": ..., "actions": [...], ...}``. Per-slot actions include
    ``none``, ``waiting``, ``drafted``, ``improved``, ``escalated``,
    ``cleared_escalation``.
    """
    payload = _read(store_path)
    if not payload:
        return {"action": "none", "actions": [], "reason": "scoreboard store missing"}
    day = as_of or _as_date(payload.get("as_of")) or datetime.now(UTC).date()
    counts = target_counts(
        {
            "gap_counts": (payload.get("today") or {}).get("gap_counts") or {},
            "differentiation": ((payload.get("quality") or {}).get("differentiation") or {}).get(
                "counts"
            )
            or {},
            "memo_not_ready": (payload.get("memo_delivery") or {}).get("memo_not_ready"),
            "ingest_schedule_issues": (payload.get("ingest_schedule") or {}).get("issues_7d"),
        }
    )
    improvement = dict(payload.get("improvement") or {})
    escalated = dict(improvement.get("escalated") or {})
    log = list(improvement.get("log") or [])
    active_slots = normalize_improvement_active(improvement.get("active"))
    events: list[dict[str, Any]] = []

    for target_id, row in list(escalated.items()):
        at = int(row.get("count") or 0)
        current = counts.get(target_id)
        if current is None and target_id in _COUNT_UNAVAILABLE_TARGETS:
            continue
        if (current or 0) <= at * (1 - IMPROVED_SHARE):
            escalated.pop(target_id)
            log.append(
                {"date": day.isoformat(), "target_id": target_id, "event": "escalation_cleared"}
            )
            events.append({"action": "cleared_escalation", "target_id": target_id})

    tasks_payload = _read(tasks_path)
    task_rows = list(tasks_payload.get("tasks") or [])
    pending_next_rounds: list[tuple[str, int]] = []
    updated_slots: list[dict[str, Any]] = []

    for slot in active_slots:
        kept, next_round, event = _advance_improvement_slot(
            slot,
            day=day,
            counts=counts,
            task_rows=task_rows,
            log=log,
            escalated=escalated,
        )
        if kept is not None:
            updated_slots.append(kept)
        if next_round is not None:
            pending_next_rounds.append(next_round)
        if event is not None:
            events.append(event)

    active_slots = updated_slots
    targets_map = {row["id"]: row for row in payload.get("targets") or []}
    drafted_this_run: list[dict[str, Any]] = []

    from value_investor.complete_names_stalled_trace import (
        load_loop_trace_target_hints,
        order_stalled_for_draft,
    )

    stalled_rows = [
        row
        for row in payload.get("targets") or []
        if row.get("stalled") and row["id"] not in escalated
    ]
    trace_hints = load_loop_trace_target_hints(as_of=day)
    efficiency_block = payload.get("runner_hours_per_complete_name") or {}
    if efficiency_block.get("sustained_regression"):
        ingest_row = targets_map.get("ingest_schedule")
        if (
            ingest_row is not None
            and ingest_row.get("stalled")
            and "ingest_schedule" not in escalated
        ):
            trace_hints = ["ingest_schedule", *trace_hints]
    stalled_ordered = order_stalled_for_draft(stalled_rows, trace_hints)

    candidate_specs: list[tuple[dict[str, Any], int]] = []
    seen_targets: set[str] = set()
    for target_id, round_no in pending_next_rounds:
        target = targets_map.get(target_id)
        if target is not None and target_id not in seen_targets:
            candidate_specs.append((target, round_no))
            seen_targets.add(target_id)
    for target in stalled_ordered:
        if target["id"] not in seen_targets:
            candidate_specs.append((target, 1))
            seen_targets.add(target["id"])
    if efficiency_block.get("sustained_regression"):
        ingest_row = targets_map.get("ingest_schedule")
        if (
            ingest_row is not None
            and ingest_row.get("stalled")
            and ingest_row["id"] not in escalated
            and ingest_row["id"] not in seen_targets
        ):
            candidate_specs.insert(0, (ingest_row, 1))
            seen_targets.add(ingest_row["id"])

    tasks_written = False
    while (
        _in_flight_slot_count(active_slots, task_rows) < IMPROVEMENT_MAX_CONCURRENT_TASKS
        and candidate_specs
    ):
        progressed = False
        remaining: list[tuple[dict[str, Any], int]] = []
        for target, round_no in candidate_specs:
            if _can_draft_target(
                target["id"],
                active_slots=active_slots,
                escalated=escalated,
                task_rows=task_rows,
            ):
                title_key = _norm_title(_task_title(target["id"], round_no))
                existing = next(
                    (row for row in task_rows if _norm_title(row.get("title")) == title_key),
                    None,
                )
                if existing is not None:
                    task_id = str(existing.get("id"))
                else:
                    task_id = _next_task_id(task_rows, day)
                    task_rows.append(
                        build_improvement_task(payload, target, round_no=round_no, task_id=task_id)
                    )
                    task_rows.sort(key=lambda row: -float(row.get("priority_score") or 0.0))
                    tasks_written = True
                slot = {
                    "target_id": target["id"],
                    "round": round_no,
                    "task_id": task_id,
                    "task_title": _task_title(target["id"], round_no),
                    "drafted_on": day.isoformat(),
                    "count_at_draft": target["count"],
                }
                active_slots.append(slot)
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
                drafted = {
                    "action": "drafted",
                    "target_id": target["id"],
                    "task_id": task_id,
                    "round": round_no,
                    "reused_existing": existing is not None,
                    "slot": target["id"],
                }
                events.append(drafted)
                drafted_this_run.append(drafted)
                progressed = True
                break
            remaining.append((target, round_no))
        candidate_specs = remaining
        if not progressed:
            break

    if tasks_written:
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

    def _priority(action: str) -> int:
        order = {
            "improved": 0,
            "escalated": 1,
            "cleared_escalation": 2,
            "drafted": 3,
            "no_effect": 4,
            "waiting": 5,
            "none": 6,
        }
        return order.get(action, 7)

    primary = (
        min(events, key=lambda row: _priority(str(row.get("action") or "none")))
        if events
        else {"action": "none"}
    )
    result: dict[str, Any] = {
        **primary,
        "actions": events,
        "active_slots": len(active_slots),
        "max_concurrent_tasks": IMPROVEMENT_MAX_CONCURRENT_TASKS,
    }
    if len(drafted_this_run) > 1:
        result["drafted_tasks"] = drafted_this_run

    payload["improvement"] = {
        "active": active_slots or None,
        "escalated": escalated,
        "log": log[-200:],
        "rules": {
            "max_concurrent_tasks": IMPROVEMENT_MAX_CONCURRENT_TASKS,
            "non_overlapping_paths": True,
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
    "COLD_STORE_TITLE",
    "DEFAULT_STORE_PATH",
    "ESCALATION_TITLE",
    "INGEST_WORKFLOWS",
    "FINDING_TITLE",
    "REGRESSION_TITLE",
    "RUNNER_HOURS_PER_COMPLETE_NAME_TITLE",
    "RUNNER_HOURS_FRESH_EFFICIENCY_TREND_TITLE",
    "STORE_FAILED_TITLE",
    "build_runner_hours_per_complete_name",
    "runner_hours_per_complete_name_finding",
    "runner_hours_fresh_efficiency_trend_finding",
    "TARGETS",
    "build_improvement_task",
    "clear_escalation",
    "cold_store_stats",
    "IMPROVEMENT_MAX_CONCURRENT_TASKS",
    "draft_complete_names_improvement_task",
    "improvement_targets_overlap",
    "normalize_improvement_active",
    "target_allowed_paths",
    "evaluate_name",
    "fetch_ingest_workflow_runs",
    "ingest_run_counts_as_lost",
    "ingest_run_superseded_by_later_success",
    "ingest_schedule_stats",
    "SUPERSEDE_REPLACEMENT_HOURS",
    "memo_delivery",
    "ops_findings_from_complete_names",
    "GAP_CLOSURE_TASK_SOURCES",
    "P1_TIER_FEEDER_REST",
    "P1_TIER_HOLDING",
    "P1_TIER_SIGNAL_DAY",
    "market_net_complete_7d",
    "record_ingest_gap_closure_merge_log",
    "run_complete_names",
    "target_counts",
]
