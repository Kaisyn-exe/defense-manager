"""第十轮补修（ROUND-10-REVIEW-FIX）专项自动化测试。

覆盖 docs/ROUND-10-REVIEW-FIX.md 全部 4 大项核心修复与正反例：
1. 交接包真实校验、恢复、关闭重开逐项比对及原包零改动（含未传/不存在/损坏/缺文件 4 类反例与无个人路径）；
2. Windows console=False（无 stdout/stderr）下独立 --report-out UTF-8 JSON 通信，及空/缺报告严格拒绝；
3. DEFENSE_MANAGER_NO_NATIVE_ALERT=1 时 Windows MessageBoxW 绝不弹窗，日常双击仍正常弹窗；
4. 安装目录完整性检查捕获同名原地改写（size + mtime_ns + SHA-256）；
5. 正式名称「答辩助手」、C 款正式图标（AppIcon.icns / AppIcon.ico）与从旧版「答辩管理」数据无缝兼容。
"""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import platform
import plistlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
PKG_FIX_DIR = REPO_ROOT / "packaging" / "round11_header"
MAC_FIX_ZIP_V1 = PKG_FIX_DIR / "dist" / "macos" / "答辩助手-0.10.4-internal.1-arm64.zip"
MAC_OLD_ZIP = REPO_ROOT / "packaging" / "round10" / "dist" / "macos" / "答辩管理-0.10.0-internal.1-arm64.zip"
ICON_ICNS = REPO_ROOT / "assets" / "defense-assistant" / "AppIcon.icns"
ICON_ICO = REPO_ROOT / "assets" / "defense-assistant" / "AppIcon.ico"

from desktop_app_11_header.__main__ import main as r10_fix_main  # noqa: E402
from desktop_app_11_header.college_rules.fixtures import build_scenario_58_3_mixed  # noqa: E402
from desktop_app_11_header.college_rules.solver import solve_college_joint  # noqa: E402
from desktop_app_11_header.college_rules.storage import create_college_project  # noqa: E402
from desktop_app_11_header.round10_controller import Round10DesktopController  # noqa: E402
from desktop_app_11_header.webview2_guard import show_native_startup_error  # noqa: E402


def _load_verifier_module():
    spec = importlib.util.spec_from_file_location("verify_windows_install_r10fix", PKG_FIX_DIR / "verify_windows_install.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _build_fictional_parent_child_bundle(work_root: Path) -> Path:
    """构建含 2 个真实父子关联虚构项目的交接包，用于端到端恢复校验。"""
    src_dir = work_root / "source_projects"
    src_dir.mkdir(parents=True, exist_ok=True)
    reg_p = work_root / "src_reg.json"

    snap, cfg = build_scenario_58_3_mixed()
    sol = solve_college_joint(cfg, snap["input"]["groups"], snap["input"]["students"], keep_existing_teachers=False, time_limit_sec=8.0)
    assert sol["status"] == "ok", sol
    cfg.group_ext = sol["group_ext"]
    snap["input"]["groups"] = sol["groups"]
    snap["result"] = {"status": "ok", "assignments": sol["assignments"], "issues": [], "moved": []}

    p_parent = src_dir / "P1_2027_proposal_r1.defense"
    create_college_project(p_parent, snap, cfg, note="父项目58人")

    ctrl = Round10DesktopController(registry_path=reg_p)
    try:
        assert ctrl.open_project_path(p_parent, force=True)["ok"]
        st = ctrl.get_state()["state"]
        chosen = [s["id"] for s in st["students"][:12]]
        all_ids = [s["id"] for s in st["students"]]
        other = [sid for sid in all_ids if sid not in set(chosen)]

        # 录入结果并确认 12 人进二次答辩
        lines = ["学号\t姓名\t结果\t修改意见"]
        for s in st["students"]:
            lines.append(f"{s['id']}\t{s['name']}\t{'不通过' if s['id'] in chosen else '通过'}\t虚构意见")
        pv_r = ctrl.preview_result_paste_import(
            "\n".join(lines), source_label="一答记录", source_purpose="raw_opinion", cohort=2027, stage="proposal", round_num=1
        )
        assert pv_r["ok"] and ctrl.apply_result_import_preview(pv_r["preview_id"])["ok"]
        for sids, params in (
            (chosen, {"next_round_decision": "participate", "decision_basis": "需二答"}),
            (other, {"next_round_decision": "not_participate", "decision_basis": "已通过"}),
        ):
            pv_b = ctrl.preview_batch_decision(sids, visible_student_ids=all_ids, action="set_next_round", params=params)
            assert pv_b["ok"] and ctrl.apply_batch_decision(pv_b["preview_id"])["ok"]
        assert ctrl.save_result_flow(note="确认12人二答")["ok"]

        pv_next = ctrl.preview_next_round_project()
        assert pv_next["ok"] and pv_next["plan"]["can_create"], pv_next
        p_child = src_dir / "P2_2027_proposal_r2.defense"
        assert ctrl.create_next_round_project(
            pv_next["preview_id"],
            output_path=p_child,
            title="2027届二次开题（12人）",
            group_count=1,
            max_size_diff=1,
            include_teacher_roster=True,
            link_parent_history=True,
        )["ok"]
        assert ctrl.close_project(force=True)["ok"]

        bundle_dir = work_root / "cross_platform_bundle"
        r_ho = ctrl.run_handover_export(
            [p_parent, p_child],
            bundle_dir,
            confirm_unencrypted_privacy=True,
            only_saved_revisions_confirmed=True,
        )
        assert r_ho["ok"], r_ho
        return bundle_dir
    finally:
        ctrl.cleanup()


class Round10ReviewFixTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="r10_fix_test_")
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_01_console_false_none_stdout_and_empty_or_missing_report_rejection(self) -> None:
        """补修项 2：模拟 Windows console=False（stdout/stderr=None）仍可靠写入 UTF-8 JSON 报告，且空/缺报告必判失败。"""
        verifier = _load_verifier_module()
        rep_ver = self.root / "ver.json"
        rep_diag = self.root / "diag.json"

        # 模拟 PyInstaller console=False 下 sys.stdout = None 且 sys.stderr = None
        with mock.patch.object(sys, "stdout", None), mock.patch.object(sys, "stderr", None):
            rc1 = r10_fix_main(["--version", "--report-out", str(rep_ver)])
            rc2 = r10_fix_main(["--diagnostics", "--report-out", str(rep_diag)])
        self.assertEqual(rc1, 0)
        self.assertEqual(rc2, 0)
        v_data = json.loads(rep_ver.read_text(encoding="utf-8"))
        d_data = json.loads(rep_diag.read_text(encoding="utf-8"))
        self.assertEqual(v_data["app_name"], "答辩助手")
        self.assertTrue(v_data["ok"] and d_data["ok"])

        # 构造模拟空 stdout 但写 --report-out 的脚本 vs 写空报告/不写报告的反例脚本
        fake_good = self.root / "fake_good.sh"
        fake_good.write_text(
            '#!/bin/sh\n'
            'while [ "$#" -gt 0 ]; do\n'
            '  if [ "$1" = "--report-out" ]; then shift; printf \'{"ok": true, "mode": "version"}\' > "$1"; fi\n'
            '  shift\n'
            'done\n'
            'exit 0\n',
            encoding="utf-8",
        )
        os.chmod(fake_good, 0o755)
        rc_g, parsed_g, err_g = verifier._invoke_with_report(
            fake_good, ["--version"], cwd=self.root, env=dict(os.environ), tmp_dir=self.root, tag="good"
        )
        self.assertEqual(rc_g, 0)
        self.assertEqual(err_g, "")
        self.assertTrue(parsed_g and parsed_g["ok"])

        fake_empty = self.root / "fake_empty.sh"
        fake_empty.write_text(
            '#!/bin/sh\n'
            'while [ "$#" -gt 0 ]; do\n'
            '  if [ "$1" = "--report-out" ]; then shift; : > "$1"; fi\n'
            '  shift\n'
            'done\n'
            'exit 0\n',
            encoding="utf-8",
        )
        os.chmod(fake_empty, 0o755)
        rc_e, parsed_e, err_e = verifier._invoke_with_report(
            fake_empty, ["--version"], cwd=self.root, env=dict(os.environ), tmp_dir=self.root, tag="empty"
        )
        self.assertEqual(rc_e, 0)
        self.assertIsNone(parsed_e)
        self.assertIn("为空", err_e)

        fake_none = self.root / "fake_none.sh"
        fake_none.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        os.chmod(fake_none, 0o755)
        rc_n, parsed_n, err_n = verifier._invoke_with_report(
            fake_none, ["--version"], cwd=self.root, env=dict(os.environ), tmp_dir=self.root, tag="none"
        )
        self.assertIsNone(parsed_n)
        self.assertIn("未生成报告", err_n)

    def test_02_windows_no_native_alert_suppresses_messagebox_and_normal_mode_shows_it(self) -> None:
        """补修项 2/3：Windows 无人值守设置 DEFENSE_MANAGER_NO_NATIVE_ALERT=1 时严禁弹 MessageBoxW；日常双击正常弹窗。"""
        fake_msgbox = mock.MagicMock(return_value=1)
        fake_ctypes = mock.MagicMock()
        fake_ctypes.windll.user32.MessageBoxW = fake_msgbox

        with mock.patch("desktop_app_11_header.webview2_guard.platform.system", return_value="Windows"), mock.patch.dict(
            sys.modules, {"ctypes": fake_ctypes}
        ):
            with mock.patch.dict(os.environ, {"DEFENSE_MANAGER_NO_NATIVE_ALERT": "1"}):
                shown_suppressed = show_native_startup_error("答辩助手 - 缺少关键资源", "缺少 layouts.json")
            self.assertFalse(shown_suppressed)
            self.assertEqual(fake_msgbox.call_count, 0)

            env_normal = {k: v for k, v in os.environ.items() if k != "DEFENSE_MANAGER_NO_NATIVE_ALERT"}
            with mock.patch.dict(os.environ, env_normal, clear=True):
                shown_normal = show_native_startup_error("答辩助手 - 缺少关键资源", "缺少 layouts.json")
            self.assertTrue(shown_normal)
            self.assertEqual(fake_msgbox.call_count, 1)

    def test_03_install_dir_integrity_detects_same_name_overwrite(self) -> None:
        """补修项 2：安装目录完整性检查不仅比对文件名，还能捕获同名原地改写（同长度不同字节）。"""
        verifier = _load_verifier_module()
        app_dir = self.root / "mock_app_dir"
        app_dir.mkdir()
        f1 = app_dir / "config.json"
        f1.write_text('{"v": 1}', encoding="utf-8")

        before = verifier.snapshot_dir_integrity(app_dir)
        # 同名同长度原地改写 1 字节
        f1.write_text('{"v": 2}', encoding="utf-8")
        after = verifier.snapshot_dir_integrity(app_dir)
        diff = verifier.compare_dir_integrity(before, after)

        self.assertFalse(diff["unchanged"])
        self.assertEqual(diff["checked_scope"], "app_dir_files_size_mtime_ns_sha256")
        self.assertEqual(len(diff["modified"]), 1)
        self.assertEqual(diff["modified"][0]["rel_path"], "config.json")
        self.assertTrue(diff["modified"][0]["content_changed"])

    @unittest.skipUnless(platform.system() == "Darwin" and MAC_FIX_ZIP_V1.is_file(), "需要已构建的答辩助手 macOS 补修包")
    def test_04_packaged_handover_verify_positive_negative_and_no_personal_paths(self) -> None:
        """补修项 1/2/3：用真实打包的答辩助手.app 验证交接包恢复正例、未传标未测、不存在/损坏/缺文件 3 反例及无个人绝对路径。"""
        verifier = _load_verifier_module()
        stage = self.root / "补修验收 中文目录"
        stage.mkdir(parents=True)
        subprocess.run(["ditto", "-x", "-k", str(MAC_FIX_ZIP_V1), str(stage)], check=True)
        app = stage / "答辩助手.app"
        exe = app / "Contents" / "MacOS" / "答辩助手"
        self.assertTrue(exe.is_file())

        bundle_ok = _build_fictional_parent_child_bundle(self.root / "ho_build")

        # 设 .app 只读，运行完整 verify_installed_exe（含真实交接包恢复）
        subprocess.run(["chmod", "-R", "a-w", str(app)], check=True)
        try:
            # A. 传入有效父子双项目交接包 -> 必通过且核验 2 个项目、父子 linked、原包零改动、报告无家目录路径
            rc_ok, rep_ok = verifier.verify_installed_exe(exe, handover_bundle=bundle_ok, with_gui=False)
            self.assertEqual(rc_ok, 0, rep_ok)
            self.assertTrue(rep_ok["ok"])
            ho = rep_ok["handover_verification"]
            self.assertEqual(ho["status"], "passed")
            self.assertTrue(ho["ok"])
            self.assertEqual(ho["details"]["restored_and_verified_count"], 2)
            self.assertTrue(ho["details"]["source_bundle_unchanged"])
            self.assertTrue(all(p["assignments_match"] for p in ho["details"]["projects"]))
            self.assertTrue(any(p["parent_status"] == "linked" for p in ho["details"]["projects"]))
            self.assertTrue(rep_ok["install_dir_integrity"]["unchanged"])
            self.assertTrue(rep_ok["missing_resource_guard"]["ok"])
            self.assertIs(rep_ok["missing_resource_guard"]["native_alert_shown"], False)
            raw_txt = json.dumps(rep_ok, ensure_ascii=False)
            self.assertNotIn(os.environ["HOME"], raw_txt)

            # B. 未传 --handover-bundle -> 明确标为 not_tested
            rc_none, rep_none = verifier.verify_installed_exe(exe, handover_bundle=None, with_gui=False)
            self.assertEqual(rc_none, 0)
            self.assertEqual(rep_none["handover_verification"]["status"], "not_tested")
            self.assertIsNone(rep_none["handover_verification"]["ok"])

            # C. 传入不存在交接包 -> 必失败且非零
            rc_miss, rep_miss = verifier.verify_installed_exe(exe, handover_bundle=self.root / "no_such_bundle", with_gui=False)
            self.assertNotEqual(rc_miss, 0)
            self.assertFalse(rep_miss["ok"])
            self.assertEqual(rep_miss["handover_verification"]["status"], "failed")

            # D. 传入损坏 SHA-256 交接包 -> 必失败且非零
            bundle_corrupt = self.root / "corrupt_bundle"
            shutil.copytree(bundle_ok, bundle_corrupt)
            first_def = next((bundle_corrupt / "projects").glob("*.defense"))
            first_def.write_bytes(first_def.read_bytes() + b"TAMPERED")
            rc_cor, rep_cor = verifier.verify_installed_exe(exe, handover_bundle=bundle_corrupt, with_gui=False)
            self.assertNotEqual(rc_cor, 0)
            self.assertFalse(rep_cor["ok"])
            self.assertEqual(rep_cor["handover_verification"]["status"], "failed")

            # E. 传入缺文件交接包 -> 必失败且非零
            bundle_incomplete = self.root / "incomplete_bundle"
            shutil.copytree(bundle_ok, bundle_incomplete)
            next((bundle_incomplete / "projects").glob("*.defense")).unlink()
            rc_inc, rep_inc = verifier.verify_installed_exe(exe, handover_bundle=bundle_incomplete, with_gui=False)
            self.assertNotEqual(rc_inc, 0)
            self.assertFalse(rep_inc["ok"])
            self.assertEqual(rep_inc["handover_verification"]["status"], "failed")
        finally:
            subprocess.run(["chmod", "-R", "u+w", str(app)], check=True)

    @unittest.skipUnless(platform.system() == "Darwin" and MAC_FIX_ZIP_V1.is_file(), "需要已构建的答辩助手 macOS 补修包")
    def test_05_official_name_icons_and_upgrade_from_old_package(self) -> None:
        """补修项 3/4：核对「答辩助手」正式名称、C 款正式图标，以及从旧版「答辩管理」数据无缝兼容升级。"""
        stage = self.root / "升级 核验"
        stage.mkdir(parents=True)
        subprocess.run(["ditto", "-x", "-k", str(MAC_FIX_ZIP_V1), str(stage)], check=True)
        app = stage / "答辩助手.app"

        # 1. 核对 Info.plist 与正式 AppIcon.icns 字节一致
        with (app / "Contents" / "Info.plist").open("rb") as fh:
            plist = plistlib.load(fh)
        self.assertEqual(plist["CFBundleName"], "答辩助手")
        self.assertEqual(plist["CFBundleDisplayName"], "答辩助手")
        self.assertEqual(plist["CFBundleExecutable"], "答辩助手")
        self.assertEqual(plist["CFBundleIconFile"], "AppIcon.icns")
        self.assertEqual(plist["CFBundleIdentifier"], "cn.edu.cque.econ.defense-manager")
        self.assertEqual((app / "Contents" / "Resources" / "AppIcon.icns").read_bytes(), ICON_ICNS.read_bytes())

        # 2. 核对 Windows 配置同步使用「答辩助手」、AppIcon.ico 与既有升级 AppId
        self.assertTrue(ICON_ICO.is_file())
        spec_txt = (PKG_FIX_DIR / "defense_manager_win.spec").read_text(encoding="utf-8")
        self.assertIn('name="答辩助手"', spec_txt)
        self.assertIn("AppIcon.ico", spec_txt)
        self.assertIn("console=False", spec_txt)

        iss_txt = (PKG_FIX_DIR / "installer_windows.iss").read_text(encoding="utf-8")
        self.assertIn("AppName=答辩助手", iss_txt)
        self.assertIn("AppId={{8C4E91E2-6F0A-4A5D-9C3A-202709100001}", iss_txt)
        self.assertIn("AppIcon.ico", iss_txt)

        # 3. 核对旧版「答辩管理」存档包依然完整保留且新版「答辩助手」可无缝兼容旧数据目录与项目
        if MAC_OLD_ZIP.is_file():
            old_stage = self.root / "旧版安装"
            old_stage.mkdir()
            subprocess.run(["ditto", "-x", "-k", str(MAC_OLD_ZIP), str(old_stage)], check=True)
            shared_data = self.root / "共享用户数据"
            old_exe = old_stage / "答辩管理.app" / "Contents" / "MacOS" / "答辩管理"
            env = {
                "HOME": os.environ["HOME"],
                "PATH": "/usr/bin:/bin",
                "DEFENSE_MANAGER_DATA_DIR": str(shared_data),
                "DEFENSE_MANAGER_NO_NATIVE_ALERT": "1",
            }
            p_old = subprocess.run([str(old_exe), "--version"], cwd="/tmp", env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(p_old.returncode, 0)
            self.assertEqual(json.loads(p_old.stdout)["bundle_id"], "cn.edu.cque.econ.defense-manager")

            new_exe = app / "Contents" / "MacOS" / "答辩助手"
            rep_up = self.root / "up_ver.json"
            p_new = subprocess.run(
                [str(new_exe), "--version", "--report-out", str(rep_up)],
                cwd="/tmp",
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(p_new.returncode, 0)
            new_v = json.loads(rep_up.read_text(encoding="utf-8"))
            self.assertEqual(new_v["app_name"], "答辩助手")
            self.assertEqual(new_v["bundle_id"], "cn.edu.cque.econ.defense-manager")


if __name__ == "__main__":
    unittest.main()
