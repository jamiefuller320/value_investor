"""``ftse-library remote-manifest`` subcommands (L760 PR4)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from value_investor.library_remote_manifest import DEFAULT_MANIFEST_PATH, load_manifest
from value_investor.library_remote_manifest_ops import (
    build_manifest_from_disk,
    diff_manifest_files,
    verify_manifest,
)
from value_investor.storage import write_json


def register_remote_manifest_commands(
    sub: argparse._SubParsersAction[argparse.ArgumentParser],
    *,
    common: argparse.ArgumentParser,
) -> None:
    remote = sub.add_parser(
        "remote-manifest",
        help="Build, verify, or diff the library cold-store manifest (no S3 I/O)",
    )
    rm_sub = remote.add_subparsers(dest="remote_manifest_command", required=True)

    build = rm_sub.add_parser(
        "build",
        parents=[common],
        help="Hash cold library files on disk into a manifest JSON",
    )
    build.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_MANIFEST_PATH,
        help=f"Write path (default: {DEFAULT_MANIFEST_PATH})",
    )
    build.add_argument(
        "--parent",
        type=Path,
        default=None,
        help="Previous manifest (copies prefixes/residency; sets parent_generation_id)",
    )
    build.add_argument(
        "--bucket-prefix",
        type=str,
        default=None,
        help="s3://…/ftse-library-cold/ URI (default: from BACKUP_S3_URI when set)",
    )
    build.add_argument(
        "--repo-root",
        type=Path,
        default=Path.cwd(),
        help="Repository root for git_ref_hint",
    )
    build.add_argument("--dry-run", action="store_true", help="Print summary without writing")
    build.add_argument("--json", action="store_true")
    build.set_defaults(func=cmd_remote_manifest_build)

    verify = rm_sub.add_parser(
        "verify",
        parents=[common],
        help="Validate manifest schema and optionally spot-check on-disk hashes",
    )
    verify.add_argument(
        "manifest",
        type=Path,
        nargs="?",
        default=DEFAULT_MANIFEST_PATH,
        help=f"Manifest path (default: {DEFAULT_MANIFEST_PATH})",
    )
    verify.add_argument(
        "--schema-only",
        action="store_true",
        help="Skip on-disk hash checks",
    )
    verify.add_argument(
        "--spot-check",
        type=int,
        default=None,
        metavar="N",
        help="Verify hashes for the first N objects (default: schema only)",
    )
    verify.add_argument(
        "--check-all",
        action="store_true",
        help="Verify every listed object on disk (can be slow)",
    )
    verify.add_argument("--json", action="store_true")
    verify.set_defaults(func=cmd_remote_manifest_verify)

    diff = rm_sub.add_parser(
        "diff",
        help="Compare two manifest files by rel_path and sha256",
    )
    diff.add_argument("left", type=Path, help="Baseline manifest")
    diff.add_argument("right", type=Path, help="Newer manifest")
    diff.add_argument("--json", action="store_true")
    diff.set_defaults(func=cmd_remote_manifest_diff)

    sync = rm_sub.add_parser(
        "dual-write",
        parents=[common],
        help="Upload cold blobs to S3 (skip existing) and refresh remote_manifest.json",
    )
    sync.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_MANIFEST_PATH,
        help=f"Manifest path (default: {DEFAULT_MANIFEST_PATH})",
    )
    sync.add_argument(
        "--status",
        type=Path,
        default=Path("docs/data/library_cold_dual_write.json"),
        help="Dual-write status JSON for ops-monitor",
    )
    sync.add_argument("--repo-root", type=Path, default=Path.cwd())
    sync.add_argument(
        "--bucket-prefix",
        type=str,
        default=None,
        help="s3://…/ftse-library-cold/ URI (default: from BACKUP_S3_URI)",
    )
    sync.add_argument("--dry-run", action="store_true")
    sync.add_argument("--json", action="store_true")
    sync.set_defaults(func=cmd_remote_manifest_dual_write)


def cmd_remote_manifest_dual_write(args: argparse.Namespace) -> int:
    from value_investor.library_cold_dual_write import run_dual_write_sync

    outcome = run_dual_write_sync(
        repo_root=args.repo_root,
        library_root=args.root,
        manifest_path=args.output,
        status_path=args.status,
        bucket_prefix=args.bucket_prefix,
        dry_run=args.dry_run,
    )
    if args.json:
        print(json.dumps(outcome, indent=2))
    else:
        upload = outcome["upload"]
        print(
            f"dual-write: ok={upload.get('ok')} skipped={upload.get('skipped')} "
            f"keys_uploaded={upload.get('keys_uploaded')} bytes={upload.get('bytes_uploaded')} "
            f"manifest_objects={outcome.get('manifest_object_count')}"
        )
        if upload.get("reason"):
            print(f"skip: {upload['reason']}")
    upload = outcome["upload"]
    return 0 if upload.get("ok") else 1


def cmd_remote_manifest_build(args: argparse.Namespace) -> int:
    parent = load_manifest(args.parent) if args.parent else None
    from value_investor.library_remote_manifest_ops import git_ref_hint

    manifest = build_manifest_from_disk(
        args.root,
        bucket_prefix=args.bucket_prefix,
        parent_manifest=parent,
        git_ref_hint=git_ref_hint(args.repo_root),
        repo_root=args.repo_root,
    )
    summary = {
        "generation_id": manifest.generation_id,
        "object_count": manifest.stats.object_count if manifest.stats else len(manifest.objects),
        "total_bytes": manifest.stats.total_bytes if manifest.stats else 0,
        "output": str(args.output),
        "dry_run": bool(args.dry_run),
    }
    if args.dry_run:
        if args.json:
            print(json.dumps(summary, indent=2))
        else:
            print(
                f"dry-run: would write {args.output} "
                f"({summary['object_count']} objects, {summary['total_bytes']} bytes)"
            )
        return 0
    args.output.parent.mkdir(parents=True, exist_ok=True)
    write_json(args.output, manifest.to_dict(), compact=False)
    if args.json:
        summary["written"] = True
        print(json.dumps(summary, indent=2))
    else:
        print(f"Wrote {args.output} ({summary['object_count']} objects)")
    return 0


def cmd_remote_manifest_verify(args: argparse.Namespace) -> int:
    if args.check_all and args.spot_check is not None:
        print("Use only one of --check-all or --spot-check", file=sys.stderr)
        return 2
    schema_only = bool(args.schema_only)
    spot_check = args.spot_check
    if args.check_all:
        result = verify_manifest(
            args.manifest,
            library_root=args.root,
            schema_only=False,
            check_all=True,
        )
    else:
        result = verify_manifest(
            args.manifest,
            library_root=args.root,
            schema_only=schema_only,
            spot_check=spot_check,
        )
    if args.json:
        print(json.dumps(result.to_dict(), indent=2))
    else:
        if result.schema_errors:
            for row in result.schema_errors:
                print(row, file=sys.stderr)
        if result.object_errors:
            for row in result.object_errors:
                print(row, file=sys.stderr)
        if result.ok:
            checked = result.checked_objects
            extra = f", checked {checked} object(s) on disk" if checked else ""
            print(f"OK — {args.manifest}{extra}")
    return 0 if result.ok else 1


def cmd_remote_manifest_diff(args: argparse.Namespace) -> int:
    result = diff_manifest_files(args.left, args.right)
    payload = result.to_dict()
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        print(
            f"{args.left.name} ({result.left_object_count}) → "
            f"{args.right.name} ({result.right_object_count})"
        )
        print(
            f"  added: {len(result.added)}, removed: {len(result.removed)}, changed: {len(result.changed)}"
        )
        for label, rows in (
            ("added", result.added),
            ("removed", result.removed),
            ("changed", result.changed),
        ):
            if not rows:
                continue
            print(f"  {label}:")
            for rel in rows[:20]:
                print(f"    {rel}")
            if len(rows) > 20:
                print(f"    … and {len(rows) - 20} more")
    if result.added or result.removed or result.changed:
        return 1
    return 0
