"""Command line for the sync server (CommerceServer.exe).

    CommerceServer init  [--data-dir D] [--db URL] [--host H ...] [--admin NAME]
    CommerceServer serve [--data-dir D] [--bind 0.0.0.0] [--port 8443]
    CommerceServer user-add NAME --role sales|manager|viewer|admin
    CommerceServer user-passwd NAME
    CommerceServer backup | restore FILE --yes | fingerprint | migrate | status

Passwords are read from the console (or COMMERCE_ADMIN_PASSWORD /
COMMERCE_USER_PASSWORD for unattended setup) and never printed. The database
password for PostgreSQL comes from COMMERCE_DB_PASSWORD, never from the
config file.
"""

from __future__ import annotations

import argparse
import getpass
import json
import logging
import os
import sys
import threading
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

DEFAULT_PORT = 8443


def default_dir() -> Path:
    env = os.environ.get("COMMERCE_SERVER_HOME")
    if env:
        return Path(env)
    base = os.environ.get("PROGRAMDATA") or os.environ.get("LOCALAPPDATA") or str(Path.home())
    return Path(base) / "CommerceServer"


def load_config(d: Path) -> dict:
    p = d / "config.json"
    cfg = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    cfg.setdefault("db", f"sqlite:///{(d / 'commerce.db').as_posix()}")
    if os.environ.get("COMMERCE_DB_URL"):
        cfg["db"] = os.environ["COMMERCE_DB_URL"]
    cfg.setdefault("port", DEFAULT_PORT)
    cfg.setdefault("bind", "0.0.0.0")
    cfg.setdefault("backup_hours", 24)
    return cfg


def _password(env: str, prompt: str) -> str:
    pw = os.environ.get(env)
    if pw:
        return pw
    a = getpass.getpass(prompt)
    b = getpass.getpass("Repeat / ยืนยันรหัสผ่าน: ")
    if a != b:
        sys.exit("Passwords differ / รหัสผ่านไม่ตรงกัน")
    return a


def service_for(d: Path, cfg: dict):
    from .service import Service
    return Service(cfg["db"], backup_dir=d / "backups")


def cmd_init(a, d: Path) -> int:
    from .tls import generate
    d.mkdir(parents=True, exist_ok=True)
    cfg = load_config(d)
    if a.db:
        cfg["db"] = a.db
    if "password=" in cfg["db"] or (":" in cfg["db"].split("@")[0].split("//")[-1]
                                    and "@" in cfg["db"]):
        sys.exit("Put the database password in COMMERCE_DB_PASSWORD, not in the URL.")
    cfg["port"] = a.port or cfg["port"]
    (d / "config.json").write_text(json.dumps({k: cfg[k] for k in
                                               ("db", "port", "bind", "backup_hours")},
                                              indent=1), encoding="utf-8")
    cert, key = d / "server.crt", d / "server.key"
    if not cert.exists() or a.new_cert:
        fp = generate(cert, key, a.host or [])
    else:
        from .tls import cert_fingerprint
        fp = cert_fingerprint(cert)
    svc = service_for(d, cfg)
    if svc.user_count() == 0:
        pw = _password("COMMERCE_ADMIN_PASSWORD", f"Password for admin '{a.admin}': ")
        svc.create_user(a.admin, pw, "admin")
        print(f"admin user created: {a.admin}")
    print(json.dumps({"data_dir": str(d), "database": svc.db.kind, "port": cfg["port"],
                      "certificate": str(cert), "sha256_fingerprint": fp}, indent=1))
    return 0


def cmd_serve(a, d: Path) -> int:
    from .api import make_server
    from .hosting import ServeLock, write_run_info
    from .tls import cert_fingerprint
    cfg = load_config(d)
    lock = ServeLock(d)
    if not lock.acquire():
        print("Another server already runs for this data folder.", file=sys.stderr)
        return 3
    (d / "logs").mkdir(parents=True, exist_ok=True)
    h = RotatingFileHandler(d / "logs" / "server.log", maxBytes=2_000_000, backupCount=5,
                            encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    lg = logging.getLogger("commerce_server")
    lg.setLevel(logging.INFO)
    lg.addHandler(h)
    if sys.stderr is not None:
        lg.addHandler(logging.StreamHandler())
    svc = service_for(d, cfg)
    if svc.user_count() == 0:
        sys.exit("No users yet: run 'CommerceServer init' first.")
    port = a.port or cfg["port"]
    srv = make_server(svc, a.bind or cfg["bind"], port, str(d / "server.crt"),
                      str(d / "server.key"))
    write_run_info(d, port, a.bind or cfg["bind"])
    lg.info("listening on https://%s:%s  database=%s  certificate sha256=%s",
            a.bind or cfg["bind"], port, svc.db.kind, cert_fingerprint(d / "server.crt"))
    stop = threading.Event()

    def backups():
        hours = float(cfg.get("backup_hours") or 0)
        while hours > 0 and not stop.wait(60):
            try:
                last = svc.backup_dir
                files = sorted(last.glob("commerce-*-auto.json")) if last.exists() else []
                age = time.time() - files[-1].stat().st_mtime if files else 1e12
                if age >= hours * 3600:
                    man = svc.create_backup(None, "auto")
                    lg.info("automatic backup %s", man["file"])
            except Exception:  # noqa: BLE001
                lg.exception("automatic backup failed")
            finally:
                svc.db.close()
    threading.Thread(target=backups, daemon=True).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        srv.server_close()
        lock.release()
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="CommerceServer")
    ap.add_argument("--data-dir")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("init")
    p.add_argument("--db")
    p.add_argument("--host", action="append", help="host name or IP clients use (repeatable)")
    p.add_argument("--admin", default="admin")
    p.add_argument("--port", type=int)
    p.add_argument("--new-cert", action="store_true")
    p = sub.add_parser("serve")
    p.add_argument("--bind")
    p.add_argument("--port", type=int)
    p = sub.add_parser("user-add")
    p.add_argument("username")
    p.add_argument("--role", required=True, choices=["admin", "manager", "sales", "viewer"])
    p = sub.add_parser("user-passwd")
    p.add_argument("username")
    sub.add_parser("backup")
    p = sub.add_parser("restore")
    p.add_argument("file")
    p.add_argument("--yes", action="store_true")
    sub.add_parser("fingerprint")
    sub.add_parser("migrate")
    sub.add_parser("status")
    a = ap.parse_args(argv)
    d = Path(a.data_dir) if a.data_dir else default_dir()
    if a.cmd == "init":
        return cmd_init(a, d)
    if a.cmd == "serve":
        return cmd_serve(a, d)
    cfg = load_config(d)
    if a.cmd == "fingerprint":
        from .tls import cert_fingerprint
        print(cert_fingerprint(d / "server.crt"))
        return 0
    svc = service_for(d, cfg)
    from .service import User
    if a.cmd == "migrate":
        print(json.dumps({"schema_version": svc.db.schema_version()}))
    elif a.cmd == "status":
        print(json.dumps(dict(svc.health(), users=svc.user_count(),
                              audit=svc.verify_audit()), indent=1))
    elif a.cmd == "user-add":
        pw = _password("COMMERCE_USER_PASSWORD", f"Password for '{a.username}': ")
        print(json.dumps(svc.create_user(a.username, pw, a.role), indent=1))
    elif a.cmd == "user-passwd":
        u = svc.db.one("SELECT * FROM users WHERE username=?", (a.username.lower(),))
        if u is None:
            sys.exit("unknown user")
        pw = _password("COMMERCE_USER_PASSWORD", f"New password for '{a.username}': ")
        console = User({"id": "console", "username": "console", "role": "admin", "active": 1})
        svc.update_user(console, u["id"], password=pw)
        print("password changed")
    elif a.cmd == "backup":
        print(json.dumps(svc.create_backup(None, "manual"), indent=1))
    elif a.cmd == "restore":
        if not a.yes:
            sys.exit("Restoring replaces all customer/order data: add --yes to confirm.")
        console = User({"id": "console", "username": "console", "role": "admin", "active": 1})
        f = Path(a.file)
        man = f.with_suffix(".manifest")
        sha = json.loads(man.read_text(encoding="utf-8"))["sha256"] if man.exists() else None
        print(json.dumps(svc.restore(console, blob=f.read_bytes(), sha256=sha), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
