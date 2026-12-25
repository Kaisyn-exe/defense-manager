"""第七轮答辩结果/意见/成绩 Excel 与粘贴解析器（严格按单元格定位错误并隔离）。

硬性安全规则（严格对齐 docs/ROUND-07.md 与 docs/round-07/ACCEPTANCE.md）：
1. 签到表（含 F24 名称含“打分/评分”但实为签到栏的表）、纯分组表（student6/panels/teacher7/无结果列块表）、
   空模板、F22 财务敏感表一律明确拒绝，不得当作结果表或成绩表；
2. F20 类含实有成绩列的表仅按实有成绩列原文读取，绝不自行推算通过线；
3. 按字符串学号精确定位，保留前导零，重名不同号独立处理；
4. 以下错误必须精确定位到（工作表、行号、列号）并阻塞入库（绝不静默跳过或猜测）：
   - 公式无可靠缓存或公式错误（#REF!/#NAME?/#VALUE!/#DIV/0! 等）
   - 数值型超 15 位学号精度丢失
   - 缺学号（存在姓名或结论/意见/成绩但学号空）
   - 同源重复学号
   - 陌生学号（不在当前分组版本的学生名单中）
   - 同号异人（学号匹配但姓名与当前项目不一致）
5. 原始结论、原始意见、原始成绩原样保存；绝不自动把“修改后通过”统一为“通过”；
   空单元格保留 None，空字符串保留 ""（仅在差异比较时等价）。
"""

from __future__ import annotations

import hashlib
from pathlib import Path
import re
from typing import Any
import zipfile

import openpyxl

from ..excel_io.importer import inspect_excel_file
from ..excel_io.layouts import contains_forbidden_financial_header


def _is_numeric_precision_lost(val: Any) -> bool:
    if isinstance(val, bool):
        return False
    if isinstance(val, int):
        return abs(val) >= 10**15
    if isinstance(val, float):
        if not val.is_integer():
            return False
        return abs(int(val)) >= 10**15
    return False


def _recover_leading_zero_text(val: Any, number_format: str | None) -> tuple[str, bool]:
    if isinstance(val, str):
        return val, False
    if isinstance(val, float) and val.is_integer():
        int_v = int(val)
    elif isinstance(val, int) and not isinstance(val, bool):
        int_v = val
    else:
        return str(val), False
    fmt = str(number_format or "").strip()
    if fmt and re.fullmatch(r"0+", fmt) and int_v >= 0:
        s = str(int_v).zfill(len(fmt))
        return s, (len(s) > len(str(int_v)))
    return str(int_v), False
from .models import (
    RawStudentResultEntry,
    ResultSourceRecord,
    VALID_SOURCE_PURPOSES,
    utc_now_iso,
)

# 列识别关键词
ID_HEADERS = {"学号", "学生学号", "student_id", "id"}
NAME_HEADERS = {"学生姓名", "姓名", "student_name", "name"}
CONCLUSION_HEADERS = {
    "答辩结果",
    "开题结果",
    "开题答辩结果",
    "毕业答辩结果",
    "答辩结论",
    "结论",
    "评审结果",
    "最终结论",
    "结果",
    "是否通过",
}
OPINION_HEADERS = {
    "修改意见",
    "答辩意见",
    "评审意见",
    "开题意见",
    "专家意见",
    "原始意见",
    "备注",
    "说明",
    "意见及建议",
    "答辩组意见",
    "情况说明",
}
SCORE_HEADERS = {
    "答辩成绩",
    "总成绩",
    "最终成绩",
    "综合成绩",
    "成绩",
    "得分",
    "分数",
    "评阅成绩",
    "答辩得分",
}
SIGN_HEADERS = {"签到", "学生签到", "答辩签到", "签字", "签名", "签字确认", "本人签字", "签到栏"}

EXCEL_ERROR_TOKENS = frozenset(
    {"#REF!", "#NAME?", "#VALUE!", "#DIV/0!", "#N/A", "#NUM!", "#NULL!"}
)

TRAILING_NOTE_PREFIXES = ("注：", "注:", "说明：", "说明:", "备注：", "备注:", "合计", "总计", "制表")


def _norm_header(val: Any) -> str:
    if val is None:
        return ""
    return re.sub(r"[\s\u3000\n\r]+", "", str(val).strip())


def _is_sign_header(h: str) -> bool:
    return h in SIGN_HEADERS or ("签到" in h) or ("签字" in h) or ("签名" in h)


def _is_conclusion_header(h: str) -> bool:
    if not h or _is_sign_header(h):
        return False
    return h in CONCLUSION_HEADERS or (
        ("结果" in h or "结论" in h) and "查询" not in h
    )


def _is_opinion_header(h: str) -> bool:
    if not h or _is_sign_header(h):
        return False
    return h in OPINION_HEADERS or ("意见" in h) or (h == "备注") or ("备注" in h and "内部" not in h)


def _is_score_header(h: str) -> bool:
    if not h or _is_sign_header(h):
        return False
    # F24 特别防御：若列名写“评分/签到”或“打分签到”实际为签到栏，上面 _is_sign_header 已拦截
    return h in SCORE_HEADERS or ("成绩" in h) or ("得分" in h) or ("分数" in h)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _detect_header_row(rows_values: list[list[Any]]) -> tuple[int | None, dict[str, int]]:
    """在前 15 行内查找包含“学号”的表头行，并映射各关键列（0-based）。"""
    max_scan = min(len(rows_values), 15)
    for r_idx in range(max_scan):
        row = rows_values[r_idx]
        normed = [_norm_header(v) for v in row]
        id_col = None
        name_col = None
        conclusion_col = None
        opinion_col = None
        score_col = None
        sign_cols: list[int] = []
        all_headers: list[str] = [h for h in normed if h]

        for c_idx, h in enumerate(normed):
            if not h:
                continue
            if id_col is None and h in ID_HEADERS:
                id_col = c_idx
            elif name_col is None and h in NAME_HEADERS:
                name_col = c_idx
            elif _is_sign_header(h):
                sign_cols.append(c_idx)
            elif conclusion_col is None and _is_conclusion_header(h):
                conclusion_col = c_idx
            elif opinion_col is None and _is_opinion_header(h):
                opinion_col = c_idx
            elif score_col is None and _is_score_header(h):
                score_col = c_idx

        if id_col is not None:
            return r_idx, {
                "id_col": id_col,
                "name_col": name_col,
                "conclusion_col": conclusion_col,
                "opinion_col": opinion_col,
                "score_col": score_col,
                "sign_cols": sign_cols,
                "headers": all_headers,
            }
    return None, {}


def _is_repeated_header_or_title(
    row_vals: list[Any],
    *,
    id_col: int,
    name_col: int | None,
) -> bool:
    """识别分块表格中间重复出现的分组大标题行或重复表头行。"""
    id_v = _norm_header(row_vals[id_col] if id_col < len(row_vals) else None)
    if id_v in ID_HEADERS:
        return True
    non_empty = [str(v).strip() for v in row_vals if v is not None and str(v).strip()]
    if len(non_empty) == 1:
        txt = non_empty[0]
        if any(txt.startswith(p) for p in TRAILING_NOTE_PREFIXES):
            return True
        if ("答辩" in txt and ("届" in txt or "分组" in txt or "开题" in txt or "毕业" in txt)) and not re.fullmatch(r"\d{4,}", txt):
            return True
    # 纯序号空位行（如 A 列只有数字，学号/姓名/结果/意见/成绩全空）
    return False


def _validate_and_extract_cell(
    raw_cell: Any,
    val_cell: Any,
    *,
    sheet_name: str,
    row_num: int,
    col_num: int,
    field_label: str,
    is_id: bool = False,
) -> tuple[str | None, dict[str, Any] | None]:
    """严格检查单个 Excel 单元格：拦截无缓存公式、公式错误与超精度数字学号。"""
    raw_val = raw_cell.value if raw_cell is not None else None
    cached_val = val_cell.value if val_cell is not None else raw_val
    data_type = getattr(raw_cell, "data_type", None) if raw_cell is not None else None
    num_fmt = getattr(raw_cell, "number_format", None) if raw_cell is not None else None

    # 1. 公式检查：有公式但无可靠缓存值，或缓存值是 Excel 错误
    is_formula = (data_type == "f") or (isinstance(raw_val, str) and raw_val.startswith("="))
    if is_formula:
        if cached_val is None or (isinstance(cached_val, str) and cached_val.strip().upper() in EXCEL_ERROR_TOKENS):
            return None, {
                "code": "UNCACHED_FORMULA_ERROR",
                "sheet": sheet_name,
                "row": row_num,
                "col": col_num,
                "field": field_label,
                "message": f"{sheet_name} 第 {row_num} 行第 {col_num} 列（{field_label}）含公式且无可靠缓存结果，禁止静默导入。",
            }
        # 即使有缓存，如果是公式错误也拦截
        if getattr(val_cell, "data_type", None) == "e":
            return None, {
                "code": "FORMULA_VALUE_ERROR",
                "sheet": sheet_name,
                "row": row_num,
                "col": col_num,
                "field": field_label,
                "message": f"{sheet_name} 第 {row_num} 行第 {col_num} 列（{field_label}）公式计算出错（{cached_val}），禁止静默导入。",
            }
        effective = cached_val
    else:
        if data_type == "e" or (isinstance(raw_val, str) and raw_val.strip().upper() in EXCEL_ERROR_TOKENS):
            return None, {
                "code": "CELL_ERROR_VALUE",
                "sheet": sheet_name,
                "row": row_num,
                "col": col_num,
                "field": field_label,
                "message": f"{sheet_name} 第 {row_num} 行第 {col_num} 列（{field_label}）存在单元格错误值（{raw_val}）。",
            }
        effective = raw_val

    if effective is None:
        return None, None

    if is_id:
        if _is_numeric_precision_lost(effective):
            return None, {
                "code": "NUMERIC_ID_PRECISION_LOSS",
                "sheet": sheet_name,
                "row": row_num,
                "col": col_num,
                "field": field_label,
                "message": f"{sheet_name} 第 {row_num} 行第 {col_num} 列学号为超长数字，可能存在 Excel 精度丢失，请转为文本格式。",
            }
        recovered, _ = _recover_leading_zero_text(effective, num_fmt)
        return recovered.strip(), None

    if isinstance(effective, str):
        return effective.strip(), None
    if isinstance(effective, float) and effective.is_integer():
        return str(int(effective)), None
    return str(effective).strip(), None


def parse_result_excel_file(
    path: str | Path,
    *,
    sheet_name: str | None = None,
    expected_students: dict[str, str],  # student_id -> expected_name
    source_label: str = "",
    source_purpose: str = "organized_result",
    cohort: int | None = None,
    stage: str | None = None,
    round_num: int | None = None,
) -> dict[str, Any]:
    """解析结果/意见/成绩 Excel 文件，执行表型门禁与逐单元格错误隔离。"""
    p = Path(path)
    insp = inspect_excel_file(p)
    if not insp.get("ok"):
        return {
            "ok": False,
            "error_code": insp.get("error_code") or "INVALID_EXCEL",
            "message": insp.get("message") or "无法读取 Excel 文件",
        }

    # 检查元数据是否齐全
    missing_meta: list[str] = []
    if source_purpose not in VALID_SOURCE_PURPOSES:
        missing_meta.append("来源用途")
    if not isinstance(cohort, int) or isinstance(cohort, bool) or cohort < 2000:
        missing_meta.append("届别")
    if stage not in ("proposal", "defense"):
        missing_meta.append("答辩阶段")
    if not isinstance(round_num, int) or isinstance(round_num, bool) or round_num < 1:
        missing_meta.append("答辩次数")
    if missing_meta:
        return {
            "ok": False,
            "error_code": "MISSING_RESULT_SOURCE_META",
            "message": f"导入结果前必须明确指定以下来源元数据：{'、'.join(missing_meta)}。",
            "missing_meta": missing_meta,
        }

    content_sha = _sha256_bytes(p.read_bytes())

    try:
        wb_raw = openpyxl.load_workbook(str(p), data_only=False, keep_links=False)
        wb_val = openpyxl.load_workbook(str(p), data_only=True, keep_links=False)
    except (zipfile.BadZipFile, OSError, ValueError) as exc:
        return {
            "ok": False,
            "error_code": "EXCEL_OPEN_FAILED",
            "message": f"无法打开工作簿：{exc}",
        }

    try:
        sheets = list(wb_raw.sheetnames)
        if not sheets:
            return {"ok": False, "error_code": "EMPTY_WORKBOOK", "message": "工作簿不含任何工作表。"}
        target_sheet = sheet_name if sheet_name in sheets else sheets[0]
        ws_raw = wb_raw[target_sheet]
        ws_val = wb_val[target_sheet]

        max_r = ws_raw.max_row or 0
        max_c = ws_raw.max_column or 0
        if max_r == 0 or max_c == 0:
            return {
                "ok": False,
                "error_code": "EMPTY_RESULT_SHEET",
                "message": f"工作表“{target_sheet}”为空表，不能作为答辩结果来源导入。",
            }

        # 提取前 15 行值用于表头与表型识别
        preview_rows = [
            [ws_val.cell(row=r, column=c).value for c in range(1, max_c + 1)]
            for r in range(1, min(max_r, 15) + 1)
        ]

        # 1. 拦截 F22 财务敏感表
        flat_top_texts = [str(v) for row in preview_rows for v in row if v is not None]
        fin_hits = contains_forbidden_financial_header(flat_top_texts)
        if fin_hits:
            return {
                "ok": False,
                "error_code": "FINANCIAL_SHEET_BLOCKED",
                "message": f"工作表“{target_sheet}”包含财务敏感字段（{'、'.join(fin_hits[:5])}），严禁导入业务系统。",
            }

        header_idx, col_info = _detect_header_row(preview_rows)
        if header_idx is None:
            return {
                "ok": False,
                "error_code": "NOT_A_RESULT_SHEET",
                "message": f"工作表“{target_sheet}”未识别到“学号”列，不能作为结果或成绩来源（请确认不是教师总览、空白页或纯模板）。",
            }

        id_col = col_info["id_col"]
        name_col = col_info["name_col"]
        conclusion_col = col_info["conclusion_col"]
        opinion_col = col_info["opinion_col"]
        score_col = col_info["score_col"]
        sign_cols = col_info["sign_cols"]

        # 2. 拦截签到表（包括 F24 名称含“打分/评分”但实为签到栏）与纯分组表
        has_any_result_col = (
            conclusion_col is not None or opinion_col is not None or score_col is not None
        )
        if not has_any_result_col:
            fname_or_sheet = f"{p.name} / {target_sheet}"
            if sign_cols or ("签到" in fname_or_sheet) or ("打分" in fname_or_sheet) or ("评分" in fname_or_sheet):
                return {
                    "ok": False,
                    "error_code": "SIGN_SHEET_NOT_RESULT",
                    "message": f"工作表“{target_sheet}”仅包含签到栏、不含真实结论/意见/成绩列（含名称带“打分/评分”的签到表），禁止当作结果或成绩表导入。",
                }
            return {
                "ok": False,
                "error_code": "NOT_A_RESULT_SHEET",
                "message": f"工作表“{target_sheet}”为纯分组表或空模板，未检测到答辩结果、修改意见或成绩列，禁止当作结果来源导入。",
            }

        # 3. 逐行扫描并隔离所有单元格/身份/重复/缺号/陌生号错误
        errors: list[dict[str, Any]] = []
        entries: dict[str, RawStudentResultEntry] = {}
        seen_id_row: dict[str, int] = {}
        skipped_empty_rows = 0
        non_empty_data_rows = 0
        batch_id = f"B-{content_sha[:8]}"

        for r_num in range(header_idx + 2, max_r + 1):
            row_raw_vals = [ws_raw.cell(row=r_num, column=c).value for c in range(1, max_c + 1)]
            if all(v is None or str(v).strip() == "" for v in row_raw_vals):
                skipped_empty_rows += 1
                continue

            if _is_repeated_header_or_title(row_raw_vals, id_col=id_col, name_col=name_col):
                skipped_empty_rows += 1
                continue

            # 逐列提取并检查公式/错误
            sid_val, sid_err = _validate_and_extract_cell(
                ws_raw.cell(row=r_num, column=id_col + 1),
                ws_val.cell(row=r_num, column=id_col + 1),
                sheet_name=target_sheet,
                row_num=r_num,
                col_num=id_col + 1,
                field_label="学号",
                is_id=True,
            )
            if sid_err:
                errors.append(sid_err)

            name_val = None
            if name_col is not None:
                name_val, name_err = _validate_and_extract_cell(
                    ws_raw.cell(row=r_num, column=name_col + 1),
                    ws_val.cell(row=r_num, column=name_col + 1),
                    sheet_name=target_sheet,
                    row_num=r_num,
                    col_num=name_col + 1,
                    field_label="姓名",
                )
                if name_err:
                    errors.append(name_err)

            conc_val = None
            if conclusion_col is not None:
                conc_val, conc_err = _validate_and_extract_cell(
                    ws_raw.cell(row=r_num, column=conclusion_col + 1),
                    ws_val.cell(row=r_num, column=conclusion_col + 1),
                    sheet_name=target_sheet,
                    row_num=r_num,
                    col_num=conclusion_col + 1,
                    field_label="答辩结果",
                )
                if conc_err:
                    errors.append(conc_err)

            opin_val = None
            if opinion_col is not None:
                opin_val, opin_err = _validate_and_extract_cell(
                    ws_raw.cell(row=r_num, column=opinion_col + 1),
                    ws_val.cell(row=r_num, column=opinion_col + 1),
                    sheet_name=target_sheet,
                    row_num=r_num,
                    col_num=opinion_col + 1,
                    field_label="修改意见/备注",
                )
                if opin_err:
                    errors.append(opin_err)

            score_val = None
            if score_col is not None:
                score_val, score_err = _validate_and_extract_cell(
                    ws_raw.cell(row=r_num, column=score_col + 1),
                    ws_val.cell(row=r_num, column=score_col + 1),
                    sheet_name=target_sheet,
                    row_num=r_num,
                    col_num=score_col + 1,
                    field_label="成绩",
                )
                if score_err:
                    errors.append(score_err)

            # 检查是否纯序号占位空行（姓名、学号、结论、意见、成绩全空，只有序号）
            has_meaningful = any(
                x is not None and x != ""
                for x in (sid_val, name_val, conc_val, opin_val, score_val)
            )
            if not has_meaningful and not sid_err:
                skipped_empty_rows += 1
                continue

            non_empty_data_rows += 1

            # 缺学号检查
            if not sid_val:
                if not sid_err:
                    errors.append(
                        {
                            "code": "MISSING_STUDENT_ID",
                            "sheet": target_sheet,
                            "row": r_num,
                            "col": id_col + 1,
                            "field": "学号",
                            "message": f"{target_sheet} 第 {r_num} 行第 {id_col + 1} 列缺少学号（姓名：{name_val or '空'}），禁止静默入库。",
                        }
                    )
                continue

            # 同源重复学号检查
            if sid_val in seen_id_row:
                errors.append(
                    {
                        "code": "DUPLICATE_STUDENT_ID",
                        "sheet": target_sheet,
                        "row": r_num,
                        "col": id_col + 1,
                        "student_id": sid_val,
                        "first_row": seen_id_row[sid_val],
                        "message": f"{target_sheet} 第 {r_num} 行第 {id_col + 1} 列学号 {sid_val} 与第 {seen_id_row[sid_val]} 行重复，禁止静默覆盖。",
                    }
                )
                continue
            seen_id_row[sid_val] = r_num

            # 陌生学号检查
            if sid_val not in expected_students:
                errors.append(
                    {
                        "code": "UNKNOWN_STUDENT_ID",
                        "sheet": target_sheet,
                        "row": r_num,
                        "col": id_col + 1,
                        "student_id": sid_val,
                        "message": f"{target_sheet} 第 {r_num} 行第 {id_col + 1} 列学号 {sid_val} 不在当前分组版本的学生名单中，已隔离。",
                    }
                )
                continue

            # 同号异人检查
            exp_name = expected_students[sid_val]
            if name_val is not None and name_val != "" and exp_name and name_val != exp_name:
                errors.append(
                    {
                        "code": "IDENTITY_MISMATCH",
                        "sheet": target_sheet,
                        "row": r_num,
                        "col": (name_col + 1) if name_col is not None else (id_col + 1),
                        "student_id": sid_val,
                        "expected_name": exp_name,
                        "actual_name": name_val,
                        "message": f"{target_sheet} 第 {r_num} 行学号 {sid_val} 身份冲突：项目中为“{exp_name}”，文件中为“{name_val}”。",
                    }
                )
                continue

            entries[sid_val] = RawStudentResultEntry(
                student_id=sid_val,
                raw_conclusion=conc_val,
                raw_opinion=opin_val,
                raw_score=score_val,
                sheet_name=target_sheet,
                row_index=r_num,
                conclusion_col=(conclusion_col + 1) if conclusion_col is not None else None,
                opinion_col=(opinion_col + 1) if opinion_col is not None else None,
                score_col=(score_col + 1) if score_col is not None else None,
                batch_id=batch_id,
            )

        if non_empty_data_rows == 0 and not errors:
            return {
                "ok": False,
                "error_code": "EMPTY_RESULT_TEMPLATE",
                "message": f"工作表“{target_sheet}”没有检测到任何有效学生结果记录（空模板），不能作为结果来源导入。",
            }

        final_label = (source_label or "").strip() or f"{p.stem}（{target_sheet}）"
        return {
            "ok": True,
            "can_apply": len(errors) == 0 and len(entries) > 0,
            "filename": p.name,
            "sheet": target_sheet,
            "sheets": sheets,
            "content_sha256": content_sha,
            "source_label": final_label,
            "source_purpose": source_purpose,
            "cohort": int(cohort),
            "stage": str(stage),
            "round_num": int(round_num),
            "detected_columns": {
                "id_col": id_col + 1,
                "name_col": (name_col + 1) if name_col is not None else None,
                "conclusion_col": (conclusion_col + 1) if conclusion_col is not None else None,
                "opinion_col": (opinion_col + 1) if opinion_col is not None else None,
                "score_col": (score_col + 1) if score_col is not None else None,
            },
            "valid_count": len(entries),
            "missing_from_source_count": max(0, len(expected_students) - len(entries)),
            "skipped_empty_rows": skipped_empty_rows,
            "errors": errors,
            "entries": entries,
        }
    finally:
        wb_raw.close()
        wb_val.close()


def parse_result_pasted_text(
    raw_text: str,
    *,
    expected_students: dict[str, str],
    source_label: str = "",
    source_purpose: str = "organized_result",
    cohort: int | None = None,
    stage: str | None = None,
    round_num: int | None = None,
) -> dict[str, Any]:
    """解析从 Excel/WPS 复制粘贴的制表符分隔结果文本。"""
    missing_meta: list[str] = []
    if source_purpose not in VALID_SOURCE_PURPOSES:
        missing_meta.append("来源用途")
    if not isinstance(cohort, int) or isinstance(cohort, bool) or cohort < 2000:
        missing_meta.append("届别")
    if stage not in ("proposal", "defense"):
        missing_meta.append("答辩阶段")
    if not isinstance(round_num, int) or isinstance(round_num, bool) or round_num < 1:
        missing_meta.append("答辩次数")
    if missing_meta:
        return {
            "ok": False,
            "error_code": "MISSING_RESULT_SOURCE_META",
            "message": f"粘贴结果前必须明确指定以下来源元数据：{'、'.join(missing_meta)}。",
            "missing_meta": missing_meta,
        }

    text = (raw_text or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = [ln for ln in text.split("\n")]
    rows_values = [ln.split("\t") for ln in lines if ln.strip() != ""]
    if not rows_values:
        return {"ok": False, "error_code": "EMPTY_PASTE", "message": "粘贴内容为空。"}

    fin_hits = contains_forbidden_financial_header([cell for r in rows_values[:5] for cell in r])
    if fin_hits:
        return {
            "ok": False,
            "error_code": "FINANCIAL_SHEET_BLOCKED",
            "message": f"粘贴内容包含财务敏感字段（{'、'.join(fin_hits[:5])}），严禁导入。",
        }

    header_idx, col_info = _detect_header_row(rows_values)
    if header_idx is None:
        return {
            "ok": False,
            "error_code": "NOT_A_RESULT_SHEET",
            "message": "粘贴内容未识别到“学号”表头，请连同表头行一起复制。",
        }

    id_col = col_info["id_col"]
    name_col = col_info["name_col"]
    conclusion_col = col_info["conclusion_col"]
    opinion_col = col_info["opinion_col"]
    score_col = col_info["score_col"]
    sign_cols = col_info["sign_cols"]

    if conclusion_col is None and opinion_col is None and score_col is None:
        if sign_cols:
            return {
                "ok": False,
                "error_code": "SIGN_SHEET_NOT_RESULT",
                "message": "粘贴内容仅含签到列，不含结论、意见或成绩列，禁止作为结果导入。",
            }
        return {
            "ok": False,
            "error_code": "NOT_A_RESULT_SHEET",
            "message": "粘贴内容未检测到答辩结果、修改意见或成绩列，不能作为结果导入。",
        }

    content_sha = _sha256_text(text)
    batch_id = f"P-{content_sha[:8]}"
    errors: list[dict[str, Any]] = []
    entries: dict[str, RawStudentResultEntry] = {}
    seen_id_row: dict[str, int] = {}

    for idx in range(header_idx + 1, len(rows_values)):
        row = rows_values[idx]
        r_num = idx + 1
        sid_val = row[id_col].strip() if id_col < len(row) else ""
        name_val = row[name_col].strip() if name_col is not None and name_col < len(row) else None
        conc_val = row[conclusion_col].strip() if conclusion_col is not None and conclusion_col < len(row) else None
        opin_val = row[opinion_col].strip() if opinion_col is not None and opinion_col < len(row) else None
        score_val = row[score_col].strip() if score_col is not None and score_col < len(row) else None

        if _norm_header(sid_val) in ID_HEADERS:
            continue
        if not any(x for x in (sid_val, name_val, conc_val, opin_val, score_val)):
            continue
        if not sid_val:
            errors.append(
                {
                    "code": "MISSING_STUDENT_ID",
                    "sheet": "粘贴文本",
                    "row": r_num,
                    "col": id_col + 1,
                    "message": f"粘贴文本第 {r_num} 行缺少学号。",
                }
            )
            continue
        if sid_val in seen_id_row:
            errors.append(
                {
                    "code": "DUPLICATE_STUDENT_ID",
                    "sheet": "粘贴文本",
                    "row": r_num,
                    "col": id_col + 1,
                    "student_id": sid_val,
                    "message": f"粘贴文本第 {r_num} 行学号 {sid_val} 与第 {seen_id_row[sid_val]} 行重复。",
                }
            )
            continue
        seen_id_row[sid_val] = r_num
        if sid_val not in expected_students:
            errors.append(
                {
                    "code": "UNKNOWN_STUDENT_ID",
                    "sheet": "粘贴文本",
                    "row": r_num,
                    "col": id_col + 1,
                    "student_id": sid_val,
                    "message": f"粘贴文本第 {r_num} 行学号 {sid_val} 不在当前分组版本学生名单中。",
                }
            )
            continue
        exp_name = expected_students[sid_val]
        if name_val and exp_name and name_val != exp_name:
            errors.append(
                {
                    "code": "IDENTITY_MISMATCH",
                    "sheet": "粘贴文本",
                    "row": r_num,
                    "col": (name_col + 1) if name_col is not None else (id_col + 1),
                    "student_id": sid_val,
                    "message": f"粘贴文本第 {r_num} 行学号 {sid_val} 身份冲突：项目为“{exp_name}”，粘贴为“{name_val}”。",
                }
            )
            continue

        entries[sid_val] = RawStudentResultEntry(
            student_id=sid_val,
            raw_conclusion=conc_val,
            raw_opinion=opin_val,
            raw_score=score_val,
            sheet_name="粘贴文本",
            row_index=r_num,
            conclusion_col=(conclusion_col + 1) if conclusion_col is not None else None,
            opinion_col=(opinion_col + 1) if opinion_col is not None else None,
            score_col=(score_col + 1) if score_col is not None else None,
            batch_id=batch_id,
        )

    final_label = (source_label or "").strip() or "粘贴结果表"
    return {
        "ok": True,
        "can_apply": len(errors) == 0 and len(entries) > 0,
        "filename": "粘贴文本",
        "sheet": "粘贴文本",
        "sheets": ["粘贴文本"],
        "content_sha256": content_sha,
        "source_label": final_label,
        "source_purpose": source_purpose,
        "cohort": int(cohort),
        "stage": str(stage),
        "round_num": int(round_num),
        "detected_columns": {
            "id_col": id_col + 1,
            "name_col": (name_col + 1) if name_col is not None else None,
            "conclusion_col": (conclusion_col + 1) if conclusion_col is not None else None,
            "opinion_col": (opinion_col + 1) if opinion_col is not None else None,
            "score_col": (score_col + 1) if score_col is not None else None,
        },
        "valid_count": len(entries),
        "missing_from_source_count": max(0, len(expected_students) - len(entries)),
        "skipped_empty_rows": 0,
        "errors": errors,
        "entries": entries,
    }


def make_source_record_from_parsed(
    parsed: dict[str, Any],
    *,
    source_id: str,
    source_version: int = 1,
) -> ResultSourceRecord:
    return ResultSourceRecord(
        source_id=source_id,
        source_label=str(parsed["source_label"]),
        source_purpose=str(parsed["source_purpose"]),
        cohort=int(parsed["cohort"]),
        stage=str(parsed["stage"]),
        round_num=int(parsed["round_num"]),
        filename=str(parsed.get("filename") or ""),
        sheet_name=str(parsed.get("sheet") or ""),
        content_sha256=str(parsed.get("content_sha256") or ""),
        source_version=int(source_version),
        imported_at=utc_now_iso(),
        entries=dict(parsed["entries"]),
    )
