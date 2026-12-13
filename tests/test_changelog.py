import json
from datetime import UTC, datetime

import httpx
import pytest
import respx

from jirastat.jira.changelog import BulkSource, PerIssueSource, normalize_created
from jirastat.jira.client import JiraClient, JiraError

from fixtures import API, SITE, bulk_page, make_issue, per_issue_page

BULK = f"{API}/changelog/bulkfetch"


@pytest.fixture
def client():
    with JiraClient(SITE, "you@example.com", "token", sleep=lambda _: None) as c:
        yield c


def issue_with_history():
    return make_issue(
        "ABC-1",
        "2025-01-10",
        transitions=[
            ("2025-01-15T10:30", "To Do", "In Progress"),
            ("2025-01-20", "In Progress", "Done"),
        ],
    )


@respx.mock
def test_bulk_chunks_issue_ids_at_1000(client):
    route = respx.post(BULK).respond(json={"issueChangeLogs": []})
    ids = [str(n) for n in range(2500)]

    result = BulkSource(client).fetch(ids)

    sizes = [len(json.loads(c.request.content)["issueIdsOrKeys"]) for c in route.calls]
    assert sizes == [1000, 1000, 500]
    assert set(result) == set(ids)
    assert all(histories == [] for histories in result.values())


@respx.mock
def test_bulk_reports_the_issues_done_after_each_chunk(client):
    respx.post(BULK).respond(json={"issueChangeLogs": []})
    done = []

    BulkSource(client).fetch([str(n) for n in range(2500)], progress=done.append)

    assert done == [1000, 2000, 2500]


@respx.mock
def test_per_issue_reports_the_issues_done_after_each_issue(client):
    respx.get(url__regex=rf"{API}/issue/\d+/changelog").respond(
        json=per_issue_page([], start_at=0, total=0)
    )
    done = []

    PerIssueSource(client).fetch(["10001", "10002", "10003"], progress=done.append)

    assert done == [1, 2, 3]


@respx.mock
def test_bulk_follows_next_page_token_and_merges_histories(client):
    issue = issue_with_history()
    first, second = issue.histories
    route = respx.post(BULK).mock(
        side_effect=[
            httpx.Response(200, json=bulk_page({issue.id: [first]}, next_token="p2")),
            httpx.Response(200, json=bulk_page({issue.id: [second]})),
        ]
    )

    result = BulkSource(client).fetch([issue.id])

    assert [h["id"] for h in result[issue.id]] == [first["id"], second["id"]]
    assert result[issue.id][0]["created"] == datetime(2025, 1, 15, 10, 30, tzinfo=UTC)
    assert "nextPageToken" not in json.loads(route.calls[0].request.content)
    assert json.loads(route.calls[1].request.content)["nextPageToken"] == "p2"


@respx.mock
def test_bulk_client_error_suggests_per_issue_source(client):
    respx.post(BULK).respond(400, json={"errorMessages": ["bad request"]})

    with pytest.raises(JiraError, match="--changelog-source per-issue"):
        BulkSource(client).fetch(["10001"])


@respx.mock
def test_per_issue_pages_on_start_at_until_is_last(client):
    issue = issue_with_history()
    first, second = issue.histories
    route = respx.get(f"{API}/issue/{issue.id}/changelog").mock(
        side_effect=[
            httpx.Response(200, json=per_issue_page([first], start_at=0, total=2)),
            httpx.Response(200, json=per_issue_page([second], start_at=1, total=2)),
        ]
    )

    result = PerIssueSource(client).fetch([issue.id])

    assert [h["id"] for h in result[issue.id]] == [first["id"], second["id"]]
    assert result[issue.id][1]["created"] == datetime(2025, 1, 20, tzinfo=UTC)
    assert [c.request.url.params["startAt"] for c in route.calls] == ["0", "1"]


MOMENT = datetime(2025, 1, 15, 10, 30, tzinfo=UTC)


@pytest.mark.parametrize(
    "raw",
    [
        "2025-01-15T10:30:00.000+0000",
        "2025-01-15T11:30:00.000+0100",
        int(MOMENT.timestamp()),
        int(MOMENT.timestamp() * 1000),
    ],
    ids=["iso-utc", "iso-offset", "epoch-seconds", "epoch-millis"],
)
def test_created_is_normalized_to_utc(raw):
    result = normalize_created(raw)

    assert result == MOMENT
    assert result.utcoffset().total_seconds() == 0
