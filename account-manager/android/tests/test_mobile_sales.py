"""Android Sales screens on the Toga dummy backend against a real HTTPS sync
server (disposable SQLite database, synthetic data)."""

import os

import pytest
import toga

from accountmanager.i18n_catalog import TH

os.environ.setdefault("COMMERCE_PBKDF2_ITERATIONS", "1000")


@pytest.fixture
def server(tmp_path):
    pytest.importorskip("cryptography")
    from commerce_server.api import make_server, serve_in_thread
    from commerce_server.service import Service
    from commerce_server.tls import generate
    fp = generate(tmp_path / "s.crt", tmp_path / "s.key", ["127.0.0.1"])
    svc = Service(f"sqlite:///{(tmp_path / 's.db').as_posix()}", tmp_path / "bk")
    svc.create_user("manager", "manager-pass-1", "manager")
    svc.create_user("sales", "sales-pass-1", "sales")
    srv = make_server(svc, "127.0.0.1", 0, str(tmp_path / "s.crt"), str(tmp_path / "s.key"))
    serve_in_thread(srv)
    yield {"svc": svc, "url": f"https://127.0.0.1:{srv.server_address[1]}", "fp": fp}
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def manager(tmp_path, server):
    from accountmanager.secrets_store import MemorySecretStore
    from commerce.local_store import LocalStore
    from commerce.sync_client import SyncClient
    st = LocalStore(tmp_path / "mgr.db")
    cli = SyncClient(st, MemorySecretStore())
    cli.configure(server["url"], pin=server["fp"])
    cli.login("manager", "manager-pass-1")
    yield cli
    st.close()


def test_sales_page_opens_offline(h):
    h.app.open_root("sales")
    text = h.all_text()
    assert TH["c_sync_now"] in text and TH["c_not_signed_in"] in text
    h.press(TH["c_tab_conflicts"])
    h.app.back()
    h.press(TH["c_new_order"])
    assert TH["c_select_customer"] in h.all_text()
    assert not h.errors()


def test_android_end_to_end(h, server, manager):
    from accountmanager_mobile import sales
    from commerce import analytics
    # Customer Manager registers a customer
    cid = manager.store.create("customers", {"name": "ลูกค้ามือถือ", "phone": "0811112222"})
    manager.sync()
    # Android signs in through the connect screen
    h.app.open_root("sales")
    h.press(TH["c_connect"])
    page = h.app.page
    page.url.value = server["url"]
    page.pin.value = server["fp"]
    page.user.value = "sales"
    page.password.value = "sales-pass-1"
    h.press(TH["c_connect"])
    assert not h.errors(), h.errors()
    store, client = sales.commerce_for(h.app)
    assert client.signed_in and store.role == "sales"
    assert store.get("customers", cid)["code"] == "C00001"
    # select the customer and calculate an order
    h.press(TH["c_new_order"])
    form = h.app.page
    h.press(TH["c_select_customer"])
    h.press("ลูกค้ามือถือ")
    assert h.app.page is form and form.customer_id == cid
    w = form.line_inputs[0]
    w["product_name"].value = "กาแฟ"
    w["quantity"].value = "3"
    w["price"].value = "45"
    w["cost"].value = "20"
    form.extra_in["shipping"].value = "30"
    form.paid_in.value = "50"
    form._changed(None)
    assert "165.00" in form.totals.text
    h.press(TH["c_save_order"])
    assert not h.errors(), h.errors()
    oid = form.oid
    assert oid
    h.press(TH["c_save_order"])          # second save updates, no duplicate
    assert len(store.all("orders")) == 1
    h.run(sales.run_sync(h.app))
    assert client.status()["pending"] == 0
    # Customer Manager sees it and records the rest
    manager.sync()
    o = manager.store.get("orders", oid)
    assert o["total_minor"] == 16500 and o["source"] == "calculate-android"
    manager.store.create("payments", {"order_id": oid, "amount_minor": 11500,
                                      "currency": "THB", "method": "transfer"})
    manager.sync()
    h.run(sales.run_sync(h.app))
    ds = store.dataset()
    assert ds.order_state(ds.orders[oid])["payment_status"] == "paid"
    assert analytics.customer_stats(ds, cid) == analytics.customer_stats(
        manager.store.dataset(), cid)
    # detail screen, receipt and payment screen
    h.app.push(sales.make_pages()["OrderDetailPage"](h.app, oid))
    assert TH["c_ps_paid"] in h.all_text()
    h.press(TH["cm_btn_receipt"])
    assert h.saved and h.saved[-1].read_text(encoding="utf-8").startswith("<!DOCTYPE html>")
    # sales role cannot refund: the button is hidden
    with pytest.raises(AssertionError):
        h.button(TH["cm_btn_refund"])
    assert not h.errors()


def test_android_payment_and_conflict_screens(h, server, manager):
    from accountmanager_mobile import sales
    cid = manager.store.create("customers", {"name": "Conflict"})
    manager.sync()
    store, client = sales.commerce_for(h.app)
    client.configure(server["url"], pin=server["fp"])
    client.login("sales", "sales-pass-1")
    h.run(sales.run_sync(h.app))
    manager.store.update("customers", cid, {"phone": "1"})
    manager.sync()
    store.update("customers", cid, {"phone": "2"})
    h.run(sales.run_sync(h.app))
    h.app.open_root("sales")
    h.press(TH["c_tab_conflicts"])
    h.press(TH["c_keep_mine"])
    assert not h.errors()
    manager.sync()
    assert manager.store.get("customers", cid)["phone"] == "2"
    assert isinstance(h.app.main_window.content, toga.Box)
