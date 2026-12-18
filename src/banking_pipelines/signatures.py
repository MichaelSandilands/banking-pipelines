"""Signed messages, as the Standard Webhooks specification describes them.

The signature is an HMAC-SHA256 of "<webhook-id>.<webhook-timestamp>.<body>", sent as
"v1,<base64>". The secret is "whsec_" followed by the key in base64.
"""

import base64
import hashlib
import hmac

TOLERANCE = 300  # seconds a message's timestamp may differ from our clock


class WebhookError(Exception):
    """A message that must not be trusted."""


class InvalidSignature(WebhookError):
    """No signature on the message matches the one we compute."""


class StaleTimestamp(WebhookError):
    """The message's timestamp is missing, or too far from our clock."""


def secret_key(secret: str) -> bytes:
    """Return the HMAC key in a whsec_ secret: the bytes its base64 stands for."""
    return base64.b64decode(secret.removeprefix("whsec_"))


def sign(secret: str, webhook_id: str, timestamp: int, body: bytes) -> str:
    """Return the signature of a message, as v1,<base64 of the HMAC-SHA256>."""
    content = f"{webhook_id}.{timestamp}.".encode() + body
    digest = hmac.new(secret_key(secret), content, hashlib.sha256).digest()
    return "v1," + base64.b64encode(digest).decode()


def verify(
    secret: str,
    webhook_id: str,
    timestamp: str,
    signatures: str,
    body: bytes,
    now: float,
    tolerance: int = TOLERANCE,
) -> None:
    """Raise StaleTimestamp or InvalidSignature unless the message is fresh and signed."""
    try:
        sent = int(timestamp)
    except ValueError:
        raise StaleTimestamp("timestamp is not a whole number of seconds") from None
    if abs(now - sent) > tolerance:
        raise StaleTimestamp("timestamp outside the tolerance")
    expected = sign(secret, webhook_id, sent, body)
    if not any(hmac.compare_digest(expected, given) for given in signatures.split()):
        raise InvalidSignature("no signature matches")
