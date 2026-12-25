"""学院历年 Excel 格式识别、安全导入、错误定位与多源差异对比引擎（ROUND-06 P0 A）。

覆盖要点：
1. 识别 .xlsx / 粘贴制表符文本；拒绝 .xls、加密或损坏工作簿并明确提示转存 .xlsx；
   屏蔽宏与外部链接，拒绝无缓存公式、公式错误值、超长数值型学号精度截断；
   对带零填充格式的数字学号（如 number_format='000000'）可无损还原并在预览显式标出。
2. 支持 6 类学院真实表型：
   - 选题确认表（selection）
   - 历年分组块表（block_proposal / block_defense / block_sign / block_legacy）
   - 教师总览表（panels，严格按列索引区分两个同名“答辩组成员”列，分离预备教师）
   - 学生/教师扁平快查表（flat_student / flat_teacher）
   - 空白打印页（blank_sheet，默认不选中）
   - F22 财务信息表（financial_blocked，自动拦截禁导）
3. 严格按动态专业目录匹配专业与班级，不写死专业，不把“实验班”“专升本”拆成新专业；
   “教师姓名”/“教师老师”等歧义列不猜测，交由预览确认；
   历史块表只按组内范围展开 B/C/D 合并单元格，绝不向下填充学生或结果，不默认首行教师为组长；
   区分真正空行、仅有序号的空白占位行（330/321、375/372、352/341）与缺学号错误行。
4. 支持两个工作簿/工作表的结构化差异对比（学生变动、组别调整、评委变更、结果/备注空串与文本差异），
   严禁“后导入静默覆盖先导入”。
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import Any
import zipfile

import openpyxl
from openpyxl.utils import get_column_letter

from ..college_rules.models import MajorDef, resolve_major_token
from .layouts import (
    cn_to_group_id,
    contains_forbidden_financial_header,
    group_id_to_cn,
    group_index_from_id,
    group_sort_key,
)

OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
EXCEL_ERROR_TOKENS = frozenset({"#REF!", "#N/A", "#VALUE!", "#NAME?", "#DIV/0!", "#NUM!", "#NULL!"})

AMBIGUOUS_HEADERS = frozenset({"教师姓名", "教师老师"})

STUDENT_HEADER_ALIASES: dict[str, set[str]] = {
    "serial": {"序号", "编号"},
    "student_name": {"学生姓名", "姓名"},
    "student_id": {"学号", "学生学号"},
    "class_major": {"专业班级", "专业及班级", "班级"},
    "major_only": {"专业", "所属专业"},
    "advisor": {"指导老师", "指导教师", "确定导师姓名", "导师姓名", "导师"},
    "group_teachers": {"答辩教师", "答辩评委", "评委"},
    "group_room": {"答辩教室", "答辩组别及教室"},
    "group_label": {"答辩组别", "组别", "所在组别"},
    "secretary": {"答辩秘书"},
    "assistant": {"答辩助理"},
    "result": {"是否通过", "答辩分数", "答辩结果", "开题结果", "成绩"},
    "sign": {"签到", "学生签到"},
    "note": {"备注"},
    "locked": {"锁定组号", "锁定"},
}

TEACHER_FLAT_HEADERS = {"姓名", "所在组别", "本人角色", "答辩教室", "同组教师", "评阅专业", "本组学生人数"}
PANEL_HEADER_ANCHORS = {"组别", "答辩组长", "答辩组成员"}

_CLASS_CULTIVATION_SUFFIX = re.compile(
    r"(?:实验班|专升本|创新班|卓越班|双学位班|\d+班|\(\d+\)|（\d+）)"
)
_COHORT_TITLE_RE = re.compile(r"(20\d{2})\s*届")
_CHAIR_MARK_RE = re.compile(r"(?:[（(]\s*组长\s*[）)]|^\s*组长[：:]\s*)")
_RESERVE_LABEL_RE = re.compile(r"(?:预备(?:答辩)?教师|候补教师)")


def _clean(val: Any) -> str:
    if val is None:
        return ""
    return str(val).strip()


def _normalize_header(val: Any) -> str:
    return re.sub(r"\s+", "", _clean(val))


def _col_ref(row: int, col_1based: int) -> str:
    return f"{get_column_letter(col_1based)}{row}"


def _inspect_xlsx_container(path: Path) -> tuple[bool, str | None, str | None, list[str]]:
    """校验文件是否为无加密 .xlsx 容器，并返回 (ok, error_code, error_msg, security_warnings)。"""
    if not path.exists():
        return False, "FILE_NOT_FOUND", f"找不到文件：{path}", []
    if not path.is_file():
        return False, "INVALID_FILE", f"目标不是有效文件：{path}", []

    suffix = path.suffix.lower()
    try:
        head = path.read_bytes()[:8]
    except OSError as exc:
        return False, "FILE_READ_ERROR", f"无法读取文件：{exc}", []

    if suffix == ".xls" or head == OLE2_MAGIC:
        return (
            False,
            "UNSUPPORTED_XLS_OR_ENCRYPTED",
            "不支持旧版 .xls 或带密码加密的 Excel 文件，请先在 Excel 或 WPS 中另存为无密码 .xlsx 后再导入。",
            [],
        )
    if suffix not in (".xlsx", ".xlsm"):
        return (
            False,
            "UNSUPPORTED_EXTENSION",
            f"不支持的文件格式“{suffix or '无扩展名'}”，请另存为无密码 .xlsx 后再导入。",
            [],
        )

    warnings: list[str] = []
    try:
        with zipfile.ZipFile(path, "r") as zf:
            names = set(zf.namelist())
            if "EncryptedPackage" in names or "EncryptionInfo" in names:
                return (
                    False,
                    "ENCRYPTED_WORKBOOK",
                    "检测到加密工作簿，请先取消密码并在 Excel/WPS 中另存为无密码 .xlsx 后再导入。",
                    [],
                )
            if "[Content_Types].xml" not in names:
                return (
                    False,
                    "CORRUPTED_WORKBOOK",
                    "文件不是有效的 .xlsx 工作簿（缺少内容清单），请检查文件是否损坏。",
                    [],
                )
            if any("vbaProject" in n for n in names):
                warnings.append("检测到工作簿包含 VBA 宏，已按只读安全策略屏蔽，不执行任何宏。")
            if any(n.startswith("xl/externalLinks/") for n in names):
                warnings.append("检测到工作簿包含外部链接，已禁用外部链接加载。")
    except zipfile.BadZipFile:
        return (
            False,
            "CORRUPTED_WORKBOOK",
            "工作簿文件已损坏或并非标准 .xlsx 格式，请重新在 Excel/WPS 中另存为 .xlsx。",
            [],
        )
    return True, None, None, warnings


def _read_cell_text(
    ws_raw: Any,
    ws_val: Any,
    row: int,
    col: int,
    *,
    is_id_col: bool = False,
) -> tuple[str, dict[str, Any] | None, dict[str, Any] | None]:
    """安全读取单元格文本。

    返回 (text, error_dict_or_None, recovered_zero_pad_or_None)。
    """
    c_raw = ws_raw.cell(row=row, column=col)
    c_val = ws_val.cell(row=row, column=col)
    raw_v = c_raw.value
    val_v = c_val.value

    if c_raw.data_type == "e" or c_val.data_type == "e":
        tok = _clean(val_v or raw_v)
        return (
            "",
            {
                "code": "FORMULA_ERROR",
                "sheet": ws_raw.title,
                "row": row,
                "col": col,
                "cell": _col_ref(row, col),
                "message": f"单元格 {_col_ref(row, col)} 存在公式错误值 {tok or '#ERR'}，请修正后再导入。",
            },
            None,
        )

    if isinstance(raw_v, str) and raw_v.strip().upper() in EXCEL_ERROR_TOKENS:
        return (
            "",
            {
                "code": "FORMULA_ERROR",
                "sheet": ws_raw.title,
                "row": row,
                "col": col,
                "cell": _col_ref(row, col),
                "message": f"单元格 {_col_ref(row, col)} 包含错误值 {raw_v.strip()}，请修正后再导入。",
            },
            None,
        )

    if c_raw.data_type == "f":
        if val_v is None:
            return (
                "",
                {
                    "code": "UNCACHED_FORMULA",
                    "sheet": ws_raw.title,
                    "row": row,
                    "col": col,
                    "cell": _col_ref(row, col),
                    "message": f"单元格 {_col_ref(row, col)} 为无缓存计算结果的公式（{raw_v}），请先在 Excel/WPS 中打开保存或复制为数值后再导入。",
                },
                None,
            )
        if isinstance(val_v, str) and val_v.strip().upper() in EXCEL_ERROR_TOKENS:
            return (
                "",
                {
                    "code": "FORMULA_ERROR",
                    "sheet": ws_raw.title,
                    "row": row,
                    "col": col,
                    "cell": _col_ref(row, col),
                    "message": f"公式单元格 {_col_ref(row, col)} 计算错误（{val_v.strip()}），请修正后再导入。",
                },
                None,
            )
        v = val_v
    else:
        v = raw_v

    if v is None:
        return "", None, None

    if isinstance(v, str):
        return v.strip(), None, None

    if isinstance(v, bool):
        return ("是" if v else "否"), None, None

    if isinstance(v, (int, float)):
        if is_id_col:
            # 检测 15 位以上数字型学号精度截断风险
            if isinstance(v, float):
                if not v.is_integer() or abs(v) >= 1e15:
                    return (
                        "",
                        {
                            "code": "ID_PRECISION_LOSS",
                            "sheet": ws_raw.title,
                            "row": row,
                            "col": col,
                            "cell": _col_ref(row, col),
                            "message": f"学号单元格 {_col_ref(row, col)} 为浮点数值（{v}），可能已发生 Excel 15 位精度截断，请将学号列设为文本格式后重新导出。",
                        },
                        None,
                    )
                iv = int(v)
            else:
                iv = int(v)
                if abs(iv) >= 10**15:
                    return (
                        "",
                        {
                            "code": "ID_PRECISION_LOSS",
                            "sheet": ws_raw.title,
                            "row": row,
                            "col": col,
                            "cell": _col_ref(row, col),
                            "message": f"学号单元格 {_col_ref(row, col)} 为超过 15 位的数值型数字（{iv}），存在精度截断风险，请先在 Excel 中设为文本格式。",
                        },
                        None,
                    )
            s = str(iv)
            nf = str(c_raw.number_format or "").strip()
            # 无损还原带纯零填充格式的数值型学号（例如 number_format='000000'）
            if re.fullmatch(r"0+", nf) and len(s) < len(nf) and iv >= 0:
                recovered = s.zfill(len(nf))
                return (
                    recovered,
                    None,
                    {
                        "sheet": ws_raw.title,
                        "row": row,
                        "col": col,
                        "cell": _col_ref(row, col),
                        "raw_numeric": iv,
                        "number_format": nf,
                        "recovered_id": recovered,
                    },
                )
            return s, None, None
        else:
            if isinstance(v, float) and v.is_integer():
                return str(int(v)), None, None
            return str(v), None, None

    return str(v).strip(), None, None


def _is_white_masked_cell(cell: Any) -> bool:
    """检测是否使用白底白字等视觉隐藏手段遮蔽单元格。"""
    try:
        val = _clean(cell.value)
        if not val:
            return False
        color = cell.font.color if cell.font else None
        if color is None:
            return False
        rgb = str(getattr(color, "rgb", "") or "").upper()
        if rgb in ("FFFFFFFF", "00FFFFFF", "FFFFFF"):
            fill_rgb = ""
            if cell.fill and cell.fill.fgColor:
                fill_rgb = str(getattr(cell.fill.fgColor, "rgb", "") or "").upper()
            if not fill_rgb or fill_rgb in ("00000000", "FFFFFFFF", "FFFFFF"):
                return True
    except Exception:
        return False
    return False


def resolve_major_from_class_text(
    raw_class_or_major: str,
    majors: list[MajorDef],
    *,
    major_overrides: dict[str, str] | None = None,
) -> tuple[str | None, str | None, dict[str, Any] | None]:
    """从专业班级或专业文本匹配动态专业目录，严禁写死专业或把“实验班/专升本”拆成新专业。

    返回 (major_id, status_code, detail)：
    - status_code is None: 唯一命中启用专业
    - status_code == "disabled": 命中已停用专业
    - status_code == "ambiguous": 命中多个专业，需人工确认
    - status_code == "unknown": 未识别，需人工映射或新增专业
    """
    raw = _clean(raw_class_or_major)
    if not raw:
        return None, "empty", {"raw": raw}

    overrides = major_overrides or {}
    if raw in overrides and _clean(overrides[raw]):
        target = _clean(overrides[raw])
        mid, err = resolve_major_token(target, majors, enabled_only=True)
        if mid:
            return mid, None, {"raw": raw, "override": target}

    # 1. 先尝试完整精确匹配
    exact_mid, exact_err = resolve_major_token(raw, majors, enabled_only=True)
    if exact_mid:
        return exact_mid, None, {"raw": raw, "match_mode": "exact"}
    if exact_err and exact_err.startswith("disabled:"):
        _, d_mid, d_name = exact_err.split(":", 2)
        return None, "disabled", {"raw": raw, "major_id": d_mid, "major_name": d_name}

    # 2. 在动态专业目录内按最长匹配子串匹配（适配“2022级经济与金融实验班1班”“2023级电子商务专升本2班”）
    raw_lower = raw.lower()
    enabled_hits: list[tuple[int, str, str]] = []
    for m in majors:
        if not m.enabled:
            continue
        best_len = 0
        best_tok = ""
        for tok in [m.name, m.short_name, *m.aliases]:
            t = _clean(tok)
            if not t:
                continue
            if t.lower() in raw_lower and len(t) > best_len:
                best_len = len(t)
                best_tok = t
        if best_len > 0:
            enabled_hits.append((best_len, m.major_id, best_tok))

    if enabled_hits:
        max_len = max(h[0] for h in enabled_hits)
        top_hits = [h for h in enabled_hits if h[0] == max_len]
        if len(top_hits) == 1:
            return top_hits[0][1], None, {
                "raw": raw,
                "match_mode": "class_substring",
                "matched_token": top_hits[0][2],
            }
        return None, "ambiguous", {
            "raw": raw,
            "candidates": [h[1] for h in top_hits],
        }

    # 3. 检查是否命中了已停用专业
    for m in majors:
        if m.enabled:
            continue
        for tok in [m.name, m.short_name, *m.aliases]:
            t = _clean(tok)
            if t and t.lower() in raw_lower:
                return None, "disabled", {
                    "raw": raw,
                    "major_id": m.major_id,
                    "major_name": m.name,
                }

    return None, "unknown", {
        "raw": raw,
        "has_class_suffix": bool(_CLASS_CULTIVATION_SUFFIX.search(raw)),
    }


def _map_header_to_field(header: str) -> str | None:
    h = _normalize_header(header)
    if not h or h in AMBIGUOUS_HEADERS:
        return None
    for field_name, aliases in STUDENT_HEADER_ALIASES.items():
        if h in aliases:
            return field_name
    return None


def _detect_sheet_structure(ws: Any) -> dict[str, Any]:
    """扫描单个工作表结构，识别表型、表头行、歧义列、财务拦截与空白打印页。"""
    max_r = ws.max_row or 0
    max_c = ws.max_column or 0
    hidden = ws.sheet_state != "visible"

    non_empty_rows: list[tuple[int, list[str]]] = []
    scan_limit = min(max_r, 600)
    col_limit = min(max_c, 30)
    for r in range(1, scan_limit + 1):
        vals = [_clean(ws.cell(row=r, column=c).value) for c in range(1, col_limit + 1)]
        if any(vals):
            # 裁剪尾随空列
            while vals and not vals[-1]:
                vals.pop()
            non_empty_rows.append((r, vals))

    if not non_empty_rows:
        return {
            "sheet": ws.title,
            "hidden": hidden,
            "rows": max_r,
            "cols": max_c,
            "detected_kind": "blank_sheet",
            "selectable": False,
            "reason": "空白工作表（如历史空白打印页），默认跳过。",
            "header_rows": [],
            "headers": [],
            "ambiguous_columns": [],
            "warnings": [],
        }

    # 检查 F22 财务字段拦截
    for r_idx, vals in non_empty_rows[:5]:
        fin_hits = contains_forbidden_financial_header(vals)
        if fin_hits:
            return {
                "sheet": ws.title,
                "hidden": hidden,
                "rows": max_r,
                "cols": max_c,
                "detected_kind": "financial_blocked",
                "selectable": False,
                "reason": f"检测到财务/敏感字段（{'、'.join(fin_hits)}），系统禁止导入答辩津贴或银行卡信息。",
                "header_rows": [r_idx],
                "headers": vals,
                "ambiguous_columns": [],
                "warnings": [],
            }

    # 查找所有表头行
    first_header_row: int | None = None
    first_headers: list[str] = []
    block_header_rows: list[int] = []
    detected_kind = "unknown"

    # 1. 先检查教师总览表（panels）
    for r_idx, vals in non_empty_rows[:5]:
        norm = [_normalize_header(v) for v in vals]
        if "组别" in norm and "答辩组长" in norm and "答辩组成员" in norm:
            first_header_row = r_idx
            first_headers = vals
            detected_kind = "panels"
            break

    # 2. 检查教师扁平快查表（teacher7）
    if detected_kind == "unknown":
        for r_idx, vals in non_empty_rows[:3]:
            norm = set(_normalize_header(v) for v in vals)
            if {"姓名", "所在组别", "本人角色"}.issubset(norm):
                first_header_row = r_idx
                first_headers = vals
                detected_kind = "flat_teacher"
                break

    # 3. 检查块表（重复分组表头：含 序号 + 答辩教师 + 答辩教室 + (学生姓名/姓名) + (学号/学生学号)）
    if detected_kind == "unknown":
        for r_idx, vals in non_empty_rows:
            norm = [_normalize_header(v) for v in vals]
            norm_set = set(norm)
            if (
                "序号" in norm_set
                and "答辩教师" in norm_set
                and "答辩教室" in norm_set
                and ("学生姓名" in norm_set or "姓名" in norm_set)
                and ("学号" in norm_set or "学生学号" in norm_set)
            ):
                block_header_rows.append(r_idx)
                if first_header_row is None:
                    first_header_row = r_idx
                    first_headers = vals
        if block_header_rows:
            norm_first = set(_normalize_header(v) for v in first_headers)
            if "签到" in norm_first:
                detected_kind = "block_sign"
            elif "答辩分数" in norm_first:
                detected_kind = "block_defense"
            elif "是否通过" in norm_first:
                detected_kind = "block_proposal"
            else:
                detected_kind = "block_legacy"

    # 4. 检查选题确认表（selection）或扁平学生表（flat_student）
    if detected_kind == "unknown":
        for r_idx, vals in non_empty_rows[:5]:
            norm = [_normalize_header(v) for v in vals]
            norm_set = set(norm)
            has_name = "学生姓名" in norm_set or "姓名" in norm_set
            has_id = "学号" in norm_set or "学生学号" in norm_set
            if has_name and has_id:
                first_header_row = r_idx
                first_headers = vals
                if "确定导师姓名" in norm_set or ("序号" in norm_set and "答辩组别" not in norm_set and "是否通过" not in norm_set):
                    detected_kind = "selection"
                else:
                    detected_kind = "flat_student"
                break

    ambiguous_cols: list[dict[str, Any]] = []
    mapped_cols: dict[str, int] = {}
    if first_headers:
        for idx, h in enumerate(first_headers):
            nh = _normalize_header(h)
            if nh in AMBIGUOUS_HEADERS:
                ambiguous_cols.append(
                    {
                        "col_index": idx,
                        "col_letter": get_column_letter(idx + 1),
                        "header": h,
                        "options": [
                            {"value": "advisor", "label": "指导老师"},
                            {"value": "ignore", "label": "忽略此列"},
                        ],
                    }
                )
            else:
                fname = _map_header_to_field(h)
                if fname and fname not in mapped_cols:
                    mapped_cols[fname] = idx

    warnings: list[str] = []
    if hidden:
        warnings.append("该工作表在原文件中处于隐藏状态，默认不勾选导入。")
    if detected_kind == "unknown":
        warnings.append("未能自动识别该工作表结构，请确认是否选错工作表。")

    return {
        "sheet": ws.title,
        "hidden": hidden,
        "rows": max_r,
        "cols": max_c,
        "detected_kind": detected_kind,
        "selectable": detected_kind not in ("blank_sheet", "financial_blocked", "unknown") and not hidden,
        "reason": "" if detected_kind != "unknown" else "未识别表头结构",
        "header_rows": block_header_rows if block_header_rows else ([first_header_row] if first_header_row else []),
        "headers": first_headers,
        "mapped_columns": mapped_cols,
        "ambiguous_columns": ambiguous_cols,
        "warnings": warnings,
    }


def inspect_excel_file(path: str | Path) -> dict[str, Any]:
    """只读检查 .xlsx 文件结构与每个工作表的可导入状态，绝不修改原文件。"""
    p = Path(path)
    ok, err_code, err_msg, sec_warnings = _inspect_xlsx_container(p)
    if not ok:
        return {
            "ok": False,
            "error_code": err_code,
            "message": err_msg,
            "path": str(p),
            "sheets": [],
            "warnings": sec_warnings,
        }

    try:
        wb = openpyxl.load_workbook(p, data_only=True, keep_links=False)
    except Exception as exc:
        return {
            "ok": False,
            "error_code": "CORRUPTED_WORKBOOK",
            "message": f"无法解析 .xlsx 工作簿：{exc}",
            "path": str(p),
            "sheets": [],
            "warnings": sec_warnings,
        }

    try:
        sheets = [_detect_sheet_structure(wb[name]) for name in wb.sheetnames]
    finally:
        wb.close()

    return {
        "ok": True,
        "path": str(p),
        "filename": p.name,
        "sheet_count": len(sheets),
        "sheets": sheets,
        "warnings": sec_warnings,
    }


def _parse_group_teachers_cell(raw_text: str) -> tuple[list[str], str | None, bool]:
    """解析块表 B 列多行答辩教师，绝不静默假设第一行为组长。

    返回 (teacher_names, explicit_chair_name_or_None, chair_confirmed)。
    """
    text = str(raw_text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return [], None, False
    if "\n" in text:
        parts = [p.strip() for p in text.split("\n") if p.strip()]
    else:
        parts = [p.strip() for p in re.split(r"[、,，;；\s]+", text) if p.strip()]

    cleaned: list[str] = []
    chair_name: str | None = None
    for part in parts:
        is_chair = bool(_CHAIR_MARK_RE.search(part))
        name = _CHAIR_MARK_RE.sub("", part).strip()
        if name:
            cleaned.append(name)
            if is_chair and chair_name is None:
                chair_name = name
    return cleaned, chair_name, (chair_name is not None)


def _parse_group_room_cell(raw_text: str) -> tuple[str, str]:
    """解析块表 C 列（如 '第一组\\nX3301'）为 (group_label, room)。"""
    text = str(raw_text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return "", ""
    lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
    if len(lines) >= 2:
        return lines[0], lines[1]
    single = lines[0]
    if "组" in single:
        return single, ""
    return "", single


def parse_excel_sheet(
    path: str | Path,
    *,
    sheet_name: str | None = None,
    majors: list[MajorDef] | None = None,
    expected_cohort: int | None = None,
    column_overrides: dict[str, str] | None = None,
    major_overrides: dict[str, str] | None = None,
    chair_overrides: dict[str, str] | None = None,
) -> dict[str, Any]:
    """解析单个工作表并返回完整预览结构（仅内存解析，不修改工作区）。"""
    p = Path(path)
    ok, err_code, err_msg, sec_warnings = _inspect_xlsx_container(p)
    if not ok:
        return {
            "ok": False,
            "error_code": err_code,
            "message": err_msg,
        }

    try:
        wb_raw = openpyxl.load_workbook(p, data_only=False, keep_links=False)
        wb_val = openpyxl.load_workbook(p, data_only=True, keep_links=False)
    except Exception as exc:
        return {
            "ok": False,
            "error_code": "CORRUPTED_WORKBOOK",
            "message": f"无法读取工作簿：{exc}",
        }

    try:
        target_name = sheet_name or wb_raw.sheetnames[0]
        if target_name not in wb_raw.sheetnames:
            return {
                "ok": False,
                "error_code": "SHEET_NOT_FOUND",
                "message": f"工作簿中不存在工作表“{target_name}”。",
            }

        ws_raw = wb_raw[target_name]
        ws_val = wb_val[target_name]
        struct = _detect_sheet_structure(ws_val)
        kind = struct["detected_kind"]

        if kind == "financial_blocked":
            return {
                "ok": False,
                "error_code": "FINANCIAL_SHEET_BLOCKED",
                "message": struct["reason"],
                "structure": struct,
            }
        if kind == "blank_sheet":
            return {
                "ok": False,
                "error_code": "BLANK_SHEET",
                "message": struct["reason"],
                "structure": struct,
            }
        if kind == "unknown":
            return {
                "ok": False,
                "error_code": "UNKNOWN_SHEET_FORMAT",
                "message": f"工作表“{target_name}”无法识别为学院答辩相关表型。",
                "structure": struct,
            }

        if kind == "panels":
            res = _parse_panels_sheet(ws_raw, ws_val, struct)
        elif kind == "flat_teacher":
            res = _parse_flat_teacher_sheet(ws_raw, ws_val, struct)
        elif kind.startswith("block_"):
            res = _parse_block_sheet(
                ws_raw,
                ws_val,
                struct,
                majors=majors or [],
                expected_cohort=expected_cohort,
                column_overrides=column_overrides or {},
                major_overrides=major_overrides or {},
                chair_overrides=chair_overrides or {},
            )
        else:
            res = _parse_flat_or_selection_sheet(
                ws_raw,
                ws_val,
                struct,
                majors=majors or [],
                expected_cohort=expected_cohort,
                column_overrides=column_overrides or {},
                major_overrides=major_overrides or {},
            )

        res["warnings"] = list(sec_warnings) + list(res.get("warnings", []))
        res["path"] = str(p)
        res["filename"] = p.name
        res["sheet"] = target_name
        res["detected_kind"] = kind
        return res
    finally:
        wb_raw.close()
        wb_val.close()


def _detect_hidden_or_masked(ws_raw: Any, max_row: int, max_col: int) -> list[dict[str, Any]]:
    """检测工作表中隐藏行、隐藏列及白字遮蔽单元格。"""
    issues: list[dict[str, Any]] = []
    hidden_rows = [
        r for r, dim in ws_raw.row_dimensions.items() if getattr(dim, "hidden", False) and r <= max_row
    ]
    hidden_cols = [
        c for c, dim in ws_raw.column_dimensions.items() if getattr(dim, "hidden", False)
    ]
    if hidden_rows:
        issues.append(
            {
                "code": "HIDDEN_ROWS",
                "sheet": ws_raw.title,
                "count": len(hidden_rows),
                "sample_rows": hidden_rows[:10],
                "message": f"检测到 {len(hidden_rows)} 行隐藏行（如第 {hidden_rows[0]} 行），请确认是否包含遮蔽数据。",
            }
        )
    if hidden_cols:
        issues.append(
            {
                "code": "HIDDEN_COLS",
                "sheet": ws_raw.title,
                "cols": hidden_cols[:10],
                "message": f"检测到隐藏列（{'、'.join(hidden_cols[:5])}），请确认来源表是否存在隐藏字段。",
            }
        )
    masked_cells: list[str] = []
    for r in range(1, min(max_row, 800) + 1):
        for c in range(1, min(max_col, 15) + 1):
            if _is_white_masked_cell(ws_raw.cell(row=r, column=c)):
                masked_cells.append(_col_ref(r, c))
                if len(masked_cells) >= 10:
                    break
        if len(masked_cells) >= 10:
            break
    if masked_cells:
        issues.append(
            {
                "code": "WHITE_MASKED_CELLS",
                "sheet": ws_raw.title,
                "sample_cells": masked_cells,
                "message": f"检测到白字遮蔽单元格（如 {', '.join(masked_cells[:5])}），疑似人工涂白版本，请核对数据来源。",
            }
        )
    return issues


def _check_title_cohort_warning(
    ws_val: Any,
    title_row: int,
    expected_cohort: int | None,
    warnings: list[dict[str, Any]],
) -> None:
    if title_row < 1 or expected_cohort is None:
        return
    title_text = _clean(ws_val.cell(row=title_row, column=1).value)
    if not title_text:
        return
    m = _COHORT_TITLE_RE.search(title_text)
    if m:
        found = int(m.group(1))
        if found != int(expected_cohort):
            warnings.append(
                {
                    "code": "STALE_COHORT_TITLE",
                    "sheet": ws_val.title,
                    "row": title_row,
                    "message": f"第 {title_row} 行标题标示“{found}届”，与当前项目“{expected_cohort}届”不一致，疑似沿用往届标题。",
                }
            )


def _apply_column_overrides(
    headers: list[str],
    base_map: dict[str, int],
    column_overrides: dict[str, str],
) -> tuple[dict[str, int], list[dict[str, Any]]]:
    """合并用户对歧义列（如“教师姓名”）的确认结果，未确认者仍留在 unresolved_ambiguous。"""
    col_map = dict(base_map)
    unresolved: list[dict[str, Any]] = []
    for idx, h in enumerate(headers):
        nh = _normalize_header(h)
        if nh in AMBIGUOUS_HEADERS:
            key_idx = str(idx)
            choice = column_overrides.get(key_idx) or column_overrides.get(h) or column_overrides.get(nh)
            if choice == "advisor":
                col_map["advisor"] = idx
            elif choice == "ignore":
                continue
            else:
                unresolved.append(
                    {
                        "col_index": idx,
                        "col_letter": get_column_letter(idx + 1),
                        "header": h,
                        "reason": f"表头“{h}”语义不明确（可能是指导老师或答辩教师），请手动确认列含义。",
                    }
                )
    return col_map, unresolved


def _parse_flat_or_selection_sheet(
    ws_raw: Any,
    ws_val: Any,
    struct: dict[str, Any],
    *,
    majors: list[MajorDef],
    expected_cohort: int | None,
    column_overrides: dict[str, str],
    major_overrides: dict[str, str],
) -> dict[str, Any]:
    header_row = struct["header_rows"][0]
    headers = struct["headers"]
    col_map, unresolved_amb = _apply_column_overrides(
        headers, struct["mapped_columns"], column_overrides
    )

    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = _detect_hidden_or_masked(ws_raw, ws_raw.max_row or 0, len(headers))
    if header_row > 1:
        _check_title_cohort_warning(ws_val, header_row - 1, expected_cohort, warnings)

    students: list[dict[str, Any]] = []
    seen_ids: dict[str, int] = {}
    recovered_zeros: list[dict[str, Any]] = []
    unmatched_majors: dict[str, dict[str, Any]] = {}
    disabled_majors: dict[str, dict[str, Any]] = {}
    blank_rows_skipped = 0
    empty_slot_rows_skipped = 0

    col_count = len(headers)
    for r in range(header_row + 1, (ws_raw.max_row or header_row) + 1):
        row_texts: list[str] = []
        row_has_err = False
        for c_idx in range(col_count):
            is_id = col_map.get("student_id") == c_idx
            txt, cerr, rec = _read_cell_text(ws_raw, ws_val, r, c_idx + 1, is_id_col=is_id)
            if cerr:
                errors.append(cerr)
                row_has_err = True
            if rec:
                recovered_zeros.append(rec)
            row_texts.append(txt)

        if row_has_err:
            continue

        if not any(row_texts):
            blank_rows_skipped += 1
            continue

        serial_val = row_texts[col_map["serial"]] if "serial" in col_map else ""
        name = row_texts[col_map["student_name"]] if "student_name" in col_map else ""
        sid = row_texts[col_map["student_id"]] if "student_id" in col_map else ""
        class_raw = row_texts[col_map["class_major"]] if "class_major" in col_map else ""
        major_only = row_texts[col_map["major_only"]] if "major_only" in col_map else ""
        advisor = row_texts[col_map["advisor"]] if "advisor" in col_map else ""
        group_label = row_texts[col_map["group_label"]] if "group_label" in col_map else ""
        room = row_texts[col_map["group_room"]] if "group_room" in col_map else ""
        result_val = row_texts[col_map["result"]] if "result" in col_map else ""
        note_val = row_texts[col_map["note"]] if "note" in col_map else ""
        locked_val = row_texts[col_map["locked"]] if "locked" in col_map else ""

        # 仅有序号的空白占位行
        non_serial_vals = [
            v for idx, v in enumerate(row_texts) if idx != col_map.get("serial") and v
        ]
        if serial_val.isdigit() and not non_serial_vals:
            empty_slot_rows_skipped += 1
            continue

        if name and not sid:
            errors.append(
                {
                    "code": "MISSING_STUDENT_ID",
                    "sheet": ws_raw.title,
                    "row": r,
                    "col": (col_map.get("student_id", 0) + 1),
                    "cell": _col_ref(r, col_map.get("student_id", 0) + 1),
                    "message": f"第 {r} 行学生“{name}”缺少学号，已拦截。",
                }
            )
            continue
        if sid and not name:
            errors.append(
                {
                    "code": "MISSING_STUDENT_NAME",
                    "sheet": ws_raw.title,
                    "row": r,
                    "col": (col_map.get("student_name", 0) + 1),
                    "cell": _col_ref(r, col_map.get("student_name", 0) + 1),
                    "message": f"第 {r} 行学号“{sid}”缺少学生姓名，已拦截。",
                }
            )
            continue
        if not sid and not name:
            # 可能是表尾说明行，记录警告
            warnings.append(
                {
                    "code": "NON_STUDENT_ROW_SKIPPED",
                    "sheet": ws_raw.title,
                    "row": r,
                    "message": f"第 {r} 行缺少学号与姓名（{' / '.join(v for v in row_texts if v)[:40]}），已跳过。",
                }
            )
            continue

        if sid in seen_ids:
            errors.append(
                {
                    "code": "DUPLICATE_STUDENT_ID",
                    "sheet": ws_raw.title,
                    "row": r,
                    "col": col_map["student_id"] + 1,
                    "cell": _col_ref(r, col_map["student_id"] + 1),
                    "first_row": seen_ids[sid],
                    "student_id": sid,
                    "message": f"学号 {sid}（{name}）在第 {seen_ids[sid]} 行与第 {r} 行重复。",
                }
            )
            continue
        seen_ids[sid] = r

        major_source = major_only or class_raw
        mid = ""
        if majors and major_source:
            resolved_mid, m_status, m_detail = resolve_major_from_class_text(
                major_source, majors, major_overrides=major_overrides
            )
            if resolved_mid:
                mid = resolved_mid
            elif m_status == "disabled":
                d_key = major_source
                disabled_majors.setdefault(
                    d_key,
                    {"raw": d_key, "major_id": m_detail.get("major_id", ""), "major_name": m_detail.get("major_name", ""), "rows": []},
                )["rows"].append(r)
            else:
                unmatched_majors.setdefault(
                    major_source,
                    {"raw": major_source, "status": m_status, "detail": m_detail, "rows": []},
                )["rows"].append(r)

        group_id = cn_to_group_id(group_label) if group_label else ""
        students.append(
            {
                "row": r,
                "student_id": sid,
                "name": name,
                "class_name": class_raw,
                "major_id": mid,
                "advisor": advisor,
                "group_label": group_label,
                "group_id": group_id,
                "room": room,
                "result": result_val,
                "note": note_val,
                "locked": locked_val or None,
            }
        )

    can_apply = (
        len(errors) == 0
        and len(unresolved_amb) == 0
        and len(unmatched_majors) == 0
        and len(disabled_majors) == 0
        and len(students) > 0
    )

    return {
        "ok": True,
        "can_apply": can_apply,
        "kind": struct["detected_kind"],
        "headers": headers,
        "mapped_columns": col_map,
        "ambiguous_columns": unresolved_amb,
        "students": students,
        "groups": [],
        "teachers": [],
        "reserve_teachers": [],
        "stats": {
            "valid_students": len(students),
            "group_count": len({s["group_label"] for s in students if s["group_label"]}),
            "blank_rows_skipped": blank_rows_skipped,
            "empty_slot_rows_skipped": empty_slot_rows_skipped,
            "error_count": len(errors),
            "warning_count": len(warnings),
            "recovered_leading_zeros_count": len(recovered_zeros),
        },
        "errors": errors,
        "warnings": warnings,
        "recovered_leading_zeros": recovered_zeros,
        "unmatched_majors": list(unmatched_majors.values()),
        "disabled_majors": list(disabled_majors.values()),
        "unconfirmed_chairs": [],
    }


def _parse_block_sheet(
    ws_raw: Any,
    ws_val: Any,
    struct: dict[str, Any],
    *,
    majors: list[MajorDef],
    expected_cohort: int | None,
    column_overrides: dict[str, str],
    major_overrides: dict[str, str],
    chair_overrides: dict[str, str],
) -> dict[str, Any]:
    header_rows: list[int] = list(struct["header_rows"])
    headers = struct["headers"]
    col_map, unresolved_amb = _apply_column_overrides(
        headers, struct["mapped_columns"], column_overrides
    )

    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = _detect_hidden_or_masked(ws_raw, ws_raw.max_row or 0, len(headers))

    # 预先收集列 B/C/D（索引 2/3/4）的合并区间，仅允许组内垂直合并
    col_merges: dict[int, list[tuple[int, int]]] = {2: [], 3: [], 4: []}
    for mr in ws_raw.merged_cells.ranges:
        if mr.min_col == mr.max_col and mr.min_col in (2, 3, 4):
            col_merges[mr.min_col].append((mr.min_row, mr.max_row))

    def _merged_top_row(r: int, c_1based: int, block_start: int, block_end: int) -> int:
        if c_1based not in col_merges:
            return r
        for min_r, max_r in col_merges[c_1based]:
            if min_r <= r <= max_r:
                # 严禁跨组引用合并单元格
                if min_r < block_start or max_r > block_end:
                    warnings.append(
                        {
                            "code": "CROSS_BLOCK_MERGE",
                            "sheet": ws_raw.title,
                            "row": r,
                            "col": c_1based,
                            "message": f"列 {get_column_letter(c_1based)} 的合并范围 {min_r}:{max_r} 越出当前分组块边界，已按块内截断读取。",
                        }
                    )
                    return max(min_r, block_start)
                return min_r
        return r

    students: list[dict[str, Any]] = []
    groups_out: list[dict[str, Any]] = []
    seen_ids: dict[str, int] = {}
    recovered_zeros: list[dict[str, Any]] = []
    unmatched_majors: dict[str, dict[str, Any]] = {}
    disabled_majors: dict[str, dict[str, Any]] = {}
    unconfirmed_chairs: list[dict[str, Any]] = []
    blank_rows_skipped = 0
    empty_slot_rows_skipped = 0

    col_count = len(headers)
    max_row = ws_raw.max_row or 0

    for b_idx, h_row in enumerate(header_rows):
        # 检查标题行届次是否陈旧
        if h_row > 1:
            _check_title_cohort_warning(ws_val, h_row - 1, expected_cohort, warnings)

        block_start = h_row + 1
        if b_idx + 1 < len(header_rows):
            # 下一块的 header_row - 1 是下一块的标题行
            block_end = header_rows[b_idx + 1] - 2
        else:
            block_end = max_row

        if block_end < block_start:
            continue

        # 组级信息仅取块首有效合并单元格（B=答辩教师, C=答辩教室/组别, D=答辩秘书/助理）
        first_teacher_r = _merged_top_row(block_start, 2, block_start, block_end)
        first_room_r = _merged_top_row(block_start, 3, block_start, block_end)
        first_staff_r = _merged_top_row(block_start, 4, block_start, block_end)

        raw_teachers_str, t_err, _ = _read_cell_text(ws_raw, ws_val, first_teacher_r, 2)
        raw_room_str, rm_err, _ = _read_cell_text(ws_raw, ws_val, first_room_r, 3)
        raw_staff_str, st_err, _ = _read_cell_text(ws_raw, ws_val, first_staff_r, 4)
        for e in (t_err, rm_err, st_err):
            if e:
                errors.append(e)

        teacher_names, explicit_chair, chair_confirmed = _parse_group_teachers_cell(raw_teachers_str)
        group_label, room = _parse_group_room_cell(raw_room_str)
        if not group_label:
            group_label = group_id_to_cn(f"G{b_idx + 1:02d}")
        group_id = cn_to_group_id(group_label)

        # 允许调用方通过 chair_overrides 显式确认历史块表组长
        override_chair = chair_overrides.get(group_id) or chair_overrides.get(group_label)
        if override_chair and override_chair in teacher_names:
            explicit_chair = override_chair
            chair_confirmed = True

        if teacher_names and not chair_confirmed:
            unconfirmed_chairs.append(
                {
                    "group_id": group_id,
                    "group_label": group_label,
                    "header_row": h_row,
                    "teachers": list(teacher_names),
                    "reason": f"{group_label}（第 {h_row} 行）未明确标注答辩组长，请确认组长人选（不默认第一行即为组长）。",
                }
            )

        staff_kind = "assistant" if "assistant" in col_map and "secretary" not in col_map else "secretary"
        group_students: list[str] = []

        for r in range(block_start, block_end + 1):
            # 只对非 B/C/D 列直接读值，绝不向下填充学生/学号/导师/结果
            row_vals: dict[int, str] = {}
            row_has_err = False
            for c_idx in range(col_count):
                if c_idx in (1, 2, 3):
                    continue
                is_id = col_map.get("student_id") == c_idx
                txt, cerr, rec = _read_cell_text(ws_raw, ws_val, r, c_idx + 1, is_id_col=is_id)
                if cerr:
                    errors.append(cerr)
                    row_has_err = True
                if rec:
                    recovered_zeros.append(rec)
                row_vals[c_idx] = txt

            if row_has_err:
                continue

            serial_val = row_vals.get(col_map.get("serial", -1), "")
            name = row_vals.get(col_map.get("student_name", -1), "")
            sid = row_vals.get(col_map.get("student_id", -1), "")
            class_raw = row_vals.get(col_map.get("class_major", -1), "")
            advisor = row_vals.get(col_map.get("advisor", -1), "")
            result_val = row_vals.get(col_map.get("result", -1), "")
            note_val = row_vals.get(col_map.get("note", -1), "")

            other_non_empty = [
                v for idx, v in row_vals.items() if idx != col_map.get("serial") and v
            ]
            if not serial_val and not other_non_empty:
                blank_rows_skipped += 1
                continue
            if serial_val.isdigit() and not other_non_empty:
                # 仅有空白序号占位槽（例如 330/321、375/372、352/341）
                empty_slot_rows_skipped += 1
                continue

            if name and not sid:
                errors.append(
                    {
                        "code": "MISSING_STUDENT_ID",
                        "sheet": ws_raw.title,
                        "row": r,
                        "col": col_map["student_id"] + 1,
                        "cell": _col_ref(r, col_map["student_id"] + 1),
                        "group_label": group_label,
                        "message": f"{group_label} 第 {r} 行学生“{name}”缺少学号，已拦截。",
                    }
                )
                continue
            if sid and not name:
                errors.append(
                    {
                        "code": "MISSING_STUDENT_NAME",
                        "sheet": ws_raw.title,
                        "row": r,
                        "col": col_map["student_name"] + 1,
                        "cell": _col_ref(r, col_map["student_name"] + 1),
                        "group_label": group_label,
                        "message": f"{group_label} 第 {r} 行学号“{sid}”缺少学生姓名，已拦截。",
                    }
                )
                continue
            if not sid and not name:
                warnings.append(
                    {
                        "code": "NON_STUDENT_ROW_SKIPPED",
                        "sheet": ws_raw.title,
                        "row": r,
                        "message": f"第 {r} 行缺少学号与姓名，已跳过。",
                    }
                )
                continue

            if sid in seen_ids:
                errors.append(
                    {
                        "code": "DUPLICATE_STUDENT_ID",
                        "sheet": ws_raw.title,
                        "row": r,
                        "col": col_map["student_id"] + 1,
                        "cell": _col_ref(r, col_map["student_id"] + 1),
                        "first_row": seen_ids[sid],
                        "student_id": sid,
                        "message": f"学号 {sid}（{name}）在第 {seen_ids[sid]} 行与第 {r} 行重复。",
                    }
                )
                continue
            seen_ids[sid] = r

            mid = ""
            if majors and class_raw:
                resolved_mid, m_status, m_detail = resolve_major_from_class_text(
                    class_raw, majors, major_overrides=major_overrides
                )
                if resolved_mid:
                    mid = resolved_mid
                elif m_status == "disabled":
                    disabled_majors.setdefault(
                        class_raw,
                        {
                            "raw": class_raw,
                            "major_id": m_detail.get("major_id", ""),
                            "major_name": m_detail.get("major_name", ""),
                            "rows": [],
                        },
                    )["rows"].append(r)
                else:
                    unmatched_majors.setdefault(
                        class_raw,
                        {"raw": class_raw, "status": m_status, "detail": m_detail, "rows": []},
                    )["rows"].append(r)

            group_students.append(sid)
            students.append(
                {
                    "row": r,
                    "student_id": sid,
                    "name": name,
                    "class_name": class_raw,
                    "major_id": mid,
                    "advisor": advisor,
                    "group_label": group_label,
                    "group_id": group_id,
                    "room": room,
                    "result": result_val,
                    "note": note_val,
                    "locked": None,
                }
            )

        groups_out.append(
            {
                "group_id": group_id,
                "group_label": group_label,
                "room": room,
                "teachers": teacher_names,
                "chair_name": explicit_chair,
                "chair_confirmed": chair_confirmed,
                "secretary": raw_staff_str if staff_kind == "secretary" else "",
                "assistant": raw_staff_str if staff_kind == "assistant" else "",
                "student_count": len(group_students),
                "header_row": h_row,
            }
        )

    groups_out.sort(key=lambda g: group_sort_key(g["group_id"]))

    # 识别整张表学号全空的遮蔽/教师版分发文件（如 F20.3）
    if len(students) == 0 and len(errors) > 0:
        warnings.append(
            {
                "code": "MASKED_DISTRIBUTION_SHEET",
                "sheet": ws_raw.title,
                "message": "该工作表疑似学号被清空或遮蔽的分发版表格，不能作为主名单导入。",
            }
        )

    can_apply = (
        len(errors) == 0
        and len(unresolved_amb) == 0
        and len(unmatched_majors) == 0
        and len(disabled_majors) == 0
        and len(students) > 0
    )

    return {
        "ok": True,
        "can_apply": can_apply,
        "kind": struct["detected_kind"],
        "headers": headers,
        "mapped_columns": col_map,
        "ambiguous_columns": unresolved_amb,
        "students": students,
        "groups": groups_out,
        "teachers": [],
        "reserve_teachers": [],
        "stats": {
            "valid_students": len(students),
            "group_count": len(groups_out),
            "blank_rows_skipped": blank_rows_skipped,
            "empty_slot_rows_skipped": empty_slot_rows_skipped,
            "error_count": len(errors),
            "warning_count": len(warnings),
            "recovered_leading_zeros_count": len(recovered_zeros),
            "unconfirmed_chair_count": len(unconfirmed_chairs),
        },
        "errors": errors,
        "warnings": warnings,
        "recovered_leading_zeros": recovered_zeros,
        "unmatched_majors": list(unmatched_majors.values()),
        "disabled_majors": list(disabled_majors.values()),
        "unconfirmed_chairs": unconfirmed_chairs,
    }


def _parse_panels_sheet(ws_raw: Any, ws_val: Any, struct: dict[str, Any]) -> dict[str, Any]:
    """解析教师总览表（panels），严格按列索引区分两个同名“答辩组成员”列，并分离预备教师。"""
    header_row = struct["header_rows"][0]
    headers = struct["headers"]
    norm_headers = [_normalize_header(h) for h in headers]

    group_col = next((i for i, h in enumerate(norm_headers) if h == "组别"), None)
    chair_col = next((i for i, h in enumerate(norm_headers) if h == "答辩组长"), None)
    member_cols = [i for i, h in enumerate(norm_headers) if h == "答辩组成员"]
    major_note_col = next((i for i, h in enumerate(norm_headers) if h.startswith("评阅专业")), None)
    room_col = next((i for i, h in enumerate(norm_headers) if h == "答辩教室"), None)
    sec_col = next((i for i, h in enumerate(norm_headers) if h in ("答辩秘书", "答辩助理")), None)

    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = _detect_hidden_or_masked(ws_raw, ws_raw.max_row or 0, len(headers))
    if group_col is None or chair_col is None or len(member_cols) < 2:
        errors.append(
            {
                "code": "INVALID_PANELS_HEADERS",
                "sheet": ws_raw.title,
                "row": header_row,
                "col": 1,
                "cell": _col_ref(header_row, 1),
                "message": "教师分组表表头不完整（必须包含：组别、答辩组长、两个答辩组成员列）。",
            }
        )

    groups_out: list[dict[str, Any]] = []
    formal_teachers: list[dict[str, Any]] = []
    reserve_teachers: list[dict[str, Any]] = []
    name_occurrences: Counter[str] = Counter()
    blank_rows_skipped = 0

    for r in range(header_row + 1, (ws_raw.max_row or header_row) + 1):
        row_texts: list[str] = []
        row_err = False
        for c_idx in range(len(headers)):
            txt, cerr, _ = _read_cell_text(ws_raw, ws_val, r, c_idx + 1)
            if cerr:
                errors.append(cerr)
                row_err = True
            row_texts.append(txt)
        if row_err:
            continue
        if not any(row_texts):
            blank_rows_skipped += 1
            continue

        joined = " ".join(v for v in row_texts if v)
        if _RESERVE_LABEL_RE.search(joined):
            # 解析独立的预备教师行/备注（绝不混入正式评委 3 列）
            after = re.split(r"[：:]", joined, maxsplit=1)
            candidate_text = after[1] if len(after) == 2 else " ".join(row_texts[1:])
            names = [
                n.strip()
                for n in re.split(r"[、,，;；/\s]+", candidate_text)
                if n.strip() and not _RESERVE_LABEL_RE.search(n)
            ]
            for nm in names:
                reserve_teachers.append({"name": nm, "status": "reserve", "row": r})
                name_occurrences[nm] += 1
            continue

        g_label = row_texts[group_col] if group_col is not None else ""
        chair = row_texts[chair_col] if chair_col is not None else ""
        m1 = row_texts[member_cols[0]] if len(member_cols) >= 1 else ""
        m2 = row_texts[member_cols[1]] if len(member_cols) >= 2 else ""
        major_note = row_texts[major_note_col] if major_note_col is not None else ""
        room = row_texts[room_col] if room_col is not None else ""
        sec = row_texts[sec_col] if sec_col is not None else ""

        if not g_label:
            warnings.append(
                {
                    "code": "PANELS_NOTE_ROW",
                    "sheet": ws_raw.title,
                    "row": r,
                    "message": f"第 {r} 行未标注组别（{joined[:36]}），已按说明行跳过。",
                }
            )
            continue

        gid = cn_to_group_id(g_label)
        members = [m for m in (m1, m2) if m]
        if not chair or len(members) != 2:
            errors.append(
                {
                    "code": "INCOMPLETE_PANEL_ROW",
                    "sheet": ws_raw.title,
                    "row": r,
                    "col": (chair_col or 0) + 1,
                    "cell": _col_ref(r, (chair_col or 0) + 1),
                    "message": f"{g_label}（第 {r} 行）评委不足 3 人（组长：{chair or '空'}，组员：{members}）。",
                }
            )
            continue

        groups_out.append(
            {
                "group_id": gid,
                "group_label": g_label,
                "chair_name": chair,
                "chair_confirmed": True,
                "member_names": members,
                "teachers": [chair, *members],
                "review_major_note": major_note,  # 仅作参考展示，绝不反推教师所属专业
                "room": room,
                "secretary": sec,
                "row": r,
            }
        )
        for role, nm in [("chair", chair), ("member", members[0]), ("member", members[1])]:
            formal_teachers.append(
                {
                    "name": nm,
                    "role": role,
                    "group_id": gid,
                    "group_label": g_label,
                    "room": room,
                    "status": "formal",
                    "row": r,
                }
            )
            name_occurrences[nm] += 1

    duplicate_names = sorted(nm for nm, cnt in name_occurrences.items() if cnt > 1)
    if duplicate_names:
        warnings.append(
            {
                "code": "DUPLICATE_TEACHER_NAME",
                "sheet": ws_raw.title,
                "names": duplicate_names,
                "message": f"检测到重复出现的教师姓名（{'、'.join(duplicate_names)}），导入关联时须按教师编号区分，不可仅凭姓名合并。",
            }
        )

    groups_out.sort(key=lambda g: group_sort_key(g["group_id"]))

    return {
        "ok": True,
        "can_apply": len(errors) == 0 and len(groups_out) > 0,
        "kind": "panels",
        "headers": headers,
        "mapped_columns": {
            "group_label": group_col,
            "chair": chair_col,
            "member_1": member_cols[0] if len(member_cols) >= 1 else None,
            "member_2": member_cols[1] if len(member_cols) >= 2 else None,
            "review_major_note": major_note_col,
            "room": room_col,
            "secretary": sec_col,
        },
        "ambiguous_columns": [],
        "students": [],
        "groups": groups_out,
        "teachers": formal_teachers,
        "reserve_teachers": reserve_teachers,
        "stats": {
            "group_count": len(groups_out),
            "formal_teachers": len(formal_teachers),
            "reserve_teachers": len(reserve_teachers),
            "blank_rows_skipped": blank_rows_skipped,
            "error_count": len(errors),
            "warning_count": len(warnings),
        },
        "errors": errors,
        "warnings": warnings,
        "recovered_leading_zeros": [],
        "unmatched_majors": [],
        "disabled_majors": [],
        "unconfirmed_chairs": [],
    }


def _parse_flat_teacher_sheet(ws_raw: Any, ws_val: Any, struct: dict[str, Any]) -> dict[str, Any]:
    header_row = struct["header_rows"][0]
    headers = struct["headers"]
    norm = [_normalize_header(h) for h in headers]
    idx_map = {h: i for i, h in enumerate(norm)}

    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = _detect_hidden_or_masked(ws_raw, ws_raw.max_row or 0, len(headers))
    formal: list[dict[str, Any]] = []
    reserve: list[dict[str, Any]] = []
    blank_rows_skipped = 0

    for r in range(header_row + 1, (ws_raw.max_row or header_row) + 1):
        vals: list[str] = []
        row_err = False
        for c_idx in range(len(headers)):
            txt, cerr, _ = _read_cell_text(ws_raw, ws_val, r, c_idx + 1)
            if cerr:
                errors.append(cerr)
                row_err = True
            vals.append(txt)
        if row_err:
            continue
        if not any(vals):
            blank_rows_skipped += 1
            continue
        name = vals[idx_map["姓名"]] if "姓名" in idx_map else ""
        grp = vals[idx_map["所在组别"]] if "所在组别" in idx_map else ""
        role = vals[idx_map["本人角色"]] if "本人角色" in idx_map else ""
        room = vals[idx_map["答辩教室"]] if "答辩教室" in idx_map else ""
        peers = vals[idx_map["同组教师"]] if "同组教师" in idx_map else ""
        review_major = vals[idx_map["评阅专业"]] if "评阅专业" in idx_map else ""
        count_str = vals[idx_map["本组学生人数"]] if "本组学生人数" in idx_map else ""
        if not name:
            errors.append(
                {
                    "code": "MISSING_TEACHER_NAME",
                    "sheet": ws_raw.title,
                    "row": r,
                    "col": idx_map.get("姓名", 0) + 1,
                    "cell": _col_ref(r, idx_map.get("姓名", 0) + 1),
                    "message": f"第 {r} 行缺少教师姓名。",
                }
            )
            continue
        rec = {
            "row": r,
            "name": name,
            "group_label": grp,
            "group_id": cn_to_group_id(grp) if grp and "暂未" not in grp else "",
            "role": role,
            "room": room,
            "peers": peers,
            "review_major": review_major,
            "student_count_text": count_str,
        }
        if role == "预备答辩教师" or "暂未编入" in grp:
            rec["status"] = "reserve"
            reserve.append(rec)
        else:
            rec["status"] = "formal"
            formal.append(rec)

    return {
        "ok": True,
        "can_apply": len(errors) == 0 and (len(formal) + len(reserve) > 0),
        "kind": "flat_teacher",
        "headers": headers,
        "mapped_columns": idx_map,
        "ambiguous_columns": [],
        "students": [],
        "groups": [],
        "teachers": formal,
        "reserve_teachers": reserve,
        "stats": {
            "formal_teachers": len(formal),
            "reserve_teachers": len(reserve),
            "blank_rows_skipped": blank_rows_skipped,
            "error_count": len(errors),
            "warning_count": len(warnings),
        },
        "errors": errors,
        "warnings": warnings,
        "recovered_leading_zeros": [],
        "unmatched_majors": [],
        "disabled_majors": [],
        "unconfirmed_chairs": [],
    }


def parse_pasted_table(
    raw_text: str,
    *,
    majors: list[MajorDef],
    column_overrides: dict[str, str] | None = None,
    major_overrides: dict[str, str] | None = None,
) -> dict[str, Any]:
    """解析从 Excel / WPS 直接复制粘贴的制表符表格（学生名单或教师总览）。"""
    lines = [ln for ln in raw_text.replace("\r\n", "\n").replace("\r", "\n").split("\n") if ln.strip()]
    if not lines:
        return {"ok": False, "error_code": "EMPTY_PASTE", "message": "粘贴内容为空。"}

    rows_grid = [[c.strip() for c in ln.split("\t")] for ln in lines]
    first = rows_grid[0]
    fin_hits = contains_forbidden_financial_header(first)
    if fin_hits:
        return {
            "ok": False,
            "error_code": "FINANCIAL_SHEET_BLOCKED",
            "message": f"检测到财务/敏感字段（{'、'.join(fin_hits)}），系统禁止导入。",
        }

    # 严格按多列表头组合判断是否带表头（至少命中 2 个已知表头列名，严禁凭单个单元格误判）
    norm_first = [_normalize_header(c) for c in first]
    known_paste_headers = {
        "序号",
        "学号",
        "学生学号",
        "学生姓名",
        "姓名",
        "班级",
        "专业",
        "专业班级",
        "指导老师",
        "指导教师",
        "确定导师姓名",
        "答辩组别",
        "组别",
        "答辩教室",
        "答辩组长",
        "答辩组成员",
        "答辩教师",
        "评阅专业",
        "答辩秘书",
    }
    has_header = sum(1 for h in norm_first if h in known_paste_headers) >= 2

    if has_header and "组别" in norm_first and "答辩组长" in norm_first:
        # 构造临时内存工作簿复用统一解析器
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "粘贴预览"
        for r_i, r_vals in enumerate(rows_grid, start=1):
            for c_i, val in enumerate(r_vals, start=1):
                c = ws.cell(row=r_i, column=c_i, value=val)
                c.data_type = "s"
        struct = _detect_sheet_structure(ws)
        return _parse_panels_sheet(ws, ws, struct)

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "粘贴预览"
    if not has_header:
        # 默认五列选题格式或六列标准格式
        default_hdr = (
            ["序号", "学生姓名", "学号", "专业班级", "确定导师姓名"]
            if len(first) == 5 and first[0].isdigit()
            else ["学号", "学生姓名", "专业班级", "指导老师", "答辩组别", "答辩教室"][: max(len(first), 4)]
        )
        rows_grid = [default_hdr] + rows_grid

    for r_i, r_vals in enumerate(rows_grid, start=1):
        for c_i, val in enumerate(r_vals, start=1):
            c = ws.cell(row=r_i, column=c_i, value=val)
            c.data_type = "s"
    struct = _detect_sheet_structure(ws)
    if struct["detected_kind"] == "unknown":
        return {
            "ok": False,
            "error_code": "UNKNOWN_PASTE_FORMAT",
            "message": "无法识别粘贴的表头，请包含“学号、学生姓名、专业班级、指导老师”等列名。",
        }
    return _parse_flat_or_selection_sheet(
        ws,
        ws,
        struct,
        majors=majors,
        expected_cohort=None,
        column_overrides=column_overrides or {},
        major_overrides=major_overrides or {},
    )


def compare_parsed_sources(
    source_a: dict[str, Any],
    source_b: dict[str, Any],
    *,
    label_a: str = "版本A（基准）",
    label_b: str = "版本B（对照）",
) -> dict[str, Any]:
    """对比两个已解析来源（学生增减、组别/教室变动、评委变更、导师/班级冲突、结果/备注空串与实值差异）。

    绝不按“后导入覆盖先导入”静默合并，而是产出完整差异列表供老师核对决策。
    """
    stu_a = {s["student_id"]: s for s in source_a.get("students", []) if s.get("student_id")}
    stu_b = {s["student_id"]: s for s in source_b.get("students", []) if s.get("student_id")}

    ids_a = set(stu_a)
    ids_b = set(stu_b)
    added = [stu_b[sid] for sid in sorted(ids_b - ids_a)]
    removed = [stu_a[sid] for sid in sorted(ids_a - ids_b)]

    group_changes: list[dict[str, Any]] = []
    advisor_changes: list[dict[str, Any]] = []
    class_changes: list[dict[str, Any]] = []
    result_note_changes: list[dict[str, Any]] = []

    for sid in sorted(ids_a & ids_b):
        a = stu_a[sid]
        b = stu_b[sid]
        ga = a.get("group_label") or a.get("group_id") or ""
        gb = b.get("group_label") or b.get("group_id") or ""
        if ga != gb or (a.get("room") or "") != (b.get("room") or ""):
            group_changes.append(
                {
                    "student_id": sid,
                    "name": b.get("name") or a.get("name") or "",
                    "from_group": ga,
                    "to_group": gb,
                    "from_room": a.get("room") or "",
                    "to_room": b.get("room") or "",
                }
            )
        if (a.get("advisor") or "") != (b.get("advisor") or ""):
            advisor_changes.append(
                {
                    "student_id": sid,
                    "name": b.get("name") or a.get("name") or "",
                    "from_advisor": a.get("advisor") or "",
                    "to_advisor": b.get("advisor") or "",
                }
            )
        if (a.get("class_name") or "") != (b.get("class_name") or ""):
            class_changes.append(
                {
                    "student_id": sid,
                    "name": b.get("name") or a.get("name") or "",
                    "from_class": a.get("class_name") or "",
                    "to_class": b.get("class_name") or "",
                }
            )
        for field_name, label in (("result", "结果/是否通过"), ("note", "备注")):
            va = str(a.get(field_name) or "")
            vb = str(b.get(field_name) or "")
            if va != vb:
                if va.strip() == "" and vb.strip() != "":
                    diff_kind = "empty_to_value"
                elif va.strip() != "" and vb.strip() == "":
                    diff_kind = "value_to_empty"
                elif va.strip() == vb.strip():
                    diff_kind = "whitespace_only"
                else:
                    diff_kind = "value_changed"
                result_note_changes.append(
                    {
                        "student_id": sid,
                        "name": b.get("name") or a.get("name") or "",
                        "field": field_name,
                        "field_label": label,
                        "diff_kind": diff_kind,
                        "value_a": va,
                        "value_b": vb,
                    }
                )

    grp_a = {g["group_id"]: g for g in source_a.get("groups", []) if g.get("group_id")}
    grp_b = {g["group_id"]: g for g in source_b.get("groups", []) if g.get("group_id")}
    teacher_changes: list[dict[str, Any]] = []
    for gid in sorted(set(grp_a) | set(grp_b), key=group_sort_key):
        ta = list(grp_a.get(gid, {}).get("teachers", []))
        tb = list(grp_b.get(gid, {}).get("teachers", []))
        if ta != tb:
            teacher_changes.append(
                {
                    "group_id": gid,
                    "group_label": grp_b.get(gid, {}).get("group_label")
                    or grp_a.get(gid, {}).get("group_label")
                    or group_id_to_cn(gid),
                    "teachers_a": ta,
                    "teachers_b": tb,
                    "removed_teachers": [t for t in ta if t not in tb],
                    "added_teachers": [t for t in tb if t not in ta],
                }
            )

    has_diff = bool(
        added or removed or group_changes or teacher_changes or advisor_changes or class_changes or result_note_changes
    )

    return {
        "ok": True,
        "label_a": label_a,
        "label_b": label_b,
        "has_diff": has_diff,
        "summary": {
            "count_a": len(stu_a),
            "count_b": len(stu_b),
            "added_students": len(added),
            "removed_students": len(removed),
            "moved_students": len(group_changes),
            "teacher_group_changes": len(teacher_changes),
            "advisor_changes": len(advisor_changes),
            "class_changes": len(class_changes),
            "result_note_changes": len(result_note_changes),
        },
        "added_students": added,
        "removed_students": removed,
        "group_changes": group_changes,
        "teacher_changes": teacher_changes,
        "advisor_changes": advisor_changes,
        "class_changes": class_changes,
        "result_note_changes": result_note_changes,
    }


def compare_excel_files(
    path_a: str | Path,
    path_b: str | Path,
    *,
    sheet_a: str | None = None,
    sheet_b: str | None = None,
    majors: list[MajorDef] | None = None,
) -> dict[str, Any]:
    """直接对比两份学院 Excel 文件（同一工作表或指定工作表）并输出完整差异清单。"""
    pa = parse_excel_sheet(path_a, sheet_name=sheet_a, majors=majors or [])
    if not pa.get("ok"):
        return {"ok": False, "error_code": pa.get("error_code"), "message": f"基准文件读取失败：{pa.get('message')}"}
    pb = parse_excel_sheet(path_b, sheet_name=sheet_b, majors=majors or [])
    if not pb.get("ok"):
        return {"ok": False, "error_code": pb.get("error_code"), "message": f"对照文件读取失败：{pb.get('message')}"}
    return compare_parsed_sources(
        pa,
        pb,
        label_a=f"{Path(path_a).name} / {pa['sheet']}",
        label_b=f"{Path(path_b).name} / {pb['sheet']}",
    )
