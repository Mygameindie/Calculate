"""Local preferences (no secrets) and data folders."""

from __future__ import annotations

import json
import os
from pathlib import Path

from . import APP_NAME

ENV_HOME = "CUSTOMERMANAGER_HOME"
DEFAULTS = {"language": "th", "theme": "light", "sync_minutes": 2, "currency": "THB",
            "backup_hours": 24, "backup_keep": 14, "last_backup_at": "",
            "business": {"name": "", "address": "", "tax_id": "", "footer": ""}}


def default_root() -> Path:
    env = os.environ.get(ENV_HOME)
    if env:
        return Path(env)
    local = os.environ.get("LOCALAPPDATA")
    return (Path(local) if local else Path.home() / "AppData" / "Local") / APP_NAME


class Settings:
    def __init__(self, root: Path):
        self.root = Path(root)
        for sub in ("", "backups", "exports", "logs"):
            (self.root / sub).mkdir(parents=True, exist_ok=True)
        self.file = self.root / "settings.json"
        self.data = dict(DEFAULTS)
        if self.file.exists():
            try:
                self.data.update(json.loads(self.file.read_text(encoding="utf-8")))
            except ValueError:
                pass

    @property
    def database(self) -> Path:
        return self.root / "commerce.db"

    @property
    def backups(self) -> Path:
        return self.root / "backups"

    @property
    def exports(self) -> Path:
        return self.root / "exports"

    @property
    def logs(self) -> Path:
        return self.root / "logs"

    def get(self, key):
        return self.data.get(key, DEFAULTS.get(key))

    def set(self, key, value) -> None:
        self.data[key] = value
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=1, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.file)
