"""第十轮（ROUND-10）统一运行环境、只读资源定位与用户可写目录管理。

设计原则：
1. 严格区分“只读程序目录”与“当前用户可写数据目录”，程序绝不向安装目录写入任何索引、日志或临时文件；
2. 同时兼容源码运行模式与打包运行模式（macOS .app 与 Windows PyInstaller onedir）；
3. 打包模式下所有资源（web、layouts.json、批准的虚构演示样本、build_info.json）均从包内读取，
   绝不依赖当前工作目录、仓库路径、用户名或开发者绝对路径；
4. 关键资源缺失时返回清晰中文错误，禁止白屏或静默回退到未修复模块。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import platform
import sys
import tempfile
from typing import Any

APP_NAME = "答辩助手"
APP_EN_NAME = "DefenseManager"
APP_BUNDLE_ID = "cn.edu.cque.econ.defense-manager"
APP_VERSION = "0.10.4"
DEFAULT_BUILD_ID = "0.10.4-internal.1"
PACKAGE_NAME = "desktop_app_11_header"

REQUIRED_WEB_FILES = ("index.html", "app.js", "styles.css", "tokens.css")
REQUIRED_TEMPLATE_KEYS = ("proposal_full", "defense_full", "student6", "teacher7")


def is_packaged() -> bool:
    """判断当前是否运行于离线打包产物（macOS .app 或 PyInstaller 冻结包）。"""
    return bool(
        getattr(sys, "frozen", False)
        or os.environ.get("DEFENSE_MANAGER_PACKAGED") == "1"
    )


def get_bundle_root() -> Path:
    """返回当前只读程序根目录（打包态为包内 app 根；源码态为仓库根）。"""
    env_root = os.environ.get("DEFENSE_MANAGER_BUNDLE_ROOT", "").strip()
    if env_root:
        return Path(env_root).resolve()
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass).resolve()
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def get_package_dir() -> Path:
    """返回 desktop_app_11_header 包所在目录。"""
    return Path(__file__).resolve().parent


def get_resource_root() -> Path:
    """返回打包态只读资源根目录（resources/）。"""
    env_res = os.environ.get("DEFENSE_MANAGER_RESOURCE_DIR", "").strip()
    if env_res:
        return Path(env_res).resolve()
    pkg_res = get_package_dir() / "resources"
    if pkg_res.is_dir():
        return pkg_res
    bundle_res = get_bundle_root() / "resources"
    if bundle_res.is_dir():
        return bundle_res
    return pkg_res


def get_build_info() -> dict[str, Any]:
    """读取构建元信息（支持两个内部测试构建号升级验证）。"""
    defaults: dict[str, Any] = {
        "app_name": APP_NAME,
        "app_en_name": APP_EN_NAME,
        "bundle_id": APP_BUNDLE_ID,
        "version": APP_VERSION,
        "build_id": DEFAULT_BUILD_ID,
        "packaged": is_packaged(),
        "platform": platform.system(),
        "arch": platform.machine(),
    }
    candidates = [
        get_resource_root() / "build_info.json",
        get_bundle_root() / "resources" / "build_info.json",
    ]
    for p in candidates:
        if p.is_file():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    defaults.update(data)
                    defaults["packaged"] = is_packaged()
                    return defaults
            except Exception:
                pass
    return defaults


def get_web_dir() -> Path:
    """定位只读 Web 前端资源目录。"""
    candidates = [
        get_package_dir() / "web",
        get_bundle_root() / PACKAGE_NAME / "web",
        get_bundle_root() / "web",
    ]
    for c in candidates:
        if c.is_dir():
            return c
    return candidates[0]


def get_index_html() -> Path:
    return get_web_dir() / "index.html"


def get_layouts_json_path() -> Path:
    """定位学院 Excel 模板版式规范 layouts.json（严禁写死模板总数）。

    打包态仅允许从只读应用包内读取；
    源码态优先读取 desktop_app_11_header/resources/layouts.json，其次读取仓库 docs/round-06/layouts.json
    （同时完全兼容 docs/round-10/check_staging.py 的 omit_layout 反例检测）。
    """
    pkg_layout = get_resource_root() / "layouts.json"
    if is_packaged():
        bundle_layout = get_bundle_root() / "resources" / "layouts.json"
        if pkg_layout.is_file():
            return pkg_layout
        return bundle_layout

    if pkg_layout.is_file():
        return pkg_layout
    return get_bundle_root() / "docs" / "round-06" / "layouts.json"


def get_demo_defense_path(filename: str) -> Path:
    """定位经明确批准的虚构演示 .defense 文件（打包态仅读包内 resources/demos/）。"""
    safe_name = Path(filename).name
    in_res = get_resource_root() / "demos" / safe_name
    if in_res.is_file():
        return in_res
    in_bundle = get_bundle_root() / "resources" / "demos" / safe_name
    if in_bundle.is_file():
        return in_bundle
    if is_packaged():
        return in_res

    repo = get_bundle_root()
    if safe_name == "demo-519.defense":
        return repo / "docs" / "ui-e" / "demo-519.defense"
    if safe_name == "manual-12-college.defense":
        return repo / "docs" / "round-05" / "manual-12-college.defense"
    return in_res


def get_user_data_dir() -> Path:
    """返回当前用户可写的应用数据目录（绝不写入只读安装目录）。"""
    override = os.environ.get("DEFENSE_MANAGER_DATA_DIR", "").strip()
    if override:
        p = Path(override).expanduser()
        p.mkdir(parents=True, exist_ok=True)
        return p

    sys_name = platform.system()
    if sys_name == "Darwin":
        p = Path.home() / "Library" / "Application Support" / APP_EN_NAME
    elif sys_name == "Windows":
        local_app = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app:
            p = Path(local_app) / APP_EN_NAME
        else:
            p = Path.home() / "AppData" / "Local" / APP_EN_NAME
    else:
        xdg = os.environ.get("XDG_DATA_HOME", "").strip()
        p = (Path(xdg) if xdg else Path.home() / ".local" / "share") / APP_EN_NAME
    p.mkdir(parents=True, exist_ok=True)
    return p


def get_registry_path() -> Path:
    """返回本机历届项目索引文件路径（位于用户可写目录）。"""
    return get_user_data_dir() / "projects_registry.json"


def get_logs_dir() -> Path:
    """返回当前用户可写的脱敏日志目录。"""
    override = os.environ.get("DEFENSE_MANAGER_DATA_DIR", "").strip()
    if override:
        p = Path(override).expanduser() / "logs"
    elif platform.system() == "Darwin":
        p = Path.home() / "Library" / "Logs" / APP_EN_NAME
    else:
        p = get_user_data_dir() / "logs"
    p.mkdir(parents=True, exist_ok=True)
    return p


def get_webview2_user_data_dir() -> Path:
    """返回 Windows WebView2 用户缓存目录（位于用户可写目录，避免写入只读程序目录）。"""
    p = get_user_data_dir() / "webview2_cache"
    p.mkdir(parents=True, exist_ok=True)
    return p


def get_user_temp_root() -> Path:
    """返回本应用专用的用户级临时目录根（支持中文用户名与空格路径）。"""
    base = Path(tempfile.gettempdir()) / f"{APP_EN_NAME}_tmp"
    base.mkdir(parents=True, exist_ok=True)
    return base


def verify_required_resources() -> dict[str, Any]:
    """启动前校验全部关键只读资源，缺失时给出清晰中文原因，严禁白屏。"""
    missing: list[str] = []
    errors: list[str] = []

    web_dir = get_web_dir()
    index_html = web_dir / "index.html"
    if not web_dir.is_dir():
        missing.append(f"缺少界面资源目录（web/）")
        errors.append("程序安装包不完整：缺少界面资源目录（web/），请重新安装或核对目录完整度。")
    else:
        for fname in REQUIRED_WEB_FILES:
            fp = web_dir / fname
            if not fp.is_file() or fp.stat().st_size <= 0:
                missing.append(f"web/{fname}")
                errors.append(f"缺少或损坏关键界面文件：web/{fname}")
        if index_html.is_file():
            try:
                html_txt = index_html.read_text(encoding="utf-8")
                for asset in ("app.js", "styles.css", "tokens.css"):
                    if asset not in html_txt:
                        errors.append(f"界面入口 index.html 未引用必要资源：{asset}")
            except Exception as exc:
                errors.append(f"无法读取界面入口文件 index.html：{type(exc).__name__}")

    layouts_path = get_layouts_json_path()
    template_count = 0
    if not layouts_path.is_file():
        missing.append("layouts.json")
        errors.append("缺少学院 Excel 模板版式配置文件（layouts.json），无法生成与校验学院表格。")
    else:
        try:
            data = json.loads(layouts_path.read_text(encoding="utf-8"))
            templates = data.get("templates") if isinstance(data, dict) else None
            if not isinstance(templates, dict) or not templates:
                errors.append("学院模板配置文件 layouts.json 格式异常（缺少 templates 定义）。")
            else:
                template_count = len(templates)
                missing_keys = [k for k in REQUIRED_TEMPLATE_KEYS if k not in templates]
                if missing_keys:
                    errors.append(f"学院模板配置文件缺少核心模板定义：{', '.join(missing_keys)}")
        except Exception as exc:
            errors.append(f"学院模板配置文件 layouts.json 解析失败：{type(exc).__name__}")

    return {
        "ok": len(errors) == 0,
        "missing": missing,
        "errors": errors,
        "template_count": template_count,
        "web_dir": str(web_dir),
        "layouts_path": str(layouts_path),
    }
