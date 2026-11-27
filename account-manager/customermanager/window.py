"""Customer Manager main window."""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timedelta

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import (QApplication, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
                               QMainWindow, QPushButton, QStackedWidget, QVBoxLayout, QWidget)

from accountmanager.gui.theme import stylesheet
from accountmanager.i18n import set_language, tr

from commerce import __version__
from commerce.qt.widgets import SyncController

from . import APP_DISPLAY_NAME
from .pages import (BackupPage, CustomersPage, DashboardPage, OrdersPage, PaymentsPage,
                    ProductsPage, ReportsPage, SettingsPage, SyncPage)

log = logging.getLogger("customermanager")
PAGES = [("dashboard", DashboardPage, "◧"), ("customers", CustomersPage, "☺"),
         ("orders", OrdersPage, "≡"), ("products", ProductsPage, "▤"),
         ("payments", PaymentsPage, "฿"), ("reports", ReportsPage, "▦"),
         ("sync", SyncPage, "⇅"), ("settings", SettingsPage, "☰"),
         ("backup", BackupPage, "⛁")]


class MainWindow(QMainWindow):
    def __init__(self, settings, store, client, icon=None):
        super().__init__()
        self.settings, self.store, self.client = settings, store, client
        self.sync = SyncController(client, int(settings.get("sync_minutes")), self)
        self.sync.finished.connect(self._synced)
        if icon:
            self.setWindowIcon(icon)
        self.setWindowTitle(f"{APP_DISPLAY_NAME} {__version__}")
        self.resize(1360, 860)
        self.pages: dict = {}
        self.dirty: set = set()
        self.rebuild()
        self.house = QTimer(self)
        self.house.timeout.connect(self.housekeeping)
        self.house.start(10 * 60 * 1000)
        QTimer.singleShot(1200, self.housekeeping)
        QTimer.singleShot(800, self.sync.start)

    def rebuild(self) -> None:
        set_language(self.settings.get("language"))
        app = QApplication.instance()
        if app:
            app.setStyleSheet(stylesheet(self.settings.get("theme")))
        current = self.current_key() if self.pages else "dashboard"
        root = QWidget()
        h = QHBoxLayout(root)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)
        side = QWidget()
        side.setObjectName("sidebarPanel")
        side.setFixedWidth(220)
        sv = QVBoxLayout(side)
        brand = QLabel(f"<b style='font-size:13pt'>{APP_DISPLAY_NAME}</b><br>"
                       f"<span style='font-size:8pt'>v{__version__}</span>")
        brand.setContentsMargins(8, 0, 0, 10)
        sv.addWidget(brand)
        self.nav = QListWidget()
        self.nav.setObjectName("sidebar")
        self.stack = QStackedWidget()
        self.pages = {}
        for key, cls, glyph in PAGES:
            p = cls(self)
            self.pages[key] = p
            self.stack.addWidget(p)
            it = QListWidgetItem(f"{glyph}  {tr('cm_nav_' + key)}")
            it.setData(Qt.ItemDataRole.UserRole, key)
            self.nav.addItem(it)
        self.nav.currentRowChanged.connect(self._nav)
        sv.addWidget(self.nav, 1)
        row = QHBoxLayout()
        b_lang = QPushButton("EN" if self.settings.get("language") == "th" else "ไทย")
        b_lang.clicked.connect(self.toggle_language)
        dark = self.settings.get("theme") == "dark"
        b_theme = QPushButton(tr("v_light") if dark else tr("v_dark"))
        b_theme.clicked.connect(self.toggle_theme)
        row.addWidget(b_lang)
        row.addWidget(b_theme)
        sv.addLayout(row)
        self.sync_label = QLabel("")
        self.sync_label.setObjectName("sideSync")
        self.sync_label.setWordWrap(True)
        self.sync_label.setStyleSheet("font-size:8pt")
        sv.addWidget(self.sync_label)
        h.addWidget(side)
        h.addWidget(self.stack, 1)
        old = self.centralWidget()
        self.setCentralWidget(root)
        if old is not None:
            old.deleteLater()
        self.dirty = set(self.pages)
        self.go(current)
        self.update_sync_label()

    def current_key(self) -> str:
        it = self.nav.currentItem() if hasattr(self, "nav") else None
        return it.data(Qt.ItemDataRole.UserRole) if it else "dashboard"

    def go(self, key: str):
        self.nav.setCurrentRow([k for k, _, _ in PAGES].index(key))
        return self.pages[key]

    def _nav(self, row: int) -> None:
        if row < 0:
            return
        key = PAGES[row][0]
        self.stack.setCurrentWidget(self.pages[key])
        if key in self.dirty:
            self.dirty.discard(key)
            self.pages[key].refresh()

    def data_changed(self, source=None) -> None:
        self.dirty = {k for k, p in self.pages.items() if p is not source}
        cur = self.current_key()
        self.dirty.discard(cur)
        self.pages[cur].refresh()
        self.update_sync_label()
        if source is not None:
            self.sync.start()

    def show_orders(self, **filters):
        page = self.go("orders")
        page.set_filters(**filters)
        return page

    def status(self, msg: str) -> None:
        self.statusBar().showMessage(msg, 8000)

    def update_sync_label(self) -> None:
        s = self.client.status()
        state = tr("c_sync_ok") if s["last_status"] == "ok" else (
            tr("c_sync_never") if not s["last_status"] else tr("c_sync_problem"))
        self.sync_label.setText(f"{state}\n{tr('c_pending')}: {s['pending']} · "
                                f"{tr('c_conflicts')}: {s['conflicts']}\n"
                                f"{s['username'] or tr('c_not_signed_in')}")

    def _synced(self, res, err) -> None:
        if err:
            self.status(err)
        self.data_changed(None)

    def toggle_language(self) -> None:
        self.settings.set("language", "en" if self.settings.get("language") == "th" else "th")
        self.rebuild()

    def toggle_theme(self) -> None:
        self.settings.set("theme", "light" if self.settings.get("theme") == "dark" else "dark")
        self.rebuild()

    # ---------------------------------------------------------------- local backups
    def backup_local(self, reason: str = "manual") -> dict:
        name = f"CustomerManager-{datetime.now():%Y%m%d-%H%M%S-%f}-{reason}.db"
        path = self.store.backup_to(self.settings.backups / name)
        blob = path.read_bytes()
        man = {"file": name, "created_at": datetime.now().astimezone().isoformat(
            timespec="seconds"), "sha256": hashlib.sha256(blob).hexdigest(),
            "size": len(blob), "reason": reason}
        path.with_suffix(".json").write_text(json.dumps(man, indent=1), encoding="utf-8")
        self.settings.set("last_backup_at", man["created_at"])
        autos = sorted(self.settings.backups.glob("CustomerManager-*-auto.db"), reverse=True)
        for p in autos[int(self.settings.get("backup_keep")):]:
            for f in (p, p.with_suffix(".json")):
                f.unlink(missing_ok=True)
        return man

    def local_backups(self) -> list[dict]:
        out = []
        for m in sorted(self.settings.backups.glob("CustomerManager-*.json"), reverse=True):
            try:
                out.append(json.loads(m.read_text(encoding="utf-8")))
            except ValueError:
                continue
        return out

    def restore_local(self, man: dict) -> None:
        p = self.settings.backups / man["file"]
        self.backup_local("pre-restore")
        self.store.restore_from(p, expected_sha256=man["sha256"])

    def housekeeping(self) -> None:
        try:
            hours = int(self.settings.get("backup_hours") or 0)
            last = self.settings.get("last_backup_at")
            due = hours > 0 and (not last or datetime.now().astimezone() -
                                 datetime.fromisoformat(last) >= timedelta(hours=hours))
            if due:
                m = self.backup_local("auto")
                self.status(tr("msg_backup_created", file=m["file"]))
        except Exception:  # noqa: BLE001
            log.exception("housekeeping failed")

    def closeEvent(self, event):  # noqa: N802
        try:
            self.housekeeping()
        finally:
            super().closeEvent(event)
