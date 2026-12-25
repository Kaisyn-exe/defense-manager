"""第七轮（ROUND-07 + ROUND-07-REVIEW）完整桌面业务控制器：
答辩结果采集、多来源差异核对、教师独立确认、公开授权、下一轮独立子项目生成与获准材料导出回读。

ROUND-07-REVIEW 数据安全边界加固：
1. 跨窗口 / 跨进程磁盘一致性门禁（P0 一）：
   - preview_export_summary / export_college_materials / preview_next_round_project /
     create_next_round_project 及最终发布边界统一核验磁盘项目 ID、最新分组版本、最新结果批次、
     绑定关系与 SHA-256，并在跨进程文件锁保护下完成原子发布；
   - 导出文件先落盘于隐藏临时目录，终审通过后再原子发布至目标目录；任一阶段检测到磁盘过期，
     立即销毁临时目录、绝不遗留对外成品 .xlsx 或错误子项目 .defense，且绝不自动覆盖未保存草稿。
2. 未保存结果草稿全面保护（P0 二）：
   - save_revision / open_project_path / open_project_dialog / restore_revision /
     create_blank_college_project / create_from_previous_cohort / save_as_college_project /
     close_project / open_demo_* 全部检查 _result_dirty；
   - 必须通过独立参数 discard_result_draft=True 显式放弃，绝不因 force=True 默认丢弃未保存结果草稿；
   - 取消、拒绝或保存失败时 100% 保留结果草稿、撤销栈与原项目。
3. 恢复历史版本单事务原子持久化结果快照（P0 三）：
   - restore_revision 调用 restore_college_revision_with_results，在同一 BEGIN IMMEDIATE 事务中
     持久化恢复版分组、学院规则及该历史版绑定的结果快照，关闭重开与备份重开完全一致；
   - 无结果的旧版本恢复绝不串入新成绩；事务失败完整回滚。
4. 生产导出接口严禁外部传入 result_records 绕过公开授权（P0 四）：
   - export_college_materials 传入非 None 的 result_records 一律拒绝（CALLER_RESULT_RECORDS_FORBIDDEN）；
   - 结果类导出（student8/advisor7/advisor8）唯一合法数据来源为磁盘已校验一致且已确认+授权公开的记录；
   - 普通分组/签到/助理材料严禁混入任何成绩或内部备注。
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
import hashlib
import os
from pathlib import Path
import shutil
from typing import Any
import uuid

from .baseline import activate_patched_baseline

activate_patched_baseline()

from project_store.errors import PathExistsError, ProjectStoreError  # noqa: E402

from .bridge import _compute_state_fingerprint, _err, _map_store_error, _ok
from .college_rules.models import STAGE_LABELS
from .college_rules.storage import LegacyProjectReadOnlyError
from .excel_io.exporter import (
    EXPORT_TEMPLATE_CATALOG,
    ExportOptions,
    export_college_package,
)
from .excel_io.layouts import sanitize_filename_part
from .excel_io.verifier import verify_exported_package
from .results_flow.diff import build_result_review_matrix, compare_two_result_sources
from .results_flow.importer import (
    make_source_record_from_parsed,
    parse_result_excel_file,
    parse_result_pasted_text,
)
from .results_flow.models import (
    DECISION_NOT_PARTICIPATE,
    DECISION_PARTICIPATE,
    DECISION_PENDING,
    NEXT_ROUND_DECISION_LABELS,
    SOURCE_PURPOSE_LABELS,
    VALID_NEXT_ROUND_DECISIONS,
    ChildProjectRecord,
    RawStudentResultEntry,
    ResultFlowState,
    ResultSourceRecord,
    StudentDecisionRecord,
    normalize_for_compare,
    utc_now_iso,
)
from .results_flow.next_round import (
    build_and_create_next_round_project,
    compute_next_round_plan,
    inspect_child_parent_diff,
)
from .results_flow.storage import (
    StaleDiskStateError,
    project_cross_process_lock,
    read_result_flow_state,
    restore_college_revision_with_results,
    save_result_flow_batch,
    verify_disk_consistency,
)
from .round6_controller import Round6DesktopController

RESULT_EXPORT_TEMPLATES = frozenset({"student8", "advisor7", "advisor8"})
MAX_RESULT_UNDO_STEPS = 40


def _result_state_fingerprint(rf: ResultFlowState | None) -> str:
    if rf is None:
        return ""
    import json

    raw = json.dumps(rf.to_dict(), ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


@dataclass
class _ResultImportPreview:
    preview_id: str
    session_token: str
    grouping_rev: int
    state_fingerprint: str
    result_fingerprint: str
    source_kind: str  # excel | paste
    content_hash: str
    parsed: dict[str, Any]
    consumed: bool = False


@dataclass
class _BatchDecisionPreview:
    preview_id: str
    session_token: str
    grouping_rev: int
    result_fingerprint: str
    action: str
    params: dict[str, Any]
    target_ids: list[str]
    excluded: list[dict[str, Any]]
    consumed: bool = False


@dataclass
class _NextRoundPreview:
    preview_id: str
    session_token: str
    project_id: str
    grouping_rev: int
    result_batch_rev: int
    result_matched_batch_rev: int
    result_batch_sha256: str
    state_fingerprint: str
    result_fingerprint: str
    plan: dict[str, Any]
    consumed: bool = False


class Round7DesktopController(Round6DesktopController):
    """第七轮完整桌面业务控制器（严格兼容前六轮全部接口并落实 ROUND-07-REVIEW 全部数据安全门禁）。"""

    def __init__(self, dialog_provider: Any = None) -> None:
        super().__init__(dialog_provider=dialog_provider)
        self._result_state: ResultFlowState | None = None
        self._result_batch_rev: int = 0
        self._result_matched_batch_rev: int = 0
        self._result_batch_sha256: str = ""
        self._result_batches: list[dict[str, Any]] = []
        self._result_dirty: bool = False
        self._result_baseline_fp: str = ""
        self._result_undo_stack: list[ResultFlowState] = []
        self._result_import_previews: dict[str, _ResultImportPreview] = {}
        self._batch_previews: dict[str, _BatchDecisionPreview] = {}
        self._next_round_previews: dict[str, _NextRoundPreview] = {}
        self._creating_next_round: bool = False
        self._child_parent_diff_info: dict[str, Any] | None = None

    # ------------------------------------------------------------------
    # 生命周期、未保存草稿防护与磁盘一致性门禁
    # ------------------------------------------------------------------

    def _clear_result_previews(self) -> None:
        self._result_import_previews.clear()
        self._batch_previews.clear()
        self._next_round_previews.clear()

    def _reset_result_session(self) -> None:
        self._result_state = None
        self._result_batch_rev = 0
        self._result_matched_batch_rev = 0
        self._result_batch_sha256 = ""
        self._result_batches = []
        self._result_dirty = False
        self._result_baseline_fp = ""
        self._result_undo_stack.clear()
        self._clear_result_previews()
        self._child_parent_diff_info = None

    def _check_result_dirty_guard(
        self,
        *,
        discard_result_draft: bool = False,
        action_label: str = "执行该操作",
    ) -> dict[str, Any] | None:
        """默认拒绝携带未保存结果草稿的冲突操作；绝不因 force=True 静默放弃。"""
        if self._result_dirty and not discard_result_draft:
            return _err(
                "UNSAVED_RESULT_DRAFT",
                f"当前答辩结果存在未保存草稿，禁止直接{action_label}。请先保存结果批次、取消或明确选择放弃结果草稿。",
                details={"action": action_label, "undo_count": len(self._result_undo_stack)},
            )
        return None

    def _verify_disk_state_current(self) -> dict[str, Any]:
        """核验磁盘上项目身份、最新分组版本、最新结果批次、绑定关系与哈希与当前窗口完全一致。"""
        if self._project_path is None or self._base_rev is None:
            return _err("UNSAVED_PROJECT", "当前项目尚未保存到磁盘。")
        return verify_disk_consistency(
            self._project_path,
            expected_project_id=self._project_id,
            expected_grouping_rev=int(self._base_rev),
            expected_batch_rev=int(self._result_batch_rev),
            expected_matched_batch_rev=int(self._result_matched_batch_rev),
            expected_batch_sha256=self._result_batch_sha256,
        )

    def _compute_child_parent_diff(self, child_path: Path) -> dict[str, Any]:
        return inspect_child_parent_diff(child_path)

    def _load_result_flow_for_current_rev(self) -> None:
        """从磁盘只读加载与当前已保存分组版本对应的结果批次快照（不修改旧版文件）。"""
        self._clear_result_previews()
        self._result_undo_stack.clear()
        self._child_parent_diff_info = None

        if not self._is_open or self._snapshot is None or self._is_legacy or self._college_cfg is None:
            self._result_state = None
            self._result_batch_rev = 0
            self._result_matched_batch_rev = 0
            self._result_batch_sha256 = ""
            self._result_batches = []
            self._result_dirty = False
            self._result_baseline_fp = ""
            return

        if self._project_path is not None and self._college_cfg.lineage:
            try:
                self._child_parent_diff_info = self._compute_child_parent_diff(self._project_path)
            except Exception:
                self._child_parent_diff_info = None

        student_ids = [str(s["id"]) for s in (self._snapshot.get("input", {}).get("students") or [])]
        cur_rev = int(self._base_rev or 0)
        cur_fp = _compute_state_fingerprint(self._snapshot, self._college_cfg)

        if self._project_path is not None and cur_rev >= 1:
            info = read_result_flow_state(self._project_path, grouping_rev=cur_rev)
            self._result_batch_rev = int(info.get("latest_batch_rev") or 0)
            self._result_matched_batch_rev = int(info.get("matched_batch_rev") or 0)
            self._result_batch_sha256 = str(info.get("payload_sha256") or "")
            self._result_batches = list(info.get("batches") or [])
            loaded_rf: ResultFlowState | None = info.get("state")
            if loaded_rf is not None:
                loaded_rf.ensure_students(student_ids)
                self._result_state = loaded_rf
            else:
                rf = ResultFlowState(
                    bound_grouping_rev=cur_rev,
                    bound_grouping_fingerprint=cur_fp,
                )
                rf.ensure_students(student_ids)
                self._result_state = rf
        else:
            rf = ResultFlowState(bound_grouping_rev=cur_rev, bound_grouping_fingerprint=cur_fp)
            rf.ensure_students(student_ids)
            self._result_state = rf
            self._result_batch_rev = 0
            self._result_matched_batch_rev = 0
            self._result_batch_sha256 = ""
            self._result_batches = []

        self._result_baseline_fp = _result_state_fingerprint(self._result_state)
        self._result_dirty = False

    def _mark_affected_decisions_stale(self, reason: str) -> None:
        """分组、名单或组长变动时，将受影响的已确认结果标为失效并撤回公开授权，清除旧预览。"""
        self._clear_result_previews()
        if self._result_state is None:
            return
        changed = False
        cur_sids = (
            {str(s["id"]) for s in (self._snapshot.get("input", {}).get("students") or [])}
            if self._snapshot
            else set()
        )
        for sid, dec in self._result_state.decisions.items():
            if (
                sid not in cur_sids
                or dec.result_confirmed
                or dec.publish_authorized
                or dec.next_round_decision != DECISION_PENDING
            ):
                if not dec.stale_invalidated or dec.publish_authorized:
                    dec.stale_invalidated = True
                    dec.stale_reason = reason
                    dec.publish_authorized = False
                    changed = True
        if changed:
            self._refresh_result_dirty()

    def _refresh_result_dirty(self) -> None:
        if self._result_state is None:
            self._result_dirty = False
            return
        self._result_dirty = _result_state_fingerprint(self._result_state) != self._result_baseline_fp

    def _push_result_undo(self) -> None:
        if self._result_state is None:
            return
        self._result_undo_stack.append(deepcopy(self._result_state))
        if len(self._result_undo_stack) > MAX_RESULT_UNDO_STEPS:
            self._result_undo_stack = self._result_undo_stack[-MAX_RESULT_UNDO_STEPS:]

    def _invalidate_audit_and_previews(self, *, clear_result: bool = False, clear_undo: bool = False) -> None:
        super()._invalidate_audit_and_previews(clear_result=clear_result, clear_undo=clear_undo)
        self._mark_affected_decisions_stale("分组、名单或组长信息已发生变动，请保存新分组并通过检查后重新核对结果确认。")

    # ---- 全入口未保存结果草稿门禁（不随 force=True 自动放弃） ----

    def open_project_path(
        self,
        path: str | Path,
        *,
        rev: int | None = None,
        force: bool = False,
        discard_result_draft: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            blk = self._check_result_dirty_guard(
                discard_result_draft=discard_result_draft,
                action_label="切换或重新打开项目",
            )
            if blk is not None:
                return blk
        res = super().open_project_path(path, rev=rev, force=force)
        if res.get("ok"):
            with self._lock:
                self._load_result_flow_for_current_rev()
            res["state"] = self.build_view_state()
        return res

    def open_project_dialog(
        self,
        *,
        force: bool = False,
        discard_result_draft: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            blk = self._check_result_dirty_guard(
                discard_result_draft=discard_result_draft,
                action_label="打开其他项目",
            )
            if blk is not None:
                return blk
        return super().open_project_dialog(force=force)

    def reload_current_project(
        self,
        *,
        force: bool = False,
        discard_result_draft: bool = False,
    ) -> dict[str, Any]:
        """重新从磁盘载入当前项目最新版本与最新结果批次（保护未保存分组改动和未保存结果草稿）。"""
        with self._lock:
            if not self._is_open or self._project_path is None:
                return _err("NO_OPEN_PROJECT", "当前没有已保存的打开项目")
            blk = self._check_result_dirty_guard(
                discard_result_draft=discard_result_draft,
                action_label="重新载入项目",
            )
            if blk is not None:
                return blk
            path = self._project_path
        return self.open_project_path(path, force=force, discard_result_draft=discard_result_draft)

    def close_project(
        self,
        *,
        force: bool = False,
        discard_result_draft: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            blk = self._check_result_dirty_guard(
                discard_result_draft=discard_result_draft,
                action_label="关闭当前项目",
            )
            if blk is not None:
                return blk
        res = super().close_project(force=force)
        if res.get("ok"):
            with self._lock:
                self._reset_result_session()
            res["state"] = self.build_view_state()
        return res

    def save_revision(
        self,
        *,
        note: str = "",
        target_path: str | Path | None = None,
        discard_result_draft: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            blk = self._check_result_dirty_guard(
                discard_result_draft=discard_result_draft,
                action_label="保存新的分组版本",
            )
            if blk is not None:
                return blk
        res = super().save_revision(
            note=note,
            target_path=target_path,
        )
        if res.get("ok"):
            with self._lock:
                self._load_result_flow_for_current_rev()
            res["state"] = self.build_view_state()
        return res

    def save_as_college_project(
        self,
        *,
        output_path: str | Path | None = None,
        title: str | None = None,
        note: str = "由旧版项目另存为学院规则草稿（待补录专业与教师资格）",
        discard_result_draft: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            blk = self._check_result_dirty_guard(
                discard_result_draft=discard_result_draft,
                action_label="另存为其他项目",
            )
            if blk is not None:
                return blk
        res = super().save_as_college_project(output_path=output_path, title=title, note=note)
        if res.get("ok") and not res.get("cancelled"):
            with self._lock:
                self._load_result_flow_for_current_rev()
            res["state"] = self.build_view_state()
        return res

    def create_blank_college_project(
        self,
        *,
        title: str,
        cohort: int,
        stage: str,
        round_num: int,
        groups: list[dict[str, Any]],
        max_size_diff: int = 1,
        force: bool = False,
        discard_result_draft: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            blk = self._check_result_dirty_guard(
                discard_result_draft=discard_result_draft,
                action_label="新建空白项目",
            )
            if blk is not None:
                return blk
        res = super().create_blank_college_project(
            title=title,
            cohort=cohort,
            stage=stage,
            round_num=round_num,
            groups=groups,
            max_size_diff=max_size_diff,
            force=force,
        )
        if res.get("ok"):
            with self._lock:
                self._load_result_flow_for_current_rev()
            res["state"] = self.build_view_state()
        return res

    def create_from_previous_cohort(
        self,
        *,
        source_path: str | Path,
        source_rev: int | None,
        output_path: str | Path | None,
        title: str,
        cohort: int,
        stage: str,
        round_num: int,
        force: bool = False,
        discard_result_draft: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            blk = self._check_result_dirty_guard(
                discard_result_draft=discard_result_draft,
                action_label="沿用上届配置新建项目",
            )
            if blk is not None:
                return blk
        res = super().create_from_previous_cohort(
            source_path=source_path,
            source_rev=source_rev,
            output_path=output_path,
            title=title,
            cohort=cohort,
            stage=stage,
            round_num=round_num,
            force=force,
        )
        if res.get("ok") and not res.get("cancelled"):
            with self._lock:
                self._load_result_flow_for_current_rev()
            res["state"] = self.build_view_state()
        return res

    def open_demo_college(
        self,
        scenario: str = "519",
        *,
        force: bool = False,
        discard_result_draft: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            blk = self._check_result_dirty_guard(
                discard_result_draft=discard_result_draft,
                action_label="切换到演示项目",
            )
            if blk is not None:
                return blk
        res = super().open_demo_college(scenario=scenario, force=force)
        if res.get("ok"):
            with self._lock:
                self._load_result_flow_for_current_rev()
            res["state"] = self.build_view_state()
        return res

    def open_demo_manual12(
        self,
        *,
        force: bool = False,
        discard_result_draft: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            blk = self._check_result_dirty_guard(
                discard_result_draft=discard_result_draft,
                action_label="切换到模拟演示项目",
            )
            if blk is not None:
                return blk
        res = super().open_demo_manual12(force=force)
        if res.get("ok"):
            with self._lock:
                self._load_result_flow_for_current_rev()
            res["state"] = self.build_view_state()
        return res

    def open_demo_legacy_copy(
        self,
        *,
        force: bool = False,
        discard_result_draft: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            blk = self._check_result_dirty_guard(
                discard_result_draft=discard_result_draft,
                action_label="切换到旧版兼容演示项目",
            )
            if blk is not None:
                return blk
        res = super().open_demo_legacy_copy(force=force)
        if res.get("ok"):
            with self._lock:
                self._load_result_flow_for_current_rev()
            res["state"] = self.build_view_state()
        return res

    def restore_revision(
        self,
        source_rev: int,
        *,
        force: bool = False,
        discard_result_draft: bool = False,
        _before_commit_hook: Any = None,
    ) -> dict[str, Any]:
        """在单个原子事务中恢复历史分组版本与该版本绑定的结果快照，持久化落盘，重开 100% 一致。"""
        with self._lock:
            try:
                self._check_not_writing()
            except Exception as exc:
                return _err("WRITE_IN_PROGRESS", str(exc))
            if not self._is_open or self._project_path is None or self._base_rev is None:
                return _err("NO_OPEN_PROJECT", "当前项目尚未保存，无法恢复历史版本")
            if self._is_legacy:
                return _err("LEGACY_READ_ONLY", "旧版只读兼容项目禁止原地恢复写入，请先另存为学院项目")

            # 先保护未保存结果草稿（绝不因 force=True 默认放弃！）
            blk = self._check_result_dirty_guard(
                discard_result_draft=discard_result_draft,
                action_label="恢复历史版本",
            )
            if blk is not None:
                return blk
            try:
                self._check_dirty_guard(force)
            except Exception as exc:
                code = getattr(exc, "code", None)
                return _err(code.value if code is not None else "UNSAVED_CHANGES", str(exc))

            path = self._project_path
            base_rev = int(self._base_rev)
            self._write_in_progress = True

        try:
            restored = restore_college_revision_with_results(
                path,
                int(source_rev),
                base_rev=base_rev,
                _before_commit_hook=_before_commit_hook,
            )
        except Exception as exc:
            with self._lock:
                self._write_in_progress = False
            code, msg = _map_store_error(exc)
            return _err(code, msg)
        finally:
            with self._lock:
                self._write_in_progress = False

        # 事务已提交，直接从磁盘重新加载新生成的 rev 与随事务持久化的结果批次快照
        open_res = self.open_project_path(
            path,
            rev=int(restored["rev"]),
            force=True,
            discard_result_draft=True,
        )
        if not open_res.get("ok"):
            return open_res
        open_res["restored"] = restored
        return open_res

    # ------------------------------------------------------------------
    # 一、答辩结果采集门禁与多来源导入（Excel / 粘贴 / 手填）
    # ------------------------------------------------------------------

    def _check_result_flow_gate(self) -> tuple[bool, str]:
        if not self._is_open or self._snapshot is None:
            return False, "请先打开一个学院答辩项目。"
        if self._is_legacy or self._college_cfg is None:
            return False, "旧版只读兼容项目禁止录入答辩结果，请先另存为学院项目。"
        if self._is_draft or self._base_rev is None or self._project_path is None:
            return False, "请先将当前分组保存为正式版本，再录入答辩结果。"
        if self._dirty:
            return False, "当前分组存在未保存改动，必须先保存新分组并通过独立检查后再录入结果。"
        if not self._snapshot.get("result") or not self._snapshot["result"].get("assignments"):
            return False, "当前已保存版本尚未生成正式分组结果，不能录入答辩结果。"
        cur_fp = _compute_state_fingerprint(self._snapshot, self._college_cfg)
        if not self._audit_passed or self._audit_fingerprint != cur_fp:
            return False, "当前分组版本尚未通过独立检查，请先点击“独立检查”通过后再录入或确认结果。"
        return True, ""

    def _build_result_import_preview_envelope(
        self,
        *,
        source_kind: str,
        parsed: dict[str, Any],
        cur_token: str,
        grouping_rev: int,
        state_fp: str,
        res_fp: str,
    ) -> dict[str, Any]:
        rf = self._result_state
        idempotent_match_id = ""
        update_of_source_id = ""
        next_version = 1
        if rf is not None:
            for src in rf.sources:
                if (
                    src.content_sha256
                    and src.content_sha256 == parsed.get("content_sha256")
                    and src.source_label == parsed.get("source_label")
                ):
                    idempotent_match_id = src.source_id
                    break
            if not idempotent_match_id:
                same_label = [s for s in rf.sources if s.source_label == parsed.get("source_label")]
                if same_label:
                    latest_same = max(same_label, key=lambda x: x.source_version)
                    update_of_source_id = latest_same.source_id
                    next_version = latest_same.source_version + 1

        pid = f"RIMP-{uuid.uuid4().hex[:10]}"
        with self._lock:
            self._result_import_previews.clear()
            self._result_import_previews[pid] = _ResultImportPreview(
                preview_id=pid,
                session_token=cur_token,
                grouping_rev=grouping_rev,
                state_fingerprint=state_fp,
                result_fingerprint=res_fp,
                source_kind=source_kind,
                content_hash=str(parsed.get("content_sha256") or ""),
                parsed=parsed,
            )

        sample_rows = [
            ent.to_dict() for ent in list((parsed.get("entries") or {}).values())[:8]
        ]
        return _ok(
            {
                "preview_id": pid,
                "content_hash": str(parsed.get("content_sha256") or ""),
                "can_apply": bool(parsed.get("can_apply")),
                "filename": parsed.get("filename", ""),
                "sheet": parsed.get("sheet", ""),
                "sheets": parsed.get("sheets", []),
                "source_label": parsed.get("source_label", ""),
                "source_purpose": parsed.get("source_purpose", ""),
                "source_purpose_label": SOURCE_PURPOSE_LABELS.get(str(parsed.get("source_purpose")), ""),
                "cohort": parsed.get("cohort"),
                "stage": parsed.get("stage"),
                "round_num": parsed.get("round_num"),
                "detected_columns": parsed.get("detected_columns", {}),
                "valid_count": parsed.get("valid_count", 0),
                "missing_from_source_count": parsed.get("missing_from_source_count", 0),
                "skipped_empty_rows": parsed.get("skipped_empty_rows", 0),
                "errors": parsed.get("errors", []),
                "idempotent_match_id": idempotent_match_id,
                "update_of_source_id": update_of_source_id,
                "next_source_version": next_version,
                "sample_rows": sample_rows,
            }
        )

    def preview_result_excel_import(
        self,
        path: str | Path,
        *,
        sheet_name: str | None = None,
        source_label: str = "",
        source_purpose: str = "organized_result",
        cohort: int | None = None,
        stage: str | None = None,
        round_num: int | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            ok_gate, reason = self._check_result_flow_gate()
            if not ok_gate:
                return _err("RESULT_FLOW_GATE_BLOCKED", reason)
            assert self._snapshot is not None and self._college_cfg is not None
            expected_students = {
                str(s["id"]): str(s.get("name") or "")
                for s in (self._snapshot.get("input", {}).get("students") or [])
            }
            cur_token = self._session_token
            g_rev = int(self._base_rev or 0)
            state_fp = _compute_state_fingerprint(self._snapshot, self._college_cfg)
            res_fp = _result_state_fingerprint(self._result_state)

        parsed = parse_result_excel_file(
            path,
            sheet_name=sheet_name,
            expected_students=expected_students,
            source_label=source_label,
            source_purpose=source_purpose,
            cohort=cohort,
            stage=stage,
            round_num=round_num,
        )
        if not parsed.get("ok"):
            return _err(
                str(parsed.get("error_code") or "RESULT_IMPORT_PARSE_FAILED"),
                str(parsed.get("message") or "无法解析结果文件"),
                details={"missing_meta": parsed.get("missing_meta", [])},
            )
        return self._build_result_import_preview_envelope(
            source_kind="excel",
            parsed=parsed,
            cur_token=cur_token,
            grouping_rev=g_rev,
            state_fp=state_fp,
            res_fp=res_fp,
        )

    def preview_result_paste_import(
        self,
        raw_text: str,
        *,
        source_label: str = "",
        source_purpose: str = "organized_result",
        cohort: int | None = None,
        stage: str | None = None,
        round_num: int | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            ok_gate, reason = self._check_result_flow_gate()
            if not ok_gate:
                return _err("RESULT_FLOW_GATE_BLOCKED", reason)
            assert self._snapshot is not None and self._college_cfg is not None
            expected_students = {
                str(s["id"]): str(s.get("name") or "")
                for s in (self._snapshot.get("input", {}).get("students") or [])
            }
            cur_token = self._session_token
            g_rev = int(self._base_rev or 0)
            state_fp = _compute_state_fingerprint(self._snapshot, self._college_cfg)
            res_fp = _result_state_fingerprint(self._result_state)

        parsed = parse_result_pasted_text(
            raw_text,
            expected_students=expected_students,
            source_label=source_label,
            source_purpose=source_purpose,
            cohort=cohort,
            stage=stage,
            round_num=round_num,
        )
        if not parsed.get("ok"):
            return _err(
                str(parsed.get("error_code") or "RESULT_PASTE_PARSE_FAILED"),
                str(parsed.get("message") or "无法解析粘贴结果"),
                details={"missing_meta": parsed.get("missing_meta", [])},
            )
        return self._build_result_import_preview_envelope(
            source_kind="paste",
            parsed=parsed,
            cur_token=cur_token,
            grouping_rev=g_rev,
            state_fp=state_fp,
            res_fp=res_fp,
        )

    def cancel_result_import_preview(self, preview_id: str | None = None) -> dict[str, Any]:
        with self._lock:
            if preview_id:
                self._result_import_previews.pop(preview_id, None)
            else:
                self._result_import_previews.clear()
        return _ok({"cancelled": True})

    def apply_result_import_preview(
        self,
        preview_id: str,
        *,
        expected_content_hash: str | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            try:
                self._check_not_writing()
            except Exception as exc:
                return _err("WRITE_IN_PROGRESS", str(exc))

            ok_gate, reason = self._check_result_flow_gate()
            if not ok_gate:
                return _err("RESULT_FLOW_GATE_BLOCKED", reason)
            assert self._snapshot is not None and self._college_cfg is not None

            rec = self._result_import_previews.get(preview_id)
            if rec is None or rec.consumed:
                return _err("PREVIEW_NOT_FOUND", "该结果导入预览已过期或已被使用，请重新预览后再确认。")

            cur_fp = _compute_state_fingerprint(self._snapshot, self._college_cfg)
            cur_rf_fp = _result_state_fingerprint(self._result_state)
            if (
                rec.session_token != self._session_token
                or rec.grouping_rev != int(self._base_rev or 0)
                or rec.state_fingerprint != cur_fp
                or rec.result_fingerprint != cur_rf_fp
            ):
                return _err("STALE_PREVIEW", "工作区或结果草稿已发生变化，旧预览已自动失效，请重新预览。")
            if expected_content_hash is not None and expected_content_hash != rec.content_hash:
                return _err("STALE_PREVIEW", "导入内容在预览后已被修改，旧预览已失效，请重新解析预览。")

            parsed = rec.parsed
            if not parsed.get("can_apply"):
                return _err(
                    "RESULT_IMPORT_HAS_ERRORS",
                    f"结果来源存在 {len(parsed.get('errors') or [])} 项定位错误，解决前禁止入库。",
                    details={"errors": parsed.get("errors", [])},
                )

            if self._result_state is None:
                self._load_result_flow_for_current_rev()
            assert self._result_state is not None

            for src in self._result_state.sources:
                if (
                    src.content_sha256
                    and src.content_sha256 == parsed.get("content_sha256")
                    and src.source_label == parsed.get("source_label")
                ):
                    rec.consumed = True
                    return _ok(
                        {
                            "idempotent_noop": True,
                            "source_id": src.source_id,
                            "source_version": src.source_version,
                            "message": f"来源“{src.source_label}”内容与已导入版本完全一致，已按幂等重导处理，未新增重复记录。",
                            "state": self.build_view_state(),
                        }
                    )

            cand_rf = deepcopy(self._result_state)
            same_label = [s for s in cand_rf.sources if s.source_label == parsed.get("source_label")]
            source_ver = (max(s.source_version for s in same_label) + 1) if same_label else 1
            old_ids_same_label = {s.source_id for s in same_label}
            new_source_id = f"SRC-{uuid.uuid4().hex[:8]}"
            new_src = make_source_record_from_parsed(
                parsed,
                source_id=new_source_id,
                source_version=source_ver,
            )
            cand_rf.sources.append(new_src)

            invalidated_sids: list[str] = []
            if old_ids_same_label:
                for sid, dec in cand_rf.decisions.items():
                    if dec.adopted_source_id in old_ids_same_label and (
                        dec.result_confirmed or dec.publish_authorized
                    ):
                        dec.stale_invalidated = True
                        dec.stale_reason = f"原采用来源“{new_src.source_label}”已更新至第 {source_ver} 版，请重新核对确认与公开授权。"
                        dec.publish_authorized = False
                        invalidated_sids.append(sid)

            self._push_result_undo()
            self._result_state = cand_rf
            rec.consumed = True
            self._clear_result_previews()
            self._refresh_result_dirty()

            return _ok(
                {
                    "idempotent_noop": False,
                    "source_id": new_source_id,
                    "source_label": new_src.source_label,
                    "source_version": source_ver,
                    "entry_count": len(new_src.entries),
                    "invalidated_count": len(invalidated_sids),
                    "state": self.build_view_state(),
                }
            )

    def add_manual_result_entry(
        self,
        student_id: str,
        *,
        raw_conclusion: str | None = None,
        raw_opinion: str | None = None,
        raw_score: str | None = None,
        source_label: str = "教师手工录入",
    ) -> dict[str, Any]:
        with self._lock:
            ok_gate, reason = self._check_result_flow_gate()
            if not ok_gate:
                return _err("RESULT_FLOW_GATE_BLOCKED", reason)
            assert self._snapshot is not None
            sids = {str(s["id"]) for s in (self._snapshot.get("input", {}).get("students") or [])}
            sid = str(student_id or "").strip()
            if sid not in sids:
                return _err("UNKNOWN_STUDENT_ID", f"学号 {sid} 不在当前分组版本中")
            if self._result_state is None:
                self._load_result_flow_for_current_rev()
            assert self._result_state is not None

            meta = self._snapshot.get("meta") or {}
            cand_rf = deepcopy(self._result_state)
            manual_src = next(
                (s for s in cand_rf.sources if s.source_purpose == "manual_entry" and s.source_label == source_label),
                None,
            )
            if manual_src is None:
                manual_src = ResultSourceRecord(
                    source_id=f"SRC-MANUAL-{uuid.uuid4().hex[:6]}",
                    source_label=source_label or "教师手工录入",
                    source_purpose="manual_entry",
                    cohort=int(meta.get("cohort") or 2026),
                    stage=str(meta.get("stage") or "proposal"),
                    round_num=int(meta.get("round") or 1),
                    filename="手工录入",
                    sheet_name="手工录入",
                    content_sha256="",
                    source_version=1,
                )
                cand_rf.sources.append(manual_src)
            manual_src.entries[sid] = RawStudentResultEntry(
                student_id=sid,
                raw_conclusion=(raw_conclusion.strip() if isinstance(raw_conclusion, str) else None),
                raw_opinion=(raw_opinion.strip() if isinstance(raw_opinion, str) else None),
                raw_score=(raw_score.strip() if isinstance(raw_score, str) else None),
                sheet_name="手工录入",
                row_index=None,
                batch_id="MANUAL",
            )
            self._push_result_undo()
            self._result_state = cand_rf
            self._clear_result_previews()
            self._refresh_result_dirty()
            return _ok({"source_id": manual_src.source_id, "state": self.build_view_state()})

    # ------------------------------------------------------------------
    # 二、差异核对、教师独立确认与批量操作（防隐藏项误改 + 留痕）
    # ------------------------------------------------------------------

    def get_result_review_state(self) -> dict[str, Any]:
        with self._lock:
            ok_gate, reason = self._check_result_flow_gate()
            if not self._is_open or self._snapshot is None or self._is_legacy or self._college_cfg is None:
                return _ok(
                    {
                        "available": False,
                        "gate_reason": reason,
                        "matrix": None,
                        "dirty": False,
                        "batch_rev": 0,
                        "batches": [],
                        "undo_count": 0,
                        "created_children": [],
                    }
                )
            if self._result_state is None:
                self._load_result_flow_for_current_rev()
            assert self._result_state is not None

            students = self._snapshot.get("input", {}).get("students") or []
            assignments = (self._snapshot.get("result") or {}).get("assignments") or {}
            group_map = {str(g["id"]): g for g in (self._snapshot.get("input", {}).get("groups") or [])}
            matrix = build_result_review_matrix(
                state=self._result_state,
                students=students,
                assignments=assignments,
                student_ext=self._college_cfg.student_ext,
                major_map=self._college_cfg.major_map(),
                teacher_map=self._college_cfg.teacher_map(),
                group_map=group_map,
                group_ext=self._college_cfg.group_ext,
            )
            disk_chk = self._verify_disk_state_current() if self._project_path and self._base_rev else {"ok": True}
            return _ok(
                {
                    "available": ok_gate,
                    "gate_reason": reason,
                    "grouping_rev": int(self._base_rev or 0),
                    "batch_rev": self._result_batch_rev,
                    "batches": list(self._result_batches),
                    "dirty": self._result_dirty,
                    "undo_count": len(self._result_undo_stack),
                    "disk_stale": not bool(disk_chk.get("ok")),
                    "disk_stale_message": "" if disk_chk.get("ok") else str(disk_chk.get("message") or ""),
                    "matrix": matrix,
                    "created_children": [c.to_dict() for c in self._result_state.created_children],
                    "child_parent_diff": self._child_parent_diff_info,
                }
            )

    def compare_result_sources(self, source_id_a: str, source_id_b: str) -> dict[str, Any]:
        with self._lock:
            if not self._is_open or self._snapshot is None or self._result_state is None:
                return _err("NO_RESULT_STATE", "当前项目未加载结果数据")
            sa = self._result_state.get_source(source_id_a)
            sb = self._result_state.get_source(source_id_b)
            if sa is None or sb is None:
                return _err("SOURCE_NOT_FOUND", "指定的结果来源不存在")
            sids = [str(s["id"]) for s in (self._snapshot.get("input", {}).get("students") or [])]
            return _ok(compare_two_result_sources(sa, sb, sids))

    def update_student_decision(
        self,
        student_id: str,
        *,
        final_conclusion: str | None = None,
        public_note: str | None = None,
        internal_note: str | None = None,
        result_confirmed: bool | None = None,
        publish_authorized: bool | None = None,
        next_round_decision: str | None = None,
        decision_basis: str | None = None,
        adopted_source_id: str | None = None,
        include_state: bool = True,
    ) -> dict[str, Any]:
        with self._lock:
            ok_gate, reason = self._check_result_flow_gate()
            if not ok_gate:
                return _err("RESULT_FLOW_GATE_BLOCKED", reason)
            assert self._snapshot is not None
            sids = {str(s["id"]) for s in (self._snapshot.get("input", {}).get("students") or [])}
            sid = str(student_id or "").strip()
            if sid not in sids:
                return _err("UNKNOWN_STUDENT_ID", f"学号 {sid} 不在当前分组版本中")
            if self._result_state is None:
                self._load_result_flow_for_current_rev()
            assert self._result_state is not None

            cand_rf = deepcopy(self._result_state)
            dec = cand_rf.decisions.get(sid) or StudentDecisionRecord(student_id=sid)
            cand_rf.decisions[sid] = dec

            was_confirmed = dec.result_confirmed
            old_conc = dec.final_conclusion
            old_pub_note = dec.public_note

            new_conc = dec.final_conclusion if final_conclusion is None else str(final_conclusion).strip()
            new_pub_note = dec.public_note if public_note is None else str(public_note).strip()
            new_int_note = dec.internal_note if internal_note is None else str(internal_note).strip()
            new_basis = dec.decision_basis if decision_basis is None else str(decision_basis).strip()
            new_src_id = dec.adopted_source_id if adopted_source_id is None else str(adopted_source_id).strip()
            new_confirmed = dec.result_confirmed if result_confirmed is None else bool(result_confirmed)
            new_next = dec.next_round_decision if next_round_decision is None else str(next_round_decision).strip()

            if new_next not in VALID_NEXT_ROUND_DECISIONS:
                return _err("INVALID_NEXT_ROUND_DECISION", f"无效的下轮决定：{new_next}")

            if new_confirmed and not new_conc:
                return _err(
                    "CANNOT_CONFIRM_BLANK_RESULT",
                    f"学号 {sid} 最终结论为空白，不能确认空白结果（若需单独安排下轮去向，可填写理由后直接选择“参加/不参加”）。",
                )

            if not new_conc and new_next in (DECISION_PARTICIPATE, DECISION_NOT_PARTICIPATE) and not new_basis:
                return _err(
                    "MISSING_DECISION_BASIS_FOR_BLANK",
                    f"学号 {sid} 结论暂缺，直接确定下轮去向为“{NEXT_ROUND_DECISION_LABELS[new_next]}”时必须填写决定理由。",
                )

            content_corrected = was_confirmed and (new_conc != old_conc or new_pub_note != old_pub_note)
            if content_corrected:
                dec.revision_log.append(
                    {
                        "at": utc_now_iso(),
                        "old_conclusion": old_conc,
                        "new_conclusion": new_conc,
                        "old_public_note": old_pub_note,
                        "new_public_note": new_pub_note,
                        "basis": new_basis,
                        "note": "更正已确认结果/公开备注，已自动撤回原公开授权等待重新核对",
                    }
                )

            if publish_authorized is None:
                if content_corrected or not new_confirmed or not new_conc:
                    new_publish = False
                else:
                    new_publish = dec.publish_authorized
            else:
                new_publish = bool(publish_authorized)

            if new_publish and (not new_confirmed or not new_conc):
                return _err(
                    "CANNOT_PUBLISH_UNCONFIRMED_OR_BLANK",
                    f"学号 {sid} 尚未确认非空最终结论，禁止授权对外公开。",
                )

            dec.final_conclusion = new_conc
            dec.public_note = new_pub_note
            dec.internal_note = new_int_note
            dec.result_confirmed = new_confirmed
            dec.publish_authorized = new_publish
            dec.next_round_decision = new_next
            dec.decision_basis = new_basis
            dec.adopted_source_id = new_src_id
            dec.updated_at = utc_now_iso()
            dec.stale_invalidated = False
            dec.stale_reason = ""

            self._push_result_undo()
            self._result_state = cand_rf
            self._clear_result_previews()
            self._refresh_result_dirty()
            out: dict[str, Any] = {
                "student_id": sid,
                "content_corrected": content_corrected,
                "decision": dec.to_dict(),
            }
            if include_state:
                out["state"] = self.build_view_state()
            return _ok(out)

    def preview_batch_decision(
        self,
        student_ids: list[str],
        *,
        visible_student_ids: list[str],
        action: str,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            ok_gate, reason = self._check_result_flow_gate()
            if not ok_gate:
                return _err("RESULT_FLOW_GATE_BLOCKED", reason)
            assert self._snapshot is not None and self._college_cfg is not None
            if self._result_state is None:
                self._load_result_flow_for_current_rev()
            assert self._result_state is not None

            valid_actions = {
                "adopt_source_conclusion",
                "confirm_results",
                "authorize_publish",
                "revoke_publish",
                "set_next_round",
            }
            if action not in valid_actions:
                return _err("INVALID_BATCH_ACTION", f"不支持的批量操作：{action}")

            sel_ids = [str(x).strip() for x in (student_ids or []) if str(x).strip()]
            vis_set = {str(x).strip() for x in (visible_student_ids or []) if str(x).strip()}
            if not sel_ids:
                return _err("EMPTY_SELECTION", "请先勾选至少一名学生再执行批量操作。")

            hidden_hits = [sid for sid in sel_ids if sid not in vis_set]
            if hidden_hits:
                return _err(
                    "HIDDEN_ROWS_IN_BATCH",
                    f"检测到 {len(hidden_hits)} 名选中学生不在当前筛选可见范围内，已拦截以防误改隐藏项。",
                    details={"hidden_student_ids": hidden_hits[:20]},
                )

            stu_by_id = {str(s["id"]): s for s in (self._snapshot.get("input", {}).get("students") or [])}
            assignments = (self._snapshot.get("result") or {}).get("assignments") or {}
            group_map = {str(g["id"]): g for g in (self._snapshot.get("input", {}).get("groups") or [])}
            matrix = build_result_review_matrix(
                state=self._result_state,
                students=self._snapshot["input"]["students"],
                assignments=assignments,
                student_ext=self._college_cfg.student_ext,
                major_map=self._college_cfg.major_map(),
                teacher_map=self._college_cfg.teacher_map(),
                group_map=group_map,
                group_ext=self._college_cfg.group_ext,
            )
            row_by_id = {r["student_id"]: r for r in matrix["rows"]}

            p = dict(params or {})
            target_ids: list[str] = []
            excluded: list[dict[str, Any]] = []

            if action == "adopt_source_conclusion":
                src_id = str(p.get("source_id") or "")
                src = self._result_state.get_source(src_id)
                if src is None:
                    return _err("SOURCE_NOT_FOUND", "请选择有效的来源批次")
                allow_conflict = bool(p.get("allow_conflict_override", False))
                for sid in sel_ids:
                    if sid not in stu_by_id:
                        excluded.append({"student_id": sid, "reason": "不在当前分组名单"})
                        continue
                    ent = src.entries.get(sid)
                    if ent is None:
                        excluded.append({"student_id": sid, "name": stu_by_id[sid]["name"], "reason": "该来源缺少记录"})
                        continue
                    nc = normalize_for_compare(ent.raw_conclusion)
                    if not nc:
                        excluded.append({"student_id": sid, "name": stu_by_id[sid]["name"], "reason": "该来源结论为空白"})
                        continue
                    if row_by_id[sid]["flags"]["has_source_conflict"] and not allow_conflict:
                        excluded.append({"student_id": sid, "name": stu_by_id[sid]["name"], "reason": "多来源冲突行需单独核对"})
                        continue
                    target_ids.append(sid)

            elif action == "confirm_results":
                for sid in sel_ids:
                    if sid not in stu_by_id:
                        continue
                    dec = self._result_state.decisions.get(sid) or StudentDecisionRecord(student_id=sid)
                    if not dec.final_conclusion.strip():
                        excluded.append({"student_id": sid, "name": stu_by_id[sid]["name"], "reason": "最终结论为空白，不可确认"})
                        continue
                    if row_by_id[sid]["flags"]["has_source_conflict"] and not dec.decision_basis.strip():
                        excluded.append({"student_id": sid, "name": stu_by_id[sid]["name"], "reason": "多来源冲突行未填写采用依据，请单独核对"})
                        continue
                    target_ids.append(sid)

            elif action == "authorize_publish":
                for sid in sel_ids:
                    if sid not in stu_by_id:
                        continue
                    dec = self._result_state.decisions.get(sid) or StudentDecisionRecord(student_id=sid)
                    if not dec.result_confirmed or not dec.final_conclusion.strip():
                        excluded.append({"student_id": sid, "name": stu_by_id[sid]["name"], "reason": "未确认非空结果，禁止授权公开"})
                        continue
                    if dec.stale_invalidated:
                        excluded.append({"student_id": sid, "name": stu_by_id[sid]["name"], "reason": "确认已失效，需重新核对"})
                        continue
                    target_ids.append(sid)

            elif action == "revoke_publish":
                for sid in sel_ids:
                    if sid in stu_by_id:
                        target_ids.append(sid)

            elif action == "set_next_round":
                decision_val = str(p.get("next_round_decision") or "")
                basis_val = str(p.get("decision_basis") or "").strip()
                if decision_val not in VALID_NEXT_ROUND_DECISIONS:
                    return _err("INVALID_NEXT_ROUND_DECISION", f"无效的下轮决定：{decision_val}")
                for sid in sel_ids:
                    if sid not in stu_by_id:
                        continue
                    dec = self._result_state.decisions.get(sid) or StudentDecisionRecord(student_id=sid)
                    if (
                        not dec.final_conclusion.strip()
                        and decision_val in (DECISION_PARTICIPATE, DECISION_NOT_PARTICIPATE)
                        and not (basis_val or dec.decision_basis.strip())
                    ):
                        excluded.append({"student_id": sid, "name": stu_by_id[sid]["name"], "reason": "空白结果设定去向需填写决定理由"})
                        continue
                    target_ids.append(sid)

            pid = f"BATCH-{uuid.uuid4().hex[:10]}"
            self._batch_previews.clear()
            self._batch_previews[pid] = _BatchDecisionPreview(
                preview_id=pid,
                session_token=self._session_token,
                grouping_rev=int(self._base_rev or 0),
                result_fingerprint=_result_state_fingerprint(self._result_state),
                action=action,
                params=p,
                target_ids=target_ids,
                excluded=excluded,
            )

            samples = [
                {"student_id": sid, "name": stu_by_id[sid]["name"]}
                for sid in target_ids[:5]
                if sid in stu_by_id
            ]
            return _ok(
                {
                    "preview_id": pid,
                    "action": action,
                    "selected_count": len(sel_ids),
                    "affected_count": len(target_ids),
                    "excluded_count": len(excluded),
                    "excluded": excluded[:20],
                    "samples": samples,
                    "can_apply": len(target_ids) > 0,
                }
            )

    def apply_batch_decision(self, preview_id: str) -> dict[str, Any]:
        with self._lock:
            ok_gate, reason = self._check_result_flow_gate()
            if not ok_gate:
                return _err("RESULT_FLOW_GATE_BLOCKED", reason)
            rec = self._batch_previews.get(preview_id)
            if rec is None or rec.consumed:
                return _err("PREVIEW_NOT_FOUND", "该批量操作预览已过期，请重新预览后再提交。")
            cur_rf_fp = _result_state_fingerprint(self._result_state)
            if (
                rec.session_token != self._session_token
                or rec.grouping_rev != int(self._base_rev or 0)
                or rec.result_fingerprint != cur_rf_fp
            ):
                return _err("STALE_PREVIEW", "数据状态已变化，旧批量预览已失效，请重新预览。")
            if not rec.target_ids:
                return _err("EMPTY_BATCH_TARGETS", "没有符合条件的可生效学生，未作任何修改。")

            assert self._result_state is not None
            cand_rf = deepcopy(self._result_state)
            now_iso = utc_now_iso()
            p = rec.params

            if rec.action == "adopt_source_conclusion":
                src = cand_rf.get_source(str(p.get("source_id") or ""))
                assert src is not None
                for sid in rec.target_ids:
                    ent = src.entries[sid]
                    dec = cand_rf.decisions.setdefault(sid, StudentDecisionRecord(student_id=sid))
                    new_conc = normalize_for_compare(ent.raw_conclusion)
                    if dec.result_confirmed and dec.final_conclusion != new_conc:
                        dec.revision_log.append(
                            {
                                "at": now_iso,
                                "old_conclusion": dec.final_conclusion,
                                "new_conclusion": new_conc,
                                "old_public_note": dec.public_note,
                                "new_public_note": dec.public_note,
                                "basis": f"批量采用来源：{src.source_label}",
                                "note": "更正已确认结论并自动撤回公开授权",
                            }
                        )
                        dec.publish_authorized = False
                    dec.final_conclusion = new_conc
                    dec.adopted_source_id = src.source_id
                    dec.decision_basis = str(p.get("decision_basis") or f"采用来源：{src.source_label}")
                    dec.stale_invalidated = False
                    dec.stale_reason = ""
                    dec.updated_at = now_iso

            elif rec.action == "confirm_results":
                for sid in rec.target_ids:
                    dec = cand_rf.decisions.setdefault(sid, StudentDecisionRecord(student_id=sid))
                    dec.result_confirmed = True
                    dec.stale_invalidated = False
                    dec.stale_reason = ""
                    dec.updated_at = now_iso

            elif rec.action == "authorize_publish":
                for sid in rec.target_ids:
                    dec = cand_rf.decisions.setdefault(sid, StudentDecisionRecord(student_id=sid))
                    dec.publish_authorized = True
                    dec.updated_at = now_iso

            elif rec.action == "revoke_publish":
                for sid in rec.target_ids:
                    dec = cand_rf.decisions.setdefault(sid, StudentDecisionRecord(student_id=sid))
                    dec.publish_authorized = False
                    dec.updated_at = now_iso

            elif rec.action == "set_next_round":
                decision_val = str(p.get("next_round_decision") or DECISION_PENDING)
                basis_val = str(p.get("decision_basis") or "").strip()
                for sid in rec.target_ids:
                    dec = cand_rf.decisions.setdefault(sid, StudentDecisionRecord(student_id=sid))
                    dec.next_round_decision = decision_val
                    if basis_val:
                        dec.decision_basis = basis_val
                    dec.updated_at = now_iso

            self._push_result_undo()
            self._result_state = cand_rf
            rec.consumed = True
            self._clear_result_previews()
            self._refresh_result_dirty()
            return _ok(
                {
                    "applied_count": len(rec.target_ids),
                    "excluded_count": len(rec.excluded),
                    "state": self.build_view_state(),
                }
            )

    def undo_result_draft(self) -> dict[str, Any]:
        with self._lock:
            if not self._result_undo_stack:
                return _err("NOTHING_TO_UNDO", "当前没有可撤销的结果草稿步骤")
            self._result_state = self._result_undo_stack.pop()
            self._clear_result_previews()
            self._refresh_result_dirty()
            return _ok({"state": self.build_view_state()})

    def discard_result_draft(self) -> dict[str, Any]:
        with self._lock:
            self._load_result_flow_for_current_rev()
            return _ok({"state": self.build_view_state()})

    def save_result_flow(
        self,
        *,
        note: str = "",
        _before_commit_hook: Any = None,
    ) -> dict[str, Any]:
        """将当前结果来源与教师确认草稿原子保存到 result_flow_revisions 新批次。"""
        with self._lock:
            try:
                self._check_not_writing()
            except Exception as exc:
                return _err("WRITE_IN_PROGRESS", str(exc))

            ok_gate, reason = self._check_result_flow_gate()
            if not ok_gate:
                return _err("RESULT_FLOW_GATE_BLOCKED", reason)
            assert self._project_path is not None and self._base_rev is not None
            if self._result_state is None:
                self._load_result_flow_for_current_rev()
            assert self._result_state is not None

            cand_rf = deepcopy(self._result_state)
            cand_rf.bound_grouping_rev = int(self._base_rev)
            cand_rf.bound_grouping_fingerprint = _compute_state_fingerprint(self._snapshot, self._college_cfg)
            exp_g_rev = int(self._base_rev)
            exp_b_rev = int(self._result_batch_rev)
            path = self._project_path

        try:
            saved = save_result_flow_batch(
                path,
                cand_rf,
                expected_grouping_rev=exp_g_rev,
                expected_batch_rev=exp_b_rev,
                note=note or "保存答辩结果核对与确认批次",
                _before_commit_hook=_before_commit_hook,
            )
        except LegacyProjectReadOnlyError as exc:
            return _err("LEGACY_READ_ONLY", str(exc))
        except ProjectStoreError as exc:
            return _err("RESULT_SAVE_CONFLICT", str(exc))
        except Exception as exc:
            return _err("RESULT_SAVE_FAILED", f"保存答辩结果批次失败（事务已完整回滚）：{exc}")

        with self._lock:
            info = read_result_flow_state(path, grouping_rev=exp_g_rev)
            self._result_batch_rev = int(saved["batch_rev"])
            self._result_matched_batch_rev = int(saved["batch_rev"])
            self._result_batch_sha256 = str(saved.get("payload_sha256") or info.get("payload_sha256") or "")
            self._result_batches = list(info.get("batches") or [])
            self._result_state = cand_rf
            self._result_baseline_fp = _result_state_fingerprint(self._result_state)
            self._result_dirty = False
            self._result_undo_stack.clear()
            self._clear_result_previews()
            return _ok(
                {
                    "saved": saved,
                    "state": self.build_view_state(),
                }
            )

    # ------------------------------------------------------------------
    # 三、下一轮独立子项目预览与创建（磁盘一致性双检 + 防跨阶段/双击/覆盖）
    # ------------------------------------------------------------------

    def preview_next_round_project(self, *, target_stage: str | None = None) -> dict[str, Any]:
        with self._lock:
            ok_gate, reason = self._check_result_flow_gate()
            if not ok_gate:
                return _err("RESULT_FLOW_GATE_BLOCKED", reason)
            if self._result_dirty:
                return _err(
                    "UNSAVED_RESULT_DRAFT",
                    "当前答辩结果与下轮去向决定有未保存修改，请先点击“保存结果批次”后再预览创建下一轮。",
                )
            disk_chk = self._verify_disk_state_current()
            if not disk_chk.get("ok"):
                return _err(
                    str(disk_chk.get("error_code") or "STALE_DISK_STATE"),
                    str(disk_chk.get("message") or "磁盘状态已更新，请重新载入核对后再预览下一轮。"),
                    details=disk_chk.get("details", {}),
                )

            assert self._snapshot is not None and self._college_cfg is not None and self._base_rev is not None
            cur_stage = str((self._snapshot.get("meta") or {}).get("stage") or "proposal")
            if target_stage is not None and target_stage != cur_stage:
                return _err(
                    "CROSS_STAGE_NEXT_ROUND_FORBIDDEN",
                    "禁止跨阶段创建下一轮项目（开题答辩转毕业答辩只能按需引用历史组长，不能直接按开题补答名单创建毕业答辩名单）。",
                )
            if self._result_state is None:
                self._load_result_flow_for_current_rev()
            assert self._result_state is not None

            plan = compute_next_round_plan(
                parent_snapshot=self._snapshot,
                parent_cfg=self._college_cfg,
                parent_rev=int(self._base_rev),
                result_state=self._result_state,
                result_batch_rev=int(self._result_batch_rev),
            )
            pid = f"NEXT-{uuid.uuid4().hex[:10]}"
            self._next_round_previews.clear()
            self._next_round_previews[pid] = _NextRoundPreview(
                preview_id=pid,
                session_token=self._session_token,
                project_id=str(self._project_id or ""),
                grouping_rev=int(self._base_rev),
                result_batch_rev=int(self._result_batch_rev),
                result_matched_batch_rev=int(self._result_matched_batch_rev),
                result_batch_sha256=self._result_batch_sha256,
                state_fingerprint=_compute_state_fingerprint(self._snapshot, self._college_cfg),
                result_fingerprint=_result_state_fingerprint(self._result_state),
                plan=plan,
            )
            return _ok({"preview_id": pid, "plan": plan})

    def create_next_round_project(
        self,
        preview_id: str,
        *,
        output_path: str | Path | None = None,
        title: str = "",
        group_count: int = 3,
        default_capacity: int | None = None,
        max_size_diff: int | None = 1,
        include_teacher_roster: bool = False,
        formal_teacher_ids: list[str] | None = None,
        reserve_teacher_ids: list[str] | None = None,
        chair_eligible_ids: list[str] | None = None,
        custom_teachers: list[dict[str, Any]] | None = None,
        link_parent_history: bool = True,
        note: str = "",
        _before_publish_hook: Any = None,
    ) -> dict[str, Any]:
        """确认创建独立下一轮项目：入口 + 独占发布前双重跨进程磁盘一致性终审，绝不生成过期名单子项目。"""
        with self._lock:
            if self._creating_next_round:
                return _err("CREATE_IN_PROGRESS", "正在创建下一轮项目，请勿重复点击。")
            ok_gate, reason = self._check_result_flow_gate()
            if not ok_gate:
                return _err("RESULT_FLOW_GATE_BLOCKED", reason)
            if self._result_dirty:
                return _err("UNSAVED_RESULT_DRAFT", "结果批次尚未保存，请先保存后再创建下一轮项目。")

            rec = self._next_round_previews.get(preview_id)
            if rec is None or rec.consumed:
                return _err("PREVIEW_NOT_FOUND", "该下一轮创建预览已过期或已执行，请重新预览。")

            assert self._snapshot is not None and self._college_cfg is not None and self._project_path is not None
            cur_fp = _compute_state_fingerprint(self._snapshot, self._college_cfg)
            cur_rf_fp = _result_state_fingerprint(self._result_state)
            if (
                rec.session_token != self._session_token
                or rec.project_id != str(self._project_id or "")
                or rec.grouping_rev != int(self._base_rev or 0)
                or rec.result_batch_rev != int(self._result_batch_rev)
                or rec.result_matched_batch_rev != int(self._result_matched_batch_rev)
                or rec.result_batch_sha256 != self._result_batch_sha256
                or rec.state_fingerprint != cur_fp
                or rec.result_fingerprint != cur_rf_fp
            ):
                return _err("STALE_PREVIEW", "父项目分组或结果确认状态已变化，旧预览已失效，请重新预览。")

            # 入口核对磁盘真实最新状态（跨窗口/跨进程保护）
            disk_chk = self._verify_disk_state_current()
            if not disk_chk.get("ok"):
                return _err(
                    str(disk_chk.get("error_code") or "STALE_DISK_STATE"),
                    str(disk_chk.get("message") or "父项目磁盘版本或结果批次已更新，禁止使用过期预览创建子项目。"),
                    details=disk_chk.get("details", {}),
                )

            plan = rec.plan
            if not plan.get("can_create"):
                first_blk = (plan.get("blockers") or [{}])[0]
                return _err(
                    str(first_blk.get("code") or "NEXT_ROUND_BLOCKED"),
                    str(first_blk.get("message") or "当前不满足创建下一轮项目的条件。"),
                    details={"blockers": plan.get("blockers", []), "counts": plan.get("counts", {})},
                )

            parent_path = self._project_path
            parent_pid = str(self._project_id or "")
            parent_rev = int(self._base_rev or 0)
            parent_batch_rev = int(self._result_batch_rev)
            parent_batch_sha = self._result_batch_sha256
            participant_ids = [str(p["student_id"]) for p in (plan.get("participants") or [])]
            default_title = str(plan.get("default_title") or "下一轮答辩")

            if output_path is None:
                if self._dialog_provider is None:
                    return _err("NO_DIALOG", "未指定新项目保存路径")
                chosen = self._dialog_provider.choose_save_defense_path(
                    f"{sanitize_filename_part(title or default_title)}.defense"
                )
                if not chosen:
                    return _ok({"cancelled": True})
                out_p = Path(chosen)
            else:
                out_p = Path(output_path)

            if out_p.exists():
                return _err("PATH_EXISTS", f"目标项目文件已存在，拒绝覆盖：{out_p}")

            self._creating_next_round = True

        try:
            created = build_and_create_next_round_project(
                parent_path=parent_path,
                parent_rev=parent_rev,
                parent_result_batch_rev=parent_batch_rev,
                participant_ids=participant_ids,
                output_path=out_p,
                title=title or default_title,
                group_count=int(group_count),
                default_capacity=default_capacity,
                max_size_diff=max_size_diff,
                include_teacher_roster=bool(include_teacher_roster),
                formal_teacher_ids=formal_teacher_ids,
                reserve_teacher_ids=reserve_teacher_ids,
                chair_eligible_ids=chair_eligible_ids,
                custom_teachers=custom_teachers,
                link_parent_history=bool(link_parent_history),
                note=note,
                expected_parent_project_id=parent_pid,
                expected_parent_batch_sha256=parent_batch_sha,
                _before_publish_hook=_before_publish_hook,
            )
        except StaleDiskStateError as exc:
            with self._lock:
                self._creating_next_round = False
            return _err("STALE_DISK_STATE", str(exc))
        except PathExistsError as exc:
            with self._lock:
                self._creating_next_round = False
            return _err("PATH_EXISTS", str(exc))
        except Exception as exc:
            with self._lock:
                self._creating_next_round = False
            return _err("NEXT_ROUND_CREATE_FAILED", f"创建下一轮项目失败（父项目未受影响，可重试）：{exc}")

        with self._lock:
            self._creating_next_round = False
            rec.consumed = True
            if self._result_state is not None:
                self._result_state.created_children.append(
                    ChildProjectRecord(
                        child_project_id=created["child_project_id"],
                        child_title=created["child_title"],
                        child_path=created["child_path"],
                        cohort=created["cohort"],
                        stage=created["stage"],
                        round_num=created["round"],
                        parent_grouping_rev=parent_rev,
                        parent_result_batch_rev=parent_batch_rev,
                        student_count=created["student_count"],
                        student_ids=participant_ids,
                    )
                )
            return _ok({**created, "state": self.build_view_state()})

    # ------------------------------------------------------------------
    # 四、接通第六轮 student8 / advisor7 / advisor8 获准结果导出与回读
    #     （零 result_records 旁路 + 隐藏临时目录 + 发布前跨进程终审）
    # ------------------------------------------------------------------

    def preview_export_summary(
        self,
        templates: list[str] | None = None,
        *,
        allow_partial_publish: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            can_pkg, block_reason = self._check_college_export_gate()
            if not can_pkg:
                return _err("EXPORT_GATE_BLOCKED", block_reason)
            disk_chk = self._verify_disk_state_current()
            if not disk_chk.get("ok"):
                return _err(
                    str(disk_chk.get("error_code") or "STALE_DISK_STATE"),
                    str(disk_chk.get("message") or "磁盘项目或结果批次已更新，请重新载入核对后再导出。"),
                    details=disk_chk.get("details", {}),
                )
            assert self._snapshot is not None and self._college_cfg is not None
            selected = list(templates or [])
            has_result_tpl = any(t in RESULT_EXPORT_TEMPLATES for t in selected)
            students = self._snapshot.get("input", {}).get("students") or []
            rf = disk_chk.get("disk_result_state") or self._result_state
            confirmed_cnt = 0
            authorized_cnt = 0
            unauth_cnt = 0
            stale_cnt = 0
            if rf is not None:
                for s in students:
                    d = rf.decisions.get(str(s["id"]))
                    if d and d.stale_invalidated:
                        stale_cnt += 1
                    if d and d.result_confirmed:
                        confirmed_cnt += 1
                    if d and d.result_confirmed and d.publish_authorized and d.final_conclusion.strip():
                        authorized_cnt += 1
                    else:
                        unauth_cnt += 1
            else:
                unauth_cnt = len(students)

            publish_block = ""
            if has_result_tpl:
                if self._result_dirty:
                    publish_block = "当前结果确认草稿尚未保存为正式批次，请先保存结果批次后再导出结果表。"
                elif stale_cnt > 0:
                    publish_block = f"有 {stale_cnt} 名学生的确认已失效，请重新核对并保存后再导出结果表。"
                elif authorized_cnt == 0:
                    publish_block = "当前没有任何学生获得“允许公开”授权，禁止导出对外结果材料。"
                elif not allow_partial_publish and unauth_cnt > 0:
                    publish_block = f"仍有 {unauth_cnt} 名学生未确认结果或未获公开授权（全量发布默认要求全员确认并授权）。"

            return _ok(
                {
                    "grouping_rev": int(self._base_rev or 0),
                    "result_batch_rev": int(self._result_batch_rev),
                    "total_students": len(students),
                    "confirmed_count": confirmed_cnt,
                    "publish_authorized_count": authorized_cnt,
                    "unauthorized_count": unauth_cnt,
                    "has_result_templates": has_result_tpl,
                    "can_export": not bool(publish_block),
                    "block_reason": publish_block,
                    "templates": [
                        {
                            "key": k,
                            "label": EXPORT_TEMPLATE_CATALOG[k]["label"],
                            "audience": EXPORT_TEMPLATE_CATALOG[k]["audience"],
                            "is_result_template": k in RESULT_EXPORT_TEMPLATES,
                        }
                        for k in selected
                        if k in EXPORT_TEMPLATE_CATALOG
                    ],
                }
            )

    def _build_authorized_result_records_from_disk(
        self,
        *,
        disk_rf: ResultFlowState | None,
        has_result_templates: bool,
        allow_partial_publish: bool,
    ) -> tuple[bool, str, dict[str, dict[str, str]], list[str]]:
        """仅基于磁盘核验通过的结果批次构建白名单对外结果，物理排除未授权项与全部内部备注。"""
        assert self._snapshot is not None
        students = self._snapshot.get("input", {}).get("students") or []

        forbidden: list[str] = []
        authorized_map: dict[str, dict[str, str]] = {}

        if disk_rf is not None:
            for s in students:
                sid = str(s["id"])
                dec = disk_rf.decisions.get(sid)
                if dec is not None:
                    if dec.internal_note.strip():
                        forbidden.append(dec.internal_note.strip())
                    if (
                        dec.result_confirmed
                        and dec.publish_authorized
                        and dec.final_conclusion.strip()
                        and not dec.stale_invalidated
                    ):
                        authorized_map[sid] = {
                            "result": dec.final_conclusion.strip(),
                            "note": dec.public_note.strip(),
                        }

        if not has_result_templates:
            return True, "", {}, forbidden

        if self._result_dirty:
            return False, "当前答辩结果确认存在未保存草稿，请先保存结果批次后再导出结果材料。", {}, forbidden
        if disk_rf is None or self._result_matched_batch_rev <= 0:
            return False, "当前分组版本尚未保存任何答辩结果批次，禁止导出含结果材料。", {}, forbidden

        stale_cnt = sum(
            1
            for s in students
            if (disk_rf.decisions.get(str(s["id"])) and disk_rf.decisions[str(s["id"])].stale_invalidated)
        )
        if stale_cnt > 0:
            return False, f"有 {stale_cnt} 名学生的确认已因分组或来源变动失效，禁止导出过期结果材料。", {}, forbidden

        if not authorized_map:
            return False, "当前没有任何学生同时满足“已确认非空结论”且“已获公开授权”，禁止导出对外结果材料。", {}, forbidden

        unauth_cnt = len(students) - len(authorized_map)
        if not allow_partial_publish and unauth_cnt > 0:
            return (
                False,
                f"保守默认门禁：仍有 {unauth_cnt} 名学生未确认结果或未获公开授权（含空白结果），全量发布前请先完成核对与授权。",
                {},
                forbidden,
            )

        return True, "", authorized_map, forbidden

    def export_college_materials(
        self,
        *,
        output_dir: str | Path | None = None,
        templates: list[str] | None = None,
        style_mode: str = "college",
        scope: str = "all",
        group_id: str | None = None,
        page_break_by_group: bool = True,
        split_long_groups: bool = False,
        max_rows_per_page: int = 36,
        include_reserve_teachers: bool = True,
        student_edition_include_advisor: bool = True,
        panel_edition_include_advisor: bool = True,
        panel_edition_include_student_id: bool = True,
        result_records: dict[str, dict[str, str]] | None = None,
        allow_partial_publish: bool = False,
        _before_publish_hook: Any = None,
    ) -> dict[str, Any]:
        """导出分组/签到/已获准结果材料：
        1. 严禁调用方传入 result_records 绕过公开授权（CALLER_RESULT_RECORDS_FORBIDDEN）；
        2. 入口 + 发布前双重跨进程磁盘一致性校验（STALE_DISK_STATE）；
        3. 先在同级隐藏临时目录生成并独立回读核验，终审通过后再原子发布到最终目录，失败零成品遗留。
        """
        # P0 四硬门禁：生产控制器绝对禁止外部直接传入 result_records
        if result_records is not None:
            return _err(
                "CALLER_RESULT_RECORDS_FORBIDDEN",
                "生产导出接口禁止外部直接传入 result_records 绕过公开授权检查；结果类导出仅允许读取已落盘并获授权的结果批次。",
            )

        with self._lock:
            can_pkg, block_reason = self._check_college_export_gate()
            if not can_pkg:
                return _err("EXPORT_GATE_BLOCKED", block_reason)
            assert self._snapshot is not None and self._college_cfg is not None and self._base_rev is not None
            assert self._project_path is not None

            # P0 一入口核验：直接从磁盘验证版本与最新结果批次
            disk_chk = self._verify_disk_state_current()
            if not disk_chk.get("ok"):
                return _err(
                    str(disk_chk.get("error_code") or "STALE_DISK_STATE"),
                    str(disk_chk.get("message") or "磁盘项目或结果授权状态已被其他窗口更新，已拦截导出。请先重新载入核对。"),
                    details=disk_chk.get("details", {}),
                )

            selected_tpls = list(templates) if templates else []
            has_result_tpl = any(t in RESULT_EXPORT_TEMPLATES for t in selected_tpls)
            ok_pub, pub_reason, effective_results, forbidden_texts = (
                self._build_authorized_result_records_from_disk(
                    disk_rf=disk_chk.get("disk_result_state"),
                    has_result_templates=has_result_tpl,
                    allow_partial_publish=bool(allow_partial_publish),
                )
            )
            if not ok_pub:
                return _err("RESULT_PUBLISH_BLOCKED", pub_reason)

            frozen_snap = deepcopy(self._snapshot)
            frozen_cfg = deepcopy(self._college_cfg)
            saved_rev = int(self._base_rev)
            exp_pid = str(self._project_id or "")
            exp_batch_rev = int(self._result_batch_rev)
            exp_matched_batch = int(self._result_matched_batch_rev)
            exp_batch_sha = self._result_batch_sha256
            project_path = self._project_path
            meta = frozen_snap["meta"]

        target_dir: Path
        if output_dir is None:
            if self._dialog_provider is None:
                return _err("NO_DIALOG", "未指定导出目录")
            chooser = getattr(self._dialog_provider, "choose_export_directory", None)
            if chooser is None:
                return _err("NO_DIALOG", "当前环境不支持选择导出目录")
            parent_dir = chooser()
            if not parent_dir:
                return _ok({"cancelled": True})
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            folder_name = sanitize_filename_part(
                f"{meta.get('cohort', 2026)}届_{meta.get('title', '答辩材料')}_v{saved_rev}_{ts}"
            )
            target_dir = Path(parent_dir) / folder_name
        else:
            target_dir = Path(output_dir)

        # 检查目标目录防覆盖（空目录允许原子填充，非空或已存在文件直接拦截）
        target_existed_empty = False
        if target_dir.exists():
            if target_dir.is_file():
                return _err("PATH_EXISTS", f"目标路径已是已存在文件，拒绝覆盖：{target_dir}")
            if any(target_dir.iterdir()):
                return _err(
                    "EXPORT_DIR_NOT_EMPTY",
                    f"目标导出目录非空，为防止覆盖历史分发文件已拦截，请选择全新空目录：{target_dir}",
                )
            target_existed_empty = True

        opts = ExportOptions(
            templates=selected_tpls,
            style_mode=style_mode,
            scope=scope,
            group_id=group_id,
            page_break_by_group=bool(page_break_by_group),
            split_long_groups=bool(split_long_groups),
            max_rows_per_page=int(max_rows_per_page),
            include_reserve_teachers=bool(include_reserve_teachers),
            student_edition_include_advisor=bool(student_edition_include_advisor),
            panel_edition_include_advisor=bool(panel_edition_include_advisor),
            panel_edition_include_student_id=bool(panel_edition_include_student_id),
            result_records=effective_results,
        )

        # 先在同级隐藏临时目录中生成全部文件并完成独立回读核验（终审通过前目标目录零成品！）
        staging_dir: Path | None = None
        try:
            target_dir.parent.mkdir(parents=True, exist_ok=True)
            staging_dir = target_dir.parent / f".export_staging_{uuid.uuid4().hex[:10]}"
            exp_res = export_college_package(
                snapshot=frozen_snap,
                college_cfg=frozen_cfg,
                saved_rev=saved_rev,
                audit_verified=True,
                output_dir=staging_dir,
                options=opts,
            )
            if not exp_res.get("ok"):
                return _err(
                    str(exp_res.get("error_code") or "EXPORT_FAILED"),
                    str(exp_res.get("message") or "导出失败"),
                )

            ver_res = verify_exported_package(
                exp_res,
                snapshot=frozen_snap,
                college_cfg=frozen_cfg,
                options=opts,
                write_report_files=True,
                forbidden_texts=forbidden_texts,
            )

            # 发布前钩子（供测试模拟目录选择/生成期间其他窗口或进程并发修改磁盘）
            if _before_publish_hook is not None:
                _before_publish_hook()

            # 跨进程互斥锁下做发布前最终磁盘一致性终审 + 原子发布到最终目录
            with project_cross_process_lock(project_path):
                final_chk = verify_disk_consistency(
                    project_path,
                    expected_project_id=exp_pid,
                    expected_grouping_rev=saved_rev,
                    expected_batch_rev=exp_batch_rev,
                    expected_matched_batch_rev=exp_matched_batch,
                    expected_batch_sha256=exp_batch_sha,
                )
                if not final_chk.get("ok"):
                    return _err(
                        str(final_chk.get("error_code") or "STALE_DISK_STATE"),
                        str(
                            final_chk.get("message")
                            or "导出发布前检测到磁盘版本或结果授权已被其他窗口修改，已中止发布并清理临时文件。"
                        ),
                        details=final_chk.get("details", {}),
                    )

                if target_dir.exists():
                    if target_dir.is_file() or any(target_dir.iterdir()):
                        return _err("EXPORT_DIR_NOT_EMPTY", f"发布前目标目录已非空，拒绝覆盖：{target_dir}")
                    if target_existed_empty:
                        target_dir.rmdir()

                os.rename(str(staging_dir), str(target_dir))
                staging_dir = None  # 已原子发布，不再删除
        except PermissionError as exc:
            return _err(
                "EXPORT_PERMISSION_DENIED",
                f"目标导出目录无写权限（未生成半套成品，原项目与工作区未受影响），请更换目录重试：{exc}",
            )
        except OSError as exc:
            return _err(
                "EXPORT_IO_ERROR",
                f"导出写入中断或磁盘异常（已清理临时文件，原项目与工作区未受影响）：{exc}",
            )
        finally:
            if staging_dir is not None and staging_dir.exists():
                shutil.rmtree(staging_dir, ignore_errors=True)

        # 将返回元数据中的路径映射为已原子发布的最终目录路径
        exp_res["output_dir"] = str(target_dir)
        for f_item in exp_res.get("files", []):
            f_item["path"] = str(target_dir / Path(f_item["path"]).name)
        ver_res["output_dir"] = str(target_dir)
        for fr in ver_res.get("file_reports", []):
            if fr.get("path"):
                fr["path"] = str(target_dir / Path(fr["path"]).name)
        if ver_res.get("report_json_path"):
            ver_res["report_json_path"] = str(target_dir / Path(ver_res["report_json_path"]).name)
        if ver_res.get("report_txt_path"):
            ver_res["report_txt_path"] = str(target_dir / Path(ver_res["report_txt_path"]).name)

        bundle = {
            "export": exp_res,
            "verification": ver_res,
            "result_batch_rev": exp_batch_rev if has_result_tpl else 0,
            "authorized_result_count": len(effective_results) if has_result_tpl else 0,
        }
        with self._lock:
            self._last_export_bundle = bundle
            for f_item in exp_res.get("files", []):
                self._allowed_preview_files.add(str(Path(f_item["path"]).resolve()))
        return _ok(bundle)

    # ------------------------------------------------------------------
    # 五、视图状态聚合（低密度摘要给主界面，按需明细给结果核对页）
    # ------------------------------------------------------------------

    def build_view_state(self) -> dict[str, Any]:
        state = super().build_view_state()
        if state.get("is_open") and not self._is_legacy and self._college_cfg is not None:
            ok_gate, gate_reason = self._check_result_flow_gate()
            if self._result_state is None:
                self._load_result_flow_for_current_rev()
            rf = self._result_state
            students = (self._snapshot.get("input", {}).get("students") or []) if self._snapshot else []
            assignments = ((self._snapshot.get("result") or {}).get("assignments") or {}) if self._snapshot else {}
            group_map = (
                {str(g["id"]): g for g in (self._snapshot.get("input", {}).get("groups") or [])}
                if self._snapshot
                else {}
            )
            matrix = (
                build_result_review_matrix(
                    state=rf,
                    students=students,
                    assignments=assignments,
                    student_ext=self._college_cfg.student_ext,
                    major_map=self._college_cfg.major_map(),
                    teacher_map=self._college_cfg.teacher_map(),
                    group_map=group_map,
                    group_ext=self._college_cfg.group_ext,
                )
                if rf is not None
                else None
            )
            state["status"]["has_unsaved_result_draft"] = bool(self._result_dirty)
            if self._result_dirty:
                state["status"]["can_close_without_prompt"] = False
            state["round7"] = {
                "available": ok_gate,
                "gate_reason": gate_reason,
                "grouping_rev": int(self._base_rev or 0),
                "batch_rev": int(self._result_batch_rev),
                "matched_batch_rev": int(self._result_matched_batch_rev),
                "batches": list(self._result_batches),
                "dirty": bool(self._result_dirty),
                "undo_count": len(self._result_undo_stack),
                "counts": matrix["counts"] if matrix else None,
                "sources": matrix["sources"] if matrix else [],
                "pairwise_diffs": matrix["pairwise_diffs"] if matrix else [],
                "created_children": [c.to_dict() for c in rf.created_children] if rf else [],
                "lineage": deepcopy(self._college_cfg.lineage),
                "child_parent_diff": deepcopy(self._child_parent_diff_info),
            }
        else:
            if state.get("status") is not None:
                state["status"]["has_unsaved_result_draft"] = False
            state["round7"] = None
        return state
