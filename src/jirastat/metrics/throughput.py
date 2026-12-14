import statistics
from dataclasses import replace
from datetime import datetime, timedelta
from itertools import groupby

from jirastat.clock import Clock
from jirastat.filters.compile import Compiled
from jirastat.filters.options import Window
from jirastat.metrics import (
    Result,
    Selection,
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
    bucket = group_by if group_by in BUCKETS else "week"
    asked = last_days(window, now)
    window = _whole_buckets(asked, bucket)
    series = None if group_by in BUCKETS else group_by
    selection = select(
        flt, now, window=window, group_by=series, date_field=window.by, where="resolved IS NOT NULL"
    )
    events = f"SELECT group_key, {window.by} AS moment, 1 AS n FROM selected"
    rows = per_bucket(store, selection, window, bucket, series, events)
    meta = base_meta(flt, window, window.by, group_by)
    meta["bucket"] = bucket
    meta["counts"]["issues"] = count_issues(store, selection)
    meta["summary"] = [
        _variation(series, key, bucket, [r["issues"] for r in group])
        for key, group in groupby(rows, key=lambda r: r.get(series))
    ]
    if window.until <= window.since:
        meta["notes"].append(f"no whole {bucket} in the window; widen --since")
    elif (window.since, window.until) != (asked.since, asked.until):
        meta["notes"].append(f"partial {bucket}s at either end left out")
    meta["notes"] += multi_group_notes(store, selection, series)
    return Result(rows, meta)


def per_bucket(
    store: Store,
    selection: Selection,
    window: Window,
    bucket: str,
    series: str | None,
    events: str,
) -> list[dict]:
    """One row per series and bucket of the window, empty buckets included. `events` is a
    query over `selected` with the columns group_key, moment and n; a row's `issues` sums
    the n of the events whose moment falls in its bucket."""
    fmt, step = BUCKETS[bucket]
    query, (since, until) = selection.extend(window.since, window.until)
    series_rows = (
        "SELECT DISTINCT group_key FROM selected" if series else "SELECT NULL AS group_key"
    )
    series_column = f's.group_key AS "{series}", ' if series else ""
    return query.rows(
        store,
        f"""
        , buckets AS (
            SELECT b AS bucket_start, strftime(b, '{fmt}') AS bucket
            FROM range(date_trunc('{bucket}', {since}), {until}, {step}) t(b)
        ),
        series AS ({series_rows}),
        events AS ({events}),
        counts AS (
            SELECT group_key, strftime(moment, '{fmt}') AS bucket, sum(n) AS n
            FROM events
            GROUP BY ALL
        )
        SELECT {series_column}b.bucket AS "{bucket}", coalesce(c.n, 0) AS issues
        FROM series s
        CROSS JOIN buckets b
        LEFT JOIN counts c ON c.group_key IS NOT DISTINCT FROM s.group_key AND c.bucket = b.bucket
        ORDER BY s.group_key, b.bucket_start
        """,
    )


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


def _whole_buckets(window: Window, bucket: str) -> Window:
    """The window cut to the whole weeks or months inside it: a partial bucket at either
    end would read as a slow week or month."""
    assert window.since is not None and window.until is not None
    since = _bucket_start(window.since, bucket)
    if since < window.since:
        since = _next_bucket(since, bucket)
    until = max(_bucket_start(window.until, bucket), since)
    return replace(window, since=since, until=until, through=until - timedelta(days=1))


def _bucket_start(moment: datetime, bucket: str) -> datetime:
    day = moment.replace(hour=0, minute=0, second=0, microsecond=0)
    if bucket == "month":
        return day.replace(day=1)
    return day - timedelta(days=day.weekday())


def _next_bucket(start: datetime, bucket: str) -> datetime:
    if bucket == "month":
        return (start + timedelta(days=32)).replace(day=1)
    return start + timedelta(weeks=1)
