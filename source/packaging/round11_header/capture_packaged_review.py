"""第十轮补修（ROUND-10-REVIEW-FIX）答辩助手.app 实机图标与运行界面截图采集脚本。

采集内容（全部来自仓库外只读中文+空格路径解压后的真实「答辩助手.app」）：
1. 01_macos_resolved_app_icon.png：通过 macOS NSWorkspace.sharedWorkspace().iconForFile_ 实际解析
   「答辩助手.app」在系统中的真实应用图标渲染图（512×512 PNG），核验 AppIcon.icns 已正确生效；
2. 02_packaged_home_1366x768.png：离线空态冷启动窗口（1366×768），展示窗口标题与主标题「答辩助手」；
3. 03_packaged_519_demo_1366x768.png：离线 519 人演示窗口（1366×768），展示 E 方案分组工作区与标题「答辩助手」。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
from typing import Any

PACKAGING_DIR = Path(__file__).resolve().parent
MAC_ZIP_V1 = PACKAGING_DIR / "dist" / "macos" / "答辩助手-0.10.4-internal.1-arm64.zip"
REVIEW_DIR = PACKAGING_DIR / "review"


def _export_nsworkspace_icon(app_path: Path, out_png: Path) -> bool:
    """使用 macOS 原生 NSWorkspace 解析 .app 实际展示图标并渲染为 512x512 PNG。"""
    import AppKit

    img = AppKit.NSWorkspace.sharedWorkspace().iconForFile_(str(app_path))
    if img is None:
        return False
    size = AppKit.NSMakeSize(512.0, 512.0)
    img.setSize_(size)
    rep = AppKit.NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
        None, 512, 512, 8, 4, True, False, AppKit.NSCalibratedRGBColorSpace, 0, 0
    )
    ctx = AppKit.NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep)
    AppKit.NSGraphicsContext.saveGraphicsState()
    AppKit.NSGraphicsContext.setCurrentContext_(ctx)
    img.drawInRect_fromRect_operation_fraction_(
        AppKit.NSMakeRect(0, 0, 512, 512),
        AppKit.NSZeroRect,
        AppKit.NSCompositingOperationSourceOver,
        1.0,
    )
    AppKit.NSGraphicsContext.restoreGraphicsState()
    png_data = rep.representationUsingType_properties_(AppKit.NSBitmapImageFileTypePNG, None)
    if png_data is None:
        return False
    out_png.parent.mkdir(parents=True, exist_ok=True)
    out_png.write_bytes(bytes(png_data))
    return out_png.is_file() and out_png.stat().st_size > 2000


def _find_app_window_id(pid: int, timeout_s: float = 15.0) -> int | None:
    import Quartz

    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout_s:
        win_list = Quartz.CGWindowListCopyWindowInfo(
            Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements,
            Quartz.kCGNullWindowID,
        )
        for w in win_list:
            owner_pid = int(w.get("kCGWindowOwnerPID") or 0)
            bounds = w.get("kCGWindowBounds") or {}
            if owner_pid == pid and int(bounds.get("Width", 0)) >= 900 and int(bounds.get("Height", 0)) >= 500:
                return int(w["kCGWindowNumber"])
        time.sleep(0.35)
    return None


def _capture_wid(wid: int, out_path: Path) -> bool:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    res = subprocess.run(["screencapture", "-x", "-l", str(wid), str(out_path)], capture_output=True, text=True)
    return res.returncode == 0 and out_path.is_file() and out_path.stat().st_size > 5000


def run_capture() -> dict[str, Any]:
    REVIEW_DIR.mkdir(parents=True, exist_ok=True)
    for name in ("01_macos_resolved_app_icon.png", "02_packaged_home_1366x768.png", "03_packaged_519_demo_1366x768.png"):
        (REVIEW_DIR / name).unlink(missing_ok=True)

    results: dict[str, Any] = {}
    with tempfile.TemporaryDirectory(prefix="答辩助手_实拍_") as tmp:
        stage = Path(tmp) / "离线 安装中文路径"
        data_dir = Path(tmp) / "独立 用户数据"
        stage.mkdir(parents=True)
        subprocess.run(["ditto", "-x", "-k", str(MAC_ZIP_V1), str(stage)], check=True)
        app = stage / "答辩助手.app"
        exe = app / "Contents" / "MacOS" / "答辩助手"
        subprocess.run(["chmod", "-R", "a-w", str(app)], check=True)

        env = {
            "HOME": os.environ["HOME"],
            "PATH": "/usr/bin:/bin",
            "USER": os.environ.get("USER", "user"),
            "DEFENSE_MANAGER_DATA_DIR": str(data_dir),
            "DEFENSE_MANAGER_NO_NATIVE_ALERT": "1",
        }
        try:
            # 1. 系统实际解析的应用图标渲染图
            ok_icon = _export_nsworkspace_icon(app, REVIEW_DIR / "01_macos_resolved_app_icon.png")
            results["01_resolved_app_icon"] = {"ok": ok_icon}

            # 2. 空态冷启动（展示窗口标题与主标题「答辩助手」）
            p1 = subprocess.Popen([str(exe), "--width", "1366", "--height", "768"], cwd="/tmp", env=env)
            try:
                wid1 = _find_app_window_id(p1.pid, 25.0)
                time.sleep(1.5)
                ok1 = wid1 is not None and _capture_wid(wid1, REVIEW_DIR / "02_packaged_home_1366x768.png")
                results["02_packaged_home"] = {"ok": ok1, "window_id": wid1}
            finally:
                p1.terminate()
                try:
                    p1.wait(timeout=6)
                except subprocess.TimeoutExpired:
                    p1.kill()
                    p1.wait(timeout=3)

            time.sleep(0.6)

            # 3. 519 人演示窗口（1366×768）
            p2 = subprocess.Popen([str(exe), "--demo", "--width", "1366", "--height", "768"], cwd="/tmp", env=env)
            try:
                wid2 = _find_app_window_id(p2.pid, 25.0)
                time.sleep(1.5)
                ok2 = wid2 is not None and _capture_wid(wid2, REVIEW_DIR / "03_packaged_519_demo_1366x768.png")
                results["03_packaged_519_demo"] = {"ok": ok2, "window_id": wid2}
            finally:
                p2.terminate()
                try:
                    p2.wait(timeout=6)
                except subprocess.TimeoutExpired:
                    p2.kill()
                    p2.wait(timeout=3)
        finally:
            subprocess.run(["chmod", "-R", "u+w", str(app)], check=True)

    summary = {
        "ok": all(v.get("ok") for v in results.values()),
        "source_archive": str(MAC_ZIP_V1),
        "captures": results,
        "screenshots": [p.name for p in sorted(REVIEW_DIR.glob("*.png"))],
    }
    (REVIEW_DIR / "packaged_capture_report.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return summary


if __name__ == "__main__":
    run_capture()
