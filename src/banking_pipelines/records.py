"""Helpers for raw records: a line of text in, plain Python values out."""


def parse_csv_line(line: str) -> list[str]:
    """Split one line of comma-separated text into its fields."""
    return line.strip().split(",")


def to_record(header: list[str], values: list[str]) -> dict[str, str]:
    """Pair each column name in the header with the value in the same position."""
    return dict(zip(header, values, strict=True))


def field_or_none(record: dict[str, str], name: str) -> str | None:
    """Return the named field, or None if the record does not have it."""
    return record.get(name)


def unique_sorted(codes: list[str]) -> list[str]:
    """Return each code once, in alphabetical order."""
    return sorted(set(codes))


def describe_rate(currency: str, rate: float) -> str:
    """Describe an ECB reference rate, such as 1 EUR = 1.0812 USD."""
    return f"1 EUR = {rate:.4f} {currency}"


def date_range(dates: list[str]) -> tuple[str, str]:
    """Return the earliest and the latest of some ISO 8601 dates."""
    ordered = sorted(dates)
    return ordered[0], ordered[-1]
