"""Select and periodically review the cheapest Cursor agent model for budget work."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from value_investor.library_ingest_cascade import default_ingest_effort_cascade_policy
from value_investor.storage import read_json, write_json

# Approximate API list prices ($ / 1M tokens) from https://cursor.com/docs/models
# Used only for ranking; actual billing follows Cursor's current pools.
MODEL_API_RATES: dict[str, tuple[float, float]] = {
    "gpt-5.4-nano": (0.20, 1.25),
    "gpt-5-mini": (0.25, 2.00),
    "gpt-5.1-codex-mini": (0.25, 2.00),
    "gemini-2.5-flash": (0.30, 2.50),
    "composer-2.5": (0.50, 2.50),
    "gemini-3-flash": (0.50, 3.00),
    "gpt-5.4-mini": (0.75, 4.50),
    "gpt-5.6-luna": (1.00, 6.00),
    "default": (1.25, 6.00),  # Auto flat rate
    "composer-2": (1.25, 10.00),
    "claude-haiku-4-5": (1.00, 5.00),
    "gemini-3.5-flash": (1.50, 9.00),
    "kimi-k2.7-code": (0.95, 4.00),
    "glm-5.2": (1.40, 4.40),
    "grok-4.5": (2.00, 6.00),
    "grok-4.6": (2.00, 6.00),
    # Base list price. Cache read and the fast / 500k multipliers are
    # GROK_47_* below; this tuple is the input and output the memo estimate uses.
    "grok-4.7": (2.00, 6.00),
}

# Owner rate for grok-4.7 (2026-12-01), US dollars per million tokens.
# Fast mode or a 500k-token context is double; fast and 500k together is triple.
GROK_47_MODEL_ID = "grok-4.7"
GROK_47_INPUT_PER_M = 2.00
GROK_47_CACHE_READ_PER_M = 0.50
GROK_47_OUTPUT_PER_M = 6.00
GROK_47_FAST_OR_LONG_MULTIPLIER = 2.0
GROK_47_FAST_AND_LONG_MULTIPLIER = 3.0
GROK_47_LONG_CONTEXT_TOKENS = 500_000

# Draw from the generous first-party pool on individual plans (prefer for subscription budget).
FIRST_PARTY_MODEL_IDS = frozenset({"default", "composer-2.5", "grok-4.5", "grok-4.6", "grok-4.7"})

DEFAULT_POLICY_PATH = Path("docs/data/library/policy.json")
DEFAULT_PLAN_MONTHLY_USD = 20.0  # Cursor Pro subscription (included pool metadata)
DEFAULT_SPEND_CHECKPOINT_USD = 60.0
DEFAULT_WEEKLY_OPS_CAP_USD = 50.0
# Pseudo limit on estimated weekly_ops USD (warning only — not a hard cap).
# Cursor does not expose included plan-credit remaining; this share of
# listed plan_monthly_usd is the visible-ledger stand-in.
DEFAULT_WEEKLY_OPS_PLAN_CREDIT_SHARE_CAP = 0.15
PLAN_CREDIT_NEAR_WARNING_FRACTION = 0.80
SPEND_POOL_WEEKLY_OPS = "weekly_ops"
SPEND_POOL_AD_HOC = "ad_hoc"
VALID_SPEND_POOLS = frozenset({SPEND_POOL_WEEKLY_OPS, SPEND_POOL_AD_HOC})
DEFAULT_PLAN_REFRESH_DAY = 8  # User billing cycle day-of-month
DEFAULT_FOCUS_MARKET = "sp500"
# Flag constraining when remaining weekly USD is below this share of the envelope.
NEAR_LIMIT_REMAINING_FRACTION = 0.20
# Index slices that map toward Trading 212 tradable coverage (offline).
# Live FTSE 350 screen is unchanged. Confirm tradability via t212-catalogue/t212-align.
DEFAULT_MARKET_QUEUE = [
    "sp500",
    "euro_stoxx50",
    "asx200",
    "ftse_smallcap",
    "nasdaq100",
    "dax",
    "cac40",
    "tsx60",
    # Graduated offline slices
    "aim",
    "ibex35",
    "ftse_mib",
    "aex",
    "bel20",
    "hang_seng",
    "sti",
    "us_adr_asia",
    # T212 venue-gap ladder
    "atx",
    "psi20",
    "smi",
    "omxs30",
    "iseq20",
    # US mid-cap. Tail of the cascade — not focus and not a new sprint stream.
    "sp400",
]


@dataclass(frozen=True)
class ModelPick:
    model_id: str
    display_name: str
    input_per_m: float
    output_per_m: float
    pool: str  # "first_party" | "api"
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "model_id": self.model_id,
            "display_name": self.display_name,
            "input_per_m_usd": self.input_per_m,
            "output_per_m_usd": self.output_per_m,
            "pool": self.pool,
            "reason": self.reason,
        }


def grok_47_rate_multiplier(*, fast: bool = False, context_tokens: int = 0) -> float:
    """1 on the base rate, 2 for fast or a 500k context, 3 when both apply."""
    long_context = context_tokens >= GROK_47_LONG_CONTEXT_TOKENS
    if fast and long_context:
        return GROK_47_FAST_AND_LONG_MULTIPLIER
    if fast or long_context:
        return GROK_47_FAST_OR_LONG_MULTIPLIER
    return 1.0


def grok_47_usd(
    *,
    input_tokens: int = 0,
    cache_read_tokens: int = 0,
    output_tokens: int = 0,
    fast: bool = False,
    context_tokens: int = 0,
) -> float:
    """Price one grok-4.7 call from the owner rate card."""
    multiplier = grok_47_rate_multiplier(fast=fast, context_tokens=context_tokens)
    dollars = (
        (
            input_tokens * GROK_47_INPUT_PER_M
            + cache_read_tokens * GROK_47_CACHE_READ_PER_M
            + output_tokens * GROK_47_OUTPUT_PER_M
        )
        * multiplier
        / 1_000_000
    )
    return round(dollars, 6)


def _rate_score(input_per_m: float, output_per_m: float) -> float:
    # Weight output a bit higher (research memos are generation-heavy).
    return input_per_m + 1.5 * output_per_m


def rank_models(available_ids: list[str] | None = None) -> list[ModelPick]:
    """Rank known models; if available_ids given, restrict to those present."""
    ids = list(available_ids) if available_ids is not None else list(MODEL_API_RATES)
    picks: list[ModelPick] = []
    for model_id in ids:
        rates = MODEL_API_RATES.get(model_id)
        if not rates:
            continue
        inp, out = rates
        pool = "first_party" if model_id in FIRST_PARTY_MODEL_IDS else "api"
        display = "Auto" if model_id == "default" else model_id
        if pool == "first_party":
            reason = "First-party pool (preferred for subscription budget)"
        else:
            reason = f"API pool ~${inp}/M in + ${out}/M out"
        picks.append(
            ModelPick(
                model_id=model_id,
                display_name=display,
                input_per_m=inp,
                output_per_m=out,
                pool=pool,
                reason=reason,
            )
        )

    def sort_key(p: ModelPick) -> tuple[int, float, str]:
        # Prefer first-party for plan efficiency, then lowest rate score.
        pool_rank = 0 if p.pool == "first_party" else 1
        # Within first-party, prefer composer-2.5 over Auto/Grok for lower token rates.
        return (pool_rank, _rate_score(p.input_per_m, p.output_per_m), p.model_id)

    return sorted(picks, key=sort_key)


def recommend_cheapest_model(available_ids: list[str] | None = None) -> ModelPick:
    ranked = rank_models(available_ids)
    if not ranked:
        return ModelPick(
            model_id="composer-2.5",
            display_name="composer-2.5",
            input_per_m=0.5,
            output_per_m=2.5,
            pool="first_party",
            reason="Fallback — no ranked models available",
        )
    return ranked[0]


def default_policy() -> dict[str, Any]:
    pick = recommend_cheapest_model()
    return {
        "schema_version": 1,
        "focus_market": DEFAULT_FOCUS_MARKET,
        "market_queue": list(DEFAULT_MARKET_QUEUE),
        "ftse_equivalent_markets": ["sp500"],
        "graduated_markets": [],
        "focus_graduation": {
            "min_coverage_pct": 0.95,
            "max_stale_pct": 0.15,
            "auto_advance": True,
            "maintenance_enabled": True,
            "maintenance_max_tickers": "full",
            "maintenance_include_focus_when_queue_complete": True,
            "maintenance_refresh_constituents": True,
            "history": [],
            "note": (
                "Advance to next queue market when focus meets floors; "
                "graduated markets get a full-universe maintenance refresh "
                "(set maintenance_max_tickers to an int to throttle later)."
            ),
        },
        "research_model": pick.to_dict(),
        "budget": {
            "plan_name": "Cursor Pro",
            "plan_monthly_usd": DEFAULT_PLAN_MONTHLY_USD,
            "plan_refresh_day_of_month": DEFAULT_PLAN_REFRESH_DAY,
            "surplus_day_before_refresh": True,
            "estimated_spend_usd_this_cycle": 0.0,
            "estimated_spend_usd_this_week": 0.0,
            "week_id": None,
            "cycle_id": None,
            "weekly_ops_cap_usd": DEFAULT_WEEKLY_OPS_CAP_USD,
            "weekly_ops_plan_credit_share_cap": DEFAULT_WEEKLY_OPS_PLAN_CREDIT_SHARE_CAP,
            "token_usage_weekly_warning_raw_usd": None,
            "enforce_weekly_ops_cap": True,
            "estimated_spend_weekly_ops_usd_this_week": 0.0,
            "estimated_spend_catalogue_overlay_usd_this_week": 0.0,
            "note": (
                "Cursor subscription (plan_monthly_usd) is metadata only. "
                "weekly_ops_cap_usd ring-fences the orchestrator Sunday bundle "
                "(email report + ladder selective research). "
                "weekly_ops_plan_credit_share_cap of plan_monthly_usd "
                "(default 15%) is a warning on estimated weekly_ops spend, "
                "not a hard cap — included plan credit is not visible to the API. "
                "token_usage_weekly_warning_raw_usd is null while real token "
                "usage is measured; the estimated-USD cap stays the hard gate. "
                "Ad-hoc depth passes use ladder.spend_since_checkpoint_usd. "
                "Spend is estimated from agent runs — Cursor does not expose "
                "remaining credits."
            ),
        },
        "model_review": {
            "last_reviewed_at": None,
            "review_interval_days": 14,
            "history": [],
        },
        "paper_fx": {
            "reporting_currency": "GBP",
            "hedge_assumption": "none",
            "rate_source": "yahoo_finance",
            "note": (
                "Paper NAV converts foreign marks into reporting_currency at spot. "
                "No FX hedging is assumed. Cash is treated as reporting_currency."
            ),
        },
        "macro_context": {
            "enabled": True,
            "refresh_on_ladder": True,
            "use_in_scoring": False,
            "note": (
                "Offline macro / regime markers for research memos and paper notes only. "
                "Never wire into quantitative scores or weights."
            ),
        },
        "ingest_effort_cascade": default_ingest_effort_cascade_policy(),
        "director_worker": {
            "phase": "exploration",
            "exploration_weekly_cap": 15,
            "steady_weekly_cap": 5,
            "enforce_weekly_cap": True,
            "auto_tighten_enabled": True,
            "auto_tighten_min_weeks": 8,
            "auto_tighten_max_reescalation_rate": 0.35,
            "auto_escalate_director": False,
            "surface_escalation_candidates_in_email": True,
            "note": (
                "Exploration phase allows more director–worker runs per week while "
                "paper turnover is unknown; auto-tighten moves to steady cap when "
                "re-escalation rate stabilises. Shadow log surfaces escalation "
                "candidates in the Sunday email for manual approval; "
                "auto_escalate_director stays false until calibrated."
            ),
        },
        "engineering": {
            "auto_merge": {
                "parked_hunter": "allowlist",
                "parked_hunter_verify_observer": True,
                "ingest_narrow": "merge",
                "ingest_narrow_require_tests": True,
                "scoring_narrow": "merge",
                "scoring_narrow_require_tests": True,
                "compile_cap_drain": "merge",
                "compile_cap_drain_require_tests": True,
                "hunter_fix": {
                    "enabled": True,
                    "max_rounds": 2,
                    "live_fetch_retries": 3,
                    "live_fetch_backoff_seconds": [1.0, 2.0],
                },
                "note": (
                    "parked_hunter: off | skip | allowlist — scoped auto-merge for "
                    "parked_source_hunter PRs after the CI hunter-merge-gate job passes. "
                    "parked_hunter_verify_observer dispatches a non-blocking LLM reviewer. "
                    "ingest_narrow / scoring_narrow / compile_cap_drain: off | observe | merge — "
                    "independent deterministic verify for eng PRs (actual diff ≤8 safe "
                    "paths including tests/), then scoped auto-merge when set to merge. "
                    "compile_cap_drain covers idle role-coherence backlog tasks by source. "
                    "hunter_fix runs capped fix rounds when hunter-merge-gate fails on "
                    "missing_test, short_skip, live_fetch_failed, too_many_urls, or "
                    "unexpected_files; distinct failure kinds can each consume one round."
                ),
            },
            "queue_recovery": {
                "immediate_park_unfixable_pr": True,
                "max_attention_parked_tasks": 8,
                "resume_attention_parked_below": 7,
                "resume_idle_minutes": 30,
                "ci_red_park_hours": 48,
                "tier1_housekeep_on_recover": True,
                "auto_cancel_no_diff_cap": "at_cap",
                "auto_cancel_superseded_parked_hunter": True,
                "auto_cancel_mis_scoped_allowlist": True,
                "auto_cancel_resolved_gap_closure": True,
                "auto_cancel_superseded_gap_closure": True,
                "auto_unpark_healed_preflight": True,
                "auto_cancel_superseded_library_stall": True,
                "auto_cancel_resolved_library_stall": True,
                "auto_annotate_library_stall_triage": True,
                "auto_reframe_bundled_library_stall": False,
                "auto_reframe_reburn_when_cleared": False,
                "auto_unpark_cleared_reburn_library_stall": True,
                "note": (
                    "immediate_park_unfixable_pr parks open/pr_open tasks when hunter-fix is "
                    "ineligible/exhausted and CI is all-red (or trust-local-gate after verify); "
                    "max_attention_parked_tasks pauses engineering dispatch and emails when "
                    "attention-parked backlog is full. Resume when count drops below "
                    "resume_attention_parked_below and resume_idle_minutes have elapsed since "
                    "the last clearing action. tier1_housekeep_on_recover runs housekeep from "
                    "recover-queue **before** the pause/email evaluation so self-heal can avert "
                    "the warning; auto_cancel_no_diff_cap is off | at_cap | always; "
                    "auto_cancel_superseded_parked_hunter cancels parked hunter rows whose "
                    "ticker is already resolved on main; auto_cancel_mis_scoped_allowlist "
                    "cancels preflight_clash/workflow_permission parks whose filings/CH/OCR "
                    "title cannot be implemented by an ops/workflow allowlist; "
                    "auto_cancel_resolved_gap_closure cancels parked gap-closure when the "
                    "ticker no longer has material gaps; auto_cancel_superseded_gap_closure "
                    "cancels parked gap-closure when a same-ticker sibling already merged; "
                    "auto_unpark_healed_preflight reopens preflight_clash parks once clash "
                    "checks are clean again and recorded parked_clash_prs are closed, and "
                    "reburn_loop parks whose reburn_cause is clash-only once its clash_prs "
                    "are closed; auto_cancel_superseded_library_stall cancels "
                    "older parked library_ingest_stall rows when a newer same-market sibling "
                    "exists; auto_cancel_resolved_library_stall cancels when buy-tier filing "
                    "gaps are zero; auto_annotate_library_stall_triage writes evidence.stall_triage "
                    "(focus ticker / lanes); auto_reframe_bundled_library_stall rewrites parked "
                    "bundled stalls in place (off by default; skips reburn_loop); "
                    "auto_reframe_reburn_when_cleared narrow-reframes reburn_loop parks "
                    "only when reburn_investigation reports allow_narrow_reframe; "
                    "auto_unpark_cleared_reburn_library_stall reopens reburn_loop library "
                    "stalls when investigation and traffic/queue-clearing gates allow."
                ),
            },
            "traffic_control": {
                "enabled": True,
                "stuck_pr_threshold": 2,
                "min_fail_age_minutes": 20,
                "resume_idle_minutes": 15,
                "max_fix_requests_per_pr": 2,
                "comment_cooldown_hours": 6,
                "monitor_cursor_prs": True,
                "pause_on_stuck": True,
                "request_ci_fix_comments": True,
                "request_conflict_resolve": True,
                "digest_enabled": True,
                "automation_waste_enabled": True,
                "waste_fail_threshold": 3,
                "waste_window_hours": 6,
                "waste_threshold_note": (
                    "Three engineering-agent failures in six hours while an open task has "
                    "no in-flight PR triggers automation-waste park (one more than "
                    "no_diff_cap=2 on the task row). That spacing reduces false parks on "
                    "flaky preflight while still stopping Composer reburn before a fourth "
                    "full agent run."
                ),
                "pause_on_automation_waste": True,
                "park_on_automation_waste": True,
                "note": (
                    "Project traffic controller (ftse-project-traffic): pause new "
                    "engineering-agent dispatch when monitored cursor/* PRs are CI-red "
                    "or merge-conflicting; comment to request fixes; dispatch scoped "
                    "conflict-resolve for eng branches; stop Composer reburn loops "
                    "(automation waste) by parking the burning task and pausing "
                    "dispatch; write grounded EOD digest. Does not merge PRs — merge "
                    "stays human or scoped auto-merge."
                ),
            },
            "hunter_url_monitor": {
                "enabled": True,
                "lookback_days": 30,
                "market_ids": ["euro_depth"],
                "note": (
                    "Re-live-fetch allowlist URLs from recently merged hunter tasks in the "
                    "scoped library markets. Known canonical replacements are applied in "
                    "filings.py; otherwise queue verify-rework or a low-priority "
                    "hunter_url_repair engineering task."
                ),
            },
        },
        "updated_at": None,
    }


def load_policy(path: Path | None = None) -> dict[str, Any]:
    path = path or DEFAULT_POLICY_PATH
    if not path.exists():
        return default_policy()
    data = read_json(path)
    base = default_policy()
    base.update(data)
    # Ensure nested defaults
    for key in (
        "budget",
        "model_review",
        "focus_graduation",
        "paper_fx",
        "macro_context",
        "director_worker",
        "ingest_effort_cascade",
        "engineering",
    ):
        merged = default_policy()[key]
        file_section = dict(data.get(key) or {})
        if key == "engineering":
            for sub in ("auto_merge", "queue_recovery", "traffic_control", "hunter_url_monitor"):
                sub_merged = dict(merged.get(sub) or {})
                sub_merged.update(dict(file_section.get(sub) or {}))
                merged[sub] = sub_merged
                file_section.pop(sub, None)
        merged.update(file_section)
        base[key] = merged
    base["budget"] = normalize_budget(base.get("budget"))
    if "ladder" in data or True:
        ladder = {
            "enabled": True,
            "layers": ["fundamentals", "screen_lite", "selective_research"],
            "min_metrics_for_screen": 25,
            "estimated_memo_usd": 0.4,
            "research_hard_cap": 50,
            # When True (default), research buy-tier shortlists across focus +
            # graduated markets — not only the focus market.
            "research_all_graduated": True,
            "last_run": None,
        }
        ladder.update(dict(data.get("ladder") or {}))
        base["ladder"] = ladder
    if "market_queue" not in base or base.get("market_queue") is None:
        base["market_queue"] = list(DEFAULT_MARKET_QUEUE)
    if not base.get("focus_market"):
        base["focus_market"] = DEFAULT_FOCUS_MARKET
    if not isinstance(base.get("graduated_markets"), list):
        base["graduated_markets"] = list(data.get("graduated_markets") or [])
    if not isinstance(base.get("ftse_equivalent_markets"), list):
        base["ftse_equivalent_markets"] = ["sp500"]
    return base


def normalize_budget(budget: dict[str, Any] | None) -> dict[str, Any]:
    """Normalize budget fields for the two-pool spend model."""
    budget = dict(budget or {})
    monthly = float(budget.get("plan_monthly_usd") or DEFAULT_PLAN_MONTHLY_USD)
    budget["plan_monthly_usd"] = monthly
    cap = float(budget.get("weekly_ops_cap_usd") or DEFAULT_WEEKLY_OPS_CAP_USD)
    budget["weekly_ops_cap_usd"] = round(max(0.0, cap), 2)
    raw_share = budget.get("weekly_ops_plan_credit_share_cap")
    if raw_share is None:
        share = DEFAULT_WEEKLY_OPS_PLAN_CREDIT_SHARE_CAP
    else:
        share = max(0.0, min(1.0, float(raw_share)))
    budget["weekly_ops_plan_credit_share_cap"] = share
    raw_token_warning = budget.get("token_usage_weekly_warning_raw_usd")
    if raw_token_warning is None or raw_token_warning == "":
        budget["token_usage_weekly_warning_raw_usd"] = None
    else:
        budget["token_usage_weekly_warning_raw_usd"] = round(max(0.0, float(raw_token_warning)), 4)
    if "enforce_weekly_ops_cap" not in budget:
        budget["enforce_weekly_ops_cap"] = True
    budget["estimated_spend_weekly_ops_usd_this_week"] = round(
        float(budget.get("estimated_spend_weekly_ops_usd_this_week") or 0.0), 4
    )
    budget["estimated_spend_catalogue_overlay_usd_this_week"] = round(
        float(budget.get("estimated_spend_catalogue_overlay_usd_this_week") or 0.0), 4
    )
    for legacy_key in (
        "allocation_basis",
        "weekly_usage_gbp",
        "gbp_usd_rate",
        "weekly_library_fraction",
        "weekly_library_usd",
        "enforce_weekly_research_cap",
    ):
        budget.pop(legacy_key, None)
    return budget


def save_policy(policy: dict[str, Any], path: Path | None = None) -> Path:
    path = path or DEFAULT_POLICY_PATH
    policy = dict(policy)
    policy["updated_at"] = datetime.now(UTC).isoformat()
    policy["budget"] = normalize_budget(policy.get("budget"))
    return write_json(path, policy, compact=False)


def review_model(
    path: Path | None = None,
    *,
    list_models_fn: Callable[[], list[str]] | None = None,
    api_key: str | None = None,
) -> dict[str, Any]:
    """Re-rank models available to the key and persist the cheapest pick."""
    available: list[str] | None = None
    if list_models_fn is not None:
        available = list(list_models_fn())
    elif api_key:
        from value_investor.verify_key import verify_cursor_api_key

        result = verify_cursor_api_key(api_key, list_models=True)
        if result.ok and result.models:
            available = [m.id for m in result.models]

    pick = recommend_cheapest_model(available)
    policy = load_policy(path)
    previous = (policy.get("research_model") or {}).get("model_id")
    policy["research_model"] = pick.to_dict()
    review = dict(policy.get("model_review") or {})
    history = list(review.get("history") or [])
    history.append(
        {
            "reviewed_at": datetime.now(UTC).isoformat(),
            "model_id": pick.model_id,
            "previous_model_id": previous,
            "pool": pick.pool,
            "available_count": len(available) if available is not None else None,
        }
    )
    review["history"] = history[-20:]
    review["last_reviewed_at"] = datetime.now(UTC).isoformat()
    policy["model_review"] = review
    save_policy(policy, path)
    return {"pick": pick.to_dict(), "changed": previous != pick.model_id, "previous": previous}


def focus_markets(policy: dict[str, Any] | None = None) -> list[str]:
    policy = policy or load_policy()
    market = str(policy.get("focus_market") or DEFAULT_FOCUS_MARKET).strip()
    return [market] if market else [DEFAULT_FOCUS_MARKET]


def is_surplus_spend_day(
    today: datetime | None = None,
    *,
    plan_refresh_day: int = DEFAULT_PLAN_REFRESH_DAY,
) -> bool:
    """True on the calendar day immediately before plan_refresh_day_of_month."""
    today = today or datetime.now(UTC)
    day = today.day
    refresh = max(1, min(28, int(plan_refresh_day)))
    # Day before refresh (handle month wrap: refresh on 1 → surplus is last day of month)
    if refresh == 1:
        # Last day of current month
        if today.month == 12:
            next_month = today.replace(year=today.year + 1, month=1, day=1)
        else:
            next_month = today.replace(month=today.month + 1, day=1)
        last_day = (next_month - timedelta(days=1)).day
        return day == last_day
    return day == refresh - 1


def weekly_ops_budget_status(
    policy: dict[str, Any] | None = None,
    *,
    estimated_memo_usd: float | None = None,
) -> dict[str, Any]:
    """Ring-fenced envelope for orchestrator weekly runs (email + ladder research)."""
    policy = policy or load_policy()
    budget = normalize_budget(policy.get("budget"))
    ladder = policy.get("ladder") or {}
    memo = float(
        estimated_memo_usd
        if estimated_memo_usd is not None
        else (ladder.get("estimated_memo_usd") or 0.4)
    )
    cap = float(budget.get("weekly_ops_cap_usd") or DEFAULT_WEEKLY_OPS_CAP_USD)
    spent_ops = float(budget.get("estimated_spend_weekly_ops_usd_this_week") or 0.0)
    spent_total = float(budget.get("estimated_spend_usd_this_week") or 0.0)
    remaining = max(0.0, round(cap - spent_ops, 4))
    enforce = bool(budget.get("enforce_weekly_ops_cap", True))
    constraining = bool(enforce and remaining < memo)
    near_limit = bool(enforce and cap > 0 and (remaining / cap) <= NEAR_LIMIT_REMAINING_FRACTION)
    monthly = float(budget.get("plan_monthly_usd") or 0.0)
    share = float(
        budget.get("weekly_ops_plan_credit_share_cap") or DEFAULT_WEEKLY_OPS_PLAN_CREDIT_SHARE_CAP
    )
    warning_usd = round(max(0.0, monthly * share), 2)
    spent_over_warning = bool(monthly > 0 and warning_usd > 0 and spent_ops >= warning_usd)
    near_warning = bool(
        monthly > 0
        and warning_usd > 0
        and spent_ops >= warning_usd * PLAN_CREDIT_NEAR_WARNING_FRACTION
        and not spent_over_warning
    )
    cap_above_warning = bool(monthly > 0 and warning_usd > 0 and cap > warning_usd)
    return {
        "pool": SPEND_POOL_WEEKLY_OPS,
        "plan_monthly_usd": monthly,
        "weekly_ops_plan_credit_share_cap": share,
        "weekly_ops_plan_credit_warning_usd": warning_usd,
        "weekly_ops_plan_credit_ceiling_usd": warning_usd,
        "weekly_ops_plan_credit_warning": spent_over_warning,
        "weekly_ops_plan_credit_near_warning": near_warning,
        "weekly_ops_cap_exceeds_plan_share": cap_above_warning,
        "weekly_ops_cap_usd": cap,
        "estimated_spend_weekly_ops_usd_this_week": spent_ops,
        "estimated_spend_usd_this_week": spent_total,
        "remaining_weekly_ops_usd": remaining,
        "estimated_memo_usd": memo,
        "enforce_weekly_ops_cap": enforce,
        "constraining": constraining,
        "near_limit": near_limit,
        "flag": (
            "constraining"
            if constraining
            else ("near_limit" if near_limit else ("enforced" if enforce else "unconstrained"))
        ),
        "note": (
            "Weekly orchestrator envelope is constraining — raise weekly_ops_cap_usd, "
            "wait for week rollover, or set enforce_weekly_ops_cap=false."
            if constraining
            else (
                "Weekly orchestrator envelope nearly spent (≤20% remaining)."
                if near_limit
                else (
                    "Estimated weekly_ops reached the 15% plan-credit pseudo limit "
                    f"(${warning_usd:.2f}) — warning only, not a hard cap."
                    if spent_over_warning
                    else (
                        "Estimated weekly_ops is near the 15% plan-credit pseudo "
                        f"limit (${warning_usd:.2f}) — warning only, not a hard cap."
                        if near_warning
                        else None
                    )
                )
            )
        ),
    }


def research_model_id(policy: dict[str, Any] | None = None) -> str:
    policy = policy or load_policy()
    model = policy.get("research_model") or {}
    return str(model.get("model_id") or "composer-2.5")


def weekly_ops_cap_usd(policy: dict[str, Any] | None = None) -> float:
    policy = policy or load_policy()
    budget = normalize_budget(policy.get("budget"))
    return float(budget.get("weekly_ops_cap_usd") or DEFAULT_WEEKLY_OPS_CAP_USD)


def enforce_weekly_ops_cap(policy: dict[str, Any] | None = None) -> bool:
    policy = policy or load_policy()
    budget = policy.get("budget") or {}
    return bool(budget.get("enforce_weekly_ops_cap", True))


def remaining_weekly_ops_usd(policy: dict[str, Any] | None = None) -> float:
    policy = policy or load_policy()
    budget = normalize_budget(policy.get("budget"))
    cap = float(budget.get("weekly_ops_cap_usd") or DEFAULT_WEEKLY_OPS_CAP_USD)
    spent = float(budget.get("estimated_spend_weekly_ops_usd_this_week") or 0.0)
    return max(0.0, round(cap - spent, 4))


def _sync_week_rollover(budget: dict[str, Any]) -> None:
    now = datetime.now(UTC)
    week_id = now.strftime("%G-W%V")
    if budget.get("week_id") != week_id:
        budget["week_id"] = week_id
        budget["estimated_spend_usd_this_week"] = 0.0
        budget["estimated_spend_weekly_ops_usd_this_week"] = 0.0
        budget["estimated_spend_catalogue_overlay_usd_this_week"] = 0.0


def estimate_agent_spend_usd(agent_calls: int, *, memo_usd: float = 0.4) -> float:
    """Heuristic Cursor spend from a count of agent invocations."""
    return round(max(0, int(agent_calls)) * float(memo_usd), 4)


def record_email_run_spend(
    *,
    deep_analysis_ran: bool,
    research_created: int = 0,
    research_updated: int = 0,
    gap_fill_revisions: int = 0,
    post_run_review_ran: bool = False,
    memo_usd: float = 0.4,
    path: Path | None = None,
) -> dict[str, Any]:
    """Record estimated spend from a weekly email report run into weekly_ops."""
    calls = int(research_created) + int(research_updated) + int(gap_fill_revisions)
    if deep_analysis_ran:
        calls += 1
    if post_run_review_ran:
        calls += 1
    amount = estimate_agent_spend_usd(calls, memo_usd=memo_usd)
    if amount <= 0:
        return weekly_ops_budget_status(load_policy(path))
    record_estimated_spend(amount, path, pool=SPEND_POOL_WEEKLY_OPS)
    return weekly_ops_budget_status(load_policy(path))


def record_estimated_spend(
    amount_usd: float,
    path: Path | None = None,
    *,
    pool: str = SPEND_POOL_AD_HOC,
) -> dict[str, Any]:
    """Accumulate estimated Cursor spend against weekly / cycle budgets."""
    if pool not in VALID_SPEND_POOLS:
        raise ValueError(
            f"Unknown spend pool {pool!r}; expected one of {sorted(VALID_SPEND_POOLS)}"
        )
    policy = load_policy(path)
    budget = dict(policy.get("budget") or {})
    now = datetime.now(UTC)
    cycle_day = int(budget.get("plan_refresh_day_of_month") or 1)
    cycle_id = f"{now.year}-{now.month:02d}-d{cycle_day}"
    _sync_week_rollover(budget)
    if budget.get("cycle_id") != cycle_id:
        budget["cycle_id"] = cycle_id
        budget["estimated_spend_usd_this_cycle"] = 0.0
    budget["estimated_spend_usd_this_week"] = round(
        float(budget.get("estimated_spend_usd_this_week") or 0.0) + float(amount_usd), 4
    )
    budget["estimated_spend_usd_this_cycle"] = round(
        float(budget.get("estimated_spend_usd_this_cycle") or 0.0) + float(amount_usd), 4
    )
    if pool == SPEND_POOL_WEEKLY_OPS:
        budget["estimated_spend_weekly_ops_usd_this_week"] = round(
            float(budget.get("estimated_spend_weekly_ops_usd_this_week") or 0.0)
            + float(amount_usd),
            4,
        )
    policy["budget"] = normalize_budget(budget)
    save_policy(policy, path)
    return normalize_budget(load_policy(path).get("budget"))


def spend_since_checkpoint_usd(policy: dict[str, Any] | None = None) -> float:
    """Estimated spend accumulated since the last approval checkpoint."""
    policy = policy or load_policy()
    ladder = policy.get("ladder") or {}
    return float(ladder.get("spend_since_checkpoint_usd") or 0.0)


def spend_checkpoint_usd(policy: dict[str, Any] | None = None) -> float:
    """Configured spend checkpoint size (default $60)."""
    policy = policy or load_policy()
    ladder = policy.get("ladder") or {}
    return float(ladder.get("spend_checkpoint_usd") or DEFAULT_SPEND_CHECKPOINT_USD)


def record_spend_with_checkpoint(
    amount_usd: float,
    path: Path | None = None,
    *,
    checkpoint_usd: float | None = None,
) -> dict[str, Any]:
    """
    Record estimated spend and return checkpoint status.

    When ``spend_since_checkpoint_usd`` reaches ``checkpoint_usd``, callers
    should pause and request human approval before continuing research.
    """
    policy = load_policy(path)
    budget = record_estimated_spend(amount_usd, path)
    policy = load_policy(path)
    ladder = dict(policy.get("ladder") or {})
    since = round(float(ladder.get("spend_since_checkpoint_usd") or 0.0) + float(amount_usd), 4)
    ladder["spend_since_checkpoint_usd"] = since
    limit = float(checkpoint_usd if checkpoint_usd is not None else spend_checkpoint_usd(policy))
    ladder["spend_checkpoint_usd"] = limit
    policy["ladder"] = ladder
    save_policy(policy, path)
    return {
        "budget": budget,
        "spend_since_checkpoint_usd": since,
        "spend_checkpoint_usd": limit,
        "checkpoint_reached": since >= limit,
        "remaining_until_checkpoint_usd": round(max(0.0, limit - since), 4),
    }


def approve_spend_checkpoint(path: Path | None = None) -> dict[str, Any]:
    """Reset spend-since-checkpoint after human approval to continue research."""
    policy = load_policy(path)
    ladder = dict(policy.get("ladder") or {})
    ladder["spend_since_checkpoint_usd"] = 0.0
    ladder["last_checkpoint_approved_at"] = datetime.now(UTC).isoformat()
    policy["ladder"] = ladder
    save_policy(policy, path)
    return {
        "spend_since_checkpoint_usd": 0.0,
        "spend_checkpoint_usd": spend_checkpoint_usd(policy),
        "approved_at": ladder["last_checkpoint_approved_at"],
    }


def grow_ticker_budget(
    policy: dict[str, Any] | None = None,
    *,
    base_max_tickers: int = 40,
    surplus_max_tickers: int = 120,
    today: datetime | None = None,
) -> dict[str, Any]:
    """
    Translate plan budget policy into a fundamentals grow size for the focus market.

    Fundamentals grow is Yahoo-side (no Cursor credits). Orchestrator selective
    research is capped by ``budget.weekly_ops_cap_usd``. On surplus day we
    accelerate fundamentals grow before the plan refresh.
    """
    policy = policy or load_policy()
    budget = normalize_budget(policy.get("budget"))
    refresh_day = int(budget.get("plan_refresh_day_of_month") or 1)
    surplus = bool(budget.get("surplus_day_before_refresh", True)) and is_surplus_spend_day(
        today, plan_refresh_day=refresh_day
    )
    max_tickers = surplus_max_tickers if surplus else base_max_tickers
    ops_status = weekly_ops_budget_status(policy)
    cap = float(ops_status["weekly_ops_cap_usd"])
    remaining = float(ops_status["remaining_weekly_ops_usd"])
    enforce = bool(ops_status["enforce_weekly_ops_cap"])
    return {
        "focus_markets": focus_markets(policy),
        "max_tickers": max_tickers,
        "surplus_day": surplus,
        "weekly_ops_cap_usd": cap,
        "remaining_weekly_ops_usd": remaining,
        "enforce_weekly_ops_cap": enforce,
        "constraining": ops_status["constraining"],
        "near_limit": ops_status["near_limit"],
        "budget_flag": ops_status["flag"],
        "research_model": research_model_id(policy),
        "allow_research": (not enforce) or remaining > 0 or surplus,
        "weekly_ops_research_budget_usd": (
            None if not enforce else round(remaining + (cap if surplus else 0.0), 4)
        ),
    }
