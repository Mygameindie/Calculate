"""HTTPS JSON API, version 1 (stdlib ``http.server`` + ``ssl``).

    GET  /api/v1/health                       no auth
    POST /api/v1/auth/login | /auth/logout
    GET  /api/v1/me
    POST /api/v1/sync/push                    idempotent by op_id
    GET  /api/v1/sync/pull?since=N&limit=M    change feed by sequence cursor
    GET  /api/v1/integrity
    GET  /api/v1/customers/<id>/export        data:export
    GET  /api/v1/audit?limit=&entity=&record_id=   audit:read
    GET/POST /api/v1/users, POST /api/v1/users/<id>   users:manage
    GET/POST /api/v1/admin/backups            backup:create
    GET  /api/v1/admin/backups/<file>         backup:restore (download)
    POST /api/v1/admin/restore                backup:restore
"""

from __future__ import annotations

import json
import logging
import re
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from accountmanager.errors import AppError, NotFound, ValidationError

from commerce import API_VERSION, roles

from .service import Denied, Service, Unauthorized

log = logging.getLogger("commerce_server")
MAX_BODY = 20_000_000
PREFIX = f"/api/v{API_VERSION}"


class Handler(BaseHTTPRequestHandler):
    server_version = "CommerceServer"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = 60

    @property
    def svc(self) -> Service:
        return self.server.service  # type: ignore[attr-defined]

    def log_message(self, fmt, *args):  # route to logging, never print tokens
        log.info("%s %s", self.address_string(), fmt % args)

    def _send(self, code: int, obj, raw: bytes | None = None,
              ctype: str = "application/json; charset=utf-8") -> None:
        body = raw if raw is not None else json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Strict-Transport-Security", "max-age=31536000")
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY:
            raise ValidationError("err_c_too_large")
        raw = self.rfile.read(n) if n else b"{}"
        try:
            data = json.loads(raw.decode("utf-8"))
        except ValueError:
            raise ValidationError("err_c_bad_json") from None
        if not isinstance(data, dict):
            raise ValidationError("err_c_bad_json")
        return data

    def _token(self) -> str | None:
        h = self.headers.get("Authorization") or ""
        return h[7:].strip() if h.startswith("Bearer ") else None

    def _auth(self):
        return self.svc.authenticate(self._token())

    def do_GET(self):  # noqa: N802
        self._dispatch("GET")

    def do_POST(self):  # noqa: N802
        self._dispatch("POST")

    def _dispatch(self, method: str) -> None:
        url = urlsplit(self.path)
        path = url.path
        q = {k: v[-1] for k, v in parse_qs(url.query).items()}
        try:
            if not path.startswith(PREFIX + "/"):
                raise NotFound("err_not_found", entity="path", id=path)
            route = path[len(PREFIX):]
            body = self._body() if method == "POST" else {}
            result = self._route(method, route, q, body)
            if isinstance(result, tuple):
                self._send(200, None, raw=result[0], ctype=result[1])
            else:
                self._send(200, result)
        except Unauthorized as exc:
            self._send(401, {"error": exc.params.get("detail", "unauthorized")})
        except Denied as exc:
            self._send(403, {"error": "forbidden", "permission": exc.permission})
        except NotFound as exc:
            self._send(404, {"error": exc.key})
        except AppError as exc:
            self._send(400, {"error": exc.key,
                             "params": {k: str(v) for k, v in exc.params.items()}})
        except Exception:  # noqa: BLE001
            log.exception("request failed")
            self._send(500, {"error": "internal"})
        finally:
            self.svc.db.close()

    def _route(self, method: str, route: str, q: dict, body: dict):
        svc = self.svc
        if route == "/health" and method == "GET":
            return svc.health()
        if route == "/auth/login" and method == "POST":
            return svc.login(str(body.get("username", "")), str(body.get("password", "")),
                             str(body.get("device_id", ""))[:64])
        user, session = self._auth()
        if route == "/auth/logout" and method == "POST":
            svc.logout(self._token())
            return {"ok": True}
        if route == "/me":
            return {"user": svc.public_user(user), "epoch": svc.epoch,
                    "permissions": sorted(p for p in roles.PERMISSIONS if user.can(p))}
        if route == "/sync/push" and method == "POST":
            return {"results": svc.push(user, body.get("device_id", session["device_id"]),
                                        body.get("ops"))}
        if route == "/sync/pull":
            return svc.pull(user, int(q.get("since", 0) or 0), int(q.get("limit", 500) or 500))
        if route == "/integrity":
            return svc.integrity(user)
        if route == "/audit":
            return {"entries": svc.audit_entries(user, int(q.get("limit", 200) or 200),
                                                 q.get("entity", ""), q.get("record_id", "")),
                    "verify": svc.verify_audit() if user.can("audit:read") else None}
        m = re.fullmatch(r"/customers/([0-9a-f-]{36})/export", route)
        if m:
            return svc.export_customer(user, m.group(1))
        if route == "/users":
            if method == "POST":
                return svc.create_user(body.get("username", ""), body.get("password", ""),
                                       body.get("role", ""), actor=user,
                                       display_name=str(body.get("display_name", ""))[:100])
            return {"users": svc.list_users(user)}
        m = re.fullmatch(r"/users/([0-9a-f-]{36})", route)
        if m and method == "POST":
            return svc.update_user(user, m.group(1), role=body.get("role"),
                                   active=body.get("active"), password=body.get("password"))
        if route == "/admin/backups":
            if method == "POST":
                return svc.create_backup(user, "manual")
            return {"backups": svc.list_backups(user)}
        m = re.fullmatch(r"/admin/backups/([A-Za-z0-9._-]+)", route)
        if m and method == "GET":
            return (svc.read_backup(user, m.group(1)), "application/json; charset=utf-8")
        if route == "/admin/restore" and method == "POST":
            if body.get("confirm") != "RESTORE":
                raise ValidationError("err_c_restore_confirm")
            blob = body.get("snapshot")
            return svc.restore(user, name=body.get("file"),
                               blob=json.dumps(blob, ensure_ascii=False, sort_keys=True).encode(
                                   "utf-8") if isinstance(blob, dict) else None,
                               sha256=body.get("sha256"))
        raise NotFound("err_not_found", entity="path", id=route)


class Server(ThreadingHTTPServer):
    """TLS handshakes run in the per-connection thread, so one slow client
    cannot stall the accept loop."""
    daemon_threads = True
    allow_reuse_address = False
    ssl_context: ssl.SSLContext

    def handle_error(self, request, client_address):
        import sys
        exc = sys.exc_info()[1]
        if isinstance(exc, (ssl.SSLError, ConnectionError, TimeoutError, OSError)):
            log.info("connection from %s closed: %s", client_address[0], type(exc).__name__)
        else:
            log.exception("request from %s failed", client_address[0])

    def get_request(self):
        sock, addr = self.socket.accept()
        sock.settimeout(60)
        return self.ssl_context.wrap_socket(sock, server_side=True,
                                            do_handshake_on_connect=False), addr


def make_server(service: Service, host: str, port: int, cert: str, key: str) -> Server:
    srv = Server((host, port), Handler)
    srv.service = service  # type: ignore[attr-defined]
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(cert, key)
    srv.ssl_context = ctx
    return srv


def serve_in_thread(srv: Server) -> threading.Thread:
    t = threading.Thread(target=srv.serve_forever, name="commerce-api", daemon=True)
    t.start()
    return t
