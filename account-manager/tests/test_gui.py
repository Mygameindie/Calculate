"""GUI tests: navigation, record CRUD through dialogs, inline editing, and the
buttons of every page. Message boxes are replaced by recorders."""

import pytest
from PySide6.QtCore import QDate, Qt

from accountmanager import backup
from accountmanager.gui import ui
from accountmanager.gui.main_window import PAGES, MainWindow
from accountmanager.i18n import tr
from conftest import cat, make_bot


@pytest.fixture
def msgs(monkeypatch):
    log = {"info": [], "error": [], "confirm": []}
    monkeypatch.setattr(ui, "info", lambda p, t, title=None: log["info"].append(t))
    monkeypatch.setattr(ui, "error", lambda p, t, title=None: log["error"].append(t))
    log["answer"] = True

    def confirm(p, t, title=None):
        log["confirm"].append(t)
        return log["answer"]
    monkeypatch.setattr(ui, "confirm", confirm)
    return log


@pytest.fixture
def win(qtbot, ledger, msgs):
    w = MainWindow(ledger)
    qtbot.addWidget(w)
    w.poll.stop()
    w.housekeeping.stop()
    w.show()
    return w


def fill(dlg, **values):
    for k, v in values.items():
        dlg.widgets[k].set_value(v)


def test_navigate_all_pages_both_languages(win, msgs, thb_account):
    # with a record present, filter lists are refilled on refresh (regression: recursion)
    for lang in ("th", "en"):
        if win.ledger.get_setting("language") != lang:
            win.toggle_language()
        for key, _, _ in PAGES:
            page = win.go(key)
            assert win.stack.currentWidget() is page
            assert page.title.text() == tr(f"nav_{key}", lang=lang)
    assert msgs["error"] == []
    assert win.nav.item(0).text().endswith("Dashboard")


def test_theme_toggle(win):
    win.toggle_theme()
    assert win.ledger.get_setting("theme") == "dark"
    win.toggle_theme()
    assert win.ledger.get_setting("theme") == "light"


def test_account_crud_via_dialogs(win, msgs, qtbot):
    page = win.go("accounts")
    dlg = page.add_record()
    fill(dlg, name="GUI Bank", type="bank", currency="THB", opening_balance="1,000.25",
         group_name="Biz")
    dlg.save()
    assert not dlg.isVisible()
    rows = win.ledger.list("accounts")
    assert rows[0]["name"] == "GUI Bank" and rows[0]["opening_balance_minor"] == 100025
    assert page.model.rowCount() == 1
    # validation error keeps the dialog open with a translated message
    dlg = page.add_record()
    fill(dlg, name="", opening_balance="1")
    dlg.save()
    assert dlg.isVisible() and dlg.error.text()
    dlg.reject()
    page.table.selectRow(0)
    dlg = page.edit_record()
    fill(dlg, name="GUI Bank 2")
    dlg.save()
    assert win.ledger.list("accounts")[0]["name"] == "GUI Bank 2"
    # inline edit of a cell
    col = [c.key for c in page.model.columns].index("institution")
    idx = page.proxy.index(0, col)
    assert page.proxy.setData(idx, "KBank", Qt.ItemDataRole.EditRole)
    qtbot.wait(20)
    assert win.ledger.list("accounts")[0]["institution"] == "KBank"
    # invalid inline value is rejected with an error message
    col = [c.key for c in page.model.columns].index("opening_balance_minor")
    assert not page.proxy.setData(page.proxy.index(0, col), "abc", Qt.ItemDataRole.EditRole)
    assert msgs["error"]
    page.table.selectRow(0)
    msgs["answer"] = False
    assert not page.delete_record()
    msgs["answer"] = True
    page.table.selectRow(0)
    assert page.delete_record()
    assert win.ledger.list("accounts") == []


def test_income_expense_transfer_and_dashboard(win, ledger, thb_account, usd_account, msgs):
    page = win.go("income")
    dlg = page.add_record()
    assert "kind" not in dlg.widgets       # fixed by the page
    fill(dlg, account=thb_account, amount="500.50", payee="Client")
    dlg.save()
    page = win.go("expenses")
    dlg = page.add_record()
    fill(dlg, account=thb_account, amount="100.25", category=cat(ledger, "expense"))
    dlg.save()
    assert ledger.list("transactions", filters={"kind": "expense"})[0]["category_id"]
    page = win.go("transactions")
    dlg = page.add_record()
    fill(dlg, kind="transfer", account=thb_account, to_account=usd_account, amount="350")
    dlg.save()
    assert dlg.isVisible()            # needs explicit received amount
    fill(dlg, to_amount="10.00")
    dlg.save()
    assert not dlg.isVisible()
    kinds = sorted(t["kind"] for t in ledger.list("transactions"))
    assert kinds == ["expense", "income", "transfer"]
    assert ledger.account_balances()[usd_account] == 5025 + 1000
    dash = win.go("dashboard")
    dash.period.setCurrentIndex(dash.period.findData("all_time"))
    dash.currency.setCurrentIndex(dash.currency.findData("THB"))
    dash.refresh()
    assert dash.cards["income"].value.text() == "500.50 THB"
    assert dash.cards["net"].value.text() == "400.25 THB"
    # drill-down from the chart filters the transaction list
    tpage = win.show_transactions_for(kind="income", currency="THB")
    assert tpage.model.rowCount() == 1
    tpage = win.show_transactions_for(account_id=usd_account)
    assert tpage.model.rowCount() == 1    # the transfer into the USD wallet
    assert msgs["error"] == []


def test_dashboard_customize(win):
    dash = win.go("dashboard")
    dlg = dash.customize()
    dlg.boxes["trend_chart"].setChecked(False)
    from PySide6.QtWidgets import QDialogButtonBox
    dlg.findChild(QDialogButtonBox).accepted.emit()
    assert "trend_chart" not in win.ledger.get_setting("dashboard_widgets")
    assert not dash.trend_view.isVisible()


def test_credentials_secret_buttons(win, ledger, msgs, qtbot, secrets):
    page = win.go("credentials")
    dlg = page.add_record()
    fill(dlg, label="Bank web", username="me")
    dlg.secret.setText("hunter2")
    dlg.save()
    page.refresh()
    page.table.selectRow(0)
    assert page.btn_reveal.isEnabled()
    assert page.reveal_secret() == "hunter2"
    assert page.copy_secret()
    from PySide6.QtGui import QGuiApplication
    assert QGuiApplication.clipboard().text() == "hunter2"
    assert page.set_secret("new-pass")
    assert secrets.data and "new-pass" in secrets.data.values()
    page.table.selectRow(0)
    assert page.clear_secret()
    page.table.selectRow(0)
    assert not page.btn_reveal.isEnabled()


def test_budget_subscription_asset_pages(win, ledger, thb_account, msgs):
    page = win.go("budgets")
    dlg = page.add_record()
    fill(dlg, name="Food", currency="THB", amount="3000")
    dlg.save()
    assert ledger.list("budgets")[0]["amount_minor"] == 300000
    page = win.go("subscriptions")
    dlg = page.add_record()
    fill(dlg, name="Music", amount="129", currency="THB", next_renewal="2026-01-15",
         account=thb_account)
    dlg.save()
    page.refresh()
    page.table.selectRow(0)
    tx = page.record_payment()
    assert tx and ledger.get("transactions", tx)["amount_minor"] == 12900
    assert ledger.list("subscriptions")[0]["next_renewal"] == "2026-02-15"
    page = win.go("assets")
    dlg = page.add_record()
    fill(dlg, kind="asset", name="Gold", value="12000", currency="THB")
    dlg.save()
    assert "12,000.00" in page.footer.text()


def test_reports_page(win, ledger, thb_account, tmp_path, msgs):
    ledger.create("transactions", {"kind": "income", "date": QDate.currentDate().toString(
        "yyyy-MM-dd"), "account_id": thb_account, "amount": "77"})
    page = win.go("reports")
    rep = page.preview()
    assert rep["summary"][0]["income"] == "77.00"
    assert page.tables["summary"].rowCount() == 1
    for fmt in ("csv", "xlsx", "json"):
        out = page.export(fmt, str(tmp_path / f"r.{fmt}"))
        assert out and (tmp_path / f"r.{fmt}").exists()
    sched = page.schedules
    dlg = sched.add_record()
    fill(dlg, name="Daily", period="daily", format="json", output_dir=str(tmp_path))
    dlg.save()
    done = sched.run_due()
    assert len(done) == 1


def test_automation_page_approve(win, ledger, thb_account, msgs):
    bot, _ = make_bot(ledger, ["accounts:write"])
    from accountmanager.errors import ApprovalRequired
    with pytest.raises(ApprovalRequired) as e:
        bot.delete("accounts", thb_account)
    page = win.go("automation")
    page.refresh()
    assert "(1)" in win.nav.item([k for k, _, _ in PAGES].index("automation")).text()
    page.select_approval(e.value.request_id)
    assert page.btn_approve.isEnabled()
    assert page.decide(True)
    assert ledger.get_approval(e.value.request_id)["status"] == "approved"
    dlg = page.new_token()
    dlg.name.setText("gui-bot")
    dlg.create()
    assert any("am_" in m for m in msgs["info"])
    assert [t["name"] for t in ledger.list_tokens()][-1] == "gui-bot"
    page.tokens.selectRow(len(page.token_rows) - 1)
    assert page.revoke()


def test_backup_page_and_restore(win, ledger, thb_account, msgs):
    page = win.go("backup")
    res = page.create()
    page.refresh()
    page.table.selectRow(0)
    assert page.verify()["ok"]
    ledger.create("accounts", {"name": "Later", "type": "cash", "currency": "THB"})
    out = page.restore(res["path"])
    assert out and [a["name"] for a in ledger.list("accounts")] == ["Main THB"]
    assert len(backup.list_backups(ledger)) == 2   # manual + pre-restore


def test_import_export_page(win, ledger, thb_account, tmp_path, msgs):
    page = win.go("import_export")
    for fmt in ("json", "xlsx"):
        assert page.export(fmt, str(tmp_path / f"all.{fmt}"))
    assert page.export("csv", str(tmp_path / "csvs"))
    ledger.delete("accounts", thb_account)
    res = page.import_file(str(tmp_path / "all.xlsx"))
    assert res["summary"]["accounts"]["created"] == 1
    for cb in page.entity_boxes.values():
        cb.setChecked(False)
    assert page.export("json", str(tmp_path / "none.json")) is None
    assert msgs["error"]


def test_audit_page_and_settings(win, ledger, msgs):
    page = win.go("audit")
    page.refresh()
    assert page.table.rowCount() >= 1
    page.table.selectRow(0)
    assert page.details.toPlainText()
    assert page.verify()["ok"]
    s = win.go("settings")
    s.language.setCurrentIndex(s.language.findData("en"))
    s.clip.setValue(33)
    assert s.save()
    assert ledger.get_setting("language") == "en" and ledger.get_setting("clipboard_clear_seconds") == 33
    assert win.nav.item(0).text().endswith("Dashboard")
    s = win.pages["settings"]
    s.cli_confirm.setChecked(False)
    msgs["answer"] = False
    assert not s.save()
    assert ledger.get_setting("cli_owner_confirm") is True


def test_external_change_is_picked_up(win, ledger, secrets):
    from accountmanager.ledger import Ledger
    page = win.go("accounts")
    other = Ledger(ledger.paths, secret_store=secrets)
    other.create("accounts", {"name": "From CLI", "type": "bank", "currency": "THB"})
    win.check_external_changes()
    assert page.model.rowCount() == 1
    other.close()
