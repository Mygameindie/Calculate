"""Android Sales screens: customers, order calculator, orders, payments,
receipts and synchronization. Same shared `commerce` package as the desktop
apps (pricing, validation, local cache/outbox, HTTPS sync client)."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from pathlib import Path

import toga
from toga.style import Pack

from accountmanager.errors import AppError
from accountmanager.money import parse_amount

from commerce import analytics, models, pricing
from commerce.local_store import LocalStore
from commerce.pricing import fmt, plain
from commerce.receipt import receipt_html, receipt_text
from commerce.sync_client import SyncClient, Transport

from .strings import tr

log = logging.getLogger("accountmanager")
SYNC_SECONDS = 120


def _ui():
    from . import app as ui   # helpers live in app.py
    return ui


def commerce_for(app):
    c = getattr(app, "_commerce", None)
    if c is None:
        store = LocalStore(app.ledger.paths.root / "commerce.db")
        client = SyncClient(store, app.secret_store)
        c = app._commerce = (store, client)
    return c


async def run_sync(app, quiet: bool = False) -> dict | None:
    store, client = commerce_for(app)
    if not (client.configured and client.signed_in):
        if not quiet:
            await app.error(tr("c_not_signed_in"))
        return None
    lock = getattr(app, "_sync_lock", None)
    if lock is None:
        lock = app._sync_lock = asyncio.Lock()
    if quiet and lock.locked():
        return None          # a background round is already running
    async with lock:
        try:
            return await asyncio.get_running_loop().run_in_executor(None, client.sync, True)
        except AppError as exc:
            if not quiet:
                await app.error(exc.message())
            return None


def status_text(client) -> str:
    s = client.status()
    state = tr("c_sync_ok") if s["last_status"] == "ok" else (
        tr("c_sync_never") if not s["last_status"] else tr("c_sync_problem"))
    return (f"{state} · {tr('c_last_sync')}: {s['last_sync_at'] or '-'}\n"
            f"{tr('c_pending')}: {s['pending']} · {tr('c_conflicts')}: {s['conflicts']} · "
            f"{tr('c_rejected')}: {s['rejected']}\n"
            f"{s['username'] or tr('c_not_signed_in')}"
            + (f" ({tr('c_role_' + s['role'])})" if s["role"] else ""))


def money(text: str, decimals: int, nullable: bool = False):
    text = (text or "").strip()
    if not text:
        return None if nullable else 0
    return parse_amount(text, decimals)


# Page classes are created lazily so this module can be imported by app.py.
def make_pages():
    ui = _ui()
    Page, col, row, label, button, para, heading, selection, sel_key = (
        ui.Page, ui.col, ui.row, ui.label, ui.button, ui.para, ui.heading, ui.selection,
        ui.sel_key)
    RED, GREEN, MUTED = ui.RED, ui.GREEN, ui.MUTED

    class SalesHomePage(Page):
        title_key = "nav_sales"
        root = True

        def __init__(self, app):
            super().__init__(app)
            self.store, self.client = commerce_for(app)

        def build(self):
            ds = self.store.dataset()
            recent = analytics.order_rows(ds)[:5]
            out = [para(status_text(self.client), color=None, margin=(0, 0, 6, 0)),
                   button(tr("c_sync_now"), self.sync, primary=True),
                   button(tr("c_connect"), lambda w: self.app.push(ConnectPage(self.app))),
                   button(tr("c_new_order"), lambda w: self.app.push(OrderFormPage(self.app))),
                   button(tr("c_tab_orders"), lambda w: self.app.push(OrderListPage(self.app))),
                   button(tr("c_tab_customers"),
                          lambda w: self.app.push(CustomerListPage(self.app))),
                   button(tr("m_biz_dashboard"),
                          lambda w: self.app.push(BizDashboardPage(self.app))),
                   button(tr("m_products"), lambda w: self.app.push(ProductListPage(self.app))),
                   button(tr("m_reports"), lambda w: self.app.push(SalesReportsPage(self.app))),
                   button(tr("c_tab_conflicts"), lambda w: self.app.push(SyncDetailPage(self.app)))]
            if recent:
                out.append(heading(tr("c_tab_orders")))
                for o in recent:
                    out.append(order_button(self.app, ds, o))
            return self.scroll(*out)

        async def sync(self, w):
            await run_sync(self.app)
            self.app.rerender()

    def order_button(app, ds, o):
        d = ds.decimals(o["currency"])
        text = (f"{o.get('code') or tr('c_pending_code')} · {o['customer_name']} · "
                f"{fmt(o['total_minor'], d, o['currency'])} · {tr('c_ps_' + o['payment_status'])}")
        return button(text, lambda w, oid=o["id"]: app.push(OrderDetailPage(app, oid)))

    class ConnectPage(Page):
        title_key = "c_connect_title"

        def __init__(self, app):
            super().__init__(app)
            self.store, self.client = commerce_for(app)

        def build(self):
            m = self.store.meta
            self.url = toga.TextInput(value=m("server_url", "") or "",
                                      placeholder="https://192.168.1.10:8443")
            self.pin = toga.TextInput(value=m("pin_sha256", "") or "",
                                      placeholder=tr("c_pin_hint"))
            self.user = toga.TextInput(value=m("username", "") or "")
            self.password = toga.PasswordInput()
            return self.scroll(
                label(tr("c_server_url")), self.url, label(tr("c_pin")), self.pin,
                button(tr("c_fetch_pin"), self.fetch_pin),
                label(tr("c_username")), self.user, label(tr("c_password")), self.password,
                para(tr("c_connect_note")),
                button(tr("c_connect"), self.connect, primary=True))

        async def fetch_pin(self, w):
            try:
                fp = await asyncio.get_running_loop().run_in_executor(
                    None, lambda: Transport(self.url.value).server_fingerprint())
            except (AppError, OSError) as exc:
                await self.app.error(exc.message() if isinstance(exc, AppError) else str(exc))
                return
            if await self.app.confirm(tr("c_confirm_pin", fp=fp)):
                self.pin.value = fp

        async def connect(self, w):
            url, pin, user, pw = (self.url.value, self.pin.value, self.user.value,
                                  self.password.value)
            self.password.value = ""

            def work():
                try:
                    self.client.configure(url, pin)
                except AppError as exc:
                    if exc.key != "err_c_cache_other_server":
                        raise
                    return "wipe?"
                self.client.login(user, pw)
                return "ok"
            try:
                res = await asyncio.get_running_loop().run_in_executor(None, work)
                if res == "wipe?":
                    if not await self.app.confirm(tr("c_confirm_wipe")):
                        return
                    await asyncio.get_running_loop().run_in_executor(
                        None, lambda: (self.client.configure(url, pin, wipe_cache=True),
                                       self.client.login(user, pw)))
            except AppError as exc:
                await self.app.error(exc.message())
                return
            await run_sync(self.app, quiet=True)
            self.app.back()

    class CustomerListPage(Page):
        title_key = "c_tab_customers"

        def __init__(self, app, pick_for=None):
            super().__init__(app)
            self.store, self.client = commerce_for(app)
            self.search = ""
            self.pick_for = pick_for

        def build(self):
            ds = self.store.dataset()
            box = toga.TextInput(value=self.search, placeholder=tr("cm_search_customers"),
                                 on_confirm=self._search)
            out = [row(box, button("🔍", self._search, width=56), margin=(0, 0, 6, 0)),
                   button("＋ " + tr("c_new_customer"),
                          lambda w: self.app.push(CustomerFormPage(self.app, None,
                                                                   self.pick_for)))]
            self.box = box
            for c in analytics.customer_rows(ds, self.search)[:200]:
                owe = ", ".join(fmt(v, ds.decimals(k), k) for k, v in c["outstanding"].items())
                text = f"{c['name']} [{c.get('code') or tr('c_pending_code')}]" + \
                    (f" · {c['phone']}" if c["phone"] else "") + (f" · {owe}" if owe else "")
                out.append(button(text, lambda w, cid=c["id"]: self._open(cid)))
            return self.scroll(*out)

        def _search(self, w):
            self.search = self.box.value
            self.app.rerender()

        def _open(self, cid):
            if self.pick_for is not None:
                self.pick_for.customer_id = cid
                self.app.back()
            else:
                self.app.push(CustomerFormPage(self.app, cid))

    class CustomerFormPage(Page):
        title_key = "c_new_customer"
        FIELDS = ("name", "phone", "email", "line_id", "address", "notes")

        def __init__(self, app, cid=None, pick_for=None):
            super().__init__(app)
            self.store, self.client = commerce_for(app)
            self.cid = cid
            self.pick_for = pick_for

        def title(self):
            return tr("c_edit_customer") if self.cid else tr("c_new_customer")

        def build(self):
            rec = self.store.get("customers", self.cid) if self.cid else {}
            self.inputs = {}
            out = []
            for k in self.FIELDS:
                w = toga.MultilineTextInput(value=rec.get(k, ""), style=Pack(height=80)) \
                    if k in ("address", "notes") else toga.TextInput(value=rec.get(k, ""))
                self.inputs[k] = w
                out += [label(tr(f"c_f_{k}") + (" *" if k == "name" else "")), w]
            self.custom = toga.MultilineTextInput(
                value="\n".join(f"{k}: {v}" for k, v in (rec.get("custom") or {}).items()),
                placeholder=tr("c_custom_hint"), style=Pack(height=80))
            out += [label(tr("c_f_custom")), self.custom,
                    button(tr("btn_save"), self.save, primary=True)]
            if self.cid:
                ds = self.store.dataset()
                st = analytics.customer_stats(ds, self.cid)
                out.insert(0, para(
                    f"{rec.get('code') or tr('c_pending_code')} · {tr('c_col_orders')} "
                    f"{st['order_count']} · {tr('c_col_spent')} "
                    f"{', '.join(fmt(v, ds.decimals(k), k) for k, v in st['spent'].items()) or '-'}"
                    f" · {tr('c_col_outstanding')} "
                    f"{', '.join(fmt(v, ds.decimals(k), k) for k, v in st['outstanding'].items()) or '-'}"
                    f" · {tr('c_col_last_purchase')} {st['last_purchase'] or '-'}"))
                out.append(button(tr("c_new_order"), lambda w: self.app.push(
                    OrderFormPage(self.app, customer_id=self.cid))))
                if self.store.can("customers:archive") or not self.store.role:
                    out.append(button(tr("m_archive"), self.archive))
                for o in st["orders"][:50]:
                    o = dict(o, **ds.order_state(o), customer_name=rec.get("name", ""))
                    out.append(order_button(self.app, ds, o))
            return self.scroll(*out)

        async def archive(self, w):
            rec = self.store.get("customers", self.cid)
            ok, _ = await self.app.guarded(self.store.update, "customers", self.cid,
                                           {"archived": not rec.get("archived")})
            if ok:
                asyncio.ensure_future(run_sync(self.app, quiet=True))
                self.app.rerender()

        def values(self) -> dict:
            d = {k: w.value for k, w in self.inputs.items()}
            custom = {}
            for line in (self.custom.value or "").splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    if k.strip():
                        custom[k.strip()] = v.strip()
            d["custom"] = custom
            return d

        async def save(self, w):
            if self.cid:
                ok, _ = await self.app.guarded(self.store.update, "customers", self.cid,
                                               self.values())
                cid = self.cid
            else:
                ok, cid = await self.app.guarded(self.store.create, "customers", self.values())
            if ok:
                if self.pick_for is not None:
                    self.pick_for.customer_id = cid
                    self.app.stack.pop()   # the picker list
                self.app.back()
                asyncio.ensure_future(run_sync(self.app, quiet=True))

    class OrderFormPage(Page):
        """Calculator: lines x quantity x price - discounts + shipping + fees, using the
        shared pricing engine; saving converts the calculation into an order."""
        title_key = "c_new_order"

        def __init__(self, app, oid=None, customer_id=None):
            super().__init__(app)
            self.store, self.client = commerce_for(app)
            self.oid = oid
            rec = self.store.get("orders", oid) if oid else None
            self.customer_id = rec["customer_id"] if rec else customer_id
            self.currency = rec["currency"] if rec else "THB"
            self.status = rec["status"] if rec else "confirmed"
            self.method = rec["payment_method"] if rec else "cash"
            d = self.dec
            if rec:
                self.lines = [{"product_name": i["product_name"], "variation": i["variation"],
                               "quantity": i["quantity"], "price": plain(i["unit_price_minor"], d),
                               "cost": plain(i.get("unit_cost_minor"), d),
                               "discount": plain(i["discount_minor"], d)
                               if i["discount_minor"] else ""} for i in rec["items"]]
                self.extra = {k: plain(rec[f"{k}_minor"], d) if rec[f"{k}_minor"] else ""
                              for k in ("discount", "shipping", "fees")}
                self.notes = rec.get("notes", "")
            else:
                self.lines = [{"product_name": "", "variation": "", "quantity": "1",
                               "price": "", "cost": "", "discount": ""}]
                self.extra = {"discount": "", "shipping": "", "fees": ""}
                self.notes = ""
            self.paid_now = ""

        @property
        def dec(self) -> int:
            return int(self.store.currencies().get(self.currency, {"decimals": 2})["decimals"])

        def title(self):
            if self.oid:
                return tr("c_edit_order", code=self.store.get("orders", self.oid).get("code")
                          or "")
            return tr("c_new_order")

        def build(self):
            cur = self.store.find("customers", self.customer_id) if self.customer_id else None
            out = [label(tr("c_customer") + " *", bold=True),
                   button(f"{cur['name']} [{cur.get('code') or tr('c_pending_code')}]" if cur
                          else tr("c_select_customer"),
                          lambda w: self.app.push(CustomerListPage(self.app, pick_for=self)))]
            self.sel_cur = selection([(c, c) for c in sorted(self.store.currencies())],
                                     self.currency, self._meta)
            self.sel_status = selection([(s, tr(f"c_st_{s}")) for s in models.ORDER_STATUSES],
                                        self.status, self._meta)
            self.sel_method = selection([(m, tr(f"c_pm_{m}")) for m in models.PAYMENT_METHODS],
                                        self.method, self._meta)
            out += [row(self.sel_cur, self.sel_status), self.sel_method,
                    heading(tr("c_items"))]
            self.line_inputs = []
            for i, ln in enumerate(self.lines):
                w = {k: toga.TextInput(value=ln[k], placeholder=tr(f"c_ic_{ik}"),
                                       on_change=self._changed, style=Pack(flex=1))
                     for k, ik in (("product_name", "product_name"), ("variation", "variation"),
                                   ("quantity", "quantity"), ("price", "unit_price"),
                                   ("cost", "unit_cost"), ("discount", "discount"))}
                self.line_inputs.append(w)
                out += [label(f"#{i + 1}", bold=True), w["product_name"],
                        row(w["variation"], w["quantity"]), row(w["price"], w["cost"]),
                        row(w["discount"], button("✕", lambda b, i=i: self._remove(i),
                                                  width=56, danger=True))]
            products = [p for p in self.store.all("products") if p.get("active", True)
                        and p["currency"] == self.currency]
            if products:
                self.sel_prod = selection([("", tr("c_pick_product"))] +
                                          [(p["id"], p["name"]) for p in products], "")
                out += [row(self.sel_prod, button("＋", self._add_product, width=56))]
            out.append(button(tr("c_add_line"), self._add_line))
            self.extra_in = {k: toga.TextInput(value=self.extra[k], on_change=self._changed)
                             for k in ("discount", "shipping", "fees")}
            for k, key in (("discount", "c_order_discount"), ("shipping", "c_shipping"),
                           ("fees", "c_fees")):
                out += [label(tr(key)), self.extra_in[k]]
            self.notes_in = toga.TextInput(value=self.notes, placeholder=tr("c_f_notes"))
            out.append(self.notes_in)
            if not self.oid:
                self.paid_in = toga.TextInput(value=self.paid_now, placeholder="0.00")
                out += [label(tr("c_paid_now")), self.paid_in]
            self.totals = label("", bold=True, margin=(8, 0))
            out.append(self.totals)
            out.append(button(tr("c_save_order"), self.save, primary=True))
            if self.oid:
                out.append(button(tr("cm_btn_pay"), lambda w: self.app.push(
                    PaymentPage(self.app, self.oid))))
                out.append(button(tr("cm_btn_receipt"), lambda w: save_receipt(self.app,
                                                                              self.oid)))
            self._recalc()
            return self.scroll(*out)

        def _collect(self) -> None:
            for ln, w in zip(self.lines, getattr(self, "line_inputs", [])):
                for k in ln:
                    ln[k] = w[k].value
            if hasattr(self, "extra_in"):
                self.extra = {k: w.value for k, w in self.extra_in.items()}
                self.notes = self.notes_in.value
                if not self.oid:
                    self.paid_now = self.paid_in.value

        def _meta(self, w):
            self._collect()
            self.currency = sel_key(self.sel_cur)
            self.status = sel_key(self.sel_status)
            self.method = sel_key(self.sel_method)
            self.app.rerender()

        def _changed(self, w):
            self._collect()
            self._recalc()

        def _add_line(self, w):
            self._collect()
            self.lines.append({"product_name": "", "variation": "", "quantity": "1",
                               "price": "", "cost": "", "discount": ""})
            self.app.rerender()

        def _add_product(self, w):
            pid = sel_key(self.sel_prod)
            if not pid:
                return
            self._collect()
            p = self.store.get("products", pid)
            d = self.dec
            self.lines.append({"product_name": p["name"],
                               "variation": (p.get("variations") or [""])[0], "quantity": "1",
                               "price": plain(p["unit_price_minor"], d),
                               "cost": plain(p.get("unit_cost_minor"), d), "discount": ""})
            self.app.rerender()

        def _remove(self, i):
            self._collect()
            if len(self.lines) > 1:
                self.lines.pop(i)
            self.app.rerender()

        def items(self) -> list[dict]:
            d = self.dec
            return [{"product_name": ln["product_name"], "variation": ln["variation"],
                     "quantity": ln["quantity"] or "1",
                     "unit_price_minor": money(ln["price"], d),
                     "unit_cost_minor": money(ln["cost"], d, nullable=True),
                     "discount_minor": money(ln["discount"], d)}
                    for ln in self.lines if any(str(v).strip() for k, v in ln.items()
                                                if k != "quantity")]

        def payload(self) -> dict:
            d = self.dec
            return {"customer_id": self.customer_id, "currency": self.currency,
                    "status": self.status, "payment_method": self.method,
                    "items": self.items(), "discount_minor": money(self.extra["discount"], d),
                    "shipping_minor": money(self.extra["shipping"], d),
                    "fees_minor": money(self.extra["fees"], d), "notes": self.notes}

        def calculation(self) -> dict:
            return pricing.calculate(self.payload())

        def _recalc(self) -> None:
            if not hasattr(self, "totals"):
                return
            try:
                t = self.calculation()
            except AppError as exc:
                self.totals.text = exc.message()
                return
            d = self.dec
            prof = fmt(t["profit_minor"], d) if t["profit_minor"] is not None else \
                tr("c_profit_unknown")
            self.totals.text = (f"{tr('c_total')}: {fmt(t['total_minor'], d, self.currency)}\n"
                                f"{tr('c_profit')}: {prof}")

        async def save(self, w):
            self._collect()
            if not self.customer_id:
                await self.app.error(tr("err_c_no_customer"))
                return

            def work():
                data = self.payload()
                if self.oid:
                    self.store.update("orders", self.oid, data)
                    return self.oid
                data["ordered_at"] = datetime.now().isoformat(timespec="minutes")
                data["source"] = "calculate-android"
                oid = self.store.create("orders", data)
                paid = money(self.paid_now, self.dec)
                if paid:
                    self.store.create("payments", {"order_id": oid, "kind": "payment",
                                                   "amount_minor": paid,
                                                   "currency": self.currency,
                                                   "method": self.method})
                return oid
            ok, oid = await self.app.guarded(work)
            if ok:
                self.oid = oid      # saving again updates this order (no duplicate)
                self.paid_now = ""
                await self.app.info(tr("c_order_saved", code=self.store.get("orders", oid)
                                       .get("code") or tr("c_pending_code")))
                asyncio.ensure_future(run_sync(self.app, quiet=True))
                self.app.rerender()

    class OrderListPage(Page):
        title_key = "c_tab_orders"

        def __init__(self, app):
            super().__init__(app)
            self.store, self.client = commerce_for(app)
            self.search = ""

        def build(self):
            ds = self.store.dataset()
            self.box = toga.TextInput(value=self.search, placeholder=tr("cm_search_orders"),
                                      on_confirm=self._search)
            out = [row(self.box, button("🔍", self._search, width=56))]
            for o in analytics.filter_orders(ds, search=self.search)[:200]:
                out.append(order_button(self.app, ds, o))
            return self.scroll(*out)

        def _search(self, w):
            self.search = self.box.value
            self.app.rerender()

    class OrderDetailPage(Page):
        title_key = "c_tab_orders"

        def __init__(self, app, oid):
            super().__init__(app)
            self.store, self.client = commerce_for(app)
            self.oid = oid

        def title(self):
            return self.store.get("orders", self.oid).get("code") or tr("c_pending_code")

        def build(self):
            ds = self.store.dataset()
            text = receipt_text(ds, self.oid)
            o = ds.orders[self.oid]
            out = [para(text, color=None)]
            if o.get("_pending"):
                out.append(para(tr("cm_unsynced"), color=RED))
            out += [button(tr("cm_btn_edit"), lambda w: self.app.push(
                        OrderFormPage(self.app, self.oid))),
                    button(tr("cm_btn_pay"), lambda w: self.app.push(
                        PaymentPage(self.app, self.oid)), primary=True),
                    button(tr("cm_btn_receipt"), lambda w: save_receipt(self.app, self.oid))]
            if self.store.can("payments:refund"):
                out.append(button(tr("cm_btn_refund"), lambda w: self.app.push(
                    PaymentPage(self.app, self.oid, "refund"))))
            if self.store.can("orders:cancel") and o.get("status") != "cancelled":
                out.append(button(tr("m_cancel_order"), self.cancel, danger=True))
            return self.scroll(*out)

        async def cancel(self, w):
            o = self.store.get("orders", self.oid)
            if not await self.app.confirm(tr("cm_confirm_cancel", code=o.get("code") or "")):
                return
            ok, _ = await self.app.guarded(self.store.update, "orders", self.oid,
                                           {"status": "cancelled"})
            if ok:
                asyncio.ensure_future(run_sync(self.app, quiet=True))
                self.app.rerender()

    class PaymentPage(Page):
        title_key = "c_record_payment"

        def __init__(self, app, oid, kind="payment"):
            super().__init__(app)
            self.store, self.client = commerce_for(app)
            self.oid, self.kind = oid, kind

        def title(self):
            return tr("c_record_" + self.kind)

        def build(self):
            ds = self.store.dataset()
            o = ds.orders[self.oid]
            st = ds.order_state(o)
            d = ds.decimals(o["currency"])
            self.d = d
            self.amount = toga.TextInput(value=plain(max(0, st["balance_minor"]) if
                                                     self.kind == "payment" else
                                                     st["net_paid_minor"], d))
            self.method = selection([(m, tr(f"c_pm_{m}")) for m in models.PAYMENT_METHODS],
                                    o.get("payment_method", "cash"))
            self.ref = toga.TextInput(placeholder=tr("c_reference"))
            return self.scroll(
                para(tr("c_payment_for", code=o.get("code") or tr("c_pending_code"),
                        total=fmt(o["total_minor"], d, o["currency"]),
                        balance=fmt(st["balance_minor"], d)), color=None),
                label(tr("c_amount") + f" ({o['currency']})"), self.amount,
                label(tr("c_method")), self.method, self.ref,
                button(tr("btn_save"), self.save, primary=True))

        async def save(self, w):
            o = self.store.get("orders", self.oid)
            ok, _ = await self.app.guarded(lambda: self.store.create("payments", {
                "order_id": self.oid, "kind": self.kind,
                "amount_minor": money(self.amount.value, self.d), "currency": o["currency"],
                "method": sel_key(self.method), "reference": self.ref.value}))
            if ok:
                asyncio.ensure_future(run_sync(self.app, quiet=True))
                self.app.back()

    class SyncDetailPage(Page):
        title_key = "c_tab_sync"

        def __init__(self, app):
            super().__init__(app)
            self.store, self.client = commerce_for(app)

        def build(self):
            out = [para(status_text(self.client), color=None),
                   button(tr("c_sync_now"), self.sync, primary=True),
                   heading(tr("c_tab_conflicts"))]
            for c in self.store.conflicts():
                out.append(para(f"{c['entity']} {c['record_id'][:8]} "
                                f"({tr('c_server_rev')} {c['server_revision']})", color=RED))
                out.append(row(
                    button(tr("c_keep_mine"), lambda w, op=c["op_id"]: self.resolve(op, "mine"),
                           flex=1),
                    button(tr("c_keep_server"),
                           lambda w, op=c["op_id"]: self.resolve(op, "server"), flex=1)))
            for o in self.store.outbox():
                if o["status"] == "rejected":
                    out.append(para(f"{o['op']} {o['entity']} {o['record_id'][:8]}: "
                                    f"{o['last_error']}", color=RED))
                    out.append(button(tr("c_discard_rejected"),
                                      lambda w, op=o["op_id"]: self.discard(op)))
            out.append(heading(tr("c_tab_outbox")))
            for o in self.store.outbox():
                out.append(para(f"[{tr('c_os_' + o['status'])}] {o['op']} {o['entity']} "
                                f"{o['record_id'][:8]}"))
            out.append(heading(tr("c_tab_log")))
            for e in self.store.sync_log(30):
                out.append(para(f"{e['ts'][5:16]} {e['event']} {e['detail'][:80]}"))
            if self.client.signed_in:
                out.append(button(tr("c_sign_out"), self.sign_out, danger=True))
            return self.scroll(*out)

        async def sync(self, w):
            await run_sync(self.app)
            self.app.rerender()

        async def resolve(self, op, keep):
            ok, _ = await self.app.guarded(self.store.resolve_conflict, op, keep)
            if ok:
                await run_sync(self.app, quiet=True)
                self.app.rerender()

        async def discard(self, op):
            if await self.app.confirm(tr("c_confirm_discard")):
                await self.app.guarded(self.store.discard_rejected, op)
                self.app.rerender()

        async def sign_out(self, w):
            if await self.app.confirm(tr("c_confirm_sign_out")):
                await asyncio.get_running_loop().run_in_executor(None, self.client.logout)
                self.app.rerender()

    class BizDashboardPage(Page):
        """Same figures as the desktop business dashboard (shared analytics)."""
        title_key = "m_biz_dashboard"
        PERIODS = ("this_month", "today", "this_week", "this_year", "all")

        def __init__(self, app):
            super().__init__(app)
            self.store, self.client = commerce_for(app)
            self.period = "this_month"
            self.currency = None
            self.customer_id = None

        def range(self):
            from datetime import date, timedelta
            t = date.today()
            if self.period == "today":
                return t.isoformat(), t.isoformat()
            if self.period == "this_week":
                s0 = t - timedelta(days=t.weekday())
                return s0.isoformat(), (s0 + timedelta(days=6)).isoformat()
            if self.period == "this_month":
                return t.replace(day=1).isoformat(), t.isoformat()
            if self.period == "this_year":
                return t.replace(month=1, day=1).isoformat(), t.isoformat()
            return None, None

        def build(self):
            ds = self.store.dataset()
            codes = analytics.currencies_in_use(ds)
            cur = self.currency if self.currency in codes else codes[0]
            f, t = self.range()
            d = analytics.dashboard(ds, cur, f, t, self.customer_id)
            dec = d["decimals"]
            custs = [("", tr("cm_all_customers"))] + sorted(
                ((c["id"], c["name"]) for c in ds.customers.values()), key=lambda x: x[1])
            out = [row(selection([(p, tr(f"cm_period_{p}")) for p in self.PERIODS],
                                 self.period, self._period, flex=1),
                       selection([(c, c) for c in codes], cur, self._cur, width=110)),
                   selection(custs, self.customer_id or "", self._cust)]
            cards = [("cm_card_total_customers", d["total_customers"]),
                     ("cm_card_new_customers", d["new_customers"]),
                     ("cm_card_returning_customers", d["returning_customers"]),
                     ("cm_card_total_orders", d["total_orders"]),
                     ("cm_card_revenue", fmt(d["revenue"], dec, cur)),
                     ("cm_card_profit", fmt(d["profit"], dec, cur)),
                     ("cm_card_outstanding", fmt(d["outstanding"], dec, cur)),
                     ("cm_card_average_order_value", fmt(d["average_order_value"], dec, cur))]
            cards += [(f"cm_card_{k}", fmt(d["periods"][k], dec, cur))
                      for k in ("daily", "weekly", "monthly", "yearly")]
            for k, v in cards:
                out.append(row(label(tr(k), flex=1, font_size=14), label(str(v), bold=True),
                               margin=(4, 4), background_color="#f1f5f9"))
            out.append(para(tr("cm_profit_note", known=d["profit_known_orders"],
                               total=d["total_orders"])))
            out.append(heading(tr("cm_sales_trend")))
            top = max([b["revenue"] for b in d["trend"]] + [1])
            for b in d["trend"]:
                out.append(label(f"{b['bucket']}  {fmt(b['revenue'], dec)}"))
                out.append(toga.ProgressBar(max=top, value=b["revenue"]))
            out.append(heading(tr("cm_best_products")))
            for b in d["best_products"]:
                out.append(para(f"{b['name']} · {b['quantity']:g} · {fmt(b['revenue'], dec)}",
                                color=None))
            out.append(heading(tr("cm_top_customers")))
            for c in d["top_customers"]:
                out.append(button(f"{c['name']} · {fmt(c['revenue'], dec)}",
                                  lambda w, cid=c["customer_id"]: self.app.push(
                                      CustomerFormPage(self.app, cid))))
            out.append(heading(tr("cm_status_distribution")))
            for st, n in d["status_distribution"].items():
                out.append(para(f"{tr('c_st_' + st)}: {n}", color=None))
            return self.scroll(*out)

        def _period(self, w):
            self.period = sel_key(w)
            self.app.rerender()

        def _cur(self, w):
            self.currency = sel_key(w)
            self.app.rerender()

        def _cust(self, w):
            self.customer_id = sel_key(w) or None
            self.app.rerender()

    class ProductListPage(Page):
        title_key = "m_products"

        def __init__(self, app):
            super().__init__(app)
            self.store, self.client = commerce_for(app)

        def build(self):
            ds = self.store.dataset()
            out = []
            if self.store.can("products:write") or not self.store.role:
                out.append(button("＋ " + tr("m_new_product"),
                                  lambda w: self.app.push(ProductFormPage(self.app))))
            for p in sorted(ds.products.values(), key=lambda p: p["name"].lower()):
                dd = ds.decimals(p["currency"])
                cost = fmt(p["unit_cost_minor"], dd) if p.get("unit_cost_minor") is not None \
                    else tr("c_unknown")
                out.append(button(f"{p['name']} · {fmt(p['unit_price_minor'], dd, p['currency'])}"
                                  f" · {tr('c_cost')} {cost}"
                                  + ("" if p.get("active", True) else f" · {tr('v_inactive')}"),
                                  lambda w, pid=p["id"]: self.app.push(
                                      ProductFormPage(self.app, pid))))
            if not ds.products:
                out.append(para(tr("m_no_rows")))
            return self.scroll(*out)

    class ProductFormPage(Page):
        title_key = "m_products"

        def __init__(self, app, pid=None):
            super().__init__(app)
            self.store, self.client = commerce_for(app)
            self.pid = pid

        def build(self):
            r = self.store.get("products", self.pid) if self.pid else {}
            self.currency = r.get("currency", "THB")
            dd = int(self.store.currencies().get(self.currency, {"decimals": 2})["decimals"])
            self.dd = dd
            self.name = toga.TextInput(value=r.get("name", ""))
            self.sku = toga.TextInput(value=r.get("sku", ""))
            self.vars = toga.TextInput(value=" | ".join(r.get("variations") or []),
                                       placeholder="S | M | L")
            self.cur = selection([(c, c) for c in sorted(self.store.currencies())],
                                 self.currency)
            self.cur.enabled = not self.pid
            self.price = toga.TextInput(value=plain(r.get("unit_price_minor"), dd) if r else "")
            self.cost = toga.TextInput(value=plain(r.get("unit_cost_minor"), dd) if r else "",
                                       placeholder=tr("cm_cost_hint"))
            self.active = toga.Switch(tr("cm_active"), value=r.get("active", True))
            can = self.store.can("products:write") or not self.store.role
            out = [label(tr("c_f_name") + " *"), self.name, label(tr("cm_sku")), self.sku,
                   label(tr("c_variation")), self.vars, label(tr("f_currency")), self.cur,
                   label(tr("c_unit_price")), self.price, label(tr("c_unit_cost")), self.cost,
                   self.active]
            if can:
                out.append(button(tr("btn_save"), self.save, primary=True))
            return self.scroll(*out)

        async def save(self, w):
            def work():
                code = sel_key(self.cur)
                dd = int(self.store.currencies()[code]["decimals"])
                data = {"name": self.name.value, "sku": self.sku.value, "currency": code,
                        "variations": [x.strip() for x in self.vars.value.split("|")
                                       if x.strip()],
                        "unit_price_minor": money(self.price.value or "0", dd),
                        "unit_cost_minor": money(self.cost.value, dd, nullable=True),
                        "active": bool(self.active.value)}
                if self.pid:
                    return self.store.update("products", self.pid, data)
                return self.store.create("products", data)
            ok, _ = await self.app.guarded(work)
            if ok:
                asyncio.ensure_future(run_sync(self.app, quiet=True))
                self.app.back()

    class SalesReportsPage(Page):
        """The six shared reports; saved as CSV, Excel or printable HTML."""
        title_key = "m_reports"

        def __init__(self, app):
            super().__init__(app)
            self.store, self.client = commerce_for(app)
            self.kind = "sales"
            self.period = "this_month"

        def build(self):
            from . import app as appmod  # noqa: F401
            ds = self.store.dataset()
            f, t = BizDashboardPage.range(self)
            rep = analytics.report(ds, self.kind, date_from=f, date_to=t)
            self.rep = rep
            from commerce import io as cio
            cols, rows = cio.report_table(ds, rep)
            out = [selection([(k, tr(f"c_report_{k}")) for k in analytics.REPORTS], self.kind,
                             self._kind),
                   selection([(p, tr(f"cm_period_{p}")) for p in BizDashboardPage.PERIODS],
                             self.period, self._period),
                   label(tr("cm_count", count=len(rows)), bold=True)]
            for r in rows[:200]:
                out.append(para(" · ".join(f"{c}: {v}" for c, v in zip(cols, r) if v != ""),
                                color=None, margin=(2, 0)))
            from commerce.receipt import report_totals
            for code, vals in report_totals(rep).items():
                out.append(para(f"{code}: " + ", ".join(
                    f"{tr('c_col_' + k)} {fmt(v, ds.decimals(code))}" for k, v in vals.items()),
                    color=None))
            out += [button(tr("m_save_report") + " CSV", lambda w: self.save("csv")),
                    button(tr("m_save_report") + " Excel", lambda w: self.save("xlsx")),
                    button(tr("m_save_report") + " HTML", lambda w: self.save("html"))]
            return self.scroll(*out)

        def _kind(self, w):
            self.kind = sel_key(w)
            self.app.rerender()

        def _period(self, w):
            self.period = sel_key(w)
            self.app.rerender()

        async def save(self, fmt_):
            from commerce import io as cio
            from commerce.receipt import report_html
            ds = self.store.dataset()
            out = self.app.ledger.paths.exports / (
                f"{self.kind}-{datetime.now():%Y%m%d-%H%M}.{fmt_}")
            if fmt_ == "csv":
                cio.write_csv(out, *cio.report_table(ds, self.rep))
            elif fmt_ == "xlsx":
                cio.write_xlsx(out, {self.kind: cio.report_table(ds, self.rep)})
            else:
                out.write_text(report_html(ds, self.rep, tr("c_report_" + self.kind)),
                               encoding="utf-8")
            return await self.app.save_copy(out)

    async def save_receipt(app, oid):
        store, _ = commerce_for(app)
        o = store.get("orders", oid)
        out = app.ledger.paths.exports / f"receipt-{o.get('code') or oid[:8]}.html"
        out.write_text(receipt_html(store.dataset(), oid), encoding="utf-8")
        return await app.save_copy(out)

    return {"SalesHomePage": SalesHomePage, "ConnectPage": ConnectPage,
            "CustomerListPage": CustomerListPage, "CustomerFormPage": CustomerFormPage,
            "OrderFormPage": OrderFormPage, "OrderListPage": OrderListPage,
            "OrderDetailPage": OrderDetailPage, "PaymentPage": PaymentPage,
            "SyncDetailPage": SyncDetailPage, "save_receipt": save_receipt,
            "BizDashboardPage": BizDashboardPage, "ProductListPage": ProductListPage,
            "ProductFormPage": ProductFormPage, "SalesReportsPage": SalesReportsPage}


async def sync_loop(app):
    await asyncio.sleep(5)
    while True:
        try:
            await run_sync(app, quiet=True)
        except Exception:  # noqa: BLE001
            log.exception("background sync failed")
        await asyncio.sleep(SYNC_SECONDS)


__all__ = ["commerce_for", "make_pages", "run_sync", "sync_loop", "Path"]
