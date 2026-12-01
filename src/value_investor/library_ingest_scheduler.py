"""Runtime P2 ingest scheduler: wait on the head, spend leftover, fill down.

Spare width comes from ``dynamic_ingest_width`` (unfilled names, host budget
left, time left). While ``head_needs_fat_slot`` is true the head's unfilled
names are reserved from the host budget first — one name each, not the unused
job ceiling. Leftover minutes still boost a spare clock that is shorter than
the head's unused time. Spare streams pass live workflow busyness in from GHA.

A slot that finishes early keeps its own window and walks the other seated
books. After those books have been looked at, the same window continues into
Trading 212 catalogue names already screened buy or strong_buy and works them
toward filing parity. Sprint, sprint 2, maintenance, and the head continuation
each resume from their own cursor, so one slot cannot move another's name. A
slot that has not written a cursor yet continues once from
``catalogue_buy_tier_cursor.json``, then keeps its own file. A clock cutoff
leaves that slot's cursor on the name still being fetched. The continuation
does not open a market or a strategy book, and it does not add a sprint
workflow. The spare does not hand its clock to the head workflow.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from value_investor.data_library import DEFAULT_LIBRARY_ROOT
from value_investor.library_ingest_cascade import (
    KIND_FILING_BODY,
    IngestCascadeConfig,
    evaluate_ingest_cascade,
    head_market_id,
    load_cascade_config,
    scale_spare_budget,
    should_skip_spare_stream,
)
from value_investor.library_ingest_dispatch import (
    PARALLEL_SPRINT_POLICY_KEYS,
    list_library_ingest_parallel_sprint_markets,
)
from value_investor.storage import read_json, write_json

DEFAULT_RUNTIME_STATE_PATH = Path("docs/data/library/ingest_cascade_runtime.json")
ROTATION_CURSOR_FILENAME = "ingest_slot_rotation.json"
BUY_TIER_CURSOR_FILENAME = "catalogue_buy_tier_cursor.json"
# One resume file per slot. Sharing the legacy file let sprint and maintenance
# commit over each other and skip the name the other slot was still on.
BUY_TIER_CURSOR_SLOTS = ("sprint", "sprint_2", "maintenance", "head")
FULL_STREAM_TARGETS = 24
FULL_STREAM_RUNTIME = 4200.0
MOVE_ON_LIST_DONE = "list_done"
MOVE_ON_NOTHING_IMPROVES = "nothing_improves"
# Same floor the per-name hunt uses before it will start another name.
SLOT_MIN_SLICE_SECONDS = 45.0


def _parse_dt(raw: Any) -> datetime | None:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def load_runtime_state(path: Path | None = None) -> dict[str, Any]:
    path = Path(path or DEFAULT_RUNTIME_STATE_PATH)
    if not path.exists():
        return {"schema_version": 1, "allocations": []}
    try:
        data = read_json(path)
    except (OSError, ValueError):
        return {"schema_version": 1, "allocations": []}
    return data if isinstance(data, dict) else {"schema_version": 1, "allocations": []}


def leftover_seconds(
    state: dict[str, Any] | None,
    *,
    config: IngestCascadeConfig,
    now: datetime | None = None,
) -> float:
    """Remaining leftover seconds from the last head run, or 0 if stale/empty."""
    row = dict((state or {}).get("head_run") or {})
    leftover = float(row.get("leftover_seconds") or 0.0)
    if leftover < config.min_leftover_seconds:
        return 0.0
    finished = _parse_dt(row.get("finished_at"))
    if finished is None:
        return 0.0
    when = now or datetime.now(UTC)
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    if finished.tzinfo is None:
        finished = finished.replace(tzinfo=UTC)
    age = (when - finished.astimezone(UTC)).total_seconds()
    if age < 0 or age > config.leftover_max_age_seconds:
        return 0.0
    claimed = 0.0
    for alloc in list((state or {}).get("allocations") or []):
        if not isinstance(alloc, dict):
            continue
        claimed += float(alloc.get("granted_seconds") or 0.0)
    return max(0.0, leftover - claimed)


def record_head_run(
    *,
    used_seconds: float,
    budget_seconds: float,
    runtime_cutoff: bool,
    head_market: str,
    head_at_parity: bool,
    now: datetime | None = None,
    path: Path | None = None,
) -> dict[str, Any]:
    """Persist leftover minutes after a focus-market ingest run."""
    when = now or datetime.now(UTC)
    used = max(0.0, float(used_seconds))
    budget = max(0.0, float(budget_seconds))
    leftover = 0.0 if runtime_cutoff else max(0.0, budget - used)
    state = {
        "schema_version": 1,
        "updated_at": when.isoformat(),
        "head_market": head_market,
        "head_at_parity": bool(head_at_parity),
        "head_run": {
            "finished_at": when.isoformat(),
            "budget_seconds": budget,
            "used_seconds": used,
            "leftover_seconds": leftover,
            "runtime_cutoff": bool(runtime_cutoff),
        },
        "allocations": [],
    }
    dest = Path(path or DEFAULT_RUNTIME_STATE_PATH)
    dest.parent.mkdir(parents=True, exist_ok=True)
    write_json(dest, state, compact=False)
    return state


def claim_leftover(
    state: dict[str, Any],
    *,
    stream: int,
    granted_seconds: float,
    now: datetime | None = None,
    path: Path | None = None,
) -> dict[str, Any]:
    """Record that a spare stream spent leftover seconds."""
    when = now or datetime.now(UTC)
    allocations = list(state.get("allocations") or [])
    allocations.append(
        {
            "stream": int(stream),
            "at": when.isoformat(),
            "granted_seconds": max(0.0, float(granted_seconds)),
        }
    )
    state["allocations"] = allocations
    state["updated_at"] = when.isoformat()
    dest = Path(path or DEFAULT_RUNTIME_STATE_PATH)
    dest.parent.mkdir(parents=True, exist_ok=True)
    write_json(dest, state, compact=False)
    return state


def fill_down_markets(
    stream: int,
    *,
    policy: dict[str, Any],
    needing: list[str],
) -> list[str]:
    """Assigned stream markets first; if none need work, next queue names with gaps."""
    needing_set = {str(m).strip() for m in needing if str(m).strip()}
    focus = head_market_id(policy)
    assigned = [
        mid
        for mid in list_library_ingest_parallel_sprint_markets(
            policy=policy,
            parallel_stream=stream,
        )
        if mid in needing_set
    ]
    if assigned:
        return assigned
    reserved: set[str] = {focus}
    for other in PARALLEL_SPRINT_POLICY_KEYS:
        if other == stream:
            continue
        reserved.update(
            list_library_ingest_parallel_sprint_markets(
                policy=policy,
                parallel_stream=other,
            )
        )
    from value_investor.library_ingest_dispatch import sprint_expansion_market_order

    filled: list[str] = []
    for name in sprint_expansion_market_order(policy):
        if not name or name in reserved or name not in needing_set:
            continue
        filled.append(name)
    return filled


@dataclass
class IngestSchedulerDecision:
    action: str
    stream: int
    markets: list[str] = field(default_factory=list)
    max_targets: int = FULL_STREAM_TARGETS
    max_runtime_seconds: float = FULL_STREAM_RUNTIME
    leftover_granted: float = 0.0
    wait_seconds: float = 0.0
    reason: str = ""
    code: str = ""
    cascade: dict[str, Any] = field(default_factory=dict)
    budget_mode: str = "full"

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "stream": self.stream,
            "markets": self.markets,
            "max_targets": self.max_targets,
            "max_runtime_seconds": self.max_runtime_seconds,
            "leftover_granted": self.leftover_granted,
            "wait_seconds": self.wait_seconds,
            "reason": self.reason,
            "code": self.code,
            "cascade": self.cascade,
            "budget_mode": self.budget_mode,
        }


def evaluate_scheduler(
    stream: int,
    *,
    policy: dict[str, Any],
    head_at_parity: bool,
    needing_markets: list[str],
    requested_targets: int = FULL_STREAM_TARGETS,
    requested_runtime: float = FULL_STREAM_RUNTIME,
    head_in_progress: bool | None = None,
    higher_spare_in_progress: bool = False,
    phase2_ready: bool = False,
    leftover_state: dict[str, Any] | None = None,
    now: datetime | None = None,
    waited_seconds: float = 0.0,
    unfilled_names: int | None = None,
    head_unfilled_names: int | None = None,
    unfilled_by_market: dict[str, int] | None = None,
    kind: str = KIND_FILING_BODY,
    host_budget_left: int | None = None,
) -> IngestSchedulerDecision:
    """Decide whether a spare stream should wait, skip, or run — and on what budget."""
    when = now or datetime.now(UTC)
    config = load_cascade_config(policy)
    cascade = evaluate_ingest_cascade(
        policy,
        head_at_parity=head_at_parity,
        now=when,
        phase2_ready=phase2_ready,
    )
    markets = fill_down_markets(stream, policy=policy, needing=needing_markets)
    if unfilled_by_market is not None:
        unfilled_names = sum(int(unfilled_by_market.get(name, 0) or 0) for name in markets)
    if not config.enabled or not cascade.head_needs_fat_slot:
        targets, runtime, mode = scale_spare_budget(
            stream,
            requested_targets,
            requested_runtime,
            config=config,
            head_needs_fat=False,
            unfilled=unfilled_names,
            head_unfilled=head_unfilled_names,
            kind=kind,
            host_budget_left=host_budget_left,
        )
        action = "run" if markets and targets > 0 else "skip"
        if not cascade.enabled:
            code = "cascade_off"
            reason = (
                "No markets with filing gaps."
                if action == "skip"
                else "Cascade off — peer budgets."
            )
        elif action == "skip" and unfilled_names is not None and int(unfilled_names) <= 0:
            code = "empty_strand"
            reason = "Strand has nothing to fetch this run — width 0."
        elif action == "skip":
            code = "no_gaps"
            reason = "No markets with filing gaps."
        else:
            code = "head_released"
            reason = "Head released the priority slot — spare streams run at full caps."
        return IngestSchedulerDecision(
            action=action,
            stream=stream,
            markets=markets,
            max_targets=targets,
            max_runtime_seconds=runtime,
            budget_mode=mode,
            reason=reason,
            code=code,
            cascade=cascade.to_dict(),
        )

    if config.scheduler_enabled:
        blockers = bool(higher_spare_in_progress) or head_in_progress is True
        if blockers:
            remaining_wait = max(0.0, config.spare_wait_seconds - float(waited_seconds or 0.0))
            if remaining_wait > 0:
                return IngestSchedulerDecision(
                    action="wait",
                    stream=stream,
                    wait_seconds=remaining_wait,
                    reason=(
                        "Head or higher spare stream is still running — "
                        "wait before claiming leftover."
                    ),
                    code="wait_predecessor",
                    cascade=cascade.to_dict(),
                )
            return IngestSchedulerDecision(
                action="skip",
                stream=stream,
                reason="Head or higher spare stream still running after wait — yield the slot.",
                code="yield_after_wait",
                cascade=cascade.to_dict(),
            )

        leftover = leftover_seconds(leftover_state, config=config, now=when)
        spare_targets, spare_runtime, _spare_mode = scale_spare_budget(
            stream,
            requested_targets,
            requested_runtime,
            config=config,
            head_needs_fat=True,
            unfilled=unfilled_names,
            head_unfilled=head_unfilled_names,
            kind=kind,
            host_budget_left=host_budget_left,
        )
        if spare_targets <= 0:
            return IngestSchedulerDecision(
                action="skip",
                stream=stream,
                markets=markets,
                max_targets=0,
                max_runtime_seconds=0.0,
                reason="Strand has nothing to fetch this run — width 0.",
                code="empty_strand",
                cascade=cascade.to_dict(),
                budget_mode="empty",
            )
        # Leftover must not shrink the spare slot; it only boosts when larger.
        if leftover >= config.min_leftover_seconds and leftover > spare_runtime:
            runtime = min(float(requested_runtime), leftover)
            frac = runtime / float(requested_runtime) if requested_runtime else 1.0
            targets = max(1, int(round(int(requested_targets) * frac)))
            action = "run" if markets else "skip"
            return IngestSchedulerDecision(
                action=action,
                stream=stream,
                markets=markets,
                max_targets=targets if action == "run" else spare_targets,
                max_runtime_seconds=runtime if action == "run" else spare_runtime,
                leftover_granted=runtime if action == "run" else 0.0,
                budget_mode="leftover",
                reason=(
                    f"Work-conserving leftover {runtime:.0f}s from the head run."
                    if action == "run"
                    else "Leftover exists but no queue market needs ingest."
                ),
                code="leftover" if action == "run" else "no_gaps",
                cascade=cascade.to_dict(),
            )

    # Dynamic width. Hour skip is only a fallback when we could not observe
    # whether the head workflow is running (local CLI / no GHA wait).
    if head_in_progress is None and should_skip_spare_stream(
        stream,
        hour_utc=when.astimezone(UTC).hour if when.tzinfo else when.replace(tzinfo=UTC).hour,
        config=config,
        head_needs_fat=True,
    ):
        skip_targets, skip_runtime, _skip_mode = scale_spare_budget(
            stream,
            requested_targets,
            requested_runtime,
            config=config,
            head_needs_fat=True,
            unfilled=unfilled_names,
            head_unfilled=head_unfilled_names,
            kind=kind,
            host_budget_left=host_budget_left,
        )
        return IngestSchedulerDecision(
            action="skip",
            stream=stream,
            max_targets=skip_targets,
            max_runtime_seconds=skip_runtime,
            reason="Head busyness unknown; stream 2 yields the peak hour as a fallback.",
            code="peak_hour_fallback",
            cascade=cascade.to_dict(),
            budget_mode="spare",
        )

    targets, runtime, mode = scale_spare_budget(
        stream,
        requested_targets,
        requested_runtime,
        config=config,
        head_needs_fat=True,
        unfilled=unfilled_names,
        head_unfilled=head_unfilled_names,
        kind=kind,
        host_budget_left=host_budget_left,
    )
    if targets <= 0:
        return IngestSchedulerDecision(
            action="skip",
            stream=stream,
            markets=markets,
            max_targets=0,
            max_runtime_seconds=0.0,
            budget_mode="empty",
            reason="Strand has nothing to fetch this run — width 0.",
            code="empty_strand",
            cascade=cascade.to_dict(),
        )
    action = "run" if markets else "skip"
    return IngestSchedulerDecision(
        action=action,
        stream=stream,
        markets=markets,
        max_targets=targets,
        max_runtime_seconds=runtime,
        budget_mode=mode,
        reason=(
            "Spare width is min(unfilled, host budget left, time left)."
            if action == "run"
            else "No markets with filing gaps."
        ),
        code="dynamic_width" if action == "run" else "no_gaps",
        cascade=cascade.to_dict(),
    )


def _clean_market(raw: Any) -> str:
    return str(raw or "").strip()


def seated_book_ids(policy: dict[str, Any] | None) -> list[str]:
    """Books that already have a seat on the head, a spare stream, or maintenance.

    Order is focus, stream 1, stream 2, then the admitted roster. A
    ``market_queue`` name that is not on one of those seats stays out, and so
    does every Trading 212 catalogue symbol.
    """
    from value_investor.library_ingest_dispatch import list_library_ingest_parallel_sprint_markets
    from value_investor.market_shard_admission import admitted_learning_markets_for_policy

    row = policy or {}
    ordered: list[str] = []

    def add(raw: Any) -> None:
        name = _clean_market(raw)
        if name and name not in ordered:
            ordered.append(name)

    add(head_market_id(row))
    for stream in (1, 2):
        for market_id in list_library_ingest_parallel_sprint_markets(
            policy=row,
            parallel_stream=stream,
        ):
            add(market_id)
    for market_id in admitted_learning_markets_for_policy(row):
        add(market_id)
    return ordered


def rotate_stable(markets: list[str], last_completed: str | None) -> list[str]:
    """Start just after ``last_completed``, keeping the given order."""
    ordered = [_clean_market(market) for market in markets if _clean_market(market)]
    if not ordered:
        return []
    last = _clean_market(last_completed)
    if not last or last not in ordered:
        return ordered
    index = ordered.index(last)
    return ordered[index + 1 :] + ordered[: index + 1]


def plan_slot_rotation(
    books: list[str],
    *,
    head: str,
    head_needs_fat_slot: bool,
    last_completed: str | None = None,
) -> list[str]:
    """Head first while it needs the fat slot, then the other seated books.

    The tail rotates after the last book this slot moved on from, so a window
    that ends mid-walk does not restart the same second book next run. A
    released head stays in that rotation and does not take the first claim.
    """
    ordered: list[str] = []
    for raw in books:
        name = _clean_market(raw)
        if name and name not in ordered:
            ordered.append(name)
    head_id = _clean_market(head)
    if head_needs_fat_slot and head_id:
        others = [name for name in ordered if name != head_id]
        return [head_id, *rotate_stable(others, last_completed)]
    return rotate_stable(ordered, last_completed)


def improved_count(value: Any) -> int | None:
    """Normalize a loop ``improved`` field. Missing stays unknown."""
    if value is None:
        return None
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, list):
        return len(value)
    return None


def book_move_on(
    *,
    targets: int,
    improved: int | None,
    runtime_cutoff: bool,
    requested_targets: int | None = None,
) -> str | None:
    """Why this book yields the rest of the slot, or None to keep working it.

    A clock cutoff ends the slot. It is not this book completing, so the book
    is not recorded as moved-on. An empty target list is done. A finished
    fetch that improved nothing yields the book even when names remain. A
    batch shorter than the one we asked for is the list running out.
    """
    if runtime_cutoff:
        return None
    if int(targets) <= 0:
        return MOVE_ON_LIST_DONE
    if improved is not None and int(improved) <= 0:
        return MOVE_ON_NOTHING_IMPROVES
    if (
        requested_targets is not None
        and int(requested_targets) > 0
        and int(targets) < int(requested_targets)
        and improved is not None
        and int(improved) > 0
    ):
        return MOVE_ON_LIST_DONE
    return None


def buy_tier_cursor_filename(slot: str | None = None) -> str:
    """Resume file for one slot. An empty slot is the legacy shared file."""
    token = str(slot or "").strip()
    if not token:
        return BUY_TIER_CURSOR_FILENAME
    safe = "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in token)
    return f"catalogue_buy_tier_cursor_{safe}.json"


def _read_cursor_file(path: Path) -> dict[str, Any] | None:
    """The saved object, or None when the file is not there yet."""
    if not path.exists():
        return None
    try:
        data = read_json(path)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def load_buy_tier_cursor(library_root: Path, *, slot: str | None = None) -> dict[str, Any]:
    """Where this slot's catalogue buy-tier deepen walk should start.

    Missing means the top. A named slot with no file of its own continues from
    the legacy shared cursor once. After that slot writes, only its file is read,
    so another slot's later commit cannot move it.
    """
    root = Path(library_root)
    own = _read_cursor_file(root / buy_tier_cursor_filename(slot))
    if own is not None:
        return own
    if slot:
        legacy = _read_cursor_file(root / BUY_TIER_CURSOR_FILENAME)
        if legacy is not None:
            return legacy
    return {}


def record_buy_tier_cursor(
    library_root: Path,
    resume: str | None,
    *,
    reason: str,
    now: datetime | None = None,
    slot: str | None = None,
) -> dict[str, Any]:
    """Remember the next catalogue name for this slot.

    ``None`` starts the next pass at the top. A named slot writes only its own
    file and leaves the other slots, including the legacy shared file, in place.
    """
    when = now or datetime.now(UTC)
    token = _clean_market(resume)
    payload: dict[str, Any] = {
        "schema_version": 1,
        "updated_at": when.isoformat(),
        "resume": token or None,
        "reason": str(reason or ""),
    }
    if slot:
        payload["slot"] = str(slot)
    dest = Path(library_root) / buy_tier_cursor_filename(slot)
    dest.parent.mkdir(parents=True, exist_ok=True)
    write_json(dest, payload, compact=False)
    return payload


def resume_name_order(names: list[str], resume: str | None) -> list[str]:
    """Open names from ``resume`` through the end of this pass.

    A missing resume, or a resume that is already past the last open name,
    starts at the top. Names before the resume stay for a later full pass.
    """
    ordered: list[str] = []
    seen: set[str] = set()
    for raw in names:
        ticker = _clean_market(raw)
        if ticker and ticker not in seen:
            seen.add(ticker)
            ordered.append(ticker)
    token = _clean_market(resume)
    if not token or not ordered:
        return ordered
    if token in ordered:
        return ordered[ordered.index(token) :]
    later = [name for name in ordered if name > token]
    return later if later else ordered


def next_open_name(names: list[str], ticker: str) -> str | None:
    """The open name after ``ticker``, or None when this pass has walked off the end."""
    ordered = resume_name_order(names, None)
    token = _clean_market(ticker)
    if not token or not ordered:
        return None
    if token in ordered:
        index = ordered.index(token)
        if index + 1 < len(ordered):
            return ordered[index + 1]
        return None
    later = [name for name in ordered if name > token]
    return later[0] if later else None


def markets_still_open(order: list[str], yielded: list[str] | set[str]) -> list[str]:
    """Seated books this slot has not yet moved on from."""
    skipped = {_clean_market(market) for market in yielded if _clean_market(market)}
    open_books: list[str] = []
    for market in order:
        name = _clean_market(market)
        if name and name not in skipped:
            open_books.append(name)
    return open_books


def load_rotation_cursor(library_root: Path) -> dict[str, Any]:
    path = Path(library_root) / ROTATION_CURSOR_FILENAME
    if not path.exists():
        return {}
    try:
        data = read_json(path)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def record_rotation_completed(
    library_root: Path,
    market_id: str,
    *,
    reason: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Remember the last seated book this slot moved on from."""
    market = _clean_market(market_id)
    when = now or datetime.now(UTC)
    payload = {
        "schema_version": 1,
        "updated_at": when.isoformat(),
        "last_completed": market,
        "reason": str(reason or ""),
    }
    dest = Path(library_root) / ROTATION_CURSOR_FILENAME
    dest.parent.mkdir(parents=True, exist_ok=True)
    write_json(dest, payload, compact=False)
    return payload


def walk_slot_books(
    order: list[str],
    *,
    run_book: Callable[[str, float], dict[str, Any]],
    budget_seconds: float,
    requested_targets: int | None = None,
    min_slice_seconds: float = SLOT_MIN_SLICE_SECONDS,
) -> dict[str, Any]:
    """Work seated books in order until the window, a cutoff, or the roster ends.

    ``run_book(market, seconds_left)`` returns ``targets``, ``improved``,
    ``runtime_cutoff``, and ``seconds``. A book that improves and fills the
    requested batch is called again. A short list or a pass that improves
    nothing advances to the next book. The spare's unused minutes are not
    returned to the head workflow.
    """
    books = [_clean_market(market) for market in order if _clean_market(market)]
    budget = max(0.0, float(budget_seconds))
    spent = 0.0
    visits: list[dict[str, Any]] = []
    moved_on: list[dict[str, str]] = []
    index = 0
    reason = "rotation_done"
    while index < len(books):
        remaining = budget - spent
        if remaining < float(min_slice_seconds):
            reason = "budget_spent"
            break
        market = books[index]
        outcome = dict(run_book(market, remaining) or {})
        used = max(0.0, float(outcome.get("seconds") or 0.0))
        spent += used
        cutoff = bool(outcome.get("runtime_cutoff"))
        targets = int(outcome.get("targets") or 0)
        improved = improved_count(outcome.get("improved")) if "improved" in outcome else None
        move = book_move_on(
            targets=targets,
            improved=improved,
            runtime_cutoff=cutoff,
            requested_targets=requested_targets,
        )
        if not cutoff and move is None and used <= 0:
            move = MOVE_ON_NOTHING_IMPROVES
        visit = {
            "market": market,
            "targets": targets,
            "improved": improved,
            "runtime_cutoff": cutoff,
            "seconds": used,
            "move_on": move,
        }
        visits.append(visit)
        if cutoff:
            reason = "runtime_cutoff"
            break
        if move:
            moved_on.append({"market": market, "reason": move})
            index += 1
            continue
        # Improving batch that filled the request: stay on this book.
    ran = any(int(visit.get("targets") or 0) > 0 for visit in visits)
    return {
        "action": "ran" if ran else "idle",
        "reason": reason if visits or reason == "budget_spent" else "rotation_done",
        "visits": visits,
        "moved_on": moved_on,
        "spent_seconds": spent,
        "remaining_seconds": max(0.0, budget - spent),
    }


def seated_walk_continues_to_buy_tier(reason: str) -> bool:
    """Buy tier starts once the seated roster has been walked.

    A cutoff or a spent window stays with the seated books. Euro depth's
    first claim is decided before this, in ``plan_slot_rotation``.
    """
    return str(reason or "") == "rotation_done"


def walk_catalogue_buy_tier(
    names: list[str],
    *,
    run_name: Callable[[str, float], dict[str, Any]],
    budget_seconds: float,
    min_slice_seconds: float = SLOT_MIN_SLICE_SECONDS,
) -> dict[str, Any]:
    """Work buy and strong_buy catalogue names toward filing parity.

    Called after the seated books have been looked at. ``run_name`` returns
    ``targets``, ``improved``, ``filing_parity``, ``runtime_cutoff``, and
    ``seconds``. A name that reaches parity, or a pass that adds no bodies,
    is moved on from. An improving name that is still short of parity is
    called again. This walk does not open a market or a strategy book.
    """
    tickers: list[str] = []
    seen: set[str] = set()
    for raw in names:
        ticker = str(raw or "").strip()
        if ticker and ticker not in seen:
            seen.add(ticker)
            tickers.append(ticker)
    budget = max(0.0, float(budget_seconds))
    spent = 0.0
    visits: list[dict[str, Any]] = []
    moved_on: list[dict[str, str]] = []
    index = 0
    reason = "buy_tier_done"
    while index < len(tickers):
        remaining = budget - spent
        if remaining < float(min_slice_seconds):
            reason = "budget_spent"
            break
        ticker = tickers[index]
        outcome = dict(run_name(ticker, remaining) or {})
        used = max(0.0, float(outcome.get("seconds") or 0.0))
        spent += used
        cutoff = bool(outcome.get("runtime_cutoff"))
        targets = int(outcome.get("targets") or 0)
        improved = improved_count(outcome.get("improved")) if "improved" in outcome else 0
        parity = bool(outcome.get("filing_parity"))
        move: str | None
        if cutoff:
            move = None
        elif parity:
            move = MOVE_ON_LIST_DONE
        elif targets <= 0 or improved <= 0:
            move = MOVE_ON_NOTHING_IMPROVES
        else:
            move = None
        if not cutoff and move is None and used <= 0:
            move = MOVE_ON_NOTHING_IMPROVES
        visits.append(
            {
                "name": ticker,
                "book": "catalogue_buy_tier",
                "targets": targets,
                "improved": improved,
                "filing_parity": parity,
                "runtime_cutoff": cutoff,
                "seconds": used,
                "move_on": move,
            }
        )
        if cutoff:
            reason = "runtime_cutoff"
            break
        if move:
            moved_on.append({"name": ticker, "reason": move})
            index += 1
            continue
    ran = any(int(visit.get("targets") or 0) > 0 for visit in visits)
    if not visits and reason != "budget_spent":
        reason = "buy_tier_idle"
    return {
        "action": "ran" if ran else "idle",
        "reason": reason,
        "book": "catalogue_buy_tier",
        "visits": visits,
        "moved_on": moved_on,
        "spent_seconds": spent,
        "remaining_seconds": max(0.0, budget - spent),
    }


def persist_head_runtime_from_loop(
    *,
    market_id: str,
    used_seconds: float,
    budget_seconds: float,
    runtime_cutoff: bool,
    head_at_parity: bool,
    policy: dict[str, Any] | None,
    library_root: Path = DEFAULT_LIBRARY_ROOT,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """Write leftover state when this loop was the cascade head market."""
    if market_id != head_market_id(policy):
        return None
    path = Path(library_root) / "ingest_cascade_runtime.json"
    return record_head_run(
        used_seconds=used_seconds,
        budget_seconds=budget_seconds,
        runtime_cutoff=runtime_cutoff,
        head_market=market_id,
        head_at_parity=head_at_parity,
        now=now,
        path=path,
    )


__all__ = [
    "DEFAULT_RUNTIME_STATE_PATH",
    "MOVE_ON_LIST_DONE",
    "MOVE_ON_NOTHING_IMPROVES",
    "ROTATION_CURSOR_FILENAME",
    "IngestSchedulerDecision",
    "book_move_on",
    "claim_leftover",
    "evaluate_scheduler",
    "fill_down_markets",
    "improved_count",
    "leftover_seconds",
    "BUY_TIER_CURSOR_FILENAME",
    "BUY_TIER_CURSOR_SLOTS",
    "buy_tier_cursor_filename",
    "load_buy_tier_cursor",
    "load_rotation_cursor",
    "next_open_name",
    "load_runtime_state",
    "markets_still_open",
    "persist_head_runtime_from_loop",
    "plan_slot_rotation",
    "record_buy_tier_cursor",
    "record_head_run",
    "record_rotation_completed",
    "resume_name_order",
    "rotate_stable",
    "seated_book_ids",
    "seated_walk_continues_to_buy_tier",
    "walk_catalogue_buy_tier",
    "walk_slot_books",
]
