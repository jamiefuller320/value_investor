"""Objective PIT assessment for the L703 shadow memo comparison (owner 2026-12-28).

Replaces the six-name owner calibration gate. Each pair is scored on committed filing
bodies, FCF basis, overlay binds and price data as of the signal session. Deterministic
checks only; no LLM extraction on this path.
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from value_investor import memo_model_comparison as mmc
from value_investor import memo_usable_data as mud
from value_investor.memo_model_comparison import (
    DECISION_RULE_VERSION,
    STRATEGY_BOOK_MEMO_RAISE_USD,
    WEEKLY_MEMO_HIGH,
    _label_of,
    decision_thresholds,
    estimated_memo_usd,
    load_json,
    parse_appendix,
)
from value_investor.memo_shadow_comparison import WORK_REL
from value_investor.memo_shadow_numeric import (
    combined_claim_accuracy,
    extract_numeric_claims,
    quote_claim_stats,
    verify_numeric_claims,
)
from value_investor.storage import write_json
from value_investor.strategy_book_signals import (
    GateHistory,
    evaluate_ticker,
    history_dir_for,
    newest_screen_run,
    parse_day,
    repo_paths,
    screen_rows,
)

RULE = "objective-data-shadow-v2"
_CHEAPNESS_RE = re.compile(
    r"composite|conviction|models?\s+passed|cheap|valuation|p/?e\b|ev/ebit|fcf\s*yield|margin of safety|strong_buy|strong buy",
    re.I,
)
_ACTION_TOPIC_RE = mud._ACTION_TOPIC_RE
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
    decline_raw = decline_detail.get("verdict")
    if decline_raw == "clear":
        decline_verdict = "clear"
    elif decline_raw:
        decline_verdict = "declining"
    else:
        decline_verdict = None
    screen_row = signal.screen_row or {}
    return {
        "decline_verdict": decline_verdict,
        "sector_verdict": sector_detail.get("sector_verdict"),
        "rsi_14": rsi_detail.get("rsi_14"),
        "composite_score": screen_row.get("composite_score") or screen_row.get("conviction_score"),
        "conviction_score": screen_row.get("conviction_score"),
        "data_quality_score": screen_row.get("data_quality_score"),
        "signal": str(screen_row.get("signal") or entry.get("signal") or ""),
        "models_passed": screen_row.get("models_passed"),
        "rsi_below_35": bool(getattr(checks.get("rsi_below_35"), "ok", False)),
    }


def score_memo_objective(
    memo: dict[str, Any],
    entry: dict[str, Any],
    *,
    sources_dir: Path,
    as_of: date,
) -> dict[str, Any]:
    """Per-memo objective scoring against frozen sources at the signal session."""
    raw = str(memo.get("raw_text") or "")
    checks = memo.get("checks") or {}
    quotes = quote_claim_stats(checks)
    claims = extract_numeric_claims(raw)
    numeric = verify_numeric_claims(claims, sources_dir=sources_dir)
    claim_accuracy = combined_claim_accuracy(
        quotes["quote_claim_accuracy"], numeric["numeric_claim_accuracy"]
    )
    usable = _usable_axes(memo, entry, numeric, sources_dir)
    gate = _gate_coverage(raw, entry)
    breaks = _actionable_breaks(raw)
    unsupported = int(numeric["unsupported_claims"]) + int(
        (checks.get("hallucination_flags") or {}).get("quote_not_found") or 0
    )
    return {
        "claim_accuracy": claim_accuracy,
        "quote_claim_accuracy": quotes["quote_claim_accuracy"],
        "numeric_claim_accuracy": numeric["numeric_claim_accuracy"],
        "claims_checked": int(numeric["claims_checked"]) + int(quotes["quotes_checked"]),
        "claims_supported": int(numeric["claims_supported"]) + int(quotes["quotes_supported"]),
        "unsupported_claims": unsupported,
        "quotes_checked": quotes["quotes_checked"],
        "quotes_supported": quotes["quotes_supported"],
        "numeric_claims_checked": numeric["claims_checked"],
        "numeric_claims_supported": numeric["claims_supported"],
        "numeric_claims": numeric["claims"][:12],
        "hallucination_count": unsupported,
        "fcf_basis": usable["fcf_basis"],
        "overlay_binds": usable["overlay_binds"],
        "actionable_breaks": breaks,
        "filing_bodies_cited": usable["filing_bodies_cited"],
        "gate_coverage": gate,
        "outcome_alignment": dict(_OUTCOME_PLACEHOLDER),
        "as_of": as_of.isoformat(),
    }


def _usable_axes(
    memo: dict[str, Any],
    entry: dict[str, Any],
    numeric: dict[str, Any],
    sources_dir: Path,
) -> dict[str, int]:
    checks = memo.get("checks") or {}
    filings = len(
        {
            row.get("path")
            for row in checks.get("evidence") or []
            if row.get("filing_body") and row.get("quote_found") and row.get("path")
        }
    )
    overlay = _overlay_score(str(memo.get("raw_text") or ""), entry)
    fcf = 0
    for row in numeric.get("claims") or []:
        metric = str(row.get("metric") or row.get("context") or "").lower()
        if "fcf" not in metric and "free cash" not in metric:
            continue
        if row.get("found") and row.get("path") and "filings/" in str(row["path"]):
            fcf = max(fcf, 2)
        elif row.get("found") and str(row.get("matched_in") or "").startswith("screening"):
            fcf = max(fcf, 1)
        elif row.get("found"):
            fcf = max(fcf, 1)
    if fcf == 0:
        fcf = mud.score_memo(memo, entry)["fcf_basis"]
    return {"filing_bodies_cited": filings, "fcf_basis": fcf, "overlay_binds": overlay}


def _overlay_score(raw: str, entry: dict[str, Any]) -> int:
    low = raw.lower()
    decline = entry.get("decline_verdict")
    sector = entry.get("sector_verdict")
    if decline == "declining":
        decline_ok = "declin" in low
    elif decline == "clear":
        decline_ok = bool(mud._CLEAR_DECLINE_RE.search(raw)) or "not declining" in low
    else:
        decline_ok = bool(mud._CLEAR_DECLINE_RE.search(raw))
    if sector == "headwind":
        sector_ok = "headwind" in low
    elif sector == "sound":
        sector_ok = bool(mud._SOUND_SECTOR_RE.search(raw)) or "no sector" in low
    else:
        sector_ok = bool(mud._SOUND_SECTOR_RE.search(raw))
    rsi = entry.get("rsi_14")
    rsi_ok = False
    if rsi is not None:
        rsi_ok = (
            str(rsi) in raw
            or f"{float(rsi):.1f}" in raw
            or (float(rsi) < 35 and ("rsi" in low and ("below 35" in low or "oversold" in low)))
        )
    elif entry.get("rsi_below_35"):
        rsi_ok = "rsi" in low and ("below 35" in low or "oversold" in low)
    return int(decline_ok) + int(sector_ok) + int(rsi_ok)


def _gate_coverage(raw: str, entry: dict[str, Any]) -> dict[str, Any]:
    low = raw.lower()
    decline = entry.get("decline_verdict")
    sector = entry.get("sector_verdict")
    if decline == "declining":
        decline_ok = "declin" in low
    elif decline == "clear":
        decline_ok = bool(mud._CLEAR_DECLINE_RE.search(raw)) or "not declining" in low
    else:
        decline_ok = "declin" in low or bool(mud._CLEAR_DECLINE_RE.search(raw))
    if sector == "headwind":
        sector_ok = "headwind" in low
    elif sector == "sound":
        sector_ok = bool(mud._SOUND_SECTOR_RE.search(raw)) or "no headwind" in low
    else:
        sector_ok = "sector" in low
    cheap_ok = bool(_CHEAPNESS_RE.search(raw))
    for token in (
        entry.get("composite_score"),
        entry.get("conviction_score"),
        entry.get("signal"),
        entry.get("models_passed"),
    ):
        if token is not None and str(token) in raw:
            cheap_ok = True
            break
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
            "conviction_score": entry.get("conviction_score"),
            "signal": entry.get("signal"),
        },
    }


def _actionable_breaks(raw: str) -> int:
    sections = parse_appendix(raw)
    lines = list(sections.get("thesis_breaks") or [])
    for line in raw.splitlines():
        if re.search(r"thesis|would (fail|break)|do-not-own|pass if", line, re.I) and re.search(
            r"\d", line
        ):
            lines.append(line)
    return sum(1 for line in lines if re.search(r"\d", line) and _ACTION_TOPIC_RE.search(line))


def _pair_points(incumbent: dict[str, Any], challenger: dict[str, Any]) -> tuple[float, float]:
    """Higher is better for each side."""

    def score(row: dict[str, Any]) -> float:
        acc = row.get("claim_accuracy")
        base = float(acc) if acc is not None else 0.0
        gate = int((row.get("gate_coverage") or {}).get("total") or 0)
        usable = (
            int(row.get("filing_bodies_cited") or 0)
            + int(row.get("fcf_basis") or 0)
            + int(row.get("overlay_binds") or 0)
            + int(row.get("actionable_breaks") or 0)
        )
        unsupported = int(row.get("unsupported_claims") or 0)
        return base * 10 + gate + usable * 0.25 - unsupported * 0.5

    return score(incumbent), score(challenger)


def _prefer_objective(incumbent: dict[str, Any], challenger: dict[str, Any]) -> str:
    left, right = _pair_points(incumbent, challenger)
    if right > left:
        return "challenger"
    if left > right:
        return "incumbent"
    return "tie"


def _ensure_sources(
    repo_root: Path, store: Path, slug: str, entry: dict[str, Any], status: dict[str, Any]
) -> Path:
    snap = mmc.work_dir(repo_root, WORK_REL) / slug / "sources"
    pair = (status.get("pairs") or {}).get(slug) or {}
    inputs = pair.get("inputs") or {}
    if snap.is_dir() and inputs.get("sha256"):
        digest = mmc.snapshot_digest(snap)
        if digest.get("sha256") == inputs.get("sha256"):
            return snap
    commit = inputs.get("git_commit")
    if not commit:
        return snap
    source = mmc._sources_for(entry, repo_root)
    mmc.restore_sources(repo_root, str(commit), source, snap)
    return snap


def run_assessment(repo_root: Path, store: Path, *, now: datetime | None = None) -> dict[str, Any]:
    root = Path(repo_root)
    manifest = load_json(store / "manifest.json")
    key = load_json(store / "blind_key.json")
    results = load_json(store / "results.json")
    status = load_json(store / "status.json") or {}
    if not manifest or not key or not results:
        raise FileNotFoundError("manifest.json, blind_key.json and results.json are required")
    incumbent = manifest["models"]["incumbent"]
    challenger = manifest["models"]["challenger"]
    by_slug = {row["slug"]: dict(row) for row in manifest.get("names") or []}
    moment = now or datetime.now(UTC)
    pairs: list[dict[str, Any]] = []
    totals = {incumbent: _blank_totals(), challenger: _blank_totals()}
    wins = {"incumbent": 0, "challenger": 0, "tie": 0}
    judged = {row["slug"] for row in results.get("names") or []}
    for slug in sorted(judged):
        labels = key["names"].get(slug)
        entry = by_slug.get(slug)
        if not labels or entry is None:
            continue
        enriched = {**entry, **gate_bind_at_session(root, entry)}
        as_of = parse_day(entry.get("session")) or date.today()
        sources_dir = _ensure_sources(root, store, slug, entry, status)
        scored: dict[str, dict[str, Any]] = {}
        for label, model in labels.items():
            memo = load_json(store / "memos" / slug / f"{label}.json")
            if memo:
                scored[model] = score_memo_objective(
                    memo, enriched, sources_dir=sources_dir, as_of=as_of
                )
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
        "schema_version": 2,
        "comparison_id": manifest.get("comparison_id"),
        "rule": RULE,
        "generated_at": moment.isoformat(),
        "owner_decision": (
            "Objective PIT assessment replaces owner calibration. Decide on accuracy, "
            "unsupported claims and gate coverage; blind LLM judge is reference only."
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
        "claim_accuracy_sum": 0.0,
        "claim_accuracy_n": 0,
        "claims_checked": 0,
        "claims_supported": 0,
        "unsupported_claims": 0,
        "gate_coverage_total": 0,
        "filing_bodies_cited": 0,
        "fcf_basis": 0,
        "overlay_binds": 0,
        "actionable_breaks": 0,
    }


def _add_totals(bucket: dict[str, Any], score: dict[str, Any]) -> None:
    acc = score.get("claim_accuracy")
    if acc is not None:
        bucket["claim_accuracy_sum"] += float(acc)
        bucket["claim_accuracy_n"] += 1
    bucket["claims_checked"] += int(score.get("claims_checked") or 0)
    bucket["claims_supported"] += int(score.get("claims_supported") or 0)
    bucket["unsupported_claims"] += int(score.get("unsupported_claims") or 0)
    bucket["gate_coverage_total"] += int((score.get("gate_coverage") or {}).get("total") or 0)
    bucket["filing_bodies_cited"] += int(score.get("filing_bodies_cited") or 0)
    bucket["fcf_basis"] += int(score.get("fcf_basis") or 0)
    bucket["overlay_binds"] += int(score.get("overlay_binds") or 0)
    bucket["actionable_breaks"] += int(score.get("actionable_breaks") or 0)


def _mean_accuracy(totals_row: dict[str, Any]) -> float | None:
    n = int(totals_row.get("claim_accuracy_n") or 0)
    if not n:
        return None
    return round(float(totals_row.get("claim_accuracy_sum") or 0) / n, 4)


def write_assessment(
    repo_root: Path, store: Path, *, now: datetime | None = None
) -> dict[str, Any]:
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
    objective = objective or load_json(store / "objective_assessment.json")
    if not objective or objective.get("rule") != RULE:
        raise FileNotFoundError("objective_assessment.json missing or stale; run objective --apply")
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
    pairs_scored = int(objective.get("pairs_scored") or 0)
    objective_complete = pairs_scored >= len(judged)
    obj_prefs = objective.get("pair_wins") or {}
    totals = objective.get("totals") or {}
    inc_t, chal_t = totals.get(incumbent) or {}, totals.get(challenger) or {}
    inc_acc, chal_acc = _mean_accuracy(inc_t), _mean_accuracy(chal_t)

    judge_prefs = {"challenger": 0, "incumbent": 0, "tie": 0}
    judge_gains: list[float] = []
    for slug, pair in judged.items():
        labels = key["names"][slug]
        side = mmc._side(labels, pair["preferred"], challenger)
        judge_prefs[side] += 1
        scores = pair["scores"]
        judge_gains.append(
            float(scores[_label_of(labels, challenger)]["total"])
            - float(scores[_label_of(labels, incumbent)]["total"])
        )

    per_memo = estimated_memo_usd(challenger)
    weekly = round(per_memo * WEEKLY_MEMO_HIGH, 2)
    complete = len(judged)

    def _not_worse(left: Any, right: Any) -> bool:
        if left is None or right is None:
            return True
        return float(right) >= float(left)

    checks = {
        "complete_pairs": {
            "value": complete,
            "need": f">= {min_complete} pairs scored",
            "ok": complete >= min_complete,
        },
        "objective_assessment": {
            "value": {"pairs_scored": pairs_scored, "judged_pairs": complete},
            "need": "every pair has objective_assessment rows",
            "ok": objective_complete,
        },
        "objective_pair_preference": {
            "value": obj_prefs,
            "need": (
                f"objective composite score wins: challenger >= {min_challenger}, "
                f"incumbent <= {max_incumbent}"
            ),
            "ok": obj_prefs.get("challenger", 0) >= min_challenger
            and obj_prefs.get("incumbent", 0) <= max_incumbent,
        },
        "claim_accuracy_not_worse": {
            "value": {incumbent: inc_acc, challenger: chal_acc},
            "need": "mean claim accuracy challenger >= incumbent (N/A excluded per memo)",
            "ok": _not_worse(inc_acc, chal_acc),
        },
        "unsupported_not_worse": {
            "value": {
                incumbent: inc_t.get("unsupported_claims"),
                challenger: chal_t.get("unsupported_claims"),
            },
            "need": "total unsupported claims challenger <= incumbent",
            "ok": int(chal_t.get("unsupported_claims") or 0)
            <= int(inc_t.get("unsupported_claims") or 0),
        },
        "gate_coverage_not_worse": {
            "value": {
                incumbent: inc_t.get("gate_coverage_total"),
                challenger: chal_t.get("gate_coverage_total"),
            },
            "need": "total gate coverage points challenger >= incumbent",
            "ok": int(chal_t.get("gate_coverage_total") or 0)
            >= int(inc_t.get("gate_coverage_total") or 0),
        },
        "weekly_cost_fits": {
            "value": {"per_memo_usd": per_memo, "weekly_high_usd": weekly},
            "need": f"{WEEKLY_MEMO_HIGH} memos a week <= ${STRATEGY_BOOK_MEMO_RAISE_USD:.0f}",
            "ok": weekly <= STRATEGY_BOOK_MEMO_RAISE_USD,
        },
    }
    deciding = [
        "complete_pairs",
        "objective_assessment",
        "objective_pair_preference",
        "claim_accuracy_not_worse",
        "unsupported_not_worse",
        "gate_coverage_not_worse",
        "weekly_cost_fits",
    ]
    if all(checks[name]["ok"] for name in deciding):
        outcome = "switch"
    elif complete >= min_complete and (
        obj_prefs.get("incumbent", 0) >= obj_prefs.get("challenger", 0)
        or not checks["unsupported_not_worse"]["ok"]
    ):
        outcome = "keep"
    else:
        outcome = "inconclusive_keep"

    failed = [name for name in deciding if not checks[name]["ok"]]
    reasons = [f"{name} failed" for name in failed]

    return {
        "schema_version": 2,
        "comparison_id": manifest["comparison_id"],
        "decision_rule_version": DECISION_RULE_VERSION,
        "decision_rule_variant": manifest.get("decision_rule_variant"),
        "objective_rule": RULE,
        "generated_at": moment.isoformat(),
        "outcome": outcome,
        "governing": "objective_data",
        "outcome_reasons": reasons or ["all objective deciding checks passed"],
        "human_rating_used": False,
        "judge_model": judge_results.get("judge_model"),
        "checks": checks,
        "objective_summary": {
            "pair_wins": obj_prefs,
            "totals": totals,
            "mean_claim_accuracy": {incumbent: inc_acc, challenger: chal_acc},
        },
        "blind_judge_reference": {
            "pair_preferences": judge_prefs,
            "mean_rubric_gain": round(sum(judge_gains) / len(judge_gains), 2)
            if judge_gains
            else None,
            "note": "Reference only; not used for decide_shadow outcome.",
        },
        "incumbent": incumbent,
        "challenger": challenger,
        "note": (
            "switch still needs owner approval and operational_switches row. "
            "keep / inconclusive_keep: composer-2.5 stays."
        ),
        "observe_only": True,
        "influences_live": False,
    }


def readout_summary(assessment: dict[str, Any]) -> str:
    wins = assessment.get("pair_wins") or {}
    totals = assessment.get("totals") or {}
    pairs = int(assessment.get("pairs_scored") or 0)
    keys = list(totals)
    inc = totals[keys[0]] if keys else {}
    chal = totals[keys[1]] if len(keys) > 1 else {}
    m_inc = _mean_accuracy(inc)
    m_chal = _mean_accuracy(chal)
    return (
        f"Objective {pairs} pairs: claims checked {inc.get('claims_checked')} vs "
        f"{chal.get('claims_checked')}; mean accuracy "
        f"{m_inc if m_inc is not None else 'N/A'} vs {m_chal if m_chal is not None else 'N/A'}; "
        f"unsupported {inc.get('unsupported_claims')} vs {chal.get('unsupported_claims')}; "
        f"gate coverage {inc.get('gate_coverage_total')} vs {chal.get('gate_coverage_total')}; "
        f"pair wins {wins}."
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
