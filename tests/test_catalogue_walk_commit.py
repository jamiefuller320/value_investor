"""Stream 1 screens until the job must commit. Stream 2 drains buys and exits."""

from __future__ import annotations

import os
import stat
import subprocess
import time
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "ingest_hunt_commit.sh"


def _bin(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "bin" / "ftse-library"
    path.parent.mkdir()
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    push = tmp_path / "bin" / "push.sh"
    push.write_text('#!/bin/bash\nprintf \'%s\\n\' "$1" >> "$PUSHES"\n', encoding="utf-8")
    push.chmod(push.stat().st_mode | stat.S_IEXEC)
    return path


def _install_fake_epoch_clock(
    env: dict[str, str], tmp_path: Path, *, start: int = 1_000_000
) -> None:
    """Deterministic unix clock for ingest_hunt_commit batching (``date +%s``)."""
    epoch_file = tmp_path / "fake_epoch"
    epoch_file.write_text(str(start), encoding="utf-8")
    env["FAKE_EPOCH"] = str(epoch_file)
    env["JOB_START_EPOCH"] = str(start)
    date_bin = tmp_path / "bin" / "date"
    date_bin.parent.mkdir(parents=True, exist_ok=True)
    date_bin.write_text(
        """#!/bin/bash
if [ "${1:-}" = "+%s" ]; then
  cat "$FAKE_EPOCH"
  exit 0
fi
exec /bin/date "$@"
""",
        encoding="utf-8",
    )
    date_bin.chmod(date_bin.stat().st_mode | stat.S_IEXEC)


def _env(tmp_path: Path) -> dict[str, str]:
    calls = tmp_path / "calls"
    pushes = tmp_path / "pushes"
    calls.write_text("", encoding="utf-8")
    pushes.write_text("", encoding="utf-8")
    return {
        "PATH": f"{tmp_path / 'bin'}{os.pathsep}/usr/bin:/bin",
        "CALLS": str(calls),
        "PUSHES": str(pushes),
        "PUSH_LIBRARY_SCRIPT": str(tmp_path / "bin" / "push.sh"),
        "JOB_START_EPOCH": str(int(time.time())),
        "INGEST_EARLY_STOP_IDLE_STREAK": "100",
    }


def _run(tmp_path: Path, *args: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(SCRIPT), *args],
        check=False,
        capture_output=True,
        text=True,
        env=env,
        cwd=tmp_path,
    )


def test_screen_loop_commits_the_batch_and_does_not_handoff(tmp_path: Path):
    _bin(
        tmp_path,
        """#!/bin/bash
printf '%s\\n' "$*" >> "$CALLS"
n=$(wc -l < "$CALLS" | tr -d ' ')
json=""
prev=""
for arg in "$@"; do
  if [ "$prev" = "--json-path" ]; then json="$arg"; fi
  prev="$arg"
done
case "$n" in
  1) ticker="AAA_US_EQ"; action="ran" ;;
  2) ticker="BBB_US_EQ"; action="ran" ;;
  *) ticker=""; action="idle" ;;
esac
printf '{"action":"%s","t212_ticker":"%s"}\\n' "$action" "$ticker" > "$json"
""",
    )
    env = _env(tmp_path)
    proc = _run(
        tmp_path,
        "--catalogue",
        "screen",
        "--job-seconds",
        "6600",
        "--commit-reserve",
        "300",
        "--commit-message",
        "chore: catalogue explorer one name [skip ci]",
        env=env,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    calls = (tmp_path / "calls").read_text(encoding="utf-8")
    assert calls.count("catalogue-explore") == 3
    assert "catalogue-handoff" not in calls
    pushes = (tmp_path / "pushes").read_text(encoding="utf-8").strip().splitlines()
    assert pushes == ["chore: catalogue explorer one name (2 names) [skip ci]"]


def test_empty_handoff_queue_exits_without_a_commit(tmp_path: Path):
    _bin(
        tmp_path,
        """#!/bin/bash
printf '%s\\n' "$*" >> "$CALLS"
json=""
prev=""
for arg in "$@"; do
  if [ "$prev" = "--json-path" ]; then json="$arg"; fi
  prev="$arg"
done
printf '%s\\n' '{"action":"idle","reason":"no_handoff"}' > "$json"
""",
    )
    env = _env(tmp_path)
    proc = _run(
        tmp_path,
        "--catalogue",
        "handoff",
        "--job-seconds",
        "6600",
        "--commit-reserve",
        "300",
        "--commit-message",
        "chore: catalogue explorer handoff ingest [skip ci]",
        env=env,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    calls = (tmp_path / "calls").read_text(encoding="utf-8")
    assert calls.strip() == "catalogue-handoff --one --json-path /tmp/catalogue_handoff.json"
    assert "catalogue-explore" not in calls
    assert (tmp_path / "pushes").read_text(encoding="utf-8") == ""
    assert "no_handoff" in proc.stdout


def test_catalogue_loop_stops_before_the_job_commit(tmp_path: Path):
    _bin(
        tmp_path,
        """#!/bin/bash
printf '%s\\n' "$*" >> "$CALLS"
exit 9
""",
    )
    env = _env(tmp_path)
    env["JOB_START_EPOCH"] = str(int(time.time()) - 100)
    proc = _run(
        tmp_path,
        "--catalogue",
        "screen",
        "--job-seconds",
        "50",
        "--commit-reserve",
        "0",
        "--commit-message",
        "chore: catalogue explorer one name [skip ci]",
        env=env,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (tmp_path / "calls").read_text(encoding="utf-8") == ""
    assert "so the job can commit" in proc.stdout


def test_repeated_catalogue_screen_exits_cleanly(tmp_path: Path):
    _bin(
        tmp_path,
        """#!/bin/bash
printf '%s\\n' "$*" >> "$CALLS"
json=""
prev=""
for arg in "$@"; do
  if [ "$prev" = "--json-path" ]; then json="$arg"; fi
  prev="$arg"
done
printf '%s\\n' '{"action":"ran","t212_ticker":"GIMB_BE_EQ","improved":1}' > "$json"
""",
    )
    env = _env(tmp_path)
    proc = _run(
        tmp_path,
        "--catalogue",
        "screen",
        "--job-seconds",
        "6600",
        "--commit-reserve",
        "0",
        "--commit-message",
        "chore: catalogue explorer one name [skip ci]",
        env=env,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "repeated GIMB_BE_EQ" in proc.stdout
    pushes = (tmp_path / "pushes").read_text(encoding="utf-8").strip().splitlines()
    assert len(pushes) == 1


def test_repeated_catalogue_name_stops_the_loop(tmp_path: Path):
    _bin(
        tmp_path,
        """#!/bin/bash
printf '%s\\n' "$*" >> "$CALLS"
json=""
prev=""
for arg in "$@"; do
  if [ "$prev" = "--json-path" ]; then json="$arg"; fi
  prev="$arg"
done
printf '%s\\n' '{"action":"ran","t212_ticker":"AAA_US_EQ","improved":1}' > "$json"
""",
    )
    env = _env(tmp_path)
    proc = _run(
        tmp_path,
        "--catalogue",
        "handoff",
        "--job-seconds",
        "6600",
        "--commit-reserve",
        "0",
        "--commit-message",
        "chore: catalogue explorer handoff ingest [skip ci]",
        env=env,
    )
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "repeated AAA_US_EQ" in proc.stderr
    pushes = (tmp_path / "pushes").read_text(encoding="utf-8").strip().splitlines()
    assert len(pushes) == 1


def test_repeated_handoff_with_no_progress_exits_cleanly(tmp_path: Path):
    _bin(
        tmp_path,
        """#!/bin/bash
printf '%s\\n' "$*" >> "$CALLS"
json=""
prev=""
for arg in "$@"; do
  if [ "$prev" = "--json-path" ]; then json="$arg"; fi
  prev="$arg"
done
printf '%s\\n' '{"action":"ran","t212_ticker":"GIMB_BE_EQ","improved":0,"deepen":true}' > "$json"
""",
    )
    env = _env(tmp_path)
    proc = _run(
        tmp_path,
        "--catalogue",
        "handoff",
        "--job-seconds",
        "6600",
        "--commit-reserve",
        "0",
        "--commit-message",
        "chore: catalogue explorer handoff ingest [skip ci]",
        env=env,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "no progress on GIMB_BE_EQ" in proc.stdout
    pushes = (tmp_path / "pushes").read_text(encoding="utf-8").strip().splitlines()
    assert len(pushes) == 1


def _catalogue_names(tmp_path: Path, *, count: int, sleep_s: float = 0) -> None:
    sleep_inc = int(sleep_s) if sleep_s else 0
    body = f"""#!/bin/bash
printf '%s\\n' "$*" >> "$CALLS"
n=$(wc -l < "$CALLS" | tr -d ' ')
json=""
prev=""
for arg in "$@"; do
  if [ "$prev" = "--json-path" ]; then json="$arg"; fi
  prev="$arg"
done
if [ "$n" -le {int(count)} ]; then
  sleep {sleep_s}
  if [ -n "${{FAKE_EPOCH:-}}" ] && [ -f "$FAKE_EPOCH" ]; then
    echo $(( $(cat "$FAKE_EPOCH") + {sleep_inc} )) > "$FAKE_EPOCH"
  fi
  printf '{{"action":"ran","t212_ticker":"N%s_US_EQ"}}\\n' "$n" > "$json"
else
  printf '%s\\n' '{{"action":"idle","reason":"done"}}' > "$json"
fi
"""
    _bin(tmp_path, body)


def _pushes(tmp_path: Path) -> list[str]:
    text = (tmp_path / "pushes").read_text(encoding="utf-8").strip()
    return text.splitlines() if text else []


def test_screen_loop_commits_each_name_when_the_batch_is_one(tmp_path: Path):
    _catalogue_names(tmp_path, count=2)
    env = _env(tmp_path)
    env["ARTIFACT_COMMIT_BATCH_NAMES"] = "1"
    proc = _run(
        tmp_path,
        "--catalogue",
        "screen",
        "--job-seconds",
        "6600",
        "--commit-reserve",
        "0",
        "--commit-message",
        "chore: catalogue explorer one name [skip ci]",
        env=env,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert _pushes(tmp_path) == ["chore: catalogue explorer one name [skip ci]"] * 2


def test_screen_loop_flushes_on_the_name_cap(tmp_path: Path):
    _catalogue_names(tmp_path, count=3)
    env = _env(tmp_path)
    env["ARTIFACT_COMMIT_BATCH_NAMES"] = "2"
    env["ARTIFACT_COMMIT_BATCH_SECONDS"] = "600"
    proc = _run(
        tmp_path,
        "--catalogue",
        "screen",
        "--job-seconds",
        "6600",
        "--commit-reserve",
        "0",
        "--commit-message",
        "chore: catalogue explorer one name [skip ci]",
        env=env,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert len(_pushes(tmp_path)) == 2


def test_screen_loop_flushes_on_the_time_cap(tmp_path: Path):
    _catalogue_names(tmp_path, count=3, sleep_s=2)
    env = _env(tmp_path)
    _install_fake_epoch_clock(env, tmp_path)
    env["ARTIFACT_COMMIT_BATCH_NAMES"] = "100"
    env["ARTIFACT_COMMIT_BATCH_SECONDS"] = "1"
    proc = _run(
        tmp_path,
        "--catalogue",
        "screen",
        "--job-seconds",
        "6600",
        "--commit-reserve",
        "0",
        "--commit-message",
        "chore: catalogue explorer one name [skip ci]",
        env=env,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert len(_pushes(tmp_path)) == 2


def test_catalogue_loop_flushes_a_finished_name_at_the_deadline(tmp_path: Path):
    _catalogue_names(tmp_path, count=3, sleep_s=3)
    env = _env(tmp_path)
    env["ARTIFACT_COMMIT_BATCH_NAMES"] = "100"
    env["ARTIFACT_COMMIT_BATCH_SECONDS"] = "600"
    proc = _run(
        tmp_path,
        "--catalogue",
        "screen",
        "--job-seconds",
        "2",
        "--commit-reserve",
        "0",
        "--commit-message",
        "chore: catalogue explorer one name [skip ci]",
        env=env,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    calls = (tmp_path / "calls").read_text(encoding="utf-8").strip().splitlines()
    assert len(calls) == 1
    assert _pushes(tmp_path) == ["chore: catalogue explorer one name [skip ci]"]


def _lane_bin(tmp_path: Path, *, ran: int, fail_on: int = 0) -> None:
    body = f"""#!/bin/bash
printf '%s\\n' "$*" >> "$CALLS"
if [ "$1" = "ingest-hunt-finish" ]; then
  exit 0
fi
n=$(grep -c ingest-hunt-slice "$CALLS" || true)
if [ "{int(fail_on)}" -gt 0 ] && [ "$n" -eq {int(fail_on)} ]; then
  exit 9
fi
json=""
prev=""
for arg in "$@"; do
  if [ "$prev" = "--json-path" ]; then json="$arg"; fi
  prev="$arg"
done
if [ "$n" -le {int(ran)} ]; then
  printf '{{"action":"ran","explore":false}}\\n' > "$json"
else
  printf '{{"action":"idle","explore":false}}\\n' > "$json"
fi
"""
    _bin(tmp_path, body)


def _run_lane(tmp_path: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return _run(
        tmp_path,
        "--lane",
        "maintenance",
        "--budget",
        "3600",
        "--stream",
        "1",
        "--commit-message",
        "chore: library ingest maintenance [skip ci]",
        env=env,
    )


def test_lane_batches_names_then_pushes_once_more_at_the_end(tmp_path: Path):
    _lane_bin(tmp_path, ran=3)
    env = _env(tmp_path)
    env["ARTIFACT_COMMIT_DEADLINE_MARGIN"] = "0"
    proc = _run_lane(tmp_path, env)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert len(_pushes(tmp_path)) == 2
    assert "ingest-hunt-finish" in (tmp_path / "calls").read_text(encoding="utf-8")


def test_lane_commits_each_name_when_the_batch_is_one(tmp_path: Path):
    _lane_bin(tmp_path, ran=3)
    env = _env(tmp_path)
    env["ARTIFACT_COMMIT_BATCH_NAMES"] = "1"
    env["ARTIFACT_COMMIT_DEADLINE_MARGIN"] = "0"
    proc = _run_lane(tmp_path, env)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert len(_pushes(tmp_path)) == 4


def test_lane_idle_still_pushes_the_finish_call(tmp_path: Path):
    _lane_bin(tmp_path, ran=0)
    env = _env(tmp_path)
    env["ARTIFACT_COMMIT_DEADLINE_MARGIN"] = "0"
    proc = _run_lane(tmp_path, env)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert len(_pushes(tmp_path)) == 1
    calls = (tmp_path / "calls").read_text(encoding="utf-8")
    assert calls.count("ingest-hunt-slice") == 1
    assert "ingest-hunt-finish" in calls


def test_lane_flushes_finished_names_before_the_deadline(tmp_path: Path):
    _lane_bin(tmp_path, ran=3)
    env = _env(tmp_path)
    env["ARTIFACT_COMMIT_DEADLINE_MARGIN"] = "120"
    proc = _run(
        tmp_path,
        "--lane",
        "sprint",
        "--budget",
        "30",
        "--commit-message",
        "chore: library ingest sprint [skip ci]",
        env=env,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    calls = (tmp_path / "calls").read_text(encoding="utf-8")
    assert "ingest-hunt-slice" not in calls
    assert "ingest-hunt-finish" in calls
    assert _pushes(tmp_path) == ["chore: library ingest sprint [skip ci]"]


def test_lane_flushes_finished_names_when_a_slice_fails(tmp_path: Path):
    _lane_bin(tmp_path, ran=3, fail_on=2)
    env = _env(tmp_path)
    env["ARTIFACT_COMMIT_DEADLINE_MARGIN"] = "0"
    env["ARTIFACT_COMMIT_BATCH_NAMES"] = "10"
    proc = _run_lane(tmp_path, env)
    assert proc.returncode == 9, proc.stdout + proc.stderr
    assert len(_pushes(tmp_path)) == 1
    assert "ingest-hunt-finish" not in (tmp_path / "calls").read_text(encoding="utf-8")
