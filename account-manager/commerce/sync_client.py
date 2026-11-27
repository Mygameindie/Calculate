"""HTTPS client for the versioned sync API (stdlib only, so it also runs on
Android).

The connection is always TLS. The server certificate is verified either by a
CA/certificate file, the system trust store, or a pinned SHA-256 fingerprint
of the server certificate (checked right after the handshake, before any
request byte is sent). Plain HTTP is refused.

The access token lives in the platform vault (Windows Credential Manager or
the Android Keystore-backed file vault), never in the cache database.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import socket
import ssl
import threading
from datetime import datetime
from urllib.parse import urlencode, urlsplit

from accountmanager.errors import AppError

from . import API_VERSION, __version__

TIMEOUT = 20


class SyncError(AppError):
    """Network/server problem; the outbox keeps everything for a later retry."""


class AuthError(SyncError):
    pass


def normalize_url(url: str) -> str:
    url = (url or "").strip().rstrip("/")
    if not url:
        raise SyncError("err_c_server_url")
    if "://" not in url:
        url = "https://" + url
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        raise SyncError("err_c_https_required")
    return url


def fingerprint(der: bytes) -> str:
    return hashlib.sha256(der).hexdigest()


def clean_pin(pin: str | None) -> str:
    return (pin or "").replace(":", "").replace(" ", "").strip().lower()


class Transport:
    def __init__(self, url: str, *, pin: str | None = None, ca_file: str | None = None,
                 timeout: float = TIMEOUT):
        self.url = normalize_url(url)
        p = urlsplit(self.url)
        self.host, self.port = p.hostname, p.port or 443
        self.prefix = p.path or ""
        self.pin = clean_pin(pin)
        self.ca_file = ca_file or None
        self.timeout = timeout

    def _context(self) -> ssl.SSLContext:
        if self.pin:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE   # identity checked by the pin below
        else:
            ctx = ssl.create_default_context(cafile=self.ca_file)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        return ctx

    def server_fingerprint(self) -> str:
        """Fingerprint of the certificate the server presents (for first-time pinning)."""
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        with socket.create_connection((self.host, self.port), timeout=self.timeout) as s:
            with ctx.wrap_socket(s, server_hostname=self.host) as ts:
                return fingerprint(ts.getpeercert(binary_form=True))

    def request(self, method: str, path: str, body=None, token: str | None = None,
                query: dict | None = None) -> dict:
        conn = http.client.HTTPSConnection(self.host, self.port, timeout=self.timeout,
                                           context=self._context())
        try:
            try:
                conn.connect()
            except ssl.SSLCertVerificationError as exc:
                raise SyncError("err_c_tls", detail=exc.verify_message or str(exc)) from None
            except (OSError, ssl.SSLError) as exc:
                raise SyncError("err_c_offline", detail=type(exc).__name__) from None
            if self.pin:
                der = conn.sock.getpeercert(binary_form=True)
                if not der or fingerprint(der) != self.pin:
                    raise SyncError("err_c_pin_mismatch")
            headers = {"Accept": "application/json",
                       "User-Agent": f"CommerceClient/{__version__}",
                       "X-API-Version": API_VERSION}
            data = None
            if body is not None:
                data = json.dumps(body, ensure_ascii=False).encode("utf-8")
                headers["Content-Type"] = "application/json; charset=utf-8"
            if token:
                headers["Authorization"] = f"Bearer {token}"
            url = f"{self.prefix}/api/v{API_VERSION}{path}"
            if query:
                url += "?" + urlencode(query)
            try:
                conn.request(method, url, body=data, headers=headers)
                resp = conn.getresponse()
                raw = resp.read(50_000_000)
            except (OSError, http.client.HTTPException) as exc:
                raise SyncError("err_c_offline", detail=type(exc).__name__) from None
        finally:
            conn.close()
        try:
            payload = json.loads(raw.decode("utf-8")) if raw else {}
        except ValueError:
            raise SyncError("err_c_bad_response", status=resp.status) from None
        if resp.status == 401:
            raise AuthError("err_c_auth", detail=payload.get("error", ""))
        if resp.status == 403:
            raise SyncError("err_c_permission", permission=payload.get("permission", ""))
        if resp.status >= 400:
            raise SyncError("err_c_server", status=resp.status,
                            detail=payload.get("error", ""))
        return payload


class SyncClient:
    """Push the outbox, pull changes, verify integrity. One sync at a time."""

    TOKEN_PREFIX = "commerce-token"

    def __init__(self, store, secrets, transport_factory=Transport):
        self.store = store
        self.secrets = secrets
        self.transport_factory = transport_factory
        self._lock = threading.Lock()
        self.last_error: str = ""

    # ---------------------------------------------------------------- config
    def configure(self, url: str, pin: str | None = None, ca_file: str | None = None,
                  *, wipe_cache: bool = False) -> None:
        """Point this cache at a server. The cache and outbox belong to exactly one
        server: switching to another server is refused while the cache holds data,
        unless the caller explicitly confirmed wiping it (or uses another profile)."""
        url = normalize_url(url)
        old = self.store.meta("server_url")
        if old and old != url:
            if not self.store.is_empty():
                if not wipe_cache:
                    raise SyncError("err_c_cache_other_server", server=old)
                if self.store.open_ops():
                    raise SyncError("err_c_cache_unsent", count=self.store.open_ops())
            try:
                self.secrets.delete(self._token_key())
            except AppError:
                pass
            self.store.wipe()
        self.store.set_meta("server_url", url)
        self.store.set_meta("pin_sha256", clean_pin(pin) or None)
        self.store.set_meta("ca_file", ca_file or None)

    @property
    def configured(self) -> bool:
        return bool(self.store.meta("server_url"))

    def transport(self) -> Transport:
        url = self.store.meta("server_url")
        if not url:
            raise SyncError("err_c_server_url")
        return self.transport_factory(url, pin=self.store.meta("pin_sha256"),
                                      ca_file=self.store.meta("ca_file"))

    def _token_key(self) -> str:
        return f"{self.TOKEN_PREFIX}:{self.store.meta('server_url')}:{self.store.device_id}"

    def token(self) -> str | None:
        return self.secrets.get(self._token_key())

    @property
    def signed_in(self) -> bool:
        try:
            return bool(self.token())
        except AppError:
            return False

    def login(self, username: str, password: str) -> dict:
        t = self.transport()
        res = t.request("POST", "/auth/login", {"username": username, "password": password,
                                                "device_id": self.store.device_id})
        u = res["user"]
        prev = self.store.meta("user_id")
        if prev and prev != u["id"] and self.store.open_ops():
            # unsent work of another account must not be sent with this account
            try:
                self.transport().request("POST", "/auth/logout", {}, token=res["token"])
            except SyncError:
                pass
            raise SyncError("err_c_other_account_unsent", count=self.store.open_ops())
        self.secrets.set(self._token_key(), res["token"])
        self.store.set_meta("username", u["username"])
        self.store.set_meta("role", u["role"])
        self.store.set_meta("user_id", u["id"])
        self.store.log("login", f"{u['username']} ({u['role']})")
        return u

    def logout(self) -> None:
        tok = self.token()
        if tok:
            try:
                self.transport().request("POST", "/auth/logout", {}, token=tok)
            except SyncError:
                pass
        self.secrets.delete(self._token_key())
        self.store.set_meta("role", None)
        self.store.log("logout")

    def _check_identity(self, me: dict) -> None:
        uid = me["user"]["id"]
        prev = self.store.meta("user_id")
        if prev and prev != uid and self.store.open_ops():
            raise SyncError("err_c_other_account_unsent", count=self.store.open_ops())
        self.store.set_meta("user_id", uid)

    def call(self, method: str, path: str, body=None, query=None) -> dict:
        tok = self.token()
        if not tok:
            raise AuthError("err_c_auth", detail="signed out")
        return self.transport().request(method, path, body, token=tok, query=query)

    # ---------------------------------------------------------------- sync
    def health(self) -> dict:
        return self.transport().request("GET", "/health")

    def sync(self, wait: bool = False) -> dict:
        """One push+pull round. A second concurrent call returns {"skipped": True}
        unless ``wait`` is set, then it runs after the running one."""
        if not self._lock.acquire(blocking=wait, timeout=120 if wait else -1):
            return {"skipped": True}
        try:
            return self._sync()
        except SyncError as exc:
            self.last_error = exc.message()
            self.store.set_meta("last_sync_status", "error")
            self.store.set_meta("last_sync_error", exc.key)
            self.store.log("sync_failed", exc.message("en"), "error")
            raise
        finally:
            self._lock.release()

    def _sync(self) -> dict:
        summary = {"pushed": 0, "applied": 0, "conflicts": 0, "rejected": 0, "blocked": 0,
                   "pulled": 0}
        me = self.call("GET", "/me")
        self._check_identity(me)
        self.store.set_meta("role", me["user"]["role"])
        epoch = me.get("epoch")
        if epoch and self.store.meta("epoch") not in (None, epoch):
            self.store.reset_server_state()
        if epoch:
            self.store.set_meta("epoch", epoch)
        # push in batches, preserving order
        while True:
            ops = self.store.pending_ops(100)
            if not ops:
                break
            body = {"device_id": self.store.device_id, "ops": [
                {"op_id": o["op_id"], "op": o["op"], "entity": o["entity"],
                 "record_id": o["record_id"], "base_revision": o["base_revision"],
                 "after_op": o["after_op"], "payload": json.loads(o["payload"])} for o in ops]}
            try:
                res = self.call("POST", "/sync/push", body)
            except SyncError as exc:
                self.store.mark_attempt([o["op_id"] for o in ops], exc.key)
                raise
            by_id = {r["op_id"]: r for r in res.get("results", [])}
            progressed = False
            for o in ops:
                r = by_id.get(o["op_id"])
                if r is None:
                    continue
                self.store.apply_result(o, r)
                progressed = True
                summary["pushed"] += 1
                key = {"applied": "applied", "duplicate": "applied", "conflict": "conflicts",
                       "rejected": "rejected", "blocked": "blocked"}.get(r["status"])
                if key:
                    summary[key] += 1
            if not progressed:
                break
        # pull
        while True:
            cursor = int(self.store.meta("cursor", "0") or 0)
            res = self.call("GET", "/sync/pull", query={"since": cursor, "limit": 500})
            if res.get("epoch") and res["epoch"] != self.store.meta("epoch"):
                self.store.reset_server_state()
                self.store.set_meta("epoch", res["epoch"])
                continue
            summary["pulled"] += self.store.apply_changes(res.get("changes", []))
            self.store.set_meta("cursor", str(res["cursor"]))
            if not res.get("has_more"):
                break
        integ = self.verify_integrity()
        summary["integrity_ok"] = integ["ok"]
        stamp = datetime.now().astimezone().isoformat(timespec="seconds")
        self.store.set_meta("last_sync_at", stamp)
        self.store.set_meta("last_sync_status", "ok" if integ["ok"] else "integrity")
        self.store.set_meta("last_sync_error", None)
        self.last_error = ""
        self.store.log("sync_ok", json.dumps(summary))
        return summary

    def verify_integrity(self) -> dict:
        srv = self.call("GET", "/integrity")
        counts, digest = self.store.integrity_digest()
        ok = srv["digest"] == digest
        if not ok:
            self.store.log("integrity_mismatch", f"server={srv['counts']} local={counts}",
                           "error")
            # heal: forget server copies (local unsent work stays) and download again
            self.store.reset_server_state()
        return {"ok": ok, "server": srv["counts"], "local": counts}

    def status(self) -> dict:
        c = self.store.counts()
        return {"configured": self.configured, "signed_in": self.signed_in,
                "server_url": self.store.meta("server_url", ""),
                "username": self.store.meta("username", ""), "role": self.store.role,
                "last_sync_at": self.store.meta("last_sync_at", ""),
                "last_status": self.store.meta("last_sync_status", ""),
                "last_error": self.store.meta("last_sync_error", "") or "",
                "pending": c.get("pending", 0), "blocked": c.get("blocked", 0),
                "rejected": c.get("rejected", 0), "conflicts": c.get("open_conflicts", 0)}
