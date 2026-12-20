"""Candidate counterfactual ledger for the sealed strategy book (observe-only).

On every strategy-book signal day, records every primary entry-rule candidate the
book considered (filled, slot-skipped, gate-rejected) and scores hypothetical
forward outcomes at fixed chart horizons using **fair-cost episode %** on the
fixed-stake v0 basis. ``influences_live`` is false; does not change fills, gates,
or the observe store.

Horizons (10 / 21 / 63 sessions) and hold-to-horizon marking align with the weekly
leading board. Call63 matched-excess scoring stays in ``strategy_book_memo_calls``;
macro regime-wait paired tests stay in ``strategy_book_regime_wait_shadow``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import statistics
from collections import defaultdict
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from value_investor.storage import read_json, write_json
from value_investor.strategy_book_leading_board import (
    HORIZON_MARK_BASIS,
    HORIZONS_SESSIONS,
    LEADING_TAG,
    _fair_for_episode,
)
from value_investor.strategy_book_memo_calls import (
    _ChartCache,
    _close_on,
    _finite,
    _iso,
    _next_session,
    _session_offset,
    append_ledger,
    load_ledger,
    matched_excess_gross,
)
from value_investor.strategy_book_memo_ranking_shadow import collect_candidates
from value_investor.strategy_book_observe import _median, entry_week
from value_investor.strategy_book_rules import OBSERVE_STORE_NAME, STAKE_UNITS
from value_investor.strategy_book_signals import parse_day, repo_paths

EPOCH_ID = "candidate-counterfactual-v0"
SEALED_AT = "2026-12-20"

LEARNING_QUESTION = (
    "Among strategy-book entry-rule candidates on each signal day, do fills, "
    "slot-skipped names, and gate rejects separate on fair-cost episode % at "
    "short forward horizons — so missed buys and good skips surface before "
    "closed-trade maturity?"
)

RULES: dict[str, Any] = {
    "epoch_id": EPOCH_ID,
    "candidate_definition": (
        "strategy_book primary entry-rule hits on buy-tier names: filled, "
        "skipped-because-full, and gate-rejected (same enumeration as "
        "strategy_book_memo_ranking_shadow.collect_candidates)"
    ),
    "stake_units": STAKE_UNITS,
    "fixed_stake_v0": True,
    "primary_metric": "fair_cost_episode_pct",
    "horizons_sessions": list(HORIZONS_SESSIONS),
    "horizon_mark_basis": HORIZON_MARK_BASIS,
    "counterfactual_fill": (
        "Hypothetical entry at the candidate fill_session when present, else "
        "the next chart session after the signal session. Skipped and "
        "gate-rejected names are scored as if entered then; that does not "
        "imply a live fill at that price or size."
    ),
    "related_instruments": {
        "strategy_book_leading_board": (
            "Rollup medians on filled primary episodes only; same horizons "
            "and hold-to-horizon basis."
        ),
        "strategy_book_memo_calls": (
            "Call63 versus matched excess on the same candidate set."
        ),
        "strategy_book_regime_wait_shadow": (
            "Macro entry-delay paired test; not duplicated here."
        ),
    },
    "spec_doc": "project-store/docs/faster-learning-options.md",
}

STORE_NAME = "strategy_book_candidate_counterfactual_ledger.json"
LEDGER_NAME = "strategy_book_candidate_counterfactual_ledger.jsonl"
OPS_DOC = "docs/ops/strategy-book-candidate-counterfactual-ledger.md"

TITLE_REFRESHED = "Strategy book candidate counterfactual ledger refreshed"
TITLE_FAILED = "Strategy book candidate counterfactual ledger failed"


def rules_sha256() -> str:
    blob = json.dumps(RULES, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _ledger_key(row: dict[str, Any]) -> tuple[str, str, str]:
    return (
        str(row.get("market") or ""),
        str(row.get("ticker") or ""),
        _iso(row.get("signal_session")),
    )


def skip_reason_for(candidate: dict[str, Any]) -> str:
    disposition = str(candidate.get("disposition") or "")
    if disposition == "filled":
        return "taken"
    if disposition == "skipped_no_slot":
        return "book_full"
    if disposition == "gate_rejected":
        gate = candidate.get("gate")
        return str(gate) if gate else "gate"
    return disposition or "unknown"


def _primary_by_signal(
    episodes: list[dict[str, Any]] | None,
) -> dict[tuple[str, str, str], dict[str, Any]]:
    found: dict[tuple[str, str, str], dict[str, Any]] = {}
    for episode in episodes or []:
        if not isinstance(episode, dict) or episode.get("column") != "primary":
            continue
        key = (
            str(episode.get("market") or ""),
            str(episode.get("ticker") or ""),
            _iso(episode.get("signal_session")),
        )
        found[key] = episode
    return found


def build_scored_rows(
    candidates: list[dict[str, Any]],
    *,
    repo_root: Path,
    primary_episodes: dict[tuple[str, str, str], dict[str, Any]],
    ledger: dict[tuple[str, str, str], dict[str, Any]],
    charts: _ChartCache,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    paths = repo_paths(repo_root)
    screen_cache: dict[tuple[str, date], dict[str, dict[str, Any]]] = {}
    scored: list[dict[str, Any]] = []
    ledger_appends: list[dict[str, Any]] = []
    horizons = tuple(int(x) for x in RULES["horizons_sessions"])

    for candidate in candidates:
        market = str(candidate.get("market") or "")
        ticker = str(candidate.get("ticker") or "")
        signal = parse_day(candidate.get("session"))
        if not market or not ticker or signal is None:
            continue
        signal_iso = _iso(candidate.get("session"))
        episode = primary_episodes.get((market, ticker, signal_iso))
        fill = parse_day(candidate.get("fill_session"))
        name_chart = charts.load(ticker)
        if fill is None and name_chart is not None:
            fill = _next_session(name_chart[0], signal)
        if fill is None:
            continue

        ledger_key = (market, ticker, signal_iso)
        if ledger_key not in ledger:
            ledger_row = {
                "market": market,
                "ticker": ticker,
                "signal_session": signal_iso,
                "fill_session": fill.isoformat(),
                "disposition": candidate.get("disposition"),
                "skip_reason": skip_reason_for(candidate),
                "gate": candidate.get("gate"),
                "offered": bool(candidate.get("offered")),
                "recorded_at": _utcnow().isoformat(),
            }
            ledger_appends.append(ledger_row)
            ledger[ledger_key] = ledger_row
        else:
            ledger_row = ledger[ledger_key]

        row: dict[str, Any] = {
            "market": market,
            "ticker": ticker,
            "signal_session": signal_iso,
            "fill_session": fill.isoformat(),
            "entry_week": entry_week(fill),
            "disposition": ledger_row.get("disposition") or candidate.get("disposition"),
            "skip_reason": ledger_row.get("skip_reason") or skip_reason_for(candidate),
            "gate": ledger_row.get("gate") if ledger_row.get("gate") is not None else candidate.get("gate"),
            "offered": ledger_row.get("offered")
            if ledger_row.get("offered") is not None
            else candidate.get("offered"),
            "regime": episode.get("regime") if episode else None,
            "stake_units": STAKE_UNITS,
        }
        if name_chart is None:
            for horizon in horizons:
                row[f"fair_cost_{horizon}"] = None
                row[f"matched_excess_{horizon}"] = None
                row[f"outcome_{horizon}"] = "pending"
            scored.append(row)
            continue
        calendar, closes = name_chart
        entry_px = _close_on(calendar, closes, fill)
        if entry_px is None:
            for horizon in horizons:
                row[f"fair_cost_{horizon}"] = None
                row[f"matched_excess_{horizon}"] = None
                row[f"outcome_{horizon}"] = "pending"
            scored.append(row)
            continue
        ep_for_cost: dict[str, Any] = {"market": market}
        if isinstance(episode, dict):
            ep_for_cost.update(episode)
        for horizon in horizons:
            horizon_day = _session_offset(calendar, fill, horizon)
            if horizon_day is None:
                row[f"fair_cost_{horizon}"] = None
                row[f"matched_excess_{horizon}"] = None
                row[f"outcome_{horizon}"] = "pending"
                continue
            exit_px = _close_on(calendar, closes, horizon_day)
            if exit_px is None:
                row[f"fair_cost_{horizon}"] = None
                row[f"matched_excess_{horizon}"] = None
                row[f"outcome_{horizon}"] = "pending"
                continue
            fair_pct = _fair_for_episode(entry_px, exit_px, ep_for_cost)
            excess, _detail = matched_excess_gross(
                charts=charts,
                market=market,
                signal_session=signal,
                fill_session=fill,
                horizon_session=horizon_day,
                name_ticker=ticker,
                paths=paths,
                screen_cache=screen_cache,
            )
            row[f"fair_cost_{horizon}"] = fair_pct
            row[f"matched_excess_{horizon}"] = excess
            row[f"outcome_{horizon}"] = "matured"
        scored.append(row)
    return scored, ledger_appends


def _horizon_medians(values: list[float]) -> dict[str, Any]:
    block: dict[str, Any] = {**LEADING_TAG, "basis": HORIZON_MARK_BASIS}
    return {
        **block,
        "n": len(values),
        "median": _median(values),
        "mean": statistics.fmean(values) if values else None,
    }


def _values_at_horizon(rows: list[dict[str, Any]], horizon: int) -> list[float]:
    key = f"fair_cost_{horizon}"
    out: list[float] = []
    for row in rows:
        if row.get(f"outcome_{horizon}") != "matured":
            continue
        value = _finite(row.get(key))
        if value is not None:
            out.append(value)
    return out


def build_boards(rows: list[dict[str, Any]]) -> dict[str, Any]:
    by_disposition: dict[str, Any] = {}
    for disposition in ("filled", "skipped_no_slot", "gate_rejected"):
        subset = [row for row in rows if row.get("disposition") == disposition]
        fair_block: dict[str, Any] = {**LEADING_TAG, "basis": HORIZON_MARK_BASIS}
        for horizon in HORIZONS_SESSIONS:
            fair_block[str(horizon)] = _horizon_medians(_values_at_horizon(subset, horizon))
        by_disposition[disposition] = {
            "candidates": len(subset),
            "fair_cost_median_pct": fair_block,
        }

    filled_63 = _values_at_horizon(
        [r for r in rows if r.get("disposition") == "filled"], 63
    )
    skipped_63 = _values_at_horizon(
        [r for r in rows if r.get("disposition") == "skipped_no_slot"], 63
    )
    rejected_63 = _values_at_horizon(
        [r for r in rows if r.get("disposition") == "gate_rejected"], 63
    )
    med_filled = _median(filled_63)
    med_skipped = _median(skipped_63)
    med_rejected = _median(rejected_63)
    delta_skipped = None
    if med_skipped is not None and med_filled is not None:
        delta_skipped = med_skipped - med_filled

    by_gate: dict[str, Any] = {}
    for gate in sorted(
        {str(r.get("gate")) for r in rows if r.get("disposition") == "gate_rejected" and r.get("gate")}
    ):
        subset = [
            r
            for r in rows
            if r.get("disposition") == "gate_rejected" and str(r.get("gate") or "") == gate
        ]
        by_gate[gate] = {
            "candidates": len(subset),
            "fair_cost_median_pct": {
                **LEADING_TAG,
                "basis": HORIZON_MARK_BASIS,
                "63": _horizon_medians(_values_at_horizon(subset, 63)),
            },
        }

    return {
        **LEADING_TAG,
        "by_disposition": by_disposition,
        "missed_buys_skipped_vs_filled": {
            **LEADING_TAG,
            "basis": HORIZON_MARK_BASIS,
            "horizon_sessions": 63,
            "median_fair_cost_63_filled": med_filled,
            "median_fair_cost_63_skipped_no_slot": med_skipped,
            "delta_skipped_minus_filled": delta_skipped,
            "n_filled": len(filled_63),
            "n_skipped": len(skipped_63),
        },
        "gate_reject_counterfactual": {
            **LEADING_TAG,
            "basis": HORIZON_MARK_BASIS,
            "horizon_sessions": 63,
            "median_fair_cost_63_gate_rejected": med_rejected,
            "n_gate_rejected": len(rejected_63),
        },
        "by_gate": by_gate,
    }


def _counts(rows: list[dict[str, Any]]) -> dict[str, Any]:
    by_disp = defaultdict(int)
    for row in rows:
        by_disp[str(row.get("disposition") or "unknown")] += 1
    matured: dict[str, int] = {}
    for horizon in HORIZONS_SESSIONS:
        matured[str(horizon)] = sum(
            1 for row in rows if row.get(f"outcome_{horizon}") == "matured"
        )
    return {
        "candidates": len(rows),
        "by_disposition": dict(by_disp),
        "matured_fair_cost": matured,
    }


def store_path(repo_root: Path) -> Path:
    return repo_root / "docs" / "data" / STORE_NAME


def ledger_path(repo_root: Path) -> Path:
    return repo_root / "docs" / "data" / LEDGER_NAME


def refresh_candidate_ledger(
    *,
    repo_root: Path | None = None,
    data_dir: Path | None = None,
    charts_dir: Path | None = None,
    observe_path: Path | None = None,
    forward_status_path: Path | None = None,
    now: datetime | None = None,
    persist: bool = True,
) -> dict[str, Any]:
    root = Path(repo_root) if repo_root is not None else Path()
    data = Path(data_dir) if data_dir is not None else root / "docs" / "data"
    charts = Path(charts_dir) if charts_dir is not None else data / "charts"
    observe_file = Path(observe_path) if observe_path is not None else data / OBSERVE_STORE_NAME
    status_file = (
        Path(forward_status_path)
        if forward_status_path is not None
        else data / "strategy_book_forward_status.json"
    )
    moment = now or _utcnow()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)

    observe = read_json(observe_file) if observe_file.is_file() else {}
    status = read_json(status_file) if status_file.is_file() else {}
    if not isinstance(observe, dict):
        observe = {}
    if not isinstance(status, dict):
        status = {}

    episodes = list(observe.get("episodes") or [])
    primary_episodes = _primary_by_signal(episodes)
    candidates = collect_candidates(
        list(observe.get("events") or []),
        episodes,
        list(status.get("candidates") or []),
    )
    ledger_file = ledger_path(root)
    ledger = load_ledger(ledger_file)
    chart_cache = _ChartCache(charts)
    scored, ledger_appends = build_scored_rows(
        candidates,
        repo_root=root,
        primary_episodes=primary_episodes,
        ledger=ledger,
        charts=chart_cache,
    )
    boards = build_boards(scored)
    payload: dict[str, Any] = {
        "schema_version": 1,
        "epoch_id": EPOCH_ID,
        "sealed_at": SEALED_AT,
        "learning_question": LEARNING_QUESTION,
        "rules": RULES,
        "rules_sha256": rules_sha256(),
        "influences_live": False,
        "leading_only": True,
        "generated_at": moment.isoformat(),
        "counts": _counts(scored),
        "boards": boards,
        "candidates": scored,
        "ops_doc": OPS_DOC,
    }
    if persist:
        dest = store_path(root)
        dest.parent.mkdir(parents=True, exist_ok=True)
        write_json(dest, payload, compact=False)
        append_ledger(ledger_file, ledger_appends)
        payload["path"] = str(dest)
    payload["ledger_appended"] = len(ledger_appends)
    return payload


def _finding_summary_from_payload(payload: dict[str, Any]) -> str:
    counts = payload.get("counts") if isinstance(payload.get("counts"), dict) else {}
    boards = payload.get("boards") if isinstance(payload.get("boards"), dict) else {}
    missed = (
        boards.get("missed_buys_skipped_vs_filled")
        if isinstance(boards.get("missed_buys_skipped_vs_filled"), dict)
        else {}
    )
    gate = (
        boards.get("gate_reject_counterfactual")
        if isinstance(boards.get("gate_reject_counterfactual"), dict)
        else {}
    )
    return (
        f"candidates {counts.get('candidates')} "
        f"by_disposition {counts.get('by_disposition')} "
        f"matured@63 {((counts.get('matured_fair_cost') or {}).get('63'))} "
        f"skipped_minus_filled@63 {missed.get('delta_skipped_minus_filled')} "
        f"gate_reject_median@63 {gate.get('median_fair_cost_63_gate_rejected')}. "
        "Observe-only counterfactual ledger; influences_live is false."
    )


def findings_for_store(
    repo_root: Path,
    *,
    now: datetime | None = None,
    persist: bool = True,
) -> list[dict[str, Any]]:
    moment = now or _utcnow()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    root = Path(repo_root)
    try:
        payload = refresh_candidate_ledger(repo_root=root, now=moment, persist=persist)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return [
            {
                "severity": "warn",
                "category": "research",
                "title": TITLE_FAILED,
                "summary": str(exc),
                "auto_fixable": False,
            }
        ]
    return [
        {
            "severity": "info",
            "category": "research",
            "title": TITLE_REFRESHED,
            "summary": _finding_summary_from_payload(payload),
            "auto_fixable": False,
        }
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Observe-only candidate counterfactual ledger for the strategy book."
    )
    parser.add_argument("--repo-root", type=Path, default=Path())
    parser.add_argument(
        "--no-write",
        action="store_true",
        help="Build the store without writing files",
    )
    parser.add_argument("--json", action="store_true", help="Print full JSON store")
    args = parser.parse_args(argv)
    payload = refresh_candidate_ledger(repo_root=args.repo_root, persist=not args.no_write)
    if args.json:
        print(json.dumps(payload, indent=2, default=str))
    else:
        print(
            json.dumps(
                {"counts": payload.get("counts"), "boards": payload.get("boards")},
                indent=2,
                default=str,
            )
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())