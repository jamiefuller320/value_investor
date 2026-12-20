"""Dashboard queue / hunter health snapshot — idle vs blocked vs running."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from value_investor.engineering_queue import (
    COMMITTED_TASKS_PATH,
    DEFAULT_AUTOMATION_PATH,
    DEFAULT_LATEST_PATH,
    evaluate_engineering_dispatch,
    load_engineering_tasks,
    summarize_queue,
)
from value_investor.engineering_recovery import (
    count_attention_parked_tasks,
    get_queue_clearing_state,
    is_queue_clearing_pause_active,
)
from value_investor.storage import read_json, skip_committed_docs_write_under_pytest, write_json

DEFAULT_QUEUE_HEALTH_PATH = Path("docs/data/queue_health.json")
DEFAULT_OPS_STATUS_PATH = Path("docs/data/ops_status.json")

SCHEMA_VERSION = 1


def _lane_state(*, idle: bool, running: bool, blocked: bool) -> str:
    if running:
        return "running"
    if blocked:
        return "blocked"
    if idle:
        return "idle"
    return "unknown"


def _read_ops_status(path: Path = DEFAULT_OPS_STATUS_PATH) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        payload = read_json(path)
    except (OSError, ValueError, TypeError):
        return None
    return payload if isinstance(payload, dict) else None


def _merge_lane_snapshot(
    *,
    status: Any,
    open_prs: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    pr_open = int(getattr(status, "pr_open_count", 0) or 0)
    in_flight_pr = getattr(status, "in_flight_pr", None)
    eng_prs = []
    for row in open_prs or []:
        branch = str(row.get("headRefName") or row.get("head_branch") or "")
        if branch.startswith("cursor/eng-"):
            eng_prs.append(
                {
                    "number": row.get("number"),
                    "branch": branch,
                    "draft": bool(row.get("isDraft") or row.get("draft")),
                }
            )

    idle = pr_open == 0 and not eng_prs and in_flight_pr is None
    running = pr_open > 0 or bool(eng_prs) or in_flight_pr is not None
    blocked = False
    detail = "No open engineering PRs — auto-merge waits for green CI on a branch."
    if eng_prs:
        nums = ", ".join(f"#{row['number']}" for row in eng_prs if row.get("number"))
        detail = f"Open engineering PR(s) {nums or 'present'} — merge fires on CI success."
    elif in_flight_pr:
        detail = (
            f"In-flight PR #{in_flight_pr} — auto-merge is event-driven (not a background merger)."
        )

    return {
        "state": _lane_state(idle=idle, running=running and not blocked, blocked=blocked),
        "idle": idle,
        "running": running,
        "blocked": blocked,
        "pr_open_count": pr_open,
        "open_engineering_prs": eng_prs,
        "in_flight_pr": in_flight_pr,
        "detail": detail,
    }


def _agent_lane_snapshot(
    *,
    tasks_path: Path,
    open_prs: list[dict[str, Any]] | None,
    dispatch: Any,
    clash_summary: dict[str, Any] | None,
) -> dict[str, Any]:
    status = dispatch.status
    open_count = int(getattr(status, "open_count", 0) or 0)
    pr_open_count = int(getattr(status, "pr_open_count", 0) or 0)
    pause_active = is_queue_clearing_pause_active(tasks_path=tasks_path)
    from value_investor.project_traffic import (
        get_traffic_control_state,
        is_traffic_pause_active,
    )

    traffic_pause = is_traffic_pause_active(tasks_path=tasks_path)
    traffic_state = get_traffic_control_state(tasks_path=tasks_path)
    attention_parked = count_attention_parked_tasks(tasks_path=tasks_path)
    should_dispatch = bool(getattr(dispatch, "should_dispatch", False))
    reason = str(getattr(dispatch, "reason", "") or "")

    clash = clash_summary or {}
    blocked_count = int(clash.get("blocked_count") or 0)
    eligible_count = int(clash.get("dispatch_eligible_count") or 0)

    idle = open_count == 0 and pr_open_count == 0
    orphan_pr_open = pr_open_count > 0 and open_count == 0
    running = should_dispatch or (pr_open_count > 0 and open_count > 0)
    blocked = (
        pause_active
        or traffic_pause
        or blocked_count > 0
        or (open_count > 0 and not should_dispatch)
        or orphan_pr_open
    )

    if orphan_pr_open:
        detail = (
            f"Orphan pr_open state ({pr_open_count} pr_open, 0 open) — "
            "recover-queue should reconcile or mark merged."
        )
    elif traffic_pause:
        stuck = int(traffic_state.get("stuck_pr_count") or 0)
        detail = (
            f"Traffic pause — {stuck} stuck PR(s). "
            f"{reason or 'Clear CI failures / merge conflicts to resume.'}"
        )
    elif pause_active:
        detail = (
            f"Dispatch paused — {attention_parked} attention-parked task(s). "
            f"{reason or 'Clear backlog to resume.'}"
        )
    elif idle:
        detail = "No open engineering tasks — queue is idle."
    elif should_dispatch:
        detail = reason or "Queue ready — hourly dispatch or ops monitor may start the agent."
    elif blocked_count and open_count:
        detail = f"{blocked_count} open task(s) blocked by file clash or policy — {reason}"
    else:
        detail = reason or "Agent dispatch held."

    next_task = getattr(status, "next_task", None)
    next_task_id = getattr(next_task, "id", None) if next_task else None

    return {
        "state": _lane_state(idle=idle, running=running and not blocked, blocked=blocked),
        "idle": idle,
        "running": running,
        "blocked": blocked,
        "should_dispatch": should_dispatch,
        "pause_active": pause_active,
        "traffic_pause_active": traffic_pause,
        "attention_parked_count": attention_parked,
        "open_count": open_count,
        "pr_open_count": pr_open_count,
        "dispatch_eligible_count": eligible_count,
        "blocked_task_count": blocked_count,
        "next_task_id": next_task_id,
        "reason": reason,
        "detail": detail,
    }


def _ingest_occupancy_row(ops_status_path: Path) -> dict[str, Any]:
    """Occupancy beside this ops-status file. Missing inputs stay a quiet row."""
    from value_investor.ingest_occupancy import build_ingest_occupancy

    data_dir = Path(ops_status_path).parent
    return build_ingest_occupancy(
        dispatch_path=data_dir / "library" / "euro_ingest_dispatch.json",
        market_status_path=data_dir / "market_status.json",
        pack_run_path=data_dir / "universe_filing_archive_pack_run.json",
        tasks_path=data_dir / "engineering_tasks.json",
    )


def build_queue_health_snapshot(
    *,
    tasks_path: Path = COMMITTED_TASKS_PATH,
    ops_status_path: Path = DEFAULT_OPS_STATUS_PATH,
    open_prs: list[dict[str, Any]] | None = None,
    pr_fix_path: Path | None = None,
    now: datetime | None = None,
    observe_utilization: dict[str, Any] | None = None,
    lifecycle_maturity: dict[str, Any] | None = None,
    n200_pipeline_health: dict[str, Any] | None = None,
    n201_pipeline_health: dict[str, Any] | None = None,
    n210_pipeline_health: dict[str, Any] | None = None,
    n206_pipeline_health: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Roll up merge lane, agent lane, and ops monitor into one dashboard snapshot."""
    from value_investor.engineering_preflight import clash_report_for_queue
    from value_investor.engineering_queue import in_flight_allowed_paths

    data = load_engineering_tasks(tasks_path)
    status = summarize_queue(data, tasks_path=tasks_path, open_prs=open_prs)
    dispatch = evaluate_engineering_dispatch(tasks_path=tasks_path, open_prs=open_prs)
    in_flight_paths = in_flight_allowed_paths(data, open_prs=open_prs)
    clash_summary = clash_report_for_queue(
        data,
        blocked_paths=in_flight_paths,
        open_prs=open_prs,
    )

    merge_lane = _merge_lane_snapshot(status=status, open_prs=open_prs)
    agent_lane = _agent_lane_snapshot(
        tasks_path=tasks_path,
        open_prs=open_prs,
        dispatch=dispatch,
        clash_summary=clash_summary,
    )
    clearing = get_queue_clearing_state(tasks_path=tasks_path)
    from value_investor.project_traffic import get_traffic_control_state

    traffic = get_traffic_control_state(tasks_path=tasks_path)
    ops_status = _read_ops_status(ops_status_path)
    from value_investor.engineering_narrow_merge import list_todays_engineering_merges
    from value_investor.task_completion_monitor import build_task_completion_monitor

    clock = now or datetime.now(UTC)
    merges_today = list_todays_engineering_merges(tasks_path=tasks_path, now=clock)
    completion_monitor = build_task_completion_monitor(
        tasks_path=tasks_path,
        pr_fix_path=pr_fix_path,
        now=clock,
    )
    from value_investor.library_stall_task_triage import summarize_library_stall_parks

    library_stall_parks = summarize_library_stall_parks(list(data.get("tasks") or []))
    if observe_utilization is None:
        from value_investor.observe_utilization import build_observe_utilization_snapshot

        observe_utilization = build_observe_utilization_snapshot(
            ops_status_path=ops_status_path,
            now=clock,
        )
    if lifecycle_maturity is None:
        from value_investor.lifecycle_maturity_trajectory import (
            build_lifecycle_maturity_snapshot,
        )

        lifecycle_maturity = build_lifecycle_maturity_snapshot(
            ops_status_path=ops_status_path,
            now=clock,
        )
    if n200_pipeline_health is None:
        from value_investor.n200_tech_timing_observe import (
            build_n200_pipeline_health_projection,
        )

        # Prefer sibling of ops_status when callers pass a temp data dir.
        n200_store = Path(ops_status_path).parent / "n200_tech_timing_observe.json"
        n200_pipeline_health = build_n200_pipeline_health_projection(
            store_path=n200_store,
            ops_status_path=ops_status_path,
            ops_status=ops_status,
            now=clock,
        )
    if n201_pipeline_health is None:
        from value_investor.n201_value_mom_observe import (
            build_n201_pipeline_health_projection,
        )

        n201_store = Path(ops_status_path).parent / "n201_value_mom_observe.json"
        n201_pipeline_health = build_n201_pipeline_health_projection(
            store_path=n201_store,
            ops_status_path=ops_status_path,
            ops_status=ops_status,
            now=clock,
        )
    if n210_pipeline_health is None:
        from value_investor.n210_ai_judgment_observe import (
            build_n210_pipeline_health_projection,
        )

        n210_store = Path(ops_status_path).parent / "n210_ai_judgment_observe.json"
        n210_pipeline_health = build_n210_pipeline_health_projection(
            store_path=n210_store,
            ops_status_path=ops_status_path,
            ops_status=ops_status,
            now=clock,
        )
    if n206_pipeline_health is None:
        from value_investor.n206_plain_ey_observe import (
            build_n206_pipeline_health_projection,
        )

        n206_store = Path(ops_status_path).parent / "n206_plain_ey_observe.json"
        n206_pipeline_health = build_n206_pipeline_health_projection(
            store_path=n206_store,
            ops_status_path=ops_status_path,
            ops_status=ops_status,
            now=clock,
        )

    overall = "ok"
    if agent_lane["blocked"] or merge_lane["blocked"]:
        overall = "blocked"
    elif agent_lane["idle"] and merge_lane["idle"]:
        overall = "idle"
    elif agent_lane["running"] or merge_lane["running"]:
        overall = "active"

    headline = "Queue and hunter idle."
    if overall == "blocked":
        headline = agent_lane["detail"] if agent_lane["blocked"] else merge_lane["detail"]
    elif overall == "active":
        parts = []
        if merge_lane["running"]:
            parts.append("merge lane active")
        if agent_lane["running"]:
            parts.append("agent lane active")
        headline = "; ".join(parts).capitalize() + "."

    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": clock.isoformat(),
        "overall": overall,
        "headline": headline,
        "merge_lane": merge_lane,
        "agent_lane": agent_lane,
        "queue_clearing": {
            "pause_active": bool(clearing.get("pause_active")),
            "attention_parked_count": int(clearing.get("attention_parked_count") or 0),
            "evaluated_at": clearing.get("evaluated_at"),
        },
        "traffic_control": {
            "pause_active": bool(traffic.get("pause_active")),
            "stuck_pr_count": int(traffic.get("stuck_pr_count") or 0),
            "pause_reasons": list(
                traffic.get("pause_reasons") or traffic.get("stuck_reasons") or []
            ),
            "evaluated_at": traffic.get("evaluated_at"),
        },
        "ops_monitor": {
            "run_at": (ops_status or {}).get("run_at"),
            "overall": (ops_status or {}).get("overall"),
            "should_dispatch_engineering": (ops_status or {}).get("should_dispatch_engineering"),
        },
        "merges_today": merges_today,
        "verified_merges_today_count": sum(
            1 for row in merges_today if row.get("independently_verified")
        ),
        "completion_monitor": completion_monitor,
        "library_stall_parks": library_stall_parks,
        "observe_utilization": observe_utilization,
        # L463 — separate from observe_utilization / beat_market / exit_shadow.
        "lifecycle_maturity_trajectory": lifecycle_maturity,
        # N200 — mechanism throughput (phase/volume); not alpha / not capital-ready.
        "n200_pipeline_health": n200_pipeline_health,
        # N201 — launch-queue waiter; fixed-stake mechanism only (F8).
        "n201_pipeline_health": n201_pipeline_health,
        # N210 — B3 fixed-stake AI/filter judgment observe; not assessment primary.
        "n210_pipeline_health": n210_pipeline_health,
        # N206 — patient plain-EY identity; alone-first; not assessment primary.
        "n206_pipeline_health": n206_pipeline_health,
        "ingest_occupancy": _ingest_occupancy_row(ops_status_path),
    }


def refresh_queue_health_ui(
    *,
    automation_path: Path | None = None,
    latest_path: Path | None = None,
    queue_health_path: Path | None = None,
    tasks_path: Path | None = None,
    ops_status_path: Path | None = None,
    open_prs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Write queue_health.json and embed in automation.json / latest.json.

    Unset paths, including the observe-utilization and lifecycle-maturity
    stores, sit beside the first explicit one (automation, queue health or
    tasks), so a caller pointed at another data dir never writes docs/data.
    """
    from value_investor.lifecycle_maturity_trajectory import (
        refresh_lifecycle_maturity_trajectory,
    )
    from value_investor.n200_tech_timing_observe import (
        build_n200_pipeline_health_projection,
    )
    from value_investor.n201_value_mom_observe import (
        build_n201_pipeline_health_projection,
    )
    from value_investor.n206_plain_ey_observe import (
        build_n206_pipeline_health_projection,
    )
    from value_investor.n210_ai_judgment_observe import (
        build_n210_pipeline_health_projection,
    )
    from value_investor.observe_utilization import refresh_observe_utilization

    anchor = automation_path or queue_health_path or tasks_path or DEFAULT_AUTOMATION_PATH
    data_dir = Path(anchor).parent
    automation_path = automation_path or data_dir / DEFAULT_AUTOMATION_PATH.name
    latest_path = latest_path or data_dir / DEFAULT_LATEST_PATH.name
    queue_health_path = queue_health_path or data_dir / DEFAULT_QUEUE_HEALTH_PATH.name
    tasks_path = tasks_path or data_dir / COMMITTED_TASKS_PATH.name
    ops_status_path = ops_status_path or data_dir / DEFAULT_OPS_STATUS_PATH.name

    if skip_committed_docs_write_under_pytest(tasks_path):
        return {
            "queue_health_path": str(queue_health_path),
            "overall": "unknown",
            "headline": "skipped during pytest (committed docs guard)",
            "merge_lane": {"state": "unknown"},
            "agent_lane": {"state": "unknown"},
            "skipped_pytest_guard": True,
        }

    observe = refresh_observe_utilization(
        ops_status_path=ops_status_path,
        store_path=data_dir / "observe_utilization.json",
    )
    maturity = refresh_lifecycle_maturity_trajectory(
        ops_status_path=ops_status_path,
        store_path=data_dir / "lifecycle_maturity_trajectory.json",
        board_path=data_dir / "lifecycle_board.json",
    )
    # Read existing observe stores only — ops-monitor already refreshes scores.
    n200_health = build_n200_pipeline_health_projection(
        store_path=data_dir / "n200_tech_timing_observe.json",
        ops_status_path=ops_status_path,
    )
    n201_health = build_n201_pipeline_health_projection(
        store_path=data_dir / "n201_value_mom_observe.json",
        ops_status_path=ops_status_path,
    )
    n210_health = build_n210_pipeline_health_projection(
        store_path=data_dir / "n210_ai_judgment_observe.json",
        ops_status_path=ops_status_path,
    )
    n206_health = build_n206_pipeline_health_projection(
        store_path=data_dir / "n206_plain_ey_observe.json",
        ops_status_path=ops_status_path,
    )
    snapshot = build_queue_health_snapshot(
        tasks_path=tasks_path,
        ops_status_path=ops_status_path,
        open_prs=open_prs,
        observe_utilization=observe,
        lifecycle_maturity=maturity,
        n200_pipeline_health=n200_health,
        n201_pipeline_health=n201_health,
        n210_pipeline_health=n210_health,
        n206_pipeline_health=n206_health,
    )
    now = snapshot["generated_at"]
    queue_health_path = Path(queue_health_path)
    queue_health_path.parent.mkdir(parents=True, exist_ok=True)
    write_json(queue_health_path, snapshot, compact=False)

    automation_path = Path(automation_path)
    if automation_path.exists():
        try:
            auto = read_json(automation_path)
        except (OSError, ValueError, TypeError):
            auto = {}
        if not isinstance(auto, dict):
            auto = {}
    else:
        auto = {}
    auto["queue_health"] = snapshot
    auto["generated_at"] = now
    automation_path.parent.mkdir(parents=True, exist_ok=True)
    write_json(automation_path, auto, compact=False)

    latest_path = Path(latest_path)
    if latest_path.exists():
        try:
            latest = read_json(latest_path)
        except (OSError, ValueError, TypeError):
            latest = None
        if isinstance(latest, dict):
            automation = latest.get("automation")
            if isinstance(automation, dict):
                automation["queue_health"] = snapshot
                automation["generated_at"] = now
            else:
                latest["automation"] = {"queue_health": snapshot, "generated_at": now}
            # Leave the bundle generated_at / run_at alone. Queue health lives
            # on automation.json (dashboard sidecar) and under automation here.
            # A top-level stamp made Sunday's newer screen look stale and the
            # commit helper skipped docs/data/latest.json.
            write_json(latest_path, latest, compact=True, compress=False)

    return {
        "queue_health_path": str(queue_health_path),
        "overall": snapshot["overall"],
        "headline": snapshot["headline"],
        "merge_lane": snapshot["merge_lane"]["state"],
        "agent_lane": snapshot["agent_lane"]["state"],
    }
