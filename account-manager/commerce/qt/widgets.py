"""Customer, order (calculator), payment, connection and sync widgets."""

from __future__ import annotations

import json
import logging
import threading
from datetime import datetime

from PySide6.QtCore import QDateTime, QMarginsF, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QPageLayout, QPageSize, QTextDocument
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QCompleter,
                               QDateTimeEdit, QDialog, QDialogButtonBox, QFormLayout,
                               QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QPlainTextEdit, QPushButton, QTableWidget,
                               QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget)

from accountmanager.errors import AppError
from accountmanager.gui import ui
from accountmanager.i18n import tr
from accountmanager.money import parse_amount

from .. import models, pricing
from ..analytics import customer_stats
from ..pricing import fmt, plain

log = logging.getLogger("commerce")


def run_dialog(dlg: QDialog) -> bool:
    """Indirection so automated GUI tests can fill and accept dialogs."""
    return dlg.exec() == QDialog.DialogCode.Accepted


def money_text(text: str, decimals: int, nullable: bool = False):
    text = (text or "").strip()
    if not text:
        return None if nullable else 0
    return parse_amount(text, decimals)


def customer_label(c: dict) -> str:
    extra = " · ".join(x for x in (c.get("phone"), c.get("line_id")) if x)
    code = c.get("code") or tr("c_pending_code")
    return f"{c['name']} [{code}]" + (f" — {extra}" if extra else "")


def fill_customers(combo: QComboBox, store, current: str | None = None,
                   include_archived: bool = False) -> None:
    combo.blockSignals(True)
    combo.clear()
    combo.addItem(tr("c_select_customer"), None)
    rows = sorted(store.all("customers"), key=lambda c: c["name"].lower())
    for c in rows:
        if c.get("archived") and not include_archived and c["id"] != current:
            continue
        combo.addItem(customer_label(c), c["id"])
    if current:
        i = combo.findData(current)
        combo.setCurrentIndex(max(0, i))
    combo.blockSignals(False)


def searchable(combo: QComboBox) -> None:
    combo.setEditable(True)
    combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
    comp = combo.completer()
    comp.setFilterMode(Qt.MatchFlag.MatchContains)
    comp.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
    comp.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)


# ---------------------------------------------------------------- customers
class CustomerDialog(QDialog):
    FIELDS = ("name", "phone", "email", "line_id", "address", "notes")

    def __init__(self, parent, store, record: dict | None = None):
        super().__init__(parent)
        self.store, self.record = store, record
        self.setWindowTitle(tr("c_edit_customer") if record else tr("c_new_customer"))
        self.setMinimumWidth(480)
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.w = {}
        for k in self.FIELDS:
            w = QPlainTextEdit() if k in ("address", "notes") else QLineEdit()
            if isinstance(w, QPlainTextEdit):
                w.setFixedHeight(60)
                w.setPlainText((record or {}).get(k, ""))
            else:
                w.setText((record or {}).get(k, ""))
            w.setObjectName(f"cust_{k}")
            self.w[k] = w
            form.addRow(tr(f"c_f_{k}") + (" *" if k == "name" else ""), w)
        self.registered = QLineEdit((record or {}).get("registered_at") or
                                    datetime.now().date().isoformat())
        form.addRow(tr("c_f_registered_at"), self.registered)
        self.custom = QPlainTextEdit("\n".join(f"{k}: {v}" for k, v in
                                               ((record or {}).get("custom") or {}).items()))
        self.custom.setPlaceholderText(tr("c_custom_hint"))
        self.custom.setFixedHeight(70)
        form.addRow(tr("c_f_custom"), self.custom)
        lay.addLayout(form)
        if record:
            info = QLabel(tr("c_customer_code_is", code=record.get("code") or
                             tr("c_pending_code")))
            info.setObjectName("muted")
            lay.addWidget(info)
        self.err = QLabel("")
        self.err.setObjectName("errorLabel")
        self.err.setWordWrap(True)
        lay.addWidget(self.err)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Save |
                              QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.save)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.saved_id: str | None = None

    def values(self) -> dict:
        d = {}
        for k, w in self.w.items():
            d[k] = w.toPlainText() if isinstance(w, QPlainTextEdit) else w.text()
        d["registered_at"] = self.registered.text()
        custom = {}
        for line in self.custom.toPlainText().splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                if k.strip():
                    custom[k.strip()] = v.strip()
        d["custom"] = custom
        return d

    def save(self) -> None:
        try:
            if self.record:
                self.store.update("customers", self.record["id"], self.values())
                self.saved_id = self.record["id"]
            else:
                self.saved_id = self.store.create("customers", self.values())
        except AppError as exc:
            self.err.setText(exc.message())
            return
        self.accept()


# ---------------------------------------------------------------- orders
ITEM_COLS = ("product_name", "variation", "quantity", "unit_price", "unit_cost", "discount",
             "line_total")


class OrderEditor(QWidget):
    """Order calculator: products, quantities, prices, discounts, shipping and
    fees, recalculated live with the shared pricing engine."""

    changed = Signal()

    def __init__(self, store, parent=None, record: dict | None = None,
                 allow_initial_payment: bool = True):
        super().__init__(parent)
        self.store = store
        self.record = record
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        top = QFormLayout()
        crow = QHBoxLayout()
        self.customer = QComboBox()
        self.customer.setObjectName("orderCustomer")
        searchable(self.customer)
        fill_customers(self.customer, store, (record or {}).get("customer_id"))
        self.btn_new_customer = QPushButton(tr("c_new_customer"))
        self.btn_new_customer.clicked.connect(self.new_customer)
        crow.addWidget(self.customer, 1)
        crow.addWidget(self.btn_new_customer)
        top.addRow(tr("c_customer") + " *", crow)
        self.cust_info = QLabel("")
        self.cust_info.setObjectName("muted")
        top.addRow("", self.cust_info)
        row2 = QHBoxLayout()
        self.currency = QComboBox()
        for code in sorted(store.currencies()):
            self.currency.addItem(code, code)
        self.currency.setCurrentIndex(max(0, self.currency.findData(
            (record or {}).get("currency") or "THB")))
        self.when = QDateTimeEdit()
        self.when.setCalendarPopup(True)
        self.when.setDisplayFormat("yyyy-MM-dd HH:mm")
        when = (record or {}).get("ordered_at")
        self.when.setDateTime(QDateTime.fromString(when, "yyyy-MM-ddTHH:mm") if when
                              else QDateTime.currentDateTime())
        self.status = QComboBox()
        for s in models.ORDER_STATUSES:
            self.status.addItem(tr(f"c_st_{s}"), s)
        self.status.setCurrentIndex(self.status.findData((record or {}).get("status",
                                                                             "confirmed")))
        self.method = QComboBox()
        for m in models.PAYMENT_METHODS:
            self.method.addItem(tr(f"c_pm_{m}"), m)
        self.method.setCurrentIndex(self.method.findData((record or {}).get("payment_method",
                                                                             "cash")))
        for lbl, w in ((tr("f_currency"), self.currency), (tr("c_ordered_at"), self.when),
                       (tr("c_status"), self.status), (tr("c_method"), self.method)):
            row2.addWidget(QLabel(lbl))
            row2.addWidget(w)
        top.addRow(row2)
        v.addLayout(top)

        self.table = QTableWidget(0, len(ITEM_COLS))
        self.table.setObjectName("orderItems")
        self.table.setHorizontalHeaderLabels([tr(f"c_ic_{c}") for c in ITEM_COLS])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.itemChanged.connect(self._recalc)
        v.addWidget(self.table, 1)
        brow = QHBoxLayout()
        self.product_pick = QComboBox()
        searchable(self.product_pick)
        self.product_pick.addItem(tr("c_pick_product"), None)
        for p in sorted(store.all("products"), key=lambda p: p["name"].lower()):
            if p.get("active", True):
                self.product_pick.addItem(f"{p['name']} {p.get('sku') or ''}".strip(), p["id"])
        self.product_pick.activated.connect(self._add_product)
        b_add = QPushButton(tr("c_add_line"))
        b_add.setObjectName("addLine")
        b_add.clicked.connect(lambda: self.add_line())
        b_del = QPushButton(tr("c_remove_line"))
        b_del.clicked.connect(self.remove_line)
        brow.addWidget(self.product_pick, 2)
        brow.addWidget(b_add)
        brow.addWidget(b_del)
        v.addLayout(brow)

        amounts = QHBoxLayout()
        self.discount, self.shipping, self.fees = QLineEdit(), QLineEdit(), QLineEdit()
        for key, w in (("c_order_discount", self.discount), ("c_shipping", self.shipping),
                       ("c_fees", self.fees)):
            w.setPlaceholderText("0.00")
            w.textChanged.connect(self._recalc)
            amounts.addWidget(QLabel(tr(key)))
            amounts.addWidget(w)
        self.initial_paid = QLineEdit()
        self.initial_paid.setObjectName("initialPayment")
        self.initial_paid.setPlaceholderText("0.00")
        if allow_initial_payment and record is None:
            amounts.addWidget(QLabel(tr("c_paid_now")))
            amounts.addWidget(self.initial_paid)
        v.addLayout(amounts)
        self.notes = QLineEdit((record or {}).get("notes", ""))
        self.notes.setPlaceholderText(tr("c_f_notes"))
        v.addWidget(self.notes)
        self.totals = QLabel("")
        self.totals.setObjectName("orderTotals")
        self.totals.setTextFormat(Qt.TextFormat.RichText)
        self.totals.setWordWrap(True)
        v.addWidget(self.totals)
        self.err = QLabel("")
        self.err.setObjectName("errorLabel")
        self.err.setWordWrap(True)
        v.addWidget(self.err)
        self.customer.currentIndexChanged.connect(self._customer_changed)
        self.currency.currentIndexChanged.connect(self._recalc)
        self.load(record)

    # ---------------------------------------------------------------- data
    @property
    def decimals(self) -> int:
        return int(self.store.currencies()[self.currency.currentData()]["decimals"])

    def load(self, record: dict | None) -> None:
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        self.table.blockSignals(False)
        d = self.decimals
        if record:
            for it in record["items"]:
                self.add_line(it["product_name"], it.get("variation", ""), it["quantity"],
                              plain(it["unit_price_minor"], d),
                              plain(it.get("unit_cost_minor"), d),
                              plain(it.get("discount_minor"), d) if it.get("discount_minor")
                              else "", it.get("product_id"))
            for w, k in ((self.discount, "discount_minor"), (self.shipping, "shipping_minor"),
                         (self.fees, "fees_minor")):
                w.setText(plain(record[k], d) if record.get(k) else "")
        else:
            self.add_line()
        self._customer_changed()
        self._recalc()

    def clear(self) -> None:
        self.record = None
        for w in (self.discount, self.shipping, self.fees, self.initial_paid, self.notes):
            w.clear()
        self.customer.setCurrentIndex(0)
        self.status.setCurrentIndex(self.status.findData("confirmed"))
        self.when.setDateTime(QDateTime.currentDateTime())
        self.load(None)

    def add_line(self, name="", variation="", qty="1", price="", cost="", disc="",
                 product_id=None) -> int:
        self.table.blockSignals(True)
        r = self.table.rowCount()
        self.table.insertRow(r)
        for c, val in enumerate((name, variation, qty, price, cost, disc, "")):
            it = QTableWidgetItem(str(val))
            if c == 0:
                it.setData(Qt.ItemDataRole.UserRole, product_id)
            if c == len(ITEM_COLS) - 1:
                it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
            if c >= 2:
                it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.table.setItem(r, c, it)
        self.table.blockSignals(False)
        self._recalc()
        return r

    def set_cell(self, row: int, col: str, text: str) -> None:
        self.table.item(row, ITEM_COLS.index(col)).setText(text)

    def remove_line(self) -> None:
        rows = sorted({i.row() for i in self.table.selectedIndexes()}, reverse=True)
        for r in rows or [self.table.rowCount() - 1]:
            if r >= 0:
                self.table.removeRow(r)
        self._recalc()

    def _add_product(self, idx: int) -> None:
        pid = self.product_pick.itemData(idx)
        if not pid:
            return
        p = self.store.get("products", pid)
        d = self.decimals
        if p["currency"] != self.currency.currentData():
            self.err.setText(tr("c_product_currency", code=p["currency"]))
            return
        var = (p.get("variations") or [""])[0]
        self.add_line(p["name"], var, "1", plain(p["unit_price_minor"], d),
                      plain(p.get("unit_cost_minor"), d), "", pid)
        self.product_pick.setCurrentIndex(0)

    def _customer_changed(self) -> None:
        cid = self.customer.currentData()
        if not cid:
            self.cust_info.setText("")
            return
        st = customer_stats(self.store.dataset(), cid)
        cur = self.store.currencies()
        owe = ", ".join(fmt(v, int(cur.get(k, {"decimals": 2})["decimals"]), k)
                        for k, v in st["outstanding"].items()) or "-"
        self.cust_info.setText(tr("c_customer_summary", orders=st["order_count"],
                                  last=st["last_purchase"] or "-", owe=owe))
        self.changed.emit()

    def items(self) -> list[dict]:
        d = self.decimals
        out = []
        for r in range(self.table.rowCount()):
            cell = [(self.table.item(r, c).text() if self.table.item(r, c) else "").strip()
                    for c in range(len(ITEM_COLS))]
            if not any(cell[:6]):
                continue
            out.append({"product_id": self.table.item(r, 0).data(Qt.ItemDataRole.UserRole),
                        "product_name": cell[0], "variation": cell[1],
                        "quantity": cell[2] or "1",
                        "unit_price_minor": money_text(cell[3], d),
                        "unit_cost_minor": money_text(cell[4], d, nullable=True),
                        "discount_minor": money_text(cell[5], d)})
        return out

    def payload(self) -> dict:
        d = self.decimals
        if not self.customer.currentData():
            raise AppError("err_c_no_customer")
        return {"customer_id": self.customer.currentData(),
                "currency": self.currency.currentData(),
                "ordered_at": self.when.dateTime().toString("yyyy-MM-ddTHH:mm"),
                "status": self.status.currentData(), "payment_method": self.method.currentData(),
                "items": self.items(), "discount_minor": money_text(self.discount.text(), d),
                "shipping_minor": money_text(self.shipping.text(), d),
                "fees_minor": money_text(self.fees.text(), d), "notes": self.notes.text()}

    def calculation(self) -> dict:
        return pricing.calculate(self.payload_without_customer())

    def payload_without_customer(self) -> dict:
        d = self.decimals
        return {"items": self.items(), "discount_minor": money_text(self.discount.text(), d),
                "shipping_minor": money_text(self.shipping.text(), d),
                "fees_minor": money_text(self.fees.text(), d)}

    def _recalc(self, *_a) -> None:
        if not hasattr(self, "totals"):
            return
        d = self.decimals
        code = self.currency.currentData()
        try:
            t = pricing.calculate(self.payload_without_customer())
        except AppError as exc:
            self.err.setText(exc.message())
            self.totals.setText("")
            return
        self.err.setText("")
        self.table.blockSignals(True)
        for r, ln in zip(self._nonempty_rows(), t["lines"]):
            self.table.item(r, len(ITEM_COLS) - 1).setText(fmt(ln["net_minor"], d))
        self.table.blockSignals(False)
        profit = fmt(t["profit_minor"], d) if t["profit_minor"] is not None else \
            tr("c_profit_unknown")
        self.totals.setText(
            f"{tr('c_subtotal')}: {fmt(t['subtotal_minor'] - t['items_discount_minor'], d)} · "
            f"{tr('c_order_discount')}: {fmt(t['discount_minor'], d)} · "
            f"{tr('c_shipping')}: {fmt(t['shipping_minor'], d)} · "
            f"{tr('c_fees')}: {fmt(t['fees_minor'], d)}<br>"
            f"<b style='font-size:13pt'>{tr('c_total')}: {fmt(t['total_minor'], d, code)}</b>"
            f" &nbsp; {tr('c_profit')}: {profit}")
        self.changed.emit()

    def _nonempty_rows(self) -> list[int]:
        rows = []
        for r in range(self.table.rowCount()):
            cell = [(self.table.item(r, c).text() if self.table.item(r, c) else "").strip()
                    for c in range(6)]
            if any(cell):
                rows.append(r)
        return rows

    def new_customer(self) -> None:
        dlg = CustomerDialog(self, self.store)
        if run_dialog(dlg) and dlg.saved_id:
            fill_customers(self.customer, self.store, dlg.saved_id)
            self._customer_changed()

    # ---------------------------------------------------------------- save
    def save(self) -> str | None:
        """Create or update the order (and an initial payment). Returns the order id."""
        try:
            data = self.payload()
            if self.record:
                patch = {k: v for k, v in data.items()
                         if v != self.record.get(k) or k == "items"}
                self.store.update("orders", self.record["id"], patch)
                oid = self.record["id"]
            else:
                data["source"] = getattr(self, "source", "") or "desktop"
                oid = self.store.create("orders", data)
                paid = money_text(self.initial_paid.text(), self.decimals)
                if paid:
                    self.store.create("payments", {
                        "order_id": oid, "kind": "payment", "amount_minor": paid,
                        "currency": data["currency"], "method": data["payment_method"]})
        except AppError as exc:
            self.err.setText(exc.message())
            return None
        self.record = self.store.get("orders", oid)
        return oid


class OrderDialog(QDialog):
    def __init__(self, parent, store, record: dict | None = None, source: str = "manager"):
        super().__init__(parent)
        self.setWindowTitle(tr("c_edit_order", code=record.get("code") or "")
                            if record else tr("c_new_order"))
        self.resize(980, 620)
        lay = QVBoxLayout(self)
        self.editor = OrderEditor(store, self, record)
        self.editor.source = source
        lay.addWidget(self.editor)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Save |
                              QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.save)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.saved_id = None

    def save(self) -> None:
        self.saved_id = self.editor.save()
        if self.saved_id:
            self.accept()


# ---------------------------------------------------------------- payments
class PaymentDialog(QDialog):
    def __init__(self, parent, store, order: dict, kind: str = "payment"):
        super().__init__(parent)
        self.store, self.order, self.kind = store, order, kind
        ds = store.dataset()
        st = ds.order_state(order)
        d = ds.decimals(order["currency"])
        self.decimals = d
        self.setWindowTitle(tr("c_record_" + kind))
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(tr("c_payment_for", code=order.get("code") or order["id"][:8],
                                total=fmt(order["total_minor"], d, order["currency"]),
                                balance=fmt(st["balance_minor"], d))))
        form = QFormLayout()
        self.amount = QLineEdit(plain(max(0, st["balance_minor"]) if kind == "payment" else
                                      st["net_paid_minor"], d))
        self.amount.setObjectName("payAmount")
        self.method = QComboBox()
        for m in models.PAYMENT_METHODS:
            self.method.addItem(tr(f"c_pm_{m}"), m)
        self.method.setCurrentIndex(self.method.findData(order.get("payment_method", "cash")))
        self.when = QDateTimeEdit(QDateTime.currentDateTime())
        self.when.setDisplayFormat("yyyy-MM-dd HH:mm")
        self.when.setCalendarPopup(True)
        self.ref = QLineEdit()
        self.notes = QLineEdit()
        form.addRow(tr("c_amount") + f" ({order['currency']})", self.amount)
        form.addRow(tr("c_method"), self.method)
        form.addRow(tr("c_paid_at"), self.when)
        form.addRow(tr("c_reference"), self.ref)
        form.addRow(tr("c_f_notes"), self.notes)
        lay.addLayout(form)
        self.err = QLabel("")
        self.err.setObjectName("errorLabel")
        lay.addWidget(self.err)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Save |
                              QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.save)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.saved_id = None

    def save(self) -> None:
        try:
            self.saved_id = self.store.create("payments", {
                "order_id": self.order["id"], "kind": self.kind,
                "amount_minor": money_text(self.amount.text(), self.decimals),
                "currency": self.order["currency"], "method": self.method.currentData(),
                "paid_at": self.when.dateTime().toString("yyyy-MM-ddTHH:mm"),
                "reference": self.ref.text(), "notes": self.notes.text()})
        except AppError as exc:
            self.err.setText(exc.message())
            return
        self.accept()


# ---------------------------------------------------------------- receipts / pdf
def html_to_pdf(html: str, path: str) -> str:
    from PySide6.QtGui import QPdfWriter
    doc = QTextDocument()
    doc.setHtml(html)
    w = QPdfWriter(str(path))
    w.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
    w.setPageLayout(QPageLayout(QPageSize(QPageSize.PageSizeId.A4),
                                QPageLayout.Orientation.Portrait,
                                QMarginsF(12, 12, 12, 12),
                                QPageLayout.Unit.Millimeter))
    w.setResolution(150)
    doc.setPageSize(w.pageLayout().paintRectPixels(w.resolution()).size().toSizeF())
    doc.print_(w)
    return str(path)


def print_html(parent, html: str) -> bool:
    from PySide6.QtPrintSupport import QPrintDialog, QPrinter
    printer = QPrinter(QPrinter.PrinterMode.HighResolution)
    dlg = QPrintDialog(printer, parent)
    if not run_dialog(dlg):
        return False
    doc = QTextDocument()
    doc.setHtml(html)
    doc.print_(printer)
    return True


def save_receipt(parent, store, order_id: str, business: dict | None = None) -> str | None:
    from ..receipt import receipt_html
    o = store.get("orders", order_id)
    html = receipt_html(store.dataset(), order_id, business)
    path = ui.save_file(parent, tr("c_receipt_title"), f"receipt-{o.get('code') or order_id[:8]}"
                        ".pdf", "PDF (*.pdf);;HTML (*.html)")
    if not path:
        return None
    if path.lower().endswith(".html"):
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(html)
    else:
        html_to_pdf(html, path)
    return path


# ---------------------------------------------------------------- sync
class SyncController(QObject):
    """Runs sync in a background thread; automatic every N minutes."""

    finished = Signal(object, str)   # summary | None, error message

    def __init__(self, client, minutes: int = 2, parent=None):
        super().__init__(parent)
        self.client = client
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.start)
        self.set_interval(minutes)
        self.running = False

    def set_interval(self, minutes: int) -> None:
        self.timer.stop()
        if minutes and minutes > 0:
            self.timer.start(int(minutes * 60_000))

    def start(self) -> bool:
        if self.running or not (self.client.configured and self.client.signed_in):
            return False
        self.running = True

        def emit(res, err):
            try:
                self.finished.emit(res, err)
            except RuntimeError:   # window already closed
                pass

        def work():
            try:
                res = self.client.sync()
                emit(res, "")
            except AppError as exc:
                emit(None, exc.message())
            except Exception as exc:  # noqa: BLE001
                log.exception("sync failed")
                emit(None, f"{type(exc).__name__}: {exc}")
            finally:
                self.running = False
        threading.Thread(target=work, daemon=True, name="commerce-sync").start()
        return True

    def sync_now(self):
        """Blocking sync (used by tests and the manual button fallback)."""
        res = self.client.sync(wait=True)
        self.finished.emit(res, "")
        return res


class ConnectDialog(QDialog):
    """Server address, certificate fingerprint (fetched, then confirmed by the
    user against the one shown by the server), and sign-in."""

    def __init__(self, parent, client):
        super().__init__(parent)
        self.client = client
        self.setWindowTitle(tr("c_connect_title"))
        self.setMinimumWidth(560)
        lay = QVBoxLayout(self)
        form = QFormLayout()
        st = client.store
        self.url = QLineEdit(st.meta("server_url", "") or "")
        self.url.setPlaceholderText("https://192.168.1.10:8443")
        self.pin = QLineEdit(st.meta("pin_sha256", "") or "")
        self.pin.setPlaceholderText(tr("c_pin_hint"))
        b_fetch = QPushButton(tr("c_fetch_pin"))
        b_fetch.clicked.connect(self.fetch_pin)
        pr = QHBoxLayout()
        pr.addWidget(self.pin, 1)
        pr.addWidget(b_fetch)
        self.ca = QLineEdit(st.meta("ca_file", "") or "")
        self.ca.setPlaceholderText(tr("c_ca_hint"))
        self.user = QLineEdit(st.meta("username", "") or "")
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow(tr("c_server_url"), self.url)
        form.addRow(tr("c_pin"), pr)
        form.addRow(tr("c_ca_file"), self.ca)
        form.addRow(tr("c_username"), self.user)
        form.addRow(tr("c_password"), self.password)
        lay.addLayout(form)
        note = QLabel(tr("c_connect_note"))
        note.setWordWrap(True)
        note.setObjectName("muted")
        lay.addWidget(note)
        self.err = QLabel("")
        self.err.setObjectName("errorLabel")
        self.err.setWordWrap(True)
        lay.addWidget(self.err)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                              QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.connect_)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def fetch_pin(self) -> None:
        from ..sync_client import Transport
        try:
            fp = Transport(self.url.text()).server_fingerprint()
        except (AppError, OSError) as exc:
            self.err.setText(exc.message() if isinstance(exc, AppError) else str(exc))
            return
        if ui.confirm(self, tr("c_confirm_pin", fp=fp)):
            self.pin.setText(fp)

    def connect_(self) -> None:
        try:
            try:
                self.client.configure(self.url.text(), self.pin.text(), self.ca.text())
            except AppError as exc:
                if exc.key != "err_c_cache_other_server" or not ui.confirm(
                        self, tr("c_confirm_wipe")):
                    raise
                self.client.configure(self.url.text(), self.pin.text(), self.ca.text(),
                                      wipe_cache=True)
            self.client.login(self.user.text(), self.password.text())
        except AppError as exc:
            self.err.setText(exc.message())
            return
        finally:
            self.password.clear()
        self.accept()


class SyncPanel(QWidget):
    """Synchronization status, manual sync, unsent changes, conflicts, log."""

    def __init__(self, controller: SyncController, on_change=None, parent=None):
        super().__init__(parent)
        self.ctl = controller
        self.client = controller.client
        self.store = self.client.store
        self.on_change = on_change
        v = QVBoxLayout(self)
        self.status = QLabel("")
        self.status.setObjectName("syncStatus")
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.RichText)
        v.addWidget(self.status)
        row = QHBoxLayout()
        self.b_sync = QPushButton(tr("c_sync_now"))
        self.b_sync.setObjectName("primary")
        self.b_sync.clicked.connect(self.sync)
        b_conn = QPushButton(tr("c_connect"))
        b_conn.clicked.connect(self.connect_dialog)
        b_out = QPushButton(tr("c_sign_out"))
        b_out.clicked.connect(self.sign_out)
        for b in (self.b_sync, b_conn, b_out):
            row.addWidget(b)
        row.addStretch(1)
        v.addLayout(row)
        tabs = QTabWidget()
        self.outbox = QListWidget()
        self.conflicts = QListWidget()
        self.conflicts.setObjectName("conflictList")
        cw = QWidget()
        cv = QVBoxLayout(cw)
        cv.addWidget(self.conflicts, 1)
        cr = QHBoxLayout()
        b_mine = QPushButton(tr("c_keep_mine"))
        b_mine.clicked.connect(lambda: self.resolve("mine"))
        b_srv = QPushButton(tr("c_keep_server"))
        b_srv.clicked.connect(lambda: self.resolve("server"))
        b_disc = QPushButton(tr("c_discard_rejected"))
        b_disc.clicked.connect(self.discard)
        for b in (b_mine, b_srv, b_disc):
            cr.addWidget(b)
        cv.addLayout(cr)
        self.log = QListWidget()
        tabs.addTab(self.outbox, tr("c_tab_outbox"))
        tabs.addTab(cw, tr("c_tab_conflicts"))
        tabs.addTab(self.log, tr("c_tab_log"))
        v.addWidget(tabs, 1)
        controller.finished.connect(self._done)
        self.refresh()

    def refresh(self) -> None:
        s = self.client.status()
        color = "#15803d" if s["last_status"] == "ok" else "#b45309"
        state = tr("c_sync_ok") if s["last_status"] == "ok" else (
            tr("c_sync_never") if not s["last_status"] else tr("c_sync_problem"))
        self.status.setText(
            f"<b style='color:{color}'>{state}</b> · {tr('c_server_url')}: "
            f"{s['server_url'] or '-'} · {tr('c_username')}: {s['username'] or '-'} "
            f"({tr('c_role_' + s['role']) if s['role'] else '-'})<br>"
            f"{tr('c_last_sync')}: {s['last_sync_at'] or '-'} · "
            f"{tr('c_pending')}: {s['pending']} · {tr('c_blocked')}: {s['blocked']} · "
            f"{tr('c_rejected')}: {s['rejected']} · {tr('c_conflicts')}: {s['conflicts']}"
            + (f"<br><span style='color:#b91c1c'>{self.client.last_error}</span>"
               if self.client.last_error else ""))
        self.outbox.clear()
        for o in self.store.outbox():
            it = QListWidgetItem(f"[{tr('c_os_' + o['status'])}] {o['op']} {o['entity']} "
                                 f"{o['record_id'][:8]} · {o['created_at']} "
                                 f"{o['last_error']}")
            it.setData(Qt.ItemDataRole.UserRole, o["op_id"])
            self.outbox.addItem(it)
        self.conflicts.clear()
        for c in self.store.conflicts():
            try:
                mine = json.loads(c["local_payload"])
                theirs = json.loads(c["server_data"] or "{}")
            except ValueError:
                mine, theirs = {}, {}
            diff = ", ".join(f"{k}: {theirs.get(k)!s} → {v!s}" for k, v in mine.items()
                             if theirs.get(k) != v)[:300]
            it = QListWidgetItem(f"{c['entity']} {theirs.get('code') or c['record_id'][:8]} "
                                 f"({tr('c_server_rev')} {c['server_revision']}): {diff}")
            it.setData(Qt.ItemDataRole.UserRole, c["op_id"])
            self.conflicts.addItem(it)
        self.log.clear()
        for e in self.store.sync_log(200):
            self.log.addItem(f"{e['ts']} {e['level']} {e['event']} {e['detail']}")

    def sync(self) -> None:
        if not self.client.signed_in:
            self.connect_dialog()
            return
        if self.ctl.start():
            self.b_sync.setEnabled(False)
            self.status.setText(tr("c_syncing"))

    def _done(self, res, err) -> None:
        self.b_sync.setEnabled(True)
        self.refresh()
        if self.on_change:
            self.on_change()

    def connect_dialog(self) -> None:
        if run_dialog(ConnectDialog(self, self.client)):
            self.refresh()
            self.ctl.start()

    def sign_out(self) -> None:
        if ui.confirm(self, tr("c_confirm_sign_out")):
            self.client.logout()
            self.refresh()

    def _selected(self, lst: QListWidget) -> str | None:
        it = lst.currentItem()
        return it.data(Qt.ItemDataRole.UserRole) if it else None

    def resolve(self, keep: str) -> None:
        op = self._selected(self.conflicts)
        if not op:
            return
        ok, _ = ui.guarded(self, self.store.resolve_conflict, op, keep)
        if ok:
            self.refresh()
            if self.on_change:
                self.on_change()
            self.ctl.start()

    def discard(self) -> None:
        op = self._selected(self.outbox)
        if op and ui.confirm(self, tr("c_confirm_discard")):
            ok, _ = ui.guarded(self, self.store.discard_rejected, op)
            if ok:
                self.refresh()
                if self.on_change:
                    self.on_change()


class CheckList(QWidget):
    def __init__(self, items: list[tuple[str, str]], parent=None):
        super().__init__(parent)
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        self.boxes = {}
        for key, label in items:
            cb = QCheckBox(label)
            cb.setChecked(True)
            self.boxes[key] = cb
            h.addWidget(cb)

    def selected(self) -> list[str]:
        return [k for k, b in self.boxes.items() if b.isChecked()]
