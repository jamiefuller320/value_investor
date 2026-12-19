"""Frozen observe instruments skip refresh at ops-monitor check level."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

from value_investor.cue_consumer_mft import FROZEN_TITLE
from value_investor.ops_monitor import _guarded_check_observe_freeze


def test_guards_frozen_instrument_without_running_check(monkeypatch):
    check = MagicMock(return_value=[MagicMock()])
    monkeypatch.setattr(
        "value_investor.observe_freeze.instrument_frozen",
        lambda *_a, **_k: True,
    )
    monkeypatch.setattr(
        "value_investor.observe_freeze.instrument_freeze",
        lambda *_a, **_k: {"frozen_at": "2026-11-29", "label": "Cue-consumer lab"},
    )
    findings = _guarded_check_observe_freeze("cue_consumer_mft", check)
    check.assert_not_called()
    assert len(findings) == 1
    assert findings[0].title == FROZEN_TITLE
    assert findings[0].severity == "info"


def test_unfrozen_runs_check(monkeypatch):
    called = {"n": 0}

    def check():
        called["n"] += 1
        return []

    monkeypatch.setattr(
        "value_investor.observe_freeze.instrument_frozen",
        lambda *_a, **_k: False,
    )
    _guarded_check_observe_freeze("cue_consumer_mft", check)
    assert called["n"] == 1


def test_refresh_leaves_store_bytes_when_frozen(tmp_path: Path):
    from value_investor.observe_freeze import FREEZES_FILENAME
    from value_investor.parallel_timing_lenses import refresh_parallel_timing_lenses

    (tmp_path / FREEZES_FILENAME).write_text(
        json.dumps(
            {
                "freezes": {
                    "parallel_timing_lenses": {
                        "frozen_at": "2026-11-29",
                        "label": "L652",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    path = tmp_path / "parallel_timing_lenses.json"
    raw = json.dumps({"instrument_id": "parallel_timing_lenses", "n": 1})
    path.write_text(raw, encoding="utf-8")
    refresh_parallel_timing_lenses(data_dir=tmp_path, store_path=path, persist=True)
    assert path.read_text(encoding="utf-8") == raw
