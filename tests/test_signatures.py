"""Tests for message signatures, with the Standard Webhooks reference example."""

import pytest

from banking_pipelines.signatures import (
    TOLERANCE,
    InvalidSignature,
    StaleTimestamp,
    sign,
    verify,
)

# The example in the Standard Webhooks reference library's tests.
SECRET = "whsec_MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw"
WEBHOOK_ID = "msg_p5jXN8AQM9LWM0D4loKWxJek"
SENT = 1614265330
BODY = b'{"test": 2432232314}'
EXPECTED = "v1,g0hM9SsE+OTPJTGt/tmIKtSyZlE3uFJELVlNIOLJ1OE="


def test_sign_matches_the_reference_example() -> None:
    assert sign(SECRET, WEBHOOK_ID, SENT, BODY) == EXPECTED


def test_verify_accepts_a_fresh_signed_message() -> None:
    verify(SECRET, WEBHOOK_ID, str(SENT), EXPECTED, BODY, now=SENT + 10)


def test_verify_accepts_any_signature_that_matches() -> None:
    verify(SECRET, WEBHOOK_ID, str(SENT), f"v1,bm90IHRoaXM= {EXPECTED}", BODY, now=SENT)


@pytest.mark.parametrize(
    ("webhook_id", "body", "secret"),
    [
        (WEBHOOK_ID, b'{"test": 2432232315}', SECRET),
        ("msg_another", BODY, SECRET),
        (WEBHOOK_ID, BODY, "whsec_c29tZW9uZSBlbHNlJ3Mgc2VjcmV0"),
    ],
    ids=["changed body", "another id", "another secret"],
)
def test_verify_refuses_a_message_that_does_not_match(
    webhook_id: str, body: bytes, secret: str
) -> None:
    with pytest.raises(InvalidSignature, match="no signature matches"):
        verify(secret, webhook_id, str(SENT), EXPECTED, body, now=SENT)


@pytest.mark.parametrize("now", [SENT + TOLERANCE + 1, SENT - TOLERANCE - 1])
def test_verify_refuses_a_timestamp_too_far_from_now(now: int) -> None:
    with pytest.raises(StaleTimestamp, match="outside the tolerance"):
        verify(SECRET, WEBHOOK_ID, str(SENT), EXPECTED, BODY, now=now)


def test_verify_accepts_a_timestamp_at_the_edge() -> None:
    verify(SECRET, WEBHOOK_ID, str(SENT), EXPECTED, BODY, now=SENT + TOLERANCE)


def test_verify_refuses_a_timestamp_that_is_not_a_number() -> None:
    with pytest.raises(StaleTimestamp, match="not a whole number"):
        verify(SECRET, WEBHOOK_ID, "yesterday", EXPECTED, BODY, now=SENT)
