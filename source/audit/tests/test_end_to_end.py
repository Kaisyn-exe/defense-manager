"""虚构样例生成、批量反例、xlsx 导出回读、命令行与独立性测试。"""
import ast
import glob
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest

from audit import fixtures
from audit.selftest import run_manifest
from audit.tests.helpers import ROOT, example_input, example_result, run_cli, write_json

PY = sys.executable


def sha(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


class FixturesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.out = os.path.join(cls.tmp.name, "samples")
        t0 = time.perf_counter()
        assert fixtures.main(["--out", cls.out, "--seed", "20261221"]) == 0
        cls.gen_time = time.perf_counter() - t0

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def load(self, rel):
        with open(os.path.join(self.out, rel), encoding="utf-8") as fh:
            return json.load(fh)

    def test_scales(self):
        for tag, n, G in fixtures.SCALES:
            with self.subTest(tag=tag):
                d = self.load(f"{tag}/input.json")
                self.assertEqual(len(d["students"]), n)
                self.assertEqual(len(d["groups"]), G)
                self.assertTrue(all(len(g["teachers"]) == 3 for g in d["groups"]))
                self.assertTrue(all(s["id"].startswith("0") and isinstance(s["id"], str) for s in d["students"]))
                self.assertTrue(all(s["name"].startswith("模拟") or s["name"] in fixtures.FORMULA_NAMES
                                    for s in d["students"]))
                self.assertGreaterEqual(sum(g["capacity"] for g in d["groups"]), n)
                self.assertTrue(any("locked" in s for s in d["students"]))
                self.assertTrue(any(s["advisor"].startswith("W") for s in d["students"]), "应含场外指导教师")
                r = self.load(f"{tag}/expected.json")
                sizes = [list(r["assignments"].values()).count(g["id"]) for g in d["groups"]]
                self.assertLessEqual(max(sizes) - min(sizes), 0 if n % G == 0 else 1)

    def test_formula_names_present(self):
        names = {s["name"] for s in self.load("s58_g3/input.json")["students"]}
        self.assertTrue(set(fixtures.FORMULA_NAMES) <= names)

    def test_all_manifest_cases(self):
        cases, failures = run_manifest(self.out)
        self.assertGreaterEqual(len(cases), 90)
        self.assertEqual(failures, [], "\n".join(f"{c['case']}: {o}" for c, o in failures))
        kinds = {c["expected_exit"] for c in cases}
        self.assertEqual(kinds, {0, 1, 2, 3})
        print(f"\n  虚构样例 {len(cases)} 个全部符合期望退出码；生成耗时 {self.gen_time:.2f}s")

    def test_deterministic(self):
        with tempfile.TemporaryDirectory() as d:
            out2 = os.path.join(d, "again")
            fixtures.main(["--out", out2, "--seed", "20261221"])
            files = sorted(os.path.relpath(p, self.out) for p in glob.glob(os.path.join(self.out, "**", "*.json"),
                                                                               recursive=True))
            self.assertGreater(len(files), 50)
            for rel in files:
                self.assertEqual(sha(os.path.join(self.out, rel)), sha(os.path.join(out2, rel)), rel)

    def test_refuse_non_empty_dir(self):
        self.assertEqual(fixtures.main(["--out", self.out]), 2)

    def test_swap_scenario_locates_students(self):
        code, out = run_cli([os.path.join(self.out, "scenarios/swap_teacher/input.json"),
                             os.path.join(self.out, "tampered/swap_stale_previous.json")])
        self.assertEqual(code, 1)
        self.assertIn("ADVISOR_CONFLICT", out)
        self.assertIn("PREVIOUS_BROKEN", out)


class XlsxTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        self.samples = os.path.join(self.d, "s")
        fixtures.main(["--out", self.samples])

    def tearDown(self):
        self.tmp.cleanup()

    def paths(self, tag):
        return os.path.join(self.samples, tag, "input.json"), os.path.join(self.samples, tag, "expected.json")

    def test_export_and_readback_all_scales(self):
        for tag, n, G in fixtures.SCALES + [("scenarios/swap_teacher", 519, 15)]:
            with self.subTest(tag=tag):
                inp, res = self.paths(tag)
                h1, h2 = sha(inp), sha(res)
                out = os.path.join(self.d, tag.replace("/", "_") + ".xlsx")
                code, text = run_cli([inp, res, "--xlsx", out])
                self.assertEqual(code, 0, text)
                self.assertIn(f"回读核对 {n} 行", text)
                self.assertEqual((sha(inp), sha(res)), (h1, h2), "原始文件不得改动")
                from openpyxl import load_workbook
                ws = load_workbook(out).active
                rows = list(ws.iter_rows(values_only=True))
                self.assertEqual(list(rows[0]), ["学号", "姓名", "指导教师编号", "组别", "教室", "答辩教师编号"])
                self.assertEqual(len(rows), n + 1)
                self.assertTrue(all(isinstance(v, str) for row in rows for v in row))
                self.assertTrue(rows[1][0].startswith("0"))

    def test_formula_like_names_stay_text(self):
        inp, res = self.paths("s58_g3")
        out = os.path.join(self.d, "f.xlsx")
        self.assertEqual(run_cli([inp, res, "--xlsx", out])[0], 0)
        import zipfile
        with zipfile.ZipFile(out) as z:
            xml = z.read("xl/worksheets/sheet1.xml").decode()
        self.assertNotIn("<f>", xml)
        self.assertIn("=1+1", xml)
        from openpyxl import load_workbook
        ws = load_workbook(out).active
        names = {c.value: c.data_type for c in ws["B"]}
        for nm in fixtures.FORMULA_NAMES:
            self.assertEqual(names[nm], "s", nm)

    def test_refuse_overwrite(self):
        inp, res = self.paths("s58_g3")
        out = os.path.join(self.d, "o.xlsx")
        with open(out, "wb") as fh:
            fh.write(b"keep")
        code, text = run_cli([inp, res, "--xlsx", out])
        self.assertEqual(code, 2)
        self.assertIn("拒绝覆盖", text)
        with open(out, "rb") as fh:
            self.assertEqual(fh.read(), b"keep")

    def test_no_export_when_audit_fails(self):
        inp = os.path.join(self.samples, "s58_g3/input.json")
        res = os.path.join(self.samples, "tampered/s58_advisor_conflict.json")
        out = os.path.join(self.d, "no.xlsx")
        code, text = run_cli([inp, res, "--xlsx", out])
        self.assertEqual(code, 1)
        self.assertFalse(os.path.exists(out))
        self.assertIn("XLSX_SKIPPED", text)

    def tamper_and_check(self, fn, expect):
        from openpyxl import load_workbook
        inp, res = self.paths("s58_g3")
        good = os.path.join(self.d, "good.xlsx")
        if not os.path.exists(good):
            self.assertEqual(run_cli([inp, res, "--xlsx", good])[0], 0)
        wb = load_workbook(good)
        fn(wb.active)
        bad = os.path.join(self.d, f"bad_{expect}.xlsx")
        wb.save(bad)
        from audit.check_xlsx import main as check
        import contextlib, io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = check([inp, res, bad])
        self.assertEqual(code, 1, buf.getvalue())
        self.assertIn(expect, buf.getvalue())

    def test_readback_detects_tampering(self):
        self.tamper_and_check(lambda ws: setattr(ws["D2"], "value", "G99"), "内容不一致")
        self.tamper_and_check(lambda ws: ws.delete_rows(5), "行数不一致")
        self.tamper_and_check(lambda ws: setattr(ws["A3"], "value", 2), "不是文本单元格")
        self.tamper_and_check(lambda ws: setattr(ws["B4"], "value", "=1+1"), "公式")
        self.tamper_and_check(lambda ws: setattr(ws["A1"], "value", "编号"), "表头不一致")
        self.tamper_and_check(lambda ws: setattr(ws["E2"], "value", "模拟楼Z9"), "内容不一致")
        self.tamper_and_check(lambda ws: ws.append(["99999", "模拟", "T001", "G01", "模拟楼A101", "x"]), "行数不一致")

    def test_check_xlsx_ok_and_bad_file(self):
        from audit.check_xlsx import main as check
        import contextlib, io
        inp, res = self.paths("s58_g3")
        out = os.path.join(self.d, "c.xlsx")
        run_cli([inp, res, "--xlsx", out])
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(check([inp, res, out]), 0)
            notzip = os.path.join(self.d, "x.xlsx")
            with open(notzip, "w") as fh:
                fh.write("not a zip")
            self.assertEqual(check([inp, res, notzip]), 1)


class CliTest(unittest.TestCase):
    def test_subprocess_exit_codes(self):
        with tempfile.TemporaryDirectory() as d:
            inp = write_json(os.path.join(d, "in.json"), example_input())
            good = write_json(os.path.join(d, "ok.json"), example_result())
            bad = example_result(); bad["assignments"]["001"] = "G1"
            bad = write_json(os.path.join(d, "bad.json"), bad)
            fail = write_json(os.path.join(d, "f.json"),
                              {"status": "unknown", "assignments": {}, "moved": [], "issues": ["超时 G1"]})
            for res, code in ((good, 0), (bad, 1), (fail, 3), (os.path.join(d, "none.json"), 2)):
                p = subprocess.run([PY, "-m", "audit", inp, res], cwd=ROOT, capture_output=True, text=True)
                self.assertEqual(p.returncode, code, p.stdout + p.stderr)
                self.assertIn("审计结论", p.stdout)
            p = subprocess.run([PY, "-m", "audit", inp], cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(p.returncode, 2)  # argparse 用法错误

    def test_report_file_and_refuse_overwrite(self):
        with tempfile.TemporaryDirectory() as d:
            inp = write_json(os.path.join(d, "in.json"), example_input())
            res = write_json(os.path.join(d, "ok.json"), example_result())
            rpt = os.path.join(d, "report.json")
            self.assertEqual(run_cli([inp, res, "--report", rpt])[0], 0)
            with open(rpt, encoding="utf-8") as fh:
                data = json.load(fh)
            self.assertEqual(data["exit_code"], 0)
            self.assertEqual(run_cli([inp, res, "--report", rpt])[0], 2)

    def test_independent_of_engine(self):
        """静态检查 audit 下所有源码都没有导入 engine，并确认运行后 engine 未被加载。"""
        for path in glob.glob(os.path.join(ROOT, "audit", "**", "*.py"), recursive=True):
            if ".venv" in path:
                continue
            with open(path, encoding="utf-8") as fh:
                tree = ast.parse(fh.read())
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom):
                    names = [node.module or ""]
                else:
                    continue
                for nm in names:
                    self.assertFalse(nm == "engine" or nm.startswith("engine."), f"{path} 导入了 {nm}")
        code = ("import sys, runpy; sys.argv=['audit','x','y'];\n"
                "try:\n runpy.run_module('audit', run_name='__main__')\nexcept SystemExit: pass\n"
                "import audit.fixtures, audit.selftest, audit.check_xlsx, audit.xlsx_export\n"
                "print('ENGINE' if any(m == 'engine' or m.startswith('engine.') for m in sys.modules) else 'CLEAN')")
        p = subprocess.run([PY, "-c", code], cwd=ROOT, capture_output=True, text=True)
        self.assertIn("CLEAN", p.stdout, p.stderr)


if __name__ == "__main__":
    unittest.main()
