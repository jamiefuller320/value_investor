"""Observe-only daily trace of stalled incomplete names for the Data pillar.

Traces up to ``STALLED_TRACE_NAMES_PER_DAY`` in-scope incomplete names per day in
P1 serve order (with rotation), records every blocking input per name, and exposes
loop hints for ``draft_complete_names_improvement_task``. Never drafts engineering
or changes gates.

Runbook: ``docs/ops/complete-names-scoreboard.md`` (stalled name trace).
Store: ``docs/data/complete_names_stalled_trace.json``.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from value_investor import complete_names as cn
from value_investor.storage import read_json, write_json


def _read_dict(path: Path) -> dict[str, Any]:
    path = Path(path)
    if not path.exists():
        return {}
    try:
        payload = read_json(path)
    except (OSError, ValueError, TypeError, FileNotFoundError):
        return {}
    return payload if isinstance(payload, dict) else {}


DEFAULT_STORE_PATH = Path("docs/data/complete_names_stalled_trace.json")
DEFAULT_COMPLETE_NAMES_PATH = cn.DEFAULT_STORE_PATH

SCHEMA_VERSION = 1
STALLED_TRACE_NAMES_PER_DAY = 3
FINDING_TITLE = "Data pillar stalled name trace"
RUNBOOK_PATH = "docs/ops/complete-names-scoreboard.md"
TRACE_STORE_DOC = "docs/data/complete_names_stalled_trace.json"

INPUT_SOURCES: dict[str, str] = {
    "bind_inventory_row": "docs/data/decision_input_inventory.json and "
    "docs/data/library_decision_input_inventory.json",
    "screen_row": "inventory screen_run_at / signal_as_of and bind signal",
    "decline_verdict": "docs/data/operating_decline_gate.json",
    "sector_verdict": "docs/data/sector_headwind_gate.json",
    "price_chart": "docs/data/charts/<ticker>.json",
    "filing_bodies": "decision-input inventory bind row (key_filing_bodies)",
    "fcf_basis": "decision-input inventory bind row (fcf_basis_bound)",
    "research_overlay": "decision-input inventory bind row (overlay_bound)",
    "memo_recent": "decision-input inventory bind row (memo_recent)",
}


def _as_date(value: Any) -> date | None:
    return cn._as_date(value)  # noqa: SLF001


def gaps_fingerprint(gaps: list[str]) -> str:
    return ",".join(sorted(str(g) for g in gaps))


def primary_blocker(gaps: list[str]) -> str | None:
    blockers = all_blockers(gaps)
    return blockers[0] if blockers else None


def all_blockers(gaps: list[str]) -> list[str]:
    """Every completeness gap on a name, in the book's input check order."""
    gap_set = set(gaps)
    return [name for name in cn.INPUTS if name in gap_set]


def _days_stuck(
    key: str,
    tracking: dict[str, Any],
    *,
    as_of: date,
    complete: bool,
) -> int:
    if complete:
        return 0
    today = as_of.isoformat()
    bootstrap = str(tracking.get("bootstrap_date") or today)
    first_inc = (tracking.get("first_incomplete") or {}).get(key)
    first_scope = (tracking.get("first_in_scope") or {}).get(key)
    start = first_inc or first_scope or bootstrap
    start_day = _as_date(start) or as_of
    return max(0, (as_of - start_day).days)


def _prior_traces(previous: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not previous:
        return []
    traces = list(previous.get("traces") or [])
    if traces:
        return traces
    legacy = previous.get("current")
    if isinstance(legacy, dict) and legacy.get("key"):
        return [legacy]
    return []


def _pick_candidates(
    rows: list[dict[str, Any]],
    *,
    tracking: dict[str, Any],
    as_of: date,
    previous: dict[str, Any] | None,
    limit: int = STALLED_TRACE_NAMES_PER_DAY,
) -> list[dict[str, Any]]:
    incomplete = [row for row in rows if not row.get("complete")]
    if not incomplete or limit < 1:
        return []

    def sort_key(row: dict[str, Any]) -> tuple[int, int, int, str]:
        gaps = list(row.get("gaps") or [])
        return (
            int(row.get("p1_tier") or cn.P1_TIER_FEEDER_REST),
            -len(gaps),
            -_days_stuck(row["key"], tracking, as_of=as_of, complete=False),
            str(row["key"]),
        )

    ranked = sorted(incomplete, key=sort_key)
    prior = _prior_traces(previous)
    last = prior[-1] if prior else {}
    last_key = str(last.get("key") or "")
    last_fp = str(last.get("gaps_fingerprint") or "")

    start_idx = 0
    if last_key:
        keys = [row["key"] for row in ranked]
        if last_key in keys:
            start_idx = (keys.index(last_key) + 1) % len(ranked)

    picked: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    for offset in range(len(ranked)):
        if len(picked) >= limit:
            break
        row = ranked[(start_idx + offset) % len(ranked)]
        if row["key"] in seen_keys:
            continue
        fp = gaps_fingerprint(list(row.get("gaps") or []))
        if row["key"] == last_key and fp == last_fp:
            continue
        picked.append(row)
        seen_keys.add(row["key"])

    if not picked and ranked:
        fallback = ranked[start_idx % len(ranked)]
        if fallback["key"] not in seen_keys:
            picked.append(fallback)
    return picked


def trace_inputs_for_entry(
    entry: dict[str, Any],
    *,
    decline_names: dict[str, Any],
    sector_by_market: dict[str, Any],
    charts_dir: Path,
    as_of: date,
) -> dict[str, Any]:
    """End-to-end input trace for one scoped name (same rules as ``evaluate_name``)."""
    market = entry["market"]
    ticker = entry["ticker"]
    bind = entry.get("bind_row")
    gaps = set()
    scored = cn.evaluate_name(
        entry,
        decline_names=decline_names,
        sector_by_market=sector_by_market,
        charts_dir=charts_dir,
        as_of=as_of,
    )
    gaps = set(scored.get("gaps") or [])

    decline_row = decline_names.get(ticker) or {}
    sector_row = (sector_by_market.get(market) or {}).get(ticker) or {}
    screen_at = _as_date(entry.get("screen_at"))

    inputs: list[dict[str, Any]] = []

    if bind is None:
        inputs.append(
            {
                "input_id": "bind_inventory_row",
                "usable": False,
                "blocking": True,
                "step": "No decision-input inventory row for this in-scope name",
                "source": INPUT_SOURCES["bind_inventory_row"],
                "detail": {"market": market, "ticker": ticker},
            }
        )
    else:
        inputs.append(
            {
                "input_id": "bind_inventory_row",
                "usable": True,
                "blocking": False,
                "step": "Inventory row present",
                "source": INPUT_SOURCES["bind_inventory_row"],
                "detail": {"market": market, "ticker": ticker},
            }
        )

    signal = str(bind.get("signal") or "").strip() if bind else ""
    screen_ok = (
        bind is not None
        and signal
        and screen_at is not None
        and (as_of - screen_at).days <= cn.SCREEN_MAX_AGE_DAYS
    )
    if not screen_ok:
        step = (
            "missing bind row"
            if bind is None
            else (
                "signal empty"
                if not signal
                else f"screen run missing or older than {cn.SCREEN_MAX_AGE_DAYS} days"
            )
        )
        inputs.append(
            {
                "input_id": "screen_row",
                "usable": False,
                "blocking": "screen_row" in gaps,
                "step": step,
                "source": INPUT_SOURCES["screen_row"],
                "detail": {
                    "signal": signal or None,
                    "screen_at": screen_at.isoformat() if screen_at else None,
                },
            }
        )
    else:
        inputs.append(
            {
                "input_id": "screen_row",
                "usable": True,
                "blocking": False,
                "step": "Fresh screen row with signal",
                "source": INPUT_SOURCES["screen_row"],
                "detail": {
                    "signal": signal,
                    "screen_at": screen_at.isoformat() if screen_at else None,
                },
            }
        )

    decline_verdict = decline_row.get("verdict")
    decline_ok = decline_verdict in {"clear", "declining"}
    inputs.append(
        {
            "input_id": "decline_verdict",
            "usable": decline_ok,
            "blocking": "decline_verdict" in gaps,
            "step": (
                f"verdict={decline_verdict!r} (need clear or declining)"
                if not decline_ok
                else f"verdict={decline_verdict}"
            ),
            "source": INPUT_SOURCES["decline_verdict"],
            "detail": {"verdict": decline_verdict},
        }
    )

    sector_v = sector_row.get("sector_verdict")
    sector_ok = sector_v in {"sound", "headwind"}
    inputs.append(
        {
            "input_id": "sector_verdict",
            "usable": sector_ok,
            "blocking": "sector_verdict" in gaps,
            "step": (
                f"sector_verdict={sector_v!r} (need sound or headwind)"
                if not sector_ok
                else f"sector_verdict={sector_v}"
            ),
            "source": INPUT_SOURCES["sector_verdict"],
            "detail": {
                "sector_verdict": sector_v,
                "sector_basis": sector_row.get("sector_basis"),
                "earnings_fallback_used": sector_row.get("earnings_fallback_used"),
            },
        }
    )

    chart_path = Path(charts_dir) / f"{ticker}.json"
    chart_ok = cn._chart_usable(charts_dir, ticker, as_of)  # noqa: SLF001
    inputs.append(
        {
            "input_id": "price_chart",
            "usable": chart_ok,
            "blocking": "price_chart" in gaps,
            "step": (
                f"chart usable (>= {cn.CHART_MIN_SESSIONS} sessions, last close within "
                f"{cn.CHART_MAX_AGE_DAYS}d)"
                if chart_ok
                else "chart missing, too short, or stale"
            ),
            "source": str(chart_path),
            "detail": {"path": str(chart_path)},
        }
    )

    if bind is not None:
        for field, input_id in (
            ("key_filing_bodies", "filing_bodies"),
            ("fcf_basis_bound", "fcf_basis"),
            ("overlay_bound", "research_overlay"),
        ):
            ok = bool(bind.get(field))
            inputs.append(
                {
                    "input_id": input_id,
                    "usable": ok,
                    "blocking": input_id in gaps,
                    "step": f"{field}={'true' if ok else 'false'}",
                    "source": INPUT_SOURCES[input_id],
                    "detail": {field: bind.get(field)},
                }
            )

        memo_ok = bool(bind.get("memo_recent"))
        inputs.append(
            {
                "input_id": "memo_recent",
                "usable": memo_ok,
                "blocking": False,
                "step": (
                    "memo_recent on bind row"
                    if memo_ok
                    else "memo not marked recent on bind (complete names do not require it)"
                ),
                "source": INPUT_SOURCES["memo_recent"],
                "detail": {"memo_recent": bind.get("memo_recent")},
            }
        )

    gap_list = list(gaps)
    blockers = all_blockers(gap_list)
    blocker = blockers[0] if blockers else None
    blocking_inputs = [row for row in inputs if row.get("blocking")]
    return {
        "key": scored["key"],
        "market": market,
        "ticker": ticker,
        "p1_tier": scored.get("p1_tier"),
        "complete": scored["complete"],
        "gaps": gap_list,
        "gaps_fingerprint": gaps_fingerprint(gap_list),
        "blockers": blockers,
        "primary_blocker": blocker,
        "loop_hint_target_id": blocker,
        "blocking_inputs": blocking_inputs,
        "inputs": inputs,
        "differentiation_flags": scored.get("differentiation_flags") or [],
    }


def loop_hints_from_traces(traces: list[dict[str, Any]]) -> list[str]:
    """Distinct blocker target ids from traces, preserving first-seen order."""
    hints: list[str] = []
    seen: set[str] = set()
    for trace in traces:
        for blocker in trace.get("blockers") or []:
            name = str(blocker)
            if name in cn.TARGETS and name not in seen:
                hints.append(name)
                seen.add(name)
        primary = trace.get("primary_blocker")
        if primary and str(primary) not in seen:
            hints.append(str(primary))
            seen.add(str(primary))
    return hints


def load_loop_trace_target_hints(
    store_path: Path = DEFAULT_STORE_PATH,
    *,
    as_of: date | None = None,
) -> list[str]:
    payload = _read_dict(Path(store_path))
    if not payload:
        return []
    if as_of is not None and _as_date(payload.get("as_of")) != as_of:
        return []
    traces = list(payload.get("traces") or [])
    if not traces and isinstance(payload.get("current"), dict):
        traces = [payload["current"]]
    return loop_hints_from_traces(traces)


def load_loop_trace_target_hint(
    store_path: Path = DEFAULT_STORE_PATH,
    *,
    as_of: date | None = None,
) -> str | None:
    hints = load_loop_trace_target_hints(store_path, as_of=as_of)
    return hints[0] if hints else None


def order_stalled_for_draft(
    stalled: list[dict[str, Any]],
    trace_hint_ids: list[str],
) -> list[dict[str, Any]]:
    """Reorder stalled targets: trace blockers first within the lead P1/kind band only."""
    if not trace_hint_ids or not stalled:
        return list(stalled)
    first = stalled[0]
    band = (first["p1_tier"], cn._KIND_ORDER[first["kind"]])  # noqa: SLF001
    by_id = {row["id"]: row for row in stalled}
    ordered: list[dict[str, Any]] = []
    seen: set[str] = set()
    for hint_id in trace_hint_ids:
        row = by_id.get(hint_id)
        if row is None:
            continue
        row_band = (row["p1_tier"], cn._KIND_ORDER[row["kind"]])
        if row_band == band:
            ordered.append(row)
            seen.add(row["id"])
    for row in stalled:
        if row["id"] not in seen:
            ordered.append(row)
    return ordered


def select_stalled_improvement_target(
    targets: list[dict[str, Any]],
    escalated: dict[str, Any],
    *,
    trace_hint_id: str | None,
) -> dict[str, Any] | None:
    """Pick the next improvement target (legacy single-hint API)."""
    hints = [trace_hint_id] if trace_hint_id else []
    ordered = order_stalled_for_draft(
        [row for row in targets if row.get("stalled") and row["id"] not in escalated],
        [h for h in hints if h],
    )
    return ordered[0] if ordered else None


def run_stalled_name_trace(
    *,
    complete_names_path: Path = DEFAULT_COMPLETE_NAMES_PATH,
    store_path: Path = DEFAULT_STORE_PATH,
    ftse_inventory_path: Path = cn.DEFAULT_FTSE_INVENTORY_PATH,
    library_inventory_path: Path = cn.DEFAULT_LIBRARY_INVENTORY_PATH,
    decline_path: Path = cn.DEFAULT_DECLINE_PATH,
    sector_path: Path = cn.DEFAULT_SECTOR_PATH,
    strategy_book_path: Path = cn.DEFAULT_STRATEGY_BOOK_PATH,
    charts_dir: Path = cn.DEFAULT_CHARTS_DIR,
    as_of: date | None = None,
    persist: bool = True,
) -> dict[str, Any]:
    scoreboard = _read_dict(Path(complete_names_path))
    if not scoreboard:
        return {"ok": False, "reason": "complete_names store missing"}

    day = as_of or _as_date(scoreboard.get("as_of")) or datetime.now(UTC).date()
    previous = _read_dict(Path(store_path))
    tracking = scoreboard.get("tracking") or {}

    candidates = _pick_candidates(
        list(scoreboard.get("rows") or []),
        tracking=tracking,
        as_of=day,
        previous=previous,
        limit=STALLED_TRACE_NAMES_PER_DAY,
    )
    if not candidates:
        payload = {
            "schema_version": SCHEMA_VERSION,
            "generated_at": datetime.now(UTC).isoformat(),
            "as_of": day.isoformat(),
            "observe_only": True,
            "influences_live": False,
            "runbook": RUNBOOK_PATH,
            "names_per_day": STALLED_TRACE_NAMES_PER_DAY,
            "traces": [],
            "loop_hint_target_ids": [],
            "current": None,
            "note": "No incomplete in-scope names to trace",
        }
        if persist:
            write_json(Path(store_path), payload, compact=False)
        return {"ok": True, "traced": False, "payload": payload}

    book = _read_dict(strategy_book_path)
    decline = _read_dict(decline_path)
    sector = _read_dict(sector_path)
    entries = cn._scope_rows(  # noqa: SLF001
        _read_dict(ftse_inventory_path),
        _read_dict(library_inventory_path),
        book,
    )
    entry_by_key = {cn._key(e["market"], e["ticker"]): e for e in entries}  # noqa: SLF001
    open_positions = cn._open_positions(book)  # noqa: SLF001
    signal_day_keys = cn._signal_day_keys(book, as_of=day)  # noqa: SLF001
    prior_last = _prior_traces(previous)[-1] if _prior_traces(previous) else {}

    traces: list[dict[str, Any]] = []
    for candidate_meta in candidates:
        entry = entry_by_key.get(candidate_meta["key"])
        if entry is None:
            return {"ok": False, "reason": f"scope entry missing for {candidate_meta['key']}"}
        trace = trace_inputs_for_entry(
            entry,
            decline_names=decline.get("names") or {},
            sector_by_market=sector.get("names_by_market") or {},
            charts_dir=charts_dir,
            as_of=day,
        )
        trace["p1_tier"] = cn._p1_tier_key(  # noqa: SLF001
            trace["key"],
            open_positions=open_positions,
            signal_day_keys=signal_day_keys,
        )
        trace["traced_on"] = day.isoformat()
        trace["days_stuck"] = _days_stuck(
            trace["key"],
            tracking,
            as_of=day,
            complete=False,
        )
        trace["skipped_rotation_same_gaps"] = candidate_meta["key"] == prior_last.get(
            "key"
        ) and trace["gaps_fingerprint"] == prior_last.get("gaps_fingerprint")
        traces.append(trace)

    loop_hints = loop_hints_from_traces(traces)
    history = list(previous.get("history") or [])
    history.append(
        {
            "date": day.isoformat(),
            "keys": [trace["key"] for trace in traces],
            "blockers": [trace.get("blockers") for trace in traces],
            "loop_hint_target_ids": loop_hints,
        }
    )
    history = history[-120:]

    payload = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now(UTC).isoformat(),
        "as_of": day.isoformat(),
        "observe_only": True,
        "influences_live": False,
        "runbook": RUNBOOK_PATH,
        "names_per_day": STALLED_TRACE_NAMES_PER_DAY,
        "complete_names_as_of": scoreboard.get("as_of"),
        "traces": traces,
        "loop_hint_target_ids": loop_hints,
        "current": traces[0] if traces else None,
        "history": history,
    }
    if persist:
        write_json(Path(store_path), payload, compact=False)
    return {
        "ok": True,
        "traced": True,
        "payload": payload,
        "traces": traces,
        "trace": traces[0] if traces else None,
    }


def ops_finding_from_stalled_trace(payload: dict[str, Any]) -> dict[str, Any] | None:
    traces = list(payload.get("traces") or [])
    if not traces and isinstance(payload.get("current"), dict):
        traces = [payload["current"]]
    if not traces:
        return {
            "severity": "warn",
            "category": "research",
            "title": FINDING_TITLE,
            "summary": (
                "No incomplete in-scope names to trace today. Observe-only; does not queue "
                f"engineering. Store: {TRACE_STORE_DOC}."
            ),
            "auto_fixable": False,
        }
    hints = payload.get("loop_hint_target_ids") or loop_hints_from_traces(traces)
    parts = []
    for trace in traces:
        blockers = trace.get("blockers") or []
        parts.append(
            f"{trace.get('key')} (P1 {trace.get('p1_tier')}, {trace.get('days_stuck')}d, "
            f"blockers={blockers or ['none']})"
        )
    summary = (
        f"Traced {len(traces)} name(s): {'; '.join(parts)}. "
        f"Loop hint targets: {hints or ['none']}. "
        f"Observe-only; no gate changes and no engineering from this trace. "
        f"Store: {TRACE_STORE_DOC}."
    )
    return {
        "severity": "warn",
        "category": "research",
        "title": FINDING_TITLE,
        "summary": summary,
        "auto_fixable": False,
    }


__all__ = [
    "DEFAULT_STORE_PATH",
    "FINDING_TITLE",
    "STALLED_TRACE_NAMES_PER_DAY",
    "all_blockers",
    "gaps_fingerprint",
    "load_loop_trace_target_hint",
    "load_loop_trace_target_hints",
    "loop_hints_from_traces",
    "ops_finding_from_stalled_trace",
    "order_stalled_for_draft",
    "primary_blocker",
    "run_stalled_name_trace",
    "select_stalled_improvement_target",
    "trace_inputs_for_entry",
]
