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
