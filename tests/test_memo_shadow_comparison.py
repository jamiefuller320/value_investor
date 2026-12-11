"""L702: the blind memo judge on L703 shadow pairs, under thresholds declared up front."""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

import value_investor.memo_model_comparison as mmc
import value_investor.memo_shadow_comparison as msc
from value_investor.ops_monitor import check_memo_model_comparison
from value_investor.strategy_book_memo_model_shadow import (
    CHALLENGER_MODEL,
    INCUMBENT_MODEL,
    MEMO_LOG_NAME,
    _write_memo_text,
)

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
BODY = "Net debt was £410m. The Board recommends a final dividend of 12.3p per share."
SESSION = "2026-12-01"


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def _raw(model: str) -> str:
    return (
        "RESEARCH VERDICT\nVerdict: accumulate\nRisk: medium\nConfidence: 0.7\n"
        f"Rationale: {model} read the filing.\n\nEVIDENCE\n"
        '- [filings/bodies/annual.txt] "Net debt was £410m" — leverage modest\n'
    )


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "repo"
    for ticker in ("T0", "T1", "T2", "T3"):
        bodies = root / "docs" / "data" / "research" / ticker / "sources" / "filings" / "bodies"
        bodies.mkdir(parents=True)
        (bodies / "annual.txt").write_text(f"{BODY} {ticker}", encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "t")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "sources")
    monkeypatch.setattr(
        mmc,
        "_sources_for",
        lambda entry, r: Path(r) / "docs" / "data" / "research" / entry["ticker"] / "sources",
    )
    monkeypatch.setattr(msc, "TARGET_PAIRS", 2)
    return root


def _shadow_memo(root: Path, ticker: str, model: str, *, sha: str, commit: str | None) -> None:
    record = {
        "market": "sp500",
        "ticker": ticker,
        "session": SESSION,
        "model": model,
        "role": "incumbent" if model == INCUMBENT_MODEL else "challenger",
        "action": "requested",
        "finished_at": f"2026-12-01T2{int(ticker[1])}:00:00+00:00",
    }
    inputs: dict[str, Any] = {"sha256": sha, "files": 1, "filing_bodies": 1}
    if commit:
        inputs["git_commit"] = commit
    outcome = {
        "verdict": "accumulate",
        "rationale": "ok",
        "raw_text": _raw(model),
        "inputs": inputs,
    }
    record["memo_path"] = _write_memo_text(root, record, outcome)
    record["inputs"] = inputs
    log = root / "docs" / "data" / MEMO_LOG_NAME
    with log.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record) + "\n")


def _seed(root: Path) -> str:
    commit = _git(root, "rev-parse", "HEAD")
    digest = {
        t: mmc.snapshot_digest(root / "docs" / "data" / "research" / t / "sources")["sha256"]
        for t in ("T0", "T1", "T2", "T3")
    }
    for model in (INCUMBENT_MODEL, CHALLENGER_MODEL):
        _shadow_memo(root, "T0", model, sha=digest["T0"], commit=commit)
        _shadow_memo(root, "T2", model, sha=digest["T2"], commit=commit)
        _shadow_memo(root, "T3", model, sha=digest["T3"], commit=None)
    # T1: the two models read different sources, so it is never a pair.
    _shadow_memo(root, "T1", INCUMBENT_MODEL, sha=digest["T1"], commit=commit)
    _shadow_memo(root, "T1", CHALLENGER_MODEL, sha="other", commit=commit)
    store = msc.store_dir(root)
    store.mkdir(parents=True)
    (store / "manifest.json").write_text(json.dumps(msc.declare_manifest(NOW)), encoding="utf-8")
    return commit


def _judge(**kw: Any) -> str:
    kw["capture"].update({"prompt": kw["prompt"], "usage": {}})

    def block(score: int) -> dict[str, Any]:
        row = {
            "score": score,
            "reason": "Checked.",
            "quotes": [{"source": "filings/bodies/annual.txt", "quote": "Net debt was £410m"}],
        }
        return {key: dict(row) for key in mmc.RUBRIC}

    payload = {"scores": {"A": block(4), "B": block(3)}, "preferred": "A", "preference_reason": "x"}
    return json.dumps(payload)


def test_committed_manifest_keeps_the_scaled_rule() -> None:
    """The declared rule stays fixed after the nightly import records pairs.

    ``before_any_results`` is the historical declaration flag. Names fill as
    eligible shadow pairs are imported; the judge has not rewritten the rule.
    """
    manifest = json.loads((msc.STORE_REL / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["comparison_id"] == msc.COMPARISON_ID
    assert (
        manifest["decision_thresholds"]
        == msc.THRESHOLDS
        == {
            "min_complete_pairs": 20,
            "min_challenger_preferred": 16,
            "max_incumbent_preferred": 6,
            "calibration_min_sample": 6,
        }
    )
    assert manifest["declaration"]["before_any_results"] is True
    names = manifest["names"]
    assert isinstance(names, list)
    for entry in names:
        assert isinstance(entry, dict)
        assert entry["slug"]
        assert entry["ticker"]
        assert entry["market"]
        assert entry["session"]
    assert manifest["judge"]["cap_usd"] == msc.JUDGE_CAP_USD
    assert manifest["models"] == {"incumbent": INCUMBENT_MODEL, "challenger": CHALLENGER_MODEL}
    assert mmc.decision_thresholds(manifest)["min_complete_pairs"] == 20


def test_import_takes_only_pairs_that_rebuild_from_git(repo: Path) -> None:
    _seed(repo)
    assert [p["ticker"] for p in msc.eligible_pairs(repo)] == ["T0", "T2"]

    status = msc.run_import(repo, now=NOW)

    assert status["state"] == mmc.STATE_GENERATED
    store = msc.store_dir(repo)
    manifest = json.loads((store / "manifest.json").read_text(encoding="utf-8"))
    assert [e["ticker"] for e in manifest["names"]] == ["T0", "T2"]
    key = json.loads((store / "blind_key.json").read_text(encoding="utf-8"))
    for entry in manifest["names"]:
        slug = entry["slug"]
        labels = key["names"][slug]
        assert sorted(labels.values()) == sorted([INCUMBENT_MODEL, CHALLENGER_MODEL])
        for label, model in labels.items():
            memo = json.loads((store / "memos" / slug / f"{label}.json").read_text())
            assert memo["raw_text"] == _raw(model)
            assert memo["checks"]["quotes_found"] == 1
        assert status["pairs"][slug]["as_of"] == SESSION
    assert (store / "results.json").is_file()
    again = msc.run_import(repo, now=NOW)
    assert again["state"] == mmc.STATE_GENERATED


def test_judge_and_decide_use_the_declared_thresholds(repo: Path) -> None:
    _seed(repo)
    msc.run_import(repo, now=NOW)
    status = msc.run_judge(
        repo,
        now=NOW,
        api_key="k",
        runner=_judge,
        list_models=lambda: [INCUMBENT_MODEL, CHALLENGER_MODEL, mmc.JUDGE_MODEL],
        budget_status=lambda: {"remaining_weekly_ops_usd": 100.0},
        record_spend=lambda _amount: None,
    )
    assert status["state"] == mmc.JUDGE_STATE_DONE
    store = msc.store_dir(repo)
    assert status["spend"]["cap_usd"] == msc.JUDGE_CAP_USD
    calibration = json.loads((store / "calibration.json").read_text(encoding="utf-8"))
    assert calibration["min_sample"] == 6
    record = json.loads(next((store / "judgements").rglob("AB.json")).read_text())
    assert record["as_of"] == SESSION
    assert not (mmc.store_dir(repo) / "judge_status.json").exists()

    template = json.loads((store / "ratings_template.json").read_text(encoding="utf-8"))
    for row in template["names"].values():
        row["preferred"] = "A"
        for label in ("A", "B"):
            row[label] = {k: 3 for k in mmc.RUBRIC}
    (store / "ratings.json").write_text(json.dumps(template), encoding="utf-8")
    verdict = mmc.decide_from_store(store)
    assert verdict["decision_thresholds"]["min_complete_pairs"] == 20
    assert verdict["checks"]["complete_pairs"]["ok"] is False
    assert verdict["outcome"] == "inconclusive_keep"
    titles = [f.title for f in check_memo_model_comparison(repo_root=repo, now=NOW)]
    assert any(t.startswith(msc.TITLE_PREFIX) for t in titles)


def test_collecting_finding_before_the_target(repo: Path) -> None:
    _seed(repo)
    (repo / "docs" / "data" / MEMO_LOG_NAME).unlink()
    status = msc.run_import(repo, now=NOW)
    assert status["state"] == mmc.STATE_SELECTED
    rows = msc.findings(repo, NOW)
    assert rows[0]["title"] == msc.TITLE_COLLECTING
    assert rows[0]["auto_fixable"] is False
    assert "0/2" in rows[0]["summary"]


def test_import_refuses_a_changed_rule(repo: Path) -> None:
    _seed(repo)
    path = msc.store_dir(repo) / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["decision_thresholds"]["min_challenger_preferred"] = 10
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="declared rule"):
        msc.run_import(repo, now=NOW)


def test_shadow_sources_read_head_when_the_live_folder_was_refreshed(repo: Path) -> None:
    from value_investor.strategy_book_memo_model_shadow import shadow_sources

    live = repo / "docs" / "data" / "research" / "T0" / "sources"
    committed = mmc.snapshot_digest(live)
    head = _git(repo, "rev-parse", "HEAD")

    clean = shadow_sources(repo, live, repo / "work" / "clean")
    assert clean["git_commit"] == head
    assert clean["basis"] == "worktree"
    assert clean["sha256"] == committed["sha256"]

    (live / "filings" / "bodies" / "annual.txt").write_text("refreshed", encoding="utf-8")
    (live / "filings" / "bodies" / "extra.txt").write_text("new body", encoding="utf-8")
    dest = repo / "work" / "dirty"
    dirty = shadow_sources(repo, live, dest)
    assert dirty["git_commit"] == head
    assert dirty["basis"] == "committed_head"
    assert dirty["sha256"] == committed["sha256"]
    assert sorted(p.name for p in (dest / "filings" / "bodies").iterdir()) == ["annual.txt"]
    rebuilt = mmc.restore_sources(repo, dirty["git_commit"], live, repo / "work" / "rebuilt")
    assert rebuilt is not None and rebuilt["sha256"] == dirty["sha256"]
    assert (live / "filings" / "bodies" / "annual.txt").read_text(encoding="utf-8") == "refreshed"


def test_shadow_sources_keep_untracked_folders_without_a_commit(repo: Path) -> None:
    from value_investor.strategy_book_memo_model_shadow import shadow_sources

    live = repo / "docs" / "data" / "research" / "NEW" / "sources" / "filings" / "bodies"
    live.mkdir(parents=True)
    (live / "annual.txt").write_text(BODY, encoding="utf-8")
    out = shadow_sources(repo, live.parent.parent, repo / "work" / "new")
    assert "git_commit" not in out
    assert out["basis"] == "worktree_uncommitted"
    assert out["files"] == 1
