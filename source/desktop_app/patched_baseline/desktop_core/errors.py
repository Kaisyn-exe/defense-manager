"""desktop_core 结构化错误码与异常定义。"""

from __future__ import annotations

from enum import Enum
from typing import Any


class ErrorCode(str, Enum):
    """供未来桌面界面稳定消费的结构化错误码。"""

    NO_ACTIVE_WORKSPACE = "NO_ACTIVE_WORKSPACE"
    UNSAVED_CHANGES = "UNSAVED_CHANGES"
    FILE_EXISTS = "FILE_EXISTS"
    PROJECT_NOT_FOUND = "PROJECT_NOT_FOUND"
    REVISION_NOT_FOUND = "REVISION_NOT_FOUND"
    INVALID_INPUT = "INVALID_INPUT"
    SOLVE_INFEASIBLE = "SOLVE_INFEASIBLE"
    SOLVE_UNKNOWN = "SOLVE_UNKNOWN"
    SOLVE_CANCELLED = "SOLVE_CANCELLED"
    STALE_PREVIEW = "STALE_PREVIEW"
    AUDIT_FAILED = "AUDIT_FAILED"
    EXPORT_NOT_AUDITED = "EXPORT_NOT_AUDITED"
    EXCEL_VERIFY_FAILED = "EXCEL_VERIFY_FAILED"
    VERSION_CONFLICT = "VERSION_CONFLICT"
    SESSION_MISMATCH = "SESSION_MISMATCH"
    CORRUPTED_DATABASE = "CORRUPTED_DATABASE"
    UNSUPPORTED_DATABASE = "UNSUPPORTED_DATABASE"
    HISTORY_ERROR = "HISTORY_ERROR"
    IO_ERROR = "IO_ERROR"


class ServiceError(Exception):
    """带结构化错误码与中文提示的业务服务异常。"""

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details: dict[str, Any] = dict(details) if details else {}

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": False,
            "error_code": self.code.value,
            "message": self.message,
            "details": dict(self.details),
        }
