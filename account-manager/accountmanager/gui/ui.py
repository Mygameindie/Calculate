"""Shared dialogs and formatting helpers.

Message functions are module-level so automated GUI tests can replace them
instead of blocking on modal dialogs.
"""

from __future__ import annotations

from PySide6.QtWidgets import QFileDialog, QInputDialog, QLineEdit, QMessageBox, QWidget

from ..errors import AppError
from ..i18n import tr


def info(parent: QWidget | None, text: str, title: str | None = None) -> None:
    QMessageBox.information(parent, title or tr("dlg_info"), text)


def error(parent: QWidget | None, text: str, title: str | None = None) -> None:
    QMessageBox.critical(parent, title or tr("dlg_error"), text)


def confirm(parent: QWidget | None, text: str, title: str | None = None) -> bool:
    box = QMessageBox(QMessageBox.Icon.Question, title or tr("dlg_confirm"), text,
                      QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, parent)
    box.button(QMessageBox.StandardButton.Yes).setText(tr("btn_yes"))
    box.button(QMessageBox.StandardButton.No).setText(tr("btn_no"))
    box.setDefaultButton(QMessageBox.StandardButton.No)
    return box.exec() == QMessageBox.StandardButton.Yes


def ask_text(parent, title: str, label: str, password: bool = False) -> str | None:
    mode = QLineEdit.EchoMode.Password if password else QLineEdit.EchoMode.Normal
    text, ok = QInputDialog.getText(parent, title, label, mode)
    return text if ok else None


def open_file(parent, title: str, filt: str) -> str:
    path, _ = QFileDialog.getOpenFileName(parent, title, "", filt)
    return path


def save_file(parent, title: str, default: str, filt: str) -> str:
    path, _ = QFileDialog.getSaveFileName(parent, title, default, filt)
    return path


def pick_dir(parent, title: str, start: str = "") -> str:
    return QFileDialog.getExistingDirectory(parent, title, start)


def show_app_error(parent, exc: Exception) -> None:
    if isinstance(exc, AppError):
        error(parent, exc.message())
    else:
        error(parent, tr("err_unexpected", detail=f"{type(exc).__name__}: {exc}"))


def guarded(parent, fn, *args, **kwargs):
    """Run fn and show a translated message on failure. Returns (ok, result)."""
    try:
        return True, fn(*args, **kwargs)
    except AppError as exc:
        from ..errors import ApprovalRequired
        if isinstance(exc, ApprovalRequired):
            info(parent, exc.message())
        else:
            error(parent, exc.message())
        return False, None
    except Exception as exc:  # noqa: BLE001 - shown to the user, also logged
        import logging
        logging.getLogger("accountmanager").exception("unexpected error")
        error(parent, tr("err_unexpected", detail=f"{type(exc).__name__}: {exc}"))
        return False, None
