"""project_store 异常类型定义。"""

from __future__ import annotations


class ProjectStoreError(Exception):
    """本地项目存储基础异常。"""


class PathExistsError(ProjectStoreError):
    """目标输出路径已存在，按规范拒绝覆盖。"""


class ProjectNotFoundError(ProjectStoreError):
    """项目文件不存在（且绝不自动创建空库）。"""


class InvalidFormatError(ProjectStoreError):
    """JSON 语法错误、重复键、编码错误或结构/业务校验失败。"""

    def __init__(self, message: str, issues: list[str] | None = None) -> None:
        super().__init__(message)
        self.issues = list(issues) if issues else [message]


class UnsupportedDatabaseError(ProjectStoreError):
    """非 .defense 数据库文件，或数据库格式版本高于当前程序支持版本。"""


class CorruptedDatabaseError(ProjectStoreError):
    """数据库文件已损坏、完整性校验失败或哈希不匹配。"""


class SessionMismatchError(ProjectStoreError):
    """待保存版本的场次（cohort/stage/round）与当前项目不一致。"""


class VersionConflictError(ProjectStoreError):
    """并发写入或基于过期版本号保存导致的乐观锁冲突。"""


class RevisionNotFoundError(ProjectStoreError):
    """指定的历史版本号不存在。"""
