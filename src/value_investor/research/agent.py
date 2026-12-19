"""Cursor agent prompts for deep research and weekly updates."""

from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cursor_sdk import Agent, AgentOptions, CursorAgentError, LocalAgentOptions

from value_investor.agent_usage import record_agent_usage
from value_investor.research.document import (
    ResearchDocument,
    parse_research_sections,
    unresolved_questions,
)
from value_investor.research.verdict import parse_research_verdict, parse_risk_tags
from value_investor.summary import CompanyReport


def _screen_signal_label(signal: str) -> str:
    labels = {
        "strong_buy": "strong buy",
        "buy": "buy",
    }
    return labels.get(signal, signal.replace("_", " "))


RATIONALE_MAX_CHARS = 240
STRUCTURED_VERDICT_MODES = frozenset(
    {"structured_verdict", "structured_verdict_update", "structured_verdict_gap_fill"}
)

_RESEARCH_WORKER_MARKER = "You are a **research worker**"
_POINT_IN_TIME_RULE_MARKER = "Point-in-time rule:"


def point_in_time_memo_discipline(*, as_of_date: str) -> str:
    """Memo agent rule: no hindsight beyond supplied sources as of the run date."""
    return (
        f"Point-in-time rule: base every statement only on the files supplied for this "
        f"memo, as of {as_of_date}. Do not use knowledge of events, prices, results or "
        f"news after that date, or from outside the supplied files. If something material "
        f"is not in the files, say it is unknown rather than filling it in."
    )


def append_point_in_time_memo_discipline(
    prompt: str,
    *,
    as_of_date: str | None = None,
) -> str:
    """Append the point-in-time rule once (used for all memo agent sends)."""
    if _POINT_IN_TIME_RULE_MARKER in prompt:
        return prompt
    run_date = as_of_date or datetime.now(UTC).strftime("%Y-%m-%d")
    block = point_in_time_memo_discipline(as_of_date=run_date)
    return f"{prompt.rstrip()}\n\n{block}"


def filing_extraction_discipline() -> str:
    """Mandatory annual/interim filing extracts for director–worker and memo prompts."""
    return """When reading annual or interim filing bodies (results, trading updates, 10-K/10-Q):
- Split **continuing** versus **discontinued**, **held-for-sale**, and **exceptional** lines — do not blend into one revenue/EPS/FCF series.
- Capture **deal terms** when present: buyer, structure (carve-out vs whole-company sale), headline/value, expected close, longstop, and material conditions (CMA/regulatory).
- Capture **guidance**: management outlook ranges, revisions, and whether guidance is group-wide or segment-specific.
- Reconcile **free cash flow versus dividend cover** using filing/cash-flow statement figures (operating cash, capex, company-adjusted FCF if disclosed) against ordinary dividends paid — report **dual cover** explicitly (statutory OCF−CapEx vs net/management FCF); do not conflate the two definitions.
- State **reporting currency** and whether figures are statutory, adjusted, or pro-forma; note FX translation if material."""


def screen_filing_reconciliation_discipline() -> str:
    """Reconcile quantitative screen snapshot inputs against filing-derived figures."""
    return """When `screening_snapshot.json` is present, reconcile it against filing bodies — do not treat Yahoo/TTM screen metrics as filing-aligned:
- Compare screen FCF, yield, earnings growth, and dividend-family model passes to filing-derived figures; label periods when they diverge.
- When dividend-family screens pass but filing FCF/dividend cover is below 1.0× (or an interim dividend cut is flagged), state the tension explicitly in evidence and verdict rationale.
- If the snapshot shows `adjusted_signal` below the raw screen signal, explain which overlay tensions remain open after your review."""


def sec_companyfacts_source_line(sources_dir: Path, *, bullet: bool = True) -> str:
    """Prompt line for ``sec_companyfacts.json`` (empty when the file is absent)."""
    from value_investor.research.sec_companyfacts import SOURCE_FILENAME

    path = sources_dir / SOURCE_FILENAME
    if not path.exists():
        return ""
    if bullet:
        return (
            f"\n- `{path.resolve()}` — SEC XBRL annual cash-flow facts as filed "
            "(operating cash flow, PP&E capex, dividends paid, with form and filed date). "
            "Cite these over Yahoo for statutory OCF−CapEx and dividend cover."
        )
    return f"\nSEC filed cash-flow facts (XBRL; prefer over Yahoo): {path.resolve()}"


def news_extraction_discipline(*, ticker: str, company_name: str) -> str:
    """Mandatory news-manifest digest rules for director–worker news tasks."""
    lines = [
        "When digesting `news_manifest.json` headlines:",
        "- Classify M&A headlines as **carve-out / asset sale** versus **full takeover of the listed parent**; do not treat them as equivalent for thesis or residual-equity risk.",
        "- Prefer corporate/regulatory/strategy items over entertainment or programming gossip.",
    ]
    if ticker.upper() == "ITV.L" or "itv plc" in company_name.lower():
        lines.append(
            "- For ITV plc (ITV.L): ignore **ITV-the-broadcaster** entertainment noise "
            "(shows, ratings, presenters, schedule) unless it materially changes ad revenue "
            "guidance or corporate strategy; prioritise Sky/Comcast deal, CMA, dividend, "
            "Studios stub, and cash-return mechanics."
        )
    return "\n".join(lines)


def worker_task_extraction_rules(
    task_type: str,
    *,
    ticker: str = "",
    company_name: str = "",
) -> str:
    """Task-type-specific extraction appendix for Composer research workers."""
    normalized = (task_type or "summarize_filing_body").strip().lower()
    if normalized == "digest_news_manifest":
        return news_extraction_discipline(ticker=ticker, company_name=company_name)
    if normalized == "summarize_filing_body":
        return filing_extraction_discipline()
    return ""


def _augment_research_worker_prompt(prompt: str) -> str:
    """Append extraction rules to director–worker prompts (built in director_worker.py)."""
    if _RESEARCH_WORKER_MARKER not in prompt:
        return prompt
    task_type = "summarize_filing_body"
    match = re.search(r"^Task type:\s*(\S+)", prompt, re.MULTILINE)
    if match:
        task_type = match.group(1)
    ticker = ""
    company_name = ""
    identity = re.search(
        r"research worker\*\* on (.+?) \(([A-Z0-9]{1,5}(?:\.[A-Z]{1,2})?)\)",
        prompt,
    )
    if identity:
        company_name = identity.group(1).strip()
        ticker = identity.group(2).strip()
    appendix = worker_task_extraction_rules(task_type, ticker=ticker, company_name=company_name)
    if not appendix or appendix in prompt:
        return prompt
    return f"{prompt.rstrip()}\n\n{appendix}"


def clip_rationale(value: str | None, *, limit: int = RATIONALE_MAX_CHARS) -> str | None:
    """Clip research rationale to the Phase B / Phase C freeze budget."""
    if value is None:
        return None
    text = " ".join(str(value).split()).strip()
    if not text:
        return None
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 3)].rstrip() + "..."


_MEMO_STATUS_SUGGESTION = re.compile(
    r"(?i)(?:^updated\s+(?:in|memo)|^the\s+memo\s+at|memo\s+saved\s+to|"
    r"^also\s+written\s+to|has\s+been\s+updated|memo updated at).*research\.md"
)
_MEMO_PATH_IS_UPDATED = re.compile(
    r"(?i)[`\"']?output/research/[^`\"']*research\.md[`\"']?\s+is updated\b"
)


def is_actionable_research_model_suggestion(text: str) -> bool:
    """Return False for memo save/status lines agents sometimes emit as faux suggestions."""
    from value_investor.research.gap_fill import apply_engineering_tasks_suggestion_filter_patch

    apply_engineering_tasks_suggestion_filter_patch()

    cleaned = str(text or "").strip()
    if not cleaned or cleaned == "--":
        return False
    if _MEMO_STATUS_SUGGESTION.search(cleaned):
        return False
    if _MEMO_PATH_IS_UPDATED.search(cleaned):
        return False
    if re.search(r"(?i)^updated in [`\"]?output/research/", cleaned):
        return False
    if re.search(r"(?i)research\.md", cleaned) and re.search(
        r"(?i)updated with these sections",
        cleaned,
    ):
        return False
    return True


def research_model_suggestions_discipline() -> str:
    """Prompt rule: research-model bullets must be pipeline work, not memo status."""
    return (
        "Never emit memo save paths, version bumps, 'updated in research.md', "
        "'is updated with these sections', or 'also written to …/research.md' status lines — "
        "only concrete ingest/prompt/scoring/coverage/ops pipeline improvements."
    )


def gap_fill_ch_refetch_discipline(*, require_margin_secured_series: bool) -> str:
    """Prompt rules after a Companies House body refetch during gap-fill."""
    lines = [
        "Companies House refetch discipline (this pass fetched new CH bodies):",
        "- Cite specific `filings/bodies/ch_*.txt` paths (or "
        "`ch_annual_year_in_numbers.json`) in GAP FILL UPDATE Evidence when used.",
    ]
    if require_margin_secured_series:
        lines.append(
            "- At least three CH annual bodies expose ``YYYY in numbers`` margin and secured "
            "workload tables — you MUST quote a multi-year series (≥3 fiscal years) of "
            "adjusted operating margin % and secured-workload÷revenue ratio in GAP FILL UPDATE "
            "and FINANCIAL REVIEW, with year labels and source paths; do not rely on "
            "screen/Yahoo alone for cyclical/backlog judgement."
        )
    return "\n".join(lines)


_CALL63_BLOCK = """Call63: strong_outperform | outperform | inline | underperform | strong_underperform
Your expected total return for this share over the next 63 trading sessions from today, relative to an equal-weight basket of the buy-tier names in its own market. Use inline when you have no view. Make a fresh call each time; do not copy the prior call unless your view is unchanged."""


def _structured_verdict_block(signal_label: str) -> str:
    return f"""RESEARCH VERDICT
Structured conviction overlay for the quantitative screen (does not replace the screen signal).
Use EXACTLY these lines:
Verdict: accumulate | neutral | caution | pass
Risk: low | medium | high
Confidence: 0.00–1.00 (decimal, e.g. 0.75)
{_CALL63_BLOCK}
Rationale: One sentence (≤{RATIONALE_MAX_CHARS} chars) on whether research confirms, is neutral on, or weakens the {signal_label} case.
RiskTags: regulatory | cyclical | governance | pension | competitive | liquidity | leverage | customer_concentration | key_person | litigation | accounting | other
(Pick zero or more allowed tags as a comma-separated RiskTags line.)"""


def _structured_verdict_prompt(
    *,
    ticker: str,
    company_name: str,
    sources_dir: Path,
    screen_signal: str = "strong_buy",
) -> str:
    signal_label = _screen_signal_label(screen_signal)
    filings_index = sources_dir / "filings" / "filings_index.json"
    filings_bodies = sources_dir / "filings" / "bodies"
    return f"""You are producing a structured research verdict for {company_name} ({ticker}).

The quantitative screen currently rates this name as a {signal_label}.

Read the source files in: {sources_dir.resolve()}

Primary regulatory filings:
- `{filings_index.resolve()}`
- `{filings_bodies.resolve()}/`{sec_companyfacts_source_line(sources_dir)}

Secondary / context only:
- `financials_annual.json` (Yahoo fallback — say when used)
- `screening_snapshot.json`
- `news_manifest.json`
- `macro_context.json` (colour only — do not override the screen)

Do NOT write EXECUTIVE SUMMARY, INVESTMENT THESIS, FINANCIAL REVIEW, RISKS AND RED FLAGS, or NEWS HIGHLIGHTS sections.

Write ONLY:

{_structured_verdict_block(signal_label)}

Rules:
- UK English, concise professional tone.
- Do not invent numbers or filing language.
- Prefer unresolved / lower confidence over false certainty when sources are thin.
- Do not give buy/sell price targets.
- Prefer filings over Yahoo for figures.

{screen_filing_reconciliation_discipline()}
"""


def _structured_verdict_update_prompt(
    *,
    ticker: str,
    company_name: str,
    sources_dir: Path,
    news_batch_path: Path,
    existing_markdown_path: Path,
    screen_signal: str = "strong_buy",
    prior_verdict: str | None = None,
    prior_risk_tags: list[str] | None = None,
    open_questions: list[str] | None = None,
) -> str:
    signal_label = _screen_signal_label(screen_signal)
    tags_block = ", ".join(prior_risk_tags or []) or "(none recorded)"
    questions = open_questions or []
    if questions:
        numbered = "\n".join(f"{idx}. {q}" for idx, q in enumerate(questions, start=1))
    else:
        numbered = "(none)"
    return f"""You are refreshing the structured research verdict for {company_name} ({ticker}).

Screen signal: {signal_label}
Prior verdict: {prior_verdict or "unknown"}
Prior risk tags: {tags_block}

Existing memo (may be slim or legacy essay): {existing_markdown_path.resolve()}
Sources: {sources_dir.resolve()}
News batch: {news_batch_path.resolve()}

Open questions (if any):
{numbered}

Do NOT rewrite essay sections. Write ONLY:

WEEKLY UPDATE
≤3 short lines on what changed (or "No material change.").

{_structured_verdict_block(signal_label)}

Rules:
- UK English; do not invent filing language.
- Prefer unresolved over false confidence when sources are thin.
- Keep Rationale ≤{RATIONALE_MAX_CHARS} characters.
"""


def _structured_verdict_gap_fill_prompt(
    *,
    ticker: str,
    company_name: str,
    sources_dir: Path,
    existing_markdown_path: Path,
    open_questions: list[str],
    screen_signal: str = "strong_buy",
    extra_evidence_discipline: str = "",
) -> str:
    signal_label = _screen_signal_label(screen_signal)
    numbered = "\n".join(
        f"{idx}. {question}" for idx, question in enumerate(open_questions, start=1)
    )
    source_map = sources_dir / "gap_fill_source_map.json"
    return f"""You are closing qualitative gaps with a structured verdict only for {company_name} ({ticker}).

Screen signal: {signal_label}
Existing memo: {existing_markdown_path.resolve()}
Source map: {source_map.resolve()}
Filings index: {(sources_dir / "filings" / "filings_index.json").resolve()}
Filing bodies: {(sources_dir / "filings" / "bodies").resolve()}{sec_companyfacts_source_line(sources_dir, bullet=False)}

Open questions:
{numbered or "1. Resolve the qualitative risks highlighted for this name."}

Do NOT rewrite FINANCIAL REVIEW or RISKS essay sections.

Write ONLY:

GAP FILL UPDATE
For EACH open question:
Q: <question text>
Status: resolved | partially_resolved | unresolved
Evidence: one or two sentences citing sources (or say still missing).
SourcesTried: ladder steps inspected
NextSources: concrete next sources or "none"

{_structured_verdict_block(signal_label)}

RESEARCH MODEL SUGGESTIONS
0–5 bullets:
- area: ingest | priority: high | suggestion: …
Allowed areas: ingest, prompt, scoring, coverage, ops.
{research_model_suggestions_discipline()}

Rules: UK English; do not invent numbers; prefer unresolved over false confidence.
{extra_evidence_discipline}
{screen_filing_reconciliation_discipline()}
"""


def _initial_prompt(
    *,
    ticker: str,
    company_name: str,
    sources_dir: Path,
    screen_signal: str = "strong_buy",
) -> str:
    signal_label = _screen_signal_label(screen_signal)
    filings_index = sources_dir / "filings" / "filings_index.json"
    filings_bodies = sources_dir / "filings" / "bodies"
    return f"""You are an equity research analyst writing a deep first-pass memo on {company_name} ({ticker}).

The quantitative screen currently rates this name as a {signal_label}.

Read the source files in: {sources_dir.resolve()}

Primary regulatory filings (preferred for FINANCIAL REVIEW — keep separate from Yahoo):
- `{filings_index.resolve()}` — catalog with period labels: annual, interim, or other
  (UK RNS, US SEC EDGAR 10-K/10-Q/8-K, ASX announcements, or Euro results discovery —
  see `regime` in the index)
- `{filings_bodies.resolve()}/` — plain-text extracts of filing bodies when downloadable{sec_companyfacts_source_line(sources_dir)}

Secondary / context only (do not mix into a blended number set):
- `financials_annual.json` — Yahoo annual statements (and cached quarterly income). Use only when filing bodies lack the figure you need, and say you fell back to Yahoo.
- `screening_snapshot.json` — quantitative value screen output (models passed, metrics, timing)
- `news_manifest.json` — up to one year of news headlines from yfinance and Google News RSS
- `macro_context.json` — offline market-regime markers (rates/FX/index proxies). Optional colour only —
  do **not** use macro to auto-veto, reweight, or override the quantitative screen signal.

Write a research memo with EXACTLY these plain-text section headings:

EXECUTIVE SUMMARY
3–5 sentences: investment case, valuation hook, and key debate.

INVESTMENT THESIS
Why this is a {signal_label} for a value investor. Tie quantitative screen results to business quality.

FINANCIAL REVIEW
Analyse the financial trend using primary filings first.
Cover both annual results (annual report / 10-K) and interim (half-year / 10-Q / trading update) releases when present in `filings_index.json`.
Cite figures from filing body extracts under `filings/bodies/` when available; otherwise cite `financials_annual.json` and state the fallback explicitly.
Do not invent numbers. Note gaps if interim or annual filings are missing from the index.
{filing_extraction_discipline()}

RISKS AND RED FLAGS
Regulatory, cyclical, governance, pension, or competitive risks not fully captured by screens.
Use filing language (going concern, contingencies, covenants) when present in bodies.
End the section with EXACTLY one line of machine tags (comma-separated; pick from the allowed set):
RiskTags: regulatory | cyclical | governance | pension | competitive | liquidity | leverage | customer_concentration | key_person | litigation | accounting | other

NEWS HIGHLIGHTS
Summarise material news from the past year: strategy shifts, management changes, regulatory actions, M&A.
Cite article titles/dates from the manifest. Flag if news coverage is thin.
{news_extraction_discipline(ticker=ticker, company_name=company_name)}

RESEARCH VERDICT
Structured conviction overlay for the quantitative screen (does not replace the screen signal).
Use EXACTLY these lines:
Verdict: accumulate | neutral | caution | pass
Risk: low | medium | high
Confidence: 0.00–1.00 (decimal, e.g. 0.75)
{_CALL63_BLOCK}
Rationale: One sentence on whether deep research confirms, is neutral on, or weakens the {signal_label} case.

Rules:
- UK English, concise professional tone.
- Do not give buy/sell price targets.
- If a source is missing data, say so explicitly.
- Prefer unresolved over false confidence when filings or figures are thin —
  verify-before-trade packs surface these gaps; do not invent certainty.
- Prefer one consistent primary source for each figure (filings over Yahoo).
"""


def _weekly_update_prompt(
    *,
    ticker: str,
    company_name: str,
    sources_dir: Path,
    news_batch_path: Path,
    existing_markdown_path: Path,
    screen_signal: str = "strong_buy",
    prior_risks: str = "",
    open_questions: list[str] | None = None,
    prior_risk_tags: list[str] | None = None,
) -> str:
    signal_label = _screen_signal_label(screen_signal)
    risks_block = (prior_risks or "").strip() or "(none recorded)"
    tags_block = ", ".join(prior_risk_tags or []) or "(none recorded)"
    questions = open_questions or []
    if questions:
        numbered = "\n".join(
            f"{idx}. {question}" for idx, question in enumerate(questions, start=1)
        )
    else:
        numbered = "None — no open questions on file."
    return f"""You are updating an existing research memo on {company_name} ({ticker}).

The quantitative screen currently rates this name as a {signal_label}.

Existing memo: {existing_markdown_path.resolve()}
New news batch since last update: {news_batch_path.resolve()}
Full news archive: {(sources_dir / "news_manifest.json").resolve()}
Primary filings index (annual + interim; RNS / SEC / ASX / Euro): {(sources_dir / "filings" / "filings_index.json").resolve()}
Filing body extracts (if any): {(sources_dir / "filings" / "bodies").resolve()}{sec_companyfacts_source_line(sources_dir, bullet=False)}
Yahoo financials (secondary only): {(sources_dir / "financials_annual.json").resolve()}
Macro regime context (optional colour only — not a scoring input): {(sources_dir / "macro_context.json").resolve()}

Prior RISKS AND RED FLAGS (carry forward; update if news/filings change them):
{risks_block}

Prior RiskTags: {tags_block}

Unresolved / partially resolved open questions from prior gap-fill:
{numbered}

Write ONE section with the heading exactly as shown:

WEEKLY UPDATE
Summarise any new information from the news batch and any new/changed annual or interim filings (10-K/10-Q, RNS, ASX, or Euro results), and whether it changes the thesis, risks, or timing.
For new filings, apply the same discipline as FINANCIAL REVIEW: continuing vs discontinued/held-for-sale splits, deal terms, guidance revisions, filing-based FCF vs dividend cover, and reporting currency.
For the news batch, separate carve-out/asset-sale headlines from full-parent takeover stories; ignore broadcaster entertainment noise unrelated to corporate fundamentals (see news rules for ITV.L if applicable).
You may briefly note macro_context.json as background colour if relevant; do not let macro alone change the RESEARCH VERDICT.
If nothing material changed, say so in 2–3 sentences.
Reference article/filing titles and dates where relevant.
Do not repeat the full prior memo.
If open questions are listed above, explicitly state for EACH whether this week's news/filings
resolved it, left it open, or had no bearing — use the mini-block format:
Q: <question text>
Status: resolved | partially_resolved | unresolved
Evidence: one or two sentences (or "no bearing this week")
When risks change, note which items changed. If RiskTags should change, end with:
RiskTags: … (same allowed set as the prior memo)

Then add a RESEARCH VERDICT section (revise conviction only if material news changes the investment case; otherwise repeat the prior verdict unchanged):

RESEARCH VERDICT
Use EXACTLY these lines:
Verdict: accumulate | neutral | caution | pass
Risk: low | medium | high
Confidence: 0.00–1.00 (decimal, e.g. 0.75)
{_CALL63_BLOCK}
Rationale: One sentence on whether this week's news confirms, is neutral on, or weakens the {signal_label} case.
"""


def _run_agent_prompt(
    *,
    prompt: str,
    api_key: str,
    model: str,
    cwd: str | None,
    agent_id: str | None = None,
    as_of_date: str | None = None,
    job: str = "research_agent",
    ticker: str | None = None,
    pool: str | None = None,
    capture: dict[str, Any] | None = None,
) -> tuple[str, str | None]:
    """Send one prompt. ``capture``, when given, receives the sent prompt, raw text,
    wall-clock seconds and the recorded usage row (tokens, cost)."""
    options = AgentOptions(
        api_key=api_key,
        model=model,
        local=LocalAgentOptions(cwd=cwd or os.getcwd()),
    )
    agent: Agent
    if agent_id:
        try:
            agent = Agent.resume(agent_id, options)
        except CursorAgentError:
            agent = Agent.create(options)
    else:
        agent = Agent.create(options)

    effective_prompt = append_point_in_time_memo_discipline(
        _augment_research_worker_prompt(prompt),
        as_of_date=as_of_date,
    )
    result = None
    started = time.monotonic()
    if capture is not None:
        capture["prompt"] = effective_prompt
    try:
        result = agent.send(effective_prompt).wait()
    except CursorAgentError as err:
        raise RuntimeError(f"Agent run failed: {err.message}") from err
    finally:
        run_id = getattr(result, "id", None) if result is not None else None
        usage_row = record_agent_usage(
            agent,
            job=job,
            model=model,
            run_id=run_id if isinstance(run_id, str) else None,
            ticker=ticker,
            pool=pool,
        )
        if capture is not None:
            capture["latency_seconds"] = round(time.monotonic() - started, 3)
            capture["usage"] = usage_row
        try:
            agent.close()
        except CursorAgentError:
            pass

    if result is None or result.result is None:
        raise RuntimeError("Agent returned empty research output")

    text = result.result.strip()
    if capture is not None:
        capture["raw_text"] = text
    return text, agent.agent_id


def run_initial_research_agent(
    *,
    report: CompanyReport,
    sources_dir: Path,
    api_key: str,
    model: str = "composer-2.5",
    cwd: str | None = None,
    structured: bool = True,
    job: str = "research_memo",
    pool: str | None = None,
    as_of_date: str | None = None,
    prompt_appendix: str | None = None,
    capture: dict[str, Any] | None = None,
) -> tuple[ResearchDocument, str | None]:
    """Create a research document. Default Phase B: structured verdict only.

    ``prompt_appendix`` is added after the production prompt (before the
    point-in-time rule); ``as_of_date`` pins that rule's date. Both default off.
    """
    if structured:
        prompt = _structured_verdict_prompt(
            ticker=report.ticker,
            company_name=report.name,
            sources_dir=sources_dir,
            screen_signal=report.signal,
        )
        mode = "structured_verdict"
    else:
        prompt = _initial_prompt(
            ticker=report.ticker,
            company_name=report.name,
            sources_dir=sources_dir,
            screen_signal=report.signal,
        )
        mode = "initial"
    if prompt_appendix:
        prompt = f"{prompt.rstrip()}\n\n{prompt_appendix.strip()}\n"
    optional: dict[str, Any] = {}
    if as_of_date is not None:
        optional["as_of_date"] = as_of_date
    if capture is not None:
        optional["capture"] = capture
    text, agent_id = _run_agent_prompt(
        prompt=prompt,
        api_key=api_key,
        model=model,
        cwd=cwd,
        job=job,
        ticker=report.ticker,
        pool=pool,
        **optional,
    )
    sections = parse_research_sections(text)
    verdict_fields = parse_research_verdict(sections.get("research_verdict", ""))
    if not verdict_fields.get("research_verdict"):
        raise RuntimeError(
            f"Structured research for {report.ticker} missing parseable research_verdict"
        )
    risk_tags = (
        parse_risk_tags(sections.get("risks_and_flags", ""))
        or parse_risk_tags(sections.get("research_verdict", ""))
        or parse_risk_tags(text)
    )
    now = datetime.now(UTC).isoformat()
    if structured:
        executive_summary = ""
        investment_thesis = ""
        financial_review = ""
        risks_and_flags = ""
        news_highlights = ""
    else:
        executive_summary = sections["executive_summary"]
        investment_thesis = sections["investment_thesis"]
        financial_review = sections["financial_review"]
        risks_and_flags = sections["risks_and_flags"]
        news_highlights = sections["news_highlights"]
    doc = ResearchDocument(
        ticker=report.ticker,
        name=report.name,
        signal=report.signal,
        version=1,
        created_at=now,
        updated_at=now,
        mode=mode,
        executive_summary=executive_summary,
        investment_thesis=investment_thesis,
        financial_review=financial_review,
        risks_and_flags=risks_and_flags,
        news_highlights=news_highlights,
        research_verdict=verdict_fields["research_verdict"],  # type: ignore[arg-type]
        research_risk_level=verdict_fields["research_risk_level"],  # type: ignore[arg-type]
        research_confidence=verdict_fields["research_confidence"],  # type: ignore[arg-type]
        research_call_63=verdict_fields.get("research_call_63"),  # type: ignore[arg-type]
        research_rationale=clip_rationale(verdict_fields.get("research_rationale")),
        risk_tags=risk_tags,
        agent_id=agent_id,
    )
    return doc, agent_id


def _gap_fill_prompt(
    *,
    ticker: str,
    company_name: str,
    sources_dir: Path,
    existing_markdown_path: Path,
    open_questions: list[str],
    screen_signal: str = "strong_buy",
    extra_evidence_discipline: str = "",
) -> str:
    signal_label = _screen_signal_label(screen_signal)
    numbered = "\n".join(
        f"{idx}. {question}" for idx, question in enumerate(open_questions, start=1)
    )
    source_map = sources_dir / "gap_fill_source_map.json"
    return f"""You are closing qualitative research gaps on {company_name} ({ticker}).

The quantitative screen currently rates this name as a {signal_label}.

Existing memo: {existing_markdown_path.resolve()}
Source map (inventory + alternate plan): {source_map.resolve()}
Primary filings index: {(sources_dir / "filings" / "filings_index.json").resolve()}
Filing body extracts: {(sources_dir / "filings" / "bodies").resolve()}{sec_companyfacts_source_line(sources_dir, bullet=False)}
Yahoo financials (secondary): {(sources_dir / "financials_annual.json").resolve()}
News archive (includes alternate themed pulls): {(sources_dir / "news_manifest.json").resolve()}
Alternate news batch: {(sources_dir / "alternate_news.json").resolve()}
Screen snapshot: {(sources_dir / "screening_snapshot.json").resolve()}
Macro context (colour only): {(sources_dir / "macro_context.json").resolve()}

Open qualitative questions from this week's deep-analysis / email red-flag pass:
{numbered or "1. Resolve the qualitative risks highlighted for this name."}

Evidence discipline:
1. Read ``gap_fill_source_map.json`` first and walk its ``evidence_ladder`` in order.
2. Prefer filing bodies, then filings index, Yahoo, news/alternate news, then screen snapshot.
3. If a question stays unresolved, choose concrete ``planned_alternate_sources`` (or equally specific external sources) and say what they would unlock — do not invent their contents.
4. Emit research-model improvements whenever local sources are structurally insufficient (thin RNS bodies, missing IR PDFs, prompt gaps, etc.).
{extra_evidence_discipline}
{screen_filing_reconciliation_discipline()}

Write these sections with headings EXACTLY as shown:

GAP FILL UPDATE
For EACH open question above, use this mini-block:
Q: <question text>
Status: resolved | partially_resolved | unresolved
Evidence: one or two sentences citing source titles/paths (or explicitly say still missing).
SourcesTried: comma-separated ladder steps actually inspected
NextSources: concrete alternate sources to seek next (or "none" if resolved)

FINANCIAL REVIEW
Rewrite the financial review to incorporate any newly resolved facts.
Prefer filing body extracts; if falling back to Yahoo/news, say so. Note remaining gaps.
{filing_extraction_discipline()}

RISKS AND RED FLAGS
Rewrite risks with the same honesty: evidenced vs still open, and which alternate source would close each open item.
End with EXACTLY one machine-tag line:
RiskTags: regulatory | cyclical | governance | pension | competitive | liquidity | leverage | customer_concentration | key_person | litigation | accounting | other

RESEARCH VERDICT
Use EXACTLY these lines:
Verdict: accumulate | neutral | caution | pass
Risk: low | medium | high
Confidence: 0.00–1.00 (decimal, e.g. 0.75)
{_CALL63_BLOCK}
Rationale: One sentence on whether gap-fill strengthens, is neutral on, or weakens the {signal_label} case.

RESEARCH MODEL SUGGESTIONS
0–5 bullets for improving the research system itself (ingest, prompts, scoring overlay, data vendors).
Use EXACTLY this bullet shape:
- area: ingest | priority: high | suggestion: …
- area: prompt | priority: medium | suggestion: …
Allowed areas: ingest, prompt, scoring, coverage, ops.
Only suggest actionable pipeline changes (e.g. Companies House PDF ingest, deeper RNS body extract, IR presentation fetch). Skip empty platitudes.
{research_model_suggestions_discipline()}

Rules:
- UK English, concise professional tone.
- Do not invent numbers or filing language.
- Prefer unresolved over false confidence when sources are thin.
- Do not give buy/sell price targets.
"""


def _gap_fill_followup_prompt(
    *,
    ticker: str,
    company_name: str,
    sources_dir: Path,
    existing_markdown_path: Path,
    open_questions: list[str],
    body_refetch: dict[str, Any] | None = None,
    extra_evidence_discipline: str = "",
) -> str:
    numbered = "\n".join(f"{i}. {q}" for i, q in enumerate(open_questions, start=1))
    fetched = (body_refetch or {}).get("fetched")
    with_body = (body_refetch or {}).get("with_body_after")
    return f"""Follow-up gap-fill on {company_name} ({ticker}).

Newly available filing body extracts were fetched this pass
(fetched={fetched}, with_body_after={with_body}). Re-read:
- {(sources_dir / "filings" / "bodies").resolve()}
- {(sources_dir / "filings" / "filings_index.json").resolve()}
- Existing memo: {existing_markdown_path.resolve()}

Still-open questions only:
{numbered or "1. Resolve remaining qualitative gaps."}

Rewrite ONLY these sections (same headings and mini-block format as before):

GAP FILL UPDATE
(For each still-open question: Q / Status / Evidence / SourcesTried / NextSources)

FINANCIAL REVIEW
RISKS AND RED FLAGS
(End RISKS with RiskTags: … using the allowed tag set.)
RESEARCH VERDICT
RESEARCH MODEL SUGGESTIONS

Rules: UK English; do not invent filing language; cite body paths when used;
prefer unresolved over false confidence.
{extra_evidence_discipline}
"""


@dataclass
class GapFillAgentResult:
    document: ResearchDocument
    question_outcomes: list[dict[str, str]]
    model_suggestions: list[dict[str, str]]


def run_gap_fill_research_agent(
    *,
    existing: ResearchDocument,
    sources_dir: Path,
    markdown_path: Path,
    open_questions: list[str],
    api_key: str,
    model: str = "composer-2.5",
    cwd: str | None = None,
    screen_signal: str | None = None,
    follow_up: bool = False,
    body_refetch: dict[str, Any] | None = None,
    ch_refetch: dict[str, Any] | None = None,
    structured: bool = True,
    pool: str | None = None,
) -> GapFillAgentResult:
    """Rewrite financial/risk sections to address open qualitative questions."""
    from value_investor.research.gap_fill import gap_fill_ch_refetch_prompt_context
    from value_investor.research.gap_fill_sources import (
        parse_model_suggestions,
        parse_question_outcomes,
    )

    ch_discipline = gap_fill_ch_refetch_prompt_context(
        sources_dir,
        ticker=existing.ticker,
        ch_refetch=ch_refetch,
        body_refetch=body_refetch,
    )
    extra_evidence = f"\n{ch_discipline}\n" if ch_discipline else ""

    if structured and not follow_up:
        prompt = _structured_verdict_gap_fill_prompt(
            ticker=existing.ticker,
            company_name=existing.name,
            sources_dir=sources_dir,
            existing_markdown_path=markdown_path,
            open_questions=open_questions,
            screen_signal=screen_signal or existing.signal,
            extra_evidence_discipline=extra_evidence,
        )
    elif follow_up:
        prompt = _gap_fill_followup_prompt(
            ticker=existing.ticker,
            company_name=existing.name,
            sources_dir=sources_dir,
            existing_markdown_path=markdown_path,
            open_questions=open_questions,
            body_refetch=body_refetch,
            extra_evidence_discipline=extra_evidence,
        )
    else:
        prompt = _gap_fill_prompt(
            ticker=existing.ticker,
            company_name=existing.name,
            sources_dir=sources_dir,
            existing_markdown_path=markdown_path,
            open_questions=open_questions,
            screen_signal=screen_signal or existing.signal,
            extra_evidence_discipline=extra_evidence,
        )
    text, agent_id = _run_agent_prompt(
        prompt=prompt,
        api_key=api_key,
        model=model,
        cwd=cwd,
        agent_id=existing.agent_id,
        job="gap_fill",
        ticker=existing.ticker,
        pool=pool,
    )
    sections = parse_research_sections(text)
    gap_summary = sections.get("gap_fill_update", "").strip()
    if not gap_summary:
        gap_summary = sections.get("weekly_update", "").strip()
    model_suggestions = [
        row
        for row in parse_model_suggestions(sections.get("research_model_suggestions", ""))
        if is_actionable_research_model_suggestion(str(row.get("suggestion") or ""))
    ]
    question_outcomes = parse_question_outcomes(gap_summary)
    verdict_fields = parse_research_verdict(sections.get("research_verdict", ""))
    now = datetime.now(UTC)
    new_verdict = verdict_fields.get("research_verdict") or existing.research_verdict
    new_risk = verdict_fields.get("research_risk_level") or existing.research_risk_level
    new_confidence = (
        verdict_fields.get("research_confidence")
        if verdict_fields.get("research_confidence") is not None
        else existing.research_confidence
    )
    new_call_63 = verdict_fields.get("research_call_63")
    new_rationale = verdict_fields.get("research_rationale") or existing.research_rationale
    if structured:
        financial_review = existing.financial_review
        risks_and_flags = existing.risks_and_flags
    else:
        financial_review = sections.get("financial_review", "").strip() or existing.financial_review
        risks_and_flags = sections.get("risks_and_flags", "").strip() or existing.risks_and_flags
    risk_tags = (
        parse_risk_tags(risks_and_flags)
        or parse_risk_tags(sections.get("research_verdict", ""))
        or parse_risk_tags(text)
        or list(existing.risk_tags)
    )
    new_rationale = clip_rationale(new_rationale)
    if structured and not new_verdict:
        raise RuntimeError(
            f"Structured gap-fill for {existing.ticker} missing parseable research_verdict"
        )
    weekly_entry: dict[str, str] = {
        "date": now.strftime("%Y-%m-%d"),
        "as_of": now.isoformat(),
        "summary": gap_summary
        or ("Gap-fill follow-up completed." if follow_up else "Gap-fill pass completed."),
        "kind": "gap_fill_followup" if follow_up else "gap_fill",
    }
    if existing.research_verdict != new_verdict:
        weekly_entry["prior_verdict"] = existing.research_verdict or ""
        weekly_entry["new_verdict"] = new_verdict or ""
    document = ResearchDocument(
        ticker=existing.ticker,
        name=existing.name,
        signal=existing.signal,
        version=existing.version + 1,
        created_at=existing.created_at,
        updated_at=now.isoformat(),
        mode="structured_verdict_gap_fill" if structured else "gap_fill",
        executive_summary=existing.executive_summary,
        investment_thesis=existing.investment_thesis,
        financial_review=financial_review,
        risks_and_flags=risks_and_flags,
        news_highlights=existing.news_highlights,
        research_verdict=new_verdict,
        research_risk_level=new_risk,
        research_confidence=new_confidence,
        research_call_63=new_call_63,  # type: ignore[arg-type]
        research_rationale=new_rationale,
        risk_tags=risk_tags,
        question_outcomes=question_outcomes,
        weekly_updates=[*existing.weekly_updates, weekly_entry],
        source_counts=existing.source_counts,
        memo_quality=dict(existing.memo_quality or {}),
        agent_id=agent_id or existing.agent_id,
    )
    return GapFillAgentResult(
        document=document,
        question_outcomes=question_outcomes,
        model_suggestions=model_suggestions,
    )


def run_weekly_research_update_agent(
    *,
    existing: ResearchDocument,
    sources_dir: Path,
    news_batch_path: Path,
    markdown_path: Path,
    api_key: str,
    model: str = "composer-2.5",
    cwd: str | None = None,
    screen_signal: str | None = None,
    structured: bool = True,
    pool: str | None = None,
) -> ResearchDocument:
    from value_investor.research.gap_fill_sources import parse_question_outcomes

    open_qs = unresolved_questions(existing.question_outcomes)
    if structured:
        prompt = _structured_verdict_update_prompt(
            ticker=existing.ticker,
            company_name=existing.name,
            sources_dir=sources_dir,
            news_batch_path=news_batch_path,
            existing_markdown_path=markdown_path,
            screen_signal=screen_signal or existing.signal,
            prior_verdict=existing.research_verdict,
            prior_risk_tags=list(existing.risk_tags),
            open_questions=open_qs,
        )
    else:
        prompt = _weekly_update_prompt(
            ticker=existing.ticker,
            company_name=existing.name,
            sources_dir=sources_dir,
            news_batch_path=news_batch_path,
            existing_markdown_path=markdown_path,
            screen_signal=screen_signal or existing.signal,
            prior_risks=existing.risks_and_flags,
            open_questions=open_qs,
            prior_risk_tags=list(existing.risk_tags),
        )
    text, agent_id = _run_agent_prompt(
        prompt=prompt,
        api_key=api_key,
        model=model,
        cwd=cwd,
        agent_id=existing.agent_id,
        job="research_memo",
        ticker=existing.ticker,
        pool=pool,
    )
    sections = parse_research_sections(text)
    update_summary = sections.get("weekly_update", "").strip()
    verdict_fields = parse_research_verdict(sections.get("research_verdict", ""))
    parsed_outcomes = parse_question_outcomes(update_summary) or parse_question_outcomes(
        sections.get("gap_fill_update", "")
    )
    question_outcomes = parsed_outcomes or list(existing.question_outcomes)
    risk_tags = parse_risk_tags(update_summary) or parse_risk_tags(text) or list(existing.risk_tags)
    now = datetime.now(UTC)
    new_verdict = verdict_fields.get("research_verdict") or existing.research_verdict
    new_risk = verdict_fields.get("research_risk_level") or existing.research_risk_level
    new_confidence = (
        verdict_fields.get("research_confidence")
        if verdict_fields.get("research_confidence") is not None
        else existing.research_confidence
    )
    new_call_63 = verdict_fields.get("research_call_63")
    new_rationale = clip_rationale(
        verdict_fields.get("research_rationale") or existing.research_rationale
    )
    if structured and not new_verdict:
        raise RuntimeError(
            f"Structured weekly research for {existing.ticker} missing parseable research_verdict"
        )
    weekly_entry: dict[str, str] = {
        "date": now.strftime("%Y-%m-%d"),
        "as_of": now.isoformat(),
        "summary": update_summary,
    }
    if existing.research_verdict != new_verdict:
        weekly_entry["prior_verdict"] = existing.research_verdict or ""
        weekly_entry["new_verdict"] = new_verdict or ""
    updated = ResearchDocument(
        ticker=existing.ticker,
        name=existing.name,
        signal=existing.signal,
        version=existing.version + 1,
        created_at=existing.created_at,
        updated_at=now.isoformat(),
        mode="structured_verdict_update" if structured else "weekly_update",
        executive_summary=existing.executive_summary,
        investment_thesis=existing.investment_thesis,
        financial_review=existing.financial_review,
        risks_and_flags=existing.risks_and_flags,
        news_highlights=existing.news_highlights,
        research_verdict=new_verdict,
        research_risk_level=new_risk,
        research_confidence=new_confidence,
        research_call_63=new_call_63,  # type: ignore[arg-type]
        research_rationale=new_rationale,
        risk_tags=risk_tags,
        question_outcomes=question_outcomes,
        weekly_updates=[
            *existing.weekly_updates,
            weekly_entry,
        ],
        source_counts=existing.source_counts,
        memo_quality=dict(existing.memo_quality or {}),
        agent_id=agent_id or existing.agent_id,
    )
    return updated
