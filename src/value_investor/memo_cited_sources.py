"""Memo cited-source provenance for observe and forward memo jobs (N289).

Every path a committed memo cites in its evidence appendix must either exist in
git at a recorded commit with matching content hashes, or the generation step
must publish those bytes on the commit path (``written_paths``).
"""

from __future__ import annotations

import hashlib
import json
import re
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from value_investor.storage import read_json, write_json
from value_investor.strategy_book_forward import git_blob_at, git_log_commit

PROVENANCE_FILENAME = "memo_generation_provenance.json"
SCHEMA_VERSION = 1

TITLE_GAPS = "Memo cited sources not reproducible from git"
TITLE_OK = "Memo cited sources provenance (observe)"

_STRATEGY_MEMO_LOGS: tuple[tuple[str, str], ...] = (
    ("strategy_book_memo_job", "docs/data/strategy_book_memo_log.jsonl"),
    (
        "strategy_book_memo_ranking_shadow",
        "docs/data/strategy_book_memo_ranking_shadow_memos.jsonl",
    ),
    ("strategy_book_forward_pending_fill", "docs/data/strategy_book_memo_log.jsonl"),
)


@dataclass
class CitedGap:
    ticker: str
    market: str
    memo_job: str
    cited_path: str
    reason: str
    rel_git: str | None = None


@dataclass
class AuditReport:
    memos_scanned: int = 0
    cited_total: int = 0
    gaps: list[CitedGap] = field(default_factory=list)
    by_job: Counter[str] = field(default_factory=Counter)

    def to_dict(self) -> dict[str, Any]:
        return {
            "memos_scanned": self.memos_scanned,
            "cited_total": self.cited_total,
            "gap_count": len(self.gaps),
            "gaps_by_job": dict(self.by_job),
            "gaps": [
                {
                    "ticker": g.ticker,
                    "market": g.market,
                    "memo_job": g.memo_job,
                    "cited_path": g.cited_path,
                    "reason": g.reason,
                    "rel_git": g.rel_git,
                }
                for g in self.gaps[:200]
            ],
        }


def provenance_path(ticker_dir: Path) -> Path:
    return ticker_dir / PROVENANCE_FILENAME


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _repo_rel(repo_root: Path, path: Path) -> str | None:
    try:
        return path.resolve().relative_to(repo_root.resolve()).as_posix()
    except ValueError:
        return None


def _memo_as_of(memo_updated_at: str | None) -> date:
    if not memo_updated_at:
        return datetime.now(UTC).date()
    try:
        return datetime.fromisoformat(str(memo_updated_at).replace("Z", "+00:00")).date()
    except ValueError:
        return datetime.now(UTC).date()


_BODY_ID_RE = re.compile(r"`([0-9a-f]{16}\.txt)`")
_BODY_PATH_RE = re.compile(
    r"(?:filings/bodies/|sources/filings/bodies/)([0-9a-f]{16}\.txt)",
    re.IGNORECASE,
)


def structured_body_cites(memo_markdown: str) -> list[str]:
    """Filing body filenames cited in structured research memos (backticks and paths)."""
    found: set[str] = set()
    for match in _BODY_ID_RE.finditer(memo_markdown):
        found.add(f"filings/bodies/{match.group(1)}")
    for match in _BODY_PATH_RE.finditer(memo_markdown):
        found.add(f"filings/bodies/{match.group(1)}")
    return sorted(found)


def cited_evidence_rows(
    memo_markdown: str, *, sources_dir: Path, as_of: date
) -> list[dict[str, Any]]:
    from value_investor.memo_model_comparison import _resolve, score_memo

    scored = score_memo(memo_markdown, sources_dir=sources_dir, as_of=as_of)
    rows = [
        row for row in scored.get("evidence") or [] if isinstance(row, dict) and row.get("parsed")
    ]
    if rows:
        return rows
    out: list[dict[str, Any]] = []
    for rel in structured_body_cites(memo_markdown):
        path = _resolve(sources_dir, rel)
        out.append(
            {
                "path": rel,
                "parsed": True,
                "resolves": path is not None and path.is_file(),
                "filing_body": True,
            }
        )
    return out


def build_generation_record(
    *,
    repo_root: Path,
    sources_dir: Path,
    memo_markdown: str,
    memo_job: str,
    memo_updated_at: str | None,
) -> dict[str, Any]:
    from value_investor.memo_model_comparison import (
        _resolve,
        snapshot_digest,
        sources_commit,
    )

    as_of = _memo_as_of(memo_updated_at)
    worktree = snapshot_digest(sources_dir) if sources_dir.is_dir() else {}
    commit = sources_commit(repo_root, sources_dir) if sources_dir.is_dir() else None
    cited_files: list[dict[str, str]] = []
    seen: set[str] = set()
    for row in cited_evidence_rows(memo_markdown, sources_dir=sources_dir, as_of=as_of):
        cited = str(row.get("path") or "").strip()
        if not cited or cited in seen:
            continue
        seen.add(cited)
        resolved = _resolve(sources_dir, cited)
        if resolved is None or not resolved.is_file():
            cited_files.append({"cited_path": cited, "rel": "", "sha256": ""})
            continue
        rel = resolved.relative_to(sources_dir.resolve()).as_posix()
        cited_files.append(
            {
                "cited_path": cited,
                "rel": rel,
                "sha256": _sha256_file(resolved),
            }
        )
    record: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "memo_job": memo_job,
        "generated_at": datetime.now(UTC).isoformat(),
        "memo_updated_at": memo_updated_at,
        "worktree": worktree,
        "cited_files": cited_files,
    }
    if commit:
        record["git_commit"] = commit
        record["basis"] = "worktree_matches_head"
    elif worktree:
        record["basis"] = "worktree_untracked_or_dirty"
    return record


def reproducible_at_commit(
    repo_root: Path,
    ticker_dir: Path,
    record: dict[str, Any],
    *,
    commit: str | None = None,
) -> tuple[bool, list[CitedGap]]:
    """Return whether every cited file with a hash exists at ``commit`` with that hash."""
    gaps: list[CitedGap] = []
    commit = commit or str(record.get("git_commit") or "")
    sources_dir = ticker_dir / "sources"
    rel_root = _repo_rel(repo_root, sources_dir) or ""
    for item in record.get("cited_files") or []:
        if not isinstance(item, dict):
            continue
        rel = str(item.get("rel") or "").strip()
        digest = str(item.get("sha256") or "").strip()
        cited = str(item.get("cited_path") or rel or "")
        if not rel or not digest:
            gaps.append(
                CitedGap("", "", str(record.get("memo_job") or ""), cited, "unresolved_or_empty")
            )
            continue
        git_path = f"{rel_root}/{rel}" if rel_root else rel
        blob = git_blob_at(repo_root, commit, git_path) if commit else None
        if blob is None:
            gaps.append(
                CitedGap(
                    "", "", str(record.get("memo_job") or ""), cited, "missing_at_commit", git_path
                )
            )
            continue
        if _sha256_bytes(blob) != digest:
            gaps.append(
                CitedGap(
                    "", "", str(record.get("memo_job") or ""), cited, "hash_mismatch", git_path
                )
            )
    return (not gaps, gaps)


def commit_paths_for_publish(
    repo_root: Path,
    ticker_dir: Path,
    record: dict[str, Any],
) -> list[str]:
    """Paths under ``sources/`` that should be committed so cites are reproducible."""
    sources_dir = ticker_dir / "sources"
    if not sources_dir.is_dir():
        return [str(_repo_rel(repo_root, provenance_path(ticker_dir)) or "")]
    out: list[str] = []
    prov_rel = _repo_rel(repo_root, provenance_path(ticker_dir))
    if prov_rel:
        out.append(prov_rel)
    rel_root = _repo_rel(repo_root, sources_dir)
    if not rel_root:
        return out
    commit_at = str(record.get("git_commit") or "")
    for item in record.get("cited_files") or []:
        if not isinstance(item, dict):
            continue
        rel = str(item.get("rel") or "").strip()
        digest = str(item.get("sha256") or "").strip()
        if not rel or not digest:
            continue
        git_path = f"{rel_root}/{rel}"
        blob = git_blob_at(repo_root, commit_at, git_path) if commit_at else None
        if blob is not None and _sha256_bytes(blob) == digest:
            continue
        disk = sources_dir / rel
        if disk.is_file() and _sha256_file(disk) == digest:
            out.append(git_path)
    return sorted(set(out))


def persist_memo_generation_provenance(
    *,
    repo_root: Path,
    ticker_dir: Path,
    sources_dir: Path,
    memo_job: str,
    memo_updated_at: str | None = None,
) -> list[str]:
    """Write provenance beside the memo and return git paths that should be committed."""
    md_path = ticker_dir / "research.md"
    memo_text = md_path.read_text(encoding="utf-8") if md_path.is_file() else ""
    if memo_updated_at is None:
        meta = (
            read_json(ticker_dir / "research.json")
            if (ticker_dir / "research.json").is_file()
            else {}
        )
        memo_updated_at = str(meta.get("updated_at") or "") or None
    record = build_generation_record(
        repo_root=repo_root,
        sources_dir=sources_dir,
        memo_markdown=memo_text,
        memo_job=memo_job,
        memo_updated_at=memo_updated_at,
    )
    write_json(provenance_path(ticker_dir), record, compact=False)
    _, gaps = reproducible_at_commit(repo_root, ticker_dir, record)
    record["reproducible"] = not gaps
    record["gap_count"] = len(gaps)
    write_json(provenance_path(ticker_dir), record, compact=False)
    return commit_paths_for_publish(repo_root, ticker_dir, record)


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            payload = json.loads(line)
        except ValueError:
            continue
        if isinstance(payload, dict):
            rows.append(payload)
    return rows


def _research_dir_for_log_row(repo_root: Path, row: dict[str, Any]) -> Path | None:
    market = str(row.get("market") or "")
    ticker = str(row.get("ticker") or "").strip().upper()
    if not ticker:
        return None
    for item in row.get("inputs") or []:
        if not isinstance(item, dict):
            continue
        rel = str(item.get("path") or "")
        if rel.endswith("/research.json") and ticker in rel:
            return repo_root / rel[: -len("/research.json")]
    if market == "ftse350":
        return repo_root / "docs/data/research" / ticker
    if market:
        return repo_root / "docs/data/library/markets" / market / "screen/research" / ticker
    return None


def _latest_memo_jobs(repo_root: Path) -> dict[tuple[str, str], str]:
    """Map (market, ticker) -> memo_job for memos requested via strategy-book logs."""
    out: dict[tuple[str, str], str] = {}
    for job, rel in _STRATEGY_MEMO_LOGS:
        for row in _read_jsonl(repo_root / rel):
            if row.get("action") not in ("requested", "dry_run"):
                continue
            market = str(row.get("market") or "")
            ticker = str(row.get("ticker") or "").strip().upper()
            if market and ticker:
                out[(market, ticker)] = job
    return out


def _committed_sources_tree(repo_root: Path, commit: str, sources_dir: Path) -> Path | None:
    """Extract ``sources/`` at ``commit`` once; None when missing."""
    from value_investor.memo_model_comparison import restore_sources

    if not commit:
        return None
    tmp = Path(tempfile.mkdtemp(prefix="memo-cite-audit-"))
    restored = restore_sources(repo_root, commit, sources_dir, tmp / "sources")
    if restored is None or not (tmp / "sources").is_dir():
        return None
    return tmp / "sources"


def audit_ticker_memo(
    *,
    repo_root: Path,
    ticker_dir: Path,
    market: str,
    ticker: str,
    memo_job: str,
    data_commit: str | None = None,
) -> tuple[int, list[CitedGap]]:
    """Audit one committed memo. Returns (cited_count, gaps)."""
    md_path = ticker_dir / "research.md"
    if not md_path.is_file():
        return 0, []
    sources_dir = ticker_dir / "sources"
    prov_file = provenance_path(ticker_dir)
    meta = (
        read_json(ticker_dir / "research.json") if (ticker_dir / "research.json").is_file() else {}
    )
    as_of = _memo_as_of(str(meta.get("updated_at") or ""))
    cited_rows = cited_evidence_rows(
        md_path.read_text(encoding="utf-8"), sources_dir=sources_dir, as_of=as_of
    )
    cited_count = len(cited_rows)
    gaps: list[CitedGap] = []
    if not cited_rows and not prov_file.is_file():
        return 0, gaps

    commit = ""
    if prov_file.is_file():
        record = read_json(prov_file)
        commit = str(record.get("git_commit") or data_commit or "")
    elif data_commit:
        commit = git_log_commit(repo_root, data_commit) or data_commit

    rel_root = _repo_rel(repo_root, sources_dir) or ""
    committed_tree = _committed_sources_tree(repo_root, commit, sources_dir) if commit else None

    from value_investor.memo_model_comparison import _resolve

    file_rows = []
    if prov_file.is_file():
        record = read_json(prov_file)
        for item in record.get("cited_files") or []:
            if isinstance(item, dict):
                file_rows.append(item)
    else:
        for row in cited_rows:
            cited = str(row.get("path") or "")
            if not row.get("resolves"):
                gaps.append(CitedGap(ticker, market, memo_job, cited, "unresolved_path"))
                continue
            resolved = _resolve(sources_dir, cited)
            if resolved is None:
                gaps.append(CitedGap(ticker, market, memo_job, cited, "unresolved_path"))
                continue
            file_rows.append(
                {
                    "cited_path": cited,
                    "rel": resolved.relative_to(sources_dir.resolve()).as_posix(),
                    "sha256": _sha256_file(resolved),
                }
            )

    for item in file_rows:
        rel = str(item.get("rel") or "").strip()
        digest = str(item.get("sha256") or "").strip()
        cited = str(item.get("cited_path") or rel)
        git_path = f"{rel_root}/{rel}" if rel_root else rel
        if not rel or not digest:
            gaps.append(
                CitedGap(ticker, market, memo_job, cited, "provenance_unresolved", git_path)
            )
            continue
        at_commit = committed_tree / rel if committed_tree is not None else None
        if at_commit is None or not at_commit.is_file():
            gaps.append(CitedGap(ticker, market, memo_job, cited, "missing_at_commit", git_path))
        elif _sha256_file(at_commit) != digest:
            gaps.append(CitedGap(ticker, market, memo_job, cited, "hash_mismatch", git_path))
    return cited_count, gaps


def _audit_log_row_inputs(
    repo_root: Path,
    row: dict[str, Any],
    *,
    market: str,
    ticker: str,
    memo_job: str,
) -> list[CitedGap]:
    """Decision-time source paths hashed in the memo log vs git at the run commit."""
    data_commit = str(row.get("data_commit") or "")
    commit = git_log_commit(repo_root, data_commit) or data_commit if data_commit else ""
    gaps: list[CitedGap] = []
    for item in row.get("inputs") or []:
        if not isinstance(item, dict):
            continue
        rel = str(item.get("path") or "")
        digest = str(item.get("sha256") or "").strip()
        if "/sources/" not in rel or not digest:
            continue
        blob = git_blob_at(repo_root, commit, rel) if commit else None
        if blob is None:
            gaps.append(CitedGap(ticker, market, memo_job, rel, "missing_at_commit", rel))
        elif _sha256_bytes(blob) != digest:
            gaps.append(CitedGap(ticker, market, memo_job, rel, "hash_mismatch", rel))
    return gaps


def audit_strategy_book_memos(repo_root: Path | None = None) -> AuditReport:
    repo_root = Path(repo_root or Path.cwd()).resolve()
    jobs = _latest_memo_jobs(repo_root)
    report = AuditReport()
    seen: set[tuple[str, str]] = set()
    log_paths = (
        "docs/data/strategy_book_memo_log.jsonl",
        "docs/data/strategy_book_memo_ranking_shadow_memos.jsonl",
    )
    for rel in log_paths:
        for row in _read_jsonl(repo_root / rel):
            if str(row.get("action") or "") not in ("requested", "written"):
                continue
            market = str(row.get("market") or "")
            ticker = str(row.get("ticker") or "").strip().upper()
            key = (market, ticker)
            if not ticker or key in seen:
                continue
            seen.add(key)
            ticker_dir = _research_dir_for_log_row(repo_root, row)
            if ticker_dir is None or not ticker_dir.is_dir():
                continue
            job = jobs.get(key, "strategy_book_memo_job")
            data_commit = str(row.get("data_commit") or "") or None
            input_gaps = _audit_log_row_inputs(
                repo_root, row, market=market, ticker=ticker, memo_job=job
            )
            cited, text_gaps = audit_ticker_memo(
                repo_root=repo_root,
                ticker_dir=ticker_dir,
                market=market,
                ticker=ticker,
                memo_job=job,
                data_commit=data_commit,
            )
            report.memos_scanned += 1
            report.cited_total += cited + sum(
                1
                for item in row.get("inputs") or []
                if isinstance(item, dict) and "/sources/" in str(item.get("path") or "")
            )
            for gap in [*input_gaps, *text_gaps]:
                report.gaps.append(gap)
                report.by_job[gap.memo_job] += 1
    return report


def check_findings(*, repo_root: Path | None = None) -> list[dict[str, Any]]:
    report = audit_strategy_book_memos(repo_root=repo_root)
    if not report.memos_scanned:
        return []
    if not report.gaps:
        return [
            {
                "severity": "info",
                "category": "research",
                "title": TITLE_OK,
                "summary": (
                    f"Scanned {report.memos_scanned} strategy-book memos "
                    f"({report.cited_total} cited evidence lines); all reproducible from git."
                ),
                "auto_fixable": False,
            }
        ]
    top = report.gaps[:8]
    examples = ", ".join(f"{g.ticker} ({g.reason})" for g in top)
    by_job = ", ".join(f"{k}={v}" for k, v in sorted(report.by_job.items()))
    return [
        {
            "severity": "warn",
            "category": "research",
            "title": TITLE_GAPS,
            "summary": (
                f"{len(report.gaps)} cited source gap(s) across {report.memos_scanned} memos "
                f"({report.cited_total} cites). By job: {by_job}. Examples: {examples}."
            ),
            "auto_fixable": False,
        }
    ]


def check_memo_cited_sources(*, repo_root: Path | None = None) -> list[dict[str, Any]]:
    return check_findings(repo_root=repo_root)
