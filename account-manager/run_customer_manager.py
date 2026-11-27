"""Launcher for CustomerManager.exe (PyInstaller entry point)."""

import sys

from customermanager.app import main

if __name__ == "__main__":
    sys.exit(main())
