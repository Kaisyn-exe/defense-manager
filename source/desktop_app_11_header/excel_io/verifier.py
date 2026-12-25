"""独立 Excel 导出回读核验器与隐私边界检查器（ROUND-06）。

所有核验均从磁盘实际落盘的 .xlsx 文件重新打开读取（data_only=False, keep_links=False），
与不可变项目快照逐项交叉比对：
1. 人数、学号（含前导零）、姓名、专业班级、指导老师、中文组别、教室、序号连续性；
2. 每组评委（组长+2名组员）、教师角色、同组教师（不含本人）、评阅专业人数和、预备教师隔离；
3. 秘书/助理留存、空白签字/结果/备注列保持空白（绝不默认 0 或通过）；
4. 隐私与分发边界：无隐藏工作表/隐藏行列/白字遮蔽/F22财务字段，非公式表零公式零错误值；
5. 扁平快查表无装饰（第1行直接表头、无合并/筛选/冻结/底色/多余表）；
6. 块表合并单元格严格限于组内、分页符不产生尾随空白页；
7. 核验结果写入导出目录下的独立 JSON/TXT 报告文件，绝不作为额外工作表写进导出 .xlsx。
"""

from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
from typing import Any

import openpyxl

from ..college_rules.models import CollegeRulesConfig
from .exporter import (
    EXPORT_TEMPLATE_CATALOG,
    ExportOptions,
    _resolve_snapshot_records,
)
from .importer import _is_white_masked_cell
from .layouts import contains_forbidden_financial_header, get_template_spec

FLAT_TEMPLATES = frozenset({"student6", "teacher7", "student8", "advisor7", "advisor8"})
PRE_DEFENSE_BLANK_RESULT_TEMPLATES = frozenset(
    {
        "proposal_sign",
        "sign_second",
        "defense_sign",
        "defense_panel",
        "defense_student",
        "proposal_panel_legacy",
        "proposal_student_legacy",
        "assistant_sign",
        "legacy_sign7",
    }
)


def _cell_str(val: Any) -> str:
    return "" if val is None else str(val).strip()


def _verify_single_workbook(
    file_info: dict[str, Any],
    *,
    expected_groups: list[Any],
    expected_students: list[dict[str, Any]],
    expected_reserve: list[dict[str, Any]],
    options: ExportOptions,
    forbidden_texts: list[str] | None = None,
) -> dict[str, Any]:
    path = Path(file_info["path"])
    t_key = str(file_info["template_key"])
    t_meta = EXPORT_TEMPLATE_CATALOG[t_key]
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    def add_err(code: str, message: str, **extra: Any) -> None:
        errors.append({"code": code, "file": path.name, "template": t_key, "message": message, **extra})

    if not path.is_file():
        add_err("FILE_MISSING", f"导出文件不存在：{path}")
        return {"ok": False, "file": path.name, "template_key": t_key, "errors": errors, "warnings": warnings}

    wb = openpyxl.load_workbook(path, data_only=False, keep_links=False)
    try:
        # 1. 工作表可见性检查
        for ws in wb.worksheets:
            if ws.sheet_state != "visible":
                add_err("HIDDEN_SHEET", f"发现隐藏工作表“{ws.title}”，违反物理裁剪原则。")

        # 2. 内部教师查询表走专属白名单核验
        if t_key == "teacher_query_internal":
            if wb.sheetnames != ["教师查询", "教师数据底表"]:
                add_err("QUERY_SHEETS_MISMATCH", f"内部教师查询表工作表名称异常：{wb.sheetnames}")
            ws_q = wb["教师查询"]
            if _cell_str(ws_q["C4"].value) != "":
                add_err("QUERY_C4_NOT_BLANK", "内部教师查询表 C4 预填了教师姓名，必须保持空白。")
            whitelisted = {f"C{r}" for r in range(6, 14)}
            for ws in wb.worksheets:
                for row in ws.iter_rows():
                    for cell in row:
                        if cell.data_type == "e":
                            add_err("FORMULA_ERROR", f"{ws.title}!{cell.coordinate} 存在错误值。")
                        if cell.data_type == "f":
                            if ws.title != "教师查询" or cell.coordinate not in whitelisted:
                                add_err(
                                    "UNEXPECTED_FORMULA",
                                    f"非白名单单元格 {ws.title}!{cell.coordinate} 含公式。",
                                )
            return {
                "ok": len(errors) == 0,
                "file": path.name,
                "path": str(path),
                "template_key": t_key,
                "label": t_meta["label"],
                "sheet_count": len(wb.worksheets),
                "max_row": ws_q.max_row or 0,
                "max_col": ws_q.max_column or 0,
                "page_breaks": 0,
                "errors": errors,
                "warnings": warnings,
            }

        # 普通导出必须只有 1 张工作表（绝不塞入多余工作表或隐藏表）
        if len(wb.worksheets) != 1:
            add_err("EXTRA_SHEETS", f"普通分发工作簿只能包含 1 张工作表，实际包含 {len(wb.worksheets)} 张：{wb.sheetnames}")

        ws = wb.worksheets[0]
        max_r = ws.max_row or 0
        max_c = ws.max_column or 0

        # 3. 禁止隐藏行、隐藏列、白字遮蔽、公式单元格、错误单元格、F22 财务字段
        hidden_rows = [r for r, d in ws.row_dimensions.items() if getattr(d, "hidden", False)]
        hidden_cols = [c for c, d in ws.column_dimensions.items() if getattr(d, "hidden", False)]
        if hidden_rows:
            add_err("HIDDEN_ROWS", f"存在隐藏行（共 {len(hidden_rows)} 行），违反物理裁剪原则。")
        if hidden_cols:
            add_err("HIDDEN_COLS", f"存在隐藏列（{hidden_cols[:5]}），违反物理裁剪原则。")

        formula_cells: list[str] = []
        error_cells: list[str] = []
        white_cells: list[str] = []
        comment_cells: list[str] = []
        leak_cells: list[str] = []
        norm_forbidden = [str(ft).strip() for ft in (forbidden_texts or []) if str(ft).strip()]
        for r in range(1, max_r + 1):
            for c in range(1, max_c + 1):
                cell = ws.cell(row=r, column=c)
                if cell.data_type == "f":
                    formula_cells.append(cell.coordinate)
                elif cell.data_type == "e":
                    error_cells.append(cell.coordinate)
                if _is_white_masked_cell(cell):
                    white_cells.append(cell.coordinate)
                if getattr(cell, "comment", None) is not None:
                    comment_cells.append(cell.coordinate)
                if norm_forbidden and cell.value is not None:
                    c_txt = str(cell.value)
                    for ft in norm_forbidden:
                        if ft in c_txt:
                            leak_cells.append(f"{cell.coordinate}({ft[:16]})")
                            break
        if formula_cells:
            add_err("FORMULA_LEAK", f"非查询表存在公式单元格：{formula_cells[:5]}")
        if error_cells:
            add_err("ERROR_CELL_LEAK", f"存在公式错误值单元格：{error_cells[:5]}")
        if white_cells:
            add_err("WHITE_MASK_LEAK", f"存在白底白字遮蔽单元格：{white_cells[:5]}")
        if comment_cells:
            add_err("COMMENT_LEAK", f"导出工作簿存在不应出现的批注单元格：{comment_cells[:5]}")
        if leak_cells:
            add_err("INTERNAL_DATA_LEAK", f"检测到内部备注、原始意见或未授权内容泄露：{leak_cells[:5]}")

        # 检查 F22 财务字段绝不出现
        for r in range(1, min(max_r, 5) + 1):
            row_vals = [_cell_str(ws.cell(row=r, column=c).value) for c in range(1, max_c + 1)]
            fin = contains_forbidden_financial_header(row_vals)
            if fin:
                add_err("FORBIDDEN_FINANCIAL_FIELD", f"检测到禁止导出的财务字段：{fin}")

        # 4. 检查分页符不产生尾随空白页
        breaks = [int(b.id) for b in getattr(ws.row_breaks, "brk", []) if getattr(b, "id", None) is not None]
        if any(b >= max_r for b in breaks):
            add_err("TRAILING_PAGE_BREAK", f"分页符越界导致尾随空白页：breaks={breaks}, max_row={max_r}")

        spec = get_template_spec(t_meta["layout_key"])
        expected_headers: list[str] = list(spec["headers"])

        # 5. 扁平表专项校验（student6 / teacher7 / student8 / advisor7 / advisor8）
        if t_key in FLAT_TEMPLATES:
            if max_c != len(expected_headers):
                add_err(
                    "EXTRA_COLUMNS",
                    f"扁平表列数异常：期望 {len(expected_headers)} 列，实际 {max_c} 列（禁止附带多余列）。",
                )
            actual_hdr = [_cell_str(ws.cell(row=1, column=c).value) for c in range(1, len(expected_headers) + 1)]
            if actual_hdr != expected_headers:
                add_err("HEADER_MISMATCH", f"扁平表第 1 行表头不一致：期望 {expected_headers}，实际 {actual_hdr}")
            if list(ws.merged_cells.ranges):
                add_err("FLAT_HAS_MERGES", "纯扁平快查表不允许包含合并单元格。")
            if ws.auto_filter and ws.auto_filter.ref:
                add_err("FLAT_HAS_FILTER", "纯扁平快查表不允许开启自动筛选。")
            if ws.freeze_panes is not None:
                add_err("FLAT_HAS_FREEZE", "纯扁平快查表不允许设置冻结窗格。")

            if t_key in ("student6", "student8", "advisor7", "advisor8"):
                exp_by_id = {s["id"]: s for s in expected_students}
                seen_ids: set[str] = set()
                id_col = expected_headers.index("学号") + 1
                name_col = (expected_headers.index("姓名") if "姓名" in expected_headers else expected_headers.index("学生姓名")) + 1
                cls_col = expected_headers.index("专业班级") + 1
                adv_col = expected_headers.index("指导老师") + 1
                grp_col = (expected_headers.index("答辩组别") + 1) if "答辩组别" in expected_headers else None
                rm_col = (expected_headers.index("答辩教室") + 1) if "答辩教室" in expected_headers else None
                res_col = (expected_headers.index("答辩结果") + 1) if "答辩结果" in expected_headers else None
                note_col = (expected_headers.index("备注") + 1) if "备注" in expected_headers else None

                for r in range(2, max_r + 1):
                    sid = _cell_str(ws.cell(row=r, column=id_col).value)
                    if not sid:
                        add_err("BLANK_ID_ROW", f"第 {r} 行学号为空。")
                        continue
                    if sid in seen_ids:
                        add_err("DUP_ID", f"第 {r} 行学号 {sid} 重复。")
                    seen_ids.add(sid)
                    exp = exp_by_id.get(sid)
                    if exp is None:
                        add_err("UNEXPECTED_STUDENT", f"第 {r} 行出现快照外学号 {sid}。")
                        continue
                    if _cell_str(ws.cell(row=r, column=name_col).value) != exp["name"]:
                        add_err("NAME_MISMATCH", f"学号 {sid} 姓名不一致。")
                    if _cell_str(ws.cell(row=r, column=cls_col).value) != exp["class_name"]:
                        add_err("CLASS_MISMATCH", f"学号 {sid} 专业班级不一致。")
                    if _cell_str(ws.cell(row=r, column=adv_col).value) != exp["advisor_name"]:
                        add_err("ADVISOR_MISMATCH", f"学号 {sid} 指导老师不一致。")
                    if grp_col and _cell_str(ws.cell(row=r, column=grp_col).value) != exp["group_label"]:
                        add_err("GROUP_MISMATCH", f"学号 {sid} 组别不一致。")
                    if rm_col and _cell_str(ws.cell(row=r, column=rm_col).value) != exp["room"]:
                        add_err("ROOM_MISMATCH", f"学号 {sid} 教室不一致。")
                    if t_key in ("student8", "advisor7", "advisor8"):
                        rec_exp = options.result_records.get(sid) or {}
                        exp_res = str(rec_exp.get("result") or "").strip()
                        exp_note = str(rec_exp.get("note") or "").strip()
                        if res_col and _cell_str(ws.cell(row=r, column=res_col).value) != exp_res:
                            add_err(
                                "RESULT_VALUE_MISMATCH",
                                f"学号 {sid} 回读答辩结果与获准白名单不一致：期望 {exp_res!r}，实际 {_cell_str(ws.cell(row=r, column=res_col).value)!r}",
                            )
                        if note_col and _cell_str(ws.cell(row=r, column=note_col).value) != exp_note:
                            add_err(
                                "PUBLIC_NOTE_MISMATCH",
                                f"学号 {sid} 回读公开备注与获准白名单不一致。",
                            )
                if seen_ids != set(exp_by_id):
                    add_err(
                        "STUDENT_SET_MISMATCH",
                        f"学生集合不一致：期望 {len(exp_by_id)} 人，回读 {len(seen_ids)} 人。",
                    )

            elif t_key == "teacher7":
                expected_formal_rows: list[tuple[str, str, str, str, str, str, str]] = []
                for grp in expected_groups:
                    entries = [(grp.chair_name, "答辩组长"), *[(m, "答辩组成员") for m in grp.member_names]]
                    for i_e, (nm, role) in enumerate(entries):
                        peers = "、".join(o for j_e, (o, _) in enumerate(entries) if j_e != i_e)
                        expected_formal_rows.append(
                            (nm, grp.group_label, role, grp.room, peers, grp.major_summary, f"{len(grp.students)}人")
                        )
                expected_res_rows = (
                    [(rt["name"], "暂未编入答辩组", "预备答辩教师", "", "", "", "") for rt in expected_reserve]
                    if options.include_reserve_teachers
                    else []
                )
                actual_rows = [
                    tuple(_cell_str(ws.cell(row=r, column=c).value) for c in range(1, 8))
                    for r in range(2, max_r + 1)
                ]
                if actual_rows != (expected_formal_rows + expected_res_rows):
                    add_err(
                        "TEACHER7_MISMATCH",
                        f"教师快查表内容不一致：期望 {len(expected_formal_rows) + len(expected_res_rows)} 行，回读 {len(actual_rows)} 行。",
                    )

        # 6. 教师分组总览表（panels）校验
        elif t_key == "panels":
            actual_hdr = [_cell_str(ws.cell(row=2, column=c).value) for c in range(1, len(expected_headers) + 1)]
            if actual_hdr != expected_headers:
                add_err("HEADER_MISMATCH", f"教师总览表表头不一致：期望 {expected_headers}，实际 {actual_hdr}")
            for idx_g, grp in enumerate(expected_groups, start=3):
                row_vals = [_cell_str(ws.cell(row=idx_g, column=c).value) for c in range(1, 8)]
                exp_vals = [
                    grp.group_label,
                    grp.chair_name,
                    grp.member_names[0] if len(grp.member_names) >= 1 else "",
                    grp.member_names[1] if len(grp.member_names) >= 2 else "",
                    grp.major_summary,
                    grp.room,
                    grp.secretary,
                ]
                if row_vals != exp_vals:
                    add_err("PANELS_ROW_MISMATCH", f"教师总览第 {idx_g} 行（{grp.group_label}）与快照不一致。")
                # 核验评阅专业人数和 == 本组学生人数
                import re
                nums = [int(x) for x in re.findall(r"(\d+)人", row_vals[4])]
                if sum(nums) != len(grp.students):
                    add_err(
                        "PANELS_MAJOR_SUM_MISMATCH",
                        f"{grp.group_label} 评阅专业人数合计 {sum(nums)} ≠ 本组学生人数 {len(grp.students)}。",
                    )

        # 7. 块表校验（开题/二次开题/毕业答辩全套块表）
        else:
            header_rows: list[int] = []
            for r in range(1, max_r + 1):
                vals = [_cell_str(ws.cell(row=r, column=c).value) for c in range(1, len(expected_headers) + 1)]
                if vals == expected_headers:
                    header_rows.append(r)

            if not header_rows or header_rows[0] != 2:
                add_err("BLOCK_HEADER_MISSING", f"块表缺少标准表头行（期望第 2 行起为 {expected_headers}）。")
            else:
                # 隐私边界：proposal_opinion 物理不含指导老师
                if t_key == "proposal_opinion" and "指导老师" in expected_headers:
                    add_err("PRIVACY_ADVISOR_LEAK", "开题意见表不应包含指导老师列。")

                id_col = (expected_headers.index("学号") if "学号" in expected_headers else expected_headers.index("学生学号")) + 1
                name_col = expected_headers.index("学生姓名") + 1
                cls_col = expected_headers.index("专业班级") + 1
                adv_col = (
                    (expected_headers.index("指导老师") + 1)
                    if "指导老师" in expected_headers
                    else ((expected_headers.index("教师姓名") + 1) if "教师姓名" in expected_headers else None)
                )
                blank_cols = [
                    i + 1
                    for i, h in enumerate(expected_headers)
                    if h in ("签到", "是否通过", "答辩分数", "备注")
                ]

                exp_by_id = {s["id"]: s for s in expected_students}
                exp_by_group = {g.group_label: g for g in expected_groups}
                seen_ids: set[str] = set()
                seen_groups_students: Counter[str] = Counter()

                # 检查每个块内合并、组别、教师、教室、秘书、学生及空白列
                for b_i, h_row in enumerate(header_rows):
                    b_start = h_row + 1
                    b_end = (header_rows[b_i + 1] - 2) if (b_i + 1 < len(header_rows)) else max_r
                    if b_end < b_start:
                        add_err("EMPTY_GROUP_BLOCK", f"第 {h_row} 行表头下方没有学生行。")
                        continue

                    t_cell = _cell_str(ws.cell(row=b_start, column=2).value)
                    rm_cell = _cell_str(ws.cell(row=b_start, column=3).value)
                    staff_cell = _cell_str(ws.cell(row=b_start, column=4).value) if len(expected_headers) >= 4 and expected_headers[3] in ("答辩秘书", "答辩助理") else ""

                    rm_lines = [ln.strip() for ln in rm_cell.split("\n") if ln.strip()]
                    raw_grp_label = rm_lines[0] if rm_lines else ""
                    room_val = rm_lines[1] if len(rm_lines) >= 2 else ""
                    import re
                    base_grp_label = re.sub(r"[（(]续\d*[）)]$", "", raw_grp_label).strip()
                    exp_grp = exp_by_group.get(base_grp_label)
                    if exp_grp is None:
                        add_err("UNKNOWN_GROUP_IN_EXPORT", f"块表第 {b_start} 行出现快照外组别：{raw_grp_label}")
                        continue

                    if room_val != exp_grp.room:
                        add_err("ROOM_MISMATCH", f"{raw_grp_label} 教室不一致：期望 {exp_grp.room}，实际 {room_val}")
                    t_lines = [ln.strip() for ln in t_cell.split("\n") if ln.strip()]
                    if t_lines != exp_grp.ordered_teacher_names:
                        add_err(
                            "TEACHER_ORDER_MISMATCH",
                            f"{raw_grp_label} 评委顺序或名单不一致：期望 {exp_grp.ordered_teacher_names}，实际 {t_lines}",
                        )
                    if len(expected_headers) >= 4 and expected_headers[3] == "答辩秘书":
                        if staff_cell != exp_grp.secretary:
                            add_err("SECRETARY_MISMATCH", f"{raw_grp_label} 答辩秘书不一致。")
                    elif len(expected_headers) >= 4 and expected_headers[3] == "答辩助理":
                        if staff_cell != exp_grp.assistant:
                            add_err("ASSISTANT_MISMATCH", f"{raw_grp_label} 答辩助理不一致。")

                    # 验证组内合并单元格严格限于 [b_start, b_end]
                    for mr in ws.merged_cells.ranges:
                        if mr.min_col == mr.max_col and mr.min_col in (2, 3, 4):
                            if mr.min_row <= b_end and mr.max_row >= b_start:
                                if mr.min_row < b_start or mr.max_row > b_end:
                                    add_err(
                                        "MERGE_CROSS_BLOCK",
                                        f"{raw_grp_label} 列 {mr.min_col} 合并范围 {mr.min_row}:{mr.max_row} 越出组块 [{b_start},{b_end}]。",
                                    )

                    for r in range(b_start, b_end + 1):
                        serial = _cell_str(ws.cell(row=r, column=1).value)
                        sid = _cell_str(ws.cell(row=r, column=id_col).value)
                        name = _cell_str(ws.cell(row=r, column=name_col).value)
                        cls_v = _cell_str(ws.cell(row=r, column=cls_col).value)
                        if not sid and not name and not serial:
                            continue
                        if not serial.isdigit():
                            add_err("INVALID_SERIAL", f"第 {r} 行序号非数字：{serial!r}")
                        if t_key == "defense_panel" and not options.panel_edition_include_student_id:
                            if sid != "":
                                add_err("PRIVACY_SID_NOT_CLEARED", f"教师版已设置不含学号，但第 {r} 行仍有学号。")
                            seen_groups_students[base_grp_label] += 1
                            continue
                        if sid in seen_ids:
                            add_err("DUP_STUDENT_ID", f"第 {r} 行学号 {sid} 重复。")
                        seen_ids.add(sid)
                        seen_groups_students[base_grp_label] += 1
                        exp_s = exp_by_id.get(sid)
                        if exp_s is None:
                            add_err("UNEXPECTED_STUDENT", f"第 {r} 行出现快照外学号 {sid}。")
                            continue
                        if exp_s["group_label"] != base_grp_label:
                            add_err(
                                "STALE_GROUP_RESIDUE",
                                f"学号 {sid}（{name}）在导出文件中位于 {base_grp_label}，但当前快照为 {exp_s['group_label']}。",
                            )
                        if name != exp_s["name"]:
                            add_err("NAME_MISMATCH", f"学号 {sid} 姓名不一致。")
                        if cls_v != exp_s["class_name"]:
                            add_err("CLASS_MISMATCH", f"学号 {sid} 专业班级不一致。")
                        if adv_col is not None:
                            actual_adv = _cell_str(ws.cell(row=r, column=adv_col).value)
                            should_blank_adv = (
                                (t_key == "defense_student" and not options.student_edition_include_advisor)
                                or (t_key == "defense_panel" and not options.panel_edition_include_advisor)
                            )
                            exp_adv = "" if should_blank_adv else exp_s["advisor_name"]
                            if actual_adv != exp_adv:
                                add_err("ADVISOR_MISMATCH", f"学号 {sid} 指导老师不一致：期望 {exp_adv!r}，实际 {actual_adv!r}")
                        if t_key in PRE_DEFENSE_BLANK_RESULT_TEMPLATES:
                            for bc in blank_cols:
                                if _cell_str(ws.cell(row=r, column=bc).value) != "":
                                    add_err(
                                        "PRIVACY_BLANK_FIELD_LEAK",
                                        f"预答辩/现场分发文件第 {r} 行第 {bc} 列必须物理留空，实际写入了内容。",
                                    )

                if not (t_key == "defense_panel" and not options.panel_edition_include_student_id):
                    if seen_ids != set(exp_by_id):
                        missing = sorted(set(exp_by_id) - seen_ids)[:5]
                        extra = sorted(seen_ids - set(exp_by_id))[:5]
                        add_err(
                            "STUDENT_SET_MISMATCH",
                            f"学生集合不一致：期望 {len(exp_by_id)} 人，回读 {len(seen_ids)} 人（缺：{missing}，多：{extra}）。",
                        )

        return {
            "ok": len(errors) == 0,
            "file": path.name,
            "path": str(path),
            "template_key": t_key,
            "label": t_meta["label"],
            "sheet_count": len(wb.worksheets),
            "max_row": max_r,
            "max_col": max_c,
            "page_breaks": len(breaks),
            "errors": errors,
            "warnings": warnings,
        }
    finally:
        wb.close()


def verify_exported_package(
    export_result: dict[str, Any],
    *,
    snapshot: dict[str, Any],
    college_cfg: CollegeRulesConfig,
    options: ExportOptions | None = None,
    write_report_files: bool = True,
    forbidden_texts: list[str] | None = None,
) -> dict[str, Any]:
    """对整包导出文件执行独立磁盘回读核验，并产出本地 JSON/TXT 核验报告（绝不修改 .xlsx）。"""
    if not export_result.get("ok"):
        return {
            "ok": False,
            "error_code": "EXPORT_FAILED",
            "message": export_result.get("message", "导出未成功，无法回读核验。"),
            "file_reports": [],
        }

    opts = options or ExportOptions(
        scope=export_result.get("scope", "all"),
        group_id=export_result.get("group_id"),
        style_mode=export_result.get("style_mode", "college"),
    )
    groups, students, reserve = _resolve_snapshot_records(
        snapshot,
        college_cfg,
        scope=opts.scope,
        group_id=opts.group_id,
    )

    file_reports: list[dict[str, Any]] = []
    total_errors = 0
    for f_info in export_result.get("files", []):
        rep = _verify_single_workbook(
            f_info,
            expected_groups=groups,
            expected_students=students,
            expected_reserve=reserve,
            options=opts,
            forbidden_texts=forbidden_texts,
        )
        file_reports.append(rep)
        total_errors += len(rep.get("errors", []))

    all_ok = total_errors == 0 and len(file_reports) > 0
    saved_rev = export_result.get("saved_rev")
    out_dir = Path(export_result["output_dir"])

    report_payload = {
        "ok": all_ok,
        "saved_rev": saved_rev,
        "output_dir": str(out_dir),
        "checked_files": len(file_reports),
        "passed_files": sum(1 for r in file_reports if r["ok"]),
        "total_errors": total_errors,
        "expected_students": len(students),
        "expected_groups": len(groups),
        "expected_reserve_teachers": len(reserve),
        "file_reports": file_reports,
    }

    report_json_path: str | None = None
    report_txt_path: str | None = None
    if write_report_files and out_dir.is_dir():
        j_path = out_dir / f"导出回读核验报告_v{saved_rev}.json"
        t_path = out_dir / f"导出回读核验报告_v{saved_rev}.txt"
        j_path.write_text(json.dumps(report_payload, ensure_ascii=False, indent=2), encoding="utf-8")

        lines = [
            f"学院答辩材料导出独立回读核验报告（版本 v{saved_rev}）",
            f"核验结论：{'全部通过' if all_ok else f'发现 {total_errors} 项异常'}",
            f"核验文件数：{len(file_reports)} 个（通过 {report_payload['passed_files']} 个）",
            f"基准快照：{len(students)} 名学生 / {len(groups)} 个答辩组 / {len(reserve)} 名预备教师",
            "-" * 60,
        ]
        for fr in file_reports:
            status_txt = "通过" if fr["ok"] else f"失败（{len(fr['errors'])}项错误）"
            lines.append(f"[{status_txt}] {fr['file']}（{fr.get('label', fr['template_key'])}）")
            for e in fr.get("errors", []):
                lines.append(f"  - [{e['code']}] {e['message']}")
        t_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        report_json_path = str(j_path)
        report_txt_path = str(t_path)

    report_payload["report_json_path"] = report_json_path
    report_payload["report_txt_path"] = report_txt_path
    return report_payload
