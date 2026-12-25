"""第十轮（ROUND-10）脱敏诊断日志与无隐私自检报告生成器。

硬性隐私边界（docs/ROUND-10.md 第二节 4 & ACCEPTANCE.md 项 24）：
- 日志与诊断报告严禁包含：学生姓名、学号、教师姓名、评语、成绩、完整私人目录路径、开发者用户名或文件正文；
- 仅记录版本号、构建号、操作系统与架构、后端信息、模块核验结果、资源核验摘要与错误码。
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
import re
import sys
from typing import Any

from .runtime_env import (
    get_build_info,
    get_bundle_root,
    get_logs_dir,
    is_packaged,
    verify_required_resources,
)
from .webview2_guard import inspect_webview_backend

_HOME_PATTERNS: list[str] | None = None


def sanitize_text_for_log(text: str) -> str:
    """剥离本机用户家目录与绝对开发路径，防止私人目录或用户名泄露进日志/报告。"""
    s = str(text or "")
    home_str = str(Path.home())
    if home_str:
        s = s.replace(home_str, "<USER_HOME>")
    user = os.environ.get("USER") or os.environ.get("USERNAME") or ""
    if user and len(user) >= 2:
        s = re.sub(rf"(/Users/|/home/|C:\\Users\\){re.escape(user)}", r"\1<USER>", s, flags=re.IGNORECASE)
    # 清理常见个人路径前缀
    s = re.sub(r"/Users/[^/\s]+/", "/Users/<USER>/", s)
    s = re.sub(r"[A-Za-z]:\\Users\\[^\\\s]+\\", r"C:\\Users\\<USER>\\", s)
    return s


def sanitize_obj_for_log(obj: Any) -> Any:
    if isinstance(obj, str):
        return sanitize_text_for_log(obj)
    if isinstance(obj, Path):
        return sanitize_text_for_log(str(obj))
    if isinstance(obj, dict):
        return {str(k): sanitize_obj_for_log(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [sanitize_obj_for_log(v) for v in obj]
    return obj


def write_sanitized_log_event(event: str, *, level: str = "INFO", error_code: str = "", details: dict[str, Any] | None = None) -> Path | None:
    """向用户可写日志目录追加单行脱敏 JSONL 事件（绝不写安装目录）。"""
    try:
        logs_dir = get_logs_dir()
        log_file = logs_dir / "app_diagnostics.jsonl"
        record = {
            "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "level": str(level),
            "event": str(event),
            "error_code": str(error_code or ""),
            "build_id": str(get_build_info().get("build_id") or ""),
            "details": sanitize_obj_for_log(details or {}),
        }
        with log_file.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        return log_file
    except Exception:
        return None


def collect_sanitized_diagnostics() -> dict[str, Any]:
    """采集不含任何个人信息的运行诊断报告。"""
    from .baseline import verify_round10_runtime_paths

    build = get_build_info()
    res_check = verify_required_resources()
    wv = inspect_webview_backend()
    try:
        mod_info = verify_round10_runtime_paths()
        mod_ok = True
        mod_err = ""
    except Exception as exc:
        mod_info = {}
        mod_ok = False
        mod_err = sanitize_text_for_log(f"{type(exc).__name__}: {exc}")

    # 相对化模块路径，仅保留相对包内结构或标签，不泄露开发者绝对路径
    bundle_root = str(get_bundle_root())
    rel_mods: dict[str, str] = {}
    for k, v in mod_info.items():
        vs = str(v)
        if vs.startswith(bundle_root):
            rel_mods[k] = "<BUNDLE>" + vs[len(bundle_root):]
        else:
            rel_mods[k] = sanitize_text_for_log(vs)

    report = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "app": {
            "name": build.get("app_name"),
            "version": build.get("version"),
            "build_id": build.get("build_id"),
            "packaged": is_packaged(),
        },
        "system": {
            "os": platform.system(),
            "release": platform.release(),
            "platform": platform.platform(),
            "machine": platform.machine(),
            "python": sys.version.split()[0],
        },
        "webview": sanitize_obj_for_log(wv),
        "resources": {
            "ok": res_check["ok"],
            "template_count": res_check["template_count"],
            "missing": res_check["missing"],
            "errors": sanitize_obj_for_log(res_check["errors"]),
        },
        "modules": {
            "ok": mod_ok,
            "error": mod_err,
            "loaded": rel_mods,
        },
    }
    return sanitize_obj_for_log(report)
