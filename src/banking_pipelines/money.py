"""Money as Decimal: read it exactly, round it as its currency needs, convert it."""

from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation

# Decimal places of each currency's minor unit (EUR has cents: 2), for the euro and every
# currency the ECB publishes a reference rate for (tests/fixtures/ecb/ecb_eurofxref-daily.xml),
# plus KWD. Source: ISO 4217 List One, published 2026-09-17 by SIX, the maintenance agency:
# https://www.six-group.com/dam/download/financial-information/data-center/iso-currrency/lists/list-one.xml
MINOR_UNITS = {
    "AUD": 2,
    "BRL": 2,
    "CAD": 2,
    "CHF": 2,
    "CNY": 2,
    "CZK": 2,
    "DKK": 2,
    "EUR": 2,
    "GBP": 2,
    "HKD": 2,
    "HUF": 2,
    "IDR": 2,
    "ILS": 2,
    "INR": 2,
    "ISK": 0,
    "JPY": 0,
    "KRW": 0,
    "KWD": 3,
    "MXN": 2,
    "MYR": 2,
    "NOK": 2,
    "NZD": 2,
    "PHP": 2,
    "PLN": 2,
    "RON": 2,
    "SEK": 2,
    "SGD": 2,
    "THB": 2,
    "TRY": 2,
    "USD": 2,
    "ZAR": 2,
}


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
