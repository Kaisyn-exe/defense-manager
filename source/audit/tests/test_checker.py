"""审计器对结果文件的逐项检查。"""
import copy
import unittest

from audit import checker
from audit.model import ERROR
from audit.tests.helpers import example_input, example_result


def run(inp, res, **kw):
    rep = checker.audit(inp, res, **kw)
    return rep, {x.code for x in rep.findings if x.level == ERROR}, {x.code for x in rep.findings}


class OkResultTest(unittest.TestCase):
    def setUp(self):
        self.inp = example_input()
        self.res = example_result()

    def test_example_passes(self):
        rep, errs, allc = run(self.inp, self.res)
        self.assertEqual(rep.exit_code, checker.EXIT_PASS, rep.as_dict())
        self.assertIn("OPTIMAL", allc)
        self.assertIn("SCOPE", allc)  # 必须声明未检查事项

    def check(self, mutate, code, exit_code=checker.EXIT_RESULT_BAD, inp_mutate=None):
        inp, res = copy.deepcopy(self.inp), copy.deepcopy(self.res)
        if inp_mutate:
            inp_mutate(inp)
        mutate(res)
        rep, errs, allc = run(inp, res)
        self.assertEqual(rep.exit_code, exit_code, [x.message for x in rep.findings])
        self.assertIn(code, allc)
        return rep

    def test_violations(self):
        cases = [
            (lambda r: r["assignments"].pop("001"), "ASSIGN_MISSING"),
            (lambda r: r["assignments"].update({"003": "G1"}), "ASSIGN_EXTRA_STUDENT"),
            (lambda r: r["assignments"].update({"001": "G3"}), "ASSIGN_UNKNOWN_GROUP"),
            (lambda r: r["assignments"].update({"001": 2}), "ASSIGN_BAD_GROUP_TYPE"),
            (lambda r: r["assignments"].update({"001": "G1"}), "ADVISOR_CONFLICT"),
            (lambda r: r["assignments"].update({"002": "G2"}), "LOCK_VIOLATED"),
            (lambda r: r.update(moved=["001"]), "MOVED_EXTRA"),
            (lambda r: r.update(moved=["002"]), "MOVED_EXTRA"),  # 002 没有旧安排
            (lambda r: r.update(moved=[1]), "MOVED_BAD_TYPE"),
            (lambda r: r.update(moved="001"), "MOVED_NOT_LIST"),
            (lambda r: r.update(assignments=[]), "ASSIGN_NOT_OBJECT"),
            (lambda r: r.update(issues="x"), "ISSUES_NOT_LIST"),
            (lambda r: r.update(issues=[3]), "ISSUE_NOT_TEXT"),
            (lambda r: r.pop("moved"), "RESULT_MISSING"),
            (lambda r: r.update(status="OK"), "RESULT_BAD_STATUS"),
            (lambda r: r.update(status=None), "RESULT_BAD_STATUS"),
        ]
        for fn, code in cases:
            with self.subTest(code=code):
                self.check(fn, code)

    def test_lost_leading_zero(self):
        rep = self.check(lambda r: r["assignments"].update({"1": r["assignments"].pop("001")}), "ASSIGN_MISSING")
        self.assertIn("ASSIGN_EXTRA_STUDENT", {x.code for x in rep.findings})

    def test_capacity(self):
        def inp(d):
            d["groups"][1]["capacity"] = 1
            d["students"].append({"id": "003", "name": "模拟丙", "advisor": "T1"})
        self.check(lambda r: r["assignments"].update({"003": "G2"}), "CAPACITY_EXCEEDED", inp_mutate=inp)

    def test_moved_missing_and_dup(self):
        def inp(d):
            d["groups"][0]["capacity"] = 3
            d["students"].append({"id": "003", "name": "模拟丙", "advisor": "T9"})
            d["previous"]["003"] = "G2"
        def res(r):
            r["assignments"]["003"] = "G1"
        self.check(res, "MOVED_MISSING", inp_mutate=inp)
        self.check(lambda r: (res(r), r.update(moved=["003", "003"])), "MOVED_DUP", inp_mutate=inp)
        # 正确列出 moved 时，仍会提示变动不是最少（警告，不算错误）
        rep = self.check(lambda r: (res(r), r.update(moved=["003"])), "NOT_OPTIMAL_MOVES",
                         exit_code=checker.EXIT_PASS, inp_mutate=inp)
        rep2 = checker.audit(rep.instance and self._mut(inp), self._mut_res(res), require_optimal=True)
        self.assertEqual(rep2.exit_code, checker.EXIT_RESULT_BAD)

    def _mut(self, fn):
        d = copy.deepcopy(self.inp); fn(d); return d

    def _mut_res(self, fn):
        r = copy.deepcopy(self.res); fn(r); r["moved"] = ["003"]; return r

    def test_moved_order_free(self):
        inp = {"groups": [{"id": "G1", "room": "R1", "teachers": ["T1"], "capacity": 2},
                          {"id": "G2", "room": "R2", "teachers": ["T2"], "capacity": 2}],
               "students": [{"id": "01", "name": "模拟", "advisor": "T1"},
                            {"id": "02", "name": "模拟", "advisor": "T2"}],
               "previous": {"01": "G1", "02": "G2"}}  # 旧安排两人都违反回避
        res = {"status": "ok", "assignments": {"01": "G2", "02": "G1"}, "moved": ["02", "01"], "issues": []}
        rep, errs, allc = run(inp, res)
        self.assertEqual(rep.exit_code, checker.EXIT_PASS, errs)
        self.assertIn("PREVIOUS_BROKEN", allc)

    def test_previous_group_gone(self):
        inp = example_input()
        inp["previous"] = {"001": "G7"}
        res = example_result()
        res["moved"] = ["001"]
        rep, errs, allc = run(inp, res)
        self.assertEqual(rep.exit_code, checker.EXIT_PASS, errs)
        res["moved"] = []
        rep, errs, _ = run(inp, res)
        self.assertIn("MOVED_MISSING", errs)

    def test_ok_with_issues_warns(self):
        r = copy.deepcopy(self.res); r["issues"] = ["提示"]
        rep, errs, allc = run(self.inp, r)
        self.assertEqual(rep.exit_code, checker.EXIT_PASS)
        self.assertIn("OK_WITH_ISSUES", allc)

    def test_extra_result_key_warns(self):
        r = copy.deepcopy(self.res); r["elapsed"] = 1
        rep, errs, allc = run(self.inp, r)
        self.assertEqual(rep.exit_code, checker.EXIT_PASS)
        self.assertIn("RESULT_EXTRA_KEY", allc)

    def test_not_object(self):
        rep, errs, _ = run(self.inp, [])
        self.assertEqual(rep.exit_code, checker.EXIT_RESULT_BAD)

    def test_empty_students(self):
        inp = example_input(); inp["students"] = []; inp["previous"] = {}
        rep, errs, _ = run(inp, {"status": "ok", "assignments": {}, "moved": [], "issues": []})
        self.assertEqual(rep.exit_code, checker.EXIT_PASS, errs)

    def test_suboptimal_span(self):
        inp = {"groups": [{"id": "G1", "room": "R1", "teachers": ["T1"], "capacity": 3},
                          {"id": "G2", "room": "R2", "teachers": ["T2"], "capacity": 3}],
               "students": [{"id": f"0{i}", "name": "模拟", "advisor": "W"} for i in range(4)]}
        res = {"status": "ok", "assignments": {"00": "G1", "01": "G1", "02": "G1", "03": "G2"},
               "moved": [], "issues": []}
        rep, errs, allc = run(inp, res)
        self.assertEqual(rep.exit_code, checker.EXIT_PASS)
        self.assertIn("NOT_OPTIMAL_SPAN", allc)
        rep, errs, _ = run(inp, res, require_optimal=True)
        self.assertIn("NOT_OPTIMAL_SPAN", errs)


class FailureStatusTest(unittest.TestCase):
    def fail(self, status, issues=("模拟原因 G1",)):
        return {"status": status, "assignments": {}, "moved": [], "issues": list(issues)}

    def lock_conflict_input(self):
        d = example_input()
        d["students"][0]["locked"] = "G1"
        return d

    def test_infeasible_true(self):
        rep, errs, allc = run(self.lock_conflict_input(), self.fail("infeasible"))
        self.assertEqual(rep.exit_code, checker.EXIT_NOT_VALID)
        self.assertIn("INFEASIBLE_REASON", allc)
        self.assertIn("NOT_A_GROUPING", allc)

    def test_lock_conflict_invalid_accepted(self):
        rep, _, _ = run(self.lock_conflict_input(), self.fail("invalid"))
        self.assertEqual(rep.exit_code, checker.EXIT_NOT_VALID)

    def test_infeasible_false_claim(self):
        rep, errs, _ = run(example_input(), self.fail("infeasible"))
        self.assertEqual(rep.exit_code, checker.EXIT_RESULT_BAD)
        self.assertIn("STATUS_CONTRADICT", errs)

    def test_invalid_false_claim(self):
        rep, errs, _ = run(example_input(), self.fail("invalid"))
        self.assertIn("STATUS_CONTRADICT", errs)

    def test_invalid_on_bad_input(self):
        d = example_input(); d["students"][1]["id"] = "001"
        rep, _, _ = run(d, self.fail("invalid"))
        self.assertEqual(rep.exit_code, checker.EXIT_NOT_VALID)
        rep, errs, _ = run(d, self.fail("infeasible"))
        self.assertEqual(rep.exit_code, checker.EXIT_RESULT_BAD)
        rep, errs, _ = run(d, example_result())
        self.assertIn("OK_ON_INVALID_INPUT", errs)

    def test_unknown_honest(self):
        rep, errs, allc = run(example_input(), self.fail("unknown"))
        self.assertEqual(rep.exit_code, checker.EXIT_NOT_VALID)
        self.assertIn("STATUS_UNKNOWN_FEASIBLE", allc)

    def test_failure_shape(self):
        r = self.fail("infeasible"); r["assignments"] = {"001": "G2"}
        rep, errs, _ = run(self.lock_conflict_input(), r)
        self.assertIn("FAIL_HAS_ASSIGN", errs)
        r = self.fail("infeasible"); r["moved"] = ["001"]
        rep, errs, _ = run(self.lock_conflict_input(), r)
        self.assertIn("FAIL_HAS_MOVED", errs)
        rep, errs, _ = run(self.lock_conflict_input(), self.fail("infeasible", []))
        self.assertIn("FAIL_NO_ISSUES", errs)

    def test_issues_without_ids_warn(self):
        rep, errs, allc = run(self.lock_conflict_input(), self.fail("infeasible", ["无解"]))
        self.assertEqual(rep.exit_code, checker.EXIT_NOT_VALID)
        self.assertIn("ISSUES_NO_ID", allc)

    def test_ok_on_infeasible(self):
        rep, errs, _ = run(self.lock_conflict_input(), example_result())
        self.assertIn("OK_ON_INFEASIBLE", errs)
        self.assertIn("LOCK_VIOLATED", errs)

    def test_timeout_is_unproven_not_infeasible(self):
        rep, errs, allc = run(example_input(), self.fail("unknown"), flow_time_limit=-1)
        self.assertIn("FEASIBILITY_UNPROVEN", allc)
        self.assertEqual(rep.exit_code, checker.EXIT_NOT_VALID)


if __name__ == "__main__":
    unittest.main()
