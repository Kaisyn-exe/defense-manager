"""第十一轮名单首行表头误判补修（ROUND-11-HEADER-REVIEW，0.10.4）专项边界测试。

严格覆盖 docs/ROUND-11-HEADER-REVIEW.md 全部边界场景：
1. 教师无表头首行含“预备教师”“正式参评”“工号001”“编号001”等数据时，绝不误判为表头静默跳过；
   - 同编号（001 / 工号001）：合并与替换模式均整批拒绝，原完整教师列表、已排组、保存版本、撤销栈零变动；
   - 异编号（001/002、工号001/工号002）：全部保留，准确识别正式、预备、组长资格与前导零；
2. 教师带标准表头、交换顺序、夹杂空行、旧七列表头（必拒）、疑似残缺/错位表头（必报行号拒绝，绝不静默丢行）；
3. 学生双路径核验：
   - 路径 A：parse_students_tsv / import_students_paste 无表头首行学号 ID001 / 学号001 重复与异号、带表头、空行、残缺表头；
   - 路径 B：学生页 Excel/粘贴向导（parse_pasted_table / preview_paste_import）带表头与无表头重复学号、单格含表头词不误判。
"""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import shutil
import tempfile
import unittest

from desktop_app_11_header.college_rules.models import (
    create_default_college_config,
    parse_students_tsv,
    parse_teachers_tsv,
)
from desktop_app_11_header.excel_io.importer import parse_pasted_table
from desktop_app_11_header.round10_controller import Round10DesktopController

REPO_ROOT = Path(__file__).resolve().parents[2]
MANUAL12_PATH = REPO_ROOT / "docs" / "round-05" / "manual-12-college.defense"


class Round11HeaderReviewTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="r11_header_review_")
        self.root = Path(self._tmp.name)
        self.m12_copy = self.root / "manual12_copy.defense"
        shutil.copyfile(MANUAL12_PATH, self.m12_copy)
        self.reg_path = self.root / "reg.json"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _snapshot_full_state(self, ctrl: Round10DesktopController) -> dict:
        st = ctrl.get_state()["state"]
        return {
            "teachers": deepcopy(st["college"]["teachers"]),
            "students": deepcopy(st["students"]),
            "groups": deepcopy(st["groups"]),
            "history": deepcopy(st["history"]),
            "dirty": st["status"]["dirty"],
            "undo_count": st["manual"]["undo_count"],
            "can_undo": st["manual"]["can_undo"],
        }

    def test_01_teacher_headerless_codex_reproducers_blocked_and_preserve_all_state(self) -> None:
        ctrl = Round10DesktopController(registry_path=self.reg_path)
        try:
            self.assertTrue(ctrl.open_project_path(self.m12_copy, force=True)["ok"])
            # 先做一次合法手动互换，使撤销栈非空（验证失败导入绝不清空撤销栈！）
            pv = ctrl.preview_manual_swap("003", "007")
            self.assertTrue(pv["ok"] and pv["preview"]["status"] == "ok")
            self.assertTrue(ctrl.confirm_manual_preview(pv["preview"]["preview_id"])["ok"])
            baseline = self._snapshot_full_state(ctrl)
            self.assertEqual(baseline["undo_count"], 1)
            self.assertEqual(len(baseline["teachers"]), 9)

            cases = [
                (
                    "codex_exact_reserve_alias",
                    "001\t模拟甲\t物流管理\t讲师\t否\t预备教师\n001\t模拟乙\t物流管理\t讲师\t否\t正式",
                    "001",
                    [1, 2],
                ),
                (
                    "swapped_order_reserve_alias",
                    "001\t模拟乙\t物流管理\t讲师\t否\t正式\n001\t模拟甲\t物流管理\t讲师\t否\t预备教师",
                    "001",
                    [1, 2],
                ),
                (
                    "formal_alias_first_row",
                    "001\t模拟甲\t物流管理\t讲师\t否\t正式参评\n001\t模拟乙\t物流管理\t讲师\t否\t预备",
                    "001",
                    [1, 2],
                ),
                (
                    "gonghao_prefix_duplicate",
                    "工号001\t模拟甲\t物流管理\t讲师\t否\t预备\n工号001\t模拟乙\t物流管理\t讲师\t否\t正式",
                    "工号001",
                    [1, 2],
                ),
                (
                    "bianhao_prefix_with_blank_lines",
                    "\n编号001\t模拟甲\t物流管理\t讲师\t否\t预备教师\n\n编号001\t模拟乙\t物流管理\t讲师\t否\t正式\n",
                    "编号001",
                    [2, 4],
                ),
                (
                    "with_standard_header_and_duplicate",
                    "教师编号\t教师姓名\t所属专业\t职称\t可任组长\t参评状态\n001\t模拟甲\t物流管理\t讲师\t否\t预备教师\n001\t模拟乙\t物流管理\t讲师\t否\t正式",
                    "001",
                    [2, 3],
                ),
            ]

            for replace_mode in (False, True):
                for name, tsv, exp_id, exp_lines in cases:
                    res = ctrl.import_teachers_paste(tsv, replace_existing=replace_mode)
                    self.assertFalse(res["ok"], f"{name} (replace={replace_mode}) 必须拦截")
                    self.assertEqual(res["error_code"], "DUPLICATE_TEACHER_IN_BATCH", f"{name}: {res}")
                    dups = res["details"]["duplicate_teachers"]
                    self.assertEqual(dups[0]["teacher_id"], exp_id, name)
                    self.assertEqual(dups[0]["lines"], exp_lines, name)
                    self.assertEqual(self._snapshot_full_state(ctrl), baseline, f"{name} (replace={replace_mode}) 污染了原状态")
        finally:
            ctrl.cleanup()

    def test_02_teacher_headerless_distinct_ids_keep_first_row_in_both_modes(self) -> None:
        # 测试不带表头首行含 预备教师 / 正式参评 / 工号001 + 异号 002，在合并与替换模式均完整保留首行与前导零
        payloads = [
            (
                "reserve_alias_distinct",
                "001\t模拟甲\t物流管理\t讲师\t否\t预备教师\n002\t模拟乙\t物流管理\t副教授\t是\t正式",
                [("001", "模拟甲", "reserve", False), ("002", "模拟乙", "formal", True)],
            ),
            (
                "formal_alias_distinct",
                "001\t模拟甲\t物流管理\t教授\t是\t正式参评\n002\t模拟乙\t物流管理\t讲师\t否\t预备",
                [("001", "模拟甲", "formal", True), ("002", "模拟乙", "reserve", False)],
            ),
            (
                "gonghao_prefix_distinct_with_blanks",
                "\n工号001\t模拟甲\t物流管理\t讲师\t否\t预备\n\n工号002\t模拟乙\t物流管理\t教授\t是\t正式\n",
                [("工号001", "模拟甲", "reserve", False), ("工号002", "模拟乙", "formal", True)],
            ),
            (
                "with_header_and_aliases",
                "教师编号\t教师姓名\t所属专业\t职称\t可任组长\t参评状态\n001\t模拟甲\t物流管理\t讲师\t否\t预备教师\n002\t模拟乙\t物流管理\t教授\t是\t正式参评",
                [("001", "模拟甲", "reserve", False), ("002", "模拟乙", "formal", True)],
            ),
        ]

        for replace_mode in (False, True):
            for label, tsv, expected in payloads:
                p = self.root / f"t_{label}_{replace_mode}.defense"
                shutil.copyfile(self.m12_copy, p)
                ctrl = Round10DesktopController(registry_path=self.root / f"reg_{label}_{replace_mode}.json")
                try:
                    self.assertTrue(ctrl.open_project_path(p, force=True)["ok"])
                    res = ctrl.import_teachers_paste(tsv, replace_existing=replace_mode)
                    self.assertTrue(res["ok"], f"{label} (replace={replace_mode}): {res}")
                    self.assertEqual(res["added_count"], 2, f"{label} (replace={replace_mode}): {res}")
                    t_map = {t["id"]: t for t in ctrl.get_state()["state"]["college"]["teachers"]}
                    if replace_mode:
                        self.assertEqual(len(t_map), 2, label)
                    else:
                        self.assertEqual(len(t_map), 11, label)
                    for tid, nm, st_val, chair in expected:
                        self.assertIn(tid, t_map, f"{label} 漏掉首行或后续行 {tid}")
                        self.assertEqual(t_map[tid]["name"], nm)
                        self.assertEqual(t_map[tid]["status"], st_val)
                        self.assertEqual(bool(t_map[tid]["can_chair"]), chair)
                finally:
                    ctrl.cleanup()

    def test_03_ambiguous_and_legacy_headers_rejected_never_silently_dropped(self) -> None:
        majors = create_default_college_config().majors

        # 1. 旧版七列表头明确拒绝
        old_7 = "教师编号\t教师姓名\t所属专业\t职称\t可任组长\t正式参评\t预备教师\n001\t模拟甲\t物流管理\t讲师\t否\t是\t否"
        p7 = parse_teachers_tsv(old_7, majors)
        self.assertEqual(p7["teachers"], [])
        self.assertTrue(any(e.get("code") == "LEGACY_7COL_HEADER" and e["line"] == 1 for e in p7["row_errors"]), p7)

        # 2. 疑似残缺/错位教师表头明确拒绝并给行号（绝不静默丢行）
        amb_t1 = "教师编号\t教师姓名\t专业方向\t职务\t组长\t身份\n001\t模拟甲\t物流管理\t讲师\t否\t正式"
        pa1 = parse_teachers_tsv(amb_t1, majors)
        self.assertEqual(pa1["teachers"], [])
        self.assertTrue(any(e.get("code") == "AMBIGUOUS_HEADER" and e["line"] == 1 for e in pa1["row_errors"]), pa1)

        amb_t2 = "姓名\t教师编号\t所属专业\t职称\t可任组长\t参评状态\n模拟甲\t001\t物流管理\t讲师\t否\t正式"
        pa2 = parse_teachers_tsv(amb_t2, majors)
        self.assertEqual(pa2["teachers"], [])
        self.assertTrue(any(e.get("code") == "AMBIGUOUS_HEADER" and e["line"] == 1 for e in pa2["row_errors"]), pa2)

        # 3. 疑似残缺学生表头明确拒绝并给行号
        amb_s = "学号\t姓名\t培养班级\t方向\t导师名\n001\t模拟生\t24物流1班\t物流管理\tT01"
        pas = parse_students_tsv(amb_s, majors)
        self.assertEqual(pas["students"], [])
        self.assertTrue(any(e.get("code") == "AMBIGUOUS_HEADER" and e["line"] == 1 for e in pas["row_errors"]), pas)

    def test_04_student_both_paths_id001_headerless_and_with_header(self) -> None:
        majors = create_default_college_config().majors

        # 路径 A：parse_students_tsv / import_students_paste
        ctrl = Round10DesktopController(registry_path=self.reg_path)
        try:
            self.assertTrue(ctrl.open_project_path(self.m12_copy, force=True)["ok"])
            pv = ctrl.preview_manual_swap("003", "007")
            self.assertTrue(pv["ok"] and ctrl.confirm_manual_preview(pv["preview"]["preview_id"])["ok"])
            baseline = self._snapshot_full_state(ctrl)

            # A1. 无表头两行学号均为 ID001 -> 整批拦截，不静默跳过首行
            dup_id001 = "ID001\t模拟生甲\t24物流1班\t物流管理\tT01\nID001\t模拟生乙\t24物流1班\t物流管理\tT02"
            dup_xuehao = "学号001\t模拟生甲\t24物流1班\t物流管理\tT01\n学号001\t模拟生乙\t24物流1班\t物流管理\tT02"
            for rep in (False, True):
                for txt, exp_sid in ((dup_id001, "ID001"), (dup_xuehao, "学号001")):
                    r = ctrl.import_students_paste(txt, replace_existing=rep)
                    self.assertFalse(r["ok"], f"{exp_sid} replace={rep} 必须拦截")
                    self.assertEqual(r["error_code"], "DUPLICATE_STUDENT_IN_BATCH", r)
                    self.assertEqual(r["details"]["duplicate_students"][0]["student_id"], exp_sid)
                    self.assertEqual(r["details"]["duplicate_students"][0]["lines"], [1, 2])
                    self.assertEqual(self._snapshot_full_state(ctrl), baseline)

            # A2. 无表头异号 ID001 / ID002（含空行） -> 两条全部保留
            ok_id001_002 = "\nID001\t模拟生甲\t24物流1班\t物流管理\tT01\n\nID002\t模拟生乙\t24物流1班\t物流管理\tT02\n"
            r_ok = ctrl.import_students_paste(ok_id001_002, replace_existing=False)
            self.assertTrue(r_ok["ok"], r_ok)
            self.assertEqual(r_ok["added_count"], 2)
            sids = {s["id"] for s in ctrl.get_state()["state"]["students"]}
            self.assertTrue({"ID001", "ID002"}.issubset(sids))

            # 路径 B：学生页面 Excel / 粘贴向导（parse_pasted_table & preview_paste_import）
            # B1. 带表头重复学号 ID001 -> 拦截
            pv_hdr_dup = ctrl.preview_paste_import(
                "序号\t学号\t姓名\t班级\t专业\t指导老师\n1\tID001\t模拟生甲\t24物流1班\t物流管理\t模拟T01\n2\tID001\t模拟生乙\t24物流1班\t物流管理\t模拟T02"
            )
            self.assertTrue(pv_hdr_dup["ok"])
            self.assertFalse(pv_hdr_dup["parsed"]["can_apply"])
            self.assertTrue(any("重复" in e["message"] for e in pv_hdr_dup["parsed"]["errors"]))

            # B2. 无表头粘贴：单格偶然等于“姓名”也不误判整行为表头，且重复 ID001 被拦截
            p_nohdr_dup = parse_pasted_table(
                "ID001\t姓名\t24物流1班\t模拟T01\nID001\t模拟生乙\t24物流1班\t模拟T02",
                majors=majors,
            )
            self.assertTrue(p_nohdr_dup["ok"])
            self.assertFalse(p_nohdr_dup["can_apply"], p_nohdr_dup)
            self.assertTrue(any("重复" in e["message"] for e in p_nohdr_dup["errors"]), p_nohdr_dup["errors"])

            # B3. 无表头粘贴异号 ID001 / ID002（单格含“姓名”）-> 首行不丢，2 条均解析
            p_nohdr_ok = parse_pasted_table(
                "ID001\t姓名\t24物流1班\t模拟T01\nID002\t模拟生乙\t24物流1班\t模拟T02",
                majors=majors,
            )
            self.assertTrue(p_nohdr_ok["ok"], p_nohdr_ok)
            self.assertEqual([s["student_id"] for s in p_nohdr_ok["students"]], ["ID001", "ID002"])
        finally:
            ctrl.cleanup()


if __name__ == "__main__":
    unittest.main()
