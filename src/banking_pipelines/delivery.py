"""Deliver signed messages over HTTP, retrying while the receiver may recover."""

import logging
import time
from collections.abc import Callable

import requests

from banking_pipelines.fetch import RETRY_STATUSES, TIMEOUT, FetchError, backoff_seconds
from banking_pipelines.signatures import sign

log = logging.getLogger(__name__)


def send_event(
    session: requests.Session,
    url: str,
    secret: str,
    webhook_id: str,
    body: bytes,
    attempts: int = 5,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.time,
) -> requests.Response:
    """Deliver one message, signed afresh on every attempt; retry if the receiver may recover."""
    for attempt in range(1, attempts + 1):
        timestamp = int(clock())
        headers = {
            "Content-Type": "application/json",
            "webhook-id": webhook_id,
            "webhook-timestamp": str(timestamp),
            "webhook-signature": sign(secret, webhook_id, timestamp, body),
        }
        try:
            response = session.post(url, data=body, headers=headers, timeout=TIMEOUT)
        except (requests.ConnectionError, requests.Timeout) as error:
            # A lost answer may mean the receiver got the message: retrying is safe,
            # because the receiver records each webhook-id once.
            problem = f"no answer: {type(error).__name__}"
        else:
            if response.ok:
                return response
            if response.status_code not in RETRY_STATUSES:
                raise FetchError(f"{response.status_code}: {response.text}")
            problem = f"status {response.status_code}"
        log.warning("attempt %d of %d failed: %s", attempt, attempts, problem)
        if attempt < attempts:
            sleep(backoff_seconds(attempt))
    raise FetchError(f"gave up after {attempts} attempts")
