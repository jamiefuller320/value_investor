"""Extract and verify numeric claims in L703 shadow memos against frozen sources."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from value_investor.memo_model_comparison import (
    _EVIDENCE_RE,
    _digits,
    _file_text,
    _resolve,
    parse_appendix,
)

_FINANCIAL_CTX = re.compile(
    r"fcf|free\s*cash|revenue|margin|p/?e\b|payout|ebitda|ocf|operating\s*cash|motion|motion|dividend|"
    r"leverage|capex|buyback|eps|profit|debt|rsi|composite|conviction|models?\s+passed|yield|"
    r"sales|earnings|interest|ebit|statutory|screen|million|billion|\%",
    re.I,
)
_BOLD_NUM = re.compile(r"\*\*(?P<value>-?\(?\d[\d,]*(?:\.\d+)?\)?)\*\*")
_INLINE_NUM = re.compile(
    r"(?<![\w.])(?P<value>-?\(?\d[\d,]*(?:\.\d+)?\)?)(?P<scale>\s*(?:%|m\b|mm\b|bn\b|billion|million|times|x))?",
    re.I,
)
_PCT_REL_TOL = 0.025
_PCT_ABS_TOL = 0.2
_MAG_REL_TOL = 0.03


def extract_numeric_claims(raw: str) -> list[dict[str, Any]]:
    """Numeric claims worth checking: evidence quotes and financially contextual prose."""
    claims: list[dict[str, Any]] = []
    seen: set[tuple[str, str | None]] = set()
    sections = parse_appendix(raw)

    def add(
        value: str,
        *,
        path: str | None,
        context: str,
        source: str,
        metric: str | None = None,
    ) -> None:
        token = _digits(value).lstrip("-")
        if not token or token in {"0"} and "%" not in context:
            return
        key = (token, path)
        if key in seen:
            return
        seen.add(key)
        claims.append(
            {
                "value_raw": value.strip(),
                "value_norm": token,
                "path": path,
                "context": context.strip()[:240],
                "source": source,
                "metric": metric,
                "checkable": bool(path or _FINANCIAL_CTX.search(context)),
            }
        )

    for line in sections.get("evidence") or []:
        match = _EVIDENCE_RE.match(line)
        if not match:
            continue
        path = match.group("path").strip()
        quote = match.group("quote") or ""
        ctx = f"{match.group('claim') or ''} {quote}"
        for num in _numbers_in_text(quote):
            add(num, path=path, context=ctx, source="evidence_quote", metric=None)

    body_lines = raw.splitlines()
    in_evidence = False
    for line in body_lines:
        upper = line.strip().lstrip("#").strip().upper()
        if upper.startswith("EVIDENCE"):
            in_evidence = True
            continue
        if in_evidence and upper.startswith(("RESEARCH", "RATIONALE", "SHADOW")):
            in_evidence = False
        if in_evidence and _EVIDENCE_RE.match(line.strip()):
            match = _EVIDENCE_RE.match(line.strip())
            assert match
            path = match.group("path").strip()
            quote = match.group("quote") or ""
            ctx = quote
            for num in _numbers_in_text(quote):
                add(num, path=path, context=ctx, source="evidence_quote", metric=None)
            continue
        if line.strip().startswith(("-", "*")) and _EVIDENCE_RE.match(line.strip()):
            continue
        window = line
        if not _FINANCIAL_CTX.search(window):
            continue
        for m in _BOLD_NUM.finditer(line):
            add(
                m.group("value"),
                path=None,
                context=window,
                source="prose",
                metric=_metric_hint(window),
            )
        for m in _INLINE_NUM.finditer(line):
            add(
                m.group("value") + (m.group("scale") or ""),
                path=None,
                context=window,
                source="prose",
                metric=_metric_hint(window),
            )

    for line in sections.get("numbers") or []:
        parts = [p.strip() for p in line.lstrip("-* ").split("|")]
        if len(parts) >= 4 and parts[3].startswith("["):
            path = parts[3].strip("[]")
            add(parts[1], path=path, context=line, source="appendix_numbers", metric=parts[0])

    return [row for row in claims if row["checkable"]]


def verify_numeric_claims(
    claims: list[dict[str, Any]],
    *,
    sources_dir: Path,
) -> dict[str, Any]:
    """Classify each checkable claim; N/A claims are excluded upstream."""
    cache: dict[Path, str] = {}
    corpus = _source_corpus(sources_dir, cache)
    rows: list[dict[str, Any]] = []
    supported = unsupported = 0
    for claim in claims:
        paths = [claim["path"]] if claim.get("path") else None
        found, where = _claim_supported(claim, sources_dir, corpus, cache, paths=paths)
        row = {**claim, "found": found, "matched_in": where}
        rows.append(row)
        if found:
            supported += 1
        else:
            unsupported += 1
    checked = supported + unsupported
    accuracy = round(supported / checked, 4) if checked else None
    return {
        "claims": rows,
        "claims_checked": checked,
        "claims_supported": supported,
        "unsupported_claims": unsupported,
        "numeric_claim_accuracy": accuracy,
    }


def _metric_hint(text: str) -> str | None:
    m = re.search(
        r"(fcf|free cash|revenue|margin|p/?e|payout|ebitda|ocf|dividend|leverage|capex|rsi)",
        text,
        re.I,
    )
    return m.group(1).lower() if m else None


def _numbers_in_text(text: str) -> list[str]:
    out: list[str] = []
    for m in _BOLD_NUM.finditer(text):
        out.append(m.group("value"))
    for m in _INLINE_NUM.finditer(text):
        out.append(m.group("value") + (m.group("scale") or ""))
    return out


def _source_corpus(sources_dir: Path, cache: dict[Path, str]) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    if not sources_dir.is_dir():
        return rows
    for path in sorted(sources_dir.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(sources_dir).as_posix()
        if path.suffix.lower() == ".json":
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            for item in _json_numbers(payload):
                rows.append((rel, item))
        else:
            rows.append((rel, _file_text(path, cache)))
    return rows


def _json_numbers(payload: Any, prefix: str = "") -> list[str]:
    found: list[str] = []
    if isinstance(payload, dict):
        for key, val in payload.items():
            found.extend(_json_numbers(val, f"{prefix}.{key}" if prefix else key))
    elif isinstance(payload, list):
        for val in payload:
            found.extend(_json_numbers(val, prefix))
    elif isinstance(payload, (int, float)) and not isinstance(payload, bool):
        found.append(str(payload))
    return found


def _claim_supported(
    claim: dict[str, Any],
    sources_dir: Path,
    corpus: list[tuple[str, str]],
    cache: dict[Path, str],
    *,
    paths: list[str | None] | None,
) -> tuple[bool, str | None]:
    target = _claim_magnitude(claim["value_raw"])
    if target is None:
        return False, None
    search: list[tuple[str, str]] = []
    if paths and paths[0]:
        resolved = _resolve(sources_dir, paths[0])
        if resolved is not None:
            search.append((paths[0], _file_text(resolved, cache)))
    if not search:
        search = list(corpus)
    for rel, body in search:
        if _magnitude_in_text(target, body, claim["value_raw"]):
            return True, rel
    return False, None


def _claim_magnitude(raw: str) -> float | None:
    text = raw.strip().replace(",", "")
    scale = 1.0
    if text.endswith("%") or text.endswith("percent"):
        try:
            return float(re.sub(r"[^\d.\-]", "", text))
        except ValueError:
            return None
    low = text.lower()
    if re.search(r"\dm\b", low):
        scale = 1e6
    elif "billion" in low or "bn" in low:
        scale = 1e9
    elif "million" in low:
        scale = 1e6
    num = re.sub(r"[^\d.\-]", "", text)
    if not num:
        return None
    try:
        return float(num) * scale
    except ValueError:
        return None


def _magnitude_in_text(target: float, body: str, raw_claim: str) -> bool:
    if "%" in raw_claim or abs(target) < 1000:
        for token in _numbers_in_text(body):
            other = _claim_magnitude(token if "%" in token else token + "%")
            if other is None:
                continue
            if abs(target - other) <= _PCT_ABS_TOL:
                return True
            if abs(target) > 0 and abs(target - other) / abs(target) <= _PCT_REL_TOL:
                return True
        for token in _NUM_TOKEN_SCAN(body):
            if abs(target - token) <= _PCT_ABS_TOL:
                return True
            if abs(target) > 0 and abs(target - token) / abs(target) <= _PCT_REL_TOL:
                return True
        return False
    for token in _NUM_TOKEN_SCAN(body):
        if _magnitudes_close(target, token):
            return True
    return False


def _NUM_TOKEN_SCAN(text: str) -> list[float]:
    out: list[float] = []
    for m in re.finditer(r"-?\d[\d,]*(?:\.\d+)?", text):
        try:
            out.append(float(_digits(m.group(0))))
        except ValueError:
            continue
    return out


def _magnitudes_close(a: float, b: float) -> bool:
    if a == 0 and b == 0:
        return True
    denom = max(abs(a), abs(b), 1.0)
    return abs(a - b) / denom <= _MAG_REL_TOL


def quote_claim_stats(checks: dict[str, Any]) -> dict[str, Any]:
    """Quote-level accuracy from frozen memo checks (appendix evidence lines)."""
    parsed = [row for row in checks.get("evidence") or [] if row.get("parsed")]
    if not parsed:
        return {
            "quotes_checked": 0,
            "quotes_supported": 0,
            "quote_claim_accuracy": None,
        }
    supported = sum(1 for row in parsed if row.get("quote_found"))
    checked = len(parsed)
    return {
        "quotes_checked": checked,
        "quotes_supported": supported,
        "quote_claim_accuracy": round(supported / checked, 4) if checked else None,
    }


def combined_claim_accuracy(
    quote_accuracy: float | None, numeric_accuracy: float | None
) -> float | None:
    parts = [v for v in (quote_accuracy, numeric_accuracy) if v is not None]
    if not parts:
        return None
    return round(sum(parts) / len(parts), 4)


__all__ = [
    "combined_claim_accuracy",
    "extract_numeric_claims",
    "quote_claim_stats",
    "verify_numeric_claims",
]
