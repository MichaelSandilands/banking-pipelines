"""Names for the files the pipeline lands."""


def raw_file_name(source: str, business_date: str) -> str:
    """Return the file name for one source's raw data on one business date."""
    return f"{source}_{business_date}.csv"
