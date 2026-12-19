"""CLI for the data self-heal loop. Drill-down only; the workflow is the trigger."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

from value_investor.data_self_heal import (
    CONFIG_PATH,
    LOG_PATH,
    commands_for,
    confirm_dispatches,
    data_workflow_display_names,
    handle_event,
    handle_findings,
    health_findings,
    load_log,
    mark_revert,
    note_merge,
    prepare_dispatch,
    revert_allowed,
    summarize_log,
    sweep_maintenance,
    unclassified_workflow_files,
)
from value_investor.engineering_tasks import COMMITTED_TASKS_PATH
from value_investor.storage import read_json


def _print_json(payload: object) -> None:
    print(json.dumps(payload, indent=2, default=str))


def _execute(commands: list[list[str]]) -> list[dict[str, object]]:
    results: list[dict[str, object]] = []
    for argv in commands:
        completed = subprocess.run(argv, check=False, capture_output=True, text=True)
        results.append(
            {
                "argv": argv,
                "returncode": completed.returncode,
                "stderr": (completed.stderr or "")[-400:],
            }
        )
    return results


def _is_dispatch_command(argv: list[str]) -> bool:
    return (
        len(argv) >= 4
        and argv[0] == "gh"
        and argv[1] == "workflow"
        and argv[2] == "run"
        and argv[3] in {"engineering-agent.yml", "engineering-queue.yml"}
    )


def _gh_run_lookup(workflow_file: str) -> list[dict[str, object]]:
    completed = subprocess.run(
        [
            "gh",
            "run",
            "list",
            "--workflow",
            workflow_file,
            "--branch",
            "main",
            "--limit",
            "12",
            "--json",
            "databaseId,conclusion,createdAt,status",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0 or not completed.stdout.strip():
        return []
    try:
        rows = json.loads(completed.stdout)
    except json.JSONDecodeError:
        return []
    found: list[dict[str, object]] = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        if str(row.get("status") or "") != "completed":
            continue
        found.append(
            {
                "run_id": str(row.get("databaseId") or ""),
                "conclusion": row.get("conclusion"),
                "created_at": row.get("createdAt"),
            }
        )
    return found


def _cmd_run(args: argparse.Namespace) -> int:
    log_text = ""
    if args.log_file:
        log_text = Path(args.log_file).read_text(encoding="utf-8", errors="replace")
    if args.warning_excerpt and not log_text:
        log_text = args.warning_excerpt
    results: list[dict[str, object]] = []
    lookup = (
        _gh_run_lookup
        if args.apply or args.sweep or args.workflow_file or args.workflow_name
        else None
    )
    maintained = sweep_maintenance(
        log_path=Path(args.log_path),
        tasks_path=Path(args.tasks_path),
        config_path=Path(args.config_path),
        run_lookup=lookup,
    )
    if (
        maintained.get("reconciled_tasks")
        or maintained.get("verified")
        or maintained.get("commands")
    ):
        if args.apply and maintained.get("commands"):
            maintained["executed"] = _execute(list(maintained.get("commands") or []))
        results.append({"action": "reconcile", "reason": "activity log reconciled", **maintained})
    if args.workflow_file or args.workflow_name:
        workflow_file = args.workflow_file or ""
        if not workflow_file and args.workflow_name:
            from value_investor.data_self_heal import file_for_display_name

            workflow_file = file_for_display_name(args.workflow_name)
        kind = "missed_slot" if args.missed_slot else "failure"
        if args.warnings_detected and args.conclusion in {"", "success"}:
            kind = "failure"
        event = handle_event(
            workflow_file=workflow_file,
            conclusion=args.conclusion or ("failure" if log_text else "success"),
            log_text=log_text,
            run_id=args.run_id,
            run_url=args.run_url,
            head_branch=args.head_branch or "main",
            warnings_detected=bool(args.warnings_detected),
            kind=kind,
            log_path=Path(args.log_path),
            tasks_path=Path(args.tasks_path),
            config_path=Path(args.config_path),
        )
        if args.apply:
            commands = list(event.get("commands") or [])
            if args.defer_dispatch:
                commands = [cmd for cmd in commands if not _is_dispatch_command(cmd)]
            event["executed"] = _execute(commands)
        results.append(event)
    if args.sweep:
        ops_path = Path(args.ops_status)
        findings: list[dict[str, object]] = []
        if ops_path.is_file():
            payload = read_json(ops_path)
            raw = payload.get("findings") if isinstance(payload, dict) else []
            findings = [row for row in raw or [] if isinstance(row, dict)]
        swept = handle_findings(
            findings,
            log_path=Path(args.log_path),
            tasks_path=Path(args.tasks_path),
            config_path=Path(args.config_path),
            data_dir=Path(args.data_dir),
        )
        if args.apply:
            for row in swept:
                commands = list(row.get("commands") or [])
                if args.defer_dispatch:
                    commands = [cmd for cmd in commands if not _is_dispatch_command(cmd)]
                row["executed"] = _execute(commands)
        results.extend(swept)
        from value_investor.finding_families import handle_finding_families

        families = handle_finding_families(
            findings,
            log_path=Path(args.log_path),
            tasks_path=Path(args.tasks_path),
            config_path=Path(args.config_path),
            data_dir=Path(args.data_dir),
            apply=bool(args.apply),
        )
        if args.apply:
            for row in families:
                commands = [
                    cmd
                    for cmd in (row.get("commands") or [])
                    if cmd and cmd[0] != "ftse-strategy-book-prices"
                ]
                if commands:
                    row["executed"] = _execute(commands)
        results.extend(families)
    revert_sha = ""
    for row in results:
        if row.get("revert_sha"):
            revert_sha = str(row["revert_sha"])
    if args.json or not results:
        _print_json({"results": results, "revert_sha": revert_sha})
    else:
        for row in results:
            print(f"{row.get('action')}: {row.get('reason')}")
    if args.github_output and revert_sha and revert_allowed(revert_sha):
        with Path(args.github_output).open("a", encoding="utf-8") as handle:
            handle.write(f"revert_sha={revert_sha}\n")
    return 0


def _cmd_dispatch_ready(args: argparse.Namespace) -> int:
    if args.require_on_main:
        subprocess.run(
            ["git", "fetch", "origin", "main"],
            check=False,
            capture_output=True,
            text=True,
        )
    prepared = prepare_dispatch(
        log_path=Path(args.log_path),
        tasks_path=Path(args.tasks_path),
        config_path=Path(args.config_path),
        require_on_main=bool(args.require_on_main),
    )
    executed: list[dict[str, object]] = []
    if args.apply and prepared.get("commands"):
        executed = _execute(list(prepared.get("commands") or []))
        failed_ids: list[str] = []
        ok_ids: list[str] = []
        ready_ids = [str(task_id) for task_id in (prepared.get("ready") or [])]
        family_ready = {str(task_id) for task_id in (prepared.get("family_ready") or [])}
        agent_ids = [task_id for task_id in ready_ids if task_id not in family_ready]
        agent_results = [
            row for row in executed if list(row.get("argv") or [])[3:4] == ["engineering-agent.yml"]
        ]
        queue_results = [
            row for row in executed if list(row.get("argv") or [])[3:4] == ["engineering-queue.yml"]
        ]
        for index, task_id in enumerate(agent_ids):
            result = agent_results[index] if index < len(agent_results) else {"returncode": 1}
            if int(result.get("returncode") or 0) == 0:
                ok_ids.append(task_id)
            else:
                failed_ids.append(task_id)
        if family_ready:
            queue_ok = bool(queue_results) and all(
                int(row.get("returncode") or 0) == 0 for row in queue_results
            )
            if queue_ok:
                ok_ids.extend(task_id for task_id in ready_ids if task_id in family_ready)
            else:
                failed_ids.extend(task_id for task_id in ready_ids if task_id in family_ready)
        if ok_ids:
            confirm_dispatches(
                ok_ids,
                ok=True,
                log_path=Path(args.log_path),
                config_path=Path(args.config_path),
            )
        if failed_ids:
            confirm_dispatches(
                failed_ids,
                ok=False,
                log_path=Path(args.log_path),
                config_path=Path(args.config_path),
                reason="engineering dispatch command failed",
            )
    payload = {**prepared, "executed": executed}
    _print_json(payload)
    return 0


def _cmd_note_merge(args: argparse.Namespace) -> int:
    row = note_merge(
        task_id=args.task_id,
        merge_sha=args.merge_sha,
        pr_url=args.pr_url,
        pr_number=args.pr_number,
        log_path=Path(args.log_path),
    )
    _print_json({"updated": row is not None, "entry": row})
    return 0 if row else 1


def _cmd_note_revert(args: argparse.Namespace) -> int:
    if not revert_allowed(args.merge_sha):
        print("merge sha must be hex", file=sys.stderr)
        return 2
    row = mark_revert(merge_sha=args.merge_sha, ok=bool(args.ok), log_path=Path(args.log_path))
    _print_json({"updated": row is not None, "entry": row})
    return 0 if row else 1


def _cmd_summary(args: argparse.Namespace) -> int:
    log = load_log(Path(args.log_path))
    summary = log.get("summary") if isinstance(log.get("summary"), dict) else None
    if not summary:
        summary = summarize_log(list(log.get("entries") or []))
    _print_json(summary)
    return 0


def _cmd_registry(args: argparse.Namespace) -> int:
    payload = {
        "data_workflows": data_workflow_display_names(Path(args.workflow_dir)),
        "unclassified": unclassified_workflow_files(Path(args.workflow_dir)),
        "health": health_findings(Path(args.log_path)),
    }
    _print_json(payload)
    return 0 if not payload["unclassified"] else 1


def _cmd_commands(args: argparse.Namespace) -> int:
    """Print the gh commands the last matching log row would run. Tests and drill-down."""
    log = load_log(Path(args.log_path))
    rows = list(log.get("entries") or [])
    if args.signature:
        rows = [row for row in rows if row.get("signature") == args.signature]
    if not rows:
        _print_json({"commands": []})
        return 0
    _print_json({"commands": commands_for(rows[-1])})
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ftse-data-self-heal")
    parser.add_argument("--log-path", default=str(LOG_PATH))
    parser.add_argument("--tasks-path", default=str(COMMITTED_TASKS_PATH))
    parser.add_argument("--config-path", default=str(CONFIG_PATH))
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="Handle one workflow result and/or sweep findings")
    run.add_argument("--workflow-file", default="")
    run.add_argument("--workflow-name", default="")
    run.add_argument("--conclusion", default="")
    run.add_argument("--run-id", default=None)
    run.add_argument("--run-url", default=None)
    run.add_argument("--head-branch", default="main")
    run.add_argument("--log-file", default=None)
    run.add_argument("--warning-excerpt", default="")
    run.add_argument("--warnings-detected", action="store_true")
    run.add_argument("--missed-slot", action="store_true")
    run.add_argument("--sweep", action="store_true")
    run.add_argument("--ops-status", default="docs/data/ops_status.json")
    run.add_argument("--data-dir", default="docs/data")
    run.add_argument("--apply", action="store_true")
    run.add_argument(
        "--defer-dispatch",
        action="store_true",
        help="Record the task and skip engineering-agent dispatch until dispatch-ready",
    )
    run.add_argument("--json", action="store_true")
    run.add_argument("--github-output", default="")
    run.set_defaults(func=_cmd_run)

    ready = sub.add_parser(
        "dispatch-ready",
        help="Dispatch engineering-agent only for task rows that are persisted",
    )
    ready.add_argument("--apply", action="store_true")
    ready.add_argument("--require-on-main", action="store_true")
    ready.add_argument("--json", action="store_true")
    ready.set_defaults(func=_cmd_dispatch_ready)

    note = sub.add_parser("note-merge", help="Mark a merged fix as awaiting the next run")
    note.add_argument("--task-id", required=True)
    note.add_argument("--merge-sha", required=True)
    note.add_argument("--pr-url", default=None)
    note.add_argument("--pr-number", type=int, default=None)
    note.set_defaults(func=_cmd_note_merge)

    reverted = sub.add_parser("note-revert", help="Record whether an auto-revert pushed")
    reverted.add_argument("--merge-sha", required=True)
    reverted.add_argument("--ok", action="store_true")
    reverted.set_defaults(func=_cmd_note_revert)

    summary = sub.add_parser("summary", help="Print the activity-log summary")
    summary.set_defaults(func=_cmd_summary)

    registry = sub.add_parser("registry", help="Print data workflow names")
    registry.add_argument("--workflow-dir", default=".github/workflows")
    registry.set_defaults(func=_cmd_registry)

    commands = sub.add_parser("commands", help="Print gh argv for the latest log row")
    commands.add_argument("--signature", default="")
    commands.set_defaults(func=_cmd_commands)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
