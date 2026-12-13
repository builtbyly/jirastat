import statistics
from itertools import groupby

from jirastat.clock import Clock
from jirastat.filters.compile import Compiled
from jirastat.filters.options import Window
from jirastat.metrics import (
    Result,
    base_meta,
    count_issues,
    last_days,
    multi_group_notes,
    select,
)
from jirastat.store import Store

BUCKETS = {
    "week": ("%G-W%V", "INTERVAL 7 DAY"),
    "month": ("%Y-%m", "INTERVAL 1 MONTH"),
}


def run(store: Store, flt: Compiled, window: Window, group_by: str | None, clock: Clock) -> Result:
    """Resolved issues per ISO week (or month), empty buckets included, with variation stats.
    Grouping by week or month picks the bucket; any other grouping adds one series per group."""
    now = clock()
    window = last_days(window, now)
    bucket = group_by if group_by in BUCKETS else "week"
    series = None if group_by in BUCKETS else group_by
    fmt, step = BUCKETS[bucket]
    selection = select(
        flt, now, window=window, group_by=series, date_field=window.by, where="resolved IS NOT NULL"
    )
    query, (since, until) = selection.extend(window.since, window.until)
    series_rows = (
        "SELECT DISTINCT group_key FROM selected" if series else "SELECT NULL AS group_key"
    )
    series_column = f's.group_key AS "{series}", ' if series else ""
    rows = query.rows(
        store,
        f"""
        , buckets AS (
            SELECT b AS bucket_start, strftime(b, '{fmt}') AS bucket
            FROM range(date_trunc('{bucket}', {since}), {until}, {step}) t(b)
        ),
        series AS ({series_rows}),
        counts AS (
            SELECT group_key, strftime({window.by}, '{fmt}') AS bucket, count(*) AS n
            FROM selected
            GROUP BY ALL
        )
        SELECT {series_column}b.bucket AS "{bucket}", coalesce(c.n, 0) AS issues
        FROM series s
        CROSS JOIN buckets b
        LEFT JOIN counts c ON c.group_key IS NOT DISTINCT FROM s.group_key AND c.bucket = b.bucket
        ORDER BY s.group_key, b.bucket_start
        """,
    )
    meta = base_meta(flt, window, window.by, group_by)
    meta["bucket"] = bucket
    meta["counts"]["issues"] = count_issues(store, selection)
    meta["summary"] = [
        _variation(series, key, bucket, [r["issues"] for r in group])
        for key, group in groupby(rows, key=lambda r: r.get(series))
    ]
    meta["notes"] += multi_group_notes(store, selection, series)
    return Result(rows, meta)


def _variation(series: str | None, key: str | None, bucket: str, counts: list[int]) -> dict:
    mean = statistics.fmean(counts) if counts else 0.0
    stdev = statistics.stdev(counts) if len(counts) > 1 else None
    stats = {
        f"{bucket}s": len(counts),
        "total": sum(counts),
        "mean": mean,
        "stdev": stdev,
        "min": min(counts, default=0),
        "max": max(counts, default=0),
        "cv": stdev / mean if stdev is not None and mean else None,
    }
    return {series: key, **stats} if series else stats
