"""第七轮第一阶段专项测试：单一生效历史来源模型与防跨阶段/跨次数误标。

完全指向 desktop_app_11_header 真实控制器与存储模块，保留原 docs/round-06/verify_history_sources.py 不变。
覆盖：
1. 三项核心对照（同来源补录、跨阶段拒绝、跨次数拒绝，与 Codex 脚本逻辑等价）；
2. 反向流程（原为开题一轮补毕业一轮）、跨届拦截、来源缺失与已混合无法追溯旧数据拦截；
3. 明确确认后切换来源：只启用 19 人，另 39 人标为缺少该轮历史、不改学生/锁/分组、保留旧版、
   保存重开一致、真实回避计数只计有效 19 人而不受已失活 39 人旧组长干扰；
4. 取消或拒绝时，原历史、审查状态、撤销栈与磁盘版本完全不变。
"""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import tempfile
import unittest

from desktop_app_11_header.college_rules.fixtures import build_scenario_58_3_mixed
from desktop_app_11_header.college_rules.models import HistoryLinkConfig
from desktop_app_11_header.college_rules.storage import create_college_project, read_college_revision
from desktop_app_11_header.college_rules.validator import validate_college_assignment
from desktop_app_11_header.round6_controller import Round6DesktopController
from desktop_app_11_header.tests.test_round6_review_import_guards import _make_block_history_xlsx, _solve_and_audit


class Round7Step1HistorySourcesTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="r7_hist_src_")
        self.tmp_dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _run_three_way_case(self, existing_stage: str, existing_round: int) -> bool:
        """与 docs/round-06/verify_history_sources.py 等价，指向 desktop_app_11_header 真实模块。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "demo.defense"
            source = Path(tmp) / "partial.xlsx"
            snap, cfg = build_scenario_58_3_mixed()
            snap["meta"].update(stage="defense", round=2)
            rows = snap["input"]["students"]
            t = cfg.teachers
            old = {s["id"]: t[0].id for s in rows}
            cfg.history_link = HistoryLinkConfig(
                checked=True,
                source_stage=existing_stage,
                source_round=existing_round,
                source_label="虚构历史",
                chair_by_student=old.copy(),
            )
            create_college_project(path, snap, cfg)
            block = dict(
                group_label="第一组",
                room="X101",
                teachers=[v.name for v in t[3:6]],
                students=[
                    dict(
                        id=s["id"],
                        name=s["name"],
                        advisor=t[6].name,
                        class_name=cfg.student_ext[s["id"]].class_name,
                    )
                    for s in rows[:19]
                ],
            )
            _make_block_history_xlsx(source, [block], mark_chair=True)
            c = Round6DesktopController()
            try:
                self.assertTrue(c.open_project_path(path)["ok"])
                pv = c.preview_excel_import(source)
                self.assertTrue(pv["ok"])
                self.assertEqual(pv["history_analysis"]["matched_count"], 19)
                opts = dict(
                    mode="import_history_chairs",
                    history_source_stage="proposal",
                    history_source_round=1,
                    history_merge_policy="merge",
                )
                result = c.apply_import_preview(pv["preview_id"], **opts)
                changed = (existing_stage, existing_round) != ("proposal", 1)
                if not result["ok"]:
                    self.assertEqual(result.get("error_code"), "HISTORY_SOURCE_MISMATCH")
                    return (
                        changed
                        and c._college_cfg.history_link.to_dict() == cfg.history_link.to_dict()
                        and read_college_revision(path)["rev"] == 1
                    )
                self.assertTrue(c.save_revision(note="虚构来源核验")["ok"])
                link = read_college_revision(path)["college_config"].history_link
                expected = {s["id"]: t[3].id for s in rows[:19]}
                return (
                    not changed
                    and link.chair_by_student == {**old, **expected}
                    and (link.source_stage, link.source_round) == ("proposal", 1)
                )
            finally:
                c.cleanup()

    def test_01_three_codex_history_source_checks_pass_on_desktop_app_11_header(self) -> None:
        checks = [
            self._run_three_way_case("proposal", 1),
            self._run_three_way_case("defense", 1),
            self._run_three_way_case("proposal", 2),
        ]
        self.assertEqual(checks, [True, True, True])

    def test_02_reverse_cross_stage_cross_cohort_unknown_and_mixed_all_blocked_preserving_audit_and_undo(self) -> None:
        path = self.tmp_dir / "reverse_and_unknown.defense"
        source = self.tmp_dir / "partial_19.xlsx"
        snap, cfg = build_scenario_58_3_mixed()
        snap["meta"].update(cohort=2027, stage="defense", round=2)
        rows = snap["input"]["students"]
        t = cfg.teachers
        old_58 = {s["id"]: t[0].id for s in rows}
        cfg.history_link = HistoryLinkConfig(
            checked=True,
            source_cohort=2027,
            source_stage="proposal",
            source_round=1,
            source_label="2027届第1次开题答辩",
            chair_by_student=old_58.copy(),
        )
        create_college_project(path, snap, cfg)
        block = dict(
            group_label="第一组",
            room="X102",
            teachers=[v.name for v in t[3:6]],
            students=[
                dict(
                    id=s["id"],
                    name=s["name"],
                    advisor=t[6].name,
                    class_name=cfg.student_ext[s["id"]].class_name,
                )
                for s in rows[:19]
            ],
        )
        _make_block_history_xlsx(source, [block], mark_chair=True)

        c = Round6DesktopController()
        try:
            self.assertTrue(c.open_project_path(path)["ok"])
            _solve_and_audit(c)
            self.assertTrue(c.save_revision(note="已排组通过校验")["ok"])
            self.assertTrue(c.run_independent_audit()["ok"])
            # 制造 1 条撤销记录，确保拒绝/取消不清空撤销栈也不破坏审查状态
            target_sid = rows[0]["id"]
            self.assertTrue(c.set_student_lock_manual(target_sid, True)["ok"])
            self.assertTrue(c.run_independent_audit()["ok"])
            st_before = c.get_state()["state"]
            self.assertTrue(st_before["status"]["audit_passed"])
            undo_before = st_before["manual"]["undo_count"]
            self.assertGreaterEqual(undo_before, 1)

            # 1) 反向跨阶段：原为 proposal/1，试图补录 19 人 defense/1 -> HISTORY_SOURCE_MISMATCH
            pv1 = c.preview_excel_import(source)
            r_rev = c.apply_import_preview(
                pv1["preview_id"],
                mode="import_history_chairs",
                history_source_cohort=2027,
                history_source_stage="defense",
                history_source_round=1,
                history_merge_policy="merge",
            )
            self.assertFalse(r_rev["ok"])
            self.assertEqual(r_rev["error_code"], "HISTORY_SOURCE_MISMATCH")
            self.assertEqual(r_rev["details"]["deactivated_count"], 39)
            self.assertTrue(c.get_state()["state"]["status"]["audit_passed"])
            self.assertEqual(c.get_state()["state"]["manual"]["undo_count"], undo_before)

            # 2) 跨届拦截：同阶段同次数但届别为 2026 != 2027 -> HISTORY_SOURCE_MISMATCH
            r_coh = c.apply_import_preview(
                pv1["preview_id"],
                mode="import_history_chairs",
                history_source_cohort=2026,
                history_source_stage="proposal",
                history_source_round=1,
                history_merge_policy="merge",
            )
            self.assertFalse(r_coh["ok"])
            self.assertEqual(r_coh["error_code"], "HISTORY_SOURCE_MISMATCH")

            # 3) 取消预览不改任何状态
            self.assertTrue(c.cancel_import_preview(pv1["preview_id"])["ok"])
            self.assertTrue(c.get_state()["state"]["status"]["audit_passed"])
            self.assertEqual(c.get_state()["state"]["manual"]["undo_count"], undo_before)

            # 4) 来源未知（缺失 stage/round）禁止默认 merge -> HISTORY_SOURCE_UNKNOWN
            c._college_cfg.history_link.source_stage = ""
            c._college_cfg.history_link.source_round = None
            pv_unk = c.preview_excel_import(source)
            self.assertTrue(pv_unk["history_analysis"]["existing_source_unknown"])
            r_unk = c.apply_import_preview(
                pv_unk["preview_id"],
                mode="import_history_chairs",
                history_source_stage="proposal",
                history_source_round=1,
                history_merge_policy="merge",
            )
            self.assertFalse(r_unk["ok"])
            self.assertEqual(r_unk["error_code"], "HISTORY_SOURCE_UNKNOWN")

            # 5) 已混合且无法追溯的旧数据禁止继续 merge -> HISTORY_SOURCE_MIXED_UNTRACEABLE
            c._college_cfg.history_link.source_stage = "proposal"
            c._college_cfg.history_link.source_round = 1
            c._college_cfg.history_link.source_mixed_untraceable = True
            pv_mix = c.preview_excel_import(source)
            self.assertTrue(pv_mix["history_analysis"]["existing_source_mixed_untraceable"])
            self.assertIn("混合来源", pv_mix["history_analysis"]["mixed_warning"])
            r_mix = c.apply_import_preview(
                pv_mix["preview_id"],
                mode="import_history_chairs",
                history_source_stage="proposal",
                history_source_round=1,
                history_merge_policy="merge",
            )
            self.assertFalse(r_mix["ok"])
            self.assertEqual(r_mix["error_code"], "HISTORY_SOURCE_MIXED_UNTRACEABLE")
        finally:
            c.cleanup()

    def test_03_confirm_switch_source_activates_only_19_marks_39_missing_and_avoids_old_interference(self) -> None:
        path = self.tmp_dir / "switch_source_58.defense"
        source = self.tmp_dir / "proposal_19.xlsx"
        snap, cfg = build_scenario_58_3_mixed()
        snap["meta"].update(cohort=2027, stage="defense", round=2)
        rows = snap["input"]["students"]
        t = cfg.teachers

        # 先构造已排组保存的第 1 版，原有历史为 defense/1（58 人均为各组当前组长）
        create_college_project(path, snap, cfg)
        c = Round6DesktopController()
        try:
            self.assertTrue(c.open_project_path(path)["ok"])
            _solve_and_audit(c)
            # 获取当前实际各组组长，把后 39 人的旧 defense/1 历史设为他们当前的真实组长（故意制造旧历史软冲突）
            assigns = deepcopy(c._snapshot["result"]["assignments"])
            old_map = {}
            for s in rows:
                gid = assigns[s["id"]]
                old_map[s["id"]] = c._college_cfg.group_ext[gid].chair_id
            c._college_cfg.history_link = HistoryLinkConfig(
                checked=True,
                source_cohort=2027,
                source_stage="defense",
                source_round=1,
                source_label="2027届第1次毕业论文答辩",
                chair_by_student=old_map,
            )
            # 锁定第 1 名学生，确认切换来源不动锁、不动学生、不动分组
            locked_sid = rows[0]["id"]
            self.assertTrue(c.set_student_lock_manual(locked_sid, True)["ok"])
            self.assertTrue(c.run_independent_audit()["ok"])
            self.assertTrue(c.save_revision(note="含旧一轮毕业历史")["ok"])
            rev_before = read_college_revision(path)["rev"]

            # 切换前：58 人全部命中原组长软冲突（重复组长计数 = 58）
            val_before = validate_college_assignment(
                c._college_cfg,
                c._snapshot["input"]["groups"],
                c._snapshot["input"]["students"],
                c._snapshot["result"]["assignments"],
            )
            self.assertEqual(val_before["metrics"]["history_chair_repeat_count"], 58)
            self.assertEqual(val_before["metrics"]["history_checked_students"], 58)
            self.assertEqual(val_before["metrics"]["history_unchecked_students"], 0)

            # 准备仅含前 19 人的开题一轮历史，组长用 t[3]
            block = dict(
                group_label="第一组",
                room="X201",
                teachers=[v.name for v in t[3:6]],
                students=[
                    dict(
                        id=s["id"],
                        name=s["name"],
                        advisor=t[6].name,
                        class_name=c._college_cfg.student_ext[s["id"]].class_name,
                    )
                    for s in rows[:19]
                ],
            )
            _make_block_history_xlsx(source, [block], mark_chair=True)
            orig_students = deepcopy(c._snapshot["input"]["students"])
            orig_assigns = deepcopy(c._snapshot["result"]["assignments"])

            pv = c.preview_excel_import(source)
            self.assertTrue(pv["ok"])
            self.assertEqual(pv["history_analysis"]["deactivated_on_switch_count"], 39)

            # 未确认切换 -> CONFIRM_HISTORY_REPLACE_REQUIRED
            r_no_conf = c.apply_import_preview(
                pv["preview_id"],
                mode="import_history_chairs",
                history_source_cohort=2027,
                history_source_stage="proposal",
                history_source_round=1,
                history_merge_policy="replace",
                confirm_switch_source=False,
            )
            self.assertFalse(r_no_conf["ok"])
            self.assertEqual(r_no_conf["error_code"], "CONFIRM_HISTORY_REPLACE_REQUIRED")

            # 明确确认切换 -> 仅启用前 19 人，后 39 人移除（标为缺少该轮历史）
            r_sw = c.apply_import_preview(
                pv["preview_id"],
                mode="import_history_chairs",
                history_source_cohort=2027,
                history_source_stage="proposal",
                history_source_round=1,
                history_merge_policy="replace",
                confirm_switch_source=True,
            )
            self.assertTrue(r_sw["ok"], r_sw.get("message"))
            self.assertTrue(r_sw["switched_source"])
            self.assertEqual(r_sw["total_history_chairs"], 19)
            self.assertEqual(r_sw["deactivated_count"], 39)
            self.assertEqual(r_sw["missing_history_count"], 39)

            # 学生、锁定与当前分组完全不变
            self.assertEqual(c._snapshot["input"]["students"], orig_students)
            self.assertEqual(c._snapshot["result"]["assignments"], orig_assigns)

            # 校验回避计数：后 39 人不再受旧 defense/1 组长干扰，冲突数上限必 <= 19
            val_after = validate_college_assignment(
                c._college_cfg,
                c._snapshot["input"]["groups"],
                c._snapshot["input"]["students"],
                c._snapshot["result"]["assignments"],
            )
            expected_repeats = sum(
                1
                for s in rows[:19]
                if c._college_cfg.group_ext[orig_assigns[s["id"]]].chair_id == t[3].id
            )
            self.assertEqual(val_after["metrics"]["history_chair_repeat_count"], expected_repeats)
            self.assertLessEqual(val_after["metrics"]["history_chair_repeat_count"], 19)
            self.assertEqual(val_after["metrics"]["history_checked_students"], 19)
            self.assertEqual(val_after["metrics"]["history_unchecked_students"], 39)
            self.assertEqual(val_after["metrics"]["history_status"], "partial_checked")

            # 保存新版本并重新打开：旧版本仍在，新版本仅保留 19 人且标明 proposal/1
            self.assertTrue(c.run_independent_audit()["ok"])
            self.assertTrue(c.save_revision(note="确认切换为开题一轮单一来源")["ok"])
            self.assertEqual(read_college_revision(path, rev=rev_before)["college_config"].history_link.source_stage, "defense")
            self.assertEqual(len(read_college_revision(path, rev=rev_before)["college_config"].history_link.chair_by_student), 58)

            self.assertTrue(c.close_project()["ok"])
            self.assertTrue(c.open_project_path(path)["ok"])
            reloaded_hl = c._college_cfg.history_link
            self.assertEqual(reloaded_hl.source_cohort, 2027)
            self.assertEqual(reloaded_hl.source_stage, "proposal")
            self.assertEqual(reloaded_hl.source_round, 1)
            self.assertEqual(len(reloaded_hl.chair_by_student), 19)
            for s in rows[19:]:
                self.assertNotIn(s["id"], reloaded_hl.chair_by_student)
        finally:
            c.cleanup()


if __name__ == "__main__":
    unittest.main(verbosity=2)
