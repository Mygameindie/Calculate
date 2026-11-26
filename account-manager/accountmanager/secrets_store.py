"""Credential secret storage in the operating system vault.

On Windows the `keyring` package uses the Windows Credential Manager
(DPAPI-protected, per Windows user). Secret values never enter the SQLite
database, backups, exports or the audit log.
"""

from __future__ import annotations

from .errors import AppError

SERVICE = "AccountManager"


class SecretStore:
    def __init__(self, namespace: str = ""):
        # namespace keeps separate data directories (e.g. tests) apart
        self.service = SERVICE + (f":{namespace}" if namespace else "")

    def _kr(self):
        try:
            import keyring  # noqa: WPS433
            from keyring.errors import KeyringError  # noqa: F401
        except Exception as exc:  # pragma: no cover
            raise AppError("err_vault_unavailable", detail=str(exc)) from None
        return keyring

    def set(self, key: str, value: str) -> None:
        if not value:
            raise AppError("err_secret_empty")
        try:
            self._kr().set_password(self.service, key, value)
        except AppError:
            raise
        except Exception as exc:
            raise AppError("err_vault_unavailable", detail=type(exc).__name__) from None

    def get(self, key: str) -> str | None:
        try:
            return self._kr().get_password(self.service, key)
        except AppError:
            raise
        except Exception as exc:
            raise AppError("err_vault_unavailable", detail=type(exc).__name__) from None

    def delete(self, key: str) -> None:
        try:
            self._kr().delete_password(self.service, key)
        except Exception:
            pass  # already absent

    def backend_name(self) -> str:
        try:
            return type(self._kr().get_keyring()).__name__
        except Exception:
            return "unavailable"


class MemorySecretStore(SecretStore):
    """In-process store used only by automated tests."""

    def __init__(self):
        super().__init__("memory")
        self.data: dict[str, str] = {}

    def set(self, key, value):
        if not value:
            raise AppError("err_secret_empty")
        self.data[key] = value

    def get(self, key):
        return self.data.get(key)

    def delete(self, key):
        self.data.pop(key, None)

    def backend_name(self):
        return "memory"
