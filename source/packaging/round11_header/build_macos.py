"""第十轮（ROUND-10）macOS Apple Silicon (arm64) 离线独立 .app 构建与校验脚本。

核心特性：
1. 100% 离线、零外网下载，不修改 desktop_app/.venv，不安装任何系统组件；
2. 用 /usr/bin/clang 编译原生 arm64 Mach-O 启动器（Contents/MacOS/答辩管理），嵌入本机 Python 3.12 框架与
   desktop_app/.venv 运行时 site-packages（严格排除 pip/setuptools/测试/文档/历史轮次）；
3. 递归提取全部非系统动态库（libmpdec、libcrypto、libssl、libsqlite3、liblzma 等），使用 install_name_tool
   统一重定位至 @executable_path/../Frameworks/dylibs/，并进行全包 otool -L 零宿主机路径审计；
4. 显式仅从 desktop_app/patched_baseline 打入修复版 desktop_core 与 project_store，严禁混入未修复版本；
5. 执行 ad-hoc 签名（codesign --force --sign -）并校验 codesign --verify --deep --strict；
6. 产出 .app、.zip（ditto）、.dmg（hdiutil）及 SHA256SUMS.txt 交付清单（仅限本地内部测试，不公证、不发版）。
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import plistlib
import shutil
import subprocess
import sys
import sysconfig
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGING_DIR = Path(__file__).resolve().parent
LAUNCHER_C = PACKAGING_DIR / "macos_launcher.c"
MANIFEST_JSON = PACKAGING_DIR / "build_manifest.json"
LICENSES_MD = PACKAGING_DIR / "THIRD_PARTY_LICENSES.md"

APP_NAME = "答辩助手"
BUNDLE_ID = "cn.edu.cque.econ.defense-manager"
APP_VERSION = "0.10.4"
ICON_ICNS = REPO_ROOT / "assets" / "defense-assistant" / "AppIcon.icns"

# 仅打包运行时必需的第三方 site-packages 顶层目录/模块（排除 pip、wheel、setuptools、测试工具等）
ALLOWED_SITE_PACKAGES = {
    "bottle.py",
    "et_xmlfile",
    "openpyxl",
    "proxy_tools",
    "typing_extensions.py",
    "webview",
    "objc",
    "PyObjCTools",
    "CoreFoundation",
    "Foundation",
    "AppKit",
    "WebKit",
    "Quartz",
    "Security",
    "UniformTypeIdentifiers",
    "JavaScriptCore",
}

EXCLUDED_STDLIB_DIRS = {
    "test",
    "tests",
    "idlelib",
    "tkinter",
    "turtledemo",
    "turtle.py",
    "ensurepip",
    "venv",
    "__pycache__",
    "site-packages",
    "config-3.12-darwin",
}

BOOT_SCRIPT_CONTENT = '''"""离线打包态统一启动脚本（由原生启动器调用）。"""
from __future__ import annotations
import sys
from desktop_app_11_header.__main__ import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
'''


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _run(cmd: list[str], *, cwd: Path | None = None) -> str:
    res = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        raise RuntimeError(
            f"命令失败（exit={res.returncode}）：{' '.join(cmd)}\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
        )
    return res.stdout


def _find_python_framework() -> Path:
    prefix = Path(sysconfig.get_config_var("PYTHONFRAMEWORKPREFIX") or "").resolve()
    fw_name = sysconfig.get_config_var("PYTHONFRAMEWORK") or "Python"
    ver = sysconfig.get_python_version()
    cand = prefix / f"{fw_name}.framework" / "Versions" / ver
    if (cand / fw_name).is_file():
        return cand
    # 回退检查 Homebrew 常见路径
    hb = Path(f"/opt/homebrew/opt/python@{ver}/Frameworks/Python.framework/Versions/{ver}")
    if (hb / "Python").is_file():
        return hb
    raise RuntimeError(f"未找到可嵌入的 Python.framework：{cand}")


def _copy_py_package_clean(src_dir: Path, dst_dir: Path) -> None:
    """仅复制运行时 .py 文件（排除 tests、test_*.py、__pycache__、review、sample_handover、capture_*）。"""
    for src in src_dir.rglob("*.py"):
        rel = src.relative_to(src_dir)
        parts = set(rel.parts)
        if "__pycache__" in parts or "tests" in parts or "review" in parts or "sample_handover" in parts:
            continue
        if src.name.startswith(("test_", "capture_", "run_round9_")):
            continue
        dst = dst_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)


def _otool_deps(macho_path: Path) -> list[str]:
    out = _run(["otool", "-L", str(macho_path)])
    deps: list[str] = []
    seen: set[str] = set()
    for line in out.splitlines():
        s = line.strip()
        if not s or s.endswith(":"):
            continue
        dep = s.split(" (compatibility")[0].strip()
        if dep and dep not in seen:
            seen.add(dep)
            deps.append(dep)
    return deps


def _relocate_all_macho(app_bundle: Path) -> dict[str, Any]:
    """递归收集所有非系统 dylib 到 Contents/Frameworks/dylibs/ 并重定位全部 Mach-O 引用。"""
    fw_dir = app_bundle / "Contents" / "Frameworks"
    dylibs_dir = fw_dir
    dylibs_dir.mkdir(parents=True, exist_ok=True)

    py_fw_bin = fw_dir / "libpython3.12.dylib"
    launcher_bin = app_bundle / "Contents" / "MacOS" / APP_NAME

    # 1. 重写 Python 共享库自身 install_name
    os.chmod(py_fw_bin, 0o755)
    _run(
        [
            "install_name_tool",
            "-id",
            "@executable_path/../Frameworks/libpython3.12.dylib",
            str(py_fw_bin),
        ]
    )

    # 2. 收集全部 .so 与二进制，递归抽取非系统 dylib
    macho_files: list[Path] = [launcher_bin, py_fw_bin]
    for pattern in ("*.so", "*.dylib"):
        macho_files.extend(p for p in app_bundle.rglob(pattern) if p.is_file() and not p.is_symlink())

    vendored: dict[str, Path] = {}  # basename -> path inside dylibs_dir
    queue: list[Path] = list(macho_files)
    processed: set[Path] = set()

    while queue:
        cur = queue.pop(0)
        if cur in processed:
            continue
        processed.add(cur)
        os.chmod(cur, 0o755)
        for dep in _otool_deps(cur):
            if dep.startswith(("/System/", "/usr/lib/", "@executable_path/", "@loader_path/", "@rpath/")):
                continue
            # 跳过自身 install_name（部分 .so 的首条是构建时路径，非依赖）
            if Path(dep).name == cur.name and dep.endswith(".so"):
                _run(["install_name_tool", "-id", f"@loader_path/{cur.name}", str(cur)])
                continue
            dep_path = Path(dep)
            if not dep_path.exists():
                # 解析 Cellar 软链或同名框架
                if dep_path.name == "Python":
                    _run(
                        [
                            "install_name_tool",
                            "-change",
                            dep,
                            "@executable_path/../Frameworks/libpython3.12.dylib",
                            str(cur),
                        ]
                    )
                    continue
                raise RuntimeError(f"无法定位动态库依赖：{dep}（被 {cur} 引用）")

            real_dep = dep_path.resolve()
            if dep_path.name == "Python" and "Python.framework" in str(real_dep):
                _run(
                    [
                        "install_name_tool",
                        "-change",
                        dep,
                        "@executable_path/../Frameworks/libpython3.12.dylib",
                        str(cur),
                    ]
                )
                continue

            base = dep_path.name
            target = dylibs_dir / base
            if base not in vendored:
                shutil.copy2(real_dep, target)
                os.chmod(target, 0o755)
                _run(["install_name_tool", "-id", f"@executable_path/../Frameworks/{base}", str(target)])
                vendored[base] = target
                queue.append(target)
                macho_files.append(target)

            _run(
                [
                    "install_name_tool",
                    "-change",
                    dep,
                    f"@executable_path/../Frameworks/{base}",
                    str(cur),
                ]
            )

    # 3. 全包零外部路径核验
    leaked: list[str] = []
    all_bins = [launcher_bin, py_fw_bin] + [
        p for p in app_bundle.rglob("*") if p.is_file() and not p.is_symlink() and p.suffix in (".so", ".dylib")
    ]
    for b in all_bins:
        for dep in _otool_deps(b):
            if dep.startswith(("/opt/homebrew/", "/usr/local/", "/Users/", "desktop_app/")):
                leaked.append(f"{b.relative_to(app_bundle)} -> {dep}")
    if leaked:
        raise RuntimeError("仍有未重定位的宿主机动态库依赖：\n" + "\n".join(leaked[:10]))

    return {
        "vendored_dylibs": sorted(vendored.keys()),
        "checked_macho_count": len(all_bins),
    }


def _adhoc_codesign_bundle(app_bundle: Path) -> str:
    """对所有 Mach-O 二进制与 .app 整体执行本地 ad-hoc 签名（不联网、不公证）。"""
    # 先签最内层 .dylib 与 .so，再签 Python 框架二进制，最后签主可执行文件与 .app
    inner_bins = sorted(
        (p for p in app_bundle.rglob("*") if p.is_file() and not p.is_symlink() and p.suffix in (".dylib", ".so")),
        key=lambda p: len(p.parts),
        reverse=True,
    )
    for b in inner_bins:
        _run(["codesign", "--force", "--sign", "-", str(b)])

    py_bin = app_bundle / "Contents" / "Frameworks" / "libpython3.12.dylib"
    _run(["codesign", "--force", "--sign", "-", str(py_bin)])
    _run(["codesign", "--force", "--sign", "-", str(app_bundle / "Contents" / "MacOS" / APP_NAME)])
    _run(["codesign", "--force", "--deep", "--sign", "-", str(app_bundle)])
    _run(["codesign", "--verify", "--deep", "--strict", str(app_bundle)])
    info = _run(["codesign", "-dvv", str(app_bundle)])
    return info


def _audit_bundle_contents(app_bundle: Path) -> dict[str, Any]:
    """核验包内不含禁带文件（docs、tests、真实名单、开发缓存、未修复模块副本）。"""
    forbidden_hits: list[str] = []
    file_count = 0
    total_bytes = 0
    for p in app_bundle.rglob("*"):
        if not p.is_file():
            continue
        file_count += 1
        total_bytes += p.stat().st_size
        rel = p.relative_to(app_bundle).as_posix()
        parts = set(p.relative_to(app_bundle).parts)
        if "__pycache__" in parts or "tests" in parts or "sample_handover" in parts or "review" in parts:
            forbidden_hits.append(rel)
        if "Resources/app/docs/" in rel or "Resources/app/desktop_app/" in rel:
            forbidden_hits.append(rel)
        if p.name.startswith("test_") and p.suffix == ".py":
            forbidden_hits.append(rel)
    if forbidden_hits:
        raise RuntimeError("打包产物包含禁止打入的开发/测试文件：\n" + "\n".join(forbidden_hits[:10]))
    return {
        "file_count": file_count,
        "total_mb": round(total_bytes / (1024 * 1024), 2),
    }


def build_macos_bundle(
    *,
    build_id: str = "0.10.4-internal.1",
    out_dir: Path | None = None,
    make_zip: bool = True,
    make_dmg: bool = True,
) -> dict[str, Any]:
    if platform.system() != "Darwin":
        raise RuntimeError("build_macos.py 仅支持在 macOS 环境执行")

    dist_dir = (out_dir or (PACKAGING_DIR / "dist" / "macos")).resolve()
    dist_dir.mkdir(parents=True, exist_ok=True)
    app_bundle = dist_dir / f"{APP_NAME}.app"
    if app_bundle.exists():
        shutil.rmtree(app_bundle)

    contents = app_bundle / "Contents"
    macos_dir = contents / "MacOS"
    fw_dir = contents / "Frameworks"
    py_home_dir = contents / "Resources" / "python_home"
    res_app_dir = contents / "Resources" / "app"
    res_data_dir = res_app_dir / "resources"
    site_dst_dir = res_app_dir / "site-packages"

    for d in (macos_dir, fw_dir, py_home_dir / "lib", res_data_dir / "demos", site_dst_dir):
        d.mkdir(parents=True, exist_ok=True)

    # 1. 嵌入精简 Python 3.12 运行时（Frameworks/ 仅放平铺 dylib；标准库放 Resources/python_home 符合 Apple TN2206）
    py_fw_src = _find_python_framework()
    shutil.copy2(py_fw_src / "Python", fw_dir / "libpython3.12.dylib")
    stdlib_src = py_fw_src / "lib" / "python3.12"
    stdlib_dst = py_home_dir / "lib" / "python3.12"

    def _ignore_stdlib(cur_dir: str, names: list[str]) -> set[str]:
        ignored: set[str] = set()
        for n in names:
            if n in EXCLUDED_STDLIB_DIRS or n.endswith(".pyc") or n == "__pycache__":
                ignored.add(n)
        return ignored

    shutil.copytree(stdlib_src, stdlib_dst, ignore=_ignore_stdlib, symlinks=False)

    # 2. 优先使用当前调用者 Python 虚拟环境的 site-packages（支持独立源码快照脱离原仓库重建）
    site_candidates = [
        Path(sysconfig.get_paths().get("purelib", "")).resolve(),
        Path(sysconfig.get_paths().get("platlib", "")).resolve(),
        REPO_ROOT / "desktop_app" / ".venv" / "lib" / f"python{sysconfig.get_python_version()}" / "site-packages",
    ]
    venv_site = next(
        (c for c in site_candidates if c.is_dir() and (c / "webview").exists() and (c / "openpyxl").exists()),
        None,
    )
    if venv_site is None:
        raise RuntimeError(f"未在当前 Python 环境或 desktop_app/.venv 中找到包含 pywebview 与 openpyxl 的 site-packages（已检查：{site_candidates}）")
    copied_pkgs: list[str] = []
    for name in sorted(ALLOWED_SITE_PACKAGES):
        src_item = venv_site / name
        if not src_item.exists():
            raise RuntimeError(f"缺少运行时依赖：{src_item}")
        dst_item = site_dst_dir / name
        if src_item.is_dir():
            shutil.copytree(
                src_item,
                dst_item,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "tests", "test_*"),
            )
        else:
            shutil.copy2(src_item, dst_item)
        copied_pkgs.append(name)

    # 3. 写入业务模块（严格仅从 patched_baseline 取 desktop_core 与 project_store！）
    _copy_py_package_clean(REPO_ROOT / "desktop_app_11_header", res_app_dir / "desktop_app_11_header")
    _copy_py_package_clean(
        REPO_ROOT / "desktop_app" / "patched_baseline" / "desktop_core",
        res_app_dir / "desktop_core",
    )
    _copy_py_package_clean(
        REPO_ROOT / "desktop_app" / "patched_baseline" / "project_store",
        res_app_dir / "project_store",
    )
    _copy_py_package_clean(REPO_ROOT / "engine", res_app_dir / "engine")
    _copy_py_package_clean(REPO_ROOT / "audit", res_app_dir / "audit")
    _copy_py_package_clean(REPO_ROOT / "project_history", res_app_dir / "project_history")

    # 4. 复制只读资源（web、layouts.json、批准的虚构演示、操作说明、许可文件、正式图标、build_info.json）
    shutil.copytree(REPO_ROOT / "desktop_app_11_header" / "web", res_app_dir / "desktop_app_11_header" / "web")
    if not ICON_ICNS.is_file():
        raise RuntimeError(f"缺少正式 macOS 应用图标：{ICON_ICNS}")
    shutil.copy2(ICON_ICNS, contents / "Resources" / "AppIcon.icns")
    shutil.copy2(REPO_ROOT / "docs" / "round-06" / "layouts.json", res_data_dir / "layouts.json")
    shutil.copy2(
        REPO_ROOT / "docs" / "round-05" / "manual-12-college.defense",
        res_data_dir / "demos" / "manual-12-college.defense",
    )
    shutil.copy2(
        REPO_ROOT / "docs" / "ui-e" / "demo-519.defense",
        res_data_dir / "demos" / "demo-519.defense",
    )
    manual_md = REPO_ROOT / "desktop_app_11_header" / "教师一页式操作说明.md"
    if manual_md.is_file():
        shutil.copy2(manual_md, res_data_dir / "教师一页式操作说明.md")
    if LICENSES_MD.is_file():
        shutil.copy2(LICENSES_MD, res_data_dir / "THIRD_PARTY_LICENSES.md")

    build_info = {
        "app_name": APP_NAME,
        "app_en_name": "DefenseManager",
        "bundle_id": BUNDLE_ID,
        "version": APP_VERSION,
        "build_id": build_id,
        "channel": "local-internal-test-only",
        "built_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "platform": "Darwin",
        "arch": platform.machine(),
        "python_version": sys.version.split()[0],
        "gui_backend": "WKWebView",
        "signed_mode": "ad-hoc (unsigned developer identity, not notarized)",
    }
    (res_data_dir / "build_info.json").write_text(
        json.dumps(build_info, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (res_app_dir / "boot_packaged.py").write_text(BOOT_SCRIPT_CONTENT, encoding="utf-8")

    # 5. 编译原生 arm64 Mach-O 启动器
    py_inc = sysconfig.get_path("include")
    launcher_out = macos_dir / APP_NAME
    _run(
        [
            "clang",
            "-O2",
            "-Wall",
            "-Wextra",
            f"-I{py_inc}",
            str(LAUNCHER_C),
            str(fw_dir / "libpython3.12.dylib"),
            "-Wl,-rpath,@executable_path/../Frameworks",
            "-o",
            str(launcher_out),
        ]
    )

    # 6. 生成标准 macOS Info.plist
    info_plist = {
        "CFBundleDevelopmentRegion": "zh_CN",
        "CFBundleDisplayName": APP_NAME,
        "CFBundleExecutable": APP_NAME,
        "CFBundleIconFile": "AppIcon.icns",
        "CFBundleIdentifier": BUNDLE_ID,
        "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundleName": APP_NAME,
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": APP_VERSION,
        "CFBundleVersion": build_id,
        "LSApplicationCategoryType": "public.app-category.education",
        "LSMinimumSystemVersion": "12.0",
        "NSHighResolutionCapable": True,
        "NSSupportsAutomaticGraphicsSwitching": True,
        "NSPrincipalClass": "NSApplication",
    }
    with (contents / "Info.plist").open("wb") as fh:
        plistlib.dump(info_plist, fh)

    # 7. 动态库重定位 + 全包零宿主机路径审计 + 禁带文件审计 + ad-hoc 签名
    reloc_info = _relocate_all_macho(app_bundle)
    audit_info = _audit_bundle_contents(app_bundle)
    _adhoc_codesign_bundle(app_bundle)

    # 8. 生成本地内部测试归档（.zip 与 .dmg）及 SHA-256
    artifacts: list[dict[str, Any]] = [
        {
            "kind": "macos_app_bundle",
            "path": str(app_bundle),
            "size_mb": audit_info["total_mb"],
            "file_count": audit_info["file_count"],
        }
    ]
    sha_lines: list[str] = []

    if make_zip:
        zip_path = dist_dir / f"{APP_NAME}-{build_id}-arm64.zip"
        zip_path.unlink(missing_ok=True)
        _run(["ditto", "-c", "-k", "--sequesterRsrc", "--keepParent", str(app_bundle), str(zip_path)])
        z_sha = _sha256_file(zip_path)
        sha_lines.append(f"{z_sha}  {zip_path.name}")
        artifacts.append(
            {
                "kind": "macos_zip_archive",
                "path": str(zip_path),
                "size_mb": round(zip_path.stat().st_size / (1024 * 1024), 2),
                "sha256": z_sha,
            }
        )

    if make_dmg:
        dmg_path = dist_dir / f"{APP_NAME}-{build_id}-arm64.dmg"
        dmg_path.unlink(missing_ok=True)
        _run(
            [
                "hdiutil",
                "create",
                "-volname",
                f"{APP_NAME} {build_id}",
                "-srcfolder",
                str(app_bundle),
                "-ov",
                "-format",
                "UDZO",
                str(dmg_path),
            ]
        )
        d_sha = _sha256_file(dmg_path)
        sha_lines.append(f"{d_sha}  {dmg_path.name}")
        artifacts.append(
            {
                "kind": "macos_dmg_image",
                "path": str(dmg_path),
                "size_mb": round(dmg_path.stat().st_size / (1024 * 1024), 2),
                "sha256": d_sha,
            }
        )

    if sha_lines:
        (dist_dir / "SHA256SUMS.txt").write_text("\n".join(sha_lines) + "\n", encoding="utf-8")

    summary = {
        "ok": True,
        "build_info": build_info,
        "relocation": reloc_info,
        "bundle_audit": audit_info,
        "copied_site_packages": copied_pkgs,
        "artifacts": artifacts,
    }
    (dist_dir / f"build_report_{build_id}.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="构建答辩助手 macOS Apple Silicon 离线独立 .app 内部测试包")
    parser.add_argument("--build-id", default="0.10.4-internal.1", help="内部测试构建号")
    parser.add_argument("--out-dir", help="输出目录（默认 packaging/round10/dist/macos）")
    parser.add_argument("--no-zip", action="store_true")
    parser.add_argument("--no-dmg", action="store_true")
    args = parser.parse_args()

    build_macos_bundle(
        build_id=args.build_id,
        out_dir=Path(args.out_dir) if args.out_dir else None,
        make_zip=not args.no_zip,
        make_dmg=not args.no_dmg,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
