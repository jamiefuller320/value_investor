"""Annual basic EPS from results-announcement text — readings, checks, fill, run."""

from __future__ import annotations

import json
from pathlib import Path

from value_investor.research import results_text_eps as rt
from value_investor.research import xbrl_annual_eps as xe

PAF_TEXT = (
    "Highlights Earnings per share (EPS) up 145.8% to US 17.60 cents per share "
    "(FY25: US 7.16 cents per share) Net debt fell"
)
KGH_TEXT = (
    "Earnings per share (EPS) Basic EPS in the period decreased by 39% to 5.40p per "
    "share (FY25: 8.83p per share)."
)
BTRW_TEXT = (
    "Adjusted basic earnings per share before the impact of PPA adjustments (pence) "
    "28.5 32.1 Basic earnings per share (pence) 17.1 13.6 Net cash 772.8 772.6"
)
US_CENTS_TABLE_TEXT = (
    "Per share information for the year from total operations (US cents)1 22\n"
    "Basic earnings per ordinary share N 529 514\n"
    "Diluted earnings per ordinary share N 523 511"
)
PENCE_TABLE_TEXT = (
    "Per share information (pence)\n"
    "Basic earnings per ordinary share 2372 2169\n"
)
HEADLINE_EPS_PRESS_TEXT = (
    "Earnings Per Share in decline of -19% to €5.85. "
    "Group share of Net Profit from Recurring Operations was €1,476m."
)


def _sources(tmp_path: Path, income: dict, balance: dict | None = None, bodies=()) -> Path:
    sources = tmp_path / "sources"
    (sources / "filings" / "bodies").mkdir(parents=True)
    payload = {"ticker": "T.L", "income_statement": income, "balance_sheet": balance or {}}
    (sources / rt.FINANCIALS_FILENAME).write_text(json.dumps(payload), encoding="utf-8")
    for i, text in enumerate(bodies):
        (sources / "filings" / "bodies" / f"b{i}.txt").write_text(text, encoding="utf-8")
    return sources


def _paf_income(**latest) -> dict:
    return {
        "2026": {"Total Revenue": 1.0, "Net Income Common Stockholders": 357.2e6, **latest},
        "2025": {"Basic EPS": 0.0716, "Basic Average Shares": 2.0272e9},
    }


def test_readings_cover_sentence_and_table_row_in_major_units():
    paf = rt.readings(PAF_TEXT)
    assert [(r["kind"], r["current"], r["prior"]) for r in paf] == [("sentence", 0.176, 0.0716)]
    assert rt.readings(KGH_TEXT)[0]["current"] == 0.054
    btrw = rt.readings(BTRW_TEXT)
    assert [(r["kind"], r["current"], r["prior"]) for r in btrw] == [("table_row", 0.171, 0.136)]
    us_cents = rt.readings(US_CENTS_TABLE_TEXT)
    assert us_cents[0]["kind"] == "minor_unit_header_table"
    assert us_cents[0]["current"] == 5.29 and us_cents[0]["prior"] == 5.14
    pence = rt.readings(PENCE_TABLE_TEXT)
    assert pence[0]["kind"] == "minor_unit_header_table"
    assert pence[0]["current"] == 23.72 and pence[0]["prior"] == 21.69
    assert rt.readings(HEADLINE_EPS_PRESS_TEXT) == []


def test_readings_skip_adjusted_headline_and_diluted_labels():
    for text in (
        "Headline earnings per share up to 20.1p per share (FY25: 18.0p per share)",
        "Adjusted earnings per share of 30.0p (2025: 28.0p)",
        "Diluted earnings per share (pence) 17.0 13.5",
    ):
        assert rt.readings(text) == []


def test_validate_needs_prior_match_and_estimate_within_tolerance():
    reading = {"current": 0.176, "prior": 0.0716}
    assert rt.validate(reading, prior_eps=0.0716, estimate=0.17) == (0.176, 1.0)
    assert rt.validate(reading, prior_eps=0.09, estimate=0.17) is None
    half_year = {"current": 0.08, "prior": 0.0716}
    assert rt.validate(half_year, prior_eps=0.0716, estimate=0.176) is None
    assert rt.validate(reading, prior_eps=7.16, estimate=0.176) == (17.6, 100.0)


def test_refresh_writes_validated_reading_and_fill_is_labelled(tmp_path: Path):
    sources = _sources(tmp_path, _paf_income(), bodies=[PAF_TEXT, "Unrelated text"])
    out = rt.refresh_results_text_eps(sources, ["2026"])
    assert out["filled_years"] == ["2026"]
    stored = rt.load_results_text_eps(sources)["annual"]["2026"]
    assert stored["value"] == 0.176 and stored["body"] == "b0.txt"
    assert "FY25: US 7.16 cents" in stored["quote"]

    financials = json.loads((sources / rt.FINANCIALS_FILENAME).read_text(encoding="utf-8"))
    filled = xe.apply_xbrl_eps_fills(financials, xe.load_xbrl_eps_source(sources))
    assert filled["income_statement"]["2026"]["Basic EPS"] == 0.176
    assert filled[xe.FILL_KEY][0]["basis"] == xe.BASIS_RESULTS_TEXT
    assert xe.latest_year_eps_source(filled)["source"] == "results_text"
    assert xe.years_missing_eps(filled) == ["2026"]
    assert "Basic EPS" not in xe.strip_xbrl_fills(filled)["income_statement"]["2026"]


def test_vendor_and_xbrl_values_win_over_results_text(tmp_path: Path):
    sources = _sources(tmp_path, _paf_income(), bodies=[PAF_TEXT])
    rt.refresh_results_text_eps(sources, ["2026"])
    text = xe.load_xbrl_eps_source(sources)
    vendor = xe.apply_xbrl_eps_fills({"income_statement": _paf_income(**{"Basic EPS": 0.17})}, text)
    assert vendor["income_statement"]["2026"]["Basic EPS"] == 0.17
    assert xe.FILL_KEY not in vendor
    both = {**text, "annual": {"2026": {"basic_eps": 0.1755, "currency": None}}}
    tagged = xe.apply_xbrl_eps_fills({"income_statement": _paf_income()}, both)
    assert tagged["income_statement"]["2026"]["Basic EPS"] == 0.1755
    assert {e["basis"] for e in tagged[xe.FILL_KEY]} == {xe.BASIS_TAGGED}


def test_disagreeing_readings_and_missing_estimate_are_skipped(tmp_path: Path):
    other = PAF_TEXT.replace("17.60", "15.90")
    sources = _sources(tmp_path, _paf_income(), bodies=[PAF_TEXT, other])
    out = rt.refresh_results_text_eps(sources, ["2026"])
    assert out["filled_years"] == []
    assert out["skipped"]["2026"]["reason"] == "readings_disagree"

    income = _paf_income()
    income["2026"].pop("Net Income Common Stockholders")
    sources = _sources(tmp_path / "b", income, bodies=[PAF_TEXT])
    assert rt.refresh_results_text_eps(sources, ["2026"])["skipped"]["2026"] == {
        "reason": "no_net_income_estimate"
    }


def test_unchanged_refresh_does_not_rewrite_and_empty_need_removes_file(tmp_path: Path):
    sources = _sources(tmp_path, _paf_income(), bodies=[PAF_TEXT])
    rt.refresh_results_text_eps(sources, ["2026"])
    path = sources / rt.SOURCE_FILENAME
    first = path.read_text(encoding="utf-8")
    rt.refresh_results_text_eps(sources, ["2026"])
    assert path.read_text(encoding="utf-8") == first
    rt.refresh_results_text_eps(sources, [])
    assert not path.exists()


def test_run_pass_fills_from_results_text_without_xbrl(tmp_path: Path):
    sources = _sources(tmp_path, _paf_income(), bodies=[PAF_TEXT])
    meta = xe._refresh_results_text(sources)
    assert meta == {"changed": True, "filled": 1}
    written = json.loads((sources / rt.FINANCIALS_FILENAME).read_text(encoding="utf-8"))
    assert written["income_statement"]["2026"]["Basic EPS"] == 0.176
    assert xe._refresh_results_text(sources) == {"changed": False, "filled": 1}
