"""Run screener and email signal report."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from datetime import UTC, datetime
from pathlib import Path

from value_investor.backtest import BacktestSummary
from value_investor.constituents import DEFAULT_UNIVERSE, VALID_UNIVERSES, universe_label
from value_investor.cursor_api_key import resolve_cursor_api_key
from value_investor.deep_analysis import DeepAnalysis, run_deep_analysis
from value_investor.emailer import (
    EmailConfig,
    format_html_report,
    format_text_report,
    send_report_email,
)
from value_investor.historical_analysis import (
    HistoricalAnalysisSummary,
    load_historical_analysis_summary,
)
from value_investor.pipeline import run_screen, write_outputs
from value_investor.publish import publish_dashboard
from value_investor.research.format import research_documents_for_reports
from value_investor.research.ingest_improvement import (
    DEFAULT_EMAIL_INGEST_MAX_RUNTIME_SECONDS,
    DEFAULT_WEEKDAY_BATCH_MAX_TARGETS,
)
from value_investor.research.overlay import apply_research_overlay, enrich_signals_with_research
from value_investor.research.runner import (
    DEFAULT_RESEARCH_WEEKLY_CAP,
    load_existing_research,
    run_research_for_strong_buys,
)
from value_investor.run_diff import RunDiff
from value_investor.simulator import SimulationComparison, simulation_comparison_from_dict
from value_investor.storage import read_json, write_json
from value_investor.summary import build_company_reports
from value_investor.trust_summary import build_trust_reports

_PUBLISHED_MEMO_MODE_RE = re.compile(
    r"Updated\s+([^·]+)\s+·\s+Mode:\s+([\w_]+)",
)


def _normalize_published_research_mode(mode: str) -> str:
    """Normalize mode tokens from published memo headers (``structured_verdict_`` → slim)."""
    return mode.strip().rstrip("_")


def _parse_published_research_mode(markdown: str) -> tuple[str, str] | None:
    """Parse ``(updated_at, mode)`` from a published research memo header line."""
    for line in markdown.splitlines()[:8]:
        match = _PUBLISHED_MEMO_MODE_RE.search(line.strip("_ "))
        if match:
            updated_at = match.group(1).strip()
            mode = _normalize_published_research_mode(match.group(2))
            return updated_at, mode
    return None


def repair_published_structured_verdict_to_committed(
    *,
    memo_dir: Path = Path("docs/research"),
    committed_root: Path = Path("docs/data/research"),
) -> int:
    """
    Land Phase B structured modes into the committed store when publish updated
    ``docs/research/*.md`` without persisting ``docs/data/research`` (pre-fix Sundays).
    """
    from value_investor.phase_c_readiness import STRUCTURED_VERDICT_MODES
    from value_investor.research.document import parse_research_sections
    from value_investor.research.verdict import parse_research_verdict, parse_risk_tags

    if not memo_dir.is_dir():
        return 0
    repaired = 0
    for md_path in sorted(memo_dir.glob("*.md")):
        try:
            markdown = md_path.read_text(encoding="utf-8")
        except OSError:
            continue
        parsed_mode = _parse_published_research_mode(markdown)
        if parsed_mode is None:
            continue
        updated_at, mode = parsed_mode
        if mode not in STRUCTURED_VERDICT_MODES:
            continue

        ticker = md_path.stem.strip().upper()
        committed_dir = committed_root / ticker
        json_path = committed_dir / "research.json"
        payload: dict[str, object] | None = None
        if json_path.is_file():
            try:
                raw = read_json(json_path)
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                raw = None
            if isinstance(raw, dict):
                payload = raw
                ticker = str(payload.get("ticker") or ticker).strip().upper()
                if str(payload.get("mode") or "") in STRUCTURED_VERDICT_MODES:
                    continue
        if payload is None:
            continue

        sections = parse_research_sections(markdown)
        verdict_fields = parse_research_verdict(sections.get("research_verdict", ""))
        if not verdict_fields.get("research_verdict"):
            existing_verdict = str(payload.get("research_verdict") or "").strip()
            if not existing_verdict:
                continue
            verdict_fields = {
                "research_verdict": existing_verdict,
                "research_risk_level": payload.get("research_risk_level"),
                "research_confidence": payload.get("research_confidence"),
                "research_rationale": payload.get("research_rationale"),
            }
        risk_tags = parse_risk_tags(sections.get("research_verdict", "")) or list(
            payload.get("risk_tags") or []
        )

        payload["mode"] = mode
        payload["updated_at"] = updated_at
        payload["research_verdict"] = verdict_fields.get("research_verdict")
        payload["research_risk_level"] = verdict_fields.get("research_risk_level")
        payload["research_confidence"] = verdict_fields.get("research_confidence")
        payload["research_rationale"] = verdict_fields.get("research_rationale")
        payload["risk_tags"] = risk_tags

        committed_dir.mkdir(parents=True, exist_ok=True)
        write_json(json_path, payload, compact=False)
        shutil.copy2(md_path, committed_dir / "research.md")
        repaired += 1
    return repaired


def _output_structured_verdict_tickers(output_dir: Path) -> list[str]:
    """Tickers under ``output/research`` whose ``research.json`` uses Phase B modes."""
    from value_investor.phase_c_readiness import STRUCTURED_VERDICT_MODES

    root = output_dir / "research"
    if not root.is_dir():
        return []
    tickers: list[str] = []
    for path in sorted(root.glob("*/research.json")):
        try:
            payload = read_json(path)
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict):
            continue
        mode = str(payload.get("mode") or "")
        if mode in STRUCTURED_VERDICT_MODES:
            tickers.append(path.parent.name.strip().upper())
    return sorted(set(tickers))


def _load_run_diff(output_dir: Path) -> RunDiff | None:
    diff_path = output_dir / "run_diff.json"
    if not diff_path.exists():
        return None
    data = json.loads(diff_path.read_text(encoding="utf-8"))
    return RunDiff(**data)


def _load_simulation(output_dir: Path) -> SimulationComparison | None:
    path = output_dir / "simulation_summary.json"
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if "research_overlay" in data:
        return simulation_comparison_from_dict(data)
    from value_investor.simulator import SimulationComparison, simulation_summary_from_dict

    screen = simulation_summary_from_dict(data)
    return SimulationComparison(screen=screen, overlay=screen)


def _load_backtest(output_dir: Path) -> BacktestSummary | None:
    path = output_dir / "backtest_summary.json"
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    from value_investor.backtest import HorizonResult

    horizons = [HorizonResult(**h) for h in data.get("horizons", [])]
    return BacktestSummary(
        run_count=int(data.get("run_count", 0)),
        horizons=horizons,
        note=str(data.get("note", "")),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run FTSE screener and email signals with reason summaries"
    )
    parser.add_argument("--output-dir", type=Path, default=Path("output"))
    parser.add_argument("--limit", type=int, default=None, help="Limit universe size")
    parser.add_argument(
        "--universe",
        choices=VALID_UNIVERSES,
        default=DEFAULT_UNIVERSE,
        help=f"Screening universe (default: {DEFAULT_UNIVERSE})",
    )
    parser.add_argument(
        "--include-investment-trusts",
        action="store_true",
        help=(
            "Merge investment trusts into the operating-company Graham screen "
            "(disables the separate trust track)"
        ),
    )
    parser.add_argument(
        "--skip-trust-screen",
        action="store_true",
        help="Skip the separate investment-trust discount/income track",
    )
    parser.add_argument(
        "--skip-screen",
        action="store_true",
        help="Reuse latest CSV outputs instead of re-running the screen",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Build report files but do not send email",
    )
    parser.add_argument(
        "--deep-analysis",
        action="store_true",
        help="Run Cursor deep analysis on top 5 picks with red-flag pass (requires CURSOR_API_KEY)",
    )
    parser.add_argument(
        "--agent-intro",
        action="store_true",
        help="Alias for --deep-analysis (kept for backward compatibility)",
    )
    parser.add_argument("--model", default="composer-2.5", help="Cursor model for deep analysis")
    parser.add_argument(
        "--api-key",
        default=(resolve_cursor_api_key()[0] or None),
        help="Cursor API key for deep analysis (default: CURSOR_API_KEY_V2 then CURSOR_API_KEY)",
    )
    parser.add_argument("--top", type=int, default=5, help="Number of top picks for deep analysis")
    parser.add_argument(
        "--research-docs",
        action="store_true",
        help=(
            "Generate or update per-ticker research memos for strong buys and top buys, "
            "and continue weekly updates for alumni that left the buy list "
            f"(active cap default {DEFAULT_RESEARCH_WEEKLY_CAP}; "
            "5-year financials + 1-year news; weekly updates on reruns)"
        ),
    )
    parser.add_argument(
        "--research-cap",
        type=int,
        default=DEFAULT_RESEARCH_WEEKLY_CAP,
        help=(
            f"Max active buy-tier research memos per run when --research-docs is set "
            f"(strong buys first, then top buys; default {DEFAULT_RESEARCH_WEEKLY_CAP})"
        ),
    )
    parser.add_argument(
        "--alumni-cap",
        type=int,
        default=None,
        help=(
            "Max weekly updates for researched names that left the buy list "
            "(default: same as research runner alumni default)"
        ),
    )
    parser.add_argument(
        "--no-continue-alumni",
        action="store_true",
        help="When using --research-docs, skip alumni refreshes for drop-offs",
    )
    parser.add_argument(
        "--research-gap-fill",
        action="store_true",
        help=(
            "Optional Phase B slim gap-fill on RED FLAGS / deeper-research names "
            "(structured verdict + question outcomes only; not default Sunday). "
            "Requires CURSOR_API_KEY"
        ),
    )
    parser.add_argument(
        "--gap-fill-cap",
        type=int,
        default=3,
        help="Max tickers for --research-gap-fill (default: 3)",
    )
    parser.add_argument(
        "--no-park-gap-suggestions",
        action="store_true",
        help=(
            "When using --research-gap-fill, do not auto-park high-priority "
            "research-model suggestions into deferred-ideas"
        ),
    )
    parser.add_argument(
        "--post-run-review",
        action="store_true",
        help=(
            "After deep analysis / gap-fill / research memos, run a holistic "
            "post-run synthesis agent to prioritise model improvements "
            "(requires CURSOR_API_KEY)"
        ),
    )
    parser.add_argument(
        "--ingest-improvement-pass",
        action="store_true",
        help=(
            "Before gap-fill, run a deterministic ingest hardening pass on thin "
            "buy-tier tickers using backlog ingest suggestions and existing "
            "alternate-source fetchers (no agent calls)"
        ),
    )
    parser.add_argument(
        "--ingest-improvement-cap",
        type=int,
        default=DEFAULT_WEEKDAY_BATCH_MAX_TARGETS,
        help=(
            "Max tickers for --ingest-improvement-pass "
            f"(default: {DEFAULT_WEEKDAY_BATCH_MAX_TARGETS}, same as weekday learning-phase deepen)"
        ),
    )
    parser.add_argument(
        "--ingest-max-runtime-seconds",
        type=int,
        default=DEFAULT_EMAIL_INGEST_MAX_RUNTIME_SECONDS,
        help=(
            "Wall-clock budget for --ingest-improvement-pass (seconds). "
            f"Default {DEFAULT_EMAIL_INGEST_MAX_RUNTIME_SECONDS} so Sunday email-report "
            "cannot burn the whole GHA job on OCR/PDF deepen. Use 0 for unlimited."
        ),
    )
    parser.add_argument(
        "--compile-engineering-tasks",
        action="store_true",
        help=(
            "After post-run review, compile supervised engineering tasks into "
            "output/engineering_tasks.json (no agent calls)"
        ),
    )
    parser.add_argument(
        "--engineering-max-tasks",
        type=int,
        default=8,
        help="Max tasks when using --compile-engineering-tasks (default: 8)",
    )
    parser.add_argument(
        "--send-only",
        action="store_true",
        help="Send email from existing output/email_report.* files (skip screening)",
    )
    parser.add_argument(
        "--publish-dashboard",
        action="store_true",
        help="Publish screening output to docs/ for GitHub Pages",
    )
    parser.add_argument(
        "--dashboard-dir",
        type=Path,
        default=Path("docs"),
        help="GitHub Pages root for --publish-dashboard",
    )
    parser.add_argument(
        "--policy",
        type=Path,
        default=Path("docs/data/library/policy.json"),
        help="Library policy JSON for weekly_ops spend recording",
    )
    parser.add_argument(
        "--no-record-spend",
        action="store_true",
        help="Do not record estimated Cursor spend to policy weekly_ops pool",
    )
    args = parser.parse_args(argv)

    if args.send_only:
        text_path = args.output_dir / "email_report.txt"
        html_path = args.output_dir / "email_report.html"
        reports_path = args.output_dir / "email_reports.json"
        if not text_path.exists() or not html_path.exists() or not reports_path.exists():
            print("Missing email report files; run ftse-email --dry-run first", file=sys.stderr)
            return 1
        reports_data = json.loads(reports_path.read_text(encoding="utf-8"))
        strong_buys = sum(1 for r in reports_data if r.get("signal") == "strong_buy")
        run_line = text_path.read_text(encoding="utf-8").splitlines()[0]
        date_match = None
        if match := re.search(r"(\d{4}-\d{2}-\d{2})", run_line):
            date_match = match.group(1)
        subject = f"FTSE Value Screen — {strong_buys} strong buys — {date_match or 'report'}"
        try:
            config = EmailConfig.from_env()
        except ValueError as err:
            print(str(err), file=sys.stderr)
            return 1
        send_report_email(
            subject=subject,
            text_body=text_path.read_text(encoding="utf-8"),
            html_body=html_path.read_text(encoding="utf-8"),
            config=config,
        )
        print(f"Email sent to {config.email_to}")
        return 0

    run_diff: RunDiff | None = None
    backtest: BacktestSummary | None = None
    simulation: SimulationComparison | None = None
    historical_analysis: HistoricalAnalysisSummary | None = None
    screen_universe = args.universe
    excluded_investment_vehicles = 0
    trust_signals = None
    trust_model_results = None

    if args.skip_screen:
        signals_path = args.output_dir / "latest_signals.csv"
        model_results_path = args.output_dir / "latest_model_results.csv"
        if not signals_path.exists() or not model_results_path.exists():
            print("Missing output files; run without --skip-screen first", file=sys.stderr)
            return 1
        import pandas as pd

        signals = pd.read_csv(signals_path)
        model_results = pd.read_csv(model_results_path)
        trust_signals_path = args.output_dir / "latest_trust_signals.csv"
        trust_models_path = args.output_dir / "latest_trust_model_results.csv"
        if trust_signals_path.exists() and trust_models_path.exists():
            trust_signals = pd.read_csv(trust_signals_path)
            trust_model_results = pd.read_csv(trust_models_path)
        run_at = datetime.now(UTC)
        run_diff = _load_run_diff(args.output_dir)
        backtest = _load_backtest(args.output_dir)
        simulation = _load_simulation(args.output_dir)
        historical_analysis = load_historical_analysis_summary(args.output_dir)
        summary_files = sorted(args.output_dir.glob("summary_*.json")) + sorted(
            args.output_dir.glob("summary_*.json.gz")
        )
        if summary_files:
            from value_investor.storage import read_json

            summary = read_json(summary_files[-1])
            if isinstance(summary, dict):
                excluded_investment_vehicles = int(summary.get("excluded_investment_vehicles") or 0)
                if summary.get("universe"):
                    screen_universe = str(summary["universe"])
    else:
        result = run_screen(
            limit=args.limit,
            output_dir=args.output_dir,
            universe=args.universe,
            include_investment_trusts=args.include_investment_trusts,
            screen_trusts=not args.skip_trust_screen,
        )
        write_outputs(result, args.output_dir)
        signals = result.signals
        model_results = result.model_results
        trust_signals = result.trust_signals
        trust_model_results = result.trust_model_results
        run_at = result.run_at
        screen_universe = result.universe_name
        excluded_investment_vehicles = result.excluded_investment_vehicles
        run_diff = result.run_diff or _load_run_diff(args.output_dir)
        backtest = result.backtest or _load_backtest(args.output_dir)
        simulation = result.simulation or _load_simulation(args.output_dir)
        historical_analysis = load_historical_analysis_summary(args.output_dir)

    reports = build_company_reports(signals, model_results)
    trust_reports = (
        build_trust_reports(trust_signals, trust_model_results)
        if trust_signals is not None and trust_model_results is not None and not trust_signals.empty
        else []
    )
    run_at_str = run_at.strftime("%Y-%m-%d %H:%M UTC")

    deep_analysis: DeepAnalysis | None = None
    research_summary = None
    gap_fill_summary = None
    ingest_improvement_summary = None
    post_run_review = None
    director_escalation_candidates = None
    research_documents = research_documents_for_reports(
        reports,
        load_existing_research(
            args.output_dir,
            tickers=[r.ticker for r in reports if r.signal in ("strong_buy", "buy")],
        ),
    )

    if args.deep_analysis or args.agent_intro:
        if not args.api_key:
            print("CURSOR_API_KEY required for --deep-analysis", file=sys.stderr)
            return 1
        try:
            deep_analysis = run_deep_analysis(
                reports=reports,
                model_results_df=model_results,
                output_dir=args.output_dir,
                api_key=args.api_key,
                model=args.model,
                top_n=args.top,
                pool="weekly_ops",
            )
        except RuntimeError as err:
            print(str(err), file=sys.stderr)
            return 2
        analysis_path = args.output_dir / "deep_analysis.txt"
        analysis_path.write_text(deep_analysis.full_text, encoding="utf-8")

    # Thicken committed filing bodies *before* memo agents run. Historically
    # research-docs ran first against thin output/ corpora while ingest later
    # filled docs/data — leaving adequate Sources grades until a manual rememo.
    if args.ingest_improvement_pass:
        from value_investor.research.ingest_improvement import run_ingest_improvement_pass

        ingest_data_dir = Path("docs/data")
        ingest_runtime = int(args.ingest_max_runtime_seconds)
        ingest_improvement_summary = run_ingest_improvement_pass(
            reports=reports,
            output_dir=ingest_data_dir,
            market="ftse350",
            max_targets=int(args.ingest_improvement_cap),
            # 0 = unlimited (escape hatch); otherwise cut off so research/send/commit run.
            max_runtime_seconds=None if ingest_runtime <= 0 else float(ingest_runtime),
        )

    if args.research_docs or args.research_gap_fill:
        from value_investor.research.memo_backfill import (
            sync_committed_memos_to_output,
            sync_committed_sources_to_output,
            sync_output_research_to_committed,
        )

        repaired_committed = repair_published_structured_verdict_to_committed()
        if repaired_committed:
            print(
                "Repaired "
                f"{repaired_committed} committed research memo(s) from published "
                "Phase B markdown (docs/research → docs/data/research)"
            )

        # Seed memo metadata first so weekly updates hit existing Phase A essays
        # (structured_verdict* modes) instead of treating the output store as empty.
        synced_memos = sync_committed_memos_to_output(args.output_dir)
        if synced_memos:
            print(f"Seeded committed memos into output/research for {synced_memos} ticker(s)")
        synced_sources = sync_committed_sources_to_output(args.output_dir)
        if synced_sources:
            print(f"Seeded thickened sources into output/research for {synced_sources} ticker(s)")

    if args.research_docs:
        if not args.api_key:
            print("CURSOR_API_KEY required for --research-docs", file=sys.stderr)
            return 1
        try:
            from value_investor.research.runner import DEFAULT_RESEARCH_ALUMNI_CAP

            research_summary = run_research_for_strong_buys(
                reports=reports,
                output_dir=args.output_dir,
                api_key=args.api_key,
                model=args.model,
                run_at=run_at,
                weekly_cap=args.research_cap,
                continue_alumni=not args.no_continue_alumni,
                alumni_cap=(
                    args.alumni_cap if args.alumni_cap is not None else DEFAULT_RESEARCH_ALUMNI_CAP
                ),
                spend_pool="weekly_ops",
            )
        except RuntimeError as err:
            print(str(err), file=sys.stderr)
            return 2
        print(
            "Research-docs summary: "
            f"active={research_summary.active_count} alumni={research_summary.alumni_count} "
            f"created={research_summary.created} updated={research_summary.updated} "
            f"skipped={research_summary.skipped} errors={len(research_summary.errors)}"
        )
        if research_summary.errors:
            for err in research_summary.errors[:12]:
                print(f"  research error: {err}", file=sys.stderr)
        touched = [
            str(doc.ticker).strip().upper()
            for doc in research_summary.documents
            if getattr(doc, "ticker", None)
        ]
        persist_tickers = sorted(
            set(touched) | set(_output_structured_verdict_tickers(args.output_dir))
        )
        persisted = 0
        if persist_tickers:
            persisted = sync_output_research_to_committed(
                args.output_dir,
                tickers=persist_tickers,
            )
            print(
                f"Persisted {persisted} research memo tree(s) to docs/data/research "
                f"(Phase B structured modes must land in the committed store)"
            )
        from value_investor.indicator_integrity import (
            build_research_docs_receipt,
            write_research_docs_receipt,
        )

        receipt = build_research_docs_receipt(
            run_at=run_at,
            created=int(research_summary.created),
            updated=int(research_summary.updated),
            skipped=int(research_summary.skipped),
            errors=list(research_summary.errors or []),
            active_count=int(research_summary.active_count),
            alumni_count=int(research_summary.alumni_count),
            persisted_trees=int(persisted),
            touched_tickers=persist_tickers,
        )
        receipt_path = write_research_docs_receipt(
            receipt,
            output_path=args.output_dir / "research_docs_receipt.json",
        )
        print(f"Wrote research-docs claim receipt to {receipt_path}")
        research_documents = research_documents_for_reports(reports, research_summary.documents)

    if args.research_gap_fill:
        if not args.api_key:
            print("CURSOR_API_KEY required for --research-gap-fill", file=sys.stderr)
            return 1
        if deep_analysis is None:
            # Allow gap-fill from a previously written deep_analysis.txt when
            # --skip-screen / reuse path did not re-run the agent this invocation.
            prior = args.output_dir / "deep_analysis.txt"
            if prior.exists():
                from value_investor.deep_analysis import _parse_deep_analysis

                deep_analysis = _parse_deep_analysis(prior.read_text(encoding="utf-8"))
        if deep_analysis is None:
            print(
                "--research-gap-fill needs deep analysis output "
                "(pass --deep-analysis or provide output/deep_analysis.txt)",
                file=sys.stderr,
            )
            return 1
        try:
            from value_investor.engineering_sync import ensure_gap_fill_ch_parse_quality_hooks
            from value_investor.research.gap_fill import run_red_flag_gap_fill

            ensure_gap_fill_ch_parse_quality_hooks()
            gap_fill_summary = run_red_flag_gap_fill(
                deep_analysis=deep_analysis,
                reports=reports,
                output_dir=args.output_dir,
                api_key=args.api_key,
                model=args.model,
                run_at=run_at,
                max_targets=int(args.gap_fill_cap),
                market="ftse350",
                park_suggestions=not bool(args.no_park_gap_suggestions),
                spend_pool="weekly_ops",
            )
            write_json(
                args.output_dir / "gap_fill_summary.json",
                {
                    "run_at": run_at.isoformat() if hasattr(run_at, "isoformat") else str(run_at),
                    **gap_fill_summary.to_dict(),
                },
                compact=True,
            )
        except RuntimeError as err:
            print(str(err), file=sys.stderr)
            return 2
        if gap_fill_summary and gap_fill_summary.documents:
            by_ticker = {doc.ticker: doc for doc in research_documents}
            for doc in gap_fill_summary.documents:
                by_ticker[doc.ticker] = doc
            research_documents = research_documents_for_reports(
                reports,
                list(by_ticker.values()),
            )

    if args.post_run_review:
        if not args.api_key:
            print("CURSOR_API_KEY required for --post-run-review", file=sys.stderr)
            return 1
        if deep_analysis is None:
            prior = args.output_dir / "deep_analysis.txt"
            if prior.exists():
                from value_investor.deep_analysis import _parse_deep_analysis

                deep_analysis = _parse_deep_analysis(prior.read_text(encoding="utf-8"))
        try:
            from value_investor.post_run_review import run_post_run_review

            post_run_review = run_post_run_review(
                reports=reports,
                output_dir=args.output_dir,
                api_key=args.api_key,
                model=args.model,
                run_at=run_at,
                deep_analysis=deep_analysis,
                gap_fill_summary=gap_fill_summary,
                pool="weekly_ops",
            )
        except RuntimeError as err:
            print(str(err), file=sys.stderr)
            return 2

    if args.compile_engineering_tasks:
        from value_investor.engineering_tasks import COMMITTED_TASKS_PATH, compile_engineering_tasks

        payload = compile_engineering_tasks(
            output_dir=args.output_dir,
            max_tasks=int(args.engineering_max_tasks),
        )
        print(
            f"Compiled {payload['task_count']} engineering task(s) → "
            f"{args.output_dir / 'engineering_tasks.json'} and {COMMITTED_TASKS_PATH}"
        )

    if research_documents:
        reports = apply_research_overlay(reports, research_documents)

    from value_investor.research.director_escalation_candidates import (
        DEFAULT_ESCALATION_CANDIDATES_PATH,
        aggregate_escalation_candidates,
        write_escalation_candidates,
    )

    director_escalation_candidates = aggregate_escalation_candidates(
        run_entries=research_summary.director_shadow if research_summary else None,
    )
    if director_escalation_candidates.candidates or (
        research_summary and research_summary.director_shadow
    ):
        write_escalation_candidates(
            director_escalation_candidates,
            path=DEFAULT_ESCALATION_CANDIDATES_PATH,
        )

    signals = enrich_signals_with_research(signals, args.output_dir, run_at=run_at)
    from value_investor.scoring.snapshot import backfill_snapshot_research
    from value_investor.storage import COMMITTED_HISTORY_DIR

    snapshot_name = f"run_{run_at.strftime('%Y%m%d_%H%M%S')}.json"
    for history_dir in (args.output_dir / "history", COMMITTED_HISTORY_DIR):
        backfilled = backfill_snapshot_research(history_dir / snapshot_name, signals)
        if backfilled:
            print(f"Backfilled research verdicts into {history_dir / snapshot_name}: {backfilled}")
    signals_path = args.output_dir / "latest_signals.csv"
    signals.to_csv(signals_path, index=False)

    ops_weekly_digest_text = ""
    ops_weekly_digest_html = ""
    digest_payload = None
    if run_at.weekday() == 6:
        try:
            from value_investor.ops_weekly_digest import (
                format_ops_weekly_digest_html,
                format_ops_weekly_digest_text,
                load_ops_weekly_digest,
            )

            digest_payload = load_ops_weekly_digest()
            ops_weekly_digest_text = format_ops_weekly_digest_text(digest_payload)
            ops_weekly_digest_html = format_ops_weekly_digest_html(digest_payload)
        except Exception:  # noqa: BLE001 — digest block must not block Sunday mail
            pass

    text_body = format_text_report(
        run_at=run_at_str,
        reports=reports,
        ops_weekly_digest_text=ops_weekly_digest_text or None,
        run_diff=run_diff,
        deep_analysis=deep_analysis,
        backtest=backtest,
        simulation=simulation,
        historical_analysis=historical_analysis,
        research_summary=research_summary,
        research_documents=research_documents,
        gap_fill_summary=gap_fill_summary,
        ingest_improvement_summary=ingest_improvement_summary,
        post_run_review=post_run_review,
        director_escalation_candidates=director_escalation_candidates,
        screen_label=universe_label(screen_universe),
        excluded_investment_vehicles=excluded_investment_vehicles,
        trust_reports=trust_reports,
    )
    html_body = format_html_report(
        run_at=run_at_str,
        reports=reports,
        ops_weekly_digest_html=ops_weekly_digest_html or None,
        run_diff=run_diff,
        deep_analysis=deep_analysis,
        backtest=backtest,
        simulation=simulation,
        historical_analysis=historical_analysis,
        research_summary=research_summary,
        research_documents=research_documents,
        gap_fill_summary=gap_fill_summary,
        ingest_improvement_summary=ingest_improvement_summary,
        post_run_review=post_run_review,
        director_escalation_candidates=director_escalation_candidates,
        screen_label=universe_label(screen_universe),
        excluded_investment_vehicles=excluded_investment_vehicles,
        trust_reports=trust_reports,
    )

    args.output_dir.mkdir(parents=True, exist_ok=True)
    reports_path = args.output_dir / "email_reports.json"
    write_json(reports_path, [r.to_dict() for r in reports], compact=True)
    if trust_reports:
        write_json(
            args.output_dir / "email_trust_reports.json",
            [r.to_dict() for r in trust_reports],
            compact=True,
        )
    text_path = args.output_dir / "email_report.txt"
    html_path = args.output_dir / "email_report.html"
    text_path.write_text(text_body, encoding="utf-8")
    html_path.write_text(html_body, encoding="utf-8")

    if args.publish_dashboard:
        dashboard_path = publish_dashboard(
            output_dir=args.output_dir,
            dest_dir=args.dashboard_dir,
        )
        print(f"Published dashboard data to {dashboard_path}")

    if post_run_review is not None:
        from value_investor.ops_monitor import DEFAULT_LATEST_PATH
        from value_investor.post_run_clearance import (
            TRIGGER_POST_RUN_EMAIL,
            run_post_run_clearance_cycle,
        )

        latest_for_clearance = (
            args.dashboard_dir / "data" / "latest.json"
            if args.publish_dashboard
            else DEFAULT_LATEST_PATH
        )
        clearance = run_post_run_clearance_cycle(
            apply=True,
            trigger=TRIGGER_POST_RUN_EMAIL,
            output_dir=args.output_dir,
            latest_path=latest_for_clearance,
            skip_idle_backstop=bool(args.compile_engineering_tasks),
        )
        if clearance.get("skipped"):
            print(f"Post-run clearance: skipped ({clearance.get('skip_reason')})")
        elif clearance.get("should_dispatch_engineering"):
            print(
                "Post-run clearance: engineering-queue dispatch recommended "
                f"({clearance.get('dispatch_reason')})"
            )

    if (
        args.api_key
        and not args.send_only
        and not args.no_record_spend
        and (deep_analysis is not None or research_summary or gap_fill_summary or post_run_review)
    ):
        from value_investor.agent_model_policy import load_policy, record_email_run_spend

        memo_usd = float(
            (load_policy(args.policy).get("ladder") or {}).get("estimated_memo_usd") or 0.4
        )
        gap_revisions = 0
        if gap_fill_summary is not None:
            gap_revisions = int(gap_fill_summary.created) + int(gap_fill_summary.updated)
        ops_status = record_email_run_spend(
            deep_analysis_ran=deep_analysis is not None,
            research_created=int(research_summary.created) if research_summary else 0,
            research_updated=int(research_summary.updated) if research_summary else 0,
            gap_fill_revisions=gap_revisions,
            post_run_review_ran=post_run_review is not None,
            memo_usd=memo_usd,
            path=args.policy,
        )
        print(
            "Weekly ops spend recorded: "
            f"${ops_status['estimated_spend_weekly_ops_usd_this_week']:.2f} / "
            f"${ops_status['weekly_ops_cap_usd']:.2f} "
            f"(remaining ${ops_status['remaining_weekly_ops_usd']:.2f})"
        )

    strong_buys = sum(1 for r in reports if r.signal == "strong_buy")
    subject = (
        f"{universe_label(screen_universe)} Value Screen — "
        f"{strong_buys} strong buys — {run_at.strftime('%Y-%m-%d')}"
    )

    if args.dry_run:
        print(f"Dry run: wrote {text_path} and {html_path}")
        print(f"Subject: {subject}")
        return 0

    try:
        config = EmailConfig.from_env()
    except ValueError as err:
        print(str(err), file=sys.stderr)
        return 1

    send_report_email(
        subject=subject,
        text_body=text_body,
        html_body=html_body,
        config=config,
    )
    if digest_payload and ops_weekly_digest_text:
        try:
            from value_investor.ops_weekly_digest import mark_ops_weekly_digest_emailed

            mark_ops_weekly_digest_emailed(digest_payload, now=run_at)
        except Exception:  # noqa: BLE001
            pass
    print(f"Email sent to {config.email_to}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
