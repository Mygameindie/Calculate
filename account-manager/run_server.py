"""Launcher for CommerceServer.exe (PyInstaller entry point)."""

import sys

from commerce_server.__main__ import main

if __name__ == "__main__":
    sys.exit(main())
