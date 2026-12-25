"""经管学院毕业论文答辩管理系统 —— 本地项目存储与历史版本管理（.defense SQLite）。"""

from __future__ import annotations

from .errors import (
    CorruptedDatabaseError,
    InvalidFormatError,
    PathExistsError,
    ProjectNotFoundError,
    ProjectStoreError,
    RevisionNotFoundError,
    SessionMismatchError,
    UnsupportedDatabaseError,
    VersionConflictError,
)
from .store import (
    BACKUP_SECURITY_NOTICE,
    backup_project,
    create_project,
    export_revision,
    get_revision_data,
    list_history,
    restore_revision,
    save_revision,
    verify_project,
)

__all__ = [
    "BACKUP_SECURITY_NOTICE",
    "ProjectStoreError",
    "PathExistsError",
    "ProjectNotFoundError",
    "InvalidFormatError",
    "UnsupportedDatabaseError",
    "CorruptedDatabaseError",
    "SessionMismatchError",
    "VersionConflictError",
    "RevisionNotFoundError",
    "create_project",
    "list_history",
    "save_revision",
    "export_revision",
    "get_revision_data",
    "restore_revision",
    "backup_project",
    "verify_project",
]
