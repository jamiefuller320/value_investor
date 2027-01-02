"""CLI for operational health monitoring, auto-fixes, and daily email summaries."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from value_investor.ops_finding_lanes import ops_monitor_github_actions_exit_code
from value_investor.ops_monitor import (
    DEFAULT_MONITOR_LOG_PATH,
    DEFAULT_STATUS_PATH,
    OpsFinding,
    OpsMonitorReport,
    append_monitor_log_entry,
    run_ops_monitor,
    send_ops_monitor_email,
    send_ops_weekly_digest_email,
    workflow_stale_only_failures,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Monitor cron/workflows, apply safe fixes, draft engineering tasks, email summary",
    )
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true")
    common.add_argument("--status-path", type=Path, default=DEFAULT_STATUS_PATH)
    common.add_argument("--monitor-log-path", type=Path, default=DEFAULT_MONITOR_LOG_PATH)
    common.add_argument(
        "--no-apply",
        action="store_true",
        help="Detect issues only — do not apply auto-fixes or draft tasks",
    )
    common.add_argument(
        "--no-draft",
        action="store_true",
        help="Do not queue ops engineering tasks for unresolved failures",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    run_p = sub.add_parser(
        "run",
        parents=[common],
        help="Run checks, optional auto-fixes, write ops_status.json",
    )
    run_p.add_argument(
        "--email",
        action="store_true",
        help=(
            "Send SMTP summary only when unfixed warn/fail remain after heal/re-verify "
            "and are not deferred for later-day catch-up"
        ),
    )
    run_p.add_argument(
        "--email-always",
        action="store_true",
        help="Send SMTP summary even when overall ok or email would be deferred",
    )
    run_p.add_argument(
        "--allow-workflow-stale-exit-zero",
        action="store_true",
        help="Exit 0 when overall fail is only due to workflow-overdue findings",
    )
    run_p.set_defaults(func=_cmd_run)

    email_p = sub.add_parser(
        "email",
        parents=[common],
        help="Email the latest ops_status.json summary",
    )
    email_p.add_argument(
        "--always",
        action="store_true",
        help="Send even when the saved report is overall ok or email_deferred",
    )
    email_p.set_defaults(func=_cmd_email)

    review_p = sub.add_parser(
        "ingest-post-run-review",
        parents=[common],
        help="Drill-down for the daily ingest last-run review (does not replace ops-monitor)",
    )
    review_p.add_argument(
        "--apply",
        action="store_true",
        help="Apply only the existing safe heals (corrupt log repair, one micro-compile)",
    )
    review_p.add_argument("--library-root", type=Path, default=None)
    review_p.add_argument("--health-log-path", type=Path, default=None)
    review_p.add_argument("--tasks-path", type=Path, default=None)
    review_p.add_argument("--store-path", type=Path, default=None)
    review_p.set_defaults(func=_cmd_ingest_post_run_review)

    probe_ir_p = sub.add_parser(
        "probe-ir-sources",
        parents=[common],
        help="Live-fetch IR allowlist URLs (daily probe drill-down)",
    )
    probe_ir_p.add_argument(
        "--apply",
        action="store_true",
        help="Queue hunter_url_repair tasks for validated alternates (writes engineering_tasks.json)",
    )
    probe_ir_p.add_argument("--library-root", type=Path, default=Path("docs/data/library"))
    probe_ir_p.set_defaults(func=_cmd_probe_ir_sources)

    overnight_p = sub.add_parser(
        "overnight-review",
        parents=[common],
        help="02:45 rectification pass: verify T0, snapshot, T0/T1/T2 actions, patch ops_status",
    )
    overnight_p.add_argument(
        "--observe-only",
        action="store_true",
        help="Build snapshot/digest only (no reruns or engineering drafts)",
    )
    overnight_p.set_defaults(func=_cmd_overnight_review)

    triage_catchup_p = sub.add_parser(
        "red-prs-triage-catchup",
        parents=[common],
        help="Run red-PR triage when full ops-monitor was gated; patch ops_status snapshot",
    )
    triage_catchup_p.set_defaults(func=_cmd_red_prs_triage_catchup)

    args = parser.parse_args(argv)
    return int(args.func(args))


def _report_from_status(payload: dict) -> OpsMonitorReport:
    return OpsMonitorReport(
        run_at=str(payload.get("run_at") or ""),
        overall=str(payload.get("overall") or "warn"),
        findings=[OpsFinding(**row) for row in payload.get("findings") or []],
        auto_fixes=list(payload.get("auto_fixes") or []),
        drafted_task_ids=list(payload.get("drafted_task_ids") or []),
        workflow_checks=list(payload.get("workflow_checks") or []),
        queue_status=dict(payload.get("queue_status") or {}),
        should_dispatch_engineering=bool(payload.get("should_dispatch_engineering")),
        email_deferred=bool(payload.get("email_deferred")),
        email_defer_reasons=list(payload.get("email_defer_reasons") or []),
    )


def _resolve_run_exit_code(report: OpsMonitorReport, args: argparse.Namespace) -> int:
    exit_rc = ops_monitor_github_actions_exit_code(report.findings)
    if exit_rc == 0:
        return 0
    if args.allow_workflow_stale_exit_zero and workflow_stale_only_failures(report.findings):
        return 0
    if report.email_deferred:
        # Pending today's slots — do not fail the Actions job; catch-up will re-check.
        return 0
    return exit_rc


def _cmd_run(args: argparse.Namespace) -> int:
    report = run_ops_monitor(
        status_path=args.status_path,
        apply_fixes=not args.no_apply,
        draft_tasks=not args.no_draft,
    )
    append_monitor_log_entry(report, path=args.monitor_log_path)
    exit_rc = _resolve_run_exit_code(report, args)
    if args.email or args.email_always:
        try:
            send_ops_monitor_email(
                report,
                only_if_not_ok=not args.email_always,
            )
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            if exit_rc != 0:
                return 1
            print(
                "Ops monitor email skipped — SMTP not configured; job exit unchanged",
                file=sys.stderr,
            )
        try:
            send_ops_weekly_digest_email()
        except ValueError:
            pass
    if args.json:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        print(f"Ops monitor: {report.overall}")
        print(f"  findings: {len(report.findings)}")
        print(f"  auto-fixes: {len(report.auto_fixes)}")
        if report.email_deferred:
            print(f"  email deferred: {len(report.email_defer_reasons)} reason(s)")
        if report.drafted_task_ids:
            print(f"  drafted tasks: {', '.join(report.drafted_task_ids)}")
        if report.should_dispatch_engineering:
            print("  engineering queue ready to dispatch")
    return exit_rc


def _cmd_red_prs_triage_catchup(args: argparse.Namespace) -> int:
    from value_investor.engineering_tasks import COMMITTED_TASKS_PATH
    from value_investor.ops_monitor import _github_token, default_github_repo
    from value_investor.red_prs_triage import patch_ops_status_red_prs_triage, run_red_prs_triage

    report = run_red_prs_triage(
        tasks_path=COMMITTED_TASKS_PATH,
        repo=default_github_repo(),
        token=_github_token(),
        apply=not args.no_apply,
    )
    if not args.no_apply:
        patch_ops_status_red_prs_triage(report, status_path=args.status_path)
    if args.json:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        print(f"red_prs={report.red_count} actions={len(report.actions)}")
    return 0


def _cmd_probe_ir_sources(args: argparse.Namespace) -> int:
    from value_investor.engineering_tasks import COMMITTED_TASKS_PATH
    from value_investor.source_allowlist_reachability import (
        DEFAULT_STORE_PATH,
        check_source_allowlist_reachability,
        load_probe_store,
        ops_finding_summary,
        queue_validated_repairs,
        write_probe_store,
    )

    findings, report = check_source_allowlist_reachability(library_root=args.library_root)
    queued: list[dict] = []
    if args.apply and not args.no_apply:
        queued = queue_validated_repairs(
            report,
            tasks_path=COMMITTED_TASKS_PATH,
            apply=True,
        )
        prior = load_probe_store(DEFAULT_STORE_PATH)
        report.rotation_cursor = int(prior.get("rotation_cursor") or report.rotation_cursor)
        write_probe_store(report, DEFAULT_STORE_PATH)
    summary, healable = ops_finding_summary(report)
    payload = {
        "finding_count": len(findings),
        "healable": healable,
        "repairs_queued": len(queued),
        "summary": summary,
        "report": report.to_dict(),
        "findings": findings,
    }
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        print(f"IR allowlist probe: {len(report.rows)} URL(s)")
        if summary:
            print(summary)
        if queued:
            print(f"  repairs queued: {len(queued)} hunter_url_repair task(s)")
    return 0


def _cmd_ingest_post_run_review(args: argparse.Namespace) -> int:
    from value_investor.data_library import DEFAULT_LIBRARY_ROOT
    from value_investor.engineering_tasks import COMMITTED_TASKS_PATH
    from value_investor.ingest_loop import DEFAULT_HEALTH_LOG_PATH
    from value_investor.ingest_post_run_review import (
        DEFAULT_STORE_PATH,
        apply_pending_safe_heals,
        review_ingest_last_runs,
        write_review_store,
    )

    library_root = args.library_root or DEFAULT_LIBRARY_ROOT
    health_log_path = args.health_log_path or DEFAULT_HEALTH_LOG_PATH
    tasks_path = args.tasks_path or COMMITTED_TASKS_PATH
    report = review_ingest_last_runs(
        library_root=library_root,
        health_log_path=health_log_path,
        tasks_path=tasks_path,
    )
    if args.apply:
        report = dict(report)
        report["apply_result"] = apply_pending_safe_heals(
            library_root=library_root,
            health_log_path=health_log_path,
            tasks_path=tasks_path,
            report=report,
        )
    if args.store_path is not None:
        write_review_store(report, args.store_path or DEFAULT_STORE_PATH)
    if args.json:
        print(json.dumps(report, indent=2, default=str))
    else:
        print("Ingest post-run review")
        for row in report.get("streams") or []:
            print(f"  {row.get('id')}: {row.get('detail')}")
        pending = report.get("pending_heals") or []
        print(f"  safe heals pending: {len(pending)}")
        print(f"  authorisation items: {len(report.get('authorisation') or [])}")
        authorised = report.get("authorised") or []
        if authorised:
            names = [
                name
                for row in authorised
                if isinstance(row, dict)
                for name in (row.get("names") or [])
            ]
            print(f"  authorised already rememoed: {', '.join(str(name) for name in names)}")
        if report.get("apply_result"):
            print(f"  applied: {report['apply_result'].get('detail')}")
    return 0


def _cmd_overnight_review(args: argparse.Namespace) -> int:
    from value_investor.overnight_auto_review import (
        run_overnight_auto_review,
        run_overnight_review_pass,
    )

    if args.observe_only:
        _, digest, finding = run_overnight_auto_review(
            data_dir=args.status_path.parent,
            apply_actions=False,
        )
        if args.json:
            print(json.dumps({"finding": finding.to_dict(), "digest": digest}, indent=2))
        else:
            print(f"Overnight review (observe): {finding.severity} {finding.summary}")
        return 0

    snapshot, digest, finding, verified = run_overnight_review_pass(
        data_dir=args.status_path.parent,
        status_path=args.status_path,
    )
    if args.json:
        print(
            json.dumps(
                {
                    "finding": finding.to_dict(),
                    "mode": snapshot.get("mode"),
                    "verified_t0": verified,
                    "digest_local_date": digest.get("local_date"),
                },
                indent=2,
            )
        )
    else:
        print(f"Overnight review: {finding.severity} — {finding.summary}")
        if verified:
            print(f"  T0 verified rows: {len(verified)}")
    return 0


def _cmd_email(args: argparse.Namespace) -> int:
    from value_investor.storage import read_json

    if not args.status_path.exists():
        print(
            f"No ops status at {args.status_path} — run ftse-ops-monitor run first", file=sys.stderr
        )
        return 1
    payload = read_json(args.status_path)
    report = _report_from_status(payload)
    try:
        send_ops_monitor_email(report, only_if_not_ok=not args.always)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps({"sent": True, "overall": report.overall}, indent=2))
    else:
        print("Ops monitor email sent")
    return 0


if __name__ == "__main__":
    sys.exit(main())
