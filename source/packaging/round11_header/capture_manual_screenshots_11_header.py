"""为第十一轮补修（0.10.4-internal.1）《答辩助手教师手册》采集全部最新实机脱敏截图（零私人路径）。"""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from desktop_app_11_header.app import launch_desktop_app

BUILD_ID = "0.10.4-internal.1"
PRAC_DIR = REPO_ROOT / "deliverables" / f"round11_candidate_{BUILD_ID}" / "老师离线资料-macos-arm64" / "虚构练习"
REV_DIR = REPO_ROOT / "packaging" / "round11_header" / "review"
OUT_DIR = REPO_ROOT / "packaging" / "round11_header" / "manual_screenshots"


def _capture_window_png(out_path: Path) -> None:
    import Quartz

    out_path.parent.mkdir(parents=True, exist_ok=True)
    time.sleep(0.5)
    win_list = Quartz.CGWindowListCopyWindowInfo(
        Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements,
        Quartz.kCGNullWindowID,
    )
    target_wid = None
    for w in win_list:
        owner = str(w.get("kCGWindowOwnerName") or "")
        name = str(w.get("kCGWindowName") or "")
        bounds = w.get("kCGWindowBounds") or {}
        if ("Python" in owner or "python" in owner or "答辩助手" in owner) and (name == "答辩助手" or int(bounds.get("Width", 0)) >= 900):
            target_wid = int(w["kCGWindowNumber"])
            break
    sc_bin = "/usr/sbin/screencapture" if Path("/usr/sbin/screencapture").is_file() else "screencapture"
    if target_wid is not None:
        r = subprocess.run([sc_bin, "-x", "-l", str(target_wid), str(out_path)], capture_output=True)
        if r.returncode == 0 and out_path.is_file() and out_path.stat().st_size > 5000:
            return
    subprocess.run([sc_bin, "-x", str(out_path)], check=True)


def _wait_ready(window: Any) -> None:
    t0 = time.monotonic()
    while time.monotonic() - t0 < 12.0:
        try:
            if window.evaluate_js("Boolean(document.querySelector('[data-nav-id]') && window.__desktopApp8Debug && window.__desktopApp8Debug.getStateSummary()?.is_open)"):
                return
        except Exception:
            pass
        time.sleep(0.2)


def run() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    # 复用已从 0.10.4-internal.1 真实打包 .app 拍摄的图标、首页、519演示及弹窗实机图
    for name in ("01_macos_resolved_app_icon.png", "02_packaged_home_1366x768.png", "03_packaged_519_demo_1366x768.png"):
        shutil.copy2(REV_DIR / name, OUT_DIR / name)
    for name in (
        "ui_e2e_01_major_edit_modal.png",
        "ui_e2e_02_major_relation_modal.png",
        "ui_e2e_03_teacher_edit_modal.png",
        "ui_e2e_04_teacher_paste_reject_7col.png",
        "ui_e2e_05_constraint_edit_modal.png",
        "ui_e2e_06_solved_groups.png",
    ):
        shutil.copy2(REV_DIR / "ui_e2e" / name, OUT_DIR / name)

    with tempfile.TemporaryDirectory(prefix="r11fix_manual_shot_") as tmp:
        tmp_p = Path(tmp)
        p58 = tmp_p / "p58.defense"
        p12 = tmp_p / "p12.defense"
        shutil.copy2(PRAC_DIR / "虚构练习-58人混合专业项目.defense", p58)
        shutil.copy2(PRAC_DIR / "虚构练习-12人手动调组项目.defense", p12)
        reg = tmp_p / "reg.json"

        def _drive(window: Any, ctrl: Any) -> None:
            try:
                _wait_ready(window)
                time.sleep(0.4)

                window.evaluate_js("window.__desktopApp8Debug.setView({nav: 'teachers', teachersTab: 'majors'})")
                time.sleep(0.5)
                _capture_window_png(OUT_DIR / "04_majors_and_rules_1366x768.png")

                pv_a = ctrl.preview_result_excel_import(
                    str(PRAC_DIR / "虚构练习-答辩意见表A.xlsx"),
                    source_label="虚构意见A", source_purpose="raw_opinion", cohort=2027, stage="proposal", round_num=1
                )
                assert pv_a["ok"] and ctrl.apply_result_import_preview(pv_a["preview_id"])["ok"]
                pv_b = ctrl.preview_result_excel_import(
                    str(PRAC_DIR / "虚构练习-答辩意见表B.xlsx"),
                    source_label="虚构意见B", source_purpose="raw_opinion", cohort=2027, stage="proposal", round_num=1
                )
                assert pv_b["ok"] and ctrl.apply_result_import_preview(pv_b["preview_id"])["ok"]
                window.evaluate_js("window.__desktopApp8Debug.refresh()")
                time.sleep(0.4)
                window.evaluate_js("window.__desktopApp8Debug.setView({nav: 'results'})")
                time.sleep(0.5)
                _capture_window_png(OUT_DIR / "05_results_diff_review_1366x768.png")

                assert ctrl.open_project_path(p12, force=True, discard_result_draft=True)["ok"]
                window.evaluate_js("window.__desktopApp8Debug.refresh()")
                time.sleep(0.4)
                window.evaluate_js("window.__desktopApp8Debug.setView({nav: 'students'})")
                time.sleep(0.35)
                window.evaluate_js("window.__desktopApp8Debug.triggerSwapPreview('003', '007')")
                time.sleep(0.6)
                _capture_window_png(OUT_DIR / "06_manual_swap_003_007_1366x768.png")

                window.evaluate_js("window.__desktopApp8Debug.cancelManual()")
                time.sleep(0.25)
                window.evaluate_js("window.__desktopApp8Debug.setView({nav: 'export'})")
                time.sleep(0.5)
                _capture_window_png(OUT_DIR / "07_export_materials_1366x768.png")
            finally:
                time.sleep(0.2)
                window.destroy()

        launch_desktop_app(open_path=str(p58), registry_path=reg, width=1366, height=768, on_started=_drive)

    print("Captured 0.10.4 manual screenshots:", sorted(p.name for p in OUT_DIR.glob("*.png")))


if __name__ == "__main__":
    run()
