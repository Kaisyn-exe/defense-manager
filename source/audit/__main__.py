"""命令行入口：python -m audit input.json result.json [选项]

退出码：0 通过；1 结果有错误；2 文件/命令错误；3 结果为失败状态（不是有效排组）。
"""
from __future__ import annotations

import argparse
import hashlib
import sys

from . import checker
from .jsonio import StrictJSONError, dump_new, load_strict
from .model import ERROR, INFO, INPUT_ERROR, UNPROVEN, WARN


def _sha256(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def print_report(rep, out=None):
    out = out or sys.stdout
    print(f"审计结论：{checker.VERDICT_TEXT[rep.exit_code]}（退出码 {rep.exit_code}）", file=out)
    if rep.status is not None:
        print(f"结果状态：{rep.status}", file=out)
    for level in (INPUT_ERROR, ERROR, WARN, UNPROVEN, INFO):
        items = rep.by_level(level)
        if items:
            print(f"\n【{level}】{len(items)} 项", file=out)
            for x in items:
                print(f"  - [{x.code}] {x.message}", file=out)
    if rep.distribution:
        print("\n【各组人数】", file=out)
        for d in rep.distribution:
            print(f"  {d['group']}  教室 {d['room']}  {d['count']}/{d['capacity']} 人  评委 {'、'.join(d['teachers'])}",
                  file=out)
    if rep.proof:
        p = rep.proof
        ex = p.get("exhaustive")
        print("\n【证明方式】", file=out)
        print(f"  网络流：{p['flow_method']}，可行性 = {p['feasible']}", file=out)
        print(f"  穷举：{'已执行，' + str(ex) if ex else '搜索空间 ' + str(p['search_space']) + ' 超过上限，未执行（结论由网络流严格证明）'}",
              file=out)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m audit", description="答辩排组结果独立审计（不依赖 engine）")
    ap.add_argument("input")
    ap.add_argument("result")
    ap.add_argument("--xlsx", help="审计通过后导出验证用 xlsx（已存在则拒绝覆盖），并回读核对")
    ap.add_argument("--report", help="另存 JSON 格式审计报告（已存在则拒绝覆盖）")
    ap.add_argument("--require-optimal", action="store_true", help="目标未达最优时判为错误（默认仅警告）")
    ap.add_argument("--exhaustive-limit", type=int, default=500_000, help="穷举搜索空间上限，默认 500000")
    ap.add_argument("--time-limit", type=float, default=60.0, help="网络流证明时限（秒），默认 60")
    args = ap.parse_args(argv)

    try:
        h_in, h_res = _sha256(args.input), _sha256(args.result)
        inp, w1 = load_strict(args.input)
        res, w2 = load_strict(args.result)
    except (StrictJSONError, OSError) as exc:
        print(f"审计结论：{checker.VERDICT_TEXT[checker.EXIT_USAGE]}（退出码 2）\n  - {exc}")
        return checker.EXIT_USAGE

    rep = checker.audit(inp, res, require_optimal=args.require_optimal,
                        exhaustive_limit=args.exhaustive_limit, flow_time_limit=args.time_limit)
    for w in w1 + w2:
        rep.add(WARN, "FILE_BOM", w)

    if args.xlsx:
        if rep.exit_code != checker.EXIT_PASS:
            rep.add(INFO, "XLSX_SKIPPED", "审计未通过，不导出 xlsx")
        else:
            from .xlsx_export import export_xlsx, verify_xlsx
            try:
                n = export_xlsx(args.xlsx, rep.instance, res["assignments"])
                probs = verify_xlsx(args.xlsx, rep.instance, res["assignments"])
            except FileExistsError as exc:
                rep.add(ERROR, "XLSX_EXISTS", str(exc))
                rep.exit_code = checker.EXIT_USAGE
            else:
                if probs:
                    for p in probs:
                        rep.add(ERROR, "XLSX_MISMATCH", p)
                    rep.exit_code = checker.EXIT_RESULT_BAD
                else:
                    rep.add(INFO, "XLSX_OK", f"已导出 {args.xlsx}，回读核对 {n} 行数据及各组人数、组别、教室全部一致")

    if _sha256(args.input) != h_in or _sha256(args.result) != h_res:
        rep.add(ERROR, "SOURCE_CHANGED", "审计过程中输入或结果文件内容发生了变化")
        rep.exit_code = checker.EXIT_RESULT_BAD
    else:
        rep.add(INFO, "SOURCE_UNCHANGED", "已核对：输入文件和结果文件在审计前后 SHA-256 不变")

    print_report(rep)
    if args.report:
        try:
            dump_new(args.report, rep.as_dict())
        except FileExistsError:
            print(f"\n报告未保存：拒绝覆盖已存在的文件 {args.report}")
            return checker.EXIT_USAGE
    return rep.exit_code


if __name__ == "__main__":
    sys.exit(main())
