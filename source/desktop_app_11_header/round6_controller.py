"""第六轮（ROUND-06 + ROUND-06-REVIEW）学院 Excel 导入、多源对比、分发导出与独立回读核验业务控制器。

在第五轮补充修复验收通过的 Round5DesktopController 基础上扩展，并全面落实 ROUND-06-REVIEW 复核要求：
1. 严格建立“来源表型 × 目标模式 × 有效记录数”白名单矩阵，未知模式、错配入口或零适用记录一律拦截且工作区零改动；
2. 导师回避防失效门禁：
   - 有导师列但导师为空 → 明确列出原行与学号，拦截应用（严禁填 EXT-ADVISOR 占位符）；
   - 同名导师多候选 → 明确列出原行与全部候选教师编号，拦截应用直到指定具体 teacher_id；
   - 真实校外/非评委导师 → 必须显式确认后方可应用，绝不强制加入评委池；
   - 无导师列的历史表 → 仅允许只读比对、导入历史或按学号保留已核准导师，绝不以占位符覆盖；
3. 历史答辩组长导入强保护：
   - 仅含评委与学生对应关系的块表允许导入历史组长，无评委表或零有效匹配一律拒绝且不抹掉原有历史关联；
   - 未明确标注组长时必须逐组确认（不默认首行），同名组长必须指定具体教师编号（不用姓名冒充编号）；
   - 来源阶段（proposal/defense）与次数（round）须显式指定，不默认套用当前项目阶段/次数；
   - 按学号列出已匹配、缺失、陌生、冲突与变更；部分匹配默认保留未覆盖既有历史，切换/覆盖已有历史需显式确认；
   - 仅改历史时不替换学生、不动锁、不清现有分配，使原审查凭证失效；
4. 预览失效与原子隔离应用：
   - 切表、换文件、编辑粘贴文本或调整映射后旧预览立即失效；
   - 应用前复核写入中状态，在深拷贝隔离候选上完成全部校验后一次性提交，失败时原工作区/撤销栈/分组/历史字节零变动。
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
import hashlib
from pathlib import Path
from typing import Any
import uuid

from .bridge import (
    Round5DesktopController,
    _compute_state_fingerprint,
    _err,
    _ok,
)
from .college_rules.models import (
    STAGE_LABELS,
    GroupExtDef,
    HistoryLinkConfig,
    StudentExtDef,
    TeacherDef,
)
from .excel_io.exporter import (
    EXPORT_TEMPLATE_CATALOG,
    ExportOptions,
    build_xlsx_print_preview_data,
    default_templates_for_stage,
    export_college_package,
    render_xlsx_print_preview_html,
)
from .excel_io.importer import (
    compare_excel_files,
    compare_parsed_sources,
    inspect_excel_file,
    parse_excel_sheet,
    parse_pasted_table,
)
from .excel_io.layouts import (
    ROUND_LABELS,
    group_id_to_cn,
    sanitize_filename_part,
)
from .excel_io.verifier import verify_exported_package

VALID_IMPORT_MODES = frozenset(
    {"replace_students", "merge_students", "import_panels", "import_history_chairs"}
)

STUDENT_COMPATIBLE_KINDS = frozenset(
    {"selection", "flat_student", "block_proposal", "block_defense", "block_sign", "block_legacy"}
)
PANEL_COMPATIBLE_KINDS = frozenset({"panels", "flat_teacher"})
HISTORY_COMPATIBLE_KINDS = frozenset(
    {"block_proposal", "block_defense", "block_sign", "block_legacy"}
)

ALLOWED_MODES_BY_KIND: dict[str, list[str]] = {
    "selection": ["replace_students", "merge_students"],
    "flat_student": ["replace_students", "merge_students"],
    "block_proposal": ["replace_students", "merge_students", "import_history_chairs"],
    "block_defense": ["replace_students", "merge_students", "import_history_chairs"],
    "block_sign": ["replace_students", "merge_students", "import_history_chairs"],
    "block_legacy": ["replace_students", "merge_students", "import_history_chairs"],
    "panels": ["import_panels"],
    "flat_teacher": ["import_panels"],
}

MODE_LABELS: dict[str, str] = {
    "replace_students": "替换当前学生名单",
    "merge_students": "合并补充学生名单",
    "import_panels": "导入教师分组与预备教师",
    "import_history_chairs": "仅导入历史答辩组长回避关联",
}

KIND_LABELS: dict[str, str] = {
    "selection": "选题确认学生名单",
    "flat_student": "扁平学生快查表",
    "block_proposal": "开题答辩分组块表",
    "block_defense": "毕业答辩分组块表",
    "block_sign": "答辩现场签到块表",
    "block_legacy": "历年答辩分组块表",
    "panels": "教师分组总览表",
    "flat_teacher": "扁平教师快查表",
}


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass
class _ImportPreviewRecord:
    preview_id: str
    session_token: str
    state_fingerprint: str
    source_kind: str  # "excel" | "paste"
    source_path: str
    content_hash: str
    parsed: dict[str, Any]
    diff_vs_current: dict[str, Any] | None
    advisor_analysis: dict[str, Any]
    history_analysis: dict[str, Any]
    impact_summary: dict[str, Any]
    allowed_modes: list[str]
    advisor_overrides: dict[str, str]
    chair_overrides: dict[str, str]
    chair_teacher_id_overrides: dict[str, str]
    consumed: bool = False


class Round6DesktopController(Round5DesktopController):
    """第六轮统一桌面业务控制器（含 ROUND-06-REVIEW 全部安全与确认门禁）。"""

    def __init__(self, *, dialog_provider: Any = None) -> None:
        super().__init__(dialog_provider=dialog_provider)
        self._import_previews: dict[str, _ImportPreviewRecord] = {}
        self._last_export_bundle: dict[str, Any] | None = None
        self._allowed_preview_files: set[str] = set()

    def _clear_round6_transient(self) -> None:
        self._import_previews.clear()

    def close_project(self, *, force: bool = False) -> dict[str, Any]:
        res = super().close_project(force=force)
        if res.get("ok"):
            with self._lock:
                self._clear_round6_transient()
                self._last_export_bundle = None
        return res

    def cleanup(self) -> None:
        self._clear_round6_transient()
        self._allowed_preview_files.clear()
        super().cleanup()

    # ------------------------------------------------------------------
    # 一、文件与目录原生选择器
    # ------------------------------------------------------------------

    def pick_excel_file_dialog(self) -> dict[str, Any]:
        if self._dialog_provider is None:
            return _err("NO_DIALOG", "当前运行模式未提供文件选择对话框")
        chooser = getattr(self._dialog_provider, "choose_open_excel", None)
        if chooser is None:
            return _err("NO_DIALOG", "当前对话框不支持选择 Excel 文件")
        chosen = chooser()
        if not chosen:
            return _ok({"cancelled": True})
        info = inspect_excel_file(chosen)
        return _ok({"cancelled": False, "inspection": info})

    def pick_export_dir_dialog(self) -> dict[str, Any]:
        if self._dialog_provider is None:
            return _err("NO_DIALOG", "当前运行模式未提供目录选择对话框")
        chooser = getattr(self._dialog_provider, "choose_export_directory", None)
        if chooser is None:
            return _err("NO_DIALOG", "当前对话框不支持选择导出目录")
        chosen = chooser()
        if not chosen:
            return _ok({"cancelled": True})
        return _ok({"cancelled": False, "directory": str(chosen)})

    # ------------------------------------------------------------------
    # 二、导入兼容性分析、导师回避解析与历史组长关联预分析
    # ------------------------------------------------------------------

    def inspect_excel_import(self, path: str | Path) -> dict[str, Any]:
        return inspect_excel_file(path)

    def _build_current_source_snapshot(self) -> dict[str, Any]:
        """构造当前工作区学生与分组结构，用于导入前计算与当前项目的差异。"""
        if not self._is_open or self._snapshot is None or self._college_cfg is None:
            return {"students": [], "groups": []}
        inp = self._snapshot.get("input") or {}
        res = self._snapshot.get("result") or {}
        assign = res.get("assignments") or {}
        t_map = self._college_cfg.teacher_map()
        g_room = {str(g["id"]): str(g.get("room") or "") for g in inp.get("groups") or []}

        students = []
        for s in inp.get("students") or []:
            sid = str(s["id"])
            gid = str(assign.get(sid, ""))
            sext = self._college_cfg.student_ext.get(sid)
            adv_id = str(s.get("advisor") or "")
            adv_name = t_map[adv_id].name if adv_id in t_map else adv_id
            students.append(
                {
                    "student_id": sid,
                    "name": str(s.get("name") or ""),
                    "class_name": sext.class_name if sext else "",
                    "advisor": adv_name,
                    "group_id": gid,
                    "group_label": group_id_to_cn(gid) if gid else "",
                    "room": g_room.get(gid, ""),
                    "result": "",
                    "note": "",
                }
            )
        groups = []
        for g in inp.get("groups") or []:
            gid = str(g["id"])
            gext = self._college_cfg.group_ext.get(gid)
            tids = (
                [gext.chair_id, *gext.member_ids]
                if gext and gext.chair_id
                else [str(t) for t in g.get("teachers") or []]
            )
            tnames = [t_map[tid].name if tid in t_map else str(tid) for tid in tids if tid]
            groups.append(
                {
                    "group_id": gid,
                    "group_label": group_id_to_cn(gid),
                    "room": str(g.get("room") or ""),
                    "teachers": tnames,
                }
            )
        return {"students": students, "groups": groups}

    @staticmethod
    def _teacher_candidate_dict(t: TeacherDef, major_map: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": t.id,
            "name": t.name,
            "title": t.title,
            "status": t.status,
            "can_chair": t.can_chair,
            "major_names": [major_map[mid].name if mid in major_map else mid for mid in t.major_ids],
        }

    def _compute_allowed_modes(self, parsed: dict[str, Any]) -> list[str]:
        kind = str(parsed.get("kind") or "")
        base_modes = list(ALLOWED_MODES_BY_KIND.get(kind, []))
        students = parsed.get("students") or []
        groups = parsed.get("groups") or []
        teachers = parsed.get("teachers") or []
        reserves = parsed.get("reserve_teachers") or []

        allowed: list[str] = []
        for m in base_modes:
            if m in ("replace_students", "merge_students") and len(students) > 0:
                allowed.append(m)
            elif m == "import_panels" and (len(groups) > 0 or len(teachers) > 0 or len(reserves) > 0):
                allowed.append(m)
            elif m == "import_history_chairs":
                has_panel_teachers = any(bool(g.get("teachers")) for g in groups)
                if len(students) > 0 and len(groups) > 0 and has_panel_teachers:
                    allowed.append(m)
        return allowed

    def _analyze_advisors(
        self,
        parsed: dict[str, Any],
        *,
        advisor_overrides: dict[str, str],
    ) -> dict[str, Any]:
        """严格校对每名导入学生的指导老师：识别空白、同名多候选与校外导师，杜绝占位符或重名导致回避失效。"""
        cfg = self._college_cfg
        assert cfg is not None and self._snapshot is not None
        major_map = cfg.major_map()
        teacher_by_id = cfg.teacher_map()
        teachers_by_name: dict[str, list[TeacherDef]] = {}
        for t in cfg.teachers:
            teachers_by_name.setdefault(t.name, []).append(t)

        existing_advisors = {
            str(s["id"]): str(s.get("advisor") or "").strip()
            for s in (self._snapshot.get("input", {}).get("students") or [])
        }
        mapped_cols = parsed.get("mapped_columns") or {}
        has_advisor_col = "advisor" in mapped_cols

        resolved_by_sid: dict[str, str] = {}
        missing_advisors: list[dict[str, Any]] = []
        ambiguous_advisors: list[dict[str, Any]] = []
        external_advisors: list[dict[str, Any]] = []
        preserved_existing_count = 0

        for item in parsed.get("students") or []:
            sid = str(item.get("student_id") or "")
            name = str(item.get("name") or "")
            row = int(item.get("row") or 0)
            raw_adv = str(item.get("advisor") or "").strip()

            override = (
                advisor_overrides.get(sid)
                or advisor_overrides.get(f"row:{row}")
                or (advisor_overrides.get(raw_adv) if raw_adv else None)
            )
            if override is not None:
                ov = str(override).strip()
                if ov.startswith("external:"):
                    ext_label = ov[len("external:") :].strip()
                    if ext_label:
                        resolved_by_sid[sid] = ext_label
                        continue
                elif ov in teacher_by_id:
                    resolved_by_sid[sid] = ov
                    continue
                else:
                    missing_advisors.append(
                        {
                            "row": row,
                            "student_id": sid,
                            "student_name": name,
                            "class_name": str(item.get("class_name") or ""),
                            "reason": f"第 {row} 行指定的导师编号“{ov}”不在当前教师库中，请重新选择或显式确认校外导师。",
                        }
                    )
                    continue

            if not has_advisor_col:
                # 无导师列的历史表：若学号在当前项目已有已核准导师则保留，绝不用占位符覆盖
                prev_adv = existing_advisors.get(sid, "")
                if prev_adv:
                    resolved_by_sid[sid] = prev_adv
                    preserved_existing_count += 1
                else:
                    missing_advisors.append(
                        {
                            "row": row,
                            "student_id": sid,
                            "student_name": name,
                            "class_name": str(item.get("class_name") or ""),
                            "reason": f"来源表不含指导老师列，且学号 {sid}（{name}）在当前项目无已核准导师，请先补录导师编号或仅作历史/只读比对。",
                        }
                    )
                continue

            if not raw_adv:
                missing_advisors.append(
                    {
                        "row": row,
                        "student_id": sid,
                        "student_name": name,
                        "class_name": str(item.get("class_name") or ""),
                        "reason": f"第 {row} 行学生“{name}”（{sid}）的指导老师为空，禁止以占位符代替，请补录具体教师编号或显式确认校外导师。",
                    }
                )
                continue

            if raw_adv in teacher_by_id:
                resolved_by_sid[sid] = raw_adv
                continue

            matches = teachers_by_name.get(raw_adv, [])
            if len(matches) == 1:
                resolved_by_sid[sid] = matches[0].id
                continue
            if len(matches) > 1:
                ambiguous_advisors.append(
                    {
                        "row": row,
                        "student_id": sid,
                        "student_name": name,
                        "advisor_name": raw_adv,
                        "candidates": [self._teacher_candidate_dict(t, major_map) for t in matches],
                        "reason": f"第 {row} 行学生“{name}”（{sid}）的导师“{raw_adv}”对应 {len(matches)} 名同名教师，必须明确选择具体教师编号。",
                    }
                )
                continue

            # 项目教师库中查无此人：归入“待确认校外/非评委导师”，不可静默当成评委也不可强制加入评委池
            external_advisors.append(
                {
                    "row": row,
                    "student_id": sid,
                    "student_name": name,
                    "advisor_name": raw_adv,
                    "reason": f"第 {row} 行导师“{raw_adv}”不在本项目教师池中，请确认其为真实校外/非参评导师（不加入评委池）或改选本校教师编号。",
                }
            )
            resolved_by_sid[sid] = raw_adv

        return {
            "has_advisor_col": has_advisor_col,
            "resolved_by_sid": resolved_by_sid,
            "preserved_existing_count": preserved_existing_count,
            "missing_advisors": missing_advisors,
            "ambiguous_advisors": ambiguous_advisors,
            "external_advisors": external_advisors,
            "student_import_ready": (len(missing_advisors) == 0 and len(ambiguous_advisors) == 0),
        }

    def _analyze_history_import(
        self,
        parsed: dict[str, Any],
        *,
        chair_teacher_id_overrides: dict[str, str],
    ) -> dict[str, Any]:
        """全面核验历史组长导入可行性：含评委检查、未确认组长、同名组长编号、按学号匹配明细。"""
        cfg = self._college_cfg
        assert cfg is not None and self._snapshot is not None
        major_map = cfg.major_map()
        teacher_by_id = cfg.teacher_map()
        teachers_by_name: dict[str, list[TeacherDef]] = {}
        for t in cfg.teachers:
            teachers_by_name.setdefault(t.name, []).append(t)

        kind = str(parsed.get("kind") or "")
        groups = parsed.get("groups") or []
        students = parsed.get("students") or []
        existing_history = dict(cfg.history_link.chair_by_student)
        current_sids = {str(s["id"]): str(s.get("name") or "") for s in (self._snapshot.get("input", {}).get("students") or [])}

        has_panels = kind in HISTORY_COMPATIBLE_KINDS and len(groups) > 0 and any(bool(g.get("teachers")) for g in groups)
        if not has_panels:
            return {
                "eligible": False,
                "reason": f"来源表（{KIND_LABELS.get(kind, kind)}）不含答辩评委与分组信息，不能用于导入历史答辩组长关联。",
                "unconfirmed_chairs": [],
                "ambiguous_chair_teachers": [],
                "unmatched_chair_teachers": [],
                "resolved_chair_id_by_group": {},
                "matched_count": 0,
                "missing_count": len(current_sids),
                "unknown_count": 0,
                "conflict_count": 0,
                "changed_count": 0,
                "existing_history_count": len(existing_history),
                "existing_source_label": cfg.history_link.source_label,
                "matched_chair_by_student": {},
                "missing_student_ids": sorted(current_sids.keys())[:20],
                "unknown_student_ids": [],
                "changed_students": [],
                "can_apply_history": False,
            }

        unconfirmed_chairs = list(parsed.get("unconfirmed_chairs") or [])
        ambiguous_chair_teachers: list[dict[str, Any]] = []
        unmatched_chair_teachers: list[dict[str, Any]] = []
        resolved_chair_id_by_group: dict[str, str] = {}

        for g in groups:
            gid = str(g.get("group_id") or "")
            g_label = str(g.get("group_label") or gid)
            if not g.get("chair_confirmed") or not g.get("chair_name"):
                continue
            c_name = str(g["chair_name"]).strip()
            ov_tid = (
                chair_teacher_id_overrides.get(gid)
                or chair_teacher_id_overrides.get(g_label)
                or chair_teacher_id_overrides.get(c_name)
            )
            if ov_tid:
                ov_clean = str(ov_tid).strip()
                if ov_clean in teacher_by_id:
                    resolved_chair_id_by_group[gid] = ov_clean
                    continue
                if ov_clean.startswith("external_chair:"):
                    ext_id = ov_clean[len("external_chair:") :].strip()
                    if ext_id:
                        resolved_chair_id_by_group[gid] = ext_id
                        continue
                unmatched_chair_teachers.append(
                    {
                        "group_id": gid,
                        "group_label": g_label,
                        "chair_name": c_name,
                        "reason": f"{g_label} 指定的组长编号“{ov_clean}”不存在于当前教师库中。",
                    }
                )
                continue

            if c_name in teacher_by_id:
                resolved_chair_id_by_group[gid] = c_name
                continue
            matches = teachers_by_name.get(c_name, [])
            if len(matches) == 1:
                resolved_chair_id_by_group[gid] = matches[0].id
            elif len(matches) > 1:
                ambiguous_chair_teachers.append(
                    {
                        "group_id": gid,
                        "group_label": g_label,
                        "chair_name": c_name,
                        "candidates": [self._teacher_candidate_dict(t, major_map) for t in matches],
                        "reason": f"{g_label} 组长“{c_name}”存在 {len(matches)} 名同名教师，必须指定具体教师编号，禁止用姓名冒充编号。",
                    }
                )
            else:
                unmatched_chair_teachers.append(
                    {
                        "group_id": gid,
                        "group_label": g_label,
                        "chair_name": c_name,
                        "reason": f"{g_label} 组长“{c_name}”不在当前教师库中，请关联已有教师编号或确认其为历届已离任/场外组长。",
                    }
                )

        matched_chair_by_student: dict[str, str] = {}
        unknown_student_ids: list[str] = []
        seen_history_sids: set[str] = set()
        conflict_students: list[dict[str, Any]] = []

        for s in students:
            sid = str(s.get("student_id") or "")
            gid = str(s.get("group_id") or "")
            if not sid:
                continue
            seen_history_sids.add(sid)
            if sid not in current_sids:
                unknown_student_ids.append(sid)
                continue
            cid = resolved_chair_id_by_group.get(gid)
            if cid:
                if sid in matched_chair_by_student and matched_chair_by_student[sid] != cid:
                    conflict_students.append(
                        {"student_id": sid, "name": current_sids[sid], "chairs": [matched_chair_by_student[sid], cid]}
                    )
                else:
                    matched_chair_by_student[sid] = cid

        missing_student_ids = sorted(sid for sid in current_sids if sid not in seen_history_sids)
        changed_students: list[dict[str, Any]] = []
        added_count = 0
        for sid, new_cid in sorted(matched_chair_by_student.items()):
            old_cid = existing_history.get(sid)
            if old_cid is None:
                added_count += 1
            elif old_cid != new_cid:
                changed_students.append(
                    {
                        "student_id": sid,
                        "name": current_sids.get(sid, ""),
                        "old_chair_id": old_cid,
                        "new_chair_id": new_cid,
                    }
                )

        existing_hl = cfg.history_link
        project_cohort = int((self._snapshot.get("meta") or {}).get("cohort") or 2026) if self._snapshot else 2026
        existing_stage = str(existing_hl.source_stage or "")
        existing_round = existing_hl.source_round
        existing_cohort = existing_hl.source_cohort
        existing_mixed = bool(getattr(existing_hl, "source_mixed_untraceable", False))
        existing_unknown = bool(existing_history) and (
            existing_mixed
            or existing_stage not in ("proposal", "defense")
            or existing_round is None
        )
        retained_on_merge_count = sum(1 for sid in existing_history if sid not in matched_chair_by_student)
        deactivated_on_switch_count = retained_on_merge_count
        missing_after_switch_count = sum(1 for sid in current_sids if sid not in matched_chair_by_student)

        mixed_warning = ""
        if existing_mixed:
            mixed_warning = "当前项目已有历史记录标记为混合来源且无法追溯原始阶段/次数，请重新核对或明确确认切换为单一新来源。"
        elif existing_unknown:
            mixed_warning = "当前项目已有历史记录缺少明确的阶段或次数来源信息，禁止默认按学号补录合并，请先核对或明确确认切换来源。"

        can_apply_history = (
            len(unconfirmed_chairs) == 0
            and len(ambiguous_chair_teachers) == 0
            and len(unmatched_chair_teachers) == 0
            and len(conflict_students) == 0
            and len(matched_chair_by_student) > 0
        )

        return {
            "eligible": True,
            "reason": "" if len(matched_chair_by_student) > 0 or unconfirmed_chairs or ambiguous_chair_teachers else "历史表与当前项目学生学号零交集，无法建立有效历史组长关联。",
            "unconfirmed_chairs": unconfirmed_chairs,
            "ambiguous_chair_teachers": ambiguous_chair_teachers,
            "unmatched_chair_teachers": unmatched_chair_teachers,
            "resolved_chair_id_by_group": resolved_chair_id_by_group,
            "matched_count": len(matched_chair_by_student),
            "missing_count": len(missing_student_ids),
            "unknown_count": len(unknown_student_ids),
            "conflict_count": len(conflict_students),
            "added_count": added_count,
            "changed_count": len(changed_students),
            "retained_on_merge_count": retained_on_merge_count,
            "deactivated_on_switch_count": deactivated_on_switch_count,
            "missing_after_switch_count": missing_after_switch_count,
            "existing_history_count": len(existing_history),
            "existing_source_label": existing_hl.source_label,
            "existing_source_desc": existing_hl.format_source_desc(fallback_cohort=project_cohort) if existing_history else "",
            "existing_source_cohort": existing_cohort if existing_cohort is not None else (project_cohort if existing_history and not existing_unknown else None),
            "existing_source_stage": existing_stage,
            "existing_source_round": existing_round,
            "existing_source_unknown": existing_unknown,
            "existing_source_mixed_untraceable": existing_mixed,
            "mixed_warning": mixed_warning,
            "matched_chair_by_student": matched_chair_by_student,
            "missing_student_ids": missing_student_ids[:20],
            "unknown_student_ids": unknown_student_ids[:20],
            "changed_students": changed_students[:20],
            "conflicts": conflict_students[:20],
            "can_apply_history": can_apply_history,
        }

    def _compute_impact_summary(self, parsed: dict[str, Any]) -> dict[str, Any]:
        """计算替换/合并对当前学生人数与已锁定学生的影响，供确认前明确提示。"""
        assert self._snapshot is not None
        cur_students = self._snapshot.get("input", {}).get("students") or []
        cur_ids = {str(s["id"]) for s in cur_students}
        cur_locked_ids = {str(s["id"]) for s in cur_students if s.get("locked")}
        new_ids = {str(s["student_id"]) for s in (parsed.get("students") or []) if s.get("student_id")}

        removed_on_replace = cur_ids - new_ids
        added_ids = new_ids - cur_ids
        preserved_locked_on_replace = cur_locked_ids & new_ids
        removed_locked_on_replace = cur_locked_ids - new_ids

        return {
            "before_student_count": len(cur_ids),
            "incoming_student_count": len(new_ids),
            "replace_after_count": len(new_ids),
            "replace_removed_count": len(removed_on_replace),
            "replace_added_count": len(added_ids),
            "merge_after_count": len(cur_ids | new_ids),
            "merge_added_count": len(added_ids),
            "before_locked_count": len(cur_locked_ids),
            "replace_preserved_locked_count": len(preserved_locked_on_replace),
            "replace_removed_locked_count": len(removed_locked_on_replace),
            "replace_removed_locked_ids": sorted(removed_locked_on_replace)[:15],
        }

    def _build_preview_envelope(
        self,
        *,
        source_kind: str,
        source_path: str,
        content_hash: str,
        parsed: dict[str, Any],
        cur_token: str,
        cur_fp: str,
        cur_src: dict[str, Any],
        advisor_overrides: dict[str, str],
        chair_overrides: dict[str, str],
        chair_teacher_id_overrides: dict[str, str],
    ) -> dict[str, Any]:
        diff_vs_cur = None
        if parsed.get("students") and cur_src["students"]:
            diff_vs_cur = compare_parsed_sources(
                cur_src,
                parsed,
                label_a="当前工作区",
                label_b=(
                    f"{parsed.get('filename', 'Excel')} / {parsed.get('sheet', '')}"
                    if source_kind == "excel"
                    else "粘贴表格"
                ),
            )

        allowed_modes = self._compute_allowed_modes(parsed)
        advisor_analysis = self._analyze_advisors(parsed, advisor_overrides=advisor_overrides)
        history_analysis = self._analyze_history_import(
            parsed, chair_teacher_id_overrides=chair_teacher_id_overrides
        )
        impact_summary = self._compute_impact_summary(parsed)

        # 生成新预览前立即清理该会话全部旧导入预览，防止旧预览被重放
        pid = f"IMP-{uuid.uuid4().hex[:10]}"
        with self._lock:
            self._import_previews.clear()
            self._import_previews[pid] = _ImportPreviewRecord(
                preview_id=pid,
                session_token=cur_token,
                state_fingerprint=cur_fp,
                source_kind=source_kind,
                source_path=source_path,
                content_hash=content_hash,
                parsed=parsed,
                diff_vs_current=diff_vs_cur,
                advisor_analysis=advisor_analysis,
                history_analysis=history_analysis,
                impact_summary=impact_summary,
                allowed_modes=allowed_modes,
                advisor_overrides=dict(advisor_overrides),
                chair_overrides=dict(chair_overrides),
                chair_teacher_id_overrides=dict(chair_teacher_id_overrides),
            )

        # 计算各模式当前是否已就绪（供前端按钮精确控制，不出现“误以为可点”假象）
        base_ok = bool(parsed.get("can_apply"))
        mode_readiness: dict[str, dict[str, Any]] = {}
        for m in VALID_IMPORT_MODES:
            if m not in allowed_modes:
                mode_readiness[m] = {
                    "allowed": False,
                    "ready": False,
                    "reason": f"来源表（{KIND_LABELS.get(str(parsed.get('kind')), parsed.get('kind'))}）不支持“{MODE_LABELS[m]}”。",
                }
            elif m in ("replace_students", "merge_students"):
                if not base_ok:
                    mode_readiness[m] = {"allowed": True, "ready": False, "reason": "存在未解决的表格错误、歧义列或未识别专业。"}
                elif not advisor_analysis["student_import_ready"]:
                    mode_readiness[m] = {"allowed": True, "ready": False, "reason": "存在空白导师或同名多候选导师，请先明确选择教师编号。"}
                else:
                    mode_readiness[m] = {"allowed": True, "ready": True, "reason": ""}
            elif m == "import_panels":
                mode_readiness[m] = {
                    "allowed": True,
                    "ready": base_ok,
                    "reason": "" if base_ok else "存在未解决的表格错误，无法导入教师分组。",
                }
            elif m == "import_history_chairs":
                # 导入历史组长允许缺专业/无导师列，只受硬错误（如重复学号/缺学号）与历史组长校验约束
                has_hard_err = len(parsed.get("errors") or []) > 0
                if has_hard_err:
                    mode_readiness[m] = {"allowed": True, "ready": False, "reason": "历史表存在学号错误或公式错误，请先修正。"}
                elif not history_analysis["can_apply_history"]:
                    reason = (
                        "请先逐组确认答辩组长"
                        if history_analysis["unconfirmed_chairs"]
                        else (
                            "存在同名历史组长，请明确指定教师编号"
                            if history_analysis["ambiguous_chair_teachers"]
                            else (
                                "存在未关联到教师库的历史组长，请确认编号"
                                if history_analysis["unmatched_chair_teachers"]
                                else (history_analysis.get("reason") or "未匹配到有效历史记录")
                            )
                        )
                    )
                    mode_readiness[m] = {"allowed": True, "ready": False, "reason": reason}
                else:
                    mode_readiness[m] = {"allowed": True, "ready": True, "reason": ""}

        # 推荐默认历史来源阶段/次数（绝不默认抄当前项目的同阶段同次数）
        meta = self._snapshot.get("meta") or {} if self._snapshot else {}
        cur_stage = str(meta.get("stage") or "defense")
        cur_round = int(meta.get("round") or 1)
        if cur_round >= 2:
            suggested_hist_stage = cur_stage
            suggested_hist_round = cur_round - 1
        else:
            suggested_hist_stage = "proposal"
            suggested_hist_round = 1

        return _ok(
            {
                "preview_id": pid,
                "content_hash": content_hash,
                "parsed": parsed,
                "diff_vs_current": diff_vs_cur,
                "allowed_modes": allowed_modes,
                "mode_readiness": mode_readiness,
                "advisor_analysis": {
                    k: v for k, v in advisor_analysis.items() if k != "resolved_by_sid"
                },
                "history_analysis": {
                    k: v for k, v in history_analysis.items() if k != "matched_chair_by_student"
                },
                "impact_summary": impact_summary,
                "suggested_history_source": {
                    "stage": suggested_hist_stage,
                    "round": suggested_hist_round,
                },
            }
        )

    def preview_excel_import(
        self,
        path: str | Path,
        *,
        sheet_name: str | None = None,
        column_overrides: dict[str, str] | None = None,
        major_overrides: dict[str, str] | None = None,
        chair_overrides: dict[str, str] | None = None,
        advisor_overrides: dict[str, str] | None = None,
        chair_teacher_id_overrides: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            if not self._is_open or self._snapshot is None:
                return _err("NO_OPEN_PROJECT", "请先打开或新建一个学院项目后再导入 Excel")
            if self._is_legacy or self._college_cfg is None:
                return _err("LEGACY_READ_ONLY", "旧版只读兼容项目禁止导入，请先另存为学院项目")
            majors = list(self._college_cfg.majors)
            expected_cohort = int(self._snapshot["meta"].get("cohort") or 2026)
            cur_token = self._session_token
            cur_fp = _compute_state_fingerprint(self._snapshot, self._college_cfg)
            cur_src = self._build_current_source_snapshot()

        parsed = parse_excel_sheet(
            path,
            sheet_name=sheet_name,
            majors=majors,
            expected_cohort=expected_cohort,
            column_overrides=column_overrides,
            major_overrides=major_overrides,
            chair_overrides=chair_overrides,
        )
        if not parsed.get("ok"):
            return _err(
                str(parsed.get("error_code") or "IMPORT_PARSE_FAILED"),
                str(parsed.get("message") or "解析工作簿失败"),
                details={"structure": parsed.get("structure")},
            )

        p = Path(path)
        try:
            st_stat = p.stat()
            content_hash = _sha256_text(
                f"{p.resolve()}|{st_stat.st_size}|{st_stat.st_mtime_ns}|{parsed.get('sheet', '')}"
            )
        except OSError:
            content_hash = _sha256_text(str(path))

        return self._build_preview_envelope(
            source_kind="excel",
            source_path=str(path),
            content_hash=content_hash,
            parsed=parsed,
            cur_token=cur_token,
            cur_fp=cur_fp,
            cur_src=cur_src,
            advisor_overrides=advisor_overrides or {},
            chair_overrides=chair_overrides or {},
            chair_teacher_id_overrides=chair_teacher_id_overrides or {},
        )

    def preview_paste_import(
        self,
        raw_text: str,
        *,
        column_overrides: dict[str, str] | None = None,
        major_overrides: dict[str, str] | None = None,
        advisor_overrides: dict[str, str] | None = None,
        chair_overrides: dict[str, str] | None = None,
        chair_teacher_id_overrides: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            if not self._is_open or self._snapshot is None:
                return _err("NO_OPEN_PROJECT", "请先打开或新建一个学院项目后再粘贴导入")
            if self._is_legacy or self._college_cfg is None:
                return _err("LEGACY_READ_ONLY", "旧版只读兼容项目禁止导入，请先另存为学院项目")
            majors = list(self._college_cfg.majors)
            cur_token = self._session_token
            cur_fp = _compute_state_fingerprint(self._snapshot, self._college_cfg)
            cur_src = self._build_current_source_snapshot()

        parsed = parse_pasted_table(
            raw_text,
            majors=majors,
            column_overrides=column_overrides,
            major_overrides=major_overrides,
        )
        if not parsed.get("ok"):
            return _err(
                str(parsed.get("error_code") or "PASTE_PARSE_FAILED"),
                str(parsed.get("message") or "粘贴内容解析失败"),
            )

        return self._build_preview_envelope(
            source_kind="paste",
            source_path="",
            content_hash=_sha256_text(raw_text),
            parsed=parsed,
            cur_token=cur_token,
            cur_fp=cur_fp,
            cur_src=cur_src,
            advisor_overrides=advisor_overrides or {},
            chair_overrides=chair_overrides or {},
            chair_teacher_id_overrides=chair_teacher_id_overrides or {},
        )

    def cancel_import_preview(self, preview_id: str | None = None) -> dict[str, Any]:
        with self._lock:
            if preview_id:
                self._import_previews.pop(preview_id, None)
            else:
                self._import_previews.clear()
        return _ok({"cancelled": True})

    def apply_import_preview(
        self,
        preview_id: str,
        *,
        mode: str = "replace_students",
        preserve_locks: bool = True,
        confirm_external_advisors: bool = False,
        history_source_cohort: int | None = None,
        history_source_stage: str | None = None,
        history_source_round: int | None = None,
        history_merge_policy: str = "merge",  # "merge" | "replace"
        confirm_switch_source: bool = False,
        expected_content_hash: str | None = None,
    ) -> dict[str, Any]:
        """在隔离候选上执行全部业务与安全校验，通过后再一次性提交工作区；任何拦截均保持原工作区/撤销/分组/历史零改动。"""
        with self._lock:
            try:
                self._check_not_writing()
            except Exception as exc:
                return _err("WRITE_IN_PROGRESS", str(exc))

            if not self._is_open or self._snapshot is None or self._college_cfg is None:
                return _err("NO_OPEN_PROJECT", "当前没有打开学院项目")
            if self._is_legacy:
                return _err("LEGACY_READ_ONLY", "旧版只读兼容项目禁止导入修改")
            if mode not in VALID_IMPORT_MODES:
                return _err("INVALID_IMPORT_MODE", f"不支持的导入目标模式：{mode}")

            rec = self._import_previews.get(preview_id)
            if rec is None or rec.consumed:
                return _err("PREVIEW_NOT_FOUND", "该导入预览已过期或已失效，请重新预览后再确认")
            cur_fp = _compute_state_fingerprint(self._snapshot, self._college_cfg)
            if rec.session_token != self._session_token or rec.state_fingerprint != cur_fp:
                return _err("STALE_PREVIEW", "工作区状态已发生变化，该导入预览已自动失效，请重新预览")
            if expected_content_hash is not None and expected_content_hash != rec.content_hash:
                return _err("STALE_PREVIEW", "粘贴或导入内容在预览后已被修改，旧预览已失效，请先重新解析预览")

            parsed = rec.parsed
            detected_kind = str(parsed.get("kind") or "")
            if mode not in rec.allowed_modes:
                return _err(
                    "IMPORT_MODE_MISMATCH",
                    f"导入类型不匹配：当前文件识别为“{KIND_LABELS.get(detected_kind, detected_kind)}”，"
                    f"禁止按“{MODE_LABELS[mode]}”写入（已拦截，原项目数据未受影响）。",
                    details={"detected_kind": detected_kind, "requested_mode": mode, "allowed_modes": rec.allowed_modes},
                )

            # 在隔离候选副本上执行写入，校验全部通过前绝不触碰 self._snapshot / self._college_cfg
            cand_snap = deepcopy(self._snapshot)
            cand_cfg = deepcopy(self._college_cfg)

            if mode == "import_history_chairs":
                if parsed.get("errors"):
                    return _err(
                        "IMPORT_HAS_BLOCKING_ISSUES",
                        "历史表存在学号错误或公式错误，请先修正后再导入。",
                        details={"errors": parsed.get("errors", [])},
                    )
                ha = rec.history_analysis
                if not ha.get("eligible"):
                    return _err(
                        "HISTORY_SOURCE_NO_PANELS",
                        str(ha.get("reason") or "来源表不含答辩评委信息，禁止用于导入历史答辩组长关联。"),
                    )
                if ha.get("unconfirmed_chairs"):
                    return _err(
                        "UNCONFIRMED_CHAIRS",
                        "历史分组块表未明确标注每组答辩组长，请先逐组确认组长后再导入（禁止默认第一行为组长）。",
                        details={"unconfirmed_chairs": ha["unconfirmed_chairs"]},
                    )
                if ha.get("ambiguous_chair_teachers"):
                    return _err(
                        "AMBIGUOUS_CHAIR_TEACHER",
                        "历史组长存在同名教师，请明确选择具体教师编号（禁止以姓名冒充教师编号）。",
                        details={"ambiguous_chair_teachers": ha["ambiguous_chair_teachers"]},
                    )
                if ha.get("unmatched_chair_teachers"):
                    return _err(
                        "UNMATCHED_CHAIR_TEACHER",
                        "存在未关联到教师库的历史组长，请先选择对应教师编号或确认历届场外组长。",
                        details={"unmatched_chair_teachers": ha["unmatched_chair_teachers"]},
                    )
                if ha.get("conflict_count", 0) > 0:
                    return _err(
                        "HISTORY_CONFLICT",
                        "历史表同一学号存在冲突的历史组长记录，请核对后再导入。",
                        details={"conflicts": ha.get("conflicts", [])},
                    )
                matched_map: dict[str, str] = dict(ha.get("matched_chair_by_student") or {})
                if not matched_map:
                    return _err(
                        "EMPTY_HISTORY_MATCH",
                        "未能按学号匹配到任何有效历史答辩组长关联（0 条），已拒绝写入以保护原有历史记录。",
                    )

                if history_source_stage not in ("proposal", "defense"):
                    return _err(
                        "MISSING_HISTORY_SOURCE_META",
                        "请明确选择历史来源阶段（开题答辩 / 毕业论文答辩），系统不默认沿用当前项目阶段。",
                    )
                if not isinstance(history_source_round, int) or isinstance(history_source_round, bool) or history_source_round < 1:
                    return _err(
                        "MISSING_HISTORY_SOURCE_META",
                        "请明确选择历史来源次数（如第 1 次 / 第 2 次）。",
                    )
                project_cohort = int((cand_snap.get("meta") or {}).get("cohort") or 2026)
                if history_source_cohort is None:
                    target_cohort = project_cohort
                elif isinstance(history_source_cohort, int) and not isinstance(history_source_cohort, bool) and history_source_cohort >= 2000:
                    target_cohort = int(history_source_cohort)
                else:
                    return _err(
                        "MISSING_HISTORY_SOURCE_META",
                        "历史来源届别无效，请输入正确的四位年份届别（如 2027）。",
                    )
                if history_merge_policy not in ("merge", "replace"):
                    return _err("INVALID_HISTORY_POLICY", f"无效的历史合并策略：{history_merge_policy}")

                existing_hl = cand_cfg.history_link
                existing_map = dict(existing_hl.chair_by_student)
                src_stage_cn = STAGE_LABELS.get(history_source_stage, history_source_stage)
                src_round_cn = ROUND_LABELS.get(history_source_round, f"第{history_source_round}次")
                new_source_desc = f"{target_cohort}届 {src_round_cn}{src_stage_cn}"
                new_label = f"{target_cohort}届{src_round_cn}{src_stage_cn}（{parsed.get('filename', 'Excel')} / {parsed.get('sheet', '')}）"

                existing_mixed = bool(getattr(existing_hl, "source_mixed_untraceable", False))
                existing_stage = str(existing_hl.source_stage or "")
                existing_round = existing_hl.source_round
                existing_cohort = (
                    existing_hl.source_cohort
                    if existing_hl.source_cohort is not None
                    else project_cohort
                )
                old_source_desc = existing_hl.format_source_desc(fallback_cohort=project_cohort) if existing_map else ""

                deactivated_count = sum(1 for sid in existing_map if sid not in matched_map)
                added_count = sum(1 for sid in matched_map if sid not in existing_map)
                changed_count = sum(
                    1 for sid, cid in matched_map.items()
                    if sid in existing_map and existing_map[sid] != cid
                )
                retained_count = deactivated_count
                total_students_cnt = len(cand_snap.get("input", {}).get("students") or [])

                # 单一生效来源模型严格门禁：已有历史记录时，仅同届、同阶段、同次数且来源清晰才允许 merge 补录
                if existing_map and history_merge_policy == "merge":
                    if existing_mixed:
                        return _err(
                            "HISTORY_SOURCE_MIXED_UNTRACEABLE",
                            "既有历史记录已混有不同来源且无法追溯，禁止继续按学号合并。请取消后重新核对，或明确确认切换为单一新来源。",
                            details={
                                "old_source": old_source_desc,
                                "new_source": new_source_desc,
                                "existing_count": len(existing_map),
                                "matched_count": len(matched_map),
                                "deactivated_count": deactivated_count,
                                "switch_required": True,
                            },
                        )
                    if existing_stage not in ("proposal", "defense") or existing_round is None:
                        return _err(
                            "HISTORY_SOURCE_UNKNOWN",
                            "既有历史记录缺少明确的阶段或次数来源信息，禁止默认按学号合并（防止不同来源混标）。请取消后核对，或明确确认切换为单一新来源。",
                            details={
                                "old_source": old_source_desc,
                                "new_source": new_source_desc,
                                "existing_count": len(existing_map),
                                "matched_count": len(matched_map),
                                "deactivated_count": deactivated_count,
                                "switch_required": True,
                            },
                        )
                    if (existing_cohort, existing_stage, int(existing_round)) != (
                        target_cohort,
                        history_source_stage,
                        int(history_source_round),
                    ):
                        return _err(
                            "HISTORY_SOURCE_MISMATCH",
                            f"历史来源不一致，禁止默认合并：当前生效历史为“{old_source_desc}”（{len(existing_map)} 人），"
                            f"本次导入为“{new_source_desc}”（匹配 {len(matched_map)} 人）。"
                            f"若确认切换来源，原未匹配的 {deactivated_count} 人将不再生效并标为“缺少该轮历史”。",
                            details={
                                "old_source": old_source_desc,
                                "old_source_cohort": existing_cohort,
                                "old_source_stage": existing_stage,
                                "old_source_round": int(existing_round),
                                "new_source": new_source_desc,
                                "new_source_cohort": target_cohort,
                                "new_source_stage": history_source_stage,
                                "new_source_round": int(history_source_round),
                                "existing_count": len(existing_map),
                                "matched_count": len(matched_map),
                                "deactivated_count": deactivated_count,
                                "missing_after_switch_count": max(0, total_students_cnt - len(matched_map)),
                                "switch_required": True,
                            },
                        )

                if existing_map and history_merge_policy == "replace" and not confirm_switch_source:
                    return _err(
                        "CONFIRM_HISTORY_REPLACE_REQUIRED",
                        f"切换历史来源需显式确认：当前为“{old_source_desc}”（{len(existing_map)} 人），"
                        f"切换为“{new_source_desc}”后仅启用本次匹配的 {len(matched_map)} 人，"
                        f"其余 {deactivated_count} 人将不再生效并标为“缺少该轮历史”。",
                        details={
                            "old_source": old_source_desc,
                            "new_source": new_source_desc,
                            "existing_count": len(existing_map),
                            "existing_source": existing_hl.source_label,
                            "matched_count": len(matched_map),
                            "deactivated_count": deactivated_count,
                            "missing_after_switch_count": max(0, total_students_cnt - len(matched_map)),
                        },
                    )

                switched_source = False
                if history_merge_policy == "merge":
                    final_map = dict(existing_map)
                    final_map.update(matched_map)
                else:
                    switched_source = bool(existing_map)
                    final_map = dict(matched_map)

                cand_cfg.history_link = HistoryLinkConfig(
                    checked=True,
                    source_label=new_label,
                    source_cohort=target_cohort,
                    source_stage=history_source_stage,
                    source_round=int(history_source_round),
                    source_rev=None,
                    source_project_id="",
                    source_mixed_untraceable=False,
                    chair_by_student=final_map,
                )

                # 仅改历史：不替换学生、不动锁、不清空现有分组结果与撤销栈，只使原审查凭证失效
                self._college_cfg = cand_cfg
                rec.consumed = True
                self._invalidate_audit_and_previews(clear_result=False, clear_undo=False)
                return _ok(
                    {
                        "applied_mode": mode,
                        "policy": history_merge_policy,
                        "switched_source": switched_source,
                        "matched_history_chairs": len(matched_map),
                        "total_history_chairs": len(final_map),
                        "added_count": added_count if history_merge_policy == "merge" else len(final_map),
                        "changed_count": changed_count if history_merge_policy == "merge" else 0,
                        "retained_count": retained_count if history_merge_policy == "merge" else 0,
                        "deactivated_count": deactivated_count if switched_source else 0,
                        "missing_history_count": max(0, total_students_cnt - len(final_map)),
                        "history_source_cohort": target_cohort,
                        "history_source_stage": history_source_stage,
                        "history_source_round": int(history_source_round),
                        "state": self.build_view_state(),
                    }
                )

            if mode == "import_panels":
                if not parsed.get("can_apply"):
                    return _err(
                        "IMPORT_HAS_BLOCKING_ISSUES",
                        "教师分组表存在未解决错误，无法导入。",
                        details={"errors": parsed.get("errors", [])},
                    )
                teachers_by_name: dict[str, list[TeacherDef]] = {}
                for t in cand_cfg.teachers:
                    teachers_by_name.setdefault(t.name, []).append(t)
                existing_ids = {t.id for t in cand_cfg.teachers}
                next_idx = 1

                def _alloc_tid() -> str:
                    nonlocal next_idx
                    while f"T{next_idx:03d}" in existing_ids:
                        next_idx += 1
                    tid = f"T{next_idx:03d}"
                    existing_ids.add(tid)
                    return tid

                added_formal = 0
                added_reserve = 0
                updated_groups = 0
                name_used_ids: set[str] = set()

                if detected_kind == "panels":
                    for g_info in parsed.get("groups") or []:
                        gid = str(g_info["group_id"])
                        chair_name = str(g_info.get("chair_name") or "").strip()
                        member_names = [str(m).strip() for m in (g_info.get("member_names") or []) if str(m).strip()]
                        resolved_tids: list[str] = []
                        for is_chair, nm in [(True, chair_name), *[(False, m) for m in member_names]]:
                            if not nm:
                                continue
                            candidates = [t for t in teachers_by_name.get(nm, []) if t.id not in name_used_ids]
                            if len(candidates) == 1:
                                t_obj = candidates[0]
                                if is_chair:
                                    t_obj.can_chair = True
                                t_obj.status = "formal"
                                tid = t_obj.id
                            else:
                                tid = _alloc_tid()
                                new_t = TeacherDef(
                                    id=tid,
                                    name=nm,
                                    major_ids=[],
                                    title="",
                                    can_chair=is_chair,
                                    status="formal",
                                )
                                cand_cfg.teachers.append(new_t)
                                teachers_by_name.setdefault(nm, []).append(new_t)
                                added_formal += 1
                            name_used_ids.add(tid)
                            resolved_tids.append(tid)

                        g_match = next(
                            (g for g in cand_snap["input"]["groups"] if str(g["id"]) == gid),
                            None,
                        )
                        if g_match is not None and len(resolved_tids) == 3:
                            if g_info.get("room"):
                                g_match["room"] = g_info["room"]
                            g_match["teachers"] = list(resolved_tids)
                            gext = cand_cfg.group_ext.setdefault(gid, GroupExtDef(group_id=gid))
                            gext.chair_id = resolved_tids[0]
                            gext.member_ids = resolved_tids[1:3]
                            if g_info.get("secretary"):
                                gext.secretary = g_info["secretary"]
                            updated_groups += 1
                else:  # flat_teacher
                    # 按组别聚合正式教师（严格遵守组长 + 2 名组员）
                    by_gid: dict[str, dict[str, Any]] = {}
                    for t_rec in parsed.get("teachers") or []:
                        nm = str(t_rec.get("name") or "").strip()
                        gid = str(t_rec.get("group_id") or "")
                        if not nm:
                            continue
                        candidates = [t for t in teachers_by_name.get(nm, []) if t.id not in name_used_ids]
                        is_chair = str(t_rec.get("role") or "") == "答辩组长"
                        if len(candidates) == 1:
                            t_obj = candidates[0]
                            if is_chair:
                                t_obj.can_chair = True
                            t_obj.status = "formal"
                            tid = t_obj.id
                        else:
                            tid = _alloc_tid()
                            new_t = TeacherDef(
                                id=tid,
                                name=nm,
                                major_ids=[],
                                title="",
                                can_chair=is_chair,
                                status="formal",
                            )
                            cand_cfg.teachers.append(new_t)
                            teachers_by_name.setdefault(nm, []).append(new_t)
                            added_formal += 1
                        name_used_ids.add(tid)
                        if gid:
                            slot = by_gid.setdefault(gid, {"chair": None, "members": [], "room": t_rec.get("room", "")})
                            if is_chair and slot["chair"] is None:
                                slot["chair"] = tid
                            else:
                                slot["members"].append(tid)
                    for gid, slot in by_gid.items():
                        g_match = next(
                            (g for g in cand_snap["input"]["groups"] if str(g["id"]) == gid),
                            None,
                        )
                        if g_match is not None and slot["chair"] and len(slot["members"]) == 2:
                            if slot["room"]:
                                g_match["room"] = slot["room"]
                            g_match["teachers"] = [slot["chair"], *slot["members"]]
                            gext = cand_cfg.group_ext.setdefault(gid, GroupExtDef(group_id=gid))
                            gext.chair_id = slot["chair"]
                            gext.member_ids = list(slot["members"])
                            updated_groups += 1

                for rt in parsed.get("reserve_teachers") or []:
                    nm = str(rt.get("name") or "").strip()
                    if not nm:
                        continue
                    if not teachers_by_name.get(nm):
                        tid = _alloc_tid()
                        new_t = TeacherDef(
                            id=tid,
                            name=nm,
                            major_ids=[],
                            title="",
                            can_chair=False,
                            status="reserve",
                        )
                        cand_cfg.teachers.append(new_t)
                        teachers_by_name.setdefault(nm, []).append(new_t)
                        added_reserve += 1

                if added_formal == 0 and added_reserve == 0 and updated_groups == 0:
                    return _err(
                        "NO_APPLICABLE_PANEL_RECORDS",
                        "未解析到任何可导入的教师或答辩组记录，已拦截并保持原工作区不变。",
                    )

                self._snapshot = cand_snap
                self._college_cfg = cand_cfg
                rec.consumed = True
                self._invalidate_audit_and_previews(clear_result=False, clear_undo=True)
                return _ok(
                    {
                        "applied_mode": mode,
                        "updated_groups": updated_groups,
                        "added_formal_teachers": added_formal,
                        "added_reserve_teachers": added_reserve,
                        "state": self.build_view_state(),
                    }
                )

            # 学生导入模式：replace_students / merge_students
            incoming_students = parsed.get("students") or []
            if not incoming_students:
                return _err(
                    "EMPTY_STUDENT_IMPORT",
                    "来源表有效学生记录为 0 人，禁止清空当前学生名单。",
                )
            if not parsed.get("can_apply"):
                return _err(
                    "IMPORT_HAS_BLOCKING_ISSUES",
                    "预览存在未解决的表格错误、歧义列或未识别专业，请先核对处理后再确认导入。",
                    details={
                        "errors": parsed.get("errors", []),
                        "ambiguous_columns": parsed.get("ambiguous_columns", []),
                        "unmatched_majors": parsed.get("unmatched_majors", []),
                        "disabled_majors": parsed.get("disabled_majors", []),
                    },
                )

            aa = rec.advisor_analysis
            if aa["missing_advisors"]:
                return _err(
                    "BLANK_ADVISOR",
                    f"存在 {len(aa['missing_advisors'])} 名学生缺少指导老师（禁止自动填充占位符），请先补录导师编号或显式确认校外导师。",
                    details={"missing_advisors": aa["missing_advisors"][:20]},
                )
            if aa["ambiguous_advisors"]:
                return _err(
                    "AMBIGUOUS_ADVISOR",
                    f"存在 {len(aa['ambiguous_advisors'])} 名学生的导师姓名命中多位同名教师，必须明确选择具体教师编号以保障回避有效。",
                    details={"ambiguous_advisors": aa["ambiguous_advisors"][:20]},
                )
            if aa["external_advisors"] and not confirm_external_advisors:
                return _err(
                    "EXTERNAL_ADVISOR_CONFIRM_REQUIRED",
                    f"存在 {len(aa['external_advisors'])} 名学生的导师不在当前教师库中，请先确认其为真实校外/非评委导师（不加入评委池）或改选本校教师编号。",
                    details={"external_advisors": aa["external_advisors"][:20]},
                )

            # 纵深防御：写入前再次确保批次内学号唯一，禁止静默覆盖
            seen_batch_sids: set[str] = set()
            dup_batch_sids: list[str] = []
            for item in incoming_students:
                sid_chk = str(item["student_id"]).strip()
                if sid_chk in seen_batch_sids and sid_chk not in dup_batch_sids:
                    dup_batch_sids.append(sid_chk)
                seen_batch_sids.add(sid_chk)
            if dup_batch_sids:
                return _err(
                    "DUPLICATE_STUDENT_IN_BATCH",
                    f"同批存在重复学号（{'、'.join(dup_batch_sids[:6])}），已整批拒绝导入并保持原名单不变。",
                )

            resolved_advisors: dict[str, str] = aa["resolved_by_sid"]
            existing_locks = {
                str(s["id"]): s.get("locked")
                for s in cand_snap["input"]["students"]
                if s.get("locked")
            }
            existing_map = {
                str(s["id"]): deepcopy(s) for s in cand_snap["input"]["students"]
            }
            existing_ext_map = deepcopy(cand_cfg.student_ext)

            new_students_list: list[dict[str, Any]] = (
                [] if mode == "replace_students" else list(existing_map.values())
            )
            new_by_id = {str(s["id"]): s for s in new_students_list}
            if mode == "replace_students":
                cand_cfg.student_ext = {}

            imported_count = 0
            added_students = 0
            updated_students = 0
            unchanged_students = 0
            for item in incoming_students:
                sid = str(item["student_id"])
                advisor_val = str(resolved_advisors.get(sid) or "").strip()
                if not advisor_val:
                    return _err(
                        "BLANK_ADVISOR",
                        f"学号 {sid} 缺少已解析导师编号，已中止写入并保留原工作区。",
                    )

                locked_val = item.get("locked")
                if not locked_val and preserve_locks and sid in existing_locks:
                    locked_val = existing_locks[sid]

                stu_obj: dict[str, Any] = {
                    "id": sid,
                    "name": str(item["name"]),
                    "advisor": advisor_val,
                }
                if locked_val:
                    stu_obj["locked"] = locked_val

                new_ext = StudentExtDef(
                    student_id=sid,
                    class_name=str(item.get("class_name") or ""),
                    major_id=str(item.get("major_id") or ""),
                )
                old_stu = existing_map.get(sid)
                old_ext = existing_ext_map.get(sid)
                if old_stu is None:
                    added_students += 1
                elif (
                    old_stu.get("name") == stu_obj.get("name")
                    and old_stu.get("advisor") == stu_obj.get("advisor")
                    and old_stu.get("locked") == stu_obj.get("locked")
                    and old_ext is not None
                    and old_ext.class_name == new_ext.class_name
                    and old_ext.major_id == new_ext.major_id
                ):
                    unchanged_students += 1
                else:
                    updated_students += 1

                if sid in new_by_id:
                    new_by_id[sid].update(stu_obj)
                else:
                    new_students_list.append(stu_obj)
                    new_by_id[sid] = stu_obj

                cand_cfg.student_ext[sid] = new_ext
                imported_count += 1

            cand_snap["input"]["students"] = new_students_list
            # 全部校验通过，一次性提交隔离候选
            self._snapshot = cand_snap
            self._college_cfg = cand_cfg
            rec.consumed = True
            self._invalidate_audit_and_previews(clear_result=True, clear_undo=True)
            return _ok(
                {
                    "applied_mode": mode,
                    "imported_students": imported_count,
                    "added_students": added_students,
                    "updated_students": updated_students,
                    "unchanged_students": unchanged_students,
                    "total_students_after": len(new_students_list),
                    "external_advisors_confirmed": len(aa["external_advisors"]),
                    "state": self.build_view_state(),
                }
            )

    def compare_excel_sources_files(
        self,
        path_a: str | Path,
        path_b: str | Path,
        *,
        sheet_a: str | None = None,
        sheet_b: str | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            majors = list(self._college_cfg.majors) if self._college_cfg else []
        return compare_excel_files(
            path_a,
            path_b,
            sheet_a=sheet_a,
            sheet_b=sheet_b,
            majors=majors,
        )

    # ------------------------------------------------------------------
    # 三、学院分发材料导出中心 + 独立回读核验 + 打印预览
    # ------------------------------------------------------------------

    def get_export_catalog(self) -> dict[str, Any]:
        with self._lock:
            if not self._is_open or self._snapshot is None:
                return _err("NO_OPEN_PROJECT", "当前没有打开的项目")
            meta = self._snapshot.get("meta") or {}
            stage = str(meta.get("stage") or "proposal")
            round_num = int(meta.get("round") or 1)
            can_pkg, block_reason = self._check_college_export_gate()
            return _ok(
                {
                    "stage": stage,
                    "round": round_num,
                    "cohort": int(meta.get("cohort") or 2026),
                    "saved_rev": self._base_rev,
                    "can_export_college_package": can_pkg,
                    "block_reason": block_reason,
                    "default_templates": default_templates_for_stage(stage, round_num),
                    "catalog": list(EXPORT_TEMPLATE_CATALOG.values()),
                    "last_export_bundle": self._last_export_bundle,
                }
            )

    def _check_college_export_gate(self) -> tuple[bool, str]:
        if not self._is_open or self._snapshot is None:
            return False, "当前没有打开的项目。"
        if self._is_legacy or self._college_cfg is None:
            return False, "旧版只读兼容项目不支持导出学院分发材料包，请先另存为学院项目。"
        if self._manual_previews:
            return False, "当前存在未确认的手动调组预览，请先确认或取消后再导出。"
        if self._is_draft or self._base_rev is None:
            return False, "当前草稿尚未保存为正式版本，请先点击“保存新版本”后再导出。"
        if self._dirty:
            return False, "当前工作区有未保存修改，必须先保存为正式版本并通过独立校验后再导出。"
        if not self._snapshot.get("result") or not self._snapshot["result"].get("assignments"):
            return False, "当前版本尚未生成正式分组结果，无法导出分发材料。"
        cur_fp = _compute_state_fingerprint(self._snapshot, self._college_cfg)
        if not self._audit_passed or self._audit_fingerprint != cur_fp:
            return False, "当前已保存版本尚未通过独立校验，请先点击“独立检查”通过后再导出。"
        return True, ""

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
    ) -> dict[str, Any]:
        """从已保存且已校验的不可变快照导出全套学院分发材料，并立即执行独立回读核验。"""
        if result_records is not None:
            return _err(
                "CALLER_RESULT_RECORDS_FORBIDDEN",
                "生产导出接口禁止调用方直接传入 result_records 绕过公开授权检查；请通过已落盘的授权结果批次导出。",
            )
        with self._lock:
            can_pkg, block_reason = self._check_college_export_gate()
            if not can_pkg:
                return _err("EXPORT_GATE_BLOCKED", block_reason)
            frozen_snap = deepcopy(self._snapshot)
            frozen_cfg = deepcopy(self._college_cfg)
            saved_rev = int(self._base_rev)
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

        opts = ExportOptions(
            templates=list(templates) if templates else [],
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
            result_records=dict(result_records) if result_records else {},
        )

        exp_res = export_college_package(
            snapshot=frozen_snap,
            college_cfg=frozen_cfg,
            saved_rev=saved_rev,
            audit_verified=True,
            output_dir=target_dir,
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
        )

        bundle = {
            "export": exp_res,
            "verification": ver_res,
        }
        with self._lock:
            self._last_export_bundle = bundle
            for f_item in exp_res.get("files", []):
                self._allowed_preview_files.add(str(Path(f_item["path"]).resolve()))

        return _ok(bundle)

    def get_export_print_preview(
        self,
        xlsx_path: str | Path,
        *,
        max_pages: int = 3,
        allow_any_path: bool = False,
    ) -> dict[str, Any]:
        resolved = str(Path(xlsx_path).resolve())
        with self._lock:
            if not allow_any_path and resolved not in self._allowed_preview_files:
                return _err("PREVIEW_PATH_FORBIDDEN", "仅允许预览本次导出生成的 Excel 文件")
        data = build_xlsx_print_preview_data(resolved, max_pages=max_pages)
        return _ok({"preview": data})

    def render_export_print_preview_html(self, xlsx_path: str | Path, *, max_pages: int = 3) -> dict[str, Any]:
        return render_xlsx_print_preview_html(xlsx_path, max_pages=max_pages)

    def build_view_state(self) -> dict[str, Any]:
        state = super().build_view_state()
        if state.get("is_open"):
            can_pkg, block_reason = self._check_college_export_gate()
            state["status"]["can_export_college_package"] = can_pkg
            state["status"]["export_package_block_reason"] = block_reason
            meta = state.get("meta") or {}
            state["round6"] = {
                "default_templates": default_templates_for_stage(
                    str(meta.get("stage") or "proposal"),
                    int(meta.get("round") or 1),
                ),
                "catalog": list(EXPORT_TEMPLATE_CATALOG.values()),
                "last_export_bundle": self._last_export_bundle,
            }
        else:
            state["status"]["can_export_college_package"] = False
            state["status"]["export_package_block_reason"] = ""
            state["round6"] = None
        return state
