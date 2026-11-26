"""Generic record page: search, filters, editable table, add/edit/delete."""

from __future__ import annotations

from PySide6.QtCore import QDate, QTimer
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDateEdit, QHBoxLayout,
                               QHeaderView, QLabel, QLineEdit, QPushButton, QTableView,
                               QVBoxLayout, QWidget)

from ...entities import ENTITIES
from ...errors import AppError, ApprovalRequired
from ...i18n import tr
from ...money import CurrencyTotals, format_amount
from .. import ui
from ..forms import RecordDialog, fill_ref_combo
from ..table import ROW_ROLE, InlineDelegate, RecordModel, SortProxy, columns_for


class Page(QWidget):
    """Base for all pages."""

    page_key = ""

    def __init__(self, main):
        super().__init__()
        self.main = main
        self.ledger = main.ledger
        self.layout_ = QVBoxLayout(self)
        self.layout_.setContentsMargins(18, 14, 18, 14)
        self.title = QLabel(tr(f"nav_{self.page_key}"))
        self.title.setObjectName("title")
        self.layout_.addWidget(self.title)

    def refresh(self) -> None:  # pragma: no cover - overridden
        pass

    def changed(self) -> None:
        """Data changed through this page."""
        self.main.data_changed(self)


class EntityPage(Page):
    entity = ""
    columns: list[str] = []
    fixed: dict = {}          # values forced on new records and used as filters
    filters: list[str] = []   # filter controls to show
    totals_key: str | None = None

    def __init__(self, main):
        super().__init__(main)
        self.ent = ENTITIES[self.entity]
        bar = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("search_placeholder"))
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.refresh)
        bar.addWidget(self.search, 2)
        self.filter_widgets: dict[str, QWidget] = {}
        for key in self.filters:
            w = self._make_filter(key)
            self.filter_widgets[key] = w
            bar.addWidget(w)
        self.layout_.addLayout(bar)

        actions = QHBoxLayout()
        self.btn_add = QPushButton(tr("btn_add"))
        self.btn_add.setObjectName("primary")
        self.btn_add.clicked.connect(self.add_record)
        self.btn_edit = QPushButton(tr("btn_edit"))
        self.btn_edit.clicked.connect(self.edit_record)
        self.btn_delete = QPushButton(tr("btn_delete"))
        self.btn_delete.setObjectName("danger")
        self.btn_delete.clicked.connect(self.delete_record)
        self.btn_refresh = QPushButton(tr("btn_refresh"))
        self.btn_refresh.clicked.connect(self.refresh)
        for b in (self.btn_add, self.btn_edit, self.btn_delete):
            actions.addWidget(b)
        for b in self.extra_buttons():
            actions.addWidget(b)
        actions.addStretch(1)
        actions.addWidget(self.btn_refresh)
        self.layout_.addLayout(actions)

        self.model = RecordModel(self, columns_for(self.entity, self.columns))
        self.proxy = SortProxy()
        self.proxy.setSourceModel(self.model)
        self.table = QTableView()
        self.table.setModel(self.proxy)
        self.table.setSortingEnabled(True)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked |
                                   QAbstractItemView.EditTrigger.EditKeyPressed |
                                   QAbstractItemView.EditTrigger.SelectedClicked)
        self.table.setItemDelegate(InlineDelegate(self))
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.selectionModel().selectionChanged.connect(self._sel_changed)
        self.layout_.addWidget(self.table, 1)
        hint = QLabel(tr("inline_edit_hint"))
        hint.setObjectName("muted")
        self.footer = QLabel("")
        self.footer.setObjectName("muted")
        foot = QHBoxLayout()
        foot.addWidget(self.footer, 1)
        foot.addWidget(hint)
        self.layout_.addLayout(foot)
        self._sel_changed()

    # filters --------------------------------------------------------------
    def _make_filter(self, key: str) -> QWidget:
        if key in ("date_from", "date_to"):
            w = QDateEdit()
            w.setCalendarPopup(True)
            w.setDisplayFormat("yyyy-MM-dd")
            w.setSpecialValueText(tr("filter_" + key))
            w.setMinimumDate(QDate(1900, 1, 1))
            w.setDate(w.minimumDate())
            w.dateChanged.connect(self.refresh)
            w.setToolTip(tr("filter_" + key))
            return w
        if key == "archived":
            w = QCheckBox(tr("filter_show_archived"))
            w.toggled.connect(self.refresh)
            return w
        w = QComboBox()
        w.addItem(tr("filter_all", what=tr(f"f_{key.replace('_id', '')}")), None)
        f = self.ent.f(key)
        if f.kind == "choice":
            for c in f.choices:
                w.addItem(tr(f"v_{c}"), c)
        elif f.kind == "currency":
            for code in sorted(self.ledger.currency_map()):
                w.addItem(code, code)
        elif f.kind == "bool":
            w.addItem(tr("v_yes"), True)
            w.addItem(tr("v_no"), False)
        elif f.kind == "ref":
            fill_ref_combo(w, self.ledger, f.ref, True)
            w.insertItem(0, tr("filter_all", what=tr(f.label_key)), None)
            w.setCurrentIndex(0)
        elif f.kind == "text":
            values = sorted({r[f.name] for r in self.ledger.list(self.entity) if r[f.name]})
            for v in values:
                w.addItem(v, v)
        w.currentIndexChanged.connect(self.refresh)
        return w

    def reload_filter_options(self) -> None:
        """Refill reference/text filter lists (records may have been added)."""
        for key, w in self.filter_widgets.items():
            if not isinstance(w, QComboBox):
                continue
            try:
                f = self.ent.f(key)
            except KeyError:
                continue
            if f.kind not in ("ref", "text", "currency"):
                continue
            cur = w.currentData()
            if f.kind == "ref":
                fill_ref_combo(w, self.ledger, f.ref, True)  # re-enables signals at the end
            w.blockSignals(True)
            if f.kind != "ref":
                w.clear()
                if f.kind == "currency":
                    values = sorted(self.ledger.currency_map())
                else:
                    values = sorted({r[f.name] for r in self.ledger.list(self.entity)
                                     if r[f.name]})
                for v in values:
                    w.addItem(v, v)
            w.insertItem(0, tr("filter_all", what=tr(f.label_key)), None)
            idx = w.findData(cur) if cur is not None else 0
            w.setCurrentIndex(idx if idx >= 0 else 0)
            w.blockSignals(False)

    def current_filters(self) -> dict:
        out = dict(self.fixed)
        for key, w in self.filter_widgets.items():
            if isinstance(w, QDateEdit):
                if w.date() != w.minimumDate():
                    out[key] = w.date().toString("yyyy-MM-dd")
            elif isinstance(w, QCheckBox):
                if not w.isChecked():
                    out["archived"] = False
            else:
                v = w.currentData()
                if v is not None:
                    out["any_account_id" if key == "account_id" and
                        self.entity == "transactions" else key] = v
        return out

    # data -----------------------------------------------------------------
    def refresh(self) -> None:
        self.reload_filter_options()
        ok, rows = ui.guarded(self, self.ledger.list, self.entity, self.search.text().strip(),
                              self.current_filters())
        if not ok:
            return
        self.model.set_rows(rows)
        self.table.resizeColumnsToContents()
        for i in range(self.model.columnCount()):
            if self.table.columnWidth(i) > 280:
                self.table.setColumnWidth(i, 280)
        self.footer.setText(self.footer_text(rows))
        self._sel_changed()

    def footer_text(self, rows: list[dict]) -> str:
        text = tr("rows_count", count=len(rows))
        if self.totals_key:
            t = CurrencyTotals()
            for r in rows:
                t.add(r["currency"], self.total_value(r))
            cm = self.ledger.currency_map()
            parts = [format_amount(v, cm[c]["decimals"], code=c) for c, v in t.as_dict().items()]
            if parts:
                text += "   |   " + tr("totals") + ": " + "   ".join(parts)
        return text

    def total_value(self, row: dict) -> int:
        return row.get(self.totals_key) or 0

    def selected(self) -> dict | None:
        idx = self.table.selectionModel().selectedRows()
        if not idx:
            return None
        return self.proxy.data(idx[0], ROW_ROLE)

    def select_id(self, rid: int) -> None:
        for r in range(self.proxy.rowCount()):
            row = self.proxy.data(self.proxy.index(r, 0), ROW_ROLE)
            if row["id"] == rid:
                self.table.selectRow(r)
                return

    def _sel_changed(self, *_):
        has = self.selected() is not None
        self.btn_edit.setEnabled(has)
        self.btn_delete.setEnabled(has)
        self.selection_changed(self.selected())

    def selection_changed(self, row: dict | None) -> None:
        pass

    def extra_buttons(self) -> list[QPushButton]:
        return []

    def inline_editable(self, row: dict, field) -> bool:
        return True

    # actions --------------------------------------------------------------
    def dialog_defaults(self) -> dict:
        return {}

    def open_dialog(self, record: dict | None) -> RecordDialog:
        dlg = RecordDialog(self.ledger, self.entity, record, self, fixed=dict(self.fixed),
                           defaults=self.dialog_defaults() if record is None else None)
        dlg.saved.connect(self._saved)
        dlg.open()
        self.main.last_dialog = dlg
        return dlg

    def _saved(self, rid: int) -> None:
        self.changed()
        self.refresh()
        self.select_id(rid)
        self.main.status(tr("msg_saved"))

    def add_record(self) -> RecordDialog:
        return self.open_dialog(None)

    def edit_record(self) -> RecordDialog | None:
        row = self.selected()
        if row is None:
            return None
        ok, fresh = ui.guarded(self, self.ledger.get, self.entity, row["id"])
        return self.open_dialog(fresh) if ok else None

    def delete_record(self) -> bool:
        row = self.selected()
        if row is None:
            return False
        name = row.get(self.ent.display) or row["id"]
        if not ui.confirm(self, tr("confirm_delete", entity=tr(self.ent.label_key), name=name)):
            return False
        ok, _ = ui.guarded(self, self.ledger.delete, self.entity, row["id"])
        if ok:
            self.changed()
            self.refresh()
            self.main.status(tr("msg_deleted"))
        return ok

    def inline_update(self, row: dict, field, value) -> bool:
        key = field.name if field.kind == "ref" else field.io_name
        try:
            self.ledger.update(self.entity, row["id"], {key: value})
        except ApprovalRequired as exc:
            ui.info(self, exc.message())
            return False
        except AppError as exc:
            ui.error(self, exc.message())
            return False
        self.changed()
        rid = row["id"]

        def later():
            self.refresh()
            self.select_id(rid)
        # the model must not be reset while the view is still committing the edit
        QTimer.singleShot(0, later)
        self.main.status(tr("msg_saved"))
        return True
