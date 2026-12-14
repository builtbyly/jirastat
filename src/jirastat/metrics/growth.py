"""Scope growth: per epic, the issues it held when work on it started, how many joined and
left since, and how many it holds now. Counts are events over epic_memberships, so
at_start + added - removed = now."""

from collections.abc import Sequence
from datetime import timedelta

from jirastat import JirastatError
from jirastat.clock import Clock
from jirastat.filters.compile import Compiled
from jirastat.filters.options import Window
from jirastat.metrics import Result, base_meta, select
from jirastat.store import Store


class GrowthError(JirastatError):
    pass


def run(
    store: Store, flt: Compiled, window: Window, clock: Clock, epics: Sequence[str] = ()
) -> Result:
    """Each epic counted from --since, else from its work start: the first moment one of
    the filtered issues was active while in it. The count ends at --until, else now."""
    now = clock()
    end = window.until or now
    last_day = window.through or window.until
    if window.since is not None and window.since >= end:
        until = f"--until {last_day:%Y-%m-%d}" if last_day else "now"
        raise GrowthError(f"--since {window.since:%Y-%m-%d} must come before {until}")
    selection = select(flt, now, window=None, group_by=None, date_field="resolved")
    selection, (since_p, end_p, epics_p) = selection.extend(
        window.since, end, [e.lower() for e in epics]
    )
    fetched = selection.rows(
        store,
        f"""
        , stays AS (
            SELECT
                m.*,
                s.resolved,
                CASE WHEN s.first_active_at IS NOT NULL
                    THEN greatest(s.first_active_at, m.joined) END AS active_in,
                coalesce(m.left_at, 'infinity'::TIMESTAMPTZ) AS until_left
            FROM epic_memberships m
            JOIN selected s USING (issue_id)
            WHERE len({epics_p}::VARCHAR[]) = 0
                OR list_contains({epics_p}::VARCHAR[], lower(m.epic))
        ),
        starts AS (
            SELECT
                epic,
                min(active_in) FILTER (WHERE active_in < until_left AND active_in < {end_p})
                    AS started
            FROM stays
            GROUP BY epic
        ),
        spans AS (
            SELECT
                stays.*,
                starts.started,
                coalesce({since_p}::TIMESTAMPTZ, starts.started) AS start,
                joined < {end_p} AND until_left >= {end_p} AS member_at_end
            FROM stays
            JOIN starts USING (epic)
        )
        SELECT
            epic,
            started,
            start,
            count(*) FILTER (WHERE joined <= start AND until_left > start) AS at_start,
            count(*) FILTER (WHERE joined > start AND joined < {end_p}) AS added,
            count(*) FILTER (WHERE left_at > start AND left_at < {end_p}) AS removed,
            count(*) FILTER (WHERE member_at_end) AS "now",
            count(*) FILTER (WHERE member_at_end AND resolved < {end_p}) AS done,
            list(DISTINCT issue_id) FILTER (WHERE joined < {end_p} AND until_left > start)
                AS issue_ids
        FROM spans
        GROUP BY epic, started, start
        ORDER BY started NULLS LAST, epic
        """,
    )

    rows, counted, not_started = [], set(), 0
    for row in fetched:
        start, issue_ids = row.pop("start"), row.pop("issue_ids")
        if start is None:
            not_started += 1
            continue
        if not issue_ids:  # no stay in the span
            continue
        net = row["added"] - row["removed"]
        weeks = (end - start) / timedelta(weeks=1)
        row["growth"] = net / row["at_start"] if row["at_start"] else None
        row["net_per_week"] = net / weeks if weeks >= 1 else None
        rows.append(row)
        counted.update(issue_ids)

    meta = base_meta(flt, None, None, None)
    meta["epics"] = list(epics)
    span = f"since {window.since:%Y-%m-%d}" if window.since else "since work started"
    meta["span"] = f"{span} through {last_day:%Y-%m-%d}" if last_day else span
    meta["counts"]["issues"] = len(counted)
    if not_started:
        epics_text = "1 epic" if not_started == 1 else f"{not_started} epics"
        meta["notes"].append(f"{epics_text} not started yet, left out")
    return Result(rows, meta)
