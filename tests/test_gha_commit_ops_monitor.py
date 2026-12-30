"""Retry ops-monitor commits so ingest/queue races do not leave stale warnings."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import textwrap
from pathlib import Path

SCRIPT = Path("scripts/gha_commit_ops_monitor.sh")
WORKFLOW = Path(".github/workflows/ops-monitor.yml")


def _git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=check,
        capture_output=True,
        text=True,
    )


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _seed_repo(tmp_path: Path) -> tuple[Path, Path]:
    remote = tmp_path / "remote.git"
    work = tmp_path / "work"
    _git(tmp_path, "init", "--bare", str(remote))
    _git(tmp_path, "-C", str(remote), "symbolic-ref", "HEAD", "refs/heads/main")
    _git(tmp_path, "clone", str(remote), str(work))
    _git(work, "config", "user.email", "test@example.com")
    _git(work, "config", "user.name", "test")

    _write_json(work / "docs" / "data" / "ops_status.json", {"run_at": "old", "overall": "ok"})
    _write_json(work / "docs" / "data" / "ops_monitor_log.json", {"entries": []})
    _write_json(
        work / "docs" / "data" / "engineering_tasks.json",
        {"tasks": [{"id": "eng-1", "status": "open"}]},
    )
    scripts_dir = work / "scripts"
    scripts_dir.mkdir()
    for name in (
        "gha_commit_ops_monitor.sh",
        "gha_commit_artifacts.sh",
        "gha_fast_push.sh",
    ):
        script = scripts_dir / name
        script.write_text(Path("scripts", name).read_text(encoding="utf-8"), encoding="utf-8")
        script.chmod(script.stat().st_mode | stat.S_IEXEC)

    _git(work, "add", "docs", "scripts")
    _git(work, "commit", "-m", "seed")
    _git(work, "branch", "-M", "main")
    _git(work, "push", "-u", "origin", "main")
    return remote, work


def _install_pre_receive(remote: Path, *, reject_first_n: int) -> Path:
    hook = remote / "hooks" / "pre-receive"
    count = remote / "reject_count"
    count.write_text("0\n", encoding="utf-8")
    hook.write_text(
        textwrap.dedent(
            f"""\
            #!/usr/bin/env bash
            set -euo pipefail
            count_file="{count}"
            n=$(cat "$count_file")
            n=$((n + 1))
            echo "$n" > "$count_file"
            if [ "$n" -le {int(reject_first_n)} ]; then
              echo "test race: reject push $n" >&2
              exit 1
            fi
            exit 0
            """
        ),
        encoding="utf-8",
    )
    hook.chmod(hook.stat().st_mode | stat.S_IEXEC)
    return count


def _run_script(work: Path, *, attempts: str = "5") -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "GHA_COMMIT_ATTEMPTS": attempts,
        "GHA_COMMIT_SLEEP_BASE": "0",
        "GIT_AUTHOR_NAME": "test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
    }
    return subprocess.run(
        ["bash", "scripts/gha_commit_ops_monitor.sh"],
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_ops_monitor_commit_retries_after_main_race(tmp_path: Path):
    remote, work = _seed_repo(tmp_path)
    _install_pre_receive(remote, reject_first_n=1)
    _write_json(work / "docs" / "data" / "ops_status.json", {"run_at": "new", "overall": "warn"})

    result = _run_script(work)
    assert result.returncode == 0, textwrap.dedent(
        f"""
        ops monitor retry script failed
        stdout: {result.stdout}
        stderr: {result.stderr}
        """
    )
    assert "attempt 2/5" in result.stdout
    latest = tmp_path / "latest"
    _git(tmp_path, "clone", str(remote), str(latest))
    assert _read_json(latest / "docs" / "data" / "ops_status.json")["run_at"] == "new"


def test_ops_monitor_commit_persists_stalled_trace_store(tmp_path: Path):
    """Stalled trace JSON is written by check_complete_names_stalled_trace but only lands on main via this script."""
    remote, work = _seed_repo(tmp_path)
    trace_payload = {
        "schema_version": 1,
        "generated_at": "2026-12-22T02:33:12+00:00",
        "as_of": "2026-12-22",
        "traces": [{"key": "aim:KETL.L", "blockers": ["sector_verdict"]}],
        "loop_hint_target_ids": ["sector_verdict"],
    }
    _write_json(work / "docs" / "data" / "complete_names_stalled_trace.json", trace_payload)
    _write_json(
        work / "docs" / "data" / "ops_status.json",
        {"run_at": "trace-run", "overall": "warn"},
    )

    result = _run_script(work)
    assert result.returncode == 0, result.stderr

    latest = tmp_path / "stalled-trace-clone"
    _git(tmp_path, "clone", str(remote), str(latest))
    committed = _read_json(latest / "docs" / "data" / "complete_names_stalled_trace.json")
    assert committed["traces"][0]["key"] == "aim:KETL.L"


def test_ops_monitor_commit_skips_raced_engineering_tasks(tmp_path: Path):
    remote, work = _seed_repo(tmp_path)
    other = tmp_path / "other"
    _git(tmp_path, "clone", str(remote), str(other))
    _git(other, "config", "user.email", "other@example.com")
    _git(other, "config", "user.name", "other")
    _write_json(
        other / "docs" / "data" / "engineering_tasks.json",
        {"tasks": [{"id": "eng-1", "status": "merged"}]},
    )
    _git(other, "add", "docs/data/engineering_tasks.json")
    _git(other, "commit", "-m", "concurrent queue")
    _git(other, "push", "origin", "main")

    _write_json(work / "docs" / "data" / "ops_status.json", {"run_at": "fresh", "overall": "fail"})
    _write_json(
        work / "docs" / "data" / "engineering_tasks.json",
        {"tasks": [{"id": "eng-1", "status": "open"}, {"id": "eng-stale-draft", "status": "open"}]},
    )

    result = _run_script(work)
    assert result.returncode == 0, result.stderr
    assert "Skipping docs/data/engineering_tasks.json" in result.stderr
    latest = tmp_path / "latest"
    _git(tmp_path, "clone", str(remote), str(latest))
    assert _read_json(latest / "docs" / "data" / "ops_status.json")["run_at"] == "fresh"
    tasks = _read_json(latest / "docs" / "data" / "engineering_tasks.json")["tasks"]
    assert tasks == [{"id": "eng-1", "status": "merged"}]


def test_ops_monitor_commit_keeps_queue_edits_when_main_unchanged(tmp_path: Path):
    remote, work = _seed_repo(tmp_path)
    _write_json(work / "docs" / "data" / "ops_status.json", {"run_at": "fresh", "overall": "ok"})
    _write_json(
        work / "docs" / "data" / "engineering_tasks.json",
        {"tasks": [{"id": "eng-1", "status": "open"}, {"id": "eng-2", "status": "open"}]},
    )
    result = _run_script(work)
    assert result.returncode == 0, result.stderr
    latest = tmp_path / "latest"
    _git(tmp_path, "clone", str(remote), str(latest))
    ids = [
        row["id"]
        for row in _read_json(latest / "docs" / "data" / "engineering_tasks.json")["tasks"]
    ]
    assert ids == ["eng-1", "eng-2"]


def test_ops_monitor_commit_persists_workflow_run_health_hub_owned_only(tmp_path: Path):
    """Hub must be OWNED-only; listing it in OPTIONAL skips the owned overlay entirely."""
    remote, work = _seed_repo(tmp_path)
    hub = {
        "schema_version": 1,
        "updated_at": "2026-12-30T08:49:57Z",
        "open_count": 0,
        "items": [],
    }
    _write_json(work / "docs" / "data" / "workflow_run_health_hub.json", hub)
    _write_json(
        work / "docs" / "data" / "ops_status.json", {"run_at": "hub-run", "overall": "fail"}
    )
    result = _run_script(work)
    assert result.returncode == 0, result.stderr
    latest = tmp_path / "hub-clone"
    _git(tmp_path, "clone", str(remote), str(latest))
    committed = _read_json(latest / "docs" / "data" / "workflow_run_health_hub.json")
    assert committed["updated_at"] == "2026-12-30T08:49:57Z"


def test_ops_monitor_workflow_health_stores_owned_not_optional() -> None:
    text = SCRIPT.read_text(encoding="utf-8")
    owned_line = next(
        line for line in text.splitlines() if "GHA_COMMIT_OWNED" in line and ":-" in line
    )
    optional_line = next(
        line for line in text.splitlines() if "GHA_COMMIT_OPTIONAL" in line and ":-" in line
    )
    for path in (
        "docs/data/workflow_run_health_hub.json",
        "docs/data/workflow_run_health.json",
        "docs/data/meta_workflow_health.json",
    ):
        assert path in owned_line
        assert path not in optional_line


def test_ops_monitor_commit_adds_new_optional_store(tmp_path: Path):
    remote, work = _seed_repo(tmp_path)
    _write_json(work / "docs" / "data" / "ops_status.json", {"run_at": "fresh", "overall": "ok"})
    _write_json(work / "docs" / "data" / "track_statistics.json", {"tracks": {}})
    result = _run_script(work)
    assert result.returncode == 0, result.stderr
    assert "Skipping docs/data/track_statistics.json" not in result.stderr
    latest = tmp_path / "latest"
    _git(tmp_path, "clone", str(remote), str(latest))
    assert _read_json(latest / "docs" / "data" / "track_statistics.json") == {"tracks": {}}


def test_ops_monitor_workflow_commits_after_monitor_exit() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "scripts/gha_commit_ops_monitor.sh" in text
    assert "stefanzweifel/git-auto-commit-action@v6" not in text
    monitor_idx = text.index("Run ops monitor")
    commit_idx = text.index("Commit ops monitor artifacts")
    pages_idx = text.index("Deploy dashboard after ops artifacts")
    fail_idx = text.index("Fail job if ops monitor exited non-zero")
    assert monitor_idx < commit_idx < pages_idx < fail_idx
    assert "scripts/dispatch_pages.sh" in text
    assert "tee /tmp/ops_monitor.json" in text
    assert "monitor_rc" in text


def test_ops_monitor_commit_optional_includes_observe_instrument_stores() -> None:
    """L460: raw flip-lag + decision-input stores persist with ops-monitor."""
    text = SCRIPT.read_text(encoding="utf-8")
    assert "docs/data/buy_tier_flip_lag.json" in text
    assert "docs/data/decision_input_inventory.json" in text
    assert "docs/data/library_decision_input_inventory.json" in text
    assert "docs/data/p1_first_run_pin.json" in text
    assert "docs/data/universe_filing_archive_miss_rate.json" in text
    assert "docs/data/observe_utilization.json" in text
    assert "docs/data/lifecycle_maturity_trajectory.json" in text
    assert "docs/data/lifecycle_board.json" in text
    assert "docs/data/sealed_lifecycle.json" in text
    assert "docs/data/human_tasks_board.json" in text
    assert "docs/data/human_task_acks.json" in text
    assert "docs/data/ui_state_reconciliation.json" in text
    assert "docs/data/daily_focus.json" in text
    assert "docs/data/gha_failure_triage.json" in text
    assert "docs/data/daily_focus_acks.json" in text
    assert "docs/data/daily_discuss_inbox.json" in text
    assert "docs/data/daily_hub_history.json" in text
    assert "docs/data/daily_hub_relevance.json" in text
    assert "docs/data/shard_nav_fx_warp.json" in text
    assert "docs/data/combined_tagged_learning.json" in text
    assert "docs/data/post_hsr_policy.json" in text
    assert "docs/data/post_sell_cue_digest.json" in text
    assert "docs/data/n200_tech_timing_observe.json" in text
    assert "docs/data/n200_tech_timing_registration.json" in text
    assert "docs/data/n201_value_mom_observe.json" in text
    assert "docs/data/n201_value_mom_registration.json" in text
    assert "docs/data/operating_decline_gate.json" in text
    assert "docs/data/sector_headwind_gate.json" in text
    assert "docs/data/sector_label_history.jsonl" in text
    assert "docs/data/strategy_book_memo_log.jsonl" in text
    assert "docs/data/strategy_book_memo_job.json" in text
    assert "docs/data/n206_plain_ey_observe.json" in text
    assert "docs/data/n206_plain_ey_registration.json" in text
    assert "docs/data/n215_technical_veto_observe.json" in text
    assert "docs/data/n215_technical_veto_registration.json" in text
    assert "docs/data/n215_reentry_observe.json" in text
    assert "docs/data/n215_reentry_registration.json" in text
    # Optional (not OWNED) — same race-safe lane as queue_health / observe rollup.
    optional_line = next(
        line for line in text.splitlines() if "GHA_COMMIT_OPTIONAL" in line and ":-" in line
    )
    assert "buy_tier_flip_lag.json" in optional_line
    assert "decision_input_inventory.json" in optional_line
    assert "library_decision_input_inventory.json" in optional_line
    assert "p1_first_run_pin.json" in optional_line
    assert "universe_filing_archive_miss_rate.json" in optional_line
    assert "lifecycle_maturity_trajectory.json" in optional_line
    assert "lifecycle_board.json" in optional_line
    assert "sealed_lifecycle.json" in optional_line
    assert "human_tasks_board.json" in optional_line
    assert "human_task_acks.json" in optional_line
    assert "entry_blind_review_queue.json" in optional_line
    assert "entry_news_polarity.json" in optional_line
    assert "parallel_timing_lenses.json" in optional_line
    assert "ui_state_reconciliation.json" in optional_line
    assert "daily_focus.json" in optional_line
    assert "gha_failure_triage.json" in optional_line
    assert "daily_hub_history.json" in optional_line
    assert "daily_hub_relevance.json" in optional_line
    assert "ops_weekly_digest.json" in optional_line
    assert "shard_nav_fx_warp.json" in optional_line
    assert "combined_tagged_learning.json" in optional_line
    assert "post_hsr_policy.json" in optional_line
    assert "screen_premise_backtest.json" in optional_line
    assert "screen_premise_dividend_cache.json" in optional_line
    assert "track_statistics.json" in optional_line
    assert "total_return_view.json" in optional_line
    assert "hold_period_counterfactual.json" in optional_line
    assert "post_sell_cue_digest.json" in optional_line
    assert "n200_tech_timing_observe.json" in optional_line
    assert "n200_tech_timing_registration.json" in optional_line
    assert "n201_value_mom_observe.json" in optional_line
    assert "n201_value_mom_registration.json" in optional_line
    assert "operating_decline_gate.json" in optional_line
    assert "sector_headwind_gate.json" in optional_line
    assert "sector_label_history.jsonl" in optional_line
    assert "strategy_book_memo_log.jsonl" in optional_line
    assert "strategy_book_memo_job.json" in optional_line
    assert "strategy_book_review_queue.json" in optional_line
    assert "strategy_book_review_pack.json" in optional_line
    assert "strategy-book-version-review-*-pack.generated.md" in optional_line
    assert "strategy_book_post_sale_notes.json" in optional_line
    assert "strategy_book_post_exit_counterfactual.json" in optional_line
    assert "strategy_book_review_labels.json" in optional_line
    assert "strategy_book_observe.json" not in optional_line
    assert "strategy_book_replay.json" not in optional_line
    assert "strategy_book_gate_log.jsonl" not in optional_line
    assert "strategy_book_closes.json" not in optional_line
    assert "strategy_book_forward_status.json" not in optional_line
    assert "strategy_book_us_rehearsal.json" not in optional_line
    assert "strategy_book_uk_replay.json" not in optional_line
    assert "strategy_book_exit_lab.json" not in optional_line
    assert "agent_usage_log.jsonl" not in text
    assert "agent_usage_weekly.json" not in optional_line
    assert "n206_plain_ey_observe.json" in optional_line
    assert "n206_plain_ey_registration.json" in optional_line
    assert "n215_technical_veto_observe.json" in optional_line
    assert "n215_technical_veto_registration.json" in optional_line
    assert "n215_reentry_observe.json" in optional_line
    assert "n215_reentry_registration.json" in optional_line
    assert "two_lot_replay.json" in optional_line
    assert "sec_companyfacts_coverage.json" in optional_line
    assert "hkex_direct_coverage.json" in optional_line
    assert "amf_direct_coverage.json" in optional_line
    assert "cision_direct_coverage.json" in optional_line
    assert "assessment_scoreboard.json" in optional_line
    assert "paper_halt.json" in optional_line
    assert "complete_names.json" in optional_line
    assert "complete_names_stalled_trace.json" in optional_line
    owned_line = next(
        line for line in text.splitlines() if "GHA_COMMIT_OWNED" in line and ":-" in line
    )
    assert "docs/data/agent_usage " in owned_line
    assert "docs/data/gate_history " in owned_line
    assert "agent_usage_cost_backfill.json" in owned_line
    assert "agent_usage_weekly.json" in owned_line
    assert "buy_tier_flip_lag.json" not in owned_line
    assert "decision_input_inventory.json" not in owned_line
    assert "p1_first_run_pin.json" not in owned_line
    assert "universe_filing_archive_miss_rate.json" not in owned_line
    assert "lifecycle_maturity_trajectory.json" not in owned_line
    assert "lifecycle_board.json" not in owned_line
    assert "human_tasks_board.json" not in owned_line
    assert "shard_nav_fx_warp.json" not in owned_line
    assert "combined_tagged_learning.json" not in owned_line
    assert "screen_premise_backtest.json" not in owned_line
    assert "track_statistics.json" not in owned_line
    assert "total_return_view.json" not in owned_line
    assert "hold_period_counterfactual.json" not in owned_line
    assert "post_sell_cue_digest.json" not in owned_line
    assert "two_lot_replay.json" not in owned_line
    assert "sec_companyfacts_coverage.json" not in owned_line
    assert "hkex_direct_coverage.json" not in owned_line
    assert "amf_direct_coverage.json" not in owned_line
    assert "cision_direct_coverage.json" not in owned_line
    assert "assessment_scoreboard.json" not in owned_line
    assert "paper_halt.json" not in owned_line
    assert "sector_label_history.jsonl" not in owned_line
    assert "strategy_book_review_queue.json" not in owned_line
    assert "strategy_book_post_sale_notes.json" not in owned_line
    assert "strategy_book_review_labels.json" not in owned_line
    assert "strategy_book_observe.json" not in owned_line
    assert "strategy_book_replay.json" not in owned_line
    assert "strategy_book_gate_log.jsonl" not in owned_line
    assert "strategy_book_closes.json" not in owned_line
    assert "strategy_book_forward_status.json" not in owned_line
    assert "strategy_book_us_rehearsal.json" not in owned_line
    assert "strategy_book_uk_replay.json" not in owned_line
    assert "strategy_book_exit_lab.json" not in owned_line


def test_ops_monitor_commit_adds_memo_files_the_job_wrote(tmp_path: Path):
    remote, work = _seed_repo(tmp_path)
    memo = work / "docs" / "data" / "research" / "SCT.L" / "research.json"
    _write_json(memo, {"research_verdict": "accumulate"})
    untouched = work / "docs" / "data" / "research" / "SCT.L" / "sources" / "x.json"
    _write_json(untouched, {"ingest": True})
    _write_json(
        work / "docs" / "data" / "strategy_book_memo_job.json",
        {
            "generated_at": "2026-11-10T21:08:45+00:00",
            "written_paths": ["docs/data/research/SCT.L/research.json", "../outside.txt"],
        },
    )
    result = _run_script(work)
    assert result.returncode == 0, result.stderr
    latest = tmp_path / "latest"
    _git(tmp_path, "clone", str(remote), str(latest))
    committed = latest / "docs" / "data" / "research" / "SCT.L"
    assert _read_json(committed / "research.json") == {"research_verdict": "accumulate"}
    assert not (committed / "sources" / "x.json").exists()
