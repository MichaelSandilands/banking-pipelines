"""Read ECB reference rates from the Data Portal's CSV format."""

import csv
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

from banking_pipelines.money import parse_amount


@dataclass(frozen=True)
class EcbRate:
    """One ECB reference rate: 1 EUR = rate units of currency, on rate_date."""

    currency: str
    rate_date: date
    rate: Decimal


def read_ecb_rates(path: Path) -> list[EcbRate]:
    """Read every rate in an ECB Data Portal CSV file, in file order."""
    with path.open(encoding="utf-8", newline="") as file:
        return [
            EcbRate(
                currency=row["CURRENCY"],
                rate_date=date.fromisoformat(row["TIME_PERIOD"]),
                rate=parse_amount(row["OBS_VALUE"]),
            )
            for row in csv.DictReader(file)
        ]
