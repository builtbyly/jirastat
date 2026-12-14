from jirastat.clock import Clock
from jirastat.filters.compile import Compiled
from jirastat.filters.options import Window
from jirastat.metrics import (
    Result,
    base_meta,
    count_issues,
    group_column,
    multi_group_notes,
    select,
)
from jirastat.store import Store

COLUMNS = (
    "key",
    "summary",
    "type",
    "status",
    "stage",
    "created",
    "resolved",
    "cycle_time",
    "lead_time",
    "wait_time",
    "active_time",
    "flow_efficiency",
    "age",
    "reopens",
    "back_transitions",
)


def run(store: Store, flt: Compiled, window: Window, group_by: str | None, clock: Clock) -> Result:
    """The issues behind any number, with every derived field."""
    by = window.by or "resolved"
    bounded = window.since is not None or window.until is not None
    effective = Window(window.since, window.until, by, window.through) if bounded else None
    selection = select(flt, clock(), window=effective, group_by=group_by, date_field=by)
    columns = ", ".join(f'"{c}"' for c in COLUMNS)
    rows = selection.rows(
        store,
        f"SELECT {group_column(group_by)}{columns} FROM selected ORDER BY group_key, created, key",
    )
    meta = base_meta(flt, effective, by, group_by)
    meta["counts"]["issues"] = count_issues(store, selection)
    meta["notes"] += multi_group_notes(store, selection, group_by)
    return Result(rows, meta)
