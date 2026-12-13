import csv
import json
import sys
from datetime import datetime
from typing import Any

from rich.console import Console
from rich.table import Table
from rich.text import Text

from jirastat.metrics import Result

FORMATS = ("table", "json", "csv")


def render(result: Result, fmt: str = "table") -> None:
    if fmt == "json":
        payload = {"meta": result.meta, "data": result.rows}
        sys.stdout.write(json.dumps(payload, default=_json_default, indent=2) + "\n")
    elif fmt == "csv":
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


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float):
        return f"{value:.2f}"
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M")
    if isinstance(value, list):
        return ", ".join(map(str, value))
    return str(value)


def _rich_table(rows: list[dict], title: str | None = None) -> Table:
    columns = _columns(rows)
    table = Table(title=title)
    for column in columns:
        numeric = all(isinstance(r.get(column), int | float | type(None)) for r in rows)
        table.add_column(column, justify="right" if numeric else "left")
    for row in rows:
        table.add_row(*(Text(_cell(row.get(c))) for c in columns))
    return table


def _table(result: Result) -> None:
    console = Console()
    if result.rows:
        console.print(_rich_table(result.rows))
    else:
        console.print("no matching issues", style="dim", markup=False)
    if result.meta.get("summary"):
        console.print(_rich_table(result.meta["summary"], title="summary"))
    for note in result.meta.get("notes", []):
        console.print(note, style="dim", markup=False)
