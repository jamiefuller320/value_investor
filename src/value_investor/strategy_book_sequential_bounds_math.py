"""Normal-mixture e-values for strategy-book sequential bounds (no I/O)."""

from __future__ import annotations

import math
import random
import statistics
import zlib
from typing import Any, Literal

PromotionTier = Literal["gentle", "large"]
BlockNullModel = Literal["gaussian_blocks", "student_t_blocks", "skewed_episode_blocks"]

ALPHA_LARGE = 0.025
ALPHA_GENTLE = 0.05

# US replay paired SD ≈12 pp per entry; block prior scale for ≤6 episodes/week.
REFERENCE_EPISODE_SD = 0.12
REFERENCE_BLOCK_VARIANCE = (REFERENCE_EPISODE_SD / math.sqrt(6.0)) ** 2
REFERENCE_BLOCK_SIGMA = math.sqrt(REFERENCE_BLOCK_VARIANCE)

# Plug-in variance floor and winsor limits (heavy tails in replay-style sims).
VARIANCE_FLOOR_MULTIPLIER = 1.5
WINSOR_EPISODE_SIGMAS = 3.0
WINSOR_BLOCK_SIGMAS = 3.0

MIXTURE_PRIOR_VARIANCE_LARGE = 4.0e-4
MIXTURE_PRIOR_VARIANCE_GENTLE = 6.0e-4

NOMINAL_SE_FACTOR_LARGE_AT_REF = 2.5
NOMINAL_SE_FACTOR_GENTLE_AT_REF = 2.1

SIM_MAX_BLOCKS_DEFAULT = 104


def alpha_for_tier(tier: PromotionTier) -> float:
    return ALPHA_GENTLE if tier == "gentle" else ALPHA_LARGE


def prior_variance_for_tier(tier: PromotionTier) -> float:
    return MIXTURE_PRIOR_VARIANCE_GENTLE if tier == "gentle" else MIXTURE_PRIOR_VARIANCE_LARGE


def e_value_threshold(tier: PromotionTier) -> float:
    """Ville-style always-valid cutoff: reject when e-value ≥ 1/α (no tuning factor)."""
    return 1.0 / alpha_for_tier(tier)


def winsorize_episode_return(diff_fraction: float) -> float:
    limit = WINSOR_EPISODE_SIGMAS * REFERENCE_EPISODE_SD
    return max(-limit, min(limit, float(diff_fraction)))


def _winsorize_block_means(block_means: list[float]) -> list[float]:
    limit = WINSOR_BLOCK_SIGMAS * REFERENCE_BLOCK_SIGMA
    return [max(-limit, min(limit, float(y))) for y in block_means]


def mixture_normal_one_sided_evalue(block_means: list[float], *, prior_var: float) -> float:
    """Mixture e-value for H0: mean ≤ 0 vs H1: mean > 0 (block means, return fractions)."""
    blocks = _winsorize_block_means(block_means)
    t = len(blocks)
    if t < 2:
        return 1.0
    ybar = float(statistics.fmean(blocks))
    if ybar <= 0.0:
        return 1.0
    sample_var = float(statistics.variance(blocks))
    sig2 = max(sample_var, REFERENCE_BLOCK_VARIANCE * VARIANCE_FLOOR_MULTIPLIER, 1e-12)
    z2 = min((t * ybar * ybar) / sig2, 140.0)
    denom = math.sqrt(1.0 + t * prior_var / sig2)
    return min(math.exp(0.5 * z2) / denom, 1.0e18)


def sequential_boundary_trace(
    block_means: list[float],
    *,
    tier: PromotionTier,
) -> dict[str, Any]:
    prior_var = prior_variance_for_tier(tier)
    threshold = e_value_threshold(tier)
    promo_e: list[float] = []
    fut_e: list[float] = []
    promo_cross = False
    fut_cross = False
    promo_at: int | None = None
    fut_at: int | None = None
    for k in range(1, len(block_means) + 1):
        prefix = block_means[:k]
        ev_promo = mixture_normal_one_sided_evalue(prefix, prior_var=prior_var)
        neg = [-x for x in prefix]
        ev_fut = mixture_normal_one_sided_evalue(neg, prior_var=prior_var)
        promo_e.append(ev_promo)
        fut_e.append(ev_fut)
        if not promo_cross and ev_promo >= threshold:
            promo_cross = True
            promo_at = k
        if not fut_cross and ev_fut >= threshold:
            fut_cross = True
            fut_at = k
    return {
        "alpha_one_sided": alpha_for_tier(tier),
        "e_value_threshold": threshold,
        "variance_floor_multiplier": VARIANCE_FLOOR_MULTIPLIER,
        "winsor_episode_sigmas": WINSOR_EPISODE_SIGMAS,
        "winsor_block_sigmas": WINSOR_BLOCK_SIGMAS,
        "nominal_se_factor_at_ref_blocks": (
            NOMINAL_SE_FACTOR_GENTLE_AT_REF if tier == "gentle" else NOMINAL_SE_FACTOR_LARGE_AT_REF
        ),
        "promotion_e_values": promo_e,
        "futility_e_values": fut_e,
        "promotion_boundary_crossed": promo_cross,
        "futility_boundary_crossed": fut_cross,
        "promotion_crossed_at_block": promo_at,
        "futility_crossed_at_block": fut_at,
        "final_promotion_e_value": promo_e[-1] if promo_e else 1.0,
        "final_futility_e_value": fut_e[-1] if fut_e else 1.0,
        "mixture_prior_variance": prior_var,
    }


def _draw_null_block(rng: random.Random, model: BlockNullModel) -> float:
    if model == "gaussian_blocks":
        return rng.gauss(0.0, REFERENCE_BLOCK_SIGMA)
    if model == "student_t_blocks":
        draw = sum(rng.gauss(0.0, 1.0) for _ in range(3))
        return draw * REFERENCE_BLOCK_SIGMA / math.sqrt(3.0)
    # skewed_episode_blocks: 1–6 winsorised episode diffs, zero-median skew
    limit = WINSOR_EPISODE_SIGMAS * REFERENCE_EPISODE_SD
    count = rng.randint(1, 6)
    episodes: list[float] = []
    for _ in range(count):
        if rng.random() < 0.6:
            raw = rng.gauss(-0.04, 0.08)
        else:
            raw = rng.gauss(0.06, 0.10)
        episodes.append(max(-limit, min(limit, raw)))
    return float(statistics.fmean(episodes))


def _draw_drift_block(rng: random.Random, model: BlockNullModel, mu_fraction: float) -> float:
    return _draw_null_block(rng, model) + mu_fraction


def _stable_suite_stream_seed(tier: str, model: str, max_blocks: int) -> int:
    """Process-stable seed for null-crossing MC (stdlib hash() is PYTHONHASHSEED-randomised)."""
    return zlib.crc32(repr((tier, model, max_blocks)).encode()) & 0x7FFFFFFF


def simulate_false_promotion_rate(
    *,
    tier: PromotionTier,
    n_streams: int = 5000,
    max_blocks: int = SIM_MAX_BLOCKS_DEFAULT,
    model: BlockNullModel = "gaussian_blocks",
    seed: int = 20261220,
) -> dict[str, float]:
    rng = random.Random(seed)
    prior_var = prior_variance_for_tier(tier)
    alpha = alpha_for_tier(tier)
    threshold = e_value_threshold(tier)
    crosses = 0
    for _ in range(n_streams):
        blocks: list[float] = []
        for _b in range(max_blocks):
            blocks.append(_draw_null_block(rng, model))
            if mixture_normal_one_sided_evalue(blocks, prior_var=prior_var) >= threshold:
                crosses += 1
                break
    rate = crosses / n_streams if n_streams else 0.0
    return {
        "n_streams": float(n_streams),
        "cross_rate": rate,
        "alpha_target": alpha,
        "max_blocks": float(max_blocks),
        "model": model,
        "e_value_threshold": threshold,
    }


def simulate_false_promotion_suite(
    *,
    n_streams: int = 4000,
    max_blocks: int = SIM_MAX_BLOCKS_DEFAULT,
) -> dict[str, Any]:
    models: tuple[BlockNullModel, ...] = (
        "gaussian_blocks",
        "student_t_blocks",
        "skewed_episode_blocks",
    )
    out: dict[str, Any] = {"max_blocks": max_blocks, "n_streams": n_streams, "tiers": {}}
    for tier in ("large", "gentle"):
        tier_rows: dict[str, Any] = {}
        for model in models:
            row = simulate_false_promotion_rate(
                tier=tier,
                n_streams=n_streams,
                max_blocks=max_blocks,
                model=model,
                seed=_stable_suite_stream_seed(tier, model, max_blocks),
            )
            tier_rows[model] = row
        out["tiers"][tier] = tier_rows
    return out


def median_blocks_to_cross(
    *,
    tier: PromotionTier,
    mu_pp: float,
    model: BlockNullModel = "gaussian_blocks",
    n_streams: int = 2000,
    max_blocks: int = SIM_MAX_BLOCKS_DEFAULT,
    seed: int = 42,
) -> float | None:
    rng = random.Random(seed)
    prior_var = prior_variance_for_tier(tier)
    threshold = e_value_threshold(tier)
    mu_fraction = mu_pp / 100.0
    lengths: list[int] = []
    for _ in range(n_streams):
        blocks: list[float] = []
        crossed_at: int | None = None
        for k in range(1, max_blocks + 1):
            blocks.append(_draw_drift_block(rng, model, mu_fraction))
            if mixture_normal_one_sided_evalue(blocks, prior_var=prior_var) >= threshold:
                crossed_at = k
                break
        if crossed_at is not None:
            lengths.append(crossed_at)
    if not lengths:
        return None
    return float(statistics.median(lengths))
