"""Bring a 1.1.0 Customer Manager cache into the single 1.2.0 app without loss.

1.1.0 had two caches on Windows: the Calculate App's ``<AccountManager>\\commerce.db``
(used as is by 1.2.0) and Customer Manager's ``<CustomerManager>\\commerce.db``.

Decision (the server stays authoritative for synced records; unsent work is
never dropped and two server/account scopes are never merged):

* legacy cache missing or empty                      -> nothing to do
* this app's cache is empty                          -> adopt: verified backups of both
  files, then the legacy cache (records, outbox with its operation ids, device id,
  server and account) becomes this app's cache; its sign-in token is copied too
* this app's cache has data, legacy has no unsent    -> nothing to bring over (all of
  it is on its server); the legacy file stays untouched
* this app's cache has data, legacy has unsent work  -> blocked: the user syncs the
  legacy profile (its own server, account and token) from the Sync page first

The legacy file is never modified by adoption and never deleted.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from datetime import datetime
from pathlib import Path

from accountmanager.errors import ValidationError

from .local_store import LocalStore

MARK = "legacy_cm_state"


def legacy_root() -> Path:
    env = os.environ.get("CUSTOMERMANAGER_HOME")
    if env:
        return Path(env)
    local = os.environ.get("LOCALAPPDATA")
    return (Path(local) if local else Path.home() / "AppData" / "Local") / "CustomerManager"


def legacy_db(root: Path | None = None) -> Path:
    return Path(root or legacy_root()) / "commerce.db"


def _summary(path: Path) -> dict:
    """Read-only look at a cache file."""
    out = {"exists": path.is_file(), "records": 0, "open_ops": 0, "server_url": None,
           "user_id": None, "username": None, "device_id": None}
    if not out["exists"]:
        return out
    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        meta = {r[0]: r[1] for r in conn.execute("SELECT key, value FROM meta")}
        out.update(records=conn.execute("SELECT COUNT(*) FROM records").fetchone()[0],
                   open_ops=conn.execute(
                       "SELECT COUNT(*) FROM outbox WHERE status IN "
                       "('pending','conflict','blocked','rejected')").fetchone()[0],
                   server_url=meta.get("server_url"), user_id=meta.get("user_id"),
                   username=meta.get("username"), device_id=meta.get("device_id"))
    except sqlite3.DatabaseError:
        out["unreadable"] = True
    finally:
        conn.close()
    return out


def inspect(store: LocalStore, path: Path | None = None) -> dict:
    path = Path(path or legacy_db())
    leg = _summary(path)
    cur_empty = store.is_empty()
    state = store.meta(MARK)
    adopted_here = bool(state) and '"adopted"' in state and leg["device_id"] and         leg["device_id"] == store.meta("device_id")
    if not leg["exists"] or leg.get("unreadable"):
        action = "none"
    elif adopted_here:
        # this cache IS the adopted copy (same device id and operation ids); the
        # server de-duplicates anything the old file might still send
        action = "adopted"
    elif leg["records"] == 0 and leg["open_ops"] == 0:
        action = "none"
    elif cur_empty:
        action = "adopt"
    elif leg["open_ops"] == 0:
        action = "synced"
    else:
        action = "needs_sync"
    same = bool(leg["server_url"]) and leg["server_url"] == store.meta("server_url")
    return {"path": str(path), "legacy": leg, "current_empty": cur_empty,
            "same_server": same, "action": action, "state": state}


def _backup(src: Path, target_dir: Path, label: str) -> dict:
    target_dir.mkdir(parents=True, exist_ok=True)
    dst = target_dir / f"{label}-{datetime.now():%Y%m%d-%H%M%S-%f}.db"
    s = sqlite3.connect(f"file:{src.as_posix()}?mode=ro", uri=True)
    d = sqlite3.connect(str(dst))
    try:
        s.backup(d)
        if d.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValidationError("err_backup_corrupt", file=dst.name)
    finally:
        d.close()
        s.close()
    blob = dst.read_bytes()
    man = {"file": dst.name, "source": str(src), "sha256": hashlib.sha256(blob).hexdigest(),
           "size": len(blob), "created_at": datetime.now().astimezone().isoformat(
               timespec="seconds")}
    dst.with_suffix(".json").write_text(json.dumps(man, indent=1), encoding="utf-8")
    man["path"] = str(dst)
    return man


def adopt(store: LocalStore, backups: Path, path: Path | None = None,
          legacy_secrets=None, secrets=None) -> dict:
    """Adopt the legacy cache into an EMPTY app cache (verified backups first)."""
    path = Path(path or legacy_db())
    info = inspect(store, path)
    if info["action"] != "adopt":
        raise ValidationError("err_c_legacy_not_adoptable", action=info["action"])
    b_cur = store.backup_to(Path(backups) / f"app-cache-before-adopt-"
                            f"{datetime.now():%Y%m%d-%H%M%S-%f}.db")
    b_leg = _backup(path, Path(backups), "customermanager-1.1-cache")
    store.restore_from(Path(b_leg["path"]), expected_sha256=b_leg["sha256"])
    after = _summary(store.path)
    if after["records"] != info["legacy"]["records"] or \
            after["open_ops"] != info["legacy"]["open_ops"]:
        raise ValidationError("err_c_legacy_verify")
    token = False
    if legacy_secrets is not None and secrets is not None and after["server_url"]:
        key = f"commerce-token:{after['server_url']}:{after['device_id']}"
        try:
            tok = legacy_secrets.get(key)
            if tok:
                secrets.set(key, tok)
                token = True
        except Exception:  # noqa: BLE001 - the user can sign in again
            token = False
    store.set_meta(MARK, json.dumps({"state": "adopted", "from": str(path),
                                     "backup": b_leg["file"]}))
    store.log("legacy_adopted", f"{path} records={after['records']} "
              f"unsent={after['open_ops']} token={token}", "warning")
    return {"adopted": True, "records": after["records"], "unsent": after["open_ops"],
            "token_copied": token, "backups": [Path(b_cur).name, b_leg["file"]]}


def legacy_client(path: Path | None = None, legacy_secrets=None):
    """A sync client for the legacy profile (its own server, account and token)."""
    from .sync_client import SyncClient
    if legacy_secrets is None:
        from accountmanager.secrets_store import SecretStore
        legacy_secrets = SecretStore("CustomerManager")
    return SyncClient(LocalStore(Path(path or legacy_db())), legacy_secrets)


def auto(store: LocalStore, backups: Path, path: Path | None = None,
         legacy_secrets=None, secrets=None) -> dict:
    """Startup step: adopt when safe, otherwise only report."""
    info = inspect(store, path)
    if info["action"] == "adopt":
        info["result"] = adopt(store, backups, path, legacy_secrets, secrets)
        info["action"] = "adopted"
    elif info["action"] == "synced" and not info["state"]:
        store.set_meta(MARK, json.dumps({"state": "synced", "from": info["path"]}))
        store.log("legacy_synced", f"{info['path']} has no unsent work; nothing to copy")
    return info
