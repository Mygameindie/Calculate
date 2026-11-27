"""Synthetic Windows upgrade check 1.1.0 -> 1.2.0 (no real data).

Phase A runs the 1.1.0 source (released tag) to create two user profiles,
talking to the released 1.1.0 CommerceServer.exe:
  U1: Calculate App ledger + its commerce cache with unsent work, and a
      Customer Manager cache with unsent work (-> must be blocked, guided)
  U2: Calculate App ledger only, and a Customer Manager cache with unsent
      work (-> must be adopted with the same operation ids and token)
Phase B starts the packaged 1.2.0 AccountManager.exe on both profiles.
Phase C checks everything with the 1.2.0 code and syncs. Keyring entries
created for the synthetic profiles are removed at the end.

usage: python upgrade_check.py <workdir> <old_src> <new_src> <new_exe> <old_server_exe>
"""

import hashlib
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

PW = {"admin": "Upg-admin-12345", "manager": "Upg-manager-12345", "sales": "Upg-sales-12345"}


def sh(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def env_for(work, u):
    return dict(os.environ, ACCOUNTMANAGER_HOME=str(work / u / "AccountManager"),
                CUSTOMERMANAGER_HOME=str(work / u / "CustomerManager"),
                COMMERCE_SERVER_HOME=str(work / "no-server-home"),
                PYTHONIOENCODING="utf-8")


# ------------------------------------------------------------------ phase A (1.1.0 code)
def phase_a(work, url, fp, u):
    work = Path(work)
    from accountmanager import backup
    from accountmanager.ledger import Ledger
    from accountmanager.paths import get_paths
    from accountmanager.secrets_store import SecretStore
    from commerce.local_store import LocalStore
    from commerce.sync_client import SyncClient
    import commerce
    out = {"version": commerce.__version__}
    led = Ledger(get_paths(work / u / "AccountManager"))
    aid = led.create("accounts", {"name": "Cash", "type": "cash", "currency": "THB"})
    led.record_transaction({"kind": "income", "date": "2026-11-01", "account_id": aid,
                            "amount": "123.45", "description": "synthetic"})
    b = backup.create_backup(led, "manual")
    out["ledger_backup"] = b["file"]
    out["ledger_tx"] = len(led.list("transactions"))
    out["instance"] = led.instance_id
    if u == "U1":
        am = SyncClient(LocalStore(led.paths.root / "commerce.db"), led.secrets)
        am.configure(url, pin=fp)
        am.login("sales", PW["sales"])
        cid = am.store.create("customers", {"name": "AM synced customer"})
        am.sync()
        am.store.create("orders", {"customer_id": cid, "items": [
            {"product_name": "AM offline item", "quantity": "1", "unit_price_minor": 2000}]})
        out["am_ops"] = [o["op_id"] for o in am.store.pending_ops()]
        out["am_secret_service"] = led.secrets.service
        am.store.close()
    led.close()
    cm = SyncClient(LocalStore(work / u / "CustomerManager" / "commerce.db"),
                    SecretStore("CustomerManager"))
    cm.configure(url, pin=fp)
    cm.login("manager", PW["manager"])
    cid2 = cm.store.create("customers", {"name": f"CM customer {u}"})
    cm.sync()
    cm.store.update("customers", cid2, {"phone": "0800000000"})
    cm.store.create("orders", {"customer_id": cid2, "items": [
        {"product_name": f"CM offline item {u}", "quantity": "2", "unit_price_minor": 1500}]})
    out["cm_ops"] = [o["op_id"] for o in cm.store.pending_ops()]
    out["cm_customer"] = cid2
    cm.store.close()
    out["cm_sha"] = sh(work / u / "CustomerManager" / "commerce.db")
    return out


# ------------------------------------------------------------------ phase C (1.2.0 code)
def phase_c(work, url, fp, u, a):
    work = Path(work)
    from accountmanager import backup
    from accountmanager.ledger import Ledger
    from accountmanager.paths import get_paths
    from accountmanager.secrets_store import SecretStore
    from commerce import legacy
    from commerce.local_store import LocalStore
    from commerce.sync_client import SyncClient
    import commerce
    r = {"version": commerce.__version__}
    led = Ledger(get_paths(work / u / "AccountManager"))
    r["ledger_tx_same"] = len(led.list("transactions")) == a["ledger_tx"]
    r["ledger_audit_ok"] = led.verify_audit()["ok"]
    r["ledger_instance_same"] = led.instance_id == a["instance"]
    names = [x["file"] for x in backup.list_backups(led)]
    r["ledger_backup_kept"] = a["ledger_backup"] in names
    r["ledger_backup_verifies"] = backup.verify_backup(
        Path(led.paths.backups) / a["ledger_backup"])["ok"]
    store = LocalStore(led.paths.root / "commerce.db")
    cli = SyncClient(store, led.secrets)
    ops_now = [o["op_id"] for o in store.pending_ops()]
    r["app_ops_before_sync"] = ops_now
    expected = a["am_ops"] if u == "U1" else a["cm_ops"]
    r["unsent_ops_preserved"] = ops_now == expected
    r["token_available"] = cli.signed_in
    r["legacy_action"] = legacy.inspect(store, work / u / "CustomerManager" /
                                        "commerce.db")["action"]
    r["legacy_file_unchanged"] = sh(work / u / "CustomerManager" / "commerce.db") == a["cm_sha"]
    s = cli.sync(True)
    r["app_sync"] = {k: s[k] for k in ("applied", "conflicts", "rejected", "integrity_ok")}
    if u == "U1":
        lc = legacy.legacy_client(work / u / "CustomerManager" / "commerce.db",
                                  SecretStore("CustomerManager"))
        r["legacy_signed_in"] = lc.signed_in
        ls = lc.sync(True)
        r["legacy_sync"] = {k: ls[k] for k in ("applied", "conflicts", "rejected")}
        lc.store.close()
        r["legacy_action_after"] = legacy.inspect(store, work / u / "CustomerManager" /
                                                  "commerce.db")["action"]
        cli.sync(True)
    ds = store.dataset()
    r["app_sees_cm_phone"] = ds.customers[a["cm_customer"]].get("phone") == "0800000000"
    r["open_ops_after"] = store.open_ops()
    store.close()
    led.close()
    return r


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def run_phase(src, fn, *args):
    code = (f"import sys, json; sys.path.insert(0, {str(Path(__file__).parent)!r}); "
            f"sys.path.insert(0, {str(src)!r}); import upgrade_check as u; "
            f"print('RESULT=' + json.dumps(u.{fn}(*json.loads(sys.argv[1]))))")
    args_j = json.dumps([str(a) if isinstance(a, Path) else a for a in args])
    p = subprocess.run([sys.executable, "-c", code.replace("u.phase_a(*", "u.phase_a(*")
                        , args_j], capture_output=True, text=True, encoding="utf-8",
                       cwd=str(src), env=dict(os.environ, PYTHONIOENCODING="utf-8"))
    line = [ln for ln in p.stdout.splitlines() if ln.startswith("RESULT=")]
    if p.returncode or not line:
        raise SystemExit(f"{fn} failed:\n{p.stdout}\n{p.stderr}")
    return json.loads(line[0][7:])


def main():
    work, old_src, new_src, new_exe, old_server = map(Path, sys.argv[1:6])
    work.mkdir(parents=True, exist_ok=True)
    sdir = work / "server"
    port = free_port()
    senv = dict(os.environ, COMMERCE_ADMIN_PASSWORD=PW["admin"],
                COMMERCE_PBKDF2_ITERATIONS="1000")
    out = subprocess.run([str(old_server), "--data-dir", str(sdir), "init", "--host",
                          "127.0.0.1", "--port", str(port)], env=senv, capture_output=True,
                         text=True, encoding="utf-8")
    fp = json.loads(out.stdout[out.stdout.index("{"):])["sha256_fingerprint"]
    for role in ("manager", "sales"):
        subprocess.run([str(old_server), "--data-dir", str(sdir), "user-add", role, "--role",
                        role], env=dict(senv, COMMERCE_USER_PASSWORD=PW[role]), check=True,
                       capture_output=True)
    srv = subprocess.Popen([str(old_server), "--data-dir", str(sdir), "serve", "--bind",
                            "127.0.0.1"], env=senv, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
    url = f"https://127.0.0.1:{port}"
    report = {"server": "released 1.1.0 CommerceServer.exe", "url": url}
    services = set()
    try:
        time.sleep(3)
        A = {}
        for u in ("U1", "U2"):
            os.environ.update(env_for(work, u))
            A[u] = run_phase(old_src, "phase_a", work, url, fp, u)
            services.add(f"AccountManager:{A[u]['instance']}")
        report["phase_a"] = A
        # server goes offline: the upgraded app must keep the unsent work
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(srv.pid)], capture_output=True)
        srv.wait(30)
        # phase B: packaged 1.2.0 app starts on both profiles
        B = {}
        for u in ("U1", "U2"):
            res = work / f"smoke-{u}.json"
            p = subprocess.run([str(new_exe), "--smoke-test", str(res)], env=env_for(work, u),
                               timeout=300)
            j = json.loads(res.read_text(encoding="utf-8"))
            B[u] = {"exit": p.returncode, "ok": j["ok"], "version": j["version"],
                    "commerce": j.get("commerce"), "audit_ok": j["audit_ok"]}
        report["phase_b_packaged_1_2_0_offline"] = B
        srv = subprocess.Popen([str(old_server), "--data-dir", str(sdir), "serve", "--bind",
                                "127.0.0.1"], env=senv, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
        time.sleep(3)
        C = {}
        for u in ("U1", "U2"):
            os.environ.update(env_for(work, u))
            C[u] = run_phase(new_src, "phase_c", work, url, fp, u, A[u])
        report["phase_c"] = C
        # server: every unsent operation applied exactly once
        from_srv = subprocess.run([sys.executable, "-c",
                                   "import sys,json;sys.path.insert(0,sys.argv[2]);"
                                   "from commerce_server.service import Service;"
                                   "s=Service(sys.argv[1]);ds=s.dataset();"
                                   "print(json.dumps({'orders':sorted(i['product_name'] for o in ds.orders.values() for i in o['items']),"
                                   "'audit':s.verify_audit()['ok']}))",
                                   f"sqlite:///{(sdir / 'commerce.db').as_posix()}", str(new_src)],
                                  capture_output=True, text=True, encoding="utf-8")
        report["server_after"] = json.loads(from_srv.stdout)
    finally:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(srv.pid)], capture_output=True)
        srv.wait(30)
        report["keyring_cleanup"] = cleanup_tokens(services, url)
    print(json.dumps(report, indent=1, ensure_ascii=False))


def cleanup_tokens(services, url):
    """Delete synthetic tokens: scan device ids from the synthetic caches."""
    import sqlite3
    import keyring
    removed = 0
    work = Path(sys.argv[1])
    dbs = list(work.rglob("commerce.db"))
    devices = set()
    for db in dbs:
        try:
            c = sqlite3.connect(str(db))
            r = c.execute("SELECT value FROM meta WHERE key='device_id'").fetchone()
            c.close()
            if r:
                devices.add(r[0])
        except sqlite3.Error:
            pass
    for svc in services | {"AccountManager:CustomerManager"}:
        for dev in devices:
            try:
                keyring.delete_password(svc, f"commerce-token:{url}:{dev}")
                removed += 1
            except Exception:  # noqa: BLE001
                pass
    return removed


if __name__ == "__main__":
    main()
