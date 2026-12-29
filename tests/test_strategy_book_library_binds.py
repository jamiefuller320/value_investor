"""Strategy-book F9 binds join sibling library research (not scoreboard-only)."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from value_investor.strategy_book_signals import _binds, repo_paths_from_data

SESSION = date(2026, 11, 5)
MEMO_AS_OF = __import__("datetime").datetime(2026, 11, 5, 16, 30, tzinfo=__import__("datetime").UTC)


def _write_status(data: Path, markets: list[str]) -> None:
    data.mkdir(parents=True, exist_ok=True)
    (data / "market_status.json").write_text(
        json.dumps({"markets": [{"market_id": m, "is_graduated": True} for m in markets]}),
        encoding="utf-8",
    )


def _screen(data: Path, market: str) -> Path:
    screen = data / "library" / "markets" / market / "screen"
    screen.mkdir(parents=True, exist_ok=True)
    return screen


def _write_summary(screen: Path, run_at: str) -> None:
    (screen / "latest_summary.json").write_text(json.dumps({"run_at": run_at}), encoding="utf-8")


def _write_signals(screen: Path, rows: list[dict[str, str]]) -> None:
    import csv

    path = screen / "latest_signals.csv"
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=[
                "ticker",
                "name",
                "signal",
                "free_cashflow",
                "adjusted_signal",
                "research_verdict",
            ],
        )
        writer.writeheader()
        writer.writerows(rows)


def _write_index(research: Path, ticker: str, *, fetched_at: str) -> None:
    filings = research / ticker / "sources" / "filings"
    filings.mkdir(parents=True, exist_ok=True)
    (filings / "filings_index.json").write_text(
        json.dumps(
            {
                "fetched_at": fetched_at,
                "summary": {
                    "total": 2,
                    "with_body": 2,
                    "period_coverage": {
                        "annual": {"total": 1, "with_body": 1},
                        "interim": {"total": 1, "with_body": 1},
                    },
                },
            }
        ),
        encoding="utf-8",
    )


def _write_research(
    research: Path, ticker: str, *, updated_at: str, verdict: str = "accumulate"
) -> None:
    folder = research / ticker
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "research.json").write_text(
        json.dumps(
            {
                "ticker": ticker,
                "updated_at": updated_at,
                "created_at": updated_at,
                "research_verdict": verdict,
            }
        ),
        encoding="utf-8",
    )


def _write_financials(research: Path, ticker: str, *, fetched_at: str) -> None:
    sources = research / ticker / "sources"
    sources.mkdir(parents=True, exist_ok=True)
    (sources / "financials_annual.json").write_text(
        json.dumps(
            {
                "fetched_at": fetched_at,
                "cash_flow": {
                    "2024": {"Operating Cash Flow": 200.0, "Capital Expenditure": -50.0},
                },
                "cashflow_metrics": {"free_cashflow_ttm": 90.0},
            }
        ),
        encoding="utf-8",
    )


def _fixture_cross_listed(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    data = tmp_path / "data"
    _write_status(data, ["nasdaq100", "sp500", "cac40", "euro_stoxx50"])
    # GM: nasdaq stub, sp500 home
    nasdaq = _screen(data, "nasdaq100")
    sp500 = _screen(data, "sp500")
    _write_summary(nasdaq, "2026-11-04T12:00:00+00:00")
    _write_signals(
        nasdaq,
        [
            {
                "ticker": "GM",
                "name": "GM",
                "signal": "strong_buy",
                "free_cashflow": "90",
                "adjusted_signal": "buy",
            },
            {
                "ticker": "CPRT",
                "name": "CPRT",
                "signal": "buy",
                "free_cashflow": "80",
                "adjusted_signal": "buy",
            },
        ],
    )
    peer = sp500 / "research"
    _write_index(peer, "GM", fetched_at="2026-11-04T10:00:00+00:00")
    _write_research(peer, "GM", updated_at="2026-11-05T08:00:00+00:00", verdict="caution")
    _write_financials(peer, "GM", fetched_at="2026-11-04T10:00:00+00:00")
    (nasdaq / "research" / "GM" / "sources").mkdir(parents=True)

    # TTE.PA: cac40 stub, euro_stoxx50 memo
    cac = _screen(data, "cac40")
    euro = _screen(data, "euro_stoxx50")
    _write_summary(cac, "2026-11-04T12:00:00+00:00")
    _write_signals(
        cac,
        [
            {
                "ticker": "TTE.PA",
                "name": "Total",
                "signal": "strong_buy",
                "free_cashflow": "100",
                "adjusted_signal": "strong_buy",
                "research_verdict": "",
            },
        ],
    )
    (cac / "research" / "TTE.PA" / "sources").mkdir(parents=True)
    euro_research = euro / "research"
    _write_index(euro_research, "TTE.PA", fetched_at="2026-11-04T10:00:00+00:00")
    _write_research(euro_research, "TTE.PA", updated_at="2026-11-05T08:00:00+00:00")
    _write_financials(euro_research, "TTE.PA", fetched_at="2026-11-04T10:00:00+00:00")

    _write_index(peer, "CPRT", fetched_at="2026-11-04T10:00:00+00:00")
    _write_research(peer, "CPRT", updated_at="2026-11-05T08:00:00+00:00", verdict="accumulate")
    _write_financials(peer, "CPRT", fetched_at="2026-11-04T10:00:00+00:00")
    (nasdaq / "research" / "CPRT" / "sources").mkdir(parents=True)

    repo = repo_paths_from_data(data, repo_root=tmp_path)
    roots = {
        "GM": repo.library / "markets" / "nasdaq100" / "screen" / "research",
        "TTE.PA": repo.library / "markets" / "cac40" / "screen" / "research",
        "CPRT": repo.library / "markets" / "nasdaq100" / "screen" / "research",
    }
    return repo, roots


def test_strategy_book_binds_join_sibling_for_gm_tte_cprt(tmp_path: Path) -> None:
    repo, roots = _fixture_cross_listed(tmp_path)
    cases = [
        ("nasdaq100", "GM", {"signal": "strong_buy", "free_cashflow": 90}),
        ("cac40", "TTE.PA", {"signal": "strong_buy", "adjusted_signal": "strong_buy"}),
        ("nasdaq100", "CPRT", {"signal": "buy", "free_cashflow": 80}),
    ]
    for market, ticker, row in cases:
        binds, _paths = _binds(
            market=market,
            ticker=ticker,
            row=row,
            research_root=roots[ticker],
            session=SESSION,
            memo_as_of=MEMO_AS_OF,
            repo=repo,
        )
        assert binds["key_filing_bodies"].passed, f"{market}:{ticker} filing bodies"
        assert binds["fcf_basis_bound"].passed, f"{market}:{ticker} fcf"
        assert binds["overlay_bound"].passed, f"{market}:{ticker} overlay"
        assert binds["memo_recent"].passed, f"{market}:{ticker} memo"
