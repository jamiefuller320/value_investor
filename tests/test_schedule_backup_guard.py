"""GitHub schedule backups skip slots the cron-job.org primary already covered."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

GUARD = Path("scripts/schedule_backup_guard.js").resolve()
WORKFLOWS = Path(".github/workflows")
GUARDED = {
    "euro-ingest-loop.yml": ("euro-ingest-loop", "check"),
    "library-ingest-sprint.yml": ("library-ingest-sprint", "check"),
    "library-ingest-sprint-2.yml": ("library-ingest-sprint-2", "check"),
    "library-ingest-maintenance.yml": ("library-ingest-maintenance", "check"),
    "ingest-loop.yml": ("ftse-ingest-loop", "check"),
    "universe-filing-archive-pack.yml": ("universe-filing-archive-pack", "archive-pack"),
    "library-cold-dual-write.yml": ("library-cold-dual-write", "sync"),
}

node = shutil.which("node")


def _run_guard(event: str, schedule: str, now: str, runs: list[dict]) -> dict:
    script = f"""
const guard = require({json.dumps(str(GUARD))});
const outputs = {{}};
const core = {{ setOutput: (k, v) => {{ outputs[k] = v; }}, info: () => {{}} }};
const github = {{ rest: {{ actions: {{ listWorkflowRuns: async () => ({{ data: {{ workflow_runs: {json.dumps(runs)} }} }}) }} }} }};
const context = {{ eventName: {json.dumps(event)}, payload: {{ schedule: {json.dumps(schedule)} }},
  repo: {{ owner: 'o', repo: 'r' }}, runId: 999 }};
guard({{ github, context, core, workflowId: 'x.yml', now: new Date({json.dumps(now)}) }})
  .then((skip) => console.log(JSON.stringify({{ skip, outputs }})));
"""
    out = subprocess.run([node, "-e", script], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def _run(
    run_id: int,
    event: str,
    created: str,
    status: str = "completed",
    conclusion: str | None = "success",
) -> dict:
    if status != "completed":
        conclusion = None
    return {
        "id": run_id,
        "event": event,
        "created_at": created,
        "status": status,
        "conclusion": conclusion,
    }


@pytest.mark.skipif(node is None, reason="node not installed")
def test_late_backup_skips_when_primary_dispatched_for_its_slot() -> None:
    result = _run_guard(
        "schedule",
        "45 13 * * *",
        "2026-12-19T16:20:00Z",
        [
            _run(999, "schedule", "2026-12-19T16:20:00Z", "in_progress"),
            _run(1, "workflow_dispatch", "2026-12-19T13:45:29Z"),
        ],
    )
    assert result == {"skip": True, "outputs": {"skip": "true"}}


@pytest.mark.skipif(node is None, reason="node not installed")
def test_backup_runs_when_primary_missed_the_slot() -> None:
    result = _run_guard(
        "schedule",
        "45 13 * * *",
        "2026-12-19T16:20:00Z",
        [
            _run(999, "schedule", "2026-12-19T16:20:00Z", "in_progress"),
            _run(1, "workflow_dispatch", "2026-12-19T10:45:29Z"),
            _run(2, "schedule", "2026-12-19T14:00:00Z"),
        ],
    )
    assert result["skip"] is False


@pytest.mark.skipif(node is None, reason="node not installed")
@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "timed_out"])
def test_failed_or_cancelled_primary_does_not_cover_the_slot(conclusion: str) -> None:
    result = _run_guard(
        "schedule",
        "45 13 * * *",
        "2026-12-19T16:20:00Z",
        [
            _run(999, "schedule", "2026-12-19T16:20:00Z", "in_progress"),
            _run(1, "workflow_dispatch", "2026-12-19T13:45:29Z", conclusion=conclusion),
        ],
    )
    assert result == {"skip": False, "outputs": {"skip": "false"}}


@pytest.mark.skipif(node is None, reason="node not installed")
def test_backup_skips_while_a_primary_run_is_active() -> None:
    result = _run_guard(
        "schedule",
        "45 13 * * *",
        "2026-12-19T13:50:00Z",
        [_run(1, "workflow_dispatch", "2026-12-19T10:45:29Z", "in_progress")],
    )
    assert result["skip"] is True


@pytest.mark.skipif(node is None, reason="node not installed")
def test_slot_rolls_back_a_day_after_midnight() -> None:
    result = _run_guard(
        "schedule",
        "0 22 * * *",
        "2026-12-20T00:39:08Z",
        [_run(1, "workflow_dispatch", "2026-12-19T22:01:07Z")],
    )
    assert result["skip"] is True


@pytest.mark.skipif(node is None, reason="node not installed")
def test_catchup_backup_skips_when_primary_dispatched_at_block_start() -> None:
    result = _run_guard(
        "schedule",
        "15 */3 * * *",
        "2026-12-24T09:20:00Z",
        [
            _run(999, "schedule", "2026-12-24T09:20:00Z", "in_progress"),
            _run(1, "workflow_dispatch", "2026-12-24T09:00:12Z"),
        ],
    )
    assert result == {"skip": True, "outputs": {"skip": "true"}}


@pytest.mark.skipif(node is None, reason="node not installed")
def test_dispatch_runs_are_never_skipped() -> None:
    result = _run_guard(
        "workflow_dispatch",
        "",
        "2026-12-19T13:45:30Z",
        [_run(1, "workflow_dispatch", "2026-12-19T13:45:29Z", "in_progress")],
    )
    assert result == {"skip": False, "outputs": {"skip": "false"}}


@pytest.mark.parametrize("workflow", sorted(GUARDED))
def test_backups_use_their_own_group_and_guard_first(workflow: str) -> None:
    base, first_job = GUARDED[workflow]
    data = yaml.safe_load((WORKFLOWS / workflow).read_text(encoding="utf-8"))
    group = data["concurrency"]["group"]
    assert group == f"{base}${{{{ github.event_name == 'schedule' && '-backup' || '' }}}}"
    jobs = data["jobs"]
    guard_steps = jobs["backup_guard"]["steps"]
    assert guard_steps[0]["with"]["sparse-checkout"] == "scripts/schedule_backup_guard.js"
    assert f"workflowId: '{workflow}'" in guard_steps[1]["with"]["script"]
    if workflow == "euro-ingest-loop.yml":
        assert jobs["backup_guard"]["needs"] == "schedule_promise"
        assert jobs[first_job]["needs"] == ["schedule_promise", "backup_guard"]
        assert (
            jobs[first_job]["if"]
            == "needs.schedule_promise.outputs.skip_workflow != 'true' && "
            "needs.backup_guard.outputs.skip != 'true'"
        )
    else:
        assert jobs[first_job]["needs"] == "backup_guard"
        assert jobs[first_job]["if"] == "needs.backup_guard.outputs.skip != 'true'"
    perms = data["permissions"]
    assert perms.get("actions") in {"read", "write"}


@pytest.mark.parametrize(
    "workflow,job,group",
    [
        ("library-ingest-sprint.yml", "library-ingest-sprint", "library-ingest-sprint-work"),
        ("library-ingest-sprint-2.yml", "library-ingest-sprint-2", "library-ingest-sprint-2-work"),
        (
            "library-ingest-maintenance.yml",
            "library-ingest-maintenance",
            "library-ingest-maintenance-work",
        ),
        ("ingest-loop.yml", "ingest-loop", "ftse-ingest-loop-work"),
    ],
)
def test_heavy_job_serialises_backup_and_primary(workflow: str, job: str, group: str) -> None:
    data = yaml.safe_load((WORKFLOWS / workflow).read_text(encoding="utf-8"))
    assert data["jobs"][job]["concurrency"] == {"group": group, "cancel-in-progress": False}


def test_archive_job_leaves_room_for_the_commit() -> None:
    data = yaml.safe_load((WORKFLOWS / "universe-filing-archive-pack.yml").read_text("utf-8"))
    job = data["jobs"]["archive-pack"]
    steps = {step.get("name") or step.get("uses"): step for step in job["steps"]}
    pack = steps["Run gated archive pack (thin apply / suspend fail-open)"]
    commit = steps["Commit pack run + bottleneck review + status panel"]
    assert job["timeout-minutes"] >= 2 + pack["timeout-minutes"] + commit["timeout-minutes"]
