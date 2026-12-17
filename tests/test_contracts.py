"""Tests for banking_pipelines.contracts, on an invented payments file."""

import csv
import json
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from banking_pipelines.contracts import (
    PaymentRow,
    Quarantined,
    is_valid_iban,
    validate_rows,
    write_quarantine,
)
from banking_pipelines.iso20022 import PAIN001, Batch, build_credit_transfer
from banking_pipelines.xml_safe import parse_xml, xsd_errors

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


# Quarantine


@pytest.fixture
def rows(samples_dir: Path) -> list[dict[str, str]]:
    with (samples_dir / "payments.csv").open(encoding="utf-8", newline="") as file:
        return list(csv.DictReader(file))


def test_validate_rows_splits_the_sample(rows: list[dict[str, str]]) -> None:
    valid, quarantined = validate_rows(rows)
    assert [row.end_to_end_id for row in valid] == [
        "LW-2026-12-0010",
        "LW-2026-12-0011",
        "LW-2026-12-0012",
    ]
    assert [item.row_number for item in quarantined] == [4, 5, 6, 7, 8]


def test_validate_rows_keeps_every_reason(rows: list[dict[str, str]]) -> None:
    _, quarantined = validate_rows(rows)
    assert quarantined[3].reasons == (
        "amount: Input should be greater than 0",
        "creditor_name: String should have at least 1 character",
    )
    assert quarantined[3].row == rows[6]


def test_validate_rows_of_nothing() -> None:
    assert validate_rows([]) == ([], [])


def test_write_quarantine_writes_json_lines(tmp_path: Path) -> None:
    path = tmp_path / "quarantine.jsonl"
    item = Quarantined(
        2, {"creditor_name": "Württemberg GmbH"}, ("amount: Field required",)
    )
    write_quarantine(path, [item, item])
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert json.loads(lines[0]) == {
        "reasons": ["amount: Field required"],
        "row": {"creditor_name": "Württemberg GmbH"},
        "row_number": 2,
    }
    assert "Württemberg" in lines[0]


def test_write_quarantine_replaces_an_older_file(tmp_path: Path) -> None:
    path = tmp_path / "quarantine.jsonl"
    path.write_text("old\n", encoding="utf-8")
    write_quarantine(path, [])
    assert path.read_text(encoding="utf-8") == ""


def test_valid_rows_make_a_payment_file_that_passes_the_schema(
    rows: list[dict[str, str]], iso20022_dir: Path
) -> None:
    valid, _ = validate_rows(rows)
    batch = Batch(
        message_id="LW-PAY-20261216-01",
        created=datetime(2026, 12, 16, 8, 0, tzinfo=UTC),
        debtor_name="Liffey Widgets Ltd",
        debtor_iban="IE04LABB99010012345678",
        execution_date=date(2026, 12, 17),
        payments=tuple(row.to_payment() for row in valid),
    )
    root = parse_xml(build_credit_transfer(batch))
    assert xsd_errors(root, iso20022_dir / "pain.001.001.09.xsd") == []
    assert (
        root.findtext(".//p:GrpHdr/p:CtrlSum", namespaces={"p": PAIN001}) == "3830.25"
    )
