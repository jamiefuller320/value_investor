"""Tests for workflow dispatch PAT resolution."""

from __future__ import annotations

import pytest

from value_investor.workflow_pat import (
    is_integration_token,
    require_github_api_token,
    require_workflow_dispatch_pat,
    resolve_github_api_token,
    resolve_workflow_dispatch_pat,
    workflow_dispatch_blocked_reason,
)


def test_resolve_uses_workflow_dispatch_pat(monkeypatch):
    monkeypatch.setenv("WORKFLOW_DISPATCH_PAT", "github_pat_preferred")
    assert resolve_workflow_dispatch_pat() == "github_pat_preferred"


def test_resolve_ignores_gh_pat_env(monkeypatch):
    monkeypatch.delenv("WORKFLOW_DISPATCH_PAT", raising=False)
    monkeypatch.setenv("GH_PAT", "github_pat_legacy")
    assert resolve_workflow_dispatch_pat() is None


def test_resolve_skips_integration_token(monkeypatch):
    monkeypatch.setenv("WORKFLOW_DISPATCH_PAT", "ghs_integration_token")
    assert resolve_workflow_dispatch_pat() is None


def test_require_raises_when_missing(monkeypatch):
    monkeypatch.delenv("WORKFLOW_DISPATCH_PAT", raising=False)
    with pytest.raises(RuntimeError, match="WORKFLOW_DISPATCH_PAT"):
        require_workflow_dispatch_pat()


def test_is_integration_token():
    assert is_integration_token("ghs_abc")
    assert not is_integration_token("github_pat_abc")


def test_resolve_github_api_token_accepts_gh_token_in_actions(monkeypatch):
    monkeypatch.delenv("WORKFLOW_DISPATCH_PAT", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setenv("GH_TOKEN", "ghs_job_token")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert resolve_github_api_token() == "ghs_job_token"


def test_resolve_github_api_token_rejects_ghs_gh_token_outside_actions(monkeypatch):
    monkeypatch.delenv("WORKFLOW_DISPATCH_PAT", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setenv("GH_TOKEN", "ghs_job_token")
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    assert resolve_github_api_token() is None


def test_resolve_github_api_token_prefers_pat(monkeypatch):
    monkeypatch.setenv("WORKFLOW_DISPATCH_PAT", "github_pat_user")
    monkeypatch.setenv("GH_TOKEN", "ghs_job_token")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert resolve_github_api_token() == "github_pat_user"


def test_require_github_api_token_clear_outside_actions(monkeypatch):
    monkeypatch.delenv("WORKFLOW_DISPATCH_PAT", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    with pytest.raises(RuntimeError, match="WORKFLOW_DISPATCH_PAT required"):
        require_github_api_token(purpose="workflow_dispatch")


def test_workflow_dispatch_blocked_on_fork_pr(monkeypatch, tmp_path):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    event = tmp_path / "event.json"
    event.write_text(
        '{"pull_request": {"head": {"repo": {"full_name": "forker/repo"}}}}',
        encoding="utf-8",
    )
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    reason = workflow_dispatch_blocked_reason()
    assert reason is not None
    assert "fork" in reason.lower()


def test_workflow_dispatch_allowed_same_repo_pr(monkeypatch, tmp_path):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    event = tmp_path / "event.json"
    event.write_text(
        '{"pull_request": {"head": {"repo": {"full_name": "owner/repo"}}}}',
        encoding="utf-8",
    )
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    assert workflow_dispatch_blocked_reason() is None
