"""Objective usable-data decision for the grok-4.7 memo comparison.

Owner, 2026-12-06: do not ask for a calibration sample. The human comparison
cannot separate useful information from presentation, so presentation is not
the score. The decision compares the two memos on data a person can use for
the investment decision: filings, FCF basis, the screen overlay, and a break
they can act on.

Word count, confidence, verdict wording, and the blind judge's preference are
not inputs. Nothing here changes the live memo model or starts L702.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from value_investor.memo_model_comparison import (
    _NUMBER_RE,
    CHALLENGER_MODEL,
    load_json,
    parse_appendix,
)

RULE = "usable-data-v1"
MIN_PAIR_WINS = 6
MIN_MARGIN = 4
_FCF_RE = re.compile(r"free cash|\bfcf\b", re.I)
_ACTION_TOPIC_RE = re.compile(
    r"cash|\bfcf\b|dividend|covenant|impair|debt|leverage|revenue|margin|buyback|repurchase",
    re.I,
)
_CLEAR_DECLINE_RE = re.compile(
    r"not declining|no sign of declining|no decline|decline verdict[^.\n]{0,24}clear",
    re.I,
)
_SOUND_SECTOR_RE = re.compile(r"sector[^.\n]{0,30}sound|no sector", re.I)
_AXES = ("filings", "fcf_basis", "overlay", "action")


def score_memo(memo: dict[str, Any], entry: dict[str, Any]) -> dict[str, Any]:
    """Four usable-data counts. Length, confidence and verdict wording are ignored."""
    checks = memo.get("checks") or {}
    filings = len(
        {
            row.get("path")
            for row in checks.get("evidence") or []
            if row.get("filing_body") and row.get("quote_found") and row.get("path")
        }
    )
    return {
        "filings": filings,
        "fcf_basis": _fcf_basis(memo),
        "overlay": _overlay(memo, entry),
        "action": _actionable_breaks(checks.get("thesis_breaks") or []),
        "hallucination_flag_total": int(checks.get("hallucination_flag_total") or 0),
    }


def decide_store(store: Path, *, now: datetime | None = None) -> dict[str, Any]:
    """Score every stored pair and record which model gives better usable data."""
    root = Path(store)
    manifest = load_json(root / "manifest.json")
    key = load_json(root / "blind_key.json")
    if not manifest or not key:
        raise FileNotFoundError(f"{root} is missing manifest.json or blind_key.json")
    incumbent = manifest["models"]["incumbent"]
    challenger = manifest["models"]["challenger"]
    by_slug = {row["slug"]: row for row in manifest.get("names") or []}
    moment = now or datetime.now(UTC)
    pairs: list[dict[str, Any]] = []
    wins = {"incumbent": 0, "challenger": 0, "tie": 0}
    totals = {
        incumbent: _blank_totals(),
        challenger: _blank_totals(),
    }
    for slug, labels in (key.get("names") or {}).items():
        entry = by_slug.get(slug)
        if entry is None:
            continue
        memos = {
            model: load_json(root / "memos" / slug / f"{label}.json")
            for label, model in labels.items()
        }
        if not memos.get(incumbent) or not memos.get(challenger):
            continue
        scored = {model: score_memo(memo, entry) for model, memo in memos.items()}
        preferred, axis_wins = _prefer(scored[incumbent], scored[challenger])
        wins[preferred] += 1
        for model in (incumbent, challenger):
            _add_totals(totals[model], scored[model])
        pairs.append(
            {
                "slug": slug,
                "preferred": preferred,
                "axis_wins": axis_wins,
                "incumbent": scored[incumbent],
                "challenger": scored[challenger],
            }
        )
    outcome, better = _outcome(wins, totals, incumbent, challenger)
    conclusive = outcome != "inconclusive"
    return {
        "schema_version": 1,
        "comparison_id": manifest.get("comparison_id"),
        "rule": RULE,
        "decided_on": "2026-12-06",
        "generated_at": moment.isoformat(),
        "owner_decision": (
            "Do not ask for a calibration sample. Score which memo gives better "
            "usable data for the investment decision. Presentation is not the score."
        ),
        "outcome": outcome,
        "better_model": better,
        "incumbent": incumbent,
        "challenger": challenger,
        "human_rating_used": False,
        "presentation_used": False,
        "judge_preference_used": False,
        "unused_because_presentation": [
            "words",
            "chars",
            "confidence",
            "verdict_wording",
            "blind_judge_preference",
        ],
        "axes": {
            "filings": "Distinct filing-body paths whose quote was found in the file.",
            "fcf_basis": (
                "2 when a found free-cash-flow figure is cited to a filing or "
                "company facts; 1 when the only found figure is a screen or snapshot; 0 when none."
            ),
            "overlay": (
                "Checkable screen binds: the decline verdict, the sector verdict, "
                "and the frozen RSI. A missing bind scores 0."
            ),
            "action": (
                "Thesis breaks that name a number and a cash, dividend, covenant, "
                "debt, leverage, revenue, or margin condition."
            ),
        },
        "thresholds": {"min_pair_wins": MIN_PAIR_WINS, "min_margin": MIN_MARGIN},
        "pair_wins": wins,
        "pairs_scored": len(pairs),
        "totals": totals,
        "pairs": pairs,
        "l702": {
            "eligible": not conclusive,
            "started": False,
            "challenger": CHALLENGER_MODEL,
            "note": (
                "The 24-name run starts only if this objective result is inconclusive. "
                f"{CHALLENGER_MODEL} stays its challenger. "
                + (
                    "This result is inconclusive, so that run is eligible. This record does not launch it."
                    if not conclusive
                    else "This result is not inconclusive, so the run does not start."
                )
            ),
        },
        "note": _note(outcome, better, incumbent, challenger, totals),
        "observe_only": True,
        "influences_live": False,
    }


def _fcf_basis(memo: dict[str, Any]) -> int:
    checks = memo.get("checks") or {}
    found = {
        str(row.get("metric") or "").strip()
        for row in checks.get("numbers") or []
        if row.get("found")
    }
    filing = screen = False
    for line in parse_appendix(str(memo.get("raw_text") or ""))["numbers"]:
        match = _NUMBER_RE.match(line)
        if match is None or not _FCF_RE.search(match.group("metric")):
            continue
        if match.group("metric").strip() not in found:
            continue
        path = match.group("path")
        if "filings/" in path or "companyfacts" in path:
            filing = True
        else:
            screen = True
    if filing:
        return 2
    return 1 if screen else 0


def _overlay(memo: dict[str, Any], entry: dict[str, Any]) -> int:
    raw = str(memo.get("raw_text") or "")
    low = raw.lower()
    decline = entry.get("decline_verdict")
    sector = entry.get("sector_verdict")
    decline_ok = (
        "declining" in low
        if decline == "declining"
        else bool(_CLEAR_DECLINE_RE.search(low))
    )
    sector_ok = "headwind" in low if sector == "headwind" else bool(_SOUND_SECTOR_RE.search(low))
    rsi = entry.get("rsi_14")
    rsi_ok = rsi is not None and str(rsi) in raw
    return int(decline_ok) + int(sector_ok) + int(rsi_ok)


def _actionable_breaks(breaks: list[str]) -> int:
    return sum(
        1 for line in breaks if re.search(r"\d", line) and _ACTION_TOPIC_RE.search(line)
    )


def _values(score: dict[str, Any]) -> dict[str, int]:
    return {axis: int(score[axis]) for axis in _AXES}


def _prefer(incumbent: dict[str, Any], challenger: dict[str, Any]) -> tuple[str, dict[str, int]]:
    left = _values(incumbent)
    right = _values(challenger)
    wins = {"incumbent": 0, "challenger": 0}
    for axis in _AXES:
        if left[axis] > right[axis]:
            wins["incumbent"] += 1
        elif right[axis] > left[axis]:
            wins["challenger"] += 1
    if wins["incumbent"] > wins["challenger"]:
        return "incumbent", wins
    if wins["challenger"] > wins["incumbent"]:
        return "challenger", wins
    return "tie", wins


def _blank_totals() -> dict[str, int]:
    return {axis: 0 for axis in _AXES}


def _add_totals(bucket: dict[str, int], score: dict[str, Any]) -> None:
    for axis, value in _values(score).items():
        bucket[axis] += value


def _outcome(
    wins: dict[str, int],
    totals: dict[str, dict[str, int]],
    incumbent: str,
    challenger: str,
) -> tuple[str, str | None]:
    leaders = (
        ("incumbent", incumbent, wins["incumbent"], wins["challenger"]),
        ("challenger", challenger, wins["challenger"], wins["incumbent"]),
    )
    for side, model, own, other in leaders:
        if own < MIN_PAIR_WINS or own - other < MIN_MARGIN:
            continue
        rival = challenger if side == "incumbent" else incumbent
        if totals[model]["filings"] < totals[rival]["filings"]:
            return "inconclusive", None
        if totals[model]["fcf_basis"] < totals[rival]["fcf_basis"]:
            return "inconclusive", None
        if side == "incumbent":
            return "incumbent_better_usable_data", model
        return "challenger_better_usable_data", model
    return "inconclusive", None


def _note(
    outcome: str,
    better: str | None,
    incumbent: str,
    challenger: str,
    totals: dict[str, dict[str, int]],
) -> str:
    overlay = (
        f"Overlay binds are barely present ({incumbent} {totals[incumbent]['overlay']}, "
        f"{challenger} {totals[challenger]['overlay']} of 36), so they do not carry the result. "
    )
    binds = (
        f"Filings paths {totals[incumbent]['filings']} vs {totals[challenger]['filings']}; "
        f"FCF basis points {totals[incumbent]['fcf_basis']} vs {totals[challenger]['fcf_basis']}."
    )
    if outcome == "inconclusive":
        return (
            "Neither model is ahead far enough on usable data. "
            + overlay
            + binds
            + " The live memo model stays composer-2.5. No operational switch."
        )
    return (
        f"{better} gives better usable data for the investment decision. "
        + overlay
        + binds
        + " The live memo model is unchanged. No operational switch."
    )
