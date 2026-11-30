"""Store prose against a universe whose tickers look like everyday words.

The privacy guard flags any token equal to a walked ticker, case-sensitively. The cloud
fixtures' tickers (``Q00``…) never collide with prose, but the owner's 2000-2025 S&P 500
and 400 members include single letters (A, C, F, K, T, X…) and words or acronyms (NAV,
ALL, ON, IT, KEY…), so prose in a committed store must avoid all-caps words.
"""

from __future__ import annotations

import re
import string
from typing import Any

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


def caps_tokens(node: Any, where: str = "$") -> list[str]:
    """Every all-caps prose token except deferred IDs and timestamp fragments."""
    if isinstance(node, dict):
        return [
            hit
            for key, value in node.items()
            for hit in (
                *caps_tokens(str(key), f"{where}.{key}"),
                *caps_tokens(value, f"{where}.{key}"),
            )
        ]
    if isinstance(node, list | tuple):
        return [hit for i, value in enumerate(node) for hit in caps_tokens(value, f"{where}[{i}]")]
    if not isinstance(node, str):
        return []
    hits = []
    for token in rehearsal._TOKEN_SPLIT.split(node):
        token = token.strip(".")
        if token and token == token.upper() and any(c.isalpha() for c in token):
            if not ALLOWED_CAPS.fullmatch(token):
                hits.append(f"{where}: {token}")
    return hits


def assert_word_ticker_safe(payload: Any) -> None:
    assert rehearsal.privacy_violations(payload, RISK_UNIVERSE) == []
    assert caps_tokens(payload) == []
