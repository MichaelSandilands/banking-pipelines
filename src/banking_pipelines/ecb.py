"""Read ECB reference rates: the Data Portal's CSV format and the daily XML file."""

import csv
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

from banking_pipelines.money import parse_amount
from banking_pipelines.xml_safe import parse_xml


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


ECB_XML_NAMESPACES = {"e": "http://www.ecb.int/vocabulary/2002-08-01/eurofxref"}


def read_ecb_daily_xml(path: Path) -> list[EcbRate]:
    """Read every rate in the ECB's daily reference rates XML file, in file order."""
    root = parse_xml(path.read_bytes())
    rates = []
    for day in root.iterfind(".//e:Cube[@time]", ECB_XML_NAMESPACES):
        rate_date = date.fromisoformat(day.attrib["time"])
        for cube in day.iterfind("e:Cube", ECB_XML_NAMESPACES):
            rates.append(
                EcbRate(
                    cube.attrib["currency"],
                    rate_date,
                    parse_amount(cube.attrib["rate"]),
                )
            )
    return rates
