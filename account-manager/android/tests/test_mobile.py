"""Android UI tests on the Toga dummy backend: every screen, real ledger."""

import json
import sqlite3
from types import SimpleNamespace

import toga

from accountmanager import backup
from accountmanager.i18n_catalog import EN, TH
from accountmanager_mobile import logic, strings
from accountmanager_mobile.app import (ApprovalPage, EntityListPage, RecordPage, WRAP,
                                       Wrapper)


def form(h):
    page = h.app.page
    assert isinstance(page, RecordPage)
    return page


def fill(h, **values):
    page = form(h)
    for io, v in values.items():
        w = page.inputs[io].w
        if isinstance(w, toga.Selection):
            for it in w.items:
                if it.key == v or it.label == v:
                    w.value = it
                    break
            else:
                raise AssertionError(f"{io}: {v!r} not in {[i.label for i in w.items]}")
        else:
            w.value = v
    page.changed(None)


def add_account(h, name, amount="0", currency="THB"):
    h.app.open_root("accounts")
    h.press("＋")
    fill(h, name=name, currency=currency, opening_balance=amount)
    h.press(TH["btn_save"], exact=True)
    assert not h.errors(), h.errors()
    return next(a for a in h.app.ledger.list("accounts") if a["name"] == name)


def test_starts_in_thai_and_every_page_opens(h):
    assert h.app.page.title() == TH["nav_dashboard"]
    assert TH["card_balance"] in h.all_text()
    for key in logic.NAV:
        h.app.open_root(key)
        text = h.all_text()
        assert TH["nav_" + key] in text or key == "dashboard"
        assert "เกิดข้อผิดพลาดที่ไม่คาดคิด" not in text, (key, text)
    for key in ("currencies", "exchange_rates", "categories", "report_schedules"):
        h.app.push(EntityListPage(h.app, key))
        assert "เกิดข้อผิดพลาด" not in h.all_text()
        h.press("＋")
        assert isinstance(h.app.page, RecordPage)
        h.app.back()
    h.app.open_menu()
    for key in logic.NAV:
        h.button(TH["nav_" + key])
    assert not h.errors()


def test_language_toggle_switches_to_english_and_back(h):
    h.press("EN", exact=True)
    assert h.app.ledger.get_setting("language") == "en"
    assert h.app.page.title() == EN["nav_dashboard"]
    assert EN["card_balance"] in h.all_text()
    h.press("ไทย", exact=True)
    assert h.app.page.title() == TH["nav_dashboard"]


def test_account_income_expense_and_balance(h):
    acc = add_account(h, "กสิกร", "1000.50")
    assert acc["opening_balance_minor"] == 100050
    h.app.open_root("income")
    h.press("＋")
    fill(h, account=acc["id"], amount="250.25", description="เงินเดือน")
    h.press(TH["btn_save"], exact=True)
    h.app.open_root("expenses")
    h.press("＋")
    fill(h, account=acc["id"], amount="100", description="ข้าวกลางวัน",
         category="อาหาร")
    h.press(TH["btn_save"], exact=True)
    assert not h.errors(), h.errors()
    led = h.app.ledger
    assert led.account_balances()[acc["id"]] == 100050 + 25025 - 10000
    txs = led.list("transactions")
    assert {t["kind"] for t in txs} == {"income", "expense"}
    exp = next(t for t in txs if t["kind"] == "expense")
    assert exp["category_name"] == "อาหาร"
    # list footer shows the same totals as the desktop footer
    assert "100.00" in h.all_text()
    h.app.open_root("accounts")
    assert "1,150.75" in h.all_text()
    # dashboard
    h.app.open_root("dashboard")
    text = h.all_text()
    assert "1,150.75" in text and "250.25" in text


def test_transfer_hides_category_and_uses_same_currency(h):
    a = add_account(h, "A", "500")
    b = add_account(h, "B", "0")
    h.app.open_root("transactions")
    h.press("＋")
    fill(h, kind="transfer")
    page = form(h)
    assert page.inputs["category"].box.style.display == "none"
    assert page.inputs["to_account"].box.style.display == "pack"
    fill(h, account=a["id"], to_account=b["id"], amount="200")
    assert page.inputs["to_amount"].w.enabled is False
    h.press(TH["btn_save"], exact=True)
    assert not h.errors(), h.errors()
    bal = h.app.ledger.account_balances()
    assert bal[a["id"]] == 30000 and bal[b["id"]] == 20000


def test_validation_error_is_shown_and_form_stays(h):
    acc = add_account(h, "A")
    h.app.open_root("expenses")
    h.press("＋")
    fill(h, account=acc["id"], amount="abc")
    h.press(TH["btn_save"], exact=True)
    assert h.errors()
    assert isinstance(h.app.page, RecordPage)
    assert h.app.ledger.list("transactions") == []


def test_edit_and_delete_record(h):
    acc = add_account(h, "A")
    h.app.open_root("expenses")
    h.press("＋")
    fill(h, account=acc["id"], amount="10")
    h.press(TH["btn_save"], exact=True)
    tx = h.app.ledger.list("transactions")[0]
    page = h.app.page
    page._open(SimpleNamespace(selection=SimpleNamespace(rid=tx["id"])))
    assert form(h).record["id"] == tx["id"]
    assert form(h).inputs["amount"].w.value == "10.00"
    fill(h, amount="12.5")
    h.press(TH["btn_save"], exact=True)
    assert h.app.ledger.get("transactions", tx["id"])["amount_minor"] == 1250
    h.app.page._open(SimpleNamespace(selection=SimpleNamespace(rid=tx["id"])))
    h.confirm_answer = False
    h.press(TH["btn_delete"])
    assert h.app.ledger.list("transactions")
    h.confirm_answer = True
    h.press(TH["btn_delete"])
    assert h.app.ledger.list("transactions") == []
    assert any(r["action"] == "transactions.delete" for r in h.app.ledger.audit_log())


def test_credentials_secret_never_in_database(h, tmp_path):
    h.app.open_root("credentials")
    h.press("＋")
    fill(h, label="ธนาคารออนไลน์", username="me")
    form(h).secret.value = "S3cret-ค่า"
    h.press(TH["btn_save"], exact=True)
    assert not h.errors(), h.errors()
    led = h.app.ledger
    cred = led.list("credentials")[0]
    assert cred["has_secret"]
    assert led.get_secret(cred["id"]) == "S3cret-ค่า"
    raw = (led.paths.database).read_bytes()
    assert "S3cret".encode() not in raw
    vault = tmp_path / "data" / "vault" / "secrets.json"
    assert vault.exists()
    h.app.page._open(SimpleNamespace(selection=SimpleNamespace(rid=cred["id"])))
    h.press(TH["btn_reveal_secret"])
    assert "S3cret-ค่า" in h.dialogs[-1][1]
    h.press(TH["btn_clear_secret"])
    assert led.get_secret(cred["id"]) is None
    b = backup.create_backup(led)
    con = sqlite3.connect(b["file"])
    assert "S3cret" not in "".join(map(str, con.iterdump()))
    con.close()


def test_subscription_payment_creates_expense(h):
    acc = add_account(h, "A", "1000")
    h.app.open_root("subscriptions")
    h.press("＋")
    fill(h, name="Netflix", amount="419", account=acc["id"])
    h.press(TH["btn_save"], exact=True)
    assert not h.errors(), h.errors()
    sub = h.app.ledger.list("subscriptions")[0]
    h.app.page._open(SimpleNamespace(selection=SimpleNamespace(rid=sub["id"])))
    h.press(TH["btn_record_payment"])
    tx = h.app.ledger.list("transactions")[0]
    assert tx["amount_minor"] == 41900 and tx["subscription_id"] == sub["id"]
    assert h.app.ledger.get("subscriptions", sub["id"])["next_renewal"] > sub["next_renewal"]


def test_budget_shows_on_dashboard(h):
    acc = add_account(h, "A", "1000")
    h.app.open_root("budgets")
    h.press("＋")
    fill(h, name="อาหาร", amount="100", category="อาหาร")
    h.press(TH["btn_save"], exact=True)
    h.app.open_root("expenses")
    h.press("＋")
    fill(h, account=acc["id"], amount="90", category="อาหาร")
    h.press(TH["btn_save"], exact=True)
    assert not h.errors(), h.errors()
    h.app.open_root("dashboard")
    assert "90%" in h.all_text()
    # tapping a trend bar opens matching transactions
    h.press(f"{TH['col_expense']} 90.00")
    page = h.app.page
    assert isinstance(page, EntityListPage) and page.flt["kind"] == "expense"
    assert len(page.rows()) == 1


def test_backup_and_restore(h):
    add_account(h, "Before")
    h.app.open_root("backup")
    h.press(TH["btn_backup_now"])
    assert not h.errors(), h.errors()
    add_account(h, "After")
    item = backup.list_backups(h.app.ledger)[0]
    h.app.open_root("backup")
    h.press(item["file"])
    h.press(TH["btn_verify"])
    assert h.dialogs[-1][0] == "info"
    h.press(strings.TH["m_export_backup"])
    assert h.saved[-1].name == item["file"]
    h.press(TH["btn_restore"])
    assert not h.errors(), h.errors()
    names = {a["name"] for a in h.app.ledger.list("accounts")}
    assert names == {"Before"}


def test_restore_from_picked_file(h, tmp_path):
    add_account(h, "Saved")
    backup.create_backup(h.app.ledger)
    src = backup.list_backups(h.app.ledger)[0]["path"]
    copy = tmp_path / "picked.db"
    copy.write_bytes(open(src, "rb").read())
    add_account(h, "Later")
    h.picked = copy
    h.app.open_root("backup")
    h.press(TH["btn_restore_file"])
    assert not h.errors(), h.errors()
    assert {a["name"] for a in h.app.ledger.list("accounts")} == {"Saved"}
    assert copy.exists()                       # the user's own file is untouched
    assert h.op_dirs and not any(d.exists() for d in h.op_dirs)  # private copy removed


def test_export_import_roundtrip(h, tmp_path):
    acc = add_account(h, "Export me", "12.34")
    h.app.open_root("import_export")
    for fmt in ("JSON", "XLSX"):
        h.press(TH["btn_export_fmt"].format(fmt=fmt))
    assert not h.errors(), h.errors()
    assert [p.suffix for p in h.saved] == [".json", ".xlsx"]
    page = h.app.page
    for e, sw in page.switches.items():
        sw.value = e == "accounts"
    h.press(TH["btn_export_fmt"].format(fmt="CSV"))
    assert h.saved[-1].suffix == ".csv"
    doc = json.loads(h.saved[0].read_text("utf-8"))
    assert doc["entities"]["accounts"][0]["name"] == "Export me"
    # import into the same ledger after a change: name updated back by uid
    h.app.ledger.update("accounts", acc["id"], {"name": "Renamed"})
    picked = tmp_path / "in.json"
    picked.write_text(h.saved[0].read_text("utf-8"), "utf-8")
    h.picked = picked
    h.app.open_root("import_export")
    h.press(TH["btn_import_file"])
    assert not h.errors(), h.errors()
    assert h.app.ledger.get("accounts", acc["id"])["name"] == "Export me"


def test_reports_generate_and_export(h):
    acc = add_account(h, "A", "0")
    h.app.ledger.create("transactions", {"kind": "income", "date": "2026-11-02",
                                         "account_id": acc["id"], "amount": "50"})
    h.app.open_root("reports")
    h.press(TH["btn_generate"])
    assert TH["report_sec_summary"] in h.all_text()
    h.press("XLSX", exact=True)
    assert h.saved and h.saved[-1].suffix == ".xlsx"
    assert any(r["action"] == "report.export" for r in h.app.ledger.audit_log())
    h.press(TH["nav_report_schedules"])
    h.press(TH["btn_run_due"])
    assert not h.errors(), h.errors()


def test_audit_verify(h):
    add_account(h, "A")
    h.app.open_root("audit")
    h.press(TH["btn_verify_audit"])
    assert h.dialogs[-1][0] == "info" and "hash chain" in h.dialogs[-1][1]


def test_settings_save_changes_language_and_widgets(h):
    h.app.open_root("settings")
    page = h.app.page
    page.lang.value = next(i for i in page.lang.items if i.key == "en")
    page.widgets["trend_chart"].value = False
    h.press(TH["btn_save"], exact=True)
    led = h.app.ledger
    assert led.get_setting("language") == "en"
    assert "trend_chart" not in led.get_setting("dashboard_widgets")
    assert h.app.page.title() == EN["nav_settings"]


def test_automation_approval_flow(h):
    led = h.app.ledger
    acc = add_account(h, "A", "0")
    tok = led.create_token("bot", ["accounts:read", "accounts:write"])
    from accountmanager.ledger import Ledger
    bot = Ledger.open(led.paths.root, token=tok["token"], secret_store=h.app.secret_store)
    try:
        bot.delete("accounts", acc["id"])
    except Exception as exc:  # ApprovalRequired
        req = exc.request_id
    h.app.open_root("automation")
    h.press(f"#{req}")
    assert isinstance(h.app.page, ApprovalPage)
    h.press(TH["btn_approve"])
    assert led.get_approval(req)["status"] == "approved"
    bot.delete("accounts", acc["id"], approval_id=req)
    assert led.list("accounts") == []
    h.app.open_root("automation")
    h.press("bot (")
    assert led.list_tokens()[0]["revoked_at"]
    bot.close()


def test_mobile_strings_cover_both_languages():
    assert set(strings.TH) == set(strings.EN)
    strings.install()
    for lang in (TH, EN):
        assert "Windows" not in lang["secret_vault_note"]


def test_wrapper_keeps_lines_short():
    w = Wrapper()
    text = "The quick brown fox jumps over the lazy dog " * 4
    assert all(len(line) <= 20 for line in w.wrap(text, 20).split("\n"))
    long = "ก" * 50
    assert all(len(line) <= 20 for line in w.wrap(long, 20).split("\n"))
    assert WRAP.wrap("a\nb") == "a\nb"


def test_form_payload_rules():
    p = logic.form_payload("transactions", {"kind": "expense", "account": 1, "amount": " 5 ",
                                            "category": 2, "to_account": 3, "to_amount": "1"})
    assert p == {"kind": "expense", "account_id": 1, "amount": "5", "category_id": 2}
    p = logic.form_payload("transactions", {"kind": "transfer", "account": 1, "amount": "5",
                                            "category": 2, "to_account": 3, "to_amount": ""})
    assert p == {"kind": "transfer", "account_id": 1, "amount": "5", "to_account_id": 3}
