from __future__ import annotations

import pytest

from value_investor.agent_push_commit import (
    assert_agent_push_commit_message,
    commit_message_skips_ci,
)


def test_commit_message_skips_ci_detects_marker() -> None:
    assert commit_message_skips_ci("chore: ops [skip ci]")
    assert not commit_message_skips_ci("chore: merge origin/main before agent push")


def test_assert_agent_push_commit_message_rejects_skip() -> None:
    with pytest.raises(ValueError, match="skip marker"):
        assert_agent_push_commit_message("feat: x [skip ci]")
