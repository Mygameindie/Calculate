"""Backups use SQLite's online backup API, are verified with an integrity
check and a SHA-256 manifest, and restoring always takes a safety backup of
the current data first."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from . import db
from .dates import now_iso
from .errors import AppError, PermissionDenied, ValidationError
from .version import __version__

REQUIRED_TABLES = {"meta", "settings", "currencies", "accounts", "transactions", "audit_log"}


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _require_backup_scope(ledger) -> None:
    if not ledger.actor.has("backup:write"):
        raise PermissionDenied("err_scope_missing", scope="backup:write")


def create_backup(ledger, reason: str = "manual", target_dir: Path | None = None) -> dict:
    _require_backup_scope(ledger)
    target_dir = Path(target_dir or ledger.paths.backups)
    target_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    path = target_dir / f"AccountManager-{stamp}-{reason}.db"
    dst = sqlite3.connect(str(path))
    try:
        ledger.conn.backup(dst)
        if not db.integrity_ok(dst):
            raise AppError("err_backup_corrupt", file=path.name)
        counts = {t: dst.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                  for t in ("accounts", "transactions", "budgets", "subscriptions", "assets",
                            "credentials", "audit_log")}
    finally:
        dst.close()
    manifest = {"format": "accountmanager-backup", "app_version": __version__,
                "created_at": now_iso(), "reason": reason, "file": path.name,
                "sha256": _sha256(path), "instance_id": ledger.instance_id,
                "actor": ledger.actor.id, "counts": counts,
                "note": "Credential secret values live in the Windows Credential Manager "
                        "and are not part of this backup."}
    path.with_suffix(".json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False),
                                         encoding="utf-8")
    with db.transaction(ledger.conn):
        ledger._audit("backup.create", "backup", path.name,
                      {"reason": reason, "sha256": manifest["sha256"], "counts": counts})
    ledger.set_setting("last_backup_at", manifest["created_at"], _internal=True)
    prune_backups(ledger)
    manifest["path"] = str(path)
    return manifest


def list_backups(ledger) -> list[dict]:
    out = []
    for p in sorted(Path(ledger.paths.backups).glob("AccountManager-*.db"), reverse=True):
        m = p.with_suffix(".json")
        info = {"file": p.name, "path": str(p), "size": p.stat().st_size}
        if m.exists():
            try:
                info.update(json.loads(m.read_text(encoding="utf-8")))
                info["path"] = str(p)
            except ValueError:
                info["manifest_error"] = True
        out.append(info)
    return out


def verify_backup(path) -> dict:
    path = Path(path)
    if not path.exists():
        raise ValidationError("err_file_missing", file=str(path))
    result = {"file": path.name, "ok": False, "sha256": _sha256(path), "manifest": False}
    m = path.with_suffix(".json")
    if m.exists():
        try:
            man = json.loads(m.read_text(encoding="utf-8"))
        except ValueError:
            man = {}
        result["manifest"] = True
        if man.get("sha256") and man["sha256"] != result["sha256"]:
            result["error"] = "checksum_mismatch"
            return result
    try:
        conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
        try:
            if not db.integrity_ok(conn):
                result["error"] = "integrity_failed"
                return result
            tables = {r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            if not REQUIRED_TABLES <= tables:
                result["error"] = "not_accountmanager_db"
                return result
            ver = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
            if ver is None or int(ver[0]) > db.SCHEMA_VERSION:
                result["error"] = "schema_newer"
                return result
            result["counts"] = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                                for t in ("accounts", "transactions", "audit_log")}
        finally:
            conn.close()
    except sqlite3.DatabaseError:
        result["error"] = "not_sqlite"
        return result
    result["ok"] = True
    return result


def restore_backup(ledger, path, approval_id: int | None = None) -> dict:
    path = Path(path)
    check = verify_backup(path)
    if not check["ok"]:
        raise AppError("err_backup_invalid", file=path.name, reason=check.get("error", ""))
    params = {"file": path.name, "sha256": check["sha256"]}
    appr = ledger._authorize("backup:write", "backup.restore", params, True, approval_id)
    if appr:
        with db.transaction(ledger.conn):
            ledger._consume(appr)
    safety = create_backup(ledger, reason="pre-restore")
    src = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        src.backup(ledger.conn)
    finally:
        src.close()
    db.migrate(ledger.conn)
    ledger.instance_id = ledger._ensure_instance()
    with db.transaction(ledger.conn):
        if appr:
            ledger.conn.execute("UPDATE approval_requests SET status='consumed', consumed_at=? "
                                "WHERE id=? AND status IN ('pending','approved')",
                                (now_iso(), appr))
        ledger._audit("backup.restore", "backup", path.name,
                      {"sha256": check["sha256"], "safety_backup": safety["file"]}, appr)
    return {"restored": path.name, "safety_backup": safety["file"], "counts": check["counts"]}


def prune_backups(ledger) -> list[str]:
    keep = int(ledger.get_setting("backup_retention") or 10)
    autos = [p for p in sorted(Path(ledger.paths.backups).glob("AccountManager-*-auto.db"),
                               reverse=True)]
    removed = []
    for p in autos[keep:]:
        for f in (p, p.with_suffix(".json")):
            try:
                f.unlink()
            except FileNotFoundError:
                pass
        removed.append(p.name)
    return removed


def auto_backup_due(ledger) -> bool:
    if not ledger.get_setting("auto_backup_enabled"):
        return False
    last = ledger.get_setting("last_backup_at")
    if not last:
        return True
    try:
        last_dt = datetime.fromisoformat(last)
    except ValueError:
        return True
    hours = int(ledger.get_setting("auto_backup_hours") or 24)
    return datetime.now().astimezone() - last_dt >= timedelta(hours=hours)


def run_auto_backup(ledger) -> dict | None:
    if auto_backup_due(ledger) and ledger.actor.has("backup:write"):
        return create_backup(ledger, reason="auto")
    return None
