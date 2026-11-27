"""PyInstaller entry point for AccountManager.exe: the desktop app, plus the
``cli`` and ``server`` subcommands (see accountmanager/launcher.py)."""

import sys

from accountmanager.launcher import main

if __name__ == "__main__":
    sys.exit(main())
