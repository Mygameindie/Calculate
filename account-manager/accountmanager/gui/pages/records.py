"""Pages for accounts, credentials, transactions, budgets, subscriptions,
assets and categories."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

from PySide6.QtCore import QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QPushButton

from ...i18n import tr
from .. import ui
from .base import EntityPage


class AccountsPage(EntityPage):
    page_key = "accounts"
    entity = "accounts"
    columns = ["name", "type", "group_name", "currency", "opening_balance", "balance",
               "reported_balance",
               "institution", "account_number", "external_id", "tags", "archived"]
    filters = ["type", "group_name", "currency", "archived"]
    totals_key = "balance"

    def extra_buttons(self):
        self.btn_history = QPushButton(tr("btn_view_transactions"))
        self.btn_history.clicked.connect(self.view_transactions)
        self.btn_sync = QPushButton(tr("btn_sync_accounts"))
        self.btn_sync.clicked.connect(self.sync_from_file)
        return [self.btn_history, self.btn_sync]

    def selection_changed(self, row):
        if hasattr(self, "btn_history"):
            self.btn_history.setEnabled(row is not None)

    def footer_text(self, rows):
        rows = [r for r in rows if not r["archived"]]
        return super().footer_text(rows)

    def view_transactions(self):
        row = self.selected()
        if row:
            self.main.show_transactions_for(account_id=row["id"])

    def sync_from_file(self, path: str | None = None):
        path = path or ui.open_file(self, tr("btn_sync_accounts"), "JSON (*.json)")
        if not path:
            return None
        try:
            with open(path, encoding="utf-8-sig") as fh:
                records = json.load(fh)
        except (OSError, ValueError) as exc:
            ui.error(self, tr("err_file_parse", file=path, detail=str(exc)))
            return None
        if isinstance(records, dict):
            records = records.get("accounts", [])
        ok, res = ui.guarded(self, self.ledger.sync_accounts, records)
        if ok:
            counts = {}
            for r in res:
                counts[r["action"]] = counts.get(r["action"], 0) + 1
            diffs = [f"{r['external_id']}: {r['difference']} {r['currency']}" for r in res
                     if r.get("difference") and Decimal(r["difference"]) != 0]
            msg = tr("sync_result", created=counts.get("created", 0),
                     updated=counts.get("updated", 0), unchanged=counts.get("unchanged", 0))
            if diffs:
                msg += "\n\n" + tr("sync_differences") + "\n" + "\n".join(diffs)
            ui.info(self, msg)
            self.changed()
            self.refresh()
        return res


class CategoriesPage(EntityPage):
    page_key = "categories"
    entity = "categories"
    columns = ["name", "kind", "archived"]
    filters = ["kind", "archived"]


class CredentialsPage(EntityPage):
    page_key = "credentials"
    entity = "credentials"
    columns = ["label", "account_id", "username", "url", "api_reference", "has_secret"]
    filters = ["account_id"]

    def extra_buttons(self):
        self.btn_set = QPushButton(tr("btn_set_secret"))
        self.btn_set.clicked.connect(self.set_secret)
        self.btn_reveal = QPushButton(tr("btn_reveal_secret"))
        self.btn_reveal.clicked.connect(self.reveal_secret)
        self.btn_copy = QPushButton(tr("btn_copy_secret"))
        self.btn_copy.clicked.connect(self.copy_secret)
        self.btn_clear = QPushButton(tr("btn_clear_secret"))
        self.btn_clear.clicked.connect(self.clear_secret)
        return [self.btn_set, self.btn_reveal, self.btn_copy, self.btn_clear]

    def selection_changed(self, row):
        if not hasattr(self, "btn_set"):
            return
        self.btn_set.setEnabled(row is not None)
        has = bool(row and row.get("has_secret"))
        for b in (self.btn_reveal, self.btn_copy, self.btn_clear):
            b.setEnabled(has)

    def set_secret(self, value: str | None = None):
        row = self.selected()
        if not row:
            return False
        if value is None:
            value = ui.ask_text(self, tr("btn_set_secret"),
                                tr("secret_prompt", label=row["label"]), password=True)
        if not value:
            return False
        ok, _ = ui.guarded(self, self.ledger.set_secret, row["id"], value)
        if ok:
            self.refresh()
            self.select_id(row["id"])
            self.main.status(tr("msg_secret_saved"))
        return ok

    def reveal_secret(self):
        row = self.selected()
        if not row:
            return None
        ok, value = ui.guarded(self, self.ledger.get_secret, row["id"], "reveal")
        if ok:
            if value is None:
                ui.error(self, tr("err_secret_missing"))
            else:
                ui.info(self, tr("secret_revealed", label=row["label"], value=value),
                        tr("btn_reveal_secret"))
        return value if ok else None

    def copy_secret(self):
        row = self.selected()
        if not row:
            return False
        ok, value = ui.guarded(self, self.ledger.get_secret, row["id"], "copy")
        if not ok or value is None:
            if ok:
                ui.error(self, tr("err_secret_missing"))
            return False
        cb = QGuiApplication.clipboard()
        cb.setText(value)
        secs = int(self.ledger.get_setting("clipboard_clear_seconds") or 20)

        def clear():
            if cb.text() == value:
                cb.clear()
        QTimer.singleShot(secs * 1000, clear)
        self.main.status(tr("msg_copied", seconds=secs))
        return True

    def clear_secret(self):
        row = self.selected()
        if not row:
            return False
        if not ui.confirm(self, tr("confirm_clear_secret", label=row["label"])):
            return False
        ok, _ = ui.guarded(self, self.ledger.clear_secret, row["id"])
        if ok:
            self.refresh()
        return ok


class TransactionsPage(EntityPage):
    page_key = "transactions"
    entity = "transactions"
    columns = ["date", "kind", "account_id", "amount", "currency", "category_id",
               "to_account_id", "to_amount", "payee", "description", "reference", "tags",
               "external_id"]
    filters = ["kind", "account_id", "category_id", "currency", "date_from", "date_to"]

    def footer_text(self, rows):
        from ...money import CurrencyTotals, format_amount
        inc, exp = CurrencyTotals(), CurrencyTotals()
        for r in rows:
            if r["kind"] == "income":
                inc.add(r["currency"], r["amount_minor"])
            elif r["kind"] == "expense":
                exp.add(r["currency"], r["amount_minor"])
        cm = self.ledger.currency_map()
        parts = []
        for c in sorted(set(inc.currencies()) | set(exp.currencies())):
            d = cm[c]["decimals"]
            parts.append(f"{c}: {tr('col_income')} {format_amount(inc.get(c), d)} / "
                         f"{tr('col_expense')} {format_amount(exp.get(c), d)} / "
                         f"{tr('col_net')} {format_amount(inc.get(c) - exp.get(c), d)}")
        text = tr("rows_count", count=len(rows))
        return text + ("   |   " + "   ".join(parts) if parts else "")

    def inline_editable(self, row, field):
        if field.name == "category_id" and row["kind"] == "transfer":
            return False
        return True

    def dialog_defaults(self):
        return {"date": date.today().isoformat()}


class IncomePage(TransactionsPage):
    page_key = "income"
    fixed = {"kind": "income"}
    columns = ["date", "account_id", "amount", "currency", "category_id", "payee",
               "description", "reference", "tags"]
    filters = ["account_id", "category_id", "currency", "date_from", "date_to"]


class ExpensesPage(IncomePage):
    page_key = "expenses"
    fixed = {"kind": "expense"}


class BudgetsPage(EntityPage):
    page_key = "budgets"
    entity = "budgets"
    columns = ["name", "category_id", "currency", "period", "amount", "spent", "remaining",
               "used_percent", "status", "alert_percent", "active"]
    filters = ["period", "currency"]


class SubscriptionsPage(EntityPage):
    page_key = "subscriptions"
    entity = "subscriptions"
    columns = ["name", "vendor", "amount", "currency", "cycle", "next_renewal", "account_id",
               "category_id", "remind_days", "active"]
    filters = ["cycle", "currency", "active"]

    def extra_buttons(self):
        self.btn_pay = QPushButton(tr("btn_record_payment"))
        self.btn_pay.clicked.connect(self.record_payment)
        return [self.btn_pay]

    def selection_changed(self, row):
        if hasattr(self, "btn_pay"):
            self.btn_pay.setEnabled(bool(row and row["active"]))

    def dialog_defaults(self):
        return {"next_renewal": date.today().isoformat()}

    def footer_text(self, rows):
        from ...money import CurrencyTotals, format_amount
        per_month = CurrencyTotals()
        factor = {"weekly": (52, 12), "monthly": (1, 1), "quarterly": (1, 3), "yearly": (1, 12)}
        for r in rows:
            if r["active"]:
                num, den = factor[r["cycle"]]
                per_month.add(r["currency"], r["amount_minor"] * num // den)
        cm = self.ledger.currency_map()
        parts = [format_amount(v, cm[c]["decimals"], code=c)
                 for c, v in per_month.as_dict().items()]
        text = tr("rows_count", count=len(rows))
        if parts:
            text += "   |   " + tr("monthly_cost_estimate") + ": " + "   ".join(parts)
        return text

    def record_payment(self):
        row = self.selected()
        if not row:
            return None
        amount = self.ledger.fmt(row["amount_minor"], row["currency"])
        if not ui.confirm(self, tr("confirm_record_payment", name=row["name"], amount=amount,
                                   date=row["next_renewal"])):
            return None
        ok, tx = ui.guarded(self, self.ledger.record_subscription_payment, row["id"])
        if ok:
            self.changed()
            self.refresh()
            self.select_id(row["id"])
            self.main.status(tr("msg_payment_recorded"))
        return tx if ok else None


class AssetsPage(EntityPage):
    page_key = "assets"
    entity = "assets"
    columns = ["kind", "name", "category", "value", "currency", "acquired_date"]
    filters = ["kind", "currency"]

    def footer_text(self, rows):
        from ...money import CurrencyTotals, format_amount
        a, li = CurrencyTotals(), CurrencyTotals()
        for r in rows:
            (a if r["kind"] == "asset" else li).add(r["currency"], r["value_minor"])
        cm = self.ledger.currency_map()
        parts = []
        for c in sorted(set(a.currencies()) | set(li.currencies())):
            d = cm[c]["decimals"]
            parts.append(f"{c}: {tr('v_asset')} {format_amount(a.get(c), d)} - "
                         f"{tr('v_liability')} {format_amount(li.get(c), d)} = "
                         f"{format_amount(a.get(c) - li.get(c), d)}")
        return tr("rows_count", count=len(rows)) + ("   |   " + "   ".join(parts) if parts else "")
