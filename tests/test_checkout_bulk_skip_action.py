"""Lean CI checkout composite action and workflow wiring."""

from __future__ import annotations

from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[1]
ACTION = REPO / ".github/actions/checkout-bulk-skip/action.yml"

# Workflows opted into bulk-skip checkout (job must not read excluded trees).
BULK_SKIP_WORKFLOWS = frozenset(
    {
        "pages.yml",
        "gha-secret-hygiene.yml",
        "import-ingest-crons.yml",
        "eodhd-coverage-check.yml",
        "human-task-ack.yml",
        "daily-discuss.yml",
        "daily-focus-ack.yml",
        "entry-blind-review-ack.yml",
        "entry-revisit-review-ack.yml",
        "post-sale-review-ack.yml",
        "lifecycle-experiment-ack.yml",
        "lifecycle-experiment-start.yml",
        "workflow-failure-responder.yml",
        "engineering-auto-merge.yml",
        "library-ladder-responder.yml",
        "dashboard-bridge.yml",
        "progress-report.yml",
        "ci-fix-responder.yml",
        "memo-model-comparison.yml",
    }
)

SHALLOW_ONLY_WORKFLOWS = frozenset(
    {
        "ci-main-nightly.yml",
        "ci-data-invariants.yml",
    }
)


def test_bulk_skip_action_defines_exclusions() -> None:
    data = yaml.safe_load(ACTION.read_text(encoding="utf-8"))
    sparse_step = next(
        s for s in data["runs"]["steps"] if s.get("name") == "Checkout (sparse, skip bulk data)"
    )
    patterns = sparse_step["with"]["sparse-checkout"].strip().splitlines()
    assert patterns[0].strip() == "/*"
    for path in (
        "!/docs/data/library/",
        "!/docs/data/charts/",
        "!/docs/data/research/",
        "!/docs/data/archive/",
        "!/docs/data/history/",
    ):
        assert path in [p.strip() for p in patterns]
    assert sparse_step["with"]["sparse-checkout-cone-mode"] is False
    assert sparse_step["with"]["fetch-depth"] == "${{ inputs.fetch-depth }}"


def test_workflows_use_bulk_skip_checkout() -> None:
    workflows = REPO / ".github/workflows"
    for name in sorted(BULK_SKIP_WORKFLOWS):
        text = (workflows / name).read_text(encoding="utf-8")
        assert ".github/actions/checkout-bulk-skip" in text, f"{name} should use checkout-bulk-skip"


def test_shallow_only_workflows_set_fetch_depth() -> None:
    workflows = REPO / ".github/workflows"
    for name in sorted(SHALLOW_ONLY_WORKFLOWS):
        data = yaml.safe_load((workflows / name).read_text(encoding="utf-8"))
        found = False
        for job in data.get("jobs", {}).values():
            for step in job.get("steps", []):
                if step.get("uses", "").startswith("actions/checkout@"):
                    depth = step.get("with", {}).get("fetch-depth")
                    assert depth in (1, 2), f"{name} expected shallow checkout, got {depth}"
                    found = True
        assert found, f"{name} should shallow-checkout at least once"
