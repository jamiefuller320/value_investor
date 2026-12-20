"""Owner freezes of observe instruments.

A frozen instrument keeps its committed store and history, but its refresh
records no new marks, fills or candidates. The record lives in
``docs/data/observe_instrument_freezes.json``; only an owner decision adds or
removes an entry. Unfreezing is not an edit to that history: start a new
registration instead. See ``docs/ops/observe-instrument-freezes.md``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from value_investor.storage import read_json

FREEZES_FILENAME = "observe_instrument_freezes.json"
DEFAULT_DATA_DIR = Path("docs/data")
OPS_DOC = "docs/ops/observe-instrument-freezes.md"
FROZEN_STATUS = "frozen"


def load_freezes(data_dir: Path | None = None) -> dict[str, dict[str, Any]]:
    """Instrument id → freeze record. Missing or unreadable file means nothing frozen."""
    root = Path(data_dir) if data_dir is not None else DEFAULT_DATA_DIR
    path = root / FREEZES_FILENAME
    if not path.is_file():
        return {}
    try:
        payload = read_json(path)
    except (OSError, ValueError, TypeError):
        return {}
    if not isinstance(payload, dict):
        return {}
    raw = payload.get("freezes")
    if not isinstance(raw, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for instrument_id, record in raw.items():
        if isinstance(record, dict) and str(record.get("frozen_at") or "").strip():
            out[str(instrument_id)] = dict(record)
    return out


def instrument_freeze(
    instrument_id: str,
    *,
    data_dir: Path | None = None,
) -> dict[str, Any] | None:
    return load_freezes(data_dir).get(str(instrument_id))


def instrument_frozen(
    instrument_id: str,
    *,
    data_dir: Path | None = None,
) -> bool:
    return instrument_freeze(instrument_id, data_dir=data_dir) is not None


def frozen_payload(
    prior: dict[str, Any] | None,
    freeze: dict[str, Any],
    *,
    instrument_id: str,
) -> dict[str, Any]:
    """The prior store unchanged except for the freeze stamp."""
    payload = dict(prior) if isinstance(prior, dict) else {}
    payload["frozen"] = {"instrument_id": instrument_id, **freeze}
    payload["pipeline_status"] = FROZEN_STATUS
    payload["influences_live"] = False
    return payload


def frozen_finding(
    payload: dict[str, Any],
    *,
    title: str,
    category: str = "research",
) -> dict[str, Any] | None:
    """One info finding for a frozen store; None when the store is not frozen."""
    freeze = payload.get("frozen") if isinstance(payload, dict) else None
    if not isinstance(freeze, dict):
        return None
    return frozen_finding_for_record(
        freeze,
        title=title,
        category=category,
    )


def frozen_finding_for_record(
    freeze: dict[str, Any],
    *,
    title: str,
    category: str = "research",
    instrument_id: str | None = None,
) -> dict[str, Any]:
    """Info finding when an instrument is frozen (store kept on disk)."""
    frozen_at = str(freeze.get("frozen_at") or "").strip()
    label = str(freeze.get("label") or instrument_id or title).strip()
    reason = str(freeze.get("reason") or "").strip()
    summary = f"{label} frozen since {frozen_at} (store kept); no refresh."
    if reason:
        summary += f" {reason}"
    summary += f" See {OPS_DOC}."
    return {
        "severity": "info",
        "category": category,
        "title": title,
        "summary": summary,
        "auto_fixable": False,
    }


__all__ = [
    "FREEZES_FILENAME",
    "FROZEN_STATUS",
    "OPS_DOC",
    "frozen_finding",
    "frozen_finding_for_record",
    "frozen_payload",
    "instrument_freeze",
    "instrument_frozen",
    "load_freezes",
]
