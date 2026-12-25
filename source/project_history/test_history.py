import json
import subprocess
import sys
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from project_history import diff, report, template
from project_history.samples import versions

NEXT = dict(title="新开题", cohort=2028, stage="proposal", round=1)


class TestHistory(unittest.TestCase):
    def setUp(self):
        self.a, self.b = versions(58, 3)

    def test_large(self):
        a, b = versions()
        d = diff(a, b)
        self.assertEqual([d[k]["count"] for k in ("moved", "teachers", "room", "affected")],
                         [2, 1, 1, 68])
        self.assertEqual([len(v) for v in d["affected_by_group"].values()], [34, 34])
        self.assertFalse(set(d["affected"]["items"]) & set(b["result"]["moved"]))

    def test_small(self):
        d = diff(self.a, self.b)
        self.assertEqual(d["affected"]["count"], 37)
        self.assertEqual(d["moved"]["items"][0], dict(id="000001", before="G01", after="G02"))

    def test_moved_is_relative(self):
        # 第二版无旧安排，仍须根据两版分配计算互换。
        del self.b["input"]["previous"]
        self.b["result"]["moved"] = []
        self.assertEqual(diff(self.a, self.b)["moved"]["count"], 2)
        self.assertEqual(diff(self.b, self.b)["moved"]["count"], 0)

    def test_duplicate_names_and_reordering(self):
        for s in self.a["input"]["students"]:
            s["name"] = "同名"
        b = deepcopy(self.a)
        for field in ("groups", "students"):
            b["input"][field].reverse()
        self.assertEqual(diff(self.a, b), diff(self.a, self.a))

    def test_teacher_order(self):
        b = deepcopy(self.a)
        b["input"]["groups"][0]["teachers"].reverse()
        d = diff(self.a, b)
        self.assertEqual([d[k]["count"] for k in ("teacher_order", "teachers", "affected")], [1, 0, 0])

    def test_double_impact(self):
        self.b["input"]["groups"][0]["room"] = "新教室"
        self.assertEqual(diff(self.a, self.b)["affected"]["count"], 37)

    def test_enrollment(self):
        b = deepcopy(self.a)
        b["input"]["students"][0]["id"] = "01"
        a = b["result"]["assignments"]
        a["01"] = a.pop("000001")
        d = diff(self.a, b)
        self.assertEqual(d["students_added"]["items"], ["01"])
        self.assertEqual(d["students_removed"]["items"], ["000001"])
        self.assertEqual(d["moved"]["count"], 0)

    def test_fields(self):
        b = deepcopy(self.a)
        b["input"]["students"][0].update(locked="G01", advisor="场外")
        b["input"]["students"][1]["locked"] = None
        b["input"]["groups"][0]["capacity"] += 1
        for key in ("advisor", "locked", "capacity"):
            self.assertEqual(diff(self.a, b)[key]["count"], 1)

    def test_draft(self):
        self.b["result"] = None
        self.b["input"]["groups"][0]["id"] = "新组"
        del self.b["input"]["previous"]
        d = diff(self.a, self.b)
        self.assertFalse(d["assignments_comparable"])
        self.assertIsNone(d["moved"]["count"])
        self.assertIsNone(d["affected_by_group"])
        self.assertEqual(d["groups_removed"]["items"], ["G01"])
        self.assertEqual(d["groups_added"]["items"], ["新组"])
        self.assertIn("不可比较", report(self.a, self.b))

    def test_cross_session(self):
        for field, value in dict(cohort=2028, stage="defense", round=2).items():
            b = deepcopy(self.b)
            b["meta"][field] = value
            with self.assertRaises(ValueError):
                diff(self.a, b)

    def test_privacy(self):
        self.b["input"]["groups"][0]["note"] = "敏感备注"
        self.b["input"]["students"][0].update(locked="G02", score=90)
        before = deepcopy(self.b)
        clean = template(self.b, **NEXT)
        expected_groups = deepcopy(before["input"]["groups"])
        expected_groups[0].pop("note")
        self.assertEqual(clean, dict(schema=1, meta=NEXT, result=None,
                                     input=dict(groups=expected_groups, students=[])))
        clean["input"]["groups"][0]["teachers"].reverse()
        self.assertEqual(self.b, before)
        summary = report(self.a, self.b)
        for s in self.a["input"]["students"]:
            self.assertNotIn(s["id"], summary)
            self.assertNotIn(s["name"], summary)

    def test_invalid(self):
        for mutate in (lambda v: v.update(schema=True), lambda v: v.update(schema=2),
                       lambda v: v["result"].update(moved=[]),
                       lambda v: v["input"]["students"][0].update(locked="G01"),
                       lambda v: v["input"]["students"][0].update(advisor="T004"),
                       lambda v: v["input"]["groups"][0].update(capacity=1),
                       lambda v: v["input"]["students"][0].update(id="000002"),
                       lambda v: v["input"]["groups"][0].update(id="G02"),
                       lambda v: v["result"]["assignments"].pop("000002")):
            bad = deepcopy(self.b)
            mutate(bad)
            with self.assertRaises(ValueError):
                diff(self.a, bad)

    def test_cli(self):
        def call(module, *args, ok=True):
            p = subprocess.run([sys.executable, "-m", module, *args], capture_output=True,
                               encoding="utf-8", cwd=Path(__file__).resolve().parents[1])
            self.assertEqual(p.returncode == 0, ok, p.stderr)
            return p

        with TemporaryDirectory() as root:
            d = Path(root) / "模拟 项目"
            call("project_history.samples", d)
            call("project_history.samples", d, ok=False)
            a, b = d / "v1.json", d / "v2.json"
            orig = a.read_bytes(), b.read_bytes()
            call("project_history", "diff", a, b, d / "结果.json")
            call("project_history", "report", a, b, d / "摘要.txt")
            call("project_history", "template", b, d / "模板.json", "--cohort", "2028",
                 "--stage", "proposal", "--round", "1", "--title", "模拟开题")
            self.assertEqual(json.loads((d / "结果.json").read_bytes())["moved"]["count"], 2)
            call("project_history", "diff", a, b, a, ok=False)
            self.assertEqual(orig, (a.read_bytes(), b.read_bytes()))
            bad = d / "bad.json"
            bad.write_bytes(b'{"schema":1,' + orig[0][1:])
            p = call("project_history", "diff", bad, b, d / "no.json", ok=False)
            self.assertIn("重复", p.stderr)
            self.assertFalse((d / "no.json").exists())
