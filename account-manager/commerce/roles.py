"""User roles and permissions. The server enforces them; clients only use
them to hide actions the signed-in user cannot perform. Unknown roles or
permissions are always denied (fail closed)."""

from __future__ import annotations

PERMISSIONS = (
    "read", "customers:write", "customers:archive", "customers:erase",
    "orders:write", "orders:cancel", "payments:record", "payments:refund",
    "products:write", "currencies:write", "reports:read", "data:export",
    "audit:read", "backup:create", "backup:restore", "users:manage",
)

ROLES: dict[str, frozenset] = {
    "admin": frozenset(PERMISSIONS),
    "manager": frozenset({
        "read", "customers:write", "customers:archive", "orders:write", "orders:cancel",
        "payments:record", "payments:refund", "products:write", "currencies:write",
        "reports:read", "data:export", "audit:read", "backup:create"}),
    "sales": frozenset({
        "read", "customers:write", "orders:write", "payments:record", "reports:read"}),
    "viewer": frozenset({"read", "reports:read"}),
}


def allowed(role: str | None, permission: str) -> bool:
    perms = ROLES.get(role or "")
    return bool(perms) and permission in perms


def role_names() -> list[str]:
    return list(ROLES)
