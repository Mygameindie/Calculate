"""Account Manager for Android (Toga).

Uses the shared `accountmanager` ledger exactly like the Windows app: same
database schema, validation, permissions, audit log, backups, reports and
import/export formats. Only the screens are different.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import logging
import os
import time
import traceback
import unicodedata
from datetime import date
from logging.handlers import RotatingFileHandler
from pathlib import Path

import toga
from toga.style import Pack

from accountmanager import backup, db, io_formats, reports
from accountmanager.entities import ENTITIES, IO_ENTITIES
from accountmanager.errors import AppError
from accountmanager.i18n import set_language
from accountmanager.identity import Actor
from accountmanager.ledger import DEFAULT_SETTINGS, Ledger
from accountmanager.money import format_amount
from accountmanager.paths import get_paths
from accountmanager.version import APP_DISPLAY_NAME, __version__

from . import logic, platform, strings
from .strings import tr

log = logging.getLogger("accountmanager")

GREEN, RED, AMBER, MUTED = "#15803d", "#b91c1c", "#b45309", "#64748b"
PRIMARY = "#1d4ed8"
LIST_PAGE = 100
WIDGETS = DEFAULT_SETTINGS["dashboard_widgets"]


# ---------------------------------------------------------------- helpers
def col(*children, **style) -> toga.Box:
    style.setdefault("direction", "column")
    return toga.Box(children=[c for c in children if c is not None], style=Pack(**style))


def row(*children, **style) -> toga.Box:
    style.setdefault("direction", "row")
    return toga.Box(children=[c for c in children if c is not None], style=Pack(**style))


def label(text: str, size: int | None = None, bold: bool = False, color: str | None = None,
          **style) -> toga.Label:
    if size:
        style["font_size"] = size
    if bold:
        style["font_weight"] = "bold"
    if color:
        style["color"] = color
    return toga.Label(text, style=Pack(**style))


def awaiting(handler):
    """Toga only awaits handlers declared `async def`; a lambda that returns a
    coroutine would be dropped. Wrap every handler so both kinds work."""
    if handler is None or inspect.iscoroutinefunction(handler):
        return handler

    async def run(widget, **kwargs):
        res = handler(widget)
        if inspect.isawaitable(res):
            await res
    return run


def button(text: str, handler, *, primary: bool = False, danger: bool = False,
           enabled: bool = True, **style) -> toga.Button:
    style.setdefault("margin", (2, 0))
    if primary:
        style.update(background_color=PRIMARY, color="#ffffff")
    if danger:
        style.update(color=RED)
    b = toga.Button(text, on_press=awaiting(handler), style=Pack(**style))
    b.enabled = enabled
    return b


def selection(items: list[tuple], current=None, on_change=None, **style) -> toga.Selection:
    """items: [(key, label)]; read the chosen key with sel_key()."""
    s = toga.Selection(items=[{"label": lbl, "key": k} for k, lbl in items], accessor="label",
                       style=Pack(**style))
    for it in s.items:
        if it.key == current:
            s.value = it
            break
    if on_change:
        s.on_change = on_change
    return s


def sel_key(s: toga.Selection):
    return s.value.key if s.value is not None else None


def _visible_len(text: str) -> int:
    return sum(1 for ch in text if not unicodedata.combining(ch)
               and unicodedata.category(ch) not in ("Mn", "Me", "Cf"))


class Wrapper:
    """Line wrapping for labels (Toga labels do not wrap on Android).
    Uses the ICU line breaker on Android so Thai text breaks between words."""

    width = 40

    def segments(self, para: str) -> list[str]:
        if platform.IS_ANDROID:
            try:
                from java import jclass
                BI = jclass("android.icu.text.BreakIterator")
                js = jclass("java.lang.String")(para)
                bi = BI.getLineInstance(jclass("java.util.Locale")("th"))
                bi.setText(js)
                out, start = [], bi.first()
                end = bi.next()
                while end != BI.DONE:
                    out.append(str(js.substring(start, end)))
                    start, end = end, bi.next()
                return out
            except Exception:  # noqa: BLE001 - fall back to plain wrapping
                log.exception("ICU line breaking failed")
        return [w + " " for w in para.split(" ")]

    def wrap(self, text: str, width: int | None = None) -> str:
        width = width or self.width
        lines = []
        for para in str(text).split("\n"):
            line = ""
            for seg in self.segments(para):
                while _visible_len(seg) > width:  # a single unbreakable run
                    if line:
                        lines.append(line.rstrip())
                        line = ""
                    lines.append(seg[:width])
                    seg = seg[width:]
                if line and _visible_len(line + seg.rstrip()) > width:
                    lines.append(line.rstrip())
                    line = seg.lstrip()
                else:
                    line += seg
            lines.append(line.rstrip())
        return "\n".join(lines)


WRAP = Wrapper()


def para(text: str, color: str | None = MUTED, size: int | None = None, **style) -> toga.Label:
    return label(WRAP.wrap(text), size=size, color=color, **style)


def heading(text: str) -> toga.Label:
    return label(WRAP.wrap(text, int(WRAP.width * 0.75)), size=16, bold=True, margin=(10, 0, 4, 0))


# ---------------------------------------------------------------- pages
class Page:
    title_key = ""
    root = False  # menu entries show the menu button instead of "back"

    def __init__(self, app: "AccountManagerApp"):
        self.app = app
        self.ledger = app.ledger

    def title(self) -> str:
        return tr(self.title_key)

    def build(self) -> toga.Widget:  # pragma: no cover - abstract
        raise NotImplementedError

    def scroll(self, *children) -> toga.ScrollContainer:
        return toga.ScrollContainer(content=col(*children, margin=12), horizontal=False,
                                    style=Pack(flex=1))


class MenuPage(Page):
    title_key = "m_menu"
    root = True

    def title(self):
        return f"{APP_DISPLAY_NAME} {__version__}"

    def build(self):
        try:
            pending = len(self.ledger.list_approvals("pending"))
        except AppError:
            pending = 0
        items = []
        for key in logic.NAV:
            text = tr(f"nav_{key}")
            if key == "automation" and pending:
                text += f"  ({pending})"
            items.append(button(text, lambda w, k=key: self.app.open_root(k),
                                margin=(3, 0), font_size=15))
        items.append(para(tr("signed_in_as", user=self.ledger.actor.name), margin=(10, 0)))
        return self.scroll(*items)


# ---------------------------------------------------------------- dashboard
class DashboardPage(Page):
    title_key = "nav_dashboard"
    root = True

    def __init__(self, app):
        super().__init__(app)
        self.period = "this_month"
        self.currency = None

    def build(self):
        led = self.ledger
        widgets = set(led.get_setting("dashboard_widgets") or WIDGETS)
        s, e = logic.period_dates(self.period)
        summary = led.summary(s, e)["currencies"]
        base = led.get_setting("base_currency")
        codes = sorted(set(summary) | {base})
        code = self.currency if self.currency in codes else base
        vals = summary.get(code, {k: 0 for k in ("balance", "income", "expense", "net",
                                                   "net_worth")})
        dec = led.decimals(code)
        period_sel = selection([(p, tr(f"period_{p}")) for p in logic.PERIODS], self.period,
                               self._period, flex=1)
        cur_sel = selection([(c, c) for c in codes], code, self._currency, width=110)
        out = [row(period_sel, cur_sel, margin=(0, 0, 8, 0))]
        if "cards" in widgets or "net_worth" in widgets:
            keys = [k for k in ("balance", "income", "expense", "net", "net_worth")
                    if (k == "net_worth" and "net_worth" in widgets) or
                    (k != "net_worth" and "cards" in widgets)]
            for k in keys:
                v = vals[k]
                color = RED if v < 0 and k in ("net", "balance", "net_worth") else (
                    GREEN if k == "income" else RED if k == "expense" else None)
                out.append(row(label(tr(f"card_{k}"), flex=1, font_size=14),
                               label(format_amount(v, dec, code=code), bold=True, size=15,
                                     color=color),
                               margin=(6, 4), background_color="#f1f5f9"))
        if "net_worth" in widgets and (len(summary) > 1 or (summary and code not in summary)):
            res = led.converted_summary(base, "net_worth", s, e)
            text = tr("converted_total", base=base, total=led.fmt(res["total"], base))
            if res["rates"]:
                text += "\n" + tr("converted_rates", rates=", ".join(
                    f"{c}→{base} {v['rate'][:10]} ({v['as_of']})"
                    for c, v in res["rates"].items()))
            if res["missing"]:
                text += "\n" + tr("converted_missing", codes=", ".join(res["missing"]))
            out.append(para(text, margin=(4, 0)))
        if "trend_chart" in widgets:
            out.append(heading(tr("m_trend_title", currency=code)))
            data = logic.trend(led, code)
            top = max([max(m["income"], m["expense"]) for m in data] + [1])
            for m in data:
                if not (m["income"] or m["expense"]):
                    continue
                out.append(label(m["month"], bold=True, margin=(4, 0, 0, 0)))
                for kind, color in (("income", GREEN), ("expense", RED)):
                    out.append(row(
                        toga.ProgressBar(max=top, value=m[kind], style=Pack(flex=1)),
                        button(f"{tr('col_' + kind)} {format_amount(m[kind], dec)}",
                               lambda w, m=m, k=kind: self.app.show_transactions(
                                   kind=k, date_from=m["date_from"], date_to=m["date_to"],
                                   currency=code),
                               color=color, width=190, margin=(0, 0, 0, 6))))
        if "category_chart" in widgets:
            cats = logic.category_breakdown(led, code, s, e)
            out.append(heading(tr("m_categories_title", currency=code) if cats
                               else tr("chart_no_expenses")))
            for c in cats:
                out.append(button(f"{c['name']}  {format_amount(c['amount'], dec, code=code)}"
                                  f"  ({c['percent']:.1f}%)",
                                  lambda w, c=c: self.app.show_transactions(
                                      kind="expense", category_id=c["category_id"],
                                      date_from=s, date_to=e, currency=code)))
        if "budgets" in widgets:
            out.append(heading(tr("dash_budgets")))
            items = led.budget_status()
            if not items:
                out.append(para(tr("dash_no_budgets")))
            for b in items:
                color = {"over": RED, "warning": AMBER}.get(b["status"], GREEN)
                out.append(label(f"{b['name']}  {b['used_percent']}%  ({tr('v_' + b['status'])})",
                                 color=color, margin=(4, 0, 0, 0)))
                out.append(toga.ProgressBar(max=100, value=min(100, b["used_percent"])))
                out.append(label(f"{led.fmt(b['spent'], b['currency'])} / "
                                 f"{led.fmt(b['amount'], b['currency'])}", color=MUTED))
        if "renewals" in widgets:
            out.append(heading(tr("dash_renewals")))
            items = led.upcoming_renewals(30)
            if not items:
                out.append(para(tr("dash_no_renewals")))
            for r in items:
                when = tr("days_overdue", days=-r["days_left"]) if r["days_left"] < 0 else \
                    tr("days_left", days=r["days_left"])
                out.append(para(f"{r['next_renewal']}  {r['name']}  "
                                f"{led.fmt(r['amount_minor'], r['currency'])}  ({when})",
                                color=RED if r["due"] else None, margin=(2, 0)))
        return self.scroll(*out)

    def _period(self, w):
        self.period = sel_key(w)
        self.app.rerender()

    def _currency(self, w):
        self.currency = sel_key(w)
        self.app.rerender()


# ---------------------------------------------------------------- record lists
class EntityListPage(Page):
    def __init__(self, app, page_key: str, preset: dict | None = None):
        super().__init__(app)
        self.page_key = page_key
        self.entity, self.fixed = logic.ENTITY_PAGES[page_key]
        self.root = page_key in logic.NAV
        self.search = ""
        self.limit = LIST_PAGE
        self.flt = {"kind": None, "account_id": None, "category_id": None, "currency": None,
                    "period": "all_time", "date_from": "", "date_to": "",
                    "show_archived": False}
        if preset:
            self.flt.update({k: v for k, v in preset.items() if k in self.flt})
            if preset.get("date_from"):
                self.flt["period"] = "custom"

    def title(self):
        return tr(f"nav_{self.page_key}")

    @property
    def is_tx(self):
        return self.entity == "transactions"

    def filters(self) -> dict:
        f = dict(self.fixed)
        if self.is_tx:
            for k in ("kind", "account_id", "category_id", "currency"):
                if self.flt[k] is not None and k not in f:
                    f[k] = self.flt[k]
            if self.flt["period"] == "custom":
                f["date_from"], f["date_to"] = self.flt["date_from"], self.flt["date_to"]
            else:
                f["date_from"], f["date_to"] = logic.period_dates(self.flt["period"])
        elif self.entity in ("accounts", "categories") and not self.flt["show_archived"]:
            f["archived"] = False
        return f

    def rows(self) -> list[dict]:
        return self.ledger.list(self.entity, self.search, self.filters())

    def build(self):
        led = self.ledger
        try:
            rows = self.rows()
        except AppError as exc:
            rows = []
            self.app.later_error(exc.message())
        top = [self._search_box()]
        top += self._filter_widgets()
        data = []
        for r in rows[: self.limit]:
            title, sub = logic.row_text(led, self.entity, r)
            data.append({"title": title, "subtitle": sub, "icon": None, "rid": r["id"]})
        lst = toga.DetailedList(data=data, on_select=self._open, style=Pack(flex=1))
        bottom = []
        if len(rows) > self.limit:
            bottom.append(button(tr("m_more_rows", shown=self.limit, total=len(rows)),
                                 self._more))
        if not rows:
            bottom.append(para(tr("m_no_rows"), margin=(6, 0)))
        bottom.append(para(logic.footer_text(led, self.page_key, rows), color=None,
                           margin=(4, 0)))
        actions = [button("＋ " + tr("btn_add"), self._add, primary=True, flex=1)]
        if self.page_key == "accounts":
            actions.append(button(tr("btn_sync_accounts"), self._sync, flex=1,
                                  margin=(2, 0, 2, 6)))
        if self.page_key == "report_schedules":
            actions.append(button(tr("btn_run_due"), self._run_due, flex=1,
                                  margin=(2, 0, 2, 6)))
        return col(col(*top, margin=(8, 12, 0, 12)), lst,
                   col(*bottom, row(*actions), margin=(0, 12, 8, 12)), flex=1)

    def _search_box(self):
        t = toga.TextInput(value=self.search, placeholder=tr("search_placeholder"),
                           on_confirm=self._search, style=Pack(flex=1))
        self._search_input = t
        return row(t, button("🔍", self._search, width=60, margin=(0, 0, 0, 4)))

    def _search(self, w):
        self.search = self._search_input.value.strip()
        self.limit = LIST_PAGE
        self.app.rerender()

    def _filter_widgets(self) -> list:
        led = self.ledger
        out = []
        if self.is_tx:
            line1 = []
            if "kind" not in self.fixed:
                line1.append(selection(
                    [(None, tr("filter_all", what=tr("col_kind")))] +
                    [(k, tr(f"v_{k}")) for k in ("income", "expense", "transfer")],
                    self.flt["kind"], lambda w: self._set("kind", sel_key(w)), flex=1))
            line1.append(selection(
                [(p, tr(f"period_{p}")) for p in logic.PERIODS] +
                [("custom", tr("m_period_custom"))],
                self.flt["period"], lambda w: self._set("period", sel_key(w)), flex=1))
            out.append(row(*line1))
            accounts = [(a["id"], f"{a['name']} ({a['currency']})")
                        for a in led.list("accounts")]
            cats = led.list("categories", filters={"kind": self.fixed.get("kind") or
                                                   self.flt["kind"]}
                            if (self.fixed.get("kind") or self.flt["kind"]) in
                            ("income", "expense") else {})
            out.append(row(
                selection([(None, tr("filter_all", what=tr("col_account")))] + accounts,
                          self.flt["account_id"], lambda w: self._set("account_id", sel_key(w)),
                          flex=1),
                selection([(None, tr("filter_all", what=tr("col_category")))] +
                          [(c["id"], c["name"]) for c in cats],
                          self.flt["category_id"],
                          lambda w: self._set("category_id", sel_key(w)), flex=1)))
            out.append(selection([(None, tr("filter_all", what=tr("col_currency")))] +
                                 [(c, c) for c in sorted(led.currency_map())],
                                 self.flt["currency"],
                                 lambda w: self._set("currency", sel_key(w))))
            if self.flt["period"] == "custom":
                self._df = toga.TextInput(value=self.flt["date_from"],
                                          placeholder=tr("filter_date_from") + " " +
                                          tr("m_date_hint"), style=Pack(flex=1))
                self._dt = toga.TextInput(value=self.flt["date_to"],
                                          placeholder=tr("filter_date_to") + " " +
                                          tr("m_date_hint"), style=Pack(flex=1))
                out.append(row(self._df, self._dt))
                out.append(button(tr("m_apply"), self._apply_dates))
        elif self.entity in ("accounts", "categories"):
            out.append(toga.Switch(tr("filter_show_archived"), value=self.flt["show_archived"],
                                   on_change=lambda w: self._set("show_archived", w.value)))
        return out

    def _set(self, key, value):
        if self.flt.get(key) == value:
            return
        self.flt[key] = value
        if key == "kind":
            self.flt["category_id"] = None
        self.limit = LIST_PAGE
        self.app.rerender()

    def _apply_dates(self, w):
        self.flt["date_from"] = self._df.value.strip()
        self.flt["date_to"] = self._dt.value.strip()
        self.app.rerender()

    def _more(self, w):
        self.limit += LIST_PAGE
        self.app.rerender()

    def _open(self, w):
        sel = w.selection
        if sel is None:
            return
        try:
            rec = self.ledger.get(self.entity, sel.rid)
        except AppError as exc:
            self.app.later_error(exc.message())
            return
        self.app.push(RecordPage(self.app, self.page_key, rec))

    def _add(self, w):
        self.app.push(RecordPage(self.app, self.page_key, None))

    async def _sync(self, w):
        async with self.app.picked(("json",)) as path:
            if not path:
                return
            try:
                with open(path, encoding="utf-8-sig") as fh:
                    records = json.load(fh)
            except (OSError, ValueError) as exc:
                await self.app.error(tr("err_file_parse", file=path.name, detail=str(exc)))
                return
        if isinstance(records, dict):
            records = records.get("accounts", [])
        ok, res = await self.app.guarded(self.ledger.sync_accounts, records)
        if ok:
            counts: dict = {}
            for r in res:
                counts[r["action"]] = counts.get(r["action"], 0) + 1
            msg = tr("sync_result", created=counts.get("created", 0),
                     updated=counts.get("updated", 0), unchanged=counts.get("unchanged", 0))
            diffs = [f"{r['external_id']}: {r['difference']} {r['currency']}" for r in res
                     if r.get("difference") and float(r["difference"]) != 0]
            if diffs:
                msg += "\n\n" + tr("sync_differences") + "\n" + "\n".join(diffs)
            await self.app.info(msg)
            self.app.rerender()

    async def _run_due(self, w):
        ok, done = await self.app.guarded(reports.run_due_schedules, self.ledger)
        if ok:
            await self.app.info(tr("schedules_ran", count=len(done)) +
                                ("\n" + "\n".join(Path(d["file"]).name for d in done)
                                 if done else ""))
            self.app.rerender()


# ---------------------------------------------------------------- record editor
class FieldInput:
    def __init__(self, page: "RecordPage", f, value):
        self.page, self.f = page, f
        led = page.ledger
        k = f.kind
        self.suffix = None
        if k == "longtext":
            w = toga.MultilineTextInput(value=value or "", style=Pack(height=90))
        elif k == "bool":
            w = toga.Switch(tr(f.label_key), value=bool(value if value is not None else f.default),
                            on_change=page.changed)
        elif k == "int":
            w = toga.NumberInput(step=1, min=f.min_value, max=f.max_value,
                                 value=int(value if value is not None else (f.default or 0)))
        elif k == "choice":
            w = selection([(c, tr(f"v_{c}")) for c in f.choices], value or f.default,
                          page.changed)
        elif k == "currency":
            items = [(code, f"{code} - {c['name']}")
                     for code, c in sorted(led.currency_map().items())
                     if c["active"] or code == value]
            w = selection(items, value, page.changed)
        elif k == "ref":
            w = selection(self.ref_items(value), value, page.changed)
        elif k == "date" and f.required:
            w = toga.DateInput(value=date.fromisoformat(value) if value else date.today())
        else:
            w = toga.TextInput(value="" if value is None else str(value),
                               on_change=page.changed if k == "money" else None,
                               style=Pack(flex=1))
            w.placeholder = {"money": "0.00", "date": tr("m_date_hint"),
                             "rate": "1.0"}.get(k, "")
        self.w = w
        if k == "money":
            self.suffix = label("", color=MUTED, width=60, margin=(0, 0, 0, 6))
        caption = None if k == "bool" else label(tr(f.label_key) + (" *" if f.required else ""),
                                                  margin=(8, 0, 2, 0))
        self.box = col(caption, row(w, self.suffix) if self.suffix else w)

    def ref_items(self, current=None, filters=None):
        led = self.page.ledger
        ent = ENTITIES[self.f.ref]
        items = [] if self.f.required else [(None, tr("none_option"))]
        for r in led.list(self.f.ref, filters=filters or {}):
            if r.get("archived") and r["id"] != current:
                continue
            text = f"{r['name']} ({r['currency']})" if self.f.ref == "accounts" else \
                str(r[ent.display])
            items.append((r["id"], text))
        return items

    def refill(self, filters):
        cur = self.value()
        items = self.ref_items(cur, filters)
        keys = [k for k, _ in items]
        new = selection(items, cur if cur in keys else None)
        self.w.items = new.items
        for it in self.w.items:
            if it.key == (cur if cur in keys else keys[0] if keys else None):
                self.w.value = it
                break

    def value(self):
        w, k = self.w, self.f.kind
        if isinstance(w, toga.Switch):
            return bool(w.value)
        if isinstance(w, toga.NumberInput):
            return int(w.value) if w.value is not None else None
        if isinstance(w, toga.Selection):
            return sel_key(w)
        if isinstance(w, toga.DateInput):
            return w.value.isoformat()
        return w.value

    def show(self, visible: bool):
        # display removes it from the layout; visibility hides the native views
        # (on Android a display:none box still draws its children)
        self.box.style.display = "pack" if visible else "none"
        self.box.style.visibility = "visible" if visible else "hidden"


class RecordPage(Page):
    def __init__(self, app, page_key: str, record: dict | None):
        super().__init__(app)
        self.page_key = page_key
        self.entity, self.fixed = logic.ENTITY_PAGES[page_key]
        self.ent = ENTITIES[self.entity]
        self.record = record
        self.inputs: dict[str, FieldInput] = {}
        self._kind = None
        self._building = False

    def title(self):
        return tr("dlg_edit_title" if self.record else "dlg_new_title",
                  entity=tr(self.ent.label_key))

    def build(self):
        self._building = True
        led = self.ledger
        defaults = logic.dialog_defaults(self.page_key)
        out = []
        for f in logic.editable_fields(self.entity, self.fixed):
            fi = FieldInput(self, f, logic.initial_value(led, f, self.record, defaults))
            self.inputs[f.io_name] = fi
            out.append(fi.box)
        self.secret = None
        if self.entity == "credentials":
            self.secret = toga.PasswordInput(
                placeholder=tr("secret_placeholder_keep" if self.record and
                               self.record.get("has_secret") else "secret_placeholder"))
            out += [label(tr("f_secret"), margin=(8, 0, 2, 0)), self.secret,
                    para(tr("secret_vault_note"))]
        self.error = label("", color=RED, margin=(6, 0))
        out.append(self.error)
        out.append(button(tr("btn_save"), self.save, primary=True, margin=(8, 0, 2, 0)))
        out += self.extra_actions()
        if self.record:
            out.append(button(tr("btn_delete"), self.delete, danger=True, margin=(14, 0, 2, 0)))
        self._building = False
        self.changed(None)
        return self.scroll(*out)

    def extra_actions(self) -> list:
        r = self.record
        if not r:
            return []
        if self.entity == "accounts":
            return [button(tr("btn_view_transactions"),
                           lambda w: self.app.show_transactions(account_id=r["id"]))]
        if self.entity == "subscriptions":
            return [button(tr("btn_record_payment"), self.record_payment,
                           enabled=bool(r["active"]))]
        if self.entity == "credentials":
            has = bool(r.get("has_secret"))
            return [button(tr("btn_reveal_secret"), self.reveal, enabled=has),
                    button(tr("btn_copy_secret"), self.copy, enabled=has),
                    button(tr("btn_clear_secret"), self.clear_secret, enabled=has, danger=True)]
        return []

    # dynamic behaviour, same rules as the desktop RecordDialog
    def changed(self, w, **kw):
        if self._building or not self.inputs:
            return
        # refilling a list fires its change event; don't react to our own updates
        self._building = True
        try:
            self._update_dynamic()
        finally:
            self._building = False

    def _update_dynamic(self):
        if self.entity == "transactions":
            kind = self.fixed.get("kind") or self.inputs["kind"].value()
            for name, vis in logic.visible_fields(self.entity, kind).items():
                self.inputs[name].show(vis)
            if kind != self._kind and kind != "transfer":
                self.inputs["category"].refill({"kind": kind, "archived": False})
            self._kind = kind
            src = self._account_currency("account")
            dst = self._account_currency("to_account")
            self.inputs["amount"].suffix.text = src or ""
            self.inputs["to_amount"].suffix.text = dst or ""
            same = kind == "transfer" and src and dst and src == dst
            ta = self.inputs["to_amount"].w
            ta.placeholder = tr("same_currency_hint" if same else "conversion_hint")
            ta.enabled = not same
            if same:
                ta.value = ""
        else:
            for fi in self.inputs.values():
                if fi.f.kind == "money":
                    src = fi.f.currency_from
                    code = None
                    if src.endswith("_id"):
                        code = self._account_currency(src[:-3])
                    elif src in self.inputs:
                        code = self.inputs[src].value()
                    elif self.record:
                        code = self.record.get(src)
                    fi.suffix.text = code or ""
            if self.entity in ("budgets", "subscriptions") and "category" in self.inputs:
                cat = self.inputs["category"]
                if not getattr(cat, "_filtered", False):
                    cat._filtered = True
                    cat.refill({"kind": "expense"})

    def _account_currency(self, io: str):
        fi = self.inputs.get(io)
        aid = fi.value() if fi else self.fixed.get(io)
        if not aid:
            return None
        r = self.ledger.conn.execute("SELECT currency FROM accounts WHERE id=?",
                                     (aid,)).fetchone()
        return r["currency"] if r else None

    def payload(self) -> dict:
        raw = {io: fi.value() for io, fi in self.inputs.items()}
        data = logic.form_payload(self.entity, raw, self.fixed)
        if self.secret is not None and self.secret.value:
            data["secret"] = self.secret.value
        return data

    async def save(self, w):
        data = self.payload()
        try:
            if self.record:
                self.ledger.update(self.entity, self.record["id"], data)
            else:
                self.ledger.create(self.entity, data)
        except AppError as exc:
            self.error.text = WRAP.wrap(exc.message())
            await self.app.error(exc.message())
            return
        if self.secret is not None:
            self.secret.value = ""
        self.app.back()

    async def delete(self, w):
        name = self.record.get(self.ent.display) or \
            logic.row_text(self.ledger, self.entity, self.record)[0]
        if not await self.app.confirm(tr("confirm_delete", entity=tr(self.ent.label_key),
                                         name=name)):
            return
        ok, _ = await self.app.guarded(self.ledger.delete, self.entity, self.record["id"])
        if ok:
            self.app.back()

    async def record_payment(self, w):
        r = self.record
        if not await self.app.confirm(tr("confirm_record_payment", name=r["name"],
                                         amount=self.ledger.fmt(r["amount_minor"], r["currency"]),
                                         date=r["next_renewal"])):
            return
        ok, _ = await self.app.guarded(self.ledger.record_subscription_payment, r["id"])
        if ok:
            await self.app.info(tr("msg_payment_recorded"))
            self.app.back()

    async def reveal(self, w):
        ok, value = await self.app.guarded(self.ledger.get_secret, self.record["id"], "reveal")
        if ok:
            if value is None:
                await self.app.error(tr("err_secret_missing"))
            else:
                await self.app.info(tr("secret_revealed", label=self.record["label"],
                                       value=value), tr("btn_reveal_secret"))

    async def copy(self, w):
        ok, value = await self.app.guarded(self.ledger.get_secret, self.record["id"], "copy")
        if not ok:
            return
        if value is None:
            await self.app.error(tr("err_secret_missing"))
            return
        if not platform.copy_text(self.app, value):
            await self.app.error(tr("err_vault_unavailable", detail="clipboard"))
            return
        secs = int(self.ledger.get_setting("clipboard_clear_seconds") or 20)
        self.app.schedule_clipboard_clear(value, secs)
        await self.app.info(tr("msg_copied", seconds=secs))

    async def clear_secret(self, w):
        if not await self.app.confirm(tr("confirm_clear_secret", label=self.record["label"])):
            return
        ok, _ = await self.app.guarded(self.ledger.clear_secret, self.record["id"])
        if ok:
            self.app.back()


# ---------------------------------------------------------------- reports
class ReportsPage(Page):
    title_key = "nav_reports"
    root = True

    def __init__(self, app):
        super().__init__(app)
        self.period = "monthly"
        self.anchor = date.today()
        self.report = None

    def build(self):
        self.p_sel = selection([(p, tr(f"report_{p}")) for p in ("daily", "monthly", "yearly")],
                               self.period, flex=1)
        self.a_in = toga.DateInput(value=self.anchor, style=Pack(flex=1))
        out = [label(tr("col_period")), self.p_sel, label(tr("report_anchor"), margin=(6, 0, 0, 0)),
               self.a_in, button(tr("btn_generate"), self.generate, primary=True,
                                 margin=(8, 0, 2, 0)),
               row(*[button(fmt.upper(), lambda w, f=fmt: self.export(f), flex=1,
                            margin=(2, 2)) for fmt in ("csv", "xlsx", "json")]),
               button(tr("nav_report_schedules"),
                      lambda w: self.app.push(EntityListPage(self.app, "report_schedules")))]
        rep = self.report
        if rep:
            out.append(heading(tr("report_range_label", title=tr(f"report_{rep['type']}"),
                                  start=rep["start"], end=rep["end"])))
            for name, cols in reports.SECTIONS:
                out.append(label(tr(f"report_sec_{name}"), bold=True, margin=(8, 0, 2, 0)))
                rows = rep[name]
                if not rows:
                    out.append(para("-"))
                for r in rows[:60]:
                    out.append(para(" · ".join(f"{tr('col_' + c)}: {reports._loc(r.get(c, ''), c, None)}"
                                               for c in cols if r.get(c) not in (None, "")),
                                    color=None, margin=(1, 0)))
                if len(rows) > 60:
                    out.append(para(tr("m_more_rows", shown=60, total=len(rows))))
        files = sorted(self.ledger.paths.reports.glob("*.*"), key=lambda p: p.stat().st_mtime,
                       reverse=True)[:20]
        if files:
            out.append(heading(tr("m_report_files")))
            for p in files:
                out.append(button(f"⤓ {p.name}", lambda w, p=p: self.app.save_copy(p)))
        return self.scroll(*out)

    def _read(self):
        self.period = sel_key(self.p_sel)
        self.anchor = self.a_in.value

    async def generate(self, w):
        self._read()
        ok, rep = await self.app.guarded(reports.build_report, self.ledger, self.period,
                                         self.anchor.isoformat())
        if ok:
            self.report = rep
            self.app.rerender()
        return rep if ok else None

    async def export(self, fmt):
        self._read()
        ok, rep = await self.app.guarded(reports.build_report, self.ledger, self.period,
                                         self.anchor.isoformat())
        if not ok:
            return None
        self.report = rep
        path = self.ledger.paths.reports / f"report-{rep['type']}-{rep['start']}.{fmt}"
        ok, res = await self.app.guarded(reports.write_report, rep, fmt, path)
        if not ok:
            return None
        with db.transaction(self.ledger.conn):
            self.ledger._audit("report.export", "report", path.name,
                               {"period": rep["type"], "start": rep["start"], "format": fmt})
        self.app.rerender()
        await self.app.save_copy(path)
        return path


# ---------------------------------------------------------------- audit
class AuditPage(Page):
    title_key = "nav_audit"
    root = True

    def __init__(self, app):
        super().__init__(app)
        self.search = ""
        self.actor = ""
        self.rows = []

    def build(self):
        self.s_in = toga.TextInput(value=self.search, placeholder=tr("search_placeholder"),
                                   on_confirm=self._search, style=Pack(flex=1))
        actor = selection([("", tr("filter_all", what=tr("col_actor_type")))] +
                          [(a, tr(f"v_{a}")) for a in ("owner", "automation", "system")],
                          self.actor, self._actor, flex=1)
        ok = True
        try:
            self.rows = self.ledger.audit_log(self.search, self.actor, limit=300)
        except AppError as exc:
            ok = False
            self.rows = []
            self.app.later_error(exc.message())
        data = [{"title": f"{r['action']}  {tr('ent_' + r['entity'])} {r['entity_id']}",
                 "subtitle": f"{r['ts']} · {tr('v_' + r['actor_type'])} {r['actor_name']}"
                             + (f" · #{r['approval_id']}" if r["approval_id"] else ""),
                 "icon": None, "idx": i} for i, r in enumerate(self.rows)]
        lst = toga.DetailedList(data=data, on_select=self._details, style=Pack(flex=1))
        top = col(row(self.s_in, button("🔍", self._search, width=60, margin=(0, 0, 0, 4))),
                  row(actor, button(tr("btn_verify_audit"), self.verify, margin=(0, 0, 0, 4))),
                  margin=(8, 12, 4, 12))
        foot = para(tr("rows_count", count=len(self.rows)) if ok else "", margin=(4, 12))
        return col(top, lst, foot, flex=1)

    def _search(self, w):
        self.search = self.s_in.value.strip()
        self.app.rerender()

    def _actor(self, w):
        self.actor = sel_key(w)
        self.app.rerender()

    async def _details(self, w):
        if w.selection is None:
            return
        r = self.rows[w.selection.idx]
        try:
            det = json.dumps(json.loads(r["details"]), indent=1, ensure_ascii=False)
        except ValueError:
            det = r["details"]
        await self.app.info(f"{r['action']}  #{r['id']}\n{r['ts']}\n"
                            f"{r['actor_name']} ({r['actor_id']})\nhash {r['hash'][:16]}…\n\n"
                            f"{det[:3000]}", tr("m_details"))

    async def verify(self, w):
        res = self.ledger.verify_audit()
        if res["ok"]:
            await self.app.info(tr("audit_ok", count=res["checked"]))
        else:
            await self.app.error(tr("audit_broken", id=res["first_bad_id"]))
        return res


# ---------------------------------------------------------------- automation
class AutomationPage(Page):
    title_key = "nav_automation"
    root = True

    def __init__(self, app):
        super().__init__(app)
        self.pending_only = True

    def build(self):
        led = self.ledger
        out = [para(tr("m_token_android_note")),
               heading(tr("approvals_title")),
               toga.Switch(tr("v_pending"), value=self.pending_only, on_change=self._pending)]
        approvals = led.list_approvals("pending" if self.pending_only else "")
        if not approvals:
            out.append(para(tr("m_no_rows")))
        for r in approvals:
            out.append(button(f"#{r['id']} {tr('v_' + r['status'])} · {r['operation']} · "
                              f"{r.get('token_name', '')}",
                              lambda w, r=r: self.app.push(ApprovalPage(self.app, r))))
        out.append(heading(tr("tokens_title")))
        tokens = led.list_tokens()
        if not tokens:
            out.append(para(tr("m_no_rows")))
        for t in tokens:
            state = f" · {tr('col_revoked')} {t['revoked_at'][:10]}" if t["revoked_at"] else ""
            out.append(button(f"{t['name']} ({t['token_prefix']}…){state}",
                              lambda w, t=t: self.revoke(t), enabled=not t["revoked_at"]))
            out.append(para(", ".join(t["scopes"]), margin=(0, 0, 4, 0)))
        return self.scroll(*out)

    def _pending(self, w):
        self.pending_only = bool(w.value)
        self.app.rerender()

    async def revoke(self, t):
        if t["revoked_at"] or not await self.app.confirm(tr("confirm_revoke", name=t["name"])):
            return
        ok, _ = await self.app.guarded(self.ledger.revoke_token, t["id"])
        if ok:
            self.app.rerender()


class ApprovalPage(Page):
    def __init__(self, app, approval: dict):
        super().__init__(app)
        self.r = approval

    def title(self):
        return f"{tr('approvals_title')} #{self.r['id']}"

    def build(self):
        r = self.r
        text = (f"{tr('col_status')}: {tr('v_' + r['status'])}\n"
                f"{tr('col_requester')}: {r.get('token_name', '')}\n"
                f"{tr('col_operation')}: {r['operation']}\n"
                f"{tr('col_requested')}: {r['requested_at']}\n"
                f"{tr('col_expires')}: {r['expires_at']}\n"
                f"SHA-256: {r['op_hash']}\n\n"
                + json.dumps(r["params"], indent=1, ensure_ascii=False)[:3000])
        pending = r["status"] == "pending"
        return self.scroll(para(text, color=None),
                           button(tr("btn_approve"), lambda w: self.decide(True), primary=True,
                                  enabled=pending, margin=(10, 0, 2, 0)),
                           button(tr("btn_deny"), lambda w: self.decide(False), danger=True,
                                  enabled=pending))

    async def decide(self, approve: bool):
        r = self.r
        text = tr("approval_confirm_text", verb=tr("btn_approve" if approve else "btn_deny"),
                  id=r["id"], requester=r.get("token_name", ""), operation=r["operation"],
                  params=json.dumps(r["params"], ensure_ascii=False)[:1500])
        if not await self.app.confirm(text, tr("approval_confirm_title")):
            return
        ok, _ = await self.app.guarded(self.ledger.decide_approval, r["id"], approve)
        if ok:
            await self.app.info(tr("msg_approved" if approve else "msg_denied", id=r["id"]))
            self.app.back()


# ---------------------------------------------------------------- backup
class BackupPage(Page):
    title_key = "nav_backup"
    root = True

    def build(self):
        led = self.ledger
        s = led.settings()
        out = [para(tr("backup_info", folder=str(led.paths.backups),
                       auto=tr("v_yes") if s["auto_backup_enabled"] else tr("v_no"),
                       hours=s["auto_backup_hours"], keep=s["backup_retention"],
                       last=s["last_backup_at"] or "-")),
               button(tr("btn_backup_now"), self.create, primary=True, margin=(8, 0, 2, 0)),
               button(tr("btn_restore_file"), self.restore_file, danger=True)]
        rows = backup.list_backups(led)
        out.append(heading(tr("nav_backup") + f" ({len(rows)})"))
        for r in rows:
            counts = ", ".join(f"{tr('ent_' + k)} {v}" for k, v in r.get("counts", {}).items()
                               if k in ("accounts", "transactions"))
            out.append(button(f"{r['file']}", lambda w, r=r: self.app.push(
                BackupItemPage(self.app, r))))
            out.append(para(f"{r.get('created_at', '')} · {tr('v_' + r.get('reason', 'manual'))} · "
                            f"{r['size'] / 1024:.0f} KB · {counts}", margin=(0, 0, 4, 0)))
        return self.scroll(*out)

    async def create(self, w):
        ok, res = await self.app.guarded(backup.create_backup, self.ledger)
        if ok:
            await self.app.info(tr("msg_backup_created", file=Path(res["file"]).name))
            self.app.rerender()
        return res if ok else None

    async def restore_file(self, w):
        async with self.app.picked(("db",)) as path:
            if path:
                await self.app.restore(path)


class BackupItemPage(Page):
    def __init__(self, app, item: dict):
        super().__init__(app)
        self.item = item

    def title(self):
        return self.item["file"]

    def build(self):
        return self.scroll(
            para(tr("m_backup_actions", file=self.item["file"]), color=None),
            button(tr("btn_verify"), self.verify, margin=(8, 0, 2, 0)),
            button(tr("m_export_backup"), lambda w: self.app.save_copy(Path(self.item["path"]))),
            button(tr("btn_restore"), self.restore, danger=True, margin=(14, 0, 2, 0)))

    async def verify(self, w):
        res = backup.verify_backup(self.item["path"])
        if res["ok"]:
            await self.app.info(tr("backup_verified", file=self.item["file"],
                                   sha=res["sha256"][:16]))
        else:
            await self.app.error(tr("err_backup_invalid", file=self.item["file"],
                                    reason=res.get("error")))
        return res

    async def restore(self, w):
        await self.app.restore(Path(self.item["path"]))


# ---------------------------------------------------------------- import/export
class ImportExportPage(Page):
    title_key = "nav_import_export"
    root = True

    def __init__(self, app):
        super().__init__(app)
        self.selected = {e: True for e in IO_ENTITIES}
        self.import_entity = None

    def build(self):
        out = [heading(tr("export_title"))]
        self.switches = {}
        for e in IO_ENTITIES:
            sw = toga.Switch(tr(f"ent_{e}"), value=self.selected[e])
            self.switches[e] = sw
            out.append(sw)
        out.append(row(*[button(tr("btn_export_fmt", fmt=f.upper()), lambda w, f=f: self.export(f),
                                flex=1, margin=(4, 2)) for f in io_formats.FORMATS]))
        out.append(para(tr("export_note")))
        out.append(heading(tr("import_title")))
        out.append(label(tr("import_entity")))
        self.ie = selection([(None, tr("import_auto_entity"))] +
                            [(e, tr(f"ent_{e}")) for e in IO_ENTITIES], self.import_entity)
        out.append(self.ie)
        out.append(button(tr("btn_import_file"), self.import_file, primary=True,
                          margin=(6, 0, 2, 0)))
        out.append(para(tr("import_note")))
        files = sorted((p for p in self.ledger.paths.exports.rglob("*") if p.is_file()),
                       key=lambda p: p.stat().st_mtime, reverse=True)[:30]
        if files:
            out.append(heading(tr("m_export_files")))
            for p in files:
                out.append(button(f"⤓ {p.relative_to(self.ledger.paths.exports)}",
                                  lambda w, p=p: self.app.save_copy(p)))
        return self.scroll(*out)

    def _read(self):
        self.selected = {e: bool(sw.value) for e, sw in self.switches.items()}
        self.import_entity = sel_key(self.ie)

    async def export(self, fmt: str):
        self._read()
        ents = [e for e, on in self.selected.items() if on]
        if not ents:
            await self.app.error(tr("err_select_entity"))
            return None
        stamp = date.today().isoformat()
        exp = self.ledger.paths.exports
        if fmt == "csv" and len(ents) > 1:
            path = exp / f"csv-{stamp}"
        elif fmt == "csv":
            path = exp / f"{ents[0]}-{stamp}.csv"
        else:
            path = exp / f"accountmanager-{stamp}.{fmt}"
        ok, res = await self.app.guarded(io_formats.export_data, self.ledger, path, fmt, ents)
        if not ok:
            return None
        self.app.rerender()
        await self.app.info(tr("export_done", files=", ".join(Path(f).name for f in res["files"]),
                               counts=json.dumps(res["counts"], ensure_ascii=False)))
        if len(res["files"]) == 1:
            await self.app.save_copy(Path(res["files"][0]))
        return res

    async def import_file(self, w):
        self._read()
        async with self.app.picked(("csv", "xlsx", "json")) as path:
            if not path:
                return None
            if not await self.app.confirm(tr("confirm_import", file=path.name)):
                return None
            fmt = path.suffix.lower().lstrip(".")
            ok, res = await self.app.guarded(io_formats.import_data, self.ledger, path, fmt,
                                             self.import_entity)
        if ok:
            lines = [f"{tr('ent_' + e)}: {tr('import_counts', **v)}"
                     for e, v in res["summary"].items()]
            await self.app.info(tr("import_done", file=res["file"]) + "\n" + "\n".join(lines))
        return res if ok else None


# ---------------------------------------------------------------- settings
class SettingsPage(Page):
    title_key = "nav_settings"
    root = True

    def build(self):
        led = self.ledger
        s = led.settings()
        self.lang = selection([("th", "ไทย"), ("en", "English")], s["language"])
        self.theme = selection([("light", tr("v_light")), ("dark", tr("v_dark"))], s["theme"])
        self.base = selection([(c, c) for c in sorted(led.currency_map())], s["base_currency"])
        self.auto = toga.Switch(tr("set_auto_backup"), value=bool(s["auto_backup_enabled"]))
        self.hours = toga.NumberInput(step=1, min=1, max=24 * 365, value=int(s["auto_backup_hours"]))
        self.keep = toga.NumberInput(step=1, min=1, max=1000, value=int(s["backup_retention"]))
        self.clip = toga.NumberInput(step=1, min=1, max=600, value=int(s["clipboard_clear_seconds"]))
        self.expiry = toga.NumberInput(step=1, min=1, max=24 * 30,
                                       value=int(s["approval_expiry_hours"]))
        self.cli = toga.Switch(tr("set_cli_confirm"), value=bool(s["cli_owner_confirm"]))
        current = set(s.get("dashboard_widgets") or WIDGETS)
        self.widgets = {k: toga.Switch(tr(f"widget_{k}"), value=k in current) for k in WIDGETS}
        out = [label(tr("set_language")), self.lang,
               label(tr("set_theme"), margin=(6, 0, 0, 0)), self.theme, para(tr("m_theme_note")),
               label(tr("set_base_currency"), margin=(6, 0, 0, 0)), self.base,
               para(tr("set_base_note")),
               self.auto, label(tr("set_backup_hours")), self.hours,
               label(tr("set_backup_retention")), self.keep,
               label(tr("set_clipboard")), self.clip,
               label(tr("set_approval_expiry")), self.expiry, self.cli,
               heading(tr("btn_customize"))] + list(self.widgets.values()) + [
               button(tr("btn_save"), self.save, primary=True, margin=(10, 0, 2, 0)),
               heading(tr("nav_settings")),
               button(tr("nav_currencies"),
                      lambda w: self.app.push(EntityListPage(self.app, "currencies"))),
               button(tr("nav_exchange_rates"),
                      lambda w: self.app.push(EntityListPage(self.app, "exchange_rates"))),
               button(tr("nav_categories"),
                      lambda w: self.app.push(EntityListPage(self.app, "categories"))),
               para(tr("about_text", version=__version__, data=str(led.paths.root),
                       vault=led.secrets.backend_name(), user=led.actor.id), margin=(10, 0))]
        return self.scroll(*out)

    async def save(self, w):
        values = {"language": sel_key(self.lang), "theme": sel_key(self.theme),
                  "base_currency": sel_key(self.base),
                  "auto_backup_enabled": bool(self.auto.value),
                  "auto_backup_hours": int(self.hours.value or 1),
                  "backup_retention": int(self.keep.value or 1),
                  "clipboard_clear_seconds": int(self.clip.value or 1),
                  "approval_expiry_hours": int(self.expiry.value or 1),
                  "cli_owner_confirm": bool(self.cli.value),
                  "dashboard_widgets": [k for k in WIDGETS if self.widgets[k].value]}
        current = self.ledger.settings()
        if current["cli_owner_confirm"] and not values["cli_owner_confirm"]:
            if not await self.app.confirm(tr("confirm_disable_cli_confirm")):
                return False
        for k, v in values.items():
            if current.get(k) != v:
                ok, _ = await self.app.guarded(self.ledger.set_setting, k, v)
                if not ok:
                    return False
        set_language(values["language"])
        await self.app.info(tr("msg_settings_saved"))
        self.app.rerender()
        return True


ROOT_PAGES = {"dashboard": DashboardPage, "reports": ReportsPage, "audit": AuditPage,
              "automation": AutomationPage, "backup": BackupPage,
              "import_export": ImportExportPage, "settings": SettingsPage}

# Sales: customers, order calculator, orders, payments, receipts, sync (shared commerce)
from . import sales as _sales  # noqa: E402
SALES = _sales.make_pages()
ROOT_PAGES["sales"] = SALES["SalesHomePage"]


# ---------------------------------------------------------------- application
_ACTIVE: "AccountManagerApp | None" = None  # the instance currently shown


class AccountManagerApp(toga.App):
    def startup(self):
        # Android may destroy and recreate the activity (seen right after the
        # first launch, and on some configuration changes); Toga then runs
        # startup() again in the same Python process. Retire the previous
        # instance so there is one database connection, one log handler and
        # one housekeeping loop, and keep any pending clipboard clear.
        global _ACTIVE
        previous, _ACTIVE = _ACTIVE, self
        self._hk_task = None
        strings.install()
        root = platform.data_root(self)
        paths = get_paths(root)
        self._setup_logging(paths.logs)
        vault = platform.FileVault(root.parent / "vault" / "secrets.json")
        self.secret_store = platform.AndroidSecretStore(vault)
        self.ledger = Ledger(paths, actor=self._owner(), secret_store=self.secret_store)
        self.secret_store.set_namespace(self.ledger.instance_id)
        set_language(self.ledger.get_setting("language"))
        try:
            if platform.IS_ANDROID:
                dm = self._impl.native.getResources().getDisplayMetrics()
                WRAP.width = max(22, int((dm.widthPixels / dm.density - 40) / 9.5))
        except Exception:  # noqa: BLE001
            log.exception("display metrics unavailable")
        self._clip_pending, self._clip_due, self._clip_gen = None, False, 0
        # temporary copies left by an operation that was killed mid-way; the
        # backups/, exports/ and reports/ archives are never touched
        try:
            n = platform.purge_staging(self)
            shared = paths.root / "staging"  # shared ledger code's read-once copies
            if shared.is_dir():
                for p in shared.iterdir():
                    p.unlink(missing_ok=True)
                    n += 1
            if n:
                log.info("removed %d stale staging item(s)", n)
        except OSError:
            log.exception("staging cleanup failed")
        self.main_window = toga.MainWindow(title=APP_DISPLAY_NAME)
        self.stack: list[Page] = []
        self.open_root("dashboard")
        self.main_window.show()
        carried = previous.retire() if previous is not None and previous is not self else None
        if carried:
            value, deadline = carried
            self.schedule_clipboard_clear(value, max(0.0, deadline - time.monotonic()))
        self._hk_task = self.loop.create_task(self._housekeeping_loop())
        self._sync_task = self.loop.create_task(_sales.sync_loop(self))

    def retire(self):
        """Stop this instance's background work and close its database
        connection. Returns (value, deadline) of a pending clipboard clear."""
        pending = getattr(self, "_clip_pending", None)
        if pending is not None:
            pending = (pending, getattr(self, "_clip_deadline", time.monotonic()))
        self._clip_gen = getattr(self, "_clip_gen", 0) + 1   # stops its clipboard worker
        self._clip_pending = None
        for name in ("_hk_task", "_sync_task"):
            task = getattr(self, name, None)
            if task is not None:
                task.cancel()
        com = getattr(self, "_commerce", None)
        if com is not None:
            com[0].close()
        led = getattr(self, "ledger", None)
        if led is not None:
            led.close()
        log.info("previous app instance retired")
        return pending

    @staticmethod
    def _owner() -> Actor:
        model = "device"
        if platform.IS_ANDROID:
            try:
                from java import jclass
                model = str(jclass("android.os.Build").MODEL)
            except Exception:  # noqa: BLE001
                pass
        return Actor("owner", f"android\\{model}", "owner")

    def _setup_logging(self, logs: Path) -> None:
        logs.mkdir(parents=True, exist_ok=True)
        h = RotatingFileHandler(logs / "app.log", maxBytes=1_000_000, backupCount=3,
                                encoding="utf-8")
        h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        h._accountmanager = True
        for old in [x for x in log.handlers if getattr(x, "_accountmanager", False)]:
            log.removeHandler(old)
            old.close()
        log.addHandler(h)
        log.setLevel(logging.INFO)
        log.info("Account Manager %s (Android UI) starting", __version__)

    # navigation ---------------------------------------------------------
    def open_root(self, key: str) -> None:
        page = ROOT_PAGES[key](self) if key in ROOT_PAGES else EntityListPage(self, key)
        self.stack = [page]
        self.render()

    def open_menu(self, w=None) -> None:
        self.stack = [MenuPage(self)]
        self.render()

    def push(self, page: Page) -> None:
        self.stack.append(page)
        self.render()

    def back(self, w=None) -> None:
        if len(self.stack) > 1:
            self.stack.pop()
            self.render()
        else:
            self.open_menu()

    def rerender(self) -> None:
        self.render()

    def show_transactions(self, **preset) -> None:
        self.push(EntityListPage(self, "transactions", preset=preset))

    @property
    def page(self) -> Page:
        return self.stack[-1]

    def render(self) -> None:
        if self._clip_due and self._clip_pending is not None:
            self.try_clear_clipboard()  # the app is in front: a good time to retry
        page = self.page
        try:
            body = page.build()
        except AppError as exc:
            body = col(para(exc.message(), color=RED), margin=12)
        except Exception as exc:  # noqa: BLE001
            log.exception("page build failed")
            body = col(para(tr("err_unexpected", detail=f"{type(exc).__name__}: {exc}"),
                            color=RED), margin=12)
        nav = button("☰" if (page.root and len(self.stack) == 1) else "←",
                     self.open_menu if (page.root and len(self.stack) == 1) else self.back,
                     width=64, margin=0)
        lang = button(tr("m_language_button"), self.toggle_language, width=72, margin=0)
        title = label(WRAP.wrap(page.title(), int(WRAP.width * 0.6)).split("\n")[0], size=17,
                      bold=True, flex=1, margin=(0, 8))
        header = row(nav, title, lang, margin=(6, 8), background_color="#e2e8f0")
        self.main_window.content = col(header, body, flex=1)
        self.current_body = body

    async def toggle_language(self, w=None):
        new = "en" if self.ledger.get_setting("language") == "th" else "th"
        ok, _ = await self.guarded(self.ledger.set_setting, "language", new)
        if ok:
            set_language(new)
            self.render()

    # dialogs -----------------------------------------------------------
    async def info(self, msg: str, title: str | None = None):
        await self.main_window.dialog(toga.InfoDialog(title or tr("dlg_info"), msg))

    async def error(self, msg: str, title: str | None = None):
        await self.main_window.dialog(toga.ErrorDialog(title or tr("dlg_error"), msg))

    async def confirm(self, msg: str, title: str | None = None) -> bool:
        return bool(await self.main_window.dialog(
            toga.ConfirmDialog(title or tr("dlg_confirm"), msg)))

    def later_error(self, msg: str) -> None:
        self.loop.create_task(self.error(msg))

    async def guarded(self, fn, *args, **kwargs):
        try:
            return True, fn(*args, **kwargs)
        except AppError as exc:
            await self.error(exc.message())
        except Exception as exc:  # noqa: BLE001
            log.error("unexpected error\n%s", traceback.format_exc())
            await self.error(tr("err_unexpected", detail=f"{type(exc).__name__}: {exc}"))
        return False, None

    # files ---------------------------------------------------------------
    # clipboard ----------------------------------------------------------
    clipboard_clear = staticmethod(platform.clear_clipboard_if)  # replaced in tests
    CLIP_RETRY_SECONDS, CLIP_GIVE_UP_SECONDS = 5, 600

    def schedule_clipboard_clear(self, value: str, secs: int) -> None:
        self._clip_pending = value
        self._clip_deadline = time.monotonic() + secs
        self._clip_gen = getattr(self, "_clip_gen", 0) + 1
        gen = self._clip_gen

        async def worker():
            await asyncio.sleep(secs)
            waited = 0
            while self._clip_gen == gen and self._clip_pending is not None:
                self.try_clear_clipboard()
                if self._clip_pending is None or waited >= self.CLIP_GIVE_UP_SECONDS:
                    break
                await asyncio.sleep(self.CLIP_RETRY_SECONDS)
                waited += self.CLIP_RETRY_SECONDS
            if self._clip_gen == gen:
                self._clip_pending = None  # forget the secret
        self._clip_due = False
        self.loop.create_task(self._mark_due(gen, secs))
        self.loop.create_task(worker())

    async def _mark_due(self, gen, secs):
        await asyncio.sleep(secs)
        if self._clip_gen == gen:
            self._clip_due = True

    def try_clear_clipboard(self) -> str | None:
        """Clear only when the clipboard still holds our text; unknown
        ownership (unreadable/empty) keeps the request for a later retry."""
        value = getattr(self, "_clip_pending", None)
        if value is None:
            return None
        try:
            action = self.clipboard_clear(self, value)
        except Exception:  # noqa: BLE001
            log.exception("clipboard clear failed")
            action = platform.UNKNOWN
        if action != platform.UNKNOWN:
            self._clip_pending = None
        log.info("clipboard check: %s", action)
        return action

    picker = staticmethod(platform.pick_file)  # replaced in tests

    @contextlib.asynccontextmanager
    async def picked(self, suffixes: tuple[str, ...]):
        """Pick a file into a private folder used by this operation only.
        The folder is removed when the block ends: success, cancel or error."""
        op_dir = platform.new_staging_dir(self)
        try:
            path = None
            try:
                path = await self.picker(self, suffixes, op_dir)
            except AppError as exc:
                await self.error(exc.message())
            except Exception as exc:  # noqa: BLE001
                log.exception("file picker failed")
                await self.error(tr("m_open_file_failed", detail=f"{type(exc).__name__}: {exc}"))
            yield path
        finally:
            platform.remove_staging_dir(op_dir)

    async def save_copy(self, path: Path) -> str | None:
        try:
            name = await platform.save_to_device(self, Path(path))
        except AppError as exc:
            await self.error(exc.message())
            return None
        except Exception as exc:  # noqa: BLE001
            log.exception("save to device failed")
            await self.error(tr("m_open_file_failed", detail=f"{type(exc).__name__}: {exc}"))
            return None
        if name:
            await self.info(tr("m_saved_to_device", file=name))
        return name

    async def restore(self, path: Path):
        if not await self.confirm(tr("confirm_restore", file=Path(path).name)):
            return None
        ok, res = await self.guarded(backup.restore_backup, self.ledger, path)
        if ok:
            set_language(self.ledger.get_setting("language"))
            await self.info(tr("restore_done", file=Path(res["restored"]).name,
                               safety=Path(res["safety_backup"]).name))
            self.open_root("dashboard")
        return res if ok else None

    # housekeeping (automatic backups, due scheduled reports) ------------
    def housekeeping(self) -> None:
        try:
            backup.run_auto_backup(self.ledger)
            done = reports.run_due_schedules(self.ledger)
            if done:
                log.info("ran %d scheduled reports", len(done))
        except Exception:  # noqa: BLE001
            log.exception("housekeeping failed")

    async def _housekeeping_loop(self):
        await asyncio.sleep(2)
        while True:
            self.housekeeping()
            await asyncio.sleep(600)


def main():
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    return AccountManagerApp(APP_DISPLAY_NAME, "io.github.mygameindie.accountmanager_mobile")
