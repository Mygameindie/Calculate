"""1.2.0 single app: embedded server hosting, adoption of a 1.1.0 Customer
Manager cache without loss, and the shared end-to-end flow inside one window.
Synthetic data, temporary folders; never touches the real registry, firewall
or any real server folder."""

import hashlib
import json
import socket
import subprocess
import sys

import pytest

from accountmanager.gui import ui
from accountmanager.secrets_store import MemorySecretStore
from commerce import analytics, legacy
from commerce.local_store import LocalStore
from commerce.qt import widgets as cw
from commerce_server import hosting
from conftest import make_client


class FakeRegistry:
    def __init__(self):
        self.value = None

    def get(self):
        return self.value

    def set(self, v):
        self.value = v

    def delete(self):
        self.value = None


@pytest.fixture
def fake_reg(monkeypatch):
    reg = FakeRegistry()
    monkeypatch.setattr(hosting, "REGISTRY", reg)
    return reg


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def hosted(tmp_path, fake_reg):
    d = tmp_path / "server"
    info = hosting.setup(d, "owner", "owner-pass-1", port=free_port())
    yield d, info
    hosting.stop(d)


# ------------------------------------------------------------------ hosting
def test_hosting_setup_start_single_instance_and_stop(hosted, fake_reg):
    d, info = hosted
    cfg = json.loads((d / "config.json").read_text(encoding="utf-8"))
    assert cfg["bind"] == "127.0.0.1"                       # local-only default
    assert info["configured"] and not info["running"] and info["fingerprint"]
    with pytest.raises(hosting.HostingError):                 # never recreate
        hosting.setup(d, "x", "another-pass-1")
    key_before = (d / "server.key").read_bytes()
    st = hosting.start_background(d)
    assert st["running"] and st["started"]
    assert hosting.start_background(d)["started"] is False    # no second instance
    # a direct second "serve" on the same folder refuses to run
    second = subprocess.run(hosting.server_command(d)[:1] +
                            [hosting.server_command(d)[1]] + hosting.server_command(d)[2:],
                            capture_output=True, timeout=60)
    assert second.returncode == 3
    # the app can sign in with the first user
    from commerce.sync_client import SyncClient
    cli = SyncClient(LocalStore(d.parent / "c.db"), MemorySecretStore())
    cli.configure(st["url"], pin=st["fingerprint"])
    assert cli.login("owner", "owner-pass-1")["role"] == "admin"
    cli.store.close()
    # LAN is an explicit opt-in, autostart is opt-in (fake registry)
    assert hosting.set_lan(d, True)["lan"] is True
    assert hosting.set_lan(d, False)["lan"] is False
    assert hosting.set_autostart(d, True) and "serve" in fake_reg.value
    assert hosting.set_autostart(d, False) is False and fake_reg.value is None
    assert hosting.stop(d)
    assert not hosting.status(d)["running"]
    assert (d / "server.key").read_bytes() == key_before


def test_hosting_refuses_busy_port_and_unconfigured(tmp_path, fake_reg):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        port = s.getsockname()[1]
        d = tmp_path / "srv"
        hosting.setup(d, "owner", "owner-pass-1", port=port)
        with pytest.raises(hosting.HostingError) as e:
            hosting.start_background(d)
        assert e.value.key == "err_c_host_port_busy"
    with pytest.raises(hosting.HostingError):
        hosting.start_background(tmp_path / "empty")
    with pytest.raises(Exception):
        hosting.setup(tmp_path / "weak", "owner", "short")
    assert not hosting.is_configured(tmp_path / "weak")


def test_existing_setup_is_detected_and_reused(tmp_path, monkeypatch):
    existing = tmp_path / "ProgramData" / "CommerceServer"
    hosting.setup(existing, "owner", "owner-pass-1", port=free_port())
    monkeypatch.setenv("COMMERCE_SERVER_HOME", str(existing))
    app_root = tmp_path / "AccountManager"
    assert hosting.find_existing(app_root) == existing
    assert not (app_root / "server").exists()


# ------------------------------------------------------------------ 1.1.0 profile
def _sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _legacy_profile(tmp_path, server, unsent=True):
    """A Customer Manager 1.1.0 cache: synced data plus (optionally) unsent work."""
    root = tmp_path / "CustomerManager"
    sec = MemorySecretStore()
    from commerce.sync_client import SyncClient
    cli = SyncClient(LocalStore(root / "commerce.db"), sec)
    cli.configure(server["url"], pin=server["fp"])
    cli.login("manager", "manager-pass-1")
    cid = cli.store.create("customers", {"name": "Legacy synced"})
    cli.sync()
    op = None
    if unsent:
        cli.store.update("customers", cid, {"phone": "0811111111"})
        oid = cli.store.create("orders", {"customer_id": cid, "items": [
            {"product_name": "Legacy item", "quantity": "1", "unit_price_minor": 5000}]})
        op = [o["op_id"] for o in cli.store.pending_ops()]
    cli.store.close()
    return root / "commerce.db", sec, cid, op


def test_legacy_adopted_into_empty_app_cache(tmp_path, server):
    path, leg_sec, cid, ops = _legacy_profile(tmp_path, server)
    before = _sha(path)
    app = LocalStore(tmp_path / "app" / "commerce.db")
    app_sec = MemorySecretStore()
    info = legacy.auto(app, tmp_path / "bk", path, leg_sec, app_sec)
    assert info["action"] == "adopted" and info["result"]["token_copied"]
    assert [o["op_id"] for o in app.pending_ops()] == ops     # same operation ids
    assert _sha(path) == before                                # legacy file untouched
    assert len(list((tmp_path / "bk").glob("*.db"))) == 2      # verified backups
    from commerce.sync_client import SyncClient
    cli = SyncClient(app, app_sec)
    assert cli.signed_in
    res = cli.sync()
    assert res["applied"] == 2 and res["integrity_ok"]
    ds = server["svc"].dataset()
    assert ds.customers[cid]["phone"] == "0811111111" and len(ds.orders) == 1
    # an old 1.1.0 copy pushing the same operations later cannot duplicate them
    old = SyncClient(LocalStore(path), leg_sec)
    old.sync()
    assert len(server["svc"].dataset().orders) == 1
    assert legacy.inspect(app, path)["action"] == "adopted"   # never nags again


def test_legacy_with_unsent_work_blocks_and_guides(tmp_path, server):
    path, leg_sec, cid, ops = _legacy_profile(tmp_path, server)
    app_cli = make_client(tmp_path, server, "app", "sales", "sales-pass-1")
    app_cli.store.create("customers", {"name": "App own data"})
    info = legacy.auto(app_cli.store, tmp_path / "bk", path, leg_sec, MemorySecretStore())
    assert info["action"] == "needs_sync" and info["legacy"]["open_ops"] == 2
    assert not any(c["name"] == "Legacy synced" and c.get("phone") for c in
                   app_cli.store.all("customers"))            # nothing merged
    lc = legacy.legacy_client(path, leg_sec)
    lc.sync(True)
    assert lc.store.open_ops() == 0
    lc.store.close()
    assert legacy.inspect(app_cli.store, path)["action"] == "synced"
    app_cli.sync()
    assert app_cli.store.get("customers", cid)["phone"] == "0811111111"


def test_legacy_other_server_is_never_merged(tmp_path, server):
    path, leg_sec, *_ = _legacy_profile(tmp_path, server, unsent=False)
    app = LocalStore(tmp_path / "app.db")
    app.create("customers", {"name": "local"})
    info = legacy.auto(app, tmp_path / "bk", path, leg_sec, MemorySecretStore())
    assert info["action"] == "synced"
    assert [c["name"] for c in app.all("customers")] == ["local"]


# ------------------------------------------------------------------ one window
@pytest.fixture
def msgs(monkeypatch):
    log = {"info": [], "error": [], "confirm": [], "ask": []}
    monkeypatch.setattr(ui, "info", lambda p, t, title=None: log["info"].append(t))
    monkeypatch.setattr(ui, "error", lambda p, t, title=None: log["error"].append(t))
    monkeypatch.setattr(ui, "confirm", lambda p, t, title=None: log["confirm"].append(t) or True)
    return log


@pytest.fixture
def win(qtbot, ledger, msgs, fake_reg):
    from accountmanager.gui.main_window import MainWindow
    w = MainWindow(ledger, legacy_secrets=MemorySecretStore())
    w.poll.stop()
    w.housekeeping.stop()
    w.sync.set_interval(0)
    qtbot.addWidget(w)
    w.show()
    ctl, store = w.sync, w.store
    yield w
    qtbot.waitUntil(lambda: not ctl.running, timeout=30000)
    hosting.stop(hosting.own_dir(ledger.paths.root))
    qtbot.wait(100)
    store.close()


def test_one_window_shares_one_session(win):
    from accountmanager.gui.main_window import PAGES
    for key, _, _ in PAGES:
        win.go(key)
    for key in ("sales", "customers", "orders", "biz_dashboard", "sync"):
        assert win.pages[key].store is win.store
    assert win.pages["sales"].ctl is win.sync


def test_one_app_end_to_end_with_embedded_server(win, msgs, tmp_path, qtbot):
    host = win.go("server")
    host.refresh()
    assert host.setup_box.isVisible()
    host.admin.setText("owner")
    host.pw1.setText("owner-pass-1")
    host.pw2.setText("owner-pass-1")
    host.port.setValue(free_port())
    host.do_setup()                               # sets up, starts in background, connects
    assert msgs["error"] == [], msgs["error"]
    assert host.st["running"] and not host.st["lan"]
    assert win.client.signed_in and win.store.role == "admin"
    # customer in the Customers section
    dlg = cw.CustomerDialog(win.go("customers"), win.store)
    dlg.w["name"].setText("ร้านทดสอบ")
    dlg.save()
    cid = dlg.saved_id
    # calculate and save in the Sales section (offline-first, then sync)
    sales = win.go("sales")
    cw.fill_customers(sales.editor.customer, win.store, cid)
    sales.editor.set_cell(0, "product_name", "สินค้า A")
    sales.editor.set_cell(0, "quantity", "4")
    sales.editor.set_cell(0, "unit_price", "25")
    sales.editor.set_cell(0, "unit_cost", "10")
    oid = sales.save_order()
    win.sync.sync_now()
    assert win.store.get("orders", oid)["code"].startswith("SO")
    # a phone (library client) syncs the same server and records a payment
    from commerce.sync_client import SyncClient
    phone = SyncClient(LocalStore(tmp_path / "phone.db"), MemorySecretStore())
    phone.configure(host.st["url"], pin=host.st["fingerprint"])
    phone.login("owner", "owner-pass-1")
    phone.sync()
    phone.store.create("payments", {"order_id": oid, "amount_minor": 10000,
                                    "currency": "THB", "method": "cash"})
    phone.sync()
    phone.store.close()
    win.sync.sync_now()
    ds = win.store.dataset()
    assert ds.order_state(ds.orders[oid])["payment_status"] == "paid"
    assert analytics.customer_stats(ds, cid)["spent"] == {"THB": 10000}
    dash = win.go("biz_dashboard")
    dash.period.setCurrentIndex(dash.period.findData("all"))
    dash.refresh()
    assert dash.data["revenue"] == 10000 and dash.data["profit"] == 6000
    rep = win.go("biz_reports")
    rep.refresh()
    assert rep.table.rowCount() == 1
    rep.write(str(tmp_path / "sales.pdf"), "pdf")
    from commerce.receipt import receipt_html
    cw.html_to_pdf(receipt_html(ds, oid), str(tmp_path / "receipt.pdf"))
    assert (tmp_path / "receipt.pdf").read_bytes()[:4] == b"%PDF"
    # ledger untouched and still working
    assert win.ledger.verify_audit()["ok"]
    host.stop()
    assert not hosting.status(hosting.own_dir(win.ledger.paths.root))["running"]


def test_launcher_cli_subcommand(tmp_path):
    out = subprocess.run([sys.executable, "run_gui.py", "cli", "--data-dir", str(tmp_path),
                          "--lang", "en", "info"], capture_output=True, text=True,
                         encoding="utf-8", timeout=120,
                         cwd=str(__import__("pathlib").Path(__file__).parent.parent))
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout)["result"]["version"] == "1.2.0"
