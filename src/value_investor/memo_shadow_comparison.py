"""Second memo model comparison: the blind judge on L703 shadow pairs (L702).

Owner, 2026-11-29: run the larger comparison on pairs the L703 outcome shadow
already writes for real strategy-book signals, instead of paying for a fresh
manifest; scale the first comparison's pass thresholds in proportion. The
pair rule and thresholds are written into ``manifest.json`` by ``declare``
before any pair is imported or judged.

``import`` copies eligible shadow pairs into the comparison store in the first
comparison's file layout, so ``memo_model_comparison.run_judge`` and
``decide`` run unchanged on it. No memo is generated here. Observe-only:
nothing writes the research store, the memo log or the strategy book.

Runbook: docs/ops/memo-model-comparison.md#second-comparison-l703-shadow-pairs-owner-2026-11-29
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from value_investor import memo_model_comparison as mmc
from value_investor.storage import write_json
from value_investor.strategy_book_memo_model_shadow import (
    CHALLENGER_MODEL,
    INCUMBENT_MODEL,
    MEMO_LOG_NAME,
    MODELS,
)

COMPARISON_ID = "memo-model-comparison-l703-shadow-v1"
STORE_REL = Path("docs/data/memo_model_comparison_shadow")
WORK_REL = Path("output/memo_model_comparison_shadow")
MEMO_LOG_REL = Path("docs/data") / MEMO_LOG_NAME
DECLARED_ON = "2026-11-29"
VARIANT = "v2-scaled-24-shadow"
TARGET_PAIRS = 24
# The first comparison's rule (10 of 12, 8 / 3, sample 4) scaled to 24 pairs.
THRESHOLDS = {
    "min_complete_pairs": 20,
    "min_challenger_preferred": 16,
    "max_incumbent_preferred": 6,
    "calibration_min_sample": 6,
}
# 24 pairs x 2 orders at the judge's estimate, plus room for retries.
JUDGE_CAP_USD = 56.0
TITLE_PREFIX = "Shadow-pair "
TITLE_COLLECTING = "Shadow-pair memo comparison collecting pairs"
# Objective assessment replaces owner calibration (owner 2026-12-28).
TITLE_AWAITING_OBJECTIVE = "Shadow-pair memo model comparison awaiting objective assessment"
TITLE_OBJECTIVE_READY = "Shadow-pair memo model comparison ready for objective decide"
TITLE_OBJECTIVE_STALE = "Shadow-pair memo model comparison objective decide stale"
TITLE_OBJECTIVE_DECIDED = "Shadow-pair memo model comparison decided on objective data"
OPS_DOC = "docs/ops/memo-model-comparison.md#second-comparison-l703-shadow-pairs-owner-2026-11-29"

PAIR_RULE = (
    f"The first {TARGET_PAIRS} L703 shadow signals (market, ticker, signal session), in "
    "order of the later of the two memos' finish times and then the slug, where: both "
    f"{INCUMBENT_MODEL} and {CHALLENGER_MODEL} memos were requested; both memo texts are "
    "stored; both memos read the same sources digest; that digest has a recorded git "
    "commit; and the sources rebuild from that commit to the same digest. Memos written "
    "before text storage began (2026-11-29) are not eligible. Each imported pair is final."
)


def store_dir(repo_root: Path) -> Path:
    return Path(repo_root) / STORE_REL


def _slug(market: str, ticker: str, session: str) -> str:
    return mmc._slug(market, f"{ticker}__{session}")


def blind_labels(slug: str) -> dict[str, str]:
    """Per-pair coin flip for which model is memo A, keyed on this comparison's id."""
    flip = int(hashlib.sha256(f"{COMPARISON_ID}|{slug}".encode()).hexdigest(), 16) % 2
    first, second = (
        (INCUMBENT_MODEL, CHALLENGER_MODEL) if flip == 0 else (CHALLENGER_MODEL, INCUMBENT_MODEL)
    )
    return {"A": first, "B": second}


def declare_manifest(now: datetime) -> dict[str, Any]:
    """The pre-declared manifest. Names are filled by ``import`` under ``PAIR_RULE``."""
    per_call = mmc.estimated_memo_usd(mmc.JUDGE_MODEL)
    calls = TARGET_PAIRS * len(mmc.JUDGE_ORDERS)
    return {
        "schema_version": mmc.SCHEMA_VERSION,
        "comparison_id": COMPARISON_ID,
        "generated_at": now.isoformat(),
        "source": "l703_shadow_pairs",
        "pair_rule": PAIR_RULE,
        "target_pairs": TARGET_PAIRS,
        "names": [],
        "models": {"incumbent": INCUMBENT_MODEL, "challenger": CHALLENGER_MODEL},
        "decision_rule_version": mmc.DECISION_RULE_VERSION,
        "decision_rule_variant": VARIANT,
        "decision_thresholds": dict(THRESHOLDS),
        "declaration": {
            "declared_on": DECLARED_ON,
            "owner_decision": (
                "Judge the L703 shadow pairs instead of a fresh manifest; scale the first "
                "comparison's thresholds in proportion (at least 20 of 24 complete, "
                "challenger preferred on at least 16, incumbent on at most 6; owner "
                "calibration was later replaced by objective PIT assessment)."
            ),
            "before_any_results": True,
            "state_at_declaration": "no shadow memo text stored; nothing imported or judged",
            "doc": OPS_DOC,
        },
        "judge": {
            "model": mmc.JUDGE_MODEL,
            "family": mmc.model_family(mmc.JUDGE_MODEL),
            "orders": list(mmc.JUDGE_ORDERS),
            "rubric": list(mmc.RUBRIC),
            "max_attempts": mmc.JUDGE_MAX_ATTEMPTS,
            "calls": calls,
            "cap_usd": JUDGE_CAP_USD,
        },
        "budget": {
            "generation_usd": 0.0,
            "generation_note": "memos are written and paid for by the L703 shadow",
            "judge_cap_usd": JUDGE_CAP_USD,
            "judge_estimated_usd_per_call": per_call,
            "judge_estimated_total_usd": round(per_call * calls, 2),
            "pool": mmc.SPEND_POOL_WEEKLY_OPS,
            "strategy_book_reserve_usd": mmc.STRATEGY_BOOK_RESERVE_USD,
        },
        "observe_only": True,
        "influences_live": False,
    }


def _read_log(root: Path) -> list[dict[str, Any]]:
    path = root / MEMO_LOG_REL
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def eligible_pairs(root: Path) -> list[dict[str, Any]]:
    """Shadow pairs that pass ``PAIR_RULE`` up to the sources rebuild, in import order."""
    latest: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for row in _read_log(root):
        if row.get("action") != "requested" or not row.get("memo_path"):
            continue
        inputs = row.get("inputs") or {}
        if not inputs.get("sha256") or not inputs.get("git_commit"):
            continue
        key = (str(row["market"]), str(row["ticker"]), str(row["session"]), str(row["model"]))
        latest.setdefault(key, row)
    pairs = []
    for (market, ticker, session, model), row in latest.items():
        if model != INCUMBENT_MODEL:
            continue
        other = latest.get((market, ticker, session, CHALLENGER_MODEL))
        if other is None or other["inputs"]["sha256"] != row["inputs"]["sha256"]:
            continue
        pairs.append(
            {
                "slug": _slug(market, ticker, session),
                "market": market,
                "ticker": ticker,
                "session": session,
                "rows": {INCUMBENT_MODEL: row, CHALLENGER_MODEL: other},
                "finished": max(str(row.get("finished_at")), str(other.get("finished_at"))),
            }
        )
    return sorted(pairs, key=lambda p: (p["finished"], p["slug"]))


def _memo_record(
    root: Path, row: dict[str, Any], *, label: str, slug: str, snap: Path, as_of: str
) -> dict[str, Any] | None:
    text = mmc.load_json(root / str(row["memo_path"])) or {}
    raw = str(text.get("raw_text") or "")
    if not raw.strip() or hashlib.sha256(raw.encode("utf-8")).hexdigest() != text.get("raw_sha256"):
        return None
    verdict = text.get("verdict")
    return {
        "label": label,
        "slug": slug,
        "as_of": as_of,
        "inputs": row["inputs"],
        "ok": True,
        "verdict": verdict,
        "risk": None,
        "confidence": None,
        "rationale": text.get("rationale"),
        "risk_tags": [],
        "book_effect": mmc.book_effect(verdict, "buy"),
        "raw_text": raw,
        "checks": mmc.score_memo(raw, sources_dir=snap, as_of=date.fromisoformat(as_of)),
        "source_memo": str(row["memo_path"]),
    }


def run_import(repo_root: Path, *, now: datetime | None = None) -> dict[str, Any]:
    """Import eligible shadow pairs until ``TARGET_PAIRS``; idempotent, never re-imports."""
    root = Path(repo_root)
    store = store_dir(root)
    moment = now or datetime.now(UTC)
    manifest = mmc.load_json(store / "manifest.json")
    if manifest is None:
        raise FileNotFoundError(f"{store / 'manifest.json'} missing; run declare first")
    if manifest.get("decision_thresholds") != THRESHOLDS or tuple(manifest["models"].values()) != (
        INCUMBENT_MODEL,
        CHALLENGER_MODEL,
    ):
        raise ValueError("manifest does not match the declared rule; refusing to import")
    status = mmc.load_json(store / "status.json") or {
        "schema_version": mmc.SCHEMA_VERSION,
        "comparison_id": COMPARISON_ID,
        "state": mmc.STATE_SELECTED,
        "pairs": {},
        "skipped": {},
        "spend": {"estimated_usd": 0.0, "memos_called": 0, "cap_usd": 0.0},
        "prompt_sha256": {},
        "observe_only": True,
        "influences_live": False,
    }
    status["last_run_at"] = moment.isoformat()
    status["generated_at"] = moment.isoformat()
    status["errors"] = []
    if status.get("state") == mmc.STATE_GENERATED:
        return _persist(store, "status.json", status)
    key = mmc.load_json(store / "blind_key.json") or {"comparison_id": COMPARISON_ID, "names": {}}
    names = list(manifest.get("names") or [])
    known = {entry["slug"] for entry in names}
    for pair in eligible_pairs(root):
        if len(names) >= TARGET_PAIRS:
            break
        slug = pair["slug"]
        if slug in known or slug in status["skipped"]:
            continue
        inc_row = pair["rows"][INCUMBENT_MODEL]
        entry = {
            "slug": slug,
            "market": pair["market"],
            "ticker": pair["ticker"],
            "name": pair["ticker"],
            "bucket": "shadow_signal",
            "signal": "buy",
            "session": pair["session"],
        }
        snap = mmc.work_dir(root, WORK_REL) / slug / "sources"
        source = mmc._sources_for(entry, root)
        expected = inc_row["inputs"]["sha256"]
        inputs = mmc.restore_sources(root, inc_row["inputs"]["git_commit"], source, snap)
        if inputs is None or inputs["sha256"] != expected:
            status["skipped"][slug] = "sources_do_not_rebuild"
            continue
        entry["filings_with_body"] = inputs.get("filing_bodies")
        labels = blind_labels(slug)
        records = {
            label: _memo_record(
                root, pair["rows"][model], label=label, slug=slug, snap=snap, as_of=pair["session"]
            )
            for label, model in labels.items()
        }
        if not all(records.values()):
            status["skipped"][slug] = "memo_text_missing_or_altered"
            continue
        for label, record in records.items():
            write_json(store / "memos" / slug / f"{label}.json", record, compact=False)
        key["names"][slug] = labels
        status["pairs"][slug] = {
            "memos": {label: {"ok": True, "at": moment.isoformat()} for label in labels},
            "attempts": {},
            "inputs": inc_row["inputs"],
            "as_of": pair["session"],
            "cost": {
                label: {"estimated_usd": mmc.estimated_memo_usd(labels[label])} for label in labels
            },
        }
        names.append(entry)
        known.add(slug)
    manifest["names"] = names
    write_json(store / "manifest.json", manifest, compact=False)
    write_json(store / "blind_key.json", key, compact=False)
    status["names"] = len(names)
    status["complete_pairs"] = len(status["pairs"])
    if len(names) >= TARGET_PAIRS:
        write_json(
            store / "results.json",
            mmc.build_results(root, manifest, status, key, store),
            compact=False,
        )
        status["generation_done_at"] = moment.isoformat()
        status["state"] = mmc.STATE_GENERATED
    else:
        status["state"] = mmc.STATE_INCOMPLETE if names else mmc.STATE_SELECTED
    return _persist(store, "status.json", status)


def _persist(store: Path, name: str, payload: dict[str, Any]) -> dict[str, Any]:
    write_json(store / name, payload, compact=False)
    return payload


def run_judge(repo_root: Path, **kwargs: Any) -> dict[str, Any]:
    return mmc.run_judge(repo_root, store_rel=STORE_REL, work_rel=WORK_REL, **kwargs)


def due_for_import(repo_root: Path) -> bool:
    store = store_dir(Path(repo_root))
    if mmc.load_json(store / "manifest.json") is None:
        return False
    status = mmc.load_json(store / "status.json") or {}
    return status.get("state") != mmc.STATE_GENERATED


def due_for_judge(repo_root: Path) -> bool:
    return mmc.due_for_judge(Path(repo_root), STORE_REL)


def due_for_objective(repo_root: Path) -> bool:
    """True once the judge is settled and objective_assessment is missing or incomplete."""
    from value_investor.memo_shadow_objective import run_assessment

    store = store_dir(Path(repo_root))
    judge = mmc.load_json(store / "judge_status.json")
    if judge is None or judge.get("state") != mmc.JUDGE_STATE_DONE:
        return False
    assessment = mmc.load_json(store / "objective_assessment.json")
    results = mmc.load_json(store / "results.json") or {}
    judged = len(results.get("names") or [])
    if not assessment:
        return judged > 0
    return int(assessment.get("pairs_scored") or 0) < judged


def findings(repo_root: Path, now: datetime | None = None) -> list[dict[str, Any]]:
    """Read-only lifecycle findings; observe-only and never auto-fixable."""
    from value_investor.memo_shadow_objective import RULE as OBJECTIVE_RULE
    from value_investor.memo_shadow_objective import readout_summary

    root = Path(repo_root)
    moment = now or datetime.now(UTC)
    store = store_dir(root)
    manifest = mmc.load_json(store / "manifest.json")
    status = mmc.load_json(store / "status.json") or {}
    if manifest is None and not store.exists():
        return []
    if manifest is None:
        return [
            mmc._finding(
                "warn",
                TITLE_PREFIX + "memo model comparison failed",
                f"{STORE_REL}/manifest.json missing or unreadable. See {OPS_DOC}.",
            )
        ]
    if status.get("state") != mmc.STATE_GENERATED:
        skipped = status.get("skipped") or {}
        return [
            mmc._finding(
                "info",
                TITLE_COLLECTING,
                f"{len(manifest.get('names') or [])}/{TARGET_PAIRS} L703 shadow pairs imported "
                f"({len(skipped)} skipped); the judge starts at {TARGET_PAIRS}. Thresholds "
                f"declared {DECLARED_ON}: {THRESHOLDS['min_complete_pairs']} complete, "
                f"challenger >= {THRESHOLDS['min_challenger_preferred']}, incumbent <= "
                f"{THRESHOLDS['max_incumbent_preferred']}. Observe-only. See {OPS_DOC}.",
            )
        ]
    rows = [
        row
        for row in mmc.findings(root, moment, store_rel=STORE_REL, title_prefix=TITLE_PREFIX)
        if "calibration" not in row["title"].lower()
    ]
    judge = mmc.load_json(store / "judge_status.json")
    if judge is None or judge.get("state") != mmc.JUDGE_STATE_DONE:
        return rows
    assessment = mmc.load_json(store / "objective_assessment.json")
    if not assessment:
        rows.append(
            mmc._finding(
                "info",
                TITLE_AWAITING_OBJECTIVE,
                f"Judge settled on {judge.get('judged_pairs', 0)} pairs; "
                f"objective_assessment.json is missing. "
                f"`ftse-memo-shadow-comparison objective --apply` or "
                "`gh workflow run memo-model-comparison.yml -f action=decide_shadow` after "
                f"objective. Rule {OBJECTIVE_RULE}. See {OPS_DOC}."
            )
        )
        return rows
    decision = mmc.load_json(store / "decision.json") or {}
    if decision.get("objective_rule") == OBJECTIVE_RULE:
        failed = [name for name, row in decision["checks"].items() if not row["ok"]]
        rows.append(
            mmc._finding(
                "info",
                TITLE_OBJECTIVE_DECIDED,
                f"Outcome {decision.get('outcome')} ({decision.get('incumbent')} vs "
                f"{decision.get('challenger')}); governed {decision.get('governing')}; "
                f"failed checks: {', '.join(failed) or 'none'}. "
                f"{readout_summary(assessment)} Observe-only.",
            )
        )
        return rows
    age = mmc._age_days(judge.get("ready_at"), moment)
    severity, title = (
        ("warn", TITLE_OBJECTIVE_STALE)
        if age > mmc.REVIEW_STALE_DAYS
        else ("info", TITLE_OBJECTIVE_READY)
    )
    rows.append(
        mmc._finding(
            severity,
            title,
            f"{readout_summary(assessment)} Ready {age} days. "
            "`gh workflow run memo-model-comparison.yml -f action=decide_shadow`. "
            "Human calibration is not used. Observe-only.",
        )
    )
    return rows


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Shadow-pair memo model comparison (L702)")
    parser.add_argument("--repo-root", type=Path, default=Path())
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("declare", help="Write the pre-declared manifest (refuses to overwrite)")
    imp = sub.add_parser("import", help="Import eligible L703 shadow pairs")
    imp.add_argument("--if-due", action="store_true")
    jud = sub.add_parser("judge", help="Judge imported pairs blind in both orders")
    jud.add_argument("--if-due", action="store_true")
    obj = sub.add_parser(
        "objective",
        help="Score every pair on committed PIT data (replaces owner calibration)",
    )
    obj.add_argument("--apply", action="store_true")
    obj.add_argument("--if-due", action="store_true")
    dec = sub.add_parser(
        "decide",
        help="Apply rule v2 using objective_assessment.json (no ratings.json)",
    )
    dec.add_argument("--apply", action="store_true")
    sub.add_parser("status", help="Print the ops findings")
    args = parser.parse_args(argv)
    root = args.repo_root
    store = store_dir(root)
    now = datetime.now(UTC)

    if args.command == "declare":
        path = store / "manifest.json"
        if path.is_file():
            print(f"{path} exists; the rule is declared.")
            return 1
        write_json(path, declare_manifest(now), compact=False)
        print(mmc.json_dumps(mmc.load_json(path)))
        return 0
    if args.command == "import":
        if args.if_due and not due_for_import(root):
            print("Nothing due: import complete or not declared.")
            return 0
        status = run_import(root, now=now)
        print(mmc.json_dumps({k: status.get(k) for k in ("state", "names", "skipped")}))
        return 0
    if args.command == "judge":
        if args.if_due and not due_for_judge(root):
            print("Nothing due: import unfinished, judge done, or judge capped.")
            return 0
        from value_investor.cursor_api_key import resolve_cursor_api_key

        api_key, _env = resolve_cursor_api_key()
        status = run_judge(root, now=now, api_key=api_key)
        print(mmc.json_dumps({k: status.get(k) for k in ("state", "judged_pairs", "errors")}))
        return 0
    if args.command == "objective":
        from value_investor.memo_shadow_objective import run_assessment, write_assessment

        if args.if_due and not due_for_objective(root):
            print("Nothing due: judge unsettled or objective assessment current.")
            return 0
        if args.apply:
            payload = write_assessment(root, store, now=now)
        else:
            payload = run_assessment(root, store, now=now)
        print(mmc.json_dumps({k: payload.get(k) for k in ("pairs_scored", "pair_wins", "totals")}))
        return 0
    if args.command == "decide":
        from value_investor.memo_shadow_objective import decide_store, write_assessment

        if not mmc.load_json(store / "objective_assessment.json"):
            write_assessment(root, store, now=now)
        try:
            verdict = decide_store(root, store, now=now)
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


__all__ = [
    "COMPARISON_ID",
    "TITLE_AWAITING_OBJECTIVE",
    "TITLE_OBJECTIVE_DECIDED",
    "TITLE_OBJECTIVE_READY",
    "TITLE_OBJECTIVE_STALE",
    "due_for_objective",
    "MODELS",
    "PAIR_RULE",
    "STORE_REL",
    "TARGET_PAIRS",
    "THRESHOLDS",
    "TITLE_READY_CALIBRATION",
    "TITLE_STALE_CALIBRATION",
    "declare_manifest",
    "due_for_import",
    "due_for_judge",
    "eligible_pairs",
    "findings",
    "run_import",
    "run_judge",
]
