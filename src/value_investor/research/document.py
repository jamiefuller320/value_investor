"""Research document schema and parsing."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

RESEARCH_SECTIONS = (
    "executive_summary",
    "investment_thesis",
    "financial_review",
    "risks_and_flags",
    "news_highlights",
    "research_verdict",
)

SECTION_HEADINGS = {
    "executive_summary": "EXECUTIVE SUMMARY",
    "investment_thesis": "INVESTMENT THESIS",
    "financial_review": "FINANCIAL REVIEW",
    "risks_and_flags": "RISKS AND RED FLAGS",
    "news_highlights": "NEWS HIGHLIGHTS",
    "research_verdict": "RESEARCH VERDICT",
    "weekly_update": "WEEKLY UPDATE",
    "gap_fill_update": "GAP FILL UPDATE",
    "research_model_suggestions": "RESEARCH MODEL SUGGESTIONS",
}

_UNRESOLVED_STATUSES = frozenset({"unresolved", "partially_resolved"})


def unresolved_questions(question_outcomes: list[dict[str, Any]] | None) -> list[str]:
    """Return question text still open after gap-fill / weekly carry-forward."""
    return [
        str(row.get("question") or "").strip()
        for row in (question_outcomes or [])
        if str(row.get("status") or "").lower() in _UNRESOLVED_STATUSES
        and str(row.get("question") or "").strip()
    ]


@dataclass
class ResearchDocument:
    ticker: str
    name: str
    signal: str
    version: int
    created_at: str
    updated_at: str
    mode: str
    executive_summary: str = ""
    investment_thesis: str = ""
    financial_review: str = ""
    risks_and_flags: str = ""
    news_highlights: str = ""
    research_verdict: str | None = None
    research_risk_level: str | None = None
    research_confidence: float | None = None
    research_call_63: str | None = None
    research_rationale: str | None = None
    risk_tags: list[str] = field(default_factory=list)
    question_outcomes: list[dict[str, Any]] = field(default_factory=list)
    weekly_updates: list[dict[str, str]] = field(default_factory=list)
    source_counts: dict[str, int] = field(default_factory=dict)
    memo_quality: dict[str, Any] = field(default_factory=dict)
    director_baseline: dict[str, Any] = field(default_factory=dict)
    agent_id: str | None = None
    research_path: str | None = None

    @property
    def full_text(self) -> str:
        parts = [
            self.executive_summary,
            self.investment_thesis,
            self.financial_review,
            self.risks_and_flags,
            self.news_highlights,
        ]
        body = "\n\n".join(p.strip() for p in parts if p and str(p).strip())
        if self.weekly_updates:
            update_bits = [
                f"### {item['date']}\n{item['summary']}"
                for item in self.weekly_updates
                if item.get("summary")
            ]
            if update_bits:
                body = f"{body}\n\n## Weekly updates\n\n" + "\n\n".join(update_bits)
        return body.strip()

    def to_dict(self) -> dict[str, Any]:
        return {
            "ticker": self.ticker,
            "name": self.name,
            "signal": self.signal,
            "version": self.version,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "mode": self.mode,
            "executive_summary": self.executive_summary,
            "investment_thesis": self.investment_thesis,
            "financial_review": self.financial_review,
            "risks_and_flags": self.risks_and_flags,
            "news_highlights": self.news_highlights,
            "research_verdict": self.research_verdict,
            "research_risk_level": self.research_risk_level,
            "research_confidence": self.research_confidence,
            "research_call_63": self.research_call_63,
            "research_rationale": self.research_rationale,
            "risk_tags": list(self.risk_tags),
            "question_outcomes": list(self.question_outcomes),
            "weekly_updates": self.weekly_updates,
            "source_counts": self.source_counts,
            "memo_quality": self.memo_quality,
            "director_baseline": dict(self.director_baseline),
            "agent_id": self.agent_id,
            "research_path": self.research_path,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ResearchDocument:
        return cls(
            ticker=str(data["ticker"]),
            name=str(data.get("name") or data["ticker"]),
            signal=str(data.get("signal") or "strong_buy"),
            version=int(data.get("version") or 1),
            created_at=str(data.get("created_at") or ""),
            updated_at=str(data.get("updated_at") or ""),
            mode=str(data.get("mode") or "initial"),
            executive_summary=str(data.get("executive_summary") or ""),
            investment_thesis=str(data.get("investment_thesis") or ""),
            financial_review=str(data.get("financial_review") or ""),
            risks_and_flags=str(data.get("risks_and_flags") or ""),
            news_highlights=str(data.get("news_highlights") or ""),
            research_verdict=data.get("research_verdict"),
            research_risk_level=data.get("research_risk_level"),
            research_confidence=(
                float(data["research_confidence"])
                if data.get("research_confidence") is not None
                else None
            ),
            research_call_63=data.get("research_call_63"),
            research_rationale=data.get("research_rationale"),
            risk_tags=[str(tag) for tag in (data.get("risk_tags") or []) if str(tag).strip()],
            question_outcomes=[
                dict(row) for row in (data.get("question_outcomes") or []) if isinstance(row, dict)
            ],
            weekly_updates=list(data.get("weekly_updates") or []),
            source_counts=dict(data.get("source_counts") or {}),
            memo_quality=dict(data.get("memo_quality") or {}),
            director_baseline=dict(data.get("director_baseline") or {}),
            agent_id=data.get("agent_id"),
            research_path=data.get("research_path"),
        )


@dataclass
class ResearchSummary:
    documents: list[ResearchDocument]
    created: int = 0
    updated: int = 0
    skipped: int = 0
    errors: list[str] = field(default_factory=list)
    active_count: int = 0
    alumni_count: int = 0
    alumni_updated: int = 0
    director_shadow: list[dict[str, Any]] = field(default_factory=list)

    @property
    def has_documents(self) -> bool:
        return bool(self.documents)


def parse_research_sections(text: str) -> dict[str, str]:
    """Parse agent output into named research sections."""
    sections = {
        key: ""
        for key in (
            *RESEARCH_SECTIONS,
            "weekly_update",
            "gap_fill_update",
            "research_model_suggestions",
        )
    }
    heading_to_key = {v.upper(): k for k, v in SECTION_HEADINGS.items()}

    current = "executive_summary"
    lines: list[str] = []

    for line in text.splitlines():
        upper = line.strip().upper().lstrip("#").strip().rstrip(":")
        if upper.startswith("**") and upper.endswith("**") and len(upper) > 4:
            upper = upper[2:-2].strip()
        if upper in heading_to_key:
            if lines:
                sections[current] = "\n".join(lines).strip()
                lines = []
            current = heading_to_key[upper]
            continue
        lines.append(line)

    sections[current] = "\n".join(lines).strip()
    return sections


def render_research_markdown(doc: ResearchDocument) -> str:
    """Render a research memo as markdown (essay or Phase B structured-verdict slim)."""
    slim = doc.mode in {
        "structured_verdict",
        "structured_verdict_update",
        "structured_verdict_gap_fill",
    }
    lines = [
        f"# {doc.name} ({doc.ticker}) — Research memo",
        "",
        f"_Version {doc.version} · Updated {doc.updated_at} · Mode: {doc.mode}_",
        "",
    ]
    if slim:
        lines.extend(
            [
                "_Phase B structured verdict (essay sections omitted on scheduled path)._",
                "",
            ]
        )
    else:
        lines.extend(
            [
                f"## {SECTION_HEADINGS['executive_summary']}",
                doc.executive_summary or "_(empty)_",
                "",
                f"## {SECTION_HEADINGS['investment_thesis']}",
                doc.investment_thesis or "_(empty)_",
                "",
                f"## {SECTION_HEADINGS['financial_review']}",
                doc.financial_review or "_(empty)_",
                "",
                f"## {SECTION_HEADINGS['risks_and_flags']}",
                doc.risks_and_flags or "_(empty)_",
            ]
        )
        if doc.risk_tags:
            lines.append(f"RiskTags: {', '.join(doc.risk_tags)}")
        lines.extend(
            [
                "",
                f"## {SECTION_HEADINGS['news_highlights']}",
                doc.news_highlights or "_(empty)_",
            ]
        )
    verdict_lines = _render_verdict_lines(doc)
    if verdict_lines:
        lines.extend(["", f"## {SECTION_HEADINGS['research_verdict']}", *verdict_lines])
    if slim and doc.risk_tags:
        lines.append(f"RiskTags: {', '.join(doc.risk_tags)}")
    outcome_lines = _render_question_outcome_lines(doc)
    if outcome_lines:
        lines.extend(["", "## OPEN QUESTIONS", *outcome_lines])
    if doc.weekly_updates:
        lines.extend(["", "## Weekly updates"])
        for item in doc.weekly_updates:
            heading = item.get("as_of") or item.get("date", "Update")
            lines.extend(["", f"### {heading}", item.get("summary", "")])
    return "\n".join(lines).strip() + "\n"


def _render_verdict_lines(doc: ResearchDocument) -> list[str]:
    if not doc.research_verdict:
        return []
    lines = [
        f"Verdict: {doc.research_verdict}",
        f"Risk: {doc.research_risk_level or 'unknown'}",
    ]
    if doc.research_confidence is not None:
        lines.append(f"Confidence: {doc.research_confidence:.2f}")
    if doc.research_call_63:
        lines.append(f"Call63: {doc.research_call_63}")
    if doc.research_rationale:
        lines.append(f"Rationale: {doc.research_rationale}")
    return lines


def _render_question_outcome_lines(doc: ResearchDocument) -> list[str]:
    lines: list[str] = []
    for row in doc.question_outcomes or []:
        question = str(row.get("question") or "").strip()
        if not question:
            continue
        status = str(row.get("status") or "unresolved").strip().lower() or "unresolved"
        lines.append(f"- [{status}] {question}")
    return lines
