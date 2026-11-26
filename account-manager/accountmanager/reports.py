"""Daily, monthly and yearly financial reports (per currency)."""

from __future__ import annotations

import csv
import json
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

from . import db
from .dates import add_months, now_iso, parse_date, period_range
from .errors import PermissionDenied, ValidationError
from .i18n import tr
from .money import to_plain
from .version import __version__


def build_report(ledger, period: str, anchor=None) -> dict:
    if not ledger.actor.has("reports:read"):
        raise PermissionDenied("err_scope_missing", scope="reports:read")
    if period not in ("daily", "monthly", "yearly"):
        raise ValidationError("err_choice_invalid", field="period", value=period)
    anchor = parse_date(anchor) if anchor else date.today()
    start, end = period_range(period, anchor)
    cur = ledger.currency_map()
    rows = ledger.conn.execute(
        "SELECT t.*, a.name AS account_name, c.name AS category_name, ta.name AS to_account_name "
        "FROM transactions t LEFT JOIN accounts a ON a.id=t.account_id "
        "LEFT JOIN accounts ta ON ta.id=t.to_account_id "
        "LEFT JOIN categories c ON c.id=t.category_id WHERE t.date>=? AND t.date<=? "
        "ORDER BY t.date, t.id", (str(start), str(end))).fetchall()
    totals = defaultdict(lambda: {"income": 0, "expense": 0, "transfers": 0, "count": 0})
    by_cat = defaultdict(int)
    series = defaultdict(lambda: {"income": 0, "expense": 0})
    for r in rows:
        t = totals[r["currency"]]
        t["count"] += 1
        if r["kind"] == "transfer":
            t["transfers"] += 1
            continue
        t[r["kind"]] += r["amount_minor"]
        by_cat[(r["currency"], r["kind"], r["category_name"] or "")] += r["amount_minor"]
        key = r["date"][:7] if period == "yearly" else r["date"]
        series[(r["currency"], key)][r["kind"]] += r["amount_minor"]

    def p(minor, code):
        return to_plain(minor, cur[code]["decimals"])

    summary = [{"currency": c, "income": p(v["income"], c), "expense": p(v["expense"], c),
                "net": p(v["income"] - v["expense"], c), "transactions": v["count"],
                "transfers": v["transfers"]} for c, v in sorted(totals.items())]
    categories = [{"currency": c, "kind": k, "category": n, "amount": p(v, c)}
                  for (c, k, n), v in sorted(by_cat.items())]
    # complete series (include empty days/months) for every currency present
    keys = []
    if period == "yearly":
        d = start
        while d <= end:
            keys.append(d.strftime("%Y-%m"))
            d = add_months(d, 1)
    else:
        d = start
        while d <= end:
            keys.append(d.isoformat())
            d += timedelta(days=1)
    breakdown = []
    for c in sorted(totals):
        for k in keys:
            v = series.get((c, k), {"income": 0, "expense": 0})
            breakdown.append({"currency": c, "period": k, "income": p(v["income"], c),
                              "expense": p(v["expense"], c),
                              "net": p(v["income"] - v["expense"], c)})
    txs = [{"date": r["date"], "kind": r["kind"], "account": r["account_name"],
            "to_account": r["to_account_name"] or "", "category": r["category_name"] or "",
            "payee": r["payee"], "description": r["description"],
            "amount": p(r["amount_minor"], r["currency"]), "currency": r["currency"],
            "to_amount": p(r["to_amount_minor"], r["to_currency"]) if r["to_amount_minor"]
            is not None else "", "to_currency": r["to_currency"] or "",
            "reference": r["reference"]} for r in rows]
    budgets = [dict(b, amount=p(b["amount"], b["currency"]), spent=p(b["spent"], b["currency"]),
                    remaining=p(b["remaining"], b["currency"]))
               for b in ledger.budget_status(end if end < date.today() else date.today())]
    return {"type": period, "start": str(start), "end": str(end), "generated_at": now_iso(),
            "generated_by": ledger.actor.id, "app_version": __version__,
            "summary": summary, "categories": categories, "breakdown": breakdown,
            "transactions": txs, "budgets": budgets}


SECTIONS = (("summary", ("currency", "income", "expense", "net", "transactions", "transfers")),
            ("categories", ("currency", "kind", "category", "amount")),
            ("breakdown", ("currency", "period", "income", "expense", "net")),
            ("budgets", ("name", "currency", "amount", "spent", "remaining", "used_percent",
                         "status")),
            ("transactions", ("date", "kind", "account", "to_account", "category", "payee",
                              "description", "amount", "currency", "to_amount", "to_currency",
                              "reference")))


def write_report(report: dict, fmt: str, path, lang: str | None = None) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    title = tr(f"report_{report['type']}", lang=lang)
    head = [[tr("report_title", lang=lang), title],
            [tr("report_range", lang=lang), f"{report['start']} - {report['end']}"],
            [tr("report_generated", lang=lang), report["generated_at"]],
            [tr("report_generated_by", lang=lang), report["generated_by"]]]
    if fmt == "json":
        path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    elif fmt == "csv":
        with open(path, "w", newline="", encoding="utf-8-sig") as fh:
            w = csv.writer(fh)
            for h in head:
                w.writerow(h)
            for name, cols in SECTIONS:
                w.writerow([])
                w.writerow([tr(f"report_sec_{name}", lang=lang)])
                w.writerow([tr(f"col_{c}", lang=lang) for c in cols])
                for r in report[name]:
                    w.writerow([_loc(r.get(c, ""), c, lang) for c in cols])
    elif fmt == "xlsx":
        from openpyxl import Workbook
        from openpyxl.styles import Font
        wb = Workbook()
        ws = wb.active
        ws.title = tr("report_sec_summary", lang=lang)[:31]
        for h in head:
            ws.append(h)
        ws.append([])
        first = True
        for name, cols in SECTIONS:
            if not first:
                ws = wb.create_sheet(tr(f"report_sec_{name}", lang=lang)[:31])
            first = False
            ws.append([tr(f"col_{c}", lang=lang) for c in cols])
            for cell in ws[ws.max_row]:
                cell.font = Font(bold=True)
            for r in report[name]:
                ws.append([_loc(r.get(c, ""), c, lang) for c in cols])
        wb.save(path)
    else:
        raise ValidationError("err_format_unknown", format=fmt)
    return path


def _loc(v, col, lang):
    if col in ("kind", "status") and v:
        return tr(f"v_{v}", lang=lang)
    return v


def generate(ledger, period: str, anchor=None, fmt: str = "xlsx", out_dir=None,
             lang: str | None = None) -> dict:
    rep = build_report(ledger, period, anchor)
    out_dir = Path(out_dir or ledger.paths.reports)
    name = f"report-{period}-{rep['start']}.{fmt}"
    path = write_report(rep, fmt, out_dir / name,
                        lang or ledger.get_setting("language"))
    with db.transaction(ledger.conn):
        ledger._audit("report.generate", "report", name,
                      {"period": period, "start": rep["start"], "end": rep["end"],
                       "format": fmt})
    return {"file": str(path), "report": rep}


def run_due_schedules(ledger, on: date | None = None) -> list[dict]:
    """Run every active schedule whose next_run is today or earlier.

    Each run reports the period that ends just before ``next_run``; missed
    runs are caught up one period at a time."""
    if not ledger.actor.has("reports:write"):
        raise PermissionDenied("err_scope_missing", scope="reports:write")
    on = on or date.today()
    done = []
    for s in ledger.conn.execute("SELECT * FROM report_schedules WHERE active=1 AND "
                                 "next_run<=? ORDER BY next_run", (str(on),)).fetchall():
        nxt = parse_date(s["next_run"])
        guard = 0
        last_file = None
        while nxt <= on and guard < 400:
            guard += 1
            res = generate(ledger, s["period"], nxt - timedelta(days=1), s["format"],
                           s["output_dir"] or None)
            last_file = res["file"]
            done.append({"schedule": s["name"], "file": last_file})
            nxt = {"daily": lambda d: d + timedelta(days=1),
                   "monthly": lambda d: add_months(d, 1),
                   "yearly": lambda d: add_months(d, 12)}[s["period"]](nxt)
        with db.transaction(ledger.conn):
            ledger.conn.execute("UPDATE report_schedules SET next_run=?, last_run=?, last_file=?,"
                                " updated_at=? WHERE id=?",
                                (nxt.isoformat(), now_iso(), last_file, now_iso(), s["id"]))
            ledger._audit("report_schedules.run", "report_schedules", s["id"],
                          {"next_run": nxt.isoformat(), "file": last_file})
    return done
