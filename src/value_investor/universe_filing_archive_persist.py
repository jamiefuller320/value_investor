"""Keep cold-store packs between archive runs (owner, 2026-12-09: S3).

The archive lane writes packs to the runner's disk, which is discarded after
each run. Before a run, ``restore`` pulls every ``pack_index.json`` from the
backup bucket so the writers skip tickers already held; after the run,
``persist`` uploads new packs. The remote copy is never deleted from here.

Bucket: ``BACKUP_S3_URI`` (shared with the weekly data backup) under
``cold-store/universe_filings/``. Credentials are the standard ``AWS_*``
variables. Every step fails open: a missing secret or a CLI error is recorded
in ``docs/data/universe_filing_archive_persistence.json`` and the lane carries
on, so the complete-names scoreboard can report it.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from value_investor.storage import read_json, write_json
from value_investor.universe_filing_archive_hydrate import DEFAULT_COLD_ROOT

DEFAULT_STATUS_PATH = Path("docs/data/universe_filing_archive_persistence.json")
REMOTE_PREFIX = "cold-store/universe_filings/"
BACKEND = "s3"
SCHEMA_VERSION = 1

Runner = Callable[[Sequence[str]], subprocess.CompletedProcess[str]]


def _default_runner(args: Sequence[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(list(args), capture_output=True, text=True, check=False, timeout=900)


def remote_uri(base: str | None = None) -> str | None:
    """Cold-store prefix under ``BACKUP_S3_URI``, or None when unset."""
    value = str(base if base is not None else os.environ.get("BACKUP_S3_URI") or "").strip()
    if not value.startswith("s3://"):
        return None
    return value.rstrip("/") + "/" + REMOTE_PREFIX


def _count(stdout: str, verb: str) -> int:
    return sum(1 for line in stdout.splitlines() if line.strip().startswith(f"{verb}:"))


def _sync(
    source: str,
    dest: str,
    *,
    verb: str,
    extra: Sequence[str] = (),
    runner: Runner,
) -> dict[str, Any]:
    if runner is _default_runner and not shutil.which("aws"):
        return {"ok": False, "error": "aws CLI not found", "files": 0}
    args = ["aws", "s3", "sync", source, dest, "--no-progress", *extra]
    try:
        result = runner(args)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "error": str(exc)[:300], "files": 0}
    if result.returncode != 0:
        return {
            "ok": False,
            "error": (result.stderr or result.stdout or f"exit {result.returncode}")[-300:],
            "files": _count(result.stdout or "", verb),
        }
    return {"ok": True, "error": None, "files": _count(result.stdout or "", verb)}


def restore(
    *,
    cold_root: Path = DEFAULT_COLD_ROOT,
    base_uri: str | None = None,
    runner: Runner = _default_runner,
) -> dict[str, Any]:
    """Download every pack index so held tickers are skipped this run."""
    uri = remote_uri(base_uri)
    if uri is None:
        return {"ok": False, "configured": False, "error": "BACKUP_S3_URI not set", "files": 0}
    Path(cold_root).mkdir(parents=True, exist_ok=True)
    out = _sync(
        uri,
        str(cold_root),
        verb="download",
        extra=["--exclude", "*", "--include", "*pack_index.json"],
        runner=runner,
    )
    return {"configured": True, **out}


def persist(
    *,
    cold_root: Path = DEFAULT_COLD_ROOT,
    base_uri: str | None = None,
    runner: Runner = _default_runner,
) -> dict[str, Any]:
    """Upload packs written this run. Never deletes remote objects."""
    uri = remote_uri(base_uri)
    if uri is None:
        return {"ok": False, "configured": False, "error": "BACKUP_S3_URI not set", "files": 0}
    if not Path(cold_root).exists():
        return {"ok": True, "configured": True, "error": None, "files": 0}
    out = _sync(str(cold_root), uri, verb="upload", runner=runner)
    return {"configured": True, **out}


def local_pack_count(cold_root: Path = DEFAULT_COLD_ROOT) -> int:
    root = Path(cold_root)
    return sum(1 for _ in root.rglob("pack_index.json")) if root.exists() else 0


def record(
    step: str,
    outcome: dict[str, Any],
    *,
    status_path: Path = DEFAULT_STATUS_PATH,
    cold_root: Path = DEFAULT_COLD_ROOT,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Merge one step's outcome into the committed persistence status."""
    path = Path(status_path)
    previous: dict[str, Any] = {}
    if path.exists():
        try:
            loaded = read_json(path)
            previous = loaded if isinstance(loaded, dict) else {}
        except (OSError, ValueError, TypeError):
            previous = {}
    if step == "restore":
        previous.pop("persist", None)
    now = datetime.now(UTC).isoformat()
    payload = {
        **previous,
        "schema_version": SCHEMA_VERSION,
        "backend": BACKEND,
        "remote_prefix": REMOTE_PREFIX,
        "updated_at": now,
        "run_id": run_id or os.environ.get("GITHUB_RUN_ID") or previous.get("run_id"),
        step: {"at": now, **outcome},
        "local_packs": local_pack_count(cold_root),
    }
    write_json(path, payload, compact=False)
    return payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Cold-store pack persistence (S3)")
    parser.add_argument("step", choices=("restore", "persist"))
    parser.add_argument("--cold-root", type=Path, default=DEFAULT_COLD_ROOT)
    parser.add_argument("--status", type=Path, default=DEFAULT_STATUS_PATH)
    args = parser.parse_args(argv)
    action = restore if args.step == "restore" else persist
    outcome = action(cold_root=args.cold_root)
    record(args.step, outcome, status_path=args.status, cold_root=args.cold_root)
    verb = "restored" if args.step == "restore" else "uploaded"
    print(
        f"{args.step}: ok={outcome.get('ok')} {verb}={outcome.get('files')} "
        f"configured={outcome.get('configured')} error={outcome.get('error')}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "DEFAULT_STATUS_PATH",
    "REMOTE_PREFIX",
    "local_pack_count",
    "persist",
    "record",
    "remote_uri",
    "restore",
]
