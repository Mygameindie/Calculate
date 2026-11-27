"""Receipts and printable reports as plain text and self-contained HTML
(Thai/English). The desktop apps turn the HTML into PDF or print it with Qt;
Android saves the HTML file (any browser can print it)."""

from __future__ import annotations

import re
from html import escape

from accountmanager.i18n import tr

from .analytics import Dataset
from .pricing import calc_line, fmt

_ISO_DT = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}")
CSS = """body{font-family:'Leelawadee UI','Tahoma','Noto Sans Thai',sans-serif;font-size:10pt;
color:#111;margin:18px}h1{font-size:15pt;margin:0 0 4px}h2{font-size:12pt;margin:14px 0 6px}
table{border-collapse:collapse;width:100%}th,td{border-bottom:1px solid #ccc;padding:4px 6px;
text-align:left;vertical-align:top}td.n,th.n{text-align:right}.muted{color:#555}
.tot td{font-weight:bold;border-top:2px solid #333}"""


def _cur(ds: Dataset, code: str) -> int:
    return ds.decimals(code)


def receipt_data(ds: Dataset, order_id: str, business: dict | None = None) -> dict:
    o = ds.orders[order_id]
    c = ds.customers.get(o["customer_id"], {})
    st = ds.order_state(o)
    return {"order": o, "customer": c, "state": st, "payments": ds.payments_of(order_id),
            "business": business or {}, "decimals": _cur(ds, o["currency"])}


def receipt_text(ds: Dataset, order_id: str, business: dict | None = None) -> str:
    d = receipt_data(ds, order_id, business)
    o, c, st, dec = d["order"], d["customer"], d["state"], d["decimals"]
    cur = o["currency"]
    b = d["business"]
    lines = []
    if b.get("name"):
        lines.append(b["name"])
    if b.get("address"):
        lines.append(b["address"])
    lines += [tr("c_receipt_title"), f"{tr('c_order_code')}: {o.get('code') or o['id'][:8]}",
              f"{tr('c_ordered_at')}: {o['ordered_at'].replace('T', ' ')}",
              f"{tr('c_customer')}: {c.get('name', '')} {c.get('code', '')}".rstrip(), ""]
    for it in o["items"]:
        ln = calc_line(it)
        name = it["product_name"] + (f" ({it['variation']})" if it.get("variation") else "")
        lines.append(f"{name}")
        lines.append(f"  {ln['quantity']} x {fmt(it['unit_price_minor'], dec)}"
                     + (f" - {fmt(ln['discount_minor'], dec)}" if ln["discount_minor"] else "")
                     + f" = {fmt(ln['net_minor'], dec)}")
    lines.append("")
    for key, val in (("c_subtotal", o["subtotal_minor"] - o["items_discount_minor"]),
                     ("c_discount", -o["discount_minor"] if o["discount_minor"] else None),
                     ("c_shipping", o["shipping_minor"] or None),
                     ("c_fees", o["fees_minor"] or None), ("c_total", o["total_minor"]),
                     ("c_paid", st["net_paid_minor"]), ("c_balance", st["balance_minor"])):
        if val is not None:
            lines.append(f"{tr(key)}: {fmt(val, dec, cur)}")
    lines.append(f"{tr('c_payment_status')}: {tr('c_ps_' + st['payment_status'])}")
    if b.get("footer"):
        lines += ["", b["footer"]]
    return "\n".join(lines)


def receipt_html(ds: Dataset, order_id: str, business: dict | None = None) -> str:
    d = receipt_data(ds, order_id, business)
    o, c, st, dec = d["order"], d["customer"], d["state"], d["decimals"]
    cur = o["currency"]
    b = d["business"]
    e = escape
    rows = []
    for it in o["items"]:
        ln = calc_line(it)
        name = e(it["product_name"]) + (f" <span class='muted'>({e(it['variation'])})</span>"
                                        if it.get("variation") else "")
        rows.append(f"<tr><td>{name}</td><td class='n'>{e(ln['quantity'])}</td>"
                    f"<td class='n'>{fmt(it['unit_price_minor'], dec)}</td>"
                    f"<td class='n'>{fmt(ln['discount_minor'], dec) if ln['discount_minor'] else ''}"
                    f"</td><td class='n'>{fmt(ln['net_minor'], dec)}</td></tr>")
    tot = []
    for key, val in (("c_subtotal", o["subtotal_minor"] - o["items_discount_minor"]),
                     ("c_discount", -o["discount_minor"] if o["discount_minor"] else None),
                     ("c_shipping", o["shipping_minor"] or None),
                     ("c_fees", o["fees_minor"] or None)):
        if val is not None:
            tot.append(f"<tr><td colspan=4 class='n'>{e(tr(key))}</td>"
                       f"<td class='n'>{fmt(val, dec)}</td></tr>")
    tot.append(f"<tr class='tot'><td colspan=4 class='n'>{e(tr('c_total'))} ({e(cur)})</td>"
               f"<td class='n'>{fmt(o['total_minor'], dec)}</td></tr>")
    pays = "".join(
        f"<tr><td>{e(p['paid_at'].replace('T', ' '))}</td><td>{e(tr('c_kind_' + p['kind']))}"
        f"</td><td>{e(tr('c_pm_' + p['method']))}</td><td>{e(p.get('reference', ''))}</td>"
        f"<td class='n'>{fmt(p['amount_minor'] * (-1 if p['kind'] == 'refund' else 1), dec)}"
        f"</td></tr>" for p in d["payments"])
    head = ""
    if b.get("name"):
        head += f"<div><b>{e(b['name'])}</b></div>"
    if b.get("address"):
        head += f"<div class='muted'>{e(b['address'])}</div>"
    if b.get("tax_id"):
        head += f"<div class='muted'>{e(tr('c_tax_id'))}: {e(b['tax_id'])}</div>"
    contact = " · ".join(x for x in (c.get("phone"), c.get("email"), c.get("line_id")) if x)
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<title>{e(tr('c_receipt_title'))} {e(o.get('code') or '')}</title><style>{CSS}</style></head><body>
{head}<h1>{e(tr('c_receipt_title'))}</h1>
<div>{e(tr('c_order_code'))}: <b>{e(o.get('code') or o['id'][:8])}</b> ·
{e(tr('c_ordered_at'))}: {e(o['ordered_at'].replace('T', ' '))}</div>
<div>{e(tr('c_customer'))}: <b>{e(c.get('name', ''))}</b> {e(c.get('code', ''))}</div>
<div class='muted'>{e(contact)}</div>
<div class='muted'>{e(c.get('address', ''))}</div>
<h2>{e(tr('c_items'))}</h2>
<table><tr><th>{e(tr('c_product'))}</th><th class='n'>{e(tr('c_qty'))}</th>
<th class='n'>{e(tr('c_unit_price'))}</th><th class='n'>{e(tr('c_discount'))}</th>
<th class='n'>{e(tr('c_amount'))}</th></tr>{''.join(rows)}{''.join(tot)}</table>
<h2>{e(tr('c_payments'))}</h2>
<table><tr><th>{e(tr('c_paid_at'))}</th><th>{e(tr('c_kind'))}</th><th>{e(tr('c_method'))}</th>
<th>{e(tr('c_reference'))}</th><th class='n'>{e(tr('c_amount'))}</th></tr>{pays}
<tr class='tot'><td colspan=4 class='n'>{e(tr('c_paid'))}</td>
<td class='n'>{fmt(st['net_paid_minor'], dec)}</td></tr>
<tr><td colspan=4 class='n'>{e(tr('c_balance'))}</td>
<td class='n'>{fmt(st['balance_minor'], dec)}</td></tr></table>
<p>{e(tr('c_payment_status'))}: <b>{e(tr('c_ps_' + st['payment_status']))}</b></p>
<p class='muted'>{e(o.get('notes', ''))}</p>
<p class='muted'>{e(b.get('footer', ''))}</p></body></html>"""


def cell_text(rep: dict, col: str, value, row: list, ds: Dataset) -> str:
    if col in rep["money"]:
        if value is None:
            return tr("c_unknown")
        cur = row[rep["columns"].index("currency")] if "currency" in rep["columns"] else "THB"
        return fmt(value, ds.decimals(cur))
    if col in ("status",) and value:
        return tr(f"c_st_{value}")
    if col == "payment_status" and value:
        return tr(f"c_ps_{value}")
    if col == "kind" and value in ("payment", "refund"):
        return tr(f"c_kind_{value}")
    if col == "method" and value:
        return tr(f"c_pm_{value}")
    if col == "quantity" and isinstance(value, float):
        return f"{value:g}"
    if value is None:
        return ""
    text = str(value)
    if col in ("ordered_at", "paid_at") or _ISO_DT.match(text):
        return text.replace("T", " ", 1)
    return text


def report_html(ds: Dataset, rep: dict, title: str = "") -> str:
    e = escape
    head = "".join(f"<th{' class=n' if c in rep['money'] else ''}>{e(tr('c_col_' + c))}</th>"
                   for c in rep["columns"])
    body = []
    for r in rep["rows"]:
        body.append("<tr>" + "".join(
            f"<td{' class=n' if c in rep['money'] else ''}>{e(cell_text(rep, c, v, r, ds))}</td>"
            for c, v in zip(rep["columns"], r)) + "</tr>")
    totals = report_totals(rep)
    tot_html = ""
    if totals:
        parts = []
        for cur, vals in totals.items():
            parts.append(f"<b>{e(cur)}</b>: " + ", ".join(
                f"{e(tr('c_col_' + k))} {fmt(v, ds.decimals(cur))}" for k, v in vals.items()))
        tot_html = "<p>" + "<br>".join(parts) + "</p>"
    f = rep["filters"]
    filt = " · ".join(x for x in (f.get("currency") or "", f.get("date_from") or "",
                                  f.get("date_to") or "") if x)
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>{e(title)}</title>
<style>{CSS}</style></head><body><h1>{e(title or tr('c_report_' + rep['kind']))}</h1>
<div class='muted'>{e(tr('c_generated_at'))}: {e(rep['generated_at'].replace('T', ' '))}
{(' · ' + e(filt)) if filt else ''} · {len(rep['rows'])} {e(tr('c_rows'))}</div>
<table><tr>{head}</tr>{''.join(body)}</table>{tot_html}</body></html>"""


def report_totals(rep: dict) -> dict:
    """Per-currency sums of the money columns (unknown values are skipped)."""
    if "currency" not in rep["columns"]:
        return {}
    ci = rep["columns"].index("currency")
    out: dict = {}
    for r in rep["rows"]:
        t = out.setdefault(r[ci], {})
        for c in rep["columns"]:
            if c in rep["money"]:
                v = r[rep["columns"].index(c)]
                if v is not None:
                    t[c] = t.get(c, 0) + v
    return out
