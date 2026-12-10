"""Parse money and dates from bank exports into exact integer minor units."""

from __future__ import annotations

from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

EXPONENT = {"INR": 2, "EUR": 2, "USD": 2, "GBP": 2}
_STRIP = ("INR", "EUR", "Rs.", "Rs", "₹", "€", " ", " ", " ")


def parse_decimal(value, decimal_comma: bool = False) -> Decimal | None:
    """'1,250.50' -> 1250.50; with decimal_comma, '1 250,50' -> 1250.50. Blank -> None."""
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, (int, float)):
        return Decimal(str(value))
    s = str(value).strip()
    for token in _STRIP:
        s = s.replace(token, "")
    if s in {"", "-", "--"}:
        return None
    negative = False
    if s.startswith("(") and s.endswith(")"):
        negative, s = True, s[1:-1]
    s = s.replace(".", "").replace(",", ".") if decimal_comma else s.replace(",", "")
    try:
        d = Decimal(s)
    except InvalidOperation:
        return None
    return -d if negative else d


def to_minor(amount: Decimal | int, currency: str) -> int:
    exp = EXPONENT.get(currency.upper(), 2)
    return int((Decimal(amount) * (10**exp)).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def parse_date(value, formats: tuple[str, ...]) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if value is None:
        return None
    s = " ".join(str(value).split())
    if not s:
        return None
    for fmt in formats:
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None
