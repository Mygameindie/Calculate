"""Core application service.

Every read and write goes through :class:`Ledger`, which enforces
permissions, human approval for restricted automation operations, exact
money handling and an append-only, hash-chained audit log written in the
same SQLite transaction as the change it describes.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import sqlite3
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path

from . import db
from .dates import add_cycle, now_iso, parse_date, period_range, today
from .entities import ENTITIES, Entity, Field
from .errors import (AppError, ApprovalRequired, NotFound, PermissionDenied,
                     ValidationError)
from .identity import SCOPES, Actor, owner_actor
from .money import CurrencyTotals, convert, parse_amount, parse_rate, to_plain
from .paths import AppPaths, get_paths
from .secrets_store import SecretStore

SYSTEM = Actor("system", "system", "system")
GENESIS = "0" * 64

DEFAULT_SETTINGS = {
    "language": "th",
    "theme": "light",
    "base_currency": "THB",
    "auto_backup_enabled": True,
    "auto_backup_hours": 24,
    "backup_retention": 10,
    "clipboard_clear_seconds": 20,
    "approval_expiry_hours": 24,
    "dashboard_widgets": ["cards", "trend_chart", "category_chart", "budgets",
                          "renewals", "net_worth"],
    "last_backup_at": "",
    "cli_owner_confirm": True,
}
# settings an automation may never change, even with approval
OWNER_ONLY_SETTINGS = {"approval_expiry_hours", "last_backup_at", "cli_owner_confirm"}

DEFAULT_CURRENCIES = [
    ("THB", "Thai Baht", "฿", 2), ("USD", "US Dollar", "$", 2),
    ("EUR", "Euro", "€", 2), ("GBP", "Pound Sterling", "£", 2),
    ("JPY", "Japanese Yen", "¥", 0), ("CNY", "Chinese Yuan", "CN¥", 2),
    ("SGD", "Singapore Dollar", "S$", 2),
]

DEFAULT_CATEGORIES = {
    "th": {"income": ["เงินเดือน", "รายได้จากการขาย", "ดอกเบี้ย", "รายได้อื่น"],
           "expense": ["อาหาร", "เดินทาง", "สาธารณูปโภค", "ค่าเช่า", "ซอฟต์แวร์",
                       "การตลาด", "ค่าใช้จ่ายอื่น"]},
    "en": {"income": ["Salary", "Sales", "Interest", "Other income"],
           "expense": ["Food", "Transport", "Utilities", "Rent", "Software",
                       "Marketing", "Other expense"]},
}

NULLABLE_TEXT = {"external_id", "reported_at", "last_run", "last_file"}
TRUE_WORDS = {"1", "true", "yes", "y", "on", "ใช่", "จริง"}
FALSE_WORDS = {"0", "false", "no", "n", "off", "", "ไม่", "เท็จ", "none"}


def op_hash(operation: str, params: dict) -> str:
    blob = json.dumps({"operation": operation, "params": params}, sort_keys=True,
                      ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _row(r: sqlite3.Row | None) -> dict | None:
    return dict(r) if r is not None else None


class Ledger:
    def __init__(self, paths: AppPaths, actor: Actor | None = None,
                 secret_store: SecretStore | None = None, *, seed: bool = True,
                 seed_language: str = "th"):
        self.paths = paths
        self.conn = db.connect(paths.database)
        db.migrate(self.conn)
        self.actor = SYSTEM
        self.instance_id = self._ensure_instance()
        if seed:
            self._seed(seed_language)
        self.actor = actor or owner_actor()
        self.secrets = secret_store or SecretStore(self.instance_id)
        self._importing = False
        self._bulk_approved = False
        self._uid_map: dict[str, dict[str, int]] = {}

    # ------------------------------------------------------------------ setup
    @classmethod
    def open(cls, root=None, token: str | None = None,
             secret_store: SecretStore | None = None) -> "Ledger":
        led = cls(get_paths(root), secret_store=secret_store)
        if token:
            led.actor = led.authenticate(token)
        return led

    def close(self) -> None:
        try:
            self.conn.close()
        except Exception:
            pass

    def reopen(self) -> None:
        self.close()
        self.conn = db.connect(self.paths.database)
        db.migrate(self.conn)
        self.instance_id = self._ensure_instance()

    def _ensure_instance(self) -> str:
        row = self.conn.execute("SELECT value FROM meta WHERE key='instance_id'").fetchone()
        if row:
            return row["value"]
        iid = uuid.uuid4().hex
        with db.transaction(self.conn):
            self.conn.execute("INSERT OR IGNORE INTO meta(key,value) VALUES('instance_id',?)",
                              (iid,))
        return self.conn.execute(
            "SELECT value FROM meta WHERE key='instance_id'").fetchone()["value"]

    def _seed(self, lang: str) -> None:
        row = self.conn.execute("SELECT value FROM meta WHERE key='seeded'").fetchone()
        if row:
            return
        ts = now_iso()
        with db.transaction(self.conn):
            for code, name, sym, dec in DEFAULT_CURRENCIES:
                self.conn.execute(
                    "INSERT OR IGNORE INTO currencies(uid,code,name,symbol,decimals,active,"
                    "created_at,updated_at) VALUES(?,?,?,?,?,1,?,?)",
                    (uuid.uuid4().hex, code, name, sym, dec, ts, ts))
            cats = DEFAULT_CATEGORIES.get(lang, DEFAULT_CATEGORIES["en"])
            for kind, names in cats.items():
                for n in names:
                    self.conn.execute(
                        "INSERT OR IGNORE INTO categories(uid,name,kind,archived,created_at,"
                        "updated_at) VALUES(?,?,?,0,?,?)", (uuid.uuid4().hex, n, kind, ts, ts))
            for k, v in DEFAULT_SETTINGS.items():
                self.conn.execute("INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)",
                                  (k, json.dumps(v, ensure_ascii=False)))
            self.conn.execute("INSERT INTO meta(key,value) VALUES('seeded',?)", (ts,))
            self._audit("database.initialize", "database", "",
                        {"currencies": [c[0] for c in DEFAULT_CURRENCIES],
                         "category_language": lang})

    def data_version(self) -> int:
        """Changes only when another connection (e.g. the CLI) commits."""
        return int(self.conn.execute("PRAGMA data_version").fetchone()[0])

    # ------------------------------------------------------------------ audit
    def _audit(self, action: str, entity: str, entity_id, details: dict,
               approval_id: int | None = None, conn: sqlite3.Connection | None = None) -> None:
        conn = conn or self.conn
        ts = now_iso()
        prev = conn.execute("SELECT hash FROM audit_log ORDER BY id DESC LIMIT 1").fetchone()
        prev_hash = prev[0] if prev else GENESIS
        a = self.actor
        det = json.dumps(details, ensure_ascii=False, sort_keys=True, default=str)
        h = self._audit_hash(ts, a.type, a.id, a.name, action, entity, str(entity_id or ""),
                             det, approval_id, prev_hash)
        conn.execute(
            "INSERT INTO audit_log(ts,actor_type,actor_id,actor_name,action,entity,entity_id,"
            "details,approval_id,prev_hash,hash) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (ts, a.type, a.id, a.name, action, entity, str(entity_id or ""), det,
             approval_id, prev_hash, h))

    @staticmethod
    def _audit_hash(*parts) -> str:
        payload = json.dumps([p if p is None or isinstance(p, int) else str(p) for p in parts],
                             ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def verify_audit(self) -> dict:
        prev = GENESIS
        count = 0
        for r in self.conn.execute("SELECT * FROM audit_log ORDER BY id"):
            expected = self._audit_hash(r["ts"], r["actor_type"], r["actor_id"],
                                        r["actor_name"], r["action"], r["entity"],
                                        r["entity_id"], r["details"], r["approval_id"], prev)
            if r["prev_hash"] != prev or r["hash"] != expected:
                return {"ok": False, "first_bad_id": r["id"], "checked": count}
            prev = r["hash"]
            count += 1
        return {"ok": True, "first_bad_id": None, "checked": count}

    def audit_log(self, search: str = "", actor_type: str = "", entity: str = "",
                  date_from: str = "", date_to: str = "", limit: int = 1000) -> list[dict]:
        self._require_read("audit:read")
        sql = "SELECT * FROM audit_log WHERE 1=1"
        args: list = []
        if search:
            sql += (" AND (action LIKE ? OR entity LIKE ? OR entity_id LIKE ? OR actor_name LIKE ?"
                    " OR actor_id LIKE ? OR details LIKE ?)")
            args += [f"%{search}%"] * 6
        if actor_type:
            sql += " AND actor_type = ?"
            args.append(actor_type)
        if entity:
            sql += " AND entity = ?"
            args.append(entity)
        if date_from:
            sql += " AND substr(ts,1,10) >= ?"
            args.append(str(parse_date(date_from)))
        if date_to:
            sql += " AND substr(ts,1,10) <= ?"
            args.append(str(parse_date(date_to)))
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(int(limit))
        return [dict(r) for r in self.conn.execute(sql, args)]

    # ------------------------------------------------------- authorization
    def _require_read(self, scope: str) -> None:
        if not self.actor.has(scope):
            raise PermissionDenied("err_scope_missing", scope=scope)

    def _require_owner(self, operation: str) -> None:
        if not self.actor.is_owner:
            raise PermissionDenied("err_owner_only", operation=operation)

    def _authorize(self, scope: str | None, operation: str, params: dict,
                   restricted: bool, approval_id: int | None) -> int | None:
        a = self.actor
        if a.is_owner:
            return None
        if a.type != "automation" or scope is None:
            raise PermissionDenied("err_owner_only", operation=operation)
        if scope not in a.scopes:
            raise PermissionDenied("err_scope_missing", scope=scope)
        if not restricted or self._bulk_approved:
            # inside an approved import/restore the outer approval covers each row
            return None
        h = op_hash(operation, params)
        if approval_id is None:
            rid = self._create_request(operation, params, h)
            raise ApprovalRequired(rid, operation)
        r = self.conn.execute("SELECT * FROM approval_requests WHERE id=?",
                              (int(approval_id),)).fetchone()
        if r is None:
            raise PermissionDenied("err_approval_invalid", reason="not_found")
        if r["token_id"] != a.token_id:
            raise PermissionDenied("err_approval_invalid", reason="other_requester")
        if r["op_hash"] != h:
            raise PermissionDenied("err_approval_invalid", reason="operation_mismatch")
        if r["status"] == "approved" and r["expires_at"] < now_iso():
            with db.transaction(self.conn):
                self.conn.execute("UPDATE approval_requests SET status='expired' WHERE id=?",
                                  (r["id"],))
            raise PermissionDenied("err_approval_invalid", reason="expired")
        if r["status"] != "approved":
            raise PermissionDenied("err_approval_invalid", reason=r["status"])
        return int(r["id"])

    def _consume(self, approval_id: int) -> None:
        cur = self.conn.execute(
            "UPDATE approval_requests SET status='consumed', consumed_at=? "
            "WHERE id=? AND status='approved'", (now_iso(), approval_id))
        if cur.rowcount != 1:
            raise PermissionDenied("err_approval_invalid", reason="already_used")

    def _create_request(self, operation: str, params: dict, h: str) -> int:
        hours = int(self.get_setting("approval_expiry_hours") or 24)
        now = datetime.now().astimezone()
        with db.transaction(self.conn):
            existing = self.conn.execute(
                "SELECT id FROM approval_requests WHERE token_id=? AND op_hash=? AND "
                "status='pending' AND expires_at > ?", (self.actor.token_id, h, now_iso())
            ).fetchone()
            if existing:
                return int(existing["id"])
            cur = self.conn.execute(
                "INSERT INTO approval_requests(token_id,operation,params,op_hash,status,"
                "requested_at,expires_at) VALUES(?,?,?,?, 'pending', ?, ?)",
                (self.actor.token_id, operation,
                 json.dumps(params, ensure_ascii=False, sort_keys=True, default=str), h,
                 now.isoformat(timespec="seconds"),
                 (now + timedelta(hours=hours)).isoformat(timespec="seconds")))
            rid = cur.lastrowid
            self._audit("approval.request", "approval_requests", rid,
                        {"operation": operation, "op_hash": h})
        return int(rid)

    def _write(self, scope, operation, params, restricted, approval_id, fn):
        appr = self._authorize(scope, operation, params, restricted, approval_id)
        with db.transaction(self.conn):
            if appr:
                self._consume(appr)
            return fn(appr)

    # ------------------------------------------------------- tokens & approvals
    def create_token(self, name: str, scopes: list[str]) -> dict:
        self._require_owner("token.create")
        name = (name or "").strip()
        if not name:
            raise ValidationError("err_required", field="name")
        bad = [s for s in scopes if s not in SCOPES]
        if bad:
            raise ValidationError("err_scope_unknown", scope=",".join(bad))
        if not scopes:
            raise ValidationError("err_required", field="scopes")
        token = "am_" + secrets.token_urlsafe(32)
        th = hashlib.sha256(token.encode()).hexdigest()
        with db.transaction(self.conn):
            cur = self.conn.execute(
                "INSERT INTO automation_tokens(uid,name,token_hash,token_prefix,scopes,"
                "created_at,created_by) VALUES(?,?,?,?,?,?,?)",
                (uuid.uuid4().hex, name, th, token[:7], json.dumps(sorted(set(scopes))),
                 now_iso(), self.actor.id))
            tid = cur.lastrowid
            self._audit("token.create", "automation_tokens", tid,
                        {"name": name, "scopes": sorted(set(scopes)), "prefix": token[:7]})
        return {"id": tid, "token": token, "name": name, "scopes": sorted(set(scopes))}

    def revoke_token(self, token_id: int) -> None:
        self._require_owner("token.revoke")
        r = self.conn.execute("SELECT * FROM automation_tokens WHERE id=?",
                              (int(token_id),)).fetchone()
        if r is None:
            raise NotFound("err_not_found", entity="automation_tokens", id=token_id)
        with db.transaction(self.conn):
            self.conn.execute("UPDATE automation_tokens SET revoked_at=? WHERE id=?",
                              (now_iso(), r["id"]))
            self.conn.execute("UPDATE approval_requests SET status='denied', decided_at=?, "
                              "decided_by=?, note='token revoked' WHERE token_id=? AND "
                              "status IN ('pending','approved')",
                              (now_iso(), self.actor.id, r["id"]))
            self._audit("token.revoke", "automation_tokens", r["id"], {"name": r["name"]})

    def list_tokens(self) -> list[dict]:
        self._require_owner("token.list")
        out = []
        for r in self.conn.execute("SELECT id,uid,name,token_prefix,scopes,created_at,"
                                   "created_by,last_used_at,revoked_at FROM automation_tokens "
                                   "ORDER BY id"):
            d = dict(r)
            d["scopes"] = json.loads(d["scopes"])
            out.append(d)
        return out

    def authenticate(self, token: str) -> Actor:
        th = hashlib.sha256((token or "").strip().encode()).hexdigest()
        r = self.conn.execute("SELECT * FROM automation_tokens WHERE token_hash=?",
                              (th,)).fetchone()
        if r is None or r["revoked_at"]:
            raise PermissionDenied("err_token_invalid")
        with db.transaction(self.conn):
            self.conn.execute("UPDATE automation_tokens SET last_used_at=? WHERE id=?",
                              (now_iso(), r["id"]))
        return Actor("automation", f"token:{r['id']}:{r['token_prefix']}", r["name"],
                     int(r["id"]), frozenset(json.loads(r["scopes"])))

    def list_approvals(self, status: str = "") -> list[dict]:
        if not self.actor.is_owner:
            sql, args = "SELECT * FROM approval_requests WHERE token_id=?", [self.actor.token_id]
        else:
            sql, args = ("SELECT r.*, t.name AS token_name FROM approval_requests r "
                         "LEFT JOIN automation_tokens t ON t.id=r.token_id WHERE 1=1", [])
        if status:
            sql += " AND status=?"
            args.append(status)
        sql += " ORDER BY id DESC"
        now = now_iso()
        out = []
        for r in self.conn.execute(sql, args):
            d = dict(r)
            d["params"] = json.loads(d["params"])
            if d["status"] in ("pending", "approved") and d["expires_at"] < now:
                d["status"] = "expired"
            out.append(d)
        return out

    def get_approval(self, request_id: int) -> dict:
        for d in self.list_approvals():
            if d["id"] == int(request_id):
                return d
        raise NotFound("err_not_found", entity="approval_requests", id=request_id)

    def decide_approval(self, request_id: int, approve: bool, note: str = "") -> None:
        self._require_owner("approval.decide")
        r = self.conn.execute("SELECT * FROM approval_requests WHERE id=?",
                              (int(request_id),)).fetchone()
        if r is None:
            raise NotFound("err_not_found", entity="approval_requests", id=request_id)
        if r["status"] != "pending":
            raise ValidationError("err_approval_not_pending", status=r["status"])
        if r["expires_at"] < now_iso():
            with db.transaction(self.conn):
                self.conn.execute("UPDATE approval_requests SET status='expired' WHERE id=?",
                                  (r["id"],))
            raise ValidationError("err_approval_not_pending", status="expired")
        status = "approved" if approve else "denied"
        with db.transaction(self.conn):
            self.conn.execute("UPDATE approval_requests SET status=?, decided_at=?, "
                              "decided_by=?, note=? WHERE id=? AND status='pending'",
                              (status, now_iso(), self.actor.id, note, r["id"]))
            self._audit(f"approval.{status}", "approval_requests", r["id"],
                        {"operation": r["operation"], "op_hash": r["op_hash"], "note": note})

    # ------------------------------------------------------------- settings
    def get_setting(self, key: str):
        r = self.conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        if r is None:
            return DEFAULT_SETTINGS.get(key)
        return json.loads(r["value"])

    def settings(self) -> dict:
        out = dict(DEFAULT_SETTINGS)
        for r in self.conn.execute("SELECT key, value FROM settings"):
            out[r["key"]] = json.loads(r["value"])
        return out

    def set_setting(self, key: str, value, approval_id: int | None = None,
                    _internal: bool = False) -> None:
        if key not in DEFAULT_SETTINGS:
            raise ValidationError("err_setting_unknown", key=key)
        value = self._validate_setting(key, value)
        if not _internal and key in OWNER_ONLY_SETTINGS:
            self._require_owner(f"settings.{key}")
        old = self.get_setting(key)

        def fn(appr):
            self.conn.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) "
                              "DO UPDATE SET value=excluded.value",
                              (key, json.dumps(value, ensure_ascii=False)))
            if key != "last_backup_at":
                self._audit("settings.update", "settings", key,
                            {"old": old, "new": value}, appr)

        if _internal:
            with db.transaction(self.conn):
                fn(None)
            return
        self._write("settings:write", "settings.update", {"key": key, "value": value},
                    True, approval_id, fn)

    def _validate_setting(self, key, value):
        if key == "language":
            if value not in ("th", "en"):
                raise ValidationError("err_choice_invalid", field=key, value=value)
        elif key == "theme":
            if value not in ("light", "dark"):
                raise ValidationError("err_choice_invalid", field=key, value=value)
        elif key == "base_currency":
            value = str(value).upper()
            self._currency(value)
        elif key in ("auto_backup_enabled", "cli_owner_confirm"):
            value = self._to_bool(value)
        elif key in ("auto_backup_hours", "backup_retention", "clipboard_clear_seconds",
                     "approval_expiry_hours"):
            try:
                value = int(value)
            except (TypeError, ValueError):
                raise ValidationError("err_int_invalid", field=key, value=value) from None
            if value < 1 or value > 100000:
                raise ValidationError("err_int_range", field=key, min=1, max=100000)
        elif key == "dashboard_widgets":
            if isinstance(value, str):
                value = [v.strip() for v in value.split(",") if v.strip()]
            allowed = DEFAULT_SETTINGS["dashboard_widgets"]
            value = [v for v in allowed if v in value]
        elif key == "last_backup_at":
            value = str(value)
        return value

    # ------------------------------------------------------------- currencies
    def currency_map(self) -> dict[str, dict]:
        return {r["code"]: dict(r) for r in self.conn.execute("SELECT * FROM currencies")}

    def _currency(self, code: str) -> dict:
        r = self.conn.execute("SELECT * FROM currencies WHERE code=?",
                              (str(code).upper(),)).fetchone()
        if r is None:
            raise ValidationError("err_currency_unknown", code=code)
        return dict(r)

    def decimals(self, code: str) -> int:
        return int(self._currency(code)["decimals"])

    def fmt(self, minor: int | None, code: str) -> str:
        from .money import format_amount
        if minor is None:
            return ""
        c = self.currency_map().get(code)
        if not c:
            return str(minor)
        return format_amount(minor, c["decimals"], code=code)

    def plain(self, minor: int | None, code: str) -> str:
        if minor is None:
            return ""
        return to_plain(minor, self.decimals(code))

    # ------------------------------------------------------------- generic CRUD
    def entity(self, name: str) -> Entity:
        if name not in ENTITIES:
            raise ValidationError("err_entity_unknown", entity=name)
        return ENTITIES[name]

    def _read_scope(self, ent: Entity) -> str:
        return f"{ent.scope}:read"

    def _write_scope(self, ent: Entity) -> str:
        return f"{ent.scope}:write"

    def get(self, entity: str, rid: int) -> dict:
        ent = self.entity(entity)
        self._require_read(self._read_scope(ent))
        r = self.conn.execute(f"SELECT * FROM {ent.name} WHERE id=?", (int(rid),)).fetchone()
        if r is None:
            raise NotFound("err_not_found", entity=entity, id=rid)
        return self._decorate(ent, [dict(r)])[0]

    def find_by_uid(self, entity: str, uid: str) -> dict | None:
        ent = self.entity(entity)
        r = self.conn.execute(f"SELECT * FROM {ent.name} WHERE uid=?", (uid,)).fetchone()
        return dict(r) if r else None

    def list(self, entity: str, search: str = "", filters: dict | None = None,
             limit: int | None = None, offset: int = 0) -> list[dict]:
        ent = self.entity(entity)
        self._require_read(self._read_scope(ent))
        filters = dict(filters or {})
        where, args = ["1=1"], []
        if search:
            cols = [f"{ent.name}.{c}" for c in ent.search]
            if ent.name == "transactions":
                cols += ["a.name", "c.name", "ta.name"]
            where.append("(" + " OR ".join(f"{c} LIKE ?" for c in cols) + ")")
            args += [f"%{search}%"] * len(cols)
        date_col = {"transactions": "date", "subscriptions": "next_renewal",
                    "exchange_rates": "as_of", "assets": "acquired_date"}.get(ent.name)
        if "date_from" in filters:
            v = filters.pop("date_from")
            if v and date_col:
                where.append(f"{ent.name}.{date_col} >= ?")
                args.append(str(parse_date(v)))
        if "date_to" in filters:
            v = filters.pop("date_to")
            if v and date_col:
                where.append(f"{ent.name}.{date_col} <= ?")
                args.append(str(parse_date(v)))
        if ent.name == "transactions" and filters.get("any_account_id"):
            aid = int(filters.pop("any_account_id"))
            where.append("(transactions.account_id = ? OR transactions.to_account_id = ?)")
            args += [aid, aid]
        filters.pop("any_account_id", None)
        for k, v in filters.items():
            if v is None or v == "":
                continue
            try:
                fl = ent.f(k)
            except KeyError:
                raise ValidationError("err_field_unknown", field=k) from None
            where.append(f"{ent.name}.{fl.name} = ?")
            args.append(int(self._to_bool(v)) if fl.kind == "bool" else v)
        joins = ""
        if ent.name == "transactions":
            joins = (" LEFT JOIN accounts a ON a.id=transactions.account_id"
                     " LEFT JOIN accounts ta ON ta.id=transactions.to_account_id"
                     " LEFT JOIN categories c ON c.id=transactions.category_id")
        order = ", ".join(f"{ent.name}.{p.strip()}" for p in ent.order.split(","))
        sql = f"SELECT {ent.name}.* FROM {ent.name}{joins} WHERE {' AND '.join(where)} " \
              f"ORDER BY {order}"
        if limit:
            sql += f" LIMIT {int(limit)} OFFSET {int(offset)}"
        rows = [dict(r) for r in self.conn.execute(sql, args)]
        return self._decorate(ent, rows)

    def _decorate(self, ent: Entity, rows: list[dict]) -> list[dict]:
        refs = {f.ref for f in ent.fields if f.kind == "ref"}
        maps = {}
        for ref in refs:
            rent = ENTITIES[ref]
            maps[ref] = {r["id"]: (r[rent.display], r["uid"]) for r in
                         self.conn.execute(f"SELECT id, uid, {rent.display} FROM {ref}")}
        for row in rows:
            for f in ent.fields:
                if f.kind == "ref":
                    v = maps[f.ref].get(row.get(f.name))
                    row[f"{f.io_name}_name"] = v[0] if v else ""
                    row[f"{f.io_name}_uid"] = v[1] if v else ""
        if ent.name == "accounts":
            bal = self.account_balances()
            for row in rows:
                row["balance"] = bal.get(row["id"], row["opening_balance_minor"])
        if ent.name == "budgets":
            status = {b["id"]: b for b in self.budget_status()} if rows else {}
            for row in rows:
                st = status.get(row["id"])
                if st:
                    row.update({k: st[k] for k in ("spent", "remaining", "used_percent",
                                                   "status", "period_start", "period_end")})
                else:
                    row.update({"spent": 0, "remaining": row["amount_minor"],
                                "used_percent": 0, "status": "inactive"})
        return rows

    # -- normalization -------------------------------------------------
    @staticmethod
    def _to_bool(v) -> bool:
        if isinstance(v, bool):
            return v
        if isinstance(v, (int, float)):
            return bool(v)
        s = str(v).strip().lower()
        if s in TRUE_WORDS:
            return True
        if s in FALSE_WORDS:
            return False
        raise ValidationError("err_bool_invalid", value=v)

    def _resolve_ref(self, f: Field, value):
        if value is None or value == "":
            return None
        rent = ENTITIES[f.ref]
        mapped = self._uid_map.get(f.ref, {}).get(str(value).strip())
        if mapped is not None:
            return mapped
        if isinstance(value, int) and not isinstance(value, bool):
            r = self.conn.execute(f"SELECT id FROM {rent.name} WHERE id=?", (value,)).fetchone()
        else:
            s = str(value).strip()
            r = self.conn.execute(f"SELECT id FROM {rent.name} WHERE uid=?", (s,)).fetchone()
            if r is None:
                rows = self.conn.execute(f"SELECT id FROM {rent.name} WHERE {rent.display}=?",
                                         (s,)).fetchall()
                if len(rows) > 1:
                    raise ValidationError("err_ref_ambiguous", field=f.io_name, value=s)
                r = rows[0] if rows else None
            if r is None and s.isdigit():
                r = self.conn.execute(f"SELECT id FROM {rent.name} WHERE id=?",
                                      (int(s),)).fetchone()
        if r is None:
            raise ValidationError("err_ref_missing", field=f.io_name, value=value)
        return int(r["id"])

    def _normalize(self, ent: Entity, data: dict, existing: dict | None) -> dict:
        out: dict = {}
        money_raw: dict = {}
        known = {f.name for f in ent.fields} | {f.io_name for f in ent.fields} | {"id", "uid"}
        if ent.name == "credentials":
            known |= {"secret"}
        unknown = [k for k in data if k not in known and not k.endswith(("_name", "_uid"))
                   and k not in ent.extra_columns and k not in ("created_at", "updated_at",
                                                                  "currency_code")]
        if unknown:
            raise ValidationError("err_field_unknown", field=",".join(sorted(unknown)))
        for f in ent.fields:
            if f.name in data:
                key, raw = f.name, data[f.name]
            elif f.io_name in data:
                key, raw = f.io_name, data[f.io_name]
            else:
                continue
            if not f.editable and not self._importing:
                continue
            if f.kind == "money":
                money_raw[f.name] = (key, raw)
                continue
            out[f.name] = self._convert(f, raw)
        merged = dict(existing or {})
        merged.update(out)
        if existing is None:
            for f in ent.fields:
                if f.name not in merged and f.kind != "money":
                    if f.required and f.default is None:
                        raise ValidationError("err_required", field=f.io_name)
                    if f.default is not None:
                        merged[f.name] = self._convert(f, f.default)
                        out[f.name] = merged[f.name]
        # money needs the currency, which may come from a referenced account
        for f in ent.fields:
            if f.kind != "money":
                continue
            if f.name not in money_raw:
                if existing is None:
                    if f.required:
                        raise ValidationError("err_required", field=f.io_name)
                    if f.default is not None:
                        out[f.name] = int(f.default)
                        merged[f.name] = out[f.name]
                continue
            key, raw = money_raw[f.name]
            if raw is None or (isinstance(raw, str) and raw.strip() == ""):
                if f.required:
                    raise ValidationError("err_required", field=f.io_name)
                out[f.name] = None if f.default is None else int(f.default)
                merged[f.name] = out[f.name]
                continue
            code = self._money_currency(f, merged)
            if code is None:
                raise ValidationError("err_required", field=f.currency_from.replace("_id", ""))
            dec = self.decimals(code)
            if key == f.name and isinstance(raw, int) and not isinstance(raw, bool):
                minor = int(raw)
                if minor < 0 and not f.allow_negative:
                    raise ValidationError("err_amount_negative", value=raw)
            else:
                minor = parse_amount(raw, dec, allow_negative=f.allow_negative)
            if f.required and minor == 0 and ent.name != "assets":
                raise ValidationError("err_amount_zero")
            out[f.name] = minor
            merged[f.name] = minor
        return out

    def _money_currency(self, f: Field, merged: dict) -> str | None:
        src = f.currency_from
        if src and src.endswith("_id"):
            aid = merged.get(src)
            if not aid:
                return None
            r = self.conn.execute("SELECT currency FROM accounts WHERE id=?", (aid,)).fetchone()
            return r["currency"] if r else None
        v = merged.get(src)
        return str(v).upper() if v else None

    def _convert(self, f: Field, raw):
        k = f.kind
        if k in ("text", "longtext"):
            s = "" if raw is None else str(raw).strip()
            if f.required and not s:
                raise ValidationError("err_required", field=f.io_name)
            if f.name in NULLABLE_TEXT and not s:
                return None
            if len(s) > 10000:
                raise ValidationError("err_text_too_long", field=f.io_name)
            return s
        if k == "tags":
            if isinstance(raw, (list, tuple)):
                parts = raw
            else:
                parts = ("" if raw is None else str(raw)).split(",")
            seen = []
            for p in parts:
                p = str(p).strip()
                if p and p not in seen:
                    seen.append(p)
            return ",".join(seen)
        if k == "int":
            if raw is None or str(raw).strip() == "":
                if f.required:
                    raise ValidationError("err_required", field=f.io_name)
                return f.default
            try:
                v = int(str(raw).strip())
            except ValueError:
                raise ValidationError("err_int_invalid", field=f.io_name, value=raw) from None
            if (f.min_value is not None and v < f.min_value) or \
                    (f.max_value is not None and v > f.max_value):
                raise ValidationError("err_int_range", field=f.io_name, min=f.min_value,
                                      max=f.max_value)
            return v
        if k == "bool":
            return int(self._to_bool(raw))
        if k == "choice":
            s = "" if raw is None else str(raw).strip().lower()
            if not s and not f.required:
                return f.default
            if s not in f.choices:
                raise ValidationError("err_choice_invalid", field=f.io_name, value=raw)
            return s
        if k == "date":
            if raw is None or str(raw).strip() == "":
                if f.required:
                    raise ValidationError("err_required", field=f.io_name)
                return None
            return parse_date(raw).isoformat()
        if k == "currency":
            if raw is None or str(raw).strip() == "":
                if f.required:
                    raise ValidationError("err_required", field=f.io_name)
                return None
            code = str(raw).strip().upper()
            return self._currency(code)["code"]
        if k == "ref":
            return self._resolve_ref(f, raw)
        if k == "rate":
            return str(parse_rate(raw))
        raise ValidationError("err_field_unknown", field=f.name)  # pragma: no cover

    # -- per-entity rules -----------------------------------------------
    def _validate(self, ent: Entity, merged: dict, existing: dict | None) -> None:
        name = ent.name
        if name == "currencies":
            code = str(merged["code"]).strip().upper()
            merged["code"] = code
            if not re.fullmatch(r"[A-Z0-9]{2,10}", code):
                raise ValidationError("err_currency_code", value=code)
            if existing:
                if existing["code"] != code:
                    raise ValidationError("err_currency_code_immutable")
                if existing["decimals"] != merged["decimals"] and self._currency_in_use(code):
                    raise ValidationError("err_currency_decimals_locked", code=code)
        elif name == "exchange_rates":
            if merged["from_currency"] == merged["to_currency"]:
                raise ValidationError("err_rate_same_currency")
        elif name == "accounts":
            if existing and existing["currency"] != merged["currency"]:
                n = self.conn.execute(
                    "SELECT COUNT(*) FROM transactions WHERE account_id=? OR to_account_id=?",
                    (existing["id"], existing["id"])).fetchone()[0]
                if n:
                    raise ValidationError("err_account_currency_locked")
        elif name == "transactions":
            acc = self.conn.execute("SELECT * FROM accounts WHERE id=?",
                                    (merged["account_id"],)).fetchone()
            merged["currency"] = acc["currency"]
            kind = merged["kind"]
            if kind == "transfer":
                to_id = merged.get("to_account_id")
                if not to_id:
                    raise ValidationError("err_required", field="to_account")
                if to_id == merged["account_id"]:
                    raise ValidationError("err_transfer_same_account")
                to = self.conn.execute("SELECT * FROM accounts WHERE id=?", (to_id,)).fetchone()
                merged["to_currency"] = to["currency"]
                if to["currency"] == acc["currency"]:
                    if merged.get("to_amount_minor") not in (None, merged["amount_minor"]):
                        raise ValidationError("err_transfer_amount_mismatch")
                    merged["to_amount_minor"] = merged["amount_minor"]
                elif not merged.get("to_amount_minor"):
                    raise ValidationError("err_transfer_needs_conversion",
                                          src=acc["currency"], dst=to["currency"])
                merged["category_id"] = None
            else:
                merged["to_account_id"] = None
                merged["to_amount_minor"] = None
                merged["to_currency"] = None
                if merged.get("category_id"):
                    ck = self.conn.execute("SELECT kind FROM categories WHERE id=?",
                                           (merged["category_id"],)).fetchone()["kind"]
                    if ck != kind:
                        raise ValidationError("err_category_kind", kind=kind)
        elif name == "budgets":
            if merged.get("category_id"):
                ck = self.conn.execute("SELECT kind FROM categories WHERE id=?",
                                       (merged["category_id"],)).fetchone()["kind"]
                if ck != "expense":
                    raise ValidationError("err_category_kind", kind="expense")
        elif name == "subscriptions":
            if merged.get("account_id"):
                ac = self.conn.execute("SELECT currency FROM accounts WHERE id=?",
                                       (merged["account_id"],)).fetchone()["currency"]
                if ac != merged["currency"]:
                    raise ValidationError("err_subscription_currency")
            if merged.get("category_id"):
                ck = self.conn.execute("SELECT kind FROM categories WHERE id=?",
                                       (merged["category_id"],)).fetchone()["kind"]
                if ck != "expense":
                    raise ValidationError("err_category_kind", kind="expense")
            if existing is None or existing.get("next_renewal") != merged.get("next_renewal"):
                merged["anchor_day"] = parse_date(merged["next_renewal"]).day

    def _currency_in_use(self, code: str) -> bool:
        for t, c in (("accounts", "currency"), ("transactions", "currency"),
                     ("transactions", "to_currency"), ("budgets", "currency"),
                     ("subscriptions", "currency"), ("assets", "currency"),
                     ("exchange_rates", "from_currency"), ("exchange_rates", "to_currency")):
            if self.conn.execute(f"SELECT 1 FROM {t} WHERE {c}=? LIMIT 1", (code,)).fetchone():
                return True
        return False

    def _is_restricted_write(self, ent: Entity, merged: dict) -> bool:
        if self.actor.is_owner:
            return False
        if ent.scope in ("settings", "credentials"):
            return True
        if ent.name == "transactions":
            for amt_f, cur_f in (("amount_minor", "currency"),
                                 ("to_amount_minor", "to_currency")):
                code = merged.get(cur_f)
                if not code or merged.get(amt_f) is None:
                    continue
                thr = self._currency(code)["approval_threshold_minor"]
                if thr is not None and merged[amt_f] >= thr:
                    return True
        return False

    @staticmethod
    def _diff(before: dict, after: dict) -> dict:
        return {k: [before.get(k), v] for k, v in after.items() if before.get(k) != v}

    def _translate_integrity(self, exc: sqlite3.IntegrityError, ent: Entity):
        msg = str(exc)
        if "UNIQUE" in msg:
            col = msg.split(".")[-1] if "." in msg else ""
            return ValidationError("err_duplicate", entity=ent.name, field=col)
        if "FOREIGN KEY" in msg:
            return ValidationError("err_in_use", entity=ent.name)
        return ValidationError("err_db_constraint", detail=msg)

    def create(self, entity: str, data: dict, approval_id: int | None = None) -> int:
        ent = self.entity(entity)
        data = dict(data)
        secret = data.pop("secret", None) if ent.name == "credentials" else None
        if secret is not None:
            self._require_owner("credential.secret_set")
        uid = str(data.pop("uid", "") or "") if self._importing else ""
        data.pop("id", None)
        vals = self._normalize(ent, data, None)
        merged = dict(vals)
        self._validate(ent, merged, None)
        restricted = self._is_restricted_write(ent, merged)
        params = {"entity": ent.name, "values": merged}

        def fn(appr):
            ts = now_iso()
            row = dict(merged)
            row["uid"] = uid or uuid.uuid4().hex
            row.setdefault("created_at", ts)
            row["updated_at"] = ts
            cols = ", ".join(row)
            try:
                cur = self.conn.execute(
                    f"INSERT INTO {ent.name}({cols}) VALUES({', '.join('?' * len(row))})",
                    list(row.values()))
            except sqlite3.IntegrityError as exc:
                raise self._translate_integrity(exc, ent) from None
            rid = cur.lastrowid
            self._audit(f"{ent.name}.create", ent.name, rid,
                        {"values": {k: v for k, v in row.items()
                                    if k not in ("created_at", "updated_at")}}, appr)
            return rid

        rid = self._write(self._write_scope(ent), f"{ent.name}.create", params, restricted,
                          approval_id, fn)
        if secret:
            self.set_secret(rid, secret)
        return int(rid)

    def _precheck_create(self, entity: str, data: dict, approval_id: int | None) -> None:
        ent = self.entity(entity)
        merged = dict(self._normalize(ent, dict(data), None))
        self._validate(ent, merged, None)
        self._authorize(self._write_scope(ent), f"{ent.name}.create",
                        {"entity": ent.name, "values": merged},
                        self._is_restricted_write(ent, merged), approval_id)

    def update(self, entity: str, rid: int, data: dict, approval_id: int | None = None) -> bool:
        """Update a record; returns True when something changed."""
        ent = self.entity(entity)
        existing = self.conn.execute(f"SELECT * FROM {ent.name} WHERE id=?",
                                     (int(rid),)).fetchone()
        if existing is None:
            raise NotFound("err_not_found", entity=entity, id=rid)
        existing = dict(existing)
        data = dict(data)
        secret = data.pop("secret", None) if ent.name == "credentials" else None
        if secret:
            self._require_owner("credential.secret_set")
        data.pop("id", None)
        data.pop("uid", None)
        vals = self._normalize(ent, data, existing)
        merged = dict(existing)
        merged.update(vals)
        # a stored minor amount cannot silently change meaning when its currency
        # changes to one with a different number of decimals
        for f in ent.fields:
            if f.kind == "money" and f.name not in vals and merged.get(f.name) is not None:
                old_c = self._money_currency(f, existing)
                new_c = self._money_currency(f, merged)
                if old_c and new_c and old_c != new_c and \
                        self.decimals(old_c) != self.decimals(new_c):
                    raise ValidationError("err_money_reenter", field=f.io_name)
        self._validate(ent, merged, existing)
        changes = {k: merged[k] for k in merged if k in existing and merged[k] != existing[k]
                   and k not in ("updated_at",)}
        restricted = self._is_restricted_write(ent, merged)
        params = {"entity": ent.name, "id": int(rid), "changes": changes}

        def fn(appr):
            if not changes:
                return False
            changes["updated_at"] = now_iso()
            sets = ", ".join(f"{k}=?" for k in changes)
            try:
                self.conn.execute(f"UPDATE {ent.name} SET {sets} WHERE id=?",
                                  list(changes.values()) + [int(rid)])
            except sqlite3.IntegrityError as exc:
                raise self._translate_integrity(exc, ent) from None
            diff = self._diff(existing, {k: v for k, v in changes.items() if k != "updated_at"})
            self._audit(f"{ent.name}.update", ent.name, rid, {"changes": diff}, appr)
            return True

        changed = self._write(self._write_scope(ent), f"{ent.name}.update", params,
                              restricted, approval_id, fn)
        if secret:
            self.set_secret(rid, secret)
            changed = True
        return bool(changed)

    def delete(self, entity: str, rid: int, approval_id: int | None = None) -> None:
        ent = self.entity(entity)
        existing = self.conn.execute(f"SELECT * FROM {ent.name} WHERE id=?",
                                     (int(rid),)).fetchone()
        if existing is None:
            raise NotFound("err_not_found", entity=entity, id=rid)
        existing = dict(existing)
        params = {"entity": ent.name, "id": int(rid), "uid": existing["uid"]}
        if ent.name == "currencies" and self._currency_in_use(existing["code"]):
            raise ValidationError("err_in_use", entity=ent.name)
        if ent.name == "accounts":
            n = self.conn.execute("SELECT COUNT(*) FROM transactions WHERE account_id=? OR "
                                  "to_account_id=?", (rid, rid)).fetchone()[0]
            if n:
                raise ValidationError("err_account_has_transactions", count=n)

        def fn(appr):
            try:
                self.conn.execute(f"DELETE FROM {ent.name} WHERE id=?", (int(rid),))
            except sqlite3.IntegrityError as exc:
                raise self._translate_integrity(exc, ent) from None
            self._audit(f"{ent.name}.delete", ent.name, rid, {"values": existing}, appr)

        self._write(self._write_scope(ent), f"{ent.name}.delete", params, True, approval_id, fn)
        if ent.name == "credentials" and existing.get("has_secret"):
            self.secrets.delete(self._secret_key(existing["uid"]))

    # ------------------------------------------------------------- credentials
    @staticmethod
    def _secret_key(uid: str) -> str:
        return f"credential:{uid}"

    def set_secret(self, cred_id: int, value: str) -> None:
        self._require_owner("credential.secret_set")
        r = self.conn.execute("SELECT * FROM credentials WHERE id=?", (int(cred_id),)).fetchone()
        if r is None:
            raise NotFound("err_not_found", entity="credentials", id=cred_id)
        self.secrets.set(self._secret_key(r["uid"]), value)
        with db.transaction(self.conn):
            self.conn.execute("UPDATE credentials SET has_secret=1, updated_at=? WHERE id=?",
                              (now_iso(), r["id"]))
            self._audit("credentials.secret_set", "credentials", r["id"],
                        {"label": r["label"], "vault": self.secrets.backend_name()})

    def get_secret(self, cred_id: int, purpose: str = "reveal") -> str | None:
        self._require_owner("credential.secret_read")
        r = self.conn.execute("SELECT * FROM credentials WHERE id=?", (int(cred_id),)).fetchone()
        if r is None:
            raise NotFound("err_not_found", entity="credentials", id=cred_id)
        value = self.secrets.get(self._secret_key(r["uid"]))
        with db.transaction(self.conn):
            self._audit(f"credentials.secret_{purpose}", "credentials", r["id"],
                        {"label": r["label"], "found": value is not None})
        return value

    def clear_secret(self, cred_id: int) -> None:
        self._require_owner("credential.secret_clear")
        r = self.conn.execute("SELECT * FROM credentials WHERE id=?", (int(cred_id),)).fetchone()
        if r is None:
            raise NotFound("err_not_found", entity="credentials", id=cred_id)
        self.secrets.delete(self._secret_key(r["uid"]))
        with db.transaction(self.conn):
            self.conn.execute("UPDATE credentials SET has_secret=0, updated_at=? WHERE id=?",
                              (now_iso(), r["id"]))
            self._audit("credentials.secret_clear", "credentials", r["id"],
                        {"label": r["label"]})

    # ------------------------------------------------------------- calculations
    def account_balances(self) -> dict[int, int]:
        sql = """
        SELECT a.id, a.opening_balance_minor
          + COALESCE((SELECT SUM(CASE t.kind WHEN 'income' THEN t.amount_minor
                                  ELSE -t.amount_minor END)
                      FROM transactions t WHERE t.account_id = a.id), 0)
          + COALESCE((SELECT SUM(t.to_amount_minor) FROM transactions t
                      WHERE t.to_account_id = a.id AND t.kind = 'transfer'), 0) AS balance
        FROM accounts a"""
        return {r["id"]: int(r["balance"]) for r in self.conn.execute(sql)}

    def summary(self, date_from: str | date | None = None,
                date_to: str | date | None = None) -> dict:
        """Per-currency totals. Currencies are never mixed."""
        self._require_read("reports:read")
        df = str(parse_date(date_from)) if date_from else "0000-01-01"
        dt = str(parse_date(date_to)) if date_to else "9999-12-31"
        balances, income, expense = CurrencyTotals(), CurrencyTotals(), CurrencyTotals()
        assets, liabilities = CurrencyTotals(), CurrencyTotals()
        bal = self.account_balances()
        for r in self.conn.execute("SELECT id, currency FROM accounts WHERE archived=0"):
            balances.add(r["currency"], bal.get(r["id"], 0))
        for r in self.conn.execute(
                "SELECT kind, currency, SUM(amount_minor) s FROM transactions WHERE date>=? AND "
                "date<=? AND kind IN ('income','expense') GROUP BY kind, currency", (df, dt)):
            (income if r["kind"] == "income" else expense).add(r["currency"], r["s"])
        for r in self.conn.execute("SELECT kind, currency, SUM(value_minor) s FROM assets "
                                   "GROUP BY kind, currency"):
            (assets if r["kind"] == "asset" else liabilities).add(r["currency"], r["s"])
        codes = sorted(set(balances.currencies()) | set(income.currencies()) |
                       set(expense.currencies()) | set(assets.currencies()) |
                       set(liabilities.currencies()))
        out = {}
        for c in codes:
            out[c] = {"balance": balances.get(c), "income": income.get(c),
                      "expense": expense.get(c), "net": income.get(c) - expense.get(c),
                      "assets": assets.get(c), "liabilities": liabilities.get(c),
                      "net_worth": balances.get(c) + assets.get(c) - liabilities.get(c)}
        return {"date_from": df if date_from else None, "date_to": dt if date_to else None,
                "currencies": out}

    def latest_rate(self, src: str, dst: str, on: date | None = None):
        on_s = str(on or today())
        r = self.conn.execute("SELECT rate, as_of FROM exchange_rates WHERE from_currency=? AND "
                              "to_currency=? AND as_of<=? ORDER BY as_of DESC, id DESC LIMIT 1",
                              (src, dst, on_s)).fetchone()
        if r:
            return parse_rate(r["rate"]), r["as_of"], False
        r = self.conn.execute("SELECT rate, as_of FROM exchange_rates WHERE from_currency=? AND "
                              "to_currency=? AND as_of<=? ORDER BY as_of DESC, id DESC LIMIT 1",
                              (dst, src, on_s)).fetchone()
        if r:
            from decimal import Decimal, getcontext
            getcontext().prec = 28
            return Decimal(1) / parse_rate(r["rate"]), r["as_of"], True
        return None, None, False

    def converted_summary(self, base: str, metric: str = "net_worth",
                          date_from=None, date_to=None) -> dict:
        """Explicit conversion of per-currency totals using recorded rates only."""
        base = self._currency(base)["code"]
        s = self.summary(date_from, date_to)["currencies"]
        total, used, missing = 0, {}, []
        bdec = self.decimals(base)
        for code, vals in s.items():
            v = vals[metric]
            if code == base:
                total += v
                continue
            rate, as_of, inverse = self.latest_rate(code, base)
            if rate is None:
                if v:
                    missing.append(code)
                continue
            total += convert(v, self.decimals(code), bdec, rate)
            used[code] = {"rate": str(rate), "as_of": as_of, "inverse": inverse}
        return {"base": base, "metric": metric, "total": total, "rates": used,
                "missing": missing}

    def budget_status(self, on: date | None = None) -> list[dict]:
        on = on or today()
        out = []
        for b in self.conn.execute("SELECT * FROM budgets WHERE active=1"):
            start, end = period_range(b["period"], on)
            sql = ("SELECT COALESCE(SUM(amount_minor),0) FROM transactions WHERE kind='expense' "
                   "AND currency=? AND date>=? AND date<=?")
            args = [b["currency"], str(start), str(end)]
            if b["category_id"]:
                sql += " AND category_id=?"
                args.append(b["category_id"])
            spent = int(self.conn.execute(sql, args).fetchone()[0])
            pct = (spent * 100) // b["amount_minor"] if b["amount_minor"] else 0
            status = "over" if spent > b["amount_minor"] else (
                "warning" if pct >= b["alert_percent"] else "ok")
            out.append({"id": b["id"], "name": b["name"], "currency": b["currency"],
                        "amount": b["amount_minor"], "spent": spent,
                        "remaining": b["amount_minor"] - spent, "used_percent": pct,
                        "status": status, "period_start": str(start), "period_end": str(end)})
        return out

    def upcoming_renewals(self, days: int = 30, on: date | None = None) -> list[dict]:
        on = on or today()
        limit = str(on + timedelta(days=days))
        rows = self.conn.execute("SELECT * FROM subscriptions WHERE active=1 AND next_renewal<=? "
                                 "ORDER BY next_renewal", (limit,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["days_left"] = (parse_date(r["next_renewal"]) - on).days
            d["due"] = d["days_left"] <= r["remind_days"]
            out.append(d)
        return out

    def record_subscription_payment(self, sub_id: int, pay_date=None,
                                    approval_id: int | None = None) -> int:
        s = self.conn.execute("SELECT * FROM subscriptions WHERE id=?", (int(sub_id),)).fetchone()
        if s is None:
            raise NotFound("err_not_found", entity="subscriptions", id=sub_id)
        if not s["account_id"]:
            raise ValidationError("err_subscription_no_account")
        if not s["active"]:
            raise ValidationError("err_subscription_inactive")
        if not self.actor.has("subscriptions:write"):
            raise PermissionDenied("err_scope_missing", scope="subscriptions:write")
        pay = parse_date(pay_date) if pay_date else parse_date(s["next_renewal"])
        tx = {"kind": "expense", "date": pay.isoformat(), "account_id": s["account_id"],
              "amount_minor": s["amount_minor"], "category_id": s["category_id"],
              "payee": s["vendor"] or s["name"], "description": s["name"],
              "tags": "subscription"}
        # create an approval request (if needed) before opening the transaction
        self._precheck_create("transactions", tx, approval_id)
        with db.transaction(self.conn):
            tx_id = self.create("transactions", tx, approval_id=approval_id)
            self.conn.execute("UPDATE transactions SET subscription_id=? WHERE id=?",
                              (s["id"], tx_id))
            nxt = add_cycle(parse_date(s["next_renewal"]), s["cycle"], s["anchor_day"])
            self.conn.execute("UPDATE subscriptions SET next_renewal=?, updated_at=? WHERE id=?",
                              (nxt.isoformat(), now_iso(), s["id"]))
            self._audit("subscriptions.payment", "subscriptions", s["id"],
                        {"transaction_id": tx_id, "next_renewal": [s["next_renewal"],
                                                                   nxt.isoformat()]})
        return tx_id

    # ------------------------------------------------------------- automation
    def record_transaction(self, data: dict, approval_id: int | None = None) -> dict:
        """Idempotent recording for automation, keyed by ``external_id``."""
        ext = (data.get("external_id") or "").strip() if isinstance(
            data.get("external_id"), str) else data.get("external_id")
        if ext:
            r = self.conn.execute("SELECT * FROM transactions WHERE external_id=?",
                                  (ext,)).fetchone()
            if r is not None:
                self._require_read("transactions:read")
                ent = ENTITIES["transactions"]
                vals = self._normalize(ent, dict(data), None)
                merged = dict(vals)
                self._validate(ent, merged, None)
                same = all(r[k] == v for k, v in merged.items() if k in r.keys())
                if not same:
                    raise ValidationError("err_external_id_conflict", external_id=ext)
                return {"id": int(r["id"]), "created": False}
        return {"id": self.create("transactions", data, approval_id=approval_id),
                "created": True}

    def sync_accounts(self, records: list[dict], dry_run: bool = False,
                      approval_id: int | None = None) -> list[dict]:
        """Upsert accounts from an external source keyed by external_id and
        store the source's reported balance for reconciliation."""
        if not self.actor.has("accounts:write"):
            raise PermissionDenied("err_scope_missing", scope="accounts:write")
        results = []
        allowed = {"external_id", "name", "type", "group_name", "currency", "institution",
                   "account_number", "tags", "notes", "reported_balance", "opening_balance"}
        try:
            self.conn.execute("BEGIN IMMEDIATE")
            for i, rec in enumerate(records, 1):
                if not isinstance(rec, dict):
                    raise ValidationError("err_row", row=i, detail="not an object")
                extra = set(rec) - allowed
                if extra:
                    raise ValidationError("err_row", row=i,
                                          detail="unknown fields: " + ",".join(sorted(extra)))
                ext = str(rec.get("external_id") or "").strip()
                if not ext:
                    raise ValidationError("err_row", row=i, detail="external_id required")
                fields = {k: v for k, v in rec.items() if k not in ("reported_balance",
                                                                    "external_id")}
                cur = self.conn.execute("SELECT * FROM accounts WHERE external_id=?",
                                        (ext,)).fetchone()
                try:
                    if cur is None:
                        rid = self.create("accounts", dict(fields, external_id=ext))
                        action = "created"
                    else:
                        rid = cur["id"]
                        fields.pop("opening_balance", None)
                        changed = self.update("accounts", rid, fields)
                        action = "updated" if changed else "unchanged"
                except AppError as exc:
                    raise ValidationError("err_row", row=i, detail=exc.message()) from None
                acc = self.conn.execute("SELECT * FROM accounts WHERE id=?", (rid,)).fetchone()
                computed = self.account_balances().get(rid, 0)
                res = {"row": i, "external_id": ext, "id": rid, "action": action,
                       "currency": acc["currency"],
                       "computed_balance": to_plain(computed, self.decimals(acc["currency"]))}
                if rec.get("reported_balance") not in (None, ""):
                    rb = parse_amount(rec["reported_balance"], self.decimals(acc["currency"]),
                                      allow_negative=True)
                    self.conn.execute("UPDATE accounts SET reported_balance_minor=?, "
                                      "reported_at=? WHERE id=?", (rb, now_iso(), rid))
                    self._audit("accounts.sync_balance", "accounts", rid,
                                {"reported_balance_minor": rb, "computed_minor": computed})
                    res["reported_balance"] = to_plain(rb, self.decimals(acc["currency"]))
                    res["difference"] = to_plain(rb - computed, self.decimals(acc["currency"]))
                results.append(res)
            if dry_run:
                self.conn.execute("ROLLBACK")
            else:
                self.conn.execute("COMMIT")
        except BaseException:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise
        return results
