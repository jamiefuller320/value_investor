"""Roll up info-severity ops-monitor findings for weekly email (owner 2026-12-19).

Daily ops email stays warn/fail only. Info and other digest-lane rows accumulate
here per ISO week; the Sunday email-report bundle (or the first Sunday ops run)
includes one consolidated section. ``docs/data/ops_status.json`` is unchanged.
"""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from value_investor.storage import read_json, write_json

DEFAULT_DIGEST_PATH = Path("docs/data/ops_weekly_digest.json")
SCHEMA_VERSION = 1


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts or not str(ts).strip():
        return None
    text = str(ts).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def iso_week_key(dt: datetime) -> str:
    """ISO calendar week label (e.g. 2026-W51)."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    year, week, _ = dt.isocalendar()
    return f"{year}-W{week:02d}"


def _summary_fingerprint(summary: str) -> str:
    normalized = re.sub(r"\s+", " ", (summary or "").strip())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


def finding_in_weekly_digest_lane(row: Any) -> bool:
    """True when a finding belongs in the Sunday weekly roll-up (not daily SMTP)."""
    from value_investor.ops_finding_lanes import LANE_STRATEGY_FINDING, finding_lane

    if hasattr(row, "fixed"):
        if row.fixed:
            return False
        severity = str(row.severity or "")
    elif isinstance(row, dict):
        if row.get("fixed"):
            return False
        severity = str(row.get("severity") or "")
    else:
        return False
    lane = finding_lane(row)
    if lane == LANE_STRATEGY_FINDING:
        return True
    return severity == "info"


def finding_in_daily_email_lane(row: Any) -> bool:
    """Unfixed ops_warning warn/fail on the daily ops email path."""
    from value_investor.ops_finding_lanes import LANE_OPS_WARNING, finding_lane

    if hasattr(row, "fixed"):
        fixed = row.fixed
        severity = str(row.severity or "")
    elif isinstance(row, dict):
        fixed = bool(row.get("fixed"))
        severity = str(row.get("severity") or "")
    else:
        return False
    return (
        severity in {"fail", "warn"}
        and not fixed
        and finding_lane(row) == LANE_OPS_WARNING
    )


def findings_weekly_digest_eligible(findings: list[Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for row in findings:
        if not finding_in_weekly_digest_lane(row):
            continue
        if hasattr(row, "to_dict"):
            rows.append(dict(row.to_dict()))
        elif isinstance(row, dict):
            rows.append(dict(row))
    return rows


def _title_key(category: str, title: str) -> str:
    return f"{category}\0{title}"


def _rollup_categories(titles: list[dict[str, Any]]) -> dict[str, int]:
    out: dict[str, int] = {}
    for row in titles:
        cat = str(row.get("category") or "ops")
        out[cat] = out.get(cat, 0) + int(row.get("occurrence_count") or 1)
    return dict(sorted(out.items()))


def refresh_ops_weekly_digest(
    findings: list[Any],
    *,
    run_at: str | datetime | None = None,
    digest_path: Path = DEFAULT_DIGEST_PATH,
    persist: bool = True,
) -> dict[str, Any]:
    """Merge this run's digest-lane findings into the current ISO week store."""
    now = _parse_iso(run_at.isoformat() if isinstance(run_at, datetime) else str(run_at or ""))
    if now is None:
        now = _utc_now()
    week = iso_week_key(now)
    eligible = findings_weekly_digest_eligible(findings)

    prior: dict[str, Any] = {}
    if Path(digest_path).is_file():
        try:
            raw = read_json(digest_path)
            if isinstance(raw, dict):
                prior = raw
        except (OSError, ValueError, TypeError):
            prior = {}

    if prior.get("iso_week") != week:
        titles_state: dict[str, dict[str, Any]] = {}
    else:
        titles_state = {
            str(
                row.get("key")
                or _title_key(str(row.get("category") or ""), str(row.get("title") or ""))
            ): dict(row)
            for row in (prior.get("titles") or [])
            if isinstance(row, dict)
        }

    for row in eligible:
        category = str(row.get("category") or "ops")
        title = str(row.get("title") or "")
        summary = str(row.get("summary") or "")
        key = _title_key(category, title)
        fp = _summary_fingerprint(summary)
        existing = titles_state.get(key)
        if existing is None:
            titles_state[key] = {
                "key": key,
                "category": category,
                "title": title,
                "first_seen_at": now.isoformat(),
                "last_seen_at": now.isoformat(),
                "occurrence_count": 1,
                "value_changed": False,
                "last_summary": summary,
                "last_fingerprint": fp,
            }
            continue
        existing["last_seen_at"] = now.isoformat()
        existing["occurrence_count"] = int(existing.get("occurrence_count") or 0) + 1
        if fp != str(existing.get("last_fingerprint") or ""):
            existing["value_changed"] = True
        existing["last_summary"] = summary
        existing["last_fingerprint"] = fp

    titles_list = sorted(
        titles_state.values(),
        key=lambda r: (str(r.get("category") or ""), str(r.get("title") or "")),
    )
    payload: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "iso_week": week,
        "generated_at": now.isoformat(),
        "run_at": now.isoformat(),
        "category_counts": _rollup_categories(titles_list),
        "distinct_title_count": len(titles_list),
        "titles": titles_list,
        "last_emailed_iso_week": prior.get("last_emailed_iso_week"),
        "last_emailed_at": prior.get("last_emailed_at"),
    }
    if persist:
        digest_path = Path(digest_path)
        digest_path.parent.mkdir(parents=True, exist_ok=True)
        write_json(digest_path, payload, compact=False)
        payload["path"] = str(digest_path)
    return payload


def format_ops_weekly_digest_text(digest: dict[str, Any] | None) -> str:
    if not digest or not digest.get("titles"):
        return ""
    lines = [
        "OPS MONITOR — WEEKLY INFO DIGEST",
        "-" * 40,
        f"Week {digest.get('iso_week')} (generated {digest.get('generated_at', '')})",
        "",
        "Counts by category:",
    ]
    for cat, count in sorted((digest.get("category_counts") or {}).items()):
        lines.append(f"  {cat}: {count}")
    lines.extend(["", "Distinct titles (one line each):", ""])
    for row in digest.get("titles") or []:
        if not isinstance(row, dict):
            continue
        changed = "value changed this week" if row.get("value_changed") else "stable summary"
        lines.append(
            f"  [{row.get('category')}] {row.get('title')} — "
            f"first {row.get('first_seen_at')} last {row.get('last_seen_at')} "
            f"({changed}; n={row.get('occurrence_count')})"
        )
    lines.append("")
    return "\n".join(lines)


def format_ops_weekly_digest_html(digest: dict[str, Any] | None) -> str:
    if not digest or not digest.get("titles"):
        return ""
    items = []
    for row in digest.get("titles") or []:
        if not isinstance(row, dict):
            continue
        changed = "value changed this week" if row.get("value_changed") else "stable summary"
        items.append(
            "<li><strong>"
            f"{row.get('title')}</strong> "
            f"<span style='color:#666'>({row.get('category')})</span><br>"
            f"<span style='color:#555;font-size:12px'>"
            f"first {row.get('first_seen_at')} · last {row.get('last_seen_at')} · "
            f"{changed} · n={row.get('occurrence_count')}</span></li>"
        )
    cats = ", ".join(f"{k}: {v}" for k, v in sorted((digest.get("category_counts") or {}).items()))
    return (
        "<h3>Ops monitor — weekly info digest</h3>"
        f"<p style='color:#666'>Week {digest.get('iso_week')}</p>"
        f"<p><strong>By category:</strong> {cats}</p>"
        f"<ul>{''.join(items)}</ul>"
    )


def should_email_ops_weekly_digest(
    digest: dict[str, Any],
    *,
    now: datetime | None = None,
) -> bool:
    """First Sunday run of the ISO week when the bundle has not been emailed yet."""
    now = now or _utc_now()
    if now.weekday() != 6:
        return False
    week = iso_week_key(now)
    if digest.get("iso_week") != week:
        return False
    if digest.get("last_emailed_iso_week") == week:
        return False
    return bool(digest.get("titles"))


def mark_ops_weekly_digest_emailed(
    digest: dict[str, Any],
    *,
    now: datetime | None = None,
    digest_path: Path = DEFAULT_DIGEST_PATH,
    persist: bool = True,
) -> dict[str, Any]:
    now = now or _utc_now()
    week = iso_week_key(now)
    out = dict(digest)
    out["last_emailed_iso_week"] = week
    out["last_emailed_at"] = now.isoformat()
    if persist:
        write_json(Path(digest_path), out, compact=False)
    return out


def load_ops_weekly_digest(path: Path = DEFAULT_DIGEST_PATH) -> dict[str, Any] | None:
    if not Path(path).is_file():
        return None
    try:
        raw = read_json(path)
    except (OSError, ValueError, TypeError):
        return None
    return raw if isinstance(raw, dict) else None


__all__ = [
    "DEFAULT_DIGEST_PATH",
    "finding_in_daily_email_lane",
    "finding_in_weekly_digest_lane",
    "findings_weekly_digest_eligible",
    "format_ops_weekly_digest_html",
    "format_ops_weekly_digest_text",
    "iso_week_key",
    "load_ops_weekly_digest",
    "mark_ops_weekly_digest_emailed",
    "refresh_ops_weekly_digest",
    "should_email_ops_weekly_digest",
]
