"""Editable, sortable record tables bound to the Ledger."""

from __future__ import annotations

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QSortFilterProxyModel, Qt
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import QComboBox, QStyledItemDelegate

from ..entities import ENTITIES, Field
from ..i18n import tr
from ..money import format_amount

SORT_ROLE = Qt.ItemDataRole.UserRole + 1
ROW_ROLE = Qt.ItemDataRole.UserRole + 2


class Column:
    def __init__(self, key: str, label: str, kind: str = "text", field: Field | None = None,
                 currency_key: str | None = None):
        self.key, self.label, self.kind, self.field = key, label, kind, field
        self.currency_key = currency_key


def columns_for(entity: str, keys: list[str]) -> list[Column]:
    ent = ENTITIES[entity]
    cols = []
    for k in keys:
        try:
            f = ent.f(k)
        except KeyError:
            f = None
        if f is not None:
            cur = None
            if f.kind == "money":
                src = f.currency_from
                cur = {"account_id": "currency", "to_account_id": "to_currency"}.get(src, src)
            key = f"{f.io_name}_name" if f.kind == "ref" else f.name
            cols.append(Column(key, tr(f.label_key), f.kind, f, cur))
        else:
            kind = "money" if k in ("balance", "spent", "remaining", "difference") else (
                "percent" if k == "used_percent" else ("status" if k == "status" else "text"))
            cur = "currency" if kind == "money" else None
            cols.append(Column(k, tr(f"col_{k}"), kind, None, cur))
    return cols


class RecordModel(QAbstractTableModel):
    def __init__(self, page, columns: list[Column]):
        super().__init__()
        self.page = page
        self.columns = columns
        self.rows: list[dict] = []
        self.colors = {"pos": "#15803d", "neg": "#b91c1c", "warn": "#b45309"}

    def set_rows(self, rows: list[dict]) -> None:
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):  # noqa: N802
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):  # noqa: N802
        return len(self.columns)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):  # noqa: N802
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return self.columns[section].label
        return None

    def _currency(self, row, col):
        return row.get(col.currency_key) if col.currency_key else None

    def display(self, row: dict, col: Column):
        v = row.get(col.key)
        k = col.kind
        if k == "money":
            code = self._currency(row, col)
            if v is None or v == "":
                return ""
            cur = self.page.ledger.currency_map().get(code)
            return format_amount(v, cur["decimals"], code="") if cur else str(v)
        if k == "bool":
            return tr("v_yes") if v else tr("v_no")
        if k in ("choice", "status") and v:
            return tr(f"v_{v}")
        if k == "percent":
            return f"{v}%"
        return "" if v is None else str(v)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row = self.rows[index.row()]
        col = self.columns[index.column()]
        if role == Qt.ItemDataRole.DisplayRole:
            return self.display(row, col)
        if role == Qt.ItemDataRole.EditRole:
            f = col.field
            if f is None:
                return self.display(row, col)
            v = row.get(f.name)
            if f.kind == "money":
                code = self._currency(row, col)
                return self.page.ledger.plain(v, code) if v is not None and code else ""
            return v
        if role == SORT_ROLE:
            v = row.get(col.key)
            if col.field is not None and col.field.kind == "ref":
                v = row.get(col.key) or ""
            return v if v is not None else ""
        if role == ROW_ROLE:
            return row
        if role == Qt.ItemDataRole.TextAlignmentRole and col.kind in ("money", "percent", "int"):
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if role == Qt.ItemDataRole.ForegroundRole:
            v = row.get(col.key)
            if col.kind == "money" and isinstance(v, int) and v < 0:
                return QBrush(QColor(self.colors["neg"]))
            if col.kind == "status":
                c = {"over": "neg", "warning": "warn", "ok": "pos"}.get(v)
                if c:
                    return QBrush(QColor(self.colors[c]))
            if col.key == "kind" and v in ("income", "expense"):
                return QBrush(QColor(self.colors["pos" if v == "income" else "neg"]))
        if role == Qt.ItemDataRole.ToolTipRole and col.kind in ("text", "longtext"):
            v = row.get(col.key)
            return str(v) if v and len(str(v)) > 30 else None
        return None

    def flags(self, index):
        base = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        col = self.columns[index.column()]
        f = col.field
        if f is not None and f.editable and f.inline and f.kind != "longtext" and \
                self.page.inline_editable(self.rows[index.row()], f):
            return base | Qt.ItemFlag.ItemIsEditable
        return base

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole):  # noqa: N802
        if role != Qt.ItemDataRole.EditRole or not index.isValid():
            return False
        col = self.columns[index.column()]
        row = self.rows[index.row()]
        if col.field is None:
            return False
        return self.page.inline_update(row, col.field, value)


class InlineDelegate(QStyledItemDelegate):
    """Combo boxes for choice/ref/currency/bool cells."""

    def __init__(self, page):
        super().__init__(page)
        self.page = page

    def _field(self, index):
        model = index.model()
        src = model.mapToSource(index) if hasattr(model, "mapToSource") else index
        return self.page.model.columns[src.column()].field, self.page.model.rows[src.row()]

    def createEditor(self, parent, option, index):  # noqa: N802
        f, row = self._field(index)
        if f is None or f.kind not in ("choice", "ref", "currency", "bool"):
            return super().createEditor(parent, option, index)
        cb = QComboBox(parent)
        if f.kind == "choice":
            for c in f.choices:
                cb.addItem(tr(f"v_{c}"), c)
        elif f.kind == "bool":
            cb.addItem(tr("v_yes"), True)
            cb.addItem(tr("v_no"), False)
        elif f.kind == "currency":
            for code in sorted(self.page.ledger.currency_map()):
                cb.addItem(code, code)
        else:
            from .forms import fill_ref_combo
            filters = {}
            if f.ref == "categories" and row.get("kind") in ("income", "expense"):
                filters = {"kind": row["kind"]}
            elif f.ref == "categories":
                filters = {"kind": "expense"}
            fill_ref_combo(cb, self.page.ledger, f.ref, f.required, filters=filters,
                           current=row.get(f.name))
        return cb

    def setEditorData(self, editor, index):  # noqa: N802
        if isinstance(editor, QComboBox):
            f, row = self._field(index)
            v = row.get(f.name)
            if f.kind == "bool":
                v = bool(v)
            i = editor.findData(v)
            if i >= 0:
                editor.setCurrentIndex(i)
            return
        super().setEditorData(editor, index)

    def setModelData(self, editor, model, index):  # noqa: N802
        if isinstance(editor, QComboBox):
            model.setData(index, editor.currentData(), Qt.ItemDataRole.EditRole)
            return
        super().setModelData(editor, model, index)


class SortProxy(QSortFilterProxyModel):
    def __init__(self):
        super().__init__()
        self.setSortRole(SORT_ROLE)

    def lessThan(self, left, right):  # noqa: N802
        a, b = left.data(SORT_ROLE), right.data(SORT_ROLE)
        try:
            return a < b
        except TypeError:
            return str(a) < str(b)
