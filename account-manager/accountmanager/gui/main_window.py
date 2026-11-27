"""Main window with sidebar navigation."""

from __future__ import annotations

import logging

from PySide6.QtCore import QDate, QSize, Qt, QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (QApplication, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
                               QMainWindow, QPushButton, QStackedWidget, QVBoxLayout, QWidget)

from .. import backup, reports
from ..i18n import set_language, tr
from ..version import APP_DISPLAY_NAME, __version__
from . import ui
from .pages.business import (BizBackupPage, BizDashboardPage, BizReportsPage,
                             BizSettingsPage, CommercePrefs, CustomersPage, HostingPage,
                             OrdersPage, PaymentsPage, ProductsPage, SyncPage)
from .pages.dashboard import DashboardPage
from .pages.sales import SalesPage, commerce_for
from .pages.records import (AccountsPage, AssetsPage, BudgetsPage, CredentialsPage,
                            ExpensesPage, IncomePage, SubscriptionsPage, TransactionsPage)
from .pages.tools import (AuditPage, AutomationPage, BackupPage, ImportExportPage, ReportsPage,
                          SettingsPage)
from .theme import colors, stylesheet

log = logging.getLogger("accountmanager")

PAGES = [("dashboard", DashboardPage, "◧"), ("sales", SalesPage, "฿"),
         ("biz_dashboard", BizDashboardPage, "◩"), ("customers", CustomersPage, "☺"),
         ("orders", OrdersPage, "☷"), ("products", ProductsPage, "▣"),
         ("payments", PaymentsPage, "₿"), ("biz_reports", BizReportsPage, "▥"),
         ("sync", SyncPage, "⟳"), ("server", HostingPage, "⌂"),
         ("accounts", AccountsPage, "▤"),
         ("income", IncomePage, "↘"), ("expenses", ExpensesPage, "↗"),
         ("transactions", TransactionsPage, "≡"), ("budgets", BudgetsPage, "◔"),
         ("subscriptions", SubscriptionsPage, "↻"), ("assets", AssetsPage, "◆"),
         ("credentials", CredentialsPage, "⚿"), ("reports", ReportsPage, "▦"),
         ("audit", AuditPage, "✎"), ("automation", AutomationPage, "⚙"),
         ("backup", BackupPage, "⛁"), ("import_export", ImportExportPage, "⇅"),
         ("settings", SettingsPage, "☰"), ("biz_settings", BizSettingsPage, "⚒"),
         ("biz_backup", BizBackupPage, "⛃")]


class MainWindow(QMainWindow):
    def __init__(self, ledger, icon: QIcon | None = None, legacy_secrets=None):
        super().__init__()
        self.ledger = ledger
        # one commerce cache, sync client and sync controller for every page
        self.settings = CommercePrefs(ledger)
        self.store, self.client, self.sync = commerce_for(self)
        self.sync.set_interval(int(self.settings.get("sync_minutes") or 0))
        self.sync.finished.connect(self._synced)
        from commerce import legacy
        self.legacy_path = legacy.legacy_db()
        self._legacy_secrets = legacy_secrets
        try:
            self.legacy_info = legacy.auto(self.store, self.settings.backups, self.legacy_path,
                                           self._legacy_secrets_or_default(), ledger.secrets)
        except Exception:  # noqa: BLE001 - never block startup; shown on the Sync page
            log.exception("legacy Customer Manager cache check failed")
            self.legacy_info = {"action": "error"}
        self.last_dialog = None
        self.pages: dict[str, QWidget] = {}
        self.dirty: set[str] = set()
        if icon:
            self.setWindowIcon(icon)
        self.setWindowTitle(f"{APP_DISPLAY_NAME} {__version__}")
        self.resize(1360, 860)
        self.setMinimumSize(QSize(980, 640))
        self._version = ledger.data_version()
        self.apply_preferences(rebuild=True)

        self.poll = QTimer(self)
        self.poll.setInterval(2000)
        self.poll.timeout.connect(self.check_external_changes)
        self.poll.start()
        self.housekeeping = QTimer(self)
        self.housekeeping.setInterval(10 * 60 * 1000)
        self.housekeeping.timeout.connect(self.run_housekeeping)
        self.housekeeping.start()
        QTimer.singleShot(1500, self.run_housekeeping)
        QTimer.singleShot(1000, self.sync.start)

    # ------------------------------------------------------------------ build
    def apply_preferences(self, rebuild: bool = False) -> None:
        s = self.ledger.settings()
        set_language(s["language"])
        app = QApplication.instance()
        if app:
            app.setStyleSheet(stylesheet(s["theme"]))
        if rebuild:
            self.build()

    def build(self) -> None:
        current = self.current_key() if self.pages else "dashboard"
        old = self.centralWidget()
        root = QWidget()
        h = QHBoxLayout(root)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)
        side = QWidget()
        side.setObjectName("sidebarPanel")
        side.setFixedWidth(230)
        sv = QVBoxLayout(side)
        sv.setContentsMargins(8, 14, 8, 10)
        brand = QLabel(f"<b style='font-size:13pt'>{APP_DISPLAY_NAME}</b><br>"
                       f"<span style='font-size:8pt'>v{__version__}</span>")
        brand.setContentsMargins(8, 0, 0, 10)
        sv.addWidget(brand)
        self.nav = QListWidget()
        self.nav.setObjectName("sidebar")
        self.nav.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.stack = QStackedWidget()
        self.pages = {}
        for key, cls, glyph in PAGES:
            page = cls(self)
            page.setObjectName(f"page_{key}")
            self.pages[key] = page
            self.stack.addWidget(page)
            it = QListWidgetItem(f"{glyph}  {tr('nav_' + key)}")
            it.setData(Qt.ItemDataRole.UserRole, key)
            self.nav.addItem(it)
        self.nav.currentRowChanged.connect(self._nav_changed)
        sv.addWidget(self.nav, 1)
        row = QHBoxLayout()
        self.btn_lang = QPushButton("EN" if self.ledger.get_setting("language") == "th" else "ไทย")
        self.btn_lang.setToolTip(tr("toggle_language"))
        self.btn_lang.clicked.connect(self.toggle_language)
        dark = self.ledger.get_setting("theme") == "dark"
        self.btn_theme = QPushButton(tr("v_light") if dark else tr("v_dark"))
        self.btn_theme.setToolTip(tr("toggle_theme"))
        self.btn_theme.clicked.connect(self.toggle_theme)
        row.addWidget(self.btn_lang)
        row.addWidget(self.btn_theme)
        sv.addLayout(row)
        self.who = QLabel(tr("signed_in_as", user=self.ledger.actor.name))
        self.who.setWordWrap(True)
        self.who.setStyleSheet("font-size:8pt")
        sv.addWidget(self.who)
        h.addWidget(side)
        h.addWidget(self.stack, 1)
        self.setCentralWidget(root)
        if old is not None:
            old.deleteLater()
        self.dirty = set(self.pages)
        for p in self.pages.values():
            if hasattr(p, "model"):
                c = colors(self.ledger.get_setting("theme"))
                p.model.colors = {"pos": c["pos"], "neg": c["neg"], "warn": c["warn"]}
        self.go(current)
        self.update_badges()

    # ------------------------------------------------------------------ nav
    def current_key(self) -> str:
        it = self.nav.currentItem() if hasattr(self, "nav") else None
        return it.data(Qt.ItemDataRole.UserRole) if it else "dashboard"

    def go(self, key: str):
        keys = [k for k, _, _ in PAGES]
        self.nav.setCurrentRow(keys.index(key))
        return self.pages[key]

    def _nav_changed(self, row: int) -> None:
        if row < 0:
            return
        key = PAGES[row][0]
        self.stack.setCurrentWidget(self.pages[key])
        if key in self.dirty:
            self.dirty.discard(key)
            self.pages[key].refresh()

    def data_changed(self, source=None) -> None:
        for k, p in self.pages.items():
            if p is not source:
                self.dirty.add(k)
        self._version = self.ledger.data_version()
        self.update_badges()
        if source is None and self.pages:      # e.g. after a sync: show it now
            cur = self.current_key()
            self.dirty.discard(cur)
            self.pages[cur].refresh()
        elif source is not None and self.store.counts().get("pending"):
            self.sync.start()

    # ---------------------------------------------------------------- commerce
    @property
    def legacy_secrets(self):
        return self._legacy_secrets_or_default()

    def _legacy_secrets_or_default(self):
        if self._legacy_secrets is None:
            from ..secrets_store import SecretStore
            self._legacy_secrets = SecretStore("CustomerManager")
        return self._legacy_secrets

    def _synced(self, res, err) -> None:
        if err:
            self.status(err)
        self.data_changed(None)

    def show_orders(self, **filters):
        page = self.go("orders")
        page.set_filters(**filters)
        return page

    def rebuild(self) -> None:
        self.apply_preferences(rebuild=True)

    def backup_local(self, reason: str = "manual") -> dict:
        from .pages.business import local_backup
        return local_backup(self, reason)

    def local_backups(self) -> list[dict]:
        from .pages.business import local_backups
        return local_backups(self)

    def restore_local(self, man: dict) -> None:
        from .pages.business import restore_local
        restore_local(self, man)

    def refresh_all(self) -> None:
        self.dirty = set(self.pages)
        key = self.current_key()
        self.dirty.discard(key)
        self.pages[key].refresh()
        self.update_badges()

    def check_external_changes(self) -> None:
        try:
            v = self.ledger.data_version()
        except Exception:  # pragma: no cover
            log.exception("poll failed")
            return
        if v != self._version:
            self._version = v
            if self.last_dialog is not None and self.last_dialog.isVisible():
                self.dirty = set(self.pages)
                return
            self.refresh_all()
            self.status(tr("msg_external_change"))

    def update_badges(self) -> None:
        try:
            n = len(self.ledger.list_approvals("pending"))
        except Exception:
            n = 0
        keys = [k for k, _, _ in PAGES]
        i = keys.index("automation")
        it = self.nav.item(i)
        base = f"{PAGES[i][2]}  {tr('nav_automation')}"
        it.setText(f"{base}  ({n})" if n else base)

    def show_transactions_for(self, **filters):
        page: TransactionsPage = self.go("transactions")
        page.reload_filter_options()
        fw = page.filter_widgets
        for key in ("kind", "account_id", "category_id", "currency"):
            w = fw[key]
            w.blockSignals(True)
            idx = w.findData(filters.get(key)) if filters.get(key) is not None else 0
            w.setCurrentIndex(max(0, idx))
            w.blockSignals(False)
        for key in ("date_from", "date_to"):
            w = fw[key]
            w.blockSignals(True)
            v = filters.get(key)
            w.setDate(QDate.fromString(v, "yyyy-MM-dd") if v else w.minimumDate())
            w.blockSignals(False)
        page.search.blockSignals(True)
        page.search.clear()
        page.search.blockSignals(False)
        page.refresh()
        return page

    def status(self, msg: str) -> None:
        self.statusBar().showMessage(msg, 6000)

    # ------------------------------------------------------------------ actions
    def toggle_language(self) -> None:
        new = "en" if self.ledger.get_setting("language") == "th" else "th"
        ok, _ = ui.guarded(self, self.ledger.set_setting, "language", new)
        if ok:
            self.apply_preferences(rebuild=True)

    def toggle_theme(self) -> None:
        new = "light" if self.ledger.get_setting("theme") == "dark" else "dark"
        ok, _ = ui.guarded(self, self.ledger.set_setting, "theme", new)
        if ok:
            self.apply_preferences(rebuild=True)

    def after_restore(self) -> None:
        self.apply_preferences(rebuild=True)

    def run_housekeeping(self) -> None:
        """Automatic backups and due scheduled reports while the app is open."""
        try:
            b = backup.run_auto_backup(self.ledger)
            if b:
                self.status(tr("msg_backup_created", file=b["file"]))
            self._commerce_backup()
            done = reports.run_due_schedules(self.ledger)
            if done:
                self.status(tr("schedules_ran", count=len(done)))
                self.dirty.add("reports")
        except Exception as exc:  # noqa: BLE001
            log.exception("housekeeping failed")
            self.status(tr("err_housekeeping", detail=str(exc)))

    def _commerce_backup(self) -> None:
        from datetime import datetime, timedelta
        hours = int(self.settings.get("backup_hours") or 0)
        last = self.settings.get("last_backup_at")
        if hours > 0 and not self.store.is_empty() and (
                not last or datetime.now().astimezone() - datetime.fromisoformat(last)
                >= timedelta(hours=hours)):
            self.backup_local("auto")

    def closeEvent(self, event):  # noqa: N802
        try:
            backup.run_auto_backup(self.ledger)
        except Exception:  # pragma: no cover
            log.exception("backup on close failed")
        super().closeEvent(event)
