"""Who is acting: the local Windows owner or a scoped automation token."""

from __future__ import annotations

import getpass
import os
from dataclasses import dataclass, field

# All scopes an automation token may be granted. Owner-only operations
# (token management, approval decisions, credential secret values) have no
# scope and can never be granted to automation.
SCOPES = (
    "accounts:read", "accounts:write",
    "transactions:read", "transactions:write",
    "budgets:read", "budgets:write",
    "subscriptions:read", "subscriptions:write",
    "assets:read", "assets:write",
    "credentials:read", "credentials:write",
    "reports:read", "reports:write",
    "settings:read", "settings:write",
    "audit:read", "backup:write", "import:write",
)


@dataclass(frozen=True)
class Actor:
    type: str  # "owner" | "automation"
    id: str
    name: str
    token_id: int | None = None
    scopes: frozenset = field(default_factory=frozenset)

    @property
    def is_owner(self) -> bool:
        return self.type == "owner"

    def has(self, scope: str) -> bool:
        return self.is_owner or scope in self.scopes

    def describe(self) -> str:
        return f"{self.type}:{self.name}"


def owner_actor() -> Actor:
    try:
        user = getpass.getuser()
    except Exception:  # pragma: no cover - extremely unusual
        user = "unknown"
    domain = os.environ.get("USERDOMAIN") or os.environ.get("COMPUTERNAME") or "local"
    return Actor("owner", f"{domain}\\{user}", user)
