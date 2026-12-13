import base64
import json

import httpx
import pytest
import respx

from jirastat.jira.client import JiraClient, JiraError

SITE = "https://example.atlassian.net"
SEARCH = f"{SITE}/rest/api/3/search/jql"


@pytest.fixture
def sleeps():
    return []


@pytest.fixture
def client(sleeps):
    with JiraClient(SITE, "you@example.com", "token", sleep=sleeps.append) as c:
        yield c


@respx.mock
def test_search_follows_next_page_token(client):
    route = respx.post(SEARCH).mock(
        side_effect=[
            httpx.Response(200, json={"issues": [{"id": "1"}, {"id": "2"}], "nextPageToken": "t1"}),
            httpx.Response(200, json={"issues": [{"id": "3"}], "isLast": True}),
        ]
    )

    issues = list(client.search("project = ABC", ["*all"]))

    assert [i["id"] for i in issues] == ["1", "2", "3"]
    first, second = (json.loads(call.request.content) for call in route.calls)
    assert first["jql"] == "project = ABC"
    assert first["fields"] == ["*all"]
    assert "nextPageToken" not in first
    assert second["nextPageToken"] == "t1"


@respx.mock
def test_requests_use_basic_auth(client):
    route = respx.get(f"{SITE}/rest/api/3/myself").respond(json={"timeZone": "UTC"})

    assert client.myself() == {"timeZone": "UTC"}
    expected = base64.b64encode(b"you@example.com:token").decode()
    assert route.calls.last.request.headers["Authorization"] == f"Basic {expected}"


@respx.mock
def test_fields_and_statuses(client):
    respx.get(f"{SITE}/rest/api/3/field").respond(json=[{"id": "summary", "name": "Summary"}])
    respx.get(f"{SITE}/rest/api/3/status").respond(json=[{"id": "1", "name": "To Do"}])

    assert client.fields() == [{"id": "summary", "name": "Summary"}]
    assert client.statuses() == [{"id": "1", "name": "To Do"}]


@respx.mock
def test_429_waits_for_retry_after(client, sleeps):
    respx.get(f"{SITE}/rest/api/3/myself").mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "7"}),
            httpx.Response(200, json={"ok": True}),
        ]
    )

    assert client.myself() == {"ok": True}
    assert sleeps == [7]


@respx.mock
def test_429_without_retry_after_backs_off_exponentially_from_two_seconds(client, sleeps):
    respx.get(f"{SITE}/rest/api/3/myself").mock(
        side_effect=[httpx.Response(429), httpx.Response(429), httpx.Response(200, json={})]
    )

    client.myself()

    assert len(sleeps) == 2
    assert 2 <= sleeps[0] < 3
    assert 4 <= sleeps[1] < 5


@respx.mock
def test_503_is_retried(client, sleeps):
    respx.get(f"{SITE}/rest/api/3/status").mock(
        side_effect=[httpx.Response(503), httpx.Response(200, json=[])]
    )

    assert client.statuses() == []
    assert len(sleeps) == 1


@respx.mock
def test_gives_up_after_six_attempts(client, sleeps):
    route = respx.get(f"{SITE}/rest/api/3/myself").respond(429)

    with pytest.raises(JiraError) as excinfo:
        client.myself()

    assert excinfo.value.status == 429
    assert route.call_count == 6
    assert len(sleeps) == 5


@respx.mock
def test_backoff_is_capped_at_sixty_seconds(sleeps):
    respx.get(f"{SITE}/rest/api/3/myself").respond(503)

    with JiraClient(SITE, "e", "t", sleep=sleeps.append, max_attempts=9) as client:
        with pytest.raises(JiraError):
            client.myself()

    assert max(sleeps) == 60


@respx.mock
def test_client_error_raises_with_status_and_jira_message(client, sleeps):
    respx.get(f"{SITE}/rest/api/3/myself").respond(
        401, json={"errorMessages": ["Client must be authenticated"]}
    )

    with pytest.raises(JiraError, match="Client must be authenticated") as excinfo:
        client.myself()

    assert excinfo.value.status == 401
    assert sleeps == []
