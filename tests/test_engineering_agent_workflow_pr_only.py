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


_SKIP_GUARD = "steps.task.outputs.skip_agent != 'true'"


def _step_if_block(text: str, step_name: str) -> str:
    anchor = text.index(f"- name: {step_name}")
    if_anchor = text.index("if:", anchor)
    next_step = text.find("\n      - ", if_anchor + 1)
    return text[if_anchor:next_step]


def test_post_agent_branch_and_pr_steps_skip_when_skip_agent_set() -> None:
    """pr_open task dispatches set skip_agent; branch/PR steps must not run with empty outputs."""
    text = WORKFLOW.read_text(encoding="utf-8")
    for step_name in (
        "Commit ad-hoc spend to main",
        "Clear stale engineering branch",
        "Create feature branch for code changes",
        "Record no-diff agent run",
        "Push branch and open draft PR",
    ):
        block = _step_if_block(text, step_name)
        assert _SKIP_GUARD in block, step_name
