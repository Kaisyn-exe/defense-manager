"""desktop_core 状态视图与结果绑定模型（不含整份学生名单明细）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class PreviewBinding:
    """将一次排组预览或独立审查严格绑定到特定的工作区会话与输入快照。"""

    session_token: str
    project_id: str | None
    base_rev: int | None
    input_seq: int
    input_fingerprint: str
    result_fingerprint: str | None = None


@dataclass(frozen=True)
class WorkspaceStatus:
    """供桌面界面展示标题栏、脏状态提示和按钮可用性的只读状态摘要。"""

    is_open: bool
    is_draft: bool
    session_token: str | None
    project_path: str | None
    project_id: str | None
    title: str | None
    cohort: int | None
    stage: str | None
    round_num: int | None
    base_rev: int | None
    loaded_rev: int | None
    input_seq: int
    student_count: int
    group_count: int
    has_result: bool
    result_is_current: bool
    audit_passed: bool
    dirty: bool
    can_export_excel: bool
    can_close_without_prompt: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "is_open": self.is_open,
            "is_draft": self.is_draft,
            "session_token": self.session_token,
            "project_path": self.project_path,
            "project_id": self.project_id,
            "title": self.title,
            "cohort": self.cohort,
            "stage": self.stage,
            "round": self.round_num,
            "base_rev": self.base_rev,
            "loaded_rev": self.loaded_rev,
            "input_seq": self.input_seq,
            "student_count": self.student_count,
            "group_count": self.group_count,
            "has_result": self.has_result,
            "result_is_current": self.result_is_current,
            "audit_passed": self.audit_passed,
            "dirty": self.dirty,
            "can_export_excel": self.can_export_excel,
            "can_close_without_prompt": self.can_close_without_prompt,
        }


@dataclass(frozen=True)
class SolvePreviewOutcome:
    """排组预览结果摘要（仅内存生效，不含整份学生名单）。"""

    applied: bool
    status: str
    binding: PreviewBinding
    elapsed_ms: float
    moved_count: int
    group_counts: dict[str, int] = field(default_factory=dict)
    span: int | None = None
    issues: tuple[str, ...] = ()
    message: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "applied": self.applied,
            "status": self.status,
            "project_id": self.binding.project_id,
            "base_rev": self.binding.base_rev,
            "input_seq": self.binding.input_seq,
            "elapsed_ms": round(self.elapsed_ms, 2),
            "moved_count": self.moved_count,
            "group_counts": dict(self.group_counts),
            "span": self.span,
            "issues": list(self.issues),
            "message": self.message,
        }


@dataclass(frozen=True)
class AuditOutcome:
    """独立审计结果摘要（不含全量学生明细）。"""

    passed: bool
    exit_code: int
    verdict: str
    result_status: str | None
    input_ok: bool
    distribution: list[dict[str, Any]]
    proof: dict[str, Any]
    error_messages: tuple[str, ...]
    warning_messages: tuple[str, ...]
    info_messages: tuple[str, ...]
    unproven_messages: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "exit_code": self.exit_code,
            "verdict": self.verdict,
            "result_status": self.result_status,
            "input_ok": self.input_ok,
            "distribution": list(self.distribution),
            "proof": dict(self.proof),
            "error_messages": list(self.error_messages),
            "warning_messages": list(self.warning_messages),
            "info_messages": list(self.info_messages),
            "unproven_messages": list(self.unproven_messages),
        }


@dataclass(frozen=True)
class ExcelExportOutcome:
    """验证用单表 Excel 导出并回读校验通过后的统计摘要。"""

    output_path: str
    row_count: int
    group_count: int
    sheet_title: str
    verified: bool
    is_verification_only: bool
    notice: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "output_path": self.output_path,
            "row_count": self.row_count,
            "group_count": self.group_count,
            "sheet_title": self.sheet_title,
            "verified": self.verified,
            "is_verification_only": self.is_verification_only,
            "notice": self.notice,
        }
