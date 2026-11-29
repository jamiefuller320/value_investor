"""Owner freezes of observe instruments: history kept, no new marks."""

from __future__ import annotations

import json
from pathlib import Path

from value_investor.cue_consumer_mft import (
    FROZEN_TITLE as MFT_FROZEN_TITLE,
)
from value_investor.cue_consumer_mft import (
    ops_findings_from_cue_consumer_mft,
    refresh_cue_consumer_mft,
)
from value_investor.observe_freeze import FREEZES_FILENAME, instrument_freeze, load_freezes
from value_investor.parallel_timing_lenses import (
    FROZEN_TITLE as LENSES_FROZEN_TITLE,
)
from value_investor.parallel_timing_lenses import (
    ops_findings_from_parallel_timing_lenses,
    refresh_parallel_timing_lenses,
)


def _write_freezes(root: Path, *ids: str) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / FREEZES_FILENAME).write_text(
        json.dumps(
            {
                "schema_version": 1,
                "freezes": {
                    i: {"frozen_at": "2026-11-29", "reason": "Owner test freeze."} for i in ids
                },
            }
        ),
        encoding="utf-8",
    )


def test_missing_or_blank_record_freezes_nothing(tmp_path: Path):
    assert load_freezes(tmp_path) == {}
    (tmp_path / FREEZES_FILENAME).write_text(
        json.dumps({"freezes": {"cue_consumer_mft": {"frozen_at": ""}}}), encoding="utf-8"
    )
    assert instrument_freeze("cue_consumer_mft", data_dir=tmp_path) is None


def test_committed_record_freezes_super_book_and_l652():
    freezes = load_freezes(Path("docs/data"))
    assert set(freezes) == {"cue_consumer_mft", "parallel_timing_lenses"}
    assert all(row["frozen_at"] == "2026-11-29" for row in freezes.values())


def test_frozen_super_book_keeps_prior_store(tmp_path: Path):
    _write_freezes(tmp_path, "cue_consumer_mft")
    store = tmp_path / "cue_consumer_mft_observe.json"
    prior = {"lab_id": "cue_consumer_mft", "open_lab_episodes": 50, "closed_lab_episodes": 163}
    store.write_text(json.dumps(prior), encoding="utf-8")

    payload = refresh_cue_consumer_mft(
        output_dir=tmp_path,
        store_path=store,
        registration_path=tmp_path / "reg.json",
        start_gate_path=tmp_path / "gate.json",
        queue_path=tmp_path / "queue.json",
        labels_path=tmp_path / "labels.json",
    )

    assert payload["pipeline_status"] == "frozen"
    assert payload["open_lab_episodes"] == 50
    assert payload["closed_lab_episodes"] == 163
    assert payload["frozen"]["frozen_at"] == "2026-11-29"
    assert json.loads(store.read_text(encoding="utf-8"))["frozen"]["instrument_id"] == (
        "cue_consumer_mft"
    )
    assert not (tmp_path / "reg.json").exists()
    assert not (tmp_path / "gate.json").exists()
    findings = ops_findings_from_cue_consumer_mft(payload)
    assert [f["title"] for f in findings] == [MFT_FROZEN_TITLE]
    assert findings[0]["auto_fixable"] is False


def test_frozen_lenses_keep_prior_store(tmp_path: Path):
    _write_freezes(tmp_path, "parallel_timing_lenses")
    prior = {"instrument_id": "parallel_timing_lenses", "summary": {"candidate_count": 39}}
    (tmp_path / "parallel_timing_lenses.json").write_text(json.dumps(prior), encoding="utf-8")

    payload = refresh_parallel_timing_lenses(data_dir=tmp_path)

    assert payload["pipeline_status"] == "frozen"
    assert payload["summary"] == {"candidate_count": 39}
    findings = ops_findings_from_parallel_timing_lenses(payload)
    assert [f["title"] for f in findings] == [LENSES_FROZEN_TITLE]


def test_unfrozen_lenses_still_refresh(tmp_path: Path):
    _write_freezes(tmp_path, "cue_consumer_mft")
    payload = refresh_parallel_timing_lenses(data_dir=tmp_path, persist=False)
    assert payload.get("pipeline_status") != "frozen"
    assert "frozen" not in payload
