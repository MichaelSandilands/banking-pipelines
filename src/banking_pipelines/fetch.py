"""Call HTTP APIs carefully: timeouts, retries with backoff and Retry-After, and paging."""

import requests

USER_AGENT = (
    "banking-pipelines (https://github.com/MichaelSandilands/banking-pipelines)"
)
TIMEOUT = (5.0, 30.0)  # seconds to connect, then seconds to wait for data
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
GLEIF_PAGE_LIMIT = 10_000  # GLEIF's page numbers reach no further than this record


class FetchError(RuntimeError):
    """An HTTP call that failed for good: out of retries, or not worth retrying."""


def make_session() -> requests.Session:
    """Return a session that names this project in its User-Agent header."""
    session = requests.Session()
    session.headers["User-Agent"] = USER_AGENT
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
