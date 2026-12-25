"""JSON 严格读取（拒绝重复键）与安全写出（拒绝覆盖已有文件）。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .models import SolveResult


class InputFormatError(Exception):
    """输入文件存在编码错误、JSON 语法错误或重复键。"""


class OutputExistsError(FileExistsError):
    """输出目标路径已存在，按规范拒绝覆盖。"""


class _DuplicateKeyError(Exception):
    def __init__(self, key: str) -> None:
        super().__init__(key)
        self.key = key


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise _DuplicateKeyError(key)
        obj[key] = value
    return obj


def _reject_non_standard_constant(token: str) -> Any:
    raise InputFormatError(f"输入 JSON 包含非标准数值常量：{token}")


def load_json_strict(path: str | Path) -> Any:
    """以 UTF-8 严格读取 JSON 文件，拒绝重复键与非法语法。"""
    file_path = Path(path)
    try:
        raw_text = file_path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise InputFormatError(f"输入文件不是有效的 UTF-8 编码：{exc}") from exc

    try:
        return json.loads(
            raw_text,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_non_standard_constant,
        )
    except _DuplicateKeyError as exc:
        raise InputFormatError(f"输入 JSON 存在重复键：{exc.key}") from exc
    except json.JSONDecodeError as exc:
        raise InputFormatError(
            f"输入 JSON 语法错误（第 {exc.lineno} 行第 {exc.colno} 列）：{exc.msg}"
        ) from exc


def write_result_exclusive(path: str | Path, result: SolveResult) -> None:
    """将结果以 UTF-8 JSON 写出到新文件，拒绝覆盖已存在文件。"""
    file_path = Path(path)
    if file_path.exists():
        raise OutputExistsError(f"输出文件已存在，拒绝覆盖：{file_path}")

    if file_path.parent and not file_path.parent.exists():
        file_path.parent.mkdir(parents=True, exist_ok=True)

    payload = json.dumps(result.to_dict(), ensure_ascii=False, indent=2) + "\n"
    try:
        with file_path.open("x", encoding="utf-8") as fh:
            fh.write(payload)
    except FileExistsError as exc:
        raise OutputExistsError(f"输出文件已存在，拒绝覆盖：{file_path}") from exc
