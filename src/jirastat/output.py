import csv
import json
import sys
from datetime import datetime
from enum import StrEnum
from typing import Any

from rich.console import Console
from rich.table import Table
from rich.text import Text

from jirastat.metrics import Result


class OutputFormat(StrEnum):
    TABLE = "table"
    JSON = "json"
    CSV = "csv"


def render(result: Result, fmt: OutputFormat = OutputFormat.TABLE) -> None:
    if fmt is OutputFormat.JSON:
        payload = {"meta": result.meta, "data": result.rows}
        sys.stdout.write(json.dumps(payload, default=_json_default, indent=2) + "\n")
    elif fmt is OutputFormat.CSV:
        _csv(result)
    else:
        _table(result)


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
    for note in result.meta.get("notes", []):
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


DAYS = "days"
RATIO = "ratio"
DATE = "date"

COLUMNS: dict[str, tuple[str, str | None]] = {
    "cycle_p50": ("cycle p50", DAYS),
    "cycle_p85": ("cycle p85", DAYS),
    "cycle_p95": ("cycle p95", DAYS),
    "lead_p50": ("lead p50", DAYS),
    "lead_p85": ("lead p85", DAYS),
    "lead_p95": ("lead p95", DAYS),
    "wait_mean": ("wait mean", DAYS),
    "active_mean": ("active mean", DAYS),
    "flow_efficiency_p50": ("flow efficiency p50", RATIO),
    "cycle_time": ("cycle", DAYS),
    "lead_time": ("lead", DAYS),
    "wait_time": ("wait", DAYS),
    "active_time": ("active", DAYS),
    "age": ("age", DAYS),
    "flow_efficiency": ("flow eff.", RATIO),
    "median_days": ("median", DAYS),
    "p85_days": ("p85", DAYS),
    "total_days": ("total", DAYS),
    "share": ("share", RATIO),
    "cv": ("variation (cv)", RATIO),
    "stdev": ("std dev", None),
    "back_transitions": ("back-transitions", None),
    "created": ("created", DATE),
    "resolved": ("resolved", DATE),
}
TEXT_MAX_WIDTH = 48
FLEXIBLE = {"summary"}


def _label(column: str) -> str:
    return COLUMNS.get(column, (column.replace("_", " "), None))[0]


def _cell(column: str, value: Any) -> str:
    if value is None:
        return ""
    kind = COLUMNS.get(column, ("", None))[1]
    if kind == DAYS:
        return f"{value:.1f}d"
    if kind == RATIO:
        return f"{value:.0%}"
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d" if kind == DATE else "%Y-%m-%d %H:%M")
    if isinstance(value, float):
        return f"{value:.1f}"
    if isinstance(value, list):
        return ", ".join(map(str, value))
    return str(value)


def _is_numeric(rows: list[dict], column: str) -> bool:
    return all(isinstance(r.get(column), int | float | type(None)) for r in rows)


def _vertical_table(row: dict, title: str | None = None) -> Table:
    table = Table(title=title, show_header=False)
    table.add_column(no_wrap=True)
    table.add_column(justify="right", no_wrap=True)
    for column, value in row.items():
        table.add_row(_label(column), _cell(column, value))
    return table


def _rich_table(rows: list[dict], title: str | None = None) -> Table:
    if len(rows) == 1:
        return _vertical_table(rows[0], title)
    columns = _columns(rows)
    table = Table(title=title)
    for column in columns:
        label = _label(column)
        if column in FLEXIBLE:
            table.add_column(label, overflow="ellipsis", no_wrap=True, max_width=TEXT_MAX_WIDTH)
            continue
        cells = [_cell(column, r.get(column)) for r in rows]
        width = max([len(label), *map(len, cells)])
        justify = "right" if _is_numeric(rows, column) else "left"
        table.add_column(label, justify=justify, no_wrap=True, min_width=width)
    for row in rows:
        table.add_row(*(Text(_cell(c, row.get(c))) for c in columns))
    return table


def _window_line(meta: dict) -> str | None:
    window = meta.get("window")
    if not window or not window.get("since"):
        return None
    since, until = (str(window[k])[:10] for k in ("since", "until"))
    return f"{meta.get('by') or 'resolved'} {since} → {until}"


def _table(result: Result) -> None:
    console = Console()
    window = _window_line(result.meta)
    if window:
        console.print(window, style="dim", markup=False)
    if result.rows:
        console.print(_rich_table(result.rows))
    else:
        console.print("no matching issues", style="dim", markup=False)
    if result.meta.get("summary"):
        console.print(_rich_table(result.meta["summary"], title="summary"))
    for note in result.meta.get("notes", []):
        console.print(note, style="dim", markup=False)
