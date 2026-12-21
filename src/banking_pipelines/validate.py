"""Check raw records, and keep the ones that fail together with their reasons."""

import math

from banking_pipelines.naming import is_currency_code

type Record = dict[str, str]
type Rejected = tuple[Record, str]

REQUIRED_FIELDS = ("date", "currency", "rate")


class RecordError(ValueError):
    """A record that breaks one of the rules."""


def check_record(record: Record) -> None:
    """Raise RecordError if the record breaks a rule. Return None if it is fine."""
    for field in REQUIRED_FIELDS:
        if not record.get(field):
            raise RecordError(f"missing {field}")
    if not is_currency_code(record["currency"]):
        raise RecordError(f"bad currency {record['currency']!r}")
    try:
        rate = float(record["rate"])
    except ValueError:
        raise RecordError(f"rate is not a number: {record['rate']!r}") from None
    if not math.isfinite(rate):
        raise RecordError(f"rate is not a finite number: {record['rate']!r}")
    if rate <= 0:
        raise RecordError(f"rate must be above zero: {record['rate']}")


def split_good_bad(records: list[Record]) -> tuple[list[Record], list[Rejected]]:
    """Split records into good ones and bad ones, keeping each bad one's reason."""
    good: list[Record] = []
    bad: list[Rejected] = []
    for record in records:
        try:
            check_record(record)
        except RecordError as error:
            bad.append((record, str(error)))
        else:
            good.append(record)
    return good, bad


def count_by_currency(records: list[Record]) -> dict[str, int]:
    """Count the records for each currency."""
    counts: dict[str, int] = {}
    for record in records:
        currency = record["currency"]
        counts[currency] = counts.get(currency, 0) + 1
    return counts


def sort_records(records: list[Record]) -> list[Record]:
    """Sort records by date, then by currency, so the order never depends on the input."""
    return sorted(records, key=lambda record: (record["date"], record["currency"]))


def rates_by_currency(records: list[Record]) -> dict[str, str]:
    """Map each currency to its rate."""
    return {record["currency"]: record["rate"] for record in records}
