"""Error codes (spec 5.0)."""

from __future__ import annotations

from typing import Any

ERROR_CODES = {
    "NOT_INITIALIZED",
    "INVALID_INPUT",
    "INVALID_STAGE",
    "FIGURE_POLICY_REQUIRED",
    "NOT_FOUND",
    "VERSION_CONFLICT",
    "LINT_REJECTED",
    "JOB_RUNNING",
    "PATH_NOT_ALLOWED",
    "SLOT_UNAVAILABLE",
    "SCHEMA_VERSION_UNSUPPORTED",
    "INTERNAL",
}


class KBError(Exception):
    def __init__(self, code: str, message: str, hint: str | None = None, data: Any = None):
        assert code in ERROR_CODES, code
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.hint = hint
        self.data = data

    def to_error(self) -> dict:
        err = {"code": self.code, "message": self.message}
        if self.hint:
            err["hint"] = self.hint
        return err
