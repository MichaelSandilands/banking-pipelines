"""Data contracts: what a valid record looks like, checked by pydantic."""

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError

from banking_pipelines.atomic import write_atomic
from banking_pipelines.iso20022 import Payment

IBAN_SHAPE = r"^[A-Z]{2}[0-9]{2}[A-Z0-9]{11,30}$"


def is_valid_iban(iban: str) -> bool:
    """Check an IBAN's shape and its two check digits (ISO 13616)."""
    if not re.fullmatch(IBAN_SHAPE, iban):
        return False
    rearranged = iban[4:] + iban[:4]
    return int("".join(str(int(char, 36)) for char in rearranged)) % 97 == 1


def _check_iban(iban: str) -> str:
    if not is_valid_iban(iban):
        raise ValueError("IBAN check digits are wrong")
    return iban


Iban = Annotated[str, Field(pattern=IBAN_SHAPE), AfterValidator(_check_iban)]


class PaymentRow(BaseModel):
    """One row of the treasury team's payments file: a euro payment to make."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    end_to_end_id: str = Field(min_length=1, max_length=35)
    amount: Decimal = Field(gt=0, decimal_places=2)
    currency: Literal["EUR"]
    creditor_name: str = Field(min_length=1, max_length=70)
    creditor_iban: Iban
    remittance: str = Field(default="", max_length=140)

    def to_payment(self) -> Payment:
        """Return this row as a Payment for a pain.001 batch."""
        return Payment(
            end_to_end_id=self.end_to_end_id,
            amount=self.amount,
            creditor_name=self.creditor_name,
            creditor_iban=self.creditor_iban,
            remittance=self.remittance,
        )


def reasons(error: ValidationError) -> tuple[str, ...]:
    """Turn a ValidationError into one line per problem, such as "amount: ..."."""
    return tuple(
        f"{'.'.join(str(part) for part in problem['loc']) or 'row'}: {problem['msg']}"
        for problem in error.errors()
    )


@dataclass(frozen=True)
class Quarantined:
    """A row that broke the contract, where it was, and why."""

    row_number: int
    row: dict[str, Any]
    reasons: tuple[str, ...]


def validate_rows(
    rows: Iterable[dict[str, Any]],
) -> tuple[list[PaymentRow], list[Quarantined]]:
    """Check every row against PaymentRow; keep the valid ones, quarantine the rest."""
    valid: list[PaymentRow] = []
    quarantined: list[Quarantined] = []
    for row_number, row in enumerate(rows, start=1):
        try:
            valid.append(PaymentRow.model_validate(row))
        except ValidationError as error:
            quarantined.append(Quarantined(row_number, row, reasons(error)))
    return valid, quarantined


def write_quarantine(path: Path, quarantined: list[Quarantined]) -> None:
    """Write quarantined rows to path as JSON Lines, replacing any older file in one step."""
    lines = [
        json.dumps(
            {
                "row_number": item.row_number,
                "row": item.row,
                "reasons": list(item.reasons),
            },
            sort_keys=True,
            ensure_ascii=False,
        )
        + "\n"
        for item in quarantined
    ]
    write_atomic(path, "".join(lines).encode("utf-8"))
