"""第八轮补充修复（ROUND-08-REVIEW）高强度边界、跨窗口/跨进程与故障恢复测试套件。

严格对齐 docs/ROUND-08-REVIEW.md 全部增补验收要求：
1. 换机恢复后按 project_id 优先解析有效父项目：
   - 原路径仍在（第 3 版）且恢复后父项目更新至第 4 版 -> 子项目看到第 4 版且创建时原版不变；
   - 父项目仅更新结果批次（分组版本不变）-> 子项目精准看到最新结果批次差异；
   - 原路径不可用（已删）-> 依然精准命中恢复后父项目；
   - 同名不同编号文件 -> 拒绝误认（project_id_mismatch）；
   - 同号多副本 / 同号分叉 -> 拒绝按时间猜测（ambiguous_candidates / forked）；
   - 只恢复子项目（原路径仍在磁盘）-> 明确提示父项目缺失（missing），绝不偷读旧电脑路径。
2. 多窗口 + 真实跨进程归档协调：
   - 进程 A 归档后，已打开窗口 B 的全部写入口（分组保存、恢复、结果批次、决定修改、手调、
     导入、专业/规则/秘书修改、锁定）均被实时拦截并返回 PROJECT_ARCHIVED_READ_ONLY；
   - 拦截后保留 B 本地编辑，原件字节与版数不变；明确解除归档后立即恢复写入；旧格式仍只读。
3. 恢复登记第 1 / 中间 / 末项失败回滚、并发新增保护、回滚异常诚实提示与原位置重试正例。
4. 独占发布防覆盖（首项/中间项冲突保留外部同名文件、零 os.replace）、禁止交接介质子目录作目标与不支持独占发布降级拒绝。
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from desktop_app_11_header.archive_handover.handover import (
    export_handover_bundle,
    preview_handover_restore,
    restore_handover_bundle,
)
from desktop_app_11_header.archive_handover.registry import ArchiveProjectRegistry
from desktop_app_11_header.college_rules.storage import read_college_revision
from desktop_app_11_header.results_flow.next_round import inspect_child_parent_diff
from desktop_app_11_header.results_flow.storage import read_result_flow_state
from desktop_app_11_header.round8_controller import Round8DesktopController

REPO_ROOT = Path(__file__).resolve().parents[2]
SAMPLE_DIR = REPO_ROOT / "desktop_app_8" / "sample_handover"
BUNDLE_ABC = SAMPLE_DIR / "handover_ABC"
BUNDLE_B_ONLY = SAMPLE_DIR / "handover_B_only"
DEMO_58 = REPO_ROOT / "desktop_app_7" / "demo_projects" / "demo_58_three_sources.defense"
LEGACY_DEMO_519 = REPO_ROOT / "docs" / "ui-e" / "demo-519.defense"


class Round8ReviewEdgesTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="r8_review_edges_")
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _ctrl(self, name: str) -> Round8DesktopController:
        return Round8DesktopController(registry_path=self.root / f"{name}.json")

    # ------------------------------------------------------------------
    # 问题 1：按项目编号解析父项目全矩阵（原路径仍在/不可用/仅改结果批次/同名不同号/分叉/多候选/仅恢复子项目）
    # ------------------------------------------------------------------

    def test_01_parent_resolution_full_matrix_after_restore(self) -> None:
        c = self._ctrl("p1")
        try:
            fresh = self.root / "fresh_work"
            r = c.execute_restore_handover(BUNDLE_ABC, fresh)
            self.assertTrue(r["ok"], r)
            items = c.registry.list_projects()["items"]
            child = next(e for e in items if e["parent_status"] == "linked")
            parent_path = Path(child["parent_entries"][0]["path"])
            child_path = Path(child["path"])

            # 1a) 原电脑路径仍存在（sample_handover/work_projects/A... 第 3 版），
            # 在恢复后的父项目仅更新结果批次（不改分组版）-> 子项目应立刻看到最新结果批次变化
            ed = self._ctrl("p1")
            try:
                self.assertTrue(ed.open_project_path(parent_path, force=True)["ok"])
                self.assertTrue(ed.run_independent_audit()["ok"])
                st_p = ed.get_state()["state"]
                sid0 = st_p["students"][0]["id"]
                orig_batch = int(read_result_flow_state(parent_path)["latest_batch_rev"])
                self.assertTrue(
                    ed.update_student_decision(sid0, internal_note="换机后仅更新结果批次")["ok"]
                )
                self.assertTrue(ed.save_result_flow(note="换机后新增结果批次")["ok"])
            finally:
                ed.cleanup()

            self.assertTrue(c.open_project_path(child_path, force=True)["ok"])
            diff_batch = c._child_parent_diff_info or {}
            self.assertTrue(diff_batch.get("parent_accessible"))
            self.assertTrue(diff_batch.get("has_parent_diff"))
            self.assertEqual(diff_batch.get("parent_grouping_rev_at_creation"), 3)
            self.assertEqual(diff_batch.get("parent_grouping_rev_latest"), 3)
            self.assertEqual(diff_batch.get("parent_result_batch_at_creation"), orig_batch)
            self.assertEqual(diff_batch.get("parent_result_batch_latest"), orig_batch + 1)
            self.assertEqual(Path(diff_batch["resolved_parent_path"]).resolve(), parent_path.resolve())

            # 1b) 再在恢复后父项目追加第 4 版分组 -> 列表与打开子项目均看到第 4 版且创建时原版仍为 3
            ed2 = self._ctrl("p1")
            try:
                self.assertTrue(ed2.open_project_path(parent_path, force=True)["ok"])
                self.assertTrue(ed2.run_independent_audit()["ok"])
                g1 = ed2.get_state()["state"]["groups"][0]["id"]
                self.assertTrue(ed2.update_group_staff(g1, secretary="换机后第4版秘书")["ok"])
                self.assertTrue(ed2.run_independent_audit()["ok"])
                self.assertTrue(ed2.save_revision(note="换机后第4版")["ok"])
            finally:
                ed2.cleanup()

            self.assertTrue(c.open_project_path(child_path, force=True)["ok"])
            diff_rev4 = c._child_parent_diff_info or {}
            self.assertEqual(diff_rev4.get("parent_grouping_rev_at_creation"), 3)
            self.assertEqual(diff_rev4.get("parent_grouping_rev_latest"), 4)
            self.assertTrue(diff_rev4.get("has_parent_diff"))

            # 1c) 同号多候选（未分叉）-> 不按时间猜测，返回 ambiguous_candidates
            dup_parent = self.root / "dup_parent_copy.defense"
            shutil.copyfile(parent_path, dup_parent)
            reg_dup = c.register_project_files([dup_parent])
            self.assertTrue(reg_dup["ok"])
            dup_entry_id = reg_dup["registered"][0]["entry_id"]

            self.assertTrue(c.open_project_path(child_path, force=True)["ok"])
            diff_amb = c._child_parent_diff_info or {}
            self.assertFalse(diff_amb.get("parent_accessible"))
            self.assertEqual(diff_amb.get("parent_status"), "ambiguous_candidates")
            self.assertEqual(diff_amb.get("parent_grouping_rev_at_creation"), 3)

            # 1d) 同号分叉（对 dup_parent 和 parent_path 在第 5 版各写不同内容）-> 返回 forked
            for p_branch, sec_txt in ((parent_path, "主线第5版"), (dup_parent, "分叉第5版")):
                cb = self._ctrl("p1")
                try:
                    self.assertTrue(cb.open_project_path(p_branch, force=True)["ok"])
                    g1_b = cb.get_state()["state"]["groups"][0]["id"]
                    self.assertTrue(cb.update_group_staff(g1_b, secretary=sec_txt)["ok"])
                    self.assertTrue(cb.run_independent_audit()["ok"])
                    self.assertTrue(cb.save_revision(note=sec_txt)["ok"])
                finally:
                    cb.cleanup()

            self.assertTrue(c.open_project_path(child_path, force=True)["ok"])
            diff_fork = c._child_parent_diff_info or {}
            self.assertFalse(diff_fork.get("parent_accessible"))
            self.assertEqual(diff_fork.get("parent_status"), "forked")

            # 移出分叉副本后应重新恢复唯一指向 parent_path（第 5 版）
            self.assertTrue(c.remove_archive_project(dup_entry_id)["ok"])
            self.assertTrue(c.open_project_path(child_path, force=True)["ok"])
            diff_back = c._child_parent_diff_info or {}
            self.assertTrue(diff_back.get("parent_accessible"))
            self.assertEqual(diff_back.get("parent_grouping_rev_latest"), 5)

            # 1e) 同名不同编号核验：直接把 C 文件当作父路径传入 inspect_child_parent_diff -> project_id_mismatch
            other_c = next(
                Path(e["path"]) for e in items if e["stage"] == "defense"
            )
            mismatch_info = inspect_child_parent_diff(child_path, parent_path=other_c)
            self.assertFalse(mismatch_info.get("parent_accessible"))
            self.assertEqual(mismatch_info.get("parent_status"), "project_id_mismatch")

            # 1f) 只恢复子项目（BUNDLE_B_ONLY 恢复到全新目录与新索引，即使旧电脑原路径 A 仍在磁盘）-> 报 missing 不偷读旧路径
            c_only_b = self._ctrl("only_b")
            try:
                out_b = self.root / "fresh_b_only"
                rb = c_only_b.execute_restore_handover(BUNDLE_B_ONLY, out_b)
                self.assertTrue(rb["ok"], rb)
                b_restored_path = Path(rb["restored_paths"][0])
                self.assertTrue(c_only_b.open_project_path(b_restored_path, force=True)["ok"])
                diff_only_b = c_only_b._child_parent_diff_info or {}
                self.assertFalse(diff_only_b.get("parent_accessible"))
                self.assertEqual(diff_only_b.get("parent_status"), "missing")
                self.assertEqual(diff_only_b.get("parent_grouping_rev_at_creation"), 3)
            finally:
                c_only_b.cleanup()

            # 1g) 原路径彻底不可用（复制并删除原电脑目录后，再从该目录导出的交接包恢复到干净新目录）
            ephemeral_old = self.root / "ephemeral_old_pc"
            ephemeral_old.mkdir(parents=True, exist_ok=True)
            ep_a = ephemeral_old / "A.defense"
            ep_b = ephemeral_old / "B.defense"
            shutil.copyfile(parent_path, ep_a)
            shutil.copyfile(child_path, ep_b)
            ep_bundle = self.root / "ephemeral_bundle"
            self.assertTrue(export_handover_bundle([ep_a, ep_b], ep_bundle, confirm_unencrypted_privacy=True)["ok"])
            shutil.rmtree(ephemeral_old)
            self.assertFalse(ephemeral_old.exists())

            c_gone = self._ctrl("old_gone")
            try:
                out_gone = self.root / "restored_old_gone"
                self.assertTrue(c_gone.execute_restore_handover(ep_bundle, out_gone)["ok"])
                gone_items = c_gone.registry.list_projects()["items"]
                gone_child = next(e for e in gone_items if e["parent_status"] == "linked")
                gone_parent = Path(gone_child["parent_entries"][0]["path"])
                self.assertTrue(c_gone.open_project_path(gone_child["path"], force=True)["ok"])
                diff_gone = c_gone._child_parent_diff_info or {}
                self.assertTrue(diff_gone.get("parent_accessible"))
                self.assertEqual(Path(diff_gone["resolved_parent_path"]).resolve(), gone_parent.resolve())
                self.assertEqual(diff_gone.get("parent_grouping_rev_latest"), read_college_revision(gone_parent)["rev"])
            finally:
                c_gone.cleanup()
        finally:
            c.cleanup()

    # ------------------------------------------------------------------
    # 问题 2：多窗口 + 真实跨进程归档实时拦截全写入口、保留本地编辑、解除后恢复写入与旧版只读不变
    # ------------------------------------------------------------------

    def test_02_cross_window_and_cross_process_archive_guards(self) -> None:
        reg_path = self.root / "shared_arch.json"
        proj_path = self.root / "shared_58.defense"
        shutil.copyfile(DEMO_58, proj_path)

        win_a = Round8DesktopController(registry_path=reg_path)
        win_b = Round8DesktopController(registry_path=reg_path)
        try:
            self.assertTrue(win_a.open_project_path(proj_path, force=True)["ok"])
            entry = win_a.register_current_project()["entry"]

            # 窗口 B 在归档前打开并做本地未保存修改（改秘书）+ 通过独立审查
            self.assertTrue(win_b.open_project_path(proj_path, force=True)["ok"])
            st_b = win_b.get_state()["state"]
            g1 = st_b["groups"][0]["id"]
            sid0 = st_b["students"][0]["id"]
            other_g = next(g["id"] for g in st_b["groups"] if g["id"] != st_b["students"][0]["group_id"])
            self.assertTrue(win_b.update_group_staff(g1, secretary="窗口B本地未保存秘书")["ok"])
            self.assertTrue(win_b.run_independent_audit()["ok"])
            # 顺手生成一个手动预览与一个导入预览（准备在归档后尝试应用）
            pv_m = win_b.preview_manual_move(sid0, other_g)
            self.assertTrue(pv_m["ok"])

            # 使用独立 Python 子进程（真实跨进程）将该项目标记为归档只读
            worker_archive = f"""
import sys
sys.path.insert(0, {str(REPO_ROOT)!r})
from desktop_app_11_header.round8_controller import Round8DesktopController
c = Round8DesktopController(registry_path={str(reg_path)!r})
try:
    r = c.set_archive_project_archived({entry['entry_id']!r}, True)
    assert r['ok'], r
finally:
    c.cleanup()
"""
            proc = subprocess.run([sys.executable, "-c", worker_archive], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

            before_bytes = proj_path.read_bytes()
            before_rev = read_college_revision(proj_path)["rev"]

            # 窗口 B 未刷新任何状态，直接调用全部写入口 -> 全部必须实时拦截为 PROJECT_ARCHIVED_READ_ONLY
            for label, res in (
                ("save_revision", win_b.save_revision(note="不应写入")),
                ("restore_revision", win_b.restore_revision(1)),
                ("save_result_flow", win_b.save_result_flow(note="不应写入结果")),
                ("update_student_decision", win_b.update_student_decision(sid0, internal_note="不应修改")),
                ("confirm_manual_preview", win_b.confirm_manual_preview(pv_m["preview"]["preview_id"])),
                ("set_student_lock_manual", win_b.set_student_lock_manual(sid0, True)),
                ("update_group_staff", win_b.update_group_staff(g1, secretary="不应覆盖")),
                ("update_rule_settings", win_b.update_rule_settings(2)),
                ("upsert_major", win_b.upsert_major({"name": "不应新增专业", "short_name": "否", "aliases": [], "enabled": True})),
                ("apply_import_preview", win_b.apply_import_preview("FAKE-PREVIEW-ID")),
            ):
                self.assertFalse(res["ok"], f"{label} 应被归档拦截：{res}")
                self.assertEqual(res["error_code"], "PROJECT_ARCHIVED_READ_ONLY", f"{label}: {res}")

            # 确认拦截后原件字节与版数零变化，且窗口 B 本地未保存编辑完整保留
            self.assertEqual(proj_path.read_bytes(), before_bytes)
            self.assertEqual(read_college_revision(proj_path)["rev"], before_rev)
            st_after_blk = win_b.get_state()["state"]
            self.assertTrue(st_after_blk["status"]["dirty"])
            self.assertTrue(st_after_blk["status"]["is_archived_readonly"])
            g1_view = next(g for g in st_after_blk["groups"] if g["id"] == g1)
            self.assertEqual(g1_view["secretary"], "窗口B本地未保存秘书")

            # 另一进程明确解除归档 -> 窗口 B 立即可保存原有本地编辑为新版本
            worker_unarchive = f"""
import sys
sys.path.insert(0, {str(REPO_ROOT)!r})
from desktop_app_11_header.round8_controller import Round8DesktopController
c = Round8DesktopController(registry_path={str(reg_path)!r})
try:
    r = c.set_archive_project_archived({entry['entry_id']!r}, False)
    assert r['ok'], r
finally:
    c.cleanup()
"""
            proc2 = subprocess.run([sys.executable, "-c", worker_unarchive], capture_output=True, text=True)
            self.assertEqual(proc2.returncode, 0, proc2.stdout + proc2.stderr)

            r_ok_save = win_b.save_revision(note="解除归档后保存窗口B编辑")
            self.assertTrue(r_ok_save["ok"], r_ok_save)
            self.assertEqual(read_college_revision(proj_path)["rev"], before_rev + 1)

            # 旧格式项目：即使先归档再明确解除归档，依然保持 LEGACY_READ_ONLY
            leg_path = self.root / "legacy_519.defense"
            shutil.copyfile(LEGACY_DEMO_519, leg_path)
            leg_ent = win_a.register_project_files([leg_path])["registered"][0]
            self.assertTrue(win_a.set_archive_project_archived(leg_ent["entry_id"], True)["ok"])
            self.assertTrue(win_a.set_archive_project_archived(leg_ent["entry_id"], False)["ok"])
            self.assertTrue(win_b.open_project_path(leg_path, force=True)["ok"])
            r_leg = win_b.save_revision(note="旧格式绝不可写")
            self.assertFalse(r_leg["ok"])
            self.assertEqual(r_leg["error_code"], "LEGACY_READ_ONLY")
        finally:
            win_a.cleanup()
            win_b.cleanup()

    # ------------------------------------------------------------------
    # 问题 3：第 1 / 中间 / 末项登记失败精确回滚 + 保护已有与其他进程并发新增条目 + 诚实回滚失败提示 + 原位置重试
    # ------------------------------------------------------------------

    def test_03_restore_registry_failure_first_middle_last_concurrent_and_retry(self) -> None:
        # 准备一个已有无关项目预先登记在索引中，检验回滚绝不波及它
        pre_existing = self.root / "pre_existing_58.defense"
        shutil.copyfile(DEMO_58, pre_existing)

        for fail_on_call in (1, 2, 3):
            c = self._ctrl(f"rb_case_{fail_on_call}")
            try:
                pre_ent = c.register_project_files([pre_existing])["registered"][0]
                out_dir = self.root / f"restore_fail_{fail_on_call}"

                orig_register = c.registry.register_project
                call_n = 0
                concurrent_added_path = self.root / f"concurrent_other_{fail_on_call}.defense"
                shutil.copyfile(DEMO_58, concurrent_added_path)
                concurrent_entry_id: list[str] = []

                def _inject_fail(*args, **kwargs):
                    nonlocal call_n
                    call_n += 1
                    # 模拟在恢复登记中途，另一独立窗口/进程并发向同一索引登记了一条新项目
                    if call_n == fail_on_call:
                        other_reg = ArchiveProjectRegistry(registry_path=c.registry.registry_path)
                        cr = other_reg.register_project(concurrent_added_path)
                        if cr.get("ok"):
                            concurrent_entry_id.append(cr["entry"]["entry_id"])
                        return {"ok": False, "message": f"模拟第 {fail_on_call} 项登记失败"}
                    return orig_register(*args, **kwargs)

                with patch.object(c.registry, "register_project", _inject_fail):
                    res = c.execute_restore_handover(BUNDLE_ABC, out_dir)

                self.assertFalse(res["ok"])
                self.assertEqual(call_n, fail_on_call)
                # 1) 目标恢复目录内不留任何 .defense 半成品
                self.assertEqual(list(out_dir.glob("*.defense")), [])
                # 2) 本次新增项被全部精确撤销，但已有条目与并发新增条目 100% 完好无损
                remaining_ids = {e["entry_id"] for e in c.registry.list_projects()["items"]}
                self.assertIn(pre_ent["entry_id"], remaining_ids)
                self.assertIn(concurrent_entry_id[0], remaining_ids)
                self.assertEqual(len(remaining_ids), 2)
                # 3) 解除故障后原位置预览通过并可直接重试成功
                pv_retry = c.preview_restore_handover(BUNDLE_ABC, out_dir)
                self.assertTrue(pv_retry["ok"] and pv_retry["can_restore"], pv_retry)
                res_retry = c.execute_restore_handover(BUNDLE_ABC, out_dir)
                self.assertTrue(res_retry["ok"], res_retry)
                self.assertEqual(res_retry["restored_count"], 3)
                self.assertEqual(len(c.registry.list_projects()["items"]), 5)
            finally:
                c.cleanup()

        # 额外验证：若回滚自身也失败，绝不能误报“现有索引未受影响”，须报 RESTORE_ROLLBACK_INCOMPLETE
        c_rb_err = self._ctrl("rb_err")
        try:
            out_err = self.root / "restore_rb_err"
            orig_reg2 = c_rb_err.registry.register_project
            seen = 0

            def _fail_2nd(*args, **kwargs):
                nonlocal seen
                seen += 1
                if seen == 2:
                    return {"ok": False, "message": "模拟第二次登记失败"}
                return orig_reg2(*args, **kwargs)

            with patch.object(c_rb_err.registry, "register_project", _fail_2nd), patch.object(
                c_rb_err.registry,
                "remove_entries_exact",
                lambda ids: {"ok": False, "message": "模拟索引回滚磁盘错误"},
            ):
                res_inc = c_rb_err.execute_restore_handover(BUNDLE_ABC, out_err)
            self.assertFalse(res_inc["ok"])
            self.assertEqual(res_inc["error_code"], "RESTORE_ROLLBACK_INCOMPLETE")
            self.assertNotIn("未受影响", res_inc["message"])
        finally:
            c_rb_err.cleanup()

    # ------------------------------------------------------------------
    # 问题 4：独占发布防覆盖（中间项冲突保留外部文件、零 os.replace）、禁止交接介质子目录、拒绝不安全降级
    # ------------------------------------------------------------------

    def test_04_exclusive_restore_middle_collision_and_bundle_subdir_block(self) -> None:
        c = self._ctrl("coll")
        try:
            # 4a) 禁止将交接介质目录本身及其任意子目录作为恢复目标
            for bad_target in (BUNDLE_ABC, BUNDLE_ABC / "projects", BUNDLE_ABC / "nested" / "sub_work"):
                pv_bad = c.preview_restore_handover(BUNDLE_ABC, bad_target)
                self.assertFalse(pv_bad["ok"])
                self.assertEqual(pv_bad["error_code"], "CANNOT_RESTORE_INTO_BUNDLE")

            # 4b) 多文件中间第 2 项突然出现同名文件：第 1 项回滚清理，第 2 项外部文件一字节不动，零 os.replace 调用
            out_mid = self.root / "mid_collision"
            pv = c.preview_restore_handover(BUNDLE_ABC, out_mid)
            self.assertTrue(pv["ok"] and pv["can_restore"])
            pid1 = pv["projects"][0]["project_id"]
            pid2 = pv["projects"][1]["project_id"]
            dst1 = out_mid / f"{pid1}.defense"
            dst2 = out_mid / f"{pid2}.defense"

            def _arrive_middle() -> None:
                with dst2.open("xb") as fh:
                    fh.write(b"QA-MIDDLE-EXTERNAL")

            replace_attempts: list[str] = []
            real_replace = os.replace

            def _guard_replace(src, dst, *args, **kwargs):
                if Path(dst) in (dst1, dst2):
                    replace_attempts.append(str(dst))
                    raise AssertionError("禁止对恢复目标使用 os.replace")
                return real_replace(src, dst, *args, **kwargs)

            with patch("os.replace", _guard_replace):
                res_mid = c.execute_restore_handover(BUNDLE_ABC, out_mid, _before_register_hook=_arrive_middle)

            self.assertFalse(res_mid["ok"])
            self.assertEqual(res_mid["error_code"], "TARGET_FILE_EXISTS")
            self.assertEqual(replace_attempts, [])
            # 第 1 项已归属本次发布 -> 被干净回滚删除
            self.assertFalse(dst1.exists())
            # 第 2 项后来出现的外部同名文件 -> 绝对保留不被删除也不被覆盖
            self.assertTrue(dst2.exists())
            self.assertEqual(dst2.read_bytes(), b"QA-MIDDLE-EXTERNAL")
            self.assertEqual(len(c.registry.list_projects()["items"]), 0)

            # 4c) 模拟底层文件系统不支持安全独占发布 -> 明确拒绝并提示换目录，零残余
            out_unsup = self.root / "unsup_fs"
            with patch(
                "desktop_app_11_header.archive_handover.handover.publish_temp_file_exclusive",
                side_effect=OSError("Operation not supported"),
            ):
                res_unsup = c.execute_restore_handover(BUNDLE_ABC, out_unsup)
            self.assertFalse(res_unsup["ok"])
            self.assertIn("更换", res_unsup["message"])
            self.assertEqual(list(out_unsup.glob("*.defense")), [])
        finally:
            c.cleanup()


if __name__ == "__main__":
    unittest.main()
