"""严格 JSON 读取：拒绝重复键、NaN/Infinity、非 UTF-8 编码。

纯标准库实现，不依赖 engine。
"""
from __future__ import annotations

import json
import os


class StrictJSONError(ValueError):
    """JSON 文件不符合共同格式的读取要求。"""


def _reject_duplicates(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise StrictJSONError(f"JSON 中存在重复键 \"{key}\"，已拒绝读取")
        obj[key] = value
    return obj


def _reject_constant(name):
    raise StrictJSONError(f"JSON 中出现非标准数值 {name}，已拒绝读取")


def loads_strict(text: str):
    try:
        return json.loads(
            text,
            object_pairs_hook=_reject_duplicates,
            parse_constant=_reject_constant,
        )
    except StrictJSONError:
        raise
    except json.JSONDecodeError as exc:
        raise StrictJSONError(
            f"JSON 语法错误：第 {exc.lineno} 行第 {exc.colno} 列，{exc.msg}"
        ) from None


def load_strict(path: str):
    """读取 JSON 文件，返回 (数据, 警告列表)。"""
    warnings = []
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except FileNotFoundError:
        raise StrictJSONError(f"文件不存在：{path}") from None
    except OSError as exc:
        raise StrictJSONError(f"无法读取文件 {path}：{exc}") from None
    if raw.startswith(b"\xef\xbb\xbf"):
        warnings.append(f"{os.path.basename(path)} 带有 UTF-8 BOM 头，已忽略 BOM 继续读取")
        raw = raw[3:]
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise StrictJSONError(
            f"{path} 不是 UTF-8 编码（第 {exc.start} 字节附近无法解码）"
        ) from None
    return loads_strict(text), warnings


def dump_new(path: str, data) -> None:
    """写 JSON 文件；文件已存在时拒绝覆盖。"""
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    with open(path, "x", encoding="utf-8") as fh:
        fh.write(text)
