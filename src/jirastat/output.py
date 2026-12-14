import csv
import json
import shutil
import sys
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any

from rich import box
from rich.console import Console
from rich.table import Table
from rich.text import Text

from jirastat.metrics import Result


class OutputFormat(StrEnum):
    TABLE = "table"
    JSON = "json"
    CSV = "csv"


@dataclass(frozen=True)
class View:
    """How a command's result reads as a table; JSON and CSV ignore it. `unit` and
    `summary_title` may name keys of the result's meta, such as {bucket}."""

    title: str
    unit: str = ""
    flex: str | None = None
    optional: tuple[str, ...] = ()
    summary_title: str = ""
    legend: str = ""


TABLE_HEADERS = {
    "cycle_time": "cycle",
    "lead_time": "lead",
    "wait_time": "wait",
    "active_time": "active",
    "flow_efficiency": "flow eff%",
    "back_transitions": "back-transitions",
    "median_days": "median",
    "p85_days": "p85",
    "total_days": "total",
    "share": "share%",
    "confidence": "confidence%",
    "by_deadline": "by deadline",
    "per_week": "per week",
    "history_weeks": "history weeks",
    "deadline_weeks": "weeks to deadline",
    "chance": "chance%",
}
PERCENT = frozenset({"flow_efficiency", "share", "confidence", "chance"})
VERDICT_STYLES = {"on_track": "bold green", "at_risk": "bold yellow", "off_track": "bold red"}
FLEX_MIN_WIDTH = 12
FALLBACK_TERMINAL_SIZE = (160, 24)


def render(result: Result, fmt: OutputFormat, view: View) -> None:
    if fmt is OutputFormat.JSON:
        payload = {"meta": result.meta, "data": result.rows}
        sys.stdout.write(json.dumps(payload, default=_json_default, indent=2) + "\n")
    elif fmt is OutputFormat.CSV:
        _csv(result)
    else:
        _table(result, view)


def _json_default(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"cannot serialize {type(value).__name__}")


def _columns(rows: list[dict]) -> list[str]:
    columns: dict[str, None] = {}
    for row in rows:
        columns.update(dict.fromkeys(row))
    return list(columns)


def _csv(result: Result) -> None:
    for note in [*result.meta.get("headline", []), *result.meta.get("notes", [])]:
        print(note, file=sys.stderr)
    if not result.rows:
        return
    writer = csv.DictWriter(sys.stdout, fieldnames=_columns(result.rows), lineterminator="\n")
    writer.writeheader()
    for row in result.rows:
        writer.writerow({k: _csv_cell(v) for k, v in row.items()})


def _csv_cell(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, list):
        return ";".join(map(str, value))
    return "" if value is None else value


def _header(column: str) -> str:
    return TABLE_HEADERS.get(column, column)


def _cell(column: str, value: Any) -> str:
    if value is None:
        return "-"
    if column in PERCENT:
        return f"{value * 100:.1f}"
    if isinstance(value, float):
        return f"{value:.1f}"
    if isinstance(value, datetime):
        return f"{value:%Y-%m-%d}"
    return str(value)


def _table(result: Result, view: View) -> None:
    width = shutil.get_terminal_size(FALLBACK_TERMINAL_SIZE).columns
    console = Console(width=width)
    meta = result.meta
    _line(console, _title(view, meta))
    _headline(console, meta)
    trailer = "no matching issues"
    if result.rows:
        table, hidden = _fitted_table(result.rows, width, view.flex, view.optional)
        console.print(table)
        trailer = ""
        if hidden:
            plural = "s" if hidden > 1 else ""
            trailer = f"{hidden} more column{plural} in a wider terminal or with --format csv"
    if trailer:
        _line(console, trailer)
    summary = meta.get("summary")
    if summary:
        if trailer:
            console.print()
        _line(console, view.summary_title.format_map(meta))
        console.print(
            _key_value_table(summary[0])
            if len(summary) == 1
            else _fitted_table(summary, width, None, ())[0]
        )
    for line in [*meta.get("notes", []), *view.legend.splitlines()]:
        _line(console, line)


def _headline(console: Console, meta: dict) -> None:
    """The answer in words under the title. Only a verdict gets color, and its words say
    the same thing, so the line still reads in a pipe or under NO_COLOR."""
    style = VERDICT_STYLES.get(meta.get("verdict", ""))
    for i, line in enumerate(meta.get("headline", [])):
        text = Text(line)
        if i == 0 and style:
            text.stylize(style, 0, line.index(" for "))
        console.print(text, highlight=False, emoji=False)


def _line(console: Console, text: str) -> None:
    console.print(text, markup=False, highlight=False, emoji=False)


def _title(view: View, meta: dict) -> str:
    details = [part for part in (view.unit.format_map(meta), _window(meta)) if part]
    return f"{view.title} ({', '.join(details)})" if details else view.title


def _window(meta: dict) -> str:
    window = meta.get("window")
    if not window:
        return ""
    since, until, by = window["since"], window["until"], meta["by"]
    if since and until:
        return f"{by} {since:%Y-%m-%d} → {until:%Y-%m-%d}"
    return f"{by} since {since:%Y-%m-%d}" if since else f"{by} before {until:%Y-%m-%d}"


def _fitted_table(
    rows: list[dict], width: int, flex: str | None, optional: tuple[str, ...]
) -> tuple[Table, int]:
    """A table of the columns that fit `width`, dropping `optional` ones in order, and how
    many it dropped. Only `flex` shrinks, down to FLEX_MIN_WIDTH, cutting text with …."""
    columns = _columns(rows)
    cells = {column: [_cell(column, row.get(column)) for row in rows] for column in columns}
    natural = {column: max(len(_header(column)), *map(len, cells[column])) for column in columns}
    needed = dict(natural)
    if flex in needed:
        needed[flex] = min(natural[flex], FLEX_MIN_WIDTH)
    shown = list(columns)
    for column in optional:
        if _table_width(needed, shown) <= width:
            break
        if column in shown:
            shown.remove(column)
    expand = flex in shown and _table_width(natural, shown) > width
    table = Table(box=box.SIMPLE_HEAD, pad_edge=False, expand=expand)
    for column in shown:
        numeric = all(isinstance(row.get(column), int | float | None) for row in rows)
        table.add_column(
            _header(column),
            justify="right" if numeric else "left",
            no_wrap=True,
            overflow="ellipsis",
            ratio=1 if expand and column == flex else None,
            min_width=needed[column],
        )
    for index in range(len(rows)):
        table.add_row(*(Text(cells[column][index]) for column in shown))
    return table, len(columns) - len(shown)


def _table_width(widths: dict[str, int], shown: list[str]) -> int:
    """Width of a SIMPLE_HEAD table without edge padding: one-space edges, and a divider
    plus a space of padding on each side between columns."""
    return sum(widths[column] for column in shown) + 3 * (len(shown) - 1) + 2


def _key_value_table(row: dict) -> Table:
    table = Table(box=box.SIMPLE_HEAD, pad_edge=False)
    table.add_column("key", no_wrap=True)
    table.add_column("value", justify="right", overflow="fold")
    for column, value in row.items():
        table.add_row(Text(_header(column)), Text(_cell(column, value)))
    return table
