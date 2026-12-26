"""Storage lean checkouts in selected workflows (no composite action / no dynamic uses:)."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[1]
WF = REPO / ".github/workflows"

CHANGED_WORKFLOWS = frozenset(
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
        "ci-fix-responder.yml",
        "engineering-auto-merge.yml",
        "library-ladder-responder.yml",
        "dashboard-bridge.yml",
        "progress-report.yml",
        "memo-model-comparison.yml",
        "ci-main-nightly.yml",
        "ci-data-invariants.yml",
    }
)

LIBRARY_EXCLUSION = "!/docs/data/library/"
BULK_EXCLUSIONS = (
    "!/docs/data/library/",
    "!/docs/data/research/",
    "!/docs/data/archive/",
    "!/docs/data/history/",
)

USES_EXPRESSION = re.compile(r"^\s*uses:\s*\$\{\{")


def _parse(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _checkout_steps(data: dict) -> list[dict]:
    steps: list[dict] = []
    for job in (data.get("jobs") or {}).values():
        for step in job.get("steps") or []:
            if isinstance(step, dict) and str(step.get("uses", "")).startswith("actions/checkout@"):
                steps.append(step)
    return steps


def test_no_dynamic_uses_in_storage_workflows() -> None:
    for name in sorted(CHANGED_WORKFLOWS):
        text = (WF / name).read_text(encoding="utf-8")
        for line in text.splitlines():
            if USES_EXPRESSION.match(line):
                raise AssertionError(f"{name}: dynamic uses: not allowed: {line.strip()}")


def test_changed_workflows_yaml_parse() -> None:
    for name in sorted(CHANGED_WORKFLOWS):
        _parse(WF / name)


def test_pages_excludes_library_only() -> None:
    steps = _checkout_steps(_parse(WF / "pages.yml"))
    assert len(steps) == 1
    sc = steps[0]["with"]["sparse-checkout"]
    assert LIBRARY_EXCLUSION in sc
    assert "!/docs/data/charts/" not in sc


def test_full_checkout_workflows_have_no_bulk_sparse() -> None:
    for name in (
        "engineering-auto-merge.yml",
        "library-ladder-responder.yml",
        "progress-report.yml",
    ):
        steps = _checkout_steps(_parse(WF / name))
        for step in steps:
            assert (step.get("with") or {}).get("sparse-checkout") is None, name

    bridge = _parse(WF / "dashboard-bridge.yml")
    poll_sc = bridge["jobs"]["poll-supabase"]["steps"][0]["with"]["sparse-checkout"]
    refresh_sc = bridge["jobs"]["refresh-queue-ui"]["steps"][0]["with"].get("sparse-checkout")
    assert BULK_EXCLUSIONS[0] in poll_sc
    assert refresh_sc is None


def test_memo_model_comparison_fetch_depth_zero() -> None:
    steps = _checkout_steps(_parse(WF / "memo-model-comparison.yml"))
    assert steps[0]["with"]["fetch-depth"] == 0


CI_LEAN_SPARSE_INCLUDES = (
    "/docs/data/library/policy.json",
    "/docs/data/library/remote_manifest.json",
)


def test_ci_workflow_sparse_bulk_exclude() -> None:
    data = _parse(WF / "ci.yml")
    for job_name in ("validate", "test"):
        steps = data["jobs"][job_name]["steps"]
        checkout = next(s for s in steps if str(s.get("uses", "")).startswith("actions/checkout"))
        sc = (checkout.get("with") or {}).get("sparse-checkout", "")
        for ex in BULK_EXCLUSIONS:
            assert ex in sc, f"ci.yml {job_name} missing {ex}"
        for inc in CI_LEAN_SPARSE_INCLUDES:
            assert inc in sc, f"ci.yml {job_name} missing include {inc}"


def test_ci_main_nightly_test_jobs_use_full_checkout() -> None:
    data = _parse(WF / "ci-main-nightly.yml")
    for job_name in ("validate", "test"):
        steps = data["jobs"][job_name]["steps"]
        checkout = next(s for s in steps if str(s.get("uses", "")).startswith("actions/checkout"))
        assert (checkout.get("with") or {}).get("sparse-checkout") is None, job_name


def test_ci_main_nightly_refreshes_durations_after_shard_runs() -> None:
    data = _parse(WF / "ci-main-nightly.yml")
    refresh = data["jobs"]["refresh-ci-pytest-durations"]
    assert refresh["if"] == "${{ always() && needs.test.result != 'skipped' }}"
    upload = next(
        s
        for s in data["jobs"]["test"]["steps"]
        if s.get("uses", "").startswith("actions/upload-artifact")
    )
    assert upload.get("if") == "always()"


def test_bulk_exclude_workflows() -> None:
    for name in sorted(
        {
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
            "ci-fix-responder.yml",
        }
    ):
        steps = _checkout_steps(_parse(WF / name))
        assert steps, name
        for step in steps:
            sc = (step.get("with") or {}).get("sparse-checkout", "")
            for ex in BULK_EXCLUSIONS:
                assert ex in sc, f"{name} missing {ex}"
