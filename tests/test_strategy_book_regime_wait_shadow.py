"""Regime-wait shadow store, ops wiring, and forward walk identity."""

from __future__ import annotations

import hashlib
import importlib
import inspect
import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from value_investor.ops_monitor import check_strategy_book_regime_wait_shadow, collect_ops_findings
from value_investor.strategy_book_forward import _load_forward_specs, _read_log
from value_investor.strategy_book_observe import options_for, walk_book
from value_investor.strategy_book_regime_wait_shadow import (
    COLUMN_REGIME_WAIT_SHADOW,
    DESIGN,
    REGIME_WAIT_EXPIRE_SESSIONS,
    TITLE_MISSING,
    build_shadow_boards,
    check_findings,
    iter_paired_below_regime,
    shadow_options,
)
from value_investor.strategy_book_rules import GATE_LOG_NAME, forward_start_date
from value_investor.strategy_book_signals import repo_paths

REPO_ROOT = Path(__file__).resolve().parents[1]
MAIN_OBSERVE_AT_PIN = (
    Path(__file__).resolve().parent
    / "fixtures"
    / "strategy_book_observe_at_forward_walk_pin.py"
)

# Pins episode data_commit fields; docs come from the committed tree at test time.
FORWARD_WALK_PIN_COMMIT = "1f6d983f4e57bdf0e7decbe78dac5cf196ec3b7e"
FORWARD_WALK_MOMENT = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)


def _export_committed_docs(root: Path) -> None:
    """Committed docs/ from the index (immune to working-tree test pollution)."""
    prefix = root.as_posix() + "/"
    listed = subprocess.run(
        ["git", "ls-files", "docs"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )
    subprocess.run(
        ["git", "checkout-index", "-f", f"--prefix={prefix}", "--stdin"],
        cwd=REPO_ROOT,
        input=listed.stdout,
        text=True,
        check=True,
        timeout=600,
    )


@pytest.fixture(scope="module")
def committed_docs_repo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("committed_docs")
    _export_committed_docs(root)
    return root


def _canonical(result: dict) -> str:
    payload = {
        "episodes": result.get("episodes") or [],
        "boards": result.get("boards") or {},
        "events": result.get("events") or [],
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


def _forward_walk(*, data_commit: str, repo_root: Path) -> dict:
    paths = repo_paths(repo_root)
    start = forward_start_date(paths.registration, decision=FORWARD_WALK_MOMENT.date())
    log_rows = _read_log(paths.data / GATE_LOG_NAME)
    loaded = _load_forward_specs(
        paths,
        start=start,
        now=FORWARD_WALK_MOMENT,
        commit=data_commit,
        log_rows=log_rows,
    )
    options = options_for("forward")
    options.entry_not_before = start
    options.scoring_date = FORWARD_WALK_MOMENT.date()
    options.data_commit = data_commit
    return walk_book(loaded["specs"], options=options)


def test_forward_options_default_session_hooks_empty() -> None:
    assert options_for("forward").session_hooks == ()


def test_forward_walk_has_no_regime_wait_shadow_column(committed_docs_repo: Path) -> None:
    result = _forward_walk(data_commit=FORWARD_WALK_PIN_COMMIT, repo_root=committed_docs_repo)
    cols = {e.get("column") for e in result.get("episodes") or []}
    assert COLUMN_REGIME_WAIT_SHADOW not in cols
    boards = result.get("boards") or {}
    assert "regime_wait_paired" not in boards
    assert "regime_wait_shadow" not in boards


def test_forward_walk_matches_main_observe_at_pin(committed_docs_repo: Path) -> None:
    """Branch observe with empty session_hooks matches vendored main observe at the pin."""
    main_src = MAIN_OBSERVE_AT_PIN.read_text(encoding="utf-8")
    observe_path = REPO_ROOT / "src" / "value_investor" / "strategy_book_observe.py"
    branch_hash = _canonical(
        _forward_walk(data_commit=FORWARD_WALK_PIN_COMMIT, repo_root=committed_docs_repo)
    )
    branch_src = observe_path.read_text(encoding="utf-8")
    try:
        observe_path.write_text(main_src, encoding="utf-8")
        import value_investor.strategy_book_observe as observe_mod

        importlib.reload(observe_mod)
        paths = repo_paths(committed_docs_repo)
        start = forward_start_date(paths.registration, decision=FORWARD_WALK_MOMENT.date())
        log_rows = _read_log(paths.data / GATE_LOG_NAME)
        loaded = _load_forward_specs(
            paths,
            start=start,
            now=FORWARD_WALK_MOMENT,
            commit=FORWARD_WALK_PIN_COMMIT,
            log_rows=log_rows,
        )
        options = observe_mod.options_for("forward")
        options.entry_not_before = start
        options.scoring_date = FORWARD_WALK_MOMENT.date()
        options.data_commit = FORWARD_WALK_PIN_COMMIT
        main_hash = _canonical(observe_mod.walk_book(loaded["specs"], options=options))
    finally:
        observe_path.write_text(branch_src, encoding="utf-8")
        import value_investor.strategy_book_observe as observe_mod

        importlib.reload(observe_mod)
    assert branch_hash == main_hash


def test_shadow_design_flags_and_expiry() -> None:
    assert DESIGN["influences_live"] is False
    assert DESIGN["counts_as_evidence"] is False
    assert REGIME_WAIT_EXPIRE_SESSIONS == 126


def test_shadow_options_hooks_only_in_score_path() -> None:
    opts = shadow_options()
    assert opts.session_hooks == ()
    assert opts.include_controls is False


def test_paired_below_regime_empty() -> None:
    assert iter_paired_below_regime([]) == []


def test_build_shadow_boards_expired_count() -> None:
    boards = build_shadow_boards([], expired_count=3)
    assert boards["regime_wait_expired"]["count"] == 3


def test_check_findings_missing_store(tmp_path) -> None:
    rows = check_findings(repo_root=tmp_path)
    assert rows[0]["title"] == TITLE_MISSING


def test_ops_monitor_wired() -> None:
    assert "check_strategy_book_regime_wait_shadow" in inspect.getsource(collect_ops_findings)


def test_ops_monitor_check_on_fresh_store(tmp_path) -> None:
    from value_investor.storage import write_json
    from value_investor.strategy_book_signals import repo_paths as rp

    paths = rp(tmp_path)
    paths.data.mkdir(parents=True, exist_ok=True)
    slot = datetime(2026, 12, 20, 21, 30, tzinfo=UTC)
    write_json(
        paths.data / "strategy_book_regime_wait_shadow.json",
        {
            "generated_at": slot.isoformat(),
            "episodes": [],
            "boards": {"paired_below_regime": {"n": 0}, "regime_wait_expired": {"count": 0}},
        },
    )
    rows = check_strategy_book_regime_wait_shadow(repo_root=tmp_path, now=slot)
    assert rows[0].severity == "info"