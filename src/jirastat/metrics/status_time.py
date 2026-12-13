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
    """Days per status: issues that visited it, median and p85 days per issue, share of time.
    Intervals end at the issue's resolved time, or now for open issues."""
    now = clock()
    window = last_days(window, now)
    selection = select(flt, now, window=window, group_by=group_by, date_field=window.by)
    query, (now_param,) = selection.extend(now)
    clip = f"least(coalesce(i.ended, {now_param}), coalesce(s.resolved, {now_param}))"
    rows = query.rows(
        store,
        f"""
        , per_issue AS (
            SELECT
                s.group_key,
                s.issue_id,
                i.status,
                any_value(i.stage) AS stage,
                sum(date_diff('microsecond', i.started, {clip})) / 86400000000.0 AS days
            FROM selected s
            JOIN status_intervals i USING (issue_id)
            WHERE i.started < {clip}
            GROUP BY s.group_key, s.issue_id, i.status
        )
        SELECT
            {group_column(group_by)}
            status,
            any_value(stage) AS stage,
            count(*) AS issues,
            quantile_cont(days, 0.5) AS median_days,
            quantile_cont(days, 0.85) AS p85_days,
            sum(days) AS total_days,
            sum(days) / sum(sum(days)) OVER (PARTITION BY group_key) AS share
        FROM per_issue
        GROUP BY group_key, status
        ORDER BY group_key, total_days DESC, status
        """,
    )
    meta = base_meta(flt, window, window.by, group_by)
    meta["counts"]["issues"] = count_issues(store, selection)
    meta["notes"] += multi_group_notes(store, selection, group_by)
    return Result(rows, meta)
