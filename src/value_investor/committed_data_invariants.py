"""Invariants over committed ``docs/data`` consumed by the dashboard and screen."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from value_investor.research.ingest import (
    _committed_verdict_map,
    _normalized_research_verdict,
    _research_ticker_key,
    research_publish_triangle_metrics,
)
from value_investor.research.verdict import VERDICT_LABELS, coerce_research_verdict

COMMITTED_DATA_INVARIANTS_OPS_TITLE = "Committed dashboard data invariants failed"

MIN_FTSE350_COMPUTABLE_POUND_CAPS = 225

_VERDICT_RANK: dict[str, int] = {
    "pass": 0,
    "caution": 1,
    "neutral": 2,
    "accumulate": 3,
}

_LOW_MEMO_VERDICTS = frozenset({"neutral", "caution", "pass"})


@dataclass(frozen=True)
class InvariantIssue:
    check: str
    detail: str


@dataclass(frozen=True)
class InvariantReport:
    ok: bool
    issues: tuple[InvariantIssue, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "issues": [{"check": row.check, "detail": row.detail} for row in self.issues],
        }


def _canonical_verdict(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    coerced = coerce_research_verdict(text)
    if coerced is not None:
        return coerced
    lowered = text.lower()
    if lowered in VERDICT_LABELS:
        return lowered
    return lowered


def _published_inflates_memo(*, committed: str, published: str) -> bool:
    canon_c = _canonical_verdict(committed)
    canon_p = _canonical_verdict(published)
    if canon_c not in _LOW_MEMO_VERDICTS or not canon_p:
        return False
    rank_c = _VERDICT_RANK.get(canon_c)
    rank_p = _VERDICT_RANK.get(canon_p)
    if rank_c is None or rank_p is None:
        return canon_p == "accumulate"
    return rank_p > rank_c


def _published_deflates_memo(*, committed: str, published: str) -> bool:
    canon_c = _canonical_verdict(committed)
    canon_p = _canonical_verdict(published)
    if not canon_c or not canon_p:
        return False
    rank_c = _VERDICT_RANK.get(canon_c)
    rank_p = _VERDICT_RANK.get(canon_p)
    if rank_c is None or rank_p is None:
        return False
    return rank_p < rank_c


def find_published_verdict_inflation(
    *,
    data_dir: Path,
    latest_path: Path | None = None,
    committed_root: Path | None = None,
) -> list[str]:
    """Tickers whose publish layer reads accumulate when the memo is lower."""
    from value_investor.storage import read_json

    data_dir = Path(data_dir)
    latest_path = Path(latest_path or data_dir / "latest.json")
    committed_root = Path(committed_root or data_dir / "research")
    committed = _committed_verdict_map(committed_root)
    if not committed:
        return []

    inflated: set[str] = set()
    index_by: dict[str, str] = {}
    report_by: dict[str, str] = {}

    if latest_path.is_file():
        payload = read_json(latest_path)
        if isinstance(payload, dict):
            for row in payload.get("research") or []:
                if isinstance(row, dict) and row.get("ticker"):
                    ticker = _research_ticker_key(row.get("ticker"))
                    index_by[ticker] = _normalized_research_verdict(row.get("research_verdict"))
            for row in payload.get("reports") or []:
                if isinstance(row, dict) and row.get("ticker"):
                    ticker = _research_ticker_key(row.get("ticker"))
                    report_by[ticker] = _normalized_research_verdict(row.get("research_verdict"))

    for ticker, memo_verdict in committed.items():
        if ticker in index_by and _published_inflates_memo(
            committed=memo_verdict, published=index_by[ticker]
        ):
            inflated.add(ticker)
        if ticker in report_by and _published_inflates_memo(
            committed=memo_verdict, published=report_by[ticker]
        ):
            inflated.add(ticker)
        snapshot_path = committed_root / ticker / "sources" / "screening_snapshot.json"
        if snapshot_path.is_file():
            snap = read_json(snapshot_path)
            if isinstance(snap, dict):
                snap_v = _normalized_research_verdict(snap.get("research_verdict"))
                if _published_inflates_memo(committed=memo_verdict, published=snap_v):
                    inflated.add(ticker)
    return sorted(inflated)


def find_published_verdict_deflation(
    *,
    data_dir: Path,
    latest_path: Path | None = None,
    committed_root: Path | None = None,
) -> list[str]:
    """Tickers whose publish layer reads below the committed memo verdict."""
    from value_investor.storage import read_json

    data_dir = Path(data_dir)
    latest_path = Path(latest_path or data_dir / "latest.json")
    committed_root = Path(committed_root or data_dir / "research")
    committed = _committed_verdict_map(committed_root)
    if not committed:
        return []

    deflated: set[str] = set()
    index_by: dict[str, str] = {}
    report_by: dict[str, str] = {}

    if latest_path.is_file():
        payload = read_json(latest_path)
        if isinstance(payload, dict):
            for row in payload.get("research") or []:
                if isinstance(row, dict) and row.get("ticker"):
                    ticker = _research_ticker_key(row.get("ticker"))
                    index_by[ticker] = _normalized_research_verdict(row.get("research_verdict"))
            for row in payload.get("reports") or []:
                if isinstance(row, dict) and row.get("ticker"):
                    ticker = _research_ticker_key(row.get("ticker"))
                    report_by[ticker] = _normalized_research_verdict(row.get("research_verdict"))

    for ticker, memo_verdict in committed.items():
        if ticker in index_by and _published_deflates_memo(
            committed=memo_verdict, published=index_by[ticker]
        ):
            deflated.add(ticker)
        if ticker in report_by and _published_deflates_memo(
            committed=memo_verdict, published=report_by[ticker]
        ):
            deflated.add(ticker)
        snapshot_path = committed_root / ticker / "sources" / "screening_snapshot.json"
        if snapshot_path.is_file():
            snap = read_json(snapshot_path)
            if isinstance(snap, dict):
                snap_v = _normalized_research_verdict(snap.get("research_verdict"))
                if _published_deflates_memo(committed=memo_verdict, published=snap_v):
                    deflated.add(ticker)
    return sorted(deflated)


def _check_publish_triangle(*, data_dir: Path) -> list[InvariantIssue]:
    metrics = research_publish_triangle_metrics(data_dir=data_dir)
    if metrics.get("cohesive") is True:
        return []
    parts: list[str] = []
    drift = list(metrics.get("index_report_verdict_drift") or [])
    if drift:
        parts.append(f"index↔reports drift ({len(drift)}): {', '.join(drift[:8])}")
    overlay = metrics.get("overlay") or {}
    report_drift = list(overlay.get("report_verdict_drift_in_universe") or [])
    if report_drift:
        parts.append(f"memo↔reports drift ({len(report_drift)}): {', '.join(report_drift[:8])}")
    index = metrics.get("index") or {}
    missing = list(index.get("committed_not_indexed") or [])
    if missing:
        parts.append(f"memos missing from research[] ({len(missing)}): {', '.join(missing[:8])}")
    unwired = list(overlay.get("committed_not_wired_in_universe") or [])
    if unwired:
        parts.append(
            f"in-universe memos not wired on reports[] ({len(unwired)}): {', '.join(unwired[:8])}"
        )
    if not parts:
        parts.append("research publish triangle not cohesive")
    return [InvariantIssue(check="research_publish_triangle", detail="; ".join(parts))]


def _check_verdict_inflation(*, data_dir: Path) -> list[InvariantIssue]:
    issues: list[InvariantIssue] = []
    inflated = find_published_verdict_inflation(data_dir=data_dir)
    if inflated:
        sample = ", ".join(inflated[:12])
        suffix = f" (+{len(inflated) - 12} more)" if len(inflated) > 12 else ""
        issues.append(
            InvariantIssue(
                check="verdict_inflation",
                detail=(
                    f"{len(inflated)} name(s) publish accumulate or higher while the memo "
                    f"is neutral, caution or pass: {sample}{suffix}"
                ),
            )
        )
    deflated = find_published_verdict_deflation(data_dir=data_dir)
    if deflated:
        sample = ", ".join(deflated[:12])
        suffix = f" (+{len(deflated) - 12} more)" if len(deflated) > 12 else ""
        issues.append(
            InvariantIssue(
                check="verdict_deflation",
                detail=(
                    f"{len(deflated)} name(s) publish below the committed memo verdict "
                    f"(stale downgrade on snapshot or overlay): {sample}{suffix}"
                ),
            )
        )
    return issues


def _check_ftse_pound_caps(*, repo_root: Path) -> list[InvariantIssue]:
    from value_investor.ftse_pound_cap import MACRO_SNAPSHOT, compute_ftse350_pound_caps

    if not (repo_root / MACRO_SNAPSHOT).is_file():
        return []

    rows = compute_ftse350_pound_caps(repo_root)
    if len(rows) != 350:
        return [
            InvariantIssue(
                check="ftse_pound_caps",
                detail=f"expected 350 constituent rows, got {len(rows)}",
            )
        ]
    computable = sum(1 for row in rows if row.cap_gbp is not None)
    if computable >= MIN_FTSE350_COMPUTABLE_POUND_CAPS:
        return []
    return [
        InvariantIssue(
            check="ftse_pound_caps",
            detail=(
                f"only {computable} of 350 FTSE caps computable "
                f"(floor {MIN_FTSE350_COMPUTABLE_POUND_CAPS})"
            ),
        )
    ]


def assess_committed_data_invariants(
    *,
    repo_root: Path | None = None,
    data_dir: Path | None = None,
    skip_pound_caps: bool = False,
) -> InvariantReport:
    root = Path(repo_root or Path.cwd())
    data = Path(data_dir or root / "docs" / "data")
    issues: list[InvariantIssue] = []
    issues.extend(_check_publish_triangle(data_dir=data))
    issues.extend(_check_verdict_inflation(data_dir=data))
    if not skip_pound_caps:
        issues.extend(_check_ftse_pound_caps(repo_root=root))
    return InvariantReport(ok=not issues, issues=tuple(issues))


def assert_publish_cohesion_gate(
    *,
    data_dir: Path | None = None,
    repo_root: Path | None = None,
) -> None:
    """Fail closed when publish would leak an inflated or drifting verdict."""
    root = Path(repo_root or Path.cwd())
    data = Path(data_dir or root / "docs" / "data")
    issues: list[InvariantIssue] = []
    issues.extend(_check_publish_triangle(data_dir=data))
    issues.extend(_check_verdict_inflation(data_dir=data))
    if issues:
        lines = [f"{row.check}: {row.detail}" for row in issues]
        raise ValueError("\n".join(lines))
