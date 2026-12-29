"""Resolve a user PAT for GitHub Actions workflow_dispatch and related API calls."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

WORKFLOW_DISPATCH_PAT_ENV = "WORKFLOW_DISPATCH_PAT"


def is_integration_token(token: str | None) -> bool:
    """True for Cursor/GitHub App installation tokens (ghs_…), not user PATs."""
    return bool(token and token.strip().startswith("ghs_"))


def running_in_github_actions() -> bool:
    return (os.environ.get("GITHUB_ACTIONS") or "").strip().lower() == "true"


def resolve_workflow_dispatch_pat() -> str | None:
    """
    Return a user PAT suitable for workflow_dispatch.

    Uses WORKFLOW_DISPATCH_PAT only. Rejects ghs_ integration tokens so a
    Cursor-injected GH_TOKEN does not satisfy dispatch requirements.
    """
    value = (os.environ.get(WORKFLOW_DISPATCH_PAT_ENV) or "").strip()
    if not value or is_integration_token(value):
        return None
    return value


def resolve_github_api_token() -> str | None:
    """Token for in-repo GitHub REST (reads, workflow_dispatch when permitted).

    Prefers WORKFLOW_DISPATCH_PAT when set. In GitHub Actions, accepts the
    job ``GITHUB_TOKEN`` / ``GH_TOKEN`` (ghs_…) — steps often pass only
    ``GH_TOKEN: ${{ github.token }}`` without exporting ``GITHUB_TOKEN``.
    """
    pat = resolve_workflow_dispatch_pat()
    if pat:
        return pat
    for key in ("GITHUB_TOKEN", "GH_TOKEN"):
        value = (os.environ.get(key) or "").strip()
        if not value:
            continue
        if not is_integration_token(value):
            return value
        if key == "GITHUB_TOKEN" or (
            key == "GH_TOKEN" and running_in_github_actions()
        ):
            return value
    return None


def _load_github_event_payload() -> dict[str, Any]:
    path = (os.environ.get("GITHUB_EVENT_PATH") or "").strip()
    if not path:
        return {}
    try:
        raw = Path(path).read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def workflow_dispatch_blocked_reason() -> str | None:
    """When set, workflow_dispatch must not run (fork PR, etc.)."""
    if not running_in_github_actions():
        return None
    event_name = (os.environ.get("GITHUB_EVENT_NAME") or "").strip()
    if event_name != "pull_request":
        return None
    payload = _load_github_event_payload()
    pr = payload.get("pull_request")
    if not isinstance(pr, dict):
        return None
    head = pr.get("head")
    head_repo = ""
    if isinstance(head, dict):
        repo = head.get("repo")
        if isinstance(repo, dict):
            head_repo = str(repo.get("full_name") or "").strip()
    base_repo = (os.environ.get("GITHUB_REPOSITORY") or "").strip()
    if head_repo and base_repo and head_repo.casefold() != base_repo.casefold():
        return (
            f"fork pull_request from {head_repo} — GITHUB_TOKEN cannot workflow_dispatch"
        )
    return None


def require_workflow_dispatch_pat(*, repo: str = "jamiefuller320/value_investor") -> str:
    pat = resolve_workflow_dispatch_pat()
    if pat:
        return pat
    has_ghs = any(
        is_integration_token(os.environ.get(key))
        for key in (WORKFLOW_DISPATCH_PAT_ENV, "GH_TOKEN", "GITHUB_TOKEN")
    )
    hint = (
        " Set WORKFLOW_DISPATCH_PAT to a fine-grained PAT with Actions: Read and write."
        if has_ghs
        else " Set WORKFLOW_DISPATCH_PAT."
    )
    raise RuntimeError(f"WORKFLOW_DISPATCH_PAT required for {repo}.{hint}")


def require_github_api_token(*, purpose: str, repo: str = "jamiefuller320/value_investor") -> str:
    """Fail clearly when no token exists for API/dispatch outside Actions."""
    if running_in_github_actions():
        token = resolve_github_api_token()
        if token:
            return token
    pat = resolve_workflow_dispatch_pat()
    if pat:
        return pat
    if running_in_github_actions():
        raise RuntimeError(
            f"No GitHub API token for {purpose} on {repo}. "
            "Pass GITHUB_TOKEN or GH_TOKEN from github.token in the workflow step env."
        )
    raise RuntimeError(
        f"WORKFLOW_DISPATCH_PAT required for {purpose} on {repo}. "
        "Set WORKFLOW_DISPATCH_PAT to a fine-grained PAT with Actions: Read and write."
    )