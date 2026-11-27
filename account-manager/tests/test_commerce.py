"""Customer & order system: pricing, local cache, real HTTPS sync server
(SQLite; also PostgreSQL when COMMERCE_TEST_PG_URL is set). Synthetic data only."""

import json
import sqlite3
import uuid

import pytest

from accountmanager.errors import PermissionDenied, ValidationError
from commerce import analytics, pricing, receipt
from commerce.local_store import LocalStore
from commerce.sync_client import SyncClient, SyncError, Transport
from conftest import make_client

from accountmanager.secrets_store import MemorySecretStore


def order_payload(customer_id, **kw):
    d = {"customer_id": customer_id, "currency": "THB", "ordered_at": "2026-11-20T10:30",
         "items": [{"product_name": "Tea", "variation": "L", "quantity": "2",
                    "unit_price_minor": 12050, "unit_cost_minor": 5000},
                   {"product_name": "Cake", "quantity": "1.5", "unit_price_minor": 9999,
                    "unit_cost_minor": 4000, "discount_minor": 1000}],
         "discount_minor": 500, "shipping_minor": 4000, "fees_minor": 300,
         "payment_method": "transfer"}
    d.update(kw)
    return d


# ------------------------------------------------------------------ pricing
def test_pricing_exact_and_profit_rules():
    t = pricing.calculate(order_payload("x"))
    # 2 x 120.50 = 241.00 ; 1.5 x 99.99 = 149.985 -> 149.99 (half up) - 10.00
    assert [ln["net_minor"] for ln in t["lines"]] == [24100, 13999]
    assert t["subtotal_minor"] == 24100 + 14999
    assert t["total_minor"] == 24100 + 13999 - 500 + 4000 + 300
    assert t["cost_minor"] == 10000 + 6000
    assert t["profit_minor"] == t["total_minor"] - 4000 - 16000
    unknown = order_payload("x")
    unknown["items"][1]["unit_cost_minor"] = None
    assert pricing.calculate(unknown)["profit_minor"] is None
    with pytest.raises(ValidationError):
        pricing.parse_quantity("1.2345")
    with pytest.raises(ValidationError):
        pricing.calculate({"items": [{"product_name": "a", "quantity": 1,
                                      "unit_price_minor": 100, "discount_minor": 200}]})


def test_payment_state():
    assert pricing.payment_state(1000, [])["payment_status"] == "unpaid"
    p = [{"kind": "payment", "amount_minor": 400}]
    s = pricing.payment_state(1000, p)
    assert (s["payment_status"], s["balance_minor"]) == ("partial", 600)
    p.append({"kind": "payment", "amount_minor": 600})
    assert pricing.payment_state(1000, p)["payment_status"] == "paid"
    p.append({"kind": "refund", "amount_minor": 1000})
    assert pricing.payment_state(1000, p)["payment_status"] == "refunded"


# ------------------------------------------------------------------ offline cache
def test_offline_cache_queues_and_derives(tmp_path):
    st = LocalStore(tmp_path / "c.db")
    cid = st.create("customers", {"name": "Somchai", "phone": "0812345678",
                                  "custom": {"Size": "M"}})
    oid = st.create("orders", order_payload(cid))
    total = st.get("orders", oid)["total_minor"]
    st.create("payments", {"order_id": oid, "amount_minor": 1000, "currency": "THB"})
    with pytest.raises(ValidationError):   # overpayment refused locally
        st.create("payments", {"order_id": oid, "amount_minor": total, "currency": "THB"})
    ds = st.dataset()
    cs = analytics.customer_stats(ds, cid)
    assert cs["outstanding"]["THB"] == total - 1000 and cs["spent"]["THB"] == 1000
    assert len(st.pending_ops()) == 3
    pay_op = st.pending_ops()[2]
    assert pay_op["after_op"] == st.pending_ops()[1]["op_id"]   # payment waits for order
    assert "Somchai" in receipt.receipt_text(ds, oid)
    assert "<html>" in receipt.receipt_html(ds, oid)
    st.close()


def test_cache_restore_uses_single_staged_copy(tmp_path):
    st = LocalStore(tmp_path / "c.db")
    st.create("customers", {"name": "A"})
    bak = st.backup_to(tmp_path / "bak.db")
    st.create("customers", {"name": "B"})
    st.restore_from(bak)
    assert [c["name"] for c in st.all("customers")] == ["A"]
    bad = tmp_path / "bad.db"
    bad.write_bytes(b"not a database")
    with pytest.raises(ValidationError):
        st.restore_from(bad)
    assert [c["name"] for c in st.all("customers")] == ["A"]
    assert not list(tmp_path.glob(".restore-*"))
    st.close()


# ------------------------------------------------------------------ end to end
def test_end_to_end_client_manager_payment(tmp_path, server):
    calc = make_client(tmp_path, server, "calc", "sales", "sales-pass-1")      # Calculate App
    mgr = make_client(tmp_path, server, "mgr", "manager", "manager-pass-1")    # Customer Manager
    # 1. customer created in Customer Manager
    cid = mgr.store.create("customers", {"name": "Malee", "phone": "0899999999",
                                         "line_id": "malee"})
    mgr.sync()
    assert mgr.store.get("customers", cid)["code"] == "C00001"
    # 2-4. Calculate App selects the customer, calculates and saves an order
    calc.sync()
    assert calc.store.get("customers", cid)["name"] == "Malee"
    oid = calc.store.create("orders", order_payload(cid, source="calculate-desktop"))
    calc_total = calc.store.get("orders", oid)["total_minor"]
    # 5. sync to the server and Customer Manager
    s = calc.sync()
    assert s["applied"] == 1 and s["integrity_ok"]
    mgr.sync()
    o = mgr.store.get("orders", oid)
    assert o["total_minor"] == calc_total and o["code"].startswith("SO")
    # 6. manager records a partial payment
    mgr.store.create("payments", {"order_id": oid, "kind": "payment", "amount_minor": 20000,
                                  "currency": "THB", "method": "promptpay"})
    assert mgr.sync()["applied"] == 1
    # 7-9. purchase history, dashboard and both apps agree
    calc.sync()
    for cli in (calc, mgr):
        ds = cli.store.dataset()
        st = analytics.customer_stats(ds, cid)
        assert st["spent"] == {"THB": 20000}
        assert st["outstanding"] == {"THB": calc_total - 20000}
        assert st["last_purchase"] == "2026-11-20"
        dash = analytics.dashboard(ds, "THB", "2026-11-01", "2026-11-30")
        assert dash["total_orders"] == 1 and dash["revenue"] == calc_total
        assert dash["outstanding"] == calc_total - 20000
        assert dash["profit_known_orders"] == 1
    srv_ds = server["svc"].dataset()
    assert analytics.customer_stats(srv_ds, cid)["outstanding"] == {"THB": calc_total - 20000}
    assert server["svc"].verify_audit()["ok"]


def test_retry_does_not_duplicate(tmp_path, server):
    cli = make_client(tmp_path, server, "c", "sales", "sales-pass-1")
    cid = cli.store.create("customers", {"name": "Retry"})
    op = cli.store.pending_ops()[0]
    body = {"device_id": cli.store.device_id, "ops": [
        {"op_id": op["op_id"], "op": "create", "entity": "customers", "record_id": cid,
         "base_revision": None, "after_op": None, "payload": json.loads(op["payload"])}]}
    first = cli.call("POST", "/sync/push", body)["results"][0]
    # the response was "lost": the client retries the same operation
    second = cli.call("POST", "/sync/push", body)["results"][0]
    assert first["status"] == "applied" and second["status"] == "duplicate"
    cli.sync()
    assert len(server["svc"].dataset().customers) == 1
    assert len(cli.store.all("customers")) == 1


def test_offline_then_replay(tmp_path, server):
    cli = make_client(tmp_path, server, "c", "sales", "sales-pass-1")
    good_url = server["url"]
    cli.store.set_meta("server_url", "https://127.0.0.1:1")   # simulate no network
    cid = cli.store.create("customers", {"name": "Offline"})
    oid = cli.store.create("orders", order_payload(cid))
    cli.store.create("payments", {"order_id": oid, "amount_minor": 100, "currency": "THB"})
    with pytest.raises(SyncError):
        cli.sync()
    assert len(cli.store.pending_ops()) == 3
    cli.store.set_meta("server_url", good_url)
    s = cli.sync()
    assert s["applied"] == 3 and not cli.store.pending_ops()
    assert len(server["svc"].dataset().payments) == 1


def test_conflict_is_visible_and_recoverable(tmp_path, server):
    a = make_client(tmp_path, server, "a", "manager", "manager-pass-1")
    b = make_client(tmp_path, server, "b", "sales", "sales-pass-1")
    cid = a.store.create("customers", {"name": "Conflict", "phone": "1"})
    a.sync()
    b.sync()
    a.store.update("customers", cid, {"phone": "2"})
    a.sync()
    b.store.update("customers", cid, {"phone": "3"})
    b.store.update("customers", cid, {"notes": "after"})   # chained on the conflicting op
    s = b.sync()
    assert s["conflicts"] == 1
    conf = b.store.conflicts()
    assert len(conf) == 1 and b.store.counts().get("blocked") == 1
    assert b.store.get("customers", cid)["phone"] == "3"      # local view kept
    b.store.resolve_conflict(conf[0]["op_id"], "mine")
    b.sync()
    a.sync()
    srv = server["svc"].dataset().customers[cid]
    assert srv["phone"] == "3" and srv["notes"] == "after"
    assert a.store.get("customers", cid)["phone"] == "3"
    # keep-server path
    a.store.update("customers", cid, {"phone": "4"})
    a.sync()
    b.store.update("customers", cid, {"phone": "5"})
    b.sync()
    b.store.resolve_conflict(b.store.conflicts()[0]["op_id"], "server")
    b.sync()
    assert b.store.get("customers", cid)["phone"] == "4" and not b.store.conflicts()


def test_roles_fail_closed(tmp_path, server):
    mgr = make_client(tmp_path, server, "m", "manager", "manager-pass-1")
    sales = make_client(tmp_path, server, "s", "sales", "sales-pass-1")
    viewer = make_client(tmp_path, server, "v", "viewer", "viewer-pass-1")
    cid = mgr.store.create("customers", {"name": "R"})
    oid = mgr.store.create("orders", order_payload(cid))
    mgr.store.create("payments", {"order_id": oid, "amount_minor": 5000, "currency": "THB"})
    mgr.sync()
    sales.sync()
    viewer.sync()
    # local guard
    with pytest.raises(PermissionDenied):
        sales.store.create("payments", {"order_id": oid, "kind": "refund",
                                        "amount_minor": 100, "currency": "THB"})
    with pytest.raises(PermissionDenied):
        viewer.store.create("customers", {"name": "nope"})
    # bypass the local guard: the server must still refuse
    for cli, op in ((sales, {"op": "create", "entity": "payments", "record_id": str(uuid.uuid4()),
                             "payload": {"order_id": oid, "kind": "refund",
                                         "amount_minor": 100, "currency": "THB"}}),
                    (sales, {"op": "update", "entity": "orders", "record_id": oid,
                             "base_revision": 1, "payload": {"status": "cancelled"}}),
                    (sales, {"op": "erase", "entity": "customers", "record_id": cid,
                             "base_revision": 1, "payload": {"confirm": cid}}),
                    (viewer, {"op": "create", "entity": "customers",
                              "record_id": str(uuid.uuid4()), "payload": {"name": "x"}})):
        op["op_id"] = str(uuid.uuid4())
        r = cli.call("POST", "/sync/push", {"ops": [op]})["results"][0]
        assert r["status"] == "rejected" and r["error"] == "err_c_permission", r
    with pytest.raises(SyncError):
        sales.call("GET", "/users")
    with pytest.raises(SyncError):
        sales.call("POST", "/admin/backups", {})
    with pytest.raises(SyncError):
        sales.call("GET", f"/customers/{cid}/export")
    assert len(server["svc"].dataset().payments) == 1
    # unauthenticated and bad tokens
    t = Transport(server["url"], pin=server["fp"])
    with pytest.raises(SyncError):
        t.request("GET", "/me")
    with pytest.raises(SyncError):
        t.request("GET", "/me", token="cmt_forged")


def test_disabled_user_and_lockout(tmp_path, server):
    svc = server["svc"]
    cli = make_client(tmp_path, server, "s", "sales", "sales-pass-1")
    admin = svc.authenticate(svc.login("admin", "admin-pass-1")["token"])[0]
    uid = svc.db.one("SELECT id FROM users WHERE username='sales'")["id"]
    svc.update_user(admin, uid, active=False)
    with pytest.raises(SyncError):
        cli.sync()
    t = Transport(server["url"], pin=server["fp"])
    for _ in range(5):
        with pytest.raises(SyncError):
            t.request("POST", "/auth/login", {"username": "viewer", "password": "wrong-pw!"})
    with pytest.raises(SyncError):   # locked even with the right password
        t.request("POST", "/auth/login", {"username": "viewer", "password": "viewer-pass-1"})


def test_tls_pin_and_https_enforced(tmp_path, server):
    with pytest.raises(SyncError):
        Transport("http://127.0.0.1:1")
    bad = Transport(server["url"], pin="00" * 32)
    with pytest.raises(SyncError) as e:
        bad.request("GET", "/health")
    assert e.value.key == "err_c_pin_mismatch"
    unverified = Transport(server["url"])   # self-signed, no pin, no CA: refused
    with pytest.raises(SyncError):
        unverified.request("GET", "/health")
    assert Transport(server["url"]).server_fingerprint() == server["fp"]


def test_switching_server_is_scoped(tmp_path, server):
    cli = make_client(tmp_path, server, "c", "manager", "manager-pass-1")
    cli.store.create("customers", {"name": "Private"})
    cli.sync()
    with pytest.raises(SyncError) as e:
        cli.configure("https://127.0.0.1:9", pin=server["fp"])
    assert e.value.key == "err_c_cache_other_server"
    cli.store.create("customers", {"name": "Unsent"})
    with pytest.raises(SyncError) as e:
        cli.configure("https://127.0.0.1:9", pin=server["fp"], wipe_cache=True)
    assert e.value.key == "err_c_cache_unsent"
    cli.sync()
    cli.configure("https://127.0.0.1:9", pin=server["fp"], wipe_cache=True)
    assert cli.store.is_empty() and cli.store.role == "" and not cli.signed_in
    # different account on the same cache with unsent work is refused
    other = make_client(tmp_path, server, "o", "manager", "manager-pass-1")
    other.store.create("customers", {"name": "Mine"})
    with pytest.raises(SyncError) as e:
        other.login("sales", "sales-pass-1")
    assert e.value.key == "err_c_other_account_unsent"
    assert other.store.role == "manager"


def test_backup_restore_epoch(tmp_path, server):
    mgr = make_client(tmp_path, server, "m", "admin", "admin-pass-1")
    c1 = mgr.store.create("customers", {"name": "Before"})
    mgr.sync()
    man = mgr.call("POST", "/admin/backups", {})
    mgr.store.create("customers", {"name": "After"})
    mgr.sync()
    other = make_client(tmp_path, server, "o", "sales", "sales-pass-1")
    other.sync()
    unsent = other.store.create("customers", {"name": "Unsent during restore"})
    res = mgr.call("POST", "/admin/restore", {"file": man["file"], "confirm": "RESTORE"})
    assert res["restored"] >= 1 and res["safety_backup"]
    mgr.sync()
    names = sorted(c["name"] for c in mgr.store.all("customers"))
    assert names == ["Before"]
    other.sync()   # epoch changed: re-download, keep and send unsent work
    names = sorted(c["name"] for c in other.store.all("customers"))
    assert names == ["Before", "Unsent during restore"]
    assert unsent in server["svc"].dataset().customers and c1 in server["svc"].dataset().customers
    with pytest.raises(SyncError):
        mgr.call("POST", "/admin/restore", {"file": man["file"]})   # no confirmation
    assert server["svc"].verify_audit()["ok"]


def test_privacy_export_and_erase(tmp_path, server):
    adm = make_client(tmp_path, server, "a", "admin", "admin-pass-1")
    cid = adm.store.create("customers", {"name": "Erase Me", "phone": "0811111111",
                                         "email": "e@example.com"})
    oid = adm.store.create("orders", order_payload(cid))
    adm.sync()
    doc = adm.call("GET", f"/customers/{cid}/export")
    assert doc["customer"]["name"] == "Erase Me" and len(doc["orders"]) == 1
    adm.store.erase_customer(cid)
    adm.sync()
    c = server["svc"].dataset().customers[cid]
    assert c["name"] == "[erased]" and c["phone"] == "" and c["erased"]
    assert oid in server["svc"].dataset().orders           # accounting kept
    with pytest.raises(ValidationError):
        adm.store.update("customers", cid, {"name": "back"})


def test_integrity_detects_tamper(tmp_path, server):
    cli = make_client(tmp_path, server, "c", "manager", "manager-pass-1")
    cid = cli.store.create("customers", {"name": "T"})
    cli.sync()
    assert cli.verify_integrity()["ok"]
    with cli.store.tx():
        cli.store.conn.execute("UPDATE records SET server_revision=99 WHERE id=?", (cid,))
    assert not cli.verify_integrity()["ok"]
    cli.sync()
    assert cli.verify_integrity()["ok"]


def test_server_migrations_repeatable(tmp_path):
    from commerce_server.service import Service
    url = f"sqlite:///{(tmp_path / 's.db').as_posix()}"
    Service(url).db.close()
    s2 = Service(url)
    assert s2.db.schema_version() == s2.db.latest_migration()
    assert s2.db.migrate() == []
    with pytest.raises(sqlite3.DatabaseError):
        with s2.db.write():
            s2.audit(None, "x")
            s2.db.execute("DELETE FROM audit_log")


def test_reports_and_io(tmp_path):
    from commerce import io
    st = LocalStore(tmp_path / "c.db")
    res = io.import_rows(st, "customers", [{"name": "Imp A", "phone": "=1+1"},
                                           {"name": "Imp B", "email": "b@example.com"}])
    assert res == {"created": 2, "updated": 0}
    with pytest.raises(ValidationError):
        io.import_rows(st, "customers", [{"name": "ok"}, {"name": ""}])
    assert len(st.all("customers")) == 2      # all-or-nothing
    io.import_rows(st, "products", [{"name": "Tea", "unit_price": "45.50", "unit_cost": "",
                                     "variations": "S|M|L"}])
    cid = st.all("customers")[0]["id"]
    oid = st.create("orders", order_payload(cid))
    st.create("payments", {"order_id": oid, "amount_minor": 100, "currency": "THB"})
    ds = st.dataset()
    for kind in analytics.REPORTS:
        rep = analytics.report(ds, kind, currency="THB")
        assert "<table>" in receipt.report_html(ds, rep)
    out = io.export(ds, tmp_path / "c.csv", ["customers"], "csv")
    text = out.read_text(encoding="utf-8-sig")
    assert "'=1+1" in text
    x = io.export(ds, tmp_path / "all.xlsx", ["customers", "products", "orders", "payments"],
                  "xlsx")
    assert x.stat().st_size > 1000
    back = io.read_rows(tmp_path / "c.csv")
    assert back[0]["phone"] in ("'=1+1", "")


def test_postgres_marker(server):
    """Documents which backends ran (sqlite always; postgres when configured)."""
    assert server["svc"].health()["database"] == server["kind"]


def test_report_cells_keep_capital_t():
    from commerce.analytics import Dataset
    rep = {"columns": ["code", "ordered_at", "customer", "currency", "total"], "money": {"total"},
           "rows": [["SO1", "2026-11-27T21:06", "Tom Tea", "THB", 100]]}
    ds = Dataset()
    cells = [receipt.cell_text(rep, c, v, rep["rows"][0], ds)
             for c, v in zip(rep["columns"], rep["rows"][0])]
    assert cells[1] == "2026-11-27 21:06" and cells[2] == "Tom Tea" and cells[3] == "THB"
