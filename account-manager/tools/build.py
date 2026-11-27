"""Build AccountManager.exe (Calculate App GUI), AccountManagerCLI.exe,
CustomerManager.exe and CommerceServer.exe with PyInstaller, then optionally
run packaged smoke tests (including a packaged-server sync round trip).

    python tools/build.py            # build both executables into dist/
    python tools/build.py --smoke    # build and smoke-test the executables
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from accountmanager.version import APP_DISPLAY_NAME, COMPANY, __version__  # noqa: E402

QT_EXCLUDES = ["PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets",
               "PySide6.QtWebEngineQuick", "PySide6.QtWebChannel", "PySide6.QtQuick",
               "PySide6.QtQml", "PySide6.Qt3DCore", "PySide6.QtMultimedia",
               "PySide6.QtPdf", "PySide6.QtPdfWidgets", "PySide6.QtBluetooth",
               "PySide6.QtPositioning", "PySide6.QtLocation", "PySide6.QtSql",
               "PySide6.QtTest", "PySide6.QtDesigner", "PySide6.QtNetwork",
               "tkinter", "unittest", "pytest"]


def version_file(path: Path, internal: str, original: str, description: str) -> Path:
    parts = [int(p) for p in __version__.split(".")] + [0] * (4 - len(__version__.split(".")))
    tup = tuple(parts[:4])
    path.write_text(f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers={tup}, prodvers={tup}, mask=0x3f, flags=0x0, OS=0x40004,
                    fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', '{COMPANY}'),
      StringStruct('FileDescription', '{description}'),
      StringStruct('FileVersion', '{__version__}'),
      StringStruct('InternalName', '{internal}'),
      StringStruct('LegalCopyright', 'Copyright (c) {COMPANY}'),
      StringStruct('OriginalFilename', '{original}'),
      StringStruct('ProductName', '{APP_DISPLAY_NAME}'),
      StringStruct('ProductVersion', '{__version__}')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
""", encoding="utf-8")
    return path


def pyinstaller(args: list[str]) -> None:
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean"] + args
    print(">", " ".join(cmd), flush=True)
    subprocess.run(cmd, cwd=ROOT, check=True)


def build() -> dict[str, Path]:
    work = ROOT / "build"
    work.mkdir(exist_ok=True)
    icon = ROOT / "assets" / "icon.ico"
    if not icon.exists():
        subprocess.run([sys.executable, str(ROOT / "tools" / "make_icon.py")], check=True)
    common = ["--onefile", "--icon", str(icon), "--workpath", str(work / "pyi"),
              "--specpath", str(work), "--distpath", str(ROOT / "dist"),
              "--add-data", f"{icon}{os.pathsep}assets"]
    excl = [x for e in QT_EXCLUDES for x in ("--exclude-module", e)]
    only = os.environ.get("AM_BUILD_ONLY", "").split(",") if os.environ.get("AM_BUILD_ONLY") \
        else ["gui", "cli", "cm", "server"]
    if "gui" in only:
        vg = version_file(work / "version_gui.txt", "AccountManager", "AccountManager.exe",
                          f"{APP_DISPLAY_NAME}")
        pyinstaller(common + ["--windowed", "--name", "AccountManager", "--version-file",
                              str(vg), "--collect-submodules", "keyring.backends",
                              "--copy-metadata", "keyring"] + excl + [str(ROOT / "run_gui.py")])
    if "cli" in only:
        vc = version_file(work / "version_cli.txt", "AccountManagerCLI",
                          "AccountManagerCLI.exe", f"{APP_DISPLAY_NAME} command line")
        pyinstaller(common + ["--console", "--name", "AccountManagerCLI", "--version-file",
                              str(vc), "--collect-submodules", "keyring.backends",
                              "--copy-metadata", "keyring", "--exclude-module", "PySide6",
                              "--exclude-module", "shiboken6"] + excl +
                    [str(ROOT / "run_cli.py")])
    if "cm" in only:
        vm = version_file(work / "version_cm.txt", "CustomerManager", "CustomerManager.exe",
                          "Customer Manager")
        pyinstaller(common + ["--windowed", "--name", "CustomerManager", "--version-file",
                              str(vm), "--collect-submodules", "keyring.backends",
                              "--copy-metadata", "keyring"] + excl +
                    [str(ROOT / "run_customer_manager.py")])
    if "server" in only:
        vs = version_file(work / "version_srv.txt", "CommerceServer", "CommerceServer.exe",
                          "Customer and order sync server")
        mig = ROOT / "commerce_server" / "migrations"
        pyinstaller(common + ["--console", "--name", "CommerceServer", "--version-file", str(vs),
                              "--add-data", f"{mig}{os.pathsep}commerce_server/migrations",
                              "--collect-submodules", "psycopg",
                              "--collect-all", "psycopg_binary",
                              "--exclude-module", "PySide6", "--exclude-module", "shiboken6",
                              "--exclude-module", "openpyxl"] + excl +
                    [str(ROOT / "run_server.py")])
    d = ROOT / "dist"
    return {"gui": d / "AccountManager.exe", "cli": d / "AccountManagerCLI.exe",
            "cm": d / "CustomerManager.exe", "server": d / "CommerceServer.exe"}


def smoke_commerce(cm: Path, server: Path) -> dict:
    """Launch CustomerManager.exe, and run a real sync round trip through the
    packaged CommerceServer.exe (disposable data folders, synthetic data)."""
    import secrets as _secrets
    import socket
    import time
    data = Path(tempfile.mkdtemp(prefix="cm-smoke-"))
    res_file = data / "cm.json"
    env = dict(os.environ, CUSTOMERMANAGER_HOME=str(data / "cm"))
    p = subprocess.run([str(cm), "--data-dir", str(data / "cm"), "--smoke-test", str(res_file)],
                       env=env, timeout=240)
    cm_res = json.loads(res_file.read_text(encoding="utf-8"))
    assert p.returncode == 0 and cm_res["ok"] and cm_res["frozen"], cm_res
    sdir = data / "server"
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    pw = _secrets.token_urlsafe(16)
    senv = dict(os.environ, COMMERCE_ADMIN_PASSWORD=pw, COMMERCE_PBKDF2_ITERATIONS="1000")
    out = subprocess.run([str(server), "--data-dir", str(sdir), "init", "--host", "127.0.0.1",
                          "--port", str(port)], env=senv, capture_output=True, text=True,
                         encoding="utf-8", timeout=120)
    assert out.returncode == 0, out.stdout + out.stderr
    info = json.loads(out.stdout[out.stdout.index("{"):])
    proc = subprocess.Popen([str(server), "--data-dir", str(sdir), "serve", "--bind",
                             "127.0.0.1"], env=senv, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    try:
        from accountmanager.secrets_store import MemorySecretStore
        from commerce.local_store import LocalStore
        from commerce.sync_client import SyncClient, SyncError
        url = f"https://127.0.0.1:{port}"
        a = SyncClient(LocalStore(data / "a.db"), MemorySecretStore())
        a.configure(url, pin=info["sha256_fingerprint"])
        for _ in range(60):
            try:
                a.health()
                break
            except SyncError:
                time.sleep(0.5)
        a.login("admin", pw)
        cid = a.store.create("customers", {"name": "Smoke customer"})
        oid = a.store.create("orders", {"customer_id": cid, "items": [
            {"product_name": "Smoke item", "quantity": "2", "unit_price_minor": 1250}]})
        a.store.create("payments", {"order_id": oid, "amount_minor": 2500, "currency": "THB"})
        r1 = a.sync()
        b = SyncClient(LocalStore(data / "b.db"), MemorySecretStore())
        b.configure(url, pin=info["sha256_fingerprint"])
        b.login("admin", pw)
        r2 = b.sync()
        ds = b.store.dataset()
        assert ds.order_state(ds.orders[oid])["payment_status"] == "paid", r2
        assert r1["applied"] == 3 and r2["integrity_ok"], (r1, r2)
        bk = a.call("POST", "/admin/backups", {})
        a.store.close()
        b.store.close()
    finally:
        proc.terminate()
        proc.wait(30)
    st = subprocess.run([str(server), "--data-dir", str(sdir), "status"], capture_output=True,
                        text=True, encoding="utf-8", timeout=120)
    status = json.loads(st.stdout)
    assert status["audit"]["ok"], status
    shutil.rmtree(data, ignore_errors=True)
    return {"customer_manager": cm_res, "server_round_trip": "ok", "server_backup": bk["file"],
            "server_status": {k: status[k] for k in ("database", "schema_version")},
            "cm_size_mb": round(cm.stat().st_size / 1e6, 1),
            "server_size_mb": round(server.stat().st_size / 1e6, 1)}


def smoke(gui: Path, cli: Path) -> dict:
    """Launch the packaged executables against a throw-away data folder."""
    data = Path(tempfile.mkdtemp(prefix="am-smoke-"))
    result_file = data / "smoke.json"
    env = dict(os.environ, ACCOUNTMANAGER_HOME=str(data))
    p = subprocess.run([str(gui), "--data-dir", str(data), "--smoke-test", str(result_file)],
                       env=env, timeout=240)
    gui_res = json.loads(result_file.read_text(encoding="utf-8"))
    assert p.returncode == 0 and gui_res["ok"] and gui_res["frozen"], gui_res
    out = subprocess.run([str(cli), "--data-dir", str(data), "--lang", "en", "info"],
                         capture_output=True, text=True, encoding="utf-8", timeout=120)
    info = json.loads(out.stdout)
    assert out.returncode == 0 and info["result"]["version"] == __version__, out.stdout
    # automation path inside the packaged CLI: token-less writes need the owner, so use
    # a token created through the library on the same data folder
    from accountmanager.ledger import Ledger
    from accountmanager.paths import get_paths
    led = Ledger(get_paths(data))
    led.create("accounts", {"name": "Smoke", "type": "cash", "currency": "THB"})
    tok = led.create_token("smoke", ["accounts:read", "transactions:read",
                                     "transactions:write", "reports:read"])["token"]
    led.close()
    rec = subprocess.run([str(cli), "--data-dir", str(data), "--token", tok, "record",
                          "--set", "kind=income", "--set", "date=2026-01-01",
                          "--set", "account=Smoke", "--set", "amount=12.34",
                          "--set", "external_id=smoke-1"],
                         capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert rec.returncode == 0, rec.stdout + rec.stderr
    summ = subprocess.run([str(cli), "--data-dir", str(data), "--token", tok, "summary"],
                          capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert json.loads(summ.stdout)["result"]["currencies"]["THB"]["income"] == "12.34"
    dele = subprocess.run([str(cli), "--data-dir", str(data), "--token", tok, "delete",
                           "transactions", "1"], capture_output=True, text=True,
                          encoding="utf-8", timeout=120)
    assert dele.returncode == 3, dele.stdout   # human approval required
    # data persists across a second GUI launch
    result2 = data / "smoke2.json"
    p2 = subprocess.run([str(gui), "--data-dir", str(data), "--smoke-test", str(result2)],
                        env=env, timeout=240)
    assert p2.returncode == 0 and json.loads(result2.read_text(encoding="utf-8"))["ok"]
    summary = {"gui": gui_res, "cli_version": info["result"]["version"],
               "gui_size_mb": round(gui.stat().st_size / 1e6, 1),
               "cli_size_mb": round(cli.stat().st_size / 1e6, 1)}
    shutil.rmtree(data, ignore_errors=True)
    print(json.dumps(summary, indent=2))
    return summary


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--smoke", action="store_true")
    ap.add_argument("--smoke-only", action="store_true")
    args = ap.parse_args()
    d = ROOT / "dist"
    if args.smoke_only:
        exes = {"gui": d / "AccountManager.exe", "cli": d / "AccountManagerCLI.exe",
                "cm": d / "CustomerManager.exe", "server": d / "CommerceServer.exe"}
    else:
        exes = build()
    if args.smoke or args.smoke_only:
        smoke(exes["gui"], exes["cli"])
        print(json.dumps(smoke_commerce(exes["cm"], exes["server"]), indent=2))


if __name__ == "__main__":
    main()
