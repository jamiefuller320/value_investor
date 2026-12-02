"""L701: grok-4.7 comparison on the frozen 12 names, grok-4.6 runs left in place."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from value_investor import memo_grok47_comparison as g47
from value_investor import memo_model_comparison as mmc
from value_investor.agent_model_policy import (
    GROK_47_CACHE_READ_PER_M,
    GROK_47_INPUT_PER_M,
    GROK_47_OUTPUT_PER_M,
    MODEL_API_RATES,
    grok_47_rate_multiplier,
    grok_47_usd,
)
from value_investor.ops_monitor import check_memo_model_comparison

NOW = datetime(2026, 12, 1, 6, 36, tzinfo=UTC)


@pytest.fixture
def source_root(tmp_path: Path) -> Path:
    """A repo root holding only the frozen source manifest, so declaring never sees the
    committed grok-4.7 store (its generation output makes the rule-v2 amend refuse)."""
    root = tmp_path / "declare_root"
    target = root / g47.SOURCE_MANIFEST
    target.parent.mkdir(parents=True)
    target.write_bytes(Path(g47.SOURCE_MANIFEST).read_bytes())
    return root


def test_owner_rate_card() -> None:
    assert MODEL_API_RATES["grok-4.7"] == (GROK_47_INPUT_PER_M, GROK_47_OUTPUT_PER_M)
    assert (GROK_47_INPUT_PER_M, GROK_47_CACHE_READ_PER_M, GROK_47_OUTPUT_PER_M) == (2.0, 0.5, 6.0)
    assert grok_47_rate_multiplier() == 1
    assert grok_47_rate_multiplier(fast=True) == 2
    assert grok_47_rate_multiplier(context_tokens=500_000) == 2
    assert grok_47_rate_multiplier(context_tokens=499_999) == 1
    assert grok_47_rate_multiplier(fast=True, context_tokens=500_000) == 3
    assert (
        grok_47_usd(input_tokens=1_000_000, cache_read_tokens=1_000_000, output_tokens=1_000_000)
        == 8.5
    )
    assert grok_47_usd(input_tokens=1_000_000, fast=True) == 4.0
    assert grok_47_usd(input_tokens=1_000_000, fast=True, context_tokens=500_000) == 6.0


def test_declare_copies_frozen_names_and_leaves_grok_46(tmp_path: Path, source_root: Path) -> None:
    manifest = g47.declare_manifest(source_root, NOW)
    assert manifest["comparison_id"] == g47.COMPARISON_ID
    assert manifest["decision_rule_version"] == "v2"
    assert manifest["models"] == {"incumbent": "composer-2.5", "challenger": "grok-4.7"}
    assert manifest["declaration"]["before_any_results"] is True
    assert manifest["influences_live"] is False
    assert len(manifest["names"]) == 12
    source = json.loads(Path("docs/data/memo_model_comparison/manifest.json").read_text())
    assert [row["slug"] for row in manifest["names"]] == [row["slug"] for row in source["names"]]
    assert source["models"]["challenger"] == "grok-4.6"
    assert manifest["budget"]["estimated_total_usd"] == 17.28
    assert manifest["budget"]["estimated_total_usd"] <= manifest["budget"]["cap_usd"] == 22.0
    assert manifest["budget"]["judge_estimated_total_usd"] == 22.56
    assert manifest["budget"]["rate_card"]["cache_read_per_m_usd"] == 0.5
    assert manifest["budget"]["rate_card"]["priced_as"].startswith("base")
    mmc.check_judge_model(manifest["judge"]["model"], manifest["models"])
    assert not (tmp_path / "manifest.json").exists()


def test_committed_manifest_matches_declaration(source_root: Path) -> None:
    committed = json.loads(Path("docs/data/memo_model_comparison_grok47/manifest.json").read_text())
    fresh = g47.declare_manifest(source_root, datetime.fromisoformat(committed["generated_at"]))
    assert committed == fresh


def test_declare_refuses_once_generation_output_exists(source_root: Path) -> None:
    (g47.store_dir(source_root) / "memos").mkdir(parents=True)
    with pytest.raises(ValueError, match="cannot amend"):
        g47.declare_manifest(source_root, NOW)


def test_missing_store_adds_no_finding(tmp_path: Path) -> None:
    assert g47.findings(tmp_path, NOW) == []


def test_awaiting_generation_is_prefixed(tmp_path: Path, source_root: Path) -> None:
    manifest = g47.declare_manifest(source_root, NOW)
    store = g47.store_dir(tmp_path)
    store.mkdir(parents=True)
    (store / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    rows = g47.findings(tmp_path, NOW)
    assert rows[0]["title"] == "Grok-4.7 memo model comparison awaiting generation"
    assert rows[0]["auto_fixable"] is False
    titles = [row.title for row in check_memo_model_comparison(repo_root=tmp_path, now=NOW)]
    assert "Grok-4.7 memo model comparison awaiting generation" in titles


def test_generation_writes_only_the_grok47_store(
    tmp_path: Path, source_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = g47.declare_manifest(source_root, NOW)
    manifest["names"] = manifest["names"][:1]
    root = tmp_path / "repo"
    store = g47.store_dir(root)
    store.mkdir(parents=True)
    (store / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    calls: list[str] = []

    def runner(**kw: object) -> SimpleNamespace:
        calls.append(str(kw["model"]))
        capture = kw["capture"]
        assert isinstance(capture, dict)
        capture.update({"raw_text": "memo", "prompt": "prompt", "usage": {"charged_cents": 10}})
        return SimpleNamespace(
            research_verdict="accumulate",
            research_risk_level="medium",
            research_confidence=0.7,
            research_rationale="cited",
            risk_tags=[],
        )

    sources = tmp_path / "sources"
    sources.mkdir()
    (sources / "note.txt").write_text("body", encoding="utf-8")
    monkeypatch.setattr(mmc, "_sources_for", lambda _entry, _root: sources)
    monkeypatch.setattr(
        mmc, "_report_for", lambda entry, _root: SimpleNamespace(ticker=entry["ticker"])
    )
    status = g47.run_generation(
        root,
        now=NOW,
        api_key="k",
        runner=runner,
        list_models=lambda: ["composer-2.5", "grok-4.7", "gpt-5.6-luna"],
        budget_status=lambda: {"remaining_weekly_ops_usd": 100.0},
        record_spend=lambda _amount: None,
    )
    assert status["state"] == mmc.STATE_GENERATED
    assert set(calls) == {"composer-2.5", "grok-4.7"}
    assert "grok-4.6" not in calls
    assert (store / "memos").is_dir()
    assert not (root / "docs" / "data" / "memo_model_comparison").exists()
    assert not (root / "docs" / "data" / "memo_model_comparison_shadow").exists()
