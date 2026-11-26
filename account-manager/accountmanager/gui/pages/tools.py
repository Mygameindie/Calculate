"""Reports, audit log, automation (tokens and approvals), backup, import/export
and settings pages."""

from __future__ import annotations

import json
import os
import sys
from datetime import date
from pathlib import Path

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDateEdit, QDialog,
                               QDialogButtonBox, QFormLayout, QGroupBox, QHBoxLayout,
                               QHeaderView, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QPushButton, QSpinBox, QTableWidget, QTableWidgetItem,
                               QTabWidget, QTextBrowser, QVBoxLayout, QWidget)

from ... import backup, io_formats, reports
from ...entities import ENTITIES, IO_ENTITIES
from ...i18n import tr
from ...identity import SCOPES
from .. import ui
from .base import EntityPage, Page


def fill_table(table: QTableWidget, headers: list[str], rows: list[list]) -> None:
    table.clear()
    table.setColumnCount(len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.setRowCount(len(rows))
    for i, r in enumerate(rows):
        for j, v in enumerate(r):
            it = QTableWidgetItem("" if v is None else str(v))
            it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
            table.setItem(i, j, it)
    table.resizeColumnsToContents()


def ro_table() -> QTableWidget:
    t = QTableWidget()
    t.setAlternatingRowColors(True)
    t.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    t.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    t.verticalHeader().setVisible(False)
    t.horizontalHeader().setStretchLastSection(True)
    return t


def open_path(path: str) -> None:
    if sys.platform == "win32":
        os.startfile(path)  # noqa: S606 - opens a folder/file the user chose


# ---------------------------------------------------------------- reports
class SchedulesPage(EntityPage):
    page_key = "report_schedules"
    entity = "report_schedules"
    columns = ["name", "period", "format", "output_dir", "next_run", "last_run", "last_file",
               "active"]

    def extra_buttons(self):
        self.btn_run = QPushButton(tr("btn_run_due"))
        self.btn_run.clicked.connect(self.run_due)
        return [self.btn_run]

    def dialog_defaults(self):
        return {"next_run": date.today().isoformat()}

    def run_due(self):
        ok, done = ui.guarded(self, reports.run_due_schedules, self.ledger)
        if ok:
            self.refresh()
            ui.info(self, tr("schedules_ran", count=len(done)) +
                    ("\n" + "\n".join(d["file"] for d in done) if done else ""))
        return done if ok else None


class ReportsPage(Page):
    page_key = "reports"

    def __init__(self, main):
        super().__init__(main)
        tabs = QTabWidget()
        self.layout_.addWidget(tabs, 1)
        gen = QWidget()
        g = QVBoxLayout(gen)
        bar = QHBoxLayout()
        self.period = QComboBox()
        for p in ("daily", "monthly", "yearly"):
            self.period.addItem(tr(f"report_{p}"), p)
        self.period.setCurrentIndex(1)
        self.anchor = QDateEdit()
        self.anchor.setCalendarPopup(True)
        self.anchor.setDisplayFormat("yyyy-MM-dd")
        self.anchor.setDate(QDate.currentDate())
        self.btn_preview = QPushButton(tr("btn_generate"))
        self.btn_preview.setObjectName("primary")
        self.btn_preview.clicked.connect(self.preview)
        bar.addWidget(QLabel(tr("col_period")))
        bar.addWidget(self.period)
        bar.addWidget(QLabel(tr("report_anchor")))
        bar.addWidget(self.anchor)
        bar.addWidget(self.btn_preview)
        self.export_buttons = {}
        for fmt in ("csv", "xlsx", "json"):
            b = QPushButton(tr("btn_export_fmt", fmt=fmt.upper()))
            b.clicked.connect(lambda _=False, f=fmt: self.export(f))
            self.export_buttons[fmt] = b
            bar.addWidget(b)
        bar.addStretch(1)
        g.addLayout(bar)
        self.range_label = QLabel("")
        self.range_label.setObjectName("muted")
        g.addWidget(self.range_label)
        self.sections = QTabWidget()
        self.tables = {}
        for name, _cols in reports.SECTIONS:
            t = ro_table()
            self.tables[name] = t
            self.sections.addTab(t, tr(f"report_sec_{name}"))
        g.addWidget(self.sections, 1)
        tabs.addTab(gen, tr("tab_generate"))
        self.schedules = SchedulesPage(main)
        self.schedules.title.setText(tr("nav_report_schedules"))
        tabs.addTab(self.schedules, tr("tab_schedules"))
        self.report = None

    def refresh(self) -> None:
        self.schedules.refresh()
        if self.report is not None:
            self.preview()

    def preview(self):
        ok, rep = ui.guarded(self, reports.build_report, self.ledger,
                             self.period.currentData(),
                             self.anchor.date().toString("yyyy-MM-dd"))
        if not ok:
            return None
        self.report = rep
        self.range_label.setText(tr("report_range_label", title=tr(f"report_{rep['type']}"),
                                    start=rep["start"], end=rep["end"]))
        for name, cols in reports.SECTIONS:
            fill_table(self.tables[name], [tr(f"col_{c}") for c in cols],
                       [[reports._loc(r.get(c, ""), c, None) for c in cols]
                        for r in rep[name]])
        return rep

    def export(self, fmt: str, path: str | None = None):
        rep = self.preview()
        if rep is None:
            return None
        default = str(self.ledger.paths.reports / f"report-{rep['type']}-{rep['start']}.{fmt}")
        path = path or ui.save_file(self, tr("btn_export_fmt", fmt=fmt.upper()), default,
                                    f"{fmt.upper()} (*.{fmt})")
        if not path:
            return None
        ok, res = ui.guarded(self, reports.write_report, rep, fmt, path)
        if ok:
            from ... import db
            with db.transaction(self.ledger.conn):
                self.ledger._audit("report.export", "report", Path(path).name,
                                   {"period": rep["type"], "start": rep["start"],
                                    "format": fmt})
            self.main.status(tr("msg_exported", file=path))
        return str(res) if ok else None


# ---------------------------------------------------------------- audit
class AuditPage(Page):
    page_key = "audit"

    def __init__(self, main):
        super().__init__(main)
        bar = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("search_placeholder"))
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.refresh)
        self.actor = QComboBox()
        self.actor.addItem(tr("filter_all", what=tr("col_actor_type")), "")
        for a in ("owner", "automation", "system"):
            self.actor.addItem(tr(f"v_{a}"), a)
        self.actor.currentIndexChanged.connect(self.refresh)
        self.entity = QComboBox()
        self.entity.addItem(tr("filter_all", what=tr("col_entity")), "")
        for e in sorted(set(ENTITIES) | {"settings", "backup", "data", "report",
                                          "automation_tokens", "approval_requests",
                                          "database"}):
            self.entity.addItem(tr(f"ent_{e}"), e)
        self.entity.currentIndexChanged.connect(self.refresh)
        self.btn_verify = QPushButton(tr("btn_verify_audit"))
        self.btn_verify.clicked.connect(self.verify)
        bar.addWidget(self.search, 2)
        bar.addWidget(self.actor)
        bar.addWidget(self.entity)
        bar.addWidget(self.btn_verify)
        self.layout_.addLayout(bar)
        self.table = ro_table()
        self.table.itemSelectionChanged.connect(self.show_details)
        self.layout_.addWidget(self.table, 3)
        self.details = QTextBrowser()
        self.layout_.addWidget(self.details, 1)
        self.rows = []

    def refresh(self) -> None:
        ok, rows = ui.guarded(self, self.ledger.audit_log, self.search.text().strip(),
                              self.actor.currentData(), self.entity.currentData(), limit=2000)
        if not ok:
            return
        self.rows = rows
        fill_table(self.table, [tr("col_time"), tr("col_actor_type"), tr("col_actor"),
                                tr("col_action"), tr("col_entity"), tr("col_record"),
                                tr("col_approval")],
                   [[r["ts"], tr(f"v_{r['actor_type']}"), f"{r['actor_name']} ({r['actor_id']})",
                     r["action"], tr(f"ent_{r['entity']}"), r["entity_id"],
                     r["approval_id"] or ""] for r in rows])

    def show_details(self):
        i = self.table.currentRow()
        if 0 <= i < len(self.rows):
            r = self.rows[i]
            try:
                det = json.dumps(json.loads(r["details"]), indent=2, ensure_ascii=False)
            except ValueError:
                det = r["details"]
            self.details.setPlainText(f"{r['action']}  #{r['id']}  hash {r['hash'][:16]}…\n{det}")

    def verify(self):
        res = self.ledger.verify_audit()
        if res["ok"]:
            ui.info(self, tr("audit_ok", count=res["checked"]))
        else:
            ui.error(self, tr("audit_broken", id=res["first_bad_id"]))
        return res


# ---------------------------------------------------------------- automation
class TokenDialog(QDialog):
    def __init__(self, page):
        super().__init__(page)
        self.page = page
        self.setWindowTitle(tr("btn_new_token"))
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.name = QLineEdit()
        form.addRow(tr("f_name") + " *", self.name)
        lay.addLayout(form)
        lay.addWidget(QLabel(tr("token_scopes")))
        self.scopes = QListWidget()
        self.scopes.setObjectName("list")
        for s in SCOPES:
            it = QListWidgetItem(f"{s} — {tr('scope_' + s.replace(':', '_'))}")
            it.setData(Qt.ItemDataRole.UserRole, s)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked if s.endswith(":read") and
                             s != "audit:read" else Qt.CheckState.Unchecked)
            self.scopes.addItem(it)
        lay.addWidget(self.scopes)
        note = QLabel(tr("token_owner_only_note"))
        note.setWordWrap(True)
        note.setObjectName("muted")
        lay.addWidget(note)
        self.error = QLabel("")
        self.error.setObjectName("errorLabel")
        lay.addWidget(self.error)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                              QDialogButtonBox.StandardButton.Cancel)
        bb.button(QDialogButtonBox.StandardButton.Ok).setText(tr("btn_create"))
        bb.button(QDialogButtonBox.StandardButton.Cancel).setText(tr("btn_cancel"))
        bb.accepted.connect(self.create)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.result_token = None

    def selected_scopes(self):
        return [self.scopes.item(i).data(Qt.ItemDataRole.UserRole)
                for i in range(self.scopes.count())
                if self.scopes.item(i).checkState() == Qt.CheckState.Checked]

    def create(self):
        from ...errors import AppError
        try:
            res = self.page.ledger.create_token(self.name.text(), self.selected_scopes())
        except AppError as exc:
            self.error.setText(exc.message())
            return
        self.result_token = res
        self.accept()
        self.page.refresh()
        self.page.show_token(res)


class AutomationPage(Page):
    page_key = "automation"

    def __init__(self, main):
        super().__init__(main)
        intro = QLabel(tr("automation_intro"))
        intro.setWordWrap(True)
        intro.setObjectName("muted")
        self.layout_.addWidget(intro)
        box = QGroupBox(tr("approvals_title"))
        bl = QVBoxLayout(box)
        bar = QHBoxLayout()
        self.status_filter = QComboBox()
        self.status_filter.addItem(tr("v_pending"), "pending")
        self.status_filter.addItem(tr("filter_all", what=tr("col_status")), "")
        self.status_filter.currentIndexChanged.connect(self.refresh)
        self.btn_approve = QPushButton(tr("btn_approve"))
        self.btn_approve.setObjectName("primary")
        self.btn_approve.clicked.connect(lambda: self.decide(True))
        self.btn_deny = QPushButton(tr("btn_deny"))
        self.btn_deny.setObjectName("danger")
        self.btn_deny.clicked.connect(lambda: self.decide(False))
        bar.addWidget(self.status_filter)
        bar.addWidget(self.btn_approve)
        bar.addWidget(self.btn_deny)
        bar.addStretch(1)
        bl.addLayout(bar)
        self.approvals = ro_table()
        self.approvals.itemSelectionChanged.connect(self._approval_selected)
        bl.addWidget(self.approvals, 2)
        self.approval_detail = QTextBrowser()
        self.approval_detail.setMaximumHeight(120)
        bl.addWidget(self.approval_detail)
        self.layout_.addWidget(box, 3)

        tbox = QGroupBox(tr("tokens_title"))
        tl = QVBoxLayout(tbox)
        tbar = QHBoxLayout()
        self.btn_new = QPushButton(tr("btn_new_token"))
        self.btn_new.clicked.connect(self.new_token)
        self.btn_revoke = QPushButton(tr("btn_revoke_token"))
        self.btn_revoke.setObjectName("danger")
        self.btn_revoke.clicked.connect(self.revoke)
        tbar.addWidget(self.btn_new)
        tbar.addWidget(self.btn_revoke)
        tbar.addStretch(1)
        tl.addLayout(tbar)
        self.tokens = ro_table()
        tl.addWidget(self.tokens)
        self.layout_.addWidget(tbox, 2)
        self.cli_help = QTextBrowser()
        self.cli_help.setMaximumHeight(130)
        self.layout_.addWidget(self.cli_help)
        self.approval_rows, self.token_rows = [], []

    def refresh(self) -> None:
        self.approval_rows = self.ledger.list_approvals(self.status_filter.currentData())
        fill_table(self.approvals, [tr("col_id"), tr("col_status"), tr("col_requester"),
                                    tr("col_operation"), tr("col_requested"),
                                    tr("col_expires"), tr("col_decided_by")],
                   [[r["id"], tr(f"v_{r['status']}"), r.get("token_name", ""), r["operation"],
                     r["requested_at"], r["expires_at"], r["decided_by"] or ""]
                    for r in self.approval_rows])
        self.token_rows = self.ledger.list_tokens()
        fill_table(self.tokens, [tr("col_id"), tr("f_name"), tr("col_prefix"),
                                 tr("token_scopes"), tr("col_created"), tr("col_last_used"),
                                 tr("col_revoked")],
                   [[t["id"], t["name"], t["token_prefix"] + "…", ", ".join(t["scopes"]),
                     t["created_at"], t["last_used_at"] or "", t["revoked_at"] or ""]
                    for t in self.token_rows])
        exe = Path(sys.executable).with_name("AccountManagerCLI.exe")
        cli = f'"{exe}"' if getattr(sys, "frozen", False) else "python -m accountmanager.cli"
        self.cli_help.setPlainText(tr("cli_help", cli=cli, data=str(self.ledger.paths.root)))
        self._approval_selected()
        self.main.update_badges()

    def _selected_approval(self):
        i = self.approvals.currentRow()
        return self.approval_rows[i] if 0 <= i < len(self.approval_rows) else None

    def _approval_selected(self):
        r = self._selected_approval()
        pending = bool(r and r["status"] == "pending")
        self.btn_approve.setEnabled(pending)
        self.btn_deny.setEnabled(pending)
        self.approval_detail.setPlainText(
            "" if not r else f"{r['operation']}\nSHA-256: {r['op_hash']}\n" +
            json.dumps(r["params"], indent=2, ensure_ascii=False))

    def select_approval(self, rid: int) -> None:
        for i, r in enumerate(self.approval_rows):
            if r["id"] == rid:
                self.approvals.selectRow(i)

    def decide(self, approve: bool):
        r = self._selected_approval()
        if not r:
            return False
        text = tr("approval_confirm_text", verb=tr("btn_approve" if approve else "btn_deny"),
                  id=r["id"], requester=r.get("token_name", ""), operation=r["operation"],
                  params=json.dumps(r["params"], ensure_ascii=False)[:1500])
        if not ui.confirm(self, text, tr("approval_confirm_title")):
            return False
        ok, _ = ui.guarded(self, self.ledger.decide_approval, r["id"], approve)
        if ok:
            self.refresh()
            self.main.status(tr("msg_approved" if approve else "msg_denied", id=r["id"]))
            self.main.update_badges()
        return ok

    def new_token(self) -> TokenDialog:
        dlg = TokenDialog(self)
        dlg.open()
        self.main.last_dialog = dlg
        return dlg

    def show_token(self, res: dict) -> None:
        ui.info(self, tr("token_created", name=res["name"], token=res["token"]),
                tr("btn_new_token"))

    def revoke(self):
        i = self.tokens.currentRow()
        if not (0 <= i < len(self.token_rows)):
            return False
        t = self.token_rows[i]
        if t["revoked_at"] or not ui.confirm(self, tr("confirm_revoke", name=t["name"])):
            return False
        ok, _ = ui.guarded(self, self.ledger.revoke_token, t["id"])
        if ok:
            self.refresh()
        return ok


# ---------------------------------------------------------------- backup
class BackupPage(Page):
    page_key = "backup"

    def __init__(self, main):
        super().__init__(main)
        bar = QHBoxLayout()
        self.btn_create = QPushButton(tr("btn_backup_now"))
        self.btn_create.setObjectName("primary")
        self.btn_create.clicked.connect(self.create)
        self.btn_verify = QPushButton(tr("btn_verify"))
        self.btn_verify.clicked.connect(self.verify)
        self.btn_restore = QPushButton(tr("btn_restore"))
        self.btn_restore.setObjectName("danger")
        self.btn_restore.clicked.connect(self.restore)
        self.btn_restore_file = QPushButton(tr("btn_restore_file"))
        self.btn_restore_file.clicked.connect(self.restore_from_file)
        self.btn_open = QPushButton(tr("btn_open_folder"))
        self.btn_open.clicked.connect(lambda: open_path(str(self.ledger.paths.backups)))
        for b in (self.btn_create, self.btn_verify, self.btn_restore, self.btn_restore_file,
                  self.btn_open):
            bar.addWidget(b)
        bar.addStretch(1)
        self.layout_.addLayout(bar)
        self.info = QLabel("")
        self.info.setObjectName("muted")
        self.info.setWordWrap(True)
        self.layout_.addWidget(self.info)
        self.table = ro_table()
        self.table.itemSelectionChanged.connect(self._sel)
        self.layout_.addWidget(self.table, 1)
        self.rows = []

    def refresh(self) -> None:
        self.rows = backup.list_backups(self.ledger)
        fill_table(self.table, [tr("col_file"), tr("col_created"), tr("col_reason"),
                                tr("col_size"), tr("col_counts")],
                   [[r["file"], r.get("created_at", ""), tr(f"v_{r.get('reason', 'manual')}"),
                     f"{r['size'] / 1024:.0f} KB",
                     ", ".join(f"{tr('ent_' + k)} {v}" for k, v in r.get("counts", {}).items()
                               if k in ("accounts", "transactions"))] for r in self.rows])
        s = self.ledger.settings()
        self.info.setText(tr("backup_info", folder=str(self.ledger.paths.backups),
                             auto=tr("v_yes") if s["auto_backup_enabled"] else tr("v_no"),
                             hours=s["auto_backup_hours"], keep=s["backup_retention"],
                             last=s["last_backup_at"] or "-"))
        self._sel()

    def _selected(self):
        i = self.table.currentRow()
        return self.rows[i] if 0 <= i < len(self.rows) else None

    def _sel(self):
        has = self._selected() is not None
        self.btn_verify.setEnabled(has)
        self.btn_restore.setEnabled(has)

    def create(self):
        ok, res = ui.guarded(self, backup.create_backup, self.ledger)
        if ok:
            self.refresh()
            self.main.status(tr("msg_backup_created", file=res["file"]))
        return res if ok else None

    def verify(self):
        r = self._selected()
        if not r:
            return None
        res = backup.verify_backup(r["path"])
        if res["ok"]:
            ui.info(self, tr("backup_verified", file=r["file"], sha=res["sha256"][:16]))
        else:
            ui.error(self, tr("err_backup_invalid", file=r["file"], reason=res.get("error")))
        return res

    def restore(self, path: str | None = None):
        if path is None:
            r = self._selected()
            if not r:
                return None
            path = r["path"]
        if not ui.confirm(self, tr("confirm_restore", file=Path(path).name)):
            return None
        ok, res = ui.guarded(self, backup.restore_backup, self.ledger, path)
        if ok:
            self.main.after_restore()
            ui.info(self, tr("restore_done", file=res["restored"], safety=res["safety_backup"]))
        return res if ok else None

    def restore_from_file(self):
        path = ui.open_file(self, tr("btn_restore_file"), "SQLite (*.db)")
        return self.restore(path) if path else None


# ---------------------------------------------------------------- import/export
class ImportExportPage(Page):
    page_key = "import_export"

    def __init__(self, main):
        super().__init__(main)
        ex = QGroupBox(tr("export_title"))
        el = QVBoxLayout(ex)
        self.entity_boxes = {}
        grid = QHBoxLayout()
        for e in IO_ENTITIES:
            cb = QCheckBox(tr(f"ent_{e}"))
            cb.setChecked(True)
            self.entity_boxes[e] = cb
            grid.addWidget(cb)
        grid.addStretch(1)
        el.addLayout(grid)
        eb = QHBoxLayout()
        self.export_buttons = {}
        for fmt in io_formats.FORMATS:
            b = QPushButton(tr("btn_export_fmt", fmt=fmt.upper()))
            b.clicked.connect(lambda _=False, f=fmt: self.export(f))
            self.export_buttons[fmt] = b
            eb.addWidget(b)
        eb.addStretch(1)
        el.addLayout(eb)
        note = QLabel(tr("export_note"))
        note.setObjectName("muted")
        note.setWordWrap(True)
        el.addWidget(note)
        self.layout_.addWidget(ex)

        im = QGroupBox(tr("import_title"))
        il = QVBoxLayout(im)
        ib = QHBoxLayout()
        self.import_entity = QComboBox()
        self.import_entity.addItem(tr("import_auto_entity"), None)
        for e in IO_ENTITIES:
            self.import_entity.addItem(tr(f"ent_{e}"), e)
        ib.addWidget(QLabel(tr("import_entity")))
        ib.addWidget(self.import_entity)
        self.btn_import = QPushButton(tr("btn_import_file"))
        self.btn_import.setObjectName("primary")
        self.btn_import.clicked.connect(lambda: self.import_file())
        ib.addWidget(self.btn_import)
        ib.addStretch(1)
        il.addLayout(ib)
        n2 = QLabel(tr("import_note"))
        n2.setObjectName("muted")
        n2.setWordWrap(True)
        il.addWidget(n2)
        self.layout_.addWidget(im)
        self.log = QTextBrowser()
        self.layout_.addWidget(self.log, 1)

    def refresh(self) -> None:
        pass

    def selected_entities(self):
        return [e for e, cb in self.entity_boxes.items() if cb.isChecked()]

    def export(self, fmt: str, path: str | None = None):
        ents = self.selected_entities()
        if not ents:
            ui.error(self, tr("err_select_entity"))
            return None
        stamp = date.today().isoformat()
        if path is None:
            if fmt == "csv" and len(ents) > 1:
                path = ui.pick_dir(self, tr("btn_export_fmt", fmt="CSV"),
                                   str(self.ledger.paths.exports))
            else:
                name = f"{ents[0]}-{stamp}.csv" if fmt == "csv" else \
                    f"accountmanager-{stamp}.{fmt}"
                path = ui.save_file(self, tr("btn_export_fmt", fmt=fmt.upper()),
                                    str(self.ledger.paths.exports / name),
                                    f"{fmt.upper()} (*.{fmt})")
        if not path:
            return None
        ok, res = ui.guarded(self, io_formats.export_data, self.ledger, path, fmt, ents)
        if ok:
            self.log.append(tr("export_done", files=", ".join(res["files"]),
                               counts=json.dumps(res["counts"], ensure_ascii=False)))
            self.main.status(tr("msg_exported", file=path))
        return res if ok else None

    def import_file(self, path: str | None = None):
        path = path or ui.open_file(self, tr("btn_import_file"),
                                    "Data (*.csv *.xlsx *.json)")
        if not path:
            return None
        fmt = Path(path).suffix.lower().lstrip(".")
        if not ui.confirm(self, tr("confirm_import", file=Path(path).name)):
            return None
        ok, res = ui.guarded(self, io_formats.import_data, self.ledger, path, fmt,
                             self.import_entity.currentData())
        if ok:
            lines = [f"{tr('ent_' + e)}: {tr('import_counts', **v)}"
                     for e, v in res["summary"].items()]
            self.log.append(tr("import_done", file=res["file"]) + "\n" + "\n".join(lines))
            self.changed()
            ui.info(self, tr("import_done", file=res["file"]) + "\n" + "\n".join(lines))
        return res if ok else None


# ---------------------------------------------------------------- settings
class CurrenciesPage(EntityPage):
    page_key = "currencies"
    entity = "currencies"
    columns = ["code", "name", "symbol", "decimals", "approval_threshold", "active"]

    def inline_editable(self, row, field):
        return field.name != "code"


class RatesPage(EntityPage):
    page_key = "exchange_rates"
    entity = "exchange_rates"
    columns = ["from_currency", "to_currency", "rate", "as_of", "notes"]
    filters = ["from_currency", "to_currency"]

    def dialog_defaults(self):
        return {"as_of": date.today().isoformat()}


class SettingsPage(Page):
    page_key = "settings"

    def __init__(self, main):
        super().__init__(main)
        tabs = QTabWidget()
        self.tabs = tabs
        self.layout_.addWidget(tabs, 1)
        gen = QWidget()
        form = QFormLayout(gen)
        s = self.ledger.settings()
        self.language = QComboBox()
        self.language.addItem("ไทย", "th")
        self.language.addItem("English", "en")
        self.language.setCurrentIndex(self.language.findData(s["language"]))
        self.theme = QComboBox()
        self.theme.addItem(tr("v_light"), "light")
        self.theme.addItem(tr("v_dark"), "dark")
        self.theme.setCurrentIndex(self.theme.findData(s["theme"]))
        self.base = QComboBox()
        for code in sorted(self.ledger.currency_map()):
            self.base.addItem(code, code)
        self.base.setCurrentIndex(self.base.findData(s["base_currency"]))
        form.addRow(tr("set_language"), self.language)
        form.addRow(tr("set_theme"), self.theme)
        form.addRow(tr("set_base_currency"), self.base)
        base_note = QLabel(tr("set_base_note"))
        base_note.setObjectName("muted")
        base_note.setWordWrap(True)
        form.addRow(base_note)
        self.auto_backup = QCheckBox(tr("set_auto_backup"))
        self.auto_backup.setChecked(bool(s["auto_backup_enabled"]))
        self.backup_hours = QSpinBox()
        self.backup_hours.setRange(1, 24 * 365)
        self.backup_hours.setValue(int(s["auto_backup_hours"]))
        self.retention = QSpinBox()
        self.retention.setRange(1, 1000)
        self.retention.setValue(int(s["backup_retention"]))
        form.addRow(self.auto_backup)
        form.addRow(tr("set_backup_hours"), self.backup_hours)
        form.addRow(tr("set_backup_retention"), self.retention)
        self.clip = QSpinBox()
        self.clip.setRange(1, 600)
        self.clip.setValue(int(s["clipboard_clear_seconds"]))
        self.expiry = QSpinBox()
        self.expiry.setRange(1, 24 * 30)
        self.expiry.setValue(int(s["approval_expiry_hours"]))
        self.cli_confirm = QCheckBox(tr("set_cli_confirm"))
        self.cli_confirm.setChecked(bool(s["cli_owner_confirm"]))
        form.addRow(tr("set_clipboard"), self.clip)
        form.addRow(tr("set_approval_expiry"), self.expiry)
        form.addRow(self.cli_confirm)
        self.btn_save = QPushButton(tr("btn_save"))
        self.btn_save.setObjectName("primary")
        self.btn_save.clicked.connect(self.save)
        form.addRow(self.btn_save)
        self.about = QLabel("")
        self.about.setObjectName("muted")
        self.about.setWordWrap(True)
        self.about.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        form.addRow(self.about)
        tabs.addTab(gen, tr("tab_general"))
        self.currencies = CurrenciesPage(main)
        tabs.addTab(self.currencies, tr("nav_currencies"))
        self.rates = RatesPage(main)
        tabs.addTab(self.rates, tr("nav_exchange_rates"))
        self.categories = None
        from .records import CategoriesPage
        self.categories = CategoriesPage(main)
        tabs.addTab(self.categories, tr("nav_categories"))

    def refresh(self) -> None:
        from ...version import __version__
        self.currencies.refresh()
        self.rates.refresh()
        self.categories.refresh()
        self.about.setText(tr("about_text", version=__version__,
                              data=str(self.ledger.paths.root),
                              vault=self.ledger.secrets.backend_name(),
                              user=self.ledger.actor.id))

    def save(self) -> bool:
        values = {"language": self.language.currentData(), "theme": self.theme.currentData(),
                  "base_currency": self.base.currentData(),
                  "auto_backup_enabled": self.auto_backup.isChecked(),
                  "auto_backup_hours": self.backup_hours.value(),
                  "backup_retention": self.retention.value(),
                  "clipboard_clear_seconds": self.clip.value(),
                  "approval_expiry_hours": self.expiry.value(),
                  "cli_owner_confirm": self.cli_confirm.isChecked()}
        current = self.ledger.settings()
        if current["cli_owner_confirm"] and not values["cli_owner_confirm"]:
            if not ui.confirm(self, tr("confirm_disable_cli_confirm")):
                return False
        relayout = values["language"] != current["language"] or \
            values["theme"] != current["theme"]
        for k, v in values.items():
            if current.get(k) != v:
                ok, _ = ui.guarded(self, self.ledger.set_setting, k, v)
                if not ok:
                    return False
        self.main.status(tr("msg_settings_saved"))
        if relayout:
            self.main.apply_preferences(rebuild=True)
        return True
