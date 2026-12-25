"""ROUND-08 桌面应用原生 pywebview 窗口宿主与白名单 JS 桥接。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .baseline import activate_patched_baseline

activate_patched_baseline()

from .archive_handover.registry import inspect_defense_file_summary  # noqa: E402
from .diagnostics import write_sanitized_log_event  # noqa: E402
from .round10_controller import Round10DesktopController  # noqa: E402
from .runtime_env import (  # noqa: E402
    APP_NAME,
    get_index_html,
    get_web_dir,
    verify_required_resources,
)
from .webview2_guard import (  # noqa: E402
    EXIT_CODE_WEBVIEW2_MISSING,
    prepare_webview_environment,
    show_native_startup_error,
)

WEB_DIR = get_web_dir()
INDEX_HTML = get_index_html()


class NativeFileDialogProvider:
    def __init__(self) -> None:
        self._window: Any = None

    def attach(self, window: Any) -> None:
        self._window = window

    def _pick(
        self,
        dialog_type: Any,
        file_types: tuple[str, ...] | None = None,
        save_filename: str = "",
    ) -> str | None:
        if self._window is None:
            return None
        kwargs: dict[str, Any] = {"allow_multiple": False}
        if file_types:
            kwargs["file_types"] = file_types
        if save_filename:
            kwargs["save_filename"] = save_filename
        result = self._window.create_file_dialog(dialog_type, **kwargs)
        if not result:
            return None
        if isinstance(result, (list, tuple)):
            return str(result[0]) if result else None
        return str(result)

    def choose_open_defense(self) -> str | None:
        import webview

        dialog_type = getattr(webview.FileDialog, "OPEN", webview.OPEN_DIALOG)
        return self._pick(dialog_type, ("答辩项目文件 (*.defense)",))

    def choose_save_defense(self, default_name: str) -> str | None:
        import webview

        dialog_type = getattr(webview.FileDialog, "SAVE", webview.SAVE_DIALOG)
        return self._pick(dialog_type, ("答辩项目文件 (*.defense)",), save_filename=default_name)

    def choose_save_defense_path(self, default_name: str) -> str | None:
        return self.choose_save_defense(default_name)

    def choose_save_excel(self, default_name: str) -> str | None:
        import webview

        dialog_type = getattr(webview.FileDialog, "SAVE", webview.SAVE_DIALOG)
        return self._pick(dialog_type, ("Excel 文件 (*.xlsx)",), save_filename=default_name)

    def choose_open_excel(self) -> str | None:
        import webview

        dialog_type = getattr(webview.FileDialog, "OPEN", webview.OPEN_DIALOG)
        return self._pick(dialog_type, ("Excel 工作簿 (*.xlsx;*.xls)",))

    def choose_export_directory(self) -> str | None:
        import webview

        dialog_type = getattr(webview.FileDialog, "FOLDER", webview.FOLDER_DIALOG)
        return self._pick(dialog_type, None)

    def choose_open_defense_multiple(self) -> list[str]:
        import webview

        if self._window is None:
            return []
        dialog_type = getattr(webview.FileDialog, "OPEN", webview.OPEN_DIALOG)
        result = self._window.create_file_dialog(
            dialog_type,
            allow_multiple=True,
            file_types=("答辩项目文件 (*.defense)",),
        )
        if not result:
            return []
        if isinstance(result, (list, tuple)):
            return [str(x) for x in result if str(x)]
        return [str(result)]

    def choose_open_json(self) -> str | None:
        import webview

        dialog_type = getattr(webview.FileDialog, "OPEN", webview.OPEN_DIALOG)
        return self._pick(dialog_type, ("学院规则文件 (*.json)",))

    def choose_save_json(self, default_name: str) -> str | None:
        import webview

        dialog_type = getattr(webview.FileDialog, "SAVE", webview.SAVE_DIALOG)
        return self._pick(dialog_type, ("学院规则文件 (*.json)",), save_filename=default_name)


class JsBridgeApi:
    """暴露给前端 window.pywebview.api 的白名单业务方法集（严禁任意路径读写）。"""

    def __init__(self, controller: Round10DesktopController, window_ref: dict[str, Any]) -> None:
        self._ctrl = controller
        self._window_ref = window_ref
        self._allowed_child_paths: set[str] = set()
        self._allowed_scan_paths: set[str] = set()
        self._allowed_bundle_dirs: set[str] = set()
        self._allowed_rules_files: set[str] = set()
        self._allowed_cohort_sources: set[str] = set()

    def get_state(self) -> dict[str, Any]:
        return self._ctrl.get_state()

    def open_project_dialog(self, force: bool = False, discard_result_draft: bool = False) -> dict[str, Any]:
        return self._ctrl.open_project_dialog(
            force=bool(force),
            discard_result_draft=bool(discard_result_draft),
        )

    def reload_current_project(self, force: bool = False, discard_result_draft: bool = False) -> dict[str, Any]:
        return self._ctrl.reload_current_project(
            force=bool(force),
            discard_result_draft=bool(discard_result_draft),
        )

    def save_as_college_project(
        self,
        title: str | None = None,
        discard_result_draft: bool = False,
    ) -> dict[str, Any]:
        return self._ctrl.save_as_college_project(
            output_path=None,
            title=title,
            discard_result_draft=bool(discard_result_draft),
        )

    def pick_template_source_dialog(self) -> dict[str, Any]:
        return self._ctrl.pick_template_source_dialog()

    def create_blank_project(
        self,
        title: str,
        cohort: int,
        stage: str,
        round_num: int,
        groups: list[dict[str, Any]],
        max_size_diff: int = 1,
        force: bool = False,
        discard_result_draft: bool = False,
    ) -> dict[str, Any]:
        return self._ctrl.create_blank_college_project(
            title=title,
            cohort=int(cohort),
            stage=stage,
            round_num=int(round_num),
            groups=groups,
            max_size_diff=int(max_size_diff),
            force=bool(force),
            discard_result_draft=bool(discard_result_draft),
        )

    def create_project_from_template(
        self,
        source_path: str,
        source_rev: int | None,
        title: str,
        cohort: int,
        stage: str,
        round_num: int,
        force: bool = False,
    ) -> dict[str, Any]:
        return self._ctrl.create_project_from_template(
            source_path=source_path,
            source_rev=int(source_rev) if source_rev is not None else None,
            output_path=None,
            title=title,
            cohort=int(cohort),
            stage=stage,
            round_num=int(round_num),
            force=bool(force),
        )

    # 第五轮手动调组、互换、锁定与撤销重做
    def list_move_targets(self, student_id: str) -> dict[str, Any]:
        return self._ctrl.list_move_targets(student_id)

    def list_swap_candidates(
        self,
        student_id: str,
        target_group_id: str | None = None,
        query: str = "",
        only_allowed: bool = False,
    ) -> dict[str, Any]:
        return self._ctrl.list_swap_candidates(
            student_id,
            target_group_id=target_group_id or None,
            query=query or "",
            only_allowed=bool(only_allowed),
        )

    def preview_manual_move(
        self,
        student_id: str,
        target_group_id: str,
        expected_fingerprint: str | None = None,
    ) -> dict[str, Any]:
        return self._ctrl.preview_manual_move(
            student_id,
            target_group_id,
            expected_fingerprint=expected_fingerprint,
        )

    def preview_manual_swap(
        self,
        student_a_id: str,
        student_b_id: str,
        expected_fingerprint: str | None = None,
    ) -> dict[str, Any]:
        return self._ctrl.preview_manual_swap(
            student_a_id,
            student_b_id,
            expected_fingerprint=expected_fingerprint,
        )

    def confirm_manual_preview(self, preview_id: str) -> dict[str, Any]:
        return self._ctrl.confirm_manual_preview(preview_id)

    def cancel_manual_preview(self, preview_id: str | None = None) -> dict[str, Any]:
        return self._ctrl.cancel_manual_preview(preview_id)

    def set_student_lock_manual(self, student_id: str, locked: bool) -> dict[str, Any]:
        return self._ctrl.set_student_lock_manual(student_id, bool(locked))

    def undo(self) -> dict[str, Any]:
        return self._ctrl.undo()

    def redo(self) -> dict[str, Any]:
        return self._ctrl.redo()

    # 第四轮 B 动态专业与教师/限制管理
    def upsert_major(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._ctrl.upsert_major(payload)

    def set_major_relation(self, source_major_id: str, target_major_id: str, mode: str) -> dict[str, Any]:
        return self._ctrl.set_major_relation(
            source_major_id=source_major_id,
            target_major_id=target_major_id,
            mode=mode,
        )

    def toggle_major_enabled(self, major_id: str, enabled: bool) -> dict[str, Any]:
        return self._ctrl.toggle_major_enabled(major_id, bool(enabled))

    def upsert_teacher(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._ctrl.upsert_teacher(payload)

    def delete_teacher(self, teacher_id: str) -> dict[str, Any]:
        return self._ctrl.delete_teacher(teacher_id)

    def import_teachers_paste(
        self,
        raw_text: str,
        replace_existing: bool = False,
        confirm_updates: bool = False,
    ) -> dict[str, Any]:
        return self._ctrl.import_teachers_paste(
            raw_text,
            replace_existing=bool(replace_existing),
            confirm_updates=bool(confirm_updates),
        )

    def import_students_paste(self, raw_text: str, replace_existing: bool = False) -> dict[str, Any]:
        return self._ctrl.import_students_paste(raw_text, replace_existing=bool(replace_existing))

    def upsert_constraint(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._ctrl.upsert_constraint(payload)

    def delete_constraint(self, constraint_id: str) -> dict[str, Any]:
        return self._ctrl.delete_constraint(constraint_id)

    def update_group_staff(
        self,
        group_id: str,
        secretary: str | None = None,
        assistant: str | None = None,
        preferred_main_major_id: str | None = None,
        update_preferred_major: bool = False,
    ) -> dict[str, Any]:
        return self._ctrl.update_group_staff(
            group_id,
            secretary=secretary,
            assistant=assistant,
            preferred_main_major_id=preferred_main_major_id,
            update_preferred_major=bool(update_preferred_major),
        )

    def update_rule_settings(self, max_size_diff: Any) -> dict[str, Any]:
        return self._ctrl.update_rule_settings(max_size_diff=max_size_diff)

    def clear_result_to_draft(self) -> dict[str, Any]:
        return self._ctrl.clear_result_to_draft()

    def link_history_project_dialog(self) -> dict[str, Any]:
        return self._ctrl.link_history_project_dialog()

    def clear_history_link(self) -> dict[str, Any]:
        return self._ctrl.clear_history_link()

    def start_auto_teacher_groups_trial(self) -> dict[str, Any]:
        return self._ctrl.start_auto_teacher_groups_trial()

    def start_joint_solve_trial(self, keep_existing_teachers: bool = False) -> dict[str, Any]:
        return self._ctrl.start_joint_solve_trial(keep_existing_teachers=bool(keep_existing_teachers))

    def get_trial_status(self, trial_id: str | None = None) -> dict[str, Any]:
        return self._ctrl.get_trial_status(trial_id)

    def cancel_trial(self) -> dict[str, Any]:
        return self._ctrl.cancel_trial()

    def apply_trial(self, trial_id: str) -> dict[str, Any]:
        return self._ctrl.apply_trial(trial_id)

    def run_audit(self) -> dict[str, Any]:
        return self._ctrl.run_independent_audit()

    def save_revision(self, note: str = "", discard_result_draft: bool = False) -> dict[str, Any]:
        return self._ctrl.save_revision(
            note=note,
            target_path=None,
            discard_result_draft=bool(discard_result_draft),
        )

    def restore_revision(
        self,
        source_rev: int,
        force: bool = False,
        discard_result_draft: bool = False,
    ) -> dict[str, Any]:
        return self._ctrl.restore_revision(
            int(source_rev),
            force=bool(force),
            discard_result_draft=bool(discard_result_draft),
        )

    def compare_revisions(self, old_rev: int, new_rev: int) -> dict[str, Any]:
        return self._ctrl.compare_revisions(int(old_rev), int(new_rev))

    def backup_project(self) -> dict[str, Any]:
        return self._ctrl.backup_project_file(output_path=None)

    def export_excel(self) -> dict[str, Any]:
        return self._ctrl.export_excel(output_path=None)

    # 第六轮：学院 Excel 导入向导、多源差异对比、分发材料中心与打印预览
    def pick_excel_file_dialog(self) -> dict[str, Any]:
        return self._ctrl.pick_excel_file_dialog()

    def preview_excel_import(
        self,
        path: str,
        sheet_name: str | None = None,
        column_overrides: dict[str, str] | None = None,
        major_overrides: dict[str, str] | None = None,
        chair_overrides: dict[str, str] | None = None,
        advisor_overrides: dict[str, str] | None = None,
        chair_teacher_id_overrides: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        return self._ctrl.preview_excel_import(
            path,
            sheet_name=sheet_name,
            column_overrides=column_overrides,
            major_overrides=major_overrides,
            chair_overrides=chair_overrides,
            advisor_overrides=advisor_overrides,
            chair_teacher_id_overrides=chair_teacher_id_overrides,
        )

    def preview_paste_import(
        self,
        raw_text: str,
        column_overrides: dict[str, str] | None = None,
        major_overrides: dict[str, str] | None = None,
        advisor_overrides: dict[str, str] | None = None,
        chair_overrides: dict[str, str] | None = None,
        chair_teacher_id_overrides: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        return self._ctrl.preview_paste_import(
            raw_text,
            column_overrides=column_overrides,
            major_overrides=major_overrides,
            advisor_overrides=advisor_overrides,
            chair_overrides=chair_overrides,
            chair_teacher_id_overrides=chair_teacher_id_overrides,
        )

    def cancel_import_preview(self, preview_id: str | None = None) -> dict[str, Any]:
        return self._ctrl.cancel_import_preview(preview_id)

    def apply_import_preview(
        self,
        preview_id: str,
        mode: str = "replace_students",
        preserve_locks: bool = True,
        confirm_external_advisors: bool = False,
        history_source_stage: str | None = None,
        history_source_round: int | None = None,
        history_merge_policy: str = "merge",
        confirm_switch_source: bool = False,
        expected_content_hash: str | None = None,
        history_source_cohort: int | None = None,
    ) -> dict[str, Any]:
        return self._ctrl.apply_import_preview(
            preview_id,
            mode=mode,
            preserve_locks=bool(preserve_locks),
            confirm_external_advisors=bool(confirm_external_advisors),
            history_source_cohort=int(history_source_cohort) if history_source_cohort is not None else None,
            history_source_stage=history_source_stage,
            history_source_round=int(history_source_round) if history_source_round is not None else None,
            history_merge_policy=str(history_merge_policy or "merge"),
            confirm_switch_source=bool(confirm_switch_source),
            expected_content_hash=expected_content_hash,
        )

    def compare_excel_sources(
        self,
        path_a: str,
        path_b: str,
        sheet_a: str | None = None,
        sheet_b: str | None = None,
    ) -> dict[str, Any]:
        return self._ctrl.compare_excel_sources_files(
            path_a,
            path_b,
            sheet_a=sheet_a,
            sheet_b=sheet_b,
        )

    def get_export_catalog(self) -> dict[str, Any]:
        return self._ctrl.get_export_catalog()

    def export_college_materials(self, payload: dict[str, Any]) -> dict[str, Any]:
        opts = payload if isinstance(payload, dict) else {}
        return self._ctrl.export_college_materials(
            output_dir=None,  # 始终走原生目录选择器，禁止 JS 传入任意路径写盘
            templates=opts.get("templates") or None,
            style_mode=str(opts.get("style_mode") or "college"),
            scope=str(opts.get("scope") or "all"),
            group_id=opts.get("group_id") or None,
            page_break_by_group=bool(opts.get("page_break_by_group", True)),
            split_long_groups=bool(opts.get("split_long_groups", False)),
            max_rows_per_page=int(opts.get("max_rows_per_page") or 36),
            include_reserve_teachers=bool(opts.get("include_reserve_teachers", True)),
            student_edition_include_advisor=bool(opts.get("student_edition_include_advisor", True)),
            panel_edition_include_advisor=bool(opts.get("panel_edition_include_advisor", True)),
            panel_edition_include_student_id=bool(opts.get("panel_edition_include_student_id", True)),
            allow_partial_publish=bool(opts.get("allow_partial_publish", False)),
        )

    def preview_export_summary(
        self,
        templates: list[str] | None = None,
        allow_partial_publish: bool = False,
    ) -> dict[str, Any]:
        return self._ctrl.preview_export_summary(
            templates=templates or [],
            allow_partial_publish=bool(allow_partial_publish),
        )

    # 第七轮：答辩结果采集、多来源差异核对、教师独立确认与下一轮创建
    def get_result_review_state(self) -> dict[str, Any]:
        return self._ctrl.get_result_review_state()

    def preview_result_excel_import(
        self,
        path: str,
        sheet_name: str | None = None,
        source_label: str = "",
        source_purpose: str = "organized_result",
        cohort: int | None = None,
        stage: str | None = None,
        round_num: int | None = None,
    ) -> dict[str, Any]:
        return self._ctrl.preview_result_excel_import(
            path,
            sheet_name=sheet_name,
            source_label=str(source_label or ""),
            source_purpose=str(source_purpose or "organized_result"),
            cohort=int(cohort) if cohort is not None else None,
            stage=stage,
            round_num=int(round_num) if round_num is not None else None,
        )

    def preview_result_paste_import(
        self,
        raw_text: str,
        source_label: str = "",
        source_purpose: str = "organized_result",
        cohort: int | None = None,
        stage: str | None = None,
        round_num: int | None = None,
    ) -> dict[str, Any]:
        return self._ctrl.preview_result_paste_import(
            raw_text,
            source_label=str(source_label or ""),
            source_purpose=str(source_purpose or "organized_result"),
            cohort=int(cohort) if cohort is not None else None,
            stage=stage,
            round_num=int(round_num) if round_num is not None else None,
        )

    def cancel_result_import_preview(self, preview_id: str | None = None) -> dict[str, Any]:
        return self._ctrl.cancel_result_import_preview(preview_id)

    def apply_result_import_preview(
        self,
        preview_id: str,
        expected_content_hash: str | None = None,
    ) -> dict[str, Any]:
        return self._ctrl.apply_result_import_preview(
            preview_id,
            expected_content_hash=expected_content_hash,
        )

    def add_manual_result_entry(
        self,
        student_id: str,
        raw_conclusion: str | None = None,
        raw_opinion: str | None = None,
        raw_score: str | None = None,
        source_label: str = "教师手工录入",
    ) -> dict[str, Any]:
        return self._ctrl.add_manual_result_entry(
            student_id,
            raw_conclusion=raw_conclusion,
            raw_opinion=raw_opinion,
            raw_score=raw_score,
            source_label=source_label,
        )

    def compare_result_sources(self, source_id_a: str, source_id_b: str) -> dict[str, Any]:
        return self._ctrl.compare_result_sources(source_id_a, source_id_b)

    def update_student_decision(self, student_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        p = payload if isinstance(payload, dict) else {}
        return self._ctrl.update_student_decision(
            student_id,
            final_conclusion=p.get("final_conclusion") if "final_conclusion" in p else None,
            public_note=p.get("public_note") if "public_note" in p else None,
            internal_note=p.get("internal_note") if "internal_note" in p else None,
            result_confirmed=p.get("result_confirmed") if "result_confirmed" in p else None,
            publish_authorized=p.get("publish_authorized") if "publish_authorized" in p else None,
            next_round_decision=p.get("next_round_decision") if "next_round_decision" in p else None,
            decision_basis=p.get("decision_basis") if "decision_basis" in p else None,
            adopted_source_id=p.get("adopted_source_id") if "adopted_source_id" in p else None,
        )

    def preview_batch_decision(
        self,
        student_ids: list[str],
        visible_student_ids: list[str],
        action: str,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return self._ctrl.preview_batch_decision(
            student_ids or [],
            visible_student_ids=visible_student_ids or [],
            action=str(action or ""),
            params=params or {},
        )

    def apply_batch_decision(self, preview_id: str) -> dict[str, Any]:
        return self._ctrl.apply_batch_decision(preview_id)

    def undo_result_draft(self) -> dict[str, Any]:
        return self._ctrl.undo_result_draft()

    def discard_result_draft(self) -> dict[str, Any]:
        return self._ctrl.discard_result_draft()

    def save_result_flow(self, note: str = "") -> dict[str, Any]:
        return self._ctrl.save_result_flow(note=str(note or ""))

    def preview_next_round_project(self, target_stage: str | None = None) -> dict[str, Any]:
        return self._ctrl.preview_next_round_project(target_stage=target_stage)

    def create_next_round_project(self, preview_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        p = payload if isinstance(payload, dict) else {}
        res = self._ctrl.create_next_round_project(
            preview_id,
            output_path=None,  # 始终走原生保存对话框，禁止 JS 指定任意磁盘路径
            title=str(p.get("title") or ""),
            group_count=int(p.get("group_count") or 3),
            max_size_diff=int(p["max_size_diff"]) if p.get("max_size_diff") is not None else 1,
            include_teacher_roster=bool(p.get("include_teacher_roster", False)),
            link_parent_history=bool(p.get("link_parent_history", True)),
            note=str(p.get("note") or ""),
        )
        if res.get("ok") and res.get("child_path"):
            self._allowed_child_paths.add(str(Path(res["child_path"]).resolve()))
        return res

    def open_created_child_project(self, child_path: str, force: bool = False) -> dict[str, Any]:
        resolved = str(Path(child_path).resolve())
        if resolved not in self._allowed_child_paths:
            return {"ok": False, "error_code": "PATH_FORBIDDEN", "message": "仅允许直接打开本次新创建的子项目"}
        return self._ctrl.open_project_path(resolved, force=bool(force))

    def get_export_print_preview(self, xlsx_path: str, max_pages: int = 3) -> dict[str, Any]:
        return self._ctrl.get_export_print_preview(xlsx_path, max_pages=int(max_pages))

    # 第八轮：历届项目管理、归档只读、完整交接、仅交规则、换机恢复与沿用上届新建
    def _resolve_entry_path(self, entry_id: str) -> str | None:
        ent = self._ctrl.registry.find_entry_by_id(str(entry_id or ""))
        if not ent:
            return None
        return str(ent.get("path") or "")

    def list_archive_projects(
        self,
        cohort: int | None = None,
        stage: str | None = None,
        round_num: int | None = None,
        query: str = "",
        include_archived: bool = True,
    ) -> dict[str, Any]:
        return self._ctrl.list_archive_projects(
            cohort=int(cohort) if cohort not in (None, "") else None,
            stage=str(stage) if stage else None,
            round_num=int(round_num) if round_num not in (None, "") else None,
            query=str(query or ""),
            include_archived=bool(include_archived),
        )

    def register_current_project(self) -> dict[str, Any]:
        return self._ctrl.register_current_project()

    def register_project_files_dialog(self) -> dict[str, Any]:
        dlg = self._ctrl._dialogs
        if dlg is None:
            return {"ok": False, "error_code": "NO_DIALOG", "message": "原生文件选择对话框不可用"}
        picked = dlg.choose_open_defense_multiple()
        if not picked:
            return {"ok": False, "cancelled": True, "message": "已取消选择"}
        return self._ctrl.register_project_files(picked)

    def scan_folder_dialog(self, recursive: bool = False) -> dict[str, Any]:
        dlg = self._ctrl._dialogs
        if dlg is None:
            return {"ok": False, "error_code": "NO_DIALOG", "message": "原生目录选择对话框不可用"}
        folder = dlg.choose_export_directory()
        if not folder:
            return {"ok": False, "cancelled": True, "message": "已取消选择文件夹"}
        res = self._ctrl.scan_folder_for_projects(folder, recursive=bool(recursive))
        if res.get("ok"):
            for it in res.get("items") or []:
                if it.get("ok") and it.get("path"):
                    self._allowed_scan_paths.add(str(Path(it["path"]).resolve()))
        return res

    def confirm_register_scanned_paths(self, paths: list[str]) -> dict[str, Any]:
        safe_paths: list[str] = []
        for p in paths or []:
            rp = str(Path(p).resolve())
            if rp in self._allowed_scan_paths:
                safe_paths.append(rp)
        if not safe_paths:
            return {"ok": False, "error_code": "NO_VALID_SCANNED_PATHS", "message": "未勾选有效的已扫描项目文件"}
        return self._ctrl.register_project_files(safe_paths)

    def open_archive_project(
        self,
        entry_id: str,
        force: bool = False,
        discard_result_draft: bool = False,
    ) -> dict[str, Any]:
        p = self._resolve_entry_path(entry_id)
        if not p:
            return {"ok": False, "error_code": "ENTRY_NOT_FOUND", "message": "未找到对应的历届项目登记项"}
        return self._ctrl.open_project_path(
            p,
            force=bool(force),
            discard_result_draft=bool(discard_result_draft),
        )

    def set_archive_project_archived(self, entry_id: str, archived: bool) -> dict[str, Any]:
        return self._ctrl.set_archive_project_archived(str(entry_id or ""), bool(archived))

    def remove_archive_project(self, entry_id: str) -> dict[str, Any]:
        return self._ctrl.remove_archive_project(str(entry_id or ""))

    def relocate_archive_project_dialog(self, entry_id: str) -> dict[str, Any]:
        dlg = self._ctrl._dialogs
        if dlg is None:
            return {"ok": False, "error_code": "NO_DIALOG", "message": "原生文件选择对话框不可用"}
        picked = dlg.choose_open_defense()
        if not picked:
            return {"ok": False, "cancelled": True, "message": "已取消重新定位"}
        return self._ctrl.relocate_archive_project(str(entry_id or ""), picked)

    def preview_handover_for_entries(self, entry_ids: list[str]) -> dict[str, Any]:
        paths: list[str] = []
        for eid in entry_ids or []:
            p = self._resolve_entry_path(eid)
            if p:
                paths.append(p)
        return self._ctrl.preview_handover_export(paths)

    def run_handover_for_entries_dialog(
        self,
        entry_ids: list[str],
        bundle_name: str = "",
        confirm_unencrypted_privacy: bool = False,
        only_saved_revisions_confirmed: bool = False,
    ) -> dict[str, Any]:
        dlg = self._ctrl._dialogs
        if dlg is None:
            return {"ok": False, "error_code": "NO_DIALOG", "message": "原生目录选择对话框不可用"}
        paths: list[str] = []
        for eid in entry_ids or []:
            p = self._resolve_entry_path(eid)
            if p:
                paths.append(p)
        if not paths:
            return {"ok": False, "error_code": "EMPTY_SELECTION", "message": "请至少选择 1 个历届项目"}
        parent_dir = dlg.choose_export_directory()
        if not parent_dir:
            return {"ok": False, "cancelled": True, "message": "已取消选择交接保存目录"}
        safe_name = "".join(
            ch for ch in str(bundle_name or "").strip() if ch not in ("/", "\\", "\0")
        ).strip(".") or "答辩系统完整交接包"
        out_dir = Path(parent_dir) / safe_name
        return self._ctrl.run_handover_export(
            paths,
            out_dir,
            confirm_unencrypted_privacy=bool(confirm_unencrypted_privacy),
            only_saved_revisions_confirmed=bool(only_saved_revisions_confirmed),
        )

    def pick_and_verify_handover_dir(self) -> dict[str, Any]:
        dlg = self._ctrl._dialogs
        if dlg is None:
            return {"ok": False, "error_code": "NO_DIALOG", "message": "原生目录选择对话框不可用"}
        folder = dlg.choose_export_directory()
        if not folder:
            return {"ok": False, "cancelled": True, "message": "已取消选择交接目录"}
        resolved = str(Path(folder).resolve())
        ver = self._ctrl.verify_handover_directory(resolved)
        if ver.get("ok"):
            self._allowed_bundle_dirs.add(resolved)
            pv = self._ctrl.preview_restore_handover(resolved, None)
            ver["restore_preview"] = pv
        return ver

    def execute_restore_handover_dialog(self, bundle_dir: str) -> dict[str, Any]:
        resolved = str(Path(bundle_dir or "").resolve())
        if resolved not in self._allowed_bundle_dirs:
            return {"ok": False, "error_code": "PATH_FORBIDDEN", "message": "请先通过原生目录选择器验证该交接目录"}
        dlg = self._ctrl._dialogs
        if dlg is None:
            return {"ok": False, "error_code": "NO_DIALOG", "message": "原生目录选择对话框不可用"}
        work_dir = dlg.choose_export_directory()
        if not work_dir:
            return {"ok": False, "cancelled": True, "message": "已取消选择恢复目标目录"}
        return self._ctrl.execute_restore_handover(resolved, work_dir)

    def preview_rules_only_for_entry(self, entry_id: str | None = None, rev: int | None = None) -> dict[str, Any]:
        p = self._resolve_entry_path(entry_id) if entry_id else None
        return self._ctrl.preview_rules_only_export(
            project_path=p,
            rev=int(rev) if rev not in (None, "") else None,
        )

    def export_rules_only_dialog(self, entry_id: str | None = None, rev: int | None = None) -> dict[str, Any]:
        dlg = self._ctrl._dialogs
        if dlg is None:
            return {"ok": False, "error_code": "NO_DIALOG", "message": "原生保存对话框不可用"}
        p = self._resolve_entry_path(entry_id) if entry_id else None
        out = dlg.choose_save_json("学院答辩分组规则.json")
        if not out:
            return {"ok": False, "cancelled": True, "message": "已取消导出规则文件"}
        if not str(out).lower().endswith(".json"):
            out = str(out) + ".json"
        return self._ctrl.export_rules_only_file(
            out,
            project_path=p,
            rev=int(rev) if rev not in (None, "") else None,
        )

    def pick_and_validate_rules_json(self) -> dict[str, Any]:
        dlg = self._ctrl._dialogs
        if dlg is None:
            return {"ok": False, "error_code": "NO_DIALOG", "message": "原生文件选择对话框不可用"}
        picked = dlg.choose_open_json()
        if not picked:
            return {"ok": False, "cancelled": True, "message": "已取消选择规则文件"}
        res = self._ctrl.validate_rules_only_file(picked)
        if res.get("ok") and res.get("path"):
            self._allowed_rules_files.add(str(Path(res["path"]).resolve()))
        return res

    def create_project_from_rules_dialog(self, rules_path: str, payload: dict[str, Any]) -> dict[str, Any]:
        resolved = str(Path(rules_path or "").resolve())
        if resolved not in self._allowed_rules_files:
            return {"ok": False, "error_code": "PATH_FORBIDDEN", "message": "请先通过文件选择器校验规则文件"}
        dlg = self._ctrl._dialogs
        if dlg is None:
            return {"ok": False, "error_code": "NO_DIALOG", "message": "原生保存对话框不可用"}
        p = payload if isinstance(payload, dict) else {}
        default_name = f"{str(p.get('title') or '新一届答辩项目').strip()}.defense"
        out = dlg.choose_save_defense(default_name)
        if not out:
            return {"ok": False, "cancelled": True, "message": "已取消保存位置"}
        if not str(out).lower().endswith(".defense"):
            out = str(out) + ".defense"
        return self._ctrl.create_project_from_rules_file(
            resolved,
            out,
            title=str(p.get("title") or ""),
            cohort=int(p.get("cohort") or 2028),
            stage=str(p.get("stage") or "proposal"),
            round_num=int(p.get("round_num") or 1),
            group_count=int(p.get("group_count") or 15),
            default_capacity=int(p.get("default_capacity") or 36),
            open_after_create=bool(p.get("open_after_create", True)),
            force=bool(p.get("force", False)),
            discard_result_draft=bool(p.get("discard_result_draft", False)),
        )

    def pick_cohort_source_dialog(self) -> dict[str, Any]:
        dlg = self._ctrl._dialogs
        if dlg is None:
            return {"ok": False, "error_code": "NO_DIALOG", "message": "原生文件选择对话框不可用"}
        picked = dlg.choose_open_defense()
        if not picked:
            return {"ok": False, "cancelled": True, "message": "已取消选择源项目"}
        info = inspect_defense_file_summary(picked)
        if not info.get("ok"):
            return {"ok": False, "error_code": info.get("error_code", "INVALID_PROJECT"), "message": info.get("message", "项目无效")}
        self._allowed_cohort_sources.add(str(Path(info["path"]).resolve()))
        return {"ok": True, "source": info}

    def _resolve_cohort_source(self, source_entry_id: str | None, source_path: str | None) -> str | None:
        if source_entry_id:
            return self._resolve_entry_path(source_entry_id)
        if source_path:
            rp = str(Path(source_path).resolve())
            if rp in self._allowed_cohort_sources:
                return rp
            if self._ctrl._is_open and self._ctrl._project_path is not None and str(self._ctrl._project_path.resolve()) == rp:
                return rp
        return None

    def preview_new_cohort_creation(self, payload: dict[str, Any]) -> dict[str, Any]:
        p = payload if isinstance(payload, dict) else {}
        src = self._resolve_cohort_source(p.get("source_entry_id"), p.get("source_path"))
        if not src:
            return {"ok": False, "error_code": "NO_SOURCE_PROJECT", "message": "请先选择要沿用的上届已保存项目"}
        return self._ctrl.preview_new_cohort_creation(
            source_path=src,
            source_rev=int(p["source_rev"]) if p.get("source_rev") not in (None, "") else None,
            title=str(p.get("title") or ""),
            cohort=int(p.get("cohort") or 2028),
            stage=str(p.get("stage") or "proposal"),
            round_num=int(p.get("round_num") or 1),
            include_teachers=bool(p.get("include_teachers", False)),
            include_rooms=bool(p.get("include_rooms", False)),
            group_count=int(p.get("group_count") or 15),
            default_capacity=int(p.get("default_capacity") or 36),
        )

    def create_new_cohort_dialog(self, payload: dict[str, Any]) -> dict[str, Any]:
        p = payload if isinstance(payload, dict) else {}
        src = self._resolve_cohort_source(p.get("source_entry_id"), p.get("source_path"))
        if not src:
            return {"ok": False, "error_code": "NO_SOURCE_PROJECT", "message": "请先选择要沿用的上届已保存项目"}
        dlg = self._ctrl._dialogs
        if dlg is None:
            return {"ok": False, "error_code": "NO_DIALOG", "message": "原生保存对话框不可用"}
        default_name = f"{str(p.get('title') or '新一届答辩项目').strip()}.defense"
        out = dlg.choose_save_defense(default_name)
        if not out:
            return {"ok": False, "cancelled": True, "message": "已取消保存位置"}
        if not str(out).lower().endswith(".defense"):
            out = str(out) + ".defense"
        return self._ctrl.create_new_cohort_from_previous(
            source_path=src,
            source_rev=int(p["source_rev"]) if p.get("source_rev") not in (None, "") else None,
            output_path=out,
            title=str(p.get("title") or ""),
            cohort=int(p.get("cohort") or 2028),
            stage=str(p.get("stage") or "proposal"),
            round_num=int(p.get("round_num") or 1),
            include_teachers=bool(p.get("include_teachers", False)),
            include_rooms=bool(p.get("include_rooms", False)),
            group_count=int(p.get("group_count") or 15),
            default_capacity=int(p.get("default_capacity") or 36),
            open_after_create=bool(p.get("open_after_create", True)),
            force=bool(p.get("force", False)),
            discard_result_draft=bool(p.get("discard_result_draft", False)),
        )

    def close_project(self, force: bool = False, discard_result_draft: bool = False) -> dict[str, Any]:
        return self._ctrl.close_project(
            force=bool(force),
            discard_result_draft=bool(discard_result_draft),
        )

    def get_diagnostics_report(self) -> dict[str, Any]:
        return self._ctrl.get_diagnostics_report()

    def request_window_close(self, force: bool = False) -> dict[str, Any]:
        st = self._ctrl.get_state()["state"]["status"]
        if not force and not st["can_close_without_prompt"]:
            return {
                "ok": False,
                "error_code": "UNSAVED_CHANGES",
                "message": "当前项目有未保存修改，请先保存或确认放弃后再退出",
            }
        self._window_ref["allow_close"] = True
        win = self._window_ref.get("window")
        if win is not None:
            win.destroy()
        return {"ok": True}


def launch_desktop_app(
    *,
    demo: str | None = None,  # None | "manual12" | "519" | "58" | "legacy"
    open_path: str | None = None,
    registry_path: str | Path | None = None,
    dialog_provider: Any = None,
    width: int = 1320,
    height: int = 836,
    on_started: Any = None,
    report_out: str | Path | None = None,
) -> int:
    from .baseline import verify_round10_runtime_paths
    from .runtime_env import get_build_info
    from .self_check import write_json_report_atomic

    def _emit_startup_error(exit_code: int, error_code: str, title: str, msg: str, extra: dict[str, Any] | None = None) -> int:
        shown = show_native_startup_error(title, msg)
        if report_out:
            b = get_build_info()
            write_json_report_atomic(
                report_out,
                {
                    "ok": False,
                    "mode": "startup_error",
                    "exit_code": exit_code,
                    "error_code": error_code,
                    "message": msg,
                    "native_alert_shown": shown,
                    "build_id": b.get("build_id"),
                    "version": b.get("version"),
                    **(extra or {}),
                },
            )
        return exit_code

    # 1. 启动前核验修复模块与关键只读资源，缺项直接给出清晰中文原因，严禁白屏
    try:
        verify_round10_runtime_paths()
    except Exception as exc:
        msg = f"程序运行模块核验失败，无法启动：\n{exc}"
        write_sanitized_log_event("startup_module_error", level="ERROR", error_code="MODULE_VERIFY_FAILED")
        return _emit_startup_error(11, "MODULE_VERIFY_FAILED", f"{APP_NAME} - 启动失败", msg)

    res_chk = verify_required_resources()
    if not res_chk["ok"]:
        msg = "检测到程序关键资源缺失或损坏，已阻止白屏启动：\n\n" + "\n".join(f"• {e}" for e in res_chk["errors"])
        write_sanitized_log_event(
            "startup_resource_missing",
            level="ERROR",
            error_code="MISSING_RESOURCES",
            details={"missing": res_chk["missing"]},
        )
        return _emit_startup_error(
            12,
            "MISSING_RESOURCES",
            f"{APP_NAME} - 缺少关键资源",
            msg,
            {"missing": res_chk["missing"], "errors": res_chk["errors"]},
        )

    # 2. Windows 平台提前检查 WebView2 离线运行组件（绝不静默联网或退回不兼容引擎）
    wv_info = prepare_webview_environment()
    if not wv_info.get("ok"):
        err_code = str(wv_info.get("error_code") or "WEBVIEW2_RUNTIME_MISSING")
        msg = str(wv_info.get("message") or "缺少 WebView2 运行组件")
        write_sanitized_log_event("startup_webview2_missing", level="ERROR", error_code=err_code)
        return _emit_startup_error(EXIT_CODE_WEBVIEW2_MISSING, err_code, f"{APP_NAME} - 缺少运行组件", msg)

    import webview

    index_html = get_index_html()
    dlg = dialog_provider if dialog_provider is not None else NativeFileDialogProvider()
    controller = Round10DesktopController(dialog_provider=dlg, registry_path=registry_path)

    if demo == "manual12":
        res = controller.open_demo_manual12()
        if not res.get("ok"):
            raise RuntimeError(res.get("message", "打开 manual-12-college 副本失败"))
    elif demo == "legacy":
        res = controller.open_demo_legacy_copy()
        if not res.get("ok"):
            raise RuntimeError(res.get("message", "打开旧版演示副本失败"))
    elif demo in ("519", "58"):
        res = controller.open_demo_college(scenario=demo)
        if not res.get("ok"):
            raise RuntimeError(res.get("message", "打开学院模拟演示失败"))
    elif open_path:
        res = controller.open_project_path(open_path, force=True)
        if not res.get("ok"):
            raise RuntimeError(res.get("message", "打开指定项目失败"))

    window_ref: dict[str, Any] = {"window": None, "allow_close": False}
    api = JsBridgeApi(controller, window_ref)

    window = webview.create_window(
        title=APP_NAME,
        url=str(index_html),
        js_api=api,
        width=width,
        height=height,
        min_size=(960, 640),
        resizable=True,
        background_color="#ffffff",
        text_select=True,
    )
    window_ref["window"] = window
    if hasattr(dlg, "attach"):
        dlg.attach(window)

    def _on_closing() -> bool:
        if window_ref.get("allow_close"):
            return True
        st = controller.get_state()["state"]["status"]
        if not st["can_close_without_prompt"]:
            window.evaluate_js("window.__onNativeCloseRequested && window.__onNativeCloseRequested()")
            return False
        return True

    window.events.closing += _on_closing

    start_kwargs: dict[str, Any] = {
        "private_mode": True,
        "http_server": True,
        "debug": False,
    }
    if wv_info.get("gui"):
        start_kwargs["gui"] = wv_info["gui"]
    if on_started is not None:
        start_kwargs["func"] = lambda: on_started(window, controller)

    try:
        webview.start(**start_kwargs)
    finally:
        controller.cleanup()
    return 0
