#!/usr/bin/env bash
# Fetch names, then commit the library artifacts in a batch, then fetch more.
#
# A commit lands every ARTIFACT_COMMIT_BATCH_NAMES finished names (default 10)
# or every ARTIFACT_COMMIT_BATCH_SECONDS (default 600), whichever comes first,
# plus once at the end and before the slot deadline. A job timeout can drop
# only the name still in progress. The budget argument is the existing slot
# ceiling. This script does not raise it.
#
#   ingest_hunt_commit.sh --lane sprint --budget 4200 --stream 2 \
#     --loop-json /tmp/library_ingest_sprint.json \
#     --commit-message 'chore: library ingest sprint [skip ci]' \
#     [--explore] -- [extra ftse-library ingest-hunt-slice args]
#
# Catalogue walk, after the index hunt has already returned. Stream 1 uses
# --catalogue screen. Stream 2 uses --catalogue handoff. The loop stops while
# the 220-minute job can still commit. JOB_START_EPOCH is the job's start.
# An empty handoff queue exits.
#
#   ingest_hunt_commit.sh --catalogue screen --job-seconds 13200 \
#     --commit-reserve 300 \
#     --commit-message 'chore: catalogue explorer one name [skip ci]'
set -euo pipefail

LANE=""
BUDGET=""
STREAM="1"
LOOP_JSON=""
COMMIT_MESSAGE=""
EXPLORE=0
CATALOGUE_MODE=""
JOB_SECONDS=""
COMMIT_RESERVE="300"

while [ "$#" -gt 0 ]; do
  case "$1" in
    --lane) LANE="$2"; shift 2 ;;
    --budget) BUDGET="$2"; shift 2 ;;
    --stream) STREAM="$2"; shift 2 ;;
    --loop-json) LOOP_JSON="$2"; shift 2 ;;
    --commit-message) COMMIT_MESSAGE="$2"; shift 2 ;;
    --explore) EXPLORE=1; shift ;;
    --catalogue) CATALOGUE_MODE="$2"; shift 2 ;;
    --job-seconds) JOB_SECONDS="$2"; shift 2 ;;
    --commit-reserve) COMMIT_RESERVE="$2"; shift 2 ;;
    --) shift; break ;;
    *)
      echo "ingest_hunt_commit: unknown argument $1" >&2
      exit 2
      ;;
  esac
done

ROOT="$(cd "$(dirname "$0")/.." && pwd)"

push_artifacts() {
  local push_script="${PUSH_LIBRARY_SCRIPT:-$ROOT/scripts/push_library_ingest_artifacts.sh}"
  local msg="$COMMIT_MESSAGE"
  if [ "$PENDING" -gt 1 ]; then
    msg="$(PYTHONPATH="${ROOT}/src${PYTHONPATH:+:$PYTHONPATH}" \
      COMMIT_BATCH_COUNT="$PENDING" COMMIT_BATCH_BASE="$COMMIT_MESSAGE" \
      python3 - <<'PY'
import os
from value_investor.ingest_commit_batch import format_batch_commit_message

print(
    format_batch_commit_message(
        os.environ.get("COMMIT_BATCH_BASE") or "",
        int(os.environ.get("COMMIT_BATCH_COUNT") or "0"),
    )
)
PY
)"
  fi
  bash "$push_script" "$msg"
}

# One commit per name lost the push race (17 Dec 2026: ~319 main commits in
# the peak hour). Hold finished names and commit every N names or N seconds,
# whichever comes first, plus at the end and before the slot deadline.
BATCH_NAMES="${ARTIFACT_COMMIT_BATCH_NAMES:-10}"
BATCH_SECONDS="${ARTIFACT_COMMIT_BATCH_SECONDS:-600}"
DEADLINE_MARGIN="${ARTIFACT_COMMIT_DEADLINE_MARGIN:-60}"
if ! [[ "$BATCH_NAMES" =~ ^[0-9]+$ && "$BATCH_SECONDS" =~ ^[0-9]+$ && "$DEADLINE_MARGIN" =~ ^[0-9]+$ ]]; then
  echo "ingest_hunt_commit: ARTIFACT_COMMIT_BATCH_NAMES, ARTIFACT_COMMIT_BATCH_SECONDS, and ARTIFACT_COMMIT_DEADLINE_MARGIN must be whole numbers" >&2
  exit 2
fi
PENDING=0
LAST_PUSH_EPOCH=0

flush_pending() {
  if [ "$PENDING" -gt 0 ]; then
    echo "ingest_hunt_commit: committing ${PENDING} finished name(s)"
    push_artifacts
    PENDING=0
    LAST_PUSH_EPOCH="$(date +%s)"
  fi
}

note_finished() {
  local now elapsed
  if [ "$LAST_PUSH_EPOCH" -eq 0 ]; then
    LAST_PUSH_EPOCH="$(date +%s)"
  fi
  PENDING=$((PENDING + 1))
  now="$(date +%s)"
  elapsed=$((now - LAST_PUSH_EPOCH))
  if [ "$PENDING" -ge "$BATCH_NAMES" ] || [ "$elapsed" -ge "$BATCH_SECONDS" ]; then
    flush_pending
  fi
}

read_catalogue_result() {
  JSON_PATH="$1" python3 - <<'PY'
import json
import os
from pathlib import Path

payload = json.loads(Path(os.environ["JSON_PATH"]).read_text(encoding="utf-8"))
print(payload.get("action") or "idle")
print(payload.get("t212_ticker") or payload.get("reason") or "")
improved = payload.get("improved")
if improved is None:
    print("")
else:
    print(improved)
PY
}

catalogue_early_stop_state="/tmp/catalogue_early_stop_state.json"

update_catalogue_early_stop() {
  local mode="$1"
  PYTHONPATH="${ROOT}/src${PYTHONPATH:+:$PYTHONPATH}" \
    JSON_PATH="$json_path" MODE="$mode" STATE_PATH="$catalogue_early_stop_state" \
    python3 - <<'PY'
import json
import os
from pathlib import Path

from value_investor.ingest_lane_early_stop import (
    hunt_run_early_stop,
    record_catalogue_slice,
    write_lane_run_summary,
)

state_path = Path(os.environ["STATE_PATH"])
payload = json.loads(Path(os.environ["JSON_PATH"]).read_text(encoding="utf-8"))
state: dict = {}
if state_path.exists():
    try:
        raw = json.loads(state_path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            state = raw
    except json.JSONDecodeError:
        state = {}
mode = os.environ.get("MODE") or "screen"
record_catalogue_slice(state, payload, mode=mode)
state_path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
early = hunt_run_early_stop(state)
if isinstance(early, dict) and early.get("reason"):
    write_lane_run_summary(
        lane=str(early.get("lane") or f"catalogue_{mode}"),
        early_stop=early,
        names_processed=int(state.get("run_names_processed") or 0),
    )
    if early.get("reason") == "idle_streak" and str(payload.get("action") or "") == "ran":
        print("stop_after_slice")
    else:
        print("continue")
else:
    print("continue")
PY
}

run_catalogue_loop() {
  local start now deadline window previous json_path action ticker rc
  if [ "$CATALOGUE_MODE" != "screen" ] && [ "$CATALOGUE_MODE" != "handoff" ]; then
    echo "ingest_hunt_commit: --catalogue must be screen or handoff" >&2
    exit 2
  fi
  if [ -z "$COMMIT_MESSAGE" ] || [ -z "$JOB_SECONDS" ]; then
    echo "ingest_hunt_commit: --catalogue requires --job-seconds and --commit-message" >&2
    exit 2
  fi
  if ! [[ "$JOB_SECONDS" =~ ^[0-9]+$ && "$COMMIT_RESERVE" =~ ^[0-9]+$ ]]; then
    echo "ingest_hunt_commit: --job-seconds and --commit-reserve must be whole seconds" >&2
    exit 2
  fi
  start="${JOB_START_EPOCH:-$(date +%s)}"
  if ! [[ "$start" =~ ^[0-9]+$ ]]; then
    echo "ingest_hunt_commit: JOB_START_EPOCH must be a unix time" >&2
    exit 2
  fi
  window="$JOB_SECONDS"
  if [ "$COMMIT_RESERVE" -lt "$window" ]; then
    window=$((window - COMMIT_RESERVE))
  else
    window=0
  fi
  deadline=$((start + window))
  previous=""
  previous_improved=""
  PENDING=0
  LAST_PUSH_EPOCH=0
  rm -f "$catalogue_early_stop_state"
  echo "ingest_hunt_commit: catalogue ${CATALOGUE_MODE} commits every ${BATCH_NAMES} names or ${BATCH_SECONDS}s"
  if [ "$CATALOGUE_MODE" = "screen" ]; then
    json_path="/tmp/catalogue_explore.json"
  else
    json_path="/tmp/catalogue_handoff.json"
  fi
  while true; do
    now="$(date +%s)"
    if [ "$now" -ge "$deadline" ]; then
      echo "ingest_hunt_commit: stopping the catalogue ${CATALOGUE_MODE} so the job can commit"
      flush_pending
      break
    fi
    set +e
    if [ "$CATALOGUE_MODE" = "screen" ]; then
      ftse-library catalogue-explore --one --json-path "$json_path"
    else
      ftse-library catalogue-handoff --one --json-path "$json_path"
    fi
    rc=$?
    set -e
    if [ "$rc" -ne 0 ]; then
      flush_pending
      echo "ingest_hunt_commit: catalogue ${CATALOGUE_MODE} failed rc=$rc" >&2
      exit "$rc"
    fi
    if [ ! -f "$json_path" ]; then
      echo "ingest_hunt_commit: catalogue ${CATALOGUE_MODE} did not write $json_path" >&2
      exit 1
    fi
    mapfile -t lines < <(read_catalogue_result "$json_path")
    action="${lines[0]:-idle}"
    ticker="${lines[1]:-}"
    if [ "$action" != "ran" ]; then
      echo "ingest_hunt_commit: catalogue ${CATALOGUE_MODE} ${action} ${ticker}"
      update_catalogue_early_stop "$CATALOGUE_MODE" >/dev/null || true
      flush_pending
      break
    fi
    if [ -n "$previous" ] && [ "$ticker" = "$previous" ]; then
      flush_pending
      if [ "$CATALOGUE_MODE" = "handoff" ] && [ "${previous_improved:-1}" = "0" ]; then
        echo "ingest_hunt_commit: catalogue handoff no progress on ${ticker} — recorded, ending loop"
        break
      fi
      if [ "$CATALOGUE_MODE" = "screen" ]; then
        echo "ingest_hunt_commit: catalogue screen repeated ${ticker} — ending loop without failure"
        update_catalogue_early_stop "$CATALOGUE_MODE" >/dev/null || true
        break
      fi
      echo "ingest_hunt_commit: catalogue repeated ${ticker} — stopping" >&2
      exit 1
    fi
    previous="$ticker"
    previous_improved="${lines[2]:-}"
    echo "ingest_hunt_commit: catalogue ${CATALOGUE_MODE} ${ticker}"
    note_finished
    stop_signal="$(update_catalogue_early_stop "$CATALOGUE_MODE")"
    if [ "$stop_signal" = "stop_after_slice" ] || [ "$stop_signal" = "stop_now" ]; then
      echo "ingest_hunt_commit: catalogue ${CATALOGUE_MODE} early stop (${stop_signal})"
      flush_pending
      break
    fi
  done
  flush_pending
}

if [ -n "$CATALOGUE_MODE" ]; then
  run_catalogue_loop
  exit 0
fi

if [ -z "$LANE" ] || [ -z "$BUDGET" ] || [ -z "$COMMIT_MESSAGE" ]; then
  echo "ingest_hunt_commit: --lane, --budget, and --commit-message are required" >&2
  exit 2
fi
STATE_PATH="/tmp/ingest_hunt_state.json"
SLICE_PATH="/tmp/ingest_hunt_slice.json"
deadline="$(( $(date +%s) + BUDGET ))"
action="idle"
explore="false"
PENDING=0
LAST_PUSH_EPOCH=0
echo "ingest_hunt_commit: ${LANE} commits every ${BATCH_NAMES} names or ${BATCH_SECONDS}s"

write_slice_outputs() {
  SLICE_PATH="$SLICE_PATH" LOOP_PATH="$LOOP_JSON" python3 - <<'PY'
import json
import os
from pathlib import Path

payload = json.loads(Path(os.environ["SLICE_PATH"]).read_text(encoding="utf-8"))
loop_path = os.environ.get("LOOP_PATH") or ""
batch = payload.get("loop_batch")
if loop_path and batch is not None:
    Path(loop_path).write_text(json.dumps(batch, indent=2) + "\n", encoding="utf-8")
print(payload.get("action") or "idle")
print("true" if payload.get("explore") else "false")
print("true" if payload.get("stop_after_slice") else "false")
PY
}

while true; do
  if [ "$(date +%s)" -ge $((deadline - DEADLINE_MARGIN)) ]; then
    echo "ingest_hunt_commit: flushing finished names before the slot deadline"
    flush_pending
    break
  fi
  set +e
  ftse-library ingest-hunt-slice \
    --lane "$LANE" \
    --stream "$STREAM" \
    --state-path "$STATE_PATH" \
    --deadline-epoch "$deadline" \
    --json-path "$SLICE_PATH" \
    "$@"
  rc=$?
  set -e
  if [ "$rc" -ne 0 ]; then
    flush_pending
    echo "ingest_hunt_commit: slice failed rc=$rc" >&2
    exit "$rc"
  fi
  if [ ! -f "$SLICE_PATH" ]; then
    echo "ingest_hunt_commit: slice did not write $SLICE_PATH" >&2
    exit 1
  fi
  mapfile -t lines < <(write_slice_outputs)
  action="${lines[0]:-idle}"
  explore="${lines[1]:-false}"
  stop_after="${lines[2]:-false}"
  if [ "$action" != "ran" ]; then
    break
  fi
  note_finished
  if [ "$stop_after" = "true" ]; then
    echo "ingest_hunt_commit: early stop after idle streak — ending ${LANE} hunt"
    break
  fi
  if [ "$(date +%s)" -ge "$deadline" ]; then
    flush_pending
    break
  fi
done

catalogue_explore="false"
if [ "$EXPLORE" = "1" ] && [ "$explore" = "true" ]; then
  catalogue_explore="true"
fi
if [ -n "${GITHUB_OUTPUT:-}" ]; then
  echo "catalogue_explore=${catalogue_explore}" >> "$GITHUB_OUTPUT"
fi

flush_pending
ftse-library ingest-hunt-finish \
  --lane "$LANE" \
  --state-path "$STATE_PATH" \
  --json-path /tmp/ingest_hunt_finish.json
push_artifacts
