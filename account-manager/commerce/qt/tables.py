"""Read-only record tables shared by the desktop apps."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractItemView, QTableWidget, QTableWidgetItem

from commerce.pricing import fmt


def fill_table(table: QTableWidget, headers: list[str], rows: list[list], ids: list,
               money_cols: set[int] = frozenset()) -> None:
    table.setSortingEnabled(False)
    table.clear()
    table.setColumnCount(len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.setRowCount(len(rows))
    for r, (row, rid) in enumerate(zip(rows, ids)):
        for c, v in enumerate(row):
            it = QTableWidgetItem("" if v is None else str(v))
            it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
            if c == 0:
                it.setData(Qt.ItemDataRole.UserRole, rid)
            if c in money_cols:
                it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            table.setItem(r, c, it)
    table.resizeColumnsToContents()
    table.horizontalHeader().setStretchLastSection(True)
    table.setSortingEnabled(True)


def make_table(name: str) -> QTableWidget:
    t = QTableWidget()
    t.setObjectName(name)
    t.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    t.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    t.setAlternatingRowColors(True)
    t.verticalHeader().setVisible(False)
    return t


def selected_id(table: QTableWidget):
    r = table.currentRow()
    if r < 0:
        return None
    it = table.item(r, 0)
    return it.data(Qt.ItemDataRole.UserRole) if it else None


def per_currency(ds, d: dict) -> str:
    return ", ".join(fmt(v, ds.decimals(k), k) for k, v in sorted(d.items())) or "-"
