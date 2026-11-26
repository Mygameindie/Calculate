import sqlite3
from datetime import datetime, timedelta

import pytest

from accountmanager import backup, io_formats
from accountmanager.errors import ApprovalRequired, PermissionDenied
from conftest import make_bot


def test_token_hash_only_and_scopes(ledger):
    tok = ledger.create_token("bot", ["transactions:read"])
    assert tok["token"].startswith("am_")
    raw = ledger.conn.execute("SELECT * FROM automation_tokens").fetchone()
    assert tok["token"] not in tuple(str(v) for v in raw)
    dump = "\n".join(ledger.conn.iterdump())
    assert tok["token"] not in dump
    with pytest.raises(Exception):
        ledger.create_token("bad", ["root:all"])


def test_scope_enforced(ledger, thb_account):
    bot, _ = make_bot(ledger, ["transactions:read"])
    assert bot.list("transactions") == []
    with pytest.raises(PermissionDenied) as e:
        bot.create("transactions", {"kind": "income", "date": "2026-01-01",
                                    "account_id": thb_account, "amount": "1"})
    assert e.value.key == "err_scope_missing"
    with pytest.raises(PermissionDenied):
        bot.list("accounts")
    with pytest.raises(PermissionDenied):
        bot.audit_log()


def test_owner_only_operations(ledger):
    bot, _ = make_bot(ledger, ["credentials:read", "credentials:write", "settings:write"])
    cid = ledger.create("credentials", {"label": "Bank login", "username": "me",
                                        "secret": "p@ss"})
    for call in (lambda: bot.get_secret(cid), lambda: bot.set_secret(cid, "x"),
                 lambda: bot.clear_secret(cid), lambda: bot.create_token("x", ["audit:read"]),
                 lambda: bot.list_tokens(), lambda: bot.decide_approval(1, True),
                 lambda: bot.set_setting("cli_owner_confirm", False)):
        with pytest.raises(PermissionDenied):
            call()
    # automation sees metadata only
    row = bot.get("credentials", cid)
    assert row["has_secret"] == 1 and "p@ss" not in str(row)


def test_secret_never_in_database_backup_export_audit(ledger, tmp_path, secrets):
    cid = ledger.create("credentials", {"label": "API", "api_reference": "OPENAI_KEY",
                                        "secret": "sk-very-secret-value"})
    assert secrets.data and "sk-very-secret-value" in secrets.data.values()
    assert ledger.get_secret(cid) == "sk-very-secret-value"
    dump = "\n".join(ledger.conn.iterdump())
    assert "sk-very-secret-value" not in dump
    b = backup.create_backup(ledger)
    assert b"sk-very-secret-value" not in open(b["path"], "rb").read()
    for fmt in ("json", "csv", "xlsx"):
        out = tmp_path / f"exp.{fmt}" if fmt != "csv" else tmp_path / "csvdir"
        res = io_formats.export_data(ledger, out, fmt)
        for f in res["files"]:
            assert b"sk-very-secret-value" not in open(f, "rb").read()
    actions = [r["action"] for r in ledger.audit_log(entity="credentials")]
    assert "credentials.secret_set" in actions and "credentials.secret_reveal" in actions
    ledger.delete("credentials", cid)
    assert "sk-very-secret-value" not in secrets.data.values()


def test_approval_flow_exact_operation_single_use(ledger, thb_account):
    bot, _ = make_bot(ledger, ["transactions:read", "transactions:write"])
    t1 = bot.create("transactions", {"kind": "income", "date": "2026-01-01",
                                     "account_id": thb_account, "amount": "10"})
    t2 = bot.create("transactions", {"kind": "income", "date": "2026-01-02",
                                     "account_id": thb_account, "amount": "20"})
    with pytest.raises(ApprovalRequired) as e:
        bot.delete("transactions", t1)
    rid = e.value.request_id
    assert e.value.exit_code == 3
    # asking again reuses the pending request
    with pytest.raises(ApprovalRequired) as e2:
        bot.delete("transactions", t1)
    assert e2.value.request_id == rid
    # cannot use before the owner decides
    with pytest.raises(PermissionDenied) as e3:
        bot.delete("transactions", t1, approval_id=rid)
    assert e3.value.params["reason"] == "pending"
    ledger.decide_approval(rid, True, "ok")
    # approval is bound to the exact operation: not usable for another record
    with pytest.raises(PermissionDenied) as e4:
        bot.delete("transactions", t2, approval_id=rid)
    assert e4.value.params["reason"] == "operation_mismatch"
    bot.delete("transactions", t1, approval_id=rid)
    assert ledger.get_approval(rid)["status"] == "consumed"
    log = ledger.audit_log(entity="transactions")
    delete_entry = [r for r in log if r["action"] == "transactions.delete"][0]
    assert delete_entry["actor_type"] == "automation" and delete_entry["approval_id"] == rid
    # single use
    with pytest.raises(PermissionDenied):
        bot.delete("transactions", t2, approval_id=rid)


def test_approval_bound_to_requesting_token(ledger, thb_account):
    bot1, _ = make_bot(ledger, ["accounts:write", "accounts:read"])
    bot2, _ = make_bot(ledger, ["accounts:write", "accounts:read"])
    with pytest.raises(ApprovalRequired) as e:
        bot1.delete("accounts", thb_account)
    ledger.decide_approval(e.value.request_id, True)
    with pytest.raises(PermissionDenied) as e2:
        bot2.delete("accounts", thb_account, approval_id=e.value.request_id)
    assert e2.value.params["reason"] == "other_requester"


def test_denied_and_expired(ledger, thb_account):
    bot, _ = make_bot(ledger, ["accounts:write"])
    with pytest.raises(ApprovalRequired) as e:
        bot.delete("accounts", thb_account)
    ledger.decide_approval(e.value.request_id, False)
    with pytest.raises(PermissionDenied):
        bot.delete("accounts", thb_account, approval_id=e.value.request_id)
    with pytest.raises(Exception):
        ledger.decide_approval(e.value.request_id, True)   # no longer pending
    other = ledger.create("accounts", {"name": "B", "type": "bank", "currency": "THB"})
    with pytest.raises(ApprovalRequired) as e2:
        bot.delete("accounts", other)
    rid = e2.value.request_id
    ledger.decide_approval(rid, True)
    past = (datetime.now().astimezone() - timedelta(hours=1)).isoformat(timespec="seconds")
    ledger.conn.execute("UPDATE approval_requests SET expires_at=? WHERE id=?", (past, rid))
    with pytest.raises(PermissionDenied) as e3:
        bot.delete("accounts", other, approval_id=rid)
    assert e3.value.params["reason"] == "expired"


def test_threshold_transactions_need_approval(ledger, thb_account):
    thb = ledger.list("currencies", filters={"code": "THB"})[0]
    ledger.update("currencies", thb["id"], {"approval_threshold": "10000"})
    bot, _ = make_bot(ledger, ["transactions:write", "transactions:read"])
    bot.create("transactions", {"kind": "expense", "date": "2026-01-01",
                                "account_id": thb_account, "amount": "9999.99"})
    data = {"kind": "expense", "date": "2026-01-01", "account_id": thb_account,
            "amount": "10000"}
    with pytest.raises(ApprovalRequired) as e:
        bot.create("transactions", data)
    ledger.decide_approval(e.value.request_id, True)
    with pytest.raises(PermissionDenied):   # different amount -> different operation
        bot.create("transactions", dict(data, amount="20000"), approval_id=e.value.request_id)
    tid = bot.create("transactions", data, approval_id=e.value.request_id)
    assert ledger.get("transactions", tid)["amount_minor"] == 1000000
    # the owner is never blocked by the threshold
    ledger.create("transactions", dict(data, amount="50000"))


def test_revoke_token(ledger, thb_account):
    bot, tok = make_bot(ledger, ["accounts:write"])
    with pytest.raises(ApprovalRequired) as e:
        bot.delete("accounts", thb_account)
    ledger.revoke_token(tok["id"])
    assert ledger.get_approval(e.value.request_id)["status"] == "denied"
    with pytest.raises(PermissionDenied):
        ledger.authenticate(tok["token"])


def test_automation_settings_need_approval(ledger):
    bot, _ = make_bot(ledger, ["settings:write", "settings:read"])
    with pytest.raises(ApprovalRequired) as e:
        bot.set_setting("theme", "dark")
    ledger.decide_approval(e.value.request_id, True)
    with pytest.raises(PermissionDenied):
        bot.set_setting("theme", "light", approval_id=e.value.request_id)
    bot.set_setting("theme", "dark", approval_id=e.value.request_id)
    assert ledger.get_setting("theme") == "dark"
    assert ledger.audit_log(entity="settings")[0]["actor_type"] == "automation"


def test_restore_and_import_need_approval(ledger, tmp_path):
    bot, _ = make_bot(ledger, ["backup:write", "import:write", "accounts:write"])
    b = backup.create_backup(ledger)
    with pytest.raises(ApprovalRequired) as e:
        backup.restore_backup(bot, b["path"])
    ledger.decide_approval(e.value.request_id, True)
    res = backup.restore_backup(bot, b["path"], approval_id=e.value.request_id)
    assert res["restored"]
    p = tmp_path / "acc.json"
    p.write_text('[{"name": "Imported", "type": "bank", "currency": "THB"}]', encoding="utf-8")
    with pytest.raises(ApprovalRequired) as e2:
        io_formats.import_data(bot, p, "json", "accounts")
    ledger.decide_approval(e2.value.request_id, True)
    # the file content is part of the approved operation
    p.write_text('[{"name": "Tampered", "type": "bank", "currency": "THB"}]', encoding="utf-8")
    with pytest.raises(PermissionDenied):
        io_formats.import_data(bot, p, "json", "accounts", approval_id=e2.value.request_id)
    p.write_text('[{"name": "Imported", "type": "bank", "currency": "THB"}]', encoding="utf-8")
    io_formats.import_data(bot, p, "json", "accounts", approval_id=e2.value.request_id)
    assert [a["name"] for a in ledger.list("accounts")] == ["Imported"]


@pytest.mark.skipif(__import__("sys").platform != "win32", reason="Windows vault")
def test_real_windows_credential_manager(tmp_path):
    """Secrets really round-trip through the Windows Credential Manager."""
    import uuid
    from accountmanager.ledger import Ledger
    from accountmanager.paths import get_paths
    from accountmanager.secrets_store import SecretStore
    store = SecretStore("pytest-" + uuid.uuid4().hex)
    led = Ledger(get_paths(tmp_path / "vault"), secret_store=store)
    assert store.backend_name() == "WinVaultKeyring"
    cid = led.create("credentials", {"label": "Vault test", "secret": "v@ult-secret"})
    key = led._secret_key(led.get("credentials", cid)["uid"])
    try:
        assert led.get_secret(cid) == "v@ult-secret"
        assert "v@ult-secret" not in "\n".join(led.conn.iterdump())
    finally:
        led.delete("credentials", cid)
    assert store.get(key) is None   # removed from the vault with the record
    led.close()
