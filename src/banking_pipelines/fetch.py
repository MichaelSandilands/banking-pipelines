"""Call HTTP APIs carefully: timeouts, retries with backoff and Retry-After, and paging."""

import random
import time
from collections.abc import Callable, Iterator, Mapping
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import requests

USER_AGENT = (
    "banking-pipelines (https://github.com/MichaelSandilands/banking-pipelines)"
)
TIMEOUT = (5.0, 30.0)  # seconds to connect, then seconds to wait for data
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
GLEIF_PAGE_LIMIT = 10_000  # GLEIF's page numbers reach no further than this record


class FetchError(RuntimeError):
    """An HTTP call that failed for good: out of retries, or not worth retrying."""


def make_session(token: str | None = None) -> requests.Session:
    """Return a session that names this project, and sends a bearer token if given."""
    session = requests.Session()
    session.headers["User-Agent"] = USER_AGENT
    if token is not None:
        session.headers["Authorization"] = f"Bearer {token}"
    return session


def error_detail(response: requests.Response) -> str:
    """Return the most useful short text in an error response, whatever its format."""
    if "json" in response.headers.get("Content-Type", ""):
        try:
            body = response.json()
        except requests.JSONDecodeError:
            return response.reason
        if isinstance(body, dict):
            errors = body.get("errors")
            if isinstance(errors, list) and errors and isinstance(errors[0], dict):
                return str(errors[0].get("detail", response.reason))  # JSON:API (GLEIF)
            if "detail" in body:
                return str(body["detail"])  # problem details (ECB)
    return response.reason


def retry_after_seconds(value: str | None, now: datetime) -> float | None:
    """Return how long a Retry-After header asks us to wait, or None if absent or unreadable.

    The header holds either whole seconds, such as "120", or an HTTP date, such as
    "Wed, 16 Dec 2026 13:05:00 GMT". A date already past means no wait: 0.0.
    """
    if value is None:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        when = parsedate_to_datetime(value)
    except TypeError, ValueError:
        return None
    return max(0.0, (when - now).total_seconds())


def backoff_seconds(attempt: int, base: float = 1.0, cap: float = 30.0) -> float:
    """Return a wait before retry number attempt (1, 2, 3, ...): doubling, capped, jittered."""
    ceiling = min(cap, base * 2 ** (attempt - 1))
    return random.uniform(ceiling / 2, ceiling)


def get_with_retries(
    session: requests.Session,
    url: str,
    *,
    params: Mapping[str, str] | None = None,
    attempts: int = 4,
    sleep: Callable[[float], None] = time.sleep,
) -> requests.Response:
    """GET url, retrying network errors and the statuses in RETRY_STATUSES.

    Raises:
        FetchError: on any other error status, or when the attempts run out.
    """
    attempt = 0
    while True:
        attempt += 1
        last = attempt == attempts
        try:
            response = session.get(url, params=params, timeout=TIMEOUT)
        except (requests.ConnectionError, requests.Timeout) as error:
            if last:
                raise FetchError(
                    f"{url}: {type(error).__name__} after {attempts} attempts"
                ) from error
            sleep(backoff_seconds(attempt))
            continue
        if response.status_code in RETRY_STATUSES and not last:
            wait = retry_after_seconds(
                response.headers.get("Retry-After"), datetime.now(UTC)
            )
            sleep(backoff_seconds(attempt) if wait is None else wait)
            continue
        if not response.ok:
            raise FetchError(
                f"{url}: HTTP {response.status_code}: {error_detail(response)}"
            )
        return response


def gleif_records(
    session: requests.Session,
    base_url: str,
    filters: Mapping[str, str],
    *,
    page_size: int = 200,
) -> Iterator[dict[str, Any]]:
    """Yield every GLEIF LEI record that matches filters, in LEI order, page by page.

    Raises:
        FetchError: if more records match than GLEIF's page numbers can reach.
    """
    page = 1
    while True:
        params = {f"filter[{name}]": value for name, value in filters.items()}
        params |= {
            "sort": "lei",
            "page[size]": str(page_size),
            "page[number]": str(page),
        }
        body = get_with_retries(
            session, f"{base_url}/lei-records", params=params
        ).json()
        pagination = body["meta"]["pagination"]
        if pagination["total"] > GLEIF_PAGE_LIMIT:
            raise FetchError(
                f"{pagination['total']} records match, but page numbers reach only "
                f"{GLEIF_PAGE_LIMIT}: narrow the filters"
            )
        yield from body["data"]
        if page >= pagination["lastPage"]:
            return
        page += 1
