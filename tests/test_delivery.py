"""Tests for delivery: signing each attempt afresh, retrying only what may recover."""

import pytest
import requests
import responses

from banking_pipelines.delivery import send_event
from banking_pipelines.fetch import FetchError
from banking_pipelines.signatures import sign

SECRET = "whsec_dGVzdHMgb25seTogbm90IGEgcmVhbCBzZWNyZXQ="
URL = "http://127.0.0.1:8015/webhooks/payments"
BODY = b'{"payment_id": "pay_0001"}'


class Clock:
    """A clock that moves on 60 seconds each time it is read."""

    def __init__(self) -> None:
        self.now = 1797500000.0

    def __call__(self) -> float:
        self.now += 60
        return self.now


def send(attempts: int = 3) -> tuple[requests.Response, list[float]]:
    """Send BODY with a fake clock and no real sleeping; return the response and waits."""
    waits: list[float] = []
    response = send_event(
        requests.Session(),
        URL,
        SECRET,
        "msg_1",
        BODY,
        attempts=attempts,
        sleep=waits.append,
        clock=Clock(),
    )
    return response, waits


@responses.activate
def test_a_delivery_that_works_first_time() -> None:
    responses.post(URL, json={"outcome": "accepted"})
    response, waits = send()
    assert response.json() == {"outcome": "accepted"}
    assert waits == []
    request = responses.calls[0].request
    assert request.headers["webhook-id"] == "msg_1"
    timestamp = int(request.headers["webhook-timestamp"])
    assert request.headers["webhook-signature"] == sign(
        SECRET, "msg_1", timestamp, BODY
    )


@responses.activate
def test_each_retry_keeps_the_id_and_is_signed_afresh() -> None:
    responses.post(URL, status=503)
    responses.post(URL, json={"outcome": "accepted"})
    response, waits = send()
    assert response.ok
    assert len(waits) == 1
    first, second = (call.request.headers for call in responses.calls)
    assert first["webhook-id"] == second["webhook-id"] == "msg_1"
    assert first["webhook-timestamp"] != second["webhook-timestamp"]
    assert first["webhook-signature"] != second["webhook-signature"]


@responses.activate
def test_a_receiver_that_is_down_is_retried_then_given_up() -> None:
    responses.post(URL, body=requests.ConnectionError("refused"))
    with pytest.raises(FetchError, match="gave up after 3 attempts"):
        send(attempts=3)
    assert len(responses.calls) == 3


@responses.activate
def test_a_read_timeout_is_retried() -> None:
    responses.post(URL, body=requests.ReadTimeout("read timed out"))
    responses.post(URL, json={"outcome": "accepted"})
    response, waits = send()
    assert response.ok
    assert len(waits) == 1
    assert len(responses.calls) == 2


@responses.activate
def test_a_refusal_is_not_retried() -> None:
    responses.post(URL, status=401, json={"detail": "no signature matches"})
    with pytest.raises(FetchError, match="401"):
        send()
    assert len(responses.calls) == 1
