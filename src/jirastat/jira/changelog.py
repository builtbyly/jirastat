from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime
from typing import Protocol

from jirastat.jira.client import JiraClient, JiraError

BULK_CHUNK = 1000
PER_ISSUE_PAGE = 100
EPOCH_MILLIS_THRESHOLD = 1e11


Progress = Callable[[int], None]
"""Called with the number of issues whose changelogs are fetched so far."""


class ChangelogSource(Protocol):
    def fetch(
        self, issue_ids: Sequence[str], progress: Progress = ...
    ) -> dict[str, list[dict]]: ...


def normalize_created(value: str | int | float) -> datetime:
    if isinstance(value, str) and value.isdigit():
        value = int(value)
    if isinstance(value, int | float):
        seconds = value / 1000 if value > EPOCH_MILLIS_THRESHOLD else value
        return datetime.fromtimestamp(seconds, UTC)
    return datetime.fromisoformat(value).astimezone(UTC)


def _normalize(history: dict) -> dict:
    return {**history, "created": normalize_created(history["created"])}


class BulkSource:
    def __init__(self, client: JiraClient):
        self._client = client

    def fetch(
        self, issue_ids: Sequence[str], progress: Progress = lambda done: None
    ) -> dict[str, list[dict]]:
        result: dict[str, list[dict]] = {issue_id: [] for issue_id in issue_ids}
        for start in range(0, len(issue_ids), BULK_CHUNK):
            body = {"issueIdsOrKeys": list(issue_ids[start : start + BULK_CHUNK])}
            while True:
                page = self._request(body)
                for log in page.get("issueChangeLogs", []):
                    histories = result.setdefault(str(log["issueId"]), [])
                    histories.extend(_normalize(h) for h in log.get("changeHistories", []))
                token = page.get("nextPageToken")
                if not token:
                    break
                body = {**body, "nextPageToken": token}
            progress(min(start + BULK_CHUNK, len(issue_ids)))
        return result

    def _request(self, body: dict) -> dict:
        try:
            return self._client.request("POST", "/rest/api/3/changelog/bulkfetch", json=body)
        except JiraError as e:
            if e.status is not None and 400 <= e.status < 500 and e.status != 429:
                raise JiraError(
                    f"{e}; the bulk changelog endpoint failed, "
                    "so try `jirastat sync --changelog-source per-issue`",
                    e.status,
                ) from e
            raise


class PerIssueSource:
    def __init__(self, client: JiraClient):
        self._client = client

    def fetch(
        self, issue_ids: Sequence[str], progress: Progress = lambda done: None
    ) -> dict[str, list[dict]]:
        result = {}
        for done, issue_id in enumerate(issue_ids, start=1):
            result[issue_id] = list(self._histories(issue_id))
            progress(done)
        return result

    def _histories(self, issue_id: str) -> Iterator[dict]:
        start = 0
        while True:
            page = self._client.request(
                "GET",
                f"/rest/api/3/issue/{issue_id}/changelog",
                params={"startAt": start, "maxResults": PER_ISSUE_PAGE},
            )
            values = page.get("values", [])
            yield from (_normalize(h) for h in values)
            if page.get("isLast", True) or not values:
                return
            start += len(values)


def make_source(name: str, client: JiraClient) -> ChangelogSource:
    return PerIssueSource(client) if name == "per-issue" else BulkSource(client)
