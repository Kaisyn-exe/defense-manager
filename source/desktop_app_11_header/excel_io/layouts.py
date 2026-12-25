"""学院 Excel 模板版式、中文组号双向映射与安全文本写入工具（ROUND-06）。

严格读取 docs/round-06/layouts.json，确保：
1. 表头、列宽、行高、字体、边框、边距与学院真实模板一致；
2. 内部组号（G01..G99）与中文组别（第一组..第九十九组）双向映射并按数字排序；
3. 动态文本强制以字符串类型（data_type='s', number_format='@'）写入，
   保留前导零且杜绝 =/+/-/@ 等文本被 Excel/WPS 误作公式执行。
"""

from __future__ import annotations

from functools import lru_cache
import json
from pathlib import Path
import re
from typing import Any

from openpyxl.styles import Alignment, Border, Font, Side

from ..runtime_env import get_layouts_json_path

REPO_ROOT = Path(__file__).resolve().parents[2]
LAYOUTS_JSON_PATH = get_layouts_json_path()

FORBIDDEN_FINANCIAL_KEYWORDS = (
    "银行卡",
    "工商银行",
    "农行",
    "建行",
    "开户行",
    "卡号",
    "工资",
    "津贴",
    "酬金",
    "劳务费",
    "补助",
    "答辩费",
    "报酬",
    "身份证",
)

FORMULA_PREFIX_CHARS = ("=", "+", "-", "@", "\t", "\r")

_CN_DIGITS = ["零", "一", "二", "三", "四", "五", "六", "七", "八", "九"]
_CN_DIGIT_MAP = {ch: idx for idx, ch in enumerate(_CN_DIGITS)}

STAGE_LABELS = {
    "proposal": "开题答辩",
    "defense": "毕业论文答辩",
}

ROUND_LABELS = {
    1: "第一次",
    2: "第二次",
    3: "第三次",
}


@lru_cache(maxsize=1)
def load_layouts() -> dict[str, Any]:
    path = get_layouts_json_path()
    if not path.is_file():
        raise FileNotFoundError(f"缺少学院模板版式规范文件：{path}")
    return json.loads(path.read_text(encoding="utf-8"))


def get_template_spec(key: str) -> dict[str, Any]:
    data = load_layouts()
    templates = data.get("templates", {})
    if key not in templates:
        raise KeyError(f"未定义的学院 Excel 模板键：{key}")
    return templates[key]


def get_style_tuple(style_idx: int) -> list[Any]:
    styles = load_layouts().get("styles", [])
    if 0 <= style_idx < len(styles):
        return styles[style_idx]
    return ["宋体", 11.0, False, "center", "center", False, "thin", "thin", "thin", "thin"]


def build_cell_style_objects(style_idx: int) -> tuple[Font, Alignment, Border]:
    """根据 layouts.json 的样式索引构造 openpyxl 的 Font / Alignment / Border。"""
    spec = get_style_tuple(style_idx)
    font_name, pt, bold, horiz, vert, wrap, left, top, right, bottom = spec
    font = Font(name=font_name or "宋体", size=float(pt or 11.0), bold=bool(bold))
    alignment = Alignment(
        horizontal=horiz,
        vertical=vert,
        wrap_text=bool(wrap),
    )
    border = Border(
        left=Side(style=left) if left else Side(style=None),
        top=Side(style=top) if top else Side(style=None),
        right=Side(style=right) if right else Side(style=None),
        bottom=Side(style=bottom) if bottom else Side(style=None),
    )
    return font, alignment, border


def apply_style_idx(cell: Any, style_idx: int) -> None:
    font, alignment, border = build_cell_style_objects(style_idx)
    cell.font = font
    cell.alignment = alignment
    cell.border = border


def int_to_cn_num(n: int) -> str:
    """将正整数（1..999）转换为规范中文数字（一、二、…、十、十一、…、二十、…）。"""
    if n <= 0:
        return str(n)
    if n < 10:
        return _CN_DIGITS[n]
    if n < 20:
        return "十" + ("" if n == 10 else _CN_DIGITS[n - 10])
    if n < 100:
        tens, ones = divmod(n, 10)
        return _CN_DIGITS[tens] + "十" + ("" if ones == 0 else _CN_DIGITS[ones])
    hundreds, rem = divmod(n, 100)
    if rem == 0:
        return _CN_DIGITS[hundreds] + "百"
    if rem < 10:
        return _CN_DIGITS[hundreds] + "百零" + _CN_DIGITS[rem]
    if rem < 20:
        return _CN_DIGITS[hundreds] + "百一" + int_to_cn_num(rem)
    return _CN_DIGITS[hundreds] + "百" + int_to_cn_num(rem)


def cn_num_to_int(text: str) -> int | None:
    """解析中文数字（一..九百九十九）或阿拉伯数字为正整数。"""
    s = str(text or "").strip()
    if not s:
        return None
    if s.isdigit():
        return int(s)
    total = 0
    current = 0
    seen = False
    for ch in s:
        if ch in _CN_DIGIT_MAP:
            current = _CN_DIGIT_MAP[ch]
            seen = True
        elif ch == "十":
            total += (current if current > 0 else 1) * 10
            current = 0
            seen = True
        elif ch == "百":
            total += (current if current > 0 else 1) * 100
            current = 0
            seen = True
        else:
            return None
    if not seen:
        return None
    total += current
    return total if total > 0 else None


def group_index_from_id(group_id_or_label: str) -> int | None:
    """从 G01 / 第一组 / 第12组 / 12组 提取数值组序（用于稳定排序，绝不按字符串排序）。"""
    s = str(group_id_or_label or "").strip()
    if not s:
        return None
    # 剥离续页后缀，如“第一组（续1）”
    base = re.sub(r"[（(]续\d*[）)]$", "", s).strip()
    m_gid = re.fullmatch(r"[Gg](\d+)", base)
    if m_gid:
        return int(m_gid.group(1))
    m_cn = re.fullmatch(r"第?([零一二三四五六七八九十百\d]+)组", base)
    if m_cn:
        return cn_num_to_int(m_cn.group(1))
    m_num = re.search(r"(\d+)", base)
    if m_num:
        return int(m_num.group(1))
    return None


def group_id_to_cn(group_id: str) -> str:
    """将内部组号（如 G01、G12）转换为规范中文组别（第一组、第十二组）。"""
    s = str(group_id or "").strip()
    if re.fullmatch(r"第[零一二三四五六七八九十百]+组", s):
        return s
    idx = group_index_from_id(s)
    if idx is not None and idx > 0:
        return f"第{int_to_cn_num(idx)}组"
    return s


def cn_to_group_id(label: str, *, width: int = 2) -> str:
    """将中文组别（第一组、第十二组）转换为标准内部组号（G01、G12）。"""
    idx = group_index_from_id(label)
    if idx is not None and idx > 0:
        return f"G{idx:0{width}d}"
    return str(label or "").strip()


def group_sort_key(group_id_or_label: str) -> tuple[int, int, str]:
    """稳定数值组序排序键：保证 第二组 < 第十组 < 第十二组。"""
    idx = group_index_from_id(group_id_or_label)
    if idx is not None:
        return (0, idx, str(group_id_or_label))
    return (1, 10**9, str(group_id_or_label))


def is_formula_like_text(value: str) -> bool:
    return bool(value) and value[0] in FORMULA_PREFIX_CHARS


def write_safe_text_cell(
    ws: Any,
    row: int,
    col: int,
    value: Any,
    *,
    style_idx: int | None = None,
    plain: bool = False,
) -> Any:
    """安全写入单元格文本。

    所有动态文本统一以字符串类型（data_type='s'）与文本格式（'@'）落盘：
    - 保留前导零学号（如 001234）；
    - 防止以 =/+/-/@ 开头的文本变成公式（openpyxl 默认对 '=' 会设 data_type='f'，
      显式重设 data_type='s' 并开启 quotePrefix 使其在 XML 中以纯文本保存且不破坏原文回读）。
    """
    cell = ws.cell(row=row, column=col)
    text = "" if value is None else str(value)
    cell.value = text
    cell.data_type = "s"
    cell.number_format = "@"
    if is_formula_like_text(text):
        # OOXML quotePrefix=True 确保 Excel/WPS 即便二次双击编辑也不将其误判为公式
        try:
            cell.quotePrefix = True
        except Exception:
            pass
    if not plain and style_idx is not None:
        apply_style_idx(cell, style_idx)
    return cell


def contains_forbidden_financial_header(headers: list[str]) -> list[str]:
    hits: list[str] = []
    for h in headers:
        hs = str(h or "").strip()
        if not hs:
            continue
        for kw in FORBIDDEN_FINANCIAL_KEYWORDS:
            if kw in hs:
                hits.append(hs)
                break
    return hits


def sanitize_filename_part(text: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", str(text or "").strip())
    return cleaned.strip("._ ") or "未命名"


def build_stage_round_title(
    cohort: int,
    stage: str,
    round_num: int,
    purpose_suffix: str,
) -> str:
    round_cn = ROUND_LABELS.get(int(round_num), f"第{round_num}次")
    if stage == "proposal":
        return f"经济与工商管理学院{cohort}届毕业论文{round_cn}开题答辩{purpose_suffix}"
    if stage == "defense":
        return f"经济与工商管理学院{cohort}届毕业论文{round_cn}答辩{purpose_suffix}"
    stage_cn = STAGE_LABELS.get(stage, "答辩")
    return f"经济与工商管理学院{cohort}届毕业论文{round_cn}{stage_cn}{purpose_suffix}"
