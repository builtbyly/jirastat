import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from jirastat import clock as clock_module
from jirastat import derive
from jirastat.clock import Clock
from jirastat.config import Profile
from jirastat.jira.changelog import make_source
from jirastat.jira.client import JiraClient
from jirastat.store import ISSUE_TABLES, Store

CURSOR_OVERLAP = timedelta(minutes=5)
ORDER_BY = re.compile(r"(^|\s+)order\s+by\b.*$", re.IGNORECASE | re.DOTALL)


@dataclass(frozen=True)
class SyncReport:
    full: bool
    fetched: int
    changelogs: int
    removed: int
    total: int


def strip_order_by(jql: str) -> str:
    return ORDER_BY.sub("", jql).strip()


def jql_hash(jql: str) -> str:
    return hashlib.sha256(jql.encode()).hexdigest()


def format_cursor(last_started: datetime, timezone: str) -> str:
    try:
        zone = ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError):
        zone = ZoneInfo("UTC")
    return (last_started - CURSOR_OVERLAP).astimezone(zone).strftime("%Y-%m-%d %H:%M")


def run_sync(
    store: Store,
    client: JiraClient,
    profile: Profile,
    *,
    full: bool = False,
    changelog_source: str | None = None,
    clock: Clock = clock_module.now,
    progress: Callable[[str], None] = lambda _: None,
) -> SyncReport:
    started = clock()
    timezone = client.myself().get("timeZone") or "UTC"
    statuses = client.statuses()
    source_name = changelog_source or profile.changelog_source

    jql = strip_order_by(profile.jql)
    state = next(iter(store.rows("SELECT * FROM sync_state")), None)
    full = full or state is None or state["jql_hash"] != jql_hash(jql)

    if full:
        progress("full sync")
        query = jql
    else:
        cursor = format_cursor(state["last_sync_started"], state["jira_timezone"])
        progress(f"incremental sync since {cursor} ({state['jira_timezone']})")
        query = f'({jql}) AND updated >= "{cursor}"' if jql else f'updated >= "{cursor}"'

    issues = list(client.search(query, ["*all"]))
    progress(f"fetched {len(issues)} issues")
    changelogs = make_source(source_name, client).fetch([i["id"] for i in issues])
    history_count = sum(len(h) for h in changelogs.values())
    progress(f"fetched {history_count} changelog entries")

    stored = {r["issue_id"] for r in store.rows("SELECT issue_id FROM raw_issues")}
    in_scope = {i["id"] for i in issues} if full else {i["id"] for i in client.search(jql, ["id"])}
    removed = sorted(stored - in_scope)

    with store.transaction():
        if full:
            for table in ISSUE_TABLES:
                store.execute(f"DELETE FROM {table}")
        else:
            store.delete_issues(removed)
        _write_issues(store, issues, changelogs, started)
        store.execute("DELETE FROM statuses")
        store.insert(
            "statuses",
            ("status_id", "name", "category_key"),
            [(s["id"], s["name"], s.get("statusCategory", {}).get("key")) for s in statuses],
        )
        store.execute("DELETE FROM sync_state")
        store.execute(
            "INSERT INTO sync_state VALUES ($1, $2, $3, NULL, $4)",
            [jql_hash(jql), started, timezone, source_name],
        )

    derive.rebuild(store, profile.stages)
    return SyncReport(
        full=full,
        fetched=len(issues),
        changelogs=history_count,
        removed=len(removed),
        total=store.scalar("SELECT count(*) FROM raw_issues"),
    )


def _write_issues(
    store: Store, issues: list[dict], changelogs: dict[str, list[dict]], fetched_at: datetime
) -> None:
    ids = [i["id"] for i in issues]
    store.delete_issues(ids, ("raw_issues", "raw_changelogs"))
    store.insert(
        "raw_issues",
        ("issue_id", "key", "updated", "json", "fetched_at"),
        [
            (
                i["id"],
                i["key"],
                datetime.fromisoformat(i["fields"]["updated"]),
                json.dumps(i),
                fetched_at,
            )
            for i in issues
        ],
    )
    store.insert(
        "raw_changelogs",
        ("issue_id", "history_id", "created", "json"),
        [
            (issue_id, str(h["id"]), h["created"], json.dumps(h, default=_iso))
            for issue_id, histories in changelogs.items()
            for h in histories
        ],
    )


def _iso(value: datetime) -> str:
    return value.isoformat()
