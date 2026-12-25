"""project_store P0 + P1 完整自动化测试。

运行方式（在项目根目录）：
    python -m unittest discover -s project_store -v
"""

from __future__ import annotations

import copy
import json
import multiprocessing
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from project_store.errors import (
    CorruptedDatabaseError,
    InvalidFormatError,
    PathExistsError,
    ProjectNotFoundError,
    RevisionNotFoundError,
    SessionMismatchError,
    UnsupportedDatabaseError,
    VersionConflictError,
)
from project_store.store import (
    backup_project,
    create_project,
    export_revision,
    get_revision_data,
    list_history,
    restore_revision,
    save_revision,
    verify_project,
)


def make_small_snapshot(
    *,
    title: str = "模拟学院2027届第一次开题",
    cohort: int = 2027,
    stage: str = "proposal",
    round_num: int = 1,
    with_result: bool = True,
) -> dict:
    snap: dict = {
        "schema": 1,
        "meta": {
            "title": title,
            "cohort": cohort,
            "stage": stage,
            "round": round_num,
        },
        "input": {
            "groups": [
                {"id": "G1", "room": "X1", "teachers": ["T1"], "capacity": 2},
                {"id": "G2", "room": "X2", "teachers": ["T2"], "capacity": 2},
            ],
            "students": [
                {"id": "001", "name": "模拟甲", "advisor": "T1"},
                {"id": "002", "name": "模拟乙", "advisor": "T2", "locked": "G1"},
            ],
            "previous": {"001": "G2"},
        },
        "result": (
            {
                "status": "ok",
                "assignments": {"001": "G2", "002": "G1"},
                "moved": [],
                "issues": [],
            }
            if with_result
            else None
        ),
    }
    return snap


def make_519_snapshot(
    *,
    title: str = "模拟学院2027届毕业答辩（519人）",
    cohort: int = 2027,
    stage: str = "defense",
    round_num: int = 1,
    swap_pair: bool = False,
    with_result: bool = True,
) -> dict:
    """构造完全虚构、满足全部硬约束的 519 人 15 组合法版本。"""
    groups = []
    for g_idx in range(1, 16):
        base_t = (g_idx - 1) * 3 + 1
        groups.append(
            {
                "id": f"G{g_idx:02d}",
                "room": f"R{100 + g_idx}",
                "teachers": [f"T{base_t:03d}", f"T{base_t + 1:03d}", f"T{base_t + 2:03d}"],
                "capacity": 36,
            }
        )

    students = []
    assignments: dict[str, str] = {}
    for s_idx in range(1, 520):
        sid = f"{s_idx:04d}"
        # 将学生轮询分配到组 g_pos，导师刻意选相邻下一组的评委，天然满足回避规则
        g_pos = (s_idx - 1) % 15
        adv_group_pos = (g_pos + 1) % 15
        advisor = groups[adv_group_pos]["teachers"][s_idx % 3]
        stu: dict = {"id": sid, "name": f"模拟生{sid}", "advisor": advisor}
        if s_idx <= 10:
            stu["locked"] = groups[g_pos]["id"]
        students.append(stu)
        assignments[sid] = groups[g_pos]["id"]

    previous: dict[str, str] | None = None
    moved: list[str] = []
    if swap_pair:
        previous = dict(assignments)
        # 互换 0016（原 G01）和 0017（原 G02）的组别，检查不违反回避（0016 导师在 G02，改为选 0016 和 0018！）
        # 0016 原在 G01(idx0) 导师在 G02(idx1)；0018 原在 G03(idx2) 导师在 G04(idx3) -> 互换完全无回避冲突！
        assignments["0016"], assignments["0018"] = assignments["0018"], assignments["0016"]
        moved = ["0016", "0018"]

    input_obj: dict = {"groups": groups, "students": students}
    if previous is not None:
        input_obj["previous"] = previous

    return {
        "schema": 1,
        "meta": {
            "title": title,
            "cohort": cohort,
            "stage": stage,
            "round": round_num,
        },
        "input": input_obj,
        "result": (
            {
                "status": "ok",
                "assignments": assignments,
                "moved": moved,
                "issues": [],
            }
            if with_result
            else None
        ),
    }


def _mp_concurrent_save_worker(
    project_path_str: str,
    worker_id: int,
    base_rev: int,
    barrier: multiprocessing.synchronize.Barrier,
    result_queue: multiprocessing.Queue,
) -> None:
    """独立子进程并发保存工作函数（供 spawn 模式多进程测试调用）。"""
    snap = make_small_snapshot(title=f"并发写入窗口-{worker_id}")
    barrier.wait()
    try:
        summary = save_revision(
            project_path_str,
            snap,
            base_rev=base_rev,
            note=f"窗口{worker_id}提交",
        )
        result_queue.put(("ok", worker_id, summary["rev"]))
    except VersionConflictError as exc:
        result_queue.put(("conflict", worker_id, str(exc)))
    except Exception as exc:  # pragma: no cover - 若触发非预期异常，父进程会断言失败
        result_queue.put(("error", worker_id, f"{type(exc).__name__}: {exc}"))


def _mp_concurrent_restore_worker(
    project_path_str: str,
    source_rev: int,
    base_rev: int,
    barrier: multiprocessing.synchronize.Barrier,
    result_queue: multiprocessing.Queue,
) -> None:
    """独立子进程并发 restore 工作函数。"""
    barrier.wait()
    try:
        summary = restore_revision(project_path_str, source_rev, base_rev=base_rev)
        result_queue.put(("ok", "restore", summary["rev"]))
    except VersionConflictError as exc:
        result_queue.put(("conflict", "restore", str(exc)))
    except Exception as exc:  # pragma: no cover
        result_queue.put(("error", "restore", f"{type(exc).__name__}: {exc}"))


def _mp_continuous_writer_worker(
    project_path_str: str,
    start_base: int,
    count: int,
    result_queue: multiprocessing.Queue,
) -> None:
    """独立子进程持续保存多个版本，供跨进程并发在线备份测试。"""
    try:
        for step in range(count):
            cur_base = start_base + step
            save_revision(
                project_path_str,
                make_small_snapshot(title=f"跨进程连续写入第{cur_base + 1}版"),
                base_rev=cur_base,
                note=f"跨进程写入{cur_base + 1}",
            )
        result_queue.put(("ok", start_base + count))
    except Exception as exc:  # pragma: no cover
        result_queue.put(("error", f"{type(exc).__name__}: {exc}"))


def _mp_uncommitted_kill_worker(
    project_path_str: str,
    ready_file_str: str,
) -> None:
    """独立子进程：开启 BEGIN IMMEDIATE 插入未提交行后就绪等待被 SIGKILL 强杀。"""
    snap = make_small_snapshot(title="未提交即被强杀的版本")
    conn = sqlite3.connect(project_path_str, timeout=5.0, isolation_level=None)
    conn.execute("BEGIN IMMEDIATE")
    conn.execute(
        """
        INSERT INTO revisions (
            rev, created_at, note, title, student_count, group_count,
            has_result, restored_from_rev, payload_json, payload_sha256
        ) VALUES (2, '2026-12-21T00:00:00Z', '未提交', '中断测试', 2, 2, 1, NULL, ?, 'bad')
        """,
        (json.dumps(snap, ensure_ascii=False),),
    )
    # 通知父进程事务已写入脏页但尚未 COMMIT
    Path(ready_file_str).write_text("READY", encoding="utf-8")
    time.sleep(30)


def _run_cli(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "project_store", *args],
        capture_output=True,
        text=True,
        check=False,
    )


class TestProjectStoreP0Workflow(unittest.TestCase):
    """P0 全链路功能测试（CLI 与 Python API 均实测）。"""

    def test_full_lifecycle_cli_chinese_space_path(self) -> None:
        """实测创建、关闭重开、保存两版、旧窗口冲突、无效结果拒绝、恢复第三版、备份到新目录并追加第四版。"""
        with tempfile.TemporaryDirectory() as root:
            work_dir = Path(root) / "经管学院 2027 模拟项目"
            backup_dir = Path(root) / "跨电脑 交接目录 #1"
            work_dir.mkdir(parents=True)
            backup_dir.mkdir(parents=True)

            proj = work_dir / "原项目 2027.defense"
            v1_json = work_dir / "v1.json"
            v2_json = work_dir / "v2.json"
            bad_json = work_dir / "bad_result.json"

            snap1 = make_small_snapshot(title="模拟学院2027届第一次开题-初版")
            snap2 = make_small_snapshot(title="模拟学院2027届第一次开题-调整评委")
            # v2 增加一名场外导师学生，调整分配
            snap2["input"]["students"].append(
                {"id": "003", "name": "模拟丙", "advisor": "EXT1"}
            )
            snap2["result"]["assignments"]["003"] = "G2"

            # 无效结果：把旧结果（缺 003）套给含 003 的新名单
            snap_bad = copy.deepcopy(snap2)
            del snap_bad["result"]["assignments"]["003"]

            v1_json.write_text(json.dumps(snap1, ensure_ascii=False), encoding="utf-8")
            v2_json.write_text(json.dumps(snap2, ensure_ascii=False), encoding="utf-8")
            bad_json.write_text(json.dumps(snap_bad, ensure_ascii=False), encoding="utf-8")

            # 1) create
            p_create = _run_cli(["create", str(proj), str(v1_json)])
            self.assertEqual(p_create.returncode, 0, msg=p_create.stderr)
            self.assertNotIn("模拟甲", p_create.stdout)
            create_info = json.loads(p_create.stdout)
            self.assertEqual(create_info["rev"], 1)
            self.assertTrue(create_info["project_id"])

            # 2) history（模拟关闭重开）
            p_hist1 = _run_cli(["history", str(proj)])
            self.assertEqual(p_hist1.returncode, 0, msg=p_hist1.stderr)
            self.assertNotIn("模拟甲", p_hist1.stdout)
            hist1 = json.loads(p_hist1.stdout)
            self.assertEqual(len(hist1), 1)
            self.assertEqual(
                set(hist1[0].keys()),
                {"rev", "created_at", "note", "student_count", "group_count", "has_result"},
            )
            self.assertEqual(hist1[0]["student_count"], 2)
            self.assertEqual(hist1[0]["group_count"], 2)
            self.assertIs(hist1[0]["has_result"], True)
            self.assertTrue(hist1[0]["created_at"].endswith("Z"))

            # 3) save 第 2 版
            p_save2 = _run_cli(
                ["save", str(proj), str(v2_json), "--base", "1", "--note", "调整评委"]
            )
            self.assertEqual(p_save2.returncode, 0, msg=p_save2.stderr)
            self.assertEqual(json.loads(p_save2.stdout)["rev"], 2)

            # 4) 旧窗口基于 --base 1 冲突拒绝
            p_conflict = _run_cli(
                ["save", str(proj), str(v2_json), "--base", "1", "--note", "过期窗口"]
            )
            self.assertNotEqual(p_conflict.returncode, 0)
            self.assertIn("版本冲突", p_conflict.stderr)

            # 5) 无效结果（旧结果套新名单）拒绝
            p_bad = _run_cli(
                ["save", str(proj), str(bad_json), "--base", "2", "--note", "非法结果"]
            )
            self.assertNotEqual(p_bad.returncode, 0)
            self.assertIn("遗漏学生", p_bad.stderr)
            self.assertEqual(len(list_history(proj)), 2)

            # 6) restore 第 1 版追加为第 3 版
            p_restore = _run_cli(["restore", str(proj), "1", "--base", "2"])
            self.assertEqual(p_restore.returncode, 0, msg=p_restore.stderr)
            self.assertEqual(json.loads(p_restore.stdout)["rev"], 3)

            # 导出第 1 版和第 3 版核对完全一致且不含内部字段
            exp1 = work_dir / "exp1.json"
            exp3 = work_dir / "exp3.json"
            self.assertEqual(_run_cli(["export", str(proj), "1", str(exp1)]).returncode, 0)
            self.assertEqual(_run_cli(["export", str(proj), "3", str(exp3)]).returncode, 0)
            d1 = json.loads(exp1.read_text(encoding="utf-8"))
            d3 = json.loads(exp3.read_text(encoding="utf-8"))
            self.assertEqual(d1, snap1)
            self.assertEqual(d3, snap1)
            self.assertEqual(set(d1.keys()), {"schema", "meta", "input", "result"})

            # 7) backup 到全新目录并独立追加第 4 版
            backup_file = backup_dir / "交接 副本.defense"
            p_bak = _run_cli(["backup", str(proj), str(backup_file)])
            self.assertEqual(p_bak.returncode, 0, msg=p_bak.stderr)
            bak_info = json.loads(p_bak.stdout)
            self.assertIs(bak_info["includes_full_history"], True)
            self.assertIs(bak_info["encrypted"], False)
            self.assertIn("未加密", bak_info["notice"])

            # 在备份文件上独立追加第 4 版
            p_save4 = _run_cli(
                ["save", str(backup_file), str(v2_json), "--base", "3", "--note", "新电脑继续编辑"]
            )
            self.assertEqual(p_save4.returncode, 0, msg=p_save4.stderr)

            # 核实：备份副本为 4 版，原库仍严格保持 3 版
            self.assertEqual(len(list_history(backup_file)), 4)
            self.assertEqual(len(list_history(proj)), 3)

            # 删除原库，确认备份副本完全独立可继续验证与导出
            proj.unlink()
            self.assertEqual(_run_cli(["verify", str(backup_file)]).returncode, 0)
            exp4 = backup_dir / "exp4.json"
            self.assertEqual(_run_cli(["export", str(backup_file), "4", str(exp4)]).returncode, 0)
            self.assertEqual(json.loads(exp4.read_text(encoding="utf-8")), snap2)

    def test_519_students_full_roundtrip(self) -> None:
        """519 人 15 组完整创建、保存（两人换组）、恢复、备份与导出核验。"""
        with tempfile.TemporaryDirectory() as root:
            d = Path(root)
            proj = d / "519人测试.defense"
            bak = d / "519人副本.defense"
            v1 = make_519_snapshot(swap_pair=False)
            v2 = make_519_snapshot(swap_pair=True)

            r1 = create_project(proj, v1)
            self.assertEqual(r1["student_count"], 519)
            self.assertEqual(r1["group_count"], 15)

            r2 = save_revision(proj, v2, base_rev=1, note="互换2名学生")
            self.assertEqual(r2["rev"], 2)

            r3 = restore_revision(proj, 1, base_rev=2)
            self.assertEqual(r3["rev"], 3)

            backup_project(proj, bak)
            v_info = verify_project(bak)
            self.assertEqual(v_info["revision_count"], 3)

            out2 = d / "out_v2.json"
            export_revision(bak, 2, out2)
            exported = json.loads(out2.read_text(encoding="utf-8"))
            self.assertEqual(exported, v2)
            self.assertIn("0001", exported["result"]["assignments"])
            self.assertEqual(exported["result"]["moved"], ["0016", "0018"])

    def test_empty_template_and_distinct_project_ids(self) -> None:
        """空学生模板（result=null，省略 previous）可正常创建，且每次 create 生成独立项目 ID。"""
        with tempfile.TemporaryDirectory() as root:
            d = Path(root)
            tpl = {
                "schema": 1,
                "meta": {
                    "title": "模拟2028届开题模板",
                    "cohort": 2028,
                    "stage": "proposal",
                    "round": 1,
                },
                "input": {
                    "groups": [
                        {"id": "G01", "room": "R101", "teachers": ["T01", "T02"], "capacity": 35}
                    ],
                    "students": [],
                },
                "result": None,
            }
            p1 = d / "proj1.defense"
            p2 = d / "proj2.defense"
            c1 = create_project(p1, tpl)
            c2 = create_project(p2, tpl)
            self.assertNotEqual(c1["project_id"], c2["project_id"])
            self.assertEqual(c1["student_count"], 0)
            self.assertEqual(c1["group_count"], 1)
            self.assertIs(c1["has_result"], False)
            hist = list_history(p1)
            self.assertIs(hist[0]["has_result"], False)

    def test_null_result_allows_pending_business_conflict_but_rejects_structural_error(self) -> None:
        """result=null 时允许保留锁定与回避冲突、超容量等业务冲突，但拒绝重复学号等结构错误。"""
        with tempfile.TemporaryDirectory() as root:
            d = Path(root)
            # 待处理业务冲突：学生 001 锁定 G1 且导师 T1 在 G1，同时超容量
            pending_conflict = {
                "schema": 1,
                "meta": {"title": "草稿", "cohort": 2027, "stage": "proposal", "round": 1},
                "input": {
                    "groups": [{"id": "G1", "room": "X1", "teachers": ["T1"], "capacity": 1}],
                    "students": [
                        {"id": "001", "name": "甲", "advisor": "T1", "locked": "G1"},
                        {"id": "002", "name": "乙", "advisor": "EXT"},
                    ],
                },
                "result": None,
            }
            p = d / "draft.defense"
            info = create_project(p, pending_conflict)
            self.assertEqual(info["rev"], 1)
            self.assertIs(info["has_result"], False)

            # 结构错误：重复学号即使 result=null 也必须拒绝
            dup_student = copy.deepcopy(pending_conflict)
            dup_student["input"]["students"][1]["id"] = "001"
            with self.assertRaises(InvalidFormatError) as ctx:
                create_project(d / "dup.defense", dup_student)
            self.assertIn("重复学号", str(ctx.exception))
            self.assertFalse((d / "dup.defense").exists())


class TestValidationAndProtection(unittest.TestCase):
    """校验规则、文件保护、防损坏、防新版覆盖与防篡改测试。"""

    def test_nonexistent_project_never_creates_empty_db(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            missing = Path(root) / "不存在.defense"
            with self.assertRaises(ProjectNotFoundError):
                list_history(missing)
            with self.assertRaises(ProjectNotFoundError):
                export_revision(missing, 1, Path(root) / "o.json")
            with self.assertRaises(ProjectNotFoundError):
                save_revision(missing, make_small_snapshot(), base_rev=1)
            with self.assertRaises(ProjectNotFoundError):
                restore_revision(missing, 1, base_rev=1)
            with self.assertRaises(ProjectNotFoundError):
                backup_project(missing, Path(root) / "b.defense")
            with self.assertRaises(ProjectNotFoundError):
                verify_project(missing)
            self.assertFalse(missing.exists(), "读取不存在的项目时绝不能创建空库")

    def test_refuse_overwrite_existing_targets(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            d = Path(root)
            proj = d / "p.defense"
            create_project(proj, make_small_snapshot())

            existing = d / "existing.file"
            existing.write_text("DO_NOT_TOUCH", encoding="utf-8")

            with self.assertRaises(PathExistsError):
                create_project(existing, make_small_snapshot())
            with self.assertRaises(PathExistsError):
                export_revision(proj, 1, existing)
            with self.assertRaises(PathExistsError):
                backup_project(proj, existing)
            self.assertEqual(existing.read_text(encoding="utf-8"), "DO_NOT_TOUCH")

    def test_corrupted_and_future_version_files_remain_untouched(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            d = Path(root)

            # 1) 损坏的非 SQLite 文件
            garbage = d / "corrupted.defense"
            garbage.write_bytes(b"NOT_A_VALID_SQLITE_FILE_12345")
            orig_garbage = garbage.read_bytes()

            for fn in (
                lambda: list_history(garbage),
                lambda: verify_project(garbage),
                lambda: save_revision(garbage, make_small_snapshot(), base_rev=1),
                lambda: restore_revision(garbage, 1, base_rev=1),
                lambda: backup_project(garbage, d / "bak1.defense"),
            ):
                with self.assertRaises(CorruptedDatabaseError):
                    fn()
            self.assertEqual(garbage.read_bytes(), orig_garbage)
            self.assertFalse((d / "bak1.defense").exists())

            # 2) 较新格式版本的 .defense 文件（user_version = 99）
            future_db = d / "future.defense"
            create_project(future_db, make_small_snapshot())
            raw_conn = sqlite3.connect(str(future_db))
            raw_conn.execute("PRAGMA user_version = 99")
            raw_conn.commit()
            raw_conn.close()
            orig_future = future_db.read_bytes()

            for fn in (
                lambda: list_history(future_db),
                lambda: verify_project(future_db),
                lambda: save_revision(future_db, make_small_snapshot(), base_rev=1),
                lambda: restore_revision(future_db, 1, base_rev=1),
                lambda: backup_project(future_db, d / "bak2.defense"),
            ):
                with self.assertRaises(UnsupportedDatabaseError):
                    fn()
            self.assertEqual(future_db.read_bytes(), orig_future)

            # 3) 普通 SQLite 数据库（缺少 application_id）
            plain_db = d / "plain.sqlite"
            c = sqlite3.connect(str(plain_db))
            c.execute("CREATE TABLE t (x INT)")
            c.commit()
            c.close()
            orig_plain = plain_db.read_bytes()
            with self.assertRaises(UnsupportedDatabaseError):
                list_history(plain_db)
            self.assertEqual(plain_db.read_bytes(), orig_plain)

    def test_tampered_payload_detected_by_sha256_and_triggers_block_history_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            proj = Path(root) / "p.defense"
            create_project(proj, make_small_snapshot())

            # 验证底层触发器禁止直接 UPDATE 或 DELETE 历史
            conn = sqlite3.connect(str(proj))
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute("UPDATE revisions SET note = '偷改' WHERE rev = 1")
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute("DELETE FROM revisions WHERE rev = 1")
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute("UPDATE project_meta SET cohort = 2028 WHERE id = 1")

            # 即使外部强行删掉触发器并篡改 payload_json，SHA-256 校验仍可精准发现损坏
            conn.execute("DROP TRIGGER trg_revisions_no_update")
            conn.execute("UPDATE revisions SET payload_json = '{}' WHERE rev = 1")
            conn.commit()
            conn.close()

            with self.assertRaises(CorruptedDatabaseError):
                verify_project(proj)
            with self.assertRaises(CorruptedDatabaseError):
                get_revision_data(proj, 1)

    def test_reject_session_change_and_invalid_results(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            d = Path(root)
            proj = d / "s.defense"
            create_project(proj, make_small_snapshot())

            # 变更 cohort / stage / round 均必须拒绝
            for field, val in [("cohort", 2028), ("stage", "defense"), ("round", 2)]:
                bad = make_small_snapshot()
                bad["meta"][field] = val
                with self.assertRaises(SessionMismatchError):
                    save_revision(proj, bad, base_rev=1)

            # 同场次修改 title 允许
            ok_title = make_small_snapshot(title="模拟学院2027届第一次开题（修订标题）")
            self.assertEqual(save_revision(proj, ok_title, base_rev=1)["rev"], 2)

            # 拒绝非 ok 结果
            bad_status = make_small_snapshot()
            bad_status["result"] = {
                "status": "infeasible",
                "assignments": {},
                "moved": [],
                "issues": ["无解"],
            }
            with self.assertRaises(InvalidFormatError):
                save_revision(proj, bad_status, base_rev=2)

            # 拒绝违反回避的结果
            bad_avoid = make_small_snapshot()
            bad_avoid["result"]["assignments"] = {"001": "G1", "002": "G1"}
            bad_avoid["result"]["moved"] = ["001"]
            with self.assertRaises(InvalidFormatError) as ctx:
                save_revision(proj, bad_avoid, base_rev=2)
            self.assertIn("回避", str(ctx.exception))

            # 拒绝 moved 与 previous 不一致
            bad_moved = make_small_snapshot()
            bad_moved["result"]["moved"] = ["001"]
            with self.assertRaises(InvalidFormatError) as ctx2:
                save_revision(proj, bad_moved, base_rev=2)
            self.assertIn("moved", str(ctx2.exception))

            # 拒绝重复 JSON 键、未知 schema、扩展字段
            dup_json_file = d / "dup_key.json"
            dup_json_file.write_text('{"schema":1,"schema":1}', encoding="utf-8")
            with self.assertRaises(InvalidFormatError):
                save_revision(proj, dup_json_file, base_rev=2)

            bad_schema = make_small_snapshot()
            bad_schema["schema"] = 2
            with self.assertRaises(InvalidFormatError):
                save_revision(proj, bad_schema, base_rev=2)

            bad_extra = make_small_snapshot()
            bad_extra["extra"] = 123
            with self.assertRaises(InvalidFormatError):
                save_revision(proj, bad_extra, base_rev=2)

            # 不存在的历史版本号
            with self.assertRaises(RevisionNotFoundError):
                restore_revision(proj, 99, base_rev=2)


class TestP1ConcurrencyAndRollback(unittest.TestCase):
    """P1 真实多进程并发写入、并发备份与写入中断回滚测试。"""

    def test_real_multiprocess_concurrent_save_only_one_wins(self) -> None:
        """6 个独立子进程同时基于 --base 1 保存，必须恰好 1 个成功、其余 5 个冲突回滚。"""
        with tempfile.TemporaryDirectory() as root:
            proj = Path(root) / "concurrent.defense"
            create_project(proj, make_small_snapshot())

            ctx = multiprocessing.get_context("spawn")
            num_workers = 6
            barrier = ctx.Barrier(num_workers)
            queue: multiprocessing.Queue = ctx.Queue()

            procs = [
                ctx.Process(
                    target=_mp_concurrent_save_worker,
                    args=(str(proj), i, 1, barrier, queue),
                )
                for i in range(num_workers)
            ]
            for p in procs:
                p.start()
            for p in procs:
                p.join(timeout=20)
                self.assertEqual(p.exitcode, 0, msg="并发子进程意外异常退出")

            outcomes = [queue.get(timeout=5) for _ in range(num_workers)]
            wins = [o for o in outcomes if o[0] == "ok"]
            conflicts = [o for o in outcomes if o[0] == "conflict"]
            errors = [o for o in outcomes if o[0] == "error"]

            self.assertEqual(errors, [], msg=f"出现非预期并发错误：{errors}")
            self.assertEqual(len(wins), 1, msg=f"应恰好 1 个窗口保存成功：{outcomes}")
            self.assertEqual(len(conflicts), num_workers - 1)
            self.assertEqual(wins[0][2], 2)

            # 核实数据库完整且第 2 版内容与胜出窗口一致
            v_info = verify_project(proj)
            self.assertEqual(v_info["revision_count"], 2)
            winner_id = wins[0][1]
            rev2_data = get_revision_data(proj, 2)
            self.assertEqual(rev2_data["meta"]["title"], f"并发写入窗口-{winner_id}")

    def test_concurrent_backup_during_active_writes(self) -> None:
        """在后台线程连续追加版本期间使用 SQLite Online Backup API 备份，备份必须严格一致可用。"""
        with tempfile.TemporaryDirectory() as root:
            d = Path(root)
            proj = d / "active.defense"
            create_project(proj, make_small_snapshot())

            write_errors: list[Exception] = []

            def writer() -> None:
                try:
                    for rev in range(1, 11):
                        save_revision(
                            proj,
                            make_small_snapshot(title=f"连续写入第{rev + 1}版"),
                            base_rev=rev,
                            note=f"第{rev + 1}版",
                        )
                except Exception as exc:
                    write_errors.append(exc)

            t = threading.Thread(target=writer)
            t.start()
            backups_verified = 0
            for idx in range(5):
                bak = d / f"online_bak_{idx}.defense"
                backup_project(proj, bak)
                info = verify_project(bak)
                self.assertGreaterEqual(info["revision_count"], 1)
                backups_verified += 1
            t.join(timeout=15)

            self.assertEqual(write_errors, [])
            self.assertEqual(backups_verified, 5)
            self.assertEqual(verify_project(proj)["revision_count"], 11)

    def test_real_multiprocess_save_vs_restore_race(self) -> None:
        """真实双进程竞争：一个 save --base 2，一个 restore 1 --base 2，最多一个成功。"""
        with tempfile.TemporaryDirectory() as root:
            proj = Path(root) / "race.defense"
            create_project(proj, make_small_snapshot(title="第1版"))
            save_revision(proj, make_small_snapshot(title="第2版"), base_rev=1)

            ctx = multiprocessing.get_context("spawn")
            barrier = ctx.Barrier(2)
            queue: multiprocessing.Queue = ctx.Queue()

            p_save = ctx.Process(
                target=_mp_concurrent_save_worker,
                args=(str(proj), 99, 2, barrier, queue),
            )
            p_restore = ctx.Process(
                target=_mp_concurrent_restore_worker,
                args=(str(proj), 1, 2, barrier, queue),
            )
            p_save.start()
            p_restore.start()
            p_save.join(timeout=20)
            p_restore.join(timeout=20)
            self.assertEqual(p_save.exitcode, 0)
            self.assertEqual(p_restore.exitcode, 0)

            outcomes = [queue.get(timeout=5), queue.get(timeout=5)]
            wins = [o for o in outcomes if o[0] == "ok"]
            conflicts = [o for o in outcomes if o[0] == "conflict"]
            self.assertEqual(len(wins), 1, msg=f"应恰好 1 个成功：{outcomes}")
            self.assertEqual(len(conflicts), 1, msg=f"应恰好 1 个冲突：{outcomes}")
            self.assertEqual(verify_project(proj)["revision_count"], 3)

    def test_real_multiprocess_online_backup_during_writes(self) -> None:
        """真实跨进程在线一致性备份：独立子进程连续写入期间，主进程连续 backup 均一致可用。"""
        with tempfile.TemporaryDirectory() as root:
            d = Path(root)
            proj = d / "mp_active.defense"
            create_project(proj, make_small_snapshot(title="初始版"))

            ctx = multiprocessing.get_context("spawn")
            queue: multiprocessing.Queue = ctx.Queue()
            writer = ctx.Process(
                target=_mp_continuous_writer_worker,
                args=(str(proj), 1, 12, queue),
            )
            writer.start()

            for idx in range(5):
                bak = d / f"mp_bak_{idx}.defense"
                backup_project(proj, bak)
                info = verify_project(bak)
                self.assertGreaterEqual(info["revision_count"], 1)

            writer.join(timeout=20)
            self.assertEqual(writer.exitcode, 0)
            status, detail = queue.get(timeout=5)
            self.assertEqual(status, "ok", msg=f"子进程写入异常：{detail}")
            self.assertEqual(verify_project(proj)["revision_count"], 13)

    def test_interrupted_write_rolls_back_cleanly(self) -> None:
        """模拟事务提交前突然异常中断，验证自动回滚且后续保存正常。"""
        with tempfile.TemporaryDirectory() as root:
            proj = Path(root) / "rollback.defense"
            create_project(proj, make_small_snapshot())

            def crash_before_commit() -> None:
                raise RuntimeError("模拟断电或磁盘写入中断")

            with self.assertRaises(RuntimeError):
                save_revision(
                    proj,
                    make_small_snapshot(title="应被回滚的脏版本"),
                    base_rev=1,
                    note="中断",
                    _before_commit_hook=crash_before_commit,
                )

            # 回滚后应仍为完整第 1 版
            self.assertEqual(len(list_history(proj)), 1)
            self.assertEqual(verify_project(proj)["revision_count"], 1)

            # 后续正常保存第 2 版应无任何残留锁或损坏
            res = save_revision(proj, make_small_snapshot(title="恢复后正常第2版"), base_rev=1)
            self.assertEqual(res["rev"], 2)
            self.assertEqual(verify_project(proj)["revision_count"], 2)

    def test_sigkill_mid_transaction_recovers_via_sqlite_journal(self) -> None:
        """真实进程级中断：子进程在未提交事务时被 SIGKILL 强杀，重开库必须完整回滚并恢复。"""
        if not hasattr(signal, "SIGKILL"):
            self.skipTest("当前平台不支持 SIGKILL")

        with tempfile.TemporaryDirectory() as root:
            d = Path(root)
            proj = d / "sigkill.defense"
            ready_file = d / "ready.flag"
            create_project(proj, make_small_snapshot())

            ctx = multiprocessing.get_context("spawn")
            proc = ctx.Process(
                target=_mp_uncommitted_kill_worker,
                args=(str(proj), str(ready_file)),
            )
            proc.start()
            deadline = time.monotonic() + 10.0
            while not ready_file.exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue(ready_file.exists(), "子进程未在预期时间内进入事务")

            # 模拟突然断电/强杀进程
            os.kill(proc.pid, signal.SIGKILL)
            proc.join(timeout=5)

            # 重开数据库后，未提交事务应自动回滚，项目完好保持第 1 版且可继续保存
            hist = list_history(proj)
            self.assertEqual(len(hist), 1)
            self.assertEqual(verify_project(proj)["revision_count"], 1)
            res = save_revision(proj, make_small_snapshot(title="强杀后继续保存"), base_rev=1)
            self.assertEqual(res["rev"], 2)
            self.assertEqual(verify_project(proj)["revision_count"], 2)


if __name__ == "__main__":
    unittest.main()
