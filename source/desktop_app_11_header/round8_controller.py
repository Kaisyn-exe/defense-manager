"""第八轮（ROUND-08）完整桌面业务控制器：
历届项目管理、归档只读保护、完整交接、仅交规则、换机恢复与新一届启用。

严格继承 Round7DesktopController，100% 保留前七轮已验收的全部功能、
成绩公开授权门禁、未保存草稿保护、原子事务恢复与跨窗口/跨进程一致性校验。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .archive_handover.handover import (
    PRIVACY_NOTICE_TEXT,
    export_handover_bundle,
    preview_handover_restore,
    restore_handover_bundle,
    verify_handover_bundle,
)
from .archive_handover.next_cohort import (
    create_new_cohort_project,
    preview_new_cohort_plan,
)
from .archive_handover.registry import (
    ArchiveProjectRegistry,
    inspect_defense_file_summary,
    scan_directory_for_defense_files,
)
from .archive_handover.rules_bundle import (
    create_project_from_rules_bundle,
    export_rules_bundle,
    preview_rules_bundle_from_project,
    validate_and_load_rules_bundle,
)
from .bridge import _err, _map_store_error, _ok
from .college_rules.storage import read_college_revision
from .results_flow.next_round import inspect_child_parent_diff
from .results_flow.storage import project_cross_process_lock
from .round7_controller import Round7DesktopController


class Round8DesktopController(Round7DesktopController):
    """第八轮完整桌面业务控制器。"""

    def __init__(
        self,
        dialog_provider: Any = None,
        *,
        registry_path: str | Path | None = None,
    ) -> None:
        super().__init__(dialog_provider=dialog_provider)
        self._registry = ArchiveProjectRegistry(registry_path=registry_path)
        self._is_archived_readonly: bool = False

    @property
    def registry(self) -> ArchiveProjectRegistry:
        return self._registry

    # ------------------------------------------------------------------
    # 归档默认只读保护（实时重查最新索引 + 跨进程锁串行协调；旧格式始终只读）
    # ------------------------------------------------------------------

    def _sync_archived_flag(self) -> None:
        if not self._is_open or self._project_path is None:
            self._is_archived_readonly = False
            return
        self._is_archived_readonly = self._registry.is_path_archived(self._project_path)

    def _check_not_archived_readonly(self, action_label: str = "修改或保存") -> dict[str, Any] | None:
        # 绝不将内存缓存作为唯一依据：每次写入前均实时重查最新本机索引中的归档状态
        self._sync_archived_flag()
        if self._is_archived_readonly:
            return _err(
                "PROJECT_ARCHIVED_READ_ONLY",
                f"当前项目在本机已标记为“归档只读”，禁止直接{action_label}。如需编辑，请先在“历届项目”中明确解除归档（历史记录仍可随时查看）。",
            )
        return None

    def _compute_child_parent_diff(self, child_path: Path) -> dict[str, Any]:
        """按 project_id 优先解析当前恢复集及本机已登记的有效父项目，再核对版本与结果批次差异。

        绝不盲信创建时记录的旧电脑绝对路径，绝不按文件名或修改时间猜测多候选/分叉父项目。
        """
        c_path = Path(child_path).resolve()
        child_loaded = read_college_revision(c_path)
        child_cfg = child_loaded.get("college_config")
        lineage = child_cfg.lineage if child_cfg else None
        if not lineage:
            return {"has_lineage": False, "has_parent_diff": False, "message": "该项目无父项目关联记录。"}

        expected_pid = str(lineage.get("parent_project_id") or "").strip()
        if not expected_pid:
            return inspect_child_parent_diff(c_path)

        # 1) 在本机索引中按 project_id 精确查找所有在线候选（ok / forked）
        listed = self._registry.list_projects(include_archived=True)
        all_items = listed.get("items") or []
        same_pid_online = [
            it
            for it in all_items
            if str(it.get("project_id") or "") == expected_pid
            and str(it.get("status") or "") in ("ok", "forked")
        ]
        # 去重规范路径
        unique_online: dict[str, dict[str, Any]] = {}
        for it in same_pid_online:
            try:
                rp = str(Path(str(it["path"])).resolve())
            except OSError:
                rp = str(it.get("path") or "")
            if rp and rp not in unique_online:
                unique_online[rp] = it

        if unique_online:
            online_list = list(unique_online.values())
            if any(str(it.get("status") or "") == "forked" for it in online_list):
                return inspect_child_parent_diff(
                    c_path,
                    parent_resolution_status="forked",
                    parent_resolution_message=(
                        f"本机存在多个同编号父项目（{expected_pid[:8]}…）且已发生内容分叉，"
                        "系统拒绝按修改时间猜测，请先在“历届项目”中人工核对选用。"
                    ),
                    candidate_paths=list(unique_online.keys()),
                )
            if len(online_list) > 1:
                return inspect_child_parent_diff(
                    c_path,
                    parent_resolution_status="ambiguous_candidates",
                    parent_resolution_message=(
                        f"本机同时登记了 {len(online_list)} 份同编号父项目副本（{expected_pid[:8]}…），"
                        "系统不按时间猜测，请在“历届项目”中明确保留主工作副本。"
                    ),
                    candidate_paths=list(unique_online.keys()),
                )
            # 唯一有效已登记父项目：明确传入其路径进行版本与批次差异核验
            resolved_parent = Path(next(iter(unique_online.keys())))
            return inspect_child_parent_diff(c_path, parent_path=resolved_parent)

        # 2) 本机索引无匹配时，先检查子项目同目录（当前恢复集目录）是否存在 <parent_project_id>.defense
        sibling_by_id = c_path.parent / f"{expected_pid}.defense"
        if sibling_by_id.is_file():
            sib_info = inspect_defense_file_summary(sibling_by_id)
            if sib_info.get("ok") and str(sib_info.get("project_id") or "") == expected_pid:
                return inspect_child_parent_diff(c_path, parent_path=sibling_by_id)

        # 3) 判断是否处于已登记/已换机目录（如仅恢复子项目 B 到新目录，则绝不偷读旧电脑路径上的 A）
        child_registered = any(
            str(Path(str(it.get("path") or "")).resolve()) == str(c_path)
            for it in all_items
            if it.get("path")
        )
        old_parent_raw = str(lineage.get("parent_path") or "").strip()
        old_parent_path = Path(old_parent_raw) if old_parent_raw else None
        same_dir_as_old = False
        if old_parent_path is not None:
            try:
                same_dir_as_old = old_parent_path.resolve().parent == c_path.parent
            except OSError:
                same_dir_as_old = False

        if child_registered and not same_dir_as_old:
            return inspect_child_parent_diff(
                c_path,
                parent_resolution_status="missing",
                parent_resolution_message=(
                    f"父项目（{expected_pid[:8]}…）未在当前本机历届列表或恢复目录中登记，"
                    "子项目独立运行不受影响；如需比对父项目最新更新，请先一并恢复或登记父项目。"
                ),
            )

        # 4) 未换机同目录打开（兼容第 7 轮直接打开场景）：回退检查原记录路径，并由 inspect_child_parent_diff 严验 project_id
        if old_parent_path is not None and old_parent_path.is_file():
            return inspect_child_parent_diff(c_path, parent_path=old_parent_path)

        return inspect_child_parent_diff(
            c_path,
            parent_resolution_status="missing",
            parent_resolution_message="原父项目文件当前不可访问，子项目独立运行不受影响。",
        )

    def open_project_path(
        self,
        path: str | Path,
        *,
        rev: int | None = None,
        force: bool = False,
        discard_result_draft: bool = False,
    ) -> dict[str, Any]:
        res = super().open_project_path(
            path,
            rev=rev,
            force=force,
            discard_result_draft=discard_result_draft,
        )
        if res.get("ok"):
            with self._lock:
                self._sync_archived_flag()
            res["state"] = self.build_view_state()
        return res

    def close_project(
        self,
        *,
        force: bool = False,
        discard_result_draft: bool = False,
    ) -> dict[str, Any]:
        res = super().close_project(force=force, discard_result_draft=discard_result_draft)
        if res.get("ok"):
            with self._lock:
                self._is_archived_readonly = False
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
            p = self._project_path
            blk = self._check_not_archived_readonly("保存新版本")
            if blk is not None:
                return blk

        def _do_save() -> dict[str, Any]:
            with self._lock:
                blk2 = self._check_not_archived_readonly("保存新版本")
                if blk2 is not None:
                    return blk2
            return super(Round8DesktopController, self).save_revision(
                note=note,
                target_path=target_path,
                discard_result_draft=discard_result_draft,
            )

        if p is not None:
            with project_cross_process_lock(p):
                res = _do_save()
        else:
            res = _do_save()

        if res.get("ok") and self._project_path is not None:
            # 若该项目已登记在本机历届列表中，自动刷新最新版本号与时间摘要
            if self._registry.find_entry_by_path(self._project_path) is not None:
                self._registry.register_project(self._project_path)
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
        with self._lock:
            p = self._project_path
            blk = self._check_not_archived_readonly("恢复历史版本")
            if blk is not None:
                return blk

        def _do_restore() -> dict[str, Any]:
            with self._lock:
                blk2 = self._check_not_archived_readonly("恢复历史版本")
                if blk2 is not None:
                    return blk2
            return super(Round8DesktopController, self).restore_revision(
                source_rev,
                force=force,
                discard_result_draft=discard_result_draft,
                _before_commit_hook=_before_commit_hook,
            )

        if p is not None:
            with project_cross_process_lock(p):
                res = _do_restore()
        else:
            res = _do_restore()

        if res.get("ok") and self._project_path is not None:
            if self._registry.find_entry_by_path(self._project_path) is not None:
                self._registry.register_project(self._project_path)
            res["state"] = self.build_view_state()
        return res

    def save_result_flow(
        self,
        *,
        note: str = "",
        _before_commit_hook: Any = None,
    ) -> dict[str, Any]:
        with self._lock:
            p = self._project_path
            blk = self._check_not_archived_readonly("保存答辩结果批次")
            if blk is not None:
                return blk

        def _do_save_rf() -> dict[str, Any]:
            with self._lock:
                blk2 = self._check_not_archived_readonly("保存答辩结果批次")
                if blk2 is not None:
                    return blk2
            return super(Round8DesktopController, self).save_result_flow(
                note=note,
                _before_commit_hook=_before_commit_hook,
            )

        if p is not None:
            with project_cross_process_lock(p):
                res = _do_save_rf()
        else:
            res = _do_save_rf()

        if res.get("ok") and self._project_path is not None:
            if self._registry.find_entry_by_path(self._project_path) is not None:
                self._registry.register_project(self._project_path)
            res["state"] = self.build_view_state()
        return res

    def update_student_decision(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        with self._lock:
            blk = self._check_not_archived_readonly("编辑答辩结果决定")
            if blk is not None:
                return blk
        return super().update_student_decision(*args, **kwargs)

    def confirm_manual_preview(self, preview_id: str) -> dict[str, Any]:
        with self._lock:
            blk = self._check_not_archived_readonly("应用手动调组")
            if blk is not None:
                return blk
        return super().confirm_manual_preview(preview_id)

    def apply_import_preview(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        with self._lock:
            blk = self._check_not_archived_readonly("导入表格修改项目")
            if blk is not None:
                return blk
        return super().apply_import_preview(*args, **kwargs)

    def set_student_lock_manual(self, student_id: str, locked: bool) -> dict[str, Any]:
        with self._lock:
            blk = self._check_not_archived_readonly("调整学生锁定状态")
            if blk is not None:
                return blk
        return super().set_student_lock_manual(student_id, locked)

    def upsert_major(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            blk = self._check_not_archived_readonly("编辑专业目录")
            if blk is not None:
                return blk
        return super().upsert_major(payload)

    def set_major_relation(self, source_major_id: str, target_major_id: str, mode: str) -> dict[str, Any]:
        with self._lock:
            blk = self._check_not_archived_readonly("修改专业替代关系")
            if blk is not None:
                return blk
        return super().set_major_relation(source_major_id=source_major_id, target_major_id=target_major_id, mode=mode)

    def toggle_major_enabled(self, major_id: str, enabled: bool) -> dict[str, Any]:
        with self._lock:
            blk = self._check_not_archived_readonly("启用或停用专业")
            if blk is not None:
                return blk
        return super().toggle_major_enabled(major_id, enabled)

    def upsert_teacher(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            blk = self._check_not_archived_readonly("修改教师档案")
            if blk is not None:
                return blk
        return super().upsert_teacher(payload)

    def delete_teacher(self, teacher_id: str) -> dict[str, Any]:
        with self._lock:
            blk = self._check_not_archived_readonly("删除教师")
            if blk is not None:
                return blk
        return super().delete_teacher(teacher_id)

    def import_teachers_paste(
        self,
        raw_text: str,
        replace_existing: bool = False,
        confirm_updates: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            blk = self._check_not_archived_readonly("批量录入教师")
            if blk is not None:
                return blk
        return super().import_teachers_paste(
            raw_text,
            replace_existing=replace_existing,
            confirm_updates=confirm_updates,
        )

    def import_students_paste(self, raw_text: str, replace_existing: bool = False) -> dict[str, Any]:
        with self._lock:
            blk = self._check_not_archived_readonly("批量录入学生")
            if blk is not None:
                return blk
        return super().import_students_paste(raw_text, replace_existing=replace_existing)

    def upsert_constraint(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            blk = self._check_not_archived_readonly("修改教师特殊限制")
            if blk is not None:
                return blk
        return super().upsert_constraint(payload)

    def delete_constraint(self, constraint_id: str) -> dict[str, Any]:
        with self._lock:
            blk = self._check_not_archived_readonly("删除教师特殊限制")
            if blk is not None:
                return blk
        return super().delete_constraint(constraint_id)

    def update_group_staff(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        with self._lock:
            blk = self._check_not_archived_readonly("修改分组秘书或助理")
            if blk is not None:
                return blk
        return super().update_group_staff(*args, **kwargs)

    def update_rule_settings(self, max_size_diff: Any) -> dict[str, Any]:
        with self._lock:
            blk = self._check_not_archived_readonly("修改人数差规则")
            if blk is not None:
                return blk
        return super().update_rule_settings(max_size_diff=max_size_diff)

    def clear_result_to_draft(self) -> dict[str, Any]:
        with self._lock:
            blk = self._check_not_archived_readonly("清空分组结果")
            if blk is not None:
                return blk
        return super().clear_result_to_draft()

    def apply_trial(self, trial_id: str) -> dict[str, Any]:
        with self._lock:
            blk = self._check_not_archived_readonly("应用自动排组结果")
            if blk is not None:
                return blk
        return super().apply_trial(trial_id)

    def apply_result_import_preview(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        with self._lock:
            blk = self._check_not_archived_readonly("导入答辩结果")
            if blk is not None:
                return blk
        return super().apply_result_import_preview(*args, **kwargs)

    def add_manual_result_entry(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        with self._lock:
            blk = self._check_not_archived_readonly("手工录入答辩结果")
            if blk is not None:
                return blk
        return super().add_manual_result_entry(*args, **kwargs)

    def apply_batch_decision(self, preview_id: str) -> dict[str, Any]:
        with self._lock:
            blk = self._check_not_archived_readonly("批量更新答辩结论")
            if blk is not None:
                return blk
        return super().apply_batch_decision(preview_id)

    def save_as_college_project(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        res = super().save_as_college_project(*args, **kwargs)
        if res.get("ok"):
            with self._lock:
                self._sync_archived_flag()
            res["state"] = self.build_view_state()
        return res

    # ------------------------------------------------------------------
    # P0 A：历届项目登记、文件夹扫描预览、筛选、归档、移出与重定位
    # ------------------------------------------------------------------

    def list_archive_projects(
        self,
        *,
        cohort: int | None = None,
        stage: str | None = None,
        round_num: int | None = None,
        query: str = "",
        include_archived: bool = True,
    ) -> dict[str, Any]:
        return self._registry.list_projects(
            cohort=cohort,
            stage=stage,
            round_num=round_num,
            query=query,
            include_archived=include_archived,
        )

    def register_current_project(self) -> dict[str, Any]:
        with self._lock:
            if not self._is_open or self._project_path is None or self._is_draft:
                return _err("PROJECT_NOT_SAVED", "当前项目尚未保存为正式 .defense 文件，请先保存后再登记到历届项目。")
            p = self._project_path
        res = self._registry.register_project(p)
        if not res.get("ok"):
            return _err(str(res.get("error_code") or "REGISTER_FAILED"), str(res.get("message") or "登记失败"))
        return _ok({"entry": res["entry"], "state": self.build_view_state()})

    def register_project_files(self, paths: list[str | Path]) -> dict[str, Any]:
        registered: list[dict[str, Any]] = []
        failed: list[dict[str, Any]] = []
        for p in paths or []:
            r = self._registry.register_project(p)
            if r.get("ok"):
                registered.append(r["entry"])
            else:
                failed.append({"path": str(p), "message": r.get("message", "登记失败")})
        return _ok(
            {
                "registered_count": len(registered),
                "registered": registered,
                "failed": failed,
                "state": self.build_view_state(),
            }
        )

    def scan_folder_for_projects(self, folder_path: str | Path, *, recursive: bool = False) -> dict[str, Any]:
        return scan_directory_for_defense_files(folder_path, recursive=bool(recursive))

    def set_archive_project_archived(self, entry_id: str, archived: bool) -> dict[str, Any]:
        res = self._registry.set_archived(entry_id, bool(archived))
        if not res.get("ok"):
            return _err(str(res.get("error_code") or "ARCHIVE_FAILED"), str(res.get("message") or "更新归档状态失败"))
        with self._lock:
            self._sync_archived_flag()
        return _ok({"entry": res["entry"], "state": self.build_view_state()})

    def remove_archive_project(self, entry_id: str) -> dict[str, Any]:
        """仅从本机索引移出，绝不删除磁盘 .defense 文件。"""
        res = self._registry.remove_entry(entry_id)
        if not res.get("ok"):
            return _err(str(res.get("error_code") or "REMOVE_FAILED"), str(res.get("message") or "移出失败"))
        with self._lock:
            self._sync_archived_flag()
        return _ok({"removed_entry_id": entry_id, "state": self.build_view_state()})

    def relocate_archive_project(self, entry_id: str, new_path: str | Path) -> dict[str, Any]:
        res = self._registry.relocate_entry(entry_id, new_path)
        if not res.get("ok"):
            return _err(str(res.get("error_code") or "RELOCATE_FAILED"), str(res.get("message") or "重新定位失败"))
        with self._lock:
            self._sync_archived_flag()
        return _ok({"entry": res["entry"], "state": self.build_view_state()})

    # ------------------------------------------------------------------
    # P0 B & C：完整交接（含未保存编辑/预览门禁）、验包与换机恢复
    # ------------------------------------------------------------------

    def preview_handover_export(self, source_paths: list[str | Path]) -> dict[str, Any]:
        """交接前预览范围、项目数、已保存版本以及当前工作区是否存在未保存改动/待确认预览。"""
        if not source_paths:
            return _err("EMPTY_SELECTION", "请至少选择 1 个已保存项目进行完整交接。")

        resolved_list = [Path(p).resolve() for p in source_paths]
        with self._lock:
            open_path = self._project_path.resolve() if (self._is_open and self._project_path is not None) else None
            has_open_unsaved = False
            unsaved_reasons: list[str] = []
            if open_path is not None and open_path in resolved_list:
                if self._dirty:
                    has_open_unsaved = True
                    unsaved_reasons.append("当前打开项目存在未保存的分组或手动调组修改")
                if self._manual_previews:
                    has_open_unsaved = True
                    unsaved_reasons.append("当前存在尚未确认的手动调组预览")
                if self._result_dirty:
                    has_open_unsaved = True
                    unsaved_reasons.append("当前存在未保存的答辩结果草稿")
                if self._result_import_previews or self._batch_previews or self._next_round_previews:
                    has_open_unsaved = True
                    unsaved_reasons.append("当前存在待确认的结果或建项预览")

        summaries: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        seen_pids: set[str] = set()
        for sp in resolved_list:
            info = inspect_defense_file_summary(sp)
            if not info.get("ok"):
                errors.append({"path": str(sp), "message": info.get("message", "无法读取项目")})
                continue
            if info["project_id"] in seen_pids:
                errors.append({"path": str(sp), "message": f"包含重复项目编号 {info['project_id'][:8]}…，请人工选用其一"})
                continue
            seen_pids.add(info["project_id"])
            summaries.append(info)

        return _ok(
            {
                "can_export": len(errors) == 0 and len(summaries) > 0,
                "privacy_notice": PRIVACY_NOTICE_TEXT,
                "project_count": len(summaries),
                "projects": summaries,
                "errors": errors,
                "has_open_unsaved": has_open_unsaved,
                "unsaved_reasons": unsaved_reasons,
                "unsaved_notice": (
                    "检测到所选项目正在编辑且有未保存改动或待确认预览。您可以返回保存后再交接，或明确选择仅备份已保存版本（不会改动当前编辑与撤销栈）。"
                    if has_open_unsaved
                    else ""
                ),
            }
        )

    def run_handover_export(
        self,
        source_paths: list[str | Path],
        output_dir: str | Path,
        *,
        confirm_unencrypted_privacy: bool = False,
        only_saved_revisions_confirmed: bool = False,
        _before_publish_hook: Any = None,
        _per_project_hook: Any = None,
    ) -> dict[str, Any]:
        """执行完整交接导出：若有未保存编辑/预览必须先由老师明确选择仅备份已保存版本，且绝不改动工作区与撤销栈。"""
        pv = self.preview_handover_export(source_paths)
        if not pv.get("ok"):
            return pv
        if not pv.get("can_export"):
            first = (pv.get("errors") or [{}])[0]
            return _err("HANDOVER_PREVIEW_INVALID", str(first.get("message") or "所选项目存在异常，无法交接"))
        if pv.get("has_open_unsaved") and not only_saved_revisions_confirmed:
            return _err(
                "UNSAVED_WORK_FOR_HANDOVER",
                pv.get("unsaved_notice") or "当前项目有未保存改动或待确认预览，请返回处理或明确确认仅备份已保存版本。",
                details={"unsaved_reasons": pv.get("unsaved_reasons", [])},
            )
        res = export_handover_bundle(
            source_paths,
            output_dir,
            confirm_unencrypted_privacy=bool(confirm_unencrypted_privacy),
            _before_publish_hook=_before_publish_hook,
            _per_project_hook=_per_project_hook,
        )
        if not res.get("ok"):
            return _err(str(res.get("error_code") or "HANDOVER_FAILED"), str(res.get("message") or "完整交接失败"), res)
        return _ok(res)

    def verify_handover_directory(self, bundle_dir: str | Path) -> dict[str, Any]:
        return verify_handover_bundle(bundle_dir)

    def preview_restore_handover(
        self,
        bundle_dir: str | Path,
        target_work_dir: str | Path | None = None,
    ) -> dict[str, Any]:
        return preview_handover_restore(bundle_dir, target_work_dir, registry=self._registry)

    def execute_restore_handover(
        self,
        bundle_dir: str | Path,
        target_work_dir: str | Path,
        *,
        _before_register_hook: Any = None,
    ) -> dict[str, Any]:
        res = restore_handover_bundle(
            bundle_dir,
            target_work_dir,
            registry=self._registry,
            _before_register_hook=_before_register_hook,
        )
        if not res.get("ok"):
            return _err(str(res.get("error_code") or "RESTORE_FAILED"), str(res.get("message") or "换机恢复失败"), res)
        return _ok({**res, "state": self.build_view_state()})

    # ------------------------------------------------------------------
    # P0 B：仅交规则白名单 JSON 预览、导出、校验与新建项目
    # ------------------------------------------------------------------

    def preview_rules_only_export(
        self,
        project_path: str | Path | None = None,
        *,
        rev: int | None = None,
    ) -> dict[str, Any]:
        target_p = Path(project_path) if project_path else self._project_path
        if target_p is None:
            return _err("NO_SOURCE_PROJECT", "请先选择或打开一个已保存的学院项目")
        res = preview_rules_bundle_from_project(target_p, rev=rev)
        if not res.get("ok"):
            return _err(str(res.get("error_code") or "RULES_PREVIEW_FAILED"), str(res.get("message") or "预览规则失败"))
        return _ok(res)

    def export_rules_only_file(
        self,
        output_path: str | Path,
        *,
        project_path: str | Path | None = None,
        rev: int | None = None,
    ) -> dict[str, Any]:
        target_p = Path(project_path) if project_path else self._project_path
        if target_p is None:
            return _err("NO_SOURCE_PROJECT", "请先选择或打开一个已保存的学院项目")
        try:
            res = export_rules_bundle(target_p, output_path, rev=rev)
        except Exception as exc:
            code, msg = _map_store_error(exc)
            return _err(code, msg)
        if not res.get("ok"):
            return _err(str(res.get("error_code") or "RULES_EXPORT_FAILED"), str(res.get("message") or "导出规则失败"))
        return _ok(res)

    def validate_rules_only_file(self, rules_path: str | Path) -> dict[str, Any]:
        res = validate_and_load_rules_bundle(rules_path)
        if not res.get("ok"):
            return _err(str(res.get("error_code") or "RULES_INVALID"), str(res.get("message") or "规则文件无效"))
        return _ok(
            {
                "path": res["path"],
                "payload": res["payload"],
                "major_count": res["major_count"],
                "enabled_major_count": res["enabled_major_count"],
                "disabled_major_count": res["disabled_major_count"],
            }
        )

    def create_project_from_rules_file(
        self,
        rules_path: str | Path,
        output_path: str | Path,
        *,
        title: str,
        cohort: int,
        stage: str,
        round_num: int = 1,
        group_count: int = 3,
        default_capacity: int = 35,
        open_after_create: bool = False,
        force: bool = False,
        discard_result_draft: bool = False,
    ) -> dict[str, Any]:
        if open_after_create:
            with self._lock:
                blk = self._check_result_dirty_guard(
                    discard_result_draft=discard_result_draft,
                    action_label="创建并打开新项目",
                )
                if blk is not None:
                    return blk
        try:
            res = create_project_from_rules_bundle(
                rules_path,
                output_path,
                title=title,
                cohort=int(cohort),
                stage=stage,
                round_num=int(round_num),
                group_count=int(group_count),
                default_capacity=int(default_capacity),
            )
        except Exception as exc:
            code, msg = _map_store_error(exc)
            return _err(code, msg)
        if not res.get("ok"):
            return _err(str(res.get("error_code") or "CREATE_FROM_RULES_FAILED"), str(res.get("message") or "新建失败"))
        self._registry.register_project(res["output_path"])
        if open_after_create:
            op = self.open_project_path(
                res["output_path"],
                force=force,
                discard_result_draft=discard_result_draft,
            )
            if not op.get("ok"):
                return op
            return _ok({**res, "state": op["state"]})
        return _ok({**res, "state": self.build_view_state()})

    # ------------------------------------------------------------------
    # P0 D：沿用上届创建新一届独立项目（默认仅专业规则，独立勾选教师池与教室框架）
    # ------------------------------------------------------------------

    def preview_new_cohort_creation(
        self,
        *,
        source_path: str | Path,
        source_rev: int | None = None,
        title: str,
        cohort: int,
        stage: str,
        round_num: int = 1,
        include_teachers: bool = False,
        include_rooms: bool = False,
        group_count: int = 15,
        default_capacity: int = 36,
    ) -> dict[str, Any]:
        res = preview_new_cohort_plan(
            source_path=source_path,
            source_rev=source_rev,
            title=title,
            cohort=int(cohort),
            stage=stage,
            round_num=int(round_num),
            include_teachers=bool(include_teachers),
            include_rooms=bool(include_rooms),
            group_count=int(group_count),
            default_capacity=int(default_capacity),
        )
        if not res.get("ok"):
            return _err(str(res.get("error_code") or "NEW_COHORT_PREVIEW_FAILED"), str(res.get("message") or "预览失败"))
        return _ok({"plan": res})

    def create_new_cohort_from_previous(
        self,
        *,
        source_path: str | Path,
        source_rev: int | None = None,
        output_path: str | Path,
        title: str,
        cohort: int,
        stage: str,
        round_num: int = 1,
        include_teachers: bool = False,
        include_rooms: bool = False,
        group_count: int = 15,
        default_capacity: int = 36,
        open_after_create: bool = False,
        force: bool = False,
        discard_result_draft: bool = False,
    ) -> dict[str, Any]:
        if open_after_create:
            with self._lock:
                blk = self._check_result_dirty_guard(
                    discard_result_draft=discard_result_draft,
                    action_label="打开新建的新一届项目",
                )
                if blk is not None:
                    return blk
        try:
            res = create_new_cohort_project(
                source_path=source_path,
                source_rev=source_rev,
                output_path=output_path,
                title=title,
                cohort=int(cohort),
                stage=stage,
                round_num=int(round_num),
                include_teachers=bool(include_teachers),
                include_rooms=bool(include_rooms),
                group_count=int(group_count),
                default_capacity=int(default_capacity),
            )
        except Exception as exc:
            code, msg = _map_store_error(exc)
            return _err(code, msg)
        if not res.get("ok"):
            return _err(str(res.get("error_code") or "NEW_COHORT_FAILED"), str(res.get("message") or "创建新一届项目失败"))
        self._registry.register_project(res["output_path"])
        if open_after_create:
            op = self.open_project_path(
                res["output_path"],
                force=force,
                discard_result_draft=discard_result_draft,
            )
            if not op.get("ok"):
                return op
            return _ok({**res, "state": op["state"]})
        return _ok({**res, "state": self.build_view_state()})

    def build_view_state(self) -> dict[str, Any]:
        with self._lock:
            self._sync_archived_flag()
        state = super().build_view_state()
        if state.get("status") is not None:
            state["status"]["is_archived_readonly"] = bool(self._is_archived_readonly)
            if self._is_archived_readonly:
                state["status"]["can_save"] = False
        reg_summary = self._registry.list_projects()
        state["round8"] = {
            "is_archived_readonly": bool(self._is_archived_readonly),
            "registry_total": reg_summary.get("total", 0),
            "cohorts": reg_summary.get("cohorts", []),
            "current_registered": (
                self._registry.find_entry_by_path(self._project_path) is not None
                if (self._is_open and self._project_path is not None)
                else False
            ),
        }
        return state
