"""GUI end to end with a real HTTPS sync server and synthetic data:
Customer Manager creates a customer -> Calculate App (Account Manager desktop)
selects it, calculates and saves an order -> sync -> Customer Manager records
a payment -> both apps show the same history, balance and dashboard."""

import pytest

from accountmanager.gui import ui
from accountmanager.gui.main_window import MainWindow as CalcWindow
from accountmanager.secrets_store import MemorySecretStore
from commerce import analytics
from commerce.qt import widgets as cw


@pytest.fixture
def msgs(monkeypatch):
    log = {"info": [], "error": [], "confirm": []}
    monkeypatch.setattr(ui, "info", lambda p, t, title=None: log["info"].append(t))
    monkeypatch.setattr(ui, "error", lambda p, t, title=None: log["error"].append(t))
    monkeypatch.setattr(ui, "confirm", lambda p, t, title=None: log["confirm"].append(t) or True)
    return log


@pytest.fixture
def cm(qtbot, tmp_path, server, msgs):
    from customermanager.app import build
    from customermanager.window import MainWindow
    settings, store, client = build(tmp_path / "cm", MemorySecretStore())
    settings.set("sync_minutes", 0)
    client.configure(server["url"], pin=server["fp"])
    client.login("manager", "manager-pass-1")
    w = MainWindow(settings, store, client)
    w.sync.set_interval(0)
    w.house.stop()
    qtbot.addWidget(w)
    w.show()
    ctl = w.sync
    yield w
    qtbot.waitUntil(lambda: not ctl.running, timeout=30000)
    qtbot.wait(100)
    store.close()


@pytest.fixture
def calc(qtbot, ledger, server, msgs):
    w = CalcWindow(ledger)
    w.poll.stop()
    w.housekeeping.stop()
    qtbot.addWidget(w)
    w.show()
    page = w.go("sales")
    page.ctl.set_interval(0)
    page.client.configure(server["url"], pin=server["fp"])
    page.client.login("sales", "sales-pass-1")
    ctl, store = page.ctl, page.store
    yield w, page
    qtbot.waitUntil(lambda: not ctl.running, timeout=30000)
    qtbot.wait(100)
    store.close()


def test_full_workflow(cm, calc, server, msgs, tmp_path, monkeypatch):
    calc_win, sales = calc
    # 1. create a customer in Customer Manager
    page = cm.go("customers")
    dlg = cw.CustomerDialog(page, cm.store)
    dlg.w["name"].setText("สมหญิง ทดสอบ")
    dlg.w["phone"].setText("0800000001")
    dlg.w["line_id"].setText("somying")
    dlg.custom.setPlainText("Size: M")
    dlg.save()
    cid = dlg.saved_id
    assert cid and dlg.result() == 1
    cm.sync.sync_now()
    code = cm.store.get("customers", cid)["code"]
    assert code == "C00001"

    # 2. select the customer in the Calculate App (after sync)
    sales.ctl.sync_now()
    sales.refresh()
    ed = sales.editor
    cw.fill_customers(ed.customer, sales.store, cid)
    ed._customer_changed()
    assert "0" in ed.cust_info.text()
    # 3. calculate: 2 x 150.00 - 10.00 discount + 1 x 99.50, shipping 40, order discount 5
    ed.set_cell(0, "product_name", "เสื้อยืด")
    ed.set_cell(0, "variation", "M")
    ed.set_cell(0, "quantity", "2")
    ed.set_cell(0, "unit_price", "150")
    ed.set_cell(0, "unit_cost", "80")
    ed.set_cell(0, "discount", "10")
    r = ed.add_line("หมวก", "", "1", "99.50", "40")
    assert r == 1
    ed.shipping.setText("40")
    ed.discount.setText("5")
    t = ed.calculation()
    assert t["total_minor"] == 30000 - 1000 + 9950 - 500 + 4000
    assert t["profit_minor"] == t["total_minor"] - 4000 - (16000 + 4000)
    assert "424.50" in ed.totals.text()
    ed.initial_paid.setText("100")
    # 4. save the order (pressing save twice must not duplicate)
    oid = sales.save_order()
    assert oid and sales.save_order() == oid
    assert len(sales.store.all("orders")) == 1
    # 5. synchronize to the server / Customer Manager
    res = sales.ctl.sync_now()     # a background sync may already have sent them
    assert res["integrity_ok"] and sales.client.status()["pending"] == 0
    assert oid in server["svc"].dataset().orders
    cm.sync.sync_now()
    orders = cm.go("orders")
    orders.refresh()
    assert orders.table.rowCount() == 1
    o = cm.store.get("orders", oid)
    assert o["total_minor"] == t["total_minor"] and o["source"] == "calculate-desktop"
    # 6. record the remaining payment in Customer Manager
    pd = cw.PaymentDialog(orders, cm.store, o)
    assert pd.amount.text() == "324.50"
    pd.save()
    assert pd.saved_id
    cm.sync.sync_now()
    # 7-8. purchase history and dashboard
    ds = cm.store.dataset()
    st = analytics.customer_stats(ds, cid)
    assert st["spent"] == {"THB": t["total_minor"]} and st["outstanding"] == {}
    dash = cm.go("dashboard")
    dash.period.setCurrentIndex(dash.period.findData("all"))
    dash.refresh()
    assert dash.data["total_orders"] == 1 and dash.data["revenue"] == t["total_minor"]
    assert "424.50" in dash.cards["revenue"].value.text()
    assert dash.data["outstanding"] == 0
    # 9. the Calculate App shows the same state
    sales.ctl.sync_now()
    sales.refresh()
    ds2 = sales.store.dataset()
    assert analytics.customer_stats(ds2, cid) == analytics.customer_stats(ds, cid)
    assert ds2.order_state(ds2.orders[oid])["payment_status"] == "paid"
    assert sales.store.get("orders", oid)["code"].startswith("SO")
    assert msgs["error"] == []

    # receipts, reports and exports
    from commerce.receipt import receipt_html
    pdf = cw.html_to_pdf(receipt_html(ds, oid), str(tmp_path / "r.pdf"))
    assert (tmp_path / "r.pdf").read_bytes()[:4] == b"%PDF"
    rep = cm.go("reports")
    for i in range(rep.kind.count()):
        rep.kind.setCurrentIndex(i)
        rep.refresh()
        for f in ("csv", "xlsx", "pdf"):
            p = rep.write(str(tmp_path / f"rep{i}.{f}"), f)
            assert (tmp_path / f"rep{i}.{f}").stat().st_size > 0, p
    # local backup / restore of the cache
    bk = cm.go("backup")
    m = cm.backup_local("manual")
    bk.refresh()
    assert bk.local.count() == 1
    cm.restore_local(m)
    assert cm.store.get("orders", oid)["total_minor"] == t["total_minor"]
    assert pdf


def test_every_page_both_languages(cm, msgs):
    from customermanager.window import PAGES
    for lang in ("th", "en"):
        if cm.settings.get("language") != lang:
            cm.toggle_language()
        for key, _, _ in PAGES:
            cm.go(key)
    cm.toggle_theme()
    assert cm.settings.get("theme") == "dark"
    assert msgs["error"] == []


def test_offline_order_from_calculate_app(calc, server, msgs):
    _, sales = calc
    cid = sales.store.create("customers", {"name": "Offline shop"})
    good = sales.store.meta("server_url")
    sales.store.set_meta("server_url", "https://127.0.0.1:1")
    cw.fill_customers(sales.editor.customer, sales.store, cid)
    sales.editor.set_cell(0, "product_name", "Item")
    sales.editor.set_cell(0, "unit_price", "10")
    assert sales.save_order()
    with pytest.raises(Exception):
        sales.ctl.sync_now()
    sales.refresh()
    assert "2" in sales.status_line.text() or sales.client.status()["pending"] == 2
    sales.store.set_meta("server_url", good)
    sales.ctl.sync_now()
    assert sales.client.status()["pending"] == 0
    assert len(server["svc"].dataset().orders) == 1
