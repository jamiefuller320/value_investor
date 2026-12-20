"""Regime-wait shadow store, ops wiring, and forward walk identity."""

from __future__ import annotations

import hashlib
import inspect
import json
from datetime import UTC, datetime

import pytest

from value_investor.ops_monitor import check_strategy_book_regime_wait_shadow, collect_ops_findings
from value_investor.strategy_book_forward import _head_commit, _load_forward_specs, _read_log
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


def _canonical(result: dict) -> str:
    payload = {
        "episodes": result.get("episodes") or [],
        "boards": result.get("boards") or {},
        "events": result.get("events") or [],
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


def test_forward_options_default_session_hooks_empty() -> None:
    assert options_for("forward").session_hooks == ()


def test_forward_walk_has_no_regime_wait_shadow_column() -> None:
    moment = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
    paths = repo_paths(None)
    start = forward_start_date(paths.registration, decision=moment.date())
    commit = _head_commit(paths.root)
    log_rows = _read_log(paths.data / GATE_LOG_NAME)
    loaded = _load_forward_specs(
        paths, start=start, now=moment, commit=commit, log_rows=log_rows
    )
    options = options_for("forward")
    options.entry_not_before = start
    options.scoring_date = moment.date()
    options.data_commit = commit
    result = walk_book(loaded["specs"], options=options)
    cols = {e.get("column") for e in result.get("episodes") or []}
    assert COLUMN_REGIME_WAIT_SHADOW not in cols
    boards = result.get("boards") or {}
    assert "regime_wait_paired" not in boards
    assert "regime_wait_shadow" not in boards


@pytest.mark.slow
def test_forward_walk_matches_main_observe_hash() -> None:
    """Regression: empty session_hooks must not change the forward walk."""
    import subprocess

    moment = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
    paths = repo_paths(None)
    start = forward_start_date(paths.registration, decision=moment.date())
    commit = _head_commit(paths.root)
    log_rows = _read_log(paths.data / GATE_LOG_NAME)
    loaded = _load_forward_specs(
        paths, start=start, now=moment, commit=commit, log_rows=log_rows
    )
    options = options_for("forward")
    options.entry_not_before = start
    options.scoring_date = moment.date()
    options.data_commit = commit
    branch_hash = _canonical(walk_book(loaded["specs"], options=options))

    main_src = subprocess.check_output(
        ["git", "show", "main:src/value_investor/strategy_book_observe.py"], text=True
    )
    # Temporarily swap observe to main for one import cycle
    observe_path = paths.root / "src/value_investor/strategy_book_observe.py"
    branch_src = observe_path.read_text()
    try:
        observe_path.write_text(main_src)
        import importlib

        import value_investor.strategy_book_observe as ob

        importlib.reload(ob)
        options2 = ob.options_for("forward")
        options2.entry_not_before = start
        options2.scoring_date = moment.date()
        options2.data_commit = commit
        main_hash = _canonical(ob.walk_book(loaded["specs"], options=options2))
    finally:
        observe_path.write_text(branch_src)
        importlib.reload(importlib.import_module("value_investor.strategy_book_observe"))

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