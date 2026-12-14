from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from jirastat.filters.compile import ABSOLUTE_DATE, parse_date
from jirastat.filters.fields import FilterError
from jirastat.filters.parser import Compare, Expr, In, Not, all_of, fields_used, parse

WINDOW_FIELDS = ("created", "resolved", "updated")


@dataclass(frozen=True)
class Window:
    since: datetime | None = None
    until: datetime | None = None
    by: str | None = None
    # The last day counted when --until named a date: until is the midnight after it.
    through: datetime | None = None


def _one_of(field: str, values: Sequence[str]) -> Expr:
    return Compare(field, "=", values[0]) if len(values) == 1 else In(field, tuple(values))


def build_filter(
    *,
    types: Sequence[str] = (),
    labels: Sequence[str] = (),
    exclude_labels: Sequence[str] = (),
    epics: Sequence[str] = (),
    assignees: Sequence[str] = (),
    filter_names: Sequence[str] = (),
    named_filters: dict[str, str] | None = None,
    where: str | None = None,
) -> Expr | None:
    parts: list[Expr] = []
    if types:
        parts.append(_one_of("type", types))
    parts += [Compare("labels", "has", label) for label in labels]
    parts += [Not(Compare("labels", "has", label)) for label in exclude_labels]
    if epics:
        parts.append(_one_of("epic", epics))
    if assignees:
        parts.append(_one_of("assignee", assignees))
    parts += [_named(name, named_filters or {}) for name in filter_names]
    if where:
        parts.append(parse(where))
    return all_of(parts)


def _named(name: str, named_filters: dict[str, str]) -> Expr:
    if name not in named_filters:
        defined = ", ".join(sorted(named_filters)) or "none"
        raise FilterError(f"unknown filter {name!r}; defined in the profile: {defined}")
    expr = parse(named_filters[name])
    if "assignee" in fields_used(expr):
        raise FilterError(f"named filter {name!r} uses assignee; pass --assignee instead")
    return expr


def build_window(since: str | None, until: str | None, by: str | None, now: datetime) -> Window:
    if by is not None and by not in WINDOW_FIELDS:
        raise FilterError(f"--by must be one of {', '.join(WINDOW_FIELDS)}, got {by!r}")
    end = _date(until, "--until", now)
    if end is not None and until is not None and ABSOLUTE_DATE.fullmatch(until):
        return Window(_date(since, "--since", now), end + timedelta(days=1), by, end)
    return Window(_date(since, "--since", now), end, by)


def _date(text: str | None, flag: str, now: datetime) -> datetime | None:
    if text is None:
        return None
    value = parse_date(text, now)
    if value is None:
        raise FilterError(
            f"{flag} expects YYYY-MM-DD or a relative date such as -30d, got {text!r}"
        )
    return value
