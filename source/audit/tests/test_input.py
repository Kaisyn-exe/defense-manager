import os
import tempfile
import unittest

from audit.jsonio import StrictJSONError, dump_new, load_strict, loads_strict
from audit.model import INPUT_ERROR, WARN, validate_input
from audit.tests.helpers import example_input


class StrictJSONTest(unittest.TestCase):
    def test_duplicate_top_key(self):
        with self.assertRaisesRegex(StrictJSONError, "重复键 \"groups\""):
            loads_strict('{"groups": [], "groups": []}')

    def test_duplicate_nested_key(self):
        with self.assertRaisesRegex(StrictJSONError, "重复键 \"001\""):
            loads_strict('{"a": {"001": "G1", "001": "G2"}}')

    def test_nan_infinity(self):
        for bad in ('{"a": NaN}', '{"a": Infinity}', '{"a": -Infinity}'):
            with self.assertRaises(StrictJSONError):
                loads_strict(bad)

    def test_syntax_error_has_position(self):
        with self.assertRaisesRegex(StrictJSONError, "第 1 行"):
            loads_strict('{"a": }')

    def test_leading_zero_kept(self):
        self.assertEqual(loads_strict('{"007": "0012"}'), {"007": "0012"})

    def test_files(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "bom.json")
            with open(p, "wb") as fh:
                fh.write(b'\xef\xbb\xbf{"a": "\xe6\xa8\xa1"}')
            data, warns = load_strict(p)
            self.assertEqual(data, {"a": "模"})
            self.assertTrue(warns and "BOM" in warns[0])
            p2 = os.path.join(d, "gbk.json")
            with open(p2, "wb") as fh:
                fh.write('{"a": "模拟"}'.encode("gbk"))
            with self.assertRaisesRegex(StrictJSONError, "UTF-8"):
                load_strict(p2)
            with self.assertRaisesRegex(StrictJSONError, "不存在"):
                load_strict(os.path.join(d, "none.json"))
            out = os.path.join(d, "out.json")
            dump_new(out, {"x": 1})
            with self.assertRaises(FileExistsError):
                dump_new(out, {"x": 2})


def codes(data):
    inst, f = validate_input(data)
    return inst, {x.code for x in f if x.level == INPUT_ERROR}, {x.code for x in f if x.level == WARN}


class InputValidationTest(unittest.TestCase):
    def mutate(self, fn):
        d = example_input()
        fn(d)
        return codes(d)

    def assertInvalid(self, fn, code):
        inst, errs, _ = self.mutate(fn)
        self.assertIsNone(inst)
        self.assertIn(code, errs)

    def test_example_ok(self):
        inst, errs, warns = codes(example_input())
        self.assertIsNotNone(inst)
        self.assertEqual(errs, set())

    def test_errors(self):
        cases = [
            (lambda d: d.pop("groups"), "INPUT_MISSING"),
            (lambda d: d.pop("students"), "INPUT_MISSING"),
            (lambda d: d.update(groups={}), "GROUPS_NOT_LIST"),
            (lambda d: d.update(groups=[]), "GROUPS_EMPTY"),
            (lambda d: d["groups"][1].update(id="G1"), "GROUP_DUP_ID"),
            (lambda d: d["groups"][1].update(room="X1"), "ROOM_DUP"),
            (lambda d: d["groups"][1].update(teachers=["T1"]), "TEACHER_MULTI_GROUP"),
            (lambda d: d["groups"][0].update(teachers=["T1", "T1"]), "TEACHER_DUP_IN_GROUP"),
            (lambda d: d["groups"][0].update(teachers=[]), "TEACHERS_EMPTY"),
            (lambda d: d["groups"][0].update(teachers="T1"), "TEACHERS_NOT_LIST"),
            (lambda d: d["groups"][0].update(teachers=[1]), "TEACHER_BAD_ID"),
            (lambda d: d["groups"][0].update(capacity=0), "CAPACITY_BAD"),
            (lambda d: d["groups"][0].update(capacity=-1), "CAPACITY_BAD"),
            (lambda d: d["groups"][0].update(capacity=2.0), "CAPACITY_BAD"),
            (lambda d: d["groups"][0].update(capacity=True), "CAPACITY_BAD"),
            (lambda d: d["groups"][0].update(capacity="2"), "CAPACITY_BAD"),
            (lambda d: d["groups"][0].pop("capacity"), "GROUP_MISSING"),
            (lambda d: d["groups"][0].update(id=1), "GROUP_BAD_TEXT"),
            (lambda d: d["groups"][0].update(room="  "), "GROUP_BAD_TEXT"),
            (lambda d: d["students"][1].update(id="001"), "STUDENT_DUP_ID"),
            (lambda d: d["students"][0].update(id=1), "STUDENT_BAD_TEXT"),
            (lambda d: d["students"][0].pop("advisor"), "STUDENT_MISSING"),
            (lambda d: d["students"][0].update(name=""), "STUDENT_BAD_TEXT"),
            (lambda d: d["students"][0].update(locked="G9"), "LOCKED_UNKNOWN_GROUP"),
            (lambda d: d["students"][0].update(locked=None), "LOCKED_BAD"),
            (lambda d: d.update(previous=[]), "PREVIOUS_NOT_OBJECT"),
            (lambda d: d.update(previous={"999": "G1"}), "PREVIOUS_UNKNOWN_STUDENT"),
            (lambda d: d.update(previous={"001": 2}), "PREVIOUS_BAD_GROUP"),
            (lambda d: d["students"].append("x"), "STUDENT_NOT_OBJECT"),
            (lambda d: d["groups"].append(5), "GROUP_NOT_OBJECT"),
        ]
        for fn, code in cases:
            with self.subTest(code=code):
                self.assertInvalid(fn, code)

    def test_top_not_object(self):
        inst, errs, _ = codes([1, 2])
        self.assertIsNone(inst)
        self.assertIn("INPUT_NOT_OBJECT", errs)

    def test_warnings_not_errors(self):
        d = example_input()
        d["extra"] = 1
        d["groups"][0]["note"] = "x"
        d["students"][0]["phone"] = "x"
        d["previous"] = {"001": "G7"}
        inst, errs, warns = codes(d)
        self.assertIsNotNone(inst)
        self.assertEqual(errs, set())
        self.assertTrue({"INPUT_EXTRA_KEY", "GROUP_EXTRA_KEY", "STUDENT_EXTRA_KEY", "PREVIOUS_GROUP_GONE"} <= warns)

    def test_lock_avoid_conflict_is_not_input_error(self):
        d = example_input()
        d["students"][0]["locked"] = "G1"  # 指导教师 T1 正是 G1 评委
        inst, errs, _ = codes(d)
        self.assertIsNotNone(inst)
        self.assertEqual(inst.allowed_groups(inst.students[0]), [])

    def test_empty_students_ok(self):
        d = example_input()
        d["students"] = []
        d["previous"] = {}
        inst, errs, warns = codes(d)
        self.assertIsNotNone(inst)
        self.assertIn("STUDENTS_EMPTY", warns)


if __name__ == "__main__":
    unittest.main()
