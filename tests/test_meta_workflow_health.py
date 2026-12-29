"""PR7 meta lane workflow health."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from value_investor.meta_workflow_health import (
    META_FAILURE_PREFIX,
    apply_meta_workflow_ladder,
    check_meta_workflow_failures,
    classify_meta_failure_log,
    scan_meta_failures_from_runs,
)

NOW = datetime(2026, 12, 29, 18, 0, tzinfo=UTC)


def test_classify_coalesce_json_and_excludes_pat():
    spec = classify_meta_failure_log(
        "serial-workflow-coalesce-dispatch.yml",
        "json.decoder.JSONDecodeError: Extra data: line 1 column 53",
    )
    assert spec is not None
    assert spec["signature"] == "meta/coalesce_json_decode"
    assert (
        classify_meta_failure_log(
            "serial-workflow-coalesce-dispatch.yml",
            "WORKFLOW_DISPATCH_PAT missing for queue dispatch",
        )
        is None
    )


def test_classify_eng_agent_and_import_cron():
    assert classify_meta_failure_log(
        "engineering-agent.yml", "No open engineering tasks in queue"
    )
    assert classify_meta_failure_log("import-ingest-crons.yml", "HTTPError 401 Unauthorized")


def test_daily_deduped_finding(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "meta_workflow_health.json").write_text(
        json.dumps(
            {
                "signatures": {
                    "meta/coalesce_json_decode": {
                        "last_local_date": "2026-12-29",
                        "latest_run_id": "1",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    runs = {
        "serial-workflow-coalesce-dispatch.yml": [
            {
                "id": 1,
                "conclusion": "failure",
                "created_at": NOW.isoformat(),
                "head_branch": "main",
                "event": "workflow_dispatch",
            }
        ]
    }
    logs = {"1": "JSONDecodeError: Extra data"}
    findings = check_meta_workflow_failures(
        data_dir=data_dir,
        now=NOW,
        runs_by_workflow=runs,
        logs_by_run_id=logs,
    )
    assert findings == []


def test_finding_and_t2_apply(tmp_path: Path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    tasks_path = data_dir / "engineering_tasks.json"
    tasks_path.write_text(json.dumps({"tasks": []}), encoding="utf-8")
    (data_dir / "self_heal_log.json").write_text(json.dumps({"entries": []}))
    (data_dir / "self_heal_config.json").write_text(json.dumps({"cron_cooloff_hours": 6}))
    runs = scan_meta_failures_from_runs(
        {
            "import-ingest-crons.yml": [
                {
                    "id": 55,
                    "conclusion": "failure",
                    "created_at": NOW.isoformat(),
                    "html_url": "https://example/run/55",
                    "head_branch": "main",
                    "event": "push",
                }
            ]
        },
        logs_by_run_id={"55": "requests.exceptions.HTTPError: 401 Client Error"},
        now=NOW,
    )
    assert len(runs) == 1
    findings = check_meta_workflow_failures(
        data_dir=data_dir,
        now=NOW,
        runs_by_workflow={
            "import-ingest-crons.yml": [
                {
                    "id": 55,
                    "conclusion": "failure",
                    "created_at": NOW.isoformat(),
                    "html_url": "https://example/run/55",
                    "head_branch": "main",
                    "event": "push",
                }
            ]
        },
        logs_by_run_id={"55": "HTTP 401 Unauthorized"},
    )
    assert any(f.title.startswith(META_FAILURE_PREFIX) for f in findings)
    apply_results = apply_meta_workflow_ladder(
        findings,
        apply=True,
        data_dir=data_dir,
        tasks_path=tasks_path,
        now=NOW,
    )
    assert any(r.get("action") == "meta_fix_authority_t2_task" for r in apply_results)
    tasks = json.loads(tasks_path.read_text())["tasks"]
    assert len(tasks) == 1
    assert tasks[0]["source"] == "workflow_fix_authority"