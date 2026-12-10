from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from value_investor import universe_filing_archive_persist as persist_mod


class FakeAws:
    def __init__(self, *, stdout: str = "", returncode: int = 0, stderr: str = "") -> None:
        self.calls: list[list[str]] = []
        self.stdout = stdout
        self.returncode = returncode
        self.stderr = stderr

    def __call__(self, args):
        self.calls.append(list(args))
        return subprocess.CompletedProcess(args, self.returncode, self.stdout, self.stderr)


def test_remote_uri_uses_cold_store_prefix() -> None:
    assert (
        persist_mod.remote_uri("s3://bucket/ftse/")
        == "s3://bucket/ftse/cold-store/universe_filings/"
    )
    assert (
        persist_mod.remote_uri("s3://bucket/ftse")
        == "s3://bucket/ftse/cold-store/universe_filings/"
    )
    assert persist_mod.remote_uri("") is None
    assert persist_mod.remote_uri("/local/path") is None


def test_restore_downloads_only_pack_indexes(tmp_path: Path) -> None:
    aws = FakeAws(
        stdout="download: s3://b/x/pack_index.json to a\ndownload: s3://b/y/pack_index.json to b\n"
    )
    out = persist_mod.restore(cold_root=tmp_path / "cold", base_uri="s3://b/p/", runner=aws)
    assert out == {"configured": True, "ok": True, "error": None, "files": 2}
    args = aws.calls[0]
    assert args[:3] == ["aws", "s3", "sync"]
    assert args[3] == "s3://b/p/cold-store/universe_filings/"
    assert args[args.index("--exclude") + 1] == "*"
    assert args[args.index("--include") + 1] == "*pack_index.json"


def test_persist_uploads_and_never_deletes(tmp_path: Path) -> None:
    cold = tmp_path / "cold"
    cold.mkdir()
    aws = FakeAws(stdout="upload: a to s3://b/p/a\n")
    out = persist_mod.persist(cold_root=cold, base_uri="s3://b/p/", runner=aws)
    assert out["ok"] is True and out["files"] == 1
    assert "--delete" not in aws.calls[0]
    assert aws.calls[0][3:5] == [str(cold), "s3://b/p/cold-store/universe_filings/"]


def test_missing_uri_and_cli_failure_fail_open(tmp_path: Path) -> None:
    aws = FakeAws()
    assert persist_mod.persist(cold_root=tmp_path, base_uri="", runner=aws)["configured"] is False
    assert aws.calls == []
    failing = FakeAws(returncode=1, stderr="AccessDenied")
    out = persist_mod.persist(cold_root=tmp_path, base_uri="s3://b/p", runner=failing)
    assert out["ok"] is False and "AccessDenied" in out["error"]


def test_record_merges_steps_and_restore_resets_persist(tmp_path: Path) -> None:
    status = tmp_path / "status.json"
    cold = tmp_path / "cold"
    (cold / "markets" / "aex" / "tickers" / "ABN.AS").mkdir(parents=True)
    (cold / "markets" / "aex" / "tickers" / "ABN.AS" / "pack_index.json").write_text("{}")
    persist_mod.record("restore", {"ok": True, "files": 1}, status_path=status, cold_root=cold)
    persist_mod.record("persist", {"ok": True, "files": 3}, status_path=status, cold_root=cold)
    payload = json.loads(status.read_text())
    assert payload["restore"]["files"] == 1 and payload["persist"]["files"] == 3
    assert payload["local_packs"] == 1
    persist_mod.record("restore", {"ok": True, "files": 1}, status_path=status, cold_root=cold)
    assert "persist" not in json.loads(status.read_text())


def test_workflow_restores_before_pack_and_persists_after() -> None:
    text = Path(".github/workflows/universe-filing-archive-pack.yml").read_text(encoding="utf-8")
    restore = text.index("universe_filing_archive_persist restore")
    pack = text.index('ftse-universe-archive-pack "${ARGS[@]}"')
    persist = text.index("universe_filing_archive_persist persist")
    assert restore < pack < persist
    assert "secrets.BACKUP_S3_URI" in text
    assert "docs/data/universe_filing_archive_persistence.json" in text


def test_archive_slot_is_on_external_cron() -> None:
    proc = subprocess.run(
        [
            sys.executable,
            "scripts/import_cron_jobs.py",
            "--job",
            "universe-filing-archive-pack",
            "--dry-run",
            "--json",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    rows = json.loads(proc.stdout)
    assert len(rows) == 1
    job = rows[0]["payload"]["job"]
    assert job["schedule"]["hours"] == [22]
    assert job["schedule"]["minutes"] == [0]
    assert job["schedule"]["wdays"] == [-1]
    assert "universe-filing-archive-pack.yml" in job["url"]
    trigger = Path(".github/workflows/import-ingest-crons.yml").read_text(encoding="utf-8")
    assert ".github/workflows/universe-filing-archive-pack.yml" in trigger
    assert "--job universe-filing-archive-pack" in trigger
