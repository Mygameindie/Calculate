"""Customer totals, dashboard metrics and report rows.

Pure functions over a :class:`Dataset` (records with their ``id``), so the
Customer Manager, the Calculate App and the server all derive the same
numbers. Money is always grouped per currency and never mixed. Cancelled and
draft orders are not sales. Profit sums only orders with known cost.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from .pricing import _times, payment_state

NOT_SALES = {"cancelled", "draft"}


@dataclass
class Dataset:
    customers: dict = field(default_factory=dict)
    products: dict = field(default_factory=dict)
    orders: dict = field(default_factory=dict)
    payments: dict = field(default_factory=dict)
    currencies: dict = field(default_factory=dict)

    @classmethod
    def from_records(cls, records: dict[str, list[dict]]) -> "Dataset":
        ds = cls()
        for ent, rows in records.items():
            setattr(ds, ent, {r["id"]: r for r in rows})
        return ds

    def payments_of(self, order_id: str) -> list[dict]:
        idx = getattr(self, "_pidx", None)
        if idx is None:
            idx = defaultdict(list)
            for p in self.payments.values():
                idx[p["order_id"]].append(p)
            self._pidx = idx
        return sorted(idx.get(order_id, []), key=lambda p: p.get("paid_at", ""))

    def order_state(self, order: dict) -> dict:
        return payment_state(order["total_minor"], self.payments_of(order["id"]))

    def decimals(self, code: str) -> int:
        c = self.currencies.get(code)
        return int(c["decimals"]) if c else 2


def _day(text: str) -> str:
    return (text or "")[:10]


def in_range(text: str, date_from: str | None, date_to: str | None) -> bool:
    d = _day(text)
    if date_from and d < date_from:
        return False
    if date_to and d > date_to:
        return False
    return True


def is_sale(order: dict) -> bool:
    return order.get("status") not in NOT_SALES


def order_rows(ds: Dataset) -> list[dict]:
    """Orders with customer name and payment state, newest first."""
    out = []
    for o in ds.orders.values():
        c = ds.customers.get(o["customer_id"], {})
        row = dict(o)
        row.update(ds.order_state(o))
        row["customer_name"] = c.get("name", "?")
        row["customer_code"] = c.get("code", "")
        out.append(row)
    out.sort(key=lambda r: r.get("ordered_at", ""), reverse=True)
    return out


def customer_stats(ds: Dataset, customer_id: str) -> dict:
    """Order history, total spent, outstanding and last purchase of one
    customer, per currency. "spent" = net amount paid (payments - refunds)."""
    orders = [o for o in ds.orders.values() if o["customer_id"] == customer_id]
    billed, spent, outstanding = defaultdict(int), defaultdict(int), defaultdict(int)
    last = ""
    count = 0
    for o in orders:
        st = ds.order_state(o)
        spent[o["currency"]] += st["net_paid_minor"]
        if not is_sale(o):
            continue
        count += 1
        billed[o["currency"]] += o["total_minor"]
        if st["balance_minor"] > 0:
            outstanding[o["currency"]] += st["balance_minor"]
        last = max(last, o.get("ordered_at", ""))
    return {"orders": sorted(orders, key=lambda o: o.get("ordered_at", ""), reverse=True),
            "order_count": count, "billed": dict(billed),
            "spent": {k: v for k, v in spent.items() if v},
            "outstanding": {k: v for k, v in outstanding.items() if v},
            "last_purchase": last[:10]}


def customer_rows(ds: Dataset, search: str = "", archived: bool | None = False) -> list[dict]:
    s = search.strip().lower()
    out = []
    for c in ds.customers.values():
        if archived is not None and bool(c.get("archived")) != archived:
            continue
        if s and not any(s in str(c.get(k, "")).lower() for k in
                         ("code", "name", "phone", "email", "line_id", "address", "notes")) \
                and not any(s in str(v).lower() for v in (c.get("custom") or {}).values()):
            continue
        st = customer_stats(ds, c["id"])
        row = dict(c)
        row.update({k: st[k] for k in ("order_count", "billed", "spent", "outstanding",
                                       "last_purchase")})
        out.append(row)
    out.sort(key=lambda r: (r.get("code") or "~", r.get("name", "")))
    return out


def filter_orders(ds: Dataset, *, search: str = "", customer_id: str | None = None,
                  product: str = "", date_from: str | None = None, date_to: str | None = None,
                  status: str = "", payment_status: str = "", min_total: int | None = None,
                  max_total: int | None = None, currency: str = "") -> list[dict]:
    s = search.strip().lower()
    p = product.strip().lower()
    out = []
    for r in order_rows(ds):
        if customer_id and r["customer_id"] != customer_id:
            continue
        if currency and r["currency"] != currency:
            continue
        if status and r.get("status") != status:
            continue
        if payment_status and r["payment_status"] != payment_status:
            continue
        if not in_range(r.get("ordered_at", ""), date_from, date_to):
            continue
        if min_total is not None and r["total_minor"] < min_total:
            continue
        if max_total is not None and r["total_minor"] > max_total:
            continue
        if p and not any(p in (i["product_name"] + " " + i.get("variation", "")).lower()
                         for i in r["items"]):
            continue
        if s and not (s in (r.get("code") or "").lower() or s in r["id"] or
                      s in r["customer_name"].lower() or s in (r.get("notes") or "").lower()):
            continue
        out.append(r)
    return out


def _bucket(day: str, gran: str) -> str:
    d = date.fromisoformat(day)
    if gran == "day":
        return d.isoformat()
    if gran == "week":
        y, w, _ = d.isocalendar()
        return f"{y}-W{w:02d}"
    if gran == "month":
        return d.strftime("%Y-%m")
    return str(d.year)


def period_bounds(today: date | None = None) -> dict[str, tuple[str, str]]:
    t = today or date.today()
    week0 = t - timedelta(days=t.weekday())
    month0 = t.replace(day=1)
    return {"daily": (t.isoformat(), t.isoformat()),
            "weekly": (week0.isoformat(), (week0 + timedelta(days=6)).isoformat()),
            "monthly": (month0.isoformat(), t.isoformat()),
            "yearly": (t.replace(month=1, day=1).isoformat(), t.isoformat())}


def dashboard(ds: Dataset, currency: str, date_from: str | None = None,
              date_to: str | None = None, customer_id: str | None = None,
              granularity: str = "month", today: date | None = None, top: int = 10) -> dict:
    """All dashboard figures for one currency and an optional date/customer filter."""
    sales = [o for o in ds.orders.values() if o["currency"] == currency and is_sale(o)
             and (not customer_id or o["customer_id"] == customer_id)]
    in_period = [o for o in sales if in_range(o.get("ordered_at", ""), date_from, date_to)]
    revenue = sum(o["total_minor"] for o in in_period)
    known = [o for o in in_period if o.get("profit_minor") is not None]
    profit = sum(o["profit_minor"] for o in known)
    outstanding = 0
    for o in sales:
        b = ds.order_state(o)["balance_minor"]
        if b > 0:
            outstanding += b
    refunds = sum(p["amount_minor"] for p in ds.payments.values()
                  if p["kind"] == "refund" and p["currency"] == currency
                  and in_range(p.get("paid_at", ""), date_from, date_to)
                  and (not customer_id or ds.orders.get(p["order_id"], {}).get("customer_id")
                       == customer_id))
    received = sum(p["amount_minor"] for p in ds.payments.values()
                   if p["kind"] == "payment" and p["currency"] == currency
                   and in_range(p.get("paid_at", ""), date_from, date_to)
                   and (not customer_id or ds.orders.get(p["order_id"], {}).get("customer_id")
                        == customer_id))
    # customers
    customers = [c for c in ds.customers.values() if not customer_id or c["id"] == customer_id]
    new_c = [c for c in customers if in_range(c.get("registered_at", ""), date_from, date_to)]
    first_order: dict[str, str] = {}
    for o in ds.orders.values():
        if is_sale(o):
            d = _day(o.get("ordered_at", ""))
            if o["customer_id"] not in first_order or d < first_order[o["customer_id"]]:
                first_order[o["customer_id"]] = d
    buyers = {o["customer_id"] for o in in_period}
    returning = {c for c in buyers if date_from and first_order.get(c, "9999") < date_from} \
        if date_from else {c for c in buyers
                           if sum(1 for o in sales if o["customer_id"] == c) > 1}
    # products and customers ranking
    prod_qty, prod_rev = defaultdict(float), defaultdict(int)
    for o in in_period:
        for it in o["items"]:
            key = it["product_name"] + (f" ({it['variation']})" if it.get("variation") else "")
            prod_qty[key] += float(it["quantity"])
            gross = _times(it["quantity"], it["unit_price_minor"])
            prod_rev[key] += gross - it.get("discount_minor", 0)
    best = sorted(prod_qty, key=lambda k: (-prod_qty[k], -prod_rev[k]))[:top]
    cust_rev = defaultdict(int)
    for o in in_period:
        cust_rev[o["customer_id"]] += o["total_minor"]
    top_c = sorted(cust_rev, key=lambda k: -cust_rev[k])[:top]
    # trend and status distribution
    trend = defaultdict(lambda: {"revenue": 0, "profit": 0, "orders": 0})
    for o in in_period:
        b = trend[_bucket(_day(o["ordered_at"]), granularity)]
        b["revenue"] += o["total_minor"]
        b["orders"] += 1
        if o.get("profit_minor") is not None:
            b["profit"] += o["profit_minor"]
    status = defaultdict(int)
    for o in ds.orders.values():
        if o["currency"] == currency and in_range(o.get("ordered_at", ""), date_from, date_to) \
                and (not customer_id or o["customer_id"] == customer_id):
            status[o.get("status", "")] += 1
    periods = {}
    for key, (s, e) in period_bounds(today).items():
        periods[key] = sum(o["total_minor"] for o in sales if in_range(o["ordered_at"], s, e))
    return {
        "currency": currency, "decimals": ds.decimals(currency),
        "total_customers": len(customers), "new_customers": len(new_c),
        "returning_customers": len(returning), "total_orders": len(in_period),
        "revenue": revenue, "refunds": refunds, "net_revenue": revenue - refunds,
        "received": received,
        "profit": profit, "profit_known_orders": len(known), "outstanding": outstanding,
        "average_order_value": (revenue // len(in_period)) if in_period else 0,
        "periods": periods,
        "best_products": [{"name": k, "quantity": prod_qty[k], "revenue": prod_rev[k]}
                          for k in best],
        "top_customers": [{"customer_id": k,
                           "name": ds.customers.get(k, {}).get("name", "?"),
                           "revenue": cust_rev[k]} for k in top_c],
        "trend": [dict(bucket=k, **v) for k, v in sorted(trend.items())],
        "status_distribution": dict(sorted(status.items())),
    }


def currencies_in_use(ds: Dataset) -> list[str]:
    used = {o["currency"] for o in ds.orders.values()}
    return sorted(used) or ["THB"]


# ------------------------------------------------------------------ reports
REPORTS = ("sales", "profit", "outstanding", "customer_purchases", "products", "payments")


def report(ds: Dataset, kind: str, *, currency: str = "", date_from: str | None = None,
           date_to: str | None = None, customer_id: str | None = None) -> dict:
    """Tabular report: {"title_key", "columns": [...], "rows": [[...]], "money": {col}}.
    Money cells are minor units with the row currency in column 'currency'."""
    orders = filter_orders(ds, customer_id=customer_id, date_from=date_from, date_to=date_to,
                           currency=currency)
    if kind == "sales":
        cols = ["code", "ordered_at", "customer", "status", "currency", "total",
                "net_paid", "balance", "payment_status"]
        rows = [[o.get("code") or o["id"][:8], o["ordered_at"], o["customer_name"],
                 o["status"], o["currency"], o["total_minor"], o["net_paid_minor"],
                 o["balance_minor"], o["payment_status"]] for o in orders if is_sale(o)]
        money = {"total", "net_paid", "balance"}
    elif kind == "profit":
        cols = ["code", "ordered_at", "customer", "currency", "total", "shipping", "cost",
                "profit"]
        rows = [[o.get("code") or o["id"][:8], o["ordered_at"], o["customer_name"],
                 o["currency"], o["total_minor"], o["shipping_minor"], o.get("cost_minor"),
                 o.get("profit_minor")] for o in orders if is_sale(o)]
        money = {"total", "shipping", "cost", "profit"}
    elif kind == "outstanding":
        cols = ["code", "ordered_at", "customer", "phone", "currency", "total", "net_paid",
                "balance"]
        rows = [[o.get("code") or o["id"][:8], o["ordered_at"], o["customer_name"],
                 ds.customers.get(o["customer_id"], {}).get("phone", ""), o["currency"],
                 o["total_minor"], o["net_paid_minor"], o["balance_minor"]]
                for o in orders if is_sale(o) and o["balance_minor"] > 0]
        money = {"total", "net_paid", "balance"}
    elif kind == "customer_purchases":
        cols = ["customer_code", "customer", "currency", "orders", "billed", "spent",
                "outstanding", "last_purchase"]
        agg: dict = {}
        for o in orders:
            if not is_sale(o):
                continue
            k = (o["customer_id"], o["currency"])
            a = agg.setdefault(k, [o["customer_code"], o["customer_name"], o["currency"], 0, 0,
                                   0, 0, ""])
            a[3] += 1
            a[4] += o["total_minor"]
            a[5] += o["net_paid_minor"]
            a[6] += max(0, o["balance_minor"])
            a[7] = max(a[7], o["ordered_at"][:10])
        rows = sorted(agg.values(), key=lambda r: -r[4])
        money = {"billed", "spent", "outstanding"}
    elif kind == "products":
        cols = ["product", "currency", "quantity", "revenue", "cost", "profit"]
        agg = {}
        for o in orders:
            if not is_sale(o):
                continue
            for it in o["items"]:
                name = it["product_name"] + (f" ({it['variation']})" if it.get("variation")
                                             else "")
                a = agg.setdefault((name, o["currency"]), [name, o["currency"], 0.0, 0, 0, 0,
                                                           True])
                q = float(it["quantity"])
                gross = _times(it["quantity"], it["unit_price_minor"]) - it.get("discount_minor", 0)
                a[2] += q
                a[3] += gross
                if it.get("unit_cost_minor") is None:
                    a[6] = False
                else:
                    a[4] += _times(it["quantity"], it["unit_cost_minor"])
        rows = []
        for a in sorted(agg.values(), key=lambda r: -r[3]):
            known = a.pop()
            if not known:
                a[4] = None
                a[5] = None
            else:
                a[5] = a[3] - a[4]
            rows.append(a)
        money = {"revenue", "cost", "profit"}
    elif kind == "payments":
        cols = ["code", "paid_at", "order", "customer", "kind", "method", "currency", "amount",
                "reference"]
        rows = []
        for p in sorted(ds.payments.values(), key=lambda p: p.get("paid_at", ""), reverse=True):
            o = ds.orders.get(p["order_id"], {})
            if currency and p["currency"] != currency:
                continue
            if customer_id and o.get("customer_id") != customer_id:
                continue
            if not in_range(p.get("paid_at", ""), date_from, date_to):
                continue
            rows.append([p.get("code") or p["id"][:8], p["paid_at"],
                         o.get("code") or p["order_id"][:8],
                         ds.customers.get(o.get("customer_id"), {}).get("name", "?"),
                         p["kind"], p["method"], p["currency"], p["amount_minor"],
                         p.get("reference", "")])
        money = {"amount"}
    else:
        from accountmanager.errors import ValidationError
        raise ValidationError("err_choice_invalid", field="report", value=kind)
    return {"kind": kind, "columns": cols, "rows": rows, "money": money,
            "generated_at": datetime.now().replace(microsecond=0).isoformat(),
            "filters": {"currency": currency, "date_from": date_from, "date_to": date_to,
                        "customer_id": customer_id}}


def customer_export(ds: Dataset, customer_id: str) -> dict:
    """Everything stored about one customer (privacy data export)."""
    c = ds.customers.get(customer_id)
    if c is None:
        from accountmanager.errors import NotFound
        raise NotFound("err_not_found", entity="customer", id=customer_id)
    orders = [o for o in ds.orders.values() if o["customer_id"] == customer_id]
    oid = {o["id"] for o in orders}
    pays = [p for p in ds.payments.values() if p["order_id"] in oid]
    return {"format": "commerce-customer-export", "customer": c, "orders": orders,
            "payments": pays, "exported_at": datetime.now().replace(microsecond=0).isoformat()}
