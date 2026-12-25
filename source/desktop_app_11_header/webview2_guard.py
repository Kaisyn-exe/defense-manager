"""第十轮（ROUND-10）Windows WebView2 离线运行组件探测与启动前保护。

规则（严格对齐 docs/ROUND-10.md 第三节与 ACCEPTANCE.md 项 03–05）：
1. 仅在 Windows 平台启用 WebView2 检查；macOS 使用原生 WKWebView；
2. 优先探测随包离线固定版本（Fixed Version）WebView2 运行时（<app_dir>/runtime/webview2/msedgewebview2.exe
   或环境变量 DEFENSE_MANAGER_WEBVIEW2_DIR），其次探测本机已安装的 Evergreen WebView2；
3. 自动将 WEBVIEW2_USER_DATA_FOLDER 指向当前用户可写目录，确保只读安装目录与免安装目录均可离线启动；
4. 严禁在缺少 WebView2 时静默退回到不兼容的 MSHTML/IE 引擎，也不得静默联网下载安装；
5. 缺少组件时返回清晰中文提示和离线处理指引，供原生弹窗与诊断退出码（20）使用。
"""

from __future__ import annotations

import os
from pathlib import Path
import platform
from typing import Any

from .runtime_env import get_bundle_root, get_webview2_user_data_dir

WEBVIEW2_CLIENT_GUID = "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
EXIT_CODE_WEBVIEW2_MISSING = 20


def _probe_fixed_version_dir() -> tuple[str | None, str | None]:
    """检查随包离线固定版本 WebView2 目录。"""
    candidates: list[Path] = []
    env_dir = os.environ.get("DEFENSE_MANAGER_WEBVIEW2_DIR", "").strip()
    if env_dir:
        candidates.append(Path(env_dir))
    bundle_root = get_bundle_root()
    candidates.extend(
        [
            bundle_root / "runtime" / "webview2",
            bundle_root.parent / "runtime" / "webview2",
            bundle_root / "webview2",
        ]
    )
    for c in candidates:
        exe = c / "msedgewebview2.exe"
        if exe.is_file():
            # 固定版本目录名或同级 version 文件可用于记录版本
            ver = c.name if any(ch.isdigit() for ch in c.name) else "fixed-bundled"
            ver_file = c / "VERSION.txt"
            if ver_file.is_file():
                try:
                    ver = ver_file.read_text(encoding="utf-8").strip() or ver
                except Exception:
                    pass
            return str(c.resolve()), ver
    return None, None


def _probe_evergreen_registry() -> tuple[bool, str | None]:
    """在 Windows 上通过只读注册表查询系统/用户级已安装的 Evergreen WebView2 版本。"""
    if platform.system() != "Windows":
        return False, None
    try:
        import winreg  # type: ignore[import-not-found]
    except Exception:
        return False, None

    reg_paths = [
        (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{WEBVIEW2_CLIENT_GUID}"),
        (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\Microsoft\EdgeUpdate\Clients\{WEBVIEW2_CLIENT_GUID}"),
        (winreg.HKEY_CURRENT_USER, rf"Software\Microsoft\EdgeUpdate\Clients\{WEBVIEW2_CLIENT_GUID}"),
    ]
    for hive, subkey in reg_paths:
        try:
            with winreg.OpenKey(hive, subkey) as key:
                ver, _ = winreg.QueryValueEx(key, "pv")
                ver_s = str(ver or "").strip()
                if ver_s and ver_s != "0.0.0.0":
                    return True, ver_s
        except OSError:
            continue
    return False, None


def inspect_webview_backend() -> dict[str, Any]:
    """返回当前平台 WebView 后端检测结果（不触发任何网络请求或系统修改）。"""
    sys_name = platform.system()
    if sys_name == "Darwin":
        return {
            "ok": True,
            "platform": "Darwin",
            "gui": "cocoa",
            "backend": "WKWebView",
            "mode": "system_native",
            "version": platform.mac_ver()[0] or "macOS",
            "executable_folder": None,
            "user_data_folder": None,
            "message": "macOS 原生 WKWebView 可用",
        }

    if sys_name != "Windows":
        return {
            "ok": True,
            "platform": sys_name,
            "gui": None,
            "backend": "default",
            "mode": "system",
            "version": platform.release(),
            "executable_folder": None,
            "user_data_folder": None,
            "message": f"{sys_name} 平台默认后端",
        }

    # Windows x64：优先随包离线 Fixed Version，其次已安装 Evergreen
    fixed_dir, fixed_ver = _probe_fixed_version_dir()
    user_data_dir = str(get_webview2_user_data_dir())
    if fixed_dir:
        return {
            "ok": True,
            "platform": "Windows",
            "gui": "edgechromium",
            "backend": "WebView2",
            "mode": "fixed_version_offline",
            "version": fixed_ver or "fixed",
            "executable_folder": fixed_dir,
            "user_data_folder": user_data_dir,
            "message": f"已加载随包离线 WebView2 运行组件（{fixed_ver}）",
        }

    has_eg, eg_ver = _probe_evergreen_registry()
    if has_eg:
        return {
            "ok": True,
            "platform": "Windows",
            "gui": "edgechromium",
            "backend": "WebView2",
            "mode": "evergreen_installed",
            "version": eg_ver,
            "executable_folder": None,
            "user_data_folder": user_data_dir,
            "message": f"已检测到系统 WebView2 运行组件（版本 {eg_ver}）",
        }

    return {
        "ok": False,
        "platform": "Windows",
        "gui": "edgechromium",
        "backend": "WebView2",
        "mode": "missing",
        "version": None,
        "executable_folder": None,
        "user_data_folder": user_data_dir,
        "error_code": "WEBVIEW2_RUNTIME_MISSING",
        "message": (
            "未检测到 Microsoft Edge WebView2 运行组件，程序无法以兼容模式启动。\n\n"
            "离线处理方式（无需连接外网）：\n"
            "1. 运行随交付介质提供的离线安装程序 MicrosoftEdgeWebView2RuntimeInstallerX64.exe 后重新打开本软件；\n"
            "2. 或将获准分发的 WebView2 固定版本（Fixed Version）解压至本程序目录下的 runtime\\webview2 文件夹后重启。"
        ),
    }


def prepare_webview_environment() -> dict[str, Any]:
    """在启动 pywebview 窗口前配置 WebView2 离线路径与用户可写缓存目录。"""
    info = inspect_webview_backend()
    if platform.system() == "Windows" and info.get("ok"):
        if info.get("executable_folder"):
            os.environ["WEBVIEW2_BROWSER_EXECUTABLE_FOLDER"] = str(info["executable_folder"])
        if info.get("user_data_folder"):
            os.environ["WEBVIEW2_USER_DATA_FOLDER"] = str(info["user_data_folder"])
    return info


def show_native_startup_error(title: str, message: str) -> bool:
    """在界面尚未创建前以系统原生提示或标准错误输出清晰中文错误，禁止白屏。

    返回值表示是否实际弹出了系统原生模态提示框：
    - 当设置 DEFENSE_MANAGER_NO_NATIVE_ALERT=1（无人值守自动验收模式）时，
      Windows 与 macOS 均严禁弹出阻塞弹窗，直接返回 False；
    - 日常双击启动（未设置该环境变量）出错时，仍弹出清晰中文原生提示框。
    """
    suppress_alert = os.environ.get("DEFENSE_MANAGER_NO_NATIVE_ALERT", "").strip() == "1"
    alert_shown = False

    if not suppress_alert:
        sys_name = platform.system()
        if sys_name == "Windows":
            try:
                import ctypes

                ctypes.windll.user32.MessageBoxW(0, str(message), str(title), 0x10)  # MB_ICONERROR
                alert_shown = True
            except Exception:
                pass
        elif sys_name == "Darwin":
            try:
                import subprocess

                safe_msg = str(message).replace("\\", "\\\\").replace('"', '\\"')
                safe_title = str(title).replace("\\", "\\\\").replace('"', '\\"')
                subprocess.run(
                    [
                        "osascript",
                        "-e",
                        f'display alert "{safe_title}" message "{safe_msg}" as critical',
                    ],
                    capture_output=True,
                    timeout=10,
                )
                alert_shown = True
            except Exception:
                pass

    err_stream = getattr(os.sys, "stderr", None)
    if err_stream is not None:
        try:
            print(f"[{title}] {message}", file=err_stream)
        except Exception:
            pass
    return alert_shown
