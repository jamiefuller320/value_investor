"""Observe-only scorer for research-memo Call63 versus matched excess (memo-call-v0).

Scores strategy-book primary entry-rule candidates against forward matched excess
at 20 and 63 chart sessions after the fill. ``influences_live`` is false. Does not
change fills, gates, memos, rememo, or ingest.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import statistics
from bisect import bisect_left, bisect_right
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from value_investor.research.timeline import (
    ResearchRevisionMeta,
    list_revision_metas,
    load_revision,
)
from value_investor.research.verdict import coerce_research_verdict
from value_investor.storage import read_json, resolve_json_path, write_json
from value_investor.strategy_book_memo_ranking_shadow import collect_candidates
from value_investor.strategy_book_observe import entry_week
from value_investor.strategy_book_replay import _chart_file, _read_chart
from value_investor.strategy_book_rules import (
    BASKET_MIN_NAMES,
    MEMO_MAX_AGE_DAYS,
    OBSERVE_STORE_NAME,
    UnknownMarketClose,
    VALUE_SET_SIGNALS,
    session_close,
)
from value_investor.strategy_book_score_lab import spearman
from value_investor.strategy_book_signals import (
    history_dir_for,
    newest_screen_run,
    parse_day,
    repo_paths,
    research_root_for,
    screen_rows,
)

EPOCH_ID = "memo-call-v0"
SEALED_AT = "2026-12-19"

LEARNING_QUESTION = (
    "Do research memos' 63-session relative calls (Call63) on strategy-book "
    "entry-rule candidates rank those names' subsequent matched excess, so that "
    "names called outperform beat names called underperform?"
)

CALL_POINTS: dict[str, int] = {
    "strong_outperform": 2,
    "outperform": 1,
    "inline": 0,
    "underperform": -1,
    "strong_underperform": -2,
}

VERDICT_POINTS: dict[str, float] = {
    "accumulate": 3.0,
    "neutral": 2.0,
    "caution": 1.0,
    "pass": 0.0,
}

ALLOWED_CALLS = frozenset(CALL_POINTS)

RULES: dict[str, Any] = {
    "epoch_id": EPOCH_ID,
    "candidate_definition": (
        "strategy_book primary entry-rule hits on buy-tier names: filled, "
        "skipped-because-full, and gate-rejected (same enumeration as "
        "strategy_book_memo_ranking_shadow.collect_candidates)"
    ),
    "call_cutoff": "latest research revision at or before fill-session close; "
    f"memo updated_at within {MEMO_MAX_AGE_DAYS} calendar days before that close",
    "memo_field": "research_call_63",
    "horizons_sessions": [20, 63],
    "outcome": (
        "gross return from fill close to horizon close minus equal-weight "
        "buy-tier basket gross over the same sessions (whole-screen fallback "
        f"when buy-tier count < {BASKET_MIN_NAMES})"
    ),
    "readout_gate": {
        "min_matured_63": 200,
        "min_iso_weeks": 12,
        "min_top_group": 30,
        "min_bottom_group": 30,
    },
    "bootstrap_seed": 20261219,
    "bootstrap_draws": 10000,
    "bootstrap_interval": 0.9,
    "coverage_warn_after": "2026-12-28",
    "coverage_warn_share": 0.8,
}

STORE_NAME = "strategy_book_memo_calls.json"
LEDGER_NAME = "strategy_book_memo_calls_ledger.jsonl"
OPS_DOC = "docs/ops/strategy-book-memo-calls.md"
STALE_AFTER = timedelta(days=5)

TITLE_REFRESHED = "Strategy book memo calls refreshed"
TITLE_FAILED = "Strategy book memo calls failed"
TITLE_COVERAGE = "Strategy book memo calls coverage low"

TOP_CALLS = frozenset({"strong_outperform", "outperform"})
BOTTOM_CALLS = frozenset({"underperform", "strong_underperform"})


def rules_sha256() -> str:
    blob = json.dumps(RULES, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _aware(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        day = parse_day(text)
        if day is None:
            return None
        parsed = datetime.combine(day, datetime.min.time(), tzinfo=UTC)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _iso(value: Any) -> str:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value or "")[:10]


def _finite(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in {float("inf"), float("-inf")}:
        return None
    return number


def _revision_id_time(revision_id: str) -> datetime | None:
    text = str(revision_id or "").strip()
    if len(text) < 16:
        return None
    try:
        parsed = datetime.strptime(text[:15], "%Y%m%dT%H%M%S")
    except ValueError:
        return None
    return parsed.replace(tzinfo=UTC)


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def coerce_call63(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip().lower()
    if not text or text in {"none", "null"}:
        return None
    return text if text in ALLOWED_CALLS else None


@dataclass(frozen=True)
class ResolvedMemo:
    call: str | None
    verdict: str | None
    confidence: float | None
    memo_quality_grade: str | None
    revision_path: str
    revision_sha256: str
    cutoff: str
    updated_at: str | None


def resolve_memo_at_cutoff(
    ticker_dir: Path,
    cutoff: datetime,
) -> ResolvedMemo | None:
    """Latest revision at or before ``cutoff`` with a fresh enough ``updated_at``."""
    if cutoff.tzinfo is None:
        cutoff = cutoff.replace(tzinfo=UTC)
    metas = list_revision_metas(ticker_dir)
    eligible: list[tuple[datetime, ResearchRevisionMeta]] = []
    for meta in metas:
        stamp = _aware(meta.as_of) or _revision_id_time(meta.revision_id)
        if stamp is None or stamp > cutoff:
            continue
        eligible.append((stamp, meta))
    chosen_meta: ResearchRevisionMeta | None = None
    chosen_stamp: datetime | None = None
    if eligible:
        chosen_stamp, chosen_meta = max(eligible, key=lambda item: item[0])
    else:
        legacy = ticker_dir / "research.json"
        if legacy.is_file():
            try:
                payload = read_json(legacy)
            except (OSError, ValueError, TypeError):
                payload = None
            if isinstance(payload, dict):
                updated = _aware(payload.get("updated_at"))
                if updated is not None and updated <= cutoff:
                    age_days = (cutoff.date() - updated.date()).days
                    if age_days <= MEMO_MAX_AGE_DAYS:
                        path_text = str(legacy)
                        return ResolvedMemo(
                            call=coerce_call63(payload.get("research_call_63")),
                            verdict=coerce_research_verdict(payload.get("research_verdict")),
                            confidence=_finite(payload.get("research_confidence")),
                            memo_quality_grade=_memo_grade(payload),
                            revision_path=path_text,
                            revision_sha256=_file_sha256(legacy),
                            cutoff=cutoff.isoformat(),
                            updated_at=updated.isoformat(),
                        )
        return None
    assert chosen_meta is not None
    revision = load_revision(ticker_dir, chosen_meta.revision_id)
    if revision is None:
        return None
    path = resolve_json_path(ticker_dir / "revisions" / f"{chosen_meta.revision_id}.json")
    if path is None:
        return None
    doc = revision.document
    updated = _aware(doc.get("updated_at")) or chosen_stamp
    if updated is None or updated > cutoff:
        return None
    if (cutoff.date() - updated.date()).days > MEMO_MAX_AGE_DAYS:
        return None
    return ResolvedMemo(
        call=coerce_call63(doc.get("research_call_63")),
        verdict=coerce_research_verdict(doc.get("research_verdict")),
        confidence=_finite(doc.get("research_confidence")),
        memo_quality_grade=_memo_grade(doc),
        revision_path=str(path),
        revision_sha256=_file_sha256(path),
        cutoff=cutoff.isoformat(),
        updated_at=updated.isoformat() if updated else None,
    )


def _memo_grade(doc: dict[str, Any]) -> str | None:
    mq = doc.get("memo_quality")
    if not isinstance(mq, dict):
        return None
    grade = str(mq.get("grade") or "").strip().lower()
    return grade or None


class _ChartCache:
    def __init__(self, charts_dir: Path) -> None:
        self.charts_dir = charts_dir
        self._cache: dict[str, tuple[list[date], list[float]] | None] = {}

    def load(self, ticker: str) -> tuple[list[date], list[float]] | None:
        key = ticker.strip().upper()
        if key not in self._cache:
            path = _chart_file(self.charts_dir, key)
            if path is None:
                self._cache[key] = None
            else:
                parsed = _read_chart(path)
                if parsed is None:
                    self._cache[key] = None
                else:
                    sessions, closes, _h, _l = parsed
                    self._cache[key] = (sessions, closes)
        return self._cache[key]


def _close_on(calendar: list[date], closes: list[float], session: date) -> float | None:
    index = bisect_left(calendar, session)
    if index >= len(calendar) or calendar[index] != session:
        return None
    price = _finite(closes[index])
    if price is None or price <= 0:
        return None
    return price


def _session_offset(calendar: list[date], fill: date, offset: int) -> date | None:
    index = bisect_left(calendar, fill)
    if index >= len(calendar) or calendar[index] != fill:
        return None
    target = index + offset
    if target >= len(calendar):
        return None
    return calendar[target]


def _next_session(calendar: list[date], signal: date) -> date | None:
    index = bisect_right(calendar, signal)
    if index >= len(calendar):
        return None
    return calendar[index]


def _buy_tier_tickers(
    market: str,
    signal_session: date,
    paths,
    *,
    screen_cache: dict[tuple[str, date], dict[str, dict[str, Any]]],
) -> tuple[list[str], list[str]]:
    key = (market, signal_session)
    if key not in screen_cache:
        hist = history_dir_for(paths, market)
        _path, payload, _day = newest_screen_run(hist, signal_session)
        screen_cache[key] = screen_rows(payload)
    rows = screen_cache[key]
    screened: list[str] = []
    buy_tier: list[str] = []
    for ticker, row in rows.items():
        screened.append(ticker)
        signal = str(row.get("signal") or row.get("recommendation") or "").strip()
        if signal in VALUE_SET_SIGNALS:
            buy_tier.append(ticker)
    return buy_tier, screened


def matched_excess_gross(
    *,
    charts: _ChartCache,
    market: str,
    signal_session: date,
    fill_session: date,
    horizon_session: date,
    name_ticker: str,
    paths,
    screen_cache: dict[tuple[str, date], dict[str, dict[str, Any]]],
) -> tuple[float | None, dict[str, Any]]:
    name_chart = charts.load(name_ticker)
    if name_chart is None:
        return None, {"reason": "no_name_chart"}
    calendar, closes = name_chart
    entry_px = _close_on(calendar, closes, fill_session)
    exit_px = _close_on(calendar, closes, horizon_session)
    if entry_px is None or exit_px is None:
        return None, {"reason": "missing_name_close"}
    episode_gross = exit_px / entry_px - 1.0
    buy_tier, screened = _buy_tier_tickers(market, signal_session, paths, screen_cache=screen_cache)
    chosen = buy_tier
    source = "buy_tier"
    if len(chosen) < BASKET_MIN_NAMES:
        chosen = screened
        source = "whole_screen"
    grosses: list[float] = []
    members: list[dict[str, Any]] = []
    for ticker in chosen:
        if ticker.upper() == name_ticker.upper():
            continue
        chart = charts.load(ticker)
        if chart is None:
            continue
        cal, cls = chart
        start_px = _close_on(cal, cls, fill_session)
        end_px = _close_on(cal, cls, horizon_session)
        if start_px is None or end_px is None:
            continue
        gross = end_px / start_px - 1.0
        grosses.append(gross)
        members.append({"ticker": ticker, "gross": gross})
    detail: dict[str, Any] = {
        "source": source,
        "count": len(grosses),
        "fallback": source == "whole_screen",
        "members": members,
    }
    if not grosses:
        return None, detail
    basket_gross = statistics.fmean(grosses)
    detail["episode_gross"] = episode_gross
    detail["basket_gross"] = basket_gross
    return episode_gross - basket_gross, detail


def _candidate_key(row: dict[str, Any]) -> tuple[str, str, str]:
    return (
        str(row.get("market") or ""),
        str(row.get("ticker") or ""),
        _iso(row.get("session")),
    )


def _ledger_key(row: dict[str, Any]) -> tuple[str, str, str]:
    return (
        str(row.get("market") or ""),
        str(row.get("ticker") or ""),
        _iso(row.get("signal_session")),
    )


def load_ledger(path: Path) -> dict[tuple[str, str, str], dict[str, Any]]:
    found: dict[tuple[str, str, str], dict[str, Any]] = {}
    if not path.is_file():
        return found
    for line in path.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if not text:
            continue
        try:
            row = json.loads(text)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict):
            found[_ledger_key(row)] = row
    return found


def append_ledger(path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n")


def _spread(values_top: list[float], values_bottom: list[float]) -> float | None:
    if not values_top or not values_bottom:
        return None
    return statistics.fmean(values_top) - statistics.fmean(values_bottom)


def bootstrap_spread_interval(
    rows: list[dict[str, Any]],
    *,
    horizon: int,
    outcome_key: str,
    point_key: str,
    top_values: frozenset[Any],
    bottom_values: frozenset[Any],
    seed: int,
    draws: int,
) -> dict[str, Any]:
    """Block bootstrap of top-minus-bottom mean spread over ISO entry weeks."""
    by_week: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        week = str(row.get("entry_week") or "")
        if not week:
            continue
        excess = row.get(outcome_key)
        if excess is None:
            continue
        by_week[week].append(row)
    keys = sorted(by_week)
    if not keys or draws < 1:
        return {"spread": None, "interval": None, "draws": draws}
    rng = random.Random(seed)
    spreads: list[float] = []
    for _ in range(draws):
        top: list[float] = []
        bottom: list[float] = []
        for _pick in range(len(keys)):
            week = keys[rng.randrange(len(keys))]
            for row in by_week[week]:
                point = row.get(point_key)
                value = _finite(row.get(outcome_key))
                if value is None:
                    continue
                if point in top_values:
                    top.append(value)
                elif point in bottom_values:
                    bottom.append(value)
        spread = _spread(top, bottom)
        if spread is not None:
            spreads.append(spread)
    if not spreads:
        return {"spread": None, "interval": None, "draws": draws}
    spreads.sort()
    low_index = int((1.0 - RULES["bootstrap_interval"]) / 2 * len(spreads))
    high_index = int((1.0 + RULES["bootstrap_interval"]) / 2 * len(spreads)) - 1
    observed_top = [
        _finite(row[outcome_key])
        for row in rows
        if row.get(point_key) in top_values and _finite(row.get(outcome_key)) is not None
    ]
    observed_bottom = [
        _finite(row[outcome_key])
        for row in rows
        if row.get(point_key) in bottom_values and _finite(row.get(outcome_key)) is not None
    ]
    return {
        "spread": _spread([v for v in observed_top if v is not None], [v for v in observed_bottom if v is not None]),
        "interval": [spreads[low_index], spreads[high_index]],
        "draws": draws,
        "n_top": len(observed_top),
        "n_bottom": len(observed_bottom),
    }


def _board_by_level(
    rows: list[dict[str, Any]],
    *,
    field: str,
    horizons: tuple[int, ...] = (20, 63),
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for level in sorted({str(row.get(field)) for row in rows if row.get(field) is not None}):
        subset = [row for row in rows if str(row.get(field)) == level]
        block: dict[str, Any] = {"n": len(subset)}
        for horizon in horizons:
            key = f"matched_excess_{horizon}"
            values = [_finite(row.get(key)) for row in subset]
            values = [v for v in values if v is not None]
            block[f"mean_{horizon}"] = statistics.fmean(values) if values else None
            block[f"median_{horizon}"] = statistics.median(values) if values else None
        out[level] = block
    return out


def _weekly_spearman(
    rows: list[dict[str, Any]],
    *,
    point_key: str,
    outcome_key: str,
) -> float | None:
    by_week: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for row in rows:
        week = str(row.get("entry_week") or "")
        xs = _finite(row.get(point_key))
        ys = _finite(row.get(outcome_key))
        if not week or xs is None or ys is None:
            continue
        by_week[week].append((xs, ys))
    rhos: list[float] = []
    for pairs in by_week.values():
        if len(pairs) < 3:
            continue
        rho = spearman([p[0] for p in pairs], [p[1] for p in pairs])
        if rho is not None:
            rhos.append(rho)
    return statistics.fmean(rhos) if rhos else None


def readout_verdict(
  rows: list[dict[str, Any]],
  spread_63: dict[str, Any],
) -> str:
    gate = RULES["readout_gate"]
    matured = [
        row
        for row in rows
        if row.get("call") is not None and row.get("matched_excess_63") is not None
    ]
    weeks = {str(row.get("entry_week")) for row in matured if row.get("entry_week")}
    top_n = sum(1 for row in matured if row.get("call") in TOP_CALLS)
    bottom_n = sum(1 for row in matured if row.get("call") in BOTTOM_CALLS)
    if (
        len(matured) < int(gate["min_matured_63"])
        or len(weeks) < int(gate["min_iso_weeks"])
        or top_n < int(gate["min_top_group"])
        or bottom_n < int(gate["min_bottom_group"])
    ):
        return "awaiting_data"
    interval = spread_63.get("interval")
    if not isinstance(interval, list) or len(interval) != 2:
        return "awaiting_data"
    low, high = float(interval[0]), float(interval[1])
    if low > 0:
        return "calls_discriminate"
    if high < 0:
        return "calls_inverted"
    return "no_discrimination"


def build_scored_rows(
    candidates: list[dict[str, Any]],
    *,
    repo_root: Path,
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
        fill = parse_day(candidate.get("fill_session"))
        name_chart = charts.load(ticker)
        if fill is None and name_chart is not None:
            fill = _next_session(name_chart[0], signal)
        if fill is None:
            continue
        try:
            cutoff = session_close(market, fill)
        except UnknownMarketClose:
            continue
        research_dir = research_root_for(paths, market) / ticker
        memo = resolve_memo_at_cutoff(research_dir, cutoff)
        key = _candidate_key(candidate)
        ledger_row = ledger.get(
            (market, ticker, _iso(candidate.get("session"))),
        )
        if memo is not None and memo.call is not None and ledger_row is None:
            ledger_row = {
                "market": market,
                "ticker": ticker,
                "signal_session": _iso(candidate.get("session")),
                "fill_session": fill.isoformat(),
                "disposition": candidate.get("disposition"),
                "call": memo.call,
                "call_points": CALL_POINTS.get(memo.call),
                "research_verdict": memo.verdict,
                "research_confidence": memo.confidence,
                "memo_quality_grade": memo.memo_quality_grade,
                "revision_path": memo.revision_path,
                "revision_sha256": memo.revision_sha256,
                "cutoff": memo.cutoff,
                "recorded_at": _utcnow().isoformat(),
            }
            ledger_appends.append(ledger_row)
            ledger[(market, ticker, _iso(candidate.get("session")))] = ledger_row
        elif ledger_row is not None:
            memo_call = ledger_row.get("call")
            memo = ResolvedMemo(
                call=coerce_call63(memo_call),
                verdict=coerce_research_verdict(ledger_row.get("research_verdict")),
                confidence=_finite(ledger_row.get("research_confidence")),
                memo_quality_grade=ledger_row.get("memo_quality_grade"),
                revision_path=str(ledger_row.get("revision_path") or ""),
                revision_sha256=str(ledger_row.get("revision_sha256") or ""),
                cutoff=str(ledger_row.get("cutoff") or ""),
                updated_at=None,
            )

        row: dict[str, Any] = {
            "market": market,
            "ticker": ticker,
            "signal_session": _iso(candidate.get("session")),
            "fill_session": fill.isoformat(),
            "entry_week": entry_week(fill),
            "disposition": candidate.get("disposition"),
            "call": memo.call if memo else None,
            "call_points": CALL_POINTS.get(memo.call) if memo and memo.call else None,
            "research_verdict": memo.verdict if memo else None,
            "verdict_points": VERDICT_POINTS.get(memo.verdict) if memo and memo.verdict in VERDICT_POINTS else None,
            "research_confidence": memo.confidence if memo else None,
            "memo_quality_grade": memo.memo_quality_grade if memo else None,
        }
        if name_chart is None:
            for horizon in horizons:
                row[f"matched_excess_{horizon}"] = None
                row[f"outcome_{horizon}"] = "pending"
            scored.append(row)
            continue
        calendar, _closes = name_chart
        for horizon in horizons:
            horizon_day = _session_offset(calendar, fill, horizon)
            if horizon_day is None:
                row[f"matched_excess_{horizon}"] = None
                row[f"outcome_{horizon}"] = "pending"
                continue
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
            row[f"matched_excess_{horizon}"] = excess
            row[f"outcome_{horizon}"] = "matured" if excess is not None else "pending"
        scored.append(row)
    return scored, ledger_appends


def build_boards(rows: list[dict[str, Any]]) -> dict[str, Any]:
    with_call = [row for row in rows if row.get("call") is not None]
    matured_63 = [
        row for row in with_call if row.get("outcome_63") == "matured" and row.get("matched_excess_63") is not None
    ]
    seed = int(RULES["bootstrap_seed"])
    draws = int(RULES["bootstrap_draws"])

    call_spread_63 = bootstrap_spread_interval(
        matured_63,
        horizon=63,
        outcome_key="matched_excess_63",
        point_key="call",
        top_values=TOP_CALLS,
        bottom_values=BOTTOM_CALLS,
        seed=seed,
        draws=draws,
    )
    call_spread_20 = bootstrap_spread_interval(
        [row for row in with_call if row.get("outcome_20") == "matured"],
        horizon=20,
        outcome_key="matched_excess_20",
        point_key="call",
        top_values=TOP_CALLS,
        bottom_values=BOTTOM_CALLS,
        seed=seed + 1,
        draws=draws,
    )

    verdict_rows = [row for row in matured_63 if row.get("verdict_points") is not None]
    confidence_rows = [row for row in matured_63 if row.get("research_confidence") is not None]
    conf_values = sorted(_finite(row["research_confidence"]) for row in confidence_rows)
    conf_median = statistics.median(conf_values) if conf_values else None
    conf_top = frozenset({"high_confidence"})
    conf_bottom = frozenset({"low_confidence"})
    if conf_median is not None:
        for row in confidence_rows:
            value = _finite(row.get("research_confidence"))
            if value is None:
                continue
            row["confidence_bucket"] = (
                "high_confidence" if value >= conf_median else "low_confidence"
            )

    by_market: dict[str, Any] = {}
    for market in sorted({str(row.get("market")) for row in with_call if row.get("market")}):
        subset = [row for row in with_call if row.get("market") == market]
        by_market[market] = {
            "by_call": _board_by_level(subset, field="call"),
            "spread_63": bootstrap_spread_interval(
                [r for r in subset if r.get("outcome_63") == "matured"],
                horizon=63,
                outcome_key="matched_excess_63",
                point_key="call",
                top_values=TOP_CALLS,
                bottom_values=BOTTOM_CALLS,
                seed=seed + 2,
                draws=draws,
            ),
        }

    by_grade: dict[str, Any] = {}
    for grade in sorted(
        {str(row.get("memo_quality_grade")) for row in with_call if row.get("memo_quality_grade")}
    ):
        subset = [row for row in with_call if str(row.get("memo_quality_grade")) == grade]
        by_grade[grade] = _board_by_level(subset, field="call")

    return {
        "by_call": _board_by_level(with_call, field="call"),
        "call_spread": {
            "primary_horizon": 63,
            "early_horizon": 20,
            "sessions_63": call_spread_63,
            "sessions_20": call_spread_20,
            "spearman_call_vs_63": _weekly_spearman(
                matured_63, point_key="call_points", outcome_key="matched_excess_63"
            ),
        },
        "verdict": {
            "by_verdict": _board_by_level(verdict_rows, field="research_verdict"),
            "spread_63": bootstrap_spread_interval(
                verdict_rows,
                horizon=63,
                outcome_key="matched_excess_63",
                point_key="research_verdict",
                top_values=frozenset({"accumulate", "neutral"}),
                bottom_values=frozenset({"caution", "pass"}),
                seed=seed + 3,
                draws=draws,
            ),
            "spearman_verdict_vs_63": _weekly_spearman(
                verdict_rows, point_key="verdict_points", outcome_key="matched_excess_63"
            ),
        },
        "confidence": {
            "median_split": conf_median,
            "spread_63": bootstrap_spread_interval(
                confidence_rows,
                horizon=63,
                outcome_key="matched_excess_63",
                point_key="confidence_bucket",
                top_values=conf_top,
                bottom_values=conf_bottom,
                seed=seed + 4,
                draws=draws,
            ),
            "spearman_confidence_vs_63": _weekly_spearman(
                confidence_rows, point_key="research_confidence", outcome_key="matched_excess_63"
            ),
        },
        "by_memo_quality_grade": by_grade,
        "by_market": by_market,
        "readout": readout_verdict(matured_63, call_spread_63),
    }


def _counts(rows: list[dict[str, Any]]) -> dict[str, Any]:
    candidates = len(rows)
    with_call = sum(1 for row in rows if row.get("call") is not None)
    pending_20 = sum(1 for row in rows if row.get("outcome_20") == "pending")
    pending_63 = sum(1 for row in rows if row.get("outcome_63") == "pending")
    matured_20 = sum(1 for row in rows if row.get("outcome_20") == "matured")
    matured_63 = sum(1 for row in rows if row.get("outcome_63") == "matured")
    return {
        "candidates": candidates,
        "with_call": with_call,
        "call_coverage_share": (with_call / candidates) if candidates else None,
        "pending_20": pending_20,
        "pending_63": pending_63,
        "matured_20": matured_20,
        "matured_63": matured_63,
    }


def _last_iso_week_coverage(rows: list[dict[str, Any]]) -> tuple[str | None, float | None]:
    weeks = sorted({str(row.get("entry_week")) for row in rows if row.get("entry_week")})
    if not weeks:
        return None, None
    last = weeks[-1]
    subset = [row for row in rows if row.get("entry_week") == last]
    if not subset:
        return last, None
    with_call = sum(1 for row in subset if row.get("call") is not None)
    return last, with_call / len(subset)


def store_path(repo_root: Path) -> Path:
    return repo_root / "docs" / "data" / STORE_NAME


def ledger_path(repo_root: Path) -> Path:
    return repo_root / "docs" / "data" / LEDGER_NAME


def refresh_memo_calls(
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

    candidates = collect_candidates(
        list(observe.get("events") or []),
        list(observe.get("episodes") or []),
        list(status.get("candidates") or []),
    )
    ledger_file = ledger_path(root)
    ledger = load_ledger(ledger_file)
    chart_cache = _ChartCache(charts)
    scored, ledger_appends = build_scored_rows(
        candidates,
        repo_root=root,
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
        payload = refresh_memo_calls(repo_root=root, now=moment, persist=persist)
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
    counts = payload.get("counts") if isinstance(payload.get("counts"), dict) else {}
    boards = payload.get("boards") if isinstance(payload.get("boards"), dict) else {}
    readout = boards.get("readout")
    coverage = counts.get("call_coverage_share")
    findings = [
        {
            "severity": "info",
            "category": "research",
            "title": TITLE_REFRESHED,
            "summary": (
                f"candidates {counts.get('candidates')} with_call {counts.get('with_call')} "
                f"coverage {coverage} readout {readout}. "
                "Observe-only; influences_live is false."
            ),
            "auto_fixable": False,
        }
    ]
    warn_after = parse_day(RULES.get("coverage_warn_after"))
    last_week, week_share = _last_iso_week_coverage(
        payload.get("candidates") if isinstance(payload.get("candidates"), list) else []
    )
    if (
        warn_after is not None
        and moment.date() >= warn_after
        and week_share is not None
        and week_share < float(RULES["coverage_warn_share"])
    ):
        findings.append(
            {
                "severity": "warn",
                "category": "research",
                "title": TITLE_COVERAGE,
                "summary": (
                    f"Last ISO entry week {last_week}: call coverage {week_share:.1%} "
                    f"is below {float(RULES['coverage_warn_share']):.0%}."
                ),
                "auto_fixable": False,
            }
        )
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Observe-only Call63 scoring for strategy-book candidates."
    )
    parser.add_argument("--repo-root", type=Path, default=Path())
    parser.add_argument(
        "--no-write",
        action="store_true",
        help="Build the store without writing files",
    )
    parser.add_argument("--json", action="store_true", help="Print full JSON store")
    args = parser.parse_args(argv)
    payload = refresh_memo_calls(repo_root=args.repo_root, persist=not args.no_write)
    if args.json:
        print(json.dumps(payload, indent=2, default=str))
    else:
        summary = {
            "counts": payload.get("counts"),
            "readout": (payload.get("boards") or {}).get("readout"),
            "wrote": not args.no_write,
        }
        print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())