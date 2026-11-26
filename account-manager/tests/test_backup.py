import json
from pathlib import Path

import pytest

from accountmanager import backup
from accountmanager.errors import AppError


def test_backup_verify_restore_roundtrip(ledger, thb_account):
    ledger.create("transactions", {"kind": "income", "date": "2026-01-01",
                                   "account_id": thb_account, "amount": "100"})
    b = backup.create_backup(ledger)
    man = json.loads(Path(b["path"]).with_suffix(".json").read_text(encoding="utf-8"))
    assert man["counts"]["transactions"] == 1 and len(man["sha256"]) == 64
    assert backup.verify_backup(b["path"])["ok"]
    # change data after the backup
    ledger.create("transactions", {"kind": "expense", "date": "2026-01-02",
                                   "account_id": thb_account, "amount": "40"})
    ledger.update("accounts", thb_account, {"name": "Changed"})
    res = backup.restore_backup(ledger, b["path"])
    assert len(ledger.list("transactions")) == 1
    assert ledger.get("accounts", thb_account)["name"] == "Main THB"
    assert ledger.verify_audit()["ok"]
    assert ledger.audit_log()[0]["action"] == "backup.restore"
    # the safety backup holds the pre-restore state
    safety = Path(ledger.paths.backups) / res["safety_backup"]
    assert backup.verify_backup(safety)["counts"]["transactions"] == 2
    backup.restore_backup(ledger, safety)
    assert len(ledger.list("transactions")) == 2


def test_tampered_backup_rejected(ledger, tmp_path):
    b = backup.create_backup(ledger)
    data = bytearray(Path(b["path"]).read_bytes())
    data[200] ^= 0xFF
    Path(b["path"]).write_bytes(bytes(data))
    assert backup.verify_backup(b["path"])["error"] == "checksum_mismatch"
    with pytest.raises(AppError):
        backup.restore_backup(ledger, b["path"])
    junk = tmp_path / "junk.db"
    junk.write_bytes(b"not a database at all" * 100)
    assert not backup.verify_backup(junk)["ok"]
    with pytest.raises(AppError):
        backup.verify_backup(tmp_path / "missing.db")


def test_restore_reaches_other_connections(ledger, thb_account, secrets):
    from accountmanager.ledger import Ledger
    b = backup.create_backup(ledger)
    other = Ledger(ledger.paths, secret_store=secrets)
    other.create("accounts", {"name": "After", "type": "cash", "currency": "THB"})
    backup.restore_backup(ledger, b["path"])
    assert [a["name"] for a in other.list("accounts")] == ["Main THB"]
    other.close()


def test_auto_backup_and_retention(ledger):
    assert backup.auto_backup_due(ledger)
    ledger.set_setting("backup_retention", 2)
    made = [backup.create_backup(ledger, reason="auto") for _ in range(4)]
    assert not backup.auto_backup_due(ledger)
    autos = [b for b in backup.list_backups(ledger) if b.get("reason") == "auto"]
    assert len(autos) == 2
    assert {a["file"] for a in autos} == {made[-1]["file"], made[-2]["file"]}
    backup.create_backup(ledger, reason="manual")
    assert len(backup.list_backups(ledger)) == 3   # manual backups are never pruned
    ledger.set_setting("auto_backup_enabled", False)
    ledger.set_setting("last_backup_at", "", _internal=True)
    assert backup.run_auto_backup(ledger) is None


def test_restore_preserves_tokens_approvals_and_audit(ledger, thb_account):
    """An old backup must not resurrect revoked tokens, re-open used approvals,
    drop newer tokens, or rewrite the audit log."""
    from conftest import make_bot
    from accountmanager.errors import ApprovalRequired, PermissionDenied
    old_bot, old_tok = make_bot(ledger, ["accounts:write", "accounts:read"])
    with pytest.raises(ApprovalRequired) as e:
        old_bot.delete("accounts", thb_account)
    rid = e.value.request_id
    ledger.decide_approval(rid, True)
    b = backup.create_backup(ledger)            # backup holds: token active, approval approved
    # after the backup: approval used, token revoked, new token, more history
    extra = ledger.create("accounts", {"name": "Temp", "type": "cash", "currency": "THB"})
    old_bot.delete("accounts", thb_account, approval_id=rid)
    ledger.revoke_token(old_tok["id"])
    new_bot, new_tok = make_bot(ledger, ["accounts:read"])
    audit_before = [dict(r) for r in ledger.conn.execute("SELECT * FROM audit_log ORDER BY id")]
    backup.restore_backup(ledger, b["path"])
    # business data comes from the backup
    names = sorted(a["name"] for a in ledger.list("accounts"))
    assert names == ["Main THB"] and extra not in [a["id"] for a in ledger.list("accounts")]
    # security state comes from the current database
    assert ledger.get_approval(rid)["status"] == "consumed"
    with pytest.raises(PermissionDenied):
        ledger.authenticate(old_tok["token"])
    assert ledger.authenticate(new_tok["token"]).name == "test-bot"
    with pytest.raises(PermissionDenied):
        old_bot.delete("accounts", thb_account, approval_id=rid)
    # audit history kept verbatim, restore appended, chain intact
    audit_after = [dict(r) for r in ledger.conn.execute("SELECT * FROM audit_log ORDER BY id")]
    assert audit_after[:len(audit_before)] == audit_before
    assert audit_after[-1]["action"] == "backup.restore"
    assert ledger.verify_audit()["ok"]
    # append-only triggers are back
    import sqlite3
    with pytest.raises(sqlite3.DatabaseError):
        ledger.conn.execute("DELETE FROM audit_log")


def test_restore_uses_the_verified_bytes(ledger, thb_account, monkeypatch):
    """Swapping the file after it was checked must not change what is restored."""
    from accountmanager.ledger import Ledger
    good = backup.create_backup(ledger)
    ledger.create("accounts", {"name": "Evil", "type": "cash", "currency": "THB"})
    evil = backup.create_backup(ledger)
    ledger.create("accounts", {"name": "Now", "type": "cash", "currency": "THB"})
    original = Ledger._authorize

    def swap_then_authorize(self, *a, **kw):
        Path(good["path"]).write_bytes(Path(evil["path"]).read_bytes())
        return original(self, *a, **kw)
    monkeypatch.setattr(Ledger, "_authorize", swap_then_authorize)
    backup.restore_backup(ledger, good["path"])
    assert [a["name"] for a in ledger.list("accounts")] == ["Main THB"]
    assert not list((Path(ledger.paths.root) / "staging").glob("*"))   # staging cleaned


def test_automation_restore_consumes_approval_atomically(ledger):
    from conftest import make_bot
    from accountmanager.errors import ApprovalRequired, PermissionDenied
    bot, _ = make_bot(ledger, ["backup:write"])
    b = backup.create_backup(ledger)
    with pytest.raises(ApprovalRequired) as e:
        backup.restore_backup(bot, b["path"])
    rid = e.value.request_id
    ledger.decide_approval(rid, True)
    backup.restore_backup(bot, b["path"], approval_id=rid)
    assert ledger.get_approval(rid)["status"] == "consumed"
    entry = ledger.audit_log(entity="backup")[0]
    assert entry["action"] == "backup.restore" and entry["approval_id"] == rid
    assert entry["actor_type"] == "automation"
    with pytest.raises(PermissionDenied):
        backup.restore_backup(bot, b["path"], approval_id=rid)


def test_stale_backup_cannot_weaken_live_security_settings(ledger, thb_account):
    from accountmanager.errors import ApprovalRequired
    ledger.set_setting("cli_owner_confirm", False)
    ledger.set_setting("approval_expiry_hours", 500)
    xau = ledger.create("currencies", {"code": "XAU", "name": "Gold", "decimals": 4})
    b = backup.create_backup(ledger)       # stale: confirmation off, XAU without threshold
    ledger.set_setting("cli_owner_confirm", True)
    ledger.set_setting("approval_expiry_hours", 2)
    thb = ledger.list("currencies", filters={"code": "THB"})[0]["id"]
    ledger.update("currencies", thb, {"approval_threshold": "100"})
    ledger.delete("currencies", xau)
    backup.restore_backup(ledger, b["path"])
    assert ledger.get_setting("cli_owner_confirm") is True
    assert ledger.get_setting("approval_expiry_hours") == 2
    cur = ledger.currency_map()
    assert cur["THB"]["approval_threshold_minor"] == 10000      # live threshold kept
    assert cur["XAU"]["approval_threshold_minor"] == 0          # recovered code: safe default
    from conftest import make_bot
    bot, _ = make_bot(ledger, ["accounts:write", "transactions:write"])
    acc = ledger.create("accounts", {"name": "Gold", "type": "investment", "currency": "XAU"})
    with pytest.raises(ApprovalRequired):
        bot.create("transactions", {"kind": "income", "date": "2026-01-01",
                                    "account_id": acc, "amount": "0.0001"})


def test_restore_failure_rolls_back_everything(ledger, thb_account, monkeypatch):
    from conftest import make_bot
    from accountmanager.errors import ApprovalRequired
    from accountmanager.ledger import Ledger
    bot, _ = make_bot(ledger, ["backup:write"])
    b = backup.create_backup(ledger)
    ledger.create("accounts", {"name": "After", "type": "cash", "currency": "THB"})
    with pytest.raises(ApprovalRequired) as e:
        backup.restore_backup(bot, b["path"])
    rid = e.value.request_id
    ledger.decide_approval(rid, True)
    n_audit = len(ledger.audit_log())
    original = Ledger._audit

    def failing(self, action, *a, **kw):
        if action == "backup.restore":
            raise RuntimeError("induced failure")
        return original(self, action, *a, **kw)
    monkeypatch.setattr(Ledger, "_audit", failing)
    with pytest.raises(RuntimeError):
        backup.restore_backup(bot, b["path"], approval_id=rid)
    monkeypatch.setattr(Ledger, "_audit", original)
    assert sorted(a["name"] for a in ledger.list("accounts")) == ["After", "Main THB"]
    assert ledger.get_approval(rid)["status"] == "approved"     # not consumed
    assert not [r for r in ledger.audit_log()[: len(ledger.audit_log()) - n_audit]
                if r["action"] == "backup.restore"]
    assert ledger.verify_audit()["ok"]
    backup.restore_backup(bot, b["path"], approval_id=rid)     # still usable once
    assert [a["name"] for a in ledger.list("accounts")] == ["Main THB"]


def test_revocation_before_write_transaction_blocks_restore(ledger, thb_account, monkeypatch,
                                                           secrets):
    from conftest import make_bot
    from accountmanager.errors import ApprovalRequired, PermissionDenied
    bot, tok = make_bot(ledger, ["backup:write"])
    b = backup.create_backup(ledger)
    ledger.create("accounts", {"name": "After", "type": "cash", "currency": "THB"})
    with pytest.raises(ApprovalRequired) as e:
        backup.restore_backup(bot, b["path"])
    rid = e.value.request_id
    ledger.decide_approval(rid, True)
    original = backup.create_backup

    def backup_then_revoke(led, *a, **kw):
        res = original(led, *a, **kw)
        ledger.revoke_token(tok["id"])     # owner revokes on another connection meanwhile
        return res
    monkeypatch.setattr(backup, "create_backup", backup_then_revoke)
    with pytest.raises(PermissionDenied):
        backup.restore_backup(bot, b["path"], approval_id=rid)
    assert sorted(a["name"] for a in ledger.list("accounts")) == ["After", "Main THB"]


def test_concurrent_security_write_is_not_lost(ledger, thb_account, secrets):
    import threading
    import time
    from conftest import make_bot
    from accountmanager.ledger import Ledger
    from accountmanager.errors import PermissionDenied
    _, tok = make_bot(ledger, ["accounts:read"])
    b = backup.create_backup(ledger)
    other = Ledger(ledger.paths, secret_store=secrets)
    other.conn.execute("BEGIN IMMEDIATE")        # another writer holds the lock
    result = {}

    def do_restore():
        try:
            result["res"] = backup.restore_backup(ledger, b["path"])
        except Exception as exc:  # noqa: BLE001
            result["err"] = exc
    th = threading.Thread(target=do_restore)
    th.start()
    time.sleep(0.5)
    other.conn.execute("UPDATE automation_tokens SET revoked_at='2026-01-01T00:00:00+07:00' "
                       "WHERE id=?", (tok["id"],))
    other._audit("token.revoke", "automation_tokens", tok["id"], {"name": "test-bot"})
    other.conn.execute("COMMIT")
    th.join(30)
    assert "err" not in result, result.get("err")
    with pytest.raises(PermissionDenied):
        ledger.authenticate(tok["token"])
    actions = [r["action"] for r in ledger.audit_log()]
    assert actions[0] == "backup.restore" and "token.revoke" in actions
    assert ledger.verify_audit()["ok"]
    other.close()
