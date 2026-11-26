"""Translatable application errors with stable codes for automation."""

from __future__ import annotations


class AppError(Exception):
    """An error whose message is looked up in the i18n catalogue."""

    exit_code = 1

    def __init__(self, key: str, **params):
        self.key = key
        self.params = params
        super().__init__(key)

    def message(self, lang: str | None = None) -> str:
        from .i18n import tr
        return tr(self.key, lang=lang, **self.params)

    def __str__(self) -> str:  # English for logs/tracebacks
        return self.message("en")

    def to_dict(self, lang: str | None = None) -> dict:
        return {"code": self.key, "message": self.message(lang),
                "params": {k: str(v) for k, v in self.params.items()}}


class NotFound(AppError):
    exit_code = 4


class PermissionDenied(AppError):
    exit_code = 2


class ApprovalRequired(AppError):
    """Raised when an automation needs a human approval for an operation."""

    exit_code = 3

    def __init__(self, request_id: int, operation: str):
        super().__init__("err_approval_required", request_id=request_id,
                         operation=operation)
        self.request_id = request_id
        self.operation = operation


class ValidationError(AppError):
    exit_code = 5
