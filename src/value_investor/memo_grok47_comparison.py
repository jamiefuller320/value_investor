"""Grok-4.7 memo model comparison (L701). Observe-only.

Owner, 2026-12-01: start the comparison L701 already specified. Add the
grok-4.7 rate, then run the same 12 frozen names and the same rule v2 against
``grok-4.7`` instead of ``grok-4.6``. The first comparison and the L702
shadow-pair run stay on ``grok-4.6``. This does not re-select names and does
not scale the thresholds.

The name list is copied from the first comparison's manifest, declared before
any grok-4.7 memo exists. Generation and the judge write only
``docs/data/memo_model_comparison_grok47/``. Nothing writes the research store,
the memo log, the strategy book, or the other comparison stores.

Runbook: docs/ops/memo-model-comparison.md#grok-47-comparison-l701
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from value_investor import memo_model_comparison as mmc
from value_investor.agent_model_policy import (
    GROK_47_CACHE_READ_PER_M,
    GROK_47_FAST_AND_LONG_MULTIPLIER,
    GROK_47_FAST_OR_LONG_MULTIPLIER,
    GROK_47_INPUT_PER_M,
    GROK_47_LONG_CONTEXT_TOKENS,
    GROK_47_MODEL_ID,
    GROK_47_OUTPUT_PER_M,
)
from value_investor.memo_usable_data import RULE as USABLE_DATA_RULE
from value_investor.memo_usable_data import decide_store as decide_usable_data
from value_investor.storage import write_json

COMPARISON_ID = "memo-model-comparison-grok47-v1"
STORE_REL = Path("docs/data/memo_model_comparison_grok47")
WORK_REL = Path("output/memo_model_comparison_grok47")
SOURCE_MANIFEST = Path("docs/data/memo_model_comparison/manifest.json")
CHALLENGER_MODEL = GROK_47_MODEL_ID
DECLARED_ON = "2026-12-01"
JOB = "memo_model_comparison_grok47"
TITLE_PREFIX = "Grok-4.7 "
OPS_DOC = "docs/ops/memo-model-comparison.md#grok-47-comparison-l701"
# Owner, 2026-12-06: $29 for one more sp500 SNDK BA call. Owner, 2026-12-12: $40,
# so the owed empty-reply retry is paid with headroom. Not a new weekly budget.
EARLIER_JUDGE_CAP_USD = 29.0
JUDGE_CAP_USD = 40.0
NAMES_NOTE = (
    "The 12 names frozen on 2026-11-10 for the first comparison. Not re-selected. "
    "The L702 shadow-pair comparison is a different run and stays on grok-4.6."
)


def store_dir(repo_root: Path) -> Path:
    return Path(repo_root) / STORE_REL


def apply_owner_judge_cap(manifest: dict[str, Any]) -> dict[str, Any]:
    """Raise only this comparison's judge cap. The memo cap and weekly reserve stay."""
    updated = dict(manifest)
    budget = dict(updated.get("budget") or {})
    previous = float(budget.get("judge_cap_usd") or mmc.JUDGE_BUDGET_CAP_USD)
    memo_cap = float(budget.get("cap_usd") or 0.0)
    budget["judge_cap_usd"] = JUDGE_CAP_USD
    budget["comparison_cap_usd"] = round(memo_cap + JUDGE_CAP_USD, 2)
    updated["budget"] = budget
    judge = dict(updated.get("judge") or {})
    judge["cap_usd"] = JUDGE_CAP_USD
    updated["judge"] = judge
    updated["judge_cap_override"] = {
        "amended_on": "2026-12-12",
        "owner": "James Fuller",
        "owner_quote": "Let's increase the judge's budget to $40.",
        "previous_judge_cap_usd": EARLIER_JUDGE_CAP_USD,
        "judge_cap_usd": JUDGE_CAP_USD,
        "comparison_cap_usd": budget["comparison_cap_usd"],
        "reason": (
            "Spend is $28.20 of $29. The sp500 SNDK BA order still owes its empty-reply "
            "retry (about $0.94), which $29 cannot pay. $40 pays it with headroom. The "
            "usable-data decision does not read the judge, so the retry does not change it. "
            "The memo cap stays $22. The weekly_ops reserve is unchanged. Does not rememo. "
            "Does not start L702."
        ),
        "doc": OPS_DOC,
        "earlier": {
            "amended_on": "2026-12-06",
            "owner": "James Fuller",
            "previous_judge_cap_usd": previous,
            "judge_cap_usd": EARLIER_JUDGE_CAP_USD,
            "comparison_cap_usd": round(memo_cap + EARLIER_JUDGE_CAP_USD, 2),
            "reason": (
                "Spend stopped at $27.26. One more sp500 SNDK BA judge call is about $0.94. "
                "The cap is $29, one dollar over $28, enough for that call and not "
                "a second one after it. The memo cap stays $22. The weekly_ops reserve is "
                "unchanged. Does not rememo. Does not start L702."
            ),
        },
    }
    return updated


def rate_card() -> dict[str, Any]:
    """Owner rate (2026-12-01). The comparison prices the base id."""
    return {
        "model_id": CHALLENGER_MODEL,
        "input_per_m_usd": GROK_47_INPUT_PER_M,
        "cache_read_per_m_usd": GROK_47_CACHE_READ_PER_M,
        "output_per_m_usd": GROK_47_OUTPUT_PER_M,
        "fast_or_long_context_multiplier": GROK_47_FAST_OR_LONG_MULTIPLIER,
        "fast_and_long_context_multiplier": GROK_47_FAST_AND_LONG_MULTIPLIER,
        "long_context_tokens": GROK_47_LONG_CONTEXT_TOKENS,
        "priced_as": "base (not fast, context under 500k tokens)",
    }


def _source_manifest(repo_root: Path) -> dict[str, Any]:
    source = mmc.load_json(Path(repo_root) / SOURCE_MANIFEST)
    if not source or not source.get("names"):
        raise FileNotFoundError(f"{SOURCE_MANIFEST} missing; the name set is not frozen")
    return source


def declare_manifest(repo_root: Path, now: datetime | None = None) -> dict[str, Any]:
    """Rule v2 manifest for grok-4.7. Refuses unless grok-4.7 is the strongest Grok."""
    root = Path(repo_root)
    source = _source_manifest(root)
    challenger = mmc.strongest_configured_grok()
    if challenger != CHALLENGER_MODEL:
        raise ValueError(
            f"L701 challenger must be {CHALLENGER_MODEL}; strongest configured Grok is {challenger}"
        )
    if source.get("models", {}).get("challenger") == CHALLENGER_MODEL:
        raise ValueError("refusing to retarget the first comparison")
    names = [dict(entry) for entry in source["names"]]
    if len(names) != 12 or len({entry["slug"] for entry in names}) != 12:
        raise ValueError("the frozen name set is not 12 distinct names")
    moment = now or datetime.now(UTC)
    models = (mmc.INCUMBENT_MODEL, CHALLENGER_MODEL)
    base = {
        "schema_version": mmc.SCHEMA_VERSION,
        "comparison_id": COMPARISON_ID,
        "generated_at": moment.isoformat(),
        "selected_before": source.get("selected_before"),
        "rule_version": source.get("rule_version"),
        "selection_rule": source.get("selection_rule"),
        "names_source": str(SOURCE_MANIFEST),
        "names_note": NAMES_NOTE,
        "markets": list(source.get("markets") or []),
        "names": names,
        "models": {"incumbent": mmc.INCUMBENT_MODEL, "challenger": CHALLENGER_MODEL},
        "budget": {
            "cap_usd": mmc.BUDGET_CAP_USD,
            "estimated_usd_per_memo": {model: mmc.estimated_memo_usd(model) for model in models},
            "estimated_total_usd": mmc.estimated_total_usd(len(names), models),
            "pool": mmc.SPEND_POOL_WEEKLY_OPS,
            "strategy_book_reserve_usd": mmc.STRATEGY_BOOK_RESERVE_USD,
            "rate_card": rate_card(),
        },
        "declaration": {
            "declared_on": DECLARED_ON,
            "owner_decision": (
                "Start the grok-4.7 comparison (L701) on the frozen 12 names. "
                "Do not start the wider L702 comparison. grok-4.6 stays its challenger."
            ),
            "before_any_results": True,
            "state_at_declaration": "no grok-4.7 memo, judgement or decision",
            "doc": OPS_DOC,
        },
        "observe_only": True,
        "influences_live": False,
    }
    return mmc.amend_rule_v2(base, store=store_dir(root))


def _require_declared(manifest: dict[str, Any]) -> None:
    if manifest.get("comparison_id") != COMPARISON_ID:
        raise ValueError(f"manifest is {manifest.get('comparison_id')}, not {COMPARISON_ID}")
    expected = {"incumbent": mmc.INCUMBENT_MODEL, "challenger": CHALLENGER_MODEL}
    if manifest.get("models") != expected:
        raise ValueError(f"manifest models {manifest.get('models')} are not {expected}")
    if manifest.get("decision_rule_version") != mmc.DECISION_RULE_VERSION:
        raise ValueError("manifest is not rule v2")


def run_generation(repo_root: Path, **kwargs: Any) -> dict[str, Any]:
    root = Path(repo_root)
    manifest = mmc.load_json(store_dir(root) / "manifest.json")
    if manifest is None:
        raise FileNotFoundError(f"{store_dir(root) / 'manifest.json'} missing; run declare first")
    _require_declared(manifest)
    return mmc.run_generation(
        root,
        store_rel=STORE_REL,
        work_rel=WORK_REL,
        job=JOB,
        cap_usd=mmc.memo_cap_usd(manifest),
        **kwargs,
    )


def run_judge(repo_root: Path, **kwargs: Any) -> dict[str, Any]:
    root = Path(repo_root)
    manifest = mmc.load_json(store_dir(root) / "manifest.json")
    if manifest is None:
        raise FileNotFoundError(f"{store_dir(root) / 'manifest.json'} missing; run declare first")
    _require_declared(manifest)
    return mmc.run_judge(root, store_rel=STORE_REL, work_rel=WORK_REL, **kwargs)


def due_for_generation(repo_root: Path) -> bool:
    return mmc.due_for_generation(Path(repo_root), STORE_REL)


def due_for_judge(repo_root: Path) -> bool:
    return mmc.due_for_judge(Path(repo_root), STORE_REL)


def findings(repo_root: Path, now: datetime | None = None) -> list[dict[str, Any]]:
    """Read-only lifecycle findings. No finding when this comparison was never declared.

    This comparison does not ask for a calibration sample. A usable-data decision
    on file is reported instead.
    """
    root = Path(repo_root)
    store = store_dir(root)
    if mmc.load_json(store / "manifest.json") is None and not store.exists():
        return []
    rows = [
        row
        for row in mmc.findings(root, now, store_rel=STORE_REL, title_prefix=TITLE_PREFIX)
        if "calibration" not in row["title"].lower()
    ]
    decision = mmc.load_json(store / "decision.json") or {}
    if decision.get("rule") == USABLE_DATA_RULE:
        wins = decision.get("pair_wins") or {}
        l702 = decision.get("l702") or {}
        rows.append(
            {
                "severity": "info",
                "category": "research",
                "title": "Grok-4.7 memo model comparison decided on usable data",
                "summary": (
                    f"Outcome {decision.get('outcome')} "
                    f"({decision.get('better_model') or 'neither'}). "
                    f"Pairs {wins.get('incumbent', 0)} incumbent, "
                    f"{wins.get('challenger', 0)} challenger, {wins.get('tie', 0)} ties. "
                    "Human calibration is not used. Presentation is not the score. "
                    f"L702 eligible {str(bool(l702.get('eligible'))).lower()}, started false. "
                    "Observe-only. The live memo model is unchanged."
                ),
                "auto_fixable": False,
            }
        )
    return rows


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Grok-4.7 memo model comparison (L701)")
    parser.add_argument("--repo-root", type=Path, default=Path())
    parser.add_argument("--now", help="Override the run timestamp (ISO-8601)")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("declare", help="Write the pre-declared manifest (refuses to overwrite)")
    gen = sub.add_parser("generate", help="Generate missing memos for both models")
    gen.add_argument("--apply", action="store_true")
    gen.add_argument("--if-due", action="store_true")
    jud = sub.add_parser("judge", help="Judge every generated pair blind in both orders")
    jud.add_argument("--apply", action="store_true")
    jud.add_argument("--if-due", action="store_true")
    slv = sub.add_parser("salvage", help="Re-read failed judge replies with the JSON repair")
    slv.add_argument("--apply", action="store_true")
    dec = sub.add_parser(
        "decide",
        help="Record the usable-data decision. Does not ask for a calibration sample",
    )
    dec.add_argument("--apply", action="store_true")
    sub.add_parser("status", help="Print the ops findings")
    args = parser.parse_args(argv)
    root = args.repo_root
    store = store_dir(root)
    now = datetime.now(UTC)
    if args.now:
        parsed = datetime.fromisoformat(args.now.replace("Z", "+00:00"))
        now = parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)

    if args.command == "declare":
        path = store / "manifest.json"
        if path.is_file():
            print(f"{path} exists; the comparison is declared.")
            return 1
        try:
            manifest = declare_manifest(root, now)
        except (OSError, ValueError, FileNotFoundError) as exc:
            print(f"Refusing to declare: {exc}")
            return 1
        write_json(path, manifest, compact=False)
        print(mmc.json_dumps(manifest))
        return 0

    if args.command == "generate":
        if args.if_due and not due_for_generation(root):
            print("Nothing due: comparison ready, capped, or not declared.")
            return 0
        manifest = mmc.load_json(store / "manifest.json")
        if manifest is None:
            print("manifest.json missing; run declare first")
            return 1
        if not args.apply:
            print(mmc.json_dumps({"names": len(manifest["names"]), "budget": manifest["budget"]}))
            return 0
        from value_investor.cursor_api_key import resolve_cursor_api_key

        api_key, _env = resolve_cursor_api_key()
        status = run_generation(root, now=now, api_key=api_key)
        view = {
            k: status.get(k)
            for k in ("state", "complete_pairs", "spend", "errors", "runtime_models")
        }
        print(mmc.json_dumps(view))
        return 1 if status.get("errors") and status.get("state") != mmc.STATE_GENERATED else 0

    if args.command == "judge":
        if args.if_due and not due_for_judge(root):
            print("Nothing due: generation unfinished, judge done, or judge capped.")
            return 0
        if not args.apply:
            print(
                mmc.json_dumps(
                    mmc.load_json(store / "judge_status.json") or {"state": "not started"}
                )
            )
            return 0
        from value_investor.cursor_api_key import resolve_cursor_api_key

        api_key, _env = resolve_cursor_api_key()
        status = run_judge(root, now=now, api_key=api_key)
        print(
            mmc.json_dumps({k: status.get(k) for k in ("state", "judged_pairs", "spend", "errors")})
        )
        return 1 if status.get("errors") and status.get("state") != mmc.JUDGE_STATE_DONE else 0

    if args.command == "salvage":
        result = mmc.salvage_judge_store(
            root, now=now, store_rel=STORE_REL, work_rel=WORK_REL, apply=args.apply
        )
        print(mmc.json_dumps(result))
        return 0

    if args.command == "decide":
        try:
            verdict = decide_usable_data(store, now=now)
        except FileNotFoundError as exc:
            print(str(exc))
            return 1
        if args.apply:
            write_json(store / "decision.json", verdict, compact=False)
        print(mmc.json_dumps(verdict))
        return 0

    print(mmc.json_dumps(findings(root, now)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
