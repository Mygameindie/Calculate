"""UI-independent helpers for the Android screens (unit-tested on desktop).

They mirror the desktop pages: same entity specification, same ledger calls,
same totals. Only presentation differs.
"""

from __future__ import annotations

from datetime import date, timedelta

from accountmanager.dates import add_months, period_range
from accountmanager.entities import ENTITIES, Field
from accountmanager.i18n import tr
from accountmanager.money import CurrencyTotals, format_amount

# page key, entity, fixed values, list filters
ENTITY_PAGES = {
    "accounts": ("accounts", {}),
    "income": ("transactions", {"kind": "income"}),
    "expenses": ("transactions", {"kind": "expense"}),
    "transactions": ("transactions", {}),
    "budgets": ("budgets", {}),
    "subscriptions": ("subscriptions", {}),
    "assets": ("assets", {}),
    "credentials": ("credentials", {}),
    "report_schedules": ("report_schedules", {}),
    "currencies": ("currencies", {}),
    "exchange_rates": ("exchange_rates", {}),
    "categories": ("categories", {}),
}

# Same order as the desktop sidebar.
NAV = ["dashboard", "sales", "accounts", "income", "expenses", "transactions", "budgets",
       "subscriptions", "assets", "credentials", "reports", "audit", "automation",
       "backup", "import_export", "settings"]

PERIODS = ("this_month", "last_month", "this_year", "all_time")


def period_dates(key: str, today: date | None = None) -> tuple[str | None, str | None]:
    t = today or date.today()
    if key == "this_month":
        s, e = period_range("monthly", t)
    elif key == "last_month":
        s, e = period_range("monthly", add_months(t.replace(day=1), -1))
    elif key == "this_year":
        s, e = period_range("yearly", t)
    else:
        return None, None
    return s.isoformat(), e.isoformat()


def editable_fields(entity: str, fixed: dict | None = None) -> list[Field]:
    fixed = fixed or {}
    return [f for f in ENTITIES[entity].fields
            if f.editable and f.name not in fixed and f.io_name not in fixed]


def initial_value(ledger, f: Field, record: dict | None, defaults: dict | None = None):
    defaults = defaults or {}
    if f.io_name in defaults:
        return defaults[f.io_name]
    if record is None:
        if f.kind == "currency":
            return ledger.get_setting("base_currency") or f.default
        return f.default
    v = record.get(f.name)
    if f.kind == "money":
        if v is None:
            return ""
        code = ledger._money_currency(f, record)
        return ledger.plain(v, code) if code else str(v)
    return v


def dialog_defaults(page_key: str) -> dict:
    today = date.today().isoformat()
    return {"transactions": {"date": today}, "income": {"date": today},
            "expenses": {"date": today}, "subscriptions": {"next_renewal": today},
            "report_schedules": {"next_run": today},
            "exchange_rates": {"as_of": today}}.get(page_key, {})


def form_payload(entity: str, raw: dict, fixed: dict | None = None) -> dict:
    """Turn raw widget values {io_name: value} into the ledger create/update dict.

    Same rules as the desktop RecordDialog.values(): refs use their column name,
    transfers drop the category, non-transfers drop the destination fields, and
    a same-currency transfer leaves the destination amount to the ledger.
    """
    fixed = dict(fixed or {})
    out = dict(fixed)
    ent = ENTITIES[entity]
    kind = fixed.get("kind") or raw.get("kind")
    transfer = entity == "transactions" and kind == "transfer"
    for io, value in raw.items():
        f = ent.f(io)
        if entity == "transactions":
            if not transfer and io in ("to_account", "to_amount"):
                continue
            if transfer and io == "category":
                continue
            if transfer and io == "to_amount" and (value is None or value == ""):
                continue
        if isinstance(value, str):
            value = value.strip()
        out[f.name if f.kind == "ref" else io] = value
    return out


def visible_fields(entity: str, kind: str | None) -> dict[str, bool]:
    """Which transaction fields show for the chosen kind."""
    if entity != "transactions":
        return {}
    transfer = kind == "transfer"
    return {"to_account": transfer, "to_amount": transfer, "category": not transfer}


def show_value(ledger, row: dict, key: str) -> str:
    """Display text of one column, as in the desktop tables."""
    ent_name = row.get("_entity")
    v = row.get(key)
    f = None
    if ent_name:
        try:
            f = ENTITIES[ent_name].f(key)
        except KeyError:
            f = None
    if f is not None and f.kind == "ref":
        return str(row.get(f"{f.io_name}_name") or "")
    kind = f.kind if f is not None else (
        "money" if key in ("balance", "spent", "remaining", "difference") else
        "percent" if key == "used_percent" else "status" if key == "status" else "text")
    if kind == "money":
        if v is None or v == "":
            return ""
        src = f.currency_from if f is not None else "currency"
        code = {"account_id": "currency", "to_account_id": "to_currency"}.get(src, src)
        cur = ledger.currency_map().get(row.get(code))
        return format_amount(v, cur["decimals"], code=row.get(code)) if cur else str(v)
    if kind == "bool":
        return tr("v_yes") if v else tr("v_no")
    if kind in ("choice", "status") and v:
        return tr(f"v_{v}")
    if kind == "percent":
        return f"{v}%"
    return "" if v is None else str(v)


def row_text(ledger, entity: str, row: dict) -> tuple[str, str]:
    """Title and subtitle of one list row."""
    r = dict(row, _entity=entity)
    sv = lambda k: show_value(ledger, r, k)  # noqa: E731
    if entity == "transactions":
        sign = {"income": "+", "expense": "-", "transfer": "⇄"}[row["kind"]]
        title = f"{sign}{sv('amount_minor')}  {row.get('description') or row.get('payee') or ''}"
        parts = [row["date"], tr(f"v_{row['kind']}"), sv("account_id")]
        if row["kind"] == "transfer":
            parts.append("→ " + sv("to_account_id"))
        elif row.get("category_name"):
            parts.append(sv("category_id"))
        return title.strip(), " · ".join(p for p in parts if p)
    if entity == "accounts":
        title = f"{row['name']}  {sv('balance')}"
        parts = [tr(f"v_{row['type']}"), row.get("group_name") or "", row.get("institution") or ""]
        if row.get("archived"):
            parts.append(tr("filter_show_archived"))
        return title, " · ".join(p for p in parts if p)
    if entity == "budgets":
        return (f"{row['name']}  {row.get('used_percent', 0)}%",
                f"{sv('spent')} / {sv('amount_minor')} · {sv('status')} · {sv('period')}")
    if entity == "subscriptions":
        return (f"{row['name']}  {sv('amount_minor')}",
                f"{tr('v_' + row['cycle'])} · {row['next_renewal']}"
                + ("" if row["active"] else f" · {tr('v_inactive')}"))
    if entity == "assets":
        return (f"{row['name']}  {sv('value_minor')}",
                " · ".join(p for p in (tr(f"v_{row['kind']}"), row.get("category") or "") if p))
    if entity == "credentials":
        lock = "🔒 " if row.get("has_secret") else ""
        return (f"{lock}{row['label']}",
                " · ".join(p for p in (row.get("username") or "", row.get("url") or "",
                                       sv("account_id")) if p))
    if entity == "currencies":
        return (f"{row['code']}  {row['name']}",
                f"{row.get('symbol') or ''} · {tr('f_decimals')} {row['decimals']}"
                + ("" if row["active"] else f" · {tr('v_inactive')}"))
    if entity == "exchange_rates":
        return (f"1 {row['from_currency']} = {row['rate']} {row['to_currency']}",
                f"{row['as_of']} {row.get('notes') or ''}".strip())
    if entity == "categories":
        return row["name"], tr(f"v_{row['kind']}") + (
            f" · {tr('filter_show_archived')}" if row.get("archived") else "")
    if entity == "report_schedules":
        return (row["name"], f"{tr('v_' + row['period'])} · {row['format'].upper()} · "
                             f"{row['next_run']}" + ("" if row["active"] else
                                                     f" · {tr('v_inactive')}"))
    disp = ENTITIES[entity].display
    return str(row.get(disp, row.get("id"))), ""


def footer_text(ledger, page_key: str, rows: list[dict]) -> str:
    """Totals line under each list, same sums as the desktop footers."""
    cm = ledger.currency_map()
    text = tr("rows_count", count=len(rows))
    parts: list[str] = []
    if page_key == "accounts":
        t = CurrencyTotals()
        for r in rows:
            if not r["archived"]:
                t.add(r["currency"], r["balance"])
        parts = [format_amount(v, cm[c]["decimals"], code=c) for c, v in t.as_dict().items()]
    elif page_key in ("transactions", "income", "expenses"):
        inc, exp = CurrencyTotals(), CurrencyTotals()
        for r in rows:
            if r["kind"] == "income":
                inc.add(r["currency"], r["amount_minor"])
            elif r["kind"] == "expense":
                exp.add(r["currency"], r["amount_minor"])
        for c in sorted(set(inc.currencies()) | set(exp.currencies())):
            d = cm[c]["decimals"]
            if page_key == "income":
                parts.append(format_amount(inc.get(c), d, code=c))
            elif page_key == "expenses":
                parts.append(format_amount(exp.get(c), d, code=c))
            else:
                parts.append(f"{c}: {tr('col_income')} {format_amount(inc.get(c), d)} / "
                             f"{tr('col_expense')} {format_amount(exp.get(c), d)} / "
                             f"{tr('col_net')} {format_amount(inc.get(c) - exp.get(c), d)}")
    elif page_key == "subscriptions":
        per_month = CurrencyTotals()
        factor = {"weekly": (52, 12), "monthly": (1, 1), "quarterly": (1, 3), "yearly": (1, 12)}
        for r in rows:
            if r["active"]:
                num, den = factor[r["cycle"]]
                per_month.add(r["currency"], r["amount_minor"] * num // den)
        p = [format_amount(v, cm[c]["decimals"], code=c) for c, v in per_month.as_dict().items()]
        if p:
            parts = [tr("monthly_cost_estimate") + ": " + "  ".join(p)]
    elif page_key == "assets":
        a, li = CurrencyTotals(), CurrencyTotals()
        for r in rows:
            (a if r["kind"] == "asset" else li).add(r["currency"], r["value_minor"])
        for c in sorted(set(a.currencies()) | set(li.currencies())):
            d = cm[c]["decimals"]
            parts.append(f"{c}: {tr('v_asset')} {format_amount(a.get(c), d)} - "
                         f"{tr('v_liability')} {format_amount(li.get(c), d)} = "
                         f"{format_amount(a.get(c) - li.get(c), d)}")
    return text + ("\n" + "\n".join(parts) if parts else "")


def trend(ledger, code: str, today: date | None = None) -> list[dict]:
    """Income/expense per month for the last 12 months (dashboard chart data)."""
    t = (today or date.today()).replace(day=1)
    months = [add_months(t, -i) for i in range(11, -1, -1)]
    end = (add_months(t, 1) - timedelta(days=1)).isoformat()
    rows = ledger.conn.execute(
        "SELECT substr(date,1,7) m, kind, SUM(amount_minor) s FROM transactions WHERE "
        "currency=? AND date>=? AND date<=? AND kind IN ('income','expense') "
        "GROUP BY m, kind", (code, months[0].isoformat(), end)).fetchall()
    data = {(r["m"], r["kind"]): int(r["s"]) for r in rows}
    out = []
    for m in months:
        key = m.strftime("%Y-%m")
        s, e = period_range("monthly", m)
        out.append({"month": key, "income": data.get((key, "income"), 0),
                    "expense": data.get((key, "expense"), 0),
                    "date_from": s.isoformat(), "date_to": e.isoformat()})
    return out


def category_breakdown(ledger, code: str, date_from, date_to) -> list[dict]:
    sql = ("SELECT t.category_id cid, COALESCE(c.name, ?) n, SUM(t.amount_minor) v "
           "FROM transactions t LEFT JOIN categories c ON c.id=t.category_id "
           "WHERE t.kind='expense' AND t.currency=?")
    args: list = [tr("uncategorized"), code]
    if date_from:
        sql += " AND t.date>=? AND t.date<=?"
        args += [date_from, date_to]
    sql += " GROUP BY t.category_id ORDER BY v DESC"
    rows = ledger.conn.execute(sql, args).fetchall()
    total = sum(int(r["v"]) for r in rows) or 1
    return [{"category_id": r["cid"], "name": r["n"], "amount": int(r["v"]),
             "percent": int(r["v"]) * 100 / total} for r in rows]
