"""Bot direct-to-main pushes must stay on the data allowlist."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from value_investor.gha_bot_main_push_allowlist import (
    assert_bot_main_push_allowlist,
    find_disallowed_paths,
    path_matches_allowlist,
    paths_in_commit_range,
)


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


def test_path_matches_allowlist_prefix():
    assert path_matches_allowlist(
        "docs/data/agent_usage/2026/x.json",
        ("docs/data/agent_usage/",),
    )
    assert not path_matches_allowlist("src/foo.py", ("docs/data/agent_usage/",))


def test_allowlist_blocks_src(tmp_path: Path):
    bare = tmp_path / "remote.git"
    _git(tmp_path, "init", "--bare", str(bare))
    repo = tmp_path / "repo"
    _git(tmp_path, "clone", str(bare), str(repo))
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    (repo / "docs" / "data" / "library").mkdir(parents=True)
    policy = repo / "docs/data/library/policy.json"
    policy.write_text("{}\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "seed")
    _git(repo, "branch", "-M", "main")
    base = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    (repo / "src").mkdir()
    (repo / "src" / "leak.py").write_text("x = 1\n", encoding="utf-8")
    policy.write_text('{"bump": true}\n', encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "bad")

    paths = paths_in_commit_range(base, repo_root=repo)
    blocked = find_disallowed_paths(
        paths,
        ("docs/data/library/policy.json", "docs/data/agent_usage/"),
    )
    assert "src/leak.py" in blocked

    with pytest.raises(ValueError, match="refuse push to main"):
        assert_bot_main_push_allowlist(
            paths,
            ("docs/data/library/policy.json",),
            context="test",
        )
