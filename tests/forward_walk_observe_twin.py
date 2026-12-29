"""Load strategy_book_observe from src as a second module namespace (forward-walk tests)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
OBSERVE_SRC_PATH = REPO_ROOT / "src" / "value_investor" / "strategy_book_observe.py"


def load_observe_twin_module(
    *, module_name: str = "value_investor.strategy_book_observe_forward_walk_twin"
):
    """Load observe from src as an isolated module (package import may already be cached)."""
    spec = importlib.util.spec_from_file_location(module_name, OBSERVE_SRC_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load observe twin from {OBSERVE_SRC_PATH}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module
