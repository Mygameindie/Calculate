"""Backups use SQLite's online backup API, are verified with an integrity
check and a SHA-256 manifest, and restoring always takes a safety backup of
the current data first.

Restore replaces only business tables, inside one write transaction on the
live database. Settings, automation tokens, approval requests, the audit log
and internal metadata always stay as they are live, so an old file cannot
resurrect revoked tokens, re-open used approvals, switch off owner
confirmation or rewrite history. Files are read exactly once into a private
staging copy; hashing, validation, approval and the restore all use that copy.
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


# Business tables restored from a backup, parents first. Everything else -
# settings, automation tokens, approval requests, the audit log and internal
# meta - always stays as it is in the live database.
RESTORE_TABLES = ("currencies", "exchange_rates", "accounts", "categories", "subscriptions",
                  "transactions", "budgets", "assets", "credentials", "report_schedules")
PRESERVED = ("settings", "automation_tokens", "approval_requests", "audit_log", "meta")
# A currency that only exists in the backup gets this automation approval
# threshold: every automation transaction in it needs a human approval until
# the owner sets a real threshold.
RECOVERED_CURRENCY_THRESHOLD = 0


def _validate_source_schema(conn: sqlite3.Connection) -> dict[str, list[str]]:
    """Columns to copy per table: exactly the live columns, which the backup
    must all have. Nothing from the backup's DDL, triggers or views is used."""
    cols = {}
    for t in RESTORE_TABLES:
        live = [r[1] for r in conn.execute(f"PRAGMA main.table_info({t})")]
        src = {r[1] for r in conn.execute(f"PRAGMA src.table_info({t})")}
        if not live or not src or not set(live) <= src:
            raise AppError("err_backup_invalid", file="", reason=f"schema:{t}")
        cols[t] = live
    return cols


def _recheck_authority(ledger, appr: int | None, params_hash: str) -> None:
    """Inside the live write transaction: the token must still be valid and the
    approval still approved, unexpired and for this exact restore; then it is
    consumed in the same transaction."""
    a = ledger.actor
    if a.is_owner:
        return
    t = ledger.conn.execute("SELECT revoked_at FROM automation_tokens WHERE id=?",
                            (a.token_id,)).fetchone()
    if t is None or t[0]:
        raise PermissionDenied("err_token_invalid")
    r = ledger.conn.execute("SELECT * FROM approval_requests WHERE id=?", (appr,)).fetchone()
    if r is None or r["token_id"] != a.token_id or r["op_hash"] != params_hash:
        raise PermissionDenied("err_approval_invalid", reason="operation_mismatch")
    if r["status"] != "approved":
        raise PermissionDenied("err_approval_invalid", reason=r["status"])
    if r["expires_at"] < now_iso():
        raise PermissionDenied("err_approval_invalid", reason="expired")
    ledger._consume(appr)


def restore_backup(ledger, path, approval_id: int | None = None) -> dict:
    """Restore business records from a verified backup.

    The backup's bytes are read once into a staging copy, which is verified and
    attached read-only-in-practice (never written) with trusted_schema OFF.
    Inside one BEGIN IMMEDIATE transaction on the live database the automation
    authority is re-checked, business tables are replaced (children deleted
    first, parents inserted first, live column lists only), the approval is
    consumed and the restore is audited. Any failure rolls everything back."""
    from .ledger import op_hash
    path = Path(path)
    staged = stage_copy(ledger, path)
    attached = False
    try:
        check = verify_backup(staged, expected_sha=_manifest_sha(path), name=path.name)
        if not check["ok"]:
            raise AppError("err_backup_invalid", file=path.name, reason=check.get("error", ""))
        params = {"file": path.name, "sha256": check["sha256"]}
        appr = ledger._authorize("backup:write", "backup.restore", params, True, approval_id)
        safety = create_backup(ledger, reason="pre-restore")
        conn = ledger.conn
        conn.execute("PRAGMA trusted_schema = OFF")
        conn.execute("ATTACH DATABASE ? AS src", (str(staged),))
        attached = True
        cols = _validate_source_schema(conn)
        with db.transaction(conn):
            _recheck_authority(ledger, appr, op_hash("backup.restore", params))
            thresholds = {r[0]: r[1] for r in conn.execute(
                "SELECT code, approval_threshold_minor FROM main.currencies")}
            for t in reversed(RESTORE_TABLES):
                conn.execute(f"DELETE FROM main.{t}")
            for t in RESTORE_TABLES:
                cl = ", ".join(cols[t])
                conn.execute(f"INSERT INTO main.{t}({cl}) SELECT {cl} FROM src.{t}")
            # live thresholds win; currencies only in the backup get a safe default
            for code, in conn.execute("SELECT code FROM main.currencies").fetchall():
                thr = thresholds[code] if code in thresholds else RECOVERED_CURRENCY_THRESHOLD
                conn.execute("UPDATE main.currencies SET approval_threshold_minor=? "
                             "WHERE code=?", (thr, code))
            bad = conn.execute("PRAGMA main.foreign_key_check").fetchall()
            if bad:
                raise AppError("err_backup_invalid", file=path.name, reason="foreign_keys")
            base = ledger.get_setting("base_currency")
            if not conn.execute("SELECT 1 FROM main.currencies WHERE code=?",
                                (base,)).fetchone():
                raise AppError("err_backup_invalid", file=path.name,
                               reason=f"missing base currency {base}")
            # secrets live in this computer's vault: reflect what is really there
            for cid, uid in conn.execute("SELECT id, uid FROM main.credentials").fetchall():
                has = ledger.secrets.get(ledger._secret_key(uid)) is not None
                conn.execute("UPDATE main.credentials SET has_secret=? WHERE id=?",
                             (int(has), cid))
            ledger._audit("backup.restore", "backup", path.name,
                          {"sha256": check["sha256"], "safety_backup": safety["file"],
                           "restored_tables": list(RESTORE_TABLES),
                           "kept_from_live": list(PRESERVED)}, appr)
    finally:
        if attached:
            try:
                ledger.conn.execute("DETACH DATABASE src")
            except sqlite3.Error:
                pass
        cleanup(staged)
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
