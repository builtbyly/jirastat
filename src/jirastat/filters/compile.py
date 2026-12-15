import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from jirastat.filters.fields import Field, FilterError, lookup
from jirastat.filters.parser import And, Compare, Empty, Expr, In, Not, Or, fields_used, format_expr

DURATION = re.compile(r"(\d+(?:\.\d+)?)([hdw]?)")
RELATIVE_DATE = re.compile(r"-(\d+(?:\.\d+)?)([hdw])")
ABSOLUTE_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
DAYS_PER_UNIT = {"h": 1 / 24, "d": 1.0, "w": 7.0, "": 1.0}

OPERATORS = {
    "string": ("=", "!=", "in"),
    "multi": ("has",),
    "date": ("=", "!=", "<", "<=", ">", ">="),
    "duration": ("=", "!=", "<", "<=", ">", ">="),
    "number": ("=", "!=", "<", "<=", ">", ">=", "in"),
}

EXPECTED = {
    "string": "text",
    "multi": "text",
    "date": "YYYY-MM-DD or a relative date such as -30d",
    "duration": "a duration such as 12h, 3d or 2w",
    "number": "a number",
}


@dataclass(frozen=True)
class Compiled:
    sql: str
    params: list[Any]
    text: str
    fields: frozenset[str] = frozenset()  # the fields the expression names


class Params:
    """Collects positional parameters and hands out their `$n` placeholders."""

    def __init__(self, values: list[Any] | None = None):
        self.values = list(values or [])

    def add(self, value: Any) -> str:
        self.values.append(value)
        return f"${len(self.values)}"


def parse_duration(text: str) -> float | None:
    match = DURATION.fullmatch(text)
    return float(match[1]) * DAYS_PER_UNIT[match[2]] if match else None


def parse_date(text: str, now: datetime) -> datetime | None:
    if ABSOLUTE_DATE.fullmatch(text):
        try:
            return datetime.fromisoformat(text).replace(tzinfo=UTC)
        except ValueError:
            return None
    match = RELATIVE_DATE.fullmatch(text)
    if match:
        return now - timedelta(days=float(match[1]) * DAYS_PER_UNIT[match[2]])
    return None


def _value(field: Field, raw: str, now: datetime) -> Any:
    match field.type:
        case "string" | "multi":
            value = raw.lower() if field.type == "string" else raw
        case "date":
            value = parse_date(raw, now)
        case "duration":
            value = parse_duration(raw)
        case _:
            try:
                value = float(raw)
            except ValueError:
                value = None
    if value is None:
        raise FilterError(
            f"{field.name} is a {field.type}; expected {EXPECTED[field.type]}, got {raw!r}"
        )
    return value


def _column(field: Field) -> str:
    return f"lower({field.sql})" if field.type == "string" else field.sql


def _check_op(field: Field, op: str) -> None:
    if op in OPERATORS[field.type]:
        return
    if op == "has":
        raise FilterError(f"`has` needs a multi-valued field; {field.name} holds one {field.type}")
    if field.type == "multi":
        raise FilterError(f"{field.name} holds several values; use `{field.name} has <value>`")
    raise FilterError(f"`{op}` does not apply to {field.name}, a {field.type} field")


def _sql(expr: Expr, params: Params, now: datetime) -> str:
    match expr:
        case Compare(name, op, raw):
            field = lookup(name)
            _check_op(field, op)
            placeholder = params.add(_value(field, raw, now))
            if op == "has":
                return f"list_contains({field.sql}, {placeholder})"
            if op == "!=":
                return f"{_column(field)} IS DISTINCT FROM {placeholder}"
            return f"{_column(field)} {op} {placeholder}"
        case In(name, values):
            field = lookup(name)
            _check_op(field, "in")
            placeholders = ", ".join(params.add(_value(field, v, now)) for v in values)
            return f"{_column(field)} IN ({placeholders})"
        case Empty(name):
            field = lookup(name)
            if field.type == "multi":
                return f"len({field.sql}) = 0"
            if field.type == "string":
                return f"({field.sql} IS NULL OR {field.sql} = '')"
            return f"{field.sql} IS NULL"
        case Not(inner):
            return f"NOT coalesce(({_sql(inner, params, now)}), false)"
        case And(items):
            return " AND ".join(f"({_sql(i, params, now)})" for i in items)
        case Or(items):
            return " OR ".join(f"({_sql(i, params, now)})" for i in items)


def compile_filter(expr: Expr | None, now: datetime) -> Compiled:
    if expr is None:
        return Compiled("TRUE", [], "")
    params = Params()
    sql = _sql(expr, params, now)
    return Compiled(sql, params.values, format_expr(expr), frozenset(fields_used(expr)))
