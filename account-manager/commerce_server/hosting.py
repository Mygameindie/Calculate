"""Host the sync server from the desktop app (same executable).

Rules:
* Secure default: binds to 127.0.0.1 only. LAN access is an explicit opt-in
  (``set_lan``); the app never changes the Windows firewall.
* Never two servers on one data folder: ``serve`` holds an exclusive lock
  file; ``start_background`` first checks the lock, the PID and a pinned HTTPS
  health check, and refuses a port that something else is using.
* Never recreate over existing data: ``setup`` refuses a folder that already
  has a configuration, certificate, database or users; existing setups (for
  example ``C:\\ProgramData\\CommerceServer`` from 1.1.0) are detected and
  reused as they are.
* Running without the main window: the server is a separate background
  process of the same executable (``AccountManager.exe server ... serve``) and
  can be started at Windows sign-in through an opt-in per-user Run entry.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

from accountmanager.errors import AppError, ValidationError

from .__main__ import DEFAULT_PORT, default_dir, load_config

LOCK = "server.lock"
INFO = "server.run.json"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "AccountManagerSyncServer"


class HostingError(AppError):
    pass


# ---------------------------------------------------------------- folders
def own_dir(app_root: Path) -> Path:
    return Path(app_root) / "server"


def candidates(app_root: Path) -> list[Path]:
    """Folders that may hold a server setup: the app's own, then the 1.1.0
    CommerceServer default (C:\\ProgramData\\CommerceServer or COMMERCE_SERVER_HOME)."""
    out = [own_dir(app_root)]
    d = default_dir()
    if d not in out:
        out.append(d)
    return out


def is_configured(d: Path) -> bool:
    d = Path(d)
    return any((d / f).exists() for f in ("config.json", "server.crt", "server.key",
                                         "commerce.db"))


def find_existing(app_root: Path) -> Path | None:
    for d in candidates(app_root):
        if is_configured(d):
            return d
    return None


def lan_addresses() -> list[str]:
    ips = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127."):
                ips.add(ip)
    except OSError:
        pass
    return sorted(ips)


# ---------------------------------------------------------------- setup
def setup(d: Path, admin: str, password: str, *, port: int = DEFAULT_PORT,
          lan: bool = False) -> dict:
    """First-time setup of a new, empty folder: certificate, config, database
    and the first administrator. Refuses any folder that already has data."""
    from .service import Service
    from .tls import generate
    d = Path(d)
    if is_configured(d):
        raise HostingError("err_c_host_exists", folder=str(d))
    if not (1024 <= int(port) <= 65535):
        raise ValidationError("err_c_field_invalid", field="port")
    d.mkdir(parents=True, exist_ok=True)
    cfg = {"db": f"sqlite:///{(d / 'commerce.db').as_posix()}", "port": int(port),
           "bind": "0.0.0.0" if lan else "127.0.0.1", "backup_hours": 24}
    svc = None
    try:
        # validate the password before anything is written
        from .service import hash_password
        hash_password(password)
        fp = generate(d / "server.crt", d / "server.key",
                      ["localhost", "127.0.0.1"] + lan_addresses())
        (d / "config.json").write_text(json.dumps(cfg, indent=1), encoding="utf-8")
        svc = Service(cfg["db"], backup_dir=d / "backups")
        if svc.user_count() == 0:
            svc.create_user(admin, password, "admin")
    finally:
        if svc is not None:
            svc.db.close()
    return status(d) | {"fingerprint": fp}


def set_lan(d: Path, enabled: bool) -> dict:
    """Explicit opt-in/out of LAN access (takes effect at the next start)."""
    p = Path(d) / "config.json"
    cfg = json.loads(p.read_text(encoding="utf-8"))
    cfg["bind"] = "0.0.0.0" if enabled else "127.0.0.1"
    p.write_text(json.dumps(cfg, indent=1), encoding="utf-8")
    return status(d)


# ---------------------------------------------------------------- status
def fingerprint(d: Path) -> str | None:
    from .tls import cert_fingerprint
    c = Path(d) / "server.crt"
    return cert_fingerprint(c) if c.exists() else None


def pid_alive(pid: int) -> bool:
    if not pid or pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, int(pid))   # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
        k32.CloseHandle(h)
        return bool(ok) and code.value == 259          # STILL_ACTIVE
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def health(d: Path, port: int | None = None, timeout: float = 3) -> dict | None:
    from commerce.sync_client import SyncError, Transport
    fp = fingerprint(d)
    if not fp:
        return None
    port = port or load_config(Path(d))["port"]
    try:
        return Transport(f"https://127.0.0.1:{port}", pin=fp, timeout=timeout).request(
            "GET", "/health")
    except (SyncError, OSError):
        return None


def port_free(port: int) -> bool:
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", int(port)))
            return True
        except OSError:
            return False


def status(d: Path) -> dict:
    d = Path(d)
    out = {"folder": str(d), "configured": is_configured(d), "running": False,
           "fingerprint": None, "port": None, "bind": None, "lan": False, "pid": None,
           "url": None, "autostart": False}
    if not out["configured"]:
        return out
    cfg = load_config(d)
    out.update(port=cfg["port"], bind=cfg["bind"], lan=cfg["bind"] not in ("127.0.0.1",
                                                                          "localhost"),
               fingerprint=fingerprint(d), url=f"https://127.0.0.1:{cfg['port']}")
    info = d / INFO
    if info.exists():
        try:
            out["pid"] = json.loads(info.read_text(encoding="utf-8")).get("pid")
        except ValueError:
            pass
    h = health(d, cfg["port"])
    out["running"] = bool(h)
    out["health"] = h
    try:
        out["autostart"] = autostart_enabled(d)
    except OSError:
        pass
    return out


# ---------------------------------------------------------------- lock (used by serve)
class ServeLock:
    """Exclusive lock on <folder>/server.lock for the lifetime of ``serve``."""

    def __init__(self, d: Path):
        self.path = Path(d) / LOCK
        self.fh = None

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self.path, "a+b")  # noqa: SIM115
        try:
            if sys.platform == "win32":
                import msvcrt
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.close()
            return False
        self.fh = fh
        return True

    def release(self) -> None:
        if self.fh is not None:
            try:
                if sys.platform == "win32":
                    import msvcrt
                    self.fh.seek(0)
                    msvcrt.locking(self.fh.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
            self.fh.close()
            self.fh = None


def write_run_info(d: Path, port: int, bind: str) -> None:
    (Path(d) / INFO).write_text(json.dumps({"pid": os.getpid(), "port": port, "bind": bind,
                                            "started_at": time.time()}), encoding="utf-8")


# ---------------------------------------------------------------- start / stop
def server_command(d: Path) -> list[str]:
    """Command line that runs the bundled server for folder d."""
    if getattr(sys, "frozen", False):
        return [sys.executable, "server", "--data-dir", str(d), "serve"]
    root = Path(__file__).resolve().parent.parent
    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe")
    return [str(pyw if pyw.exists() else exe), str(root / "run_gui.py"), "server",
            "--data-dir", str(d), "serve"]


def start_background(d: Path, wait: float = 25, popen=subprocess.Popen) -> dict:
    """Start the server for folder d as a separate background process, unless it
    already runs. Never starts a second instance or uses a busy port."""
    d = Path(d)
    if not is_configured(d):
        raise HostingError("err_c_host_not_configured", folder=str(d))
    st = status(d)
    if st["running"]:
        return st | {"started": False}
    probe = ServeLock(d)
    if not probe.acquire():
        raise HostingError("err_c_host_locked", folder=str(d))
    probe.release()
    if not port_free(st["port"]):
        raise HostingError("err_c_host_port_busy", port=st["port"])
    flags = 0
    if sys.platform == "win32":
        flags = 0x00000008 | 0x00000200 | 0x08000000   # DETACHED | NEW_GROUP | NO_WINDOW
    env = dict(os.environ)
    popen(server_command(d), cwd=str(d), env=env, creationflags=flags,
          stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
          close_fds=True)
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        st = status(d)
        if st["running"]:
            return st | {"started": True}
        time.sleep(0.5)
    raise HostingError("err_c_host_start_failed", folder=str(d))


def stop(d: Path, wait: float = 15) -> bool:
    """Stop the server started for folder d (only the PID recorded by it)."""
    d = Path(d)
    info = d / INFO
    if not info.exists():
        return False
    pid = json.loads(info.read_text(encoding="utf-8")).get("pid")
    if not pid_alive(pid):
        return False
    probe = ServeLock(d)
    if probe.acquire():          # nobody holds the lock: the PID is not our server
        probe.release()
        return False
    if sys.platform == "win32":
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x0001 | 0x1000, False, int(pid))   # TERMINATE | QUERY
        if h:
            k32.TerminateProcess(h, 0)
            k32.CloseHandle(h)
    else:
        import signal
        os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline and pid_alive(pid):
        time.sleep(0.2)
    return not pid_alive(pid)


# ---------------------------------------------------------------- start at sign-in
class _WinReg:
    def get(self):
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
                return winreg.QueryValueEx(k, RUN_VALUE)[0]
        except FileNotFoundError:
            return None

    def set(self, value):
        import winreg
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.SetValueEx(k, RUN_VALUE, 0, winreg.REG_SZ, value)

    def delete(self):
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                                winreg.KEY_SET_VALUE) as k:
                winreg.DeleteValue(k, RUN_VALUE)
        except FileNotFoundError:
            pass


REGISTRY = _WinReg()   # tests replace this; development never writes the real key


def autostart_command(d: Path) -> str:
    return subprocess.list2cmdline(server_command(d))


def autostart_enabled(d: Path) -> bool:
    if sys.platform != "win32" and REGISTRY.__class__ is _WinReg:
        return False
    v = REGISTRY.get()
    return bool(v) and v == autostart_command(d)


def set_autostart(d: Path, enabled: bool) -> bool:
    """Opt-in per-user "start at Windows sign-in" (no service, no admin rights)."""
    if enabled:
        if not is_configured(d):
            raise HostingError("err_c_host_not_configured", folder=str(d))
        REGISTRY.set(autostart_command(d))
    elif REGISTRY.get() is not None:
        REGISTRY.delete()
    return autostart_enabled(d)
