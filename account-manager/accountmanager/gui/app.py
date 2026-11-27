"""GUI entry point (AccountManager.exe)."""

from __future__ import annotations

import argparse
import json
import logging
import sys
import traceback
from logging.handlers import RotatingFileHandler
from pathlib import Path

from ..paths import get_paths
from ..version import APP_NAME, COMPANY, __version__


def resource_path(name: str) -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent.parent))
    return base / "assets" / name


def setup_logging(paths) -> None:
    h = RotatingFileHandler(paths.logs / "app.log", maxBytes=1_000_000, backupCount=3,
                            encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger("accountmanager")
    root.setLevel(logging.INFO)
    root.addHandler(h)
    # hard crashes (access violations, stack overflows) leave a Python traceback here
    import faulthandler
    global _crash_file
    _crash_file = open(paths.logs / "crash.log", "a", encoding="utf-8")  # noqa: SIM115
    faulthandler.enable(file=_crash_file)


_crash_file = None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="AccountManager")
    parser.add_argument("--data-dir")
    parser.add_argument("--smoke-test", metavar="RESULT_JSON",
                        help="start, exercise every page, write a result file and exit")
    parser.add_argument("--screenshot-dir", help="with --smoke-test: save a PNG per page")
    args, _qt_args = parser.parse_known_args(argv)

    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication, QMessageBox

    app = QApplication.instance() or QApplication([sys.argv[0]] + _qt_args)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName(COMPANY)
    app.setApplicationVersion(__version__)
    icon = QIcon(str(resource_path("icon.ico")))
    app.setWindowIcon(icon)

    try:
        paths = get_paths(args.data_dir)
        setup_logging(paths)
    except OSError as exc:
        QMessageBox.critical(None, APP_NAME, f"Cannot create data folder / สร้างโฟลเดอร์ข้อมูลไม่ได้:\n{exc}")
        return 2

    log = logging.getLogger("accountmanager")

    def excepthook(et, ev, tb):
        log.error("unhandled: %s", "".join(traceback.format_exception(et, ev, tb)))
        from ..i18n import tr
        try:
            QMessageBox.critical(None, tr("dlg_error"),
                                 tr("err_unexpected", detail=f"{et.__name__}: {ev}") +
                                 "\n\n" + tr("see_log", path=str(paths.logs / "app.log")))
        except Exception:
            pass
    sys.excepthook = excepthook

    from ..errors import AppError
    from ..ledger import Ledger
    try:
        ledger = Ledger(paths)
    except AppError as exc:
        QMessageBox.critical(None, APP_NAME, exc.message())
        return 3
    except Exception as exc:  # noqa: BLE001
        log.exception("startup failed")
        QMessageBox.critical(None, APP_NAME, f"{type(exc).__name__}: {exc}")
        return 3

    from .main_window import MainWindow
    win = MainWindow(ledger, icon)
    win.show()
    log.info("started %s %s data=%s", APP_NAME, __version__, paths.root)

    if args.smoke_test:
        from PySide6.QtCore import QTimer

        def run_smoke():
            result = {"version": __version__, "ok": False, "pages": [], "frozen":
                      bool(getattr(sys, "frozen", False))}
            try:
                for key in list(win.pages):
                    log.info("smoke: page %s", key)
                    win.go(key)
                    app.processEvents()
                    if args.screenshot_dir:
                        Path(args.screenshot_dir).mkdir(parents=True, exist_ok=True)
                        win.grab().save(str(Path(args.screenshot_dir) / f"{key}.png"))
                    result["pages"].append(key)
                result["window_title"] = win.windowTitle()
                result["data_dir"] = str(paths.root)
                result["database_exists"] = paths.database.exists()
                result["currencies"] = len(ledger.currency_map())
                result["audit_ok"] = ledger.verify_audit()["ok"]
                result["commerce"] = {"legacy": (win.legacy_info or {}).get("action"),
                                      "records": len(win.store.dataset().customers),
                                      "open_ops": win.store.open_ops(),
                                      "server_url": win.store.meta("server_url"),
                                      "pages": len(win.pages)}
                import PySide6.QtCharts  # noqa: F401 - chart module bundled
                import openpyxl  # noqa: F401 - Excel support bundled
                result["ok"] = result["audit_ok"] and len(result["pages"]) == len(win.pages)
            except Exception as exc:  # noqa: BLE001
                result["error"] = f"{type(exc).__name__}: {exc}"
            Path(args.smoke_test).write_text(json.dumps(result, indent=2), encoding="utf-8")
            win.close()
            app.exit(0 if result["ok"] else 1)
        QTimer.singleShot(800, run_smoke)

    code = app.exec()
    ledger.close()
    try:
        win.store.close()
    except Exception:  # noqa: BLE001
        pass
    return code


if __name__ == "__main__":
    sys.exit(main())
