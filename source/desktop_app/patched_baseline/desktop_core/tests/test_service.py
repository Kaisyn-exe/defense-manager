"""P0 统一业务服务层自动化测试。

覆盖 docs/ROUND-03.md 全部必测场景：
1. 并发旧窗口保存冲突（使用原 base，不自动重试覆盖，原文件与历史条数不变）；
2. 编辑名单/评委后旧预览返回自动忽略（不污染内存，也不把旧结果套给新名单）；
3. 无解、超时、校验失败、锁定与回避冲突后原文件字节与历史条数均未改变；
4. 输出同名拒绝覆盖（.defense / 导出 JSON / 备份 / 验证用 Excel）；
5. 导出门禁（未审查或编辑后禁止导出 Excel）与 Excel 回读失败绝不提示成功；
6. 未保存 dirty 状态、放弃未保存修改、退出拦截；
7. 保留学号前导零（含数据库往返与验证用 Excel 导出回读）；
8. 历史查看、版本比较、恢复为新版本、跨届空模板独立 ID。
"""

from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from openpyxl import load_workbook
from project_store import list_history

from desktop_core import DefenseWorkspaceService, ErrorCode, ServiceError


def _make_base_groups() -> list[dict]:
    return [
        {"id": "G01", "room": "X101", "teachers": ["T01", "T02"], "capacity": 4},
        {"id": "G02", "room": "X102", "teachers": ["T03", "T04"], "capacity": 4},
        {"id": "G03", "room": "X103", "teachers": ["T05", "T06"], "capacity": 4},
    ]


def _make_base_students() -> list[dict]:
    return [
        {"id": "000001", "name": "模拟甲", "advisor": "T01"},
        {"id": "000002", "name": "模拟乙", "advisor": "T03", "locked": "G01"},
        {"id": "000003", "name": "模拟丙", "advisor": "T05"},
        {"id": "000004", "name": "模拟丁", "advisor": "T02"},
        {"id": "000005", "name": "模拟戊", "advisor": "T04"},
        {"id": "000006", "name": "模拟己", "advisor": "EXT1"},
    ]


class TestDesktopCoreServiceP0(unittest.TestCase):
    """P0 核心工作流、状态一致性与错误保护测试。"""

    def _create_saved_v1(self, root: Path, filename: str = "测试 项目.defense") -> tuple[DefenseWorkspaceService, Path]:
        svc = DefenseWorkspaceService()
        svc.create_draft(
            title="模拟学院2027届开题",
            cohort=2027,
            stage="proposal",
            round_num=1,
            groups=_make_base_groups(),
            students=_make_base_students(),
        )
        svc.preview_solve()
        svc.check_current(require_optimal=True)
        proj_path = root / filename
        svc.save_new_revision(note="初版", target_path=proj_path)
        return svc, proj_path

    def test_preview_only_mutates_memory_and_dirty_exit_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            svc, proj = self._create_saved_v1(root)
            orig_bytes = proj.read_bytes()
            self.assertFalse(svc.get_status().dirty)
            self.assertTrue(svc.get_status().can_close_without_prompt)

            # 编辑后 dirty=True，旧排组与旧审查均立即失效
            svc.update_student("000006", advisor="T06")
            st = svc.get_status()
            self.assertTrue(st.dirty)
            self.assertFalse(st.has_result)
            self.assertFalse(st.audit_passed)
            self.assertFalse(st.can_export_excel)
            self.assertFalse(st.can_close_without_prompt)

            # 排组预览仅改变内存，磁盘原文件一字节未变
            preview = svc.preview_solve()
            self.assertTrue(preview.applied)
            self.assertEqual(proj.read_bytes(), orig_bytes)
            self.assertEqual(len(list_history(proj)), 1)

            # 未保存关闭应被拦截并给出 UNSAVED_CHANGES
            with self.assertRaises(ServiceError) as ctx:
                svc.close_workspace(force=False)
            self.assertEqual(ctx.exception.code, ErrorCode.UNSAVED_CHANGES)

            # 放弃未保存修改后回退到磁盘第 1 版，dirty=False
            svc.discard_unsaved_changes()
            st_after = svc.get_status()
            self.assertFalse(st_after.dirty)
            self.assertEqual(st_after.loaded_rev, 1)
            self.assertEqual(len(list_history(proj)), 1)
            svc.close_workspace(force=False)
            self.assertFalse(svc.get_status().is_open)

    def test_stale_preview_returned_after_edit_is_ignored(self) -> None:
        """排组发起后、返回前用户编辑了评委或学生，旧预览返回必须自动忽略，绝不污染内存。"""
        with tempfile.TemporaryDirectory() as tmp:
            svc, proj = self._create_saved_v1(Path(tmp))
            orig_bytes = proj.read_bytes()

            # 冻结旧请求并独立算出结果，但在 apply 前修改评委
            binding, input_copy = svc.prepare_solve_request()
            from engine.solver import solve_from_dict

            old_result = solve_from_dict(input_copy)
            self.assertEqual(old_result.status, "ok")

            # 用户编辑评委，input_seq 递增，旧结果失效
            svc.swap_group_teachers("G01", "T01", "G02", "T03")
            self.assertFalse(svc.get_status().has_result)

            outcome = svc.apply_solve_preview(binding, old_result, elapsed_ms=1.0)
            self.assertFalse(outcome.applied)
            self.assertEqual(outcome.status, "stale")
            self.assertFalse(svc.get_status().has_result)
            self.assertFalse(svc.get_status().audit_passed)
            self.assertEqual(proj.read_bytes(), orig_bytes)
            self.assertEqual(len(list_history(proj)), 1)

    def test_concurrent_old_window_save_conflict_preserves_file_and_no_auto_retry(self) -> None:
        """两个窗口同时打开第 1 版：窗口 A 先保存为第 2 版，窗口 B 仍用原 base=1 保存必须冲突失败且不覆盖。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            win_a, proj = self._create_saved_v1(root)
            win_b = DefenseWorkspaceService()
            win_b.open_project(proj)

            # 窗口 A 修改标题并保存为第 2 版
            win_a.update_title("窗口A-第2版")
            res_a = win_a.save_new_revision(note="窗口A先保存", require_audited_if_has_result=False)
            self.assertEqual(res_a["rev"], 2)
            bytes_after_a = proj.read_bytes()
            hist_after_a = list_history(proj)
            self.assertEqual(len(hist_after_a), 2)

            # 窗口 B 修改一名学生并重新排组审查，但它的 base_rev 仍是 1
            self.assertEqual(win_b.get_status().base_rev, 1)
            win_b.update_student("000006", advisor="T05")
            win_b.preview_solve()
            win_b.check_current()

            with self.assertRaises(ServiceError) as ctx:
                win_b.save_new_revision(note="旧窗口B晚保存")
            self.assertEqual(ctx.exception.code, ErrorCode.VERSION_CONFLICT)

            # 核实：原文件字节与历史条数分毫不改，且窗口 B 的 base_rev 保持 1 未偷偷覆盖
            self.assertEqual(proj.read_bytes(), bytes_after_a)
            self.assertEqual(len(list_history(proj)), 2)
            self.assertEqual(win_b.get_status().base_rev, 1)
            self.assertTrue(win_b.get_status().dirty)

    def test_lock_avoidance_conflict_and_timeout_preserve_database(self) -> None:
        """锁定与回避冲突（无解）、超时（unknown）、输入错误均不能提示成功，且原文件与历史条数不变。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            svc, proj = self._create_saved_v1(root)
            orig_bytes = proj.read_bytes()

            # 1) 锁定与回避冲突：000001 导师是 T01（在 G01），将其锁定到 G01
            svc.update_student("000001", locked="G01")
            with self.assertRaises(ServiceError) as ctx_inf:
                svc.preview_solve()
            self.assertEqual(ctx_inf.exception.code, ErrorCode.SOLVE_INFEASIBLE)
            self.assertIn("000001", ctx_inf.exception.message)
            self.assertFalse(svc.get_status().has_result)
            self.assertEqual(proj.read_bytes(), orig_bytes)
            self.assertEqual(len(list_history(proj)), 1)

            # 解除锁定冲突后，测试超时（timeout_seconds=0 -> SOLVE_UNKNOWN，不冒充无解）
            svc.update_student("000001", locked=None)
            with self.assertRaises(ServiceError) as ctx_to:
                svc.preview_solve(timeout_seconds=0.0)
            self.assertEqual(ctx_to.exception.code, ErrorCode.SOLVE_UNKNOWN)
            self.assertFalse(svc.get_status().has_result)
            self.assertEqual(proj.read_bytes(), orig_bytes)
            self.assertEqual(len(list_history(proj)), 1)

            # 3) 重复学号输入错误
            svc.add_student({"id": "000001", "name": "重复学号", "advisor": "EXT2"})
            with self.assertRaises(ServiceError) as ctx_inv:
                svc.preview_solve()
            self.assertEqual(ctx_inv.exception.code, ErrorCode.INVALID_INPUT)
            self.assertEqual(proj.read_bytes(), orig_bytes)
            self.assertEqual(len(list_history(proj)), 1)

    def test_output_same_name_rejected_and_leading_zeros_preserved(self) -> None:
        """同名输出拒绝覆盖（.defense / JSON / 备份 / Excel），验证用 Excel 保留前导零且回读失败不报成功。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            svc, proj = self._create_saved_v1(root)

            # 预先放置占位同名文件，验证所有导出/保存/备份均拒绝覆盖
            occupied = root / "已有文件.dat"
            occupied.write_text("PROTECTED_CONTENT", encoding="utf-8")

            with self.assertRaises(ServiceError) as ctx_e1:
                svc.export_version_json(1, occupied)
            self.assertEqual(ctx_e1.exception.code, ErrorCode.FILE_EXISTS)

            with self.assertRaises(ServiceError) as ctx_e2:
                svc.backup_current_project(occupied)
            self.assertEqual(ctx_e2.exception.code, ErrorCode.FILE_EXISTS)

            with self.assertRaises(ServiceError) as ctx_e3:
                svc.export_verification_excel(occupied)
            self.assertEqual(ctx_e3.exception.code, ErrorCode.FILE_EXISTS)

            with self.assertRaises(ServiceError) as ctx_e4:
                svc.create_next_cohort_template_project(
                    occupied,
                    title="2028模板",
                    cohort=2028,
                    stage="proposal",
                    round_num=1,
                )
            self.assertEqual(ctx_e4.exception.code, ErrorCode.FILE_EXISTS)

            self.assertEqual(occupied.read_text(encoding="utf-8"), "PROTECTED_CONTENT")

            # 正常导出验证用 Excel，核对前导零为文本类型
            xlsx_ok = root / "核对单表.xlsx"
            out_info = svc.export_verification_excel(xlsx_ok)
            self.assertTrue(out_info.verified)
            self.assertTrue(out_info.is_verification_only)
            self.assertEqual(out_info.row_count, 6)

            wb = load_workbook(str(xlsx_ok), data_only=False)
            ws = wb[wb.sheetnames[0]]
            first_sid_cell = ws.cell(row=2, column=1)
            self.assertEqual(first_sid_cell.data_type, "s")
            self.assertEqual(first_sid_cell.value, "000001")

            # 模拟 Excel 回读核对失败：绝不能提示成功
            xlsx_bad = root / "回读失败模拟.xlsx"
            with self.assertRaises(ServiceError) as ctx_bad_xlsx:
                svc.export_verification_excel(
                    xlsx_bad,
                    _verify_fn=lambda p, i, a: ["模拟回读第2行学号前导零丢失"],
                )
            self.assertEqual(ctx_bad_xlsx.exception.code, ErrorCode.EXCEL_VERIFY_FAILED)

            # 修改学生后未重新审查，禁止导出 Excel
            svc.update_student("000006", advisor="T01")
            with self.assertRaises(ServiceError) as ctx_uncheck:
                svc.export_verification_excel(root / "未审查.xlsx")
            self.assertEqual(ctx_uncheck.exception.code, ErrorCode.EXPORT_NOT_AUDITED)

            # 新草稿首次保存同名 .defense 同样拒绝覆盖
            svc2 = DefenseWorkspaceService()
            svc2.create_draft(
                title="草稿2",
                cohort=2027,
                stage="proposal",
                round_num=1,
                groups=_make_base_groups(),
                students=[],
            )
            with self.assertRaises(ServiceError) as ctx_dup_proj:
                svc2.save_new_revision(target_path=proj)
            self.assertEqual(ctx_dup_proj.exception.code, ErrorCode.FILE_EXISTS)

    def test_reopen_specific_revision_compare_restore_and_template(self) -> None:
        """打开指定历史版本、比较真实差异、恢复为新版、生成跨届空模板。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            svc, proj = self._create_saved_v1(root)
            pid_1 = svc.get_status().project_id

            # 设为 previous 并互换 G01 的 T02 与 G03 的 T05（不与锁定 G01 的 000002 导师 T03 冲突）后保存第 2 版
            svc.set_previous_from_current_result()
            svc.swap_group_teachers("G01", "T02", "G03", "T05")
            svc.preview_solve()
            svc.check_current(require_optimal=True)
            s2 = svc.save_new_revision(note="调换评委")
            self.assertEqual(s2["rev"], 2)

            # 比较 1 与 2 版
            cmp_res = svc.compare_revisions(1, 2)
            self.assertTrue(cmp_res["summary"]["assignments_comparable"])
            self.assertEqual(cmp_res["summary"]["counts"]["teachers"], 2)
            self.assertNotIn("000001", cmp_res["report_text"])

            # 读取指定旧版本第 1 版（loaded_rev=1, base_rev=2）
            st_r1 = svc.open_project(proj, rev=1)
            self.assertEqual(st_r1.loaded_rev, 1)
            self.assertEqual(st_r1.base_rev, 2)
            self.assertFalse(st_r1.dirty)

            # 恢复第 1 版为第 3 版
            restored = svc.restore_to_new_revision(1)
            self.assertEqual(restored["rev"], 3)
            self.assertEqual(len(svc.get_history()), 3)

            # 跨届空模板（独立新 ID、0 学生、3 组、无结果）
            tpl_path = root / "2028空模板.defense"
            tpl_info = svc.create_next_cohort_template_project(
                tpl_path,
                source_rev=2,
                title="模拟2028开题",
                cohort=2028,
                stage="proposal",
                round_num=1,
            )
            self.assertNotEqual(tpl_info["project_id"], pid_1)
            self.assertEqual(tpl_info["student_count"], 0)
            self.assertEqual(tpl_info["group_count"], 3)
            self.assertFalse(tpl_info["has_result"])


if __name__ == "__main__":
    unittest.main()
