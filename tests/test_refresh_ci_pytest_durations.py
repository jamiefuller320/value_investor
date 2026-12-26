"""Unit tests for scripts/refresh_ci_pytest_durations.py."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]
_SCRIPT = _REPO / "scripts" / "refresh_ci_pytest_durations.py"


def _run_refresh(log_text: str, out: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(_SCRIPT), "-", "--out", str(out), *extra],
        input=log_text,
        text=True,
        capture_output=True,
        check=False,
    )


def test_refresh_replaces_store_by_default(tmp_path: Path) -> None:
    out = tmp_path / "ci_pytest_durations.json"
    out.write_text(
        json.dumps(
            {
                "durations": {"tests/old_only.py": 99.0},
                "fallback_seconds": 50.0,
            }
        ),
        encoding="utf-8",
    )
    log = "  2.5s call tests/new_only.py::test_x\n"
    proc = _run_refresh(log, out)
    assert proc.returncode == 0
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["durations"] == {"tests/new_only.py": 2.5}
    assert "tests/old_only.py" not in data["durations"]


def test_merge_existing_keeps_modules_missing_from_log(tmp_path: Path) -> None:
    out = tmp_path / "ci_pytest_durations.json"
    out.write_text(
        json.dumps(
            {
                "durations": {
                    "tests/shard_three_only.py": 40.0,
                    "tests/updated.py": 1.0,
                },
                "fallback_seconds": 20.0,
            }
        ),
        encoding="utf-8",
    )
    log = "  3.0s call tests/updated.py::test_a\n"
    proc = _run_refresh(log, out, "--merge-existing")
    assert proc.returncode == 0
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["durations"]["tests/shard_three_only.py"] == 40.0
    assert data["durations"]["tests/updated.py"] == 3.0
