"""ROUND-10 补修版（答辩助手）双平台离线桌面应用统一入口。

支持命令行参数：
  --self-check               运行安装后离线核心业务自检（退出码 0 表示全部通过）
  --self-check-gui           在 --self-check 基础上额外拉起真实原生桌面窗口验证挂载与本机回环
  --verify-handover DIR      真实校验并恢复指定交接包至隔离目录、关闭重开核对并确认原包未变
  --diagnostics              输出不含个人信息的脱敏诊断报告 JSON
  --version                  输出应用版本号与内部构建号
  --report-out FILE          将结构化脱敏 UTF-8 JSON 报告原子写入指定文件（供 Windows console=False 自动验收）
  --data-dir PATH            覆盖用户可写数据目录（供隔离验收、升级与卸载重装测试使用）
  --open PATH                启动后直接打开指定 .defense 文件
  --demo / --demo-58 / --demo-manual12 / --demo-legacy
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from typing import Any

from .runtime_env import APP_NAME, get_build_info


def _safe_write_stdout(text: str) -> None:
    """兼容 Windows PyInstaller console=False（sys.stdout 可能为 None）的安全输出。"""
    out = getattr(sys, "stdout", None)
    if out is None:
        return
    try:
        out.write(text + "\n")
        out.flush()
    except Exception:
        pass


def _emit_report(payload: dict[str, Any], report_out: str | None) -> None:
    from .diagnostics import sanitize_obj_for_log

    clean = sanitize_obj_for_log(payload)
    if report_out:
        out_p = Path(report_out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        tmp_p = out_p.parent / f".{out_p.name}.{os.getpid()}.tmp"
        tmp_p.write_text(json.dumps(clean, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp_p, out_p)
    _safe_write_stdout(json.dumps(clean, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    # 兼容 macOS Finder 无 LANG 启动与 Windows GBK/无控制台进程
    for stream in (getattr(sys, "stdout", None), getattr(sys, "stderr", None)):
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass

    parser = argparse.ArgumentParser(description="答辩助手（ROUND-10 补修内部测试版）")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--self-check", action="store_true", help="运行安装后离线独立自检")
    mode.add_argument("--self-check-gui", action="store_true", help="运行离线自检并拉起真实窗口验证挂载")
    mode.add_argument("--verify-ui-e2e", action="store_true", help="通过真实原生窗口从零新建项目点击填表走通全流程并重开校验")
    mode.add_argument("--verify-ui-retest", action="store_true", help="通过真实原生窗口复验同批重复教师拦截、提示清理与12人调组导出全流程")
    mode.add_argument("--verify-ui-header", action="store_true", help="通过真实原生窗口复验无表头首行预备教师/正式参评/工号001等边界场景")
    mode.add_argument("--verify-handover", metavar="DIR", help="真实校验并恢复交接包至隔离目录并核对内容")
    mode.add_argument("--diagnostics", action="store_true", help="输出脱敏运行诊断报告 JSON")
    mode.add_argument("--version", action="store_true", help="显示版本与内部构建号")
    mode.add_argument("--demo-manual12", action="store_true", help="打开 manual-12-college 独立副本")
    mode.add_argument("--demo", action="store_true", help="打开 519人15组 学院规则模拟副本")
    mode.add_argument("--demo-58", action="store_true", help="打开 58人3组 混合专业模拟副本")
    mode.add_argument("--demo-legacy", action="store_true", help="打开旧版 demo-519.defense 只读兼容副本")
    mode.add_argument("--open", metavar="PATH", help="打开指定 .defense 项目文件")
    parser.add_argument("--report-out", metavar="FILE", help="输出脱敏 UTF-8 JSON 报告文件路径")
    parser.add_argument("--screenshot-dir", metavar="DIR", help="配合 --verify-ui-e2e 保存实机界面截图目录")
    parser.add_argument("--data-dir", metavar="DIR", help="指定隔离的用户数据目录")
    parser.add_argument("--width", type=int, default=1320, help="窗口逻辑宽度（默认 1320）")
    parser.add_argument("--height", type=int, default=836, help="窗口逻辑高度（默认 836）")

    raw_argv = list(sys.argv[1:] if argv is None else argv)
    filtered_argv = [a for a in raw_argv if not a.startswith("-psn_")]
    args = parser.parse_args(filtered_argv)

    if args.data_dir:
        os.environ["DEFENSE_MANAGER_DATA_DIR"] = args.data_dir

    if args.version:
        payload = {"ok": True, "mode": "version", **get_build_info()}
        _emit_report(payload, args.report_out)
        return 0

    if args.diagnostics:
        from .diagnostics import collect_sanitized_diagnostics

        diag = collect_sanitized_diagnostics()
        payload = {"ok": bool(diag["resources"]["ok"] and diag["modules"]["ok"]), "mode": "diagnostics", **diag}
        _emit_report(payload, args.report_out)
        return 0

    if args.self_check or args.self_check_gui:
        from .self_check import run_post_install_self_check

        code, report = run_post_install_self_check(with_gui=bool(args.self_check_gui))
        report["mode"] = "self_check_gui" if args.self_check_gui else "self_check"
        _emit_report(report, args.report_out)
        return code

    if args.verify_ui_e2e:
        from .self_check import run_packaged_ui_e2e_verification

        code, report = run_packaged_ui_e2e_verification(
            screenshot_dir=args.screenshot_dir,
            width=args.width,
            height=args.height,
        )
        _emit_report(report, args.report_out)
        return code

    if args.verify_ui_retest:
        from .self_check import run_packaged_ui_retest_verification

        code, report = run_packaged_ui_retest_verification(
            screenshot_dir=args.screenshot_dir,
            width=args.width,
            height=args.height,
        )
        _emit_report(report, args.report_out)
        return code

    if args.verify_ui_header:
        from .self_check import run_packaged_ui_header_verification

        code, report = run_packaged_ui_header_verification(
            screenshot_dir=args.screenshot_dir,
            width=args.width,
            height=args.height,
        )
        _emit_report(report, args.report_out)
        return code

    if args.verify_handover:
        from .self_check import verify_handover_bundle_end_to_end

        code, report = verify_handover_bundle_end_to_end(args.verify_handover)
        _emit_report(report, args.report_out)
        return code

    try:
        from .app import launch_desktop_app
    except Exception as exc:
        from .webview2_guard import show_native_startup_error

        msg = f"程序运行模块缺失或已损坏，无法启动（严禁回退至未修复模块）：\n{type(exc).__name__}: {exc}"
        shown = show_native_startup_error(f"{APP_NAME} - 启动失败", msg)
        if args.report_out:
            _emit_report(
                {
                    "ok": False,
                    "mode": "startup_error",
                    "exit_code": 11,
                    "error_code": "MODULE_IMPORT_FAILED",
                    "message": msg,
                    "native_alert_shown": shown,
                    **get_build_info(),
                },
                args.report_out,
            )
        return 11

    demo_mode = None
    if args.demo_manual12:
        demo_mode = "manual12"
    elif args.demo:
        demo_mode = "519"
    elif args.demo_58:
        demo_mode = "58"
    elif args.demo_legacy:
        demo_mode = "legacy"

    return launch_desktop_app(
        demo=demo_mode,
        open_path=args.open,
        width=args.width,
        height=args.height,
        report_out=args.report_out,
    )


if __name__ == "__main__":
    raise SystemExit(main())
