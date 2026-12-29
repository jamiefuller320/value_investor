"""Regression: preflight parks must end the engineering-agent run successfully."""

from __future__ import annotations

from pathlib import Path

WORKFLOW = Path(".github/workflows/engineering-agent.yml")
PARK_SCRIPT = Path("scripts/gha_commit_engineering_park.sh")


def test_engineering_agent_preflight_park_exits_zero_on_success() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    anchor = text.index("export PARKED_POLICY=preflight_clash")
    block = text[anchor : anchor + 900]
    park_idx = block.index("bash scripts/gha_commit_engineering_park.sh")
    after_park = block[park_idx:]
    assert "PARK_RC=$?" in after_park
    assert '[ "$PARK_RC" -eq 0 ]' in after_park
    success_exit = after_park.index("exit 0")
    assert "exit 1" not in after_park[:success_exit]


def test_park_script_documents_success_exit_for_workflow() -> None:
    doc = PARK_SCRIPT.read_text(encoding="utf-8")
    assert "engineering-agent workflow exits 0" in doc


def test_engineering_agent_workflow_only_park_exits_zero_on_success() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    anchor = text.index("export PARKED_POLICY=workflow_permission")
    block = text[anchor : anchor + 1200]
    park_idx = block.index("bash scripts/gha_commit_engineering_park.sh")
    after_park = block[park_idx:]
    assert "PARK_RC=$?" in after_park
    assert "Workflow-only change parked" in after_park
    assert '[ "$PARK_RC" -eq 0 ]' in after_park
    success_exit = after_park.index("exit 0")
    assert "exit 1" not in after_park[:success_exit]
