"""Daily review of ingest last runs, on the existing clearance lanes.

Reads the last run of the catalogue walker, the two deepen slots, the live
FTSE ingest loop, and seated-market maintenance. Applies only the heals those
lanes already allow (corrupt FTSE health-log repair, one ingest micro-compile
when buy-tier coverage is stalled and no ingest task is open).

Memo spray, a new market sprint, the generic buy-tier pipeline (N280), thin
memos without new bodies, and off-buy-tier zero-filing memos (N138) are
recorded for a person to authorise. This module does not apply them and does
not open a second backlog.

A standing authorisation (``docs/data/ingest_review_authorisations.json``)
accepts further admitted body-lag rememos that already ran, when each name has
filing bodies and an allowed body-lag reason and each market stayed inside its
own cap (weekday 3, catch-up at most 5). A cross-market total of 3 or fewer
is within the cap and is not left for authorisation; a total above 3 is that
kind (the temporary cap of 10 was restored to 3 at the 2026-12-08 review,
N281). A mixed batch above that cap accepts only the names that qualify. The others stay for a
person. Accepted names are recorded as already rememoed and are not asked
again. A second standing authorisation (2026-12-12) accepts overlay-stale
admitted rememos (``overlay_stale_*``) on the same terms. The authorisation does
not run a new memo. Thin memos without filing
bodies, N138, a new sprint, N280, and the observe-only FTSE memo_recent gap
stay refused.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from value_investor.agent_model_policy import DEFAULT_POLICY_PATH, load_policy
from value_investor.data_library import DEFAULT_LIBRARY_ROOT
from value_investor.engineering_tasks import (
    COMMITTED_TASKS_PATH,
    compile_ingest_engineering_tasks_micro,
)
from value_investor.ingest_loop import (
    DEFAULT_HEALTH_LOG_PATH,
    has_open_ingest_engineering_tasks,
    ingest_health_stalled,
    load_health_log_payload,
)
from value_investor.library_admitted_rememo import (
    DEFAULT_SUMMARY_PATH as DEFAULT_ADMITTED_REMEMO_PATH,
)
from value_investor.library_ingest_cascade import head_market_id
from value_investor.library_ingest_dispatch import (
    list_library_ingest_maintenance_markets,
    list_library_ingest_parallel_sprint_markets,
)
from value_investor.library_ingest_escalation import (
    compile_library_ingest_engineering_tasks_micro,
    library_ingest_summary_path,
)
from value_investor.library_ingest_scheduler import load_rotation_cursor, seated_book_ids
from value_investor.library_maintenance_stagger import load_maintenance_slot_cursor
from value_investor.research.weekday_rememo import (
    DEFAULT_CATCHUP_REMEMO_CAP,
    DEFAULT_WEEKDAY_REMEMO_CAP,
)
from value_investor.research.weekday_rememo import (
    DEFAULT_SUMMARY_PATH as DEFAULT_WEEKDAY_REMEMO_PATH,
)
from value_investor.storage import read_json, write_json

SCHEMA_VERSION = 1
DEFAULT_STORE_PATH = Path("docs/data/ingest_post_run_review.json")

REVIEW_TITLE = "Ingest post-run review"
SAFE_HEAL_TITLE = "Ingest post-run review safe heal"
AUTHORISATION_TITLE = "Ingest review needs authorisation"
CHECKLIST_TASK_ID = "weekday-ingest-post-run-authorise"
DEFAULT_AUTHORISATIONS_PATH = Path("docs/data/ingest_review_authorisations.json")
AUTHORISATION_SCOPE = "further_body_lag_within_market_cap"
OVERLAY_STALE_SCOPE = "overlay_stale_within_market_cap"
AUTHORISATION_SCOPES = (AUTHORISATION_SCOPE, OVERLAY_STALE_SCOPE)
# Cross-market total for admitted body-lag rememo before a pass is left for
# authorisation. Per-market execution stays weekday 3 / catch-up at most 5.
ADMITTED_BODY_LAG_REMEMO_CAP = DEFAULT_WEEKDAY_REMEMO_CAP

STREAM_CATALOGUE = "catalogue_walker"
STREAM_SLOT_1 = "deepen_slot_1"
STREAM_SLOT_2 = "deepen_slot_2"
STREAM_FTSE = "ftse_ingest_loop"
STREAM_MAINTENANCE = "seated_maintenance"
STREAM_IDS = (
    STREAM_CATALOGUE,
    STREAM_SLOT_1,
    STREAM_SLOT_2,
    STREAM_FTSE,
    STREAM_MAINTENANCE,
)

KIND_REMEMO = "rememo_widening"
KIND_SPRINT = "new_market_sprint"
KIND_N280 = "generic_buy_tier_pipeline"
KIND_THIN = "thin_memo"
KIND_N138 = "n138_off_buy_tier"

HEAL_REPAIR = "repair_health_log"
HEAL_FTSE = "micro_compile_ftse"
HEAL_LIBRARY = "micro_compile_library"

DOES_NOT: tuple[str, ...] = (
    "widen rememo",
    "start a new market sprint",
    "build the generic buy-tier pipeline (N280)",
    "rememo thin memos that have no new filing bodies",
    "rememo off-buy-tier zero-filing names (N138)",
    "open a second clearance backlog",
    "re-run so-what, compile-cap drain, or idle backstop",
)

_N280_PIPELINES = frozenset({"generic_buy_tier", "buy_tier_pipeline", "n280"})
_KNOWN_EXTRA = frozenset({"ftse350", "ftse"})


def _now() -> datetime:
    return datetime.now(UTC)


def _read(path: Path | None) -> tuple[dict[str, Any] | None, str | None]:
    if path is None:
        return None, None
    file = Path(path)
    if not file.exists():
        return None, None
    try:
        payload = read_json(file)
    except (OSError, ValueError, TypeError) as exc:
        return None, str(exc)
    if not isinstance(payload, dict):
        return None, "not a JSON object"
    return payload, None


def health_log_is_corrupt(path: Path) -> bool:
    """True when the FTSE health log cannot be parsed as an entries object."""
    file = Path(path)
    if not file.exists():
        return False
    try:
        payload = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return True
    if not isinstance(payload, dict):
        return True
    entries = payload.get("entries")
    return entries is not None and not isinstance(entries, list)


def repair_corrupt_ftse_health_log(path: Path) -> str:
    """Same normalize the ops-monitor corrupt-log heal already uses."""
    file = Path(path)
    stamp = _now().strftime("%Y%m%dT%H%M%SZ")
    backup = file.with_name(f"{file.stem}.corrupt.{stamp}{file.suffix}")
    backup.write_bytes(file.read_bytes())
    payload = load_health_log_payload(file, backup_corrupt=False)
    write_json(
        file,
        {
            "entries": list(payload.get("entries") or []),
            "updated_at": _now().isoformat(),
        },
    )
    return f"normalized corrupt health log; backup at {backup.name}"


def _rememo_reason_allowed(reason: str) -> bool:
    text = str(reason or "").strip()
    if not text:
        return True
    if text in {"ingest_improved_bodies", "missing_verdict"}:
        return True
    if text.startswith("stale_") and (
        "_grade_zero_body_catchup_" in text or "_grade_body_lag_" in text
    ):
        return True
    return text.startswith("strong_grade_large_body_lag_")


def _rememo_cap(payload: dict[str, Any], *, stream: str | None = None) -> int:
    if stream == "admitted_rememo":
        return int(ADMITTED_BODY_LAG_REMEMO_CAP)
    if payload.get("catchup") or payload.get("elevated_cap") or payload.get("mode") == "catchup":
        return int(DEFAULT_CATCHUP_REMEMO_CAP)
    return int(DEFAULT_WEEKDAY_REMEMO_CAP)


def _as_list(value: Any) -> list[Any]:
    if isinstance(value, list):
        return list(value)
    if isinstance(value, str) and value.strip():
        return [value]
    return []


def _notice(kind: str, stream: str, detail: str) -> dict[str, str]:
    return {"kind": kind, "stream": stream, "detail": detail}


def _extend_unique(rows: list[dict[str, str]], extra: list[dict[str, str]]) -> None:
    seen = {(row["kind"], row["stream"], row["detail"]) for row in rows}
    for row in extra:
        key = (row["kind"], row["stream"], row["detail"])
        if key not in seen:
            seen.add(key)
            rows.append(row)


def _flag_notices(payload: dict[str, Any], stream: str) -> list[dict[str, str]]:
    found: list[dict[str, str]] = []
    if payload.get("thin_memo_counted_as_coverage") or payload.get("thin_memo_without_bodies"):
        found.append(
            _notice(
                KIND_THIN,
                stream,
                "thin memo flagged without a new filing body",
            )
        )
    health = payload.get("health_after")
    if isinstance(health, dict) and (
        health.get("thin_memo_counted_as_coverage") or health.get("thin_memo_without_bodies")
    ):
        found.append(
            _notice(KIND_THIN, stream, "health_after still counts a thin memo as coverage")
        )
    off = payload.get("off_buy_tier_zero_filing") or payload.get("n138")
    if off:
        found.append(
            _notice(
                KIND_N138,
                stream,
                f"off-buy-tier zero-filing names left parked (N138): {off}",
            )
        )
    pipeline = str(payload.get("pipeline") or "").strip().lower()
    if (
        payload.get("generic_buy_tier_pipeline")
        or payload.get("n280")
        or pipeline in _N280_PIPELINES
    ):
        found.append(
            _notice(
                KIND_N280,
                stream,
                "last run asked for a pipeline over every buy and strong_buy name",
            )
        )
    names = payload.get("names")
    targets = payload.get("targets")
    book = str(payload.get("book") or "")
    if book == "catalogue_buy_tier" and (
        (isinstance(names, list) and len(names) > 1)
        or (isinstance(targets, int) and not isinstance(targets, bool) and targets > 1)
    ):
        found.append(
            _notice(
                KIND_N280,
                stream,
                "catalogue buy-tier walk took more than one name in one pass",
            )
        )
    return found


def _admitted_within_cap_refusals(payload: dict[str, Any], stream: str) -> list[dict[str, str]]:
    """Refusals that stay in force on an admitted total within the cross-market cap.

    A total of 3 or fewer is not a widening. A market above weekday 3 /
    catch-up 5, and a rememo with no filing bodies, are still refused. N138
    and the FTSE memo_recent gap are refused on their own notices.
    """
    if stream != "admitted_rememo":
        return []
    markets = payload.get("markets")
    if not isinstance(markets, dict):
        return []
    found: list[dict[str, str]] = []
    ceiling = int(DEFAULT_CATCHUP_REMEMO_CAP)
    for market_id, row in markets.items():
        if not isinstance(row, dict):
            continue
        selected = row.get("selected") or []
        if not isinstance(selected, list) or not selected:
            continue
        try:
            cap = int(row.get("effective_cap"))
        except (TypeError, ValueError):
            found.append(_notice(KIND_REMEMO, stream, f"{market_id} has no effective cap"))
            continue
        if cap > ceiling:
            found.append(
                _notice(
                    KIND_REMEMO,
                    stream,
                    f"{market_id} effective cap {cap} is above the catch-up cap of {ceiling}",
                )
            )
        elif cap < 1 or len(selected) > cap:
            found.append(
                _notice(
                    KIND_REMEMO,
                    stream,
                    f"{market_id} selected {len(selected)}, above its effective cap of {cap}",
                )
            )
        grades = row.get("grades_after")
        if not isinstance(grades, dict):
            continue
        for ticker in selected:
            grade = grades.get(ticker)
            if isinstance(grade, dict) and not _bodies_positive(grade):
                found.append(
                    _notice(
                        KIND_THIN,
                        stream,
                        f"rememo of {market_id}:{ticker} with no filing bodies",
                    )
                )
    return found


def _rememo_notices(payload: dict[str, Any], stream: str) -> list[dict[str, str]]:
    found: list[dict[str, str]] = []
    _extend_unique(found, _admitted_within_cap_refusals(payload, stream))
    blocks = [payload]
    markets = payload.get("markets")
    if isinstance(markets, dict):
        blocks.extend(row for row in markets.values() if isinstance(row, dict))
    for block in blocks:
        cap_payload = block if block.get("catchup") or block.get("elevated_cap") else payload
        cap = _rememo_cap(cap_payload, stream=stream)
        rememoed = block.get("rememoed")
        if isinstance(rememoed, list) and len(rememoed) > cap:
            found.append(
                _notice(
                    KIND_REMEMO,
                    stream,
                    f"rememoed {len(rememoed)} names, above the cap of {cap}",
                )
            )
        for item in rememoed or []:
            if isinstance(item, dict):
                bodies = item.get("disk_bodies", item.get("bodies"))
                try:
                    empty = int(bodies or 0) <= 0
                except (TypeError, ValueError):
                    empty = False
                if empty:
                    name = item.get("ticker") or item
                    found.append(
                        _notice(
                            KIND_THIN,
                            stream,
                            f"rememo of {name} with no filing bodies",
                        )
                    )
        reasons = block.get("reasons") if isinstance(block.get("reasons"), dict) else {}
        for ticker, reason in reasons.items():
            if not _rememo_reason_allowed(str(reason or "")):
                found.append(
                    _notice(
                        KIND_REMEMO,
                        stream,
                        f"{ticker} reason {reason} is outside body-lag rememo",
                    )
                )
    return found


def _sprint_notices(
    payload: dict[str, Any],
    stream: str,
    known: set[str],
) -> list[dict[str, str]]:
    found: list[dict[str, str]] = []
    opened = payload.get("started_new_sprint") or payload.get("new_sprint")
    if opened:
        label = payload.get("open_market") or payload.get("new_market") or opened
        found.append(_notice(KIND_SPRINT, stream, f"last run recorded a new sprint ({label})"))
    extra: list[str] = []
    for key in ("visited_markets", "opened_markets", "unseated_markets"):
        extra.extend(str(item).strip() for item in _as_list(payload.get(key)) if str(item).strip())
    unknown = sorted({name for name in extra if name not in known})
    if unknown:
        found.append(
            _notice(
                KIND_SPRINT,
                stream,
                "markets outside the seated books and the market queue: " + ", ".join(unknown),
            )
        )
    return found


def _scan(payload: dict[str, Any] | None, stream: str, known: set[str]) -> list[dict[str, str]]:
    if not isinstance(payload, dict):
        return []
    found: list[dict[str, str]] = []
    _extend_unique(found, _flag_notices(payload, stream))
    _extend_unique(found, _rememo_notices(payload, stream))
    _extend_unique(found, _sprint_notices(payload, stream, known))
    for key in ("last", "runs", "handoffs"):
        value = payload.get(key)
        rows = value if isinstance(value, list) else [value]
        for row in rows:
            if isinstance(row, dict):
                _extend_unique(found, _flag_notices(row, stream))
                _extend_unique(found, _sprint_notices(row, stream, known))
    return found


def _known_markets(policy: dict[str, Any]) -> set[str]:
    known = set(seated_book_ids(policy))
    known.update(
        str(item).strip() for item in (policy.get("market_queue") or []) if str(item).strip()
    )
    known.update(_KNOWN_EXTRA)
    head = head_market_id(policy)
    if head:
        known.add(head)
    return {name for name in known if name}


def _summary_row(library_root: Path, market_id: str) -> tuple[dict[str, Any] | None, str | None]:
    return _read(library_ingest_summary_path(library_root, market_id))


def _stream_detail(market_id: str, payload: dict[str, Any] | None, error: str | None) -> str:
    if error:
        return f"{market_id} summary unreadable ({error})"
    if not payload:
        return f"{market_id} has no last run"
    when = payload.get("run_at") or "undated"
    improved = payload.get("improved")
    if improved is None:
        improved = payload.get("ingest_improved")
    count = len(improved) if isinstance(improved, list) else improved
    cutoff = bool(payload.get("runtime_cutoff"))
    stalled = bool(payload.get("stalled"))
    detail = f"{market_id} last run {when}, improved {count}, stalled {stalled}"
    if cutoff:
        detail += ", runtime cutoff left with the next slot"
    return detail


def _catalogue_state_path(library_root: Path) -> Path:
    from value_investor.catalogue_explorer import state_path

    return state_path(library_root)


def _maintenance_markets(
    library_root: Path,
    policy: dict[str, Any],
    policy_path: Path | None,
) -> list[str]:
    cursor = load_maintenance_slot_cursor(library_root)
    selected = [str(item).strip() for item in (cursor.get("selected") or []) if str(item).strip()]
    if selected:
        return selected
    try:
        return list_library_ingest_maintenance_markets(
            library_root=library_root,
            policy=policy,
            policy_path=policy_path or DEFAULT_POLICY_PATH,
        )
    except (OSError, ValueError, TypeError):
        return []


def _first_library_stall(
    rows: list[tuple[str, dict[str, Any] | None]],
) -> tuple[str, dict[str, Any]] | None:
    for market_id, payload in rows:
        if not isinstance(payload, dict) or not payload.get("stalled"):
            continue
        if payload.get("micro_compiled"):
            continue
        health = payload.get("health_after")
        return market_id, health if isinstance(health, dict) else {}
    return None


def _authorised_body_lag_reason(reason: str) -> bool:
    text = str(reason or "").strip()
    if not text:
        return False
    return _rememo_reason_allowed(text)


def _overlay_stale_reason(reason: str) -> bool:
    return str(reason or "").strip().startswith("overlay_stale_")


_SCOPE_REASON = {
    AUTHORISATION_SCOPE: _authorised_body_lag_reason,
    OVERLAY_STALE_SCOPE: _overlay_stale_reason,
}


def _bodies_positive(grade: dict[str, Any]) -> bool:
    raw = grade.get("bodies", grade.get("disk_bodies"))
    if isinstance(raw, str) and "/" in raw:
        left = raw.split("/", 1)[0].strip()
        return left.isdigit() and int(left) > 0
    try:
        return int(raw) > 0
    except (TypeError, ValueError):
        return False


def _split_market_ticker(name: str) -> tuple[str, str] | None:
    if ":" not in name:
        return None
    market, ticker = name.split(":", 1)
    market = market.strip()
    ticker = ticker.strip()
    if not market or not ticker or ":" in ticker:
        return None
    return market, ticker


def load_open_rememo_authorisations(path: Path | None = None) -> list[dict[str, Any]]:
    """Open admitted body-lag authorisations. Missing or unreadable means none."""
    payload, error = _read(Path(path) if path is not None else DEFAULT_AUTHORISATIONS_PATH)
    if error or not isinstance(payload, dict):
        return []
    rows = payload.get("authorisations")
    if not isinstance(rows, list):
        return []
    open_rows: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        if str(row.get("status") or "") != "open":
            continue
        if str(row.get("kind") or "") != KIND_REMEMO:
            continue
        if str(row.get("stream") or "") != "admitted_rememo":
            continue
        if str(row.get("scope") or "") not in AUTHORISATION_SCOPES:
            continue
        open_rows.append(row)
    return open_rows


def _market_within_cap(row: dict[str, Any]) -> bool:
    selected = row.get("selected")
    if not isinstance(selected, list) or not selected:
        return False
    try:
        cap = int(row.get("effective_cap"))
    except (TypeError, ValueError):
        return False
    return 1 <= cap <= int(DEFAULT_CATCHUP_REMEMO_CAP) and len(selected) <= cap


def _name_authorised(
    payload: dict[str, Any],
    name: str,
    blocked: set[str],
    reason_allowed: Callable[[str], bool] = _authorised_body_lag_reason,
) -> bool:
    """True when this one name is inside a standing authorisation's reasons."""
    parsed = _split_market_ticker(name)
    if parsed is None:
        return False
    market_id, ticker = parsed
    if ticker in blocked:
        return False
    markets = payload.get("markets")
    if not isinstance(markets, dict):
        return False
    row = markets.get(market_id)
    if not isinstance(row, dict) or ticker not in (row.get("selected") or []):
        # ``rememoed`` names the research home; the cap row is the selecting market.
        homes = [
            candidate
            for candidate in markets.values()
            if isinstance(candidate, dict) and ticker in (candidate.get("selected") or [])
        ]
        row = homes[0] if len(homes) == 1 else None
    if not isinstance(row, dict) or not _market_within_cap(row):
        return False
    grades = row.get("grades_after")
    if not isinstance(grades, dict):
        return False
    grade = grades.get(ticker)
    if not isinstance(grade, dict):
        return False
    if not reason_allowed(str(grade.get("reason") or "")):
        return False
    return _bodies_positive(grade)


def split_admitted_body_lag(
    payload: dict[str, Any] | None,
    reason_allowed: Callable[[str], bool] = _authorised_body_lag_reason,
) -> tuple[list[str], list[str]] | None:
    """Covered names and the names still left, or None when this is not that batch.

    The batch is an admitted rememo above the cross-market cap of 3.
    A name is covered when its reason is body-lag, filing bodies are present,
    and its market stayed inside its own cap (weekday 3, catch-up at most 5).
    A thin memo, a reason outside body-lag, a duplicate, or a market over its
    cap stays in the left list and does not pull the covered names back out.
    A total within the cap is not a widening.
    """
    if not isinstance(payload, dict):
        return None
    rememoed = payload.get("rememoed")
    if not isinstance(rememoed, list) or len(rememoed) <= _rememo_cap(
        payload, stream="admitted_rememo"
    ):
        return None
    names: list[str] = []
    seen: set[str] = set()
    for item in rememoed:
        if not isinstance(item, str):
            return None
        parsed = _split_market_ticker(item)
        if parsed is None:
            return None
        name = f"{parsed[0]}:{parsed[1]}"
        if name in seen:
            continue
        seen.add(name)
        names.append(name)
    blocked: set[str] = set()
    top_reasons = payload.get("reasons")
    if isinstance(top_reasons, dict):
        for ticker, reason in top_reasons.items():
            if not reason_allowed(str(reason or "")):
                blocked.add(str(ticker))
    covered = [name for name in names if _name_authorised(payload, name, blocked, reason_allowed)]
    left = [name for name in names if name not in set(covered)]
    return covered, left


def admitted_body_lag_batch(payload: dict[str, Any] | None) -> list[str] | None:
    """Names the standing authorisation covers, or None when none do.

    Admitted rememos above the cross-market cap of 3. Each covered name has an
    allowed body-lag reason and filing bodies, and its market stayed inside its
    own effective cap (at most the catch-up cap). Names that miss that bar are
    omitted here; they do not reject the names that meet it.
    """
    split = split_admitted_body_lag(payload)
    if split is None or not split[0]:
        return None
    return split[0]


def _count_widening_notice(notice: dict[str, str]) -> bool:
    detail = str(notice.get("detail") or "")
    return (
        notice.get("kind") == KIND_REMEMO
        and notice.get("stream") == "admitted_rememo"
        and detail.startswith("rememoed ")
        and "above the cap of" in detail
    )


def _admitted_names(payload: dict[str, Any] | None) -> list[str]:
    split = split_admitted_body_lag(payload)
    if split is None:
        return []
    names = set(split[0]) | set(split[1])
    ordered: list[str] = []
    for item in (payload or {}).get("rememoed") or []:
        parsed = _split_market_ticker(str(item))
        name = f"{parsed[0]}:{parsed[1]}" if parsed else ""
        if name in names and name not in ordered:
            ordered.append(name)
    return ordered


def accept_authorised_rememos(
    notices: list[dict[str, str]],
    admitted_payload: dict[str, Any] | None,
    authorisations: list[dict[str, Any]],
) -> tuple[list[dict[str, str]], list[dict[str, Any]]]:
    """Record the names the standing authorisations already cover.

    The memos already ran. Accepting them does not start another rememo.
    Each open authorisation covers the reasons of its own scope (body-lag, or
    overlay-stale since 2026-12-12). Names outside every one stay on the
    ask-again list.
    """
    if not authorisations:
        return list(notices), []
    by_scope: dict[str, dict[str, Any]] = {}
    for auth in authorisations:
        by_scope.setdefault(str(auth.get("scope") or ""), auth)
    covered_by: list[tuple[dict[str, Any], list[str]]] = []
    seen: set[str] = set()
    for scope in AUTHORISATION_SCOPES:
        split = split_admitted_body_lag(admitted_payload, _SCOPE_REASON[scope])
        if split is None:
            return list(notices), []
        auth = by_scope.get(scope)
        if auth is None:
            continue
        covered = [name for name in split[0] if name not in seen]
        if covered:
            seen.update(covered)
            covered_by.append((auth, covered))
    if not covered_by:
        return list(notices), []
    left = [name for name in _admitted_names(admitted_payload) if name not in seen]
    remaining: list[dict[str, str]] = []
    accepted: list[dict[str, Any]] = []
    consumed = False
    for notice in notices:
        if _count_widening_notice(notice) and not consumed:
            for auth, covered in covered_by:
                accepted.append(
                    {
                        "kind": notice["kind"],
                        "stream": notice["stream"],
                        "detail": notice["detail"],
                        "authorisation_id": str(auth.get("id") or ""),
                        "authorised_by": str(auth.get("authorised_by") or ""),
                        "names": list(covered),
                        "apply": "already_rememoed",
                    }
                )
            consumed = True
            if left:
                remaining.append(
                    _notice(
                        KIND_REMEMO,
                        "admitted_rememo",
                        "left unauthorised: " + ", ".join(left),
                    )
                )
            continue
        remaining.append(notice)
    return remaining, accepted


def review_ingest_last_runs(
    *,
    library_root: Path = DEFAULT_LIBRARY_ROOT,
    policy: dict[str, Any] | None = None,
    policy_path: Path | None = None,
    health_log_path: Path = DEFAULT_HEALTH_LOG_PATH,
    tasks_path: Path = COMMITTED_TASKS_PATH,
    weekday_rememo_path: Path | None = None,
    admitted_rememo_path: Path | None = None,
    authorisations_path: Path | None = None,
) -> dict[str, Any]:
    """Read last runs and decide heals versus authorisation. Writes nothing."""
    library_root = Path(library_root)
    policy_row = policy if policy is not None else load_policy(policy_path)
    known = _known_markets(policy_row)
    notices: list[dict[str, str]] = []
    streams: list[dict[str, Any]] = []

    catalogue, catalogue_error = _read(_catalogue_state_path(library_root))
    _extend_unique(notices, _scan(catalogue, STREAM_CATALOGUE, known))
    if catalogue_error:
        catalogue_detail = f"state unreadable ({catalogue_error}); left in place"
    elif not catalogue or not (catalogue.get("last") or catalogue.get("runs")):
        catalogue_detail = "no last screen yet"
    else:
        last = catalogue.get("last") if isinstance(catalogue.get("last"), dict) else {}
        catalogue_detail = (
            f"last {last.get('t212_ticker') or 'name'} outcome {last.get('outcome') or 'recorded'}"
        )
    streams.append(
        {
            "id": STREAM_CATALOGUE,
            "detail": catalogue_detail,
            "last_run_at": (catalogue or {}).get("updated_at"),
        }
    )

    slot_markets = {
        STREAM_SLOT_1: list_library_ingest_parallel_sprint_markets(
            policy=policy_row, parallel_stream=1
        ),
        STREAM_SLOT_2: list_library_ingest_parallel_sprint_markets(
            policy=policy_row, parallel_stream=2
        ),
    }
    library_rows: list[tuple[str, dict[str, Any] | None]] = []
    pinned_ids = {market for markets in slot_markets.values() for market in markets}
    rotation = load_rotation_cursor(library_root)
    last_completed = str(rotation.get("last_completed") or "").strip() or None
    rotation_at = rotation.get("updated_at")
    walk_rows: list[dict[str, str]] = []
    for market_id in seated_book_ids(policy_row):
        if not market_id or market_id in pinned_ids or market_id == head_market_id(policy_row):
            continue
        payload, error = _summary_row(library_root, market_id)
        library_rows.append((market_id, payload))
        _extend_unique(notices, _scan(payload, "deepen_slots", known))
        walk_rows.append(
            {"market_id": market_id, "detail": _stream_detail(market_id, payload, error)}
        )
    seated_walk = {
        "last_completed": last_completed,
        "updated_at": rotation_at,
        "books": [row["market_id"] for row in walk_rows],
        "details": walk_rows,
        "note": "Both deepen slots walk this seated rotation. Reviewed once.",
    }
    rotation_note = f"shared seated rotation last moved on from {last_completed or 'none'}" + (
        f" at {rotation_at}" if rotation_at else ""
    )
    for stream_id in (STREAM_SLOT_1, STREAM_SLOT_2):
        parts: list[str] = []
        for market_id in slot_markets[stream_id]:
            payload, error = _summary_row(library_root, market_id)
            library_rows.append((market_id, payload))
            _extend_unique(notices, _scan(payload, stream_id, known))
            parts.append(_stream_detail(market_id, payload, error))
        if parts:
            detail = "; ".join(parts) + f"; {rotation_note}"
        else:
            detail = f"no pinned market; {rotation_note}"
        streams.append(
            {
                "id": stream_id,
                "markets": list(slot_markets[stream_id]),
                "detail": detail,
            }
        )

    head = head_market_id(policy_row)
    head_payload, head_error = _summary_row(library_root, head) if head else (None, None)
    if head_payload is not None or head_error:
        library_rows.append((head, head_payload))
        _extend_unique(notices, _scan(head_payload, "deepen_head", known))
    head_claim = {
        "market_id": head,
        "detail": _stream_detail(head, head_payload, head_error),
        "note": "Both deepen slots claim this market first. Reviewed once.",
    }

    corrupt = health_log_is_corrupt(health_log_path)
    ftse_payload: dict[str, Any] | None = None
    if corrupt:
        ftse_detail = "health log is corrupt"
    else:
        log, log_error = _read(health_log_path)
        if log_error:
            ftse_detail = f"health log unreadable ({log_error})"
        elif not log:
            ftse_detail = "health log missing"
        else:
            entries = [row for row in (log.get("entries") or []) if isinstance(row, dict)]
            ftse_payload = entries[-1] if entries else None
            if ftse_payload is None:
                ftse_detail = "health log has no runs"
            else:
                ftse_detail = _stream_detail("ftse", ftse_payload, None)
                _extend_unique(notices, _scan(ftse_payload, STREAM_FTSE, known))
    streams.append({"id": STREAM_FTSE, "detail": ftse_detail})

    maintenance_markets = _maintenance_markets(library_root, policy_row, policy_path)
    maintenance_parts: list[str] = []
    for market_id in maintenance_markets:
        payload, error = _summary_row(library_root, market_id)
        library_rows.append((market_id, payload))
        _extend_unique(notices, _scan(payload, STREAM_MAINTENANCE, known))
        maintenance_parts.append(_stream_detail(market_id, payload, error))
    streams.append(
        {
            "id": STREAM_MAINTENANCE,
            "markets": maintenance_markets,
            "detail": "; ".join(maintenance_parts)
            if maintenance_parts
            else "no last maintenance slot",
        }
    )

    admitted_payload: dict[str, Any] | None = None
    for label, path in (
        ("weekday_rememo", weekday_rememo_path or DEFAULT_WEEKDAY_REMEMO_PATH),
        ("admitted_rememo", admitted_rememo_path or DEFAULT_ADMITTED_REMEMO_PATH),
    ):
        payload, _error = _read(Path(path))
        if label == "admitted_rememo":
            admitted_payload = payload
        _extend_unique(notices, _scan(payload, label, known))
    notices, authorised = accept_authorised_rememos(
        notices,
        admitted_payload,
        load_open_rememo_authorisations(authorisations_path),
    )

    open_ingest = has_open_ingest_engineering_tasks(tasks_path)
    ftse_stalled = False
    if not corrupt and Path(health_log_path).exists():
        try:
            ftse_stalled = bool(ingest_health_stalled(health_log_path))
        except (OSError, ValueError, TypeError):
            ftse_stalled = False
    pending: list[dict[str, Any]] = []
    if corrupt:
        pending.append(
            {
                "kind": HEAL_REPAIR,
                "detail": "FTSE ingest health log is corrupt; existing normalize applies",
            }
        )
    if ftse_stalled and not open_ingest:
        pending.append(
            {
                "kind": HEAL_FTSE,
                "detail": "FTSE buy-tier ingest is stalled; existing micro-compile applies one task",
            }
        )
    library_stall = (
        None
        if (open_ingest or any(row["kind"] == HEAL_FTSE for row in pending))
        else (_first_library_stall(library_rows))
    )
    if library_stall is not None:
        market_id, health_after = library_stall
        pending.append(
            {
                "kind": HEAL_LIBRARY,
                "market_id": market_id,
                "health_after": health_after,
                "detail": (
                    f"{market_id} deepen stalled; existing library micro-compile applies one task"
                ),
            }
        )

    lane_notes = [
        "Lane A keeps the next slot. A runtime cutoff is not a new task.",
        "Lane B micro-compile stays one ingest task. Sunday clearance and daily so-what are not re-run.",
        "Lane C narrative refresh stays on the idle email_only path.",
    ]
    if ftse_stalled and open_ingest:
        lane_notes.append("FTSE stall already has an open ingest task. No second task.")
    return {
        "schema_version": SCHEMA_VERSION,
        "evaluated_at": _now().isoformat(),
        "streams": streams,
        "head_claim": head_claim,
        "seated_walk": seated_walk,
        "pending_heals": pending,
        "authorisation": notices,
        "authorised": authorised,
        "lane_notes": lane_notes,
        "does_not": list(DOES_NOT),
    }


def review_finding_summary(report: dict[str, Any]) -> str:
    parts = [
        f"{row['id']}: {row['detail']}"
        for row in (report.get("streams") or [])
        if isinstance(row, dict)
    ]
    head = report.get("head_claim") or {}
    text = "Reviewed " + "; ".join(parts) + "."
    if head.get("market_id"):
        text += f" Shared head {head['market_id']}: {head.get('detail')}."
    walk = report.get("seated_walk") or {}
    books = walk.get("books") or []
    if books:
        text += (
            f" Seated walk {len(books)} books, last moved on from "
            f"{walk.get('last_completed') or 'none'}."
        )
    pending = report.get("pending_heals") or []
    if pending:
        text += " Safe heals pending: " + ", ".join(str(row.get("kind")) for row in pending) + "."
    else:
        text += " No safe heal pending."
    auth = report.get("authorisation") or []
    text += f" Authorisation items: {len(auth)}."
    authorised = [row for row in (report.get("authorised") or []) if isinstance(row, dict)]
    if authorised:
        names: list[str] = []
        for row in authorised:
            names.extend(str(item) for item in (row.get("names") or []))
        text += " Authorised already-rememoed admitted names: " + ", ".join(names) + "."
    text += " Does not " + "; ".join(DOES_NOT) + "."
    return text


def authorisation_summary(report: dict[str, Any]) -> str:
    rows = list(report.get("authorisation") or [])
    bits = [f"{row.get('kind')} on {row.get('stream')}: {row.get('detail')}" for row in rows]
    return (
        "Outside the safe lanes, left for authorisation. "
        + " ".join(bits)
        + f" Not applied. Checklist {CHECKLIST_TASK_ID}."
    )


def _public_report(report: dict[str, Any]) -> dict[str, Any]:
    pending = []
    for row in report.get("pending_heals") or []:
        if not isinstance(row, dict):
            continue
        pending.append({key: value for key, value in row.items() if key != "health_after"})
    payload = dict(report)
    payload["pending_heals"] = pending
    return payload


def write_review_store(report: dict[str, Any], path: Path = DEFAULT_STORE_PATH) -> Path:
    dest = Path(path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    write_json(dest, _public_report(report), compact=False)
    return dest


def findings_for_review(report: dict[str, Any]) -> list[dict[str, Any]]:
    """Ops finding dicts. Safe heals are auto_fixable. Authorisation is not."""
    rows = [
        {
            "severity": "info",
            "category": "ingest",
            "title": REVIEW_TITLE,
            "summary": review_finding_summary(report),
            "auto_fixable": False,
        }
    ]
    if report.get("pending_heals"):
        rows.append(
            {
                "severity": "info",
                "category": "ingest",
                "title": SAFE_HEAL_TITLE,
                "summary": "Existing lane can apply: "
                + "; ".join(
                    str(row.get("detail") or row.get("kind")) for row in report["pending_heals"]
                ),
                "auto_fixable": True,
            }
        )
    if report.get("authorisation"):
        rows.append(
            {
                "severity": "warn",
                "category": "ingest",
                "title": AUTHORISATION_TITLE,
                "summary": authorisation_summary(report),
                "auto_fixable": False,
            }
        )
    return rows


def apply_pending_safe_heals(
    *,
    library_root: Path = DEFAULT_LIBRARY_ROOT,
    policy: dict[str, Any] | None = None,
    policy_path: Path | None = None,
    health_log_path: Path = DEFAULT_HEALTH_LOG_PATH,
    tasks_path: Path = COMMITTED_TASKS_PATH,
    weekday_rememo_path: Path | None = None,
    admitted_rememo_path: Path | None = None,
    authorisations_path: Path | None = None,
    report: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Apply pending heals only. Unauthorised items stay on the report."""
    current = report or review_ingest_last_runs(
        library_root=library_root,
        policy=policy,
        policy_path=policy_path,
        health_log_path=health_log_path,
        tasks_path=tasks_path,
        weekday_rememo_path=weekday_rememo_path,
        admitted_rememo_path=admitted_rememo_path,
        authorisations_path=authorisations_path,
    )
    applied: list[dict[str, Any]] = []
    for row in current.get("pending_heals") or []:
        kind = str(row.get("kind") or "")
        if kind == HEAL_REPAIR and health_log_is_corrupt(health_log_path):
            detail = repair_corrupt_ftse_health_log(health_log_path)
            applied.append({"kind": kind, "detail": detail})
        elif kind == HEAL_FTSE and not has_open_ingest_engineering_tasks(tasks_path):
            compiled = compile_ingest_engineering_tasks_micro(
                tasks_path=tasks_path,
                committed_path=tasks_path,
            )
            applied.append(
                {
                    "kind": kind,
                    "detail": str(compiled.get("reason") or "micro-compile"),
                    "compiled_count": int(compiled.get("compiled_count") or 0),
                    "task_ids": list(compiled.get("task_ids") or []),
                }
            )
        elif kind == HEAL_LIBRARY and not has_open_ingest_engineering_tasks(tasks_path):
            compiled = compile_library_ingest_engineering_tasks_micro(
                market_id=str(row.get("market_id") or ""),
                health_after=dict(row.get("health_after") or {}),
                library_root=library_root,
                tasks_path=tasks_path,
                committed_path=tasks_path,
                max_tasks=1,
            )
            applied.append(
                {
                    "kind": kind,
                    "market_id": row.get("market_id"),
                    "detail": str(compiled.get("reason") or "library micro-compile"),
                    "compiled_count": int(compiled.get("compiled_count") or 0),
                    "task_ids": list(compiled.get("task_ids") or []),
                }
            )
        else:
            applied.append(
                {
                    "kind": kind,
                    "detail": "already covered by an open ingest task or a repaired log",
                    "compiled_count": 0,
                }
            )
    cleared = not health_log_is_corrupt(health_log_path) and (
        not any(
            row.get("kind") in {HEAL_FTSE, HEAL_LIBRARY}
            for row in current.get("pending_heals") or []
        )
        or has_open_ingest_engineering_tasks(tasks_path)
        or any(int(row.get("compiled_count") or 0) > 0 for row in applied)
    )
    if any(row.get("kind") == HEAL_REPAIR for row in current.get("pending_heals") or []):
        cleared = cleared and not health_log_is_corrupt(health_log_path)
    detail = (
        "; ".join(f"{row.get('kind')}: {row.get('detail')}" for row in applied)
        or "nothing left to apply"
    )
    return {
        "applied": applied,
        "authorisation": list(current.get("authorisation") or []),
        "authorised": list(current.get("authorised") or []),
        "does_not": list(DOES_NOT),
        "cleared": bool(cleared) and bool(applied),
        "detail": detail,
    }


__all__ = [
    "AUTHORISATION_SCOPE",
    "ADMITTED_BODY_LAG_REMEMO_CAP",
    "AUTHORISATION_TITLE",
    "CHECKLIST_TASK_ID",
    "DEFAULT_AUTHORISATIONS_PATH",
    "DEFAULT_STORE_PATH",
    "DOES_NOT",
    "REVIEW_TITLE",
    "SAFE_HEAL_TITLE",
    "STREAM_IDS",
    "accept_authorised_rememos",
    "admitted_body_lag_batch",
    "split_admitted_body_lag",
    "apply_pending_safe_heals",
    "findings_for_review",
    "health_log_is_corrupt",
    "load_open_rememo_authorisations",
    "repair_corrupt_ftse_health_log",
    "review_finding_summary",
    "review_ingest_last_runs",
    "write_review_store",
]
