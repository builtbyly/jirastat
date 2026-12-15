import csv
import json
import re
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

from jirastat import style
from jirastat.metrics import Result


class OutputFormat(StrEnum):
    TABLE = "table"
    JSON = "json"
    CSV = "csv"


@dataclass(frozen=True)
class View:
    """How a command's result reads as a table; JSON and CSV ignore it. `unit` and
    `summary_title` may name keys of the result's meta, such as {bucket}. With `wrap`, the
    `flex` column wraps instead of ending in …."""

    title: str
    unit: str = ""
    flex: str | None = None
    wrap: bool = False
    optional: tuple[str, ...] = ()
    summary_title: str = ""
    summary_optional: tuple[str, ...] = ()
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
    "chance": "chance%",
    "by_deadline": "by deadline",
    "per_week": "per week",
    "joined_per_week": "joined/week",
    "finishes": "finishes%",
    "year_pace": "year pace",
    "history_weeks": "history weeks",
    "deadline_weeks": "weeks to deadline",
    "chance_all": "all done%",
    "at_start": "at start",
    "growth": "growth%",
    "net_per_week": "net/week",
}
PERCENT = frozenset({"flow_efficiency", "share", "chance", "chance_all", "finishes", "growth"})
SMALL_N = 5
SMALL_N_NOTE = f"dim: under {SMALL_N} issues; percentiles rest on one or two"
FLEX_MIN_WIDTH = 12
LEGEND_TERM = re.compile(r"(\S.*?) {2,}")  # a legend line's term, padded by two spaces or more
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
    color = style.use_color()
    meta = result.meta
    blocks: list[Any] = []
    notes: list[str] = []
    dimmed = False
    hidden: list[str] = []
    # A brief result's headline carries the answer: the table keeps only the columns with
    # a value, the summary stays out, and so do the legend's terms for what is not shown.
    brief = meta.get("brief", False)
    rows = _with_values(result.rows) if brief else result.rows
    shown: list[str] = []
    if brief and len(_columns(rows)) < 2:
        notes.append("")
    elif rows:
        table, dropped, dimmed = _fitted_table(
            rows, width, view.flex, view.optional, color, view.wrap
        )
        blocks.append(table)
        notes += _hidden_note(len(dropped))
        hidden += dropped
        shown = [column for column in _columns(rows) if column not in dropped]
    else:
        notes.append("no matching issues")
    summary = None if brief else meta.get("summary")
    summary_notes: list[str] = []
    if summary:
        if len(summary) == 1:
            summary_table = _key_value_table(summary[0])
        else:
            summary_table, dropped, _ = _fitted_table(
                summary, width, None, view.summary_optional, color
            )
            summary_notes += _hidden_note(len(dropped))
            hidden += dropped
    if dimmed:
        notes.append(SMALL_N_NOTE)
    # A table that still does not fit prints at its full width and lets the terminal wrap
    # the lines: a wrapped line is ugly, a cut number is wrong.
    tables = [*blocks, *([summary_table] if summary else [])]
    width = max([width, *(_measure(t) for t in tables)])
    console = Console(
        width=width,
        color_system="standard" if color else None,
        force_terminal=color,
        highlight=False,
    )
    for line in _title_lines(view, meta, width):
        console.print(Text(line, style=style.HEADING))
    _headline(console, meta)
    for block in blocks:
        console.print(block)
    for note in notes:
        console.print(style.typed(note))
    if summary:
        if notes:
            console.print()
        console.print(Text(view.summary_title.format_map(meta), style=style.HEADING))
        console.print(summary_table)
    legend = view.legend.splitlines()
    if brief:
        legend = _legend_kept(legend, {_header(column) for column in shown})
    else:
        legend = _legend_shown(legend, {_header(column) for column in hidden})
    for line in [*summary_notes, *meta.get("notes", []), *legend]:
        console.print(style.typed(line))


def _with_values(rows: list[dict]) -> list[dict]:
    """The rows without the columns that are empty in every row; the first column labels
    the rows, so it stays."""
    columns = _columns(rows)
    kept = columns[:1] + [c for c in columns[1:] if any(row.get(c) is not None for row in rows)]
    return [{column: row.get(column) for column in kept} for row in rows]


def _legend_kept(legend: list[str], shown: set[str]) -> list[str]:
    """The legend with only the terms of columns the table shows."""
    lines = []
    for line in legend:
        term = LEGEND_TERM.match(line)
        if not term or term.group(1) in shown:
            lines.append(line)
    return lines


def _legend_shown(legend: list[str], hidden: set[str]) -> list[str]:
    """The legend without the terms of columns the table left out."""
    lines = []
    for line in legend:
        term = LEGEND_TERM.match(line)
        if not (term and term.group(1) in hidden):
            lines.append(line)
    return lines


def _hidden_note(hidden: int) -> list[str]:
    if not hidden:
        return []
    plural = "s" if hidden > 1 else ""
    return [f"{hidden} more column{plural} in a wider terminal or with --format csv"]


def _measure(table: Table) -> int:
    """The narrowest the table can print without cutting what must not be cut."""
    return Console(width=10_000).measure(table).minimum


def _headline(console: Console, meta: dict) -> None:
    """The answer in words under the title. A verdict is bold, not colored: its words say
    whether the deadline holds, and color never says good or bad."""
    for i, line in enumerate(meta.get("headline", [])):
        text = Text(line)
        if i == 0 and "verdict" in meta:
            text.stylize(style.HEADING, 0, line.index(" for "))
        console.print(text, emoji=False)


def _title_lines(view: View, meta: dict, width: int) -> list[str]:
    """The title on one line, or, when it is wider than the terminal, broken before its
    parenthesis, so the window never splits across lines."""
    details = [part for part in (view.unit.format_map(meta), _window(meta)) if part]
    if not details:
        return [view.title]
    title, window = view.title, f"({', '.join(details)})"
    one_line = f"{title} {window}"
    return [one_line] if len(one_line) <= width else [title, window]


def _window(meta: dict) -> str:
    window = meta.get("window")
    if not window:
        return ""
    since, by = window["since"], meta["by"]
    until = window.get("through") or window["until"]
    if since and until:
        return f"{by} {since:%Y-%m-%d} → {until:%Y-%m-%d}"
    return f"{by} since {since:%Y-%m-%d}" if since else f"{by} before {until:%Y-%m-%d}"


def _fitted_table(
    rows: list[dict],
    width: int,
    flex: str | None,
    optional: tuple[str, ...],
    color: bool = False,
    wrap: bool = False,
) -> tuple[Table, int, bool]:
    """A table of the columns that fit `width`, dropping `optional` ones in order, the
    columns it dropped, and whether it dimmed rows. Only `flex` shrinks, down to FLEX_MIN_WIDTH,
    cutting text with …, or with `wrap`, wrapping it. In color, rows with n below SMALL_N are
    dimmed."""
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
    # A column that wraps gets the room the others leave, so that its longest word, such as
    # a path, cannot widen the table.
    room = width - _table_width(natural, shown) + natural.get(flex, 0)
    table = Table(box=box.SIMPLE_HEAD, pad_edge=False, expand=expand)
    for column in shown:
        numeric = all(isinstance(row.get(column), int | float | None) for row in rows)
        wraps = wrap and column == flex
        table.add_column(
            _header(column),
            justify="right" if numeric else "left",
            no_wrap=not wraps,
            overflow="fold" if wraps else "ellipsis",
            ratio=1 if expand and column == flex else None,
            min_width=needed[column],
            max_width=max(needed[column], room) if wraps else None,
        )
    dimmed = False
    for index, row in enumerate(rows):
        small = color and isinstance(row.get("n"), int) and row["n"] < SMALL_N
        dimmed = dimmed or small
        table.add_row(
            *(Text(cells[column][index]) for column in shown),
            style=style.UNTRUSTED if small else None,
        )
    return table, [column for column in columns if column not in shown], dimmed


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
