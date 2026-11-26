"""Build AccountManager.exe (GUI) and AccountManagerCLI.exe (console) with
PyInstaller, then optionally run packaged smoke tests.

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


def build() -> tuple[Path, Path]:
    work = ROOT / "build"
    work.mkdir(exist_ok=True)
    icon = ROOT / "assets" / "icon.ico"
    if not icon.exists():
        subprocess.run([sys.executable, str(ROOT / "tools" / "make_icon.py")], check=True)
    common = ["--onefile", "--icon", str(icon), "--workpath", str(work / "pyi"),
              "--specpath", str(work), "--distpath", str(ROOT / "dist"),
              "--add-data", f"{icon}{os.pathsep}assets"]
    vg = version_file(work / "version_gui.txt", "AccountManager", "AccountManager.exe",
                      f"{APP_DISPLAY_NAME}")
    pyinstaller(common + ["--windowed", "--name", "AccountManager", "--version-file", str(vg),
                          "--collect-submodules", "keyring.backends",
                          "--copy-metadata", "keyring"] +
                [x for e in QT_EXCLUDES for x in ("--exclude-module", e)] +
                [str(ROOT / "run_gui.py")])
    vc = version_file(work / "version_cli.txt", "AccountManagerCLI", "AccountManagerCLI.exe",
                      f"{APP_DISPLAY_NAME} command line")
    pyinstaller(common + ["--console", "--name", "AccountManagerCLI", "--version-file", str(vc),
                          "--collect-submodules", "keyring.backends",
                          "--copy-metadata", "keyring", "--exclude-module", "PySide6",
                          "--exclude-module", "shiboken6"] +
                [x for e in QT_EXCLUDES for x in ("--exclude-module", e)] +
                [str(ROOT / "run_cli.py")])
    return ROOT / "dist" / "AccountManager.exe", ROOT / "dist" / "AccountManagerCLI.exe"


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
    if args.smoke_only:
        gui, cli = ROOT / "dist" / "AccountManager.exe", ROOT / "dist" / "AccountManagerCLI.exe"
    else:
        gui, cli = build()
    if args.smoke or args.smoke_only:
        smoke(gui, cli)


if __name__ == "__main__":
    main()
