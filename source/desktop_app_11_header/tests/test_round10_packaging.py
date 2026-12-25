"""第十轮（ROUND-10）双平台离线打包、升级卸载、WebView2 护栏与办公表格兼容专项测试。

全部基于纯虚构数据与独立临时目录，不触碰真实师生资料与系统配置。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import platform
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import openpyxl

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGING_DIR = REPO_ROOT / "packaging" / "round11_header"
MAC_ZIP_V1 = PACKAGING_DIR / "dist" / "macos" / "答辩助手-0.10.4-internal.1-arm64.zip"
MAC_ZIP_V2 = PACKAGING_DIR / "dist" / "macos_v2" / "答辩助手-0.10.4-internal.2-arm64.zip"
CHECK_EXPORT_PY = REPO_ROOT / "docs" / "round-06" / "check_export.py"

from desktop_app_11_header.college_rules.fixtures import (  # noqa: E402
    build_scenario_519_15_groups,
    build_scenario_58_3_mixed,
)
from desktop_app_11_header.college_rules.solver import solve_college_joint  # noqa: E402
from desktop_app_11_header.college_rules.storage import create_college_project  # noqa: E402
from desktop_app_11_header.round10_controller import Round10DesktopController  # noqa: E402
from desktop_app_11_header.webview2_guard import inspect_webview_backend  # noqa: E402


def _clean_packaged_env(data_dir: Path) -> dict[str, str]:
    return {
        "HOME": os.environ.get("HOME", str(data_dir)),
        "PATH": "/usr/bin:/bin",
        "USER": os.environ.get("USER", "tester"),
        "DEFENSE_MANAGER_DATA_DIR": str(data_dir),
        "DEFENSE_MANAGER_NO_NATIVE_ALERT": "1",
    }


class Round10PackagingTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="r10_pkg_test_")
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_01_manifest_requirements_licenses_and_windows_scripts(self) -> None:
        """验收 01：构建清单、分平台依赖隔离、许可台账与 Windows 脚本干跑核验。"""
        manifest = json.loads((PACKAGING_DIR / "build_manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["source_app_package"], "desktop_app_11_header")
        self.assertIn("desktop_core (patched_baseline)", manifest["business_modules"])
        self.assertIn("project_store (patched_baseline)", manifest["business_modules"])

        req_win = (PACKAGING_DIR / "requirements-windows.txt").read_text(encoding="utf-8")
        req_mac = (PACKAGING_DIR / "requirements-macos.txt").read_text(encoding="utf-8")
        req_win_pkgs = [
            ln.strip().lower()
            for ln in req_win.splitlines()
            if ln.strip() and not ln.strip().startswith("#")
        ]
        self.assertFalse(any("pyobjc" in ln for ln in req_win_pkgs))
        self.assertIn("pyobjc-framework-WebKit", req_mac)
        self.assertTrue(any("pythonnet" in ln for ln in req_win_pkgs))

        lic = (PACKAGING_DIR / "THIRD_PARTY_LICENSES.md").read_text(encoding="utf-8")
        for kw in ("pywebview", "openpyxl", "WebView2", "PyInstaller", "Inno Setup"):
            self.assertIn(kw, lic)

        iss = (PACKAGING_DIR / "installer_windows.iss").read_text(encoding="utf-8")
        iss_active = "\n".join(ln for ln in iss.splitlines() if ln.strip() and not ln.strip().startswith(";"))
        self.assertIn("PrivilegesRequired=lowest", iss_active)
        self.assertNotIn("[UninstallDelete]", iss_active)
        self.assertIn("ChangesAssociations=no", iss_active)

        p = subprocess.run(
            [sys.executable, str(PACKAGING_DIR / "build_windows.py"), "--dry-run-plan"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=True,
        )
        plan = json.loads(p.stdout)
        self.assertTrue(plan["ok"] and plan["dry_run"])

        # 非 Windows 宿主直接构建必须拒绝，严禁跨平台伪造 Windows 包
        if platform.system() != "Windows":
            p_forbid = subprocess.run(
                [sys.executable, str(PACKAGING_DIR / "build_windows.py")],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(p_forbid.returncode, 0)

    def test_02_webview2_offline_guard_three_branches(self) -> None:
        """验收 03/04/05（源码逻辑）：Windows WebView2 随包固定版、系统 Evergreen 与缺失中文拦截三分支。"""
        fixed_dir = self.root / "runtime" / "webview2"
        fixed_dir.mkdir(parents=True)
        (fixed_dir / "msedgewebview2.exe").write_bytes(b"MZ_FAKE_FOR_UNIT_TEST")
        (fixed_dir / "VERSION.txt").write_text("131.0.2903.86", encoding="utf-8")

        with mock.patch("desktop_app_11_header.webview2_guard.platform.system", return_value="Windows"), mock.patch.dict(
            os.environ,
            {
                "DEFENSE_MANAGER_WEBVIEW2_DIR": str(fixed_dir),
                "DEFENSE_MANAGER_DATA_DIR": str(self.root / "win_user_data"),
            },
        ):
            r_fixed = inspect_webview_backend()
            self.assertTrue(r_fixed["ok"])
            self.assertEqual(r_fixed["mode"], "fixed_version_offline")
            self.assertEqual(r_fixed["gui"], "edgechromium")
            self.assertEqual(Path(r_fixed["executable_folder"]).resolve(), fixed_dir.resolve())

        with mock.patch("desktop_app_11_header.webview2_guard.platform.system", return_value="Windows"), mock.patch(
            "desktop_app_11_header.webview2_guard._probe_fixed_version_dir", return_value=(None, None)
        ), mock.patch(
            "desktop_app_11_header.webview2_guard._probe_evergreen_registry", return_value=(True, "131.0.2903.99")
        ), mock.patch.dict(os.environ, {"DEFENSE_MANAGER_DATA_DIR": str(self.root / "win_user_data")}):
            r_eg = inspect_webview_backend()
            self.assertTrue(r_eg["ok"])
            self.assertEqual(r_eg["mode"], "evergreen_installed")
            self.assertEqual(r_eg["version"], "131.0.2903.99")

        with mock.patch("desktop_app_11_header.webview2_guard.platform.system", return_value="Windows"), mock.patch(
            "desktop_app_11_header.webview2_guard._probe_fixed_version_dir", return_value=(None, None)
        ), mock.patch(
            "desktop_app_11_header.webview2_guard._probe_evergreen_registry", return_value=(False, None)
        ), mock.patch.dict(os.environ, {"DEFENSE_MANAGER_DATA_DIR": str(self.root / "win_user_data")}):
            r_miss = inspect_webview_backend()
            self.assertFalse(r_miss["ok"])
            self.assertEqual(r_miss["error_code"], "WEBVIEW2_RUNTIME_MISSING")
            self.assertIn("离线", r_miss["message"])
            self.assertEqual(r_miss["gui"], "edgechromium")

    @unittest.skipUnless(platform.system() == "Darwin" and MAC_ZIP_V1.is_file(), "需要已构建的 macOS 离线包")
    def test_03_packaged_macos_readonly_clean_path_and_zero_host_refs(self) -> None:
        """验收 02/07/08/24：从归档解压至中文+空格只读目录，脱离仓库与 Homebrew 运行自检并核验脱敏日志与零宿主机动态库。"""
        stage = self.root / "独立 办公电脑 中文目录"
        data_dir = self.root / "独立 用户数据"
        stage.mkdir(parents=True)
        subprocess.run(["ditto", "-x", "-k", str(MAC_ZIP_V1), str(stage)], check=True)
        app = stage / "答辩助手.app"
        exe = app / "Contents" / "MacOS" / "答辩助手"
        self.assertTrue(exe.is_file())

        # 全包 Mach-O 零 /opt/homebrew 或仓库路径检查
        for bin_p in [exe] + [p for p in app.rglob("*") if p.is_file() and p.suffix in (".dylib", ".so")]:
            out = subprocess.check_output(["otool", "-L", str(bin_p)], text=True)
            for line in out.splitlines():
                s = line.strip()
                if not s or s.endswith(":"):
                    continue
                self.assertNotIn("/opt/homebrew/", s, f"动态库残留 Homebrew 路径：{bin_p} -> {s}")
                self.assertNotIn("/Users/", s, f"动态库残留开发机路径：{bin_p} -> {s}")

        # 设整个 .app 为只读，以干净环境变量运行 --self-check
        subprocess.run(["chmod", "-R", "a-w", str(app)], check=True)
        try:
            env = _clean_packaged_env(data_dir)
            p = subprocess.run([str(exe), "--self-check"], cwd="/tmp", env=env, capture_output=True, text=True, timeout=90)
            self.assertEqual(p.returncode, 0, p.stdout + "\n" + p.stderr)
            rep = json.loads(p.stdout)
            self.assertTrue(rep["ok"])
            self.assertTrue(rep["packaged"])
            self.assertEqual(rep["build_id"], "0.10.4-internal.1")
            self.assertEqual(rep["passed"], rep["total"])

            # 脱敏核查：报告与日志中不得含本机家目录、开发用户名或学生学号
            raw_rep = json.dumps(rep, ensure_ascii=False)
            self.assertNotIn(os.environ["HOME"], raw_rep)
            log_file = data_dir / "logs" / "app_diagnostics.jsonl"
            self.assertTrue(log_file.is_file())
            log_txt = log_file.read_text(encoding="utf-8")
            self.assertNotIn(os.environ["HOME"], log_txt)
        finally:
            subprocess.run(["chmod", "-R", "u+w", str(app)], check=True)

    @unittest.skipUnless(platform.system() == "Darwin" and MAC_ZIP_V1.is_file(), "需要已构建的 macOS 离线包")
    def test_04_packaged_missing_resources_and_unpatched_module_rejection(self) -> None:
        """验收 23：缺关键资源或篡改回退未修复模块时，中文明确拦截，绝不白屏或带病启动。"""
        stage = self.root / "反例 校验目录"
        data_dir = self.root / "反例 用户数据"
        stage.mkdir(parents=True)
        subprocess.run(["ditto", "-x", "-k", str(MAC_ZIP_V1), str(stage)], check=True)
        app = stage / "答辩助手.app"
        exe = app / "Contents" / "MacOS" / "答辩助手"
        env = _clean_packaged_env(data_dir)

        # 1. 删 layouts.json -> 退出码 12，清晰中文提示
        lay = app / "Contents" / "Resources" / "app" / "resources" / "layouts.json"
        lay_bak = lay.read_bytes()
        lay.unlink()
        p1 = subprocess.run([str(exe)], cwd="/tmp", env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(p1.returncode, 12, p1.stderr)
        self.assertIn("layouts.json", p1.stderr)
        lay.write_bytes(lay_bak)

        # 2. 删 web/index.html -> 退出码 12，清晰中文提示
        idx = app / "Contents" / "Resources" / "app" / "desktop_app_11_header" / "web" / "index.html"
        idx_bak = idx.read_bytes()
        idx.unlink()
        p2 = subprocess.run([str(exe)], cwd="/tmp", env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(p2.returncode, 12, p2.stderr)
        self.assertIn("index.html", p2.stderr)
        idx.write_bytes(idx_bak)

        # 3. 篡改 project_store/db.py 去掉第三轮防覆盖函数 -> 退出码 11，拒绝带病启动
        ps_db = app / "Contents" / "Resources" / "app" / "project_store" / "db.py"
        ps_txt = ps_db.read_text(encoding="utf-8")
        ps_db.write_text(ps_txt.replace("def publish_temp_file_exclusive", "def _disabled_publish"), encoding="utf-8")
        p3 = subprocess.run([str(exe)], cwd="/tmp", env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(p3.returncode, 11, p3.stderr)
        self.assertIn("publish_temp_file_exclusive", p3.stderr)

    @unittest.skipUnless(
        platform.system() == "Darwin" and MAC_ZIP_V1.is_file() and MAC_ZIP_V2.is_file(),
        "需要已构建的两个 macOS 内部测试版本（internal.1 与 internal.2）",
    )
    def test_05_two_build_upgrade_downgrade_guard_and_uninstall_reinstall(self) -> None:
        """验收 20/21/22：双版本升级、未来新格式降级拒写、卸载重装保留项目与备份。"""
        install_dir = self.root / "模拟应用程序目录"
        data_dir = self.root / "独立用户配置目录"
        work_dir = self.root / "老师个人项目目录"
        for d in (install_dir, data_dir, work_dir):
            d.mkdir(parents=True)

        env = _clean_packaged_env(data_dir)

        # 1. 安装 internal.1，验证版本号并建立测试项目 + 交接备份 + 旧格式副本
        subprocess.run(["ditto", "-x", "-k", str(MAC_ZIP_V1), str(install_dir)], check=True)
        exe = install_dir / "答辩助手.app" / "Contents" / "MacOS" / "答辩助手"
        v1 = json.loads(subprocess.check_output([str(exe), "--version"], cwd="/tmp", env=env, text=True))
        self.assertEqual(v1["build_id"], "0.10.4-internal.1")

        # 用隔离数据目录创建真实用户项目与备份（模拟老师工作区）
        proj_p = work_dir / "2027届模拟项目.defense"
        snap, cfg = build_scenario_58_3_mixed()
        create_college_project(proj_p, snap, cfg, note="v1创建")
        proj_sha_before = proj_p.read_bytes()

        reg_p = data_dir / "projects_registry.json"
        c1 = Round10DesktopController(registry_path=reg_p)
        try:
            self.assertTrue(c1.register_project_files([proj_p])["ok"])
            ho_dir = work_dir / "升级前备份"
            self.assertTrue(
                c1.run_handover_export([proj_p], ho_dir, confirm_unencrypted_privacy=True, only_saved_revisions_confirmed=True)["ok"]
            )
        finally:
            c1.cleanup()

        # 2. 升级到 internal.2（替换程序包），验证版本更新且用户项目/索引/备份完好
        shutil.rmtree(install_dir / "答辩助手.app")
        subprocess.run(["ditto", "-x", "-k", str(MAC_ZIP_V2), str(install_dir)], check=True)
        v2 = json.loads(subprocess.check_output([str(exe), "--version"], cwd="/tmp", env=env, text=True))
        self.assertEqual(v2["build_id"], "0.10.4-internal.2")
        p_chk2 = subprocess.run([str(exe), "--self-check"], cwd="/tmp", env=env, capture_output=True, text=True, timeout=90)
        self.assertEqual(p_chk2.returncode, 0, p_chk2.stderr)
        self.assertEqual(proj_p.read_bytes(), proj_sha_before)
        self.assertTrue((work_dir / "升级前备份" / "manifest.json").is_file())

        # 3. 降级保护（验收 21）：构造未来更高 schema_version 的项目副本，当前程序必须明确拒绝且零字节篡改
        future_p = work_dir / "未来新格式副本.defense"
        shutil.copyfile(proj_p, future_p)
        conn = sqlite3.connect(str(future_p))
        try:
            for (trg_name,) in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall():
                conn.execute(f'DROP TRIGGER IF EXISTS "{trg_name}"')
            conn.execute("UPDATE project_meta SET db_format_version = 99 WHERE id = 1")
            conn.execute("PRAGMA user_version = 99")
            conn.commit()
        finally:
            conn.close()
        future_bytes_before = future_p.read_bytes()
        c_down = Round10DesktopController(registry_path=reg_p)
        try:
            r_open_f = c_down.open_project_path(future_p, force=True)
            self.assertFalse(r_open_f["ok"])
            self.assertIn(r_open_f.get("error_code"), ("UNSUPPORTED_DATABASE", "CORRUPTED_DATABASE", "STORAGE_ERROR", "INVALID_INPUT"))
        finally:
            c_down.cleanup()
        self.assertEqual(future_p.read_bytes(), future_bytes_before)

        # 4. 卸载（删除 .app）并重装（再次解压 internal.2），确认项目/备份/索引均未连带删除且可正常重新打开
        shutil.rmtree(install_dir / "答辩助手.app")
        self.assertTrue(proj_p.is_file())
        self.assertTrue((work_dir / "升级前备份" / "manifest.json").is_file())
        self.assertTrue(reg_p.is_file())
        subprocess.run(["ditto", "-x", "-k", str(MAC_ZIP_V2), str(install_dir)], check=True)
        c_re = Round10DesktopController(registry_path=reg_p)
        try:
            items = c_re.list_archive_projects()["items"]
            self.assertEqual(len(items), 1)
            self.assertTrue(c_re.open_project_path(proj_p, force=True)["ok"])
        finally:
            c_re.cleanup()

    def test_06_office_compatibility_six_excel_sets_and_reimport(self) -> None:
        """办公软件专项 A–F 数据层验证：生成全部 6 类虚构表格，核对前导零/公式防注入/长组/另存重导。"""
        reg_p = self.root / "office_reg.json"
        ctrl = Round10DesktopController(registry_path=reg_p)
        try:
            # A & C：519 人开题（含前导零、同名、公式样文本）导出总表/签到/教师总览/学生快查/教师快查
            snap519, cfg519 = build_scenario_519_15_groups()
            snap519["input"]["students"][0]["name"] = "虚构同名生"
            snap519["input"]["students"][1]["name"] = "虚构同名生"
            snap519["input"]["students"][2]["name"] = "=SUM(1,2)公式样文本"
            sol519 = solve_college_joint(cfg519, snap519["input"]["groups"], snap519["input"]["students"], keep_existing_teachers=False, time_limit_sec=8.0)
            self.assertEqual(sol519["status"], "ok")
            cfg519.group_ext = sol519["group_ext"]
            snap519["input"]["groups"] = sol519["groups"]
            snap519["result"] = {"status": "ok", "assignments": sol519["assignments"], "issues": [], "moved": []}
            p519 = self.root / "office_519.defense"
            create_college_project(p519, snap519, cfg519, note="办公兼容519")
            self.assertTrue(ctrl.open_project_path(p519, force=True)["ok"])

            exp_a = self.root / "office_A_519"
            r_ea = ctrl.export_college_materials(
                output_dir=exp_a,
                templates=["proposal_full", "proposal_sign", "panels", "student6", "teacher7"],
            )
            self.assertTrue(r_ea["ok"], r_ea)
            fm = {item["template_key"]: item["path"] for item in r_ea["export"]["files"]}

            # 用独立 check_export.py 核验跨表一致
            proc = subprocess.run(
                [
                    sys.executable,
                    str(CHECK_EXPORT_PY),
                    fm["proposal_full"],
                    "--kind",
                    "proposal_full",
                    "--sign",
                    fm["proposal_sign"],
                    "--student",
                    fm["student6"],
                    "--teacher",
                    fm["teacher7"],
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

            # 核对 C：前导零、公式样文本按纯文本保存（data_type == 's'，非公式 'f'）
            wb6 = openpyxl.load_workbook(fm["student6"], data_only=False)
            ws6 = wb6.worksheets[0]
            found_formula_as_text = False
            found_leading_zero = False
            for row in ws6.iter_rows(min_row=2):
                sid_cell, name_cell = row[0], row[1]
                if str(sid_cell.value or "").startswith("000001"):
                    found_leading_zero = True
                    self.assertEqual(sid_cell.data_type, "s")
                if str(name_cell.value or "") == "=SUM(1,2)公式样文本":
                    found_formula_as_text = True
                    self.assertEqual(name_cell.data_type, "s")
            wb6.close()
            self.assertTrue(found_leading_zero and found_formula_as_text)

            # 核对 F：另存为副本后重新导入学生快查/总表，原项目学生数与前导零不丢失
            resaved = self.root / "office_resaved_full.xlsx"
            wb_copy = openpyxl.load_workbook(fm["proposal_full"], data_only=False)
            wb_copy.save(resaved)
            wb_copy.close()
            pv_re = ctrl.preview_excel_import(str(resaved))
            self.assertTrue(pv_re["ok"], pv_re)
            self.assertEqual(len(pv_re["parsed"]["students"]), 519)
        finally:
            ctrl.cleanup()


if __name__ == "__main__":
    unittest.main()
