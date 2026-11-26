"""Record editor dialogs generated from the entity specification."""

from __future__ import annotations

from datetime import date

from PySide6.QtCore import QDate, Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDateEdit, QDialog, QDialogButtonBox,
                               QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit,
                               QSpinBox, QVBoxLayout, QWidget)

from ..entities import ENTITIES, Field
from ..errors import AppError, ApprovalRequired
from ..i18n import tr


def choice_label(value: str) -> str:
    return tr(f"v_{value}")


def fill_ref_combo(combo: QComboBox, ledger, ref: str, required: bool, filters=None,
                   current=None) -> None:
    combo.blockSignals(True)
    combo.clear()
    if not required:
        combo.addItem(tr("none_option"), None)
    ent = ENTITIES[ref]
    rows = ledger.list(ref, filters=filters or {})
    for r in rows:
        if r.get("archived") and r["id"] != current:
            continue
        label = str(r[ent.display])
        if ref == "accounts":
            label = f"{r['name']} ({r['currency']})"
        combo.addItem(label, r["id"])
    if current is not None:
        idx = combo.findData(current)
        if idx >= 0:
            combo.setCurrentIndex(idx)
    combo.blockSignals(False)


class FieldWidget(QWidget):
    changed = Signal()

    def __init__(self, ledger, f: Field, value=None, parent=None):
        super().__init__(parent)
        self.ledger, self.f = ledger, f
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.suffix = None
        k = f.kind
        if k == "longtext":
            w = QPlainTextEdit()
            w.setFixedHeight(70)
            w.setPlainText(value or "")
            w.textChanged.connect(self.changed)
        elif k == "bool":
            w = QCheckBox()
            w.setChecked(bool(value if value is not None else f.default))
            w.toggled.connect(self.changed)
        elif k == "int":
            w = QSpinBox()
            w.setRange(f.min_value if f.min_value is not None else -10**9,
                       f.max_value if f.max_value is not None else 10**9)
            w.setValue(int(value if value is not None else (f.default or 0)))
            w.valueChanged.connect(self.changed)
        elif k == "choice":
            w = QComboBox()
            for c in f.choices:
                w.addItem(choice_label(c), c)
            cur = value or f.default
            if cur:
                w.setCurrentIndex(max(0, w.findData(cur)))
            w.currentIndexChanged.connect(self.changed)
        elif k == "currency":
            w = QComboBox()
            for code, c in sorted(ledger.currency_map().items()):
                if c["active"] or code == value:
                    w.addItem(f"{code} - {c['name']}", code)
            cur = value or ledger.get_setting("base_currency") or f.default
            idx = w.findData(cur)
            w.setCurrentIndex(idx if idx >= 0 else 0)
            w.currentIndexChanged.connect(self.changed)
        elif k == "ref":
            w = QComboBox()
            fill_ref_combo(w, ledger, f.ref, f.required, current=value)
            w.currentIndexChanged.connect(self.changed)
        elif k == "date" and f.required:
            w = QDateEdit()
            w.setCalendarPopup(True)
            w.setDisplayFormat("yyyy-MM-dd")
            d = date.fromisoformat(value) if value else date.today()
            w.setDate(QDate(d.year, d.month, d.day))
            w.dateChanged.connect(self.changed)
        else:
            w = QLineEdit()
            w.setText("" if value is None else str(value))
            if k == "money":
                w.setPlaceholderText("0.00")
            elif k == "date":
                w.setPlaceholderText("YYYY-MM-DD")
            elif k == "rate":
                w.setPlaceholderText("1.0")
            w.textChanged.connect(self.changed)
        self.w = w
        lay.addWidget(w, 1)
        if k == "money":
            self.suffix = QLabel("")
            self.suffix.setObjectName("muted")
            lay.addWidget(self.suffix)

    def value(self):
        w, k = self.w, self.f.kind
        if isinstance(w, QPlainTextEdit):
            return w.toPlainText()
        if isinstance(w, QCheckBox):
            return w.isChecked()
        if isinstance(w, QSpinBox):
            return w.value()
        if isinstance(w, QComboBox):
            return w.currentData()
        if isinstance(w, QDateEdit):
            return w.date().toString("yyyy-MM-dd")
        return w.text().strip()

    def set_value(self, v) -> None:
        w = self.w
        if isinstance(w, QPlainTextEdit):
            w.setPlainText(v or "")
        elif isinstance(w, QCheckBox):
            w.setChecked(bool(v))
        elif isinstance(w, QSpinBox):
            w.setValue(int(v))
        elif isinstance(w, QComboBox):
            idx = w.findData(v)
            if idx >= 0:
                w.setCurrentIndex(idx)
        elif isinstance(w, QDateEdit):
            d = date.fromisoformat(v)
            w.setDate(QDate(d.year, d.month, d.day))
        else:
            w.setText("" if v is None else str(v))


class RecordDialog(QDialog):
    """Create or edit one record. Stays open and shows the error on failure."""

    saved = Signal(int)

    def __init__(self, ledger, entity: str, record: dict | None = None, parent=None,
                 fixed: dict | None = None, defaults: dict | None = None):
        super().__init__(parent)
        self.ledger, self.ent, self.record = ledger, ENTITIES[entity], record
        self.fixed = fixed or {}
        self.setWindowTitle(tr("dlg_edit_title" if record else "dlg_new_title",
                               entity=tr(self.ent.label_key)))
        self.setMinimumWidth(460)
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.form = form
        self.widgets: dict[str, FieldWidget] = {}
        self.rows: dict[str, QLabel] = {}
        defaults = defaults or {}
        for f in self.ent.fields:
            if not f.editable or f.name in self.fixed or f.io_name in self.fixed:
                continue
            v = self._initial(f, record, defaults)
            fw = FieldWidget(ledger, f, v, self)
            fw.setObjectName(f"field_{f.io_name}")
            fw.changed.connect(self._on_change)
            label = QLabel(tr(f.label_key) + (" *" if f.required else ""))
            form.addRow(label, fw)
            self.widgets[f.io_name] = fw
            self.rows[f.io_name] = label
        self.secret = None
        if self.ent.name == "credentials":
            self.secret = QLineEdit()
            self.secret.setObjectName("field_secret")
            self.secret.setEchoMode(QLineEdit.EchoMode.Password)
            self.secret.setPlaceholderText(tr("secret_placeholder_keep" if record and
                                              record.get("has_secret") else
                                              "secret_placeholder"))
            form.addRow(QLabel(tr("f_secret")), self.secret)
            note = QLabel(tr("secret_vault_note"))
            note.setObjectName("muted")
            note.setWordWrap(True)
            form.addRow(note)
        lay.addLayout(form)
        self.error = QLabel("")
        self.error.setObjectName("errorLabel")
        self.error.setWordWrap(True)
        lay.addWidget(self.error)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Save |
                              QDialogButtonBox.StandardButton.Cancel)
        bb.button(QDialogButtonBox.StandardButton.Save).setText(tr("btn_save"))
        bb.button(QDialogButtonBox.StandardButton.Cancel).setText(tr("btn_cancel"))
        bb.accepted.connect(self.save)
        bb.rejected.connect(self.reject)
        self.buttons = bb
        lay.addWidget(bb)
        self._on_change()

    def _initial(self, f: Field, record, defaults):
        if f.io_name in defaults:
            return defaults[f.io_name]
        if record is None:
            return None
        v = record.get(f.name)
        if f.kind == "money":
            if v is None:
                return ""
            code = self.ledger._money_currency(f, record)
            return self.ledger.plain(v, code) if code else str(v)
        return v

    # dynamic behaviour --------------------------------------------------
    def _on_change(self) -> None:
        name = self.ent.name
        if name == "transactions":
            kind = self.fixed.get("kind") or self.widgets["kind"].value()
            transfer = kind == "transfer"
            for k in ("to_account", "to_amount"):
                self.widgets[k].setVisible(transfer)
                self.rows[k].setVisible(transfer)
            self.widgets["category"].setVisible(not transfer)
            self.rows["category"].setVisible(not transfer)
            cat = self.widgets["category"]
            if getattr(cat, "_kind", None) != kind and not transfer:
                cur = cat.value()
                fill_ref_combo(cat.w, self.ledger, "categories", False,
                               filters={"kind": kind, "archived": False}, current=cur)
                cat._kind = kind
            src = self._account_currency("account")
            dst = self._account_currency("to_account")
            self.widgets["amount"].suffix.setText(src or "")
            self.widgets["to_amount"].suffix.setText(dst or "")
            same = transfer and src and dst and src == dst
            self.widgets["to_amount"].w.setEnabled(not same)
            if same:
                self.widgets["to_amount"].w.setPlaceholderText(tr("same_currency_hint"))
            else:
                self.widgets["to_amount"].w.setPlaceholderText(tr("conversion_hint"))
        else:
            for io, fw in self.widgets.items():
                if fw.f.kind == "money":
                    src = fw.f.currency_from
                    code = None
                    if src.endswith("_id"):
                        code = self._account_currency(src[:-3])
                    elif src in self.widgets:
                        code = self.widgets[src].value()
                    elif self.record:
                        code = self.record.get(src)
                    fw.suffix.setText(code or "")
            if name in ("budgets", "subscriptions") and "category" in self.widgets:
                cat = self.widgets["category"]
                if not getattr(cat, "_filtered", False):
                    fill_ref_combo(cat.w, self.ledger, "categories", False,
                                   filters={"kind": "expense"}, current=cat.value())
                    cat._filtered = True

    def _account_currency(self, io: str):
        w = self.widgets.get(io)
        aid = w.value() if w else self.fixed.get(io)
        if not aid:
            return None
        r = self.ledger.conn.execute("SELECT currency FROM accounts WHERE id=?",
                                     (aid,)).fetchone()
        return r["currency"] if r else None

    def values(self) -> dict:
        out = dict(self.fixed)
        tx = self.ent.name == "transactions"
        transfer = tx and (self.fixed.get("kind") or self.widgets["kind"].value()) == "transfer"
        for io, fw in self.widgets.items():
            if tx:
                if not transfer and io in ("to_account", "to_amount"):
                    continue
                if transfer and io == "category":
                    continue
                if transfer and io == "to_amount" and not fw.w.isEnabled():
                    continue
            out[fw.f.name if fw.f.kind == "ref" else io] = fw.value()
        return out

    def save(self) -> None:
        data = self.values()
        if self.secret is not None and self.secret.text():
            data["secret"] = self.secret.text()
        try:
            if self.record:
                self.ledger.update(self.ent.name, self.record["id"], data)
                rid = self.record["id"]
            else:
                rid = self.ledger.create(self.ent.name, data)
        except ApprovalRequired as exc:
            self.error.setText(exc.message())
            return
        except AppError as exc:
            self.error.setText(exc.message())
            return
        if self.secret is not None:
            self.secret.clear()
        self.saved.emit(int(rid))
        self.accept()
