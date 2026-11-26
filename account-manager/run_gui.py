"""PyInstaller entry point for AccountManager.exe (GUI)."""

import sys

from accountmanager.gui.app import main

if __name__ == "__main__":
    sys.exit(main())
