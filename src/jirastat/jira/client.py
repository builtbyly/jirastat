import random
import time
from collections.abc import Callable, Iterable, Iterator
from typing import Any

import httpx

from jirastat import JirastatError

RETRY_STATUSES = {429, 503}
BACKOFF_BASE = 2.0
BACKOFF_CAP = 60.0


class JiraError(JirastatError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class JiraClient:
    def __init__(
        self,
        site: str,
        email: str,
        token: str,
        *,
        sleep: Callable[[float], None] = time.sleep,
        max_attempts: int = 6,
    ):
        self._http = httpx.Client(
            base_url=site,
            auth=(email, token),
            headers={"Accept": "application/json"},
            timeout=60.0,
        )
        self._sleep = sleep
        self._max_attempts = max_attempts

    def __enter__(self) -> "JiraClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    def request(self, method: str, path: str, **kwargs) -> Any:
        attempt = 0
        while True:
            try:
                response = self._http.request(method, path, **kwargs)
            except httpx.TransportError as e:
                raise JiraError(f"{method} {path}: {e}") from e
            attempt += 1
            if response.status_code in RETRY_STATUSES and attempt < self._max_attempts:
                self._sleep(_retry_delay(response, attempt - 1))
                continue
            if response.is_error:
                raise JiraError(
                    f"{method} {path} failed with HTTP {response.status_code}: "
                    f"{_error_text(response)}",
                    response.status_code,
                )
            return response.json()

    def search(self, jql: str, fields: Iterable[str], page_size: int = 100) -> Iterator[dict]:
        body: dict[str, Any] = {"jql": jql, "fields": list(fields), "maxResults": page_size}
        while True:
            page = self.request("POST", "/rest/api/3/search/jql", json=body)
            yield from page.get("issues", [])
            token = page.get("nextPageToken")
            if not token:
                return
            body = {**body, "nextPageToken": token}

    def myself(self) -> dict:
        return self.request("GET", "/rest/api/3/myself")

    def fields(self) -> list[dict]:
        return self.request("GET", "/rest/api/3/field")

    def statuses(self) -> list[dict]:
        return self.request("GET", "/rest/api/3/status")


def _retry_delay(response: httpx.Response, attempt: int) -> float:
    retry_after = response.headers.get("Retry-After", "")
    if retry_after.isdigit():
        return int(retry_after)
    return min(BACKOFF_CAP, BACKOFF_BASE * 2**attempt + random.random())


def _error_text(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        errors = body.get("errors", {})
        messages = [*body.get("errorMessages", []), *(f"{k}: {v}" for k, v in errors.items())]
        if messages:
            return "; ".join(messages)
    return response.text[:200] or response.reason_phrase
