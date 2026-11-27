"""Sales page of the Calculate App (Account Manager desktop): select or
register a customer, calculate an order, save it to the shared customer &
order system, look up and edit earlier orders, record payments, print
receipts, and see the synchronization status.

Customer/order data lives in its own file (``commerce.db``) next to the
ledger; the ledger database and its features are not touched.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QLineEdit, QPushButton, QTabWidget,
                               QVBoxLayout, QWidget)

from commerce import analytics
from commerce.local_store import LocalStore
from commerce.pricing import fmt
from commerce.qt.tables import fill_table, make_table, per_currency, selected_id
from commerce.qt.widgets import (CustomerDialog, OrderDialog, OrderEditor, PaymentDialog,
                                 SyncController, SyncPanel, run_dialog, save_receipt)
from commerce.sync_client import SyncClient

from ...i18n import tr
from .. import ui
from .base import Page


def commerce_for(main):
    """One local cache, sync client and sync timer per window (kept across rebuilds)."""
    c = getattr(main, "_commerce", None)
    if c is None:
        store = LocalStore(main.ledger.paths.root / "commerce.db")
        client = SyncClient(store, main.ledger.secrets)
        ctl = SyncController(client, 2, main)
        c = main._commerce = (store, client, ctl)
    return c


class SalesPage(Page):
    page_key = "sales"

    def __init__(self, main):
        super().__init__(main)
        self.store, self.client, self.ctl = commerce_for(main)
        self.ctl.finished.connect(self._synced)
        self.status_line = QLabel("")
        self.status_line.setObjectName("salesSyncStatus")
        self.status_line.setWordWrap(True)
        self.layout_.addWidget(self.status_line)
        self.tabs = QTabWidget()
        self.layout_.addWidget(self.tabs, 1)

        # calculator -> order
        calc = QWidget()
        cv = QVBoxLayout(calc)
        self.editor = OrderEditor(self.store, calc)
        self.editor.source = "calculate-desktop"
        cv.addWidget(self.editor, 1)
        row = QHBoxLayout()
        self.b_save = QPushButton(tr("c_save_order"))
        self.b_save.setObjectName("primary")
        self.b_save.clicked.connect(self.save_order)
        self.b_save_receipt = QPushButton(tr("c_save_and_receipt"))
        self.b_save_receipt.clicked.connect(lambda: self.save_order(receipt=True))
        self.b_new = QPushButton(tr("c_new_calculation"))
        self.b_new.clicked.connect(self.new_calculation)
        self.mode = QLabel("")
        self.mode.setObjectName("muted")
        for w in (self.b_save, self.b_save_receipt, self.b_new):
            row.addWidget(w)
        row.addWidget(self.mode, 1)
        cv.addLayout(row)
        self.tabs.addTab(calc, tr("c_tab_calculate"))

        # orders
        ow = QWidget()
        ov = QVBoxLayout(ow)
        self.o_search = QLineEdit()
        self.o_search.setPlaceholderText(tr("cm_search_orders"))
        self.o_search.textChanged.connect(self.refresh_orders)
        ov.addWidget(self.o_search)
        self.orders = make_table("salesOrders")
        self.orders.cellDoubleClicked.connect(lambda r, c: self.edit_order())
        ov.addWidget(self.orders, 1)
        orow = QHBoxLayout()
        for key, fn in (("cm_btn_edit", self.edit_order), ("cm_btn_pay", self.pay),
                        ("cm_btn_receipt", self.receipt)):
            b = QPushButton(tr(key))
            b.clicked.connect(fn)
            orow.addWidget(b)
        orow.addStretch(1)
        ov.addLayout(orow)
        self.tabs.addTab(ow, tr("c_tab_orders"))

        # customers
        cw = QWidget()
        cvl = QVBoxLayout(cw)
        self.c_search = QLineEdit()
        self.c_search.setPlaceholderText(tr("cm_search_customers"))
        self.c_search.textChanged.connect(self.refresh_customers)
        cvl.addWidget(self.c_search)
        self.customers = make_table("salesCustomers")
        cvl.addWidget(self.customers, 1)
        crow = QHBoxLayout()
        for key, fn in (("cm_btn_new", self.new_customer), ("cm_btn_edit", self.edit_customer),
                        ("c_use_customer", self.use_customer)):
            b = QPushButton(tr(key))
            b.clicked.connect(fn)
            crow.addWidget(b)
        crow.addStretch(1)
        cvl.addLayout(crow)
        self.tabs.addTab(cw, tr("c_tab_customers"))

        self.sync_panel = SyncPanel(self.ctl, on_change=self.refresh)
        self.tabs.addTab(self.sync_panel, tr("c_tab_sync"))
        self.tabs.currentChanged.connect(lambda _i: self.refresh())

    # ---------------------------------------------------------------- refresh
    def refresh(self) -> None:
        s = self.client.status()
        state = tr("c_sync_ok") if s["last_status"] == "ok" else (
            tr("c_sync_never") if not s["last_status"] else tr("c_sync_problem"))
        self.status_line.setText(
            f"{state} · {tr('c_last_sync')}: {s['last_sync_at'] or '-'} · {tr('c_pending')}: "
            f"{s['pending']} · {tr('c_conflicts')}: {s['conflicts']} · "
            f"{s['username'] or tr('c_not_signed_in')}")
        self.refresh_orders()
        self.refresh_customers()
        self.sync_panel.refresh()
        self._update_mode()

    def _update_mode(self) -> None:
        r = self.editor.record
        self.mode.setText(tr("c_editing_order", code=(r.get("code") or tr("c_pending_code")))
                          if r else tr("c_new_order_mode"))

    def refresh_orders(self) -> None:
        ds = self.store.dataset()
        rows = analytics.filter_orders(ds, search=self.o_search.text())
        data, ids = [], []
        for o in rows:
            d = ds.decimals(o["currency"])
            data.append([o.get("code") or tr("c_pending_code"), o["ordered_at"].replace("T", " "),
                         o["customer_name"], tr("c_st_" + o["status"]),
                         fmt(o["total_minor"], d, o["currency"]), fmt(o["balance_minor"], d),
                         tr("c_ps_" + o["payment_status"]),
                         tr("cm_unsynced") if o.get("_pending") else tr("c_synced")])
            ids.append(o["id"])
        fill_table(self.orders, [tr("c_col_code"), tr("c_ordered_at"), tr("c_customer"),
                                 tr("c_status"), tr("c_total"), tr("c_balance"),
                                 tr("c_payment_status"), tr("cm_sync_state")], data, ids, {4, 5})

    def refresh_customers(self) -> None:
        ds = self.store.dataset()
        rows = analytics.customer_rows(ds, self.c_search.text())
        fill_table(self.customers, [tr("c_col_customer_code"), tr("c_f_name"), tr("c_f_phone"),
                                    tr("c_f_line_id"), tr("c_col_orders"),
                                    tr("c_col_outstanding"), tr("c_col_last_purchase")],
                   [[r.get("code") or tr("c_pending_code"), r["name"], r["phone"], r["line_id"],
                     r["order_count"], per_currency(ds, r["outstanding"]), r["last_purchase"]]
                    for r in rows], [r["id"] for r in rows], {4, 5})

    def _synced(self, res, err) -> None:
        if err:
            self.main.status(err)
        if self.editor.record:   # show the server-assigned order number after sync
            self.editor.record = self.store.find("orders", self.editor.record["id"])
        self.refresh()

    # ---------------------------------------------------------------- actions
    def save_order(self, receipt: bool = False) -> str | None:
        oid = self.editor.save()
        if not oid:
            return None
        self.main.status(tr("c_order_saved", code=self.editor.record.get("code") or
                            tr("c_pending_code")))
        self.ctl.start()
        if receipt:
            save_receipt(self, self.store, oid)
        self.refresh()
        return oid

    def new_calculation(self) -> None:
        self.editor.clear()
        from commerce.qt.widgets import fill_customers
        fill_customers(self.editor.customer, self.store)
        self._update_mode()

    def _sel(self, table):
        rid = selected_id(table)
        if not rid:
            ui.info(self, tr("cm_select_row"))
        return rid

    def edit_order(self) -> None:
        oid = self._sel(self.orders)
        if oid and run_dialog(OrderDialog(self, self.store, self.store.get("orders", oid),
                                          source="calculate-desktop")):
            self.ctl.start()
            self.refresh()

    def pay(self) -> None:
        oid = self._sel(self.orders)
        if oid and run_dialog(PaymentDialog(self, self.store, self.store.get("orders", oid))):
            self.ctl.start()
            self.refresh()

    def receipt(self) -> None:
        oid = self._sel(self.orders)
        if oid:
            p = save_receipt(self, self.store, oid)
            if p:
                self.main.status(tr("cm_saved", path=p))

    def new_customer(self) -> None:
        dlg = CustomerDialog(self, self.store)
        if run_dialog(dlg):
            self.ctl.start()
            self.refresh()
            self._use(dlg.saved_id)

    def edit_customer(self) -> None:
        cid = self._sel(self.customers)
        if cid and run_dialog(CustomerDialog(self, self.store, self.store.get("customers",
                                                                              cid))):
            self.ctl.start()
            self.refresh()

    def use_customer(self) -> None:
        cid = self._sel(self.customers)
        if cid:
            self._use(cid)

    def _use(self, cid) -> None:
        from commerce.qt.widgets import fill_customers
        fill_customers(self.editor.customer, self.store, cid)
        self.editor._customer_changed()
        self.tabs.setCurrentIndex(0)


__all__ = ["SalesPage", "commerce_for", "Qt"]
