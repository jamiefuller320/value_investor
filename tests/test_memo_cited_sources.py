from __future__ import annotations

import subprocess
from datetime import date
from pathlib import Path

import pytest

from value_investor.memo_cited_sources import (
    PROVENANCE_FILENAME,
    _audit_log_row_inputs,
    build_generation_record,
    persist_memo_generation_provenance,
    structured_body_cites,
)
from value_investor.memo_model_comparison import snapshot_digest


def _git_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    subprocess.run(["git", "init", "-q"], check=True)
    subprocess.run(["git", "config", "user.email", "a@b.c"], check=True)
    subprocess.run(["git", "config", "user.name", "t"], check=True)
    return tmp_path


def test_structured_body_cites() -> None:
    text = "FY body (`3bd3d5215ace6e8f.txt`) and path filings/bodies/093c4cd2e4a3aee7.txt"
    cites = structured_body_cites(text)
    assert "filings/bodies/3bd3d5215ace6e8f.txt" in cites
    assert "filings/bodies/093c4cd2e4a3aee7.txt" in cites


def test_persist_provenance_and_commit_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _git_repo(tmp_path, monkeypatch)
    ticker_dir = root / "docs" / "data" / "research" / "T0"
    sources = ticker_dir / "sources" / "filings" / "bodies"
    sources.mkdir(parents=True)
    (sources / "annual.txt").write_text("committed body", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], check=True)
    subprocess.run(["git", "commit", "-qm", "base"], check=True)
    (sources / "annual.txt").write_text("refreshed body", encoding="utf-8")
    ticker_dir.joinpath("research.md").write_text(
        "memo cites `annual.txt` in filings/bodies/annual.txt\n"
        "EVIDENCE\n"
        '- [filings/bodies/annual.txt] "refreshed body" — claim',
        encoding="utf-8",
    )
    paths = persist_memo_generation_provenance(
        repo_root=root,
        ticker_dir=ticker_dir,
        sources_dir=ticker_dir / "sources",
        memo_job="test_job",
        memo_updated_at="2026-11-10T00:00:00+00:00",
    )
    assert (ticker_dir / PROVENANCE_FILENAME).is_file()
    assert any("/sources/" in p for p in paths)
    record = build_generation_record(
        repo_root=root,
        sources_dir=ticker_dir / "sources",
        memo_markdown=ticker_dir.joinpath("research.md").read_text(encoding="utf-8"),
        memo_job="test",
        memo_updated_at="2026-11-10T00:00:00+00:00",
    )
    assert record.get("basis") == "worktree_untracked_or_dirty"
    assert snapshot_digest(ticker_dir / "sources")["filing_bodies"] == 1


def test_audit_log_inputs_detects_missing_sources(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _git_repo(tmp_path, monkeypatch)
    rel = "docs/data/research/T0/sources/financials_annual.json"
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"a": 1}', encoding="utf-8")
    subprocess.run(["git", "add", "-A"], check=True)
    commit = subprocess.run(
        ["git", "commit", "-qm", "c"], capture_output=True, text=True, check=True
    )
    head = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()
    path.write_text('{"a": 2}', encoding="utf-8")
    import hashlib

    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    row = {
        "data_commit": head,
        "inputs": [{"path": rel, "sha256": digest}],
    }
    gaps = _audit_log_row_inputs(root, row, market="ftse350", ticker="T0", memo_job="j")
    assert gaps and gaps[0].reason == "hash_mismatch"