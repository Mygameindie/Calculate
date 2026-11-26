"""Every user-visible key exists in Thai and English."""

import ast
import re
from pathlib import Path
from string import Formatter

from accountmanager.entities import ENTITIES
from accountmanager.i18n_catalog import EN, TH
from accountmanager.identity import SCOPES
from accountmanager.reports import SECTIONS

PKG = Path(__file__).resolve().parent.parent / "accountmanager"


def literal_keys():
    keys = set()
    for py in PKG.rglob("*.py"):
        tree = ast.parse(py.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and node.args and \
                    isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value,
                                                                          str):
                fn = node.func
                name = fn.id if isinstance(fn, ast.Name) else getattr(fn, "attr", "")
                v = node.args[0].value
                if name == "tr" or (name in ("AppError", "ValidationError", "PermissionDenied",
                                             "NotFound") and re.fullmatch(r"err_\w+", v)):
                    keys.add(v)
    return keys


def dynamic_keys():
    keys = set()
    for e in ENTITIES.values():
        keys.add(e.label_key)
        for f in e.fields:
            keys.add(f.label_key)
            for c in f.choices:
                keys.add(f"v_{c}")
    for name, cols in SECTIONS:
        keys.add(f"report_sec_{name}")
        keys |= {f"col_{c}" for c in cols}
    keys |= {f"report_{p}" for p in ("daily", "monthly", "yearly")}
    keys |= {f"scope_{s.replace(':', '_')}" for s in SCOPES}
    from accountmanager.gui.main_window import PAGES
    keys |= {f"nav_{k}" for k, _, _ in PAGES}
    keys |= {f"card_{k}" for k in ("balance", "income", "expense", "net", "net_worth")}
    keys |= {f"period_{k}" for k in ("this_month", "last_month", "this_year", "all_time")}
    from accountmanager.ledger import DEFAULT_SETTINGS
    keys |= {f"widget_{w}" for w in DEFAULT_SETTINGS["dashboard_widgets"]}
    keys |= {f"v_{s}" for s in ("pending", "approved", "denied", "consumed", "expired",
                                "owner", "automation", "system", "ok", "warning", "over",
                                "inactive", "manual", "auto", "pre-restore", "yes", "no")}
    keys |= {f"ent_{e}" for e in ("settings", "backup", "data", "report", "automation_tokens",
                                  "approval_requests", "database")}
    keys |= {"btn_approve", "btn_deny", "filter_date_from", "filter_date_to", "f_secret",
             "col_balance", "col_spent", "col_remaining", "col_used_percent", "col_status"}
    return keys


def test_same_keys_both_languages():
    assert set(EN) - set(TH) == set()
    assert set(TH) - set(EN) == set()


def test_all_used_keys_translated():
    missing = sorted(k for k in literal_keys() | dynamic_keys() if k not in EN)
    assert missing == []


def test_placeholders_match():
    for k in EN:
        a = {f for _, f, _, _ in Formatter().parse(EN[k]) if f}
        b = {f for _, f, _, _ in Formatter().parse(TH[k]) if f}
        assert a == b, k


def test_thai_is_actually_thai():
    thai = re.compile(r"[฀-๿]")
    untranslated = [k for k in TH if TH[k] == EN[k] and len(EN[k]) > 6 and
                    not thai.search(TH[k]) and k not in ("secret_revealed", "v_xlsx")]
    assert untranslated == []
