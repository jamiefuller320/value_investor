"""Registry for the two observe-only strategy-book sibling slots.

Owner rule (``docs/ops/strategy-sibling-books.md``): at most two sealed siblings
beside ``owner-strategy-book-v0``. This file is the committed slot map only; it
does not score books or change the primary registration.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from value_investor.storage import read_json, write_json

MAX_SIBLING_SLOTS = 2
STORE_NAME = "strategy_book_sibling_slots.json"
OPS_DOC = "docs/ops/strategy-sibling-books.md"


class SiblingSlotsOccupied(RuntimeError):
    """Raised when all sibling slots are already held."""


def store_path(repo_root: Path) -> Path:
    return Path(repo_root) / "docs" / "data" / STORE_NAME


def load_registry(repo_root: Path) -> dict[str, Any]:
    path = store_path(repo_root)
    if not path.is_file():
        return {
            "schema_version": 1,
            "max_slots": MAX_SIBLING_SLOTS,
            "slots": [],
            "ops_doc": OPS_DOC,
        }
    payload = read_json(path)
    if not isinstance(payload, dict):
        raise ValueError(f"{STORE_NAME} must be a JSON object")
    return payload


def active_registrations(registry: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for row in registry.get("slots") or []:
        if not isinstance(row, dict):
            continue
        if str(row.get("status") or "") != "active":
            continue
        rows.append(row)
    return rows


def occupied_slots(registry: dict[str, Any]) -> list[dict[str, Any]]:
    """Active slot rows, sorted by slot number."""
    return sorted(active_registrations(registry), key=lambda r: int(r.get("slot") or 0))


def assert_slots_available(registry: dict[str, Any], *, needed: int = 2) -> None:
    active = active_registrations(registry)
    free = MAX_SIBLING_SLOTS - len(active)
    if free < needed:
        held = ", ".join(
            f"slot {row.get('slot')}={row.get('registration_id')}"
            for row in occupied_slots(registry)
        )
        raise SiblingSlotsOccupied(
            f"Only {MAX_SIBLING_SLOTS} sibling slots exist; {len(active)} active ({held or 'none'}). "
            f"Need {needed} free slot(s), have {free}."
        )


def register_active_siblings(
    repo_root: Path,
    *,
    entries: list[dict[str, Any]],
    persist: bool = True,
) -> dict[str, Any]:
    """Claim consecutive free slots. ``entries`` must each include registration_id."""
    if len(entries) > MAX_SIBLING_SLOTS:
        raise ValueError("cannot register more siblings than MAX_SIBLING_SLOTS")
    registry = load_registry(repo_root)
    assert_slots_available(registry, needed=len(entries))
    active = {int(row["slot"]) for row in active_registrations(registry)}
    moment = datetime.now(UTC).isoformat()
    for entry in entries:
        reg_id = str(entry.get("registration_id") or "").strip()
        if not reg_id:
            raise ValueError("registration_id required on each sibling entry")
        slot = None
        for candidate in range(1, MAX_SIBLING_SLOTS + 1):
            if candidate not in active:
                slot = candidate
                break
        if slot is None:
            raise SiblingSlotsOccupied("no free slot while registering")
        active.add(slot)
        row = {
            "slot": slot,
            "registration_id": reg_id,
            "status": "active",
            "sealed_at": entry.get("sealed_at") or moment,
            "capital_epoch_id": entry.get("capital_epoch_id"),
            "freeze_marker_id": entry.get("freeze_marker_id"),
            "learning_question": entry.get("learning_question"),
            "ops_doc": entry.get("ops_doc"),
            "pair_id": entry.get("pair_id"),
        }
        registry.setdefault("slots", [])
        registry["slots"].append(row)
    if persist:
        dest = store_path(repo_root)
        dest.parent.mkdir(parents=True, exist_ok=True)
        write_json(dest, registry, compact=False)
    return registry
