"""Reset gap-fill / publish trace globals leaked across tests and CI shards."""

from __future__ import annotations

import importlib
import sys

_OVERLAY_INSTALL_FUNCS: tuple[str, ...] = (
    "install_gap_fill_library_cold_filing_bodies_hydrate_hook",
    "install_gap_fill_sec_companyfacts_refresh_hook",
    "install_gap_fill_uk_filing_bodies_refresh_hook",
    "install_gap_fill_euro_filing_bodies_refresh_hook",
    "install_gap_fill_asx_filing_bodies_refresh_hook",
    "install_gap_fill_us_filing_bodies_refresh_hook",
    "install_gap_fill_tsx_asia_filing_bodies_refresh_hook",
    "install_gap_fill_ir_allowlist_filing_bodies_refresh_hook",
    "install_gap_fill_ch_parse_quality_refresh_hook",
    "install_gap_fill_peer_manifest_scope_guard",
)


def clear_publish_settrace() -> None:
    """Drop a leaked ``sys.settrace`` handler from summary publish finalize."""
    sys.settrace(None)


def _clear_overlay_install_flags() -> None:
    from value_investor.research import overlay_refresh as overlay_mod

    for name in _OVERLAY_INSTALL_FUNCS:
        hook = getattr(overlay_mod, name, None)
        if hook is not None:
            hook._installed = False  # type: ignore[attr-defined]


def reset_gap_fill_hook_globals() -> None:
    """Return gap-fill prepare/peer hooks to a post-import baseline for the next test."""
    importlib.reload(importlib.import_module("value_investor.research.gap_fill_sources"))
    importlib.reload(importlib.import_module("value_investor.scoring.peer_model_pass_table"))
    _clear_overlay_install_flags()
    from value_investor.engineering_sync import ensure_gap_fill_ch_parse_quality_hooks

    ensure_gap_fill_ch_parse_quality_hooks()


def restore_summary_import_hook() -> None:
    """Re-wrap ``builtins.__import__`` when a test left a stale handler."""
    if "value_investor.summary" not in sys.modules:
        return
    import builtins

    import value_investor.summary as summary_mod

    installer = summary_mod._install_publish_import_finalize_hook
    current = builtins.__import__
    if (
        getattr(installer, "_installed", False)
        and getattr(current, "__name__", "") == "_import_with_publish_finalize"
    ):
        return
    installer._installed = False  # type: ignore[attr-defined]
    installer()


def reset_test_hook_globals() -> None:
    """Full per-test reset for gap-fill hooks, publish trace, and summary import hook."""
    clear_publish_settrace()
    reset_gap_fill_hook_globals()
    restore_summary_import_hook()
