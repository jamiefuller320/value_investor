"""GitHub Pages workflow: deploy must see the uploaded github-pages artifact."""

from __future__ import annotations

from pathlib import Path

import yaml

WORKFLOW = Path(".github/workflows/pages.yml")


def test_pages_deploy_runs_after_artifact_upload() -> None:
    """Same-job upload is invisible to deploy-pages (actions/deploy-pages#451)."""
    data = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    jobs = data["jobs"]

    assert set(jobs) == {"build", "deploy"}
    assert jobs["deploy"]["needs"] == "build"
    assert "environment" not in jobs["build"]
    assert jobs["deploy"]["environment"]["name"] == "github-pages"
    assert jobs["deploy"]["environment"]["url"] == "${{ steps.deployment.outputs.page_url }}"

    build_uses = [step.get("uses", "") for step in jobs["build"]["steps"]]
    deploy_uses = [step.get("uses", "") for step in jobs["deploy"]["steps"]]
    assert any(use.startswith("actions/upload-pages-artifact@") for use in build_uses)
    assert any(use.startswith("actions/deploy-pages@") for use in deploy_uses)
    assert all("deploy-pages" not in use for use in build_uses)
    assert all("upload-pages-artifact" not in use for use in deploy_uses)

    upload = next(
        step for step in jobs["build"]["steps"] if "upload-pages-artifact" in step.get("uses", "")
    )
    assert upload["with"]["path"] == "docs"
    assert upload["with"]["retention-days"] == 1
    deploy = next(
        step for step in jobs["deploy"]["steps"] if "deploy-pages" in step.get("uses", "")
    )
    assert deploy["id"] == "deployment"
    assert data["concurrency"]["cancel-in-progress"] is True
    assert data["concurrency"]["group"] == "pages"
