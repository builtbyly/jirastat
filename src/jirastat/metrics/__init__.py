from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Protocol

from jirastat.clock import Clock
from jirastat.filters.compile import Compiled, Params
from jirastat.filters.fields import FIELDS, FilterError
from jirastat.filters.options import WINDOW_FIELDS, Window
from jirastat.store import Store

GROUPINGS = ("type", "epic", "label", "assignee", "week", "month")
DEFAULT_WINDOW = timedelta(days=90)
NO_GROUP = "(none)"


@dataclass
class Result:
    rows: list[dict[str, Any]]
    meta: dict[str, Any] = field(default_factory=dict)


class Metric(Protocol):
    def __call__(
        self,
        store: Store,
        flt: Compiled,
        window: Window,
        group_by: str | None,
        clock: Clock,
    ) -> Result: ...


@dataclass(frozen=True)
class Selection:
    """Issues from issue_view, one row per issue and group with a `group_key` column.
    Queries passed to `rows` and `scalar` read them from the `selected` CTE."""

    sql: str
    params: Params

    def extend(self, *values: Any) -> tuple["Selection", list[str]]:
        """A copy that also binds `values`, with their placeholders."""
        params = Params(self.params.values)
        return Selection(self.sql, params), [params.add(v) for v in values]

    def rows(self, store: Store, sql: str) -> list[dict]:
        return store.rows(f"WITH selected AS ({self.sql}) {sql}", self.params.values)

    def scalar(self, store: Store, sql: str) -> Any:
        return store.scalar(f"WITH selected AS ({self.sql}) {sql}", self.params.values)


def last_days(window: Window, now: datetime, default_by: str = "resolved") -> Window:
    """The window of a windowed metric: the given bounds, or the 90 days up to now."""
    until = window.until or now
    since = window.since or until - DEFAULT_WINDOW
    return Window(since, until, window.by or default_by, window.through)


def data_start(store: Store) -> datetime | None:
    """When the synced data starts: the earliest issue's creation."""
    return store.scalar("SELECT min(created) FROM issues")


def _group_expr(group_by: str | None, date_field: str) -> str:
    match group_by:
        case None:
            return "NULL"
        case "label":
            return f"unnest(CASE WHEN len(labels) = 0 THEN ['{NO_GROUP}'] ELSE labels END)"
        case "week":
            return f"coalesce(strftime({date_field}, '%G-W%V'), '{NO_GROUP}')"
        case "month":
            return f"coalesce(strftime({date_field}, '%Y-%m'), '{NO_GROUP}')"
        case _:
            return f"coalesce({FIELDS[group_by].sql}, '{NO_GROUP}')"


def select(
    flt: Compiled,
    now: datetime,
    *,
    window: Window | None,
    group_by: str | None,
    date_field: str,
    where: str = "TRUE",
) -> Selection:
    if group_by is not None and group_by not in GROUPINGS:
        raise FilterError(f"--group-by must be one of {', '.join(GROUPINGS)}, got {group_by!r}")
    if date_field not in WINDOW_FIELDS:
        raise FilterError(f"--by must be one of {', '.join(WINDOW_FIELDS)}, got {date_field!r}")
    params = Params(flt.params)
    conditions = [f"({flt.sql})", f"({where})"]
    if window is not None and window.since is not None:
        conditions.append(f"{date_field} >= {params.add(window.since)}")
    if window is not None and window.until is not None:
        conditions.append(f"{date_field} < {params.add(window.until)}")
    sql = (
        f"SELECT *, {_group_expr(group_by, date_field)} AS group_key "
        f"FROM issue_view({params.add(now)}) WHERE {' AND '.join(conditions)}"
    )
    return Selection(sql, params)


def group_column(group_by: str | None) -> str:
    return f'group_key AS "{group_by}", ' if group_by else ""


def base_meta(flt: Compiled, window: Window | None, by: str | None, group_by: str | None) -> dict:
    return {
        "filter": flt.text,
        "window": (
            {"since": window.since, "until": window.until, "through": window.through}
            if window
            else None
        ),
        "by": by,
        "group_by": group_by,
        "counts": {},
        "notes": [],
    }


def count_issues(store: Store, selection: Selection, where: str = "TRUE") -> int:
    return selection.scalar(store, f"SELECT count(DISTINCT issue_id) FROM selected WHERE {where}")


def multi_group_notes(
    store: Store, selection: Selection, group_by: str | None, where: str = "TRUE"
) -> list[str]:
    if group_by != "label":
        return []
    n = selection.scalar(
        store,
        f"SELECT count(*) FROM (SELECT issue_id FROM selected WHERE {where} "
        "GROUP BY issue_id HAVING count(*) > 1)",
    )
    issues = "1 issue counts" if n == 1 else f"{n} issues count"
    return [f"{issues} in more than one label group"]
