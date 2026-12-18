"""Receive payment events over HTTP: check them, record each once, apply them in order."""

import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal

import duckdb
from fastapi import FastAPI, Header, HTTPException, Request
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError
from starlette.concurrency import run_in_threadpool

from banking_pipelines.settings import Settings
from banking_pipelines.signatures import WebhookError, verify

log = logging.getLogger(__name__)

CREATE_EVENTS = """
CREATE TABLE IF NOT EXISTS webhook_events (
    webhook_id  VARCHAR PRIMARY KEY,
    received_at TIMESTAMPTZ NOT NULL,
    payment_id  VARCHAR NOT NULL,
    sequence    INTEGER NOT NULL,
    type        VARCHAR NOT NULL,
    body        VARCHAR NOT NULL
)"""

CREATE_STATUS = """
CREATE TABLE IF NOT EXISTS payment_status (
    payment_id  VARCHAR PRIMARY KEY,
    status      VARCHAR NOT NULL,
    sequence    INTEGER NOT NULL,
    occurred_at TIMESTAMPTZ NOT NULL
)"""

Outcome = Literal["accepted", "duplicate", "stale"]


class PaymentEvent(BaseModel):
    """A change in a payment's status, from the payment processor."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    type: Literal["payment.accepted", "payment.settled", "payment.rejected"]
    payment_id: str = Field(min_length=1)
    sequence: int = Field(ge=1)
    occurred_at: AwareDatetime
    amount: Decimal = Field(gt=0, decimal_places=2)
    currency: Literal["EUR"]

    @property
    def status(self) -> str:
        """Return the status this event moves the payment to: settled, for payment.settled."""
        return self.type.removeprefix("payment.")


def create_tables(connection: duckdb.DuckDBPyConnection) -> None:
    """Create the webhook tables if they don't exist."""
    connection.execute(CREATE_EVENTS)
    connection.execute(CREATE_STATUS)


def record_event(
    connection: duckdb.DuckDBPyConnection,
    webhook_id: str,
    event: PaymentEvent,
    body: bytes,
    received_at: datetime,
) -> Outcome:
    """Record a message once, and move the payment's status only forward, in one transaction."""
    connection.execute("BEGIN TRANSACTION")
    new = connection.execute(
        "INSERT INTO webhook_events VALUES (?, ?, ?, ?, ?, ?)"
        " ON CONFLICT DO NOTHING RETURNING webhook_id",
        [
            webhook_id,
            received_at,
            event.payment_id,
            event.sequence,
            event.type,
            body.decode(),
        ],
    ).fetchall()
    if not new:
        connection.execute("COMMIT")
        return "duplicate"
    moved = connection.execute(
        "INSERT INTO payment_status VALUES (?, ?, ?, ?)"
        " ON CONFLICT (payment_id) DO UPDATE"
        " SET status = excluded.status, sequence = excluded.sequence,"
        " occurred_at = excluded.occurred_at"
        " WHERE excluded.sequence > payment_status.sequence"
        " RETURNING payment_id",
        [event.payment_id, event.status, event.sequence, event.occurred_at],
    ).fetchall()
    connection.execute("COMMIT")
    return "accepted" if moved else "stale"


def store(database: Path, webhook_id: str, event: PaymentEvent, body: bytes) -> Outcome:
    """Open the database, record one message, and close it again."""
    with duckdb.connect(database) as connection:
        create_tables(connection)
        return record_event(connection, webhook_id, event, body, datetime.now(UTC))


def create_app(
    settings: Settings | None = None, clock: Callable[[], float] = time.time
) -> FastAPI:
    """Return the receiver: POST /webhooks/payments, signed with the webhook secret."""
    config = settings or Settings()
    if config.webhook_secret is None:
        raise RuntimeError("set BANKING_WEBHOOK_SECRET in .env")
    secret = config.webhook_secret.get_secret_value()
    app = FastAPI(title="banking-pipelines webhooks")

    @app.post("/webhooks/payments")
    async def receive_payment_event(
        request: Request,
        webhook_id: Annotated[str, Header()],
        webhook_timestamp: Annotated[str, Header()],
        webhook_signature: Annotated[str, Header()],
    ) -> dict[str, str]:
        body = await request.body()
        try:
            verify(
                secret, webhook_id, webhook_timestamp, webhook_signature, body, clock()
            )
        except WebhookError as error:
            raise HTTPException(status_code=401, detail=str(error)) from error
        try:
            event = PaymentEvent.model_validate_json(body)
        except ValidationError as error:
            raise HTTPException(status_code=422, detail=error.errors()) from error
        outcome = await run_in_threadpool(
            store, config.database, webhook_id, event, body
        )
        log.info("event %s for %s: %s", webhook_id, event.payment_id, outcome)
        return {"webhook_id": webhook_id, "outcome": outcome}

    return app
