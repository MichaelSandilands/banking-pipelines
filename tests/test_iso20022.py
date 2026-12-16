"""Tests for banking_pipelines.iso20022, on an invented statement and payment batch."""

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from lxml import etree

from banking_pipelines.iso20022 import Entry, read_balances, read_entries
from banking_pipelines.xml_safe import parse_xml, xsd_errors


@pytest.fixture
def statement(samples_dir: Path) -> etree._Element:
    return parse_xml((samples_dir / "camt053_statement.xml").read_bytes())


def test_sample_statement_meets_the_camt053_v08_schema(
    statement: etree._Element, iso20022_dir: Path
) -> None:
    assert xsd_errors(statement, iso20022_dir / "camt.053.001.08.xsd") == []


def test_sample_statement_is_not_a_v14_statement(
    statement: etree._Element, iso20022_dir: Path
) -> None:
    errors = xsd_errors(statement, iso20022_dir / "camt.053.001.14.xsd")
    assert len(errors) == 1
    assert (
        "No matching global declaration available for the validation root" in errors[0]
    )


def test_read_balances(statement: etree._Element) -> None:
    assert read_balances(statement) == {
        "OPBD": Decimal("12500.00"),
        "CLBD": Decimal("10159.74"),
    }


def test_read_entries_skips_entries_not_yet_booked(statement: etree._Element) -> None:
    assert len(read_entries(statement)) == 4


def test_read_entries_gives_typed_values(statement: etree._Element) -> None:
    assert read_entries(statement)[0] == Entry(
        account="IE04LABB99010012345678",
        booking_date=date(2026, 12, 11),
        value_date=date(2026, 12, 11),
        amount=Decimal("1250.00"),
        currency="EUR",
        counterparty="Corrib Retail Ltd",
        remittance="Invoice INV-2026-0412",
    )


def test_a_debit_is_negative_and_names_the_creditor(statement: etree._Element) -> None:
    rent = read_entries(statement)[2]
    assert rent.amount == Decimal("-3200.00")
    assert rent.counterparty == "Dodder Property Management Ltd"
    assert rent.value_date < rent.booking_date


def test_entries_reconcile_opening_to_closing_balance(
    statement: etree._Element,
) -> None:
    balances = read_balances(statement)
    moved = sum((entry.amount for entry in read_entries(statement)), Decimal(0))
    assert balances["OPBD"] + moved == balances["CLBD"]


@pytest.mark.parametrize(
    ("remove", "message"),
    [
        ("<IBAN>IE04LABB99010012345678</IBAN>", "missing c:Acct/c:Id/c:IBAN"),
        (' Ccy="EUR"', "missing c:Amt/@Ccy"),
    ],
)
def test_read_entries_names_what_is_missing(
    samples_dir: Path, remove: str, message: str
) -> None:
    text = (samples_dir / "camt053_statement.xml").read_text(encoding="utf-8")
    broken = parse_xml(text.replace(remove, "").encode("utf-8"))
    with pytest.raises(ValueError, match=message):
        read_entries(broken)
