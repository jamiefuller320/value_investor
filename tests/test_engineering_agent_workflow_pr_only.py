"""Workflow asserts for engineering-agent pr_only vs stale-task skip."""

from __future__ import annotations

from pathlib import Path

WORKFLOW = Path(".github/workflows/engineering-agent.yml")


def test_pr_only_continues_when_resolve_would_skip_supervised_agent() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    anchor = text.index('if [ "$SKIP" = "true" ] && [ "${PR_ONLY:-}" != "true" ]; then')
    block = text[anchor : anchor + 600]
    assert 'echo "skip_agent=true"' in block
    assert 'if [ "$SKIP" = "true" ] && [ "${PR_ONLY:-}" = "true" ]; then' in block
    assert 'TASK_ID="$TASK_ID_INPUT"' in block


def test_resolve_step_uses_safe_open_pull_requests() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "safe_open_pull_requests_for_agent" in text
    assert "list_open_pull_requests()" not in text
