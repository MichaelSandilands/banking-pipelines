"""Money as Decimal: read it exactly, round it as its currency needs, convert it."""

from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation

# Decimal places of each currency's minor unit, from ISO 4217 (EUR has cents: 2).
MINOR_UNITS = {"CHF": 2, "EUR": 2, "GBP": 2, "JPY": 0, "KWD": 3, "USD": 2}


def parse_amount(text: str) -> Decimal:
    """Read text such as "1234.50" as an exact Decimal.

    Raises:
        ValueError: if the text is not a finite number.
    """
    try:
        amount = Decimal(text)
    except InvalidOperation:
        raise ValueError(f"not an amount: {text!r}") from None
    if not amount.is_finite():
        raise ValueError(f"not an amount: {text!r}")
    return amount


def round_money(amount: Decimal, currency: str) -> Decimal:
    """Round an amount to its currency's minor unit, half to even."""
    step = Decimal(10) ** -MINOR_UNITS[currency]
    return amount.quantize(step, rounding=ROUND_HALF_EVEN)


def convert_from_eur(amount_eur: Decimal, rate: Decimal, currency: str) -> Decimal:
    """Convert euros at an ECB reference rate (1 EUR = rate), rounded for the currency."""
    return round_money(amount_eur * rate, currency)


def to_minor_units(amount: Decimal, currency: str) -> int:
    """Express an amount in its currency's smallest unit, such as cents, as an integer."""
    return int(round_money(amount, currency).scaleb(MINOR_UNITS[currency]))
