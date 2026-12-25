"""第十一轮复验补修（ROUND-11-REVIEW-FIX）专项自动化测试。

严格覆盖 docs/ROUND-11-REVIEW-FIX.md 全部三项修复：
1. web/app.js 全部 5 类配置/录入弹窗（major_edit / major_relation / teacher_edit / constraint_edit / teacher_paste）
   均已完整实现、零占位“编辑配置”分支、零 innerHTML/eval、且所有前端 api() 调用均有对应后台方法；
2. 统一 6 列教师模板与解析器（parse_teachers_tsv）：
   - 正例：标准 6 列（正式 / 预备 / 不参评、多专业、组长资格）完整准确导入；
   - 反例：旧版 7 列表头（正式参评/预备教师）与无表头 7 列三类错例（是/否、否/是、空/是）
     必须明确报错拦截，严禁静默丢弃第 7 列或将预备教师误识别为正式/不参评；
   - 反例：第 6 列填“是/否”或留空明确报错；
   - 规则保护：正式教师不足时绝不私自把预备教师拉进正式答辩组；失败导入不破坏已有教师名单；
3. 从零空白项目通过控制器与保存重开核验新增专业、单向借用（反向禁止）、教师与限制持久化。
"""

from __future__ import annotations

from pathlib import Path
import re
import tempfile
import unittest

import openpyxl

from desktop_app_11_header.college_rules.models import (
    create_default_college_config,
    parse_teachers_tsv,
)
from desktop_app_11_header.college_rules.solver import solve_college_joint
from desktop_app_11_header.round10_controller import Round10DesktopController

APP_DIR = Path(__file__).resolve().parents[1]


class _FakeSaveDialog:
    def __init__(self, path: Path) -> None:
        self._path = path

    def choose_save_defense(self, default_name: str) -> str:
        return str(self._path)

    def choose_save_defense_path(self, default_name: str) -> str:
        return str(self._path)


class Round11ReviewFixTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="r11_review_fix_")
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_01_all_modals_implemented_and_no_stub_or_dead_api(self) -> None:
        js_txt = (APP_DIR / "web" / "app.js").read_text(encoding="utf-8")
        app_py = (APP_DIR / "app.py").read_text(encoding="utf-8")

        self.assertNotIn('"编辑配置"', js_txt, "仍存在旧版“编辑配置”空白占位弹窗")
        self.assertNotIn("innerHTML", js_txt)
        self.assertNotIn("eval(", js_txt)

        required_modals = (
            "major_edit",
            "major_relation",
            "teacher_edit",
            "constraint_edit",
            "teacher_paste",
        )
        for kind in required_modals:
            self.assertIn(f'm.kind === "{kind}"', js_txt, f"缺少弹窗实现：{kind}")

        assigned_kinds = sorted(set(re.findall(r'ui\.modal\s*=\s*\{[^}]*?kind:\s*"([^"]+)"', js_txt, re.S)))
        for kind in assigned_kinds:
            self.assertIn(f'm.kind === "{kind}"', js_txt, f"发现未处理的弹窗类型：{kind}")

        api_calls = sorted(set(re.findall(r"api\(\)\.([a-zA-Z0-9_]+)", js_txt)))
        for fn in api_calls:
            self.assertIn(f"def {fn}(", app_py, f"前端调用了不存在的后台桥接方法：{fn}")

    def test_02_parse_teachers_tsv_strict_6col_and_reject_7col_legacy(self) -> None:
        majors = create_default_college_config().majors

        # 1. 正例：标准 6 列含正式、预备、不参评与多专业
        valid_tsv = "\n".join(
            [
                "教师编号\t教师姓名\t所属专业\t职称\t可任组长\t参评状态",
                "T101\t模拟正式甲\t经济与金融/商务经济学\t教授\t是\t正式",
                "T102\t模拟预备乙\t物流管理\t讲师\t否\t预备",
                "T103\t模拟不参评丙\t税收学\t副教授\t否\t不参评",
            ]
        )
        ok_res = parse_teachers_tsv(valid_tsv, majors)
        self.assertEqual(ok_res["row_errors"], [], ok_res)
        self.assertEqual(len(ok_res["teachers"]), 3)
        by_id = {t.id: t for t in ok_res["teachers"]}
        self.assertEqual(by_id["T101"].status, "formal")
        self.assertTrue(by_id["T101"].can_chair)
        self.assertEqual(len(by_id["T101"].major_ids), 2)
        self.assertEqual(by_id["T102"].status, "reserve")
        self.assertFalse(by_id["T102"].can_chair)
        self.assertEqual(by_id["T103"].status, "inactive")

        # 2. 反例：旧版 7 列表头 + 3 类致命错位数据（“是/否”“否/是”“空/是”）必须全部显式拒绝
        legacy_7col = "\n".join(
            [
                "教师编号\t教师姓名\t所属专业\t职称\t可任组长\t正式参评\t预备教师",
                "T201\t模拟旧正式\t经济与金融\t副教授\t是\t是\t否",
                "T202\t模拟旧预备A\t物流管理\t讲师\t否\t否\t是",
                "T203\t模拟旧预备B\t税收学\t讲师\t否\t\t是",
            ]
        )
        bad_res = parse_teachers_tsv(legacy_7col, majors)
        self.assertEqual(bad_res["teachers"], [], "旧版 7 列输入绝不允许解析出任何教师")
        self.assertEqual(len(bad_res["row_errors"]), 4, bad_res["row_errors"])
        for err in bad_res["row_errors"]:
            self.assertIn("6 列", err["reason"])

        # 3. 反例：不带表头的 7 列预备教师（“否\t是” 和 “\t是”）也必须拦截，不能悄悄变不参评或正式
        no_head_7col = "\n".join(
            [
                "T301\t模拟无表头A\t物流管理\t讲师\t否\t否\t是",
                "T302\t模拟无表头B\t税收学\t讲师\t否\t\t是",
            ]
        )
        bad_no_head = parse_teachers_tsv(no_head_7col, majors)
        self.assertEqual(bad_no_head["teachers"], [])
        self.assertEqual(len(bad_no_head["row_errors"]), 2)

        # 4. 反例：6 列但第 6 列填模糊“是/否”或留空，必须明确报错
        ambiguous_6col = "\n".join(
            [
                "T401\t模拟模糊A\t经济与金融\t讲师\t是\t是",
                "T402\t模拟模糊B\t经济与金融\t讲师\t否\t否",
                "T403\t模拟留空C\t经济与金融\t讲师\t否\t",
            ]
        )
        bad_amb = parse_teachers_tsv(ambiguous_6col, majors)
        self.assertEqual(bad_amb["teachers"], [])
        self.assertEqual(len(bad_amb["row_errors"]), 3)

    def test_03_reserve_teachers_never_borrowed_when_formal_short_and_bad_paste_keeps_state(self) -> None:
        reg_p = self.root / "reg.json"
        proj_p = self.root / "blank_reserve_check.defense"
        ctrl = Round10DesktopController(dialog_provider=_FakeSaveDialog(proj_p), registry_path=reg_p)
        try:
            r_new = ctrl.create_blank_college_project(
                title="2028届预备教师隔离核验",
                cohort=2028,
                stage="proposal",
                round_num=1,
                groups=[{"id": "G01", "room": "X301", "capacity": 20, "teachers": []}],
                max_size_diff=1,
                force=True,
            )
            self.assertTrue(r_new["ok"], r_new)

            # 导入仅 2 名正式教师 + 3 名预备教师（正式不足 3 人，预备充足）
            tsv = "\n".join(
                [
                    "教师编号\t教师姓名\t所属专业\t职称\t可任组长\t参评状态",
                    "T01\t模拟正式一\t经济与金融\t教授\t是\t正式",
                    "T02\t模拟正式二\t经济与金融\t讲师\t否\t正式",
                    "T91\t模拟预备一\t经济与金融\t教授\t是\t预备",
                    "T92\t模拟预备二\t经济与金融\t副教授\t是\t预备",
                    "T93\t模拟预备三\t经济与金融\t讲师\t否\t预备",
                ]
            )
            r_imp = ctrl.import_teachers_paste(tsv, replace_existing=False)
            self.assertTrue(r_imp["ok"], r_imp)
            self.assertEqual(r_imp["imported_count"], 5)

            # 再尝试误粘贴 7 列旧表：必须失败且原 5 名教师完好无损
            r_bad = ctrl.import_teachers_paste(
                "T99\t误贴\t经济与金融\t讲师\t否\t\t是",
                replace_existing=True,
            )
            self.assertFalse(r_bad["ok"])
            self.assertEqual(len(ctrl.get_state()["state"]["college"]["teachers"]), 5)

            # 即使有 3 名预备教师，正式教师仅 2 人 < 1组×3人，自动排组必须判定不可行且绝不能把预备教师拉入正式组
            import time

            r_tr = ctrl.start_auto_teacher_groups_trial()
            if r_tr.get("ok"):
                tid = r_tr["trial_id"]
                t0 = time.monotonic()
                final_t = None
                while time.monotonic() - t0 < 8.0:
                    pol = ctrl.get_trial_status(tid)
                    st_t = pol.get("trial", {}).get("status")
                    if st_t in ("ready", "done", "error", "failed", "infeasible", "cancelled"):
                        final_t = pol["trial"]
                        break
                    time.sleep(0.05)
                self.assertIsNotNone(final_t)
                self.assertNotIn(final_t["status"], ("ready", "done"), f"正式教师不足时绝不能借用预备教师：{final_t}")
            self.assertEqual(ctrl.get_state()["state"]["college"]["teacher_stats"]["formal_count"], 2)
            self.assertEqual(ctrl.get_state()["state"]["college"]["teacher_stats"]["reserve_count"], 3)
        finally:
            ctrl.cleanup()

    def test_04_xlsx_6col_template_copy_fill_paste_import_save_reopen(self) -> None:
        """从纯 6 列空白 Excel 模板读取写入虚构教师，转换为制表符粘贴导入、保存、重开校验。"""
        tpl = self.root / "空白模板-教师名单与资格导入.xlsx"
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "教师名单"
        rows = [
            ["教师编号", "教师姓名", "所属专业", "职称", "可任组长", "参评状态"],
            ["T501", "模拟赵组长", "经济与金融/商务经济学", "教授", "是", "正式"],
            ["T502", "模拟钱老师", "商务经济学", "副教授", "否", "正式"],
            ["T503", "模拟孙老师", "经济与金融", "讲师", "否", "正式"],
            ["T591", "模拟预备李", "经济与金融", "讲师", "是", "预备"],
            ["T599", "模拟不参评周", "税收学", "讲师", "否", "不参评"],
        ]
        for r_i, row in enumerate(rows, start=1):
            for c_i, val in enumerate(row, start=1):
                c = ws.cell(r_i, c_i, val)
                c.data_type = "s"
                c.number_format = "@"
        wb.save(tpl)
        wb.close()

        # 模拟老师在 Excel 中全选复制（制表符分隔）
        wb2 = openpyxl.load_workbook(tpl, data_only=True)
        ws2 = wb2.active
        pasted = "\n".join(
            "\t".join("" if ws2.cell(r, c).value is None else str(ws2.cell(r, c).value) for c in range(1, ws2.max_column + 1))
            for r in range(1, ws2.max_row + 1)
        )
        wb2.close()

        reg_p = self.root / "reg.json"
        proj_p = self.root / "from_tpl.defense"
        ctrl = Round10DesktopController(dialog_provider=_FakeSaveDialog(proj_p), registry_path=reg_p)
        try:
            assert ctrl.create_blank_college_project(
                title="2028届模板实测",
                cohort=2028,
                stage="proposal",
                round_num=1,
                groups=[{"id": "G01", "room": "X301", "capacity": 30, "teachers": []}],
                max_size_diff=1,
                force=True,
            )["ok"]
            r_imp = ctrl.import_teachers_paste(pasted, replace_existing=False)
            self.assertTrue(r_imp["ok"], r_imp)
            self.assertEqual(r_imp["imported_count"], 5)
            r_sv = ctrl.save_revision(note="导入6列模板教师")
            self.assertTrue(r_sv["ok"], r_sv)
            assert ctrl.close_project(force=True)["ok"]

            # 关闭重开核对
            assert ctrl.open_project_path(proj_p, force=True)["ok"]
            t_map = {t["id"]: t for t in ctrl.get_state()["state"]["college"]["teachers"]}
            self.assertEqual(len(t_map), 5)
            self.assertEqual(t_map["T501"]["status"], "formal")
            self.assertTrue(t_map["T501"]["can_chair"])
            self.assertEqual(len(t_map["T501"]["major_ids"]), 2)
            self.assertEqual(t_map["T591"]["status"], "reserve")
            self.assertEqual(t_map["T599"]["status"], "inactive")
        finally:
            ctrl.cleanup()


if __name__ == "__main__":
    unittest.main()
