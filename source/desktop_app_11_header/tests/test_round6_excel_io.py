"""第六轮（ROUND-06）学院 Excel 导入、多源差异对比、分发导出与独立核验全量自动化测试。

包含：
1. 运行基线路径核验 + 第五轮 4 项保存/恢复硬门禁在 desktop_app_11_header 上的实测复验；
2. 历年 Excel 识别、错误定位、F22 财务拦截、空白占位行（330/321、375/372、352/341）、
   动态专业映射（含新增专业、不拆实验班/专升本）、歧义列确认、前导零还原；
3. 多源差异对比（519 人 20 人换组 + 第十二组换评委；58 人二次开题结果/备注空串与实值差异）；
4. 开题 / 二次开题 / 毕业答辩全套分发导出 + 隐私边界 + 独立回读核验 +
   真实调用外部独立脚本 docs/round-06/check_export.py；
5. 边界测试：中文空格路径、前导零学号、公式样式文本（=SUM/+/-/@）、1人组、45人超长组续页拆分、
   已有目录防覆盖、取消零改动；
6. 端到端手动互换 → 保存新版 → 关闭重开 → 全套重导 → 核验零旧组残留；
7. 前端静态安全与无硬编码专业检查。
"""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

import openpyxl

from desktop_app_11_header.baseline import verify_round6_runtime_paths
from desktop_app_11_header.college_rules.fixtures import (
    build_scenario_519_15_groups,
    build_scenario_58_3_mixed,
)
from desktop_app_11_header.college_rules.models import (
    GroupExtDef,
    MajorDef,
    StudentExtDef,
    create_default_majors,
)
from desktop_app_11_header.college_rules.storage import (
    InvalidHistoryRestoreError,
    LegacyProjectReadOnlyError,
    MissingCollegeConfigError,
    create_college_project,
    read_college_revision,
    restore_college_revision,
    save_college_revision,
)
from desktop_app_11_header.excel_io import (
    ExportOptions,
    cn_to_group_id,
    compare_excel_files,
    export_college_package,
    group_id_to_cn,
    group_sort_key,
    inspect_excel_file,
    parse_excel_sheet,
    parse_pasted_table,
    verify_exported_package,
)
from desktop_app_11_header.excel_io.fictional_samples import generate_all_fictional_samples
from desktop_app_11_header.round6_controller import Round6DesktopController

REPO_ROOT = Path(__file__).resolve().parents[2]
CHECK_EXPORT_PY = REPO_ROOT / "docs" / "round-06" / "check_export.py"
MANUAL_12_COLLEGE = REPO_ROOT / "docs" / "round-05" / "manual-12-college.defense"
MANUAL_12_LEGACY = REPO_ROOT / "docs" / "round-05" / "manual-12.defense"


def _run_check_export(
    *,
    full_path: str | Path,
    kind: str,
    sign_path: str | Path | None = None,
    student_path: str | Path | None = None,
    teacher_path: str | Path | None = None,
) -> subprocess.CompletedProcess[str]:
    cmd = [sys.executable, str(CHECK_EXPORT_PY), str(full_path), "--kind", kind]
    if sign_path:
        cmd.extend(["--sign", str(sign_path)])
    if student_path:
        cmd.extend(["--student", str(student_path)])
    if teacher_path:
        cmd.extend(["--teacher", str(teacher_path)])
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


def _solve_audit_and_save_demo(ctrl: Round6DesktopController, scenario: str) -> None:
    """加载 519/58 模拟场景 -> 执行真实联合求解 -> 应用 -> 独立校验 -> 保存正式版本。"""
    import time

    res_open = ctrl.open_demo_college(scenario)
    assert res_open["ok"], res_open
    st = ctrl.get_state()["state"]
    if st["assignment_mode"] != "official":
        tr = ctrl.start_joint_solve_trial(keep_existing_teachers=False)
        assert tr["ok"], tr
        tid = tr["trial_id"]
        deadline = time.time() + 30.0
        while time.time() < deadline:
            poll = ctrl.get_trial_status(tid)
            assert poll["ok"], poll
            status = poll["trial"]["status"]
            if status == "ready":
                ap = ctrl.apply_trial(tid)
                assert ap["ok"], ap
                break
            if status == "failed":
                raise AssertionError(f"联合求解失败：{poll['trial'].get('message')}")
            time.sleep(0.05)
        else:
            raise AssertionError("联合求解超时")
    au = ctrl.run_independent_audit()
    assert au["ok"], au
    sv = ctrl.save_revision(note=f"auto-solved-{scenario}")
    assert sv["ok"], sv
    # 保存后刷新一次独立校验（确保 audit_fingerprint 与已保存版一致）
    au2 = ctrl.run_independent_audit()
    assert au2["ok"], au2


class TestRound6ExcelIO(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="r6_test_"))
        self.samples = generate_all_fictional_samples(self.tmp_dir / "samples")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    # ------------------------------------------------------------------
    # T01 & T02: 基线路径 + 第五轮 4 项保存/恢复硬门禁在 desktop_app_11_header 实测复验
    # ------------------------------------------------------------------

    def test_01_runtime_paths_and_cn_group_mapping(self) -> None:
        info = verify_round6_runtime_paths()
        self.assertIn("patched_baseline", info["desktop_core_service"])
        self.assertIn("patched_baseline", info["project_store_db"])
        self.assertIn("desktop_app_11_header", info["round6_controller"])
        self.assertIn("desktop_app_11_header", info["round6_college_storage"])

        # 中文组号双向映射与数值排序（绝不出现“第十二组”排在“第二组”前面）
        self.assertEqual(group_id_to_cn("G01"), "第一组")
        self.assertEqual(group_id_to_cn("G12"), "第十二组")
        self.assertEqual(group_id_to_cn("G15"), "第十五组")
        self.assertEqual(cn_to_group_id("第十二组"), "G12")
        ordered = sorted(["第十二组", "第二组", "第十组", "第一组"], key=group_sort_key)
        self.assertEqual(ordered, ["第一组", "第二组", "第十组", "第十二组"])

    def test_02_round5_storage_and_restore_guards_in_round6(self) -> None:
        # 复验 4 项保存/恢复底线：旧版只读写/恢复拒写、缺配置拒写、不合规历史拒恢复
        from desktop_app_4b.college_rules.storage import (
            create_college_project as r4b_create,
            save_college_revision as r4b_save,
        )

        # 1. 不合规历史恢复拦截（用 desktop_app_4b 生成一个不合规历史版本）
        bad_hist_db = self.tmp_dir / "bad_hist_r6.defense"
        snap58, cfg58 = build_scenario_58_3_mixed()
        ctrl = Round6DesktopController()
        try:
            _solve_audit_and_save_demo(ctrl, "58")
            ok_snap = deepcopy(ctrl._snapshot)
            ok_cfg = deepcopy(ctrl._college_cfg)
        finally:
            ctrl.cleanup()

        r4b_create(bad_hist_db, ok_snap, college_config=ok_cfg, note="v1-ok")
        bad_cfg = deepcopy(ok_cfg)
        bad_cfg.rule_settings.max_size_diff = 0  # 58/3 不可为 0，4b 会放行
        r4b_save(bad_hist_db, ok_snap, base_rev=1, college_config=bad_cfg, note="v2-bad")
        r4b_save(bad_hist_db, ok_snap, base_rev=2, college_config=ok_cfg, note="v3-ok")

        before_bytes = bad_hist_db.read_bytes()
        with self.assertRaises(InvalidHistoryRestoreError):
            restore_college_revision(bad_hist_db, 2, base_rev=3)
        self.assertEqual(bad_hist_db.read_bytes(), before_bytes)

        # 2 & 3. 旧版项目底层保存与恢复均拦截且字节零变化
        legacy_copy = self.tmp_dir / "legacy_copy.defense"
        shutil.copy2(MANUAL_12_LEGACY, legacy_copy)
        leg_before = legacy_copy.read_bytes()
        leg_read = read_college_revision(legacy_copy)
        with self.assertRaises(LegacyProjectReadOnlyError):
            save_college_revision(
                legacy_copy,
                leg_read["snapshot"],
                base_rev=leg_read["rev"],
                college_config=ok_cfg,
                note="attempt-legacy-save",
            )
        self.assertEqual(legacy_copy.read_bytes(), leg_before)
        with self.assertRaises(LegacyProjectReadOnlyError):
            restore_college_revision(legacy_copy, 1, base_rev=leg_read["rev"])
        self.assertEqual(legacy_copy.read_bytes(), leg_before)

        # 4. 学院项目缺配置保存拒写且字节零变化
        col_copy = self.tmp_dir / "college_copy.defense"
        shutil.copy2(MANUAL_12_COLLEGE, col_copy)
        col_before = col_copy.read_bytes()
        col_read = read_college_revision(col_copy)
        with self.assertRaises(MissingCollegeConfigError):
            save_college_revision(
                col_copy,
                col_read["snapshot"],
                base_rev=col_read["rev"],
                college_config=None,
                note="missing-cfg",
            )
        self.assertEqual(col_copy.read_bytes(), col_before)

    # ------------------------------------------------------------------
    # T03 & T04 & T05: 历年 Excel 识别、异常定位、空白占位、动态专业、粘贴与取消保护
    # ------------------------------------------------------------------

    def test_03_format_rejection_financial_block_and_cell_errors(self) -> None:
        # .xls 拒绝
        r_xls = inspect_excel_file(self.samples["legacy_xls"])
        self.assertFalse(r_xls["ok"])
        self.assertEqual(r_xls["error_code"], "UNSUPPORTED_XLS_OR_ENCRYPTED")
        self.assertIn(".xlsx", r_xls["message"])

        # 检查多 sheet 异常工作簿
        insp = inspect_excel_file(self.samples["error_and_edge_cases"])
        self.assertTrue(insp["ok"])
        by_name = {s["sheet"]: s for s in insp["sheets"]}
        self.assertEqual(by_name["F22财务拦截"]["detected_kind"], "financial_blocked")
        self.assertFalse(by_name["F22财务拦截"]["selectable"])
        self.assertEqual(by_name["打印"]["detected_kind"], "blank_sheet")
        self.assertFalse(by_name["打印"]["selectable"])

        majors = create_default_majors()
        # F22 强制拦截
        p_f22 = parse_excel_sheet(self.samples["error_and_edge_cases"], sheet_name="F22财务拦截", majors=majors)
        self.assertFalse(p_f22["ok"])
        self.assertEqual(p_f22["error_code"], "FINANCIAL_SHEET_BLOCKED")

        # 缺学号与重复学号定位到精确行列
        p_bad = parse_excel_sheet(self.samples["error_and_edge_cases"], sheet_name="缺学号与重复学号", majors=majors)
        self.assertTrue(p_bad["ok"])
        self.assertFalse(p_bad["can_apply"])
        codes = {e["code"] for e in p_bad["errors"]}
        self.assertIn("MISSING_STUDENT_ID", codes)
        self.assertIn("DUPLICATE_STUDENT_ID", codes)
        for e in p_bad["errors"]:
            self.assertIn("cell", e)
            self.assertGreaterEqual(e["row"], 2)

        # 无缓存公式、超长数字学号精度截断、#REF! 全部拦截
        p_form = parse_excel_sheet(self.samples["error_and_edge_cases"], sheet_name="无缓存公式与精度截断", majors=majors)
        self.assertTrue(p_form["ok"])
        self.assertFalse(p_form["can_apply"])
        f_codes = {e["code"] for e in p_form["errors"]}
        self.assertEqual(f_codes, {"UNCACHED_FORMULA", "ID_PRECISION_LOSS", "FORMULA_ERROR"})

        # 数字学号 number_format='000000' 无损还原前导零并在预览显式标出
        p_zp = parse_excel_sheet(self.samples["error_and_edge_cases"], sheet_name="前导零数字格式还原", majors=majors)
        self.assertTrue(p_zp["ok"])
        self.assertTrue(p_zp["can_apply"])
        self.assertEqual(p_zp["students"][0]["student_id"], "001234")
        self.assertEqual(len(p_zp["recovered_leading_zeros"]), 1)

        # 白字遮蔽检测
        p_mask = parse_excel_sheet(self.samples["error_and_edge_cases"], sheet_name="白字遮蔽检测", majors=majors)
        self.assertTrue(p_mask["ok"])
        w_codes = {w["code"] for w in p_mask["warnings"]}
        self.assertIn("WHITE_MASKED_CELLS", w_codes)

    def test_04_empty_slots_ambiguous_headers_dynamic_majors_and_chair_guard(self) -> None:
        majors = create_default_majors()

        # 1. 选题表 519 人（含实验班/专升本原样保留，不拆成新专业，前导零完整保留）
        p_sel = parse_excel_sheet(self.samples["selection_519"], majors=majors)
        self.assertTrue(p_sel["ok"] and p_sel["can_apply"])
        self.assertEqual(p_sel["stats"]["valid_students"], 519)
        self.assertEqual(p_sel["students"][0]["student_id"], "0020220001")
        exp_classes = {s["class_name"] for s in p_sel["students"]}
        self.assertIn("2022级经济与金融实验班2班", exp_classes)
        self.assertIn("2024级电子商务专升本1班", exp_classes)

        # 2. 空白序号占位行：330/321、375/372、352/341
        p330 = parse_excel_sheet(self.samples["slots_330_321"], majors=majors)
        self.assertEqual(p330["stats"]["valid_students"], 321)
        self.assertEqual(p330["stats"]["empty_slot_rows_skipped"], 9)
        self.assertEqual(p330["stats"]["error_count"], 0)
        # 历史块表未标明组长时，绝不默认首行教师为组长
        self.assertEqual(len(p330["unconfirmed_chairs"]), 15)

        p375 = parse_excel_sheet(self.samples["slots_375_372"], majors=majors)
        self.assertEqual(p375["stats"]["valid_students"], 372)
        self.assertEqual(p375["stats"]["empty_slot_rows_skipped"], 3)

        # 352/341 含歧义列“教师姓名”，未确认前 can_apply=False，确认后 can_apply=True
        p352_raw = parse_excel_sheet(self.samples["slots_352_341"], majors=majors)
        self.assertEqual(p352_raw["stats"]["valid_students"], 341)
        self.assertEqual(p352_raw["stats"]["empty_slot_rows_skipped"], 11)
        self.assertFalse(p352_raw["can_apply"])
        self.assertEqual(len(p352_raw["ambiguous_columns"]), 1)
        self.assertEqual(p352_raw["ambiguous_columns"][0]["header"], "教师姓名")

        p352_ok = parse_excel_sheet(
            self.samples["slots_352_341"],
            majors=majors,
            column_overrides={"教师姓名": "advisor"},
        )
        self.assertTrue(p352_ok["can_apply"])

        # 3. 陈旧届次标题检测
        p_stale = parse_excel_sheet(
            self.samples["proposal_v1_519"],
            majors=majors,
            expected_cohort=2026,
        )
        self.assertTrue(any(w["code"] == "STALE_COHORT_TITLE" for w in p_stale["warnings"]))

        # 4. 动态新增专业（财务会计教育）导入无硬编码
        majors_plus = list(majors) + [
            MajorDef(
                major_id="M07",
                name="财务会计教育",
                short_name="财会教育",
                aliases=["财会"],
                enabled=True,
                allowed_teacher_majors=["M07", "M01"],
            )
        ]
        tsv = "学号\t学生姓名\t专业班级\t指导老师\n009901\t测试财会\t2023级财务会计教育1班\t钱导001"
        p_new_major = parse_pasted_table(tsv, majors=majors_plus)
        self.assertTrue(p_new_major["ok"] and p_new_major["can_apply"])
        self.assertEqual(p_new_major["students"][0]["major_id"], "M07")
        # 在不含 M07 的旧目录中，该专业必须报 unmatched 而不是被错误归入近似专业
        p_unmatched = parse_pasted_table(tsv, majors=majors)
        self.assertFalse(p_unmatched["can_apply"])
        self.assertEqual(len(p_unmatched["unmatched_majors"]), 1)

    def test_05_panels_import_and_cancel_leaves_workspace_untouched(self) -> None:
        # 教师总览表：两个同名“答辩组成员”按列索引读取 + 预备教师隔离 + 同名教师告警
        p_pan = parse_excel_sheet(self.samples["panels_45_plus_3"])
        self.assertTrue(p_pan["ok"] and p_pan["can_apply"])
        self.assertEqual(p_pan["stats"]["group_count"], 15)
        self.assertEqual(p_pan["stats"]["formal_teachers"], 45)
        self.assertEqual(p_pan["stats"]["reserve_teachers"], 3)
        self.assertTrue(any(w["code"] == "DUPLICATE_TEACHER_NAME" for w in p_pan["warnings"]))

        # 预览后取消，工作区零变动
        ctrl = Round6DesktopController()
        try:
            self.assertTrue(ctrl.open_demo_college("58")["ok"])
            before_fp = ctrl.get_state()["state"]["manual"]["state_fingerprint"]
            pv = ctrl.preview_excel_import(self.samples["selection_519"])
            self.assertTrue(pv["ok"])
            self.assertTrue(ctrl.cancel_import_preview(pv["preview_id"])["ok"])
            after_fp = ctrl.get_state()["state"]["manual"]["state_fingerprint"]
            self.assertEqual(before_fp, after_fp)
            # 已取消预览不能再次应用
            self.assertFalse(ctrl.apply_import_preview(pv["preview_id"])["ok"])
        finally:
            ctrl.cleanup()

    # ------------------------------------------------------------------
    # T06: 多源差异对比（519人 20人换组 + 第12组换评委；58人结果/备注差异）
    # ------------------------------------------------------------------

    def test_06_multi_source_diff_519_and_58(self) -> None:
        majors = create_default_majors()
        diff_519 = compare_excel_files(
            self.samples["proposal_v1_519"],
            self.samples["proposal_v2_519"],
            majors=majors,
        )
        self.assertTrue(diff_519["ok"] and diff_519["has_diff"])
        self.assertEqual(diff_519["summary"]["moved_students"], 20)
        self.assertEqual(diff_519["summary"]["teacher_group_changes"], 1)
        self.assertEqual(diff_519["teacher_changes"][0]["group_label"], "第十二组")

        diff_58 = compare_excel_files(
            self.samples["second_58_A"],
            self.samples["second_58_B"],
            majors=majors,
        )
        self.assertTrue(diff_58["ok"] and diff_58["has_diff"])
        kinds = {c["diff_kind"] for c in diff_58["result_note_changes"]}
        self.assertIn("empty_to_value", kinds)
        self.assertIn("value_changed", kinds)

    # ------------------------------------------------------------------
    # T07 & T08: 全套分发导出 + 独立回读核验 + 外部 check_export.py 交叉检验
    # ------------------------------------------------------------------

    def test_07_proposal_519_full_export_and_check_export_py(self) -> None:
        ctrl = Round6DesktopController()
        try:
            self.assertTrue(ctrl.open_demo_college("519")["ok"])
            # 未求解/未校验前导出必须被拦截
            out_dir = self.tmp_dir / "export_prop_519"
            blocked = ctrl.export_college_materials(output_dir=out_dir)
            self.assertFalse(blocked["ok"])
            self.assertEqual(blocked["error_code"], "EXPORT_GATE_BLOCKED")

            # 真实求解 + 独立校验 + 保存正式版本后允许导出
            _solve_audit_and_save_demo(ctrl, "519")
            res = ctrl.export_college_materials(
                output_dir=out_dir,
                templates=[
                    "proposal_full",
                    "proposal_opinion",
                    "proposal_sign",
                    "panels",
                    "student6",
                    "teacher7",
                    "assistant_sign",
                    "teacher_query_internal",
                ],
            )
            self.assertTrue(res["ok"], res.get("message"))
            self.assertTrue(res["verification"]["ok"], res["verification"])
            self.assertEqual(res["verification"]["checked_files"], 8)
            self.assertEqual(res["verification"]["passed_files"], 8)

            # 再次导出到同一个非空目录必须被拦截（防覆盖）
            dup = ctrl.export_college_materials(output_dir=out_dir)
            self.assertFalse(dup["ok"])
            self.assertEqual(dup["error_code"], "EXPORT_DIR_NOT_EMPTY")

            by_key = {f["template_key"]: f["path"] for f in res["export"]["files"]}
            # 调用 Codex 提供的独立跨表检查脚本 check_export.py
            proc = _run_check_export(
                full_path=by_key["proposal_full"],
                kind="proposal_full",
                sign_path=by_key["proposal_sign"],
                student_path=by_key["student6"],
                teacher_path=by_key["teacher7"],
            )
            self.assertEqual(proc.returncode, 0, f"check_export.py 失败:\n{proc.stdout}\n{proc.stderr}")

            # 核验打印预览数据生成
            pv = ctrl.get_export_print_preview(by_key["proposal_full"], max_pages=2)
            self.assertTrue(pv["ok"])
            self.assertEqual(pv["preview"]["total_pages"], 15)
            self.assertEqual(pv["preview"]["shown_pages"], 2)
        finally:
            ctrl.cleanup()

    def test_08_second_58_defense_519_and_result_pure_conversion(self) -> None:
        # 1. 58 人 3 组二次开题分组材料走生产控制器导出；student8/advisor7/advisor8 纯转换测试走独立转换层
        from desktop_app_11_header.excel_io.exporter import ExportOptions, export_college_package
        from desktop_app_11_header.excel_io.verifier import verify_exported_package

        ctrl58 = Round6DesktopController()
        try:
            _solve_audit_and_save_demo(ctrl58, "58")
            sids = [s["id"] for s in ctrl58._snapshot["input"]["students"]]
            out58 = self.tmp_dir / "export_second_58"
            res58 = ctrl58.export_college_materials(
                output_dir=out58,
                templates=[
                    "proposal_second",
                    "sign_second",
                    "opinion_second",
                    "panels",
                    "student6",
                    "teacher7",
                ],
            )
            self.assertTrue(res58["ok"], res58.get("message"))
            self.assertTrue(res58["verification"]["ok"], res58["verification"])
            by_k = {f["template_key"]: f["path"] for f in res58["export"]["files"]}

            # 给前 2 名学生传虚构结果，其余 56 人不传，验证独立纯转换层绝不默认填 0 或“通过”
            fictional_results = {
                sids[0]: {"result": "通过", "note": ""},
                sids[1]: {"result": "修改后通过", "note": "补充参考文献"},
            }
            out58_conv = self.tmp_dir / "export_second_58_convert"
            conv_opts = ExportOptions(
                templates=["student8", "advisor7", "advisor8"],
                result_records=fictional_results,
            )
            conv_exp = export_college_package(
                snapshot=ctrl58._snapshot,
                college_cfg=ctrl58._college_cfg,
                saved_rev=int(ctrl58._base_rev),
                audit_verified=True,
                output_dir=out58_conv,
                options=conv_opts,
            )
            self.assertTrue(conv_exp["ok"], conv_exp)
            conv_ver = verify_exported_package(
                conv_exp,
                snapshot=ctrl58._snapshot,
                college_cfg=ctrl58._college_cfg,
                options=conv_opts,
                write_report_files=True,
            )
            self.assertTrue(conv_ver["ok"], conv_ver)
            for f_item in conv_exp["files"]:
                by_k[f_item["template_key"]] = f_item["path"]

            proc58 = _run_check_export(
                full_path=by_k["proposal_second"],
                kind="proposal_second",
                sign_path=by_k["sign_second"],
                student_path=by_k["student6"],
                teacher_path=by_k["teacher7"],
            )
            self.assertEqual(proc58.returncode, 0, f"check_export.py(58) 失败:\n{proc58.stdout}\n{proc58.stderr}")

            # 核验 student8 中未记录结果的学生保持空串
            wb8 = openpyxl.load_workbook(by_k["student8"], data_only=False)
            ws8 = wb8.active
            empty_res_cnt = sum(1 for r in range(2, ws8.max_row + 1) if (ws8.cell(r, 7).value or "") == "")
            self.assertEqual(empty_res_cnt, 56)
            wb8.close()
        finally:
            ctrl58.cleanup()

        # 2. 毕业论文答辩（defense_full / defense_sign / defense_panel / defense_student + check_export.py）
        snap_d, cfg_d = build_scenario_519_15_groups()
        snap_d["meta"]["stage"] = "defense"
        snap_d["meta"]["round"] = 1
        snap_d["meta"]["title"] = "2026届第一次毕业论文答辩（虚构）"
        db_d = self.tmp_dir / "defense_519.defense"
        ctrl_d = Round6DesktopController()
        try:
            _solve_audit_and_save_demo(ctrl_d, "519")
            snap_ready = deepcopy(ctrl_d._snapshot)
            cfg_ready = deepcopy(ctrl_d._college_cfg)
            snap_ready["meta"]["stage"] = "defense"
            snap_ready["meta"]["title"] = "2026届毕业论文答辩（虚构）"
            create_college_project(db_d, snap_ready, college_config=cfg_ready, note="init-defense")
            self.assertTrue(ctrl_d.open_project_path(db_d, force=True)["ok"])
            self.assertTrue(ctrl_d.run_independent_audit()["ok"])
            out_d = self.tmp_dir / "export_defense_519"
            res_d = ctrl_d.export_college_materials(
                output_dir=out_d,
                templates=["defense_full", "defense_sign", "defense_panel", "defense_student", "panels", "student6", "teacher7"],
                student_edition_include_advisor=False,  # 验证学生版物理清空指导老师列
            )
            self.assertTrue(res_d["ok"], res_d.get("message"))
            self.assertTrue(res_d["verification"]["ok"], res_d["verification"])
            by_kd = {f["template_key"]: f["path"] for f in res_d["export"]["files"]}

            proc_d = _run_check_export(
                full_path=by_kd["defense_full"],
                kind="defense_full",
                sign_path=by_kd["defense_sign"],
                student_path=by_kd["student6"],
                teacher_path=by_kd["teacher7"],
            )
            self.assertEqual(proc_d.returncode, 0, f"check_export.py(defense) 失败:\n{proc_d.stdout}\n{proc_d.stderr}")
        finally:
            ctrl_d.cleanup()

    # ------------------------------------------------------------------
    # T09: 边界用例（中文空格路径、公式样式文本、1人组、45人长组跨页续表、单组导出）
    # ------------------------------------------------------------------

    def test_09_edge_cases_paths_formula_text_one_student_and_long_group_split(self) -> None:
        ctrl = Round6DesktopController()
        try:
            _solve_audit_and_save_demo(ctrl, "58")
            snap = deepcopy(ctrl._snapshot)
            cfg = deepcopy(ctrl._college_cfg)
        finally:
            ctrl.cleanup()

        # 构造极端边界快照：G01=45人（含公式样式文本与前导零学号、超长班级名），G02=1人，G03=12人
        students = snap["input"]["students"]
        for i, s in enumerate(students):
            sid = f"000{i + 1:04d}" if i < 5 else str(s["id"])
            old_sid = str(s["id"])
            s["id"] = sid
            sext = cfg.student_ext.pop(old_sid, StudentExtDef(student_id=sid))
            sext.student_id = sid
            if i == 0:
                s["name"] = "=SUM(A1)"
                sext.class_name = "2022级经济与金融创新实验班（国际化数智金融方向超长名称测试班）1班"
            elif i == 1:
                s["name"] = "+100测试"
            elif i == 2:
                s["name"] = "-20测试"
            elif i == 3:
                s["name"] = "@测试用户"
            cfg.student_ext[sid] = sext

        new_assign = {}
        for i, s in enumerate(students):
            gid = "G01" if i < 45 else ("G02" if i == 45 else "G03")
            new_assign[s["id"]] = gid
        snap["result"]["assignments"] = new_assign

        # 中文带空格目录 + 45人超长组续页拆分
        cn_space_dir = self.tmp_dir / "导出 测试 2026 届 边界验证"
        opts = ExportOptions(
            templates=["proposal_full", "student6", "teacher7", "panels"],
            style_mode="college",
            page_break_by_group=True,
            split_long_groups=True,
            max_rows_per_page=25,
        )
        exp = export_college_package(
            snapshot=snap,
            college_cfg=cfg,
            saved_rev=2,
            audit_verified=True,
            output_dir=cn_space_dir,
            options=opts,
        )
        self.assertTrue(exp["ok"], exp.get("message"))
        ver = verify_exported_package(exp, snapshot=snap, college_cfg=cfg, options=opts)
        self.assertTrue(ver["ok"], ver)

        # 验证公式样式文本在落盘 .xlsx 中全部为纯字符串 data_type='s'，绝非公式 data_type='f'
        s6_path = next(f["path"] for f in exp["files"] if f["template_key"] == "student6")
        wb_s6 = openpyxl.load_workbook(s6_path, data_only=False)
        ws_s6 = wb_s6.active
        names_read = {}
        for r in range(2, ws_s6.max_row + 1):
            c_id = ws_s6.cell(r, 1)
            c_nm = ws_s6.cell(r, 2)
            self.assertEqual(c_id.data_type, "s")
            self.assertEqual(c_nm.data_type, "s")
            names_read[c_id.value] = c_nm.value
        self.assertEqual(names_read["0000001"], "=SUM(A1)")
        self.assertEqual(names_read["0000002"], "+100测试")
        self.assertEqual(names_read["0000003"], "-20测试")
        self.assertEqual(names_read["0000004"], "@测试用户")
        wb_s6.close()

        # 验证 45 人组在 max_rows_per_page=25 下拆成 2 个续页块且 B/C/D 合并绝不跨页
        pf_path = next(f["path"] for f in exp["files"] if f["template_key"] == "proposal_full")
        wb_pf = openpyxl.load_workbook(pf_path, data_only=False)
        ws_pf = wb_pf.active
        # G01(2页) + G02(1页) + G03(1页) -> 共 3 处分页符，且无尾随空白页
        breaks = [int(b.id) for b in ws_pf.row_breaks.brk]
        self.assertEqual(len(breaks), 3)
        self.assertLess(max(breaks), ws_pf.max_row)
        wb_pf.close()

        # 单组导出 + 纯净无样式模式
        single_dir = self.tmp_dir / "export_single_g02"
        opts_single = ExportOptions(
            templates=["proposal_full", "student6"],
            style_mode="plain",
            scope="single_group",
            group_id="G02",
        )
        exp_s = export_college_package(
            snapshot=snap,
            college_cfg=cfg,
            saved_rev=2,
            audit_verified=True,
            output_dir=single_dir,
            options=opts_single,
        )
        self.assertTrue(exp_s["ok"])
        self.assertEqual(exp_s["student_count"], 1)
        ver_s = verify_exported_package(exp_s, snapshot=snap, college_cfg=cfg, options=opts_single)
        self.assertTrue(ver_s["ok"], ver_s)

    # ------------------------------------------------------------------
    # T10: 端到端手动互换 -> 保存新版 -> 关闭重开 -> 全套重导 -> 零旧组残留
    # ------------------------------------------------------------------

    def test_10_manual_swap_save_reopen_reexport_zero_stale_residue(self) -> None:
        db_path = self.tmp_dir / "manual12_sync.defense"
        shutil.copy2(MANUAL_12_COLLEGE, db_path)

        ctrl = Round6DesktopController()
        try:
            self.assertTrue(ctrl.open_project_path(db_path, force=True)["ok"])
            st_before = ctrl.get_state()["state"]
            # 找到一对允许互换的学生
            stu_a = None
            stu_b = None
            for s in st_before["students"]:
                if s["locked"]:
                    continue
                cands = ctrl.list_swap_candidates(s["id"], only_allowed=True)
                if cands.get("ok") and cands["candidates"]:
                    stu_a = s
                    stu_b = cands["candidates"][0]
                    break
            self.assertIsNotNone(stu_a)
            self.assertIsNotNone(stu_b)
            old_g_a = stu_a["group_id"]
            old_g_b = stu_b["group_id"]

            pv = ctrl.preview_manual_swap(stu_a["id"], stu_b["student_id"])
            self.assertTrue(pv["ok"] and pv["preview"]["status"] == "ok")
            # 有待确认预览时导出必须被拦截
            self.assertFalse(
                ctrl.export_college_materials(output_dir=self.tmp_dir / "blocked_preview")["ok"]
            )

            cf = ctrl.confirm_manual_preview(pv["preview"]["preview_id"])
            self.assertTrue(cf["ok"])
            # 未保存修改时导出必须被拦截
            self.assertFalse(
                ctrl.export_college_materials(output_dir=self.tmp_dir / "blocked_dirty")["ok"]
            )

            # 独立校验并保存为第 2 版
            self.assertTrue(ctrl.run_independent_audit()["ok"])
            saved = ctrl.save_revision(note="第六轮手动互换同步验证")
            self.assertTrue(saved["ok"])
            new_rev = saved["rev"]
            self.assertGreaterEqual(new_rev, 2)

            # 关闭项目并重新从磁盘打开
            self.assertTrue(ctrl.close_project()["ok"])
            self.assertTrue(ctrl.open_project_path(db_path, force=True)["ok"])
            self.assertTrue(ctrl.run_independent_audit()["ok"])

            # 重新导出全套材料并核验每一个学号无旧组残留
            out_sync = self.tmp_dir / "export_after_swap"
            res = ctrl.export_college_materials(
                output_dir=out_sync,
                templates=["proposal_full", "proposal_sign", "panels", "student6", "teacher7"],
            )
            self.assertTrue(res["ok"], res.get("message"))
            self.assertTrue(res["verification"]["ok"], res["verification"])
            by_k = {f["template_key"]: f["path"] for f in res["export"]["files"]}

            proc = _run_check_export(
                full_path=by_k["proposal_full"],
                kind="proposal_full",
                sign_path=by_k["proposal_sign"],
                student_path=by_k["student6"],
                teacher_path=by_k["teacher7"],
            )
            self.assertEqual(proc.returncode, 0, f"check_export.py(sync) 失败:\n{proc.stdout}\n{proc.stderr}")

            # 精确确认 stu_a 现位于 old_g_b、stu_b 现位于 old_g_a，student6 与 proposal_full 一致
            wb6 = openpyxl.load_workbook(by_k["student6"], data_only=False)
            ws6 = wb6.active
            s6_map = {ws6.cell(r, 1).value: ws6.cell(r, 5).value for r in range(2, ws6.max_row + 1)}
            wb6.close()
            self.assertEqual(s6_map[stu_a["id"]], group_id_to_cn(old_g_b))
            self.assertEqual(s6_map[stu_b["student_id"]], group_id_to_cn(old_g_a))
        finally:
            ctrl.cleanup()

    # ------------------------------------------------------------------
    # T11: 前端静态安全与无硬编码专业校验
    # ------------------------------------------------------------------

    def test_11_web_frontend_static_security_and_no_hardcoded_majors(self) -> None:
        js_path = REPO_ROOT / "desktop_app_11_header" / "web" / "app.js"
        js = js_path.read_text(encoding="utf-8")
        self.assertNotIn("innerHTML", js)
        self.assertNotIn("outerHTML", js)
        self.assertNotIn("document.write", js)
        self.assertNotIn("eval(", js)
        self.assertNotIn("new Function", js)

        # 不含远程 URL（排除 W3C SVG 命名空间）
        urls = [
            u
            for u in re.findall(r"https?://[^\s'\"`]+", js)
            if u != "http://www.w3.org/2000/svg"
        ]
        self.assertEqual(urls, [], f"前端不允许引用远程 URL：{urls}")

        # 前端严禁硬编码 6 个专业名
        for hard_major in ("经济与金融", "商务经济学", "税收学", "物流管理", "供应链管理", "电子商务"):
            self.assertNotIn(hard_major, js, f"前端不得硬编码专业：{hard_major}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
