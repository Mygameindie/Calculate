"""CSV/XLSX/JSON export and CSV/XLSX import for customers and products, and
exports of orders, payments and reports.

Exported cells that start with = + - @ are prefixed with ' so spreadsheet
programs never run them as formulas. Imports are all-or-nothing: rows are
validated first, then queued in one local transaction (and synced later).
"""

from __future__ import annotations

import csv
import json
from pathlib import Path

from accountmanager.errors import ValidationError
from accountmanager.money import parse_amount

from . import models
from .analytics import Dataset, order_rows
from .pricing import plain
from .receipt import cell_text

CUSTOMER_COLS = ["id", "code", "name", "phone", "email", "address", "line_id", "notes",
                 "registered_at", "archived", "custom"]
PRODUCT_COLS = ["id", "code", "name", "sku", "variations", "currency", "unit_price",
                "unit_cost", "active", "notes"]
ORDER_COLS = ["order_id", "code", "ordered_at", "customer_code", "customer", "status",
              "payment_status", "currency", "product", "variation", "quantity", "unit_price",
              "unit_cost", "line_discount", "order_discount", "shipping", "fees", "total",
              "profit", "net_paid", "balance", "payment_method", "notes"]
PAYMENT_COLS = ["id", "code", "order_code", "paid_at", "kind", "method", "currency", "amount",
                "reference", "notes"]


def safe(v):
    if v is None:
        return ""
    s = str(v)
    if s and s[0] in "=+-@\t\r" and not _is_number(s):
        return "'" + s
    return s


def _is_number(s: str) -> bool:
    try:
        float(s)
        return True
    except ValueError:
        return False


def table(ds: Dataset, kind: str) -> tuple[list[str], list[list]]:
    if kind == "customers":
        rows = [[c["id"], c.get("code", ""), c["name"], c["phone"], c["email"], c["address"],
                 c["line_id"], c["notes"], c["registered_at"], int(bool(c.get("archived"))),
                 json.dumps(c.get("custom") or {}, ensure_ascii=False)]
                for c in sorted(ds.customers.values(), key=lambda c: c.get("code", ""))]
        return CUSTOMER_COLS, rows
    if kind == "products":
        rows = []
        for p in sorted(ds.products.values(), key=lambda p: p["name"]):
            d = ds.decimals(p["currency"])
            rows.append([p["id"], p.get("code", ""), p["name"], p["sku"],
                         "|".join(p.get("variations") or []), p["currency"],
                         plain(p["unit_price_minor"], d), plain(p.get("unit_cost_minor"), d),
                         int(bool(p.get("active", True))), p["notes"]])
        return PRODUCT_COLS, rows
    if kind == "orders":
        rows = []
        for o in reversed(order_rows(ds)):
            d = ds.decimals(o["currency"])
            for i, it in enumerate(o["items"]):
                first = i == 0
                rows.append([o["id"], o.get("code", ""), o["ordered_at"], o["customer_code"],
                             o["customer_name"], o["status"], o["payment_status"],
                             o["currency"], it["product_name"], it.get("variation", ""),
                             it["quantity"], plain(it["unit_price_minor"], d),
                             plain(it.get("unit_cost_minor"), d),
                             plain(it.get("discount_minor", 0), d),
                             plain(o["discount_minor"], d) if first else "",
                             plain(o["shipping_minor"], d) if first else "",
                             plain(o["fees_minor"], d) if first else "",
                             plain(o["total_minor"], d) if first else "",
                             plain(o.get("profit_minor"), d) if first else "",
                             plain(o["net_paid_minor"], d) if first else "",
                             plain(o["balance_minor"], d) if first else "",
                             o["payment_method"], o.get("notes", "") if first else ""])
        return ORDER_COLS, rows
    if kind == "payments":
        rows = []
        for p in sorted(ds.payments.values(), key=lambda p: p["paid_at"]):
            o = ds.orders.get(p["order_id"], {})
            rows.append([p["id"], p.get("code", ""), o.get("code", ""), p["paid_at"],
                         p["kind"], p["method"], p["currency"],
                         plain(p["amount_minor"], ds.decimals(p["currency"])),
                         p.get("reference", ""), p.get("notes", "")])
        return PAYMENT_COLS, rows
    raise ValidationError("err_choice_invalid", field="table", value=kind)


def write_csv(path: Path, cols: list[str], rows: list[list]) -> Path:
    path = Path(path)
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(cols)
        for r in rows:
            w.writerow([safe(v) for v in r])
    return path


def write_xlsx(path: Path, sheets: dict[str, tuple[list[str], list[list]]]) -> Path:
    from openpyxl import Workbook
    from openpyxl.styles import Font
    wb = Workbook()
    wb.remove(wb.active)
    for name, (cols, rows) in sheets.items():
        ws = wb.create_sheet(name[:31])
        ws.append(cols)
        for c in ws[1]:
            c.font = Font(bold=True)
        for r in rows:
            ws.append([safe(v) if isinstance(v, str) else v for v in r])
        for i, col in enumerate(cols, start=1):
            ws.column_dimensions[ws.cell(1, i).column_letter].width = max(10, min(40, len(col)
                                                                                   + 4))
        ws.freeze_panes = "A2"
    wb.save(path)
    return Path(path)


def export(ds: Dataset, path: Path, kinds: list[str], fmt: str) -> Path:
    path = Path(path)
    if fmt == "csv":
        if len(kinds) != 1:
            raise ValidationError("err_c_csv_one_table")
        cols, rows = table(ds, kinds[0])
        return write_csv(path, cols, rows)
    if fmt == "xlsx":
        return write_xlsx(path, {k: table(ds, k) for k in kinds})
    if fmt == "json":
        doc = {"format": "commerce-export", "entities": {
            k: list(getattr(ds, k).values()) for k in kinds}}
        path.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
        return path
    raise ValidationError("err_choice_invalid", field="format", value=fmt)


def report_table(ds: Dataset, rep: dict, translate=True) -> tuple[list[str], list[list]]:
    from accountmanager.i18n import tr
    cols = [tr("c_col_" + c) if translate else c for c in rep["columns"]]
    rows = []
    for r in rep["rows"]:
        out = []
        for c, v in zip(rep["columns"], r):
            if c in rep["money"]:
                cur = r[rep["columns"].index("currency")]
                out.append(plain(v, ds.decimals(cur)) if v is not None else "")
            else:
                out.append(cell_text(rep, c, v, r, ds))
        rows.append(out)
    return cols, rows


# ------------------------------------------------------------------ import
def read_rows(path: Path) -> list[dict]:
    path = Path(path)
    if path.suffix.lower() == ".xlsx":
        from openpyxl import load_workbook
        wb = load_workbook(path, read_only=True, data_only=True)
        ws = wb.worksheets[0]
        data = list(ws.iter_rows(values_only=True))
        wb.close()
        if not data:
            return []
        head = [str(h or "").strip() for h in data[0]]
        return [{h: ("" if v is None else str(v)) for h, v in zip(head, r) if h}
                for r in data[1:] if r and any(v not in (None, "") for v in r)]
    with open(path, newline="", encoding="utf-8-sig") as fh:
        return [dict(r) for r in csv.DictReader(fh)]


def _unsafe(v: str) -> str:
    v = (v or "").strip()
    return v[1:] if v.startswith("'") and len(v) > 1 and v[1] in "=+-@" else v


def import_rows(store, kind: str, rows: list[dict]) -> dict:
    """Validate every row, then create (no id / unknown id) or update (known id)."""
    if kind not in ("customers", "products"):
        raise ValidationError("err_choice_invalid", field="import", value=kind)
    cur = store.currencies()
    plan = []
    for n, raw in enumerate(rows, start=2):
        r = {k: _unsafe(v) for k, v in raw.items() if k}
        try:
            if kind == "customers":
                data = {k: r.get(k, "") for k in ("name", "phone", "email", "address", "line_id",
                                                   "notes", "registered_at")}
                if r.get("custom"):
                    data["custom"] = json.loads(r["custom"])
                if r.get("archived"):
                    data["archived"] = r["archived"].strip() in ("1", "true", "True", "yes")
            else:
                code = (r.get("currency") or "THB").upper()
                if code not in cur:
                    raise ValidationError("err_currency_unknown", code=code)
                d = int(cur[code]["decimals"])
                data = {"name": r.get("name", ""), "sku": r.get("sku", ""), "currency": code,
                        "variations": [x.strip() for x in (r.get("variations") or "").split("|")
                                       if x.strip()],
                        "unit_price_minor": parse_amount(r.get("unit_price") or "0", d),
                        "unit_cost_minor": (parse_amount(r["unit_cost"], d)
                                            if (r.get("unit_cost") or "").strip() else None),
                        "notes": r.get("notes", "")}
                if r.get("active"):
                    data["active"] = r["active"].strip() in ("1", "true", "True", "yes")
            rid = (r.get("id") or "").strip()
            existing = store.find(kind, rid) if rid else None
            models.normalize(kind, data, {k: v for k, v in (existing or {}).items()
                                          if not k.startswith("_") and k != "id"},
                             currencies=cur)
            if rid and existing is None and not models.valid_id(kind, rid):
                raise ValidationError("err_c_field_invalid", field="id")
            plan.append((rid, existing, data))
        except (ValueError, ValidationError) as exc:
            msg = exc.message() if isinstance(exc, ValidationError) else str(exc)
            raise ValidationError("err_c_import_row", row=n, detail=msg) from None
    created = updated = 0
    with store.tx():
        for rid, existing, data in plan:
            if existing is not None:
                store.update(kind, rid, data)
                updated += 1
            else:
                store.create(kind, data, rid=rid or None)
                created += 1
    return {"created": created, "updated": updated}
