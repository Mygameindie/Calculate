"""Customer Manager sections."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path

from PySide6.QtCharts import (QBarCategoryAxis, QBarSeries, QBarSet, QChart, QChartView,
                              QPieSeries, QValueAxis)
from PySide6.QtCore import QDate, Qt
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDateEdit, QDialog,
                               QDialogButtonBox, QFormLayout, QFrame, QGridLayout, QGroupBox,
                               QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget,
                               QPushButton, QScrollArea, QSpinBox, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

from accountmanager.errors import AppError
from accountmanager.gui import ui
from accountmanager.i18n import tr
from accountmanager.money import parse_amount, to_decimal

from commerce import analytics, io, models, roles
from commerce.pricing import fmt, plain
from commerce.qt.widgets import (CheckList, CustomerDialog, OrderDialog, PaymentDialog,
                                 SyncPanel, fill_customers, html_to_pdf, print_html,
                                 run_dialog, save_receipt, searchable)
from commerce.qt.tables import fill_table, make_table, per_currency, selected_id
from commerce.receipt import report_html


def date_edit(empty_min: bool = True) -> QDateEdit:
    w = QDateEdit()
    w.setCalendarPopup(True)
    w.setDisplayFormat("yyyy-MM-dd")
    w.setMinimumDate(QDate(2000, 1, 1))
    w.setSpecialValueText(tr("c_any_date"))
    w.setDate(w.minimumDate() if empty_min else QDate.currentDate())
    return w


def date_value(w: QDateEdit) -> str | None:
    return None if w.date() == w.minimumDate() else w.date().toString("yyyy-MM-dd")


class Page(QWidget):
    key = ""
    title_key = ""   # default: cm_nav_<key>; the one-app shell uses nav_<page_key>

    def __init__(self, main):
        super().__init__()
        self.main = main
        self.store = main.store
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(18, 14, 18, 14)
        self.title = QLabel(tr(self.title_key or f"cm_nav_{self.key}"))
        self.title.setObjectName("title")
        self.lay.addWidget(self.title)
        self.layout_ = self.lay

    def refresh(self) -> None:
        pass

    def changed(self) -> None:
        self.main.data_changed(self)

    def can(self, perm: str) -> bool:
        role = self.store.role
        return not role or roles.allowed(role, perm)


# ---------------------------------------------------------------- dashboard
PERIODS = ("this_month", "today", "this_week", "this_year", "last_30", "all", "custom")


class Card(QFrame):
    def __init__(self, title: str):
        super().__init__()
        self.setObjectName("card")
        v = QVBoxLayout(self)
        t = QLabel(title)
        t.setObjectName("cardTitle")
        self.value = QLabel("-")
        self.value.setObjectName("cardValue")
        self.value.setWordWrap(True)
        v.addWidget(t)
        v.addWidget(self.value)


class DashboardPage(Page):
    key = "dashboard"
    CARDS = ("total_customers", "new_customers", "returning_customers", "total_orders",
             "revenue", "profit", "outstanding", "average_order_value", "daily", "weekly",
             "monthly", "yearly")

    def __init__(self, main):
        super().__init__(main)
        bar = QHBoxLayout()
        self.currency = QComboBox()
        self.period = QComboBox()
        for p in PERIODS:
            self.period.addItem(tr(f"cm_period_{p}"), p)
        self.d_from, self.d_to = date_edit(), date_edit(False)
        self.customer = QComboBox()
        searchable(self.customer)
        self.gran = QComboBox()
        for g in ("day", "week", "month", "year"):
            self.gran.addItem(tr(f"cm_gran_{g}"), g)
        self.gran.setCurrentIndex(2)
        for lbl, w in ((tr("f_currency"), self.currency), (tr("cm_period"), self.period),
                       ("", self.d_from), ("–", self.d_to), (tr("c_customer"), self.customer),
                       (tr("cm_group_by"), self.gran)):
            if lbl:
                bar.addWidget(QLabel(lbl))
            bar.addWidget(w)
        bar.addStretch(1)
        self.lay.addLayout(bar)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        self.body = QVBoxLayout(body)
        scroll.setWidget(body)
        self.lay.addWidget(scroll, 1)
        grid = QGridLayout()
        self.cards = {}
        for i, k in enumerate(self.CARDS):
            c = Card(tr(f"cm_card_{k}"))
            self.cards[k] = c
            grid.addWidget(c, i // 6, i % 6)
        self.body.addLayout(grid)
        self.note = QLabel("")
        self.note.setObjectName("muted")
        self.note.setWordWrap(True)
        self.body.addWidget(self.note)
        charts = QHBoxLayout()
        self.trend = QChartView()
        self.trend.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.trend.setMinimumHeight(300)
        self.pie = QChartView()
        self.pie.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.pie.setMinimumHeight(300)
        charts.addWidget(self.trend, 3)
        charts.addWidget(self.pie, 2)
        self.body.addLayout(charts)
        lists = QHBoxLayout()
        self.best = make_table("bestProducts")
        self.top = make_table("topCustomers")
        for title, w in ((tr("cm_best_products"), self.best),
                         (tr("cm_top_customers"), self.top)):
            g = QGroupBox(title)
            gv = QVBoxLayout(g)
            gv.addWidget(w)
            w.setMinimumHeight(220)
            lists.addWidget(g)
        self.body.addLayout(lists)
        self.top.cellDoubleClicked.connect(self._open_customer)
        for w in (self.currency, self.period, self.customer, self.gran):
            w.currentIndexChanged.connect(self.refresh)
        self.d_from.dateChanged.connect(self.refresh)
        self.d_to.dateChanged.connect(self.refresh)
        self.data: dict = {}
        self._buckets: list[str] = []

    def range(self) -> tuple[str | None, str | None]:
        p = self.period.currentData()
        t = date.today()
        custom = p == "custom"
        self.d_from.setVisible(custom)
        self.d_to.setVisible(custom)
        if p == "today":
            return t.isoformat(), t.isoformat()
        if p == "this_week":
            s = t - timedelta(days=t.weekday())
            return s.isoformat(), (s + timedelta(days=6)).isoformat()
        if p == "this_month":
            return t.replace(day=1).isoformat(), t.isoformat()
        if p == "this_year":
            return t.replace(month=1, day=1).isoformat(), t.isoformat()
        if p == "last_30":
            return (t - timedelta(days=29)).isoformat(), t.isoformat()
        if custom:
            return date_value(self.d_from), date_value(self.d_to)
        return None, None

    def refresh(self) -> None:
        ds = self.store.dataset()
        cur = self.currency.currentData() or self.main.settings.get("currency")
        self.currency.blockSignals(True)
        self.currency.clear()
        for c in sorted(set(analytics.currencies_in_use(ds)) | {cur}):
            self.currency.addItem(c, c)
        self.currency.setCurrentIndex(max(0, self.currency.findData(cur)))
        self.currency.blockSignals(False)
        cid = self.customer.currentData()
        fill_customers(self.customer, self.store, cid, include_archived=True)
        self.customer.setItemText(0, tr("cm_all_customers"))
        f, t = self.range()
        d = analytics.dashboard(ds, cur, f, t, self.customer.currentData(),
                                self.gran.currentData())
        self.data = d
        dec = d["decimals"]
        vals = {"total_customers": d["total_customers"], "new_customers": d["new_customers"],
                "returning_customers": d["returning_customers"],
                "total_orders": d["total_orders"], "revenue": fmt(d["revenue"], dec, cur),
                "profit": fmt(d["profit"], dec, cur), "outstanding": fmt(d["outstanding"], dec,
                                                                          cur),
                "average_order_value": fmt(d["average_order_value"], dec, cur)}
        for k in ("daily", "weekly", "monthly", "yearly"):
            vals[k] = fmt(d["periods"][k], dec, cur)
        for k, c in self.cards.items():
            c.value.setText(str(vals[k]))
        self.note.setText(tr("cm_profit_note", known=d["profit_known_orders"],
                             total=d["total_orders"]) + " · " +
                          tr("cm_refunds_note", refunds=fmt(d["refunds"], dec),
                             net=fmt(d["net_revenue"], dec), received=fmt(d["received"], dec)))
        self._charts(d)
        fill_table(self.best, [tr("c_product"), tr("c_qty"), tr("c_col_revenue")],
                   [[b["name"], f"{b['quantity']:g}", fmt(b["revenue"], dec)]
                    for b in d["best_products"]], [None] * len(d["best_products"]), {1, 2})
        fill_table(self.top, [tr("c_customer"), tr("c_col_revenue")],
                   [[c["name"], fmt(c["revenue"], dec)] for c in d["top_customers"]],
                   [c["customer_id"] for c in d["top_customers"]], {1})

    def _charts(self, d: dict) -> None:
        ch = QChart()
        ch.setTitle(tr("cm_sales_trend"))
        rev, pro = QBarSet(tr("c_col_revenue")), QBarSet(tr("c_profit"))
        self._buckets = [b["bucket"] for b in d["trend"]]
        for b in d["trend"]:
            rev.append(float(to_decimal(b["revenue"], d["decimals"])))
            pro.append(float(to_decimal(b["profit"], d["decimals"])))
        s = QBarSeries()
        s.append(rev)
        s.append(pro)
        rev.clicked.connect(self._bucket_clicked)
        ch.addSeries(s)
        ax = QBarCategoryAxis()
        ax.append(self._buckets or ["-"])
        ch.addAxis(ax, Qt.AlignmentFlag.AlignBottom)
        s.attachAxis(ax)
        ay = QValueAxis()
        ch.addAxis(ay, Qt.AlignmentFlag.AlignLeft)
        s.attachAxis(ay)
        self.trend.setChart(ch)
        pc = QChart()
        pc.setTitle(tr("cm_status_distribution"))
        ps = QPieSeries()
        for st, n in d["status_distribution"].items():
            sl = ps.append(f"{tr('c_st_' + st)} ({n})", n)
            sl.setLabelVisible(True)
        pc.addSeries(ps)
        self.pie.setChart(pc)

    def _bucket_clicked(self, index: int) -> None:
        """Click a month/day bar: open the orders of that period."""
        if index >= len(self._buckets):
            return
        b = self._buckets[index]
        try:
            if len(b) == 10:
                f = t = b
            elif len(b) == 7:
                y, m = map(int, b.split("-"))
                f = date(y, m, 1).isoformat()
                t = ((date(y + (m == 12), m % 12 + 1, 1)) - timedelta(days=1)).isoformat()
            elif len(b) == 4:
                f, t = f"{b}-01-01", f"{b}-12-31"
            else:
                return
        except ValueError:
            return
        self.main.show_orders(date_from=f, date_to=t, customer_id=self.customer.currentData())

    def _open_customer(self, row: int, col: int) -> None:
        cid = self.top.item(row, 0).data(Qt.ItemDataRole.UserRole)
        if cid:
            self.main.show_orders(customer_id=cid)


# ---------------------------------------------------------------- customers
class CustomerHistory(QDialog):
    def __init__(self, parent, store, cid: str):
        super().__init__(parent)
        ds = store.dataset()
        c = ds.customers[cid]
        st = analytics.customer_stats(ds, cid)
        self.setWindowTitle(f"{c['name']} {c.get('code', '')}")
        self.resize(820, 520)
        v = QVBoxLayout(self)
        info = QLabel(
            f"<b>{c['name']}</b> {c.get('code', '')} · {c.get('phone', '')} · "
            f"{c.get('email', '')} · LINE {c.get('line_id', '')}<br>"
            f"{tr('c_f_registered_at')}: {c.get('registered_at', '')} · "
            f"{tr('c_col_orders')}: {st['order_count']} · {tr('c_col_billed')}: "
            f"{per_currency(ds, st['billed'])} · {tr('c_col_spent')}: "
            f"{per_currency(ds, st['spent'])} · {tr('c_col_outstanding')}: "
            f"{per_currency(ds, st['outstanding'])} · {tr('c_col_last_purchase')}: "
            f"{st['last_purchase'] or '-'}<br>" +
            "<br>".join(f"{k}: {v}" for k, v in (c.get("custom") or {}).items()))
        info.setWordWrap(True)
        info.setTextFormat(Qt.TextFormat.RichText)
        v.addWidget(info)
        t = make_table("historyTable")
        rows, ids = [], []
        for o in st["orders"]:
            s = ds.order_state(o)
            d = ds.decimals(o["currency"])
            rows.append([o.get("code") or tr("c_pending_code"), o["ordered_at"].replace("T", " "),
                         tr("c_st_" + o["status"]), ", ".join(i["product_name"] for i in
                                                              o["items"])[:80],
                         fmt(o["total_minor"], d, o["currency"]), fmt(s["net_paid_minor"], d),
                         fmt(s["balance_minor"], d), tr("c_ps_" + s["payment_status"])])
            ids.append(o["id"])
        fill_table(t, [tr("c_col_code"), tr("c_ordered_at"), tr("c_status"), tr("c_items"),
                       tr("c_total"), tr("c_paid"), tr("c_balance"), tr("c_payment_status")],
                   rows, ids, {4, 5, 6})
        v.addWidget(t, 1)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)


class CustomersPage(Page):
    key = "customers"

    def __init__(self, main):
        super().__init__(main)
        bar = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("cm_search_customers"))
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.refresh)
        self.show_arch = QCheckBox(tr("cm_show_archived"))
        self.show_arch.toggled.connect(self.refresh)
        self.owing = QCheckBox(tr("cm_only_owing"))
        self.owing.toggled.connect(self.refresh)
        bar.addWidget(self.search, 2)
        bar.addWidget(self.show_arch)
        bar.addWidget(self.owing)
        self.lay.addLayout(bar)
        self.table = make_table("customersTable")
        self.table.cellDoubleClicked.connect(lambda r, c: self.edit())
        self.lay.addWidget(self.table, 1)
        row = QHBoxLayout()
        self.buttons = {}
        for key, fn in (("new", self.new), ("edit", self.edit), ("history", self.history),
                        ("orders", self.orders), ("new_order", self.new_order),
                        ("archive", self.archive), ("export", self.export_one),
                        ("erase", self.erase)):
            b = QPushButton(tr(f"cm_btn_{key}"))
            b.clicked.connect(fn)
            self.buttons[key] = b
            row.addWidget(b)
        self.buttons["new"].setObjectName("primary")
        self.buttons["erase"].setObjectName("danger")
        row.addStretch(1)
        self.lay.addLayout(row)
        self.footer = QLabel("")
        self.footer.setObjectName("muted")
        self.lay.addWidget(self.footer)

    def refresh(self) -> None:
        ds = self.store.dataset()
        rows = analytics.customer_rows(ds, self.search.text(),
                                       None if self.show_arch.isChecked() else False)
        if self.owing.isChecked():
            rows = [r for r in rows if r["outstanding"]]
        data, ids = [], []
        for r in rows:
            data.append([r.get("code") or tr("c_pending_code"), r["name"], r["phone"],
                         r["email"], r["line_id"], r["order_count"],
                         per_currency(ds, r["spent"]), per_currency(ds, r["outstanding"]),
                         r["last_purchase"] or "", r["registered_at"],
                         tr("v_yes") if r.get("archived") else ""])
            ids.append(r["id"])
        fill_table(self.table, [tr("c_col_customer_code"), tr("c_f_name"), tr("c_f_phone"),
                                tr("c_f_email"), tr("c_f_line_id"), tr("c_col_orders"),
                                tr("c_col_spent"), tr("c_col_outstanding"),
                                tr("c_col_last_purchase"), tr("c_f_registered_at"),
                                tr("cm_archived")], data, ids, {5, 6, 7})
        self.footer.setText(tr("cm_count", count=len(rows)))
        self.buttons["erase"].setVisible(self.can("customers:erase"))
        self.buttons["archive"].setEnabled(self.can("customers:archive"))

    def _sel(self):
        cid = selected_id(self.table)
        if not cid:
            ui.info(self, tr("cm_select_row"))
        return cid

    def new(self) -> None:
        dlg = CustomerDialog(self, self.store)
        if run_dialog(dlg):
            self.changed()

    def edit(self) -> None:
        cid = self._sel()
        if cid:
            dlg = CustomerDialog(self, self.store, self.store.get("customers", cid))
            if run_dialog(dlg):
                self.changed()

    def history(self) -> None:
        cid = self._sel()
        if cid:
            run_dialog(CustomerHistory(self, self.store, cid))

    def orders(self) -> None:
        cid = self._sel()
        if cid:
            self.main.show_orders(customer_id=cid)

    def new_order(self) -> None:
        cid = self._sel()
        if cid:
            dlg = OrderDialog(self, self.store, source="manager")
            dlg.editor.customer.setCurrentIndex(dlg.editor.customer.findData(cid))
            if run_dialog(dlg):
                self.changed()

    def archive(self) -> None:
        cid = self._sel()
        if not cid:
            return
        c = self.store.get("customers", cid)
        ok, _ = ui.guarded(self, self.store.update, "customers", cid,
                           {"archived": not c.get("archived")})
        if ok:
            self.changed()

    def export_one(self) -> None:
        cid = self._sel()
        if not cid:
            return
        path = ui.save_file(self, tr("cm_btn_export"), f"customer-{cid[:8]}.json", "JSON (*.json)")
        if path:
            doc = analytics.customer_export(self.store.dataset(), cid)
            Path(path).write_text(json.dumps(doc, ensure_ascii=False, indent=1),
                                  encoding="utf-8")
            self.store.log("privacy_export", cid)
            self.main.status(tr("cm_saved", path=path))

    def erase(self) -> None:
        cid = self._sel()
        if not cid:
            return
        c = self.store.get("customers", cid)
        if not ui.confirm(self, tr("cm_confirm_erase", name=c["name"])):
            return
        typed = ui.ask_text(self, tr("cm_btn_erase"), tr("cm_type_code", code=c.get("code") or
                                                          cid[:8]))
        if typed is None or typed.strip() != (c.get("code") or cid[:8]):
            return
        ok, _ = ui.guarded(self, self.store.erase_customer, cid)
        if ok:
            self.changed()


# ---------------------------------------------------------------- orders
class OrdersPage(Page):
    key = "orders"

    def __init__(self, main):
        super().__init__(main)
        f1 = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("cm_search_orders"))
        self.search.setClearButtonEnabled(True)
        self.customer = QComboBox()
        searchable(self.customer)
        self.product = QLineEdit()
        self.product.setPlaceholderText(tr("c_product"))
        self.status = QComboBox()
        self.status.addItem(tr("cm_any_status"), "")
        for s in models.ORDER_STATUSES:
            self.status.addItem(tr(f"c_st_{s}"), s)
        self.pstatus = QComboBox()
        self.pstatus.addItem(tr("cm_any_payment"), "")
        for s in models.PAYMENT_STATUSES:
            self.pstatus.addItem(tr(f"c_ps_{s}"), s)
        for w in (self.search, self.customer, self.product, self.status, self.pstatus):
            f1.addWidget(w, 2 if w in (self.search, self.customer) else 1)
        f2 = QHBoxLayout()
        self.d_from, self.d_to = date_edit(), date_edit()
        self.min_amt, self.max_amt = QLineEdit(), QLineEdit()
        self.min_amt.setPlaceholderText(tr("cm_min_amount"))
        self.max_amt.setPlaceholderText(tr("cm_max_amount"))
        self.currency = QComboBox()
        b_clear = QPushButton(tr("cm_clear_filters"))
        b_clear.clicked.connect(self.clear_filters)
        for lbl, w in ((tr("filter_date_from"), self.d_from), (tr("filter_date_to"), self.d_to),
                       ("", self.min_amt), ("", self.max_amt), (tr("f_currency"),
                                                                self.currency)):
            if lbl:
                f2.addWidget(QLabel(lbl))
            f2.addWidget(w)
        f2.addWidget(b_clear)
        f2.addStretch(1)
        self.lay.addLayout(f1)
        self.lay.addLayout(f2)
        self.table = make_table("ordersTable")
        self.table.cellDoubleClicked.connect(lambda r, c: self.edit())
        self.lay.addWidget(self.table, 1)
        row = QHBoxLayout()
        self.buttons = {}
        for key, fn in (("new_order", self.new), ("edit", self.edit), ("pay", self.pay),
                        ("refund", self.refund), ("cancel", self.cancel),
                        ("receipt", self.receipt), ("print", self.print_receipt)):
            b = QPushButton(tr(f"cm_btn_{key}"))
            b.clicked.connect(fn)
            self.buttons[key] = b
            row.addWidget(b)
        self.buttons["new_order"].setObjectName("primary")
        row.addStretch(1)
        self.lay.addLayout(row)
        self.footer = QLabel("")
        self.footer.setObjectName("muted")
        self.footer.setWordWrap(True)
        self.lay.addWidget(self.footer)
        for w in (self.customer, self.status, self.pstatus, self.currency):
            w.currentIndexChanged.connect(self.refresh)
        for w in (self.search, self.product, self.min_amt, self.max_amt):
            w.textChanged.connect(self.refresh)
        self.d_from.dateChanged.connect(self.refresh)
        self.d_to.dateChanged.connect(self.refresh)

    def clear_filters(self) -> None:
        for w in (self.search, self.product, self.min_amt, self.max_amt):
            w.blockSignals(True)
            w.clear()
            w.blockSignals(False)
        for w in (self.customer, self.status, self.pstatus, self.currency):
            w.blockSignals(True)
            w.setCurrentIndex(0)
            w.blockSignals(False)
        for w in (self.d_from, self.d_to):
            w.blockSignals(True)
            w.setDate(w.minimumDate())
            w.blockSignals(False)
        self.refresh()

    def set_filters(self, customer_id=None, date_from=None, date_to=None) -> None:
        self.clear_filters()
        if customer_id:
            fill_customers(self.customer, self.store, customer_id, include_archived=True)
        for w, v in ((self.d_from, date_from), (self.d_to, date_to)):
            if v:
                w.blockSignals(True)
                w.setDate(QDate.fromString(v, "yyyy-MM-dd"))
                w.blockSignals(False)
        self.refresh()

    def refresh(self) -> None:
        ds = self.store.dataset()
        cid = self.customer.currentData()
        fill_customers(self.customer, self.store, cid, include_archived=True)
        self.customer.setItemText(0, tr("cm_all_customers"))
        cur = self.currency.currentData()
        self.currency.blockSignals(True)
        self.currency.clear()
        self.currency.addItem(tr("cm_all_currencies"), "")
        for c in analytics.currencies_in_use(ds):
            self.currency.addItem(c, c)
        self.currency.setCurrentIndex(max(0, self.currency.findData(cur or "")))
        self.currency.blockSignals(False)
        dec = ds.decimals(self.currency.currentData() or "THB")

        def amt(w):
            try:
                return parse_amount(w.text(), dec) if w.text().strip() else None
            except AppError:
                return None
        rows = analytics.filter_orders(
            ds, search=self.search.text(), customer_id=self.customer.currentData(),
            product=self.product.text(), date_from=date_value(self.d_from),
            date_to=date_value(self.d_to), status=self.status.currentData(),
            payment_status=self.pstatus.currentData(), min_total=amt(self.min_amt),
            max_total=amt(self.max_amt), currency=self.currency.currentData())
        data, ids = [], []
        totals: dict = {}
        for o in rows:
            d = ds.decimals(o["currency"])
            data.append([o.get("code") or tr("c_pending_code"), o["ordered_at"].replace("T", " "),
                         o["customer_name"], ", ".join(f"{i['product_name']}×{i['quantity']}"
                                                       for i in o["items"])[:80],
                         tr("c_st_" + o["status"]), o["currency"], fmt(o["total_minor"], d),
                         fmt(o.get("profit_minor"), d) if o.get("profit_minor") is not None
                         else tr("c_unknown"), fmt(o["net_paid_minor"], d),
                         fmt(o["balance_minor"], d), tr("c_ps_" + o["payment_status"]),
                         tr("cm_unsynced") if o.get("_pending") else ""])
            ids.append(o["id"])
            if analytics.is_sale(o):
                t = totals.setdefault(o["currency"], [0, 0])
                t[0] += o["total_minor"]
                t[1] += max(0, o["balance_minor"])
        fill_table(self.table, [tr("c_col_code"), tr("c_ordered_at"), tr("c_customer"),
                                tr("c_items"), tr("c_status"), tr("f_currency"), tr("c_total"),
                                tr("c_profit"), tr("c_paid"), tr("c_balance"),
                                tr("c_payment_status"), tr("cm_sync_state")],
                   data, ids, {6, 7, 8, 9})
        self.footer.setText(tr("cm_count", count=len(rows)) + " · " + " · ".join(
            f"{c}: {tr('c_total')} {fmt(v[0], ds.decimals(c))}, {tr('c_balance')} "
            f"{fmt(v[1], ds.decimals(c))}" for c, v in sorted(totals.items())))
        self.buttons["refund"].setVisible(self.can("payments:refund"))
        self.buttons["cancel"].setVisible(self.can("orders:cancel"))

    def _order(self):
        oid = selected_id(self.table)
        if not oid:
            ui.info(self, tr("cm_select_row"))
            return None
        return self.store.get("orders", oid)

    def new(self) -> None:
        dlg = OrderDialog(self, self.store, source="manager")
        cid = self.customer.currentData()
        if cid:
            dlg.editor.customer.setCurrentIndex(dlg.editor.customer.findData(cid))
        if run_dialog(dlg):
            self.changed()

    def edit(self) -> None:
        o = self._order()
        if o and run_dialog(OrderDialog(self, self.store, o)):
            self.changed()

    def pay(self) -> None:
        o = self._order()
        if o and run_dialog(PaymentDialog(self, self.store, o, "payment")):
            self.changed()

    def refund(self) -> None:
        o = self._order()
        if o and run_dialog(PaymentDialog(self, self.store, o, "refund")):
            self.changed()

    def cancel(self) -> None:
        o = self._order()
        if o and ui.confirm(self, tr("cm_confirm_cancel", code=o.get("code") or "")):
            ok, _ = ui.guarded(self, self.store.update, "orders", o["id"],
                               {"status": "cancelled"})
            if ok:
                self.changed()

    def receipt(self) -> None:
        o = self._order()
        if o:
            p = save_receipt(self, self.store, o["id"], self.main.settings.get("business"))
            if p:
                self.main.status(tr("cm_saved", path=p))

    def print_receipt(self) -> None:
        o = self._order()
        if o:
            from commerce.receipt import receipt_html
            print_html(self, receipt_html(self.store.dataset(), o["id"],
                                          self.main.settings.get("business")))


# ---------------------------------------------------------------- products
class ProductDialog(QDialog):
    def __init__(self, parent, store, record=None):
        super().__init__(parent)
        self.store, self.record = store, record
        self.setWindowTitle(tr("cm_product"))
        v = QVBoxLayout(self)
        form = QFormLayout()
        r = record or {}
        self.name = QLineEdit(r.get("name", ""))
        self.sku = QLineEdit(r.get("sku", ""))
        self.vars = QLineEdit(" | ".join(r.get("variations") or []))
        self.vars.setPlaceholderText("S | M | L")
        self.currency = QComboBox()
        for c in sorted(store.currencies()):
            self.currency.addItem(c, c)
        self.currency.setCurrentIndex(max(0, self.currency.findData(r.get("currency", "THB"))))
        self.currency.setEnabled(record is None)
        d = int(store.currencies()[self.currency.currentData()]["decimals"])
        self.price = QLineEdit(plain(r.get("unit_price_minor"), d) if r else "")
        self.cost = QLineEdit(plain(r.get("unit_cost_minor"), d) if r else "")
        self.cost.setPlaceholderText(tr("cm_cost_hint"))
        self.active = QCheckBox(tr("cm_active"))
        self.active.setChecked(r.get("active", True))
        self.notes = QLineEdit(r.get("notes", ""))
        for k, w in (("c_f_name", self.name), ("cm_sku", self.sku),
                     ("c_variation", self.vars), ("f_currency", self.currency),
                     ("c_unit_price", self.price), ("c_unit_cost", self.cost),
                     ("", self.active), ("c_f_notes", self.notes)):
            form.addRow(tr(k) if k else "", w)
        v.addLayout(form)
        self.err = QLabel("")
        self.err.setObjectName("errorLabel")
        v.addWidget(self.err)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Save |
                              QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.save)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)

    def save(self) -> None:
        try:
            d = int(self.store.currencies()[self.currency.currentData()]["decimals"])
            data = {"name": self.name.text(), "sku": self.sku.text(),
                    "variations": [x.strip() for x in self.vars.text().split("|") if x.strip()],
                    "currency": self.currency.currentData(),
                    "unit_price_minor": parse_amount(self.price.text() or "0", d),
                    "unit_cost_minor": parse_amount(self.cost.text(), d)
                    if self.cost.text().strip() else None,
                    "active": self.active.isChecked(), "notes": self.notes.text()}
            if self.record:
                self.store.update("products", self.record["id"], data)
            else:
                self.store.create("products", data)
        except AppError as exc:
            self.err.setText(exc.message())
            return
        self.accept()


class ProductsPage(Page):
    key = "products"

    def __init__(self, main):
        super().__init__(main)
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("search_placeholder"))
        self.search.textChanged.connect(self.refresh)
        self.lay.addWidget(self.search)
        self.table = make_table("productsTable")
        self.table.cellDoubleClicked.connect(lambda r, c: self.edit())
        self.lay.addWidget(self.table, 1)
        row = QHBoxLayout()
        for key, fn in (("new_product", self.new), ("edit", self.edit)):
            b = QPushButton(tr(f"cm_btn_{key}"))
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch(1)
        self.lay.addLayout(row)

    def refresh(self) -> None:
        ds = self.store.dataset()
        s = self.search.text().lower()
        rows, ids = [], []
        sold = {r[0]: r for r in analytics.report(ds, "products")["rows"]}
        for p in sorted(ds.products.values(), key=lambda p: p["name"].lower()):
            if s and s not in (p["name"] + p.get("sku", "")).lower():
                continue
            d = ds.decimals(p["currency"])
            qty = sum(v[2] for k, v in sold.items() if k.split(" (")[0] == p["name"])
            rows.append([p.get("code") or tr("c_pending_code"), p["name"], p.get("sku", ""),
                         ", ".join(p.get("variations") or []), p["currency"],
                         fmt(p["unit_price_minor"], d),
                         fmt(p.get("unit_cost_minor"), d) if p.get("unit_cost_minor")
                         is not None else tr("c_unknown"), f"{qty:g}",
                         tr("v_yes") if p.get("active", True) else tr("v_no")])
            ids.append(p["id"])
        fill_table(self.table, [tr("c_col_code"), tr("c_f_name"), tr("cm_sku"),
                                tr("c_variation"), tr("f_currency"), tr("c_unit_price"),
                                tr("c_unit_cost"), tr("cm_sold_qty"), tr("cm_active")],
                   rows, ids, {5, 6, 7})

    def new(self) -> None:
        if run_dialog(ProductDialog(self, self.store)):
            self.changed()

    def edit(self) -> None:
        pid = selected_id(self.table)
        if pid and run_dialog(ProductDialog(self, self.store, self.store.get("products", pid))):
            self.changed()


# ---------------------------------------------------------------- payments
class PaymentsPage(Page):
    key = "payments"

    def __init__(self, main):
        super().__init__(main)
        bar = QHBoxLayout()
        self.d_from, self.d_to = date_edit(), date_edit()
        self.kind = QComboBox()
        self.kind.addItem(tr("cm_any_type"), "")
        for k in models.PAYMENT_KINDS:
            self.kind.addItem(tr(f"c_kind_{k}"), k)
        for lbl, w in ((tr("filter_date_from"), self.d_from), (tr("filter_date_to"), self.d_to),
                       (tr("c_kind"), self.kind)):
            bar.addWidget(QLabel(lbl))
            bar.addWidget(w)
        bar.addStretch(1)
        self.lay.addLayout(bar)
        self.table = make_table("paymentsTable")
        self.lay.addWidget(self.table, 1)
        self.footer = QLabel("")
        self.footer.setObjectName("muted")
        self.lay.addWidget(self.footer)
        self.d_from.dateChanged.connect(self.refresh)
        self.d_to.dateChanged.connect(self.refresh)
        self.kind.currentIndexChanged.connect(self.refresh)

    def refresh(self) -> None:
        ds = self.store.dataset()
        rep = analytics.report(ds, "payments", date_from=date_value(self.d_from),
                               date_to=date_value(self.d_to))
        k = self.kind.currentData()
        rows = [r for r in rep["rows"] if not k or r[4] == k]
        out, sums = [], {}
        for r in rows:
            d = ds.decimals(r[6])
            out.append([r[0], r[1].replace("T", " "), r[2], r[3], tr("c_kind_" + r[4]),
                        tr("c_pm_" + r[5]), r[6], fmt(r[7], d), r[8]])
            sums.setdefault(r[6], 0)
            sums[r[6]] += r[7] * (-1 if r[4] == "refund" else 1)
        fill_table(self.table, [tr("c_col_code"), tr("c_paid_at"), tr("c_col_order"),
                                tr("c_customer"), tr("c_kind"), tr("c_method"), tr("f_currency"),
                                tr("c_amount"), tr("c_reference")], out, [None] * len(out), {7})
        self.footer.setText(tr("cm_count", count=len(out)) + " · " + tr("cm_net_received") +
                            ": " + per_currency(ds, sums))


# ---------------------------------------------------------------- reports
class ReportsPage(Page):
    key = "reports"

    def __init__(self, main):
        super().__init__(main)
        bar = QHBoxLayout()
        self.kind = QComboBox()
        self.kind.setObjectName("reportKind")
        for k in analytics.REPORTS:
            self.kind.addItem(tr(f"c_report_{k}"), k)
        self.currency = QComboBox()
        self.customer = QComboBox()
        searchable(self.customer)
        self.d_from, self.d_to = date_edit(), date_edit()
        for lbl, w in (("", self.kind), (tr("f_currency"), self.currency),
                       (tr("c_customer"), self.customer), (tr("filter_date_from"), self.d_from),
                       (tr("filter_date_to"), self.d_to)):
            if lbl:
                bar.addWidget(QLabel(lbl))
            bar.addWidget(w)
        bar.addStretch(1)
        self.lay.addLayout(bar)
        self.table = make_table("reportTable")
        self.lay.addWidget(self.table, 1)
        self.footer = QLabel("")
        self.footer.setObjectName("muted")
        self.footer.setWordWrap(True)
        self.lay.addWidget(self.footer)
        row = QHBoxLayout()
        for key, fn in (("csv", lambda: self.export("csv")), ("xlsx", lambda: self.export("xlsx")),
                        ("pdf", lambda: self.export("pdf")), ("print", self.print_)):
            b = QPushButton(tr(f"cm_export_{key}"))
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch(1)
        self.lay.addLayout(row)
        for w in (self.kind, self.currency, self.customer):
            w.currentIndexChanged.connect(self.refresh)
        self.d_from.dateChanged.connect(self.refresh)
        self.d_to.dateChanged.connect(self.refresh)
        self.rep = None

    def build(self) -> dict:
        ds = self.store.dataset()
        return analytics.report(ds, self.kind.currentData(),
                                currency=self.currency.currentData() or "",
                                date_from=date_value(self.d_from), date_to=date_value(self.d_to),
                                customer_id=self.customer.currentData())

    def refresh(self) -> None:
        ds = self.store.dataset()
        cur = self.currency.currentData()
        self.currency.blockSignals(True)
        self.currency.clear()
        self.currency.addItem(tr("cm_all_currencies"), "")
        for c in analytics.currencies_in_use(ds):
            self.currency.addItem(c, c)
        self.currency.setCurrentIndex(max(0, self.currency.findData(cur or "")))
        self.currency.blockSignals(False)
        fill_customers(self.customer, self.store, self.customer.currentData(),
                       include_archived=True)
        self.customer.setItemText(0, tr("cm_all_customers"))
        self.rep = self.build()
        cols, rows = io.report_table(ds, self.rep)
        money = {i for i, c in enumerate(self.rep["columns"]) if c in self.rep["money"]}
        fill_table(self.table, cols, rows, [None] * len(rows), money)
        from commerce.receipt import report_totals
        tot = report_totals(self.rep)
        self.footer.setText(tr("cm_count", count=len(rows)) + "  " + " · ".join(
            f"{c}: " + ", ".join(f"{tr('c_col_' + k)} {fmt(v, ds.decimals(c))}"
                                 for k, v in vals.items()) for c, vals in tot.items()))

    def export(self, fmt_: str) -> None:
        self.refresh()
        ds = self.store.dataset()
        name = f"{self.rep['kind']}-{datetime.now():%Y%m%d-%H%M}.{fmt_}"
        filt = {"csv": "CSV (*.csv)", "xlsx": "Excel (*.xlsx)", "pdf": "PDF (*.pdf)"}[fmt_]
        path = ui.save_file(self, tr("cm_export_" + fmt_), str(self.main.settings.exports / name),
                            filt)
        if not path:
            return
        self.write(path, fmt_, ds)
        self.main.status(tr("cm_saved", path=path))

    def write(self, path: str, fmt_: str, ds=None) -> str:
        ds = ds or self.store.dataset()
        rep = self.rep or self.build()
        if fmt_ == "pdf":
            html_to_pdf(report_html(ds, rep, tr("c_report_" + rep["kind"])), path)
        elif fmt_ == "csv":
            io.write_csv(Path(path), *io.report_table(ds, rep))
        else:
            io.write_xlsx(Path(path), {rep["kind"]: io.report_table(ds, rep)})
        return path

    def print_(self) -> None:
        self.refresh()
        print_html(self, report_html(self.store.dataset(), self.rep,
                                     tr("c_report_" + self.rep["kind"])))


# ---------------------------------------------------------------- sync
class SyncPage(Page):
    key = "sync"

    def __init__(self, main):
        super().__init__(main)
        self.panel = SyncPanel(main.sync, on_change=lambda: main.data_changed(None))
        self.lay.addWidget(self.panel, 1)

    def refresh(self) -> None:
        self.panel.refresh()


# ---------------------------------------------------------------- settings
class SettingsPage(Page):
    key = "settings"

    def __init__(self, main):
        super().__init__(main)
        s = main.settings
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        v = QVBoxLayout(body)
        scroll.setWidget(body)
        self.lay.addWidget(scroll, 1)
        g = QGroupBox(tr("cm_general"))
        f = QFormLayout(g)
        self.lang = QComboBox()
        self.lang.addItem("ไทย", "th")
        self.lang.addItem("English", "en")
        self.lang.setCurrentIndex(self.lang.findData(s.get("language")))
        self.theme = QComboBox()
        self.theme.addItem(tr("v_light"), "light")
        self.theme.addItem(tr("v_dark"), "dark")
        self.theme.setCurrentIndex(self.theme.findData(s.get("theme")))
        self.currency = QComboBox()
        for c in sorted(self.store.currencies()):
            self.currency.addItem(c, c)
        self.currency.setCurrentIndex(max(0, self.currency.findData(s.get("currency"))))
        self.sync_min = QSpinBox()
        self.sync_min.setRange(0, 240)
        self.sync_min.setValue(int(s.get("sync_minutes")))
        self.backup_h = QSpinBox()
        self.backup_h.setRange(0, 24 * 30)
        self.backup_h.setValue(int(s.get("backup_hours")))
        for k, w in (("cm_language", self.lang), ("cm_theme", self.theme),
                     ("cm_default_currency", self.currency), ("cm_sync_minutes", self.sync_min),
                     ("cm_backup_hours", self.backup_h)):
            f.addRow(tr(k), w)
        v.addWidget(g)
        g = QGroupBox(tr("cm_business"))
        f = QFormLayout(g)
        b = s.get("business") or {}
        self.biz = {}
        for k in ("name", "address", "tax_id", "footer"):
            self.biz[k] = QLineEdit(b.get(k, ""))
            f.addRow(tr(f"cm_biz_{k}"), self.biz[k])
        v.addWidget(g)
        save = QPushButton(tr("btn_save"))
        save.setObjectName("primary")
        save.clicked.connect(self.save)
        v.addWidget(save)
        # currencies
        g = QGroupBox(tr("cm_currencies"))
        gv = QVBoxLayout(g)
        self.cur_list = QListWidget()
        gv.addWidget(self.cur_list)
        cr = QHBoxLayout()
        self.c_code, self.c_name, self.c_sym = QLineEdit(), QLineEdit(), QLineEdit()
        self.c_dec = QSpinBox()
        self.c_dec.setRange(0, 8)
        self.c_dec.setValue(2)
        for ph, w in (("USD", self.c_code), (tr("c_f_name"), self.c_name), ("$", self.c_sym)):
            w.setPlaceholderText(ph)
            cr.addWidget(w)
        cr.addWidget(QLabel(tr("f_decimals")))
        cr.addWidget(self.c_dec)
        b_add = QPushButton(tr("cm_add_currency"))
        b_add.clicked.connect(self.add_currency)
        cr.addWidget(b_add)
        gv.addLayout(cr)
        v.addWidget(g)
        # users
        self.users_box = QGroupBox(tr("cm_users"))
        uv = QVBoxLayout(self.users_box)
        self.users = QListWidget()
        uv.addWidget(self.users)
        ur = QHBoxLayout()
        self.u_name, self.u_pw = QLineEdit(), QLineEdit()
        self.u_name.setPlaceholderText(tr("c_username"))
        self.u_pw.setPlaceholderText(tr("c_password"))
        self.u_pw.setEchoMode(QLineEdit.EchoMode.Password)
        self.u_role = QComboBox()
        for r in roles.role_names():
            self.u_role.addItem(tr(f"c_role_{r}"), r)
        self.u_role.setCurrentIndex(self.u_role.findData("sales"))
        for w in (self.u_name, self.u_pw, self.u_role):
            ur.addWidget(w)
        for key, fn in (("cm_add_user", self.add_user), ("cm_set_role", self.set_role),
                        ("cm_toggle_user", self.toggle_user), ("cm_load_users", self.load_users)):
            bt = QPushButton(tr(key))
            bt.clicked.connect(fn)
            ur.addWidget(bt)
        uv.addLayout(ur)
        v.addWidget(self.users_box)
        v.addStretch(1)
        self._users: list[dict] = []

    def refresh(self) -> None:
        self.cur_list.clear()
        for c in sorted(self.store.currencies().values(), key=lambda c: c["id"]):
            self.cur_list.addItem(f"{c['id']}  {c['name']}  {c.get('symbol', '')}  "
                                  f"({tr('f_decimals')} {c['decimals']})")
        self.users_box.setVisible(self.can("users:manage") and bool(self.store.role))

    def save(self) -> None:
        s = self.main.settings
        lang_changed = s.get("language") != self.lang.currentData() or \
            s.get("theme") != self.theme.currentData()
        s.set("language", self.lang.currentData())
        s.set("theme", self.theme.currentData())
        s.set("currency", self.currency.currentData())
        s.set("sync_minutes", self.sync_min.value())
        s.set("backup_hours", self.backup_h.value())
        s.set("business", {k: w.text() for k, w in self.biz.items()})
        self.main.sync.set_interval(self.sync_min.value())
        self.main.status(tr("msg_saved"))
        if lang_changed:
            self.main.rebuild()

    def add_currency(self) -> None:
        code = self.c_code.text().strip().upper()
        ok, _ = ui.guarded(self, self.store.create, "currencies",
                           {"code": code, "name": self.c_name.text(),
                            "symbol": self.c_sym.text(), "decimals": self.c_dec.value()})
        if ok:
            for w in (self.c_code, self.c_name, self.c_sym):
                w.clear()
            self.changed()
            self.refresh()

    def load_users(self) -> None:
        ok, res = ui.guarded(self, self.main.client.call, "GET", "/users")
        if not ok:
            return
        self._users = res["users"]
        self.users.clear()
        for u in self._users:
            self.users.addItem(f"{u['username']} — {tr('c_role_' + u['role'])}"
                               + ("" if u["active"] else f" ({tr('v_inactive')})"))

    def _user(self):
        r = self.users.currentRow()
        return self._users[r] if 0 <= r < len(self._users) else None

    def add_user(self) -> None:
        ok, _ = ui.guarded(self, self.main.client.call, "POST", "/users",
                           {"username": self.u_name.text(), "password": self.u_pw.text(),
                            "role": self.u_role.currentData()})
        self.u_pw.clear()
        if ok:
            self.u_name.clear()
            self.load_users()

    def set_role(self) -> None:
        u = self._user()
        if u:
            ok, _ = ui.guarded(self, self.main.client.call, "POST", f"/users/{u['id']}",
                               {"role": self.u_role.currentData()})
            if ok:
                self.load_users()

    def toggle_user(self) -> None:
        u = self._user()
        if u and ui.confirm(self, tr("cm_confirm_toggle_user", user=u["username"])):
            ok, _ = ui.guarded(self, self.main.client.call, "POST", f"/users/{u['id']}",
                               {"active": not u["active"]})
            if ok:
                self.load_users()


# ---------------------------------------------------------------- backup & restore
class BackupPage(Page):
    key = "backup"

    def __init__(self, main):
        super().__init__(main)
        g = QGroupBox(tr("cm_local_backups"))
        v = QVBoxLayout(g)
        note = QLabel(tr("cm_local_backup_note"))
        note.setWordWrap(True)
        note.setObjectName("muted")
        v.addWidget(note)
        self.local = QListWidget()
        self.local.setObjectName("localBackups")
        v.addWidget(self.local)
        r = QHBoxLayout()
        for key, fn in (("cm_backup_now", self.backup_now), ("cm_restore_local",
                                                             self.restore_local)):
            b = QPushButton(tr(key))
            b.clicked.connect(fn)
            r.addWidget(b)
        r.addStretch(1)
        v.addLayout(r)
        self.lay.addWidget(g, 1)
        g = QGroupBox(tr("cm_server_backups"))
        v = QVBoxLayout(g)
        self.remote = QListWidget()
        v.addWidget(self.remote)
        r = QHBoxLayout()
        for key, fn in (("cm_load_server_backups", self.load_remote),
                        ("cm_server_backup_now", self.remote_backup),
                        ("cm_download_backup", self.download_remote),
                        ("cm_restore_server", self.restore_remote)):
            b = QPushButton(tr(key))
            b.clicked.connect(fn)
            r.addWidget(b)
        r.addStretch(1)
        v.addLayout(r)
        self.lay.addWidget(g, 1)
        g = QGroupBox(tr("cm_import_export"))
        v = QVBoxLayout(g)
        self.kinds = CheckList([(k, tr(f"cm_nav_{k}")) for k in
                                ("customers", "products", "orders", "payments")])
        v.addWidget(self.kinds)
        r = QHBoxLayout()
        for key, fn in (("cm_export_xlsx", lambda: self.export("xlsx")),
                        ("cm_export_json", lambda: self.export("json")),
                        ("cm_export_csv", lambda: self.export("csv")),
                        ("cm_import_customers", lambda: self.import_csv("customers")),
                        ("cm_import_products", lambda: self.import_csv("products"))):
            b = QPushButton(tr(key))
            b.clicked.connect(fn)
            r.addWidget(b)
        r.addStretch(1)
        v.addLayout(r)
        self.lay.addWidget(g)
        self._remote: list[dict] = []

    def refresh(self) -> None:
        self.local.clear()
        for m in self.main.local_backups():
            it = f"{m['file']} · {m['created_at']} · {m['size']//1024} KB · {m['sha256'][:12]}"
            self.local.addItem(it)

    def backup_now(self) -> None:
        ok, m = ui.guarded(self, self.main.backup_local, "manual")
        if ok:
            self.refresh()
            self.main.status(tr("msg_backup_created", file=m["file"]))

    def restore_local(self) -> None:
        r = self.local.currentRow()
        items = self.main.local_backups()
        if not 0 <= r < len(items):
            ui.info(self, tr("cm_select_row"))
            return
        m = items[r]
        if not ui.confirm(self, tr("cm_confirm_restore_local", file=m["file"])):
            return
        ok, _ = ui.guarded(self, self.main.restore_local, m)
        if ok:
            self.main.data_changed(None)
            self.refresh()

    def load_remote(self) -> None:
        ok, res = ui.guarded(self, self.main.client.call, "GET", "/admin/backups")
        if ok:
            self._remote = res["backups"]
            self.remote.clear()
            for m in self._remote:
                self.remote.addItem(f"{m['file']} · {m['created_at']} · {m['records']} "
                                    f"{tr('c_rows')} · {m['sha256'][:12]}")

    def remote_backup(self) -> None:
        ok, _ = ui.guarded(self, self.main.client.call, "POST", "/admin/backups", {})
        if ok:
            self.load_remote()

    def _remote_sel(self):
        r = self.remote.currentRow()
        if not 0 <= r < len(self._remote):
            ui.info(self, tr("cm_select_row"))
            return None
        return self._remote[r]

    def download_remote(self) -> None:
        m = self._remote_sel()
        if not m:
            return
        path = ui.save_file(self, tr("cm_download_backup"), m["file"], "JSON (*.json)")
        if path:
            ok, res = ui.guarded(self, self.main.client.call, "GET", f"/admin/backups/{m['file']}")
            if ok:
                Path(path).write_text(json.dumps(res, ensure_ascii=False, sort_keys=True),
                                      encoding="utf-8")
                self.main.status(tr("cm_saved", path=path))

    def restore_remote(self) -> None:
        m = self._remote_sel()
        if not m or not ui.confirm(self, tr("cm_confirm_restore_server", file=m["file"])):
            return
        typed = ui.ask_text(self, tr("cm_restore_server"), tr("cm_type_restore"))
        if typed != "RESTORE":
            return
        ok, res = ui.guarded(self, self.main.client.call, "POST", "/admin/restore",
                             {"file": m["file"], "confirm": "RESTORE"})
        if ok:
            ui.info(self, tr("cm_restored", count=res["restored"]))
            self.main.sync.start()

    def export(self, fmt_: str) -> None:
        kinds = self.kinds.selected()
        if not kinds:
            return
        if fmt_ == "csv" and len(kinds) != 1:
            ui.info(self, tr("err_c_csv_one_table"))
            return
        name = f"commerce-{'-'.join(kinds) if fmt_ == 'csv' else 'export'}-" \
               f"{datetime.now():%Y%m%d-%H%M}.{fmt_}"
        path = ui.save_file(self, tr("cm_export_" + fmt_), str(self.main.settings.exports / name),
                            f"{fmt_.upper()} (*.{fmt_})")
        if path:
            ok, _ = ui.guarded(self, io.export, self.store.dataset(), Path(path), kinds, fmt_)
            if ok:
                self.main.status(tr("cm_saved", path=path))

    def import_csv(self, kind: str) -> None:
        path = ui.open_file(self, tr("cm_import_" + kind), "CSV / Excel (*.csv *.xlsx)")
        if not path:
            return
        ok, res = ui.guarded(self, lambda: io.import_rows(self.store, kind,
                                                          io.read_rows(Path(path))))
        if ok:
            ui.info(self, tr("cm_imported", created=res["created"], updated=res["updated"]))
            self.changed()
