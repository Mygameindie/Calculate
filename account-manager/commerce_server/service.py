"""Server business logic: authentication, role checks, idempotent operations,
change feed, integrity digest, audit log, backup and restore."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from accountmanager.errors import AppError, NotFound, ValidationError

from commerce import API_VERSION, __version__, models, roles
from commerce.analytics import Dataset, customer_export
from commerce.local_store import DEFAULT_CURRENCIES
from commerce.pricing import payment_state

from .storage import DB

TOKEN_DAYS = 30
MAX_FAILED = 5
LOCK_MINUTES = 10
GENESIS = "0" * 64
BACKUP_FORMAT = "commerce-server-backup"


class Denied(AppError):
    """Permission denied (HTTP 403)."""

    def __init__(self, permission: str):
        super().__init__("err_c_permission", permission=permission)
        self.permission = permission


class Unauthorized(AppError):
    pass


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _iters() -> int:
    return max(1000, int(os.environ.get("COMMERCE_PBKDF2_ITERATIONS", "310000")))


def hash_password(pw: str) -> str:
    if not isinstance(pw, str) or len(pw) < 8:
        raise ValidationError("err_c_password_short")
    salt = secrets.token_bytes(16)
    n = _iters()
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), salt, n)
    return f"pbkdf2_sha256${n}${salt.hex()}${dk.hex()}"


def check_password(pw: str, stored: str) -> bool:
    try:
        algo, n, salt, dk = stored.split("$")
        got = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), bytes.fromhex(salt), int(n))
        return algo == "pbkdf2_sha256" and hmac.compare_digest(got.hex(), dk)
    except (ValueError, TypeError):
        return False


def token_hash(tok: str) -> str:
    return hashlib.sha256(tok.encode("utf-8")).hexdigest()


class User(dict):
    @property
    def role(self) -> str:
        return self["role"]

    def can(self, perm: str) -> bool:
        return bool(self.get("active")) and roles.allowed(self["role"], perm)

    def require(self, perm: str) -> None:
        if not self.can(perm):
            raise Denied(perm)


class Service:
    def __init__(self, db_url: str, backup_dir: Path | str | None = None):
        self.db = DB(db_url)
        self.db.migrate()
        self.backup_dir = Path(backup_dir) if backup_dir else None
        with self.db.write():
            if self._meta("epoch") is None:
                self._set_meta("epoch", str(uuid.uuid4()))
            for name in ("seq", "customers", "orders", "payments", "products"):
                if self.db.one("SELECT 1 AS x FROM counters WHERE name=?", (name,)) is None:
                    self.db.execute("INSERT INTO counters(name, value) VALUES(?, 0)", (name,))
            if self.db.scalar("SELECT COUNT(*) AS n FROM records WHERE entity='currencies'") == 0:
                for code, name, sym, dec in DEFAULT_CURRENCIES:
                    self._put("currencies", code, {"name": name, "symbol": sym, "decimals": dec,
                                                   "active": True}, None, "system")

    # ------------------------------------------------------------------ meta
    def _meta(self, key):
        r = self.db.one("SELECT value FROM meta WHERE key=?", (key,))
        return r["value"] if r else None

    def _set_meta(self, key, value):
        self.db.execute("INSERT INTO meta(key, value) VALUES(?,?) ON CONFLICT(key) DO UPDATE "
                        "SET value=excluded.value", (key, value))

    def _next(self, name: str) -> int:
        return int(self.db.scalar("UPDATE counters SET value=value+1 WHERE name=? "
                                  "RETURNING value", (name,)))

    @property
    def epoch(self) -> str:
        return self._meta("epoch")

    # ------------------------------------------------------------------ audit
    def audit(self, user: dict | None, action: str, entity: str = "", record_id: str = "",
              details: dict | None = None, device_id: str = "") -> None:
        prev = self.db.one("SELECT hash FROM audit_log ORDER BY id DESC LIMIT 1")
        prev_hash = prev["hash"] if prev else GENESIS
        ts = now()
        uid = (user or {}).get("id", "system")
        uname = (user or {}).get("username", "system")
        det = json.dumps(details or {}, sort_keys=True, ensure_ascii=False)
        h = hashlib.sha256("|".join([prev_hash, ts, uid, uname, device_id, action, entity,
                                     record_id, det]).encode("utf-8")).hexdigest()
        self.db.execute("INSERT INTO audit_log(ts, user_id, username, device_id, action, "
                        "entity, record_id, details, prev_hash, hash) VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (ts, uid, uname, device_id, action, entity, record_id, det, prev_hash, h))

    def verify_audit(self) -> dict:
        prev = GENESIS
        n = 0
        for r in self.db.all("SELECT * FROM audit_log ORDER BY id"):
            h = hashlib.sha256("|".join([prev, r["ts"], r["user_id"], r["username"],
                                         r["device_id"], r["action"], r["entity"],
                                         r["record_id"], r["details"]]).encode("utf-8")
                               ).hexdigest()
            if r["prev_hash"] != prev or r["hash"] != h:
                return {"ok": False, "bad_id": r["id"], "checked": n}
            prev = h
            n += 1
        return {"ok": True, "checked": n}

    def audit_entries(self, user: User, limit: int = 200, entity: str = "",
                      record_id: str = "") -> list[dict]:
        user.require("audit:read")
        q, args = "SELECT * FROM audit_log WHERE 1=1", []
        if entity:
            q += " AND entity=?"
            args.append(entity)
        if record_id:
            q += " AND record_id=?"
            args.append(record_id)
        q += " ORDER BY id DESC LIMIT ?"
        args.append(max(1, min(int(limit), 2000)))
        return self.db.all(q, args)

    # ------------------------------------------------------------------ users
    def create_user(self, username: str, password: str, role: str, actor: dict | None = None,
                    display_name: str = "") -> dict:
        if actor is not None:
            User(actor).require("users:manage")
        username = (username or "").strip().lower()
        if not username or len(username) > 64 or not username.replace("_", "").replace(
                ".", "").replace("-", "").isalnum():
            raise ValidationError("err_c_username_invalid")
        if role not in roles.ROLES:
            raise ValidationError("err_choice_invalid", field="role", value=role)
        uid = str(uuid.uuid4())
        with self.db.write():
            if self.db.one("SELECT 1 AS x FROM users WHERE username=?", (username,)):
                raise ValidationError("err_c_username_taken")
            self.db.execute("INSERT INTO users(id, username, display_name, password_hash, role,"
                            " active, created_at, updated_at) VALUES(?,?,?,?,?,1,?,?)",
                            (uid, username, display_name, hash_password(password), role, now(),
                             now()))
            self.audit(actor, "user.create", "users", uid, {"username": username, "role": role})
        return self.public_user(self.db.one("SELECT * FROM users WHERE id=?", (uid,)))

    @staticmethod
    def public_user(u: dict) -> dict:
        return {k: u[k] for k in ("id", "username", "display_name", "role", "active",
                                  "created_at")}

    def list_users(self, actor: User) -> list[dict]:
        actor.require("users:manage")
        return [self.public_user(u) for u in self.db.all("SELECT * FROM users ORDER BY username")]

    def update_user(self, actor: User, user_id: str, *, role: str | None = None,
                    active: bool | None = None, password: str | None = None) -> dict:
        actor.require("users:manage")
        with self.db.write():
            u = self.db.one("SELECT * FROM users WHERE id=?", (user_id,))
            if u is None:
                raise NotFound("err_not_found", entity="user", id=user_id)
            changes = {}
            if role is not None:
                if role not in roles.ROLES:
                    raise ValidationError("err_choice_invalid", field="role", value=role)
                changes["role"] = role
            if active is not None:
                changes["active"] = 1 if active else 0
            if password is not None:
                changes["password_hash"] = hash_password(password)
                changes["failed_logins"] = 0
                changes["locked_until"] = None
            if u["id"] == actor["id"] and (changes.get("role", "admin") != "admin"
                                           or changes.get("active", 1) == 0):
                raise ValidationError("err_c_self_demote")
            if (changes.get("role", u["role"]) != "admin" or changes.get("active", 1) == 0) \
                    and u["role"] == "admin":
                admins = self.db.scalar("SELECT COUNT(*) AS n FROM users WHERE role='admin' "
                                        "AND active=1")
                if admins <= 1:
                    raise ValidationError("err_c_last_admin")
            for k, v in changes.items():
                self.db.execute(f"UPDATE users SET {k}=?, updated_at=? WHERE id=?",
                                (v, now(), user_id))
            if "password_hash" in changes or changes.get("active") == 0 or "role" in changes:
                self.db.execute("UPDATE sessions SET revoked_at=? WHERE user_id=? AND "
                                "revoked_at IS NULL", (now(), user_id))
            self.audit(actor, "user.update", "users", user_id,
                       {k: (v if k != "password_hash" else "***") for k, v in changes.items()})
        return self.public_user(self.db.one("SELECT * FROM users WHERE id=?", (user_id,)))

    def user_count(self) -> int:
        return int(self.db.scalar("SELECT COUNT(*) AS n FROM users"))

    # ------------------------------------------------------------------ auth
    def login(self, username: str, password: str, device_id: str = "") -> dict:
        """Failed attempts are counted and audited in their own committed
        transaction; MAX_FAILED failures lock the account for LOCK_MINUTES."""
        username = (username or "").strip().lower()
        failure = None
        with self.db.write():
            u = self.db.one("SELECT * FROM users WHERE username=?", (username,))
            t = now()
            if u is None or not u["active"]:
                check_password(password or "", "pbkdf2_sha256$1000$00$00")  # similar timing
                self.audit(None, "auth.failed", "users", "", {"username": username[:64]},
                           device_id)
                failure = "invalid credentials"
            elif u["locked_until"] and u["locked_until"] > t:
                self.audit(u, "auth.locked", "users", u["id"], {}, device_id)
                failure = "locked"
            elif not check_password(password or "", u["password_hash"]):
                n = u["failed_logins"] + 1
                lock = (datetime.now().astimezone() + timedelta(minutes=LOCK_MINUTES)
                        ).isoformat(timespec="seconds") if n >= MAX_FAILED else None
                self.db.execute("UPDATE users SET failed_logins=?, locked_until=? WHERE id=?",
                                (0 if lock else n, lock, u["id"]))
                self.audit(u, "auth.failed", "users", u["id"], {"locked": bool(lock)},
                           device_id)
                failure = "invalid credentials"
            else:
                tok = "cmt_" + secrets.token_urlsafe(32)
                exp = (datetime.now().astimezone() + timedelta(days=TOKEN_DAYS)
                       ).isoformat(timespec="seconds")
                self.db.execute("UPDATE users SET failed_logins=0, locked_until=NULL WHERE "
                                "id=?", (u["id"],))
                self.db.execute("INSERT INTO sessions(token_hash, user_id, device_id, "
                                "created_at, expires_at) VALUES(?,?,?,?,?)",
                                (token_hash(tok), u["id"], str(device_id)[:64], t, exp))
                self.audit(u, "auth.login", "users", u["id"], {}, device_id)
        if failure:
            raise Unauthorized("err_c_auth", detail=failure)
        return {"token": tok, "expires_at": exp, "user": self.public_user(u)}

    def authenticate(self, tok: str | None) -> tuple[User, dict]:
        if not tok:
            raise Unauthorized("err_c_auth", detail="missing token")
        s = self.db.one("SELECT * FROM sessions WHERE token_hash=?", (token_hash(tok),))
        if s is None or s["revoked_at"] or s["expires_at"] < now():
            raise Unauthorized("err_c_auth", detail="invalid or expired token")
        u = self.db.one("SELECT * FROM users WHERE id=?", (s["user_id"],))
        if u is None or not u["active"] or u["role"] not in roles.ROLES:
            raise Unauthorized("err_c_auth", detail="user disabled")
        return User(u), s

    def logout(self, tok: str) -> None:
        with self.db.write():
            self.db.execute("UPDATE sessions SET revoked_at=? WHERE token_hash=?",
                            (now(), token_hash(tok)))

    # ------------------------------------------------------------------ records
    def _get(self, entity: str, rid: str) -> dict | None:
        r = self.db.one("SELECT * FROM records WHERE entity=? AND id=?", (entity, rid))
        if r is None:
            return None
        r["data"] = json.loads(r["data"])
        return r

    @staticmethod
    def wire(r: dict) -> dict:
        return {"entity": r["entity"], "id": r["id"], "revision": int(r["revision"]),
                "seq": int(r["seq"]), "data": r["data"], "hash": r["hash"]}

    def _put(self, entity: str, rid: str, data: dict, existing: dict | None, by: str) -> dict:
        seq = self._next("seq")
        h = models.record_hash(data)
        t = now()
        if existing is None:
            self.db.execute("INSERT INTO records(entity, id, revision, seq, data, hash, "
                            "created_at, created_by, updated_at, updated_by) VALUES"
                            "(?,?,?,?,?,?,?,?,?,?)",
                            (entity, rid, 1, seq, models.canonical(data), h, t, by, t, by))
        else:
            self.db.execute("UPDATE records SET revision=revision+1, seq=?, data=?, hash=?, "
                            "updated_at=?, updated_by=? WHERE entity=? AND id=?",
                            (seq, models.canonical(data), h, t, by, entity, rid))
        r = self._get(entity, rid)
        return self.wire(r)

    def _currencies(self) -> dict:
        return {r["id"]: json.loads(r["data"]) for r in
                self.db.all("SELECT id, data FROM records WHERE entity='currencies'")}

    def _payments_of(self, order_id: str) -> list[dict]:
        out = []
        for r in self.db.all("SELECT data FROM records WHERE entity='payments'"):
            d = json.loads(r["data"])
            if d["order_id"] == order_id:
                out.append(d)
        return out

    # ------------------------------------------------------------------ operations
    def push(self, user: User, device_id: str, ops: list) -> list[dict]:
        if not isinstance(ops, list) or len(ops) > 200:
            raise ValidationError("err_c_field_invalid", field="ops")
        return [self.apply_op(user, str(device_id or "")[:64], op) for op in ops]

    def apply_op(self, user: User, device_id: str, op: dict) -> dict:
        op_id = str((op or {}).get("op_id") or "")
        try:
            uuid.UUID(op_id)
        except ValueError:
            return {"op_id": op_id, "status": "rejected", "error": "err_c_op_id"}
        with self.db.write():
            done = self.db.one("SELECT * FROM processed_ops WHERE op_id=?", (op_id,))
            if done is not None:
                res = json.loads(done["result"])
                if done["user_id"] != user["id"]:
                    return {"op_id": op_id, "status": "rejected", "error": "err_c_op_id"}
                if res["status"] == "applied":
                    res["status"] = "duplicate"
                    cur = self._get(done["entity"], done["record_id"])
                    if cur:
                        res["record"] = self.wire(cur)
                return res
            after = op.get("after_op")
            base = op.get("base_revision")
            if after:
                dep = self.db.one("SELECT * FROM processed_ops WHERE op_id=?", (str(after),))
                if dep is None or json.loads(dep["result"])["status"] != "applied":
                    # not stored: the same op may be retried after the dependency settles
                    return {"op_id": op_id, "status": "blocked", "error": "err_c_dependency"}
                if dep["entity"] == op.get("entity") and dep["record_id"] == op.get("record_id"):
                    base = json.loads(dep["result"])["record"]["revision"]
                else:
                    base = None
            try:
                res = self._apply(user, device_id, op, base)
            except Denied as exc:
                res = {"status": "rejected", "error": "err_c_permission",
                       "permission": exc.permission}
            except AppError as exc:
                res = {"status": "rejected", "error": exc.key,
                       "params": {k: str(v) for k, v in exc.params.items()}}
            res["op_id"] = op_id
            if res["status"] == "conflict":
                stored = dict(res)
            else:
                stored = dict(res)
            self.db.execute("INSERT INTO processed_ops(op_id, user_id, device_id, entity, "
                            "record_id, status, result, created_at) VALUES(?,?,?,?,?,?,?,?)",
                            (op_id, user["id"], device_id, str(op.get("entity", ""))[:40],
                             str(op.get("record_id", ""))[:64], res["status"],
                             json.dumps(stored, ensure_ascii=False), now()))
            if res["status"] != "applied":
                self.audit(user, f"op.{res['status']}", str(op.get("entity", ""))[:40],
                           str(op.get("record_id", ""))[:64],
                           {"op": op.get("op"), "error": res.get("error", "")}, device_id)
        return res

    def _apply(self, user: User, device_id: str, op: dict, base) -> dict:
        kind, entity, rid = op.get("op"), op.get("entity"), str(op.get("record_id") or "")
        payload = op.get("payload") or {}
        if entity not in models.ENTITIES:
            raise ValidationError("err_c_entity_invalid", entity=str(entity))
        if not models.valid_id(entity, rid):
            raise ValidationError("err_c_field_invalid", field="record_id")
        if not isinstance(payload, dict):
            raise ValidationError("err_c_field_invalid", field="payload")
        user.require("read")
        cur = self._get(entity, rid)
        cmap = self._currencies()
        if kind == "create":
            perm = {"customers": "customers:write", "products": "products:write",
                    "orders": "orders:write", "currencies": "currencies:write",
                    "payments": "payments:record"}[entity]
            if entity == "payments" and payload.get("kind") == "refund":
                perm = "payments:refund"
            user.require(perm)
            if cur is not None:
                return {"status": "conflict", "error": "err_c_duplicate",
                        "record": self.wire(cur)}
            data = models.normalize(entity, payload, None, currencies=cmap)
            if entity == "customers" and data.get("archived"):
                user.require("customers:archive")
            if entity == "orders" and data["status"] == "cancelled":
                user.require("orders:cancel")
            self._check_refs(entity, data)
            prefix = models.CODE_PREFIX.get(entity)
            if prefix:
                n = self._next(entity)
                data["code"] = f"{prefix}{n:05d}" if entity != "orders" else \
                    f"{prefix}{datetime.now():%y%m}-{n:05d}"
            data["created_by"] = user["username"]
            rec = self._put(entity, rid, data, None, user["username"])
            self.audit(user, f"{entity}.create", entity, rid, self._audit_detail(entity, data),
                       device_id)
            return {"status": "applied", "record": rec}
        if cur is None:
            raise NotFound("err_not_found", entity=entity, id=rid)
        if base is None or int(base) != int(cur["revision"]):
            return {"status": "conflict", "error": "err_c_revision",
                    "record": self.wire(cur)}
        existing = cur["data"]
        if kind == "erase":
            user.require("customers:erase")
            if entity != "customers" or payload.get("confirm") != rid:
                raise ValidationError("err_c_erase_confirm")
            data = models.erase_customer(existing)
            rec = self._put(entity, rid, data, cur, user["username"])
            self.audit(user, "customers.erase", entity, rid, {}, device_id)
            return {"status": "applied", "record": rec}
        if kind != "update":
            raise ValidationError("err_c_op_invalid", op=str(kind))
        if entity == "payments":
            raise ValidationError("err_c_payment_immutable")
        perm = {"customers": "customers:write", "products": "products:write",
                "orders": "orders:write", "currencies": "currencies:write"}[entity]
        user.require(perm)
        if entity == "customers":
            if existing.get("erased"):
                raise ValidationError("err_c_erased")
            if "archived" in payload and bool(payload["archived"]) != bool(existing.get("archived")):
                user.require("customers:archive")
        data = models.normalize(entity, payload, existing, currencies=cmap)
        if entity == "orders":
            if data["status"] != existing.get("status") and (
                    data["status"] == "cancelled" or existing.get("status") == "cancelled"):
                user.require("orders:cancel")
            pays = self._payments_of(rid)
            if pays and data["currency"] != existing["currency"]:
                raise ValidationError("err_c_currency_locked")
            if existing.get("status") == "cancelled" and data["status"] == "cancelled" and \
                    payload.keys() - {"notes"}:
                raise ValidationError("err_c_order_cancelled")
            net = payment_state(data["total_minor"], pays)["net_paid_minor"]
            if net > data["total_minor"]:
                raise ValidationError("err_c_total_below_paid")
        self._check_refs(entity, data)
        rec = self._put(entity, rid, data, cur, user["username"])
        changed = sorted(k for k in data if data.get(k) != existing.get(k))
        self.audit(user, f"{entity}.update", entity, rid, {"fields": changed}, device_id)
        return {"status": "applied", "record": rec}

    @staticmethod
    def _audit_detail(entity: str, data: dict) -> dict:
        if entity == "orders":
            return {"code": data.get("code"), "total_minor": data["total_minor"],
                    "currency": data["currency"], "items": len(data["items"])}
        if entity == "payments":
            return {"code": data.get("code"), "kind": data["kind"],
                    "amount_minor": data["amount_minor"], "order_id": data["order_id"]}
        return {"code": data.get("code", "")}

    def _check_refs(self, entity: str, data: dict) -> None:
        if entity == "orders":
            c = self._get("customers", data["customer_id"])
            if c is None:
                raise ValidationError("err_c_customer_missing")
        if entity == "payments":
            o = self._get("orders", data["order_id"])
            if o is None:
                raise ValidationError("err_c_order_missing")
            od = o["data"]
            if od["currency"] != data["currency"]:
                raise ValidationError("err_c_payment_currency")
            st = payment_state(od["total_minor"], self._payments_of(data["order_id"]))
            if data["kind"] == "payment":
                if od["status"] == "cancelled":
                    raise ValidationError("err_c_order_cancelled")
                if data["amount_minor"] > max(0, st["balance_minor"]):
                    raise ValidationError("err_c_overpayment")
            elif data["amount_minor"] > st["net_paid_minor"]:
                raise ValidationError("err_c_refund_too_large")

    # ------------------------------------------------------------------ feed
    def pull(self, user: User, since: int, limit: int = 500) -> dict:
        user.require("read")
        limit = max(1, min(int(limit), 1000))
        with self.db.read():
            rows = self.db.all("SELECT * FROM records WHERE seq > ? ORDER BY seq LIMIT ?",
                               (int(since), limit + 1))
            epoch = self.epoch
        more = len(rows) > limit
        rows = rows[:limit]
        for r in rows:
            r["data"] = json.loads(r["data"])
        cursor = int(rows[-1]["seq"]) if rows else int(since)
        return {"changes": [self.wire(r) for r in rows], "cursor": cursor, "has_more": more,
                "epoch": epoch}

    def integrity(self, user: User) -> dict:
        user.require("read")
        with self.db.read():
            rows = self.db.all("SELECT entity, id, revision, hash FROM records")
        rows.sort(key=lambda r: (r["entity"], r["id"]))
        h = hashlib.sha256()
        counts: dict[str, int] = {}
        for r in rows:
            counts[r["entity"]] = counts.get(r["entity"], 0) + 1
            h.update(f"{r['entity']}:{r['id']}:{r['revision']}:{r['hash']}\n".encode())
        bad = [r["id"] for r in self.db.all("SELECT id, data, hash FROM records")
               if models.record_hash(json.loads(r["data"])) != r["hash"]]
        return {"counts": counts, "digest": h.hexdigest(), "corrupt": bad}

    def dataset(self) -> Dataset:
        recs: dict[str, list] = {e: [] for e in models.ENTITIES}
        for r in self.db.all("SELECT entity, id, data FROM records"):
            d = json.loads(r["data"])
            d["id"] = r["id"]
            recs[r["entity"]].append(d)
        ds = Dataset.from_records(recs)
        return ds

    def export_customer(self, user: User, customer_id: str) -> dict:
        user.require("data:export")
        doc = customer_export(self.dataset(), customer_id)
        with self.db.write():
            self.audit(user, "customers.export", "customers", customer_id, {})
        return doc

    def health(self) -> dict:
        return {"ok": True, "api_version": API_VERSION, "server_version": __version__,
                "epoch": self.epoch, "database": self.db.kind,
                "schema_version": self.db.schema_version()}

    # ------------------------------------------------------------------ backup
    def snapshot(self) -> dict:
        with self.db.read():
            return {"format": BACKUP_FORMAT, "version": 1, "server_version": __version__,
                    "schema_version": self.db.schema_version(), "created_at": now(),
                    "epoch": self.epoch,
                    "records": self.db.all("SELECT * FROM records ORDER BY seq"),
                    "counters": self.db.all("SELECT * FROM counters ORDER BY name")}

    def create_backup(self, user: User | None, reason: str = "manual") -> dict:
        if user is not None:
            user.require("backup:create")
        if self.backup_dir is None:
            raise ValidationError("err_c_backup_dir")
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        snap = self.snapshot()
        blob = json.dumps(snap, ensure_ascii=False, sort_keys=True).encode("utf-8")
        name = f"commerce-{datetime.now():%Y%m%d-%H%M%S-%f}-{reason}.json"
        path = self.backup_dir / name
        path.write_bytes(blob)
        man = {"file": name, "sha256": hashlib.sha256(blob).hexdigest(), "size": len(blob),
               "created_at": snap["created_at"], "reason": reason,
               "records": len(snap["records"]), "epoch": snap["epoch"]}
        path.with_suffix(".manifest").write_text(json.dumps(man, indent=1), encoding="utf-8")
        with self.db.write():
            self.audit(user, "backup.create", "backup", name, {"sha256": man["sha256"],
                                                                 "records": man["records"]})
        self.prune_backups()
        return man

    def list_backups(self, user: User) -> list[dict]:
        user.require("backup:create")
        out = []
        if self.backup_dir and self.backup_dir.exists():
            for m in sorted(self.backup_dir.glob("commerce-*.manifest"), reverse=True):
                try:
                    out.append(json.loads(m.read_text(encoding="utf-8")))
                except ValueError:
                    continue
        return out

    def read_backup(self, user: User, name: str) -> bytes:
        user.require("backup:restore")
        p = self._backup_path(name)
        return p.read_bytes()

    def _backup_path(self, name: str) -> Path:
        if not self.backup_dir or "/" in name or "\\" in name or not name.startswith(
                "commerce-") or not name.endswith(".json"):
            raise ValidationError("err_c_backup_name")
        p = self.backup_dir / name
        if not p.is_file():
            raise NotFound("err_not_found", entity="backup", id=name)
        return p

    def prune_backups(self, keep: int | None = None) -> None:
        keep = keep or int(os.environ.get("COMMERCE_BACKUP_KEEP", "30"))
        autos = sorted(self.backup_dir.glob("commerce-*-auto.json"), reverse=True)
        for p in autos[keep:]:
            for f in (p, p.with_suffix(".manifest")):
                try:
                    f.unlink()
                except FileNotFoundError:
                    pass

    def restore(self, user: User, *, name: str | None = None, blob: bytes | None = None,
                sha256: str | None = None) -> dict:
        """Replace all records with a backup. Users, sessions, processed operations
        and the audit log stay live. A safety backup is taken first and a new epoch
        makes every client download the restored data (keeping their unsent work)."""
        user.require("backup:restore")
        if name:
            p = self._backup_path(name)
            blob = p.read_bytes()
            man = p.with_suffix(".manifest")
            if man.exists():
                sha256 = json.loads(man.read_text(encoding="utf-8"))["sha256"]
        if blob is None:
            raise ValidationError("err_c_backup_name")
        digest = hashlib.sha256(blob).hexdigest()
        if sha256 and sha256 != digest:
            raise ValidationError("err_backup_invalid", file=name or "upload",
                                  reason="checksum_mismatch")
        try:
            snap = json.loads(blob.decode("utf-8"))
        except ValueError:
            raise ValidationError("err_backup_invalid", file=name or "upload",
                                  reason="not_json") from None
        if snap.get("format") != BACKUP_FORMAT or int(snap.get("schema_version", 99)) > \
                self.db.schema_version():
            raise ValidationError("err_backup_invalid", file=name or "upload", reason="format")
        recs = snap.get("records") or []
        for r in recs:
            if r.get("entity") not in models.ENTITIES or \
                    models.record_hash(json.loads(r["data"])) != r["hash"]:
                raise ValidationError("err_backup_invalid", file=name or "upload",
                                      reason="record_hash")
        safety = self.create_backup(None, "pre-restore") if self.backup_dir else None
        with self.db.write():
            live_seq = int(self.db.scalar("SELECT value FROM counters WHERE name='seq'"))
            self.db.execute("DELETE FROM records")
            seq = live_seq
            for r in sorted(recs, key=lambda r: int(r["seq"])):
                seq += 1   # stay monotonic so cursors never go backwards
                self.db.execute(
                    "INSERT INTO records(entity, id, revision, seq, data, hash, created_at, "
                    "created_by, updated_at, updated_by) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (r["entity"], r["id"], int(r["revision"]), seq, r["data"], r["hash"],
                     r["created_at"], r["created_by"], r["updated_at"], r["updated_by"]))
            for c in snap.get("counters") or []:
                if c["name"] != "seq":
                    self.db.execute("UPDATE counters SET value=? WHERE name=? AND value < ?",
                                    (int(c["value"]), c["name"], int(c["value"])))
            self.db.execute("UPDATE counters SET value=? WHERE name='seq'", (seq,))
            new_epoch = str(uuid.uuid4())
            self._set_meta("epoch", new_epoch)
            self.audit(user, "backup.restore", "backup", name or "upload",
                       {"sha256": digest, "records": len(recs),
                        "safety_backup": safety["file"] if safety else None})
        return {"restored": len(recs), "epoch": new_epoch,
                "safety_backup": safety["file"] if safety else None}
