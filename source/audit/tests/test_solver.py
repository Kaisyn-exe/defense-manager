"""网络流与穷举两套方法对拍，并用暴力复核网络流给出的分配。"""
import random
import time
import unittest

from audit import solver
from audit.model import validate_input
from audit.tests.helpers import random_small


def check_assignment(inst, assign):
    caps = {g.id: g.capacity for g in inst.groups}
    sizes = {g.id: 0 for g in inst.groups}
    assert set(assign) == {s.id for s in inst.students}
    for s in inst.students:
        g = inst.groups[inst.group_index[assign[s.id]]]
        assert s.advisor not in g.teachers
        assert s.locked is None or s.locked == g.id
        sizes[g.id] += 1
    assert all(sizes[k] <= caps[k] for k in caps)


class CrossCheckTest(unittest.TestCase):
    def test_random_small_instances(self):
        rng = random.Random(7)
        stats = {"feasible": 0, "infeasible": 0, "with_previous": 0}
        for i in range(1500):
            data = random_small(rng)
            inst, f = validate_input(data)
            self.assertIsNotNone(inst, f)
            flow = solver.flow_optimum(inst)
            ex = solver.exhaustive_optimum(inst, 10 ** 7)
            self.assertIsNotNone(ex)
            with self.subTest(i=i, data=data):
                self.assertEqual(flow["feasible"], ex["feasible"])
                if ex["feasible"]:
                    stats["feasible"] += 1
                    self.assertEqual((flow["moves"], flow["span"]), (ex["moves"], ex["span"]))
                    check_assignment(inst, flow["assignment"])
                    mv, sp, _ = solver.objective(inst, flow["assignment"])
                    self.assertEqual((mv, sp), (flow["moves"], flow["span"]))
                else:
                    stats["infeasible"] += 1
                    self.assertTrue(solver.explain_infeasible(inst))
                if inst.has_previous:
                    stats["with_previous"] += 1
        # 确认随机样本同时覆盖了可解、无解和有旧安排三类
        self.assertGreater(stats["feasible"], 300)
        self.assertGreater(stats["infeasible"], 100)
        self.assertGreater(stats["with_previous"], 300)
        print(f"\n  对拍统计：{stats}")

    def test_random_medium_instances(self):
        """更大一些（最多 10 人 3 组）的穷举对拍，旧安排全覆盖。"""
        rng = random.Random(11)
        for i in range(150):
            data = random_small(rng, with_previous=True, max_n=10, max_g=3, max_cap=6)
            inst, _ = validate_input(data)
            flow = solver.flow_optimum(inst)
            ex = solver.exhaustive_optimum(inst, 10 ** 6)
            with self.subTest(i=i):
                self.assertEqual(flow["feasible"], ex["feasible"])
                if ex["feasible"]:
                    self.assertEqual((flow["moves"], flow["span"]), (ex["moves"], ex["span"]))
                    check_assignment(inst, flow["assignment"])

    def test_unbalanced_only(self):
        data = {"groups": [{"id": "G1", "room": "R1", "teachers": ["T1"], "capacity": 5},
                           {"id": "G2", "room": "R2", "teachers": ["T2"], "capacity": 5}],
                "students": [{"id": f"{i}", "name": "模拟", "advisor": "T1"} for i in range(4)]}
        inst, _ = validate_input(data)
        self.assertEqual(solver.flow_optimum(inst)["span"], 4)

    def test_moves_before_balance(self):
        # 旧安排 3:1 不均衡，但不变动是最优（先最少变动）
        data = {"groups": [{"id": "G1", "room": "R1", "teachers": ["T1"], "capacity": 4},
                           {"id": "G2", "room": "R2", "teachers": ["T2"], "capacity": 4}],
                "students": [{"id": f"0{i}", "name": "模拟", "advisor": "W"} for i in range(4)],
                "previous": {"00": "G1", "01": "G1", "02": "G1", "03": "G2"}}
        inst, _ = validate_input(data)
        r = solver.flow_optimum(inst)
        self.assertEqual((r["moves"], r["span"]), (0, 2))
        # 只给部分学生旧安排：没有旧安排的学生可以随意放来改善均衡
        data["previous"] = {"00": "G1", "01": "G1"}
        inst, _ = validate_input(data)
        r = solver.flow_optimum(inst)
        self.assertEqual((r["moves"], r["span"]), (0, 0))

    def test_hall_explanation(self):
        data = {"groups": [{"id": f"G{i}", "room": f"R{i}", "teachers": [f"T{i}"], "capacity": 2} for i in (1, 2, 3)],
                "students": [{"id": f"{i:02d}", "name": "模拟", "advisor": "T1"} for i in range(5)]}
        inst, _ = validate_input(data)
        self.assertFalse(solver.flow_optimum(inst)["feasible"])
        msg = solver.explain_infeasible(inst)[0]
        self.assertIn("G2、G3", msg)
        self.assertIn("4", msg)

    def test_large_scale_speed(self):
        rng = random.Random(3)
        from audit.fixtures import make_input
        for n, G in ((321, 15), (372, 15), (519, 15), (58, 3), (2000, 40)):
            data = make_input(rng, n, G)
            data["previous"] = {s["id"]: f"G{rng.randint(1, G):02d}" for s in data["students"]}
            inst, _ = validate_input(data)
            t0 = time.perf_counter()
            r = solver.flow_optimum(inst)
            dt = time.perf_counter() - t0
            self.assertTrue(r["feasible"])
            check_assignment(inst, r["assignment"])
            self.assertLess(dt, 30)
            print(f"\n  {n} 人 {G} 组（全部有随机旧安排）：网络流证明 {dt:.2f}s，最少变动 {r['moves']}，极差 {r['span']}")


if __name__ == "__main__":
    unittest.main()
