"""Backups use SQLite's online backup API, are verified with an integrity
check and a SHA-256 manifest, and restoring always takes a safety backup of
the current data first.

Restore keeps security state from the *current* database: automation tokens,
approval requests and the audit log are never taken from the backup, so an old
file cannot resurrect revoked tokens, re-open used approvals or rewrite
history. Files are read exactly once into a private staging copy; hashing,
validation, approval and the restore itself all use that copy.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from . import db
from .dates import now_iso
from .errors import AppError, PermissionDenied, ValidationError
from .version import __version__

REQUIRED_TABLES = {"meta", "settings", "currencies", "accounts", "transactions", "audit_log"}
PRESERVED_TABLES = ("automation_tokens", "approval_requests", "audit_log")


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


def _manifest_sha(path: Path) -> str | None:
    m = Path(path).with_suffix(".json")
    if not m.exists():
        return None
    try:
        return json.loads(m.read_text(encoding="utf-8")).get("sha256")
    except ValueError:
        return None


def stage_copy(ledger, path) -> Path:
    """Read a file's bytes exactly once into a private staging copy."""
    path = Path(path)
    if not path.is_file():
        raise ValidationError("err_file_missing", file=str(path))
    staging = Path(ledger.paths.root) / "staging"
    staging.mkdir(parents=True, exist_ok=True)
    staged = staging / f"{uuid.uuid4().hex}{path.suffix.lower()}"
    staged.write_bytes(path.read_bytes())
    return staged


def cleanup(*paths: Path) -> None:
    for p in paths:
        for f in (Path(p), Path(f"{p}-wal"), Path(f"{p}-shm"), Path(f"{p}-journal")):
            try:
                f.unlink()
            except (FileNotFoundError, PermissionError):
                pass


def verify_backup(path, expected_sha: str | None = None, name: str | None = None) -> dict:
    path = Path(path)
    if not path.exists():
        raise ValidationError("err_file_missing", file=str(path))
    result = {"file": name or path.name, "ok": False, "sha256": _sha256(path),
              "manifest": False}
    if expected_sha is None:
        expected_sha = _manifest_sha(path)
    if expected_sha:
        result["manifest"] = True
        if expected_sha != result["sha256"]:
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


def _live_marker(ledger) -> tuple:
    c = ledger.conn
    return (c.execute("SELECT COALESCE(MAX(id),0) FROM audit_log").fetchone()[0],
            tuple(tuple(r) for r in c.execute(
                "SELECT id, status FROM approval_requests ORDER BY id")),
            tuple(tuple(r) for r in c.execute(
                "SELECT id, revoked_at FROM automation_tokens ORDER BY id")))


def _build_merged(ledger, staged: Path, merged: Path, appr: int | None, check: dict,
                  safety_file: str, source_name: str) -> None:
    """Build the database that will replace the live one: business data from the
    backup, security tables and audit log from the live database, the approval
    consumed and the restore audited - in one transaction on the copy."""
    merged.write_bytes(staged.read_bytes())
    m = sqlite3.connect(str(merged), isolation_level=None)
    m.row_factory = sqlite3.Row
    try:
        m.execute("PRAGMA journal_mode=DELETE")
        db.migrate(m)
        m.execute("ATTACH DATABASE ? AS live", (str(ledger.paths.database),))
        m.execute("BEGIN IMMEDIATE")
        m.execute("DROP TRIGGER IF EXISTS main.audit_no_update")
        m.execute("DROP TRIGGER IF EXISTS main.audit_no_delete")
        for t in ("approval_requests", "audit_log", "automation_tokens"):
            m.execute(f"DELETE FROM main.{t}")
        for t in ("automation_tokens", "approval_requests", "audit_log"):
            cols = ", ".join(r[1] for r in m.execute(f"PRAGMA live.table_info({t})"))
            m.execute(f"INSERT INTO main.{t}({cols}) SELECT {cols} FROM live.{t}")
        m.execute("UPDATE main.meta SET value=(SELECT value FROM live.meta WHERE "
                  "key='instance_id') WHERE key='instance_id'")
        if appr:
            cur = m.execute("UPDATE main.approval_requests SET status='consumed', "
                            "consumed_at=? WHERE id=? AND status='approved'", (now_iso(), appr))
            if cur.rowcount != 1:
                raise PermissionDenied("err_approval_invalid", reason="already_used")
        ledger._audit("backup.restore", "backup", source_name,
                      {"sha256": check["sha256"], "safety_backup": safety_file,
                       "preserved_from_current": list(PRESERVED_TABLES)}, appr, conn=m)
        m.execute("COMMIT")
        m.execute("DETACH DATABASE live")
        db.migrate(m)  # re-creates the append-only audit triggers
        if not db.integrity_ok(m):
            raise AppError("err_backup_corrupt", file=merged.name)
    except BaseException:
        if m.in_transaction:
            m.execute("ROLLBACK")
        raise
    finally:
        m.close()


def restore_backup(ledger, path, approval_id: int | None = None) -> dict:
    path = Path(path)
    staged = stage_copy(ledger, path)
    merged = staged.with_name(staged.stem + "-merged.db")
    try:
        check = verify_backup(staged, expected_sha=_manifest_sha(path), name=path.name)
        if not check["ok"]:
            raise AppError("err_backup_invalid", file=path.name, reason=check.get("error", ""))
        params = {"file": path.name, "sha256": check["sha256"]}
        appr = ledger._authorize("backup:write", "backup.restore", params, True, approval_id)
        safety = create_backup(ledger, reason="pre-restore")
        for _attempt in range(5):
            marker = _live_marker(ledger)
            _build_merged(ledger, staged, merged, appr, check, safety["file"], path.name)
            if _live_marker(ledger) != marker:
                continue  # tokens/approvals/audit changed meanwhile: rebuild
            src = sqlite3.connect(f"file:{merged.as_posix()}?mode=ro", uri=True)
            try:
                src.backup(ledger.conn)  # one step: approval, audit and data together
            finally:
                src.close()
            break
        else:
            raise AppError("err_restore_busy")
        db.migrate(ledger.conn)
        ledger.instance_id = ledger._ensure_instance()
    finally:
        cleanup(staged, merged)
    return {"restored": path.name, "safety_backup": safety["file"], "counts": check["counts"]}


def prune_backups(ledger) -> list[str]:
    keep = int(ledger.get_setting("backup_retention") or 10)
    autos = sorted(Path(ledger.paths.backups).glob("AccountManager-*-auto.db"), reverse=True)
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
