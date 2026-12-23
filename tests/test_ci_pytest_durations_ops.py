"""Ops checks for CI pytest duration store."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from value_investor.ci_pytest_durations_ops import (
    CI_PYTEST_DURATIONS_STALE_TITLE,
    assess_ci_pytest_durations,
)
from value_investor.ops_monitor import check_ci_pytest_durations


def test_assess_flags_missing_store(tmp_path: Path) -> None:
    issues = assess_ci_pytest_durations(repo_root=tmp_path)
    assert len(issues) == 1
    assert issues[0].title == CI_PYTEST_DURATIONS_STALE_TITLE


def test_assess_flags_stale_generated_at(tmp_path: Path) -> None:
    store = tmp_path / "tests" / "ci_pytest_durations.json"
    store.parent.mkdir(parents=True)
    old = (datetime.now(UTC) - timedelta(days=30)).replace(microsecond=0).isoformat()
    store.write_text(
        json.dumps(
            {
                "generated_at": old,
                "fallback_seconds": 1.0,
                "durations": {"tests/test_foo.py": 1.0},
            }
        ),
        encoding="utf-8",
    )
    issues = assess_ci_pytest_durations(repo_root=tmp_path, path=store)
    assert any(i.title == CI_PYTEST_DURATIONS_STALE_TITLE for i in issues)


def test_check_ci_pytest_durations_ops_finding_shape(tmp_path: Path) -> None:
    findings = check_ci_pytest_durations(repo_root=tmp_path)
    assert findings
    assert findings[0].category == "ops"
    assert findings[0].auto_fixable is False
