"""Three-way JSON merge for agent push merge-main conflict resolution."""

from __future__ import annotations

from typing import Any

from value_investor.pr_fix_occasions import summarize_common_failure_reasons

MISSING: Any = object()


class JsonMergeConflictError(ValueError):
    """Both sides changed the same field away from the merge base."""


def three_way_merge_value(base: Any, ours: Any, theirs: Any) -> Any:
    """Pick branch value only when the branch changed it from base; else main's."""
    if ours == theirs:
        return ours
    if ours == base:
        return theirs
    if theirs == base:
        return ours
    raise JsonMergeConflictError(
        f"both sides changed the same field from {base!r} to {ours!r} and {theirs!r}"
    )


def _three_way_key(base: Any, ours: Any, theirs: Any) -> Any:
    if ours is MISSING and theirs is MISSING:
        return MISSING
    if ours is MISSING:
        if base is MISSING:
            return theirs
        if theirs == base:
            return MISSING
        raise JsonMergeConflictError("main changed field while branch removed it")
    if theirs is MISSING:
        if base is MISSING:
            return ours
        if ours == base:
            return MISSING
        raise JsonMergeConflictError("branch changed field while main removed it")
    base_eff = base if base is not MISSING else None
    return three_way_merge_value(base_eff, ours, theirs)


def three_way_merge_top_level(
    base: dict[str, Any],
    ours: dict[str, Any],
    theirs: dict[str, Any],
    *,
    skip_keys: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    all_keys = set(base) | set(ours) | set(theirs)
    out: dict[str, Any] = {}
    for key in all_keys:
        if key in skip_keys:
            continue
        merged = _three_way_key(
            base.get(key, MISSING),
            ours.get(key, MISSING),
            theirs.get(key, MISSING),
        )
        if merged is not MISSING:
            out[key] = merged
    return out


def _index_rows(rows: Any, id_key: str) -> dict[str, dict[str, Any]]:
    indexed: dict[str, dict[str, Any]] = {}
    if not isinstance(rows, list):
        return indexed
    for row in rows:
        if isinstance(row, dict) and row.get(id_key):
            indexed[str(row[id_key])] = dict(row)
    return indexed


def _row_list_order(
    theirs_rows: list[dict[str, Any]],
    ours_rows: list[dict[str, Any]],
    merged_by_id: dict[str, dict[str, Any]],
    *,
    id_key: str,
) -> list[dict[str, Any]]:
    order: list[str] = []
    seen: set[str] = set()
    for row in theirs_rows:
        rid = str(row.get(id_key) or "")
        if rid and rid in merged_by_id and rid not in seen:
            order.append(rid)
            seen.add(rid)
    for row in ours_rows:
        rid = str(row.get(id_key) or "")
        if rid and rid in merged_by_id and rid not in seen:
            order.append(rid)
            seen.add(rid)
    for rid in merged_by_id:
        if rid not in seen:
            order.append(rid)
    return [merged_by_id[rid] for rid in order]


def merge_row_dicts(
    base_row: dict[str, Any] | None,
    ours_row: dict[str, Any] | None,
    theirs_row: dict[str, Any] | None,
    *,
    skip_keys: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    if base_row is None and ours_row is None:
        if theirs_row is None:
            raise JsonMergeConflictError("no row on either side")
        return dict(theirs_row)
    if base_row is None and theirs_row is None:
        if ours_row is None:
            raise JsonMergeConflictError("no row on either side")
        return dict(ours_row)
    if base_row is None:
        if ours_row == theirs_row:
            return dict(ours_row or {})
        raise JsonMergeConflictError("both sides added different rows for the same id")
    if ours_row is None and theirs_row is None:
        raise JsonMergeConflictError("both sides deleted the same row")
    if ours_row is None:
        if theirs_row == base_row:
            raise JsonMergeConflictError("branch deleted row that main did not change")
        raise JsonMergeConflictError("branch deleted row while main modified it")
    if theirs_row is None:
        if ours_row == base_row:
            raise JsonMergeConflictError("main deleted row that branch did not change")
        raise JsonMergeConflictError("main deleted row while branch modified it")

    all_keys = set(base_row) | set(ours_row) | set(theirs_row)
    out: dict[str, Any] = {}
    for key in all_keys:
        if key in skip_keys:
            continue
        merged = _three_way_key(
            base_row.get(key, MISSING),
            ours_row.get(key, MISSING),
            theirs_row.get(key, MISSING),
        )
        if merged is not MISSING:
            out[key] = merged
    return out


def merge_row_lists(
    base_list: Any,
    ours_list: Any,
    theirs_list: Any,
    *,
    id_key: str = "id",
    nested_skip: frozenset[str] = frozenset(),
) -> list[dict[str, Any]]:
    base = _index_rows(base_list, id_key)
    ours = _index_rows(ours_list, id_key)
    theirs = _index_rows(theirs_list, id_key)
    all_ids = set(base) | set(ours) | set(theirs)
    merged_by_id: dict[str, dict[str, Any]] = {}
    for rid in all_ids:
        merged_by_id[rid] = merge_row_dicts(
            base.get(rid),
            ours.get(rid),
            theirs.get(rid),
            skip_keys=nested_skip,
        )
    ours_rows = list(ours.values())
    theirs_rows = list(theirs.values())
    return _row_list_order(theirs_rows, ours_rows, merged_by_id, id_key=id_key)


def merge_engineering_tasks(
    base: dict[str, Any],
    ours: dict[str, Any],
    theirs: dict[str, Any],
) -> dict[str, Any]:
    out = three_way_merge_top_level(base, ours, theirs, skip_keys=frozenset({"tasks"}))
    out["tasks"] = merge_row_lists(
        base.get("tasks"),
        ours.get("tasks"),
        theirs.get("tasks"),
    )
    return out


def merge_pr_fix_occasions(
    base: dict[str, Any],
    ours: dict[str, Any],
    theirs: dict[str, Any],
) -> dict[str, Any]:
    out = three_way_merge_top_level(
        base,
        ours,
        theirs,
        skip_keys=frozenset({"occasions", "occasion_count", "common_issues"}),
    )
    occasions = merge_row_lists(
        base.get("occasions"),
        ours.get("occasions"),
        theirs.get("occasions"),
    )
    summary = summarize_common_failure_reasons(occasions)
    out["occasions"] = occasions
    out["occasion_count"] = len(occasions)
    out["common_issues"] = {
        "by_reason": summary["by_reason"],
        "by_kind": summary["by_kind"],
        "by_source": summary["by_source"],
    }
    return out


def merge_ops_status(
    base: dict[str, Any],
    ours: dict[str, Any],
    theirs: dict[str, Any],
) -> dict[str, Any]:
    out = three_way_merge_top_level(base, ours, theirs, skip_keys=frozenset({"findings"}))
    out["findings"] = merge_row_lists(
        base.get("findings"),
        ours.get("findings"),
        theirs.get("findings"),
        id_key="title",
    )
    return out


def merge_human_tasks_checklist(
    base: dict[str, Any],
    ours: dict[str, Any],
    theirs: dict[str, Any],
) -> dict[str, Any]:
    out = three_way_merge_top_level(base, ours, theirs, skip_keys=frozenset({"sections"}))

    base_sections = _index_rows(base.get("sections"), "id")
    ours_sections = _index_rows(ours.get("sections"), "id")
    theirs_sections = _index_rows(theirs.get("sections"), "id")
    all_section_ids = set(base_sections) | set(ours_sections) | set(theirs_sections)
    merged_sections: dict[str, dict[str, Any]] = {}
    for sid in all_section_ids:
        base_sec = base_sections.get(sid)
        ours_sec = ours_sections.get(sid)
        theirs_sec = theirs_sections.get(sid)
        section = merge_row_dicts(
            base_sec,
            ours_sec,
            theirs_sec,
            skip_keys=frozenset({"tasks"}),
        )
        base_tasks = (base_sec or {}).get("tasks")
        ours_tasks = (ours_sec or {}).get("tasks")
        theirs_tasks = (theirs_sec or {}).get("tasks")
        section["tasks"] = merge_row_lists(base_tasks, ours_tasks, theirs_tasks)
        merged_sections[sid] = section

    ours_secs = list(ours_sections.values())
    theirs_secs = list(theirs_sections.values())
    out["sections"] = _row_list_order(theirs_secs, ours_secs, merged_sections, id_key="id")
    return out
