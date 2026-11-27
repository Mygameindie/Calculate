"""One executable, three entry points.

    AccountManager.exe                     desktop app (ledger + sales + customers ...)
    AccountManager.exe cli <args>          automation command line (was AccountManagerCLI.exe)
    AccountManager.exe server <args>       sync server (was CommerceServer.exe), e.g.
                                           "server serve --data-dir D" runs in the background

The executable is built windowed; for ``cli`` and ``server`` the standard
streams are re-attached to the caller's pipes or console so JSON output and
exit codes work exactly like the former console programs.
"""

from __future__ import annotations

import io
import os
import sys


def _attach_stdio() -> None:
    if sys.platform != "win32":
        return
    if sys.stdout is not None and sys.stderr is not None and sys.stdin is not None:
        return
    import ctypes
    import msvcrt
    k32 = ctypes.windll.kernel32
    k32.GetStdHandle.restype = ctypes.c_void_p

    def handle(n):
        h = k32.GetStdHandle(n)
        return h if h not in (None, 0, ctypes.c_void_p(-1).value) else None

    hs = {"stdin": handle(-10), "stdout": handle(-11), "stderr": handle(-12)}
    if not hs["stdout"]:
        # started from a console without redirection: borrow the parent console
        if k32.AttachConsole(ctypes.c_uint32(-1).value):
            hs = {"stdin": handle(-10), "stdout": handle(-11), "stderr": handle(-12)}
    for name, mode in (("stdin", "r"), ("stdout", "w"), ("stderr", "w")):
        if getattr(sys, name) is not None or not hs[name]:
            continue
        try:
            fd = msvcrt.open_osfhandle(hs[name], os.O_RDONLY if mode == "r" else os.O_WRONLY)
            raw = os.fdopen(fd, mode + "b", buffering=0)
            stream = io.TextIOWrapper(io.BufferedReader(raw) if mode == "r" else
                                      io.BufferedWriter(raw), encoding="utf-8",
                                      line_buffering=True, write_through=True)
            setattr(sys, name, stream)
        except OSError:
            pass
    for name in ("stdout", "stderr"):
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))  # noqa: SIM115


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "cli":
        _attach_stdio()
        from .cli import run
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
        return run(argv[1:])
    if argv and argv[0] == "server":
        _attach_stdio()
        from commerce_server.__main__ import main as server_main
        return server_main(argv[1:]) or 0
    from .gui.app import main as gui_main
    return gui_main(argv)


if __name__ == "__main__":
    sys.exit(main())
