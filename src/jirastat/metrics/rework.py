from jirastat.clock import Clock
from jirastat.filters.compile import Compiled
from jirastat.filters.options import Window
from jirastat.metrics import (
    Result,
    base_meta,
    count_issues,
    group_column,
    last_days,
    multi_group_notes,
    select,
)
from jirastat.store import Store


def run(store: Store, flt: Compiled, window: Window, group_by: str | None, clock: Clock) -> Result:
    """Share of issues with a reopen or back-transition, and the reworked issues ranked."""
    now = clock()
    window = last_days(window, now)
    selection = select(flt, now, window=window, group_by=group_by, date_field=window.by)
    rows = selection.rows(
        store,
        f"""
        SELECT
            {group_column(group_by)}
            key, summary, "type", status, reopens, back_transitions,
            reopens + back_transitions AS rework
        FROM selected
        WHERE reopens + back_transitions > 0
        ORDER BY group_key, rework DESC, key
        """,
    )
    meta = base_meta(flt, window, window.by, group_by)
    meta["counts"]["issues"] = count_issues(store, selection)
    meta["summary"] = selection.rows(
        store,
        f"""
        SELECT
            {group_column(group_by)}
            count(*) AS issues,
            count(*) FILTER (WHERE reopens + back_transitions > 0) AS reworked,
            reworked / issues AS share,
            sum(reopens)::INTEGER AS reopens,
            sum(back_transitions)::INTEGER AS back_transitions
        FROM selected
        GROUP BY group_key
        ORDER BY group_key
        """,
    )
    meta["notes"] += multi_group_notes(store, selection, group_by)
    return Result(rows, meta)
