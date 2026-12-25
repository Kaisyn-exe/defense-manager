"""回读核对已有 xlsx：python -m audit.check_xlsx input.json result.json table.xlsx

先对 JSON 做完整审计（必须通过），再逐行核对 xlsx。退出码：0 一致；1 不一致；2 文件错误。
"""
from __future__ import annotations

import argparse
import sys

from . import checker
from .jsonio import StrictJSONError, load_strict
from .xlsx_export import verify_xlsx


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m audit.check_xlsx")
    ap.add_argument("input")
    ap.add_argument("result")
    ap.add_argument("xlsx")
    a = ap.parse_args(argv)
    try:
        inp, _ = load_strict(a.input)
        res, _ = load_strict(a.result)
    except StrictJSONError as exc:
        print(f"无法读取：{exc}")
        return 2
    rep = checker.audit(inp, res)
    if rep.exit_code != checker.EXIT_PASS:
        print("JSON 审计未通过，无法以其为基准核对 xlsx：")
        for x in rep.errors():
            print(f"  - {x.message}")
        return 1
    try:
        probs = verify_xlsx(a.xlsx, rep.instance, res["assignments"])
    except (OSError, KeyError, ValueError) as exc:
        print(f"无法读取 xlsx：{exc}")
        return 2
    if probs:
        print(f"xlsx 与 JSON 不一致，共 {len(probs)} 处：")
        for p in probs:
            print(f"  - {p}")
        return 1
    print(f"xlsx 与 JSON 完全一致：{len(rep.instance.students)} 行，表头、文本类型、组别、教室、人数均核对通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
