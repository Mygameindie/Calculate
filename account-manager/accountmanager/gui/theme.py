"""Light and dark themes."""

from __future__ import annotations

PALETTES = {
    "light": {"bg": "#f4f6fa", "panel": "#ffffff", "text": "#1f2933", "muted": "#64748b",
              "border": "#d9dee7", "accent": "#2563eb", "accent_text": "#ffffff",
              "side": "#1e293b", "side_text": "#e2e8f0", "side_sel": "#2563eb",
              "alt": "#f8fafc", "pos": "#15803d", "neg": "#b91c1c", "warn": "#b45309",
              "input": "#ffffff"},
    "dark": {"bg": "#0f172a", "panel": "#1e293b", "text": "#e2e8f0", "muted": "#94a3b8",
             "border": "#334155", "accent": "#3b82f6", "accent_text": "#ffffff",
             "side": "#020617", "side_text": "#cbd5e1", "side_sel": "#2563eb",
             "alt": "#172033", "pos": "#4ade80", "neg": "#f87171", "warn": "#fbbf24",
             "input": "#0f172a"},
}


def colors(theme: str) -> dict:
    return PALETTES.get(theme, PALETTES["light"])


def stylesheet(theme: str) -> str:
    c = colors(theme)
    return f"""
QWidget {{ background: {c['bg']}; color: {c['text']}; font-family: 'Segoe UI', 'Leelawadee UI', 'Tahoma'; font-size: 10pt; }}
QFrame#card, QGroupBox, QTableView, QListWidget#list, QTextBrowser {{ background: {c['panel']}; border: 1px solid {c['border']}; border-radius: 8px; }}
QGroupBox {{ margin-top: 14px; padding: 8px; font-weight: 600; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 10px; padding: 0 4px; }}
QLabel#title {{ font-size: 16pt; font-weight: 600; background: transparent; }}
QLabel#cardTitle {{ color: {c['muted']}; background: transparent; }}
QLabel#cardValue {{ font-size: 14pt; font-weight: 600; background: transparent; }}
QLabel#muted {{ color: {c['muted']}; background: transparent; }}
QLabel#pos {{ color: {c['pos']}; background: transparent; font-weight: 600; }}
QLabel#neg {{ color: {c['neg']}; background: transparent; font-weight: 600; }}
QLabel#errorLabel {{ color: {c['neg']}; background: transparent; }}
QLabel {{ background: transparent; }}
QListWidget#sidebar {{ background: {c['side']}; color: {c['side_text']}; border: none; padding: 6px; font-size: 10.5pt; }}
QListWidget#sidebar::item {{ padding: 5px 8px; border-radius: 6px; margin: 0; }}
QListWidget#sidebar::item:selected {{ background: {c['side_sel']}; color: #ffffff; }}
QListWidget#sidebar::item:hover:!selected {{ background: rgba(148,163,184,0.18); }}
QWidget#sidebarPanel {{ background: {c['side']}; }}
QWidget#sidebarPanel QLabel {{ color: {c['side_text']}; }}
QPushButton {{ background: {c['panel']}; border: 1px solid {c['border']}; border-radius: 6px; padding: 6px 12px; }}
QPushButton:hover {{ border-color: {c['accent']}; }}
QPushButton:disabled {{ color: {c['muted']}; }}
QPushButton#primary {{ background: {c['accent']}; color: {c['accent_text']}; border: none; }}
QPushButton#danger {{ color: {c['neg']}; }}
QLineEdit, QComboBox, QSpinBox, QDateEdit, QPlainTextEdit {{ background: {c['input']}; border: 1px solid {c['border']}; border-radius: 6px; padding: 4px 6px; }}
QLineEdit:focus, QComboBox:focus, QDateEdit:focus, QPlainTextEdit:focus {{ border-color: {c['accent']}; }}
QHeaderView::section {{ background: {c['alt']}; color: {c['text']}; border: none; border-bottom: 1px solid {c['border']}; padding: 6px; font-weight: 600; }}
QTableView {{ gridline-color: {c['border']}; alternate-background-color: {c['alt']}; selection-background-color: {c['accent']}; selection-color: #ffffff; }}
QProgressBar {{ border: 1px solid {c['border']}; border-radius: 5px; text-align: center; background: {c['alt']}; }}
QProgressBar::chunk {{ background: {c['accent']}; border-radius: 4px; }}
QProgressBar[status="warning"]::chunk {{ background: {c['warn']}; }}
QProgressBar[status="over"]::chunk {{ background: {c['neg']}; }}
QTabWidget::pane {{ border: 1px solid {c['border']}; border-radius: 6px; }}
QTabBar::tab {{ padding: 6px 14px; }}
QTabBar::tab:selected {{ color: {c['accent']}; font-weight: 600; }}
QScrollArea {{ border: none; }}
"""
