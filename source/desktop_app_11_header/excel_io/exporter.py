"""学院多模板 Excel 分发导出、打印分页与打印预览生成引擎（ROUND-06 P0 B + P1）。

核心铁律：
1. 只能从“已保存且通过独立校验”的不可变快照导出，未保存/未校验/有待确认预览一律拦截；
2. 默认输出到全新目标目录或新文件名，严禁覆盖任何已有文件；
3. 严禁出现任何 F22 财务字段；隐私/版本裁剪通过物理不写入实现，绝不采用隐藏行、隐藏列、隐藏表或白底白字；
4. 所有普通块表与扁平快查表严格写纯文本（零公式、零错误值、保留前导零）；
   只有明确选择的独立《内部教师查询表》允许在白名单单元格 C6:C13 写入自建公式且 C4 始终留空；
5. 不把成绩管理提前做到第六轮：结果列空则留空，绝不默认填 0 或“通过”；
   student8 / advisor7 / advisor8 仅作结构化纯转换，必须由调用方显式提供已核对的虚构/历史结果映射。
"""

from __future__ import annotations

from collections import Counter
from copy import deepcopy
from dataclasses import dataclass, field
import html as html_lib
from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.pagebreak import Break

from ..college_rules.models import CollegeRulesConfig, GroupExtDef
from .layouts import (
    ROUND_LABELS,
    STAGE_LABELS,
    apply_style_idx,
    build_stage_round_title,
    get_template_spec,
    group_id_to_cn,
    group_sort_key,
    sanitize_filename_part,
    write_safe_text_cell,
)

# 模板元数据目录（供 UI 导出中心展示勾选与字段清单说明）
EXPORT_TEMPLATE_CATALOG: dict[str, dict[str, Any]] = {
    # 开题答辩（首次 / 二次）
    "proposal_full": {
        "key": "proposal_full",
        "layout_key": "proposal_full",
        "category": "internal",
        "stage_hint": "proposal",
        "label": "开题总表（内部汇总）",
        "file_suffix": "开题分组总表",
        "title_suffix": "分组表",
        "is_block": True,
        "includes_advisor": True,
        "includes_result_col": True,
        "fields_desc": "序号、答辩教师、答辩教室、答辩秘书、指导老师、学生姓名、学号、专业班级、是否通过（留空）、备注（留空）",
    },
    "proposal_opinion": {
        "key": "proposal_opinion",
        "layout_key": "proposal_opinion",
        "category": "teacher",
        "stage_hint": "proposal",
        "label": "开题答辩意见表（无指导老师）",
        "file_suffix": "开题答辩意见表",
        "title_suffix": "意见表",
        "is_block": True,
        "includes_advisor": False,
        "includes_result_col": True,
        "fields_desc": "序号、答辩教师、答辩教室、答辩秘书、学生姓名、学号、专业班级、是否通过（留空）、备注（留空）；物理不含指导老师",
    },
    "proposal_sign": {
        "key": "proposal_sign",
        "layout_key": "proposal_sign",
        "category": "scene",
        "stage_hint": "proposal",
        "label": "开题签到表（现场打印）",
        "file_suffix": "开题签到表",
        "title_suffix": "签到表",
        "is_block": True,
        "includes_advisor": True,
        "includes_result_col": False,
        "fields_desc": "序号、答辩教师、答辩教室、答辩秘书、指导老师、学生姓名、学号、专业班级、签到（留空）、备注（留空）",
    },
    "proposal_second": {
        "key": "proposal_second",
        "layout_key": "proposal_second",
        "category": "internal",
        "stage_hint": "proposal",
        "label": "二次开题总表（内部汇总）",
        "file_suffix": "二次开题分组总表",
        "title_suffix": "分组表",
        "is_block": True,
        "includes_advisor": True,
        "includes_result_col": True,
        "fields_desc": "10 列完整开题分组结构（是否通过、备注默认留空）",
    },
    "sign_second": {
        "key": "sign_second",
        "layout_key": "sign_second",
        "category": "scene",
        "stage_hint": "proposal",
        "label": "二次开题签到表",
        "file_suffix": "二次开题签到表",
        "title_suffix": "签到表",
        "is_block": True,
        "includes_advisor": True,
        "includes_result_col": False,
        "fields_desc": "10 列现场签到表（签到与备注留空）",
    },
    "opinion_second": {
        "key": "opinion_second",
        "layout_key": "opinion_second",
        "category": "teacher",
        "stage_hint": "proposal",
        "label": "二次开题意见表",
        "file_suffix": "二次开题意见表",
        "title_suffix": "意见表",
        "is_block": True,
        "includes_advisor": True,
        "includes_result_col": True,
        "fields_desc": "10 列二次开题意见表（是否通过、备注留空）",
    },
    # 毕业论文答辩
    "defense_full": {
        "key": "defense_full",
        "layout_key": "defense_full",
        "category": "internal",
        "stage_hint": "defense",
        "label": "毕业答辩总表（9列内部汇总）",
        "file_suffix": "毕业答辩总表",
        "title_suffix": "分组表",
        "is_block": True,
        "includes_advisor": False,
        "includes_result_col": True,
        "fields_desc": "序号、答辩教师、答辩教室、答辩秘书、学生姓名、学号、专业班级、答辩分数（留空）、备注（留空）",
    },
    "defense_sign": {
        "key": "defense_sign",
        "layout_key": "defense_sign",
        "category": "scene",
        "stage_hint": "defense",
        "label": "毕业答辩签到表（现场打印）",
        "file_suffix": "毕业答辩签到表",
        "title_suffix": "签到表",
        "is_block": True,
        "includes_advisor": True,
        "includes_result_col": False,
        "fields_desc": "序号、答辩教师、答辩教室、答辩秘书、指导老师、学生姓名、学号、专业班级、签到（留空）、备注（留空）",
    },
    "defense_panel": {
        "key": "defense_panel",
        "layout_key": "defense_panel",
        "category": "teacher",
        "stage_hint": "defense",
        "label": "毕业答辩分组表（教师版）",
        "file_suffix": "毕业答辩分组表_教师版",
        "title_suffix": "分组表（教师版）",
        "is_block": True,
        "includes_advisor": True,
        "includes_result_col": True,
        "fields_desc": "发给评委教师：含答辩教师、教室、秘书、指导老师、学生姓名、学号、专业班级；答辩分数与内部备注物理留空",
    },
    "defense_student": {
        "key": "defense_student",
        "layout_key": "defense_student",
        "category": "student",
        "stage_hint": "defense",
        "label": "毕业答辩分组表（学生版）",
        "file_suffix": "毕业答辩分组表_学生版",
        "title_suffix": "分组表（学生版）",
        "is_block": True,
        "includes_advisor": True,
        "includes_result_col": True,
        "fields_desc": "发给学生公示：含组别、教室、教师、秘书、学生信息；答辩分数与内部备注物理留空（不含隐藏数据）",
    },
    # 教师总览与通用扁平快查
    "panels": {
        "key": "panels",
        "layout_key": "panels",
        "category": "teacher",
        "stage_hint": "both",
        "label": "教师分组总览表",
        "file_suffix": "教师分组总览",
        "title_suffix": "教师分组表",
        "is_block": False,
        "includes_advisor": False,
        "includes_result_col": False,
        "fields_desc": "每组一行：组别、答辩组长、两位答辩组成员、评阅专业人数统计、答辩教室、答辩秘书；预备教师独立分段列出",
    },
    "student6": {
        "key": "student6",
        "layout_key": "student6",
        "category": "student",
        "stage_hint": "both",
        "label": "学生快查表（6列纯扁平）",
        "file_suffix": "学生快查表",
        "title_suffix": "",
        "is_block": False,
        "includes_advisor": True,
        "includes_result_col": False,
        "fields_desc": "纯扁平无装饰：学号、姓名、专业班级、指导老师、答辩组别、答辩教室（可直接用于企微/飞书/腾讯文档查询）",
    },
    "teacher7": {
        "key": "teacher7",
        "layout_key": "teacher7",
        "category": "teacher",
        "stage_hint": "both",
        "label": "教师快查表（7列纯扁平）",
        "file_suffix": "教师快查表",
        "title_suffix": "",
        "is_block": False,
        "includes_advisor": False,
        "includes_result_col": False,
        "fields_desc": "每位正式评委一行：姓名、所在组别、本人角色、答辩教室、同组教师、评阅专业、本组学生人数；预备教师可选单列",
    },
    # P0 结果纯转换表（仅在显式提供已核对结果映射时使用，不推断成绩）
    "student8": {
        "key": "student8",
        "layout_key": "student8",
        "category": "result_convert",
        "stage_hint": "both",
        "label": "学生含结果表（8列纯转换）",
        "file_suffix": "学生结果快查表_8列",
        "title_suffix": "",
        "is_block": False,
        "includes_advisor": True,
        "includes_result_col": True,
        "fields_desc": "纯结构转换：在 6 列学生快查基础上按已核对结果填充“是否通过”“备注”（无记录严格留空）",
    },
    "advisor7": {
        "key": "advisor7",
        "layout_key": "advisor7",
        "category": "result_convert",
        "stage_hint": "both",
        "label": "指导老师汇总表（7列纯转换）",
        "file_suffix": "指导老师结果表_7列",
        "title_suffix": "",
        "is_block": False,
        "includes_advisor": True,
        "includes_result_col": True,
        "fields_desc": "按指导老师分组排序：序号、指导老师、学生姓名、学号、专业班级、是否通过、备注",
    },
    "advisor8": {
        "key": "advisor8",
        "layout_key": "advisor8",
        "category": "result_convert",
        "stage_hint": "both",
        "label": "指导老师查询表（8列纯转换）",
        "file_suffix": "指导老师结果表_8列",
        "title_suffix": "",
        "is_block": False,
        "includes_advisor": True,
        "includes_result_col": True,
        "fields_desc": "按指导老师查询：指导老师、学生姓名、学号、专业班级、答辩组别、答辩教室、是否通过、备注",
    },
    # P1 历史兼容与助理签到、可选内部教师查询
    "assistant_sign": {
        "key": "assistant_sign",
        "layout_key": "legacy_assistant9",
        "category": "scene",
        "stage_hint": "both",
        "label": "答辩助理签到表（独立无成绩版）",
        "file_suffix": "答辩助理签到表",
        "title_suffix": "助理签到表",
        "is_block": True,
        "includes_advisor": True,
        "includes_result_col": False,
        "fields_desc": "独立发给现场答辩助理：含答辩助理、教室与学生名单，物理不含任何成绩、是否通过与内部备注",
    },
    "proposal_panel_legacy": {
        "key": "proposal_panel_legacy",
        "layout_key": "proposal_panel_legacy",
        "category": "legacy",
        "stage_hint": "proposal",
        "label": "开题分组教师版（历年10列兼容）",
        "file_suffix": "开题分组表_教师版",
        "title_suffix": "分组表（教师版）",
        "is_block": True,
        "includes_advisor": True,
        "includes_result_col": True,
        "fields_desc": "历年 10 列开题教师版（结果与备注留空）",
    },
    "proposal_student_legacy": {
        "key": "proposal_student_legacy",
        "layout_key": "proposal_student_legacy",
        "category": "legacy",
        "stage_hint": "proposal",
        "label": "开题分组学生版（历年10列兼容）",
        "file_suffix": "开题分组表_学生版",
        "title_suffix": "分组表（学生版）",
        "is_block": True,
        "includes_advisor": True,
        "includes_result_col": True,
        "fields_desc": "历年 10 列开题学生版（结果与备注物理留空）",
    },
    "legacy_sign7": {
        "key": "legacy_sign7",
        "layout_key": "legacy_sign7",
        "category": "legacy",
        "stage_hint": "both",
        "label": "旧版7列签到表（历年兼容）",
        "file_suffix": "旧版7列签到表",
        "title_suffix": "签到表",
        "is_block": True,
        "includes_advisor": False,
        "includes_result_col": False,
        "fields_desc": "历年 7 列紧凑签到表：序号、答辩教师、答辩教室、学生姓名、学生学号、专业班级、签到",
    },
    "teacher_query_internal": {
        "key": "teacher_query_internal",
        "layout_key": "teacher7",
        "category": "internal",
        "stage_hint": "both",
        "label": "内部教师查询表（独立带公式版）",
        "file_suffix": "内部教师查询表",
        "title_suffix": "教师分组查询",
        "is_block": False,
        "includes_advisor": False,
        "includes_result_col": False,
        "fields_desc": "仅供内部单机自查：C4 留空输入姓名，C6:C13 白名单公式自动显示组别/角色/同组教师，支持查无此人与同名提醒；与正式 7 列快查表完全分离",
    },
}


@dataclass
class ExportOptions:
    """单次分发导出配置。"""

    templates: list[str] = field(default_factory=list)
    style_mode: str = "college"  # "college" | "plain"
    scope: str = "all"  # "all" | "single_group"
    group_id: str | None = None
    page_break_by_group: bool = True
    split_long_groups: bool = False
    max_rows_per_page: int = 36
    include_reserve_teachers: bool = True
    # 针对分发版本的显式字段裁剪选项（绝不采用隐藏行/列或白底白字）
    student_edition_include_advisor: bool = True
    panel_edition_include_advisor: bool = True
    panel_edition_include_student_id: bool = True
    # 仅用于纯转换导出（student8 / advisor7 / advisor8），默认空映射
    result_records: dict[str, dict[str, str]] = field(default_factory=dict)


@dataclass
class ResolvedGroupRecord:
    group_id: str
    group_label: str
    room: str
    chair_id: str
    chair_name: str
    member_ids: list[str]
    member_names: list[str]
    ordered_teacher_names: list[str]
    secretary: str
    assistant: str
    major_summary: str
    students: list[dict[str, Any]]


def _resolve_snapshot_records(
    snapshot: dict[str, Any],
    college_cfg: CollegeRulesConfig,
    *,
    scope: str = "all",
    group_id: str | None = None,
) -> tuple[list[ResolvedGroupRecord], list[dict[str, Any]], list[dict[str, Any]]]:
    """将不可变项目快照解析为按数值组序排好序的完整组列表、学生列表与预备教师列表。"""
    inp = snapshot.get("input") or {}
    res = snapshot.get("result") or {}
    assignments: dict[str, str] = {str(k): str(v) for k, v in (res.get("assignments") or {}).items()}

    major_map = college_cfg.major_map()
    teacher_map = college_cfg.teacher_map()

    students_by_group: dict[str, list[dict[str, Any]]] = {}
    all_students_resolved: list[dict[str, Any]] = []

    raw_groups = list(inp.get("groups") or [])
    group_room_map = {str(g["id"]): str(g.get("room") or "") for g in raw_groups}

    for s in inp.get("students") or []:
        sid = str(s["id"])
        gid = assignments.get(sid, "")
        if scope == "single_group" and group_id and gid != group_id:
            continue
        sext = college_cfg.student_ext.get(sid)
        mid = sext.major_id if sext else ""
        m_obj = major_map.get(mid)
        major_name = m_obj.name if m_obj else ""
        class_name = (sext.class_name if sext and sext.class_name else major_name) or ""
        adv_id = str(s.get("advisor") or "")
        adv_t = teacher_map.get(adv_id)
        adv_name = adv_t.name if adv_t else adv_id
        rec = {
            "id": sid,
            "name": str(s.get("name") or ""),
            "class_name": class_name,
            "major_id": mid,
            "major_name": major_name,
            "advisor_id": adv_id,
            "advisor_name": adv_name,
            "group_id": gid,
            "group_label": group_id_to_cn(gid) if gid else "",
            "room": group_room_map.get(gid, ""),
        }
        students_by_group.setdefault(gid, []).append(rec)
        all_students_resolved.append(rec)

    groups_sorted = sorted(raw_groups, key=lambda g: group_sort_key(str(g["id"])))
    if scope == "single_group" and group_id:
        groups_sorted = [g for g in groups_sorted if str(g["id"]) == group_id]

    resolved_groups: list[ResolvedGroupRecord] = []
    for g in groups_sorted:
        gid = str(g["id"])
        g_label = group_id_to_cn(gid)
        room = str(g.get("room") or "")
        gext = college_cfg.group_ext.get(gid) or GroupExtDef(group_id=gid)

        # 严格保证 B 列教师顺序：组长第一，其余两位组员其后
        chair_id = gext.chair_id or ""
        member_ids = list(gext.member_ids)
        raw_tids = [str(t) for t in g.get("teachers") or []]
        if not chair_id and raw_tids:
            chair_id = raw_tids[0]
            member_ids = raw_tids[1:3]
        elif chair_id and len(member_ids) < 2:
            for tid in raw_tids:
                if tid != chair_id and tid not in member_ids:
                    member_ids.append(tid)

        chair_name = teacher_map[chair_id].name if chair_id in teacher_map else chair_id
        member_names = [
            teacher_map[mid].name if mid in teacher_map else mid for mid in member_ids
        ]
        ordered_names = [n for n in [chair_name, *member_names] if n]

        g_students = students_by_group.get(gid, [])
        # 组内按 班级 + 学号 稳定排序，既方便现场点名又避免乱序
        g_students.sort(key=lambda item: (item["class_name"], item["id"]))

        major_counter: Counter[str] = Counter()
        for stu in g_students:
            m_label = stu["major_name"] or "未标注专业"
            major_counter[m_label] += 1
        major_summary = "、".join(
            f"{m_name}{cnt}人"
            for m_name, cnt in sorted(major_counter.items(), key=lambda kv: (-kv[1], kv[0]))
        )

        resolved_groups.append(
            ResolvedGroupRecord(
                group_id=gid,
                group_label=g_label,
                room=room,
                chair_id=chair_id,
                chair_name=chair_name,
                member_ids=member_ids,
                member_names=member_names,
                ordered_teacher_names=ordered_names,
                secretary=gext.secretary or "",
                assistant=gext.assistant or "",
                major_summary=major_summary,
                students=g_students,
            )
        )

    all_students_resolved.sort(
        key=lambda item: (group_sort_key(item["group_id"]), item["class_name"], item["id"])
    )

    reserve_teachers = [
        {"id": t.id, "name": t.name, "title": t.title}
        for t in college_cfg.teachers
        if t.status == "reserve"
    ]

    return resolved_groups, all_students_resolved, reserve_teachers


def _apply_sheet_page_setup(ws: Any, spec: dict[str, Any], *, plain: bool) -> None:
    if plain:
        return
    widths = spec.get("widths") or []
    for idx, w in enumerate(widths, start=1):
        if w is not None:
            ws.column_dimensions[get_column_letter(idx)].width = float(w)

    margins = spec.get("margin_inches") or {}
    if margins:
        ws.page_margins.left = float(margins.get("left", 0.75))
        ws.page_margins.right = float(margins.get("right", 0.75))
        ws.page_margins.top = float(margins.get("top", 1.0))
        ws.page_margins.bottom = float(margins.get("bottom", 1.0))
        ws.page_margins.header = float(margins.get("header", 0.5))
        ws.page_margins.footer = float(margins.get("footer", 0.5))

    orientation = spec.get("orientation")
    ws.page_setup.orientation = orientation if orientation in ("portrait", "landscape") else "landscape"
    ws.page_setup.paperSize = int(spec.get("paper") or 9)  # A4
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0


def _build_block_row_values(
    template_key: str,
    headers: list[str],
    *,
    serial_num: int,
    student: dict[str, Any],
    options: ExportOptions,
) -> list[str]:
    """根据模板列定义构造单行学生字段（B/C/D 由块合并统一写入，此处留空占位）。"""
    # 严禁在现场/学生/教师版预答辩分发材料中输出任何成绩或内部备注
    result_val = ""
    note_val = ""
    if template_key in ("proposal_full", "proposal_second", "defense_full") and options.result_records:
        rec = options.result_records.get(student["id"]) or {}
        result_val = str(rec.get("result") or "")
        note_val = str(rec.get("note") or "")

    vals: list[str] = []
    for h in headers:
        if h == "序号":
            vals.append(str(serial_num))
        elif h in ("答辩教师", "答辩教室", "答辩秘书", "答辩助理"):
            vals.append("")
        elif h in ("指导老师", "教师姓名"):
            if template_key == "defense_student" and not options.student_edition_include_advisor:
                vals.append("")
            elif template_key == "defense_panel" and not options.panel_edition_include_advisor:
                vals.append("")
            else:
                vals.append(student["advisor_name"])
        elif h == "学生姓名":
            vals.append(student["name"])
        elif h in ("学号", "学生学号"):
            if template_key == "defense_panel" and not options.panel_edition_include_student_id:
                vals.append("")
            else:
                vals.append(student["id"])
        elif h == "专业班级":
            vals.append(student["class_name"])
        elif h in ("是否通过", "答辩分数"):
            vals.append(result_val)
        elif h == "签到":
            vals.append("")
        elif h == "备注":
            vals.append(note_val)
        else:
            vals.append("")
    return vals


def _write_block_workbook(
    template_key: str,
    groups: list[ResolvedGroupRecord],
    *,
    cohort: int,
    stage: str,
    round_num: int,
    options: ExportOptions,
) -> openpyxl.Workbook:
    meta = EXPORT_TEMPLATE_CATALOG[template_key]
    spec = get_template_spec(meta["layout_key"])
    headers: list[str] = list(spec["headers"])
    col_count = len(headers)
    plain = options.style_mode == "plain"
    samples = spec.get("row_samples") or {}

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = spec.get("sheet") or meta["file_suffix"]
    _apply_sheet_page_setup(ws, spec, plain=plain)

    title_base = build_stage_round_title(cohort, stage, round_num, meta["title_suffix"])
    title_styles = (samples.get("title") or {}).get("styles") or [0] * col_count
    header_styles = (samples.get("header") or {}).get("styles") or [3] * col_count
    first_styles = (samples.get("first") or {}).get("styles") or [7] * col_count
    mid_styles = (samples.get("middle") or {}).get("styles") or [7] * col_count
    last_styles = (samples.get("last") or {}).get("styles") or [7] * col_count

    title_h = (samples.get("title") or {}).get("height") or 22.5
    header_h = (samples.get("header") or {}).get("height") or 20.25
    row_h = (samples.get("first") or {}).get("height") or 18.75

    has_staff_col = len(headers) >= 4 and headers[3] in ("答辩秘书", "答辩助理")
    staff_is_assistant = has_staff_col and headers[3] == "答辩助理"

    cur_row = 1
    first_block = True

    for grp in groups:
        # 决定是否对超长组做续页拆分（默认 False 以保持每组单块与 check_export.py 完全一致）
        stu_list = grp.students
        if options.split_long_groups and len(stu_list) > max(10, int(options.max_rows_per_page)):
            chunk_size = max(10, int(options.max_rows_per_page))
            chunks = [stu_list[i : i + chunk_size] for i in range(0, len(stu_list), chunk_size)]
        else:
            chunks = [stu_list]

        serial_cursor = 1
        for chunk_idx, chunk in enumerate(chunks):
            if not first_block:
                # 组与组之间保留 1 个空行（严格匹配 check_export.py 结构），不写尾随多余分页
                cur_row += 1
                if options.page_break_by_group and not plain:
                    ws.row_breaks.append(Break(id=cur_row - 1))
            first_block = False

            cont_suffix = f"（续{chunk_idx}）" if chunk_idx > 0 else ""
            block_title = f"{title_base}{cont_suffix}"
            group_label_display = f"{grp.group_label}{cont_suffix}"

            # 1. 标题行（合并 A..末列）
            if not plain:
                ws.row_dimensions[cur_row].height = float(title_h)
            for c_i in range(1, col_count + 1):
                st_idx = title_styles[c_i - 1] if c_i - 1 < len(title_styles) else 0
                write_safe_text_cell(
                    ws,
                    cur_row,
                    c_i,
                    block_title if c_i == 1 else "",
                    style_idx=st_idx,
                    plain=plain,
                )
            ws.merge_cells(start_row=cur_row, start_column=1, end_row=cur_row, end_column=col_count)
            cur_row += 1

            # 2. 表头行
            if not plain:
                ws.row_dimensions[cur_row].height = float(header_h)
            for c_i, h_text in enumerate(headers, start=1):
                st_idx = header_styles[c_i - 1] if c_i - 1 < len(header_styles) else 3
                write_safe_text_cell(ws, cur_row, c_i, h_text, style_idx=st_idx, plain=plain)
            cur_row += 1

            # 3. 学生行（即使组内仅 1 名学生也保持合法，无越界合并）
            start_stu_row = cur_row
            n_chunk = len(chunk)
            for local_idx, stu in enumerate(chunk):
                if not plain:
                    ws.row_dimensions[cur_row].height = float(row_h)
                if local_idx == 0:
                    r_styles = first_styles
                elif local_idx == n_chunk - 1:
                    r_styles = last_styles
                else:
                    r_styles = mid_styles

                vals = _build_block_row_values(
                    template_key,
                    headers,
                    serial_num=serial_cursor,
                    student=stu,
                    options=options,
                )
                for c_i, v in enumerate(vals, start=1):
                    st_idx = r_styles[c_i - 1] if c_i - 1 < len(r_styles) else 7
                    write_safe_text_cell(ws, cur_row, c_i, v, style_idx=st_idx, plain=plain)
                serial_cursor += 1
                cur_row += 1

            end_stu_row = cur_row - 1
            if end_stu_row >= start_stu_row:
                # B 列：答辩教师（严格按 组长\n组员1\n组员2 顺序）
                teachers_text = "\n".join(grp.ordered_teacher_names)
                room_text = f"{group_label_display}\n{grp.room}" if grp.room else group_label_display
                staff_text = grp.assistant if staff_is_assistant else grp.secretary

                write_safe_text_cell(
                    ws,
                    start_stu_row,
                    2,
                    teachers_text,
                    style_idx=first_styles[1] if len(first_styles) > 1 else 6,
                    plain=plain,
                )
                write_safe_text_cell(
                    ws,
                    start_stu_row,
                    3,
                    room_text,
                    style_idx=first_styles[2] if len(first_styles) > 2 else 6,
                    plain=plain,
                )
                if has_staff_col:
                    write_safe_text_cell(
                        ws,
                        start_stu_row,
                        4,
                        staff_text,
                        style_idx=first_styles[3] if len(first_styles) > 3 else 5,
                        plain=plain,
                    )
                if end_stu_row > start_stu_row:
                    ws.merge_cells(start_row=start_stu_row, start_column=2, end_row=end_stu_row, end_column=2)
                    ws.merge_cells(start_row=start_stu_row, start_column=3, end_row=end_stu_row, end_column=3)
                    if has_staff_col:
                        ws.merge_cells(start_row=start_stu_row, start_column=4, end_row=end_stu_row, end_column=4)

    return wb


def _write_panels_workbook(
    groups: list[ResolvedGroupRecord],
    reserve_teachers: list[dict[str, Any]],
    *,
    cohort: int,
    stage: str,
    round_num: int,
    options: ExportOptions,
) -> openpyxl.Workbook:
    spec = get_template_spec("panels")
    headers: list[str] = list(spec["headers"])
    col_count = len(headers)
    plain = options.style_mode == "plain"
    samples = spec.get("row_samples") or {}

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = spec.get("sheet") or "教师分组"
    _apply_sheet_page_setup(ws, spec, plain=plain)

    title_text = build_stage_round_title(cohort, stage, round_num, "教师分组总览表")
    title_styles = (samples.get("title") or {}).get("styles") or [11] * col_count
    header_styles = (samples.get("header") or {}).get("styles") or [3] * col_count
    row_styles = (samples.get("first") or {}).get("styles") or [7] * col_count

    if not plain:
        ws.row_dimensions[1].height = float((samples.get("title") or {}).get("height") or 24.0)
        ws.row_dimensions[2].height = float((samples.get("header") or {}).get("height") or 22.0)

    for c_i in range(1, col_count + 1):
        write_safe_text_cell(
            ws,
            1,
            c_i,
            title_text if c_i == 1 else "",
            style_idx=title_styles[c_i - 1] if c_i - 1 < len(title_styles) else 11,
            plain=plain,
        )
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=col_count)

    for c_i, h in enumerate(headers, start=1):
        write_safe_text_cell(
            ws,
            2,
            c_i,
            h,
            style_idx=header_styles[c_i - 1] if c_i - 1 < len(header_styles) else 3,
            plain=plain,
        )

    cur_row = 3
    for grp in groups:
        if not plain:
            ws.row_dimensions[cur_row].height = float((samples.get("first") or {}).get("height") or 20.0)
        m1 = grp.member_names[0] if len(grp.member_names) >= 1 else ""
        m2 = grp.member_names[1] if len(grp.member_names) >= 2 else ""
        vals = [
            grp.group_label,
            grp.chair_name,
            m1,
            m2,
            grp.major_summary,
            grp.room,
            grp.secretary,
        ]
        for c_i, v in enumerate(vals, start=1):
            write_safe_text_cell(
                ws,
                cur_row,
                c_i,
                v,
                style_idx=row_styles[c_i - 1] if c_i - 1 < len(row_styles) else 7,
                plain=plain,
            )
        cur_row += 1

    # 预备答辩教师独立分段列出，绝不混入正式评委 3 列
    if options.include_reserve_teachers and reserve_teachers:
        cur_row += 1
        reserve_names = "、".join(t["name"] for t in reserve_teachers if t.get("name"))
        write_safe_text_cell(ws, cur_row, 1, "预备答辩教师", style_idx=header_styles[0], plain=plain)
        write_safe_text_cell(
            ws,
            cur_row,
            2,
            f"{reserve_names}（共 {len(reserve_teachers)} 人，不参与正常评委编组）",
            style_idx=row_styles[4],
            plain=plain,
        )
        for c_i in range(3, col_count + 1):
            write_safe_text_cell(ws, cur_row, c_i, "", style_idx=row_styles[4], plain=plain)
        ws.merge_cells(start_row=cur_row, start_column=2, end_row=cur_row, end_column=col_count)

    return wb


def _write_student6_workbook(
    students: list[dict[str, Any]],
) -> openpyxl.Workbook:
    """纯扁平 6 列学生快查表：第 1 行直接表头，无标题、无空行、无筛选、无冻结、无底色。"""
    spec = get_template_spec("student6")
    headers: list[str] = list(spec["headers"])

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = spec.get("sheet") or "学生"
    for c_i, h in enumerate(headers, start=1):
        write_safe_text_cell(ws, 1, c_i, h, plain=True)

    for r_idx, stu in enumerate(students, start=2):
        vals = [
            stu["id"],
            stu["name"],
            stu["class_name"],
            stu["advisor_name"],
            stu["group_label"],
            stu["room"],
        ]
        for c_i, v in enumerate(vals, start=1):
            write_safe_text_cell(ws, r_idx, c_i, v, plain=True)

    return wb


def _write_teacher7_workbook(
    groups: list[ResolvedGroupRecord],
    reserve_teachers: list[dict[str, Any]],
    *,
    include_reserve: bool = True,
) -> openpyxl.Workbook:
    """纯扁平 7 列教师快查表：第 1 行直接表头，无装饰；每位正式教师 1 行，预备教师单列。"""
    spec = get_template_spec("teacher7")
    headers: list[str] = list(spec["headers"])

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = spec.get("sheet") or "教师"
    for c_i, h in enumerate(headers, start=1):
        write_safe_text_cell(ws, 1, c_i, h, plain=True)

    cur_row = 2
    for grp in groups:
        panel_entries = [
            (grp.chair_name, "答辩组长"),
            *[(nm, "答辩组成员") for nm in grp.member_names],
        ]
        stu_cnt_text = f"{len(grp.students)}人"
        for idx_p, (t_name, role_label) in enumerate(panel_entries):
            if not t_name:
                continue
            peers = [
                other_name
                for j, (other_name, _) in enumerate(panel_entries)
                if j != idx_p and other_name
            ]
            vals = [
                t_name,
                grp.group_label,
                role_label,
                grp.room,
                "、".join(peers),
                grp.major_summary,
                stu_cnt_text,
            ]
            for c_i, v in enumerate(vals, start=1):
                write_safe_text_cell(ws, cur_row, c_i, v, plain=True)
            cur_row += 1

    if include_reserve:
        for rt in reserve_teachers:
            vals = [
                rt["name"],
                "暂未编入答辩组",
                "预备答辩教师",
                "",
                "",
                "",
                "",
            ]
            for c_i, v in enumerate(vals, start=1):
                write_safe_text_cell(ws, cur_row, c_i, v, plain=True)
            cur_row += 1

    return wb


def _write_result_convert_workbook(
    template_key: str,
    students: list[dict[str, Any]],
    result_records: dict[str, dict[str, str]],
) -> openpyxl.Workbook:
    """纯转换导出：student8 / advisor7 / advisor8，绝不猜测或默认填充成绩/通过状态。"""
    spec = get_template_spec(template_key)
    headers: list[str] = list(spec["headers"])

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = spec.get("sheet") or template_key
    for c_i, h in enumerate(headers, start=1):
        write_safe_text_cell(ws, 1, c_i, h, plain=True)

    ordered = list(students)
    if template_key in ("advisor7", "advisor8"):
        ordered.sort(key=lambda s: (s["advisor_name"], s["id"]))

    for idx, stu in enumerate(ordered, start=1):
        rec = result_records.get(stu["id"]) or {}
        res_text = str(rec.get("result") or "")
        note_text = str(rec.get("note") or "")
        if template_key == "student8":
            vals = [
                stu["id"],
                stu["name"],
                stu["class_name"],
                stu["advisor_name"],
                stu["group_label"],
                stu["room"],
                res_text,
                note_text,
            ]
        elif template_key == "advisor7":
            vals = [
                str(idx),
                stu["advisor_name"],
                stu["name"],
                stu["id"],
                stu["class_name"],
                res_text,
                note_text,
            ]
        else:  # advisor8
            vals = [
                stu["advisor_name"],
                stu["name"],
                stu["id"],
                stu["class_name"],
                stu["group_label"],
                stu["room"],
                res_text,
                note_text,
            ]
        for c_i, v in enumerate(vals, start=1):
            write_safe_text_cell(ws, idx + 1, c_i, v, plain=True)

    return wb


def _write_teacher_query_internal_workbook(
    groups: list[ResolvedGroupRecord],
    reserve_teachers: list[dict[str, Any]],
    *,
    cohort: int,
    stage: str,
    round_num: int,
    include_reserve: bool = True,
) -> openpyxl.Workbook:
    """P1 独立内部教师查询表（与正式 teacher7 物理分离）。

    C4 始终留空等待老师输入；C6:C13 为白名单自建公式，完整处理空输入、查无此人与同名提醒；
    第二张表“教师数据底表”保持完全可见（不隐藏）。
    """
    wb = openpyxl.Workbook()
    ws_q = wb.active
    ws_q.title = "教师查询"

    ws_data = wb.create_sheet(title="教师数据底表")
    t7_wb = _write_teacher7_workbook(groups, reserve_teachers, include_reserve=include_reserve)
    t7_ws = t7_wb.active
    data_rows = t7_ws.max_row
    for r in range(1, data_rows + 1):
        for c in range(1, 8):
            write_safe_text_cell(ws_data, r, c, t7_ws.cell(row=r, column=c).value, plain=True)

    title = build_stage_round_title(cohort, stage, round_num, "教师分组内部查询")
    write_safe_text_cell(ws_q, 1, 1, title, plain=False)
    ws_q.merge_cells("A1:D1")
    ws_q["A1"].font = Font(name="宋体", size=16, bold=True)
    ws_q["A1"].alignment = Alignment(horizontal="center", vertical="center")
    ws_q.row_dimensions[1].height = 28

    write_safe_text_cell(ws_q, 4, 2, "请输入教师姓名：", plain=False)
    ws_q["B4"].font = Font(name="宋体", size=12, bold=True)
    # C4 绝不预填任何具体教师姓名
    write_safe_text_cell(ws_q, 4, 3, "", plain=False)
    ws_q["C4"].border = Border(
        left=Side(style="thin"),
        right=Side(style="thin"),
        top=Side(style="thin"),
        bottom=Side(style="thin"),
    )

    last_r = max(2, data_rows)
    rng_name = f"教师数据底表!$A$2:$A${last_r}"
    fields = [
        (6, "匹配状态", f'=IF(C4="","",IF(COUNTIF({rng_name},C4)=0,"未找到该教师",IF(COUNTIF({rng_name},C4)>1,"存在同名教师，请按教师分组总览核对","已找到")))'),
        (7, "教师姓名", f'=IF(C4="","",IF(COUNTIF({rng_name},C4)=1,INDEX(教师数据底表!$A$2:$A${last_r},MATCH(C4,{rng_name},0)),""))'),
        (8, "所在组别", f'=IF(C4="","",IF(COUNTIF({rng_name},C4)=1,INDEX(教师数据底表!$B$2:$B${last_r},MATCH(C4,{rng_name},0)),""))'),
        (9, "本人角色", f'=IF(C4="","",IF(COUNTIF({rng_name},C4)=1,INDEX(教师数据底表!$C$2:$C${last_r},MATCH(C4,{rng_name},0)),""))'),
        (10, "答辩教室", f'=IF(C4="","",IF(COUNTIF({rng_name},C4)=1,INDEX(教师数据底表!$D$2:$D${last_r},MATCH(C4,{rng_name},0)),""))'),
        (11, "同组教师", f'=IF(C4="","",IF(COUNTIF({rng_name},C4)=1,INDEX(教师数据底表!$E$2:$E${last_r},MATCH(C4,{rng_name},0)),""))'),
        (12, "评阅专业", f'=IF(C4="","",IF(COUNTIF({rng_name},C4)=1,INDEX(教师数据底表!$F$2:$F${last_r},MATCH(C4,{rng_name},0)),""))'),
        (13, "本组学生人数", f'=IF(C4="","",IF(COUNTIF({rng_name},C4)=1,INDEX(教师数据底表!$G$2:$G${last_r},MATCH(C4,{rng_name},0)),""))'),
    ]
    thin = Border(
        left=Side(style="thin"),
        right=Side(style="thin"),
        top=Side(style="thin"),
        bottom=Side(style="thin"),
    )
    for r_i, label, formula in fields:
        write_safe_text_cell(ws_q, r_i, 2, label, plain=False)
        ws_q.cell(row=r_i, column=2).font = Font(name="宋体", size=12, bold=True)
        ws_q.cell(row=r_i, column=2).border = thin
        c_val = ws_q.cell(row=r_i, column=3, value=formula)
        c_val.font = Font(name="宋体", size=12)
        c_val.border = thin
        ws_q.row_dimensions[r_i].height = 22

    ws_q.column_dimensions["A"].width = 4
    ws_q.column_dimensions["B"].width = 18
    ws_q.column_dimensions["C"].width = 44
    ws_q.column_dimensions["D"].width = 6
    return wb


def default_templates_for_stage(stage: str, round_num: int) -> list[str]:
    if stage == "defense":
        return ["defense_full", "defense_sign", "defense_panel", "defense_student", "panels", "student6", "teacher7"]
    if int(round_num) >= 2:
        return ["proposal_second", "sign_second", "opinion_second", "panels", "student6", "teacher7"]
    return ["proposal_full", "proposal_opinion", "proposal_sign", "panels", "student6", "teacher7"]


def export_college_package(
    *,
    snapshot: dict[str, Any],
    college_cfg: CollegeRulesConfig,
    saved_rev: int | None,
    audit_verified: bool,
    output_dir: str | Path,
    options: ExportOptions | None = None,
) -> dict[str, Any]:
    """从已保存且通过独立校验的不可变快照批量导出学院分发材料包到全新目录。"""
    if saved_rev is None or int(saved_rev) <= 0:
        return {
            "ok": False,
            "error_code": "UNSAVED_SNAPSHOT",
            "message": "只能从已保存的正式版本导出分发材料，请先保存当前版本。",
        }
    if not audit_verified:
        return {
            "ok": False,
            "error_code": "AUDIT_REQUIRED",
            "message": "导出前必须通过当前版本的独立规则校验，请先点击“独立校验”。",
        }
    if not snapshot.get("result") or not snapshot["result"].get("assignments"):
        return {
            "ok": False,
            "error_code": "NO_ASSIGNMENT_RESULT",
            "message": "当前版本尚未生成正式分组结果，无法导出分发材料。",
        }

    # 深拷贝锁定为不可变导出快照，防止并发内存变动污染
    frozen_snapshot = deepcopy(snapshot)
    frozen_cfg = deepcopy(college_cfg)

    meta = frozen_snapshot.get("meta") or {}
    cohort = int(meta.get("cohort") or 2026)
    stage = str(meta.get("stage") or "proposal")
    round_num = int(meta.get("round") or 1)
    stage_cn = STAGE_LABELS.get(stage, "答辩")
    round_cn = ROUND_LABELS.get(round_num, f"第{round_num}次")

    opts = options or ExportOptions()
    selected_templates = list(opts.templates) if opts.templates else default_templates_for_stage(stage, round_num)
    invalid_keys = [k for k in selected_templates if k not in EXPORT_TEMPLATE_CATALOG]
    if invalid_keys:
        return {
            "ok": False,
            "error_code": "INVALID_TEMPLATE",
            "message": f"包含未定义的导出模板：{', '.join(invalid_keys)}",
        }

    out_root = Path(output_dir)
    if out_root.exists():
        # 严禁静默覆盖已有文件或非空输出目录
        if out_root.is_file():
            return {
                "ok": False,
                "error_code": "PATH_EXISTS",
                "message": f"目标路径已是已存在文件，拒绝覆盖：{out_root}",
            }
        existing_entries = list(out_root.iterdir())
        if existing_entries:
            return {
                "ok": False,
                "error_code": "EXPORT_DIR_NOT_EMPTY",
                "message": f"目标导出目录非空，为防止覆盖历史分发文件已拦截，请选择全新空目录：{out_root}",
            }

    groups, students, reserve_teachers = _resolve_snapshot_records(
        frozen_snapshot,
        frozen_cfg,
        scope=opts.scope,
        group_id=opts.group_id,
    )
    if not groups or not students:
        return {
            "ok": False,
            "error_code": "EMPTY_EXPORT_SCOPE",
            "message": "所选导出范围内没有可导出的组别或学生。",
        }

    out_root.mkdir(parents=True, exist_ok=True)
    scope_tag = f"_{group_id_to_cn(opts.group_id)}" if opts.scope == "single_group" and opts.group_id else ""
    prefix = sanitize_filename_part(f"{cohort}届_{round_cn}{stage_cn}{scope_tag}")

    exported_files: list[dict[str, Any]] = []
    for t_key in selected_templates:
        t_meta = EXPORT_TEMPLATE_CATALOG[t_key]
        filename = f"{prefix}_{sanitize_filename_part(t_meta['file_suffix'])}_v{saved_rev}.xlsx"
        target_path = out_root / filename
        if target_path.exists():
            return {
                "ok": False,
                "error_code": "PATH_EXISTS",
                "message": f"目标文件已存在，拒绝覆盖：{target_path}",
            }

        if t_key == "panels":
            wb = _write_panels_workbook(
                groups,
                reserve_teachers,
                cohort=cohort,
                stage=stage,
                round_num=round_num,
                options=opts,
            )
        elif t_key == "student6":
            wb = _write_student6_workbook(students)
        elif t_key == "teacher7":
            wb = _write_teacher7_workbook(
                groups,
                reserve_teachers,
                include_reserve=opts.include_reserve_teachers,
            )
        elif t_key in ("student8", "advisor7", "advisor8"):
            wb = _write_result_convert_workbook(t_key, students, opts.result_records)
        elif t_key == "teacher_query_internal":
            wb = _write_teacher_query_internal_workbook(
                groups,
                reserve_teachers,
                cohort=cohort,
                stage=stage,
                round_num=round_num,
                include_reserve=opts.include_reserve_teachers,
            )
        else:
            wb = _write_block_workbook(
                t_key,
                groups,
                cohort=cohort,
                stage=stage,
                round_num=round_num,
                options=opts,
            )

        # 原子写入临时 .tmp.xlsx 再重命名，防止中断留下损坏文件
        tmp_path = out_root / f".{filename}.tmp.xlsx"
        try:
            wb.save(tmp_path)
            tmp_path.replace(target_path)
        finally:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

        exported_files.append(
            {
                "template_key": t_key,
                "label": t_meta["label"],
                "category": t_meta["category"],
                "filename": filename,
                "path": str(target_path),
                "sheet_names": list(wb.sheetnames),
                "student_count": len(students),
                "group_count": len(groups),
            }
        )

    return {
        "ok": True,
        "saved_rev": int(saved_rev),
        "output_dir": str(out_root),
        "cohort": cohort,
        "stage": stage,
        "round": round_num,
        "scope": opts.scope,
        "group_id": opts.group_id,
        "style_mode": opts.style_mode,
        "page_break_by_group": bool(opts.page_break_by_group),
        "split_long_groups": bool(opts.split_long_groups),
        "files": exported_files,
        "student_count": len(students),
        "group_count": len(groups),
        "reserve_teacher_count": len(reserve_teachers),
    }


def render_xlsx_print_preview_html(
    xlsx_path: str | Path,
    *,
    max_pages: int = 3,
) -> dict[str, Any]:
    """直接回读已落盘 .xlsx 的分页符、合并单元格与列宽比例，生成真实 A4 打印预览 HTML。"""
    p = Path(xlsx_path)
    wb = openpyxl.load_workbook(p, data_only=False, keep_links=False)
    try:
        ws = wb[wb.sheetnames[0]]
        max_row = ws.max_row or 0
        max_col = ws.max_column or 0
        break_rows = sorted(
            int(b.id) for b in getattr(ws.row_breaks, "brk", []) if getattr(b, "id", None) is not None
        )

        # 按分页符切分实际页范围
        pages: list[tuple[int, int]] = []
        start_r = 1
        for br in break_rows:
            if br >= start_r and br < max_row:
                pages.append((start_r, br))
                start_r = br + 1
        if start_r <= max_row:
            pages.append((start_r, max_row))

        # 解析合并映射
        merge_span: dict[tuple[int, int], tuple[int, int]] = {}
        covered: set[tuple[int, int]] = set()
        for mr in ws.merged_cells.ranges:
            merge_span[(mr.min_row, mr.min_col)] = (mr.max_row - mr.min_row + 1, mr.max_col - mr.min_col + 1)
            for rr in range(mr.min_row, mr.max_row + 1):
                for cc in range(mr.min_col, mr.max_col + 1):
                    if (rr, cc) != (mr.min_row, mr.min_col):
                        covered.add((rr, cc))

        widths = []
        for c in range(1, max_col + 1):
            w = ws.column_dimensions[get_column_letter(c)].width
            widths.append(float(w) if w else 14.0)
        total_w = sum(widths) or 1.0
        col_pcts = [round(w * 100.0 / total_w, 2) for w in widths]

        orientation = getattr(ws.page_setup, "orientation", "landscape") or "landscape"
        page_html_parts: list[str] = []
        shown_pages = pages[:max_pages]

        for p_idx, (r1, r2) in enumerate(shown_pages, start=1):
            rows_html: list[str] = []
            for r in range(r1, r2 + 1):
                # 跳过页首纯空行
                row_vals = [ws.cell(row=r, column=c).value for c in range(1, max_col + 1)]
                if not any(v not in (None, "") for v in row_vals) and r == r1:
                    continue
                tds: list[str] = []
                for c in range(1, max_col + 1):
                    if (r, c) in covered:
                        continue
                    cell = ws.cell(row=r, column=c)
                    rs, cs = merge_span.get((r, c), (1, 1))
                    # 防止跨页预览越界
                    rs = min(rs, r2 - r + 1)
                    val_str = "" if cell.value is None else str(cell.value)
                    safe_txt = html_lib.escape(val_str).replace("\n", "<br>")
                    is_bold = bool(cell.font and cell.font.bold)
                    pt = float(cell.font.size) if (cell.font and cell.font.size) else 11.0
                    is_title = cs == max_col and pt >= 15
                    cls = "pv-title" if is_title else ("pv-hdr" if is_bold and pt >= 14 else "pv-cell")
                    attrs = []
                    if rs > 1:
                        attrs.append(f'rowspan="{rs}"')
                    if cs > 1:
                        attrs.append(f'colspan="{cs}"')
                    tds.append(f'<td class="{cls}" {" ".join(attrs)}>{safe_txt}</td>')
                rows_html.append("<tr>" + "".join(tds) + "</tr>")

            colgroup = "<colgroup>" + "".join(f'<col style="width:{pct}%">' for pct in col_pcts) + "</colgroup>"
            page_html_parts.append(
                f'<section class="pv-page pv-{orientation}">'
                f'<div class="pv-page-meta">第 {p_idx} / {len(pages)} 页 · {html_lib.escape(ws.title)} · 行 {r1}–{r2} · {"横向 A4" if orientation == "landscape" else "纵向 A4"}</div>'
                f'<table class="pv-table">{colgroup}<tbody>{"".join(rows_html)}</tbody></table>'
                f"</section>"
            )

        return {
            "ok": True,
            "filename": p.name,
            "sheet": ws.title,
            "orientation": orientation,
            "total_pages": len(pages),
            "shown_pages": len(shown_pages),
            "row_breaks": break_rows,
            "html": "\n".join(page_html_parts),
        }
    finally:
        wb.close()


def build_xlsx_print_preview_data(
    xlsx_path: str | Path,
    *,
    max_pages: int = 3,
    max_rows_per_preview_page: int = 42,
) -> dict[str, Any]:
    """回读已落盘 .xlsx 并返回纯结构化打印预览数据（供桌面端 DOM 安全渲染，零 innerHTML）。"""
    p = Path(xlsx_path)
    wb = openpyxl.load_workbook(p, data_only=False, keep_links=False)
    try:
        ws = wb[wb.sheetnames[0]]
        max_row = ws.max_row or 0
        max_col = ws.max_column or 0
        break_rows = sorted(
            int(b.id) for b in getattr(ws.row_breaks, "brk", []) if getattr(b, "id", None) is not None
        )

        pages_ranges: list[tuple[int, int]] = []
        start_r = 1
        for br in break_rows:
            if start_r <= br < max_row:
                pages_ranges.append((start_r, br))
                start_r = br + 1
        if start_r <= max_row:
            pages_ranges.append((start_r, max_row))

        merge_span: dict[tuple[int, int], tuple[int, int]] = {}
        covered: set[tuple[int, int]] = set()
        for mr in ws.merged_cells.ranges:
            merge_span[(mr.min_row, mr.min_col)] = (mr.max_row - mr.min_row + 1, mr.max_col - mr.min_col + 1)
            for rr in range(mr.min_row, mr.max_row + 1):
                for cc in range(mr.min_col, mr.max_col + 1):
                    if (rr, cc) != (mr.min_row, mr.min_col):
                        covered.add((rr, cc))

        widths = [
            float(ws.column_dimensions[get_column_letter(c)].width or 14.0)
            for c in range(1, max_col + 1)
        ]
        total_w = sum(widths) or 1.0
        col_pcts = [round(w * 100.0 / total_w, 2) for w in widths]
        orientation = getattr(ws.page_setup, "orientation", "landscape") or "landscape"

        pages_out: list[dict[str, Any]] = []
        for idx_p, (r1, r2) in enumerate(pages_ranges[:max_pages], start=1):
            clipped_end = min(r2, r1 + max_rows_per_preview_page - 1)
            rows_data: list[list[dict[str, Any]]] = []
            for r in range(r1, clipped_end + 1):
                raw_vals = [ws.cell(row=r, column=c).value for c in range(1, max_col + 1)]
                if r == r1 and not any(v not in (None, "") for v in raw_vals):
                    continue
                row_cells: list[dict[str, Any]] = []
                for c in range(1, max_col + 1):
                    if (r, c) in covered:
                        continue
                    cell = ws.cell(row=r, column=c)
                    rs, cs = merge_span.get((r, c), (1, 1))
                    rs = min(rs, clipped_end - r + 1)
                    val_str = "" if cell.value is None else str(cell.value)
                    is_bold = bool(cell.font and cell.font.bold)
                    pt = float(cell.font.size) if (cell.font and cell.font.size) else 11.0
                    kind = "title" if (cs == max_col and pt >= 15) else ("header" if (is_bold and pt >= 14) else "cell")
                    row_cells.append(
                        {
                            "text": val_str,
                            "rowspan": rs,
                            "colspan": cs,
                            "kind": kind,
                        }
                    )
                rows_data.append(row_cells)

            pages_out.append(
                {
                    "page_number": idx_p,
                    "start_row": r1,
                    "end_row": r2,
                    "truncated": clipped_end < r2,
                    "rows": rows_data,
                }
            )

        return {
            "ok": True,
            "filename": p.name,
            "sheet": ws.title,
            "orientation": orientation,
            "paper_size": "A4",
            "total_pages": len(pages_ranges),
            "shown_pages": len(pages_out),
            "col_pcts": col_pcts,
            "row_breaks": break_rows,
            "pages": pages_out,
        }
    finally:
        wb.close()
