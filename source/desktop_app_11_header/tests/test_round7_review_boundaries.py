"""第七轮补充修复（ROUND-07-REVIEW）高强度数据安全边界与正向测试套件。

全面覆盖：
1. P0 一：双窗口 + 真实跨进程子进程并发 + 发布前窗口期变更钩子：
   - 撤回授权/改不参加后，旧窗口 preview_export_summary / export_college_materials /
     preview_next_round_project / create_next_round_project 全部拦截返回 STALE_DISK_STATE 且零成品遗留；
   - 发布前终审窗口期（_before_publish_hook）发生磁盘变更时，临时文件自动清理，目标目录/子项目零成品遗留；
   - 正例：重新载入后全量导出因缺授权被拒（RESULT_PUBLISH_BLOCKED），部分发布时被撤权生结果与备注为空、
     其余 518 人完整准确；重建下一轮名单恰好 57 人逐号比对通过。
2. P0 二：未保存结果草稿全入口保护 + force=True 不默认丢弃 + 保存失败保留草稿与撤销栈 + 正常保存重开正例：
   - save_revision / open_project_path / restore_revision / create_blank_college_project /
     create_from_previous_cohort / save_as_college_project / close_project / reload_current_project /
     open_demo_college 均返回 UNSAVED_RESULT_DRAFT，原草稿与撤销栈完整保留。
3. P0 三：恢复历史版本单事务原子持久化结果快照 + 事务中断全回滚 + 无结果旧版不串入新成绩 + 备份重开：
   - 恢复带结果旧版 -> 关闭重开、历史查看、backup_project 备份副本重开均保留全部 3 份来源、决定、授权、关联与哈希校验；
   - 恢复无结果旧版 -> 绝不串入新成绩。
4. P0 四：生产控制器（Round7DesktopController / Round6DesktopController）严禁外部传 result_records 绕过授权；
   - 真实确认授权导出覆盖 student8 / advisor7 / advisor8 与普通分组表零成绩。
"""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import openpyxl

from desktop_app_11_header.college_rules.fixtures import build_scenario_58_3_mixed
from desktop_app_11_header.college_rules.storage import (
    backup_project,
    create_college_project,
    read_college_revision,
    verify_college_project,
)
from desktop_app_11_header.results_flow.models import DECISION_NOT_PARTICIPATE, DECISION_PARTICIPATE
from desktop_app_11_header.results_flow.storage import read_result_flow_state
from desktop_app_11_header.round6_controller import Round6DesktopController
from desktop_app_11_header.round7_controller import Round7DesktopController
from desktop_app_11_header.tests.test_round7_results_and_next_round import _solve_audit_save

REPO_ROOT = Path(__file__).resolve().parents[2]
DEMO_DIR = REPO_ROOT / "desktop_app_7" / "demo_projects"
DEMO_519 = DEMO_DIR / "demo_519_first_round.defense"
DEMO_58 = DEMO_DIR / "demo_58_three_sources.defense"


def _open_and_audit(path: Path) -> Round7DesktopController:
    c = Round7DesktopController()
    assert c.open_project_path(path)["ok"]
    assert c.run_independent_audit()["ok"]
    return c


class Round7ReviewBoundaryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="r7_review_bounds_")
        self.tmp_dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    # ------------------------------------------------------------------
    # P0 一：双窗口 + 跨进程 + 发布前窗口期变更 + 重新载入后 57 人/部分发布正例
    # ------------------------------------------------------------------

    def test_01_cross_process_and_before_publish_stale_guards_and_reload_positive(self) -> None:
        p519 = Path(shutil.copyfile(DEMO_519, self.tmp_dir / "cross_proc_519.defense"))
        win_a = _open_and_audit(p519)
        try:
            pv_a = win_a.preview_next_round_project()
            self.assertTrue(pv_a["ok"] and pv_a["plan"]["can_create"])
            expected_58 = [p["student_id"] for p in pv_a["plan"]["participants"]]
            self.assertEqual(len(expected_58), 58)
            revoked_sid = expected_58[0]

            # 1) 启动独立 Python 子进程（真实跨进程）撤回 revoked_sid 的公开授权并改为不参加
            worker_code = f"""
import sys
sys.path.insert(0, {str(REPO_ROOT)!r})
from desktop_app_11_header.round7_controller import Round7DesktopController
c = Round7DesktopController()
try:
    assert c.open_project_path({str(p519)!r})['ok']
    assert c.run_independent_audit()['ok']
    assert c.update_student_decision(
        {revoked_sid!r},
        publish_authorized=False,
        next_round_decision='not_participate',
        decision_basis='跨进程复核更正'
    )['ok']
    assert c.save_result_flow(note='跨进程撤权与移出二答')['ok']
finally:
    c.cleanup()
"""
            proc = subprocess.run(
                [sys.executable, "-c", worker_code],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)

            # 2) 旧窗口 A 的所有预览/导出/建项均须被磁盘一致性门禁拒绝，且不留任何成品
            r_pv_exp = win_a.preview_export_summary(templates=["student8"])
            self.assertFalse(r_pv_exp["ok"])
            self.assertEqual(r_pv_exp["error_code"], "STALE_DISK_STATE")

            out_stale = self.tmp_dir / "stale_export_out"
            r_exp = win_a.export_college_materials(output_dir=out_stale, templates=["student8"])
            self.assertFalse(r_exp["ok"])
            self.assertEqual(r_exp["error_code"], "STALE_DISK_STATE")
            self.assertFalse(out_stale.exists())

            r_pv_next = win_a.preview_next_round_project()
            self.assertFalse(r_pv_next["ok"])
            self.assertEqual(r_pv_next["error_code"], "STALE_DISK_STATE")

            child_stale = self.tmp_dir / "stale_child.defense"
            r_child = win_a.create_next_round_project(pv_a["preview_id"], output_path=child_stale)
            self.assertFalse(r_child["ok"])
            self.assertEqual(r_child["error_code"], "STALE_DISK_STATE")
            self.assertFalse(child_stale.exists())

            # 3) 正例：旧窗口 A 重新载入最新数据后，验证 518/519 授权边界与 57 人新名单
            self.assertTrue(win_a.reload_current_project()["ok"])
            self.assertTrue(win_a.run_independent_audit()["ok"])
            self.assertFalse(win_a._result_state.decisions[revoked_sid].publish_authorized)

            # 3a) 全量发布 student8 因 1 人缺授权被拒
            out_full_blk = self.tmp_dir / "full_blocked"
            r_full_blk = win_a.export_college_materials(
                output_dir=out_full_blk, templates=["student8"], allow_partial_publish=False
            )
            self.assertFalse(r_full_blk["ok"])
            self.assertEqual(r_full_blk["error_code"], "RESULT_PUBLISH_BLOCKED")
            self.assertFalse(out_full_blk.exists())

            # 3b) 允许部分发布时，被撤权学生的结果和备注必须为空，其余 518 人完整准确
            out_part = self.tmp_dir / "partial_ok"
            r_part = win_a.export_college_materials(
                output_dir=out_part,
                templates=["student8", "advisor7", "advisor8"],
                allow_partial_publish=True,
            )
            self.assertTrue(r_part["ok"] and r_part["verification"]["ok"], r_part)
            self.assertEqual(r_part["authorized_result_count"], 518)
            for f_item in r_part["export"]["files"]:
                wb = openpyxl.load_workbook(f_item["path"], read_only=True)
                ws = wb.active
                headers = [str(x or "") for x in next(ws.iter_rows(min_row=1, max_row=1, values_only=True))]
                id_i = headers.index("学号")
                res_i = headers.index("是否通过") if "是否通过" in headers else headers.index("答辩结果")
                note_i = headers.index("备注")
                found_revoked = False
                filled_others = 0
                for row in ws.iter_rows(min_row=2, values_only=True):
                    sid = str(row[id_i] or "")
                    if sid == revoked_sid:
                        found_revoked = True
                        self.assertEqual(str(row[res_i] or ""), "")
                        self.assertEqual(str(row[note_i] or ""), "")
                    else:
                        self.assertTrue(bool(str(row[res_i] or "").strip()))
                        filled_others += 1
                wb.close()
                self.assertTrue(found_revoked)
                self.assertEqual(filled_others, 518)

            # 3c) 重建下一轮名单恰好 57 人，逐学号比对不含 revoked_sid
            pv_57 = win_a.preview_next_round_project()
            self.assertTrue(pv_57["ok"] and pv_57["plan"]["can_create"])
            self.assertEqual(pv_57["plan"]["counts"]["participate"], 57)
            child_57 = self.tmp_dir / "child_57_ok.defense"
            cr_57 = win_a.create_next_round_project(
                pv_57["preview_id"], output_path=child_57, group_count=3, max_size_diff=1
            )
            self.assertTrue(cr_57["ok"], cr_57)
            child_ids = {s["id"] for s in read_college_revision(child_57)["snapshot"]["input"]["students"]}
            self.assertEqual(child_ids, set(expected_58) - {revoked_sid})

            # 4) 发布前窗口期并发变更测试（_before_publish_hook 模拟生成临时文件期间另一窗口改盘）
            win_b = _open_and_audit(p519)
            try:
                second_sid = expected_58[1]

                def _mutate_during_export() -> None:
                    assert win_b.update_student_decision(
                        second_sid,
                        publish_authorized=False,
                        decision_basis="发布窗口期撤权",
                    )["ok"]
                    assert win_b.save_result_flow(note="发布前并发撤权")["ok"]

                out_race = self.tmp_dir / "race_export"
                r_race_exp = win_a.export_college_materials(
                    output_dir=out_race,
                    templates=["student8"],
                    allow_partial_publish=True,
                    _before_publish_hook=_mutate_during_export,
                )
                self.assertFalse(r_race_exp["ok"])
                self.assertEqual(r_race_exp["error_code"], "STALE_DISK_STATE")
                self.assertFalse(out_race.exists(), "发布前终审失败绝不能遗留任何导出目录或文件")

                # 同步测创建子项目发布前窗口期变更
                self.assertTrue(win_a.reload_current_project()["ok"])
                self.assertTrue(win_a.run_independent_audit()["ok"])
                self.assertTrue(win_b.reload_current_project()["ok"])
                self.assertTrue(win_b.run_independent_audit()["ok"])
                pv_race = win_a.preview_next_round_project()
                self.assertTrue(pv_race["ok"])

                def _mutate_during_child_create() -> None:
                    assert win_b.update_student_decision(
                        second_sid,
                        next_round_decision=DECISION_NOT_PARTICIPATE,
                        decision_basis="建项窗口期移出",
                    )["ok"]
                    assert win_b.save_result_flow(note="建项前并发移出")["ok"]

                child_race = self.tmp_dir / "race_child.defense"
                r_race_child = win_a.create_next_round_project(
                    pv_race["preview_id"],
                    output_path=child_race,
                    group_count=3,
                    _before_publish_hook=_mutate_during_child_create,
                )
                self.assertFalse(r_race_child["ok"])
                self.assertEqual(r_race_child["error_code"], "STALE_DISK_STATE")
                self.assertFalse(child_race.exists(), "建项终审失败绝不能遗留过期子项目文件")
            finally:
                win_b.cleanup()
        finally:
            win_a.cleanup()

    # ------------------------------------------------------------------
    # P0 二：未保存结果草稿全入口保护（含 force=True 不默认丢弃 + 保存失败保草稿 + 正常保存重开）
    # ------------------------------------------------------------------

    def test_02_unsaved_result_draft_protected_across_all_paths_and_normal_save_reopen(self) -> None:
        p58 = Path(shutil.copyfile(DEMO_58, self.tmp_dir / "draft_guard_58.defense"))
        other = Path(shutil.copyfile(DEMO_519, self.tmp_dir / "other_519.defense"))
        c = _open_and_audit(p58)
        try:
            sid = next(iter(c._result_state.decisions))
            self.assertTrue(c.update_student_decision(sid, internal_note="KEEP-ME-DRAFT")["ok"])
            self.assertTrue(c._result_dirty)
            undo_before = len(c._result_undo_stack)
            self.assertGreaterEqual(undo_before, 1)

            def _assert_draft_intact(res: dict) -> None:
                self.assertFalse(res["ok"], f"应当拦截未保存结果草稿：{res}")
                self.assertEqual(res["error_code"], "UNSAVED_RESULT_DRAFT")
                self.assertTrue(c._result_dirty)
                self.assertEqual(c._result_state.decisions[sid].internal_note, "KEEP-ME-DRAFT")
                self.assertEqual(len(c._result_undo_stack), undo_before)

            # 所有入口即使传 force=True（未传 discard_result_draft=True）也必须拦截
            _assert_draft_intact(c.save_revision(note="不应丢草稿"))
            _assert_draft_intact(c.open_project_path(other, force=True))
            _assert_draft_intact(c.restore_revision(c._base_rev, force=True))
            _assert_draft_intact(
                c.create_blank_college_project(
                    title="新建测试",
                    cohort=2028,
                    stage="proposal",
                    round_num=1,
                    groups=[{"id": "G01", "room": "R101", "capacity": 20}],
                    force=True,
                )
            )
            _assert_draft_intact(
                c.create_from_previous_cohort(
                    source_path=other,
                    source_rev=None,
                    output_path=self.tmp_dir / "next_coh.defense",
                    title="跨届测试",
                    cohort=2028,
                    stage="proposal",
                    round_num=1,
                    force=True,
                )
            )
            _assert_draft_intact(c.save_as_college_project(output_path=self.tmp_dir / "save_as.defense"))
            _assert_draft_intact(c.close_project(force=True))
            _assert_draft_intact(c.reload_current_project(force=True))
            _assert_draft_intact(c.open_demo_college("58", force=True))

            # 模拟保存结果批次失败：草稿与撤销栈仍须 100% 完整保留
            def _boom() -> None:
                raise RuntimeError("模拟保存失败")

            r_fail = c.save_result_flow(note="模拟失败", _before_commit_hook=_boom)
            self.assertFalse(r_fail["ok"])
            self.assertTrue(c._result_dirty)
            self.assertEqual(c._result_state.decisions[sid].internal_note, "KEEP-ME-DRAFT")
            self.assertEqual(len(c._result_undo_stack), undo_before)

            # 正例：正常保存结果批次 -> 关闭 -> 重新打开 -> 确认持久化落盘且可正常保存分组与切换项目
            self.assertTrue(c.save_result_flow(note="正常保存草稿")["ok"])
            self.assertFalse(c._result_dirty)
            self.assertTrue(c.close_project()["ok"])
            self.assertTrue(c.open_project_path(p58)["ok"])
            self.assertEqual(c._result_state.decisions[sid].internal_note, "KEEP-ME-DRAFT")
            self.assertTrue(c.open_project_path(other)["ok"])
        finally:
            c.cleanup()

    # ------------------------------------------------------------------
    # P0 三：恢复历史版本单事务持久化 + 中断回滚 + 无结果旧版不串入新成绩 + 备份重开
    # ------------------------------------------------------------------

    def test_03_atomic_restore_persists_results_rollback_backup_and_no_leak_to_empty_rev(self) -> None:
        # 构造第 1 版（无分组无结果）、第 2 版（已排组 + 3 来源 + 确认与授权）、第 3 版（新分组无结果）
        snap, cfg = build_scenario_58_3_mixed()
        snap["meta"].update(cohort=2027, stage="proposal", round=2)
        db = self.tmp_dir / "restore_atomic.defense"
        create_college_project(db, snap, cfg, note="第1版无分组无结果")

        c = Round7DesktopController()
        try:
            self.assertTrue(c.open_project_path(db)["ok"])
            _solve_audit_save(c, note="第2版正式分组")
            rev2 = c._base_rev
            self.assertEqual(rev2, 2)

            sids = [s["id"] for s in c._snapshot["input"]["students"]]
            # 给第 2 版写入 3 份独立手工/来源记录 + 教师确认与授权
            for lbl in ("来源A", "来源B", "来源C"):
                self.assertTrue(
                    c.add_manual_result_entry(
                        sids[0],
                        raw_conclusion="通过" if lbl != "来源A" else "修改后通过",
                        raw_opinion=f"{lbl}原始意见",
                        source_label=lbl,
                    )["ok"]
                )
            self.assertTrue(
                c.update_student_decision(
                    sids[0],
                    final_conclusion="通过",
                    public_note="同意通过",
                    internal_note="INTERNAL-R2",
                    result_confirmed=True,
                    publish_authorized=True,
                    next_round_decision=DECISION_NOT_PARTICIPATE,
                    decision_basis="核对后确认",
                )["ok"]
            )
            self.assertTrue(c.save_result_flow(note="第2版结果与授权")["ok"])

            # 追加第 3 版新分组（无结果批次）
            self.assertTrue(c.save_revision(note="第3版无结果新分组")["ok"])
            self.assertEqual(c._base_rev, 3)
            self.assertEqual(len(c._result_state.sources), 0)

            # 1) 模拟恢复事务中断：版本号与结果批次数均必须完整回滚不变
            rev_before = read_college_revision(db)["rev"]
            batch_before = read_result_flow_state(db)["latest_batch_rev"]

            def _tx_fail() -> None:
                raise RuntimeError("模拟恢复事务中断")

            r_tx_fail = c.restore_revision(rev2, _before_commit_hook=_tx_fail)
            self.assertFalse(r_tx_fail["ok"])
            self.assertEqual(read_college_revision(db)["rev"], rev_before)
            self.assertEqual(read_result_flow_state(db)["latest_batch_rev"], batch_before)

            # 2) 正常恢复第 2 版 -> 生成第 4 版且在同一事务内持久化结果批次
            r_rest = c.restore_revision(rev2)
            self.assertTrue(r_rest["ok"], r_rest)
            self.assertEqual(c._base_rev, 4)
            self.assertEqual(len(c._result_state.sources), 3)

            # 关闭重开 + 完整性校验 + 在线备份后重开均 100% 保持 3 份来源、决定、授权与内部备注
            self.assertTrue(c.close_project()["ok"])
            self.assertTrue(verify_college_project(db)["has_result_flow"])

            bak_path = self.tmp_dir / "restore_backup.defense"
            backup_project(db, bak_path)
            for check_path in (db, bak_path):
                reopen = Round7DesktopController()
                try:
                    self.assertTrue(reopen.open_project_path(check_path)["ok"])
                    self.assertEqual(reopen._base_rev, 4)
                    self.assertEqual(len(reopen._result_state.sources), 3)
                    d0 = reopen._result_state.decisions[sids[0]]
                    self.assertEqual(d0.final_conclusion, "通过")
                    self.assertEqual(d0.public_note, "同意通过")
                    self.assertEqual(d0.internal_note, "INTERNAL-R2")
                    self.assertTrue(d0.result_confirmed)
                    self.assertTrue(d0.publish_authorized)
                    self.assertEqual(d0.next_round_decision, DECISION_NOT_PARTICIPATE)
                finally:
                    reopen.cleanup()

            # 3) 恢复无分组无结果的第 1 版 -> 生成第 5 版，绝不串入第 2 版的成绩或来源！
            self.assertTrue(c.open_project_path(db)["ok"])
            r_rest1 = c.restore_revision(1)
            self.assertTrue(r_rest1["ok"], r_rest1)
            self.assertEqual(c._base_rev, 5)
            self.assertEqual(len(c._result_state.sources), 0)
            self.assertFalse(c._result_state.decisions[sids[0]].result_confirmed)
            self.assertEqual(read_result_flow_state(db, grouping_rev=5)["matched_batch_rev"], 0)
        finally:
            c.cleanup()

    # ------------------------------------------------------------------
    # P0 四：生产控制器拒绝外部 result_records 绕过 + 真实授权导出正例
    # ------------------------------------------------------------------

    def test_04_production_controllers_reject_caller_result_records_and_authorized_export_ok(self) -> None:
        p58 = Path(shutil.copyfile(DEMO_58, self.tmp_dir / "noauth_58.defense"))

        # Round7DesktopController 与 Round6DesktopController 均拒绝外部直接传 result_records
        for cls in (Round7DesktopController, Round6DesktopController):
            ctrl = cls()
            try:
                self.assertTrue(ctrl.open_project_path(p58)["ok"])
                self.assertTrue(ctrl.run_independent_audit()["ok"])
                out_bad = self.tmp_dir / f"bad_{cls.__name__}"
                r = ctrl.export_college_materials(
                    output_dir=out_bad,
                    templates=["student8", "advisor7", "advisor8"],
                    result_records={"000001": {"result": "伪造通过", "note": ""}},
                )
                self.assertFalse(r["ok"])
                self.assertEqual(r["error_code"], "CALLER_RESULT_RECORDS_FORBIDDEN")
                self.assertFalse(out_bad.exists())
            finally:
                ctrl.cleanup()

        # 正例：通过真实确认与授权流程保存后，正常导出 student8 / advisor7 / advisor8 及普通分组表（零成绩）
        c7 = _open_and_audit(p58)
        try:
            for sid in c7._result_state.decisions:
                self.assertTrue(
                    c7.update_student_decision(
                        sid,
                        final_conclusion="通过",
                        public_note="准予通过",
                        internal_note="SECRET-INTERNAL-007",
                        result_confirmed=True,
                        publish_authorized=True,
                        next_round_decision=DECISION_NOT_PARTICIPATE,
                        decision_basis="全部核对通过",
                        include_state=False,
                    )["ok"]
                )
            self.assertTrue(c7.save_result_flow(note="全员确认并授权公开")["ok"])

            out_ok = self.tmp_dir / "auth_export_ok"
            r_ok = c7.export_college_materials(
                output_dir=out_ok,
                templates=["proposal_second", "sign_second", "student6", "student8", "advisor7", "advisor8"],
            )
            self.assertTrue(r_ok["ok"] and r_ok["verification"]["ok"], r_ok)
            self.assertEqual(r_ok["authorized_result_count"], 58)
            by_tpl = {f["template_key"]: Path(f["path"]) for f in r_ok["export"]["files"]}

            # 验证普通分组表与签到表物理不含任何结果与内部备注
            for plain_tpl in ("student6", "sign_second"):
                wb = openpyxl.load_workbook(by_tpl[plain_tpl], read_only=True)
                all_txt = "\n".join(
                    str(v)
                    for ws in wb.worksheets
                    for row in ws.iter_rows(values_only=True)
                    for v in row
                    if v is not None
                )
                wb.close()
                self.assertNotIn("准予通过", all_txt)
                self.assertNotIn("SECRET-INTERNAL-007", all_txt)
        finally:
            c7.cleanup()


if __name__ == "__main__":
    unittest.main(verbosity=2)
