"""ISO 20022 messages: read camt.053 bank statements, build pain.001 payment instructions."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from lxml import etree

from banking_pipelines.money import parse_amount

CAMT053 = "urn:iso:std:iso:20022:tech:xsd:camt.053.001.08"
PAIN001 = "urn:iso:std:iso:20022:tech:xsd:pain.001.001.09"
NS = {"c": CAMT053}


@dataclass(frozen=True)
class Entry:
    """One booked entry on a statement. Debits have a negative amount."""

    account: str
    booking_date: date
    value_date: date
    amount: Decimal
    currency: str
    counterparty: str | None
    remittance: str | None


def _text(element: etree._Element, path: str) -> str:
    """Return the text at path below element, which must be there."""
    text = element.findtext(path, namespaces=NS)
    if text is None:
        raise ValueError(f"missing {path}")
    return text


def _attribute(element: etree._Element, path: str, name: str) -> str:
    """Return attribute name of the element at path below element; both must be there."""
    found = element.find(path, NS)
    if found is None or name not in found.attrib:
        raise ValueError(f"missing {path}/@{name}")
    return found.attrib[name]


def _signed(element: etree._Element) -> Decimal:
    """Return element's Amt as a Decimal: negative when its CdtDbtInd is DBIT."""
    amount = parse_amount(_text(element, "c:Amt"))
    return -amount if _text(element, "c:CdtDbtInd") == "DBIT" else amount


def read_balances(root: etree._Element) -> dict[str, Decimal]:
    """Return each balance on a camt.053 statement by its code, such as OPBD or CLBD."""
    return {
        _text(balance, "c:Tp/c:CdOrPrtry/c:Cd"): _signed(balance)
        for balance in root.iterfind("c:BkToCstmrStmt/c:Stmt/c:Bal", NS)
    }


def read_entries(root: etree._Element) -> list[Entry]:
    """Return every booked entry on a camt.053 statement, in file order."""
    entries = []
    for statement in root.iterfind("c:BkToCstmrStmt/c:Stmt", NS):
        account = _text(statement, "c:Acct/c:Id/c:IBAN")
        for entry in statement.iterfind("c:Ntry", NS):
            if _text(entry, "c:Sts/c:Cd") != "BOOK":
                continue
            amount = _signed(entry)
            party = "c:Dbtr" if amount > 0 else "c:Cdtr"
            details = "c:NtryDtls/c:TxDtls/"
            entries.append(
                Entry(
                    account=account,
                    booking_date=date.fromisoformat(_text(entry, "c:BookgDt/c:Dt")),
                    value_date=date.fromisoformat(_text(entry, "c:ValDt/c:Dt")),
                    amount=amount,
                    currency=_attribute(entry, "c:Amt", "Ccy"),
                    counterparty=entry.findtext(
                        f"{details}c:RltdPties/{party}/c:Pty/c:Nm", namespaces=NS
                    ),
                    remittance=entry.findtext(
                        f"{details}c:RmtInf/c:Ustrd", namespaces=NS
                    ),
                )
            )
    return entries
