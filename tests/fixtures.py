"""Builders for synthetic, Jira-shaped payloads. No value here comes from a real site."""

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime

import httpx

SITE = "https://example.atlassian.net"
API = f"{SITE}/rest/api/3"

STATUSES = {
    "To Do": ("1", "new"),
    "In Progress": ("3", "indeterminate"),
    "Blocked": ("5", "indeterminate"),
    "Done": ("10", "done"),
    "Closed": ("11", "done"),
}


def at(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


def jira_time(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%S.000+0000")


def epoch_ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


def status_ref(name: str) -> dict:
    status_id, category = STATUSES[name]
    return {"id": status_id, "name": name, "statusCategory": {"key": category}}


def status_payload() -> list[dict]:
    return [status_ref(name) for name in STATUSES]


@dataclass
class FakeIssue:
    id: str
    key: str
    json: dict
    histories: list[dict] = field(default_factory=list)


def make_issue(
    key: str,
    created: str,
    type: str = "Story",
    labels: tuple[str, ...] | list[str] = (),
    transitions: list[tuple[str, str, str]] | tuple = (),
    *,
    summary: str | None = None,
    assignee: str | None = None,
    epic: str | None = None,
    changes: list[tuple[str, str, str | None, str | None]] | tuple = (),
    updated: str | None = None,
) -> FakeIssue:
    """`transitions` holds (at, from_status, to_status); `changes` holds other field edits
    as (at, field, from_string, to_string)."""
    issue_id = str(10000 + int(key.rsplit("-", 1)[1]))
    events = [(when, "status", src, dst) for when, src, dst in transitions] + list(changes)
    events.sort(key=lambda e: e[0])
    histories = [
        {
            "id": f"{issue_id}{n:03d}",
            "author": {"displayName": "Dev One"},
            "created": jira_time(at(when)),
            "items": [_item(fieldname, src, dst)],
        }
        for n, (when, fieldname, src, dst) in enumerate(events, start=1)
    ]
    status = transitions[-1][2] if transitions else "To Do"
    last_event = max([created, *[e[0] for e in events]])
    fields = {
        "summary": summary or f"Summary of {key}",
        "issuetype": {"name": type},
        "status": status_ref(status),
        "labels": list(labels),
        "assignee": {"displayName": assignee} if assignee else None,
        "created": jira_time(at(created)),
        "updated": jira_time(at(updated or last_event)),
        "parent": (
            {"key": epic, "fields": {"issuetype": {"name": "Epic"}, "summary": f"Epic {epic}"}}
            if epic
            else None
        ),
    }
    return FakeIssue(
        id=issue_id,
        key=key,
        json={"id": issue_id, "key": key, "fields": fields},
        histories=histories,
    )


def _item(fieldname: str, src: str | None, dst: str | None) -> dict:
    if fieldname == "status":
        return {
            "field": "status",
            "fieldtype": "jira",
            "fieldId": "status",
            "from": STATUSES[src][0],
            "fromString": src,
            "to": STATUSES[dst][0],
            "toString": dst,
        }
    return {
        "field": fieldname,
        "fieldtype": "jira",
        "fieldId": fieldname,
        "from": None,
        "fromString": src,
        "to": None,
        "toString": dst,
    }


def search_page(issues: list[FakeIssue], next_token: str | None = None) -> dict:
    page: dict = {"issues": [i.json for i in issues]}
    if next_token:
        page["nextPageToken"] = next_token
    else:
        page["isLast"] = True
    return page


def bulk_page(histories_by_id: dict[str, list[dict]], next_token: str | None = None) -> dict:
    """Bulk fetch reports `created` as epoch milliseconds."""
    page: dict = {
        "issueChangeLogs": [
            {
                "issueId": issue_id,
                "changeHistories": [
                    {**h, "created": epoch_ms(datetime.fromisoformat(h["created"]))}
                    for h in histories
                ],
            }
            for issue_id, histories in histories_by_id.items()
        ]
    }
    if next_token:
        page["nextPageToken"] = next_token
    return page


def per_issue_page(histories: list[dict], start_at: int, total: int) -> dict:
    return {
        "startAt": start_at,
        "maxResults": len(histories),
        "total": total,
        "isLast": start_at + len(histories) >= total,
        "values": histories,
    }


def field_payload() -> list[dict]:
    return [
        {"id": "summary", "name": "Summary", "custom": False},
        {"id": "customfield_team", "name": "Team", "custom": True},
        {"id": "customfield_epic", "name": "Epic Link", "custom": True},
    ]


class FakeJira:
    """A respx-backed stand-in for one Jira site. Searches containing `updated >=` return
    only the keys in `changed` (all issues when it is None)."""

    def __init__(self, issues: list[FakeIssue], timezone: str = "UTC"):
        self.issues = {i.key: i for i in issues}
        self.timezone = timezone
        self.changed: set[str] | None = None
        self.searches: list[dict] = []
        self.bulk_status = 200

    def set_issues(self, issues: list[FakeIssue]) -> None:
        self.issues = {i.key: i for i in issues}

    def install(self, router) -> None:
        router.get(f"{API}/myself").mock(side_effect=self._myself)
        router.get(f"{API}/status").respond(json=status_payload())
        router.get(f"{API}/field").respond(json=field_payload())
        router.post(f"{API}/search/jql").mock(side_effect=self._search)
        self.bulk_route = router.post(f"{API}/changelog/bulkfetch").mock(side_effect=self._bulk)
        self.per_issue_route = router.get(
            url__regex=rf"{API}/issue/(?P<issue_id>\d+)/changelog"
        ).mock(side_effect=self._per_issue)

    def _by_id(self) -> dict[str, FakeIssue]:
        return {i.id: i for i in self.issues.values()}

    def _myself(self, request):
        return httpx.Response(
            200,
            json={"accountId": "abc123", "displayName": "You", "timeZone": self.timezone},
        )

    def _search(self, request):
        body = json.loads(request.content)
        self.searches.append(body)
        if body["fields"] == ["id"]:
            return httpx.Response(
                200, json={"issues": [{"id": i.id} for i in self.issues.values()]}
            )
        issues = list(self.issues.values())
        if "updated >=" in body["jql"] and self.changed is not None:
            issues = [i for i in issues if i.key in self.changed]
        return httpx.Response(200, json=search_page(issues))

    def _bulk(self, request):
        if self.bulk_status != 200:
            return httpx.Response(self.bulk_status, json={"errorMessages": ["bulk failed"]})
        by_id = self._by_id()
        ids = json.loads(request.content)["issueIdsOrKeys"]
        return httpx.Response(200, json=bulk_page({i: by_id[i].histories for i in ids}))

    def _per_issue(self, request, issue_id):
        histories = self._by_id()[issue_id].histories
        return httpx.Response(200, json=per_issue_page(histories, 0, len(histories)))
