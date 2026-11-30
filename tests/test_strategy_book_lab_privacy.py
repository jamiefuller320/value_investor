"""Store prose against a universe whose tickers look like everyday words.

The privacy guard flags any token equal to a walked ticker, case-sensitively. The cloud
fixtures' tickers (``Q00``…) never collide with prose, but the owner's 2000-2025 S&P 500
and 400 members include single letters (A, C, F, K, T, X…) and words or acronyms (NAV,
ALL, ON, IT, KEY…), so prose in a committed store must avoid all-caps words.
"""

from __future__ import annotations

import re
import string
from pathlib import Path
from typing import Any

import pytest
from test_strategy_book_us_rehearsal import licensed, make_repo  # noqa: F401

from value_investor import strategy_book_sizing_lab as sizing
from value_investor import strategy_book_us_rehearsal as rehearsal

WORD_TICKERS = (
    "AI ALL AM AN AND ARE ART AT ATR BE BEST BIG BIO BOX BY CAN CASH CAT CEO COST DAY DCF "
    "DO ED EL EPS EQ ES ETF EV EW FAST FCF FOR FUN GDP GO GOOD HAS HD HE HOLD HOME IN IPO "
    "IT IVV KEY LAB LIFE LOW MA MAIN MDY ME MORE MY NAV NET NEW NOT NOW NYSE ON ONE OR OUT "
    "PAY PB PE PEAK PLAY PM RE ROA ROE ROCK RUN SAVE SEC SEE SO SPY TECH TRUE TTM TWO UK "
    "US WELL WIN YTD"
).split()
RISK_UNIVERSE = (*string.ascii_uppercase, *WORD_TICKERS)
ALLOWED_CAPS = re.compile(r"[LN]\d{3}|\d.*")


@pytest.fixture(scope="module")
def stores(
    licensed: dict[str, Path],  # noqa: F811
    tmp_path_factory: pytest.TempPathFactory,
) -> dict[str, Any]:
    repo = make_repo(tmp_path_factory.mktemp("privacy") / "repo")
    paths = (licensed["build"], licensed["mid"], licensed["sharadar"])
    out = {"develop": rehearsal.develop(*paths, repo_root=repo)["store"]}
    for number in rehearsal.EXIT_LAB_ROUNDS:
        out[f"exit_lab_round{number}"] = rehearsal.exit_lab(
            *paths, repo_root=repo, round_number=number
        )["store"]
    out["reveal"] = rehearsal.reveal(*paths, repo_root=repo)["store"]
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sizing, "INDEX_MIN_NAMES", 1)
        for name in ("ranking_lab", "slot_count_lab", "sizing_lab", "score_lab"):
            out[name] = getattr(rehearsal, name)(*paths, repo_root=repo)["store"]
    return out


def _caps_tokens(node: Any, where: str = "$") -> list[str]:
    if isinstance(node, dict):
        return [
            hit
            for key, value in node.items()
            for hit in (
                *_caps_tokens(str(key), f"{where}.{key}"),
                *_caps_tokens(value, f"{where}.{key}"),
            )
        ]
    if isinstance(node, list | tuple):
        return [hit for i, value in enumerate(node) for hit in _caps_tokens(value, f"{where}[{i}]")]
    if not isinstance(node, str):
        return []
    hits = []
    for token in rehearsal._TOKEN_SPLIT.split(node):
        token = token.strip(".")
        if token and token == token.upper() and any(c.isalpha() for c in token):
            if not ALLOWED_CAPS.fullmatch(token):
                hits.append(f"{where}: {token}")
    return hits


def test_every_guarded_store_is_built(stores: dict[str, Any]):
    assert set(stores) == {
        "develop",
        "reveal",
        *(f"exit_lab_round{n}" for n in rehearsal.EXIT_LAB_ROUNDS),
        "ranking_lab",
        "slot_count_lab",
        "sizing_lab",
        "score_lab",
    }


@pytest.mark.parametrize(
    "name",
    [
        "develop",
        "reveal",
        "exit_lab_round1",
        "exit_lab_round2",
        "exit_lab_round3",
        "ranking_lab",
        "slot_count_lab",
        "sizing_lab",
        "score_lab",
    ],
)
def test_store_prose_passes_a_word_like_ticker_universe(stores: dict[str, Any], name: str):
    store = stores[name]
    assert rehearsal.privacy_violations(store, RISK_UNIVERSE) == []
    assert _caps_tokens(store) == []


def test_the_guard_still_catches_word_like_tickers():
    problems = rehearsal.privacy_violations(
        {"note": "20 slots, NAV / 20", "basis": "S&P 500 members"}, RISK_UNIVERSE
    )
    assert problems == ["$.note: contains a universe ticker", "$.basis: contains a universe ticker"]
