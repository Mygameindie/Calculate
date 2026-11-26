"""Exact money arithmetic.

Amounts are stored as integers in the currency's minor unit (e.g. satang for
THB, cents for USD). Parsing never silently rounds: input with more decimals
than the currency allows is rejected. Converting between currencies only
happens with an explicit, user-provided rate.
"""

from __future__ import annotations

from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from .errors import AppError

MAX_DECIMALS = 8


def parse_amount(value, decimals: int, *, allow_negative: bool = False,
                 allow_zero: bool = True) -> int:
    """Parse a user/automation supplied amount into integer minor units."""
    if isinstance(value, bool) or value is None:
        raise AppError("err_amount_invalid", value=str(value))
    if isinstance(value, float):
        # floats are never exact; go through their shortest repr
        value = repr(value)
    if isinstance(value, int):
        dec = Decimal(value)
    else:
        text = str(value).strip().replace(",", "").replace("_", "").replace(" ", "")
        for sym in ("฿", "$", "€", "£", "¥"):
            text = text.replace(sym, "")
        if not text:
            raise AppError("err_amount_invalid", value=str(value))
        try:
            dec = Decimal(text)
        except InvalidOperation:
            raise AppError("err_amount_invalid", value=str(value)) from None
    if not dec.is_finite():
        raise AppError("err_amount_invalid", value=str(value))
    scaled = dec.scaleb(decimals)
    if scaled != scaled.to_integral_value():
        raise AppError("err_amount_precision", value=str(value), decimals=decimals)
    minor = int(scaled)
    if minor < 0 and not allow_negative:
        raise AppError("err_amount_negative", value=str(value))
    if minor == 0 and not allow_zero:
        raise AppError("err_amount_zero")
    if abs(minor) > 9_000_000_000_000_000:
        raise AppError("err_amount_too_large", value=str(value))
    return minor


def to_decimal(minor: int, decimals: int) -> Decimal:
    return Decimal(int(minor)).scaleb(-decimals)


def to_plain(minor: int, decimals: int) -> str:
    """Machine-readable string, e.g. '1234.50'."""
    d = to_decimal(minor, decimals)
    return f"{d:.{decimals}f}"


def format_amount(minor: int, decimals: int, symbol: str = "", code: str = "") -> str:
    d = to_decimal(minor, decimals)
    sign = "-" if d < 0 else ""
    body = f"{abs(d):,.{decimals}f}"
    if symbol:
        return f"{sign}{symbol}{body}"
    if code:
        return f"{sign}{body} {code}"
    return f"{sign}{body}"


def parse_rate(value) -> Decimal:
    try:
        rate = Decimal(str(value).strip())
    except InvalidOperation:
        raise AppError("err_rate_invalid", value=str(value)) from None
    if not rate.is_finite() or rate <= 0:
        raise AppError("err_rate_invalid", value=str(value))
    return rate


def convert(minor: int, src_decimals: int, dst_decimals: int, rate: Decimal) -> int:
    """Convert with an explicit rate (1 unit src = rate units dst)."""
    value = to_decimal(minor, src_decimals) * rate
    q = Decimal(1).scaleb(-dst_decimals)
    return int(value.quantize(q, rounding=ROUND_HALF_UP).scaleb(dst_decimals))


class CurrencyTotals:
    """Per-currency accumulator. Never mixes currencies."""

    def __init__(self):
        self._t: dict[str, int] = defaultdict(int)

    def add(self, currency: str, minor: int) -> None:
        self._t[currency] += int(minor)

    def get(self, currency: str) -> int:
        return self._t.get(currency, 0)

    def currencies(self) -> list[str]:
        return sorted(self._t)

    def as_dict(self) -> dict[str, int]:
        return dict(sorted(self._t.items()))
