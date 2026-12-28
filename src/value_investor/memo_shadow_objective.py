"""Objective PIT assessment for the L703 shadow memo comparison (owner 2026-12-28).

Replaces the six-name owner calibration gate. Each pair is scored on committed filing
bodies, FCF basis, overlay binds and price data as of the signal session. Deterministic
checks only; no LLM extraction on this path.

Runbook: docs/ops/memo-model-comparison.md#second-comparison-l703-shadow-pairs-owner-2026-11-29
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from statistics import mean
from typing import Any

from value_investor import memo_model_comparison as mmc
from value_investor import memo_usable_data as mud
from value_investor.memo_model_comparison import (
    DECISION_RULE_VERSION,
    MIN_RUBRIC_GAIN,
    WEEKLY_MEMO_HIGH,
    STRATEGY_BOOK_MEMO_RAISE_USD,
    _label_of,
    _side,
    decision_thresholds,
    estimated_memo_usd,
    load_json,
)
from value_investor.storage import write_json
from value_investor.strategy_book_signals import (
    GateHistory,
    history_dir_for,
    newest_screen_run,
    parse_day,
    repo_paths,
    screen_rows,
    evaluate_ticker,
)

RULE = "objective-data-shadow-v1"
GATE_AXES = ("operating_decline", "sector_headwind", "cheapness")
_CHEAPNESS_RE = re.compile(
    r"composite|models? passed|cheap|valuation|p/e|ev/ebit|fcf yield|margin of safety",
    re.I,
)
_OUTCOME_PLACEHOLDER = {
    "status": "pending_episodes",
    "activated_when": "forward return episodes for shadow signals mature",
    "value": None,
    "note": "Outcome alignment is not scored until episodes mature.",
}


def gate_bind_at_session(repo_root: Path, entry: dict[str, Any]) -> dict[str, Any]:
    """PIT decline/sector/RSI and screen cheapness context for one shadow pair."""
    session = parse_day(entry.get("session"))
    if session is None:
        return {}
    market = str(entry.get("market") or "")
    ticker = str(entry.get("ticker") or "").strip().upper()
    paths = repo_paths(repo_root)
    screen_path, payload, _ = newest_screen_run(history_dir_for(paths, market), session)
    row = (screen_rows(payload) or {}).get(ticker) or {"signal": entry.get("signal") or "buy"}
    decline_payload, sector_payload = GateHistory.load(paths.decline, paths.sector).in_force(
        session
    )
    signal = evaluate_ticker(
        market=market,
        ticker=ticker,
        session=session,
        row=row,
        paths=paths,
        decline_payload=decline_payload,
        sector_payload=sector_payload,
        screen_path=screen_path,
    )
    checks = signal.checks
    decline_detail = getattr(checks.get("part2_decline"), "detail", None) or {}
    sector_detail = getattr(checks.get("part3_sector"), "detail", None) or {}
    rsi_detail = getattr(checks.get("rsi_below_35"), "detail", None) or {}
    decline_verdict = decline_detail.get("verdict")
    if decline_verdict == "clear":
        decline_verdict = "clear"
    elif decline_verdict and decline_verdict != "clear":
        decline_verdict = "declining"
    sector_v = sector_detail.get("sector_verdict")
    screen_row = signal.screen_row or {}
    return {
        "decline_verdict": decline_verdict,
        "sector_verdict": sector_v,
        "rsi_14": rsi_detail.get("rsi_14"),
        "composite_score": screen_row.get("composite_score"),
        "signal": str(screen_row.get("signal") or entry.get("signal") or ""),
        "models_passed": screen_row.get("models_passed"),
    }


def score_memo_objective(memo: dict[str, Any], entry: dict[str, Any]) -> dict[str, Any]:
    """Per-memo objective counts at the signal session (checks already frozen on import)."""
    checks = memo.get("checks") or {}
    parsed = [row for row in checks.get("evidence") or [] if row.get("parsed")]
    checkable_numbers = [row for row in checks.get("numbers") or [] if row.get("checkable")]
    quotes_found = sum(1 for row in parsed if row.get("quote_found"))
    numbers_found = sum(1 for row in checkable_numbers if row.get("found"))
    quote_rate = round(quotes_found / len(parsed), 4) if parsed else 0.0
    number_rate = round(numbers_found / len(checkable_numbers), 4) if checkable_numbers else 0.0
    claim_accuracy = round(0.5 * quote_rate + 0.5 * number_rate, 4)
    usable = mud.score_memo(memo, entry)
    gate = _gate_coverage(memo, entry)
    return {
        "claim_accuracy": claim_accuracy,
        "quote_resolution_rate": quote_rate,
        "numeric_claim_accuracy": number_rate,
        "quotes_found": quotes_found,
        "numbers_found": numbers_found,
        "parsed_quotes": len(parsed),
        "checkable_numbers": len(checkable_numbers),
        "hallucination_count": int(checks.get("hallucination_flag_total") or 0),
        "hallucination_flags": checks.get("hallucination_flags") or {},
        "fcf_basis": usable["fcf_basis"],
        "overlay_binds": usable["overlay"],
        "actionable_breaks": usable["action"],
        "filing_bodies_cited": usable["filings"],
        "gate_coverage": gate,
        "outcome_alignment": dict(_OUTCOME_PLACEHOLDER),
    }


def _gate_coverage(memo: dict[str, Any], entry: dict[str, Any]) -> dict[str, Any]:
    raw = str(memo.get("raw_text") or "")
    low = raw.lower()
    decline = entry.get("decline_verdict")
    sector = entry.get("sector_verdict")
    decline_ok = (
        "declining" in low or "decline" in low
        if decline == "declining"
        else bool(mud._CLEAR_DECLINE_RE.search(raw))
    )
    sector_ok = "headwind" in low if sector == "headwind" else bool(mud._SOUND_SECTOR_RE.search(raw))
    cheap_ok = bool(_CHEAPNESS_RE.search(raw)) and (
        int((memo.get("checks") or {}).get("numbers_found") or 0) > 0
        or "composite" in low
        or str(entry.get("composite_score") or "") in raw
    )
    return {
        "operating_decline": int(decline_ok),
        "sector_headwind": int(sector_ok),
        "cheapness": int(cheap_ok),
        "total": int(decline_ok) + int(sector_ok) + int(cheap_ok),
        "binds": {
            "decline_verdict": decline,
            "sector_verdict": sector,
            "rsi_14": entry.get("rsi_14"),
            "composite_score": entry.get("composite_score"),
        },
    }


def _pair_score(incumbent: dict[str, Any], challenger: dict[str, Any]) -> tuple[int, int, int]:
    """Return (incumbent_points, challenger_points, ties) on objective axes."""
    wins = {"incumbent": 0, "challenger": 0, "tie": 0}
    for key in ("claim_accuracy",):
        left = float(incumbent[key])
        right = float(challenger[key])
        if left > right:
            wins["incumbent"] += 1
        elif right > left:
            wins["challenger"] += 1
        else:
            wins["tie"] += 1
    for key in ("gate_coverage",):
        left = int((incumbent.get(key) or {}).get("total") or 0)
        right = int((challenger.get(key) or {}).get("total") or 0)
        if left > right:
            wins["incumbent"] += 1
        elif right > left:
            wins["challenger"] += 1
        else:
            wins["tie"] += 1
    left_h = int(incumbent.get("hallucination_count") or 0)
    right_h = int(challenger.get("hallucination_count") or 0)
    if left_h < right_h:
        wins["incumbent"] += 1
    elif right_h < left_h:
        wins["challenger"] += 1
    else:
        wins["tie"] += 1
    usable_axes = ("filings", "fcf_basis", "overlay_binds", "actionable_breaks")
    for axis in usable_axes:
        left = int(incumbent.get(axis) or 0)
        right = int(challenger.get(axis) or 0)
        if left > right:
            wins["incumbent"] += 1
        elif right > left:
            wins["challenger"] += 1
        else:
            wins["tie"] += 1
    return wins["incumbent"], wins["challenger"], wins["tie"]


def _prefer_objective(
    incumbent: dict[str, Any], challenger: dict[str, Any]
) -> str:
    i_w, c_w, _ = _pair_score(incumbent, challenger)
    if c_w > i_w:
        return "challenger"
    if i_w > c_w:
        return "incumbent"
    return "tie"


def run_assessment(repo_root: Path, store: Path, *, now: datetime | None = None) -> dict[str, Any]:
    """Score every pair in the store; does not write unless caller persists."""
    root = Path(repo_root)
    manifest = load_json(store / "manifest.json")
    key = load_json(store / "blind_key.json")
    results = load_json(store / "results.json")
    if not manifest or not key or not results:
        raise FileNotFoundError("manifest.json, blind_key.json and results.json are required")
    incumbent = manifest["models"]["incumbent"]
    challenger = manifest["models"]["challenger"]
    by_slug = {row["slug"]: dict(row) for row in manifest.get("names") or []}
    moment = now or datetime.now(UTC)
    pairs: list[dict[str, Any]] = []
    totals = {
        incumbent: _blank_totals(),
        challenger: _blank_totals(),
    }
    wins = {"incumbent": 0, "challenger": 0, "tie": 0}
    judged = {row["slug"] for row in results.get("names") or []}
    for slug in sorted(judged):
        labels = key["names"].get(slug)
        entry = by_slug.get(slug)
        if not labels or entry is None:
            continue
        enriched = {**entry, **gate_bind_at_session(root, entry)}
        scored: dict[str, dict[str, Any]] = {}
        for label, model in labels.items():
            memo = load_json(store / "memos" / slug / f"{label}.json")
            if memo:
                scored[model] = score_memo_objective(memo, enriched)
        inc_score = scored.get(incumbent)
        chal_score = scored.get(challenger)
        if not inc_score or not chal_score:
            continue
        preferred = _prefer_objective(inc_score, chal_score)
        wins[preferred] += 1
        for model in (incumbent, challenger):
            _add_totals(totals[model], scored[model])
        pairs.append(
            {
                "slug": slug,
                "as_of": entry.get("session"),
                "preferred": preferred,
                "incumbent": inc_score,
                "challenger": chal_score,
                "gate_bind": enriched,
            }
        )
    return {
        "schema_version": 1,
        "comparison_id": manifest.get("comparison_id"),
        "rule": RULE,
        "generated_at": moment.isoformat(),
        "owner_decision": (
            "Replace the six-name human blind calibration with objective assessment "
            "against committed PIT data (filing bodies, FCF basis, overlay, price binds, "
            "gate coverage). Presentation and blind-judge preference are not the "
            "calibration gate."
        ),
        "pair_wins": wins,
        "pairs_scored": len(pairs),
        "totals": totals,
        "pairs": pairs,
        "llm_extraction_used": False,
        "deterministic_only": True,
        "observe_only": True,
        "influences_live": False,
    }


def _blank_totals() -> dict[str, Any]:
    return {
        "claim_accuracy": 0.0,
        "hallucination_count": 0,
        "gate_coverage_total": 0,
        "filing_bodies_cited": 0,
        "fcf_basis": 0,
        "overlay_binds": 0,
        "actionable_breaks": 0,
    }


def _add_totals(bucket: dict[str, Any], score: dict[str, Any]) -> None:
    bucket["claim_accuracy"] += float(score.get("claim_accuracy") or 0)
    bucket["hallucination_count"] += int(score.get("hallucination_count") or 0)
    bucket["gate_coverage_total"] += int((score.get("gate_coverage") or {}).get("total") or 0)
    bucket["filing_bodies_cited"] += int(score.get("filing_bodies_cited") or 0)
    bucket["fcf_basis"] += int(score.get("fcf_basis") or 0)
    bucket["overlay_binds"] += int(score.get("overlay_binds") or 0)
    bucket["actionable_breaks"] += int(score.get("actionable_breaks") or 0)


def write_assessment(repo_root: Path, store: Path, *, now: datetime | None = None) -> dict[str, Any]:
    payload = run_assessment(repo_root, store, now=now)
    write_json(store / "objective_assessment.json", payload, compact=False)
    return payload


def decide_store(
    repo_root: Path,
    store: Path,
    *,
    objective: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Rule v2 decide with objective assessment replacing owner calibration."""
    objective = objective or load_json(store / "objective_assessment.json")
    if not objective:
        raise FileNotFoundError("objective_assessment.json missing; run objective --apply first")
    manifest = load_json(store / "manifest.json")
    results = load_json(store / "results.json")
    judge_results = load_json(store / "judge_results.json")
    key = load_json(store / "blind_key.json")
    if not all((manifest, results, judge_results, key)):
        raise FileNotFoundError("need manifest, results, judge_results, blind_key")
    moment = now or datetime.now(UTC)
    th = decision_thresholds(manifest)
    min_complete = th["min_complete_pairs"]
    min_challenger = th["min_challenger_preferred"]
    max_incumbent = th["max_incumbent_preferred"]
    incumbent = manifest["models"]["incumbent"]
    challenger = manifest["models"]["challenger"]
    generated = {row["slug"] for row in results.get("names") or []}
    judged = {p["slug"]: p for p in judge_results.get("pairs") or [] if p["slug"] in generated}
    obj_by_slug = {row["slug"]: row for row in objective.get("pairs") or []}

    prefs = {"challenger": 0, "incumbent": 0, "tie": 0}
    effect = {"challenger": 0, "incumbent": 0, "tie": 0}
    gains: list[float] = []
    for slug, pair in judged.items():
        labels = key["names"][slug]
        pick = pair["preferred"]
        side = _side(labels, pick, challenger)
        prefs[side] += 1
        calibration = load_json(store / "calibration.json") or {}
        sample = {row["slug"]: row for row in calibration.get("sample") or []}
        srow = sample.get(slug) or {}
        if srow.get("book_effect_disagreement"):
            effect[side] += 1
        scores = pair["scores"]
        gains.append(
            float(scores[_label_of(labels, challenger)]["total"])
            - float(scores[_label_of(labels, incumbent)]["total"])
        )

    obj_prefs = objective.get("pair_wins") or {}
    pairs_scored = int(objective.get("pairs_scored") or 0)
    objective_complete = pairs_scored >= len(judged) and all(slug in obj_by_slug for slug in judged)

    agg = results.get("by_model") or {}
    inc, chal = agg.get(incumbent) or {}, agg.get(challenger) or {}
    per_memo = chal.get("charged_usd_per_memo") or estimated_memo_usd(challenger)
    weekly = round(per_memo * WEEKLY_MEMO_HIGH, 2)
    complete = len(judged)
    totals = objective.get("totals") or {}
    inc_t = totals.get(incumbent) or {}
    chal_t = totals.get(challenger) or {}

    checks = {
        "complete_pairs": {
            "value": complete,
            "need": f">= {min_complete} pairs with both memos and both judge orders",
            "ok": complete >= min_complete,
        },
        "judge_prefers_challenger": {
            "value": prefs,
            "need": (
                f"order-consistent judge preference: challenger >= {min_challenger} "
                f"and incumbent <= {max_incumbent}"
            ),
            "ok": prefs["challenger"] >= min_challenger and prefs["incumbent"] <= max_incumbent,
        },
        "judge_rubric_gain": {
            "value": round(mean(gains), 2) if gains else None,
            "need": f"mean judge challenger minus incumbent total (of 15) >= {MIN_RUBRIC_GAIN}",
            "ok": bool(gains) and mean(gains) >= MIN_RUBRIC_GAIN,
        },
        "citations_not_worse": {
            "value": {
                "incumbent": inc.get("quote_resolution_rate"),
                "challenger": chal.get("quote_resolution_rate"),
            },
            "need": "challenger quote resolution rate >= incumbent",
            "ok": float(chal.get("quote_resolution_rate") or 0)
            >= float(inc.get("quote_resolution_rate") or 0),
        },
        "hallucination_not_worse": {
            "value": {
                "incumbent": inc.get("hallucination_flag_total"),
                "challenger": chal.get("hallucination_flag_total"),
            },
            "need": "challenger hallucination flags <= incumbent",
            "ok": int(chal.get("hallucination_flag_total") or 0)
            <= int(inc.get("hallucination_flag_total") or 0),
        },
        "book_effect_disagreements": {
            "value": effect,
            "need": "where one verdict blocks entry and the other does not, challenger preferred at least as often",
            "ok": effect["challenger"] >= effect["incumbent"],
        },
        "weekly_cost_fits": {
            "value": {"per_memo_usd": per_memo, "weekly_high_usd": weekly},
            "need": f"{WEEKLY_MEMO_HIGH} memos a week <= ${STRATEGY_BOOK_MEMO_RAISE_USD:.0f} strategy_book_memo_raise",
            "ok": weekly <= STRATEGY_BOOK_MEMO_RAISE_USD,
        },
        "objective_assessment": {
            "value": {
                "pairs_scored": pairs_scored,
                "judged_pairs": complete,
                "pair_wins": obj_prefs,
                "mean_claim_accuracy": {
                    incumbent: round(
                        float(inc_t.get("claim_accuracy") or 0) / max(pairs_scored, 1), 4
                    ),
                    challenger: round(
                        float(chal_t.get("claim_accuracy") or 0) / max(pairs_scored, 1), 4
                    ),
                },
                "hallucination_total": {
                    incumbent: inc_t.get("hallucination_count"),
                    challenger: chal_t.get("hallucination_count"),
                },
                "gate_coverage_total": {
                    incumbent: inc_t.get("gate_coverage_total"),
                    challenger: chal_t.get("gate_coverage_total"),
                },
            },
            "need": (
                f"every judged pair scored PIT on committed data ({pairs_scored}/{complete}); "
                "replaces owner calibration sample"
            ),
            "ok": objective_complete,
        },
    }
    judge_trusted = objective_complete
    governing = "objective_data"
    if judge_trusted:
        if all(row["ok"] for row in checks.values()):
            outcome = "switch"
        elif complete >= min_complete and (
            prefs["incumbent"] >= prefs["challenger"] or not checks["hallucination_not_worse"]["ok"]
        ):
            outcome = "keep"
        else:
            outcome = "inconclusive_keep"
    else:
        outcome = "inconclusive_keep"

    return {
        "schema_version": 1,
        "comparison_id": manifest["comparison_id"],
        "decision_rule_version": DECISION_RULE_VERSION,
        "decision_rule_variant": manifest.get("decision_rule_variant"),
        "decision_thresholds": th,
        "objective_rule": RULE,
        "generated_at": moment.isoformat(),
        "outcome": outcome,
        "governing": governing,
        "judge_trusted": judge_trusted,
        "human_rating_used": False,
        "judge_model": judge_results.get("judge_model"),
        "checks": checks,
        "objective_summary": {
            "pair_wins": obj_prefs,
            "totals": totals,
        },
        "incumbent": incumbent,
        "challenger": challenger,
        "note": (
            "switch: owner approves, then the memo model change is logged as an "
            "operational_switches row on docs/data/strategy_book_registration.json "
            "(not a rule change) and the memo runner's model is changed in its own PR. "
            "keep / inconclusive_keep: composer-2.5 stays; nothing changes. "
            "Owner calibration was replaced by objective_assessment.json."
        ),
        "observe_only": True,
        "influences_live": False,
    }


def readout_summary(assessment: dict[str, Any]) -> str:
    """One-line summary for ops findings."""
    wins = assessment.get("pair_wins") or {}
    totals = assessment.get("totals") or {}
    pairs = int(assessment.get("pairs_scored") or 0)
    inc = totals.get("incumbent") or {}
    chal = totals.get("challenger") or {}
    m_inc = round(float(inc.get("claim_accuracy") or 0) / max(pairs, 1), 3)
    m_chal = round(float(chal.get("claim_accuracy") or 0) / max(pairs, 1), 3)
    return (
        f"Objective {pairs} pairs: mean claim accuracy incumbent {m_inc}, challenger {m_chal}; "
        f"hallucinations {inc.get('hallucination_count')} vs {chal.get('hallucination_count')}; "
        f"gate coverage totals {inc.get('gate_coverage_total')} vs {chal.get('gate_coverage_total')}; "
        f"objective pair wins {wins.get('incumbent', 0)} incumbent, "
        f"{wins.get('challenger', 0)} challenger, {wins.get('tie', 0)} ties."
    )


__all__ = [
    "RULE",
    "decide_store",
    "gate_bind_at_session",
    "readout_summary",
    "run_assessment",
    "score_memo_objective",
    "write_assessment",
]