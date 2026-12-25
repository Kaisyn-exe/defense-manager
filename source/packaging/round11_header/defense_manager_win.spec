# -*- mode: python ; coding: utf-8 -*-
"""第十轮补修（ROUND-10-REVIEW-FIX）答辩助手 Windows x64 PyInstaller 目录包（onedir）配置。

核心约束：
1. 正式名称「答辩助手」，嵌入正式图标 assets/defense-assistant/AppIcon.ico；
2. pathex 置顶 desktop_app/patched_baseline，确保仅打入修复版 desktop_core 与 project_store；
3. 仅打入 web、layouts.json、批准的虚构演示、操作说明、许可与 build_info.json；
4. console=False（无黑框终端；自动验收通过 --report-out 独立 UTF-8 JSON 文件通信，不依赖 stdout）。
"""

import os
from pathlib import Path

SPEC_DIR = Path(SPECPATH).resolve()
REPO_ROOT = SPEC_DIR.parents[1]
PATCHED_DIR = REPO_ROOT / "desktop_app" / "patched_baseline"
ICON_ICO = REPO_ROOT / "assets" / "defense-assistant" / "AppIcon.ico"
BUILD_INFO_PATH = Path(os.environ.get("DEFENSE_BUILD_INFO_JSON", str(SPEC_DIR / "_staging_build_info.json")))

datas = [
    (str(REPO_ROOT / "desktop_app_11_header" / "web"), "desktop_app_11_header/web"),
    (str(REPO_ROOT / "docs" / "round-06" / "layouts.json"), "resources"),
    (str(REPO_ROOT / "docs" / "round-05" / "manual-12-college.defense"), "resources/demos"),
    (str(REPO_ROOT / "docs" / "ui-e" / "demo-519.defense"), "resources/demos"),
    (str(REPO_ROOT / "desktop_app_11_header" / "教师一页式操作说明.md"), "resources"),
    (str(SPEC_DIR / "THIRD_PARTY_LICENSES.md"), "resources"),
]
if BUILD_INFO_PATH.is_file():
    datas.append((str(BUILD_INFO_PATH), "resources"))

hiddenimports = [
    "desktop_core",
    "desktop_core.service",
    "project_store",
    "project_store.db",
    "project_store.schema",
    "engine",
    "audit",
    "project_history",
    "openpyxl",
    "bottle",
    "webview",
    "webview.platforms.edgechromium",
    "webview.platforms.winforms",
    "clr",
    "pythonnet",
]

excludes = [
    "tkinter",
    "_tkinter",
    "unittest",
    "pytest",
    "pip",
    "setuptools",
    "wheel",
    "objc",
    "AppKit",
    "Foundation",
    "WebKit",
    "Quartz",
    "pyobjc",
]

a = Analysis(
    [str(SPEC_DIR / "boot_windows.py")],
    pathex=[str(PATCHED_DIR), str(REPO_ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)

# 过滤任何意外卷入的 tests 或未修复旧副本文件
a.pure = [
    entry for entry in a.pure
    if ".tests." not in entry[0]
    and not entry[0].endswith(".tests")
    and not entry[0].startswith((
        "desktop_app.",
        "desktop_app_4b",
        "desktop_app_5",
        "desktop_app_6",
        "desktop_app_7",
        "desktop_app_8",
        "desktop_app_9",
        "desktop_app_10.",
    ))
    and entry[0] != "desktop_app_10"
]

pyz = PYZ(a.pure, a.zipped_data)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="答辩助手",
    icon=str(ICON_ICO),
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    name="答辩助手",
)
