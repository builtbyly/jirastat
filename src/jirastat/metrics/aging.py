from datetime import datetime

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
    """Open issues in an active stage by age, marked against the p50/p85 cycle time of the
    issues resolved in the last 90 days that match the same filters."""
    now = clock()
    by = window.by or "created"
    selection = select(
        flt, now, window=None, group_by=group_by, date_field=by, where="age IS NOT NULL"
    )
    rows = selection.rows(
        store,
        f'SELECT {group_column(group_by)}key, summary, "type", status, age '
        "FROM selected ORDER BY group_key, age DESC, key",
    )
    reference = _reference(store, flt, now)
    for row in rows:
        row["marker"] = _marker(row["age"], reference)

    meta = base_meta(flt, None, by, group_by)
    meta["counts"]["issues"] = count_issues(store, selection)
    meta["reference"] = reference
    if reference["samples"]:
        meta["notes"].append(reference_note(reference))
    else:
        meta["notes"].append(
            "no issues resolved in the last 90 days match the filters, so nothing is marked"
        )
    if window.since is not None or window.until is not None:
        meta["notes"].append("aging has no window; --since and --until are ignored")
    meta["notes"] += multi_group_notes(store, selection, group_by)
    return Result(rows, meta)


def _reference(store: Store, flt: Compiled, now: datetime) -> dict:
    window = last_days(Window(), now)
    selection = select(
        flt,
        now,
        window=window,
        group_by=None,
        date_field="resolved",
        where="cycle_time IS NOT NULL",
    )
    stats = selection.rows(
        store,
        "SELECT quantile_cont(cycle_time, 0.5) AS p50, quantile_cont(cycle_time, 0.85) AS p85, "
        "count(*) AS samples FROM selected",
    )[0]
    return {**stats, "since": window.since, "until": window.until}


def _marker(age: float, reference: dict) -> str:
    if reference["p85"] is not None and age > reference["p85"]:
        return "> p85"
    if reference["p50"] is not None and age > reference["p50"]:
        return "> p50"
    return ""


def reference_note(reference: dict) -> str:
    return (
        f"reference: cycle p50 {reference['p50']:.1f}, p85 {reference['p85']:.1f} days "
        f"({reference['samples']} resolved, last 90 days)"
    )
