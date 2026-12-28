"""Commit-message guardrails for agent / engineering pushes."""

from __future__ import annotations

SKIP_CI_MARKERS: tuple[str, ...] = (
    "[skip ci]",
    "[ci skip]",
    "[skip actions]",
    "[actions skip]",
)


def commit_message_skips_ci(message: str) -> bool:
    lower = (message or "").lower()
    return any(marker in lower for marker in SKIP_CI_MARKERS)


def assert_agent_push_commit_message(message: str, *, context: str = "agent push") -> None:
    """PR CI listens to pull_request pushes; skip markers silence required checks."""
    if commit_message_skips_ci(message):
        raise ValueError(
            f"{context} commit message must not contain a CI skip marker "
            f"({', '.join(SKIP_CI_MARKERS)}): {message!r}"
        )
