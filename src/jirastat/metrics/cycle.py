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

INCLUDED = "cycle_time IS NOT NULL"


def run(store: Store, flt: Compiled, window: Window, group_by: str | None, clock: Clock) -> Result:
    """Cycle and lead time percentiles, mean wait and active time, median flow efficiency."""
    now = clock()
    window = last_days(window, now)
    selection = select(
        flt,
        now,
        window=window,
        group_by=group_by,
        date_field=window.by,
        where="resolved IS NOT NULL",
    )
    rows = selection.rows(
        store,
        f"""
        SELECT
            {group_column(group_by)}
            count(*) AS count,
            quantile_cont(cycle_time, 0.5) AS cycle_p50,
            quantile_cont(cycle_time, 0.85) AS cycle_p85,
            quantile_cont(cycle_time, 0.95) AS cycle_p95,
            quantile_cont(lead_time, 0.5) AS lead_p50,
            quantile_cont(lead_time, 0.85) AS lead_p85,
            quantile_cont(lead_time, 0.95) AS lead_p95,
            avg(wait_time) AS wait_mean,
            avg(active_time) AS active_mean,
            quantile_cont(flow_efficiency, 0.5) AS flow_efficiency_p50
        FROM selected
        WHERE {INCLUDED}
        GROUP BY group_key
        ORDER BY group_key
        """,
    )
    excluded = count_issues(store, selection, f"NOT ({INCLUDED})")
    meta = base_meta(flt, window, window.by, group_by)
    meta["counts"]["issues"] = count_issues(store, selection, INCLUDED)
    meta["excluded_from_cycle"] = excluded
    if excluded:
        issues = "1 resolved issue" if excluded == 1 else f"{excluded} resolved issues"
        meta["notes"].append(f"{issues} left out of cycle time: never entered an active stage")
    meta["notes"] += multi_group_notes(store, selection, group_by, INCLUDED)
    return Result(rows, meta)
