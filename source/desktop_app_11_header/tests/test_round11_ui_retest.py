"""第十一轮界面复验补修（ROUND-11-UI-RETEST，0.10.3）专项自动化测试。

覆盖 docs/ROUND-11-UI-RETEST.md 全部数据完整性与提示一致性场景：
1. 同批教师编号重复（正序、反序、含表头+夹杂正常行、完全相同行、前导零+首尾空白、合并与替换两种模式）
   必须整批拒绝，标明编号、行号及冲突字段，且原名单、分组、版本、未保存与撤销栈零污染；
2. 同名不同编号教师允许；与库中已有编号相同的更新区分新增/更新/未变化，
   涉及更名或正式/预备/不参评身份切换时须先返还确认清单（未确认前不写入）；
3. 全链路静默覆盖排查：学生粘贴（parse_students_tsv / import_students_paste）、
   学生 Excel/粘贴向导（round6_controller）、答辩结果粘贴与 Excel（results_flow）
   遇到同批重复学号均整批拦截，绝不静默覆盖。
"""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import shutil
import tempfile
import unittest

import openpyxl

from desktop_app_11_header.college_rules.models import (
    create_default_college_config,
    parse_students_tsv,
    parse_teachers_tsv,
)
from desktop_app_11_header.round10_controller import Round10DesktopController

REPO_ROOT = Path(__file__).resolve().parents[2]
MANUAL12_PATH = REPO_ROOT / "docs" / "round-05" / "manual-12-college.defense"


class _StubOpenDialog:
    def __init__(self, queue: list[str | None]) -> None:
        self._queue = list(queue)

    def choose_open_defense(self) -> str | None:
        return self._queue.pop(0) if self._queue else None


class Round11UiRetestTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="r11_ui_retest_")
        self.root = Path(self._tmp.name)
        self.m12_copy = self.root / "manual12_copy.defense"
        shutil.copy2(MANUAL12_PATH, self.m12_copy)
        self.reg_path = self.root / "reg.json"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_01_duplicate_teacher_ids_blocked_in_all_variants(self) -> None:
        majors = create_default_college_config().majors
        ctrl = Round10DesktopController(registry_path=self.reg_path)
        try:
            self.assertTrue(ctrl.open_project_path(self.m12_copy, force=True)["ok"])
            # 先正常新增一名预备教师，与 Codex 复现前置一致（9 -> 10）
            r_pre = ctrl.import_teachers_paste(
                "QATEST01\t前置预备\t物流管理\t讲师\t否\t预备",
                replace_existing=False,
            )
            self.assertTrue(r_pre["ok"], r_pre)
            self.assertEqual(r_pre["added_count"], 1)
            self.assertEqual(r_pre["updated_count"], 0)
            self.assertEqual(r_pre["unchanged_count"], 0)

            snap_before = deepcopy(ctrl.get_state()["state"])
            teachers_before = [t["id"] for t in snap_before["college"]["teachers"]]
            groups_before = deepcopy(snap_before["groups"])
            self.assertEqual(len(teachers_before), 10)
            self.assertEqual(snap_before["college"]["teacher_stats"]["formal_count"], 9)
            self.assertEqual(snap_before["college"]["teacher_stats"]["reserve_count"], 1)

            # 1a. Codex 原样复现数据（预备在前、正式在后）
            codex_dup = (
                "QATEST03\t测试预备\t物流管理\t讲师\t否\t预备\n"
                "QATEST03\t虚构重复\t物流管理\t讲师\t否\t正式"
            )
            # 1b. 反序（正式在前、预备在后）
            rev_dup = (
                "QATEST03\t虚构重复\t物流管理\t讲师\t否\t正式\n"
                "QATEST03\t测试预备\t物流管理\t讲师\t否\t预备"
            )
            # 1c. 含表头 + 夹杂正常行
            mixed_dup = (
                "教师编号\t教师姓名\t所属专业\t职称\t可任组长\t参评状态\n"
                "QATEST04\t正常教师\t物流管理\t讲师\t否\t正式\n"
                "QATEST03\t测试预备\t物流管理\t讲师\t否\t预备\n"
                "QATEST03\t虚构重复\t物流管理\t讲师\t否\t正式"
            )
            # 1d. 两条完全相同的记录
            identical_dup = (
                "QATEST05\t完全相同\t物流管理\t讲师\t否\t预备\n"
                "QATEST05\t完全相同\t物流管理\t讲师\t否\t预备"
            )
            # 1e. 前导零 + 首尾空白归一化后冲突
            ws_leading_zero_dup = (
                " 0077 \t前导零甲\t物流管理\t讲师\t否\t预备\n"
                "0077\t前导零乙\t物流管理\t讲师\t否\t正式"
            )

            for replace_mode in (False, True):
                for label, payload, exp_id, exp_lines, expect_identical in (
                    ("codex_exact", codex_dup, "QATEST03", [1, 2], False),
                    ("reverse_order", rev_dup, "QATEST03", [1, 2], False),
                    ("header_and_mixed", mixed_dup, "QATEST03", [3, 4], False),
                    ("identical_rows", identical_dup, "QATEST05", [1, 2], True),
                    ("leading_zero_ws", ws_leading_zero_dup, "0077", [1, 2], False),
                ):
                    parsed = parse_teachers_tsv(payload, majors)
                    self.assertEqual(parsed["teachers"], [], f"{label} 不应返回可执行列表")
                    self.assertTrue(parsed["duplicate_teachers"], f"{label} 必须报告 duplicate_teachers")
                    d0 = parsed["duplicate_teachers"][0]
                    self.assertEqual(d0["teacher_id"], exp_id, label)
                    self.assertEqual(d0["lines"], exp_lines, label)
                    self.assertEqual(d0["identical"], expect_identical, label)
                    if not expect_identical:
                        self.assertIn("姓名", d0["conflict_fields"])
                        self.assertIn("参评状态", d0["conflict_fields"])

                    res = ctrl.import_teachers_paste(payload, replace_existing=replace_mode)
                    self.assertFalse(res["ok"], f"{label} (replace={replace_mode}) 必须被拦截")
                    self.assertEqual(res["error_code"], "DUPLICATE_TEACHER_IN_BATCH", res)
                    self.assertIn(exp_id, res["message"])

                    # 确认原名单、分组、版本丝毫未动
                    st_now = ctrl.get_state()["state"]
                    self.assertEqual([t["id"] for t in st_now["college"]["teachers"]], teachers_before)
                    self.assertEqual(st_now["groups"], groups_before)
                    self.assertEqual(st_now["college"]["teacher_stats"]["formal_count"], 9)
                    self.assertEqual(st_now["college"]["teacher_stats"]["reserve_count"], 1)
        finally:
            ctrl.cleanup()

    def test_02_same_name_diff_id_and_update_confirmation_and_exact_counts(self) -> None:
        ctrl = Round10DesktopController(registry_path=self.reg_path)
        try:
            self.assertTrue(ctrl.open_project_path(self.m12_copy, force=True)["ok"])

            # 1. 同名不同编号（保留前导零）应允许且准确计数
            same_name_tsv = (
                "教师编号\t教师姓名\t所属专业\t职称\t可任组长\t参评状态\n"
                "0088\t模拟同名师\t物流管理\t讲师\t否\t预备\n"
                "0089\t模拟同名师\t物流管理\t副教授\t是\t正式"
            )
            r1 = ctrl.import_teachers_paste(same_name_tsv, replace_existing=False)
            self.assertTrue(r1["ok"], r1)
            self.assertEqual(r1["added_count"], 2)
            self.assertEqual(r1["updated_count"], 0)
            self.assertEqual(r1["unchanged_count"], 0)
            self.assertIn("新增 2 人", r1["notice"])
            t_map = {t["id"]: t for t in ctrl.get_state()["state"]["college"]["teachers"]}
            self.assertEqual(t_map["0088"]["status"], "reserve")
            self.assertEqual(t_map["0089"]["status"], "formal")

            # 2. 再次导入完全未变化行 -> 不报虚假导入人数
            r_same = ctrl.import_teachers_paste(same_name_tsv, replace_existing=False)
            self.assertTrue(r_same["ok"], r_same)
            self.assertEqual(r_same["added_count"], 0)
            self.assertEqual(r_same["updated_count"], 0)
            self.assertEqual(r_same["unchanged_count"], 2)
            self.assertIn("未变化 2 人", r_same["notice"])

            # 3. 涉及已有编号更名或身份切换（预备 -> 正式）时，未确认前必须先返回待核对差异且不改库
            update_tsv = (
                "教师编号\t教师姓名\t所属专业\t职称\t可任组长\t参评状态\n"
                "0088\t模拟同名师改名\t物流管理\t讲师\t否\t正式\n"
                "0089\t模拟同名师\t物流管理\t副教授\t是\t正式\n"
                "0090\t模拟新成员\t税收学\t讲师\t否\t不参评"
            )
            r_need = ctrl.import_teachers_paste(update_tsv, replace_existing=False, confirm_updates=False)
            self.assertFalse(r_need["ok"])
            self.assertEqual(r_need["error_code"], "TEACHER_UPDATE_CONFIRM_REQUIRED", r_need)
            det = r_need["details"]
            self.assertEqual(det["added_count"], 1)
            self.assertEqual(det["updated_count"], 1)
            self.assertEqual(det["unchanged_count"], 1)
            self.assertEqual(len(det["sensitive_updates"]), 1)
            self.assertEqual(det["sensitive_updates"][0]["id"], "0088")
            # 未确认前库中 0088 必须仍为预备、未改名，0090 尚未写入
            t_mid = {t["id"]: t for t in ctrl.get_state()["state"]["college"]["teachers"]}
            self.assertEqual(t_mid["0088"]["status"], "reserve")
            self.assertEqual(t_mid["0088"]["name"], "模拟同名师")
            self.assertNotIn("0090", t_mid)

            # 4. 确认变更后写入（此时 0088 转正，formal=10）并校验数量，再将 0088 切回预备（顺带核验 正式->预备 二次确认，恢复 formal=9 满足 3 组硬规则）后保存重开
            r_ok = ctrl.import_teachers_paste(update_tsv, replace_existing=False, confirm_updates=True)
            self.assertTrue(r_ok["ok"], r_ok)
            self.assertEqual(r_ok["added_count"], 1)
            self.assertEqual(r_ok["updated_count"], 1)
            self.assertEqual(r_ok["unchanged_count"], 1)
            self.assertIn("新增 1 人、更新 1 人、未变化 1 人", r_ok["notice"])
            self.assertEqual(ctrl.get_state()["state"]["college"]["teacher_stats"]["formal_count"], 11)

            # 将新增测试教师 0088、0089 调整为预备（验证 正式->预备 亦触发确认并恢复 9 正式教师满足 3 组审核）
            back_tsv = (
                "教师编号\t教师姓名\t所属专业\t职称\t可任组长\t参评状态\n"
                "0088\t模拟同名师改名\t物流管理\t讲师\t否\t预备\n"
                "0089\t模拟同名师\t物流管理\t副教授\t是\t预备"
            )
            r_back_need = ctrl.import_teachers_paste(back_tsv, replace_existing=False, confirm_updates=False)
            self.assertFalse(r_back_need["ok"])
            self.assertEqual(r_back_need["error_code"], "TEACHER_UPDATE_CONFIRM_REQUIRED")
            r_back_ok = ctrl.import_teachers_paste(back_tsv, replace_existing=False, confirm_updates=True)
            self.assertTrue(r_back_ok["ok"], r_back_ok)
            self.assertEqual(r_back_ok["updated_count"], 2)

            self.assertTrue(ctrl.run_independent_audit()["ok"])
            self.assertTrue(ctrl.save_revision(note="确认教师变更后保存")["ok"])
            self.assertTrue(ctrl.close_project(force=True)["ok"])
            self.assertTrue(ctrl.open_project_path(self.m12_copy, force=True)["ok"])
            t_reopen = {t["id"]: t for t in ctrl.get_state()["state"]["college"]["teachers"]}
            self.assertEqual(t_reopen["0088"]["status"], "reserve")
            self.assertEqual(t_reopen["0088"]["name"], "模拟同名师改名")
            self.assertEqual(t_reopen["0089"]["status"], "reserve")
            self.assertEqual(t_reopen["0090"]["status"], "inactive")
            self.assertEqual(ctrl.get_state()["state"]["college"]["teacher_stats"]["formal_count"], 9)
            self.assertEqual(ctrl.get_state()["state"]["college"]["teacher_stats"]["reserve_count"], 2)
        finally:
            ctrl.cleanup()

    def test_03_student_and_result_imports_block_same_batch_duplicates(self) -> None:
        majors = create_default_college_config().majors
        # 3a. parse_students_tsv 同批重复学号（含前导零与完全相同行）
        stu_dup = (
            "学号\t姓名\t班级\t专业\t指导教师编号\n"
            "009001\t学生甲\t24物流1班\t物流管理\tT01\n"
            "009001\t学生乙\t24物流1班\t物流管理\tT02"
        )
        p_stu = parse_students_tsv(stu_dup, majors)
        self.assertEqual(p_stu["students"], [])
        self.assertEqual(len(p_stu["duplicate_students"]), 1)
        self.assertEqual(p_stu["duplicate_students"][0]["student_id"], "009001")
        self.assertEqual(p_stu["duplicate_students"][0]["lines"], [2, 3])

        ctrl = Round10DesktopController(registry_path=self.reg_path)
        try:
            self.assertTrue(ctrl.open_project_path(self.m12_copy, force=True)["ok"])
            before_ids = [s["id"] for s in ctrl.get_state()["state"]["students"]]
            r_sp = ctrl.import_students_paste(stu_dup, replace_existing=False)
            self.assertFalse(r_sp["ok"])
            self.assertEqual(r_sp["error_code"], "DUPLICATE_STUDENT_IN_BATCH")
            self.assertEqual([s["id"] for s in ctrl.get_state()["state"]["students"]], before_ids)

            # 3b. Excel 向导导入同批重复学号必须被阻断
            dup_xlsx = self.root / "dup_students.xlsx"
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.append(["序号", "学号", "姓名", "班级", "专业", "指导老师"])
            ws.append(["1", "001", "重复甲", "经金2401", "经济与金融", "T01"])
            ws.append(["2", "001", "重复乙", "经金2401", "经济与金融", "T02"])
            wb.save(dup_xlsx)
            wb.close()
            pv_s = ctrl.preview_excel_import(str(dup_xlsx))
            self.assertTrue(pv_s["ok"])
            self.assertFalse(pv_s["parsed"]["can_apply"])
            ap_s = ctrl.apply_import_preview(pv_s["preview_id"], mode="replace_students")
            self.assertFalse(ap_s["ok"])
            self.assertEqual([s["id"] for s in ctrl.get_state()["state"]["students"]], before_ids)

            # 3c. 结果粘贴同批重复学号必须被阻断
            s0 = ctrl.get_state()["state"]["students"][0]
            res_dup_txt = f"学号\t姓名\t结果\t修改意见\n{s0['id']}\t{s0['name']}\t通过\t意见A\n{s0['id']}\t{s0['name']}\t不通过\t意见B"
            pv_r = ctrl.preview_result_paste_import(
                res_dup_txt,
                source_label="重复测试",
                source_purpose="raw_opinion",
                cohort=2027,
                stage="proposal",
                round_num=1,
            )
            self.assertTrue(pv_r["ok"])
            self.assertFalse(pv_r["can_apply"])
            self.assertTrue(any(e["code"] == "DUPLICATE_STUDENT_ID" for e in pv_r["errors"]))
            ap_r = ctrl.apply_result_import_preview(pv_r["preview_id"])
            self.assertFalse(ap_r["ok"])
        finally:
            ctrl.cleanup()

    def test_04_cancel_open_dialog_preserves_dirty_state_and_reopen_discards_cleanly(self) -> None:
        dlg = _StubOpenDialog([None, str(self.m12_copy)])
        ctrl = Round10DesktopController(dialog_provider=dlg, registry_path=self.reg_path)
        try:
            self.assertTrue(ctrl.open_project_path(self.m12_copy, force=True)["ok"])
            r_imp = ctrl.import_teachers_paste(
                "QATEST09\t临时预备\t物流管理\t讲师\t否\t预备",
                replace_existing=False,
            )
            self.assertTrue(r_imp["ok"])
            self.assertTrue(ctrl.get_state()["state"]["status"]["dirty"])
            self.assertEqual(len(ctrl.get_state()["state"]["college"]["teachers"]), 10)

            # 放弃弹窗后点击取消文件选择 -> 原项目及其未保存修改必须完好保留
            r_cancel = ctrl.open_project_dialog(force=True)
            self.assertTrue(r_cancel["ok"] and r_cancel.get("cancelled"))
            self.assertTrue(ctrl.get_state()["state"]["status"]["dirty"])
            self.assertEqual(len(ctrl.get_state()["state"]["college"]["teachers"]), 10)

            # 再次选择同一已保存项目重开 -> 放弃草稿并回到干净已保存态（9 名教师）
            r_reopen = ctrl.open_project_dialog(force=True)
            self.assertTrue(r_reopen["ok"] and not r_reopen.get("cancelled"))
            self.assertFalse(ctrl.get_state()["state"]["status"]["dirty"])
            self.assertEqual(len(ctrl.get_state()["state"]["college"]["teachers"]), 9)
        finally:
            ctrl.cleanup()


if __name__ == "__main__":
    unittest.main()
