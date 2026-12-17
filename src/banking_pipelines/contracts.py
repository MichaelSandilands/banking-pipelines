"""Data contracts: what a valid record looks like, checked by pydantic."""

import re
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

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
