"""ISO 20022 messages: read camt.053 bank statements, build pain.001 payment instructions."""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from lxml import etree

from banking_pipelines.money import parse_amount, round_money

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


@dataclass(frozen=True)
class Payment:
    """One euro credit transfer to a creditor."""

    end_to_end_id: str
    amount: Decimal
    creditor_name: str
    creditor_iban: str
    remittance: str


@dataclass(frozen=True)
class Batch:
    """Payments from one debtor account, to be executed on one date."""

    message_id: str
    created: datetime
    debtor_name: str
    debtor_iban: str
    execution_date: date
    payments: tuple[Payment, ...]


def _add(parent: etree._Element, path: str, text: str | None = None) -> etree._Element:
    """Add the elements in path, such as "DbtrAcct/Id/IBAN", below parent; return the last.

    Each element is created in the pain.001 namespace. The last one gets text, if given.
    """
    element = parent
    for tag in path.split("/"):
        element = etree.SubElement(element, f"{{{PAIN001}}}{tag}")
    element.text = text
    return element


def build_credit_transfer(batch: Batch) -> bytes:
    """Build a pain.001.001.09 credit transfer initiation for a batch of euro payments.

    Raises:
        ValueError: if the batch has no payments, its creation time has no time zone,
            or an amount is not positive with at most two decimal places.
    """
    if not batch.payments:
        raise ValueError("a batch needs at least one payment")
    if batch.created.tzinfo is None:
        raise ValueError("created must have a time zone")
    for payment in batch.payments:
        if payment.amount <= 0 or round_money(payment.amount, "EUR") != payment.amount:
            raise ValueError(f"not a payable euro amount: {payment.amount}")

    count = str(len(batch.payments))
    total = str(round_money(sum((p.amount for p in batch.payments), Decimal(0)), "EUR"))

    root = etree.Element(f"{{{PAIN001}}}Document", nsmap={None: PAIN001})
    initiation = _add(root, "CstmrCdtTrfInitn")
    header = _add(initiation, "GrpHdr")
    _add(header, "MsgId", batch.message_id)
    _add(header, "CreDtTm", batch.created.isoformat(timespec="seconds"))
    _add(header, "NbOfTxs", count)
    _add(header, "CtrlSum", total)
    _add(header, "InitgPty/Nm", batch.debtor_name)

    info = _add(initiation, "PmtInf")
    _add(info, "PmtInfId", batch.message_id)
    _add(info, "PmtMtd", "TRF")
    _add(info, "NbOfTxs", count)
    _add(info, "CtrlSum", total)
    _add(info, "ReqdExctnDt/Dt", batch.execution_date.isoformat())
    _add(info, "Dbtr/Nm", batch.debtor_name)
    _add(info, "DbtrAcct/Id/IBAN", batch.debtor_iban)
    _add(info, "DbtrAgt/FinInstnId/Othr/Id", "NOTPROVIDED")

    for payment in batch.payments:
        transfer = _add(info, "CdtTrfTxInf")
        _add(transfer, "PmtId/EndToEndId", payment.end_to_end_id)
        _add(transfer, "Amt/InstdAmt", str(round_money(payment.amount, "EUR"))).set(
            "Ccy", "EUR"
        )
        _add(transfer, "Cdtr/Nm", payment.creditor_name)
        _add(transfer, "CdtrAcct/Id/IBAN", payment.creditor_iban)
        _add(transfer, "RmtInf/Ustrd", payment.remittance)

    return etree.tostring(
        root, xml_declaration=True, encoding="UTF-8", pretty_print=True
    )
