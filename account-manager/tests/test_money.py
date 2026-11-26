from decimal import Decimal

import pytest

from accountmanager.errors import AppError
from accountmanager.money import (CurrencyTotals, convert, format_amount, parse_amount,
                                  parse_rate, to_plain)


@pytest.mark.parametrize("text,dec,expected", [
    ("1234.56", 2, 123456), ("1,234.50", 2, 123450), ("฿10", 2, 1000), ("0.1", 2, 10),
    ("100", 0, 100), (" 7.00 ", 2, 700), (5, 2, 500), ("0.00000001", 8, 1),
])
def test_parse_exact(text, dec, expected):
    assert parse_amount(text, dec) == expected


def test_float_is_not_rounded_silently():
    # 0.1 + 0.2 style float noise must not leak in
    assert parse_amount(0.1, 2) == 10
    with pytest.raises(AppError) as e:
        parse_amount(0.1 + 0.2, 2)
    assert e.value.key == "err_amount_precision"


@pytest.mark.parametrize("bad", ["abc", "", "1.2.3", "NaN", "Infinity", None, True])
def test_parse_invalid(bad):
    with pytest.raises(AppError):
        parse_amount(bad, 2)


def test_precision_rejected_not_rounded():
    with pytest.raises(AppError) as e:
        parse_amount("10.005", 2)
    assert e.value.key == "err_amount_precision"
    with pytest.raises(AppError):
        parse_amount("1.5", 0)


def test_negative_rules():
    with pytest.raises(AppError):
        parse_amount("-5", 2)
    assert parse_amount("-5", 2, allow_negative=True) == -500


def test_format_and_plain():
    assert format_amount(123456, 2, code="THB") == "1,234.56 THB"
    assert format_amount(-5, 2) == "-0.05"
    assert format_amount(1000, 0, symbol="¥") == "¥1,000"
    assert to_plain(123450, 2) == "1234.50"


def test_sum_is_exact():
    # classic float failure: 0.1 * 3 != 0.3
    total = sum(parse_amount("0.10", 2) for _ in range(3))
    assert total == parse_amount("0.30", 2)


def test_convert_explicit_rate():
    assert convert(10000, 2, 2, Decimal("35.5")) == 355000      # 100 USD -> 3550 THB
    assert convert(100, 2, 0, Decimal("150.123")) == 150         # 1 USD -> 150 JPY (half up)
    assert convert(1, 2, 2, Decimal("0.5")) == 1                 # 0.005 -> 0.01 half up
    with pytest.raises(AppError):
        parse_rate("0")
    with pytest.raises(AppError):
        parse_rate("x")


def test_currency_totals_never_mix():
    t = CurrencyTotals()
    t.add("THB", 100)
    t.add("USD", 5)
    t.add("THB", 1)
    assert t.as_dict() == {"THB": 101, "USD": 5}
