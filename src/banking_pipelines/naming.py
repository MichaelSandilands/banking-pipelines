"""Names for the files the pipeline lands."""


def raw_file_name(source: str, business_date: str) -> str:
    """Return the file name for one source's raw data on one business date."""
    return f"{source}_{business_date}.txt"


def is_currency_code(code: str) -> bool:
    """Return True if code looks like an ISO 4217 currency code, such as EUR."""
    return len(code) == 3 and code.isalpha() and code.isupper()
