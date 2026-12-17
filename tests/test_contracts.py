"""Tests for banking_pipelines.contracts, on an invented payments file."""

import json
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from banking_pipelines.contracts import PaymentRow, is_valid_iban

GOOD = {
    "end_to_end_id": "LW-2026-12-0010",
    "amount": "480.25",
    "currency": "EUR",
    "creditor_name": "Shannon Office Supplies DAC",
    "creditor_iban": "IE42LABB99010024681357",
    "remittance": "Order 7790",
}


@pytest.mark.parametrize(
    "iban",
    ["IE04LABB99010012345678", "IE42LABB99010024681357", "IE38LABB99010055667788"],
)
def test_is_valid_iban_accepts_good_ibans(iban: str) -> None:
    assert is_valid_iban(iban)


@pytest.mark.parametrize(
    "iban",
    [
        "IE43LABB99010087654312",  # the last two digits swapped
        "IE05LABB99010012345678",  # wrong check digits
        "ie04labb99010012345678",  # lower case
        "IE04LABB",  # too short
        "IE04LABB990100123456Ä8",  # not ASCII
    ],
)
def test_is_valid_iban_refuses_bad_ibans(iban: str) -> None:
    assert not is_valid_iban(iban)


def test_payment_row_gives_typed_values() -> None:
    row = PaymentRow.model_validate(GOOD)
    assert row.amount == Decimal("480.25")
    assert row.currency == "EUR"


def test_payment_row_remittance_is_optional() -> None:
    row = PaymentRow.model_validate(
        {k: v for k, v in GOOD.items() if k != "remittance"}
    )
    assert row.remittance == ""


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("amount", "12.345", "no more than 2 decimal places"),
        ("amount", "0", "greater than 0"),
        ("amount", "twelve", "valid decimal"),
        ("currency", "USD", "Input should be 'EUR'"),
        ("creditor_name", "", "at least 1 character"),
        ("creditor_iban", "IE05LABB99010012345678", "IBAN check digits are wrong"),
        ("end_to_end_id", "X" * 36, "at most 35 characters"),
    ],
)
def test_payment_row_refuses_a_broken_field(
    field: str, value: str, message: str
) -> None:
    with pytest.raises(ValidationError, match=message):
        PaymentRow.model_validate({**GOOD, field: value})


def test_payment_row_refuses_an_unknown_field() -> None:
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        PaymentRow.model_validate({**GOOD, "colour": "red"})


def test_payment_row_cannot_be_changed() -> None:
    row = PaymentRow.model_validate(GOOD)
    with pytest.raises(ValidationError, match="frozen"):
        row.amount = Decimal("1000000.00")


def test_to_payment_keeps_every_value() -> None:
    payment = PaymentRow.model_validate(GOOD).to_payment()
    assert payment.amount == Decimal("480.25")
    assert payment.creditor_iban == "IE42LABB99010024681357"
    assert payment.remittance == "Order 7790"


# JSON Schema


def test_committed_schema_matches_the_model() -> None:
    path = Path(__file__).parent.parent / "schemas" / "payment_row.schema.json"
    committed = json.loads(path.read_text(encoding="utf-8"))
    assert committed == PaymentRow.model_json_schema()
