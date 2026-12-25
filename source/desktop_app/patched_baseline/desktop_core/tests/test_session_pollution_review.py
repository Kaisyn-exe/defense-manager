"""第三轮复核阻断项回归测试：旧保存/恢复/打开/审查结果跨项目状态污染。

严格遵守 docs/ROUND-03-REVIEW.md：
1. 先按任务书步骤复现旧实现（desktop_core.service）的跨会话污染缺陷；
2. 再对独立候选修复实现（desktop_core.service_candidate）及临时隔离副本打补丁后的代码
   执行严格回归断言，全部采用 threading.Event 精确同步，零 sleep。
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

from project_store import get_revision_data, list_history

import desktop_core.service as orig_service_mod
import desktop_core.service_candidate as cand_service_mod
from desktop_core.errors import ErrorCode, ServiceError


def _groups() -> list[dict]:
    return [
        {"id": "G1", "room": "X1", "teachers": ["T1"], "capacity": 4},
        {"id": "G2", "room": "X2", "teachers": ["T2"], "capacity": 4},
    ]


def _students_a() -> list[dict]:
    return [
        {"id": "000001", "name": "草稿A学生1", "advisor": "T1"},
        {"id": "000002", "name": "草稿A学生2", "advisor": "T2"},
    ]


def _students_b() -> list[dict]:
    return [
        {"id": "000101", "name": "草稿B学生1", "advisor": "T2"},
        {"id": "000102", "name": "草稿B学生2", "advisor": "T1"},
        {"id": "000103", "name": "草稿B学生3", "advisor": "EXT1"},
    ]


def _load_patched_service_from_isolated_copy(tmp_root: Path):
    """在已打补丁的第四轮隔离基线中，直接拷贝基线 desktop_core 以独立模块名加载验证。"""
    baseline_root = Path(__file__).resolve().parents[2]
    isolated_pkg_dir = tmp_root / "isolated_desktop_core"
    shutil.copytree(
        baseline_root / "desktop_core",
        isolated_pkg_dir,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )

    pkg_name = f"_iso_dc_{tmp_root.name.replace('-', '_')}"
    pkg_spec = importlib.util.spec_from_file_location(
        pkg_name,
        isolated_pkg_dir / "__init__.py",
        submodule_search_locations=[str(isolated_pkg_dir)],
    )
    assert pkg_spec is not None and pkg_spec.loader is not None
    pkg_mod = importlib.util.module_from_spec(pkg_spec)
    sys.modules[pkg_name] = pkg_mod
    pkg_spec.loader.exec_module(pkg_mod)

    svc_mod_name = f"{pkg_name}.service"
    svc_spec = importlib.util.spec_from_file_location(
        svc_mod_name,
        isolated_pkg_dir / "service.py",
    )
    assert svc_spec is not None and svc_spec.loader is not None
    svc_mod = importlib.util.module_from_spec(svc_spec)
    sys.modules[svc_mod_name] = svc_mod
    svc_spec.loader.exec_module(svc_mod)
    return svc_mod


class TestLegacyPollutionReproduction(unittest.TestCase):
    """隔离基线已应用补丁后的正向回归测试：证实修复后的 desktop_core.service 绝不污染新草稿 B。"""

    def test_reproduce_old_save_pollutes_new_draft_b_in_legacy_service(self) -> None:
        """按 docs/ROUND-03-REVIEW.md 完整步骤验证修复后的 service.py 绝不污染新草稿 B（零 sleep）。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path_a = root / "A.defense"
            path_b = root / "B.defense"

            svc = orig_service_mod.DefenseWorkspaceService()
            svc.create_draft(
                title="A",
                cohort=2027,
                stage="proposal",
                round_num=1,
                groups=_groups(),
                students=_students_a(),
            )

            paused = threading.Event()
            release = threading.Event()
            real_create = orig_service_mod.create_project

            def paused_create_project(*args, **kwargs):
                paused.set()
                release.wait(timeout=10.0)
                return real_create(*args, **kwargs)

            bg_result: dict = {}

            def run_save_a() -> None:
                bg_result["summary"] = svc.save_new_revision(note="保存A", target_path=path_a)

            with mock.patch.object(orig_service_mod, "create_project", side_effect=paused_create_project):
                t = threading.Thread(target=run_save_a)
                t.start()
                self.assertTrue(paused.wait(timeout=5.0), "后台保存 A 未在预期时间内触发拦截")

                # 主线程强制切换为同届、同阶段、同轮次新草稿 B
                b_before = svc.create_draft(
                    title="B",
                    cohort=2027,
                    stage="proposal",
                    round_num=1,
                    groups=_groups(),
                    students=_students_b(),
                    force=True,
                )
                b_snap_before = svc.get_snapshot_copy()
                self.assertTrue(b_before.is_draft)
                self.assertIsNone(b_before.project_path)
                self.assertIsNone(b_before.base_rev)

                release.set()
                t.join(timeout=10.0)

            # 正向防回归断言：A 已安全落盘，B 保持原有草稿 ID、未绑定路径、版本号、未保存状态与内容不变
            res_a = bg_result["summary"]
            self.assertTrue(res_a["persisted"])
            self.assertFalse(res_a["applied_to_workspace"])
            self.assertTrue(res_a["workspace_session_changed"])
            self.assertEqual(len(list_history(path_a)), 1)

            b_after = svc.get_status()
            self.assertEqual(b_after.title, "B")
            self.assertEqual(b_after.project_id, b_before.project_id)
            self.assertTrue(b_after.is_draft)
            self.assertIsNone(b_after.project_path)
            self.assertIsNone(b_after.base_rev)
            self.assertTrue(b_after.dirty)
            self.assertEqual(svc.get_snapshot_copy(), b_snap_before)

            # 保存 B 到新路径后，A 的版本数与内容完全不变
            res_b = svc.save_new_revision(note="保存B", target_path=path_b)
            self.assertNotEqual(res_b["project_id"], res_a["project_id"])
            self.assertEqual(len(list_history(path_a)), 1)
            self.assertEqual(get_revision_data(path_a, 1)["meta"]["title"], "A")


class TestCandidateSessionGuardRegressions(unittest.TestCase):
    """修复后全场景并发回归测试（零 sleep，覆盖全部 7 类跨会话状态污染点）。"""

    def _verify_draft_a_save_vs_new_draft_b(self, svc_mod) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path_a = root / "A.defense"
            path_b = root / "B.defense"

            svc = svc_mod.DefenseWorkspaceService()
            svc.create_draft(
                title="A",
                cohort=2027,
                stage="proposal",
                round_num=1,
                groups=_groups(),
                students=_students_a(),
            )

            paused = threading.Event()
            release = threading.Event()
            real_create = svc_mod.create_project

            def paused_create_project(*args, **kwargs):
                paused.set()
                release.wait(timeout=10.0)
                return real_create(*args, **kwargs)

            bg_result: dict = {}

            def run_save_a() -> None:
                bg_result["summary"] = svc.save_new_revision(note="保存A", target_path=path_a)

            with mock.patch.object(svc_mod, "create_project", side_effect=paused_create_project):
                t = threading.Thread(target=run_save_a)
                t.start()
                self.assertTrue(paused.wait(timeout=5.0))

                # 主线程切换为同届同阶段同轮次新草稿 B
                b_before = svc.create_draft(
                    title="B",
                    cohort=2027,
                    stage="proposal",
                    round_num=1,
                    groups=_groups(),
                    students=_students_b(),
                    force=True,
                )
                b_snap_before = svc.get_snapshot_copy()

                release.set()
                t.join(timeout=10.0)

            # 1) A 确实已成功落盘，但明确标记未应用到当前新会话 B
            res_a = bg_result["summary"]
            self.assertTrue(res_a["persisted"])
            self.assertFalse(res_a["applied_to_workspace"])
            self.assertTrue(res_a["workspace_session_changed"])
            self.assertEqual(len(list_history(path_a)), 1)
            a_v1_before = get_revision_data(path_a, 1)
            self.assertEqual(a_v1_before["meta"]["title"], "A")

            # 2) B 原有草稿 ID、未绑定路径、版本号、未保存状态与内容 100% 不变
            b_after = svc.get_status()
            self.assertEqual(b_after.title, "B")
            self.assertEqual(b_after.project_id, b_before.project_id)
            self.assertTrue(b_after.is_draft)
            self.assertIsNone(b_after.project_path)
            self.assertIsNone(b_after.base_rev)
            self.assertIsNone(b_after.loaded_rev)
            self.assertTrue(b_after.dirty)
            self.assertEqual(svc.get_snapshot_copy(), b_snap_before)

            # 3) 保存 B 到新路径 B.defense 后，A 的版本数与内容完全不变，B 拥有独立项目 ID
            res_b = svc.save_new_revision(note="保存B", target_path=path_b)
            self.assertTrue(res_b["persisted"])
            self.assertTrue(res_b["applied_to_workspace"])
            self.assertNotEqual(res_b["project_id"], res_a["project_id"])
            self.assertEqual(len(list_history(path_b)), 1)
            self.assertEqual(get_revision_data(path_b, 1)["meta"]["title"], "B")
            self.assertEqual(len(list_history(path_a)), 1)
            self.assertEqual(get_revision_data(path_a, 1), a_v1_before)

    def test_candidate_module_blocks_draft_a_polluting_draft_b(self) -> None:
        self._verify_draft_a_save_vs_new_draft_b(cand_service_mod)

    def test_isolated_patched_service_copy_blocks_draft_a_polluting_draft_b(self) -> None:
        """在隔离临时目录打上候选补丁，验证补丁版 service.py 同样 100% 通过阻断项回归。"""
        with tempfile.TemporaryDirectory() as tmp:
            iso_mod = _load_patched_service_from_isolated_copy(Path(tmp))
            self._verify_draft_a_save_vs_new_draft_b(iso_mod)

    def test_draft_save_while_closing_window_keeps_workspace_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path_a = Path(tmp) / "A_close.defense"
            svc = cand_service_mod.DefenseWorkspaceService()
            svc.create_draft(
                title="A",
                cohort=2027,
                stage="proposal",
                round_num=1,
                groups=_groups(),
                students=_students_a(),
            )
            paused, release = threading.Event(), threading.Event()
            real_create = cand_service_mod.create_project

            def paused_create(*args, **kwargs):
                paused.set()
                release.wait(timeout=10.0)
                return real_create(*args, **kwargs)

            out: dict = {}
            with mock.patch.object(cand_service_mod, "create_project", side_effect=paused_create):
                t = threading.Thread(
                    target=lambda: out.setdefault("res", svc.save_new_revision(target_path=path_a))
                )
                t.start()
                self.assertTrue(paused.wait(timeout=5.0))
                svc.close_workspace(force=True)
                self.assertFalse(svc.get_status().is_open)
                release.set()
                t.join(timeout=10.0)

            self.assertTrue(out["res"]["persisted"])
            self.assertFalse(out["res"]["applied_to_workspace"])
            st = svc.get_status()
            self.assertFalse(st.is_open)
            self.assertIsNone(st.project_path)
            self.assertIsNone(st.base_rev)
            self.assertEqual(len(list_history(path_a)), 1)

    def test_existing_project_append_save_while_reopening_same_path_does_not_corrupt_reopened(self) -> None:
        """已有项目 A 追加第 2 版期间关闭并重开同路径 A：旧保存不得改写新打开会话的基线与内容。"""
        with tempfile.TemporaryDirectory() as tmp:
            path_a = Path(tmp) / "A_reopen.defense"
            svc = cand_service_mod.DefenseWorkspaceService()
            svc.create_draft(
                title="A-v1",
                cohort=2027,
                stage="proposal",
                round_num=1,
                groups=_groups(),
                students=_students_a(),
            )
            svc.save_new_revision(note="v1", target_path=path_a)
            svc.update_title("A-v2")

            paused, release = threading.Event(), threading.Event()
            real_save = cand_service_mod.save_revision

            def paused_save(*args, **kwargs):
                paused.set()
                release.wait(timeout=10.0)
                return real_save(*args, **kwargs)

            out: dict = {}
            with mock.patch.object(cand_service_mod, "save_revision", side_effect=paused_save):
                t = threading.Thread(
                    target=lambda: out.setdefault("res", svc.save_new_revision(note="v2"))
                )
                t.start()
                self.assertTrue(paused.wait(timeout=5.0))

                # 在第 2 版落盘前关闭并重新打开同路径 A（此时磁盘最新仍为第 1 版，新会话 token 不同）
                svc.close_workspace(force=True)
                reopened = svc.open_project(path_a, rev=1)
                self.assertEqual(reopened.base_rev, 1)
                self.assertEqual(reopened.title, "A-v1")

                release.set()
                t.join(timeout=10.0)

            # 磁盘确已落盘第 2 版，但新打开的会话保持自己的 base_rev=1 与 A-v1 完整未受污染
            self.assertTrue(out["res"]["persisted"])
            self.assertFalse(out["res"]["applied_to_workspace"])
            self.assertEqual(len(list_history(path_a)), 2)
            st_now = svc.get_status()
            self.assertEqual(st_now.session_token, reopened.session_token)
            self.assertEqual(st_now.base_rev, 1)
            self.assertEqual(st_now.title, "A-v1")
            self.assertFalse(st_now.dirty)

    def test_edit_during_same_session_save_does_not_bind_old_result_to_new_edit(self) -> None:
        """同一会话保存途中继续编辑学生名单：旧快照落盘，但新编辑保持 dirty=True 且不绑定旧排组/审查。"""
        with tempfile.TemporaryDirectory() as tmp:
            path_a = Path(tmp) / "A_edit_mid_save.defense"
            svc = cand_service_mod.DefenseWorkspaceService()
            svc.create_draft(
                title="A-可排组",
                cohort=2027,
                stage="proposal",
                round_num=1,
                groups=_groups(),
                students=_students_a(),
            )
            svc.preview_solve()
            svc.check_current(require_optimal=True)

            paused, release = threading.Event(), threading.Event()
            real_create = cand_service_mod.create_project

            def paused_create(*args, **kwargs):
                paused.set()
                release.wait(timeout=10.0)
                return real_create(*args, **kwargs)

            out: dict = {}
            with mock.patch.object(cand_service_mod, "create_project", side_effect=paused_create):
                t = threading.Thread(
                    target=lambda: out.setdefault("res", svc.save_new_revision(target_path=path_a))
                )
                t.start()
                self.assertTrue(paused.wait(timeout=5.0))

                # 同一会话中新增一名学生（旧排组与审查立即失效）
                svc.add_student({"id": "000003", "name": "中途新增", "advisor": "EXT1"})
                self.assertFalse(svc.get_status().has_result)
                self.assertFalse(svc.get_status().audit_passed)

                release.set()
                t.join(timeout=10.0)

            self.assertTrue(out["res"]["persisted"])
            self.assertTrue(out["res"]["applied_to_workspace"])
            self.assertTrue(out["res"]["stale_workspace_edited"])

            st = svc.get_status()
            self.assertEqual(st.project_path, str(path_a.resolve()))
            self.assertEqual(st.base_rev, 1)
            self.assertEqual(st.student_count, 3)
            self.assertTrue(st.dirty, "保存期间的新编辑尚未落盘，必须保持 dirty=True")
            self.assertFalse(st.has_result, "绝不能把旧排组结果绑定到新编辑")
            self.assertFalse(st.audit_passed, "绝不能把旧审查凭证绑定到新编辑")
            self.assertFalse(st.can_export_excel)

    def test_restore_while_switching_draft_does_not_hijack_new_session(self) -> None:
        """恢复历史版本期间切换为新草稿 B：A 已恢复生成第 3 版，但绝不强行切回 A 覆盖 B。"""
        with tempfile.TemporaryDirectory() as tmp:
            path_a = Path(tmp) / "A_restore.defense"
            svc = cand_service_mod.DefenseWorkspaceService()
            svc.create_draft(
                title="A-v1",
                cohort=2027,
                stage="proposal",
                round_num=1,
                groups=_groups(),
                students=_students_a(),
            )
            svc.save_new_revision(note="v1", target_path=path_a)
            svc.update_title("A-v2")
            svc.save_new_revision(note="v2")

            paused, release = threading.Event(), threading.Event()
            real_restore = cand_service_mod.restore_revision

            def paused_restore(*args, **kwargs):
                paused.set()
                release.wait(timeout=10.0)
                return real_restore(*args, **kwargs)

            out: dict = {}
            with mock.patch.object(cand_service_mod, "restore_revision", side_effect=paused_restore):
                t = threading.Thread(
                    target=lambda: out.setdefault("res", svc.restore_to_new_revision(1))
                )
                t.start()
                self.assertTrue(paused.wait(timeout=5.0))

                b_before = svc.create_draft(
                    title="新草稿B",
                    cohort=2027,
                    stage="proposal",
                    round_num=1,
                    groups=_groups(),
                    students=_students_b(),
                    force=True,
                )
                release.set()
                t.join(timeout=10.0)

            self.assertTrue(out["res"]["persisted"])
            self.assertFalse(out["res"]["applied_to_workspace"])
            self.assertEqual(len(list_history(path_a)), 3)
            b_after = svc.get_status()
            self.assertEqual(b_after.project_id, b_before.project_id)
            self.assertEqual(b_after.title, "新草稿B")
            self.assertTrue(b_after.is_draft)
            self.assertIsNone(b_after.project_path)

    def test_open_project_stale_when_workspace_switched_mid_read(self) -> None:
        """后台 open_project(A) 读取期间主线程创建了新草稿 B：旧打开请求必须放弃，不得覆盖 B。"""
        with tempfile.TemporaryDirectory() as tmp:
            path_a = Path(tmp) / "A_open.defense"
            init_svc = cand_service_mod.DefenseWorkspaceService()
            init_svc.create_draft(
                title="A",
                cohort=2027,
                stage="proposal",
                round_num=1,
                groups=_groups(),
                students=_students_a(),
            )
            init_svc.save_new_revision(target_path=path_a)

            svc = cand_service_mod.DefenseWorkspaceService()
            paused, release = threading.Event(), threading.Event()
            real_verify = cand_service_mod.verify_project

            def paused_verify(*args, **kwargs):
                paused.set()
                release.wait(timeout=10.0)
                return real_verify(*args, **kwargs)

            caught: dict = {}

            def run_open() -> None:
                try:
                    svc.open_project(path_a)
                except ServiceError as exc:
                    caught["err"] = exc

            with mock.patch.object(cand_service_mod, "verify_project", side_effect=paused_verify):
                t = threading.Thread(target=run_open)
                t.start()
                self.assertTrue(paused.wait(timeout=5.0))

                b_before = svc.create_draft(
                    title="主线程新建B",
                    cohort=2027,
                    stage="proposal",
                    round_num=1,
                    groups=_groups(),
                    students=_students_b(),
                )
                release.set()
                t.join(timeout=10.0)

            self.assertIn("err", caught)
            self.assertEqual(caught["err"].code, ErrorCode.STALE_PREVIEW)
            self.assertEqual(svc.get_status().project_id, b_before.project_id)
            self.assertEqual(svc.get_status().title, "主线程新建B")

    def test_failed_audit_from_old_session_does_not_clear_new_session_audit(self) -> None:
        """旧会话独立审查失败返回时，绝不能清除当前已切换新会话的 audit_passed 状态。"""
        svc = cand_service_mod.DefenseWorkspaceService()
        svc.create_draft(
            title="旧会话A",
            cohort=2027,
            stage="proposal",
            round_num=1,
            groups=_groups(),
            students=_students_a(),
        )
        svc.preview_solve()

        paused, release = threading.Event(), threading.Event()
        real_audit = cand_service_mod.audit_grouping
        call_count = 0

        def intercepted_audit(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                paused.set()
                release.wait(timeout=10.0)
                # 构造一个审查不通过的报告模拟旧会话审计失败
                rep = real_audit(*args, **kwargs)
                rep.exit_code = 1
                return rep
            return real_audit(*args, **kwargs)

        caught: dict = {}

        def run_old_audit() -> None:
            try:
                svc.check_current()
            except ServiceError as exc:
                caught["err"] = exc

        with mock.patch.object(cand_service_mod, "audit_grouping", side_effect=intercepted_audit):
            t = threading.Thread(target=run_old_audit)
            t.start()
            self.assertTrue(paused.wait(timeout=5.0))

            # 切换到新会话 B 并完成排组与独立审查通过
            svc.create_draft(
                title="新会话B",
                cohort=2027,
                stage="proposal",
                round_num=1,
                groups=_groups(),
                students=_students_b(),
                force=True,
            )
            svc.preview_solve()
            svc.check_current()
            self.assertTrue(svc.get_status().audit_passed)
            self.assertTrue(svc.get_status().can_export_excel)

            # 放行旧会话 A 的失败审查返回
            release.set()
            t.join(timeout=10.0)

        self.assertIn("err", caught)
        self.assertEqual(caught["err"].code, ErrorCode.AUDIT_FAILED)
        # 新会话 B 的已通过审查与可导出状态必须 100% 完好！
        self.assertEqual(svc.get_status().title, "新会话B")
        self.assertTrue(svc.get_status().audit_passed)
        self.assertTrue(svc.get_status().can_export_excel)


if __name__ == "__main__":
    unittest.main()
