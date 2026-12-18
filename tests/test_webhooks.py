"""Tests for the receiver: recording events once and in order, and the HTTP endpoint."""

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import duckdb
import pytest
from fastapi.testclient import TestClient

from banking_pipelines.settings import Settings
from banking_pipelines.signatures import sign
from banking_pipelines.webhooks import (
    PaymentEvent,
    create_app,
    create_tables,
    record_event,
)

SECRET = "whsec_dGVzdHMgb25seTogbm90IGEgcmVhbCBzZWNyZXQ="
NOW = 1797500000
RECEIVED = datetime(2026, 12, 17, 10, 0, tzinfo=UTC)
URL = "/webhooks/payments"


@pytest.fixture
def events(samples_dir: Path) -> dict[str, bytes]:
    """Return the sample event bodies, by file name without .json."""
    folder = samples_dir / "webhooks"
    return {path.stem: path.read_bytes() for path in sorted(folder.glob("*.json"))}


@pytest.fixture
def connection() -> Iterator[duckdb.DuckDBPyConnection]:
    """Return an in-memory database with the webhook tables."""
    with duckdb.connect() as connection:
        create_tables(connection)
        yield connection


def record(connection: duckdb.DuckDBPyConnection, webhook_id: str, body: bytes) -> str:
    """Record one sample body under webhook_id; return the outcome."""
    event = PaymentEvent.model_validate_json(body)
    return record_event(connection, webhook_id, event, body, RECEIVED)


def status(connection: duckdb.DuckDBPyConnection) -> list[tuple[object, ...]]:
    """Return every payment's status and sequence."""
    return connection.execute(
        "SELECT payment_id, status, sequence FROM payment_status ORDER BY payment_id"
    ).fetchall()


def test_an_event_is_accepted_and_moves_the_status(
    connection: duckdb.DuckDBPyConnection, events: dict[str, bytes]
) -> None:
    assert record(connection, "msg_1", events["01-pay-1-accepted"]) == "accepted"
    assert record(connection, "msg_2", events["02-pay-1-settled"]) == "accepted"
    assert status(connection) == [("pay_0001", "settled", 2)]


def test_a_repeated_message_is_recorded_once(
    connection: duckdb.DuckDBPyConnection, events: dict[str, bytes]
) -> None:
    assert record(connection, "msg_1", events["01-pay-1-accepted"]) == "accepted"
    assert record(connection, "msg_1", events["01-pay-1-accepted"]) == "duplicate"
    assert connection.execute("SELECT count(*) FROM webhook_events").fetchone() == (1,)


def test_an_older_event_arriving_late_does_not_move_the_status(
    connection: duckdb.DuckDBPyConnection, events: dict[str, bytes]
) -> None:
    assert record(connection, "msg_4", events["04-pay-2-rejected"]) == "accepted"
    assert record(connection, "msg_3", events["03-pay-2-accepted"]) == "stale"
    assert status(connection) == [("pay_0002", "rejected", 2)]
    assert connection.execute("SELECT count(*) FROM webhook_events").fetchone() == (2,)


def test_the_same_event_under_a_new_id_is_stale(
    connection: duckdb.DuckDBPyConnection, events: dict[str, bytes]
) -> None:
    record(connection, "msg_1", events["01-pay-1-accepted"])
    assert record(connection, "msg_1_again", events["01-pay-1-accepted"]) == "stale"


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    """Return a client for a receiver with a fixed clock and its own database."""
    settings = Settings(
        database=tmp_path / "warehouse.duckdb",
        webhook_secret=SECRET,  # type: ignore[arg-type]
    )
    return TestClient(create_app(settings, clock=lambda: NOW))


def post(
    client: TestClient,
    webhook_id: str,
    body: bytes,
    sent: int = NOW,
    secret: str = SECRET,
) -> tuple[int, object]:
    """Post a body signed as the sender would; return the status code and JSON."""
    headers = {
        "webhook-id": webhook_id,
        "webhook-timestamp": str(sent),
        "webhook-signature": sign(secret, webhook_id, sent, body),
    }
    response = client.post(URL, content=body, headers=headers)
    return response.status_code, response.json()


def test_the_receiver_accepts_then_spots_a_duplicate(
    client: TestClient, events: dict[str, bytes]
) -> None:
    body = events["01-pay-1-accepted"]
    assert post(client, "msg_1", body) == (
        200,
        {"webhook_id": "msg_1", "outcome": "accepted"},
    )
    assert post(client, "msg_1", body)[1] == {
        "webhook_id": "msg_1",
        "outcome": "duplicate",
    }


def test_the_receiver_refuses_a_bad_signature(
    client: TestClient, events: dict[str, bytes]
) -> None:
    other = "whsec_c29tZW9uZSBlbHNlJ3Mgc2VjcmV0"
    assert post(client, "msg_1", events["01-pay-1-accepted"], secret=other) == (
        401,
        {"detail": "no signature matches"},
    )


def test_the_receiver_refuses_a_replay(
    client: TestClient, events: dict[str, bytes]
) -> None:
    code, _ = post(client, "msg_1", events["01-pay-1-accepted"], sent=NOW - 600)
    assert code == 401


def test_the_receiver_refuses_an_event_that_breaks_the_contract(
    client: TestClient, events: dict[str, bytes]
) -> None:
    body = json.loads(events["01-pay-1-accepted"])
    body["currency"] = "USD"
    code, detail = post(client, "msg_1", json.dumps(body).encode())
    assert code == 422
    assert "currency" in str(detail)


def test_the_receiver_needs_headers(client: TestClient) -> None:
    assert client.post(URL, content=b"{}").status_code == 422


def test_the_receiver_needs_a_secret(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="BANKING_WEBHOOK_SECRET"):
        create_app(Settings(database=tmp_path / "w.duckdb", webhook_secret=None))
