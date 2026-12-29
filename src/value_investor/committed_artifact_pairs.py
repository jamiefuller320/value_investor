"""Committed artifact pair checks (observe↔post_sale, ops_status lanes).

Pre-push: scoped to paths in the artifact commit (fail-closed on real mismatch only).
Ops-monitor: full assessment on committed main tree.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from value_investor.committed_data_invariants import InvariantIssue, InvariantReport
from value_investor.ops_finding_lanes import check_ops_status_findings_have_lane
from value_investor.storage import read_json
from value_investor.strategy_book_post_sale_notes import (
    build_strategy_book_post_sale_notes,
)
from value_investor.strategy_book_rules import COLUMN_PRIMARY

COMMITTED_ARTIFACT_PAIR_DRIFT_OPS_TITLE = "Committed artifact pair drift"

OBSERVE_PATH = "docs/data/strategy_book_observe.json"
POST_SALE_NOTES_PATH = "docs/data/strategy_book_post_sale_notes.json"
OPS_STATUS_PATH = "docs/data/ops_status.json"

# Same settling window as tests/test_strategy_book_post_sale_notes.py
POST_SALE_NOTES_LAG_DAYS = 4


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _settling_closes(observe: dict[str, Any], since: str) -> set[str]:
    return {
        str(row.get("episode_id") or "")
        for row in observe.get("episodes") or []
        if isinstance(row, dict)
        and row.get("column") == COLUMN_PRIMARY
        and row.get("status") == "closed"
        and str(row.get("exit_session") or "") >= since
    }


def _comparable_post_sale_notes(notes: dict[str, Any], drop: set[str]) -> dict[str, Any]:
    out = {
        key: value
        for key, value in notes.items()
        if key not in {"generated_at", "scoring_date", "observe_generated_at", "counts"}
    }
    out["notes"] = [row for row in notes.get("notes") or [] if row.get("episode_id") not in drop]
    return out


def assess_observe_post_sale_notes_pair(
    *,
    data_dir: Path,
    now: datetime | None = None,
) -> list[InvariantIssue]:
    """Match committed notes to observe store (same rules as nightly pytest)."""
    observe_path = data_dir / "strategy_book_observe.json"
    notes_path = data_dir / "strategy_book_post_sale_notes.json"
    if not observe_path.is_file():
        return []
    if not notes_path.is_file():
        return [
            InvariantIssue(
                check="observe_post_sale",
                detail="strategy_book_observe.json present without strategy_book_post_sale_notes.json",
            )
        ]
    try:
        observe = read_json(observe_path)
        committed = read_json(notes_path)
    except (OSError, ValueError, TypeError) as exc:
        return [
            InvariantIssue(
                check="observe_post_sale",
                detail=f"cannot read observe/post_sale pair ({exc})",
            )
        ]
    if not isinstance(observe, dict) or not isinstance(committed, dict):
        return [
            InvariantIssue(
                check="observe_post_sale",
                detail="observe or post_sale notes root is not a JSON object",
            )
        ]

    notes_scored = str(committed.get("scoring_date") or "")
    observe_scored = str(observe.get("scoring_date") or "")
    if notes_scored and observe_scored and notes_scored > observe_scored:
        return [
            InvariantIssue(
                check="observe_post_sale",
                detail=(
                    f"post-sale notes scoring_date {notes_scored} is ahead of "
                    f"observe scoring_date {observe_scored}"
                ),
            )
        ]

    counts = committed.get("counts")
    if isinstance(counts, dict):
        note_rows = committed.get("notes") or []
        if counts.get("notes") != counts.get("primary_closed"):
            return [
                InvariantIssue(
                    check="observe_post_sale",
                    detail="post_sale counts.notes != counts.primary_closed",
                )
            ]
        if counts.get("notes") != len(note_rows):
            return [
                InvariantIssue(
                    check="observe_post_sale",
                    detail="post_sale counts.notes does not match notes array length",
                )
            ]

    moment = now or _utcnow()
    expected = build_strategy_book_post_sale_notes(observe, now=moment, observe_status="ok")
    settling: set[str] = set()
    if committed.get("observe_generated_at") != observe.get("generated_at"):
        if not notes_scored or not observe_scored:
            return [
                InvariantIssue(
                    check="observe_post_sale",
                    detail="observe_generated_at mismatch with missing scoring_date",
                )
            ]
        lag = date.fromisoformat(observe_scored) - date.fromisoformat(notes_scored)
        if lag > timedelta(days=POST_SALE_NOTES_LAG_DAYS):
            return [
                InvariantIssue(
                    check="observe_post_sale",
                    detail=(
                        f"post-sale notes ({notes_scored}) trail observe ({observe_scored}) "
                        f"by more than {POST_SALE_NOTES_LAG_DAYS} days"
                    ),
                )
            ]
        since = (
            date.fromisoformat(notes_scored) - timedelta(days=POST_SALE_NOTES_LAG_DAYS)
        ).isoformat()
        settling = _settling_closes(observe, since)
    else:
        if committed.get("counts") != expected.get("counts"):
            return [
                InvariantIssue(
                    check="observe_post_sale",
                    detail="post_sale counts differ from observe-derived expectation",
                )
            ]

    if _comparable_post_sale_notes(committed, settling) != _comparable_post_sale_notes(
        expected, settling
    ):
        return [
            InvariantIssue(
                check="observe_post_sale",
                detail="post_sale notes content does not match observe store",
            )
        ]
    return []


def assess_ops_status_lanes_pair(*, data_dir: Path) -> list[InvariantIssue]:
    path = data_dir / "ops_status.json"
    if not path.is_file():
        return []
    errors = check_ops_status_findings_have_lane(path)
    return [InvariantIssue(check="ops_status_lanes", detail=row) for row in errors]


@dataclass(frozen=True)
class _PairSpec:
    pair_id: str
    paths: frozenset[str]
    assess: Callable[..., list[InvariantIssue]]


def _pair_specs() -> tuple[_PairSpec, ...]:
    return (
        _PairSpec(
            pair_id="observe_post_sale",
            paths=frozenset({OBSERVE_PATH, POST_SALE_NOTES_PATH}),
            assess=lambda *, data_dir, **_kw: assess_observe_post_sale_notes_pair(
                data_dir=data_dir
            ),
        ),
        _PairSpec(
            pair_id="ops_status_lanes",
            paths=frozenset({OPS_STATUS_PATH}),
            assess=lambda *, data_dir, **_kw: assess_ops_status_lanes_pair(data_dir=data_dir),
        ),
    )


def _normalize_touch_paths(touch_paths: set[str] | None, *, repo_root: Path) -> set[str] | None:
    if touch_paths is None:
        return None
    root = repo_root.resolve()
    out: set[str] = set()
    for raw in touch_paths:
        text = str(raw or "").strip().replace("\\", "/")
        if not text:
            continue
        path = Path(text)
        if path.is_absolute():
            try:
                text = path.resolve().relative_to(root).as_posix()
            except ValueError:
                out.add(text)
                continue
        out.add(text)
    return out


def assess_committed_artifact_pairs(
    *,
    repo_root: Path | None = None,
    data_dir: Path | None = None,
    touch_paths: set[str] | None = None,
    now: datetime | None = None,
) -> InvariantReport:
    """Run pair checks. When ``touch_paths`` is set, only pairs touching those paths."""
    root = Path(repo_root or Path.cwd())
    data = Path(data_dir or root / "docs" / "data")
    normalized = _normalize_touch_paths(touch_paths, repo_root=root)
    issues: list[InvariantIssue] = []

    for spec in _pair_specs():
        if normalized is not None and not (spec.paths & normalized):
            continue
        if spec.pair_id == "ops_status_lanes" and not (root / OPS_STATUS_PATH).is_file():
            continue
        issues.extend(spec.assess(data_dir=data, now=now))

    return InvariantReport(ok=not issues, issues=tuple(issues))


def issues_for_touch_paths(
    *,
    repo_root: Path,
    touch_paths: Iterable[str],
) -> list[InvariantIssue]:
    report = assess_committed_artifact_pairs(
        repo_root=repo_root,
        touch_paths=set(touch_paths),
    )
    return list(report.issues)
