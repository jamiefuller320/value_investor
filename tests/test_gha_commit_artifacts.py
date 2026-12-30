"""Shared GHA artifact commit helper (L348) for email-report, library-grow, epoch0-weekday."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import textwrap
from pathlib import Path

SCRIPT = Path("scripts/gha_commit_artifacts.sh")
EMAIL_WORKFLOW = Path(".github/workflows/email-report.yml")
LIBRARY_WORKFLOW = Path(".github/workflows/library-grow.yml")
EPOCH0_WEEKDAY_WORKFLOW = Path(".github/workflows/library-epoch0-weekday.yml")


def _git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=check,
        capture_output=True,
        text=True,
    )


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _seed_repo(tmp_path: Path) -> tuple[Path, Path]:
    remote = tmp_path / "remote.git"
    work = tmp_path / "work"
    _git(tmp_path, "init", "--bare", str(remote))
    _git(tmp_path, "-C", str(remote), "symbolic-ref", "HEAD", "refs/heads/main")
    _git(tmp_path, "clone", str(remote), str(work))
    _git(work, "config", "user.email", "test@example.com")
    _git(work, "config", "user.name", "test")

    _write(work / "docs" / "data" / "latest.json", "{}\n")
    scripts_dir = work / "scripts"
    scripts_dir.mkdir()
    for name in ("gha_commit_artifacts.sh", "gha_fast_push.sh"):
        script = scripts_dir / name
        script.write_text(Path("scripts", name).read_text(encoding="utf-8"), encoding="utf-8")
        script.chmod(script.stat().st_mode | stat.S_IEXEC)

    _git(work, "add", "docs", "scripts")
    _git(work, "commit", "-m", "seed")
    _git(work, "branch", "-M", "main")
    _git(work, "push", "-u", "origin", "main")
    return remote, work


def _install_pre_receive(remote: Path, *, reject_first_n: int) -> None:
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


def _run_script(
    work: Path,
    *,
    owned: str,
    message: str = "chore: test artifacts [skip ci]",
    attempts: str = "5",
    exclude: str | None = None,
) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "GHA_COMMIT_OWNED": owned,
        "COMMIT_MESSAGE": message,
        "GHA_COMMIT_LABEL": "Test artifacts",
        "GHA_COMMIT_ATTEMPTS": attempts,
        "GHA_COMMIT_SLEEP_BASE": "0",
        "GIT_AUTHOR_NAME": "test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
    }
    if exclude is not None:
        env["GHA_COMMIT_EXCLUDE"] = exclude
    return subprocess.run(
        ["bash", "scripts/gha_commit_artifacts.sh"],
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_artifact_commit_owned_path_adds_brand_new_untracked_file(tmp_path: Path):
    """Owned overlay must land a path that does not yet exist on origin/main."""
    remote, work = _seed_repo(tmp_path)
    path = work / "docs" / "data" / "brand_new_owned.json"
    _write(path, json.dumps({"schema_version": 1, "generated_at": "2026-12-30T00:00:00Z"}) + "\n")
    result = _run_script(work, owned="docs/data/brand_new_owned.json")
    assert result.returncode == 0, result.stderr
    latest = tmp_path / "brand-new-clone"
    _git(tmp_path, "clone", str(remote), str(latest))
    assert (
        json.loads((latest / "docs" / "data" / "brand_new_owned.json").read_text())[
            "schema_version"
        ]
        == 1
    )


def test_artifact_owned_snapshot_omits_paths_also_listed_as_optional(tmp_path: Path):
    """Dual-listed paths are skipped in the owned collector (`if path in optional: continue`)."""
    remote, work = _seed_repo(tmp_path)
    rel = "docs/data/dual_listed.json"
    _write(work / rel, json.dumps({"x": 1}) + "\n")
    env = {
        **os.environ,
        "GHA_COMMIT_OWNED": rel,
        "GHA_COMMIT_OPTIONAL": rel,
        "COMMIT_MESSAGE": "chore: dual list test [skip ci]",
        "GHA_COMMIT_LABEL": "Test dual",
        "GHA_COMMIT_ATTEMPTS": "3",
        "GHA_COMMIT_SLEEP_BASE": "0",
        "GIT_AUTHOR_NAME": "test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
    }
    result = subprocess.run(
        ["bash", "scripts/gha_commit_artifacts.sh"],
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "0 changed owned" in result.stdout


def test_artifact_commit_preserves_untracked_files_across_main_sync(tmp_path: Path):
    """Email-report Sep-8 mode: untracked research bodies must survive reset+push."""
    remote, work = _seed_repo(tmp_path)
    body = (
        work / "docs" / "research" / "ITV.L" / "sources" / "filings" / "bodies" / "ir_deadbeef.txt"
    )
    _write(body, "filing body from this run\n")
    _write(work / "docs" / "data" / "latest.json", json.dumps({"tickers": 1}) + "\n")

    # Concurrent main advance (as if another automation pushed mid-run).
    other = tmp_path / "other"
    _git(tmp_path, "clone", str(remote), str(other))
    _git(other, "config", "user.email", "other@example.com")
    _git(other, "config", "user.name", "other")
    _write(other / "docs" / "data" / "ops_status.json", '{"overall":"ok"}\n')
    _git(other, "add", "docs/data/ops_status.json")
    _git(other, "commit", "-m", "concurrent")
    _git(other, "push", "origin", "main")

    result = _run_script(work, owned="docs/data docs/research")
    assert result.returncode == 0, textwrap.dedent(
        f"""
        artifact commit failed
        stdout: {result.stdout}
        stderr: {result.stderr}
        """
    )
    latest = tmp_path / "latest"
    _git(tmp_path, "clone", str(remote), str(latest))
    committed_body = (
        latest
        / "docs"
        / "research"
        / "ITV.L"
        / "sources"
        / "filings"
        / "bodies"
        / "ir_deadbeef.txt"
    )
    assert committed_body.read_text(encoding="utf-8") == "filing body from this run\n"
    assert json.loads((latest / "docs" / "data" / "latest.json").read_text(encoding="utf-8")) == {
        "tickers": 1
    }
    assert (latest / "docs" / "data" / "ops_status.json").exists()


def test_artifact_commit_retries_after_push_race(tmp_path: Path):
    remote, work = _seed_repo(tmp_path)
    _install_pre_receive(remote, reject_first_n=1)
    _write(work / "docs" / "data" / "latest.json", '{"n": 2}\n')

    result = _run_script(work, owned="docs/data/latest.json")
    assert result.returncode == 0, result.stderr
    assert "attempt 2/5" in result.stdout
    latest = tmp_path / "latest"
    _git(tmp_path, "clone", str(remote), str(latest))
    assert json.loads((latest / "docs" / "data" / "latest.json").read_text(encoding="utf-8")) == {
        "n": 2
    }


def test_email_and_library_workflows_use_shared_commit_helper() -> None:
    email = EMAIL_WORKFLOW.read_text(encoding="utf-8")
    library = LIBRARY_WORKFLOW.read_text(encoding="utf-8")
    epoch0 = EPOCH0_WEEKDAY_WORKFLOW.read_text(encoding="utf-8")
    assert "scripts/gha_commit_artifacts.sh" in email
    assert "scripts/gha_commit_artifacts.sh" in library
    assert "scripts/gha_commit_artifacts.sh" in epoch0
    assert "stefanzweifel/git-auto-commit-action@v6" not in email
    assert "stefanzweifel/git-auto-commit-action@v6" not in library
    assert "stefanzweifel/git-auto-commit-action@v6" not in epoch0
    assert "git pull --rebase --autostash" not in email
    assert "git pull --rebase --autostash" not in library
    assert "git pull --rebase --autostash" not in epoch0
    assert "changes_detected" in email
    assert "GHA_COMMIT_EXCLUDE" in email
    assert "docs/data/ops_status.json" in email
    assert "docs/data/ops_monitor_log.json" in email
    assert "docs/data/agent_usage_cost_backfill.json" in email
    assert "docs/data/agent_usage_weekly.json" in email
    assert "docs/data/buy_tier_flip_lag.json" in email
    assert "docs/data/decision_input_inventory.json" in email
    assert "docs/data/p1_first_run_pin.json" in email
    assert "docs/data/screen_premise_backtest.json" in email
    assert "docs/data/screen_premise_dividend_cache.json" in email
    assert "docs/data/observe_utilization.json" in email
    assert "docs/data/combined_tagged_learning.json" in email
    assert "docs/data/total_return_view.json" in email
    assert "docs/data/hold_period_counterfactual.json" in email
    assert "docs/data/two_lot_replay.json" in email
    assert "docs/data/sec_companyfacts_coverage.json" in email
    assert "docs/data/hkex_direct_coverage.json" in email
    assert "docs/data/amf_direct_coverage.json" in email
    assert "docs/data/cision_direct_coverage.json" in email
    assert "docs/data/assessment_scoreboard.json" in email
    assert "docs/data/paper_halt.json" in email
    assert "docs/data/lifecycle_maturity_trajectory.json" in email
    assert "docs/data/ui_state_reconciliation.json" in email
    assert "docs/data/daily_focus.json" in email
    assert "docs/data/gha_failure_triage.json" in email
    assert "docs/data/progress_report.json" in email
    assert "docs/data/progress_report.md" in email
    assert "docs/data/project_progress.json" in email
    assert "docs/data/strategy_book_observe.json" in email
    assert "docs/data/strategy_book_replay.json" in email
    assert "docs/data/strategy_book_replay_episodes.json.gz" in email
    assert "docs/data/strategy_book_gate_log.jsonl" in email
    assert "docs/data/strategy_book_closes.json" in email
    assert "docs/data/strategy_book_forward_status.json" in email
    assert "docs/data/strategy_book_us_rehearsal.json" in email
    assert "docs/data/strategy_book_uk_replay.json" in email
    assert "docs/data/strategy_book_exit_lab.json" in email
    assert "docs/data/strategy_book_uk_replay_v1.json" in email
    assert "docs/data/strategy_book_uk_replay_share_coverage.json" in email
    assert "docs/data/strategy_book_exit_lab_round2.json" in email
    assert "docs/data/strategy_book_exit_lab_round3.json" in email
    assert "docs/data/strategy_book_ranking_lab.json" in email
    forward = Path(".github/workflows/strategy-book-forward.yml").read_text(encoding="utf-8")
    assert 'cron: "30 21 * * 1-5"' in forward
    # 135 leaves room after the 105-minute ranking-shadow cap for the later
    # observe steps and the artifact commit. The weekly observe safety ceiling
    # is $640 (1600 memos).
    assert "timeout-minutes: 135" in forward
    forward_job = forward.split("\n  forward:\n", 1)[1]
    # Catalogue-explorer writes main about once a minute. Five retries lost
    # the 2026-12-18 evening walk after the book had already been written.
    assert 'GHA_COMMIT_ATTEMPTS: "30"' in forward_job
    assert "docs/data/strategy_book_observe.json" in forward
    assert "docs/data/strategy_book_fx_rates.json" in forward
    assert "docs/data/strategy_book_proof_board.json" in forward
    assert "docs/data/strategy_book_fair_value.json" in forward
    assert "docs/data/strategy_book_post_exit_counterfactual.json" in forward
    assert "ftse-strategy-book-fair-value" in forward
    assert "ftse-strategy-book-post-exit-counterfactual" in forward
    assert "ftse-strategy-book-fx-rates" in forward
    assert "ftse-strategy-book-proof" in forward
    proof_at = forward.index("ftse-strategy-book-proof")
    assert "continue-on-error: true" in forward[max(0, proof_at - 400) : proof_at]
    assert "docs/data/charts" in forward
    assert "scripts/gha_commit_artifacts.sh" in forward
    assert "strategy_book_memo_log.jsonl" in forward
    assert "PENDING_FILL_MEMO_WRITTEN" in forward
    exclude = email.split("GHA_COMMIT_EXCLUDE:", 1)[1].split("run:", 1)[0]
    assert "docs/data/charts" not in exclude
    assert "docs/data/strategy_book_fx_rates.json" in exclude
    assert "docs/data/strategy_book_proof_board.json" in exclude
    assert "docs/data/strategy_book_fair_value.json" in exclude
    assert "docs/data/strategy_book_post_exit_counterfactual.json" in exclude
    assert "docs/data/strategy_book_us_rehearsal.json" in exclude
    assert "docs/data/strategy_book_uk_replay.json" in exclude
    assert "docs/data/strategy_book_uk_replay_share_coverage.json" in exclude
    assert "docs/data/strategy_book_exit_lab.json" in exclude
    assert "docs/data/paper_automation/markets/**/buy_tier_level/**" in epoch0
    assert "docs/data/library/equal_support_status.json" in epoch0
    commit_step = epoch0.split("Commit epoch-0 weekday artifacts", 1)[1].split(
        "run: bash scripts/gha_commit_artifacts.sh", 1
    )[0]
    assert 'GHA_COMMIT_ATTEMPTS: "30"' in commit_step
    assert "timeout-minutes: 20" in commit_step


def test_artifact_commit_exclude_skips_stale_ops_status(tmp_path: Path):
    """Email docs/data owned overlay must not rewind fresher ops_status (L431)."""
    remote, work = _seed_repo(tmp_path)
    _write(work / "docs" / "data" / "ops_status.json", '{"run_at":"stale"}\n')
    _write(work / "docs" / "data" / "ops_monitor_log.json", '{"entries":[]}\n')
    _write(work / "docs" / "data" / "latest.json", '{"n":1}\n')
    _git(work, "add", "docs/data")
    _git(work, "commit", "-m", "seed ops")
    _git(work, "push", "origin", "main")

    other = tmp_path / "other"
    _git(tmp_path, "clone", str(remote), str(other))
    _git(other, "config", "user.email", "other@example.com")
    _git(other, "config", "user.name", "other")
    _write(other / "docs" / "data" / "ops_status.json", '{"run_at":"fresh"}\n')
    _write(other / "docs" / "data" / "ops_monitor_log.json", '{"entries":[1]}\n')
    _git(other, "add", "docs/data/ops_status.json", "docs/data/ops_monitor_log.json")
    _git(other, "commit", "-m", "ops monitor")
    _git(other, "push", "origin", "main")

    # Email job still has stale checkout copies under docs/data.
    _write(work / "docs" / "data" / "latest.json", '{"n":2}\n')
    _write(work / "docs" / "data" / "ops_status.json", '{"run_at":"stale"}\n')
    _write(work / "docs" / "data" / "ops_monitor_log.json", '{"entries":[]}\n')

    result = _run_script(
        work,
        owned="docs/data",
        exclude="docs/data/ops_status.json docs/data/ops_monitor_log.json",
    )
    assert result.returncode == 0, result.stderr
    assert "Excluding docs/data/ops_status.json" in result.stderr
    assert "Excluding docs/data/ops_monitor_log.json" in result.stderr

    latest = tmp_path / "latest"
    _git(tmp_path, "clone", str(remote), str(latest))
    assert json.loads((latest / "docs" / "data" / "latest.json").read_text(encoding="utf-8")) == {
        "n": 2
    }
    assert json.loads(
        (latest / "docs" / "data" / "ops_status.json").read_text(encoding="utf-8")
    ) == {"run_at": "fresh"}
    assert json.loads(
        (latest / "docs" / "data" / "ops_monitor_log.json").read_text(encoding="utf-8")
    ) == {"entries": [1]}


def test_artifact_commit_preserves_newer_generated_at(tmp_path: Path):
    """Owned JSON overlay must not rewind a fresher remote generated_at (L484)."""
    remote, work = _seed_repo(tmp_path)
    _write(
        work / "docs" / "data" / "progress_report.json",
        json.dumps({"generated_at": "2026-09-22T08:34:03+00:00", "defer": ["L121"]}) + "\n",
    )
    _write(work / "docs" / "data" / "latest.json", '{"n":1}\n')
    _git(work, "add", "docs/data")
    _git(work, "commit", "-m", "seed progress")
    _git(work, "push", "origin", "main")

    other = tmp_path / "other"
    _git(tmp_path, "clone", str(remote), str(other))
    _git(other, "config", "user.email", "other@example.com")
    _git(other, "config", "user.name", "other")
    _write(
        other / "docs" / "data" / "progress_report.json",
        json.dumps({"generated_at": "2026-09-28T12:00:00+00:00", "defer": []}) + "\n",
    )
    _git(other, "add", "docs/data/progress_report.json")
    _git(other, "commit", "-m", "progress refresh")
    _git(other, "push", "origin", "main")

    # Email job rewrote the stale snapshot (different body, older generated_at).
    _write(work / "docs" / "data" / "latest.json", '{"n":2}\n')
    _write(
        work / "docs" / "data" / "progress_report.json",
        json.dumps(
            {
                "generated_at": "2026-09-22T08:34:03+00:00",
                "defer": ["L121"],
                "touched": True,
            }
        )
        + "\n",
    )

    result = _run_script(work, owned="docs/data")
    assert result.returncode == 0, result.stderr
    assert "Preserving newer origin/main docs/data/progress_report.json" in result.stderr

    latest = tmp_path / "latest"
    _git(tmp_path, "clone", str(remote), str(latest))
    assert json.loads((latest / "docs" / "data" / "latest.json").read_text(encoding="utf-8")) == {
        "n": 2
    }
    progress = json.loads(
        (latest / "docs" / "data" / "progress_report.json").read_text(encoding="utf-8")
    )
    assert progress["generated_at"] == "2026-09-28T12:00:00+00:00"
    assert progress["defer"] == []


def test_artifact_commit_preserves_newer_chart_last_date(tmp_path: Path):
    """A late chart refresh must not rewind a committed close."""
    remote, work = _seed_repo(tmp_path)
    chart = work / "docs" / "data" / "charts" / "AEP.L.json"
    _write(
        chart,
        json.dumps({"ticker": "AEP.L", "dates": ["2026-12-15", "2026-12-16"], "closes": [1, 2]})
        + "\n",
    )
    _git(work, "add", "docs/data/charts")
    _git(work, "commit", "-m", "seed chart")
    _git(work, "push", "origin", "main")

    other = tmp_path / "other"
    _git(tmp_path, "clone", str(remote), str(other))
    _git(other, "config", "user.email", "other@example.com")
    _git(other, "config", "user.name", "other")
    _write(
        other / "docs" / "data" / "charts" / "AEP.L.json",
        json.dumps({"ticker": "AEP.L", "dates": ["2026-12-16", "2026-12-18"], "closes": [2, 3]})
        + "\n",
    )
    _git(other, "add", "docs/data/charts/AEP.L.json")
    _git(other, "commit", "-m", "newer close")
    _git(other, "push", "origin", "main")

    _write(
        chart,
        json.dumps(
            {
                "ticker": "AEP.L",
                "dates": ["2026-12-15", "2026-12-16"],
                "closes": [1, 2],
                "as_of": "2026-12-19T00:57:03+00:00",
            }
        )
        + "\n",
    )

    result = _run_script(work, owned="docs/data/charts")
    assert result.returncode == 0, result.stderr
    assert "chart last date 2026-12-18 ahead of" in result.stderr

    latest = tmp_path / "latest"
    _git(tmp_path, "clone", str(remote), str(latest))
    landed = json.loads(
        (latest / "docs" / "data" / "charts" / "AEP.L.json").read_text(encoding="utf-8")
    )
    assert landed["dates"][-1] == "2026-12-18"
    assert "as_of" not in landed


def test_artifact_commit_lands_newer_screen_run_at(tmp_path: Path):
    """A newer screen run_at lands even when origin's generated_at is later.

    Queue refresh used to stamp generated_at on a stale checkout while Sunday's
    email job was still running, and the generated_at guard then dropped the
    new screen (email-report 2026-11-15).
    """
    remote, work = _seed_repo(tmp_path)
    _write(
        work / "docs" / "data" / "latest.json",
        json.dumps(
            {
                "generated_at": "2026-11-08T08:26:03+00:00",
                "run_at": "2026-11-08T08:26:03+00:00",
                "n": 1,
            }
        )
        + "\n",
    )
    _git(work, "add", "docs/data/latest.json")
    _git(work, "commit", "-m", "seed screen")
    _git(work, "push", "origin", "main")

    other = tmp_path / "other"
    _git(tmp_path, "clone", str(remote), str(other))
    _git(other, "config", "user.email", "other@example.com")
    _git(other, "config", "user.name", "other")
    _write(
        other / "docs" / "data" / "latest.json",
        json.dumps(
            {
                "generated_at": "2026-11-18T07:17:55+00:00",
                "run_at": "2026-11-08T08:26:03+00:00",
                "n": 1,
                "automation": {"generated_at": "2026-11-18T07:17:55+00:00"},
            }
        )
        + "\n",
    )
    _git(other, "add", "docs/data/latest.json")
    _git(other, "commit", "-m", "queue stamp")
    _git(other, "push", "origin", "main")

    _write(
        work / "docs" / "data" / "latest.json",
        json.dumps(
            {
                "generated_at": "2026-11-15T12:05:46+00:00",
                "run_at": "2026-11-15T12:05:46+00:00",
                "n": 2,
            }
        )
        + "\n",
    )
    result = _run_script(work, owned="docs/data/latest.json")
    assert result.returncode == 0, result.stderr
    assert "Preserving newer origin/main docs/data/latest.json" not in result.stderr

    latest = tmp_path / "latest"
    _git(tmp_path, "clone", str(remote), str(latest))
    bundle = json.loads((latest / "docs" / "data" / "latest.json").read_text(encoding="utf-8"))
    assert bundle["run_at"] == "2026-11-15T12:05:46+00:00"
    assert bundle["n"] == 2


def test_artifact_commit_keeps_newer_screen_run_at(tmp_path: Path):
    """A stale checkout must not rewind a newer screen, even with a later stamp."""
    remote, work = _seed_repo(tmp_path)
    _write(
        work / "docs" / "data" / "latest.json",
        json.dumps(
            {
                "generated_at": "2026-11-15T12:05:46+00:00",
                "run_at": "2026-11-15T12:05:46+00:00",
                "n": 2,
            }
        )
        + "\n",
    )
    _git(work, "add", "docs/data/latest.json")
    _git(work, "commit", "-m", "seed screen")
    _git(work, "push", "origin", "main")

    _write(
        work / "docs" / "data" / "latest.json",
        json.dumps(
            {
                "generated_at": "2026-11-18T07:17:55+00:00",
                "run_at": "2026-11-08T08:26:03+00:00",
                "n": 1,
            }
        )
        + "\n",
    )
    result = _run_script(work, owned="docs/data/latest.json")
    assert result.returncode == 0, result.stderr
    assert "Preserving newer origin/main docs/data/latest.json" in result.stderr

    latest = tmp_path / "latest"
    _git(tmp_path, "clone", str(remote), str(latest))
    bundle = json.loads((latest / "docs" / "data" / "latest.json").read_text(encoding="utf-8"))
    assert bundle["run_at"] == "2026-11-15T12:05:46+00:00"
    assert bundle["n"] == 2


def test_artifact_commit_exclude_skips_stale_progress_report(tmp_path: Path):
    """Explicit progress-report excludes match email-report GHA_COMMIT_EXCLUDE (L484)."""
    remote, work = _seed_repo(tmp_path)
    _write(
        work / "docs" / "data" / "progress_report.json",
        json.dumps({"generated_at": "2026-09-22T08:34:03+00:00", "defer": ["L121"]}) + "\n",
    )
    _write(work / "docs" / "data" / "progress_report.md", "# stale\n")
    _write(
        work / "docs" / "data" / "project_progress.json",
        json.dumps({"generated_at": "2026-09-22T08:34:03+00:00"}) + "\n",
    )
    _write(work / "docs" / "data" / "latest.json", '{"n":1}\n')
    _git(work, "add", "docs/data")
    _git(work, "commit", "-m", "seed progress")
    _git(work, "push", "origin", "main")

    other = tmp_path / "other"
    _git(tmp_path, "clone", str(remote), str(other))
    _git(other, "config", "user.email", "other@example.com")
    _git(other, "config", "user.name", "other")
    _write(
        other / "docs" / "data" / "progress_report.json",
        json.dumps({"generated_at": "2026-09-28T12:00:00+00:00", "defer": []}) + "\n",
    )
    _write(other / "docs" / "data" / "progress_report.md", "# fresh\n")
    _write(
        other / "docs" / "data" / "project_progress.json",
        json.dumps({"generated_at": "2026-09-28T12:00:00+00:00"}) + "\n",
    )
    _git(
        other,
        "add",
        "docs/data/progress_report.json",
        "docs/data/progress_report.md",
        "docs/data/project_progress.json",
    )
    _git(other, "commit", "-m", "progress refresh")
    _git(other, "push", "origin", "main")

    _write(work / "docs" / "data" / "latest.json", '{"n":2}\n')
    _write(
        work / "docs" / "data" / "progress_report.json",
        json.dumps({"generated_at": "2026-09-22T08:34:03+00:00", "defer": ["L121"]}) + "\n",
    )
    _write(work / "docs" / "data" / "progress_report.md", "# stale\n")
    _write(
        work / "docs" / "data" / "project_progress.json",
        json.dumps({"generated_at": "2026-09-22T08:34:03+00:00"}) + "\n",
    )

    result = _run_script(
        work,
        owned="docs/data",
        exclude=(
            "docs/data/progress_report.json "
            "docs/data/progress_report.md "
            "docs/data/project_progress.json"
        ),
    )
    assert result.returncode == 0, result.stderr
    assert "Excluding docs/data/progress_report.json" in result.stderr
    assert "Excluding docs/data/progress_report.md" in result.stderr
    assert "Excluding docs/data/project_progress.json" in result.stderr

    latest = tmp_path / "latest"
    _git(tmp_path, "clone", str(remote), str(latest))
    progress = json.loads(
        (latest / "docs" / "data" / "progress_report.json").read_text(encoding="utf-8")
    )
    assert progress["defer"] == []
    assert (latest / "docs" / "data" / "progress_report.md").read_text(
        encoding="utf-8"
    ) == "# fresh\n"
    assert (
        json.loads(
            (latest / "docs" / "data" / "project_progress.json").read_text(encoding="utf-8")
        )["generated_at"]
        == "2026-09-28T12:00:00+00:00"
    )


def test_email_report_skips_full_ingest_deepen() -> None:
    """Sunday quiet bundle relies on Saturday pre-Sunday ingest-loop deepen."""
    email = EMAIL_WORKFLOW.read_text(encoding="utf-8")
    args_lines = [line for line in email.splitlines() if line.lstrip().startswith('ARGS="$ARGS')]
    assert args_lines, "expected ftse-email ARGS assignment"
    joined = "\n".join(args_lines)
    assert "--ingest-improvement-pass" not in joined
    assert "--deep-analysis" in joined
    assert "--research-docs" in joined
    # Defense in depth from L429 even though Sunday no longer deepens.
    assert "timeout-minutes: 360" in email
    assert "COMPANIES_HOUSE_DEEPEN_OCR_MAX_PAGES" in email
    # Run 45048271823: each full-tree overlay lost the push race. Keep retrying
    # through catalogue-explorer bursts instead of stopping at 5.
    assert 'GHA_COMMIT_ATTEMPTS: "30"' in email
    assert 'GHA_COMMIT_SLEEP_CAP: "5"' in email


def test_ingest_loop_has_saturday_pre_sunday_schedules() -> None:
    text = Path(".github/workflows/ingest-loop.yml").read_text(encoding="utf-8")
    assert 'cron: "5 20 * * 6"' in text
    assert 'cron: "5 23 * * 6"' in text
    assert "Saturday quiet-bundle window" in text or "Sunday quiet-bundle window" in text
    assert "max_drain_generations=6" in text


def test_daily_hub_sidecar_workflows_share_concurrency() -> None:
    """Accept / Discuss / human-ack must serialize hub sidecar writes."""
    for name in (
        "daily-focus-ack.yml",
        "daily-discuss.yml",
        "human-task-ack.yml",
    ):
        text = Path(f".github/workflows/{name}").read_text(encoding="utf-8")
        assert "group: daily-hub-sidecars" in text
        assert "cancel-in-progress: false" in text


def test_daily_hub_sidecars_pass_gh_token_for_pages_dispatch() -> None:
    """gh workflow run pages.yml needs GH_TOKEN; missing env failed Daily discuss 2026-10-02."""
    for name in ("daily-focus-ack.yml", "daily-discuss.yml"):
        text = Path(f".github/workflows/{name}").read_text(encoding="utf-8")
        assert "scripts/dispatch_pages.sh" in text
        # Deploy step must set GH_TOKEN (same pattern as paper-auto / ops-monitor).
        deploy_block = text.split("Deploy dashboard to GitHub Pages", 1)[1]
        assert "GH_TOKEN: ${{ github.token }}" in deploy_block.split("- name:", 1)[0]


def test_artifact_commit_merges_daily_focus_acks_on_race(tmp_path: Path):
    """Discuss overlay must union remote accept rows, not replace the store."""
    remote, work = _seed_repo(tmp_path)
    _write(
        work / "docs" / "data" / "daily_focus_acks.json",
        json.dumps(
            {
                "schema_version": 1,
                "updated_at": "2026-09-30T08:40:00+00:00",
                "acks": [
                    {
                        "task_ref": "focus-1",
                        "focus_id": "focus-1",
                        "decision": "accept",
                        "status": "open",
                        "local_date": "2026-09-30",
                        "acked_at": "2026-09-30T08:40:00+00:00",
                    }
                ],
            }
        )
        + "\n",
    )
    _git(work, "add", "docs/data")
    _git(work, "commit", "-m", "seed acks")
    _git(work, "push", "origin", "main")

    other = tmp_path / "other"
    _git(tmp_path, "clone", str(remote), str(other))
    _git(other, "config", "user.email", "other@example.com")
    _git(other, "config", "user.name", "other")
    _write(
        other / "docs" / "data" / "daily_focus_acks.json",
        json.dumps(
            {
                "schema_version": 1,
                "updated_at": "2026-09-30T08:42:27+00:00",
                "acks": [
                    {
                        "task_ref": "focus-1",
                        "focus_id": "focus-1",
                        "decision": "accept",
                        "status": "open",
                        "local_date": "2026-09-30",
                        "acked_at": "2026-09-30T08:42:20+00:00",
                    },
                    {
                        "task_ref": "mwarn:dax:zero_improve_stall",
                        "focus_id": "mwarn:dax:zero_improve_stall",
                        "decision": "accept",
                        "status": "open",
                        "local_date": "2026-09-30",
                        "acked_at": "2026-09-30T08:42:21+00:00",
                    },
                ],
            }
        )
        + "\n",
    )
    _git(other, "add", "docs/data/daily_focus_acks.json")
    _git(other, "commit", "-m", "daily-focus-ack")
    _git(other, "push", "origin", "main")

    # Stale discuss job: only its discuss row, missing the accepts.
    _write(
        work / "docs" / "data" / "daily_focus_acks.json",
        json.dumps(
            {
                "schema_version": 1,
                "updated_at": "2026-09-30T08:42:33+00:00",
                "acks": [
                    {
                        "task_ref": "mwarn:dax:unmeasured_stuck",
                        "focus_id": "mwarn:dax:unmeasured_stuck",
                        "decision": "discuss",
                        "status": "open",
                        "local_date": "2026-09-30",
                        "acked_at": "2026-09-30T08:42:33+00:00",
                    }
                ],
            }
        )
        + "\n",
    )
    result = _run_script(
        work,
        owned="docs/data/daily_focus_acks.json",
        message="chore: daily discuss [skip ci]",
    )
    assert result.returncode == 0, result.stderr
    assert "Merged docs/data/daily_focus_acks.json" in result.stderr

    latest = tmp_path / "latest"
    _git(tmp_path, "clone", str(remote), str(latest))
    acks = json.loads(
        (latest / "docs" / "data" / "daily_focus_acks.json").read_text(encoding="utf-8")
    )
    refs = {row["task_ref"] for row in acks["acks"]}
    assert refs == {
        "focus-1",
        "mwarn:dax:zero_improve_stall",
        "mwarn:dax:unmeasured_stuck",
    }


def test_artifact_commit_leaves_identical_blobs_off_the_commit(tmp_path: Path):
    """Unchanged owned files must not be re-added.

    Epoch0-weekday owned buy_tier trees are ~200MB. Re-checking every JSON
    made each push retry longer than catalogue-explorer's main commits
    (run 45136445860).
    """
    remote, work = _seed_repo(tmp_path)
    book = work / "docs" / "data" / "book"
    _write(book / "a.json", '{"n": 1}\n')
    _write(book / "b.json", '{"n": 1}\n')
    _write(book / "c.json", '{"n": 1}\n')
    _git(work, "add", "docs/data/book")
    _git(work, "commit", "-m", "seed books")
    _git(work, "push", "origin", "main")

    _write(book / "b.json", '{"n": 2}\n')
    result = _run_script(work, owned="docs/data/book")
    assert result.returncode == 0, textwrap.dedent(
        f"""
        stdout: {result.stdout}
        stderr: {result.stderr}
        """
    )
    assert "snapshot 1 changed owned file" in result.stdout
    assert "Leaving 2 unchanged" not in result.stdout

    latest = tmp_path / "latest"
    _git(tmp_path, "clone", str(remote), str(latest))
    names = _git(latest, "show", "--name-only", "--pretty=format:", "HEAD")
    assert names.stdout.strip() == "docs/data/book/b.json"
    assert json.loads(
        (latest / "docs" / "data" / "book" / "b.json").read_text(encoding="utf-8")
    ) == {"n": 2}
    assert json.loads(
        (latest / "docs" / "data" / "book" / "a.json").read_text(encoding="utf-8")
    ) == {"n": 1}


def test_artifact_commit_keeps_concurrent_edits_to_untouched_files(tmp_path: Path):
    """A file this job did not write stays at origin, even with no generated_at guard.

    email-report run 45048271823 overlaid every owned file. Catalogue-explorer
    commits that landed during the screen would have been rewritten with the
    checkout copy whenever the JSON had no newer generated_at.
    """
    remote, work = _seed_repo(tmp_path)
    _write(work / "docs" / "data" / "latest.json", '{"n": 1}\n')
    _write(work / "docs" / "data" / "notes.txt", "seed\n")
    _git(work, "add", "docs/data/latest.json", "docs/data/notes.txt")
    _git(work, "commit", "-m", "seed notes")
    _git(work, "push", "origin", "main")

    other = tmp_path / "other"
    _git(tmp_path, "clone", str(remote), str(other))
    _git(other, "config", "user.email", "other@example.com")
    _git(other, "config", "user.name", "other")
    _write(other / "docs" / "data" / "notes.txt", "from catalogue\n")
    _git(other, "add", "docs/data/notes.txt")
    _git(other, "commit", "-m", "concurrent note")
    _git(other, "push", "origin", "main")

    _write(work / "docs" / "data" / "latest.json", '{"n": 2}\n')
    result = _run_script(work, owned="docs/data")
    assert result.returncode == 0, result.stderr
    assert "snapshot 1 changed owned file" in result.stdout

    latest = tmp_path / "latest"
    _git(tmp_path, "clone", str(remote), str(latest))
    assert json.loads((latest / "docs" / "data" / "latest.json").read_text(encoding="utf-8")) == {
        "n": 2
    }
    assert (latest / "docs" / "data" / "notes.txt").read_text(
        encoding="utf-8"
    ) == "from catalogue\n"


def test_artifact_commit_glob_spec_commits_only_matching_changes(tmp_path: Path):
    """Epoch-0 pathspecs are globs. Unrelated edits under docs/data must stay out."""
    remote, work = _seed_repo(tmp_path)
    book = work / "docs" / "data" / "paper_automation" / "markets" / "ftse" / "buy_tier_level"
    _write(book / "a.json", '{"n": 1}\n')
    _write(book / "b.json", '{"n": 1}\n')
    _write(work / "docs" / "data" / "other.json", '{"n": 1}\n')
    _git(work, "add", "docs/data")
    _git(work, "commit", "-m", "seed glob")
    _git(work, "push", "origin", "main")

    _write(book / "b.json", '{"n": 2}\n')
    _write(work / "docs" / "data" / "other.json", '{"n": 9}\n')
    _write(book / "new.json", '{"n": 3}\n')
    result = _run_script(
        work,
        owned="docs/data/paper_automation/markets/**/buy_tier_level/**",
    )
    assert result.returncode == 0, result.stderr
    assert "snapshot 2 changed owned files" in result.stdout

    latest = tmp_path / "latest"
    _git(tmp_path, "clone", str(remote), str(latest))
    names = set(_git(latest, "show", "--name-only", "--pretty=format:", "HEAD").stdout.split())
    assert names == {
        "docs/data/paper_automation/markets/ftse/buy_tier_level/b.json",
        "docs/data/paper_automation/markets/ftse/buy_tier_level/new.json",
    }
    assert json.loads((latest / "docs" / "data" / "other.json").read_text(encoding="utf-8")) == {
        "n": 1
    }
    kept = (
        latest
        / "docs"
        / "data"
        / "paper_automation"
        / "markets"
        / "ftse"
        / "buy_tier_level"
        / "a.json"
    )
    assert json.loads(kept.read_text(encoding="utf-8")) == {"n": 1}


def test_artifact_commit_directory_exclude_skips_dirty_child(tmp_path: Path):
    """A trailing-slash exclude drops dirty files under that directory."""
    remote, work = _seed_repo(tmp_path)
    keep = work / "docs" / "data" / "latest.json"
    skip = work / "docs" / "data" / "memo_model_comparison" / "ratings.json"
    _write(keep, "{}\n")
    _write(skip, '{"owner": "fresh"}\n')
    _git(work, "add", "docs/data")
    _git(work, "commit", "-m", "seed memo")
    _git(work, "push", "origin", "main")
    _write(keep, '{"n": 2}\n')
    _write(skip, '{"owner": "stale"}\n')
    result = _run_script(
        work,
        owned="docs/data",
        exclude="docs/data/memo_model_comparison/",
    )
    assert result.returncode == 0, result.stderr
    assert "Excluding docs/data/memo_model_comparison/ratings.json" in result.stderr
    latest = tmp_path / "latest"
    _git(tmp_path, "clone", str(remote), str(latest))
    assert json.loads((latest / "docs" / "data" / "latest.json").read_text()) == {"n": 2}
    assert json.loads(
        (latest / "docs" / "data" / "memo_model_comparison" / "ratings.json").read_text()
    ) == {"owner": "fresh"}


def test_artifact_commit_falls_back_when_rebase_would_drop_a_newer_screen(tmp_path: Path):
    """A rejected push must not land an older generated_at over a newer main."""
    remote, work = _seed_repo(tmp_path)
    _write(
        work / "docs" / "data" / "latest.json",
        '{"generated_at":"2026-12-01T00:00:00+00:00","n":1}\n',
    )
    _write(work / "docs" / "data" / "notes.txt", "seed\n")
    _git(work, "add", "docs/data")
    _git(work, "commit", "-m", "base screen")
    _git(work, "push", "origin", "main")

    other = tmp_path / "other"
    _git(tmp_path, "clone", str(remote), str(other))
    _git(other, "config", "user.email", "test@example.com")
    _git(other, "config", "user.name", "test")

    _write(
        work / "docs" / "data" / "latest.json",
        '{"generated_at":"2026-12-10T00:00:00+00:00","n":2}\n',
    )
    _write(work / "docs" / "data" / "notes.txt", "job\n")

    git_real = subprocess.run(
        ["which", "git"], check=True, capture_output=True, text=True
    ).stdout.strip()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    advance = tmp_path / "advance.sh"
    newer = other / "docs" / "data" / "latest.json"
    advance.write_text(
        "\n".join(
            [
                "#!/bin/bash",
                "set -euo pipefail",
                f'printf \'%s\\n\' \'{{"generated_at":"2026-12-18T00:00:00+00:00","n":9}}\' > {newer}',
                f"{git_real} -C {other} add docs/data/latest.json",
                f'{git_real} -C {other} commit -m "chore: newer screen [skip ci]"',
                f"{git_real} -C {other} push origin HEAD:main",
                "",
            ]
        ),
        encoding="utf-8",
    )
    advance.chmod(0o755)
    wrapper = bin_dir / "git"
    wrapper.write_text(
        textwrap.dedent(
            """\
            #!/bin/bash
            set -u
            real="$GIT_REAL"
            is_main_push=0
            if [ "${1:-}" = "push" ]; then
              for arg in "$@"; do
                if [ "$arg" = "HEAD:main" ]; then
                  is_main_push=1
                  break
                fi
              done
            fi
            if [ "$is_main_push" -eq 1 ]; then
              n=0
              if [ -f "$RACE_COUNT_FILE" ]; then
                n=$(cat "$RACE_COUNT_FILE")
              fi
              n=$((n + 1))
              printf '%s\\n' "$n" > "$RACE_COUNT_FILE"
              if [ "$n" -le 1 ]; then
                bash "$RACE_ADVANCE_SCRIPT" || exit 1
                echo " ! [rejected] HEAD -> main (fetch first)" >&2
                exit 1
              fi
            fi
            exec "$real" "$@"
            """
        ),
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
        "GIT_REAL": git_real,
        "RACE_COUNT_FILE": str(tmp_path / "push_count"),
        "RACE_ADVANCE_SCRIPT": str(advance),
        "GHA_COMMIT_OWNED": "docs/data/latest.json docs/data/notes.txt",
        "COMMIT_MESSAGE": "chore: test artifacts [skip ci]",
        "GHA_COMMIT_LABEL": "Test artifacts",
        "GHA_COMMIT_ATTEMPTS": "5",
        "GHA_COMMIT_SLEEP_BASE": "0",
        "GIT_AUTHOR_NAME": "test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    result = subprocess.run(
        ["bash", "scripts/gha_commit_artifacts.sh"],
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "overlay fallback" in result.stderr
    latest = tmp_path / "latest"
    _git(tmp_path, "clone", str(remote), str(latest))
    landed = json.loads((latest / "docs" / "data" / "latest.json").read_text(encoding="utf-8"))
    assert landed["generated_at"] == "2026-12-18T00:00:00+00:00"
    assert (latest / "docs" / "data" / "notes.txt").read_text(encoding="utf-8") == "job\n"
