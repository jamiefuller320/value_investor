"""Fast PR-CI guard for forward-walk observe twin loading (no committed docs/)."""

from __future__ import annotations

import sys
from pathlib import Path

from tests.forward_walk_observe_twin import OBSERVE_SRC_PATH, load_observe_twin_module

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_forward_walk_twin_points_at_repository_observe_src() -> None:
    src = REPO_ROOT / "src" / "value_investor" / "strategy_book_observe.py"
    assert OBSERVE_SRC_PATH == src
    assert src.is_file()


def test_forward_walk_twin_imports_walk_and_options_from_src() -> None:
    name = "value_investor.strategy_book_observe_forward_walk_twin_pr_guard"
    sys.modules.pop(name, None)
    mod = load_observe_twin_module(module_name=name)
    assert callable(mod.walk_book)
    assert callable(mod.options_for)
