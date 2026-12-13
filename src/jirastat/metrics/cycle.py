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
STATISTICS = (
    ("cycle", "cycle_time", "days"),
    ("lead", "lead_time", "days"),
    ("wait", "wait_time", "days"),
    ("active", "active_time", "days"),
    ("flow_efficiency", "flow_efficiency * 100", "%"),
)


def run(store: Store, flt: Compiled, window: Window, group_by: str | None, clock: Clock) -> Result:
    """n, mean, p50, p85 and p95 of cycle, lead, wait and active time and flow efficiency,
    one row per statistic, over the resolved issues that entered an active stage."""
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
    samples = " UNION ALL ".join(
        f"SELECT group_key, {rank} AS rank, '{metric}' AS metric, {value} AS value, "
        f"'{unit}' AS unit FROM selected WHERE {INCLUDED}"
        for rank, (metric, value, unit) in enumerate(STATISTICS)
    )
    rows = selection.rows(
        store,
        f"""
        , samples AS ({samples})
        SELECT
            {group_column(group_by)}
            metric,
            count(value) AS n,
            avg(value) AS mean,
            quantile_cont(value, 0.5) AS p50,
            quantile_cont(value, 0.85) AS p85,
            quantile_cont(value, 0.95) AS p95,
            unit
        FROM samples
        GROUP BY group_key, rank, metric, unit
        ORDER BY group_key, rank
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
