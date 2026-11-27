"""Business sections of the single desktop app (1.2.0).

The Customer Manager sections are reused unchanged and share the window's
single commerce cache, sync client and sync controller with the Sales page.
Adds the server hosting section and the 1.1.0 Customer Manager profile
handling (adopt when safe, otherwise guide syncing it first).
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel,
                               QLineEdit, QPushButton, QSpinBox, QVBoxLayout, QWidget)

from commerce import legacy
from commerce.qt.widgets import ConnectDialog, run_dialog
from commerce_server import hosting
from customermanager import pages as cm

from ...errors import AppError
from ...i18n import tr
from .. import ui


# ---------------------------------------------------------------- preferences
class CommercePrefs:
    """Customer Manager preferences inside the one app. Language and theme are
    the ledger's settings (one switch for the whole app); the rest is stored in
    <data>/commerce_prefs.json (no secrets)."""

    SHARED = {"language", "theme"}

    def __init__(self, ledger):
        from customermanager.settings import DEFAULTS
        self.ledger = ledger
        root = Path(ledger.paths.root)
        self.file = root / "commerce_prefs.json"
        self.database = root / "commerce.db"
        self.backups = root / "commerce-backups"
        self.exports = Path(ledger.paths.exports)
        self.logs = Path(ledger.paths.logs)
        self.backups.mkdir(parents=True, exist_ok=True)
        self.data = {k: v for k, v in DEFAULTS.items() if k not in self.SHARED}
        if self.file.exists():
            try:
                self.data.update(json.loads(self.file.read_text(encoding="utf-8")))
            except ValueError:
                pass
        else:
            self._import_legacy()

    def _import_legacy(self) -> None:
        """Business details / intervals from a 1.1.0 Customer Manager, once."""
        old = legacy.legacy_root() / "settings.json"
        if old.is_file():
            try:
                d = json.loads(old.read_text(encoding="utf-8"))
            except ValueError:
                return
            for k in ("business", "currency", "sync_minutes", "backup_hours", "backup_keep"):
                if k in d:
                    self.data[k] = d[k]
            self._save()

    def get(self, key):
        if key in self.SHARED:
            return self.ledger.get_setting(key)
        return self.data.get(key)

    def set(self, key, value) -> None:
        if key in self.SHARED:
            self.ledger.set_setting(key, value)
            return
        self.data[key] = value
        self._save()

    def _save(self) -> None:
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=1, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.file)


# ---------------------------------------------------------------- reused sections
def _shell(cls, key):
    return type(f"Shell{cls.__name__}_{key}", (cls,), {"page_key": key,
                                                         "title_key": f"nav_{key}"})


BizDashboardPage = _shell(cm.DashboardPage, "biz_dashboard")
CustomersPage = _shell(cm.CustomersPage, "customers")
OrdersPage = _shell(cm.OrdersPage, "orders")
ProductsPage = _shell(cm.ProductsPage, "products")
PaymentsPage = _shell(cm.PaymentsPage, "payments")
BizReportsPage = _shell(cm.ReportsPage, "biz_reports")
BizSettingsPage = _shell(cm.SettingsPage, "biz_settings")
BizBackupPage = _shell(cm.BackupPage, "biz_backup")


class SyncPage(cm.SyncPage):
    page_key = "sync"
    title_key = "nav_sync"

    def __init__(self, main):
        super().__init__(main)
        self.legacy_box = LegacyBox(main)
        self.lay.insertWidget(1, self.legacy_box)

    def refresh(self) -> None:
        super().refresh()
        self.legacy_box.refresh()


class LegacyBox(QGroupBox):
    """A 1.1.0 Customer Manager profile on this PC that could not be adopted
    automatically (it has unsent work and this app already has data)."""

    def __init__(self, main):
        super().__init__(tr("lg_title"))
        self.main = main
        v = QVBoxLayout(self)
        self.text = QLabel("")
        self.text.setWordWrap(True)
        self.text.setObjectName("legacyText")
        v.addWidget(self.text)
        r = QHBoxLayout()
        self.b_sync = QPushButton(tr("lg_sync"))
        self.b_sync.setObjectName("legacySync")
        self.b_sync.clicked.connect(self.sync_legacy)
        r.addWidget(self.b_sync)
        r.addStretch(1)
        v.addLayout(r)

    def refresh(self) -> None:
        info = legacy.inspect(self.main.store, self.main.legacy_path)
        self.info = info
        leg = info["legacy"]
        show = info["action"] == "needs_sync"
        self.setVisible(show)
        if show:
            self.text.setText(tr("lg_needs_sync", count=leg["open_ops"],
                                 server=leg["server_url"] or "-",
                                 user=leg["username"] or "-", path=info["path"]))

    def sync_legacy(self) -> None:
        cli = legacy.legacy_client(self.main.legacy_path, self.main.legacy_secrets)
        try:
            if not cli.signed_in and not run_dialog(ConnectDialog(self, cli)):
                return
            ok, res = ui.guarded(self, cli.sync, True)
            if ok:
                left = cli.store.open_ops()
                ui.info(self, tr("lg_synced") if not left else
                        tr("lg_still_unsent", count=left))
        finally:
            cli.store.close()
        self.main.data_changed(None)


# ---------------------------------------------------------------- hosting
class HostingPage(QWidget):
    """Run the shared sync server from this app (no separate program/window)."""

    page_key = "server"

    def __init__(self, main):
        super().__init__()
        self.main = main
        self.layout_ = QVBoxLayout(self)
        self.layout_.setContentsMargins(18, 14, 18, 14)
        self.title = QLabel(tr("nav_server"))
        self.title.setObjectName("title")
        self.layout_.addWidget(self.title)
        note = QLabel(tr("hs_intro"))
        note.setWordWrap(True)
        note.setObjectName("muted")
        self.layout_.addWidget(note)
        self.status = QLabel("")
        self.status.setObjectName("hostStatus")
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.RichText)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.layout_.addWidget(self.status)
        # first-time setup
        self.setup_box = QGroupBox(tr("hs_setup"))
        f = QFormLayout(self.setup_box)
        self.admin = QLineEdit("admin")
        self.pw1, self.pw2 = QLineEdit(), QLineEdit()
        for w in (self.pw1, self.pw2):
            w.setEchoMode(QLineEdit.EchoMode.Password)
        self.port = QSpinBox()
        self.port.setRange(1024, 65535)
        self.port.setValue(8443)
        self.lan_new = QCheckBox(tr("hs_lan_optin"))
        f.addRow(tr("hs_admin_user"), self.admin)
        f.addRow(tr("c_password"), self.pw1)
        f.addRow(tr("hs_repeat_password"), self.pw2)
        f.addRow(tr("hs_port"), self.port)
        f.addRow("", self.lan_new)
        b = QPushButton(tr("hs_setup_button"))
        b.setObjectName("primary")
        b.clicked.connect(self.do_setup)
        f.addRow("", b)
        self.layout_.addWidget(self.setup_box)
        # running setup
        self.ctl_box = QGroupBox(tr("hs_control"))
        cv = QVBoxLayout(self.ctl_box)
        r = QHBoxLayout()
        self.buttons = {}
        for key, fn in (("hs_start", self.start), ("hs_stop", self.stop),
                        ("hs_connect_app", self.connect_app), ("hs_refresh", self.refresh)):
            bt = QPushButton(tr(key))
            bt.clicked.connect(fn)
            self.buttons[key] = bt
            r.addWidget(bt)
        r.addStretch(1)
        cv.addLayout(r)
        self.lan = QCheckBox(tr("hs_lan_optin"))
        self.lan.clicked.connect(self.toggle_lan)
        self.auto = QCheckBox(tr("hs_autostart"))
        self.auto.clicked.connect(self.toggle_autostart)
        cv.addWidget(self.lan)
        cv.addWidget(self.auto)
        self.phone = QLabel("")
        self.phone.setWordWrap(True)
        self.phone.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        cv.addWidget(self.phone)
        self.layout_.addWidget(self.ctl_box)
        self.layout_.addStretch(1)
        self.st: dict = {}

    @property
    def folder(self) -> Path:
        return hosting.find_existing(self.main.ledger.paths.root) or \
            hosting.own_dir(self.main.ledger.paths.root)

    def refresh(self) -> None:
        d = self.folder
        st = hosting.status(d)
        self.st = st
        self.setup_box.setVisible(not st["configured"])
        self.ctl_box.setVisible(st["configured"])
        if not st["configured"]:
            self.status.setText(tr("hs_not_configured", folder=str(d)))
            return
        own = Path(d) == hosting.own_dir(self.main.ledger.paths.root)
        state = tr("hs_running") if st["running"] else tr("hs_stopped")
        color = "#15803d" if st["running"] else "#b45309"
        self.status.setText(
            f"<b style='color:{color}'>{state}</b> · {st['url']} · "
            f"{tr('hs_bind_lan') if st['lan'] else tr('hs_bind_local')}<br>"
            f"{tr('c_pin')}: <code>{st['fingerprint']}</code><br>"
            f"{tr('hs_folder')}: {d}" + ("" if own else f" ({tr('hs_existing_setup')})"))
        for w, v in ((self.lan, st["lan"]), (self.auto, st["autostart"])):
            w.blockSignals(True)
            w.setChecked(bool(v))
            w.blockSignals(False)
        self.buttons["hs_start"].setEnabled(not st["running"])
        self.buttons["hs_stop"].setEnabled(st["running"])
        ips = hosting.lan_addresses()
        self.phone.setText(tr("hs_phone_info", urls=", ".join(
            f"https://{ip}:{st['port']}" for ip in ips) or "-", fp=st["fingerprint"])
            if st["lan"] else tr("hs_phone_needs_lan"))

    def do_setup(self) -> None:
        if self.pw1.text() != self.pw2.text():
            ui.error(self, tr("hs_password_mismatch"))
            return
        if self.lan_new.isChecked() and not ui.confirm(self, tr("hs_confirm_lan")):
            return
        d = hosting.own_dir(self.main.ledger.paths.root)
        pw = self.pw1.text()
        ok, res = ui.guarded(self, hosting.setup, d, self.admin.text(), pw,
                             port=self.port.value(), lan=self.lan_new.isChecked())
        self.pw1.clear()
        self.pw2.clear()
        if not ok:
            return
        ok, st = ui.guarded(self, hosting.start_background, d)
        if ok:
            self._connect(st, self.admin.text(), pw)
        self.refresh()

    def start(self) -> None:
        ok, _ = ui.guarded(self, hosting.start_background, self.folder)
        self.refresh()
        if ok:
            self.main.sync.start()

    def stop(self) -> None:
        if ui.confirm(self, tr("hs_confirm_stop")):
            ui.guarded(self, hosting.stop, self.folder)
            self.refresh()

    def toggle_lan(self) -> None:
        enable = self.lan.isChecked()
        if enable and not ui.confirm(self, tr("hs_confirm_lan")):
            self.refresh()
            return
        ok, _ = ui.guarded(self, hosting.set_lan, self.folder, enable)
        if ok and self.st.get("running"):
            ui.info(self, tr("hs_restart_needed"))
        self.refresh()

    def toggle_autostart(self) -> None:
        ui.guarded(self, hosting.set_autostart, self.folder, self.auto.isChecked())
        self.refresh()

    def connect_app(self) -> None:
        st = hosting.status(self.folder)
        if not st["running"]:
            ui.info(self, tr("hs_start_first"))
            return
        user = ui.ask_text(self, tr("hs_connect_app"), tr("c_username"))
        if not user:
            return
        pw = ui.ask_text(self, tr("hs_connect_app"), tr("c_password"), password=True)
        if pw:
            self._connect(st, user, pw)
        self.refresh()

    def _connect(self, st: dict, user: str, pw: str) -> None:
        """Point this app at the local server (never switches a cache that holds
        another server's data; the client refuses that)."""
        cli = self.main.client
        try:
            cli.configure(st["url"], pin=st["fingerprint"])
            cli.login(user, pw)
        except AppError as exc:
            ui.error(self, exc.message())
            return
        self.main.sync.start()
        self.main.status(tr("hs_connected"))


def legacy_backups_dir(main) -> Path:
    return Path(main.ledger.paths.root) / "commerce-backups"


def local_backup(main, reason: str) -> dict:
    """Customer Manager style verified backup of the window's commerce cache."""
    prefs = main.settings
    name = f"Commerce-{datetime.now():%Y%m%d-%H%M%S-%f}-{reason}.db"
    path = main.store.backup_to(prefs.backups / name)
    blob = path.read_bytes()
    man = {"file": name, "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
           "sha256": hashlib.sha256(blob).hexdigest(), "size": len(blob), "reason": reason}
    path.with_suffix(".json").write_text(json.dumps(man, indent=1), encoding="utf-8")
    prefs.set("last_backup_at", man["created_at"])
    autos = sorted(prefs.backups.glob("Commerce-*-auto.db"), reverse=True)
    for p in autos[int(prefs.get("backup_keep") or 14):]:
        for f in (p, p.with_suffix(".json")):
            f.unlink(missing_ok=True)
    return man


def local_backups(main) -> list[dict]:
    out = []
    for m in sorted(main.settings.backups.glob("Commerce-*.json"), reverse=True):
        try:
            out.append(json.loads(m.read_text(encoding="utf-8")))
        except ValueError:
            continue
    return out


def restore_local(main, man: dict) -> None:
    p = main.settings.backups / man["file"]
    local_backup(main, "pre-restore")
    main.store.restore_from(p, expected_sha256=man["sha256"])


__all__ = ["BizDashboardPage", "CustomersPage", "OrdersPage", "ProductsPage", "PaymentsPage",
           "BizReportsPage", "SyncPage", "BizSettingsPage", "BizBackupPage", "HostingPage",
           "CommercePrefs", "local_backup", "local_backups", "restore_local"]
