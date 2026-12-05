"""Carry-forward of Yahoo per-share income rows, git backfill, and the ops finding."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from unittest.mock import patch

from value_investor.ftse_statement_fetch import StatementFetch, write_fetched_statement
from value_investor.ops_monitor import check_vendor_per_share_rows
from value_investor.research.ingest import ingest_research_sources
from value_investor.vendor_row_carry_forward import (
    CARRY_FORWARD_KEY,
    NEW_YEAR_MISSING_KEY,
    OPS_TITLE,
    REASON_VENDOR_ROW_MISSING,
    backfill_file,
    carry_forward_vendor_rows,
    main,
    ops_findings_from_vendor_rows,
    run_vendor_rows_backfill,
    summarize_vendor_rows,
    vendor_row_status,
)

OLD_AT = "2026-11-29T09:57:23+00:00"
NEW_AT = "2026-12-03T09:38:19+00:00"
_GIT_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "Vendor Rows Test",
    "GIT_AUTHOR_EMAIL": "vendor-rows@example.com",
    "GIT_COMMITTER_NAME": "Vendor Rows Test",
    "GIT_COMMITTER_EMAIL": "vendor-rows@example.com",
}


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(repo), *args], check=True, env=_GIT_ENV, capture_output=True, text=True
    )
    return done.stdout.strip()


def _commit(repo: Path, relative: str, payload: dict) -> str:
    path = repo / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    _git(repo, "add", relative)
    _git(repo, "commit", "-m", f"update {relative}")
    return _git(repo, "rev-parse", "HEAD")


def _with_eps(revenue: float, eps: float, shares: float) -> dict[str, float]:
    return {
        "Total Revenue": revenue,
        "Basic EPS": eps,
        "Diluted EPS": eps,
        "Basic Average Shares": shares,
        "Diluted Average Shares": shares,
    }


def _old_payload() -> dict:
    return {
        "ticker": "HBR.L",
        "fetched_at": OLD_AT,
        "income_statement": {
            "2025": _with_eps(100, -0.15, 1_426_000_000),
            "2024": _with_eps(90, -0.10, 990_000_000),
            "2021": _with_eps(50, 0.01, 800_000_000),
        },
    }


def _new_payload() -> dict:
    return {
        "ticker": "HBR.L",
        "fetched_at": NEW_AT,
        "income_statement": {
            "2026": {"Total Revenue": 120},
            "2025": {"Total Revenue": 101, "Diluted EPS": float("nan")},
            "2024": {"Total Revenue": 91, "Basic EPS": -0.11},
        },
    }


def test_carry_forward_keeps_missing_rows_for_matching_years_only():
    existing = _old_payload()
    incoming = _new_payload()
    merged = carry_forward_vendor_rows(existing, incoming)

    income = merged["income_statement"]
    assert income["2025"]["Total Revenue"] == 101
    assert income["2025"]["Basic EPS"] == -0.15
    assert income["2025"]["Diluted EPS"] == -0.15
    assert income["2025"]["Diluted Average Shares"] == 1_426_000_000
    assert income["2024"]["Basic EPS"] == -0.11
    assert income["2024"]["Diluted EPS"] == -0.10
    assert "Basic EPS" not in income["2026"]
    assert "2021" not in income

    entries = {(row["year"], row["label"]): row for row in merged[CARRY_FORWARD_KEY]}
    assert ("2024", "Basic EPS") not in entries
    assert ("2026", "Basic EPS") not in entries
    assert len(entries) == 7
    row = entries[("2025", "Diluted EPS")]
    assert row["source_fetched_at"] == OLD_AT
    assert row["reason"] == REASON_VENDOR_ROW_MISSING
    assert merged["fetched_at"] == NEW_AT
    assert "Basic EPS" not in incoming["income_statement"]["2025"]
    assert CARRY_FORWARD_KEY not in incoming


def test_carry_forward_chains_provenance_and_drops_entry_when_vendor_returns():
    first = carry_forward_vendor_rows(_old_payload(), _new_payload())
    second_fetch = _new_payload()
    second_fetch["fetched_at"] = "2026-12-04T00:00:00+00:00"
    second_fetch["income_statement"]["2025"]["Basic EPS"] = -0.2
    second = carry_forward_vendor_rows(first, second_fetch)

    income = second["income_statement"]
    assert income["2025"]["Basic EPS"] == -0.2
    assert income["2025"]["Diluted EPS"] == -0.15
    entries = {(row["year"], row["label"]): row for row in second[CARRY_FORWARD_KEY]}
    assert ("2025", "Basic EPS") not in entries
    assert entries[("2025", "Diluted EPS")]["source_fetched_at"] == OLD_AT


def test_new_year_without_rows_is_marked_until_vendor_returns_them():
    first = carry_forward_vendor_rows(_old_payload(), _new_payload())
    assert first[NEW_YEAR_MISSING_KEY] == [{"year": "2026", "first_fetched_at": NEW_AT}]
    assert vendor_row_status(first) == "new_year_missing"

    refetch = _new_payload()
    refetch["fetched_at"] = "2026-12-05T00:00:00+00:00"
    second = carry_forward_vendor_rows(first, refetch)
    assert second[NEW_YEAR_MISSING_KEY] == [{"year": "2026", "first_fetched_at": NEW_AT}]

    refetch["income_statement"]["2026"]["Diluted EPS"] = 0.2
    third = carry_forward_vendor_rows(second, refetch)
    assert NEW_YEAR_MISSING_KEY not in third
    assert vendor_row_status(third) == "vendor"


def test_year_already_on_file_without_rows_is_not_marked_new():
    existing = _old_payload()
    existing["income_statement"]["2026"] = {"Total Revenue": 119}
    merged = carry_forward_vendor_rows(existing, _new_payload())
    assert NEW_YEAR_MISSING_KEY not in merged
    assert vendor_row_status(merged) == "missing_after_history"
    assert NEW_YEAR_MISSING_KEY not in carry_forward_vendor_rows(None, _new_payload())


def test_carry_forward_without_previous_file_or_rows_adds_nothing():
    assert CARRY_FORWARD_KEY not in carry_forward_vendor_rows(None, _new_payload())
    assert carry_forward_vendor_rows(_old_payload(), {"ticker": "X"}) == {"ticker": "X"}
    full = carry_forward_vendor_rows(_new_payload(), _old_payload())
    assert CARRY_FORWARD_KEY not in full
    assert full["income_statement"] == _old_payload()["income_statement"]


def test_statement_fetch_writer_carries_forward(tmp_path: Path):
    (tmp_path / "financials_annual.json").write_text(json.dumps(_old_payload()), encoding="utf-8")
    write_fetched_statement(
        StatementFetch(ticker="HBR.L", payload=_new_payload(), written=None, dry_run=True),
        tmp_path,
    )
    payload = json.loads((tmp_path / "financials_annual.json").read_text(encoding="utf-8"))
    assert payload["income_statement"]["2025"]["Basic EPS"] == -0.15
    assert payload[CARRY_FORWARD_KEY]


@patch("value_investor.research.ingest.fetch_google_news_rss", return_value=[])
@patch("value_investor.research.ingest.fetch_yfinance_news", return_value=[])
@patch("value_investor.research.ingest.fetch_annual_financials")
def test_ingest_writer_carries_forward(mock_fetch, _mock_yf, _mock_google, tmp_path: Path):
    sources = tmp_path / "sources"
    sources.mkdir()
    (sources / "financials_annual.json").write_text(json.dumps(_old_payload()), encoding="utf-8")
    mock_fetch.return_value = _new_payload()
    ingest_research_sources(
        ticker="HBR.L",
        company_name="Harbour Energy",
        screening_snapshot={"ticker": "HBR.L"},
        sources_dir=sources,
        include_filings=False,
    )
    payload = json.loads((sources / "financials_annual.json").read_text(encoding="utf-8"))
    assert payload["income_statement"]["2025"]["Diluted Average Shares"] == 1_426_000_000
    assert payload["income_statement"]["2025"]["Total Revenue"] == 101
    assert {row["year"] for row in payload[CARRY_FORWARD_KEY]} == {"2024", "2025"}


def _repo_with_history(tmp_path: Path) -> tuple[Path, str, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    relative = "docs/data/research/HBR.L/sources/financials_annual.json"
    older = _old_payload()
    older["income_statement"]["2025"]["Basic EPS"] = -0.99
    _commit(repo, relative, older)
    good = _commit(repo, relative, _old_payload())
    _commit(repo, relative, _new_payload())
    return repo, relative, good


def test_backfill_restores_from_newest_version_with_rows(tmp_path: Path):
    repo, relative, good = _repo_with_history(tmp_path)
    path = repo / relative

    dry = backfill_file(path, repo=repo, apply=False)
    assert dry["status"] == "would_write"
    assert "-0.15" not in path.read_text(encoding="utf-8")

    row = backfill_file(path, repo=repo, apply=True)
    assert row["status"] == "wrote"
    assert row["restored"] == 7
    payload = json.loads(path.read_text(encoding="utf-8"))
    income = payload["income_statement"]
    assert income["2025"]["Basic EPS"] == -0.15
    assert income["2024"]["Basic EPS"] == -0.11
    assert "Basic EPS" not in income["2026"]
    assert "2021" not in income
    entries = {(r["year"], r["label"]): r for r in payload[CARRY_FORWARD_KEY]}
    assert entries[("2025", "Basic EPS")]["source_commit"] == good[:11]
    assert entries[("2025", "Basic EPS")]["source_fetched_at"] == OLD_AT

    again = backfill_file(path, repo=repo, apply=True)
    assert again["status"] == "unchanged"
    assert again["restored"] == 0


def test_backfill_cli_and_run(tmp_path: Path, capsys):
    repo, relative, _ = _repo_with_history(tmp_path)
    report = run_vendor_rows_backfill(data_dir=repo / "docs/data", repo=repo)
    assert report["summary"]["would_write"] == 1
    assert report["summary"]["rows_restored"] == 7
    assert main(["--data-dir", str(repo / "docs/data"), "--repo", str(repo), "--apply"]) == 0
    assert "HBR.L [wrote] restored 7" in capsys.readouterr().out
    assert vendor_row_status(json.loads((repo / relative).read_text())) == "missing_after_history"


def test_backfill_shallow_or_non_git_reports_history_unavailable(tmp_path: Path):
    path = tmp_path / "docs/data/research/HBR.L/sources/financials_annual.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(_new_payload()), encoding="utf-8")
    assert backfill_file(path, repo=tmp_path, apply=True)["status"] == "history_unavailable"


def test_backfill_shallow_clone_restores_only_from_reachable_versions(tmp_path: Path):
    repo, relative, _ = _repo_with_history(tmp_path)
    clone = tmp_path / "clone"
    subprocess.run(
        ["git", "clone", "--depth", "1", f"file://{repo}", str(clone)],
        check=True,
        capture_output=True,
        env=_GIT_ENV,
    )
    report = run_vendor_rows_backfill(data_dir=clone / "docs/data", repo=clone, apply=True)
    assert report["history"] == "shallow"
    assert report["summary"]["unchanged"] == 1
    assert report["summary"]["rows_restored"] == 0


def test_vendor_row_status_classes():
    assert vendor_row_status(_old_payload()) == "vendor"
    carried = carry_forward_vendor_rows(_old_payload(), _new_payload())
    carried["income_statement"].pop("2026")
    carried.pop(NEW_YEAR_MISSING_KEY)
    assert vendor_row_status(carried) == "carried_forward"
    assert vendor_row_status(_new_payload()) == "missing_after_history"
    assert vendor_row_status({"income_statement": {"2025": {"Total Revenue": 1}}}) == (
        "never_reported"
    )
    assert vendor_row_status({}) == "no_statement"


def _write(root: Path, ticker: str, payload: dict) -> None:
    path = root / "research" / ticker / "sources" / "financials_annual.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def test_ops_finding_info_when_only_carried_and_warn_when_new_year_missing(tmp_path: Path):
    carried = carry_forward_vendor_rows(_old_payload(), _new_payload())
    carried["income_statement"].pop("2026")
    carried.pop(NEW_YEAR_MISSING_KEY)
    _write(tmp_path, "AAPL", _old_payload())
    _write(tmp_path, "HBR.L", carried)
    _write(tmp_path, "TRUST.L", {"income_statement": {"2025": {"Total Revenue": 1}}})
    _write(tmp_path, "AUTO.L", _new_payload())

    findings = check_vendor_per_share_rows(data_dir=tmp_path)
    assert len(findings) == 1
    assert findings[0].title == OPS_TITLE
    assert findings[0].severity == "info"
    assert findings[0].auto_fixable is False
    assert "carried-forward rows only on 1 (HBR.L)" in findings[0].summary
    assert "earlier years with them): 1;" in findings[0].summary

    _write(tmp_path, "TSCO.L", carry_forward_vendor_rows(_old_payload(), _new_payload()))
    findings = check_vendor_per_share_rows(data_dir=tmp_path)
    assert findings[0].severity == "warn"
    assert "without them on 1 (TSCO.L)" in findings[0].summary


def test_ops_finding_silent_when_all_vendor():
    summary = summarize_vendor_rows([])
    assert ops_findings_from_vendor_rows(summary) == []


def _xbrl_filled(payload: dict, year: str, value: float) -> dict:
    filled = json.loads(json.dumps(payload))
    filled["income_statement"][year]["Basic EPS"] = value
    filled["filled_from_xbrl"] = [
        {"year": year, "label": "Basic EPS", "value": value, "basis": "xbrl_tagged"}
    ]
    return filled


def test_vendor_row_status_does_not_count_xbrl_fill_as_vendor():
    merged = carry_forward_vendor_rows(_old_payload(), _new_payload())
    filled = _xbrl_filled(merged, "2026", 0.3)
    assert vendor_row_status(filled) == "filled_from_xbrl"
    summary = summarize_vendor_rows([])
    assert summary["counts"]["filled_from_xbrl"] == 0


def test_backfill_never_restores_an_xbrl_fill_from_history(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    relative = "docs/data/research/HBR.L/sources/financials_annual.json"
    _commit(repo, relative, _xbrl_filled(_new_payload(), "2026", 0.3))
    _commit(repo, relative, _new_payload())
    path = repo / relative
    backfill_file(path, repo=repo, apply=True)
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert "Basic EPS" not in payload["income_statement"]["2026"]
    assert all(row["year"] != "2026" for row in payload.get(CARRY_FORWARD_KEY) or [])
