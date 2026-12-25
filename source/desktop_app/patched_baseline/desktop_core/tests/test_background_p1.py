"""P1 后台排组任务受控时序测试（严格使用 threading.Event 屏障，零 sleep）。

模拟耗时排组过程中发生：
1. 正常完成并应用预览；
2. 用户显式取消任务后旧结果返回 -> 自动忽略；
3. 耗时排组途中用户编辑名单/评委 -> 旧结果返回自动忽略；
4. 耗时排组途中用户切换到另一项目 -> 旧结果返回绝不污染新项目；
5. 耗时排组途中用户关闭窗口 -> 旧结果返回绝不复活已关闭工作区。
"""

from __future__ import annotations

from pathlib import Path
import tempfile
import threading
import unittest

from engine.solver import solve_from_dict

from desktop_core import BackgroundSolveController, DefenseWorkspaceService


def _groups() -> list[dict]:
    return [
        {"id": "G1", "room": "X1", "teachers": ["T1"], "capacity": 3},
        {"id": "G2", "room": "X2", "teachers": ["T2"], "capacity": 3},
    ]


def _students_a() -> list[dict]:
    return [
        {"id": "001", "name": "甲", "advisor": "T1"},
        {"id": "002", "name": "乙", "advisor": "T2"},
    ]


def _students_b() -> list[dict]:
    return [
        {"id": "101", "name": "丙", "advisor": "T2"},
        {"id": "102", "name": "丁", "advisor": "T1"},
        {"id": "103", "name": "戊", "advisor": "EXT"},
    ]


class TestBackgroundSolveP1(unittest.TestCase):
    """零 sleep 确定性后台任务并发与过期结果隔离测试。"""

    def _make_barrier_controller(
        self, svc: DefenseWorkspaceService
    ) -> tuple[BackgroundSolveController, threading.Event, threading.Event]:
        started = threading.Event()
        release = threading.Event()

        def controlled_solver(data: dict, timeout: float | None):
            started.set()
            release.wait(timeout=10.0)
            return solve_from_dict(data, timeout_seconds=timeout)

        return BackgroundSolveController(svc, solver_fn=controlled_solver), started, release

    def test_normal_background_solve_applies_and_exits_thread_cleanly(self) -> None:
        svc = DefenseWorkspaceService()
        svc.create_draft(
            title="后台正常测试",
            cohort=2027,
            stage="proposal",
            round_num=1,
            groups=_groups(),
            students=_students_a(),
        )
        ctrl, started, release = self._make_barrier_controller(svc)
        callback_events = []

        handle = ctrl.start_solve_preview(on_finished=callback_events.append)
        self.assertTrue(started.wait(timeout=5.0))
        self.assertFalse(svc.get_status().has_result)

        release.set()
        ev = handle.wait(timeout=5.0)
        self.assertIsNotNone(ev)
        assert ev is not None
        self.assertTrue(ev.applied)
        self.assertEqual(ev.status, "applied")
        self.assertTrue(svc.get_status().has_result)
        self.assertTrue(svc.get_status().result_is_current)
        self.assertEqual(len(callback_events), 1)
        self.assertIsNotNone(handle._thread)
        assert handle._thread is not None
        self.assertFalse(handle._thread.is_alive())

    def test_explicit_cancel_ignores_late_result(self) -> None:
        svc = DefenseWorkspaceService()
        svc.create_draft(
            title="取消测试",
            cohort=2027,
            stage="proposal",
            round_num=1,
            groups=_groups(),
            students=_students_a(),
        )
        ctrl, started, release = self._make_barrier_controller(svc)

        handle = ctrl.start_solve_preview()
        self.assertTrue(started.wait(timeout=5.0))

        self.assertTrue(ctrl.cancel_active())
        release.set()
        ev = handle.wait(timeout=5.0)
        assert ev is not None
        self.assertFalse(ev.applied)
        self.assertEqual(ev.status, "ignored_cancelled")
        self.assertFalse(svc.get_status().has_result)

    def test_edit_during_long_solve_marks_late_result_stale(self) -> None:
        svc = DefenseWorkspaceService()
        svc.create_draft(
            title="排组中编辑测试",
            cohort=2027,
            stage="proposal",
            round_num=1,
            groups=_groups(),
            students=_students_a(),
        )
        ctrl, started, release = self._make_barrier_controller(svc)

        handle = ctrl.start_solve_preview()
        self.assertTrue(started.wait(timeout=5.0))

        # 排组未返回前用户新增一名学生
        svc.add_student({"id": "003", "name": "新增生", "advisor": "EXT"})
        release.set()
        ev = handle.wait(timeout=5.0)
        assert ev is not None
        self.assertFalse(ev.applied)
        self.assertEqual(ev.status, "ignored_stale")
        self.assertFalse(svc.get_status().has_result)
        self.assertEqual(svc.get_status().student_count, 3)

    def test_switch_project_during_long_solve_does_not_pollute_new_project(self) -> None:
        """耗时排组中切换到另一个已有项目：旧项目排组返回必须彻底忽略，新项目零污染。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 先落地项目 B（无结果草稿，3 人）
            svc_init = DefenseWorkspaceService()
            svc_init.create_draft(
                title="项目B",
                cohort=2027,
                stage="defense",
                round_num=1,
                groups=_groups(),
                students=_students_b(),
            )
            proj_b = root / "项目B.defense"
            svc_init.save_new_revision(note="B初版", target_path=proj_b)
            orig_b_bytes = proj_b.read_bytes()

            # 工作区当前在项目 A 草稿中启动耗时排组
            svc = DefenseWorkspaceService()
            svc.create_draft(
                title="项目A",
                cohort=2027,
                stage="proposal",
                round_num=1,
                groups=_groups(),
                students=_students_a(),
            )
            ctrl, started, release = self._make_barrier_controller(svc)

            handle = ctrl.start_solve_preview()
            self.assertTrue(started.wait(timeout=5.0))

            # 排组途中用户强制切换打开项目 B
            svc.open_project(proj_b, force=True)
            self.assertEqual(svc.get_status().title, "项目B")
            self.assertFalse(svc.get_status().has_result)

            # 放行项目 A 的旧排组返回
            release.set()
            ev = handle.wait(timeout=5.0)
            assert ev is not None
            self.assertFalse(ev.applied)
            self.assertIn(ev.status, ("ignored_cancelled", "ignored_stale"))

            # 项目 B 保持干净、无旧结果混入、未变脏、原文件未改
            st_b = svc.get_status()
            self.assertEqual(st_b.title, "项目B")
            self.assertEqual(st_b.student_count, 3)
            self.assertFalse(st_b.has_result)
            self.assertFalse(st_b.dirty)
            self.assertEqual(proj_b.read_bytes(), orig_b_bytes)

    def test_close_window_during_long_solve_ignores_late_result(self) -> None:
        """耗时排组中关闭窗口：旧排组返回绝不能恢复或污染已关闭状态。"""
        svc = DefenseWorkspaceService()
        svc.create_draft(
            title="关窗测试",
            cohort=2027,
            stage="proposal",
            round_num=1,
            groups=_groups(),
            students=_students_a(),
        )
        ctrl, started, release = self._make_barrier_controller(svc)

        handle = ctrl.start_solve_preview()
        self.assertTrue(started.wait(timeout=5.0))

        # 用户强行放弃修改并关闭窗口
        svc.close_workspace(force=True)
        self.assertFalse(svc.get_status().is_open)

        release.set()
        ev = handle.wait(timeout=5.0)
        assert ev is not None
        self.assertFalse(ev.applied)
        self.assertIn(ev.status, ("ignored_cancelled", "ignored_stale"))
        self.assertFalse(svc.get_status().is_open)
        self.assertFalse(svc.get_status().has_result)


if __name__ == "__main__":
    unittest.main()
