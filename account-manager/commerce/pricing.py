"""Order pricing on top of the existing exact money engine.

All money is integer minor units (accountmanager.money). Quantities are exact
decimals (up to 3 places); a line amount is quantity x unit price rounded half
up to the currency's minor unit, the same rule `money.convert` uses.

Profit is only calculated when every line has a known unit cost; otherwise it
is ``None`` (unknown) and reports exclude it instead of guessing.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from accountmanager.errors import ValidationError
from accountmanager.money import format_amount, parse_amount, to_plain

QTY_DECIMALS = 3
MAX_ITEMS = 500


def parse_quantity(value) -> str:
    """Canonical positive quantity string, e.g. '2' or '1.5'."""
    if isinstance(value, bool) or value is None:
        raise ValidationError("err_c_qty_invalid", value=str(value))
    try:
        q = Decimal(str(value).strip().replace(",", ""))
    except InvalidOperation:
        raise ValidationError("err_c_qty_invalid", value=str(value)) from None
    if not q.is_finite() or q <= 0 or q > Decimal("1000000000"):
        raise ValidationError("err_c_qty_invalid", value=str(value))
    if q != q.quantize(Decimal(1).scaleb(-QTY_DECIMALS)):
        raise ValidationError("err_c_qty_invalid", value=str(value))
    q = q.normalize()
    text = format(q, "f")
    return text


def _times(qty: str, minor: int) -> int:
    v = Decimal(qty) * Decimal(int(minor))
    return int(v.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def money_in(value, decimals: int, *, allow_none: bool = False, field: str = "") -> int | None:
    """Accept an int (already minor units) or a user string ('12.50')."""
    if value is None or value == "":
        if allow_none:
            return None
        return 0
    if isinstance(value, int) and not isinstance(value, bool):
        if value < 0:
            raise ValidationError("err_amount_negative", value=str(value))
        return value
    return parse_amount(value, decimals)


def calc_line(item: dict) -> dict:
    qty = parse_quantity(item.get("quantity", "1"))
    price = int(item.get("unit_price_minor") or 0)
    cost = item.get("unit_cost_minor")
    disc = int(item.get("discount_minor") or 0)
    gross = _times(qty, price)
    if disc > gross:
        raise ValidationError("err_c_discount_too_large")
    out = {"quantity": qty, "gross_minor": gross, "discount_minor": disc,
           "net_minor": gross - disc,
           "cost_minor": None if cost is None else _times(qty, int(cost))}
    return out


def calculate(order: dict) -> dict:
    """Totals of an order dict with ``items`` and order-level amounts.

    Returns subtotal, item discounts, order discount, shipping, fees, total,
    cost (None if any cost unknown) and profit (None if cost unknown).
    profit = total - shipping - cost  (shipping is passed through to the courier).
    """
    items = order.get("items") or []
    lines = [calc_line(i) for i in items]
    subtotal = sum(line["gross_minor"] for line in lines)
    item_disc = sum(line["discount_minor"] for line in lines)
    net_items = subtotal - item_disc
    disc = int(order.get("discount_minor") or 0)
    ship = int(order.get("shipping_minor") or 0)
    fees = int(order.get("fees_minor") or 0)
    if disc > net_items:
        raise ValidationError("err_c_discount_too_large")
    total = net_items - disc + ship + fees
    costs = [line["cost_minor"] for line in lines]
    cost = None if (not lines or any(c is None for c in costs)) else sum(costs)
    profit = None if cost is None else total - ship - cost
    return {"lines": lines, "subtotal_minor": subtotal, "items_discount_minor": item_disc,
            "discount_minor": disc, "shipping_minor": ship, "fees_minor": fees,
            "total_minor": total, "cost_minor": cost, "profit_minor": profit}


def payment_state(total_minor: int, payments: list[dict]) -> dict:
    """Paid, refunded, balance and status from payment events of one order."""
    paid = sum(int(p["amount_minor"]) for p in payments if p.get("kind") == "payment")
    refunded = sum(int(p["amount_minor"]) for p in payments if p.get("kind") == "refund")
    net = paid - refunded
    balance = total_minor - net
    if refunded and net <= 0 and paid:
        status = "refunded"
    elif net <= 0:
        status = "unpaid"
    elif net < total_minor:
        status = "partial"
    elif net == total_minor:
        status = "paid"
    else:
        status = "overpaid"
    if total_minor == 0 and not paid:
        status = "paid"
    return {"paid_minor": paid, "refunded_minor": refunded, "net_paid_minor": net,
            "balance_minor": balance, "payment_status": status}


def fmt(minor, decimals: int, code: str = "") -> str:
    if minor is None:
        return "-"
    return format_amount(int(minor), decimals, code=code)


def plain(minor, decimals: int) -> str:
    return "" if minor is None else to_plain(int(minor), decimals)
