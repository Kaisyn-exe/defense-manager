"""核心分组引擎单元测试与全场景验证。

运行方式（在项目根目录）：
    python -m unittest discover -s engine/tests -v
"""

from __future__ import annotations

from collections import Counter
import itertools
import json
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import unittest

from engine.solver import solve_from_dict


def _verify_solution_independently(data: dict, result_dict: dict) -> dict[str, int]:
    """测试专用独立硬约束检查器，返回各组人数映射。"""
    assert result_dict["status"] == "ok", f"期望 ok，实际为 {result_dict}"
    assert result_dict["issues"] == []

    groups = {g["id"]: g for g in data["groups"]}
    students = {s["id"]: s for s in data["students"]}
    previous = data.get("previous") or {}
    assignments = result_dict["assignments"]
    moved = result_dict["moved"]

    assert set(assignments.keys()) == set(students.keys()), "学生覆盖不完整或存在额外学号"

    counts = {gid: 0 for gid in groups}
    for sid, gid in assignments.items():
        assert gid in groups, f"分配到未知组 {gid}"
        student = students[sid]
        group = groups[gid]
        assert student["advisor"] not in group["teachers"], (
            f"学生 {sid} 与指导教师 {student['advisor']} 同组 {gid}"
        )
        if student.get("locked") is not None:
            assert gid == student["locked"], (
                f"学生 {sid} 锁定在 {student['locked']}，但被分到 {gid}"
            )
        counts[gid] += 1

    for gid, group in groups.items():
        assert counts[gid] <= group["capacity"], (
            f"组 {gid} 人数 {counts[gid]} 超过容量 {group['capacity']}"
        )

    expected_moved = sorted(
        sid for sid, old_gid in previous.items() if assignments[sid] != old_gid
    )
    assert sorted(moved) == expected_moved, f"moved 不一致：{moved} vs {expected_moved}"
    assert len(moved) == len(set(moved)), "moved 存在重复学号"
    return counts


def _brute_force_optimal(data: dict) -> tuple[bool, int | None, int | None]:
    """小规模暴力穷举，返回 (是否有解, 最小移动数, 在最小移动数下的最小极差)。"""
    groups = data["groups"]
    students = data["students"]
    previous = data.get("previous") or {}
    group_ids = [g["id"] for g in groups]
    caps = {g["id"]: g["capacity"] for g in groups}
    teachers = {g["id"]: set(g["teachers"]) for g in groups}

    allowed_per_student: list[list[str]] = []
    for s in students:
        if s.get("locked") is not None:
            gid = s["locked"]
            if s["advisor"] in teachers[gid]:
                return False, None, None
            allowed_per_student.append([gid])
        else:
            opts = [g["id"] for g in groups if s["advisor"] not in teachers[g["id"]]]
            if not opts:
                return False, None, None
            allowed_per_student.append(opts)

    best_moves: int | None = None
    best_diff: int | None = None

    for combo in itertools.product(*allowed_per_student):
        counts = {gid: 0 for gid in group_ids}
        over = False
        for gid in combo:
            counts[gid] += 1
            if counts[gid] > caps[gid]:
                over = True
                break
        if over:
            continue

        moves = sum(
            1
            for s, gid in zip(students, combo)
            if s["id"] in previous and previous[s["id"]] != gid
        )
        diff = max(counts.values()) - min(counts.values())
        if best_moves is None or moves < best_moves or (moves == best_moves and diff < best_diff):
            best_moves = moves
            best_diff = diff

    return best_moves is not None, best_moves, best_diff


class TestCLIAndFormat(unittest.TestCase):
    """CLI 入口、共同格式示例与文件安全测试。"""

    def test_round01_official_example_cli(self) -> None:
        sample = {
            "groups": [
                {"id": "G1", "room": "X1", "teachers": ["T1"], "capacity": 2},
                {"id": "G2", "room": "X2", "teachers": ["T2"], "capacity": 2},
            ],
            "students": [
                {"id": "001", "name": "模拟甲", "advisor": "T1"},
                {"id": "002", "name": "模拟乙", "advisor": "T2", "locked": "G1"},
            ],
            "previous": {"001": "G2"},
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            in_file = Path(tmpdir) / "input.json"
            out_file = Path(tmpdir) / "result.json"
            in_file.write_text(json.dumps(sample, ensure_ascii=False), encoding="utf-8")

            proc = subprocess.run(
                [sys.executable, "-m", "engine", str(in_file), str(out_file)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            result = json.loads(out_file.read_text(encoding="utf-8"))
            self.assertEqual(
                result,
                {
                    "status": "ok",
                    "assignments": {"001": "G2", "002": "G1"},
                    "moved": [],
                    "issues": [],
                },
            )

    def test_refuse_overwrite_existing_output(self) -> None:
        sample = {
            "groups": [{"id": "G1", "room": "X1", "teachers": ["T1"], "capacity": 2}],
            "students": [{"id": "001", "name": "模拟甲", "advisor": "EXT1"}],
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            in_file = Path(tmpdir) / "input.json"
            out_file = Path(tmpdir) / "result.json"
            in_file.write_text(json.dumps(sample, ensure_ascii=False), encoding="utf-8")
            out_file.write_text("KEEP_ORIGINAL", encoding="utf-8")

            proc = subprocess.run(
                [sys.executable, "-m", "engine", str(in_file), str(out_file)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("拒绝覆盖", proc.stderr)
            self.assertEqual(out_file.read_text(encoding="utf-8"), "KEEP_ORIGINAL")

    def test_duplicate_json_keys_rejected_via_cli(self) -> None:
        raw_json = (
            '{"groups":[{"id":"G1","room":"X1","teachers":["T1"],"capacity":2}],'
            '"students":[{"id":"001","name":"甲","advisor":"EXT"}],'
            '"previous":{"001":"G1","001":"G1"}}'
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            in_file = Path(tmpdir) / "dup.json"
            out_file = Path(tmpdir) / "res.json"
            in_file.write_text(raw_json, encoding="utf-8")

            proc = subprocess.run(
                [sys.executable, "-m", "engine", str(in_file), str(out_file)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            result = json.loads(out_file.read_text(encoding="utf-8"))
            self.assertEqual(result["status"], "invalid")
            self.assertEqual(result["assignments"], {})
            self.assertEqual(result["moved"], [])
            self.assertTrue(any("重复键" in msg and "001" in msg for msg in result["issues"]))

    def test_non_standard_json_constant_rejected(self) -> None:
        raw_json = (
            '{"groups":[{"id":"G1","room":"X1","teachers":["T1"],"capacity":NaN}],'
            '"students":[]}'
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            in_file = Path(tmpdir) / "nan.json"
            out_file = Path(tmpdir) / "res.json"
            in_file.write_text(raw_json, encoding="utf-8")

            proc = subprocess.run(
                [sys.executable, "-m", "engine", str(in_file), str(out_file)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            result = json.loads(out_file.read_text(encoding="utf-8"))
            self.assertEqual(result["status"], "invalid")
            self.assertTrue(any("NaN" in msg for msg in result["issues"]))

    def test_timeout_returns_unknown_not_infeasible(self) -> None:
        sample = {
            "groups": [
                {"id": "G1", "room": "X1", "teachers": ["T1"], "capacity": 2},
                {"id": "G2", "room": "X2", "teachers": ["T2"], "capacity": 2},
            ],
            "students": [
                {"id": "001", "name": "模拟甲", "advisor": "T1"},
                {"id": "002", "name": "模拟乙", "advisor": "T2"},
            ],
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            in_file = Path(tmpdir) / "in.json"
            out_file = Path(tmpdir) / "out.json"
            in_file.write_text(json.dumps(sample, ensure_ascii=False), encoding="utf-8")

            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "engine",
                    str(in_file),
                    str(out_file),
                    "--timeout",
                    "0",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            result = json.loads(out_file.read_text(encoding="utf-8"))
            self.assertEqual(result["status"], "unknown")
            self.assertEqual(result["assignments"], {})
            self.assertEqual(result["moved"], [])
            self.assertTrue(any("超时" in msg for msg in result["issues"]))


class TestValidation(unittest.TestCase):
    """输入校验全覆盖测试（均应返回 status=invalid）。"""

    def _assert_invalid(self, payload: object, expected_keywords: list[str]) -> None:
        res = solve_from_dict(payload)
        self.assertEqual(res.status, "invalid", msg=f"期望 invalid，实际：{res}")
        self.assertEqual(res.assignments, {})
        self.assertEqual(res.moved, [])
        joined = "\n".join(res.issues)
        for kw in expected_keywords:
            self.assertIn(kw, joined, msg=f"issues 缺少关键词 {kw!r}：{res.issues}")

    def test_missing_required_fields(self) -> None:
        self._assert_invalid({}, ["groups", "students"])
        self._assert_invalid({"groups": [], "students": []}, ["不能为空"])
        self._assert_invalid(
            {"groups": [{"id": "G1"}], "students": [{"id": "001"}]},
            ["room", "teachers", "capacity", "name", "advisor"],
        )

    def test_duplicate_ids_rooms_teachers(self) -> None:
        payload = {
            "groups": [
                {"id": "G1", "room": "R101", "teachers": ["T1", "T1"], "capacity": 3},
                {"id": "G1", "room": "R101", "teachers": ["T1", "T2"], "capacity": 3},
                {"id": "G2", "room": "R101", "teachers": ["T2"], "capacity": 3},
            ],
            "students": [
                {"id": "001", "name": "甲", "advisor": "EXT1"},
                {"id": "001", "name": "乙", "advisor": "EXT2"},
            ],
        }
        self._assert_invalid(payload, ["重复组号", "G1", "重复教室", "R101", "重复评委", "T1", "T2", "重复学号", "001"])

    def test_empty_teachers_and_invalid_capacity(self) -> None:
        payload = {
            "groups": [
                {"id": "G1", "room": "R1", "teachers": [], "capacity": 0},
                {"id": "G2", "room": "R2", "teachers": ["T2"], "capacity": -2},
                {"id": "G3", "room": "R3", "teachers": ["T3"], "capacity": True},
                {"id": "G4", "room": "R4", "teachers": ["T4"], "capacity": "5"},
            ],
            "students": [],
        }
        self._assert_invalid(payload, ["空评委组", "G1", "G2", "G3", "G4", "正整数"])

    def test_unknown_group_and_unknown_previous_student(self) -> None:
        payload = {
            "groups": [{"id": "G1", "room": "R1", "teachers": ["T1"], "capacity": 3}],
            "students": [
                {"id": "001", "name": "甲", "advisor": "EXT", "locked": "G99"},
            ],
            "previous": {"001": "G88", "999": "G1"},
        }
        self._assert_invalid(payload, ["G99", "G88", "999", "未知组号", "未知学号"])

    def test_non_string_ids_rejected(self) -> None:
        payload = {
            "groups": [{"id": 1, "room": "R1", "teachers": ["T1"], "capacity": 2}],
            "students": [{"id": 1001, "name": "甲", "advisor": "EXT"}],
        }
        self._assert_invalid(payload, ["非空字符串"])


class TestCoreSolverScenarios(unittest.TestCase):
    """覆盖全部业务与边界场景，并通过穷举核对最优性。"""

    def test_basic_solvable_and_leading_zero_preservation(self) -> None:
        data = {
            "groups": [
                {"id": "G1", "room": "A101", "teachers": ["T1", "T2"], "capacity": 3},
                {"id": "G2", "room": "A102", "teachers": ["T3", "T4"], "capacity": 3},
                {"id": "G3", "room": "A103", "teachers": ["T5", "T6"], "capacity": 3},
            ],
            "students": [
                {"id": "0001", "name": "学生1", "advisor": "T1"},
                {"id": "0002", "name": "学生2", "advisor": "T1"},
                {"id": "0003", "name": "学生3", "advisor": "T3"},
                {"id": "0004", "name": "学生4", "advisor": "T5"},
                {"id": "0005", "name": "学生5", "advisor": "EXT_A"},
                {"id": "0006", "name": "学生6", "advisor": "EXT_B"},
            ],
        }
        res = solve_from_dict(data).to_dict()
        counts = _verify_solution_independently(data, res)
        self.assertEqual(max(counts.values()) - min(counts.values()), 0)
        self.assertIn("0001", res["assignments"])

    def test_lock_and_avoidance_conflict_infeasible(self) -> None:
        data = {
            "groups": [
                {"id": "G1", "room": "X1", "teachers": ["T1", "T2"], "capacity": 3},
                {"id": "G2", "room": "X2", "teachers": ["T3", "T4"], "capacity": 3},
            ],
            "students": [
                {"id": "001", "name": "冲突生", "advisor": "T1", "locked": "G1"},
                {"id": "002", "name": "正常生", "advisor": "T3"},
            ],
        }
        res = solve_from_dict(data)
        self.assertEqual(res.status, "infeasible")
        self.assertEqual(res.assignments, {})
        self.assertEqual(res.moved, [])
        joined = "\n".join(res.issues)
        self.assertIn("001", joined)
        self.assertIn("G1", joined)
        self.assertIn("T1", joined)

    def test_over_capacity_total_and_locked_infeasible(self) -> None:
        # 1) 总容量不足
        data_total = {
            "groups": [
                {"id": "G1", "room": "X1", "teachers": ["T1"], "capacity": 2},
                {"id": "G2", "room": "X2", "teachers": ["T2"], "capacity": 2},
            ],
            "students": [
                {"id": f"00{i}", "name": f"生{i}", "advisor": "EXT"} for i in range(1, 6)
            ],
        }
        res1 = solve_from_dict(data_total)
        self.assertEqual(res1.status, "infeasible")
        self.assertTrue(any("总容量不足" in m for m in res1.issues))

        # 2) 单组锁定人数超过容量
        data_locked = {
            "groups": [
                {"id": "G1", "room": "X1", "teachers": ["T1"], "capacity": 1},
                {"id": "G2", "room": "X2", "teachers": ["T2"], "capacity": 5},
            ],
            "students": [
                {"id": "001", "name": "生1", "advisor": "EXT", "locked": "G1"},
                {"id": "002", "name": "生2", "advisor": "EXT", "locked": "G1"},
            ],
        }
        res2 = solve_from_dict(data_locked)
        self.assertEqual(res2.status, "infeasible")
        self.assertTrue(any("G1" in m and "锁定" in m for m in res2.issues))

    def test_hall_min_cut_infeasible(self) -> None:
        """总容量充足且无显式冲突，但 T1 指导 5 人而 G2+G3 总容量仅 4 -> 最小割证实无解。"""
        data = {
            "groups": [
                {"id": "G1", "room": "X1", "teachers": ["T1"], "capacity": 2},
                {"id": "G2", "room": "X2", "teachers": ["T2"], "capacity": 2},
                {"id": "G3", "room": "X3", "teachers": ["T3"], "capacity": 2},
            ],
            "students": [
                {"id": f"00{i}", "name": f"T1生{i}", "advisor": "T1"} for i in range(1, 6)
            ]
            + [{"id": "006", "name": "场外生", "advisor": "EXT"}],
        }
        ok_bf, _, _ = _brute_force_optimal(data)
        self.assertFalse(ok_bf)

        res = solve_from_dict(data)
        self.assertEqual(res.status, "infeasible")
        self.assertEqual(res.assignments, {})
        joined = "\n".join(res.issues)
        self.assertIn("T1", joined)
        self.assertIn("G2", joined)
        self.assertIn("G3", joined)

    def test_unbalanced_only_solvable_scenarios(self) -> None:
        """非均衡才能有解的场景（容量受限 / 锁定受限 / 回避受限）。"""
        # 场景 A：容量不对称（G1 容量 1，G2/G3 容量 5，共 9 人 -> 最优 [1, 4, 4]，极差 3）
        data_cap = {
            "groups": [
                {"id": "G1", "room": "X1", "teachers": ["T1"], "capacity": 1},
                {"id": "G2", "room": "X2", "teachers": ["T2"], "capacity": 5},
                {"id": "G3", "room": "X3", "teachers": ["T3"], "capacity": 5},
            ],
            "students": [
                {"id": f"00{i}", "name": f"生{i}", "advisor": "EXT"} for i in range(1, 10)
            ],
        }
        res_cap = solve_from_dict(data_cap).to_dict()
        counts_cap = _verify_solution_independently(data_cap, res_cap)
        self.assertEqual(sorted(counts_cap.values()), [1, 4, 4])

        # 场景 B：回避压力导致必须非均衡（6 名 T1 学生不能进 G1，另 1 名 T2 学生可进 G1 -> [1, 3, 3]，极差 2）
        data_avoid = {
            "groups": [
                {"id": "G1", "room": "X1", "teachers": ["T1"], "capacity": 5},
                {"id": "G2", "room": "X2", "teachers": ["T2"], "capacity": 5},
                {"id": "G3", "room": "X3", "teachers": ["T3"], "capacity": 5},
            ],
            "students": [
                {"id": f"00{i}", "name": f"T1生{i}", "advisor": "T1"} for i in range(1, 7)
            ]
            + [{"id": "007", "name": "T2生", "advisor": "T2"}],
        }
        res_avoid = solve_from_dict(data_avoid).to_dict()
        counts_avoid = _verify_solution_independently(data_avoid, res_avoid)
        ok_bf, bf_moves, bf_diff = _brute_force_optimal(data_avoid)
        self.assertTrue(ok_bf)
        self.assertEqual(bf_moves, 0)
        self.assertEqual(max(counts_avoid.values()) - min(counts_avoid.values()), bf_diff)
        self.assertEqual(sorted(counts_avoid.values()), [1, 3, 3])

    def test_previous_prioritizes_min_moves_then_balance(self) -> None:
        """有旧安排时：严格优先最少移动，在同最少移动下再优化均衡。"""
        # 1) 旧安排全部合法但极差为 4（G1=4, G2=0），不能为了均衡而移动任何学生！
        data_zero_move = {
            "groups": [
                {"id": "G1", "room": "X1", "teachers": ["T1"], "capacity": 4},
                {"id": "G2", "room": "X2", "teachers": ["T2"], "capacity": 4},
            ],
            "students": [
                {"id": "001", "name": "生1", "advisor": "EXT"},
                {"id": "002", "name": "生2", "advisor": "EXT"},
                {"id": "003", "name": "生3", "advisor": "EXT"},
                {"id": "004", "name": "生4", "advisor": "EXT"},
            ],
            "previous": {"001": "G1", "002": "G1", "003": "G1", "004": "G1"},
        }
        res_zm = solve_from_dict(data_zero_move).to_dict()
        counts_zm = _verify_solution_independently(data_zero_move, res_zm)
        self.assertEqual(res_zm["moved"], [])
        self.assertEqual(counts_zm, {"G1": 4, "G2": 0})

        # 2) 同最少移动（1 人必须移出 G1）下，应移动到人数最少的 G3 使极差最小
        data_tie = {
            "groups": [
                {"id": "G1", "room": "X1", "teachers": ["T1"], "capacity": 4},
                {"id": "G2", "room": "X2", "teachers": ["T2"], "capacity": 4},
                {"id": "G3", "room": "X3", "teachers": ["T3"], "capacity": 4},
            ],
            "students": [
                {"id": "001", "name": "冲突生", "advisor": "T1"},  # 旧在 G1，必须移出
                {"id": "002", "name": "生2", "advisor": "EXT"},
                {"id": "003", "name": "生3", "advisor": "EXT"},
                {"id": "004", "name": "生4", "advisor": "EXT"},
                {"id": "005", "name": "生5", "advisor": "EXT"},
                {"id": "006", "name": "生6", "advisor": "EXT"},
            ],
            "previous": {
                "001": "G1",
                "002": "G1",
                "003": "G1",
                "004": "G2",
                "005": "G2",
                "006": "G3",
            },
        }
        res_tie = solve_from_dict(data_tie).to_dict()
        counts_tie = _verify_solution_independently(data_tie, res_tie)
        self.assertEqual(res_tie["moved"], ["001"])
        self.assertEqual(res_tie["assignments"]["001"], "G3")
        self.assertEqual(counts_tie, {"G1": 2, "G2": 2, "G3": 2})

    def test_teacher_swap_local_repair(self) -> None:
        """调换评委后局部修复：仅移动受新评委冲突影响的最少学生，且保持均衡。"""
        base_groups = [
            {"id": "G1", "room": "R101", "teachers": ["T1", "T2"], "capacity": 5},
            {"id": "G2", "room": "R102", "teachers": ["T3", "T4"], "capacity": 5},
            {"id": "G3", "room": "R103", "teachers": ["T5", "T6"], "capacity": 5},
        ]
        students = [
            {"id": "001", "name": "生1", "advisor": "T1"},
            {"id": "002", "name": "生2", "advisor": "T1"},
            {"id": "003", "name": "生3", "advisor": "T2"},
            {"id": "004", "name": "生4", "advisor": "T3"},
            {"id": "005", "name": "生5", "advisor": "T3"},
            {"id": "006", "name": "生6", "advisor": "T4"},
            {"id": "007", "name": "生7", "advisor": "T5"},
            {"id": "008", "name": "生8", "advisor": "T5"},
            {"id": "009", "name": "生9", "advisor": "T6"},
            {"id": "010", "name": "生10", "advisor": "EXT1"},
            {"id": "011", "name": "生11", "advisor": "EXT2"},
            {"id": "012", "name": "生12", "advisor": "EXT3"},
        ]
        init_res = solve_from_dict({"groups": base_groups, "students": students}).to_dict()
        _verify_solution_independently({"groups": base_groups, "students": students}, init_res)
        prev = init_res["assignments"]

        # 调换 G1 的 T1 和 G2 的 T3
        swapped_groups = [
            {"id": "G1", "room": "R101", "teachers": ["T3", "T2"], "capacity": 5},
            {"id": "G2", "room": "R102", "teachers": ["T1", "T4"], "capacity": 5},
            {"id": "G3", "room": "R103", "teachers": ["T5", "T6"], "capacity": 5},
        ]
        repair_input = {
            "groups": swapped_groups,
            "students": students,
            "previous": prev,
        }
        repair_res = solve_from_dict(repair_input).to_dict()
        counts = _verify_solution_independently(repair_input, repair_res)

        # 统计调换后实际与原组评委冲突的人数
        swapped_map = {g["id"]: set(g["teachers"]) for g in swapped_groups}
        direct_conflicts = [
            s["id"] for s in students if s["advisor"] in swapped_map[prev[s["id"]]]
        ]
        self.assertGreater(len(direct_conflicts), 0, "测试构造应确实触发评委调换冲突")
        # 与穷举对照：验证最少移动数与在最少移动下的最小极差均为全局最优
        bf_ok, bf_moves, bf_diff = _brute_force_optimal(repair_input)
        self.assertTrue(bf_ok)
        self.assertEqual(len(repair_res["moved"]), bf_moves)
        self.assertEqual(len(repair_res["moved"]), len(direct_conflicts))
        self.assertEqual(set(repair_res["moved"]), set(direct_conflicts))
        self.assertEqual(max(counts.values()) - min(counts.values()), bf_diff)

    def test_coupled_bounds_unbalanced_optimality(self) -> None:
        """L_max 与 U_min 存在耦合不可同时达成时的精确极差优化（与穷举对照）。"""
        # G1 只能收 T2/T3 学生，G2 只能收 T1/T3 学生，G3 容量充足；叠加旧安排制造上下界耦合
        data = {
            "groups": [
                {"id": "G1", "room": "R1", "teachers": ["T1"], "capacity": 5},
                {"id": "G2", "room": "R2", "teachers": ["T2"], "capacity": 5},
                {"id": "G3", "room": "R3", "teachers": ["T3"], "capacity": 5},
            ],
            "students": [
                {"id": "001", "name": "S1", "advisor": "T1"},
                {"id": "002", "name": "S2", "advisor": "T1"},
                {"id": "003", "name": "S3", "advisor": "T2"},
                {"id": "004", "name": "S4", "advisor": "T2"},
                {"id": "005", "name": "S5", "advisor": "T3"},
                {"id": "006", "name": "S6", "advisor": "EXT"},
                {"id": "007", "name": "S7", "advisor": "EXT"},
                {"id": "008", "name": "S8", "advisor": "EXT"},
            ],
            "previous": {
                "001": "G1",  # 必须移出 G1（冲突）
                "002": "G2",
                "003": "G1",
                "004": "G1",
                "005": "G1",
                "006": "G1",
                "007": "G2",
                "008": "G2",
            },
        }
        bf_ok, bf_moves, bf_diff = _brute_force_optimal(data)
        self.assertTrue(bf_ok)
        res = solve_from_dict(data).to_dict()
        counts = _verify_solution_independently(data, res)
        self.assertEqual(len(res["moved"]), bf_moves)
        self.assertEqual(max(counts.values()) - min(counts.values()), bf_diff)

    def test_partial_previous_only_tracks_provided_students(self) -> None:
        data = {
            "groups": [
                {"id": "G1", "room": "X1", "teachers": ["T1"], "capacity": 3},
                {"id": "G2", "room": "X2", "teachers": ["T2"], "capacity": 3},
            ],
            "students": [
                {"id": "001", "name": "旧生1", "advisor": "T1"},
                {"id": "002", "name": "新生2", "advisor": "T2"},
                {"id": "003", "name": "新生3", "advisor": "EXT"},
                {"id": "004", "name": "新生4", "advisor": "EXT"},
            ],
            "previous": {"001": "G2"},
        }
        res = solve_from_dict(data).to_dict()
        counts = _verify_solution_independently(data, res)
        self.assertEqual(res["moved"], [])
        self.assertEqual(res["assignments"]["001"], "G2")
        self.assertEqual(counts, {"G1": 2, "G2": 2})

    def test_deterministic_reproducibility(self) -> None:
        rng = random.Random(20261221)
        groups = [
            {"id": f"G{i:02d}", "room": f"R{100 + i}", "teachers": [f"T{i}A", f"T{i}B"], "capacity": 10}
            for i in range(1, 6)
        ]
        advisors = [f"T{i}A" for i in range(1, 6)] + [f"T{i}B" for i in range(1, 6)] + ["EXT1", "EXT2"]
        students = [
            {"id": f"{i:04d}", "name": f"模拟生{i}", "advisor": rng.choice(advisors)}
            for i in range(1, 38)
        ]
        base_input = {"groups": groups, "students": students}
        first = solve_from_dict(base_input).to_dict()

        # 重复运行 5 次且打乱输入列表顺序，输出必须完全一致
        for _ in range(5):
            shuffled_groups = list(groups)
            shuffled_students = list(students)
            rng.shuffle(shuffled_groups)
            rng.shuffle(shuffled_students)
            again = solve_from_dict(
                {"groups": shuffled_groups, "students": shuffled_students}
            ).to_dict()
            self.assertEqual(again, first)

    def test_random_small_cases_match_brute_force_optimality(self) -> None:
        """随机生成 40 组小规模（含锁定、旧安排、不对称容量）用例，与暴力穷举逐一核对全局最优性。"""
        rng = random.Random(42)
        for case_idx in range(40):
            num_groups = rng.choice([2, 3])
            num_students = rng.randint(4, 7)
            groups = []
            all_teachers = []
            for g in range(num_groups):
                t_id = f"T{g + 1}"
                all_teachers.append(t_id)
                groups.append(
                    {
                        "id": f"G{g + 1}",
                        "room": f"R{g + 1}",
                        "teachers": [t_id],
                        "capacity": rng.randint(1, 5),
                    }
                )

            advisor_pool = all_teachers + ["EXT"]
            students = []
            for s in range(num_students):
                stu: dict[str, object] = {
                    "id": f"{s + 1:03d}",
                    "name": f"S{s + 1}",
                    "advisor": rng.choice(advisor_pool),
                }
                if rng.random() < 0.2:
                    stu["locked"] = rng.choice([g["id"] for g in groups])
                students.append(stu)

            data: dict[str, object] = {"groups": groups, "students": students}
            if rng.random() < 0.6:
                prev = {}
                for s in students:
                    if rng.random() < 0.7:
                        prev[s["id"]] = rng.choice([g["id"] for g in groups])
                data["previous"] = prev

            bf_ok, bf_moves, bf_diff = _brute_force_optimal(data)
            res = solve_from_dict(data).to_dict()

            if not bf_ok:
                self.assertEqual(
                    res["status"],
                    "infeasible",
                    msg=f"用例 #{case_idx} 穷举无解但求解器返回 {res}",
                )
            else:
                counts = _verify_solution_independently(data, res)
                actual_moves = len(res["moved"])
                actual_diff = max(counts.values()) - min(counts.values())
                self.assertEqual(
                    actual_moves,
                    bf_moves,
                    msg=f"用例 #{case_idx} 移动数非最优：actual={actual_moves}, bf={bf_moves}",
                )
                self.assertEqual(
                    actual_diff,
                    bf_diff,
                    msg=f"用例 #{case_idx} 极差非最优：actual={actual_diff}, bf={bf_diff}, counts={counts}",
                )

    def test_zero_students_and_single_group(self) -> None:
        res_empty = solve_from_dict(
            {
                "groups": [{"id": "G1", "room": "R1", "teachers": ["T1"], "capacity": 5}],
                "students": [],
            }
        )
        self.assertEqual(res_empty.status, "ok")
        self.assertEqual(res_empty.assignments, {})
        self.assertEqual(res_empty.moved, [])

        res_single = solve_from_dict(
            {
                "groups": [{"id": "G1", "room": "R1", "teachers": ["T1"], "capacity": 5}],
                "students": [
                    {"id": "001", "name": "甲", "advisor": "EXT1"},
                    {"id": "002", "name": "乙", "advisor": "EXT2"},
                ],
                "previous": {"001": "G1"},
            }
        ).to_dict()
        self.assertEqual(res_single["status"], "ok")
        self.assertEqual(res_single["assignments"], {"001": "G1", "002": "G1"})
        self.assertEqual(res_single["moved"], [])


if __name__ == "__main__":
    unittest.main()
