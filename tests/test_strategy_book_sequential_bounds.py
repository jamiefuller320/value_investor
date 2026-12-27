"""Sequential promotion/futility bounds (observe-only)."""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from value_investor.strategy_book_sequential_bounds_math import (
    ALPHA_GENTLE,
    ALPHA_LARGE,
    SIM_MAX_BLOCKS_DEFAULT,
    e_value_threshold,
    median_blocks_to_cross,
    mixture_normal_one_sided_evalue,
    sequential_boundary_trace,
    simulate_false_promotion_suite,
)


def test_e_value_threshold_is_ville_cutoff() -> None:
    assert e_value_threshold("large") == pytest.approx(1.0 / ALPHA_LARGE)
    assert e_value_threshold("gentle") == pytest.approx(1.0 / ALPHA_GENTLE)
    assert e_value_threshold("large") == pytest.approx(40.0)
    assert e_value_threshold("gentle") == pytest.approx(20.0)


def test_mixture_e_value_increases_with_positive_mean() -> None:
    blocks = [0.01, 0.02, 0.015, 0.03]
    e = mixture_normal_one_sided_evalue(blocks, prior_var=4e-4)
    assert e > 1.0
    flat = mixture_normal_one_sided_evalue([-0.01, -0.02, 0.005], prior_var=4e-4)
    assert flat == 1.0


def test_sequential_trace_crossing_positive_blocks() -> None:
    blocks = [0.04] * 20
    seq = sequential_boundary_trace(blocks, tier="large")
    assert seq["promotion_boundary_crossed"] is True
    assert seq["final_promotion_e_value"] >= e_value_threshold("large")


def test_simulate_false_promotion_suite_is_deterministic() -> None:
    kwargs = {"n_streams": 400, "max_blocks": 20}
    assert simulate_false_promotion_suite(**kwargs) == simulate_false_promotion_suite(**kwargs)


@pytest.mark.timeout(300)
def test_simulation_false_crossing_rate_under_null_104_blocks() -> None:
    # 2800 streams: binomial MC SE on cross_rate ~sqrt(alpha(1-alpha)/n) ≈ 0.003 under null.
    # @pytest.mark.timeout overrides CI --timeout=180 (verified: marker 5s + CLI 1s allows 2s sleep).
    suite = simulate_false_promotion_suite(n_streams=2800, max_blocks=SIM_MAX_BLOCKS_DEFAULT)
    for tier_name, alpha in (("large", ALPHA_LARGE), ("gentle", ALPHA_GENTLE)):
        tier_rows = suite["tiers"][tier_name]
        for model, row in tier_rows.items():
            assert row["cross_rate"] <= alpha + 0.007, (
                f"{tier_name}/{model} cross_rate={row['cross_rate']:.4f} > alpha={alpha}"
            )


def test_median_blocks_to_cross_gaussian_drift() -> None:
    gentle_3 = median_blocks_to_cross(tier="gentle", mu_pp=3.0, n_streams=1500)
    large_5 = median_blocks_to_cross(tier="large", mu_pp=5.0, n_streams=1500)
    assert gentle_3 is not None and 8 <= gentle_3 <= 50
    assert large_5 is not None and 6 <= large_5 <= 35


def test_implied_se_factor_at_fixed_n() -> None:
    block_sd = 0.12 / math.sqrt(6.0)
    blocks = [0.05] * 14
    se = block_sd / math.sqrt(len(blocks))
    implied = 0.05 / se
    assert 1.8 < implied < 4.2
    seq = sequential_boundary_trace(blocks, tier="gentle")
    assert seq["promotion_boundary_crossed"] is True


def test_refresh_on_repo_observe() -> None:
    pytest.importorskip("cursor_sdk")
    from value_investor.strategy_book_sequential_bounds import (
        TITLE_PROMOTION,
        TITLE_REFRESHED,
        ops_findings_from_strategy_book_sequential_bounds,
        refresh_strategy_book_sequential_bounds,
    )

    repo_root = Path(__file__).resolve().parents[1]
    observe = repo_root / "docs" / "data" / "strategy_book_observe.json"
    if not observe.is_file():
        pytest.skip("committed observe store absent in this checkout")
    payload = refresh_strategy_book_sequential_bounds(
        repo_root=repo_root,
        persist=False,
    )
    assert payload.get("influences_live") is False
    assert payload.get("observe_status") == "ok"
    findings = ops_findings_from_strategy_book_sequential_bounds(payload)
    titles = {f["title"] for f in findings}
    assert TITLE_REFRESHED in titles or TITLE_PROMOTION in titles


def test_ops_monitor_check_smoke() -> None:
    pytest.importorskip("pandas")
    from value_investor.ops_monitor import check_strategy_book_sequential_bounds

    repo_root = Path(__file__).resolve().parents[1]
    if not (repo_root / "docs" / "data" / "strategy_book_observe.json").is_file():
        pytest.skip("committed observe store absent")
    rows = check_strategy_book_sequential_bounds(repo_root=repo_root, persist=False)
    assert rows
    assert all(not row.auto_fixable for row in rows)
