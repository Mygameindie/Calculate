"""Per-device SQLite cache and outbox.

* ``records`` keeps the last server version of every record (``server_data``,
  ``server_revision``, ``server_hash``) and, while local changes are not yet
  confirmed, the local view (``local_data``).
* ``outbox`` holds operations with stable UUIDs. They are sent in order; a
  retry re-sends the same ``op_id`` so the server never applies it twice.
* ``conflicts`` lists rejected-by-revision changes until the user resolves
  them; nothing is silently overwritten.

The file is separate from the Account Manager ledger database.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from accountmanager.errors import NotFound, PermissionDenied, ValidationError

from . import models, roles
from .analytics import Dataset

SCHEMA_VERSION = 1
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS records (
    entity TEXT NOT NULL, id TEXT NOT NULL,
    server_revision INTEGER NOT NULL DEFAULT 0,
    server_data TEXT, server_hash TEXT,
    local_data TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (entity, id));
CREATE TABLE IF NOT EXISTS outbox (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    op_id TEXT NOT NULL UNIQUE, op TEXT NOT NULL, entity TEXT NOT NULL,
    record_id TEXT NOT NULL, base_revision INTEGER, after_op TEXT,
    payload TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_outbox_record ON outbox(entity, record_id);
CREATE TABLE IF NOT EXISTS conflicts (
    op_id TEXT PRIMARY KEY, entity TEXT NOT NULL, record_id TEXT NOT NULL,
    local_payload TEXT NOT NULL, server_data TEXT, server_revision INTEGER,
    reason TEXT NOT NULL, created_at TEXT NOT NULL,
    resolved_at TEXT, resolution TEXT);
CREATE TABLE IF NOT EXISTS sync_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, level TEXT NOT NULL,
    event TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '');
"""
OPEN_STATES = ("pending", "conflict", "blocked")
DEFAULT_CURRENCIES = [("THB", "Thai Baht", "฿", 2), ("USD", "US Dollar", "$", 2),
                      ("EUR", "Euro", "€", 2), ("JPY", "Japanese Yen", "¥", 0)]


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


class LocalStore:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(str(self.path), timeout=15, isolation_level=None,
                                    check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.execute("PRAGMA synchronous = FULL")
        with self.tx():
            for stmt in SCHEMA.split(";"):
                if stmt.strip():
                    self.conn.execute(stmt)
            if self.meta("schema_version") is None:
                self.set_meta("schema_version", str(SCHEMA_VERSION))
            if self.meta("device_id") is None:
                self.set_meta("device_id", str(uuid.uuid4()))
        self._listeners = []

    def close(self) -> None:
        with self.lock:
            self.conn.close()

    @contextmanager
    def tx(self):
        with self.lock:
            if self.conn.in_transaction:
                yield self.conn
                return
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield self.conn
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise
            else:
                self.conn.execute("COMMIT")

    # ------------------------------------------------------------------ meta
    def meta(self, key: str, default=None):
        with self.lock:
            r = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return r[0] if r else default

    def set_meta(self, key: str, value) -> None:
        with self.lock:
            if value is None:
                self.conn.execute("DELETE FROM meta WHERE key=?", (key,))
            else:
                self.conn.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) "
                                  "DO UPDATE SET value=excluded.value", (key, str(value)))

    @property
    def device_id(self) -> str:
        return self.meta("device_id")

    @property
    def role(self) -> str:
        return self.meta("role", "")

    def can(self, permission: str) -> bool:
        return roles.allowed(self.role, permission)

    def log(self, event: str, detail: str = "", level: str = "info") -> None:
        with self.lock:
            self.conn.execute("INSERT INTO sync_log(ts, level, event, detail) VALUES(?,?,?,?)",
                              (now(), level, event, detail[:2000]))
            self.conn.execute("DELETE FROM sync_log WHERE id <= (SELECT MAX(id) FROM sync_log)"
                              " - 2000")

    def sync_log(self, limit: int = 200) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.conn.execute(
                "SELECT * FROM sync_log ORDER BY id DESC LIMIT ?", (limit,))]

    # ------------------------------------------------------------------ reads
    def _view(self, r) -> dict | None:
        raw = r["local_data"] if r["local_data"] is not None else r["server_data"]
        if raw is None:
            return None
        d = json.loads(raw)
        d["id"] = r["id"]
        d["_revision"] = r["server_revision"]
        d["_pending"] = r["local_data"] is not None
        return d

    def get(self, entity: str, rid: str) -> dict:
        with self.lock:
            r = self.conn.execute("SELECT * FROM records WHERE entity=? AND id=?",
                                  (entity, rid)).fetchone()
        v = self._view(r) if r else None
        if v is None:
            raise NotFound("err_not_found", entity=entity, id=rid)
        return v

    def find(self, entity: str, rid: str) -> dict | None:
        try:
            return self.get(entity, rid)
        except NotFound:
            return None

    def all(self, entity: str) -> list[dict]:
        with self.lock:
            rows = self.conn.execute("SELECT * FROM records WHERE entity=?", (entity,)).fetchall()
        return [v for v in (self._view(r) for r in rows) if v is not None]

    def currencies(self) -> dict[str, dict]:
        cur = {c["id"]: c for c in self.all("currencies")}
        for code, name, sym, dec in DEFAULT_CURRENCIES:
            cur.setdefault(code, {"id": code, "name": name, "symbol": sym, "decimals": dec,
                                  "active": True, "_builtin": True})
        return cur

    def dataset(self) -> Dataset:
        recs = {e: self.all(e) for e in models.ENTITIES}
        ds = Dataset.from_records(recs)
        ds.currencies = self.currencies()
        return ds

    # ------------------------------------------------------------------ writes
    def _require(self, permission: str) -> None:
        # local check mirrors the server; the server decides in the end
        if self.role and not self.can(permission):
            raise PermissionDenied("err_c_permission", permission=permission)

    def _set_local(self, entity: str, rid: str, data: dict) -> None:
        clean = {k: v for k, v in data.items() if not k.startswith("_") and k != "id"}
        self.conn.execute(
            "INSERT INTO records(entity, id, local_data, updated_at) VALUES(?,?,?,?) "
            "ON CONFLICT(entity, id) DO UPDATE SET local_data=excluded.local_data, "
            "updated_at=excluded.updated_at", (entity, rid, models.canonical(clean), now()))

    def _last_open_op(self, entity: str, rid: str):
        return self.conn.execute(
            "SELECT * FROM outbox WHERE entity=? AND record_id=? AND status IN "
            "('pending','conflict','blocked') ORDER BY seq DESC LIMIT 1", (entity, rid)).fetchone()

    def _queue(self, op: str, entity: str, rid: str, payload: dict, base: int | None,
               after: str | None) -> str:
        op_id = str(uuid.uuid4())
        status = "pending"
        if after:
            prev = self.conn.execute("SELECT status FROM outbox WHERE op_id=?",
                                     (after,)).fetchone()
            if prev and prev["status"] in ("conflict", "blocked"):
                status = "blocked"
        self.conn.execute(
            "INSERT INTO outbox(op_id, op, entity, record_id, base_revision, after_op, payload,"
            " status, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (op_id, op, entity, rid, base, after, models.canonical(payload), status, now(), now()))
        return op_id

    def _dependency(self, entity: str, rid: str):
        """(base_revision, after_op) for a new change of this record."""
        last = self._last_open_op(entity, rid)
        if last is not None:
            return None, last["op_id"]
        r = self.conn.execute("SELECT server_revision FROM records WHERE entity=? AND id=?",
                              (entity, rid)).fetchone()
        return (r["server_revision"] if r else 0), None

    def create(self, entity: str, data: dict, rid: str | None = None) -> str:
        perm = {"customers": "customers:write", "products": "products:write",
                "orders": "orders:write", "currencies": "currencies:write",
                "payments": "payments:record"}[entity]
        if entity == "payments" and data.get("kind") == "refund":
            perm = "payments:refund"
        self._require(perm)
        rid = rid or (str(data.get("code") or "").upper() if entity == "currencies"
                      else models.new_id())
        with self.tx():
            if self.find(entity, rid) is not None:
                raise ValidationError("err_c_duplicate", id=rid)
            rec = models.normalize(entity, data, None, currencies=self.currencies())
            self._check_refs(entity, rec)
            self._set_local(entity, rid, rec)
            dep_after = None
            if entity == "payments":
                last = self._last_open_op("orders", rec["order_id"])
                dep_after = last["op_id"] if last is not None else None
            payload = {k: v for k, v in data.items() if k not in models.SERVER_FIELDS
                       and not k.startswith("_") and k != "id"}
            op_id = self._queue("create", entity, rid, payload, None, dep_after)
        self.log("queued", f"create {entity} {rid} op={op_id}")
        return rid

    def update(self, entity: str, rid: str, patch: dict) -> str:
        if entity == "payments":
            raise ValidationError("err_c_payment_immutable")
        perm = {"customers": "customers:write", "products": "products:write",
                "orders": "orders:write", "currencies": "currencies:write"}[entity]
        self._require(perm)
        if entity == "customers" and "archived" in patch:
            self._require("customers:archive")
        if entity == "orders" and patch.get("status") == "cancelled":
            self._require("orders:cancel")
        patch = {k: v for k, v in patch.items() if k not in models.SERVER_FIELDS
                 and not k.startswith("_") and k != "id"}
        with self.tx():
            cur = self.get(entity, rid)
            if entity == "customers" and cur.get("erased"):
                raise ValidationError("err_c_erased")
            existing = {k: v for k, v in cur.items() if not k.startswith("_") and k != "id"}
            rec = models.normalize(entity, patch, existing, currencies=self.currencies())
            self._check_refs(entity, rec)
            self._set_local(entity, rid, rec)
            base, after = self._dependency(entity, rid)
            op_id = self._queue("update", entity, rid, patch, base, after)
        self.log("queued", f"update {entity} {rid} op={op_id}")
        return op_id

    def erase_customer(self, rid: str) -> str:
        self._require("customers:erase")
        with self.tx():
            cur = self.get("customers", rid)
            existing = {k: v for k, v in cur.items() if not k.startswith("_") and k != "id"}
            self._set_local("customers", rid, models.erase_customer(existing))
            base, after = self._dependency("customers", rid)
            return self._queue("erase", "customers", rid, {"confirm": rid}, base, after)

    def _check_refs(self, entity: str, rec: dict) -> None:
        if entity == "orders" and self.find("customers", rec["customer_id"]) is None:
            raise ValidationError("err_c_customer_missing")
        if entity == "payments":
            o = self.find("orders", rec["order_id"])
            if o is None:
                raise ValidationError("err_c_order_missing")
            if o["currency"] != rec["currency"]:
                raise ValidationError("err_c_payment_currency")
            if o.get("status") == "cancelled" and rec["kind"] == "payment":
                raise ValidationError("err_c_order_cancelled")
            st = self.dataset().order_state(o)
            if rec["kind"] == "payment" and rec["amount_minor"] > max(0, st["balance_minor"]):
                raise ValidationError("err_c_overpayment")
            if rec["kind"] == "refund" and rec["amount_minor"] > st["net_paid_minor"]:
                raise ValidationError("err_c_refund_too_large")

    # ------------------------------------------------------------------ outbox
    def pending_ops(self, limit: int = 100) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.conn.execute(
                "SELECT * FROM outbox WHERE status='pending' ORDER BY seq LIMIT ?", (limit,))]

    def outbox(self, include_done: bool = False) -> list[dict]:
        q = "SELECT * FROM outbox" + ("" if include_done else
                                      " WHERE status IN ('pending','conflict','blocked','rejected')")
        with self.lock:
            return [dict(r) for r in self.conn.execute(q + " ORDER BY seq")]

    def counts(self) -> dict:
        with self.lock:
            rows = self.conn.execute("SELECT status, COUNT(*) n FROM outbox GROUP BY status")
            c = {r["status"]: r["n"] for r in rows}
            c["open_conflicts"] = self.conn.execute(
                "SELECT COUNT(*) FROM conflicts WHERE resolved_at IS NULL").fetchone()[0]
        return c

    def mark_attempt(self, op_ids: list[str], error: str = "") -> None:
        with self.tx():
            for oid in op_ids:
                self.conn.execute("UPDATE outbox SET attempts=attempts+1, last_error=?, "
                                  "updated_at=? WHERE op_id=?", (error[:500], now(), oid))

    def _store_server(self, entity: str, rid: str, rec: dict) -> None:
        data = rec["data"]
        if rec.get("hash") and models.record_hash(data) != rec["hash"]:
            raise ValidationError("err_c_integrity", id=rid)
        self.conn.execute(
            "INSERT INTO records(entity, id, server_revision, server_data, server_hash, "
            "updated_at) VALUES(?,?,?,?,?,?) ON CONFLICT(entity, id) DO UPDATE SET "
            "server_revision=excluded.server_revision, server_data=excluded.server_data, "
            "server_hash=excluded.server_hash, updated_at=excluded.updated_at "
            "WHERE excluded.server_revision >= records.server_revision",
            (entity, rid, int(rec["revision"]), models.canonical(data), rec.get("hash"), now()))

    def _settle(self, entity: str, rid: str) -> None:
        """Drop the local view once no open operation is left for the record."""
        if self._last_open_op(entity, rid) is None:
            self.conn.execute("UPDATE records SET local_data=NULL WHERE entity=? AND id=?",
                              (entity, rid))
            self.conn.execute("DELETE FROM records WHERE entity=? AND id=? AND "
                              "server_data IS NULL", (entity, rid))

    def apply_result(self, op: dict, res: dict) -> None:
        """Record what the server did with one operation."""
        status = res.get("status")
        with self.tx():
            if status in ("applied", "duplicate"):
                self.conn.execute("UPDATE outbox SET status='applied', last_error='', "
                                  "updated_at=? WHERE op_id=?", (now(), op["op_id"]))
                if res.get("record"):
                    self._store_server(op["entity"], op["record_id"], res["record"])
                self._settle(op["entity"], op["record_id"])
            elif status == "conflict":
                self.conn.execute("UPDATE outbox SET status='conflict', last_error=?, "
                                  "updated_at=? WHERE op_id=?",
                                  (res.get("error", "revision"), now(), op["op_id"]))
                rec = res.get("record")
                if rec:
                    self._store_server(op["entity"], op["record_id"], rec)
                self.conn.execute(
                    "INSERT OR REPLACE INTO conflicts(op_id, entity, record_id, local_payload, "
                    "server_data, server_revision, reason, created_at) VALUES(?,?,?,?,?,?,?,?)",
                    (op["op_id"], op["entity"], op["record_id"], op["payload"],
                     models.canonical(rec["data"]) if rec else None,
                     rec["revision"] if rec else None, res.get("error", "revision"), now()))
                self._block_after(op)
            elif status == "blocked":
                self.conn.execute("UPDATE outbox SET status='blocked', last_error=?, "
                                  "updated_at=? WHERE op_id=?",
                                  (res.get("error", "dependency"), now(), op["op_id"]))
            else:  # rejected: validation or permission. Local view is rolled back.
                self.conn.execute("UPDATE outbox SET status='rejected', last_error=?, "
                                  "updated_at=? WHERE op_id=?",
                                  (res.get("error", "rejected"), now(), op["op_id"]))
                self._block_after(op)
                self._rebuild_local(op["entity"], op["record_id"])
        lvl = "info" if status in ("applied", "duplicate") else "warning"
        self.log(f"op_{status}", f"{op['op']} {op['entity']} {op['record_id']} "
                 f"{res.get('error', '')}", lvl)

    def _block_after(self, op: dict) -> None:
        self.conn.execute("UPDATE outbox SET status='blocked', updated_at=? WHERE "
                          "status='pending' AND after_op=?", (now(), op["op_id"]))
        # anything depending on a blocked op is blocked too
        while True:
            n = self.conn.execute(
                "UPDATE outbox SET status='blocked' WHERE status='pending' AND after_op IN "
                "(SELECT op_id FROM outbox WHERE status IN ('blocked','conflict','rejected'))"
            ).rowcount
            if not n:
                break

    def _rebuild_local(self, entity: str, rid: str) -> None:
        """Re-apply the still-open local changes on top of the server version."""
        r = self.conn.execute("SELECT server_data FROM records WHERE entity=? AND id=?",
                              (entity, rid)).fetchone()
        base = json.loads(r["server_data"]) if r and r["server_data"] else None
        ops = self.conn.execute(
            "SELECT * FROM outbox WHERE entity=? AND record_id=? AND status IN "
            "('pending','blocked','conflict') ORDER BY seq", (entity, rid)).fetchall()
        view = base
        for o in ops:
            p = json.loads(o["payload"])
            try:
                if o["op"] == "erase":
                    view = models.erase_customer(view or {})
                else:
                    view = models.normalize(entity, p, view if o["op"] == "update" else None,
                                            currencies=self.currencies())
            except Exception:  # noqa: BLE001 - leave as is; the server will decide
                continue
        if ops and view is not None:
            self._set_local(entity, rid, view)
        else:
            self.conn.execute("UPDATE records SET local_data=NULL WHERE entity=? AND id=?",
                              (entity, rid))
            self.conn.execute("DELETE FROM records WHERE entity=? AND id=? AND server_data IS "
                              "NULL", (entity, rid))

    # ------------------------------------------------------------------ pull
    def apply_changes(self, changes: list[dict]) -> int:
        n = 0
        with self.tx():
            for ch in changes:
                self._store_server(ch["entity"], ch["id"], ch)
                if self._last_open_op(ch["entity"], ch["id"]) is None:
                    self.conn.execute("UPDATE records SET local_data=NULL WHERE entity=? AND "
                                      "id=?", (ch["entity"], ch["id"]))
                n += 1
        return n

    def reset_server_state(self) -> None:
        """New server epoch (restore): forget server versions, keep open local work."""
        with self.tx():
            self.conn.execute("UPDATE records SET server_data=NULL, server_hash=NULL, "
                              "server_revision=0")
            self.conn.execute("DELETE FROM records WHERE local_data IS NULL")
            self.set_meta("cursor", "0")
        self.log("epoch_reset", "server data was restored; downloading everything again",
                 "warning")

    def integrity_digest(self) -> tuple[dict, str]:
        import hashlib
        with self.lock:
            rows = self.conn.execute(
                "SELECT entity, id, server_revision, server_hash FROM records WHERE "
                "server_data IS NOT NULL ORDER BY entity, id").fetchall()
        h = hashlib.sha256()
        counts: dict[str, int] = {}
        for r in rows:
            counts[r["entity"]] = counts.get(r["entity"], 0) + 1
            h.update(f"{r['entity']}:{r['id']}:{r['server_revision']}:{r['server_hash']}\n"
                     .encode())
        return counts, h.hexdigest()

    # ------------------------------------------------------------------ conflicts
    def conflicts(self, open_only: bool = True) -> list[dict]:
        q = "SELECT * FROM conflicts" + (" WHERE resolved_at IS NULL" if open_only else "")
        with self.lock:
            return [dict(r) for r in self.conn.execute(q + " ORDER BY created_at")]

    def resolve_conflict(self, op_id: str, keep: str) -> str | None:
        """keep='server': drop my change (and changes queued after it).
        keep='mine': re-apply my change on top of the current server version."""
        if keep not in ("server", "mine"):
            raise ValidationError("err_choice_invalid", field="keep", value=keep)
        with self.tx():
            c = self.conn.execute("SELECT * FROM conflicts WHERE op_id=? AND resolved_at IS "
                                  "NULL", (op_id,)).fetchone()
            if c is None:
                raise NotFound("err_not_found", entity="conflict", id=op_id)
            ent, rid = c["entity"], c["record_id"]
            chain = self.conn.execute(
                "SELECT * FROM outbox WHERE entity=? AND record_id=? AND status IN "
                "('conflict','blocked') ORDER BY seq", (ent, rid)).fetchall()
            self.conn.execute("UPDATE outbox SET status='discarded', updated_at=? WHERE "
                              "entity=? AND record_id=? AND status IN ('conflict','blocked')",
                              (now(), ent, rid))
            self.conn.execute("UPDATE conflicts SET resolved_at=?, resolution=? WHERE op_id=?",
                              (now(), keep, op_id))
            new_op = None
            if keep == "mine":
                merged: dict = {}
                for o in chain:
                    if o["op"] == "update":
                        merged.update(json.loads(o["payload"]))
                if merged:
                    rev = self.conn.execute("SELECT server_revision FROM records WHERE entity=? "
                                            "AND id=?", (ent, rid)).fetchone()
                    new_op = self._queue("update", ent, rid, merged,
                                         rev["server_revision"] if rev else 0, None)
            # unblock other records' ops that only waited on this chain
            self.conn.execute("UPDATE outbox SET status='pending', after_op=NULL WHERE "
                              "status='blocked' AND after_op IN (SELECT op_id FROM outbox "
                              "WHERE status='discarded')")
            self._rebuild_local(ent, rid)
        self.log("conflict_resolved", f"{ent} {rid} keep={keep}")
        return new_op

    def discard_rejected(self, op_id: str) -> None:
        with self.tx():
            o = self.conn.execute("SELECT * FROM outbox WHERE op_id=? AND status='rejected'",
                                  (op_id,)).fetchone()
            if o is None:
                raise NotFound("err_not_found", entity="operation", id=op_id)
            self.conn.execute("UPDATE outbox SET status='discarded' WHERE op_id=?", (op_id,))
            self._rebuild_local(o["entity"], o["record_id"])

    # ------------------------------------------------------------------ backup
    def backup_to(self, target: Path) -> Path:
        target = Path(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        dst = sqlite3.connect(str(target))
        try:
            with self.lock:
                self.conn.backup(dst)
            ok = dst.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        finally:
            dst.close()
        if not ok:
            raise ValidationError("err_backup_corrupt", file=target.name)
        return target

    def restore_from(self, source: Path, expected_sha256: str | None = None) -> None:
        """Replace this cache with a backup copy (the current file is kept as
        .pre-restore.bak). The source bytes are read exactly once into a private
        staging copy; validation and the restore both use that copy."""
        source = Path(source)
        if not source.is_file():
            raise ValidationError("err_file_missing", file=str(source))
        staged = self.path.parent / f".restore-{uuid.uuid4().hex}.db"
        blob = source.read_bytes()
        staged.write_bytes(blob)
        try:
            if expected_sha256:
                import hashlib
                if hashlib.sha256(blob).hexdigest() != expected_sha256:
                    raise ValidationError("err_backup_invalid", file=source.name,
                                          reason="checksum_mismatch")
            test = sqlite3.connect(str(staged))
            try:
                if test.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise ValidationError("err_backup_corrupt", file=source.name)
                tables = {r[0] for r in test.execute("SELECT name FROM sqlite_master")}
                if not {"records", "outbox", "meta"} <= tables:
                    raise ValidationError("err_backup_invalid", file=source.name,
                                          reason="schema")
                ver = test.execute("SELECT value FROM meta WHERE key='schema_version'"
                                   ).fetchone()
                if ver is None or int(ver[0]) > SCHEMA_VERSION:
                    raise ValidationError("err_backup_invalid", file=source.name,
                                          reason="schema_newer")
                with self.lock:
                    self.backup_to(self.path.with_suffix(".pre-restore.bak"))
                    test.backup(self.conn)
            except sqlite3.DatabaseError:
                raise ValidationError("err_backup_invalid", file=source.name,
                                      reason="not_sqlite") from None
            finally:
                test.close()
        finally:
            for f in (staged, Path(f"{staged}-wal"), Path(f"{staged}-shm")):
                try:
                    f.unlink()
                except (FileNotFoundError, PermissionError):
                    pass
        self.log("cache_restored", source.name, "warning")

    def is_empty(self) -> bool:
        with self.lock:
            n = self.conn.execute("SELECT (SELECT COUNT(*) FROM records) + "
                                  "(SELECT COUNT(*) FROM outbox)").fetchone()[0]
        return n == 0

    def open_ops(self) -> int:
        with self.lock:
            return self.conn.execute("SELECT COUNT(*) FROM outbox WHERE status IN "
                                     "('pending','conflict','blocked','rejected')").fetchone()[0]

    def wipe(self) -> None:
        """Forget all cached data and queued work (used only after explicit confirmation
        when switching to another server)."""
        with self.tx():
            for t in ("records", "outbox", "conflicts"):
                self.conn.execute(f"DELETE FROM {t}")
            for k in ("cursor", "epoch", "role", "username", "user_id", "last_sync_at",
                      "last_sync_status", "last_sync_error"):
                self.conn.execute("DELETE FROM meta WHERE key=?", (k,))
        self.log("cache_wiped", "", "warning")

    def copy_file(self, target: Path) -> None:
        shutil.copyfile(self.path, target)
