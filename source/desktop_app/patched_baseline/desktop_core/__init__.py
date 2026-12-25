"""经管学院毕业论文答辩管理系统 —— 桌面核心统一业务服务层（无 UI 依赖）。"""

from __future__ import annotations

from .background import (
    BackgroundJobEvent,
    BackgroundSolveController,
    BackgroundSolveHandle,
)
from .errors import ErrorCode, ServiceError
from .models import (
    AuditOutcome,
    ExcelExportOutcome,
    PreviewBinding,
    SolvePreviewOutcome,
    WorkspaceStatus,
)
from .service import EXCEL_VERIFICATION_NOTICE, DefenseWorkspaceService

__all__ = [
    "EXCEL_VERIFICATION_NOTICE",
    "ErrorCode",
    "ServiceError",
    "PreviewBinding",
    "WorkspaceStatus",
    "SolvePreviewOutcome",
    "AuditOutcome",
    "ExcelExportOutcome",
    "DefenseWorkspaceService",
    "BackgroundJobEvent",
    "BackgroundSolveHandle",
    "BackgroundSolveController",
]
