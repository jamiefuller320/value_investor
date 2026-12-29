"""Catalogue research overlay as the last tier of the rememo day.

Overlays need a research run. Catalogue names are ordered after every higher
tier and only when those tiers have filled their same-day slots. Within the
catalogue tier, key-body-complete names come first, then strong_buy before
buy, then the names with the most binds already true. A committed daily cap
(``docs/data/catalogue_overlay_policy.json``) bounds the spend.

The model call is the existing research runner. This module only chooses the
names and writes the evidence trail (structured reasons and cited inputs).
``influences_live`` stays false; ``authorize_live_llm_influence`` fail-closes.
"""

from __future__ import annotations

import math
from datetime import datetime
from pathlib import Path
from typing import Any

from value_investor.decision_input_inventory import BIND_FIELDS
from value_investor.llm_agree_veto_shadow import authorize_live_llm_influence
from value_investor.storage import read_json

DEFAULT_POLICY_PATH = Path("docs/data/catalogue_overlay_policy.json")
DEFAULT_WEEKDAY_SUMMARY = Path("docs/data/weekday_memo_rememo_summary.json")
DEFAULT_MEMO_JOB_SUMMARY = Path("docs/data/strategy_book_memo_job.json")
DEFAULT_REGISTRATION = Path("docs/data/strategy_book_registration.json")
DEFAULT_DAILY_CAP = 40
DEFAULT_DAILY_CAP_BACKLOG_BOOST = 80
DEFAULT_BACKLOG_BOOST_MIN = 500
DEFAULT_WEEKLY_LLM_CAP_USD = 96.0
DEFAULT_MEMO_USD = 0.4
DEFAULT_MIN_WEEKLY_HEADROOM_USD = 5.0
STORE = "docs/data/catalogue_decision_input_inventory.json"

HIGHER_TIERS = (
    "strategy_book_holdings",
    "strategy_book_signal_day",
    "feeder_control",
    "v0_universe",
    "launch_queue_head",
    "weekday_rememo",
    "admitted_rememo",
)

_DONE_ACTIONS = frozenset(
    {"completed", "created", "updated", "skipped", "dry_run", "memo_present", "fresh"}
)


def load_overlay_policy(path: Path = DEFAULT_POLICY_PATH) -> dict[str, Any]:
    """Committed cap. A missing or unreadable file keeps the conservative default."""
    payload: dict[str, Any] = {}
    file = Path(path)
    if file.is_file():
        try:
            loaded = read_json(file)
        except (OSError, ValueError, TypeError):
            loaded = {}
        if isinstance(loaded, dict):
            payload = loaded
    raw_cap = payload.get("daily_cap")
    try:
        cap = int(DEFAULT_DAILY_CAP if raw_cap is None else raw_cap)
    except (TypeError, ValueError):
        cap = DEFAULT_DAILY_CAP
    try:
        memo_usd = float(payload.get("estimated_memo_usd") or DEFAULT_MEMO_USD)
    except (TypeError, ValueError):
        memo_usd = DEFAULT_MEMO_USD
    raw_boost = payload.get("daily_cap_backlog_boost")
    try:
        boost_cap = int(DEFAULT_DAILY_CAP_BACKLOG_BOOST if raw_boost is None else raw_boost)
    except (TypeError, ValueError):
        boost_cap = DEFAULT_DAILY_CAP_BACKLOG_BOOST
    raw_min = payload.get("backlog_boost_min")
    try:
        boost_min = int(DEFAULT_BACKLOG_BOOST_MIN if raw_min is None else raw_min)
    except (TypeError, ValueError):
        boost_min = DEFAULT_BACKLOG_BOOST_MIN
    try:
        weekly_cap = float(payload.get("weekly_llm_cap_usd") or DEFAULT_WEEKLY_LLM_CAP_USD)
    except (TypeError, ValueError):
        weekly_cap = DEFAULT_WEEKLY_LLM_CAP_USD
    return {
        "daily_cap": max(0, cap),
        "daily_cap_backlog_boost": max(0, boost_cap),
        "backlog_boost_min": max(0, boost_min),
        "weekly_llm_cap_usd": max(0.0, weekly_cap),
        "estimated_memo_usd": memo_usd,
        "estimated_daily_usd_at_cap": round(max(0, cap) * memo_usd, 2),
        "yields_to": list(payload.get("yields_to") or HIGHER_TIERS),
    }


def higher_tiers_clear(higher_tiers: list[dict[str, Any]]) -> bool:
    """True when every higher rememo tier filled its same-day slots."""
    return not any(bool(tier.get("unfilled")) for tier in higher_tiers if isinstance(tier, dict))


def catalogue_overlay_spent_usd_this_week(
    *,
    policy_path: Path = Path("docs/data/library/policy.json"),
) -> float:
    """Week-to-date estimated catalogue overlay LLM spend (resets on budget week rollover)."""
    from value_investor.agent_model_policy import load_policy, normalize_budget

    budget = normalize_budget(load_policy(policy_path).get("budget"))
    return float(budget.get("estimated_spend_catalogue_overlay_usd_this_week") or 0.0)


def record_catalogue_overlay_spend_usd(
    amount_usd: float,
    *,
    policy_path: Path = Path("docs/data/library/policy.json"),
) -> float:
    """Accumulate catalogue overlay spend for the weekly LLM ceiling."""
    from datetime import UTC, datetime

    from value_investor.agent_model_policy import (
        _sync_week_rollover,
        load_policy,
        normalize_budget,
        save_policy,
    )

    policy = load_policy(policy_path)
    budget = dict(policy.get("budget") or {})
    _sync_week_rollover(budget)
    total = round(
        float(budget.get("estimated_spend_catalogue_overlay_usd_this_week") or 0.0)
        + float(amount_usd),
        4,
    )
    budget["estimated_spend_catalogue_overlay_usd_this_week"] = total
    policy["budget"] = normalize_budget(budget)
    policy["catalogue_overlay_spend_updated_at"] = datetime.now(UTC).isoformat()
    save_policy(policy, policy_path)
    return total


def effective_catalogue_overlay_daily_cap(
    policy: dict[str, Any],
    *,
    catalogue_backlog: int,
    higher_tiers: list[dict[str, Any]],
    remaining_weekly_ops_usd: float | None = None,
    catalogue_overlay_spent_usd: float | None = None,
    min_headroom_usd: float = DEFAULT_MIN_WEEKLY_HEADROOM_USD,
) -> tuple[int, dict[str, Any]]:
    """Base cap; backlog boost when higher tiers are green; clipped to weekly ops budget."""
    base = max(0, int(policy.get("daily_cap") or DEFAULT_DAILY_CAP))
    boost = max(base, int(policy.get("daily_cap_backlog_boost") or base))
    threshold = max(0, int(policy.get("backlog_boost_min") or DEFAULT_BACKLOG_BOOST_MIN))
    memo_usd = float(policy.get("estimated_memo_usd") or DEFAULT_MEMO_USD)
    cap = base
    boost_active = False
    if int(catalogue_backlog) >= threshold and higher_tiers_clear(higher_tiers) and boost > base:
        cap = boost
        boost_active = True
    weekly_ceiling = float(policy.get("weekly_llm_cap_usd") or DEFAULT_WEEKLY_LLM_CAP_USD)
    detail: dict[str, Any] = {
        "base_cap": base,
        "boost_cap": boost,
        "boost_active": boost_active,
        "backlog": int(catalogue_backlog),
        "backlog_boost_min": threshold,
        "weekly_llm_cap_usd": weekly_ceiling,
    }
    week_spent = (
        float(catalogue_overlay_spent_usd)
        if catalogue_overlay_spent_usd is not None
        else catalogue_overlay_spent_usd_this_week()
    )
    detail["catalogue_overlay_spent_usd_this_week"] = round(week_spent, 4)
    catalogue_week_left = max(0.0, weekly_ceiling - week_spent) if weekly_ceiling > 0 else None
    if catalogue_week_left is not None:
        detail["catalogue_overlay_week_remaining_usd"] = round(catalogue_week_left, 4)
    if remaining_weekly_ops_usd is not None:
        remaining = float(remaining_weekly_ops_usd)
        detail["remaining_weekly_ops_usd"] = remaining
        budget_allowance = remaining
        if catalogue_week_left is not None:
            budget_allowance = min(remaining, catalogue_week_left)
        if memo_usd > 0 and budget_allowance > float(min_headroom_usd):
            affordable = int(math.floor((budget_allowance - float(min_headroom_usd)) / memo_usd))
            detail["affordable_by_ops_budget"] = max(0, affordable)
            cap = min(cap, max(0, affordable))
        elif budget_allowance <= float(min_headroom_usd):
            cap = 0
            detail["affordable_by_ops_budget"] = 0
    detail["effective_cap"] = cap
    return cap, detail


def _signal_rank(signal: str) -> int:
    text = str(signal or "").strip().lower()
    if text == "strong_buy":
        return 0
    if text == "buy":
        return 1
    return 2


def catalogue_overlay_sort_key(row: dict[str, Any]) -> tuple[Any, ...]:
    """Key-body complete first, then strong_buy, then the most binds already true."""
    binds_true = sum(1 for name in BIND_FIELDS if row.get(name))
    return (
        0 if row.get("key_filing_bodies") else 1,
        _signal_rank(str(row.get("signal") or "")),
        -binds_true,
        str(row.get("ticker") or ""),
    )


def catalogue_overlay_eligible(row: dict[str, Any]) -> bool:
    """An overlay is requested only for a name that could trade.

    Key filing bodies are true, the decline verdict is ``clear``, and the
    sector verdict is ``sound``. A declining name, a headwind, or
    ``insufficient_data`` does not take a research slot.
    """
    if not isinstance(row, dict) or row.get("overlay_bound"):
        return False
    if not row.get("key_filing_bodies"):
        return False
    if str(row.get("decline_verdict") or "") != "clear":
        return False
    return str(row.get("sector_verdict") or "") == "sound"


def annotate_overlay_verdicts(
    rows: list[dict[str, Any]],
    *,
    decline_names: dict[str, Any],
    sector_names: dict[str, Any],
) -> list[dict[str, Any]]:
    """Copy gate verdicts onto inventory rows. Does not change the gate stores."""
    annotated: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        ticker = str(row.get("ticker") or "")
        decline = decline_names.get(ticker) if isinstance(decline_names, dict) else None
        sector = sector_names.get(ticker) if isinstance(sector_names, dict) else None
        annotated.append(
            {
                **row,
                "decline_verdict": (decline or {}).get("verdict")
                if isinstance(decline, dict)
                else None,
                "sector_verdict": (
                    (sector or {}).get("sector_verdict") if isinstance(sector, dict) else None
                ),
            }
        )
    return annotated


def rank_catalogue_overlay_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Tradeable names that still need an overlay, in catalogue tier order."""
    pending = [row for row in rows if catalogue_overlay_eligible(row)]
    return sorted(pending, key=catalogue_overlay_sort_key)


def plan_research_overlay_day(
    higher_tiers: list[dict[str, Any]],
    catalogue_rows: list[dict[str, Any]],
    *,
    daily_cap: int,
) -> dict[str, Any]:
    """Higher-tier picks first. Catalogue is last, capped, and yields when a tier is open.

    Each higher tier is ``{name, picks, unfilled}``. ``picks`` are the names
    that tier already took today. ``unfilled`` means it still had a same-day
    slot it did not fill. Catalogue then selects nothing.
    """
    ordered_higher: list[dict[str, Any]] = []
    blocking: list[str] = []
    for tier in higher_tiers:
        name = str(tier.get("name") or "")
        for pick in tier.get("picks") or []:
            if isinstance(pick, dict):
                ordered_higher.append({**pick, "tier": name or pick.get("tier")})
            else:
                ordered_higher.append({"ticker": str(pick), "tier": name})
        if tier.get("unfilled"):
            blocking.append(name or "higher_tier")
    cap = max(0, int(daily_cap))
    if blocking:
        chosen: list[dict[str, Any]] = []
        yielded = True
    else:
        chosen = rank_catalogue_overlay_rows(catalogue_rows)[:cap]
        yielded = False
    catalogue = [{**row, "tier": "catalogue"} for row in chosen]
    return {
        "order": [*ordered_higher, *catalogue],
        "higher": ordered_higher,
        "catalogue": catalogue,
        "yielded": yielded,
        "blocked_by": blocking,
        "daily_cap": cap,
        "catalogue_backlog": len(rank_catalogue_overlay_rows(catalogue_rows)),
    }


def overlay_evidence(
    row: dict[str, Any], *, yielded: bool, blocked_by: list[str]
) -> dict[str, Any]:
    """Structured reasons and cited inputs. Live influence stays fail-closed."""
    binds_true = sum(1 for name in BIND_FIELDS if row.get(name))
    reasons = [
        {
            "code": "tier",
            "text": "Catalogue is the last research tier and runs only after higher tiers fill the day.",
        },
        {
            "code": "key_filing_bodies",
            "text": "An overlay is requested only when key filing bodies are true.",
            "value": bool(row.get("key_filing_bodies")),
        },
        {
            "code": "decline_verdict",
            "text": "An overlay is requested only when the decline verdict is clear.",
            "value": row.get("decline_verdict"),
        },
        {
            "code": "sector_verdict",
            "text": "An overlay is requested only when the sector verdict is sound.",
            "value": row.get("sector_verdict"),
        },
        {
            "code": "signal",
            "text": "strong_buy is ordered before buy.",
            "value": row.get("signal"),
        },
        {
            "code": "input_completeness",
            "text": f"{binds_true} of {len(BIND_FIELDS)} binds are already true.",
            "value": binds_true,
        },
    ]
    if yielded:
        reasons.append(
            {
                "code": "yielded",
                "text": "A higher tier still has an unfilled same-day slot.",
                "value": list(blocked_by),
            }
        )
    cited = [
        {"store": STORE, "field": name, "value": row.get(name)}
        for name in (*BIND_FIELDS, "signal", "ticker", "decline_verdict", "sector_verdict")
    ]
    snapshot = row.get("screening_snapshot")
    if snapshot:
        cited.append({"path": str(snapshot), "field": "screening_snapshot", "value": "present"})
    card = {
        "observe_only": True,
        "influences_live": False,
        "ticker": row.get("ticker"),
        "reasons": reasons,
        "cited_inputs": cited,
        "yielded": yielded,
    }
    card["live_influence_authorized"] = authorize_live_llm_influence(card)
    return card


def _day(value: Any) -> str:
    return str(value or "")[:10]


def _read(path: Path) -> dict[str, Any]:
    file = Path(path)
    if not file.is_file():
        return {}
    try:
        payload = read_json(file)
    except (OSError, ValueError, TypeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def weekday_rememo_unfilled(summary_path: Path, now: datetime) -> tuple[bool, list[str]]:
    """True on a weekday when today's FTSE rememo has not filled its slots.

    Weekends do not block: that job does not run, and the catalogue tier
    follows the same weekday rememo job.
    """
    if now.weekday() >= 5:
        return False, []
    payload = _read(summary_path)
    picks = [str(item) for item in (payload.get("selected") or [])]
    if _day(payload.get("run_at")) != now.date().isoformat():
        return True, picks
    if payload.get("dry_run"):
        return False, picks
    rememoed = payload.get("rememoed") or []
    return len(rememoed) < len(picks), picks


def signal_day_unfilled(
    summary_path: Path,
    registration_path: Path,
    now: datetime,
) -> tuple[bool, list[str]]:
    """True when live memo spend is on and today's signal-day job left a slot open.

    While spend is off the job logs dry runs and does not take a model slot.
    """
    try:
        from value_investor.strategy_book_memo_job import spend_enabled

        if not spend_enabled(registration_path):
            return False, []
    except (OSError, ValueError, TypeError):
        return False, []
    payload = _read(summary_path)
    logged = payload.get("logged") if isinstance(payload.get("logged"), list) else []
    picks = [f"{row.get('market')}:{row.get('ticker')}" for row in logged if isinstance(row, dict)]
    if _day(payload.get("generated_at") or payload.get("last_run_at")) != now.date().isoformat():
        return True, picks
    for row in logged:
        if not isinstance(row, dict):
            continue
        action = str(row.get("action") or "")
        if action and action not in _DONE_ACTIONS:
            return True, picks
    return False, picks


def admitted_day_unfilled(
    *,
    selected: list[str],
    rememoed: list[str],
    dry_run: bool,
) -> bool:
    """The admitted tier is open when a selected name was not rememoed.

    A dry run records the plan and does not consume a model slot, so it does
    not by itself block the catalogue plan. The catalogue plan is still not
    sent to a model on that dry run.
    """
    if dry_run:
        return False
    return len(rememoed) < len(selected)


def build_higher_tiers(
    *,
    now: datetime,
    admitted_selected: list[str],
    admitted_rememoed: list[str],
    admitted_dry_run: bool,
    weekday_summary_path: Path = DEFAULT_WEEKDAY_SUMMARY,
    memo_summary_path: Path = DEFAULT_MEMO_JOB_SUMMARY,
    registration_path: Path = DEFAULT_REGISTRATION,
) -> list[dict[str, Any]]:
    """Same-day status for the tiers the catalogue overlay yields to.

    Holdings, feeder and control books, the v0 universe and the launch-queue
    head are served by the weekday rememo job, the admitted rememo job and
    the signal-day memo job. Those three reports are the same-day slots.
    """
    weekday_open, weekday_picks = weekday_rememo_unfilled(weekday_summary_path, now)
    signal_open, signal_picks = signal_day_unfilled(memo_summary_path, registration_path, now)
    admitted_open = admitted_day_unfilled(
        selected=admitted_selected,
        rememoed=admitted_rememoed,
        dry_run=admitted_dry_run,
    )
    return [
        {
            "name": "strategy_book_signal_day",
            "picks": signal_picks,
            "unfilled": signal_open,
        },
        {"name": "weekday_rememo", "picks": weekday_picks, "unfilled": weekday_open},
        {
            "name": "admitted_rememo",
            "picks": list(admitted_selected),
            "unfilled": admitted_open,
        },
    ]


def select_catalogue_overlay(
    rows: list[dict[str, Any]],
    higher_tiers: list[dict[str, Any]],
    *,
    daily_cap: int,
) -> dict[str, Any]:
    """Plan plus an evidence card for every catalogue name that would be sent."""
    plan = plan_research_overlay_day(higher_tiers, rows, daily_cap=daily_cap)
    plan["evidence"] = [
        overlay_evidence(
            row,
            yielded=bool(plan["yielded"]),
            blocked_by=list(plan["blocked_by"]),
        )
        for row in plan["catalogue"]
    ]
    for card in plan["evidence"]:
        if card.get("live_influence_authorized"):
            raise RuntimeError("catalogue overlay must not authorize live LLM influence")
    return plan


def backlog_days(pending: int, daily_cap: int) -> int | None:
    """How many cap-sized days the overlay backlog takes when higher tiers yield."""
    cap = max(0, int(daily_cap))
    if pending <= 0:
        return 0
    if cap <= 0:
        return None
    return (int(pending) + cap - 1) // cap


__all__ = [
    "DEFAULT_DAILY_CAP",
    "DEFAULT_DAILY_CAP_BACKLOG_BOOST",
    "DEFAULT_BACKLOG_BOOST_MIN",
    "DEFAULT_POLICY_PATH",
    "DEFAULT_WEEKLY_LLM_CAP_USD",
    "HIGHER_TIERS",
    "admitted_day_unfilled",
    "backlog_days",
    "build_higher_tiers",
    "catalogue_overlay_sort_key",
    "catalogue_overlay_spent_usd_this_week",
    "effective_catalogue_overlay_daily_cap",
    "higher_tiers_clear",
    "record_catalogue_overlay_spend_usd",
    "load_overlay_policy",
    "overlay_evidence",
    "plan_research_overlay_day",
    "rank_catalogue_overlay_rows",
    "select_catalogue_overlay",
    "signal_day_unfilled",
    "weekday_rememo_unfilled",
]
