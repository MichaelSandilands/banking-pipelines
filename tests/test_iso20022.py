"""Tests for banking_pipelines.iso20022, on an invented statement and payment batch."""

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from lxml import etree

from banking_pipelines.iso20022 import (
    PAIN001,
    Batch,
    Entry,
    Payment,
    build_credit_transfer,
    read_balances,
    read_entries,
    read_statements,
)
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


# Messages with more than one statement


def two_statements(samples_dir: Path) -> bytes:
    """Return the EUR sample with the USD sample's statement added: two accounts."""
    eur = (samples_dir / "camt053_statement.xml").read_text(encoding="utf-8")
    usd = (samples_dir / "camt053_usd_saturday.xml").read_text(encoding="utf-8")
    usd_stmt = usd[usd.index("    <Stmt>") : usd.index("</Stmt>") + len("</Stmt>")]
    at = eur.index("</Stmt>") + len("</Stmt>")
    return (eur[:at] + "\n" + usd_stmt + eur[at:]).encode("utf-8")


def test_two_statements_meet_the_schema(samples_dir: Path, iso20022_dir: Path) -> None:
    root = parse_xml(two_statements(samples_dir))
    assert xsd_errors(root, iso20022_dir / "camt.053.001.08.xsd") == []


def test_each_statement_is_read_on_its_own(samples_dir: Path) -> None:
    eur, usd = read_statements(parse_xml(two_statements(samples_dir)))
    assert (eur.statement_id, eur.iban) == (
        "LABB-20261211-12345678",
        "IE04LABB99010012345678",
    )
    assert (usd.statement_id, usd.iban) == (
        "LABB-20261212-55555555",
        "IE49LABB99010055555555",
    )
    assert eur.balances == {"OPBD": Decimal("12500.00"), "CLBD": Decimal("10159.74")}
    assert usd.balances["CLBD"] == Decimal("6522.99")
    assert (len(eur.entries), len(usd.entries)) == (4, 3)
    assert {entry.currency for entry in usd.entries} == {"USD"}


def test_a_statement_has_the_same_checksum_in_any_message(samples_dir: Path) -> None:
    alone = read_statements(
        parse_xml((samples_dir / "camt053_usd_saturday.xml").read_bytes())
    )
    _, together = read_statements(parse_xml(two_statements(samples_dir)))
    assert alone[0].sha256 == together.sha256
    first, _ = read_statements(parse_xml(two_statements(samples_dir)))
    assert first.sha256 != together.sha256


def test_balances_of_a_message_with_two_statements_are_refused(
    samples_dir: Path,
) -> None:
    root = parse_xml(two_statements(samples_dir))
    with pytest.raises(ValueError, match="the message has 2 statements"):
        read_balances(root)
    with pytest.raises(ValueError, match="use read_statements"):
        read_entries(root)


def test_a_balance_code_twice_is_refused(samples_dir: Path) -> None:
    text = (samples_dir / "camt053_statement.xml").read_text(encoding="utf-8")
    twice = text.replace("<Cd>OPBD</Cd>", "<Cd>CLBD</Cd>")
    with pytest.raises(ValueError, match="more than one CLBD balance"):
        read_balances(parse_xml(twice.encode("utf-8")))


def test_other_balance_codes_may_repeat(samples_dir: Path) -> None:
    text = (samples_dir / "camt053_statement.xml").read_text(encoding="utf-8")
    interim = text.replace("<Cd>OPBD</Cd>", "<Cd>ITBD</Cd>").replace(
        "<Cd>CLBD</Cd>", "<Cd>ITBD</Cd>"
    )
    assert read_balances(parse_xml(interim.encode("utf-8"))) == {
        "ITBD": Decimal("10159.74")
    }


# Payment instructions (pain.001)


def make_batch(*payments: Payment) -> Batch:
    return Batch(
        message_id="LW-PAY-20261215-01",
        created=datetime(2026, 12, 15, 9, 30, tzinfo=UTC),
        debtor_name="Liffey Widgets Ltd",
        debtor_iban="IE04LABB99010012345678",
        execution_date=date(2026, 12, 16),
        payments=payments,
    )


SUPPLIES = Payment(
    "LW-2026-12-0010",
    Decimal("480.25"),
    "Shannon Office Supplies DAC",
    "IE42LABB99010024681357",
    "Order 7790",
)
DELIVERY = Payment(
    "LW-2026-12-0011",
    Decimal(150),
    "Barrow Logistics Ltd",
    "IE38LABB99010055667788",
    "Delivery 2026-12-14",
)
P = {"p": PAIN001}


@pytest.fixture
def payment_root() -> etree._Element:
    return parse_xml(build_credit_transfer(make_batch(SUPPLIES, DELIVERY)))


def test_payment_meets_the_pain001_v09_schema(
    payment_root: etree._Element, iso20022_dir: Path
) -> None:
    assert xsd_errors(payment_root, iso20022_dir / "pain.001.001.09.xsd") == []


def test_payment_counts_and_totals_its_transfers(payment_root: etree._Element) -> None:
    for level in ("p:CstmrCdtTrfInitn/p:GrpHdr", "p:CstmrCdtTrfInitn/p:PmtInf"):
        assert payment_root.findtext(f"{level}/p:NbOfTxs", namespaces=P) == "2"
        assert payment_root.findtext(f"{level}/p:CtrlSum", namespaces=P) == "630.25"


def test_payment_amounts_have_two_decimals_and_a_currency(
    payment_root: etree._Element,
) -> None:
    amounts = payment_root.findall(".//p:InstdAmt", P)
    assert [(a.text, a.get("Ccy")) for a in amounts] == [
        ("480.25", "EUR"),
        ("150.00", "EUR"),
    ]


def test_payment_keeps_each_creditor_in_order(payment_root: etree._Element) -> None:
    names = [n.text for n in payment_root.findall(".//p:CdtTrfTxInf/p:Cdtr/p:Nm", P)]
    ibans = [
        i.text
        for i in payment_root.findall(".//p:CdtTrfTxInf/p:CdtrAcct/p:Id/p:IBAN", P)
    ]
    assert names == ["Shannon Office Supplies DAC", "Barrow Logistics Ltd"]
    assert ibans == ["IE42LABB99010024681357", "IE38LABB99010055667788"]


def test_the_same_batch_gives_the_same_bytes() -> None:
    assert build_credit_transfer(make_batch(SUPPLIES)) == build_credit_transfer(
        make_batch(SUPPLIES)
    )


@pytest.mark.parametrize(
    "batch",
    [
        make_batch(),
        make_batch(
            Payment(
                "E2E-1",
                Decimal("10.005"),
                "Any Ltd",
                "IE42LABB99010024681357",
                "Too precise",
            )
        ),
        make_batch(
            Payment("E2E-2", Decimal(0), "Any Ltd", "IE42LABB99010024681357", "Nothing")
        ),
        Batch(
            "M-1",
            datetime(2026, 12, 15, 9, 30),
            "Liffey Widgets Ltd",
            "IE04LABB99010012345678",
            date(2026, 12, 16),
            (SUPPLIES,),
        ),
    ],
    ids=["no payments", "three decimals", "zero", "no time zone"],
)
def test_build_credit_transfer_refuses_a_bad_batch(batch: Batch) -> None:
    with pytest.raises(ValueError, match="payment|amount|time zone"):
        build_credit_transfer(batch)
