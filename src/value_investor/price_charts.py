"""Compact price-chart payloads for dashboard popups (lifecycle + screener)."""

from __future__ import annotations

import datetime as dt
import logging
import re
from collections.abc import Collection, Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from value_investor.storage import (
    COMMITTED_HISTORY_DIR,
    history_snapshot_paths,
    read_json,
    write_json,
)

logger = logging.getLogger(__name__)

# 2y so SMA200 is formed at dual-horizon wider-TF left edge (Package M autopsy).
MAX_CHART_POINTS = 280
CHART_LOOKBACK_PERIOD = "2y"
# Calendar-day pad before assessment start so SMA200 warm-up is visible in clip.
CLIP_WARMUP_CALENDAR_DAYS = 220
BUY_TIER_SIGNALS = frozenset({"strong_buy", "buy"})
CROSSING_LEVEL_KEYS = (
    "core_limit",
    "tactical_limit",
    "stop_loss",
    "take_profit",
    "sma50",
    "sma200",
)
LEVEL_LABELS = {
    "last": "Last",
    "core_limit": "Core buy",
    "tactical_limit": "Tactical buy",
    "stop_loss": "Stop",
    "take_profit": "Target",
    "sma50": "SMA 50",
    "sma200": "SMA 200",
}


def slug_ticker(ticker: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", ticker)


def chart_filename(ticker: str) -> str:
    return f"{slug_ticker(ticker)}.json"


def _round_price(value: float | None) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if pd.isna(number):
        return None
    return round(number, 2)


def _downsample(series: pd.Series, *, max_points: int = MAX_CHART_POINTS) -> pd.Series:
    clean = series.dropna()
    if len(clean) <= max_points:
        return clean
    step = max(1, len(clean) // max_points)
    sampled = clean.iloc[::step]
    # Always keep the latest close.
    if sampled.index[-1] != clean.index[-1]:
        sampled = pd.concat([sampled, clean.iloc[[-1]]])
    return sampled


def _rolling_series_at(
    series: pd.Series,
    *,
    window: int,
    sample_index: pd.Index,
) -> list[float | None]:
    """Rolling mean on the full series, sampled at the same timestamps as closes."""
    clean = series.dropna()
    if clean.empty or window <= 0:
        return [None] * len(sample_index)
    rolling = clean.rolling(window).mean()
    values: list[float | None] = []
    for stamp in sample_index:
        if stamp not in rolling.index:
            values.append(None)
            continue
        raw = rolling.loc[stamp]
        if isinstance(raw, pd.Series):
            raw = raw.iloc[-1]
        if raw is None or pd.isna(raw):
            values.append(None)
        else:
            values.append(_round_price(float(raw)))
    return values


def _volume_at(volume: pd.Series | None, sample_index: pd.Index) -> list[float | None]:
    """Sample daily volume at the same timestamps as downsampled closes."""
    if volume is None:
        return [None] * len(sample_index)
    clean = volume.dropna()
    if clean.empty:
        return [None] * len(sample_index)
    values: list[float | None] = []
    for stamp in sample_index:
        if stamp not in clean.index:
            values.append(None)
            continue
        raw = clean.loc[stamp]
        if isinstance(raw, pd.Series):
            raw = raw.iloc[-1]
        if raw is None or pd.isna(raw):
            values.append(None)
            continue
        try:
            values.append(float(raw))
        except (TypeError, ValueError):
            values.append(None)
    return values


def _range_at(
    raw: pd.Series | None,
    *,
    scale: pd.Series,
    sample_index: pd.Index,
    closes: list[float],
    side: str,
) -> list[float | None]:
    """Daily high or low at the close timestamps, on the closes' price unit.

    ``scale`` is the per-date factor the close unit fix applied. A high below
    its close (or a low above it) is a Yahoo glitch; the close bounds it.
    """
    if raw is None:
        return [None] * len(sample_index)
    clean = raw.dropna()
    values: list[float | None] = []
    for stamp, close in zip(sample_index, closes, strict=True):
        if stamp not in clean.index:
            values.append(None)
            continue
        value = clean.loc[stamp]
        if isinstance(value, pd.Series):
            value = value.iloc[-1]
        factor = scale.get(stamp, 1.0)
        number = _round_price(float(value) * float(factor))
        if number is None:
            values.append(None)
            continue
        values.append(max(number, close) if side == "high" else min(number, close))
    return values


def levels_from_trade_plan(
    trade_plan: dict[str, Any] | None,
    *,
    last: float | None = None,
    sma50: float | None = None,
    sma200: float | None = None,
) -> dict[str, float | None]:
    plan = trade_plan or {}
    return {
        "last": _round_price(last),
        "sma50": _round_price(sma50),
        "sma200": _round_price(sma200),
        "core_limit": _round_price(plan.get("core_limit")),
        "tactical_limit": _round_price(plan.get("tactical_limit")),
        "stop_loss": _round_price(plan.get("tactical_stop_loss") or plan.get("stop_loss")),
        "take_profit": _round_price(plan.get("tactical_take_profit") or plan.get("take_profit")),
    }


def _as_date(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.lower() == "nan":
        return None
    return text[:10]


def trade_plan_from_signal_row(row: dict[str, Any] | None) -> dict[str, Any]:
    plan = row or {}
    return {
        "core_limit": plan.get("core_limit"),
        "tactical_limit": plan.get("tactical_limit"),
        "tactical_stop_loss": plan.get("tactical_stop_loss"),
        "tactical_take_profit": plan.get("tactical_take_profit"),
        "stop_loss": plan.get("stop_loss"),
        "take_profit": plan.get("take_profit"),
    }


def trade_plan_has_entry_levels(plan: dict[str, Any] | None) -> bool:
    if not isinstance(plan, dict):
        return False
    return any(
        plan.get(key) is not None
        for key in (
            "core_limit",
            "tactical_limit",
            "tactical_take_profit",
            "take_profit",
            "tactical_stop_loss",
            "stop_loss",
        )
    )


def prospective_trade_plan_from_series(
    series: pd.Series,
    *,
    signal: str | None = None,
    market: str | None = None,
) -> dict[str, Any] | None:
    """Buy / target levels for chart display on names not yet bought.

    Uses the same limit math as a live buy plan for ``buy`` / ``strong_buy`` and
    for ``hold`` (near-buy / pre-buy screen names). Skips ``avoid``.
    """
    sig = str(signal or "").strip().lower()
    if sig == "avoid":
        return None
    clean = series.dropna()
    if len(clean) < 30:
        return None
    from value_investor.technical_analysis import (
        TimingSignal,
        compute_indicators,
        compute_trade_plan,
    )

    frame = clean.to_frame(name="Close")
    tech = compute_indicators(frame)
    if tech.timing_signal == TimingSignal.INSUFFICIENT_DATA:
        return None
    # Hold prospects use buy math for chart entry levels only — does not change
    # live trade-plan attachment (still buy-tier gated in enrich_signals).
    plan = compute_trade_plan(frame["Close"], tech, value_signal="buy", market_id=market)
    return plan.to_dict() if plan is not None else None


def resolve_chart_trade_plan(
    series: pd.Series,
    *,
    trade_plan: dict[str, Any] | None,
    signal: str | None = None,
    held: bool = False,
    market: str | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """Return (plan, basis) where basis is trade_plan | prospective | none."""
    if trade_plan_has_entry_levels(trade_plan):
        return trade_plan, "trade_plan"
    nested = None
    if isinstance(trade_plan, dict) and isinstance(trade_plan.get("trade_plan"), dict):
        nested = trade_plan.get("trade_plan")
    if trade_plan_has_entry_levels(nested):
        return nested, "trade_plan"
    from_row = trade_plan_from_signal_row(trade_plan if isinstance(trade_plan, dict) else None)
    if trade_plan_has_entry_levels(from_row):
        return from_row, "trade_plan"
    # Prospective buy/target only for names not yet bought (screen-side).
    if held:
        return trade_plan if isinstance(trade_plan, dict) else None, "none"
    prospective = prospective_trade_plan_from_series(series, signal=signal, market=market)
    if trade_plan_has_entry_levels(prospective):
        return prospective, "prospective"
    return trade_plan if isinstance(trade_plan, dict) else None, "none"


def indicators_as_of(series: pd.Series, as_of: str) -> dict[str, float | None]:
    """Last close / SMAs using only bars on or before ``as_of``."""
    clean = series.dropna()
    if clean.empty:
        return {"last": None, "sma50": None, "sma200": None}
    idx = pd.to_datetime(clean.index, utc=True, errors="coerce")
    clean = pd.Series(clean.to_numpy(), index=idx).dropna()
    cutoff = pd.Timestamp(as_of)
    if cutoff.tzinfo is None:
        cutoff = cutoff.tz_localize("UTC")
    else:
        cutoff = cutoff.tz_convert("UTC")
    upto = clean[clean.index <= cutoff]
    if upto.empty:
        return {"last": None, "sma50": None, "sma200": None}
    last = float(upto.iloc[-1])
    sma50 = float(upto.rolling(50).mean().iloc[-1]) if len(upto) >= 50 else None
    sma200 = float(upto.rolling(200).mean().iloc[-1]) if len(upto) >= 200 else None
    if sma50 is not None and pd.isna(sma50):
        sma50 = None
    if sma200 is not None and pd.isna(sma200):
        sma200 = None
    return {"last": last, "sma50": sma50, "sma200": sma200}


def first_level_crossings(
    dates: list[str],
    closes: list[float],
    levels: dict[str, Any] | None,
    *,
    since: str | None,
) -> list[dict[str, Any]]:
    """First date after ``since`` that close crosses each frozen trade level."""
    if not dates or len(dates) != len(closes) or not levels:
        return []
    start = _as_date(since)
    rows: list[dict[str, Any]] = []
    for key in CROSSING_LEVEL_KEYS:
        price = _round_price(levels.get(key))
        if price is None:
            continue
        prev_close: float | None = None
        crossed_on: str | None = None
        direction: str | None = None
        for date, close in zip(dates, closes, strict=True):
            if start and date < start:
                prev_close = close
                continue
            if prev_close is None:
                prev_close = close
                continue
            prev_side = prev_close - price
            curr_side = close - price
            if prev_side == 0 and curr_side == 0:
                prev_close = close
                continue
            if prev_side * curr_side <= 0 and prev_side != curr_side:
                crossed_on = date
                direction = "up" if close > prev_close else "down"
                break
            prev_close = close
        rows.append(
            {
                "key": key,
                "label": LEVEL_LABELS.get(key, key),
                "price": price,
                "date": crossed_on,
                "direction": direction,
            }
        )
    return rows


def initial_levels_from_run_snapshots(
    history_dirs: list[Path],
    *,
    ticker: str,
    signal_since: str | None,
    series: pd.Series | None = None,
) -> tuple[dict[str, float | None] | None, str | None]:
    """First buy-tier trade plan on/after ``signal_since`` from archived screens."""
    target = _as_date(signal_since)
    seen: set[Path] = set()
    candidates: list[tuple[str, dict[str, Any]]] = []
    for history_dir in history_dirs:
        if history_dir is None or not Path(history_dir).exists():
            continue
        for path in history_snapshot_paths(Path(history_dir)):
            resolved = path.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            try:
                payload = read_json(path)
            except (OSError, ValueError) as exc:
                logger.warning("Skipping unreadable snapshot %s: %s", path.name, exc)
                continue
            if not isinstance(payload, dict):
                continue
            run_date = _as_date(payload.get("run_at"))
            if not run_date:
                continue
            if target and run_date < target:
                continue
            for row in payload.get("signals") or []:
                if not isinstance(row, dict) or str(row.get("ticker")) != ticker:
                    continue
                if str(row.get("signal") or "") not in BUY_TIER_SIGNALS:
                    continue
                plan = trade_plan_from_signal_row(row)
                if not any(value is not None and not pd.isna(value) for value in plan.values()):
                    continue
                candidates.append((run_date, plan))
                break
    if not candidates:
        return None, None
    candidates.sort(key=lambda item: item[0])
    run_date, plan = candidates[0]
    last = sma50 = sma200 = None
    if series is not None:
        indicators = indicators_as_of(series, run_date)
        last = indicators["last"]
        sma50 = indicators["sma50"]
        sma200 = indicators["sma200"]
    return levels_from_trade_plan(plan, last=last, sma50=sma50, sma200=sma200), run_date


def resolve_initial_levels(
    *,
    ticker: str,
    series: pd.Series,
    signal_since: str | None,
    current_levels: dict[str, float | None],
    current_as_of: str | None,
    existing: dict[str, Any] | None = None,
    snapshot_dirs: list[Path] | None = None,
) -> tuple[dict[str, float | None] | None, str | None]:
    """Reuse a stored snapshot, else archive history, else this week's levels."""
    since = _as_date(signal_since)
    if existing:
        stored_as_of = _as_date(existing.get("initial_levels_as_of"))
        stored = existing.get("initial_levels")
        if stored_as_of and since and stored_as_of == since and isinstance(stored, dict):
            indicators = indicators_as_of(series, stored_as_of)
            merged = dict(stored)
            if merged.get("sma50") is None:
                merged["sma50"] = _round_price(indicators["sma50"])
            if merged.get("sma200") is None:
                merged["sma200"] = _round_price(indicators["sma200"])
            if merged.get("last") is None:
                merged["last"] = _round_price(indicators["last"])
            return merged, stored_as_of

    dirs = list(snapshot_dirs or [])
    if COMMITTED_HISTORY_DIR not in dirs:
        dirs.append(COMMITTED_HISTORY_DIR)
    snapshot_levels, snapshot_as_of = initial_levels_from_run_snapshots(
        dirs,
        ticker=ticker,
        signal_since=since,
        series=series,
    )
    if snapshot_levels:
        return snapshot_levels, snapshot_as_of

    as_of = _as_date(current_as_of)
    if since and as_of and since == as_of:
        return current_levels, as_of
    return None, None


def build_price_chart_payload(
    *,
    ticker: str,
    name: str | None,
    series: pd.Series,
    trade_plan: dict[str, Any] | None = None,
    signal: str | None = None,
    as_of: datetime | None = None,
    signal_since: str | None = None,
    initial_levels: dict[str, Any] | None = None,
    initial_levels_as_of: str | None = None,
    existing: dict[str, Any] | None = None,
    snapshot_dirs: list[Path] | None = None,
    market: str | None = None,
    held: bool = False,
    volume: pd.Series | None = None,
    high: pd.Series | None = None,
    low: pd.Series | None = None,
) -> dict[str, Any] | None:
    """Build a compact chart JSON for one ticker.

    ``volumes``, ``highs`` and ``lows`` (aligned to ``dates``) are always
    present, ``None`` where the source had no value. Dashboard UI toggles
    volume display off by default.
    """
    clean = series.dropna()
    if clean.empty:
        return None

    from value_investor.yahoo_price_units import (
        align_price_to_reference,
        normalize_close_series,
    )

    raw_close = clean.astype("float64")
    clean, unit_norm = normalize_close_series(clean)
    clean = clean.dropna()
    if clean.empty:
        return None
    unit_scale = (clean / raw_close.reindex(clean.index)).fillna(1.0)

    sampled = _downsample(clean)
    dates = [pd.Timestamp(index).strftime("%Y-%m-%d") for index in sampled.index]
    closes = [_round_price(float(value)) for value in sampled.to_numpy()]
    closes = [value for value in closes if value is not None]
    if len(closes) != len(dates):
        # Re-align if rounding dropped values (shouldn't happen for floats).
        pairs = [
            (pd.Timestamp(index).strftime("%Y-%m-%d"), _round_price(float(value)))
            for index, value in sampled.items()
        ]
        dates = [date for date, value in pairs if value is not None]
        closes = [value for _, value in pairs if value is not None]
        keep_index = [
            index for index, value in sampled.items() if _round_price(float(value)) is not None
        ]
        sampled = sampled.loc[keep_index]
    if not closes:
        return None

    sma50_series = _rolling_series_at(clean, window=50, sample_index=sampled.index)
    sma200_series = _rolling_series_at(clean, window=200, sample_index=sampled.index)
    sma50 = next((value for value in reversed(sma50_series) if value is not None), None)
    sma200 = next((value for value in reversed(sma200_series) if value is not None), None)
    volumes = _volume_at(volume, sampled.index)
    highs = _range_at(
        high, scale=unit_scale, sample_index=sampled.index, closes=closes, side="high"
    )
    lows = _range_at(low, scale=unit_scale, sample_index=sampled.index, closes=closes, side="low")

    as_of_iso = (as_of or datetime.now(UTC)).isoformat()
    # Prefer an explicit streak start; fall back to this screen's as-of date.
    marker = None
    if signal_since:
        marker = str(signal_since)[:10]
    elif as_of_iso:
        marker = as_of_iso[:10]

    resolved_plan, levels_basis = resolve_chart_trade_plan(
        clean,
        trade_plan=trade_plan,
        signal=signal,
        held=held,
        market=market,
    )
    current_levels = levels_from_trade_plan(
        resolved_plan,
        last=closes[-1],
        sma50=sma50,
        sma200=sma200,
    )
    resolved_initial = initial_levels
    resolved_initial_as_of = _as_date(initial_levels_as_of)
    if resolved_initial is None:
        resolved_initial, resolved_initial_as_of = resolve_initial_levels(
            ticker=ticker,
            series=clean,
            signal_since=marker,
            current_levels=current_levels,
            current_as_of=as_of_iso,
            existing=existing,
            snapshot_dirs=snapshot_dirs,
        )

    if isinstance(resolved_initial, dict) and closes:
        # Frozen levels may have been captured in the other Yahoo unit.
        ref = next((value for value in closes if value is not None), None)
        aligned_initial = dict(resolved_initial)
        changed = False
        for key, value in list(aligned_initial.items()):
            aligned = align_price_to_reference(_round_price(value), ref)
            if aligned is not None and _round_price(value) != _round_price(aligned):
                aligned_initial[key] = _round_price(aligned)
                changed = True
        if changed:
            resolved_initial = aligned_initial

    crossings = first_level_crossings(
        dates,
        closes,
        resolved_initial,
        since=resolved_initial_as_of or marker,
    )

    from value_investor.fx import currency_for_ticker

    currency = currency_for_ticker(ticker, market=market)

    payload = {
        "ticker": ticker,
        "name": name or ticker,
        "signal": signal,
        "market": market,
        "currency": currency,
        "as_of": as_of_iso,
        "signal_since": marker,
        "levels_as_of": as_of_iso[:10],
        "levels_basis": levels_basis,
        "period": CHART_LOOKBACK_PERIOD,
        "clip_warmup_calendar_days": CLIP_WARMUP_CALENDAR_DAYS,
        "dates": dates,
        "closes": closes,
        "volumes": volumes,
        "highs": highs,
        "lows": lows,
        "sma50_series": sma50_series,
        "sma200_series": sma200_series,
        "levels": current_levels,
        "initial_levels": resolved_initial,
        "initial_levels_as_of": resolved_initial_as_of,
        "level_crossings": crossings,
    }
    meta = unit_norm.as_meta()
    if meta is not None:
        payload["price_unit_normalization"] = meta
    return payload


def write_price_chart(chart_dir: Path, payload: dict[str, Any]) -> Path:
    chart_dir.mkdir(parents=True, exist_ok=True)
    ticker = str(payload["ticker"])
    path = chart_dir / chart_filename(ticker)
    existing = _existing_chart(chart_dir, ticker)
    existing_last = chart_last_close_date(existing)
    new_last = chart_last_close_date(payload)
    if existing_last is not None and (new_last is None or new_last < existing_last):
        logger.warning(
            "Keeping %s chart through %s; fetched series ends %s",
            ticker,
            existing_last.isoformat(),
            new_last.isoformat() if new_last is not None else "unknown",
        )
        return path
    write_json(path, payload, compact=True, compress=False)
    return path


def _existing_chart(chart_dir: Path, ticker: str) -> dict[str, Any] | None:
    path = Path(chart_dir) / chart_filename(ticker)
    if not path.exists():
        return None
    try:
        payload = read_json(path)
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def write_price_charts_from_history(
    *,
    signals: pd.DataFrame,
    history: dict[str, pd.Series],
    chart_dir: Path,
    as_of: datetime | None = None,
    snapshot_dirs: list[Path] | None = None,
    signal_filter: Collection[str] | None = None,
    market: str | None = None,
    volumes: dict[str, pd.Series] | None = None,
    highs: dict[str, pd.Series] | None = None,
    lows: dict[str, pd.Series] | None = None,
) -> list[Path]:
    """Persist chart payloads for signal rows that have price history.

    ``signal_filter`` limits which signals are written. ``None`` writes every
    row with history (used so lifecycle cards beyond buy-tier get charts).
    Optional ``volumes``, ``highs`` and ``lows`` are keyed by ticker (same
    index family as closes).
    """
    if signals.empty or "ticker" not in signals.columns:
        return []

    chart_dir = Path(chart_dir)
    dirs = list(snapshot_dirs or [])
    parent_history = chart_dir.parent / "history"
    if parent_history not in dirs:
        dirs.append(parent_history)
    volume_map = volumes or {}
    high_map = highs or {}
    low_map = lows or {}

    rows = signals
    if signal_filter is not None and "signal" in signals.columns:
        rows = signals[signals["signal"].isin(list(signal_filter))]

    written: list[Path] = []
    for _, row in rows.iterrows():
        ticker = str(row["ticker"])
        series = history.get(ticker)
        if series is None or series.empty:
            continue
        trade_plan = trade_plan_from_signal_row(row.to_dict())
        payload = build_price_chart_payload(
            ticker=ticker,
            name=str(row.get("name") or ticker),
            series=series,
            trade_plan=trade_plan,
            signal=str(row.get("signal") or ""),
            as_of=as_of,
            signal_since=str(row["signal_since"])
            if row.get("signal_since") is not None and not pd.isna(row.get("signal_since"))
            else None,
            existing=_existing_chart(chart_dir, ticker),
            snapshot_dirs=dirs,
            market=market,
            volume=volume_map.get(ticker),
            high=high_map.get(ticker),
            low=low_map.get(ticker),
        )
        if payload is None:
            continue
        written.append(write_price_chart(chart_dir, payload))
    return written


def write_buy_tier_charts_from_history(
    *,
    signals: pd.DataFrame,
    history: dict[str, pd.Series],
    chart_dir: Path,
    as_of: datetime | None = None,
    snapshot_dirs: list[Path] | None = None,
    market: str | None = None,
    volumes: dict[str, pd.Series] | None = None,
) -> list[Path]:
    """Persist chart payloads for strong_buy / buy rows that have price history."""
    return write_price_charts_from_history(
        signals=signals,
        history=history,
        chart_dir=chart_dir,
        as_of=as_of,
        snapshot_dirs=snapshot_dirs,
        signal_filter=BUY_TIER_SIGNALS,
        market=market,
        volumes=volumes,
    )


def _reports_for_chart_tickers(
    reports: list[dict[str, Any]],
    tickers: Iterable[str],
) -> list[dict[str, Any]]:
    by_ticker = {
        str(report["ticker"]): report
        for report in reports
        if isinstance(report, dict) and report.get("ticker")
    }
    selected: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in tickers:
        ticker = str(raw or "").strip()
        if not ticker or ticker in seen:
            continue
        seen.add(ticker)
        report = by_ticker.get(ticker)
        if report is not None:
            selected.append(report)
        else:
            selected.append({"ticker": ticker, "name": ticker})
    return selected


def chart_payload_needs_refresh(
    payload: dict[str, Any] | None,
    *,
    signal: str | None = None,
    held: bool = False,
) -> bool:
    """True when chart JSON is missing SMA series, volumes, highs/lows, or entry levels."""
    if not isinstance(payload, dict):
        return True
    if "sma50_series" not in payload or "sma200_series" not in payload:
        return True
    if "volumes" not in payload:
        return True
    if "highs" not in payload or "lows" not in payload:
        return True
    if str(payload.get("period") or "") != CHART_LOOKBACK_PERIOD:
        return True
    dates = payload.get("dates") or []
    series = payload.get("sma50_series") or []
    volumes = payload.get("volumes") or []
    if dates and len(series) != len(dates):
        return True
    if dates and len(volumes) != len(dates):
        return True
    sig = str(signal or payload.get("signal") or "").strip().lower()
    if held or sig == "avoid":
        return False
    levels = payload.get("levels") if isinstance(payload.get("levels"), dict) else {}
    has_entry = any(
        levels.get(key) is not None
        for key in ("core_limit", "tactical_limit", "take_profit", "stop_loss")
    )
    return not has_entry


def chart_last_close_date(payload: dict[str, Any] | None) -> dt.date | None:
    """Date of the last close in a chart payload, or None when unreadable."""
    dates = (payload or {}).get("dates") if isinstance(payload, dict) else None
    if not dates:
        return None
    try:
        return dt.date.fromisoformat(str(dates[-1])[:10])
    except ValueError:
        return None


def chart_as_of(payload: dict[str, Any] | None) -> dt.datetime | None:
    """When the chart was built (aware, UTC when unzoned), or None when unreadable."""
    raw = (payload or {}).get("as_of") if isinstance(payload, dict) else None
    if not raw:
        return None
    try:
        stamp = dt.datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    return stamp if stamp.tzinfo is not None else stamp.replace(tzinfo=dt.UTC)


def chart_has_partial_bar(
    payload: dict[str, Any] | None, session: dt.date, closed_at: dt.datetime
) -> bool:
    """True when the last bar is ``session`` but the chart was built before its close."""
    if chart_last_close_date(payload) != session:
        return False
    built = chart_as_of(payload)
    return built is not None and built < closed_at


def _through_session(frame: pd.DataFrame, last_session: dt.date) -> pd.DataFrame:
    stamps = pd.DatetimeIndex(pd.to_datetime(frame.index))
    if stamps.tz is not None:
        stamps = stamps.tz_localize(None)
    return frame.loc[stamps.normalize() <= pd.Timestamp(last_session)]


def ensure_price_charts(
    *,
    reports: list[dict[str, Any]],
    chart_dir: Path,
    tickers: Iterable[str] | None = None,
    as_of: datetime | None = None,
    fetch: bool = True,
    market: str | None = None,
    refresh_stale: bool = True,
    closes_through: dt.date | None = None,
    last_session: dt.date | None = None,
    closed_at: dt.datetime | None = None,
) -> list[Path]:
    """
    Ensure chart JSON exists for the requested tickers.

    Defaults to buy-tier reports when ``tickers`` is omitted. Uses on-disk charts
    when present; optionally fetches missing price history. Pass ``market`` so
    non-LSE symbols (e.g. SP500 bare tickers) resolve correctly on Yahoo.

    When ``refresh_stale`` is true, rebuilds charts that lack SMA series or
    (for non-avoid) buy/target entry levels — market-agnostic schema refresh.

    ``closes_through`` also rebuilds any chart whose last close is earlier than
    that date. Without it a chart is never refreshed just for being old.

    ``last_session`` drops fetched bars dated after it, so a fetch during a
    later session does not write that session's partial intraday bar.

    ``closed_at`` (the cash close of ``closes_through``) also rebuilds a chart
    whose last bar is ``closes_through`` but was built before that close: the
    bar is an intraday print, not the close.
    """
    chart_dir.mkdir(parents=True, exist_ok=True)
    if tickers is None:
        wanted = [
            str(report["ticker"])
            for report in reports
            if report.get("signal") in BUY_TIER_SIGNALS and report.get("ticker")
        ]
    else:
        wanted = [str(ticker) for ticker in tickers if str(ticker or "").strip()]

    selected = _reports_for_chart_tickers(reports, wanted)
    keep_paths: list[Path] = []
    to_build: list[dict[str, Any]] = []
    for report in selected:
        path = chart_dir / chart_filename(str(report["ticker"]))
        existing = _existing_chart(chart_dir, str(report["ticker"]))
        last_close = chart_last_close_date(existing)
        behind = closes_through is not None and (last_close is None or last_close < closes_through)
        if not behind and closes_through is not None and closed_at is not None:
            behind = chart_has_partial_bar(existing, closes_through, closed_at)
        needs = (
            not path.exists()
            or behind
            or (
                refresh_stale
                and chart_payload_needs_refresh(
                    existing,
                    signal=str(report.get("signal") or "") or None,
                    held=bool(report.get("held")),
                )
            )
        )
        if needs:
            to_build.append(report)
        elif path.exists():
            keep_paths.append(path)

    if not to_build:
        return keep_paths

    if not fetch:
        # Cannot refresh without history — keep existing files (even if stale).
        for report in to_build:
            path = chart_dir / chart_filename(str(report["ticker"]))
            if path.exists():
                keep_paths.append(path)
        return keep_paths

    from value_investor.technical_analysis import fetch_price_history

    symbols = [str(report.get("yahoo") or report["ticker"]) for report in to_build]
    frames = fetch_price_history(
        symbols,
        period=CHART_LOOKBACK_PERIOD,
        market=market,
    )
    written: list[Path] = list(keep_paths)
    for report in to_build:
        ticker = str(report["ticker"])
        frame = frames.get(str(report.get("yahoo") or ticker))
        if frame is not None and last_session is not None and not frame.empty:
            frame = _through_session(frame, last_session)
        if frame is None or frame.empty or "Close" not in frame.columns:
            logger.warning("No price history for chart: %s", ticker)
            existing_path = chart_dir / chart_filename(ticker)
            if existing_path.exists():
                written.append(existing_path)
            continue
        series = frame["Close"]
        volume = frame["Volume"] if "Volume" in frame.columns else None
        high = frame["High"] if "High" in frame.columns else None
        low = frame["Low"] if "Low" in frame.columns else None
        plan = (
            report.get("trade_plan")
            if isinstance(report.get("trade_plan"), dict)
            else trade_plan_from_signal_row(report)
        )
        payload = build_price_chart_payload(
            ticker=ticker,
            name=str(report.get("name") or ticker),
            series=series,
            trade_plan=plan if isinstance(plan, dict) else None,
            signal=str(report.get("signal") or ""),
            as_of=as_of,
            signal_since=str(report["signal_since"]) if report.get("signal_since") else None,
            existing=_existing_chart(chart_dir, ticker),
            snapshot_dirs=[chart_dir.parent / "history", COMMITTED_HISTORY_DIR],
            market=market,
            held=bool(report.get("held")),
            volume=volume,
            high=high,
            low=low,
        )
        if payload is None:
            continue
        written.append(write_price_chart(chart_dir, payload))
    return written


def ensure_buy_tier_charts(
    *,
    reports: list[dict[str, Any]],
    chart_dir: Path,
    as_of: datetime | None = None,
    fetch: bool = True,
) -> list[Path]:
    """Ensure chart JSON exists for buy-tier reports (compat wrapper)."""
    return ensure_price_charts(
        reports=reports,
        chart_dir=chart_dir,
        tickers=None,
        as_of=as_of,
        fetch=fetch,
    )


def copy_charts_to_dashboard(
    *,
    source_dir: Path,
    dest_dir: Path,
    tickers: list[str] | None = None,
) -> list[str]:
    """Copy chart JSON files into the dashboard data tree; return relative paths."""
    if not source_dir.exists():
        return []
    dest_dir.mkdir(parents=True, exist_ok=True)
    paths: list[str] = []
    wanted = {slug_ticker(ticker) for ticker in tickers} if tickers is not None else None
    for path in sorted(source_dir.glob("*.json")):
        if wanted is not None and path.stem not in wanted:
            continue
        target = dest_dir / path.name
        target.write_bytes(path.read_bytes())
        paths.append(f"data/charts/{path.name}")
    return paths
