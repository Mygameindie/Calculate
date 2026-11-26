"""Application directories. All required directories are created automatically."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from .version import APP_NAME

ENV_HOME = "ACCOUNTMANAGER_HOME"


@dataclass(frozen=True)
class AppPaths:
    root: Path

    @property
    def database(self) -> Path:
        return self.root / "accountmanager.db"

    @property
    def backups(self) -> Path:
        return self.root / "backups"

    @property
    def exports(self) -> Path:
        return self.root / "exports"

    @property
    def reports(self) -> Path:
        return self.root / "reports"

    @property
    def logs(self) -> Path:
        return self.root / "logs"

    def ensure(self) -> "AppPaths":
        for p in (self.root, self.backups, self.exports, self.reports, self.logs):
            p.mkdir(parents=True, exist_ok=True)
        return self


def default_root() -> Path:
    env = os.environ.get(ENV_HOME)
    if env:
        return Path(env)
    local = os.environ.get("LOCALAPPDATA")
    base = Path(local) if local else Path.home() / "AppData" / "Local"
    return base / APP_NAME


def get_paths(root: str | os.PathLike | None = None) -> AppPaths:
    return AppPaths(Path(root) if root else default_root()).ensure()
