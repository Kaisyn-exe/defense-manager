"""独立候选修复实现：修复 desktop_core/service.py 的跨项目与并发会话状态污染问题。

重要声明：
- 本文件为第三轮复核的独立候选修复模块，未覆盖原 desktop_core/service.py。
- 配套 unified diff 补丁位于 desktop_core/patches/desktop_core_service_session_guard.patch，
  待下一轮验收审批后合入正式模块。

修复清单（覆盖 7 类并发状态污染点）：
1. save_new_revision（首次创建草稿与已有项目追加保存）：
   - 释放锁前记录 (session_token, transition_epoch, project_id, base_rev, input_seq,
     snapshot_hash, input_fingerprint, result_fingerprint)。
   - 磁盘写入结束后重新加锁核对会话身份与保存基线：
     * 若期间已切换新草稿、切换另一项目、关闭窗口、重开同路径，绝对不改动当前工作区状态，
       并在返回值中明确标记 persisted=True, applied_to_workspace=False, workspace_session_changed=True，
       区分“旧项目已落盘”与“新会话未接收”，不诱导用户重试保存错项目。
     * 若仍为同一会话且保存途中又发生了新编辑（input_seq/snapshot_hash 变化），仅安全推进项目基线，
       保留 dirty=True，绝不把旧排组/旧审查结果绑定到新编辑。
2. restore_to_new_revision：
   - 恢复落盘后不再无条件调用 open_project(..., force=True) 劫持已切换的新会话；
     仅在仍为发起恢复的同一会话、同一基线且未新编辑时原子切入新版本。
3. open_project：
   - 引入单调递增的 _transition_epoch；磁盘读取返回后若期间工作区已切换/新建/关闭，
     拒绝覆盖当前新会话并抛出 STALE_PREVIEW；若原会话期间变脏且 force=False 亦阻止覆盖。
4. discard_unsaved_changes：
   - 放弃修改重读磁盘返回后同样核对原会话身份，防止覆盖并发切换的新会话。
5. check_current：
   - 审查未通过（not passed）分支同样严格核对绑定凭证后再清理审计状态，
     避免旧项目的迟到审查失败误清当前新项目的已通过审查状态。
"""

from __future__ import annotations

from collections import Counter
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import threading
import time
from typing import Any, Callable
import uuid

from audit.checker import EXIT_PASS, Report, audit as audit_grouping
from audit.model import ERROR, INFO, UNPROVEN, WARN
from audit.xlsx_export import SHEET_TITLE, export_xlsx, verify_xlsx
from engine.models import SolveResult
from engine.solver import solve_from_dict
from project_history import diff as diff_versions, report as report_versions, template as build_template
from project_store import (
    CorruptedDatabaseError,
    InvalidFormatError,
    PathExistsError,
    ProjectNotFoundError,
    ProjectStoreError,
    RevisionNotFoundError,
    SessionMismatchError,
    UnsupportedDatabaseError,
    VersionConflictError,
    backup_project,
    create_project,
    export_revision,
    get_revision_data,
    list_history,
    restore_revision,
    save_revision,
    verify_project,
)

from .errors import ErrorCode, ServiceError
from .models import (
    AuditOutcome,
    ExcelExportOutcome,
    PreviewBinding,
    SolvePreviewOutcome,
    WorkspaceStatus,
)

EXCEL_VERIFICATION_NOTICE = "本 Excel 为核对验证用单表，仅用于检查人数、组别与回避一致性，非学院正式导出模板"


def _fingerprint(obj: Any) -> str:
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _translate_store_error(exc: ProjectStoreError) -> ServiceError:
    if isinstance(exc, PathExistsError):
        return ServiceError(ErrorCode.FILE_EXISTS, str(exc))
    if isinstance(exc, ProjectNotFoundError):
        return ServiceError(ErrorCode.PROJECT_NOT_FOUND, str(exc))
    if isinstance(exc, RevisionNotFoundError):
        return ServiceError(ErrorCode.REVISION_NOT_FOUND, str(exc))
    if isinstance(exc, VersionConflictError):
        return ServiceError(ErrorCode.VERSION_CONFLICT, str(exc))
    if isinstance(exc, SessionMismatchError):
        return ServiceError(ErrorCode.SESSION_MISMATCH, str(exc))
    if isinstance(exc, CorruptedDatabaseError):
        return ServiceError(ErrorCode.CORRUPTED_DATABASE, str(exc))
    if isinstance(exc, UnsupportedDatabaseError):
        return ServiceError(ErrorCode.UNSUPPORTED_DATABASE, str(exc))
    if isinstance(exc, InvalidFormatError):
        return ServiceError(
            ErrorCode.INVALID_INPUT,
            str(exc),
            details={"issues": list(exc.issues)},
        )
    return ServiceError(ErrorCode.IO_ERROR, str(exc))


class DefenseWorkspaceService:
    """答辩管理桌面应用核心业务服务（带完整跨会话并发状态保护的候选修复版）。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._cancel_callbacks: list[Callable[[], None]] = []
        self._transition_epoch: int = 0
        self._reset_state_unlocked()

    def _reset_state_unlocked(self) -> None:
        self._is_open: bool = False
        self._session_token: str | None = None
        self._project_path: Path | None = None
        self._project_id: str | None = None
        self._base_rev: int | None = None
        self._loaded_rev: int | None = None
        self._input_seq: int = 0
        self._meta: dict[str, Any] | None = None
        self._input: dict[str, Any] | None = None
        self._result: dict[str, Any] | None = None
        self._result_binding: PreviewBinding | None = None
        self._audit_binding: PreviewBinding | None = None
        self._audit_report: Report | None = None
        self._saved_snapshot_hash: str | None = None

    def register_cancel_hook(self, callback: Callable[[], None]) -> None:
        """供后台任务适配器注册取消钩子：切换项目、放弃编辑或关闭窗口时自动触发。"""
        with self._lock:
            self._cancel_callbacks.append(callback)

    def _trigger_cancel_hooks(self) -> None:
        with self._lock:
            hooks = list(self._cancel_callbacks)
        for hook in hooks:
            hook()

    def _require_open_unlocked(self) -> None:
        if not self._is_open or self._meta is None or self._input is None:
            raise ServiceError(ErrorCode.NO_ACTIVE_WORKSPACE, "当前未打开任何项目或草稿")

    def _build_snapshot_unlocked(self) -> dict[str, Any]:
        self._require_open_unlocked()
        assert self._meta is not None and self._input is not None
        return {
            "schema": 1,
            "meta": deepcopy(self._meta),
            "input": deepcopy(self._input),
            "result": deepcopy(self._result),
        }

    def _compute_dirty_unlocked(self) -> bool:
        if not self._is_open:
            return False
        if self._project_path is None:
            return True
        cur_hash = _fingerprint(self._build_snapshot_unlocked())
        return cur_hash != self._saved_snapshot_hash

    def _is_result_current_unlocked(self) -> bool:
        if self._result is None or self._result_binding is None or self._input is None:
            return False
        return (
            self._result_binding.session_token == self._session_token
            and self._result_binding.project_id == self._project_id
            and self._result_binding.base_rev == self._base_rev
            and self._result_binding.input_seq == self._input_seq
            and self._result_binding.input_fingerprint == _fingerprint(self._input)
        )

    def _is_audit_current_unlocked(self) -> bool:
        if (
            self._audit_report is None
            or self._audit_binding is None
            or self._audit_report.exit_code != EXIT_PASS
            or self._result is None
            or self._input is None
        ):
            return False
        return (
            self._is_result_current_unlocked()
            and self._audit_binding.session_token == self._session_token
            and self._audit_binding.project_id == self._project_id
            and self._audit_binding.base_rev == self._base_rev
            and self._audit_binding.input_seq == self._input_seq
            and self._audit_binding.input_fingerprint == _fingerprint(self._input)
            and self._audit_binding.result_fingerprint == _fingerprint(self._result)
        )

    def _invalidate_derived_state_unlocked(self) -> None:
        """任何输入变更都立即递增输入序号，并清除旧排组结果与旧审查结论。"""
        self._input_seq += 1
        self._result = None
        self._result_binding = None
        self._audit_binding = None
        self._audit_report = None

    def _load_snapshot_into_workspace_unlocked(
        self,
        *,
        path: Path,
        project_id: str,
        latest_rev: int,
        target_rev: int,
        snapshot: dict[str, Any],
    ) -> None:
        """在持锁状态下原子切入已加载的磁盘项目快照，并递增会话代数。"""
        self._transition_epoch += 1
        self._reset_state_unlocked()
        self._is_open = True
        self._session_token = uuid.uuid4().hex
        self._project_path = path.resolve()
        self._project_id = project_id
        self._base_rev = latest_rev
        self._loaded_rev = int(target_rev)
        self._input_seq = 1
        self._meta = deepcopy(snapshot["meta"])
        self._input = deepcopy(snapshot["input"])
        self._result = deepcopy(snapshot["result"])
        if self._result is not None:
            self._result_binding = PreviewBinding(
                session_token=self._session_token,
                project_id=self._project_id,
                base_rev=self._base_rev,
                input_seq=self._input_seq,
                input_fingerprint=_fingerprint(self._input),
                result_fingerprint=_fingerprint(self._result),
            )
        self._saved_snapshot_hash = _fingerprint(self._build_snapshot_unlocked())

    def get_status(self) -> WorkspaceStatus:
        """获取当前工作区只读状态摘要（供界面渲染状态栏与退出确认提示，不含名单）。"""
        with self._lock:
            if not self._is_open or self._meta is None or self._input is None:
                return WorkspaceStatus(
                    is_open=False,
                    is_draft=False,
                    session_token=None,
                    project_path=None,
                    project_id=None,
                    title=None,
                    cohort=None,
                    stage=None,
                    round_num=None,
                    base_rev=None,
                    loaded_rev=None,
                    input_seq=0,
                    student_count=0,
                    group_count=0,
                    has_result=False,
                    result_is_current=False,
                    audit_passed=False,
                    dirty=False,
                    can_export_excel=False,
                    can_close_without_prompt=True,
                )

            dirty = self._compute_dirty_unlocked()
            res_cur = self._is_result_current_unlocked()
            aud_cur = self._is_audit_current_unlocked()
            return WorkspaceStatus(
                is_open=True,
                is_draft=self._project_path is None,
                session_token=self._session_token,
                project_path=str(self._project_path) if self._project_path else None,
                project_id=self._project_id,
                title=str(self._meta.get("title", "")),
                cohort=self._meta.get("cohort"),
                stage=self._meta.get("stage"),
                round_num=self._meta.get("round"),
                base_rev=self._base_rev,
                loaded_rev=self._loaded_rev,
                input_seq=self._input_seq,
                student_count=len(self._input.get("students", [])),
                group_count=len(self._input.get("groups", [])),
                has_result=self._result is not None,
                result_is_current=res_cur,
                audit_passed=aud_cur,
                dirty=dirty,
                can_export_excel=aud_cur,
                can_close_without_prompt=not dirty,
            )

    def get_snapshot_copy(self) -> dict[str, Any]:
        """返回当前内存中完整单版本字典的深拷贝（供界面绑定展示或内部调用）。"""
        with self._lock:
            return self._build_snapshot_unlocked()

    # ------------------------------------------------------------------
    # 1. 创建草稿 / 打开已有项目 / 放弃修改 / 关闭工作区
    # ------------------------------------------------------------------

    def create_draft(
        self,
        *,
        title: str,
        cohort: int,
        stage: str,
        round_num: int,
        groups: list[dict[str, Any]],
        students: list[dict[str, Any]] | None = None,
        previous: dict[str, str] | None = None,
        force: bool = False,
    ) -> WorkspaceStatus:
        """在内存中创建尚未落盘的新项目草稿（result 初始为 None，不自动创建磁盘文件）。"""
        if not isinstance(title, str) or not title.strip():
            raise ServiceError(ErrorCode.INVALID_INPUT, "项目标题 title 不能为空")
        if type(cohort) is not int or not (1000 <= cohort <= 9999):
            raise ServiceError(ErrorCode.INVALID_INPUT, "毕业年份 cohort 必须为四位整数")
        if stage not in ("proposal", "defense"):
            raise ServiceError(ErrorCode.INVALID_INPUT, "阶段 stage 仅允许 proposal 或 defense")
        if type(round_num) is not int or round_num < 1:
            raise ServiceError(ErrorCode.INVALID_INPUT, "轮次 round_num 必须为正整数")
        if not isinstance(groups, list) or len(groups) == 0:
            raise ServiceError(ErrorCode.INVALID_INPUT, "答辩组列表 groups 不能为空")

        with self._lock:
            if self._is_open and self._compute_dirty_unlocked() and not force:
                raise ServiceError(
                    ErrorCode.UNSAVED_CHANGES,
                    "当前工作区存在未保存修改，请先保存或显式放弃后再创建新草稿",
                )
            self._trigger_cancel_hooks()
            self._transition_epoch += 1
            self._reset_state_unlocked()
            self._is_open = True
            self._session_token = uuid.uuid4().hex
            self._project_id = f"draft-{uuid.uuid4().hex}"
            self._input_seq = 1
            self._meta = {
                "title": title,
                "cohort": cohort,
                "stage": stage,
                "round": round_num,
            }
            input_obj: dict[str, Any] = {
                "groups": deepcopy(groups),
                "students": deepcopy(students) if students is not None else [],
            }
            if previous is not None:
                input_obj["previous"] = deepcopy(previous)
            self._input = input_obj
            self._result = None
            return self.get_status()

    def open_project(
        self,
        project_path: str | Path,
        *,
        rev: int | None = None,
        force: bool = False,
    ) -> WorkspaceStatus:
        """打开已有 .defense 项目；并发读取期间若工作区已切换或关闭，绝不覆盖新会话。"""
        with self._lock:
            if self._is_open and self._compute_dirty_unlocked() and not force:
                raise ServiceError(
                    ErrorCode.UNSAVED_CHANGES,
                    "当前工作区存在未保存修改，请先保存或显式放弃后再打开其他项目",
                )
            start_epoch = self._transition_epoch
            start_session = self._session_token

        path = Path(project_path)
        try:
            ver_info = verify_project(path)
            history = list_history(path)
            latest_rev = int(history[-1]["rev"])
            target_rev = latest_rev if rev is None else rev
            snapshot = get_revision_data(path, target_rev)
        except ProjectStoreError as exc:
            raise _translate_store_error(exc) from exc

        with self._lock:
            # 若磁盘读取期间工作区发生了新切换/新建草稿/关闭，拒绝用迟到的打开结果劫持新会话
            if self._transition_epoch != start_epoch or self._session_token != start_session:
                raise ServiceError(
                    ErrorCode.STALE_PREVIEW,
                    "打开项目期间工作区已切换或关闭，已放弃覆盖当前会话",
                )
            if self._is_open and self._compute_dirty_unlocked() and not force:
                raise ServiceError(
                    ErrorCode.UNSAVED_CHANGES,
                    "打开项目期间当前工作区产生了新的未保存修改，已中止切换",
                )
            self._trigger_cancel_hooks()
            self._load_snapshot_into_workspace_unlocked(
                path=path,
                project_id=str(ver_info["project_id"]),
                latest_rev=latest_rev,
                target_rev=int(target_rev),
                snapshot=snapshot,
            )
            return self.get_status()

    def discard_unsaved_changes(self) -> WorkspaceStatus:
        """放弃当前所有未保存修改：已有项目回退到磁盘加载版本，未落盘草稿则清空关闭。"""
        with self._lock:
            self._require_open_unlocked()
            if self._project_path is None or self._loaded_rev is None:
                self._trigger_cancel_hooks()
                self._transition_epoch += 1
                self._reset_state_unlocked()
                return self.get_status()
            path = self._project_path
            loaded_rev = self._loaded_rev
            op_session = self._session_token
            op_epoch = self._transition_epoch

        try:
            ver_info = verify_project(path)
            history = list_history(path)
            latest_rev = int(history[-1]["rev"])
            snapshot = get_revision_data(path, loaded_rev)
        except ProjectStoreError as exc:
            raise _translate_store_error(exc) from exc

        with self._lock:
            if (
                not self._is_open
                or self._session_token != op_session
                or self._transition_epoch != op_epoch
            ):
                raise ServiceError(
                    ErrorCode.STALE_PREVIEW,
                    "放弃修改期间工作区已切换或关闭，已中止回退操作",
                )
            self._trigger_cancel_hooks()
            self._load_snapshot_into_workspace_unlocked(
                path=path,
                project_id=str(ver_info["project_id"]),
                latest_rev=latest_rev,
                target_rev=loaded_rev,
                snapshot=snapshot,
            )
            return self.get_status()

    def close_workspace(self, *, force: bool = False) -> WorkspaceStatus:
        """关闭当前工作区。存在未保存修改且 force=False 时报错提醒界面拦截。"""
        with self._lock:
            if not self._is_open:
                return self.get_status()
            if self._compute_dirty_unlocked() and not force:
                raise ServiceError(
                    ErrorCode.UNSAVED_CHANGES,
                    "当前工作区存在未保存的修改，请先保存或确认放弃后再关闭",
                )
            self._trigger_cancel_hooks()
            self._transition_epoch += 1
            self._reset_state_unlocked()
            return self.get_status()

    # ------------------------------------------------------------------
    # 2. 内存编辑操作（任何输入变动都会立刻使旧排组和旧审查失效）
    # ------------------------------------------------------------------

    def update_title(self, new_title: str) -> WorkspaceStatus:
        """修改同场次标题（不影响输入数据，仅标记未保存状态）。"""
        if not isinstance(new_title, str) or not new_title.strip():
            raise ServiceError(ErrorCode.INVALID_INPUT, "项目标题不能为空")
        with self._lock:
            self._require_open_unlocked()
            assert self._meta is not None
            self._meta["title"] = new_title
            return self.get_status()

    def update_group(
        self,
        group_id: str,
        *,
        room: str | None = None,
        teachers: list[str] | None = None,
        capacity: int | None = None,
    ) -> WorkspaceStatus:
        """编辑指定答辩组的教室、评委或容量；自动递增 input_seq 并使旧排组结果失效。"""
        with self._lock:
            self._require_open_unlocked()
            assert self._input is not None
            target = next((g for g in self._input["groups"] if g.get("id") == group_id), None)
            if target is None:
                raise ServiceError(ErrorCode.INVALID_INPUT, f"未找到待修改的答辩组：{group_id}")
            if room is not None:
                target["room"] = room
            if teachers is not None:
                target["teachers"] = list(teachers)
            if capacity is not None:
                target["capacity"] = capacity
            self._invalidate_derived_state_unlocked()
            return self.get_status()

    def swap_group_teachers(
        self,
        group_a_id: str,
        teacher_a: str,
        group_b_id: str,
        teacher_b: str,
    ) -> WorkspaceStatus:
        """在两个答辩组之间互换两位评委（保持评委跨组唯一），自动使旧排组失效。"""
        with self._lock:
            self._require_open_unlocked()
            assert self._input is not None
            ga = next((g for g in self._input["groups"] if g.get("id") == group_a_id), None)
            gb = next((g for g in self._input["groups"] if g.get("id") == group_b_id), None)
            if ga is None or gb is None:
                raise ServiceError(
                    ErrorCode.INVALID_INPUT,
                    f"评委互换失败：未找到组 {group_a_id} 或 {group_b_id}",
                )
            if teacher_a not in ga["teachers"]:
                raise ServiceError(
                    ErrorCode.INVALID_INPUT,
                    f"评委 {teacher_a} 不在组 {group_a_id} 中",
                )
            if teacher_b not in gb["teachers"]:
                raise ServiceError(
                    ErrorCode.INVALID_INPUT,
                    f"评委 {teacher_b} 不在组 {group_b_id} 中",
                )
            idx_a = ga["teachers"].index(teacher_a)
            idx_b = gb["teachers"].index(teacher_b)
            ga["teachers"][idx_a] = teacher_b
            gb["teachers"][idx_b] = teacher_a
            self._invalidate_derived_state_unlocked()
            return self.get_status()

    def update_student(
        self,
        student_id: str,
        *,
        name: str | None = None,
        advisor: str | None = None,
        locked: str | None = ...,  # type: ignore[assignment]
    ) -> WorkspaceStatus:
        """编辑指定学生的姓名、指导教师或锁定组（locked=None 表示取消锁定）；自动使旧结果失效。"""
        with self._lock:
            self._require_open_unlocked()
            assert self._input is not None
            target = next((s for s in self._input["students"] if s.get("id") == student_id), None)
            if target is None:
                raise ServiceError(ErrorCode.INVALID_INPUT, f"未找到待修改的学生：{student_id}")
            if name is not None:
                target["name"] = name
            if advisor is not None:
                target["advisor"] = advisor
            if locked is not ...:
                if locked is None:
                    target.pop("locked", None)
                else:
                    target["locked"] = locked
            self._invalidate_derived_state_unlocked()
            return self.get_status()

    def add_student(self, student: dict[str, Any]) -> WorkspaceStatus:
        """向当前名单新增一名学生；自动递增 input_seq 并使旧排组结果失效。"""
        with self._lock:
            self._require_open_unlocked()
            assert self._input is not None
            self._input["students"].append(deepcopy(student))
            self._invalidate_derived_state_unlocked()
            return self.get_status()

    def remove_student(self, student_id: str) -> WorkspaceStatus:
        """移除指定学号学生（同时同步移除 previous 中的该学号引用）；自动使旧结果失效。"""
        with self._lock:
            self._require_open_unlocked()
            assert self._input is not None
            before_len = len(self._input["students"])
            self._input["students"] = [
                s for s in self._input["students"] if s.get("id") != student_id
            ]
            if len(self._input["students"]) == before_len:
                raise ServiceError(ErrorCode.INVALID_INPUT, f"未找到待移除的学生：{student_id}")
            if "previous" in self._input and isinstance(self._input["previous"], dict):
                self._input["previous"].pop(student_id, None)
            self._invalidate_derived_state_unlocked()
            return self.get_status()

    def set_previous_from_current_result(self) -> WorkspaceStatus:
        """将当前有效排组结果设为 input.previous，便于随后调换评委后做最少变动局部修复。"""
        with self._lock:
            self._require_open_unlocked()
            assert self._input is not None
            if self._result is None or not self._is_result_current_unlocked():
                raise ServiceError(
                    ErrorCode.INVALID_INPUT,
                    "当前没有与最新名单匹配的有效排组结果，无法设为旧安排 previous",
                )
            self._input["previous"] = deepcopy(self._result["assignments"])
            self._invalidate_derived_state_unlocked()
            return self.get_status()

    def set_previous(self, previous: dict[str, str] | None) -> WorkspaceStatus:
        """显式设置或清空 input.previous，自动使旧排组结果失效。"""
        with self._lock:
            self._require_open_unlocked()
            assert self._input is not None
            if previous is None:
                self._input.pop("previous", None)
            else:
                self._input["previous"] = deepcopy(previous)
            self._invalidate_derived_state_unlocked()
            return self.get_status()

    # ------------------------------------------------------------------
    # 3. 排组预览（只改变内存，支持同步调用和后台回调绑定校验）
    # ------------------------------------------------------------------

    def prepare_solve_request(self) -> tuple[PreviewBinding, dict[str, Any]]:
        """冻结当前会话绑定凭证和输入深拷贝，供同步或后台排组任务使用。"""
        with self._lock:
            self._require_open_unlocked()
            assert self._session_token is not None and self._input is not None
            input_copy = deepcopy(self._input)
            binding = PreviewBinding(
                session_token=self._session_token,
                project_id=self._project_id,
                base_rev=self._base_rev,
                input_seq=self._input_seq,
                input_fingerprint=_fingerprint(input_copy),
            )
            return binding, input_copy

    def apply_solve_preview(
        self,
        binding: PreviewBinding,
        solve_result: SolveResult | dict[str, Any],
        *,
        elapsed_ms: float = 0.0,
    ) -> SolvePreviewOutcome:
        """尝试将一次排组结果应用到当前内存预览；会话/输入已变则彻底忽略。"""
        res_dict = (
            solve_result.to_dict() if isinstance(solve_result, SolveResult) else deepcopy(solve_result)
        )
        status_str = str(res_dict.get("status", "unknown"))

        with self._lock:
            if (
                not self._is_open
                or self._input is None
                or binding.session_token != self._session_token
                or binding.project_id != self._project_id
                or binding.base_rev != self._base_rev
                or binding.input_seq != self._input_seq
                or binding.input_fingerprint != _fingerprint(self._input)
            ):
                return SolvePreviewOutcome(
                    applied=False,
                    status="stale",
                    binding=binding,
                    elapsed_ms=elapsed_ms,
                    moved_count=0,
                    message="排组结果已过期（期间已编辑名单/评委、切换项目或关闭窗口），已自动忽略",
                )

            if status_str != "ok":
                issues = tuple(str(x) for x in res_dict.get("issues", []))
                if status_str == "invalid":
                    raise ServiceError(
                        ErrorCode.INVALID_INPUT,
                        "排组前输入校验失败：" + ("；".join(issues) or "数据格式错误"),
                        details={"issues": list(issues)},
                    )
                if status_str == "infeasible":
                    raise ServiceError(
                        ErrorCode.SOLVE_INFEASIBLE,
                        "排组无解：" + ("；".join(issues) or "无法同时满足回避、锁定与容量上限"),
                        details={"issues": list(issues)},
                    )
                raise ServiceError(
                    ErrorCode.SOLVE_UNKNOWN,
                    "排组未能完成判定（超时或中断）：" + ("；".join(issues) or "请重试"),
                    details={"issues": list(issues)},
                )

            self._result = res_dict
            self._result_binding = PreviewBinding(
                session_token=binding.session_token,
                project_id=binding.project_id,
                base_rev=binding.base_rev,
                input_seq=binding.input_seq,
                input_fingerprint=binding.input_fingerprint,
                result_fingerprint=_fingerprint(res_dict),
            )
            self._audit_binding = None
            self._audit_report = None

            counts_counter = Counter(res_dict["assignments"].values())
            group_counts = {
                g["id"]: int(counts_counter.get(g["id"], 0)) for g in self._input["groups"]
            }
            vals = list(group_counts.values())
            span = (max(vals) - min(vals)) if vals else 0

            return SolvePreviewOutcome(
                applied=True,
                status="ok",
                binding=self._result_binding,
                elapsed_ms=elapsed_ms,
                moved_count=len(res_dict.get("moved", [])),
                group_counts=group_counts,
                span=span,
                issues=(),
                message="排组预览已更新到内存（尚未保存到磁盘，请执行独立审查并明确保存）",
            )

    def preview_solve(self, *, timeout_seconds: float | None = 30.0) -> SolvePreviewOutcome:
        """同步调用 engine.solve_from_dict 生成排组预览（只改变内存，不落盘）。"""
        binding, input_copy = self.prepare_solve_request()
        t0 = time.perf_counter()
        solve_result = solve_from_dict(input_copy, timeout_seconds=timeout_seconds)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return self.apply_solve_preview(binding, solve_result, elapsed_ms=elapsed_ms)

    # ------------------------------------------------------------------
    # 4. 独立审查（audit.checker.audit）
    # ------------------------------------------------------------------

    def check_current(
        self,
        *,
        require_optimal: bool = False,
        flow_time_limit: float = 60.0,
    ) -> AuditOutcome:
        """对当前内存版本执行独立审查；无论通过与否，仅允许更新同一匹配会话的审计状态。"""
        with self._lock:
            self._require_open_unlocked()
            assert self._input is not None and self._session_token is not None
            if self._result is None or not self._is_result_current_unlocked():
                raise ServiceError(
                    ErrorCode.AUDIT_FAILED,
                    "当前没有与最新输入匹配的排组结果，无法通过排组独立审查",
                )
            input_copy = deepcopy(self._input)
            result_copy = deepcopy(self._result)
            binding = PreviewBinding(
                session_token=self._session_token,
                project_id=self._project_id,
                base_rev=self._base_rev,
                input_seq=self._input_seq,
                input_fingerprint=_fingerprint(input_copy),
                result_fingerprint=_fingerprint(result_copy),
            )

        rep = audit_grouping(
            input_copy,
            result_copy,
            require_optimal=require_optimal,
            flow_time_limit=flow_time_limit,
        )
        passed = rep.exit_code == EXIT_PASS

        with self._lock:
            same_state = (
                self._is_open
                and self._input is not None
                and self._result is not None
                and binding.session_token == self._session_token
                and binding.project_id == self._project_id
                and binding.base_rev == self._base_rev
                and binding.input_seq == self._input_seq
                and binding.input_fingerprint == _fingerprint(self._input)
                and binding.result_fingerprint == _fingerprint(self._result)
            )
            if same_state:
                if passed:
                    self._audit_binding = binding
                    self._audit_report = rep
                else:
                    self._audit_binding = None
                    self._audit_report = None

        outcome = AuditOutcome(
            passed=passed,
            exit_code=int(rep.exit_code),
            verdict=rep.as_dict()["verdict"],
            result_status=rep.status,
            input_ok=bool(rep.input_ok),
            distribution=list(rep.distribution),
            proof=dict(rep.proof),
            error_messages=tuple(f.message for f in rep.by_level(ERROR)),
            warning_messages=tuple(f.message for f in rep.by_level(WARN)),
            info_messages=tuple(f.message for f in rep.by_level(INFO)),
            unproven_messages=tuple(f.message for f in rep.by_level(UNPROVEN)),
        )
        if not passed:
            raise ServiceError(
                ErrorCode.AUDIT_FAILED,
                f"独立审查未通过（{outcome.verdict}）："
                + ("；".join(outcome.error_messages[:5]) or "请检查排组结果"),
                details=outcome.to_dict(),
            )
        return outcome

    # ------------------------------------------------------------------
    # 5. 明确保存新版本（带完整跨会话与保存基线核对，绝不污染新会话）
    # ------------------------------------------------------------------

    def save_new_revision(
        self,
        *,
        note: str = "",
        target_path: str | Path | None = None,
        require_audited_if_has_result: bool = True,
    ) -> dict[str, Any]:
        """明确将当前内存版本保存到 .defense 项目文件。

        并发与跨会话保护：
        - 释放锁写盘前捕获发起会话身份 (session_token, transition_epoch, project_id, base_rev,
          input_seq, snapshot_hash, input_fingerprint, result_fingerprint)。
        - 写盘成功后重新进入锁核对：
          * 若工作区已切换项目/新建草稿/关闭/重开同路径，或保存基线已变化：
            绝对不修改当前会话状态，明确返回 persisted=True, applied_to_workspace=False,
            workspace_session_changed=True，区分“旧项目已落盘”与“新会话未接收”。
          * 若仍为同一会话且保存期间发生了新编辑：仅更新磁盘基线，保留 dirty=True，
            绝不把旧排组或旧审查结果错误绑定到新编辑。
        """
        with self._lock:
            self._require_open_unlocked()
            assert self._session_token is not None and self._input is not None
            snapshot = self._build_snapshot_unlocked()
            if snapshot["result"] is not None:
                if not self._is_result_current_unlocked():
                    raise ServiceError(
                        ErrorCode.STALE_PREVIEW,
                        "当前排组结果已过期，请重新排组并审查后再保存",
                    )
                if require_audited_if_has_result and not self._is_audit_current_unlocked():
                    raise ServiceError(
                        ErrorCode.EXPORT_NOT_AUDITED,
                        "带排组结果的版本须先通过独立审查（check_current）后再保存",
                    )

            op_session_token = self._session_token
            op_epoch = self._transition_epoch
            op_project_id = self._project_id
            op_base_rev = self._base_rev
            op_input_seq = self._input_seq
            op_snapshot_hash = _fingerprint(snapshot)
            op_input_fp = _fingerprint(self._input)
            op_result_fp = _fingerprint(snapshot["result"]) if snapshot["result"] is not None else None

            is_new_project = self._project_path is None
            project_path = (
                Path(target_path) if is_new_project and target_path is not None else self._project_path
            )

        if is_new_project:
            if project_path is None:
                raise ServiceError(
                    ErrorCode.INVALID_INPUT,
                    "首次保存新草稿必须提供目标 .defense 文件路径 target_path",
                )
            try:
                summary = create_project(
                    project_path,
                    snapshot,
                    note=note if note else "初始版本",
                )
            except ProjectStoreError as exc:
                raise _translate_store_error(exc) from exc
        else:
            assert project_path is not None and op_base_rev is not None
            try:
                summary = save_revision(
                    project_path,
                    snapshot,
                    base_rev=op_base_rev,
                    note=note,
                )
            except ProjectStoreError as exc:
                raise _translate_store_error(exc) from exc

        resolved_saved_path = project_path.resolve()
        saved_project_id = str(summary["project_id"])
        saved_rev = int(summary["rev"])

        with self._lock:
            # 严格校验当前工作区仍是发起本次保存的同一会话与同一保存基线
            same_session = (
                self._is_open
                and self._session_token == op_session_token
                and self._transition_epoch == op_epoch
                and self._project_id == op_project_id
                and self._base_rev == op_base_rev
                and (
                    (is_new_project and self._project_path is None)
                    or (not is_new_project and self._project_path == resolved_saved_path)
                )
            )

            if not same_session:
                return {
                    **summary,
                    "persisted": True,
                    "applied_to_workspace": False,
                    "workspace_session_changed": True,
                    "stale_workspace_edited": False,
                    "saved_path": str(resolved_saved_path),
                    "notice": (
                        f"原项目已成功落盘到 {resolved_saved_path.name}（第 {saved_rev} 版），"
                        "但当前工作区已切换或关闭，未修改当前会话状态"
                    ),
                }

            # 仍是同一会话：推进项目文件绑定与基线版本
            self._project_path = resolved_saved_path
            self._project_id = saved_project_id
            self._base_rev = saved_rev
            self._loaded_rev = saved_rev
            self._saved_snapshot_hash = op_snapshot_hash

            # 核对保存途中同一会话内是否又进行了新编辑
            edited_during_save = (
                self._input_seq != op_input_seq
                or _fingerprint(self._build_snapshot_unlocked()) != op_snapshot_hash
            )

            # 仅当输入与结果完全未变时，才把旧排组/旧审查凭证同步升级到新 project_id 与 new_rev；
            # 若保存途中已有新编辑，绝不将旧结果绑定到新编辑！
            if not edited_during_save and op_result_fp is not None:
                if (
                    self._result_binding is not None
                    and self._result_binding.session_token == op_session_token
                    and self._result_binding.input_seq == op_input_seq
                    and self._result_binding.input_fingerprint == op_input_fp
                    and self._result_binding.result_fingerprint == op_result_fp
                ):
                    self._result_binding = PreviewBinding(
                        session_token=op_session_token,
                        project_id=saved_project_id,
                        base_rev=saved_rev,
                        input_seq=op_input_seq,
                        input_fingerprint=op_input_fp,
                        result_fingerprint=op_result_fp,
                    )
                if (
                    self._audit_binding is not None
                    and self._audit_binding.session_token == op_session_token
                    and self._audit_binding.input_seq == op_input_seq
                    and self._audit_binding.input_fingerprint == op_input_fp
                    and self._audit_binding.result_fingerprint == op_result_fp
                ):
                    self._audit_binding = PreviewBinding(
                        session_token=op_session_token,
                        project_id=saved_project_id,
                        base_rev=saved_rev,
                        input_seq=op_input_seq,
                        input_fingerprint=op_input_fp,
                        result_fingerprint=op_result_fp,
                    )

            return {
                **summary,
                "persisted": True,
                "applied_to_workspace": True,
                "workspace_session_changed": False,
                "stale_workspace_edited": edited_during_save,
                "saved_path": str(resolved_saved_path),
                "notice": (
                    "旧快照已成功落盘，但保存期间产生的新编辑尚未保存（工作区仍保持未保存状态）"
                    if edited_during_save
                    else "项目已成功保存为新版本"
                ),
            }

    # ------------------------------------------------------------------
    # 6. 历史查看、版本对比、恢复、备份、跨届空模板
    # ------------------------------------------------------------------

    def get_history(self) -> list[dict[str, Any]]:
        """返回当前已落盘项目的历史版本摘要列表（不含学生明细）。"""
        with self._lock:
            self._require_open_unlocked()
            if self._project_path is None:
                return []
            path = self._project_path
        try:
            return list_history(path)
        except ProjectStoreError as exc:
            raise _translate_store_error(exc) from exc

    def export_version_json(self, rev: int, output_path: str | Path) -> dict[str, Any]:
        """将当前项目的指定历史版本精确导出为共同 JSON 文件（拒绝覆盖已有文件）。"""
        with self._lock:
            self._require_open_unlocked()
            if self._project_path is None:
                raise ServiceError(ErrorCode.PROJECT_NOT_FOUND, "新草稿尚未保存，没有可导出的历史版本")
            path = self._project_path
        try:
            return export_revision(path, rev, output_path)
        except ProjectStoreError as exc:
            raise _translate_store_error(exc) from exc

    def compare_revisions(self, old_rev: int, new_rev: int) -> dict[str, Any]:
        """比较当前项目的两个历史版本，直接复用 project_store + project_history.diff/report。"""
        with self._lock:
            self._require_open_unlocked()
            if self._project_path is None:
                raise ServiceError(ErrorCode.PROJECT_NOT_FOUND, "新草稿尚未保存，无法比较历史版本")
            path = self._project_path

        try:
            old_snap = get_revision_data(path, old_rev)
            new_snap = get_revision_data(path, new_rev)
        except ProjectStoreError as exc:
            raise _translate_store_error(exc) from exc

        try:
            detail = diff_versions(old_snap, new_snap)
            text_report = report_versions(old_snap, new_snap)
        except ValueError as exc:
            raise ServiceError(ErrorCode.HISTORY_ERROR, f"历史版本比较失败：{exc}") from exc

        counts_only = {
            "old_rev": old_rev,
            "new_rev": new_rev,
            "assignments_comparable": detail["assignments_comparable"],
            "counts": {
                k: v["count"]
                for k, v in detail.items()
                if isinstance(v, dict) and "count" in v
            },
        }
        return {
            "summary": counts_only,
            "report_text": text_report,
            "detail": detail,
        }

    def restore_to_new_revision(
        self,
        source_rev: int,
        *,
        note: str | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        """将历史第 source_rev 版追加恢复为 M+1 版；仅当仍是发起恢复的同一会话时才更新工作区。"""
        with self._lock:
            self._require_open_unlocked()
            if self._project_path is None or self._base_rev is None:
                raise ServiceError(ErrorCode.PROJECT_NOT_FOUND, "新草稿尚未保存，没有可恢复的历史版本")
            if self._compute_dirty_unlocked() and not force:
                raise ServiceError(
                    ErrorCode.UNSAVED_CHANGES,
                    "当前工作区存在未保存修改，请先保存或放弃后再恢复历史版本",
                )
            path = self._project_path
            op_session_token = self._session_token
            op_epoch = self._transition_epoch
            op_project_id = self._project_id
            op_base_rev = self._base_rev
            op_input_seq = self._input_seq

        try:
            summary = restore_revision(path, source_rev, base_rev=op_base_rev, note=note)
            new_rev = int(summary["rev"])
            new_snapshot = get_revision_data(path, new_rev)
        except ProjectStoreError as exc:
            raise _translate_store_error(exc) from exc

        with self._lock:
            same_session = (
                self._is_open
                and self._session_token == op_session_token
                and self._transition_epoch == op_epoch
                and self._project_id == op_project_id
                and self._base_rev == op_base_rev
                and self._project_path == path
                and self._input_seq == op_input_seq
            )
            if not same_session:
                return {
                    **summary,
                    "persisted": True,
                    "applied_to_workspace": False,
                    "workspace_session_changed": True,
                    "notice": (
                        f"原项目已恢复生成第 {new_rev} 版，但当前工作区已切换、编辑或关闭，"
                        "未覆盖当前会话状态"
                    ),
                }

            self._trigger_cancel_hooks()
            self._load_snapshot_into_workspace_unlocked(
                path=path,
                project_id=str(summary["project_id"]),
                latest_rev=new_rev,
                target_rev=new_rev,
                snapshot=new_snapshot,
            )
            return {
                **summary,
                "persisted": True,
                "applied_to_workspace": True,
                "workspace_session_changed": False,
                "notice": f"已恢复第 {source_rev} 版并保存为第 {new_rev} 版",
            }

    def backup_current_project(self, output_path: str | Path) -> dict[str, Any]:
        """将当前已落盘项目一致性备份为独立的 .defense 副本（拒绝覆盖已有文件）。"""
        with self._lock:
            self._require_open_unlocked()
            if self._project_path is None:
                raise ServiceError(ErrorCode.PROJECT_NOT_FOUND, "新草稿尚未保存，无法备份")
            path = self._project_path
        try:
            return backup_project(path, output_path)
        except ProjectStoreError as exc:
            raise _translate_store_error(exc) from exc

    def create_next_cohort_template_project(
        self,
        output_path: str | Path,
        *,
        title: str,
        cohort: int,
        stage: str,
        round_num: int,
        source_rev: int | None = None,
        note: str = "跨届空模板",
    ) -> dict[str, Any]:
        """基于指定历史版本生成 0 人跨届空模板，并创建拥有独立新 ID 的下一届 .defense 项目。"""
        with self._lock:
            self._require_open_unlocked()
            if self._project_path is None or self._loaded_rev is None:
                raise ServiceError(
                    ErrorCode.PROJECT_NOT_FOUND,
                    "当前草稿尚未保存为项目文件，请先保存后再生成跨届模板",
                )
            path = self._project_path
            rev_to_use = self._loaded_rev if source_rev is None else source_rev

        try:
            src_snap = get_revision_data(path, rev_to_use)
        except ProjectStoreError as exc:
            raise _translate_store_error(exc) from exc

        try:
            tpl_dict = build_template(
                src_snap,
                title=title,
                cohort=cohort,
                stage=stage,
                round=round_num,
            )
        except ValueError as exc:
            raise ServiceError(ErrorCode.HISTORY_ERROR, f"生成跨届模板失败：{exc}") from exc

        try:
            created = create_project(output_path, tpl_dict, note=note)
        except ProjectStoreError as exc:
            raise _translate_store_error(exc) from exc

        return {
            **created,
            "source_rev": rev_to_use,
            "output_path": str(Path(output_path)),
            "notice": "已生成仅保留组别与评委架构的 0 人跨届空模板，下一届须重新核对评委与教室信息",
        }

    # ------------------------------------------------------------------
    # 7. 验证用单表 Excel 导出与强制回读校验
    # ------------------------------------------------------------------

    def export_verification_excel(
        self,
        output_path: str | Path,
        *,
        _verify_fn: Callable[[str, Any, dict[str, str]], list[str]] | None = None,
    ) -> ExcelExportOutcome:
        """导出验证用单表 xlsx 并立即回读核对全部行（仅允许导出当前审查通过版本）。"""
        out_path = Path(output_path)
        if out_path.exists():
            raise ServiceError(
                ErrorCode.FILE_EXISTS,
                f"Excel 输出文件已存在，拒绝覆盖：{out_path}",
            )

        with self._lock:
            self._require_open_unlocked()
            if not self._is_audit_current_unlocked():
                raise ServiceError(
                    ErrorCode.EXPORT_NOT_AUDITED,
                    "当前版本尚未通过独立审查（或审查后已修改名单/评委），禁止导出验证用 Excel",
                )
            assert self._audit_report is not None and self._audit_report.instance is not None
            assert self._result is not None and self._input is not None
            inst = self._audit_report.instance
            assignments = deepcopy(self._result["assignments"])
            group_count = len(self._input["groups"])

        if out_path.parent and not out_path.parent.exists():
            out_path.parent.mkdir(parents=True, exist_ok=True)

        try:
            row_count = export_xlsx(str(out_path), inst, assignments)
        except FileExistsError as exc:
            raise ServiceError(ErrorCode.FILE_EXISTS, str(exc)) from exc
        except Exception as exc:
            raise ServiceError(ErrorCode.IO_ERROR, f"导出验证用 Excel 失败：{exc}") from exc

        verifier = verify_xlsx if _verify_fn is None else _verify_fn
        try:
            problems = verifier(str(out_path), inst, assignments)
        except Exception as exc:
            raise ServiceError(
                ErrorCode.EXCEL_VERIFY_FAILED,
                f"Excel 导出后回读异常，不能视为导出成功：{exc}",
            ) from exc

        if problems:
            raise ServiceError(
                ErrorCode.EXCEL_VERIFY_FAILED,
                "Excel 导出后回读校验失败，不能视为成功：" + "；".join(problems[:10]),
                details={"problems": list(problems)},
            )

        return ExcelExportOutcome(
            output_path=str(out_path),
            row_count=int(row_count),
            group_count=group_count,
            sheet_title=SHEET_TITLE,
            verified=True,
            is_verification_only=True,
            notice=EXCEL_VERIFICATION_NOTICE,
        )
