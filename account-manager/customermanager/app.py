"""CustomerManager.exe entry point."""

from __future__ import annotations

import argparse
import json
import logging
import sys
import traceback
from logging.handlers import RotatingFileHandler
from pathlib import Path

from . import APP_DISPLAY_NAME, APP_NAME


def resource_path(name: str) -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return base / "assets" / name


def build(root=None, secrets=None):
    """Settings, local cache and sync client (shared by the GUI and tests)."""
    from accountmanager.secrets_store import SecretStore
    from commerce.local_store import LocalStore
    from commerce.sync_client import SyncClient

    from .settings import Settings, default_root
    settings = Settings(Path(root) if root else default_root())
    store = LocalStore(settings.database)
    client = SyncClient(store, secrets or SecretStore("CustomerManager"))
    return settings, store, client


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog=APP_NAME)
    ap.add_argument("--data-dir")
    ap.add_argument("--smoke-test", metavar="RESULT_JSON")
    ap.add_argument("--screenshot-dir")
    args, qt_args = ap.parse_known_args(argv)

    from PySide6.QtCore import QTimer
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication, QMessageBox

    app = QApplication.instance() or QApplication([sys.argv[0]] + qt_args)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName("Mygameindie")
    icon = QIcon(str(resource_path("icon.ico")))
    app.setWindowIcon(icon)
    try:
        settings, store, client = build(args.data_dir)
    except Exception as exc:  # noqa: BLE001
        QMessageBox.critical(None, APP_DISPLAY_NAME, f"{type(exc).__name__}: {exc}")
        return 2
    h = RotatingFileHandler(settings.logs / "app.log", maxBytes=1_000_000, backupCount=3,
                            encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    for name in ("customermanager", "commerce"):
        lg = logging.getLogger(name)
        lg.setLevel(logging.INFO)
        lg.addHandler(h)
    log = logging.getLogger("customermanager")

    def excepthook(et, ev, tb):
        log.error("unhandled: %s", "".join(traceback.format_exception(et, ev, tb)))
    sys.excepthook = excepthook

    from .window import MainWindow
    win = MainWindow(settings, store, client, icon)
    win.show()
    if args.smoke_test:
        def smoke():
            res = {"ok": False, "pages": [], "frozen": bool(getattr(sys, "frozen", False))}
            try:
                from .window import PAGES
                for key, _, _ in PAGES:
                    win.go(key)
                    app.processEvents()
                    if args.screenshot_dir:
                        Path(args.screenshot_dir).mkdir(parents=True, exist_ok=True)
                        win.grab().save(str(Path(args.screenshot_dir) / f"{key}.png"))
                    res["pages"].append(key)
                import openpyxl  # noqa: F401
                import PySide6.QtCharts  # noqa: F401
                from PySide6.QtPrintSupport import QPrinter  # noqa: F401
                from commerce.qt.widgets import html_to_pdf
                pdf = settings.exports / "smoke.pdf"
                html_to_pdf("<h1>ทดสอบ Test</h1>", str(pdf))
                res["pdf_bytes"] = pdf.stat().st_size
                res["window_title"] = win.windowTitle()
                res["ok"] = len(res["pages"]) == len(PAGES) and res["pdf_bytes"] > 500
            except Exception as exc:  # noqa: BLE001
                res["error"] = f"{type(exc).__name__}: {exc}"
            Path(args.smoke_test).write_text(json.dumps(res, indent=1), encoding="utf-8")
            win.close()
            app.exit(0 if res["ok"] else 1)
        QTimer.singleShot(1500, smoke)
    code = app.exec()
    store.close()
    return code


if __name__ == "__main__":
    sys.exit(main())
