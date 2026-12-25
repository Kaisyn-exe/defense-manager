"""第十轮补修（ROUND-10-REVIEW-FIX）答辩助手 Windows x64 离线目录包与免管理员安装程序构建脚本。

使用说明（需在 Windows 10 22H2 x64 或 Windows 11 x64 构建机执行）：
1. 创建独立构建虚拟环境：
     py -3.12 -m venv packaging\\round11_header\\.win_build_venv
     packaging\\round11_header\\.win_build_venv\\Scripts\\pip install -r packaging\\round11_header\\requirements-windows.txt -r packaging\\round11_header\\requirements-build.txt
     packaging\\round11_header\\.win_build_venv\\Scripts\\pip freeze > packaging\\round11_header\\requirements-windows.lock.txt
2. 准备获准分发的微软 WebView2 固定版本（Fixed Version x64）离线目录（推荐）：
     python packaging\\round11_header\\build_windows.py --build-id 0.10.4-internal.1 --webview2-fixed-dir D:\\offline_deps\\Microsoft.WebView2.FixedVersionRuntime.x64
3. 构建后使用 --report-out 独立 JSON 报告文件与 DEFENSE_MANAGER_NO_NATIVE_ALERT=1 运行真实打包产物自检（绝不依赖 console=False 的 stdout）。
4. 在 macOS/Linux 上仅可执行 `--dry-run-plan` 校验清单、图标与脚本结构，严禁跨平台伪造 Windows 安装包。
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import uuid
import zipfile
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGING_DIR = Path(__file__).resolve().parent
SPEC_FILE = PACKAGING_DIR / "defense_manager_win.spec"
ISS_FILE = PACKAGING_DIR / "installer_windows.iss"
ICON_ICO = REPO_ROOT / "assets" / "defense-assistant" / "AppIcon.ico"

APP_NAME = "答辩助手"
APP_VERSION = "0.10.4"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _zip_directory(src_dir: Path, zip_path: Path) -> None:
    zip_path.unlink(missing_ok=True)
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for f in sorted(src_dir.rglob("*")):
            if f.is_file():
                zf.write(f, arcname=f.relative_to(src_dir.parent).as_posix())


def _audit_windows_dist(app_dir: Path) -> dict[str, Any]:
    forbidden: list[str] = []
    file_count = 0
    total_bytes = 0
    for f in app_dir.rglob("*"):
        if not f.is_file():
            continue
        file_count += 1
        total_bytes += f.stat().st_size
        rel = f.relative_to(app_dir).as_posix()
        parts = set(f.relative_to(app_dir).parts)
        if "__pycache__" in parts or "tests" in parts or "sample_handover" in parts or "review" in parts:
            forbidden.append(rel)
    if forbidden:
        raise RuntimeError("Windows 打包产物包含禁止打入的文件：\n" + "\n".join(forbidden[:10]))

    exe_path = app_dir / f"{APP_NAME}.exe"
    if not exe_path.is_file():
        raise RuntimeError(f"未生成主可执行文件：{exe_path}")
    return {"file_count": file_count, "total_mb": round(total_bytes / (1024 * 1024), 2)}


def build_windows(
    *,
    build_id: str = "0.10.4-internal.1",
    out_dir: Path | None = None,
    webview2_fixed_dir: Path | None = None,
    inno_iscc: Path | None = None,
    dry_run_plan: bool = False,
) -> dict[str, Any]:
    dist_dir = (out_dir or (PACKAGING_DIR / "dist" / "windows")).resolve()
    plan = {
        "app_name": APP_NAME,
        "version": APP_VERSION,
        "build_id": build_id,
        "bundle_id": "cn.edu.cque.econ.defense-manager",
        "icon_ico": str(ICON_ICO),
        "host_os": platform.system(),
        "host_arch": platform.machine(),
        "spec_file": str(SPEC_FILE),
        "inno_script": str(ISS_FILE),
        "webview2_fixed_dir": str(webview2_fixed_dir) if webview2_fixed_dir else None,
        "expected_outputs": [
            str(dist_dir / f"{APP_NAME}-便携目录版-{build_id}-win64"),
            str(dist_dir / f"{APP_NAME}-便携目录版-{build_id}-win64.zip"),
            str(dist_dir / f"{APP_NAME}-内部测试安装程序-{build_id}-win64.exe"),
        ],
    }
    if dry_run_plan:
        assert SPEC_FILE.is_file(), f"缺少 spec：{SPEC_FILE}"
        assert ISS_FILE.is_file(), f"缺少 iss：{ISS_FILE}"
        assert ICON_ICO.is_file(), f"缺少正式 Windows 图标：{ICON_ICO}"
        print(json.dumps({"ok": True, "dry_run": True, "plan": plan}, ensure_ascii=False, indent=2))
        return {"ok": True, "dry_run": True, "plan": plan}

    if platform.system() != "Windows":
        raise RuntimeError(
            "当前宿主不是 Windows x64（当前："
            f"{platform.system()} {platform.machine()}），禁止跨平台伪造 Windows 安装包。"
            "请在 Windows 10 22H2 / Windows 11 x64 构建机运行本脚本，或传 --dry-run-plan 仅核对构建计划。"
        )
    if not ICON_ICO.is_file():
        raise RuntimeError(f"缺少正式 Windows 图标：{ICON_ICO}")

    dist_dir.mkdir(parents=True, exist_ok=True)
    work_dir = dist_dir / "_pyinstaller_work"
    pyi_dist = dist_dir / "_pyinstaller_dist"
    shutil.rmtree(work_dir, ignore_errors=True)
    shutil.rmtree(pyi_dist, ignore_errors=True)

    staging_build_info = PACKAGING_DIR / "_staging_build_info.json"
    build_info = {
        "app_name": APP_NAME,
        "app_en_name": "DefenseManager",
        "bundle_id": "cn.edu.cque.econ.defense-manager",
        "version": APP_VERSION,
        "build_id": build_id,
        "channel": "local-internal-test-only",
        "built_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "platform": "Windows",
        "arch": platform.machine(),
        "python_version": sys.version.split()[0],
        "gui_backend": "WebView2 (edgechromium)",
        "webview2_bundled": bool(webview2_fixed_dir),
    }
    staging_build_info.write_text(json.dumps(build_info, ensure_ascii=False, indent=2), encoding="utf-8")

    try:
        env = dict(os.environ)
        env["DEFENSE_BUILD_INFO_JSON"] = str(staging_build_info)
        subprocess.run(
            [
                sys.executable,
                "-m",
                "PyInstaller",
                "--noconfirm",
                "--clean",
                "--workpath",
                str(work_dir),
                "--distpath",
                str(pyi_dist),
                str(SPEC_FILE),
            ],
            cwd=str(REPO_ROOT),
            env=env,
            check=True,
        )
    finally:
        staging_build_info.unlink(missing_ok=True)

    built_dir = pyi_dist / APP_NAME
    portable_dir = dist_dir / f"{APP_NAME}-便携目录版-{build_id}-win64"
    if portable_dir.exists():
        shutil.rmtree(portable_dir)
    shutil.move(str(built_dir), str(portable_dir))

    if webview2_fixed_dir:
        src_wv = Path(webview2_fixed_dir).resolve()
        if not (src_wv / "msedgewebview2.exe").is_file():
            raise RuntimeError(f"指定的 WebView2 固定版本目录缺少 msedgewebview2.exe：{src_wv}")
        dst_wv = portable_dir / "runtime" / "webview2"
        shutil.copytree(src_wv, dst_wv)

    audit_info = _audit_windows_dist(portable_dir)

    # 通过独立 --report-out JSON 文件与无弹窗模式验证真实构建产物（兼容 console=False）
    exe_path = portable_dir / f"{APP_NAME}.exe"
    with tempfile.TemporaryDirectory(prefix="答辩助手_构建自检_") as tmp_s:
        tmp_p = Path(tmp_s)
        rep_file = tmp_p / f"self_check_{uuid.uuid4().hex[:8]}.json"
        chk_env = dict(os.environ)
        chk_env["DEFENSE_MANAGER_DATA_DIR"] = str(tmp_p / "data")
        chk_env["DEFENSE_MANAGER_NO_NATIVE_ALERT"] = "1"
        chk_env.pop("PYTHONPATH", None)
        p_chk = subprocess.run(
            [str(exe_path), "--self-check", "--report-out", str(rep_file)],
            cwd=str(tmp_p),
            env=chk_env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        if p_chk.returncode != 0 or not rep_file.is_file() or rep_file.stat().st_size <= 0:
            raise RuntimeError(f"Windows 打包产物 --self-check 失败（rc={p_chk.returncode}）")
        rep_data = json.loads(rep_file.read_text(encoding="utf-8"))
        if not rep_data.get("ok"):
            raise RuntimeError(f"Windows 打包产物自检报告未通过：{rep_data}")

    zip_path = dist_dir / f"{APP_NAME}-便携目录版-{build_id}-win64.zip"
    _zip_directory(portable_dir, zip_path)
    sha_lines = [f"{_sha256_file(zip_path)}  {zip_path.name}"]

    installer_exe: Path | None = None
    iscc_cand = inno_iscc or Path(r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe")
    if iscc_cand.is_file():
        subprocess.run(
            [
                str(iscc_cand),
                f"/DMyAppVersion={APP_VERSION}",
                f"/DMyBuildId={build_id}",
                f"/DMySourceDir={portable_dir}",
                f"/DMyOutputDir={dist_dir}",
                f"/DMyIconIco={ICON_ICO}",
                str(ISS_FILE),
            ],
            check=True,
        )
        cand_exe = dist_dir / f"{APP_NAME}-内部测试安装程序-{build_id}-win64.exe"
        if cand_exe.is_file():
            installer_exe = cand_exe
            sha_lines.append(f"{_sha256_file(installer_exe)}  {installer_exe.name}")

    (dist_dir / "SHA256SUMS.txt").write_text("\n".join(sha_lines) + "\n", encoding="utf-8")
    summary = {
        "ok": True,
        "build_info": build_info,
        "audit": audit_info,
        "portable_dir": str(portable_dir),
        "portable_zip": str(zip_path),
        "installer_exe": str(installer_exe) if installer_exe else None,
    }
    (dist_dir / f"build_report_{build_id}.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="构建答辩助手 Windows x64 离线目录包与免管理员安装程序")
    parser.add_argument("--build-id", default="0.10.4-internal.1")
    parser.add_argument("--out-dir")
    parser.add_argument("--webview2-fixed-dir", help="获准分发的离线 WebView2 Fixed Version (x64) 目录")
    parser.add_argument("--iscc", help="Inno Setup 6 ISCC.exe 路径")
    parser.add_argument("--dry-run-plan", action="store_true", help="非 Windows 宿主机仅核验清单、图标与脚本结构")
    args = parser.parse_args()

    build_windows(
        build_id=args.build_id,
        out_dir=Path(args.out_dir) if args.out_dir else None,
        webview2_fixed_dir=Path(args.webview2_fixed_dir) if args.webview2_fixed_dir else None,
        inno_iscc=Path(args.iscc) if args.iscc else None,
        dry_run_plan=args.dry_run_plan,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
