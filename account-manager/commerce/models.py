"""Shared record models and validation for customers, products, orders,
payments and currencies. The same rules run on the client (to show the
result offline) and on the server (authoritative)."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import date, datetime

from accountmanager.errors import ValidationError

from . import pricing

ENTITIES = ("currencies", "customers", "products", "orders", "payments")
ORDER_STATUSES = ("draft", "confirmed", "processing", "shipped", "completed", "cancelled")
PAYMENT_KINDS = ("payment", "refund")
PAYMENT_METHODS = ("cash", "transfer", "promptpay", "card", "cod", "other")
PAYMENT_STATUSES = ("unpaid", "partial", "paid", "overpaid", "refunded")
# fields the client may never set; the server owns them
SERVER_FIELDS = {"code", "erased", "created_at", "created_by", "updated_at", "updated_by"}
CUSTOMER_PII = ("name", "phone", "email", "address", "line_id", "notes")
ERASED = "[erased]"
MAX_TEXT = 2000
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
CODE_RE = re.compile(r"^[A-Z][A-Z0-9]{1,7}$")
CODE_PREFIX = {"customers": "C", "orders": "SO", "payments": "PM", "products": "P"}


def new_id() -> str:
    return str(uuid.uuid4())


def valid_id(entity: str, rid: str) -> bool:
    if entity == "currencies":
        return bool(CODE_RE.match(str(rid)))
    try:
        return str(uuid.UUID(str(rid))) == str(rid).lower()
    except (ValueError, AttributeError):
        return False


def canonical(data: dict) -> str:
    return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def record_hash(data: dict) -> str:
    return hashlib.sha256(canonical(data).encode("utf-8")).hexdigest()


def _text(v, field: str, required: bool = False, limit: int = MAX_TEXT) -> str:
    if v is None:
        v = ""
    if not isinstance(v, (str, int)) or isinstance(v, bool):
        raise ValidationError("err_c_field_invalid", field=field)
    v = str(v).strip()
    if required and not v:
        raise ValidationError("err_required", field=field)
    if len(v) > limit:
        raise ValidationError("err_c_field_too_long", field=field)
    return v


def _minor(v, field: str, nullable: bool = False) -> int | None:
    if v is None or v == "":
        if nullable:
            return None
        return 0
    if isinstance(v, bool) or not isinstance(v, int):
        raise ValidationError("err_c_field_invalid", field=field)
    if v < 0 or v > 9_000_000_000_000_000:
        raise ValidationError("err_amount_negative" if v < 0 else "err_amount_too_large",
                              value=str(v))
    return v


def _bool(v) -> bool:
    if isinstance(v, bool):
        return v
    if v in (None, "", 0, "0", "false", "False"):
        return False
    if v in (1, "1", "true", "True"):
        return True
    raise ValidationError("err_c_field_invalid", field="bool")


def _date(v, field: str) -> str:
    if v in (None, ""):
        return date.today().isoformat()
    try:
        return date.fromisoformat(str(v)[:10]).isoformat()
    except ValueError:
        raise ValidationError("err_date_invalid", value=str(v)) from None


def _datetime(v, field: str) -> str:
    if v in (None, ""):
        return datetime.now().replace(microsecond=0).isoformat(timespec="minutes")
    text = str(v).strip().replace(" ", "T")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        raise ValidationError("err_date_invalid", value=str(v)) from None
    return dt.replace(tzinfo=None, second=0, microsecond=0).isoformat(timespec="minutes")


def _choice(v, field: str, choices, default: str) -> str:
    v = default if v in (None, "") else v
    if v not in choices:
        raise ValidationError("err_choice_invalid", field=field, value=str(v))
    return v


def _custom(v) -> dict:
    if v in (None, ""):
        return {}
    if not isinstance(v, dict) or len(v) > 50:
        raise ValidationError("err_c_field_invalid", field="custom")
    out = {}
    for k, val in v.items():
        k = _text(k, "custom", required=True, limit=60)
        out[k] = _text(val, k, limit=500)
    return out


def normalize(entity: str, patch: dict, existing: dict | None = None, *,
              currencies: dict | None = None, server: bool = False) -> dict:
    """Merge a client patch into the existing record and validate the result.

    ``currencies`` maps code -> {decimals, ...}. Server-owned fields in the
    patch are ignored unless ``server`` is set.
    """
    if entity not in ENTITIES:
        raise ValidationError("err_c_entity_invalid", entity=str(entity))
    if not isinstance(patch, dict):
        raise ValidationError("err_c_field_invalid", field="payload")
    patch = {k: v for k, v in patch.items() if server or k not in SERVER_FIELDS}
    rec = dict(existing or {})
    rec.update(patch)
    currencies = currencies or {}
    keep = {k: rec[k] for k in SERVER_FIELDS if k in rec}
    if entity == "currencies":
        out = {"name": _text(rec.get("name"), "name", True, 100),
               "symbol": _text(rec.get("symbol"), "symbol", limit=8),
               "decimals": rec.get("decimals", 2), "active": _bool(rec.get("active", True))}
        if not isinstance(out["decimals"], int) or isinstance(out["decimals"], bool) or \
                not 0 <= out["decimals"] <= 8:
            raise ValidationError("err_c_field_invalid", field="decimals")
        if existing and existing.get("decimals") != out["decimals"]:
            raise ValidationError("err_c_decimals_locked")
    elif entity == "customers":
        email = _text(rec.get("email"), "email", limit=200)
        if email and email != ERASED and not EMAIL_RE.match(email):
            raise ValidationError("err_c_email_invalid", value=email)
        out = {"name": _text(rec.get("name"), "name", True, 200),
               "phone": _text(rec.get("phone"), "phone", limit=60), "email": email,
               "address": _text(rec.get("address"), "address"),
               "line_id": _text(rec.get("line_id"), "line_id", limit=100),
               "notes": _text(rec.get("notes"), "notes"),
               "custom": _custom(rec.get("custom")),
               "registered_at": _date(rec.get("registered_at"), "registered_at"),
               "archived": _bool(rec.get("archived", False))}
    elif entity == "products":
        cur = _text(rec.get("currency") or "THB", "currency", True, 8)
        if currencies and cur not in currencies:
            raise ValidationError("err_currency_unknown", code=cur)
        vars_ = rec.get("variations") or []
        if not isinstance(vars_, list) or len(vars_) > 100:
            raise ValidationError("err_c_field_invalid", field="variations")
        out = {"name": _text(rec.get("name"), "name", True, 200),
               "sku": _text(rec.get("sku"), "sku", limit=100),
               "variations": [_text(x, "variations", True, 100) for x in vars_],
               "currency": cur,
               "unit_price_minor": _minor(rec.get("unit_price_minor"), "unit_price"),
               "unit_cost_minor": _minor(rec.get("unit_cost_minor"), "unit_cost", True),
               "active": _bool(rec.get("active", True)),
               "notes": _text(rec.get("notes"), "notes")}
    elif entity == "orders":
        cur = _text(rec.get("currency") or "THB", "currency", True, 8)
        if currencies and cur not in currencies:
            raise ValidationError("err_currency_unknown", code=cur)
        cid = _text(rec.get("customer_id"), "customer_id", True, 64)
        if not valid_id("customers", cid):
            raise ValidationError("err_c_field_invalid", field="customer_id")
        raw_items = rec.get("items") or []
        if not isinstance(raw_items, list) or not raw_items:
            raise ValidationError("err_c_items_required")
        if len(raw_items) > pricing.MAX_ITEMS:
            raise ValidationError("err_c_field_invalid", field="items")
        items = []
        for it in raw_items:
            if not isinstance(it, dict):
                raise ValidationError("err_c_field_invalid", field="items")
            pid = it.get("product_id") or None
            if pid is not None and not valid_id("products", str(pid)):
                raise ValidationError("err_c_field_invalid", field="product_id")
            items.append({
                "product_id": pid,
                "product_name": _text(it.get("product_name"), "product_name", True, 200),
                "variation": _text(it.get("variation"), "variation", limit=100),
                "quantity": pricing.parse_quantity(it.get("quantity", "1")),
                "unit_price_minor": _minor(it.get("unit_price_minor"), "unit_price"),
                "unit_cost_minor": _minor(it.get("unit_cost_minor"), "unit_cost", True),
                "discount_minor": _minor(it.get("discount_minor"), "discount")})
        out = {"customer_id": cid, "ordered_at": _datetime(rec.get("ordered_at"), "ordered_at"),
               "currency": cur, "items": items,
               "discount_minor": _minor(rec.get("discount_minor"), "discount"),
               "shipping_minor": _minor(rec.get("shipping_minor"), "shipping"),
               "fees_minor": _minor(rec.get("fees_minor"), "fees"),
               "payment_method": _choice(rec.get("payment_method"), "payment_method",
                                         PAYMENT_METHODS, "cash"),
               "status": _choice(rec.get("status"), "status", ORDER_STATUSES, "confirmed"),
               "notes": _text(rec.get("notes"), "notes"),
               "source": _text(rec.get("source"), "source", limit=40),
               "calc_ref": _text(rec.get("calc_ref"), "calc_ref", limit=64)}
        totals = pricing.calculate(out)
        for k in ("subtotal_minor", "items_discount_minor", "total_minor", "cost_minor",
                  "profit_minor"):
            out[k] = totals[k]
    else:  # payments: immutable events
        if existing is not None:
            raise ValidationError("err_c_payment_immutable")
        oid = _text(rec.get("order_id"), "order_id", True, 64)
        if not valid_id("orders", oid):
            raise ValidationError("err_c_field_invalid", field="order_id")
        amount = _minor(rec.get("amount_minor"), "amount")
        if not amount:
            raise ValidationError("err_amount_zero")
        out = {"order_id": oid, "kind": _choice(rec.get("kind"), "kind", PAYMENT_KINDS, "payment"),
               "amount_minor": amount,
               "currency": _text(rec.get("currency") or "THB", "currency", True, 8),
               "method": _choice(rec.get("method"), "method", PAYMENT_METHODS, "cash"),
               "paid_at": _datetime(rec.get("paid_at"), "paid_at"),
               "reference": _text(rec.get("reference"), "reference", limit=200),
               "notes": _text(rec.get("notes"), "notes")}
    out.update(keep)
    if server:
        for k in SERVER_FIELDS:
            if k in patch:
                out[k] = patch[k]
    return out


def erase_customer(data: dict) -> dict:
    """Privacy erasure: personal fields are replaced, orders stay for accounting."""
    out = dict(data)
    for k in CUSTOMER_PII:
        out[k] = ERASED if k == "name" else ""
    out["custom"] = {}
    out["archived"] = True
    out["erased"] = True
    return out
