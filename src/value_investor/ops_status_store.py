"""Central write path for committed ``docs/data/ops_status.json``."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from value_investor.ops_finding_lanes import (
    apply_lane_to_finding,
    apply_observe_only_to_finding,
    lane_registry_for_status,
)
from value_investor.storage import write_json

DEFAULT_OPS_STATUS_PATH = Path("docs/data/ops_status.json")


def apply_lanes_to_ops_status_payload(payload: dict[str, Any]) -> None:
    """Stamp ``lane`` on every finding row before persistence."""
    findings = payload.get("findings")
    if not isinstance(findings, list):
        return
    for row in findings:
        if isinstance(row, dict):
            apply_observe_only_to_finding(row)
            apply_lane_to_finding(row)


def prepare_ops_status_payload(payload: dict[str, Any]) -> dict[str, Any]:
    apply_lanes_to_ops_status_payload(payload)
    payload.setdefault("finding_lane_registry", lane_registry_for_status())
    return payload


def write_ops_status_json(
    path: Path | str,
    payload: dict[str, Any],
    *,
    compact: bool = False,
) -> Path:
    """Persist ops status; always runs lane assignment on findings."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    prepared = prepare_ops_status_payload(payload)
    write_json(target, prepared, compact=compact)
    return target


__all__ = [
    "DEFAULT_OPS_STATUS_PATH",
    "apply_lanes_to_ops_status_payload",
    "prepare_ops_status_payload",
    "write_ops_status_json",
]
