from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import duckdb

RAW_ISSUE_TABLES = ("raw_issues", "raw_changelogs")
DERIVED_ISSUE_TABLES = (
    "issues",
    "issue_labels",
    "transitions",
    "field_changes",
    "status_intervals",
    "issue_metrics",
    "epic_memberships",
)
ISSUE_TABLES = RAW_ISSUE_TABLES + DERIVED_ISSUE_TABLES

SCHEMA = """
CREATE TABLE IF NOT EXISTS sync_state (
    jql_hash VARCHAR,
    last_sync_started TIMESTAMPTZ,
    jira_timezone VARCHAR,
    derive_hash VARCHAR,
    changelog_source VARCHAR
);
CREATE TABLE IF NOT EXISTS raw_issues (
    issue_id VARCHAR PRIMARY KEY,
    key VARCHAR,
    updated TIMESTAMPTZ,
    json JSON,
    fetched_at TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS raw_changelogs (
    issue_id VARCHAR,
    history_id VARCHAR,
    created TIMESTAMPTZ,
    json JSON,
    PRIMARY KEY (issue_id, history_id)
);
CREATE TABLE IF NOT EXISTS statuses (
    status_id VARCHAR PRIMARY KEY,
    name VARCHAR,
    category_key VARCHAR
);
CREATE TABLE IF NOT EXISTS issues (
    issue_id VARCHAR PRIMARY KEY,
    key VARCHAR,
    type VARCHAR,
    summary VARCHAR,
    status VARCHAR,
    stage VARCHAR,
    assignee VARCHAR,
    epic VARCHAR,
    created TIMESTAMPTZ,
    resolved TIMESTAMPTZ,
    updated TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS issue_labels (issue_id VARCHAR, label VARCHAR);
CREATE TABLE IF NOT EXISTS transitions (
    issue_id VARCHAR,
    "at" TIMESTAMPTZ,
    from_status VARCHAR,
    to_status VARCHAR,
    from_stage VARCHAR,
    to_stage VARCHAR,
    author VARCHAR
);
CREATE TABLE IF NOT EXISTS field_changes (
    issue_id VARCHAR,
    history_id VARCHAR,
    "at" TIMESTAMPTZ,
    field VARCHAR,
    field_id VARCHAR,
    from_value VARCHAR,
    from_string VARCHAR,
    to_value VARCHAR,
    to_string VARCHAR,
    author VARCHAR
);
CREATE TABLE IF NOT EXISTS status_intervals (
    issue_id VARCHAR,
    status VARCHAR,
    stage VARCHAR,
    started TIMESTAMPTZ,
    ended TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS issue_metrics (
    issue_id VARCHAR PRIMARY KEY,
    first_active_at TIMESTAMPTZ,
    last_done_at TIMESTAMPTZ,
    cycle_time DOUBLE,
    lead_time DOUBLE,
    active_time DOUBLE,
    wait_time DOUBLE,
    flow_efficiency DOUBLE,
    reopens INTEGER,
    back_transitions INTEGER
);
CREATE TABLE IF NOT EXISTS epic_memberships (
    issue_id VARCHAR,
    epic VARCHAR,
    joined TIMESTAMPTZ,
    left_at TIMESTAMPTZ
);
CREATE OR REPLACE MACRO issue_view(now) AS TABLE
SELECT
    i.*,
    coalesce(l.labels, []::VARCHAR[]) AS labels,
    m.first_active_at,
    m.last_done_at,
    m.cycle_time,
    m.lead_time,
    m.wait_time,
    m.active_time,
    m.flow_efficiency,
    m.reopens,
    m.back_transitions,
    CASE WHEN i.stage = 'active'
        THEN date_diff('microsecond', m.first_active_at, now) / 86400000000.0 END AS age
FROM issues i
LEFT JOIN issue_metrics m USING (issue_id)
LEFT JOIN (
    SELECT issue_id, list(label ORDER BY label) AS labels FROM issue_labels GROUP BY issue_id
) l USING (issue_id);
"""


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._con = duckdb.connect(str(path))
        self._con.execute("SET TimeZone = 'UTC'")
        self._con.execute(SCHEMA)

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        self._con.close()

    def execute(self, sql: str, params: Sequence[Any] | None = None) -> None:
        self._con.execute(sql, params)

    def rows(self, sql: str, params: Sequence[Any] | None = None) -> list[dict]:
        cursor = self._con.execute(sql, params)
        columns = [d[0] for d in cursor.description]
        return [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]

    def scalar(self, sql: str, params: Sequence[Any] | None = None) -> Any:
        row = self._con.execute(sql, params).fetchone()
        return row[0] if row else None

    def insert(self, table: str, columns: Sequence[str], rows: Sequence[Sequence[Any]]) -> None:
        """Insert many rows in one statement: each column travels as one list parameter."""
        if not rows:
            return
        values = [list(column) for column in zip(*rows, strict=True)]
        selects = ", ".join(f"unnest(${n}) AS {c}" for n, c in enumerate(columns, start=1))
        self._con.execute(f"INSERT INTO {table} ({', '.join(columns)}) SELECT {selects}", values)

    def delete_issues(self, issue_ids: Sequence[str], tables: Sequence[str] = ISSUE_TABLES) -> None:
        if not issue_ids:
            return
        for table in tables:
            self._con.execute(
                f"DELETE FROM {table} WHERE list_contains($1, issue_id)", [list(issue_ids)]
            )

    @contextmanager
    def transaction(self) -> Iterator[None]:
        self._con.execute("BEGIN TRANSACTION")
        try:
            yield
        except BaseException:
            self._con.execute("ROLLBACK")
            raise
        self._con.execute("COMMIT")
